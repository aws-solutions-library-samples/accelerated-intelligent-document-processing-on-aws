# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Routing tables at hook points, in the workflow definition.

After the postOcr, postClassification and postRuleValidation hook states, a
Choice ends the run when a table there answered ``rerun``, through the states
RoutingStep's ``rerun`` uses (MarkRoutingRerun), so the workflow tracker queues
the run that follows as it does for the Review Routing step. After the section
map, PostExtractionRoutingStep evaluates the ``post_extraction`` tables when the
assembly step says the profile has one, and a Choice after it does the same.
The hook states pass the run's ``$.HookResults``, which every entry starts
empty, so a table can read an earlier hook's result.

The Choices are evaluated here against the dispatcher's real answer shapes with
a small reader of the JSONPath forms the definition uses.
"""

from __future__ import annotations

from typing import Any

import pytest
from _workflow_definition import load_definition, reachable_from

DEFINITION = load_definition()
TOP = DEFINITION["States"]

#: point -> (hook state, Apply state, routing Choice, Select state, next step)
POINTS = {
    "postOcr": (
        "PostOcrHook",
        "ApplyPostOcrHookDocument",
        "CheckPostOcrRouting",
        "SelectPostOcrRoutingResult",
        "ClassificationStep",
    ),
    "postClassification": (
        "PostClassificationHook",
        "ApplyPostClassificationHookDocument",
        "CheckPostClassificationRouting",
        "SelectPostClassificationRoutingResult",
        "SelectAllSections",
    ),
    "postRuleValidation": (
        "PostRuleValidationHook",
        "ApplyPostRuleValidationHookDocument",
        "CheckPolicyRuleValidationRouting",
        "SelectPolicyRuleValidationRoutingResult",
        "RoutingStep",
    ),
}

_MISSING = object()


def _read(state: dict, path: str) -> Any:
    """The value at a ``$.a.b.c`` path, or ``_MISSING``."""
    node: Any = state
    for key in path[2:].split("."):
        if not isinstance(node, dict) or key not in node:
            return _MISSING
        node = node[key]
    return node


def _holds(rule: dict, state: dict) -> bool:
    if "And" in rule:
        return all(_holds(part, state) for part in rule["And"])
    value = _read(state, rule["Variable"])
    if "IsPresent" in rule:
        return (value is not _MISSING) == rule["IsPresent"]
    if value is _MISSING:
        raise AssertionError(f"States.Runtime: {rule['Variable']} is not in the state")
    if "StringEquals" in rule:
        return value == rule["StringEquals"]
    if "BooleanEquals" in rule:
        return value is rule["BooleanEquals"]
    raise AssertionError(f"this reader does not know {rule}")


def _choose(name: str, state: dict) -> str:
    choice = TOP[name]
    for rule in choice["Choices"]:
        if _holds(rule, state):
            return rule["Next"]
    return choice["Default"]


def _dispatcher_answer(point: str, routing: dict | None = None) -> dict:
    """``$.HookResults.<point>`` after the hook state, as the dispatcher answers."""
    payload = {
        "hookPoint": point,
        "invoked": 1,
        "halt": False,
        "document": {},
        "results": [],
    }
    if routing is not None:
        payload["routing"] = routing
    return {"Payload": payload, "StatusCode": 200}


_RERUN = {
    "decision": "rerun",
    "stage": "post_ocr",
    "table_id": "ocr-quality",
    "rule_id": "poor-scan",
    "reason": "rule",
    "document": {"document_id": "scan.pdf"},
    "rerun": {"start_at": "classification", "profile": "careful"},
}


@pytest.mark.parametrize("point", sorted(POINTS))
class TestAfterAHookState:
    def test_the_hook_state_passes_the_runs_hook_results(self, point):
        hook = POINTS[point][0]

        assert TOP[hook]["Parameters"]["Payload"]["hookResults.$"] == "$.HookResults"

    def test_the_document_is_applied_before_the_routing_choice(self, point):
        _, apply_, check, _, _ = POINTS[point]

        assert TOP[apply_]["Next"] == check

    def test_a_rerun_answer_goes_to_the_rerun_states(self, point):
        _, _, check, select, _ = POINTS[point]
        state = {"HookResults": {point: _dispatcher_answer(point, _RERUN)}}

        assert _choose(check, state) == select
        assert TOP[select]["InputPath"] == f"$.HookResults.{point}.Payload.routing"
        assert TOP[select]["ResultPath"] == "$.RoutingResult"
        assert TOP[select]["Next"] == "MarkRoutingRerun"

    def test_a_continue_and_a_point_with_no_table_go_on(self, point):
        _, _, check, _, after = POINTS[point]
        no_table = {"HookResults": {point: _dispatcher_answer(point)}}
        go_on = {
            "HookResults": {point: _dispatcher_answer(point, {"decision": "continue"})}
        }

        assert _choose(check, no_table) == after
        assert _choose(check, go_on) == after

    def test_the_policy_checks_answer_goes_on(self, point):
        """A dispatch that did not complete reaches the Choice through the policy
        check, whose answer has no routing; a table there failed it closed."""
        _, _, check, _, after = POINTS[point]
        state = {
            "HookResults": {
                point: {
                    "Payload": {
                        "policyCheck": True,
                        "failClosed": False,
                        "document": {},
                    }
                }
            }
        }

        assert _choose(check, state) == after

    def test_the_rerun_reaches_no_work(self, point):
        select = POINTS[point][3]
        path = reachable_from(TOP, select)

        work = sorted(
            name for name in path if TOP[name]["Type"] not in ("Pass", "Succeed")
        )
        assert work == []
        assert "MarkRoutingRerun" in path and "SetRoutingRerunStatus" in path


class TestTheRerunMatchesTheReviewRoutingSteps:
    def test_mark_routing_rerun_reads_what_the_select_states_put_there(self):
        """The table's routing block has the document and the request where
        RoutingStep's answer has them."""
        mark = TOP["MarkRoutingRerun"]["Parameters"]

        assert mark == {
            "document.$": "$.RoutingResult.document",
            "rerun.$": "$.RoutingResult.rerun",
        }
        assert {"document", "rerun"} <= set(_RERUN)


