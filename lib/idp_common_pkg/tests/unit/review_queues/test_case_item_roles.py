# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Case items follow the queues' roles (CR-17).

A case item goes through the access checks a document's item does: an Admin works
and assigns in any queue, an Annotator works the queues that list them, and a
Reviewer works production queues. A case item has no profile, so a caller whose
``allowedConfigVersions`` is set sees none: it fails closed. The scoped Reviewer
still works a document item in scope, so these are not refusals of everything.
Moto.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from idp_common.review_queues.api_models import CreateQueueArgs
from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.exceptions import (
    ReviewAccessDenied,
    ReviewValidationError,
)
from idp_common.review_queues.models import (
    CallerContext,
    QueueRef,
    UserInfo,
    presentation,
)
from idp_common.review_queues.service import ReviewQueueService
from idp_common.review_queues.store import ReviewStore, item_to_dynamo

from ._case_item import CYCLE, KEY, case_item, put_case_item
from ._table import REGION

pytestmark = pytest.mark.unit

ANN = "ann@example.com"
OTHER = "other@example.com"
REV = "rev@example.com"
SCOPED = "scoped@example.com"
GROUPS = {ANN: "Annotator", OTHER: "Annotator", REV: "Reviewer", SCOPED: "Reviewer"}


def _person(email: str, **fields) -> CallerContext:
    return CallerContext(
        reviewer_key=email, email=email, groups=frozenset({GROUPS[email]}), **fields
    )


ROLES = {
    "admin": CallerContext(
        reviewer_key="admin@example.com",
        email="admin@example.com",
        groups=frozenset({"Admin"}),
        is_admin=True,
    ),
    "listed_annotator": _person(ANN),
    "unlisted_annotator": _person(OTHER),
    "reviewer": _person(REV),
    "scoped_reviewer": _person(SCOPED, allowed_versions=["claims"]),
}

#: What a role may do with a case item: whether its listings show it, and for
#: the rest, ``None`` when allowed or the refusal's code.
EXPECTED = {
    "admin": dict(listed=True, open=None, claim=None, answer=None, assign=None),
    "listed_annotator": dict(
        listed=True, open=None, claim=None, answer=None, assign="ROLE"
    ),
    "unlisted_annotator": dict(
        listed=False,
        open="NOT_A_MEMBER",
        claim="NOT_A_MEMBER",
        answer="NOT_A_MEMBER",
        assign="ROLE",
    ),
    "reviewer": dict(listed=True, open=None, claim=None, answer=None, assign="ROLE"),
    "scoped_reviewer": dict(
        listed=False,
        open="OUT_OF_SCOPE",
        claim="OUT_OF_SCOPE",
        answer="OUT_OF_SCOPE",
        assign="ROLE",
    ),
}

ANSWERS = {"covered": True}


@pytest.fixture
def env(review_table):
    store = ReviewStore(review_table, region=REGION)
    service = ReviewQueueService(
        store,
        QueueDirectory(store.queue_defs),
        notifier=MagicMock(),
        s3=MagicMock(),
        user_lookup=lambda email: UserInfo(
            email=email,
            exists=email in GROUPS,
            groups=frozenset({GROUPS[email]} if email in GROUPS else ()),
        ),
    )
    service.create_queue(
        ROLES["admin"],
        CreateQueueArgs(
            id="adjusters",
            eligible_annotators=[ANN],
            questionnaire={
                "questions": [
                    {
                        "key": "covered",
                        "label": "Is the line covered?",
                        "type": "yes_no",
                    }
                ]
            },
        ),
    )
    queue = store.queue_defs.read_current("adjusters")
    put_case_item(store, **presentation(queue))
    return SimpleNamespace(store=store, service=service)


def _outcome(call):
    """``None`` when the call is allowed, else the code of its access refusal."""
    try:
        call()
    except ReviewAccessDenied as exc:
        return exc.code
    return None


@pytest.mark.parametrize("role", sorted(ROLES))
class TestRoleMatrix:
    def test_list(self, env, role):
        caller = ROLES[role]
        every = env.service.list_queue_items(
            caller, None, claimable=False, limit=50, cursor=None
        )
        assert (KEY in {i.object_key for i in every.items}) is EXPECTED[role]["listed"]

        queue: list = []
        outcome = _outcome(
            lambda: queue.extend(
                env.service.list_queue_items(
                    caller,
                    QueueRef(queue="adjusters"),
                    claimable=True,
                    limit=50,
                    cursor=None,
                ).items
            )
        )
        # Only an Annotator the queue doesn't list is refused the queue itself.
        assert outcome == ("NOT_A_MEMBER" if role == "unlisted_annotator" else None)
        assert (KEY in {i.object_key for i in queue}) is EXPECTED[role]["listed"]

    def test_open(self, env, role):
        outcome = _outcome(lambda: env.service.get_item_detail(ROLES[role], KEY))
        assert outcome == EXPECTED[role]["open"]

    def test_claim(self, env, role):
        caller = ROLES[role]
        outcome = _outcome(lambda: env.service.claim(caller, KEY, CYCLE))
        assert outcome == EXPECTED[role]["claim"]
        held = env.store.get_item(KEY)
        assert (held.owner_key == caller.reviewer_key) is (outcome is None)
        work = env.service.list_my_work(caller, limit=50, cursor=None)
        assert [i.object_key for i in work.items] == ([KEY] if outcome is None else [])
        if outcome is not None:
            assert env.service.claim_next(caller).item is None

    def test_answer(self, env, role):
        caller = ROLES[role]
        _outcome(lambda: env.service.claim(caller, KEY, CYCLE))
        outcome = _outcome(
            lambda: env.service.save_answers(caller, KEY, CYCLE, ANSWERS, None)
        )
        assert outcome == EXPECTED[role]["answer"]
        assert (env.store.get_answers(KEY, CYCLE) is not None) is (outcome is None)

    def test_assign(self, env, role):
        outcome = _outcome(lambda: env.service.reassign(ROLES[role], KEY, CYCLE, ANN))
        assert outcome == EXPECTED[role]["assign"]
        assert (env.store.get_item(KEY).owner_key == ANN) is (outcome is None)


class TestAssignees:
    @pytest.mark.parametrize("assignee", [OTHER, REV])
    def test_only_a_listed_annotator_is_assigned_one(self, env, assignee):
        with pytest.raises(ReviewValidationError) as exc:
            env.service.reassign(ROLES["admin"], KEY, CYCLE, assignee)
        assert exc.value.code == "ASSIGNEE_NOT_ELIGIBLE"
        assert env.store.get_item(KEY).state == "OPEN"

        env.service.reassign(ROLES["admin"], KEY, CYCLE, ANN)
        assert env.store.get_item(KEY).owner_key == ANN


class TestScopedCallers:
    def test_a_scoped_reviewer_works_a_document_in_scope_beside_it(self, env):
        document = case_item(key="intake/form.pdf", case=None, profile="claims")
        env.store.client.put_item(item_to_dynamo(document))
        caller = ROLES["scoped_reviewer"]

        every = env.service.list_queue_items(
            caller, None, claimable=False, limit=50, cursor=None
        )
        assert [i.object_key for i in every.items] == ["intake/form.pdf"]
        assert env.service.claim_next(caller).item.object_key == "intake/form.pdf"
