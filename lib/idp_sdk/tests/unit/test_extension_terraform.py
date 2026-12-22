# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""An extension's Terraform module: upload, root configuration, apply and destroy.

``idp_sdk/_core/extension_terraform.py``, reached through ``IDPClient.terraform``.
Terraform itself is replaced by a recorder (``_Runner``); the module zips are
real, built from a manifest the translator would write.
"""

from __future__ import annotations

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
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("idp-terraform.json", json.dumps(manifest))
        zf.writestr("main.tf", "")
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
