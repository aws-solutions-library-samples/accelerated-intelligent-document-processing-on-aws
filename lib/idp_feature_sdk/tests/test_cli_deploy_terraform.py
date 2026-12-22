"""``idp-feature-cli deploy --terraform`` and ``deploy-pack --terraform``.

The SDK's Terraform operations (``IDPClient.terraform.deploy_extension`` and
``destroy_extension``, tested in ``lib/idp_sdk/tests/unit/test_extension_terraform.py``)
are replaced by recorders; what is tested here is what the CLI hands them, what it
refuses, and that it creates no CloudFormation client on the way: the host is found
by its Parameter Store contract version alone.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import boto3
import pytest
from click.testing import CliRunner
from moto import mock_aws

from idp_feature_sdk import cli as cli_module
from idp_feature_sdk.cli import main

HOST = "xs-host"
BUCKET = "artifacts-us-east-1"
TEMPLATE_URL = f"https://{BUCKET}.s3.us-east-1.amazonaws.com/extensions/docs-by-status/template.yaml"


@pytest.fixture
def aws_env(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("AWS_PROFILE", raising=False)


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def deploy_extension(self, **kwargs: Any) -> dict:
        self.calls.append(("deploy", kwargs))
        return {
            "directory": kwargs["terraform_dir"],
            "moduleUrl": kwargs.get("module_url") or "pointer",
            "sha256": "0" * 64,
            "outputs": {"FeatureApiEndpoint": "fake-endpoint-value"},
        }

    def destroy_extension(self, **kwargs: Any) -> list:
        self.calls.append(("destroy", kwargs))
        return ["module.idp.aws_s3_bucket.kept"]


@pytest.fixture
def recorder(monkeypatch):
    rec = _Recorder()

    class _Client:
        def __init__(self, region=None, **_):
            self.region = region
            self.terraform = rec

    import idp_sdk

    monkeypatch.setattr(idp_sdk, "IDPClient", _Client)
    return rec


@pytest.fixture
def no_cloudformation(monkeypatch):
    """Fail the test on any CloudFormation client, through boto3 or a session."""
    real_client = boto3.client
    real_session_client = boto3.session.Session.client

    def refuse(name: str) -> None:
        if name in ("cloudformation", "cloudcontrol"):
            raise AssertionError(f"a {name} client was created")

    def client(name, *args, **kwargs):
        refuse(name)
        return real_client(name, *args, **kwargs)

    def session_client(self, name, *args, **kwargs):
        refuse(name)
        return real_session_client(self, name, *args, **kwargs)

    monkeypatch.setattr(boto3, "client", client)
    monkeypatch.setattr(boto3.session.Session, "client", session_client)


def _contract(version: str = "1") -> None:
    boto3.client("ssm", region_name="us-east-1").put_parameter(
        Name=f"/idp/{HOST}/ContractVersion", Value=version, Type="String"
    )


def _deploy(*extra: str):
    return CliRunner().invoke(
        main,
        [
            "deploy",
            "--terraform",
            "--host-stack-name",
            HOST,
            "--region",
            "us-east-1",
            *extra,
        ],
    )


@mock_aws
def test_a_terraform_install_reads_the_host_from_parameter_store_only(
    aws_env, recorder, no_cloudformation, tmp_path
):
    _contract()
    result = _deploy(
        "--template-url",
        TEMPLATE_URL,
        "--log-level",
        "DEBUG",
        "--terraform-dir",
        str(tmp_path / "d"),
    )
    assert result.exit_code == 0, result.output
    [(kind, call)] = recorder.calls
    assert kind == "deploy"
    assert call["stack_name"] == f"{HOST}-feature-docs-by-status"
    assert call["parameters"] == {"MainStackName": HOST, "FeatureBucket": BUCKET}
    # Overrides go through as optional: the SDK passes only those the module declares.
    assert call["optional_parameters"]["LogLevel"] == "DEBUG"
    assert call["template_url"] == TEMPLATE_URL and call["module_url"] is None
    assert call["terraform_dir"] == str(tmp_path / "d")
    assert "host-value contract v1" in result.output
    assert "FeatureApiEndpoint: fake-endpoint-value" in result.output


@mock_aws
def test_the_default_directory_is_per_extension(aws_env, recorder, no_cloudformation):
    _contract()
    with CliRunner().isolated_filesystem():
        result = _deploy("--template-url", TEMPLATE_URL)
    assert result.exit_code == 0, result.output
    assert recorder.calls[0][1]["terraform_dir"] == str(
        Path("idp-feature-terraform") / f"{HOST}-feature-docs-by-status"
    )


@mock_aws
def test_a_host_without_the_contract_is_refused_before_anything_runs(
    aws_env, recorder, no_cloudformation
):
    result = _deploy("--template-url", TEMPLATE_URL)
    assert result.exit_code == 1
    assert f"/idp/{HOST}/ContractVersion" in result.output
    assert recorder.calls == []


@mock_aws
def test_an_explicit_module_and_state_location_are_passed(
    aws_env, recorder, no_cloudformation
):
    _contract()
    result = _deploy(
        "--template-url",
        TEMPLATE_URL,
        "--module-url",
        "https://s3.us-east-1.amazonaws.com/b/m.zip",
        "--terraform-state",
        "s3://state-bucket/ext/docs.tfstate",
        "--terraform-lock-table",
        "locks",
        "--terraform-bin",
        "tofu",
        "--terraform-allow-replace-stateful",
    )
    assert result.exit_code == 0, result.output
    call = recorder.calls[0][1]
    assert call["module_url"] == "https://s3.us-east-1.amazonaws.com/b/m.zip"
    assert call["terraform_state"] == "s3://state-bucket/ext/docs.tfstate"
    assert call["terraform_lock_table"] == "locks"
    assert call["terraform_bin"] == "tofu"
    assert call["allow_replace_stateful"] is True


@mock_aws
def test_destroy_uninstalls_without_reading_the_host(
    aws_env, recorder, no_cloudformation, tmp_path
):
    """No contract parameter is published: an uninstall reads nothing from the host."""
    result = _deploy(
        "--template-url", TEMPLATE_URL, "--destroy", "--terraform-dir", str(tmp_path)
    )
    assert result.exit_code == 0, result.output
    [(kind, call)] = recorder.calls
    assert kind == "destroy"
    assert call["stack_name"] == f"{HOST}-feature-docs-by-status"
    assert "module.idp.aws_s3_bucket.kept" in result.output


@mock_aws
def test_destroy_needs_only_the_directory(
    aws_env, recorder, no_cloudformation, tmp_path
):
    result = _deploy("--destroy", "--terraform-dir", str(tmp_path))
    assert result.exit_code == 0, result.output
    assert recorder.calls[0][0] == "destroy"
    assert "None" not in result.output
    assert tmp_path.name in result.output


@pytest.mark.parametrize(
    "flags, fragment",
    [
        (["--role-arn", "arn:aws:iam::123456789012:role/r"], "service role"),
        (["--module-url", "https://x/m.zip"], "--module-url goes with --template-url"),
    ],
)
@mock_aws
def test_options_a_terraform_install_cannot_use_are_refused(
    aws_env, recorder, flags, fragment, tmp_path
):
    _contract()
    extra = [] if "--module-url" in flags else ["--template-url", TEMPLATE_URL]
    result = _deploy(*extra, *flags)
    assert result.exit_code == 1
    assert fragment in result.output
    assert recorder.calls == []


@pytest.mark.parametrize(
    "flag",
    [
        ["--destroy"],
        ["--terraform-dir", "d"],
        ["--terraform-state", "s3://b/k"],
        ["--module-url", "https://x/m.zip"],
    ],
)
def test_terraform_options_without_terraform_are_refused(aws_env, flag):
    result = CliRunner().invoke(
        main,
        ["deploy", "--host-stack-name", HOST, "--template-url", TEMPLATE_URL, *flag],
    )
    assert result.exit_code == 1
    assert "need --terraform" in result.output


# --------------------------------------------------------------- deploy-pack
class _Stack:
    def __init__(self, rec: _Recorder) -> None:
        self.rec = rec

    def deploy_terraform(self, **kwargs: Any) -> None:
        self.rec.calls.append(("host", kwargs))


@pytest.fixture
def pack_recorder(monkeypatch, recorder):
    class _Client:
        def __init__(self, region=None, **_):
            self.terraform = recorder
            self.stack = _Stack(recorder)
            recorder.terraform_pointer = None

    # The pointer helper is a staticmethod of the real operation.
    from idp_sdk.operations.terraform import TerraformOperation

    recorder.default_pointer_url = TerraformOperation.default_pointer_url
    import idp_sdk

    monkeypatch.setattr(idp_sdk, "IDPClient", _Client)
    return recorder


@mock_aws
def test_a_pack_deploys_the_host_module_then_its_extension(
    aws_env, pack_recorder, no_cloudformation, tmp_path
):
    host = cli_module._pack_host_name("claims")
    boto3.client("ssm", region_name="us-east-1").put_parameter(
        Name=f"/idp/{host}/ContractVersion", Value="1", Type="String"
    )
    wrapper = TEMPLATE_URL.replace("template.yaml", "deploy.yaml")
    result = CliRunner().invoke(
        main,
        [
            "deploy-pack",
            "--terraform",
            "--wrapper-url",
            wrapper,
            "--host-template-url",
            f"https://{BUCKET}.s3.us-east-1.amazonaws.com/host/idp-main.yaml",
            "--stack-name",
            "claims",
            "--admin-email",
            "admin@example.com",
            "--region",
            "us-east-1",
            "--parameters",
            "LogLevel=DEBUG",
            "--terraform-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 0, result.output
    (k1, host_call), (k2, ext_call) = pack_recorder.calls
    assert (k1, k2) == ("host", "deploy")
    assert host_call["stack_name"] == host
    assert host_call["cfn_stack_label"] is False
    assert host_call["parameters"] == {
        "EnableFeaturePlatform": "true",
        "LogLevel": "DEBUG",
    }
    assert host_call["pointer_url"].endswith(
        "/host/terraform/idp-terraform-latest.json"
    )
    assert host_call["terraform_dir"] == str(tmp_path / "host")
    assert ext_call["template_url"] == TEMPLATE_URL
    assert ext_call["parameters"]["MainStackName"] == host
    assert ext_call["terraform_dir"] == str(tmp_path / "extension")


def test_a_terraform_pack_needs_a_host_module(aws_env):
    result = CliRunner().invoke(
        main,
        [
            "deploy-pack",
            "--terraform",
            "--wrapper-url",
            TEMPLATE_URL.replace("template.yaml", "deploy.yaml"),
            "--stack-name",
            "claims",
            "--admin-email",
            "a@example.com",
        ],
    )
    assert result.exit_code == 1
    assert "--host-module-url or --host-template-url" in result.output


def test_an_extension_with_workflow_service_roles_gets_no_module(tmp_path):
    """Its registration would be refused by the host's ListStackResources check,
    so publish --terraform refuses before translating or building anything."""
    from types import SimpleNamespace

    from idp_feature_sdk.publisher import FeaturePublisher

    manifest = SimpleNamespace(
        workflowServiceRoles=["designer"],
        template=SimpleNamespace(path="template.yaml"),
    )
    with pytest.raises(RuntimeError, match="workflowServiceRoles"):
        FeaturePublisher(tmp_path)._precheck_terraform(manifest, None)
