# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The run a routing rule's run_from action asks for (``run_plan.routing_rerun``).

The check both halves ask, the request the execution output carries, and the
sender the workflow tracker calls once the old run has ended: what it clears,
what it writes to the row, what it sends and what it records.
"""

from unittest.mock import MagicMock

import pytest

from idp_common.models import Document, Status
from idp_common.run_plan.models import RUN_PLAN_ATTRIBUTE, RunKind
from idp_common.run_plan.routing_rerun import (
    HISTORY_EVENT,
    OUTPUT_KEY,
    RECORD_ATTRIBUTE,
    RerunRefused,
    RerunRequest,
    RoutingRerunSender,
    followed_by_another_run,
    read_record,
    request_for,
    rerun_check,
    rerun_of,
    rerun_token,
    store_record,
)
from idp_common.utils.execution_names import RESUBMIT_TOKEN_ATTRIBUTE

from .test_reprocess_service import (
    IN_BUCKET,
    KEY,
    OUT_BUCKET,
    QUEUE_URL,
    WORKING_BUCKET,
    _document,
    _Documents,
    _Manager,
    _Queue,
)

pytestmark = pytest.mark.unit

ARN = "arn:aws:states:us-east-1:111122223333:execution:sm:run-1"
STOP_MS = 1_765_000_000_000


class _Rows(_Documents):
    """The tracking table, with the row attributes the routing step sets."""

    def __init__(self):
        super().__init__()
        self.attributes = {}
        self.client = MagicMock()
        self.client.get_item.side_effect = lambda key, **kwargs: dict(
            self.attributes.get(key["PK"][len("doc#") :], {})
        )

    def update_review_attributes(self, key, set_attrs, remove_attrs=()):
        self.attributes.setdefault(key, {}).update(set_attrs)

    def remove_attributes(self, key, names):
        super().remove_attributes(key, names)
        for name in names:
            self.attributes.get(key, {}).pop(name, None)


#: The routing record: it reaches the history entry, and only that way.
ROUTED_BY = {
    "table_id": "review-routing",
    "rule_id": "rescan",
    "rule_label": "Low quality scans",
    "inputs": {'field_value("Invoice:Vendor","any")': '["ZETA-CORP-771"]'},
    "start_at": "extraction",
    "to_profile": "careful",
}


class _History:
    def __init__(self):
        self.entries = []

    def record(self, entry, **kwargs):
        self.entries.append(entry)
        return True


@pytest.fixture(autouse=True)
def no_s3_writes(monkeypatch):
    """The document is stored in the working bucket by the sender (test_sender.py)."""
    monkeypatch.setattr(
        Document,
        "serialize_document",
        lambda self, bucket, prefix, *a, **k: {
            "compressed": True,
            "document_id": self.id,
            "bucket": bucket,
            "prefix": prefix,
        },
    )
    # Policy rule validation's files: the purge is covered in test_clearing.py.
    monkeypatch.setattr(
        "idp_common.document_versions.delete_current_output_objects",
        MagicMock(return_value=0),
    )


def _sender(documents, queue, manager, history=None, s3=None):
    return RoutingRerunSender(
        document_service=documents,
        sqs_client=queue,
        queue_url=QUEUE_URL,
        s3=s3 or MagicMock(),
        input_bucket=IN_BUCKET,
        output_bucket=OUT_BUCKET,
        working_bucket=WORKING_BUCKET,
        config_manager=manager,
        history_store=history,
    )


def _request(start_at="extraction", profile="careful"):
    return request_for(start_at, profile, ARN)


def _rows(**overrides):
    """A tracking table with one row, and the routing record the step left on it."""
    rows = _Rows()
    rows.add(_document(**overrides))
    store_record(rows, KEY, rerun_token(ARN), ROUTED_BY)
    return rows


class TestTheRequestInTheOutput:
    def test_it_is_read_from_the_output(self):
        output = {"document": {"status": "QUEUED"}, OUTPUT_KEY: _request().model_dump()}

        assert rerun_of(output) == RerunRequest(
            start_at="extraction", profile="careful", token=rerun_token(ARN)
        )

    def test_it_holds_only_what_queueing_the_next_run_needs(self):
        assert _request().model_dump() == {
            "start_at": "extraction",
            "profile": "careful",
            "run_kind": "routing_rerun",
            "token": rerun_token(ARN),
            "record": RECORD_ATTRIBUTE,
        }

    def test_a_block_that_carries_the_routing_record_is_refused(self):
        """Its values would have passed through the execution's state."""
        block = {**_request().model_dump(), "routed_by": ROUTED_BY}

        assert rerun_of({OUTPUT_KEY: block}) is None

    @pytest.mark.parametrize(
        "output",
        [
            None,
            "text",
            {"document": {}},
            {OUTPUT_KEY: "extraction"},
            {OUTPUT_KEY: {"start_at": "extraction"}},
            {OUTPUT_KEY: {"start_at": "extraction", "profile": "careful"}},
        ],
    )
    def test_an_output_without_a_readable_request_has_none(self, output):
        assert rerun_of(output) is None

    def test_the_token_is_one_per_execution(self):
        assert rerun_token(ARN) == rerun_token(ARN)
        assert rerun_token(ARN) != rerun_token(ARN + "-2")
        assert rerun_token(ARN).startswith("rsb-")


