# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Each Error Analyzer tool that returns log, execution, record or trace text shows
stack frames to an Admin only, as ``getStepFunctionExecution`` does.

Every case feeds the tool data holding the frames of two source files, then runs it
as a Viewer, an Author and an Admin. The non-Admins get the error type and message
and no frame; the Admin gets every frame. Authorization is stubbed here: who may run
each tool is tested in ``test_caller_limits.py``.
"""

from __future__ import annotations

import io
import json
from contextlib import ExitStack
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Tuple
from unittest.mock import MagicMock, patch

import pytest

from idp_common.agents.common.caller_context import caller_scope
from idp_common.agents.error_analyzer.tools import (
    analyze_document_trace,
    analyze_workflow_execution,
    fetch_document_record,
    fetch_recent_records,
    retrieve_document_context,
    search_cloudwatch_logs,
    search_performance_issues,
)

pytestmark = pytest.mark.unit

TOOLS = "idp_common.agents.error_analyzer.tools"
FRAME_PATHS = ("/var/task/index.py", "/opt/python/idp_common/x.py")
PY_TRACE = (
    "Traceback (most recent call last):\n"
    f'  File "{FRAME_PATHS[0]}", line 42, in handler\n'
    "    result = process(event)\n"
    f'  File "{FRAME_PATHS[1]}", line 7, in process\n'
    '    raise ValueError("bad page")\n'
    "ValueError: bad page"
)
LAMBDA_CAUSE = json.dumps(
    {
        "errorMessage": "bad page",
        "errorType": "ValueError",
        "requestId": "r-1",
        "stackTrace": [
            f'  File "{FRAME_PATHS[0]}", line 42, in handler\n',
            f'  File "{FRAME_PATHS[1]}", line 7, in process\n',
        ],
    }
)
EXECUTION_ARN = (
    "arn:aws:states:us-east-1:111122223333:execution:Stack-DocumentProcessingWorkflow:x"
)

ADMIN = {"cognito:groups": ["Admin"], "sub": "admin-sub"}
OTHER_ROLES = {
    "Viewer": {"cognito:groups": ["Viewer"], "sub": "viewer-sub"},
    "Author": {"cognito:groups": ["Author"], "sub": "author-sub"},
}


def _default(name: str, default: Any) -> Any:
    return default


def _record() -> Dict[str, Any]:
    return {
        "PK": "doc#a.pdf",
        "SK": "none",
        "ObjectKey": "a.pdf",
        "ObjectStatus": "FAILED",
        "Errors": [PY_TRACE],
    }


def _cloudwatch_logs(stack: ExitStack) -> Any:
    mod = f"{TOOLS}.cloudwatch_tool"
    stack.enter_context(patch(f"{mod}.authorize_stack_wide_read"))
    stack.enter_context(patch(f"{mod}._get_stack_name", return_value="Stack"))
    stack.enter_context(
        patch(
            f"{mod}._get_params",
            return_value={
                "lookback_hours": 24,
                "max_log_events": 10,
                "max_log_groups": 20,
                "max_log_message_length": 4000,
                "settings_cache_ttl_seconds": 300,
            },
        )
    )
    events = [
        {"message": "[ERROR] ValueError: bad page\n" + PY_TRACE},
        {"message": json.dumps({"level": "ERROR", "exception": PY_TRACE})},
    ]
    stack.enter_context(
        patch(
            f"{mod}.search_stack_wide",
            return_value={
                "total_events": 2,
                "log_groups_searched": 1,
                "all_results": [{"log_group": "/Stack/lambda/F", "events": events}],
            },
        )
    )
    return search_cloudwatch_logs()


def _performance_issues(stack: ExitStack) -> Any:
    mod = f"{TOOLS}.cloudwatch_tool"
    stack.enter_context(patch(f"{mod}.authorize_stack_wide_read"))
    stack.enter_context(patch(f"{mod}._get_stack_name", return_value="Stack"))
    stack.enter_context(
        patch(
            f"{mod}._get_params",
            return_value={
                "lookback_hours": 24,
                "max_log_events": 10,
                "max_log_groups": 20,
                "max_log_message_length": 4000,
                "settings_cache_ttl_seconds": 300,
            },
        )
    )
    stack.enter_context(
        patch(f"{mod}.get_stack_log_groups", return_value=[{"name": "/Stack/lambda/F"}])
    )
    stack.enter_context(
        patch(f"{mod}.prioritize_performance_log_groups", side_effect=lambda g: g)
    )
    stack.enter_context(
        patch(
            f"{mod}.search_log_group",
            return_value={
                "events_found": 1,
                "events": [{"message": "timeout reading page\n" + PY_TRACE}],
            },
        )
    )
    return search_performance_issues(issue_type="timeout")


def _document_record(stack: ExitStack) -> Any:
    mod = f"{TOOLS}.dynamodb_tool"
    table = MagicMock()
    table.get_item.return_value = {"Item": _record()}
    stack.enter_context(patch(f"{mod}.authorize_document"))
    stack.enter_context(
        patch(f"{mod}._get_tracking_table", return_value=(table, "tracking"))
    )
    return fetch_document_record("a.pdf")


def _recent_records(stack: ExitStack) -> Any:
    mod = f"{TOOLS}.dynamodb_tool"
    stack.enter_context(patch(f"{mod}.authorize_stack_wide_read"))
    stack.enter_context(
        patch(f"{mod}._get_tracking_table", return_value=(MagicMock(), "tracking"))
    )
    stack.enter_context(
        patch(f"{mod}._query_documents_by_time", return_value=[_record()])
    )
    return fetch_recent_records(date="2026-12-27", hours_back=1)


def _document_context(stack: ExitStack) -> Any:
    mod = f"{TOOLS}.lambda_tool"
    payload = {
        "status": "FAILED",
        "processingDetail": {
            "executionArn": EXECUTION_ARN,
            "events": [
                {
                    "id": 1,
                    "type": "LambdaFunctionFailed",
                    "lambdaFunctionFailedEventDetails": {
                        "error": "ValueError",
                        "cause": LAMBDA_CAUSE,
                    },
                }
            ],
        },
    }
    client = MagicMock()
    client.invoke.return_value = {
        "Payload": io.BytesIO(json.dumps(payload).encode("utf-8"))
    }
    stack.enter_context(patch(f"{mod}.authorize_document"))
    stack.enter_context(patch(f"{mod}.boto3.client", return_value=client))
    stack.enter_context(patch(f"{mod}.get_lookup_function_name", return_value="L"))
    stack.enter_context(patch(f"{mod}._failed_child_context", return_value=None))
    return retrieve_document_context("a.pdf")


def _workflow_execution(stack: ExitStack) -> Any:
    mod = f"{TOOLS}.stepfunction_tool"
    now = datetime(2026, 12, 27, tzinfo=timezone.utc)
    events: List[Dict[str, Any]] = [
        {
            "id": 1,
            "timestamp": now,
            "type": "TaskStateEntered",
            "stateEnteredEventDetails": {"name": "Extraction"},
        },
        {
            "id": 2,
            "timestamp": now,
            "type": "LambdaFunctionFailed",
            "lambdaFunctionFailedEventDetails": {
                "error": "ValueError",
                "cause": LAMBDA_CAUSE,
            },
        },
        {
            "id": 3,
            "timestamp": now,
            "type": "ExecutionFailed",
            "executionFailedEventDetails": {
                "error": "ValueError",
                "cause": LAMBDA_CAUSE,
            },
        },
    ]
    stack.enter_context(patch(f"{mod}.authorize_document"))
    stack.enter_context(patch(f"{mod}.get_ea_param", side_effect=_default))
    stack.enter_context(
        patch(f"{mod}._get_execution_arn_from_document", return_value=EXECUTION_ARN)
    )
    stack.enter_context(
        patch(
            f"{mod}._get_execution_data",
            return_value={
                "events": events,
                "execution_response": {
                    "status": "FAILED",
                    "startDate": now,
                    "stopDate": now,
                },
            },
        )
    )
    stack.enter_context(patch(f"{mod}._attach_failed_child"))
    return analyze_workflow_execution("a.pdf")


def _document_trace(stack: ExitStack) -> Any:
    mod = f"{TOOLS}.xray_tool"
    segment = {
        "id": "s1",
        "name": "Extraction",
        "start_time": 1.0,
        "end_time": 2.0,
        "error": True,
        "cause": {
            "exceptions": [
                {
                    "id": "e1",
                    "message": "bad page",
                    "type": "ValueError",
                    "stack": [
                        {"path": FRAME_PATHS[0], "line": 42, "label": "handler"},
                        {"path": FRAME_PATHS[1], "line": 7, "label": "process"},
                    ],
                }
            ]
        },
    }
    stack.enter_context(patch(f"{mod}.authorize_document"))
    stack.enter_context(patch(f"{mod}.get_ea_param", side_effect=_default))
    stack.enter_context(patch(f"{mod}.boto3.client", return_value=MagicMock()))
    stack.enter_context(
        patch(f"{mod}._find_trace_id_for_document", return_value="1-abc")
    )
    stack.enter_context(
        patch(
            f"{mod}._get_trace_segments",
            return_value=[{"Id": "s1", "Document": json.dumps(segment)}],
        )
    )
    return analyze_document_trace("a.pdf")


#: Each tool, run against data holding the frames of both FRAME_PATHS, and the text
#: of the error it must still show a non-Admin.
CASES: List[Tuple[str, Callable[[ExitStack], Any], str]] = [
    ("search_cloudwatch_logs", _cloudwatch_logs, "ValueError: bad page"),
    ("search_performance_issues", _performance_issues, "ValueError: bad page"),
    ("fetch_document_record", _document_record, "ValueError: bad page"),
    ("fetch_recent_records", _recent_records, "ValueError: bad page"),
    ("retrieve_document_context", _document_context, "bad page"),
    ("analyze_workflow_execution", _workflow_execution, "bad page"),
    ("analyze_document_trace", _document_trace, "bad page"),
]


def _run(case: Callable[[ExitStack], Any], claims: Dict[str, Any]) -> str:
    with ExitStack() as stack, caller_scope(claims):
        return json.dumps(case(stack), default=str)


@pytest.mark.parametrize("role", sorted(OTHER_ROLES))
@pytest.mark.parametrize("name,case,error", CASES, ids=[c[0] for c in CASES])
def test_a_non_admin_gets_the_error_and_no_frames(name, case, error, role):
    text = _run(case, OTHER_ROLES[role])
    for path in FRAME_PATHS:
        assert path not in text, f"{name} showed a {role} the frame {path}"
    assert "line 42" not in text
    assert "stackTrace" not in text
    assert error in text, f"{name} lost the error itself for a {role}"


def _cut_inside_the_second_frame(message: str) -> int:
    """The length that cuts ``message`` inside the path of its second frame."""
    return message.index("/opt/python/") + len("/opt/python/idp_")


@pytest.mark.parametrize("role", sorted(OTHER_ROLES))
@pytest.mark.parametrize(
    "message",
    [
        "[ERROR] ValueError: bad page\n" + PY_TRACE,
        json.dumps({"level": "ERROR", "exception": PY_TRACE}),
    ],
    ids=["plain", "json"],
)
def test_a_log_line_cut_inside_a_frame_keeps_no_part_of_its_path(message, role):
    """The tool truncates each message to ``max_log_message_length`` before its
    output is redacted, so the last frame can arrive cut inside its path."""
    from idp_common.monitoring.cloudwatch_logs_service import _truncate_message

    mod = f"{TOOLS}.cloudwatch_tool"
    max_length = _cut_inside_the_second_frame(message)

    def search(**kwargs: Any) -> Dict[str, Any]:
        cut = _truncate_message(message, kwargs["log_message_max_length"])
        return {
            "total_events": 1,
            "log_groups_searched": 1,
            "all_results": [
                {"log_group": "/Stack/lambda/F", "events": [{"message": cut}]}
            ],
        }

    with ExitStack() as stack, caller_scope(OTHER_ROLES[role]):
        stack.enter_context(patch(f"{mod}.authorize_stack_wide_read"))
        stack.enter_context(patch(f"{mod}._get_stack_name", return_value="Stack"))
        stack.enter_context(
            patch(
                f"{mod}._get_params",
                return_value={
                    "lookback_hours": 24,
                    "max_log_events": 10,
                    "max_log_groups": 20,
                    "max_log_message_length": max_length,
                    "settings_cache_ttl_seconds": 300,
                },
            )
        )
        stack.enter_context(patch(f"{mod}.search_stack_wide", side_effect=search))
        text = json.dumps(search_cloudwatch_logs(), default=str)

    assert "[truncated]" in text, "the case did not reach the truncation"
    assert "/opt/python" not in text
    assert FRAME_PATHS[0] not in text


@pytest.mark.parametrize("name,case,error", CASES, ids=[c[0] for c in CASES])
def test_an_admin_gets_every_frame(name, case, error):
    text = _run(case, ADMIN)
    for path in FRAME_PATHS:
        assert path in text, f"{name} withheld the frame {path} from an Admin"
    assert error in text
