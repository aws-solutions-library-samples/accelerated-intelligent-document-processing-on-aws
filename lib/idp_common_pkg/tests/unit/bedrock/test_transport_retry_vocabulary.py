# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every Bedrock retry ladder retries what botocore's own retries would have (#2386).

Each Bedrock client in ``idp_common`` pins botocore to one attempt so that its own
ladder is the only retry layer (#1706). That makes each ladder responsible for
botocore's whole transient transport set, which botocore defines as two base classes
(``botocore.retries.standard.TransientRetryableChecker``). The ladders listed
subclasses instead, and a TLS session that broke — botocore's ``SSLError`` — was in
no list, so it failed the call on its first attempt.

**Instrument.** The ``SSLError`` instances are the ones a real ``bedrock-runtime``
client raises when Python's ``ssl`` layer fails (only
``HTTPSConnection.connect`` is replaced; urllib3's and botocore's wrapping both run).
Every other class is built from botocore's own class tree, so a subclass botocore
adds is covered without an edit here.

**The exceptions.** botocore raises the same ``SSLError`` for a certificate that
failed verification, which fails identically on every attempt, and the same base
classes for a TLS negotiation the peer refused, a CA bundle path naming no file and
a request it could not build. None of those is retried on any ladder: each applies
``model_utils.is_deterministic_transport_failure``, the rule
``utils.transient_errors`` applies at the task level, so a failure the task would
not retry is not retried four times inside the call first.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import botocore.exceptions
import pytest
from botocore.retries.standard import TransientRetryableChecker

from idp_common.bedrock import openai_responses as oar
from idp_common.bedrock.client import BedrockClient
from idp_common.bedrock.model_utils import (
    BOTOCORE_TRANSIENT_TRANSPORT_ERRORS,
    is_certificate_verification_failure,
    is_deterministic_transport_failure,
)
from idp_common.lambda_deadline import set_lambda_deadline_epoch
from idp_common.utils import bedrock_utils
from tests.unit._transport_errors import (
    CERTIFICATE_UNTRUSTED,
    HOSTNAME_MISMATCH,
    TLS_EOF,
    deterministic_transport_failures,
    raised_by_botocore,
    transport_error,
    transport_error_classes,
)

_CONVERSE_OK = {
    "output": {"message": {"role": "assistant", "content": [{"text": "ok"}]}},
    "stopReason": "end_turn",
    "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
    "metrics": {"latencyMs": 1},
}


def _real_tls_eof() -> BaseException:
    return raised_by_botocore(TLS_EOF)


def _real_certificate_failure() -> BaseException:
    return raised_by_botocore(CERTIFICATE_UNTRUSTED)


#: Every transient transport failure, by name: botocore's real TLS EOF plus one
#: instance of every class in botocore's transient tree.
def _transient_failures() -> dict[str, BaseException]:
    failures: dict[str, BaseException] = {"SSLError (TLS EOF, real)": _real_tls_eof()}
    failures.update(
        {cls.__name__: transport_error(cls) for cls in transport_error_classes()}
    )
    return failures


_TRANSIENT = sorted(_transient_failures())
# An empty or narrowed parametrisation collects as fewer tests, not as a failure.
assert len(_TRANSIENT) == len(transport_error_classes()) + 1, _TRANSIENT

#: Under botocore's transient bases, but the same on every attempt: a refused TLS
#: negotiation, a missing CA bundle, a request botocore could not build. A
#: certificate that failed verification is the fifth kind, tested on its own below.
_DETERMINISTIC = sorted(deterministic_transport_failures())
assert len(_DETERMINISTIC) >= 5, _DETERMINISTIC


@pytest.fixture(autouse=True)
def _no_sleep_no_deadline():
    set_lambda_deadline_epoch(None)
    with patch.object(BedrockClient, "_backoff_within_invocation", lambda self, n: 0.0):
        yield
    set_lambda_deadline_epoch(None)


def _recording_client(metrics: Counter) -> BedrockClient:
    client = BedrockClient(region="us-east-1")
    client._put_metric = lambda name, *a, **k: metrics.update([name])  # type: ignore[method-assign]
    return client


# --- the vocabulary ----------------------------------------------------------------


