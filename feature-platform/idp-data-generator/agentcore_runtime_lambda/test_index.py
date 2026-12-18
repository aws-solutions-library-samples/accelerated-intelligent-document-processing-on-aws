# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""GeneratorAgentRuntime under the custom-resource contract.

Create adopts the runtime of the fixed name when it exists (the old code's failure: the
replaced resource's Delete removed the runtime its successor had adopted), and
Delete removes it only where the contract's table says the resource is really going
away, and on a rollback only a runtime this Create made.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

_HERE = Path(__file__).resolve().parent
NAME = "idp_datagen_host"
PROPS = {
    "AgentRuntimeName": NAME,
    "ContainerUri": "123456789012.dkr.ecr.us-east-1.amazonaws.com/gen@sha256:ab",
    "ExecutionRoleArn": "arn:aws:iam::123456789012:role/gen",
}


@pytest.fixture
def module(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "agentcore_runtime_index", _HERE / "index.py"
    )
    assert spec and spec.loader
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    monkeypatch.setattr(loaded.time, "sleep", lambda seconds: None)
    return loaded


def _client(monkeypatch, module, existing):
    client = MagicMock()
    page = {
        "agentRuntimes": [{"agentRuntimeName": NAME, "agentRuntimeId": "rt-old"}]
        if existing
        else []
    }
    client.get_paginator.return_value.paginate.return_value = [page]
    client.create_agent_runtime.return_value = {"agentRuntimeId": "rt-new"}
    client.get_agent_runtime.return_value = {
        "status": "READY",
        "agentRuntimeArn": "arn:rt",
    }
    monkeypatch.setattr(module, "_control_client", lambda: client)
    return client


@pytest.mark.parametrize("existing", [True, False], ids=["exists", "absent"])
def test_create_adopts_the_runtime_of_the_fixed_name(monkeypatch, module, existing):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    client = _client(monkeypatch, module, existing)
    response = harness.invoke(module.handler, testing.event("Create", PROPS))
    assert response.status == cr.SUCCESS
    base, record = cr.split_physical_id(response.physical_id)
    assert base == ("rt-old" if existing else "rt-new")
    assert bool(record.get("adopted")) is existing
    assert client.create_agent_runtime.called is not existing
    assert response.data["AgentRuntimeArn"] == "arn:rt"


def test_an_update_keeps_the_physical_id(monkeypatch, module):
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    _client(monkeypatch, module, True)
    pid = testing.adopted_id("rt-old")
    response = harness.invoke(
        module.handler, testing.event("Update", PROPS, physical_id=pid)
    )
    assert response.physical_id == pid


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_delete_follows_the_table(monkeypatch, module, row, adopted):
    status, stack_id, kind = row
    harness = testing.Harness(monkeypatch, status)
    client = _client(monkeypatch, module, True)
    pid = cr.physical_id_with(
        "rt-old", adopted=adopted, companion={} if adopted else {"made": True}
    )
    response = harness.invoke(
        module.handler,
        testing.event("Delete", PROPS, physical_id=pid, stack_id=stack_id),
    )
    assert response.status == cr.SUCCESS
    acted = testing.expected_action(kind, adopted) is not cr.DeleteAction.KEEP
    if acted:
        client.delete_agent_runtime.assert_called_once_with(agentRuntimeId="rt-old")
    else:
        client.delete_agent_runtime.assert_not_called()


def test_a_rollback_after_a_failed_create_does_not_delete_by_name(monkeypatch, module):
    """A failed Create has the default id and no record of making anything; the
    old code's name fallback would have deleted the runtime the old resource uses."""
    harness = testing.Harness(
        monkeypatch, "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"
    )
    client = _client(monkeypatch, module, True)
    harness.invoke(
        module.handler,
        testing.event("Delete", PROPS, physical_id="test-stack-GeneratorAgentRuntime"),
    )
    client.delete_agent_runtime.assert_not_called()


@pytest.mark.parametrize("existing", [False, True], ids=["made", "adopted"])
def test_a_create_whose_runtime_never_becomes_ready_reports_it(
    monkeypatch, module, existing
):
    """Review: a runtime the Create made and then gave up on must be removed by the
    rollback, not leaked; one it adopted must not be."""
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    client = _client(monkeypatch, module, existing)
    client.get_agent_runtime.return_value = {"status": "CREATE_FAILED"}
    response = harness.invoke(module.handler, testing.event("Create", PROPS))
    assert response.status == cr.FAILED
    base, record = cr.split_physical_id(response.physical_id)
    assert base == ("rt-old" if existing else "rt-new")

    harness.status = "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"
    client.get_agent_runtime.return_value = {
        "status": "READY",
        "agentRuntimeArn": "arn:rt",
    }
    harness.invoke(
        module.handler, testing.event("Delete", PROPS, physical_id=response.physical_id)
    )
    if existing:
        client.delete_agent_runtime.assert_not_called()
    else:
        client.delete_agent_runtime.assert_called_once_with(agentRuntimeId="rt-new")
