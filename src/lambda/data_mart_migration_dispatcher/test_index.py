# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""DataMartMigrationDispatcherFunction: start the data-mart migration.

Create and Update validate ``Days`` and ``ChunkHours``, delete the SSM marker when
``ForceFresh`` asks for a clean re-migration, start the state machine with one
shared anchor time, and answer SUCCESS with the execution. Delete removes the
marker only where the custom-resource contract says the stack is really going away
(so a same-name stack created later starts clean), and never fails. Every outcome
answers CloudFormation. The AWS clients are real botocore clients behind
``Stubber``, so an operation or parameter the service models do not have fails
here.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest
from botocore.stub import ANY, Stubber

from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing

pytestmark = pytest.mark.unit

STATE_MACHINE = (
    "arn:aws:states:us-east-1:123456789012:stateMachine:IDP1-DataMartMigration"
)
MARKER = "/idp/IDP1/data-mart-rollup/migration"
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ["STATE_MACHINE_ARN"] = STATE_MACHINE
os.environ["MIGRATION_MARKER_NAME"] = MARKER

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
_spec = importlib.util.spec_from_file_location(
    "data_mart_migration_dispatcher_index", _HERE / "index.py"
)
assert _spec and _spec.loader
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

STACK_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/IDP1/guid"
EXECUTION = f"{STATE_MACHINE.replace(':stateMachine:', ':execution:')}:run-1"


@pytest.fixture
def world(monkeypatch):
    sent = []
    harness = testing.Harness(monkeypatch, "DELETE_IN_PROGRESS")

    def send(event, response, context=None):
        sent.append(
            {
                "Status": response.status,
                "Reason": response.reason,
                "Data": response.data,
            }
        )

    monkeypatch.setattr(cr, "send", send)
    started = []
    real_start = mod.sfn_client.start_execution

    def start_execution(**kwargs):
        started.append(json.loads(kwargs["input"]))
        return real_start(**kwargs)

    monkeypatch.setattr(mod.sfn_client, "start_execution", start_execution)
    sfn = Stubber(mod.sfn_client)
    ssm = Stubber(mod.ssm_client)
    with sfn, ssm:
        yield {
            "sent": sent,
            "sfn": sfn,
            "ssm": ssm,
            "started": started,
            "harness": harness,
        }
        sfn.assert_no_pending_responses()
        ssm.assert_no_pending_responses()


def _event(request, **props):
    return {
        "RequestType": request,
        "ResponseURL": "https://cloudformation-custom-resource-response.example/r",
        "StackId": STACK_ID,
        "RequestId": "req-1",
        "LogicalResourceId": "DataMartMigration",
        "ResourceProperties": {"MigrationVersion": "3", **props},
    }


def _expect_start(world):
    world["sfn"].add_response(
        "start_execution",
        {"executionArn": EXECUTION, "startDate": "2026-12-18T00:00:00Z"},
        {"stateMachineArn": STATE_MACHINE, "input": ANY},
    )


@pytest.mark.parametrize("request_type", ["Create", "Update"])
def test_the_state_machine_is_started_with_the_requested_window(world, request_type):
    _expect_start(world)

    mod.handler(_event(request_type, Days="7", ChunkHours="2"), None)

    (sent,) = world["sent"]
    assert sent["Status"] == "SUCCESS", sent["Reason"]
    assert sent["Data"]["ExecutionArn"] == EXECUTION
    (started,) = world["started"]
    assert (started["days"], started["chunk_hours"], started["version"]) == (7, 2, "3")
    assert started["anchor"]


def test_force_fresh_deletes_the_marker_first(world):
    world["ssm"].add_response("delete_parameter", {}, {"Name": MARKER})
    _expect_start(world)

    mod.handler(_event("Update", ForceFresh="true"), None)

    assert world["sent"][0]["Status"] == "SUCCESS"


@pytest.mark.parametrize(
    "props,needle",
    [
        ({"Days": "0"}, "Days must be in [1, 90]"),
        ({"Days": "91"}, "Days must be in [1, 90]"),
        ({"Days": "x"}, "Days must be an integer"),
        ({"ChunkHours": "169"}, "ChunkHours must be in [1, 168]"),
        ({"ChunkHours": "y"}, "ChunkHours must be an integer"),
    ],
)
def test_an_out_of_range_window_is_refused_before_anything_starts(world, props, needle):
    mod.handler(_event("Create", **props), None)

    (sent,) = world["sent"]
    assert sent["Status"] == "FAILED"
    assert needle in sent["Reason"]


def test_delete_removes_the_marker(world):
    world["ssm"].add_response("delete_parameter", {}, {"Name": MARKER})

    mod.handler(_event("Delete"), None)

    assert world["sent"][0]["Status"] == "SUCCESS"


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_delete_removes_the_marker_only_where_the_table_says(
    world, monkeypatch, row, adopted
):
    """A rollback or an update that removed or renamed this resource keeps the
    marker: removing it there would force a needless full rebuild later."""
    status, stack_id, kind = row
    world["harness"].status = status
    action = testing.expected_action(kind, adopted, cr.DeleteAction.KEEP)
    deletes = []
    real_delete = mod.ssm_client.delete_parameter

    def delete_parameter(**kwargs):
        deletes.append(kwargs["Name"])
        return real_delete(**kwargs)

    monkeypatch.setattr(mod.ssm_client, "delete_parameter", delete_parameter)
    if action is cr.DeleteAction.DESTROY:
        world["ssm"].add_response("delete_parameter", {}, {"Name": MARKER})
    event = dict(
        _event("Delete"),
        StackId=stack_id,
        PhysicalResourceId=cr.physical_id_with(
            "IDP1-DataMartMigration", adopted=adopted
        ),
    )

    mod.handler(event, None)

    assert world["sent"][0]["Status"] == "SUCCESS"
    # The handler swallows a marker error, so the calls are counted directly.
    assert deletes == ([MARKER] if action is cr.DeleteAction.DESTROY else [])


@pytest.mark.parametrize("code", ["ParameterNotFound", "AccessDeniedException"])
def test_delete_never_fails_on_the_marker(world, code):
    world["ssm"].add_client_error("delete_parameter", service_error_code=code)

    mod.handler(_event("Delete"), None)

    assert world["sent"][0]["Status"] == "SUCCESS"


def test_a_failed_start_answers_failed(world):
    world["sfn"].add_client_error(
        "start_execution", service_error_code="StateMachineDoesNotExist"
    )

    mod.handler(_event("Create"), None)

    (sent,) = world["sent"]
    assert sent["Status"] == "FAILED"
    assert "StateMachineDoesNotExist" in sent["Reason"]
