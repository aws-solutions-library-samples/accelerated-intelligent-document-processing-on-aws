# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Delivering review results downstream (issue #1980).

The run after a review carries references to the results of the document's
current processing, never the results. The document's record keeps the list,
oldest first, and a reprocess or a Send back starts a new one. The status object
is version 1.2 with ``results`` when there are any and 1.1, unchanged, otherwise.
"""

import json
from datetime import datetime, timezone
from importlib import resources
from types import SimpleNamespace
from unittest.mock import MagicMock

import jsonschema
import pytest

from idp_common.dynamodb.service import (
    REVIEW_RESULTS_ATTRIBUTE,
    DocumentDynamoDBService,
)
from idp_common.models import Document, Section, Status
from idp_common.review_queues import status_object
from idp_common.review_queues.finalize import FinalizeSender, finalize_token
from idp_common.review_queues.models import ReviewItemRecord
from idp_common.review_queues.results import (
    MAX_RESULT_REFS,
    resolve_results,
    with_ref,
)
from idp_common.review_queues.statuses import QueueItemState, ReviewStatus

KEY = "claims/acme-0042.pdf"
CYCLE = "1762944128000a3f9c2e1"
NOW = datetime(2026, 11, 12, 10, 42, 8, tzinfo=timezone.utc)

#: Step Functions' limit on an execution's input.
SFN_INPUT_LIMIT_BYTES = 256 * 1024


def _result(cycle_id=CYCLE, *, note="x"):
    return {
        "queue": "customer-changes",
        "cycle_id": cycle_id,
        "content": [
            {
                "type": "document",
                "key": KEY,
                "version": "v1",
                "sections": [{"id": "1", "data_version": "v2"}],
            }
        ],
        "questionnaire": {"id": "customer-changes", "version": 3},
        "outcome": "complete",
        "submitted_by": {"user": "r@example.com", "kind": "person", "via": "web_ui"},
        "submitted_at": "2026-11-12T10:42:08.000Z",
        "answers": {"approve_change": False, "customer_note": note},
        "labels": {},
    }


def _item(**overrides):
    fields = dict(
        doc_key=KEY,
        cycle_id=CYCLE,
        profile="default",
        queue="customer-changes",
        state=QueueItemState.FINALIZING.value,
        enqueued_at="2026-11-12T00:00:00.000Z",
        enqueued_at_ms=1,
        sections=["1"],
        version=2,
        disposition="complete",
        finalize_token=finalize_token(KEY, CYCLE, 1),
        finalize_attempt=1,
        result_outcome="complete",
    )
    fields.update(overrides)
    return ReviewItemRecord(**fields)


def _document(refs=()):
    document = Document(id=KEY, input_key=KEY, status=Status.COMPLETED)
    document.sections.append(
        Section(
            section_id="1",
            classification="Claim",
            page_ids=["1"],
            extraction_result_uri=f"s3://out/{KEY}/sections/1/result.json",
        )
    )
    document.review_results = [dict(r) for r in refs]
    return document


def _sender(document):
    documents = MagicMock()
    documents.get_document.side_effect = lambda key: document
    sqs = MagicMock()
    sqs.send_message.return_value = {"MessageId": "m-1"}
    return FinalizeSender(sqs, "queue-url", None, documents)


def _message_document(body: str) -> dict:
    message = json.loads(body)
    return message.get("document", message)


@pytest.mark.unit
class TestTheRunCarriesReferences:
    def test_the_run_after_a_questionnaire_review_names_its_result(self):
        body, _ = _sender(_document()).build_message(_item())
        assert _message_document(body)["review_results"] == [
            {"queue": "customer-changes", "cycle_id": CYCLE}
        ]

    def test_an_earlier_result_stays_first(self):
        earlier = {"queue": "data-check", "cycle_id": "1762944000000aaaaaaaa"}
        body, _ = _sender(_document([earlier])).build_message(_item())
        assert [r["queue"] for r in _message_document(body)["review_results"]] == [
            "data-check",
            "customer-changes",
        ]

    def test_a_re_sent_message_adds_nothing_twice(self):
        mine = {"queue": "customer-changes", "cycle_id": CYCLE}
        body, _ = _sender(_document([mine])).build_message(_item())
        assert _message_document(body)["review_results"] == [mine]

    def test_a_review_with_no_result_carries_no_references(self):
        body, _ = _sender(_document()).build_message(_item(result_outcome=None))
        assert "review_results" not in _message_document(body)

    def test_the_answers_never_ride_in_the_run(self):
        """The run carries a few dozen bytes per result whatever the answers hold,
        so several results stay far under Step Functions' input limit."""
        refs = [
            {"queue": f"q{i}", "cycle_id": f"{1762944000000 + i:013d}aaaaaaaa"}
            for i in range(MAX_RESULT_REFS - 1)
        ]
        document = _document(refs)
        body, _ = _sender(document).build_message(_item())
        carried = _message_document(body)["review_results"]
        assert len(carried) == MAX_RESULT_REFS
        assert "approve_change" not in body and "answers" not in body
        per_ref = len(json.dumps(carried)) / len(carried)
        assert per_ref < 100
        assert len(body.encode("utf-8")) < SFN_INPUT_LIMIT_BYTES // 4

    def test_the_list_is_bounded_keeping_the_newest(self):
        refs = [{"queue": "q", "cycle_id": f"c{i}"} for i in range(MAX_RESULT_REFS)]
        bounded = with_ref(refs, "last", "c-last")
        assert len(bounded) == MAX_RESULT_REFS
        assert bounded[-1] == {"queue": "last", "cycle_id": "c-last"}
        assert bounded[0]["cycle_id"] == "c1"


