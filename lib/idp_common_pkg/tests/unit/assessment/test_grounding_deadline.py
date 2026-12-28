# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Whole-section OCR grounding stops at the invocation's deadline.

On a long section extracted by one agent, the confidence pass stopped at its own
deadline with about 110 s left, and the invocation then ran into the Lambda time
limit with no log output, so the document was lost. What runs there is OCR
grounding over every value and every page of the section: pure CPU, O(values x
lines) for each value with no verbatim OCR line, measured at about 170 s for 3,000
rows over 100 pages. These tests simulate such a section with a clock that moves
one second per matched value, so a sweep with no bound visits every value, and
pin that the sweep stops, keeps the reserve, and records a processing issue.
"""

from __future__ import annotations

import copy
from typing import Any
from unittest.mock import patch

import pytest

from idp_common.assessment import ocr_grounding
from idp_common.assessment.ocr_grounding import (
    GEOMETRY_DEADLINE_CODE,
    GROUNDING_RESERVE_SECONDS,
    GroundingOutcome,
    ground_assessment_geometry,
)
from idp_common.assessment.repeated_text_confidence import (
    reconcile_repeated_text_confidence,
)
from idp_common.models import Document, Section

pytestmark = pytest.mark.unit

ROWS = 3000
_CLASS = {
    "$id": "Remittance",
    "type": "object",
    "properties": {
        "payments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "reference": {"type": "string"},
                    "amount": {"type": "string"},
                },
            },
        }
    },
}


def _extraction() -> dict[str, Any]:
    return {
        "payments": [
            {"reference": f"INV-{i}", "amount": f"{i}.00"} for i in range(ROWS)
        ]
    }


def _assessment() -> dict[str, Any]:
    leaf = {"confidence": 0.9, "confidence_reason": "r", "confidence_threshold": 0.8}
    return {
        "payments": [
            {"reference": dict(leaf), "amount": dict(leaf)} for _ in range(ROWS)
        ]
    }


def _page_data() -> dict[int, dict[str, Any]]:
    return {
        1: {
            "geometryAvailable": True,
            "lines": [
                {
                    "text": "INV-0",
                    "confidence": 99.0,
                    "geometry": {
                        "boundingBox": {
                            "left": 0.1,
                            "top": 0.1,
                            "width": 0.1,
                            "height": 0.01,
                        }
                    },
                }
            ],
        }
    }


class _Clock:
    """A clock that moves one second for every value matched."""

    def __init__(self) -> None:
        self.now = 1_000_000.0
        self.matches = 0

    def time(self) -> float:
        return self.now

    def match(self, *args: Any, **kwargs: Any) -> None:
        self.matches += 1
        self.now += 1.0
        return None


def test_grounding_stops_at_its_deadline_and_counts_what_it_left():
    clock = _Clock()
    outcome = GroundingOutcome()
    with (
        patch.object(ocr_grounding.time, "time", clock.time),
        patch.object(ocr_grounding, "match_value_to_geometry", clock.match),
    ):
        ground_assessment_geometry(
            _assessment(),
            _extraction(),
            _page_data(),
            "ocr_only",
            _CLASS,
            deadline_epoch=clock.now + 10,
            outcome=outcome,
        )
    assert outcome.stopped_at_deadline
    assert clock.matches == 10
    assert outcome.leaves_grounded == 10
    assert outcome.leaves_left == 2 * ROWS - 10


def test_without_a_deadline_every_leaf_is_grounded():
    clock = _Clock()
    outcome = GroundingOutcome()
    with (
        patch.object(ocr_grounding.time, "time", clock.time),
        patch.object(ocr_grounding, "match_value_to_geometry", clock.match),
    ):
        ground_assessment_geometry(
            _assessment(),
            _extraction(),
            _page_data(),
            "ocr_only",
            _CLASS,
            outcome=outcome,
        )
    assert not outcome.stopped_at_deadline
    assert clock.matches == 2 * ROWS
    assert outcome.leaves_left == 0


def _service():
    from idp_common.extraction.service import ExtractionService

    svc = ExtractionService(
        region="us-west-2",
        config={
            "extraction": {
                "model": "us.amazon.nova-pro-v1:0",
                "geometry": {"mode": "ocr_only"},
            },
            "classes": [_CLASS],
        },
    )
    svc._class_schema = _CLASS
    svc._integrated_assessment_enabled = lambda: False  # type: ignore[method-assign]
    return svc


def _section_info():
    from idp_common.extraction.service import SectionInfo

    return SectionInfo(
        class_label="Remittance",
        sorted_page_ids=["1"],
        page_indices=[0],
        output_bucket="out",
        output_key="d.pdf/sections/1/result.json",
        output_uri="s3://out/d.pdf/sections/1/result.json",
        start_page=1,
        end_page=1,
    )


def test_a_large_single_agent_section_keeps_the_reserve_and_records_why():
    """The extraction step's post-merge sweep is bounded by the invocation deadline
    less the reserve, and the section is told why its boxes are missing."""
    from idp_common.assessment.batching import enrich_assessment_with_thresholds

    svc = _service()
    clock = _Clock()
    # The confidence pass stopped with 110 s of the invocation left.
    svc._assessment_deadline_epoch = clock.now + 110
    enriched, alerts = enrich_assessment_with_thresholds(_assessment(), _CLASS, 0.8)
    section = Section(section_id="1", classification="Remittance", page_ids=["1"])
    metadata: dict[str, Any] = {}
    with (
        patch.object(ocr_grounding.time, "time", clock.time),
        patch.object(ocr_grounding, "match_value_to_geometry", clock.match),
        patch(
            "idp_common.assessment.ocr_grounding.load_page_ocr_data",
            return_value=_page_data(),
        ),
    ):
        svc._attach_explainability(
            output_metadata=metadata,
            merged_assessment=enriched,
            merged_assessment_alerts=alerts,
            extracted_fields=copy.deepcopy(_extraction()),
            document=Document(id="d", input_key="d.pdf"),
            section=section,
            section_info=_section_info(),
        )
    # Grounding used the time down to the reserve and no more.
    assert clock.matches == 110 - GROUNDING_RESERVE_SECONDS
    assert svc._assessment_deadline_epoch - clock.now == GROUNDING_RESERVE_SECONDS
    outcome = svc._grounding_outcome
    assert outcome is not None and outcome.stopped_at_deadline
    assert outcome.leaves_left == 2 * ROWS - clock.matches
    # Every confidence score is kept.
    assert len(svc._grounded_assessment["payments"]) == ROWS

    from idp_common.assessment.ocr_grounding import geometry_deadline_issue

    issue = geometry_deadline_issue(outcome, "1")
    assert issue.code == GEOMETRY_DEADLINE_CODE
    assert issue.severity == "warning"
    assert issue.details["leaves_left"] == outcome.leaves_left


def test_reconciliation_reads_the_lines_once_not_once_per_leaf():
    """The repeated-text pass after grounding indexed every line of the section per
    leaf, the same quadratic shape; it now builds the index once."""
    assessment = _assessment()
    for row in assessment["payments"]:
        for leaf in row.values():
            leaf["geometry"] = [
                {
                    "boundingBox": {
                        "left": 0.1,
                        "top": 0.1,
                        "width": 0.1,
                        "height": 0.01,
                    },
                    "page": 1,
                }
            ]
    calls = {"n": 0}
    real = __import__(
        "idp_common.assessment.repeated_text_confidence", fromlist=["_verbatim_index"]
    )._verbatim_index

    def counting(page_data_by_page):
        calls["n"] += 1
        return real(page_data_by_page)

    with patch(
        "idp_common.assessment.repeated_text_confidence._verbatim_index", counting
    ):
        reconcile_repeated_text_confidence(assessment, _extraction(), _page_data())
    assert calls["n"] == 1
