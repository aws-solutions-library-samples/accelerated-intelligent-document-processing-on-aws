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

    def test_answers_over_sixteen_kilobytes_are_refused(self, service):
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
        assert exc.value.code == "ANSWERS_TOO_LARGE"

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


# ------------------------------------------------- guards that must each fail alone


@pytest.mark.unit
class TestGuards:
    def test_a_result_row_is_never_replaced(self, service):
        """The conditional write itself, not only the item's state."""
        put = service.store.result_txn_item(
            "a.pdf",
            CYCLE,
            result_json="{}",
            queue="cc",
            outcome="complete",
            submitted_at="t",
            expires_after=None,
        )
        service.store.client.transact_write_items([put])
        with pytest.raises(Exception, match="ConditionalCheckFailed|cancel"):
            service.store.client.transact_write_items([put])

    def test_a_move_between_the_two_reads_refuses_the_submit(self, service):
        _create(service, questionnaire=APPROVAL)
        _create(service, "plain")
        _claimed(service, "a.pdf")
        stale = service.store.get_item("a.pdf")
        service.move(ADMIN, "a.pdf", CYCLE, "plain")
        service.claim(ANNOTATOR, "a.pdf", CYCLE)
        first = [True]
        real = service._load

        def load(key):
            if first[0]:
                first[0] = False
                return stale
            return real(key)

        service._load = load
        with pytest.raises(ReviewConflict):
            service.complete(
                ANNOTATOR, "a.pdf", CYCLE, answers={"approve_change": True}
            )
        assert _result_row(service, "a.pdf") is None
        assert service.store.get_item("a.pdf").state == "CLAIMED"

    def test_a_draft_saved_in_an_edit_queue_is_not_applied_after_a_move_to_view_only(
        self, service
    ):
        _create(service)
        _create(service, "readonly", extracted_data="view_only")
        _claimed(service, "a.pdf")
        service.save_draft(ANNOTATOR, "a.pdf", CYCLE, "1", {"x": 1}, None)
        service.move(ADMIN, "a.pdf", CYCLE, "readonly")
        service.claim(ANNOTATOR, "a.pdf", CYCLE)
        service.complete(ANNOTATOR, "a.pdf", CYCLE)
        assert service.store.list_drafts("a.pdf", CYCLE) == []

    def test_two_saves_cannot_take_one_version(self, service):
        _create(service, questionnaire=APPROVAL)
        defs = service.directory.queue_defs
        # Another save took version 2 after this one read the numbering.
        other = defs.read_current("cc")
        defs.put(
            other.model_copy(
                update={
                    "questionnaire": other.questionnaire.model_copy(
                        update={"version": 2}
                    )
                }
            ),
            create=False,
            expected_version=other.version,
            new_questionnaire=True,
        )
        defs.latest_questionnaire_version = lambda queue_id: 1
        defs.list_questionnaires = lambda queue_id: []
        stale = defs.read_current("cc").model_copy(
            update={"questionnaire": other.questionnaire}
        )
        defs.read_current = lambda queue_id: stale
        defs.get = lambda queue_id: stale
        with pytest.raises(ReviewConflict) as exc:
            service.update_queue(
                ADMIN,
                UpdateQueueArgs(
                    id="cc",
                    eligible_annotators=[ANN],
                    version=stale.version,
                    questionnaire={"questions": APPROVAL["questions"][:1]},
                ),
            )
        assert exc.value.code == "QUEUE_CHANGED"

    def test_an_item_whose_version_row_is_gone_is_refused_not_completed(self, service):
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        service.store.client.delete_item(keys.questionnaire_key("cc", 1))
        service.directory.queue_defs._versions.clear()
        with pytest.raises(ReviewValidationError) as exc:
            service.complete(ANNOTATOR, "a.pdf", CYCLE)
        assert exc.value.code == "QUESTIONNAIRE_UNAVAILABLE"
        assert service.store.get_item("a.pdf").state == "CLAIMED"

    def test_a_concurrent_answer_save_is_refused_as_stale(self, service):
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        service.save_answers(ANNOTATOR, "a.pdf", CYCLE, {}, None)
        # This save read revision 0 (none), but revision 1 was written meanwhile.
        service.store.get_answers = lambda key, cycle: None
        with pytest.raises(ReviewConflict) as exc:
            service.save_answers(ANNOTATOR, "a.pdf", CYCLE, {}, None)
        assert exc.value.code == "STALE_ANSWERS"

    def test_an_autosave_between_reading_the_draft_and_submitting_cancels(
        self, service
    ):
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        service.save_answers(ANNOTATOR, "a.pdf", CYCLE, {"approve_change": True}, None)
        old = service.store.get_answers("a.pdf", CYCLE)
        service.save_answers(ANNOTATOR, "a.pdf", CYCLE, {"approve_change": False}, 1)
        service.store.get_answers = lambda key, cycle: old
        with pytest.raises(ReviewConflict):
            service.complete(ANNOTATOR, "a.pdf", CYCLE)
        assert _result_row(service, "a.pdf") is None

    def test_a_caller_with_no_email_is_refused(self, service):
        nobody = CallerContext(
            reviewer_key="client-credentials-app",
            email="",
            groups=frozenset({"Annotator"}),
        )
        _create(service, questionnaire=APPROVAL)
        _queue_item(service, "a.pdf")
        record = service.store.get_item("a.pdf")
        with pytest.raises(ReviewAccessDenied) as exc:
            service._require_person(nobody)
        assert exc.value.code == "PERSON_REQUIRED"
        assert record.state == "OPEN"

    def test_answer_values_are_never_logged(self, service, caplog):
        # This package's own logging (botocore's DEBUG dump of a request body is
        # not something the service writes).
        caplog.set_level("DEBUG", logger="idp_common")
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        secret = "the-customer-said-ZX81"
        service.save_answers(ANNOTATOR, "a.pdf", CYCLE, {"customer_note": secret}, None)
        with pytest.raises(ReviewValidationError):
            service.complete(
                ANNOTATOR, "a.pdf", CYCLE, answers={"customer_note": secret}
            )
        service.complete(
            ANNOTATOR,
            "a.pdf",
            CYCLE,
            answers={"approve_change": True, "customer_note": secret},
        )
        ours = [r for r in caplog.records if r.name.startswith("idp_common")]
        assert ours, "the probe captured nothing"
        assert not any(secret in r.getMessage() for r in ours)


