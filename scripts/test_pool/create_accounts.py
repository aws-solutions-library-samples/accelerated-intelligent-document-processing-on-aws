#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Create the accounts of a personal test-account pool through an account provider.

The provider (``providers.py``: ``organizations``, ``existing``, or one of your own)
obtains each account; this script then deploys the baseline stack
(``baseline.yml``) into it, with your own principal as the CI deploy role's only
trusted principal, and records the account in ``--manifest`` (default
``~/.idp-test-pool/accounts.json``), which ``lease.py register --manifest`` reads.

Each account gets:

* root email ``<local>+<alias>-idp-test-<n>@<domain>``, derived from ``--email``,
* name ``<alias>-idp-test-<n>`` and a description of what it is for,
* tags ``idp-test-pool-owner=<alias>`` and ``idp-test-pool-number=<n>``.

An account the provider already reports for a spec is not created again, and a
baseline stack that already exists is left alone, so a re-run after a partial
failure only does what is missing.

Example (three accounts from an Organizations management account)::

    python3 scripts/test_pool/create_accounts.py --count 3 \\
        --email me@example.com --alias me \\
        --trusted-principal-arn arn:aws:iam::111122223333:role/MyDevRole \\
        --provider organizations --provider-option profile=org-management
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pool_common as pc  # noqa: E402
import providers  # noqa: E402


def build_spec(
    args: argparse.Namespace, n: int, rendered: Path
) -> providers.AccountSpec:
    return providers.AccountSpec(
        number=n,
        alias=args.alias,
        email=pc.derive_email(args.email, args.alias, n),
        title=pc.account_title(args.alias, n),
        description=pc.account_description(args.alias, n),
        region=args.region,
        baseline_stack_name=pc.BASELINE_STACK_NAME,
        baseline_parameters=baseline_parameters(args),
        rendered_baseline_path=rendered,
        tags={"idp-test-pool-owner": args.alias, "idp-test-pool-number": str(n)},
    )


def baseline_parameters(args: argparse.Namespace) -> Dict[str, str]:
    return {
        "TrustedPrincipalArn": args.trusted_principal_arn,
        "CIRoleName": args.ci_role_name,
        "BudgetLimitUsd": str(args.budget_usd),
        "BudgetEmail": args.budget_email or args.email,
    }


def render_baseline(args: argparse.Namespace, out_path: Path) -> Path:
    text = pc.BASELINE_TEMPLATE.read_text(encoding="utf-8")
    rendered = pc.render_template(text, baseline_parameters(args))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(rendered, encoding="utf-8")
    return out_path


#: Statuses of a baseline stack that is in place and working.
BASELINE_USABLE = frozenset(
    {"CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE"}
)


def deploy_baseline(session: Any, spec: providers.AccountSpec, log=print) -> str:
    """Create the baseline stack if absent and wait for it. Returns its status.

    A stack that already works (BASELINE_USABLE) is left alone, which is what makes
    a re-run safe. Any other status is refused with what to do, rather than read as
    done: a ROLLBACK_COMPLETE stack holds nothing and CloudFormation will not update
    it, and a *_FAILED or *_IN_PROGRESS one is not a baseline anyone can rely on.
    Deleting it is left to the operator.
    """
    cfn = session.client("cloudformation", region_name=spec.region)
    status = "DELETE_COMPLETE"
    try:
        stacks = cfn.describe_stacks(StackName=spec.baseline_stack_name)["Stacks"]
        status = stacks[0]["StackStatus"] if stacks else status
    except Exception as e:  # noqa: BLE001 - absent is the normal case
        if "does not exist" not in str(e):
            raise
    if status in BASELINE_USABLE:
        log(f"  baseline stack already {status}; left as it is")
        return status
    if status != "DELETE_COMPLETE":
        raise RuntimeError(
            f"baseline stack {spec.baseline_stack_name} is {status}, not usable. "
            "Read its events, delete it once nothing is in progress (disable "
            "termination protection first), then re-run this command."
        )
    cfn.create_stack(
        StackName=spec.baseline_stack_name,
        TemplateBody=pc.BASELINE_TEMPLATE.read_text(encoding="utf-8"),
        Parameters=[
            {"ParameterKey": k, "ParameterValue": v}
            for k, v in spec.baseline_parameters.items()
        ],
        Capabilities=["CAPABILITY_NAMED_IAM"],
        EnableTerminationProtection=True,
        Tags=[{"Key": k, "Value": v} for k, v in spec.tags.items()],
    )
    cfn.get_waiter("stack_create_complete").wait(StackName=spec.baseline_stack_name)
    return "CREATE_COMPLETE"


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p.add_argument(
        "--email",
        required=True,
        help="Your own address; each account gets a +tag of it",
    )
    p.add_argument(
        "--alias", default=getpass.getuser(), help="Your user name (default: $USER)"
    )
    p.add_argument(
        "--count", type=int, default=3, help="Number of accounts (default 3)"
    )
    p.add_argument(
        "--start", type=int, default=1, help="First account number (default 1)"
    )
    p.add_argument(
        "--trusted-principal-arn",
        required=True,
        help="IAM role ARN that may assume the CI role (your devbox or workstation role)",
    )
    p.add_argument("--ci-role-name", default=pc.DEFAULT_CI_ROLE_NAME)
    p.add_argument(
        "--budget-usd",
        type=int,
        default=300,
        help="Monthly budget per account (default 300)",
    )
    p.add_argument("--budget-email", help="Budget alert address (default: --email)")
    p.add_argument(
        "--region",
        default="us-east-1",
        help="Region of the baseline stack (default us-east-1)",
    )
    p.add_argument("--partition", default="aws")
    p.add_argument(
        "--provider",
        help=f"organizations, existing, a module or a .py path (env {providers.ENV_VAR})",
    )
    p.add_argument(
        "--provider-option", action="append", default=[], metavar="KEY=VALUE"
    )
    p.add_argument("--config", type=Path, default=pc.DEFAULT_CONFIG)
    p.add_argument("--manifest", type=Path, default=pc.DEFAULT_MANIFEST)
    p.add_argument(
        "--bootstrap",
        action="store_true",
        help="Run bootstrap.py's steps in each account through the provider's admin session",
    )
    p.add_argument(
        "--bootstrap-region", action="append", help="Repeatable; default --region"
    )
    p.add_argument("--use-case-file", type=Path, help="Passed to bootstrap")
    p.add_argument("--enable-s3-bpa", action="store_true", help="Passed to bootstrap")
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be created; call nothing",
    )
    args = p.parse_args(argv)
    pc.validate_alias(args.alias)
    pc.validate_role_arn(args.trusted_principal_arn)
    if args.count < 1 or args.start < 1:
        p.error("--count and --start must be 1 or more")
    return args


