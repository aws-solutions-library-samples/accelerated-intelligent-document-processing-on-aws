# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""#2874: an Advanced extraction the agent left unfinished is not accepted silently.

The older check asked the agent again only when EVERY declared list came back
empty, so one populated list switched it off. Measured on ExtractBench Pro: 71
claims holding only a claim number, and three empty lists beside populated
ones, both accepted with plenty of output budget left. These tests pin:

* the three rules of ``find_unfinished_lists``;
* the follow-up loop: it asks, stops when nothing is left or a turn adds
  nothing, gives at most three turns, discards a turn that loses values or does
  not validate, and records what is still unfinished;
* the processing issue the section carries for it.
"""

from __future__ import annotations

import asyncio
import sys
import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pydantic import BaseModel

from idp_common.extraction import validation as _validation
from idp_common.lambda_deadline import lambda_deadline_scope, set_lambda_deadline_epoch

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


# Looked up at call time, so a run without the fix fails test by test rather
# than as one collection error.
def find_unfinished_lists(data, schema):
    return _validation.find_unfinished_lists(data, schema)


def build_unfinished_list_feedback(findings):
    return _validation.build_unfinished_list_feedback(findings)


ROW = {
    "type": "object",
    "properties": {
        "ClaimNumber": {"type": "string"},
        "Patient": {"type": "string"},
        "Amount": {"type": "number"},
        "Date": {"type": "string"},
        "Lines": {"type": "array", "items": {"type": "object"}},
    },
}
SCHEMA = {
    "type": "object",
    "properties": {
        "Payer": {"type": "string"},
        "Claims": {"type": "array", "items": ROW},
        "Adjustments": {"type": "array", "items": {"type": "object"}},
    },
}


def _claims(n: int, full: bool = True, lines: bool = True) -> list[dict]:
    return [
        {
            "ClaimNumber": f"C{i}",
            "Patient": "P" if full else None,
            "Amount": float(i) if full else None,
            "Date": "2024-01-01" if full else None,
            "Lines": [{"x": 1}] if lines else [],
        }
        for i in range(n)
    ]


class TestTheRules:
    def test_a_finished_extraction_has_no_findings(self):
        data = {"Payer": "X", "Claims": _claims(3), "Adjustments": [{"a": 1}]}
        assert find_unfinished_lists(data, SCHEMA) == []

    def test_an_empty_list_beside_a_populated_one_is_reported(self):
        data = {"Payer": "X", "Claims": _claims(3), "Adjustments": None}
        findings = find_unfinished_lists(data, SCHEMA)
        assert [(f["field"], f["kind"]) for f in findings] == [("Adjustments", "empty")]

    def test_rows_holding_a_quarter_or_less_of_their_fields_are_reported(self):
        # Only ClaimNumber of five fields: 20%.
        data = {"Claims": _claims(71, full=False, lines=False), "Adjustments": [{}]}
        findings = find_unfinished_lists(data, SCHEMA)
        assert ("Claims", "sparse_rows") in [(f["field"], f["kind"]) for f in findings]
        assert "71 row(s)" in findings[0]["message"]

    def test_rows_holding_more_than_a_quarter_are_not(self):
        rows = _claims(4, full=False, lines=True)  # ClaimNumber + Lines: 40%
        data = {"Claims": rows, "Adjustments": [{"a": 1}]}
        assert find_unfinished_lists(data, SCHEMA) == []

    def test_a_nested_list_empty_in_every_row_is_reported(self):
        data = {"Claims": _claims(3, lines=False), "Adjustments": [{"a": 1}]}
        findings = find_unfinished_lists(data, SCHEMA)
        assert [(f["field"], f["kind"]) for f in findings] == [
            ("Claims[].Lines", "nested_empty")
        ]

    def test_a_nested_list_filled_in_one_row_is_not(self):
        rows = _claims(3, lines=False)
        rows[1]["Lines"] = [{"x": 2}]
        data = {"Claims": rows, "Adjustments": [{"a": 1}]}
        assert find_unfinished_lists(data, SCHEMA) == []

    def test_the_follow_up_forbids_placeholders(self):
        text = build_unfinished_list_feedback(
            [{"field": "Claims", "kind": "empty", "message": "'Claims' has no rows."}]
        )
        assert "'Claims' has no rows." in text
        assert "placeholder" in text and "pattern" in text


class TestTheRulesOnOtherShapes:
    def test_items_through_a_ref_are_judged(self):
        schema = {
            "$defs": {"Claim": ROW},
            "properties": {
                "Claims": {"type": "array", "items": {"$ref": "#/$defs/Claim"}}
            },
        }
        data = {"Claims": _claims(5, full=False, lines=False)}
        kinds = [f["kind"] for f in find_unfinished_lists(data, schema)]
        assert kinds == ["sparse_rows"]

    def test_a_top_level_array_through_a_ref_is_judged(self):
        schema = {
            "$defs": {"ClaimList": {"type": "array", "items": ROW}},
            "properties": {"Claims": {"$ref": "#/$defs/ClaimList"}},
        }
        assert [f["kind"] for f in find_unfinished_lists({}, schema)] == ["empty"]

    def test_shapes_it_cannot_judge_report_nothing(self):
        assert find_unfinished_lists("not a dict", SCHEMA) == []  # type: ignore[arg-type]
        # A declared list that came back as a string is another check's finding.
        assert [
            f["field"]
            for f in find_unfinished_lists(
                {"Claims": "x", "Adjustments": [{"a": 1}]}, SCHEMA
            )
        ] == []
        plain = {"properties": {"Tags": {"type": "array", "items": True}}}
        assert find_unfinished_lists({"Tags": ["a"]}, plain) == []
        scalars = {
            "properties": {"Tags": {"type": "array", "items": {"type": "string"}}}
        }
        assert find_unfinished_lists({"Tags": ["a", "b"]}, scalars) == []


class _Claims(BaseModel):
    Payer: str | None = None
    Claims: list[dict] | None = None
    Adjustments: list[dict] | None = None


class _State:
    def __init__(self, values: dict[str, Any]) -> None:
        self._values = dict(values)

    def get(self, key: str) -> Any:
        return self._values.get(key)

    def set(self, key: str, value: Any) -> None:
        self._values[key] = value


class _Agent:
    def __init__(self, extraction: dict[str, Any]) -> None:
        self.state = _State({"current_extraction": extraction})
        self.event_loop_metrics = None
        self.messages: list[Any] = []


class _Done:
    metrics = None

    def __str__(self) -> str:
        return "done"


def _checker(data: dict[str, Any]) -> list[dict[str, Any]]:
    return find_unfinished_lists(data, SCHEMA)


def _script(*extractions: dict[str, Any] | None):
    """Turn 1 leaves state as it is; each later turn writes the next extraction."""
    sent: list[str] = []
    queue = list(extractions)

    async def _invoke(agent, input):
        sent.append(input[0].get("text", "") if input else "")
        if len(sent) > 1 and queue:
            agent.state.set("current_extraction", queue.pop(0))
        return _Done()

    return sent, _invoke


def _run(agent: _Agent, invoke: Any, checker: Any = _checker):
    with patch.object(_agentic, "invoke_agent_with_retry", invoke):
        return asyncio.run(
            _agentic._invoke_agent_for_extraction(
                agent=agent,  # pyright: ignore[reportArgumentType]
                prompt_content=[],
                data_format=_Claims,
                completeness_checker=checker,
            )
        )


UNFINISHED = {"Payer": "X", "Claims": _claims(2), "Adjustments": None}
FINISHED = {"Payer": "X", "Claims": _claims(2), "Adjustments": [{"a": 1}]}


class TestTheFollowUpLoop:
    def test_the_agent_is_asked_and_the_finished_extraction_kept(self):
        agent = _Agent(dict(UNFINISHED))
        sent, invoke = _script(FINISHED)
        _response, result = _run(agent, invoke)
        assert len(sent) == 2
        assert "'Adjustments' has no rows." in sent[1]
        assert result.Adjustments == [{"a": 1}]
        assert agent.state.get("unfinished_lists") == {
            "findings": [],
            "follow_up_turns": 1,
        }

    def test_a_finished_extraction_gets_no_follow_up(self):
        agent = _Agent(dict(FINISHED))
        sent, invoke = _script()
        _run(agent, invoke)
        assert len(sent) == 1

    def test_no_checker_means_no_follow_up(self):
        agent = _Agent(dict(UNFINISHED))
        sent, invoke = _script(FINISHED)
        _run(agent, invoke, checker=None)
        assert len(sent) == 1

    def test_a_turn_that_adds_nothing_ends_the_loop_and_is_recorded(self):
        agent = _Agent(dict(UNFINISHED))
        sent, invoke = _script(dict(UNFINISHED), dict(UNFINISHED))
        _response, result = _run(agent, invoke)
        assert len(sent) == 2
        assert result.Adjustments is None
        state = agent.state.get("unfinished_lists")
        assert [f["field"] for f in state["findings"]] == ["Adjustments"]

    def test_at_most_three_follow_up_turns(self):
        claims = _claims(2)
        steps = []
        for i in range(5):
            claims = claims + _claims(1)
            steps.append({"Payer": "X", "Claims": list(claims), "Adjustments": None})
        agent = _Agent(dict(UNFINISHED))
        sent, invoke = _script(*steps)
        _response, result = _run(agent, invoke)
        assert len(sent) == 1 + _agentic.MAX_COMPLETENESS_TURNS
        assert len(result.Claims) == 2 + _agentic.MAX_COMPLETENESS_TURNS

    def test_a_turn_that_loses_values_is_discarded(self):
        lossy = {"Payer": None, "Claims": _claims(1), "Adjustments": [{"a": 1}]}
        agent = _Agent(dict(UNFINISHED))
        sent, invoke = _script(lossy)
        _response, result = _run(agent, invoke)
        assert len(result.Claims) == 2 and result.Payer == "X"
        assert agent.state.get("current_extraction")["Payer"] == "X"

    def test_a_turn_that_does_not_validate_is_discarded(self):
        agent = _Agent(dict(UNFINISHED))
        sent, invoke = _script({"Payer": "X", "Claims": "not a list"})
        _response, result = _run(agent, invoke)
        assert len(result.Claims) == 2

    def test_no_follow_up_without_enough_time(self):
        from idp_common.extraction.agent_deadline import FOLLOW_UP_TURN_MIN_SECONDS

        with lambda_deadline_scope():
            set_lambda_deadline_epoch(time.time() + FOLLOW_UP_TURN_MIN_SECONDS - 5)
            try:
                agent = _Agent(dict(UNFINISHED))
                sent, invoke = _script(FINISHED)
                _run(agent, invoke)
            finally:
                set_lambda_deadline_epoch(None)
        assert len(sent) == 1
        assert agent.state.get("unfinished_lists")["findings"]

    def test_a_kept_follow_up_clears_a_partial_reemitted_assessment(self):
        """The agent re-scored only the rows it added: index-aligned from row 0,
        that confidence would land on the wrong rows."""
        agent = _Agent(dict(UNFINISHED))
        agent.state.set("field_assessment", {"Claims": [{}, {}]})

        async def _invoke(agent, input):
            if input and input[0].get("text"):
                agent.state.set("current_extraction", dict(FINISHED))
                agent.state.set("field_assessment", {"Adjustments": [{"a": {}}]})
            return _Done()

        _run(agent, _invoke)
        assert agent.state.get("field_assessment") is None

    def test_a_kept_follow_up_clears_a_stale_inline_assessment(self):
        agent = _Agent(dict(UNFINISHED))
        agent.state.set("field_assessment", {"Claims": [{}, {}]})
        sent, invoke = _script(FINISHED)
        _run(agent, invoke)
        assert agent.state.get("field_assessment") is None


def test_the_findings_reach_the_metering_through_the_public_entry_point():
    from idp_common.config.models import IDPConfig

    class _FakeAgent:
        def __init__(self, **_kwargs: Any) -> None:
            self.state = _State({"current_extraction": dict(UNFINISHED)})
            self.event_loop_metrics = None

    sent, invoke = _script(dict(UNFINISHED))
    with (
        patch.object(_agentic, "Agent", _FakeAgent),
        patch.object(_agentic, "BedrockModel", MagicMock()),
        patch.object(_agentic, "invoke_agent_with_retry", invoke),
    ):
        _result, response = asyncio.run(
            _agentic.structured_output_async(
                model_id="us.anthropic.claude-sonnet-4-6",
                data_format=_Claims,
                prompt="extract",
                config=IDPConfig(),
                completeness_checker=_checker,
            )
        )
    assert [f["field"] for f in response["metering"]["_unfinished_lists"]] == [
        "Adjustments"
    ]
    assert response["metering"]["_completeness_follow_up_turns"] == 1


def _service(ocr: dict[str, Any] | None = None):
    from idp_common.config.models import IDPConfig
    from idp_common.extraction.service import ExtractionService

    svc = ExtractionService(config=IDPConfig(**{"extraction": {"mode": "advanced"}}))
    svc._reset_context()
    svc._class_schema = SCHEMA
    return svc


def test_the_checker_needs_ocr_table_evidence():
    svc = _service()
    assert svc._build_completeness_checker(None) is None
    assert (
        svc._build_completeness_checker(
            {"tool_usage_recommended": False, "tables_detected": 2}
        )
        is None
    )
    check = svc._build_completeness_checker(
        {"tool_usage_recommended": True, "tables_detected": 2}
    )
    assert check is not None
    assert [f["field"] for f in check(dict(UNFINISHED))] == ["Adjustments"]


def test_the_section_reports_what_is_still_unfinished():
    from idp_common.extraction.service import ExtractionService

    svc = _service()
    findings = find_unfinished_lists(dict(UNFINISHED), SCHEMA)
    issues = svc._build_extraction_issues(
        extracted_fields=dict(UNFINISHED),
        metadata={"unfinished_lists": findings, "completeness_follow_up_turns": 1},
        section_id="1",
    )
    issue = next(i for i in issues if i.code == ExtractionService.UNFINISHED_LISTS_CODE)
    assert issue.severity == "warning"
    assert issue.details["fields"] == ["Adjustments"]
    assert "'Adjustments' has no rows." in issue.message


def test_a_multi_instance_class_is_not_checked():
    """Its instances[] wrapper holds whole records, not table rows."""
    from idp_common.schema.multi_instance import wrap_class_schema

    svc = _service()
    svc._class_schema = wrap_class_schema({**SCHEMA, "x-aws-idp-multi-instance": True})
    assert (
        svc._build_completeness_checker(
            {"tool_usage_recommended": True, "tables_detected": 2}
        )
        is None
    )
