# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Assign dialog lists only the Annotators the selected items can go to.

``eligible_assignees`` judges each candidate exactly as ``reassign`` judges an
assignee: an Annotator, listed on the item's queue, whose configuration scope admits
the item's profile. So every name the dialog offers is one Assign accepts, and the
names it leaves out are the ones Assign would refuse with ``ASSIGNEE_NOT_ELIGIBLE``.
"""

import time
from unittest.mock import MagicMock

import pytest

from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.exceptions import (
    ReviewAccessDenied,
    ReviewConflict,
    ReviewItemNotFound,
    ReviewValidationError,
)
from idp_common.review_queues.models import CallerContext, ReviewItemRecord, UserInfo
from idp_common.review_queues.queue_defs import QueueDefinition
from idp_common.review_queues.service import ReviewQueueService
from idp_common.review_queues.store import ReviewStore, item_to_dynamo

pytestmark = pytest.mark.unit

CYCLE = "0" * 21
A_ONLY = "a-only@example.com"
B_ONLY = "b-only@example.com"
UNSCOPED = "any@example.com"
BOSS = "boss@example.com"
NOT_LISTED = "elsewhere@example.com"
BROKEN = "broken@example.com"
#: An Annotator who is also a Reviewer, and is not listed on the queue.
BOTH = "both@example.com"

ADMIN = CallerContext(
    reviewer_key="admin@example.com",
    email="admin@example.com",
    groups=frozenset({"Admin"}),
    is_admin=True,
)
SCOPES = {A_ONLY: ["profile-a"], B_ONLY: ["profile-b"], UNSCOPED: None}


def _info(email, *, admin=False):
    groups = {"Annotator", "Admin"} if admin else {"Annotator"}
    return UserInfo(
        email=email, exists=True, groups=frozenset(groups), issued_email=email, sub="s"
    )


CANDIDATES = [
    _info(A_ONLY),
    _info(B_ONLY),
    _info(UNSCOPED),
    _info(BOSS, admin=True),
    _info(NOT_LISTED),
]
#: With an Annotator whose configuration scope cannot be read.
WITH_BROKEN = [*CANDIDATES, _info(BROKEN)]

#: What the user directory reports (``cognito_user_lookup``): each user's real groups,
#: where the dialog's candidates (``annotator_candidates``) carry only Annotator and
#: Admin. BOTH is a Reviewer too.
DIRECTORY = {
    **{c.email: c for c in WITH_BROKEN},
    BOTH: UserInfo(
        email=BOTH,
        exists=True,
        groups=frozenset({"Annotator", "Reviewer"}),
        issued_email=BOTH,
        sub="s",
    ),
}


def _scope(info):
    if info.email == BROKEN:
        raise RuntimeError("users table unreadable")
    return SCOPES.get(info.email)


@pytest.fixture
def service(review_table, monkeypatch):
    monkeypatch.setenv("HITL_TABLE_NAME", review_table)
    directory = QueueDirectory()
    listed = [A_ONLY, B_ONLY, UNSCOPED, BOSS, BROKEN]
    directory.queue_defs.put(
        QueueDefinition(id="claims", eligible_annotators=listed), create=True
    )
    directory.invalidate()
    return ReviewQueueService(
        ReviewStore(review_table),
        directory,
        notifier=MagicMock(),
        s3=MagicMock(),
        user_lookup=DIRECTORY.get,
        scope_lookup=_scope,
    )


_clock = [int(time.time() * 1000)]


def _seed(service, doc_key, profile):
    _clock[0] += 1000
    service.store.client.put_item(
        item_to_dynamo(
            ReviewItemRecord(
                doc_key=doc_key,
                cycle_id=CYCLE,
                profile=profile,
                queue="claims",
                state="OPEN",
                enqueued_at="2026-12-24T00:00:00.000Z",
                enqueued_at_ms=_clock[0],
                sections=["1"],
                version=1,
            )
        )
    )


class TestEligibleAssignees:
    def test_only_annotators_on_the_queue_whose_scope_admits_the_item(self, service):
        _seed(service, "a.pdf", "profile-a")
        assert service.eligible_assignees(ADMIN, [("a.pdf", CYCLE)], CANDIDATES) == [
            A_ONLY,
            UNSCOPED,
            BOSS,
        ]

    def test_several_items_offer_only_who_can_take_every_one(self, service):
        _seed(service, "a.pdf", "profile-a")
        _seed(service, "b.pdf", "profile-b")
        assert service.eligible_assignees(
            ADMIN, [("a.pdf", CYCLE), ("b.pdf", CYCLE)], CANDIDATES
        ) == [UNSCOPED, BOSS]

    def test_every_name_offered_is_one_assign_accepts_and_no_other(self, service):
        _seed(service, "a.pdf", "profile-a")
        offered = set(service.eligible_assignees(ADMIN, [("a.pdf", CYCLE)], CANDIDATES))
        for candidate in CANDIDATES:
            _seed(service, "a.pdf", "profile-a")  # back to open, unassigned
            try:
                service.reassign(ADMIN, "a.pdf", CYCLE, candidate.email)
                accepted = True
            except ReviewValidationError as exc:
                assert exc.code == "ASSIGNEE_NOT_ELIGIBLE"
                accepted = False
            assert accepted == (candidate.email in offered), candidate.email

    def test_a_reviewer_who_is_also_an_annotator_is_judged_by_the_list_alone(
        self, service
    ):
        # Not listed on the queue: the dialog leaves them out (its candidate holds
        # Annotator only), and Assign, which reads their real groups, refuses too.
        _seed(service, "a.pdf", "profile-a")
        candidates = [*CANDIDATES, _info(BOTH)]
        assert BOTH not in service.eligible_assignees(
            ADMIN, [("a.pdf", CYCLE)], candidates
        )
        with pytest.raises(ReviewValidationError) as exc:
            service.reassign(ADMIN, "a.pdf", CYCLE, BOTH)
        assert exc.value.code == "ASSIGNEE_NOT_ELIGIBLE"

    def test_an_unreadable_scope_refuses_the_list_as_it_refuses_assign(self, service):
        # Leaving that Annotator out would show a list that reads as complete.
        _seed(service, "a.pdf", "profile-a")
        with pytest.raises(ReviewValidationError) as exc:
            service.eligible_assignees(ADMIN, [("a.pdf", CYCLE)], WITH_BROKEN)
        assert exc.value.code == "ASSIGNEE_NOT_ELIGIBLE"
        with pytest.raises(ReviewValidationError):
            service.reassign(ADMIN, "a.pdf", CYCLE, BROKEN)

    def test_a_missing_or_stale_item_is_refused_as_assigning_it_would_be(self, service):
        with pytest.raises(ReviewItemNotFound):
            service.eligible_assignees(ADMIN, [("gone.pdf", CYCLE)], CANDIDATES)
        _seed(service, "a.pdf", "profile-a")
        with pytest.raises(ReviewConflict):
            service.eligible_assignees(ADMIN, [("a.pdf", "1" * 21)], CANDIDATES)

    def test_only_an_admin_may_ask(self, service):
        _seed(service, "a.pdf", "profile-a")
        annotator = CallerContext(
            reviewer_key=A_ONLY,
            email=A_ONLY,
            groups=frozenset({"Annotator"}),
            is_admin=False,
        )
        with pytest.raises(ReviewAccessDenied):
            service.eligible_assignees(annotator, [("a.pdf", CYCLE)], CANDIDATES)
