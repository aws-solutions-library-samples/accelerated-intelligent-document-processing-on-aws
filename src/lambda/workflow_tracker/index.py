# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import copy
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import boto3
import status_event
from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError, ReadTimeoutError

from idp_common.docs_service import (
    create_document_service,  # type: ignore[import-untyped]
)
from idp_common.document_versions import (  # type: ignore[import-untyped]
    build_run_id,
    run_started_at,
    snapshot_output_versions,
)
from idp_common.models import (  # type: ignore[import-untyped]
    Document,
    Page,
    Section,
    Status,
    document_wrapper_status,
    terminal_document_status,
)
from idp_common.stored_pages import (
    is_item_size_error,  # type: ignore[import-untyped]
)
from idp_common.utils.log_sanitizer import (
    sanitize_event_for_logging,  # type: ignore[import-untyped]
)
from idp_common.utils.metering import (  # type: ignore[import-untyped]
    cumulative_metering,
    merge_metering_data,
    subtract_metering,
)

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
logging.getLogger("idp_common.bedrock.client").setLevel(
    os.environ.get("BEDROCK_LOG_LEVEL", os.environ.get("LOG_LEVEL", "INFO"))
)
# Get LOG_LEVEL from environment variable with INFO as default

METRIC_NAMESPACE = os.environ["METRIC_NAMESPACE"]
STACK_NAME = os.environ.get("STACK_NAME")
REPORTING_BUCKET = os.environ.get("REPORTING_BUCKET")
SAVE_REPORTING_FUNCTION_NAME = os.environ.get("SAVE_REPORTING_FUNCTION_NAME")
OUTPUT_BUCKET = os.environ.get("OUTPUT_BUCKET")
DATA_RETENTION_IN_DAYS = int(os.environ.get("DATA_RETENTION_IN_DAYS", "365"))
# Document version history (run records + S3 version manifests). On by
# default; set DOCUMENT_VERSIONING_ENABLED=false to skip run-record creation.
DOCUMENT_VERSIONING_ENABLED = (
    os.environ.get("DOCUMENT_VERSIONING_ENABLED", "true").lower() == "true"
)

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.service_resource import Table
else:
    Table = object

# The function's timeout is 30 s, and botocore's default read timeout is 60 s, so
# one hung call could outlast the invocation before the counter decrement and the
# status event run. Every client here gets explicit per-attempt timeouts, which
# bound one attempt, not one call: the retry settings are left at their
# defaults, and the tracking-table client keeps the library's six attempts, so a
# call against an endpoint that accepts connections and never answers can still
# take most of the invocation. The reporting and status-event calls are each held
# to one attempt, the reporting one also to the remaining time (#2979).
_CLIENT_CONFIG = BotoConfig(connect_timeout=3, read_timeout=5)
dynamodb = boto3.resource("dynamodb", config=_CLIENT_CONFIG)
# TransactWriteItems exists only on the client, not the resource/Table API.
dynamodb_client = boto3.client("dynamodb", config=_CLIENT_CONFIG)
cloudwatch = boto3.client("cloudwatch", config=_CLIENT_CONFIG)
s3 = boto3.client("s3", config=_CLIENT_CONFIG)
# Asynchronous invokes only (the circuit-breaker broadcast); the synchronous
# reporting call uses `_reporting_lambda_client`.
lambda_client = boto3.client("lambda", config=_CLIENT_CONFIG)
sns = boto3.client("sns", config=_CLIENT_CONFIG)

#: Time the synchronous SaveReportingData call leaves for what runs after it: the
#: status event (which starts no attempt with less than ``status_event.RESERVE_MS``
#: left), the run record, the metrics and the counter decrement.
REPORTING_RESERVE_MS = status_event.RESERVE_MS + 3000
#: The shortest read timeout worth waiting with; with less time than this left
#: above the reserve, the report is handed over without waiting for the answer
#: (`_hand_over_reporting`).
REPORTING_MIN_READ_SECONDS = 2
#: The longest read timeout the reporting call gets, when the invocation's
#: remaining time is unknown or ample.
REPORTING_MAX_READ_SECONDS = 15
_REPORTING_CLIENTS: Dict[int, Any] = {}


def _reporting_read_timeout(remaining_ms: Any) -> Optional[int]:
    """Whole seconds the reporting call may wait for its response, or None when
    the invocation has too little time left to wait for it."""
    if remaining_ms is None:
        return REPORTING_MAX_READ_SECONDS
    try:
        left = int(remaining_ms())
    except (AttributeError, TypeError, ValueError):
        return REPORTING_MAX_READ_SECONDS
    budget = (left - REPORTING_RESERVE_MS) // 1000
    if budget < REPORTING_MIN_READ_SECONDS:
        return None
    return int(min(budget, REPORTING_MAX_READ_SECONDS))


def _reporting_lambda_client(read_timeout_s: int) -> Any:
    """A Lambda client for the synchronous reporting call, with ``read_timeout_s``.

    No SDK retries: a retried read timeout would invoke SaveReportingData a second
    time for the same run. One client per timeout value, kept for warm starts.
    """
    if read_timeout_s not in _REPORTING_CLIENTS:
        _REPORTING_CLIENTS[read_timeout_s] = boto3.client(
            "lambda",
            config=BotoConfig(
                connect_timeout=2,
                read_timeout=read_timeout_s,
                # `total_max_attempts`, not `max_attempts`: botocore reads the
                # latter as a retry count, so 1 there means two attempts.
                retries={"total_max_attempts": 1, "mode": "standard"},
            ),
        )
    return _REPORTING_CLIENTS[read_timeout_s]


# The status-change event (status_event.py). Short timeouts and no SDK retries:
# its own bounded loop retries it, within the invocation's remaining time.
events = boto3.client(
    "events",
    config=BotoConfig(
        connect_timeout=2,
        read_timeout=4,
        # `total_max_attempts`: `max_attempts: 1` would allow one retry.
        retries={"total_max_attempts": 1, "mode": "standard"},
    ),
)
# The tracking-table writes, with the library's retries for this table
# (`idp_common.aws_retry.DYNAMODB_RETRY_CONFIG`) and the timeouts above.
document_service = create_document_service(
    client_config=BotoConfig(
        connect_timeout=3,
        read_timeout=5,
        retries={"mode": "standard", "total_max_attempts": 6},
    )
)

# Review queues (idp_common.review_queues): no store when HITL_TABLE_NAME
# is unset, in which case no run is treated as a review run. The store is built
# on first use and creates no AWS client until it is queried.
_REVIEW_STORE_CACHE: Dict[str, Any] = {}


def review_store():
    if "store" not in _REVIEW_STORE_CACHE:
        if os.environ.get("HITL_TABLE_NAME"):
            from idp_common.review_queues.store import (
                create_review_store,  # type: ignore[import-untyped]
            )

            _REVIEW_STORE_CACHE["store"] = create_review_store()
        else:
            _REVIEW_STORE_CACHE["store"] = None
    return _REVIEW_STORE_CACHE["store"]


# The document history (the tracking table): every finished run is recorded there.
# Built on first use; None when neither DOCUMENT_HISTORY_TABLE nor TRACKING_TABLE
# is set, and nothing is recorded.
_HISTORY_STORE_CACHE: Dict[str, Any] = {}


def history_store():
    if "store" not in _HISTORY_STORE_CACHE:
        from idp_common.document_history import (
            history_store_from_env,  # type: ignore[import-untyped]
        )

        _HISTORY_STORE_CACHE["store"] = history_store_from_env()
    return _HISTORY_STORE_CACHE["store"]


def _history_store_or_none():
    """``history_store()``, or None when it cannot be built: the history is best
    effort, so it never fails a run's terminal handling."""
    try:
        return history_store()
    except Exception as e:  # noqa: BLE001 — see the docstring
        logger.warning(f"The document history is not available: {e}")
        return None


def record_run_finished(
    document: Any,
    object_key: str,
    workflow_status: str,
    execution_arn: Optional[str],
    *,
    stop_date: Optional[int] = None,
    run_id: Optional[str] = None,
    run_kind: Optional[str] = None,
    outcome: Optional[str] = None,
) -> None:
    """Record ``run_finished`` in the document history: one per execution (keyed
    on its ARN, stamped with its ``stopDate``), whatever its status. ``run_kind``
    and ``outcome`` are those of the run record (see ``run_record_labels``).
    Never raises."""
    if not execution_arn:
        return
    try:
        # Inside the try: building the store imports and reads the environment,
        # and a failure there must not fail tracking either.
        store = history_store()
        if store is None:
            return
        from idp_common.document_history import (
            DocumentHistoryEntry,  # type: ignore[import-untyped]
        )

        status = getattr(document, "status", None)
        details: Dict[str, Any] = {
            "status": workflow_status,
            "document_status": getattr(status, "value", status),
            "config_version": getattr(document, "config_version", None),
        }
        if run_id:
            details["run_id"] = run_id
        if run_kind:
            details["run_kind"] = run_kind
        if outcome:
            details["outcome"] = outcome
        store.record(
            DocumentHistoryEntry.new(
                object_key,
                "run_finished",
                source="run",
                source_id=execution_arn,
                run_id=run_id,
                details={k: v for k, v in details.items() if v is not None},
                now_ms=stop_date,
            )
        )
    except Exception as e:  # noqa: BLE001 — history never fails tracking
        logger.warning(f"Could not record the finished run in the history: {e}")


# The run a routing rule's run_from outcome asks for
# (idp_common.run_plan.routing_rerun): queued here, once the run that asked for it
# has ended and this function has written its tracking row. Built on first use.
_RERUN_SENDER_CACHE: Dict[str, Any] = {}


def rerun_sender():
    """The ``RoutingRerunSender``, built once. Without the document history it still
    queues runs and records nothing, and it is not kept, so a later event tries the
    history again."""
    if "sender" not in _RERUN_SENDER_CACHE:
        from idp_common.config.configuration_manager import (
            ConfigurationManager,  # type: ignore[import-untyped]
        )
        from idp_common.run_plan.routing_rerun import (
            RoutingRerunSender,  # type: ignore[import-untyped]
        )

        sender = RoutingRerunSender(
            document_service=document_service,
            sqs_client=boto3.client("sqs", config=_CLIENT_CONFIG),
            queue_url=os.environ["QUEUE_URL"],
            s3=s3,
            input_bucket=INPUT_BUCKET,
            output_bucket=OUTPUT_BUCKET or "",
            working_bucket=os.environ.get("WORKING_BUCKET"),
            config_manager=ConfigurationManager(),
            history_store=_history_store_or_none(),
        )
        if "store" not in _HISTORY_STORE_CACHE:
            return sender
        _RERUN_SENDER_CACHE["sender"] = sender
    return _RERUN_SENDER_CACHE["sender"]


