# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A sub-agent's table or chart reaches Agent Chat as structured data.

The orchestrator's sub-agent tool yields ``structured_data_detected`` when a
sub-agent's result is a table or a chart, which is what makes Agent Chat render
it, and hands the result JSON to the orchestrator as the tool's last yield. A
reply with a sentence before the JSON, as the Analytics Agent sometimes writes,
must be recognised too. The harness is the one in
``test_orchestrator_session_gate.py``: the model, ``strands.Agent`` and ``@tool``
are replaced, so each tool is the plain async generator the orchestrator calls.
"""

import asyncio
import json
from contextlib import contextmanager
from unittest.mock import patch

import pytest

_TABLE = {
    "responseType": "table",
    "headers": [{"id": "n", "label": "Nombre", "sortable": True}],
    "rows": [{"id": "row-0", "data": {"n": 750}}],
}


class _SubAgent:
    def __init__(self, events):
        self._events = events

    async def stream_async(self, _query):
        for event in self._events:
            yield event


def _events(monkeypatch, reply, agent_id="Analytics-Agent"):
    from idp_common.agents.factory import agent_factory
    from idp_common.agents.orchestrator import agent as orch

    @contextmanager
    def create_agent(agent_id, **_kwargs):
        yield _SubAgent([{"result": reply}])

    captured = {}

    def fake_agent(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(agent_factory, "create_agent", create_agent)
    with (
        patch.object(orch, "tool", lambda f: f),
        patch.object(orch, "create_strands_bedrock_model", lambda **_: object()),
        patch.object(orch, "get_chat_companion_model_id", lambda: "model"),
        patch.object(orch.strands, "Agent", fake_agent),
    ):
        orch.create_orchestrator_agent(config={}, session=None, agent_ids=[agent_id])
    tool = captured["tools"][0]

    async def run():
        return [value async for value in tool("q")]

    return asyncio.run(run())


@pytest.mark.unit
@pytest.mark.parametrize(
    "reply",
    [
        "Perfect! Let me extract just the JSON output:\n\n```json\n"
        + json.dumps(_TABLE, indent=2)
        + "\n```",
        "Perfect! Let me extract just the JSON output: " + json.dumps(_TABLE),
        "```json\n" + json.dumps(_TABLE) + "\n```",
        json.dumps(_TABLE),
    ],
)
def test_a_table_is_detected_wherever_it_is_in_the_reply(monkeypatch, reply):
    events = _events(monkeypatch, reply)

    assert {"structured_data_detected": True, "responseType": "table"} in events
    assert json.loads(events[-1]) == _TABLE


@pytest.mark.unit
def test_a_prose_reply_is_handed_on_unchanged(monkeypatch):
    reply = "There were 750 invoices processed."
    events = _events(monkeypatch, reply)

    assert not any(
        isinstance(e, dict) and "structured_data_detected" in e for e in events
    )
    assert events[-1] == reply


@pytest.mark.unit
def test_a_prose_reply_with_a_code_block_is_handed_on_whole(monkeypatch):
    # The fence pattern matches every fence, and the code block alone used to be
    # handed on, without the prose around it.
    reply = (
        "The handler retries three times:\n\n```python\nfor i in range(3):\n"
        "    call()\n```\n\nSo a fourth failure is final."
    )
    assert _events(monkeypatch, reply)[-1] == reply


@pytest.mark.unit
def test_fenced_json_outside_the_result_format_is_handed_on_as_json(monkeypatch):
    # Not a valid result, so Agent Chat will show it as text: no placeholder.
    reply = '```json\n{"responseType": "table", "tableData": "rows"}\n```'
    events = _events(monkeypatch, reply)

    assert events[-1] == '{"responseType": "table", "tableData": "rows"}'
    assert not any(
        isinstance(e, dict) and "structured_data_detected" in e for e in events
    )


@pytest.mark.unit
def test_a_format_example_quoted_by_code_intelligence_stays_its_answer(monkeypatch):
    # That agent is never told the result format, so an example it quotes while
    # explaining this repository is part of its answer, not a result.
    reply = (
        "The Analytics agent returns a table like this:\n\n```json\n"
        + json.dumps(_TABLE)
        + "\n```\n\nThe UI renders `headers` as columns."
    )
    events = _events(monkeypatch, reply, agent_id="Code-Intelligence-Agent")

    assert events[-1] == reply
    assert not any(
        isinstance(e, dict) and "structured_data_detected" in e for e in events
    )


@pytest.mark.unit
def test_a_bare_json_reply_from_another_agent_is_handed_on_without_a_placeholder(
    monkeypatch,
):
    # Handed on as its JSON, as before, but Agent Chat renders it as text (no
    # result-format mark), so it is not announced as a table either.
    reply = "```json\n" + json.dumps(_TABLE) + "\n```"
    events = _events(monkeypatch, reply, agent_id="Code-Intelligence-Agent")

    assert json.loads(events[-1]) == _TABLE
    assert not any(
        isinstance(e, dict) and "structured_data_detected" in e for e in events
    )


def _result_format_events(events):
    from idp_common.agents.common.response_utils import RESULT_FORMAT_EVENT

    return [e for e in events if isinstance(e, dict) and e.get(RESULT_FORMAT_EVENT)]


@pytest.mark.unit
def test_an_analytics_result_marks_the_turn_for_agent_chat(monkeypatch):
    # Agent Chat searches the final reply for a result object only in a turn the
    # processor saw this event in, because the final reply is the orchestrator's.
    reply = "Here it is: " + json.dumps(_TABLE)
    (event,) = _result_format_events(_events(monkeypatch, reply))
    assert event["agent_id"] == "Analytics-Agent"
    assert event["responseType"] == "table"


@pytest.mark.unit
@pytest.mark.parametrize(
    "reply, agent_id",
    [
        # Code Intelligence quoting the format's example while explaining it.
        (
            "The Analytics agent returns a table like this:\n\n```json\n"
            + json.dumps(_TABLE)
            + "\n```",
            "Code-Intelligence-Agent",
        ),
        # A bare JSON reply from an agent never told the format.
        ("```json\n" + json.dumps(_TABLE) + "\n```", "Code-Intelligence-Agent"),
        # The Analytics agent answering in prose, with no result object.
        ("There were 750 invoices processed.", "Analytics-Agent"),
    ],
)
def test_a_turn_with_no_result_format_result_is_not_marked(
    monkeypatch, reply, agent_id
):
    assert _result_format_events(_events(monkeypatch, reply, agent_id=agent_id)) == []
