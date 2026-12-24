# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Test Studio run documents and review queues: routing and the listings.

Routing recognises a run's document by the rule every reader of a document applies
(``document_scope.is_test_run_document_key``): ``TestSetId``, a ``SubmissionSource``
of ``test-studio``, or a first folder of its key that names a test run. A document
under a run's folder with neither marker is therefore never queued. The routing
step runs once per document, so what each case reads is pinned too: nothing for a
marker or a key with no folder, and one run-record read per folder per process
otherwise.

The listings and Claim next leave out, item by item, an item of a run's document
for a caller without Test Studio, so an item placed before routing read the folder
is not shown to a Reviewer either.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from idp_common.review_queues import routing
from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.models import CallerContext, QueueRef, ReviewItemRecord
from idp_common.review_queues.queue_defs import QueueDefinition, QueuesView
from idp_common.review_queues.service import (
    CLAIM_NEXT_TIER_PEEK,
    ReviewQueueService,
)
from idp_common.review_queues.store import ReviewStore, item_to_dynamo

from ._run_records import RunTable, use_tracking_table

pytestmark = pytest.mark.unit

RUN = "fake-w2-20261224-101500"


def _document(key, **markers):
    return SimpleNamespace(
        input_key=key,
        submission_source=markers.get("submission_source"),
        test_set_id=markers.get("test_set_id"),
    )


CONFIG = SimpleNamespace(hitl=SimpleNamespace(enabled=True))


def _queues_on(monkeypatch, *, hitl=True, default_enabled=True):
    """Review Routing and the Default queue as given, without a queue table."""
    monkeypatch.setattr(routing, "review_routing_enabled", lambda config: hitl)
    monkeypatch.setattr(
        routing,
        "default_queue",
        lambda store, strict=False: SimpleNamespace(enabled=default_enabled),
    )