@pytest.mark.unit
def test_the_vocabulary_is_botocores_own_transient_set():
    """Pinned to the authority: a botocore that widens its checker fails here."""
    authority = set(TransientRetryableChecker._TRANSIENT_EXCEPTION_CLS)
    assert authority, "botocore's transient exception set could not be read"
    assert set(BOTOCORE_TRANSIENT_TRANSPORT_ERRORS) == authority


@pytest.mark.unit
def test_the_real_tls_eof_is_botocores_ssl_error_and_is_retryable():
    """The premise, measured: what reaches the ladder for a dropped TLS session."""
    error = _real_tls_eof()
    assert type(error) is botocore.exceptions.SSLError
    assert not is_certificate_verification_failure(error)
    assert isinstance(error, BOTOCORE_TRANSIENT_TRANSPORT_ERRORS)


@pytest.mark.unit
def test_a_certificate_that_failed_verification_is_recognised():
    """By the ``ssl`` class urllib3 wraps, and by OpenSSL's reason text where only
    the text survived, as in a urllib3 ``SSLError`` built from a string."""
    import urllib3.exceptions

    real = _real_certificate_failure()
    assert type(real) is botocore.exceptions.SSLError
    assert is_certificate_verification_failure(real)
    text_only = botocore.exceptions.SSLError(
        endpoint_url="https://bedrock.local",
        error=urllib3.exceptions.SSLError(
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"
        ),
    )
    assert is_certificate_verification_failure(text_only)
    # No reason text at all: recognised by the class urllib3 wraps, or not at all.
    mismatch = raised_by_botocore(HOSTNAME_MISMATCH)
    assert type(mismatch) is botocore.exceptions.SSLError
    assert "certificate_verify_failed" not in str(mismatch).lower()
    assert is_certificate_verification_failure(mismatch)
    # The reason name in the request URL is not a certificate failure.
    eof_on_odd_url = botocore.exceptions.SSLError(
        endpoint_url="https://bedrock.local/model/certificate_verify_failed/converse",
        error=_real_tls_eof().kwargs["error"],
    )
    assert not is_certificate_verification_failure(eof_on_odd_url)
    wrapped = RuntimeError("agent failed")
    wrapped.__cause__ = real
    assert is_certificate_verification_failure(wrapped)


@pytest.mark.unit
@pytest.mark.parametrize("name", _DETERMINISTIC)
def test_the_deterministic_failures_are_under_a_transient_base(name):
    """The premise: each is caught by every ladder's transport branch, so only the
    shared rule stops it being retried — and the rule recognises it raw and raised
    ``from``, as Strands delivers it."""
    error = deterministic_transport_failures()[name]
    assert isinstance(error, BOTOCORE_TRANSIENT_TRANSPORT_ERRORS)
    assert not is_certificate_verification_failure(error)
    assert is_deterministic_transport_failure(error)
    outer = RuntimeError("event loop failed")
    outer.__cause__ = error
    assert is_deterministic_transport_failure(outer)


@pytest.mark.unit
@pytest.mark.parametrize("name", _TRANSIENT)
def test_no_transient_failure_is_read_as_deterministic(name):
    assert not is_deterministic_transport_failure(_transient_failures()[name])


# --- the converse ladder -----------------------------------------------------------


def _converse(client: BedrockClient):
    return client._invoke_with_retry(
        model_id="us.amazon.nova-lite-v1:0",
        converse_params={
            "modelId": "us.amazon.nova-lite-v1:0",
            "messages": [{"role": "user", "content": [{"text": "hi"}]}],
            "system": [{"text": "s"}],
            "inferenceConfig": {"maxTokens": 10},
            "additionalModelRequestFields": {},
        },
        retry_count=0,
        max_retries=4,
        request_start_time=0.0,
    )


@pytest.mark.unit
@pytest.mark.parametrize("name", _TRANSIENT)
def test_the_converse_ladder_retries_every_transient_transport_failure(name):
    error = _transient_failures()[name]
    metrics: Counter = Counter()
    client = _recording_client(metrics)
    converse = MagicMock(side_effect=[error, _CONVERSE_OK])
    client._client = SimpleNamespace(converse=converse)

    result = _converse(client)

    assert converse.call_count == 2
    assert result["response"]["stopReason"] == "end_turn"
    assert metrics["BedrockTimeouts"] == 1
    assert metrics["BedrockUnexpectedErrors"] == 0


