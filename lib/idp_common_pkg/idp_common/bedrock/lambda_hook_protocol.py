# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The versioned envelope of a LambdaHook request, and the checks on its reply.

A LambdaHook is a ``GENAIIDP-`` Lambda function that ``BedrockClient`` invokes in
place of a Bedrock model. Two fields identify what a request asks for:

``protocolVersion``
    Absent means version 1: the single-message Converse request every hook has
    received since the hook existed (``modelId``, one user message, ``system``,
    ``inferenceConfig``, ``context``). Such a request is sent exactly as before,
    with neither field, so a hook written for it keeps working unchanged.
    Version 2 is set per call, never per hook, on a request a version 1 hook
    cannot answer correctly.
``operation``
    What the version 2 request asks for: ``converse`` (the default) or ``embed``.

A version 1 hook ignores fields it does not know, so it cannot be relied on to
refuse a version 2 request; it would answer as if it were a version 1 one. The
client therefore requires every version 2 reply to echo ``protocolVersion: 2``,
and treats a reply without it as an error naming the hook rather than as an
answer. Each operation adds the checks on its own reply below.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

PROTOCOL_VERSION_FIELD = "protocolVersion"
OPERATION_FIELD = "operation"

#: The version this module builds. Version 1 has no number on the wire.
PROTOCOL_VERSION_2 = 2

OPERATION_CONVERSE = "converse"
OPERATION_EMBED = "embed"


class LambdaHookConfigurationError(ValueError):
    """A hook call cannot be made as configured: no ARN, or not a ``GENAIIDP-`` one.

    A ``ValueError``, as it always was; the subclass lets a caller tell a hook that
    was never reachable from a request that failed.
    """


class LambdaHookProtocolError(ValueError):
    """A hook's reply does not follow the protocol version its request named.

    Not retried: the hook answered, and asking it again would get the same
    answer. The message names the hook and what was missing.
    """


def _hook_name(lambda_arn: str) -> str:
    # The bare function name, as metering uses it; repeated here rather than
    # imported so this module stays free of the client.
    if ":function:" in lambda_arn:
        return lambda_arn.split(":function:", 1)[1].split(":", 1)[0]
    return lambda_arn


def require_version_2_reply(
    reply: Any, lambda_arn: str, operation: str
) -> Dict[str, Any]:
    """``reply`` when it is a JSON object echoing ``protocolVersion: 2``.

    Raises:
        LambdaHookProtocolError: When it is not, naming the hook and the
            operation, so a hook written for version 1 is reported rather than
            read as an answer.
    """
    name = _hook_name(lambda_arn)
    if not isinstance(reply, dict):
        raise LambdaHookProtocolError(
            f"LambdaHook {name} answered a protocolVersion 2 '{operation}' request "
            f"with a {type(reply).__name__}, not a JSON object."
        )
    version = reply.get(PROTOCOL_VERSION_FIELD)
    # bool is an int subclass; True is not the number 2.
    if isinstance(version, bool) or version != PROTOCOL_VERSION_2:
        raise LambdaHookProtocolError(
            f"LambdaHook {name} answered a protocolVersion 2 '{operation}' request "
            f"without echoing protocolVersion: 2 (got {version!r}). A hook written "
            "for protocol version 1 ignores the version 2 fields and answers as "
            "version 1, so its reply is refused. Update the hook to handle "
            f"operation '{operation}' and return protocolVersion: 2; see "
            "docs/lambda-hook-inference.md."
        )
    return reply


# ---------------------------------------------------------------------------
# embed
# ---------------------------------------------------------------------------


def build_embed_payload(
    inputs: List[Dict[str, Any]],
    input_type: Optional[str],
    context: str,
) -> Dict[str, Any]:
    """A version 2 ``embed`` request for ``inputs``.

    Each input is ``{"text": ...}``, ``{"image": <Converse image block>}`` or
    both, one vector per input. Images arrive as S3 references, as they do in a
    Converse request. ``inputType`` is the purpose the caller states
    (``search_document``, ``search_query``, ``clustering``, ``classification``),
    which a model that distinguishes them (Cohere Embed) needs; a hook may ignore
    it.
    """
    payload: Dict[str, Any] = {
        PROTOCOL_VERSION_FIELD: PROTOCOL_VERSION_2,
        OPERATION_FIELD: OPERATION_EMBED,
        "modelId": "LambdaHook",
        "inputs": inputs,
        "context": context,
    }
    if input_type:
        payload["inputType"] = input_type
    return payload


