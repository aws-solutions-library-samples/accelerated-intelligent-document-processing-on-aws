# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Degenerate Bedrock OCR pages: detection, retry, repair and the document warning.

The degenerate fixture is a real page: page 3 of the benchmark document
``longdesc_100.pdf`` as Nova 2 Lite transcribed it in a run that ran away to its
output cap, a table header followed by 959,424 spaces. It is stored trimmed and
rebuilt here, and the rebuild is checked against the sha256 of the page as it was
written to ``result.json``, so these tests exercise the exact string.

The clean fixtures are what a false positive would cost most on: the clean
transcription of the same page (its widest run of spaces is 90), and synthetic
dense tables, widely spaced forms, an indented code listing and a blank ledger.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest

import idp_common.ocr.service as service_module
from idp_common.config.models import IDPConfig
from idp_common.models import Document
from idp_common.ocr import degenerate_page
from idp_common.ocr.degenerate_page import (
    DegeneratePageLimits,
    assess_page_text,
    collapse_runaway_whitespace,
)
from idp_common.ocr.service import OcrService

pytestmark = pytest.mark.unit

RESOURCES = Path(__file__).resolve().parents[2] / "resources" / "ocr"
LIMITS = DegeneratePageLimits()


def _degenerate_text() -> str:
    spec = json.loads((RESOURCES / "degenerate_llm_ocr_page.json").read_text())
    text = spec["head"] + spec["run_char"] * spec["run_length"]
    assert len(text) == spec["chars"]
    assert hashlib.sha256(text.encode()).hexdigest() == spec["sha256"]
    return text


DEGENERATE = _degenerate_text()
CLEAN_PAGE = json.loads((RESOURCES / "clean_llm_ocr_page.json").read_text())["text"]


def _dense_table(rows: int = 60) -> str:
    header = (
        "| Date       | Description"
        + " " * 40
        + "| Ref      | Debit     | Credit    | Balance    |"
    )
    sep = (
        "|"
        + "-" * 12
        + "|"
        + "-" * 51
        + "|"
        + "-" * 10
        + "|"
        + "-" * 11
        + "|"
        + "-" * 11
        + "|"
        + "-" * 12
        + "|"
    )
    out = [header, sep]
    for i in range(rows):
        desc = f"Card purchase merchant {i * 37 % 997} store #{i}"
        out.append(
            f"| 2026-01-{i % 28 + 1:02d} | {desc:<49} | {i * 7919 % 100000:08d} "
            f"| {i * 13.37:9.2f} | {'':9} | {10000 - i * 3.1:10.2f} |"
        )
    return "\n".join(out)


def _spaced_form(lines: int = 90) -> str:
    out = []
    for i in range(lines):
        out.append(
            f"Field {i}:"
            + " " * 120
            + f"value {i}"
            + " " * 60
            + f"Initials: {chr(65 + i % 26)}"
        )
        out.append(" " * 150)
    return "\n".join(out)


def _code_listing(blocks: int = 60) -> str:
    out = []
    for i in range(blocks):
        out.append(f"def handler_{i}(event, context):")
        out.append(f"    for item in event['records_{i}']:")
        out.append("        if item.get('status') == 'ok':")
        out.append(f"            total_{i} = item['amount'] * {i}")
        out.append("                " + " " * 24 + "# aligned comment")
        out.append("")
    return "\n".join(out)


def _blank_ledger(rows: int = 200) -> str:
    return "\n".join(["|" + " " * 30 + "|" + " " * 20 + "|" + " " * 20 + "|"] * rows)