@pytest.mark.unit
class TestSkipAllReviews:
    def test_a_reviewer_cannot_skip_past_a_questionnaire(self, service):
        reviewer = _caller("rev@example.com", "Reviewer")
        _create(service, questionnaire=APPROVAL)
        _queue_item(service, "a.pdf")
        with pytest.raises(ReviewAccessDenied) as exc:
            service.skip_all_reviews(reviewer, "a.pdf", CYCLE, reason=_skip_reason())
        assert exc.value.code == "QUESTIONNAIRE_REQUIRED"
        assert service.store.get_item("a.pdf").state == "OPEN"

    def test_an_admin_can_and_no_result_is_recorded(self, service):
        _create(service, questionnaire=APPROVAL)
        _queue_item(service, "a.pdf")
        service.skip_all_reviews(ADMIN, "a.pdf", CYCLE, reason=_skip_reason())
        assert service.store.get_item("a.pdf").state == "FINALIZING"
        assert _result_row(service, "a.pdf") is None

    def test_a_queue_with_no_questionnaire_skips_as_before(self, service):
        reviewer = _caller("rev@example.com", "Reviewer")
        _create(service)
        _queue_item(service, "a.pdf")
        service.skip_all_reviews(reviewer, "a.pdf", CYCLE, reason=_skip_reason())
        assert service.store.get_item("a.pdf").state == "FINALIZING"


def _skip_reason():
    from idp_common.review_queues.statuses import SKIP_ALL_REASONS

    return SKIP_ALL_REASONS[0]


@pytest.mark.unit
class TestQuestionnaireStorage:
    def test_a_non_latin_questionnaire_within_the_limits_is_saved(self, service):
        label = "名前の変更を承認しますか" * 4
        questions = {
            "questions": [
                {
                    "key": f"q{i}",
                    "label": label,
                    "type": "choice",
                    "choices": [{"key": f"c{j}", "label": label} for j in range(10)],
                }
                for i in range(5)
            ]
        }
        saved = _create(service, questionnaire=questions)
        stored = service.directory.queue_defs.get_questionnaire("cc", 1)
        assert stored.questions[0].label == label
        assert saved.questionnaire.version == 1
        # Stored as UTF-8, not six-byte escapes.
        row = service.store.client.get_item(keys.questionnaire_key("cc", 1))
        assert label in row["QuestionnaireJson"]

    def test_one_too_large_to_store_is_refused_by_name(self, service):
        # Over the 64 KB stored bound, under the argument's own size bound.
        label = "名" * 60
        questions = {
            "questions": [
                {
                    "key": f"q{i}",
                    "label": label,
                    "type": "multi_choice",
                    "choices": [{"key": f"c{j}", "label": label} for j in range(20)],
                }
                for i in range(20)
            ]
        }
        with pytest.raises(ReviewValidationError) as exc:
            _create(service, questionnaire=questions)
        assert exc.value.code == "BAD_QUESTIONNAIRE"
        assert "KB" in str(exc.value)

    def test_a_saved_key_cannot_come_back_as_another_type(self, service):
        _create(service, questionnaire=APPROVAL)
        _update(service, questionnaire={"questions": APPROVAL["questions"][2:]})
        with pytest.raises(ReviewValidationError, match="keeps its meaning"):
            _update(
                service,
                questionnaire={
                    "questions": [
                        {"key": "approve_change", "label": "Note", "type": "text"}
                    ]
                },
            )

    def test_a_checklist_sent_with_the_first_questionnaire_becomes_questions(
        self, service
    ):
        created = _create(service, checklist=["Check the name"], questionnaire=APPROVAL)
        assert created.questionnaire.questions[0].key == "check_1"
        assert created.checklist == []

    def test_an_integer_bound_stays_an_integer(self, service):
        _create(
            service,
            questionnaire={
                "questions": [
                    {"key": "n", "label": "N", "type": "number", "minimum": 1}
                ]
            },
        )
        stored = service.directory.queue_defs.get_questionnaire("cc", 1)
        assert json.loads(stored.to_json())["questions"][0]["minimum"] == 1
        assert isinstance(stored.questions[0].minimum, int)


