# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""UpdateSettingsFunction under the custom-resource contract.

Create and Update merge the pairs into the existing settings JSON (an existing
parameter is adopted, never reset), and no Delete changes it.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

_HERE = Path(__file__).resolve().parent
NAME = "/IDP1/Settings"


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws():
        ssm = boto3.client("ssm", region_name="us-east-1")
        ssm.put_parameter(
            Name=NAME,
            Value=json.dumps({"Keep": "me", "IDPPattern": "Pattern1"}),
            Type="String",
        )
        sys.path.insert(0, str(_HERE))
        try:
            spec = importlib.util.spec_from_file_location(
                "update_settings_index", _HERE / "index.py"
            )
            assert spec and spec.loader
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        finally:
            sys.path.remove(str(_HERE))
        yield module, ssm


def _settings(ssm):
    return json.loads(ssm.get_parameter(Name=NAME)["Parameter"]["Value"])


def _props(**pairs):
    return {"SettingsName": NAME, "SettingsKeyValuePairs": pairs}


@pytest.mark.parametrize("request_type", ["Create", "Update"])
def test_the_pairs_are_merged_into_the_existing_settings(
    monkeypatch, world, request_type
):
    module, ssm = world
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    response = harness.invoke(
        module.handler,
        testing.event(
            request_type,
            _props(IDPPattern="Unified"),
            physical_id=None if request_type == "Create" else "p",
        ),
    )
    assert response.status == cr.SUCCESS
    assert _settings(ssm) == {"Keep": "me", "IDPPattern": "Unified"}


def test_a_missing_parameter_answers_failed(monkeypatch, world):
    module, _ssm = world
    harness = testing.Harness(monkeypatch, "CREATE_IN_PROGRESS")
    response = harness.invoke(
        module.handler,
        testing.event("Create", {"SettingsName": "/nope", "SettingsKeyValuePairs": {}}),
    )
    assert response.status == cr.FAILED
    assert "Exception thrown:" in response.reason


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_a_delete_changes_nothing_in_any_row(monkeypatch, world, row, adopted):
    status, stack_id, _kind = row
    module, ssm = world
    harness = testing.Harness(monkeypatch, status)
    before = _settings(ssm)
    response = harness.invoke(
        module.handler,
        testing.event(
            "Delete",
            _props(IDPPattern="Unified"),
            physical_id=cr.physical_id_with("test-stack-Resource", adopted=adopted),
            stack_id=stack_id,
        ),
    )
    assert response.status == cr.SUCCESS
    assert _settings(ssm) == before
    assert harness.status_reads == 0
