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
    RerunRefused,
    RerunRequest,
    RoutingRerunSender,
    followed_by_another_run,
    rerun_check,
    rerun_of,
    rerun_token,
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


def _request(start_at="extraction", profile="careful", **routed_by):
    return RerunRequest(
        start_at=start_at,
        profile=profile,
        routed_by={"table_id": "review-routing", "rule_id": "rescan", **routed_by},
    )


class TestTheRequestInTheOutput:
    def test_it_is_read_from_the_output(self):
        output = {
            "document": {"status": "QUEUED"},
            OUTPUT_KEY: {"start_at": "extraction", "profile": "careful"},
        }

        assert rerun_of(output) == RerunRequest(
            start_at="extraction", profile="careful"
        )

    @pytest.mark.parametrize(
        "output",
        [
            None,
            "text",
            {"document": {}},
            {OUTPUT_KEY: "extraction"},
            {OUTPUT_KEY: {"start_at": "extraction"}},
        ],
    )
    def test_an_output_without_a_readable_request_has_none(self, output):
        assert rerun_of(output) is None

    def test_the_token_is_one_per_execution(self):
        assert rerun_token(ARN) == rerun_token(ARN)
        assert rerun_token(ARN) != rerun_token(ARN + "-2")
        assert rerun_token(ARN).startswith("rsb-")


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
        documents, queue, history = _Documents(), _Queue(), _History()
        document = documents.add(
            _document(metering={"OCR/textract": {"pages": 2}}, review_results=[{}])
        )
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
        ((key, removed),) = documents.removed
        assert key == KEY and "ReviewResults" in removed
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

    def test_the_run_left_behind_records_rerun_by_routing(self):
        documents, queue, history = _Documents(), _Queue(), _History()
        documents.add(_document())

        _sender(documents, queue, _Manager(published={"careful": 7}), history).send(
            KEY,
            _request(rule_label="Low quality scans"),
            execution_arn=ARN,
            run_id="run-9",
            at_ms=STOP_MS,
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
            "routed_by": {
                "table_id": "review-routing",
                "rule_id": "rescan",
                "rule_label": "Low quality scans",
            },
        }

    def test_with_no_history_store_the_run_is_queued_and_nothing_recorded(self):
        documents, queue = _Documents(), _Queue()
        documents.add(_document())

        message_id = _sender(documents, queue, _Manager()).send(
            KEY, _request(), execution_arn=ARN
        )

        assert message_id == "msg-1"
        assert len(queue.sent) == 1

    def test_a_history_write_that_fails_does_not_undo_the_queued_run(self):
        documents, queue = _Documents(), _Queue()
        documents.add(_document())
        history = MagicMock()
        history.record.side_effect = RuntimeError("ProvisionedThroughputExceeded")

        message_id = _sender(documents, queue, _Manager(), history).send(
            KEY, _request(), execution_arn=ARN
        )

        assert message_id == "msg-1"
        history.record.assert_called_once()

    def test_a_refusal_changes_nothing(self):
        documents, queue, history = _Documents(), _Queue(), _History()
        documents.add(_document())
        manager = _Manager(hooks={("careful", 2)}, published={"careful": 2})

        with pytest.raises(RerunRefused) as refused:
            _sender(documents, queue, manager, history).send(
                KEY, _request(), execution_arn=ARN
            )

        assert refused.value.code == "REVISION_HAS_PREPROCESSING_HOOK"
        assert "preprocessing hook" in refused.value.message
        assert documents.updated == [] and documents.removed == []
        assert queue.sent == [] and history.entries == []

    def test_a_document_with_no_row_raises(self):
        with pytest.raises(LookupError):
            _sender(_Documents(), _Queue(), _Manager()).send(
                KEY, _request(), execution_arn=ARN
            )

    def test_a_send_that_fails_raises_for_the_event_to_be_delivered_again(self):
        documents, queue = _Documents(), _Queue()
        documents.add(_document())
        queue.fail_for.add(KEY)

        with pytest.raises(RuntimeError):
            _sender(documents, queue, _Manager()).send(
                KEY, _request(), execution_arn=ARN
            )

    def test_the_field_edits_of_a_deleted_result_are_carried_first(self, monkeypatch):
        documents, queue, history = _Documents(), _Queue(), _History()
        document = documents.add(_document())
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