@pytest.mark.unit
class TestFreshDefinitions:
    def test_an_item_is_fixed_to_the_queue_as_stored_not_as_cached(
        self, service, review_table
    ):
        from idp_common.review_queues.queue_defs import QueueDefStore
        from idp_common.review_queues.routing import current_definition

        _create(service)
        cached = service.store.queue_defs.get("cc")  # warms this process's cache
        # Another container saves the questionnaire.
        other = QueueDefStore(lambda: service.store.client)
        stored = other.read_current("cc")
        service.update_queue(
            ADMIN,
            UpdateQueueArgs(id="cc", version=stored.version, questionnaire=APPROVAL),
        )
        service.store.queue_defs._cached = [cached]  # still the old listing
        assert service.store.queue_defs.get("cc").questionnaire is None
        fresh = current_definition(service.store, cached)
        assert presentation(fresh)["questionnaire_version"] == 1


@pytest.mark.unit
class TestRollback:
    def test_a_result_is_shown_even_when_a_rewrite_dropped_its_marker(self, service):
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        service.complete(ANNOTATOR, "a.pdf", CYCLE, answers={"approve_change": True})
        raw = service.store.client.get_item(keys.item_key("a.pdf"))
        raw.pop("ResultOutcome")
        service.store.client.put_item(raw)
        assert (
            json.loads(service.get_item_detail(ADMIN, "a.pdf").result)["outcome"]
            == "complete"
        )

    def test_a_mode_a_later_release_added_reads_as_view_only(self):
        item = QueueDefinition(id="cc").to_item()
        item["ExtractedData"] = "annotate_only"
        assert QueueDefinition.from_item(item).extracted_data == "view_only"

    def test_a_stored_version_with_settings_this_release_lacks_still_reads(self):
        from idp_common.review_queues.questionnaire import Questionnaire

        text = json.dumps(
            {
                "id": "cc",
                "version": 4,
                "added_later": True,
                "questions": [
                    {
                        "key": "a",
                        "label": "A",
                        "type": "choice",
                        "colour": "red",
                        "choices": [{"key": "x", "label": "X", "icon": "y"}],
                    }
                ],
            }
        )
        assert Questionnaire.from_json(text).questions[0].choices[0].key == "x"


@pytest.mark.unit
class TestTheFinalizeRunAppliesNoCorrectionInAViewOnlyQueue:
    """Defence in depth: Complete drops such drafts, and the run does not apply
    any that survive (a draft written by another path, say)."""

    @pytest.mark.parametrize(
        "mode,applied", [("view_only", 0), ("hidden", 0), ("edit", 1)]
    )
    def test_drafts_are_applied_only_in_edit(self, monkeypatch, mode, applied):
        from datetime import datetime, timezone

        from idp_common.review_queues import routing

        calls = []
        monkeypatch.setattr(
            routing, "apply_corrections", lambda *a, **k: calls.append(a)
        )
        item = ReviewItemRecord(
            doc_key="a.pdf",
            cycle_id=CYCLE,
            profile="default",
            queue="cc",
            state="FINALIZING",
            enqueued_at="t",
            enqueued_at_ms=1,
            disposition="complete",
            finalize_token="rvw-" + "0" * 32,
            finalize_execution_name="exec",
            extracted_data=mode,
        )
        store = MagicMock()
        store.list_drafts.return_value = ["draft"]
        routing._finalize_of(
            item,
            SimpleNamespace(input_key="a.pdf"),
            store,
            "arn:aws:states:us-east-1:111122223333:execution:sm:exec",
            apply=True,
            s3=MagicMock(),
            output_bucket="out",
            now=datetime.now(timezone.utc),
        )
        assert len(calls) == applied


