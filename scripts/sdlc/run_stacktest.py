#!/usr/bin/env python3
"""Run a single deployment-variant stack-test MANUALLY, outside the CI pipeline.

The deploy-variant stack-tests (APIGateway hosting, WAF, PRIVATE/VPC hosting,
Jobs API, ZAP DAST, tenant isolation) used to run automatically on every integration pipeline —
concurrently with the primary suite. Standing up 6 stacks at once bursts the
account-wide control planes (CloudWatch Logs create-consistency, CodeBuild
role-trust propagation, IAM CreatePolicy rate limit) and caused flaky failures
unrelated to the code under test. They are infra smoke tests that rarely change,
so they now run ON DEMAND via this script (wrapped by `make stacktest-*`), each
on its own stack with no concurrent burst.

Two modes (choose per invocation):
  * --stack-name EXISTING : run ONLY the test's validator against a stack you
    already deployed (fast; you own the stack lifecycle). Mirrors `make api-test`.
  * (no --stack-name)     : self-deploy a throwaway stack with the test's params,
    validate, and ALWAYS tear it down (like CI did). Slower (~30m deploy).

VPC-requiring tests (jobsapi, apigwpriv) need VPC wiring. Provide it with the
--vpc-* flags; if omitted, this falls back to the IDP_TEST_* env vars, and if
those are absent too, it exits with a clear message (the run-stack-tests skill
can discover a suitable VPC in the account and pass the flags for you).

Usage:
  python3 scripts/sdlc/run_stacktest.py --list
  python3 scripts/sdlc/run_stacktest.py zapdast --stack-name idp-mystack
  python3 scripts/sdlc/run_stacktest.py zapdast --admin-email me@example.com   # self-deploy
  python3 scripts/sdlc/run_stacktest.py jobsapi \
      --vpc-id vpc-abc --subnet-ids subnet-a,subnet-b \
      --lambda-sg-id sg-xyz --apigw-vpce-id vpce-def

Requires AWS creds for the deployment account (AWS_PROFILE=default or idp-ci).
"""

import argparse
import os
import sys
from pathlib import Path

# codebuild_deployment.py lives beside this file; import the shared stack-test
# machinery (its internal probe table) so the manual runner and CI use IDENTICAL
# deploy/validate/cleanup logic (no drift).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import codebuild_deployment as cbd  # noqa: E402

# Stack-tests that have their own driver script and Make target. They are listed so
# `make stacktest-list` shows every `stacktest-*` entry point, but this runner does
# not run them: the name is not accepted as a positional argument.
OWN_DRIVER_TESTS = (
    (
        "continuum",
        "AWS Continuum penetration test of a throwaway stack "
        "(scripts/sdlc/continuum_pentest.py; bills per task-hour, needs MAX_TASK_HOURS)",
    ),
)


#: The ``make`` target that runs each probe by hand, by ``stack_suffix``. Targets are
#: not named after suffixes (``apigw`` is ``stacktest-hosting-global``), so the
#: listing prints this rather than deriving a name; ``None`` means the probe has no
#: target and runs through this script only. ``test_run_stacktest.py`` asserts every
#: probe has an entry and every named target exists in the Makefile.
MAKE_TARGETS = {
    "apigw": "stacktest-hosting-global",
    "waf": "stacktest-waf",
    "apigwpriv": "stacktest-hosting-private",
    "jobsapi": "stacktest-jobsapi",
    "zapdast": "stacktest-zap",
    "tenancy": "stacktest-tenancy",
    "noocrproj": None,
    "piitok": "stacktest-pii-tokenize",
    "ecrrepo": None,
}

#: Probes whose validator changes what is installed on the stack it is given, so
#: ``--stack-name`` against an existing stack is refused here: the ``make`` target
#: runs the same check against an existing stack with installing as an explicit
#: choice. Self-deploy mode, which uses a throwaway stack, is unaffected.
NO_EXISTING_STACK = {
    "piitok": (
        "it installs the PII Anonymization extension on the stack. Against an "
        "existing stack, run make stacktest-pii-tokenize STACK_NAME=<stack>, "
        "adding INSTALL=1 only if installing the extension there is intended"
    ),
    "ecrrepo": (
        "it checks a stack against the repository the probe itself created and "
        "published into, which an existing stack was not deployed from. Run it in "
        "self-deploy mode"
    ),
}


def _tests_by_suffix():
    return {p.stack_suffix: p for p in cbd.PROBE_VARIANTS}


def _print_list():
    print("Available deployment-variant stack-tests (by name):\n")
    for p in cbd.PROBE_VARIANTS:
        vpc = " [requires VPC]" if p.requires_vpc else ""
        target = MAKE_TARGETS.get(p.stack_suffix)
        how = f"make {target}" if target else f"{Path(__file__).name} {p.stack_suffix}"
        print(f"  {p.stack_suffix:12s} {p.name}{vpc}  ({how})")
    print("\nWith their own driver (run only through make, not by this script):\n")
    for suffix, description in OWN_DRIVER_TESTS:
        print(f"  {suffix:12s} {description}")
    print(
        "\nRun one with the command in brackets, adding [STACK_NAME=...] "
        "[VPC_ID=... SUBNET_IDS=... LAMBDA_SG_ID=... APIGW_VPCE_ID=...] as needed"
    )


