# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The document signal function: an OutputBucket event and the sweep reach the signal,
and the template wires the function to exactly those events with narrow grants."""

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
        "TRACKING_TABLE": "tracking",
        "OUTPUT_BUCKET": "out",
        "STACK_NAME": "idp",
    }.items():
        monkeypatch.setenv(name, value)
    with mock_aws():
        resource = boto3.resource("dynamodb")
        _table(resource, "cases")
        _table(resource, "tracking")
        boto3.client("s3").create_bucket(Bucket="out")
        spec = importlib.util.spec_from_file_location("document_signal_index", HANDLER)
        module = importlib.util.module_from_spec(spec)
        sys.modules["document_signal_index"] = module
        spec.loader.exec_module(module)
        yield module


def _event(bucket, key):
    return {
        "source": "aws.s3",
        "detail-type": "Object Created",
        "detail": {"bucket": {"name": bucket}, "object": {"key": key}},
    }


def test_a_manifest_event_with_nothing_waiting_does_nothing(handler):
    out = handler.handler(
        _event("out", "workflows/c-1/read/a.pdf/runs/r/manifest.json")
    )
    assert out == {"outcome": "not-waiting"}


def test_a_manifest_outside_workflows_goes_to_the_correlator(handler):
    out = handler.handler(_event("out", "inbox/vet.pdf/runs/r/manifest.json"))
    assert out == {"outcome": "not-tracked"}


def test_a_review_result_goes_to_its_step(handler):
    from idp_common.workflows.tasks import task_id

    key = "cases/c-1/ask/review/result-1765180800000a3f9c2e1.json"
    body = {
        "correlation_id": task_id("c-1", "ask", 2),
        "case": {"case_id": "c-1", "step_id": "ask", "seq": 2},
        "item": {"key": "CASE#c-1#ask", "cycle_id": "1765180800000a3f9c2e1"},
    }
    boto3.client("s3").put_object(Bucket="out", Key=key, Body=json.dumps(body))
    # Read and matched to its key; no such case waits.
    assert handler.handler(_event("out", key)) == {"outcome": "not-waiting"}


def test_the_workflow_metrics_are_embedded_metric_lines_of_the_stack(handler, capsys):
    # The signal and the correlator share one recorder, named for the stack.
    assert handler._SIGNAL.metrics is handler._SIGNAL.waits.metrics
    handler._SIGNAL.waits.metrics.emit("WorkflowCorrelationAmbiguous", 1)
    line = json.loads(capsys.readouterr().out)
    (directive,) = line["_aws"]["CloudWatchMetrics"]
    assert directive["Namespace"] == "IDP/Workflows"
    assert directive["Dimensions"] == [["StackName"]]
    assert directive["Metrics"] == [
        {"Name": "WorkflowCorrelationAmbiguous", "Unit": "Count"}
    ]
    assert line["StackName"] == "idp"
    assert line["WorkflowCorrelationAmbiguous"] == 1


def test_an_event_of_another_bucket_is_ignored(handler):
    out = handler.handler(
        _event("other", "workflows/c-1/read/a.pdf/runs/r/manifest.json")
    )
    assert out == {"outcome": "ignored"}


def test_the_sweep_runs_on_its_schedule_input(handler):
    assert handler.handler({"sweep": True}) == {"swept": {}}


def test_any_other_event_is_ignored(handler):
    assert handler.handler({"source": "aws.states"}) == {"outcome": "ignored"}


def test_a_transient_cause_is_raised_under_the_retried_name(handler, monkeypatch):
    from botocore.exceptions import ClientError

    def throttled():
        raise ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException"}}, "Scan"
        )

    monkeypatch.setattr(handler._SIGNAL, "sweep", throttled)
    with pytest.raises(Exception) as caught:
        handler.handler({"sweep": True})
    assert type(caught.value).__name__ == "TransientError"


# --- the template ----------------------------------------------------------------------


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


def _actions(statement):
    action = statement["Action"]
    return [action] if isinstance(action, str) else action


STATE_MACHINES = {
    "Sub": "arn:${AWS::Partition}:states:${AWS::Region}:${AWS::AccountId}:stateMachine:${StackName}-wf-*"
}


def test_the_rule_matches_only_manifests_review_status_and_review_results(template):
    """Every document's, not only workflow submissions': any of them may be the one
    a wait_document step waits for. And a case item's result, which resumes its
    human_task step."""
    rule = template["Resources"]["DocumentResultRule"]["Properties"]
    pattern = rule["EventPattern"]
    assert pattern["source"] == ["aws.s3"]
    assert pattern["detail-type"] == ["Object Created"]
    assert pattern["detail"]["bucket"]["name"] == [{"Ref": "OutputBucketName"}]
    assert pattern["detail"]["object"]["key"] == [
        {"wildcard": "*/runs/*/manifest.json"},
        {"wildcard": "*/review/status.json"},
        {"prefix": "cases/"},
    ]
    assert rule["Targets"] == [
        {"Id": "DocumentSignal", "Arn": {"GetAtt": "DocumentSignalFunction.Arn"}}
    ]
    sweep = template["Resources"]["DocumentSweepRule"]["Properties"]
    assert sweep["ScheduleExpression"] == "rate(15 minutes)"
    assert json.loads(sweep["Targets"][0]["Input"]) == {"sweep": True}


def _signal_role_policies(template):
    role = template["Resources"]["DocumentSignalFunctionRole"]["Properties"]
    policies = {p["PolicyName"]: p for p in role["Policies"]}
    # The grants, and the deny that keeps the function's log group deleted after
    # a stack delete. Nothing else.
    assert sorted(policies) == ["KeepLogGroupDeleted", "WorkflowDocumentSignal"]
    return policies


def test_the_signal_function_has_narrow_grants(template):
    policy = _signal_role_policies(template)["WorkflowDocumentSignal"]
    statements = policy["PolicyDocument"]["Statement"]
    assert all(st["Effect"] == "Allow" for st in statements)
    by_action = {}
    for statement in statements:
        for action in _actions(statement):
            by_action.setdefault(action, []).append(statement["Resource"])
    # Read only, in the stack's own output bucket: a correlated document can be at
    # any key there.
    assert by_action["s3:GetObject"] == [
        {"Sub": "arn:${AWS::Partition}:s3:::${OutputBucketName}/*"}
    ]
    # The workflow metrics go through the log group (embedded metric format).
    assert "cloudwatch:PutMetricData" not in by_action
    assert "s3:PutObject" not in by_action
    assert by_action["states:SendTaskSuccess"] == [STATE_MACHINES]
    assert by_action["dynamodb:DeleteItem"] == [{"GetAtt": "CasesTable.Arn"}]
    tracking = by_action["dynamodb:GetItem"]
    assert {
        "Sub": "arn:${AWS::Partition}:dynamodb:${AWS::Region}:${AWS::AccountId}:table/${TrackingTableName}"
    } in tracking
    assert not any(a.endswith("*") and ":" not in a[:-1] for a in by_action)


def test_the_signal_function_cannot_recreate_its_log_group(template):
    """It runs on a schedule, so it may be running while the stack is deleted;
    without the deny its last log lines would recreate the group (#1754)."""
    policy = _signal_role_policies(template)["KeepLogGroupDeleted"]
    (statement,) = policy["PolicyDocument"]["Statement"]
    assert statement["Effect"] == "Deny"
    assert statement["Action"] == "logs:CreateLogGroup"
    assert statement["Resource"] == [
        {
            "Sub": "arn:${AWS::Partition}:logs:${AWS::Region}:${AWS::AccountId}"
            ":log-group:${DocumentSignalFunctionLogGroup}"
        },
        {"GetAtt": "DocumentSignalFunctionLogGroup.Arn"},
    ]


def test_the_step_function_submits_only_under_the_workflow_prefix(template):
    policy = template["Resources"]["WorkflowStepsDocumentsPolicy"]["Properties"]
    assert policy["Roles"] == [{"Ref": "WorkflowStepsFunctionRole"}]
    by_action = {}
    for statement in policy["PolicyDocument"]["Statement"]:
        for action in _actions(statement):
            by_action.setdefault(action, []).append(statement["Resource"])
    assert by_action["s3:PutObject"] == [
        {"Sub": "arn:${AWS::Partition}:s3:::${InputBucketName}/workflows/*"}
    ]
    assert by_action["states:SendTaskFailure"] == [STATE_MACHINES]
    assert "dynamodb:DeleteItem" not in by_action
    # Calibration cases' source documents are read, never written, in the test set
    # bucket.
    (reads,) = by_action["s3:GetObject"]
    assert {"Sub": "arn:${AWS::Partition}:s3:::${TestSetBucketName}/*"} in reads
    assert all("TestSetBucketName" not in str(r) for r in by_action["s3:PutObject"])


def test_the_main_stack_passes_every_new_parameter():
    text = MAIN_TEMPLATE.read_text()
    start = text.index("\n  WORKFLOWSSTACK:")
    block = text[start : text.index("\n  # ---", start)]
    for line in (
        "InputBucketName: !Ref InputBucket",
        "OutputBucketName: !Ref OutputBucket",
        "TestSetBucketName: !Ref TestSetBucket",
        "TrackingTableName: !Ref TrackingTable",
        "ConfigurationTableName: !Ref ConfigurationTable",
        "HostApiUrl: !GetAtt APIRESOLVERSTACK.Outputs.HttpApiEndpoint",
    ):
        assert line in block


@pytest.mark.parametrize(
    "function",
    ["WorkflowStepsFunction", "WorkflowsApiFunction", "DocumentSignalFunction"],
)
def test_each_metric_emitter_names_the_stack_and_logs_to_its_own_group(
    template, function
):
    """The workflow metrics are EMF lines on stdout: they need the stack name for their
    StackName dimension, and a log group of the stack's for CloudWatch to read them
    from, and no metric grant."""
    resources = template["Resources"]
    properties = resources[function]["Properties"]
    assert properties["Environment"]["Variables"]["STACK_NAME"] == {"Ref": "StackName"}
    group = properties["LoggingConfig"]["LogGroup"]["Ref"]
    assert resources[group]["Type"] == "AWS::Logs::LogGroup"
    role = resources[properties["Role"]["GetAtt"].split(".")[0]]
    granted = json.dumps(role) + json.dumps(
        [
            r
            for r in resources.values()
            if r["Type"] == "AWS::IAM::Policy"
            and {"Ref": properties["Role"]["GetAtt"].split(".")[0]}
            in r["Properties"].get("Roles", [])
        ]
    )
    assert "cloudwatch:PutMetricData" not in granted
