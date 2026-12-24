# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Schema enforcement for the packet calls of classification (#2041).

A packet call — combined classification at ``granularity: packet`` and the
splitting call of split-then-classify at ``granularity: packet`` — asks for a
``segments`` array in prose and parses whatever comes back. A reply that does not
parse costs a re-prompt, and one that still does not parse fails the window, which
for a packet of up to ``window_pages`` pages is the whole packet.

``packet.schema_enforcement`` puts the reply's shape on the request instead:

* ``none`` (the default): the prose contract only. Byte-for-byte today's request.
* ``tool``: the segments schema is declared as a Converse tool and the call is
  forced to use it (``toolChoice: tool``).
* ``native``: the segments schema is sent as a Bedrock structured-outputs JSON
  Schema (Converse ``outputConfig.textFormat``), so constrained decoding
  guarantees a reply that matches it. Claude models only.

The schema names the configured classes as an ``enum`` (combined call only — the
splitting call is asked for ranges, never a class), each segment's first and last
page as integers, and the confidence the call's ``confidence.mode`` asks for as a
required key: ``candidates`` in ``topk`` mode, ``confidence`` in ``verbalized``.
The prompt is not changed, and the reply still goes through the same segment
parser, class validation and page-coverage placement as a prose reply.

The rules for when it does not apply are the ones extraction's forced tool and
structured outputs follow (``idp_common.extraction.forced_tool`` and
``idp_common.extraction.structured_output``): the call runs exactly as it would
under ``none``, and says why in the log, when

* the route cannot carry a ``toolConfig`` or ``outputConfig`` (a Lambda hook, the
  GPT-5.x Responses API);
* ``tool`` is asked of a model that rejects a forced ``toolChoice`` (Claude Opus
  5.5 and 5.6, Sonnet 5.5 and 5.6), or ``native`` of a model whose card does not
  list structured outputs (Nova, Grok, Astra);
* Bedrock rejects the request with a ``ValidationException`` that is not a
  content-filter block, an input overflow or an image rejection. That request is
  retried once without the schema, and the rejection is remembered per model and
  schema for the life of the container.

A reply that does not carry the schema-shaped answer — a model that accepted the
tool and answered in prose, a structured reply cut off at ``max_tokens`` — falls
through to the ordinary text parse, so enforcement can only add a way for a reply
to be read, never remove one.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional, Sequence, Tuple

from idp_common.bedrock.structured_output import (
    PreparedSchema,
    converse_output_config,
    prepare_schema,
)
from idp_common.config.models import PACKET_SCHEMA_ENFORCEMENT_MODES

SCHEMA_ENFORCEMENT_NONE = "none"
SCHEMA_ENFORCEMENT_TOOL = "tool"
SCHEMA_ENFORCEMENT_NATIVE = "native"

#: The values ``packet.schema_enforcement`` accepts, validated by the config
#: model (``ClassificationPacketConfig``).
SCHEMA_ENFORCEMENT_MODES = PACKET_SCHEMA_ENFORCEMENT_MODES

#: The tool the ``tool`` mode forces. Stable, because tools render before the
#: system prompt in the prompt-cache prefix.
PACKET_TOOL_NAME = "report_segments"

#: ``jsonSchema.name`` for the ``native`` mode. Stable, because it is part of the
#: request Bedrock keys its 24-hour grammar cache on.
OUTPUT_FORMAT_NAME = "packet_segments"

_DESCRIPTION = (
    "The separate documents the packet contains, in page order. Every page shown "
    "belongs to exactly one segment, and page numbers count from 1 for the first "
    "page shown."
)

#: (model, request shape) fingerprint -> the reason Bedrock gave for rejecting it.
#: Per container, as on the extraction side: a deploy or a recycled container is
#: the right point to ask again. Bounded, so a stream of distinct class lists
#: cannot grow it without limit.
_REJECTED: Dict[str, str] = {}
_MAX_REJECTED = 256


