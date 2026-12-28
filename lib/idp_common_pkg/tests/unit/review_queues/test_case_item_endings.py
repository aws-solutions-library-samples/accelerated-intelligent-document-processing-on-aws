# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""How a case item's review ends, and how its result reaches the workflow (CR-11,
CR-12, CR-13).

Submit and Reject save the result row as a document's item does, and move the item
to FINALIZING with it; the result is then written to the Output bucket at
``cases/<caseId>/<stepId>/review/result-<cycleId>.json``, whose S3 event resumes
the step, and the item ends. A put that fails leaves the item FINALIZING for the
sweeper to publish. Release reopens it; Move and a reroute keep its questions and
answers. The workflow expires the item when its step times out, and the item takes
no ending after the step's timeout. Document fakes record any use: nothing here
reads a document, a tracking row or a finalize run. Moto.
"""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from idp_common.review_queues.api_models import CreateQueueArgs
from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.exceptions import (
    ReviewConflict,
    ReviewValidationError,
)
from idp_common.review_queues.models import CallerContext, UserInfo
from idp_common.review_queues.queue_defs import (
    DEFAULT_QUEUE_ID,
    DEFAULT_REJECT_REASONS,
    DEFAULT_RELEASE_REASONS,
    QueueDefinition,
)
from idp_common.review_queues.service import (
    ReviewQueueService,
    create_case_item_service,
)
from idp_common.review_queues.store import ReviewStore
from idp_common.review_queues.sweeper import ReviewSweeper
from tests.unit.notifications._cfn_yaml import REPO_ROOT, load_cfn_yaml

from ._case_item import CASE_ID, KEY, STEP_ID, case_subject
from ._table import REGION
from .test_case_items_guarded import _Tripwire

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
        {
            "key": "covered",
            "label": "Is the line covered?",
            "type": "yes_no",
            "required": True,
        },
    ]
}
SENIOR_QUESTIONS = {
    "questions": [
        {"key": "approve", "label": "Approve the payment?", "type": "yes_no"},
    ]
}
ANSWERS = {"covered": True}
REROUTES = [
    {"key": "senior", "label": "Needs a senior adjuster", "target": "seniors"},
    {"key": "fraud", "label": "Possible fraud", "target": "Fraud team"},
]


class _Bucket:
    """The Output bucket: keeps each object written, and can fail the next puts.

    Any other S3 call is a document path, recorded and failed.
    """

    def __init__(self):
        self.objects: dict = {}
        self.failures = 0
        self.calls: list[str] = []

    def write_content(self, content, bucket, key, content_type=None, *, metadata=None):
        if self.failures:
            self.failures -= 1
            raise RuntimeError("the bucket is unavailable")
        assert content_type == "application/json"
        self.objects[(bucket, key)] = json.loads(content)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        self.calls.append(name)
        raise AssertionError(f"s3.{name} was used for a case item")


@pytest.fixture
def env(review_table, monkeypatch):
    monkeypatch.setattr(
        "idp_common.review_queues.service._put_metric", lambda *a, **k: None
    )
    monkeypatch.setenv("HITL_TABLE_NAME", review_table)
    store = ReviewStore(review_table, region=REGION)
    store.queue_defs.put(
        QueueDefinition(id=DEFAULT_QUEUE_ID, eligible_annotators=[ANN]), create=True
    )
    wires = {
        name: _Tripwire(name)
        for name in (
            "document_loader",
            "document_service",
            "finalize_sender",
            "configuration_of",
        )
    }
    bucket = _Bucket()
    notifier = MagicMock()
    service = ReviewQueueService(
        store,
        QueueDirectory(store.queue_defs),
        notifier=notifier,
        finalize_sender=wires["finalize_sender"],
        s3=bucket,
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
            eligible_annotators=[ANN],
            questionnaire=QUESTIONS,
            rerouted_reasons=REROUTES,
        ),
    )
    service.create_queue(
        ADMIN,
        CreateQueueArgs(
            id="seniors", eligible_annotators=[ANN], questionnaire=SENIOR_QUESTIONS
        ),
    )
    return SimpleNamespace(
        store=store,
        service=service,
        cases=create_case_item_service(),
        bucket=bucket,
        wires=wires,
        notifier=notifier,
    )


def _used(env) -> list[str]:
    return [c for w in env.wires.values() for c in w.calls] + env.bucket.calls


def _claimed(env, **case):
    record = env.cases.create_case_item(case_subject(**case), queue="adjusters")
    env.service.claim(ANNOTATOR, KEY, record.cycle_id)
    return record


def _events(env, cycle_id) -> list[str]:
    return [h.event for h in env.store.list_history(KEY, cycle_id)]


def _object_key(cycle_id: str) -> tuple[str, str]:
    return ("out", f"cases/{CASE_ID}/{STEP_ID}/review/result-{cycle_id}.json")


def _sweep(env, *, minutes: int = 11):
    later = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    return ReviewSweeper(
        env.store,
        sfn_client=_Tripwire("sfn"),
        lambda_client=_Tripwire("lambda"),
        tracker_function_name="tracker",
        state_machine_arn="arn:aws:states:us-east-1:123456789012:stateMachine:sm",
        finalize_sender=env.wires["finalize_sender"],
        document_service=env.wires["document_service"],
        directory=env.service.directory,
        notifier=env.notifier,
        s3=env.bucket,
        output_bucket="out",
        clock=lambda: later,
        metrics=lambda *a, **k: None,
    ).run(deadline_ms=int(later.timestamp() * 1000) + 10 * 60_000)


class TestSubmit:
    def test_it_saves_the_result_publishes_it_and_ends_the_item(self, env):
        record = _claimed(env)

        view = env.service.complete(
            ANNOTATOR, KEY, record.cycle_id, answers=ANSWERS, channel="web_ui"
        )

        assert view.state == "COMPLETE"
        stored = env.store.get_item(KEY)
        assert (stored.state, stored.disposition, stored.result_outcome) == (
            "COMPLETE",
            "complete",
            "complete",
        )
        assert stored.sweep_at_ms is None and stored.finalized_at
        assert (stored.finalize_token, stored.restart_step) == (None, None)
        result = env.store.get_result(KEY, record.cycle_id)
        assert (result["outcome"], result["content"], result["answers"]) == (
            "complete",
            [],
            ANSWERS,
        )
        assert env.bucket.objects == {
            _object_key(record.cycle_id): {
                "correlation_id": "tk-example",
                "case": {
                    "case_id": CASE_ID,
                    "workflow_id": "claim-review",
                    "workflow_revision": 3,
                    "step_id": STEP_ID,
                    "seq": 7,
                },
                "item": {"key": KEY, "cycle_id": record.cycle_id},
                "outcome": "complete",
                "reason": None,
                "queue": "adjusters",
                "questionnaire": {"id": "adjusters", "version": 1},
                "submitted_by": {"user": ANN, "kind": "person", "via": "web_ui"},
                "submitted_at": result["submitted_at"],
                "answers": ANSWERS,
                "labels": result["labels"],
                "drafts": {},
            }
        }
        assert _events(env, record.cycle_id) == ["created", "claimed", "completed"]
        assert env.store.counter(ANN) == 0
        assert _used(env) == []

    def test_its_required_answers_are_enforced(self, env):
        record = _claimed(env)

        with pytest.raises(ReviewValidationError) as exc:
            env.service.complete(ANNOTATOR, KEY, record.cycle_id, answers={})

        assert exc.value.code == "ANSWERS_INVALID"
        assert env.store.get_item(KEY).state == "CLAIMED"
        assert env.bucket.objects == {}

    def test_a_failed_put_stays_finalizing_until_the_sweeper_publishes(self, env):
        record = _claimed(env)
        env.bucket.failures = 2

        view = env.service.complete(ANNOTATOR, KEY, record.cycle_id, answers=ANSWERS)

        assert view.state == "FINALIZING"
        assert env.store.get_result(KEY, record.cycle_id)["answers"] == ANSWERS
        assert env.bucket.objects == {}
        due = env.store.get_item(KEY).sweep_at_ms
        # The first sweep's put fails too: the item waits for the next one.
        assert _sweep(env).finalize_resent == 0
        retried = env.store.get_item(KEY)
        assert (retried.state, retried.sweep_at_ms > due) == ("FINALIZING", True)

        report = _sweep(env, minutes=22)

        assert report.finalize_resent == 1
        assert env.store.get_item(KEY).state == "COMPLETE"
        published = env.bucket.objects[_object_key(record.cycle_id)]
        assert (published["outcome"], published["answers"]) == ("complete", ANSWERS)
        assert _used(env) == []


class TestOtherEndings:
    def test_reject_publishes_rejected_with_its_reason(self, env):
        record = _claimed(env)
        reason = DEFAULT_REJECT_REASONS[0]

        view = env.service.reject(ANNOTATOR, KEY, record.cycle_id, reason, answers={})

        assert view.state == "REJECTED"
        published = env.bucket.objects[_object_key(record.cycle_id)]
        # Required answers are not enforced on a Reject.
        assert (published["outcome"], published["reason"], published["answers"]) == (
            "rejected",
            {"key": reason, "label": reason},
            {"covered": None},
        )
        assert _events(env, record.cycle_id)[-1] == "rejected"
        assert _used(env) == []

    def test_release_reopens_it_and_publishes_nothing(self, env):
        record = _claimed(env)
        env.service.save_answers(ANNOTATOR, KEY, record.cycle_id, ANSWERS, None)

        env.service.release(ANNOTATOR, KEY, record.cycle_id, DEFAULT_RELEASE_REASONS[0])

        assert env.store.get_item(KEY).state == "OPEN"
        assert env.store.get_answers(KEY, record.cycle_id)["answers"] == ANSWERS
        assert env.bucket.objects == {}
        assert _used(env) == []


class TestMoveAndReroute:
    def _answered(self, env):
        record = _claimed(env)
        env.service.save_answers(ANNOTATOR, KEY, record.cycle_id, ANSWERS, None)
        return record

    def _asks_its_first_questions(self, env, record):
        env.service.claim(ANNOTATOR, KEY, record.cycle_id)
        detail = env.service.get_item_detail(ANNOTATOR, KEY)
        asked = json.loads(detail.questionnaire)
        assert (asked["id"], asked["version"]) == ("adjusters", 1)
        assert json.loads(detail.answers) == ANSWERS
        env.service.complete(ANNOTATOR, KEY, record.cycle_id)
        published = env.bucket.objects[_object_key(record.cycle_id)]
        assert published["questionnaire"] == {"id": "adjusters", "version": 1}
        assert (published["queue"], published["answers"]) == (
            env.store.get_item(KEY).queue,
            ANSWERS,
        )

    def test_a_move_keeps_its_questions_and_answers(self, env):
        record = self._answered(env)

        env.service.move(ADMIN, KEY, record.cycle_id, "seniors")

        moved = env.store.get_item(KEY)
        assert (moved.state, moved.queue, moved.questionnaire_queue) == (
            "OPEN",
            "seniors",
            "adjusters",
        )
        assert moved.questionnaire_version == 1
        assert env.store.counter(ANN) == 0
        # A second move keeps the questions of the queue it was first put in.
        env.service.move(ADMIN, KEY, record.cycle_id, DEFAULT_QUEUE_ID)
        assert env.store.get_item(KEY).questionnaire_queue == "adjusters"
        self._asks_its_first_questions(env, record)
        assert _used(env) == []

    def test_a_reroute_moves_it_to_its_target_with_its_questions_and_answers(self, env):
        record = self._answered(env)

        view = env.service.complete(
            ANNOTATOR, KEY, record.cycle_id, review_result="rerouted", reason="senior"
        )

        assert (view.state, view.queue) == ("OPEN", "seniors")
        moved = env.store.get_item(KEY)
        latest = moved.recorded_results[-1]
        assert (latest.review_result, latest.review_reason, latest.review_target) == (
            "rerouted",
            "senior",
            "seniors",
        )
        assert _events(env, record.cycle_id)[-1] == "rerouted"
        assert env.bucket.objects == {}
        assert env.store.counter(ANN) == 0
        self._asks_its_first_questions(env, record)
        assert _used(env) == []

    def test_a_reroute_needs_a_queue_for_its_target_and_the_saved_answers(self, env):
        record = self._answered(env)
        before = env.store.get_item(KEY)

        with pytest.raises(ReviewValidationError) as not_a_queue:
            env.service.complete(
                ANNOTATOR,
                KEY,
                record.cycle_id,
                review_result="rerouted",
                reason="fraud",
            )
        with pytest.raises(ReviewValidationError) as with_answers:
            env.service.complete(
                ANNOTATOR,
                KEY,
                record.cycle_id,
                review_result="rerouted",
                reason="senior",
                answers=ANSWERS,
            )

        assert (not_a_queue.value.code, with_answers.value.code) == (
            "UNKNOWN_QUEUE",
            "BAD_ARGUMENT",
        )
        assert env.store.get_item(KEY) == before

    def test_a_reroute_is_refused_once_the_claim_has_expired(self, env):
        record = self._answered(env)
        held = env.store.get_item(KEY)
        env.store.transition(
            KEY, expected_version=held.version, set_={"LeaseExpiresAtMs": 1}
        )
        before = env.store.get_item(KEY)

        with pytest.raises(ReviewConflict) as exc:
            env.service.complete(
                ANNOTATOR,
                KEY,
                record.cycle_id,
                review_result="rerouted",
                reason="senior",
            )

        assert exc.value.code == "LEASE_EXPIRED"
        assert env.store.get_item(KEY) == before

    def test_deleting_its_queue_moves_it_to_default_with_its_questions(self, env):
        record = self._answered(env)
        env.service.release(ANNOTATOR, KEY, record.cycle_id, DEFAULT_RELEASE_REASONS[0])

        assert env.service.delete_queue(ADMIN, "adjusters") == 1

        moved = env.store.get_item(KEY)
        assert (moved.queue, moved.questionnaire_queue) == (
            DEFAULT_QUEUE_ID,
            "adjusters",
        )
        self._asks_its_first_questions(env, record)
        assert _used(env) == []


class TestExpiry:
    def test_expiry_withdraws_it_and_frees_its_claim(self, env):
        record = _claimed(env)

        assert env.cases.expire_case_item(KEY, record.cycle_id) is True

        expired = env.store.get_item(KEY)
        assert (expired.state, expired.withdrawn_reason, expired.owner_key) == (
            "WITHDRAWN",
            "expired",
            None,
        )
        assert env.store.counter(ANN) == 0
        (last,) = env.store.list_history(KEY, record.cycle_id)[-1:]
        assert (last.event, last.details) == ("withdrawn", {"reason": "expired"})
        with pytest.raises(ReviewConflict) as exc:
            env.service.complete(ANNOTATOR, KEY, record.cycle_id, answers=ANSWERS)
        assert exc.value.code == "INVALID_STATE"
        assert env.bucket.objects == {}
        assert _used(env) == []

    def test_expiry_leaves_another_cycle_and_an_item_that_is_finishing(self, env):
        record = _claimed(env)
        assert env.cases.expire_case_item(KEY, "9" * 21) is False
        env.bucket.failures = 1
        env.service.complete(ANNOTATOR, KEY, record.cycle_id, answers=ANSWERS)

        assert env.cases.expire_case_item(KEY, record.cycle_id) is False

        assert env.store.get_item(KEY).state == "FINALIZING"

    def test_expiry_takes_only_a_case_items_key(self, env):
        with pytest.raises(ReviewValidationError) as exc:
            env.cases.expire_case_item("intake/form.pdf", "0" * 21)

        assert exc.value.code == "BAD_ARGUMENT"

    def test_no_ending_is_taken_after_the_steps_timeout(self, env):
        record = _claimed(env, timeout_at="2026-01-01T00:00:00Z")
        before = env.store.get_item(KEY)

        for end in (
            lambda: env.service.complete(
                ANNOTATOR, KEY, record.cycle_id, answers=ANSWERS
            ),
            lambda: env.service.reject(
                ANNOTATOR, KEY, record.cycle_id, DEFAULT_REJECT_REASONS[0]
            ),
        ):
            with pytest.raises(ReviewConflict) as exc:
                end()
            assert exc.value.code == "CASE_TIMED_OUT"

        assert env.store.get_item(KEY) == before
        assert env.bucket.objects == {}


def _puts(function) -> list:
    """The resources a function's policies let it put objects to."""
    return [
        statement["Resource"]
        for policy in function["Properties"]["Policies"]
        for statement in policy.get("Statement", [])
        if "s3:PutObject" in statement.get("Action", [])
    ]


class TestTheGrants:
    def test_the_resolver_and_the_sweeper_may_publish_a_case_result(self):
        # Submit and Reject publish from the API resolver; the sweeper again.
        main = load_cfn_yaml(REPO_ROOT / "template.yaml")["Resources"]
        assert {"!Sub": "${OutputBucket.Arn}/cases/*/review/result-*.json"} in _puts(
            main["ReviewQueueSweeperFunction"]
        )
        nested = load_cfn_yaml(REPO_ROOT / "nested/api-resolvers/template.yaml")
        resolver = nested["Resources"]["ReviewQueuesResolverFunction"]
        assert {
            "!Sub": "arn:${AWS::Partition}:s3:::${OutputBucketName}/*/review/*"
        } in _puts(resolver)
