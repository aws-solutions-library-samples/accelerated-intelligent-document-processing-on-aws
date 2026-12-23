# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Shared pieces of the personal test-account pool tools.

Everything here is pure, so the offline tests in ``scripts/tests/test_test_pool.py``
drive it directly:

* :func:`derive_email`, :func:`account_title` and :func:`account_description`
  produce the identity fields an account provider is handed.
* :func:`render_template` fills in the baseline template's parameter defaults, for
  an account provider whose creation tool takes a template path but cannot pass
  stack parameters.
* The manifest helpers read and write the pool's account list.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
BASELINE_TEMPLATE = HERE / "baseline.yml"

#: Name of the baseline stack in every pool account. It carries no ``idp-`` prefix,
#: so neither the harness's reapers nor sweep.py select it.
BASELINE_STACK_NAME = "test-account-pool-baseline"
#: Default name of the CI deploy role baseline.yml creates.
DEFAULT_CI_ROLE_NAME = "IDPTestPoolCIDeployRole"
#: The harness's account-wide boundary (SHARED_BOUNDARY_POLICY_NAME in
#: scripts/sdlc/codebuild_deployment.py), created by baseline.yml.
SHARED_BOUNDARY_POLICY_NAME = "idp-cicd-shared-PermissionsBoundary"
#: Default lease table name (scripts/test_pool/lease_table.yml).
DEFAULT_LEASE_TABLE = "test-account-pool-leases"
#: Per-user state: the manifest, the provider config, sweep reports.
STATE_DIR = Path.home() / ".idp-test-pool"
#: Where create_accounts.py records the accounts it created.
DEFAULT_MANIFEST = STATE_DIR / "accounts.json"
#: Optional config file naming the account provider (see providers.py).
DEFAULT_CONFIG = STATE_DIR / "config.json"
#: AWS profile name a lease writes for pool account ``n``.
PROFILE_NAME_FORMAT = "idp-pool-{n}"

#: The maximum length AWS accepts for an account's root email address.
MAX_ACCOUNT_EMAIL_LENGTH = 64
#: Shortest description handed to a provider; some account systems require 21+.
MIN_DESCRIPTION_LENGTH = 21

_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_ALIAS_RE = re.compile(r"^[a-z][a-z0-9]{1,31}$")


def validate_alias(alias: str) -> str:
    if not _ALIAS_RE.match(alias or ""):
        raise ValueError(
            f"alias {alias!r} must be lower-case letters and digits, starting "
            "with a letter (your user name)"
        )
    return alias


def derive_email(base: str, alias: str, n: int) -> str:
    """Plus-address ``base`` for pool account ``n``: ``me@x.com`` -> ``me+<alias>-idp-test-<n>@x.com``.

    Every account needs its own root email address; plus-addressing gives each one
    a distinct address that still delivers to the developer's own mailbox. Refuses
    an address that is already plus-addressed (the derived tag would be ambiguous),
    one that is not a single ``local@domain``, and a result longer than AWS accepts.
    """
    validate_alias(alias)
    if n < 1:
        raise ValueError(f"account number must be 1 or more, got {n}")
    if not isinstance(base, str) or base.count("@") != 1:
        raise ValueError(f"{base!r} is not an email address of the form local@domain")
    base = base.strip()
    local, domain = base.split("@")
    if not local or not domain or "." not in domain or " " in base:
        raise ValueError(f"{base!r} is not an email address of the form local@domain")
    if "+" in local:
        raise ValueError(
            f"{base!r} is already plus-addressed; give the plain address and the "
            "tool adds the +tag itself"
        )
    tag = f"{alias}-idp-test-{n}"
    if not _TAG_RE.match(tag):
        raise ValueError(f"derived tag {tag!r} is not a valid address tag")
    email = f"{local}+{tag}@{domain.lower()}"
    if len(email) > MAX_ACCOUNT_EMAIL_LENGTH:
        raise ValueError(
            f"derived address {email!r} is {len(email)} characters; AWS accepts at "
            f"most {MAX_ACCOUNT_EMAIL_LENGTH}"
        )
    return email


def account_title(alias: str, n: int) -> str:
    validate_alias(alias)
    return f"{alias}-idp-test-{n}"


def account_description(alias: str, n: int) -> str:
    description = (
        f"Personal test account {n} of {alias} for live tests of the GenAI IDP "
        "accelerator (test-account pool)"
    )
    assert len(description) >= MIN_DESCRIPTION_LENGTH
    return description


def profile_name(n: int) -> str:
    return PROFILE_NAME_FORMAT.format(n=n)


_ROLE_ARN_RE = re.compile(r"^arn:aws[a-z-]*:iam::\d{12}:role/[\w+=,.@/-]{1,512}$")


def validate_role_arn(arn: str) -> str:
    """A trust policy must name a role ARN, never an assumed-role session ARN."""
    if ":assumed-role/" in (arn or ""):
        raise ValueError(
            f"{arn!r} is an assumed-role session ARN. Give the role's own ARN, "
            "arn:aws:iam::<account>:role/<path/><name>; `aws iam get-role` prints it."
        )
    if not _ROLE_ARN_RE.match(arn or ""):
        raise ValueError(f"{arn!r} is not an IAM role ARN")
    return arn


_MARKER_RE = re.compile(r"^(?P<indent>\s*)Default: .*# render: (?P<name>\w+)\s*$")


def template_markers(text: str) -> List[str]:
    return [m.group("name") for m in map(_MARKER_RE.match, text.splitlines()) if m]


def render_template(text: str, values: Mapping[str, Any]) -> str:
    """Replace the Default of every ``# render: <Name>`` line with ``values[Name]``.

    Refuses a marker with no value and a value with no marker, so a renamed
    parameter cannot leave an account with an empty trust principal.
    """
    markers = template_markers(text)
    missing = [m for m in markers if m not in values]
    unused = [k for k in values if k not in markers]
    if missing or unused:
        raise ValueError(
            f"template markers and values disagree: no value for {missing}, "
            f"no marker for {unused}"
        )
    out = []
    for line in text.splitlines():
        m = _MARKER_RE.match(line)
        if m:
            value = json.dumps(str(values[m.group("name")]))
            line = f"{m.group('indent')}Default: {value}  # rendered"
        out.append(line)
    return "\n".join(out) + "\n"


def load_manifest(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return list(data.get("accounts", []))


def save_manifest(path: Path, accounts: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"accounts": accounts}, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


def ci_role_arn(
    account_id: str, role_name: str = DEFAULT_CI_ROLE_NAME, partition: str = "aws"
) -> str:
    return f"arn:{partition}:iam::{account_id}:role/{role_name}"
