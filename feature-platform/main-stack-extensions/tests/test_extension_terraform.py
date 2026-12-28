"""Unit tests for the extension_terraform Lambda (Terraform host only).

S3 and DynamoDB are moto; ECS, CloudWatch Logs and EC2 are replaced by
recorders on the module, because what matters is what the function asks them.
"""

from __future__ import annotations

import hashlib
import io
import json
import time
import zipfile
from pathlib import Path

import boto3
import pytest
from _helpers import make_appsync_event
from botocore.exceptions import ClientError, EndpointConnectionError

REGION = "us-east-1"
HOST = "xc-host"
PREFIX = "idp"
BASE = f"{PREFIX}/extensions/sample-feature"
CATALOG_KEY = "config_library/catalog.json"
MANIFEST = {
    "extension": True,
    "parameters": {
        "MainStackName": {
            "variable": "main_stack_name",
            "type": "String",
            "required": True,
            "sensitive": False,
        },
        "FeatureBucket": {
            "variable": "feature_bucket",
            "type": "String",
            "required": True,
            "sensitive": False,
        },
        # Every bundled extension takes one.
        "PermissionsBoundaryArn": {
            "variable": "permissions_boundary_arn",
            "type": "String",
            "required": False,
            "sensitive": False,
        },
    },
    "retainedAddresses": [],
    "outputs": [],
}


#: A runner state holding the extension, and the one an uninstall leaves.
HELD_STATE = json.dumps(
    {"version": 4, "resources": [{"mode": "managed", "type": "aws_s3_bucket"}]}
).encode()
EMPTIED_STATE = json.dumps({"version": 4, "resources": []}).encode()


class _Ecs:
    def __init__(self):
        self.started = []
        self.status = "RUNNING"
        self.fail = False

    def run_task(self, **kwargs):
        self.started.append(kwargs)
        if self.fail:
            return {"tasks": [], "failures": [{"arn": "x", "reason": "RESOURCE:ENI"}]}
        return {
            "tasks": [
                {
                    "taskArn": f"arn:aws:ecs:us-east-1:123456789012:task/c/t{len(self.started)}"
                }
            ]
        }

    def describe_tasks(self, cluster, tasks):
        return {
            "tasks": [
                {
                    "taskArn": tasks[0],
                    "lastStatus": self.status,
                    "stoppedReason": "Essential container in task exited",
                    "containers": [{"name": "runner", "exitCode": 137}],
                }
            ]
        }


class _Logs:
    def get_log_events(self, **kwargs):
        assert kwargs["logStreamName"].startswith("run/runner/t")
        if kwargs.get("nextToken") == "f/2":
            return {"events": [], "nextForwardToken": "f/2"}
        return {
            "events": [{"message": "terraform init"}, {"message": "Apply complete!"}],
            "nextForwardToken": "f/2",
        }


class _Ec2:
    """The default VPC, and the account's VPC Block Public Access setting
    (``bpa_mode``) with its exclusions (``exclusions``, paged ``page_size`` at a
    time); ``bpa_error`` makes reading the setting fail."""

    def __init__(self):
        self.bpa_mode = "off"
        self.exclusions: list = []
        self.page_size = 1000
        self.bpa_error = None
        self.bpa_reads = 0
        self.exclusions_allowed = "allowed"
        self.subnets_error = None
        self.raise_on_read = {}

    def describe_vpcs(self, Filters):
        return {"Vpcs": [{"VpcId": "vpc-default"}]}

    def describe_subnets(self, Filters):
        if "subnets" in self.raise_on_read:
            raise self.raise_on_read["subnets"]
        if self.subnets_error:
            raise ClientError(
                {"Error": {"Code": self.subnets_error, "Message": "slow down"}},
                "DescribeSubnets",
            )
        return {"Subnets": [{"SubnetId": "subnet-b"}, {"SubnetId": "subnet-a"}]}

    def describe_vpc_block_public_access_options(self):
        self.bpa_reads += 1
        if "bpa" in self.raise_on_read:
            raise self.raise_on_read["bpa"]
        if self.bpa_error:
            raise ClientError(
                {"Error": {"Code": self.bpa_error, "Message": "x"}},
                "DescribeVpcBlockPublicAccessOptions",
            )
        return {
            "VpcBlockPublicAccessOptions": {
                "InternetGatewayBlockMode": self.bpa_mode,
                "ExclusionsAllowed": self.exclusions_allowed,
            }
        }

    def describe_vpc_block_public_access_exclusions(self, MaxResults, NextToken=None):
        start = int(NextToken or 0)
        page = self.exclusions[start : start + self.page_size]
        more = start + self.page_size < len(self.exclusions)
        return {
            "VpcBlockPublicAccessExclusions": page,
            **({"NextToken": str(start + self.page_size)} if more else {}),
        }


