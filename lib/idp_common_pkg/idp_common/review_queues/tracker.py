# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What the WorkflowTracker does for the two runs of a review-queue document.

Write order (D17):

* **Hold** (phase 1 SUCCEEDED, wrapper ``HITL_IN_PROGRESS``): document status →
  reporting → run record (``review_phase1``) → tracking review attributes →
  ``review/status.json`` = ``in_review`` → activation (HOLDING → OPEN, only for
  this execution) → registry → debounced notice. ``in_review`` exists before the
  item is claimable, and a redelivered event can't reactivate anything. A run
  that follows a completed review and ends held again (a routing rule placed the
  reviewed document in a queue) is a hold too: its input carries a finalize
  token, and its output says ``HITL_IN_PROGRESS``, which decides.
* **Finalize** (SUCCEEDED): document status (with the phase-1 metering merged) →
  reporting (finalize-only metering) → run record (``review_final``; none for
  rejected) → tracking review attributes → status object **last** → item
  terminal (only for this token). An item whose review was skipped (Skip review,
  Skip All Reviews) completes like ``complete`` with the machine results, and its
  status object is written as ``not_reviewed``, so consumers never read the skip
  as an approval.

An item whose queue was deleted while it was HOLDING is activated in the Default
queue.

The tracker calls these between its own steps; :func:`after_completion` raises on
failure so the tracker can re-raise after its slot decrement.
"""

from __future__ import annotations

import copy
import json
import logging
from datetime import datetime, timezone
from typing import Any, Literal, Mapping, Optional

from . import keys, status_object
from .finalize import is_finalize_token
from .models import ReviewReportingInfo, RunRef, TrackerReviewContext
from .queue_defs import DEFAULT_QUEUE_ID
from .results import document_results
from .review_results import latest_and_earlier
from .statuses import MACHINE_RESULT_DISPOSITIONS, QueueItemState, ReviewStatus

logger = logging.getLogger(__name__)

#: Phase-1 metering kept on the item for the finalize merge (else omitted).
MAX_METERING_JSON = 100_000

RunKind = Literal["none", "hold", "finalize"]


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def finalize_token_of(input_data: Any) -> Optional[str]:
    review = (input_data or {}).get("review") if isinstance(input_data, dict) else None
    token = review.get("finalizeToken") if isinstance(review, dict) else None
    return token if is_finalize_token(token) else None


def classify_run(input_data: Any, output_data: Any, workflow_status: str) -> RunKind:
    """``hold`` (SUCCEEDED at the review point), ``finalize`` (input carries a token) or ``none``.

    The hold is tested first: a finalize run that a routing rule held again
    carries a token and ends at the review point, and it is the new placement
    that has to be activated.
    """
    from idp_common.models import Status, document_wrapper_status

    if (
        workflow_status == "SUCCEEDED"
        and document_wrapper_status(output_data) == Status.HITL_IN_PROGRESS.value
    ):
        return "hold"
    if finalize_token_of(input_data):
        return "finalize"
    return "none"


def load_context(
    kind: RunKind,
    token: Optional[str],
    object_key: str,
    execution_arn: Optional[str],
    store: Any,
) -> Optional[TrackerReviewContext]:
    """The live item this run belongs to, or ``None`` (a stale event, D70)."""
    if kind == "none" or store is None:
        return None
    item = store.get_item(object_key)
    if item is None:
        return None
    if kind == "hold":
        if (
            item.state == QueueItemState.HOLDING.value
            and item.phase1_execution_arn == execution_arn
        ):
            return TrackerReviewContext(kind="hold", item=item)
        return None
    if item.state == QueueItemState.FINALIZING.value and item.finalize_token == token:
        outcome = "rejected" if item.disposition == "rejected" else "complete"
        return TrackerReviewContext(
            kind="finalize", item=item, token=token, outcome=outcome
        )
    return None


def apply_overrides(ctx: TrackerReviewContext, processed_doc: Any) -> tuple[Any, Any]:
    """Set the review fields on the tracked document.

    Returns ``(tracking_doc, reporting_doc)``. For a finalize run the phase-1
    usage goes into the tracking document's ``metering_baseline``, so the
    tracking row (baseline + own, see ``cumulative_metering``) carries phase 1 +
    finalize while ``metering`` keeps only the finalize run's own usage. The
    reporting copy is taken before the baseline changes and has the same own
    usage, so reporting never counts phase 1 twice.

    A hold whose item carries the usage of earlier runs (a reviewed document
    placed in a queue again) is treated the same way: the carried usage goes
    into the baseline, and reporting gets a copy taken before.
    """
    from idp_common.utils import merge_metering_data

    if ctx.kind == "hold":
        processed_doc.hitl_status = ReviewStatus.IN_REVIEW.value
        carried_json = ctx.item.carried_metering_json
        if not carried_json:
            return processed_doc, processed_doc
        reporting_doc = copy.deepcopy(processed_doc)
        carried: dict = {}
        try:
            carried = json.loads(carried_json)
        except (TypeError, ValueError):
            logger.warning("event=review_carried_metering_unreadable")
        processed_doc.metering_baseline = merge_metering_data(
            copy.deepcopy(carried),
            copy.deepcopy(getattr(processed_doc, "metering_baseline", {}) or {}),
        )
        return processed_doc, reporting_doc
    processed_doc.hitl_status = (
        ReviewStatus.REJECTED.value
        if ctx.outcome == "rejected"
        else ReviewStatus.COMPLETE.value
    )
    reporting_doc = copy.deepcopy(processed_doc)
    phase1: dict = {}
    if ctx.item.phase1_metering_json:
        try:
            phase1 = json.loads(ctx.item.phase1_metering_json)
        except (TypeError, ValueError):
            logger.warning("event=review_phase1_metering_unreadable")
    processed_doc.metering_baseline = merge_metering_data(
        copy.deepcopy(phase1),
        copy.deepcopy(getattr(processed_doc, "metering_baseline", {}) or {}),
    )
    return processed_doc, reporting_doc


def _top_reason_kind(item: Any) -> Optional[str]:
    """The first reason's kind; ``routing_rule`` for an item a rule placed with
    no confidence reason; ``None`` when there is neither."""
    if item.reasons:
        return item.reasons[0].kind
    if item.routed_by is not None and item.routed_by.rule_id:
        return "routing_rule"
    return None


#: The tracking-row attributes of the latest review result (listings read them;
#: no note is ever written to the row).
RESULT_ATTRIBUTES = (
    "ReviewResult",
    "ReviewReason",
    "ReviewReasonLabel",
    "ReviewTarget",
)


def result_attributes(item: Any) -> tuple[dict[str, str], tuple[str, ...]]:
    """The latest result's attributes to SET, and the absent ones to REMOVE."""
    latest, _ = latest_and_earlier(item)
    values = (
        {
            "ReviewResult": latest.review_result,
            "ReviewReason": latest.review_reason,
            "ReviewReasonLabel": latest.review_reason_label,
            "ReviewTarget": latest.review_target,
        }
        if latest is not None
        else {}
    )
    present = {k: v for k, v in values.items() if v}
    return present, tuple(a for a in RESULT_ATTRIBUTES if a not in present)