@pytest.mark.unit
def test_the_converse_ladder_does_not_retry_a_certificate_failure():
    metrics: Counter = Counter()
    client = _recording_client(metrics)
    converse = MagicMock(side_effect=[_real_certificate_failure(), _CONVERSE_OK])
    client._client = SimpleNamespace(converse=converse)

    with pytest.raises(botocore.exceptions.SSLError):
        _converse(client)

    assert converse.call_count == 1
    assert metrics["BedrockNonRetryableErrors"] == 1
    assert metrics["BedrockRequestsFailed"] == 1


@pytest.mark.unit
@pytest.mark.parametrize("name", _DETERMINISTIC)
def test_the_converse_ladder_does_not_retry_a_deterministic_transport_failure(name):
    error = deterministic_transport_failures()[name]
    metrics: Counter = Counter()
    client = _recording_client(metrics)
    converse = MagicMock(side_effect=[error, _CONVERSE_OK])
    client._client = SimpleNamespace(converse=converse)

    with pytest.raises(type(error)):
        _converse(client)

    assert converse.call_count == 1
    assert metrics["BedrockNonRetryableErrors"] == 1
    assert metrics["BedrockTimeouts"] == 0


# --- the embedding ladder ----------------------------------------------------------


class _Body:
    def read(self) -> bytes:
        return json.dumps({"embedding": [0.1, 0.2]}).encode()


def _embed(client: BedrockClient):
    return client._generate_embedding_with_retry(
        model_id="amazon.titan-embed-text-v2:0",
        request_body=json.dumps({"inputText": "x"}),
        normalized_text="x",
        retry_count=0,
        max_retries=4,
    )


@pytest.mark.unit
@pytest.mark.parametrize("name", _TRANSIENT)
def test_the_embedding_ladder_retries_every_transient_transport_failure(name):
    error = _transient_failures()[name]
    metrics: Counter = Counter()
    client = _recording_client(metrics)
    invoke = MagicMock(side_effect=[error, {"body": _Body()}])
    client._client = SimpleNamespace(invoke_model=invoke)

    assert _embed(client) == [0.1, 0.2]
    assert invoke.call_count == 2
    assert metrics["BedrockEmbeddingTimeouts"] == 1
    assert metrics["BedrockEmbeddingUnexpectedErrors"] == 0


@pytest.mark.unit
def test_the_embedding_ladder_does_not_retry_a_certificate_failure():
    metrics: Counter = Counter()
    client = _recording_client(metrics)
    invoke = MagicMock(side_effect=[_real_certificate_failure(), {"body": _Body()}])
    client._client = SimpleNamespace(invoke_model=invoke)

    with pytest.raises(botocore.exceptions.SSLError):
        _embed(client)

    assert invoke.call_count == 1
    assert metrics["BedrockEmbeddingNonRetryableErrors"] == 1


@pytest.mark.unit
@pytest.mark.parametrize("name", _DETERMINISTIC)
def test_the_embedding_ladder_does_not_retry_a_deterministic_transport_failure(name):
    error = deterministic_transport_failures()[name]
    metrics: Counter = Counter()
    client = _recording_client(metrics)
    invoke = MagicMock(side_effect=[error, {"body": _Body()}])
    client._client = SimpleNamespace(invoke_model=invoke)

    with pytest.raises(type(error)):
        _embed(client)

    assert invoke.call_count == 1
    assert metrics["BedrockEmbeddingNonRetryableErrors"] == 1
    assert metrics["BedrockEmbeddingTimeouts"] == 0


@pytest.mark.unit
def test_an_exhausted_embedding_ladder_raises_the_failure_it_last_met():
    metrics: Counter = Counter()
    client = _recording_client(metrics)
    invoke = MagicMock(side_effect=[_real_tls_eof()] * 5)
    client._client = SimpleNamespace(invoke_model=invoke)

    with pytest.raises(botocore.exceptions.SSLError):
        _embed(client)

    assert invoke.call_count == 5
    assert metrics["BedrockEmbeddingMaxRetriesExceeded"] == 1


# --- the bedrock-mantle ladder -----------------------------------------------------


class _HttpResponse:
    """The ``.status_code`` / ``.text`` pair ``_sign_and_send`` returns."""

    status_code = 200
    text = json.dumps(
        {
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": "ok"}],
                }
            ],
            "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        }
    )


