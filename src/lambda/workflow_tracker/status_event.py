# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The "IDP Document Status Change" event, published after a final status is written.

A consumer of the Step Functions "Execution Status Change" event runs beside the
workflow tracker, which consumes the same event and writes the document's final
status, so it can read the tracking record before that write. This event is
published to the account's default event bus only after the write has succeeded, so
a consumer that reacts to it reads the final record (#2437). Its shape is a
supported contract, documented in ``docs/document-status-events.md``.

Publishing never fails the tracker: a ``PutEvents`` call that fails, or that
reports a failed entry, is retried alone a bounded number of times, never past the
invocation's remaining time, and then logged, counted in the
``DocumentStatusEventPublishFailed`` metric and given up. Retrying the whole
tracker invocation instead would repeat its other writes, which are not all
idempotent.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)

SOURCE = "idp.workflow-tracker"
DETAIL_TYPE = "IDP Document Status Change"
#: The version of the detail's shape. Raised only for a change a consumer must
#: handle; adding a field does not raise it.
SCHEMA_VERSION = "1"

MAX_ATTEMPTS = 3
BACKOFF_SECONDS = (0.2, 0.5)
#: Never start an attempt with less than this much of the invocation left, so the
#: rest of the tracker (the concurrency slot release above all) still runs: one
#: attempt can take about 6 s (the client's 2 s connect and 4 s read timeouts,
#: with no SDK retry), which leaves at least 6 s for what follows.
RESERVE_MS = 12000
#: EventBridge accepts an entry up to 256 KB; the execution's cause is the only
#: field that can approach it, so it is cut to this many characters.
MAX_CAUSE_CHARS = 8192

FAILURE_METRIC = "DocumentStatusEventPublishFailed"


def build_detail(
    *,
    document_id: str,
    status: str,
    execution_arn: Optional[str],
    workflow_status: str,
    error: Optional[str],
    cause: Optional[str],
    stack_name: Optional[str],
) -> Dict[str, Any]:
    """The event's ``detail``. Every key is always present; absent values are null."""
    if cause is not None and len(cause) > MAX_CAUSE_CHARS:
        cause = cause[:MAX_CAUSE_CHARS]
    return {
        "schema_version": SCHEMA_VERSION,
        "document_id": document_id,
        "status": status,
        "execution_arn": execution_arn,
        "workflow_status": workflow_status,
        "error": error,
        "cause": cause,
        "stack_name": stack_name,
    }


def publish(
    events_client: Any,
    detail: Dict[str, Any],
    *,
    remaining_ms: Optional[Callable[[], int]] = None,
    emit_metric: Callable[[str], None] = lambda _name: None,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Put one status-change event on the default bus. Never raises.

    Returns whether EventBridge accepted it. ``remaining_ms`` is the invocation's
    ``get_remaining_time_in_millis``; with it, no attempt starts with less than
    :data:`RESERVE_MS` left.
    """
    entry = {
        "Source": SOURCE,
        "DetailType": DETAIL_TYPE,
        "Detail": json.dumps(detail, default=str),
        "EventBusName": "default",
    }
    if detail.get("execution_arn"):
        entry["Resources"] = [detail["execution_arn"]]
    reason = "not attempted"
    for attempt in range(MAX_ATTEMPTS):
        if remaining_ms is not None and remaining_ms() < RESERVE_MS:
            reason = (
                f"{reason}; stopped, less than {RESERVE_MS} ms of the invocation left"
            )
            break
        try:
            response = events_client.put_events(Entries=[entry])
            failed = int(response.get("FailedEntryCount") or 0)
            if not failed:
                logger.info(
                    f"Published {DETAIL_TYPE} for {detail.get('document_id')}: "
                    f"{detail.get('status')}"
                )
                return True
            first = (response.get("Entries") or [{}])[0]
            reason = (
                f"entry refused: {first.get('ErrorCode')} {first.get('ErrorMessage')}"
            )
        except Exception as exc:  # noqa: BLE001 - reported, never raised
            reason = f"{type(exc).__name__}: {exc}"
        if attempt + 1 < MAX_ATTEMPTS:
            sleep(BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)])
    logger.error(
        f"Could not publish {DETAIL_TYPE} for {detail.get('document_id')} "
        f"(status {detail.get('status')}): {reason}. The tracking record is written; "
        "only the event is missing."
    )
    emit_metric(FAILURE_METRIC)
    return False