class TestDetection:
    def test_the_real_runaway_page_is_degenerate(self):
        a = assess_page_text(DEGENERATE, LIMITS, "max_tokens")
        assert a.degenerate
        assert "whitespace_run" in a.reasons
        assert "low_text_density" in a.reasons
        assert a.non_whitespace_chars == 17
        assert a.longest_whitespace_run == 959424

    @pytest.mark.parametrize(
        "name,text",
        [
            ("clean transcription of the same page", CLEAN_PAGE),
            ("dense table", _dense_table()),
            ("form with wide spacing", _spaced_form()),
            ("code listing", _code_listing()),
            ("blank ledger that ended on its own", _blank_ledger()),
        ],
    )
    @pytest.mark.parametrize("stop_reason", ["end_turn", None])
    def test_clean_pages_are_not_flagged(self, name, text, stop_reason):
        assert len(text) > 2000, name
        a = assess_page_text(text, LIMITS, stop_reason)
        assert not a.degenerate, (name, a)

    def test_a_long_page_of_clean_text_is_still_clean_at_the_output_cap(self):
        # A dense page that legitimately ran to the cap is truncated, not looping.
        text = _dense_table(rows=200)
        assert len(text) >= LIMITS.min_chars
        assert not assess_page_text(text, LIMITS, "max_tokens").degenerate

    def test_a_loop_that_ran_to_the_cap_is_repetition(self):
        text = "| 0.00 " * 20000
        a = assess_page_text(text, LIMITS, "max_tokens")
        assert a.reasons == ("repetition",)
        # The same text ending on its own is a repetitive page, not a loop.
        assert not assess_page_text(text, LIMITS, "end_turn").degenerate

    def test_whitespace_spread_over_short_runs_is_low_density(self):
        text = "Header\n" + " \n" * 20000
        a = assess_page_text(text, LIMITS, "max_tokens")
        assert "low_text_density" in a.reasons
        assert "repetition" not in a.reasons

    def test_detection_is_linear_on_the_runaway_page(self):
        # The page this exists for is a megabyte of spaces; a backtracking
        # pattern turns that into minutes (see ocr_markup's handwriting regex).
        start = time.perf_counter()
        for _ in range(3):
            assess_page_text(DEGENERATE, LIMITS, "max_tokens")
            collapse_runaway_whitespace(DEGENERATE, LIMITS)
        assert time.perf_counter() - start < 3.0


class TestRepair:
    def test_runaway_whitespace_collapses_and_keeps_every_character(self):
        repaired = collapse_runaway_whitespace(DEGENERATE, LIMITS)
        assert repaired == "| Date       | Description "
        assert "".join(repaired.split()) == "".join(DEGENERATE.split())

    def test_a_run_containing_a_line_break_becomes_a_line_break(self):
        text = "row one" + " " * 3000 + "\n" + " " * 10 + "row two"
        assert collapse_runaway_whitespace(text, LIMITS) == "row one\nrow two"

    @pytest.mark.parametrize(
        "text", [CLEAN_PAGE, _dense_table(), _spaced_form(), _code_listing()]
    )
    def test_clean_pages_are_returned_byte_for_byte(self, text):
        assert collapse_runaway_whitespace(text, LIMITS) is text


class TestConfig:
    def test_defaults_match_the_module_defaults(self):
        cfg = IDPConfig(ocr={"backend": "bedrock"}).ocr.degenerate_page
        assert DegeneratePageLimits.from_config(cfg) == DegeneratePageLimits()

    def test_stored_strings_and_cleared_values_parse(self):
        cfg = IDPConfig(
            ocr={
                "degenerate_page": {
                    "enabled": "false",
                    "max_whitespace_run": "2000",
                    "min_chars": "",
                    "min_non_whitespace_ratio": None,
                    "max_compression_ratio": "80",
                }
            }
        ).ocr.degenerate_page
        assert cfg.enabled is False
        assert cfg.max_whitespace_run == 2000
        assert cfg.min_chars == 10000
        assert cfg.min_non_whitespace_ratio == 0.05
        assert cfg.max_compression_ratio == 80.0
        assert cfg.retry_temperature == 0.5
        assert IDPConfig(ocr={"degenerate_page": None}).ocr.degenerate_page.enabled

    def test_system_defaults_carry_the_block(self):
        from idp_common.config import system_defaults

        path = Path(system_defaults.__file__).parent / "base-ocr.yaml"
        import yaml

        block = yaml.safe_load(path.read_text())["ocr"]["degenerate_page"]
        cfg = IDPConfig(ocr={"degenerate_page": block}).ocr.degenerate_page
        assert DegeneratePageLimits.from_config(cfg) == DegeneratePageLimits()


# --- service: retry, repair, metering and the document warning --------------


def _reply(text: str, stop: str, tokens: int) -> Dict[str, Any]:
    return {
        "response": {
            "output": {"message": {"content": [{"text": text}]}},
            "stopReason": stop,
        },
        "metering": {
            "OCR/bedrock/us.amazon.nova-2-lite-v1:0": {
                "inputTokens": 329,
                "outputTokens": tokens,
            }
        },
    }


RUNAWAY = _reply(DEGENERATE, "max_tokens", 10000)
CLEAN = _reply(CLEAN_PAGE, "end_turn", 1429)