#: The processing issue of a document whose run ended for a routing rule's
#: run_from outcome with a request the tracker cannot read.
_UNREADABLE_MESSAGE = (
    "A routing rule asked to run the document again, and the request it left "
    "cannot be read, so the run was not queued. Reprocess the document."
)


def queue_routing_rerun(
    updated_doc: Any,
    object_key: str,
    request: Any,
    execution_arn: Optional[str],
    *,
    run_id: Optional[str],
    stop_date: Optional[int],
) -> Optional[Status]:
    """Queue the run a routing rule asked for, after this run's own writes.

    Returns the final status the document ended in when that run will not come
    (FAILED or ABORTED), else None.

    A refusal (the profile changed since the routing step checked it) fails the
    document with the reason, so it does not stay queued for a run that never
    comes; it can be reprocessed. An abort that landed first stands: nothing is
    queued and the document stays ABORTED. Either way a /Jobs API file is
    finished with the document's status. Any other failure raises, so
    EventBridge delivers the event again: the request's routing record is still
    on the row, so the row write is repeated, and the message names its
    execution after this one, so no second run starts.
    """
    from idp_common.run_plan.routing_rerun import (  # type: ignore[import-untyped]
        RerunAborted,
        RerunRefused,
        RerunSuperseded,
        drop_record,
        rerun_token,
    )

    try:
        rerun_sender().send(
            object_key,
            request,
            execution_arn=execution_arn or "",
            run_id=run_id,
            at_ms=stop_date,
        )
    except RerunRefused as refusal:
        logger.error(
            f"A routing rule could not run {object_key} again from "
            f"{request.start_at} under '{request.profile}' ({refusal.code}); "
            "failing the document"
        )
        _emit_event_metric("RoutingRerunRefused")
        final_status = fail_routing_rerun(
            object_key,
            code="routing_rerun_refused",
            message=(
                f"A routing rule asked to run the document again from "
                f"{request.start_at} under the profile '{request.profile}', "
                f"and it cannot: {refusal.message} Reprocess the document."
            ),
            reason=refusal.code,
        )
        # Only now: until the document is failed, a redelivered event must find
        # the record, or it is taken for a stale one and the document stays queued.
        drop_record(document_service, object_key, rerun_token(execution_arn or ""))
        return final_status
    except RerunAborted:
        logger.info(
            "event=routing_rerun_aborted; the document was aborted, so the run a "
            "routing rule asked for is not queued"
        )
        finish_job_file(object_key, Status.ABORTED)
        return Status.ABORTED
    except RerunSuperseded:
        logger.info(
            "event=routing_rerun_stale_event; another run started on the row, so "
            "nothing is queued"
        )
    return None


def fail_routing_rerun(
    object_key: str, *, code: str, message: str, reason: str
) -> Optional[Status]:
    """Fail a document whose run a routing rule asked for will not be queued.

    The row is read consistently, with its sections, so the processing issue is
    written with them, and written FAILED unless it reads ABORTED: an abort that
    landed first stands. A /Jobs API file is finished with the status the
    document ends in, which is returned (None when there is no row). The caller
    puts the routing record into the history.
    """
    from idp_common.dynamodb.client import (  # type: ignore[import-untyped]
        CONDITIONAL_CHECK_FAILED,
    )
    from idp_common.models import ProcessingIssue  # type: ignore[import-untyped]

    failed = document_service.get_document(object_key, consistent_read=True)
    if failed is None:
        logger.error(f"{object_key} has no tracking row to fail")
        return None
    final_status = Status.FAILED
    if failed.status == Status.ABORTED:
        final_status = Status.ABORTED
    else:
        failed.status = Status.FAILED
        failed.processing_issues = [
            # Not twice, when an earlier delivery's write landed and then raised.
            *(i for i in failed.processing_issues or [] if i.code != code),
            ProcessingIssue(
                stage="routing",
                severity="error",
                code=code,
                message=message,
                details={"reason": reason},
            ),
        ]
        try:
            document_service.update_document(failed, unless_status=Status.ABORTED)
            if not failed.sections:
                _write_document_issues(object_key, failed)
        except Exception as error:
            if getattr(error, "error_code", None) != CONDITIONAL_CHECK_FAILED:
                raise
            final_status = Status.ABORTED
    finish_job_file(object_key, final_status)
    return final_status


def _write_document_issues(object_key: str, document: Any) -> None:
    """Write a document's own processing issues when it has no sections yet.

    ``update_document`` writes the document-level issues together with the
    sections, so a document failed before classification (a run a ``post_ocr``
    table asked for) would lose its reason. Written unless the row reads
    ABORTED, as the status was.
    """
    from idp_common.models import serialize_issue_list  # type: ignore[import-untyped]

    document_service.client.update_item(
        key={"PK": f"doc#{object_key}", "SK": "none"},
        update_expression=("SET #issues = :issues, #count = :count, #has = :has"),
        expression_attribute_names={
            "#issues": "ProcessingIssues",
            "#count": "ProcessingIssueCount",
            "#has": "HasProcessingIssues",
            "#status": "ObjectStatus",
        },
        expression_attribute_values={
            ":issues": serialize_issue_list(document.processing_issues),
            ":count": document.processing_issue_count,
            ":has": "true",
            ":aborted": Status.ABORTED.value,
        },
        # Spelled as ``update_document(unless_status=...)`` spells it.
        condition_expression="attribute_not_exists(#status) OR #status <> :aborted",
        return_values="NONE",
    )


def finish_job_file(object_key: str, status: Status) -> None:
    """Finish a /Jobs API file whose run a routing rule asked for will not come.

    The job tracker records the old run as QUEUED and waits for the run that
    follows; when it is not queued, nothing else would finish the file, and the
    job would never complete. The file gets the document's final status, and
    when it was the job's last, the job tracker is asked to build the results
    zip, which only it is sized for. A key outside ``jobs/`` is not a job file.
    Never raises: the document's own status is written already.
    """
    from idp_common.job_completion import (  # type: ignore[import-untyped]
        finalize_job_file,
        parse_job_document_id,
    )

    parsed = parse_job_document_id(object_key)
    if parsed is None:
        return
    job_id, filename = parsed
    try:
        from idp_common.job_service import (  # type: ignore[import-untyped]
            create_job_service,
        )

        jobs = create_job_service()
        if jobs is None:
            logger.error(f"Cannot finish job file {object_key}: no job service")
            return
        result = finalize_job_file(
            job_id=job_id,
            filename=filename,
            status=status,
            job_service=jobs,
            s3_client=s3,
            output_bucket=OUTPUT_BUCKET or "",
            build_results=False,
        )
        if result.get("job_complete"):
            function_name = os.environ.get("JOB_TRACKER_FUNCTION_NAME", "")
            if not function_name:
                logger.error(
                    f"Job {job_id} is complete, and JOB_TRACKER_FUNCTION_NAME is "
                    "unset, so its results zip is not built"
                )
                _emit_event_metric("JobFinalizeFailed")
                return
            lambda_client.invoke(
                FunctionName=function_name,
                InvocationType="Event",
                Payload=json.dumps({"idpJobCompletion": {"jobId": job_id}}).encode(
                    "utf-8"
                ),
            )
    except Exception as error:  # noqa: BLE001 — see the docstring
        logger.error(f"Could not finish job file {object_key}: {error}")
        _emit_event_metric("JobFinalizeFailed")


def review_tracker():
    """``idp_common.review_queues.tracker``, imported on first use."""
    from idp_common.review_queues import tracker  # type: ignore[import-untyped]

    return tracker


CONCURRENCY_TABLE = os.environ["CONCURRENCY_TABLE"]
concurrency_table: Table = dynamodb.Table(CONCURRENCY_TABLE)
COUNTER_ID = "workflow_counter"
# A lost decrement leaks a workflow slot permanently, so the realistic failure
# (transient DynamoDB throttling) is retried in-process before the event is
# handed back to EventBridge for its own retry.
DECREMENT_MAX_ATTEMPTS = int(os.environ.get("DECREMENT_MAX_ATTEMPTS", "4"))
# One decrement per EXECUTION, not per invocation (issue #916). The marker item
# below shares the counter table and is written in the same transaction as the
# decrement, so its key must not collide with the counter or the circuit breaker.
DECREMENT_MARKER_PREFIX = "dec#"
# The marker only has to outlive the redelivery window it protects against:
# EventBridge retries this rule for up to 24h, and Lambda/SQS windows are far
# shorter. Seven days is comfortably past all of them; TTL then reaps the marker
# so the table does not grow with one item per document forever.
DECREMENT_MARKER_TTL_SECONDS = int(
    os.environ.get("DECREMENT_MARKER_TTL_SECONDS", str(7 * 24 * 60 * 60))
)
# One metering record per EXECUTION (issue #1951). Written to the counter table
# once SaveReportingData has stored an execution's usage, so a redelivered event
# for the same execution does not report it a second time. The file name is
# already per execution, which covers a redelivery in the same hour; the marker
# covers one that lands in a later hour, and so in another partition. Same TTL
# reasoning as the decrement marker above.
METERING_MARKER_PREFIX = "meter#"
METERING_MARKER_TTL_SECONDS = DECREMENT_MARKER_TTL_SECONDS
CIRCUIT_BREAKER_ID = "circuit_breaker"
CIRCUIT_BREAKER_ENABLED = (
    os.environ.get("CIRCUIT_BREAKER_ENABLED", "false").lower() == "true"
)
CIRCUIT_BREAKER_MANAGER_ARN = os.environ.get("CIRCUIT_BREAKER_MANAGER_ARN", "")
ALERTS_TOPIC_ARN = os.environ.get("ALERTS_TOPIC_ARN", "")
INPUT_BUCKET = os.environ.get("INPUT_BUCKET", "")
TRACKING_TABLE = os.environ.get("TRACKING_TABLE", "")