def build_segments_schema(
    class_names: Optional[Sequence[str]],
    *,
    require_class: bool,
    confidence_mode: str,
) -> Dict[str, Any]:
    """The JSON Schema of a packet reply: ``{"segments": [...]}``.

    Property order follows the shipped prompts' ``<output-format>``, because
    constrained decoding writes properties in schema order: the pages, then the
    type, then the reason, then the confidence the prompt splices in last.

    Every property is required and none is nullable, which is the point: a
    segment without its pages is unusable, and a required confidence is what the
    call's ``confidence.mode`` asked for. With no confidence asked for, the combined
    call's schema still allows ``candidates`` and ``confidence`` as optional keys,
    because the packet parser reads them whenever a reply carries them.

    Args:
        class_names: The configured classes, in authored order. Ignored when
            ``require_class`` is False. Empty means the type is any string.
        require_class: True for the combined call, False for the splitting call,
            which is asked for page ranges only.
        confidence_mode: The call's ``confidence.mode``: ``topk`` adds a
            required ``candidates`` array, ``verbalized`` a required
            ``confidence`` number, anything else both as optional keys. Only
            read when ``require_class`` is True.
    """
    names = list(dict.fromkeys(class_names or ()))
    optional: Dict[str, Any] = {}
    type_schema: Dict[str, Any] = {"type": "string"}
    if names:
        type_schema["enum"] = names

    properties: Dict[str, Any] = {
        "ordinal_start_page": {
            "type": "integer",
            "description": "First page of this document, counting from 1.",
        },
        "ordinal_end_page": {
            "type": "integer",
            "description": "Last page of this document, counting from 1.",
        },
    }
    if require_class:
        properties["type"] = dict(type_schema, description="The document type.")
        properties["reason"] = {
            "type": "string",
            "description": "The evidence that places this document's start and end.",
        }
        candidates = {
            "type": "array",
            "minItems": 1,
            "description": (
                "The most likely document types for this segment, most "
                "likely first; the first is the reported type."
            ),
            "items": {
                "type": "object",
                "properties": {
                    "class": dict(type_schema),
                    "probability": {"type": "number"},
                },
                "required": ["class", "probability"],
            },
        }
        confidence = {
            "type": "number",
            "description": "Probability, from 0.0 to 1.0, that the type is correct.",
        }
        if confidence_mode == "topk":
            properties["candidates"] = candidates
        elif confidence_mode == "verbalized":
            properties["confidence"] = confidence
        else:
            # No confidence is asked for by the configuration, but the packet
            # parser reads either key whenever a reply carries it (a custom
            # prompt may ask for one), so both stay allowed, as optional keys.
            optional = {"candidates": candidates, "confidence": confidence}
    else:
        properties["boundary_reason"] = {
            "type": "string",
            "description": "The evidence that places this document's start and end.",
        }

    return {
        "type": "object",
        "properties": {
            "segments": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "properties": {**properties, **optional},
                    "required": list(properties),
                },
            }
        },
        "required": ["segments"],
    }


def prepare_segments_schema(schema: Dict[str, Any]) -> PreparedSchema:
    """Run the segments schema through the shared structured-outputs preparation.

    ``max_union=0``: the preparation would otherwise spend its union allowance
    making required scalars nullable, so the page numbers could come back
    ``null`` — a segment the parser would drop. The only optional properties are
    the two confidence keys of a call that asks for no confidence, which stay
    optional (well inside the optional-property limit) rather than nullable.
    """
    return prepare_schema(schema, max_union=0)


