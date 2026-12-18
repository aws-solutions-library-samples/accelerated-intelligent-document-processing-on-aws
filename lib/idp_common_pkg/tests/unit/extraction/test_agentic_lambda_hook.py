# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Agentic extraction with ``model: LambdaHook`` runs its agent through the hook (#2610).

``structured_output_async`` builds a ``LambdaHookModel`` when the model id is
``LambdaHook``, so each turn of the extraction agent — the tool call that records
the extraction and the turn after it — is a protocol version 2 request to
``extraction.model_lambda_hook_arn``. Every boto3 client is replaced: a
``bedrock-runtime`` client is a trap, ``lambda`` is a scripted hook. The run
must complete with the hook's extraction, meter it under the hook's name, and
make no Bedrock call; with a Bedrock model id the hook is never reached.
"""

from __future__ import annotations

import asyncio
import io
import json
from typing import Any
from unittest.mock import MagicMock

import boto3
import pytest
from pydantic import BaseModel, Field

from idp_common.config.models import IDPConfig

pytestmark = pytest.mark.unit

HOOK = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-agentic-hook"


def _png() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), "white").save(buffer, format="PNG")
    return buffer.getvalue()


class Invoice(BaseModel):
    """An invoice."""

    invoice_number: str = Field(description="The invoice number")


class _Hook:
    def __init__(self) -> None:
        self.payloads: list[dict] = []

    def invoke(self, FunctionName: str, Payload: bytes, **_kw: Any) -> dict:
        payload = json.loads(Payload)
        self.payloads.append({"FunctionName": FunctionName, **payload})
        tool_names = {
            t["toolSpec"]["name"]
            for t in payload["toolConfig"]["tools"]
            if "toolSpec" in t
        }
        assert "extraction_tool" in tool_names
        if len(self.payloads) == 1:
            content = [
                {
                    "toolUse": {
                        "toolUseId": "call-1",
                        "name": "extraction_tool",
                        "input": {"extraction": {"invoice_number": "INV-7"}},
                    }
                }
            ]
            stop = "tool_use"
        else:
            content = [{"text": "Extraction complete."}]
            stop = "end_turn"
        reply = {
            "protocolVersion": 2,
            "output": {"message": {"role": "assistant", "content": content}},
            "stopReason": stop,
            "usage": {"inputTokens": 100, "outputTokens": 10, "totalTokens": 110},
        }
        return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(reply).encode())}


@pytest.fixture
def runtime(monkeypatch):
    from idp_common.bedrock import client as client_module

    calls: list[str] = []
    hook = _Hook()

    class _Trap:
        def __getattr__(self, name: str) -> Any:
            if name.startswith("__") or name in ("meta", "exceptions"):
                return MagicMock()

            def operation(*_a: Any, **_k: Any) -> Any:
                calls.append(name)
                raise AssertionError(f"direct bedrock-runtime call: {name}")

            return operation

    def fake_client(_session: Any, service_name: str, *_a: Any, **_k: Any) -> Any:
        if service_name == "bedrock-runtime":
            return _Trap()
        if service_name == "lambda":
            return hook
        return MagicMock(name=service_name)

    monkeypatch.setattr(boto3.session.Session, "client", fake_client)
    for attribute in ("_client", "_lambda_client", "_s3_client"):
        monkeypatch.setattr(client_module.default_client, attribute, None)
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("WORKING_BUCKET", "staging-bucket")
    monkeypatch.delenv("BEDROCK_ASSUME_ROLE_ARN", raising=False)
    monkeypatch.setattr("time.sleep", lambda *_a, **_k: None)
    yield calls, hook


def _config(**extraction: Any) -> IDPConfig:
    return IDPConfig(
        extraction={
            "mode": "advanced",
            "model": "LambdaHook",
            "model_lambda_hook_arn": HOOK,
            **extraction,
        }
    )


def test_agentic_extraction_runs_its_turns_through_the_hook(runtime):
    from idp_common.extraction.agentic_idp import structured_output_async

    calls, hook = runtime
    result, response = asyncio.run(
        structured_output_async(
            model_id="LambdaHook",
            data_format=Invoice,
            prompt="Extract the invoice number. Invoice INV-7.",
            config=_config(),
            page_images=[_png()],
            context="Extraction",
            strands_throttle_retries=False,
        )
    )
    assert calls == [], f"agentic extraction called Bedrock directly: {calls}"
    assert result.invoice_number == "INV-7"
    assert len(hook.payloads) >= 2, "the run is multi-turn"
    assert {p["FunctionName"] for p in hook.payloads} == {HOOK}
    assert {p["context"] for p in hook.payloads} == {"Extraction"}
    assert all(p["protocolVersion"] == 2 for p in hook.payloads)
    # The second turn answers the first turn's tool call.
    second = hook.payloads[1]["messages"]
    assert any(
        "toolResult" in block and block["toolResult"]["toolUseId"] == "call-1"
        for message in second
        for block in message["content"]
    )
    assert "bytes" not in json.dumps(hook.payloads)
    (key,) = [k for k in response["metering"] if not k.startswith("_")]
    assert key == "Extraction/lambda_hook/GENAIIDP-agentic-hook"
    assert response["metering"][key].get("inputTokens") == 100 * len(hook.payloads)
    # The hook ladder's units beyond tokens are metered too: one request a turn.
    assert response["metering"][key].get("requests") == len(hook.payloads)


def test_a_missing_hook_arn_fails_before_any_turn(runtime):
    from idp_common.extraction.agentic_idp import structured_output_async

    calls, hook = runtime
    with pytest.raises(ValueError, match="model_lambda_hook_arn is required"):
        asyncio.run(
            structured_output_async(
                model_id="LambdaHook",
                data_format=Invoice,
                prompt="x",
                config=_config(model_lambda_hook_arn=None),
            )
        )
    assert not hook.payloads and not calls


def test_a_bedrock_model_id_never_reaches_the_hook(runtime):
    """Without the hook, agentic extraction builds Strands' BedrockModel as before."""
    from idp_common.extraction.agentic_idp import structured_output_async

    calls, hook = runtime
    with pytest.raises(Exception):
        asyncio.run(
            structured_output_async(
                model_id="us.anthropic.claude-sonnet-4-6",
                data_format=Invoice,
                prompt="x",
                config=_config(model="us.anthropic.claude-sonnet-4-6"),
                strands_throttle_retries=False,
            )
        )
    assert calls and calls[0] == "converse_stream"
    assert not hook.payloads