def _delete_superseded_original(object_key: str) -> None:
    """Fully delete an original that a preprocessing hook replaced with a
    redacted copy (REDACTED_SUPERSEDED). The tracker is the LAST writer for the
    execution, so it owns the delete — doing it in the hook mid-execution races
    with this final write. Best-effort: never raise (the redacted copy already
    exists and is processing independently)."""
    try:
        from idp_common.delete_documents import delete_single_document

        if not TRACKING_TABLE or not INPUT_BUCKET:
            logger.warning(
                "Cannot delete superseded original %s: TRACKING_TABLE/INPUT_BUCKET unset",
                object_key,
            )
            return
        result = delete_single_document(
            object_key=object_key,
            tracking_table=dynamodb.Table(TRACKING_TABLE),
            s3_client=s3,
            input_bucket=INPUT_BUCKET,
            output_bucket=OUTPUT_BUCKET or "",
            # So the original's review item, drafts and history go with it.
            review_store=review_store(),
        )
        # delete_single_document reports a failed step in ``errors`` rather than
        # raising, so ``success`` is what says whether the un-redacted original —
        # every version of it in the input bucket (#2166) — is actually gone.
        if result.get("success"):
            logger.info(
                "Deleted REDACTED_SUPERSEDED original %s: %s",
                object_key,
                result.get("deleted"),
            )
        else:
            logger.error(
                "Incomplete delete of REDACTED_SUPERSEDED original %s: %s; deleted %s",
                object_key,
                result.get("errors"),
                result.get("deleted"),
            )
    except Exception as e:  # noqa: BLE001
        logger.error("Failed to delete superseded original %s: %s", object_key, e)


def _record_workflow_timeout(object_key: str) -> None:
    """Make an execution-level timeout (#757) recognisable on the tracking item.

    The document service derives ``WorkflowStatus`` from the document status, so a
    TIMED_OUT execution would otherwise be indistinguishable from any other FAILED
    one. Overwrite it with the real terminal status; the cause is always the same
    (the execution exceeded ``WorkflowExecutionTimeoutSeconds``), so the status is
    the reason. Best effort: a failure here must not fail the tracker, which still
    has to release the concurrency slot.
    """
    logger.warning(
        "Execution for %s ended TIMED_OUT: it exceeded the execution-level bound "
        "WorkflowExecutionTimeoutSeconds. Its completed work is discarded; raise "
        "the bound if legitimate runs of this size approach it.",
        object_key,
    )
    if not TRACKING_TABLE:
        return
    try:
        dynamodb.Table(TRACKING_TABLE).update_item(
            Key={"PK": f"doc#{object_key}", "SK": "none"},
            UpdateExpression="SET WorkflowStatus = :s",
            ExpressionAttributeValues={":s": "TIMED_OUT"},
        )
    except ClientError as e:
        logger.error(
            "Could not record WorkflowStatus TIMED_OUT for %s: %s", object_key, e
        )


def _metering_marker_key(execution_arn: str) -> Dict[str, Any]:
    return {"counter_id": {"S": f"{METERING_MARKER_PREFIX}{execution_arn}"}}


def _metering_already_reported(execution_arn: Optional[str]) -> bool:
    """Whether this execution's usage was already stored for reporting.

    A read that fails answers False, so the usage is written: a duplicate within
    the hour replaces the same object, while a skipped write would lose the
    execution's cost for good.
    """
    if not execution_arn:
        return False
    try:
        response = dynamodb_client.get_item(
            TableName=CONCURRENCY_TABLE,
            Key=_metering_marker_key(execution_arn),
            ConsistentRead=True,
        )
    except Exception as e:
        logger.warning(
            f"Could not read the metering marker for {execution_arn}: {e}; "
            "reporting this execution's usage"
        )
        return False
    return "Item" in response


def _record_metering_reported(execution_arn: Optional[str]) -> None:
    """Record that this execution's usage is stored. Never raises."""
    if not execution_arn:
        return
    try:
        dynamodb_client.put_item(
            TableName=CONCURRENCY_TABLE,
            Item={
                **_metering_marker_key(execution_arn),
                # ExpiresAfter is this stack's TTL attribute name on every table.
                "ExpiresAfter": {
                    "N": str(int(time.time()) + METERING_MARKER_TTL_SECONDS)
                },
            },
        )
    except Exception as e:
        logger.warning(
            f"Could not record the metering marker for {execution_arn}: {e}. A "
            "redelivery of this execution's event in a later hour would report "
            "its usage again."
        )


def _failed_attempt_usage(object_key: str, execution_arn: Optional[str]) -> Any:
    """The usage of this execution's step attempts that failed and were retried.

    A step that fails transiently records the usage of the calls it completed in
    the tracking row's ``FailedAttemptMetering``, because every attempt starts by
    writing the document it was given and that write replaces ``Metering``
    (#2155). Returns ``FailedAttemptUsage`` or None when it cannot be read; a read
    failure is logged and the execution is reported without it.
    """
    if not execution_arn:
        return None
    try:
        return document_service.get_failed_attempt_usage(object_key, execution_arn)
    except Exception as e:
        logger.error(
            f"Could not read the failed-attempt usage of {object_key}: {e}",
            exc_info=True,
        )
        return None


def _drop_other_executions_attempts(object_key: str, failed: Any) -> None:
    """Remove stale failed-attempt entries other executions of the document left.

    Each execution's entries are read by its own tracker invocation, so the map
    would otherwise grow with every run of a document that is reprocessed. Only
    entries older than ``STALE_FAILED_ATTEMPT_SECONDS`` are removed: a younger one
    may belong to an execution that is still running, or whose completion event is
    still being redelivered, and removing it would under-report that execution.
    The current execution's entries stay, so a redelivered SUCCEEDED event reports
    the same usage again.
    """
    if failed is None or not failed.stale_keys:
        return
    try:
        document_service.remove_failed_attempt_usage(object_key, failed.stale_keys)
    except Exception as e:
        logger.warning(
            f"Could not remove earlier executions' failed-attempt usage of "
            f"{object_key}: {e}"
        )


def _unsuccessful_run_document(
    object_key: str,
    input_data: Optional[Dict[str, Any]],
    doc_status: Status,
    execution_arn: Optional[str] = None,
) -> Optional[Document]:
    """The usage an execution that did not succeed had incurred, for reporting.

    A FAILED, TIMED_OUT or ABORTED execution has no output document, but its
    stages were billed. Each stage that ran wrote the tracking row, whose
    ``Metering`` is the document's cumulative usage (the baseline the run started
    with plus the run's own, see ``cumulative_metering``). The execution input is
    the document as the run started, which carries that baseline. The difference
    is this run's own usage, as far as the last stage that wrote the row.

    Returns the tracking row's document with ``metering`` set to that usage, or
    None when there is none or it cannot be determined. Without a readable start
    document the baseline is unknown, and subtracting nothing would report every
    earlier run's usage again, so nothing is reported.

    The step attempts that failed transiently and were retried are added from
    ``FailedAttemptMetering`` (#2155), and folded into the row's ``Metering`` in
    the same write that removes them, so the row keeps the cumulative total and a
    redelivered event, finding them gone, does not add them twice.

    Other usage incurred after the last write of the row is not in it: a step's
    final attempt when it failed without writing (a timeout), and shards of a
    section map that completed before another failed, are not counted.
    """
    start_data = (input_data or {}).get("document")
    if not start_data:
        logger.warning(
            f"No start document in the execution input for {object_key}; the "
            "usage of this unsuccessful run is not reported"
        )
        return None
    try:
        start_doc = Document.load_document(
            start_data, os.environ.get("WORKING_BUCKET"), logger
        )
        baseline = cumulative_metering(start_doc)
        row = document_service.get_document(object_key, consistent_read=True)
    except Exception as e:
        logger.error(
            f"Could not read the usage of the unsuccessful run of {object_key}: {e}",
            exc_info=True,
        )
        return None
    if row is None:
        return None
    own = subtract_metering(row.metering or {}, baseline)
    failed = _failed_attempt_usage(object_key, execution_arn)
    if failed is not None and failed.metering:
        own = merge_metering_data(own, copy.deepcopy(failed.metering))
        try:
            document_service.remove_failed_attempt_usage(
                object_key,
                failed.keys,
                cumulative_metering_total=merge_metering_data(
                    copy.deepcopy(row.metering or {}), copy.deepcopy(failed.metering)
                ),
                only_if_present=failed.keys[0],
            )
        except Exception as e:
            logger.error(
                f"Could not fold the failed attempts' usage into the tracking row "
                f"of {object_key}: {e}",
                exc_info=True,
            )
    _drop_other_executions_attempts(object_key, failed)
    if not own:
        logger.info(f"The unsuccessful run of {object_key} recorded no usage")
        return None
    row.metering = own
    row.status = doc_status
    return row


def _write_terminal_status_alone(
    object_key: str,
    document: Document,
    error: Exception,
    *,
    rerun_execution: Optional[str] = None,
    rerun: bool = False,
) -> Document:
    """Write only ``document``'s terminal status, for an item with no room for more.

    ``update_document`` already makes room in the page list when DynamoDB
    refuses a write for the item's size (#2499); this is for when that is not
    enough, because what fills the item is not the page list. The status, the
    workflow status and the completion time are what the document list and the
    SDK read to see that the document is finished, so they are written alone,
    and a document whose execution ended is not shown as running indefinitely.
    Whatever else the completion would have written (sections, metering,
    reports) is not stored on the item, and the error log says so.

    With ``rerun`` (a run that ended for a routing rule's run_from outcome) the
    write holds the conditions the refused one held: not on a row that reads
    ABORTED, nor on one that names another execution than ``rerun_execution``.

    Returns ``document``, the completion as this run knows it, for the rest of
    the tracker. A refusal of this write too propagates.
    """
    logger.error(
        f"The tracking item of {object_key} has no room for the completion update "
        f"({error}); writing its terminal status alone. Its sections, usage and "
        "report links from this run are not stored on the item"
    )
    attributes: Dict[str, Any] = {"CompletionTime": document.completion_time}
    conditions: Dict[str, Any] = {}
    if rerun:
        attributes[":UnlessObjectStatus"] = Status.ABORTED.value
        condition = (
            "(attribute_not_exists(#ObjectStatus) "
            "OR #ObjectStatus <> :UnlessObjectStatus)"
        )
        if rerun_execution:
            condition += (
                " AND (attribute_not_exists(#WorkflowExecutionArn) "
                "OR #WorkflowExecutionArn = :WorkflowExecutionArn)"
            )
            conditions["workflow_execution_arn"] = rerun_execution
        conditions["condition_expression"] = condition
    document_service.update_document_status(
        object_key, document.status, extra_attributes=attributes, **conditions
    )
    return document


