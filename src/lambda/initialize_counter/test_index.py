# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""InitializeConcurrencyTableLambda under the custom-resource contract.

Create adopts an existing ``workflow_counter`` with its count instead of failing on
it, and Delete removes the counter only where the contract's table says the resource
is really going away.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

_HERE = Path(__file__).resolve().parent
TABLE = "concurrency-table"


@pytest.fixture
def table(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("CONCURRENCY_TABLE", TABLE)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        created = ddb.create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "counter_id", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "counter_id", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        sys.path.insert(0, str(_HERE))
        try:
            spec = importlib.util.spec_from_file_location(
                "initialize_counter_index", _HERE / "index.py"
            )
            assert spec and spec.loader
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        finally:
            sys.path.remove(str(_HERE))
        yield module, created


def _count(table):
    item = table.get_item(Key={"counter_id": "workflow_counter"}).get("Item")
    return None if item is None else int(item["active_count"])


def test_create_puts_the_counter_at_zero(monkeypatch, table):
    module, ddb = table
    harness = testing.Harness(monkeypatch, "CREATE_IN_PROGRESS")
    response = harness.invoke(module.handler, testing.event("Create"))
    assert response.status == cr.SUCCESS
    assert _count(ddb) == 0
    assert not cr.split_physical_id(response.physical_id)[1].get("adopted")


def test_create_adopts_an_existing_counter_without_resetting_it(monkeypatch, table):
    """The old code failed this Create (ConditionalCheckFailed): an upgrade that
    gives the resource a new logical id would have rolled back."""
    module, ddb = table
    ddb.put_item(Item={"counter_id": "workflow_counter", "active_count": 7})
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    response = harness.invoke(module.handler, testing.event("Create"))
    assert response.status == cr.SUCCESS
    assert _count(ddb) == 7
    assert cr.split_physical_id(response.physical_id)[1] == {"adopted": True}


def test_update_leaves_the_count_alone(monkeypatch, table):
    module, ddb = table
    ddb.put_item(Item={"counter_id": "workflow_counter", "active_count": 3})
    harness = testing.Harness(monkeypatch, "UPDATE_IN_PROGRESS")
    response = harness.invoke(
        module.handler, testing.event("Update", physical_id="p", old_properties={})
    )
    assert response.status == cr.SUCCESS and response.physical_id == "p"
    assert _count(ddb) == 3


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_delete_follows_the_table(monkeypatch, table, row, adopted):
    status, stack_id, kind = row
    module, ddb = table
    ddb.put_item(Item={"counter_id": "workflow_counter", "active_count": 2})
    harness = testing.Harness(monkeypatch, status)
    pid = cr.physical_id_with("test-stack-Resource", adopted=adopted)
    response = harness.invoke(
        module.handler, testing.event("Delete", physical_id=pid, stack_id=stack_id)
    )
    assert response.status == cr.SUCCESS
    action = testing.expected_action(kind, adopted, cr.DeleteAction.KEEP)
    removed = action is not cr.DeleteAction.KEEP
    assert _count(ddb) == (None if removed else 2), (kind, adopted, action)


def test_the_cleanup_delete_of_a_renamed_resource_keeps_the_live_counter(
    monkeypatch, table
):
    """The audit's DESTRUCTIVE finding: a Delete in UPDATE_COMPLETE_CLEANUP_IN_PROGRESS
    used to delete the counter the queue processor and the tracker depend on."""
    module, ddb = table
    ddb.put_item(Item={"counter_id": "workflow_counter", "active_count": 4})
    harness = testing.Harness(monkeypatch, "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS")
    harness.invoke(module.handler, testing.event("Delete", physical_id="old"))
    assert _count(ddb) == 4


def test_a_create_that_cannot_write_answers_failed(monkeypatch, table):
    module, _ddb = table
    harness = testing.Harness(monkeypatch, "CREATE_IN_PROGRESS")
    monkeypatch.setattr(
        module,
        "concurrency_table",
        boto3.resource("dynamodb", region_name="us-east-1").Table("missing-table"),
    )
    response = harness.invoke(module.handler, testing.event("Create"))
    assert response.status == cr.FAILED
    assert "ResourceNotFound" in response.reason or "missing" in response.reason
    assert os.environ["CONCURRENCY_TABLE"] == TABLE
