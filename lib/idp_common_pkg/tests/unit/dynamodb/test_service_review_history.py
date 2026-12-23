# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A document's review history on the tracking row, ``HITLReviewHistory``.

The legacy review appends its records there, and a reprocess that supersedes a
finished review appends an entry saying so (``idp_common.run_plan.reprocess``).
A reprocess from the beginning recreates the row with a whole-item ``Put``, which
used to drop the history with everything else; ``create_document`` now carries
it when asked to.

The table is a real ``moto`` table and the service is the real
``DocumentDynamoDBService``: the behaviour under test is what a ``Put`` and a
``list_append`` leave in the item, which a mock table cannot show.
"""

from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from idp_common.dynamodb.client import DynamoDBClient, DynamoDBError
from idp_common.dynamodb.service import DocumentDynamoDBService
from idp_common.models import Document, Status
from idp_common.run_plan import reprocess as reprocess_module
from idp_common.run_plan.reprocess import QUEUED, ReprocessOrigin, ReprocessService

pytestmark = pytest.mark.unit

TABLE = "review-history-table"
REGION = "us-east-1"
KEY = "claims/statement.pdf"
ROW = {"PK": f"doc#{KEY}", "SK": "none"}
SECTION_REVIEWED = {
    "sectionId": "1",
    "reviewedBy": "rev",
    "reviewedByEmail": "rev@example.com",
    "reviewedAt": "2026-01-02T00:00:00+00:00",
}


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")  # nosec B105 - moto dummy
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")  # nosec B105 - moto dummy
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    with mock_aws():
        boto3.resource("dynamodb", region_name=REGION).create_table(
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
        ).wait_until_exists()
        yield DocumentDynamoDBService(
            dynamodb_client=DynamoDBClient(table_name=TABLE, region=REGION)
        )


@pytest.fixture
def table(service):
    return boto3.resource("dynamodb", region_name=REGION).Table(TABLE)


def _row(table):
    return table.get_item(Key=ROW).get("Item") or {}


def _document(status=Status.QUEUED):
    return Document(
        id=KEY,
        input_key=KEY,
        input_bucket="in",
        output_bucket="out",
        status=status,
        queued_time="2026-01-01T00:00:00+00:00",
        initial_event_time="2026-01-01T00:00:00+00:00",
    )


class TestCreateDocument:
    def test_the_history_it_is_given_is_on_the_new_row(self, service, table):
        service.create_document(_document(), review_history=[SECTION_REVIEWED])

        assert _row(table)["HITLReviewHistory"] == [SECTION_REVIEWED]

    def test_without_one_the_row_has_none(self, service, table):
        table.put_item(Item={**ROW, "HITLReviewHistory": [SECTION_REVIEWED]})

        service.create_document(_document())

        assert "HITLReviewHistory" not in _row(table)


class TestReadReviewRecord:
    def test_it_reads_the_review_attributes_and_nothing_else(self, service, table):
        table.put_item(
            Item={
                **ROW,
                "ObjectStatus": "COMPLETED",
                "HITLStatus": "Review Completed",
                "HITLReviewHistory": [SECTION_REVIEWED],
                "HITLReviewedByEmail": "rev@example.com",
                "ReviewCycleId": "cycle-1",
            }
        )

        assert service.read_review_record(KEY) == {
            "HITLStatus": "Review Completed",
            "HITLReviewHistory": [SECTION_REVIEWED],
            "HITLReviewedByEmail": "rev@example.com",
            "ReviewCycleId": "cycle-1",
        }

    def test_a_missing_row_reads_as_empty(self, service):
        assert service.read_review_record(KEY) == {}


class TestAppendReviewHistory:
    def test_entries_are_appended_after_the_existing_ones(self, service, table):
        table.put_item(Item={**ROW, "HITLReviewHistory": [SECTION_REVIEWED]})

        service.append_review_history(KEY, [{"action": "a"}, {"action": "b"}])

        assert _row(table)["HITLReviewHistory"] == [
            SECTION_REVIEWED,
            {"action": "a"},
            {"action": "b"},
        ]

    def test_a_row_with_no_history_gets_one(self, service, table):
        table.put_item(Item={**ROW, "ObjectStatus": "COMPLETED"})

        service.append_review_history(KEY, [{"action": "a"}])

        assert _row(table)["HITLReviewHistory"] == [{"action": "a"}]

    def test_a_missing_row_is_not_created(self, service, table):
        with pytest.raises(DynamoDBError):
            service.append_review_history(KEY, [{"action": "a"}])
        assert _row(table) == {}


class TestAReprocessFromTheBeginning:
    """The service and the real table together: the recreated row keeps the
    history, with the entry for the review it superseded at the end."""

    def test_the_history_survives_and_records_the_superseded_review(
        self, service, table, monkeypatch
    ):
        table.put_item(
            Item={
                **ROW,
                "ObjectKey": KEY,
                "ObjectStatus": "COMPLETED",
                "HITLStatus": "Review Completed",
                "HITLCompleted": True,
                "HITLReviewedByEmail": "rev@example.com",
                "HITLReviewHistory": [SECTION_REVIEWED],
            }
        )
        monkeypatch.setattr(
            reprocess_module, "delete_current_output_objects", lambda *a, **k: 0
        )
        s3 = MagicMock()
        s3.head_object.return_value = {"ContentLength": 1, "Metadata": {}}
        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "m-1"}
        reprocess = ReprocessService(
            document_service=service,
            sqs_client=sqs,
            queue_url="https://sqs.us-east-1.amazonaws.com/1/q",
            s3=s3,
            input_bucket="in",
            output_bucket="out",
        )

        (outcome,) = reprocess.reprocess(
            [KEY],
            origin=ReprocessOrigin(actor="author@example.com", requested_via="api"),
        )

        assert outcome.status == QUEUED
        row = _row(table)
        # The row was recreated: the finished review's status is gone with it.
        assert row["ObjectStatus"] == "QUEUED"
        assert "HITLStatus" not in row
        first, entry = row["HITLReviewHistory"]
        assert first == SECTION_REVIEWED
        assert (
            entry["action"],
            entry["user"],
            entry["startStep"],
            entry["supersededStatus"],
            entry["supersededReviewBy"],
        ) == (
            "superseded_by_reprocess",
            "author@example.com",
            "beginning",
            "Review Completed",
            "rev@example.com",
        )
