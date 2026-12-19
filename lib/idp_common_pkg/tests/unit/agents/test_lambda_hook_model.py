# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The LambdaHook Strands model provider and the version 2 Converse protocol (#2610).

Both conversions are pinned here: a Strands turn becomes a protocol version 2
``converse`` request carrying every message, the tool specs, ``toolChoice`` and
the ``toolUse`` / ``toolResult`` turns, with images by S3 reference; and the
hook's reply becomes Strands' stream events, so a real ``Agent`` runs a
multi-turn, tool-using loop against a scripted hook with no Bedrock runtime
built. Replies that do not follow version 2 — a version 1 style reply in
particular — are refused, not read as answers.
"""

from __future__ import annotations

import asyncio
import io
import json
from typing import Any, Callable
from unittest.mock import MagicMock

import boto3
import pytest
from strands import Agent, tool

from idp_common.agents.common.lambda_hook_model import LambdaHookModel
from idp_common.bedrock.client import BedrockClient
from idp_common.bedrock.lambda_hook_protocol import (
    LambdaHookProtocolError,
    build_converse_payload,
    parse_converse_reply,
)

pytestmark = pytest.mark.unit

HOOK = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-agent-hook"
PNG = b"\x89PNG\r\n\x1a\n" + b"1" * 40


class _ScriptedHook:
    """A ``lambda`` client answering turn ``n`` with ``script[n](payload)``."""

    def __init__(self, script: list[Callable[[dict], dict]]) -> None:
        self.script = script
        self.payloads: list[dict] = []

    def invoke(self, FunctionName: str, Payload: bytes, **_kw: Any) -> dict:
        payload = json.loads(Payload)
        self.payloads.append(payload)
        reply = self.script[len(self.payloads) - 1](payload)
        return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(reply).encode())}


def _v2(content: list, stop: str, usage: dict | None = None) -> dict:
    return {
        "protocolVersion": 2,
        "output": {"message": {"role": "assistant", "content": content}},
        "stopReason": stop,
        "usage": usage or {"inputTokens": 10, "outputTokens": 5, "totalTokens": 15},
    }


@pytest.fixture
def runtime_trap(monkeypatch):
    """Fail on any bedrock-runtime client built while the test runs."""
    built: list[str] = []
    real = boto3.session.Session.client

    def client(self, service_name, *a, **k):
        if service_name == "bedrock-runtime":
            built.append(service_name)
            raise AssertionError("a LambdaHook model built a bedrock-runtime client")
        return real(self, service_name, *a, **k)

    monkeypatch.setattr(boto3.session.Session, "client", client)
    monkeypatch.setattr("time.sleep", lambda *_a, **_k: None)
    yield built
    assert not built


def _model(hook: _ScriptedHook, s3: Any = None, **config: Any) -> LambdaHookModel:
    client = BedrockClient(region="us-east-1", metrics_enabled=False, max_retries=2)
    client._lambda_client = hook
    client._s3_client = s3 or MagicMock(name="s3")
    client._lambda_hook_staging_bucket = "staging"
    return LambdaHookModel(
        lambda_arn=HOOK, context="Extraction", bedrock_client=client, **config
    )


@tool
def lookup_total(invoice: str) -> str:
    """Look up an invoice's total."""
    return f"total of {invoice} is 42"


