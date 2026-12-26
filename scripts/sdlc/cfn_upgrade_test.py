#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Deploy the newest published release with CloudFormation, install one of its
extensions, seed it, upgrade it in place to the build under test in the order the
migration page gives, prove the order is enforced and nothing was lost, and tear it
down.

WHAT IT PROVES
--------------
The customer path of ``docs/migration-v0618-to-v070.md`` ("Upgrade order"), end to
end, with an extension installed:

1. a stack of the newest published release (its version-pinned
   ``idp-main_<version>.yaml``) and that release's published extension
   (``docs-by-status``, the Sample: Document Status extension) are deployed;
2. one document is processed, an Admin user is created and a configuration
   profile of the test's own is saved;
3. updating the main stack FIRST is refused: ``idp-cli upgrade check`` names the
   extension stack and every changing export it imports, and a direct
   CloudFormation update (what the console submits) is refused by
   ``ImageBootstrapPreflight`` naming the same, before any function or custom
   resource other than the image bootstrap's own is touched, and rolls back to
   ``UPDATE_ROLLBACK_COMPLETE`` with the extension still working;
4. the extension is updated to the build's version (from the build's own publish),
   then the main stack, with ``idp-cli deploy``;
5. ``idp-cli upgrade check`` passes afterwards, the integration suite's Step 3
   processes ``lending_package.pdf``, and the extension is still registered and
   answering, the seeded document, user and profile are still there, no function
   carries the upgrade shim, and both ``UpgradeNeutraliser`` resources (the main
   stack's and the extension's) ran in this run's updates, the main one shimming as
   many functions as the pre-update check said it would.

When the build's ``ImageBootstrapPreflight`` changes no export the published
extension imports (a release pair where nothing has to be updated first), step 3 is
recorded as not applicable rather than failed; the release pair is in the summary.

WHAT IT DOES NOT COVER
----------------------
* The per-section comparison of extracted values before and after the upgrade
  (release-validation tier E does that on the published pair).
* Any other extension, a stack of the customer's own importing an export, a stack
  older than the newest release, and the headless and GovCloud templates.
* The web UI's Update link for the extension: the extension is updated with
  ``idp-feature-cli deploy``, which updates the same stack.

SAFETY
------
One stack name. Everything the teardown deletes is the stack of that name, its
extension stack (``<stack>-feature-<id>``) and the staged copy of the extension
template this run wrote. Preflight refuses a name anything already holds (the
same inventory the leftover check reads), and no teardown runs unless this
invocation's preflight passed and the run created something; ``--teardown-only``
checks the same. The CloudFormation service role (``--role-arn``) and its boundary
belong to the caller, are never deleted here, and are left out of the leftover
check. The Admin user's password lives only in ``<work-dir>/secrets.json``; every
file the run writes is owner-only (umask 077).

USAGE
-----
    make stacktest-cfn-upgrade STACK_NAME=cfnup1 TO_TEMPLATE_URL=<build idp-main.yaml>

    python3 scripts/sdlc/cfn_upgrade_test.py --stack-name cfnup1 \\
        --to-template-url <url> [--from-version 0.6.18] [--role-arn <arn> \\
        --permissions-boundary-arn <arn>] --work-dir <dir> [--resume] [--keep]

Budget about an hour and a half. One run from 0.6.18 took 78 minutes: the first
deploy 29, the refused update and its rollback 3, the extension update 2, the
main update 18, Step 3 2, and the two deletes 14; the rest is seconds to a few
minutes each. Each stack operation is allowed far longer (``stack_timeout``).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urlparse

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

import terraform_migration_test as tmt  # noqa: E402

PhaseFailed = tmt.PhaseFailed

PHASES = (
    "preflight",
    "deploy-from",
    "install-extension",
    "seed",
    "premature-update",
    "update-extension",
    "update-main",
    "upgrade-check-after",
    "step3",
    "verify",
    "delete-extension",
    "delete-main",
    "sweep",
    "leftover-check",
)

#: Phases after which the deployment's own resources are gone.
TEARDOWN_PHASES = ("delete-extension", "delete-main", "sweep", "leftover-check")

#: The extension the run installs: the Sample: Document Status extension
#: (``feature-platform/sample-feature``). Every release publishes it, its install
#: is seven resources on 0.6.18, and its API answers a signed-in request with the
#: document counts of the host's tracking table, which is the working check.
DEFAULT_EXTENSION_ID = "docs-by-status"

#: The profile the seed saves and verify reads back. A profile of the test's own,
#: because an upgrade re-saves ``default`` from the release by design
#: (docs/configuration-profiles.md, "Stack Upgrades and Profile Independence").
EDITED_PROFILE = "cfnup-edited"

#: The upgrade shim (``idp_sdk._core.upgrade``, spelled here because ``_core`` is
#: off limits outside the SDK): a shimmed function's handler starts with the module
#: and one of its layers is ``<stack>-idp-upgrade-shim``.
SHIM_HANDLER_PREFIX = "idp_upgrade_shim."
SHIM_LAYER_SUFFIX = "-idp-upgrade-shim"

#: The resources a refused update may complete before ``ImageBootstrapPreflight``
#: refuses it (docs/migration-v0618-to-v070.md: it "runs before every function and
#: custom resource except the image bootstrap's own function and the key check").
PREFLIGHT_PREDECESSORS = frozenset(
    (
        "ImageBootstrapFunction",
        "ImageBootstrapPreflight",
        "CustomerManagedKmsKeyCheckG2",
    )
)
#: The resource types the preflight runs ahead of: every function and custom
#: resource.
GUARDED_RESOURCE_TYPES = (
    "AWS::Lambda::Function",
    "AWS::CloudFormation::CustomResource",
)
#: The text ``ImageBootstrapPreflight`` ends its refusal with
#: (``idp_sdk/_core/image_bootstrap_handler.py``, ``preflight``).
PREFLIGHT_NOTHING_CHANGED = "Nothing was changed."
#: The note ``idp-cli upgrade check`` prints when it cannot call ListImports
#: (``idp_sdk._core.upgrade.check``).
IMPORTERS_UNLISTED = (
    "the importers of the exports this release changes cannot be listed"
)
#: ``idp-cli upgrade check``'s line naming how many previous-release functions the
#: update will shim (``UpgradePlan.lines``).
_TO_SHIM_RE = re.compile(r"The update replaces (\d+) previous-release functions")
#: The neutraliser's log record of a forward run (``log_report("neutralise", ...)``
#: in ``src/lambda/upgrade_neutraliser/index.py``).
_NEUTRALISE_RECORD_RE = re.compile(r"neutralise: (\{.*\})\s*$", re.DOTALL)
_VERSION_IN_DESCRIPTION_RE = re.compile(r"\(v(\d+\.\d+\.\d+(?:[.\w-]*)?)\)")
_STACK_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]*$")
#: ImageBootstrapPreflight refuses a longer name on a new stack (StackNameMaxLength).
STACK_NAME_MAX = 25
STABLE_FAILED = ("CREATE_FAILED", "UPDATE_FAILED", "DELETE_FAILED")


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def validate_stack_name(name: str) -> List[str]:
    """Reasons the stack name cannot be used; empty when it can."""
    problems = []
    if not _STACK_NAME_RE.match(name or ""):
        problems.append(
            f"the stack name {name!r} must be letters, digits and hyphens, starting "
            "with a letter"
        )
    if len(name or "") > STACK_NAME_MAX:
        problems.append(
            f"the stack name {name!r} is longer than {STACK_NAME_MAX} characters, "
            "which ImageBootstrapPreflight refuses"
        )
    return problems


def stored_name_problems(ctx: Dict[str, Any], stack_name: str) -> List[str]:
    """Why this invocation's name differs from the one the work directory recorded.
    A teardown deletes by that name, so a mismatch must refuse rather than
    overwrite it."""
    stored = ctx.get("stackName")
    if stored and stored != stack_name:
        return [
            f"stackName is {stack_name!r} here but {stored!r} in this work "
            "directory's run"
        ]
    return []


def s3_location(url: str) -> Tuple[str, str]:
    """``(bucket, key)`` of an S3 HTTPS URL, path-style or virtual-hosted; raises
    ValueError for anything else."""
    parsed = urlparse(url or "")
    host = parsed.netloc.split(":", 1)[0]
    parts = [unquote(p) for p in parsed.path.split("/") if p]
    if parsed.scheme != "https" or not host.endswith(".amazonaws.com"):
        raise ValueError(f"{url!r} is not an S3 HTTPS URL")
    if host.startswith(("s3.", "s3-")):
        if len(parts) < 2:
            raise ValueError(f"{url!r} names no bucket and key")
        return parts[0], "/".join(parts[1:])
    marker = host.find(".s3.")
    if marker <= 0 or not parts:
        raise ValueError(f"{url!r} is not an S3 HTTPS URL")
    return host[:marker], "/".join(parts)


