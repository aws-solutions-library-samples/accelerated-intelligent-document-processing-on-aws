# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Admin "Skip review" and deleting a queue that holds items (moto HITLTable).

Skip review takes an OPEN or assigned item out of review: it goes to FINALIZING with
disposition ``skipped``, its finalize run completes the document with the machine
results, and the review status object is written as ``not_reviewed``. Deleting a
queue moves its items to the Default queue, and is refused while one of them is
being finalized.
"""

import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from idp_common.review_queues import tracker
from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.exceptions import (
    ReviewAccessDenied,
    ReviewConflict,
    ReviewHeldByOther,
    ReviewValidationError,
)
from idp_common.review_queues.models import (
    CallerContext,
    ReviewItemRecord,
    RunRef,
    TrackerReviewContext,
)
from idp_common.review_queues.queue_defs import DEFAULT_QUEUE_ID, QueueDefinition
from idp_common.review_queues.service import ReviewQueueService
from idp_common.review_queues.statuses import QueueItemState
from idp_common.review_queues.store import ReviewStore, item_to_dynamo

from ._table import REGION

ADMIN = CallerContext(
    reviewer_key="admin@example.com",
    email="admin@example.com",
    groups=frozenset({"Admin"}),
    is_admin=True,
)
ANN = CallerContext(
    reviewer_key="ann@example.com",
    email="ann@example.com",
    groups=frozenset({"Annotator"}),
)
CYCLE = "0" * 21
REASON = "Other (see note)"


@pytest.fixture
def service(review_table):
    # The table's region, not the environment's: another suite in the same worker
    # may have changed AWS_DEFAULT_REGION.
    store = ReviewStore(review_table, region=REGION)
    directory = QueueDirectory(store.queue_defs)
    store.queue_defs.put(
        QueueDefinition(id="claims", priority=70, eligible_annotators=[ANN.email]),
        create=True,
    )
    return ReviewQueueService(
        store,
        directory,
        notifier=MagicMock(),
        finalize_sender=MagicMock(),
        s3=MagicMock(),
        output_bucket="out",
    )


def _seed(service, doc_key, *, queue="claims", state="OPEN", owner=None, **extra):
    now_ms = int(time.time() * 1000)
    fields = dict(
        doc_key=doc_key,
        cycle_id=CYCLE,
        profile="default",
        queue=queue,
        state=state,
        enqueued_at="2026-10-16T00:00:00.000Z",
        enqueued_at_ms=now_ms,
        sections=["1"],
        version=1,
    )
    if owner is not None:
        fields.update(
            owner_key=owner.reviewer_key,
            owner_email=owner.email,
            claimed_at_ms=now_ms,
            lease_expires_at_ms=now_ms + 3_600_000,
        )
    if state in ("HOLDING", "FINALIZING"):
        fields["sweep_at_ms"] = now_ms + 600_000
    fields.update(extra)
    record = ReviewItemRecord(**fields)
    service.store.client.put_item(item_to_dynamo(record))
    return record


def _history_events(service, doc_key):
    return [h.event for h in service.store.list_history(doc_key, CYCLE)]


@pytest.mark.unit
class TestSkipReview:
    """An Admin's Skip review is Skip All Reviews on one item (``review_queue``)."""

    def test_an_open_item_goes_to_finalizing_as_skipped(self, service):
        _seed(service, "a.pdf")
        view, _sent = service.skip_all_reviews(
            ADMIN,
            "a.pdf",
            CYCLE,
            reason=REASON,
            review_note="duplicate upload",
            source="review_queue",
        )
        stored = service.store.get_item("a.pdf")
        assert (stored.state, stored.disposition) == ("FINALIZING", "skipped")
        assert stored.disposed_by == ADMIN.email
        assert view.review_result == "skipped"
        latest = stored.recorded_results[-1]
        assert (latest.review_reason, latest.review_note, latest.reviewed_by) == (
            REASON,
            "duplicate upload",
            ADMIN.email,
        )
        service.finalize_sender.send.assert_called_once()
        assert _history_events(service, "a.pdf") == ["skipped"]
        [entry] = service.store.list_history("a.pdf", CYCLE)
        assert entry.details == {
            "reason": REASON,
            "note": "duplicate upload",
            "source": "review_queue",
            "result": "skipped",
            "review": latest.model_dump(exclude_none=True),
        }
        service.notify.claim_released.assert_not_called()

    def test_an_assigned_item_is_released_and_its_annotator_told(self, service):
        _seed(service, "b.pdf", state="CLAIMED", owner=ANN)
        service.skip_all_reviews(
            ADMIN, "b.pdf", CYCLE, reason=REASON, source="review_queue"
        )
        stored = service.store.get_item("b.pdf")
        assert stored.state == "FINALIZING" and stored.owner_key is None
        service.notify.claim_released.assert_called_once()
        _item, email, reason = service.notify.claim_released.call_args.args
        assert (email, reason) == (ANN.email, "skipped")
        # The assignee's open-claim counter is decremented.
        assert service.store.counter(ANN.reviewer_key) == -1

    @pytest.mark.parametrize("state", ["HOLDING", "FINALIZING", "COMPLETE"])
    def test_only_open_or_assigned_items(self, service, state):
        _seed(service, "c.pdf", state=state)
        with pytest.raises(ReviewConflict) as exc:
            service.skip_all_reviews(
                ADMIN, "c.pdf", CYCLE, reason=REASON, source="review_queue"
            )
        assert exc.value.code == "INVALID_STATE"

    def test_another_reviewers_claim_is_refused_to_a_non_admin(self, service):
        # Skip review itself is Admin only in the resolver (skipReviewItem).
        _seed(service, "d.pdf", state="CLAIMED", owner=ADMIN)
        with pytest.raises(ReviewHeldByOther):
            service.skip_all_reviews(
                ANN, "d.pdf", CYCLE, reason=REASON, source="review_queue"
            )
        assert service.store.get_item("d.pdf").state == "CLAIMED"

    def test_remove_is_gone(self, service):
        assert not hasattr(service, "remove")


