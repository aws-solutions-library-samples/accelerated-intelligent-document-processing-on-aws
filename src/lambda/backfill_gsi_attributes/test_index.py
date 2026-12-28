# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""BackfillTriggerFunction (``BackfillCustomResource``) under the custom-resource
contract.

A Create at a ``BackfillVersion`` that already has a succeeded or running execution
adopts it instead of scanning and rewriting the whole table again; a changed
version starts the run; nothing fails the stack; no Delete does anything.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

_HERE = Path(__file__).resolve().parent
TABLE = "tracking"
MACHINE = "arn:aws:states:us-east-1:123456789012:stateMachine:backfill"


class _Sfn:
    def __init__(self):
        self.executions = []
        self.started = []
        self.list_error = None

    def get_paginator(self, name):
        assert name == "list_executions"
        sfn = self

        class _Pages:
            def paginate(self, stateMachineArn):  # noqa: N803 - the API's name
                assert stateMachineArn == MACHINE
                if sfn.list_error:
                    raise sfn.list_error
                return [{"executions": list(sfn.executions)}]

        return _Pages()

    def start_execution(self, stateMachineArn, name, input):  # noqa: A002, N803
        self.started.append(name)
        return {"executionArn": f"{MACHINE}:{name}"}


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws():
        table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        table.put_item(Item={"PK": "doc#a", "SK": "none"})
        sys.path.insert(0, str(_HERE))
        try:
            spec = importlib.util.spec_from_file_location(
                "backfill_trigger_index", _HERE / "index.py"
            )
            assert spec and spec.loader
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        finally:
            sys.path.remove(str(_HERE))
        sfn = _Sfn()
        real_client = module.boto3.client

        def client(name, *args, **kwargs):
            return (
                sfn if name == "stepfunctions" else real_client(name, *args, **kwargs)
            )

        monkeypatch.setattr(module.boto3, "client", client)
        yield module, sfn, table


def _props(version="4.0"):
    return {
        "TrackingTableName": TABLE,
        "BackfillStateMachineArn": MACHINE,
        "TotalSegments": "10",
        "BackfillVersion": version,
    }


@pytest.mark.parametrize("status", ["SUCCEEDED", "RUNNING"])
def test_a_create_at_a_version_that_already_ran_adopts_it(monkeypatch, world, status):
    module, sfn, _table = world
    sfn.executions = [
        {"name": "backfill-v3_0-1", "status": "SUCCEEDED"},
        {"name": "backfill-v4_0-2", "status": status},
    ]
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    response = harness.invoke(module.handler, testing.event("Create", _props()))
    assert response.status == cr.SUCCESS
    assert response.data["BackfillStatus"] == "ALREADY_DONE"
    assert response.data["ExecutionName"] == "backfill-v4_0-2"
    assert cr.split_physical_id(response.physical_id)[1] == {"adopted": True}
    assert sfn.started == []


@pytest.mark.parametrize(
    "executions",
    [
        [],
        [{"name": "backfill-v4_0-2", "status": "FAILED"}],
        # Started by a release that did not put the version in the name.
        [{"name": "backfill-1700000000", "status": "SUCCEEDED"}],
        [{"name": "backfill-v3_0-1", "status": "SUCCEEDED"}],
    ],
    ids=["none", "failed", "unversioned", "other-version"],
)
def test_a_create_without_a_finished_run_at_its_version_starts_one(
    monkeypatch, world, executions
):
    module, sfn, _table = world
    sfn.executions = executions
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    response = harness.invoke(module.handler, testing.event("Create", _props()))
    assert response.data["BackfillStatus"] == "STARTED"
    assert len(sfn.started) == 1 and sfn.started[0].startswith("backfill-v4_0-")
    assert not cr.split_physical_id(response.physical_id)[1]


def test_an_unreadable_history_still_runs_the_backfill(monkeypatch, world):
    module, sfn, _table = world
    sfn.list_error = RuntimeError("AccessDenied")
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    response = harness.invoke(module.handler, testing.event("Create", _props()))
    assert response.data["BackfillStatus"] == "STARTED"


def test_an_update_with_a_new_version_starts_without_reading_history(
    monkeypatch, world
):
    module, sfn, _table = world
    sfn.list_error = AssertionError("an Update must not consult the history")
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    response = harness.invoke(
        module.handler,
        testing.event(
            "Update", _props("4.0"), physical_id="p", old_properties=_props("3.0")
        ),
    )
    assert response.data["BackfillStatus"] == "STARTED"
    assert response.physical_id == "p"


def test_an_error_never_fails_the_stack(monkeypatch, world):
    module, _sfn, _table = world
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    props = dict(_props(), TrackingTableName="missing")
    response = harness.invoke(
        module.handler,
        testing.event("Update", props, physical_id="p", old_properties={}),
    )
    assert response.status == cr.SUCCESS
    assert response.data["BackfillStatus"] == "ERROR"


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_a_delete_does_nothing_in_any_row(monkeypatch, world, row, adopted):
    status, stack_id, _kind = row
    module, sfn, table = world
    sfn.list_error = AssertionError("a Delete must not consult the history")
    harness = testing.Harness(monkeypatch, status)
    response = harness.invoke(
        module.handler,
        testing.event(
            "Delete",
            _props(),
            physical_id=cr.physical_id_with("test-stack-Resource", adopted=adopted),
            stack_id=stack_id,
        ),
    )
    assert response.status == cr.SUCCESS
    assert sfn.started == []
    assert table.get_item(Key={"PK": "doc#a", "SK": "none"})["Item"] == {
        "PK": "doc#a",
        "SK": "none",
    }
