# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The workflow trigger function: an intake Object Created event and an SQS batch reach
the runner, and the templates wire the function, the intake root and the host's skip of
it consistently, with narrow grants."""

import importlib.util
import json
import sys
from pathlib import Path

import boto3
import pytest
import yaml
from moto import mock_aws

HANDLER = Path(__file__).resolve().parents[1] / "index.py"
TEMPLATE = Path(__file__).resolve().parents[3] / "template.yaml"
MAIN_TEMPLATE = Path(__file__).resolve().parents[5] / "template.yaml"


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
def handler(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    for name, value in {
        "CASES_TABLE": "cases",
        "WORKFLOWS_TABLE": "workflows",
        "INPUT_BUCKET": "idp-in",
        "STACK_NAME": "idp",
        "STATE_MACHINE_ARN_PREFIX": "arn:aws:states:us-east-1:123456789012:stateMachine:",
    }.items():
        monkeypatch.setenv(name, value)
    with mock_aws():
        resource = boto3.resource("dynamodb")
        _table(resource, "cases")
        _table(resource, "workflows")
        boto3.client("s3").create_bucket(Bucket="idp-in")
        spec = importlib.util.spec_from_file_location(
            "workflow_triggers_index", HANDLER
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules["workflow_triggers_index"] = module
        spec.loader.exec_module(module)
        yield module


def test_an_intake_object_no_trigger_claims_starts_nothing(handler):
    event = {
        "source": "aws.s3",
        "detail-type": "Object Created",
        "detail": {
            "bucket": {"name": "idp-in"},
            "object": {"key": "workflow-intake/x/a.pdf", "sequencer": "1"},
        },
    }
    assert handler.handler(event) == {"outcome": "unmatched"}


def test_an_sqs_batch_answers_with_its_failures(handler):
    record = {
        "messageId": "m-1",
        "eventSource": "aws:sqs",
        "eventSourceARN": "arn:aws:sqs:us-east-1:123456789012:q",
        "body": "{}",
    }
    assert handler.handler({"Records": [record]}) == {
        "batchItemFailures": [{"itemIdentifier": "m-1"}]
    }


def test_any_other_event_is_ignored(handler):
    assert handler.handler({"source": "aws.states"}) == {"outcome": "ignored"}


def test_a_transient_cause_is_raised_under_the_retried_name(handler, monkeypatch):
    from botocore.exceptions import ClientError

    def throttled(detail):
        raise ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException"}}, "GetItem"
        )

    monkeypatch.setattr(handler._RUNNER, "on_object", throttled)
    with pytest.raises(Exception) as caught:
        handler.handler({"source": "aws.s3", "detail": {}})
    assert type(caught.value).__name__ == "TransientError"


# --- the templates ---------------------------------------------------------------------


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
def template():
    return yaml.load(TEMPLATE.read_text(), Loader=_Loader)  # noqa: S506 - SafeLoader subclass


def _statements(resource):
    properties = resource["Properties"]
    documents = (
        [p["PolicyDocument"] for p in properties["Policies"]]
        if "Policies" in properties
        else [properties["PolicyDocument"]]
    )
    # A conditional statement (!If) is not a statement of its own here.
    return [s for d in documents for s in d["Statement"] if "Action" in s]


def _actions(statement):
    action = statement["Action"]
    return [action] if isinstance(action, str) else action


def test_the_intake_root_is_one_value_in_the_rule_the_host_and_the_library():
    """The rule feeds the trigger function exactly the keys the host's queue sender
    skips, and both are the library's root: a mismatch either processes a triggered
    document twice or drops an upload."""
    from idp_common.workflows.triggers import INTAKE_ROOT

    template = yaml.load(TEMPLATE.read_text(), Loader=_Loader)  # noqa: S506
    rule = template["Resources"]["WorkflowIntakeRule"]["Properties"]
    pattern = rule["EventPattern"]
    assert pattern["source"] == ["aws.s3"]
    assert pattern["detail-type"] == ["Object Created"]
    assert pattern["detail"]["bucket"]["name"] == [{"Ref": "InputBucketName"}]
    assert pattern["detail"]["object"]["key"] == [{"prefix": INTAKE_ROOT}]
    assert rule["Targets"] == [
        {"Id": "WorkflowTriggers", "Arn": {"GetAtt": "WorkflowTriggerFunction.Arn"}}
    ]
    main = yaml.load(MAIN_TEMPLATE.read_text(), Loader=_Loader)  # noqa: S506
    variables = main["Resources"]["QueueSender"]["Properties"]["Environment"][
        "Variables"
    ]
    assert variables["WORKFLOW_INTAKE_PREFIX"] == {
        "If": ["IsWorkflowsEnabled", INTAKE_ROOT, ""]
    }
    # The InputBucket sends the events the rule matches.
    bucket = main["Resources"]["InputBucket"]["Properties"]
    assert bucket["NotificationConfiguration"]["EventBridgeConfiguration"] == {
        "EventBridgeEnabled": True
    }


def test_the_trigger_function_reads_only_tagged_queues_and_the_intake_root(template):
    resources = template["Resources"]
    statements = _statements(resources["WorkflowTriggerFunctionRole"])
    by_action = {}
    for statement in statements:
        for action in _actions(statement):
            by_action.setdefault(action, []).append(statement)
    for action in ("sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"):
        (statement,) = by_action[action]
        assert statement["Condition"] == {
            "StringEquals": {"aws:ResourceTag/idp:workflow-source": "true"}
        }
    (get,) = by_action["s3:GetObject"]
    assert get["Resource"] == {
        "Sub": "arn:${AWS::Partition}:s3:::${InputBucketName}/workflow-intake/*"
    }
    assert "s3:PutObject" not in by_action
    assert "dynamodb:DeleteItem" not in by_action
    assert "states:CreateStateMachine" not in by_action
    assert "cloudwatch:PutMetricData" not in by_action
    (start,) = by_action["states:StartExecution"]
    assert start["Resource"] == {
        "Sub": "arn:${AWS::Partition}:states:${AWS::Region}:${AWS::AccountId}:stateMachine:${StackName}-wf-*"
    }
    # Definitions and claims are read, never written.
    for action in ("dynamodb:PutItem", "dynamodb:UpdateItem"):
        assert all(
            s["Resource"] == {"GetAtt": "CasesTable.Arn"} for s in by_action[action]
        )


def test_the_api_maps_queues_to_the_trigger_function_only(template):
    resources = template["Resources"]
    policy = resources["WorkflowTriggersApiPolicy"]
    assert policy["Properties"]["Roles"] == [{"Ref": "WorkflowsApiFunctionRole"}]
    by_action = {}
    for statement in _statements(policy):
        for action in _actions(statement):
            by_action[action] = statement
    function = {
        "StringEquals": {
            "lambda:FunctionArn": {"GetAtt": "WorkflowTriggerFunction.Arn"}
        }
    }
    for action in (
        "lambda:CreateEventSourceMapping",
        "lambda:DeleteEventSourceMapping",
        "lambda:UpdateEventSourceMapping",
    ):
        assert by_action[action]["Condition"] == function
    assert by_action["lambda:DeleteEventSourceMapping"]["Resource"] == {
        "Sub": "arn:${AWS::Partition}:lambda:${AWS::Region}:${AWS::AccountId}:event-source-mapping:*"
    }
    for action in ("sqs:GetQueueUrl", "sqs:GetQueueAttributes"):
        assert by_action[action]["Condition"] == {
            "StringEquals": {"aws:ResourceTag/idp:workflow-source": "true"}
        }
    variables = resources["WorkflowsApiFunction"]["Properties"]["Environment"][
        "Variables"
    ]
    assert variables["WORKFLOW_TRIGGER_FUNCTION_ARN"] == {
        "GetAtt": "WorkflowTriggerFunction.Arn"
    }
    # Approval checks a queue's visibility timeout against the function's timeout.
    assert int(variables["WORKFLOW_TRIGGER_FUNCTION_TIMEOUT"]) == int(
        resources["WorkflowTriggerFunction"]["Properties"]["Timeout"]
    )
    # Approval and retirement delete trigger claims, and nothing else new.
    role = _statements(resources["WorkflowsApiFunctionRole"])
    (delete,) = [s for s in role if "dynamodb:DeleteItem" in _actions(s)]
    assert delete["Condition"]["ForAllValues:StringLike"]["dynamodb:LeadingKeys"] == [
        "SVC#*",
        "CAL#*",
        "TRIG#*",
    ]


def test_the_trigger_function_names_the_stack_and_logs_to_its_own_group(template):
    resources = template["Resources"]
    properties = resources["WorkflowTriggerFunction"]["Properties"]
    assert properties["Environment"]["Variables"]["STACK_NAME"] == {"Ref": "StackName"}
    group = properties["LoggingConfig"]["LogGroup"]["Ref"]
    assert resources[group]["Properties"]["LogGroupName"] == {
        "Sub": "/${StackName}/lambda/WorkflowTriggerFunction"
    }
    assert json.dumps(
        resources["WorkflowIntakePermission"]["Properties"]["SourceArn"]
    ) == (json.dumps({"GetAtt": "WorkflowIntakeRule.Arn"}))
