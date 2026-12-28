# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The workflow step function: a step event, an execution status change, and the
template's grants for the runtime."""

import importlib.util
import sys
from pathlib import Path

import boto3
import pytest
import yaml
from moto import mock_aws

HANDLER = Path(__file__).resolve().parents[1] / "index.py"
TEMPLATE = Path(__file__).resolve().parents[3] / "template.yaml"
MAIN_TEMPLATE = Path(__file__).resolve().parents[5] / "template.yaml"
PREFIX = "arn:aws:states:us-east-1:111122223333:stateMachine:idp-wf-"


def _table(resource, name, gsi=False):
    attrs = [
        {"AttributeName": "PK", "AttributeType": "S"},
        {"AttributeName": "SK", "AttributeType": "S"},
    ]
    kwargs = dict(
        TableName=name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=attrs,
        BillingMode="PAY_PER_REQUEST",
    )
    if gsi:
        attrs += [
            {"AttributeName": "wfIndexPk", "AttributeType": "S"},
            {"AttributeName": "wfIndexSk", "AttributeType": "S"},
        ]
        kwargs["GlobalSecondaryIndexes"] = [
            {
                "IndexName": "WorkflowCases",
                "KeySchema": [
                    {"AttributeName": "wfIndexPk", "KeyType": "HASH"},
                    {"AttributeName": "wfIndexSk", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            }
        ]
    resource.create_table(**kwargs)


@pytest.fixture
def handler(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    for name, value in {
        "CASES_TABLE": "cases",
        "WORKFLOWS_TABLE": "workflows",
        "POLICIES_TABLE": "policies",
        "DMN_ENGINE_FUNCTION": "engine",
        "STATE_MACHINE_ARN_PREFIX": PREFIX,
    }.items():
        monkeypatch.setenv(name, value)
    with mock_aws():
        resource = boto3.resource("dynamodb")
        _table(resource, "cases", gsi=True)
        _table(resource, "workflows")
        _table(resource, "policies")
        spec = importlib.util.spec_from_file_location("workflow_steps_index", HANDLER)
        module = importlib.util.module_from_spec(spec)
        sys.modules["workflow_steps_index"] = module
        spec.loader.exec_module(module)
        yield module


def _case(module):
    case, _ = module._RUNNER.cases.start_case(
        workflow={"id": "wf", "revision": 1},
        rule_set=None,
        inputs={},
        identifiers={},
        started_by={"kind": "user", "id": "u"},
    )
    return case["caseId"]


def test_a_step_event_runs_the_step_and_answers_its_status(handler):
    case_id = _case(handler)
    out = handler.handler(
        {
            "caseId": case_id,
            "stepId": "done",
            "kind": "verdict",
            "step": {"verdict": "approve"},
            "args": {"amount": "12.50"},
            "context": {},
        }
    )
    assert out["status"] == "ok" and out["output"]["amount"]["value"] == "12.50"
    assert handler._RUNNER.cases.get_case(case_id)["status"] == "closed"


def test_human_tasks_go_to_the_review_table_the_stack_names(handler, monkeypatch):
    assert handler._RUNNER.review_items is None
    monkeypatch.setenv("HITL_TABLE_NAME", "hitl")
    spec = importlib.util.spec_from_file_location("workflow_steps_index_hitl", HANDLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module._RUNNER.review_items.store.table_name == "hitl"


def test_an_unknown_kind_raises_so_the_state_machine_catches_it(handler):
    with pytest.raises(ValueError, match="unknown step kind"):
        handler.handler({"caseId": _case(handler), "kind": "shell"})


def test_a_transient_cause_is_raised_under_the_retried_name(handler, monkeypatch):
    from botocore.exceptions import ClientError

    def throttled(event):
        raise ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException"}}, "PutItem"
        )

    monkeypatch.setattr(handler._RUNNER, "run", throttled)
    with pytest.raises(Exception) as caught:
        handler.handler({"caseId": "c", "kind": "verdict"})
    assert type(caught.value).__name__ == "TransientError"


def test_a_failed_execution_of_this_stack_marks_the_case_failed(handler):
    case_id = _case(handler)
    event = {
        "source": "aws.states",
        "detail-type": "Step Functions Execution Status Change",
        "detail": {
            "name": case_id,
            "status": "FAILED",
            "stateMachineArn": PREFIX + "wf-r1",
        },
    }
    assert handler.handler(event) == {"marked": case_id}
    assert handler._RUNNER.cases.get_case(case_id)["status"] == "failed"


def test_a_status_change_of_another_state_machine_is_ignored(handler):
    case_id = _case(handler)
    event = {
        "source": "aws.states",
        "detail": {
            "name": case_id,
            "status": "FAILED",
            "stateMachineArn": "arn:aws:states:us-east-1:111122223333:stateMachine:other",
        },
    }
    assert handler.handler(event) == {"marked": None}
    assert handler._RUNNER.cases.get_case(case_id)["status"] == "running"


# --- the template's grants -----------------------------------------------------------


class _Loader(yaml.SafeLoader):
    pass


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return {suffix: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {suffix: loader.construct_sequence(node, deep=True)}
    return {suffix: loader.construct_mapping(node, deep=True)}


_Loader.add_multi_constructor("!", _tag)


@pytest.fixture(scope="module")
def resources():
    return yaml.load(TEMPLATE.read_text(), Loader=_Loader)["Resources"]  # noqa: S506 - SafeLoader subclass


def _statements(role):
    for policy in role["Properties"].get("Policies", []):
        yield from policy["PolicyDocument"]["Statement"]


def test_the_api_may_manage_only_this_stacks_workflow_state_machines(resources):
    policy = resources["WorkflowsApiRuntimePolicy"]["Properties"]
    assert policy["Roles"] == [{"Ref": "WorkflowsApiFunctionRole"}]
    states, passrole = policy["PolicyDocument"]["Statement"]
    assert states["Resource"] == {
        "Sub": "arn:${AWS::Partition}:states:${AWS::Region}:${AWS::AccountId}:stateMachine:${StackName}-wf-*"
    }
    assert passrole["Action"] == "iam:PassRole"
    assert passrole["Resource"] == {"GetAtt": "WorkflowStateMachineRole.Arn"}
    assert passrole["Condition"] == {
        "StringEquals": {"iam:PassedToService": {"Sub": "states.${AWS::URLSuffix}"}}
    }


def test_the_execution_role_invokes_only_the_step_function(resources):
    role = resources["WorkflowStateMachineRole"]
    invokes = [s for s in _statements(role) if s["Action"] == "lambda:InvokeFunction"]
    assert [s["Resource"] for s in invokes] == [
        [
            {"GetAtt": "WorkflowStepsFunction.Arn"},
            {"Sub": "${WorkflowStepsFunction.Arn}:*"},
        ]
    ]
    actions = {
        a
        for s in _statements(role)
        for a in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])
    }
    assert not {a for a in actions if a.startswith(("dynamodb:", "states:", "iam:"))}


def test_the_step_function_reads_definitions_and_writes_cases_and_policies(resources):
    statements = list(_statements(resources["WorkflowStepsFunctionRole"]))
    by_table = {}
    conditioned = [s for s in statements if "Condition" in s]
    for statement in [s for s in statements if "Condition" not in s]:
        targets = (
            statement["Resource"]
            if isinstance(statement["Resource"], list)
            else [statement["Resource"]]
        )
        for target in targets:
            if isinstance(target, dict) and "GetAtt" in target:
                by_table.setdefault(target["GetAtt"], set()).update(
                    statement["Action"]
                    if isinstance(statement["Action"], list)
                    else [statement["Action"]]
                )
    assert by_table["WorkflowsTable.Arn"] == {"dynamodb:GetItem", "dynamodb:Query"}
    assert "dynamodb:PutItem" in by_table["CasesTable.Arn"]
    assert "dynamodb:DeleteItem" not in set().union(*by_table.values())
    # The one write to the definitions table: a calibration case's result, only on
    # its run's items.
    (run_writes,) = [
        s for s in conditioned if s["Resource"] == {"GetAtt": "WorkflowsTable.Arn"}
    ]
    assert run_writes["Action"] == "dynamodb:UpdateItem"
    assert run_writes["Condition"] == {
        "ForAllValues:StringLike": {"dynamodb:LeadingKeys": ["CALRUN#*"]}
    }
    props = resources["WorkflowStepsFunction"]["Properties"]
    function = resources["WorkflowStepsFunction"]
    assert (
        function["Metadata"]["IdpImage"]["source"]
        == "nested/workflows/src/workflow_steps"
    )
    assert props["LoggingConfig"] == {
        "LogGroup": {"Ref": "WorkflowStepsFunctionLogGroup"}
    }


def test_record_lookups_read_the_records_root_which_the_host_skips(resources):
    """The step function reads records with the documents policy's InputBucket grant,
    and the host's queue sender skips the same root, the library's, so a record is
    never processed as a document."""
    from idp_common.workflows.models import RECORD_ROOT

    statements = resources["WorkflowStepsDocumentsPolicy"]["Properties"][
        "PolicyDocument"
    ]["Statement"]
    (get,) = [s for s in statements if s["Action"] == "s3:GetObject"]
    assert {"Sub": "arn:${AWS::Partition}:s3:::${InputBucketName}/*"} in get["Resource"]
    main = yaml.load(MAIN_TEMPLATE.read_text(), Loader=_Loader)  # noqa: S506 - SafeLoader subclass
    variables = main["Resources"]["QueueSender"]["Properties"]["Environment"][
        "Variables"
    ]
    assert variables["WORKFLOW_RECORDS_PREFIX"] == {
        "If": ["IsWorkflowsEnabled", RECORD_ROOT, ""]
    }


def test_the_step_function_writes_review_items_only_in_case_partitions(resources):
    policy = resources["WorkflowStepsReviewItemsPolicy"]["Properties"]
    assert policy["Roles"] == [{"Ref": "WorkflowStepsFunctionRole"}]
    items, reads, slots = policy["PolicyDocument"]["Statement"]
    assert (
        items["Resource"]
        == reads["Resource"]
        == slots["Resource"]
        == {"Ref": "HITLTableArn"}
    )
    # A case item and its history: CASE#<caseId>#<stepId>, and nothing else.
    assert items["Action"] == ["dynamodb:GetItem", "dynamodb:PutItem"]
    assert items["Condition"] == {
        "ForAllValues:StringLike": {"dynamodb:LeadingKeys": ["CASE#*"]}
    }
    # Queue definitions and questionnaire versions, read only.
    assert reads["Action"] == "dynamodb:GetItem"
    assert reads["Condition"] == {
        "ForAllValues:StringLike": {"dynamodb:LeadingKeys": ["QDEF", "QNR#*"]}
    }
    # Expiring a claimed item frees its holder's claim slot, and nothing more.
    assert slots["Action"] == "dynamodb:UpdateItem"
    assert slots["Condition"] == {
        "ForAllValues:StringLike": {"dynamodb:LeadingKeys": ["R#*"]}
    }
    others = {
        k: v for k, v in resources.items() if k != "WorkflowStepsReviewItemsPolicy"
    }
    assert "HITLTableArn" not in repr(others)
    env = resources["WorkflowStepsFunction"]["Properties"]["Environment"]["Variables"]
    assert env["HITL_TABLE_NAME"] == {"Ref": "HITLTableName"}
    assert env["DATA_RETENTION_IN_DAYS"] == {"Ref": "DataRetentionInDays"}


def test_the_main_stack_passes_the_review_table():
    main = yaml.load(  # noqa: S506 - SafeLoader subclass
        (TEMPLATE.parents[2] / "template.yaml").read_text(), Loader=_Loader
    )["Resources"]
    params = main["WORKFLOWSSTACK"]["Properties"]["Parameters"]
    assert params["HITLTableName"] == {"Ref": "HITLTable"}
    assert params["HITLTableArn"] == {"GetAtt": "HITLTable.Arn"}
    assert params["DataRetentionInDays"] == {"Ref": "DataRetentionInDays"}


def test_the_live_check_definition_validates_and_compiles():
    from idp_common.workflows.compiler import compile, structural_problems
    from idp_common.workflows.models import parse_definition, unshipped_steps

    path = Path(__file__).resolve().parents[3] / "scripts/e2e_live.py"
    spec = importlib.util.spec_from_file_location("workflows_e2e_live", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    parsed = parse_definition(module.definition("e2e-payable"))
    assert unshipped_steps(parsed) == {}
    asl = compile(
        parsed, step_function_arn="arn", state_machine_name="idp-wf-e2e-payable-r1"
    )
    assert structural_problems(asl) == []


def test_the_calibration_live_check_definition_validates_and_compiles():
    from idp_common.workflows.calibration import validate_case
    from idp_common.workflows.compiler import compile, structural_problems
    from idp_common.workflows.models import (
        parse_definition,
        unshipped_steps,
        validate_definition,
    )

    path = Path(__file__).resolve().parents[3] / "scripts/e2e_calibration.py"
    spec = importlib.util.spec_from_file_location("workflows_e2e_calibration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    parsed = parse_definition(module.definition("e2e-calibration"))
    assert validate_definition(parsed) == []
    assert unshipped_steps(parsed) == {}
    asl = compile(
        parsed,
        step_function_arn="arn",
        state_machine_name="idp-wf-e2e-calibration-d1",
    )
    assert structural_problems(asl) == []
    for case in module.cases():
        assert validate_case("workflow", case)["name"] == case["name"]