def parse_embed_reply(reply: Any, lambda_arn: str, expected: int) -> List[List[float]]:
    """The vectors of a version 2 ``embed`` reply, one per input.

    The reply is ``{"protocolVersion": 2, "embeddings": [[...], ...],
    "usage": {...}}``. Each vector must be a non-empty list of finite numbers,
    and there must be exactly ``expected`` of them, in input order.

    Raises:
        LambdaHookProtocolError: When the reply is not that.
    """
    reply = require_version_2_reply(reply, lambda_arn, OPERATION_EMBED)
    name = _hook_name(lambda_arn)
    embeddings = reply.get("embeddings")
    if not isinstance(embeddings, list):
        raise LambdaHookProtocolError(
            f"LambdaHook {name} answered an 'embed' request without an "
            "'embeddings' list."
        )
    if len(embeddings) != expected:
        raise LambdaHookProtocolError(
            f"LambdaHook {name} returned {len(embeddings)} embeddings for "
            f"{expected} inputs; it must return one per input, in order."
        )
    vectors: List[List[float]] = []
    for index, vector in enumerate(embeddings):
        if (
            not isinstance(vector, list)
            or not vector
            or not all(
                isinstance(v, (int, float))
                and not isinstance(v, bool)
                and math.isfinite(v)
                for v in vector
            )
        ):
            raise LambdaHookProtocolError(
                f"LambdaHook {name} returned embedding {index} that is not a "
                "non-empty list of finite numbers."
            )
        vectors.append([float(v) for v in vector])
    return vectors


# ---------------------------------------------------------------------------
# converse (version 2: the whole conversation, with tools)
# ---------------------------------------------------------------------------

#: The Converse ``stopReason`` values. A version 2 reply must carry one: the
#: agent loop runs the requested tools on ``tool_use``, and detects truncation on
#: ``max_tokens``, so an assumed ``end_turn`` would silently end a run early.
CONVERSE_STOP_REASONS = frozenset(
    {
        "end_turn",
        "tool_use",
        "max_tokens",
        "stop_sequence",
        "guardrail_intervened",
        "content_filtered",
        "malformed_model_output",
        "malformed_tool_use",
        "model_context_window_exceeded",
    }
)

#: Request keys a version 2 Converse request carries from the Converse request
#: Strands builds. ``modelId`` is replaced by ``LambdaHook``; ``guardrailConfig``,
#: ``serviceTier`` and ``additionalModelResponseFieldPaths`` name Bedrock
#: features of the Bedrock model a hook replaces, and are not sent.
CONVERSE_REQUEST_KEYS = (
    "messages",
    "system",
    "inferenceConfig",
    "toolConfig",
    "additionalModelRequestFields",
)


def _without_cache_points(blocks: Any) -> Any:
    """``blocks`` with every ``cachePoint`` block removed.

    A cache point is a Bedrock prompt-caching marker for the Bedrock model a hook
    replaces, and Bedrock refuses one for a model that does not cache; the hook
    chooses its own model, so none is sent (version 1 strips ``<<CACHEPOINT>>``
    for the same reason).
    """
    if not isinstance(blocks, list):
        return blocks
    return [b for b in blocks if not (isinstance(b, dict) and "cachePoint" in b)]


def build_converse_payload(request: Dict[str, Any], context: str) -> Dict[str, Any]:
    """A version 2 ``converse`` request from a Converse request.

    ``request`` is the keyword arguments of a Bedrock ``converse`` call, as
    Strands' ``BedrockModel.format_request`` builds them, with its images and
    documents already passed by S3 reference. Every turn is carried, including
    the assistant's ``toolUse`` blocks and the user's ``toolResult`` blocks, with
    ``toolConfig`` (tool specs and ``toolChoice``) unchanged except that cache
    points are removed.
    """
    payload: Dict[str, Any] = {
        PROTOCOL_VERSION_FIELD: PROTOCOL_VERSION_2,
        OPERATION_FIELD: OPERATION_CONVERSE,
        "modelId": "LambdaHook",
    }
    for key in CONVERSE_REQUEST_KEYS:
        if key not in request or request[key] is None:
            continue
        value = request[key]
        if key == "system":
            value = _without_cache_points(value)
        elif key == "messages":
            value = [
                {**m, "content": _without_cache_points(m.get("content"))}
                if isinstance(m, dict)
                else m
                for m in value
            ]
        elif key == "toolConfig" and isinstance(value, dict):
            value = {**value, "tools": _without_cache_points(value.get("tools"))}
        payload[key] = value
    payload["context"] = context
    return payload


