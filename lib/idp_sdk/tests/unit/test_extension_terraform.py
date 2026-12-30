# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""An extension's Terraform module: upload, root configuration, apply and destroy.

``idp_sdk/_core/extension_terraform.py``, reached through ``IDPClient.terraform``.
Terraform itself is replaced by a recorder (``_Runner``); the module zips are
real, built from a manifest the translator would write.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from idp_sdk import IDPClient
from idp_sdk._core import extension_terraform as ext
from idp_sdk._core import terraform_deploy as tf
from idp_sdk.exceptions import IDPConfigurationError, IDPStackError

pytestmark = pytest.mark.unit

MANIFEST = {
    "formatVersion": 3,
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
        "LogLevel": {
            "variable": "log_level",
            "type": "String",
            "required": False,
            "sensitive": False,
        },
    },
    "retainedAddresses": ["aws_s3_bucket.kept"],
    "statefulAddresses": ["aws_dynamodb_table.jobs"],
    "outputs": ["FeatureApiEndpoint"],
}


def _zip(manifest: dict) -> bytes:
    """A module zip whose bytes depend only on ``manifest``.

    Entries carry a fixed timestamp: ``writestr`` with a bare name stamps the
    current time, so two zips of one manifest built either side of a two-second
    boundary differed, and a test comparing the bytes the runner recorded with a
    fresh ``_zip`` failed now and then. The publisher's
    ``deterministic_module_zip`` uses the same fixed timestamp.
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, body in (
            ("idp-terraform.json", json.dumps(manifest)),
            ("main.tf", ""),
        ):
            zf.writestr(zipfile.ZipInfo(name, date_time=tf._ZIP_EPOCH), body)
    return buf.getvalue()


class _Runner:
    """Records Terraform invocations; ``plan`` is what ``show -json`` returns."""

    instances: list["_Runner"] = []
    planned: dict = {"resource_changes": []}
    state: list = []

    def __init__(self, binary: str, directory: Path):
        self.binary = binary
        self.directory = directory
        self.calls: list[tuple] = []
        _Runner.instances.append(self)

    def init(self, upgrade: bool = False):
        self.calls.append(("init", upgrade))

    def check_version(self):
        self.calls.append(("version",))

    def run(self, *args):
        self.calls.append(tuple(args))

    def plan(self, plan_file):
        self.calls.append(("plan",))

    def show_plan(self, plan_file):
        self.calls.append(("show",))
        return _Runner.planned

    def apply_plan(self, plan_file):
        self.calls.append(("apply",))

    def state_list(self):
        return list(_Runner.state)

    def state_rm(self, addresses):
        self.calls.append(("state rm", tuple(addresses)))

    def destroy(self):
        self.calls.append(("destroy",))

    def capture(self, *args):
        return json.dumps({"FeatureApiEndpoint": {"value": "https://api"}})


@pytest.fixture
def runner(monkeypatch):
    _Runner.instances = []
    _Runner.planned = {"resource_changes": []}
    _Runner.state = []
    monkeypatch.setattr(tf, "TerraformRunner", _Runner)
    return _Runner


# ------------------------------------------------------------------- layout
def test_the_module_sits_beside_the_template_under_its_version():
    assert ext.module_zip_key("p/extensions/x/", "x", "1.2.3") == (
        "p/extensions/x/1.2.3/terraform/x-terraform-1.2.3.zip"
    )
    assert ext.pointer_key("extensions/x") == "extensions/x/terraform/latest.json"
    assert (
        ext.pointer_url_for_template(
            "https://b.s3.us-east-1.amazonaws.com/extensions/x/template.yaml"
        )
        == "https://b.s3.us-east-1.amazonaws.com/extensions/x/terraform/latest.json"
    )


def test_a_url_that_is_not_a_published_template_is_refused():
    with pytest.raises(ext.ExtensionTerraformError, match="--module-url"):
        ext.pointer_url_for_template("https://b/extensions/x/deploy.yaml")


class _S3:
    def __init__(self):
        self.puts: list[dict] = []

    def put_object(self, **kwargs):
        self.puts.append(kwargs)


def test_upload_writes_the_zip_its_checksum_and_then_the_pointer(tmp_path):
    (tmp_path / "idp-terraform.json").write_text(json.dumps(MANIFEST))
    s3 = _S3()
    published = ext.upload_module(
        s3,
        module_dir=tmp_path,
        bucket="b",
        region="us-west-2",
        extension_base="extensions/x",
        feature_id="x",
        version="1.0.0",
    )
    keys = [p["Key"] for p in s3.puts]
    assert keys == [
        "extensions/x/1.0.0/terraform/x-terraform-1.0.0.zip",
        "extensions/x/1.0.0/terraform/x-terraform-1.0.0.zip.sha256",
        "extensions/x/terraform/latest.json",
    ]
    assert s3.puts[1]["Body"].decode() == f"{published.sha256}  x-terraform-1.0.0.zip\n"
    pointer = json.loads(s3.puts[2]["Body"])
    assert pointer == {
        "version": "1.0.0",
        "moduleUrl": published.module_url,
        "sha256": published.sha256,
    }
    assert "ACL" not in s3.puts[0]
    # Deterministic: the same tree is the same bytes.
    again = _S3()
    ext.upload_module(
        again,
        module_dir=tmp_path,
        bucket="b",
        region="us-west-2",
        extension_base="extensions/x",
        feature_id="x",
        version="1.0.0",
        make_public=True,
    )
    assert again.puts[0]["Body"] == s3.puts[0]["Body"]
    assert all(p["ACL"] == "public-read" for p in again.puts)


# -------------------------------------------------------------------- state
def test_state_is_local_unless_an_s3_location_is_given():
    assert ext.StateLocation.parse(None, "r").backend_tf() is None
    assert ext.StateLocation.parse("local", "r").backend_tf() is None
    s3 = ext.StateLocation.parse("s3://bkt/ext/x.tfstate", "us-west-2", "locks")
    text = s3.backend_tf()
    assert text is not None
    assert 'bucket  = "bkt"' in text and 'key     = "ext/x.tfstate"' in text
    assert 'region  = "us-west-2"' in text and 'dynamodb_table = "locks"' in text


@pytest.mark.parametrize(
    "value, lock, fragment",
    [
        ("gs://b/k", None, "must be 'local'"),
        ("s3://b", None, "names no object key"),
        ("s3://b/dir/", None, "names no object key"),
        (None, "locks", "needs an S3 state"),
    ],
)
def test_a_bad_state_location_is_refused(value, lock, fragment):
    with pytest.raises(ext.ExtensionTerraformError, match=fragment):
        ext.StateLocation.parse(value, "r", lock)


# ------------------------------------------------------------- root config
def test_main_tf_passes_only_the_variables_that_have_values():
    text = ext.render_main_tf(
        "us-west-2", MANIFEST, "u", "s", ["feature_bucket", "stack_name"]
    )
    assert (
        'variable "feature_bucket"' in text
        and "feature_bucket = var.feature_bucket" in text
    )
    # Declared with no value, it would reach the module as null, not as its default.
    assert "log_level" not in text
    assert 'module "idp" {' in text and 'source = "./.idp-module"' in text
    assert 'output "FeatureApiEndpoint"' in text
    assert 'region = "us-west-2"' in text


def test_main_tf_refuses_a_variable_the_module_lacks():
    with pytest.raises(ext.ExtensionTerraformError, match="no variable"):
        ext.render_main_tf("r", MANIFEST, "u", "s", ["nope"])


def _deployment(tmp_path: Path, **kw: Any) -> ext.ExtensionDeployment:
    return ext.ExtensionDeployment(
        directory=tmp_path / "d", region="us-west-2", stack_name="h-feature-x", **kw
    )


def test_write_installs_the_module_and_the_values(tmp_path):
    d = _deployment(tmp_path)
    d.write(_zip(MANIFEST), "u", {"MainStackName": "h", "FeatureBucket": "b"})
    assert (d.directory / ".idp-module" / "idp-terraform.json").is_file()
    tfvars = (d.directory / "terraform.tfvars").read_text()
    assert (
        'main_stack_name = "h"' in tfvars
        and 'stack_name      = "h-feature-x"' in tfvars
    )
    assert not (d.directory / "backend.tf").exists()
    assert d.module_sha256 and len(d.module_sha256) == 64


def test_write_refuses_the_main_module(tmp_path):
    with pytest.raises(ext.ExtensionTerraformError, match="not an extension module"):
        _deployment(tmp_path).write(
            _zip({**MANIFEST, "extension": False}), "u", {"MainStackName": "h"}
        )


def test_write_refuses_a_missing_required_value(tmp_path):
    with pytest.raises(ext.ExtensionTerraformError, match="FeatureBucket"):
        _deployment(tmp_path).write(_zip(MANIFEST), "u", {"MainStackName": "h"})


def test_a_directory_with_an_s3_state_is_not_switched_to_local(tmp_path):
    s3 = _deployment(tmp_path, state=ext.StateLocation.parse("s3://b/k", "r"))
    s3.write(_zip(MANIFEST), "u", {"MainStackName": "h", "FeatureBucket": "b"})
    assert (s3.directory / "backend.tf").is_file()
    with pytest.raises(ext.ExtensionTerraformError, match="keeps its state in S3"):
        _deployment(tmp_path).write(
            _zip(MANIFEST), "u", {"MainStackName": "h", "FeatureBucket": "b"}
        )


# -------------------------------------------------------------- apply/destroy
def test_apply_inits_plans_and_applies(tmp_path, runner):
    d = _deployment(tmp_path)
    manifest = d.write(
        _zip(MANIFEST), "u", {"MainStackName": "h", "FeatureBucket": "b"}
    )
    d.apply(manifest)
    assert [c[0] for c in runner.instances[0].calls] == [
        "init",
        "plan",
        "show",
        "apply",
    ]
    assert runner.instances[0].calls[0] == ("init", True)  # a new module: -upgrade


def test_apply_refuses_a_plan_that_replaces_a_resource_holding_data(tmp_path, runner):
    runner.planned = {
        "resource_changes": [
            {
                "address": "module.idp.aws_dynamodb_table.jobs",
                "change": {"actions": ["delete", "create"]},
            }
        ]
    }
    d = _deployment(tmp_path)
    manifest = d.write(
        _zip(MANIFEST), "u", {"MainStackName": "h", "FeatureBucket": "b"}
    )
    with pytest.raises(IDPStackError, match="aws_dynamodb_table.jobs"):
        d.apply(manifest)
    assert ("apply",) not in runner.instances[0].calls
    d.apply(manifest, allow_replace_stateful=True)
    assert ("apply",) in runner.instances[1].calls


def test_destroy_forgets_what_the_template_retains_first(tmp_path, runner, monkeypatch):
    monkeypatch.setattr(tf, "read_manifest_from_dir", lambda directory: MANIFEST)
    runner.state = ["module.idp.aws_s3_bucket.kept", "module.idp.aws_sqs_queue.q"]
    kept = _deployment(tmp_path).destroy()
    calls = runner.instances[0].calls
    assert calls == [
        ("init", False),
        ("state rm", ("module.idp.aws_s3_bucket.kept",)),
        ("destroy",),
    ]
    assert kept == ["module.idp.aws_s3_bucket.kept"]


def test_destroy_of_a_directory_without_a_module_is_refused(tmp_path, runner):
    with pytest.raises(ext.ExtensionTerraformError, match="holds no installed"):
        _deployment(tmp_path).destroy()


# ------------------------------------------------------------ IDPClient
def test_deploy_extension_drops_overrides_the_module_does_not_declare(
    tmp_path, runner, monkeypatch
):
    seen = {}
    monkeypatch.setattr(
        tf,
        "load_module_zip",
        lambda url, sha: seen.update(url=url, sha=sha) or _zip(MANIFEST),
    )
    out = IDPClient(region="us-west-2").terraform.deploy_extension(
        stack_name="h-feature-x",
        parameters={"MainStackName": "h", "FeatureBucket": "b"},
        optional_parameters={
            "LogLevel": "DEBUG",
            "PermissionsBoundaryArn": "x",
            "FeatureDisplayName": None,
        },
        terraform_dir=str(tmp_path / "d"),
        module_url="https://s3.us-west-2.amazonaws.com/b/m.zip",
        module_sha256="abc",
    )
    assert seen == {"url": "https://s3.us-west-2.amazonaws.com/b/m.zip", "sha": "abc"}
    tfvars = (tmp_path / "d" / "terraform.tfvars").read_text()
    assert 'log_level       = "DEBUG"' in tfvars
    assert "permissions_boundary" not in tfvars
    assert out["outputs"] == {"FeatureApiEndpoint": "https://api"}


@pytest.mark.parametrize("bucket", ["host-logs", None])
def test_deploy_extension_sets_the_bridge_access_log_bucket(
    tmp_path, runner, monkeypatch, bucket
):
    """The host's logging bucket goes to the variable the manifest names, so the
    module's bridge bucket logs there; None leaves the variable at its default."""
    manifest = {**MANIFEST, tf.BRIDGE_ACCESS_LOG_KEY: "cfn_bridge_access_log_bucket"}
    monkeypatch.setattr(tf, "load_module_zip", lambda url, sha: _zip(manifest))
    IDPClient(region="us-west-2").terraform.deploy_extension(
        stack_name="h-feature-x",
        parameters={"MainStackName": "h", "FeatureBucket": "b"},
        terraform_dir=str(tmp_path / "d"),
        module_url="https://s3.us-west-2.amazonaws.com/b/m.zip",
        module_sha256="abc",
        access_log_bucket=bucket,
    )
    tfvars = (tmp_path / "d" / "terraform.tfvars").read_text()
    main_tf = (tmp_path / "d" / "main.tf").read_text()
    if bucket:
        assert '"host-logs"' in tfvars
        assert 'variable "cfn_bridge_access_log_bucket"' in main_tf
    else:
        assert "cfn_bridge_access_log_bucket" not in tfvars + main_tf


