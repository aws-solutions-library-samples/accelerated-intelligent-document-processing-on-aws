# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""An extension's Terraform root configuration keeps the parameters it was given.

``idp-feature-cli deploy --terraform --parameters k=v`` reaches
``IDPClient.terraform.deploy_extension(extra_parameters=...)``, which checks each
name against the module's manifest. ``ExtensionDeployment.write`` used to rewrite
``terraform.tfvars`` from the values of *this* deploy alone, so an update without
``--parameters`` set every parameter given earlier back to the module default,
the Terraform form of the CloudFormation update that reset an integration's
endpoint parameters to empty. It now keeps each value of the previous deploy that
it is not given, as ``idp-cli deploy --terraform`` does for a host, read from
``idp-cli-parameters.json`` (by CloudFormation name) or, in a directory written
before that record, from ``terraform.tfvars``.

Terraform is replaced by a recorder; the module zips are real.
"""

from __future__ import annotations

import io
import json
import stat
import zipfile
from pathlib import Path

import pytest

from idp_sdk import IDPClient
from idp_sdk._core import extension_terraform as ext
from idp_sdk._core import terraform_deploy as tf
from idp_sdk.exceptions import IDPConfigurationError

pytestmark = pytest.mark.unit


def _param(variable: str, *, required: bool = False, sensitive: bool = False):
    return {
        "variable": variable,
        "type": "String",
        "required": required,
        "sensitive": sensitive,
    }


MANIFEST = {
    "formatVersion": 3,
    "extension": True,
    "parameters": {
        "MainStackName": _param("main_stack_name", required=True),
        "FeatureBucket": _param("feature_bucket", required=True),
        "LogLevel": _param("log_level"),
        "CoreWorkflowsIamApiUrl": _param("core_workflows_iam_api_url"),
        "ApiToken": _param("api_token", sensitive=True),
    },
    "retainedAddresses": [],
    "statefulAddresses": [],
    "outputs": [],
}

MANAGED = {"MainStackName": "h", "FeatureBucket": "b"}


def _zip(manifest: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("idp-terraform.json", json.dumps(manifest))
        zf.writestr("main.tf", "")
    return buf.getvalue()


class _Runner:
    def __init__(self, binary: str, directory: Path):
        pass

    def init(self, upgrade: bool = False):
        pass

    def plan(self, plan_file):
        pass

    def show_plan(self, plan_file):
        return {"resource_changes": []}

    def apply_plan(self, plan_file):
        pass

    def capture(self, *args):
        return "{}"


@pytest.fixture
def module(monkeypatch):
    """``deploy_extension`` loads this manifest's zip; ``module["manifest"]``
    may be replaced between deploys to model an upgrade."""
    state = {"manifest": MANIFEST}
    monkeypatch.setattr(tf, "TerraformRunner", _Runner)
    monkeypatch.setattr(tf, "load_module_zip", lambda url, sha: _zip(state["manifest"]))
    return state


def _deploy(directory: Path, **kwargs):
    return IDPClient(region="us-west-2").terraform.deploy_extension(
        stack_name="h-feature-x",
        parameters=dict(MANAGED),
        terraform_dir=str(directory),
        module_url="https://s3.us-west-2.amazonaws.com/b/m.zip",
        module_sha256="abc",
        **kwargs,
    )


def _tfvars(directory: Path) -> dict:
    return tf.parse_tfvars((directory / "terraform.tfvars").read_text())


def test_a_parameter_given_on_install_reaches_the_module(tmp_path, module):
    _deploy(tmp_path, extra_parameters={"CoreWorkflowsIamApiUrl": "https://api"})
    assert _tfvars(tmp_path)["core_workflows_iam_api_url"] == "https://api"


def test_an_update_without_it_keeps_the_value(tmp_path, module):
    _deploy(
        tmp_path,
        extra_parameters={"CoreWorkflowsIamApiUrl": "https://api", "LogLevel": "DEBUG"},
    )
    out = _deploy(tmp_path)
    values = _tfvars(tmp_path)
    assert values["core_workflows_iam_api_url"] == "https://api"
    assert values["log_level"] == "DEBUG"
    assert out["kept"] == ["CoreWorkflowsIamApiUrl", "LogLevel"]


def test_an_update_with_a_new_value_replaces_it(tmp_path, module):
    _deploy(tmp_path, extra_parameters={"CoreWorkflowsIamApiUrl": "https://old"})
    _deploy(tmp_path, extra_parameters={"CoreWorkflowsIamApiUrl": "https://new"})
    assert _tfvars(tmp_path)["core_workflows_iam_api_url"] == "https://new"


def test_an_option_given_on_install_is_kept_when_it_is_not_given_again(
    tmp_path, module
):
    """``--log-level`` reaches the module as an optional parameter; leaving it
    off on the next deploy keeps it rather than resetting it."""
    _deploy(tmp_path, optional_parameters={"LogLevel": "WARN"})
    _deploy(tmp_path, optional_parameters={"LogLevel": None})
    assert _tfvars(tmp_path)["log_level"] == "WARN"


def test_a_parameters_value_wins_over_the_option_for_the_same_key(tmp_path, module):
    """``idp-cli deploy`` applies ``--parameters`` after its other options."""
    _deploy(
        tmp_path,
        optional_parameters={"LogLevel": "WARN"},
        extra_parameters={"LogLevel": "DEBUG"},
    )
    assert _tfvars(tmp_path)["log_level"] == "DEBUG"


def test_the_record_is_by_cloudformation_name_and_private(tmp_path, module):
    _deploy(tmp_path, extra_parameters={"ApiToken": "s3cret"})
    record = tmp_path / tf.PARAMETERS_FILE
    data = json.loads(record.read_text())
    assert data["ApiToken"] == "s3cret" and data["MainStackName"] == "h"
    assert stat.S_IMODE(record.stat().st_mode) == 0o600


def test_a_sensitive_value_is_kept_too(tmp_path, module):
    _deploy(tmp_path, extra_parameters={"ApiToken": "s3cret"})
    _deploy(tmp_path)
    assert _tfvars(tmp_path)["api_token"] == "s3cret"


def test_a_directory_from_before_the_record_keeps_its_tfvars_values(tmp_path, module):
    """A root configuration written before ``idp-cli-parameters.json`` existed
    holds its values in ``terraform.tfvars`` only."""
    _deploy(tmp_path, extra_parameters={"CoreWorkflowsIamApiUrl": "https://api"})
    (tmp_path / tf.PARAMETERS_FILE).unlink()
    _deploy(tmp_path)
    assert _tfvars(tmp_path)["core_workflows_iam_api_url"] == "https://api"


def test_a_parameter_the_new_module_drops_is_dropped(tmp_path, module):
    _deploy(tmp_path, extra_parameters={"CoreWorkflowsIamApiUrl": "https://api"})
    params = dict(MANIFEST["parameters"])
    del params["CoreWorkflowsIamApiUrl"]
    module["manifest"] = {**MANIFEST, "parameters": params}
    out = _deploy(tmp_path)
    assert "core_workflows_iam_api_url" not in _tfvars(tmp_path)
    assert "CoreWorkflowsIamApiUrl" not in out["kept"]


def test_a_parameter_new_in_the_module_takes_its_default(tmp_path, module):
    """Not written, so the module's own default applies (main.tf declares only
    the variables that have a value)."""
    _deploy(tmp_path)
    module["manifest"] = {
        **MANIFEST,
        "parameters": {**MANIFEST["parameters"], "NewSetting": _param("new_setting")},
    }
    _deploy(tmp_path)
    assert "new_setting" not in _tfvars(tmp_path)


def test_an_unreadable_record_stops_the_deploy(tmp_path, module):
    _deploy(tmp_path)
    (tmp_path / tf.PARAMETERS_FILE).write_text("[1, 2]")
    with pytest.raises(ext.ExtensionTerraformError, match="previous deploy"):
        _deploy(tmp_path)


def test_an_unreadable_tfvars_line_is_not_repeated(tmp_path, module):
    """`parse_tfvars` quotes the line it cannot read, and the line may hold a
    sensitive value; the refusal names the file instead."""
    _deploy(tmp_path, extra_parameters={"ApiToken": "s3cret-value"})
    (tmp_path / tf.PARAMETERS_FILE).unlink()
    tfvars = tmp_path / "terraform.tfvars"
    tfvars.write_text(tfvars.read_text() + 'api_token "s3cret-value"\n')
    with pytest.raises(ext.ExtensionTerraformError) as err:
        _deploy(tmp_path)
    assert "terraform.tfvars" in str(err.value)
    assert "s3cret-value" not in str(err.value)


def test_an_unknown_name_is_refused_with_the_names_the_module_takes(tmp_path, module):
    with pytest.raises(IDPConfigurationError) as err:
        _deploy(tmp_path, extra_parameters={"CoreWorkflowsIamApiURL": "x"})
    message = str(err.value)
    assert "CoreWorkflowsIamApiURL" in message
    assert "ApiToken, CoreWorkflowsIamApiUrl, LogLevel" in message
    assert not (tmp_path / "terraform.tfvars").exists()


@pytest.mark.parametrize("name", ["MainStackName", "FeatureBucket", "HostValueSource"])
def test_a_name_the_installer_sets_is_refused(tmp_path, module, name):
    with pytest.raises(IDPConfigurationError, match="installer sets"):
        _deploy(tmp_path, extra_parameters={name: "x"})
