# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Step Function tools for document-specific workflow execution analysis.
"""

import logging
from typing import Any, Dict, List, Optional

import boto3
from strands import tool

from idp_common import deployment_env
from idp_common.monitoring.stepfunctions_service import (
    failed_child_execution,
    terminal_map_run_arn,
)
from idp_common.stepfunctions_history import (
    EXECUTION_LEVEL_FAILURE_EVENTS,
    FAILED_CHILD_STATUSES,
    FAILURE_EVENTS,
    TASK_LEVEL_FAILURE_EVENTS,
    failing_state,
    failing_state_is_resolvable,
    failure_detail_key,
    to_chronological,
)

from ...common.caller_context import authorize_document, withholds_stack_traces
from ..config import get_ea_param
from .lambda_tool import last_failed_attempt

logger = logging.getLogger(__name__)

# The vocabulary and the history-reading rule live in `idp_common.stepfunctions_history`
# because the CodeBuild deployment harness needs the same answer and cannot import this
# module (it would pull in `strands`). Two copies of this walk is how #1139 and #1168
# came to be the same defect filed twice. These aliases keep the module-local spelling.
_TASK_LEVEL_FAILURE_EVENTS = TASK_LEVEL_FAILURE_EVENTS
_EXECUTION_LEVEL_FAILURE_EVENTS = EXECUTION_LEVEL_FAILURE_EVENTS
_FAILURE_EVENTS = FAILURE_EVENTS


@tool
@withholds_stack_traces
def analyze_workflow_execution(document_id: str = "") -> Dict[str, Any]:
    """
    Analyze Step Function workflow execution to identify failures and state transitions.

    Performs comprehensive analysis of document processing workflow executions by
    retrieving execution history, analyzing state transitions, identifying failure
    points, and providing actionable recommendations. Essential for troubleshooting
    document processing failures and understanding workflow behavior.

    Use this tool when:
    - Document processing failed and you need workflow analysis
    - Need to understand where in the workflow a failure occurred
    - Investigating workflow performance or timeout issues
    - Analyzing state transitions and execution timeline
    - User reports document processing stuck or failed

    Example usage:
    - "Analyze the workflow execution for document report.pdf"
    - "What went wrong in the Step Function execution for lending_package.pdf?"
    - "Show me the workflow timeline and failure point for document ABC123"
    - "Why did the document processing workflow fail for my_document.pdf?"
    - "Trace the execution flow and identify issues for this document"

    Args:
        document_id: Document filename/S3 object key (e.g., "report.pdf", "lending_package.pdf")

    Returns:
        Dict with keys:
        - execution_status (str): Overall execution status (SUCCEEDED, FAILED, TIMED_OUT, etc.)
        - duration_seconds (float): Total execution duration if completed
        - timeline_analysis (dict): Detailed timeline with state transitions and failure point
        - analysis_summary (str): Human-readable summary of execution and failure
        - recommendations (list): Actionable next steps for investigation

        When a failed execution ended in a Distributed Map — the section loop of a
        document of more sections than `CheckSectionCount` admits inline, or a section's
        shard Map — the step that
        failed ran in a child execution, and ``timeline_analysis["failure_point"]`` is
        that child's: its ``state``, ``details`` (``error``, ``cause``), and also
        ``execution_arn`` (the child's), ``map_run_arn``, ``lambda_function`` and
        ``request_id``, the function and request id to search the logs for.
        ``timeline_analysis["failed_child_execution"]`` then holds the child's
        ``timeline`` and the document's own ``document_failure_point``, or, when no
        child could be read, the ``map_run_arn`` and a ``read_error`` saying why.
    """
    try:
        if not document_id:
            return _build_response(
                execution_status=None,
                analysis_summary="No document ID provided",
                recommendations=[
                    "Use search_cloudwatch_logs or fetch_recent_records for general troubleshooting"
                ],
            )

        # The checks getStepFunctionExecution applies: the execution is the
        # document's own, so the document's scope and Test Studio rules decide.
        authorize_document(document_id)

        # Get execution ARN from document record
        execution_arn = _get_execution_arn_from_document(document_id)
        if not execution_arn:
            return _build_response(
                execution_status=None,
                analysis_summary=f"No execution ARN found for document {document_id}",
                recommendations=[
                    "Use search_cloudwatch_logs for detailed error information",
                    "Verify document exists using fetch_document_record",
                ],
            )

        # Get execution data from Step Functions
        execution_data = _get_execution_data(execution_arn)

        # Analyze timeline and failures
        timeline_analysis = _analyze_execution_timeline(execution_data["events"])

        # Extract execution metadata
        execution_metadata = _extract_execution_metadata(
            execution_data["execution_response"]
        )

        state_unresolved_due_to_truncation = bool(
            execution_data.get("state_unresolved_due_to_truncation")
        )
        if state_unresolved_due_to_truncation:
            timeline_analysis["state_unresolved_due_to_truncation"] = True

        if execution_metadata["status"] in FAILED_CHILD_STATUSES:
            _attach_failed_child(timeline_analysis, execution_data["events"])

        # Build analysis summary
        analysis_summary = _build_analysis_summary(
            execution_metadata["status"],
            timeline_analysis,
            state_unresolved_due_to_truncation,
        )

        # Generate recommendations
        recommendations = _generate_recommendations(
            timeline_analysis, state_unresolved_due_to_truncation
        )

        return _build_response(
            execution_status=execution_metadata["status"],
            duration_seconds=execution_metadata["duration_seconds"],
            timeline_analysis=timeline_analysis,
            analysis_summary=analysis_summary,
            recommendations=recommendations,
        )

    except PermissionError as e:
        return _build_response(
            execution_status=None, analysis_summary=str(e), recommendations=[]
        )
    except Exception as e:
        logger.error(
            f"Error analyzing workflow execution for document {document_id}: {e}"
        )
        return _build_response(
            execution_status=None,
            analysis_summary=f"Failed to analyze workflow execution: {str(e)}",
            recommendations=[
                "Use search_cloudwatch_logs for detailed error information"
            ],
        )


def _get_execution_data(execution_arn: str) -> Dict[str, Any]:
    """
    Retrieve execution details and history from Step Functions.

    The history is requested newest-first and returned newest-first. That order is
    deliberate rather than incidental: a single un-paginated page is capped at 100
    events, and on a long execution the newest 100 are the ones around the failure,
    which is the half worth having. Oldest-first would keep the beginning of the
    workflow and might not reach the failure at all.

    Consumers must therefore not assume chronological order --
    ``_analyze_execution_timeline`` orders the events it is given.

    Pages are followed **backwards from the failure** rather than to the beginning of
    the history. One page is enough to contain the failure event, but the failing
    state's ``StateEntered`` is the earlier of the two and can sit outside it: the
    unified workflow has many dozens of states, and at five to seven events per task
    invocation one run's history passes 100 events comfortably. For a document of more
    sections than `CheckSectionCount` admits inline a section's own steps are not in it:
    the section loop then runs
    as a DISTRIBUTED ``Map``, each section a child execution with a history of its own,
    which :func:`_attach_failed_child` reads. Fetching the
    *whole* history instead would be thousands of events on a large document, most of
    them irrelevant, so the walk stops as soon as the state can be resolved and is
    capped besides.

    ``state_unresolved_due_to_truncation`` reports that the walk stopped **without** being able to
    resolve the state — the cap was reached and more pages remain. It is deliberately
    not "more pages exist": after pagination that is true of almost every large
    execution and would fire the warning on runs whose state was identified perfectly
    well. The flag is read only to explain an unidentified state, so narrowing it to
    exactly that case keeps the explanation and drops the noise.
    """
    stepfunctions_client = boto3.client(
        "stepfunctions", region_name=deployment_env.bound_region()
    )

    execution_response = stepfunctions_client.describe_execution(
        executionArn=execution_arn
    )

    max_pages = get_ea_param("max_stepfunction_history_pages", 10)

    events: List[Dict[str, Any]] = []
    next_token: Optional[str] = None
    resolvable = False
    # A page failed mid-walk. Tracked separately from ``next_token`` so that variable
    # only ever holds a token the service gave us: overloading it with a sentinel
    # string made the two states indistinguishable to a reader, and the sentinel's
    # value was arbitrary while being assigned to a name containing "token", which a
    # secret scanner reads as a hardcoded credential.
    read_incomplete = False

    for page in range(max(1, int(max_pages))):
        kwargs: Dict[str, Any] = {
            "executionArn": execution_arn,
            "maxResults": 100,
            "reverseOrder": True,  # Most recent events first; see the docstring above.
        }
        if next_token:
            kwargs["nextToken"] = next_token
        try:
            history_response = stepfunctions_client.get_execution_history(**kwargs)
        except Exception as exc:  # noqa: BLE001 - any read failure is handled the same
            # Keep what earlier pages gathered rather than losing the analysis.
            #
            # A page beyond the first is only ever fetched BECAUSE page one could not
            # resolve the state, which is precisely the case that used to return a
            # usable partial with a truncation warning. Letting this propagate would
            # turn that into no analysis at all, and the extra pages multiply the
            # chance of hitting a throttle — so the failure would land hardest on the
            # executions this walk exists to serve. The first page is different: with
            # no events at all there is nothing to analyse, so that one propagates.
            if not events:
                raise
            logger.warning(
                "Execution history page %d failed (%s); analysing the %d event(s) "
                "already fetched and reporting the state as unresolved",
                page + 1,
                exc,
                len(events),
            )
            read_incomplete = True  # keeps the unresolved flag true below
            break
        events.extend(history_response.get("events", []))
        next_token = history_response.get("nextToken")

        # Stop as soon as the window explains the failure. Checked after each page
        # rather than by counting events, because how many events back the state sits
        # depends on the shape of the execution, not on a number.
        resolvable = failing_state_is_resolvable(events, more_pages=bool(next_token))
        if resolvable or not next_token:
            break

    return {
        "execution_response": execution_response,
        "events": events,
        "state_unresolved_due_to_truncation": (read_incomplete or bool(next_token))
        and not resolvable,
    }


def _attach_failed_child(
    timeline_analysis: Dict[str, Any], events: List[Dict[str, Any]]
) -> None:
    """Report the step a Distributed Map failure happened in, from the child's history.

    A DISTRIBUTED ``Map`` runs each iteration as a child execution, so when one fails
    the document's own history ends on the Map state's ``MapRunFailed``, then the
    ``Fail`` state the Map's ``Catch`` routes to (``ProcessSectionsFailed``,
    ``ValidatePolicyRulesBySectionFailed``, ``ExtractionShardMapFailed`` and their
    copies). The task that failed, its Lambda function and its request id are only in
    the child's history. This replaces ``failure_point`` with the child's, read by the
    same rule as the document's, adds the child's ``execution_arn`` and
    ``map_run_arn``, and the Lambda function and request id of the child's last failed
    attempt (:func:`~.lambda_tool.last_failed_attempt`).

    Asked only of a history whose terminal failure is a Map Run's
    (:func:`~idp_common.monitoring.stepfunctions_service.terminal_map_run_arn`), so an
    execution that failed in a task of its own is analysed exactly as before and makes
    no further call. Each child history read takes at most
    ``max_stepfunction_history_pages`` pages and the child's timeline is capped at
    ``max_stepfunction_timeline_events``, the same caps as the document's. A child that
    cannot be read leaves the document's reading in place, with the Map Run and the
    reason in ``failed_child_execution``.
    """
    map_run_arn = terminal_map_run_arn(events)
    if map_run_arn is None:
        return

    max_pages = max(1, int(get_ea_param("max_stepfunction_history_pages", 10)))
    try:
        child = failed_child_execution(
            boto3.client("stepfunctions", region_name=deployment_env.bound_region()),
            events,
            max_pages=max_pages,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Could not read the child executions of Map Run %s: %s", map_run_arn, exc
        )
        timeline_analysis["failed_child_execution"] = {
            "map_run_arn": map_run_arn,
            "read_error": str(exc),
        }
        return
    if child is None:
        timeline_analysis["failed_child_execution"] = {
            "map_run_arn": map_run_arn,
            "read_error": "no failed child execution of this Map Run could be read",
        }
        return

    child_timeline = _analyze_execution_timeline(child["events"])
    attempt = last_failed_attempt(child["events"])
    failure_point = dict(child_timeline.get("failure_point") or {})
    failure_point.update(
        {
            "execution_arn": child["executionArn"],
            "map_run_arn": child["mapRunArn"],
            "lambda_function": attempt["function"],
            "request_id": attempt["request_id"],
        }
    )
    timeline_analysis["failed_child_execution"] = {
        "execution_arn": child["executionArn"],
        "map_run_arn": child["mapRunArn"],
        "name": child["name"],
        "status": child["status"],
        "depth": child["depth"],
        "document_failure_point": timeline_analysis.get("failure_point"),
        "timeline": child_timeline.get("timeline", []),
        "last_successful_state": child_timeline.get("last_successful_state"),
    }
    timeline_analysis["failure_point"] = failure_point


def _extract_execution_metadata(execution_response: Dict[str, Any]) -> Dict[str, Any]:
    """
    Extract execution metadata including status and duration.
    """
    execution_status = execution_response.get("status", "UNKNOWN")
    start_date = execution_response.get("startDate")
    stop_date = execution_response.get("stopDate")

    duration_seconds = None
    if start_date and stop_date:
        duration_seconds = (stop_date - start_date).total_seconds()

    return {"status": execution_status, "duration_seconds": duration_seconds}


def _build_analysis_summary(
    execution_status: str,
    timeline_analysis: Dict[str, Any],
    state_unresolved_due_to_truncation: bool = False,
) -> str:
    """
    Build human-readable analysis summary.

    When the state could not be identified and the history walk hit its page cap, the
    summary says so. "at state 'None'" on its own reads as a finding; the two facts
    together read as the measurement limit it actually is.
    """
    analysis_summary = f"Step Function execution {execution_status}"

    if timeline_analysis.get("failure_point"):
        failure_point = timeline_analysis["failure_point"]
        state = failure_point.get("state", "Unknown")
        analysis_summary += f" at state '{state}'"
        if failure_point.get("execution_arn"):
            analysis_summary += f" in child execution {failure_point['execution_arn']}"
        if failure_point.get("details", {}).get("error"):
            analysis_summary += f": {failure_point['details']['error']}"
        if failure_point.get("lambda_function"):
            analysis_summary += f" (Lambda function {failure_point['lambda_function']}"
            if failure_point.get("request_id"):
                analysis_summary += f", request id {failure_point['request_id']}"
            analysis_summary += ")"
        if state is None and state_unresolved_due_to_truncation:
            analysis_summary += (
                " (the failing state could not be identified: the history walk "
                "reached its page limit before finding the transition into it)"
            )

    unread = timeline_analysis.get("failed_child_execution") or {}
    if unread.get("read_error"):
        analysis_summary += (
            f"; the failing step ran in a child execution of Map Run "
            f"{unread['map_run_arn']}, which could not be read ({unread['read_error']})"
        )

    return analysis_summary


def _generate_recommendations(
    timeline_analysis: Dict[str, Any], state_unresolved_due_to_truncation: bool = False
) -> List[str]:
    """
    Generate actionable recommendations based on analysis.
    """
    recommendations = [
        "Check the failure point state for specific error details",
        "Review Lambda function logs if failure occurred in Lambda task",
        "Verify input data format if failure occurred early in workflow",
        "Consider timeout adjustments if execution timed out",
    ]

    if state_unresolved_due_to_truncation:
        recommendations.insert(
            0,
            "The execution history was longer than this tool reads, so an "
            "unidentified state means the walk did not reach the transition into it "
            "rather than that no state failed -- inspect the full execution history "
            "in the console",
        )

    child = timeline_analysis.get("failed_child_execution") or {}
    if child.get("read_error"):
        recommendations.insert(
            0,
            f"The failing step ran in a child execution of Map Run "
            f"{child['map_run_arn']}: list that Map Run's failed executions in the "
            "Step Functions console and read the failed one's history",
        )
    elif child.get("execution_arn"):
        failure_point = timeline_analysis.get("failure_point") or {}
        function = failure_point.get("lambda_function")
        if function:
            request_id = failure_point.get("request_id")
            recommendations.insert(
                0,
                f"Search the CloudWatch logs of Lambda function {function}"
                + (f" for request id {request_id}" if request_id else ""),
            )
        recommendations.insert(
            0,
            f"The failing step ran in child execution {child['execution_arn']} of a "
            "Distributed Map; its full history is in the Step Functions console",
        )

    return recommendations


def _build_response(
    execution_status: Optional[str],
    duration_seconds: Optional[float] = None,
    timeline_analysis: Optional[Dict[str, Any]] = None,
    analysis_summary: str = "",
    recommendations: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Build unified workflow analysis response with logging.
    """
    response = {
        "execution_status": execution_status,
        "duration_seconds": duration_seconds,
        "timeline_analysis": timeline_analysis or {},
        "analysis_summary": analysis_summary,
        "recommendations": recommendations or [],
    }

    logger.info(f"Workflow analysis response: {response}")
    return response


