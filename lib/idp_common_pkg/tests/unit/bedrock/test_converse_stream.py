# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Streaming ``invoke_model``: what a ``ConverseStream`` call returns and retries.

The stream is not mocked as Python objects. A real ``bedrock-runtime`` client is
answered with AWS event-stream frames encoded here, so botocore's own parser turns
them into the events ``assemble_converse_stream`` reads and into the
``EventStreamError`` it raises for an error event mid-stream. A botocore upgrade
that changed either would then be measured here rather than assumed.

Why the call streams at all: ``converse`` is one HTTP response, so the client's
read timeout bounds the whole generation, and a long extraction timed out on every
one of nine attempts. A stream's read timeout bounds only the gap between events.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from botocore.exceptions import ClientError

from idp_common.bedrock.client import BedrockClient
from idp_common.bedrock.converse_stream import (
    assemble_converse_stream,
    normalize_stream_error,
)
from idp_common.lambda_deadline import set_lambda_deadline_epoch
from tests.unit._botocore_errors import Reply, _session, scripted_client
from tests.unit._event_stream import EVENT_STREAM_CONTENT_TYPE
from tests.unit._event_stream import event as _event
from tests.unit._event_stream import exception as _exception

_MODEL = "us.anthropic.claude-sonnet-5-5"


@pytest.fixture(autouse=True)
def _no_sleep_no_deadline(monkeypatch):
    from idp_common.bedrock import client as client_mod

    monkeypatch.setattr(client_mod, "_UNSTREAMABLE_SHAPES", set())
    set_lambda_deadline_epoch(None)
    monkeypatch.setattr(
        BedrockClient, "_backoff_within_invocation", lambda self, n: 0.0
    )
    yield
    set_lambda_deadline_epoch(None)


def _stream_reply(*frames: bytes) -> Reply:
    return Reply(
        200,
        b"".join(frames),
        (("content-type", EVENT_STREAM_CONTENT_TYPE),),
        label="ConverseStream 200",
    )


_TOOL_INPUT = {"employees": [{"id": "E1", "name": "Ada"}], "plan_year": "2026"}
_TOOL_INPUT_TEXT = json.dumps(_TOOL_INPUT)

#: A tool-use block whose input arrives in three pieces, then a text block,
#: then the stop and the metadata, as Bedrock sends them.
_OK_FRAMES = (
    _event("messageStart", {"role": "assistant"}),
    _event(
        "contentBlockStart",
        {
            "contentBlockIndex": 0,
            "start": {"toolUse": {"toolUseId": "tool-1", "name": "extract"}},
        },
    ),
    _event(
        "contentBlockDelta",
        {
            "contentBlockIndex": 0,
            "delta": {"toolUse": {"input": _TOOL_INPUT_TEXT[:10]}},
        },
    ),
    _event(
        "contentBlockDelta",
        {
            "contentBlockIndex": 0,
            "delta": {"toolUse": {"input": _TOOL_INPUT_TEXT[10:30]}},
        },
    ),
    _event(
        "contentBlockDelta",
        {
            "contentBlockIndex": 0,
            "delta": {"toolUse": {"input": _TOOL_INPUT_TEXT[30:]}},
        },
    ),
    _event("contentBlockStop", {"contentBlockIndex": 0}),
    _event("contentBlockDelta", {"contentBlockIndex": 1, "delta": {"text": "Done "}}),
    _event("contentBlockDelta", {"contentBlockIndex": 1, "delta": {"text": "here."}}),
    _event("contentBlockStop", {"contentBlockIndex": 1}),
    _event("messageStop", {"stopReason": "tool_use"}),
    _event(
        "metadata",
        {
            "usage": {
                "inputTokens": 120,
                "outputTokens": 45,
                "totalTokens": 165,
                "cacheReadInputTokens": 7,
            },
            "metrics": {"latencyMs": 900},
        },
    ),
)

_EXPECTED = {
    "output": {
        "message": {
            "role": "assistant",
            "content": [
                {
                    "toolUse": {
                        "toolUseId": "tool-1",
                        "name": "extract",
                        "input": _TOOL_INPUT,
                    }
                },
                {"text": "Done here."},
            ],
        }
    },
    "stopReason": "tool_use",
    "usage": {
        "inputTokens": 120,
        "outputTokens": 45,
        "totalTokens": 165,
        "cacheReadInputTokens": 7,
    },
    "metrics": {"latencyMs": 900},
}


