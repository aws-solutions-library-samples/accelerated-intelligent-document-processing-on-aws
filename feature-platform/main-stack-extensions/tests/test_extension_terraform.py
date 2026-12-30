"""Unit tests for the extension_terraform Lambda (Terraform host only).

S3 is moto. The extension Terraform runner was removed in 0.7.1: the
configuration field remains, and the runner's two fields are refused.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

import boto3
import pytest
from _helpers import make_appsync_event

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


def _zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("idp-terraform.json", json.dumps(MANIFEST))
    return buf.getvalue()


@pytest.fixture
def env(mock_stack, monkeypatch, load_lambda):
    bucket = mock_stack["bucket"]
    s3 = boto3.client("s3", region_name=REGION)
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
        "ARTIFACT_BUCKET": bucket,
        "ARTIFACT_PREFIX": PREFIX,
        "STATE_BUCKET": "state",
        "AWS_REGION": REGION,
    }.items():
        monkeypatch.setenv(name, value)
    mod = load_lambda("extension_terraform")
    return {
        "mod": mod,
        "bucket": bucket,
        "s3": s3,
        "table": mock_stack["table_name"],
    }


def _call(mod, field, groups=("Admin",), **args):
    return mod.handler(make_appsync_event(field, args, groups=list(groups)), None)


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


RUNNER_FIELDS = ("startExtensionTerraformRun", "getExtensionTerraformRun")
ALL_FIELDS = ("getExtensionTerraformConfiguration", *RUNNER_FIELDS)


@pytest.mark.parametrize("field", ALL_FIELDS)
@pytest.mark.parametrize("groups", [(), ("Author",), ("Viewer",), ("Reviewer",)])
def test_only_admins(env, field, groups):
    """The runner's fields keep their authorization: a non-Admin is refused as
    before, not told the runner is gone."""
    with pytest.raises(env["mod"].AuthorizationError):
        _call(
            env["mod"],
            field,
            groups=groups,
            featureId="sample-feature",
            action="install",
        )


@pytest.mark.parametrize("field", RUNNER_FIELDS)
@pytest.mark.parametrize("host_tool", ["terraform", "cloudformation"])
def test_the_runner_fields_say_the_runner_was_removed(
    env, monkeypatch, field, host_tool
):
    monkeypatch.setattr(env["mod"], "_HOST_DEPLOYMENT_TOOL", host_tool)
    with pytest.raises(ValueError) as caught:
        _call(
            env["mod"],
            field,
            featureId="sample-feature",
            action="install",
            runId="r0000000000000-00000000",
        )
    assert str(caught.value) == (
        "The extension Terraform runner was removed in 0.7.1; run the commands "
        "shown on the extension's page."
    )


def test_the_function_holds_no_runner_client():
    """No code path can start or read a task: the module has no ECS, CloudWatch
    Logs or EC2 client, and no runs table."""
    source = (
        Path(__file__).resolve().parents[1] / "lambdas/extension_terraform/index.py"
    ).read_text()
    for name in ('"ecs"', '"logs"', '"ec2"', "RUNS_TABLE", "run_task", "RunTask"):
        assert name not in source, name


def test_the_configuration_is_generated_from_the_catalog_module(env):
    out = _call(
        env["mod"],
        "getExtensionTerraformConfiguration",
        featureId="sample-feature",
        action="install",
    )
    assert out["deploymentTool"] == "terraform" and out["runnerEnabled"] is False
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


def test_a_tampered_module_is_a_client_error(env):
    key = f"{BASE}/1.0.0/terraform/sample-feature-terraform-1.0.0.zip"
    env["s3"].put_object(Bucket=env["bucket"], Key=key, Body=b"not the module")
    with pytest.raises(ValueError, match="sha256"):
        _call(
            env["mod"],
            "getExtensionTerraformConfiguration",
            featureId="sample-feature",
            action="install",
        )


def test_a_cloudformation_host_serves_nothing(env, monkeypatch):
    monkeypatch.setattr(env["mod"], "_HOST_DEPLOYMENT_TOOL", "cloudformation")
    with pytest.raises(ValueError, match="CloudFormation"):
        _call(
            env["mod"],
            "getExtensionTerraformConfiguration",
            featureId="sample-feature",
            action="install",
        )


# ------------------------------- one state per extension, no-module releases
@pytest.mark.parametrize("action", ["install", "update", "uninstall"])
def test_a_host_that_had_the_runner_keeps_naming_its_state(env, action):
    """#2888, and the runner's retirement: on a host that kept the runner's state
    bucket the backend, the tag and the CLI command still use it, so a former
    runner user updates or uninstalls in the state the runner wrote rather than
    in a new local one beside resources that exist."""
    out = _call(
        env["mod"],
        "getExtensionTerraformConfiguration",
        featureId="sample-feature",
        action=action,
    )
    files = {f["name"]: f["content"] for f in out["files"]}
    key = f"extensions/{HOST}-feature-sample-feature/terraform.tfstate"
    assert f'bucket  = "{env["mod"]._STATE_BUCKET}"' in files["backend.tf"]
    assert f'key     = "{key}"' in files["backend.tf"]
    lines = [line.strip() for line in files["backend.tf"].splitlines()]
    assert any(line.startswith('backend "s3"') for line in lines)
    assert "idp:extension-runner" in files["main.tf"]
    assert f'"{HOST}"' in files["main.tf"]
    assert "terraform.tfstate in the directory" not in out["backendNote"]
    assert "--terraform-state runner" in out["cliCommand"]
    assert ("--destroy" in out["cliCommand"]) == (action == "uninstall")
    assert "<" not in out["cliCommand"]


def test_the_configuration_and_its_command_carry_the_runners_boundary(env, monkeypatch):
    """The runner put its boundary on every role; the configuration and its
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


def test_a_host_that_never_had_the_runner_names_no_state_bucket(env, monkeypatch):
    monkeypatch.setattr(env["mod"], "_STATE_BUCKET", "")
    out = _call(
        env["mod"],
        "getExtensionTerraformConfiguration",
        featureId="sample-feature",
        action="install",
    )
    files = {f["name"]: f["content"] for f in out["files"]}
    assert "--terraform-state" not in out["cliCommand"]
    assert "idp:extension-runner" not in files["main.tf"]
    assert "<" not in out["cliCommand"]


@pytest.mark.parametrize("sources", [None, ["exports"]])
def test_a_release_with_no_terraform_module_is_refused_saying_so(env, sources):
    """#2886: before any S3 read, not as an AccessDenied."""
    extra = {} if sources is None else {"hostValueSources": sources}
    _catalog(env, **extra)
    with pytest.raises(ValueError, match="not yet available for Terraform"):
        _call(
            env["mod"],
            "getExtensionTerraformConfiguration",
            featureId="sample-feature",
            action="install",
        )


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
