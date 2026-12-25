# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""#3161: the correction pass is sized for what it sends, on every model.

The pass used to book the model's whole output cap against 70% of its window, so
a 200K-window, 128K-output model (Claude Sonnet 5, the default extraction model,
and Sonnet 4.6) had about 2,400 tokens of room and skipped every section a
default deployment shards. A model with no limits row was not sized at all. The
properties pinned here: a realistic sharded section's prompt fits those models;
a prompt at the computed room, counted at the most chars/4 under-counts and
beside its images at their real cost, its expected answer and the agent's own
overhead, stays inside the window for every model and for the fallback limits;
and a prompt that does not fit is not sent, with the figures in the reason.
"""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import patch

import pytest
from pydantic import BaseModel

from idp_common.bedrock import sizing
from idp_common.bedrock.sizing import correction_output_reserve, correction_pass_room
from idp_common.config.models import IDPConfig
from idp_common.extraction import correction_pass as cp
from idp_common.extraction.correction_pass import CorrectionPassResult
from idp_common.extraction.service import ExtractionService

pytestmark = pytest.mark.unit

#: The models Advanced extraction runs on, one per window and image rule, plus
#: an id the limits file does not know (an application inference profile ARN).
MODELS = (
    "us.anthropic.claude-sonnet-5",
    "us.anthropic.claude-sonnet-5:1m",
    "us.anthropic.claude-sonnet-5-5",
    "us.anthropic.claude-sonnet-4-6",
    "us.anthropic.claude-opus-4-8",
    "us.anthropic.claude-haiku-4-5-20251001-v1:0",
    "us.openai.gpt-6-astra",
    "us.xai.grok-4.6",
    "us.amazon.nova-pro-v1:0",
    "us.amazon.nova-lite-v1:0",
    "us.amazon.nova-micro-v1:0",
    "arn:aws:bedrock:us-west-2:111122223333:application-inference-profile/x",
    None,
)

#: 200K window and 128K output: where the old calculation left ~2,400 tokens.
LARGE_OUTPUT_200K = ("us.anthropic.claude-sonnet-5", "us.anthropic.claude-sonnet-4-6")


class Row(BaseModel):
    ref: str | None = None
    amount: float | None = None


class Report(BaseModel):
    total: float | None = None
    rows: list[Row] = []


def _service(model: str, text: str) -> ExtractionService:
    svc = ExtractionService(
        region="us-west-2",
        config=IDPConfig(
            **{
                "extraction": {
                    "mode": "advanced",
                    "model": model,
                    "agentic": {"enabled": True, "correction_pass": {"enabled": True}},
                }
            }
        ),
    )
    svc._reset_context()
    svc._class_schema = {"$id": "Report", "type": "object"}
    svc._document_text = text
    return svc


def _merged(rows: int) -> dict[str, Any]:
    return {
        "total": None,
        "rows": [{"ref": f"r{i}", "amount": None} for i in range(rows)],
    }


def _section_text(tokens: int) -> str:
    """OCR text whose chars/4 estimate is ``tokens``."""
    return ("Line 0042 amount 1,234.56 due 2026-12-25 " * (tokens // 10 + 1))[
        : tokens * 4
    ]


def _run(model: str, text: str, merged: dict[str, Any]):
    svc = _service(model, text)
    with patch(
        "idp_common.extraction.agentic_idp.structured_output",
        return_value=(CorrectionPassResult(corrections=[]), {"metering": {}}),
    ) as call:
        svc._run_correction_pass(
            extracted_fields=merged,
            data_model=Report,
            conflicts=None,
            metering={},
            model_id=model,
        )
    return call, svc._correction_outcome


class TestTheDefaultModelRunsThePass:
    @pytest.mark.parametrize("model", LARGE_OUTPUT_200K)
    def test_a_realistic_sharded_section_is_corrected(self, model):
        # A section the default plan shards (over 12,000 OCR tokens) with a
        # merged result of 100 rows: about 32,000 prompt tokens by chars/4.
        call, outcome = _run(model, _section_text(25_000), _merged(100))
        call.assert_called_once()
        assert outcome.status == "no_corrections", outcome.reason

    @pytest.mark.parametrize("model", LARGE_OUTPUT_200K)
    def test_the_room_is_not_the_window_less_the_output_cap(self, model):
        room = correction_pass_room(
            model_id=model, prompt_tokens=0, targets=50, images=cp.MAX_PAGE_IMAGES
        )
        old = int(200_000 * 0.7) - 128_000 - 6 * 1_600
        assert old == 2_400
        # Room for a section several times the single-agent limit (12,000).
        assert room.room_tokens > 50_000
        assert room.output_reserve_tokens < room.max_output_tokens


class TestEveryModelStaysInsideItsWindow:
    @pytest.mark.parametrize("model", MODELS)
    @pytest.mark.parametrize("targets", (0, 40, 400, 5_000))
    @pytest.mark.parametrize("buffer", (0.0, 0.3, 0.6))
    def test_a_prompt_at_the_room_fits_the_window_at_its_worst(
        self, model, targets, buffer
    ):
        room = correction_pass_room(
            model_id=model,
            prompt_tokens=0,
            targets=targets,
            images=cp.MAX_PAGE_IMAGES,
            context_buffer=buffer,
        )
        if room.room_tokens <= 0:
            # Nothing fits (a buffer or an answer that takes the whole window):
            # even an empty prompt is refused rather than sent.
            assert not room.fits
            return
        worst = (
            room.room_tokens * sizing._TEXT_UNDERCOUNT_FACTOR
            + room.image_tokens
            + room.output_reserve_tokens
            + room.agent_overhead_tokens
        )
        assert worst <= room.max_input_tokens + 1e-6  # float rounding only
        # And inside the buffered share of the window by the planner's estimate.
        assert room.room_tokens + room.image_tokens + room.output_reserve_tokens + (
            room.agent_overhead_tokens
        ) <= int(room.max_input_tokens * (1 - buffer))

    @pytest.mark.parametrize("model", MODELS)
    def test_every_model_has_room_on_the_defaults(self, model):
        room = correction_pass_room(
            model_id=model, prompt_tokens=0, targets=400, images=cp.MAX_PAGE_IMAGES
        )
        # More than the single-agent limit, so any section that shards fits
        # by its text alone on every model at the default buffer.
        assert room.room_tokens > 12_000, room

    @pytest.mark.parametrize("model", MODELS)
    def test_the_images_are_priced_by_the_models_rule(self, model):
        room = correction_pass_room(
            model_id=model, prompt_tokens=0, targets=0, images=cp.MAX_PAGE_IMAGES
        )
        assert room.image_tokens == sizing.image_window_tokens(
            model, cp.MAX_PAGE_IMAGES
        )

    def test_the_answer_is_booked_by_what_it_lists_and_never_above_the_cap(self):
        model = "us.anthropic.claude-sonnet-5"
        assert correction_output_reserve(model, 0) < correction_output_reserve(
            model, 100
        )
        assert correction_output_reserve(model, 10**6) == 128_000
        assert correction_output_reserve("us.amazon.nova-lite-v1:0", 10**6) == 10_000


class TestAPromptThatCannotFitIsNotSent:
    def test_a_model_with_no_limits_row_is_sized_with_the_fallback(self, caplog):
        # ~100,000 tokens by chars/4 is more than the fallback 180,000-token
        # window holds once the estimate is allowed for; it used to be sent.
        arn = "arn:aws:bedrock:us-west-2:111122223333:application-inference-profile/x"
        with caplog.at_level(logging.WARNING, logger="idp_common.extraction.service"):
            call, outcome = _run(arn, _section_text(100_000), _merged(3))
        call.assert_not_called()
        assert outcome.status == "skipped"
        assert "fallback limits" in outcome.reason
        assert "180,000-token window" in outcome.reason
        assert any("Correction pass skipped" in r.message for r in caplog.records)

    @pytest.mark.parametrize("model", LARGE_OUTPUT_200K)
    def test_a_section_too_large_for_the_window_is_skipped_with_the_figures(
        self, model, caplog
    ):
        with caplog.at_level(logging.WARNING, logger="idp_common.extraction.service"):
            call, outcome = _run(model, _section_text(90_000), _merged(3))
        call.assert_not_called()
        assert outcome.status == "skipped"
        assert "does not fit" in outcome.reason
        assert "200,000-token window" in outcome.reason
        assert "for page images" in outcome.reason
        warned = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert warned and "correction_pass.model_id" in warned[0].getMessage()

    def test_the_larger_window_variant_holds_it(self):
        call, _ = _run(
            "us.anthropic.claude-sonnet-5:1m", _section_text(90_000), _merged(3)
        )
        call.assert_called_once()


def test_a_prompt_that_cannot_be_sized_is_not_sent_and_nothing_raises():
    with patch(
        "idp_common.bedrock.sizing.correction_pass_room",
        side_effect=RuntimeError("limits file unreadable"),
    ):
        call, outcome = _run(
            "us.anthropic.claude-sonnet-5", _section_text(1_000), _merged(1)
        )
    call.assert_not_called()
    assert outcome.status == "skipped"
    assert "could not be sized" in outcome.reason
