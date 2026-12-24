# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A Step Functions client and histories for a failure inside a DISTRIBUTED Map.

A document of more sections than ``CheckSectionCount`` admits inline runs its
section loop as
``ProcessSectionsDistributed``, whose iterations are child executions (#2498), and a
section's shard Map is DISTRIBUTED on either route. The document's history then ends
on the Map state's ``MapRunFailed`` and a ``Fail`` state, and the task that failed is
in a child's history. The suites for the error analyzer's tools and for the
monitoring timeline read the same shapes, so they are built once here.

:class:`FakeStepFunctions` answers ``DescribeExecution``, ``GetExecutionHistory``
(either direction, paginated, ``maxResults`` honoured), ``ListExecutions`` by
``mapRunArn`` (paginated, ``statusFilter`` honoured) and the history paginator, in
the shapes the service model gives them, and records every call. Event ids run from
one with each ``previousEventId`` pointing at the event before it, as a linear
history's do.
"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, Iterator, List, Optional

PARTITION_PREFIX = "arn:aws:states:us-east-1:123456789012"
STATE_MACHINE = "IDP-PATTERNSTACK-1A2B3C-DocumentProcessingWorkflow"
DOCUMENT_ARN = f"{PARTITION_PREFIX}:execution:{STATE_MACHINE}:doc-run"
SECTION_RUN = (
    f"{PARTITION_PREFIX}:mapRun:{STATE_MACHINE}/ProcessSectionsDistributed:run-one"
)
SECTION_ARN = (
    f"{PARTITION_PREFIX}:execution:{STATE_MACHINE}/ProcessSectionsDistributed:section-7"
)
OTHER_SECTION_ARN = (
    f"{PARTITION_PREFIX}:execution:{STATE_MACHINE}/ProcessSectionsDistributed:section-2"
)
SHARD_RUN = f"{PARTITION_PREFIX}:mapRun:{STATE_MACHINE}/ChildExtractionShardMap:run-two"
RETRIED_SHARD_RUN = (
    f"{PARTITION_PREFIX}:mapRun:{STATE_MACHINE}/ChildExtractionShardMap:run-three"
)
SHARD_ARN = f"{PARTITION_PREFIX}:execution:{STATE_MACHINE}/ChildExtractionShardMap:s-1"
INLINE_SHARD_RUN = (
    f"{PARTITION_PREFIX}:mapRun:{STATE_MACHINE}/ExtractionShardMap:run-four"
)
INLINE_SHARD_ARN = (
    f"{PARTITION_PREFIX}:execution:{STATE_MACHINE}/ExtractionShardMap:s-9"
)

LAMBDA_PREFIX = "arn:aws:lambda:us-east-1:123456789012:function"
OCR_FUNCTION = f"{LAMBDA_PREFIX}:IDP-OCRFunction"
EXTRACTION_FUNCTION = f"{LAMBDA_PREFIX}:IDP-ExtractionFunction"
ASSESSMENT_FUNCTION = f"{LAMBDA_PREFIX}:IDP-AssessmentFunction"
SHARD_FUNCTION = f"{LAMBDA_PREFIX}:IDP-ShardExtractionFunction"

SECTION_REQUEST_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
SHARD_REQUEST_ID = "12345678-90ab-4cde-8f01-234567890abc"
OCR_REQUEST_ID = "99999999-8888-4777-8666-555555555555"

_START = datetime(2026, 3, 1, 10, 0, 0, tzinfo=timezone.utc)


def _detail_key(kind: str) -> Optional[str]:
    if kind.endswith("StateEntered"):
        return "stateEnteredEventDetails"
    if kind.endswith("StateExited"):
        return "stateExitedEventDetails"
    return kind[:1].lower() + kind[1:] + "EventDetails"


def history(*specs: tuple) -> List[Dict[str, Any]]:
    """Events from ``(type,)`` or ``(type, detail)`` specs, oldest first."""
    events: List[Dict[str, Any]] = []
    for index, spec in enumerate(specs, start=1):
        kind = spec[0]
        event: Dict[str, Any] = {
            "id": index,
            "previousEventId": index - 1,
            "timestamp": _START + timedelta(seconds=index),
            "type": kind,
        }
        if len(spec) > 1:
            event[_detail_key(kind)] = dict(spec[1])
        events.append(event)
    return events


def lambda_task(state: str, function: str, outcome: tuple) -> List[tuple]:
    """The events of one Lambda task state invoked by function ARN, to ``outcome``."""
    return [
        ("TaskStateEntered", {"name": state, "input": "{}"}),
        ("LambdaFunctionScheduled", {"resource": function, "input": "{}"}),
        ("LambdaFunctionStarted",),
        outcome,
    ]


def _succeeded_lambda_task(state: str, function: str, request_id: str) -> List[tuple]:
    output = '{"requestId": "' + request_id + '"}'
    return lambda_task(
        state, function, ("LambdaFunctionSucceeded", {"output": output})
    ) + [("TaskStateExited", {"name": state, "output": "{}"})]


def lambda_failure(error: str, request_id: str) -> tuple:
    """A ``LambdaFunctionFailed`` spec whose cause carries the request id."""
    cause = '{"errorMessage": "refused", "requestId": "' + request_id + '"}'
    return ("LambdaFunctionFailed", {"error": error, "cause": cause})


def _map_failure(map_state: str, map_run: str, fail_state: str, error: str) -> list:
    return [
        ("MapStateEntered", {"name": map_state}),
        ("MapRunStarted", {"mapRunArn": map_run}),
        (
            "MapRunFailed",
            {"error": "States.ExceedToleratedFailureThreshold", "cause": "1 failed"},
        ),
        ("MapStateExited", {"name": map_state}),
        ("FailStateEntered", {"name": fail_state}),
        ("ExecutionFailed", {"error": error, "cause": "see the Map Run"}),
    ]


def document_failed_in_section_map() -> List[Dict[str, Any]]:
    """A large document: OCR succeeded, then the DISTRIBUTED section Map failed."""
    return history(
        ("ExecutionStarted", {"input": "{}"}),
        *_succeeded_lambda_task("OCRStep", OCR_FUNCTION, OCR_REQUEST_ID),
        ("PassStateEntered", {"name": "SetSectionCount"}),
        ("PassStateExited", {"name": "SetSectionCount"}),
        ("ChoiceStateEntered", {"name": "CheckSectionCount"}),
        ("ChoiceStateExited", {"name": "CheckSectionCount"}),
        *_map_failure(
            "ProcessSectionsDistributed",
            SECTION_RUN,
            "ProcessSectionsFailed",
            "ProcessSectionsFailed",
        ),
    )


def section_failed_in_extraction() -> List[Dict[str, Any]]:
    """A section child whose extraction Lambda failed."""
    return history(
        ("ExecutionStarted", {"input": "{}"}),
        ("ChoiceStateEntered", {"name": "CheckChildSectionStart"}),
        ("ChoiceStateExited", {"name": "CheckChildSectionStart"}),
        *lambda_task(
            "ChildExtractionStep",
            EXTRACTION_FUNCTION,
            lambda_failure("ValueError", SECTION_REQUEST_ID),
        ),
        ("ExecutionFailed", {"error": "ValueError", "cause": "refused"}),
    )


def section_could_not_invoke_extraction() -> List[Dict[str, Any]]:
    """A section child whose extraction Lambda could not be invoked: a schedule
    failure is emitted instead of ``LambdaFunctionScheduled``, so the history names
    no function, only the state."""
    return history(
        ("ExecutionStarted", {"input": "{}"}),
        ("TaskStateEntered", {"name": "ChildExtractionStep", "input": "{}"}),
        (
            "LambdaFunctionScheduleFailed",
            {"error": "Lambda.AccessDeniedException", "cause": "not authorized"},
        ),
        ("ExecutionFailed", {"error": "Lambda.AccessDeniedException", "cause": "x"}),
    )


def section_failed_in_shard_map() -> List[Dict[str, Any]]:
    """A section child whose shard Map failed, so the cause is one level further."""
    return history(
        ("ExecutionStarted", {"input": "{}"}),
        *_map_failure(
            "ChildExtractionShardMap",
            SHARD_RUN,
            "ChildExtractionShardMapFailed",
            "ChildExtractionShardMapFailed",
        ),
    )


def shard_failed_in_task() -> List[Dict[str, Any]]:
    """A shard child whose optimized ``lambda:invoke`` task timed out."""
    parameters = '{"FunctionName": "' + SHARD_FUNCTION + '"}'
    cause = '{"errorMessage": "timed out", "requestId": "' + SHARD_REQUEST_ID + '"}'
    return history(
        ("ExecutionStarted", {"input": "{}"}),
        ("TaskStateEntered", {"name": "ChildShardExtractionStep"}),
        (
            "TaskScheduled",
            {
                "resource": "invoke",
                "resourceType": "lambda",
                "region": "us-east-1",
                "parameters": parameters,
            },
        ),
        ("TaskStarted", {"resource": "invoke", "resourceType": "lambda"}),
        (
            "TaskFailed",
            {
                "error": "Sandbox.Timedout",
                "cause": cause,
                "resource": "invoke",
                "resourceType": "lambda",
            },
        ),
        ("ExecutionFailed", {"error": "Sandbox.Timedout", "cause": "900s"}),
    )


def section_recovered_its_shard_map_then_failed_assessment() -> List[Dict[str, Any]]:
    """A section child whose shard Map failed once, succeeded on its ``Retry``, and
    whose assessment then failed. The first Map Run still lists a failed shard."""
    return history(
        ("ExecutionStarted", {"input": "{}"}),
        ("MapStateEntered", {"name": "ChildExtractionShardMap"}),
        ("MapRunStarted", {"mapRunArn": SHARD_RUN}),
        (
            "MapRunFailed",
            {"error": "States.ExceedToleratedFailureThreshold", "cause": "1 failed"},
        ),
        ("MapRunStarted", {"mapRunArn": RETRIED_SHARD_RUN}),
        ("MapRunSucceeded",),
        ("MapStateExited", {"name": "ChildExtractionShardMap"}),
        *lambda_task(
            "ChildAssessmentStep",
            ASSESSMENT_FUNCTION,
            lambda_failure("AssessmentError", SECTION_REQUEST_ID),
        ),
        ("ExecutionFailed", {"error": "AssessmentError", "cause": "refused"}),
    )


def document_failed_inline_after_recovered_shard_map() -> List[Dict[str, Any]]:
    """A small document on the INLINE ``ProcessSections``: a shard Map failed once and
    recovered on its ``Retry``, and the section's own extraction then failed. The task
    that failed is in this history, and the recovered Map Run must not be followed."""
    return history(
        ("ExecutionStarted", {"input": "{}"}),
        ("MapStateEntered", {"name": "ProcessSections"}),
        ("MapStateEntered", {"name": "ExtractionShardMap"}),
        ("MapRunStarted", {"mapRunArn": INLINE_SHARD_RUN}),
        (
            "MapRunFailed",
            {"error": "States.ExceedToleratedFailureThreshold", "cause": "1 failed"},
        ),
        ("MapRunStarted", {"mapRunArn": RETRIED_SHARD_RUN}),
        ("MapRunSucceeded",),
        ("MapStateExited", {"name": "ExtractionShardMap"}),
        *lambda_task(
            "ExtractionStep",
            EXTRACTION_FUNCTION,
            lambda_failure("ValueError", SECTION_REQUEST_ID),
        ),
        ("ExecutionFailed", {"error": "ValueError", "cause": "refused"}),
    )


def child(arn: str, status: str = "FAILED") -> Dict[str, Any]:
    """A ``ListExecutions`` row."""
    return {
        "executionArn": arn,
        "name": arn.rsplit(":", 1)[-1],
        "status": status,
        "stateMachineArn": f"{PARTITION_PREFIX}:stateMachine:{STATE_MACHINE}",
        "startDate": _START,
    }


class FakeStepFunctions:
    """A Step Functions client over fixed histories and Map Run children."""

    def __init__(
        self,
        histories: Dict[str, List[Dict[str, Any]]],
        children: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        *,
        statuses: Optional[Dict[str, str]] = None,
        history_page: int = 4,
        list_page: int = 2,
    ):
        self.histories = histories
        self.children = children or {}
        self.statuses = statuses or {}
        self.history_page = history_page
        self.list_page = list_page
        self.calls: List[tuple] = []
        self.exceptions = SimpleNamespace(
            ExecutionDoesNotExist=type("ExecutionDoesNotExist", (Exception,), {})
        )

    def describe_execution(self, executionArn: str) -> Dict[str, Any]:
        self.calls.append(("describe", executionArn))
        return {
            "executionArn": executionArn,
            "status": self.statuses.get(executionArn, "FAILED"),
            "startDate": _START,
            "stopDate": _START + timedelta(minutes=2),
            "input": "{}",
        }

    def get_execution_history(
        self,
        executionArn: str,
        maxResults: int = 1000,
        reverseOrder: bool = False,
        nextToken: Optional[str] = None,
        includeExecutionData: bool = True,
    ) -> Dict[str, Any]:
        self.calls.append(("history", executionArn, reverseOrder, nextToken))
        events = list(self.histories[executionArn])
        if reverseOrder:
            events.reverse()
        size = min(maxResults, self.history_page)
        start = int(nextToken or 0)
        page: Dict[str, Any] = {"events": copy.deepcopy(events[start : start + size])}
        if start + size < len(events):
            page["nextToken"] = str(start + size)
        return page

    def list_executions(
        self,
        mapRunArn: Optional[str] = None,
        statusFilter: Optional[str] = None,
        nextToken: Optional[str] = None,
        maxResults: Optional[int] = None,
        **unexpected: Any,
    ) -> Dict[str, Any]:
        assert not unexpected, f"ListExecutions was called with {unexpected}"
        assert maxResults is None or 1 <= maxResults <= 1000
        assert mapRunArn, "the children of a Map Run are listed by mapRunArn"
        self.calls.append(("list", mapRunArn, statusFilter, nextToken))
        rows = [
            row
            for row in self.children.get(mapRunArn, [])
            if statusFilter is None or row["status"] == statusFilter
        ]
        start = int(nextToken or 0)
        page: Dict[str, Any] = {"executions": rows[start : start + self.list_page]}
        if start + self.list_page < len(rows):
            page["nextToken"] = str(start + self.list_page)
        return page

    def get_paginator(self, name: str) -> Any:
        assert name == "get_execution_history"
        client = self

        class _Paginator:
            def paginate(self, **kwargs: Any) -> Iterator[Dict[str, Any]]:
                token = None
                while True:
                    page = client.get_execution_history(**kwargs, nextToken=token)
                    yield page
                    token = page.get("nextToken")
                    if not token:
                        return

        return _Paginator()

    def list_calls(self) -> List[tuple]:
        return [call for call in self.calls if call[0] == "list"]

    def history_reads(self, arn: str) -> int:
        return sum(1 for call in self.calls if call[0] == "history" and call[1] == arn)


def section_failure_client(**options: Any) -> FakeStepFunctions:
    """The document whose section ``section-7`` failed in its extraction Lambda.

    ``section-2`` is listed too, as ``ABORTED``: what a Map Run does to the children
    still running once one has failed, so it must not be the one read.
    """
    return FakeStepFunctions(
        {
            DOCUMENT_ARN: document_failed_in_section_map(),
            SECTION_ARN: section_failed_in_extraction(),
            OTHER_SECTION_ARN: section_failed_in_extraction(),
        },
        {
            SECTION_RUN: [
                child(OTHER_SECTION_ARN, "ABORTED"),
                child(f"{SECTION_ARN}-ok", "SUCCEEDED"),
                child(SECTION_ARN, "FAILED"),
            ]
        },
        **options,
    )


def shard_failure_client(**options: Any) -> FakeStepFunctions:
    """The document whose section failed on its shard Map, whose shard timed out."""
    return FakeStepFunctions(
        {
            DOCUMENT_ARN: document_failed_in_section_map(),
            SECTION_ARN: section_failed_in_shard_map(),
            SHARD_ARN: shard_failed_in_task(),
        },
        {
            SECTION_RUN: [child(SECTION_ARN)],
            SHARD_RUN: [child(SHARD_ARN)],
        },
        **options,
    )
