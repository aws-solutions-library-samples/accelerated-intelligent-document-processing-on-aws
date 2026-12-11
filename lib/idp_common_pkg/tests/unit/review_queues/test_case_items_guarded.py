# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A case item is never taken for a document (CR-1, CR-2).

A case item, the review of a workflow case's step, lives in the review table under
its own partition, ``CASE#<caseId>#<stepId>``, which is also its API key. No
document item can be written there, and purging a document never deletes one.

The per-item operations and a sweep run on a case item with document fakes that
record any use and fail it: the document loader, the tracking-table service, the
finalize sender, S3 and the configuration resolver. The operations a case item has
work without them; the ones only a document's review has refuse it. A path that
still reads the item as a document fails here. Moto.
"""

import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from idp_common.review_queues import keys
from idp_common.review_queues.api_models import CreateQueueArgs
from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.exceptions import (
    ReviewConflict,
    ReviewValidationError,
)
from idp_common.review_queues.models import (
    CallerContext,
    QueueRef,
    ReviewItemRecord,
    UserInfo,
    presentation,
)
from idp_common.review_queues.queue_defs import (
    DEFAULT_QUEUE_ID,
    DEFAULT_RELEASE_REASONS,
    QueueDefinition,
)
from idp_common.review_queues.service import ReviewQueueService
from idp_common.review_queues.statuses import SKIP_ALL_REASONS
from idp_common.review_queues.store import ReviewStore, item_to_dynamo
from idp_common.review_queues.sweeper import ReviewSweeper

from ._case_item import CASE_ID, CYCLE, KEY, case_item, case_subject, put_case_item
from ._table import REGION
from .test_routing_step import _S3, _decide, _document, _section

pytestmark = pytest.mark.unit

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
ANSWERS = {"covered": True}


class _Tripwire:
    """A document dependency: records any use and fails it.

    A failure the service swallows (its best-effort writes catch any exception)
    is still recorded, so the tests read ``calls`` rather than wait for a raise.
    """

    def __init__(self, name: str):
        self.name = name
        self.calls: list[str] = []

    def _fail(self, what: str):
        self.calls.append(what)
        raise AssertionError(f"{what} was used for a case item")

    def __call__(self, *args, **kwargs):
        self._fail(self.name)

    def __getattr__(self, attr: str):
        if attr.startswith("__"):
            raise AttributeError(attr)
        return lambda *args, **kwargs: self._fail(f"{self.name}.{attr}")


@pytest.fixture
def store(review_table):
    review_store = ReviewStore(review_table, region=REGION)
    review_store.queue_defs.put(
        QueueDefinition(id=DEFAULT_QUEUE_ID, eligible_annotators=[ANN]), create=True
    )
    return review_store


@pytest.fixture
def env(store, monkeypatch):
    monkeypatch.setattr(
        "idp_common.review_queues.service._put_metric", lambda *a, **k: None
    )
    wires = {
        name: _Tripwire(name)
        for name in (
            "document_loader",
            "document_service",
            "finalize_sender",
            "s3",
            "configuration_of",
        )
    }
    notifier = MagicMock()
    service = ReviewQueueService(
        store,
        QueueDirectory(store.queue_defs),
        notifier=notifier,
        finalize_sender=wires["finalize_sender"],
        s3=wires["s3"],
        document_loader=wires["document_loader"],
        user_lookup=lambda email: UserInfo(
            email=email, exists=True, groups=frozenset({"Annotator"})
        ),
        output_bucket="out",
        document_service=wires["document_service"],
        configuration_of=wires["configuration_of"],
    )
    service.create_queue(
        ADMIN,
        CreateQueueArgs(
            id="adjusters",
            priority=80,
            eligible_annotators=[ANN],
            questionnaire=QUESTIONS,
        ),
    )
    return SimpleNamespace(store=store, service=service, wires=wires, notifier=notifier)


def _used(env) -> list[str]:
    return [call for wire in env.wires.values() for call in wire.calls]


def _put_case(env, **fields) -> ReviewItemRecord:
    """A case item in Adjusters, fixed to its questionnaire as an item is."""
    queue = env.store.queue_defs.read_current("adjusters")
    return put_case_item(env.store, **{**presentation(queue), **fields})


def _stored(store, key=KEY) -> dict:
    return store.get_item(key).model_dump()


class TestKeysAndRecord:
    def test_a_case_item_is_stored_under_its_key_with_its_case(self, store):
        record = put_case_item(store)

        raw = store.client.get_item({"PK": KEY, "SK": keys.ITEM_SK})
        assert raw["Case"]["CaseId"] == CASE_ID
        loaded = store.get_item(KEY)
        assert (loaded.subject, loaded.case) == ("case", record.case)
        assert [d.object_key for d in loaded.case.documents] == [
            "claims/1042/bill.pdf",
            "claims/1042/notes.pdf",
        ]

    def test_its_rows_share_its_partition_and_documents_keep_theirs(self):
        assert KEY == f"CASE#{CASE_ID}#adjust"
        for row in (
            keys.item_key(KEY),
            keys.answers_key(KEY, CYCLE),
            keys.result_key(KEY, CYCLE),
        ):
            assert row["PK"] == KEY
        assert keys.item_key("claims/1042/bill.pdf")["PK"] == "DOC#claims/1042/bill.pdf"

    def test_the_subject_is_read_from_the_key(self):
        # An item in a case partition stays a case item without its Case map.
        assert case_item(case=None).subject == "case"
        assert case_item(key="claims/1042/bill.pdf", case=None).subject == "document"


class TestDocumentsNeverTakeACasePartition:
    def _document_item(self, **fields) -> ReviewItemRecord:
        """What routing or Send to review would write for a document keyed ``KEY``."""
        return ReviewItemRecord(
            doc_key=KEY,
            cycle_id="1" * 21,
            profile="lending",
            queue=DEFAULT_QUEUE_ID,
            state="HOLDING",
            version=2,
            enqueued_at="2026-12-08T11:00:00.000Z",
            enqueued_at_ms=2,
            **fields,
        )

    def test_both_document_writers_refuse_the_key(self, store):
        existing = put_case_item(store)
        before = _stored(store)
        writes = (
            lambda: store.put_holding(self._document_item(phase1_execution_arn="a")),
            lambda: store.put_holding(self._document_item(), supersede=existing),
            lambda: store.put_manual_holding(self._document_item(), replaces=None),
            lambda: store.put_manual_holding(self._document_item(), replaces=existing),
        )
        for write in writes:
            with pytest.raises(ReviewValidationError) as exc:
                write()
            assert exc.value.code == "CASE_KEY"
        assert _stored(store) == before

    def test_routing_refuses_to_place_such_a_document(self, store):
        put_case_item(store, queue=DEFAULT_QUEUE_ID)
        before = _stored(store)
        s3 = _S3()
        document = _document(KEY, _section(KEY, s3, "1", alert=True))

        with pytest.raises(ReviewValidationError, match="CASE_KEY"):
            _decide(document, store, s3)

        assert _stored(store) == before
        assert store.list_history(KEY, CYCLE) == []
        assert s3.deleted == []

    def test_purging_such_a_document_deletes_nothing(self, store):
        put_case_item(store)
        before = _stored(store)
        store.put_history(KEY, CYCLE, "claimed", ANN, {}, None, now_ms=1, now_iso="t")

        assert store.purge_document(KEY, now_iso="2026-12-08T12:00:00.000Z") == 0

        assert _stored(store) == before
        assert [h.event for h in store.list_history(KEY, CYCLE)] == ["claimed"]

    def test_withdrawing_a_case_key_changes_nothing(self, env):
        _put_case(env, owner=ANNOTATOR)
        before = _stored(env.store)

        for reason in ("reprocessed", "aborted", "document_missing"):
            assert env.service.withdraw(KEY, reason) is False
        assert env.service.withdraw(KEY, "sent_back", expected_cycle="9" * 21) is False
        assert env.service.purge_document(KEY) == 0

        assert _stored(env.store) == before
        assert _used(env) == []


#: The per-item operations a case item takes: (name, held, call, state after).
#: ``held`` starts the item assigned to the Annotator.
WORKS = [
    ("get_item_detail", False, lambda s: s.get_item_detail(ANNOTATOR, KEY), "OPEN"),
    ("claim", False, lambda s: s.claim(ANNOTATOR, KEY, CYCLE), "CLAIMED"),
    ("claim_next", False, lambda s: s.claim_next(ANNOTATOR), "CLAIMED"),
    ("renew", True, lambda s: s.renew(ANNOTATOR, KEY, CYCLE), "CLAIMED"),
    (
        "release",
        True,
        lambda s: s.release(ANNOTATOR, KEY, CYCLE, DEFAULT_RELEASE_REASONS[0]),
        "OPEN",
    ),
    (
        "save_answers",
        True,
        lambda s: s.save_answers(ANNOTATOR, KEY, CYCLE, ANSWERS, None),
        "CLAIMED",
    ),
    ("get_result", False, lambda s: s.get_result(ADMIN, KEY, CYCLE), "OPEN"),
    ("reassign", False, lambda s: s.reassign(ADMIN, KEY, CYCLE, ANN), "CLAIMED"),
    ("take_over", True, lambda s: s.take_over(ADMIN, KEY, CYCLE), "CLAIMED"),
    ("force_release", True, lambda s: s.force_release(ADMIN, KEY, CYCLE), "OPEN"),
]

#: The per-item operations only a document's review has: (name, held, call).
#: Submit, Reject and Move end or move a case item in its own way
#: (``test_case_item_endings``).
REFUSED = [
    (
        "skip_review",
        False,
        lambda s: s.skip_all_reviews(
            ADMIN, KEY, CYCLE, reason=SKIP_ALL_REASONS[0], source="review_queue"
        ),
    ),
    (
        "skip_all_reviews",
        True,
        lambda s: s.skip_all_reviews(ANNOTATOR, KEY, CYCLE, reason=SKIP_ALL_REASONS[0]),
    ),
    ("completion_plan", True, lambda s: s.completion_plan(ANNOTATOR, KEY, CYCLE)),
    ("send_back", True, lambda s: s.authorize_send_back(ANNOTATOR, KEY, CYCLE)),
    (
        "save_draft",
        True,
        lambda s: s.save_draft(ANNOTATOR, KEY, CYCLE, "1", {"a": 1}, None),
    ),
    ("document_results", False, lambda s: s.document_results(ADMIN, KEY)),
]


class TestPerItemOperations:
    @pytest.mark.parametrize("name,held,call,state", WORKS, ids=[op[0] for op in WORKS])
    def test_works_without_a_document(self, env, name, held, call, state):
        _put_case(env, owner=ANNOTATOR if held else None)

        call(env.service)

        assert _used(env) == []
        after = env.store.get_item(KEY)
        assert (after.state, after.case.case_id) == (state, CASE_ID)

    @pytest.mark.parametrize("name,held,call", REFUSED, ids=[op[0] for op in REFUSED])
    def test_a_document_only_action_is_refused(self, env, name, held, call):
        _put_case(env, owner=ANNOTATOR if held else None)
        before = _stored(env.store)

        with pytest.raises(ReviewValidationError) as exc:
            call(env.service)

        assert exc.value.code == "DOCUMENT_ONLY"
        assert _stored(env.store) == before
        assert _used(env) == []

    def test_opening_one_shows_no_sections_and_withdraws_nothing(self, env):
        _put_case(env)

        detail = env.service.get_item_detail(ANNOTATOR, KEY)

        assert (detail.sections, detail.earlier_results) == ([], None)
        assert detail.questionnaire is not None
        assert env.store.get_item(KEY).state == "OPEN"

    def test_an_item_whose_case_map_is_missing_is_still_a_case_item(self, env):
        _put_case(env, owner=ANNOTATOR, case=None)

        env.service.get_item_detail(ANNOTATOR, KEY)
        with pytest.raises(ReviewConflict, match="CASE_UNREADABLE"):
            env.service.complete(ANNOTATOR, KEY, CYCLE, answers=ANSWERS)

        assert _used(env) == []

    def test_deleting_its_queue_moves_it_with_its_questions(self, env):
        _put_case(env)

        assert env.service.delete_queue(ADMIN, "adjusters") == 1

        moved = env.store.get_item(KEY)
        assert (moved.queue, moved.questionnaire_queue) == (
            DEFAULT_QUEUE_ID,
            "adjusters",
        )
        assert _used(env) == []


class TestSweep:
    def test_a_sweep_reminds_and_expires_without_reading_a_document(self, env):
        now_ms = int(time.time() * 1000)
        due = {"sweep_at_ms": now_ms - 1}
        reminded = _put_case(
            env, case_id="c-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", owner=ANNOTATOR, **due
        )
        expired = _put_case(
            env,
            case_id="c-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            owner=ANNOTATOR,
            lease_minutes=60,
            lease_expires_at_ms=now_ms - 1,
            **due,
        )
        # A case item is never held; one that were is left alone. A finalizing
        # one has its result published (test_case_item_endings).
        held = _put_case(
            env, case_id="c-cccccccccccccccccccccccccccccccc", state="HOLDING", **due
        )
        untouched = {held.doc_key: _stored(env.store, held.doc_key)}
        sweeper = ReviewSweeper(
            env.store,
            sfn_client=_Tripwire("sfn"),
            lambda_client=_Tripwire("lambda"),
            tracker_function_name="tracker",
            state_machine_arn="arn:aws:states:us-east-1:123456789012:stateMachine:sm",
            finalize_sender=env.wires["finalize_sender"],
            document_service=env.wires["document_service"],
            directory=env.service.directory,
            notifier=env.notifier,
            s3=env.wires["s3"],
            output_bucket="out",
            metrics=lambda *a, **k: None,
        )

        report = sweeper.run(deadline_ms=now_ms + 10 * 60_000)

        assert _used(env) == []
        assert sweeper.sfn.calls == sweeper.lambda_client.calls == []
        assert (report.visited, report.warned, report.expired) == (3, 1, 1)
        assert (report.withdrawn, report.holds_reaped, report.finalize_resent) == (
            0,
            0,
            0,
        )
        assert env.store.get_item(reminded.doc_key).sweep_at_ms is None
        assert env.store.get_item(expired.doc_key).state == "OPEN"
        for key, before in untouched.items():
            assert _stored(env.store, key) == before
        env.notifier.task_reminder.assert_called_once()
        env.notifier.claim_expired.assert_called_once()


class TestListings:
    def test_case_items_list_count_and_claim_beside_documents(self, env):
        _put_case(env)
        document = case_item(key="intake/form.pdf", case=None, profile="default")
        env.store.client.put_item(item_to_dynamo(document))
        both = {KEY, "intake/form.pdf"}
        adjusters = QueueRef(queue="adjusters")

        one = env.service.list_queue_items(
            ANNOTATOR, adjusters, claimable=True, limit=50, cursor=None
        )
        every = env.service.list_queue_items(
            ANNOTATOR, None, claimable=False, limit=50, cursor=None
        )
        assert {i.object_key for i in one.items} == both
        assert {i.object_key for i in every.items} == both
        mine = env.service.get_my_queues(ANNOTATOR)
        (summary,) = [q for q in mine.queues if q.name == "adjusters"]
        assert (summary.depth, summary.unclaimed) == (2, 2)

        # The case item is the older of the two, so Claim next takes it.
        claimed = env.service.claim_next(ANNOTATOR, adjusters).item
        assert claimed is not None and claimed.object_key == KEY
        work = env.service.list_my_work(ANNOTATOR, limit=50, cursor=None)
        assert [i.object_key for i in work.items] == [KEY]
        (health,) = [
            h
            for h in env.service.overview(ADMIN).queues
            if h.summary.name == "adjusters"
        ]
        assert (health.summary.depth, health.summary.claimed) == (2, 1)
        assert _used(env) == []


class TestTheItemView:
    def test_a_case_item_shows_its_subject_and_its_case(self, env):
        _put_case(env)

        view = env.service.get_item_detail(ANNOTATOR, KEY).item.dump()

        assert (view["objectKey"], view["subject"]) == (KEY, "case")
        assert view["case"] == {
            "caseId": CASE_ID,
            "workflowId": "claim-review",
            "workflowName": "Claim review",
            "workflowRevision": 3,
            "stepId": "adjust",
            "stepTitle": "An adjuster decides the line",
            "seq": 7,
            "correlationId": "tk-example",
            "title": "Claim 1042: dental cleaning",
            "reason": "Dental cleaning, $95: no rule covers it",
            "dueAt": "2099-12-09T10:00:00.000Z",
            "timeoutAt": "2099-12-15T10:00:00.000Z",
            "documents": [
                {"objectKey": "claims/1042/bill.pdf", "label": "Bill"},
                {"objectKey": "claims/1042/notes.pdf", "label": None},
            ],
            "test": False,
        }

    def test_an_item_from_before_its_names_were_kept_shows_its_ids(self, env):
        older = _put_case(env, case=case_subject(workflow_name=None, step_title=None))
        assert not {"WorkflowName", "StepTitle"} & set(item_to_dynamo(older)["Case"])

        case = env.service.get_item_detail(ANNOTATOR, KEY).item.dump()["case"]

        assert (case["workflowName"], case["stepTitle"]) == (None, None)
        assert (case["workflowId"], case["stepId"]) == ("claim-review", "adjust")

    def test_a_document_item_shows_its_subject_and_no_case(self, env):
        document = case_item(key="intake/form.pdf", case=None, profile="default")
        env.store.client.put_item(item_to_dynamo(document))

        page = env.service.list_queue_items(
            ADMIN, QueueRef(queue="adjusters"), claimable=False, limit=50, cursor=None
        )

        (view,) = [i.dump() for i in page.items]
        assert (view["objectKey"], view["subject"], view["case"]) == (
            "intake/form.pdf",
            "document",
            None,
        )
