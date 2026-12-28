# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``packet.schema_enforcement`` on the packet calls of classification (#2041).

A packet call asks for a ``segments`` array in prose, and a reply that does not
parse costs a re-prompt and then the window — for an unwindowed packet, the whole
document. ``schema_enforcement: tool`` sends the segments schema as a forced tool,
``native`` as a Bedrock structured-outputs JSON Schema, and ``none`` (the default)
sends neither, exactly as before the setting existed.

These tests drive the real service through ``bedrock.invoke_model``, so they see
the request as it leaves the service and the reply as the model would send it.
"""

from __future__ import annotations

import io
import json
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError

from idp_common.classification import schema_enforcement
from idp_common.classification.service import ClassificationService
from idp_common.config.models import ClassificationPacketConfig
from idp_common.models import Document, Page

HAIKU = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
NOVA = "us.amazon.nova-2-lite-v1:0"
OPUS_55 = "us.anthropic.claude-opus-5-5"

PACKET_PROMPT = "Return a segments array.\n{DOCUMENT_TEXT}"
CLASSES = ("invoice", "receipt", "bank_statement")


def _png() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (1, 1), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def _classes(*names: str) -> List[Dict[str, Any]]:
    return [
        {
            "$id": name,
            "x-aws-idp-document-type": name,
            "type": "object",
            "description": f"A {name}",
            "properties": {},
        }
        for name in names
    ]


def _packet(mode: Optional[str]) -> Dict[str, Any]:
    packet: Dict[str, Any] = {
        "system_prompt": "You split packets.",
        "task_prompt": PACKET_PROMPT,
        "window_pages": "0",
    }
    if mode is not None:
        packet["schema_enforcement"] = mode
    return packet


def _combined_service(
    mode: Optional[str],
    *,
    model: str = HAIKU,
    confidence: str = "verbalized",
    block: str = "<class-confidence/>",
) -> ClassificationService:
    return ClassificationService(
        region="us-west-2",
        config={
            "classes": _classes(*CLASSES),
            "classification": {
                "strategy": "combined",
                "combined": {
                    "granularity": "packet",
                    "packet": _packet(mode),
                    "llm": {
                        "model": model,
                        "confidence": {
                            "mode": confidence,
                            "task_prompt_verbalized_packet": block,
                            "task_prompt_verbalized": block,
                            "task_prompt_topk_packet": block,
                            "task_prompt_topk": block,
                        },
                    },
                },
            },
        },
    )


def _splitting_service(mode: Optional[str]) -> ClassificationService:
    return ClassificationService(
        region="us-west-2",
        config={
            "classes": _classes(*CLASSES),
            "classification": {
                "strategy": "split_then_classify",
                "split_then_classify": {
                    "splitting": {
                        "llm": {
                            "model": HAIKU,
                            "granularity": "packet",
                            "packet": _packet(mode),
                        }
                    }
                },
            },
        },
    )


def _document(page_count: int) -> Document:
    return Document(
        id="doc-1",
        input_key="doc.pdf",
        pages={
            str(i): Page(
                page_id=str(i),
                image_uri=f"s3://b/{i}.jpg",
                parsed_text_uri=f"s3://b/{i}.txt",
            )
            for i in range(1, page_count + 1)
        },
    )


def _text_reply(payload: Any, stop: str = "end_turn") -> Dict[str, Any]:
    return {
        "response": {
            "stopReason": stop,
            "output": {"message": {"content": [{"text": json.dumps(payload)}]}},
        },
        "metering": {"Classification/bedrock/haiku": {"inputTokens": 100}},
    }


def _tool_reply(payload: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "response": {
            "stopReason": "tool_use",
            "output": {
                "message": {
                    "content": [
                        {
                            "toolUse": {
                                "toolUseId": "t1",
                                "name": schema_enforcement.PACKET_TOOL_NAME,
                                "input": payload,
                            }
                        }
                    ]
                }
            },
        },
        "metering": {"Classification/bedrock/haiku": {"inputTokens": 100}},
    }


def _run(service: ClassificationService, document: Document, replies: List[Any]):
    with (
        patch("idp_common.s3.get_text_content", return_value="page text"),
        patch("idp_common.image.prepare_image", return_value=_png()),
        patch("idp_common.bedrock.invoke_model", side_effect=replies) as invoke,
    ):
        result = service.packet_classify_document(document)
    return result, invoke


SEGMENTS = {
    "segments": [
        {
            "ordinal_start_page": 1,
            "ordinal_end_page": 2,
            "type": "invoice",
            "reason": "title",
            "confidence": 0.9,
        },
        {
            "ordinal_start_page": 3,
            "ordinal_end_page": 3,
            "type": "receipt",
            "reason": "title",
            "confidence": 0.8,
        },
    ]
}


@pytest.fixture(autouse=True)
def _clear_rejections():
    schema_enforcement._REJECTED.clear()
    yield
    schema_enforcement._REJECTED.clear()


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestSetting:
    def test_the_default_is_none(self):
        assert ClassificationPacketConfig().schema_enforcement == "none"
        service = _combined_service(None)
        assert service.config.classification.combined.packet.schema_enforcement == (
            "none"
        )

    @pytest.mark.parametrize(
        "value, expected",
        [("tool", "tool"), ("NATIVE", "native"), (" none ", "none"), ("", "none")],
    )
    def test_values_are_normalised(self, value, expected):
        assert (
            ClassificationPacketConfig(schema_enforcement=value).schema_enforcement
            == expected
        )

    def test_an_unknown_value_is_refused(self):
        with pytest.raises(ValueError, match="schema_enforcement must be one of"):
            ClassificationPacketConfig(schema_enforcement="forced")


# --------------------------------------------------------------------------
# Schema construction
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestSchema:
    def _items(self, schema: Dict[str, Any]) -> Dict[str, Any]:
        return schema["properties"]["segments"]["items"]

    def test_the_combined_schema_names_the_classes_and_requires_confidence(self):
        schema = schema_enforcement.build_segments_schema(
            CLASSES, require_class=True, confidence_mode="verbalized"
        )
        items = self._items(schema)
        assert items["properties"]["type"]["enum"] == list(CLASSES)
        assert items["properties"]["ordinal_start_page"]["type"] == "integer"
        assert items["properties"]["ordinal_end_page"]["type"] == "integer"
        assert set(items["required"]) == {
            "ordinal_start_page",
            "ordinal_end_page",
            "type",
            "reason",
            "confidence",
        }
        assert schema["required"] == ["segments"]

    def test_topk_requires_candidates_from_the_class_enum(self):
        items = self._items(
            schema_enforcement.build_segments_schema(
                CLASSES, require_class=True, confidence_mode="topk"
            )
        )
        assert "candidates" in items["required"]
        assert "confidence" not in items["properties"]
        candidate = items["properties"]["candidates"]["items"]
        assert candidate["properties"]["class"]["enum"] == list(CLASSES)
        assert candidate["required"] == ["class", "probability"]

    def test_confidence_off_requires_no_confidence_but_still_allows_one(self):
        """Enforcement must not remove a key the packet parser reads: with no
        confidence asked for, both keys stay allowed, as optional ones."""
        items = self._items(
            schema_enforcement.build_segments_schema(
                CLASSES, require_class=True, confidence_mode="off"
            )
        )
        assert "confidence" not in items["required"]
        assert "candidates" not in items["required"]
        assert {"confidence", "candidates"} <= set(items["properties"])
        prepared = schema_enforcement.prepare_segments_schema(
            schema_enforcement.build_segments_schema(
                CLASSES, require_class=True, confidence_mode="off"
            )
        )
        segment = prepared.schema["properties"]["segments"]["items"]
        assert "confidence" in segment["properties"]
        assert "confidence" not in segment["required"]

    def test_the_splitting_schema_asks_for_ranges_only(self):
        items = self._items(
            schema_enforcement.build_segments_schema(
                CLASSES, require_class=False, confidence_mode="topk"
            )
        )
        assert set(items["properties"]) == {
            "ordinal_start_page",
            "ordinal_end_page",
            "boundary_reason",
        }

    def test_preparation_closes_every_object_and_keeps_pages_non_nullable(self):
        """The shared preparation would otherwise spend its union allowance on
        making required scalars nullable, so a page number could come back null
        and the segment would be dropped."""
        prepared = schema_enforcement.prepare_segments_schema(
            schema_enforcement.build_segments_schema(
                CLASSES, require_class=True, confidence_mode="topk"
            )
        )
        assert prepared.fits
        schema = prepared.schema
        items = self._items(schema)
        assert schema["additionalProperties"] is False
        assert items["additionalProperties"] is False
        assert (
            items["properties"]["candidates"]["items"]["additionalProperties"] is False
        )
        assert items["properties"]["ordinal_start_page"] == {
            "type": "integer",
            "description": "First page of this document, counting from 1.",
        }
        assert prepared.union_properties == 0
        assert prepared.optional_properties == 0


# --------------------------------------------------------------------------
# The request
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestRequest:
    def test_none_sends_neither_a_tool_nor_an_output_format(self):
        result, invoke = _run(
            _combined_service("none"), _document(3), [_text_reply(SEGMENTS)]
        )
        kwargs = invoke.call_args.kwargs
        assert "tool_config" not in kwargs
        assert "tool_choice" not in kwargs
        assert "output_config" not in kwargs
        assert [s.page_ids for s in result.sections] == [["1", "2"], ["3"]]

    def test_an_unset_setting_sends_the_request_unchanged(self):
        """A configuration that predates the setting gets today's request."""
        _, invoke = _run(_combined_service(None), _document(3), [_text_reply(SEGMENTS)])
        kwargs = invoke.call_args.kwargs
        assert not {"tool_config", "tool_choice", "output_config"} & set(kwargs)

    def test_tool_forces_the_segments_tool(self):
        _, invoke = _run(
            _combined_service("tool"), _document(3), [_tool_reply(SEGMENTS)]
        )
        kwargs = invoke.call_args.kwargs
        spec = kwargs["tool_config"]["tools"][0]["toolSpec"]
        assert spec["name"] == schema_enforcement.PACKET_TOOL_NAME
        items = spec["inputSchema"]["json"]["properties"]["segments"]["items"]
        assert items["properties"]["type"]["enum"] == list(CLASSES)
        assert kwargs["tool_choice"] == {
            "tool": {"name": schema_enforcement.PACKET_TOOL_NAME}
        }
        assert "output_config" not in kwargs

    def test_native_sends_a_structured_outputs_schema(self):
        _, invoke = _run(
            _combined_service("native"), _document(3), [_text_reply(SEGMENTS)]
        )
        kwargs = invoke.call_args.kwargs
        fmt = kwargs["output_config"]["textFormat"]
        assert fmt["type"] == "json_schema"
        sent = json.loads(fmt["structure"]["jsonSchema"]["schema"])
        items = sent["properties"]["segments"]["items"]
        assert items["properties"]["type"]["enum"] == list(CLASSES)
        assert "confidence" in items["required"]
        assert "tool_config" not in kwargs

    @pytest.mark.parametrize("confidence", ["verbalized", "topk"])
    def test_no_confidence_is_required_when_its_prompt_block_is_empty(self, confidence):
        """An empty block means the prompt asks for no confidence, so the schema
        must not require one either, or the model is made to invent it."""
        _, invoke = _run(
            _combined_service("native", confidence=confidence, block=""),
            _document(3),
            [_text_reply(SEGMENTS)],
        )
        fmt = invoke.call_args.kwargs["output_config"]["textFormat"]
        sent = json.loads(fmt["structure"]["jsonSchema"]["schema"])
        items = sent["properties"]["segments"]["items"]
        # Not required, since the prompt asks for none, but still allowed: the
        # packet parser reads either key whenever a reply carries it.
        assert "confidence" not in items["required"]
        assert "candidates" not in items["required"]
        assert {"confidence", "candidates"} <= set(items["properties"])

    def test_the_splitting_call_gets_the_ranges_only_schema(self):
        service = _splitting_service("native")
        with (
            patch("idp_common.s3.get_text_content", return_value="page text"),
            patch("idp_common.image.prepare_image", return_value=_png()),
            patch(
                "idp_common.bedrock.invoke_model",
                return_value=_text_reply(
                    {"segments": [{"ordinal_start_page": 1, "ordinal_end_page": 2}]}
                ),
            ) as invoke,
        ):
            segments, _, errors = service._packet_segments(
                _document(2), stage=ClassificationService.STAGE_SPLITTING
            )
        assert not errors
        assert [s.page_ids for s in segments] == [["1", "2"]]
        sent = json.loads(
            invoke.call_args.kwargs["output_config"]["textFormat"]["structure"][
                "jsonSchema"
            ]["schema"]
        )
        assert "type" not in sent["properties"]["segments"]["items"]["properties"]