def test_agentic_policy_discovery_sends_its_turns_to_the_rules_hook(runtime):
    """Agentic policy discovery reads discovery.rules.model_lambda_hook_arn."""
    from idp_common.extraction import agentic_idp

    calls, hook = runtime
    captured: dict = {}

    class _Stop(Exception):
        pass

    def fake_structured_output(**kwargs: Any):
        captured.update(kwargs)
        raise _Stop()

    from idp_common.discovery import rules_discovery

    config = IDPConfig(
        discovery={
            "rules": {
                "model": "LambdaHook",
                "model_lambda_hook_arn": HOOK.replace("agentic-hook", "rules-hook"),
                "agentic": {"enabled": True},
            }
        }
    )
    service = rules_discovery.RulesDiscovery(
        input_bucket="b", input_prefix="p", region="us-east-1", config=config
    )
    original = rules_discovery.structured_output
    rules_discovery.structured_output = fake_structured_output
    try:
        with pytest.raises(_Stop):
            service._extract_rules_agentic(
                document_content=b"%PDF-1.4",
                file_extension="pdf",
                model_id="LambdaHook",
                system_prompt="s",
                user_prompt="u",
                max_tokens=None,
            )
    finally:
        rules_discovery.structured_output = original
    assert captured["model_id"] == "LambdaHook"
    assert captured["context"] == "RulesDiscovery"
    assert captured["config"].extraction.model_lambda_hook_arn.endswith(
        ":function:GENAIIDP-rules-hook"
    )
    assert agentic_idp is not None


def _client_error(code: str) -> Exception:
    from botocore.exceptions import ClientError

    return ClientError({"Error": {"Code": code, "Message": "transient"}}, "Invoke")


def _unhandled(message: str) -> dict:
    return {
        "StatusCode": 200,
        "FunctionError": "Unhandled",
        "Payload": io.BytesIO(json.dumps({"errorMessage": message}).encode()),
    }


class _FlakyHook(_Hook):
    """Fails the turn numbered ``fail_on`` (1-based) twice, then answers."""

    def __init__(self, failure: Any, fail_on: int, failures: int = 2) -> None:
        super().__init__()
        self.failure = failure
        self.fail_on = fail_on
        self.failures_left = failures
        self.attempts = 0

    def invoke(self, FunctionName: str, Payload: bytes, **kw: Any) -> dict:
        self.attempts += 1
        if len(self.payloads) + 1 == self.fail_on and self.failures_left:
            self.failures_left -= 1
            if isinstance(self.failure, Exception):
                raise self.failure
            return self.failure()
        return super().invoke(FunctionName=FunctionName, Payload=Payload, **kw)


