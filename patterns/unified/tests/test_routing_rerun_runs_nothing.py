# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A routing rule's run_from outcome ends the run the way a review hold does.

When RoutingStep answers ``rerun``, no Task or Map state is reachable: the run
ends with the document QUEUED and the step's ``rerun`` block in the output, and
the workflow tracker queues the run that follows once the execution has ended
(``idp_common.run_plan.routing_rerun``). The tracker's half is pinned in
``src/lambda/workflow_tracker/test_routing_rerun.py``.
"""

from _workflow_definition import load_definition, reachable_from

DEFINITION = load_definition()
TOP = DEFINITION["States"]


def _rerun_target() -> str:
    rules = TOP["CheckRoutingDecision"]["Choices"]
    targets = [
        r["Next"]
        for r in rules
        if r.get("Variable") == "$.RoutingResult.decision"
        and r.get("StringEquals") == "rerun"
    ]
    assert len(targets) == 1, targets
    return targets[0]


def test_the_routing_decision_has_a_rerun_branch():
    assert _rerun_target() in TOP
    # Not the default: an answer this definition does not know continues.
    assert TOP["CheckRoutingDecision"]["Default"] != _rerun_target()


def test_no_work_is_reachable_from_a_rerun():
    path = reachable_from(TOP, _rerun_target())
    assert path, "the rerun reaches no state"
    work = sorted(name for name in path if TOP[name]["Type"] not in ("Pass", "Succeed"))
    assert work == [], f"a rerun reaches work: {work}"
    assert any(TOP[name].get("End") or TOP[name]["Type"] == "Succeed" for name in path)


def test_the_output_carries_the_request_and_the_document():
    """The tracker reads ``rerun`` from the output, and the document as always."""
    from idp_common.run_plan.routing_rerun import OUTPUT_KEY

    mark = TOP[_rerun_target()]

    assert mark["Parameters"] == {
        "document.$": "$.RoutingResult.document",
        f"{OUTPUT_KEY}.$": "$.RoutingResult.rerun",
    }
    assert mark["ResultPath"] == "$"


def test_the_document_ends_queued_and_its_post_processing_is_skipped():
    """No new status: the tracker keeps QUEUED rather than forcing COMPLETED, and
    the post-processing decompressor skips a document in that status."""
    from idp_common.models import (
        POST_PROCESSING_SUPPRESSED_STATUSES,
        Status,
        terminal_document_status,
    )

    path = reachable_from(TOP, _rerun_target())
    statuses = [
        TOP[name]["Result"]
        for name in path
        if TOP[name].get("ResultPath") == "$.document.status"
    ]

    assert statuses == ["QUEUED"]
    assert terminal_document_status("SUCCEEDED", "QUEUED") == Status.QUEUED
    assert Status.QUEUED in POST_PROCESSING_SUPPRESSED_STATUSES
