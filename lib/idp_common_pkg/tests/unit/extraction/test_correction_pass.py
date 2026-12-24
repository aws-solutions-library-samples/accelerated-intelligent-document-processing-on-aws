# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""#2876: the opt-in correction pass after a sharded Advanced extraction.

One more agent receives the merged result, its empty fields and the merge's
conflicts, and returns corrections only. A correction that would remove a value,
rewrite a row or point nowhere is rejected; a corrected result the schema rejects is
discarded whole; the pass is bounded by the invocation's deadline; and the values it
changed are re-scored for confidence.
"""

from __future__ import annotations

import time
from typing import Any
from unittest.mock import patch

import pytest
from pydantic import BaseModel

from idp_common import lambda_deadline
from idp_common.config.models import AgenticConfig, IDPConfig
from idp_common.extraction import correction_pass as cp
from idp_common.extraction.correction_pass import (
    Correction,
    CorrectionPassResult,
    apply_corrections,
    empty_paths,
    resolve_path,
)
from idp_common.extraction.service import ExtractionService, SectionInfo
from idp_common.models import Document

pytestmark = pytest.mark.unit


class Row(BaseModel):
    ref: str | None = None
    amount: float | None = None


class Report(BaseModel):
    total: float | None = None
    well: str | None = None
    rows: list[Row] = []


MERGED: dict[str, Any] = {
    "total": None,
    "well": "A-1",
    "rows": [{"ref": "r1", "amount": 10.0}, {"ref": "r2", "amount": None}],
}


def _c(path: str, value: Any) -> Correction:
    return Correction(path=path, value=value, reason="page 3")


class TestApplyingCorrections:
    def test_off_by_default(self):
        assert AgenticConfig().correction_pass.enabled is False
        assert IDPConfig().extraction.agentic.correction_pass.model_id == ""

    def test_empty_paths_lists_nulls_empty_strings_and_empty_lists(self):
        assert empty_paths({"a": None, "b": "", "c": [], "d": [{"e": None}]}) == [
            "a",
            "b",
            "c",
            "d[0].e",
        ]

    def test_paths_resolve_by_index_and_by_row_key(self):
        assert resolve_path(MERGED, "rows[1].amount") == ["rows", 1, "amount"]
        assert resolve_path(MERGED, "rows[ref=r2].amount") == ["rows", 1, "amount"]
        for bad in ("rows[5].amount", "nope", "rows[ref=zz].amount", "rows.x", ""):
            with pytest.raises(KeyError):
                resolve_path(MERGED, bad)

    def test_fills_empty_values_and_changes_wrong_ones(self):
        corrected, outcome = apply_corrections(
            MERGED,
            [_c("total", 30.0), _c("rows[ref=r2].amount", 20.0), _c("well", "A-2")],
            Report,
        )
        assert outcome.status == "applied"
        assert corrected["total"] == 30.0
        assert corrected["rows"][1]["amount"] == 20.0
        assert corrected["well"] == "A-2"
        assert outcome.locations == [["total"], ["rows", 1, "amount"], ["well"]]
        assert MERGED["total"] is None  # the input is not changed

    def test_never_removes_a_value_rewrites_a_row_or_guesses_a_path(self):
        corrected, outcome = apply_corrections(
            MERGED,
            [
                _c("well", None),
                _c("rows[0]", {"ref": "x", "amount": 1.0}),
                _c("rows", []),
                _c("rows[9].amount", 1.0),
            ],
            Report,
        )
        assert outcome.status == "rejected"
        assert corrected is MERGED
        assert [r["error"] for r in outcome.rejected] == [
            "would remove a value",
            "would replace a non-empty object or list",
            "would replace a non-empty object or list",
            "path not in the result",
        ]

    def test_a_malformed_selector_is_rejected_not_raised(self):
        for bad in ("rows[ref=r1, x].amount", "rows[ref=r1,amount].ref", "rows[x].a"):
            with pytest.raises(KeyError):
                resolve_path(MERGED, bad)
        _, outcome = apply_corrections(MERGED, [_c("rows[a=1,b].amount", 1.0)], Report)
        assert outcome.rejected[0]["error"] == "path not in the result"

    def test_a_row_key_value_holding_a_comma_resolves(self):
        # The merge labels a conflicted row with its raw key value.
        merged = {"rows": [{"ref": "Acme, Inc.", "amount": None}]}
        assert resolve_path(merged, "rows[ref=Acme, Inc.].amount") == [
            "rows",
            0,
            "amount",
        ]
        merged = {"rows": [{"a": "1", "b": "2"}]}
        assert resolve_path(merged, "rows[a=1,b=2].b") == ["rows", 0, "b"]
        assert resolve_path(merged, "rows[a = 1, b = 2].b") == ["rows", 0, "b"]
        with pytest.raises(KeyError):  # a missing key field is not the text None
            resolve_path({"rows": [{"a": None}]}, "rows[a=None].a")
        merged = {"rows": [{"customer": "Acme, Inc.", "sku": "A1", "n": None}]}
        assert resolve_path(merged, "rows[customer=Acme, Inc.,sku=A1].n") == [
            "rows",
            0,
            "n",
        ]

    def test_an_empty_list_may_be_filled_but_a_full_one_never_replaced(self):
        merged = {"total": None, "well": None, "rows": []}
        corrected, outcome = apply_corrections(
            merged, [_c("rows", [{"ref": "r1", "amount": 1.0}])], Report
        )
        assert outcome.status == "applied" and corrected["rows"][0]["ref"] == "r1"
        # The metadata counts a filled list rather than storing it a second time.
        recorded = outcome.to_metadata()["applied"][0]
        assert recorded["value"] == {"type": "list", "items": 1}
        assert recorded["old"] == {"type": "list", "items": 0}
        assert empty_paths({"a": {}, "b": [None]}) == ["a", "b[0]"]

    def test_the_multi_instance_probe_is_neither_shown_nor_corrected(self):
        from idp_common.extraction.instance_probe import INSTANCE_PROBE_FIELD

        merged = {**MERGED, INSTANCE_PROBE_FIELD: None}
        prompt = cp.build_prompt(
            document_text="t", class_schema={}, merged=merged, conflicts=None
        )
        assert INSTANCE_PROBE_FIELD not in "".join(b["text"] for b in prompt["content"])
        _, outcome = apply_corrections(merged, [_c(INSTANCE_PROBE_FIELD, 3)], None)
        assert outcome.status == "rejected"

    def test_a_result_the_schema_rejects_is_discarded_whole(self):
        corrected, outcome = apply_corrections(
            MERGED, [_c("total", 30.0), _c("rows[1].amount", "not a number")], Report
        )
        assert outcome.status == "discarded"
        assert corrected is MERGED
        assert outcome.applied == [] and outcome.locations == []
        assert "validate" in outcome.reason


def _service(enabled: bool = True) -> ExtractionService:
    svc = ExtractionService(
        region="us-west-2",
        config=IDPConfig(
            **{
                "extraction": {
                    "mode": "advanced",
                    "model": "us.anthropic.claude-sonnet-5-5",
                    "agentic": {
                        "enabled": True,
                        "correction_pass": {"enabled": enabled},
                    },
                }
            }
        ),
    )
    svc._reset_context()
    svc._class_schema = {"$id": "Report", "type": "object"}
    svc._document_text = "--- PAGE 1 ---\nTotal 30"
    return svc


def _reply(corrections: list[Correction], metering: dict | None = None):
    return (
        CorrectionPassResult(corrections=corrections),
        {
            "metering": metering
            or {"ExtractionCorrection/bedrock/m": {"inputTokens": 5}}
        },
    )


class TestRunningThePass:
    def test_applies_the_agents_corrections_and_meters_the_call(self):
        svc = _service()
        metering: dict[str, Any] = {}
        with patch(
            "idp_common.extraction.agentic_idp.structured_output",
            return_value=_reply([_c("total", 30.0)]),
        ) as call:
            fields, model = svc._run_correction_pass(
                extracted_fields=dict(MERGED),
                data_model=Report,
                conflicts=[{"field": "well", "kept": "A-1", "discarded": "A-2"}],
                metering=metering,
                model_id="us.anthropic.claude-sonnet-5-5",
            )
        assert fields["total"] == 30.0 and isinstance(model, Report)
        assert metering["ExtractionCorrection/bedrock/m"]["inputTokens"] == 5
        sent = call.call_args.kwargs
        assert sent["data_format"] is CorrectionPassResult
        assert sent["config"].extraction.agentic.max_images_per_agent == 6
        text = "".join(b["text"] for b in sent["prompt"]["content"])
        assert "<empty-fields>\ntotal\nrows[1].amount\n</empty-fields>" in text
        assert '"discarded": "A-2"' in text
        assert svc._correction_outcome.to_metadata()["corrections_applied"] == 1

    def test_does_not_start_with_too_little_time_left(self):
        svc = _service()
        svc._assessment_deadline_epoch = time.time() + cp.RESERVE_SECONDS + 30
        with patch("idp_common.extraction.agentic_idp.structured_output") as call:
            fields, model = svc._run_correction_pass(
                extracted_fields=MERGED,
                data_model=Report,
                conflicts=None,
                metering={},
                model_id="us.anthropic.claude-sonnet-5-5",
            )
        call.assert_not_called()
        assert fields is MERGED and model is None
        assert svc._correction_outcome.status == "skipped"

    def test_the_agent_runs_to_an_earlier_deadline_and_the_real_one_is_restored(
        self,
    ):
        svc = _service()
        deadline = time.time() + 800
        svc._assessment_deadline_epoch = deadline
        seen = {}

        def agent(**kwargs):
            seen["deadline"] = lambda_deadline.get_lambda_deadline_epoch()
            return _reply([])

        lambda_deadline.set_lambda_deadline_epoch(deadline)
        try:
            with patch(
                "idp_common.extraction.agentic_idp.structured_output", side_effect=agent
            ):
                svc._run_correction_pass(
                    extracted_fields=MERGED,
                    data_model=Report,
                    conflicts=None,
                    metering={},
                    model_id="us.anthropic.claude-sonnet-5-5",
                )
            assert seen["deadline"] == pytest.approx(deadline - cp.RESERVE_SECONDS)
            assert lambda_deadline.get_lambda_deadline_epoch() == deadline
        finally:
            lambda_deadline.set_lambda_deadline_epoch(None)

    def test_a_prompt_the_model_cannot_hold_is_not_sent(self):
        svc = _service()
        svc._document_text = "word " * 1_000_000  # ~1.25M tokens
        with patch("idp_common.extraction.agentic_idp.structured_output") as call:
            svc._run_correction_pass(
                extracted_fields=MERGED,
                data_model=Report,
                conflicts=None,
                metering={},
                model_id="us.anthropic.claude-sonnet-5",
            )
        call.assert_not_called()
        assert "does not fit" in svc._correction_outcome.reason

    def test_a_failed_or_time_limited_agent_changes_nothing(self):
        svc = _service()
        with patch(
            "idp_common.extraction.agentic_idp.structured_output",
            side_effect=RuntimeError("throttled"),
        ):
            fields, model = svc._run_correction_pass(
                extracted_fields=MERGED,
                data_model=Report,
                conflicts=None,
                metering={},
                model_id="m",
            )
        assert fields is MERGED and model is None
        assert svc._correction_outcome.status == "failed"
        with patch(
            "idp_common.extraction.agentic_idp.structured_output",
            return_value=_reply([_c("total", 1.0)], {"_time_limit_reached": True}),
        ):
            fields, model = svc._run_correction_pass(
                extracted_fields=MERGED,
                data_model=Report,
                conflicts=None,
                metering={},
                model_id="m",
            )
        assert fields is MERGED and model is None
        assert svc._correction_outcome.status == "skipped"


class TestRescoringWhatChanged:
    def test_the_changed_values_lose_the_old_scores(self):
        svc = _service()
        _, svc._correction_outcome = apply_corrections(
            MERGED, [_c("total", 30.0), _c("rows[1].amount", 20.0)], Report
        )
        leaf = {"confidence": 0.9, "confidence_reason": "r"}
        assessment = {
            "total": dict(leaf),
            "well": dict(leaf),
            "rows": [
                {"ref": dict(leaf), "amount": dict(leaf)},
                {"ref": dict(leaf), "amount": dict(leaf)},
            ],
        }
        assert svc._invalidate_corrected_confidence(assessment) is True
        assert assessment["total"]["confidence"] is None
        assert assessment["rows"][1]["amount"]["confidence"] is None
        assert assessment["well"]["confidence"] == 0.9
        assert assessment["rows"][0]["amount"]["confidence"] == 0.9

    def test_a_top_level_attribute_named_confidence_is_not_taken_for_a_score(self):
        svc = _service()

        class WithConfidence(BaseModel):
            confidence: str | None = None

        _, svc._correction_outcome = apply_corrections(
            {"confidence": None}, [_c("confidence", "high")], WithConfidence
        )
        assessment = {"confidence": {"confidence": 0.9, "confidence_reason": "r"}}
        svc._invalidate_corrected_confidence(assessment)
        assert set(assessment) == {"confidence"}
        assert assessment["confidence"]["confidence"] is None

    def test_a_row_scored_as_a_whole_loses_its_score(self):
        svc = _service()
        _, svc._correction_outcome = apply_corrections(
            MERGED, [_c("rows[1].amount", 20.0)], Report
        )
        assessment = {"rows": [{"confidence": 0.9}, {"confidence": 0.95}]}
        assert svc._invalidate_corrected_confidence(assessment) is True
        assert assessment["rows"][1]["confidence"] is None
        assert assessment["rows"][0]["confidence"] == 0.9

    def test_an_agent_reply_that_breaks_the_checks_does_not_fail_the_section(self):
        svc = _service()
        with (
            patch(
                "idp_common.extraction.agentic_idp.structured_output",
                return_value=_reply([_c("total", 30.0)]),
            ),
            patch.object(cp, "apply_corrections", side_effect=ValueError("bad")),
        ):
            fields, model = svc._run_correction_pass(
                extracted_fields=MERGED,
                data_model=Report,
                conflicts=None,
                metering={},
                model_id="m",
            )
        assert fields is MERGED and model is None
        assert svc._correction_outcome.status == "failed"

    def test_the_retry_runs_in_separate_mode_when_values_changed(self):
        svc = _service()
        _, svc._correction_outcome = apply_corrections(
            MERGED, [_c("total", 30.0)], Report
        )
        svc._integrated_assessment_enabled = lambda: False  # type: ignore[method-assign]
        section_info = SectionInfo(
            class_label="Report",
            sorted_page_ids=["1"],
            page_indices=[0],
            output_bucket="out",
            output_key="k",
            output_uri="s3://out/k",
            start_page=1,
            end_page=1,
        )
        leaf = {"confidence": 0.9, "confidence_reason": "r"}
        with patch.object(
            svc,
            "_retry_missing_integrated_rows",
            side_effect=lambda **kw: (kw["merged_assessment"], [], None),
        ) as retry:
            svc._attach_explainability(
                output_metadata={},
                merged_assessment={"total": dict(leaf), "well": dict(leaf)},
                merged_assessment_alerts=[],
                extracted_fields={"total": 30.0, "well": "A-1"},
                document=Document(id="d", input_key="d.pdf"),
                section=type("S", (), {"confidence_threshold_alerts": []})(),
                section_info=section_info,
            )
        retry.assert_called_once()
        assert (
            retry.call_args.kwargs["merged_assessment"]["total"]["confidence"] is None
        )


def _payload(start: int, end: int) -> dict:
    return {
        "content": [{"text": f"pages {start}-{end}"}],
        "page_start": start,
        "page_end": end,
        "total_pages": 8,
    }


@pytest.mark.parametrize("enabled", [True, False])
def test_the_step_functions_merge_runs_it_only_when_enabled(enabled):
    from idp_common.extraction.runtime import NoopShardPersistence

    svc = _service(enabled=enabled)
    shards = {
        (0, 4): {
            "extracted_fields": {"total": None, "well": "A-1", "rows": []},
            "page_start": 0,
            "page_end": 4,
        },
        (4, 8): {
            "extracted_fields": {"total": None, "well": None, "rows": []},
            "page_start": 4,
            "page_end": 8,
        },
    }

    class _Store(NoopShardPersistence):
        def load(self, section_id, page_start, page_end):
            return shards.get((page_start, page_end))

    captured = {}

    def _capture(document, section, result, *args, **kwargs):
        captured["fields"] = result.extracted_fields

    section_info = SectionInfo(
        class_label="Report",
        sorted_page_ids=["1"],
        page_indices=[0],
        output_bucket="out",
        output_key="k",
        output_uri="s3://out/k",
        start_page=1,
        end_page=8,
    )
    with (
        patch.object(svc, "_validate_and_find_section", return_value=object()),
        patch.object(svc, "_prepare_section_info", return_value=section_info),
        patch.object(svc, "_prepare_section_context", return_value=True),
        patch.object(
            svc,
            "_build_agentic_shard_plan",
            return_value=("m", Report, [_payload(0, 4), _payload(4, 8)], None),
        ),
        patch.object(svc, "_transport_model", return_value=Report),
        patch.object(svc, "_persist_section_id", return_value="sec"),
        patch.object(
            svc,
            "_validate_and_maybe_escalate",
            side_effect=lambda **kw: (
                kw["extracted_fields"],
                kw["structured_data"],
                None,
                None,
                True,
            ),
        ),
        patch.object(svc, "_check_extraction_completeness"),
        patch(
            "idp_common.extraction.service.required_null_paths",
            return_value=([], 0),
        ),
        patch.object(svc, "_save_results", side_effect=_capture),
        patch(
            "idp_common.extraction.agentic_idp.structured_output",
            return_value=_reply([_c("total", 30.0)]),
        ) as call,
    ):
        svc._class_schema = {"$id": "Report", "type": "object"}
        svc.merge_section_shards(
            Document(id="d", input_key="d.pdf", output_bucket="out"),
            "1",
            persistence=_Store(),
        )
    assert call.called is enabled
    assert captured["fields"]["total"] == (30.0 if enabled else None)


class TestEarlierDeadline:
    """``lambda_deadline.earlier_deadline``, which bounds the pass's agent."""

    def test_an_earlier_deadline_holds_in_the_block_and_in_a_thread(self):
        import threading

        lambda_deadline.set_lambda_deadline_epoch(1000.0)
        try:
            seen = {}
            with lambda_deadline.earlier_deadline(900.0):
                seen["here"] = lambda_deadline.get_lambda_deadline_epoch()
                worker = threading.Thread(
                    target=lambda: seen.update(
                        thread=lambda_deadline.get_lambda_deadline_epoch()
                    )
                )
                worker.start()
                worker.join()
            assert seen == {"here": 900.0, "thread": 900.0}
            assert lambda_deadline.get_lambda_deadline_epoch() == 1000.0
        finally:
            lambda_deadline.set_lambda_deadline_epoch(None)

    def test_a_later_or_missing_deadline_changes_nothing(self):
        lambda_deadline.set_lambda_deadline_epoch(1000.0)
        try:
            for later in (1100.0, None):
                with lambda_deadline.earlier_deadline(later):
                    assert lambda_deadline.get_lambda_deadline_epoch() == 1000.0
        finally:
            lambda_deadline.set_lambda_deadline_epoch(None)

    def test_the_deadline_is_restored_when_the_block_raises(self):
        with pytest.raises(RuntimeError):
            with lambda_deadline.earlier_deadline(500.0):
                raise RuntimeError("boom")
        assert lambda_deadline.get_lambda_deadline_epoch() is None