def reporting_info(ctx: TrackerReviewContext) -> ReviewReportingInfo:
    item = ctx.item
    latest, _ = latest_and_earlier(item)
    if ctx.kind == "hold":
        status = ReviewStatus.IN_REVIEW.value
    else:
        status = (
            ReviewStatus.REJECTED.value
            if ctx.outcome == "rejected"
            else ReviewStatus.COMPLETE.value
        )
    return ReviewReportingInfo(
        cycle_id=item.cycle_id,
        review_status=status,
        disposition=item.disposition if ctx.kind == "finalize" else None,
        profile=item.profile,
        queue=item.queue,
        reviewer=item.disposed_by if ctx.kind == "finalize" else None,
        reviewed_at=item.disposed_at if ctx.kind == "finalize" else None,
        enqueued_at=item.enqueued_at,
        reason_count=item.reason_count,
        top_reason_kind=_top_reason_kind(item),
        reject_reason=(
            latest.review_reason_label
            if ctx.outcome == "rejected"
            and latest is not None
            and latest.review_result == "rejected"
            else None
        ),
        escalated=item.escalated,
        machine_run_id=item.phase1_run_id,
        final_run_id=None,
        # As written, placeholders unfilled: reporting is read across profiles,
        # so the reason goes there without the document's values.
        routing_reason=(
            item.routed_by.reason_template or None if item.routed_by else None
        ),
    )


