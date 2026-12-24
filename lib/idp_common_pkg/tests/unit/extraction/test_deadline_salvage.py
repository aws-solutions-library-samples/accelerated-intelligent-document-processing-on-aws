# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""#2875: a validated extraction survives the Lambda time limit.

When the deadline guard (#2544) stopped an Advanced extraction agent, the
extraction already committed to ``agent.state`` was thrown away and Step Functions
retried the step from nothing, which could repeat the same work and run out
again. The output-ceiling stop a few lines away already kept a validated
extraction (#1363). These tests pin the same behaviour for the time limit:

* a deadline stop with a valid extraction in state returns it, marked
  ``_time_limit_reached``, and without one still raises;
* no correction turn starts without enough time left to finish it;
* the marker survives the shard merge, skips the in-shard confidence pass and
  escalation, and becomes an ``extraction_time_limit_reached`` processing issue.

The first test runs the real ``Agent`` with only the boto3 client's
``converse_stream`` scripted, as ``test_agent_deadline.py`` does; time is not
mocked, the script moves the published deadline instead.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from typing import Any
from unittest.mock import MagicMock, patch

import boto3
import pytest
from pydantic import BaseModel

from idp_common.lambda_deadline import (
    DEADLINE_RESERVE_SECONDS,
    lambda_deadline_scope,
    set_lambda_deadline_epoch,
)

for _name in [
    k for k in list(sys.modules) if k == "strands" or k.startswith("strands.")
]:
    if isinstance(sys.modules[_name], MagicMock):
        del sys.modules[_name]

_agentic = pytest.importorskip(
    "idp_common.extraction.agentic_idp",
    reason="strands-agents not installed (a stub does not count)",
)

pytestmark = pytest.mark.unit

_USAGE = {
    "inputTokens": 1000,
    "outputTokens": 50,
    "totalTokens": 1050,
    "cacheReadInputTokens": 0,
    "cacheWriteInputTokens": 0,
}


@pytest.fixture(autouse=True)
def _deadline_scope():
    with lambda_deadline_scope():
        yield
        set_lambda_deadline_epoch(None)


class _Invoice(BaseModel):
    invoice_number: str
    total: float | None = None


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


class _ExtractThenRunAway:
    """Call 1 commits a valid extraction; call 2 generates until the deadline."""

    def __init__(self) -> None:
        self.calls = 0

    def _runaway(self):
        yield {"messageStart": {"role": "assistant"}}
        for index in range(5000):
            if index == 20:
                set_lambda_deadline_epoch(time.time() + DEADLINE_RESERVE_SECONDS / 2)
            yield {"contentBlockDelta": {"delta": {"text": "checking again "}}}
        yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "end_turn"}}

    def __call__(self, **_request: Any) -> dict[str, Any]:
        self.calls += 1
        if self.calls == 1:
            return {
                "stream": iter(
                    _tool_call(
                        1, "extraction_tool", {"extraction": {"invoice_number": "A-1"}}
                    )
                )
            }
        if self.calls == 2:
            return {"stream": self._runaway()}
        raise AssertionError("the agent made a model call after the deadline stop")


def _patch_client(monkeypatch, script: Any) -> None:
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


def test_a_deadline_stop_keeps_the_extraction_already_committed(monkeypatch):
    from idp_common.config.models import IDPConfig

    script = _ExtractThenRunAway()
    _patch_client(monkeypatch, script)
    set_lambda_deadline_epoch(time.time() + 600)

    result, response = asyncio.run(
        _agentic.structured_output_async(
            model_id="us.anthropic.claude-sonnet-4-6",
            data_format=_Invoice,
            prompt="Extract the invoice number.",
            config=IDPConfig(),
            context="Extraction",
            strands_throttle_retries=False,
        )
    )

    assert script.calls == 2
    assert result.invoice_number == "A-1"
    assert response["metering"]["_time_limit_reached"] is True
    # Not reported as an output-ceiling truncation: that is a different cause.
    assert "_output_truncated" not in response["metering"]
    # The call that completed is metered.
    usage = next(v for k, v in response["metering"].items() if "bedrock" in k)
    assert usage["outputTokens"] == _USAGE["outputTokens"]


class _State:
    def __init__(self, values: dict[str, Any]) -> None:
        self._values = dict(values)

    def get(self, key: str) -> Any:
        return self._values.get(key)

    def set(self, key: str, value: Any) -> None:
        self._values[key] = value


