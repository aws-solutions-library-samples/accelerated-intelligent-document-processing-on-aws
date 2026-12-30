"""The Step 0 sweeps reap only names a test run of this harness gives.

The bucket sweep (`cleanup_stale_idp_buckets`) used to take every old bucket
whose name opened with `idp-` and that no live run owned. That reached the CI
account's publish artifacts bucket, `idp-accelerator-artifacts-<account>-<region>`,
which idp-cli and idp-feature-cli publish to by default, and deleted it while a
publish was writing to it. The stack sweep and the apigw test-VPC sweep selected
by the same bare prefix. Each now selects only a name carrying the run prefix
`generate_stack_name()` produces (`idp-MMDD-HHMMSS`, with an optional
`-<suffix>`).

These run the real sweeps against moto, so what is asserted is what the account
holds afterwards rather than which calls a fake recorded.
"""

import re
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

pytestmark = pytest.mark.unit

ACCOUNT = "123456789012"
REGION = "us-east-1"
REPO = Path(__file__).resolve().parents[3]

#: An old run whose stacks are all gone: everything named for it is stale.
DEAD_RUN = "idp-1228-173500"
#: A run with a stack still standing: everything named for it is kept.
LIVE_RUN = "idp-1228-180000"

ARTIFACTS_BUCKET = f"idp-accelerator-artifacts-{ACCOUNT}-{REGION}"
CONFIG_BUCKET = f"idp-cli-config-{ACCOUNT}-useast1-a1b2c3d4"
#: Buckets that open with `idp-` and belong to no test run.
OTHER_IDP_BUCKETS = (
    ARTIFACTS_BUCKET,
    CONFIG_BUCKET,
    "idp-accelerator-artifacts-extensions",
    "idp-remote-gate-runner-artifacts-x1y2z3",
    "idp-1228-1735001-not-a-run",
)
DEAD_RUN_BUCKETS = (
    f"{DEAD_RUN}-inputbucket-abc123",
    f"{DEAD_RUN}-apigw-outputbucket-def456",
)
LIVE_RUN_BUCKET = f"{LIVE_RUN}-inputbucket-ghi789"

_TEMPLATE = '{"Resources": {"Topic": {"Type": "AWS::SNS::Topic"}}}'


@pytest.fixture
def account(monkeypatch, cbd):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("SOURCE_BUCKET", raising=False)
    # moto dates everything now; with the gates at zero every name is old enough,
    # so whether a name is reaped is decided by its shape and its run alone.
    monkeypatch.setattr(cbd, "IDP_BUCKET_STALE_AGE_SECONDS", 0)
    monkeypatch.setattr(cbd, "IDP_STACK_STALE_AGE_SECONDS", 0)
    monkeypatch.setattr(cbd, "APIGW_VPC_STALE_AGE_SECONDS", 0)
    monkeypatch.setattr(cbd, "_live_run_regions", lambda: [REGION])
    monkeypatch.setattr(cbd.time, "sleep", lambda _s: None)
    # A real client rewrites its Config's `max_attempts` to `total_max_attempts`
    # in place, and the module shares one Config across every sweep, so these
    # tests hand it a copy rather than leave the shared one rewritten for the
    # tests that read it afterwards.
    monkeypatch.setattr(
        cbd,
        "_THROTTLE_RETRY_CONFIG",
        cbd._BotoConfig(retries={"max_attempts": 10, "mode": "adaptive"}),
    )
    with mock_aws():
        yield (
            boto3.client("s3", region_name=REGION),
            boto3.client("cloudformation", region_name=REGION),
        )


def _create_bucket(s3, name):
    s3.create_bucket(Bucket=name)
    s3.put_object(Bucket=name, Key="published/template.yaml", Body=b"x")


def _bucket_names(s3):
    return {b["Name"] for b in s3.list_buckets()["Buckets"]}


def _standing_stacks(cf):
    return {
        s["StackName"]
        for s in cf.list_stacks()["StackSummaries"]
        if s["StackStatus"] != "DELETE_COMPLETE"
    }


def test_the_bucket_sweep_leaves_every_idp_bucket_no_run_owns(cbd, account):
    """The artifacts bucket and every other non-run `idp-` bucket survive, full."""
    s3, _cf = account
    for name in OTHER_IDP_BUCKETS:
        _create_bucket(s3, name)

    findings = cbd.cleanup_stale_idp_buckets()

    assert findings == [], findings
    assert _bucket_names(s3) == set(OTHER_IDP_BUCKETS), (
        "the bucket sweep deleted a bucket no test run of this harness created: "
        f"{sorted(set(OTHER_IDP_BUCKETS) - _bucket_names(s3))}"
    )
    objects = s3.list_objects_v2(Bucket=ARTIFACTS_BUCKET).get("KeyCount")
    assert objects == 1, "the artifacts bucket was emptied"


