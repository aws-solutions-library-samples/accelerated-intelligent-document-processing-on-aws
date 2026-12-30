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
    HISTORY_EVENT_NOT_RUN,
    OUTPUT_KEY,
    RECORD_ATTRIBUTE,
    RerunAborted,
    RerunRefused,
    RerunRequest,
    RoutingRerunSender,
    abandon,
    already_handed_off,
    drop_record,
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
        self.write_options = []
        self.reads_consistent = []
        self.client = MagicMock()
        self.client.get_item.side_effect = lambda key, **kwargs: dict(
            self.attributes.get(key["PK"][len("doc#") :], {})
        )
        self.client.update_item.side_effect = self._remove_record

    def _remove_record(self, *, key, condition_expression, **kwargs):
        """``drop_record``: REMOVE the record when its token is the one named."""
        object_key = key["PK"][len("doc#") :]
        stored = self.attributes.get(object_key, {}).get(RECORD_ATTRIBUTE) or {}
        assert condition_expression == "#r.#t = :t"
        if stored.get("token") == kwargs["expression_attribute_values"][":t"]:
            self.removed.append((object_key, (RECORD_ATTRIBUTE,)))
            self.attributes[object_key].pop(RECORD_ATTRIBUTE)

    def get_document(self, key, **kwargs):
        self.reads_consistent.append(kwargs.get("consistent_read", False))
        return super().get_document(key, **kwargs)

    def update_document(self, document, **options):
        self.write_options.append(options)
        return super().update_document(document)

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

    def test_a_blueprint_profile_with_no_project_runs_in_pipeline_mode(self):
        """S2-F1: the run decides the mode as the save does (run_plan.mode)."""
        manager = _Manager(bda={("careful", 2)}, published={"careful": 2})
        manager.get_bda_project_arn = lambda version: None

        assert rerun_check(_document(), manager)("extraction", "careful") == ""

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
        rows = _rows()
        rows.attributes[KEY]["WorkflowExecutionArn"] = "arn:execution:next"

        assert already_handed_off(rows, KEY, ARN)

    def test_a_row_whose_record_is_gone_is_left_alone(self):
        """The record goes once the run that follows is queued, while the row
        still names this run: until that run starts, only the record tells."""
        rows = _rows()
        rows.attributes[KEY]["WorkflowExecutionArn"] = ARN
        rows.attributes[KEY].pop(RECORD_ATTRIBUTE)

        assert already_handed_off(rows, KEY, ARN)

    def test_a_record_of_another_request_is_not_this_ones(self):
        rows = _rows()
        store_record(rows, KEY, rerun_token(ARN + "-2"), ROUTED_BY)

        assert already_handed_off(rows, KEY, ARN)

    @pytest.mark.parametrize("arn", [ARN, None, ""])
    def test_a_row_still_holding_this_runs_record_is_written(self, arn):
        rows = _rows()
        if arn is not None:
            rows.attributes[KEY]["WorkflowExecutionArn"] = arn

        assert not already_handed_off(rows, KEY, ARN)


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
        assert updated.config_source == "routing-rule"
        # Read consistently, and written only where it is not ABORTED, while it
        # names no other run, and only in the attributes the sender owns.
        assert documents.reads_consistent == [True]
        (options,) = documents.write_options
        assert options["unless_status"] == Status.ABORTED
        assert options["same_execution"] == ARN
        assert "Metering" not in options["only"]
        assert {"ObjectStatus", "ConfigVersion", "Sections"} <= set(options["only"])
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

    def test_a_refusal_changes_nothing_and_keeps_the_record_in_the_history(self):
        queue, history = _Queue(), _History()
        documents = _rows()
        manager = _Manager(hooks={("careful", 2)}, published={"careful": 2})

        with pytest.raises(RerunRefused) as refused:
            _sender(documents, queue, manager, history).send(
                KEY, _request(), execution_arn=ARN, run_id="run-9", at_ms=STOP_MS
            )

        assert refused.value.code == "REVISION_HAS_PREPROCESSING_HOOK"
        assert "preprocessing hook" in refused.value.message
        assert documents.updated == [] and queue.sent == []
        # It stays on the row too, until the tracker has failed the document.
        assert documents.removed == []
        # The audit of why the document was routed survives the refusal.
        (entry,) = history.entries
        assert (entry.event, entry.source_id) == (
            HISTORY_EVENT_NOT_RUN,
            rerun_token(ARN),
        )
        assert entry.details["reason"] == "REVISION_HAS_PREPROCESSING_HOOK"
        assert entry.details["routed_by"] == ROUTED_BY
        assert (entry.details["start_at"], entry.details["to_profile"]) == (
            "extraction",
            "careful",
        )

    def test_an_aborted_document_is_not_queued(self):
        queue, history = _Queue(), _History()
        documents = _rows(status=Status.ABORTED)

        with pytest.raises(RerunAborted):
            _sender(documents, queue, _Manager(), history).send(
                KEY, _request(), execution_arn=ARN
            )

        assert documents.updated == [] and queue.sent == []
        assert RECORD_ATTRIBUTE not in documents.attributes[KEY]
        (entry,) = history.entries
        assert (entry.event, entry.details["reason"]) == (
            HISTORY_EVENT_NOT_RUN,
            "aborted",
        )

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


