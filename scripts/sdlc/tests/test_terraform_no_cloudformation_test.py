# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Offline tests for the Terraform no-CloudFormation test driver.

`terraform_no_cloudformation_test.py` deploys a real module with every
``cloudformation:`` action denied, so what can be checked without AWS is what
decides whether a green run means anything:

  * the session policy really denies every ``cloudformation:`` action and keeps
    everything else, and the denied environment cannot fall back to the caller's
    own credentials;
  * the deny probe passes only when the deny bites and the session can still work;
  * every CloudFormation or Cloud Control event by the deploy session or by a role
    named after the deployment is a finding, refused or not, with no exception, and
    a refused one is counted separately; only the deny probe's own calls are not;
  * the deploy runs ``--terraform-no-label`` under the denied identity, after the
    probe, and the re-plan runs under a fresh one;
  * the phases run in order, a failure tears down, and a refused preflight does not;
  * the Makefile target needs only the module URL.
"""

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import terraform_no_cloudformation_test as nocfn

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
MODULE = (
    "https://s3.us-west-2.amazonaws.com/b/p/0.6.19/terraform/idp-terraform-0.6.19.zip"
)
HEADLESS_MODULE = MODULE.replace("idp-terraform-0", "idp-terraform-headless-0")
STACK = "nocfn1"
CREDS = {
    "AccessKeyId": "ASIASCOPEDKEYEXAMPLE",
    "SecretAccessKey": "denied-secret-EXAMPLE",
    "SessionToken": "denied-token-EXAMPLE",
    "Expiration": datetime(2026, 12, 15, 13, 0, tzinfo=timezone.utc),
}


def _settings(tmp_path, **kw):
    base = dict(
        stack_name=STACK,
        admin_email="a@example.com",
        region="us-west-2",
        work_dir=tmp_path,
        terraform_bin="terraform",
        module_url=MODULE,
    )
    base.update(kw)
    return nocfn.Settings(**base)


# -- the session policy and the denied environment ------------------------------


def test_the_session_policy_denies_every_cloudformation_action_and_keeps_the_rest():
    policy = nocfn.session_policy()
    allows = [s for s in policy["Statement"] if s["Effect"] == "Allow"]
    denies = [s for s in policy["Statement"] if s["Effect"] == "Deny"]
    assert allows == [
        {
            "Sid": "KeepWhatTheRoleAllows",
            "Effect": "Allow",
            "Action": "*",
            "Resource": "*",
        }
    ]
    assert [(s["Action"], s["Resource"]) for s in denies] == [("cloudformation:*", "*")]
    # An unconditional deny: a Condition would let some calls through.
    assert all("Condition" not in s for s in policy["Statement"])
    # STS refuses a session policy above 2048 characters packed.
    assert len(json.dumps(policy, separators=(",", ":"))) < 2048


def test_session_names_are_this_runs_and_fit_sts():
    purposes = nocfn.PROBE_PURPOSES + nocfn.DEPLOY_PURPOSES + (nocfn.CONTROL_PURPOSE,)
    for purpose in purposes:
        name = nocfn.session_name("a" * 25, purpose)
        assert len(name) <= 64
        assert nocfn.session_purpose(name, "a" * 25) == (
            "deploy" if purpose in nocfn.DEPLOY_PURPOSES else purpose
        )
    with pytest.raises(ValueError):
        nocfn.session_name(STACK, "other")


def test_another_runs_session_is_not_this_runs():
    """The stack name is followed by a hyphen in the prefix, so ``nocfn1``'s run
    does not claim ``nocfn10``'s sessions."""
    other = nocfn.session_name("nocfn10", "deploy")
    assert nocfn.session_purpose(other, "nocfn1") is None
    assert nocfn.session_purpose("i-0123456789abcdef0", "nocfn1") is None
    assert nocfn.session_purpose(None, "nocfn1") is None
    # An unknown purpose under this run's prefix is held to the deploy's rule.
    assert (
        nocfn.session_purpose(f"{nocfn.SESSION_PREFIX}nocfn1-x", "nocfn1") == "deploy"
    )


KEPT_SETTINGS = {
    "AWS_REGION": "us-west-2",
    "AWS_DEFAULT_REGION": "us-west-2",
    "AWS_CA_BUNDLE": "/etc/pki/corp.pem",
    "AWS_ENDPOINT_URL": "https://proxy.example.com",
    "AWS_ENDPOINT_URL_STS": "https://sts.example.com",
    "AWS_ENDPOINT_URL_S3": "https://s3.example.com",
    "AWS_USE_FIPS_ENDPOINT": "true",
    "AWS_USE_DUALSTACK_ENDPOINT": "true",
    "AWS_STS_REGIONAL_ENDPOINTS": "regional",
    "AWS_RETRY_MODE": "adaptive",
    "AWS_MAX_ATTEMPTS": "8",
}
STRIPPED_SETTINGS = {
    "AWS_PROFILE": "default",
    "AWS_DEFAULT_PROFILE": "default",
    "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
    "AWS_SECRET_ACCESS_KEY": "caller-secret-EXAMPLE",
    "AWS_SESSION_TOKEN": "caller-token-EXAMPLE",
    "AWS_SECURITY_TOKEN": "caller-token-EXAMPLE",
    "AWS_CREDENTIAL_EXPIRATION": "2026-12-15T13:00:00Z",
    "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI": "/v2/credentials/x",
    "AWS_CONTAINER_CREDENTIALS_FULL_URI": "http://169.254.170.2/x",
    "AWS_CONTAINER_AUTHORIZATION_TOKEN": "t",
    "AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE": "/t",
    "AWS_ROLE_ARN": "arn:aws:iam::123456789012:role/r",
    "AWS_ROLE_SESSION_NAME": "s",
    "AWS_WEB_IDENTITY_TOKEN_FILE": "/t",
    "AWS_CONFIG_FILE": "/home/u/.aws/config",
    "AWS_SHARED_CREDENTIALS_FILE": "/home/u/.aws/credentials",
    "AWS_SDK_LOAD_CONFIG": "1",
}


def test_the_denied_environment_keeps_how_to_reach_aws():
    """A corporate CA bundle, a proxy or FIPS endpoint and the retry settings say
    how to reach AWS, not who is calling; dropping them would fail the deploy for
    a reason that has nothing to do with CloudFormation."""
    env = nocfn.denied_environment({**KEPT_SETTINGS, **STRIPPED_SETTINGS}, CREDS)
    for name, value in KEPT_SETTINGS.items():
        assert env.get(name) == value, name


def test_the_denied_environment_strips_every_other_identity_source():
    env = nocfn.denied_environment({**KEPT_SETTINGS, **STRIPPED_SETTINGS}, CREDS)
    replaced = {
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_CONFIG_FILE",
        "AWS_SHARED_CREDENTIALS_FILE",
    }
    for name, value in STRIPPED_SETTINGS.items():
        if name in replaced:
            assert env[name] != value, name
        else:
            assert name not in env, name
    assert env["AWS_SESSION_TOKEN"] == CREDS["SessionToken"]


def test_the_denied_environment_cannot_fall_back_to_the_callers_identity():
    base = {
        "PATH": "/bin",
        "PYTHONPATH": "/repo/lib",
        "AWS_REGION": "us-west-2",
        "AWS_DEFAULT_REGION": "us-west-2",
        "AWS_PROFILE": "default",
        "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
        "AWS_SECRET_ACCESS_KEY": "caller-secret-EXAMPLE",
        "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI": "/v2/credentials/x",
        "AWS_ROLE_ARN": "arn:aws:iam::123456789012:role/r",
        "AWS_WEB_IDENTITY_TOKEN_FILE": "/t",
        "AWS_CONFIG_FILE": "/home/u/.aws/config",
    }
    env = nocfn.denied_environment(base, CREDS)
    assert env["AWS_ACCESS_KEY_ID"] == CREDS["AccessKeyId"]
    assert env["AWS_SESSION_TOKEN"] == CREDS["SessionToken"]
    assert env["AWS_REGION"] == env["AWS_DEFAULT_REGION"] == "us-west-2"
    assert env["AWS_EC2_METADATA_DISABLED"] == "true"
    assert env["AWS_CONFIG_FILE"] == env["AWS_SHARED_CREDENTIALS_FILE"]
    for gone in (
        "AWS_PROFILE",
        "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
        "AWS_ROLE_ARN",
        "AWS_WEB_IDENTITY_TOKEN_FILE",
    ):
        assert gone not in env
    assert env["PATH"] == "/bin" and env["PYTHONPATH"] == "/repo/lib"
    assert "caller-secret-EXAMPLE" not in env.values()


# -- the deny probe -------------------------------------------------------------


def _probe(**overrides):
    results = {
        "cloudformation:ListStacks": {"ok": False, "code": "AccessDenied"},
        "cloudcontrol:ListResources": {"ok": False, "code": "AccessDeniedException"},
        "sts:GetCallerIdentity": {"ok": True, "code": None},
        "s3:ListAllMyBuckets": {"ok": True, "code": None},
    }
    results.update(overrides)
    return {k: v for k, v in results.items() if v is not None}


def test_a_deny_that_bites_passes_the_probe():
    assert nocfn.deny_probe_problems(_probe()) == []


@pytest.mark.parametrize(
    "overrides, words",
    [
        ({"cloudformation:ListStacks": {"ok": True, "code": None}}, "does not apply"),
        ({"cloudcontrol:ListResources": {"ok": True, "code": None}}, "does not apply"),
        (
            {"cloudformation:ListStacks": {"ok": False, "code": "Throttling"}},
            "not an access-denied code",
        ),
        (
            {"s3:ListAllMyBuckets": {"ok": False, "code": "AccessDenied"}},
            "cannot do what the deploy needs",
        ),
        ({"sts:GetCallerIdentity": None}, "was not probed"),
        ({"cloudcontrol:ListResources": None}, "was not probed"),
    ],
)
def test_a_deny_that_does_not_bite_or_bites_everything_fails_the_probe(
    overrides, words
):
    problems = nocfn.deny_probe_problems(_probe(**overrides))
    assert len(problems) == 1 and words in problems[0], problems


@pytest.mark.parametrize(
    "result, words",
    [
        ({"ok": True, "code": None}, None),
        ({"ok": False, "code": "AccessDenied"}, "lacks CloudFormation permission"),
        ({"ok": False, "code": "Throttling"}, "lacks CloudFormation permission"),
        (None, "was not made"),
    ],
)
def test_the_control_call_must_show_the_role_may_call_cloudformation(result, words):
    problems = nocfn.control_problems(result)
    if words is None:
        assert problems == []
    else:
        assert len(problems) == 1 and words in problems[0]


class _Probing(nocfn.Run):
    def __init__(self, settings, results, control=None):
        super().__init__(settings)
        self.results = results
        self.control = control or {"ok": True, "code": None}
        self.order = []

    def control_call(self):
        self.order.append("control")
        return self.control

    def deny_probe(self, purpose):
        self.order.append(f"probe:{purpose}")
        return self.results


def test_a_role_that_may_not_call_cloudformation_stops_the_probe(tmp_path):
    run = _Probing(
        _settings(tmp_path), _probe(), control={"ok": False, "code": "AccessDenied"}
    )
    with pytest.raises(nocfn.PhaseFailed, match="lacks CloudFormation permission"):
        run.check_deny("probe")
    assert run.order == ["control"]