class _Agent:
    def __init__(self, state: dict[str, Any]) -> None:
        self.state = _State(state)
        self.event_loop_metrics = None
        self.messages: list[Any] = []


def _invoke(agent: _Agent, invoke: Any, **kwargs: Any):
    with patch.object(_agentic, "invoke_agent_with_retry", invoke):
        return asyncio.run(
            _agentic._invoke_agent_for_extraction(
                agent=agent,  # pyright: ignore[reportArgumentType]
                prompt_content=[],
                data_format=_Invoice,
                **kwargs,
            )
        )


def test_a_wrapped_deadline_stop_keeps_the_extraction_too():
    from idp_common.extraction.agent_deadline import AgentDeadlineExceeded

    async def _stopped(agent, input):  # noqa: ARG001
        raise RuntimeError("event loop wrapper") from AgentDeadlineExceeded("x")

    response, result = _invoke(
        _Agent({"current_extraction": {"invoice_number": "B-2"}}), _stopped
    )
    assert isinstance(response, _agentic.TimeLimitedAgentRun)
    assert result.invoice_number == "B-2"


def test_a_deadline_stop_with_nothing_valid_in_state_still_raises():
    from idp_common.extraction.agent_deadline import AgentDeadlineExceeded

    stop = AgentDeadlineExceeded("x")

    async def _stopped(agent, input):  # noqa: ARG001
        raise stop

    with pytest.raises(AgentDeadlineExceeded):
        _invoke(_Agent({"current_extraction": None}), _stopped)
    # An extraction the class model rejects is not kept either.
    with pytest.raises(AgentDeadlineExceeded):
        _invoke(_Agent({"current_extraction": {"total": 3.0}}), _stopped)


class _Done:
    metrics = None

    def __str__(self) -> str:
        return "done"


def _counting_invoke():
    calls: list[int] = []

    async def _invoke_once(agent, input):  # noqa: ARG001
        calls.append(1)
        return _Done()

    return calls, _invoke_once


def test_no_correction_turn_starts_without_enough_time_left():
    from idp_common.extraction.agent_deadline import FOLLOW_UP_TURN_MIN_SECONDS

    set_lambda_deadline_epoch(time.time() + FOLLOW_UP_TURN_MIN_SECONDS - 10)
    calls, invoke = _counting_invoke()
    response, result = _invoke(
        _Agent({"current_extraction": {"invoice_number": "C-3"}}),
        invoke,
        schema_validator=lambda _d: (False, "fix the total"),
    )
    assert len(calls) == 1
    assert isinstance(response, _agentic.TimeLimitedAgentRun)
    assert result.invoice_number == "C-3"


def test_a_correction_turn_starts_when_there_is_time():
    set_lambda_deadline_epoch(time.time() + 800)
    calls, invoke = _counting_invoke()
    response, result = _invoke(
        _Agent({"current_extraction": {"invoice_number": "D-4"}}),
        invoke,
        schema_validator=lambda _d: (False, "fix the total"),
    )
    assert len(calls) == 3  # the first turn and two correction turns
    assert not isinstance(response, _agentic.TimeLimitedAgentRun)
    assert result.invoice_number == "D-4"


def test_outside_lambda_correction_turns_are_unaffected():
    calls, invoke = _counting_invoke()
    _invoke(
        _Agent({"current_extraction": {"invoice_number": "E-5"}}),
        invoke,
        schema_validator=lambda _d: (False, "fix the total"),
    )
    assert len(calls) == 3


def test_the_marker_survives_the_shard_merge_as_a_logical_or():
    from idp_common.extraction.runtime import _accumulate_metering

    merged: dict[str, Any] = {}
    _accumulate_metering(merged, {"m": {"outputTokens": 1}})
    _accumulate_metering(
        merged, {"m": {"outputTokens": 2}, "_time_limit_reached": True}
    )
    _accumulate_metering(merged, {"_time_limit_reached": False})
    assert merged["_time_limit_reached"] is True
    assert merged["m"]["outputTokens"] == 3


