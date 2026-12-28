# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Send to review (``send_to_review.SendToReviewService``) on moto."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import boto3
import pytest

from idp_common.review_queues import tracker
from idp_common.review_queues.bulk_models import (
    BulkOutcome,
    ReviewCaller,
    SendToReviewRequest,
)
from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.exceptions import ReviewValidationError
from idp_common.review_queues.models import CallerContext, ReviewResultEntry
from idp_common.review_queues.queue_defs import DEFAULT_QUEUE_ID, QueueDefinition
from idp_common.review_queues.send_to_review import SENT_EVENT, SendToReviewService
from idp_common.review_queues.service import ReviewQueueService
from idp_common.review_queues.store import ReviewStore
from idp_common.run_plan.restart import layout_of

from ._table import REGION

USAGE = {"OCR/textract/analyze_document": {"pages": 2}}
REV = ReviewCaller(
    reviewer_key="rev@x", username="rev", email="rev@x", groups=frozenset({"Reviewer"})
)
SCOPED = ReviewCaller(
    reviewer_key="sc@x",
    email="sc@x",
    groups=frozenset({"Reviewer"}),
    allowed_versions=["claims"],
)


#: The attributes a workflow's run_profile step submits its document with.
READ_ATTRIBUTES = {
    "case_id": "c-0193a5b2c4d5",
    "step_id": "read",
    "order_number": "1042",
}


def _document(key):
    return SimpleNamespace(
        input_key=key,
        config_version="claims",
        config_revision=3,
        sections=[
            SimpleNamespace(section_id="1", page_ids=["1", "2"]),
            SimpleNamespace(section_id="2", page_ids=["3"]),
        ],
        metering=dict(USAGE),
        metering_baseline={},
        attributes=dict(READ_ATTRIBUTES) if key.startswith("workflows/") else {},
    )


