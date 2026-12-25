# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Which Document Analytics replies are searched for the result object.

``process_agent_query`` searches the whole reply for a result object only when
the agent that wrote it is told to reply with the result format alone: the
Analytics agent run alone. Another agent run alone (the Code Intelligence
agent, say) answers in prose, and a result-format example it quotes stays part
of its answer. So does the orchestrator, which writes a text answer as prose
and can relay such an example; it passes a table or chart through as the raw
JSON, which the default path parses. The model is replaced by a stand-in agent
returning a fixed reply.
"""

import json
from unittest.mock import MagicMock

import pytest

from ._lambda_loader import load_lambda

pytestmark = pytest.mark.unit

ANALYTICS = "Analytics-Agent"
CODE_INTELLIGENCE = "Code-Intelligence-Agent"

_TABLE = {
    "responseType": "table",
    "headers": [{"id": "documentId", "label": "Document ID", "sortable": True}],
    "rows": [{"data": {"documentId": "doc-001"}, "id": "doc-001"}],
}
_REPLY = (
    "Perfect! Let me extract just the JSON output:\n\n```json\n"
    + json.dumps(_TABLE)
    + "\n```"
)


@pytest.fixture(scope="module")
def processor():
    return load_lambda(
        "agent_processor_index_response_parsing",
        "src/lambda/agent_processor",
        patches={"boto3.resource": MagicMock()},
    )


class _Agent:
    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def __call__(self, _query):
        return _REPLY


@pytest.fixture
def run(processor, monkeypatch):
    monkeypatch.setattr(processor, "get_analytics_config", lambda: {})
    monkeypatch.setattr(processor, "_refuse_if_hook_only", lambda _ids: None)
    monkeypatch.setattr(
        processor.agent_factory,
        "list_available_agents",
        lambda: [
            {"agent_id": ANALYTICS, "opt_in": None},
            {"agent_id": CODE_INTELLIGENCE, "opt_in": "code_intelligence"},
        ],
    )
    monkeypatch.setattr(
        processor.agent_factory, "create_agent", lambda **_kwargs: _Agent()
    )
    monkeypatch.setattr(
        processor.agent_factory,
        "create_orchestrator_agent",
        lambda **_kwargs: _Agent(),
    )
    return lambda agent_ids: processor.process_agent_query("q", agent_ids)


def test_the_analytics_agent_alone_has_its_reply_searched(run):
    assert run([ANALYTICS]) == _TABLE


def test_the_orchestrator_keeps_its_prose_answer(run):
    assert run([ANALYTICS, CODE_INTELLIGENCE]) == {
        "responseType": "text",
        "content": _REPLY,
    }


def test_another_agent_alone_keeps_its_prose_answer(run):
    assert run([CODE_INTELLIGENCE]) == {"responseType": "text", "content": _REPLY}
