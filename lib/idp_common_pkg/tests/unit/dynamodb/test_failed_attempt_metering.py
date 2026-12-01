# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The tracking row keeps every failed step attempt's usage, apart from ``Metering``.

Every step attempt starts by writing the document it was given, and that write
replaces the row's ``Metering``. So when a step failed transiently more than once,
only the latest failed attempt's usage survived (#2155). Failed attempts now go to
``FailedAttemptMetering``, a map keyed by execution and attempt that
``update_document`` never writes.

These drive the real document service against moto. They establish the update
expressions are valid and keep entries apart; they say nothing about DynamoDB's
behaviour under concurrent writers, which moto does not serialize.
"""

import json

import boto3
import pytest
from moto import mock_aws

from idp_common.dynamodb.client import DynamoDBClient
from idp_common.dynamodb.service import (
    FAILED_ATTEMPT_METERING_ATTRIBUTE,
    DocumentDynamoDBService,
    record_failed_attempt,
    summarize_failed_attempts,
)
from idp_common.models import Document, Status

pytestmark = pytest.mark.unit

TABLE = "failed-attempt-tracking"
KEY = "batch/doc.pdf"
ARN = "arn:aws:states:us-east-1:111122223333:execution:sm:one"
OTHER_ARN = "arn:aws:states:us-east-1:111122223333:execution:sm:two"
USAGE = {"Summarization/bedrock/m": {"inputTokens": 100}}


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")  # nosec B105 - moto
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        boto3.client("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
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
        svc = DocumentDynamoDBService(
            dynamodb_client=DynamoDBClient(table_name=TABLE, region="us-east-1")
        )
        svc.update_document(
            Document(
                id=KEY,
                input_key=KEY,
                status=Status.SUMMARIZING,
                metering={"OCR/textract/analyze_document": {"pages": 2}},
            )
        )
        yield svc


def _raw_row():
    return (
        boto3.resource("dynamodb", region_name="us-east-1")
        .Table(TABLE)
        .get_item(Key={"PK": f"doc#{KEY}", "SK": "none"}, ConsistentRead=True)["Item"]
    )


def test_attempts_accumulate_and_survive_the_next_attempts_first_write(service):
    service.record_failed_attempt_usage(KEY, ARN, "attempt-1", USAGE)
    # The next attempt starts by writing the document it was given.
    service.update_document(
        Document(id=KEY, input_key=KEY, status=Status.SUMMARIZING, metering={})
    )
    service.record_failed_attempt_usage(KEY, ARN, "attempt-2", USAGE)

    failed = service.get_failed_attempt_usage(KEY, ARN)
    assert failed.metering == {"Summarization/bedrock/m": {"inputTokens": 200}}
    assert len(failed.keys) == 2 and failed.other_keys == []


def test_a_repeated_write_for_one_attempt_replaces_rather_than_adds(service):
    """A client-side retry of the same write must not count the attempt twice."""
    service.record_failed_attempt_usage(KEY, ARN, "attempt-1", USAGE)
    service.record_failed_attempt_usage(KEY, ARN, "attempt-1", USAGE)

    failed = service.get_failed_attempt_usage(KEY, ARN)
    assert failed.metering == USAGE and len(failed.keys) == 1


def test_another_executions_entries_are_kept_apart(service):
    service.record_failed_attempt_usage(KEY, ARN, "attempt-1", USAGE)
    service.record_failed_attempt_usage(KEY, OTHER_ARN, "attempt-1", USAGE)

    failed = service.get_failed_attempt_usage(KEY, ARN)
    assert failed.metering == USAGE
    assert len(failed.keys) == 1 and len(failed.other_keys) == 1


def test_fold_removes_the_entries_and_sets_metering_once(service):
    service.record_failed_attempt_usage(KEY, ARN, "attempt-1", USAGE)
    failed = service.get_failed_attempt_usage(KEY, ARN)
    total = {"OCR/textract/analyze_document": {"pages": 2}, **USAGE}

    assert service.remove_failed_attempt_usage(
        KEY,
        failed.keys,
        cumulative_metering_total=total,
        only_if_present=failed.keys[0],
    )
    # A second fold of the same entries is refused, so it cannot add them again.
    assert not service.remove_failed_attempt_usage(
        KEY,
        failed.keys,
        cumulative_metering_total={"wrong": {"units": 1}},
        only_if_present=failed.keys[0],
    )

    row = _raw_row()
    assert json.loads(row["Metering"]) == total
    assert row[FAILED_ATTEMPT_METERING_ATTRIBUTE] == {}
    assert service.get_failed_attempt_usage(KEY, ARN).keys == []


def test_update_document_leaves_the_map_alone(service):
    service.record_failed_attempt_usage(KEY, ARN, "attempt-1", USAGE)
    service.update_document(
        Document(id=KEY, input_key=KEY, status=Status.COMPLETED, metering=USAGE)
    )
    assert service.get_failed_attempt_usage(KEY, ARN).metering == USAGE


def test_the_handler_helper_logs_rather_than_raises(service, caplog):
    class Broken:
        def record_failed_attempt_usage(self, *args, **kwargs):
            raise RuntimeError("table unavailable")

    record_failed_attempt(Broken(), KEY, ARN, None, USAGE, "summarization")
    assert "Failed to record" in caplog.text


def test_the_handler_helper_needs_an_execution(service):
    record_failed_attempt(service, KEY, None, None, USAGE, "summarization")
    assert service.get_failed_attempt_usage(KEY, ARN).keys == []


def test_an_unreadable_entry_is_skipped():
    failed = summarize_failed_attempts(
        {f"{ARN}|a": "not json", f"{ARN}|b": json.dumps(USAGE)}, ARN
    )
    assert failed.metering == USAGE
    assert len(failed.keys) == 2