def _hand_over_reporting(request: str, data_to_save: Any, object_key: str) -> None:
    """Start SaveReportingData without waiting for its answer, for an invocation
    with too little time left to wait. Never raises.

    An asynchronous invoke returns once Lambda has accepted the request. Its
    payload limit is far below a synchronous invoke's, so a request that is too
    large for it is sent synchronously with the shortest read timeout instead:
    Lambda runs the function once it has accepted the request whether or not the
    caller is still reading. No answer comes back either way, so the usage marker
    is not written, as for a read that timed out, and a save that then fails shows
    only in SaveReportingData's own log: it answers the failures it catches with a
    status code rather than an error, so Lambda neither retries those nor records
    them as failed.
    """
    what = f"reporting data ({', '.join(data_to_save)}) for {object_key}"
    client = _reporting_lambda_client(REPORTING_MIN_READ_SECONDS)
    try:
        try:
            client.invoke(
                FunctionName=SAVE_REPORTING_FUNCTION_NAME,
                InvocationType="Event",
                Payload=request,
            )
        except ClientError as e:
            if (
                e.response.get("Error", {}).get("Code")
                != "RequestEntityTooLargeException"
            ):
                raise
            logger.warning(
                f"The {len(request)}-byte request for {what} is too large to "
                "invoke asynchronously; sending it synchronously without waiting"
            )
            try:
                client.invoke(
                    FunctionName=SAVE_REPORTING_FUNCTION_NAME,
                    InvocationType="RequestResponse",
                    Payload=request,
                )
            except ReadTimeoutError:
                pass
        logger.warning(
            f"Saving {what} without waiting for the answer: less than "
            f"{REPORTING_RESERVE_MS} ms plus {REPORTING_MIN_READ_SECONDS} s of the "
            "invocation left"
        )
    except Exception as e:
        logger.error(f"{what[0].upper()}{what[1:]} was not saved: {e}")


def _announce_final_status(
    object_key: str,
    status: Any,
    *,
    execution_arn: Optional[str],
    workflow_status: str,
    error: Optional[str] = None,
    cause: Optional[str] = None,
    remaining_ms: Any = None,
) -> None:
    """Publish the document's final status (status_event.py). Never raises."""
    status_event.publish(
        events,
        status_event.build_detail(
            document_id=object_key,
            status=getattr(status, "value", str(status)),
            execution_arn=execution_arn,
            workflow_status=workflow_status,
            error=error,
            cause=cause,
            stack_name=STACK_NAME,
        ),
        remaining_ms=remaining_ms,
        emit_metric=_emit_event_metric,
    )


