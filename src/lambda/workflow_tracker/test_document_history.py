# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The tracker records each finished run in the document history (IDP-0015).

Unlike the other suites here, ``idp_common`` is the real library: the history is
written to a moto tracking table and read back.
"""

import importlib.util
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from moto import mock_aws

_INDEX_PATH = os.path.join(os.path.dirname(__file__), "index.py")
_MODULE_NAME = "workflow_tracker_document_history_under_test"
TRACKING = "wt-history-tracking"
KEY = "w2.pdf"
EXEC_ARN = "arn:aws:states:us-west-2:1:execution:sm:exec"
STOP_MS = 1_700_000_000_000

_ENV = {
    "AWS_REGION": "us-east-1",
    "AWS_DEFAULT_REGION": "us-east-1",
    "AWS_ACCESS_KEY_ID": "testing",
    "AWS_SECRET_ACCESS_KEY": "testing",  # nosec B105 - moto dummy credential
    "CONCURRENCY_TABLE": "wt-history-concurrency",
    "METRIC_NAMESPACE": "TEST_NS",
    "TRACKING_TABLE": TRACKING,
    "INPUT_BUCKET": "wt-history-input",
    "OUTPUT_BUCKET": "wt-history-output",
}


@pytest.fixture
def env(monkeypatch):
    with patch.dict(os.environ, _ENV):
        for name in ("DOCUMENT_HISTORY_TABLE", "HITL_TABLE_NAME"):
            monkeypatch.delenv(name, raising=False)
        with mock_aws():
            table = boto3.resource("dynamodb").create_table(
                TableName=TRACKING,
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
            table.put_item(
                Item={"PK": f"doc#{KEY}", "SK": "none", "ExpiresAfter": 1_900_000_000}
            )
            for bucket in (_ENV["INPUT_BUCKET"], _ENV["OUTPUT_BUCKET"]):
                boto3.client("s3").create_bucket(Bucket=bucket)
            spec = importlib.util.spec_from_file_location(_MODULE_NAME, _INDEX_PATH)
            module = importlib.util.module_from_spec(spec)
            sys.modules[_MODULE_NAME] = module
            spec.loader.exec_module(module)
            yield SimpleNamespace(module=module, table=table)
            sys.modules.pop(_MODULE_NAME, None)


def _history(env):
    return env.table.query(
        KeyConditionExpression=Key("PK").eq(f"doc#{KEY}")
        & Key("SK").begins_with("hist#")
    )["Items"]


def _event(status="SUCCEEDED", arn=EXEC_ARN):
    return {
        "detail": {
            "input": '{"document": {"document_id": "w2.pdf"}}',
            "output": '{"document": {"document_id": "w2.pdf"}}',
            "status": status,
            "executionArn": arn,
            "stopDate": STOP_MS,
        }
    }


def _stub_tracking(monkeypatch, module, status="COMPLETED"):
    document = SimpleNamespace(
        status=SimpleNamespace(value=status),
        config_version="lending",
        completion_time="2026-07-24T00:00:00Z",
        workflow_execution_arn=EXEC_ARN,
        input_key=KEY,
    )
    monkeypatch.setattr(module, "update_document_completion", lambda *a, **k: document)
    monkeypatch.setattr(module, "decrement_counter", MagicMock(return_value=1))
    monkeypatch.setattr(module, "record_document_run", MagicMock(return_value=None))
    monkeypatch.setattr(module, "put_latency_metrics", MagicMock())
    monkeypatch.setattr(module, "notify_circuit_breaker_success", MagicMock())


@pytest.mark.unit
def test_run_finished_recorded_once(env, monkeypatch):
    _stub_tracking(monkeypatch, env.module)
    env.module.handler(_event(), None)
    # EventBridge redelivers: the same execution records once.
    env.module.handler(_event(), None)
    (item,) = _history(env)
    assert item["Event"] == "run_finished" and item["Source"] == "run"
    assert item["SourceId"] == EXEC_ARN
    assert item["SK"].startswith(f"hist#{STOP_MS:013d}#run#")
    assert item["Details"]["status"] == "SUCCEEDED"
    assert item["Details"]["document_status"] == "COMPLETED"
    assert item["Details"]["config_version"] == "lending"
    assert int(item["ExpiresAfter"]) == 1_900_000_000

    # A failed run is recorded too.
    _stub_tracking(monkeypatch, env.module, status="FAILED")
    env.module.handler(_event("FAILED", EXEC_ARN + "-2"), None)
    statuses = sorted(i["Details"]["status"] for i in _history(env))
    assert statuses == ["FAILED", "SUCCEEDED"]


@pytest.mark.unit
def test_superseded_original_delete_removes_history(env, monkeypatch):
    import idp_common.delete_documents as delete_documents

    store = object()
    monkeypatch.setattr(env.module, "review_store", lambda: store)
    calls = []
    real = delete_documents.delete_single_document

    def spy(**kwargs):
        calls.append(kwargs)
        return real(**{**kwargs, "review_store": None})

    monkeypatch.setattr(delete_documents, "delete_single_document", spy)
    env.table.put_item(
        Item={
            "PK": f"doc#{KEY}",
            "SK": "hist#0000000000001#doc#v:1",
            "Event": "uploaded",
        }
    )

    env.module._delete_superseded_original(KEY)

    # The tracker's review store is passed, so the review items go too (D17).
    assert calls[0]["review_store"] is store
    assert _history(env) == []