@pytest.mark.unit
class TestTheDocumentsRecord:
    def test_a_document_with_no_results_serialises_as_before(self):
        plain = _document().to_dict()
        assert "review_results" not in plain
        assert Document.from_dict(plain).review_results == []

    def test_the_references_round_trip(self):
        refs = [{"queue": "a", "cycle_id": CYCLE}]
        assert Document.from_dict(_document(refs).to_dict()).review_results == refs

    def test_the_compressed_wrapper_carries_the_references(self, monkeypatch):
        """The pipeline-hooks dispatcher reads the wrapper and never decompresses."""
        import boto3
        from moto import mock_aws

        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        with mock_aws():
            boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="working")
            refs = [{"queue": "a", "cycle_id": CYCLE}]
            wrapper = _document(refs).compress("working", "test")
            assert wrapper["review_results"] == refs
            assert "review_results" not in _document().compress("working", "test")

    def test_the_tracking_row_holds_references_only_when_there_are_any(self):
        service = DocumentDynamoDBService.__new__(DocumentDynamoDBService)
        expression, names, values = service._document_to_update_expressions(_document())
        assert REVIEW_RESULTS_ATTRIBUTE not in names.values()
        expression, names, values = service._document_to_update_expressions(
            _document([{"queue": "a", "cycle_id": CYCLE}])
        )
        assert values[":ReviewResults"] == [{"Queue": "a", "CycleId": CYCLE}]

    def test_the_tracking_row_reads_back(self):
        service = DocumentDynamoDBService.__new__(DocumentDynamoDBService)
        item = {
            "PK": f"doc#{KEY}",
            "SK": "none",
            "ObjectKey": KEY,
            "ObjectStatus": "COMPLETED",
            REVIEW_RESULTS_ATTRIBUTE: [{"Queue": "a", "CycleId": CYCLE}],
        }
        document = service._dynamodb_item_to_document(item)
        assert document.review_results == [{"queue": "a", "cycle_id": CYCLE}]