@pytest.mark.unit
class TestNothingRunsWhileItWaits:
    """The run after the review point starts only when the item is submitted
    (or otherwise disposed of): claiming, saving answers or corrections, skipping
    and reassigning start nothing. The state machine half is pinned in
    patterns/unified/tests/test_review_hold_runs_nothing.py."""

    def test_only_a_disposition_starts_the_next_run(self, service):
        sender = MagicMock()
        service.finalize_sender = sender
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        service.save_answers(ANNOTATOR, "a.pdf", CYCLE, {"approve_change": True}, None)
        service.save_draft(ANNOTATOR, "a.pdf", CYCLE, "1", {"x": 1}, None)
        service.release(ANNOTATOR, "a.pdf", CYCLE, "Out of time")
        service.claim(ANNOTATOR, "a.pdf", CYCLE)
        assert sender.send.call_count == 0
        with pytest.raises(ReviewValidationError):
            service.complete(ANNOTATOR, "a.pdf", CYCLE, answers={})
        assert sender.send.call_count == 0
        service.complete(ANNOTATOR, "a.pdf", CYCLE)
        assert sender.send.call_count == 1


def _with_refs(service, refs):
    base = service.document_loader

    def load(key):
        document = base(key)
        document.review_results = list(refs)
        return document

    service.document_loader = load


@pytest.mark.unit
class TestEarlierResults:
    def test_an_item_shows_what_an_earlier_queue_answered_and_its_notes(self, service):
        earlier_cycle = "1" * 21
        _create(
            service, "check", questionnaire={"questions": APPROVAL["questions"][:1]}
        )
        _create(service, questionnaire=APPROVAL)
        # The data-check item, answered and completed with a note.
        record = ReviewItemRecord(
            doc_key="a.pdf",
            cycle_id=earlier_cycle,
            profile="default",
            queue="check",
            state="OPEN",
            enqueued_at="2026-12-01T00:00:00.000Z",
            enqueued_at_ms=1,
            sections=["1"],
            version=1,
            **presentation(service.directory.queue_defs.read_current("check")),
        )
        service.store.client.put_item(item_to_dynamo(record))
        service.claim(ANNOTATOR, "a.pdf", earlier_cycle)
        service.complete(
            ANNOTATOR,
            "a.pdf",
            earlier_cycle,
            review_note="Checked against the register",
            answers={"approve_change": True},
        )
        # Routing places it again, in the approval queue.
        _queue_item(service, "a.pdf")
        _with_refs(service, [{"queue": "check", "cycle_id": earlier_cycle}])
        earlier = json.loads(
            service.get_item_detail(ANNOTATOR, "a.pdf").earlier_results
        )
        assert [e["result"]["queue"] for e in earlier] == ["check"]
        assert earlier[0]["result"]["answers"] == {"approve_change": True}
        assert [n["note"] for n in earlier[0]["notes"]] == [
            "Checked against the register"
        ]

    def test_an_item_with_no_earlier_result_shows_none(self, service):
        _create(service, questionnaire=APPROVAL)
        _queue_item(service, "a.pdf")
        assert service.get_item_detail(ANNOTATOR, "a.pdf").earlier_results is None


@pytest.mark.unit
class TestADocumentsResults:
    def test_listed_oldest_first_including_one_its_run_has_not_recorded(self, service):
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        service.complete(ANNOTATOR, "a.pdf", CYCLE, answers={"approve_change": True})
        # The finalize run has not started, so the document records no reference.
        listed = service.document_results(ADMIN, "a.pdf")
        assert [r["cycle_id"] for r in listed] == [CYCLE]
        _with_refs(service, [{"queue": "cc", "cycle_id": CYCLE}])
        assert [r["cycle_id"] for r in service.document_results(ADMIN, "a.pdf")] == [
            CYCLE
        ]

    def test_admin_only(self, service):
        with pytest.raises(ReviewAccessDenied):
            service.document_results(ANNOTATOR, "a.pdf")


@pytest.mark.unit
class TestPart2ReviewFollowUps:
    def test_a_reprocessed_document_does_not_list_its_old_result(self, service):
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        service.complete(ANNOTATOR, "a.pdf", CYCLE, answers={"approve_change": True})
        raw = service.store.client.get_item(keys.item_key("a.pdf"))
        raw["State"] = "COMPLETE"
        service.store.client.put_item(raw)
        # The reprocess cleared the document's references.
        _with_refs(service, [])
        assert service.document_results(ADMIN, "a.pdf") == []

    def test_the_items_own_cycle_is_not_an_earlier_result(self, service):
        _create(service, questionnaire=APPROVAL)
        _claimed(service, "a.pdf")
        service.complete(ANNOTATOR, "a.pdf", CYCLE, answers={"approve_change": True})
        _with_refs(service, [{"queue": "cc", "cycle_id": CYCLE}])
        assert service.get_item_detail(ADMIN, "a.pdf").earlier_results is None
