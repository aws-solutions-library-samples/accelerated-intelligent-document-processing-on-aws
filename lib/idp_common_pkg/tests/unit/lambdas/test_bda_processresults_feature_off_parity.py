# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Feature-off parity for the BDA-mode ProcessResults handler (IDP-0002).

Each case runs the real handler in
``patterns/unified/src/bda_processresults_function`` through one of its two
return paths (the main BDA path and ``handle_skip_bda``) and compares the
response and every ``update_document`` write with a golden captured **before**
the review-queues change.

Replaced, and so outside the comparison: the page-image renderer, the BDA output
copiers (``process_bda_sections`` / ``process_bda_pages``, which here set the
sections directly), the S3 downloads (``download_json`` / ``download_decimal`` /
the job-metadata ``get_object``) and ``metrics.put_metric``. Dropped values:
none; the DynamoDB HITL rows are skipped by ``DB_NAME=""``.
"""

from __future__ import annotations

import io
import json
import os
from unittest.mock import MagicMock

import pytest

from idp_common.config.models import IDPConfig
from idp_common.models import Document, ProcessingIssue, Section, Status
from tests.unit.lambdas._goldens import load_handler, normalise, read_golden, snapshot

HANDLER_DIR = "bda_processresults"
bda_index = load_handler(
    "bda_processresults_parity_index",
    "bda_processresults_function/index.py",
    extra_modules={"pypdfium2": MagicMock()},
)

CASES = (
    "alerts_hitl_on",
    "blueprint_only_hitl_on",
    "skip_bda_path",
    "no_trigger",
)

_ALERT = {
    "attribute_name": "InvoiceTotal",
    "confidence": 0.62,
    "confidence_threshold": 0.8,
}
_EXEC = "arn:aws:states:us-east-1:111122223333:execution:sm:exec-1"


def _config(hitl_enabled: bool = True) -> IDPConfig:
    return IDPConfig.model_validate(
        {"hitl": {"enabled": hitl_enabled, "confidence_threshold": 0.8}}
    )


def _custom_output(field_confidence: float, bp_confidence: float) -> dict:
    return {
        "matched_blueprint": {"name": "invoice-bp", "confidence": bp_confidence},
        "split_document": {"page_indices": [0]},
        "document_class": {"type": "invoice"},
        "explainability_info": [
            {
                "InvoiceTotal": {
                    "value": "12.00",
                    "confidence": field_confidence,
                    "geometry": [{"page": 1}],
                }
            }
        ],
        "inference_result": {"InvoiceTotal": "12.00"},
    }


def _stored_document(alerts: list) -> Document:
    return Document(
        id="folder/inv.pdf",
        input_bucket="in",
        input_key="folder/inv.pdf",
        output_bucket="out",
        status=Status.POSTPROCESSING,
        num_pages=1,
        config_version="default",
        sections=[
            Section(
                section_id="1",
                classification="invoice",
                page_ids=["1"],
                extraction_result_uri="s3://out/folder/inv.pdf/sections/1/result.json",
                confidence_threshold_alerts=list(alerts),
            )
        ],
    )


def _main_event() -> dict:
    return {
        "BDAResponse": {
            "job_detail": {
                "input_s3_object": {"name": "folder/inv.pdf", "s3_bucket": "in"},
                "output_s3_location": {"s3_bucket": "bda", "name": "jobs/j1/0"},
            }
        },
        "execution_arn": _EXEC,
    }


def _case(case_id: str):
    """Return (config, event, custom_output or None)."""
    if case_id == "alerts_hitl_on":
        return _config(), _main_event(), _custom_output(0.62, 0.95)
    if case_id == "blueprint_only_hitl_on":
        return _config(), _main_event(), _custom_output(0.97, 0.55)
    if case_id == "no_trigger":
        return _config(), _main_event(), _custom_output(0.97, 0.95)
    if case_id == "skip_bda_path":
        return (
            _config(),
            {
                "skip_bda": True,
                "document": _stored_document([_ALERT]).to_dict(),
                "execution_arn": _EXEC,
            },
            None,
        )
    raise KeyError(case_id)


def run_case(
    case_id: str,
    review_store=None,
    existing_issues=None,
    written=None,
    existing_markers=None,
) -> dict:
    """Run one case against the real handler and return the normalised outcome."""
    config, event, custom_output = _case(case_id)
    patches = []

    def _set(target, name, value):
        patches.append((target, name, getattr(target, name, None)))
        setattr(target, name, value)

    existing = _stored_document([])
    existing.sections = []
    if existing_issues is not None:
        existing.processing_issues = list(existing_issues)
    for name, value in (existing_markers or {}).items():
        setattr(existing, name, value)
    doc_service = MagicMock()
    doc_service.get_document.return_value = existing
    update_calls: list = []

    def _update(d):
        update_calls.append(snapshot(d))
        if written is not None:
            written.append(d)

    doc_service.update_document.side_effect = _update

    def _sections(
        bucket, prefix, output_bucket, object_key, document, threshold, cfg, **_kw
    ):
        document.sections = [
            Section(
                section_id="1",
                classification="invoice",
                page_ids=["1"],
                extraction_result_uri="s3://out/folder/inv.pdf/sections/1/result.json",
            )
        ]
        document.num_pages = 1
        return document

    s3_client = MagicMock()
    job_metadata = {
        "output_metadata": [
            {
                "segment_metadata": [
                    {
                        "custom_output_status": "MATCH",
                        "custom_output_path": "s3://bda/jobs/j1/0/custom_output/0/result.json",
                        "standard_output_path": "s3://bda/jobs/j1/0/standard_output/0/result.json",
                    }
                ]
            }
        ]
    }
    s3_client.get_object.side_effect = lambda **kw: {
        "Body": io.BytesIO(json.dumps(job_metadata).encode())
    }

    env = {"WORKING_BUCKET": "", "DB_NAME": "", "OUTPUT_BUCKET": ""}
    old_env = {k: os.environ.get(k) for k in env}
    try:
        os.environ.update(env)
        _set(bda_index, "get_config", lambda **kw: config)
        _set(bda_index, "create_document_service", lambda *a, **kw: doc_service)
        _set(bda_index, "create_pdf_page_images", lambda *a, **kw: 1)
        _set(bda_index, "process_bda_sections", _sections)
        _set(bda_index, "process_bda_pages", lambda *a, **kw: a[4])
        _set(bda_index, "s3_client", s3_client)
        _set(bda_index, "download_json", lambda b, k: custom_output)
        _set(bda_index, "download_decimal", lambda b, k: custom_output)
        _set(bda_index.metrics, "put_metric", lambda *a, **kw: None)
        if review_store is not None and hasattr(bda_index, "_REVIEW_STORE"):
            _set(bda_index, "_REVIEW_STORE", review_store)
        response = bda_index.handler(event, None)
    finally:
        for target, name, value in reversed(patches):
            setattr(target, name, value)
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return normalise({"response": response, "update_document_calls": update_calls})


@pytest.mark.unit
class TestFeatureOffParity:
    @pytest.mark.parametrize("case_id", CASES)
    def test_case(self, case_id):
        assert run_case(case_id) == read_golden(HANDLER_DIR, case_id)


@pytest.mark.unit
def test_the_rows_ingest_issue_survives_the_rebuilt_document():
    """#597: this handler builds a fresh Document, and the whole-document write
    recomputes ProcessingIssueCount from it, so the ingest issue the row holds
    has to be carried across or the list badge drops it while its text stays."""
    issue = ProcessingIssue(
        stage="ingest",
        severity="warning",
        code="config_prefix_mapping_lookup_failed",
        message="The configuration prefix mappings could not be read.",
    )
    written: list = []
    run_case("no_trigger", existing_issues=[issue], written=written)
    assert written, "the handler made no whole-document write"
    final = written[-1]
    assert [i.code for i in final.processing_issues] == [
        "config_prefix_mapping_lookup_failed"
    ]
    assert final.processing_issue_count >= 1


@pytest.mark.unit
@pytest.mark.parametrize(
    "markers",
    [
        {"test_set_id": "realkie-20", "submission_source": "test-studio"},
        {"test_set_id": "realkie-20", "submission_source": None},
    ],
    ids=["source-and-set", "set-only"],
)
def test_a_test_studio_document_stays_one_through_blueprint_results(markers):
    """A Blueprint mode Test Studio document must reach review routing as one.

    This handler builds a fresh Document, and review routing recognises a Test
    Studio document first from that document's markers (its later check reads the
    run's folder). Before that second check existed, a Blueprint mode Test Studio
    document without the markers read as production work and, with review on, was
    held (#3029); the markers also keep the rebuilt document a test-run one.
    """
    from idp_common.review_queues import routing_step

    written: list = []
    outcome = run_case("alerts_hitl_on", written=written, existing_markers=markers)
    assert written, "the handler made no whole-document write"
    final = written[-1]
    assert final.test_set_id == markers["test_set_id"]
    assert final.submission_source == markers["submission_source"]
    returned = outcome["response"]["document"]
    assert returned, "the handler returned no document"

    decision = routing_step.decide(
        final,
        _config(hitl_enabled=True),
        mode="bda",
        execution_arn=_EXEC,
        run_plan=None,
        store=MagicMock(),
    )
    assert (decision.decision, decision.reason) == (
        "continue",
        routing_step.REASON_TEST_STUDIO,
    )


@pytest.mark.unit
def test_a_production_document_carries_no_test_run_marker():
    """The row of a production document has none, and none is invented."""
    written: list = []
    run_case("alerts_hitl_on", written=written, existing_markers={})
    final = written[-1]
    assert final.test_set_id is None
    assert final.submission_source is None