class TestTheRoutingRecord:
    def test_it_is_kept_on_the_row_under_its_token(self):
        rows = _Rows()
        rows.add(_document())
        token = "rsb-" + "a" * 32

        store_record(rows, KEY, token, ROUTED_BY)

        assert rows.attributes[KEY] == {
            RECORD_ATTRIBUTE: {"token": token, "routed_by": ROUTED_BY}
        }
        assert read_record(rows, KEY, token) == ROUTED_BY

    def test_a_record_of_another_request_or_none_reads_as_empty(self):
        rows = _Rows()
        rows.add(_document())

        assert read_record(rows, KEY, rerun_token(ARN)) == {}
        store_record(rows, KEY, "rsb-" + "b" * 32, ROUTED_BY)
        assert read_record(rows, KEY, rerun_token(ARN)) == {}


class TestTheCheck:
    def test_a_profile_of_the_same_mode_can_be_run_under(self):
        check = rerun_check(_document(), _Manager(published={"careful": 2}))

        assert check("extraction", "careful") == ""
        assert check("policy_rule_validation", "careful") == ""

    def test_a_profile_with_a_preprocessing_hook_is_refused(self):
        manager = _Manager(hooks={("careful", 2)}, published={"careful": 2})

        why = rerun_check(_document(), manager)("extraction", "careful")

        assert "has a preprocessing hook" in why

    def test_a_profile_of_the_other_mode_is_refused(self):
        manager = _Manager(bda={("careful", 2)}, published={"careful": 2})

        why = rerun_check(_document(), manager)("policy_rule_validation", "careful")

        assert "processes in Blueprint mode" in why

    def test_a_start_that_is_the_beginning_in_the_documents_mode_is_refused(self):
        """In Blueprint mode extraction is the beginning, which a rerun keeps."""
        manager = _Manager(
            bda={("tenant-a", 3), ("careful", 2)}, published={"careful": 2}
        )

        why = rerun_check(_document(), manager)("extraction", "careful")

        assert why == (
            "The document's processing mode has no extraction step to start again at."
        )

    def test_a_start_whose_input_is_missing_is_refused(self):
        document = _document()
        document.sections[0].extraction_result_uri = None

        why = rerun_check(document, _Manager())("policy_rule_validation", "careful")

        assert "a section has no extraction result" in why

    def test_configuration_reads_are_made_once(self):
        manager = _Manager(published={"careful": 2})
        check = rerun_check(_document(), manager)

        check("extraction", "careful")
        check("extraction", "careful")

        assert manager.config_reads.count(("careful", 2)) == 1


class TestARedeliveredEvent:
    def test_a_row_another_run_started_on_is_left_alone(self):
        documents = _Documents()
        documents.add(_document(workflow_execution_arn="arn:execution:next"))

        assert followed_by_another_run(documents, KEY, ARN)

    @pytest.mark.parametrize("arn", [ARN, None, ""])
    def test_a_row_still_on_this_run_is_written(self, arn):
        documents = _Documents()
        documents.add(_document(workflow_execution_arn=arn))

        assert not followed_by_another_run(documents, KEY, ARN)


