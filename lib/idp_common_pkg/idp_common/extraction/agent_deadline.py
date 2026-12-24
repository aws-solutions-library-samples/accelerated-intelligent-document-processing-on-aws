# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Stop an agentic extraction before its Lambda is killed (#2544).

The retry ladders around the agent already consult the Lambda deadline
(:mod:`idp_common.lambda_deadline`), but only BETWEEN attempts. Nothing bounded the
agent loop itself: one streamed model call that keeps generating — a runaway
generation that ends at the model's output-token cap — emits events continuously,
so the streamed read timeout (which bounds the gap between events, not the call)
never fires, and an agent loop of such calls ran the shard Lambda into its timeout.
A Lambda killed by its timeout returns nothing, so the usage of every model call it
had completed was lost with it, and Step Functions reports ``Sandbox.Timedout``,
which it does not retry.

:func:`install_agent_deadline_guard` wraps the ``converse_stream`` method of the
Bedrock client a Strands agent's model holds. Every event of a streamed call is
checked against the deadline the handler published with
``set_lambda_deadline_epoch``, and once the remaining time falls below
:data:`~idp_common.lambda_deadline.DEADLINE_RESERVE_SECONDS` the stream is closed
and the call ends. That is the bound on a runaway generation, because a generating
call delivers events continuously. It does not shorten a stream that has stalled and
delivers nothing; that case is bounded by the read timeout, as before
(``idp_common.timeout_budget``). A call that would begin inside the reserve is
refused before its request is sent, because a request Bedrock has received costs its
input tokens whether or not its reply is read.

The check raises :class:`AgentDeadlineExceeded`, from inside the model call, so
the conversation is left exactly as a throttled call leaves it: no assistant message
is appended for the call that was stopped. The exception carries ``retry_later =
True``, which ``utils.transient_errors.is_transient_error`` reads as transient, so
the extraction handlers re-raise it as ``TransientError`` and Step Functions retries
the step. Its name and message contain nothing the in-process Bedrock retry ladder
retries on, so that ladder raises it at once rather than spending the reserve on
another attempt.

⚠️ **A call stopped mid-stream is not metered.** Bedrock reports a call's usage in
the stream's final ``metadata`` event, and a stream closed before that event has
reported nothing, so the tokens of the one call in flight at the stop are not in
the agent's metrics and nothing is estimated for them. Every call that completed
before it is, and ``structured_output_async`` attaches that usage to the exception
(``utils.attach_failure_metering``).

Outside Lambda, where no deadline is published, both checks are no-ops.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from idp_common import lambda_deadline
from idp_common.lambda_deadline import DEADLINE_RESERVE_SECONDS

logger = logging.getLogger(__name__)


class AgentDeadlineExceeded(Exception):
    """The agent was stopped because its Lambda invocation is about to end.

    Transient by its own verdict (``retry_later``): a new invocation has a full
    budget, so the step is worth retrying. A plain ``Exception`` whose type and
    message match nothing the in-process Bedrock retry ladder retries, so that
    ladder raises it at once.
    """

    #: Read by ``utils.transient_errors`` (rule 5): this failure is transient.
    retry_later = True


#: The least time a follow-up agent turn is started with (#2875). A follow-up
#: is a correction round after the agent already produced a valid extraction (a
#: schema-validator feedback turn, or a completeness turn); starting one with less
#: than this left means the deadline guard stops it part-way, and the turn's work
#: is lost. 120 s is a judgement, not a measurement: it is roughly what one
#: correction turn of a long single-agent section took in the ExtractBench Pro
#: prototype runs, plus the reserve the guard keeps for returning.
FOLLOW_UP_TURN_MIN_SECONDS = 120.0 + DEADLINE_RESERVE_SECONDS


def no_time_for_follow_up_turn() -> bool:
    """True when the invocation has too little time left to start a follow-up turn.

    Always False outside Lambda, where no deadline is published.
    """
    remaining = _remaining_seconds()
    return remaining is not None and remaining < FOLLOW_UP_TURN_MIN_SECONDS


def _remaining_seconds() -> float | None:
    # Through ``lambda_deadline`` rather than this module's own clock, so the guard
    # and the retry ladders read one clock (and a test's virtual one).
    return lambda_deadline.remaining_invocation_seconds()


class _DeadlineBoundedStream:
    """Iterate a Converse event stream, ending it once the invocation is nearly over."""

    def __init__(self, stream: Any, started: float):
        self._stream = stream
        self._started = started

    def __iter__(self):
        for event in self._stream:
            remaining = _remaining_seconds()
            if remaining is not None and remaining < DEADLINE_RESERVE_SECONDS:
                self.close()
                raise AgentDeadlineExceeded(
                    "Agentic extraction stopped mid-call: "
                    f"{max(0.0, remaining):.0f}s of this Lambda invocation remain, "
                    f"which is inside the {DEADLINE_RESERVE_SECONDS:.0f}s reserve kept "
                    f"for returning an error. The model call had run "
                    f"{time.time() - self._started:.0f}s. Step Functions retries the "
                    "step in a new invocation."
                )
            yield event

    def close(self) -> None:
        close = getattr(self._stream, "close", None)
        if callable(close):
            try:
                close()
            except Exception as e:  # noqa: BLE001 - closing is best effort
                logger.debug("Closing the stopped model stream failed: %s", e)


class _AgentDeadlineGuard:
    """``converse_stream`` whose event stream is bounded by the Lambda deadline."""

    def __init__(self, converse_stream: Any):
        self._converse_stream = converse_stream

    def __call__(self, **request: Any) -> Any:
        remaining = _remaining_seconds()
        if remaining is not None and remaining < DEADLINE_RESERVE_SECONDS:
            raise AgentDeadlineExceeded(
                "Agentic extraction stopped before its next model call: "
                f"{max(0.0, remaining):.0f}s of this Lambda invocation remain, which "
                f"is inside the {DEADLINE_RESERVE_SECONDS:.0f}s reserve kept for "
                "returning an error. Step Functions retries the step in a new "
                "invocation."
            )
        started = time.time()
        response = self._converse_stream(**request)
        if isinstance(response, dict) and "stream" in response:
            response = dict(response)
            response["stream"] = _DeadlineBoundedStream(response["stream"], started)
        return response


def install_agent_deadline_guard(agent: Any) -> bool:
    """Bound ``agent``'s streamed model calls by the published Lambda deadline.

    Wraps ``agent.model.client.converse_stream`` in place. Returns False, changing
    nothing, when the agent's model exposes no such client (a model that is not
    Strands' ``BedrockModel``), so a caller never fails for want of the guard.
    """
    client = getattr(getattr(agent, "model", None), "client", None)
    converse_stream = getattr(client, "converse_stream", None)
    if not callable(converse_stream):
        return False
    if isinstance(converse_stream, _AgentDeadlineGuard):
        return True
    client.converse_stream = _AgentDeadlineGuard(converse_stream)
    return True


def deadline_stop_in(exc: BaseException) -> AgentDeadlineExceeded | None:
    """The :class:`AgentDeadlineExceeded` that ``exc`` was raised from, if any.

    The pinned ``strands-agents`` lets an exception raised inside a model call
    propagate unchanged, but its event loop wraps others in ``EventLoopException``
    (``raise ... from``), so the stop is looked for along ``__cause__`` too.
    """
    node: BaseException | None = exc
    seen: set[int] = set()
    while node is not None and id(node) not in seen:
        if isinstance(node, AgentDeadlineExceeded):
            return node
        seen.add(id(node))
        node = node.__cause__
    return None