def _bedrock_with(replies: list[Reply]) -> tuple[BedrockClient, list[Reply], list[str]]:
    """A ``BedrockClient`` whose runtime client is a real botocore client answering
    with ``replies``, and the URLs it sent to."""
    runtime, served = scripted_client(replies)
    urls: list[str] = []
    runtime.meta.events.register(
        "before-send", lambda request, **_: urls.append(request.url) and None
    )
    bedrock = BedrockClient(region="us-east-1", metrics_enabled=False)
    bedrock._client = runtime
    return bedrock, served, urls


def _invoke(bedrock: BedrockClient, **kwargs: Any) -> dict[str, Any]:
    return bedrock.invoke_model(
        model_id=_MODEL,
        system_prompt="Extract the fields.",
        content=[{"text": "document"}],
        max_tokens=1000,
        context="Extraction",
        **kwargs,
    )


# --- The assembled response -----------------------------------------------------


@pytest.mark.unit
def test_a_streamed_call_returns_what_converse_would_have():
    bedrock, served, urls = _bedrock_with([_stream_reply(*_OK_FRAMES)])

    result = _invoke(bedrock, stream=True)

    assert len(served) == 1
    assert urls[0].endswith("/converse-stream")
    response = result["response"]
    assert {k: response[k] for k in _EXPECTED} == _EXPECTED
    # Metered from the assembled usage, as for a ``converse`` response.
    assert any(
        isinstance(v, dict) and v.get("inputTokens") == 120
        for v in result["metering"].values()
    )


@pytest.mark.unit
def test_without_stream_the_call_is_still_converse():
    """Every other caller keeps the non-streaming call."""
    converse_ok = Reply(
        200,
        json.dumps(
            {
                "output": {
                    "message": {"role": "assistant", "content": [{"text": "ok"}]}
                },
                "stopReason": "end_turn",
                "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
                "metrics": {"latencyMs": 1},
            }
        ).encode(),
        (("content-type", "application/json"),),
        "200",
    )
    bedrock, _, urls = _bedrock_with([converse_ok])

    _invoke(bedrock)

    assert urls[0].endswith("/converse")


# --- Errors inside the stream -----------------------------------------------------


@pytest.mark.unit
def test_a_throttle_inside_the_stream_is_retried_like_one_at_request_time():
    throttled = _stream_reply(
        _event("messageStart", {"role": "assistant"}),
        _exception("throttlingException", "Too many tokens, please wait."),
    )
    bedrock, served, _ = _bedrock_with([throttled, _stream_reply(*_OK_FRAMES)])

    result = _invoke(bedrock, stream=True)

    assert len(served) == 2
    assert result["response"]["output"] == _EXPECTED["output"]


@pytest.mark.unit
def test_a_validation_error_inside_the_stream_is_not_retried():
    invalid = _stream_reply(_exception("validationException", "Bad input."))
    bedrock, served, _ = _bedrock_with([invalid])

    with pytest.raises(ClientError) as raised:
        _invoke(bedrock, stream=True)

    assert len(served) == 1
    assert raised.value.response["Error"]["Code"] == "ValidationException"


@pytest.mark.unit
def test_every_stream_error_event_is_renamed_to_its_converse_spelling():
    """Derived from the service model, so a new error event is covered when botocore
    adds it: each one botocore raises gets an upper-case code, and the message (which
    the tool-use-sequence classifier reads) is kept."""
    model = _session().get_service_model("bedrock-runtime")
    members = model.operation_model("ConverseStream").output_shape.members["stream"]
    exceptions = [n for n, s in members.members.items() if s.metadata.get("exception")]
    assert exceptions, "the service model declares no stream error events"

    for name in exceptions:
        runtime, _ = scripted_client([_stream_reply(_exception(name, f"{name} text"))])
        with pytest.raises(ClientError) as raised:
            events = runtime.converse_stream(
                modelId=_MODEL, messages=[{"role": "user", "content": [{"text": "x"}]}]
            )["stream"]
            list(events)
        normalized = normalize_stream_error(raised.value)
        code = normalized.response["Error"]["Code"]
        assert code == name[0].upper() + name[1:]
        assert f"{name} text" in str(normalized)


