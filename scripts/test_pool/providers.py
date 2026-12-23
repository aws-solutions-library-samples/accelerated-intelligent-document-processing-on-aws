# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Account providers: how create_accounts.py obtains the accounts of a pool.

A provider is any object with the methods of :class:`AccountProvider`. Two ship
here:

* ``organizations`` (:class:`OrganizationsProvider`) creates member accounts with
  AWS Organizations ``CreateAccount`` from a management account, and reaches each
  new account through the role Organizations creates in it
  (``OrganizationAccountAccessRole`` unless ``role=`` says otherwise).
* ``existing`` (:class:`ExistingAccountsProvider`) creates nothing: it maps pool
  numbers onto account ids you already have, and reaches each through a role name
  you give.

If your organisation requires accounts to be created or registered through an
internal account system, write a provider for it outside this repository and point
the tools at it. A provider module exposes ``get_provider(options) -> provider``,
where ``options`` is the dict of ``--provider-option key=value`` pairs. It is
named, in order of precedence, by:

1. ``--provider <spec>`` on the command line,
2. the ``IDP_TEST_POOL_PROVIDER`` environment variable,
3. ``"provider"`` in ``~/.idp-test-pool/config.json`` (whose ``"provider_options"``
   object supplies default options),

and defaults to ``organizations``. ``<spec>`` is ``organizations``, ``existing``,
an importable module name (``my_team.pool_provider``) or a path to a ``.py`` file.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol

ENV_VAR = "IDP_TEST_POOL_PROVIDER"


class ProviderUnavailable(RuntimeError):
    """The provider cannot run here; the message says why and what to do instead."""


@dataclass(frozen=True)
class AccountSpec:
    """Everything a provider is told about one pool account it should create."""

    number: int
    alias: str
    email: str
    title: str
    description: str
    region: str
    #: The baseline stack's name and parameters. create_accounts.py deploys it
    #: through :meth:`AccountProvider.admin_session` unless the provider reports
    #: ``baseline_deployed=True``.
    baseline_stack_name: str
    baseline_parameters: Mapping[str, str]
    #: baseline.yml with its parameter defaults filled in, for a provider whose
    #: creation tool deploys a template from a path but cannot pass parameters.
    rendered_baseline_path: Path
    tags: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class CreatedAccount:
    account_id: str
    email: str
    #: True when the provider deployed the baseline stack itself.
    baseline_deployed: bool = False


class AccountProvider(Protocol):
    name: str

    def preflight(self) -> None:
        """Raise :class:`ProviderUnavailable` if the provider cannot run here."""
        ...

    def find_existing(self, spec: AccountSpec) -> Optional[str]:
        """The id of an account already created for ``spec``, if any (idempotency)."""
        ...

    def create(self, spec: AccountSpec) -> CreatedAccount:
        """Create the account and return once it can be reached."""
        ...

    def admin_session(self, account_id: str, region: str) -> Any:
        """A boto3 Session with administrative access to the account, used to
        deploy the baseline stack and to run bootstrap.py."""
        ...


def _assume(base: Any, role_arn: str, session_name: str, region: str) -> Any:
    import boto3

    creds = base.client("sts").assume_role(
        RoleArn=role_arn, RoleSessionName=session_name[:64]
    )["Credentials"]
    return boto3.Session(
        aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretAccessKey"],
        aws_session_token=creds["SessionToken"],
        region_name=region,
    )


def _base_session(options: Mapping[str, str]) -> Any:
    import boto3

    return boto3.Session(profile_name=options.get("profile") or None)