def test_the_bucket_sweep_still_reaps_a_dead_runs_buckets(cbd, account):
    """A dead run's buckets go, a live run's stays, the artifacts bucket stays."""
    s3, cf = account
    cf.create_stack(StackName=LIVE_RUN, TemplateBody=_TEMPLATE)
    for name in (*DEAD_RUN_BUCKETS, LIVE_RUN_BUCKET, ARTIFACTS_BUCKET):
        _create_bucket(s3, name)

    findings = cbd.cleanup_stale_idp_buckets()

    assert findings == [], findings
    assert _bucket_names(s3) == {LIVE_RUN_BUCKET, ARTIFACTS_BUCKET}


def test_the_artifacts_bucket_is_set_aside_even_if_it_read_as_a_run(
    cbd, account, monkeypatch
):
    """The CLI bucket check stands on its own, behind the run-prefix pattern.

    With the pattern widened to take every `idp-` name, as the sweep once
    behaved, the CLI's buckets are still kept while another `idp-` bucket goes,
    so this fails if the CLI check is dropped.
    """
    s3, _cf = account
    monkeypatch.setattr(cbd, "_IDP_RUN_PREFIX_RE", re.compile(r"^(idp-[a-z0-9]+)"))
    for name in (ARTIFACTS_BUCKET, CONFIG_BUCKET, "idp-somebucket-x"):
        _create_bucket(s3, name)

    findings = cbd.cleanup_stale_idp_buckets()

    assert findings == [], findings
    assert _bucket_names(s3) == {ARTIFACTS_BUCKET, CONFIG_BUCKET}


def test_the_stack_sweep_leaves_every_idp_stack_no_run_owns(cbd, account):
    """Only the dead run's stacks are deleted; other `idp-` stacks stand."""
    _s3, cf = account
    others = ("idp-remote-gate-runner", "idp-govcloud-ci", "idp-ux-nightly2")
    for name in (*others, DEAD_RUN, f"{DEAD_RUN}-apigw"):
        cf.create_stack(StackName=name, TemplateBody=_TEMPLATE)

    findings = cbd.cleanup_stale_idp_stacks()

    assert findings == [], findings
    assert _standing_stacks(cf) == set(others)


def test_the_apigw_vpc_sweep_leaves_a_vpc_stack_no_run_owns(cbd, account):
    """`idp-<anything>-apigw-vpc` stands unless it is a run's."""
    _s3, cf = account
    other = "idp-manual-apigw-vpc"
    for name in (other, f"{DEAD_RUN}-apigw-vpc"):
        cf.create_stack(StackName=name, TemplateBody=_TEMPLATE)

    findings = cbd.cleanup_stale_apigw_test_vpcs()

    assert findings == [], findings
    assert _standing_stacks(cf) == {other}


@pytest.mark.parametrize(
    ("name", "run"),
    [
        (DEAD_RUN, DEAD_RUN),
        (f"{DEAD_RUN}-iam", DEAD_RUN),
        (f"{DEAD_RUN}-apigw-vpc", DEAD_RUN),
        (f"{DEAD_RUN}-inputbucket-abc123", DEAD_RUN),
        (f"{DEAD_RUN}_OCR_StdOutput", DEAD_RUN),
        (ARTIFACTS_BUCKET, None),
        (CONFIG_BUCKET, None),
        ("idp-ux-nightly", None),
        ("idp-remote-gate-runner", None),
        ("idp-1228-1735001-not-a-run", None),
        ("xidp-1228-173500", None),
    ],
)
def test_the_run_prefix_is_read_only_from_a_run_shaped_name(cbd, name, run):
    assert cbd._run_prefix_of(name) == run


def test_the_harness_stack_name_carries_the_run_prefix(cbd):
    """Every stack the harness deploys is named here, so its resources match."""
    name = cbd.generate_stack_name()
    assert cbd._run_prefix_of(name) == name
    assert cbd._run_prefix_of(f"{name}-jobsapi") == name


def test_the_cli_bucket_prefixes_are_the_ones_the_clis_use():
    """Held to the source, so a renamed default bucket fails here."""
    sources = {
        "lib/idp_sdk/idp_sdk/_core/s3_security.py": (
            'DEFAULT_ARTIFACTS_BUCKET_PREFIX = "idp-accelerator-artifacts-"'
        ),
        "lib/idp_feature_sdk/idp_feature_sdk/s3_owner.py": (
            'DEFAULT_ARTIFACTS_BUCKET_PREFIX = "idp-accelerator-artifacts-"'
        ),
        "lib/idp_sdk/idp_sdk/_core/stack.py": 'f"idp-cli-config-{account_id}-',
    }
    for path, line in sources.items():
        assert line in (REPO / path).read_text(encoding="utf-8"), (
            f"{path} no longer holds {line!r}: update CLI_BUCKET_NAME_PREFIXES in "
            "scripts/sdlc/codebuild_deployment.py"
        )
    import codebuild_deployment as cbd

    assert cbd.CLI_BUCKET_NAME_PREFIXES == (
        "idp-accelerator-artifacts-",
        "idp-cli-config-",
    )