def parse_converse_reply(reply: Any, lambda_arn: str) -> Dict[str, Any]:
    """A version 2 ``converse`` reply as a Converse response.

    The reply is ``{"protocolVersion": 2, "output": {"message": {"role":
    "assistant", "content": [...]}}, "stopReason": "...", "usage": {...}}``. The
    returned dict carries ``output``, ``stopReason`` and ``usage`` (input,
    output and total tokens, 0 where the hook reported none) in the shape a
    Bedrock ``converse`` call returns.

    Raises:
        LambdaHookProtocolError: When the reply does not echo the version, has no
            assistant message, has no known ``stopReason``, carries a ``toolUse``
            block without ``toolUseId``, ``name`` and an object ``input``, or
            stops on ``tool_use`` without requesting a tool.
    """
    reply = require_version_2_reply(reply, lambda_arn, OPERATION_CONVERSE)
    name = _hook_name(lambda_arn)
    message = (
        (reply.get("output") or {}).get("message")
        if isinstance(reply.get("output"), dict)
        else None
    )
    if (
        not isinstance(message, dict)
        or message.get("role") != "assistant"
        or not isinstance(message.get("content"), list)
        or not all(isinstance(block, dict) for block in message["content"])
    ):
        raise LambdaHookProtocolError(
            f"LambdaHook {name} answered a 'converse' request without "
            "output.message holding role 'assistant' and a list of content blocks."
        )
    stop_reason = reply.get("stopReason")
    if stop_reason not in CONVERSE_STOP_REASONS:
        raise LambdaHookProtocolError(
            f"LambdaHook {name} answered a protocolVersion 2 'converse' request "
            f"with stopReason {stop_reason!r}. It must be one of "
            f"{', '.join(sorted(CONVERSE_STOP_REASONS))}: the agent decides from "
            "it whether to run tools and whether the answer was truncated, so a "
            "missing one is not read as end_turn."
        )
    tool_uses = [block["toolUse"] for block in message["content"] if "toolUse" in block]
    for tool_use in tool_uses:
        if (
            not isinstance(tool_use, dict)
            or not isinstance(tool_use.get("toolUseId"), str)
            or not tool_use["toolUseId"]
            or not isinstance(tool_use.get("name"), str)
            or not tool_use["name"]
            or not isinstance(tool_use.get("input"), dict)
        ):
            raise LambdaHookProtocolError(
                f"LambdaHook {name} returned a toolUse block without a toolUseId, "
                "a name and an object input."
            )
    for block in message["content"]:
        if "reasoningContent" not in block:
            continue
        reasoning = block["reasoningContent"]
        text = (
            reasoning.get("reasoningText", {}).get("text")
            if isinstance(reasoning, dict)
            and isinstance(reasoning.get("reasoningText"), dict)
            else None
        )
        if not isinstance(text, str):
            raise LambdaHookProtocolError(
                f"LambdaHook {name} returned a reasoningContent block without "
                "reasoningText.text; return reasoning as text, or omit the block."
            )
    if stop_reason == "tool_use" and not tool_uses:
        raise LambdaHookProtocolError(
            f"LambdaHook {name} stopped on tool_use without a toolUse block."
        )
    raw_usage = reply.get("usage") if isinstance(reply.get("usage"), dict) else {}
    usage: Dict[str, Any] = {
        key: int(value)
        for key, value in raw_usage.items()
        if isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    }
    for key in ("inputTokens", "outputTokens"):
        usage.setdefault(key, 0)
    usage.setdefault("totalTokens", usage["inputTokens"] + usage["outputTokens"])
    return {
        "output": {"message": {"role": "assistant", "content": message["content"]}},
        "stopReason": stop_reason,
        "usage": usage,
    }
