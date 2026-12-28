# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Agent Chat's final reply says whether it holds a result-format result.

The final reply is the orchestrator's, so it reaches the chat client with no agent
id. The server searches a reply for the result object only when it comes from an
agent told to reply in the result format (``RESULT_FORMAT_AGENT_IDS``), and the
orchestrator's sub-agent tool yields ``RESULT_FORMAT_EVENT`` when such an agent
returned one. The processor records that as ``resultFormat``: on the final
streamed message and on the stored reply, which the polling path and a reloaded
session read. The client searches the reply only when it is true, so a Code
Intelligence answer quoting the format's example table stays text.

Run against both copies of the processor, with the real ``stream_agent_response``
driven by a scripted orchestrator. The world (moto tables, stubbed idp_common, a
recording factory) is the one in ``test_processor_session_owner.py``.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("idp_common.chat_session_owner")

from test_processor_session_owner import (  # noqa: E402,F401
    A,
    _event,
    _stored,
    world,
)

pytestmark = pytest.mark.unit

# tests -> chat_stream_processor -> lambda -> src -> the repository root
_REPO = str(Path(__file__).resolve().parents[4])
_RESPONSE_UTILS = os.path.join(
    _REPO,
    "lib",
    "idp_common_pkg",
    "idp_common",
    "agents",
    "common",
    "response_utils.py",
)

TABLE = {
    "responseType": "table",
    "headers": [{"id": "col1", "label": "Column 1", "sortable": True}],
    "rows": [{"id": "row1", "data": {"col1": "value1"}}],
}
QUOTING_REPLY = (
    "The Analytics agent answers with a table like this:\n\n```json\n"
    + json.dumps(TABLE)
    + "\n```"
)


def _response_utils():
    """``response_utils`` loaded by path: its imports are the standard library."""
    spec = importlib.util.spec_from_file_location(
        "_response_utils_for_flag", _RESPONSE_UTILS
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


class _Orchestrator:
    """Streams one sub-agent result (optionally marked) and then `reply`."""

    def __init__(self, reply, marked):
        self._reply = reply
        self._marked = marked

    def stream_async(self, _prompt):
        async def _generate():
            yield {"current_tool_use": {"name": "agent_tool", "toolUseId": "t-1"}}
            if self._marked:
                yield {
                    "tool_stream_event": {
                        "data": {
                            _response_utils().RESULT_FORMAT_EVENT: True,
                            "agent_id": "Analytics-Agent",
                            "responseType": "table",
                        }
                    }
                }
            yield {"data": self._reply}
            yield {"result": {"stop_reason": "end_turn"}}

        return _generate()

    def close(self):
        return None


@pytest.fixture
def turn(world, monkeypatch):  # noqa: F811
    """Runs one real turn, returning the final streamed message and the stored reply."""
    # ``world`` replaces stream_agent_response; a second copy of the same module,
    # loaded under the same stubs and tables, keeps the real one.
    path = world.processor.__file__
    name = f"{world.processor.__name__}_real_stream"
    spec = importlib.util.spec_from_file_location(name, path)
    processor = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, processor)
    spec.loader.exec_module(processor)  # type: ignore[union-attr]

    def run(reply, marked):
        events = []
        world.factory.create_conversational_orchestrator = lambda **_k: _Orchestrator(
            reply, marked
        )
        processor.set_sink(lambda **kwargs: events.append(kwargs))
        try:
            assert processor.handler(_event(A, "s-a"), None)["statusCode"] == 200
        finally:
            processor.set_sink(None)
        (final,) = [e for e in events if e["method"] == "assistant_final_response"]
        (stored,) = [m for m in _stored(world, "s-a") if m["role"] == "assistant"]
        return final, stored

    return run


def test_an_analytics_table_is_marked_on_both_paths(turn):
    final, stored = turn(json.dumps(TABLE), marked=True)
    assert final["result_format"] is True
    assert stored["resultFormat"] is True


def test_a_reply_quoting_the_example_without_a_result_is_marked_false(turn):
    final, stored = turn(QUOTING_REPLY, marked=False)
    assert final["result_format"] is False
    assert stored["resultFormat"] is False
    assert stored["content"] == QUOTING_REPLY


def test_the_processor_reads_the_event_the_orchestrator_yields(world):  # noqa: F811
    # The processor spells the key out because the suites that load it stub
    # idp_common; this is what keeps the two in step.
    assert world.processor._RESULT_FORMAT_EVENT == _response_utils().RESULT_FORMAT_EVENT
