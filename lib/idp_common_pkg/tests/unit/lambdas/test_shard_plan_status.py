# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A sharded section shows EXTRACTING while its shards run (#2569).

The single-request extraction path sets the document's status to EXTRACTING in
``extraction_function/index.handler``. A section that the plan step decides to
shard never reaches that handler: ``CheckShardMode`` routes it from
``ExtractionPlanStep`` to ``ExtractionShardMap`` and then ``ExtractionMergeStep``,
all three served by ``sfn_runtime_handler``, which wrote no status at all. The
document therefore kept the status classification left it at (CLASSIFYING) for
as long as the Map ran.

These tests load the REAL deployed handler and pin that the plan step writes
EXTRACTING through the same lightweight status-only update the single path uses,
exactly when it routes to the Map, and that it neither writes on a single-pass
plan (where ``index.handler`` decides, including its skip branch) nor fails the
plan when the write fails.
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from idp_common.config.models import IDPConfig
from idp_common.models import Document, Section, Status
from tests.unit._handler_loading import load_with_xray_stubbed

_SRC = os.path.join(
    os.path.dirname(__file__),
    "../../../../../patterns/unified/src/extraction_function",
)

shard_runtime = load_with_xray_stubbed(
    "sfn_runtime_handler_status", os.path.join(_SRC, "sfn_runtime_handler.py")
)

_EXECUTION_ARN = "arn:aws:states:us-east-1:123456789012:execution:wf:run-1"

_SHARDED_PLAN = {
    "shard_mode": True,
    "num_shards": 2,
    "shards": [
        {"shard_index": 0, "page_start": 1, "page_end": 5},
        {"shard_index": 1, "page_start": 6, "page_end": 10},
    ],
    "persist_section_id": "1",
}

_SINGLE_PASS_PLAN = {"shard_mode": False, "num_shards": 0, "shards": []}


class _Context:
    function_name = "shard-runtime"
    memory_limit_in_mb = 4096
    invoked_function_arn = (
        "arn:aws:lambda:us-east-1:123456789012:function:shard-runtime"
    )
    aws_request_id = "req-1"

    def get_remaining_time_in_millis(self):
        return 300_000


def _document() -> Document:
    return Document(
        id="doc.pdf",
        input_bucket="in",
        input_key="doc.pdf",
        output_bucket="out",
        status=Status.CLASSIFYING,
        workflow_execution_arn=_EXECUTION_ARN,
        num_pages=10,
        pages={},
        sections=[
            Section(
                section_id="1",
                classification="customs-entry",
                page_ids=[str(i) for i in range(1, 11)],
            )
        ],
    )


@pytest.fixture
def doc_service(monkeypatch):
    """The handler with config, the extraction service and DynamoDB stubbed.

    ``WORKING_BUCKET`` is empty so the document loads inline rather than from S3.
    """
    monkeypatch.setenv("WORKING_BUCKET", "")
    monkeypatch.setattr(shard_runtime, "get_config", lambda **kw: IDPConfig())
    service = MagicMock()
    monkeypatch.setattr(
        shard_runtime,
        "extraction",
        SimpleNamespace(
            ExtractionService=lambda **kw: service,
            S3ShardPersistence=lambda **kw: MagicMock(),
        ),
    )
    doc_service = MagicMock()
    monkeypatch.setattr(
        shard_runtime, "create_document_service", lambda *a, **kw: doc_service
    )
    doc_service.extraction_service = service
    return doc_service


def _plan(doc_service, plan):
    doc_service.extraction_service.plan_section_shards.return_value = dict(plan)
    event = {
        "mode": "plan",
        "execution_arn": _EXECUTION_ARN,
        "document": _document().to_dict(),
        "section_id": "1",
    }
    return shard_runtime.handler(event, _Context())


@pytest.mark.unit
def test_a_sharded_plan_sets_the_document_to_extracting(doc_service):
    result = _plan(doc_service, _SHARDED_PLAN)

    assert result["shard_mode"] is True
    doc_service.update_document_status.assert_called_once_with(
        document_id="doc.pdf",
        status=Status.EXTRACTING,
        workflow_execution_arn=_EXECUTION_ARN,
    )
    # The lightweight write, not the full-document one: this runs inside the
    # ProcessSections Map, where sections update the same record concurrently.
    assert not doc_service.update_document.called


@pytest.mark.unit
def test_a_single_pass_plan_leaves_the_status_to_the_extraction_step(doc_service):
    """``index.handler`` sets EXTRACTING for a single-pass section, and on its skip
    branch (a reprocessed section that already has output, which the planner always
    plans single-pass) deliberately does not. Writing here would override that."""
    result = _plan(doc_service, _SINGLE_PASS_PLAN)

    assert result["shard_mode"] is False
    assert not doc_service.update_document_status.called


@pytest.mark.unit
def test_a_failed_status_write_does_not_fail_the_plan(doc_service, caplog):
    """The status is a display hint. Failing the plan over it would fail the
    section, which is the single path's choice too (it logs and carries on).
    The failure is still logged, so a status stuck at CLASSIFYING is explainable
    from the shard runtime's log group."""
    doc_service.update_document_status.side_effect = RuntimeError(
        "dynamodb unreachable"
    )

    result = _plan(doc_service, _SHARDED_PLAN)

    assert result["shard_mode"] is True
    assert result["num_shards"] == 2
    assert result["section_id"] == "1"
    assert "Failed to update document status" in caplog.text
    assert "dynamodb unreachable" in caplog.text


@pytest.mark.unit
def test_the_merged_document_carries_extracting_like_the_single_path(doc_service):
    """The merge step's returned document is what the post-extraction hook reads.
    It must name the same stage the single-request path's document does, not the
    CLASSIFYING the input document arrived with."""
    seen = {}

    def _merge(document, **kwargs):
        seen["status"] = document.status
        return document

    doc_service.extraction_service.merge_section_shards.side_effect = _merge
    event = {
        "mode": "merge",
        "execution_arn": _EXECUTION_ARN,
        "document": _document().to_dict(),
        "section_id": "1",
    }

    result = shard_runtime.handler(event, _Context())

    assert seen["status"] == Status.EXTRACTING
    returned = Document.load_document(result["document"], "", None)
    assert returned.status == Status.EXTRACTING