def _status_uri(output_bucket: str, doc_key: str) -> str:
    return f"s3://{output_bucket}/{status_object.status_key(doc_key)}"


def after_completion(
    ctx: TrackerReviewContext,
    *,
    workflow_status: str,
    run_ref: Optional[RunRef],
    document: Any,
    store: Any,
    s3: Any,
    output_bucket: str,
    notifier: Any,
    document_service: Any,
    retention_days: int,
    now: Optional[datetime] = None,
    service_factory: Any = None,
) -> None:
    """Review writes after the tracker's document, reporting and run-record writes."""
    from idp_common.dynamodb.ttl import calculate_ttl
    from idp_common.utils import cumulative_metering

    now = now or datetime.now(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    item = ctx.item
    doc_key = item.doc_key

    if ctx.kind == "hold":
        if workflow_status != "SUCCEEDED":
            return
        target = _activation_queue(store, item)
        if target is not None:
            item = item.model_copy(update=target)
        routed_by = item.routed_by
        # The results carried into this cycle (a reroute, a send-back): the latest
        # is shown on the row; none when the cycle carries none.
        result_set, result_remove = result_attributes(item)
        document_service.update_review_attributes(
            doc_key,
            {
                **result_set,
                "ReviewQueue": item.queue,
                "ReviewQueueName": _queue_name(store, item.queue),
                "ReviewCycleId": item.cycle_id,
                "ReviewStatusUri": _status_uri(output_bucket, doc_key),
                **(
                    {
                        # With the reason and the failed policy rules, so the
                        # document status has them without reading the item.
                        "ReviewRoutedBy": {
                            "tableId": routed_by.table_id,
                            "ruleId": routed_by.rule_id,
                            "ruleLabel": routed_by.rule_label,
                            "reason": routed_by.reason,
                            "policyFailures": [
                                {
                                    "ruleId": failure.rule_id,
                                    "policy": failure.policy,
                                    "name": failure.name,
                                    "reason": failure.reason,
                                    "pages": list(failure.pages),
                                }
                                for failure in routed_by.policy_failures
                            ],
                            "policyFailureCount": routed_by.policy_failure_count,
                        }
                    }
                    if routed_by is not None
                    else {}
                ),
            },
            remove_attrs=(
                "HITLReviewedBy",
                "HITLReviewedByEmail",
                "ReviewDisposedAt",
                "ReviewRejectReason",
                # An item no rule placed must not show the rule of an earlier one.
                *(() if routed_by is not None else ("ReviewRoutedBy",)),
                *result_remove,
            ),
        )
        machine_ref = run_ref
        status_object.publish(
            store,
            s3,
            output_bucket,
            item,
            ReviewStatus.IN_REVIEW,
            run_id=run_ref.run_id if run_ref else None,
            machine_ref=machine_ref,
            final_ref=None,
            now=now,
            results=document_results(document, store),
        )
        fresh = store.get_item(doc_key)
        if (
            fresh is None
            or fresh.state != QueueItemState.HOLDING.value
            or fresh.phase1_execution_arn != item.phase1_execution_arn
        ):
            logger.info("event=review_activation_skipped reason=state_changed")
            return
        active = fresh.model_copy(deep=True)
        if target is not None:
            active.queue = target["queue"]
            active.priority = target["priority"]
        active.state = QueueItemState.OPEN.value
        active.sweep_at_ms = None
        active.activated_at = _iso(now)
        active.phase1_run_id = run_ref.run_id if run_ref else None
        active.machine_manifest_uri = run_ref.manifest_uri if run_ref else None
        # The cumulative usage up to phase 1 (earlier runs' baseline + this
        # run's own), which the finalize run carries as its baseline.
        metering_json = json.dumps(cumulative_metering(document), default=str)
        if len(metering_json) > MAX_METERING_JSON:
            logger.warning(
                "event=review_phase1_metering_too_large bytes=%d", len(metering_json)
            )
            metering_json = None
        active.phase1_metering_json = metering_json
        active.expires_after = calculate_ttl(retention_days, now=now)
        if active.history_expires_after is None:
            active.history_expires_after = active.expires_after
        active.version = fresh.version + 1
        try:
            store.replace_item(
                active,
                expected_version=fresh.version,
                condition="#st = :holding AND Phase1ExecutionArn = :arn",
                values={
                    ":holding": QueueItemState.HOLDING.value,
                    ":arn": item.phase1_execution_arn,
                },
                names={"#st": "State"},
            )
        except Exception as exc:
            from idp_common.dynamodb.client import DynamoDBTransactionCanceledError

            if isinstance(exc, DynamoDBTransactionCanceledError):
                logger.info("event=review_activation_skipped reason=condition")
                return
            raise
        try:
            store.put_registry(
                active.ref,
                member_groups=active.announce_groups,
                member_emails=active.announce_emails,
                now_iso=_iso(now),
            )
        except Exception:  # noqa: BLE001 — the sweeper refreshes the registry
            logger.warning("event=review_registry_put_failed", exc_info=True)
        notifier.queue_items_waiting(
            store, active.ref, (active.announce_groups, active.announce_emails), now_ms
        )
        logger.info("event=review_activated queue=%s", active.queue)
        return

    # Finalize run.
    if workflow_status == "ABORTED":
        _withdraw(
            store, s3, output_bucket, document_service, doc_key, now, service_factory
        )
        return
    if workflow_status != "SUCCEEDED":
        # Let the sweeper retry now (FINALIZE_FAILED after the attempt limit).
        store.client.update_item(
            keys.item_key(doc_key),
            "SET SweepAtMs = :now, SweepSK = :sk ADD #v :one",
            expression_attribute_values={
                ":one": 1,
                ":now": now_ms,
                ":sk": keys.sweep_sk(now_ms, doc_key),
                ":tok": ctx.token,
                ":fin": QueueItemState.FINALIZING.value,
            },
            expression_attribute_names={"#st": "State", "#v": "Version"},
            condition_expression="#st = :fin AND FinalizeToken = :tok",
            return_values="NONE",
        )
        logger.info("event=review_finalize_run_failed status=%s", workflow_status)
        return
    rejected = ctx.outcome == "rejected"
    # Skipped (Skip review, Skip All Reviews; or removed, before Skip review
    # replaced Remove from queue): completes with the machine results, and the
    # review status object says not_reviewed.
    skipped = item.disposition in MACHINE_RESULT_DISPOSITIONS
    result_set, result_remove = result_attributes(item)
    document_service.update_review_attributes(
        doc_key,
        {
            # `disposed_by` is the reviewer's email; the document page reads the email
            # attribute first, as the legacy flow writes both.
            "HITLReviewedBy": item.disposed_by or "",
            "HITLReviewedByEmail": item.disposed_by or "",
            "ReviewDisposedAt": item.disposed_at or _iso(now),
            "ReviewStatusUri": _status_uri(output_bucket, doc_key),
            **result_set,
        },
        # No longer written (the latest result replaced it); removed so a row
        # written before review results loses it.
        remove_attrs=("ReviewRejectReason", *result_remove),
    )
    machine_ref = (
        RunRef(run_id=item.phase1_run_id, manifest_uri=item.machine_manifest_uri)
        if item.phase1_run_id
        else None
    )
    final_ref = None if rejected else run_ref
    status_object.publish(
        store,
        s3,
        output_bucket,
        item,
        ReviewStatus.REJECTED
        if rejected
        else ReviewStatus.NOT_REVIEWED
        if skipped
        else ReviewStatus.COMPLETE,
        run_id=run_ref.run_id if run_ref else None,
        machine_ref=machine_ref,
        final_ref=final_ref,
        now=now,
        results=document_results(document, store),
    )
    fresh = store.get_item(doc_key)
    if (
        fresh is None
        or fresh.state != QueueItemState.FINALIZING.value
        or fresh.finalize_token != ctx.token
    ):
        logger.info("event=review_terminal_skipped reason=state_changed")
        return
    done = fresh.model_copy(deep=True)
    done.state = (
        QueueItemState.REJECTED.value if rejected else QueueItemState.COMPLETE.value
    )
    done.sweep_at_ms = None
    done.final_run_id = final_ref.run_id if final_ref else None
    done.final_manifest_uri = final_ref.manifest_uri if final_ref else None
    done.finalized_at = _iso(now)
    done.version = fresh.version + 1
    store.replace_item(
        done,
        expected_version=fresh.version,
        condition="#st = :fin AND FinalizeToken = :tok",
        values={":fin": QueueItemState.FINALIZING.value, ":tok": ctx.token},
        names={"#st": "State"},
    )
    logger.info("event=review_finalized outcome=%s", ctx.outcome)


def _queue_name(store: Any, queue_id: str) -> str:
    """The queue's name, or its id when its definition cannot be read."""
    from .routing import queue_definitions

    try:
        definition = queue_definitions(store).get(queue_id)
    except Exception:  # noqa: BLE001 — a name is display only
        logger.warning("event=review_queue_defs_unavailable", exc_info=True)
        return queue_id
    return definition.name if definition is not None and definition.name else queue_id


def _activation_queue(store: Any, item: Any) -> Optional[dict[str, Any]]:
    """``{"queue", "priority"}`` of Default when the item's queue no longer exists.

    ``None`` keeps the item where it is (its queue exists, or the definitions
    can't be read, in which case it is activated where it is rather than not at
    all).
    """
    from .routing import queue_definitions

    try:
        defs = queue_definitions(store)
        if defs.get(item.queue) is not None:
            return None
        default = defs.get(DEFAULT_QUEUE_ID)
    except Exception:  # noqa: BLE001
        logger.warning("event=review_queue_defs_unavailable", exc_info=True)
        return None
    logger.info("event=review_requeued_to_default reason=queue_missing")
    return {
        "queue": DEFAULT_QUEUE_ID,
        "priority": default.priority if default is not None else item.priority,
    }


def _withdraw(
    store, s3, output_bucket, document_service, doc_key, now, service_factory
) -> None:
    from .directory import QueueDirectory
    from .service import ReviewQueueService

    factory = service_factory or (
        lambda: ReviewQueueService(
            store,
            QueueDirectory(),
            s3=s3,
            output_bucket=output_bucket,
            document_service=document_service,
            clock=lambda: now,
        )
    )
    factory().withdraw(doc_key, "aborted")


def replay_event(describe_execution: Mapping[str, Any]) -> dict[str, Any]:
    """A Step Functions status-change event built from ``DescribeExecution``.

    Used by the sweeper to heal a lost tracker event: the tracker deduplicates
    redelivery (run id from ``stopDate``, the per-execution decrement marker), so
    replaying a terminal event is safe.
    """

    def epoch_ms(value: Any) -> Optional[int]:
        if value is None:
            return None
        if isinstance(value, datetime):
            return int(value.timestamp() * 1000)
        return int(value)

    return {
        "version": "0",
        "source": "aws.states",
        "detail-type": "Step Functions Execution Status Change",
        "detail": {
            "executionArn": describe_execution.get("executionArn"),
            "stateMachineArn": describe_execution.get("stateMachineArn"),
            "name": describe_execution.get("name"),
            "status": describe_execution.get("status"),
            "startDate": epoch_ms(describe_execution.get("startDate")),
            "stopDate": epoch_ms(describe_execution.get("stopDate")),
            "input": describe_execution.get("input"),
            "output": describe_execution.get("output"),
        },
        "replayed": True,
    }