def update_document_completion(
    object_key: str,
    workflow_status: str,
    output_data: Dict[str, Any],
    review_ctx: Any = None,
    *,
    execution_arn: Optional[str] = None,
    input_data: Optional[Dict[str, Any]] = None,
    rerun: bool = False,
    execution_error: Optional[str] = None,
    execution_cause: Optional[str] = None,
    remaining_ms: Any = None,
) -> Document:
    """
    Update document completion status via document service

    Args:
        object_key: The document object key (ID)
        workflow_status: The final workflow status (SUCCEEDED, FAILED, ABORTED, TIMED_OUT)
        output_data: The output data from the workflow execution
        review_ctx: The review-queue context of this run (phase 1 or finalize),
            or None for every other run
        execution_arn: The execution this event reports on. Every execution's
            usage is reported once under it, whatever its status.
        input_data: The execution input, read for the start document when the
            execution did not succeed (see ``_unsuccessful_run_document``)
        rerun: The run ended for a routing rule's run_from outcome. Its usage is
            reported, and its sections and policy rule validation are not: the
            run that follows produces the document's result. The row is written
            only while it is not ABORTED and names no other execution; when it
            is refused, the row read back is returned instead
        execution_error: The execution's ``error``, carried on the status event
        execution_cause: The execution's ``cause``, carried on the status event
        remaining_ms: The invocation's ``get_remaining_time_in_millis``, which
            bounds the status event's retries

    Returns:
        The updated Document object
    """
    # Map workflow status to document status. ABORTED keeps ABORTED (set by
    # abort_workflow_resolver); a SUCCEEDED run keeps a terminal status the
    # state machine put on the output wrapper (REDACTED_SUPERSEDED,
    # HITL_IN_PROGRESS at a review hold, REJECTED after a review rejection).
    doc_status = terminal_document_status(
        workflow_status, document_wrapper_status(output_data)
    )
    if doc_status == Status.REDACTED_SUPERSEDED:
        # Handled below once the document is loaded (the original is deleted).
        doc_status = Status.COMPLETED
    reporting_document = None

    # Create a document with basic properties (fallback for failed workflows)
    document = Document(
        id=object_key,
        input_key=object_key,
        status=doc_status,
        completion_time=datetime.now(timezone.utc).isoformat(),
    )

    # An unsuccessful execution was billed for the stages it ran. Read that usage
    # before the status write below. The stages' own usage is already in the
    # tracking row's cumulative total; the execution's failed step attempts are
    # not, so this also folds them into it and removes them, in one write, so a
    # redelivered event does not add them twice (#2155).
    unsuccessful_usage = None
    if workflow_status != "SUCCEEDED":
        unsuccessful_usage = _unsuccessful_run_document(
            object_key, input_data, doc_status, execution_arn
        )

    # Get sections, pages, and metering data if workflow succeeded
    if workflow_status == "SUCCEEDED" and output_data:
        try:
            # Get working bucket for decompression
            working_bucket = os.environ.get("WORKING_BUCKET")

            # Handle multiple possible output structures from different Step Functions patterns
            # After evaluation refactoring, output is at root level 'document' for Pattern 2/3
            # Pattern 1 may still use 'Result.document' wrapper
            logger.info(f"Output data keys: {list(output_data.keys())}")

            if "document" in output_data:
                # Pattern 2/3 structure after evaluation refactoring: at root level
                document_data = output_data["document"]
                logger.info("Using output_data['document'] structure")
            elif "Result" in output_data and "document" in output_data.get(
                "Result", {}
            ):
                # Pattern 1 structure: wrapped in Result
                document_data = output_data["Result"]["document"]
                logger.info("Using output_data['Result']['document'] structure")
            else:
                # Fallback: entire output is the document
                document_data = output_data
                logger.info("Using entire output_data as document (fallback)")

            # Log compression status for debugging
            wrapper_status = None
            if isinstance(document_data, dict):
                is_compressed = document_data.get("compressed", False)
                # A terminal status the state machine set on the compressed
                # WRAPPER (e.g. REDACTED_SUPERSEDED from the preprocessing halt
                # path) lives on the wrapper, NOT inside the compressed snapshot
                # — that snapshot was serialized earlier in the run (status
                # RUNNING). Capture it here before load_document decompresses and
                # overwrites the in-memory status from the older snapshot.
                wrapper_status = document_data.get("status")
                logger.info(f"Document data is compressed: {is_compressed}")
                if is_compressed:
                    logger.info(
                        f"Compressed document S3 URI: {document_data.get('s3_uri', 'N/A')}"
                    )

            # Load document with proper decompression handling
            processed_doc = Document.load_document(
                document_data, working_bucket, logger
            )

            # Log what we got from decompression/loading
            logger.info(
                f"Loaded document has {processed_doc.num_pages} pages, "
                f"{len(processed_doc.sections)} sections, "
                f"{len(processed_doc.metering)} metering entries"
            )

            # A preprocessing hook (e.g. PII anonymization "redact copy and
            # stop") sets REDACTED_SUPERSEDED on the wrapper to signal that this
            # original was replaced by a redacted copy and should NOT remain.
            # The tracker is the LAST writer for the execution, so it owns the
            # delete — doing it in the hook mid-execution races with this write
            # (the tracker would re-create the row). Delete the whole document
            # (input S3 + tracking rows) here; the handler detects this status
            # and skips run-record/metrics persistence. We still return a real
            # Document (never None) so the caller never dereferences None.
            if workflow_status == "SUCCEEDED" and (
                processed_doc.status == Status.REDACTED_SUPERSEDED
                or wrapper_status == Status.REDACTED_SUPERSEDED.value
            ):
                _delete_superseded_original(object_key)
                processed_doc.status = Status.REDACTED_SUPERSEDED
                processed_doc.completion_time = datetime.now(timezone.utc).isoformat()
                return processed_doc

            # A step attempt that failed and was retried before the run succeeded
            # was billed, and its calls are not in the output document: the retry
            # started again from the document the step was given (#2155). Kept on
            # the row rather than removed, so a redelivered event adds them again
            # to the same output rather than reporting less.
            failed = _failed_attempt_usage(object_key, execution_arn)
            if failed is not None and failed.metering:
                processed_doc.metering = merge_metering_data(
                    copy.deepcopy(processed_doc.metering or {}),
                    copy.deepcopy(failed.metering),
                )
            _drop_other_executions_attempts(object_key, failed)

            # Use the processed document directly and update status. This is
            # safer than copying fields and ensures we don't miss any data.
            processed_doc.status = doc_status
            processed_doc.completion_time = datetime.now(timezone.utc).isoformat()
            document = processed_doc
            if review_ctx is not None:
                document, reporting_document = review_tracker().apply_overrides(
                    review_ctx, processed_doc
                )

        except Exception as e:
            logger.error(f"Could not extract document data: {e}", exc_info=True)
            # Keep the fallback document with minimal data

    # Update document in document service
    logger.info(
        f"Updating document via document service with {len(document.metering)} metering entries "
        f"and {len(document.sections)} sections"
    )
    if rerun:
        # The run ends for the run a routing rule asked for, which the row is
        # queued for next. An abort that landed after the run ended wins, and so
        # does another run that has started on the row since: the write is
        # refused, and the row read back says which (the handler acts on it).
        from idp_common.dynamodb.client import (  # type: ignore[import-untyped]
            CONDITIONAL_CHECK_FAILED,
        )

        same_run = {"same_execution": execution_arn} if execution_arn else {}
        try:
            try:
                updated_doc = document_service.update_document(
                    document, unless_status=Status.ABORTED, **same_run
                )
            except Exception as e:
                if not is_item_size_error(e):
                    raise
                updated_doc = _write_terminal_status_alone(
                    object_key,
                    document,
                    e,
                    rerun=True,
                    rerun_execution=execution_arn,
                )
        except Exception as error:
            if getattr(error, "error_code", None) != CONDITIONAL_CHECK_FAILED:
                raise
            logger.info(
                "event=routing_rerun_completion_refused; the row was aborted, or "
                "another run started on it"
            )
            stored = document_service.get_document(object_key, consistent_read=True)
            if stored is None:
                # Gone between the refused write and the read: retried.
                raise
            updated_doc = stored
    else:
        try:
            updated_doc = document_service.update_document(document)
        except Exception as e:
            if not is_item_size_error(e):
                raise
            updated_doc = _write_terminal_status_alone(object_key, document, e)

    if workflow_status == "TIMED_OUT":
        _record_workflow_timeout(object_key)

    # Every run reports only its own usage (``metering``). The earlier runs'
    # usage travels in ``metering_baseline`` (moved there at run start, and for a
    # finalize run the phase-1 usage too); only the tracking row stores the sum.
    tracked_document = document
    if reporting_document is not None:
        document = reporting_document
    if unsuccessful_usage is not None:
        # Only the usage is reported for an unsuccessful run: its sections and
        # rule validation are not a result.
        document = unsuccessful_usage
    unsuccessful = workflow_status != "SUCCEEDED"
    # A run a routing rule replaced with another one has no result of its own.
    no_result = unsuccessful or rerun

    # Save reporting data to reporting bucket if available
    if REPORTING_BUCKET and SAVE_REPORTING_FUNCTION_NAME:
        # The execution in the event is the authority: a resubmitted document
        # carries the ARN of the run that last wrote it until this one is
        # recorded.
        reporting_arn = execution_arn or document.workflow_execution_arn or None
        # Determine what data to save based on what's available in the document
        data_to_save = []
        review_payload = None
        if review_ctx is not None and workflow_status == "SUCCEEDED":
            data_to_save.append("document_reviews")
            review_payload = (
                review_tracker().reporting_info(review_ctx).model_dump(mode="json")
            )

        if document.metering:
            if _metering_already_reported(reporting_arn):
                logger.info(
                    f"Usage of {reporting_arn} is already reported; not reporting "
                    "it again"
                )
            else:
                data_to_save.append("metering")

        if not no_result and document.sections:
            # Check if any sections have extraction results
            sections_with_results = [
                s for s in document.sections if s.extraction_result_uri
            ]
            if sections_with_results:
                data_to_save.append("sections")
                logger.info(
                    f"Found {len(sections_with_results)} sections with extraction results"
                )

        # Check if rule validation results are available
        if (
            not no_result
            and hasattr(document, "rule_validation_result")
            and document.rule_validation_result
        ):
            data_to_save.append("rule_validation_results")
            logger.info("Found rule validation results")

        read_timeout_s = _reporting_read_timeout(remaining_ms) if data_to_save else None
        reporting_request = None
        if data_to_save:
            try:
                # The baseline is never reported: reporting counts each run's
                # own usage once.
                reporting_payload = document.to_dict()
                reporting_payload.pop("metering_baseline", None)
                if reporting_arn:
                    reporting_payload["workflow_execution_arn"] = reporting_arn
                reporting_request = json.dumps(
                    {
                        "document": reporting_payload,
                        "reporting_bucket": REPORTING_BUCKET,
                        "data_to_save": data_to_save,
                        "execution_status": workflow_status,
                        **({"review": review_payload} if review_payload else {}),
                    }
                )
            except Exception as e:
                logger.error(f"Error building the SaveReportingData request: {e}")
        if reporting_request is not None and read_timeout_s is None:
            _hand_over_reporting(reporting_request, data_to_save, object_key)
        elif reporting_request is not None:
            try:
                logger.info(
                    f"Saving reporting data ({', '.join(data_to_save)}) to {REPORTING_BUCKET} by calling Lambda {SAVE_REPORTING_FUNCTION_NAME}"
                )
                lambda_response = _reporting_lambda_client(read_timeout_s).invoke(
                    FunctionName=SAVE_REPORTING_FUNCTION_NAME,
                    InvocationType="RequestResponse",
                    Payload=reporting_request,
                )

                # Check the response
                response_payload = json.loads(
                    lambda_response["Payload"].read().decode("utf-8")
                )
                if response_payload.get("statusCode") != 200:
                    logger.warning(
                        f"SaveReportingData Lambda returned non-200 status: {response_payload}"
                    )
                else:
                    logger.info("SaveReportingData Lambda executed successfully")
                    if "metering" in data_to_save:
                        _record_metering_reported(reporting_arn)
            except ReadTimeoutError as e:
                # The invoked function keeps running after the read gives up and
                # usually finishes the save. The usage marker is not written: a
                # save that did fail would otherwise never be reported, while a
                # redelivery of this event, the only way it reports twice, is rare.
                logger.warning(
                    f"SaveReportingData did not answer within {read_timeout_s} s "
                    f"for {object_key}; it may still complete the save ({e})"
                )
            except Exception as e:
                logger.error(f"Error invoking SaveReportingData Lambda: {str(e)}")
                # Continue execution - don't fail the entire function if reporting fails
        elif data_to_save:
            logger.error(
                f"Reporting data ({', '.join(data_to_save)}) for {object_key} was "
                "not sent: its request could not be built"
            )
        else:
            logger.info(
                "No reporting data available to save (no metering data or sections with extraction results)"
            )

    # The final status is written, and for a timed-out execution its TIMED_OUT
    # WorkflowStatus too, and the reporting data is saved: announce it (#2437).
    # Last, so nothing before it waits on EventBridge, and after the write, so a
    # consumer that reads the tracking record on this event reads the final one;
    # never fails the tracker. A run a routing rule asked to follow leaves the
    # document QUEUED, which is not a final status: that run announces its own, and
    # when it is not queued after all the handler announces what the document ended
    # in.
    if not rerun:
        _announce_final_status(
            object_key,
            tracked_document.status,
            execution_arn=execution_arn,
            workflow_status=workflow_status,
            error=execution_error,
            cause=execution_cause,
            remaining_ms=remaining_ms,
        )

    if updated_doc is not None:
        # The row read back holds the cumulative total in ``metering``. Restore
        # the split so the run record (own usage) and the review hold snapshot
        # (``cumulative_metering``) each read the right figure.
        updated_doc.metering = copy.deepcopy(tracked_document.metering)
        updated_doc.metering_baseline = copy.deepcopy(
            getattr(tracked_document, "metering_baseline", {}) or {}
        )
    return updated_doc


def _recorded_run_id(document: Any, event: Dict[str, Any], workflow_status: str):
    """The run id ``record_document_run`` gives a succeeded run, or None when no
    run is recorded for it."""
    if workflow_status != "SUCCEEDED" or not DOCUMENT_VERSIONING_ENABLED:
        return None
    if not OUTPUT_BUCKET:
        return None
    stop_date = event["detail"].get("stopDate")
    run_timestamp = (
        datetime.fromtimestamp(stop_date / 1000, tz=timezone.utc).isoformat()
        if stop_date
        else None
    )
    try:
        return build_run_id(
            run_timestamp
            or document.completion_time
            or datetime.now(timezone.utc).isoformat(),
            document.workflow_execution_arn,
        )
    except Exception:  # noqa: BLE001 — the id is a detail of the history entry
        return None


#: The run record's ``RunOutcome`` of a run a routing rule's run_from outcome
#: replaced with another one: its outputs from the start step on are cleared.
RUN_OUTCOME_RERUN_BY_ROUTING = "rerun_by_routing"


def run_record_labels(
    review_ctx: Any, input_data: Any, rerun_requested: bool
) -> tuple[Optional[str], Optional[str]]:
    """The ``RunKind`` and ``RunOutcome`` of a run's record.

    ``RunKind`` is a review label when the run is one of a review's two runs
    (``review_phase1`` ended at a hold, ``review_final`` finished the review),
    else ``routing_rerun`` for the run a routing rule asked for, else none. The
    review labels come first: a run a routing rule asked for that ends at a hold
    is the first run of that review. ``RunOutcome`` is
    ``RUN_OUTCOME_RERUN_BY_ROUTING`` for a run a routing rule replaced.
    """
    kind = None
    if review_ctx is not None:
        kind = "review_phase1" if review_ctx.kind == "hold" else "review_final"
    else:
        plan = input_data.get("runPlan") if isinstance(input_data, dict) else None
        if isinstance(plan, dict) and plan.get("kind") == "routing_rerun":
            kind = "routing_rerun"
    return kind, RUN_OUTCOME_RERUN_BY_ROUTING if rerun_requested else None