def test_deploy_extension_needs_a_template_or_a_module(tmp_path):
    with pytest.raises(IDPConfigurationError):
        IDPClient(region="us-west-2").terraform.deploy_extension(
            stack_name="s", parameters={}, terraform_dir=str(tmp_path)
        )


# ------------------------------------------------------------- review fixes
def test_an_upgrade_guards_what_the_installed_release_protects(tmp_path, runner):
    """v2 drops the jobs table v1 had: the plan deleting it is refused although
    the new manifest no longer names it."""
    d = _deployment(tmp_path)
    values = {"MainStackName": "h", "FeatureBucket": "b"}
    d.apply(d.write(_zip(MANIFEST), "u", values))
    v2 = {**MANIFEST, "statefulAddresses": [], "retainedAddresses": []}
    runner.planned = {
        "resource_changes": [
            {
                "address": "module.idp.aws_dynamodb_table.jobs",
                "change": {"actions": ["delete"]},
            }
        ]
    }
    upgraded = _deployment(tmp_path)
    manifest = upgraded.write(_zip(v2), "u2", values)
    with pytest.raises(IDPStackError, match="aws_dynamodb_table.jobs"):
        upgraded.apply(manifest)
    assert ("apply",) not in runner.instances[-1].calls


def test_a_module_using_awscc_is_refused(tmp_path):
    with pytest.raises(ext.ExtensionTerraformError, match="awscc"):
        _deployment(tmp_path).write(
            _zip({**MANIFEST, "usesAwscc": True}),
            "u",
            {"MainStackName": "h", "FeatureBucket": "b"},
        )


