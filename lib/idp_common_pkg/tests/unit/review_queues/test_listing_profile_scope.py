# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Profile scope, applied to each review item by its own profile.

Queues are system-wide, so one queue holds items of several configuration profiles.
A caller with ``allowed_versions`` sees and works only the items whose own profile
their scope admits — in every listing (one queue, all their queues, My Queues, their
own work, Claim next) as in the per-item operations — and an item with no profile is
admitted to no scoped caller. Admins and unscoped callers see every item. A listing
that leaves items out still pages forward: every item is listed once, and the paging
ends.
"""

import time
from unittest.mock import MagicMock

import pytest

from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.exceptions import ReviewAccessDenied
from idp_common.review_queues.models import CallerContext, QueueRef, ReviewItemRecord
from idp_common.review_queues.queue_defs import QueueDefinition
from idp_common.review_queues.service import ReviewQueueService
from idp_common.review_queues.store import ReviewStore, item_to_dynamo

ANN = "ann@example.com"
CYCLE = "0" * 21


def _caller(allowed=None, *, admin=False):
    return CallerContext(
        reviewer_key="admin@example.com" if admin else ANN,
        email="admin@example.com" if admin else ANN,
        groups=frozenset({"Admin"} if admin else {"Annotator"}),
        is_admin=admin,
        allowed_versions=allowed,
    )


SCOPED = _caller(["profile-a"])
UNSCOPED = _caller()
ADMIN = _caller(admin=True)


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
    return ReviewQueueService(
        ReviewStore(review_table), directory, notifier=MagicMock(), s3=MagicMock()
    )


_clock = [int(time.time() * 1000)]


def _seed(
    service,
    doc_key,
    profile,
    *,
    queue="first",
    owner=None,
    enqueued_at="2026-10-16T00:00:00.000Z",
):
    """An item, enqueued after every item seeded before it."""
    _clock[0] += 1000
    fields = dict(
        doc_key=doc_key,
        cycle_id=CYCLE,
        profile=profile,
        queue=queue,
        state="OPEN",
        enqueued_at=enqueued_at,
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
    return [i.object_key for i in page.items]


def _seed_mixed(service):
    _seed(service, "a1.pdf", "profile-a")
    _seed(service, "b1.pdf", "profile-b")
    _seed(service, "none.pdf", "")
    _seed(service, "a2.pdf", "profile-a", queue="second")
    _seed(service, "b2.pdf", "profile-b", queue="second")


@pytest.mark.unit
class TestListingsApplyEachItemsProfile:
    def test_one_queue_lists_only_the_items_in_scope(self, service):
        _seed_mixed(service)
        page = service.list_queue_items(
            SCOPED, QueueRef(queue="first"), claimable=False, limit=10, cursor=None
        )
        assert _keys(page) == ["a1.pdf"]

    def test_all_the_callers_queues_list_only_the_items_in_scope(self, service):
        _seed_mixed(service)
        page = service.list_queue_items(
            SCOPED, None, claimable=True, limit=10, cursor=None
        )
        assert _keys(page) == ["a1.pdf", "a2.pdf"]

    def test_my_queues_lists_only_the_items_in_scope(self, service):
        _seed_mixed(service)
        assert _keys(service.get_my_queues(SCOPED).items) == ["a1.pdf", "a2.pdf"]

    def test_my_work_lists_only_the_callers_items_in_scope_now(self, service):
        # Held before the caller's scope narrowed: still theirs, no longer listed.
        _seed(service, "mine-a.pdf", "profile-a", owner=SCOPED)
        _seed(service, "mine-b.pdf", "profile-b", owner=SCOPED)
        assert _keys(service.list_my_work(SCOPED, limit=10, cursor=None)) == [
            "mine-a.pdf"
        ]

    @pytest.mark.parametrize("caller", [UNSCOPED, ADMIN], ids=["unscoped", "admin"])
    def test_an_unscoped_caller_and_an_admin_see_every_item(self, service, caller):
        _seed_mixed(service)
        page = service.list_queue_items(
            caller, None, claimable=True, limit=10, cursor=None
        )
        assert sorted(_keys(page)) == [
            "a1.pdf",
            "a2.pdf",
            "b1.pdf",
            "b2.pdf",
            "none.pdf",
        ]


@pytest.mark.unit
class TestClaimNextTakesOnlyItemsInScope:
    def test_it_claims_the_oldest_item_in_scope_past_older_ones_outside_it(
        self, service
    ):
        for n in range(12):  # more than its attempts, all older than the one in scope
            _seed(service, f"b{n}.pdf", "profile-b")
        _seed(service, "a.pdf", "profile-a")
        result = service.claim_next(SCOPED, QueueRef(queue="first"))
        assert result.item is not None and result.item.object_key == "a.pdf"

    def test_it_reads_a_bounded_number_of_pages_past_items_outside_scope(
        self, service, monkeypatch
    ):
        from idp_common.review_queues import service as service_module

        # A small read page, so the bound is reached without seeding hundreds.
        monkeypatch.setattr(service_module, "CLAIM_NEXT_SCAN_PAGE", 5)
        for n in range(80):
            _seed(service, f"b{n:02}.pdf", "profile-b")
        reads = []
        real = service.store.query_queue
        monkeypatch.setattr(
            service.store,
            "query_queue",
            lambda *a, **k: reads.append(1) or real(*a, **k),
        )
        result = service.claim_next(SCOPED, QueueRef(queue="first"))
        assert result.item is None and result.reason == "EMPTY"
        assert len(reads) == service_module.CLAIM_NEXT_MAX_PAGES

    def test_it_finds_nothing_when_no_item_is_in_scope(self, service):
        _seed(service, "b.pdf", "profile-b")
        result = service.claim_next(SCOPED, QueueRef(queue="first"))
        assert result.item is None and result.reason == "EMPTY"
        assert service.store.get_item("b.pdf").state == "OPEN"


@pytest.mark.unit
class TestThePerItemCheck:
    @pytest.mark.parametrize(
        "doc_key", ["b1.pdf", "none.pdf"], ids=["other-profile", "no-profile"]
    )
    def test_refuses_an_item_outside_scope_or_without_a_profile(self, service, doc_key):
        _seed_mixed(service)
        with pytest.raises(ReviewAccessDenied) as exc:
            service.claim(SCOPED, doc_key, CYCLE)
        assert exc.value.code == "OUT_OF_SCOPE"

    def test_admits_an_item_in_scope(self, service):
        _seed(service, "a.pdf", "profile-a")
        assert service.claim(SCOPED, "a.pdf", CYCLE).state == "CLAIMED"


def _all_pages(fetch, *, bound=50):
    """Every page until the token runs out; fails if the paging does not end."""
    keys, cursor = [], None
    for _ in range(bound):
        page = fetch(cursor)
        keys.extend(_keys(page))
        cursor = page.next_token
        if cursor is None:
            return keys
    pytest.fail("the paging did not end")


@pytest.mark.unit
class TestPagingPastItemsLeftOut:
    """A listing that leaves items out still pages forward: every item in scope is
    listed once, in order, and the paging ends. The sealed cursor carries a sort key
    (one queue) or a merge frontier (all queues), never a document key."""

    def _seed_interleaved(self, service):
        # Long runs of items outside scope between the ones in scope, in both queues.
        expected = []
        for n in range(4):
            for m in range(3):
                _seed(service, f"first-b{n}{m}.pdf", "profile-b")
                _seed(service, f"second-b{n}{m}.pdf", "profile-b", queue="second")
            _seed(service, f"first-a{n}.pdf", "profile-a")
            _seed(service, f"second-a{n}.pdf", "profile-a", queue="second")
            expected += [f"first-a{n}.pdf", f"second-a{n}.pdf"]
        return expected

    def test_all_queues_list_every_item_in_scope_once_and_end(self, service):
        expected = self._seed_interleaved(service)
        listed = _all_pages(
            lambda c: service.list_queue_items(
                SCOPED, None, claimable=True, limit=2, cursor=c
            )
        )
        assert sorted(listed) == sorted(expected)
        assert len(listed) == len(set(listed))

    def test_one_queue_lists_every_item_in_scope_once_and_ends(self, service):
        expected = [
            k for k in self._seed_interleaved(service) if k.startswith("first-")
        ]
        listed = _all_pages(
            lambda c: service.list_queue_items(
                SCOPED, QueueRef(queue="first"), claimable=True, limit=2, cursor=c
            )
        )
        assert listed == expected

    def test_an_unscoped_caller_pages_through_every_item_in_order(self, service):
        self._seed_interleaved(service)
        listed = _all_pages(
            lambda c: service.list_queue_items(
                UNSCOPED, None, claimable=True, limit=3, cursor=c
            )
        )
        assert len(listed) == 32 and len(set(listed)) == 32

    def test_all_queues_page_in_priority_then_enqueue_order(self, service):
        # "second" (priority 40) items are older than "first" (priority 60) ones,
        # and still come after them.
        _seed(service, "second-a0.pdf", "profile-a", queue="second")
        _seed(service, "second-a1.pdf", "profile-a", queue="second")
        _seed(service, "first-a0.pdf", "profile-a")
        _seed(service, "first-b0.pdf", "profile-b")
        _seed(service, "first-a1.pdf", "profile-a")
        listed = _all_pages(
            lambda c: service.list_queue_items(
                SCOPED, None, claimable=True, limit=1, cursor=c
            )
        )
        assert listed == [
            "first-a0.pdf",
            "first-a1.pdf",
            "second-a0.pdf",
            "second-a1.pdf",
        ]

    def test_an_all_queues_token_stays_small_with_many_long_queue_ids(
        self, service, review_table
    ):
        def first_token(svc):
            page = svc.list_queue_items(
                SCOPED, None, claimable=True, limit=1, cursor=None
            )
            assert page.next_token
            return page.next_token

        _seed(service, "first-a0.pdf", "profile-a")
        _seed(service, "first-a1.pdf", "profile-a")
        small = first_token(service)

        directory = service.directory
        ids = [f"{n:03d}" + "q" * 61 for n in range(120)]
        for queue_id in ids:
            directory.queue_defs.put(
                QueueDefinition(id=queue_id, eligible_annotators=[ANN], priority=50),
                create=True,
            )
        directory.invalidate()
        for queue_id in ids[:3]:
            _seed(service, f"{queue_id}-a.pdf", "profile-a", queue=queue_id)
        many = first_token(service)

        assert len(many) <= 1024
        assert len(many) == len(small)


OTHER = _caller(admin=True)  # holds the claims that are not the caller's own


def _summary(result, name):
    (found,) = [q for q in result.queues if q.name == name]
    return found


@pytest.mark.unit
class TestQueueSummaryScope:
    """My Queues counts, oldest time and own-claim counts follow the caller's scope."""

    def _seed_first(self, service, caller):
        # In enqueue order on the "first" queue: oldest first.
        _seed(service, "none.pdf", "", enqueued_at="2026-10-16T00:00:01.000Z")
        _seed(service, "b1.pdf", "profile-b", enqueued_at="2026-10-16T00:00:02.000Z")
        _seed(service, "a1.pdf", "profile-a", enqueued_at="2026-10-16T00:00:03.000Z")
        _seed(
            service,
            "a2.pdf",
            "profile-a",
            owner=OTHER,
            enqueued_at="2026-10-16T00:00:04.000Z",
        )
        _seed(
            service,
            "b2.pdf",
            "profile-b",
            owner=OTHER,
            enqueued_at="2026-10-16T00:00:05.000Z",
        )
        _seed(
            service,
            "a3.pdf",
            "profile-a",
            owner=caller,
            enqueued_at="2026-10-16T00:00:06.000Z",
        )
        _seed(
            service,
            "b3.pdf",
            "profile-b",
            owner=caller,
            enqueued_at="2026-10-16T00:00:07.000Z",
        )

    def _no_counts(self, service, monkeypatch):
        def refuse(*_a, **_k):
            raise AssertionError("count_queue called for a scoped caller")

        monkeypatch.setattr(service.store, "count_queue", refuse)

    @pytest.mark.parametrize(
        "scope", [["profile-a"], ["profile-*a"]], ids=["literal", "glob"]
    )
    def test_a_scoped_caller_counts_only_the_items_in_scope(
        self, service, monkeypatch, scope
    ):
        caller = _caller(scope)
        self._seed_first(service, caller)
        self._no_counts(service, monkeypatch)
        first = _summary(service.get_my_queues(caller), "first")
        assert (first.depth, first.unclaimed, first.claimed) == (3, 1, 2)
        assert first.oldest_enqueued_at == "2026-10-16T00:00:03.000Z"

    def test_a_glob_scope_admits_every_matching_profile(self, service, monkeypatch):
        caller = _caller(["profile-*"])
        self._seed_first(service, caller)
        self._no_counts(service, monkeypatch)
        result = service.get_my_queues(caller)
        first = _summary(result, "first")
        # Everything but the item with no profile.
        assert (first.depth, first.unclaimed, first.claimed) == (6, 2, 4)
        assert first.oldest_enqueued_at == "2026-10-16T00:00:02.000Z"
        assert first.claimed_by_me == 2 and result.my_claim_count == 2

    def test_an_item_with_no_profile_is_left_out_for_a_scoped_caller(
        self, service, monkeypatch
    ):
        _seed(service, "none.pdf", "", enqueued_at="2026-10-16T00:00:01.000Z")
        self._no_counts(service, monkeypatch)
        first = _summary(service.get_my_queues(SCOPED), "first")
        assert (first.depth, first.unclaimed, first.claimed) == (0, 0, 0)
        assert first.oldest_enqueued_at is None

    @pytest.mark.parametrize(
        "caller",
        [UNSCOPED, ADMIN, _caller([])],
        ids=["unscoped", "admin", "empty-scope"],
    )
    def test_an_unscoped_caller_and_an_admin_get_the_whole_queue(
        self, service, monkeypatch, caller
    ):
        self._seed_first(service, caller)
        calls = []
        real = service.store.count_queue
        monkeypatch.setattr(
            service.store,
            "count_queue",
            lambda *a, **k: calls.append(1) or real(*a, **k),
        )
        monkeypatch.setattr(
            service.store,
            "queue_scope_rows",
            lambda *a, **k: pytest.fail("projected pass for an unscoped caller"),
        )
        result = service.get_my_queues(caller)
        first = _summary(result, "first")
        assert (first.depth, first.unclaimed, first.claimed) == (7, 3, 4)
        assert first.oldest_enqueued_at == "2026-10-16T00:00:01.000Z"
        assert calls  # the cheap count path ran
        if caller is not ADMIN:
            assert first.claimed_by_me == 2 and result.my_claim_count == 2

    def test_own_claim_counts_leave_out_a_claim_outside_scope(self, service):
        self._seed_first(service, SCOPED)
        result = service.get_my_queues(SCOPED)
        assert _summary(result, "first").claimed_by_me == 1
        assert result.my_claim_count == 1


