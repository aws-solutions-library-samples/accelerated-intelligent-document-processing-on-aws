# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The consumer-facing review status object, ``<docKey>/review/status.json``.

The contract (canonical in ``README.md``): only routed documents have one;
``in_review`` is written before the item is claimable, and again whenever a
review result is recorded; ``complete`` / ``rejected`` / ``not_reviewed`` is
written after the tracking status, reporting rows and final manifest; deletion
means the review was withdrawn. Events are at-least-once and unordered, so
consumers read the object and use ``sequence``.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Optional

from .models import (
    ReviewItemRecord,
    ReviewResultEntry,
    RunRef,
    StatusObject,
    StatusPolicyFailure,
    StatusReason,
    StatusReviewResult,
    StatusRoutedBy,
    StatusTimestamps,
)
from .review_results import latest_and_earlier
from .statuses import ReviewResult, ReviewStatus

logger = logging.getLogger(__name__)

#: Every object is written as 1.2: the review-result fields, and ``results``
#: when the document has questionnaire results in its current processing.
SCHEMA_VERSION = "1.2"
STATUS_SEGMENT = "review/status.json"


def status_key(doc_key: str) -> str:
    return f"{doc_key}/{STATUS_SEGMENT}"


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _status_result(entry: ReviewResultEntry) -> StatusReviewResult:
    return StatusReviewResult(**entry.model_dump())


def build_status(
    item: ReviewItemRecord,
    status: ReviewStatus,
    *,
    sequence: int,
    run_id: Optional[str],
    machine_ref: Optional[RunRef],
    final_ref: Optional[RunRef],
    now: datetime,
    results: Optional[list[dict[str, Any]]] = None,
) -> StatusObject:
    """The status object; ``results`` (any at all) adds the ``results`` key."""
    final = status in (
        ReviewStatus.COMPLETE,
        ReviewStatus.REJECTED,
        ReviewStatus.NOT_REVIEWED,
    )
    reviewed = status in (ReviewStatus.COMPLETE, ReviewStatus.REJECTED)
    routed_by = item.routed_by
    latest, earlier = latest_and_earlier(item)
    rejected = latest is not None and latest.result is ReviewResult.REJECTED
    return StatusObject(
        schema_version=SCHEMA_VERSION,
        results=list(results) if results else None,
        document_key=item.doc_key,
        status=status.value,
        sequence=sequence,
        cycle_id=item.cycle_id,
        profile=item.profile,
        queue=item.queue,
        run_id=run_id,
        machine_output=machine_ref,
        final_output=(
            final_ref
            if status in (ReviewStatus.COMPLETE, ReviewStatus.NOT_REVIEWED)
            else None
        ),
        reasons=[StatusReason(**r.model_dump()) for r in item.reasons],
        reason_count=item.reason_count,
        sections_in_review=list(item.sections),
        escalated=item.escalated,
        disposition=item.disposition if reviewed else None,
        reviewer=item.disposed_by if reviewed else None,
        reject_reason=latest.review_reason_label if rejected and latest else None,
        reject_note=latest.review_note if rejected and latest else None,
        routed_by=(
            StatusRoutedBy(
                table_id=routed_by.table_id,
                rule_id=routed_by.rule_id,
                rule_label=routed_by.rule_label,
                placed_queue=routed_by.placed_queue,
                fallback_reason=routed_by.fallback_reason,
                reason=routed_by.reason,
                reason_source=routed_by.reason_source,
                policy_failures=[
                    StatusPolicyFailure(**failure.model_dump())
                    for failure in routed_by.policy_failures
                ],
                policy_failure_count=routed_by.policy_failure_count,
            )
            if routed_by is not None
            else None
        ),
        review_result=latest.result if latest else None,
        review_reason=latest.review_reason if latest else None,
        review_reason_label=latest.review_reason_label if latest else None,
        review_target=latest.review_target if latest else None,
        review_note=latest.review_note if latest else None,
        reviewed_by=latest.reviewed_by if latest else None,
        reviewed_at=latest.reviewed_at if latest else None,
        review_queue=latest.review_queue if latest else None,
        review_results=[_status_result(e) for e in earlier],
        timestamps=StatusTimestamps(
            enqueued_at=item.enqueued_at,
            disposed_at=item.disposed_at if final else None,
            finalized_at=_iso(now) if final else None,
            updated_at=_iso(now),
        ),
    )


def publish(
    store: Any,
    s3: Any,
    bucket: str,
    item: ReviewItemRecord,
    status: ReviewStatus,
    *,
    run_id: Optional[str],
    machine_ref: Optional[RunRef],
    final_ref: Optional[RunRef],
    now: datetime,
    results: Optional[list[dict[str, Any]]] = None,
) -> StatusObject:
    """Take the next ``StatusSequence`` on the item, then write the object.

    ``results`` are the questionnaire results of the document's current
    processing; with any, the object has a ``results`` key.

    The sequence is taken under the item's ``Version`` (the item is written
    whole elsewhere, so an unversioned counter would be overwritten); a race
    re-reads the item and retries. The object is written after the sequence is
    taken, so its ``sequence`` is always the latest. A review action that already
    bumped the sequence in its own item write calls :func:`write` instead.
    """
    from idp_common.dynamodb.client import DynamoDBTransactionCanceledError

    current = item
    for attempt in range(5):
        sequence = current.status_sequence + 1
        try:
            store.transition(
                current.doc_key,
                expected_version=current.version,
                set_={"StatusSequence": sequence},
            )
            break
        except DynamoDBTransactionCanceledError:
            fresh = store.get_item(current.doc_key)
            if fresh is None or fresh.cycle_id != item.cycle_id or attempt == 4:
                raise
            current = fresh
    return write(
        s3,
        bucket,
        current,
        status,
        sequence=sequence,
        run_id=run_id,
        machine_ref=machine_ref,
        final_ref=final_ref,
        now=now,
        results=results,
    )


def write(
    s3: Any,
    bucket: str,
    item: ReviewItemRecord,
    status: ReviewStatus,
    *,
    sequence: int,
    run_id: Optional[str],
    machine_ref: Optional[RunRef],
    final_ref: Optional[RunRef] = None,
    now: datetime,
    results: Optional[list[dict[str, Any]]] = None,
) -> StatusObject:
    """Write the object at ``sequence``, which the caller has already taken."""
    obj = build_status(
        item,
        status,
        sequence=sequence,
        run_id=run_id,
        machine_ref=machine_ref,
        final_ref=final_ref,
        now=now,
        results=results,
    )
    latest, _ = latest_and_earlier(item)
    s3.write_content(
        obj.dump(),
        bucket,
        status_key(item.doc_key),
        "application/json",
        metadata={
            "review-status": status.value,
            "review-cycle-id": item.cycle_id,
            "review-schema-version": obj.schema_version,
            # The value only: never a reason label or a note.
            **({"review-result": latest.review_result} if latest else {}),
        },
    )
    logger.info(
        "event=review_status_published status=%s sequence=%d", status.value, sequence
    )
    return obj


def delete(s3: Any, bucket: str, doc_key: str) -> None:
    """Withdraw: remove the status object (absence means withdrawn)."""
    s3.delete_content(bucket, status_key(doc_key))
