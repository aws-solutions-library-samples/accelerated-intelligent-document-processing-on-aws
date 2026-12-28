# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Reading the child executions of a DISTRIBUTED Map (#2498).

A large document's sections run as child executions, so the step that failed is in
a child's history and not in the document's. These tests drive the helpers with a
fake Step Functions client that answers ``ListExecutions`` and
``GetExecutionHistory`` in the shapes the service model gives them, paginated.
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from idp_common.stepfunctions_history import (
    child_executions,
    execution_events,
    failed_child,
    first_failed_child,
    list_map_run_children,
    map_run_arns,
    terminal_map_run_arn,
)

pytestmark = pytest.mark.unit

DOC = "arn:aws:states:us-east-1:123456789012:execution:sm:doc"
RUN = "arn:aws:states:us-east-1:123456789012:mapRun:sm/ProcessSectionsDistributed:r1"
SHARD_RUN = "arn:aws:states:us-east-1:123456789012:mapRun:sm/shards:r2"


def child_arn(name: str) -> str:
    return f"arn:aws:states:us-east-1:123456789012:execution:sm/ProcessSectionsDistributed:{name}"


def _event(i: int, kind: str, **detail: Any) -> Dict[str, Any]:
    event: Dict[str, Any] = {"id": i, "previousEventId": i - 1, "type": kind}
    if detail:
        key = (
            "stateEnteredEventDetails"
            if kind.endswith("StateEntered")
            else kind[0].lower() + kind[1:] + "EventDetails"
        )
        event[key] = detail
    return event


def _map_run(i: int, arn: str) -> Dict[str, Any]:
    return _event(i, "MapRunStarted", mapRunArn=arn)


class FakeStepFunctions:
    """``list_executions`` and ``get_execution_history`` over fixed data, paginated."""

    def __init__(self, children: Dict[str, List[Dict]], histories: Dict[str, List]):
        self.children = children
        self.histories = histories
        self.calls: List[tuple] = []
        self.max_results: List[int] = []

    def list_executions(self, mapRunArn, maxResults, statusFilter=None, nextToken=None):
        self.calls.append(("list", mapRunArn, statusFilter, nextToken))
        self.max_results.append(maxResults)
        rows = [
            c
            for c in self.children.get(mapRunArn, [])
            if statusFilter is None or c["status"] == statusFilter
        ]
        start = int(nextToken or 0)
        page = {"executions": rows[start : start + 2]}
        if start + 2 < len(rows):
            page["nextToken"] = str(start + 2)
        return page

    def get_execution_history(self, executionArn, maxResults, nextToken=None):
        self.calls.append(("history", executionArn, nextToken))
        events = self.histories.get(executionArn, [])
        start = int(nextToken or 0)
        page = {"events": events[start : start + 3]}
        if start + 3 < len(events):
            page["nextToken"] = str(start + 3)
        return page


def _child(name: str, status: str) -> Dict[str, Any]:
    return {"executionArn": child_arn(name), "name": name, "status": status}


def _failed_section_history() -> List[Dict[str, Any]]:
    return [
        _event(1, "ExecutionStarted"),
        _event(2, "TaskStateEntered", name="ChildExtractionStep"),
        _event(3, "LambdaFunctionScheduled"),
        _event(4, "LambdaFunctionFailed", error="ValueError", cause="refused"),
        _event(5, "ExecutionFailed", error="ValueError", cause="refused"),
    ]


def test_map_run_arns_reads_each_map_run_once_in_order():
    events = [_map_run(3, SHARD_RUN), _map_run(1, RUN), _map_run(5, RUN)]
    assert map_run_arns(events) == [RUN, SHARD_RUN]


def test_an_inline_history_names_no_map_run_and_calls_nothing():
    client = FakeStepFunctions({}, {})
    events = [_event(1, "MapStateEntered", name="ProcessSections")]
    assert child_executions(client, events) == []
    assert client.calls == []


def test_every_page_of_children_is_listed():
    children = [_child(f"c{i}", "SUCCEEDED") for i in range(5)]
    client = FakeStepFunctions({RUN: children}, {})
    listed = list_map_run_children(client, RUN)
    assert [c["name"] for c in listed] == [f"c{i}" for i in range(5)]


