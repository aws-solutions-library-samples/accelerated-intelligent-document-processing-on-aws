# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Assemble a Bedrock ``ConverseStream`` response into the shape ``Converse`` returns.

Why stream at all: ``converse`` is one HTTP response, so the client's
``read_timeout`` bounds the WHOLE generation. A request whose answer takes longer
than that to produce times out on every attempt, however healthy the service is
(a 22-page listing extracted with a long output did, nine times in a row). With
``converse_stream`` the response arrives as events, and the same ``read_timeout``
bounds only the gap between two of them, so a long answer that keeps arriving
completes.

Callers read the result exactly as they read a ``converse`` response:
``output.message.content`` blocks (text, toolUse with a parsed ``input``,
reasoningContent), ``stopReason``, ``usage``, ``metrics`` and, when present,
``additionalModelResponseFields``, ``trace``, ``serviceTier`` and
``performanceConfig``.

An error event inside the stream (throttling, a model stream error, service
unavailable) is raised by botocore as ``EventStreamError`` with the event's
lower-camel name as its code (``throttlingException``). :func:`normalize_stream_error`
renames it to the code ``converse`` raises (``ThrottlingException``), so the retry
ladder classifies a mid-stream failure the same way as one at request time.
"""

from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Optional

from botocore.exceptions import ClientError

#: Top-level fields of a ``converse`` response that the stream's ``metadata`` and
#: ``messageStop`` events carry, copied when present.
_METADATA_FIELDS = ("usage", "metrics", "trace", "serviceTier", "performanceConfig")


class _Block:
    """One content block being assembled from its start and delta events."""

    def __init__(self) -> None:
        self.text: Optional[List[str]] = None
        self.tool_use: Optional[Dict[str, Any]] = None
        self.tool_input: List[str] = []
        self.reasoning_text: Optional[List[str]] = None
        self.reasoning_signature: Optional[str] = None
        self.reasoning_redacted: Optional[bytes] = None
        self.other: Dict[str, Any] = {}

    def start(self, start: Dict[str, Any]) -> None:
        if "toolUse" in start:
            tool = start["toolUse"]
            self.tool_use = {
                "toolUseId": tool.get("toolUseId"),
                "name": tool.get("name"),
            }

    def delta(self, delta: Dict[str, Any]) -> None:
        if "text" in delta:
            self.text = (self.text or []) + [delta["text"]]
        if "toolUse" in delta:
            if self.tool_use is None:
                self.tool_use = {}
            self.tool_input.append(delta["toolUse"].get("input", ""))
        if "reasoningContent" in delta:
            reasoning = delta["reasoningContent"]
            if "text" in reasoning:
                self.reasoning_text = (self.reasoning_text or []) + [reasoning["text"]]
            if "signature" in reasoning:
                self.reasoning_signature = reasoning["signature"]
            if "redactedContent" in reasoning:
                self.reasoning_redacted = (self.reasoning_redacted or b"") + reasoning[
                    "redactedContent"
                ]
        for key in delta.keys() - {"text", "toolUse", "reasoningContent"}:
            # Citations and the like: kept as the last value seen rather than
            # dropped, since no caller here reads them and a merge rule for each
            # would be speculation.
            self.other[key] = delta[key]

    def content(self) -> Dict[str, Any]:
        if self.tool_use is not None:
            raw = "".join(self.tool_input)
            tool = dict(self.tool_use)
            # ``converse`` returns ``input`` parsed; an empty input is an object.
            tool["input"] = json.loads(raw) if raw.strip() else {}
            return {"toolUse": tool}
        if self.reasoning_text is not None or self.reasoning_redacted is not None:
            if self.reasoning_redacted is not None and self.reasoning_text is None:
                return {
                    "reasoningContent": {"redactedContent": self.reasoning_redacted}
                }
            reasoning: Dict[str, Any] = {"text": "".join(self.reasoning_text or [])}
            if self.reasoning_signature is not None:
                reasoning["signature"] = self.reasoning_signature
            return {"reasoningContent": {"reasoningText": reasoning}}
        if self.text is not None:
            return {"text": "".join(self.text)}
        return dict(self.other)


def assemble_converse_stream(events: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """Consume a ``converse_stream`` event stream and return a ``converse``-shaped
    response.

    Blocks are ordered by ``contentBlockIndex``. A block with no content at all
    (no text, tool use or reasoning) is left out, as ``converse`` never returns
    one.
    """
    role = "assistant"
    blocks: Dict[int, _Block] = {}
    response: Dict[str, Any] = {}
    for event in events:
        if "messageStart" in event:
            role = event["messageStart"].get("role", role)
        elif "contentBlockStart" in event:
            start = event["contentBlockStart"]
            blocks.setdefault(start["contentBlockIndex"], _Block()).start(
                start.get("start", {})
            )
        elif "contentBlockDelta" in event:
            delta = event["contentBlockDelta"]
            blocks.setdefault(delta["contentBlockIndex"], _Block()).delta(
                delta.get("delta", {})
            )
        elif "messageStop" in event:
            stop = event["messageStop"]
            response["stopReason"] = stop.get("stopReason")
            if "additionalModelResponseFields" in stop:
                response["additionalModelResponseFields"] = stop[
                    "additionalModelResponseFields"
                ]
        elif "metadata" in event:
            metadata = event["metadata"]
            for field in _METADATA_FIELDS:
                if field in metadata:
                    response[field] = metadata[field]
    content = [blocks[i].content() for i in sorted(blocks)]
    response["output"] = {
        "message": {"role": role, "content": [c for c in content if c]}
    }
    return response


def normalize_stream_error(error: ClientError) -> ClientError:
    """``error`` with its code renamed from the stream event's spelling to the one
    ``converse`` uses, so the retry ladder reads both alike.

    Returns ``error`` itself when the code already starts with an upper-case
    letter. The original is kept as ``__cause__`` by the caller's ``raise ... from``.
    """
    details = dict(error.response.get("Error", {}))
    code = str(details.get("Code", ""))
    if not code or code[0].isupper():
        return error
    details["Code"] = code[0].upper() + code[1:]
    response = dict(error.response)
    response["Error"] = details
    return ClientError(response, "ConverseStream")  # type: ignore[arg-type]