class TestAfterTheSectionMap:
    def test_the_assembly_goes_to_the_routing_check(self):
        assert (
            TOP["Pipeline_AssembleDocumentStep"]["Next"] == "CheckPostExtractionRouting"
        )

    @pytest.mark.parametrize(
        "result, expected",
        [
            ({"post_extraction_routing": True}, "PostExtractionRoutingStep"),
            ({"post_extraction_routing": False}, "CheckReviewToApply"),
            # An assembly answer from before the state: no flag.
            ({}, "CheckReviewToApply"),
        ],
    )
    def test_the_tables_run_only_when_the_assembly_says_so(self, result, expected):
        assert _choose("CheckPostExtractionRouting", {"Result": result}) == expected

    def test_the_step_invokes_the_review_routing_function_at_its_stage(self):
        step = TOP["PostExtractionRoutingStep"]

        assert step["Type"] == "Task"
        assert step["Resource"] == TOP["RoutingStep"]["Resource"]
        assert step["Parameters"] == {
            "execution_arn.$": "$$.Execution.Id",
            "document.$": "$.Result.document",
            "execution_input.$": "$$.Execution.Input",
            "hook_stage": "post_extraction",
            "hook_results.$": "$.HookResults",
            "retry_count.$": "$$.State.RetryCount",
            "transient_retry_limit": TOP["RoutingStep"]["Parameters"][
                "transient_retry_limit"
            ],
        }
        assert step["ResultPath"] == "$.RoutingResult"
        assert step["Next"] == "CheckPostExtractionRoutingDecision"

    def test_it_fails_closed_and_retries_as_the_routing_step_does(self):
        step = TOP["PostExtractionRoutingStep"]

        assert "Catch" not in step
        assert step["Retry"] == TOP["RoutingStep"]["Retry"]

    @pytest.mark.parametrize(
        "decision, expected",
        [("rerun", "MarkRoutingRerun"), ("continue", "CheckReviewToApply")],
    )
    def test_the_decision_ends_the_run_or_goes_on(self, decision, expected):
        state = {"RoutingResult": {"decision": decision}}

        assert _choose("CheckPostExtractionRoutingDecision", state) == expected

    def test_a_continue_goes_on_with_the_document_the_tables_returned(self):
        """S2-F6: it carries the routing call's usage."""
        state = {
            "RoutingResult": {"decision": "continue", "document": {"s3_uri": "new"}},
            "Result": {"document": {"s3_uri": "old"}},
        }

        assert (
            _choose("CheckPostExtractionRoutingDecision", state)
            == "ApplyPostExtractionRoutingDocument"
        )
        apply = TOP["ApplyPostExtractionRoutingDocument"]
        assert (apply["Type"], apply["InputPath"], apply["ResultPath"]) == (
            "Pass",
            "$.RoutingResult.document",
            "$.Result.document",
        )
        assert apply["Next"] == "CheckReviewToApply"