def extension_template_url(main_template_url: str, feature_id: str) -> str:
    """The extension template a publish wrote beside ``main_template_url``:
    ``<prefix>/extensions/<id>/template.yaml``, version-free
    (``_upload_sample_feature_artifacts`` in ``idp_sdk/_core/publish.py``)."""
    base = main_template_url.rpartition("/")[0]
    return f"{base}/extensions/{feature_id}/template.yaml"


def template_version(template: Dict[str, Any]) -> Optional[str]:
    """The release a main template's Description names (``(v0.6.18)``)."""
    match = _VERSION_IN_DESCRIPTION_RE.search(str(template.get("Description") or ""))
    return match.group(1) if match else None


def changing_export_suffixes(template: Dict[str, Any]) -> List[str]:
    """The exports a main template's ``ImageBootstrapPreflight`` says the release
    changes, without the ``${AWS::StackName}-`` they are named under."""
    resource = (template.get("Resources") or {}).get("ImageBootstrapPreflight") or {}
    out = []
    for item in (resource.get("Properties") or {}).get(
        "ExportsChangingThisRelease"
    ) or []:
        text = item.get("Fn::Sub") if isinstance(item, dict) else item
        if isinstance(text, str) and text.startswith("${AWS::StackName}-"):
            out.append(text[len("${AWS::StackName}-") :])
    return sorted(set(out))


def _walk(value: Any) -> Iterable[Any]:
    yield value
    if isinstance(value, dict):
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)


def imported_export_suffixes(template: Dict[str, Any]) -> List[str]:
    """The host exports an extension template imports, without the
    ``${MainStackName}-`` they are named under."""
    out = set()
    for node in _walk(template.get("Resources") or {}):
        if not isinstance(node, dict) or "Fn::ImportValue" not in node:
            continue
        value = node["Fn::ImportValue"]
        text = value.get("Fn::Sub") if isinstance(value, dict) else value
        if isinstance(text, str) and text.startswith("${MainStackName}-"):
            out.add(text[len("${MainStackName}-") :])
    return sorted(out)


def expected_importers(
    extension_template: Dict[str, Any], main_template: Dict[str, Any]
) -> List[str]:
    """The changing exports of ``main_template`` that ``extension_template``
    imports: what the premature update must be refused for."""
    return sorted(
        set(imported_export_suffixes(extension_template))
        & set(changing_export_suffixes(main_template))
    )


def output_value(template: Dict[str, Any], name: str) -> Optional[str]:
    value = ((template.get("Outputs") or {}).get(name) or {}).get("Value")
    return value if isinstance(value, str) else None


def previous_value_parameters(
    current: Sequence[str], declared: Sequence[str]
) -> List[Dict[str, Any]]:
    """The Parameters of a console-style update: every parameter the stack has and
    the new template still declares keeps its value; a parameter the new template
    dropped is left out, and one it added takes its default. The same rule
    ``idp-cli deploy`` applies to an update it is given no values for."""
    keep = set(declared)
    return [
        {"ParameterKey": key, "UsePreviousValue": True}
        for key in current
        if key in keep
    ]


def plain(text: str) -> str:
    """Text with its whitespace runs collapsed, so a wrapped line still matches."""
    return " ".join((text or "").split())


def upgrade_check_verdict(
    text: str,
    exit_code: int,
    stack_name: str,
    extension_stack: str,
    exports: Sequence[str],
) -> Dict[str, Any]:
    """What ``idp-cli upgrade check`` said about the premature update.

    ``refused`` is whether it exited non-zero; ``named`` lists the expected exports
    it named as imported by the extension stack; ``unlisted`` is whether it said it
    could not list the importers (the caller lacks ``cloudformation:ListImports``),
    in which case it cannot have named them."""
    flat = plain(text)
    named = [
        e
        for e in exports
        if f"{stack_name}-{e} is imported by" in flat
        and extension_stack
        in flat.split(f"{stack_name}-{e} is imported by", 1)[1].split(". ", 1)[0]
    ]
    return {
        "refused": exit_code != 0,
        "named": named,
        "missing": [e for e in exports if e not in named],
        "unlisted": IMPORTERS_UNLISTED in flat,
    }


def to_shim_count(text: str) -> Optional[int]:
    """How many previous-release functions ``idp-cli upgrade check`` said the update
    will shim; None when it printed no such line, so a changed wording is reported
    as that rather than as a count that does not match."""
    match = _TO_SHIM_RE.search(plain(text))
    return int(match.group(1)) if match else None


def guarded(resource_type: str) -> bool:
    """Whether ``ImageBootstrapPreflight`` runs ahead of a resource of this type:
    every function and every custom resource."""
    return resource_type in GUARDED_RESOURCE_TYPES or resource_type.startswith(
        "Custom::"
    )


def _event_time(event: Dict[str, Any]) -> datetime:
    stamp = event["Timestamp"]
    if isinstance(stamp, str):
        stamp = datetime.fromisoformat(stamp)
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def premature_update_problems(
    events: Sequence[Dict[str, Any]],
    stack_name: str,
    extension_stack: str,
    exports: Sequence[str],
) -> List[str]:
    """Why a refused update's events do not show the refusal the migration page
    promises; empty when they do.

    ``events`` are the stack's own events of that update, in any order. The first
    resource failure must be ``ImageBootstrapPreflight``'s, its reason must name
    every expected export as imported by the extension stack and end with
    ``Nothing was changed.``, no function or custom resource other than the image
    bootstrap's own may have completed before the rollback started, and the stack
    must have reached ``UPDATE_ROLLBACK_COMPLETE``."""
    ordered = sorted(events, key=_event_time)
    problems = []
    stack_events = [e for e in ordered if e.get("LogicalResourceId") == stack_name]
    rollback_at = next(
        (
            _event_time(e)
            for e in stack_events
            if e.get("ResourceStatus") == "UPDATE_ROLLBACK_IN_PROGRESS"
        ),
        None,
    )
    if not any(
        e.get("ResourceStatus") == "UPDATE_ROLLBACK_COMPLETE" for e in stack_events
    ):
        problems.append("the stack did not reach UPDATE_ROLLBACK_COMPLETE")
    failures = [
        e
        for e in ordered
        if e.get("LogicalResourceId") != stack_name
        and e.get("ResourceStatus") in STABLE_FAILED
        and (rollback_at is None or _event_time(e) <= rollback_at)
    ]
    if not failures:
        problems.append("no resource failed before the rollback")
        return problems
    first = failures[0]
    if first.get("LogicalResourceId") != "ImageBootstrapPreflight":
        problems.append(
            f"the first resource to fail was {first.get('LogicalResourceId')} "
            f"({plain(first.get('ResourceStatusReason') or '')[:300]}), not "
            "ImageBootstrapPreflight"
        )
    else:
        reason = plain(first.get("ResourceStatusReason") or "")
        for export in exports:
            listed = f"{stack_name}-{export} is imported by"
            if (
                listed not in reason
                or extension_stack
                not in reason.split(listed, 1)[1].split(";", 1)[0].split(". ", 1)[0]
            ):
                problems.append(
                    f"ImageBootstrapPreflight's refusal does not name {extension_stack} "
                    f"as importing {stack_name}-{export}: {reason[:400]}"
                )
        if PREFLIGHT_NOTHING_CHANGED not in reason:
            problems.append(
                f"ImageBootstrapPreflight's refusal does not say "
                f"{PREFLIGHT_NOTHING_CHANGED!r}: {reason[:400]}"
            )
    touched = sorted(
        {
            e["LogicalResourceId"]
            for e in ordered
            if guarded(e.get("ResourceType") or "")
            and e.get("ResourceStatus") in ("CREATE_COMPLETE", "UPDATE_COMPLETE")
            and e.get("LogicalResourceId") not in PREFLIGHT_PREDECESSORS
            and (rollback_at is None or _event_time(e) < rollback_at)
        }
    )
    if touched:
        problems.append(
            "functions or custom resources completed before the preflight refused "
            "the update: " + ", ".join(touched[:12])
        )
    return problems