def test_a_pointer_older_than_the_published_version_is_refused(monkeypatch):
    base = "https://b.s3.us-east-1.amazonaws.com/extensions/x"
    bodies = {
        f"{base}/latest.json": json.dumps({"version": "1.1.0"}).encode(),
        f"{base}/terraform/latest.json": json.dumps(
            {"version": "1.0.0", "moduleUrl": "m", "sha256": "s"}
        ).encode(),
    }
    monkeypatch.setattr(tf, "fetch_url", lambda url, s3_factory=None: bodies[url])
    with pytest.raises(ext.ExtensionTerraformError, match="without --terraform"):
        ext.check_pointer_is_current(
            f"{base}/template.yaml", f"{base}/terraform/latest.json"
        )
    bodies[f"{base}/latest.json"] = json.dumps({"version": "1.0.0"}).encode()
    ext.check_pointer_is_current(
        f"{base}/template.yaml", f"{base}/terraform/latest.json"
    )


def test_publish_extension_module_uploads_through_the_client(tmp_path):
    (tmp_path / "idp-terraform.json").write_text(json.dumps(MANIFEST))
    s3 = _S3()
    out = IDPClient(region="us-west-2").terraform.publish_extension_module(
        str(tmp_path),
        bucket="b",
        extension_base="extensions/x",
        feature_id="x",
        version="2.0.0",
        s3_client=s3,
    )
    assert out["zipKey"] == "extensions/x/2.0.0/terraform/x-terraform-2.0.0.zip"
    assert out["pointerUrl"].endswith("extensions/x/terraform/latest.json")
    assert len(out["sha256"]) == 64 and len(s3.puts) == 3


