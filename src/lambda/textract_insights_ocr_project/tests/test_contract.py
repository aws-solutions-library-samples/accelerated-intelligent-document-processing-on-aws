# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""TextractInsightsOCRProject under the custom-resource contract.

Create adopts the fixed-name project that already exists, and Delete removes it only
where the contract's table says the resource is really going away.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

_HERE = Path(__file__).resolve().parents[1]
NAME = "test-stack-ocr"
ARN = "arn:aws:textract:us-east-1:123456789012:project/9feca0fb6bc1"
PROPS = {"StackName": "test-stack"}


@pytest.fixture
def index():
    sys.path.insert(0, str(_HERE))
    try:
        spec = importlib.util.spec_from_file_location(
            "textract_insights_ocr_project_index", _HERE / "index.py"
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(_HERE))
    return module


def _client(existing):
    client = MagicMock()
    client.list_projects.return_value = {
        "Projects": [{"ProjectName": NAME, "ProjectArn": ARN}] if existing else []
    }
    client.create_project.return_value = {"ProjectArn": ARN, "Status": "COMPLETED"}
    return client


@pytest.mark.parametrize("existing", [True, False], ids=["exists", "absent"])
def test_create_adopts_an_existing_project_and_creates_a_missing_one(
    monkeypatch, index, existing
):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    client = _client(existing)
    with patch.object(index, "_client", return_value=client):
        response = harness.invoke(index.handler, testing.event("Create", PROPS))
    assert response.status == cr.SUCCESS and response.data["ProjectArn"] == ARN
    base, record = cr.split_physical_id(response.physical_id)
    assert base == f"textract-insights-ocr-project/{NAME}"
    assert bool(record.get("adopted")) is existing
    assert client.create_project.called is not existing


def test_an_update_keeps_an_adopted_physical_id(monkeypatch, index):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    pid = testing.adopted_id(f"textract-insights-ocr-project/{NAME}")
    with patch.object(index, "_client", return_value=_client(True)):
        response = harness.invoke(
            index.handler, testing.event("Update", PROPS, physical_id=pid)
        )
    assert response.physical_id == pid


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_delete_follows_the_table(monkeypatch, index, row, adopted):
    status, stack_id, kind = row
    harness = testing.Harness(monkeypatch, status)
    client = _client(True)
    pid = cr.physical_id_with(f"textract-insights-ocr-project/{NAME}", adopted=adopted)
    with patch.object(index, "_client", return_value=client):
        response = harness.invoke(
            index.handler,
            testing.event("Delete", PROPS, physical_id=pid, stack_id=stack_id),
        )
    assert response.status == cr.SUCCESS
    expected = testing.expected_action(kind, adopted) is not cr.DeleteAction.KEEP
    assert client.delete_project.called is expected, (kind, adopted)
    if expected:
        client.delete_project.assert_called_once_with(ProjectArn=ARN)