# --------------------------------------------------------------------------
# The reply
# --------------------------------------------------------------------------


@pytest.mark.unit
class TestReply:
    def test_a_tool_reply_with_no_text_is_read_from_the_tool_input(self):
        """With a forced tool the reply has no text block at all, which the text
        parse would read as a reply that is not JSON."""
        result, invoke = _run(
            _combined_service("tool"), _document(3), [_tool_reply(SEGMENTS)]
        )
        assert invoke.call_count == 1
        assert [(s.page_ids, s.classification) for s in result.sections] == [
            (["1", "2"], "invoice"),
            (["3"], "receipt"),
        ]
        assert result.sections[0].confidence == pytest.approx(0.9)

    def test_a_native_reply_is_parsed_without_the_text_heuristics(self):
        reply = _text_reply(SEGMENTS)
        result, invoke = _run(_combined_service("native"), _document(3), [reply])
        assert invoke.call_count == 1
        assert "output_config" in invoke.call_args.kwargs
        assert [s.classification for s in result.sections] == ["invoice", "receipt"]

    def test_a_native_reply_cut_off_at_max_tokens_is_not_trusted(self):
        """A structured reply that stopped at max_tokens is incomplete under
        constrained decoding too, so it is left to the text path, which reports
        it as cut off when it does not parse."""
        native = {"output_config": {"textFormat": {}}}
        assert schema_enforcement.structured_reply(_text_reply(SEGMENTS), native) == (
            SEGMENTS
        )
        assert (
            schema_enforcement.structured_reply(
                _text_reply(SEGMENTS, stop="max_tokens"), native
            )
            is None
        )

    def test_a_prose_answer_to_the_tool_falls_back_to_the_text_parse(self):
        result, invoke = _run(
            _combined_service("tool"), _document(3), [_text_reply(SEGMENTS)]
        )
        assert invoke.call_count == 1
        assert "tool_config" in invoke.call_args.kwargs
        assert [s.page_ids for s in result.sections] == [["1", "2"], ["3"]]

    def test_page_coverage_is_still_applied_to_a_structured_reply(self):
        """A schema guarantees the shape, not that the ranges cover the packet:
        the page the reply leaves out still joins its neighbour (#2037)."""
        short = {"segments": [dict(SEGMENTS["segments"][0])]}
        result, invoke = _run(
            _combined_service("native"), _document(3), [_text_reply(short)]
        )
        assert "output_config" in invoke.call_args.kwargs
        assert [s.page_ids for s in result.sections] == [["1", "2", "3"]]

    def test_an_out_of_range_segment_is_still_dropped(self):
        bad = {
            "segments": [
                dict(SEGMENTS["segments"][0]),
                dict(SEGMENTS["segments"][1], ordinal_start_page=9, ordinal_end_page=9),
            ]
        }
        result, _ = _run(_combined_service("tool"), _document(2), [_tool_reply(bad)])
        assert [s.page_ids for s in result.sections] == [["1", "2"]]