class OrganizationsProvider:
    """``CreateAccount`` from an AWS Organizations management account.

    Options: ``profile`` (management-account profile; default: the SDK's chain),
    ``role`` (role created in each account; default
    ``OrganizationAccountAccessRole``), ``partition`` (default ``aws``).
    """

    name = "organizations"

    def __init__(
        self,
        options: Mapping[str, str],
        session: Any = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.options = dict(options)
        self.role = self.options.get("role", "OrganizationAccountAccessRole")
        self.partition = self.options.get("partition", "aws")
        self._session = session
        self._sleep = sleep

    @property
    def session(self) -> Any:
        if self._session is None:
            self._session = _base_session(self.options)
        return self._session

    def preflight(self) -> None:
        org = self.session.client("organizations")
        try:
            desc = org.describe_organization()["Organization"]
            me = self.session.client("sts").get_caller_identity()["Account"]
        except Exception as e:  # noqa: BLE001 - reported as unavailable
            raise ProviderUnavailable(
                f"organizations provider: cannot read the organization ({e}). Run "
                "it with credentials for the organization's management account "
                "(--provider-option profile=<name>)."
            ) from e
        if desc.get("MasterAccountId") != me:
            raise ProviderUnavailable(
                f"organizations provider: account {me} is not the management "
                f"account of its organization ({desc.get('MasterAccountId')}); "
                "CreateAccount works only from the management account."
            )

    def find_existing(self, spec: AccountSpec) -> Optional[str]:
        org = self.session.client("organizations")
        for page in org.get_paginator("list_accounts").paginate():
            for acct in page.get("Accounts", []):
                if acct.get("Email", "").lower() == spec.email.lower() and acct.get(
                    "Status"
                ) in ("ACTIVE", "PENDING_ACTIVATION"):
                    return acct["Id"]
        return None

    def create(self, spec: AccountSpec) -> CreatedAccount:
        org = self.session.client("organizations")
        status = org.create_account(
            Email=spec.email,
            AccountName=spec.title,
            RoleName=self.role,
            IamUserAccessToBilling="DENY",
            Tags=[{"Key": k, "Value": v} for k, v in spec.tags.items()],
        )["CreateAccountStatus"]
        request_id = status["Id"]
        for _ in range(120):
            state = status.get("State")
            if state == "SUCCEEDED":
                return CreatedAccount(status["AccountId"], spec.email)
            if state == "FAILED":
                raise RuntimeError(
                    f"CreateAccount for {spec.email} failed: {status.get('FailureReason')}"
                )
            self._sleep(10)
            status = org.describe_create_account_status(
                CreateAccountRequestId=request_id
            )["CreateAccountStatus"]
        raise TimeoutError(
            f"CreateAccount for {spec.email} still {status.get('State')}"
        )

    def admin_session(self, account_id: str, region: str) -> Any:
        arn = f"arn:{self.partition}:iam::{account_id}:role/{self.role}"
        # The role is assumable a few seconds after SUCCEEDED, not always at once.
        for attempt in range(12):
            try:
                return _assume(self.session, arn, "idp-test-pool-admin", region)
            except Exception:  # noqa: BLE001 - retried, then raised
                if attempt == 11:
                    raise
                self._sleep(10)
        raise AssertionError("unreachable")


class ExistingAccountsProvider:
    """Bring your own accounts: pool number ``n`` is the ``n``-th id in ``accounts``.

    Options: ``accounts`` (comma-separated ids, required), ``role`` (administrative
    role name to assume in each, default ``OrganizationAccountAccessRole``),
    ``profile_format`` (instead of ``role``: a profile name per account, with
    ``{account_id}`` substituted), ``profile`` (base profile for the assume-role),
    ``partition``.
    """

    name = "existing"

    def __init__(self, options: Mapping[str, str], session: Any = None):
        self.options = dict(options)
        ids = [
            a.strip() for a in self.options.get("accounts", "").split(",") if a.strip()
        ]
        bad = [a for a in ids if not (len(a) == 12 and a.isdigit())]
        if not ids or bad:
            raise ProviderUnavailable(
                "existing provider: give --provider-option accounts=<id>,<id>,... "
                f"with 12-digit account ids (bad: {bad})"
            )
        self.accounts = ids
        self.role = self.options.get("role", "OrganizationAccountAccessRole")
        self.partition = self.options.get("partition", "aws")
        self._session = session

    def preflight(self) -> None:
        return None

    def _id_for(self, spec: AccountSpec) -> str:
        if spec.number > len(self.accounts):
            raise ProviderUnavailable(
                f"existing provider: pool account {spec.number} requested but only "
                f"{len(self.accounts)} account ids were given"
            )
        return self.accounts[spec.number - 1]

    def find_existing(self, spec: AccountSpec) -> Optional[str]:
        return self._id_for(spec)

    def create(self, spec: AccountSpec) -> CreatedAccount:
        return CreatedAccount(self._id_for(spec), spec.email)

    def admin_session(self, account_id: str, region: str) -> Any:
        import boto3

        fmt = self.options.get("profile_format")
        if fmt:
            return boto3.Session(
                profile_name=fmt.format(account_id=account_id), region_name=region
            )
        base = self._session or _base_session(self.options)
        arn = f"arn:{self.partition}:iam::{account_id}:role/{self.role}"
        return _assume(base, arn, "idp-test-pool-admin", region)


BUILTIN_PROVIDERS: Dict[str, Callable[[Mapping[str, str]], Any]] = {
    "organizations": OrganizationsProvider,
    "existing": ExistingAccountsProvider,
}


def parse_options(pairs: List[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise ValueError(f"provider option {pair!r} is not key=value")
        key, value = pair.split("=", 1)
        out[key.strip()] = value.strip()
    return out


def resolve_spec(
    cli_spec: Optional[str],
    environ: Mapping[str, str] = os.environ,
    config_path: Optional[Path] = None,
) -> tuple:
    """(provider spec, default options) by the precedence in the module docstring."""
    config: Dict[str, Any] = {}
    if config_path is not None and config_path.exists():
        config = json.loads(config_path.read_text(encoding="utf-8"))
    spec = cli_spec or environ.get(ENV_VAR) or config.get("provider") or "organizations"
    return spec, dict(config.get("provider_options") or {})


def load_provider(spec: str, options: Mapping[str, str]) -> Any:
    """Instantiate the provider ``spec`` names (see the module docstring)."""
    if spec in BUILTIN_PROVIDERS:
        return BUILTIN_PROVIDERS[spec](options)
    if spec.endswith(".py"):
        path = Path(spec).expanduser().resolve()
        if not path.is_file():
            raise ProviderUnavailable(f"provider file {path} does not exist")
        mod_spec = importlib.util.spec_from_file_location(
            "idp_test_pool_provider", path
        )
        if mod_spec is None or mod_spec.loader is None:
            raise ProviderUnavailable(f"cannot load provider file {path}")
        module = importlib.util.module_from_spec(mod_spec)
        mod_spec.loader.exec_module(module)
    else:
        try:
            module = importlib.import_module(spec)
        except ImportError as e:
            raise ProviderUnavailable(
                f"provider {spec!r} is neither built in ({', '.join(BUILTIN_PROVIDERS)}) "
                f"nor importable: {e}"
            ) from e
    factory = getattr(module, "get_provider", None)
    if not callable(factory):
        raise ProviderUnavailable(
            f"provider module {spec!r} has no get_provider(options)"
        )
    provider = factory(dict(options))
    missing = [
        m
        for m in ("preflight", "find_existing", "create", "admin_session")
        if not callable(getattr(provider, m, None))
    ]
    if missing:
        raise ProviderUnavailable(f"provider {spec!r} lacks {', '.join(missing)}")
    return provider
