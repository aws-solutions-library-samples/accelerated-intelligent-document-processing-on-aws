# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The step function's wait_document wiring: an event registers a waiter for the
case's identifier, and the live check's workflow validates and compiles."""

import importlib.util
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

HANDLER = Path(__file__).resolve().parents[1] / "index.py"


def _table(resource, name):
    resource.create_table(
        TableName=name,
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


@pytest.fixture
def module(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    for name, value in {
        "CASES_TABLE": "cases",
        "WORKFLOWS_TABLE": "workflows",
        "POLICIES_TABLE": "policies",
        "DMN_ENGINE_FUNCTION": "engine",
        "STATE_MACHINE_ARN_PREFIX": "arn:aws:states:us-east-1:111122223333:stateMachine:idp-wf-",
    }.items():
        monkeypatch.setenv(name, value)
    with mock_aws():
        resource = boto3.resource("dynamodb")
        for name in ("cases", "workflows", "policies"):
            _table(resource, name)
        spec = importlib.util.spec_from_file_location(
            "workflow_steps_wd_index", HANDLER
        )
        loaded = importlib.util.module_from_spec(spec)
        sys.modules["workflow_steps_wd_index"] = loaded
        spec.loader.exec_module(loaded)
        yield loaded


def test_a_wait_document_event_registers_a_waiter(module):
    case, _ = module._RUNNER.cases.start_case(
        workflow={"id": "wf", "revision": 1},
        rule_set=None,
        inputs={},
        identifiers={"claim_number": "CLM-1"},
        started_by={"kind": "user", "id": "u"},
    )
    out = module.handler(
        {
            "caseId": case["caseId"],
            "stepId": "wait",
            "previousStepId": "",
            "kind": "wait_document",
            "step": {
                "id": "wait",
                "type": "wait_document",
                "correlateBy": "claim_number",
            },
            "args": {"taskToken": "token", "enteredTime": "t"},
            "context": {},
        }
    )
    assert out == {"status": "waiting", "output": {}}
    table = module._RUNNER.cases.table
    item = table.get_item(
        Key={"PK": "WAIT#claim_number#CLM-1", "SK": f"CASE#{case['caseId']}#wait"}
    )["Item"]
    assert item["token"] == "token"
    assert module._RUNNER.cases.get_case(case["caseId"])["status"] == "waiting"


def test_the_live_wait_check_validates_and_compiles():
    from idp_common.workflows.compiler import compile, structural_problems
    from idp_common.workflows.models import parse_definition, unshipped_steps

    path = Path(__file__).resolve().parents[3] / "scripts/e2e_wait.py"
    spec = importlib.util.spec_from_file_location("workflows_e2e_wait", path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    parsed = parse_definition(script.definition("e2e-wait", "total"))
    assert unshipped_steps(parsed) == {}
    asl = compile(
        parsed,
        step_function_arn="arn:aws:lambda:us-east-1:111122223333:function:f",
        state_machine_name="idp-wf-e2e-wait-r1",
    )
    assert structural_problems(asl) == []
    assert asl["States"]["wait"]["TimeoutSeconds"] == 900
    assert "$context.notes.`total`" in asl["States"]["check"]["Arguments"]["args"]
