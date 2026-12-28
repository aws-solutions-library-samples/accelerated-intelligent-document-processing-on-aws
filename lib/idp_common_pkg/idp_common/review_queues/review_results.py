# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Review results: how each review of a document ended.

Every action that ends a review (Complete, Reject, Release, Skip review, Skip All
Reviews, Send back) and an Admin's Move records one :class:`ReviewResultEntry` on
the queue item, inside the write the action already makes. The item keeps the
results of the document's current processing in ``recorded_results``, oldest
first and capped at :data:`MAX_REVIEW_RESULTS`; a new cycle started by a reroute,
a send-back or a routing hold carries them (:func:`carried_results`), and a
Reprocess or a re-upload starts again from none.

Pure functions only: nothing here reads or writes AWS.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping, Optional

from .exceptions import ReviewValidationError
from .models import ReviewItemRecord, ReviewResultEntry
from .queue_defs import ReasonEntry
from .statuses import QueueItemState, ReviewResult

#: The most review results an item keeps; the oldest is dropped first.
MAX_REVIEW_RESULTS = 20

#: What a refusal asks for when a result's list has entries and none was given.
_REQUIRED_MESSAGES = {
    ReviewResult.ACCEPTED: "choose a reason",
    ReviewResult.REROUTED: "choose a reroute reason",
    ReviewResult.REJECTED: "choose a reject reason",
    ReviewResult.RELEASED: "choose a release reason",
}


def record_result(
    record: ReviewItemRecord,
    result: ReviewResult,
    *,
    by: Optional[str],
    at: str,
    queue: Optional[str],
    reason: Optional[ReasonEntry] = None,
    note: Optional[str] = None,
) -> ReviewResultEntry:
    """Append a review result to ``record`` (in place) and return it."""
    entry = ReviewResultEntry(
        review_result=result.value,
        review_reason=reason.key if reason else None,
        review_reason_label=reason.label if reason else None,
        review_target=reason.target if reason else None,
        review_note=(note or "").strip() or None,
        reviewed_by=by,
        reviewed_at=at,
        review_queue=queue,
    )
    record.recorded_results = [*record.recorded_results, entry][-MAX_REVIEW_RESULTS:]
    return entry


def legacy_result(record: ReviewItemRecord) -> Optional[ReviewResultEntry]:
    """The result of an item written before review results, from its disposition."""
    disposition = record.disposition
    at = record.disposed_at or record.enqueued_at
    common = {"reviewed_by": record.disposed_by, "reviewed_at": at}
    if disposition == "complete":
        return ReviewResultEntry(
            review_result=ReviewResult.ACCEPTED.value,
            review_note=record.complete_note,
            review_queue=record.queue,
            **common,
        )
    if disposition == "rejected":
        return ReviewResultEntry(
            review_result=ReviewResult.REJECTED.value,
            review_reason=record.reject_reason,
            review_reason_label=record.reject_reason,
            review_note=record.reject_note,
            review_queue=record.queue,
            **common,
        )
    if disposition in ("removed", "skipped"):
        return ReviewResultEntry(
            review_result=ReviewResult.SKIPPED.value,
            review_note=record.complete_note,
            review_queue=record.queue,
            **common,
        )
    return None


def results_of(record: Optional[ReviewItemRecord]) -> list[ReviewResultEntry]:
    """The item's review results, oldest first (a legacy item's one, or none)."""
    if record is None:
        return []
    if record.recorded_results:
        return list(record.recorded_results)
    legacy = legacy_result(record)
    return [legacy] if legacy is not None else []


def latest_and_earlier(
    record: Optional[ReviewItemRecord],
) -> tuple[Optional[ReviewResultEntry], list[ReviewResultEntry]]:
    """The latest review result and the earlier ones (oldest first)."""
    results = results_of(record)
    if not results:
        return None, []
    return results[-1], results[:-1]


def resolve_reason(
    entries: list[ReasonEntry], reason: Optional[str], *, result: ReviewResult
) -> Optional[ReasonEntry]:
    """The entry ``reason`` names in a queue's list for ``result``.

    A reason is required when the list has entries and refused when it is not in
    the list. With an empty list no reason is asked; a reroute then is refused,
    because the queue offers none.
    """
    given = (reason or "").strip() or None
    if entries:
        if given is None:
            raise ReviewValidationError(
                "REASON_REQUIRED", _REQUIRED_MESSAGES.get(result, "choose a reason")
            )
        match = next((e for e in entries if e.key == given), None)
        if match is None:
            raise ReviewValidationError(
                "BAD_ARGUMENT", "the reason isn't in this queue's list"
            )
        return match
    if result is ReviewResult.REROUTED:
        raise ReviewValidationError("BAD_ARGUMENT", "this queue offers no reroute")
    if given is not None:
        raise ReviewValidationError(
            "BAD_ARGUMENT", "the reason isn't in this queue's list"
        )
    return None


def carried_results(
    item: Optional[ReviewItemRecord],
    *,
    finalizing: bool,
    retried: bool,
    run_kind: Optional[str],
) -> list[ReviewResultEntry]:
    """The results a new placement of the document carries from ``item``.

    Carried when the run is the item's own finalize run, a retry of the run that
    placed it, or the run a send-back started. Anything else (a Reprocess, a
    re-upload) starts from none: such a run does not always withdraw the item, so
    the item's state alone cannot tell.
    """
    if item is None:
        return []
    sent_back = (
        item.state == QueueItemState.WITHDRAWN.value
        and item.withdrawn_reason == ReviewResult.SENT_BACK.value
        and run_kind == ReviewResult.SENT_BACK.value
    )
    if finalizing or retried or sent_back:
        return results_of(item)
    return []


def carried_for_manual_send(
    old: Optional[ReviewItemRecord], tracking_row: Optional[Mapping[str, Any]]
) -> list[ReviewResultEntry]:
    """The results Send to review carries from the document's finished review.

    Only when that review finished and the document has not been queued again
    since (``QueuedTime`` at or before the review's ``finalized_at``).
    """
    if old is None or old.state not in (
        QueueItemState.COMPLETE.value,
        QueueItemState.REJECTED.value,
    ):
        return []
    if not old.finalized_at:
        return []
    queued = str((tracking_row or {}).get("QueuedTime") or "")
    if queued and _later(queued, old.finalized_at):
        return []
    return results_of(old)


def _later(first: str, second: str) -> bool:
    """Whether ISO time ``first`` is after ``second`` (``QueuedTime`` is written
    with ``+00:00``, item times with ``Z``); compared as text if either won't parse."""
    try:
        return datetime.fromisoformat(first) > datetime.fromisoformat(second)
    except (TypeError, ValueError):
        return first > second