@pytest.mark.unit
def test_every_stream_event_type_is_one_the_assembler_reads():
    """The non-error events in the service model are exactly the six the assembler
    reads, or deliberately ignores (``contentBlockStop``); a new one would be
    silently dropped without this."""
    model = _session().get_service_model("bedrock-runtime")
    members = model.operation_model("ConverseStream").output_shape.members["stream"]
    events = {n for n, s in members.members.items() if not s.metadata.get("exception")}
    assert events == {
        "messageStart",
        "contentBlockStart",
        "contentBlockDelta",
        "contentBlockStop",
        "messageStop",
        "metadata",
    }


# --- The assembler on shapes the scripted stream does not send -------------------


@pytest.mark.unit
def test_reasoning_blocks_keep_their_text_and_signature():
    response = assemble_converse_stream(
        [
            {"messageStart": {"role": "assistant"}},
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 0,
                    "delta": {"reasoningContent": {"text": "think "}},
                }
            },
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 0,
                    "delta": {"reasoningContent": {"text": "more"}},
                }
            },
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 0,
                    "delta": {"reasoningContent": {"signature": "sig"}},
                }
            },
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 1,
                    "delta": {"reasoningContent": {"redactedContent": b"\x00\x01"}},
                }
            },
            {"contentBlockDelta": {"contentBlockIndex": 2, "delta": {"text": "{}"}}},
            {
                "messageStop": {
                    "stopReason": "end_turn",
                    "additionalModelResponseFields": {"x": 1},
                }
            },
        ]
    )

    assert response["output"]["message"]["content"] == [
        {
            "reasoningContent": {
                "reasoningText": {"text": "think more", "signature": "sig"}
            }
        },
        {"reasoningContent": {"redactedContent": b"\x00\x01"}},
        {"text": "{}"},
    ]
    assert response["additionalModelResponseFields"] == {"x": 1}


@pytest.mark.unit
def test_a_tool_use_with_no_input_is_an_empty_object():
    response = assemble_converse_stream(
        [
            {
                "contentBlockStart": {
                    "contentBlockIndex": 0,
                    "start": {"toolUse": {"toolUseId": "t", "name": "n"}},
                }
            },
            {"contentBlockStop": {"contentBlockIndex": 0}},
            {"messageStop": {"stopReason": "tool_use"}},
        ]
    )

    assert response["output"]["message"]["content"] == [
        {"toolUse": {"toolUseId": "t", "name": "n", "input": {}}}
    ]


@pytest.mark.unit
def test_a_code_already_in_converse_spelling_is_left_alone():
    error = ClientError(
        {"Error": {"Code": "ThrottlingException", "Message": "m"}}, "ConverseStream"
    )
    assert normalize_stream_error(error) is error


# --- Bounds the read timeout does not provide in a stream -------------------------


@pytest.mark.unit
def test_a_call_that_would_start_inside_the_deadline_reserve_is_not_sent(monkeypatch):
    from idp_common.bedrock import converse_stream as cs
    from idp_common.utils.transient_errors import is_transient_error

    monkeypatch.setattr(cs.lambda_deadline, "remaining_invocation_seconds", lambda: 5.0)
    bedrock, served, _ = _bedrock_with([_stream_reply(*_OK_FRAMES)])

    with pytest.raises(cs.StreamDeadlineExceeded) as raised:
        _invoke(bedrock, stream=True)

    assert served == []
    assert is_transient_error(raised.value)


@pytest.mark.unit
def test_a_stream_still_arriving_at_the_deadline_is_stopped_and_retried_later(
    monkeypatch,
):
    """In a stream the read timeout bounds only the gap between events, so a
    generation that keeps arriving would otherwise run until the Lambda is killed,
    which is not retried. It is stopped inside the reserve with a transient error,
    once, without another in-call attempt."""
    from idp_common.bedrock import converse_stream as cs
    from idp_common.utils.transient_errors import is_transient_error

    readings = iter([600.0, 600.0, 600.0, 10.0])
    monkeypatch.setattr(
        cs.lambda_deadline, "remaining_invocation_seconds", lambda: next(readings, 10.0)
    )
    closed = []
    monkeypatch.setattr(cs, "close_stream", lambda events: closed.append(events))
    monkeypatch.setattr(
        "idp_common.bedrock.client.close_stream", lambda events: closed.append(events)
    )
    bedrock, served, _ = _bedrock_with([_stream_reply(*_OK_FRAMES)])

    with pytest.raises(cs.StreamDeadlineExceeded) as raised:
        _invoke(bedrock, stream=True)

    assert len(served) == 1
    assert len(closed) == 1
    assert is_transient_error(raised.value)


