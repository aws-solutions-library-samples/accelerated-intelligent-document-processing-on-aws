# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Finding the result object in an agent's reply.

The agents are told to reply with the result JSON alone. Measured live, the
Analytics Agent sometimes writes a sentence first ("Perfect! Let me extract just
the JSON output:"), and the reply was then shown on the Document Analytics page
as raw text, because the parser only looked for JSON when the reply started with
``{`` or a code fence. ``data/analytics_reply_prose_before_fence_fr.txt`` is one
such reply, recorded from a French (Canada) run; the English one below is the
same shape, cut down to two rows.
"""

import inspect
import json
from pathlib import Path

import pytest

from idp_common.agents.common import response_utils

pytestmark = pytest.mark.unit

_DATA = Path(__file__).parent / "data"

_TABLE = {
    "responseType": "table",
    "headers": [
        {"id": "document_class", "label": "Document Class", "sortable": True},
        {"id": "total_runs", "label": "Total Runs", "sortable": True},
    ],
    "rows": [
        {"id": "row-0", "data": {"document_class": "Invoice", "total_runs": 750}},
        {"id": "row-1", "data": {"document_class": "BANK_CHECK", "total_runs": 608}},
    ],
}
_TABLE_JSON = json.dumps(_TABLE, indent=2)

# The English reply, as recorded apart from the rows.
_EN_PROSE_BEFORE_FENCE = (
    "Perfect! Let me extract just the JSON output:\n\n```json\n" + _TABLE_JSON + "\n```"
)

# Recorded: a plot whose JSON is missing its final closing brace. No object in
# it is a valid result, though the reply holds several objects that decode.
_MALFORMED_PLOT = (
    '```json\n{"responseType": "plotData", "data": {"datasets": [{"data": [0.17, '
    '0.25], "label": "Daily Cost (USD)"}], "labels": ["2026-12-14", "2026-12-15"]}, '
    '"options": {"scales": {"y": {"beginAtZero": true}}, "title": {"display": true, '
    '"text": "Total Processing Cost per Day"}}, "type": "bar"\n```'
)


class _Result:
    """Stands in for a Strands ``AgentResult``, whose ``str`` is the reply."""

    def __init__(self, text):
        self._text = text

    def __str__(self):
        return self._text


def _parse_anywhere(text):
    """Parse a reply from an agent that is told the result format."""
    return response_utils.parse_agent_response(_Result(text), find_result_anywhere=True)


def test_the_recorded_french_reply_with_a_sentence_before_the_fence_is_a_table():
    reply = (_DATA / "analytics_reply_prose_before_fence_fr.txt").read_text("utf-8")
    assert reply.startswith("Perfect! Let me extract")

    result = _parse_anywhere((reply))

    assert result["responseType"] == "table"
    assert [h["label"] for h in result["headers"]] == [
        "Statut du document",
        "Nombre de documents",
    ]
    assert len(result["rows"]) == 115
    assert result["rows"][0]["data"] == {
        "document_status": "Invoice",
        "document_count": 750,
    }


def test_the_english_reply_with_a_sentence_before_the_fence_is_a_table():
    assert _parse_anywhere((_EN_PROSE_BEFORE_FENCE)) == _TABLE


def test_an_unfenced_object_after_a_sentence_is_found():
    reply = "Perfect! Let me extract just the JSON output: " + _TABLE_JSON
    assert _parse_anywhere((reply)) == _TABLE


def test_prose_after_the_object_is_ignored():
    reply = _TABLE_JSON + "\n\nThe table lists every document class."
    assert _parse_anywhere((reply)) == _TABLE


def test_a_text_result_after_a_sentence_is_its_content_alone():
    reply = 'Here it is: {"responseType": "text", "content": "There are 5 documents."}'
    assert _parse_anywhere((reply)) == {
        "responseType": "text",
        "content": "There are 5 documents.",
    }


def test_the_last_valid_object_is_chosen_and_invalid_ones_are_skipped():
    draft = {"responseType": "text", "content": "draft"}
    reply = (
        "First attempt: "
        + json.dumps(draft)
        + "\nA query row {not json} and an event "
        + json.dumps({"responseType": "table", "headers": "wrong"})
        + "\nFinal:\n```json\n"
        + _TABLE_JSON
        + "\n```\nAn unrelated object: "
        + json.dumps({"requestId": "abc"})
    )
    assert response_utils.find_agent_response_json(reply) == _TABLE


def test_a_table_inside_table_data_is_valid():
    candidate = {
        "responseType": "table",
        "tableData": {k: _TABLE[k] for k in ("headers", "rows")},
    }
    assert response_utils.is_valid_agent_response(candidate)


@pytest.mark.parametrize(
    "candidate",
    [
        {"responseType": "text"},
        {"responseType": "text", "content": 5},
        {"responseType": "table", "headers": [], "rows": "x"},
        {"responseType": "table", "headers": ["a"], "rows": []},
        {"responseType": "plotData", "data": []},
        {"responseType": "plotData", "data": {"labels": []}},
        {"responseType": "markdown", "content": "x"},
        {"content": "x"},
        ["responseType", "text"],
    ],
)
def test_objects_outside_the_result_format_are_not_valid(candidate):
    assert not response_utils.is_valid_agent_response(candidate)


def test_markdown_prose_quoting_a_log_event_stays_the_whole_text():
    # The Error Analyzer's answers are Markdown and may quote a log event.
    reply = (
        "## Root cause\n\nThe Lambda logged "
        '`{"level": "ERROR", "message": "TaskTimedOut"}` three times.'
    )
    assert _parse_anywhere((reply)) == {
        "responseType": "text",
        "content": reply,
    }


def test_a_reply_with_no_valid_object_keeps_the_text_fallback():
    assert _parse_anywhere((_MALFORMED_PLOT)) == {
        "responseType": "text",
        "content": _MALFORMED_PLOT,
    }


def test_a_json_reply_outside_the_result_format_is_returned_as_parsed():
    # As before the change: a reply that is JSON is returned as it parses.
    reply = '{"responseType": "custom", "value": 1}'
    assert _parse_anywhere((reply)) == {
        "responseType": "custom",
        "value": 1,
    }


def test_nothing_in_the_reply_is_evaluated():
    reply = "{__import__('os').system('false')} then {'responseType': 'text'}"
    assert _parse_anywhere((reply)) == {
        "responseType": "text",
        "content": reply,
    }


def test_the_scan_stops_after_the_failure_bound(monkeypatch):
    monkeypatch.setattr(response_utils, "MAX_FAILED_DECODES", 3)
    found = '{"responseType": "text", "content": "x"}'
    assert response_utils.find_agent_response_json("{ " * 3 + found) is not None
    assert response_utils.find_agent_response_json("{ " * 4 + found) is None


def test_a_non_string_is_not_searched():
    assert response_utils.find_agent_response_json(None) is None


_FORMAT_EXAMPLE = {
    "responseType": "table",
    "headers": [{"id": "documentId", "label": "Document ID", "sortable": True}],
    "rows": [{"data": {"documentId": "doc-001"}, "id": "doc-001"}],
}


def test_an_agent_not_told_the_format_keeps_its_prose_answer():
    # The Code Intelligence agent explaining how the Analytics agent formats a
    # table may quote the format's example; its answer must stay its answer.
    reply = (
        "The Analytics agent returns a table as an object like this:\n\n```json\n"
        + json.dumps(_FORMAT_EXAMPLE, indent=2)
        + "\n```\n\nThe UI renders `headers` as columns."
    )
    assert response_utils.parse_agent_response(_Result(reply)) == {
        "responseType": "text",
        "content": reply,
    }
    assert _parse_anywhere(reply) == _FORMAT_EXAMPLE


def test_an_empty_table_or_chart_skeleton_is_not_a_result():
    assert not response_utils.is_valid_agent_response(
        {"responseType": "table", "headers": [], "rows": []}
    )
    assert not response_utils.is_valid_agent_response(
        {"responseType": "plotData", "data": {"datasets": []}}
    )
    assert response_utils.is_valid_agent_response(
        {"responseType": "table", "headers": [{"id": "a"}], "rows": []}
    )


def test_the_result_format_agents_are_the_agents_whose_prompt_has_the_format():
    # Derived from the code: an agent is in RESULT_FORMAT_AGENT_IDS exactly when
    # the module of its creator function loads the result format description.
    from idp_common.agents.factory.registry import agent_factory

    told = set()
    for agent_id, info in agent_factory._registry.items():
        source = inspect.getsource(inspect.getmodule(info["creator_func"]))
        if "load_result_format_description()" in source:
            told.add(agent_id)
    assert told == set(response_utils.RESULT_FORMAT_AGENT_IDS)
