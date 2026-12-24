# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A cut-off extraction response that ends in a repetition loop is collapsed (#3031).

Measured on 2026-12-24 with Amazon Nova 2 Lite extracting a RealKIE invoice of 80
line items: the response ran to the 64,000-token ceiling, and its 1,021 rows held 83
distinct ones, the first 73 in order and then a block of 25 rows repeated until the
cut. Every repeated row went on to the confidence pass, which is what tripled its
tokens once Nova 2 Lite's ceiling rose from 10,000 to 64,000. The fixture below has
that shape.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from idp_common.config.models import IDPConfig
from idp_common.extraction.repetition import (
    MIN_LOOP_ROWS,
    MIN_LOOP_ROWS_FINISHED,
    MIN_PERIOD_FINISHED,
    collapse_list,
    collapse_repetition_loops,
)
from idp_common.extraction.service import ExtractionService, SectionInfo
from idp_common.extraction.sharding import estimate_tokens

pytestmark = pytest.mark.unit

ROW = {
    "type": "object",
    "properties": {
        "Description": {"type": "string"},
        "Rate": {"type": "number"},
    },
}
SCHEMA = {
    "type": "object",
    "properties": {
        "Agency": {"type": "string"},
        "LineItems": {"type": "array", "items": ROW},
    },
}


def _row(i: int) -> dict:
    return {"Description": f"PROGRAM {i:03d}", "Rate": float(100 + i)}


#: The measured shape: 73 rows in order, then a block of 25 rows (14 repeats of
#: earlier rows and 11 new ones) repeated to the cut.
UNIQUE_BEFORE_LOOP = [_row(i) for i in range(73)]
LOOP_BLOCK = [_row(i) for i in range(2, 16)] + [_row(i) for i in range(73, 84)]
DISTINCT_ROWS = 84


def _looped_rows(copies: int) -> list:
    return UNIQUE_BEFORE_LOOP + LOOP_BLOCK * copies


def _cut_off_text(copies: int = 37) -> str:
    """The response text, cut through a row as the output ceiling cuts it."""
    text = json.dumps({"Agency": "BUYING TIME", "LineItems": _looped_rows(copies)})
    return text[: text.rindex('"Rate"') + 4]


