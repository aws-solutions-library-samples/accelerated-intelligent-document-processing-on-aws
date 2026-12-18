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