def test_a_status_filter_is_one_list_call_per_status():
    children = [_child("a", "FAILED"), _child("b", "TIMED_OUT"), _child("c", "ABORTED")]
    client = FakeStepFunctions({RUN: children}, {})
    listed = list_map_run_children(client, RUN, statuses=("FAILED", "TIMED_OUT"))
    assert [c["name"] for c in listed] == ["a", "b"]


def test_every_page_of_a_history_is_read_oldest_first():
    history = [_event(i, "PassStateEntered", name=f"S{i}") for i in range(7, 0, -1)]
    client = FakeStepFunctions({}, {DOC: history})
    assert [e["id"] for e in execution_events(client, DOC)] == list(range(1, 8))


def test_the_failed_section_and_its_error_are_found_from_the_documents_history():
    document = [
        _event(1, "MapStateEntered", name="ProcessSectionsDistributed"),
        _map_run(2, RUN),
        _event(3, "MapRunFailed", error="States.ExceedToleratedFailureThreshold"),
        _event(4, "ExecutionFailed", error="ProcessSectionsFailed", cause="x"),
    ]
    client = FakeStepFunctions(
        {
            RUN: [
                _child("ok", "SUCCEEDED"),
                _child("bad", "FAILED"),
                _child("x", "ABORTED"),
            ]
        },
        {child_arn("bad"): _failed_section_history()},
    )
    found = failed_child(client, document)
    assert found["name"] == "bad"
    assert found["failure"]["state"] == "ChildExtractionStep"
    assert found["failure"]["error"] == "ValueError"


def test_a_shard_failure_is_followed_into_the_grandchild():
    section = [
        _event(1, "ExecutionStarted"),
        _event(2, "MapStateEntered", name="ChildExtractionShardMap"),
        _map_run(3, SHARD_RUN),
        _event(4, "MapRunFailed", error="States.ExceedToleratedFailureThreshold"),
        _event(5, "ExecutionFailed", error="ChildExtractionShardMapFailed", cause="x"),
    ]
    shard_arn = "arn:aws:states:us-east-1:123456789012:execution:sm/shards:s1"
    shard = [
        _event(1, "TaskStateEntered", name="ChildShardExtractionStep"),
        _event(2, "TaskFailed", error="Sandbox.Timedout", cause="900s"),
        _event(3, "ExecutionFailed", error="Sandbox.Timedout", cause="900s"),
    ]
    client = FakeStepFunctions(
        {
            RUN: [_child("bad", "FAILED")],
            SHARD_RUN: [{"executionArn": shard_arn, "name": "s1", "status": "FAILED"}],
        },
        {child_arn("bad"): section, shard_arn: shard},
    )
    found = failed_child(
        client,
        [_map_run(1, RUN), _event(2, "MapRunFailed", error="States.Threshold")],
    )
    assert found["depth"] == 2
    assert found["parent"] == child_arn("bad")
    assert found["failure"]["state"] == "ChildShardExtractionStep"
    assert found["failure"]["error"] == "Sandbox.Timedout"


def test_without_histories_only_one_level_is_read():
    client = FakeStepFunctions({RUN: [_child("a", "SUCCEEDED")]}, {})
    found = child_executions(
        client, [_map_run(1, RUN)], statuses=None, with_history=False
    )
    assert [(c["name"], c["events"]) for c in found] == [("a", [])]
    assert not [call for call in client.calls if call[0] == "history"]


def test_no_failed_child_is_none():
    client = FakeStepFunctions({RUN: [_child("a", "SUCCEEDED")]}, {})
    history = [_map_run(1, RUN), _event(2, "MapRunFailed", error="States.Threshold")]
    assert failed_child(client, history) is None


def test_a_map_run_the_workflow_recovered_from_is_not_followed():
    """The retried shard Map still lists its failed child; the failure is later."""
    client = FakeStepFunctions(
        {RUN: [_child("bad", "FAILED")]},
        {child_arn("bad"): _failed_section_history()},
    )
    history = [
        _map_run(1, RUN),
        _event(2, "MapRunFailed", error="States.Threshold"),
        _event(3, "TaskStateEntered", name="ChildAssessmentStep"),
        _event(4, "LambdaFunctionFailed", error="ValueError", cause="assess"),
        _event(5, "ExecutionFailed", error="ValueError", cause="assess"),
    ]
    assert failed_child(client, history) is None
    assert not client.calls


