# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The custom resource that records the stack-created MCP client in the credential
registry (``src/lambda/mcp_default_credential``)."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

HANDLER = Path(__file__).resolve().parent / "index.py"
PID = "stack-client|mcp-default-credential"


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="creds",
            KeySchema=[{"AttributeName": "clientId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "clientId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        spec = importlib.util.spec_from_file_location("mcp_default_index", HANDLER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        harness = testing.Harness(monkeypatch, "CREATE_IN_PROGRESS")
        yield SimpleNamespace(module=module, table=table, harness=harness)


def props(mode="Off", source="Manual"):
    return {
        "TableName": "creds",
        "ClientId": "stack-client",
        "SecretArn": "arn:aws:secretsmanager:us-east-1:111122223333:secret:x",
        "TenantIsolationMode": mode,
        "TenantGrantSource": source,
    }


def event(kind, mode="Off", physical_id=None, stack_id=testing.STACK_ID):
    if physical_id is None and kind != "Create":
        physical_id = PID
    return testing.event(kind, props(mode), physical_id=physical_id, stack_id=stack_id)


def row(world):
    return world.table.get_item(Key={"clientId": "stack-client"}).get("Item")


def call(world, e, status=None):
    if status is not None:
        world.harness.status = status
    return world.harness.invoke(world.module.handler, e)


def test_create_registers_the_client_enabled_when_isolation_is_off(world):
    response = call(world, event("Create"))
    assert (response.status, response.physical_id) == ("SUCCESS", PID)
    assert row(world)["enabled"] is True and row(world)["role"] == "Author"


def test_create_under_strict_registers_it_disabled(world):
    call(world, event("Create", mode="Strict"))
    assert row(world)["enabled"] is False


def test_create_adopts_an_existing_row_as_it_is(world):
    """An Admin may have narrowed or disabled it; a Create in an upgrade must not undo
    that, and records the adoption so its rollback Delete keeps the row."""
    call(world, event("Create"))
    world.table.update_item(
        Key={"clientId": "stack-client"},
        UpdateExpression="SET enabled = :f",
        ExpressionAttributeValues={":f": False},
    )
    response = call(world, event("Create"), "UPDATE_IN_PROGRESS")
    assert response.physical_id == testing.adopted_id(PID)
    assert row(world)["enabled"] is False


def test_delete_on_a_stack_delete_removes_the_row(world):
    call(world, event("Create"))
    response = call(world, event("Delete"), "DELETE_IN_PROGRESS")
    assert row(world) is None and response.status == "SUCCESS"


@pytest.mark.parametrize("r", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_delete_follows_the_table(world, r, adopted):
    status, stack_id, kind = r
    call(world, event("Create"))
    pid = cr.physical_id_with(PID, adopted=adopted)
    response = call(world, event("Delete", physical_id=pid, stack_id=stack_id), status)
    assert response.status == "SUCCESS"
    removed = testing.expected_action(kind, adopted) is not cr.DeleteAction.KEEP
    assert (row(world) is None) is removed, (kind, adopted)


def test_the_rollback_delete_of_an_adopted_row_keeps_it(world):
    """What the old code did: its Delete removed the row the new Create
    had kept, losing the Admin's narrowing of the client."""
    call(world, event("Create"))
    call(
        world,
        event("Delete", physical_id=testing.adopted_id(PID)),
        "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS",
    )
    assert row(world) is not None


def test_a_failed_registration_fails_the_stack_operation(world, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("AccessDenied")

    monkeypatch.setattr(world.module.mcp_credentials, "register_stack_default", boom)
    response = call(world, event("Create"))
    assert response.status == "FAILED" and "AccessDenied" in response.reason


def test_an_isolation_mode_that_reached_nowhere_registers_it_disabled(
    world, monkeypatch
):
    monkeypatch.delenv("TENANT_ISOLATION_MODE", raising=False)
    e = event("Create")
    del e["ResourceProperties"]["TenantIsolationMode"]
    call(world, e)
    assert row(world)["enabled"] is False


def test_the_function_environment_is_used_when_the_property_is_absent(
    world, monkeypatch
):
    monkeypatch.setenv("TENANT_ISOLATION_MODE", "Off")
    e = event("Create")
    del e["ResourceProperties"]["TenantIsolationMode"]
    call(world, e)
    assert row(world)["enabled"] is True


def test_a_failed_row_removal_still_lets_the_delete_finish(world, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("table gone")

    monkeypatch.setattr(world.module.mcp_credentials, "remove_stack_default", boom)
    response = call(world, event("Delete"), "DELETE_IN_PROGRESS")
    assert (response.status, response.physical_id) == ("SUCCESS", PID)
    assert "table gone" in response.reason


def test_the_delete_removes_the_row_its_physical_id_names(world):
    """the row is the one this resource registered, not whatever client its
    properties name by the time the Delete arrives."""
    call(world, event("Create"))
    e = event("Delete")
    e["ResourceProperties"]["ClientId"] = "another-client"
    call(world, e, "DELETE_IN_PROGRESS")
    assert row(world) is None


def test_an_update_to_another_client_is_a_replacement(world):
    call(world, event("Create"))
    e = event("Update")
    e["ResourceProperties"]["ClientId"] = "another-client"
    e["OldResourceProperties"] = props()
    response = call(world, e, "UPDATE_IN_PROGRESS")
    assert response.physical_id == "another-client|mcp-default-credential"
    # The update's cleanup Delete of the old id removes the previous client's row.
    world.harness.resources = [
        testing.resource(
            "Resource",
            "Custom::Test",
            physical_id="another-client|mcp-default-credential",
        )
    ]
    call(world, event("Delete"), "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS")
    assert row(world) is None


def test_an_update_to_a_client_whose_row_exists_adopts_it(world):
    """A rollback of that Update then keeps the row, which predates it."""
    call(world, event("Create"))
    world.table.put_item(Item={"clientId": "another-client", "kind": "stack-default"})
    e = event("Update")
    e["ResourceProperties"]["ClientId"] = "another-client"
    e["OldResourceProperties"] = props()
    response = call(world, e, "UPDATE_IN_PROGRESS")
    base, record = cr.split_physical_id(response.physical_id)
    assert base == "another-client|mcp-default-credential" and record == {
        "adopted": True
    }
    call(
        world,
        event("Delete", physical_id=response.physical_id),
        "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS",
    )
    assert world.table.get_item(Key={"clientId": "another-client"}).get("Item")