@pytest.mark.unit
def test_a_stream_that_ends_without_message_stop_is_an_incomplete_reply():
    from idp_common.bedrock import converse_stream as cs
    from idp_common.utils.transient_errors import is_transient_error

    cut = _stream_reply(
        _event("messageStart", {"role": "assistant"}),
        _event("contentBlockDelta", {"contentBlockIndex": 0, "delta": {"text": "{"}}),
    )
    bedrock, served, _ = _bedrock_with([cut])

    with pytest.raises(cs.StreamIncomplete) as raised:
        _invoke(bedrock, stream=True)

    assert len(served) == 1
    assert is_transient_error(raised.value)


@pytest.mark.unit
def test_a_tool_use_cut_short_returns_its_fragment_as_text():
    """``max_tokens`` inside a tool use leaves a JSON fragment; returned as text,
    it reaches the truncation handling a cut-short text reply does."""
    response = assemble_converse_stream(
        [
            {
                "contentBlockStart": {
                    "contentBlockIndex": 0,
                    "start": {"toolUse": {"toolUseId": "t", "name": "n"}},
                }
            },
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 0,
                    "delta": {"toolUse": {"input": '{"rows": [{"a": 1}, {"a"'}},
                }
            },
            {"messageStop": {"stopReason": "max_tokens"}},
        ]
    )

    assert response["stopReason"] == "max_tokens"
    assert response["output"]["message"]["content"] == [
        {"text": '{"rows": [{"a": 1}, {"a"'}
    ]


@pytest.mark.unit
def test_the_installed_botocore_accepts_output_config_on_both_operations():
    """The fact the streamed structured-output path depends on, read from the
    service model this checkout runs against."""
    model = _session().get_service_model("bedrock-runtime")
    for operation in ("Converse", "ConverseStream"):
        members = model.operation_model(operation).input_shape.members
        assert "outputConfig" in members, operation


@pytest.mark.unit
def test_a_structured_output_call_is_unstreamed_where_converse_stream_lacks_it(
    monkeypatch,
):
    """A botocore that takes ``outputConfig`` on Converse but not on
    ConverseStream keeps structured outputs, sent without streaming, rather than
    losing them for every caller."""
    from idp_common.bedrock import client as client_mod

    real = client_mod._botocore_operation_accepts
    monkeypatch.setattr(
        client_mod,
        "_botocore_operation_accepts",
        lambda op, member: False if op == "ConverseStream" else real(op, member),
    )
    monkeypatch.setattr(client_mod, "_OUTPUT_CONFIG_IN_BOTOCORE", None)
    converse_ok = Reply(
        200,
        json.dumps(
            {
                "output": {
                    "message": {"role": "assistant", "content": [{"text": "{}"}]}
                },
                "stopReason": "end_turn",
                "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
                "metrics": {"latencyMs": 1},
            }
        ).encode(),
        (("content-type", "application/json"),),
        "200",
    )
    bedrock, _, urls = _bedrock_with([converse_ok])
    output_config = {
        "textFormat": {
            "type": "json_schema",
            "structure": {"jsonSchema": {"name": "x", "schema": '{"type": "object"}'}},
        }
    }

    _invoke(bedrock, stream=True, output_config=output_config)

    assert client_mod._botocore_supports_output_config() is True
    assert urls[0].endswith("/converse")


def _converse_ok_reply():
    return Reply(
        200,
        json.dumps(
            {
                "output": {
                    "message": {"role": "assistant", "content": [{"text": "ok"}]}
                },
                "stopReason": "end_turn",
                "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
                "metrics": {"latencyMs": 1},
            }
        ).encode(),
        (("content-type", "application/json"),),
        "200",
    )


@pytest.mark.unit
def test_a_model_bedrock_does_not_stream_is_sent_once_unstreamed():
    from tests.unit._botocore_errors import named_reply

    refused = named_reply(
        "ValidationException", message="This model doesn't support streaming."
    )
    bedrock, served, urls = _bedrock_with([refused, _converse_ok_reply()])

    result = _invoke(bedrock, stream=True)

    assert len(served) == 2
    assert urls[0].endswith("/converse-stream") and urls[1].endswith("/converse")
    assert result["response"]["output"]["message"]["content"] == [{"text": "ok"}]