def _resolve_vpc_params(args):
    """Return the VPC deploy-param dict, or None if VPC wiring is unavailable.

    Precedence: explicit --vpc-* flags > IDP_TEST_* env vars. Returns None only
    when neither source supplies the full set (caller decides how to handle).
    """
    vpc_id = args.vpc_id or os.environ.get("IDP_TEST_VPC_ID", "").strip()
    subnets = (
        args.subnet_ids or os.environ.get("IDP_TEST_PRIVATE_SUBNET_IDS", "").strip()
    )
    sg_id = args.lambda_sg_id or os.environ.get("IDP_TEST_LAMBDA_SG_ID", "").strip()
    vpce_id = args.apigw_vpce_id or os.environ.get("IDP_TEST_APIGW_VPCE_ID", "").strip()
    if not (vpc_id and subnets and sg_id and vpce_id):
        return None
    return {
        "DeployInVPC": "true",
        "VpcId": vpc_id,
        "PrivateSubnetIds": subnets,
        "LambdaSubnetIds": subnets,
        "LambdaSecurityGroupId": sg_id,
        "ApiGatewayVpcEndpointId": vpce_id,
    }


def main():
    # Line-buffer stdout so a detached run (`setsid nohup … > log &`) shows
    # progress and the verdict as they happen, not only at exit. Release
    # validation polled CloudFormation instead of these logs for a night
    # because of this.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)

    # A leased pool account (scripts/test_pool/lease.py), before any client exists.
    from pool_account_profile import apply_pool_account_profile

    apply_pool_account_profile()

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("suffix", nargs="?", help="stack-test name (see --list)")
    ap.add_argument("--list", action="store_true", help="list available stack-tests")
    ap.add_argument(
        "--stack-name",
        help="run the validator against this ALREADY-DEPLOYED stack "
        "(omit to self-deploy a throwaway stack, validate, and tear down)",
    )
    ap.add_argument(
        "--template-url",
        help="template URL for self-deploy mode (default: build/publish first)",
    )
    ap.add_argument(
        "--admin-email",
        default="citest@suppress.welcome.email",
        help="admin email for self-deploy mode",
    )
    ap.add_argument(
        "--region",
        help="AWS region of the stack (default: AWS_DEFAULT_REGION, else "
        "us-east-1). Needed when your stack is not in us-east-1 — e.g. an "
        "AWS_PROFILE whose configured region differs is NOT picked up by the "
        "validators, which read AWS_DEFAULT_REGION.",
    )
    # VPC wiring (make params, not env) for VPC-requiring stack-tests.
    ap.add_argument("--vpc-id")
    ap.add_argument("--subnet-ids", help="comma-separated private subnet ids")
    ap.add_argument("--lambda-sg-id")
    ap.add_argument("--apigw-vpce-id")
    args = ap.parse_args()

    # The validators (and rbac_common.resolve_stack) resolve region from
    # AWS_DEFAULT_REGION, NOT from the active AWS profile's configured region. So
    # `AWS_PROFILE=default` alone would still look in us-east-1 even if that
    # profile is configured for another region. Make --region authoritative by
    # exporting it into the env the validators read.
    if args.region:
        os.environ["AWS_DEFAULT_REGION"] = args.region

    if args.list or not args.suffix:
        _print_list()
        return 0 if args.list else 2

    tests = _tests_by_suffix()
    test = tests.get(args.suffix)
    if test is None:
        print(f"❌ Unknown stack-test '{args.suffix}'. Use --list to see valid names.")
        return 2

    # VPC tests need wiring in BOTH modes (validate-existing still targets a
    # VPC-deployed stack, but self-deploy is where params are actually consumed).
    vpc_params = {}
    if test.requires_vpc:
        vpc_params = _resolve_vpc_params(args)
        if vpc_params is None:
            print(
                f"❌ Stack-test '{test.name}' requires a VPC. Provide "
                "--vpc-id/--subnet-ids/--lambda-sg-id/--apigw-vpce-id (or set the "
                "IDP_TEST_* env vars). The run-stack-tests skill can discover a "
                "suitable VPC in the account and pass these for you."
            )
            return 2

    if args.stack_name and args.suffix in NO_EXISTING_STACK:
        print(
            f"❌ Stack-test '{test.name}' is not run against an existing stack "
            f"here: {NO_EXISTING_STACK[args.suffix]}."
        )
        return 2

    if args.stack_name:
        # Validate-only against an existing stack — no deploy, no teardown.
        print(f"🔎 Running stack-test '{test.name}' against {args.stack_name}...")
        result = test.validate_fn(args.stack_name)
    else:
        # Self-deploy + validate + teardown, reusing the CI path so logic can't
        # drift. _run_probe_attempt generates its own stack name, creates/deletes
        # its own IAM, and tears the stack down in a finally.
        template_url = args.template_url
        if not template_url:
            print(
                "❌ Self-deploy mode needs --template-url (publish first with "
                "publish.py, then pass the idp-main.yaml URL). Or use "
                "--stack-name to validate an already-deployed stack."
            )
            return 2
        print(f"🚀 Self-deploying + testing '{test.name}' (own throwaway stack)...")
        result = cbd._run_probe_attempt(
            test, args.admin_email, template_url, vpc_params
        )

    ok = result.get("success")
    if result.get("skipped"):
        print(f"⏭️  SKIPPED: {result.get('detail', '')}")
        return 0
    if ok:
        print(f"✅ Stack-test '{test.name}' PASSED")
        for k in (
            "zap_alerts",
            "jobs_url",
            "jobs_api_checks",
            "web_acl_arn",
            "tenancy_checks",
        ):
            if k in result:
                print(f"   {k}: {result[k]}")
        # Point at the full report file(s) so they're easy to open (the detailed
        # scan report was already printed above by the validator).
        for name, path in (result.get("report_files") or {}).items():
            print(f"   report: {path}")
        if result.get("report_url"):
            print(f"   report (S3): {result['report_url']}")
        return 0
    print(f"❌ Stack-test '{test.name}' FAILED: {result.get('error', 'unknown')}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
