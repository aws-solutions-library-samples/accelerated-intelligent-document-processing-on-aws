# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""AWS event-stream frames for a real ``bedrock-runtime`` client to parse.

A ``ConverseStream`` reply is a sequence of binary event-stream messages. Building
them here, rather than mocking the parsed events, lets botocore's own parser turn
them into the events and the ``EventStreamError`` a caller sees, so a botocore
change to either is measured rather than assumed.
"""

from __future__ import annotations

import json
import struct
import zlib
from typing import Any, Dict, List

#: The ``content-type`` a ``ConverseStream`` reply is served with.
EVENT_STREAM_CONTENT_TYPE = "application/vnd.amazon.eventstream"


def _header(name: str, value: str) -> bytes:
    raw_name, raw_value = name.encode(), value.encode()
    # Header type 7 is a string with a two-byte length.
    return (
        bytes([len(raw_name)])
        + raw_name
        + b"\x07"
        + struct.pack(">H", len(raw_value))
        + raw_value
    )


def _frame(headers: Dict[str, str], payload: Dict[str, Any]) -> bytes:
    """One message: prelude and its CRC, headers, payload, message CRC."""
    encoded = b"".join(_header(k, v) for k, v in headers.items())
    body = json.dumps(payload).encode()
    prelude = struct.pack(">II", 12 + len(encoded) + len(body) + 4, len(encoded))
    prelude += struct.pack(">I", zlib.crc32(prelude) & 0xFFFFFFFF)
    message = prelude + encoded + body
    return message + struct.pack(">I", zlib.crc32(message) & 0xFFFFFFFF)


def event(event_type: str, payload: Dict[str, Any]) -> bytes:
    """An event message, e.g. ``event("messageStop", {"stopReason": "end_turn"})``."""
    return _frame(
        {
            ":event-type": event_type,
            ":content-type": "application/json",
            ":message-type": "event",
        },
        payload,
    )


def exception(exception_type: str, message: str) -> bytes:
    """An error message, named as the stream's member is (``throttlingException``)."""
    return _frame(
        {
            ":exception-type": exception_type,
            ":content-type": "application/json",
            ":message-type": "exception",
        },
        {"message": message},
    )


def frames_for_converse_response(response: Dict[str, Any]) -> bytes:
    """The stream that carries the same reply as the ``converse`` ``response``.

    Text arrives as one delta per block and a tool use as its start plus one input
    delta, which is enough for a fixture written against ``converse`` responses to
    answer a streamed call with the same content, stop reason, usage and trace.
    """
    message = response.get("output", {}).get("message", {})
    frames: List[bytes] = [
        event("messageStart", {"role": message.get("role", "assistant")})
    ]
    for index, block in enumerate(message.get("content", [])):
        if "toolUse" in block:
            tool = block["toolUse"]
            frames.append(
                event(
                    "contentBlockStart",
                    {
                        "contentBlockIndex": index,
                        "start": {
                            "toolUse": {
                                "toolUseId": tool["toolUseId"],
                                "name": tool["name"],
                            }
                        },
                    },
                )
            )
            frames.append(
                event(
                    "contentBlockDelta",
                    {
                        "contentBlockIndex": index,
                        "delta": {"toolUse": {"input": json.dumps(tool["input"])}},
                    },
                )
            )
        elif "text" in block:
            frames.append(
                event(
                    "contentBlockDelta",
                    {"contentBlockIndex": index, "delta": {"text": block["text"]}},
                )
            )
        else:
            raise ValueError(f"no stream encoding for content block {sorted(block)}")
        frames.append(event("contentBlockStop", {"contentBlockIndex": index}))
    stop: Dict[str, Any] = {"stopReason": response.get("stopReason", "end_turn")}
    if "additionalModelResponseFields" in response:
        stop["additionalModelResponseFields"] = response[
            "additionalModelResponseFields"
        ]
    frames.append(event("messageStop", stop))
    metadata = {k: response[k] for k in ("usage", "metrics", "trace") if k in response}
    frames.append(event("metadata", metadata))
    return b"".join(frames)
