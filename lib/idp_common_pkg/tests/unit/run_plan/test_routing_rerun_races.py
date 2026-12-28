# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The routing rerun hand-off against a real tracking table (moto).

``test_routing_rerun.py`` drives the sender over doubles. These tests write the
row through the real ``DocumentDynamoDBService``, so the conditions DynamoDB
evaluates are the ones that decide: an abort that lands while the run that
follows is being queued, an event of the old run delivered again after the
hand-off, and a writer that changes the row between the sender's read and its
write.
"""

from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from idp_common.dynamodb.service import DocumentDynamoDBService
from idp_common.models import Document, Status
from idp_common.run_plan.routing_rerun import (
    HISTORY_EVENT,
    HISTORY_EVENT_NOT_RUN,
    RECORD_ATTRIBUTE,
    RerunAborted,
    RerunRefused,
    RerunSuperseded,
    RoutingRerunSender,
    already_handed_off,
    drop_record,
    request_for,
    rerun_token,
    store_record,
)

from .test_reprocess_service import (
    IN_BUCKET,
    KEY,
    OUT_BUCKET,
    QUEUE_URL,
    WORKING_BUCKET,
    _document,
    _Manager,
    _Queue,
)

pytestmark = pytest.mark.unit

TABLE = "routing-rerun-races"
RUN_1 = "arn:aws:states:us-east-1:111122223333:execution:sm:run-1"
RUN_2 = "arn:aws:states:us-east-1:111122223333:execution:sm:run-2"
ROUTED_BY = {"table_id": "review-routing", "rule_id": "rescan", "inputs": {}}


class _History:
    def __init__(self):
        self.entries = []

    def record(self, entry, **kwargs):
        self.entries.append(entry)
        return True


@pytest.fixture(autouse=True)
def no_s3_writes(monkeypatch):
    monkeypatch.setattr(
        Document,
        "serialize_document",
        lambda self, bucket, prefix, *a, **k: {"compressed": True, "bucket": bucket},
    )
    monkeypatch.setattr(
        "idp_common.document_versions.delete_current_output_objects",
        MagicMock(return_value=0),
    )


@pytest.fixture
def rows():
    """The tracking table, with the row as the tracker's completion write of
    run 1 leaves it, and the routing record run 1's routing step stored."""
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
        service = DocumentDynamoDBService(table_name=TABLE)
        document = _document(
            status=Status.QUEUED,
            workflow_execution_arn=RUN_1,
            metering={"OCR/textract/analyze_document": {"pages": 2}},
            queued_time="2026-01-01T00:00:00+00:00",
        )
        document.input_bucket, document.output_bucket = IN_BUCKET, OUT_BUCKET
        service.create_document(document)
        service.update_document(document)
        store_record(service, KEY, rerun_token(RUN_1), ROUTED_BY)
        yield service


def _row(service):
    return service.client.get_item({"PK": f"doc#{KEY}", "SK": "none"}) or {}


def _sender(service, queue, history, manager=None):
    return RoutingRerunSender(
        document_service=service,
        sqs_client=queue,
        queue_url=QUEUE_URL,
        s3=MagicMock(),
        input_bucket=IN_BUCKET,
        output_bucket=OUT_BUCKET,
        working_bucket=WORKING_BUCKET,
        config_manager=manager or _Manager(published={"careful": 7}),
        history_store=history,
    )


def _send(service, queue, history, **kwargs):
    return _sender(service, queue, history, **kwargs).send(
        KEY, request_for("extraction", "careful", RUN_1), execution_arn=RUN_1
    )


def _during_the_send(monkeypatch, act):
    """Run ``act`` after the sender's read, before its row write: while it
    clears the first section result."""
    done = []

    def hook(self, object_key, uri):
        if not done:
            done.append(True)
            act()

    monkeypatch.setattr(RoutingRerunSender, "_carry_edits", hook)


def _abort(service):
    service.mark_aborted(KEY, malware_scan_version_id=None)


