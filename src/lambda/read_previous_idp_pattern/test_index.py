# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""ReadPreviousIDPPatternFunction under the custom-resource contract.

Create and Update answer the stored IDPPattern (empty when there is none), never
fail, and no Delete touches the settings.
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
        sys.path.insert(0, str(_HERE))
        try:
            spec = importlib.util.spec_from_file_location(
                "read_previous_idp_pattern_index", _HERE / "index.py"
            )
            assert spec and spec.loader
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        finally:
            sys.path.remove(str(_HERE))
        yield module, ssm


@pytest.mark.parametrize("request_type", ["Create", "Update"])
def test_the_stored_pattern_is_answered(monkeypatch, world, request_type):
    module, ssm = world
    ssm.put_parameter(
        Name=NAME, Value=json.dumps({"IDPPattern": "Pattern1"}), Type="String"
    )
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    response = harness.invoke(
        module.handler,
        testing.event(
            request_type,
            {"SettingsParameterName": NAME},
            physical_id=None if request_type == "Create" else "p",
        ),
    )
    assert response.status == cr.SUCCESS
    assert response.data == {"IDPPattern": "Pattern1"}


def test_a_new_stack_answers_an_empty_pattern(monkeypatch, world):
    module, _ssm = world
    harness = testing.Harness(monkeypatch, "CREATE_IN_PROGRESS")
    response = harness.invoke(
        module.handler, testing.event("Create", {"SettingsParameterName": NAME})
    )
    assert response.status == cr.SUCCESS
    assert response.data == {"IDPPattern": ""}
    assert response.physical_id == "test-stack-Resource"


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_a_delete_does_nothing_in_any_row(monkeypatch, world, row, adopted):
    status, stack_id, _kind = row
    module, ssm = world
    ssm.put_parameter(
        Name=NAME, Value=json.dumps({"IDPPattern": "Unified"}), Type="String"
    )
    harness = testing.Harness(monkeypatch, status)
    response = harness.invoke(
        module.handler,
        testing.event(
            "Delete",
            {"SettingsParameterName": NAME},
            physical_id=cr.physical_id_with("test-stack-Resource", adopted=adopted),
            stack_id=stack_id,
        ),
    )
    assert response.status == cr.SUCCESS
    assert ssm.get_parameter(Name=NAME)["Parameter"]["Value"] == json.dumps(
        {"IDPPattern": "Unified"}
    )
    assert harness.status_reads == 0
