# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Nothing after the review point runs while an item waits (issue #1980).

When RoutingStep holds a document for review, its run ends: no Task or Map state
is reachable from the hold, so summarization, evaluation, the postprocessing hook
and the post-processing Lambda (which an execution's completion triggers, and
which skips a held document) never see it. What happens next is a separate run,
started only when the item is submitted or otherwise disposed of; that half is
pinned in idp_common's ``test_review_result_delivery`` / service suites.
"""

from _workflow_definition import load_definition, reachable_from

DEFINITION = load_definition()
TOP = DEFINITION["States"]


def _hold_target() -> str:
    rules = TOP["CheckRoutingDecision"]["Choices"]
    targets = [
        r["Next"]
        for r in rules
        if r.get("Variable") == "$.RoutingResult.decision"
        and r.get("StringEquals") == "hold"
    ]
    assert len(targets) == 1, targets
    return targets[0]


def test_the_routing_decision_has_a_hold_branch():
    assert TOP["RoutingStep"]["Next"] == "CheckRoutingDecision"
    assert _hold_target() in TOP


def test_no_work_is_reachable_from_a_hold():
    path = reachable_from(TOP, _hold_target())
    assert path, "the hold reaches no state"
    work = sorted(name for name in path if TOP[name]["Type"] not in ("Pass", "Succeed"))
    assert work == [], f"a held document reaches work: {work}"
    assert any(TOP[name].get("End") or TOP[name]["Type"] == "Succeed" for name in path)


def test_the_hold_marks_the_document_in_review():
    """The workflow tracker keeps HITL_IN_PROGRESS rather than COMPLETED, and the
    post-processing decompressor skips a document in that status."""
    from idp_common.models import POST_PROCESSING_SUPPRESSED_STATUSES, Status

    path = reachable_from(TOP, _hold_target())
    assert any(
        "HITL_IN_PROGRESS"
        in str(TOP[name].get("Parameters") or TOP[name].get("Result"))
        for name in path
    )
    assert Status.HITL_IN_PROGRESS in POST_PROCESSING_SUPPRESSED_STATUSES