@pytest.mark.unit
def test_any_other_validation_error_from_the_stream_is_not_retried_unstreamed():
    from tests.unit._botocore_errors import named_reply

    bedrock, served, _ = _bedrock_with(
        [named_reply("ValidationException", message="Input is too long.")]
    )

    with pytest.raises(ClientError):
        _invoke(bedrock, stream=True)

    assert len(served) == 1


@pytest.mark.unit
def test_a_deadline_stop_is_not_counted_as_an_unexpected_error(monkeypatch):
    from idp_common.bedrock import converse_stream as cs

    monkeypatch.setattr(cs.lambda_deadline, "remaining_invocation_seconds", lambda: 5.0)
    bedrock, _, _ = _bedrock_with([_stream_reply(*_OK_FRAMES)])
    metrics = []
    monkeypatch.setattr(
        bedrock, "_put_metric", lambda name, *a, **k: metrics.append(name)
    )

    with pytest.raises(cs.StreamDeadlineExceeded):
        _invoke(bedrock, stream=True)

    assert "BedrockUnexpectedErrors" not in metrics
    assert "BedrockRequestsFailed" in metrics
    assert "BedrockRetryAbandonedOutOfTime" in metrics


@pytest.mark.unit
def test_the_unstreamed_fallback_is_sent_after_the_refusal_is_released(monkeypatch):
    """#1678: the streamed attempt's request stays reachable from its exception, so
    the second call must not be made from inside that handler."""
    import sys

    from tests.unit._botocore_errors import named_reply

    refused = named_reply(
        "ValidationException", message="This model doesn't support streaming."
    )
    bedrock, _, _ = _bedrock_with([refused, _converse_ok_reply()])
    handling = []
    real_converse = bedrock._client.converse

    def converse(**kwargs):
        handling.append(sys.exc_info()[1])
        return real_converse(**kwargs)

    monkeypatch.setattr(bedrock._client, "converse", converse)

    _invoke(bedrock, stream=True)

    assert handling == [None]


@pytest.mark.unit
def test_a_model_refused_once_is_not_offered_a_stream_again():
    from tests.unit._botocore_errors import named_reply

    refused = named_reply(
        "ValidationException", message="This model doesn't support streaming."
    )
    bedrock, served, urls = _bedrock_with(
        [refused, _converse_ok_reply(), _converse_ok_reply()]
    )

    _invoke(bedrock, stream=True)
    _invoke(bedrock, stream=True)

    assert len(served) == 3
    assert [u.rsplit("/", 1)[1] for u in urls] == [
        "converse-stream",
        "converse",
        "converse",
    ]


@pytest.mark.unit
def test_a_validation_error_that_only_mentions_a_stream_is_not_sent_again():
    from tests.unit._botocore_errors import named_reply

    bedrock, served, _ = _bedrock_with(
        [
            named_reply(
                "ValidationException", message="Malformed stream of bytes in image."
            )
        ]
    )

    with pytest.raises(ClientError):
        _invoke(bedrock, stream=True)

    assert len(served) == 1


@pytest.mark.unit
def test_the_fallback_leaves_the_callers_own_exception_intact():
    """Extraction calls in from inside its schema-rejection handler; releasing the
    refused streamed attempt must stop at that exception (#1678's ``stop_at``)."""
    from tests.unit._botocore_errors import named_reply

    refused = named_reply(
        "ValidationException", message="This model doesn't support streaming."
    )
    bedrock, _, _ = _bedrock_with([refused, _converse_ok_reply()])

    try:
        raise RuntimeError("the caller's own failure")
    except RuntimeError as owned:
        _invoke(bedrock, stream=True)
        assert owned.__traceback__ is not None


@pytest.mark.unit
def test_a_refusal_for_one_request_shape_does_not_unstream_another():
    """Bedrock can refuse a feature combination rather than the model: a refused
    structured-output request leaves a plain request for the same model streamed."""
    from tests.unit._botocore_errors import named_reply

    refused = named_reply(
        "ValidationException", message="Streaming is not supported with this option."
    )
    bedrock, _, urls = _bedrock_with(
        [refused, _converse_ok_reply(), _stream_reply(*_OK_FRAMES)]
    )
    output_config = {
        "textFormat": {
            "type": "json_schema",
            "structure": {"jsonSchema": {"name": "x", "schema": '{"type": "object"}'}},
        }
    }

    _invoke(bedrock, stream=True, output_config=output_config)
    _invoke(bedrock, stream=True)

    assert [u.rsplit("/", 1)[1] for u in urls] == [
        "converse-stream",
        "converse",
        "converse-stream",
    ]