@pytest.fixture
def env(review_table):
    ddb = boto3.resource("dynamodb", region_name=REGION)
    ddb.create_table(
        TableName="tracking",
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
    store = ReviewStore(review_table, region=REGION)
    store.queue_defs.put(QueueDefinition(id=DEFAULT_QUEUE_ID), create=True)
    s3 = MagicMock()
    notifier = MagicMock()
    sender = SendToReviewService(
        store,
        ddb.Table("tracking"),
        _document,
        s3,
        "out",
        notifier=notifier,
        retention_days=30,
        sync_limit=lambda: 5,
    )
    return SimpleNamespace(
        store=store, table=ddb.Table("tracking"), s3=s3, sender=sender
    )


def _row(env, key, **attrs):
    env.table.put_item(
        Item={
            "PK": f"doc#{key}",
            "SK": "none",
            "ConfigVersion": "claims",
            "ObjectStatus": "COMPLETED",
            **attrs,
        }
    )


def _tracking(env, key):
    return env.table.get_item(Key={"PK": f"doc#{key}", "SK": "none"})["Item"]


def _send(env, *keys, caller=REV):
    return env.sender.send(
        caller,
        SendToReviewRequest(object_keys=list(keys), reason="Spot check", note="n"),
    )


@pytest.mark.unit
class TestSend:
    def test_a_finished_document_becomes_an_open_item(self, env):
        _row(env, "a.pdf", HITLStatus="Review Skipped", HITLCompleted=True)
        result = _send(env, "a.pdf")
        assert result.results[0].outcome is BulkOutcome.SENT
        item = env.store.get_item("a.pdf")
        assert (item.state, item.origin, item.queue) == (
            "OPEN",
            "manual",
            DEFAULT_QUEUE_ID,
        )
        assert item.sections == ["1", "2"] and item.sweep_at_ms is None
        assert json.loads(item.phase1_metering_json) == USAGE
        assert item.manual_request.reason == "Spot check"
        row = _tracking(env, "a.pdf")
        assert row["HITLStatus"] == "in_review" and "HITLCompleted" not in row
        assert row["ReviewCycleId"] == item.cycle_id
        assert [h.event for h in env.store.list_history("a.pdf", item.cycle_id)] == [
            SENT_EVENT
        ]
        env.s3.write_content.assert_called()

    def test_a_document_a_workflow_read_names_its_case(self, env):
        read = "workflows/c-0193a5b2c4d5/read/packet.pdf"
        for key in (read, "b.pdf"):
            _row(env, key)
        _send(env, read, "b.pdf")
        assert env.store.get_item(read).case_title == "Order number 1042"
        assert env.store.get_item("b.pdf").case_title is None

    def test_a_document_no_workflow_read_gets_no_case_title(self, env):
        # The attributes a workflow sets, on documents no workflow submitted.
        keys = ("in/packet.pdf", "workflows/c-other/read/packet.pdf")
        env.sender.get_document = lambda key: SimpleNamespace(
            **{**vars(_document(key)), "attributes": dict(READ_ATTRIBUTES)}
        )
        for key in keys:
            _row(env, key)
        _send(env, *keys)
        for key in keys:
            assert env.store.get_item(key).state == "OPEN"
            assert env.store.get_item(key).case_title is None

    def test_the_view_carries_the_send_reason(self, env):
        from idp_common.review_queues.service import item_view

        _row(env, "v.pdf")
        _send(env, "v.pdf")
        view = item_view(env.store.get_item("v.pdf")).dump()
        assert view["sentToReview"]["reason"] == "Spot check"

    def test_an_item_sent_by_hand_records_no_processing_mode(self, env):
        """No run placed it, so no mode is known; the field is there and null."""
        from idp_common.review_queues.service import item_view

        _row(env, "m.pdf")
        _send(env, "m.pdf")
        item = env.store.get_item("m.pdf")
        assert item.processing_mode is None
        view = item_view(item).dump()
        assert "processingMode" in view and view["processingMode"] is None

    def test_an_item_sent_by_hand_records_the_documents_sections(self, env):
        """The layout a regrouped section is told apart against when the review
        is completed, as a placement by a run records it."""
        _row(env, "l.pdf")
        _send(env, "l.pdf")
        item = env.store.get_item("l.pdf")
        assert item.placed_layout == layout_of(_document("l.pdf"))
        assert sorted(item.placed_layout) == ["1", "2"]
        assert item.placed_layout["1"] != item.placed_layout["2"]
        assert (item.restart_step, item.restart_sections) == (None, [])

    def test_the_default_queue_off_refuses_every_key(self, env):
        env.store.queue_defs.put(
            QueueDefinition(id=DEFAULT_QUEUE_ID, enabled=False), create=False
        )
        _row(env, "off.pdf")
        result = _send(env, "off.pdf", "other.pdf")
        assert {r.outcome for r in result.results} == {BulkOutcome.REVIEW_QUEUE_OFF}

    @pytest.mark.parametrize(
        "attrs,outcome",
        [
            ({"ObjectStatus": "RUNNING"}, BulkOutcome.NOT_FINISHED_PROCESSING),
            ({"TestSetId": "ts"}, BulkOutcome.TEST_STUDIO_EXCLUDED),
            ({"HITLStatus": "Review Pending"}, BulkOutcome.ALREADY_IN_REVIEW),
            ({"HITLStatus": "in_review"}, BulkOutcome.ALREADY_IN_REVIEW),
        ],
    )
    def test_refusals(self, env, attrs, outcome):
        _row(env, "r.pdf", **attrs)
        assert _send(env, "r.pdf").results[0].outcome is outcome
        assert env.store.get_item("r.pdf") is None

    def test_a_run_document_without_a_test_set_id_is_left_out(self, env):
        """A Test Studio run's document is recognised by its ``SubmissionSource``,
        or by its run's folder when the run has a record, as well as by a
        ``TestSetId``."""
        _row(env, "s.pdf", SubmissionSource="test-studio")
        _row(env, "run-7/f.pdf")
        env.table.put_item(Item={"PK": "testrun#run-7", "SK": "metadata"})
        result = _send(env, "s.pdf", "run-7/f.pdf")
        assert {r.outcome for r in result.results} == {BulkOutcome.TEST_STUDIO_EXCLUDED}
        assert env.store.get_item("s.pdf") is None
        assert env.store.get_item("run-7/f.pdf") is None

    def test_out_of_scope_reads_like_an_unknown_key(self, env):
        _row(env, "o.pdf", ConfigVersion="other")
        outcomes = {
            r.outcome for r in _send(env, "o.pdf", "missing.pdf", caller=SCOPED).results
        }
        assert outcomes == {BulkOutcome.NOT_PERMITTED}

    def test_a_live_item_is_already_in_review(self, env):
        _row(env, "l.pdf")
        _send(env, "l.pdf")
        assert _send(env, "l.pdf").results[0].outcome is BulkOutcome.ALREADY_IN_REVIEW

    def test_more_keys_than_the_limit_is_a_bad_argument(self, env):
        with pytest.raises(ReviewValidationError):
            _send(env, *[f"{i}.pdf" for i in range(6)])

    def test_losing_the_tracking_race_deletes_the_item(self, env):
        _row(env, "race.pdf")
        real = env.sender._mark_tracking

        def _race(record):
            env.table.update_item(
                Key={"PK": "doc#race.pdf", "SK": "none"},
                UpdateExpression="SET HITLStatus = :s",
                ExpressionAttributeValues={":s": "Review Pending"},
            )
            return real(record)

        env.sender._mark_tracking = _race
        assert (
            _send(env, "race.pdf").results[0].outcome is BulkOutcome.ALREADY_IN_REVIEW
        )
        assert env.store.get_item("race.pdf") is None

    def test_a_publish_failure_is_abandoned_and_the_row_restored(self, env):
        _row(env, "p.pdf", HITLStatus="Review Completed", HITLCompleted=True)
        env.s3.write_content.side_effect = RuntimeError("s3 down")
        assert _send(env, "p.pdf").results[0].outcome is BulkOutcome.FAILED
        assert env.store.get_item("p.pdf") is None
        row = _tracking(env, "p.pdf")
        assert row["HITLStatus"] == "Review Completed" and row["HITLCompleted"] is True
        assert "ReviewCycleId" not in row

    def test_a_second_send_after_the_review_finished(self, env):
        _row(env, "twice.pdf")
        _send(env, "twice.pdf")
        item = env.store.get_item("twice.pdf")
        item.state = "COMPLETE"
        env.store.replace_item(
            item.model_copy(update={"version": item.version + 1}),
            expected_version=item.version,
        )
        env.table.update_item(
            Key={"PK": "doc#twice.pdf", "SK": "none"},
            UpdateExpression="SET HITLStatus = :s",
            ExpressionAttributeValues={":s": "complete"},
        )
        assert _send(env, "twice.pdf").results[0].outcome is BulkOutcome.SENT
        again = env.store.get_item("twice.pdf")
        assert again.cycle_id != item.cycle_id and again.state == "OPEN"

    def _finished_review(self, env, key, *, queued):
        """A sent document whose review finished with a reroute; ``queued`` is the
        tracking row's ``QueuedTime`` afterwards."""
        _row(env, key, QueuedTime=queued)
        _send(env, key)
        item = env.store.get_item(key)
        done = item.model_copy(
            update={
                "version": item.version + 1,
                "state": "COMPLETE",
                "finalized_at": "2026-11-30T11:00:00.000Z",
                "status_sequence": 6,
                "recorded_results": [
                    ReviewResultEntry(
                        review_result="rerouted",
                        review_reason="fraud_team",
                        review_reason_label="Reroute to Fraud team",
                        review_target="Fraud team",
                        review_note="forged",
                        reviewed_at="2026-11-30T10:59:00.000Z",
                    )
                ],
            }
        )
        env.store.replace_item(done, expected_version=item.version)
        env.table.update_item(
            Key={"PK": f"doc#{key}", "SK": "none"},
            UpdateExpression="SET HITLStatus = :s",
            ExpressionAttributeValues={":s": "complete"},
        )
        return done

    def test_carries_after_finished_review(self, env):
        done = self._finished_review(
            env, "carry.pdf", queued="2026-11-30T08:00:00.000000+00:00"
        )
        assert _send(env, "carry.pdf").results[0].outcome is BulkOutcome.SENT
        again = env.store.get_item("carry.pdf")
        assert again.recorded_results == done.recorded_results
        # The next status object is later than the last one.
        assert again.status_sequence > done.status_sequence
        row = _tracking(env, "carry.pdf")
        assert (row["ReviewResult"], row["ReviewTarget"]) == ("rerouted", "Fraud team")
        assert "ReviewNote" not in row and "forged" not in str(row)

    def test_resets_after_later_reprocess(self, env):
        self._finished_review(
            env, "reset.pdf", queued="2026-11-30T12:00:00.000000+00:00"
        )
        assert _send(env, "reset.pdf").results[0].outcome is BulkOutcome.SENT
        again = env.store.get_item("reset.pdf")
        assert again.recorded_results == []
        assert "ReviewResult" not in _tracking(env, "reset.pdf")


@pytest.mark.unit
class TestFullCycle:
    def test_send_claim_complete_finalize_carries_the_usage_baseline(self, env):
        _row(env, "c.pdf")
        _send(env, "c.pdf")
        service = ReviewQueueService(
            env.store,
            QueueDirectory(env.store.queue_defs),
            notifier=MagicMock(),
            finalize_sender=MagicMock(),
            s3=MagicMock(),
            output_bucket="out",
        )
        caller = CallerContext(
            reviewer_key="rev@x", email="rev@x", groups=frozenset({"Reviewer"})
        )
        item = env.store.get_item("c.pdf")
        service.claim(caller, "c.pdf", item.cycle_id)
        service.complete(caller, "c.pdf", item.cycle_id)
        done = env.store.get_item("c.pdf")
        assert (done.state, done.disposition) == ("FINALIZING", "complete")
        service.finalize_sender.send.assert_called_once()
        ctx = tracker.load_context(
            "finalize", done.finalize_token, "c.pdf", None, env.store
        )
        assert ctx is not None and ctx.outcome == "complete"
        processed = SimpleNamespace(
            metering={"Summarization/x": {"t": 1}}, metering_baseline={}
        )
        tracking_doc, _ = tracker.apply_overrides(ctx, processed)
        assert tracking_doc.metering_baseline == USAGE


@pytest.mark.unit
class TestAbandon:
    def test_abandon_restores_a_row_that_had_no_status(self, env):
        _row(env, "x.pdf")
        _send(env, "x.pdf")
        env.sender.abandon(env.store.get_item("x.pdf"))
        row = _tracking(env, "x.pdf")
        assert "HITLStatus" not in row and "ReviewQueue" not in row
        assert env.store.get_item("x.pdf") is None


@pytest.mark.unit
class TestSendCarriesEarlierResults:
    def test_the_status_object_of_a_document_with_results_is_1_2(self, env):
        """A document sent to review after a questionnaire queue answered it in
        this processing publishes those results (#1980)."""
        earlier = "1" * 21
        env.store.client.put_item(
            {
                "PK": "DOC#a.pdf",
                "SK": f"RESULT#{earlier}",
                "ResultJson": json.dumps({"queue": "check", "cycle_id": earlier}),
            }
        )
        document = _document("a.pdf")
        document.review_results = [{"queue": "check", "cycle_id": earlier}]
        env.sender.get_document = lambda key: document
        _row(env, "a.pdf", HITLStatus="Review Skipped", HITLCompleted=True)
        assert _send(env, "a.pdf").results[0].outcome is BulkOutcome.SENT
        written = env.s3.write_content.call_args.args[0]
        assert written["schema_version"] == "1.2"
        assert written["results"] == [{"queue": "check", "cycle_id": earlier}]