def record_document_run(
    document: Document,
    run_timestamp: Optional[str] = None,
    run_kind: Optional[str] = None,
    run_outcome: Optional[str] = None,
) -> Any:
    """
    Record this successful execution as an immutable document version.

    Output artifacts live at deterministic keys under {input_key}/ in the
    versioned output bucket, so the next run will overwrite them in place.
    Snapshotting the current VersionId of every output object into a per-run
    manifest (s3://<output>/<key>/runs/<run_id>/manifest.json) pins this run's
    exact bytes; the run item (PK=doc#<key>, SK=run#<run_id>) carries the
    metadata snapshot the UI/CLI use to list and render prior versions.

    Args:
        document: The completed document.
        run_timestamp: Stable completion timestamp to derive the run_id from —
            pass the Step Functions event's ``stopDate`` so a redelivered
            SUCCEEDED event (EventBridge is at-least-once) yields the SAME
            run_id and is deduped, rather than minting a phantom duplicate
            version. Falls back to the document's completion_time.

    Returns ``RunRef(run_id, manifest_uri)`` when a run was recorded, else None
    (review-queue runs reference it from the status object).

    Never raises: version history is best-effort and must not fail tracking.
    """
    if not DOCUMENT_VERSIONING_ENABLED:
        return None
    if not OUTPUT_BUCKET:
        logger.warning("OUTPUT_BUCKET not set - skipping document run record")
        return None
    try:
        # Derive run_id from a STABLE timestamp + the execution name (also
        # stable) so retries collapse onto the same run_id. Using
        # document.completion_time here would break dedup: it is regenerated as
        # now() on every invocation.
        run_id = build_run_id(
            run_timestamp
            or document.completion_time
            or datetime.now(timezone.utc).isoformat(),
            document.workflow_execution_arn,
        )
        manifest, manifest_uri = snapshot_output_versions(
            s3,
            OUTPUT_BUCKET,
            document.input_key,
            run_id,
            metadata={
                "completion_time": document.completion_time,
                "config_version": document.config_version,
                "workflow_execution_arn": document.workflow_execution_arn,
            },
            # So the manifest pins only this document's objects, not those of a
            # document stored beneath its key.
            input_bucket=INPUT_BUCKET or None,
            # ...and never drops an object this run wrote, whatever document's key
            # its path happens to fall under.
            written_since=run_started_at(document.start_time),
        )
        expires_after = int(
            (
                datetime.now(timezone.utc) + timedelta(days=DATA_RETENTION_IN_DAYS)
            ).timestamp()
        )
        document_service.create_document_run(
            document,
            run_id=run_id,
            manifest_uri=manifest_uri,
            file_count=manifest.get("file_count", 0),
            expires_after=expires_after,
            **({"run_kind": run_kind} if run_kind else {}),
            **({"run_outcome": run_outcome} if run_outcome else {}),
        )
        if run_kind:
            from idp_common.review_queues.models import (
                RunRef,  # type: ignore[import-untyped]
            )

            return RunRef(run_id=run_id, manifest_uri=manifest_uri)
    except Exception as e:
        logger.error(
            f"Failed to record document run for {document.input_key}: {e}",
            exc_info=True,
        )
    return None


def put_latency_metrics(document: Document) -> None:
    """
    Publish latency metrics to CloudWatch

    Args:
        document: Document object containing timestamps

    Raises:
        ValueError: If required timestamps are missing
        ClientError: If CloudWatch operation fails
    """
    try:
        # Check required timestamps
        if not document.queued_time or not document.start_time:
            missing = []
            if not document.queued_time:
                missing.append("queued_time")
            if not document.start_time:
                missing.append("start_time")
            raise ValueError(f"Missing required timestamps: {', '.join(missing)}")

        now = datetime.now(timezone.utc)
        initial_time = datetime.fromisoformat(document.start_time)
        queued_time = datetime.fromisoformat(document.queued_time)
        workflow_start_time = datetime.fromisoformat(document.start_time)

        queue_latency = (workflow_start_time - queued_time).total_seconds() * 1000
        workflow_latency = (now - workflow_start_time).total_seconds() * 1000
        total_latency = (now - initial_time).total_seconds() * 1000

        logger.info(
            f"Publishing latency metrics - queue: {queue_latency}ms, "
            f"workflow: {workflow_latency}ms, total: {total_latency}ms"
        )

        cloudwatch.put_metric_data(
            Namespace=f"{METRIC_NAMESPACE}",
            MetricData=[
                {
                    "MetricName": "QueueLatencyMilliseconds",
                    "Value": queue_latency,
                    "Unit": "Milliseconds",
                },
                {
                    "MetricName": "WorkflowLatencyMilliseconds",
                    "Value": workflow_latency,
                    "Unit": "Milliseconds",
                },
                {
                    "MetricName": "TotalLatencyMilliseconds",
                    "Value": total_latency,
                    "Unit": "Milliseconds",
                },
            ],
        )
    except ValueError as e:
        logger.error(f"Invalid timestamps in metrics data: {e}")
        raise
    except ClientError as e:
        logger.error(f"Failed to publish CloudWatch metrics: {e}", exc_info=True)
        raise
    except Exception as e:
        logger.error(f"Unexpected error publishing metrics: {e}", exc_info=True)
        raise


def _apply_decrement(marker_id: Optional[str]) -> str:
    """Apply one floored, once-per-execution decrement.

    Returns "applied", "duplicate" (this execution's decrement already landed) or
    "underflow" (the counter was already at zero). Raises for anything the caller
    should retry.
    """
    counter_update = {
        "TableName": CONCURRENCY_TABLE,
        "Key": {"counter_id": {"S": COUNTER_ID}},
        "UpdateExpression": "ADD active_count :dec",
        # The floor (issue #915). Without it a double-decrement drives the
        # counter NEGATIVE, and the admission gate in the queue processor is
        # `active_count < :max` — so every unit below zero permanently raises the
        # effective ceiling above MaxConcurrentWorkflows, with nothing reporting
        # it.
        "ConditionExpression": "active_count > :zero",
        "ExpressionAttributeValues": {":dec": {"N": "-1"}, ":zero": {"N": "0"}},
    }

    if marker_id is None:
        # No execution ARN (a direct invocation, or an event without one): still
        # floored, but there is no stable identity to deduplicate on.
        try:
            dynamodb_client.update_item(**counter_update)
        except ClientError as e:
            if (
                e.response.get("Error", {}).get("Code")
                == "ConditionalCheckFailedException"
            ):
                return "underflow"
            raise
        return "applied"

    marker_put = {
        "TableName": CONCURRENCY_TABLE,
        "Item": {
            "counter_id": {"S": marker_id},
            # ExpiresAfter is this stack's TTL attribute name on every table.
            "ExpiresAfter": {"N": str(int(time.time()) + DECREMENT_MARKER_TTL_SECONDS)},
        },
        "ConditionExpression": "attribute_not_exists(counter_id)",
    }

    try:
        # One transaction, so either the marker is new AND the counter had a slot
        # to release, or nothing at all happens. That makes the decrement
        # idempotent per EXECUTION rather than per invocation: the rule sets
        # MaximumRetryAttempts: 3, and a redelivery can no longer subtract a
        # second slot no matter where in the handler the previous attempt died.
        #
        # KNOWN RESIDUAL, accepted deliberately: all-or-nothing also means an
        # UNDERFLOWED decrement leaves NO marker, so that execution is not
        # deduplicated afterwards. If the same execution's event comes back while
        # the counter is above zero, it subtracts a slot that belongs to a
        # different, live workflow. It is narrow — the happy-path underflow returns
        # 200, so EventBridge does not redeliver; reaching it needs the handler's
        # error path to underflow AND something else in the handler to fail — and
        # bounded to one spurious subtraction, with the floor still preventing a
        # negative counter. Writing the marker outside the transaction to close it
        # would trade this for the strictly worse failure the transaction exists to
        # prevent: a marker that lands while the decrement does not, permanently
        # losing that execution's slot.
        dynamodb_client.transact_write_items(
            TransactItems=[{"Put": marker_put}, {"Update": counter_update}]
        )
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") != "TransactionCanceledException":
            raise
        # Reason order matches TransactItems: 0 = marker, 1 = counter. Getting this
        # ordering wrong swaps "duplicate" and "underflow" — two outcomes with
        # different metrics and different alarms. A wholesale swap of the two
        # indices is caught indirectly by three tests in
        # TestFloorAtZero/TestIdempotentPerExecution (measured), but the PRECEDENCE
        # when BOTH conditions fail was not covered by anything: checking the
        # counter first there reports a correctly-suppressed redelivery as an
        # underflow and raises ConcurrencyCounterUnderflowAlarm on it. The marker is
        # therefore checked FIRST — if this execution's slot was already released,
        # the counter sitting at 0 afterwards is some other execution's business —
        # and TestCancellationReasonDisambiguation pins both the mapping and that
        # precedence.
        reasons = [r.get("Code") for r in (e.response.get("CancellationReasons") or [])]
        if len(reasons) > 0 and reasons[0] == "ConditionalCheckFailed":
            return "duplicate"
        if len(reasons) > 1 and reasons[1] == "ConditionalCheckFailed":
            return "underflow"
        # TransactionConflict (a concurrent write to the counter) and anything
        # else are retryable — the transaction was cancelled, so nothing landed.
        raise
    return "applied"


