# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every way a review ends records one review result (moto HITLTable)."""

from __future__ import annotations

import logging
import time
from unittest.mock import MagicMock

import pytest

from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.exceptions import ReviewValidationError
from idp_common.review_queues.models import CallerContext, ReviewItemRecord
from idp_common.review_queues.queue_defs import QueueDefinition
from idp_common.review_queues.service import ReviewQueueService
from idp_common.review_queues.store import ReviewStore, item_to_dynamo

from ._table import REGION

pytestmark = pytest.mark.unit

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
NOTE = "the stamp looks forged"
SKIP_REASON = "Other (see note)"


@pytest.fixture
def service(review_table):
    store = ReviewStore(review_table, region=REGION)
    directory = QueueDirectory(store.queue_defs)
    store.queue_defs.put(
        QueueDefinition(
            id="claims",
            eligible_annotators=[ANN.email],
            accepted_reasons=[{"key": "checked", "label": "Checked"}],
            rerouted_reasons=[
                {
                    "key": "fraud_team",
                    "label": "Reroute to Fraud team",
                    "target": "Fraud team",
                }
            ],
        ),
        create=True,
    )
    store.queue_defs.put(
        QueueDefinition(id="fraud", eligible_annotators=[ANN.email]), create=True
    )
    return ReviewQueueService(
        store,
        directory,
        notifier=MagicMock(),
        finalize_sender=MagicMock(),
        s3=MagicMock(),
        output_bucket="out",
    )


def _seed(service, doc_key, *, state="CLAIMED", queue="claims", **extra):
    now_ms = int(time.time() * 1000)
    fields = dict(
        doc_key=doc_key,
        cycle_id=CYCLE,
        profile="default",
        queue=queue,
        state=state,
        enqueued_at="2026-11-30T00:00:00.000Z",
        enqueued_at_ms=now_ms,
        sections=["1"],
        version=1,
        status_sequence=3,
        phase1_run_id="run-1",
    )
    if state == "CLAIMED":
        fields.update(
            owner_key=ANN.reviewer_key,
            owner_email=ANN.email,
            claimed_at_ms=now_ms,
            lease_expires_at_ms=now_ms + 3_600_000,
        )
    fields.update(extra)
    service.store.client.put_item(item_to_dynamo(ReviewItemRecord(**fields)))


def _latest(service, doc_key):
    return service.store.get_item(doc_key).recorded_results[-1]


def _published(service):
    """The status objects the action wrote: (body, metadata) per write."""
    return [
        (c.args[0], c.kwargs.get("metadata"))
        for c in service.s3.write_content.call_args_list
    ]


def test_complete_records_accepted_with_reason_and_note(service):
    _seed(service, "a.pdf")
    view = service.complete(ANN, "a.pdf", CYCLE, reason="checked", review_note=NOTE)
    latest = _latest(service, "a.pdf")
    assert latest.model_dump() == {
        "review_result": "accepted",
        "review_reason": "checked",
        "review_reason_label": "Checked",
        "review_target": None,
        "review_note": NOTE,
        "reviewed_by": ANN.email,
        "reviewed_at": latest.reviewed_at,
        "review_queue": "claims",
    }
    assert (view.review_result, view.review_reason) == ("accepted", "checked")
    assert service.store.get_item("a.pdf").disposition == "complete"


def test_complete_needs_a_reason_when_the_list_has_entries(service):
    _seed(service, "a2.pdf")
    with pytest.raises(ReviewValidationError) as exc:
        service.complete(ANN, "a2.pdf", CYCLE)
    assert exc.value.code == "REASON_REQUIRED"
    assert service.store.get_item("a2.pdf").state == "CLAIMED"


def test_complete_rerouted_records_target(service):
    _seed(service, "b.pdf")
    view = service.complete(
        ANN,
        "b.pdf",
        CYCLE,
        review_result="rerouted",
        reason="fraud_team",
        review_note=NOTE,
    )
    latest = _latest(service, "b.pdf")
    assert (latest.review_result, latest.review_reason, latest.review_target) == (
        "rerouted",
        "fraud_team",
        "Fraud team",
    )
    assert view.review_target == "Fraud team"
    # A reroute completes: routing decides where the document goes next.
    assert service.store.get_item("b.pdf").disposition == "complete"