def _service(**degenerate: Any) -> OcrService:
    ocr: Dict[str, Any] = {
        "backend": "bedrock",
        "model_id": "us.amazon.nova-2-lite-v1:0",
        "system_prompt": "sys",
        "task_prompt": "task",
    }
    if degenerate:
        ocr["degenerate_page"] = degenerate
    with patch("boto3.client", side_effect=lambda name, **kw: MagicMock()):
        return OcrService(config={"ocr": ocr})


class _Writes:
    def __init__(self) -> None:
        self.by_key: Dict[str, Any] = {}

    def write_content(self, content, bucket, key, content_type=None):
        self.by_key[key] = content


def _run_page(service: OcrService, replies: List[Any]):
    """Run one PDF page through _process_page_with_image with scripted replies."""
    mock_bedrock = MagicMock()
    mock_bedrock.invoke_model.side_effect = replies
    mock_bedrock.extract_text_from_response.side_effect = lambda r: r["response"][
        "output"
    ]["message"]["content"][0]["text"]
    writes = _Writes()
    with (
        patch.object(service_module, "bedrock", mock_bedrock),
        patch.object(service_module, "image", MagicMock()),
        patch.object(service_module, "s3", writes),
    ):
        result, metering = service._process_page_with_image(2, b"jpeg", "out", "doc")
    return result, metering, writes, mock_bedrock


class TestService:
    def test_a_clean_page_is_one_call_and_untouched(self):
        result, metering, writes, mb = _run_page(_service(), [CLEAN])
        assert mb.invoke_model.call_count == 1
        assert writes.by_key["doc/pages/3/result.json"] == {"text": CLEAN_PAGE}
        assert "degenerate_page" not in result

    def test_a_runaway_page_is_retried_and_the_clean_retry_used(self):
        result, metering, writes, mb = _run_page(_service(), [RUNAWAY, CLEAN])
        assert mb.invoke_model.call_count == 2
        assert writes.by_key["doc/pages/3/result.json"] == {"text": CLEAN_PAGE}
        # Both calls were billed, so both are metered.
        usage = metering["OCR/bedrock/us.amazon.nova-2-lite-v1:0"]
        assert usage["outputTokens"] == 11429
        # ...without adding the retry's usage to the first response's record.
        assert (
            RUNAWAY["metering"]["OCR/bedrock/us.amazon.nova-2-lite-v1:0"][
                "outputTokens"
            ]
            == 10000
        )
        assert "degenerate_page" not in result
        # The raw artifact is the retry's, matching the text that was kept.
        assert writes.by_key["doc/pages/3/rawText.json"]["stopReason"] == "end_turn"

    def test_the_retry_is_not_the_same_request(self):
        # The same request straight after a runaway usually repeats it, so the
        # retry samples warmer; the page call itself is unchanged.
        _, _, _, mb = _run_page(_service(), [RUNAWAY, CLEAN])
        first, second = mb.invoke_model.call_args_list
        assert (first.kwargs["temperature"], first.kwargs["top_p"]) == (0.0, 0.1)
        assert (second.kwargs["temperature"], second.kwargs["top_p"]) == (0.5, 0.9)
        _, _, _, mb = _run_page(
            _service(retry_temperature="0.2", retry_top_p=0.5), [RUNAWAY, CLEAN]
        )
        second = mb.invoke_model.call_args_list[1]
        assert (second.kwargs["temperature"], second.kwargs["top_p"]) == (0.2, 0.5)

    def test_a_page_degenerate_twice_is_repaired_and_flagged(self):
        result, metering, writes, mb = _run_page(_service(), [RUNAWAY, RUNAWAY])
        assert mb.invoke_model.call_count == 2
        text = writes.by_key["doc/pages/3/result.json"]["text"]
        assert text == "| Date       | Description "
        lines = writes.by_key["doc/pages/3/pageData.json"]["lines"]
        assert [line["text"] for line in lines] == [text.strip()] or [
            line["text"] for line in lines
        ] == [text]
        issue = result["degenerate_page"]
        assert issue.stage == "ocr"
        assert issue.severity == "warning"
        assert issue.code == degenerate_page.ISSUE_CODE
        assert issue.details["page_id"] == "3"
        assert issue.details["calls"] == 2
        assert issue.details["longest_whitespace_run"] == 959424
        assert issue.details["repaired_chars"] == len(text)
        assert issue.details["stop_reason"] == "max_tokens"
        assert "page 3" in issue.message
        assert (
            metering["OCR/bedrock/us.amazon.nova-2-lite-v1:0"]["outputTokens"] == 20000
        )

    def test_a_failed_retry_repairs_the_first_answer(self):
        result, _, writes, _ = _run_page(
            _service(), [RUNAWAY, RuntimeError("throttled")]
        )
        assert writes.by_key["doc/pages/3/result.json"]["text"] == (
            "| Date       | Description "
        )
        issue = result["degenerate_page"]
        assert "RuntimeError" in issue.details["retry_error"]
        assert "could not be read again" in issue.message

    def test_retry_off_repairs_without_a_second_call(self):
        result, _, writes, mb = _run_page(_service(retry=False), [RUNAWAY])
        assert mb.invoke_model.call_count == 1
        assert writes.by_key["doc/pages/3/result.json"]["text"] == (
            "| Date       | Description "
        )
        assert result["degenerate_page"].details["calls"] == 1

    def test_checks_off_keep_the_page_as_returned(self):
        result, _, writes, mb = _run_page(_service(enabled=False), [RUNAWAY])
        assert mb.invoke_model.call_count == 1
        assert writes.by_key["doc/pages/3/result.json"] == {"text": DEGENERATE}
        assert "degenerate_page" not in result

    def test_the_warning_reaches_the_document(self):
        service = _service()
        issue = _run_page(service, [RUNAWAY, RUNAWAY])[0]["degenerate_page"]
        document = Document(id="d")
        service._record_degenerate_page(document, {"degenerate_page": issue})
        service._record_degenerate_page(document, {"image_uri": "s3://x"})
        assert [i.code for i in document.processing_issues] == ["ocr_page_degenerate"]
        # It survives the Step Functions hand-off.
        restored = Document.from_dict(document.to_dict())
        assert restored.processing_issues[0].details["page_id"] == "3"