class TestTheSender:
    def test_it_queues_the_run_from_the_step_under_the_profile(self):
        queue, history = _Queue(), _History()
        documents = _rows(metering={"OCR/textract": {"pages": 2}}, review_results=[{}])
        document = documents.rows[KEY]
        page_text = [p.parsed_text_uri for p in document.pages.values()]

        message_id = _sender(
            documents, queue, _Manager(published={"careful": 7}), history
        ).send(KEY, _request(), execution_arn=ARN, run_id="run-9", at_ms=STOP_MS)

        assert message_id == "msg-1"
        # The row is kept and written under the new profile, queued.
        (updated,) = documents.updated
        assert updated is document
        assert (updated.status, updated.config_version, updated.config_revision) == (
            Status.QUEUED,
            "careful",
            7,
        )
        assert updated.config_source == "explicit-request"
        assert updated.workflow_execution_arn is None
        # OCR is kept, extraction and later are cleared, metering travels.
        assert [p.parsed_text_uri for p in updated.pages.values()] == page_text
        assert all(s.extraction_result_uri is None for s in updated.sections)
        assert updated.summary_report_uri is None
        assert updated.metering == {"OCR/textract": {"pages": 2}}
        assert updated.review_results == []
        (key, removed), record_removed = documents.removed
        assert key == KEY and "ReviewResults" in removed
        assert record_removed == (KEY, (RECORD_ATTRIBUTE,))
        # The plan, the event type and the idempotent execution name.
        (message,) = queue.sent
        plan = queue.plan()
        assert (plan.kind, plan.start) == (RunKind.ROUTING_RERUN, "extraction")
        attributes = message["MessageAttributes"]
        assert attributes["EventType"]["StringValue"] == "DocumentRunRequested"
        assert attributes[RESUBMIT_TOKEN_ATTRIBUTE]["StringValue"] == rerun_token(ARN)
        assert RUN_PLAN_ATTRIBUTE in attributes
        assert '"bucket": "test-working"' in message["MessageBody"]
        assert '"prefix": "routing_rerun"' in message["MessageBody"]

    def test_the_routing_record_moves_from_the_row_into_the_history_entry(self):
        queue, history = _Queue(), _History()
        documents = _rows()

        _sender(documents, queue, _Manager(published={"careful": 7}), history).send(
            KEY, _request(), execution_arn=ARN, run_id="run-9", at_ms=STOP_MS
        )

        (entry,) = history.entries
        assert (entry.event, entry.source, entry.source_id) == (
            HISTORY_EVENT,
            "doc",
            rerun_token(ARN),
        )
        assert (entry.run_id, entry.at_ms) == ("run-9", STOP_MS)
        assert entry.details == {
            "start_at": "extraction",
            "from_profile": "tenant-a",
            "to_profile": "careful",
            "routed_by": ROUTED_BY,
        }
        assert RECORD_ATTRIBUTE not in documents.attributes[KEY]

    def test_a_repeat_after_the_record_was_removed_still_queues(self):
        """A redelivered event: the entry was written already, under the same key."""
        queue, history = _Queue(), _History()
        documents = _rows()
        documents.remove_attributes(KEY, [RECORD_ATTRIBUTE])

        _sender(documents, queue, _Manager(), history).send(
            KEY, _request(), execution_arn=ARN, run_id="run-9", at_ms=STOP_MS
        )

        (entry,) = history.entries
        assert "routed_by" not in entry.details
        assert entry.source_id == rerun_token(ARN)

    def test_with_no_history_store_the_run_is_queued_and_nothing_recorded(self):
        queue = _Queue()
        documents = _rows()

        message_id = _sender(documents, queue, _Manager()).send(
            KEY, _request(), execution_arn=ARN
        )

        assert message_id == "msg-1"
        assert len(queue.sent) == 1

    def test_a_history_write_that_fails_does_not_undo_the_queued_run(self):
        queue = _Queue()
        documents = _rows()
        history = MagicMock()
        history.record.side_effect = RuntimeError("ProvisionedThroughputExceeded")

        message_id = _sender(documents, queue, _Manager(), history).send(
            KEY, _request(), execution_arn=ARN
        )

        assert message_id == "msg-1"
        history.record.assert_called_once()

    def test_a_refusal_changes_nothing_but_drops_the_record(self):
        queue, history = _Queue(), _History()
        documents = _rows()
        manager = _Manager(hooks={("careful", 2)}, published={"careful": 2})

        with pytest.raises(RerunRefused) as refused:
            _sender(documents, queue, manager, history).send(
                KEY, _request(), execution_arn=ARN
            )

        assert refused.value.code == "REVISION_HAS_PREPROCESSING_HOOK"
        assert "preprocessing hook" in refused.value.message
        assert documents.updated == []
        assert documents.removed == [(KEY, (RECORD_ATTRIBUTE,))]
        assert queue.sent == [] and history.entries == []

    def test_a_document_with_no_row_raises(self):
        with pytest.raises(LookupError):
            _sender(_Rows(), _Queue(), _Manager()).send(
                KEY, _request(), execution_arn=ARN
            )

    def test_a_send_that_fails_raises_and_keeps_the_record_for_the_repeat(self):
        queue = _Queue()
        documents = _rows()
        queue.fail_for.add(KEY)

        with pytest.raises(RuntimeError):
            _sender(documents, queue, _Manager()).send(
                KEY, _request(), execution_arn=ARN
            )

        assert documents.attributes[KEY][RECORD_ATTRIBUTE]["routed_by"] == ROUTED_BY

    def test_the_field_edits_of_a_deleted_result_are_carried_first(self, monkeypatch):
        queue, history = _Queue(), _History()
        documents = _rows()
        document = documents.rows[KEY]
        uris = [s.extraction_result_uri for s in document.sections]
        carried = []
        monkeypatch.setattr(
            "idp_common.document_history.carry_section_edits",
            lambda s3, store, key, results: carried.append((store, key, list(results))),
        )

        _sender(documents, queue, _Manager(), history).send(
            KEY, _request(), execution_arn=ARN
        )

        assert carried == [(history, KEY, [uri]) for uri in uris]


