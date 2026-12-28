"""Unit tests for the extension Terraform runner task (terraform_runner/runner.py).

S3 and DynamoDB are moto. Terraform is not run: ``IDPClient.terraform``'s host
methods are replaced by a recorder, because the root configuration they write
is tested in lib/idp_sdk/tests/unit/test_extension_terraform_host.py.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

from idp_sdk.operations.terraform import TerraformOperation

RUNNER = Path(__file__).resolve().parents[1] / "terraform_runner" / "runner.py"
REGION = "us-east-1"
HOST = "xc-host"
STACK = f"{HOST}-feature-sample-feature"


def _load():
    spec = importlib.util.spec_from_file_location("extension_terraform_runner", RUNNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Terraform:
    check_host_extension_action = staticmethod(
        TerraformOperation.check_host_extension_action
    )
    host_extension_names = staticmethod(TerraformOperation.host_extension_names)

    def __init__(self, fail=None, failures=None):
        self.calls = []
        self.fail = fail
        # How many applies fail before one succeeds; None is every one.
        self.failures = failures

    def host_extension_module(self, entry, **kwargs):
        self.calls.append(("module", entry["featureId"], kwargs["artifact_bucket"]))
        data = b"module-zip-1.1.0"
        return SimpleNamespace(
            data=data,
            sha256=hashlib.sha256(data).hexdigest(),
            version="1.1.0",
            module_url="https://example/module.zip",
            location=SimpleNamespace(feature_bucket="artifacts"),
        )

    def host_extension_apply(self, module, **kwargs):
        self.apply_kwargs = kwargs
        self.calls.append(
            ("apply", module.version, kwargs["previous_module"], kwargs["state_bucket"])
        )
        applies = sum(1 for call in self.calls if call[0] == "apply")
        if self.fail and (self.failures is None or applies <= self.failures):
            raise RuntimeError(self.fail)
        return {"MainStackName": HOST, "FeatureBucket": "artifacts"}

    def host_extension_destroy(self, data, **kwargs):
        self.calls.append(("destroy", data, kwargs["feature_bucket"]))
        return []


@pytest.fixture
def aws(aws_credentials, monkeypatch):
    from test_extension_terraform import _strict_dynamodb

    _strict_dynamodb(monkeypatch)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        for bucket in ("test-state-bucket", "test-config-bucket"):
            s3.create_bucket(Bucket=bucket)
        s3.put_object(
            Bucket="test-config-bucket",
            Key="catalog.json",
            Body=json.dumps({"features": [{"featureId": "sample-feature"}]}),
        )
        table = boto3.resource("dynamodb", region_name=REGION).create_table(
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
        )
        yield SimpleNamespace(s3=s3, table=table)


def _env(action, run_id="r1"):
    return {
        "RUN_ID": run_id,
        "FEATURE_ID": "sample-feature",
        "ACTION": action,
        "MAIN_STACK_NAME": HOST,
        "AWS_REGION": REGION,
        "STATE_BUCKET": "test-state-bucket",
        "RUNS_TABLE": "Runs",
        "CONFIGURATION_BUCKET": "test-config-bucket",
        "CATALOG_KEY": "catalog.json",
        "ARTIFACT_BUCKET": "artifacts",
        "ARTIFACT_PREFIX": "idp",
    }


def _pending(aws, action="install", run_id="r1"):
    aws.table.put_item(
        Item={
            "featureId": "sample-feature",
            "runId": run_id,
            "status": "PENDING",
            "action": action,
        }
    )
    aws.table.put_item(
        Item={"featureId": "sample-feature", "runId": "LOCK", "holder": run_id}
    )


def _run(aws, run_id="r1"):
    return aws.table.get_item(Key={"featureId": "sample-feature", "runId": run_id})[
        "Item"
    ]


def test_an_install_applies_records_the_module_and_releases_the_lock(aws):
    _pending(aws)
    terraform = _Terraform()
    assert _load().main(_env("install"), SimpleNamespace(terraform=terraform)) == 0
    assert terraform.calls[0] == ("module", "sample-feature", "artifacts")
    assert terraform.calls[1] == ("apply", "1.1.0", None, "test-state-bucket")
    obj = aws.s3.get_object(
        Bucket="test-state-bucket", Key=f"extensions/{STACK}/installed-module.zip"
    )
    assert obj["Body"].read() == b"module-zip-1.1.0"
    assert obj["Metadata"]["featurebucket"] == "artifacts"
    run = _run(aws)
    assert (
        run["status"] == "SUCCEEDED"
        and run["message"] == "Installed sample-feature 1.1.0"
    )
    assert "Item" not in aws.table.get_item(
        Key={"featureId": "sample-feature", "runId": "LOCK"}
    )


def test_an_update_plans_against_the_installed_release(aws):
    previous = b"module-zip-1.0.0"
    aws.s3.put_object(
        Bucket="test-state-bucket",
        Key=f"extensions/{STACK}/installed-module.zip",
        Body=previous,
        Metadata={
            "sha256": hashlib.sha256(previous).hexdigest(),
            "featurebucket": "artifacts",
        },
    )
    _pending(aws, "update")
    terraform = _Terraform()
    assert _load().main(_env("update"), SimpleNamespace(terraform=terraform)) == 0
    assert terraform.calls[1] == ("apply", "1.1.0", previous, "test-state-bucket")


def test_an_uninstall_destroys_with_what_the_install_applied(aws):
    previous = b"module-zip-1.0.0"
    aws.s3.put_object(
        Bucket="test-state-bucket",
        Key=f"extensions/{STACK}/installed-module.zip",
        Body=previous,
        Metadata={
            "sha256": hashlib.sha256(previous).hexdigest(),
            "featurebucket": "artifacts",
        },
    )
    _pending(aws, "uninstall")
    terraform = _Terraform()
    assert _load().main(_env("uninstall"), SimpleNamespace(terraform=terraform)) == 0
    assert terraform.calls == [("destroy", previous, "artifacts")]
    assert _run(aws)["status"] == "SUCCEEDED"
    listed = aws.s3.list_objects_v2(Bucket="test-state-bucket").get("Contents", [])
    assert [o["Key"] for o in listed] == []


def test_an_installed_module_that_does_not_match_its_sha256_is_refused(aws):
    aws.s3.put_object(
        Bucket="test-state-bucket",
        Key=f"extensions/{STACK}/installed-module.zip",
        Body=b"swapped",
        Metadata={"sha256": "0" * 64},
    )
    _pending(aws, "uninstall")
    terraform = _Terraform()
    assert _load().main(_env("uninstall"), SimpleNamespace(terraform=terraform)) == 1
    assert terraform.calls == []
    assert "does not match" in _run(aws)["message"]


@pytest.fixture
def pauses(monkeypatch):
    import time

    slept = []
    monkeypatch.setattr(time, "sleep", slept.append)
    return slept


APPLY_FAILURE = (
    "`terraform apply -input=false extension.tfplan` failed with exit code 1"
)


def test_a_failed_apply_is_applied_again_then_recorded_and_frees_the_lock(aws, pauses):
    _pending(aws)
    terraform = _Terraform(fail=APPLY_FAILURE)
    assert _load().main(_env("install"), SimpleNamespace(terraform=terraform)) == 1
    applies = [call for call in terraform.calls if call[0] == "apply"]
    assert len(applies) == 2 and pauses == [30]
    run = _run(aws)
    assert run["status"] == "FAILED" and "terraform apply" in run["message"]
    assert "Item" not in aws.table.get_item(
        Key={"featureId": "sample-feature", "runId": "LOCK"}
    )


def test_a_refused_plan_is_recorded_at_once(aws, pauses):
    """The guard against deleting a resource that holds data is not retried."""
    _pending(aws)
    terraform = _Terraform(fail="plan deletes aws_dynamodb_table.jobs")
    assert _load().main(_env("install"), SimpleNamespace(terraform=terraform)) == 1
    applies = [call for call in terraform.calls if call[0] == "apply"]
    assert len(applies) == 1 and pauses == []
    run = _run(aws)
    assert run["status"] == "FAILED" and "aws_dynamodb_table.jobs" in run["message"]


def test_an_apply_refused_once_succeeds_on_the_second(aws, pauses):
    """A role the apply just created can be refused to iam:PassRole for a while."""
    _pending(aws)
    terraform = _Terraform(fail=APPLY_FAILURE, failures=1)
    assert _load().main(_env("install"), SimpleNamespace(terraform=terraform)) == 0
    applies = [call for call in terraform.calls if call[0] == "apply"]
    assert len(applies) == 2 and pauses == [30]
    assert _run(aws)["status"] == "SUCCEEDED"


def test_an_uninstall_is_destroyed_once(aws, pauses):
    _pending(aws, "uninstall")
    terraform = _Terraform()
    terraform.host_extension_destroy = lambda data, **kwargs: (_ for _ in ()).throw(
        RuntimeError("destroy failed")
    )
    assert _load().main(_env("uninstall"), SimpleNamespace(terraform=terraform)) == 1
    assert pauses == []


def test_a_task_that_does_not_hold_the_lock_does_nothing(aws):
    _pending(aws, run_id="r1")
    terraform = _Terraform()
    assert (
        _load().main(_env("install", run_id="r2"), SimpleNamespace(terraform=terraform))
        == 3
    )
    assert terraform.calls == []
    assert _run(aws)["status"] == "PENDING"


@pytest.mark.parametrize("env", [{"ACTION": "apply"}, {"FEATURE_ID": "../etc"}])
def test_a_malformed_start_is_refused(aws, env):
    terraform = _Terraform()
    assert (
        _load().main({**_env("install"), **env}, SimpleNamespace(terraform=terraform))
        == 2
    )
    assert terraform.calls == []


def test_an_uninstall_after_a_failed_install_destroys_with_the_published_module(aws):
    _pending(aws, "uninstall")
    terraform = _Terraform()
    assert _load().main(_env("uninstall"), SimpleNamespace(terraform=terraform)) == 0
    assert terraform.calls[0][0] == "module"
    assert terraform.calls[1] == ("destroy", b"module-zip-1.1.0", "artifacts")


@pytest.mark.parametrize("bucket", ["host-logs", None])
def test_an_install_passes_the_hosts_logging_bucket(aws, bucket):
    """The task's LOGGING_BUCKET_NAME (the host value LoggingBucketName) is the
    bucket the module's bridge bucket logs to; without it, none is passed."""
    _pending(aws)
    terraform = _Terraform()
    env = _env("install")
    if bucket:
        env["LOGGING_BUCKET_NAME"] = bucket
    assert _load().main(env, SimpleNamespace(terraform=terraform)) == 0
    assert terraform.apply_kwargs["access_log_bucket"] == bucket