# --- rollback safety ---------------------------------------------------------


class TestRollbackSafety:
    """A stack update stores ``ocr.degenerate_page``; a rollback then runs the
    previous release's code over that record.

    ``UpdateDefaultConfig`` writes the system defaults into ``Config#default`` on
    every stack update, and a CloudFormation rollback (or a downgrade) reverts the
    code without reverting that record. A value the old models cannot parse wedges
    the rollback (``test_rollback_safe_serialization.py`` holds the earlier
    instances). Verified directly against the published 0.6.18 tree: its
    ``get_configuration``, ``get_merged_configuration``, ``UpdateDefaultConfig``'s
    merge-and-save and ``validate_config`` all accept a record carrying this block
    (it is logged and ignored as an unknown nested key). These tests pin the
    properties that verdict rests on, so a later change cannot quietly remove them.
    """

    def test_older_ocr_model_ignores_the_block(self):
        # The previous release's OCRConfig is this one without the field: same
        # extra policy, same everything else.
        from pydantic import create_model

        from idp_common.config.models import OCRConfig

        fields = {
            name: (info.annotation, info)
            for name, info in OCRConfig.model_fields.items()
            if name != "degenerate_page"
        }
        # cast: create_model's overloads cannot type a field mapping built at
        # run time, which is the point here.
        build: Any = create_model
        previous = build(
            "PreviousOCRConfig", __config__=OCRConfig.model_config, **fields
        )
        stored = IDPConfig(ocr={"backend": "bedrock"}).model_dump(mode="json")["ocr"]
        assert "degenerate_page" in stored
        loaded = previous.model_validate(stored)
        assert not hasattr(loaded, "degenerate_page")

    def test_the_models_on_the_path_do_not_forbid_unknown_keys(self):
        from idp_common.config.models import OCRConfig

        for model in (IDPConfig, OCRConfig):
            assert model.model_config.get("extra") != "forbid", model.__name__

    def test_no_default_is_a_value_older_validators_reject(self):
        # None and integer 0 are the two shapes that wedged earlier rollbacks.
        for name, info in degenerate_page_config_fields().items():
            default = info.get_default(call_default_factory=True)
            assert default is not None and default != 0, name

    def test_a_record_written_by_the_previous_release_gets_the_defaults(self):
        # Downgrade then upgrade: the record has no block at all.
        cfg = IDPConfig(ocr={"backend": "bedrock", "max_tokens": "10000"})
        limits = DegeneratePageLimits.from_config(cfg.ocr.degenerate_page)
        assert limits == DegeneratePageLimits()


def degenerate_page_config_fields() -> Dict[str, Any]:
    from idp_common.config.models import DegeneratePageConfig

    return dict(DegeneratePageConfig.model_fields)