def test_a_time_limited_shard_skips_its_confidence_pass():
    from idp_common.config.models import IDPConfig
    from idp_common.extraction.runtime import extract_one_shard

    assessed: list[int] = []

    async def _runner(**_kwargs):
        return _Invoice(invoice_number="F-6"), {
            "metering": {"_time_limit_reached": True}
        }

    async def _assess(**_kwargs):
        assessed.append(1)
        return {"assessment": {"invoice_number": {"confidence": 0.9}}}

    fields, response = asyncio.run(
        extract_one_shard(
            shard_index=0,
            total_shards=2,
            payload={"page_start": 0, "page_end": 2},  # pyright: ignore[reportArgumentType]
            model_id="us.anthropic.claude-sonnet-4-6",
            data_format=_Invoice,
            config=IDPConfig(),
            section_id="1",
            shard_runner=_runner,
            assess_runner=_assess,
        )
    )
    assert fields["invoice_number"] == "F-6"
    assert assessed == []
    assert "_shard_assessment" not in response


def _service():
    from idp_common.config.models import IDPConfig
    from idp_common.extraction.service import ExtractionService

    svc = ExtractionService(
        config=IDPConfig(
            **{
                "extraction": {
                    "mode": "advanced",
                    "validation": {"enabled": True, "fail_action": "escalate"},
                }
            }
        )
    )
    svc._reset_context()
    svc._class_schema = {
        "type": "object",
        "properties": {"invoice_number": {"type": "string", "pattern": "^Z"}},
    }
    return svc


def test_the_section_reports_the_time_limit():
    from idp_common.extraction.service import ExtractionService

    svc = _service()
    issues = svc._build_extraction_issues(
        extracted_fields={"invoice_number": "Z-1"},
        metadata={"time_limit_reached": True},
        section_id="1",
    )
    codes = [i.code for i in issues]
    assert ExtractionService.TIME_LIMIT_CODE in codes
    issue = next(i for i in issues if i.code == ExtractionService.TIME_LIMIT_CODE)
    assert issue.severity == "warning"

    clean = svc._build_extraction_issues(
        extracted_fields={"invoice_number": "Z-1"}, metadata={}, section_id="1"
    )
    assert ExtractionService.TIME_LIMIT_CODE not in [i.code for i in clean]


def test_escalation_is_skipped_after_the_time_limit():
    from idp_common.extraction.service import SectionInfo

    svc = _service()
    section = SectionInfo(
        class_label="Invoice",
        sorted_page_ids=["1"],
        page_indices=[0],
        output_bucket="b",
        output_key="k",
        output_uri="s3://b/k",
        start_page=1,
        end_page=1,
    )
    with patch.object(svc, "_escalate_failing_fields") as escalate:
        fields, _data, meta, _metering, _ok = svc._validate_and_maybe_escalate(
            extracted_fields={"invoice_number": "A-1"},
            structured_data=None,
            data_model=None,
            model_id="us.anthropic.claude-sonnet-4-6",
            message_prompt="",
            agentic_images=[],
            custom_instruction=None,
            section_info=section,
            parsing_succeeded=True,
            skip_escalation_reason="the Lambda time limit cut the extraction short",
        )
    escalate.assert_not_called()
    assert meta is not None
    assert meta["escalated"] is False
    assert meta["escalation_skipped"].startswith("the Lambda time limit")
    assert fields == {"invoice_number": "A-1"}


class _Scalars(BaseModel):
    invoice_number: str | None = None
    lines: list[dict] | None = None


def _collate_case(time_limited_marker: str):
    from idp_common.extraction.runtime import collate_shard_assessments

    assessed = (
        _Scalars(invoice_number="G-7", lines=[{"a": 1}]),
        {
            "metering": {},
            "_shard_assessment": {
                "assessment": {
                    "invoice_number": {"confidence": 0.9},
                    "lines": [{"a": {"confidence": 0.8}}],
                },
                "alerts": [],
                "page_start": 0,
                "page_end": 5,
            },
        },
    )
    # The time-limited shard holds only a scalar and no list rows, the case the
    # unassessed-rows guard does not see.
    salvaged = (
        _Scalars(invoice_number="G-7", lines=None),
        {"metering": {time_limited_marker: True}, "_shard_page_range": [5, 10]},
    )
    return collate_shard_assessments([assessed, salvaged], _Scalars)


@pytest.mark.parametrize(
    "marker", ["_time_limit_reached", "_time_limit_reached_earlier"]
)
def test_a_time_limited_shard_leaves_the_section_to_the_assessment_step(marker):
    """Collating the other shards would write explainability_info, and the
    Assessment step skips a section that has it, so the salvaged shard would never
    be scored. The collation is refused whatever the salvaged shard holds."""
    assert _collate_case(marker) is None