def test_complete_refuses_an_unknown_reroute_reason(service):
    _seed(service, "b2.pdf")
    with pytest.raises(ReviewValidationError) as exc:
        service.complete(
            ANN, "b2.pdf", CYCLE, review_result="rerouted", reason="checked"
        )
    assert exc.value.code == "BAD_ARGUMENT"


def test_reject_records_result(service):
    _seed(service, "c.pdf")
    service.reject(ANN, "c.pdf", CYCLE, "Duplicate document", NOTE)
    latest = _latest(service, "c.pdf")
    assert (latest.review_result, latest.review_reason, latest.review_note) == (
        "rejected",
        "Duplicate document",
        NOTE,
    )
    stored = service.store.get_item("c.pdf")
    # The per-action fields are no longer written.
    assert (stored.reject_reason, stored.reject_note) == (None, None)


def test_release_records_result(service):
    _seed(service, "d.pdf")
    service.release(ANN, "d.pdf", CYCLE, "Out of time", NOTE)
    stored = service.store.get_item("d.pdf")
    assert stored.state == "OPEN"
    latest = stored.recorded_results[-1]
    assert (latest.review_result, latest.review_reason, latest.review_note) == (
        "released",
        "Out of time",
        NOTE,
    )


def test_skip_review_records_result(service):
    _seed(service, "e.pdf", state="OPEN")
    service.skip_all_reviews(
        ADMIN,
        "e.pdf",
        CYCLE,
        reason=SKIP_REASON,
        review_note=NOTE,
        source="review_queue",
    )
    latest = _latest(service, "e.pdf")
    assert (latest.review_result, latest.review_reason, latest.reviewed_by) == (
        "skipped",
        SKIP_REASON,
        ADMIN.email,
    )


def test_skip_all_records_result(service):
    _seed(service, "f.pdf", state="OPEN")
    service.skip_all_reviews(ANN, "f.pdf", CYCLE, reason=SKIP_REASON, job_id="brj-1")
    latest = _latest(service, "f.pdf")
    assert (latest.review_result, latest.review_note) == ("skipped", None)


def test_move_records_result(service):
    _seed(service, "g.pdf")
    service.move(ADMIN, "g.pdf", CYCLE, "fraud", review_note=NOTE)
    stored = service.store.get_item("g.pdf")
    latest = stored.recorded_results[-1]
    assert stored.queue == "fraud"
    # The queue the item left, with no reason.
    assert (latest.review_result, latest.review_queue, latest.review_reason) == (
        "moved",
        "claims",
        None,
    )
    assert latest.review_note == NOTE


def test_send_back_records_result(service):
    _seed(service, "h.pdf")
    assert service.withdraw(
        "h.pdf",
        "sent_back",
        actor=ANN.email,
        expected_cycle=CYCLE,
        history_event="sent_back",
        details={"start_step": "classification", "note": NOTE},
    )
    stored = service.store.get_item("h.pdf")
    assert stored.state == "WITHDRAWN"
    latest = stored.recorded_results[-1]
    assert (latest.review_result, latest.reviewed_by, latest.review_note) == (
        "sent_back",
        ANN.email,
        NOTE,
    )


def test_another_withdrawal_records_no_result(service):
    _seed(service, "h2.pdf")
    service.withdraw("h2.pdf", "reprocessed")
    assert service.store.get_item("h2.pdf").recorded_results == []


def test_release_and_move_republish_in_review_status(service):
    _seed(service, "i.pdf")
    service.release(ANN, "i.pdf", CYCLE, "Out of time")
    _seed(service, "j.pdf")
    service.move(ADMIN, "j.pdf", CYCLE, "fraud")
    [(released, released_meta), (moved, moved_meta)] = _published(service)
    assert (released["status"], released["review_result"]) == ("in_review", "released")
    assert (moved["status"], moved["review_result"]) == ("in_review", "moved")
    # The sequence the action's own write took (seeded at 3).
    assert released["sequence"] == moved["sequence"] == 4
    assert service.store.get_item("i.pdf").status_sequence == 4
    assert released_meta["review-result"] == "released"


def test_a_failed_publish_never_fails_the_action(service):
    service.s3.write_content.side_effect = RuntimeError("s3 down")
    _seed(service, "k.pdf")
    view = service.release(ANN, "k.pdf", CYCLE, "Out of time")
    assert view.state == "OPEN"


