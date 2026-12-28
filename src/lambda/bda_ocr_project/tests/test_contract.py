# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""BDAOCRProject under the custom-resource contract.

Create adopts the fixed-name project that already exists (the old code's failure: the
old Delete and the new Create name the same project), and Delete removes it only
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
NAME = "test-stack_OCR_StdOutput"
ARN = "arn:aws:bedrock:us-east-1:111122223333:data-automation-project/p"


@pytest.fixture
def index():
    sys.path.insert(0, str(_HERE))
    try:
        spec = importlib.util.spec_from_file_location(
            "bda_ocr_project_index", _HERE / "index.py"
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(_HERE))
    return module


class _Conflict(Exception):
    pass


def _client(existing):
    client = MagicMock()
    client.get_paginator.side_effect = Exception("no paginator")
    client.exceptions.ConflictException = _Conflict
    client.list_data_automation_projects.return_value = {
        "projects": [{"projectName": NAME, "projectArn": ARN}] if existing else []
    }
    client.create_data_automation_project.return_value = {"projectArn": ARN}
    client.get_data_automation_project.return_value = {
        "project": {
            "status": "COMPLETED",
            "overrideConfiguration": {
                "modalityRouting": {"jpeg": "DOCUMENT", "png": "DOCUMENT"}
            },
        }
    }
    return client


PROPS = {"StackName": "test-stack"}


@pytest.mark.parametrize("existing", [True, False], ids=["exists", "absent"])
def test_create_adopts_an_existing_project_and_creates_a_missing_one(
    monkeypatch, index, existing
):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    client = _client(existing)
    with patch.object(index.boto3, "client", return_value=client):
        response = harness.invoke(index.handler, testing.event("Create", PROPS))
    assert response.status == cr.SUCCESS
    assert response.data["ProjectArn"] == ARN
    base, record = cr.split_physical_id(response.physical_id)
    assert base == f"bda-ocr-project/{NAME}"
    assert bool(record.get("adopted")) is existing
    assert client.create_data_automation_project.called is not existing


def test_an_update_keeps_the_physical_id_and_its_adoption(monkeypatch, index):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    pid = testing.adopted_id(f"bda-ocr-project/{NAME}")
    with patch.object(index.boto3, "client", return_value=_client(True)):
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
    pid = cr.physical_id_with(f"bda-ocr-project/{NAME}", adopted=adopted)
    with patch.object(index.boto3, "client", return_value=client):
        response = harness.invoke(
            index.handler,
            testing.event("Delete", PROPS, physical_id=pid, stack_id=stack_id),
        )
    assert response.status == cr.SUCCESS
    deleted = client.delete_data_automation_project.called
    expected = testing.expected_action(kind, adopted) is not cr.DeleteAction.KEEP
    assert deleted is expected, (kind, adopted)
    if deleted:
        client.delete_data_automation_project.assert_called_once_with(projectArn=ARN)


def test_the_rollback_delete_of_an_adopted_project_keeps_it(monkeypatch, index):
    """The rolled-back resource's BDA_OCR_PROJECT_ARN still names this project."""
    harness = testing.Harness(
        monkeypatch, "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"
    )
    client = _client(True)
    with patch.object(index.boto3, "client", return_value=client):
        harness.invoke(
            index.handler,
            testing.event(
                "Delete",
                PROPS,
                physical_id=testing.adopted_id(f"bda-ocr-project/{NAME}"),
            ),
        )
    client.delete_data_automation_project.assert_not_called()
