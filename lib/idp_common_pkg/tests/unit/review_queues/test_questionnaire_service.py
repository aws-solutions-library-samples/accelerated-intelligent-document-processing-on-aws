# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Queue questionnaires through the service, on moto (issue #1980).

Covers what the service enforces rather than the screen: versions saved and kept,
an item fixed to the version current when it was queued, View only refusing
corrections and regrouping, results checked and saved once with the item, only the
item's holder answering and only as a signed-in person, and a queue with no
questionnaire behaving exactly as before.
"""

import json
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from idp_common.review_queues import keys
from idp_common.review_queues.api_models import CreateQueueArgs, UpdateQueueArgs
from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.exceptions import (
    ReviewAccessDenied,
    ReviewConflict,
    ReviewValidationError,
)
from idp_common.review_queues.models import (
    CallerContext,
    ReviewItemRecord,
    presentation,
)
from idp_common.review_queues.queue_defs import QueueDefinition
from idp_common.review_queues.regrouping import regroup_refusal
from idp_common.review_queues.service import ReviewQueueService
from idp_common.review_queues.store import ReviewStore, item_to_dynamo

ANN = "ann@example.com"
CYCLE = "0" * 21


def _caller(email, group, *, admin=False):
    return CallerContext(
        reviewer_key=email,
        email=email,
        groups=frozenset({group}),
        is_admin=admin,
    )


ANNOTATOR = _caller(ANN, "Annotator")
ADMIN = _caller("admin@example.com", "Admin", admin=True)
#: What a direct Lambda invoke (the SDK, the CLI) runs as in the resolver.
DIRECT_INVOKE = CallerContext(
    reviewer_key="iam:direct-invoke",
    email="",
    groups=frozenset({"Admin"}),
    is_admin=True,
)

APPROVAL = {
    "questions": [
        {
            "key": "approve_change",
            "label": "Approve this name change?",
            "type": "yes_no",
            "required": True,
        },
        {
            "key": "decline_reason",
            "label": "Why not?",
            "type": "choice",
            "required": True,
            "choices": [
                {"key": "name_mismatch", "label": "Name doesn't match the account"},
                {"key": "other", "label": "Other"},
            ],
            "show_when": {
                "question": "approve_change",
                "operator": "is",
                "values": [False],
            },
        },
        {"key": "customer_note", "label": "Note", "type": "text", "multiline": True},
        {"key": "evidence_ref", "label": "Evidence", "type": "text"},
    ]
}


class _S3(MagicMock):
    """Answers S3 versions by key; records nothing else of interest."""

    def object_version(self, bucket, key):
        return f"v-{bucket}-{key}"


def _document(key):
    return SimpleNamespace(
        input_key=key,
        input_bucket="input",
        status="HITL_IN_PROGRESS",
        sections=[
            SimpleNamespace(
                section_id="1",
                classification="W2",
                extraction_result_uri=f"s3://output/{key}/sections/1/result.json",
                page_ids=["1"],
            )
        ],
    )


@pytest.fixture
def directory(review_table, monkeypatch):
    monkeypatch.setenv("HITL_TABLE_NAME", review_table)
    d = QueueDirectory()
    d.invalidate()
    return d


@pytest.fixture
def service(directory, review_table):
    return ReviewQueueService(
        ReviewStore(review_table),
        directory,
        notifier=MagicMock(),
        s3=_S3(),
        document_loader=_document,
        output_bucket="output",
    )


def _create(service, queue_id="cc", **fields):
    args = CreateQueueArgs(id=queue_id, eligible_annotators=[ANN], **fields)
    return service.create_queue(ADMIN, args)


def _update(service, queue_id="cc", **fields):
    current = service.directory.queue_defs.read_current(queue_id)
    return service.update_queue(
        ADMIN,
        UpdateQueueArgs(
            id=queue_id,
            eligible_annotators=[ANN],
            version=current.version,
            **fields,
        ),
    )


_clock = [int(time.time() * 1000)]


def _queue_item(service, doc_key, queue_id="cc"):
    """An OPEN item placed as routing places one: fixed to the queue as it is now."""
    _clock[0] += 1000
    definition = service.directory.queue_defs.read_current(queue_id)
    record = ReviewItemRecord(
        doc_key=doc_key,
        cycle_id=CYCLE,
        profile="default",
        queue=queue_id,
        state="OPEN",
        enqueued_at="2026-12-01T00:00:00.000Z",
        enqueued_at_ms=_clock[0],
        sections=["1"],
        version=1,
        expires_after=int(time.time()) + 86_400,
        **presentation(definition),
    )
    service.store.client.put_item(item_to_dynamo(record))
    service.directory.invalidate()
    return record


def _claimed(service, doc_key, queue_id="cc", caller=ANNOTATOR):
    _queue_item(service, doc_key, queue_id)
    service.claim(caller, doc_key, CYCLE)


def _result_row(service, doc_key):
    return service.store.client.get_item(keys.result_key(doc_key, CYCLE))


@pytest.mark.unit
class TestVersions:
    def test_each_saved_change_makes_a_new_version_and_keeps_the_old(self, service):
        created = _create(service, questionnaire=json.dumps(APPROVAL))
        assert created.questionnaire.version == 1
        changed = {"questions": APPROVAL["questions"][:1]}
        assert _update(service, questionnaire=changed).questionnaire.version == 2
        defs = service.directory.queue_defs
        assert len(defs.get_questionnaire("cc", 1).questions) == 4
        assert len(defs.get_questionnaire("cc", 2).questions) == 1

    def test_saving_the_same_questions_makes_no_new_version(self, service):
        _create(service, questionnaire=APPROVAL)
        assert _update(service, questionnaire=APPROVAL).questionnaire.version == 1

    def test_an_update_that_leaves_it_out_keeps_it(self, service):
        _create(service, questionnaire=APPROVAL, extracted_data="view_only")
        kept = _update(service, name="Renamed")
        assert kept.questionnaire.version == 1
        assert kept.extracted_data == "view_only"

    def test_a_queue_recreated_under_a_deleted_id_continues_the_numbering(
        self, service
    ):
        _create(service, questionnaire=APPROVAL)
        _update(service, questionnaire={"questions": APPROVAL["questions"][:1]})
        service.delete_queue(ADMIN, "cc")
        again = _create(service, questionnaire=APPROVAL)
        assert again.questionnaire.version == 3
        # Every version is still readable.
        assert service.get_questionnaire_version(ADMIN, "cc", 1).version == 1

    def test_an_item_keeps_the_version_it_was_queued_with(self, service):
        _create(service, questionnaire=APPROVAL)
        _queue_item(service, "early.pdf")
        _update(service, questionnaire={"questions": APPROVAL["questions"][:1]})
        _queue_item(service, "late.pdf")
        early = json.loads(service.get_item_detail(ADMIN, "early.pdf").questionnaire)
        late = json.loads(service.get_item_detail(ADMIN, "late.pdf").questionnaire)
        assert (early["version"], len(early["questions"])) == (1, 4)
        assert (late["version"], len(late["questions"])) == (2, 1)

    def test_only_admins_edit_questionnaires(self, service):
        with pytest.raises(ReviewAccessDenied):
            service.create_queue(
                ANNOTATOR, CreateQueueArgs(id="cc", questionnaire=APPROVAL)
            )

    def test_an_invalid_questionnaire_is_refused_naming_the_problem(self, service):
        with pytest.raises(ReviewValidationError) as exc:
            _create(service, questionnaire={"questions": [{"label": "x", "type": "?"}]})
        assert exc.value.code == "BAD_QUESTIONNAIRE"


@pytest.mark.unit
class TestChecklistMigration:
    def test_the_checklist_becomes_questions_the_first_time_it_is_edited(self, service):
        _create(service, checklist=["Check the name", "Check the date"])
        # Until then it works through the API as it always did.
        assert service.directory.queue_defs.read_current("cc").checklist == [
            "Check the name",
            "Check the date",
        ]
        edited = _update(service, questionnaire=APPROVAL)
        assert [q.key for q in edited.questionnaire.questions][:2] == [
            "check_1",
            "check_2",
        ]
        assert edited.questionnaire.questions[0].required is False
        assert edited.checklist == []

    def test_a_checklist_is_refused_once_a_questionnaire_replaced_it(self, service):
        _create(service, questionnaire=APPROVAL)
        with pytest.raises(ReviewValidationError, match="replaces its checklist"):
            _update(service, checklist=["Check the name"])

    def test_a_queue_with_neither_saves_no_version(self, service):
        assert _create(service, questionnaire={"questions": []}).questionnaire is None


@pytest.mark.unit
class TestWhatTheItemShows:
    def test_view_only_refuses_a_correction(self, service):
        _create(service, extracted_data="view_only")
        _claimed(service, "a.pdf")
        with pytest.raises(ReviewValidationError) as exc:
            service.save_draft(ANNOTATOR, "a.pdf", CYCLE, "1", {"x": 1}, None)
        assert exc.value.code == "CORRECTIONS_NOT_ALLOWED"

    def test_hidden_refuses_a_regroup(self, service):
        _create(service, extracted_data="hidden")
        _claimed(service, "a.pdf")
        assert regroup_refusal(service.store, "a.pdf", ANN).startswith(
            "CORRECTIONS_NOT_ALLOWED"
        )

    def test_edit_still_allows_both(self, service):
        _create(service)
        _claimed(service, "a.pdf")
        service.save_draft(ANNOTATOR, "a.pdf", CYCLE, "1", {"x": 1}, None)
        assert regroup_refusal(service.store, "a.pdf", ANN) is None

    def test_the_item_reports_its_settings(self, service):
        _create(service, extracted_data="view_only", document_pages="not_shown")
        _queue_item(service, "a.pdf")
        detail = service.get_item_detail(ADMIN, "a.pdf")
        assert (detail.extracted_data, detail.document_pages) == (
            "view_only",
            "not_shown",
        )


@pytest.mark.unit
class TestSubmitting:
    def test_a_missing_required_answer_is_refused(self, service):
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        with pytest.raises(ReviewValidationError) as exc:
            service.complete(
                ANNOTATOR, "a.pdf", CYCLE, answers={"approve_change": False}
            )
        assert exc.value.code == "ANSWERS_INVALID"
        assert "decline_reason" in str(exc.value)
        assert service.store.get_item("a.pdf").state == "CLAIMED"
        assert _result_row(service, "a.pdf") is None

    def test_a_submitted_result_has_the_published_shape(self, service):
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        service.complete(
            ANNOTATOR,
            "a.pdf",
            CYCLE,
            answers={
                "approve_change": False,
                "decline_reason": "name_mismatch",
                "customer_note": "The surname differs",
            },
            channel="web_ui",
        )
        result = service.get_result(ADMIN, "a.pdf", CYCLE)
        assert result == {
            "queue": "cc",
            "cycle_id": CYCLE,
            "content": [
                {
                    "type": "document",
                    "key": "a.pdf",
                    "version": "v-input-a.pdf",
                    "sections": [
                        {
                            "id": "1",
                            "data_version": "v-output-a.pdf/sections/1/result.json",
                        }
                    ],
                }
            ],
            "questionnaire": {"id": "cc", "version": 1},
            "outcome": "complete",
            "submitted_by": {"user": ANN, "kind": "person", "via": "web_ui"},
            "submitted_at": result["submitted_at"],
            "answers": {
                "approve_change": False,
                "decline_reason": "name_mismatch",
                "customer_note": "The surname differs",
                "evidence_ref": None,
            },
            "labels": {"decline_reason": "Name doesn't match the account"},
        }
        item = service.store.get_item("a.pdf")
        assert (item.state, item.result_outcome) == ("FINALIZING", "complete")

    def test_the_channel_defaults_to_api_and_is_limited(self, service):
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        with pytest.raises(ReviewValidationError):
            service.complete(
                ANNOTATOR,
                "a.pdf",
                CYCLE,
                answers={"approve_change": True},
                channel="sdk",
            )
        service.complete(ANNOTATOR, "a.pdf", CYCLE, answers={"approve_change": True})
        assert service.get_result(ADMIN, "a.pdf", CYCLE)["submitted_by"]["via"] == "api"

    def test_saved_answers_are_submitted_when_none_are_sent(self, service):
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        draft = service.save_answers(
            ANNOTATOR,
            "a.pdf",
            CYCLE,
            {"approve_change": True, "decline_reason": "other"},
            None,
        )
        # The hidden answer is cleared as it is saved.
        assert json.loads(draft.answers)["decline_reason"] is None
        detail = service.get_item_detail(ANNOTATOR, "a.pdf")
        assert detail.answers_revision == 1
        service.complete(ANNOTATOR, "a.pdf", CYCLE)
        assert (
            service.get_result(ADMIN, "a.pdf", CYCLE)["answers"]["approve_change"]
            is True
        )

    def test_a_stale_answers_revision_is_refused(self, service):
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        service.save_answers(ANNOTATOR, "a.pdf", CYCLE, {}, None)
        with pytest.raises(ReviewConflict):
            service.save_answers(ANNOTATOR, "a.pdf", CYCLE, {}, 0)

    def test_saving_answers_is_recorded_without_the_values(self, service):
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        service.save_answers(
            ANNOTATOR, "a.pdf", CYCLE, {"customer_note": "secret-text"}, None
        )
        service.save_answers(
            ANNOTATOR, "a.pdf", CYCLE, {"customer_note": "more-text"}, 1
        )
        history = service.store.list_history("a.pdf", CYCLE)
        saved = [h for h in history if h.event == "answers_saved"]
        assert len(saved) == 1  # once per claim
        assert saved[0].actor == ANN
        assert "secret-text" not in json.dumps([h.details for h in history])

    def test_reject_records_the_answers_without_enforcing_required(self, service):
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        service.reject(
            ANNOTATOR,
            "a.pdf",
            CYCLE,
            "Other (see note)",
            answers={"customer_note": "Not this customer"},
        )
        result = service.get_result(ADMIN, "a.pdf", CYCLE)
        assert result["outcome"] == "rejected"
        assert result["answers"]["customer_note"] == "Not this customer"
        assert result["answers"]["approve_change"] is None

    def test_a_result_is_written_once(self, service):
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        service.complete(ANNOTATOR, "a.pdf", CYCLE, answers={"approve_change": True})
        with pytest.raises(ReviewConflict):
            service.complete(
                ANNOTATOR, "a.pdf", CYCLE, answers={"approve_change": False}
            )
        assert (
            service.get_result(ADMIN, "a.pdf", CYCLE)["answers"]["approve_change"]
            is True
        )

    def test_a_result_over_sixteen_kilobytes_is_refused(self, service):
        long_text = {
            "questions": [
                {"key": f"t{i}", "label": "T", "type": "text"} for i in range(10)
            ]
        }
        _create(service, questionnaire=long_text)
        _claimed(service, "a.pdf")
        with pytest.raises(ReviewValidationError) as exc:
            service.complete(
                ANNOTATOR,
                "a.pdf",
                CYCLE,
                answers={f"t{i}": "x" * 2000 for i in range(10)},
            )
        assert exc.value.code == "RESULT_TOO_LARGE"

    def test_hidden_extracted_data_lists_no_sections(self, service):
        _create(service, questionnaire=APPROVAL, extracted_data="hidden")
        _claimed(service, "a.pdf")
        service.complete(ANNOTATOR, "a.pdf", CYCLE, answers={"approve_change": True})
        content = service.get_result(ADMIN, "a.pdf", CYCLE)["content"]
        assert content[0]["sections"] == []


@pytest.mark.unit
class TestWhoAnswers:
    def test_an_admin_who_does_not_hold_the_item_cannot_answer(self, service):
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        with pytest.raises(ReviewAccessDenied) as exc:
            service.complete(ADMIN, "a.pdf", CYCLE, answers={"approve_change": True})
        assert exc.value.code == "NOT_LEASE_HOLDER"

    def test_a_service_identity_is_refused(self, service):
        _create(service, questionnaire=APPROVAL)
        # Even holding the item, a caller with no user behind it is refused.
        _queue_item(service, "a.pdf")
        service.claim(DIRECT_INVOKE, "a.pdf", CYCLE)
        for call in (
            lambda: service.save_answers(DIRECT_INVOKE, "a.pdf", CYCLE, {}, None),
            lambda: service.complete(
                DIRECT_INVOKE, "a.pdf", CYCLE, answers={"approve_change": True}
            ),
            lambda: service.reject(DIRECT_INVOKE, "a.pdf", CYCLE, "Other (see note)"),
        ):
            with pytest.raises(ReviewAccessDenied) as exc:
                call()
            assert exc.value.code == "PERSON_REQUIRED"
        assert _result_row(service, "a.pdf") is None

    def test_results_are_read_by_admins(self, service):
        with pytest.raises(ReviewAccessDenied):
            service.get_result(ANNOTATOR, "a.pdf", CYCLE)


@pytest.mark.unit
class TestNoQuestionnaire:
    def test_complete_saves_no_result_and_refuses_answers(self, service):
        _create(service)
        _claimed(service, "a.pdf")
        with pytest.raises(ReviewValidationError):
            service.complete(ANNOTATOR, "a.pdf", CYCLE, answers={"x": True})
        service.complete(ANNOTATOR, "a.pdf", CYCLE)
        item = service.store.get_item("a.pdf")
        assert (item.state, item.result_outcome) == ("FINALIZING", None)
        assert _result_row(service, "a.pdf") is None

    def test_an_admin_still_completes_a_held_item_as_before(self, service):
        _create(service)
        _claimed(service, "a.pdf")
        service.complete(ADMIN, "a.pdf", CYCLE)
        assert service.store.get_item("a.pdf").state == "FINALIZING"

    def test_the_item_reads_as_today(self, service):
        _create(service, checklist=["Check the name"])
        _queue_item(service, "a.pdf")
        detail = service.get_item_detail(ADMIN, "a.pdf")
        assert detail.questionnaire is None
        assert (detail.extracted_data, detail.document_pages) == ("edit", "shown")
        assert detail.checklist == ["Check the name"]

    def test_an_item_written_without_the_new_fields_reads_as_edit(self, service):
        # As a release that predates questionnaires writes it, or rewrites it.
        _create(service, questionnaire=APPROVAL, extracted_data="view_only")
        record = _queue_item(service, "a.pdf")
        raw = item_to_dynamo(record)
        for name in ("QuestionnaireVersion", "ExtractedData", "DocumentPages"):
            raw.pop(name, None)
        service.store.client.put_item(raw)
        service.claim(ANNOTATOR, "a.pdf", CYCLE)
        service.save_draft(ANNOTATOR, "a.pdf", CYCLE, "1", {"x": 1}, None)
        service.complete(ANNOTATOR, "a.pdf", CYCLE)
        assert _result_row(service, "a.pdf") is None


@pytest.mark.unit
class TestMove:
    def test_a_moved_item_answers_the_target_queue_and_drops_its_answers(self, service):
        _create(service, questionnaire=APPROVAL)
        _create(service, "plain", extracted_data="view_only")
        _claimed(service, "a.pdf")
        service.save_answers(ANNOTATOR, "a.pdf", CYCLE, {"approve_change": True}, None)
        service.move(ADMIN, "a.pdf", CYCLE, "plain")
        item = service.store.get_item("a.pdf")
        assert (item.queue, item.questionnaire_version, item.extracted_data) == (
            "plain",
            None,
            "view_only",
        )
        assert service.store.get_answers("a.pdf", CYCLE) is None


def test_presentation_of_a_queue_with_no_questions_names_no_version():
    empty = QueueDefinition(id="q")
    assert presentation(empty) == {
        "questionnaire_version": None,
        "extracted_data": "edit",
        "document_pages": "shown",
    }
