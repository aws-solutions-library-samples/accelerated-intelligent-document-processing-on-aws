# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every queue history entry has its document history twin (FR-4, D3).

With a tracking table configured, the store writes each ``H#`` item's twin
(``doc#<key>`` / ``hist#…`` in the tracking table) in the same
``TransactWriteItems`` call, after every item whose cancellation reason a caller
reads by index, and marks the ``H#`` item ``Mirrored``. Moto, two tables.
"""

import json
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import boto3
import pytest
from boto3.dynamodb.conditions import Key

from idp_common.config.routing_models import RoutingTable, builtin_rules
from idp_common.dynamodb.client import DynamoDBTransactionCanceledError
from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.exceptions import ReviewConflict
from idp_common.review_queues.models import CallerContext, ReviewItemRecord, UserInfo
from idp_common.review_queues.queue_defs import DEFAULT_QUEUE_ID, QueueDefinition
from idp_common.review_queues.send_to_review import SendToReviewService
from idp_common.review_queues.service import ReviewQueueService
from idp_common.review_queues.store import ReviewStore, create_review_store
from idp_common.review_queues.sweeper import ReviewSweeper

from ..document_history._table import create_tracking_table, history_items, put_row
from . import test_send_to_review as send_suite
from ._case_item import KEY as CASE_KEY
from ._case_item import put_case_item
from ._table import REGION
from .test_routing_step import (
    _S3,
    FINALIZE_PLAN,
    _config,
    _decide,
    _document,
    _finalizing,
    _rule,
    _section,
    _seed,
)

pytestmark = pytest.mark.unit

TRACKING = "tracking-twin"
CYCLE = "0" * 21
ANN = CallerContext(
    reviewer_key="ann@example.com",
    email="ann@example.com",
    groups=frozenset({"Annotator"}),
)
ADMIN = CallerContext(
    reviewer_key="admin@example.com",
    email="admin@example.com",
    groups=frozenset({"Admin"}),
    is_admin=True,
)


@pytest.fixture(autouse=True)
def _no_metrics(monkeypatch):
    monkeypatch.setattr(
        "idp_common.review_queues.service._put_metric", lambda *a, **k: None
    )


class _Spy:
    """Records every transaction the store's client sends."""

    def __init__(self, client):
        self.calls: list[list[dict]] = []
        real = client.transact_write_items

        def spy(items):
            self.calls.append(list(items))
            return real(items)

        client.transact_write_items = spy


@pytest.fixture
def env(review_table, monkeypatch):
    tracking = create_tracking_table(TRACKING)
    store = ReviewStore(review_table, region=REGION, document_history_table=TRACKING)
    for definition in (
        QueueDefinition(
            id=DEFAULT_QUEUE_ID,
            eligible_annotators=[ANN.email],
            accepted_reasons=[{"key": "checked", "label": "Checked"}],
        ),
        QueueDefinition(id="high-value", priority=80, eligible_annotators=[ANN.email]),
    ):
        store.queue_defs.put(definition, create=True)
    spy = _Spy(store.client)
    service = ReviewQueueService(
        store,
        QueueDirectory(store.queue_defs),
        notifier=MagicMock(),
        finalize_sender=MagicMock(),
        s3=MagicMock(),
        output_bucket="out",
        user_lookup=lambda email: UserInfo(
            email=email, exists=True, groups=frozenset({"Annotator"})
        ),
    )
    return SimpleNamespace(store=store, tracking=tracking, spy=spy, service=service)


def _item(key, *, state="CLAIMED", queue=DEFAULT_QUEUE_ID, **extra):
    now_ms = int(time.time() * 1000)
    fields = dict(
        doc_key=key,
        cycle_id=CYCLE,
        profile="default",
        queue=queue,
        state=state,
        enqueued_at="2026-11-30T00:00:00.000Z",
        enqueued_at_ms=now_ms,
        sections=["1"],
        version=1,
        expires_after=int(time.time()) + 86_400,
        history_expires_after=int(time.time()) + 90 * 86_400,
    )
    if state == "CLAIMED":
        fields.update(
            owner_key=ANN.reviewer_key,
            owner_email=ANN.email,
            claimed_at_ms=now_ms,
            lease_expires_at_ms=now_ms + 3_600_000,
        )
    fields.update(extra)
    return ReviewItemRecord(**fields)


def _put(env, key, **fields):
    from idp_common.review_queues.store import item_to_dynamo

    record = _item(key, **fields)
    env.store.client.put_item(item_to_dynamo(record))
    put_row(env.tracking, key, expires_after=record.history_expires_after)
    return record


# ------------------------------------------------------------------ drivers
# Each one runs an action that writes queue history; returns its document key.


def _claim(env):
    _put(env, "claim.pdf", state="OPEN")
    env.service.claim(ANN, "claim.pdf", CYCLE)
    return "claim.pdf"


def _release(env):
    _put(env, "release.pdf")
    env.service.release(ANN, "release.pdf", CYCLE, "Out of time")
    return "release.pdf"


def _complete(env):
    _put(env, "complete.pdf")
    env.service.complete(ANN, "complete.pdf", CYCLE, reason="checked")
    return "complete.pdf"


def _reject(env):
    _put(env, "reject.pdf")
    env.service.reject(ANN, "reject.pdf", CYCLE, "Duplicate document")
    return "reject.pdf"


def _skip_review(env):
    _put(env, "skip.pdf", state="OPEN")
    env.service.skip_all_reviews(
        ADMIN, "skip.pdf", CYCLE, reason="Other (see note)", source="review_queue"
    )
    return "skip.pdf"


def _skip_all_reviews(env):
    _put(env, "skipall.pdf", state="OPEN")
    env.service.skip_all_reviews(
        ANN, "skipall.pdf", CYCLE, reason="Other (see note)", job_id="brj-1"
    )
    return "skipall.pdf"


def _finalize_send_failed(env):
    _put(env, "sendfail.pdf", state="OPEN")
    env.service.finalize_sender.send.side_effect = RuntimeError("queue down")
    env.service.skip_all_reviews(
        ANN, "sendfail.pdf", CYCLE, reason="Other (see note)", job_id="brj-2"
    )
    return "sendfail.pdf"


def _move(env):
    _put(env, "move.pdf")
    env.service.move(ADMIN, "move.pdf", CYCLE, "high-value")
    return "move.pdf"


def _reassign(env):
    _put(env, "reassign.pdf", state="OPEN")
    env.service.reassign(ADMIN, "reassign.pdf", CYCLE, ANN.email)
    return "reassign.pdf"


def _take_over(env):
    _put(env, "takeover.pdf")
    env.service.take_over(ADMIN, "takeover.pdf", CYCLE)
    return "takeover.pdf"


def _force_release(env):
    _put(env, "force.pdf")
    env.service.force_release(ADMIN, "force.pdf", CYCLE)
    return "force.pdf"


def _send_back(env):
    _put(env, "sendback.pdf")
    env.service.withdraw(
        "sendback.pdf",
        "sent_back",
        actor=ANN.email,
        expected_cycle=CYCLE,
        history_event="sent_back",
        details={"start_step": "classification"},
    )
    return "sendback.pdf"


def _withdraw(env):
    _put(env, "withdraw.pdf")
    env.service.withdraw("withdraw.pdf", "reprocessed")
    return "withdraw.pdf"


def _draft_saved(env):
    _put(env, "draft.pdf")
    env.service.save_draft(
        ANN, "draft.pdf", CYCLE, "1", {"inference_result": {"A": 1}}, None
    )
    return "draft.pdf"


def _routed_and_superseded(env):
    key = "routed.pdf"
    s3 = _S3()
    put_row(env.tracking, key, expires_after=int(time.time()) + 90 * 86_400)
    _seed(env.store, key, queue=DEFAULT_QUEUE_ID)
    document = _document(key, _section(key, s3, "1", alert=True))
    assert _decide(document, env.store, s3).decision == "hold"
    return key


def _second_opinion(limit=3):
    table = RoutingTable(
        rules=[
            _rule("second-opinion", "high-value", {"input": "reviewed", "test": "true"})
        ]
        + builtin_rules()
    )
    return _config(table=table, limit=limit)


def _rerouted(env):
    key = "rerouted.pdf"
    s3 = _S3()
    put_row(env.tracking, key, expires_after=int(time.time()) + 90 * 86_400)
    _finalizing(env.store, key, "complete")
    document = _document(key, _section(key, s3, "1", confirmed=True))
    decision = _decide(document, env.store, s3, _second_opinion(), plan=FINALIZE_PLAN)
    assert decision.decision == "hold"
    return key


def _placement_limit_reached(env):
    key = "limit.pdf"
    s3 = _S3()
    put_row(env.tracking, key, expires_after=int(time.time()) + 90 * 86_400)
    _finalizing(env.store, key, "complete", placement_count=2)
    document = _document(key, _section(key, s3, "1", confirmed=True))
    decision = _decide(
        document, env.store, s3, _second_opinion(limit=2), plan=FINALIZE_PLAN
    )
    assert decision.reason == "placement_limit"
    return key


def _routing_evaluation_failed(env):
    key = "evalfail.pdf"
    s3 = _S3()
    put_row(env.tracking, key, expires_after=int(time.time()) + 90 * 86_400)
    _finalizing(env.store, key, "complete")
    document = _document(key, _section(key, s3, "1", confirmed=True))
    decision = _decide(
        document,
        env.store,
        s3,
        _config(table=RoutingTable(engine="not-an-engine")),
        plan=FINALIZE_PLAN,
    )
    assert decision.reason == "evaluation_error"
    return key


def _sent_to_review(env):
    key = "sent.pdf"
    sender = SendToReviewService(
        env.store,
        env.tracking,
        send_suite._document,
        MagicMock(),
        "out",
        notifier=MagicMock(),
        retention_days=30,
        sync_limit=lambda: 5,
    )
    env.tracking.put_item(
        Item={
            "PK": f"doc#{key}",
            "SK": "none",
            "ConfigVersion": "claims",
            "ObjectStatus": "COMPLETED",
            "ExpiresAfter": int(time.time()) + 90 * 86_400,
        }
    )
    send_suite._send(SimpleNamespace(sender=sender), key)
    return key


def _lease_expired(env):
    now_ms = int(time.time() * 1000)
    record = _put(
        env, "lease.pdf", lease_expires_at_ms=now_ms - 1, sweep_at_ms=now_ms - 1
    )
    sweeper = ReviewSweeper(
        env.store,
        sfn_client=MagicMock(),
        lambda_client=MagicMock(),
        tracker_function_name="tracker",
        state_machine_arn="arn:aws:states:us-east-1:123456789012:stateMachine:sm",
        finalize_sender=MagicMock(),
        document_service=MagicMock(),
        directory=MagicMock(),
        notifier=MagicMock(),
        s3=MagicMock(),
        output_bucket="out",
        metrics=MagicMock(),
    )
    from idp_common.review_queues.models import SweepReport

    sweeper._visit_claimed(record, SweepReport())
    return "lease.pdf"


CASES = {
    "claim": (_claim, {"claimed"}),
    "release": (_release, {"released"}),
    "complete": (_complete, {"completed"}),
    "reject": (_reject, {"rejected"}),
    "skip_review": (_skip_review, {"skipped"}),
    "skip_all_reviews": (_skip_all_reviews, {"skipped"}),
    "move": (_move, {"moved"}),
    "reassign": (_reassign, {"reassigned"}),
    "take_over": (_take_over, {"taken_over"}),
    "force_release": (_force_release, {"force_released"}),
    "send_back": (_send_back, {"sent_back"}),
    "withdraw": (_withdraw, {"withdrawn"}),
    "draft_saved": (_draft_saved, {"draft_saved"}),
    "routed_superseded": (_routed_and_superseded, {"routed", "superseded"}),
    "rerouted": (_rerouted, {"rerouted", "routed"}),
    "placement_limit_reached": (
        _placement_limit_reached,
        {"placement_limit_reached"},
    ),
    "routing_evaluation_failed": (
        _routing_evaluation_failed,
        {"routing_evaluation_failed"},
    ),
    "sent_to_review": (_sent_to_review, {"sent_to_review"}),
    "lease_expired": (_lease_expired, {"lease_expired"}),
    "finalize_send_failed": (
        _finalize_send_failed,
        {"skipped", "finalize_send_failed"},
    ),
}


def _queue_history(env, key):
    table = boto3.resource("dynamodb", region_name=REGION).Table(env.store.table_name)
    return table.query(
        KeyConditionExpression=Key("PK").eq(f"DOC#{key}") & Key("SK").begins_with("H#")
    )["Items"]


@pytest.mark.parametrize("case", sorted(CASES))
def test_every_queue_history_write_has_a_document_twin(env, monkeypatch, case):
    # Routing reads the row's TTL from the tracking table this names.
    monkeypatch.setenv("DOCUMENT_HISTORY_TABLE", TRACKING)
    driver, events = CASES[case]

    key = driver(env)

    queue = _queue_history(env, key)
    twins = history_items(env.tracking, key)
    written = {h["Event"] for h in queue}
    assert events <= written, written
    # One twin per queue entry, with the same event, actor, time and TTL.
    assert sorted(h["Event"] for h in queue) == sorted(t["Event"] for t in twins)
    for h in queue:
        assert h["Mirrored"] is True
        _, cycle_id, ms, hex4 = h["SK"].split("#", 3)
        twin = next(t for t in twins if t["SourceId"] == f"{cycle_id}.{int(ms)}.{hex4}")
        assert (twin["Event"], twin.get("Actor"), twin["At"]) == (
            h["Event"],
            h.get("Actor"),
            h["At"],
        )
        assert (twin["Source"], twin["CycleId"]) == ("queue", cycle_id)
        assert twin.get("ExpiresAfter") == h.get("ExpiresAfter")
    # Each queue entry went out in the same transaction as its twin, the twin
    # last but for further entries.
    for call in env.spy.calls:
        queue_puts = [
            i
            for i, t in enumerate(call)
            if t.get("Put", {}).get("Item", {}).get("SK", "").startswith("H#")
        ]
        for index in queue_puts:
            twin = call[index + 1]["Put"]
            assert twin["TableName"] == TRACKING
            assert twin["Item"]["SK"].startswith("hist#")


def test_twin_in_same_transaction(env):
    _put(env, "one.pdf", state="OPEN")

    env.service.claim(ANN, "one.pdf", CYCLE)

    (call,) = env.spy.calls
    assert call[-1]["Put"]["TableName"] == TRACKING
    assert call[-1]["Put"]["Item"]["Event"] == "claimed"
    assert all("TableName" not in next(iter(t.values())) for t in call[:-1])


def test_reason_codes_0_and_1_unchanged(env, monkeypatch):
    """A claim reads the claim cap at index 1 (the counter). With the twin
    appended, a reviewer at the cap still gets CAP_REACHED, and nothing is
    recorded in the document's history."""
    _put(env, "cap.pdf", state="OPEN")
    cap = env.service._rq("default").max_claims_per_reviewer
    env.store.client.put_item(
        {"PK": f"R#{ANN.reviewer_key}", "SK": "COUNTER", "ActiveClaims": cap}
    )
    monkeypatch.setattr(env.service, "repair_counter", lambda key: False)

    with pytest.raises(ReviewConflict) as exc:
        env.service.claim(ANN, "cap.pdf", CYCLE)

    assert exc.value.code == "CAP_REACHED"
    call = env.spy.calls[-1]
    assert "TableName" not in call[0]["Put"] and "Update" in call[1]
    assert call[-1]["Put"]["TableName"] == TRACKING
    assert history_items(env.tracking, "cap.pdf") == []


def test_a_conflict_on_the_item_is_still_index_0(env):
    """An item someone else holds fails the item's own condition (index 0)."""
    _put(env, "taken.pdf", owner_key="bob@example.com", owner_email="bob@example.com")

    with pytest.raises(ReviewConflict) as exc:
        env.service.claim(ANN, "taken.pdf", CYCLE)

    assert exc.value.code == "ALREADY_CLAIMED"
    assert history_items(env.tracking, "taken.pdf") == []


def test_a_cancelled_transaction_writes_no_twin(env):
    record = _put(env, "stale.pdf", state="OPEN")
    stale = record.model_copy(update={"version": 99})
    with pytest.raises(DynamoDBTransactionCanceledError):
        env.store.replace_item(
            stale,
            expected_version=98,
            extra_txn=env.store.history_txn_items(
                "stale.pdf", CYCLE, "claimed", "x", {}, None, now_ms=1, now_iso="t"
            ),
        )
    assert history_items(env.tracking, "stale.pdf") == []


def test_no_twin_without_document_history_table(review_table, monkeypatch):
    monkeypatch.delenv("DOCUMENT_HISTORY_TABLE", raising=False)
    create_tracking_table(TRACKING)
    store = create_review_store(review_table)
    assert store is not None and store.document_history_table is None
    items = store.history_txn_items(
        "a.pdf", CYCLE, "claimed", "x", {}, 5, now_ms=1, now_iso="t"
    )
    assert len(items) == 1 and "Mirrored" not in items[0]["Put"]["Item"]

    monkeypatch.setenv("DOCUMENT_HISTORY_TABLE", TRACKING)
    twin_store = create_review_store(review_table)
    assert twin_store is not None and twin_store.document_history_table == TRACKING
    items = twin_store.history_txn_items(
        "a.pdf", CYCLE, "claimed", "x", {}, 5, now_ms=1, now_iso="t"
    )
    assert items[0]["Put"]["Item"]["Mirrored"] is True
    assert items[1]["Put"]["TableName"] == TRACKING


def test_a_case_item_history_has_no_twin(env):
    """A case item has no tracking row, so its history stays in its own partition."""
    (only,) = env.store.history_txn_items(
        CASE_KEY, CYCLE, "claimed", "x", {}, 5, now_ms=1, now_iso="t"
    )
    assert only["Put"]["Item"]["PK"] == CASE_KEY
    assert "Mirrored" not in only["Put"]["Item"]

    put_case_item(env.store, queue=DEFAULT_QUEUE_ID)
    env.service.claim(ANN, CASE_KEY, CYCLE)

    (call,) = env.spy.calls
    assert not any("TableName" in op for t in call for op in t.values())
    (entry,) = env.store.list_history(CASE_KEY, CYCLE)
    assert entry.event == "claimed"
    assert history_items(env.tracking, CASE_KEY) == []


RESULT_CASES = {
    "completed": _complete,
    "rejected": _reject,
    "skipped": _skip_review,
    "released": _release,
    "moved": _move,
    "sent_back": _send_back,
}


@pytest.mark.parametrize("event", sorted(RESULT_CASES))
def test_result_events_carry_review_details(env, event):
    """A result event's details carry the review result it recorded, in the
    queue's entry and in its document twin (the History's Review Results)."""
    key = RESULT_CASES[event](env)

    latest = env.store.get_item(key).recorded_results[-1]
    expected = latest.model_dump(exclude_none=True)
    (entry,) = [h for h in env.store.list_history(key, CYCLE) if h.event == event]
    assert entry.details["review"] == expected
    assert expected["review_result"] == latest.review_result
    (twin,) = [t for t in history_items(env.tracking, key) if t["Event"] == event]
    assert twin["Details"]["review"] == expected


def test_non_result_events_carry_no_review_details(env):
    key = _claim(env)
    (entry,) = env.store.list_history(key, CYCLE)
    assert entry.event == "claimed" and "review" not in entry.details


def test_draft_edit_history_stripped(env):
    """A posted ``_editHistory`` is dropped from the draft, as the review record
    is: the server writes the trail when the review's edits are applied."""
    _put(env, "strip.pdf")
    env.service.save_draft(
        ANN,
        "strip.pdf",
        CYCLE,
        "1",
        {
            "inference_result": {"A": 1},
            "_editHistory": [{"by": "someone", "changes": {}}],
            "review": {"v": 1, "confirmed": True},
        },
        None,
    )

    (call,) = [
        c
        for c in env.service.s3.write_content.call_args_list
        if "inference_result" in str(c.args[0])
    ]
    body = call.args[0]
    saved = json.loads(body) if isinstance(body, str) else body
    assert saved == {"inference_result": {"A": 1}}