def _token_body(token):
    """The token's base64url body, decoded (bytes), for a marker search."""
    import base64

    body = token.split(".", 2)[2] if token.count(".") >= 2 else token
    return base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))


def _markers(service, doc_key):
    """What a token must never reveal about an item it did not return."""
    from idp_common.review_queues import keys

    record = service.store.get_item(doc_key)
    return [
        doc_key,
        "DOC#",
        keys.h16(doc_key),
        keys.queue_sk(record.enqueued_at_ms, doc_key),
        str(record.enqueued_at_ms),
    ]


def _assert_reveals_nothing(token, markers):
    raw = _token_body(token)
    for marker in markers:
        assert marker not in token
        assert marker.encode() not in raw


def _opened(token, operation, caller, listing=None):
    from idp_common import page_tokens

    return page_tokens.unseal(
        token, operation=operation, principal=caller.reviewer_key, listing=listing
    )


OTHER_REVIEWER = CallerContext(
    reviewer_key="bob@example.com",
    email="bob@example.com",
    groups=frozenset({"Annotator"}),
    is_admin=False,
    allowed_versions=["profile-a"],
)


@pytest.mark.unit
class TestPageTokensRevealNothing:
    """A page token names nothing the caller was not returned, and is refused on
    any other listing or for any other caller."""

    def test_one_queue_page_reads_on_past_items_outside_scope(self, service):
        # Three items of another profile ahead of two in scope: the first read of two
        # items finds none in scope, so the listing reads on, asking only for what the
        # page still lacks, and the page is never longer than asked for.
        for n in range(3):
            _seed(service, f"first-b{n}.pdf", "profile-b")
        _seed(service, "first-a0.pdf", "profile-a")
        _seed(service, "first-a1.pdf", "profile-a")
        _seed(service, "first-a2.pdf", "profile-a")
        page = service.list_queue_items(
            SCOPED, QueueRef(queue="first"), claimable=True, limit=2, cursor=None
        )
        assert _keys(page) == ["first-a0.pdf", "first-a1.pdf"]
        rest = service.list_queue_items(
            SCOPED,
            QueueRef(queue="first"),
            claimable=True,
            limit=2,
            cursor=page.next_token,
        )
        assert _keys(rest) == ["first-a2.pdf"]

    def test_one_queue_token_names_no_item_left_out(self, service, monkeypatch):
        from idp_common.review_queues import service as service_module

        # One read per page, so the page ends on the item left out.
        monkeypatch.setattr(service_module, "LIST_MAX_PAGES", 1)
        _seed(service, "first-a0.pdf", "profile-a")
        _seed(service, "first-out.pdf", "profile-b")  # read last, left out
        _seed(service, "first-a1.pdf", "profile-a")
        page = service.list_queue_items(
            SCOPED, QueueRef(queue="first"), claimable=True, limit=2, cursor=None
        )
        assert _keys(page) == ["first-a0.pdf"]
        _assert_reveals_nothing(page.next_token, _markers(service, "first-out.pdf"))
        opened = _opened(
            page.next_token,
            "listReviewQueueItems",
            SCOPED,
            {"queue": "first", "claimable": True},
        )
        assert "first-out.pdf" not in str(opened) and "DOC#" not in str(opened)

    def test_one_queue_token_over_several_reads_names_no_item_left_out(self, service):
        # The default bound: the listing reads on past the item left out, so the
        # page fills and its token still names nothing outside the scope.
        _seed(service, "first-a0.pdf", "profile-a")
        _seed(service, "first-out.pdf", "profile-b")
        _seed(service, "first-a1.pdf", "profile-a")
        _seed(service, "first-a2.pdf", "profile-a")
        page = service.list_queue_items(
            SCOPED, QueueRef(queue="first"), claimable=True, limit=2, cursor=None
        )
        assert _keys(page) == ["first-a0.pdf", "first-a1.pdf"]
        _assert_reveals_nothing(page.next_token, _markers(service, "first-out.pdf"))
        opened = _opened(
            page.next_token,
            "listReviewQueueItems",
            SCOPED,
            {"queue": "first", "claimable": True},
        )
        assert "first-out.pdf" not in str(opened) and "DOC#" not in str(opened)

    def test_all_queues_token_names_no_item_left_out(self, service):
        _seed(service, "first-a0.pdf", "profile-a")
        _seed(service, "first-out.pdf", "profile-b")
        _seed(service, "second-out.pdf", "profile-b", queue="second")
        _seed(service, "second-a0.pdf", "profile-a", queue="second")
        page = service.list_queue_items(
            SCOPED, None, claimable=True, limit=1, cursor=None
        )
        assert _keys(page) == ["first-a0.pdf"]
        for left_out in ("first-out.pdf", "second-out.pdf"):
            _assert_reveals_nothing(page.next_token, _markers(service, left_out))
        opened = _opened(
            page.next_token,
            "listReviewQueueItems",
            SCOPED,
            {"queue": None, "claimable": True},
        )
        assert set(opened) == {"f"}
        assert "out.pdf" not in str(opened) and "DOC#" not in str(opened)

    def test_my_queues_returns_no_token(self, service):
        for n in range(30):
            _seed(service, f"first-a{n:02}.pdf", "profile-a")
        result = service.get_my_queues(SCOPED, item_limit=2)
        assert len(result.items.items) == 2
        assert result.items.next_token is None

    def test_my_work_token_names_no_document_key(self, service):
        _seed(service, "mine-a.pdf", "profile-a", owner=SCOPED)
        _seed(service, "mine-b.pdf", "profile-b", owner=SCOPED)
        _seed(service, "mine-c.pdf", "profile-a", owner=SCOPED)
        page = service.list_my_work(SCOPED, limit=2, cursor=None)
        assert page.next_token
        for doc_key in ("mine-a.pdf", "mine-b.pdf"):
            assert doc_key not in page.next_token
            assert doc_key.encode() not in _token_body(page.next_token)
        opened = _opened(page.next_token, "listMyReviewWork", SCOPED)
        assert set(opened) == {"a"} and "DOC#" not in str(opened)
        rest = service.list_my_work(SCOPED, limit=2, cursor=page.next_token)
        assert _keys(rest) == ["mine-c.pdf"]

    def test_a_one_queue_token_is_refused_on_the_all_queues_listing(self, service):
        from idp_common.review_queues.exceptions import ReviewValidationError

        for n in range(3):
            _seed(service, f"first-a{n}.pdf", "profile-a")
        token = service.list_queue_items(
            SCOPED, QueueRef(queue="first"), claimable=True, limit=1, cursor=None
        ).next_token
        with pytest.raises(ReviewValidationError) as refused:
            service.list_queue_items(
                SCOPED, None, claimable=True, limit=1, cursor=token
            )
        assert refused.value.code == "BAD_CURSOR"

    def test_a_token_is_refused_for_another_reviewer(self, service):
        from idp_common.review_queues.exceptions import ReviewValidationError

        for n in range(3):
            _seed(service, f"first-a{n}.pdf", "profile-a")
        token = service.list_queue_items(
            SCOPED, None, claimable=True, limit=1, cursor=None
        ).next_token
        with pytest.raises(ReviewValidationError) as refused:
            service.list_queue_items(
                OTHER_REVIEWER, None, claimable=True, limit=1, cursor=token
            )
        assert refused.value.code == "BAD_CURSOR"

    def test_a_claimable_token_is_refused_on_the_full_listing(self, service):
        from idp_common.review_queues.exceptions import ReviewValidationError

        for n in range(3):
            _seed(service, f"first-a{n}.pdf", "profile-a")
        ref = QueueRef(queue="first")
        token = service.list_queue_items(
            SCOPED, ref, claimable=True, limit=1, cursor=None
        ).next_token
        with pytest.raises(ReviewValidationError) as refused:
            service.list_queue_items(
                SCOPED, ref, claimable=False, limit=1, cursor=token
            )
        assert refused.value.code == "BAD_CURSOR"


@pytest.mark.unit
class TestResumeAfterSortKey:
    def test_query_queue_resumes_strictly_after_a_sort_key(self, service):
        from idp_common.review_queues import keys

        for n in range(4):
            _seed(service, f"first-a{n}.pdf", "profile-a")
        second = service.store.get_item("first-a1.pdf")
        after = keys.queue_sk(second.enqueued_at_ms, "first-a1.pdf")
        items, _ = service.store.query_queue(
            QueueRef(queue="first"), open_only=True, limit=10, after=after
        )
        assert [i.doc_key for i in items] == ["first-a2.pdf", "first-a3.pdf"]
        with pytest.raises(ValueError):
            service.store.query_queue(
                QueueRef(queue="first"),
                open_only=True,
                limit=10,
                after=after,
                start_key={"PK": "x"},
            )
