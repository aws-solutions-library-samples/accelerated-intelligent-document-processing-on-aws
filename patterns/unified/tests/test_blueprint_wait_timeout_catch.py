# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""When Blueprint mode's wait for a job's result ends, the step says why.

``InvokeDataAutomationStep`` waits on a task token for up to
``BDACallbackTimeoutSeconds``. Before this catch, the wait ending failed the step
with ``States.Timeout`` and an empty cause. A measured Amazon Textract Insights job
ran 7,212 seconds against the 7,200-second default and then reported its error, which
arrived after the task was gone.

Pinned here, structurally against the deployed definition:

* ``InvokeDataAutomationStep`` catches ``States.Timeout``, and only that, into
  ``DescribeDataAutomationTimeoutStep``, ahead of its ``States.ALL`` catch;
* that step invokes the same invoke function with ``callback_timed_out`` set and
  the same bound the wait used, so the message names the real number;
* it ends the execution as failed whatever happens, and never retries the
  timeout itself (re-invoking would not start a second job, but a retry of the
  describe call is all a retrier could add).

The handler's side of the contract is driven in
``lib/idp_common_pkg/tests/unit/lambdas/test_bda_invoke_timed_out.py``; the
parameter names read below are the ones that handler reads.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _workflow_definition import all_states, bare, load_definition

DEFINITION = load_definition()
STATES = {bare(name): state for name, state in all_states(DEFINITION).items()}
RAW = (
    Path(__file__).resolve().parent.parent / "statemachine" / "workflow.asl.json"
).read_text()


@pytest.fixture(scope="module")
def wait():
    return STATES["InvokeDataAutomationStep"]


@pytest.fixture(scope="module")
def describe():
    return STATES["DescribeDataAutomationTimeoutStep"]


@pytest.mark.unit
def test_the_wait_routes_its_timeout_to_the_describe_step(wait):
    catches = wait["Catch"]
    assert catches[0]["ErrorEquals"] == ["States.Timeout"]
    assert catches[0]["Next"] == "DescribeDataAutomationTimeoutStep"
    assert catches[0]["ResultPath"] == "$.callback_error", (
        "the describe step reads $.document, so the error is parked beside it"
    )
    assert catches[-1]["ErrorEquals"] == ["States.ALL"]
    assert catches[-1]["Next"] == "WorkflowFailed"


@pytest.mark.unit
def test_the_describe_step_calls_the_invoke_functions_timed_out_branch(wait, describe):
    params = describe["Parameters"]
    assert params["FunctionName"] == wait["Parameters"]["FunctionName"]
    payload = params["Payload"]
    assert payload["callback_timed_out"] is True
    assert payload["BDAProjectArn.$"] == "$.document.bda_project_arn"
    assert payload["document.$"] == "$.document"
    assert "taskToken.$" not in payload, (
        "the branch must not look like a new invocation"
    )


@pytest.mark.unit
def test_the_message_names_the_bound_the_wait_used():
    start = RAW.index('"DescribeDataAutomationTimeoutStep": {')
    body = RAW[start : RAW.index('"Next": "WorkflowFailed"', start)]
    assert '"callback_timeout_seconds": ${BDACallbackTimeoutSeconds}' in body
    wait_start = RAW.index('"InvokeDataAutomationStep": {')
    assert '"TimeoutSeconds": ${BDACallbackTimeoutSeconds}' in RAW[wait_start:start]


@pytest.mark.unit
def test_the_describe_step_always_ends_the_execution_as_failed(describe):
    assert describe["Next"] == "WorkflowFailed"
    assert [c["ErrorEquals"] for c in describe["Catch"]] == [["States.ALL"]]
    assert describe["Catch"][0]["Next"] == "WorkflowFailed"
    retried = {e for r in describe.get("Retry", []) for e in r["ErrorEquals"]}
    assert "States.Timeout" not in retried
    assert "BlueprintJobTimedOut" not in retried, (
        "the reason is the result, not a fault"
    )