class TestAnAbortWins:
    def test_an_abort_before_the_send_is_kept_and_nothing_is_queued(self, rows):
        queue, history = _Queue(), _History()
        _abort(rows)

        with pytest.raises(RerunAborted):
            _send(rows, queue, history)

        row = _row(rows)
        assert row["ObjectStatus"] == "ABORTED"
        assert row["ConfigVersion"] == "tenant-a"
        assert RECORD_ATTRIBUTE not in row
        assert queue.sent == []
        (entry,) = history.entries
        assert (entry.event, entry.details["reason"]) == (
            HISTORY_EVENT_NOT_RUN,
            "aborted",
        )
        assert entry.details["routed_by"] == ROUTED_BY

    def test_an_abort_during_the_send_refuses_its_row_write(self, rows, monkeypatch):
        """R-F1: an abort that lands after the sender read the row is not
        overwritten with QUEUED, and the run that follows is not sent."""
        queue, history = _Queue(), _History()
        _during_the_send(monkeypatch, lambda: _abort(rows))

        with pytest.raises(RerunAborted):
            _send(rows, queue, history)

        row = _row(rows)
        assert row["ObjectStatus"] == "ABORTED"
        assert row["ConfigVersion"] == "tenant-a"
        assert RECORD_ATTRIBUTE not in row
        assert queue.sent == []
        assert [e.event for e in history.entries] == [HISTORY_EVENT_NOT_RUN]

    def test_a_run_that_started_during_the_send_is_left_alone(self, rows, monkeypatch):
        queue, history = _Queue(), _History()

        def start_run_2():
            started = rows.get_document(KEY, consistent_read=True)
            started.status = Status.RUNNING
            started.workflow_execution_arn = RUN_2
            rows.update_document(started)

        _during_the_send(monkeypatch, start_run_2)

        with pytest.raises(RerunSuperseded):
            _send(rows, queue, history)

        row = _row(rows)
        assert (row["ObjectStatus"], row["WorkflowExecutionArn"]) == ("RUNNING", RUN_2)
        assert queue.sent == [] and history.entries == []


class TestARedeliveredEvent:
    def test_once_the_run_that_follows_is_queued_the_event_is_handled(self, rows):
        """C2: the row names run 1 until run 2 starts, so the guard reads the
        request's record, which the send removed."""
        _send(rows, _Queue(), _History())

        row = _row(rows)
        assert row["ObjectStatus"] == "QUEUED"
        assert row["WorkflowExecutionArn"] == RUN_1
        assert already_handed_off(rows, KEY, RUN_1)

    def test_before_the_send_the_event_is_not_handled(self, rows):
        assert not already_handed_off(rows, KEY, RUN_1)

    def test_once_another_run_started_the_event_is_handled(self, rows):
        started = rows.get_document(KEY, consistent_read=True)
        started.workflow_execution_arn = RUN_2
        rows.update_document(started)

        assert already_handed_off(rows, KEY, RUN_1)


class TestTheRowWrite:
    def test_it_leaves_what_another_writer_wrote_since_the_read(
        self, rows, monkeypatch
    ):
        """C9: the sender writes only what it owns, so a write that lands
        between its read and its write is not put back."""
        queue = _Queue()

        def report_usage():
            rows.client.update_item(
                key={"PK": f"doc#{KEY}", "SK": "none"},
                update_expression="SET Metering = :m, TraceId = :t",
                expression_attribute_values={":m": '{"later": 1}', ":t": "trace-2"},
            )

        _during_the_send(monkeypatch, report_usage)

        _send(rows, queue, _History())

        row = _row(rows)
        assert row["Metering"] == '{"later": 1}'
        assert row["TraceId"] == "trace-2"
        assert (row["ObjectStatus"], row["ConfigVersion"], row["ConfigSource"]) == (
            "QUEUED",
            "careful",
            "routing-rule",
        )
        assert all(s["OutputJSONUri"] == "" for s in row["Sections"])
        assert len(queue.sent) == 1

    def test_it_queues_the_run_and_records_it(self, rows):
        queue, history = _Queue(), _History()

        _send(rows, queue, history)

        assert len(queue.sent) == 1
        assert [e.event for e in history.entries] == [HISTORY_EVENT]
        assert RECORD_ATTRIBUTE not in _row(rows)