def test_a_section_with_no_time_limited_shard_still_collates():
    from idp_common.extraction.runtime import collate_shard_assessments

    one = (
        _Scalars(invoice_number="G-7", lines=None),
        {
            "metering": {},
            "_shard_assessment": {
                "assessment": {"invoice_number": {"confidence": 0.9}},
                "alerts": [],
                "page_start": 0,
                "page_end": 5,
            },
        },
    )
    two = (_Scalars(invoice_number=None, lines=None), {"metering": {}})
    assert collate_shard_assessments([one, two], _Scalars) is not None


class _Persisted:
    def __init__(self, record):
        self.record = record

    def load(self, *_args):
        return self.record

    def save(self, *_args):
        raise AssertionError("a cache hit saves nothing")


def test_a_resumed_invocation_no_longer_reads_as_time_limited():
    """A later invocation reusing a kept shard has its own budget: the marker that
    makes the in-process merge skip escalation is cleared, and the one that keeps
    the section reported and left to the Assessment step stays."""
    from idp_common.config.models import IDPConfig
    from idp_common.extraction.runtime import extract_one_shard

    record = {
        "extracted_fields": {"invoice_number": "H-8"},
        "metering": {"m": {"outputTokens": 3}, "_time_limit_reached": True},
    }
    _fields, response = asyncio.run(
        extract_one_shard(
            shard_index=0,
            total_shards=2,
            payload={"page_start": 0, "page_end": 2},  # pyright: ignore[reportArgumentType]
            model_id="us.anthropic.claude-sonnet-4-6",
            data_format=_Invoice,
            config=IDPConfig(),
            section_id="1",
            persistence=_Persisted(record),  # pyright: ignore[reportArgumentType]
        )
    )
    assert "_time_limit_reached" not in response["metering"]
    assert response["metering"]["_time_limit_reached_earlier"] is True
    assert response["metering"]["m"] == {"outputTokens": 3}
    # The persisted record itself is not changed.
    assert record["metering"]["_time_limit_reached"] is True


def test_a_resumed_assessment_only_run_is_not_time_limited():
    """The invocation died between the extraction checkpoint and the final save,
    so the retry re-runs only the in-shard assessment. It has a fresh budget: the
    assessment runs, and the marker becomes the 'earlier' one."""
    from idp_common.config.models import IDPConfig
    from idp_common.extraction.runtime import extract_one_shard

    record = {
        "extracted_fields": {"invoice_number": "J-9"},
        "metering": {"_time_limit_reached": True},
        "assessment_pending": True,
    }
    saved: list[dict] = []

    class _Store:
        def load(self, *_args):
            return record

        def save(self, *args):
            saved.append(args[-1])

    assessed: list[int] = []

    async def _assess(**_kwargs):
        assessed.append(1)
        return {"assessment": {"invoice_number": {"confidence": 0.9}}}

    _fields, response = asyncio.run(
        extract_one_shard(
            shard_index=0,
            total_shards=2,
            payload={"page_start": 0, "page_end": 2},  # pyright: ignore[reportArgumentType]
            model_id="us.anthropic.claude-sonnet-4-6",
            data_format=_Invoice,
            config=IDPConfig(),
            section_id="1",
            persistence=_Store(),  # pyright: ignore[reportArgumentType]
            assess_runner=_assess,
        )
    )
    assert assessed == [1]
    assert "_time_limit_reached" not in response["metering"]
    assert response["metering"]["_time_limit_reached_earlier"] is True


def test_a_resumed_shard_whose_assessment_ran_collates():
    """A later invocation re-ran the kept shard's assessment, so the section is
    scored by the shards and the assessment just paid for is used."""
    from idp_common.extraction.runtime import collate_shard_assessments

    def _assessed(page_start, marker):
        return (
            _Scalars(invoice_number="K-1", lines=[{"a": 1}]),
            {
                "metering": {marker: True} if marker else {},
                "_shard_assessment": {
                    "assessment": {
                        "invoice_number": {"confidence": 0.9},
                        "lines": [{"a": {"confidence": 0.8}}],
                    },
                    "alerts": [],
                    "page_start": page_start,
                    "page_end": page_start + 5,
                },
            },
        )

    results = [_assessed(0, None), _assessed(5, "_time_limit_reached_earlier")]
    assert collate_shard_assessments(results, _Scalars) is not None