class TestADroppedRecord:
    """``abandon`` and ``drop_record``: best effort, and only this request's."""

    def test_with_neither_a_record_nor_a_request_nothing_is_recorded(self):
        rows, history = _Rows(), _History()
        rows.add(_document())

        assert not abandon(rows, history, KEY, ARN, reason="failed", message="m")
        assert history.entries == []

    def test_a_record_that_cannot_be_read_is_kept(self):
        rows, history = _rows(), _History()
        rows.client.get_item.side_effect = RuntimeError("ProvisionedThroughput")

        assert abandon(
            rows, history, KEY, ARN, reason="aborted", message="m", request=_request()
        )
        assert not abandon(rows, history, KEY, ARN, reason="aborted", message="m")
        assert history.entries == []
        assert RECORD_ATTRIBUTE in rows.attributes[KEY]

    def test_a_history_write_that_fails_still_drops_the_record(self):
        rows = _rows()
        history = MagicMock()
        history.record.side_effect = RuntimeError("throttled")

        assert abandon(rows, history, KEY, ARN, reason="aborted", message="m")
        assert RECORD_ATTRIBUTE not in rows.attributes[KEY]

    def test_a_removal_that_fails_is_logged_and_not_raised(self, caplog):
        rows = _rows()
        rows.client.update_item.side_effect = RuntimeError("throttled")

        drop_record(rows, KEY, rerun_token(ARN))

        assert "event=routing_rerun_record_not_removed" in caplog.text
        assert RECORD_ATTRIBUTE in rows.attributes[KEY]


class TestTheSendersErrors:
    def test_a_request_with_another_token_uses_the_executions(self, caplog):
        queue = _Queue()
        documents = _rows()
        request = _request().model_copy(update={"token": "rsb-" + "f" * 32})

        _sender(documents, queue, _Manager()).send(KEY, request, execution_arn=ARN)

        assert "event=routing_rerun_token_mismatch" in caplog.text
        attributes = queue.sent[0]["MessageAttributes"]
        assert attributes[RESUBMIT_TOKEN_ATTRIBUTE]["StringValue"] == rerun_token(ARN)

    def test_a_row_write_that_fails_for_another_reason_is_raised(self, monkeypatch):
        """Retried by the tracker's event: the record stays for the repeat."""
        queue = _Queue()
        documents = _rows()

        def throttled(document, **options):
            raise RuntimeError("ProvisionedThroughputExceededException")

        monkeypatch.setattr(documents, "update_document", throttled)

        with pytest.raises(RuntimeError):
            _sender(documents, queue, _Manager()).send(
                KEY, _request(), execution_arn=ARN
            )

        assert queue.sent == []
        assert RECORD_ATTRIBUTE in documents.attributes[KEY]