class TestADroppedRecord:
    def test_a_refusal_keeps_the_record_in_the_history(self, rows):
        queue, history = _Queue(), _History()
        manager = _Manager(hooks={("careful", 7)}, published={"careful": 7})

        with pytest.raises(RerunRefused):
            _send(rows, queue, history, manager=manager)

        # On the row as well: the tracker drops it once the document is failed.
        assert _row(rows)[RECORD_ATTRIBUTE]["token"] == rerun_token(RUN_1)
        (entry,) = history.entries
        assert entry.details["reason"] == "REVISION_HAS_PREPROCESSING_HOOK"
        assert entry.details["routed_by"] == ROUTED_BY

    def test_only_the_requests_own_record_is_removed(self, rows):
        drop_record(rows, KEY, rerun_token(RUN_2))

        assert _row(rows)[RECORD_ATTRIBUTE]["token"] == rerun_token(RUN_1)

        drop_record(rows, KEY, rerun_token(RUN_1))

        assert RECORD_ATTRIBUTE not in _row(rows)


class TestAFloatOverride:
    """C1: overrides that are not integers, through the real write paths.

    boto3 refuses a float, so a temperature or a top_p must reach DynamoDB as a
    Decimal wherever the routing record or the overrides are written, and come
    back as a float wherever they are read.
    """

    OVERRIDES = {"extraction.temperature": 0.35, "extraction.top_p": 0.9}

    def _history(self):
        from idp_common.document_history.store import DocumentHistoryStore

        return DocumentHistoryStore(TABLE)

    def test_the_routing_record_is_stored_and_read_back(self, rows):
        from idp_common.run_plan.routing_rerun import read_record

        store_record(
            rows,
            KEY,
            rerun_token(RUN_2),
            {**ROUTED_BY, "overrides": self.OVERRIDES},
        )

        assert read_record(rows, KEY, rerun_token(RUN_2))["overrides"] == (
            self.OVERRIDES
        )

    def test_the_row_the_history_and_the_plan_carry_them(self, rows):
        from boto3.dynamodb.conditions import Key

        store_record(
            rows, KEY, rerun_token(RUN_1), {**ROUTED_BY, "overrides": self.OVERRIDES}
        )
        queue = _Queue()

        _sender(rows, queue, self._history()).send(
            KEY,
            request_for("extraction", "", RUN_1, self.OVERRIDES),
            execution_arn=RUN_1,
        )

        assert rows.get_document(KEY, consistent_read=True).config_overrides == (
            self.OVERRIDES
        )
        assert queue.plan().overrides == self.OVERRIDES
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)
        (entry,) = table.query(
            KeyConditionExpression=Key("PK").eq(f"doc#{KEY}")
            & Key("SK").begins_with("hist#")
        )["Items"]
        assert entry["Event"] == HISTORY_EVENT
        assert {k: float(v) for k, v in entry["Details"]["overrides"].items()} == (
            self.OVERRIDES
        )

    def test_a_not_started_run_records_them(self, rows):
        from boto3.dynamodb.conditions import Key

        _abort(rows)

        with pytest.raises(RerunAborted):
            _sender(rows, _Queue(), self._history()).send(
                KEY,
                request_for("extraction", "", RUN_1, self.OVERRIDES),
                execution_arn=RUN_1,
            )

        table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)
        (entry,) = table.query(
            KeyConditionExpression=Key("PK").eq(f"doc#{KEY}")
            & Key("SK").begins_with("hist#")
        )["Items"]
        assert entry["Event"] == HISTORY_EVENT_NOT_RUN
        assert set(entry["Details"]["overrides"]) == set(self.OVERRIDES)

    def test_the_run_record_keeps_them(self, rows):
        document = rows.get_document(KEY, consistent_read=True)
        document.config_overrides = dict(self.OVERRIDES)

        rows.create_document_run(document, run_id="r1", manifest_uri="s3://m/r1")

        item = rows.client.get_item({"PK": f"doc#{KEY}", "SK": "run#r1"})
        assert {k: float(v) for k, v in item["ConfigOverrides"].items()} == (
            self.OVERRIDES
        )

    def test_a_request_without_them_removes_an_earlier_runs_from_the_row(self, rows):
        """The row write owns ConfigOverrides: a run with none removes them."""
        rows.update_review_attributes(KEY, {"ConfigOverrides": self.OVERRIDES})

        _send(rows, _Queue(), _History())

        assert "ConfigOverrides" not in _row(rows)
        assert rows.get_document(KEY, consistent_read=True).config_overrides is None
