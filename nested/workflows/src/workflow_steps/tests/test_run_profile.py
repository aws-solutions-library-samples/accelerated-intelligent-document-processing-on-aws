# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The step function's InputBucket wiring: the profile check reads the configuration
table as the host's ingest does, a submitted document lands under the workflow prefix
of the InputBucket, and a record lookup reads the InputBucket."""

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


def _load():
    spec = importlib.util.spec_from_file_location("workflow_steps_rp_index", HANDLER)
    module = importlib.util.module_from_spec(spec)
    sys.modules["workflow_steps_rp_index"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def env(monkeypatch):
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
        _table(resource, "configuration", keys=("Configuration",))
        yield monkeypatch, resource


def test_without_an_input_bucket_no_document_can_be_submitted(env):
    module = _load()
    assert module._RUNNER.documents is None


def test_a_run_profile_event_submits_the_document(env):
    monkeypatch, resource = env
    monkeypatch.setenv("INPUT_BUCKET", "idp-in")
    monkeypatch.setenv("OUTPUT_BUCKET", "idp-out")
    monkeypatch.setenv("CONFIGURATION_TABLE", "configuration")
    s3 = boto3.client("s3")
    s3.create_bucket(Bucket="idp-in")
    s3.put_object(Bucket="idp-in", Key="staging/bill.pdf", Body=b"%PDF")
    resource.Table("configuration").put_item(Item={"Configuration": "Config#claims"})
    module = _load()
    assert module._RUNNER.documents.source_buckets == frozenset({"idp-in", "idp-out"})
    case, _ = module._RUNNER.cases.start_case(
        workflow={"id": "wf", "revision": 1},
        rule_set=None,
        inputs={},
        identifiers={},
        started_by={"kind": "user", "id": "u"},
    )
    out = module.handler(
        {
            "caseId": case["caseId"],
            "stepId": "read",
            "kind": "run_profile",
            "step": {"id": "read", "type": "run_profile", "profile": "claims"},
            "args": {
                "document": "s3://idp-in/staging/bill.pdf",
                "taskToken": "token",
                "enteredTime": "t",
            },
            "context": {},
        }
    )
    assert out == {"status": "submitted", "output": {}}
    head = s3.head_object(
        Bucket="idp-in", Key=f"workflows/{case['caseId']}/read/bill.pdf"
    )
    assert head["Metadata"]["config-version"] == "claims"


def test_the_test_set_bucket_is_a_calibration_source_only(env):
    monkeypatch, _ = env
    monkeypatch.setenv("INPUT_BUCKET", "idp-in")
    monkeypatch.setenv("OUTPUT_BUCKET", "idp-out")
    monkeypatch.setenv("TEST_SET_BUCKET", "idp-test-set")
    monkeypatch.setenv("CONFIGURATION_TABLE", "configuration")
    module = _load()
    documents = module._RUNNER.documents
    # Every case's sources are the Input and Output buckets; the TestSetBucket is
    # held apart so that only a calibration case can name it.
    assert documents.source_buckets == frozenset({"idp-in", "idp-out"})
    assert documents.test_set_bucket == "idp-test-set"


def test_a_record_lookup_reads_the_input_bucket_the_function_names(env):
    monkeypatch, _ = env
    monkeypatch.setenv("INPUT_BUCKET", "idp-in")
    monkeypatch.setenv("CONFIGURATION_TABLE", "configuration")
    s3 = boto3.client("s3")
    s3.create_bucket(Bucket="idp-in")
    s3.put_object(
        Bucket="idp-in",
        Key="workflow-records/tms/loads/48213.json",
        Body=b'{"rate": "1850.00"}',
    )
    module = _load()
    case, _ = module._RUNNER.cases.start_case(
        workflow={"id": "wf", "revision": 1},
        rule_set=None,
        inputs={},
        identifiers={},
        started_by={"kind": "user", "id": "u"},
    )
    out = module.handler(
        {
            "caseId": case["caseId"],
            "stepId": "read_load",
            "kind": "lookup",
            "step": {"service": "record", "prefix": "workflow-records/tms/loads/"},
            "args": {"id": "48213"},
            "context": {},
        }
    )
    assert out == {"status": "ok", "output": {"rate": "1850.00"}}


def test_the_live_document_check_validates_and_compiles():
    from idp_common.workflows.compiler import compile, structural_problems
    from idp_common.workflows.models import parse_definition, unshipped_steps

    path = Path(__file__).resolve().parents[3] / "scripts/e2e_document.py"
    spec = importlib.util.spec_from_file_location("workflows_e2e_document", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    parsed = parse_definition(module.definition("e2e-document", "claims", "total"))
    assert unshipped_steps(parsed) == {}
    asl = compile(
        parsed,
        step_function_arn="arn:aws:lambda:us-east-1:111122223333:function:f",
        state_machine_name="idp-wf-e2e-document-r1",
    )
    assert structural_problems(asl) == []
    assert asl["States"]["read"]["TimeoutSeconds"] == 900
    assert "$context.bill.`total`" in asl["States"]["check"]["Arguments"]["args"]
