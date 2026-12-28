# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The ``embed`` operation of the LambdaHook protocol (issue #2609).

``BedrockClient.generate_embedding`` with ``model_id="LambdaHook"`` sends a
protocol version 2 ``embed`` request to the hook and calls no Bedrock model; the
reply must echo ``protocolVersion: 2`` and carry one vector per input. These
tests drive the real client with only the boto3 clients replaced, and pin both
the request shape a hook receives and every way a reply is refused.
"""

from __future__ import annotations

import io
import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from idp_common.bedrock.client import BedrockClient, embedding_metering_key
from idp_common.bedrock.lambda_hook_protocol import (
    LambdaHookProtocolError,
    parse_embed_reply,
)

pytestmark = pytest.mark.unit

HOOK = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-embed-hook"


class _Lambda:
    """A ``lambda`` client answering each invoke with ``reply`` (or ``reply(payload)``)."""

    def __init__(self, reply: Any) -> None:
        self.reply = reply
        self.payloads: list[dict] = []

    def invoke(self, FunctionName: str, Payload: bytes, **_kw: Any) -> dict:
        payload = json.loads(Payload)
        self.payloads.append({"FunctionName": FunctionName, **payload})
        body = self.reply(payload) if callable(self.reply) else self.reply
        return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(body).encode())}


def _client(reply: Any, monkeypatch, bucket: str | None = "staging") -> tuple:
    if bucket:
        monkeypatch.setenv("WORKING_BUCKET", bucket)
    else:
        monkeypatch.delenv("WORKING_BUCKET", raising=False)
    monkeypatch.setattr("time.sleep", lambda *_a, **_k: None)
    client = BedrockClient(region="us-east-1", metrics_enabled=False, max_retries=2)
    hook = _Lambda(reply)
    runtime = MagicMock(name="bedrock-runtime")
    s3 = MagicMock(name="s3")
    client._lambda_client = hook
    client._client = runtime
    client._s3_client = s3
    return client, hook, runtime, s3


def _ok(payload: dict) -> dict:
    return {
        "protocolVersion": 2,
        "embeddings": [[0.1, 0.2, 0.3] for _ in payload["inputs"]],
        "usage": {"inputTokens": 7},
    }


def _png() -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"0" * 32


def test_a_text_embedding_goes_to_the_hook_as_an_embed_request(monkeypatch):
    client, hook, runtime, _ = _client(_ok, monkeypatch)
    usage: dict = {}
    vector = client.generate_embedding(
        text="  an   invoice ",
        model_id="LambdaHook",
        model_lambda_hook_arn=HOOK,
        input_type="search_query",
        context="Evaluation",
        usage=usage,
    )
    assert vector == [0.1, 0.2, 0.3]
    assert usage == {"inputTokens": 7}
    assert not runtime.mock_calls, "no Bedrock model may be called"
    (sent,) = hook.payloads
    assert sent == {
        "FunctionName": HOOK,
        "protocolVersion": 2,
        "operation": "embed",
        "modelId": "LambdaHook",
        "inputs": [{"text": "an invoice"}],
        "inputType": "search_query",
        "context": "Evaluation",
    }


def test_an_image_is_staged_in_s3_and_sent_by_reference(monkeypatch):
    client, hook, runtime, s3 = _client(_ok, monkeypatch)
    client.generate_embedding(
        image_bytes=_png(), model_id="LambdaHook", model_lambda_hook_arn=HOOK
    )
    assert not runtime.mock_calls
    put = s3.put_object.call_args.kwargs
    assert put["Bucket"] == "staging" and put["Key"].startswith("temp/lambdahook/")
    assert put["Body"] == _png()
    (sent,) = hook.payloads
    (embed_input,) = sent["inputs"]
    assert embed_input == {
        "image": {
            "format": "png",
            "source": {"s3Location": {"uri": f"s3://staging/{put['Key']}"}},
        }
    }
    # The JSON payload carries no image bytes at all.
    assert "bytes" not in json.dumps(sent)


def test_an_image_that_cannot_be_staged_is_refused_not_sent_inline(monkeypatch):
    client, hook, runtime, _ = _client(_ok, monkeypatch, bucket=None)
    with pytest.raises(ValueError, match="could not be staged in S3"):
        client.generate_embedding(
            image_bytes=_png(), model_id="LambdaHook", model_lambda_hook_arn=HOOK
        )
    assert not hook.payloads and not runtime.mock_calls


@pytest.mark.parametrize(
    "reply, match",
    [
        # A hook written for protocol version 1 answers like a Converse call.
        (
            {
                "output": {
                    "message": {"role": "assistant", "content": [{"text": "x"}]}
                },
                "usage": {},
            },
            "without echoing protocolVersion: 2",
        ),
        ({"embeddings": [[0.1]]}, "without echoing protocolVersion: 2"),
        ({"protocolVersion": "2", "embeddings": [[0.1]]}, "protocolVersion: 2"),
        ({"protocolVersion": True, "embeddings": [[0.1]]}, "protocolVersion: 2"),
        ({"protocolVersion": 2}, "without an 'embeddings' list"),
        ({"protocolVersion": 2, "embeddings": []}, "returned 0 embeddings for 1"),
        ({"protocolVersion": 2, "embeddings": [[]]}, "not a non-empty list"),
        ({"protocolVersion": 2, "embeddings": [["a"]]}, "not a non-empty list"),
        ({"protocolVersion": 2, "embeddings": [[True]]}, "not a non-empty list"),
        ({"protocolVersion": 2, "embeddings": [0.1, 0.2]}, "returned 2 embeddings"),
    ],
)
def test_a_reply_that_does_not_follow_the_protocol_is_refused(
    reply, match, monkeypatch
):
    client, hook, runtime, _ = _client(reply, monkeypatch)
    with pytest.raises(LambdaHookProtocolError, match=match) as raised:
        client.generate_embedding(
            text="x", model_id="LambdaHook", model_lambda_hook_arn=HOOK
        )
    assert "GENAIIDP-embed-hook" in str(raised.value)
    # Refused once, not retried: the hook answered.
    assert len(hook.payloads) == 1
    assert not runtime.mock_calls


def test_a_non_finite_vector_is_refused():
    with pytest.raises(LambdaHookProtocolError, match="finite"):
        parse_embed_reply(
            {"protocolVersion": 2, "embeddings": [[float("nan")]]}, HOOK, expected=1
        )


def test_a_missing_or_foreign_hook_arn_is_refused_before_any_call(monkeypatch):
    client, hook, runtime, _ = _client(_ok, monkeypatch)
    with pytest.raises(ValueError, match="model_lambda_hook_arn is required"):
        client.generate_embedding(text="x", model_id="LambdaHook")
    with pytest.raises(ValueError, match="must start with 'GENAIIDP-'"):
        client.generate_embedding(
            text="x",
            model_id="LambdaHook",
            model_lambda_hook_arn="arn:aws:lambda:us-east-1:123456789012:function:other",
        )
    assert not hook.payloads and not runtime.mock_calls


def test_a_hook_function_error_is_retried_on_the_hook_ladder(monkeypatch):
    client, hook, runtime, _ = _client(_ok, monkeypatch)
    answers = iter([None])

    def invoke(FunctionName: str, Payload: bytes, **_kw: Any) -> dict:
        if next(answers, "ok") is None:
            return {
                "StatusCode": 200,
                "FunctionError": "Unhandled",
                "Payload": io.BytesIO(b'{"errorMessage": "boom"}'),
            }
        return _Lambda.invoke(hook, FunctionName, Payload)

    client._lambda_client = MagicMock(invoke=invoke)
    assert client.generate_embedding(
        text="x", model_id="LambdaHook", model_lambda_hook_arn=HOOK
    ) == [0.1, 0.2, 0.3]
    assert len(hook.payloads) == 1 and not runtime.mock_calls


def test_the_batch_sends_each_item_to_the_hook(monkeypatch):
    client, hook, runtime, _ = _client(_ok, monkeypatch)
    vectors = client.generate_embeddings_batch(
        [{"text": "a"}, {"text": "b"}],
        model_id="LambdaHook",
        model_lambda_hook_arn=HOOK,
        context="discovery/embedding",
        max_concurrent=1,
    )
    assert vectors == [[0.1, 0.2, 0.3], [0.1, 0.2, 0.3]]
    assert [p["context"] for p in hook.payloads] == ["discovery/embedding"] * 2
    assert not runtime.mock_calls


def test_a_bedrock_model_id_never_reaches_the_hook(monkeypatch):
    """Without the hook, the Bedrock request is unchanged and no hook is invoked."""
    client, hook, runtime, _ = _client(_ok, monkeypatch)
    runtime.invoke_model.return_value = {
        "body": io.BytesIO(b'{"embedding": [0.5, 0.5]}'),
        "ResponseMetadata": {"HTTPHeaders": {}},
    }
    assert client.generate_embedding(
        text="x",
        model_id="amazon.titan-embed-text-v2:0",
        model_lambda_hook_arn=HOOK,
    ) == [0.5, 0.5]
    assert not hook.payloads
    kwargs = runtime.invoke_model.call_args.kwargs
    assert kwargs["modelId"] == "amazon.titan-embed-text-v2:0"
    assert json.loads(kwargs["body"]) == {"inputText": "x"}


def test_the_metering_key_names_the_hook_function_or_the_model():
    assert (
        embedding_metering_key("Evaluation", "LambdaHook", HOOK + ":PROD")
        == "Evaluation/lambda_hook/GENAIIDP-embed-hook"
    )
    assert (
        embedding_metering_key("Evaluation", "us.cohere.embed-v4:0", HOOK)
        == "Evaluation/bedrock/us.cohere.embed-v4:0"
    )


def test_section_embeddings_cache_reference_vectors_per_hook(monkeypatch):
    """Two hooks may embed with different models, so a reference vector one hook
    returned is never served for the other."""
    from types import SimpleNamespace

    from idp_common.classification import embeddings_labeler as el
    from idp_common.config.models import SectionClassificationConfig

    el.clear_reference_cache()
    client, hook, runtime, _ = _client(_ok, monkeypatch)
    other = HOOK.replace("GENAIIDP-embed-hook", "GENAIIDP-other-hook")
    labelers = []
    for arn in (HOOK, other, HOOK):
        section = SectionClassificationConfig(
            method="embeddings",
            embeddings={"model": "LambdaHook", "model_lambda_hook_arn": arn},
            low_confidence={"min_confidence": 0.5, "on_low_confidence": "llm"},
        )
        labeler = el.EmbeddingSectionLabeler(
            SimpleNamespace(region="us-east-1"), section
        )
        labeler._client = client
        labelers.append(labeler)
    meterings = [
        labeler._embed_cached(text="Invoice: a bill", image_bytes=None, where="ref")[1]
        for labeler in labelers
    ]
    el.clear_reference_cache()
    assert [p["FunctionName"] for p in hook.payloads] == [HOOK, other]
    assert meterings[0] == {
        "SectionClassification/lambda_hook/GENAIIDP-embed-hook": {
            "requests": 1,
            "inputTokens": 7,
            "totalTokens": 7,
        }
    }
    assert meterings[2] == {}, "the third call is served from the cache"
    assert not runtime.mock_calls


def test_whitespace_only_text_sends_no_request(monkeypatch):
    client, hook, runtime, _ = _client(_ok, monkeypatch)
    assert (
        client.generate_embedding(
            text="   \n ", model_id="LambdaHook", model_lambda_hook_arn=HOOK
        )
        == []
    )
    assert not hook.payloads and not runtime.mock_calls


def test_a_configuration_error_is_a_value_error_naming_the_cause():
    from idp_common.bedrock.client import validate_lambda_hook_arn
    from idp_common.bedrock.lambda_hook_protocol import LambdaHookConfigurationError

    with pytest.raises(LambdaHookConfigurationError) as raised:
        validate_lambda_hook_arn(None)
    assert isinstance(raised.value, ValueError)


@pytest.mark.parametrize("reply", [[[0.1, 0.2]], None, "oops", 3])
def test_a_reply_that_is_not_an_object_is_refused_once(reply, monkeypatch):
    client, hook, runtime, _ = _client(reply, monkeypatch)
    with pytest.raises(LambdaHookProtocolError, match="not a JSON object"):
        client.generate_embedding(
            text="x", model_id="LambdaHook", model_lambda_hook_arn=HOOK
        )
    assert len(hook.payloads) == 1, "refused, not retried"
    assert not runtime.mock_calls


@pytest.mark.parametrize("reply", [[[0.1, 0.2]], None, "oops"])
def test_a_version_1_reply_that_is_not_an_object_costs_one_invocation(
    reply, monkeypatch
):
    """The ladder returns a non-object reply for its caller to check rather than
    crashing on it and retrying, on the version 1 Converse path too."""
    client, hook, runtime, _ = _client(reply, monkeypatch)
    result = client.invoke_model(
        model_id="LambdaHook",
        system_prompt="s",
        content=[{"text": "x"}],
        model_lambda_hook_arn=HOOK,
        context="Extraction",
    )
    assert result["response"] == reply
    assert len(hook.payloads) == 1
    assert not runtime.mock_calls