def resource_ran(
    events: Sequence[Dict[str, Any]], logical_id: str, since: datetime
) -> Optional[str]:
    """The status ``logical_id`` completed with at or after ``since``, or None."""
    for event in sorted(events, key=_event_time):
        if (
            event.get("LogicalResourceId") == logical_id
            and event.get("ResourceStatus") in ("CREATE_COMPLETE", "UPDATE_COMPLETE")
            and _event_time(event) >= since
        ):
            return str(event["ResourceStatus"])
    return None


def neutraliser_shimmed(messages: Sequence[str]) -> Optional[int]:
    """How many functions the neutraliser's forward run shimmed, from its log
    record; None when no record is among ``messages``."""
    for message in messages:
        match = _NEUTRALISE_RECORD_RE.search(message or "")
        if not match:
            continue
        try:
            report = json.loads(match.group(1))
        except ValueError:
            continue
        shimmed = report.get("shimmed")
        if isinstance(shimmed, list):
            return len(shimmed)
    return None


def shimmed_functions(functions: Sequence[Dict[str, Any]], prefix: str) -> List[str]:
    """The functions named under ``prefix`` that carry the upgrade shim."""
    out = []
    for fn in functions:
        name = str(fn.get("FunctionName") or "")
        if not name.startswith(prefix):
            continue
        layers = [str(layer.get("Arn") or "") for layer in fn.get("Layers") or []]
        if str(fn.get("Handler") or "").startswith(SHIM_HANDLER_PREFIX) or any(
            f"{SHIM_LAYER_SUFFIX}:" in arn for arn in layers
        ):
            out.append(name)
    return sorted(out)


def owned_by_run(name: str, stack_name: str, lower: bool = False) -> bool:
    """Whether a resource name belongs to this run: the stack's own name or a name
    the stack, its nested stacks or its extension stack derive from it. The
    caller's service-role pre-stack, ``<stack>-iam``, and its boundary policy are
    not the run's."""
    stack = stack_name.lower() if lower else stack_name
    name = name.lower() if lower else name
    if name.startswith(f"{stack}-iam") or name == f"{stack}-PermissionsBoundary":
        return False
    return name == stack or name.startswith(f"{stack}-")


def owned_log_group(name: str, stack_name: str) -> bool:
    """Log groups the stack and its extension name after the stack:
    ``/<stack>/...``, ``/<stack>-feature-.../...``, ``/aws/lambda/<stack>-...`` and
    the generated ``<stack>-<LogicalId>-<suffix>``."""
    for prefix in ("/", "/aws/lambda/", "/aws/vendedlogs/", ""):
        if name.startswith(prefix):
            rest = name[len(prefix) :]
            if (
                rest.startswith(f"{stack_name}/")
                or rest.startswith(f"{stack_name}-")
                and not rest.startswith(f"{stack_name}-iam")
            ):
                return True
    return False


def summarise(result: Dict[str, Any]) -> str:
    """The run's verdict, findings first: a chat post or a job log keeps the start
    of a summary and cuts the rest."""
    lines = [f"CloudFormation upgrade test: {result['status']}"]
    lines.append(
        f"  stack {result['stackName']} in {result['region']}, "
        f"{result.get('fromVersion') or '?'} -> {result.get('toVersion') or '?'}"
    )
    lines.append(
        f"  extension {result.get('extensionId')} ({result.get('extensionStack')}), "
        f"{result.get('fromExtensionVersion') or '?'} -> "
        f"{result.get('toExtensionVersion') or '?'}"
    )
    for url in ("fromTemplateUrl", "toTemplateUrl", "toExtensionTemplateUrl"):
        lines.append(f"  {url}: {result.get(url)}")
    if result.get("findings"):
        lines.append("\nFindings:")
        lines += [f"  ✗ {f}" for f in result["findings"]]
    if result.get("previousFindings"):
        lines.append(
            f"\n(an earlier attempt in this work directory reported "
            f"{len(result['previousFindings'])} finding(s))"
        )
    if result.get("notes"):
        lines.append("\nNotes:")
        lines += [f"  ⚠ {n}" for n in result["notes"]]
    if result.get("premature"):
        lines.append(f"\nPremature main-stack update: {result['premature']}")
    if result.get("leftovers"):
        lines.append("\nLeftovers after teardown: " + ", ".join(result["leftovers"]))
    elif result.get("leftovers") == []:
        lines.append("\nLeftovers after teardown: 0")
    lines.append("\nPhases:")
    for p in result.get("phases", []):
        took = f"{p.get('seconds', 0) / 60:6.1f} min"
        lines.append(
            f"  {p['status']:<8} {took}  {p['phase']}"
            + (f"  - {p['detail']}" if p.get("detail") else "")
        )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------


@dataclass
class Settings:
    stack_name: str
    admin_email: str
    region: str
    work_dir: Path
    to_template_url: str
    to_extension_template_url: str
    from_version: Optional[str] = None
    extension_id: str = DEFAULT_EXTENSION_ID
    role_arn: Optional[str] = None
    permissions_boundary_arn: Optional[str] = None
    keep: bool = False
    resume: bool = False
    stop_after: Optional[str] = None
    teardown_only: bool = False
    expected_account: Optional[str] = None
    #: The upgrade creates the image release's roles before it deletes the
    #: previous release's, so for a while the stack holds both sets.
    min_role_headroom: int = 400
    document_timeout: int = 2400
    deadline_seconds: Optional[int] = None
    #: Seconds a stack operation the run starts itself may take.
    stack_timeout: int = 90 * 60
    #: The inherited plumbing reads these; this test has no state mirror and no
    #: Terraform variant.
    state_mirror: Optional[str] = field(default=None, init=False)
    variant: str = field(default=tmt.BASE_VARIANT, init=False)

    @property
    def new_name(self) -> str:
        return self.stack_name

    @property
    def old_name(self) -> str:
        return self.stack_name


