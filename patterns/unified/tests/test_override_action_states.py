# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The ``override`` outcome of a routing table, in the workflow definition.

At a hook point the dispatcher hands the document an override changed to the
point's Apply state, which already copies a hook's document into the path the
next step reads. After the section map, ``PostExtractionRoutingStep`` answers
``continue`` with that document, and ``ApplyPostExtractionRoutingDocument`` puts
it at ``$.Result.document``. When the run's overrides turn summarization off,
``RoutingStep`` answers ``skip_summarization: true`` and
``CheckSummarizationSkipped`` skips the step, as it does for a run plan's
``skipSummarization``.

The Choices are evaluated against the answer shapes with a small reader of the
JSONPath forms the definition uses.
"""

from __future__ import annotations

from typing import Any

import pytest
from _workflow_definition import load_definition

TOP = load_definition()["States"]
_MISSING = object()


def _read(state: dict, execution_input: dict, path: str) -> Any:
    node: Any = execution_input if path.startswith("$$.Execution.Input.") else state
    rest = path[len("$$.Execution.Input.") :] if node is execution_input else path[2:]
    for key in rest.split("."):
        if not isinstance(node, dict) or key not in node:
            return _MISSING
        node = node[key]
    return node


def _holds(rule: dict, state: dict, execution_input: dict) -> bool:
    if "And" in rule:
        return all(_holds(part, state, execution_input) for part in rule["And"])
    value = _read(state, execution_input, rule["Variable"])
    if "IsPresent" in rule:
        return (value is not _MISSING) == rule["IsPresent"]
    if value is _MISSING:
        raise AssertionError(f"States.Runtime: {rule['Variable']} is not in the state")
    if "StringEquals" in rule:
        return value == rule["StringEquals"]
    if "BooleanEquals" in rule:
        return value is rule["BooleanEquals"]
    raise AssertionError(f"this reader does not know {rule}")


def _choose(name: str, state: dict, execution_input: dict | None = None) -> str:
    choice = TOP[name]
    for rule in choice["Choices"]:
        if _holds(rule, state, execution_input or {}):
            return rule["Next"]
    return choice["Default"]


_DOCUMENT = {"document_id": "claim.pdf", "s3_uri": "s3://w/compressed_documents/x"}


class TestAfterTheSectionMap:
    @pytest.mark.parametrize(
        "answer, expected",
        [
            (
                {"decision": "continue", "document": _DOCUMENT},
                "ApplyPostExtractionRoutingDocument",
            ),
            ({"decision": "continue"}, "CheckReviewToApply"),
            ({"decision": "rerun", "document": _DOCUMENT}, "MarkRoutingRerun"),
        ],
    )
    def test_an_override_puts_its_document_in_place(self, answer, expected):
        assert _choose(
            "CheckPostExtractionRoutingDecision", {"RoutingResult": answer}
        ) == (expected)

    def test_the_document_replaces_the_assembled_one(self):
        state = TOP["ApplyPostExtractionRoutingDocument"]

        assert state["Type"] == "Pass"
        assert state["InputPath"] == "$.RoutingResult.document"
        assert state["ResultPath"] == "$.Result.document"
        assert state["Next"] == "CheckReviewToApply"

    def test_the_states_after_it_read_that_path(self):
        assert TOP["SelectAssembledDocument"]["InputPath"] == "$.Result.document"
        assert TOP["SkipPolicyRuleValidation"]["Parameters"] == {
            "document.$": "$.Result.document"
        }
        assert TOP["SetEmptyPolicyRuleValidationResult"]["Parameters"] == {
            "document.$": "$.Result.document"
        }


class TestSkippingSummarization:
    @pytest.mark.parametrize(
        "routing, plan, expected",
        [
            ({"skip_summarization": True}, {}, "SkipSummarization"),
            ({"skip_summarization": False}, {}, "SummarizationStep"),
            ({}, {"skipSummarization": True}, "SkipSummarization"),
            ({}, {}, "SummarizationStep"),
            (
                {"skip_summarization": True},
                {"skipSummarization": False},
                "SkipSummarization",
            ),
        ],
    )
    def test_the_runs_overrides_skip_it_as_a_run_plan_does(
        self, routing, plan, expected
    ):
        state = {
            "RoutingResult": {"decision": "continue", "document": _DOCUMENT, **routing}
        }

        assert (
            _choose("CheckSummarizationSkipped", state, {"runPlan": plan}) == expected
        )

    def test_a_run_without_a_plan_reads_the_routing_answer(self):
        state = {"RoutingResult": {"decision": "continue", "skip_summarization": True}}

        assert _choose("CheckSummarizationSkipped", state, {}) == "SkipSummarization"

    def test_the_skip_fires_no_summarization_hook(self):
        skip = TOP["SkipSummarization"]

        assert skip["InputPath"] == "$.RoutingResult.document"
        assert skip["Next"] == "CheckEvaluationSkipped"
        assert TOP["RoutingStep"]["ResultPath"] == "$.RoutingResult"