# ----- overrides: settings changed for the run that follows -----------------

LARGE_MODEL = "us.anthropic.claude-sonnet-4-6"
ESCALATION = {"extraction.model": LARGE_MODEL, "summarization.enabled": False}


def _escalation(profile="", overrides=None, start_at="extraction"):
    return request_for(
        start_at, profile, ARN, ESCALATION if overrides is None else overrides
    )


class TestTheRequestWithOverrides:
    def test_it_carries_the_overrides_and_no_profile(self):
        assert _escalation().model_dump() == {
            "start_at": "extraction",
            "profile": "",
            "overrides": ESCALATION,
            "run_kind": "routing_rerun",
            "token": rerun_token(ARN),
            "record": RECORD_ATTRIBUTE,
        }

    def test_it_is_read_back_from_the_output(self):
        output = {OUTPUT_KEY: _escalation(profile="careful").model_dump()}

        request = rerun_of(output)

        assert (request.profile, request.overrides) == ("careful", ESCALATION)

    def test_it_describes_itself_by_key(self):
        assert _escalation().describe() == (
            "from extraction with overrides of extraction.model, summarization.enabled"
        )
        assert _escalation(profile="careful", overrides={}).describe() == (
            "from extraction under the profile 'careful'"
        )
        assert LARGE_MODEL not in _escalation(profile="careful").describe()


class TestTheCheckWithOverrides:
    def test_overrides_alone_keep_the_pinned_revision(self):
        """No profile: nothing is read but the document's own revision."""
        manager = _Manager(published={"tenant-a": 9})

        why = rerun_check(_document(), manager)("extraction", "", ESCALATION)

        assert why == ""
        assert set(manager.config_reads) == {("tenant-a", 3)}

    def test_overrides_a_save_would_refuse_are_refused(self):
        check = rerun_check(_document(), _Manager())

        why = check("extraction", "", {"classification.combined.llm.model": "m"})

        assert why == (
            "'classification.combined.llm.model' is a setting of classification, "
            "which comes before extraction, so the run does not do it again; start "
            "at classification or remove the override."
        )

    def test_a_value_out_of_range_is_refused(self):
        why = rerun_check(_document(), _Manager())(
            "extraction", "", {"extraction.temperature": 4}
        )

        assert why.startswith("The override 'extraction.temperature' is not valid")


