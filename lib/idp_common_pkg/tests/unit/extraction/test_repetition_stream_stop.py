# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A streamed extraction response that falls into a repetition loop is stopped
(#3083).

#3031 removed the repeated rows of a looping response before confidence scoring,
but the extraction call still ran to the output ceiling: with Amazon Nova 2 Lite,
64,000 output tokens and about three minutes for a RealKIE invoice of 80 line
items, measured on 2026-12-24. ``RepetitionStreamWatch`` reads the reply as it
streams and stops it once one list ends in a block of rows repeated
``STOP_MIN_PERIODS`` times. These tests drive the real stream assembler with the
measured loop shape, and check that genuinely long or repetitive lists are read
to their end.
"""

from __future__ import annotations

import json
import math
import time
from typing import Any, Dict, Iterator, List
from unittest.mock import MagicMock, patch

import pytest

from idp_common.bedrock.client import BedrockClient
from idp_common.bedrock.converse_stream import (
    STOPPED_BY_WATCH,
    assemble_converse_stream,
)
from idp_common.config.models import IDPConfig
from idp_common.extraction.repetition import (
    STOP_MIN_LOOP_ROWS,
    STOP_MIN_PERIOD,
    STOP_MIN_PERIODS,
    RepetitionStreamWatch,
    collapse_list,
)
from idp_common.extraction.service import (
    STOPPED_OUTPUT_CHARS_PER_TOKEN,
    ExtractionService,
    SectionInfo,
)

pytestmark = pytest.mark.unit

SCHEMA = {
    "type": "object",
    "properties": {
        "Agency": {"type": "string"},
        "LineItems": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "Description": {"type": "string"},
                    "Rate": {"type": "number"},
                },
            },
        },
    },
}


def _row(i: int) -> dict:
    return {"Description": f"PROGRAM {i:03d}", "Rate": float(100 + i)}


#: The measured shape (#3031): 73 rows in order, then a block of 25 rows
#: repeated until the 64,000-token ceiling, ~1,000 rows in all.
UNIQUE_BEFORE_LOOP = [_row(i) for i in range(73)]
LOOP_BLOCK = [_row(i) for i in range(2, 16)] + [_row(i) for i in range(73, 84)]
DISTINCT_ROWS = 84


def _answer(rows: List[dict]) -> str:
    """The reply as Nova 2 Lite writes it: fenced, indented JSON."""
    return (
        "```json\n"
        + json.dumps({"Agency": "BUYING TIME", "LineItems": rows}, indent=2)
        + "\n```"
    )


def _feed(watch: RepetitionStreamWatch, text: str, size: int = 7) -> int | None:
    """Characters fed when the watch fired, or None if it never did."""
    for start in range(0, len(text), size):
        if watch.feed(text[start : start + size]):
            return start + size
    return None


def _events(text: str, stop_reason: str = "max_tokens") -> Iterator[Dict[str, Any]]:
    yield {"messageStart": {"role": "assistant"}}
    for start in range(0, len(text), 9):
        yield {
            "contentBlockDelta": {
                "contentBlockIndex": 0,
                "delta": {"text": text[start : start + 9]},
            }
        }
    yield {"messageStop": {"stopReason": stop_reason}}
    yield {"metadata": {"usage": {"inputTokens": 7750, "outputTokens": 64000}}}


class TestRepetitionStreamWatch:
    def test_the_measured_loop_is_stopped_early(self):
        text = _answer(UNIQUE_BEFORE_LOOP + LOOP_BLOCK * 37)
        watch = RepetitionStreamWatch()
        fed = _feed(watch, text)
        assert fed is not None
        # Stopped after STOP_MIN_PERIODS copies of the block, a fifth of the reply.
        assert fed < len(text) / 5
        assert watch.fired["period"] == len(LOOP_BLOCK)
        assert watch.fired["loop_rows"] >= STOP_MIN_PERIODS * len(LOOP_BLOCK)
        assert watch.fired["rows"] < len(UNIQUE_BEFORE_LOOP) + 5 * len(LOOP_BLOCK)

    def test_a_long_list_of_distinct_rows_is_read_to_its_end(self):
        assert (
            _feed(RepetitionStreamWatch(), _answer([_row(i) for i in range(1600)]))
            is None
        )

    def test_a_long_run_of_identical_rows_is_not_a_loop(self):
        """Forty identical charges are rows, not a loop: the block must hold
        STOP_MIN_PERIOD distinct rows."""
        rows = [_row(i) for i in range(20)] + [_row(999)] * 200
        assert _feed(RepetitionStreamWatch(), _answer(rows)) is None

    @pytest.mark.parametrize(
        "rows",
        [
            # About Nova 2 Lite's 64,000-token ceiling of indented ~100-char rows.
            [{"Description": "MONTHLY SERVICE FEE " * 3, "Rate": 1.0}] * 2000,
            # The same ceiling of short scalar rows.
            ["abc"] * 9500,
        ],
        ids=["objects", "scalars"],
    )
    def test_a_ceiling_of_identical_rows_is_read_in_linear_time(self, rows):
        """A run of identical rows can never qualify, so it must not pay for a
        periodicity search on every row, which would be quadratic: minutes of
        CPU at these sizes, inside the call the watch exists to shorten."""
        text = json.dumps({"L": rows}, indent=2)
        watch = RepetitionStreamWatch()
        started = time.monotonic()
        assert _feed(watch, text, size=3) is None
        assert time.monotonic() - started < 5

    def test_the_buffer_keeps_only_what_an_open_row_needs(self):
        text = _answer([_row(i) for i in range(3000)])
        watch = RepetitionStreamWatch()
        assert _feed(watch, text, size=3) is None
        assert len(watch._buf) < 70_000 < len(text)

    def test_a_row_open_when_read_text_is_dropped_keys_correctly(self):
        """Read text is dropped between deltas. When a delta ends inside a row
        that began past the drop point, the row's offset moves with the buffer,
        so it is keyed whole and the reported character count stays an offset
        into the whole reply."""
        rows = [_row(i) for i in range(900)] + LOOP_BLOCK * 6
        text = _answer(rows)
        # End the first delta inside the first row that starts past the drop
        # point, so that row is open when the drop happens.
        first_row_after = text.index("{", 1 << 16)
        cut = first_row_after + 10
        watch = RepetitionStreamWatch()
        assert watch.feed(text[:cut]) is False
        assert len(watch._buf) < cut
        fed = _feed(watch, text[cut:], size=5)
        assert fed is not None
        end = watch.fired["chars"]
        assert text[end - 1] == ","
        assert watch.fired["period"] == len(LOOP_BLOCK)
        assert watch.fired["rows"] == 900 + STOP_MIN_PERIODS * len(LOOP_BLOCK)

    def test_a_loop_in_a_list_nested_in_an_outer_array_is_stopped(self):
        """The multi-instance shape (instances[0].Rows): the outer element stays
        open, so nothing is dropped, and the inner list is still watched."""
        rows = [_row(i) for i in range(900)] + LOOP_BLOCK * 6
        text = json.dumps([{"Agency": "A", "LineItems": rows}], indent=2)
        watch = RepetitionStreamWatch()
        assert _feed(watch, text, size=5) is not None
        assert watch.fired["period"] == len(LOOP_BLOCK)
        assert text[watch.fired["chars"] - 1] == ","

    def test_once_fired_it_stays_fired(self):
        watch = RepetitionStreamWatch()
        assert _feed(watch, _answer(UNIQUE_BEFORE_LOOP + LOOP_BLOCK * 6)) is not None
        assert watch.feed("anything") is True

    def test_empty_lists_and_unparseable_rows_are_read(self):
        """An empty list has no row to key, and a row that is not valid JSON is
        compared by its text, so a loop of such rows is still found."""
        assert _feed(RepetitionStreamWatch(), '{"A": [], "B": [ ]}') is None
        bad = [f"row{i}" for i in range(20)]
        text = '{"L": [' + ", ".join(bad[:5] + bad[5:15] * 6) + "]}"
        assert _feed(RepetitionStreamWatch(), text) is not None

    def test_one_copy_short_of_the_evidence_is_read_to_its_end(self):
        block = [_row(900 + i) for i in range(STOP_MIN_LOOP_ROWS)]
        rows = [_row(i) for i in range(10)] + block * (STOP_MIN_PERIODS - 1)
        assert _feed(RepetitionStreamWatch(), _answer(rows)) is None
        assert _feed(RepetitionStreamWatch(), _answer(rows + block)) is not None

    def test_a_short_repeated_region_is_read_to_its_end(self):
        """A block of STOP_MIN_PERIOD rows repeated STOP_MIN_PERIODS times covers
        fewer than STOP_MIN_LOOP_ROWS rows, which is not enough."""
        block = [_row(500 + i) for i in range(STOP_MIN_PERIOD)]
        rows = [_row(i) for i in range(30)] + block * STOP_MIN_PERIODS
        assert len(block) * STOP_MIN_PERIODS < STOP_MIN_LOOP_ROWS
        assert _feed(RepetitionStreamWatch(), _answer(rows)) is None

    def test_strings_holding_brackets_commas_and_quotes_are_read_as_strings(self):
        tricky = [
            {"Description": f'A, [B] {{C}} "D" \\ {i}', "Rate": float(i)}
            for i in range(100)
        ]
        assert _feed(RepetitionStreamWatch(), _answer(tricky), size=1) is None
        looped = tricky[:5] + tricky[5:15] * 6
        assert _feed(RepetitionStreamWatch(), _answer(looped), size=1) is not None

    def test_whitespace_does_not_hide_a_loop(self):
        """Rows are compared parsed, so a model that indents its copies
        differently is still repeating them."""
        parts = [json.dumps(r) for r in UNIQUE_BEFORE_LOOP]
        for copy in range(6):
            parts += [json.dumps(r, indent=copy % 3 or None) for r in LOOP_BLOCK]
        text = '{"LineItems": [' + ", ".join(parts) + "]}"
        assert _feed(RepetitionStreamWatch(), text) is not None

    def test_a_bracket_that_closes_the_wrong_container_switches_the_watch_off(self):
        text = '{"LineItems": [}' + _answer(UNIQUE_BEFORE_LOOP + LOOP_BLOCK * 10)
        watch = RepetitionStreamWatch()
        assert _feed(watch, text) is None
        assert watch.fired is None

    def test_what_the_stop_leaves_is_trimmed_to_each_row_once(self):
        """The stop and the trim compare rows alike, so the rows that arrived
        before the stop collapse to the distinct rows."""
        rows = UNIQUE_BEFORE_LOOP + LOOP_BLOCK * 37
        watch = RepetitionStreamWatch()
        _feed(watch, _answer(rows))
        received = rows[: watch.fired["rows"]]
        assert len(collapse_list(received)) == DISTINCT_ROWS


class TestStreamAssembly:
    def test_a_watch_that_fires_stops_reading_the_stream(self):
        consumed = []

        def events():
            for event in _events(_answer(UNIQUE_BEFORE_LOOP + LOOP_BLOCK * 37)):
                consumed.append(event)
                yield event

        response = assemble_converse_stream(events(), watch=RepetitionStreamWatch())
        assert response["stopReason"] == STOPPED_BY_WATCH
        assert response["stoppedByWatch"]["period"] == len(LOOP_BLOCK)
        # Bedrock reports usage in the last event, which is never read.
        assert "usage" not in response
        assert not any("messageStop" in e for e in consumed)
        assert response["output"]["message"]["content"][0]["text"].startswith("```json")

    def test_without_a_watch_the_whole_stream_is_read(self):
        response = assemble_converse_stream(
            _events(_answer(UNIQUE_BEFORE_LOOP + LOOP_BLOCK * 5))
        )
        assert response["stopReason"] == "max_tokens"
        assert response["usage"]["outputTokens"] == 64000

    def test_a_watch_that_raises_does_not_fail_the_reply(self):
        class Broken:
            fired = None

            calls = 0

            def feed(self, text):
                self.calls += 1
                raise RuntimeError("scanner bug")

        broken = Broken()
        response = assemble_converse_stream(
            _events(_answer(UNIQUE_BEFORE_LOOP)), watch=broken
        )
        # Consulted once, then no more.
        assert broken.calls == 1
        assert response["stopReason"] == "max_tokens"
        assert response["usage"]["outputTokens"] == 64000

    def test_tool_input_deltas_are_watched_too(self):
        text = json.dumps({"LineItems": UNIQUE_BEFORE_LOOP + LOOP_BLOCK * 10})

        def events():
            yield {
                "contentBlockStart": {
                    "contentBlockIndex": 0,
                    "start": {"toolUse": {"toolUseId": "t", "name": "extract"}},
                }
            }
            for start in range(0, len(text), 11):
                yield {
                    "contentBlockDelta": {
                        "contentBlockIndex": 0,
                        "delta": {"toolUse": {"input": text[start : start + 11]}},
                    }
                }
            yield {"messageStop": {"stopReason": "max_tokens"}}

        response = assemble_converse_stream(events(), watch=RepetitionStreamWatch())
        assert response["stopReason"] == STOPPED_BY_WATCH


class TestClient:
    def test_each_attempt_gets_a_new_watch_and_the_stream_is_closed(self):
        stream = MagicMock()
        stream.__iter__.return_value = iter(
            list(_events(_answer(UNIQUE_BEFORE_LOOP + LOOP_BLOCK * 37)))
        )
        client = BedrockClient(region="us-west-2", metrics_enabled=False)
        client._client = MagicMock()
        client._client.converse_stream.return_value = {"stream": stream}
        factory = MagicMock(side_effect=RepetitionStreamWatch)
        result = client.invoke_model(
            model_id="us.amazon.nova-2-lite-v1:0",
            system_prompt="sys",
            content=[{"text": "prompt"}],
            context="Extraction",
            stream=True,
            stream_watch=factory,
        )
        assert factory.call_count == 1
        stream.close.assert_called_once()
        assert result["response"]["stopReason"] == STOPPED_BY_WATCH
        assert result["metering"] == {
            "Extraction/bedrock/us.amazon.nova-2-lite-v1:0": {"requests": 1}
        }


def _svc(model: str | None = None) -> ExtractionService:
    extraction: dict[str, Any] = {"mode": "simple"}
    if model:
        extraction["model"] = model
    svc = ExtractionService(config=IDPConfig(**{"extraction": extraction}))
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


def _streaming_invoke(
    text: str,
    stop_reason: str = "max_tokens",
    *,
    model: str | None = None,
    content: list[dict[str, Any]] | None = None,
):
    """``bedrock.invoke_model`` as the client runs a streamed call: the watch the
    caller passed (if any) reads the real stream assembler."""

    def invoke(**kwargs):
        factory = kwargs.get("stream_watch")
        response = assemble_converse_stream(
            _events(text, stop_reason), watch=factory() if factory else None
        )
        usage = response.get("usage") or {}
        return {
            "response": response,
            "metering": {
                "Extraction/bedrock/us.amazon.nova-2-lite-v1:0": {
                    **usage,
                    "requests": 1,
                }
            },
        }

    svc = _svc(model)
    with patch(
        "idp_common.extraction.service.bedrock.invoke_model", side_effect=invoke
    ):
        result = svc._invoke_extraction_model(
            content=content or [{"text": "prompt"}],
            system_prompt="sys",
            section_info=_section_info(),
        )
    return svc, result


class TestExtraction:
    def test_a_looping_response_is_stopped_and_each_row_kept_once(self):
        svc, result = _streaming_invoke(_answer(UNIQUE_BEFORE_LOOP + LOOP_BLOCK * 37))
        assert result.stopped_on_repetition is not None
        assert result.stopped_on_repetition["period"] == len(LOOP_BLOCK)
        assert len(result.extracted_fields["LineItems"]) == DISTINCT_ROWS
        assert result.extracted_fields["Agency"] == "BUYING TIME"
        # The result is a prefix, so it is marked truncated like a ceiling cut.
        assert result.output_truncated is True

    def test_the_stopped_call_is_metered_with_estimated_tokens(self):
        """Bedrock reports no usage for a stopped stream; without the estimate the
        call would price at zero."""
        text = _answer(UNIQUE_BEFORE_LOOP + LOOP_BLOCK * 37)
        _, result = _streaming_invoke(text)
        usage = result.metering["Extraction/bedrock/us.amazon.nova-2-lite-v1:0"]
        stopped = result.stopped_on_repetition
        assert usage["outputTokens"] == stopped["estimated_output_tokens"] > 0
        assert usage["inputTokens"] == stopped["estimated_input_tokens"]
        assert usage["totalTokens"] == usage["inputTokens"] + usage["outputTokens"]
        # The characters received at the measured 3 per token: a fifth of what
        # the loop would have spent, or less.
        assert usage["outputTokens"] == math.ceil(
            stopped["chars_received"] / STOPPED_OUTPUT_CHARS_PER_TOKEN
        )
        assert usage["outputTokens"] <= len(text) / 5 / STOPPED_OUTPUT_CHARS_PER_TOKEN
        # A text-only prompt: the input figure is its text tokens.
        assert usage["inputTokens"] == len("sys") // 4 + len("prompt") // 4

    @pytest.mark.parametrize(
        "model,image_tokens",
        [
            # Nova 2 bills a flat 232 per image (measured), so the estimate counts.
            ("us.amazon.nova-2-lite-v1:0", 2 * 232),
            # Claude's capped patches track the reported usage too.
            ("us.anthropic.claude-sonnet-5", 2 * 4784),
            # Nova 1's figure is an upper bound and an unknown model's is the
            # legacy (w*h)/750, so neither is written into metering.
            ("us.amazon.nova-lite-v1:0", 0),
            ("us.xai.grok-4.6", 0),
        ],
    )
    def test_the_stopped_input_counts_images_only_when_the_rule_is_exact(
        self, model, image_tokens
    ):
        """A stopped call on two 300-dpi pages is metered at its text plus the
        pages' image tokens when the model's rule tracks reported usage: 464 on
        Nova 2 Lite, where the legacy figure would have added 22,440. The test
        double meters every model under one key."""
        import io

        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (2550, 3300), "white").save(buf, "PNG")
        page = {"image": {"format": "png", "source": {"bytes": buf.getvalue()}}}
        _, result = _streaming_invoke(
            _answer(UNIQUE_BEFORE_LOOP + LOOP_BLOCK * 37),
            model=model,
            content=[page, page, {"text": "prompt"}],
        )
        usage = result.metering["Extraction/bedrock/us.amazon.nova-2-lite-v1:0"]
        text_tokens = len("sys") // 4 + len("prompt") // 4
        assert usage["inputTokens"] == text_tokens + image_tokens
        assert result.stopped_on_repetition["estimated_input_tokens"] == (
            text_tokens + image_tokens
        )

    def test_an_unreadable_image_keeps_the_stopped_input_to_text(self):
        """An image whose bytes do not decode is priced at the 1,600 sizing
        reserve, which is no model's rule, so it is not metered even on Nova 2."""
        page = {"image": {"format": "png", "source": {"bytes": b"not an image"}}}
        _, result = _streaming_invoke(
            _answer(UNIQUE_BEFORE_LOOP + LOOP_BLOCK * 37),
            model="us.amazon.nova-2-lite-v1:0",
            content=[page, {"text": "prompt"}],
        )
        usage = result.metering["Extraction/bedrock/us.amazon.nova-2-lite-v1:0"]
        assert usage["inputTokens"] == len("sys") // 4 + len("prompt") // 4

    def test_a_long_genuine_list_is_read_to_its_end(self):
        rows = [_row(i) for i in range(800)]
        _, result = _streaming_invoke(_answer(rows), "end_turn")
        assert result.stopped_on_repetition is None
        assert result.extracted_fields["LineItems"] == rows

    def test_the_stop_is_reported_on_the_section(self):
        svc, result = _streaming_invoke(_answer(UNIQUE_BEFORE_LOOP + LOOP_BLOCK * 37))
        issues = svc._build_extraction_issues(
            extracted_fields=result.extracted_fields,
            metadata={
                "output_truncated": result.output_truncated,
                "repeated_rows_removed": result.repeated_rows_removed,
                "stopped_on_repetition": result.stopped_on_repetition,
            },
            section_id="1",
        )
        codes = [i.code for i in issues]
        # The truncation warning names the loop as its cause, not the budget.
        truncated = [i for i in issues if i.code == svc.OUTPUT_TRUNCATED_CODE]
        assert len(truncated) == 1, codes
        assert "repetition loop" in truncated[0].message
        assert "larger output budget would not help" in truncated[0].message
        assert "Advanced (agentic) extraction" in truncated[0].message
        assert "re-run" not in truncated[0].message
        found = [i for i in issues if i.code == svc.REPEATED_ROWS_CODE]
        assert len(found) == 1, codes
        assert "extraction stopped the response" in found[0].message
        assert "not yet written is absent" in found[0].message
        assert found[0].details["stopped_on_repetition"] == (
            result.stopped_on_repetition
        )

    def test_a_stopped_reply_the_repair_cannot_read_is_still_reported_truncated(
        self,
    ):
        """With no parsed rows nothing was trimmed, so the fragment keeps the
        truncation signal, and the warning does not claim rows were kept."""
        with patch(
            "idp_common.extraction.service.repair_truncated_json",
            return_value=(None, {"was_truncated": True}),
        ):
            svc, result = _streaming_invoke(
                _answer(UNIQUE_BEFORE_LOOP + LOOP_BLOCK * 37)
            )
        assert result.stopped_on_repetition is not None
        assert result.parsing_succeeded is False
        assert result.output_truncated is True
        issues = svc._build_extraction_issues(
            extracted_fields={},
            metadata={
                "output_truncated": True,
                "stopped_on_repetition": result.stopped_on_repetition,
            },
            section_id="1",
        )
        found = [i for i in issues if i.code == svc.REPEATED_ROWS_CODE]
        assert len(found) == 1
        assert "kept once" not in found[0].message
        assert svc.OUTPUT_TRUNCATED_CODE in [i.code for i in issues]