def _mantle(monkeypatch, outcomes):
    sent = MagicMock(side_effect=outcomes)
    monkeypatch.setattr(oar, "_sign_and_send", sent)
    metrics: Counter = Counter()
    client = _recording_client(metrics)
    return client, sent, metrics


def _call_mantle(client):
    return oar.invoke_responses_api(
        client=client,
        model_id="openai.gpt-5.4",
        system_prompt="sys",
        content=[{"text": "hi"}],
        max_tokens=100,
        max_retries=4,
        context="Extraction",
    )


@pytest.mark.unit
@pytest.mark.parametrize("name", _TRANSIENT)
def test_the_mantle_ladder_retries_every_transient_transport_failure(name, monkeypatch):
    error = _transient_failures()[name]
    client, sent, metrics = _mantle(monkeypatch, [error, _HttpResponse()])

    _call_mantle(client)

    assert sent.call_count == 2
    assert metrics["BedrockTimeouts"] == 1


@pytest.mark.unit
def test_the_mantle_ladder_does_not_retry_a_certificate_failure(monkeypatch):
    client, sent, metrics = _mantle(
        monkeypatch, [_real_certificate_failure(), _HttpResponse()]
    )

    with pytest.raises(RuntimeError) as caught:
        _call_mantle(client)

    assert sent.call_count == 1
    assert isinstance(caught.value.__cause__, botocore.exceptions.SSLError)
    assert metrics["BedrockNonRetryableErrors"] == 1


@pytest.mark.unit
@pytest.mark.parametrize("name", _DETERMINISTIC)
def test_the_mantle_ladder_does_not_retry_a_deterministic_transport_failure(
    name, monkeypatch
):
    error = deterministic_transport_failures()[name]
    client, sent, metrics = _mantle(monkeypatch, [error, _HttpResponse()])

    with pytest.raises(RuntimeError) as caught:
        _call_mantle(client)

    assert sent.call_count == 1
    assert caught.value.__cause__ is error
    assert metrics["BedrockNonRetryableErrors"] == 1
    assert metrics["BedrockTimeouts"] == 0


# --- the agentic (Strands) decorator -----------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("wrapped", [False, True], ids=["raw", "raised-from"])
@pytest.mark.parametrize("name", _TRANSIENT)
def test_the_agentic_decorator_retries_every_transient_transport_failure(
    name, wrapped, monkeypatch
):
    """Raw, and raised ``from`` the botocore error as Strands' ``EventLoopException``
    delivers it after a tool use (#1730)."""
    error = _transient_failures()[name]
    if wrapped:
        outer = RuntimeError("event loop failed")
        outer.__cause__ = error
        error = outer
    calls: list[int] = []

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(bedrock_utils, "asyncio", SimpleNamespace(sleep=no_sleep))

    @bedrock_utils.async_exponential_backoff_retry(max_retries=3, initial_delay=0.0)
    async def call():
        calls.append(1)
        if len(calls) == 1:
            raise error
        return "ok"

    assert asyncio.run(call()) == "ok"
    assert len(calls) == 2


@pytest.mark.unit
def test_the_agentic_decorator_does_not_retry_a_certificate_failure(monkeypatch):
    error = _real_certificate_failure()
    calls: list[int] = []

    @bedrock_utils.async_exponential_backoff_retry(max_retries=3, initial_delay=0.0)
    async def call():
        calls.append(1)
        raise error

    with pytest.raises(botocore.exceptions.SSLError):
        asyncio.run(call())
    assert len(calls) == 1


@pytest.mark.unit
@pytest.mark.parametrize("wrapped", [False, True], ids=["raw", "raised-from"])
@pytest.mark.parametrize("name", _DETERMINISTIC)
def test_the_agentic_decorator_does_not_retry_a_deterministic_transport_failure(
    name, wrapped, monkeypatch
):
    error = deterministic_transport_failures()[name]
    raised: BaseException = error
    if wrapped:
        raised = RuntimeError("event loop failed")
        raised.__cause__ = error
    calls: list[int] = []

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(bedrock_utils, "asyncio", SimpleNamespace(sleep=no_sleep))

    @bedrock_utils.async_exponential_backoff_retry(max_retries=3, initial_delay=0.0)
    async def call():
        calls.append(1)
        if len(calls) == 1:
            raise raised
        return "ok"

    with pytest.raises(type(raised)):
        asyncio.run(call())
    assert len(calls) == 1