class TestTheHookResultsOfARun:
    #: The entries a run plan can start at, other than the beginning (whose
    #: preprocessing hook starts $.HookResults) and the rejected end.
    ENTRIES = (
        "StartAtClassification",
        "StartAtExtraction",
        "StartAtExtractionForSections",
        "StartAtAssessment",
        "StartAtApplyReviewChanges",
        "StartAtPolicyRuleValidation",
    )

    @pytest.mark.parametrize("entry", ENTRIES)
    def test_an_entry_starts_them_empty(self, entry):
        state = TOP[entry]

        assert state["Type"] == "Pass"
        assert state["Parameters"]["HookResults"] == {}
        assert "ResultPath" not in state

    def test_the_entries_are_the_run_plans(self):
        targets = {rule["Next"] for rule in TOP["CheckRunPlan"]["Choices"]}

        assert targets == set(self.ENTRIES) | {"SetRejectedStatus"}

    def test_a_run_from_the_beginning_starts_them_at_preprocessing(self):
        assert TOP["PreprocessingHook"]["ResultPath"] == "$.HookResults.preprocessing"

    def test_the_entries_keep_what_the_steps_after_them_read(self):
        assert TOP["StartAtClassification"]["Parameters"]["OCRResult"] == {
            "document.$": "$.document"
        }
        assert TOP["StartAtPolicyRuleValidation"]["Parameters"]["Result"] == {
            "document.$": "$.document",
            "rule_validation_enabled.$": (
                "$$.Execution.Input.runPlan.policyRuleValidationEnabled"
            ),
        }
        assert TOP["StartAtApplyReviewChanges"]["Next"] == "ApplyReviewChangesStep"


class TestAPoorScanAfterOcr:
    """#2558: a table after OCR runs the document again from classification, and
    OCR does not run again."""

    def test_this_run_ends_before_classification(self):
        state = {"HookResults": {"postOcr": _dispatcher_answer("postOcr", _RERUN)}}
        select = _choose("CheckPostOcrRouting", state)

        assert "ClassificationStep" not in reachable_from(TOP, select)

    def test_the_run_that_follows_starts_at_classification_and_skips_ocr(self):
        from idp_common.run_plan.asl import to_execution_input
        from idp_common.run_plan.models import RunKind, RunPlan
        from idp_common.run_plan.steps import CLASSIFICATION

        plan = RunPlan(kind=RunKind.ROUTING_RERUN, start=CLASSIFICATION)
        start_at = to_execution_input(
            plan, mode="pipeline", policy_rule_validation_enabled=False
        )["startAt"]
        (entry,) = [
            rule["Next"]
            for rule in TOP["CheckRunPlan"]["Choices"]
            if any(
                part.get("StringEquals") == start_at for part in rule.get("And", [rule])
            )
        ]

        path = reachable_from(TOP, entry)
        assert entry == "StartAtClassification"
        assert "ClassificationStep" in path
        assert not {"OCRStep", "PostOcrHook", "PreprocessingHook"} & path
