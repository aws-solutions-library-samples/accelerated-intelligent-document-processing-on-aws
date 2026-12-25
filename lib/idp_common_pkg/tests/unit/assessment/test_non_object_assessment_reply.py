# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A confidence reply that is valid JSON but not an object assesses nothing.

Two places read a reply as a per-field dict:

- ``AssessmentService.assess_results`` parses the model's text with
  ``json.loads``. A bare number, string or ``null``, or a one-element array
  holding one, parses cleanly, and ``_finalize_assessment`` then raised
  ``AttributeError`` on ``.items()``, failing the section rather than taking the
  unparseable-reply path every other malformed reply takes.
- ``_assess_slice_adaptive`` reads ``enhanced.get(big_field)`` off whatever the
  service returned, after a reconcile that passes a non-dict through unchanged.
  ``assess_results_batched`` accepts any object with ``assess_results``, so a
  service returning a non-dict ``enhanced_assessment`` raised there too.
"""

from __future__ import annotations

import copy
import logging
from unittest.mock import patch

import pytest

from idp_common.assessment.batching import (
    _assess_slice_adaptive,
    _rows_only_reconciler,
    assess_results_batched,
)
from idp_common.assessment.service import AssessmentCoreResult, AssessmentService

pytestmark = pytest.mark.unit

_CONFIG = {
    "classes": [
        {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": "invoice",
            "x-aws-idp-document-type": "invoice",
            "type": "object",
            "properties": {
                "InvoiceTotal": {"type": "string"},
                "InvoiceDate": {"type": "string"},
            },
        }
    ],
    "assessment": {
        "model": "anthropic.claude-3-sonnet-20240229-v1:0",
        "system_prompt": "You are a document assessment assistant.",
        "task_prompt": (
            "Assess {DOCUMENT_CLASS}: {ATTRIBUTE_NAMES_AND_DESCRIPTIONS} "
            "{EXTRACTION_RESULTS} {DOCUMENT_TEXT}"
        ),
    },
}

SCALAR_JSON_REPLIES = ["0.9", '"high"', "null", "[5]", '["x"]', "```json\n0.9\n```"]


@pytest.mark.parametrize("text", SCALAR_JSON_REPLIES)
def test_a_non_object_reply_takes_the_unparseable_reply_path(text):
    svc = AssessmentService(region="us-west-2", config=copy.deepcopy(_CONFIG))
    response = {
        "response": {
            "stopReason": "end_turn",
            "output": {"message": {"content": [{"text": text}]}},
        },
        "metering": {},
    }
    results = {"InvoiceTotal": "12.00", "InvoiceDate": "2024-01-01"}
    with (
        patch(
            "idp_common.assessment.service.bedrock.invoke_model",
            return_value=response,
        ),
        patch(
            "idp_common.assessment.service.bedrock.extract_text_from_response",
            return_value=text,
        ),
    ):
        core = svc.assess_results(
            class_label="invoice",
            extraction_results=results,
            document_text="t",
            page_images=[],
        )
    assert core.parsing_succeeded is False
    assert set(core.enhanced_assessment) == set(results)
    for leaf in core.enhanced_assessment.values():
        assert leaf["confidence"] == 0.5


def _rows(n: int) -> list[dict]:
    return [{"date": f"2024-01-{i + 1:02d}", "amount": f"{i}.00"} for i in range(n)]


@pytest.mark.parametrize("returned", [None, [], "text", 0.9])
def test_a_slice_whose_service_returns_a_non_dict_is_unassessed(returned, caplog):
    rows = _rows(3)

    def one_call(_results):
        return AssessmentCoreResult(enhanced_assessment=returned)

    stats = {"truncated_calls": 0, "splits": 0}
    with caplog.at_level(logging.WARNING, logger="idp_common.assessment.batching"):
        out = _assess_slice_adaptive(
            one_call,
            base_results={"Total": "1.00", "Transactions": rows},
            big_field="Transactions",
            rows=rows,
            reconcile=_rows_only_reconciler(None),
            stats=stats,
        )
    assert out["rows"] == []
    assert out["scalars"] == {}
    assert "treating the slice as unassessed" in caplog.text


class _NonDictService:
    """A duck-typed confidence service whose reply carries no object."""

    def assess_results(self, **_kw):
        return AssessmentCoreResult(enhanced_assessment=None, parsing_succeeded=False)


def test_a_batched_list_keeps_every_row_when_the_service_returns_a_non_dict():
    rows = _rows(6)
    out = assess_results_batched(
        _NonDictService(),
        class_label="invoice",
        extraction_results={"Total": "1.00", "Transactions": rows},
        document_text="t",
        page_images=[],
        batch_size=2,
        max_retries=0,
        geometry_mode="off",
    )
    assert len(out["assessment"]["Transactions"]) == len(rows)
