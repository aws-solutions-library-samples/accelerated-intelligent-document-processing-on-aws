# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Queue history entries are kept for the document's retention (FR-9).

A HOLDING item carries a provisional 2-day TTL until activation sets the real
one. The cycle's history entries must not take that provisional TTL: they carry
the tracking row's ``ExpiresAfter``, captured at placement on the item as
``HistoryExpiresAfter``.
"""

import time
from datetime import timedelta
from types import SimpleNamespace

import boto3
import pytest
from boto3.dynamodb.conditions import Key

from idp_common.review_queues import tracker
from idp_common.review_queues.models import ReviewItemRecord
from idp_common.review_queues.routing import HOLDING_TTL_SECONDS
from idp_common.review_queues.store import ReviewStore

from ..document_history._table import create_tracking_table, put_row
from . import test_send_to_review as send_suite
from . import test_tracker_hop as hop
from ._table import REGION
from .test_routing_step import _S3, NOW, _decide, _document, _section, _seed

pytestmark = pytest.mark.unit

#: The tracking row's retention TTL: well beyond the 2-day holding TTL.
ROW_TTL = int((NOW + timedelta(days=90)).timestamp())
HOLDING_TTL = int(NOW.timestamp()) + HOLDING_TTL_SECONDS


@pytest.fixture(autouse=True)
def _no_metrics(monkeypatch):
    monkeypatch.setattr(
        "idp_common.review_queues.service._put_metric",
        lambda *args, **kwargs: None,
    )


@pytest.fixture
def store(review_table):
    from idp_common.review_queues.queue_defs import QueueDefinition

    review_store = ReviewStore(review_table, region=REGION)
    review_store.queue_defs.put(
        QueueDefinition(id="default", name="Default", priority=50), create=True
    )
    return review_store


@pytest.fixture
def tracking(review_table, monkeypatch):
    table = create_tracking_table()
    monkeypatch.setenv("DOCUMENT_HISTORY_TABLE", table.name)
    return table


def _queue_history(store, key):
    table = boto3.resource("dynamodb", region_name=REGION).Table(store.table_name)
    return table.query(
        KeyConditionExpression=Key("PK").eq(f"DOC#{key}") & Key("SK").begins_with("H#")
    )["Items"]


def _entry(store, key, event):
    entries = [h for h in _queue_history(store, key) if h["Event"] == event]
    assert len(entries) == 1, [h["Event"] for h in _queue_history(store, key)]
    return entries[0]


def test_routed_history_outlives_holding_ttl(store, tracking):
    key = "ttl/routed.pdf"
    s3 = _S3()
    put_row(tracking, key, expires_after=ROW_TTL)
    document = _document(key, _section(key, s3, "1", alert=True))

    assert _decide(document, store, s3).decision == "hold"

    item = store.get_item(key)
    assert item.expires_after == HOLDING_TTL  # the item's own TTL is provisional
    assert int(_entry(store, key, "routed")["ExpiresAfter"]) == ROW_TTL


def _send_env(review_table):
    """The Send to review suite's setup: a tracking table and the sender."""
    from unittest.mock import MagicMock

    from idp_common.review_queues.queue_defs import DEFAULT_QUEUE_ID, QueueDefinition
    from idp_common.review_queues.send_to_review import SendToReviewService

    table = create_tracking_table("tracking")
    review_store = ReviewStore(review_table, region=REGION)
    review_store.queue_defs.put(QueueDefinition(id=DEFAULT_QUEUE_ID), create=True)
    sender = SendToReviewService(
        review_store,
        table,
        send_suite._document,
        MagicMock(),
        "out",
        notifier=MagicMock(),
        retention_days=30,
        sync_limit=lambda: 5,
    )
    return SimpleNamespace(store=review_store, table=table, sender=sender)


def test_sent_to_review_history_outlives_holding_ttl(review_table):
    env = _send_env(review_table)
    row_ttl = int(time.time()) + 90 * 86_400
    send_suite._row(env, "ttl/sent.pdf", ExpiresAfter=row_ttl)

    send_suite._send(env, "ttl/sent.pdf")

    assert int(_entry(env.store, "ttl/sent.pdf", "sent_to_review")["ExpiresAfter"]) == (
        row_ttl
    )


def test_superseded_entry_keeps_history_ttl(store, tracking):
    key = "ttl/superseded.pdf"
    s3 = _S3()
    put_row(tracking, key, expires_after=ROW_TTL)
    old = _seed(store, key, history_expires_after=ROW_TTL)
    document = _document(key, _section(key, s3, "1", alert=True))

    assert _decide(document, store, s3).decision == "hold"

    superseded = [
        h
        for h in _queue_history(store, key)
        if h["Event"] == "superseded" and h["SK"].startswith(f"H#{old.cycle_id}#")
    ]
    assert len(superseded) == 1
    assert int(superseded[0]["ExpiresAfter"]) == ROW_TTL


class TestActivation:
    def _activated(self, review_table, **overrides) -> ReviewItemRecord:
        review_store = ReviewStore(review_table, region=REGION)
        hop._seed(review_store, **overrides)
        ctx = tracker.load_context("hold", hop.TOKEN, hop.KEY, hop.ARN, review_store)
        assert ctx is not None
        hop._activate(review_store, ctx)
        record = review_store.get_item(hop.KEY)
        assert record is not None
        return record

    def test_activation_keeps_history_ttl(self, review_table):
        item = self._activated(review_table, history_expires_after=ROW_TTL)

        assert item.state == "OPEN"
        assert item.history_expires_after == ROW_TTL

    def test_activation_fills_a_missing_history_ttl(self, review_table):
        item = self._activated(review_table)

        assert item.history_expires_after == item.expires_after
