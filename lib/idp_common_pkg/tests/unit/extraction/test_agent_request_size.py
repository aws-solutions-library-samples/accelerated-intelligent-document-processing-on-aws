# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every request an extraction agent sends is held under the request size (#2601).

Extraction sizes the agent's page images once, at load time, for the pages one
request attaches. The Strands loop then re-sends every image in the conversation
on every turn and adds a copy per ``view_image`` call, so a long conversation's
request outgrew the budget, Bedrock refused it as "Input is too long", and the
refusal was explained as a context-window overflow.

The first half runs the guard against a fake client; the second runs the real
``Agent``, ``BedrockModel`` and retry ladder with only the boto3 client's
``converse_stream`` scripted, as ``test_agent_deadline.py`` does. The budget is
patched per test and sized from the fixture's own measured bytes, never from a
hard-coded figure.
"""

from __future__ import annotations

import asyncio
import io
import json
import random
import sys
from typing import Any
from unittest.mock import MagicMock

import boto3
import pytest
from PIL import Image
from pydantic import BaseModel

from idp_common import image
from idp_common.extraction.agent_deadline import install_agent_deadline_guard
from idp_common.image import base64_encoded_size, request_image_encoded_bytes
from idp_common.utils.agent_request_size import (
    fit_agent_request_messages,
    install_agent_request_size_guard,
)
from idp_common.utils.bedrock_utils import (
    RequestImagePayloadTooLarge,
    find_request_image_payload_too_large,
    is_image_request_rejection,
    is_input_token_overflow,
)

pytestmark = pytest.mark.unit


def _noise(seed: int, size: tuple[int, int] = (200, 260)) -> bytes:
    """A page JPEG cannot compress much, so every rung of the ladder moves it."""
    rng = random.Random(seed)
    w, h = size
    img = Image.frombytes(
        "RGB", size, bytes(rng.getrandbits(8) for _ in range(w * h * 3))
    )
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _flat_png(size: tuple[int, int] = (64, 64)) -> bytes:
    """A page no rung can shrink: a JPEG of it is larger than the PNG, and so is
    every downscale, so ``reduce_image_payload`` keeps it as it is."""
    buf = io.BytesIO()
    Image.new("RGB", size, (255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


def _request(images: list[bytes]) -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = [{"text": "extract"}]
    content += [{"image": {"format": "jpeg", "source": {"bytes": d}}} for d in images]
    return [{"role": "user", "content": content}]


def _encoded(data: bytes) -> int:
    return base64_encoded_size(len(data))


@pytest.fixture(scope="module")
def pages() -> list[bytes]:
    return [_noise(seed) for seed in range(6)]


class _Client:
    def __init__(self):
        self.requests: list[dict[str, Any]] = []

    def converse_stream(self, **request: Any) -> dict[str, Any]:
        self.requests.append(request)
        return {"stream": iter(())}

    def converse(self, **request: Any) -> dict[str, Any]:
        self.requests.append(request)
        return {}


def _agent_with(client: Any) -> Any:
    agent = MagicMock()
    agent.model.client = client
    return agent


# ------------------------------------------------------------------ the guard alone


def test_a_request_within_budget_is_sent_as_built(pages, monkeypatch):
    messages = _request(pages)
    monkeypatch.setattr(
        image,
        "BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES",
        request_image_encoded_bytes(messages),
    )
    client = _Client()
    assert install_agent_request_size_guard(_agent_with(client))
    client.converse_stream(messages=messages, modelId="m")
    assert client.requests[0]["messages"] is messages  # not even copied


@pytest.mark.parametrize("method", ["converse_stream", "converse"])
def test_an_over_budget_request_is_fitted_and_the_conversation_kept(
    pages, monkeypatch, method
):
    messages = _request(pages)
    before = [b["image"]["source"]["bytes"] for b in messages[0]["content"][1:]]
    total = request_image_encoded_bytes(messages)
    budget = int(total * 0.7)
    monkeypatch.setattr(image, "BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES", budget)
    client = _Client()
    install_agent_request_size_guard(_agent_with(client))

    getattr(client, method)(messages=messages, modelId="m", system=[{"text": "s"}])

    (sent,) = client.requests
    assert request_image_encoded_bytes(sent["messages"]) <= budget < total
    # Every page the model was shown is still there, and nothing else changed.
    assert len(sent["messages"][0]["content"]) == len(messages[0]["content"])
    assert sent["modelId"] == "m" and sent["system"] == [{"text": "s"}]
    # The conversation Strands built the request from keeps its own bytes.
    after = [b["image"]["source"]["bytes"] for b in messages[0]["content"][1:]]
    assert all(a is b for a, b in zip(after, before))
    assert request_image_encoded_bytes(messages) == total


def test_a_request_no_rung_can_fit_is_refused_before_it_is_sent(monkeypatch):
    flat = _flat_png()
    messages = _request([flat] * 5)
    monkeypatch.setattr(
        image, "BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES", _encoded(flat) * 4
    )
    client = _Client()
    install_agent_request_size_guard(_agent_with(client))
    with pytest.raises(RequestImagePayloadTooLarge) as raised:
        client.converse_stream(messages=messages)
    assert client.requests == []
    # Classified as a size refusal: claimed by the image matcher (no retry
    # ladder spends its backoff on it), never by the token-overflow one.
    assert is_image_request_rejection(raised.value)
    assert not is_input_token_overflow(raised.value)


def test_a_conversation_past_the_many_image_threshold_gets_the_dimension_cap():
    """Each ``view_image`` call adds a block; past the threshold Bedrock caps every
    image at the many-image dimension, so the guard clamps the copy it sends."""
    wide = _flat_png((image.BEDROCK_MANY_IMAGE_MAX_DIMENSION + 100, 1000))
    small = _flat_png()
    messages = _request([wide] + [small] * image.BEDROCK_MANY_IMAGE_COUNT_THRESHOLD)
    client = _Client()
    install_agent_request_size_guard(_agent_with(client))
    client.converse_stream(messages=messages)

    (sent,) = client.requests
    sent_wide = sent["messages"][0]["content"][1]["image"]["source"]["bytes"]
    with Image.open(io.BytesIO(sent_wide)) as img:
        assert max(img.size) <= image.BEDROCK_MANY_IMAGE_MAX_DIMENSION
    assert messages[0]["content"][1]["image"]["source"]["bytes"] is wide


def test_under_the_many_image_threshold_the_dimension_cap_does_not_apply():
    wide = _flat_png((image.BEDROCK_MANY_IMAGE_MAX_DIMENSION + 100, 1000))
    messages = _request([wide])
    client = _Client()
    install_agent_request_size_guard(_agent_with(client))
    client.converse_stream(messages=messages)
    assert client.requests[0]["messages"] is messages


def test_a_fit_that_fails_otherwise_sends_the_request_unchanged(pages, monkeypatch):
    messages = _request(pages)
    monkeypatch.setattr(image, "BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES", 1)

    def broken(*_a: Any, **_k: Any) -> None:
        raise OSError("decoder broke")

    monkeypatch.setattr(image, "fit_request_image_payload", broken)
    assert fit_agent_request_messages(messages) is messages


def test_a_failing_many_image_clamp_sends_the_request_unchanged(monkeypatch):
    small = _flat_png()
    messages = _request([small] * (image.BEDROCK_MANY_IMAGE_COUNT_THRESHOLD + 1))

    def broken(*_a: Any, **_k: Any) -> int:
        raise OSError("decoder broke")

    monkeypatch.setattr(image, "fit_images_in_request", broken)
    assert fit_agent_request_messages(messages) is messages


def test_installing_twice_wraps_once_and_it_wraps_the_deadline_guard():
    client = _Client()
    agent = _agent_with(client)
    install_agent_deadline_guard(agent)
    deadline_guard = client.converse_stream
    install_agent_request_size_guard(agent)
    outer = client.converse_stream
    install_agent_request_size_guard(agent)
    assert client.converse_stream is outer
    # The size guard is the outer one, so the deadline check stays last.
    assert outer._method is deadline_guard


def test_a_model_without_a_client_is_left_alone():
    agent = MagicMock(spec=["model"])
    agent.model = object()
    assert install_agent_request_size_guard(agent) is False


def test_the_agent_overflow_heuristic_never_claims_a_size_refusal():
    """Judged by type: a message that happens to carry overflow wording is still a
    size refusal, so the larger-window remedies are never attached to it."""
    agentic = pytest.importorskip(
        "idp_common.extraction.agentic_idp",
        reason="strands-agents not installed (a stub does not count)",
    )
    refusal = RequestImagePayloadTooLarge(
        "Input is too long for requested model: over the context window",
        encoded_bytes=2,
        max_encoded_bytes=1,
        images=1,
    )
    wrapped = RuntimeError(str(refusal))
    wrapped.__cause__ = refusal
    assert not agentic._is_context_overflow_error(refusal)
    assert not agentic._is_context_overflow_error(wrapped)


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


def _tool_call(n: int, name: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"messageStart": {"role": "assistant"}},
        {
            "contentBlockStart": {
                "start": {"toolUse": {"toolUseId": f"t{n}", "name": name}}
            }
        },
        {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(payload)}}}},
        {"contentBlockStop": {}},
        {"messageStop": {"stopReason": "tool_use"}},
        {"metadata": {"usage": dict(_USAGE), "metrics": {"latencyMs": 1}}},
    ]


def _text() -> list[dict[str, Any]]:
    return [
        {"messageStart": {"role": "assistant"}},
        {"contentBlockDelta": {"delta": {"text": "Done."}}},
        {"contentBlockStop": {}},
        {"messageStop": {"stopReason": "end_turn"}},
        {"metadata": {"usage": dict(_USAGE), "metrics": {"latencyMs": 1}}},
    ]


class _ViewingScript:
    """The agent views ``views`` pages, then extracts, then ends its turn.

    Records, per model call, the request's image count and encoded bytes as the
    client received them, which is after every guard has run.
    """

    def __init__(self, views: int):
        self.views = views
        self.calls = 0
        self.seen: list[tuple[int, int]] = []

    def __call__(self, **request: Any) -> dict[str, Any]:
        self.calls += 1
        messages = request["messages"]
        self.seen.append(
            (
                image.count_request_image_blocks(messages),
                request_image_encoded_bytes(messages),
            )
        )
        n = self.calls
        if n <= self.views:
            return {"stream": iter(_tool_call(n, "view_image", {"image_index": 0}))}
        if n == self.views + 1:
            return {
                "stream": iter(
                    _tool_call(
                        n, "extraction_tool", {"extraction": {"invoice_number": "A"}}
                    )
                )
            }
        return {"stream": iter(_text())}


def _run_agent(monkeypatch, script: _ViewingScript, page_images: list[bytes]):
    agentic = pytest.importorskip(
        "idp_common.extraction.agentic_idp",
        reason="strands-agents not installed (a stub does not count)",
    )
    from idp_common.config.models import IDPConfig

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
    return asyncio.run(
        agentic.structured_output_async(
            model_id="us.anthropic.claude-sonnet-4-6",
            data_format=_Invoice,
            prompt="Extract the invoice number.",
            config=IDPConfig(),
            context="Extraction",
            page_images=page_images,
            strands_throttle_retries=False,
        )
    )


def test_a_conversation_that_outgrows_the_budget_is_fitted_each_turn(
    pages, monkeypatch
):
    """Four pages attached fit; each ``view_image`` adds a copy, and by the third
    view the request is over. Every request the client receives is within budget,
    and it still carries every page the model was shown."""
    attached = pages[:4]
    budget = sum(_encoded(p) for p in attached) + _encoded(pages[0]) * 2
    monkeypatch.setattr(image, "BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES", budget)
    script = _ViewingScript(views=4)

    result, _ = _run_agent(monkeypatch, script, attached)

    assert result.invoice_number == "A"
    counts = [count for count, _ in script.seen]
    assert counts[:5] == [4, 5, 6, 7, 8]  # nothing dropped from the conversation
    assert all(size <= budget for _, size in script.seen), script.seen
    # The case under test was reached: unfitted, the later requests are over.
    assert (counts[-1]) * _encoded(pages[0]) > budget


def test_a_conversation_no_rung_can_fit_fails_as_a_size_refusal(monkeypatch):
    """The refused request is never sent and not retried; the error is the size
    refusal under its own name (not Strands' wrapper, not a context overflow)
    and carries the usage of the call the agent completed before it."""
    from idp_common.bedrock.model_utils import metering_model_id
    from idp_common.utils.metering import failure_metering

    flat = _flat_png()
    attached = [flat] * 3
    monkeypatch.setattr(
        image, "BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES", _encoded(flat) * 3
    )
    script = _ViewingScript(views=5)

    with pytest.raises(RequestImagePayloadTooLarge) as raised:
        _run_agent(monkeypatch, script, attached)

    assert script.calls == 1  # the over-budget second request was never sent
    assert find_request_image_payload_too_large(raised.value) is raised.value
    key = f"Extraction/bedrock/{metering_model_id('us.anthropic.claude-sonnet-4-6')}"
    assert failure_metering(raised.value) == {key: dict(_USAGE)}


def test_a_wrapped_refusal_is_raised_under_its_own_name():
    """After a tool call Strands wraps a model-call failure in EventLoopException;
    the extraction loop re-raises the refusal itself."""
    agentic = pytest.importorskip(
        "idp_common.extraction.agentic_idp",
        reason="strands-agents not installed (a stub does not count)",
    )
    refusal = RequestImagePayloadTooLarge(
        "over budget", encoded_bytes=2, max_encoded_bytes=1, images=1
    )

    class _Agent:
        messages = None

        async def invoke_async(self, _input):
            raise RuntimeError("event loop wrapper") from refusal

    with pytest.raises(RequestImagePayloadTooLarge) as raised:
        asyncio.run(
            agentic._invoke_agent_for_extraction(
                agent=_Agent(), prompt_content=[], data_format=_Invoice
            )
        )
    assert raised.value is refusal


def test_the_old_module_path_re_exports_the_shared_guard():
    """The guard moved to ``idp_common.utils`` so discovery can use it without
    loading the extraction package; the old path stays importable."""
    from idp_common.extraction import agent_request_size as old_path

    assert old_path.install_agent_request_size_guard is install_agent_request_size_guard
    assert old_path.fit_agent_request_messages is fit_agent_request_messages