def test_the_control_call_runs_before_the_deploy_probe_only(tmp_path):
    run = _Probing(_settings(tmp_path), _probe())
    probe = nocfn.session_name(STACK, "probe")
    marker = nocfn.session_name(STACK, "marker")
    run.results["sts:GetCallerIdentity"]["arn"] = (
        f"arn:aws:sts::123456789012:assumed-role/r/{probe}"
    )
    assert run.check_deny("probe").startswith("ListStacks allowed to the role alone")
    run.results["sts:GetCallerIdentity"]["arn"] = (
        f"arn:aws:sts::123456789012:assumed-role/r/{marker}"
    )
    run.check_deny("marker")
    assert run.order == ["control", "probe:probe", "probe:marker"]


class _Assuming(nocfn.Run):
    """A Run whose STS records the AssumeRole calls and whose clients refuse
    or answer as told."""

    def __init__(self, settings, list_stacks_error=None):
        super().__init__(settings)
        self.ctx["deployRoleArn"] = "arn:aws:iam::123456789012:role/deployer"
        self.assumed = []
        assumed = self.assumed

        class _Sts:
            def assume_role(self, **kw):
                assumed.append(kw)
                return {"Credentials": dict(CREDS)}

        self._boto_cache["sts"] = _Sts()
        self.error = list_stacks_error

    def denied_client(self, creds, service):
        error = self.error

        class _Cfn:
            def list_stacks(self):
                if error:
                    from botocore.exceptions import ClientError

                    raise ClientError({"Error": {"Code": error}}, "ListStacks")
                return {"StackSummaries": []}

        return _Cfn()


def test_the_control_call_carries_no_session_policy(tmp_path):
    run = _Assuming(_settings(tmp_path))
    assert run.control_call() == {"ok": True, "code": None}
    (assumed,) = run.assumed
    assert "Policy" not in assumed
    assert assumed["RoleSessionName"] == nocfn.session_name(STACK, "control")
    refused = _Assuming(_settings(tmp_path), list_stacks_error="AccessDenied")
    assert refused.control_call() == {"ok": False, "code": "AccessDenied"}


def test_a_control_session_event_is_neither_a_probe_nor_offending():
    """The control session calls CloudFormation on purpose, as the deploy role,
    whose name in CI starts with the deployment's."""
    event = _event(
        name="ListStacks",
        role=f"{STACK}-iam-TFDeployRole",
        session=nocfn.session_name(STACK, "control"),
    )
    out = nocfn.classify_events([event], STACK)
    assert out["control"] == [event]
    assert out["offending"] == [] and out["probeNotDenied"] == []
    assert nocfn.cloudtrail_problems(out) == []


def test_the_probe_must_run_as_the_session_it_names(tmp_path):
    run = _Probing(_settings(tmp_path), _probe())
    arn = (
        f"arn:aws:sts::123456789012:assumed-role/r/{nocfn.session_name(STACK, 'probe')}"
    )
    run.results["sts:GetCallerIdentity"]["arn"] = arn
    assert "ListStacks and ListResources refused" in run.check_deny("probe")
    run.results["sts:GetCallerIdentity"]["arn"] = (
        "arn:aws:sts::123456789012:assumed-role/r/i-0123456789abcdef0"
    )
    with pytest.raises(nocfn.PhaseFailed, match="not a session named"):
        run.check_deny("probe")


# -- CloudTrail -------------------------------------------------------------------


def _event(
    name="CreateStack",
    source="cloudformation.amazonaws.com",
    role="r",
    session=None,
    error=None,
    stack=None,
    agent="Boto3/1.40 md/Botocore#1.40",
    when="2026-12-15T12:00:00Z",
):
    session = session or nocfn.session_name(STACK, "deploy")
    detail = {
        "eventID": f"{name}-{session}-{error}",
        "eventSource": source,
        "eventName": name,
        "eventTime": when,
        "userAgent": agent,
        "userIdentity": {
            "type": "AssumedRole",
            "arn": f"arn:aws:sts::123456789012:assumed-role/{role}/{session}",
            "sessionContext": {"sessionIssuer": {"userName": role}},
        },
        "requestParameters": {"stackName": stack} if stack else None,
    }
    if error:
        detail["errorCode"] = error
    return nocfn.event_record(
        {
            "EventName": name,
            "EventSource": source,
            "CloudTrailEvent": json.dumps(detail),
        }
    )


def test_an_event_is_read_from_its_cloudtrail_record():
    r = _event(name="DescribeStacks", error="AccessDenied", stack=STACK)
    assert r["role"] == "r"
    assert r["session"] == nocfn.session_name(STACK, "deploy")
    assert (r["source"], r["name"], r["errorCode"], r["stackName"]) == (
        "cloudformation.amazonaws.com",
        "DescribeStacks",
        "AccessDenied",
        STACK,
    )
    # A record that is not JSON yields what the lookup itself says.
    bare = nocfn.event_record(
        {"EventName": "X", "EventSource": "s", "CloudTrailEvent": "{"}
    )
    assert (bare["name"], bare["source"], bare["role"]) == ("X", "s", None)


def _label_read(**kw):
    """The read of the label stack idp-cli made before the SDK stopped reading
    it with the label off: a refused ``DescribeStacks`` of the deployment."""
    return _event(name="DescribeStacks", error="AccessDenied", stack=STACK, **kw)


def test_a_clean_run_has_no_findings():
    records = [
        _event(
            name="ListStacks",
            session=nocfn.session_name(STACK, "probe"),
            error="AccessDenied",
        ),
        _event(
            name="ListResources",
            source="cloudcontrolapi.amazonaws.com",
            session=nocfn.session_name(STACK, "marker"),
            error="AccessDeniedException",
        ),
        _event(name="CreateStack", role="someone-else", session="x"),
    ]
    out = nocfn.classify_events(records, STACK)
    assert nocfn.cloudtrail_problems(out) == []
    assert len(out["probeDenied"]) == 2
    assert out["offending"] == [] and out["deniedDeploy"] == 0
    assert out["unrelated"] == 1


@pytest.mark.parametrize(
    "record",
    [
        # The deploy session called CloudFormation and was allowed.
        _event(name="CreateStack"),
        # Cloud Control, which is in the same IAM namespace.
        _event(name="CreateResource", source="cloudcontrolapi.amazonaws.com"),
        # The re-plan's session is held to the same rule.
        _event(name="DescribeStacks", session=nocfn.session_name(STACK, "replan")),
        # A deployment role, with any session name.
        _event(name="DescribeStacks", role=f"{STACK}-KmsKeyCheckRole", session="x"),
        # A refused read of the deployment's own label, as idp-cli made before
        # it stopped reading the label with the label off: no exception for it.
        _label_read(),
        # The same with no request parameters recorded.
        _event(name="DescribeStacks", error="AccessDenied"),
        # And one from Terraform's provider.
        _label_read(
            agent="APN/1.0 HashiCorp/1.0 Terraform/1.15.0 terraform-provider-aws/6.72.0"
        ),
    ],
)
def test_every_call_by_the_deploy_session_or_a_deployment_role_is_offending(record):
    out = nocfn.classify_events([record], STACK)
    assert out["offending"] == [record]
    problems = nocfn.cloudtrail_problems(out)
    assert problems and record["name"] in problems[0]


def test_a_refused_call_of_the_deploy_session_is_offending_and_counted_apart():
    refused = _event(name="ListStackResources", error="AccessDenied")
    allowed = _event(name="CreateStack")
    out = nocfn.classify_events([refused, allowed, _label_read()], STACK)
    assert len(out["offending"]) == 3
    assert out["deniedDeploy"] == 2
    assert any(
        "2 of them were refused calls of the deploy session" in p
        for p in nocfn.cloudtrail_problems(out)
    )


def test_the_driver_tolerates_no_refused_call():
    """The SDK reads no label with the label off, so the driver keeps no list of
    refused calls it lets through. A constant of that kind coming back is a
    carve-out to register, not a convenience."""
    names = [n for n in vars(nocfn) if n.isupper()]
    assert not [n for n in names if "TOLERAT" in n or "EXPECTED_REFUS" in n], names


def test_a_probe_call_that_was_not_refused_fails_the_check():
    allowed = _event(name="ListStacks", session=nocfn.session_name(STACK, "marker"))
    out = nocfn.classify_events([allowed], STACK)
    assert out["probeNotDenied"] == [allowed] and out["offending"] == []
    assert any("was not refused" in p for p in nocfn.cloudtrail_problems(out))


def test_another_deployments_roles_are_not_this_runs():
    other = _event(role=f"{STACK}0-SomeRole", session="x")
    out = nocfn.classify_events([other], STACK)
    assert out["offending"] == [] and out["unrelated"] == 1


def _witness(purpose, source):
    name = "ListStacks" if source.startswith("cloudformation") else "ListResources"
    code = "AccessDenied" if name == "ListStacks" else "AccessDeniedException"
    return _event(
        name=name,
        source=source,
        session=nocfn.session_name(STACK, purpose),
        error=code,
    )


CFN = "cloudformation.amazonaws.com"
CC = "cloudcontrolapi.amazonaws.com"
ALL_WITNESSES = [_witness(p, s) for p in ("probe", "marker") for s in (CFN, CC)]


def test_every_witness_is_required():
    assert nocfn.missing_witnesses(ALL_WITNESSES, STACK) == []
    assert len(nocfn.WITNESSES) == 4
    for left_out in range(4):
        records = ALL_WITNESSES[:left_out] + ALL_WITNESSES[left_out + 1 :]
        assert len(nocfn.missing_witnesses(records, STACK)) == 1


def test_the_cloudformation_marker_alone_is_not_enough():
    """A window with no Cloud Control event at all would otherwise read as no
    Cloud Control call."""
    missing = nocfn.missing_witnesses([_witness("marker", CFN)], STACK)
    assert ("marker", CC, "ListResources") in missing
    assert ("probe", CC, "ListResources") in missing
    assert ("probe", CFN, "ListStacks") in missing


def test_a_witness_must_be_refused_and_this_runs():
    allowed = [{**w, "errorCode": None} for w in ALL_WITNESSES]
    assert len(nocfn.missing_witnesses(allowed, STACK)) == 4
    other_run = [
        {**w, "session": w["session"].replace(STACK, f"{STACK}0")}
        for w in ALL_WITNESSES
    ]
    assert len(nocfn.missing_witnesses(other_run, STACK)) == 4


# -- the state ----------------------------------------------------------------------