def test_an_agent_runs_a_multi_turn_tool_loop_through_the_hook(runtime_trap):
    hook = _ScriptedHook(
        [
            lambda p: _v2(
                [
                    {"text": "Looking it up."},
                    {
                        "toolUse": {
                            "toolUseId": "t-1",
                            "name": "lookup_total",
                            "input": {"invoice": "INV-7"},
                        }
                    },
                ],
                "tool_use",
            ),
            lambda p: _v2([{"text": "The total is 42."}], "end_turn"),
        ]
    )
    agent = Agent(
        model=_model(hook, max_tokens=2048, temperature=0.0),
        tools=[lookup_total],
        system_prompt="Answer from the tool.",
        callback_handler=None,
    )
    result = agent(
        [
            {"text": "What is the total of INV-7?"},
            {"image": {"format": "png", "source": {"bytes": PNG}}},
        ]
    )

    assert "The total is 42." in str(result)
    assert len(hook.payloads) == 2
    first, second = hook.payloads
    for payload in hook.payloads:
        assert payload["protocolVersion"] == 2
        assert payload["operation"] == "converse"
        assert payload["modelId"] == "LambdaHook"
        assert payload["context"] == "Extraction"
        assert payload["system"] == [{"text": "Answer from the tool."}]
        assert payload["inferenceConfig"] == {"maxTokens": 2048, "temperature": 0.0}
        (spec,) = payload["toolConfig"]["tools"]
        assert spec["toolSpec"]["name"] == "lookup_total"
        assert payload["toolConfig"]["toolChoice"] == {"auto": {}}
        assert "bytes" not in json.dumps(payload)
    # Turn 1: the user's text and the page image, by S3 reference.
    (user,) = first["messages"]
    image = user["content"][1]["image"]
    assert image["source"]["s3Location"]["uri"].startswith(
        "s3://staging/temp/lambdahook/"
    )
    # Turn 2 carries the whole conversation: the assistant's toolUse and the
    # user's toolResult with the tool's output.
    roles = [m["role"] for m in second["messages"]]
    assert roles == ["user", "assistant", "user"]
    assert second["messages"][1]["content"][1]["toolUse"]["toolUseId"] == "t-1"
    tool_result = second["messages"][2]["content"][0]["toolResult"]
    assert tool_result["toolUseId"] == "t-1"
    assert tool_result["content"] == [{"text": "total of INV-7 is 42"}]
    # The same page re-sent on turn 2 reuses the first upload.
    assert second["messages"][0]["content"][1] == user["content"][1]
    # Usage reaches Strands' metrics and the provider's hook metering.
    assert result.metrics.accumulated_usage["inputTokens"] == 20
    assert agent.model.client.metering == {
        "Extraction/lambda_hook/GENAIIDP-agent-hook": {
            "inputTokens": 20,
            "outputTokens": 10,
            "totalTokens": 30,
            "requests": 2,
        }
    }


def test_an_image_in_a_tool_result_is_staged_and_uploaded_once(runtime_trap):
    s3 = MagicMock(name="s3")
    client = BedrockClient(region="us-east-1", metrics_enabled=False)
    client._s3_client = s3
    client._lambda_hook_staging_bucket = "staging"
    block = {"image": {"format": "png", "source": {"bytes": PNG}}}
    staged: dict = {}
    content = [
        block,
        {"toolResult": {"toolUseId": "t", "status": "success", "content": [block]}},
    ]
    out = client._stage_blocks_for_hook(content, staged)
    assert s3.put_object.call_count == 1
    assert out[0] == out[1]["toolResult"]["content"][0]
    assert out[1]["toolResult"]["status"] == "success"
    assert "s3Location" in out[0]["image"]["source"]


def test_an_image_that_cannot_be_staged_is_refused(runtime_trap, monkeypatch):
    monkeypatch.delenv("WORKING_BUCKET", raising=False)
    client = BedrockClient(region="us-east-1", metrics_enabled=False)
    with pytest.raises(ValueError, match="could not be staged"):
        client._stage_blocks_for_hook(
            [{"image": {"format": "png", "source": {"bytes": PNG}}}], {}
        )


def test_the_payload_drops_cache_points_and_bedrock_only_fields():
    request = {
        "modelId": "LambdaHook",
        "messages": [
            {
                "role": "user",
                "content": [{"text": "x"}, {"cachePoint": {"type": "default"}}],
            }
        ],
        "system": [{"text": "s"}, {"cachePoint": {"type": "default"}}],
        "toolConfig": {
            "tools": [{"toolSpec": {"name": "t"}}, {"cachePoint": {"type": "default"}}],
            "toolChoice": {"any": {}},
        },
        "inferenceConfig": {"maxTokens": 5},
        "guardrailConfig": {"guardrailIdentifier": "g"},
        "serviceTier": {"type": "flex"},
        "additionalModelRequestFields": {"k": 1},
    }
    assert build_converse_payload(request, "RulesDiscovery") == {
        "protocolVersion": 2,
        "operation": "converse",
        "modelId": "LambdaHook",
        "messages": [{"role": "user", "content": [{"text": "x"}]}],
        "system": [{"text": "s"}],
        "inferenceConfig": {"maxTokens": 5},
        "toolConfig": {
            "tools": [{"toolSpec": {"name": "t"}}],
            "toolChoice": {"any": {}},
        },
        "additionalModelRequestFields": {"k": 1},
        "context": "RulesDiscovery",
    }