@pytest.mark.unit
class TestAReprocessStartsANewList:
    def test_a_reprocess_that_starts_later_clears_the_references(self):
        from idp_common.run_plan import reprocess as rp

        service = rp.ReprocessService.__new__(rp.ReprocessService)
        service._input_bucket = "in"
        service._output_bucket = "out"
        service._s3 = MagicMock()
        service._documents = MagicMock()
        service._history_store, service._history_resolved = None, True
        document = _document([{"queue": "a", "cycle_id": CYCLE}])
        answer = SimpleNamespace(start="policy_rule_validation", sections=())
        pins = rp._Pins(
            version="lending", revision=4, source="metadata", mapping_prefix=None
        )
        service._start_later(document, answer, pins)
        written = service._documents.update_document.call_args.args[0]
        assert written.review_results == []
        removed = service._documents.remove_attributes.call_args.args[1]
        assert REVIEW_RESULTS_ATTRIBUTE in removed


@pytest.mark.unit
class TestResolving:
    def test_results_are_read_oldest_first_and_a_missing_one_is_skipped(self):
        stored = {"c1": _result("c1"), "c3": _result("c3")}
        refs = [{"queue": "q", "cycle_id": c} for c in ("c1", "c2", "c3")]
        results = resolve_results(refs, lambda key, cycle: stored.get(cycle), KEY)
        assert [r["cycle_id"] for r in results] == ["c1", "c3"]


def _schema():
    text = (
        resources.files("idp_common.review_queues") / "status_object.schema.json"
    ).read_text()
    return json.loads(text)


@pytest.mark.unit
class TestStatusObject:
    def _build(self, results):
        return status_object.build_status(
            _item(state=QueueItemState.COMPLETE.value),
            ReviewStatus.COMPLETE,
            sequence=2,
            run_id="r",
            machine_ref=None,
            final_ref=None,
            now=NOW,
            results=results,
        )

    def test_with_results_it_is_1_2(self):
        obj = self._build([_result()]).dump()
        assert obj["schema_version"] == "1.2"
        assert obj["results"][0]["answers"]["approve_change"] is False
        jsonschema.validate(obj, _schema())

    def test_with_none_it_has_no_results_key(self):
        obj = self._build(None).dump()
        assert obj["schema_version"] == "1.2"
        assert "results" not in obj
        jsonschema.validate(obj, _schema())
        assert self._build([]).dump() == obj

    def test_the_schema_refuses_an_earlier_version_and_a_malformed_result(self):
        obj = self._build(None).dump()
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate({**obj, "schema_version": "1.1"}, _schema())
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate({**obj, "results": [{"queue": "q"}]}, _schema())

    def test_the_object_metadata_names_the_version_written(self):
        s3 = MagicMock()
        store = MagicMock()
        item = _item(state=QueueItemState.COMPLETE.value)
        status_object.publish(
            store,
            s3,
            "out",
            item,
            ReviewStatus.COMPLETE,
            run_id="r",
            machine_ref=None,
            final_ref=None,
            now=NOW,
            results=[_result()],
        )
        kwargs = s3.write_content.call_args.kwargs
        assert kwargs["metadata"]["review-schema-version"] == "1.2"


@pytest.mark.unit
class TestTheWrapperIsTheAuthority:
    def test_a_body_a_hook_rewrote_cannot_change_the_references(self, monkeypatch):
        import boto3
        from moto import mock_aws

        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        refs = [{"queue": "a", "cycle_id": CYCLE}]
        with mock_aws():
            s3 = boto3.client("s3", region_name="us-east-1")
            s3.create_bucket(Bucket="working")
            wrapper = _document(refs).compress("working", "test")
            # A hook rewrote the body without the references, or with forged ones.
            _, key = wrapper["s3_uri"].split("s3://working/", 1)
            for body_refs in ([], [{"queue": "forged", "cycle_id": "9" * 21}]):
                body = _document(body_refs).to_dict()
                s3.put_object(Bucket="working", Key=key, Body=json.dumps(body))
                loaded = Document.load_document(wrapper, "working")
                assert loaded.review_results == refs
            # A wrapper with none carries none, whatever the body says.
            plain = {k: v for k, v in wrapper.items() if k != "review_results"}
            assert Document.load_document(plain, "working").review_results == []
