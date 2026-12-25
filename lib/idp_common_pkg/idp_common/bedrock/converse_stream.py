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
import logging
import time
from typing import Any, Dict, Iterable, List, Optional

from botocore.exceptions import ClientError

from idp_common import lambda_deadline
from idp_common.lambda_deadline import DEADLINE_RESERVE_SECONDS

logger = logging.getLogger(__name__)


class StreamIncomplete(Exception):
    """A streamed call ended without a whole reply. Transient by its own verdict.

    ``retry_later`` is read by ``utils.transient_errors`` (rule 5), so the
    extraction handlers surface it as ``TransientError`` and Step Functions retries
    the step. A plain ``Exception`` that matches nothing the in-process Bedrock
    retry ladder retries, so that ladder raises it at once instead of spending the
    invocation on another attempt.
    """

    retry_later = True


class StreamDeadlineExceeded(StreamIncomplete):
    """The call was stopped because its Lambda invocation is about to end.

    A stream's read timeout bounds only the gap between events, so a generation
    that keeps arriving would otherwise run until the Lambda is killed, which
    returns nothing, loses the invocation's metering and is not retried
    (``Sandbox.Timedout``). Stopping inside ``DEADLINE_RESERVE_SECONDS`` returns a
    retryable error instead; a new invocation has a full budget. The same reserve
    and the same verdict as ``extraction.agent_deadline``.

    Compared with the reserve directly rather than through
    ``lambda_deadline.attempt_cannot_finish``, on purpose: that gate asks whether a
    whole next attempt can finish and keeps no reserve, while a stream stopped
    mid-way needs the reserve to return its error before the invocation ends, which
    is the agentic stream guard's reasoning too. The client counts a stop with
    ``BedrockRetryAbandonedOutOfTime``, the refusal metric the other gates emit.
    """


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
            # Citations and the like: the last value seen is kept, and returned
            # only for a block that carries no text, tool use or reasoning. No
            # caller here reads them, and a merge rule for each would be
            # speculation.
            self.other[key] = delta[key]

    def content(self) -> Dict[str, Any]:
        if self.tool_use is not None:
            raw = "".join(self.tool_input)
            tool = dict(self.tool_use)
            # ``converse`` returns ``input`` parsed; an empty input is an object.
            try:
                tool["input"] = json.loads(raw) if raw.strip() else {}
            except json.JSONDecodeError:
                # A stream cut short inside a tool use (``max_tokens``) leaves a
                # JSON fragment. Returned as text, it reaches the same truncation
                # handling a cut-short text reply does, instead of failing the
                # call as an unparseable response.
                return {"text": raw}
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


def refuse_if_out_of_time() -> None:
    """Raise :class:`StreamDeadlineExceeded` before a call that would begin inside
    the reserve: a request Bedrock has received costs its input tokens whether or
    not its reply is read. A no-op outside Lambda, where no deadline is published."""
    remaining = lambda_deadline.remaining_invocation_seconds()
    if remaining is not None and remaining < DEADLINE_RESERVE_SECONDS:
        raise StreamDeadlineExceeded(
            "Streamed Bedrock call not started: "
            f"{max(0.0, remaining):.0f}s of this Lambda invocation remain, inside the "
            f"{DEADLINE_RESERVE_SECONDS:.0f}s reserve kept for returning an error. "
            "Step Functions retries the step in a new invocation."
        )


def bounded_by_deadline(events: Iterable[Dict[str, Any]]) -> Iterable[Dict[str, Any]]:
    """``events``, ended with :class:`StreamDeadlineExceeded` once the invocation
    has less than ``DEADLINE_RESERVE_SECONDS`` left.

    The check runs as each event arrives, so it bounds a stream that keeps
    delivering. It does not shorten a stream that has stalled and delivers
    nothing: that waits for the read timeout, which can end past the reserve, as
    it does on the agentic path (``extraction.agent_deadline``)."""
    started = time.time()
    for event in events:
        remaining = lambda_deadline.remaining_invocation_seconds()
        if remaining is not None and remaining < DEADLINE_RESERVE_SECONDS:
            raise StreamDeadlineExceeded(
                "Streamed Bedrock call stopped: "
                f"{max(0.0, remaining):.0f}s of this Lambda invocation remain, inside "
                f"the {DEADLINE_RESERVE_SECONDS:.0f}s reserve kept for returning an "
                f"error, after {time.time() - started:.0f}s of the call. Step "
                "Functions retries the step in a new invocation."
            )
        yield event


def close_stream(events: Any) -> None:
    """Close a botocore event stream, best effort."""
    close = getattr(events, "close", None)
    if callable(close):
        try:
            close()
        except Exception as e:  # noqa: BLE001 - closing is best effort
            logger.debug("Closing the Bedrock event stream failed: %s", e)


def _watch_says_stop(watch: Any, piece: str) -> Optional[bool]:
    """``watch.feed(piece)``, or None when the watch raised: a fault in a watch
    must not fail a reply that would assemble fine, so the caller stops
    consulting it and reads the reply to its end."""
    try:
        return bool(watch.feed(piece))
    except Exception:  # noqa: BLE001 - a watch is advisory, the reply is not
        logger.warning(
            "Stream watch failed; reading the reply to its end", exc_info=True
        )
        return None


#: The ``stopReason`` of a reply the caller's watch stopped (see
#: :func:`assemble_converse_stream`). Not a value Bedrock sends.
STOPPED_BY_WATCH = "stopped_by_watch"


def assemble_converse_stream(
    events: Iterable[Dict[str, Any]], watch: Optional[Any] = None
) -> Dict[str, Any]:
    """Consume a ``converse_stream`` event stream and return a ``converse``-shaped
    response.

    Blocks are ordered by ``contentBlockIndex``. A block with nothing in it is
    left out, as ``converse`` never returns one. A key this module does not
    assemble (a citation, say) is kept, as its last delta, only for a block that
    carries no text, tool use or reasoning; alongside any of those it is dropped.
    Raises :class:`StreamIncomplete` when the stream ends without a
    ``messageStop`` event.

    ``watch``, when given, is an object whose ``feed(text)`` is called with each
    text and tool-input delta of the reply (never with reasoning) and returns
    True to stop reading. The reply assembled so far is then returned with the
    ``stopReason`` :data:`STOPPED_BY_WATCH`, no ``usage`` (Bedrock reports usage
    in the stream's last event, which is never read) and ``stoppedByWatch``
    holding the watch's ``fired`` attribute. The caller closes the stream, which
    ends the generation.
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
            body = delta.get("delta", {})
            blocks.setdefault(delta["contentBlockIndex"], _Block()).delta(body)
            if watch is not None:
                piece = body.get("text")
                if piece is None and "toolUse" in body:
                    piece = body["toolUse"].get("input")
                verdict = _watch_says_stop(watch, piece) if piece else False
                if verdict is None:
                    watch = None
                elif verdict:
                    response["stopReason"] = STOPPED_BY_WATCH
                    response["stoppedByWatch"] = getattr(watch, "fired", None)
                    break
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
    if "stopReason" not in response:
        # Without ``messageStop`` the reply is incomplete, and a response with no
        # stop reason would read as neither finished nor truncated.
        raise StreamIncomplete(
            "Bedrock event stream ended without a messageStop event; the reply "
            "is incomplete. Step Functions retries the step."
        )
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