def _fingerprint(model_id: str, request: Dict[str, Any]) -> str:
    raw = json.dumps([model_id, request], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def rejected_reason(model_id: str, request: Dict[str, Any]) -> Optional[str]:
    """Why Bedrock rejected this enforcement request for this model, if it did."""
    return _REJECTED.get(_fingerprint(model_id, request))


def record_rejection(model_id: str, request: Dict[str, Any], reason: str) -> None:
    """Remember that Bedrock rejected this enforcement request for this model."""
    if len(_REJECTED) >= _MAX_REJECTED:
        _REJECTED.pop(next(iter(_REJECTED)))
    _REJECTED[_fingerprint(model_id, request)] = reason


def unsupported_reason(mode: str, model_id: str) -> Optional[str]:
    """Why ``mode`` cannot be used with ``model_id``, or None when it can."""
    from idp_common.bedrock.client import (
        forced_tool_choice_unsupported_reason,
        structured_output_unsupported_reason,
        tool_config_unsupported_reason,
    )

    if mode == SCHEMA_ENFORCEMENT_TOOL:
        reason = tool_config_unsupported_reason(model_id)
        if reason:
            return f"a tool cannot be sent on this route: {reason}"
        reason = forced_tool_choice_unsupported_reason(model_id)
        if reason:
            return f"this model rejects a forced tool: {reason}"
        return None
    if mode == SCHEMA_ENFORCEMENT_NATIVE:
        reason = structured_output_unsupported_reason(model_id)
        if reason:
            return f"structured outputs unavailable for this model: {reason}"
        return None
    return None


def plan_request(
    mode: str,
    model_id: str,
    class_names: Optional[Sequence[str]],
    *,
    require_class: bool,
    confidence_mode: str,
) -> Tuple[Dict[str, Any], Optional[str]]:
    """The extra ``invoke_model`` arguments for ``mode``, and a skip reason.

    Returns ``({}, None)`` under ``none``, which is what keeps the default request
    byte-for-byte unchanged, and ``({}, reason)`` when ``mode`` cannot apply. The
    arguments are deterministic for a given class list and confidence mode, so
    an unchanged configuration hits Bedrock's grammar cache and the prompt cache.
    """
    if mode not in (SCHEMA_ENFORCEMENT_TOOL, SCHEMA_ENFORCEMENT_NATIVE):
        return {}, None
    reason = unsupported_reason(mode, model_id)
    if reason:
        return {}, reason
    prepared = prepare_segments_schema(
        build_segments_schema(
            class_names, require_class=require_class, confidence_mode=confidence_mode
        )
    )
    if not prepared.fits or prepared.schema is None:
        return {}, f"the segments schema does not fit: {prepared.reason}"
    if mode == SCHEMA_ENFORCEMENT_TOOL:
        request: Dict[str, Any] = {
            "tool_config": {
                "tools": [
                    {
                        "toolSpec": {
                            "name": PACKET_TOOL_NAME,
                            "description": _DESCRIPTION,
                            "inputSchema": {"json": prepared.schema},
                        }
                    }
                ]
            },
            "tool_choice": {"tool": {"name": PACKET_TOOL_NAME}},
        }
    else:
        request = {
            "output_config": converse_output_config(
                prepared.schema, OUTPUT_FORMAT_NAME, _DESCRIPTION
            )
        }
    earlier = rejected_reason(model_id, request)
    if earlier:
        return {}, (
            f"Bedrock rejected this schema for this model earlier in this "
            f"container: {earlier}"
        )
    return request, None


def structured_reply(
    response_with_metering: Dict[str, Any], request: Dict[str, Any]
) -> Optional[Any]:
    """The schema-shaped answer in a reply, or None to use the text parse.

    ``tool``: the forced tool's ``input``. A model that accepted the tool and
    answered in prose returns None. ``native``: the reply text parsed as JSON,
    only when the reply ended normally (``end_turn``) — a ``max_tokens`` stop is
    incomplete under constrained decoding too, and the text path already reports
    it as cut off.
    """
    raw = response_with_metering.get("response", response_with_metering)
    if not isinstance(raw, dict):
        return None
    try:
        content = raw["output"]["message"].get("content", []) or []
    except (KeyError, TypeError, AttributeError):
        return None
    if "tool_config" in request:
        for item in content:
            tool_use = item.get("toolUse") if isinstance(item, dict) else None
            if (
                isinstance(tool_use, dict)
                and tool_use.get("name") == PACKET_TOOL_NAME
                and isinstance(tool_use.get("input"), dict)
            ):
                return tool_use["input"]
        return None
    if "output_config" in request:
        if raw.get("stopReason") != "end_turn":
            return None
        text = "".join(
            item["text"]
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        )
        try:
            return json.loads(text)
        except (TypeError, ValueError, RecursionError):
            return None
    return None


def requested_mode(request: Dict[str, Any]) -> str:
    """The mode a planned request carries: ``tool``, ``native`` or ``none``."""
    if "tool_config" in request:
        return SCHEMA_ENFORCEMENT_TOOL
    if "output_config" in request:
        return SCHEMA_ENFORCEMENT_NATIVE
    return SCHEMA_ENFORCEMENT_NONE


def class_names_in_order(document_types: Sequence[Any]) -> List[str]:
    """The configured class names in authored order, without duplicates."""
    return list(dict.fromkeys(dt.type_name for dt in document_types))