_V1_REPLY = {
    "output": {"message": {"role": "assistant", "content": [{"text": "{}"}]}},
    "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
}


@pytest.mark.parametrize(
    "reply, match",
    [
        (_V1_REPLY, "without echoing protocolVersion: 2"),
        ({**_V1_REPLY, "protocolVersion": 1}, "without echoing protocolVersion: 2"),
        ({**_V1_REPLY, "protocolVersion": 2}, "stopReason None"),
        (
            {**_V1_REPLY, "protocolVersion": 2, "stopReason": "done"},
            "stopReason 'done'",
        ),
        ({"protocolVersion": 2, "stopReason": "end_turn"}, "without output.message"),
        (
            _v2([{"text": "x"}], "end_turn")
            | {"output": {"message": {"role": "user", "content": []}}},
            "role 'assistant'",
        ),
        (_v2([{"text": "x"}], "tool_use"), "stopped on tool_use without a toolUse"),
        (
            _v2(
                [{"toolUse": {"toolUseId": "t", "name": "n", "input": "{}"}}],
                "tool_use",
            ),
            "an object input",
        ),
        (_v2([{"toolUse": {"name": "n", "input": {}}}], "tool_use"), "toolUseId"),
    ],
)
def test_a_reply_that_is_not_version_2_is_refused(reply, match):
    with pytest.raises(LambdaHookProtocolError, match=match) as raised:
        parse_converse_reply(reply, HOOK)
    assert "GENAIIDP-agent-hook" in str(raised.value)


def test_a_reply_is_returned_as_a_converse_response_with_whole_usage():
    reply = _v2(
        [{"text": "hi"}], "max_tokens", usage={"inputTokens": 3, "outputTokens": 4}
    )
    assert parse_converse_reply(reply, HOOK) == {
        "output": {"message": {"role": "assistant", "content": [{"text": "hi"}]}},
        "stopReason": "max_tokens",
        "usage": {"inputTokens": 3, "outputTokens": 4, "totalTokens": 7},
    }


def test_an_agent_refuses_a_version_1_reply_and_stops(runtime_trap):
    """A hook written for protocol version 1 answers like a one-shot call; the
    agent fails naming the hook instead of reading that as a final answer."""
    hook = _ScriptedHook([lambda p: _V1_REPLY] * 5)
    agent = Agent(model=_model(hook), tools=[lookup_total], callback_handler=None)
    with pytest.raises(Exception) as raised:
        agent("hello")
    chain, node = [], raised.value
    while node is not None:
        chain.append(node)
        node = node.__cause__ or node.__context__
    assert any(isinstance(e, LambdaHookProtocolError) for e in chain)
    assert len(hook.payloads) == 1, "a protocol error is not retried"


def test_a_max_tokens_stop_reaches_strands_as_truncation(runtime_trap):
    from strands.types.exceptions import MaxTokensReachedException

    hook = _ScriptedHook([lambda p: _v2([{"text": "partial"}], "max_tokens")])
    agent = Agent(model=_model(hook), callback_handler=None)
    with pytest.raises(MaxTokensReachedException):
        agent("hello")


def test_a_missing_or_foreign_hook_arn_is_refused_when_the_model_is_built():
    with pytest.raises(ValueError, match="model_lambda_hook_arn is required"):
        LambdaHookModel(lambda_arn=None)
    with pytest.raises(ValueError, match="GENAIIDP-"):
        LambdaHookModel(lambda_arn="arn:aws:lambda:us-east-1:123456789012:function:x")


