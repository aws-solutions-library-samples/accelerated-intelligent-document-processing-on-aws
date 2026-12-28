# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Assessment Lambda: running out of time must not fail a saved extraction (#2568).

A section with a large extraction could run the confidence pass into the
function's 900 s timeout. A Lambda killed on its timeout raises nothing, so the
#901 degrade in the handler never ran, the state machine retried the identical
work into the same timeout, and the document ended FAILED with its extraction
already written to S3.

Two halves, both driven through the REAL handler module here:

1. **The hard stop.** The handler runs the pass on a worker thread and stops
   waiting ``_HARD_STOP_RESERVE_SECONDS`` before the deadline. A pass still
   running then is abandoned and the section degraded from a copy taken before
   the pass started, so the worker's in-place mutations cannot leak into the
   response. A pass that raises — including a builtin ``TimeoutError``, which is
   the same class as ``concurrent.futures.TimeoutError`` — is NOT a hard stop.
2. **``RecordAssessmentTimeoutStep``.** When the function was killed anyway, the
   state machine's Catch re-invokes it with ``assessment_timed_out``; that branch
   makes no model call and degrades the section, unless the killed invocation had
   already written the section's scores.

The state-machine wiring itself is asserted in
``patterns/unified/tests/test_assessment_timeout_catch.py``.
"""

from __future__ import annotations

import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from idp_common.assessment import batching
from idp_common.assessment.degradation import AssessmentTimedOut
from idp_common.models import Document, Section, Status
from idp_common.utils.transient_errors import TransientError
from tests.unit._handler_loading import load_with_xray_stubbed

_INDEX_PATH = os.path.join(
    os.path.dirname(__file__),
    "../../../../../patterns/unified/src/assessment_function/index.py",
)

assessment_index = load_with_xray_stubbed("assessment_index_timeout", _INDEX_PATH)

_EXTRACTION_URI = "s3://out/doc.pdf/1/result.json"
_CODE = "assessment_failed_confidence_unavailable"


def _document() -> Document:
    return Document(
        id="doc.pdf",
        input_bucket="in",
        input_key="doc.pdf",
        output_bucket="out",
        status=Status.EXTRACTING,
        sections=[
            Section(
                section_id="1",
                classification="insurance-schedule",
                page_ids=["1"],
                extraction_result_uri=_EXTRACTION_URI,
            )
        ],
    )


class _Context:
    function_name = "assessment"
    memory_limit_in_mb = 1024
    invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:assessment"
    aws_request_id = "req-1"

    def __init__(self, remaining_seconds: float = 300.0):
        self._deadline = time.time() + remaining_seconds

    def get_remaining_time_in_millis(self):
        return int(max(0.0, self._deadline - time.time()) * 1000)


@pytest.fixture
def wired(monkeypatch):
    """The handler with every outbound dependency stubbed."""
    monkeypatch.setenv("WORKING_BUCKET", "")
    monkeypatch.setattr(assessment_index, "get_config", lambda **kw: MagicMock())
    doc_service = MagicMock()
    monkeypatch.setattr(
        assessment_index, "create_document_service", lambda *a, **kw: doc_service
    )
    doc_service.stored = {"inference_result": {"autos": [{"vin": "1"}]}}
    monkeypatch.setattr(
        assessment_index.s3, "get_json_content", lambda uri: dict(doc_service.stored)
    )
    doc_service.result_writes = []
    monkeypatch.setattr(
        assessment_index.s3,
        "write_content",
        lambda content, bucket, key, **kw: doc_service.result_writes.append(content),
    )
    return doc_service


def _install_service(monkeypatch, service):
    monkeypatch.setattr(
        assessment_index,
        "assessment",
        SimpleNamespace(AssessmentService=lambda **kw: service),
    )


def _issue_codes(result):
    doc = Document.from_dict(result["document"])
    return [pi.code for pi in doc.sections[0].processing_issues], doc


# --------------------------------------------------------------------------- #
# The hard stop
# --------------------------------------------------------------------------- #


class _StuckPass:
    """A pass that mutates the document, then blocks until released."""

    def __init__(self):
        self.release = threading.Event()
        self.abandon_event = None
        self.finished = threading.Event()

    def process_document_section(
        self, document, section_id, deadline_epoch=None, abandon_event=None
    ):
        self.abandon_event = abandon_event
        # What a real pass does in place before it returns.
        document.sections[0].confidence_threshold_alerts = [{"from": "worker"}]
        self.release.wait(30)
        self.finished.set()
        return document


def test_a_pass_still_running_at_the_hard_stop_is_degraded_not_waited_for(
    wired, monkeypatch
):
    stuck = _StuckPass()
    _install_service(monkeypatch, stuck)
    remaining = assessment_index._HARD_STOP_RESERVE_SECONDS + 0.5
    event = {"document": _document().to_dict(), "section_id": "1"}
    try:
        started = time.time()
        result = assessment_index.handler(event, _Context(remaining))
        elapsed = time.time() - started
    finally:
        stuck.release.set()

    # It returned at the hard stop, with the function's reserve still in hand,
    # rather than waiting on the pass (which would have waited 30 s here).
    assert elapsed < 5.0, elapsed
    assert stuck.abandon_event is not None and stuck.abandon_event.is_set()

    codes, doc = _issue_codes(result)
    assert codes == [_CODE]
    issue = doc.sections[0].processing_issues[0]
    assert issue.severity == "error"
    assert "time limit" in issue.message
    assert issue.root_cause.startswith("AssessmentTimedOut:")
    assert doc.status != Status.FAILED
    assert doc.sections[0].extraction_result_uri == _EXTRACTION_URI
    # The degrade worked on the pre-pass copy: nothing the worker wrote leaked in.
    assert not doc.sections[0].confidence_threshold_alerts
    # Persisted where the UI reads it, and marked in the Processing Report.
    wired.update_document_section.assert_called_once()
    assert wired.result_writes, "the extraction result was not marked"
    written = wired.result_writes[-1]
    assert [pi["code"] for pi in written["metadata"]["processing_issues"]] == [_CODE]
    assert written["inference_result"] == {"autos": [{"vin": "1"}]}


def test_a_pass_that_finishes_in_time_is_returned_as_before(wired, monkeypatch):
    service = MagicMock()
    returned = _document()
    returned.sections[0].confidence_threshold_alerts = [{"attribute_name": "vin"}]
    service.process_document_section.return_value = returned
    _install_service(monkeypatch, service)

    result = assessment_index.handler(
        {"document": _document().to_dict(), "section_id": "1"}, _Context(300.0)
    )

    codes, doc = _issue_codes(result)
    assert codes == []
    assert doc.sections[0].confidence_threshold_alerts == [{"attribute_name": "vin"}]
    kwargs = service.process_document_section.call_args.kwargs
    assert kwargs["deadline_epoch"] is not None
    assert isinstance(kwargs["abandon_event"], threading.Event)
    assert not kwargs["abandon_event"].is_set()


def test_the_pass_s_own_timeout_error_is_not_mistaken_for_the_hard_stop(
    wired, monkeypatch
):
    """A socket read timeout raised by the pass is transient and is retried.

    ``concurrent.futures.TimeoutError`` IS the builtin ``TimeoutError``, so a
    handler that caught it around ``future.result()`` would read the pass's own
    read timeout as the hard stop and degrade a section a retry would have scored.
    """
    service = MagicMock()
    service.process_document_section.side_effect = TimeoutError("read timed out")
    _install_service(monkeypatch, service)

    with pytest.raises(TransientError):
        assessment_index.handler(
            {"document": _document().to_dict(), "section_id": "1"}, _Context(300.0)
        )
    wired.update_document_section.assert_not_called()


def test_no_known_deadline_runs_the_pass_inline(wired, monkeypatch):
    """Without a deadline there is no hard stop and no thread."""
    seen = {}

    class _Inline:
        def process_document_section(self, document, section_id, deadline_epoch=None):
            seen["thread"] = threading.current_thread()
            return document

    _install_service(monkeypatch, _Inline())

    class _NoContext(_Context):
        def get_remaining_time_in_millis(self):
            raise RuntimeError("no context")

    assessment_index.handler(
        {"document": _document().to_dict(), "section_id": "1"}, _NoContext()
    )
    assert seen["thread"] is threading.main_thread()


def test_the_pass_is_given_the_deadline_the_handler_stops_waiting_at(
    wired, monkeypatch
):
    """The pass and the retry ladders read the function's deadline less the reserve.

    Two things follow, and both are asserted. A pass that stops on its own guard
    does so before the handler would stop waiting for it, so it keeps its partial
    scores rather than having them discarded by the hard stop. And once the hard
    stop has passed, that deadline is in the past, so the abandoned pass's dispatch
    guard and the Bedrock retry gate both refuse, rather than starting model calls
    whose results nobody will read.
    """
    from idp_common import lambda_deadline

    seen = {}

    class _Recording:
        def process_document_section(
            self, document, section_id, deadline_epoch=None, abandon_event=None
        ):
            seen["pass"] = deadline_epoch
            seen["published"] = lambda_deadline.get_lambda_deadline_epoch()
            return document

    _install_service(monkeypatch, _Recording())
    context = _Context(300.0)
    assessment_index.handler(
        {"document": _document().to_dict(), "section_id": "1"}, context
    )

    expected = context._deadline - assessment_index._HARD_STOP_RESERVE_SECONDS
    assert seen["pass"] == pytest.approx(expected, abs=1.0)
    assert seen["published"] == seen["pass"]

    # Past that deadline (the hard stop), nothing new may start.
    past = time.time() - 0.1
    assert not batching._deadline_allows(past, 0.0)
    lambda_deadline.set_lambda_deadline_epoch(past)
    try:
        assert lambda_deadline.attempt_cannot_finish(0.001, "probe")
    finally:
        lambda_deadline.set_lambda_deadline_epoch(None)


# --------------------------------------------------------------------------- #
# RecordAssessmentTimeoutStep
# --------------------------------------------------------------------------- #


def _timed_out_event(**extra):
    return {
        "document": _document().to_dict(),
        "section_id": "1",
        "assessment_timed_out": True,
        "timeout_error": {
            "Error": "Sandbox.Timedout",
            "Cause": "Task timed out after 900.00 seconds",
        },
        **extra,
    }


def test_the_timed_out_branch_degrades_without_running_a_pass(wired, monkeypatch):
    service = MagicMock()
    _install_service(monkeypatch, service)

    result = assessment_index.handler(_timed_out_event(), _Context(300.0))

    service.process_document_section.assert_not_called()
    assert result["section_id"] == "1"
    codes, doc = _issue_codes(result)
    assert codes == [_CODE]
    issue = doc.sections[0].processing_issues[0]
    assert "Sandbox.Timedout" in issue.root_cause
    assert "time limit" in issue.message
    assert doc.status != Status.FAILED
    wired.update_document_section.assert_called_once()
    assert [
        pi["code"] for pi in wired.result_writes[-1]["metadata"]["processing_issues"]
    ] == [_CODE]


def test_the_timed_out_branch_keeps_scores_the_killed_invocation_wrote(
    wired, monkeypatch
):
    """A result already holding explainability_info is the ordinary skip."""
    wired.stored = {
        "inference_result": {"autos": [{"vin": "1"}]},
        "explainability_info": [{"autos": [{"vin": {"confidence": 0.9}}]}],
    }
    service = MagicMock()
    _install_service(monkeypatch, service)

    result = assessment_index.handler(_timed_out_event(), _Context(300.0))

    service.process_document_section.assert_not_called()
    codes, _doc = _issue_codes(result)
    assert codes == []
    assert wired.result_writes == []


def test_an_abandoned_pass_does_not_rewrite_the_extraction_result():
    """The service checks the abandon event before its one write."""
    import json
    from unittest.mock import patch

    from idp_common.assessment.service import AssessmentService
    from idp_common.models import Page

    doc = _document()
    doc.sections[0].classification = "invoice"
    doc.pages["1"] = Page(
        page_id="1",
        image_uri="s3://in/doc.pdf/pages/1/image.jpg",
        parsed_text_uri="s3://in/doc.pdf/pages/1/parsed.txt",
    )
    config = {
        "classes": [
            {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "$id": "invoice",
                "x-aws-idp-document-type": "invoice",
                "type": "object",
                "properties": {"invoice_number": {"type": "string"}},
            }
        ],
        "extraction": {"geometry": {"mode": "off"}},
        "assessment": {
            "model": "anthropic.claude-3-sonnet-20240229-v1:0",
            "system_prompt": "You are a document assessment assistant.",
            "task_prompt": (
                "Assess {DOCUMENT_CLASS}: {ATTRIBUTE_NAMES_AND_DESCRIPTIONS} "
                "{EXTRACTION_RESULTS} {DOCUMENT_TEXT}"
            ),
        },
    }
    extraction = {
        "document_class": {"type": "invoice"},
        "inference_result": {"invoice_number": "INV-1"},
        "metadata": {"parsing_succeeded": True},
    }
    response = {
        "response": {
            "stopReason": "end_turn",
            "output": {
                "message": {
                    "content": [
                        {"text": json.dumps({"invoice_number": {"confidence": 0.9}})}
                    ]
                }
            },
        },
        "metering": {},
    }
    svc = AssessmentService(region="us-west-2", config=config)
    abandon = threading.Event()
    abandon.set()
    with (
        patch("idp_common.s3.get_json_content", return_value=extraction),
        patch("idp_common.s3.get_text_content", return_value="Page 1 text"),
        patch("idp_common.image.prepare_image", return_value=b"img"),
        patch("idp_common.bedrock.invoke_model", return_value=response) as invoke,
        patch("idp_common.s3.write_content") as write,
        patch("idp_common.metrics.put_metric"),
    ):
        with pytest.raises(AssessmentTimedOut):
            svc.process_document_section(doc, "1", abandon_event=abandon)
        assert invoke.called, "the pass must have run up to the write"
        write.assert_not_called()

        # And with the event clear, the same pass does write.
        svc.process_document_section(_copy(doc), "1", abandon_event=threading.Event())
        write.assert_called_once()


def _copy(doc):
    return Document.from_dict(doc.to_dict())
