# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The agentic extraction loop stops before its Lambda is killed (#2544).

Nothing bounded the agent loop itself: the retry ladders consult the Lambda
deadline only between attempts, and the streamed read timeout bounds the gap
between events, which a runaway generation never leaves. So a shard whose agent
kept generating ran into the Lambda timeout, Step Functions reported
``Sandbox.Timedout`` (not retried), and the usage of every completed model call was
lost with the invocation.

The first half runs the guard against a fake ``converse_stream``; the second runs
the real ``Agent``, ``BedrockModel`` and retry ladder with only the boto3 client's
``converse_stream`` scripted, as ``test_agentic_failure_metering.py`` does. Time is
not mocked: the stub moves the published deadline instead, which is what the guard
reads.
"""

from __future__ import annotations

import asyncio
import sys
import time
from typing import Any
from unittest.mock import MagicMock

import boto3
import pytest
from pydantic import BaseModel

from idp_common.extraction import agent_deadline
from idp_common.extraction.agent_deadline import (
    AgentDeadlineExceeded,
    deadline_stop_in,
    install_agent_deadline_guard,
)
from idp_common.lambda_deadline import (
    DEADLINE_RESERVE_SECONDS,
    lambda_deadline_scope,
    set_lambda_deadline_epoch,
)
from idp_common.utils.bedrock_utils import async_exponential_backoff_retry
from idp_common.utils.transient_errors import (
    TransientError,
    is_transient_error,
    raise_if_transient,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _deadline_scope():
    with lambda_deadline_scope():
        yield
        set_lambda_deadline_epoch(None)


class _Stream:
    def __init__(self, events: list[dict[str, Any]], on_event=None):
        self.events = events
        self.on_event = on_event
        self.delivered = 0
        self.closed = False

    def __iter__(self):
        for index, event in enumerate(self.events):
            if self.on_event is not None:
                self.on_event(index)
            self.delivered += 1
            yield event

    def close(self) -> None:
        self.closed = True


class _Client:
    def __init__(self, streams: list[_Stream]):
        self.streams = list(streams)
        self.calls = 0

    def converse_stream(self, **_request: Any) -> dict[str, Any]:
        self.calls += 1
        return {"stream": self.streams.pop(0)}


def _agent_with(client: _Client) -> Any:
    agent = MagicMock()
    agent.model.client = client
    return agent


def _events(n: int) -> list[dict[str, Any]]:
    return [{"contentBlockDelta": {"delta": {"text": "x"}}} for _ in range(n)]


# ------------------------------------------------------------------ the guard alone


def test_no_published_deadline_changes_nothing():
    stream = _Stream(_events(5))
    client = _Client([stream])
    assert install_agent_deadline_guard(_agent_with(client))
    response = client.converse_stream(messages=[])
    assert list(response["stream"]) == _events(5)
    assert not stream.closed


def test_a_stream_is_cut_once_the_reserve_is_reached():
    """The bound on a runaway generation: events keep arriving, so each is a check."""

    def near_the_wall(index: int) -> None:
        if index == 3:
            set_lambda_deadline_epoch(time.time() + DEADLINE_RESERVE_SECONDS / 2)

    set_lambda_deadline_epoch(time.time() + 600)
    stream = _Stream(_events(1000), on_event=near_the_wall)
    client = _Client([stream])
    install_agent_deadline_guard(_agent_with(client))
    received = []
    with pytest.raises(AgentDeadlineExceeded):
        for event in client.converse_stream(messages=[])["stream"]:
            received.append(event)
    assert len(received) == 3
    assert stream.delivered == 4
    assert stream.closed


def test_a_call_inside_the_reserve_is_never_sent():
    """A request Bedrock receives costs its input whether or not the reply is read."""
    set_lambda_deadline_epoch(time.time() + DEADLINE_RESERVE_SECONDS / 2)
    client = _Client([_Stream(_events(5))])
    install_agent_deadline_guard(_agent_with(client))
    with pytest.raises(AgentDeadlineExceeded, match="before its next model call"):
        client.converse_stream(messages=[])
    assert client.calls == 0


def test_installing_twice_wraps_once():
    client = _Client([_Stream(_events(1))])
    agent = _agent_with(client)
    install_agent_deadline_guard(agent)
    guard = client.converse_stream
    install_agent_deadline_guard(agent)
    assert client.converse_stream is guard


def test_a_model_without_a_client_is_left_alone():
    agent = MagicMock(spec=["model"])
    agent.model = object()
    assert install_agent_deadline_guard(agent) is False


# ------------------------------------------------------- how the stop is classified


def test_the_stop_is_retried_by_step_functions():
    stop = AgentDeadlineExceeded("stopped")
    wrapped = RuntimeError("strands wrapper")
    wrapped.__cause__ = stop
    assert is_transient_error(stop)
    assert is_transient_error(wrapped)
    with pytest.raises(TransientError):
        raise_if_transient(stop, where="shard")


def test_the_stop_is_not_retried_inside_the_invocation():
    """The in-process ladder must not spend the reserve on another attempt."""
    calls = 0

    @async_exponential_backoff_retry(max_retries=5, initial_delay=0.01)
    async def attempt():
        nonlocal calls
        calls += 1
        # The real messages, so a vocabulary word added to them is caught here.
        try:
            set_lambda_deadline_epoch(time.time() + 1)
            client = _Client([_Stream(_events(3))])
            install_agent_deadline_guard(_agent_with(client))
            list(client.converse_stream(messages=[])["stream"])
        except AgentDeadlineExceeded as stop:
            raise RuntimeError(str(stop)) from stop

    with pytest.raises(RuntimeError):
        asyncio.run(attempt())
    assert calls == 1


def test_deadline_stop_in_follows_the_cause_chain():
    stop = AgentDeadlineExceeded("stopped")
    outer = RuntimeError("outer")
    outer.__cause__ = stop
    assert deadline_stop_in(outer) is stop
    assert deadline_stop_in(RuntimeError("other")) is None
    first, second = RuntimeError("a"), RuntimeError("b")
    first.__cause__, second.__cause__ = second, first
    assert deadline_stop_in(first) is None  # a cyclic chain ends the walk


# ------------------------------------------------------------------ the real agent

for _name in [
    k for k in list(sys.modules) if k == "strands" or k.startswith("strands.")
]:
    if isinstance(sys.modules[_name], MagicMock):
        del sys.modules[_name]


_USAGE = {
    "inputTokens": 1000,
    "outputTokens": 50,
    "totalTokens": 1050,
    "cacheReadInputTokens": 0,
    "cacheWriteInputTokens": 0,
}


class _Invoice(BaseModel):
    invoice_number: str


def _completed_text_call() -> list[dict[str, Any]]:
    return [
        {"messageStart": {"role": "assistant"}},
        {"contentBlockDelta": {"delta": {"text": "Looking at the document."}}},
        {"contentBlockStop": {}},
        {"messageStop": {"stopReason": "end_turn"}},
        {"metadata": {"usage": dict(_USAGE), "metrics": {"latencyMs": 1}}},
    ]


class _RunawayScript:
    """Call 1 completes; call 2 generates until the stub moves the deadline close."""

    def __init__(self, runaway_events: int = 5000, wall_after: int = 20):
        self.calls = 0
        self.runaway_delivered = 0
        self.runaway_events = runaway_events
        self.wall_after = wall_after

    def _runaway(self):
        yield {"messageStart": {"role": "assistant"}}
        for index in range(self.runaway_events):
            if index == self.wall_after:
                set_lambda_deadline_epoch(time.time() + DEADLINE_RESERVE_SECONDS / 2)
            self.runaway_delivered += 1
            yield {"contentBlockDelta": {"delta": {"text": "and so on "}}}
        yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "max_tokens"}}
        yield {"metadata": {"usage": dict(_USAGE), "metrics": {"latencyMs": 1}}}

    def __call__(self, **_request: Any) -> dict[str, Any]:
        self.calls += 1
        if self.calls == 1:
            return {"stream": iter(_completed_text_call())}
        if self.calls == 2:
            return {"stream": self._runaway()}
        raise AssertionError("the agent made a model call after the deadline stop")


def test_a_runaway_agent_stops_and_keeps_the_usage_it_spent(monkeypatch):
    agentic = pytest.importorskip(
        "idp_common.extraction.agentic_idp",
        reason="strands-agents not installed (a stub does not count)",
    )
    from idp_common.bedrock.model_utils import metering_model_id
    from idp_common.config.models import IDPConfig
    from idp_common.utils.metering import failure_metering

    model = "us.anthropic.claude-sonnet-4-6"
    script = _RunawayScript()
    real_client = boto3.session.Session.client

    def _client(self, *args: Any, **kwargs: Any):
        client = real_client(self, *args, **kwargs)
        client.converse_stream = script
        return client

    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv(
        "AWS_SECRET_ACCESS_KEY", "wJalrXUtnFEMIK7MDENGbPxRfiCYEXAMPLEKEY"
    )
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setattr(boto3.session.Session, "client", _client)

    set_lambda_deadline_epoch(time.time() + 600)
    with pytest.raises(AgentDeadlineExceeded) as raised:
        asyncio.run(
            agentic.structured_output_async(
                model_id=model,
                data_format=_Invoice,
                prompt="Extract the invoice number.",
                config=IDPConfig(),
                context="Extraction",
                strands_throttle_retries=False,
            )
        )

    # Stopped inside the runaway call, long before it ended, and not retried.
    assert script.calls == 2
    assert script.runaway_delivered == script.wall_after + 1
    # The completed call is metered; the call cut mid-stream reported nothing.
    key = f"Extraction/bedrock/{metering_model_id(model)}"
    assert failure_metering(raised.value) == {key: dict(_USAGE)}
    assert agent_deadline.AgentDeadlineExceeded is type(raised.value)


def test_a_wrapped_stop_is_raised_under_its_own_name():
    """The pinned Strands does not wrap it (the test above); a release that did
    would otherwise put ``EventLoopException`` in the Step Functions cause."""
    agentic = pytest.importorskip(
        "idp_common.extraction.agentic_idp",
        reason="strands-agents not installed (a stub does not count)",
    )
    stop = AgentDeadlineExceeded("stopped")

    class _Agent:
        messages = None

        async def invoke_async(self, _input):
            raise RuntimeError("event loop wrapper") from stop

    with pytest.raises(AgentDeadlineExceeded) as raised:
        asyncio.run(
            agentic._invoke_agent_for_extraction(
                agent=_Agent(), prompt_content=[], data_format=_Invoice
            )
        )
    assert raised.value is stop