def test_the_task_and_the_configuration_function_are_given_the_logging_bucket():
    """The runner task and the function that generates the configuration both
    read LOGGING_BUCKET_NAME, and the template gives both the host's bucket."""
    from pathlib import Path

    import yaml

    class _Loader(yaml.SafeLoader):
        pass

    def _tag(loader, suffix, node):
        if isinstance(node, yaml.ScalarNode):
            value = loader.construct_scalar(node)
        elif isinstance(node, yaml.SequenceNode):
            value = loader.construct_sequence(node, deep=True)
        else:
            value = loader.construct_mapping(node, deep=True)
        return {suffix: value}

    _Loader.add_multi_constructor("!", _tag)
    path = Path(__file__).resolve().parents[1] / "template.yaml"
    resources = yaml.load(path.read_text(), Loader=_Loader)["Resources"]
    container = resources["ExtensionTerraformRunnerTaskDefinition"]["Properties"][
        "ContainerDefinitions"
    ][0]
    env = {e["Name"]: e["Value"] for e in container["Environment"]}
    assert env["LOGGING_BUCKET_NAME"] == {"Ref": "LoggingBucketName"}
    variables = resources["ExtensionTerraformFunction"]["Properties"]["Environment"][
        "Variables"
    ]
    assert variables["LOGGING_BUCKET_NAME"] == {"Ref": "LoggingBucketName"}
