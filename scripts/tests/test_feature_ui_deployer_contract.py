# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every feature's ``RegisterFeatureResource`` handler under the custom-resource contract.

The seven ui-deployers share one shape, so one suite drives all of them through
their real ``lambda_handler``. In the code before the contract, a feature's Delete
unregistered the feature (and removed its preset, which for pii-anonymizer switches
redaction off) after a replacement had just registered it. Here:

* Create copies the bundle and registers again every time, re-applying the preset
  where there is one (it carries the feature's hooks); a Create while the feature's
  own stack is updating is adopted.
* Delete unregisters only where the contract's table says so, and every unregister
  names the feature version, so the host can ignore a stale one.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
FEATURES = (
    "confbench-testset",
    "decision-model-decider",
    "feature-template",
    "idp-data-generator",
    "pii-anonymizer",
    "sample-feature",
    "sample-health-insurance-review",
)
#: Each feature's teardown on a real deletion, in order: what its Delete did before
#: the contract (as the code before it did), now only in the rows that destroy.
TEARDOWN = {
    "confbench-testset": ["unregisterFeature", "removeFeatureConfigPreset"],
    "decision-model-decider": ["unregisterFeature", "removeFeatureConfigPreset"],
    "feature-template": ["unregisterFeature"],
    "idp-data-generator": ["unregisterFeature"],
    "pii-anonymizer": [
        "unregisterFeature",
        "unregisterFeatureHooks",
        "removeFeatureConfigPreset",
    ],
    "sample-feature": ["unregisterFeature"],
    "sample-health-insurance-review": [
        "unregisterFeature",
        "unregisterFeatureHooks",
        "removeFeatureConfigPreset",
    ],
}
ENV = {
    "FEATURE_DISPLAY_NAME": "Feature",
    "FEATURE_VERSION": "1.2.3",
    "MAIN_STACK_NAME": "host",
    "WEBUI_BUCKET": "webui",
    "FEATURE_BUCKET": "artifacts",
    "FEATURE_ARTIFACT_PREFIX": "idp/extensions/x",
    "REGISTER_FEATURE_FUNCTION_ARN": "arn:aws:lambda:us-east-1:123456789012:function:Register",
    "REGISTER_FEATURE_HOOKS_FUNCTION_ARN": "arn:aws:lambda:us-east-1:123456789012:function:Hooks",
    "APPLY_FEATURE_CONFIG_PRESET_FUNCTION_ARN": "arn:aws:lambda:us-east-1:123456789012:function:Preset",
    "AWS_DEFAULT_REGION": "us-east-1",
    "AWS_REGION": "us-east-1",
}
EVENT_URL = "https://cloudformation-custom-resource-response-useast1.s3.amazonaws.com/x"


class _S3:
    def __init__(self):
        self.copies: list = []
        self.deletes: list = []

    def copy_object(self, **kwargs):
        self.copies.append(kwargs)

    def delete_object(self, **kwargs):
        self.deletes.append(kwargs)


class _Lambda:
    def __init__(self):
        self.calls: list = []

    def invoke(self, FunctionName, InvocationType, Payload):
        self.calls.append(json.loads(Payload))
        return {"Payload": io.BytesIO(b"{}")}


class _Sts:
    def get_caller_identity(self):
        return {"Arn": "arn:aws:sts::123456789012:assumed-role/cfn/x"}


def _load(feature: str, monkeypatch):
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("FEATURE_ID", feature)
    directory = REPO / "feature-platform" / feature / "ui-deployer"
    sys.path.insert(0, str(directory))
    try:
        spec = importlib.util.spec_from_file_location(
            f"ui_deployer_{feature.replace('-', '_')}", directory / "handler.py"
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(directory))
    s3, lam = _S3(), _Lambda()
    monkeypatch.setattr(module, "_s3", s3)
    monkeypatch.setattr(module, "_lambda", lam)
    monkeypatch.setattr(module.boto3, "client", lambda name, **_k: _Sts())
    applied: list = []
    if hasattr(module, "_apply_config_preset"):
        monkeypatch.setattr(
            module, "_apply_config_preset", lambda: applied.append(True)
        )
    return module, s3, lam, applied


def _event(request_type, feature, **kwargs):
    event = testing.event(request_type, logical_id="RegisterFeatureResource", **kwargs)
    event["ResponseURL"] = EVENT_URL
    return event


@pytest.mark.parametrize("feature", FEATURES)
@pytest.mark.parametrize(
    "status,adopted",
    [("UPDATE_IN_PROGRESS", True), ("CREATE_IN_PROGRESS", False)],
    ids=["during-an-update", "new-stack"],
)
def test_create_registers_every_time_and_adopts_during_an_update(
    monkeypatch, feature, status, adopted
):
    module, s3, lam, applied = _load(feature, monkeypatch)
    harness = testing.Harness(monkeypatch, status)
    response = harness.invoke(module.lambda_handler, _event("Create", feature))
    assert response.status == cr.SUCCESS
    base, record = cr.split_physical_id(response.physical_id)
    assert base == f"{feature}-RegisterFeatureResource"
    assert bool(record.get("adopted")) is adopted
    assert [c["info"]["fieldName"] for c in lam.calls] == ["registerFeature"]
    assert (
        s3.copies and s3.copies[0]["Key"] == f"features/{feature}/v1.2.3/ui-bundle.js"
    )
    assert applied == ([True] if hasattr(module, "_apply_config_preset") else [])


@pytest.mark.parametrize("feature", FEATURES)
@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_delete_follows_the_table(monkeypatch, feature, row, adopted):
    status, stack_id, kind = row
    module, s3, lam, _applied = _load(feature, monkeypatch)
    harness = testing.Harness(monkeypatch, status)
    pid = cr.physical_id_with(f"{feature}-RegisterFeatureResource", adopted=adopted)
    response = harness.invoke(
        module.lambda_handler,
        _event("Delete", feature, physical_id=pid, stack_id=stack_id),
    )
    assert response.status == cr.SUCCESS
    acted = testing.expected_action(kind, adopted) is not cr.DeleteAction.KEEP
    fields = [c["info"]["fieldName"] for c in lam.calls]
    if not acted:
        assert fields == [] and s3.deletes == [], (kind, adopted)
        return
    assert fields == TEARDOWN[feature], (feature, fields)
    for call in lam.calls:
        assert call["arguments"] == {"featureId": feature, "featureVersion": "1.2.3"}
    assert s3.deletes == [
        {"Bucket": "webui", "Key": f"features/{feature}/v1.2.3/ui-bundle.js"}
    ]


@pytest.mark.parametrize(
    "feature", ("pii-anonymizer", "sample-health-insurance-review")
)
def test_the_rollback_of_an_upgrade_keeps_redaction_on(monkeypatch, feature):
    """The highest-impact row: an adopted feature's rollback Delete must not remove
    the preset that carries the redaction or claim-status hook."""
    module, _s3, lam, _applied = _load(feature, monkeypatch)
    harness = testing.Harness(
        monkeypatch, "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"
    )
    harness.invoke(
        module.lambda_handler,
        _event(
            "Delete",
            feature,
            physical_id=testing.adopted_id(f"{feature}-RegisterFeatureResource"),
        ),
    )
    assert lam.calls == []


@pytest.mark.parametrize("feature", FEATURES)
@pytest.mark.parametrize(
    "new_name", ["RegisterFeatureResourceG2", "FeatureRegistration"]
)
def test_a_rename_to_any_name_keeps_the_registration(monkeypatch, feature, new_name):
    """The physical id names the feature, not the logical id, so the renamed resource
    holds the same id whatever it is called, and the old one's cleanup Delete is read
    as a rename: nothing is unregistered and the bundle stays."""
    module, s3, lam, _applied = _load(feature, monkeypatch)
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    created = harness.invoke(
        module.lambda_handler,
        dict(_event("Create", feature), LogicalResourceId=new_name),
    )
    lam.calls.clear()
    harness.status = "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS"
    harness.resources = [
        testing.resource(
            "RegisterFeatureResource",
            "AWS::CloudFormation::CustomResource",
            "DELETE_IN_PROGRESS",
            physical_id=f"{feature}-RegisterFeatureResource",
        ),
        testing.resource(
            new_name,
            "AWS::CloudFormation::CustomResource",
            physical_id=created.physical_id,
        ),
    ]
    harness.invoke(
        module.lambda_handler,
        _event("Delete", feature, physical_id=f"{feature}-RegisterFeatureResource"),
    )
    assert lam.calls == [] and s3.deletes == []