class TestCollapseList:
    def test_the_measured_loop_keeps_each_distinct_row_once(self):
        rows = _looped_rows(37)
        assert len(rows) == 998
        kept = collapse_list(rows)
        assert len(kept) == DISTINCT_ROWS
        assert kept[:73] == UNIQUE_BEFORE_LOOP
        assert kept[73:] == [_row(i) for i in range(73, 84)]

    def test_a_list_without_a_loop_is_unchanged(self):
        rows = [_row(i) for i in range(200)]
        assert collapse_list(rows) is rows

    def test_duplicates_before_the_loop_are_kept(self):
        """Two identical charges are data, not a loop."""
        head = [_row(1), _row(1), _row(2)]
        kept = collapse_list(head + [_row(50), _row(51)] * 10)
        assert kept == head + [_row(50), _row(51)]

    def test_a_few_identical_rows_at_the_end_are_not_a_loop(self):
        rows = [_row(i) for i in range(20)] + [_row(99)] * (MIN_LOOP_ROWS - 1)
        assert collapse_list(rows) is rows

    def test_the_partial_last_row_goes_with_the_loop(self):
        """Repair completes the row the cut went through with the fields it had."""
        rows = _looped_rows(10) + [{"Description": "PROGRAM 002"}]
        kept = collapse_list(rows)
        assert len(kept) == DISTINCT_ROWS
        assert {"Description": "PROGRAM 002"} not in kept

    def test_a_finished_response_needs_the_stronger_evidence(self):
        """A response the model ended itself: only a long loop of a real block."""
        # The measured finished shape: a block of 42 rows nearly four times over.
        block = [_row(i) for i in range(100, 142)]
        rows = UNIQUE_BEFORE_LOOP + block * 3 + block[:30]
        assert len(collapse_list(rows, finished=True)) == 73 + 42
        # Identical rows, however many, are never a loop in a finished response.
        same = UNIQUE_BEFORE_LOOP + [_row(99)] * 60
        assert collapse_list(same, finished=True) is same
        # A block repeated over fewer rows than the finished threshold is kept.
        short_block = [_row(i) for i in range(200, 200 + MIN_PERIOD_FINISHED)]
        short = UNIQUE_BEFORE_LOOP + short_block * (MIN_LOOP_ROWS_FINISHED // 3 - 1)
        assert len(short) - 73 < MIN_LOOP_ROWS_FINISHED
        assert collapse_list(short, finished=True) is short
        # The same short loop in a cut-off response is collapsed.
        assert len(collapse_list(short)) == 73 + MIN_PERIOD_FINISHED

    def test_nested_lists_are_collapsed_and_counted_by_path(self):
        value = {"instances": [{"Rows": _looped_rows(5)}], "Agency": "A"}
        out, removed = collapse_repetition_loops(value)
        assert len(out["instances"][0]["Rows"]) == DISTINCT_ROWS
        assert removed == {"instances[0].Rows": len(_looped_rows(5)) - DISTINCT_ROWS}
        assert out["Agency"] == "A"


def _svc() -> ExtractionService:
    cfg = IDPConfig(**{"extraction": {"mode": "simple"}})
    svc = ExtractionService(config=cfg)
    svc._reset_context()
    svc._class_schema = SCHEMA
    return svc


def _section_info() -> SectionInfo:
    return SectionInfo(
        class_label="Invoice",
        sorted_page_ids=["1"],
        page_indices=[0],
        output_bucket="out",
        output_key="d.pdf/sections/1/result.json",
        output_uri="s3://out/d.pdf/sections/1/result.json",
        start_page=1,
        end_page=1,
    )


def _invoke(text: str, stop_reason: str):
    response = {
        "response": {
            "stopReason": stop_reason,
            "output": {"message": {"role": "assistant", "content": [{"text": text}]}},
            "usage": {"inputTokens": 7750, "outputTokens": 64000},
        },
        "metering": {"Extraction/bedrock/m": {"outputTokens": 64000, "requests": 1}},
    }
    svc = _svc()
    with patch(
        "idp_common.extraction.service.bedrock.invoke_model", return_value=response
    ):
        return svc, svc._invoke_extraction_model(
            content=[{"text": "prompt"}],
            system_prompt="sys",
            section_info=_section_info(),
        )


class TestExtraction:
    def test_a_cut_off_looping_response_hands_on_each_row_once(self):
        _, result = _invoke(_cut_off_text(), "max_tokens")
        assert result.output_truncated is True
        rows = result.extracted_fields["LineItems"]
        assert len(rows) == DISTINCT_ROWS
        # The row the cut went through may or may not survive repair, so the count
        # removed is the loop's, give or take that row.
        assert set(result.repeated_rows_removed) == {"LineItems"}
        assert result.repeated_rows_removed["LineItems"] in (
            len(_looped_rows(37)) - DISTINCT_ROWS,
            len(_looped_rows(37)) + 1 - DISTINCT_ROWS,
        )

    def test_the_rows_the_confidence_pass_reads_cost_what_the_distinct_rows_do(self):
        """The token count of what assessment receives, pinned.

        Before the collapse the rows handed on were ~12 times the distinct rows'
        tokens; the bound leaves no room for the loop to come back.
        """
        _, result = _invoke(_cut_off_text(), "max_tokens")
        handed_on = estimate_tokens(json.dumps(result.extracted_fields["LineItems"]))
        distinct = estimate_tokens(
            json.dumps(UNIQUE_BEFORE_LOOP + [_row(i) for i in range(73, 84)])
        )
        looped = estimate_tokens(json.dumps(_looped_rows(37)))
        assert looped > 10 * distinct
        assert handed_on <= distinct

    def test_a_finished_response_that_loops_is_collapsed_too(self):
        """Nova 2 Lite also looped and then stopped on its own (end_turn)."""
        text = json.dumps({"Agency": "A", "LineItems": _looped_rows(5)})
        _, result = _invoke(text, "end_turn")
        assert result.output_truncated is False
        assert len(result.extracted_fields["LineItems"]) == DISTINCT_ROWS
        assert result.repeated_rows_removed == {
            "LineItems": len(_looped_rows(5)) - DISTINCT_ROWS
        }

    def test_a_finished_response_without_a_loop_is_unchanged(self):
        rows = UNIQUE_BEFORE_LOOP + [_row(1), _row(1)]
        _, result = _invoke(json.dumps({"Agency": "A", "LineItems": rows}), "end_turn")
        assert result.extracted_fields["LineItems"] == rows
        assert result.repeated_rows_removed is None

    @pytest.mark.parametrize("stop_reason", ["max_tokens", "end_turn"])
    def test_the_removal_is_reported_on_the_section(self, stop_reason):
        text = (
            _cut_off_text()
            if stop_reason == "max_tokens"
            else json.dumps({"Agency": "A", "LineItems": _looped_rows(5)})
        )
        svc, result = _invoke(text, stop_reason)
        metadata = {
            "output_truncated": result.output_truncated,
            "repeated_rows_removed": result.repeated_rows_removed,
        }
        issues = svc._build_extraction_issues(
            extracted_fields=result.extracted_fields,
            metadata=metadata,
            section_id="1",
        )
        found = [i for i in issues if i.code == svc.REPEATED_ROWS_CODE]
        assert len(found) == 1, [i.code for i in issues]
        assert found[0].severity == "warning"
        assert found[0].section_id == "1"
        assert "LineItems: " in found[0].message
        assert found[0].details["repeated_rows_removed"] == (
            result.repeated_rows_removed
        )
        assert found[0].details["output_truncated"] is (stop_reason == "max_tokens")

    def test_no_report_when_nothing_was_removed(self):
        svc, result = _invoke(json.dumps({"Agency": "A", "LineItems": []}), "end_turn")
        issues = svc._build_extraction_issues(
            extracted_fields=result.extracted_fields,
            metadata={},
            section_id="1",
        )
        assert svc.REPEATED_ROWS_CODE not in [i.code for i in issues]
