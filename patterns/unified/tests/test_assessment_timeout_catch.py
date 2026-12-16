# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""An assessment timeout keeps the document instead of failing it (#2568).

``AssessmentStep`` used to retry ``Sandbox.Timedout`` once and then fail the
section, and with it the execution, although the section's extraction had already
succeeded and been written to S3. Assessment persists nothing until its pass
completes, so the retry repeated the first attempt's work into the same timeout.

What is pinned here, structurally against the deployed definition:

* the timeout codes are not retried on ``AssessmentStep`` (``MaxAttempts: 0``);
* ``AssessmentStep`` catches every one of those codes, and only those, parking the
  error beside the state input so ``$.document`` and ``$.section_id`` survive;
* the catch target invokes the same Assessment function in its
  ``assessment_timed_out`` branch, hands it the parked error, and completes the
  section the way ``AssessmentStep`` does.

The handler's side of the contract — that the branch makes no model call and
records the degrade — is driven in
``lib/idp_common_pkg/tests/unit/lambdas/test_assessment_timeout_degrade.py``. The
parameter names read below are the ones that handler reads, which is what ties the
two together; a rename on either side fails one of them.
"""

from __future__ import annotations

import pytest
from _workflow_definition import all_states, bare, load_definition

DEFINITION = load_definition()
STATES = {bare(name): state for name, state in all_states(DEFINITION).items()}

#: Every code that means "the function did not finish": its own timeout, a
#: state-level timeout, and Step Functions' report for an unhandled fault (a
#: timeout or an out-of-memory kill). The same set the retry-policy gate uses.
TIMEOUT_CODES = frozenset({"Sandbox.Timedout", "States.Timeout", "Lambda.Unknown"})
#: The parameter names the handler reads in its timed-out branch.
HANDLER_FLAG = "assessment_timed_out"
HANDLER_ERROR = "timeout_error.$"


@pytest.fixture(scope="module")
def step():
    return STATES["AssessmentStep"]


def test_assessment_step_does_not_retry_a_timeout(step):
    matching = [r for r in step["Retry"] if frozenset(r["ErrorEquals"]) & TIMEOUT_CODES]
    assert matching, "the decision not to retry is recorded on a retrier"
    covered = frozenset().union(*(frozenset(r["ErrorEquals"]) for r in matching))
    assert covered == TIMEOUT_CODES
    for retrier in matching:
        assert retrier["MaxAttempts"] == 0, (
            "a retry repeats the whole pass into the same timeout: nothing is "
            "persisted until the pass completes"
        )


def test_assessment_step_catches_every_timeout_code_and_nothing_wider(step):
    catchers = step.get("Catch") or []
    timeout_catchers = [
        c for c in catchers if frozenset(c["ErrorEquals"]) & TIMEOUT_CODES
    ]
    assert len(timeout_catchers) == 1, catchers
    catcher = timeout_catchers[0]
    assert frozenset(catcher["ErrorEquals"]) == TIMEOUT_CODES, (
        "every timeout code, and nothing else: a wider catcher would degrade "
        "failures the section should still fail on"
    )
    assert all(
        not frozenset(c["ErrorEquals"]) & {"States.ALL", "States.TaskFailed"}
        for c in catchers
    )
    result_path = catcher.get("ResultPath")
    assert isinstance(result_path, str) and result_path.startswith("$."), (
        f"ResultPath {result_path!r} must park the error beside the input; "
        "$ or null loses it, and $.document overwrites the section document"
    )
    assert result_path not in ("$.document", "$.section_id")


def test_the_catch_target_records_the_degrade_and_completes_the_section(step):
    catcher = next(
        c for c in step["Catch"] if frozenset(c["ErrorEquals"]) & TIMEOUT_CODES
    )
    target = STATES[catcher["Next"]]
    assert target["Type"] == "Task"
    assert target["Resource"] == step["Resource"], (
        "the timed-out branch lives in the Assessment function"
    )
    params = target["Parameters"]
    assert params.get(HANDLER_FLAG) is True
    assert params.get(HANDLER_ERROR) == catcher["ResultPath"], (
        "the handler must be handed the error the Catch parked"
    )
    for key in ("document.$", "section_id.$"):
        assert params.get(key) == step["Parameters"][key]
    assert target.get("ResultPath") == step.get("ResultPath") == "$"
    assert target["Next"] == step["Next"], (
        "the degraded section completes the way an assessed one does"
    )