# --------------------------------------------------------------------------
# Where it cannot apply
# --------------------------------------------------------------------------


def _validation_error(message: str) -> ClientError:
    return ClientError(
        {"Error": {"Code": "ValidationException", "Message": message}}, "Converse"
    )


@pytest.mark.unit
class TestFallback:
    def test_native_on_a_model_without_structured_outputs_runs_as_none(self):
        _, invoke = _run(
            _combined_service("native", model=NOVA),
            _document(3),
            [_text_reply(SEGMENTS)],
        )
        assert "output_config" not in invoke.call_args.kwargs

    def test_a_repeated_skip_is_warned_once(self, caplog, monkeypatch):
        from idp_common.classification import service as service_module

        monkeypatch.setattr(service_module, "_SCHEMA_SKIP_WARNED", set())
        caplog.set_level("DEBUG", logger=service_module.logger.name)
        for _ in range(2):
            _run(
                _combined_service("native", model=NOVA),
                _document(3),
                [_text_reply(SEGMENTS)],
            )
        warnings = [
            r
            for r in caplog.records
            if r.levelname == "WARNING" and "was not applied" in r.getMessage()
        ]
        assert len(warnings) == 1

    def test_tool_on_a_model_that_rejects_forcing_runs_as_none(self):
        _, invoke = _run(
            _combined_service("tool", model=OPUS_55),
            _document(3),
            [_text_reply(SEGMENTS)],
        )
        assert "tool_config" not in invoke.call_args.kwargs

    def test_a_rejected_schema_is_retried_without_it_and_remembered(self):
        service = _combined_service("native")
        result, invoke = _run(
            service,
            _document(3),
            [_validation_error("Schema is too complex"), _text_reply(SEGMENTS)],
        )
        assert invoke.call_count == 2
        assert "output_config" in invoke.call_args_list[0].kwargs
        assert "output_config" not in invoke.call_args_list[1].kwargs
        assert [s.page_ids for s in result.sections] == [["1", "2"], ["3"]]
        # The next document on the same model and schema does not ask again.
        _, again = _run(service, _document(3), [_text_reply(SEGMENTS)])
        assert again.call_count == 1
        assert "output_config" not in again.call_args.kwargs

    def test_a_content_filter_block_is_not_retried_without_the_schema(self):
        _, invoke = _run(
            _combined_service("native"),
            _document(3),
            [_validation_error("Output blocked by content filtering policy")],
        )
        assert invoke.call_count == 1
        assert schema_enforcement._REJECTED == {}