def _exclusion(resource, mode="allow-egress", state="create-complete"):
    kind = "vpc" if resource.startswith("vpc-") else "subnet"
    return {
        "ResourceArn": f"arn:aws:ec2:{REGION}:123456789012:{kind}/{resource}",
        "InternetGatewayExclusionMode": mode,
        "State": state,
    }


def _zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("idp-terraform.json", json.dumps(MANIFEST))
    return buf.getvalue()


def _strict_dynamodb(monkeypatch):
    """Refuse an expression attribute value or name no expression uses, as
    DynamoDB does (ValidationException) and moto does not."""
    import botocore.client

    real = botocore.client.BaseClient._make_api_call

    def call(self, operation, params):
        if self.meta.service_model.service_name == "dynamodb":
            text = " ".join(
                str(params.get(k, ""))
                for k in (
                    "ConditionExpression",
                    "UpdateExpression",
                    "KeyConditionExpression",
                    "FilterExpression",
                    "ProjectionExpression",
                )
            )
            for key in params.get("ExpressionAttributeValues") or {}:
                assert key in text, f"{operation}: {key} is unused"
            for key in params.get("ExpressionAttributeNames") or {}:
                assert key in text, f"{operation}: {key} is unused"
        return real(self, operation, params)

    monkeypatch.setattr(botocore.client.BaseClient, "_make_api_call", call)