def test_status_sequence_bumped_in_the_action_write(service, monkeypatch):
    _seed(service, "l.pdf")
    replaced, transitions = [], []
    real_replace = service.store.replace_item
    monkeypatch.setattr(
        service.store,
        "replace_item",
        lambda record, **kw: (replaced.append(record), real_replace(record, **kw))[1],
    )
    monkeypatch.setattr(
        service.store,
        "transition",
        lambda *a, **kw: transitions.append(a),
    )
    service.complete(ANN, "l.pdf", CYCLE, reason="checked")
    assert len(replaced) == 1 and replaced[0].status_sequence == 4
    assert transitions == []
    [(body, _meta)] = _published(service)
    assert body["sequence"] == 4 and body["status"] == "in_review"


def test_detail_returns_latest_and_earlier(service):
    _seed(service, "m.pdf")
    service.move(ADMIN, "m.pdf", CYCLE, "fraud", review_note="first")
    service.claim(ANN, "m.pdf", CYCLE)
    service.release(ANN, "m.pdf", CYCLE, "Out of time", "second")
    detail = service.get_item_detail(ADMIN, "m.pdf")
    assert (detail.review_result.review_result, detail.review_result.review_note) == (
        "released",
        "second",
    )
    assert [(r.review_result, r.review_note) for r in detail.review_results] == [
        ("moved", "first")
    ]
    dumped = detail.dump()
    assert dumped["reviewResult"]["reviewNote"] == "second"
    assert dumped["releaseReasons"] and dumped["acceptedReasons"] == []
    assert dumped["item"]["reviewResult"] == "released"
    # A listing view carries no note.
    assert "reviewNote" not in dumped["item"]


def test_detail_names_each_result_queue(service):
    """A result's queue is shown by its definition's name, or a readable id."""
    service.store.queue_defs.put(
        QueueDefinition(id="desk_eu", name="Fraud Desk (EU)"), create=True
    )
    _seed(service, "q.pdf")
    service.move(ADMIN, "q.pdf", CYCLE, "desk_eu", review_note="first")
    service.move(ADMIN, "q.pdf", CYCLE, "fraud")
    dumped = service.get_item_detail(ADMIN, "q.pdf").dump()
    assert [
        (r["reviewQueue"], r["reviewQueueName"]) for r in dumped["reviewResults"]
    ] == [("claims", "Claims")]
    assert (
        dumped["reviewResult"]["reviewQueue"],
        dumped["reviewResult"]["reviewQueueName"],
    ) == ("desk_eu", "Fraud Desk (EU)")


def test_the_detail_offers_the_queue_reason_lists(service):
    _seed(service, "n.pdf")
    detail = service.get_item_detail(ANN, "n.pdf").dump()
    assert detail["acceptedReasons"] == [
        {"key": "checked", "label": "Checked", "target": None}
    ]
    assert detail["reroutedReasons"] == [
        {
            "key": "fraud_team",
            "label": "Reroute to Fraud team",
            "target": "Fraud team",
        }
    ]


def test_notes_never_reach_notify_or_logs(service, caplog, monkeypatch):
    from idp_common.review_queues import notify as notify_module

    posted = MagicMock()
    monkeypatch.setattr(notify_module, "_post", posted)
    service.notify = notify_module
    caplog.set_level(logging.DEBUG)
    _seed(service, "o.pdf")
    service.move(ADMIN, "o.pdf", CYCLE, "fraud", review_note=NOTE)
    _seed(service, "p.pdf")
    service.skip_all_reviews(
        ADMIN, "p.pdf", CYCLE, reason=SKIP_REASON, review_note=NOTE, source="ui"
    )
    service.s3.write_content.side_effect = RuntimeError("s3 down")
    _seed(service, "q.pdf")
    service.release(ANN, "q.pdf", CYCLE, "Out of time", NOTE)
    # This package's own log lines (botocore's DEBUG request dumps are not ours).
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("idp_common")]
    assert ours and not any(NOTE in line for line in ours)
    # The move told the assignee; what was posted holds no note.
    assert posted.call_count >= 1
    assert NOTE not in repr(posted.call_args_list)
    for c in service.s3.write_content.call_args_list:
        assert NOTE not in repr(c.kwargs.get("metadata"))