def _show(extra=()):
    return {
        "values": {
            "root_module": {
                "resources": [],
                "child_modules": [
                    {
                        "address": "module.idp",
                        "resources": [
                            {
                                "address": "module.idp.aws_s3_bucket.input_bucket",
                                "mode": "managed",
                                "type": "aws_s3_bucket",
                                "name": "input_bucket",
                                "values": {"bucket": "nocfn1-inputbucket-x"},
                            },
                            # Another bucket, so the input bucket is picked by
                            # its address and not by being the only one.
                            {
                                "address": "module.idp.aws_s3_bucket.output_bucket",
                                "mode": "managed",
                                "type": "aws_s3_bucket",
                                "name": "output_bucket",
                                "values": {"bucket": "nocfn1-outputbucket-x"},
                            },
                            *extra,
                        ],
                        "child_modules": [
                            {
                                "address": "module.idp.module.patternstack",
                                "resources": [
                                    {
                                        "address": "module.idp.module.patternstack."
                                        "aws_sfn_state_machine."
                                        "document_processing_state_machine",
                                        "mode": "managed",
                                        "type": "aws_sfn_state_machine",
                                        "name": "document_processing_state_machine",
                                        "values": {"arn": "arn:sm"},
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        }
    }


def test_the_bucket_and_state_machine_are_read_from_the_state():
    assert nocfn.deployment_handles(_show()) == {
        "inputBucket": "nocfn1-inputbucket-x",
        "stateMachine": "arn:sm",
    }
    assert nocfn.cloudformation_resources(_show()) == []


def test_a_state_without_them_is_refused():
    with pytest.raises(nocfn.PhaseFailed, match="input bucket"):
        nocfn.deployment_handles({"values": {"root_module": {}}})


def test_a_label_or_awscc_resource_in_the_state_is_named():
    extra = [
        {
            "address": "module.idp.aws_cloudformation_stack.label",
            "type": "aws_cloudformation_stack",
            "name": "label",
        },
        {"address": "module.idp.awscc_x.y", "type": "awscc_x", "name": "y"},
        {
            "address": "data.aws_cloudformation_x.z",
            "mode": "data",
            "type": "aws_cloudformation_x",
        },
    ]
    assert nocfn.cloudformation_resources(_show(extra)) == [
        "module.idp.aws_cloudformation_stack.label",
        "module.idp.awscc_x.y",
    ]


# -- the deploy and the re-plan ------------------------------------------------------


class _Deploying(nocfn.Run):
    """A Run whose STS, probe and idp-cli are recorded instead of called."""

    def __init__(
        self, settings, code=0, log="Plan: 7 to add, 0 to change, 0 to destroy.\n"
    ):
        super().__init__(settings)
        self.order = []
        self.code = code
        self.log_text = log
        self.ctx["deployRoleArn"] = "arn:aws:iam::123456789012:role/deployer"
        self.ctx["moduleVersion"] = "0.6.19"
        self.assumed = []
        assumed = self.assumed

        class _Sts:
            def assume_role(self, **kw):
                assumed.append(kw)
                return {"Credentials": dict(CREDS)}

        self._boto_cache["sts"] = _Sts()

    def check_deny(self, purpose):
        self.order.append(f"probe:{purpose}")
        return "probe ok"

    def idp_cli(self, *args, log, timeout=0, check=True):
        self.order.append("idp-cli")
        self.args = list(args)
        self.cli_env = self.env()
        (self.work / "logs" / log).write_text(self.log_text)
        return self.code, ""

    def record_names(self):
        self.order.append("record")


def test_the_deploy_runs_without_the_label_under_the_denied_session(tmp_path):
    run = _Deploying(_settings(tmp_path))
    detail = run.phase_deploy()
    assert run.order == ["probe:probe", "idp-cli", "record"]
    assert run.args[:3] == ["deploy", "--terraform", "--terraform-no-label"]
    # The feature platform and the runner are on, for the extension phases.
    assert run.args[run.args.index("--parameters") + 1] == (
        "EnableFeaturePlatform=true,EnableExtensionTerraformRunner=true"
    )
    # Terraform's providers use the denied credentials, not a role of their own.
    assert "--terraform-assume-role-arn" not in run.args
    assert run.cli_env["AWS_ACCESS_KEY_ID"] == CREDS["AccessKeyId"]
    assert "AWS_PROFILE" not in run.cli_env
    (assumed,) = run.assumed
    assert assumed["RoleSessionName"] == nocfn.session_name(STACK, "deploy")
    assert json.loads(assumed["Policy"]) == nocfn.session_policy()
    assert assumed["DurationSeconds"] == 3600
    # After the command, the caller's own environment is back.
    assert run.env().get("AWS_ACCESS_KEY_ID") != CREDS["AccessKeyId"]
    assert run.ctx["created"]
    assert "7 resources created" in detail
    # The credentials are not in anything the run writes.
    assert CREDS["SecretAccessKey"] not in (tmp_path / "context.json").read_text()


def test_the_headless_deploy_passes_only_the_callers_parameters(tmp_path):
    """The headless module has no feature platform: nothing is added, and with no
    parameters of the caller's no --parameters is passed at all."""
    run = _Deploying(_settings(tmp_path, module_url=HEADLESS_MODULE))
    run.phase_deploy()
    assert run.args[:3] == ["deploy", "--terraform", "--terraform-no-label"]
    assert run.args[run.args.index("--terraform-module-url") + 1] == HEADLESS_MODULE
    assert "--parameters" not in run.args
    run = _Deploying(
        _settings(
            tmp_path, module_url=HEADLESS_MODULE, parameters="PermissionsBoundaryArn=b"
        )
    )
    run.phase_deploy()
    assert run.args[run.args.index("--parameters") + 1] == "PermissionsBoundaryArn=b"


def test_a_probe_that_fails_stops_the_deploy_before_anything_is_created(tmp_path):
    run = _Deploying(_settings(tmp_path))

    def refuse(purpose):
        raise nocfn.PhaseFailed("the deny probe failed: ListStacks succeeded")

    run.check_deny = refuse
    with pytest.raises(nocfn.PhaseFailed, match="deny probe"):
        run.phase_deploy()
    assert "idp-cli" not in run.order
    assert not run.ctx.get("created")


def test_a_deploy_that_outlived_its_session_says_so(tmp_path):
    run = _Deploying(
        _settings(tmp_path),
        code=1,
        log="Error: ExpiredToken: The security token included in the request is expired\n",
    )
    with pytest.raises(nocfn.PhaseFailed, match="one-hour limit"):
        run.phase_deploy()
    # A partial apply created resources, so the teardown must still run.
    assert run.ctx["created"]


def test_the_replan_runs_under_a_fresh_denied_session(monkeypatch, tmp_path):
    import codebuild_deployment as cbd

    run = _Deploying(_settings(tmp_path))
    seen = {}

    def fake_terraform(directory, *args, log, timeout=0, check=True):
        seen["args"] = args
        seen["env"] = run.env()
        return SimpleNamespace(returncode=0)

    run.terraform = fake_terraform
    monkeypatch.setattr(
        cbd,
        "judge_terraform_replan",
        lambda code, plan, tail: (
            {"status": "converged", "detail": "empty", "changes": []}
            if code == 0
            else {"status": "drift", "detail": "not empty", "changes": ["x"]}
        ),
    )
    assert run.phase_replan() == "empty"
    assert "-detailed-exitcode" in seen["args"]
    assert seen["env"]["AWS_SESSION_TOKEN"] == CREDS["SessionToken"]
    assert run.assumed[-1]["RoleSessionName"] == nocfn.session_name(STACK, "replan")

    run.terraform = lambda directory, *a, log, timeout=0, check=True: SimpleNamespace(
        returncode=2
    )
    run.terraform_capture = lambda *a: "{}"
    with pytest.raises(nocfn.PhaseFailed, match="did not converge"):
        run.phase_replan()


# -- the CloudTrail phase -----------------------------------------------------------


class _Clock:
    """Stands in for the driver's ``time`` module: ``sleep`` advances the clock,
    so a wait that never ends hits its bound instead of hanging the suite."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class _Trail(nocfn.Run):
    """A Run whose CloudTrail answers from fixed events. ``recent`` lists, per
    poll, what the short window after the marker holds; ``window`` is what the
    whole window holds."""

    def __init__(self, settings, recent, window):
        super().__init__(settings)
        self.recent = list(recent)
        self.window = window
        self.ctx["startedAt"] = "2026-12-15T11:00:00+00:00"
        self.polls = 0

    def check_deny(self, purpose):
        assert purpose == "marker"
        return "ok"

    def runner_coverage(self):
        return [], {"taskRole": "t", "createdRolesSeen": 1}

    def lookup(self, source, start, end=None):
        if start > datetime.fromisoformat(self.ctx["startedAt"]):
            batch = (
                self.recent[min(self.polls, len(self.recent) - 1)]
                if self.recent
                else []
            )
            if source == nocfn.EVENT_SOURCES[-1]:
                self.polls += 1
            return [e for e in batch if e["source"] == source]
        return [e for e in self.window if e["source"] == source]


MARKERS = [w for w in ALL_WITNESSES if w["session"].endswith("-marker")]


def test_the_check_waits_for_every_witness_then_judges_the_whole_window(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(nocfn, "time", _Clock())
    run = _Trail(_settings(tmp_path), [[], MARKERS[:1], MARKERS], ALL_WITNESSES)
    detail = run.phase_cloudtrail()
    assert run.polls == 3
    assert "4 refused probe call(s)" in detail
    assert run.ctx["cloudtrail"]["offending"] == 0
    assert (tmp_path / "cloudtrail-events.json").is_file()


def test_a_headless_check_has_no_runner_to_cover(monkeypatch, tmp_path):
    """A headless host has no runner, so the runner coverage is not asked for; the
    rest of the check is the same."""
    monkeypatch.setattr(nocfn, "time", _Clock())

    class _HeadlessTrail(_Trail):
        def runner_coverage(self):
            raise AssertionError("a headless run has no runner")

    run = _HeadlessTrail(
        _settings(tmp_path, module_url=HEADLESS_MODULE), [MARKERS], ALL_WITNESSES
    )
    detail = run.phase_cloudtrail()
    assert "headless: no runner" in detail
    assert run.ctx["runnerCoverage"] == {}
    run = _HeadlessTrail(
        _settings(tmp_path, module_url=HEADLESS_MODULE),
        [MARKERS],
        [_event(name="CreateStack"), *ALL_WITNESSES],
    )
    with pytest.raises(nocfn.PhaseFailed, match="cloudformation:CreateStack"):
        run.phase_cloudtrail()


def test_an_offending_event_in_the_window_fails_the_check(monkeypatch, tmp_path):
    monkeypatch.setattr(nocfn, "time", _Clock())
    run = _Trail(
        _settings(tmp_path), [MARKERS], [_event(name="CreateStack"), *ALL_WITNESSES]
    )
    with pytest.raises(nocfn.PhaseFailed, match="cloudformation:CreateStack"):
        run.phase_cloudtrail()
    assert run.ctx["cloudtrail"]["offending"] == 1


def test_a_marker_that_never_arrives_fails_rather_than_passing(monkeypatch, tmp_path):
    monkeypatch.setattr(nocfn, "time", _Clock())
    run = _Trail(_settings(tmp_path), [], [])
    with pytest.raises(nocfn.PhaseFailed, match="cannot answer"):
        run.phase_cloudtrail()


def test_only_the_cloudformation_marker_fails_rather_than_passing(
    monkeypatch, tmp_path
):
    """CloudTrail delivered the CloudFormation marker and nothing from Cloud
    Control: the phase must not read that as a window with no Cloud Control
    call."""
    monkeypatch.setattr(nocfn, "time", _Clock())
    only = [_witness("marker", CFN)]
    run = _Trail(_settings(tmp_path), [only], only)
    with pytest.raises(nocfn.PhaseFailed, match="cloudcontrolapi:ListResources"):
        run.phase_cloudtrail()


def test_a_missing_deploy_time_probe_fails_rather_than_passing(monkeypatch, tmp_path):
    monkeypatch.setattr(nocfn, "time", _Clock())
    run = _Trail(_settings(tmp_path), [MARKERS], MARKERS)
    with pytest.raises(nocfn.PhaseFailed, match="for the probe session"):
        run.phase_cloudtrail()


# -- the driver's control flow ----------------------------------------------------


def test_the_phases_run_deploy_checks_then_teardown():
    assert nocfn.PHASES[0] == "preflight"
    assert (
        nocfn.PHASES[-4:]
        == nocfn.TEARDOWN_PHASES
        == ("extension-teardown", "destroy", "sweep", "leftover-check")
    )
    order = nocfn.PHASES.index
    assert order("deploy") < order("replan") < order("process") < order("cloudtrail")
    # The extension is installed, re-planned, updated and uninstalled by the CLI
    # before the runner installs it: the runner refuses an extension installed
    # another way, and the CLI's uninstall leaves it uninstalled.
    assert (
        order("process")
        < order("extension-deploy")
        < order("extension-replan")
        < order("extension-update")
        < order("extension-destroy")
        < order("runner-install")
        < order("runner-uninstall")
        < order("cloudtrail")
    )
    # The CloudTrail window must cover every phase that acts, so it is last; the
    # extension's teardown comes before the host's destroy.
    assert order("cloudtrail") == order("extension-teardown") - 1
    assert order("extension-teardown") == order("destroy") - 1


def test_a_headless_run_leaves_out_only_the_extension_phases():
    headless = nocfn.phases_for(nocfn.HEADLESS)
    assert nocfn.phases_for(None) == nocfn.PHASES
    assert headless == tuple(p for p in nocfn.PHASES if p in headless)
    assert set(nocfn.PHASES) - set(headless) == set(nocfn.FEATURE_PLATFORM_PHASES)
    # The extension's phases, and the one that needs the feature platform's
    # Parameter Store contract.
    assert set(nocfn.FEATURE_PLATFORM_PHASES) == {
        *nocfn.EXTENSION_PHASES,
        "cli-process",
    }
    assert "cli-process" in nocfn.PHASES
    for phase in ("deploy", "replan", "no-label", "process", "cloudtrail"):
        assert phase in headless
    assert headless[-3:] == ("destroy", "sweep", "leftover-check")
    assert all(p.startswith(("extension-", "runner-")) for p in nocfn.EXTENSION_PHASES)
    assert nocfn.module_variant(HEADLESS_MODULE) == nocfn.HEADLESS
    assert nocfn.module_variant(MODULE) is None


class _Scripted(nocfn.Run):
    def __init__(self, settings, fail=None):
        super().__init__(settings)
        self.calls = []
        self.fail = fail

    def __getattribute__(self, name):
        if name.startswith("phase_"):
            phase = name[len("phase_") :].replace("_", "-")
            calls = object.__getattribute__(self, "calls")
            fail = object.__getattribute__(self, "fail")

            def stub():
                calls.append(phase)
                if phase == "deploy":
                    self.ctx["created"] = True
                    self.ctx["deployStarted"] = True
                if phase == fail:
                    raise nocfn.PhaseFailed(f"{phase} broke")
                if phase == "preflight":
                    object.__setattr__(self, "preflight_passed", True)
                return "ok"

            return stub
        return object.__getattribute__(self, name)


def test_a_clean_run_executes_every_phase_in_order(tmp_path):
    run = _Scripted(_settings(tmp_path))
    assert run.execute() == 0
    assert run.calls == list(nocfn.PHASES)
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["status"] == "PASS" and result["moduleUrl"] == MODULE
    assert "no-CloudFormation test: PASS" in (tmp_path / "summary.txt").read_text()


@pytest.mark.parametrize(
    "phase",
    [p for p in nocfn.PHASES if p != "preflight" and p not in nocfn.TEARDOWN_PHASES],
)
def test_a_failed_phase_still_destroys_and_sweeps(tmp_path, phase):
    run = _Scripted(_settings(tmp_path), fail=phase)
    assert run.execute() == 1
    assert run.calls[run.calls.index(phase) + 1 :] == list(nocfn.TEARDOWN_PHASES)
    assert json.loads((tmp_path / "result.json").read_text())["status"] == "FAIL"


def test_a_clean_headless_run_executes_its_phases_in_order(tmp_path):
    run = _Scripted(_settings(tmp_path, module_url=HEADLESS_MODULE))
    assert run.execute() == 0
    assert run.calls == list(nocfn.phases_for(nocfn.HEADLESS))
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["status"] == "PASS" and result["variant"] == "headless"
    assert "(headless)" in (tmp_path / "summary.txt").read_text()


@pytest.mark.parametrize("phase", ["deploy", "replan", "process", "cloudtrail"])
def test_a_failed_headless_phase_still_destroys_and_sweeps(tmp_path, phase):
    run = _Scripted(_settings(tmp_path, module_url=HEADLESS_MODULE), fail=phase)
    assert run.execute() == 1
    assert run.calls[run.calls.index(phase) + 1 :] == [
        "destroy",
        "sweep",
        "leftover-check",
    ]


def test_a_preflight_failure_runs_no_teardown(tmp_path):
    run = _Scripted(_settings(tmp_path), fail="preflight")
    assert run.execute() == 1
    assert run.calls == ["preflight"]


def test_stop_after_and_resume(tmp_path):
    first = _Scripted(_settings(tmp_path, stop_after="process"))
    assert first.execute() == 0
    assert first.calls[-1] == "process"
    second = _Scripted(_settings(tmp_path, resume=True))
    assert second.execute() == 0
    after = nocfn.PHASES[nocfn.PHASES.index("process") + 1 :]
    assert second.calls == ["preflight", *after]


# -- arguments ---------------------------------------------------------------------


def _parse(tmp_path, *extra):
    return nocfn.parse_args(
        ["--module-url", MODULE, "--terraform-bin", str(tmp_path / "terraform"), *extra]
    )


def test_the_default_name_is_short_and_usable(tmp_path):
    settings = _parse(tmp_path)
    assert settings.stack_name.startswith("nocfn-")
    assert len(settings.stack_name) <= 25
    assert nocfn.default_stack_name(datetime(2026, 12, 15, 9, 5)) == "nocfn-1215-0905"
    assert settings.admin_email == f"{settings.stack_name}@example.com"
    assert settings.deploy_role_arn is None
    assert settings.work_dir.name == settings.stack_name


def test_every_flag_reaches_the_settings(tmp_path):
    settings = _parse(
        tmp_path,
        "--stack-name",
        "nocfn2",
        "--deploy-role-arn",
        "arn:aws:iam::123456789012:role/d",
        "--terraform-assume-role-arn",
        "arn:aws:iam::123456789012:role/t",
        "--expected-account",
        "123456789012",
        "--parameters",
        "PermissionsBoundaryArn=arn:b",
        "--work-dir",
        str(tmp_path / "w"),
        "--stop-after",
        "process",
        "--keep",
    )
    assert settings.stack_name == "nocfn2"
    assert settings.deploy_role_arn.endswith("role/d")
    assert settings.assume_role_arn.endswith("role/t")
    assert settings.parameters == "PermissionsBoundaryArn=arn:b"
    assert settings.work_dir == (tmp_path / "w").resolve()
    assert settings.stop_after == "process" and settings.keep


@pytest.mark.parametrize(
    "extra",
    [
        ["--resume"],
        ["--stack-name", "Bad_Name"],
        ["--stack-name", "a" * 26],
        # The extension phases need the feature platform and its runner.
        ["--parameters", "EnableFeaturePlatform=false"],
        ["--parameters", "EnableExtensionTerraformRunner=false"],
        ["--parameters", "PermissionsBoundaryArn"],
    ],
)
def test_unusable_arguments_are_refused(tmp_path, extra):
    with pytest.raises(SystemExit):
        _parse(tmp_path, *extra)


@pytest.mark.parametrize(
    "extra",
    [
        # A headless run has no extension phase to stop after.
        ["--stop-after", "extension-deploy"],
        ["--stop-after", "runner-install"],
        ["--parameters", "EnableFeaturePlatform=true"],
    ],
)
def test_unusable_headless_arguments_are_refused(tmp_path, extra):
    with pytest.raises(SystemExit):
        nocfn.parse_args(
            [
                "--module-url",
                HEADLESS_MODULE,
                "--terraform-bin",
                str(tmp_path / "terraform"),
                *extra,
            ]
        )


def test_a_headless_run_takes_the_parameters_a_standard_run_refuses(tmp_path):
    settings = nocfn.parse_args(
        [
            "--module-url",
            HEADLESS_MODULE,
            "--terraform-bin",
            str(tmp_path / "terraform"),
            "--parameters",
            "EnableFeaturePlatform=false",
            "--stop-after",
            "process",
        ]
    )
    assert settings.parameters == "EnableFeaturePlatform=false"
    assert settings.stop_after == "process"


# -- the Makefile target ----------------------------------------------------------


def _make(*args):
    return subprocess.run(
        ["make", "--dry-run", "stacktest-terraform-no-cloudformation", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_target_needs_the_module_url():
    proc = _make()
    assert proc.returncode != 0 and "MODULE_URL" in proc.stderr


def test_the_target_passes_every_value_to_the_driver():
    proc = _make(
        f"MODULE_URL={MODULE}",
        "STACK_NAME=nocfn1",
        "DEPLOY_ROLE_ARN=arn:aws:iam::123456789012:role/d",
        "REGION=us-east-1",
        "EXPECTED_ACCOUNT=123456789012",
        "STOP_AFTER=process",
        "KEEP=1",
        "RESUME=1",
    )
    assert proc.returncode == 0, proc.stderr
    cmd = proc.stdout
    assert "scripts/sdlc/terraform_no_cloudformation_test.py" in cmd
    for expected in (
        f"--module-url {MODULE}",
        "--stack-name nocfn1",
        "--deploy-role-arn arn:aws:iam::123456789012:role/d",
        "--region us-east-1",
        "--expected-account 123456789012",
        "--stop-after process",
        "--keep",
        "--resume",
    ):
        assert expected in cmd, expected


# -- the real preflight -------------------------------------------------------------


class _Pages:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **_kw):
        return self.pages


class _Client:
    """A fake AWS client: each method answers with a fixed value, and anything
    else is an error, so a call the preflight was not expected to make fails."""

    def __init__(self, answers=None, pages=None):
        self.answers = answers or {}
        self.pages = pages or {}

    def get_paginator(self, name):
        return _Pages(self.pages[name])

    def __getattr__(self, name):
        answers = object.__getattribute__(self, "answers")
        if name not in answers:
            raise AttributeError(name)
        answer = answers[name]

        def call(**_kw):
            if isinstance(answer, Exception):
                raise answer
            return answer

        return call


def _clients(caller_arn, cloudtrail=None):
    from botocore.exceptions import ClientError

    missing = ClientError(
        {
            "Error": {
                "Code": "ValidationError",
                "Message": "Stack with id x does not exist",
            }
        },
        "DescribeStacks",
    )
    return {
        "sts": _Client(
            {"get_caller_identity": {"Account": "123456789012", "Arn": caller_arn}}
        ),
        "iam": _Client(
            {
                "get_account_summary": {
                    "SummaryMap": {"RolesQuota": 1000, "Roles": 10}
                },
                "get_role": {
                    "Role": {"Arn": "arn:aws:iam::123456789012:role/team/ops/Admin"}
                },
            },
            {"list_roles": [{"Roles": []}]},
        ),
        "cloudtrail": _Client(
            {"lookup_events": cloudtrail if cloudtrail is not None else {"Events": []}}
        ),
        "cloudformation": _Client({"describe_stacks": missing}),
        "s3": _Client({"list_buckets": {"Buckets": []}}),
        "dynamodb": _Client(pages={"list_tables": [{"TableNames": []}]}),
        "logs": _Client(pages={"describe_log_groups": [{"logGroups": []}]}),
        "cognito-idp": _Client(pages={"list_user_pools": [{"UserPools": []}]}),
        "kms": _Client(),
        "bedrock-data-automation": _Client(),
        "ec2": _Client({"describe_network_interfaces": {"NetworkInterfaces": []}}),
    }


class _Preflight(nocfn.Run):
    def __init__(self, settings, clients):
        super().__init__(settings)
        self._boto_cache.update(clients)

    def terraform_capture(self, directory, *args):
        assert args == ("version", "-json")
        return json.dumps({"terraform_version": "1.15.0"})


SESSION_ARN = "arn:aws:sts::123456789012:assumed-role/Admin/i-0123456789abcdef0"


def test_the_real_preflight_defaults_to_the_callers_own_role_with_its_path(tmp_path):
    """The session ARN leaves out the role's path, so the role is read from IAM."""
    run = _Preflight(_parse(tmp_path, "--stack-name", STACK), _clients(SESSION_ARN))
    detail = run.phase_preflight()
    assert run.preflight_passed
    assert run.ctx["deployRoleArn"] == "arn:aws:iam::123456789012:role/team/ops/Admin"
    assert run.ctx["startedAt"] and "module 0.6.19" in detail


def test_the_real_preflight_takes_the_role_it_is_given(tmp_path):
    role = "arn:aws:iam::123456789012:role/idp-1-iam-TFDeployRole"
    run = _Preflight(
        _parse(tmp_path, "--stack-name", STACK, "--deploy-role-arn", role),
        _clients("arn:aws:iam::123456789012:user/someone"),
    )
    run.phase_preflight()
    assert run.ctx["deployRoleArn"] == role


def test_the_real_preflight_refuses_a_caller_with_no_role_to_default_to(tmp_path):
    run = _Preflight(
        _parse(tmp_path, "--stack-name", STACK),
        _clients("arn:aws:iam::123456789012:user/someone"),
    )
    with pytest.raises(nocfn.PhaseFailed, match="--deploy-role-arn"):
        run.phase_preflight()
    assert not run.preflight_passed


def test_the_real_preflight_refuses_without_cloudtrail_access(tmp_path):
    """Found before the hour-long deploy, not after it."""
    from botocore.exceptions import ClientError

    denied = ClientError({"Error": {"Code": "AccessDeniedException"}}, "LookupEvents")
    run = _Preflight(
        _parse(tmp_path, "--stack-name", STACK), _clients(SESSION_ARN, denied)
    )
    with pytest.raises(nocfn.PhaseFailed, match="cloudtrail:LookupEvents"):
        run.phase_preflight()
    assert not run.preflight_passed


def test_the_real_preflight_refuses_the_govcloud_variant(tmp_path):
    settings = _parse(tmp_path, "--stack-name", STACK)
    settings.module_url = MODULE.replace("idp-terraform-0", "idp-terraform-govcloud-0")
    run = _Preflight(settings, _clients(SESSION_ARN))
    with pytest.raises(nocfn.PhaseFailed, match="govcloud variant"):
        run.phase_preflight()


def test_the_real_preflight_takes_the_headless_variant(tmp_path):
    settings = _parse(tmp_path, "--stack-name", STACK)
    settings.module_url = HEADLESS_MODULE
    run = _Preflight(settings, _clients(SESSION_ARN))
    run.phase_preflight()
    assert run.preflight_passed and run.ctx["variant"] == "headless"


def test_a_resumed_run_refuses_another_variant(tmp_path):
    """A work directory's run of one variant cannot be resumed with the other's
    module: the deployment is the one the first run made."""
    settings = _parse(tmp_path, "--stack-name", STACK)
    run = _Preflight(settings, _clients(SESSION_ARN))
    run.phase_preflight()
    assert run.ctx["variant"] is None
    settings.module_url = HEADLESS_MODULE
    with pytest.raises(nocfn.PhaseFailed, match="headless variant here but standard"):
        run.phase_preflight()


# -- the extension and the runner: pure judgements -----------------------------------

EXT = f"{STACK}-feature-docs-by-status"
TEMPLATE_URL = (
    "https://b.s3.us-west-2.amazonaws.com/p/extensions/docs-by-status/template.yaml"
)
# The shape extension_terraform_host.generate_configuration gives cliCommand.
CLI_COMMAND = (
    " \\\n    ".join(
        [
            "idp-feature-cli deploy --terraform",
            f"--template-url {TEMPLATE_URL}",
            f"--host-stack-name {STACK}",
            "--region us-west-2",
            "--terraform-state s3://<your-terraform-state-bucket>/idp-extensions/x",
            "--terraform-use-lockfile",
        ]
    )
    + "\n"
)
REGISTERED = {
    "featureId": "docs-by-status",
    "installedVersion": "0.2.6",
    "stackName": EXT,
    "deployer": "terraform",
}


def test_the_sample_extension_is_published_bundled_and_installable_by_the_runner():
    """The driver names the sample extension; it must be the one the publish puts
    in the catalog, and not one the runner refuses to install."""
    import yaml

    manifest = REPO_ROOT / "feature-platform" / "sample-feature" / "feature.yaml"
    assert yaml.safe_load(manifest.read_text())["featureId"] == nocfn.FEATURE_ID
    bundled = yaml.safe_load(
        (REPO_ROOT / "config_library" / "extensions-oss.yaml").read_text()
    )
    assert "feature-platform/sample-feature" in [f["path"] for f in bundled["features"]]
    runner_api = (
        REPO_ROOT
        / "feature-platform/main-stack-extensions/lambdas/extension_terraform/index.py"
    ).read_text()
    refused = runner_api.split("RUNNER_CANNOT_CREATE = {", 1)[1].split("\n}", 1)[0]
    assert f'"{nocfn.FEATURE_ID}"' not in refused
    assert nocfn.extension_stack_name(STACK) == EXT


def test_the_host_is_deployed_with_the_feature_platform_and_its_runner():
    assert nocfn.host_parameters(None) == (
        "EnableFeaturePlatform=true,EnableExtensionTerraformRunner=true"
    )
    # The caller's parameters are kept, and saying the same is not a conflict.
    assert nocfn.host_parameters(
        "PermissionsBoundaryArn=arn:b,EnableFeaturePlatform=TRUE"
    ) == (
        "PermissionsBoundaryArn=arn:b,EnableFeaturePlatform=true,"
        "EnableExtensionTerraformRunner=true"
    )
    with pytest.raises(ValueError, match="EnableExtensionTerraformRunner=true"):
        nocfn.host_parameters("EnableExtensionTerraformRunner=false")
    with pytest.raises(ValueError, match="not K=V"):
        nocfn.parse_parameters("PermissionsBoundaryArn")


def test_the_headless_host_gets_the_callers_parameters_alone():
    assert nocfn.host_parameters(None, nocfn.HEADLESS) == ""
    assert nocfn.host_parameters("PermissionsBoundaryArn=arn:b", "headless") == (
        "PermissionsBoundaryArn=arn:b"
    )
    # Saying the feature platform is off is harmless; asking for it is refused.
    assert nocfn.host_parameters("EnableFeaturePlatform=false", "headless") == (
        "EnableFeaturePlatform=false"
    )
    with pytest.raises(ValueError, match="no feature platform"):
        nocfn.host_parameters("EnableFeaturePlatform=true", "headless")


def test_a_list_value_stays_one_parameter():
    """The CI build passes the test VPC's subnet lists; a comma starts a new
    parameter only when a Key= follows it, as idp-cli's parser reads it."""
    assert nocfn.parse_parameters(
        "PermissionsBoundaryArn=arn:b,PrivateSubnetIds=subnet-a,subnet-b,"
        "DeployInVPC=true"
    ) == {
        "PermissionsBoundaryArn": "arn:b",
        "PrivateSubnetIds": "subnet-a,subnet-b",
        "DeployInVPC": "true",
    }
    assert nocfn.host_parameters("PrivateSubnetIds=subnet-a,subnet-b") == (
        "PrivateSubnetIds=subnet-a,subnet-b,EnableFeaturePlatform=true,"
        "EnableExtensionTerraformRunner=true"
    )


def test_the_template_url_is_the_one_the_web_ui_shows():
    assert nocfn.template_url_from_cli_command(CLI_COMMAND) == TEMPLATE_URL
    with pytest.raises(nocfn.PhaseFailed, match="no --template-url"):
        nocfn.template_url_from_cli_command("idp-feature-cli deploy --terraform")


def test_the_api_and_pool_come_from_the_web_uis_runtime_config():
    config = {
        "apiBaseUrl": "https://api.example.com/prod/",
        "userPoolId": "us-west-2_x",
        "userPoolClientId": "c",
        "region": "us-west-2",
    }
    assert nocfn.runtime_api(config) == {
        "api": "https://api.example.com/prod",
        "pool": "us-west-2_x",
        "client": "c",
    }
    with pytest.raises(nocfn.PhaseFailed, match="client"):
        nocfn.runtime_api({**config, "userPoolClientId": ""})


@pytest.mark.parametrize(
    "features, installed, words",
    [
        ([REGISTERED], True, None),
        ([], True, "did not register"),
        ([{**REGISTERED, "deployer": "cloudformation"}], True, "not terraform"),
        ([{**REGISTERED, "stackName": "other"}], True, f"not {EXT}"),
        ([], False, None),
        ([{**REGISTERED, "featureId": "pii-anonymizer"}], False, None),
        ([REGISTERED], False, "still in listInstalledFeatures"),
        (None, False, None),
    ],
)
def test_the_registration_must_match_the_install(features, installed, words):
    problems = nocfn.registration_problems(features, EXT, installed)
    if words is None:
        assert problems == []
    else:
        assert problems and words in problems[0]


def _ext_show(functions=("f1", "f2"), roles=(f"{EXT}-FeatureApiRole-1",)):
    resources = [
        {
            "address": f"module.extension.aws_lambda_function.{name}",
            "mode": "managed",
            "type": "aws_lambda_function",
            "name": name,
            "values": {"function_name": f"{EXT}-{name}"},
        }
        for name in functions
    ] + [
        {
            "address": f"module.extension.aws_iam_role.r{i}",
            "mode": "managed",
            "type": "aws_iam_role",
            "name": f"r{i}",
            "values": {"name": role},
        }
        for i, role in enumerate(roles)
    ]
    return {
        "values": {
            "root_module": {
                "child_modules": [
                    {"address": "module.extension", "resources": resources}
                ]
            }
        }
    }


def test_functions_and_roles_are_read_from_the_extensions_state():
    show = _ext_show()
    assert nocfn.lambda_functions(show) == [f"{EXT}-f1", f"{EXT}-f2"]
    assert nocfn.iam_role_names(show) == [f"{EXT}-FeatureApiRole-1"]


@pytest.mark.parametrize(
    "plan, words",
    [
        ({"add": 0, "change": 3, "destroy": 0}, None),
        ({"add": 1, "change": 0, "destroy": 1}, None),
        ({"add": 0, "change": 0, "destroy": 0}, "changes nothing"),
        (None, "no `Plan:` line"),
    ],
)
def test_the_update_must_apply_a_plan_that_changes_something(plan, words):
    problems = nocfn.update_plan_problems(plan)
    assert problems == [] if words is None else words in problems[0]


@pytest.mark.parametrize(
    "after, words",
    [
        ({"a": "DEBUG", "b": "DEBUG", "boot": "INFO"}, None),
        ({"a": "INFO", "b": "INFO", "boot": "INFO"}, "did not reach"),
        ({"a": "WARN", "b": "DEBUG", "boot": "INFO"}, "other than DEBUG"),
        ({"a2": "DEBUG", "b": "DEBUG", "boot": "INFO"}, "in place"),
    ],
)
def test_the_update_must_reach_the_functions_in_place(after, words):
    before = {"a": "INFO", "b": "INFO", "boot": "INFO"}
    problems = nocfn.log_level_problems(before, after)
    assert problems == [] if words is None else words in problems[0]


def test_only_the_extensions_own_resources_are_leftovers():
    listing = {
        "functions": [f"{EXT}-FeatureApiFunction-x", f"{STACK}-QueueSender-x"],
        "repositories": [f"{EXT}-imagerepository-x", f"{STACK}-imagerepository"],
        "apis": [f"{EXT}-FeatureHttpApi", f"{EXT}2-FeatureHttpApi"],
        "log groups": [f"/{EXT}/lambda/FeatureApiFunction"],
    }
    assert nocfn.extension_leftovers(listing, EXT) == sorted(
        [
            f"HTTP API {EXT}-FeatureHttpApi",
            f"function {EXT}-FeatureApiFunction-x",
            f"log group /{EXT}/lambda/FeatureApiFunction",
            f"repository {EXT}-imagerepository-x",
        ]
    )
    assert nocfn.extension_leftovers({}, EXT) == []


@pytest.mark.parametrize(
    "run, action, words",
    [
        (
            {"action": "install", "status": "SUCCEEDED", "message": "Installed x 1"},
            "install",
            None,
        ),
        (
            {"action": "uninstall", "status": "SUCCEEDED", "message": "Uninstalled x"},
            "uninstall",
            None,
        ),
        (
            {"action": "install", "status": "FAILED", "message": "boom"},
            "install",
            "ended FAILED: boom",
        ),
        (
            {"action": "update", "status": "SUCCEEDED", "message": "Updated x"},
            "install",
            "not install",
        ),
        (
            {"action": "install", "status": "SUCCEEDED", "message": "Updated x"},
            "install",
            "not Installed",
        ),
        (None, "install", "no record"),
    ],
)
def test_a_runner_run_must_succeed_at_what_it_was_asked(run, action, words):
    problems = nocfn.runner_run_problems(run, action)
    if words is None:
        assert problems == []
    else:
        assert problems and any(words in p for p in problems)


def _host_show(task=f"{STACK}-FEATUREPLATFORMSTACK-ExtensionTerraf-1", execution=None):
    execution = execution or task.replace("-1", "-2")
    return {
        "values": {
            "root_module": {
                "child_modules": [
                    {
                        "address": "module.idp.module.featureplatformstack",
                        "resources": [
                            {
                                "address": f"x.aws_iam_role.{resource}",
                                "mode": "managed",
                                "type": "aws_iam_role",
                                "name": resource,
                                "values": {"name": name},
                            }
                            for resource, name in (
                                ("extension_terraform_runner_task_role", task),
                                (
                                    "extension_terraform_runner_execution_role",
                                    execution,
                                ),
                                ("some_other_role", f"{STACK}-Other"),
                            )
                        ],
                    }
                ]
            }
        }
    }


def test_the_runners_roles_are_told_apart_by_their_resource_names():
    task = f"{STACK}-FEATUREPLATFORMSTACK-ExtensionTerraf-1"
    assert nocfn.runner_roles(_host_show(task)) == {
        "task": task,
        "execution": task.replace("-1", "-2"),
    }
    with pytest.raises(nocfn.PhaseFailed, match="EnableExtensionTerraformRunner"):
        nocfn.runner_roles(_show())


def test_a_role_not_named_after_the_deployment_is_unattributed():
    names = [f"{STACK}-A", f"{STACK}0-B", "other"]
    assert nocfn.unattributed_roles(names, STACK) == [f"{STACK}0-B", "other"]
    # Each such role's CloudFormation call is read as unrelated: the gap this
    # check names.
    out = nocfn.classify_events(
        [_event(name="CreateStack", role=f"{STACK}0-B", session="t")], STACK
    )
    assert out["offending"] == [] and out["unrelated"] == 1


TASK_ROLE = f"{STACK}-FEATUREPLATFORMSTACK-ExtensionTerraf-1"


def test_the_runner_witnesses_need_the_task_role_and_a_role_it_created():
    by_task = _event(
        name="CreateFunction20150331",
        source="lambda.amazonaws.com",
        role=TASK_ROLE,
        session="0123abcd",
    )
    by_created = _event(
        name="PutImage",
        source="ecr.amazonaws.com",
        role=f"{EXT}-ImageBootstrapRole-x",
        session=f"{EXT}-ImageBootstrap",
    )
    assert nocfn.runner_witness_problems([by_task, by_created], TASK_ROLE, EXT) == []
    only_task = nocfn.runner_witness_problems([by_task], TASK_ROLE, EXT)
    assert len(only_task) == 1 and "a role the runner created" in only_task[0]
    only_created = nocfn.runner_witness_problems([by_created], TASK_ROLE, EXT)
    assert len(only_created) == 1 and "task role" in only_created[0]
    # Another extension's role is not one this run created.
    other = {**by_created, "role": f"{EXT}2-ImageBootstrapRole-x"}
    assert len(nocfn.runner_witness_problems([by_task, other], TASK_ROLE, EXT)) == 1
    # And the events the witnesses are read from are attributed by classify_events:
    # a CloudFormation call by either role is offending.
    for record in (by_task, by_created):
        cfn = {**record, "source": CFN, "name": "DescribeStacks"}
        assert nocfn.classify_events([cfn], STACK)["offending"] == [cfn]


def test_every_extension_session_is_held_to_the_deploys_rule():
    for purpose in nocfn.EXTENSION_PURPOSES:
        record = _event(
            name="DescribeStacks", session=nocfn.session_name(STACK, purpose)
        )
        assert nocfn.classify_events([record], STACK)["offending"] == [record]


# -- the extension and the runner: the phases -------------------------------------


class _Ext(nocfn.Run):
    """A Run whose STS, idp-feature-cli, web UI API, Lambda reads and listings are
    fakes. ``answers`` maps an API operation to a function of its arguments."""

    def __init__(self, settings, answers=None):
        super().__init__(settings)
        self.ctx["deployRoleArn"] = "arn:aws:iam::123456789012:role/deployer"
        self.assumed = []
        assumed = self.assumed

        class _Sts:
            def assume_role(self, **kw):
                assumed.append(kw)
                return {"Credentials": dict(CREDS)}

        self._boto_cache["sts"] = _Sts()
        self.answers = answers or {}
        self.calls = []
        self.cli = []
        self.cli_code = 0
        self.cli_log = ""
        self.ext_show = _ext_show()
        self.levels = []
        self.listing = {}
        self.state = []
        self.api_sessions = []

    def session(self):
        return self.assumed[-1]["RoleSessionName"]

    def api_session(self, creds):
        assert creds == CREDS
        self.api_sessions.append(self.session())
        return "https://api", "token"

    def api(self, base, token, op, args):
        self.calls.append((op, dict(args)))
        return self.answers[op](args)

    def feature_cli(self, *args, log, timeout=3600):
        self.cli.append(
            {"args": list(args), "env": self.env(), "session": self.session()}
        )
        (self.work / "logs" / log).write_text(self.cli_log)
        return self.cli_code

    def show(self, directory=None):
        assert directory == self.ext_dir
        return self.ext_show

    def function_log_levels(self, creds, functions):
        assert creds == CREDS
        return dict(self.levels.pop(0))

    def extension_listing(self, creds):
        assert creds == CREDS
        return self.listing

    def extension_state_addresses(self):
        return list(self.state)


def _flag(args, name):
    return args[args.index(name) + 1]


def _configured(runner=True):
    return {
        "getExtensionTerraformConfiguration": lambda a: {
            "runnerEnabled": runner,
            "cliCommand": CLI_COMMAND,
            "version": "0.2.6",
            "moduleUrl": "https://b/m.zip",
        },
        "listInstalledFeatures": lambda a: [REGISTERED],
    }


def test_the_extension_is_installed_with_the_command_the_web_ui_shows(tmp_path):
    run = _Ext(
        _settings(tmp_path, parameters="PermissionsBoundaryArn=arn:b"), _configured()
    )
    run.cli_log = "Plan: 9 to add, 0 to change, 0 to destroy.\n"
    detail = run.phase_extension_deploy()
    assert run.calls[0] == (
        "getExtensionTerraformConfiguration",
        {"featureId": "docs-by-status", "action": "install"},
    )
    (call,) = run.cli
    args = call["args"]
    assert args[:2] == ["deploy", "--terraform"]
    assert _flag(args, "--template-url") == TEMPLATE_URL
    assert _flag(args, "--host-stack-name") == STACK
    assert _flag(args, "--terraform-dir") == str(run.ext_dir)
    # The host's boundary, which the deploy role requires on every role it creates.
    assert _flag(args, "--permissions-boundary-arn") == "arn:b"
    assert "--destroy" not in args
    # Under a fresh denied session, and nothing else to fall back to.
    assert call["session"] == nocfn.session_name(STACK, "ext-deploy")
    assert json.loads(run.assumed[-1]["Policy"]) == nocfn.session_policy()
    assert call["env"]["AWS_SESSION_TOKEN"] == CREDS["SessionToken"]
    assert "AWS_PROFILE" not in call["env"]
    assert run.api_sessions == [nocfn.session_name(STACK, "ext-deploy")] * 2
    # The registration is read back, and the roles recorded for the CloudTrail
    # phase.
    assert run.calls[-1] == ("listInstalledFeatures", {})
    assert run.ctx["extension"]["roles"] == [f"{EXT}-FeatureApiRole-1"]
    assert run.ctx["extension"]["templateUrl"] == TEMPLATE_URL
    assert run.ctx["extensionStarted"]
    assert "9 resources created" in detail and "installed by terraform" in detail


def test_a_host_without_the_runner_is_refused_before_anything_is_installed(tmp_path):
    run = _Ext(_settings(tmp_path), _configured(runner=False))
    with pytest.raises(nocfn.PhaseFailed, match="runner is off"):
        run.phase_extension_deploy()
    assert run.cli == [] and not run.ctx.get("extensionStarted")


def test_an_install_that_does_not_register_fails(tmp_path):
    answers = {**_configured(), "listInstalledFeatures": lambda a: []}
    run = _Ext(_settings(tmp_path), answers)
    with pytest.raises(nocfn.PhaseFailed, match="did not register"):
        run.phase_extension_deploy()


def test_a_failed_extension_command_fails_with_its_log(tmp_path):
    run = _Ext(_settings(tmp_path), _configured())
    run.cli_code = 1
    run.cli_log = "Error: AccessDenied\n"
    with pytest.raises(nocfn.PhaseFailed, match="exited 1") as raised:
        run.phase_extension_deploy()
    assert "AccessDenied" in str(raised.value)


def test_the_extensions_replan_runs_in_its_directory_under_a_fresh_session(
    monkeypatch, tmp_path
):
    import codebuild_deployment as cbd

    run = _Ext(_settings(tmp_path))
    seen = {}

    def fake_terraform(directory, *args, log, timeout=0, check=True):
        seen.update(directory=directory, args=args, env=run.env())
        return SimpleNamespace(returncode=seen.get("code", 0))

    run.terraform = fake_terraform
    run.terraform_capture = lambda *a: "{}"
    monkeypatch.setattr(
        cbd,
        "judge_terraform_replan",
        lambda code, plan, tail: (
            {"status": "converged", "detail": "empty", "changes": []}
            if code == 0
            else {"status": "drift", "detail": "not empty", "changes": ["x"]}
        ),
    )
    assert run.phase_extension_replan() == "empty"
    assert seen["directory"] == run.ext_dir
    assert "-detailed-exitcode" in seen["args"]
    assert seen["env"]["AWS_SESSION_TOKEN"] == CREDS["SessionToken"]
    assert run.session() == nocfn.session_name(STACK, "ext-replan")
    seen["code"] = 2
    with pytest.raises(nocfn.PhaseFailed, match="extension's re-plan"):
        run.phase_extension_replan()


def _updating(tmp_path, after, log="Plan: 0 to add, 2 to change, 0 to destroy.\n"):
    run = _Ext(_settings(tmp_path))
    run.ctx["extension"] = {"templateUrl": TEMPLATE_URL}
    run.cli_log = log
    run.levels = [{"f1": "INFO", "f2": "INFO", "boot": "INFO"}, after]
    return run


def test_the_update_redeploys_with_the_new_log_level_and_reads_it_back(tmp_path):
    run = _updating(tmp_path, {"f1": "DEBUG", "f2": "DEBUG", "boot": "INFO"})
    detail = run.phase_extension_update()
    (call,) = run.cli
    assert _flag(call["args"], "--log-level") == "DEBUG"
    assert _flag(call["args"], "--terraform-dir") == str(run.ext_dir)
    assert _flag(call["args"], "--template-url") == TEMPLATE_URL
    assert call["session"] == nocfn.session_name(STACK, "ext-update")
    assert "2 of 3 functions now LOG_LEVEL=DEBUG" in detail
    assert run.ctx["extension"]["updatePlan"]["change"] == 2


def test_an_update_that_did_not_reach_the_functions_fails(tmp_path):
    run = _updating(tmp_path, {"f1": "INFO", "f2": "INFO", "boot": "INFO"})
    with pytest.raises(nocfn.PhaseFailed, match="did not reach"):
        run.phase_extension_update()


def test_an_update_that_planned_nothing_fails(tmp_path):
    run = _updating(
        tmp_path,
        {"f1": "DEBUG", "f2": "DEBUG", "boot": "INFO"},
        log="Plan: 0 to add, 0 to change, 0 to destroy.\n",
    )
    with pytest.raises(nocfn.PhaseFailed, match="changes nothing"):
        run.phase_extension_update()


def _destroying(tmp_path, features=(), state=(), listing=None):
    run = _Ext(_settings(tmp_path), {"listInstalledFeatures": lambda a: list(features)})
    run.ctx["extension"] = {"templateUrl": TEMPLATE_URL}
    run.state = list(state)
    run.listing = listing or {}
    return run


def test_the_uninstall_destroys_and_leaves_nothing(tmp_path):
    run = _destroying(tmp_path)
    detail = run.phase_extension_destroy()
    (call,) = run.cli
    assert call["args"][-1] == "--destroy"
    assert _flag(call["args"], "--terraform-dir") == str(run.ext_dir)
    assert call["session"] == nocfn.session_name(STACK, "ext-destroy")
    assert run.ctx["extensionDestroyed"]
    assert "not in listInstalledFeatures" in detail
    assert "nothing of the extension stands" in detail


@pytest.mark.parametrize(
    "kw, words",
    [
        ({"state": ["module.extension.aws_lambda_function.f"]}, "still lists 1"),
        ({"features": [REGISTERED]}, "still in listInstalledFeatures"),
        (
            {"listing": {"functions": [f"{EXT}-FeatureApiFunction-x"]}},
            "still stand",
        ),
    ],
)
def test_an_uninstall_that_leaves_something_fails(tmp_path, kw, words):
    run = _destroying(tmp_path, **kw)
    with pytest.raises(nocfn.PhaseFailed, match=words):
        run.phase_extension_destroy()
    assert not run.ctx.get("extensionDestroyed")


def _runs(*records):
    """getExtensionTerraformRun answers, one per call; the last one repeats."""
    queue = list(records)

    def answer(args):
        record = queue.pop(0) if len(queue) > 1 else queue[0]
        return {"featureId": "docs-by-status", **record}

    return answer


def _runner(tmp_path, monkeypatch, poll, start=None, features=(REGISTERED,)):
    monkeypatch.setattr(nocfn, "time", _Clock())
    starts = []

    def started(args):
        starts.append(dict(args))
        if start is not None:
            return start(args)
        return {"runId": "r1", "status": "PENDING", "action": args["action"]}

    run = _Ext(
        _settings(tmp_path),
        {
            "startExtensionTerraformRun": started,
            "getExtensionTerraformRun": poll,
            "listInstalledFeatures": lambda a: list(features),
        },
    )
    run.starts = starts
    return run


def test_the_runner_install_is_started_through_the_api_and_waited_for(
    tmp_path, monkeypatch
):
    poll = _runs(
        {
            "runId": "r1",
            "action": "install",
            "status": "RUNNING",
            "logLines": ["a"],
            "nextLogToken": "t1",
        },
        {"runId": "r1", "action": "install", "status": "RUNNING", "logLines": []},
        {
            "runId": "r1",
            "action": "install",
            "status": "SUCCEEDED",
            "message": "Installed docs-by-status 0.2.6",
            "logLines": ["b"],
            "nextLogToken": "t2",
        },
        {
            "runId": "r1",
            "action": "install",
            "status": "SUCCEEDED",
            "message": "Installed docs-by-status 0.2.6",
            "logLines": [],
        },
    )
    run = _runner(tmp_path, monkeypatch, poll)
    detail = run.phase_runner_install()
    assert run.starts == [{"featureId": "docs-by-status", "action": "install"}]
    polls = [args for op, args in run.calls if op == "getExtensionTerraformRun"]
    assert all(p["runId"] == "r1" for p in polls)
    # Each poll asks for the log after the last page it was given.
    assert [p.get("logToken") for p in polls] == [None, "t1", "t1", "t2"]
    assert (tmp_path / "logs" / "runner-install.log").read_text() == "a\nb\n"
    install = run.ctx["runner"]["install"]
    assert install["status"] == "SUCCEEDED" and install["finishedAt"]
    assert run.ctx["runnerInstallStarted"]
    assert run.api_sessions[0] == nocfn.session_name(STACK, "runner")
    assert run.calls[-1] == ("listInstalledFeatures", {})
    assert "run r1 SUCCEEDED" in detail


def test_a_failed_runner_run_fails_the_phase(tmp_path, monkeypatch):
    poll = _runs(
        {"runId": "r1", "action": "install", "status": "FAILED", "message": "boom"}
    )
    run = _runner(tmp_path, monkeypatch, poll)
    with pytest.raises(nocfn.PhaseFailed, match="ended FAILED: boom"):
        run.phase_runner_install()
    # The teardown knows the runner may have left something.
    assert run.ctx["runnerInstallStarted"]


def test_a_runner_run_that_never_ends_fails_rather_than_hanging(tmp_path, monkeypatch):
    poll = _runs({"runId": "r1", "action": "install", "status": "RUNNING"})
    run = _runner(tmp_path, monkeypatch, poll)
    with pytest.raises(nocfn.PhaseFailed, match="had not ended"):
        run.phase_runner_install()


def test_a_run_in_progress_is_waited_for_before_another_starts(tmp_path, monkeypatch):
    attempts = []

    def start(args):
        attempts.append(args)
        if len(attempts) == 1:
            raise nocfn.PhaseFailed(
                "startExtensionTerraformRun answered HTTP 409: b'not finished'"
            )
        return {"runId": "r1", "status": "PENDING"}

    def poll(args):
        if args.get("runId") in (None, "r0"):
            return {
                "runId": "r0",
                "action": "install",
                "status": "SUCCEEDED",
                "message": "Installed docs-by-status 0.2.6",
            }
        return {
            "runId": "r1",
            "action": "uninstall",
            "status": "SUCCEEDED",
            "message": "Uninstalled docs-by-status",
        }

    run = _runner(tmp_path, monkeypatch, poll, start=start, features=())
    run.phase_runner_uninstall()
    assert len(attempts) == 2
    assert run.ctx["runner"]["uninstall"]["runId"] == "r1"
    assert run.ctx["runnerUninstalled"]


def test_another_api_refusal_is_not_waited_out(tmp_path, monkeypatch):
    def start(args):
        raise nocfn.PhaseFailed("startExtensionTerraformRun answered HTTP 403: b''")

    run = _runner(tmp_path, monkeypatch, _runs({}), start=start)
    with pytest.raises(nocfn.PhaseFailed, match="HTTP 403"):
        run.phase_runner_install()


def test_the_runner_uninstall_must_leave_nothing(tmp_path, monkeypatch):
    poll = _runs(
        {
            "runId": "r1",
            "action": "uninstall",
            "status": "SUCCEEDED",
            "message": "Uninstalled docs-by-status",
        }
    )
    run = _runner(tmp_path, monkeypatch, poll, features=())
    assert "nothing of the extension stands" in run.phase_runner_uninstall()
    run = _runner(tmp_path, monkeypatch, poll, features=())
    run.listing = {"repositories": [f"{EXT}-imagerepository-x"]}
    with pytest.raises(nocfn.PhaseFailed, match="still stand"):
        run.phase_runner_uninstall()


def test_the_teardown_removes_what_a_failed_run_left(tmp_path, monkeypatch):
    poll = _runs(
        {
            "runId": "r1",
            "action": "uninstall",
            "status": "SUCCEEDED",
            "message": "Uninstalled docs-by-status",
        }
    )
    run = _runner(tmp_path, monkeypatch, poll)
    run.ctx.update(
        extension={"templateUrl": TEMPLATE_URL},
        extensionStarted=True,
        runnerInstallStarted=True,
    )
    run.state = ["module.extension.aws_lambda_function.f"]
    detail = run.phase_extension_teardown()
    (call,) = run.cli
    assert call["args"][-1] == "--destroy"
    assert call["session"] == nocfn.session_name(STACK, "ext-teardown")
    assert run.starts == [{"featureId": "docs-by-status", "action": "uninstall"}]
    assert run.ctx["runnerUninstalled"]
    assert "the CLI's install destroyed" in detail
    assert "the runner's install uninstalled" in detail


def test_the_teardown_after_a_clean_run_only_checks(tmp_path, monkeypatch):
    run = _runner(tmp_path, monkeypatch, _runs({}))
    run.ctx.update(
        extension={"templateUrl": TEMPLATE_URL},
        extensionStarted=True,
        runnerInstallStarted=True,
        runnerUninstalled=True,
    )
    assert run.phase_extension_teardown() == "nothing of the extension stands"
    assert run.cli == [] and run.starts == []
    run.listing = {"log groups": [f"/{EXT}/lambda/UiDeployerFunction"]}
    with pytest.raises(nocfn.PhaseFailed, match="still stand"):
        run.phase_extension_teardown()


def test_no_extension_means_no_extension_teardown(tmp_path, monkeypatch):
    run = _runner(tmp_path, monkeypatch, _runs({}))
    assert run.phase_extension_teardown() == "no extension was installed"
    assert run.assumed == []


def test_the_leftover_check_counts_the_extensions_resources(tmp_path, monkeypatch):
    import terraform_upgrade_test as tut

    monkeypatch.setattr(tut.Run, "phase_leftover_check", lambda self: "nothing left")
    run = _Ext(_settings(tmp_path))
    assert run.phase_leftover_check() == "nothing left"
    assert run.assumed == []
    run.ctx["extensionStarted"] = True
    assert run.phase_leftover_check() == "nothing left"
    run.listing = {"functions": [f"{EXT}-FeatureApiFunction-x"]}
    with pytest.raises(nocfn.PhaseFailed, match="extension's resources"):
        run.phase_leftover_check()
    assert run.ctx["leftovers"] == [f"function {EXT}-FeatureApiFunction-x"]

    # The extension's leftovers are added to the host's, not put in their place.
    def host_left_a_bucket(self):
        self.ctx["leftovers"] = ["bucket b"]
        raise nocfn.PhaseFailed("1 resources still stand")

    monkeypatch.setattr(tut.Run, "phase_leftover_check", host_left_a_bucket)
    with pytest.raises(nocfn.PhaseFailed, match="and of the extension"):
        run.phase_leftover_check()
    assert run.ctx["leftovers"] == [
        "bucket b",
        f"function {EXT}-FeatureApiFunction-x",
    ]


class _Coverage(_Ext):
    def __init__(self, settings, host, events):
        super().__init__(settings)
        self.host = host
        self.events = events
        self.windows = []
        self.ctx["runner"] = {
            "install": {
                "startedAt": "2026-12-15T12:00:00+00:00",
                "finishedAt": "2026-12-15T12:10:00+00:00",
            }
        }
        self.ctx["extension"] = {"roles": [f"{EXT}-ImageBootstrapRole-x"]}

    def show(self, directory=None):
        assert directory is None
        return self.host

    def lookup(self, source, start, end=None):
        self.windows.append((source, start, end))
        return [e for e in self.events if e["source"] == source]


WITNESS_EVENTS = [
    _event(
        name="CreateFunction20150331",
        source="lambda.amazonaws.com",
        role=TASK_ROLE,
        session="0123abcd",
    ),
    _event(
        name="PutImage",
        source="ecr.amazonaws.com",
        role=f"{EXT}-ImageBootstrapRole-x",
        session="f",
    ),
]


def test_the_runners_coverage_is_shown_from_its_install_window(tmp_path):
    run = _Coverage(_settings(tmp_path), _host_show(TASK_ROLE), WITNESS_EVENTS)
    problems, seen = run.runner_coverage()
    assert problems == []
    assert seen["taskRole"] == TASK_ROLE and seen["taskRoleEvents"] == 1
    assert seen["createdRolesSeen"] == 1
    assert seen["createdRoleEvents"] == [f"ecr:PutImage by {EXT}-ImageBootstrapRole-x"]
    assert {w[0] for w in run.windows} == set(nocfn.RUNNER_WITNESS_SOURCES)
    start = datetime(2026, 12, 15, 11, 59, tzinfo=timezone.utc)
    end = datetime(2026, 12, 15, 12, 12, tzinfo=timezone.utc)
    assert all(w[1:] == (start, end) for w in run.windows)


@pytest.mark.parametrize(
    "change, words",
    [
        ({"host": _host_show(task="other-TaskRole")}, "is not named"),
        ({"events": WITNESS_EVENTS[1:]}, "task role"),
        ({"events": WITNESS_EVENTS[:1]}, "a role the runner created"),
        ({"roles": []}, "no role of the extension was recorded"),
        ({"roles": ["someone-elses-role"]}, "is not named"),
        ({"unfinished": True}, "did not run to an end"),
    ],
)
def test_the_runners_coverage_fails_when_it_cannot_be_shown(tmp_path, change, words):
    run = _Coverage(
        _settings(tmp_path),
        change.get("host", _host_show(TASK_ROLE)),
        change.get("events", WITNESS_EVENTS),
    )
    if "roles" in change:
        run.ctx["extension"]["roles"] = change["roles"]
    if change.get("unfinished"):
        run.ctx["runner"]["install"].pop("finishedAt")
    problems, _ = run.runner_coverage()
    assert any(words in p for p in problems), problems


def test_a_coverage_problem_fails_the_cloudtrail_phase(monkeypatch, tmp_path):
    monkeypatch.setattr(nocfn, "time", _Clock())

    class _Uncovered(_Trail):
        def runner_coverage(self):
            return ["the runner's install did not run to an end"], {}

    run = _Uncovered(_settings(tmp_path), [MARKERS], ALL_WITNESSES)
    with pytest.raises(nocfn.PhaseFailed, match="did not run to an end"):
        run.phase_cloudtrail()


# -- idp-cli by --stack-name through the contract (issue 2965) -------------------


class _CliProcessing(_Deploying):
    """A Run whose idp-cli calls are recorded and answered from a script of
    ``(exit code, log text, stdout)``."""

    def __init__(self, settings, answers):
        super().__init__(settings)
        self.ctx["runId"] = "r1"
        self.answers = list(answers)
        self.calls = []

    def idp_cli(self, *args, log, timeout=0, check=True):
        self.calls.append((list(args), self.env().get("AWS_ACCESS_KEY_ID")))
        code, text, out = self.answers.pop(0)
        with (self.work / "logs" / log).open("a") as f:
            f.write(text)
        return code, out


RESOLVED = (
    f"INFO - Resolved {STACK} through its Parameter Store contract (/idp/{STACK}/*)\n"
)


def _answers(status="COMPLETED", wait_code=0, log=RESOLVED, process_code=0):
    settled = json.dumps({"document_id": "d", "status": status, "exit_code": 0})
    return [(process_code, log, ""), (wait_code, log, ""), (0, log, settled)]


def test_process_and_status_run_by_stack_name_under_a_denied_session(tmp_path):
    run = _CliProcessing(_settings(tmp_path), _answers())

    detail = run.phase_cli_process()

    (process, key1), (status, key2), (settled, key3) = run.calls
    assert process[:3] == ["process", "--stack-name", STACK]
    assert process[process.index("--dir") + 1] == str(tmp_path / "cli-process")
    assert process[process.index("--batch-id") + 1] == nocfn.cli_batch_id("r1")
    document = f"{nocfn.cli_batch_id('r1')}/lending_package.pdf"
    assert status[:3] == ["status", "--stack-name", STACK]
    assert status[status.index("--document-id") + 1] == document
    assert "--wait" in status
    assert settled[settled.index("--document-id") + 1] == document
    assert settled[settled.index("--format") + 1] == "json"
    assert (tmp_path / "cli-process" / "lending_package.pdf").is_file()
    # All three run with the denied session's credentials, which the CloudTrail
    # phase holds to "no CloudFormation call at all".
    assert key1 == key2 == key3 == CREDS["AccessKeyId"]
    (assumed,) = run.assumed
    assert assumed["RoleSessionName"] == nocfn.session_name(STACK, "cli-process")
    assert json.loads(assumed["Policy"]) == nocfn.session_policy()
    # Read back as a deploy session, so every CloudFormation event of it offends.
    assert nocfn.session_purpose(assumed["RoleSessionName"], STACK) == "deploy"
    assert "cli-process" in nocfn.DEPLOY_PURPOSES
    assert run.ctx["cliDocument"] == {"id": document, "status": "COMPLETED"}
    assert document in detail


def test_a_document_held_for_review_was_processed(tmp_path):
    """The default configuration holds a document with low-confidence fields for
    review, and ``--wait`` then exits 2 (measured live); its processing has still
    finished."""
    run = _CliProcessing(_settings(tmp_path), _answers("HITL_IN_PROGRESS", 2))
    run.phase_cli_process()
    assert run.ctx["cliDocument"]["status"] == "HITL_IN_PROGRESS"


@pytest.mark.parametrize("status", ["FAILED", "RUNNING", "NOT_FOUND"])
def test_a_document_that_was_not_processed_fails_the_phase(tmp_path, status):
    run = _CliProcessing(_settings(tmp_path), _answers(status, 1))
    with pytest.raises(nocfn.PhaseFailed, match=f"reports {status}"):
        run.phase_cli_process()


def test_a_status_with_no_answer_fails_the_phase(tmp_path):
    answers = _answers()
    answers[-1] = (1, RESOLVED, "Batch not found: x")
    run = _CliProcessing(_settings(tmp_path), answers)
    with pytest.raises(nocfn.PhaseFailed, match="reports no status"):
        run.phase_cli_process()


def test_a_process_that_fails_stops_before_status(tmp_path):
    run = _CliProcessing(_settings(tmp_path), _answers(process_code=1))
    with pytest.raises(nocfn.PhaseFailed, match="process --dir exited 1"):
        run.phase_cli_process()
    assert len(run.calls) == 1


@pytest.mark.parametrize(
    "text, words",
    [
        ("", "never logged"),
        (
            f"INFO - Resolved {STACK} through CloudFormation (11 resources)\n",
            "never logged",
        ),
        (
            RESOLVED
            + f"INFO - Resolved {STACK} through CloudFormation (11 resources)\n",
            "through CloudFormation",
        ),
    ],
)
def test_the_logs_must_show_the_contract_answered(tmp_path, text, words):
    run = _CliProcessing(_settings(tmp_path), _answers(log=text))
    with pytest.raises(nocfn.PhaseFailed, match=words):
        run.phase_cli_process()


def test_the_cli_process_phase_follows_the_document_phase():
    order = nocfn.PHASES.index
    assert order("process") < order("cli-process") < order("extension-deploy")


def test_a_failed_cli_process_reports_its_log_tail(tmp_path, monkeypatch):
    import contextlib

    run = nocfn.Run(_settings(tmp_path))
    run.ctx.setdefault("runId", "r1")
    monkeypatch.setattr(run, "denied_identity", lambda name: contextlib.nullcontext())

    def idp_cli(*args, log, check=True, **kw):
        (run.work / "logs" / log).write_text("Error: no deployment found\n")
        return 1, ""

    monkeypatch.setattr(run, "idp_cli", idp_cli)
    with pytest.raises(nocfn.PhaseFailed) as failed:
        run.phase_cli_process()
    assert str(failed.value).endswith("Error: no deployment found")


def test_a_document_cli_status_did_not_settle_reports_its_log_tail(
    tmp_path, monkeypatch
):
    import contextlib

    run = nocfn.Run(_settings(tmp_path))
    monkeypatch.setattr(run, "denied_identity", lambda name: contextlib.nullcontext())

    def idp_cli(*args, log, check=True, **kw):
        if args[0] == "status":
            (run.work / "logs" / log).write_text("Error: status read timed out\n")
            return 1, ""
        return 0, ""

    monkeypatch.setattr(run, "idp_cli", idp_cli)
    with pytest.raises(nocfn.PhaseFailed) as failed:
        run.phase_cli_process()
    assert "see logs/cli-status.log; last lines:\nError: status read timed out" in str(
        failed.value
    )
