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
        nocfn.PHASES[-3:]
        == nocfn.TEARDOWN_PHASES
        == ("destroy", "sweep", "leftover-check")
    )
    order = nocfn.PHASES.index
    assert order("deploy") < order("replan") < order("process") < order("cloudtrail")
    # The CloudTrail window must cover the document's processing, so it is last.
    assert order("cloudtrail") == order("destroy") - 1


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
    "phase", ["deploy", "replan", "no-label", "process", "cloudtrail"]
)
def test_a_failed_phase_still_destroys_and_sweeps(tmp_path, phase):
    run = _Scripted(_settings(tmp_path), fail=phase)
    assert run.execute() == 1
    assert run.calls[run.calls.index(phase) + 1 :] == list(nocfn.TEARDOWN_PHASES)
    assert json.loads((tmp_path / "result.json").read_text())["status"] == "FAIL"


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
    assert second.calls == ["preflight", "cloudtrail", *nocfn.TEARDOWN_PHASES]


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
    ],
)
def test_unusable_arguments_are_refused(tmp_path, extra):
    with pytest.raises(SystemExit):
        _parse(tmp_path, *extra)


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


def test_the_real_preflight_refuses_a_module_variant(tmp_path):
    settings = _parse(tmp_path, "--stack-name", STACK)
    settings.module_url = MODULE.replace("idp-terraform-0", "idp-terraform-headless-0")
    run = _Preflight(settings, _clients(SESSION_ARN))
    with pytest.raises(nocfn.PhaseFailed, match="headless variant"):
        run.phase_preflight()