def _finalize_ctx(item):
    return TrackerReviewContext(
        kind="finalize", item=item, token=item.finalize_token, outcome="complete"
    )


@pytest.mark.unit
class TestSkippedFinalizeRun:
    def test_skipped_publishes_not_reviewed_and_keeps_status_uri(self, service):
        _seed(service, "e.pdf", phase1_run_id="run-1")
        service.skip_all_reviews(
            ADMIN, "e.pdf", CYCLE, reason=REASON, source="review_queue"
        )
        item = service.store.get_item("e.pdf")
        ctx = tracker.load_context(
            "finalize", item.finalize_token, "e.pdf", None, service.store
        )
        assert ctx is not None and ctx.outcome == "complete"
        s3 = MagicMock()
        documents = MagicMock()
        tracker.after_completion(
            ctx,
            workflow_status="SUCCEEDED",
            run_ref=RunRef(run_id="run-2", manifest_uri="s3://out/m.json"),
            document=SimpleNamespace(metering={}),
            store=service.store,
            s3=s3,
            output_bucket="out",
            notifier=MagicMock(),
            document_service=documents,
            retention_days=30,
        )
        s3.delete_content.assert_not_called()
        s3.write_content.assert_called_once()
        body = s3.write_content.call_args.args[0]
        assert (body["status"], body["disposition"]) == ("not_reviewed", None)
        assert body["review_result"] == "skipped"
        assert body["final_output"]["run_id"] == "run-2"
        (attrs,) = documents.update_review_attributes.call_args.args[1:2]
        assert attrs["ReviewStatusUri"] == "s3://out/e.pdf/review/status.json"
        assert attrs["ReviewResult"] == "skipped"
        assert (
            "ReviewStatusUri"
            not in documents.update_review_attributes.call_args.kwargs["remove_attrs"]
        )
        done = service.store.get_item("e.pdf")
        assert (done.state, done.disposition) == (
            QueueItemState.COMPLETE.value,
            "skipped",
        )
        assert tracker.reporting_info(ctx).disposition == "skipped"

    def test_a_completed_review_still_publishes_its_status_object(self, service):
        _seed(service, "f.pdf", state="CLAIMED", owner=ANN)
        service.complete(ANN, "f.pdf", CYCLE)
        item = service.store.get_item("f.pdf")
        s3 = MagicMock()
        tracker.after_completion(
            _finalize_ctx(item),
            workflow_status="SUCCEEDED",
            run_ref=None,
            document=SimpleNamespace(metering={}),
            store=service.store,
            s3=s3,
            output_bucket="out",
            notifier=MagicMock(),
            document_service=MagicMock(),
            retention_days=30,
        )
        s3.write_content.assert_called_once()
        s3.delete_content.assert_not_called()


