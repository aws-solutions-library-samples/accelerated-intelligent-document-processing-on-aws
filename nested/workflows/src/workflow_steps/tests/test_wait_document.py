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


def _table(resource, name, keys=("PK", "SK")):
    resource.create_table(
        TableName=name,
        KeySchema=[
            {"AttributeName": k, "KeyType": t} for k, t in zip(keys, ("HASH", "RANGE"))
        ],
        AttributeDefinitions=[{"AttributeName": k, "AttributeType": "S"} for k in keys],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def module(monkeypatch, request):
    """The function, loaded in moto. Parametrized indirectly with the profiles its
    configuration table holds; by default it names no configuration table."""
    profiles = getattr(request, "param", None)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    if profiles is not None:
        monkeypatch.setenv("CONFIGURATION_TABLE", "configuration")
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
        if profiles is not None:
            _table(resource, "configuration", keys=("Configuration",))
            for profile in profiles:
                resource.Table("configuration").put_item(
                    Item={"Configuration": f"Config#{profile}"}
                )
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


@pytest.mark.parametrize("module", [["vet-notes"]], indirect=True)
def test_a_wait_step_names_a_profile_the_configuration_table_holds(module):
    """The registrar asks the configuration table, as the run_profile submitter does:
    a profile the stack lacks refers at once, and one it holds registers."""
    outcomes = {}
    for profile in ("vet-note", "vet-notes"):
        case, _ = module._RUNNER.cases.start_case(
            workflow={"id": "wf", "revision": 1},
            rule_set=None,
            inputs={},
            identifiers={"claim_number": f"CLM-{profile}"},
            started_by={"kind": "user", "id": "u"},
        )
        outcomes[profile] = module.handler(
            {
                "caseId": case["caseId"],
                "stepId": "wait",
                "previousStepId": "",
                "kind": "wait_document",
                "step": {
                    "id": "wait",
                    "type": "wait_document",
                    "correlateBy": "claim_number",
                    "profile": profile,
                },
                "args": {"taskToken": f"token-{profile}", "enteredTime": "t"},
                "context": {},
            }
        )["status"]
    assert outcomes == {"vet-note": "refer", "vet-notes": "waiting"}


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