def test_the_model_never_streams_and_reports_its_hook():
    model = LambdaHookModel(lambda_arn=HOOK, max_tokens=10, model_id="ignored")
    config = model.get_config()
    assert config.get("model_id") == "LambdaHook"
    assert config.get("streaming") is False
    assert model.lambda_arn == HOOK
    with pytest.raises(RuntimeError, match="does not stream"):
        model.client.converse_stream()
    # Token counting falls back to Strands' estimate rather than calling Bedrock.
    count = asyncio.run(
        model.count_tokens([{"role": "user", "content": [{"text": "hi"}]}])
    )
    assert count > 0


def test_a_turn_is_not_started_inside_the_deadline_reserve(runtime_trap):
    """The pre-call half of the agent deadline guard applies to a hook turn."""
    import time

    from idp_common import lambda_deadline
    from idp_common.extraction.agent_deadline import AgentDeadlineExceeded

    hook = _ScriptedHook([lambda p: _v2([{"text": "x"}], "end_turn")])
    model = _model(hook)
    lambda_deadline.set_lambda_deadline_epoch(time.time() + 5)
    try:
        with pytest.raises(AgentDeadlineExceeded, match="turn not started"):
            model.client.converse(
                modelId="LambdaHook",
                messages=[{"role": "user", "content": [{"text": "hi"}]}],
            )
    finally:
        lambda_deadline.set_lambda_deadline_epoch(None)
    assert not hook.payloads


def test_the_agentic_hook_model_has_no_ladder_of_its_own(runtime_trap):
    """invoke_agent_with_retry is the only retrier: a throttled turn is one
    invocation, raised for that ladder to retry, not seven inside it."""
    from botocore.exceptions import ClientError

    from idp_common.config.models import IDPConfig
    from idp_common.extraction.agentic_idp import _lambda_hook_agent_model

    model = _lambda_hook_agent_model(
        IDPConfig(extraction={"model_lambda_hook_arn": HOOK}),
        context="Extraction",
        max_tokens=None,
        max_retries=7,
    )
    assert model.client.max_retries == 0
    calls = []

    class _Throttled:
        def invoke(self, **_kw):
            calls.append(1)
            raise ClientError(
                {"Error": {"Code": "TooManyRequestsException", "Message": "slow"}},
                "Invoke",
            )

    model.client._bedrock._lambda_client = _Throttled()
    model.client._bedrock._put_metric = MagicMock()
    from strands.types.exceptions import ModelThrottledException

    # Re-raised for the agent's ladder to retry, as the hook ladder would have.
    with pytest.raises(ModelThrottledException) as raised:
        model.client.converse(
            modelId="LambdaHook",
            messages=[{"role": "user", "content": [{"text": "x"}]}],
        )
    assert len(calls) == 1
    assert isinstance(raised.value.__cause__, ClientError)


def test_tool_result_status_reaches_the_hook(runtime_trap):
    hook = _ScriptedHook(
        [
            lambda p: _v2(
                [
                    {
                        "toolUse": {
                            "toolUseId": "t",
                            "name": "lookup_total",
                            "input": {"invoice": "A"},
                        }
                    }
                ],
                "tool_use",
            ),
            lambda p: _v2([{"text": "done"}], "end_turn"),
        ]
    )
    Agent(model=_model(hook), tools=[lookup_total], callback_handler=None)("go")
    (result,) = [
        b["toolResult"]
        for m in hook.payloads[1]["messages"]
        for b in m["content"]
        if "toolResult" in b
    ]
    assert result["status"] == "success"


@pytest.mark.parametrize(
    "block",
    [
        {"reasoningContent": {"redactedContent": "abc"}},
        {"reasoningContent": {"reasoningText": {"signature": "s"}}},
    ],
)
def test_a_reasoning_block_without_text_is_refused(block):
    with pytest.raises(LambdaHookProtocolError, match="reasoningText.text"):
        parse_converse_reply(_v2([block, {"text": "x"}], "end_turn"), HOOK)