def decrement_counter(execution_arn: Optional[str] = None) -> Optional[int]:
    """
    Decrement the concurrency counter, once per execution and never below zero.

    A LOST decrement is permanent and unrecoverable-by-itself: the counter drifts
    up, and once it reaches MaxConcurrentWorkflows the stack stops admitting
    documents. This function used to swallow every failure and return None, and
    the handler treated that as success and returned HTTP 200 — so a single
    throttled DynamoDB write silently cost a slot forever, with no retry, no
    alarm, and nothing in the response to say it had happened.

    (For the record: reviewing the leak that motivated this found ZERO decrement
    failures in the entire retained log history, and 177 decrements for 177
    terminal executions across the incident window — so this is a latent gap
    being closed, not the identified cause of that leak.)

    Now: retried with backoff for the realistic failure (transient throttling),
    and if it still cannot be done the exception propagates so EventBridge/Lambda
    retry the whole event rather than losing the slot quietly.

    The opposite direction was left unguarded for as long, and it is strictly
    worse: an EXTRA decrement drove ``active_count`` negative, and the admission
    gate compares the counter against MaxConcurrentWorkflows, so a counter at -5
    quietly admits five workflows above the ceiling forever. Two guards close
    that (issues #915 and #916):

    * a ConditionExpression floor at zero, and a ``ConcurrencyCounterUnderflow``
      metric plus a WARNING when it trips. The document is already terminal at
      this point, so absorbing the underflow beats failing the tracker.
    * a per-execution marker item written in the SAME transaction as the
      decrement, so a redelivered event is a no-op rather than a second
      subtraction. As a side benefit the in-process retry above is now safe even
      when a write landed but answered with an error: the retry sees its own
      marker and reports a duplicate.

    Args:
        execution_arn: The terminal execution's ARN, used as the idempotency
            key. When absent the decrement is still floored, but not deduplicated.

    Returns:
        The counter value after the decrement, or None when the decrement was
        suppressed as a duplicate or could not be read back.

    Raises:
        ClientError / Exception if the decrement could not be applied after
        retries — deliberately, so the caller fails and the event is retried.
    """
    marker_id = f"{DECREMENT_MARKER_PREFIX}{execution_arn}" if execution_arn else None
    last_error: Optional[Exception] = None
    for attempt in range(1, DECREMENT_MAX_ATTEMPTS + 1):
        try:
            logger.info(
                f"Decrementing concurrency counter (attempt {attempt}/"
                f"{DECREMENT_MAX_ATTEMPTS})"
            )
            outcome = _apply_decrement(marker_id)
        except Exception as e:  # ClientError and anything else
            last_error = e
            logger.warning(
                f"Decrement attempt {attempt}/{DECREMENT_MAX_ATTEMPTS} failed: {e}"
            )
            if attempt < DECREMENT_MAX_ATTEMPTS:
                time.sleep(0.2 * (2 ** (attempt - 1)))
            continue

        # Past this point the transaction has been resolved one way or another.
        # Nothing below may re-enter the retry loop.
        if outcome == "duplicate":
            logger.warning(
                f"Concurrency decrement for {execution_arn} already applied; "
                "skipping. This is a redelivered terminal event — the slot was "
                "released by the earlier attempt."
            )
            _emit_event_metric("ConcurrencyDecrementSuppressed")
            return None

        if outcome == "underflow":
            # Nothing to release: the counter was already at zero. Warn loudly
            # and let the alarm carry it, but do NOT raise — the document is
            # terminal, so failing the tracker would be strictly worse than
            # absorbing a decrement that had nothing to subtract.
            logger.warning(
                "Concurrency counter was already 0 when releasing the slot for "
                f"{execution_arn or 'an execution with no ARN'}; decrement "
                "skipped to keep the counter from going negative. Investigate "
                "duplicate terminal events for this execution."
            )
            _emit_event_metric("ConcurrencyCounterUnderflow")
            return 0

        new_count = _read_counter_value()
        logger.info(f"Counter decremented. New value: {new_count}")
        try:
            _emit_counter_metric(new_count)
        except Exception as metric_error:
            logger.warning(f"Could not emit concurrency counter metric: {metric_error}")
        return new_count

    logger.error(
        "FAILED to decrement the concurrency counter after "
        f"{DECREMENT_MAX_ATTEMPTS} attempts: {last_error}. Raising so this event "
        "is retried — swallowing it would leak a workflow slot permanently.",
        exc_info=True,
    )
    raise last_error if last_error else RuntimeError("decrement failed")


def _read_counter_value() -> Optional[int]:
    """Read the counter back after a decrement.

    TransactWriteItems has no ReturnValues, so the post-decrement value that the
    handler reports and ``_emit_counter_metric`` publishes has to be read. Purely
    for reporting: never allowed to fail a decrement that already landed.
    """
    try:
        item = (
            concurrency_table.get_item(
                Key={"counter_id": COUNTER_ID}, ConsistentRead=True
            ).get("Item")
            or {}
        )
        value = item.get("active_count")
        return int(value) if value is not None else None
    except Exception as e:
        logger.warning(f"Could not read back the concurrency counter: {e}")
        return None


def _emit_event_metric(metric_name: str) -> None:
    """Publish a single count for an exceptional event.

    Used for the concurrency events and for ``DocumentStatusEventPublishFailed``
    (a status event that could not be published, status_event.py). The concurrency
    ones are the only signal an operator gets for an underflow or a suppressed
    duplicate — both are invisible in every other metric, because the counter and
    the document both end up in a correct state. Never allowed to affect the
    decrement it reports on.
    """
    try:
        cloudwatch.put_metric_data(
            Namespace=METRIC_NAMESPACE,
            MetricData=[{"MetricName": metric_name, "Value": 1, "Unit": "Count"}],
        )
    except Exception as e:
        logger.warning(f"Could not emit {metric_name} metric: {e}")


def _emit_counter_metric(value) -> None:
    """Publish the post-decrement counter value.

    The leak that motivated this work could not be attributed to a moment in time
    because nothing ever recorded the counter, so there was no history to inspect
    — only the end state. One data point per completed document is a cheap,
    continuous series that makes the next divergence attributable.

    Never allowed to affect the decrement it reports on.
    """
    if value is None:
        return
    try:
        cloudwatch.put_metric_data(
            Namespace=METRIC_NAMESPACE,
            MetricData=[
                {
                    "MetricName": "ConcurrencyCounterActive",
                    "Value": float(value),
                    "Unit": "Count",
                }
            ],
        )
    except Exception as e:
        logger.warning(f"Could not emit concurrency counter metric: {e}")


def notify_circuit_breaker_success() -> None:
    """
    Transition circuit breaker to CLOSED if currently in HALF_OPEN state.

    Called after a successful workflow completion to signal that Bedrock
    has recovered and normal operation can resume. The DynamoDB update is
    conditional on the state still being HALF_OPEN so a concurrent alarm
    firing at the same moment (HALF_OPEN->OPEN) is not clobbered.
    """
    if not CIRCUIT_BREAKER_ENABLED:
        return

    try:
        response = concurrency_table.get_item(
            Key={"counter_id": CIRCUIT_BREAKER_ID},
            ProjectionExpression="#state",
            ExpressionAttributeNames={"#state": "state"},
        )
        item = response.get("Item")

        if not (item and item.get("state") == "HALF_OPEN"):
            return

        timestamp = datetime.now(timezone.utc).isoformat()
        try:
            concurrency_table.update_item(
                Key={"counter_id": CIRCUIT_BREAKER_ID},
                UpdateExpression="SET #state = :closed, last_checked_at = :ts REMOVE last_error, opened_at",
                ConditionExpression="#state = :expected",
                ExpressionAttributeNames={"#state": "state"},
                ExpressionAttributeValues={
                    ":closed": "CLOSED",
                    ":expected": "HALF_OPEN",
                    ":ts": timestamp,
                },
            )
        except ClientError as ce:
            if ce.response["Error"]["Code"] == "ConditionalCheckFailedException":
                logger.info(
                    "Circuit breaker no longer HALF_OPEN - skipping CLOSED transition"
                )
                return
            raise

        logger.info("Circuit breaker transitioned to CLOSED - service recovered")

        if ALERTS_TOPIC_ARN:
            try:
                sns.publish(
                    TopicArn=ALERTS_TOPIC_ARN,
                    Subject="Circuit Breaker CLOSED: Bedrock Service Recovered",
                    Message=json.dumps(
                        {
                            "circuit_breaker_state": "CLOSED",
                            "reason": "Successful workflow execution in HALF_OPEN state",
                            "timestamp": timestamp,
                        },
                        indent=2,
                    ),
                )
            except Exception as sns_error:
                logger.warning(
                    f"Failed to publish circuit breaker notification: {sns_error}"
                )

        cloudwatch.put_metric_data(
            Namespace=METRIC_NAMESPACE,
            MetricData=[
                {"MetricName": "CircuitBreakerClosed", "Value": 1, "Unit": "Count"}
            ],
        )

        if CIRCUIT_BREAKER_MANAGER_ARN:
            try:
                lambda_client.invoke(
                    FunctionName=CIRCUIT_BREAKER_MANAGER_ARN,
                    InvocationType="Event",
                    Payload=json.dumps({"action": "broadcast"}).encode("utf-8"),
                )
            except Exception as invoke_error:
                logger.warning(
                    f"Failed to broadcast circuit breaker CLOSED to AppSync: {invoke_error}"
                )
    except Exception as e:
        logger.warning(f"Error notifying circuit breaker of success: {e}")


