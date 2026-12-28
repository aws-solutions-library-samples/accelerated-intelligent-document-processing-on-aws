# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The one place review queues post Inbox messages (FR-38).

Every function here never raises: a failed notice must not fail a claim, a
disposition or a sweep. Bodies name the document basename (a case item's title) and
the queue, never notes or draft contents.

Each notice carries a message key and its arguments (``message_key``,
``message_args``), which the web UI words in the reader's language from its catalog
(``src/ui/src/components/inbox/server-messages.ts``); ``title`` and ``body`` are the
same text in English, stored for any reader that does not know the key.
"""

from __future__ import annotations

import logging
from typing import Any, Optional, Sequence

from idp_common.notifications import notify
from idp_common.notifications.links import (
    bulk_job_link,
    case_item_link,
    document_edit_link,
)
from idp_common.notifications.models import MAX_GROUPS, MAX_USERS

from .models import QueueRef, ReviewItemRecord

logger = logging.getLogger(__name__)

SOURCE = "review-queues"


def _basename(doc_key: str) -> str:
    return doc_key.rsplit("/", 1)[-1] or doc_key


def _title(item: ReviewItemRecord) -> str:
    """What a notice calls the item: its case's title, or the document's basename."""
    return item.case.title if item.case is not None else _basename(item.doc_key)


def _link(item: ReviewItemRecord) -> str:
    """The item's page: a case item's, or the document's edit page."""
    if item.subject == "case":
        return case_item_link(item.doc_key)
    return document_edit_link(item.doc_key)


def _metric_failure() -> None:
    try:
        from idp_common.metrics import put_metric

        put_metric("ReviewNoticeFailures", 1)
    except Exception:  # noqa: BLE001 — metrics must not fail the producer
        logger.debug("ReviewNoticeFailures metric not published", exc_info=True)


def _post(
    *,
    type_id: str,
    title: str,
    body: str,
    link: str,
    users: Sequence[str] = (),
    groups: Sequence[str] = (),
    dedupe_key: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    severity: Optional[str] = None,
    message_key: Optional[str] = None,
    message_args: Optional[dict[str, Any]] = None,
) -> int:
    """Post in chunks of ≤ 100 users and ≤ 10 groups; return the number of calls."""
    users = [u for u in dict.fromkeys(u.strip().lower() for u in users) if u]
    groups = [g for g in dict.fromkeys(groups) if g]
    if not users and not groups:
        return 0
    user_chunks = [
        users[i : i + MAX_USERS] for i in range(0, len(users), MAX_USERS)
    ] or [[]]
    group_chunks = [
        groups[i : i + MAX_GROUPS] for i in range(0, len(groups), MAX_GROUPS)
    ] or [[]]
    calls = 0
    pairs = [(u, []) for u in user_chunks if u] + [([], g) for g in group_chunks if g]
    for chunk_users, chunk_groups in pairs:
        calls += 1
        try:
            result = notify(
                type_id=type_id,
                title=title,
                body=body,
                source=SOURCE,
                users=chunk_users,
                groups=chunk_groups,
                link=link,
                dedupe_key=dedupe_key,
                idempotency_key=idempotency_key,
                **({"severity": severity} if severity else {}),
                **(
                    {"message_key": message_key, "message_args": message_args}
                    if message_key
                    else {}
                ),
            )
            if result is None:
                logger.debug("event=review_notice_skipped type=%s", type_id)
        except Exception:  # noqa: BLE001 — never fail the producer
            logger.error("event=review_notice_failed type=%s", type_id, exc_info=True)
            _metric_failure()
    return calls


def queue_items_waiting(
    store: Any, ref: QueueRef, members: tuple[Sequence[str], Sequence[str]], now_ms: int
) -> bool:
    """Tell a queue's members that items wait (debounced per queue, 10 minutes)."""
    groups, emails = members
    if not groups and not emails:
        return False
    try:
        if not store.try_announce(ref, now_ms):
            return False
    except Exception:  # noqa: BLE001
        logger.error("event=review_announce_failed", exc_info=True)
        _metric_failure()
        return False
    _post(
        type_id="review.queue_items_waiting",
        title=f"{ref.queue}: documents waiting",
        body=f"Documents are waiting for review in **{ref.queue}** ({ref.profile}).",
        link="/review-queues",
        users=emails,
        groups=groups,
        dedupe_key=f"review-queue:{ref.profile}#{ref.queue}",
        message_key="review.queueItemsWaiting",
        message_args={"queue": ref.queue, "profile": ref.profile},
    )
    return True


def item_reassigned(item: ReviewItemRecord, owner_email: str) -> None:
    _post(
        type_id="review.item_reassigned",
        title=_title(item),
        body=f"An Admin assigned **{_title(item)}** in queue **{item.queue}** to you.",
        link=_link(item),
        users=[owner_email],
        idempotency_key=f"review-reassign:{item.cycle_id}#{item.version}",
        message_key="review.itemReassigned",
        message_args={"item": _title(item), "queue": item.queue},
    )


def claim_released(
    item: ReviewItemRecord, former_owner_email: str, reason: str
) -> None:
    reasons = {
        "force_release": "An Admin released your claim.",
        "move": "An Admin moved the item to another queue.",
        "reprocessed": "The document was reprocessed, so its review was withdrawn.",
        "reassign": "An Admin assigned the item to another reviewer.",
    }
    # The message key names the reason's wording; one the UI does not know reads as
    # "your claim ended", as the English does.
    variant = {
        "force_release": "forceRelease",
        "move": "move",
        "reprocessed": "reprocessed",
        "reassign": "reassign",
        "take_over": "takeOver",
        "skipped": "skipped",
    }.get(reason, "ended")
    if reason == "take_over":
        # The draft is keyed by item and cycle, so the Admin carries on from it.
        body = "An Admin took over the item to finish it. Your draft stays with it."
    elif reason == "skipped":
        # Skip review and Skip All Reviews: the draft is not applied. Never a note.
        body = (
            "The review was skipped; the document completes with its machine results."
        )
    else:
        body = f"{reasons.get(reason, 'Your claim ended.')} Your draft is kept."
    _post(
        type_id="review.claim_released",
        title=f"{_title(item)}: claim released",
        body=body,
        link=_link(item),
        users=[former_owner_email],
        idempotency_key=f"review-release:{item.cycle_id}#{item.version}",
        message_key=f"review.claimReleased.{variant}",
        message_args={"item": _title(item)},
    )


def claim_expiring(item: ReviewItemRecord) -> None:
    if not item.owner_email:
        return
    _post(
        type_id="review.claim_expiring",
        title=f"{_title(item)}: claim expiring",
        body="Your claim expires soon. Keep working on the item to renew it.",
        link=_link(item),
        users=[item.owner_email],
        dedupe_key=f"review-lease:{item.cycle_id}:{item.owner_key}",
        idempotency_key=f"review-lease-warn:{item.cycle_id}:{item.lease_expires_at_ms}",
        message_key="review.claimExpiring",
        message_args={"item": _title(item)},
    )


def claim_expired(item: ReviewItemRecord) -> None:
    if not item.owner_email:
        return
    _post(
        type_id="review.claim_expired",
        title=f"{_title(item)}: claim expired",
        body="Your claim expired and the item is back in its queue. Your draft is kept.",
        link=_link(item),
        users=[item.owner_email],
        dedupe_key=f"review-lease:{item.cycle_id}:{item.owner_key}",
        idempotency_key=f"review-lease-expired:{item.cycle_id}:{item.lease_expires_at_ms}",
        message_key="review.claimExpired",
        message_args={"item": _title(item)},
    )


def task_reminder(item: ReviewItemRecord) -> None:
    """An assigned item is still open after its queue's time limit."""
    if not item.owner_email:
        return
    action = "Answer" if item.subject == "case" else "Annotate and complete"
    _post(
        type_id="review.task_reminder",
        title=f"{_title(item)}: still to complete",
        body=(
            f"**{_title(item)}** in queue **{item.queue}** was assigned to "
            f"you and is still open. {action} it from Home › Tasks."
        ),
        link=_link(item),
        users=[item.owner_email],
        dedupe_key=f"review-task:{item.cycle_id}:{item.owner_key}",
        idempotency_key=f"review-task-reminder:{item.cycle_id}:{item.claimed_at_ms}",
        message_key=(
            "review.taskReminder.case"
            if item.subject == "case"
            else "review.taskReminder.document"
        ),
        message_args={"item": _title(item), "queue": item.queue},
    )


def bulk_job_finished(job: Any) -> int:
    """Tell the requester a bulk Skip All Reviews job finished, failed or was
    cancelled (``job`` is a ``BulkJobView``). Warning severity when anything failed
    or was not attempted."""
    counts = {c.outcome.value: c.count for c in job.counts}
    skipped = counts.get("SKIPPED", 0)
    trouble = (
        counts.get("FAILED", 0)
        + counts.get("RESUBMIT_FAILED", 0)
        + counts.get("NOT_ATTEMPTED", 0)
    )
    failed = job.status.value == "FAILED"
    cancelled = job.status.value == "CANCELLED"
    title = (
        "Bulk Skip All Reviews failed"
        if failed
        else f"Bulk Skip All Reviews cancelled: {skipped} skipped of {job.total}"
        if cancelled
        else f"Bulk Skip All Reviews finished: {skipped} skipped of {job.total}"
    )
    body = (
        f"{skipped} skipped, {job.processed} processed"
        + (
            f", {trouble} needs attention"
            if trouble == 1
            else f", {trouble} need attention"
            if trouble
            else ""
        )
        + (f". Error: {job.error}" if failed and job.error else ".")
    )
    variant = (
        ("failedWithError" if job.error else "failed")
        if failed
        else "cancelled"
        if cancelled
        else "finished"
    )
    return _post(
        type_id="review.bulk_job_finished",
        title=title,
        body=body,
        link=bulk_job_link(job.job_id),
        users=[job.requester_key],
        dedupe_key=f"bulk-job-{job.job_id}",
        severity="warning" if (failed or trouble) else "info",
        message_key=f"review.bulkJob.{variant}",
        message_args={
            "skipped": skipped,
            "total": job.total,
            "processed": job.processed,
            "trouble": trouble,
            **({"error": str(job.error)} if failed and job.error else {}),
        },
    )
