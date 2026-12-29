# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""An extension's Terraform module as a Terraform host serves it.

``idp_sdk/_core/extension_terraform_host.py``, reached through
``IDPClient.terraform.host_extension_*``: which catalog entries a host accepts,
the checks a published module must pass before the web UI shows or the runner
applies it, and the configuration generated for a customer's own pipeline.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Dict, Tuple

import pytest

from idp_sdk import IDPClient
from idp_sdk._core import extension_terraform as ext
from idp_sdk._core import extension_terraform_host as host
from idp_sdk._core import terraform_deploy as tf

pytestmark = pytest.mark.unit

REGION = "us-west-2"
BUCKET = "artifacts-bucket-us-west-2"
PREFIX = "idp"
BASE = f"{PREFIX}/extensions/sample-feature"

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
        "PermissionsBoundaryArn": {
            "variable": "permissions_boundary_arn",
            "type": "String",
            "required": False,
            "sensitive": False,
        },
    },
    "retainedAddresses": ["aws_s3_bucket.kept"],
    "outputs": ["FeatureApiEndpoint"],
}


def _zip(manifest: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("idp-terraform.json", json.dumps(manifest))
        zf.writestr("main.tf", "")
    return buf.getvalue()


def _entry(**extra) -> dict:
    return {
        "featureId": "sample-feature",
        "source": "oss",
        "artifactBucket": BUCKET,
        "artifactPrefix": BASE,
        "hostValueSources": ["exports", "ssm"],
        **extra,
    }


def _published(
    version: str = "1.2.3", manifest: dict = MANIFEST
) -> Tuple[Dict[Tuple[str, str], bytes], str]:
    data = _zip(manifest)
    sha = hashlib.sha256(data).hexdigest()
    key = ext.module_zip_key(BASE, "sample-feature", version)
    objects = {
        (BUCKET, f"{BASE}/latest.json"): json.dumps({"version": version}).encode(),
        (BUCKET, f"{BASE}/terraform/latest.json"): json.dumps(
            {
                "version": version,
                "moduleUrl": tf.s3_https_url(REGION, BUCKET, key),
                "sha256": sha,
            }
        ).encode(),
        (BUCKET, key): data,
        (BUCKET, f"{key}.sha256"): tf.sha256_file_body(
            sha, key.rsplit("/", 1)[1]
        ).encode(),
    }
    return objects, key


def _reader(objects):
    def read(bucket, key):
        if (bucket, key) not in objects:
            raise KeyError(f"s3://{bucket}/{key}")
        return objects[(bucket, key)]

    return read


def _location():
    return host.module_location(
        _entry(), region=REGION, artifact_bucket=BUCKET, artifact_prefix=PREFIX
    )


# ------------------------------------------------------------ where from
def test_an_oss_entry_must_be_where_this_host_publishes():
    location = _location()
    assert (location.bucket, location.base, location.public) == (BUCKET, BASE, False)
    assert location.feature_bucket == BUCKET
    assert location.template_url.endswith(f"/{BUCKET}/{BASE}/template.yaml")


@pytest.mark.parametrize(
    "entry",
    [
        _entry(artifactBucket="someone-elses-bucket"),
        _entry(artifactPrefix="idp/extensions/other-feature"),
        _entry(artifactPrefix="evil/extensions/sample-feature"),
        _entry(featureId="../etc"),
        _entry(featureId="Sample"),
    ],
)
def test_an_entry_elsewhere_is_refused(entry):
    with pytest.raises((host.ExtensionModuleError, ValueError)):
        host.module_location(
            entry, region=REGION, artifact_bucket=BUCKET, artifact_prefix=PREFIX
        )


def test_a_host_with_no_artifacts_bucket_accepts_no_oss_entry():
    with pytest.raises(host.ExtensionModuleError):
        host.module_location(
            _entry(artifactBucket=""),
            region=REGION,
            artifact_bucket="",
            artifact_prefix="",
        )


def test_a_marketplace_entry_is_read_from_its_regions_seller_bucket():
    entry = {
        "featureId": "paid",
        "source": "marketplace",
        "hostValueSources": ["exports", "ssm"],
        "regions": {
            REGION: {"sellerBucket": "seller", "templateKey": "x/paid/template.yaml"}
        },
    }
    location = host.module_location(
        entry, region=REGION, artifact_bucket=BUCKET, artifact_prefix=PREFIX
    )
    assert (location.bucket, location.base, location.public) == (
        "seller",
        "x/paid",
        True,
    )
    with pytest.raises(host.ExtensionModuleError, match="no artifacts in eu-west-1"):
        host.module_location(
            entry, region="eu-west-1", artifact_bucket=BUCKET, artifact_prefix=PREFIX
        )


@pytest.mark.parametrize("sources", [None, [], ["exports"], "ssm", {"ssm": True}])
def test_an_entry_whose_release_reads_exports_is_not_available(sources):
    """#2886: refused before anything is read, saying why."""
    entry = _entry()
    if sources is None:
        del entry["hostValueSources"]
    else:
        entry["hostValueSources"] = sources
    with pytest.raises(
        host.TerraformUnavailable, match="not yet available for Terraform"
    ):
        host.module_location(
            entry, region=REGION, artifact_bucket=BUCKET, artifact_prefix=PREFIX
        )
    reason = host.terraform_unavailable_reason(entry)
    assert reason is not None and "hostValueSources" in reason
    assert host.terraform_unavailable_reason(_entry()) is None


class _S3Error(Exception):
    def __init__(self, code):
        super().__init__(f"An error occurred ({code}) when calling GetObject")
        self.response = {"Error": {"Code": code}}


def _reader_without_pointer(code):
    objects, _ = _published()
    del objects[(BUCKET, f"{BASE}/terraform/latest.json")]

    def read(bucket, key):
        if (bucket, key) not in objects:
            raise _S3Error(code)
        return objects[(bucket, key)]

    return read


@pytest.mark.parametrize(
    "code, public",
    [
        ("NoSuchKey", False),
        ("404", False),
        ("NoSuchKey", True),
        ("404", True),
        # A seller bucket is read unsigned and cannot be listed, so S3 answers
        # AccessDenied for a key that is not there.
        ("AccessDenied", True),
        ("403", True),
    ],
)
def test_a_release_without_a_module_says_so_rather_than_access_denied(code, public):
    location = _location()
    if public:
        location = dataclasses.replace(location, public=True)
    with pytest.raises(host.TerraformUnavailable) as err:
        host.load_verified_module(location, _reader_without_pointer(code))
    assert "publishes no Terraform module" in str(err.value)
    assert "Access Denied" not in str(err.value)


@pytest.mark.parametrize("code", ["AccessDenied", "403"])
def test_access_denied_in_the_hosts_own_bucket_is_not_called_a_missing_release(code):
    """The host's own artifacts bucket is one its role can list, so a refusal
    there is about this deployment's permissions, not about the release."""
    with pytest.raises(host.ExtensionModuleError) as err:
        host.load_verified_module(_location(), _reader_without_pointer(code))
    assert not isinstance(err.value, host.TerraformUnavailable)
    assert code in str(err.value)
    assert "publishes no Terraform module" not in str(err.value)


def test_another_pointer_failure_is_still_reported_as_it_is():
    def read(bucket, key):
        raise _S3Error("SlowDown")

    with pytest.raises(host.ExtensionModuleError) as err:
        host.load_verified_module(_location(), read)
    assert not isinstance(err.value, host.TerraformUnavailable)
    assert "SlowDown" in str(err.value)


def test_the_runner_refusal_command_is_filled_in():
    command = host.runner_refusal_command(
        _entry(),
        host="xc-host",
        region=REGION,
        action="uninstall",
        artifact_bucket=BUCKET,
        artifact_prefix=PREFIX,
    )
    assert command is not None and "<" not in command
    assert command.startswith("idp-feature-cli deploy --terraform --template-url ")
    assert command.endswith("--terraform-state runner --destroy")
    assert (
        host.runner_refusal_command(
            _entry(),
            host="xc-host",
            region=REGION,
            action="update",
            artifact_bucket="other",
            artifact_prefix=PREFIX,
        )
        is None
    )


@pytest.mark.parametrize(
    "state, holds",
    [
        ({"version": 4, "resources": []}, False),
        ({"version": 4, "resources": [{"mode": "data", "type": "aws_region"}]}, False),
        (
            {"version": 4, "resources": [{"mode": "managed", "type": "aws_s3_bucket"}]},
            True,
        ),
        ({"version": 4, "resources": [{"type": "aws_s3_bucket"}]}, True),
    ],
)
def test_a_state_holds_the_extension_only_with_a_managed_resource(state, holds):
    assert host.state_holds_resources(json.dumps(state).encode(), "s3://b/k") is holds


@pytest.mark.parametrize("data", [b"not json", b"{}", b"[]", b'{"resources": {}}'])
def test_a_state_that_cannot_be_read_is_refused(data):
    with pytest.raises(host.ExtensionModuleError, match="not a Terraform state"):
        host.state_holds_resources(data, "s3://b/k")


def test_the_runner_parameter_name_is_the_contract_name():
    from idp_feature_sdk import host_values

    assert host.RUNNER_STATE_BUCKET_PARAMETER == host_values.RUNNER_STATE_BUCKET_NAME
    assert host.RUNNER_STATE_BUCKET_PARAMETER in host_values.CONTRACT_NAMES
    assert (
        host.RUNNER_PERMISSIONS_BOUNDARY_PARAMETER
        == host_values.RUNNER_PERMISSIONS_BOUNDARY_NAME
    )
    assert host.RUNNER_PERMISSIONS_BOUNDARY_PARAMETER in host_values.CONTRACT_NAMES
    from idp_sdk.operations.terraform import RUNNER_TAG

    assert host.RUNNER_TAG == RUNNER_TAG


# ------------------------------------------------------------ the checks
def test_a_published_module_is_read_and_checked():
    objects, key = _published()
    module = host.load_verified_module(_location(), _reader(objects))
    assert module.version == "1.2.3"
    assert module.sha256 == hashlib.sha256(objects[(BUCKET, key)]).hexdigest()
    assert module.manifest["extension"] is True


def test_a_zip_that_does_not_match_its_pointer_is_refused():
    objects, key = _published()
    objects[(BUCKET, key)] = _zip({**MANIFEST, "tampered": True})
    with pytest.raises(host.ExtensionModuleError, match="has sha256"):
        host.load_verified_module(_location(), _reader(objects))


def test_a_zip_that_does_not_match_its_sidecar_is_refused():
    objects, key = _published()
    objects[(BUCKET, f"{key}.sha256")] = b"0" * 64 + b"  x.zip\n"
    with pytest.raises(host.ExtensionModuleError, match=r"\.sha256 says"):
        host.load_verified_module(_location(), _reader(objects))


def test_a_pointer_naming_a_zip_elsewhere_is_refused():
    objects, _ = _published()
    pointer = json.loads(objects[(BUCKET, f"{BASE}/terraform/latest.json")])
    pointer["moduleUrl"] = "https://evil.example.com/module.zip"
    objects[(BUCKET, f"{BASE}/terraform/latest.json")] = json.dumps(pointer).encode()
    with pytest.raises(
        host.ExtensionModuleError, match="not the module this extension"
    ):
        host.load_verified_module(_location(), _reader(objects))


def test_a_pointer_behind_the_published_release_is_refused():
    objects, _ = _published()
    objects[(BUCKET, f"{BASE}/latest.json")] = json.dumps({"version": "1.3.0"}).encode()
    with pytest.raises(
        host.ExtensionModuleError, match="published without --terraform"
    ):
        host.load_verified_module(_location(), _reader(objects))


def test_a_module_that_is_not_an_extension_is_refused():
    objects, _ = _published(manifest={**MANIFEST, "extension": False})
    with pytest.raises(host.ExtensionModuleError, match="not an extension module"):
        host.load_verified_module(_location(), _reader(objects))


def test_the_client_reads_only_inside_the_extensions_artifacts():
    objects, _ = _published()
    calls = []

    class _S3:
        def get_object(self, Bucket, Key):
            calls.append((Bucket, Key))
            return {"Body": io.BytesIO(_reader(objects)(Bucket, Key))}

    module = IDPClient(region=REGION).terraform.host_extension_module(
        _entry(), artifact_bucket=BUCKET, artifact_prefix=PREFIX, s3_client=_S3()
    )
    assert module.version == "1.2.3"
    assert all(b == BUCKET and k.startswith(f"{BASE}/") for b, k in calls)


# ------------------------------------------------------------ generation
def _module():
    objects, _ = _published()
    return host.load_verified_module(_location(), _reader(objects))


def test_the_generated_module_block_is_the_published_zip_with_its_checksum():
    module = _module()
    out = host.generate_configuration(module, action="install", host="xc-host")
    files = {f["name"]: f["content"] for f in out["files"]}
    assert set(files) == {"main.tf", "terraform.tfvars", "backend.tf"}
    source = re.search(r'module "idp" {\n  source = "([^"]+)"', files["main.tf"]).group(
        1
    )
    assert source == (
        f"s3::https://s3-{REGION}.amazonaws.com/{BUCKET}/"
        f"{BASE}/1.2.3/terraform/sample-feature-terraform-1.2.3.zip"
        f"?checksum=sha256:{module.sha256}"
    )
    assert f"{module.module_url}.sha256" in files["main.tf"]
    assert out["stackName"] == "xc-host-feature-sample-feature"
    assert (
        'stack_name      = "xc-host-feature-sample-feature"'
        in files["terraform.tfvars"]
    )
    assert f'feature_bucket  = "{BUCKET}"' in files["terraform.tfvars"]
    assert 'main_stack_name = "xc-host"' in files["terraform.tfvars"]


def test_the_generated_main_tf_matches_what_the_cli_writes_but_for_the_source(tmp_path):
    """The web UI's configuration and ``idp-feature-cli deploy --terraform``'s
    are the same renderer: only the header and the module source differ."""
    module = _module()
    out = host.generate_configuration(module, action="install", host="xc-host")
    generated = {f["name"]: f["content"] for f in out["files"]}["main.tf"]
    deployment = ext.ExtensionDeployment(
        directory=tmp_path, region=REGION, stack_name="xc-host-feature-sample-feature"
    )
    deployment.write(
        module.data,
        module.module_url,
        {"MainStackName": "xc-host", "FeatureBucket": BUCKET},
    )
    written = (tmp_path / "main.tf").read_text()

    def body(text: str) -> str:
        lines = [line for line in text.splitlines() if not line.startswith("#")]
        return "\n".join(re.sub(r'source = ".*"', "source = X", line) for line in lines)

    assert body(generated) == body(written)
    assert (tmp_path / "terraform.tfvars").read_text() == {
        f["name"]: f["content"] for f in out["files"]
    }["terraform.tfvars"]


RUNNER = host.RunnerState("runner-bucket", "arn:aws:kms:us-west-2:1:key/k")


@pytest.mark.parametrize("action", ["install", "update", "uninstall"])
@pytest.mark.parametrize("runner", [None, RUNNER])
def test_no_command_or_backend_holds_a_placeholder(action, runner):
    """A shell reads `<...>` as a redirection (#2888, #2889): every value of the
    command is filled in, and what the host cannot know is in the note."""
    out = host.generate_configuration(
        _module(), action=action, host="xc-host", runner=runner
    )
    files = {f["name"]: f["content"] for f in out["files"]}
    for text in (out["cliCommand"], out["commands"], *files.values()):
        assert "<" not in text and ">" not in text, text
    assert f"--template-url {_location().template_url}" in out["cliCommand"]
    assert "--host-stack-name xc-host" in out["cliCommand"]
    assert f"--region {REGION}" in out["cliCommand"]
    assert (
        "--terraform-dir ./idp-feature-terraform/xc-host-feature-sample-feature"
        in out["cliCommand"]
    )
    assert ("--destroy" in out["cliCommand"]) == (action == "uninstall")


@pytest.mark.parametrize("action", ["install", "update", "uninstall"])
def test_the_runner_state_note_offers_no_run_and_names_what_access_it_needs(action):
    """The runner was removed in 0.7.1. The note for a host that kept its state
    says so, sends the reader to the command line rather than a Run button, and
    names the key and lock-file access the state needs."""
    out = host.generate_configuration(
        _module(), action=action, host="xc-host", runner=RUNNER
    )
    note = out["backendNote"]
    assert "Run in this account" not in note
    assert "removed in 0.7.1" in note
    assert ".tflock" in note
    assert "kms:Decrypt and kms:GenerateDataKey" in note
    assert "s3://runner-bucket/extensions/xc-host-feature-sample-feature/" in note
    assert "--terraform-state runner" in out["cliCommand"]
    without = host.generate_configuration(_module(), action=action, host="xc-host")
    assert "runner" not in without["backendNote"]
    assert "--terraform-state" not in without["cliCommand"]


def _generated_runner_backend(tmp_path: Path) -> Tuple[Path, str]:
    """The directory an admin pastes the generated runner configuration into,
    holding its backend.tf (with the host's comment header), and the stack."""
    out = host.generate_configuration(
        _module(), action="update", host="xc-host", runner=RUNNER
    )
    files = {f["name"]: f["content"] for f in out["files"]}
    directory = tmp_path / "d"
    directory.mkdir()
    (directory / "backend.tf").write_text(files["backend.tf"])
    return directory, out["stackName"]


def test_the_generated_runner_backend_is_the_same_state_location(tmp_path):
    """The dialog's configuration, then the dialog's own
    `idp-feature-cli deploy --terraform --terraform-state runner` in the same
    directory: the backend differs from the CLI's only in its comment header, so
    it is the same location, and no state is moved or refused as a second one."""
    directory, stack_name = _generated_runner_backend(tmp_path)
    deployment = ext.ExtensionDeployment(
        directory=directory,
        region=REGION,
        stack_name=stack_name,
        state=RUNNER.location(stack_name, REGION),
        may_move_state=True,
    )
    assert (directory / "backend.tf").read_text() != deployment.state.backend_tf()
    assert deployment.state_kept_elsewhere() is False
    deployment.write(
        _zip(MANIFEST), "u", {"MainStackName": "xc-host", "FeatureBucket": "b"}
    )
    assert deployment.moves_state is False


def test_a_backend_naming_another_key_is_a_state_elsewhere(tmp_path):
    directory, stack_name = _generated_runner_backend(tmp_path)
    location = RUNNER.location(stack_name, REGION)
    location.key = "extensions/another/terraform.tfstate"
    deployment = ext.ExtensionDeployment(
        directory=directory, region=REGION, stack_name=stack_name, state=location
    )
    assert deployment.state_kept_elsewhere() is True


def test_the_command_names_the_boundary_the_configuration_applies():
    """The generated configuration and its command apply the same boundary (the
    runner's, which the host Lambda passes), so neither plans its removal."""
    boundary = "arn:aws:iam::1:policy/h-extension-role-boundary"
    out = host.generate_configuration(
        _module(),
        action="update",
        host="xc-host",
        runner=RUNNER,
        permissions_boundary_arn=boundary,
    )
    files = {f["name"]: f["content"] for f in out["files"]}
    assert boundary in files["terraform.tfvars"]
    assert f"--permissions-boundary-arn {boundary}" in out["cliCommand"]
    without = host.generate_configuration(
        _module(), action="update", host="xc-host", runner=RUNNER
    )
    assert "--permissions-boundary-arn" not in without["cliCommand"]


def test_with_the_runner_every_path_shares_the_runners_state():
    out = host.generate_configuration(
        _module(), action="update", host="xc-host", runner=RUNNER
    )
    files = {f["name"]: f["content"] for f in out["files"]}
    backend = files["backend.tf"]
    assert 'bucket  = "runner-bucket"' in backend
    key = host.state_key("xc-host-feature-sample-feature")
    assert f'key     = "{key}"' in backend
    assert "use_lockfile = true" in backend and "encrypt = true" in backend
    assert 'kms_key_id = "arn:aws:kms:us-west-2:1:key/k"' in backend
    # Tagged as the runner tags, so the runner may change what this installs.
    assert '"idp:extension-runner" = "xc-host"' in files["main.tf"]
    assert "--terraform-state runner" in out["cliCommand"]
    assert f"s3://runner-bucket/{key}" in out["backendNote"]
    assert out["commands"].startswith("terraform init -upgrade\n")


def test_without_the_runner_the_backend_is_a_commented_example():
    out = host.generate_configuration(_module(), action="install", host="xc-host")
    files = {f["name"]: f["content"] for f in out["files"]}
    assert all(
        line.startswith("#") for line in files["backend.tf"].splitlines() if line
    )
    assert "use_lockfile = true" in files["backend.tf"]
    assert "--terraform-state" not in out["cliCommand"]
    assert "idp:extension-runner" not in files["main.tf"]
    assert "cannot know" in out["backendNote"]


def test_an_uninstall_keeps_what_the_template_retains_then_destroys():
    out = host.generate_configuration(_module(), action="uninstall", host="xc-host")
    lines = out["commands"].splitlines()
    assert lines[-1] == "terraform destroy"
    assert any("module\\.idp\\.aws_s3_bucket\\.kept" in line for line in lines)
    assert "--destroy" in out["cliCommand"]


def test_the_permissions_boundary_is_passed_only_where_the_module_takes_one():
    with_boundary = host.module_parameters(
        _module(), "xc-host", "arn:aws:iam::1:policy/b"
    )
    assert with_boundary["PermissionsBoundaryArn"] == "arn:aws:iam::1:policy/b"
    manifest = {
        **MANIFEST,
        "parameters": {
            k: v
            for k, v in MANIFEST["parameters"].items()
            if k != "PermissionsBoundaryArn"
        },
    }
    objects, _ = _published(manifest=manifest)
    module = host.load_verified_module(_location(), _reader(objects))
    assert "PermissionsBoundaryArn" not in host.module_parameters(
        module, "xc-host", "arn:aws:iam::1:policy/b"
    )


@pytest.mark.parametrize("action", ["", "apply", "destroy", None, "INSTALL"])
def test_only_the_three_actions_are_accepted(action):
    with pytest.raises(ValueError):
        host.check_action(action)


def test_a_remote_source_needs_a_real_digest():
    with pytest.raises(ext.ExtensionTerraformError):
        ext.remote_module_source("https://s3.us-west-2.amazonaws.com/b/k.zip", "abc")


def test_the_names_are_derived_from_the_host_and_the_id():
    from idp_sdk.operations.terraform import TerraformOperation

    assert TerraformOperation.host_extension_names("h", "x-y") == {
        "stackName": "h-feature-x-y",
        "stateKey": "extensions/h-feature-x-y/terraform.tfstate",
        "installedModuleKey": "extensions/h-feature-x-y/installed-module.zip",
    }
    with pytest.raises(ValueError):
        TerraformOperation.host_extension_names("h", "x/../y")


def test_the_runner_apply_writes_state_to_the_bucket_with_lockfile(
    tmp_path, monkeypatch
):
    calls = []

    def apply(self, manifest, allow_replace_stateful=False):
        calls.append(("apply", allow_replace_stateful))

    monkeypatch.setattr(ext.ExtensionDeployment, "apply", apply)
    module = _module()
    values = IDPClient(region=REGION).terraform.host_extension_apply(
        module,
        host="xc-host",
        terraform_dir=str(tmp_path / "root"),
        state_bucket="state-bucket",
        state_kms_key_id="arn:aws:kms:us-west-2:1:key/k",
        permissions_boundary_arn="arn:aws:iam::1:policy/b",
    )
    backend = (tmp_path / "root" / "backend.tf").read_text()
    assert 'bucket  = "state-bucket"' in backend
    assert (
        'key     = "extensions/xc-host-feature-sample-feature/terraform.tfstate"'
        in backend
    )
    assert "use_lockfile = true" in backend
    assert 'kms_key_id = "arn:aws:kms:us-west-2:1:key/k"' in backend
    assert calls == [("apply", False)]
    assert values["PermissionsBoundaryArn"] == "arn:aws:iam::1:policy/b"
    assert Path(tmp_path / "root" / tf.LOCAL_MODULE_DIR / tf.MANIFEST_NAME).is_file()
    main_tf = (tmp_path / "root" / "main.tf").read_text()
    assert "default_tags {" in main_tf
    assert '"idp:extension-runner" = "xc-host"' in main_tf


def test_the_runner_destroy_uses_the_installed_module_and_its_values(
    tmp_path, monkeypatch
):
    """In a fresh directory, as the runner's task has: destroy reads the module
    the write installed (there is no earlier init), removes what it retains
    from state and destroys the rest."""
    calls = []

    class _Recorder:
        def __init__(self, binary, directory):
            self.directory = directory

        def init(self, upgrade=False):
            calls.append("init")

        def state_list(self):
            return ["module.idp.aws_s3_bucket.kept", "module.idp.aws_lambda_function.f"]

        def state_rm(self, addresses):
            calls.append(("state rm", tuple(addresses)))

        def destroy(self):
            calls.append("destroy")

    monkeypatch.setattr(tf, "TerraformRunner", _Recorder)

    class _S3:
        def delete_object(self, Bucket, Key):
            calls.append(("delete", Bucket, Key))

    kept = IDPClient(region=REGION).terraform.host_extension_destroy(
        _zip(MANIFEST),
        host="xc-host",
        feature_id="sample-feature",
        feature_bucket=BUCKET,
        terraform_dir=str(tmp_path / "root"),
        state_bucket="state-bucket",
        s3_client=_S3(),
    )
    assert kept == ["module.idp.aws_s3_bucket.kept"]
    key = "extensions/xc-host-feature-sample-feature/terraform.tfstate"
    # After the destroy, the emptied state and its lock file are removed.
    assert calls == [
        "init",
        ("state rm", ("module.idp.aws_s3_bucket.kept",)),
        "destroy",
        ("delete", "state-bucket", key),
        ("delete", "state-bucket", f"{key}.tflock"),
    ]
    tfvars = (tmp_path / "root" / "terraform.tfvars").read_text()
    assert f'feature_bucket  = "{BUCKET}"' in tfvars


# ------------------------------------------------ bridge access-log bucket
_LOGGING_MANIFEST = {
    **MANIFEST,
    tf.BRIDGE_ACCESS_LOG_KEY: "cfn_bridge_access_log_bucket",
}


def _logging_module(manifest: dict = _LOGGING_MANIFEST):
    objects, _ = _published(manifest=manifest)
    return host.load_verified_module(_location(), _reader(objects))


def _files(out) -> Dict[str, str]:
    return {f["name"]: f["content"] for f in out["files"]}


def test_the_hosts_logging_bucket_is_passed_to_a_module_that_reads_one(tmp_path):
    """A module whose manifest names a bridge access-log variable gets the host's
    logging bucket in its tfvars and as a module input, in the configuration the
    web UI shows and in the directory the CLI and the runner write alike."""
    module = _logging_module()
    files = _files(
        host.generate_configuration(
            module, action="install", host="xc-host", access_log_bucket="host-logs"
        )
    )
    assert re.search(
        r'^cfn_bridge_access_log_bucket\s*=\s*"host-logs"$',
        files["terraform.tfvars"],
        re.M,
    )
    assert 'variable "cfn_bridge_access_log_bucket"' in files["main.tf"]
    assert re.search(
        r"cfn_bridge_access_log_bucket\s*=\s*var\.cfn_bridge_access_log_bucket",
        files["main.tf"],
    )
    deployment = ext.ExtensionDeployment(
        directory=tmp_path, region=REGION, stack_name="xc-host-feature-sample-feature"
    )
    deployment.write(
        module.data,
        module.module_url,
        {"MainStackName": "xc-host", "FeatureBucket": BUCKET},
        access_log_bucket="host-logs",
    )
    assert (tmp_path / "terraform.tfvars").read_text() == files["terraform.tfvars"]
    # Not a CloudFormation parameter: the host's parameter record leaves it out,
    # so an update reads the host again instead of keeping it.
    assert "host-logs" not in (tmp_path / tf.PARAMETERS_FILE).read_text()


@pytest.mark.parametrize("bucket", [None, ""])
def test_no_logging_bucket_leaves_the_variable_at_its_default(bucket):
    """A host that publishes no LoggingBucketName (an earlier contract revision)
    passes nothing, so the module's default (null: no access logging) applies."""
    files = _files(
        host.generate_configuration(
            _logging_module(),
            action="install",
            host="xc-host",
            access_log_bucket=bucket,
        )
    )
    assert "cfn_bridge_access_log_bucket" not in files["terraform.tfvars"]
    assert "cfn_bridge_access_log_bucket" not in files["main.tf"]


def test_a_module_that_reads_no_logging_bucket_is_given_none():
    """A module published before the variable existed, or one whose template's
    buckets already log, declares none; passing a bucket must not add a value
    for a variable the module does not have."""
    files = _files(
        host.generate_configuration(
            _module(), action="install", host="xc-host", access_log_bucket="host-logs"
        )
    )
    assert "host-logs" not in files["terraform.tfvars"]
    assert "cfn_bridge_access_log_bucket" not in files["main.tf"]


def test_the_web_ui_recognises_the_unavailable_reason_it_translates():
    """The web UI shows this reason in the UI's language by matching the sentence
    (``TERRAFORM_NO_MODULE_REASON`` in ``FeatureStateMessages.tsx``, #3061). A reword
    here that the UI's pattern no longer matches would show English to a French user
    with every other gate green, so the pattern is read from the UI source and run
    against the sentence this module writes."""
    ui = (
        Path(__file__).resolve().parents[4]
        / "src/ui/src/components/feature-page/FeatureStateMessages.tsx"
    ).read_text(encoding="utf-8")
    found = re.search(r"const TERRAFORM_NO_MODULE_REASON =\s*/(.+)/;\n", ui)
    assert found, "TERRAFORM_NO_MODULE_REASON not found in FeatureStateMessages.tsx"
    pattern = re.compile(found.group(1))
    reason = host.terraform_unavailable_reason(_entry(hostValueSources=[]))
    match = pattern.match(reason or "")
    assert match, f"the UI's pattern does not match the server's sentence: {reason!r}"
    assert match.group(1) == _entry()["featureId"]


@pytest.mark.parametrize("public", [False, True])
def test_the_web_ui_recognises_the_missing_pointer_reason_it_translates(public):
    """The web UI shows this reason, too, in the UI's language by matching the sentence
    (``TERRAFORM_NO_POINTER_REASON`` in ``FeatureStateMessages.tsx``, #3061): the
    Terraform dialog's error when a release lists ``ssm`` but its module pointer is not
    in S3, in the host's own bucket and in a seller's, which the host cannot list. A
    reword here that the UI's pattern no longer matches would show English to a French
    user with every other gate green, so the pattern is read from the UI source and run
    against the sentences this module writes."""
    ui = (
        Path(__file__).resolve().parents[4]
        / "src/ui/src/components/feature-page/FeatureStateMessages.tsx"
    ).read_text(encoding="utf-8")
    found = re.search(r"const TERRAFORM_NO_POINTER_REASON =\s*/(.+)/;\n", ui)
    assert found, "TERRAFORM_NO_POINTER_REASON not found in FeatureStateMessages.tsx"
    pattern = re.compile(found.group(1).replace(r"\/", "/"))
    location = _location()
    if public:
        location = dataclasses.replace(location, public=True)
    with pytest.raises(host.TerraformUnavailable) as err:
        host.load_verified_module(location, _reader_without_pointer("NoSuchKey"))
    match = pattern.match(str(err.value))
    assert match, f"the UI's pattern does not match the server's sentence: {err.value}"
    assert match.group(1) == _entry()["featureId"]
    assert match.group(2) == f"s3://{location.bucket}/{location.pointer_key}"
    # The third group picks the UI message for a bucket the host cannot list.
    assert bool(match.group(3)) is public