class Run(tmt.Run):
    """One upgrade run, on the migration test's plumbing (the work directory and
    its context file, the ``idp-cli`` wrapper, the REST dispatcher client, the SRP
    sign-in, the tracking-table poll), with phases of its own."""

    @property
    def extension_stack(self) -> str:
        return f"{self.s.stack_name}-feature-{self.s.extension_id}"

    def env(self) -> Dict[str, str]:
        env = super().env()
        # Rich wraps at the terminal width, 80 without a terminal; the refusal
        # checks read whole sentences.
        env["COLUMNS"] = "4000"
        return env

    # -- plumbing ------------------------------------------------------------

    def idp_cli(
        self, *args: str, log: str, timeout: int = 3 * 3600, check: bool = True
    ) -> Tuple[int, Any]:
        """The inherited ``idp-cli`` wrapper, which appends the CLI's stdout to its
        log (``idp-cli deploy`` reports a failed stack on stdout), with this
        driver's shorter failure wording."""
        code, out = super().idp_cli(*args, log=log, timeout=timeout, check=False)
        if check and code != 0:
            raise PhaseFailed(
                f"idp-cli {' '.join(args[:2])} exited {code}; see logs/{log}; "
                f"last lines:\n{tmt.log_tail(self.work / 'logs' / log)}"
            )
        return code, out

    def read_s3_text(self, url: str) -> str:
        bucket, key = s3_location(url)
        body = self.boto("s3").get_object(Bucket=bucket, Key=key)["Body"].read()
        return body.decode("utf-8")

    def stack(self, name: Optional[str] = None) -> Optional[Dict[str, Any]]:
        try:
            return self.boto("cloudformation").describe_stacks(
                StackName=name or self.s.stack_name
            )["Stacks"][0]
        except Exception as e:  # noqa: BLE001 - classified below
            if "does not exist" in str(e):
                return None
            raise

    def stack_events(self, name: str, since: datetime) -> List[Dict[str, Any]]:
        out = []
        paginator = self.boto("cloudformation").get_paginator("describe_stack_events")
        for page in paginator.paginate(StackName=name):
            for event in page["StackEvents"]:
                if _event_time(event) < since:
                    return out
                out.append(event)
        return out

    def wait_stack(self, name: str, timeout: Optional[int] = None) -> str:
        """Poll until ``name`` is not in progress; its status, or DELETE_COMPLETE
        when it is gone."""
        deadline = time.monotonic() + (timeout or self.s.stack_timeout)
        while True:
            stack = self.stack(name)
            status = stack["StackStatus"] if stack else "DELETE_COMPLETE"
            if not status.endswith("_IN_PROGRESS"):
                return status
            if time.monotonic() > deadline:
                raise PhaseFailed(f"{name} is still {status} after the run's limit")
            time.sleep(20)

    def outputs(self, name: str) -> Dict[str, str]:
        stack = self.stack(name) or {}
        return {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs") or []}

    def feature_cli(self, *args: str, log: str) -> int:
        cmd = [
            sys.executable,
            "-c",
            "from idp_feature_sdk.cli import main; main()",
            "deploy",
            *args,
            "--host-stack-name",
            self.s.stack_name,
            "--region",
            self.s.region,
            "--wait",
        ]
        if self.s.role_arn:
            cmd += ["--role-arn", self.s.role_arn]
        if self.s.permissions_boundary_arn:
            cmd += ["--permissions-boundary-arn", self.s.permissions_boundary_arn]
        proc = self.sh(cmd, log, check=False)
        # The CLI reports on stdout; keep it beside its stderr for a failed phase.
        with (self.work / "logs" / log).open("a") as out:
            out.write(proc.stdout or "")
        return proc.returncode

    def upgrade_check(self, log: str) -> Tuple[int, str]:
        code, out = self.idp_cli(
            "upgrade",
            "check",
            "--stack-name",
            self.s.stack_name,
            "--region",
            self.s.region,
            "--template-url",
            self.s.to_template_url,
            log=log,
            check=False,
        )
        text = out if isinstance(out, str) else json.dumps(out)
        (self.work / "logs" / f"{log}.stdout").write_text(text)
        return code, text

    def admin_token(self) -> str:
        handles = self.ctx["handles"]
        admin = self.secrets()["admin"]
        return self.sign_in(
            handles["pool"], handles["client"], admin["username"], admin["password"]
        )

    def extension_state(self) -> Dict[str, Any]:
        """The host's record of the extension and one request to its API.

        ``row`` is the extension's ``listInstalledFeatures`` entry (None when it is
        not registered) and ``counts`` the ``GET /counts`` answer of its API, signed
        in as the seeded Admin; ``error`` says why either could not be read."""
        import urllib.error
        import urllib.request

        handles = self.ctx["handles"]
        token = self.admin_token()
        state: Dict[str, Any] = {"row": None, "counts": None, "error": None}
        listed = self.api(handles["api"], token, "listInstalledFeatures", {})
        rows = tmt._find_value(listed, None)
        if isinstance(rows, dict):
            rows = rows.get("listInstalledFeatures") or rows.get("items") or []
        state["row"] = next(
            (
                r
                for r in rows or []
                if isinstance(r, dict) and r.get("featureId") == self.s.extension_id
            ),
            None,
        )
        endpoint = self.outputs(self.extension_stack).get("FeatureApiEndpoint")
        if not endpoint:
            state["error"] = f"{self.extension_stack} has no FeatureApiEndpoint output"
            return state
        request = urllib.request.Request(
            f"{endpoint.rstrip('/')}/counts",
            headers={"Authorization": f"Bearer {token}"},
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as r:  # nosec B310 - the extension's own API
                state["counts"] = json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            state["error"] = f"GET /counts answered HTTP {e.code}: {e.read()[:300]!r}"
        except Exception as e:  # noqa: BLE001 - reported as the state
            state["error"] = f"GET /counts failed: {e}"
        return state

    def extension_problems(
        self, version: str, minimum_completed: int = 0
    ) -> Tuple[List[str], Dict[str, Any]]:
        """Why the extension is not registered at ``version`` and answering."""
        state = self.extension_state()
        problems = []
        row = state["row"]
        if not row:
            problems.append(
                f"{self.s.extension_id} is not in the host's listInstalledFeatures"
            )
        else:
            if row.get("installedVersion") != version:
                problems.append(
                    f"the host records {self.s.extension_id} at "
                    f"{row.get('installedVersion')!r}, not {version}"
                )
            if row.get("stackName") and row["stackName"] != self.extension_stack:
                problems.append(
                    f"the host records the extension's stack as {row['stackName']!r}"
                )
        if state["error"]:
            problems.append(state["error"])
        else:
            completed = ((state["counts"] or {}).get("counts") or {}).get("COMPLETED")
            if not isinstance(completed, int) or completed < minimum_completed:
                problems.append(
                    f"the extension's API counts {completed!r} COMPLETED documents, "
                    f"expected at least {minimum_completed}"
                )
        return problems, state

    def inventory(self) -> List[str]:
        """Everything in the account and Region named for this run, or a line
        saying a kind could not be listed. The same reads preflight and the
        leftover check make."""
        found: List[str] = []
        stack = self.s.stack_name

        def listing(kind: str, fn) -> None:
            try:
                found.extend(f"{kind} {name}" for name in fn())
            except Exception as e:  # noqa: BLE001 - a listing that failed is a finding
                found.append(f"{kind}: could not be listed ({type(e).__name__}: {e})")

        def stacks():
            cf = self.boto("cloudformation")
            for page in cf.get_paginator("list_stacks").paginate():
                for s in page["StackSummaries"]:
                    if s["StackStatus"] != "DELETE_COMPLETE" and owned_by_run(
                        s["StackName"], stack
                    ):
                        yield f"{s['StackName']} ({s['StackStatus']})"

        def buckets():
            for b in self.boto("s3").list_buckets().get("Buckets") or []:
                if owned_by_run(b["Name"], stack, lower=True):
                    yield b["Name"]

        def log_groups():
            logs = self.boto("logs")
            seen = set()
            for prefix in (
                f"/{stack}",
                f"/aws/lambda/{stack}-",
                f"/aws/vendedlogs/{stack}-",
                f"{stack}-",
            ):
                for page in logs.get_paginator("describe_log_groups").paginate(
                    logGroupNamePrefix=prefix
                ):
                    for g in page["logGroups"]:
                        name = g["logGroupName"]
                        if owned_log_group(name, stack) and name not in seen:
                            seen.add(name)
                            yield name

        def tables():
            ddb = self.boto("dynamodb")
            for page in ddb.get_paginator("list_tables").paginate():
                for name in page["TableNames"]:
                    if owned_by_run(name, stack):
                        yield name

        def functions():
            lam = self.boto("lambda")
            for page in lam.get_paginator("list_functions").paginate():
                for fn in page["Functions"]:
                    if owned_by_run(fn["FunctionName"], stack):
                        yield fn["FunctionName"]

        def roles():
            iam = self.boto("iam")
            for page in iam.get_paginator("list_roles").paginate():
                for role in page["Roles"]:
                    if owned_by_run(role["RoleName"], stack):
                        yield role["RoleName"]

        def pools():
            cognito = self.boto("cognito-idp")
            token = None
            while True:
                kwargs: Dict[str, Any] = {"MaxResults": 60}
                if token:
                    kwargs["NextToken"] = token
                page = cognito.list_user_pools(**kwargs)
                for pool in page.get("UserPools") or []:
                    if owned_by_run(pool["Name"], stack):
                        yield f"{pool['Name']} ({pool['Id']})"
                token = page.get("NextToken")
                if not token:
                    return

        for kind, fn in (
            ("stack", stacks),
            ("bucket", buckets),
            ("log group", log_groups),
            ("table", tables),
            ("function", functions),
            ("role", roles),
            ("user pool", pools),
        ):
            listing(kind, fn)
        return found

    def identity_problems(self) -> List[str]:
        problems = validate_stack_name(self.s.stack_name)
        problems += stored_name_problems(self.ctx, self.s.stack_name)
        account = self.boto("sts").get_caller_identity()["Account"]
        if self.ctx.get("account") and self.ctx["account"] != account:
            problems.append(
                f"credentials are for account {account}, but this work directory's "
                f"run was in {self.ctx['account']}"
            )
        if self.s.expected_account and account != self.s.expected_account:
            problems.append(
                f"credentials are for account {account}, not {self.s.expected_account}"
            )
        self._account = account
        return problems

    def note(self, text: str) -> None:
        notes = self.ctx.setdefault("notes", [])
        if text not in notes:
            notes.append(text)
        print(f"  ⚠ {text}", flush=True)

    # -- phases ----------------------------------------------------------------

    def phase_preflight(self) -> str:
        self.preflight_passed = False
        problems = self.identity_problems()
        if problems:
            raise PhaseFailed("; ".join(problems))
        self.ctx["account"] = self._account
        summary = self.boto("iam").get_account_summary()["SummaryMap"]
        headroom = summary["RolesQuota"] - summary["Roles"]
        if headroom < self.s.min_role_headroom:
            raise PhaseFailed(
                f"only {headroom} IAM roles below the account quota; the run needs "
                f"about {self.s.min_role_headroom}"
            )

        import codebuild_deployment as cbd

        if "source" not in self.ctx:
            self.ctx["source"] = cbd.resolve_cfn_upgrade_from(
                self.s.region, self.s.extension_id, version=self.s.from_version
            )
        source = self.ctx["source"]
        if self.s.from_version and source["version"] != self.s.from_version:
            raise PhaseFailed(
                f"this work directory's run upgrades from {source['version']}, not "
                f"{self.s.from_version}"
            )

        from idp_feature_sdk.host_values import load_template_text

        to_main = load_template_text(self.read_s3_text(self.s.to_template_url))
        to_ext = load_template_text(self.read_s3_text(self.s.to_extension_template_url))
        from_ext = load_template_text(source["extension"]["template_text"])
        to_version = template_version(to_main)
        to_ext_version = output_value(to_ext, "InstalledVersion")
        if not to_version:
            raise PhaseFailed(
                f"{self.s.to_template_url}'s Description names no release version"
            )
        if not to_ext_version:
            raise PhaseFailed(
                f"{self.s.to_extension_template_url} has no InstalledVersion output"
            )
        if to_version == source["version"]:
            raise PhaseFailed(
                f"the build's template is release {to_version}, the same as the "
                "published release, so there is no upgrade"
            )
        self.ctx.update(
            fromVersion=source["version"],
            fromTemplateUrl=source["template_url"],
            fromExtensionVersion=source["extension"]["version"],
            toVersion=to_version,
            toExtensionVersion=to_ext_version,
            expectedImporters=expected_importers(from_ext, to_main),
            changingExports=changing_export_suffixes(to_main),
            toParameters=sorted((to_main.get("Parameters") or {}).keys()),
        )
        if not self.ctx.get("deployStarted"):
            clashes = self.inventory()
            if clashes:
                raise PhaseFailed(
                    "resources already carrying this run's name exist or could not "
                    "be listed, so the teardown could reach something this run did "
                    "not create: " + ", ".join(clashes[:10])
                )
        self.preflight_passed = True
        expected = ", ".join(self.ctx["expectedImporters"]) or "none"
        return (
            f"account ok, {headroom} roles of headroom, {source['version']} -> "
            f"{to_version}; {self.s.extension_id} {source['extension']['version']} -> "
            f"{to_ext_version}; changing exports the extension imports: {expected}"
        )

    def phase_deploy_from(self) -> str:
        self.ctx["deployStarted"] = True
        self.ctx["created"] = True
        self.save()
        if self.stack() is None:
            args = [
                "deploy",
                "--stack-name",
                self.s.stack_name,
                "--region",
                self.s.region,
                "--template-url",
                self.ctx["fromTemplateUrl"],
                "--admin-email",
                self.s.admin_email,
                "--wait",
            ]
            if self.s.role_arn:
                args += ["--role-arn", self.s.role_arn]
            if self.s.permissions_boundary_arn:
                args += [
                    "--parameters",
                    f"PermissionsBoundaryArn={self.s.permissions_boundary_arn}",
                ]
            self.idp_cli(*args, log="deploy-from.log", check=False)
        status = self.wait_stack(self.s.stack_name)
        stack = self.stack() or {}
        if status != "CREATE_COMPLETE":
            raise PhaseFailed(
                f"the first deploy ended {status}; see logs/deploy-from.log; last "
                f"lines:\n{tmt.log_tail(self.work / 'logs' / 'deploy-from.log')}"
            )
        deployed = template_version(stack)
        if deployed != self.ctx["fromVersion"]:
            raise PhaseFailed(
                f"the stack's description names {deployed!r}, not "
                f"{self.ctx['fromVersion']}"
            )
        self.ctx["handles"] = self.new_handles()
        return f"{deployed} CREATE_COMPLETE"

    def phase_install_extension(self) -> str:
        source = self.ctx["source"]["extension"]
        # The verified bytes, staged beside the build's own artifacts, so the stack
        # is created from exactly what preflight checked even if the release
        # bucket's version-free template moves on meanwhile.
        bucket, key = s3_location(self.s.to_template_url)
        staged_key = (
            f"{key.rpartition('/')[0]}/cfn-upgrade-from/{self.s.stack_name}/"
            f"extensions/{self.s.extension_id}/template.yaml"
        )
        self.boto("s3").put_object(
            Bucket=bucket,
            Key=staged_key,
            Body=source["template_text"].encode("utf-8"),
            ContentType="application/x-yaml",
        )
        self.ctx["stagedTemplate"] = {"bucket": bucket, "key": staged_key}
        self.ctx["extensionStarted"] = True
        self.save()
        staged = f"https://s3.{self.s.region}.amazonaws.com/{bucket}/{staged_key}"
        code = self.feature_cli(
            "--template-url",
            staged,
            "--bucket-basename",
            source["artifact_bucket"],
            log="install-extension.log",
        )
        status = self.wait_stack(self.extension_stack)
        if code != 0 or status != "CREATE_COMPLETE":
            raise PhaseFailed(
                f"idp-feature-cli deploy exited {code} and {self.extension_stack} is "
                f"{status}; see logs/install-extension.log; last lines:\n"
                f"{tmt.log_tail(self.work / 'logs' / 'install-extension.log')}"
            )
        installed = self.outputs(self.extension_stack).get("InstalledVersion")
        if installed != source["version"]:
            raise PhaseFailed(
                f"{self.extension_stack} reports InstalledVersion {installed!r}, not "
                f"{source['version']}"
            )
        return f"{self.extension_stack} CREATE_COMPLETE at {installed}"

    def phase_seed(self) -> str:
        import codebuild_deployment as cbd

        handles = self.ctx["handles"]
        if not (handles.get("pool") and handles.get("client") and handles.get("api")):
            raise PhaseFailed(f"the stack's outputs are incomplete: {handles}")
        cognito, s3 = self.boto("cognito-idp"), self.boto("s3")
        sec = self.secrets()
        admin = sec.get("admin") or {
            "username": f"cfnup-{self.s.stack_name.lower()}-admin@example.com",
            "password": tmt.make_password(),
        }
        self.save_secrets({"admin": admin})
        # Directly in Cognito, with the invitation suppressed: the stack's own
        # user creation sends an email the CI account's daily quota cannot spare
        # (scripts/tests/test_harness_user_invites.py).
        try:
            cognito.admin_create_user(
                UserPoolId=handles["pool"],
                Username=admin["username"],
                UserAttributes=[
                    {"Name": "email", "Value": admin["username"]},
                    {"Name": "email_verified", "Value": "true"},
                ],
                MessageAction="SUPPRESS",
            )
        except cognito.exceptions.UsernameExistsException:
            pass
        cognito.admin_set_user_password(
            UserPoolId=handles["pool"],
            Username=admin["username"],
            Password=admin["password"],
            Permanent=True,
        )
        cognito.admin_add_user_to_group(
            UserPoolId=handles["pool"], Username=admin["username"], GroupName="Admin"
        )
        token = self.admin_token()

        # One document, processed by the release being upgraded from.
        off = cbd.switch_off_review_routing(self.s.stack_name, self.s.region)
        if not off.get("success"):
            raise PhaseFailed(f"Review Routing could not be switched off: {off}")
        key = f"seed/{self.ctx['runId']}-{Path(tmt.NEW_DOCUMENT).name}"
        s3.upload_file(str(REPO_ROOT / tmt.NEW_DOCUMENT), handles["inputBucket"], key)
        status = self.wait_documents(handles["trackingTable"], [key])[key]
        if status != "COMPLETED":
            raise PhaseFailed(f"the seed document ended {status}")
        self.ctx["seedKey"] = key

        # A profile of the test's own, saved through the API as the web UI saves
        # one ("Save current edits as new profile").
        marker = f"cfn-upgrade-test {self.ctx['runId']}"
        updated = self.api(
            handles["api"],
            token,
            "updateConfiguration",
            {
                "versionName": EDITED_PROFILE,
                "customConfig": json.dumps({"saveAsVersion": True, "notes": marker}),
                "description": "saved by the CloudFormation upgrade test",
            },
        )
        if not tmt._success(updated):
            raise PhaseFailed(
                f"updateConfiguration answered {json.dumps(updated)[:400]}"
            )
        self.ctx["configMarker"] = marker
        saved = self.api(
            handles["api"], token, "getConfigVersion", {"versionName": EDITED_PROFILE}
        )
        if marker not in json.dumps(saved):
            raise PhaseFailed(
                f"the {EDITED_PROFILE!r} profile does not hold the marker it was "
                "saved with, before any upgrade"
            )

        problems, state = self.extension_problems(
            self.ctx["fromExtensionVersion"], minimum_completed=1
        )
        if problems:
            raise PhaseFailed(
                "the extension does not work on the release it was installed with: "
                + "; ".join(problems)
            )
        self.ctx["extensionBefore"] = state
        return (
            f"1 document COMPLETED, 1 Admin user, profile {EDITED_PROFILE!r} saved; "
            f"the extension answers ({state['counts'].get('total')} documents)"
        )

    def phase_premature_update(self) -> str:
        expected = self.ctx.get("expectedImporters") or []
        if not expected:
            self.ctx["premature"] = "not applicable"
            return (
                f"not applicable: the build changes no export {self.s.extension_id} "
                f"{self.ctx['fromExtensionVersion']} imports, so nothing has to be "
                "updated first"
            )
        stack_name, ext = self.s.stack_name, self.extension_stack

        # 1. The pre-flight a customer runs, and `idp-cli deploy` runs for them.
        code, text = self.upgrade_check("upgrade-check-before.log")
        verdict = upgrade_check_verdict(text, code, stack_name, ext, expected)
        self.ctx["prematureCheck"] = verdict
        problems = []
        check_tail = ""
        if verdict["unlisted"]:
            self.note(
                "idp-cli upgrade check could not list the importers of the changing "
                "exports (cloudformation:ListImports was refused to this identity), "
                "so it could not name the extension; only the stack's own preflight "
                "was checked for that"
            )
        elif not verdict["refused"]:
            problems.append(
                "idp-cli upgrade check passed an update that must wait for the "
                "extension; see logs/upgrade-check-before.log.stdout (last lines "
                "at the end)"
            )
            # The tail goes after every problem rather than inside this one, so a
            # compound failure still reads as a list of one-line problems.
            check_tail = tmt.log_tail(
                self.work / "logs" / "upgrade-check-before.log.stdout"
            )
        elif verdict["missing"]:
            problems.append(
                f"idp-cli upgrade check refused, but did not name {ext} as importing "
                + ", ".join(verdict["missing"])
            )

        # 2. A direct update, which is what the console submits: no pre-flight,
        # so the stack's own ImageBootstrapPreflight must refuse it.
        stack = self.stack() or {}
        if "prematureStartedAt" not in self.ctx:
            if stack.get("StackStatus") not in ("CREATE_COMPLETE", "UPDATE_COMPLETE"):
                raise PhaseFailed(
                    f"{stack_name} is {stack.get('StackStatus')} before the update"
                )
            started = datetime.now(timezone.utc) - timedelta(seconds=5)
            params = previous_value_parameters(
                [p["ParameterKey"] for p in stack.get("Parameters") or []],
                self.ctx["toParameters"],
            )
            self.ctx["prematureStartedAt"] = started.isoformat()
            self.save()
            self.boto("cloudformation").update_stack(
                StackName=stack_name,
                TemplateURL=self.s.to_template_url,
                Parameters=params,
                Capabilities=[
                    "CAPABILITY_IAM",
                    "CAPABILITY_NAMED_IAM",
                    "CAPABILITY_AUTO_EXPAND",
                ],
            )
        started = datetime.fromisoformat(self.ctx["prematureStartedAt"])
        status = self.wait_stack(stack_name)
        events = self.stack_events(stack_name, started)
        (self.work / "phases" / "premature-update-events.json").write_text(
            json.dumps(events, indent=1, default=str)
        )
        problems += premature_update_problems(events, stack_name, ext, expected)
        if status != "UPDATE_ROLLBACK_COMPLETE":
            problems.append(
                f"{stack_name} ended {status}, not UPDATE_ROLLBACK_COMPLETE"
            )
        after = self.stack() or {}
        if template_version(after) != self.ctx["fromVersion"]:
            problems.append(
                f"after the refusal the stack's description names "
                f"{template_version(after)!r}, not {self.ctx['fromVersion']}"
            )
        ext_problems, _ = self.extension_problems(
            self.ctx["fromExtensionVersion"], minimum_completed=1
        )
        problems += [f"after the refusal: {p}" for p in ext_problems]
        failed = next(
            (
                e
                for e in sorted(events, key=_event_time)
                if e.get("LogicalResourceId") == "ImageBootstrapPreflight"
                and e.get("ResourceStatus") in STABLE_FAILED
            ),
            None,
        )
        self.ctx["premature"] = (
            "refused by ImageBootstrapPreflight: "
            + plain((failed or {}).get("ResourceStatusReason") or "no reason")[:500]
        )
        if problems:
            raise PhaseFailed(
                "; ".join(problems)
                + (
                    "\nlast lines of logs/upgrade-check-before.log.stdout:\n"
                    + check_tail
                    if check_tail
                    else ""
                )
            )
        named = "named" if not verdict["unlisted"] else "not named (importers unlisted)"
        return (
            f"upgrade check refused ({named}); ImageBootstrapPreflight refused the "
            f"direct update naming {ext} for {', '.join(expected)}; "
            f"UPDATE_ROLLBACK_COMPLETE, the extension still answers"
        )

    def phase_update_extension(self) -> str:
        if "extensionUpdateStartedAt" not in self.ctx:
            self.ctx["extensionUpdateStartedAt"] = (
                datetime.now(timezone.utc) - timedelta(seconds=5)
            ).isoformat()
            self.save()
        started = datetime.fromisoformat(self.ctx["extensionUpdateStartedAt"])
        installed = self.outputs(self.extension_stack).get("InstalledVersion")
        code = 0
        if installed != self.ctx["toExtensionVersion"]:
            code = self.feature_cli(
                "--template-url",
                self.s.to_extension_template_url,
                log="update-extension.log",
            )
        status = self.wait_stack(self.extension_stack)
        if code != 0 or status != "UPDATE_COMPLETE":
            raise PhaseFailed(
                f"idp-feature-cli deploy exited {code} and {self.extension_stack} is "
                f"{status}; see logs/update-extension.log; last lines:\n"
                f"{tmt.log_tail(self.work / 'logs' / 'update-extension.log')}"
            )
        problems = []
        installed = self.outputs(self.extension_stack).get("InstalledVersion")
        if installed != self.ctx["toExtensionVersion"]:
            problems.append(
                f"{self.extension_stack} reports InstalledVersion {installed!r}, not "
                f"{self.ctx['toExtensionVersion']}"
            )
        events = self.stack_events(self.extension_stack, started)
        ran = resource_ran(events, "UpgradeNeutraliser", started)
        self.ctx["extensionNeutraliser"] = ran
        if not ran:
            problems.append(
                f"{self.extension_stack}'s UpgradeNeutraliser did not complete in this "
                "update"
            )
        ext_problems, _ = self.extension_problems(
            self.ctx["toExtensionVersion"], minimum_completed=1
        )
        problems += [
            f"on the {self.ctx['fromVersion']} host: {p}" for p in ext_problems
        ]
        if problems:
            raise PhaseFailed("; ".join(problems))
        return (
            f"{self.extension_stack} UPDATE_COMPLETE at {installed}; its "
            f"UpgradeNeutraliser {ran}; it answers on the {self.ctx['fromVersion']} host"
        )

    def phase_update_main(self) -> str:
        stack = self.stack() or {}
        if template_version(stack) != self.ctx["toVersion"]:
            code, text = self.upgrade_check("upgrade-check-ready.log")
            if code != 0:
                raise PhaseFailed(
                    "idp-cli upgrade check still refuses the update after the "
                    "extension was updated; see logs/upgrade-check-ready.log.stdout; "
                    "last lines:\n"
                    + tmt.log_tail(
                        self.work / "logs" / "upgrade-check-ready.log.stdout"
                    )
                )
            self.ctx["toShim"] = to_shim_count(text)
            self.ctx["mainUpdateStartedAt"] = (
                datetime.now(timezone.utc) - timedelta(seconds=5)
            ).isoformat()
            self.save()
            args = [
                "deploy",
                "--stack-name",
                self.s.stack_name,
                "--region",
                self.s.region,
                "--template-url",
                self.s.to_template_url,
                "--wait",
            ]
            if self.s.role_arn:
                args += ["--role-arn", self.s.role_arn]
            self.idp_cli(*args, log="update-main.log", check=False)
        status = self.wait_stack(self.s.stack_name)
        stack = self.stack() or {}
        if status != "UPDATE_COMPLETE":
            raise PhaseFailed(
                f"the update ended {status}; see logs/update-main.log; last lines:\n"
                f"{tmt.log_tail(self.work / 'logs' / 'update-main.log')}"
            )
        if template_version(stack) != self.ctx["toVersion"]:
            raise PhaseFailed(
                f"after the update the stack's description names "
                f"{template_version(stack)!r}, not {self.ctx['toVersion']}"
            )
        return (
            f"{self.ctx['fromVersion']} -> {self.ctx['toVersion']} UPDATE_COMPLETE "
            f"({self.ctx.get('toShim')} previous-release functions to shim)"
        )

    def phase_upgrade_check_after(self) -> str:
        code, text = self.upgrade_check("upgrade-check-after.log")
        if code != 0:
            refusals = "; ".join(
                line.strip()
                for line in text.splitlines()
                if line.strip().startswith("✗")
            )[:800]
            # With no "✗" line (the CLI's wording changed) the refusals are empty,
            # so the log's tail is what says why.
            raise PhaseFailed(
                "idp-cli upgrade check refuses the upgraded stack; see "
                f"logs/upgrade-check-after.log.stdout: {refusals}"
                + (
                    ""
                    if refusals
                    else "last lines:\n"
                    + tmt.log_tail(
                        self.work / "logs" / "upgrade-check-after.log.stdout"
                    )
                )
            )
        return "idp-cli upgrade check passes"

    def phase_step3(self) -> str:
        import codebuild_deployment as cbd

        off = cbd.switch_off_review_routing(self.s.stack_name, self.s.region)
        if not off.get("success"):
            raise PhaseFailed(f"Review Routing could not be switched off: {off}")
        outcome = cbd.test_step3_default_config(self.s.stack_name)
        if not outcome.get("success"):
            raise PhaseFailed(outcome.get("error") or "Step 3 failed")
        return "Step 3 (lending_package.pdf, default config) passed"

    def phase_verify(self) -> str:
        findings: List[str] = []
        handles = self.new_handles()
        before = self.ctx["handles"]
        for key in ("pool", "inputBucket", "trackingTable"):
            if handles.get(key) != before.get(key):
                findings.append(
                    f"the stack's {key} is {handles.get(key)!r} after the upgrade, not "
                    f"{before.get(key)!r}"
                )

        # The extension: still registered, at the build's version, answering, and
        # counting at least the documents it counted before the upgrade.
        answer_before = (self.ctx.get("extensionBefore") or {}).get("counts") or {}
        completed_before = (answer_before.get("counts") or {}).get("COMPLETED") or 1
        problems, state = self.extension_problems(
            self.ctx["toExtensionVersion"], minimum_completed=completed_before
        )
        findings += [f"extension: {p}" for p in problems]
        self.ctx["extensionAfter"] = state

        # The seeded document, user and profile.
        item = (
            self.boto("dynamodb")
            .get_item(
                TableName=handles["trackingTable"],
                Key={"PK": {"S": f"doc#{self.ctx['seedKey']}"}, "SK": {"S": "none"}},
                ConsistentRead=True,
            )
            .get("Item")
        )
        seed_status = (item or {}).get("ObjectStatus", {}).get("S")
        if seed_status != "COMPLETED":
            findings.append(f"the seeded document's tracking record is {seed_status!r}")
        outputs = self.outputs(self.s.stack_name)
        listed = self.boto("s3").list_objects_v2(
            Bucket=outputs.get("S3OutputBucketName", ""),
            Prefix=f"{self.ctx['seedKey']}/",
            MaxKeys=5,
        )
        if not listed.get("KeyCount"):
            findings.append(
                "the seeded document's results are not in the output bucket"
            )
        admin = self.secrets()["admin"]
        try:
            token = self.admin_token()
        except Exception as e:  # noqa: BLE001 - the finding is the failure
            findings.append(f"the seeded Admin cannot sign in with its password: {e}")
            token = None
        groups = self.boto("cognito-idp").admin_list_groups_for_user(
            UserPoolId=handles["pool"], Username=admin["username"]
        )["Groups"]
        if "Admin" not in {g["GroupName"] for g in groups}:
            findings.append("the seeded Admin is no longer in the Admin group")
        if token:
            config = self.api(
                handles["api"],
                token,
                "getConfigVersion",
                {"versionName": EDITED_PROFILE},
            )
            if self.ctx["configMarker"] not in json.dumps(config):
                findings.append(
                    f"the {EDITED_PROFILE!r} profile saved before the upgrade no "
                    "longer holds its marker"
                )

        # No function carries the upgrade shim: the previous release's are gone or
        # restored, the main stack's and the extension's alike.
        functions = []
        for page in self.boto("lambda").get_paginator("list_functions").paginate():
            functions += page["Functions"]
        shimmed = shimmed_functions(functions, f"{self.s.stack_name}-")
        if shimmed:
            findings.append(
                f"{len(shimmed)} functions still carry the upgrade shim: "
                + ", ".join(shimmed[:10])
            )

        # The main stack's neutraliser ran in this update and shimmed what the
        # pre-update check said it would.
        started = datetime.fromisoformat(self.ctx["mainUpdateStartedAt"])
        events = self.stack_events(self.s.stack_name, started)
        ran = resource_ran(events, "UpgradeNeutraliser", started)
        self.ctx["mainNeutraliser"] = ran
        if not ran:
            findings.append(
                "the main stack's UpgradeNeutraliser did not complete in the update"
            )
        shimmed_count = self.neutraliser_record(started)
        self.ctx["neutraliserShimmed"] = shimmed_count
        if shimmed_count is None:
            findings.append("the main stack's neutraliser logged no record of its run")
        elif self.ctx.get("toShim") is None:
            findings.append(
                "idp-cli upgrade check printed no count of functions to shim, so the "
                "neutraliser's count could not be compared with it"
            )
        elif shimmed_count != self.ctx.get("toShim"):
            findings.append(
                f"the neutraliser shimmed {shimmed_count} functions, and upgrade "
                f"check said the update would shim {self.ctx.get('toShim')}"
            )
        if not self.ctx.get("extensionNeutraliser"):
            findings.append("the extension's UpgradeNeutraliser did not run")

        if findings:
            raise PhaseFailed("; ".join(findings))
        return (
            f"extension registered at {self.ctx['toExtensionVersion']} and answering; "
            "seeded document, Admin and profile kept; no function shimmed; "
            f"neutraliser {ran}, shimmed {shimmed_count}"
        )

    def neutraliser_record(self, since: datetime) -> Optional[int]:
        """The neutraliser's own log record of its forward run, waited for: log
        delivery lags the invocation by up to a few minutes."""
        try:
            group = self.boto("cloudformation").describe_stack_resource(
                StackName=self.s.stack_name,
                LogicalResourceId="UpgradeNeutraliserFunctionLogGroup",
            )["StackResourceDetail"]["PhysicalResourceId"]
        except Exception as e:  # noqa: BLE001 - reported as no record
            self.note(f"the neutraliser's log group could not be found: {e}")
            return None
        logs = self.boto("logs")
        for _ in range(12):
            messages = []
            for page in logs.get_paginator("filter_log_events").paginate(
                logGroupName=group,
                startTime=int(since.timestamp() * 1000),
                filterPattern='"neutralise:"',
            ):
                messages += [e.get("message") or "" for e in page.get("events") or []]
            count = neutraliser_shimmed(messages)
            if count is not None:
                return count
            time.sleep(20)
        return None

    # -- teardown --------------------------------------------------------------

    def phase_delete_extension(self) -> str:
        if self.stack(self.extension_stack) is None:
            return f"{self.extension_stack} does not exist"
        self.boto("cloudformation").delete_stack(StackName=self.extension_stack)
        status = self.wait_stack(self.extension_stack)
        if status != "DELETE_COMPLETE":
            stack = self.stack(self.extension_stack) or {}
            raise PhaseFailed(
                f"{self.extension_stack} ended {status}: "
                f"{stack.get('StackStatusReason') or ''}"
            )
        return f"{self.extension_stack} deleted"

    def phase_delete_main(self) -> str:
        import codebuild_deployment as cbd

        if self.stack() is None:
            self.ctx["mainDeleted"] = True
            return f"{self.s.stack_name} does not exist"
        findings = cbd.cleanup_stack(
            {"stack_name": self.s.stack_name}, cleanup_iam=False
        )
        self.ctx["mainDeleted"] = bool(findings.stack_deleted)
        if findings:
            raise PhaseFailed("; ".join(str(f) for f in findings))
        return f"{self.s.stack_name} deleted with its retained buckets and key"

    def phase_sweep(self) -> str:
        done = []
        staged = self.ctx.get("stagedTemplate")
        if staged:
            self.boto("s3").delete_object(Bucket=staged["bucket"], Key=staged["key"])
            done.append("the staged extension template")
        # Log groups the stacks' functions wrote to after their groups were
        # deleted, named for this run only.
        if self.stack() is None and self.stack(self.extension_stack) is None:
            logs = self.boto("logs")
            for prefix in (
                f"/{self.s.stack_name}",
                f"/aws/lambda/{self.s.stack_name}-",
            ):
                for page in logs.get_paginator("describe_log_groups").paginate(
                    logGroupNamePrefix=prefix
                ):
                    for g in page["logGroups"]:
                        if owned_log_group(g["logGroupName"], self.s.stack_name):
                            logs.delete_log_group(logGroupName=g["logGroupName"])
                            done.append(g["logGroupName"])
        return f"{len(done)} removed" + (f": {', '.join(done[:8])}" if done else "")

    def phase_leftover_check(self) -> str:
        left = self.inventory()
        self.ctx["leftovers"] = left
        if left:
            raise PhaseFailed(
                f"{len(left)} resources still stand or could not be listed: "
                + ", ".join(left[:15])
            )
        return "nothing left"

    def emergency_teardown(self) -> None:
        print("⚠ a phase failed; tearing down", flush=True)
        if self.ctx.get("extensionStarted"):
            self._attempt("delete-extension")
        if self.ctx.get("deployStarted"):
            self._attempt("delete-main")
        self._attempt("sweep")
        self._attempt("leftover-check")

    # -- driver ----------------------------------------------------------------

    def execute(self) -> int:
        stored = stored_name_problems(self.ctx, self.s.stack_name)
        if stored:
            print("✗ " + "; ".join(stored), flush=True)
            return 2
        self.ctx.pop("leftovers", None)
        self.ctx.update(
            stackName=self.s.stack_name,
            region=self.s.region,
            toTemplateUrl=self.s.to_template_url,
            toExtensionTemplateUrl=self.s.to_extension_template_url,
        )
        failed = False
        stopped = False
        try:
            for name in PHASES:
                if name in self.ctx["completed"] and name != "preflight":
                    continue
                if name not in TEARDOWN_PHASES and self.past_deadline():
                    raise PhaseFailed(
                        f"the run's deadline passed before {name}; tearing down so "
                        "that the teardown fits the outer time limit"
                    )
                if name in TEARDOWN_PHASES and self.s.keep:
                    stopped = True
                    print("⏸ --keep: stopping before the teardown", flush=True)
                    break
                self.run_phase(name)
                if self.s.stop_after == name:
                    stopped = True
                    print(
                        f"⏸ stopped after {name}; rerun with --resume to continue",
                        flush=True,
                    )
                    break
        except Exception:  # noqa: BLE001 - recorded by run_phase
            failed = True
        finally:
            if failed and not self.s.keep:
                refusal = self.teardown_permitted()
                if refusal:
                    print(f"⚠ no teardown: {refusal}", flush=True)
                else:
                    self.emergency_teardown()
            self.write_result(failed, stopped)
        return 1 if failed or (self.ctx["findings"] and not stopped) else 0

    def teardown_only(self) -> int:
        problems = self.identity_problems()
        if not self.ctx.get("created"):
            problems.append("the work directory's run created nothing")
        if problems:
            print("✗ teardown refused: " + "; ".join(problems), flush=True)
            return 2
        self.preflight_passed = True
        self.ctx.pop("leftovers", None)
        self.emergency_teardown()
        left = self.ctx.get("leftovers")
        self.write_result(
            failed=bool(left) or left is None, stopped=False, name="teardown"
        )
        return 0 if left == [] else 1

    def write_result(self, failed: bool, stopped: bool, name: str = "result") -> None:
        status = (
            "FAIL"
            if failed or self.ctx["findings"]
            else ("STOPPED" if stopped else "PASS")
        )
        result = {
            "status": status,
            "runId": self.ctx["runId"],
            "stackName": self.s.stack_name,
            "region": self.s.region,
            "extensionId": self.s.extension_id,
            "extensionStack": self.extension_stack,
            "fromVersion": self.ctx.get("fromVersion"),
            "toVersion": self.ctx.get("toVersion"),
            "fromExtensionVersion": self.ctx.get("fromExtensionVersion"),
            "toExtensionVersion": self.ctx.get("toExtensionVersion"),
            "fromTemplateUrl": self.ctx.get("fromTemplateUrl"),
            "toTemplateUrl": self.s.to_template_url,
            "toExtensionTemplateUrl": self.s.to_extension_template_url,
            "expectedImporters": self.ctx.get("expectedImporters"),
            "premature": self.ctx.get("premature"),
            "toShim": self.ctx.get("toShim"),
            "neutraliserShimmed": self.ctx.get("neutraliserShimmed"),
            "mainDeleted": self.ctx.get("mainDeleted"),
            "phases": self.ctx["phases"],
            "findings": self.ctx["findings"],
            "notes": self.ctx.get("notes") or [],
            "previousFindings": self.ctx.get("previousFindings") or [],
            "leftovers": self.ctx.get("leftovers"),
        }
        (self.work / f"{name}.json").write_text(
            json.dumps(result, indent=1, default=str)
        )
        text = summarise(result)
        summary_file = "summary.txt" if name == "result" else f"{name}-summary.txt"
        (self.work / summary_file).write_text(text)
        print("\n" + text, flush=True)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def parse_args(argv: Optional[Sequence[str]] = None) -> Settings:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p.add_argument("--stack-name", required=True)
    p.add_argument(
        "--admin-email",
        default="citest@suppress.welcome.email",
        help="the first deploy's AdminEmail; the default makes the template "
        "suppress the invitation email (SuppressAdminInvite)",
    )
    p.add_argument("--region", default=os.environ.get("AWS_REGION") or "us-west-2")
    p.add_argument(
        "--to-template-url",
        required=True,
        help="the build's published idp-main.yaml (an S3 HTTPS URL)",
    )
    p.add_argument(
        "--to-extension-template-url",
        help="default: extensions/<id>/template.yaml beside --to-template-url",
    )
    p.add_argument(
        "--from-version",
        help="the published release to deploy first; default: the newest, from the "
        "release bucket's idp-main-latest.json",
    )
    p.add_argument("--extension-id", default=DEFAULT_EXTENSION_ID)
    p.add_argument("--role-arn", help="CloudFormation service role for every stack")
    p.add_argument(
        "--permissions-boundary-arn",
        help="PermissionsBoundaryArn for the stack and the extension (required with a "
        "service role that requires one)",
    )
    p.add_argument("--work-dir", help="default: ./scratch/cfn-upgrade/<stack>")
    p.add_argument("--expected-account", help="refuse to run in any other account")
    p.add_argument("--min-role-headroom", type=int, default=400)
    p.add_argument(
        "--deadline-seconds",
        type=int,
        help="start no forward phase after this many seconds (teardown still runs)",
    )
    p.add_argument(
        "--stop-after", choices=PHASES, help="stop (without teardown) after this phase"
    )
    p.add_argument("--keep", action="store_true", help="never tear down")
    p.add_argument(
        "--resume", action="store_true", help="continue from <work-dir>/context.json"
    )
    p.add_argument(
        "--teardown-only",
        action="store_true",
        help="with --resume: only delete what the run created",
    )
    a = p.parse_args(argv)
    problems = validate_stack_name(a.stack_name)
    try:
        s3_location(a.to_template_url)
    except ValueError as e:
        problems.append(str(e))
    if problems:
        p.error("; ".join(problems))
    work = (
        Path(a.work_dir).expanduser()
        if a.work_dir
        else REPO_ROOT / "scratch" / "cfn-upgrade" / a.stack_name
    )
    return Settings(
        stack_name=a.stack_name,
        admin_email=a.admin_email,
        region=a.region,
        work_dir=work.resolve(),
        to_template_url=a.to_template_url,
        to_extension_template_url=a.to_extension_template_url
        or extension_template_url(a.to_template_url, a.extension_id),
        from_version=a.from_version,
        extension_id=a.extension_id,
        role_arn=a.role_arn,
        permissions_boundary_arn=a.permissions_boundary_arn,
        keep=a.keep,
        resume=a.resume,
        stop_after=a.stop_after,
        teardown_only=a.teardown_only,
        expected_account=a.expected_account,
        min_role_headroom=a.min_role_headroom,
        deadline_seconds=a.deadline_seconds,
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    os.umask(0o077)
    settings = parse_args(argv)
    # The integration suite's helpers this run calls (Step 3, the Review Routing
    # switch, the stack teardown) read the Region from the environment and the
    # samples from the repository root.
    os.environ["AWS_REGION"] = settings.region
    os.environ["AWS_DEFAULT_REGION"] = settings.region
    os.chdir(REPO_ROOT)
    run = Run(settings)
    return run.teardown_only() if settings.teardown_only else run.execute()


if __name__ == "__main__":
    sys.exit(main())