@pytest.mark.parametrize("fail_on", [1, 2], ids=["first-turn", "later-turn"])
@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(_client_error("TooManyRequestsException"), id="throttle"),
        pytest.param(_client_error("ServiceException"), id="service"),
        pytest.param(_client_error("EC2ThrottledException"), id="ec2-throttle"),
        pytest.param(_client_error("ResourceConflictException"), id="conflict"),
    ],
)
def test_a_transient_hook_failure_is_retried_by_the_agent_ladder(
    failure, fail_on, runtime, monkeypatch
):
    """With no retries on the hook ladder, the agent's ladder retries what the
    hook ladder would have: each turn fails twice and the run still completes,
    one invocation per attempt."""
    from idp_common.extraction.agentic_idp import structured_output_async

    calls, _ = runtime
    flaky = _FlakyHook(failure, fail_on)

    async def no_sleep(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", no_sleep)
    monkeypatch.setattr(boto3.session.Session, "client", _client_factory(flaky))
    result, _ = asyncio.run(
        structured_output_async(
            model_id="LambdaHook",
            data_format=Invoice,
            prompt="Extract. Invoice INV-7.",
            config=_config(),
            context="Extraction",
            strands_throttle_retries=False,
        )
    )
    assert result.invoice_number == "INV-7"
    assert flaky.attempts == len(flaky.payloads) + 2
    assert calls == []


def test_a_handled_function_error_is_not_retried(runtime, monkeypatch):
    from idp_common.extraction.agentic_idp import structured_output_async

    def handled() -> dict:
        return {
            "StatusCode": 200,
            "FunctionError": "Handled",
            "Payload": io.BytesIO(b'{"errorMessage": "bad input"}'),
        }

    flaky = _FlakyHook(handled, 1)
    monkeypatch.setattr(boto3.session.Session, "client", _client_factory(flaky))
    with pytest.raises(Exception, match="bad input"):
        asyncio.run(
            structured_output_async(
                model_id="LambdaHook",
                data_format=Invoice,
                prompt="x",
                config=_config(),
                strands_throttle_retries=False,
            )
        )
    assert flaky.attempts == 1


def _client_factory(hook: Any):
    def fake_client(_session: Any, service_name: str, *_a: Any, **_k: Any) -> Any:
        if service_name == "bedrock-runtime":
            raise AssertionError("a bedrock-runtime client was built")
        if service_name == "lambda":
            return hook
        return MagicMock(name=service_name)

    return fake_client


@pytest.mark.parametrize("fail_on", [1, 2], ids=["first-turn", "later-turn"])
def test_one_unhandled_function_error_is_re_invoked_once(fail_on, runtime):
    """A hook crash that does not recur costs one more invocation, not a run."""
    from idp_common.extraction.agentic_idp import structured_output_async

    flaky = _FlakyHook(
        lambda: _unhandled("Task timed out after 30.00 seconds"), fail_on, failures=1
    )
    boto3.session.Session.client = _client_factory(flaky)  # restored by fixture
    result, _ = asyncio.run(
        structured_output_async(
            model_id="LambdaHook",
            data_format=Invoice,
            prompt="Extract. Invoice INV-7.",
            config=_config(),
            strands_throttle_retries=False,
        )
    )
    assert result.invoice_number == "INV-7"
    assert flaky.attempts == len(flaky.payloads) + 1


@pytest.mark.parametrize("fail_on", [1, 2], ids=["first-turn", "later-turn"])
def test_a_hook_that_keeps_crashing_fails_without_becoming_transient(fail_on, runtime):
    """Lambda reports a hook bug and a hook crash alike as Unhandled; one that
    recurs fails the run after two invocations of that turn, as a non-transient
    error, so Step Functions does not retry a broken hook for hours."""
    from idp_common.extraction.agentic_idp import structured_output_async
    from idp_common.utils.transient_errors import is_transient_error

    flaky = _FlakyHook(lambda: _unhandled("KeyError: 'messages'"), fail_on, failures=99)
    boto3.session.Session.client = _client_factory(flaky)  # restored by fixture
    with pytest.raises(Exception) as raised:
        asyncio.run(
            structured_output_async(
                model_id="LambdaHook",
                data_format=Invoice,
                prompt="x",
                config=_config(),
                strands_throttle_retries=False,
            )
        )
    assert not is_transient_error(raised.value)
    assert flaky.attempts == len(flaky.payloads) + 2


def test_failure_metering_keeps_hook_requests_without_usage():
    """A hook that reports no usage still made requests, and a failed run meters them."""
    from types import SimpleNamespace

    from idp_common.extraction.agentic_idp import _agent_run_metering

    key = "Extraction/lambda_hook/GENAIIDP-agentic-hook"
    agent = SimpleNamespace(
        event_loop_metrics=SimpleNamespace(accumulated_usage={}),
        model=SimpleNamespace(
            lambda_arn=HOOK,
            client=SimpleNamespace(metering={key: {"requests": 2}}),
        ),
    )
    metering = _agent_run_metering(agent, "Extraction", "LambdaHook")
    assert metering[key].get("requests") == 2