class TestRoutingRecognisesARunsFolder:
    def test_a_document_under_a_runs_folder_with_no_marker_is_a_runs(self, monkeypatch):
        runs = use_tracking_table(monkeypatch, RunTable({RUN}))
        assert routing.is_test_studio_document(_document(f"{RUN}/w2.pdf"))
        assert runs.reads == [f"testrun#{RUN}"]

    def test_it_is_never_queue_routed(self, monkeypatch):
        use_tracking_table(monkeypatch, RunTable({RUN}))
        _queues_on(monkeypatch)
        store = MagicMock()
        store.get_item.return_value = None  # no item: a fresh run, not a finalize
        document = _document(f"{RUN}/w2.pdf")

        assert routing.review_mode(CONFIG, store, document) == "legacy"
        decision = routing.route_for_review(
            document, CONFIG, mode="pipeline", execution_arn="arn", store=store
        )

        assert decision.mode == "legacy" and not decision.hold
        # The only store call is the finalize check; nothing is written.
        assert {c[0] for c in store.method_calls} == {"get_item"}

    @pytest.mark.parametrize("queues_on", [True, False], ids=["queues", "hitl_off"])
    def test_a_finalizing_item_under_a_runs_folder_stays_in_queue_mode(
        self, monkeypatch, queues_on
    ):
        """An item placed before routing read the folder is still finished."""
        use_tracking_table(monkeypatch, RunTable({RUN}))
        _queues_on(monkeypatch, hitl=queues_on)
        monkeypatch.setattr(routing, "_finalizing", lambda store, document: True)
        document = _document(f"{RUN}/w2.pdf")
        assert routing.review_mode(CONFIG, MagicMock(), document) == "queues"

    def test_another_run_of_a_finalizing_runs_document_places_nothing(
        self, monkeypatch
    ):
        """Queue mode for a leftover FINALIZING item finishes that item only: a run
        that is not its finalize run places nothing, whatever reasons it has."""
        use_tracking_table(monkeypatch, RunTable({RUN}))
        _queues_on(monkeypatch)
        monkeypatch.setattr(routing, "_finalizing", lambda store, document: True)
        monkeypatch.setattr(routing, "_finalize_of", lambda *args, **kwargs: None)
        monkeypatch.setattr(
            routing, "build_reasons", lambda *args, **kwargs: ["a reason"]
        )
        placed = []
        monkeypatch.setattr(
            routing, "place_for_review", lambda *args, **kwargs: placed.append(args)
        )
        store = MagicMock()
        decision = routing.route_for_review(
            _document(f"{RUN}/w2.pdf"),
            CONFIG,
            mode="pipeline",
            execution_arn="arn:another-run",
            store=store,
        )
        assert decision.mode == "queues" and not decision.hold
        assert placed == []

    def test_a_production_document_still_reads_queues(self, monkeypatch):
        runs = use_tracking_table(monkeypatch, RunTable({RUN}))
        _queues_on(monkeypatch)
        assert routing.review_mode(CONFIG, MagicMock(), _document("a/b.pdf")) == (
            "queues"
        )
        assert runs.reads == ["testrun#a"]

    @pytest.mark.parametrize("hitl, default_enabled", [(False, True), (True, False)])
    def test_no_read_when_review_is_off(self, monkeypatch, hitl, default_enabled):
        """The folder is read only for a document that would otherwise be queued."""
        runs = use_tracking_table(monkeypatch, RunTable({RUN}))
        _queues_on(monkeypatch, hitl=hitl, default_enabled=default_enabled)
        monkeypatch.setattr(routing, "_finalizing", lambda store, document: False)
        document = _document(f"{RUN}/w2.pdf")
        assert routing.review_mode(CONFIG, MagicMock(), document) == "legacy"
        assert routing.review_mode(CONFIG, None, document) == "legacy"
        assert runs.reads == []

    def test_a_customer_folder_is_not_a_runs(self, monkeypatch):
        runs = use_tracking_table(monkeypatch, RunTable({RUN}))
        assert not routing.is_test_studio_document(_document("invoices/a.pdf"))
        assert runs.reads == ["testrun#invoices"]

    def test_a_marker_decides_with_no_read(self, monkeypatch):
        runs = use_tracking_table(monkeypatch, RunTable())
        assert routing.is_test_studio_document(
            _document("invoices/a.pdf", test_set_id="ts-1")
        )
        assert routing.is_test_studio_document(
            _document("invoices/a.pdf", submission_source="test-studio")
        )
        assert runs.reads == []

    def test_a_key_with_no_folder_decides_with_no_read(self, monkeypatch):
        runs = use_tracking_table(monkeypatch, RunTable({"a.pdf"}))
        assert not routing.is_test_studio_document(_document("a.pdf"))
        assert runs.reads == []

    def test_a_folder_is_read_once_per_process(self, monkeypatch):
        runs = use_tracking_table(monkeypatch, RunTable({RUN}))
        for name in ("a.pdf", "b.pdf", "c.pdf"):
            assert routing.is_test_studio_document(_document(f"{RUN}/{name}"))
            assert not routing.is_test_studio_document(_document(f"invoices/{name}"))
        assert runs.reads == [f"testrun#{RUN}", "testrun#invoices"]

    def test_a_no_is_read_again_after_its_ttl_and_a_yes_is_kept(self, monkeypatch):
        runs = use_tracking_table(monkeypatch, RunTable({RUN}))
        clock = [1000.0]
        monkeypatch.setattr(time, "monotonic", lambda: clock[0])
        routing.is_test_studio_document(_document(f"{RUN}/a.pdf"))
        routing.is_test_studio_document(_document("invoices/a.pdf"))

        clock[0] += routing.RUN_RECORD_NEGATIVE_TTL_SECONDS + 1
        routing.is_test_studio_document(_document(f"{RUN}/b.pdf"))
        routing.is_test_studio_document(_document("invoices/b.pdf"))

        assert runs.reads == [
            f"testrun#{RUN}",
            "testrun#invoices",
            "testrun#invoices",
        ]

    def test_a_failed_read_is_not_taken_for_an_answer(self, monkeypatch):
        error = ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException"}}, "GetItem"
        )
        use_tracking_table(monkeypatch, RunTable(error=error))
        with pytest.raises(ClientError):
            routing.is_test_studio_document(_document(f"{RUN}/a.pdf"))
        assert routing._RUN_RECORDS == {}

    def test_with_no_tracking_table_only_the_markers_decide(self, monkeypatch):
        monkeypatch.delenv("TRACKING_TABLE", raising=False)
        monkeypatch.setattr(routing, "_RUN_RECORDS", {})
        assert not routing.is_test_studio_document(_document(f"{RUN}/a.pdf"))
        assert routing.is_test_studio_document(
            _document(f"{RUN}/a.pdf", test_set_id="ts-1")
        )