def test_deploy_extension_from_a_template_checks_and_follows_its_pointer(
    tmp_path, runner, monkeypatch
):
    base = "https://b.s3.us-west-2.amazonaws.com/extensions/x"
    pointer = {"version": "1.0.0", "moduleUrl": f"{base}/1.0.0/m.zip", "sha256": "s"}
    bodies = {
        f"{base}/latest.json": json.dumps({"version": "1.0.0"}).encode(),
        f"{base}/terraform/latest.json": json.dumps(pointer).encode(),
    }
    monkeypatch.setattr(tf, "fetch_url", lambda url, s3_factory=None: bodies[url])
    loaded = {}
    monkeypatch.setattr(
        tf,
        "load_module_zip",
        lambda url, sha: loaded.update(url=url, sha=sha) or _zip(MANIFEST),
    )
    out = IDPClient(region="us-west-2").terraform.deploy_extension(
        stack_name="h-feature-x",
        parameters={"MainStackName": "h", "FeatureBucket": "b"},
        terraform_dir=str(tmp_path / "d"),
        template_url=f"{base}/template.yaml",
    )
    assert loaded == {"url": pointer["moduleUrl"], "sha": "s"}
    assert out["moduleUrl"] == pointer["moduleUrl"]


def test_destroy_extension_runs_in_the_directory(tmp_path, runner, monkeypatch):
    monkeypatch.setattr(tf, "read_manifest_from_dir", lambda directory: MANIFEST)
    runner.state = []
    kept = IDPClient(region="us-west-2").terraform.destroy_extension(
        stack_name="h-feature-x", terraform_dir=str(tmp_path)
    )
    assert kept == [] and ("destroy",) in runner.instances[0].calls


def test_the_main_modules_pointer_sits_beside_its_template():
    from idp_sdk.operations.terraform import TerraformOperation

    assert TerraformOperation.default_pointer_url(
        "https://b.s3.us-west-2.amazonaws.com/p/idp-main.yaml"
    ).endswith("/p/terraform/idp-terraform-latest.json")


def test_an_extension_operation_needs_a_region(tmp_path, monkeypatch):
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    client = IDPClient(region=None)
    client._region = None
    with pytest.raises(IDPConfigurationError, match="region"):
        client.terraform.destroy_extension(stack_name="s", terraform_dir=str(tmp_path))


def test_an_unreadable_installed_manifest_stops_the_write(tmp_path):
    d = _deployment(tmp_path)
    (d.directory / ".idp-module").mkdir(parents=True)
    (d.directory / ".idp-module" / "idp-terraform.json").write_text("{not json")
    with pytest.raises(ext.ExtensionTerraformError, match="plan guard needs"):
        d.write(_zip(MANIFEST), "u", {"MainStackName": "h", "FeatureBucket": "b"})