def handler(event, context):
    logger.info(f"Processing event: {json.dumps(sanitize_event_for_logging(event))}")
    counter_value = None
    decrement_attempted = False
    # Read before the try: the error path below decrements too, and it needs the
    # same idempotency key as the happy path (a redelivery of an event whose first
    # attempt raised must not subtract a second slot).
    execution_arn = None
    if isinstance(event, dict) and isinstance(event.get("detail"), dict):
        execution_arn = event["detail"].get("executionArn")

    run_ref = None
    try:
        # Extract data from event
        input_data = json.loads(event["detail"]["input"])
        output_data = None

        if event["detail"].get("output"):
            output_data = json.loads(event["detail"]["output"])

        # Get object key from document
        try:
            if "document" in input_data:
                object_key = input_data["document"]["document_id"]
            else:
                raise ValueError("Unable to find document_id in input")
        except (KeyError, TypeError) as e:
            logger.error(f"Error extracting object_key from input: {e}")
            logger.error(f"Input data structure: {input_data}")
            raise

        workflow_status = event["detail"]["status"]

        # Review queues: is this phase 1 of a held document or a finalize run?
        # The markers (wrapper HITL_IN_PROGRESS, $.review.finalizeToken) can't
        # exist with the feature off, so every other run takes today's path.
        review_ctx = None
        if review_store() is not None:
            review_kind = review_tracker().classify_run(
                input_data, output_data, workflow_status
            )
            if review_kind != "none":
                review_ctx = review_tracker().load_context(
                    review_kind,
                    review_tracker().finalize_token_of(input_data),
                    object_key,
                    execution_arn,
                    review_store(),
                )
                if review_ctx is None:
                    # A stale or redelivered event (D70): the item moved on, so
                    # writing this run's status would overwrite a later outcome.
                    logger.info(
                        f"event=review_stale_event kind={review_kind}; only the "
                        "concurrency slot is released"
                    )
                    decrement_attempted = True
                    counter_value = decrement_counter(execution_arn)
                    return {
                        "statusCode": 200,
                        "body": {
                            "object_key": object_key,
                            "workflow_status": workflow_status,
                            "completion_time": None,
                            "counter_value": counter_value,
                        },
                    }

        # A routing rule's run_from outcome: this run ended so the document runs
        # again, and the run that follows is queued below, after this run's
        # writes. A redelivered event whose request was handled already writes
        # nothing: the request's routing record is gone from the row, and the
        # row is queued for, or taken by, the run that follows. A run that ended
        # QUEUED with no request this code can read is failed below, rather
        # than left queued for a run nobody queues.
        from idp_common.run_plan import (
            routing_rerun,  # type: ignore[import-untyped]
        )

        rerun = None
        rerun_lost = False
        if workflow_status == "SUCCEEDED" and review_ctx is None:
            rerun = routing_rerun.rerun_of(output_data)
            # The wire value SetRoutingRerunStatus puts on the output wrapper.
            rerun_lost = (
                rerun is None and document_wrapper_status(output_data) == "QUEUED"
            )
            if rerun is not None and routing_rerun.already_handed_off(
                document_service, object_key, execution_arn or ""
            ):
                logger.info(
                    "event=routing_rerun_stale_event; only the concurrency slot "
                    "is released"
                )
                decrement_attempted = True
                counter_value = decrement_counter(execution_arn)
                return {
                    "statusCode": 200,
                    "body": {
                        "object_key": object_key,
                        "workflow_status": workflow_status,
                        "completion_time": None,
                        "counter_value": counter_value,
                    },
                }

        def announce(final_status: Optional[Status]) -> None:
            """The final status of a document whose run that follows a routing
            rule asked for, and which is not queued."""
            if final_status is not None:
                _announce_final_status(
                    object_key,
                    final_status,
                    execution_arn=execution_arn,
                    workflow_status=workflow_status,
                    remaining_ms=getattr(context, "get_remaining_time_in_millis", None),
                )

        # Update document completion status
        hand_off = rerun is not None or rerun_lost
        updated_doc = update_document_completion(
            object_key,
            workflow_status,
            output_data,
            review_ctx,
            execution_arn=execution_arn,
            input_data=input_data,
            rerun=hand_off,
            execution_error=event["detail"].get("error"),
            execution_cause=event["detail"].get("cause"),
            remaining_ms=getattr(context, "get_remaining_time_in_millis", None),
        )

        if hand_off and updated_doc is not None and updated_doc.status != Status.QUEUED:
            # The completion write was refused. An abort that landed after the
            # run ended stands: the run that follows is not queued, and the
            # routing record goes into the history. Another run on the row means
            # a delivery of this event handled it already.
            if updated_doc.status == Status.ABORTED:
                routing_rerun.abandon(
                    document_service,
                    _history_store_or_none(),
                    object_key,
                    execution_arn or "",
                    reason=routing_rerun.NOT_RUN_ABORTED,
                    message=routing_rerun.ABORTED_MESSAGE,
                    request=rerun,
                    from_profile=getattr(updated_doc, "config_version", None),
                    at_ms=event["detail"].get("stopDate"),
                )
                finish_job_file(object_key, Status.ABORTED)
                record_run_finished(
                    updated_doc,
                    object_key,
                    workflow_status,
                    execution_arn,
                    stop_date=event["detail"].get("stopDate"),
                )
                announce(Status.ABORTED)
            else:
                logger.info(
                    "event=routing_rerun_stale_event; only the concurrency slot "
                    "is released"
                )
            decrement_attempted = True
            counter_value = decrement_counter(execution_arn)
            return {
                "statusCode": 200,
                "body": {
                    "object_key": object_key,
                    "workflow_status": workflow_status,
                    "completion_time": None,
                    "counter_value": counter_value,
                },
            }

        # A REDACTED_SUPERSEDED original was deleted (redact-copy-and-stop): there
        # is no document to record a run/metrics for, and its output artifacts are
        # gone. Skip run-record + metrics; the counter is still decremented below
        # exactly once. (updated_doc is a real Document, so no None deref.)
        superseded = (
            updated_doc is not None
            and getattr(updated_doc, "status", None) == Status.REDACTED_SUPERSEDED
        )

        # Publish metrics for successful executions
        if workflow_status == "SUCCEEDED" and not superseded:
            # Record this run as an immutable document version (S3-version
            # manifest + run record) before anything can overwrite outputs.
            if not updated_doc.workflow_execution_arn:
                updated_doc.workflow_execution_arn = execution_arn
            # Use the execution's stable stopDate (epoch millis) for the run_id
            # timestamp so an at-least-once redelivery of this SUCCEEDED event
            # dedupes to the same run_id instead of minting a duplicate version.
            run_timestamp = None
            stop_date = event["detail"].get("stopDate")
            if stop_date:
                run_timestamp = datetime.fromtimestamp(
                    stop_date / 1000, tz=timezone.utc
                ).isoformat()
            # Belt-and-braces, mirroring put_latency_metrics below it.
            # record_document_run() already wraps its whole body in
            # `except Exception` and documents "Never raises", so nothing
            # escapes it today — a DynamoDB throttle or S3 error in that
            # history/audit write is already swallowed there, and this guard
            # changes no current behaviour. It earns its keep only if that
            # contract is ever broken by an edit inside the function, and even
            # then what it protects is the REST of the terminal handling
            # (latency metrics, circuit-breaker notify) and the 200 response —
            # not the decrement, which the error path below performs anyway.
            run_kind, run_outcome = run_record_labels(
                review_ctx, input_data, rerun is not None
            )
            record_run = True
            if review_ctx is not None:
                # A rejected document has no final output to pin.
                record_run = review_ctx.outcome != "rejected"
            try:
                if record_run:
                    run_ref = record_document_run(
                        updated_doc,
                        run_timestamp=run_timestamp,
                        run_kind=run_kind,
                        run_outcome=run_outcome,
                    )
            except Exception as run_error:
                logger.error(
                    f"Failed to record document run: {run_error}", exc_info=True
                )
                # Continue processing even if the run record fails

            try:
                # Not for a run a routing rule replaced: the document's latency
                # is measured when its last run ends.
                if not hand_off:
                    logger.info("Workflow succeeded, publishing latency metrics")
                    put_latency_metrics(updated_doc)
            except Exception as metrics_error:
                logger.error(
                    f"Failed to publish metrics: {metrics_error}", exc_info=True
                )
                # Continue processing even if metrics fail

            # Notify circuit breaker of successful workflow (for HALF_OPEN recovery)
            notify_circuit_breaker_success()
        else:
            logger.info(
                f"Workflow did not succeed (status: {workflow_status}), "
                "skipping latency metrics"
            )

        finished_run_id = None
        if not superseded and updated_doc is not None:
            finished_run_id = getattr(run_ref, "run_id", None) or _recorded_run_id(
                updated_doc, event, workflow_status
            )
            finished_kind, finished_outcome = run_record_labels(
                review_ctx, input_data, rerun is not None
            )
            record_run_finished(
                updated_doc,
                object_key,
                workflow_status,
                execution_arn,
                stop_date=event["detail"].get("stopDate"),
                run_id=finished_run_id,
                run_kind=finished_kind,
                outcome=finished_outcome,
            )

        # After every write of this run, so none of them can overwrite the
        # document the run that follows starts from.
        if rerun is not None and updated_doc is not None:
            announce(
                queue_routing_rerun(
                    updated_doc,
                    object_key,
                    rerun,
                    execution_arn,
                    run_id=finished_run_id,
                    stop_date=event["detail"].get("stopDate"),
                )
            )
        elif rerun_lost:
            # The run ended QUEUED for a run a routing rule asked for, and its
            # request cannot be read (a version mismatch between the stacks is
            # the realistic cause): nothing would ever queue it.
            logger.error(
                f"{object_key} ended queued for a run a routing rule asked for, "
                "and the request in the execution output cannot be read; failing "
                "the document"
            )
            _emit_event_metric("RoutingRerunUnreadable")
            routing_rerun.abandon(
                document_service,
                _history_store_or_none(),
                object_key,
                execution_arn or "",
                reason=routing_rerun.NOT_RUN_UNREADABLE,
                message=_UNREADABLE_MESSAGE,
                run_id=finished_run_id,
                at_ms=event["detail"].get("stopDate"),
            )
            announce(
                fail_routing_rerun(
                    object_key,
                    code="routing_rerun_unreadable",
                    message=_UNREADABLE_MESSAGE,
                    reason=routing_rerun.NOT_RUN_UNREADABLE,
                )
            )
        elif workflow_status != "SUCCEEDED":
            # A run that did not succeed may have ended after its routing step
            # kept a routing record on the row, for a run it never asked for.
            # Moved into the history here, where every execution ends.
            routing_rerun.abandon(
                document_service,
                _history_store_or_none(),
                object_key,
                execution_arn or "",
                reason=workflow_status.lower(),
                message=(
                    f"The run ended {workflow_status} before the run a routing "
                    "rule asked for could be queued."
                ),
                run_id=finished_run_id,
                at_ms=event["detail"].get("stopDate"),
            )

        # Review writes come before the decrement, which runs exactly once
        # either way; a review failure is re-raised after it (the sweeper heals).
        if review_ctx is not None:
            try:
                import idp_common.s3 as s3_module  # type: ignore[import-untyped]
                from idp_common.review_queues import (
                    notify as review_notify,  # type: ignore[import-untyped]
                )

                review_tracker().after_completion(
                    review_ctx,
                    workflow_status=workflow_status,
                    run_ref=run_ref,
                    document=updated_doc,
                    store=review_store(),
                    s3=s3_module,
                    output_bucket=OUTPUT_BUCKET or "",
                    notifier=review_notify,
                    document_service=document_service,
                    retention_days=DATA_RETENTION_IN_DAYS,
                )
            finally:
                decrement_attempted = True
                counter_value = decrement_counter(execution_arn)
        else:
            # Always decrement counter
            decrement_attempted = True
            counter_value = decrement_counter(execution_arn)

        return {
            "statusCode": 200,
            "body": {
                "object_key": object_key,
                "workflow_status": workflow_status,
                "completion_time": updated_doc.completion_time,
                "counter_value": counter_value,
            },
        }

    except Exception as e:
        logger.error(f"Unexpected error in handler: {str(e)}", exc_info=True)
        # Always try to decrement counter in case of any error — but only if we
        # never got as far as trying. decrement_counter() now retries internally
        # and raises when it truly cannot apply the write, so calling it a second
        # time here would only risk a double-subtract (a write that landed but
        # answered with an error) without adding a chance of success. The
        # per-execution marker makes that double-subtract impossible now, but the
        # guard stays: a second attempt still adds nothing.
        if not decrement_attempted:
            decrement_counter(execution_arn)
        raise
