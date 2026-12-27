# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A scoped caller finds its items however long the backlog of other profiles' items.

Queues are system-wide, so one queue holds items of several configuration profiles.
A caller limited to some profiles reads ``QueueProfileIndex`` (queue + profile) once
the sweeper has given every item its ``QueueProfilePK``: the read starts at the
caller's own items instead of reading, a bounded number of pages, past everyone
else's. Until then the bounded read answers, as it did before the index existed.
"""

import time
from unittest.mock import MagicMock

import pytest

from idp_common.review_queues import keys
from idp_common.review_queues import service as service_module
from idp_common.review_queues import sweeper as sweeper_module
from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.models import (
    CallerContext,
    QueueRef,
    ReviewItemRecord,
    SweepReport,
)
from idp_common.review_queues.queue_defs import QueueDefinition
from idp_common.review_queues.service import ReviewQueueService
from idp_common.review_queues.store import ReviewStore, item_to_dynamo
from idp_common.review_queues.sweeper import ReviewSweeper

pytestmark = pytest.mark.unit

ANN = "ann@example.com"
CYCLE = "0" * 21
FIRST = QueueRef(queue="first")


def _caller(allowed):
    return CallerContext(
        reviewer_key=ANN,
        email=ANN,
        groups=frozenset({"Annotator"}),
        is_admin=False,
        allowed_versions=allowed,
    )


SCOPED = _caller(["profile-a"])
PATTERN = _caller(["profile-a*"])


@pytest.fixture
def service(review_table, monkeypatch):
    monkeypatch.setenv("HITL_TABLE_NAME", review_table)
    directory = QueueDirectory()
    directory.queue_defs.put(
        QueueDefinition(id="first", eligible_annotators=[ANN], priority=60), create=True
    )
    directory.queue_defs.put(
        QueueDefinition(id="second", eligible_annotators=[ANN], priority=40),
        create=True,
    )
    directory.invalidate()
    # Small bounds, so a backlog longer than them needs only tens of items.
    monkeypatch.setattr(service_module, "LIST_MAX_PAGES", 2)
    monkeypatch.setattr(service_module, "CLAIM_NEXT_SCAN_PAGE", 5)
    return ReviewQueueService(
        ReviewStore(review_table), directory, notifier=MagicMock(), s3=MagicMock()
    )


_clock = [int(time.time() * 1000)]


def _record(doc_key, profile, *, queue="first", owner=None):
    _clock[0] += 1000
    fields = dict(
        doc_key=doc_key,
        cycle_id=CYCLE,
        profile=profile,
        queue=queue,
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
    return ReviewItemRecord(**fields)


def _seed(service, doc_key, profile, **kw):
    """An item as this release writes it: indexed, with its profile listed."""
    record = _record(doc_key, profile, **kw)
    service.store.put_queue_profile(record.queue, profile)
    service.store.client.put_item(item_to_dynamo(record))


def _seed_legacy(service, doc_key, profile, **kw):
    """An item as the release before the index wrote it: no ``QueueProfilePK``."""
    item = item_to_dynamo(_record(doc_key, profile, **kw))
    item.pop("QueueProfilePK")
    service.store.client.put_item(item)


def _ready(service, *queues):
    for queue in queues or ("first", "second"):
        service.store.mark_queue_profile_index_ready(
            queue, now_iso="2026-12-24T00:00:00.000Z"
        )


def _all_ready(service):
    return {"first", "second"} <= service.store.profile_index_ready_queues()


def _backlog(service, n, *, queue="first"):
    for i in range(n):
        _seed(service, f"{queue}-b{i:03}.pdf", "profile-b", queue=queue)


def _keys(page):
    return [i.object_key for i in page.items]


class TestAScopedReadStartsAtTheCallersItems:
    def test_one_queue_lists_an_item_behind_a_backlog_longer_than_the_bound(
        self, service
    ):
        # 2 pages of 10 is the bounded read; 60 items of another profile come first.
        _ready(service)
        _backlog(service, 60)
        _seed(service, "a.pdf", "profile-a")
        page = service.list_queue_items(
            SCOPED, FIRST, claimable=False, limit=10, cursor=None
        )
        assert _keys(page) == ["a.pdf"]
        assert page.next_token is None

    def test_all_queues_list_an_item_behind_a_backlog(self, service):
        _ready(service)
        _backlog(service, 30)
        _backlog(service, 30, queue="second")
        _seed(service, "a1.pdf", "profile-a")
        _seed(service, "a2.pdf", "profile-a", queue="second")
        page = service.list_queue_items(
            SCOPED, None, claimable=True, limit=10, cursor=None
        )
        assert _keys(page) == ["a1.pdf", "a2.pdf"]

    def test_next_item_claims_an_item_behind_a_backlog(self, service):
        # The bounded read is the peek and nine reads of 5: 50 items.
        _ready(service)
        _backlog(service, 80)
        _seed(service, "a.pdf", "profile-a")
        result = service.claim_next(SCOPED, FIRST)
        assert result.item is not None and result.item.object_key == "a.pdf"

    def test_my_queues_counts_and_lists_only_the_callers_items(self, service):
        _ready(service)
        _backlog(service, 40)
        _seed(service, "a.pdf", "profile-a")
        _seed(service, "held.pdf", "profile-a", owner=_caller(None))
        mine = service.get_my_queues(SCOPED)
        first = next(q for q in mine.queues if q.name == "first")
        assert (first.depth, first.unclaimed, first.claimed) == (2, 1, 1)
        assert "a.pdf" in _keys(mine.items)

    def test_a_pattern_scope_pages_every_admitted_profile_once_in_order(self, service):
        _ready(service)
        expected = []
        for i in range(7):
            _backlog(service, 3)  # interleaved, so the merge order matters
            name = f"a{i}.pdf"
            _seed(service, name, "profile-a1" if i % 2 else "profile-a2")
            expected.append(name)
        seen, cursor = [], None
        for _ in range(10):
            page = service.list_queue_items(
                PATTERN, FIRST, claimable=False, limit=2, cursor=cursor
            )
            seen.extend(_keys(page))
            cursor = page.next_token
            if cursor is None:
                break
        assert seen == expected

    def test_a_claimable_listing_leaves_claimed_items_out(self, service):
        _ready(service)
        _seed(service, "held.pdf", "profile-a", owner=_caller(None))
        _seed(service, "open.pdf", "profile-a")
        page = service.list_queue_items(
            SCOPED, FIRST, claimable=True, limit=10, cursor=None
        )
        assert _keys(page) == ["open.pdf"]


class TestWhileDynamoDBStillBuildsTheIndex:
    """An update can complete while DynamoDB still builds the index over the table's
    items, and every read of it is refused until then."""

    @staticmethod
    def _building(service, monkeypatch):
        from idp_common.dynamodb.client import DynamoDBError

        def refuse(*a, **k):
            raise DynamoDBError(
                "Query failed: Cannot read from backfilling global secondary index",
                "ValidationException",
            )

        monkeypatch.setattr(service.store, "query_queue_profile", refuse)
        monkeypatch.setattr(service.store, "count_queue_profile", refuse)

    def test_a_scoped_list_falls_back_to_the_bounded_read(self, service, monkeypatch):
        _ready(service)
        _seed(service, "a.pdf", "profile-a")
        self._building(service, monkeypatch)
        page = service.list_queue_items(
            SCOPED, FIRST, claimable=False, limit=10, cursor=None
        )
        assert _keys(page) == ["a.pdf"]

    def test_next_item_and_my_queues_fall_back_too(self, service, monkeypatch):
        _ready(service)
        _seed(service, "a.pdf", "profile-a")
        self._building(service, monkeypatch)
        first = next(
            q for q in service.get_my_queues(SCOPED).queues if q.name == "first"
        )
        assert first.depth == 1
        result = service.claim_next(SCOPED, FIRST)
        assert result.item is not None and result.item.object_key == "a.pdf"

    def test_the_sweeper_marks_a_queue_ready_only_once_it_answers(
        self, service, monkeypatch
    ):
        sweeper = _sweeper(service)
        far = int(time.time() * 1000) + 600_000
        monkeypatch.setattr(service.store, "profile_index_queryable", lambda: False)
        sweeper._backfill_profile_index(SweepReport(), far)
        assert service.store.profile_index_ready_queues() == set()
        monkeypatch.setattr(service.store, "profile_index_queryable", lambda: True)
        sweeper._backfill_profile_index(SweepReport(), far)
        assert _all_ready(service)

    def test_the_probe_reads_a_built_index(self, service):
        assert service.store.profile_index_queryable() is True


class TestUntilTheIndexIsReady:
    def test_the_bounded_read_answers(self, service):
        # Not ready: the read is the one this release had before the index, which
        # stops after its bound with a token to read on.
        _backlog(service, 60)
        _seed(service, "a.pdf", "profile-a")
        page = service.list_queue_items(
            SCOPED, FIRST, claimable=False, limit=10, cursor=None
        )
        assert _keys(page) == []
        assert page.next_token is not None


def _sweeper(service):
    return ReviewSweeper(
        service.store,
        sfn_client=MagicMock(),
        lambda_client=MagicMock(),
        tracker_function_name="tracker",
        state_machine_arn="arn",
        finalize_sender=MagicMock(),
        document_service=None,
        directory=service.directory,
        notifier=MagicMock(),
        s3=MagicMock(),
        output_bucket="out",
        metrics=lambda *a, **k: None,
    )


class TestTheSweeperBackfill:
    def test_it_indexes_older_items_and_marks_the_index_ready(
        self, service, monkeypatch
    ):
        # A page of 4 and one page per run, so the pass resumes across runs.
        monkeypatch.setattr(sweeper_module, "BACKFILL_PAGE", 4)
        monkeypatch.setattr(sweeper_module, "BACKFILL_MAX_PAGES", 1)
        for i in range(30):
            _seed_legacy(service, f"b{i:02}.pdf", "profile-b")
        _seed_legacy(service, "a.pdf", "profile-a")
        _seed_legacy(service, "a2.pdf", "profile-a", queue="second")
        sweeper = _sweeper(service)
        far = int(time.time() * 1000) + 600_000
        backfilled = 0
        for _ in range(40):
            report = SweepReport()
            sweeper._backfill_profile_index(report, far)
            backfilled += report.profile_index_backfilled
            if _all_ready(service):
                break
        assert backfilled == 32
        assert _all_ready(service)
        assert service.store.queue_profiles("first") == ["profile-a", "profile-b"]
        raw = service.store.client.get_item(keys.item_key("a.pdf"))
        assert raw["QueueProfilePK"] == keys.queue_profile_pk("first", "profile-a")
        page = service.list_queue_items(
            SCOPED, FIRST, claimable=False, limit=10, cursor=None
        )
        assert _keys(page) == ["a.pdf"]

    def test_a_pass_that_updated_items_is_followed_by_a_confirming_pass(self, service):
        _seed_legacy(service, "a.pdf", "profile-a")
        sweeper = _sweeper(service)
        far = int(time.time() * 1000) + 600_000
        sweeper._backfill_profile_index(SweepReport(), far)
        # "second" had nothing to update; "first" is read again to confirm.
        assert "second" in service.store.profile_index_ready_queues()
        assert "first" not in service.store.profile_index_ready_queues()
        sweeper._backfill_profile_index(SweepReport(), far)
        assert _all_ready(service)

    def test_an_empty_table_is_ready_after_one_pass(self, service):
        _sweeper(service)._backfill_profile_index(
            SweepReport(), int(time.time() * 1000) + 600_000
        )
        assert _all_ready(service)

    def test_a_queue_defined_after_the_others_were_ready_is_read_first(self, service):
        # Older items in a queue with no definition and no registry row when the
        # others were marked: once it is defined, its scoped reads stay bounded
        # until the sweeper has given them their key.
        _ready(service)
        _seed_legacy(service, "late.pdf", "profile-a", queue="third")
        service.directory.queue_defs.put(
            QueueDefinition(id="third", eligible_annotators=[ANN]), create=True
        )
        service.directory.invalidate()
        third = QueueRef(queue="third")
        page = service.list_queue_items(
            SCOPED, third, claimable=False, limit=10, cursor=None
        )
        assert _keys(page) == ["late.pdf"]  # the bounded read, not the index
        sweeper = _sweeper(service)
        far = int(time.time() * 1000) + 600_000
        sweeper._backfill_profile_index(SweepReport(), far)
        sweeper._backfill_profile_index(SweepReport(), far)
        assert "third" in service.store.profile_index_ready_queues()
        page = service.list_queue_items(
            SCOPED, third, claimable=False, limit=10, cursor=None
        )
        assert _keys(page) == ["late.pdf"]


class TestTheBackfillStopsAtEitherLimit:
    """A run stops at its page limit or at its deadline, whichever comes first."""

    def test_a_run_stops_at_its_page_limit_with_time_to_spare(
        self, service, monkeypatch
    ):
        monkeypatch.setattr(sweeper_module, "BACKFILL_PAGE", 4)
        monkeypatch.setattr(sweeper_module, "BACKFILL_MAX_PAGES", 1)
        for i in range(10):
            _seed_legacy(service, f"b{i:02}.pdf", "profile-b")
        sweeper = _sweeper(service)
        far = int(time.time() * 1000) + 600_000
        per_run = []
        for _ in range(20):
            report = SweepReport()
            sweeper._backfill_profile_index(report, far)
            per_run.append(report.profile_index_backfilled)
            if _all_ready(service):
                break

        # One page of four per run, whichever queue it falls in, until all ten
        # items have their key.
        assert max(per_run) == 4
        assert sum(per_run) == 10

    def test_a_run_past_its_deadline_reads_nothing_with_pages_to_spare(
        self, service, monkeypatch
    ):
        monkeypatch.setattr(sweeper_module, "BACKFILL_PAGE", 4)
        for i in range(10):
            _seed_legacy(service, f"b{i:02}.pdf", "profile-b")
        report = SweepReport()

        _sweeper(service)._backfill_profile_index(report, 0)  # deadline already past

        assert report.profile_index_backfilled == 0
        assert not _all_ready(service)


class TestAReadyQueueIsReadAgain:
    """After a rollback to a release without the index, items arrive without the
    key in a queue already marked ready; the sweeper finds them and the mark goes."""

    def test_an_item_without_the_key_in_a_ready_queue_is_found_and_fixed(
        self, service, monkeypatch
    ):
        monkeypatch.setattr(service_module, "PROFILE_INDEX_READY_TTL_S", 0)
        _ready(service)
        _seed_legacy(service, "rolled-back.pdf", "profile-a")
        sweeper = _sweeper(service)
        far = int(time.time() * 1000) + 600_000
        report = SweepReport()
        sweeper._backfill_profile_index(report, far)
        assert report.profile_index_backfilled == 1
        assert "first" not in service.store.profile_index_ready_queues()
        # The mark is read again, so the scoped read is the bounded one meanwhile.
        page = service.list_queue_items(
            SCOPED, FIRST, claimable=False, limit=10, cursor=None
        )
        assert _keys(page) == ["rolled-back.pdf"]
        sweeper._backfill_profile_index(SweepReport(), far)
        assert "first" in service.store.profile_index_ready_queues()
        page = service.list_queue_items(
            SCOPED, FIRST, claimable=False, limit=10, cursor=None
        )
        assert _keys(page) == ["rolled-back.pdf"]

    def test_a_clean_ready_queue_keeps_its_mark(self, service):
        _ready(service)
        _seed(service, "a.pdf", "profile-a")
        _sweeper(service)._backfill_profile_index(
            SweepReport(), int(time.time() * 1000) + 600_000
        )
        assert _all_ready(service)


class TestTheWritePath:
    def test_an_item_written_open_lists_its_profile_first(self, service):
        record = _record("w.pdf", "profile-w")
        service.store.client.put_item(
            item_to_dynamo(record.model_copy(update={"state": "HOLDING"}))
        )
        assert service.store.queue_profiles("first") == []
        service.store.replace_item(
            record.model_copy(update={"version": 2}), expected_version=1
        )
        assert service.store.queue_profiles("first") == ["profile-w"]
        raw = service.store.client.get_item(keys.item_key("w.pdf"))
        assert raw["QueueProfilePK"] == "QP#first#profile-w"

    def test_an_item_without_a_profile_is_not_indexed(self, service):
        item = item_to_dynamo(_record("n.pdf", ""))
        assert "QueueProfilePK" not in item