def test_the_rescore_retry_runs_for_real_and_its_usage_is_metered():
    """The re-score a correction triggers spends Bedrock tokens; they reach the
    section's metering instead of being dropped (they were, on this rung)."""
    from idp_common.assessment.service import AssessmentCoreResult

    svc = _service()
    svc._class_schema = {
        "type": "object",
        "properties": {"total": {"type": "number"}, "well": {"type": "string"}},
    }
    svc._document_text = "t"
    svc._page_images = []
    info = SectionInfo(
        class_label="Report",
        sorted_page_ids=["1"],
        page_indices=[0],
        output_bucket="out",
        output_key="k",
        output_uri="s3://out/k",
        start_page=1,
        end_page=1,
    )
    scored = AssessmentCoreResult(
        enhanced_assessment={"total": {"confidence": 0.8, "confidence_reason": "r"}},
        confidence_threshold_alerts=[],
        metering={"Assessment/bedrock/m": {"inputTokens": 11, "outputTokens": 2}},
        parsing_succeeded=True,
        duration_seconds=0.1,
        truncated=False,
    )
    with patch(
        "idp_common.assessment.service.AssessmentService.assess_results",
        return_value=scored,
    ) as call:
        merged, _alerts, _stats = svc._retry_missing_integrated_rows(
            merged_assessment={
                "total": {"confidence": None, "confidence_reason": "r"},
                "well": {"confidence": 0.9, "confidence_reason": "r"},
            },
            extracted_fields={"total": 30.0, "well": "A-1"},
            section_info=info,
        )
    assert call.called
    assert merged["total"]["confidence"] == 0.8
    assert svc._retry_metering["Assessment/bedrock/m"]["inputTokens"] == 11