#: Error text for a failure event that carries no ``error`` of its own. Anything not
#: named here reports its own event type, which is more use than a generic string and
#: cannot go stale as the shared vocabulary grows.
_ERROR_WHEN_ABSENT = {
    "ExecutionFailed": "Unknown execution error",
    "TaskFailed": "Unknown task error",
    "LambdaFunctionFailed": "Lambda function failed",
}

#: Likewise for ``cause``. The timeout wording is kept because it is what an operator has
#: been reading for these events.
_CAUSE_WHEN_ABSENT = {
    "ExecutionTimedOut": "Execution exceeded timeout limit",
    "TaskTimedOut": "Execution exceeded timeout limit",
    "LambdaFunctionTimedOut": "Execution exceeded timeout limit",
    "ActivityTimedOut": "Execution exceeded timeout limit",
}


def _extract_failure_details(event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Failure parser: Extracts detailed error information from Step Function events.

    Extract detailed failure information from Step Function execution events.

    Parses different types of failure events to extract error messages, causes,
    and resource information for comprehensive failure analysis.

    Args:
        event: Step Function execution event dictionary

    Returns:
        Dict containing failure details or None if event is not a failure
    """
    event_type = event.get("type", "")

    if event_type not in _FAILURE_EVENTS:
        return None

    # The detail member is DERIVED from the event type rather than matched by a chain of
    # `if`s over the types this function's author had in mind. That chain named three types
    # and caught the rest of the timeouts with `"TimedOut" in event_type`, reading only the
    # execution and task timeout members — so it covered the five-type vocabulary it was
    # written against, and would have covered **seven** of the fifteen this module now
    # matches on, two of those seven reading the wrong detail member and reporting a
    # hardcoded placeholder cause. The other eight would have returned `{}`, which is falsy,
    # so the caller would drop them and report a failing state with no failure point beside
    # it — two answers about one execution disagreeing, which is the defect class #1185 was
    # filed for. Widening the shared vocabulary and deriving the key here are therefore one
    # change: the chain could not have survived the widening.
    detail = event.get(failure_detail_key(event_type), {})
    if not isinstance(detail, dict):
        detail = {}

    details: Dict[str, Any] = {
        "error": detail.get("error") or _ERROR_WHEN_ABSENT.get(event_type, event_type),
        "cause": detail.get("cause")
        or _CAUSE_WHEN_ABSENT.get(event_type, "No cause provided"),
    }

    # The resource names the Lambda or service that failed, which is what selects the log
    # group to look in next. Reported whenever the event carries one; `TaskFailed` keeps
    # its placeholder because a caller reads that key unconditionally.
    if detail.get("resource"):
        details["resource"] = detail["resource"]
    elif event_type == "TaskFailed":
        details["resource"] = "Unknown resource"

    return details


def _get_execution_arn_from_document(document_id: str) -> Optional[str]:
    """
    Get execution ARN from document record using fetch_document_record.
    """
    from .dynamodb_tool import fetch_document_record

    try:
        doc_response = fetch_document_record(document_id)

        if not doc_response.get("document_found"):
            logger.warning(f"Document {document_id} not found in tracking table")
            return None

        document = doc_response.get("document", {})
        execution_arn = document.get("WorkflowExecutionArn") or document.get(
            "ExecutionArn"
        )

        if not execution_arn:
            logger.warning(
                f"No execution ARN found in document record for {document_id}"
            )
            return None

        return execution_arn

    except Exception as e:
        logger.error(f"Error retrieving execution ARN for document {document_id}: {e}")
        return None


def _analyze_execution_timeline(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Analyze Step Function execution timeline to identify failure patterns and state transitions.
    Processes execution events chronologically to build a timeline of state transitions
    and identify the exact point of failure with context.

    Events may arrive in either direction -- the caller fetches them newest-first so
    that a capped page covers the failure -- and are ordered oldest-first here.

    The failure reported is the **last** one in the history, not the first. Retries
    mean an execution can survive several failure events, and the terminal one is the
    only one that explains why it ended.

    Which state that failure is attributed to is decided by
    :func:`idp_common.stepfunctions_history.failing_state`, not here. That rule is
    shared with the CodeBuild deployment harness, which needs the same answer and had
    reached the same wrong one independently (#1139, #1168); its docstring carries the
    history shape that makes the wrong answer look right, and the concurrent-``Map``
    caveat that still applies to the answer this returns.

    Args:
        events: List of Step Function execution events, in either direction

    Returns:
        Dict containing timeline analysis, failure point, and state information
    """
    if not events:
        return {"error": "No execution events available"}

    events = to_chronological(events)

    max_timeline_events = get_ea_param("max_stepfunction_timeline_events", 50)

    timeline = []
    failure_point = None
    last_successful_state = None
    # Which state the terminal failure is attributable to, decided by the shared rule
    # in `idp_common.stepfunctions_history` rather than by this loop. It is NOT the last
    # state entered: on a caught failure that is the `Catch` handler the workflow moved
    # into, and the whole point of the rule is to keep the two apart (#1139, #1168). The
    # module docstring there carries the history shape and the concurrent-`Map` caveat.
    attributed_failing_state = failing_state(events)

    for event in events:
        timestamp = event.get("timestamp")
        event_type = event.get("type", "")

        # Track state transitions. The history API prefixes every transition with
        # the state's own type -- TaskStateEntered, ChoiceStateEntered,
        # MapStateExited and six more -- and never emits a bare "StateEntered";
        # that spelling belongs to the *detail* field, stateEnteredEventDetails.
        # Matching the suffix covers all of them, including any the service adds.
        if event_type.endswith("StateEntered"):
            state_name = event.get("stateEnteredEventDetails", {}).get(
                "name", "Unknown"
            )
            timeline.append(
                {
                    "timestamp": timestamp,
                    "event": f"Entered state: {state_name}",
                    "state": state_name,
                }
            )
            last_successful_state = state_name

        elif event_type.endswith("StateExited"):
            state_name = event.get("stateExitedEventDetails", {}).get("name", "Unknown")
            timeline.append(
                {
                    "timestamp": timestamp,
                    "event": f"Exited state: {state_name}",
                    "state": state_name,
                }
            )

        # Identify the failure point. The LAST failure in the walk wins, not the
        # first: the workflow retries throttles, service exceptions and timeouts in
        # 25 places, so a recovered attempt leaves a TaskFailed in the history that
        # the execution went on to survive. Reporting the earliest one names a state
        # that succeeded and an error nobody needs to act on. The terminal failure is
        # the one the execution actually ended on, and because ExecutionFailed is the
        # last event of a failed execution, taking the last failure prefers it
        # naturally.
        failure_details = _extract_failure_details(event)
        if failure_details:
            # The state and the error text come from DIFFERENT events, deliberately:
            # the error from the terminal failure (the one that explains why the
            # execution ended), the state from the last task-level failure. Pairing the
            # terminal event's error with the state that actually did the failing is
            # what an operator needs to pick a log group.
            failure_point = {
                "timestamp": timestamp,
                "event_type": event_type,
                "state": attributed_failing_state,
                "details": failure_details,
            }

    return {
        "timeline": timeline[-max_timeline_events:],
        "failure_point": failure_point,
        "last_successful_state": last_successful_state,
    }