@pytest.mark.unit
class TestDeleteQueue:
    def test_items_move_to_default_and_the_queue_is_deleted(self, service):
        _seed(service, "open.pdf")
        _seed(service, "held.pdf", state="CLAIMED", owner=ANN)
        _seed(service, "hold.pdf", state="HOLDING")
        _seed(service, "other.pdf", queue=DEFAULT_QUEUE_ID)
        moved = service.delete_queue(ADMIN, "claims")
        assert moved == 3
        for key in ("open.pdf", "held.pdf", "hold.pdf"):
            item = service.store.get_item(key)
            assert item.queue == DEFAULT_QUEUE_ID, key
        assert service.store.get_item("held.pdf").state == "OPEN"
        assert service.store.get_item("hold.pdf").state == "HOLDING"
        _item, email, reason = service.notify.claim_released.call_args.args
        assert (email, reason) == (ANN.email, "move")
        assert service.store.queue_defs.get("claims") is None

    def test_refused_while_an_item_is_finalizing(self, service):
        _seed(service, "open.pdf")
        _seed(service, "fin.pdf", state="FINALIZING", finalize_token="t")
        with pytest.raises(ReviewConflict) as exc:
            service.delete_queue(ADMIN, "claims")
        assert exc.value.code == "QUEUE_FINALIZING"
        assert service.store.get_item("open.pdf").queue == "claims"
        assert service.store.queue_defs.get("claims") is not None

    @pytest.mark.parametrize(
        "refusal",
        [
            ReviewConflict("QUEUE_CHANGED", "changed"),
            RuntimeError("throttled"),
        ],
        ids=["queue-changed", "fault"],
    )
    def test_a_refused_delete_moves_nothing(self, service, monkeypatch, refusal):
        # The definition is deleted before any item moves, so a delete that is
        # refused leaves the queue and every item in it as they were.
        _seed(service, "open.pdf")
        _seed(service, "held.pdf", state="CLAIMED", owner=ANN)
        _seed(service, "hold.pdf", state="HOLDING")

        def refused(_queue_id):
            raise refusal

        monkeypatch.setattr(service.directory.queue_defs, "delete", refused)
        with pytest.raises(type(refusal)):
            service.delete_queue(ADMIN, "claims")
        for key in ("open.pdf", "held.pdf", "hold.pdf"):
            assert service.store.get_item(key).queue == "claims", key
        held = service.store.get_item("held.pdf")
        assert (held.state, held.owner_email) == ("CLAIMED", ANN.email)
        service.notify.claim_released.assert_not_called()
        assert "moved" not in _history_events(service, "open.pdf")
        assert service.store.queue_defs.read_current("claims") is not None

    def test_the_definition_is_deleted_before_an_item_moves(self, service):
        _seed(service, "open.pdf")
        defs = service.directory.queue_defs
        seen = []
        real_move = service.move

        def move(*args, **kwargs):
            seen.append(defs.read_current("claims"))
            return real_move(*args, **kwargs)

        service.move = move
        assert service.delete_queue(ADMIN, "claims") == 1
        assert seen == [None]

    def test_deleting_again_moves_what_a_failed_run_left(self, service):
        # A run that deleted the definition and then failed part-way left items in
        # a queue that no longer exists; deleting it again moves them.
        _seed(service, "open.pdf")
        _seed(service, "hold.pdf", state="HOLDING")
        service.directory.queue_defs.delete("claims")
        assert service.delete_queue(ADMIN, "claims") == 2
        for key in ("open.pdf", "hold.pdf"):
            assert service.store.get_item(key).queue == DEFAULT_QUEUE_ID, key

    def test_default_is_protected_and_admin_only(self, service):
        with pytest.raises(ReviewValidationError) as exc:
            service.delete_queue(ADMIN, "Default")
        assert exc.value.code == "PROTECTED_QUEUE"
        with pytest.raises(ReviewAccessDenied):
            service.delete_queue(ANN, "claims")


@pytest.mark.unit
class TestActivation:
    def _hold(self, service, queue):
        item = _seed(
            service,
            "g.pdf",
            queue=queue,
            state="HOLDING",
            phase1_execution_arn="arn:exec",
        )
        tracker.after_completion(
            TrackerReviewContext(kind="hold", item=item),
            workflow_status="SUCCEEDED",
            run_ref=None,
            document=SimpleNamespace(metering={}),
            store=service.store,
            s3=MagicMock(),
            output_bucket="out",
            notifier=MagicMock(),
            document_service=MagicMock(),
            retention_days=30,
        )
        return service.store.get_item("g.pdf")

    def test_an_item_whose_queue_was_deleted_opens_in_default(self, service):
        active = self._hold(service, "gone")
        assert (active.state, active.queue) == ("OPEN", DEFAULT_QUEUE_ID)
        assert (
            active.priority == service.store.queue_defs.get(DEFAULT_QUEUE_ID).priority
        )

    def test_an_item_whose_queue_exists_stays_there(self, service):
        active = self._hold(service, "claims")
        assert (active.state, active.queue) == ("OPEN", "claims")
