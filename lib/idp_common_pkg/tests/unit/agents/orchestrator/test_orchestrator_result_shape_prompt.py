# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The prompts describe a table and a chart in the shape they actually have.

The orchestrator hands a sub-agent's table or chart on unchanged, and the UI
renders it from `headers` and `rows`, or from a Chart.js `data` object holding
`datasets`. The orchestrator's prompt used to describe a chart as carrying a
`plotData` key and a table a `tableData` key, and the result format's schema
block named those two fields too, while its own examples used the real fields.
A model that followed the description would write an object the chat cannot
render and the server does not accept as a result.
"""

import json
import re
from unittest.mock import patch

import pytest

from idp_common.agents.common.config import load_result_format_description
from idp_common.agents.common.response_utils import is_valid_agent_response

pytestmark = pytest.mark.unit


def _orchestrator_prompt(monkeypatch) -> str:
    from idp_common.agents.factory import agent_factory
    from idp_common.agents.orchestrator import agent as orch

    captured = {}

    def fake_agent(**agent_kwargs):
        captured.update(agent_kwargs)
        return object()

    monkeypatch.setattr(agent_factory, "create_agent", lambda *a, **k: None)
    with (
        patch.object(orch, "tool", lambda f: f),
        patch.object(orch, "create_strands_bedrock_model", lambda **_: object()),
        patch.object(orch, "get_chat_companion_model_id", lambda: "model"),
        patch.object(orch.strands, "Agent", fake_agent),
    ):
        orch.create_orchestrator_agent(
            config={}, session=None, agent_ids=["Analytics-Agent"]
        )
    return captured["system_prompt"]


def test_the_orchestrator_prompt_names_no_plot_data_or_table_data_key(monkeypatch):
    prompt = _orchestrator_prompt(monkeypatch)
    assert '"plotData":' not in prompt
    assert '"tableData"' not in prompt


def test_the_orchestrator_prompt_describes_the_rendered_fields(monkeypatch):
    prompt = _orchestrator_prompt(monkeypatch)
    for field in ('"headers"', '"rows"', '"data"', '"datasets"', '"content"'):
        assert field in prompt, field


def _fenced_json(text):
    return [json.loads(body) for body in re.findall(r"```json\n(.*?)\n```", text, re.S)]


def test_every_result_format_example_is_a_valid_result():
    examples = _fenced_json(load_result_format_description())
    assert {e["responseType"] for e in examples} == {"text", "table", "plotData"}
    for example in examples:
        assert is_valid_agent_response(example), example["responseType"]


def test_the_schema_block_names_only_fields_the_examples_use():
    description = load_result_format_description()
    block = re.search(r"```schema\.graphql\n(.*?)\n```", description, re.S).group(1)
    schema_fields = set(re.findall(r"^\s+(\w+):", block, re.M))
    example_fields = set()
    for example in _fenced_json(description):
        example_fields.update(example)
    assert schema_fields == example_fields