def test_resolve_module_needs_a_url_or_a_pointer():
    with pytest.raises(ext.ExtensionTerraformError, match="no module URL"):
        ext.resolve_module(None, None)
    assert ext.resolve_module("u", None) == ("u", None)


def test_an_unreadable_pointer_says_how_to_publish_one(monkeypatch):
    def missing(url, s3_factory=None):
        raise RuntimeError("NoSuchKey")

    monkeypatch.setattr(tf, "fetch_url", missing)
    with pytest.raises(ext.ExtensionTerraformError, match="--terraform"):
        ext.resolve_module(None, "https://b/x/terraform/latest.json")
    with pytest.raises(ext.ExtensionTerraformError, match="cannot compare"):
        ext.check_pointer_is_current(
            "https://b/x/template.yaml", "https://b/x/terraform/latest.json"
        )


def test_outputs_are_informational_and_never_fail(tmp_path, monkeypatch):
    class _Broken(_Runner):
        def capture(self, *args):
            raise RuntimeError("no state")

    monkeypatch.setattr(tf, "TerraformRunner", _Broken)
    assert _deployment(tmp_path).outputs() == {}


def test_a_missing_terraform_binary_is_reported(tmp_path, monkeypatch):
    def missing(binary, directory):
        raise IDPConfigurationError("'nope' was not found on PATH")

    monkeypatch.setattr(tf, "TerraformRunner", missing)
    d = _deployment(tmp_path, terraform_bin="nope")
    manifest = d.write(
        _zip(MANIFEST), "u", {"MainStackName": "h", "FeatureBucket": "b"}
    )
    with pytest.raises(ext.ExtensionTerraformError, match="not found on PATH"):
        d.apply(manifest)


def test_a_sensitive_variable_stays_sensitive_in_main_tf():
    manifest = {
        "parameters": {
            "Token": {
                "variable": "token",
                "type": "String",
                "required": True,
                "sensitive": True,
            }
        }
    }
    assert "sensitive = true" in ext.render_main_tf("r", manifest, "u", "s", ["token"])


# ------------------------------------------- the runner's state location (#2888)
HOST = "h"
STACK = "h-feature-x"
RUNNER_BUCKET = "h-runner-state"
STATE_KEY = f"extensions/{STACK}/terraform.tfstate"
MODULE_KEY = f"extensions/{STACK}/installed-module.zip"
#: A runner state holding the extension, and the one an uninstall leaves.
HELD_STATE = json.dumps(
    {"version": 4, "resources": [{"mode": "managed", "type": "aws_s3_bucket"}]}
).encode()
EMPTIED_STATE = json.dumps({"version": 4, "resources": []}).encode()
#: The boundary the host's runner puts on every role (the host's boundary policy).
RUNNER_BOUNDARY = "arn:aws:iam::111122223333:policy/h-extension-role-boundary"
#: A module that takes a permissions boundary, as every bundled extension does.
BOUNDED_MANIFEST = {
    **MANIFEST,
    "parameters": {
        **MANIFEST["parameters"],
        "PermissionsBoundaryArn": {
            "variable": "permissions_boundary_arn",
            "type": "String",
            "required": False,
            "sensitive": False,
        },
    },
}