@pytest.fixture
def env(mock_stack, monkeypatch, load_lambda):
    _strict_dynamodb(monkeypatch)
    bucket = mock_stack["bucket"]
    s3 = boto3.client("s3", region_name=REGION)
    ddb = boto3.resource("dynamodb", region_name=REGION)
    ddb.create_table(
        TableName="Runs",
        KeySchema=[
            {"AttributeName": "featureId", "KeyType": "HASH"},
            {"AttributeName": "runId", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "featureId", "AttributeType": "S"},
            {"AttributeName": "runId", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    ).wait_until_exists()
    s3.create_bucket(Bucket="state")
    data = _zip()
    sha = hashlib.sha256(data).hexdigest()
    key = f"{BASE}/1.0.0/terraform/sample-feature-terraform-1.0.0.zip"
    url = f"https://s3.{REGION}.amazonaws.com/{bucket}/{key}"
    for k, body in {
        CATALOG_KEY: json.dumps(
            {
                "features": [
                    {
                        "featureId": "sample-feature",
                        "source": "oss",
                        "artifactBucket": bucket,
                        "artifactPrefix": BASE,
                        "hostValueSources": ["exports", "ssm"],
                    }
                ]
            }
        ),
        f"{BASE}/latest.json": json.dumps({"version": "1.0.0"}),
        f"{BASE}/terraform/latest.json": json.dumps(
            {"version": "1.0.0", "moduleUrl": url, "sha256": sha}
        ),
        key: data,
        f"{key}.sha256": f"{sha}  x.zip\n",
    }.items():
        s3.put_object(Bucket=bucket, Key=k, Body=body)
    for name, value in {
        "MAIN_STACK_NAME": HOST,
        "ADMIN_GROUP": "Admin",
        "HOST_DEPLOYMENT_TOOL": "terraform",
        "CONFIGURATION_BUCKET": bucket,
        "CATALOG_KEY": CATALOG_KEY,
        "INSTALLED_FEATURES_TABLE": mock_stack["table_name"],
        "ARTIFACT_BUCKET": bucket,
        "ARTIFACT_PREFIX": PREFIX,
        "RUNNER_ENABLED": "true",
        "RUNS_TABLE": "Runs",
        "STATE_BUCKET": "state",
        "RUNNER_CLUSTER": "arn:aws:ecs:us-east-1:123456789012:cluster/c",
        "RUNNER_TASK_DEFINITION": "arn:aws:ecs:us-east-1:123456789012:task-definition/f:1",
        "RUNNER_LOG_GROUP": "/x/ecs/ExtensionTerraformRunner",
        "RUNNER_SUBNETS": "",
        "RUNNER_SECURITY_GROUP": "",
        "AWS_REGION": REGION,
    }.items():
        monkeypatch.setenv(name, value)
    mod = load_lambda("extension_terraform")
    mod._ecs, mod._logs, mod._ec2 = _Ecs(), _Logs(), _Ec2()
    return {
        "mod": mod,
        "bucket": bucket,
        "s3": s3,
        "ddb": ddb,
        "table": mock_stack["table_name"],
    }


def _call(mod, field, groups=("Admin",), **args):
    return mod.handler(make_appsync_event(field, args, groups=list(groups)), None)


@pytest.mark.parametrize(
    "field",
    [
        "getExtensionTerraformConfiguration",
        "startExtensionTerraformRun",
        "getExtensionTerraformRun",
    ],
)
@pytest.mark.parametrize("groups", [(), ("Author",), ("Viewer",), ("Reviewer",)])
def test_only_admins(env, field, groups):
    with pytest.raises(env["mod"].AuthorizationError):
        _call(
            env["mod"],
            field,
            groups=groups,
            featureId="sample-feature",
            action="install",
        )


def test_the_configuration_is_generated_from_the_catalog_module(env):
    out = _call(
        env["mod"],
        "getExtensionTerraformConfiguration",
        featureId="sample-feature",
        action="install",
    )
    assert out["deploymentTool"] == "terraform" and out["runnerEnabled"] is True
    assert out["version"] == "1.0.0"
    assert out["stackName"] == f"{HOST}-feature-sample-feature"
    names = [f["name"] for f in out["files"]]
    assert names == ["main.tf", "terraform.tfvars", "backend.tf"]
    assert f"?checksum=sha256:{out['moduleSha256']}" in out["files"][0]["content"]
    assert out["activeRun"] is None


@pytest.mark.parametrize(
    "args, error",
    [
        ({"featureId": "nope", "action": "install"}, "ResourceNotFound"),
        ({"featureId": "../x", "action": "install"}, "ValueError"),
        ({"featureId": "sample-feature", "action": "apply"}, "ValueError"),
    ],
)
def test_bad_arguments_are_refused(env, args, error):
    with pytest.raises(Exception) as caught:
        _call(env["mod"], "getExtensionTerraformConfiguration", **args)
    assert type(caught.value).__name__ == error


def test_a_tampered_module_is_a_client_error_before_anything_runs(env):
    key = f"{BASE}/1.0.0/terraform/sample-feature-terraform-1.0.0.zip"
    env["s3"].put_object(Bucket=env["bucket"], Key=key, Body=b"not the module")
    with pytest.raises(ValueError, match="sha256"):
        _call(
            env["mod"],
            "startExtensionTerraformRun",
            featureId="sample-feature",
            action="install",
        )
    assert env["mod"]._ecs.started == []


def test_a_cloudformation_host_serves_nothing(env, monkeypatch):
    monkeypatch.setattr(env["mod"], "_HOST_DEPLOYMENT_TOOL", "cloudformation")
    with pytest.raises(ValueError, match="CloudFormation"):
        _call(
            env["mod"],
            "getExtensionTerraformConfiguration",
            featureId="sample-feature",
            action="install",
        )


def test_a_run_starts_the_task_with_only_the_id_and_the_action(env):
    run = _call(
        env["mod"],
        "startExtensionTerraformRun",
        featureId="sample-feature",
        action="install",
    )
    assert run["status"] == "PENDING" and run["version"] == "1.0.0"
    assert run["startedBy"] == "alice@example.com"
    (request,) = env["mod"]._ecs.started
    overrides = request["overrides"]["containerOverrides"][0]
    assert overrides["name"] == "runner"
    assert {e["name"]: e["value"] for e in overrides["environment"]} == {
        "RUN_ID": run["runId"],
        "FEATURE_ID": "sample-feature",
        "ACTION": "install",
    }
    # No VPC on the host: the default VPC's subnets with a public IP.
    assert request["networkConfiguration"]["awsvpcConfiguration"] == {
        "subnets": ["subnet-a", "subnet-b"],
        "assignPublicIp": "ENABLED",
    }


def test_a_vpc_host_runs_in_its_subnets(env, monkeypatch):
    monkeypatch.setattr(env["mod"], "_RUNNER_SUBNETS", "subnet-1,subnet-2")
    monkeypatch.setattr(env["mod"], "_RUNNER_SECURITY_GROUP", "sg-1")
    _call(
        env["mod"],
        "startExtensionTerraformRun",
        featureId="sample-feature",
        action="install",
    )
    assert env["mod"]._ecs.started[0]["networkConfiguration"][
        "awsvpcConfiguration"
    ] == {
        "subnets": ["subnet-1", "subnet-2"],
        "assignPublicIp": "DISABLED",
        "securityGroups": ["sg-1"],
    }
    # A task without a public IP leaves through the host's own network, which
    # Block Public Access does not decide here, so it is not read.
    assert env["mod"]._ec2.bpa_reads == 0


def _start(env):
    return _call(
        env["mod"],
        "startExtensionTerraformRun",
        featureId="sample-feature",
        action="install",
    )


def _started_subnets(env):
    (request,) = env["mod"]._ecs.started
    return request["networkConfiguration"]["awsvpcConfiguration"]["subnets"]


@pytest.mark.parametrize("mode", ["block-ingress", "block-bidirectional"])
def test_block_public_access_refuses_the_run_before_anything_starts(env, mode):
    """In either blocking mode a public-IP task in the default VPC cannot reach
    ECR, so the run is refused with the cause and the remedies, and neither a
    lock, a run record nor a task is left behind."""
    env["mod"]._ec2.bpa_mode = mode
    # Exclusions that are not active, or are on another VPC.
    env["mod"]._ec2.exclusions = [
        _exclusion("vpc-default", state="disable-complete"),
        _exclusion("subnet-a", state="delete-complete"),
        _exclusion("vpc-other"),
    ]
    with pytest.raises(
        ValueError, match=f"Block Public Access in {REGION} is {mode}"
    ) as exc:
        _start(env)
    text = str(exc.value)
    assert "DeployInVPC=true" in text and "your own pipeline" in text
    # The exclusion it names is one that would work under this mode.
    assert "exclusion with allow-" in text
    if mode == "block-ingress":
        assert "allow-egress" not in text
    assert env["mod"]._ecs.started == []
    assert env["ddb"].Table("Runs").scan()["Items"] == []


def test_an_allow_egress_exclusion_does_not_pass_under_block_ingress(env):
    """allow-egress applies only when the account mode is block-bidirectional,
    so under block-ingress it leaves the task stranded and the run is refused,
    naming allow-bidirectional as the exclusion to add."""
    env["mod"]._ec2.bpa_mode = "block-ingress"
    env["mod"]._ec2.exclusions = [_exclusion("vpc-default", mode="allow-egress")]
    with pytest.raises(ValueError, match="exclusion with allow-bidirectional for"):
        _start(env)
    assert env["mod"]._ecs.started == []


def test_with_exclusions_forbidden_the_refusal_does_not_offer_one(env):
    env["mod"]._ec2.bpa_mode = "block-bidirectional"
    env["mod"]._ec2.exclusions_allowed = "not-allowed"
    with pytest.raises(ValueError) as exc:
        _start(env)
    assert "exclusion" not in str(exc.value)
    assert "DeployInVPC=true" in str(exc.value)


@pytest.mark.parametrize(
    ("mode", "exclusion_mode"),
    [
        ("block-ingress", "allow-bidirectional"),
        ("block-bidirectional", "allow-bidirectional"),
        ("block-bidirectional", "allow-egress"),
    ],
)
def test_an_exclusion_on_the_default_vpc_lets_the_run_use_every_subnet(
    env, mode, exclusion_mode
):
    env["mod"]._ec2.bpa_mode = mode
    env["mod"]._ec2.exclusions = [_exclusion("vpc-default", mode=exclusion_mode)]
    _start(env)
    assert _started_subnets(env) == ["subnet-a", "subnet-b"]


@pytest.mark.parametrize(
    ("mode", "exclusion_mode"),
    [("block-ingress", "allow-bidirectional"), ("block-bidirectional", "allow-egress")],
)
def test_with_only_some_subnets_excluded_the_task_runs_in_those(
    env, mode, exclusion_mode
):
    env["mod"]._ec2.bpa_mode = mode
    # On the second page, so the exclusions are read past the first.
    env["mod"]._ec2.page_size = 1
    env["mod"]._ec2.exclusions = [
        _exclusion("subnet-x", mode=exclusion_mode),
        _exclusion("subnet-b", mode=exclusion_mode),
    ]
    _start(env)
    assert _started_subnets(env) == ["subnet-b"]


def test_a_failed_subnet_lookup_is_reported_with_its_cause(env):
    """A throttled DescribeSubnets reaches the caller as a described fault, and,
    the network being chosen first, leaves no run record or lock behind."""
    env["mod"]._ec2.subnets_error = "RequestLimitExceeded"
    with pytest.raises(env["mod"].ReportedServerError, match="RequestLimitExceeded"):
        _start(env)
    assert env["ddb"].Table("Runs").scan()["Items"] == []


def test_an_unreachable_ec2_endpoint_is_reported_with_its_cause(env):
    """A connection fault is not a ClientError, and is reported the same way."""
    env["mod"]._ec2.raise_on_read["subnets"] = EndpointConnectionError(
        endpoint_url="https://ec2.us-east-1.amazonaws.com"
    )
    with pytest.raises(env["mod"].ReportedServerError, match="Could not connect"):
        _start(env)
    assert env["ddb"].Table("Runs").scan()["Items"] == []


def test_an_unreachable_block_public_access_read_starts_the_run_unchecked(env):
    env["mod"]._ec2.bpa_mode = "block-ingress"
    env["mod"]._ec2.raise_on_read["bpa"] = EndpointConnectionError(
        endpoint_url="https://ec2.us-east-1.amazonaws.com"
    )
    _start(env)
    assert _started_subnets(env) == ["subnet-a", "subnet-b"]


def test_block_public_access_off_changes_nothing(env):
    env["mod"]._ec2.bpa_mode = "off"
    _start(env)
    assert _started_subnets(env) == ["subnet-a", "subnet-b"]


def test_an_unreadable_setting_starts_the_run_unchecked(env):
    """A read the role is denied, or a partition without the API: the task
    starts in the default subnets rather than refusing a network that may be fine."""
    env["mod"]._ec2.bpa_error = "UnauthorizedOperation"
    _start(env)
    assert _started_subnets(env) == ["subnet-a", "subnet-b"]


def test_the_runner_function_may_read_block_public_access():
    text = (Path(__file__).resolve().parents[1] / "template.yaml").read_text()
    statement = text.split("- ec2:DescribeVpcs\n", 1)[1].split("Resource:", 1)[0]
    assert "ec2:DescribeVpcBlockPublicAccessOptions" in statement
    assert "ec2:DescribeVpcBlockPublicAccessExclusions" in statement


def test_a_second_run_is_refused_while_the_first_is_running(env):
    first = _call(
        env["mod"],
        "startExtensionTerraformRun",
        featureId="sample-feature",
        action="install",
    )
    with pytest.raises(env["mod"].Conflict, match=first["runId"]):
        _call(
            env["mod"],
            "startExtensionTerraformRun",
            featureId="sample-feature",
            action="install",
        )
    assert len(env["mod"]._ecs.started) == 1
    config = _call(
        env["mod"],
        "getExtensionTerraformConfiguration",
        featureId="sample-feature",
        action="install",
    )
    assert config["activeRun"]["runId"] == first["runId"]


def test_a_run_whose_task_died_releases_the_lock(env):
    first = _call(
        env["mod"],
        "startExtensionTerraformRun",
        featureId="sample-feature",
        action="install",
    )
    env["mod"]._ecs.status = "STOPPED"
    run = _call(env["mod"], "getExtensionTerraformRun", featureId="sample-feature")
    assert run["runId"] == first["runId"] and run["status"] == "FAILED"
    assert "exit code 137" in run["message"]
    second = _call(
        env["mod"],
        "startExtensionTerraformRun",
        featureId="sample-feature",
        action="install",
    )
    assert second["runId"] != first["runId"]


def test_a_task_that_ecs_will_not_start_fails_the_run_and_frees_the_lock(env):
    env["mod"]._ecs.fail = True
    with pytest.raises(env["mod"].ReportedServerError, match="RESOURCE:ENI"):
        _call(
            env["mod"],
            "startExtensionTerraformRun",
            featureId="sample-feature",
            action="install",
        )
    env["mod"]._ecs.fail = False
    assert _call(
        env["mod"],
        "startExtensionTerraformRun",
        featureId="sample-feature",
        action="install",
    )


def test_the_run_returns_its_log_page_by_page(env):
    run = _call(
        env["mod"],
        "startExtensionTerraformRun",
        featureId="sample-feature",
        action="install",
    )
    page = _call(
        env["mod"],
        "getExtensionTerraformRun",
        featureId="sample-feature",
        runId=run["runId"],
    )
    assert page["logLines"] == ["terraform init", "Apply complete!"]
    nxt = _call(
        env["mod"],
        "getExtensionTerraformRun",
        featureId="sample-feature",
        runId=run["runId"],
        logToken=page["nextLogToken"],
    )
    assert nxt["logLines"] == []


@pytest.mark.parametrize(
    "args",
    [
        {"runId": "r1"},
        {"runId": "r" + "1" * 13 + "-zzzzzzzz"},
        {"runId": "LOCK"},
        {"logToken": "f/" + "1" * 2000},
        {"logToken": 7},
    ],
)
def test_a_run_id_or_log_token_not_of_this_api_is_a_client_error(env, args):
    with pytest.raises(ValueError):
        _call(
            env["mod"], "getExtensionTerraformRun", featureId="sample-feature", **args
        )


def test_a_log_token_cloudwatch_rejects_is_a_client_error(env, monkeypatch):
    from botocore.exceptions import ClientError

    run = _call(
        env["mod"],
        "startExtensionTerraformRun",
        featureId="sample-feature",
        action="install",
    )

    def rejects(**kwargs):
        raise ClientError(
            {"Error": {"Code": "InvalidParameterException", "Message": "bad token"}},
            "GetLogEvents",
        )

    monkeypatch.setattr(env["mod"]._logs, "get_log_events", rejects)
    with pytest.raises(ValueError, match="logToken"):
        _call(
            env["mod"],
            "getExtensionTerraformRun",
            featureId="sample-feature",
            runId=run["runId"],
            logToken="f/not-a-token",
        )


@pytest.mark.parametrize("feature_id", ["decision-model-decider", "idp-data-generator"])
@pytest.mark.parametrize("action", ["install", "update"])
def test_an_extension_the_runner_cannot_create_is_refused_before_it_starts(
    env, feature_id, action
):
    with pytest.raises(ValueError, match="cannot install"):
        _call(
            env["mod"],
            "startExtensionTerraformRun",
            featureId=feature_id,
            action=action,
        )


def test_an_update_of_an_extension_the_runner_did_not_install_is_refused(env):
    boto3.resource("dynamodb", region_name=REGION).Table(env["table"]).put_item(
        Item={
            "featureId": "sample-feature",
            "installedVersion": "0.9.0",
            "artifact": {"deployer": "cloudformation"},
        }
    )
    with pytest.raises(ValueError, match="installed with CloudFormation"):
        _call(
            env["mod"],
            "startExtensionTerraformRun",
            featureId="sample-feature",
            action="update",
        )
    with pytest.raises(ValueError, match="already installed"):
        _call(
            env["mod"],
            "startExtensionTerraformRun",
            featureId="sample-feature",
            action="install",
        )
    assert env["mod"]._ecs.started == []


def test_an_update_of_a_runner_install_starts(env):
    boto3.resource("dynamodb", region_name=REGION).Table(env["table"]).put_item(
        Item={
            "featureId": "sample-feature",
            "installedVersion": "0.9.0",
            "artifact": {"deployer": "terraform"},
        }
    )
    env["s3"].put_object(
        Bucket="state",
        Key=f"extensions/{HOST}-feature-sample-feature/terraform.tfstate",
        Body=HELD_STATE,
    )
    run = _call(
        env["mod"],
        "startExtensionTerraformRun",
        featureId="sample-feature",
        action="update",
    )
    assert run["action"] == "update"
    run = _call(env["mod"], "getExtensionTerraformRun", featureId="sample-feature")
    assert run["action"] == "update"


def test_the_runner_off_refuses_a_run(env, monkeypatch):
    monkeypatch.setattr(env["mod"], "_RUNNER_ENABLED", False)
    with pytest.raises(ValueError, match="runner is off"):
        _call(
            env["mod"],
            "startExtensionTerraformRun",
            featureId="sample-feature",
            action="install",
        )
    assert (
        _call(env["mod"], "getExtensionTerraformRun", featureId="sample-feature")
        is None
    )


def test_an_install_resumes_from_the_runners_own_state(env):
    """A failed install leaves state (and maybe a registration); installing again
    applies the module again rather than being refused."""
    boto3.resource("dynamodb", region_name=REGION).Table(env["table"]).put_item(
        Item={"featureId": "sample-feature", "installedVersion": "1.0.0"}
    )
    env["s3"].put_object(
        Bucket="state",
        Key=f"extensions/{HOST}-feature-sample-feature/terraform.tfstate",
        Body=HELD_STATE,
    )
    run = _call(
        env["mod"],
        "startExtensionTerraformRun",
        featureId="sample-feature",
        action="install",
    )
    assert run["action"] == "install" and len(env["mod"]._ecs.started) == 1


def test_a_read_while_the_task_is_being_started_does_not_fail_the_run(env):
    """A start writes its run row, then calls RunTask, then records the task. A
    read in between must see a start in progress, not a dead run."""
    mod = env["mod"]
    reads = []

    def run_task(**kwargs):
        reads.append(
            _call(mod, "getExtensionTerraformRun", featureId="sample-feature")["status"]
        )
        with pytest.raises(mod.Conflict):
            _call(
                mod,
                "startExtensionTerraformRun",
                featureId="sample-feature",
                action="install",
            )
        return {"tasks": [{"taskArn": "arn:aws:ecs:us-east-1:123456789012:task/c/t1"}]}

    mod._ecs.run_task = run_task
    run = _call(
        mod, "startExtensionTerraformRun", featureId="sample-feature", action="install"
    )
    assert reads == ["PENDING"]
    assert (
        _call(mod, "getExtensionTerraformRun", featureId="sample-feature")["runId"]
        == run["runId"]
    )


def test_a_lock_whose_run_row_is_not_written_yet_is_a_start_in_progress(env):
    boto3.resource("dynamodb", region_name=REGION).Table("Runs").put_item(
        Item={
            "featureId": "sample-feature",
            "runId": "LOCK",
            "holder": "r9999999999999-feedface",
            "lockedAt": int(time.time()),
        }
    )
    with pytest.raises(env["mod"].Conflict, match="is starting"):
        _call(
            env["mod"],
            "startExtensionTerraformRun",
            featureId="sample-feature",
            action="install",
        )
    assert env["mod"]._ecs.started == []


def test_a_task_ecs_does_not_list_yet_is_not_a_dead_run(env):
    """DescribeTasks lags RunTask; a just-started run whose task is not listed
    yet stays active instead of being failed and unlocked."""
    run = _call(
        env["mod"],
        "startExtensionTerraformRun",
        featureId="sample-feature",
        action="install",
    )
    env["mod"]._ecs.describe_tasks = lambda cluster, tasks: {"tasks": []}
    read = _call(env["mod"], "getExtensionTerraformRun", featureId="sample-feature")
    assert (read["runId"], read["status"]) == (run["runId"], "PENDING")
    with pytest.raises(env["mod"].Conflict):
        _call(
            env["mod"],
            "startExtensionTerraformRun",
            featureId="sample-feature",
            action="install",
        )


# ------------------------------- one state per extension, no-module releases
def _catalog(env, **entry):
    env["s3"].put_object(
        Bucket=env["bucket"],
        Key=CATALOG_KEY,
        Body=json.dumps(
            {
                "features": [
                    {
                        "featureId": "sample-feature",
                        "source": "oss",
                        "artifactBucket": env["bucket"],
                        "artifactPrefix": BASE,
                        **entry,
                    }
                ]
            }
        ),
    )


def test_the_configuration_uses_the_runners_state_location(env):
    """#2888: the generated backend, tag and CLI command share the runner's
    state, so each can manage what the others installed."""
    out = _call(
        env["mod"],
        "getExtensionTerraformConfiguration",
        featureId="sample-feature",
        action="uninstall",
    )
    files = {f["name"]: f["content"] for f in out["files"]}
    key = f"extensions/{HOST}-feature-sample-feature/terraform.tfstate"
    assert f'bucket  = "{env["mod"]._STATE_BUCKET}"' in files["backend.tf"]
    assert f'key     = "{key}"' in files["backend.tf"]
    assert "--terraform-state runner" in out["cliCommand"]
    assert "--destroy" in out["cliCommand"]
    assert "<" not in out["cliCommand"]


def test_the_configuration_and_its_command_carry_the_runners_boundary(env, monkeypatch):
    """The runner puts its boundary on every role; the configuration and its
    command must apply the same one, or a plan from either strips it."""
    boundary = "arn:aws:iam::123456789012:policy/h-extension-role-boundary"
    monkeypatch.setattr(env["mod"], "_PERMISSIONS_BOUNDARY_ARN", boundary)
    out = _call(
        env["mod"],
        "getExtensionTerraformConfiguration",
        featureId="sample-feature",
        action="update",
    )
    files = {f["name"]: f["content"] for f in out["files"]}
    assert boundary in files["terraform.tfvars"]
    assert f"--permissions-boundary-arn {boundary}" in out["cliCommand"]


def test_with_the_runner_off_the_configuration_names_no_state_bucket(env, monkeypatch):
    monkeypatch.setattr(env["mod"], "_RUNNER_ENABLED", False)
    out = _call(
        env["mod"],
        "getExtensionTerraformConfiguration",
        featureId="sample-feature",
        action="install",
    )
    assert "--terraform-state" not in out["cliCommand"]
    assert "<" not in out["cliCommand"]


@pytest.mark.parametrize("sources", [None, ["exports"]])
def test_a_release_with_no_terraform_module_is_refused_saying_so(env, sources):
    """#2886: before any S3 read, not as an AccessDenied."""
    extra = {} if sources is None else {"hostValueSources": sources}
    _catalog(env, **extra)
    for field in ("getExtensionTerraformConfiguration", "startExtensionTerraformRun"):
        with pytest.raises(ValueError, match="not yet available for Terraform"):
            _call(env["mod"], field, featureId="sample-feature", action="install")
    assert env["mod"]._ecs.started == []


def test_a_missing_module_pointer_says_the_release_publishes_none(env):
    _catalog(env, hostValueSources=["exports", "ssm"])
    env["s3"].delete_object(Bucket=env["bucket"], Key=f"{BASE}/terraform/latest.json")
    with pytest.raises(ValueError, match="publishes no Terraform module"):
        _call(
            env["mod"],
            "getExtensionTerraformConfiguration",
            featureId="sample-feature",
            action="install",
        )


@pytest.mark.parametrize("action", ["update", "uninstall"])
def test_an_emptied_runner_state_is_refused_as_installed_elsewhere(env, action):
    """An uninstall leaves the runner's state object with no resources. An
    extension installed again from the command line, with its own state, is not
    the runner's: the run is refused with the command, and nothing is started
    against the empty state (which would plan every resource a second time)."""
    boto3.resource("dynamodb", region_name=REGION).Table(env["table"]).put_item(
        Item={
            "featureId": "sample-feature",
            "installedVersion": "1.0.0",
            "artifact": {"deployer": "terraform"},
        }
    )
    env["s3"].put_object(
        Bucket="state",
        Key=f"extensions/{HOST}-feature-sample-feature/terraform.tfstate",
        Body=EMPTIED_STATE,
    )
    with pytest.raises(ValueError, match="no state where this host"):
        _call(
            env["mod"],
            "startExtensionTerraformRun",
            featureId="sample-feature",
            action=action,
        )
    assert env["mod"]._ecs.started == []


def test_an_unreadable_runner_state_refuses_the_run(env):
    boto3.resource("dynamodb", region_name=REGION).Table(env["table"]).put_item(
        Item={
            "featureId": "sample-feature",
            "installedVersion": "1.0.0",
            "artifact": {"deployer": "terraform"},
        }
    )
    env["s3"].put_object(
        Bucket="state",
        Key=f"extensions/{HOST}-feature-sample-feature/terraform.tfstate",
        Body=b"not json",
    )
    with pytest.raises(ValueError, match="not a Terraform state"):
        _call(
            env["mod"],
            "startExtensionTerraformRun",
            featureId="sample-feature",
            action="update",
        )
    assert env["mod"]._ecs.started == []


@pytest.mark.parametrize("action", ["update", "uninstall"])
def test_an_extension_installed_from_the_cli_names_the_command(env, action):
    """#2888: the refusal names the idp-feature-cli command, filled in, that does
    what was asked and moves the state to the runner's."""
    boto3.resource("dynamodb", region_name=REGION).Table(env["table"]).put_item(
        Item={
            "featureId": "sample-feature",
            "installedVersion": "1.0.0",
            "artifact": {"deployer": "terraform"},
        }
    )
    with pytest.raises(ValueError) as caught:
        _call(
            env["mod"],
            "startExtensionTerraformRun",
            featureId="sample-feature",
            action=action,
        )
    message = str(caught.value)
    assert "idp-feature-cli deploy --terraform --template-url https://" in message
    assert f"--host-stack-name {HOST}" in message
    assert "--terraform-state runner" in message
    assert ("--destroy" in message) == (action == "uninstall")
    # Nothing is left for the runner to manage after an uninstall.
    assert ("the runner can manage it too" in message) == (action != "uninstall")
    assert ("moves its state" in message) == (action != "uninstall")
    assert "<" not in message
    assert env["mod"]._ecs.started == []


@pytest.mark.parametrize("bucket, passed", [("host-logs", "host-logs"), ("", None)])
def test_the_configuration_is_given_the_hosts_logging_bucket(
    env, monkeypatch, bucket, passed
):
    """LOGGING_BUCKET_NAME (the host value LoggingBucketName) is the bucket the
    module's bridge bucket logs to in the configuration the web UI shows."""
    monkeypatch.setattr(env["mod"], "_LOGGING_BUCKET_NAME", bucket)
    seen = {}
    real = env["mod"]._terraform.host_extension_configuration

    def spy(module, **kwargs):
        seen.update(kwargs)
        return real(module, **kwargs)

    monkeypatch.setattr(env["mod"]._terraform, "host_extension_configuration", spy)
    _call(
        env["mod"],
        "getExtensionTerraformConfiguration",
        featureId="sample-feature",
        action="install",
    )
    assert seen["access_log_bucket"] == passed