def test_children_are_listed_a_thousand_to_a_page():
    client = FakeStepFunctions({RUN: [_child("a", "SUCCEEDED")]}, {})
    list_map_run_children(client, RUN)
    assert client.max_results == [1000]


def _timed_out_after_a_retried_shard_map() -> List[Dict[str, Any]]:
    """The shard Map failed, its retry succeeded, and the execution timed out later."""
    return [
        _event(1, "ExecutionStarted"),
        _event(2, "MapStateEntered", name="ProcessSections"),
        _event(3, "MapIterationStarted", name="ProcessSections", index=0),
        _event(4, "MapStateEntered", name="ExtractionShardMap"),
        _map_run(5, SHARD_RUN),
        _event(6, "MapRunFailed", error="States.ExceedToleratedFailureThreshold"),
        _map_run(7, RUN),
        _event(8, "MapRunSucceeded"),
        _event(9, "MapStateExited", name="ExtractionShardMap"),
        _event(10, "TaskStateEntered", name="AssessmentStep"),
        _event(11, "LambdaFunctionScheduled"),
        _event(12, "LambdaFunctionStarted"),
        _event(13, "ExecutionTimedOut", error="States.Timeout", cause="timed out"),
    ]


def test_a_map_run_the_retry_replaced_is_not_where_a_timeout_ended():
    """The reviewer's case: a recovered shard Map Run, then ExecutionTimedOut."""
    events = _timed_out_after_a_retried_shard_map()
    assert terminal_map_run_arn(events) is None
    client = FakeStepFunctions(
        {SHARD_RUN: [_child("s-1", "FAILED")]},
        {child_arn("s-1"): _failed_section_history()},
    )
    assert failed_child(client, events) is None
    assert client.calls == []


def test_a_sibling_maps_later_run_does_not_count_as_a_retry():
    """Concurrent shard Maps share an INLINE history; only the causal chain counts."""
    events = [
        _event(1, "ExecutionStarted"),
        {**_map_run(2, SHARD_RUN), "previousEventId": 1},
        {**_event(3, "MapRunFailed", error="X"), "previousEventId": 2},
        {
            **_event(4, "MapStateEntered", name="ExtractionShardMap"),
            "previousEventId": 1,
        },
        {**_map_run(5, RUN), "previousEventId": 4},
        {**_event(6, "ExecutionFailed", error="X"), "previousEventId": 3},
    ]
    assert terminal_map_run_arn(events) == SHARD_RUN


def test_without_event_links_any_later_map_run_counts_as_a_retry():
    events = [
        {
            "id": 1,
            "type": "MapRunStarted",
            "mapRunStartedEventDetails": {"mapRunArn": RUN},
        },
        {"id": 2, "type": "MapRunFailed", "mapRunFailedEventDetails": {"error": "X"}},
        {
            "id": 3,
            "type": "MapRunStarted",
            "mapRunStartedEventDetails": {"mapRunArn": SHARD_RUN},
        },
    ]
    assert terminal_map_run_arn(events) is None


def test_the_earliest_stopped_of_several_failed_children_is_named():
    rows = [
        {**_child("late", "FAILED"), "stopDate": "2026-12-01T00:00:09Z"},
        {**_child("first", "TIMED_OUT"), "stopDate": "2026-12-01T00:00:02Z"},
        {**_child("tie-b", "FAILED"), "stopDate": "2026-12-01T00:00:05Z"},
    ]
    assert first_failed_child(rows)["name"] == "first"
    assert first_failed_child([]) is None
    histories = {child_arn(r["name"]): _failed_section_history() for r in rows}
    client = FakeStepFunctions({RUN: rows}, histories)
    document = [
        _map_run(1, RUN),
        _event(2, "MapRunFailed", error="States.ExceedToleratedFailureThreshold"),
    ]
    assert failed_child(client, document)["name"] == "first"


def test_a_tie_on_stop_time_goes_to_the_earlier_start_then_the_arn():
    rows = [
        {**_child("b", "FAILED"), "stopDate": "t1", "startDate": "s1"},
        {**_child("a", "FAILED"), "stopDate": "t1", "startDate": "s1"},
        {**_child("c", "FAILED"), "stopDate": "t1", "startDate": "s0"},
    ]
    assert first_failed_child(rows)["name"] == "c"
    assert first_failed_child(rows[:2])["name"] == "a"