@pytest.fixture
def runner_host(monkeypatch):
    """A Terraform host whose runner is on: its bucket published at
    /idp/<host>/ExtensionTerraformStateBucketName, its key, and its
    installed-features table."""
    import boto3
    from moto import mock_aws

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")  # nosec B105 - moto
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-west-2")
        s3.create_bucket(
            Bucket=RUNNER_BUCKET,
            CreateBucketConfiguration={"LocationConstraint": "us-west-2"},
        )
        ssm = boto3.client("ssm", region_name="us-west-2")
        ssm.put_parameter(
            Name=f"/idp/{HOST}/ExtensionTerraformStateBucketName",
            Value=RUNNER_BUCKET,
            Type="String",
        )
        ssm.put_parameter(
            Name=f"/idp/{HOST}/ExtensionTerraformPermissionsBoundaryArn",
            Value=RUNNER_BOUNDARY,
            Type="String",
        )
        ssm.put_parameter(
            Name=f"/idp/{HOST}/CustomerManagedEncryptionKeyArn",
            Value="arn:aws:kms:us-west-2:111122223333:key/k",
            Type="String",
        )
        ssm.put_parameter(
            Name=f"/{HOST}/feature-platform/installed-features-table",
            Value="installed",
            Type="String",
        )
        boto3.client("dynamodb", region_name="us-west-2").create_table(
            TableName="installed",
            KeySchema=[{"AttributeName": "featureId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "featureId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        yield s3


def _all_calls(runner):
    return [c for r in runner.instances for c in r.calls]


def _deploy_runner(directory, monkeypatch, manifest=MANIFEST, optional=None):
    monkeypatch.setattr(tf, "load_module_zip", lambda url, sha: _zip(manifest))
    return IDPClient(region="us-west-2").terraform.deploy_extension(
        stack_name=STACK,
        parameters={"MainStackName": HOST, "FeatureBucket": "b"},
        optional_parameters=optional,
        terraform_dir=str(directory),
        module_url="https://s3.us-west-2.amazonaws.com/b/m.zip",
        terraform_state="runner",
    )


def test_runner_state_applies_the_runners_permissions_boundary(
    tmp_path, runner, runner_host, monkeypatch
):
    """The runner puts the host's boundary on every role it creates; a deploy
    sharing its state without --permissions-boundary-arn would plan its removal
    from those roles. The host publishes the runner's value, and it is applied."""
    _deploy_runner(tmp_path / "d", monkeypatch, manifest=BOUNDED_MANIFEST)
    tfvars = (tmp_path / "d" / "terraform.tfvars").read_text()
    assert f'permissions_boundary_arn = "{RUNNER_BOUNDARY}"' in tfvars


def test_runner_state_takes_the_runners_boundary_when_given_the_same(
    tmp_path, runner, runner_host, monkeypatch
):
    _deploy_runner(
        tmp_path / "d",
        monkeypatch,
        manifest=BOUNDED_MANIFEST,
        optional={"PermissionsBoundaryArn": RUNNER_BOUNDARY},
    )
    assert RUNNER_BOUNDARY in (tmp_path / "d" / "terraform.tfvars").read_text()


def test_runner_state_refuses_another_boundary(
    tmp_path, runner, runner_host, monkeypatch
):
    with pytest.raises(IDPConfigurationError, match="differs from"):
        _deploy_runner(
            tmp_path / "d",
            monkeypatch,
            manifest=BOUNDED_MANIFEST,
            optional={"PermissionsBoundaryArn": "arn:aws:iam::111122223333:policy/x"},
        )
    assert runner.instances == []


def test_runner_state_refuses_a_host_that_publishes_no_boundary(
    tmp_path, runner, runner_host, monkeypatch
):
    """Fail closed: without the runner's boundary the plan could strip it."""
    import boto3

    boto3.client("ssm", region_name="us-west-2").delete_parameter(
        Name=f"/idp/{HOST}/ExtensionTerraformPermissionsBoundaryArn"
    )
    with pytest.raises(IDPConfigurationError, match="no /idp/h/ExtensionTerraform"):
        _deploy_runner(tmp_path / "d", monkeypatch, manifest=BOUNDED_MANIFEST)
    assert runner.instances == []


def _local_state(directory):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "terraform.tfstate").write_text(
        json.dumps({"version": 4, "resources": [{"type": "aws_s3_bucket"}]})
    )


def test_runner_state_is_the_runners_location_tagged_and_recorded(
    tmp_path, runner, runner_host, monkeypatch
):
    _deploy_runner(tmp_path / "d", monkeypatch)
    backend = (tmp_path / "d" / "backend.tf").read_text()
    assert f'bucket  = "{RUNNER_BUCKET}"' in backend
    assert f'key     = "{STATE_KEY}"' in backend
    assert "use_lockfile = true" in backend
    assert 'kms_key_id = "arn:aws:kms:us-west-2:111122223333:key/k"' in backend
    assert '"idp:extension-runner" = "h"' in (tmp_path / "d" / "main.tf").read_text()
    # The module is recorded as the runner records it, so its update guards
    # what this release protects and its uninstall destroys with it.
    recorded = runner_host.get_object(Bucket=RUNNER_BUCKET, Key=MODULE_KEY)
    data = recorded["Body"].read()
    assert data == _zip(MANIFEST)
    assert recorded["Metadata"]["sha256"] == hashlib.sha256(data).hexdigest()
    assert recorded["Metadata"]["featurebucket"] == "b"
    # A plain init: nothing to move.
    assert [c[0] for c in _all_calls(runner) if c[0] == "init"] == ["init"]
    assert not any("-migrate-state" in c for c in _all_calls(runner))


def test_a_local_state_is_moved_to_the_runners(
    tmp_path, runner, runner_host, monkeypatch
):
    directory = tmp_path / "d"
    _local_state(directory)
    _deploy_runner(directory, monkeypatch)
    calls = _all_calls(runner)
    assert any(
        c[:4] == ("init", "-input=false", "-migrate-state", "-force-copy")
        for c in calls
    )
    assert not [c for c in calls if c[:1] == ("init",) and len(c) == 2]
    assert not (directory / "terraform.tfstate").exists()
    assert (directory / "terraform.tfstate.before-move").is_file()


def test_the_generated_configuration_is_updated_with_runner_state(
    tmp_path, runner, runner_host, monkeypatch
):
    """Installed from the dialog's configuration and applied, then updated with
    the dialog's own `--terraform-state runner` command in the same directory:
    the backend there is the runner's under the host's comment header, which is
    the same location, so the update is neither refused nor a state move."""
    from idp_sdk._core import extension_terraform_host as eth

    directory = tmp_path / "d"
    directory.mkdir()
    location = eth.RunnerState(
        RUNNER_BUCKET, "arn:aws:kms:us-west-2:111122223333:key/k"
    ).location(STACK, "us-west-2")
    (directory / "backend.tf").write_text(
        location.backend_tf(header=["# generated by the host's web UI"])
    )
    runner_host.put_object(Bucket=RUNNER_BUCKET, Key=STATE_KEY, Body=HELD_STATE)
    _deploy_runner(directory, monkeypatch)
    assert ("apply",) in _all_calls(runner)
    assert not any("-migrate-state" in c for c in _all_calls(runner))


def test_a_plain_s3_state_never_force_copies_a_local_state_over_it(tmp_path, runner):
    """`--terraform-state s3://bucket/key` checks nothing at that key, so a
    resource-bearing local state is not copied over whatever is there: init is
    Terraform's own, which refuses a changed backend, and the local state stays
    where Terraform reads it."""
    d = _deployment(
        tmp_path,
        state=ext.StateLocation.parse("s3://bucket/key", "us-west-2"),
    )
    _local_state(d.directory)
    assert d.state_kept_elsewhere() is True
    manifest = d.write(
        _zip(MANIFEST), "u", {"MainStackName": "h", "FeatureBucket": "b"}
    )
    assert d.moves_state is False
    d.apply(manifest)
    calls = _all_calls(runner)
    assert not any("-migrate-state" in c or "-force-copy" in c for c in calls)
    assert [c for c in calls if c[0] == "init"] == [("init", True)]
    assert (d.directory / "terraform.tfstate").is_file()
    assert not (d.directory / "terraform.tfstate.before-move").exists()


def test_a_state_in_both_places_is_never_moved_over(
    tmp_path, runner, runner_host, monkeypatch
):
    directory = tmp_path / "d"
    _local_state(directory)
    runner_host.put_object(Bucket=RUNNER_BUCKET, Key=STATE_KEY, Body=HELD_STATE)
    with pytest.raises(IDPConfigurationError, match="holds one too"):
        _deploy_runner(directory, monkeypatch)
    assert runner.instances == []
    assert not (directory / "backend.tf").exists()


def test_an_extension_installed_elsewhere_is_not_installed_again(
    tmp_path, runner, runner_host, monkeypatch
):
    import boto3

    boto3.resource("dynamodb", region_name="us-west-2").Table("installed").put_item(
        Item={"featureId": "x", "installedVersion": "1.0.0"}
    )
    with pytest.raises(IDPConfigurationError, match="already installed"):
        _deploy_runner(tmp_path / "d", monkeypatch)
    assert runner.instances == []


def test_an_extension_the_runner_installed_is_updated_from_a_new_directory(
    tmp_path, runner, runner_host, monkeypatch
):
    """The CLI updating what Run in this account installed: the runner's state,
    and the module it recorded installed first, so the plan guards it."""
    runner_host.put_object(Bucket=RUNNER_BUCKET, Key=STATE_KEY, Body=HELD_STATE)
    v1 = _zip({**MANIFEST, "version": "1.0.0"})
    runner_host.put_object(
        Bucket=RUNNER_BUCKET,
        Key=MODULE_KEY,
        Body=v1,
        Metadata={"sha256": hashlib.sha256(v1).hexdigest(), "featurebucket": "b"},
    )
    seen = {}
    real = ext.ExtensionDeployment.write

    def write(self, data, url, values, **kwargs):
        seen["previous"] = self._installed_manifest()
        return real(self, data, url, values, **kwargs)

    monkeypatch.setattr(ext.ExtensionDeployment, "write", write)
    _deploy_runner(tmp_path / "d", monkeypatch)
    assert seen["previous"]["version"] == "1.0.0"
    assert not any("-migrate-state" in c for c in _all_calls(runner))


def test_an_emptied_runner_state_is_no_state(
    tmp_path, runner, runner_host, monkeypatch
):
    """An uninstall empties the runner's state. An object left behind with no
    resources in it holds nothing, so an extension the host lists, installed from
    another directory, is refused as installed elsewhere rather than installed a
    second time against the empty state."""
    import boto3

    runner_host.put_object(Bucket=RUNNER_BUCKET, Key=STATE_KEY, Body=EMPTIED_STATE)
    boto3.resource("dynamodb", region_name="us-west-2").Table("installed").put_item(
        Item={"featureId": "x", "installedVersion": "1.0.0"}
    )
    with pytest.raises(IDPConfigurationError, match="already installed"):
        _deploy_runner(tmp_path / "d", monkeypatch)
    assert runner.instances == []


def test_a_local_state_moves_over_an_emptied_runner_state(
    tmp_path, runner, runner_host, monkeypatch
):
    directory = tmp_path / "d"
    _local_state(directory)
    runner_host.put_object(Bucket=RUNNER_BUCKET, Key=STATE_KEY, Body=EMPTIED_STATE)
    _deploy_runner(directory, monkeypatch)
    assert any("-migrate-state" in c for c in _all_calls(runner))


def test_an_unreadable_runner_state_is_refused_not_read_as_empty(
    tmp_path, runner, runner_host, monkeypatch
):
    runner_host.put_object(Bucket=RUNNER_BUCKET, Key=STATE_KEY, Body=b"not json")
    with pytest.raises(IDPConfigurationError, match="not a Terraform state"):
        _deploy_runner(tmp_path / "d", monkeypatch)
    assert runner.instances == []


def test_a_host_without_the_runner_is_refused(
    tmp_path, runner, runner_host, monkeypatch
):
    import boto3

    boto3.client("ssm", region_name="us-west-2").delete_parameter(
        Name=f"/idp/{HOST}/ExtensionTerraformStateBucketName"
    )
    with pytest.raises(
        IDPConfigurationError, match="never had the extension Terraform runner"
    ):
        _deploy_runner(tmp_path / "d", monkeypatch)


def test_runner_state_destroys_from_a_new_directory_with_the_recorded_module(
    tmp_path, runner, runner_host, monkeypatch
):
    """What Run in this account installed, uninstalled from the command line."""
    runner_host.put_object(Bucket=RUNNER_BUCKET, Key=STATE_KEY, Body=HELD_STATE)
    runner_host.put_object(Bucket=RUNNER_BUCKET, Key=f"{STATE_KEY}.tflock", Body=b"")
    data = _zip(BOUNDED_MANIFEST)
    runner_host.put_object(
        Bucket=RUNNER_BUCKET,
        Key=MODULE_KEY,
        Body=data,
        Metadata={"sha256": hashlib.sha256(data).hexdigest(), "featurebucket": "b"},
    )
    _Runner.state = ["module.idp.aws_s3_bucket.kept"]
    kept = IDPClient(region="us-west-2").terraform.destroy_extension(
        stack_name=STACK,
        terraform_dir=str(tmp_path / "new"),
        terraform_state="runner",
        host=HOST,
    )
    assert kept == ["module.idp.aws_s3_bucket.kept"]
    assert ("destroy",) in _all_calls(runner)
    tfvars = (tmp_path / "new" / "terraform.tfvars").read_text()
    assert "feature_bucket" in tfvars and '"b"' in tfvars
    # The runner's boundary, as the runner's own destroy would write it.
    assert RUNNER_BOUNDARY in tfvars
    assert f'key     = "{STATE_KEY}"' in (tmp_path / "new" / "backend.tf").read_text()
    # The record, the emptied state and its lock file all go, so a later install
    # from either side starts from nothing.
    for key in (MODULE_KEY, STATE_KEY, f"{STATE_KEY}.tflock"):
        with pytest.raises(Exception):
            runner_host.head_object(Bucket=RUNNER_BUCKET, Key=key)


def test_runner_state_destroy_of_a_local_install_destroys_it_there(
    tmp_path, runner, runner_host, monkeypatch
):
    directory = tmp_path / "d"
    _local_state(directory)
    monkeypatch.setattr(tf, "read_manifest_from_dir", lambda d: MANIFEST)
    IDPClient(region="us-west-2").terraform.destroy_extension(
        stack_name=STACK,
        terraform_dir=str(directory),
        terraform_state="runner",
        host=HOST,
    )
    assert ("destroy",) in _all_calls(runner)
    assert not (directory / "backend.tf").exists()


def test_runner_state_destroy_with_no_state_anywhere_is_refused(
    tmp_path, runner, runner_host
):
    with pytest.raises(IDPConfigurationError, match="nothing this can destroy"):
        IDPClient(region="us-west-2").terraform.destroy_extension(
            stack_name=STACK,
            terraform_dir=str(tmp_path / "d"),
            terraform_state="runner",
            host=HOST,
        )


def _deny(monkeypatch, operation):
    import botocore.client
    from botocore.exceptions import ClientError

    real = botocore.client.BaseClient._make_api_call

    def call(self, name, params):
        if name == operation:
            raise ClientError(
                {"Error": {"Code": "AccessDeniedException", "Message": "denied"}}, name
            )
        return real(self, name, params)

    monkeypatch.setattr(botocore.client.BaseClient, "_make_api_call", call)


def test_a_denied_runner_parameter_names_its_exact_arn(
    tmp_path, runner, runner_host, monkeypatch
):
    """The grant the refusal names is the contract's /idp/<host>/ path, as an ARN
    in the caller's partition, Region and account."""
    _deny(monkeypatch, "GetParameter")
    with pytest.raises(IDPConfigurationError) as err:
        _deploy_runner(tmp_path / "d", monkeypatch)
    assert (
        "ssm:GetParameter on arn:aws:ssm:us-west-2:123456789012:parameter/idp/h/"
        "ExtensionTerraformStateBucketName"
    ) in str(err.value)


def test_an_unreadable_registration_names_the_parameters_exact_arn(
    tmp_path, runner, runner_host, monkeypatch
):
    """The installed-features table parameter is the host's own, outside the
    /idp/<host>/ contract: /<host>/feature-platform/installed-features-table."""
    _deny(monkeypatch, "GetItem")
    with pytest.raises(IDPConfigurationError) as err:
        _deploy_runner(tmp_path / "d", monkeypatch)
    assert (
        "ssm:GetParameter on arn:aws:ssm:us-west-2:123456789012:parameter/h/"
        "feature-platform/installed-features-table"
    ) in str(err.value)
