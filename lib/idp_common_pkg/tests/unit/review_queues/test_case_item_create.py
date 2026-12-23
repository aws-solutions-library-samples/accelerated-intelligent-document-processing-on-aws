# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The workflows stack puts a case's step in a review queue (CR-9).

``create_case_item`` writes a case item OPEN in a queue that exists, is on and asks
questions, fixed to a questionnaire version, with a ``created`` history entry. One
live item per step: a second create is refused and the first is found with
``live_case_item``; once it has ended, a create starts a new cycle. The service
comes from ``create_case_item_service``, the workflows stack's wiring, which has no
document dependency for a create to reach. Moto.
"""

import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from idp_common.review_queues.api_models import CreateQueueArgs, UpdateQueueArgs
from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.exceptions import ReviewConflict, ReviewValidationError
from idp_common.review_queues.models import CallerContext, QueueRef
from idp_common.review_queues.queue_defs import DEFAULT_QUEUE_ID, QueueDefinition
from idp_common.review_queues.service import (
    ReviewQueueService,
    create_case_item_service,
)
from idp_common.review_queues.store import ReviewStore, item_to_dynamo

from ._case_item import CASE_ID, KEY, STEP_ID, case_item, case_subject
from ._table import REGION

pytestmark = pytest.mark.unit

#: A well-formed case id no case has.
UNKNOWN_CASE = "c-ffffffffffffffffffffffffffffffff"
ANN = "ann@example.com"
ANNOTATOR = CallerContext(reviewer_key=ANN, email=ANN, groups=frozenset({"Annotator"}))
ADMIN = CallerContext(
    reviewer_key="admin@example.com",
    email="admin@example.com",
    groups=frozenset({"Admin"}),
    is_admin=True,
)
QUESTIONS = {
    "questions": [
        {"key": "covered", "label": "Is the line covered?", "type": "yes_no"},
    ]
}
MORE_QUESTIONS = {
    "questions": [
        *QUESTIONS["questions"],
        {"key": "amount", "label": "Amount to pay", "type": "number"},
    ]
}


@pytest.fixture
def env(review_table, monkeypatch):
    monkeypatch.setenv("HITL_TABLE_NAME", review_table)
    monkeypatch.setenv("DATA_RETENTION_IN_DAYS", "30")
    store = ReviewStore(review_table, region=REGION)
    store.queue_defs.put(
        QueueDefinition(id=DEFAULT_QUEUE_ID, eligible_annotators=[ANN]), create=True
    )
    admin = ReviewQueueService(
        store, QueueDirectory(store.queue_defs), notifier=MagicMock()
    )
    for args in (
        dict(id="adjusters", priority=80, questionnaire=QUESTIONS),
        dict(id="paused", questionnaire=QUESTIONS, enabled=False),
        dict(id="plain"),
    ):
        admin.create_queue(ADMIN, CreateQueueArgs(eligible_annotators=[ANN], **args))
    return SimpleNamespace(store=store, admin=admin, cases=create_case_item_service())


def _create(env, **overrides):
    queue = overrides.pop("queue", "adjusters")
    return env.cases.create_case_item(case_subject(**overrides), queue=queue)


def _set_state(env, state):
    current = env.store.get_item(KEY)
    env.store.transition(KEY, expected_version=current.version, set_={"State": state})


class TestCreate:
    def test_an_item_is_written_open_with_the_queues_current_questions(self, env):
        record = env.cases.create_case_item(case_subject(), queue=" Adjusters ")

        stored = env.store.get_item(KEY)
        assert stored == record
        assert (stored.subject, stored.state, stored.queue, stored.profile) == (
            "case",
            "OPEN",
            "adjusters",
            "",
        )
        assert (stored.version, stored.priority, stored.questionnaire_version) == (
            1,
            80,
            1,
        )
        assert stored.case == case_subject()
        (entry,) = env.store.list_history(KEY, record.cycle_id)
        assert (entry.event, entry.actor, entry.details) == (
            "created",
            None,
            {"queue": "adjusters", "questionnaire_version": 1},
        )
        # Kept as long as the stack keeps its data, and its history with it.
        assert abs(stored.expires_after - (time.time() + 30 * 86_400)) < 300
        assert stored.history_expires_after == stored.expires_after

    def test_an_item_a_test_case_creates_says_so(self, env):
        assert _create(env).case.test is False

        record = _create(env, case_id="c-11111111111111111111111111111111", test=True)

        assert env.store.get_item(record.doc_key).case.test is True
        view = env.admin.get_item_detail(ADMIN, record.doc_key).item.dump()
        assert view["case"]["test"] is True

    def test_it_answers_a_given_version_which_must_exist(self, env):
        env.admin.update_queue(
            ADMIN, UpdateQueueArgs(id="adjusters", questionnaire=MORE_QUESTIONS)
        )

        assert _create(env).questionnaire_version == 2
        given = env.cases.create_case_item(
            case_subject(case_id="c-22222222222222222222222222222222"),
            queue="adjusters",
            questionnaire_version=1,
        )
        assert given.questionnaire_version == 1
        for version in (3, 0):
            with pytest.raises(ReviewValidationError) as exc:
                env.cases.create_case_item(
                    case_subject(case_id=UNKNOWN_CASE),
                    queue="adjusters",
                    questionnaire_version=version,
                )
            assert exc.value.code == "UNKNOWN_QUESTIONNAIRE"
        assert env.store.get_item(f"CASE#{UNKNOWN_CASE}#adjust") is None

    @pytest.mark.parametrize(
        "queue,code",
        [
            ("nobody", "UNKNOWN_QUEUE"),
            ("paused", "UNKNOWN_QUEUE"),
            ("plain", "NO_QUESTIONNAIRE"),
        ],
    )
    def test_a_queue_that_is_missing_off_or_asks_nothing_is_refused(
        self, env, queue, code
    ):
        with pytest.raises(ReviewValidationError) as exc:
            _create(env, queue=queue)

        assert exc.value.code == code
        assert env.store.get_item(KEY) is None

    @pytest.mark.parametrize("state", ["OPEN", "CLAIMED", "FINALIZING", "HOLDING"])
    def test_a_second_create_while_live_is_refused_and_finds_the_first(
        self, env, state
    ):
        first = _create(env)
        if state != "OPEN":
            _set_state(env, state)
        before = env.store.get_item(KEY)

        with pytest.raises(ReviewConflict) as exc:
            _create(env, seq=8)

        assert exc.value.code == "LIVE_ITEM"
        assert env.store.get_item(KEY) == before
        assert env.cases.live_case_item(CASE_ID, STEP_ID).cycle_id == first.cycle_id

    def test_a_create_that_loses_a_race_is_refused(self, env, monkeypatch):
        first = _create(env)
        # Its read saw no item, but the first was written before its put.
        monkeypatch.setattr(env.cases.store, "get_item", lambda key, **kw: None)

        with pytest.raises(ReviewConflict) as exc:
            _create(env, seq=8)

        assert exc.value.code == "LIVE_ITEM"
        assert env.store.get_item(KEY) == first

    @pytest.mark.parametrize("ended", ["COMPLETE", "REJECTED", "WITHDRAWN"])
    def test_a_create_after_the_item_ended_starts_a_new_cycle(self, env, ended):
        first = _create(env)
        _set_state(env, ended)
        assert env.cases.live_case_item(CASE_ID, STEP_ID) is None

        second = _create(env, seq=9)

        assert second.cycle_id != first.cycle_id
        assert (second.version, second.state, second.case.seq) == (3, "OPEN", 9)
        assert env.cases.live_case_item(CASE_ID, STEP_ID) == second
        # The ended cycle keeps its own history.
        assert [h.event for h in env.store.list_history(KEY, first.cycle_id)] == [
            "created"
        ]

    def test_the_case_writer_takes_case_items_only(self, env):
        document = case_item(key="claims/1042/bill.pdf", case=None)

        with pytest.raises(ValueError):
            env.store.put_case_item(document, replaces=None)

        assert env.store.get_item("claims/1042/bill.pdf") is None


class TestTheCase:
    @pytest.mark.parametrize(
        "field,value",
        [
            ("case_id", "c-1#x"),
            ("step_id", "adjust/2"),
            ("step_id", ""),
            ("title", ""),
            ("correlation_id", ""),
            ("due_at", "2026-12-09T10:00:00"),
            ("timeout_at", "next week"),
        ],
    )
    def test_a_key_part_title_or_time_it_cannot_hold_is_refused(self, field, value):
        with pytest.raises(ValidationError):
            case_subject(**{field: value})

    def test_times_are_kept_in_utc_to_the_millisecond(self):
        case = case_subject(
            due_at="2026-12-09T11:00:00+01:00", timeout_at="2026-12-15T10:00:00Z"
        )

        assert (case.due_at, case.timeout_at) == (
            "2026-12-09T10:00:00.000Z",
            "2026-12-15T10:00:00.000Z",
        )


class TestWithDocuments:
    def test_a_created_item_is_listed_and_claimed_beside_documents(self, env):
        document = case_item(key="intake/form.pdf", case=None, profile="default")
        env.store.client.put_item(item_to_dynamo(document))
        record = _create(env)
        adjusters = QueueRef(queue="adjusters")

        page = env.admin.list_queue_items(
            ANNOTATOR, adjusters, claimable=True, limit=50, cursor=None
        )
        assert {i.object_key for i in page.items} == {KEY, "intake/form.pdf"}

        claimed = env.admin.claim(ANNOTATOR, KEY, record.cycle_id)
        assert (claimed.subject, claimed.state) == ("case", "CLAIMED")
        work = env.admin.list_my_work(ANNOTATOR, limit=50, cursor=None)
        assert [i.object_key for i in work.items] == [KEY]
        assert [h.event for h in env.store.list_history(KEY, record.cycle_id)] == [
            "created",
            "claimed",
        ]


class TestTheFactory:
    def test_it_wires_no_document_dependency(self, env):
        service = env.cases

        assert (
            service.document_loader,
            service.document_service,
            service.finalize_sender,
            service.configuration_of,
            service.output_bucket,
            service.retention_days,
        ) == (None, None, None, None, "", 30)
        assert service.directory.queue_defs is service.store.queue_defs

    def test_it_is_none_without_a_table(self, monkeypatch):
        monkeypatch.delenv("HITL_TABLE_NAME", raising=False)

        assert create_case_item_service() is None