def main(argv: Optional[List[str]] = None, provider: Any = None) -> int:
    args = parse_args(argv)
    numbers = list(range(args.start, args.start + args.count))
    rendered = render_baseline(args, args.manifest.parent / "baseline-rendered.yml")
    specs = [build_spec(args, n, rendered) for n in numbers]

    if args.dry_run:
        print(f"Rendered baseline template: {rendered}")
        for s in specs:
            print(f"[{s.number}] {s.title} <{s.email}> in {s.region}")
        return 0

    if provider is None:
        spec_name, defaults = providers.resolve_spec(
            args.provider, config_path=args.config
        )
        options = {**defaults, **providers.parse_options(args.provider_option)}
        try:
            provider = providers.load_provider(spec_name, options)
        except providers.ProviderUnavailable as e:
            print(str(e), file=sys.stderr)
            return 2
    try:
        provider.preflight()
    except providers.ProviderUnavailable as e:
        print(f"Refusing to create accounts: {e}", file=sys.stderr)
        return 2

    manifest = pc.load_manifest(args.manifest)
    by_number = {a.get("number"): a for a in manifest}
    failures = 0
    for spec in specs:
        try:
            account_id = provider.find_existing(spec)
            if account_id:
                print(
                    f"[{spec.number}] {spec.email}: exists as {account_id}; not created again"
                )
                deployed = False
            else:
                print(f"[{spec.number}] Creating {spec.title} <{spec.email}> ...")
                created = provider.create(spec)
                account_id, deployed = created.account_id, created.baseline_deployed
            session = None
            if not deployed:
                session = provider.admin_session(account_id, spec.region)
                print(f"[{spec.number}] Baseline stack in {account_id} ...")
                deploy_baseline(session, spec)
            if args.bootstrap:
                import bootstrap

                session = session or provider.admin_session(account_id, spec.region)
                _, steps = bootstrap.run(
                    session,
                    args.bootstrap_region or [spec.region],
                    bootstrap.models_from_defaults(),
                    args.use_case_file,
                    args.enable_s3_bpa,
                )
                for s in steps:
                    print(f"[{spec.number}]   {s.status:<10} {s.item} {s.region}")
        except Exception as e:  # noqa: BLE001 - one account failing is one failure
            print(f"[{spec.number}] failed: {e}", file=sys.stderr)
            failures += 1
            continue
        by_number[spec.number] = {
            **by_number.get(spec.number, {}),
            "number": spec.number,
            "email": spec.email,
            "title": spec.title,
            "account_id": account_id,
            "ci_role_arn": pc.ci_role_arn(
                account_id, args.ci_role_name, args.partition
            ),
            "baseline_region": spec.region,
            "provider": getattr(provider, "name", type(provider).__name__),
        }
    accounts = sorted(by_number.values(), key=lambda a: a.get("number", 0))
    pc.save_manifest(args.manifest, accounts)
    print(f"\nManifest: {args.manifest}")
    print(
        "Next: register the pool in your lease table (credentials of the account that holds it):"
    )
    print(f"  python3 scripts/test_pool/lease.py register --manifest {args.manifest}")
    if not args.bootstrap:
        print(
            "Then bootstrap each account once: rerun this command with --bootstrap, or "
            "lease it from the trusted principal and run bootstrap.py --profile idp-pool-<n>"
        )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