# ---------------------------------------------------------------- the listings

CYCLE = "0" * 21
REVIEWER = CallerContext(
    reviewer_key="rev@example.com",
    email="rev@example.com",
    groups=frozenset({"Reviewer"}),
)
ANNOTATOR = CallerContext(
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
RUN_KEY = f"{RUN}/w2.pdf"


@pytest.fixture
def runs():
    return RunTable({RUN})


@pytest.fixture
def service(review_table, monkeypatch, runs):
    monkeypatch.setenv("HITL_TABLE_NAME", review_table)
    directory = QueueDirectory()
    directory.queue_defs.put(
        QueueDefinition(id="first", eligible_annotators=[ANNOTATOR.email]),
        create=True,
    )
    directory.invalidate()
    return ReviewQueueService(
        ReviewStore(review_table),
        directory,
        notifier=MagicMock(),
        s3=MagicMock(),
        tracking_table=runs,
    )


_clock = [int(time.time() * 1000)]


def _seed(service, doc_key, *, owner=None):
    """An item in ``first``, enqueued after every item seeded before it."""
    _clock[0] += 1000
    fields = dict(
        doc_key=doc_key,
        cycle_id=CYCLE,
        profile="",
        queue="first",
        state="OPEN",
        enqueued_at="2026-12-24T00:00:00.000Z",
        enqueued_at_ms=_clock[0],
        sections=["1"],
        version=1,
    )
    if owner is not None:
        fields.update(
            state="CLAIMED",
            owner_key=owner.reviewer_key,
            owner_email=owner.email,
            claimed_at_ms=_clock[0],
            lease_expires_at_ms=_clock[0] + 3_600_000,
        )
    service.store.client.put_item(item_to_dynamo(ReviewItemRecord(**fields)))


def _keys(page):
    return sorted(i.object_key for i in page.items)


def _seed_queue(service):
    _seed(service, RUN_KEY)
    _seed(service, f"{RUN}/1099.pdf")
    _seed(service, "plain.pdf")
    _seed(service, "invoices/a.pdf")


class TestListingsLeaveOutARunsItems:
    def test_one_queue_leaves_them_out_for_a_reviewer(self, service, runs):
        _seed_queue(service)
        page = service.list_queue_items(
            REVIEWER, QueueRef(queue="first"), claimable=False, limit=10, cursor=None
        )
        assert _keys(page) == ["invoices/a.pdf", "plain.pdf"]
        # One read per distinct folder in the request; none for a key with no folder.
        assert sorted(runs.reads) == [f"testrun#{RUN}", "testrun#invoices"]

    def test_every_queue_and_my_queues_leave_them_out(self, service):
        _seed_queue(service)
        merged = service.list_queue_items(
            REVIEWER, None, claimable=False, limit=10, cursor=None
        )
        mine = service.get_my_queues(REVIEWER, item_limit=10)
        assert _keys(merged) == ["invoices/a.pdf", "plain.pdf"]
        assert _keys(mine.items) == ["invoices/a.pdf", "plain.pdf"]

    def test_my_work_leaves_them_out(self, service):
        _seed(service, RUN_KEY, owner=REVIEWER)
        _seed(service, "plain.pdf", owner=REVIEWER)
        page = service.list_my_work(REVIEWER, limit=10, cursor=None)
        assert _keys(page) == ["plain.pdf"]

    def test_a_held_one_is_withdrawn_so_it_leaves_the_claim_count(self, service):
        """A claim the holder can no longer see would never expire; the holder's
        own listing withdraws it, which releases the claim and its count."""
        _seed(service, RUN_KEY, owner=REVIEWER)
        _seed(service, "plain.pdf", owner=REVIEWER)

        mine = service.get_my_queues(REVIEWER, item_limit=10)

        assert mine.my_claim_count == 1
        record = service.store.get_item(RUN_KEY)
        assert (record.state, record.withdrawn_reason) == (
            "WITHDRAWN",
            "test_run_document",
        )
        assert service.store.get_item("plain.pdf").state == "CLAIMED"

    def test_a_reviewer_at_the_cap_holding_one_can_claim_again(
        self, service, monkeypatch
    ):
        """At the cap, the claim withdraws the held run's item and goes through;
        recounting alone would not free the slot, since the item is still held."""
        monkeypatch.setattr(QueuesView, "max_claims_per_reviewer", 2)
        _seed(service, RUN_KEY, owner=REVIEWER)
        _seed(service, "held.pdf", owner=REVIEWER)
        _seed(service, "next.pdf")
        service.store.client.put_item(
            {"PK": f"R#{REVIEWER.reviewer_key}", "SK": "COUNTER", "ActiveClaims": 2}
        )

        claimed = service.claim(REVIEWER, "next.pdf", CYCLE)

        assert claimed.object_key == "next.pdf"
        assert service.store.get_item(RUN_KEY).state == "WITHDRAWN"
        assert service.store.get_item("held.pdf").state == "CLAIMED"

    def test_every_queue_fills_its_page_past_them(self, service):
        """The all-queues listing (and so My Queues) reads past a run's items at
        the head of a queue rather than returning a short page."""
        for n in range(4):
            _seed(service, f"{RUN}/doc-{n}.pdf")
        _seed(service, "plain.pdf")
        _seed(service, "other.pdf")
        merged = service.list_queue_items(
            REVIEWER, None, claimable=False, limit=2, cursor=None
        )
        mine = service.get_my_queues(REVIEWER, item_limit=2)
        assert _keys(merged) == ["other.pdf", "plain.pdf"]
        assert _keys(mine.items) == ["other.pdf", "plain.pdf"]

    def test_my_work_withdraws_a_held_one_too(self, service):
        _seed(service, RUN_KEY, owner=REVIEWER)
        service.list_my_work(REVIEWER, limit=10, cursor=None)
        assert service.store.get_item(RUN_KEY).state == "WITHDRAWN"

    def test_an_annotators_held_one_is_left_alone(self, service):
        _seed(service, RUN_KEY, owner=ANNOTATOR)
        page = service.list_my_work(ANNOTATOR, limit=10, cursor=None)
        assert _keys(page) == [RUN_KEY]
        assert service.store.get_item(RUN_KEY).state == "CLAIMED"

    def test_claim_next_never_claims_one_for_a_reviewer(self, service):
        _seed(service, RUN_KEY)  # the oldest
        _seed(service, "plain.pdf")
        result = service.claim_next(REVIEWER, QueueRef(queue="first"))
        assert result.item is not None and result.item.object_key == "plain.pdf"
        assert service.store.get_item(RUN_KEY).state == "OPEN"

    def test_claim_next_reads_past_a_run_of_them(self, service):
        """More of a run's items than one peek holds still leave the item behind
        them claimable, as items outside the scope do."""
        for n in range(CLAIM_NEXT_TIER_PEEK + 2):
            _seed(service, f"{RUN}/doc-{n}.pdf")
        _seed(service, "plain.pdf")
        result = service.claim_next(REVIEWER, QueueRef(queue="first"))
        assert result.item is not None and result.item.object_key == "plain.pdf"

    def test_one_queue_reads_past_a_run_of_them(self, service):
        for n in range(4):
            _seed(service, f"{RUN}/doc-{n}.pdf")
        _seed(service, "plain.pdf")
        _seed(service, "other.pdf")
        page = service.list_queue_items(
            REVIEWER, QueueRef(queue="first"), claimable=False, limit=2, cursor=None
        )
        assert _keys(page) == ["other.pdf", "plain.pdf"]

    @pytest.mark.parametrize("caller", [ADMIN, ANNOTATOR], ids=["admin", "annotator"])
    def test_a_caller_with_test_studio_keeps_them_with_no_read(
        self, service, runs, caller
    ):
        _seed_queue(service)
        page = service.list_queue_items(
            caller, QueueRef(queue="first"), claimable=False, limit=10, cursor=None
        )
        assert RUN_KEY in _keys(page)
        assert runs.reads == []