class TestTheSenderWithOverrides:
    def test_overrides_alone_keep_the_profile_revision_and_source(self):
        queue, history = _Queue(), _History()
        documents = _rows()
        manager = _Manager(published={"tenant-a": 9})

        _sender(documents, queue, manager, history).send(
            KEY, _escalation(), execution_arn=ARN, run_id="run-9", at_ms=STOP_MS
        )

        (updated,) = documents.updated
        assert (updated.config_version, updated.config_revision) == ("tenant-a", 3)
        assert updated.config_source == "metadata"
        # The row records the overrides the run applies.
        assert updated.config_overrides == ESCALATION
        plan = queue.plan()
        assert (plan.kind, plan.start, plan.overrides) == (
            RunKind.ROUTING_RERUN,
            "extraction",
            ESCALATION,
        )
        (entry,) = history.entries
        assert entry.details == {
            "start_at": "extraction",
            "from_profile": "tenant-a",
            "overrides": ESCALATION,
            "routed_by": ROUTED_BY,
        }

    def test_a_profile_and_overrides_run_under_the_profile_with_them(self):
        queue, history = _Queue(), _History()
        documents = _rows()

        _sender(documents, queue, _Manager(published={"careful": 7}), history).send(
            KEY, _escalation(profile="careful"), execution_arn=ARN
        )

        (updated,) = documents.updated
        assert (updated.config_version, updated.config_revision) == ("careful", 7)
        assert updated.config_source == "explicit-request"
        assert updated.config_overrides == ESCALATION
        assert queue.plan().overrides == ESCALATION
        (entry,) = history.entries
        assert (entry.details["to_profile"], entry.details["overrides"]) == (
            "careful",
            ESCALATION,
        )

    def test_a_profile_alone_writes_no_overrides(self):
        """The row write removes overrides an earlier run left (``{}``)."""
        queue, history = _Queue(), _History()
        documents = _rows(config_overrides={"extraction.model": "old"})

        _sender(documents, queue, _Manager(published={"careful": 7}), history).send(
            KEY, _request(), execution_arn=ARN
        )

        (updated,) = documents.updated
        assert updated.config_overrides == {}
        assert queue.plan().overrides == {}
        assert "overrides" not in history.entries[0].details

    def test_overrides_that_do_not_apply_are_refused_and_change_nothing(self):
        queue, history = _Queue(), _History()
        documents = _rows()

        with pytest.raises(RerunRefused) as refused:
            _sender(documents, queue, _Manager(), history).send(
                KEY,
                _escalation(overrides={"extraction.system_prompt": "x"}),
                execution_arn=ARN,
            )

        assert refused.value.code == "OVERRIDES_REFUSED"
        assert "is not a setting an override can change" in refused.value.message
        assert documents.updated == []
        assert documents.removed == [(KEY, (RECORD_ATTRIBUTE,))]
        assert queue.sent == [] and history.entries == []

    def test_a_plan_that_cannot_be_encoded_is_refused_and_changes_nothing(
        self, monkeypatch
    ):
        """A run from a step names no sections, so the plan stays small; a plan the
        message attribute cannot carry is still refused rather than retried."""
        from idp_common.run_plan.models import RunPlanError

        def too_large(plan):
            raise RunPlanError("The run plan is 5000 bytes; the limit is 4096 bytes")

        # Patch the globals the sender class reads. Another suite may reload the
        # module, and then `idp_common.run_plan.routing_rerun` names a newer module
        # object than the one this file imported RoutingRerunSender from.
        monkeypatch.setitem(RoutingRerunSender.send.__globals__, "encode", too_large)
        queue = _Queue()
        documents = _rows()

        with pytest.raises(RerunRefused) as refused:
            _sender(documents, queue, _Manager()).send(
                KEY, _escalation(), execution_arn=ARN
            )

        assert refused.value.code == "PLAN_REFUSED"
        assert "The run cannot be queued" in refused.value.message
        assert documents.updated == [] and queue.sent == []
        assert documents.removed == [(KEY, (RECORD_ATTRIBUTE,))]

    def test_the_log_names_the_override_keys_only(self, caplog):
        import logging

        queue = _Queue()
        documents = _rows()

        with caplog.at_level(logging.INFO):
            _sender(documents, queue, _Manager()).send(
                KEY, _escalation(), execution_arn=ARN
            )

        logged = [record.getMessage() for record in caplog.records]
        assert any(
            m.startswith(
                "event=routing_rerun_queued start_at=extraction to_profile=- "
                "overrides=extraction.model,summarization.enabled "
            )
            for m in logged
        )
        assert not [m for m in logged if LARGE_MODEL in m]
