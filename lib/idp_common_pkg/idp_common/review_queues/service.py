# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The review-queue service: listing, claims, leases, drafts and dispositions.

Every caller-facing method takes a :class:`CallerContext` (built from verified
claims), checks scope and queue membership unless the caller is an Admin,
re-reads the item with a consistent read and writes the whole item back under an
optimistic ``Version`` condition (D29). A lease is checked inside the write
condition (``LeaseExpiresAtMs > :now``), never only in Python, so an expired
lease can't complete an item however close the race. Refusals raise the domain
exceptions of :mod:`.exceptions`; the API resolver maps them to exactly
``PermissionError`` / ``ValueError`` / ``ResourceNotFound``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Optional, Sequence

from idp_common.config.feature_flags import step_enabled
from idp_common.config_scope import normalize_scope, scope_allows
from idp_common.document_history.field_edits import EDIT_HISTORY_KEY
from idp_common.dynamodb.client import DynamoDBError, DynamoDBTransactionCanceledError
from idp_common.dynamodb.ttl import calculate_ttl
from idp_common.run_plan.models import RunKind, RunPlan, encode
from idp_common.run_plan.planned import planned_run
from idp_common.run_plan.restart import RestartDecision, decide_restart
from idp_common.run_plan.steps import APPLY_REVIEW_CHANGES, EXTRACTION, PIPELINE
from idp_common.testrun_documents import RunRecordLookup, may_read_test_run_documents

from . import keys, status_object
from . import notify as notify_module
from .annotators import cognito_user_lookup  # noqa: F401 — re-exported
from .api_models import (
    MAX_DRAFT_BYTES,
    MAX_DRAFT_DEPTH,
    MAX_NOTE,
    ClaimNextResult,
    CreateQueueArgs,
    ListQueuesArgs,
    MyReviewQueues,
    ReviewAnswersDraftView,
    ReviewCaseView,
    ReviewCompletionPlanView,
    ReviewDraftView,
    ReviewerLoad,
    ReviewHistoryEntryView,
    ReviewItemDetail,
    ReviewItemPage,
    ReviewItemView,
    ReviewPolicyFailureView,
    ReviewQueueHealth,
    ReviewQueuesOverview,
    ReviewQueueSummary,
    ReviewReasonEntryView,
    ReviewReasonView,
    ReviewResultView,
    ReviewRoutedByView,
    ReviewSectionDetail,
    ReviewSendInfoView,
    UpdateQueueArgs,
    clamp_limit,
    draft_depth,
)
from .directory import QueueDirectory
from .draft_diff import changed_fields
from .exceptions import (
    ReviewAccessDenied,
    ReviewConflict,
    ReviewHeldByOther,
    ReviewItemNotFound,
    ReviewValidationError,
)
from .finalize import (
    DocumentResubmitter,
    FinalizeSender,
    finalize_execution_name,
    finalize_token,
)
from .models import (
    REVIEW_KEY,
    CallerContext,
    CaseSubject,
    DraftRecord,
    QueueRef,
    ReviewItemRecord,
    ReviewResultEntry,
    RunRef,
    UserInfo,
    presentation,
)
from .parts import check_drafts, content_json, editable_drafts
from .questionnaire import (
    Questionnaire,
    check_answers,
    check_answers_size,
    check_key_stability,
    spec_from_input,
    with_checklist,
)
from .queue_defs import (
    DEFAULT_QUEUE_ID,
    DEFAULT_TIME_LIMIT_MINUTES,
    QUEUE_ID_PATTERN,
    QueueDefinition,
    QueuesView,
    ReasonEntry,
    display_name,
)
from .results import (
    CHANNELS,
    DEFAULT_CHANNEL,
    build_result,
    current_refs,
    document_part,
    publish_case_result,
    resolve_results,
    result_json,
)
from .results import document_results as results_of_document
from .review_results import latest_and_earlier, record_result, resolve_reason
from .statuses import (
    LIVE_ITEM_STATES,
    TRACKING_REVIEW_ATTRIBUTES,
    QueueItemState,
    ReviewResult,
    ReviewStatus,
    review_status_for_state,
)
from .store import MAX_HISTORY_PER_CYCLE, ReviewStore, create_review_store

logger = logging.getLogger(__name__)

OPEN = QueueItemState.OPEN.value
CLAIMED = QueueItemState.CLAIMED.value
FINALIZING = QueueItemState.FINALIZING.value
HOLDING = QueueItemState.HOLDING.value
WITHDRAWN = QueueItemState.WITHDRAWN.value

#: Finalize recheck delay after a disposition (the sweeper resends if lost).
FINALIZE_SWEEP_MS = 10 * 60_000
#: Counter repair only lowers a counter idle this long (D23).
COUNTER_IDLE_SECONDS = 60
MAX_CHANGED_FIELDS = 200
CLAIM_NEXT_ATTEMPTS = 10
CLAIM_NEXT_TIER_PEEK = 5
#: How many items of a queue Claim next reads per page after its first read (the
#: peek), while it looks for candidates in the caller's scope.
CLAIM_NEXT_SCAN_PAGE = 50
#: The most pages of a queue Claim next reads to find its candidates, when the items
#: it reads first are outside the caller's scope: the peek and then up to nine reads
#: of ``CLAIM_NEXT_SCAN_PAGE`` items.
CLAIM_NEXT_MAX_PAGES = 10
#: The most pages one queue listing reads to fill a page, when the items it reads
#: are outside the caller's scope.
LIST_MAX_PAGES = 10
#: How long a container trusts a queue's ``QueueProfileIndex`` ready mark before
#: reading it again: the sweeper removes the mark when it finds an item without the
#: key (one a release without the index wrote, after a rollback).
PROFILE_INDEX_READY_TTL_S = 300
#: An item the caller released (Release) this recently is offered to them by Claim next
#: only after every other candidate, so Next item does not hand it straight back.
RECENT_RELEASE_MS = 15 * 60_000
#: Draft objects live in the output bucket under the document's review segment.
DRAFT_KEY_FORMAT = "{doc}/review/drafts/{cycle}/{section}/{revision:06d}.json"
#: A copy of a section's result as the reviewer saw it, kept when the run after
#: the review extracts the section again. The step that applies the review reads
#: it to tell the values the reviewer changed from the ones they left.
BASE_KEY_FORMAT = "{doc}/review/base/{cycle}/{section}.json"
#: The most section ids a ``completed`` history entry names.
MAX_HISTORY_RESTART_SECTIONS = 50

#: "Not read yet", where ``None`` already means "could not be read".
_UNREAD: Any = object()

DISPOSITION_METRIC = "ReviewDispositions"
#: History event and metric ``Kind`` of each disposition. ``removed`` is kept for an
#: item a Remove from queue left finalizing at upgrade (Skip review replaced it).
_HISTORY_EVENTS = {
    "complete": "completed",
    "rejected": "rejected",
    "removed": "removed",
    "skipped": "skipped",
}
_METRIC_KINDS = {
    "complete": "complete",
    "rejected": "reject",
    "removed": "removed",
    "skipped": "skipped",
}


def _review_details(entry: ReviewResultEntry) -> dict[str, Any]:
    """A result event's ``details["review"]``: the review result just recorded."""
    return entry.model_dump(exclude_none=True)


#: History event recorded when a skip's finalize message could not be sent (the
#: sweeper resends it).
FINALIZE_SEND_FAILED_EVENT = "finalize_send_failed"

#: The operations a sealed review list cursor is bound to.
OP_LIST_QUEUE_ITEMS = "listReviewQueueItems"
OP_LIST_MY_WORK = "listMyReviewWork"
OP_LIST_QUEUES = "listReviewQueues"

_QUEUE_ID_RE = re.compile(QUEUE_ID_PATTERN)
_HEX16_RE = re.compile(r"^[0-9a-f]{16}$")
#: ``_resume_after``'s answer for a queue whose items all sort before the frontier.
_SKIP = object()


def _frontier_from(position: Mapping[str, Any]) -> tuple[int, int, str, str]:
    """The all-queues merge frontier in a cursor position, or ``BAD_CURSOR``."""
    value = position.get("f")
    ok = isinstance(value, list) and len(value) == 4
    if ok:
        neg_p, ms, part, h = value
        ok = (
            type(neg_p) is int
            and -100 <= neg_p <= 0
            and type(ms) is int
            and 0 <= ms < 10**13
            and isinstance(part, str)
            and part.startswith("Q#")
            and len(part) <= 66
            and isinstance(h, str)
            and bool(_HEX16_RE.match(h))
        )
    if not ok:
        logger.warning(
            "Rejecting page token: operation=%s reason=unreadable", OP_LIST_QUEUE_ITEMS
        )
        raise ReviewValidationError("BAD_CURSOR", "nextToken is not valid")
    return (neg_p, ms, part, h)


def _resume_after(
    neg_p: int, part: str, frontier: Optional[tuple[int, int, str, str]]
) -> Any:
    """Where one queue resumes for a merge frontier: a ``QueueSK`` bound, ``None``
    (its start), or ``_SKIP`` (every item of it sorts at or before the frontier)."""
    if frontier is None:
        return None
    fp, fms, fpart, fh = frontier
    if neg_p < fp:
        return _SKIP
    if neg_p > fp:
        return None
    if part < fpart:
        return f"{fms:013d}#~"
    if part > fpart:
        return f"{fms:013d}#"
    return f"{fms:013d}#{fh}"


def _presentation_of(record: ReviewItemRecord) -> tuple[Any, ...]:
    return (
        record.queue,
        record.questionnaire_version,
        record.extracted_data_mode,
        record.document_pages_mode,
    )


def _same_presentation(read: ReviewItemRecord, current: ReviewItemRecord) -> None:
    """Refuse a disposition decided from a read the item has since moved on from.

    Whether answers are required, what the result names and whether corrections
    are applied were decided from the item as first read; a move that changed
    any of them before the write refuses it.
    """
    if _presentation_of(current) != _presentation_of(read):
        raise ReviewConflict("INVALID_STATE", "the item changed; reload it")


def _json(value: Any) -> str:
    """Compact JSON for an ``AWSJSON`` field."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + (
        f"{dt.microsecond // 1000:03d}Z"
    )


def iso_from_ms(ms: Optional[int]) -> Optional[str]:
    if ms is None:
        return None
    return iso(datetime.fromtimestamp(ms / 1000, tz=timezone.utc))


def warning_lead_ms(lease_minutes: int) -> int:
    """``min(10 min, lease / 2)``: when the expiring notice goes out."""
    return min(10 * 60_000, lease_minutes * 60_000 // 2)


def _put_metric(
    name: str, value: float = 1, dimensions: Optional[list[dict]] = None
) -> None:
    try:
        from idp_common.metrics import put_metric

        put_metric(name, value, dimensions=dimensions)
    except Exception:  # noqa: BLE001 — a metric must not fail the operation
        logger.debug("metric %s not published", name, exc_info=True)


def _reason_views(
    record: ReviewItemRecord, section_id: Optional[str] = None
) -> list[ReviewReasonView]:
    return [
        ReviewReasonView(
            kind=r.kind,
            section_id=r.section_id,
            field=r.field,
            label=r.label,
            score=r.score,
            threshold=r.threshold,
        )
        for r in record.reasons
        if section_id is None or r.section_id == section_id
    ]


def _routed_by_view(record: ReviewItemRecord) -> Optional[ReviewRoutedByView]:
    routed = record.routed_by
    if routed is None:
        return None
    return ReviewRoutedByView(
        table_id=routed.table_id,
        rule_id=routed.rule_id,
        rule_label=routed.rule_label,
        placed_queue=routed.placed_queue,
        fallback_reason=routed.fallback_reason,
        inputs=json.dumps(routed.inputs) if routed.inputs else None,
        # Empty on an item placed before routing rules had a reason.
        reason=routed.reason or None,
        reason_source=routed.reason_source or None,
        policy_failures=[
            ReviewPolicyFailureView(**failure.model_dump())
            for failure in routed.policy_failures
        ],
        policy_failure_count=routed.policy_failure_count,
    )


def _result_view(entry: ReviewResultEntry, queues: QueuesView) -> ReviewResultView:
    """A review result as the API shows it, with its queue's name.

    ``queues`` is the queue definitions the detail read; a queue no longer defined is
    named by a readable form of its id, as the item's own queue is.
    """
    name = None
    if entry.review_queue:
        definition = queues.queue(entry.review_queue)
        name = definition.name if definition else display_name(entry.review_queue)
    return ReviewResultView(**entry.model_dump(), review_queue_name=name)


def item_view(
    record: ReviewItemRecord,
    caller: Optional[CallerContext] = None,
    *,
    queue_name: Optional[str] = None,
) -> ReviewItemView:
    """The item as the API returns it.

    ``queue_name`` is the name of the item's queue, where the caller has the
    queue definitions at hand; it stays ``None`` when the definition is gone.
    """
    status = review_status_for_state(record.state)
    latest, _ = latest_and_earlier(record)
    return ReviewItemView(
        object_key=record.doc_key,
        subject=record.subject,
        case=(
            ReviewCaseView(**record.case.model_dump())
            if record.case is not None
            else None
        ),
        case_title=record.case_title,
        cycle_id=record.cycle_id,
        profile=record.profile,
        queue=record.queue,
        queue_name=queue_name,
        priority=record.priority,
        state=record.state,
        review_status=status.value if status else "withdrawn",
        enqueued_at=record.enqueued_at,
        reasons=_reason_views(record),
        reason_count=record.reason_count,
        sections=list(record.sections),
        owner_email=record.owner_email if record.state == CLAIMED else None,
        claimed_at=record.claimed_at if record.state == CLAIMED else None,
        lease_expires_at=iso_from_ms(record.lease_expires_at_ms)
        if record.state == CLAIMED
        else None,
        is_mine=bool(
            caller
            and record.state == CLAIMED
            and record.owner_key == caller.reviewer_key
        ),
        has_draft=record.has_draft,
        draft_updated_at=record.draft_updated_at,
        draft_updated_by=record.draft_updated_by,
        escalated=record.escalated,
        review_result=latest.review_result if latest else None,
        review_reason=latest.review_reason if latest else None,
        review_reason_label=latest.review_reason_label if latest else None,
        review_target=latest.review_target if latest else None,
        version=record.version,
        sent_to_review=(
            ReviewSendInfoView(
                reason=record.manual_request.reason,
                note=record.manual_request.note,
                requested_by=record.manual_request.requested_by,
                requested_at=record.manual_request.requested_at,
            )
            if record.manual_request is not None
            else None
        ),
        routed_by=_routed_by_view(record),
        processing_mode=record.processing_mode,
    )


#: The tracking row's review owner. A queue item's assignee is written here, so the
#: document page (and any other reader of the tracking row: the SDK, the CLI) shows who
#: holds the review rather than a blank. Only the email is written: the legacy Reviewer
#: flow keeps a Cognito username in ``HITLReviewOwner``, which a queue has no use for.
REVIEW_OWNER_EMAIL_ATTRIBUTE = "HITLReviewOwnerEmail"
REVIEW_OWNER_ATTRIBUTES = ("HITLReviewOwner", REVIEW_OWNER_EMAIL_ATTRIBUTE)


#: The ``withdrawn_reason`` of an item of a Test Studio run's document, which no
#: route places any more: routing withdraws one when the document runs again, and
#: the holder's own listings withdraw one they hold, so it does not stay counted
#: against a claim cap that nobody without Test Studio can see it under.
WITHDRAWN_TEST_RUN_DOCUMENT = "test_run_document"


class ReviewQueueService:
    """Operations behind the review-queue API, the tracker and the sweeper."""

    def __init__(
        self,
        store: ReviewStore,
        directory: QueueDirectory,
        *,
        notifier: Any = notify_module,
        finalize_sender: Optional[FinalizeSender] = None,
        clock: Callable[[], datetime] = utc_now,
        s3: Any = None,
        document_loader: Optional[Callable[[str], Any]] = None,
        user_lookup: Optional[Callable[[str], Optional[UserInfo]]] = None,
        scope_lookup: Optional[Callable[[UserInfo], Optional[list[str]]]] = None,
        output_bucket: str = "",
        document_service: Any = None,
        configuration_of: Optional[Callable[[str, Optional[int]], Any]] = None,
        retention_days: int = 365,
        tracking_table: Any = None,
    ):
        """``configuration_of(profile, revision)`` returns what
        ``run_plan.mode.resolve_processing_mode`` returns for a profile at a
        revision: an object with ``.mode`` and ``.config``. The API resolver
        passes it; without it the mode of an item that records none is unknown.
        ``retention_days`` is how long a case item is kept (the stack's data
        retention). ``scope_lookup(user)`` returns another user's
        ``allowedConfigVersions`` (``None`` when unrestricted) and raises when it
        cannot be read; ``reassign`` holds the assignee to it. ``tracking_table`` (a
        table or a zero-argument callable returning one) is where the listings look
        up a Test Studio run's record (:meth:`_test_run_item_filter`); without it
        they leave nothing out on that account.
        """
        if s3 is None:
            import idp_common.s3 as s3_module

            s3 = s3_module
        self.store = store
        self.directory = directory
        self.notify = notifier
        self.finalize_sender = finalize_sender
        self.clock = clock
        self.s3 = s3
        self.document_loader = document_loader
        self.user_lookup = user_lookup
        self.scope_lookup = scope_lookup
        self.output_bucket = output_bucket
        self.document_service = document_service
        self.configuration_of = configuration_of
        self.retention_days = retention_days
        self.tracking_table = tracking_table
        #: Queues whose ``QueueProfileIndex`` reads are usable, with when the mark
        #: was read; re-read after ``PROFILE_INDEX_READY_TTL_S``, because the sweeper
        #: removes a mark when it finds an item without the key.
        self._profile_index_ready: dict[str, float] = {}

    # --------------------------------------------------------------- helpers

    def _now(self) -> tuple[datetime, int, str]:
        now = self.clock()
        return now, _ms(now), iso(now)

    def _load(self, doc_key: str) -> ReviewItemRecord:
        record = self.store.get_item(doc_key)
        if record is None:
            raise ReviewItemNotFound("ITEM_NOT_FOUND", "the review item doesn't exist")
        return record

    def _check_cycle(self, record: ReviewItemRecord, cycle_id: str) -> None:
        if record.cycle_id != cycle_id:
            raise ReviewConflict("STALE_CYCLE", "the item has a newer review cycle")

    def _document(self, object_key: str) -> Any:
        """The document of an item in review; ``None`` when no loader is wired.

        A document that no longer exists has its review withdrawn, and the call
        is refused as not found.
        """
        if self.document_loader is None:
            return None
        document = self.document_loader(object_key)
        if document is None:
            self.withdraw(object_key, "document_missing")
            raise ReviewItemNotFound(
                "DOCUMENT_NOT_FOUND", "the document no longer exists"
            )
        return document

    @staticmethod
    def _admits(caller: CallerContext, profile: Optional[str]) -> bool:
        """Whether the caller's profile scope admits an item with this profile."""
        return caller.is_admin or scope_allows(caller.allowed_versions, profile)

    @classmethod
    def _sees(cls, caller: CallerContext, record: ReviewItemRecord) -> bool:
        """Whether the caller's profile scope admits this item, by its own profile.

        Queues are system-wide, so one queue holds items of several profiles; scope is
        decided per item, by the same comparison the API uses everywhere else
        (``scope_allows``), which admits no item without a profile to a scoped caller.
        Every read of items applies it: the per-item operations, the listings and the
        queue summaries.
        """
        return cls._admits(caller, record.profile)

    def _check_access(self, caller: CallerContext, record: ReviewItemRecord) -> None:
        if caller.is_admin:
            return
        if not self._sees(caller, record):
            logger.warning("Rejecting review-queue access: OUT_OF_SCOPE")
            raise ReviewAccessDenied(
                "OUT_OF_SCOPE", "the item's profile is outside your scope"
            )
        # The holder keeps their own item even when the queue no longer lists them
        # (an assignment made before they were taken off the list).
        is_holder = record.state == CLAIMED and record.owner_key == caller.reviewer_key
        if not is_holder and not self.directory.is_member(
            caller, record.profile, record.queue
        ):
            logger.warning("Rejecting review-queue access: NOT_A_MEMBER")
            raise ReviewAccessDenied(
                "NOT_A_MEMBER", "you are not a member of this queue"
            )

    def _require_admin(self, caller: CallerContext) -> None:
        if not caller.is_admin:
            logger.warning("Rejecting review-queue supervisor operation: ROLE")
            raise ReviewAccessDenied("ROLE", "only Admins can do this")

    @staticmethod
    def _document_only(object_key: str, action: str) -> None:
        """Refuse, for a case item, an action that only a document's review has."""
        if keys.is_case_key(object_key):
            logger.warning("Rejecting %s on a case item: DOCUMENT_ONLY", action)
            raise ReviewValidationError(
                "DOCUMENT_ONLY", f"{action} isn't available for a case item"
            )

    @staticmethod
    def _require_person(caller: CallerContext) -> None:
        """Refuse a result from anything but a signed-in user.

        A direct invoke (the SDK and the CLI) runs as ``iam:direct-invoke`` with no
        email, and a service credential carries no email claim; both are refused.
        """
        if not caller.email or caller.reviewer_key.startswith("iam:"):
            logger.warning("Rejecting a questionnaire answer: PERSON_REQUIRED")
            raise ReviewAccessDenied(
                "PERSON_REQUIRED", "only a signed-in person can answer a questionnaire"
            )

    def _questionnaire_of(self, record: ReviewItemRecord) -> Optional[Questionnaire]:
        """The questionnaire version the item answers, or ``None`` when it has none.

        A version the item names but whose row cannot be found refuses the call
        (``QUESTIONNAIRE_UNAVAILABLE``) rather than reading as no questionnaire,
        which would let the item be completed without its answers.
        """
        if not record.questionnaire_version:
            return None
        questionnaire = self.directory.queue_defs.get_questionnaire(
            record.questionnaire_queue or record.queue, record.questionnaire_version
        )
        if questionnaire is None:
            logger.error(
                "event=review_questionnaire_missing version=%d",
                record.questionnaire_version,
            )
            raise ReviewValidationError(
                "QUESTIONNAIRE_UNAVAILABLE",
                "the questionnaire version this item answers can't be read",
            )
        return questionnaire

    def _rq(self, profile: str):
        """The system-wide queue definitions (``QueuesView``); never ``None``."""
        return self.directory.queues_config(profile)

    def _queue_names(self) -> dict[str, str]:
        """Each queue's name by id, for the views. Empty when they can't be read."""
        try:
            return {d.id: d.name for d in self.directory.queue_defs.list()}
        except Exception:  # noqa: BLE001 — a name is display only
            logger.warning("event=review_queue_defs_unavailable", exc_info=True)
            return {}

    def _test_run_item_filter(
        self, caller: CallerContext
    ) -> Optional[Callable[[ReviewItemRecord], bool]]:
        """For one request: whether an item belongs to a Test Studio run's document
        the caller is not shown (``document_scope.hides_test_run_document``), or
        ``None`` when no item can be (nothing to read, or a caller holding Admin,
        Author or Annotator, who keeps every item with no read).

        An item is judged on its document key: one projected read of the
        ``testrun#<id>`` record per distinct first folder in the request (the
        predicate holds that request's ``RunRecordLookup``), none for a key with no
        folder. The tracking row's own markers are not read, because every route
        that places an item refuses a document carrying one; the folder is what an
        item placed before routing read it can still be told apart by. A case item
        has no document and is never withheld.
        """
        if self.tracking_table is None or may_read_test_run_documents(caller.groups):
            return None
        from idp_common.document_scope import hides_test_run_document

        table = self.tracking_table
        lookup = RunRecordLookup(table)

        def withheld(record: ReviewItemRecord) -> bool:
            return record.subject != "case" and hides_test_run_document(
                caller.groups,
                record.doc_key,
                tracking_table=table,
                item=None,
                run_exists=lookup,
            )

        return withheld

    def _without_test_run_items(
        self, caller: CallerContext, records: Sequence[ReviewItemRecord]
    ) -> list[ReviewItemRecord]:
        """``records`` less the items :meth:`_test_run_item_filter` withholds."""
        withheld = self._test_run_item_filter(caller) if records else None
        if withheld is None:
            return list(records)
        return [r for r in records if not withheld(r)]

    def _withdraw_held_test_run_items(
        self, caller: CallerContext, owned: Sequence[ReviewItemRecord]
    ) -> list[ReviewItemRecord]:
        """See :meth:`_withdraw_held_test_run_items_counted`."""
        return self._withdraw_held_test_run_items_counted(caller, owned)[0]

    def _withdraw_held_test_run_items_counted(
        self, caller: CallerContext, owned: Sequence[ReviewItemRecord]
    ) -> tuple[list[ReviewItemRecord], int]:
        """``owned`` (the caller's own items) less those of a Test Studio run's
        documents the caller is not shown, each of which is withdrawn.

        Such an item was placed before routing read the run's folder. Its holder
        can no longer see it or name it, and a claim does not expire, so left alone
        it would stay counted against their claim cap; withdrawing it releases the
        claim, and the counter is decremented in the same conditional write
        (:meth:`withdraw`). An item being finalized is left to finish. A failed
        withdrawal is logged and the item is still left out. Also returns how many
        were withdrawn.
        """
        withheld = self._test_run_item_filter(caller) if owned else None
        if withheld is None:
            return list(owned), 0
        kept: list[ReviewItemRecord] = []
        withdrawn = 0
        for record in owned:
            if not withheld(record):
                kept.append(record)
                continue
            if record.state == QueueItemState.FINALIZING.value:
                continue
            try:
                if self.withdraw(record.doc_key, WITHDRAWN_TEST_RUN_DOCUMENT):
                    withdrawn += 1
            except Exception:  # noqa: BLE001 - the listing still answers
                logger.warning("event=review_test_run_withdraw_failed", exc_info=True)
        return kept, withdrawn

    def _release_hidden_claims(self, caller: CallerContext) -> bool:
        """Withdraw every item the caller holds that they are not shown, as a run's
        item; True when one was. Asked when a claim meets the cap."""
        if self._test_run_item_filter(caller) is None:
            return False
        owned = self.store.all_owned(caller.reviewer_key)
        return self._withdraw_held_test_run_items_counted(caller, owned)[1] > 0

    def _views(
        self,
        records: Sequence[ReviewItemRecord],
        caller: CallerContext,
        *,
        filtered: bool = False,
    ) -> list[ReviewItemView]:
        """The items as views, each with its queue's name.

        Every listing returns its items through here, so each leaves out the items
        of a Test Studio run's documents the caller is not shown
        (:meth:`_without_test_run_items`), unless ``filtered`` says the read already
        did. A page filtered here can be short; its token still resumes after the
        items it read.
        """
        if not filtered:
            records = self._without_test_run_items(caller, records)
        if not records:
            return []
        names = self._queue_names()
        return [item_view(r, caller, queue_name=names.get(r.queue)) for r in records]

    def _history(
        self,
        record: ReviewItemRecord,
        event: str,
        actor: Optional[str],
        details: Optional[Mapping[str, Any]],
        now_ms: int,
        now_iso: str,
    ) -> list[dict[str, Any]]:
        """A history entry's transact items (none when the cycle's history is
        full): the queue item and, when the store has one, its document twin.
        Callers append them after every item whose reason code they read.

        Bounded per cycle: the item's ``HistoryCount`` travels with the item's
        Version condition, so two writers can't both take the last slot.
        """
        if record.history_count >= MAX_HISTORY_PER_CYCLE:
            record.history_truncated = True
            return []
        record.history_count += 1
        return self.store.history_txn_items(
            record.doc_key,
            record.cycle_id,
            event,
            actor,
            dict(details or {}),
            keys.history_ttl(record),
            now_ms=now_ms,
            now_iso=now_iso,
        )

    def _write(
        self,
        old: ReviewItemRecord,
        new: ReviewItemRecord,
        *,
        condition: Optional[str] = None,
        values: Optional[Mapping[str, Any]] = None,
        extra_txn: Sequence[dict[str, Any]] = (),
    ) -> ReviewItemRecord:
        new.version = old.version + 1
        self.store.replace_item(
            new,
            expected_version=old.version,
            condition=condition,
            values=values,
            names={"#st": "State"},
            extra_txn=extra_txn,
        )
        self._mirror_owner(old, new)
        return new

    def _mirror_owner(self, old: ReviewItemRecord, new: ReviewItemRecord) -> None:
        """Write the item's assignee to the document's tracking row, after a write.

        Claimed: the holder's email. Back to open: cleared. Finished (finalizing,
        complete, rejected, removed): the last holder is kept, as the review's owner.
        Best-effort, like ``_clear_outputs``: the queue item is the source of truth, and a
        tracking row that cannot be written must never undo an assignment. A case item
        has no tracking row.
        """
        if (
            new.subject == "case"
            or self.document_service is None
            or not hasattr(self.document_service, "update_review_attributes")
        ):
            return
        held = new.owner_email if new.state == CLAIMED else None
        was = old.owner_email if old.state == CLAIMED else None
        if held == was or (held is None and new.state != OPEN):
            return
        try:
            if held:
                self.document_service.update_review_attributes(
                    new.doc_key, {REVIEW_OWNER_EMAIL_ATTRIBUTE: held}
                )
            else:
                self.document_service.update_review_attributes(
                    new.doc_key, {}, remove_attrs=REVIEW_OWNER_ATTRIBUTES
                )
        except Exception:  # noqa: BLE001 — a missing tracking row is fine
            logger.warning("event=review_owner_mirror_failed", exc_info=True)

    def _release_fields(self, record: ReviewItemRecord) -> None:
        record.owner_key = None
        record.owner_email = None
        record.claimed_at = None
        record.claimed_at_ms = None
        record.lease_expires_at_ms = None
        record.lease_warned_for_ms = None
        record.sweep_at_ms = None

    def _claim_fields(
        self,
        record: ReviewItemRecord,
        owner: CallerContext,
        lease_minutes: int,
        now_ms: int,
        now_iso: str,
    ) -> None:
        record.state = CLAIMED
        record.owner_key = owner.reviewer_key
        record.owner_email = owner.email
        record.claimed_at = now_iso
        record.claimed_at_ms = now_ms
        record.lease_minutes = lease_minutes
        record.lease_expires_at_ms = now_ms + lease_minutes * 60_000
        record.lease_warned_for_ms = None
        record.sweep_at_ms = record.lease_expires_at_ms - warning_lead_ms(lease_minutes)

    def _cap(self, record: ReviewItemRecord) -> int:
        return int(self._rq(record.profile).max_claims_per_reviewer)

    # ------------------------------------------------------------- listing

    def _profile_index_usable(self, queue: str, client: Any = None) -> bool:
        """Whether ``QueueProfileIndex`` holds every OPEN and CLAIMED item of
        ``queue``: the sweeper has been through the queue and marked it ready."""
        seen = self._profile_index_ready.get(queue)
        now = time.monotonic()
        if seen is not None and now - seen < PROFILE_INDEX_READY_TTL_S:
            return True
        try:
            if self.store.queue_profile_index_ready(queue, client=client):
                self._profile_index_ready[queue] = now
                return True
        except Exception:  # noqa: BLE001 — the bounded read still answers
            logger.warning("event=review_profile_index_state_failed", exc_info=True)
        self._profile_index_ready.pop(queue, None)
        return False

    def _scoped_profiles(
        self,
        caller: CallerContext,
        ref: QueueRef,
        client: Any = None,
    ) -> Optional[list[str]]:
        """The profiles of ``ref``'s items the caller's scope admits, when the read
        can go through ``QueueProfileIndex``; ``None`` to read the whole queue.

        ``None`` for an Admin or an unscoped caller, whose reads admit every item,
        and until the index holds every item of the queue. A caller fanning out over
        threads passes each thread's own ``client``.
        """
        if caller.is_admin or not normalize_scope(caller.allowed_versions):
            return None
        if not self._profile_index_usable(ref.queue, client):
            return None
        return [
            p
            for p in self.store.queue_profiles(ref.queue, client=client)
            if self._admits(caller, p)
        ]

    def _profile_index_page(
        self,
        ref: QueueRef,
        profiles: Sequence[str],
        *,
        open_only: bool,
        limit: int,
        after: Optional[str],
    ) -> tuple[list[ReviewItemRecord], Optional[str]]:
        """``_queue_page`` through ``QueueProfileIndex``: each admitted profile's
        partition read after ``after``, merged by ``QueueSK``."""
        merged: list[ReviewItemRecord] = []
        more = False
        for profile in profiles:
            read, has_more = self.store.query_queue_profile(
                ref.queue, profile, open_only=open_only, limit=limit, after=after
            )
            merged.extend(read)
            more = more or has_more
        merged.sort(key=lambda r: keys.queue_sk(r.enqueued_at_ms, r.doc_key))
        more = more or len(merged) > limit
        taken = merged[:limit]
        resume = (
            keys.queue_sk(taken[-1].enqueued_at_ms, taken[-1].doc_key)
            if more and taken
            else None
        )
        return taken, resume

    def _profile_index_counts(
        self, ref: QueueRef, profiles: Sequence[str], client: Any
    ) -> tuple[int, int, Optional[str]]:
        """A queue's depth, unclaimed count and oldest enqueue time over the admitted
        profiles (``QueueProfileIndex``): the count costs the caller's items, not the
        whole queue's."""
        depth = unclaimed = 0
        oldest_at: Optional[str] = None
        for profile in profiles:
            depth += self.store.count_queue_profile(
                ref.queue, profile, open_only=False, client=client
            )
            unclaimed += self.store.count_queue_profile(
                ref.queue, profile, open_only=True, client=client
            )
            first, _ = self.store.query_queue_profile(
                ref.queue, profile, open_only=False, limit=1, client=client
            )
            if first and (oldest_at is None or first[0].enqueued_at < oldest_at):
                oldest_at = first[0].enqueued_at
        return depth, unclaimed, oldest_at

    def _queue_page(
        self,
        caller: CallerContext,
        ref: QueueRef,
        *,
        open_only: bool,
        limit: int,
        after: Optional[str],
        max_pages: int,
        withheld: Optional[Callable[[ReviewItemRecord], bool]] = None,
    ) -> tuple[list[ReviewItemRecord], Optional[str]]:
        """Up to ``limit`` of a queue's items the caller's scope admits, oldest first,
        strictly after the ``QueueSK`` ``after``; and the ``QueueSK`` every item up to
        which has been read (returned or left out), or ``None`` when none is left.

        A scoped caller's read goes through ``QueueProfileIndex``, one partition per
        admitted profile, merged by ``QueueSK``: it starts at the caller's own items
        however many items of other profiles are ahead of them. Otherwise the queue is
        read in order, and items outside the scope (only while the index is not yet
        usable) are read and left out, at most ``max_pages`` reads. Items
        ``withheld`` (a Test Studio run's items the caller is not shown) are left out
        the same way; through the index they are left out of the page read, which
        can then be short.
        """
        profiles = self._scoped_profiles(caller, ref)
        if profiles is not None:
            try:
                taken, resume = self._profile_index_page(
                    ref, profiles, open_only=open_only, limit=limit, after=after
                )
                if withheld is not None:
                    taken = [i for i in taken if not withheld(i)]
                return taken, resume
            except DynamoDBError:
                # The index cannot be read (DynamoDB is still building it): the
                # bounded read below answers instead.
                logger.warning("event=review_profile_index_unreadable", exc_info=True)
        items: list[ReviewItemRecord] = []
        lek: Optional[dict[str, Any]] = None
        for _ in range(max(1, max_pages)):
            # Reading no more than the page still lacks keeps every item read
            # either returned or outside the scope, so the token can resume
            # after the last one read.
            read, lek = self.store.query_queue(
                ref,
                open_only=open_only,
                limit=limit - len(items),
                after=after,
                start_key=lek,
            )
            after = None
            items.extend(
                i
                for i in read
                if self._sees(caller, i) and not (withheld is not None and withheld(i))
            )
            if len(items) >= limit or not lek:
                break
        return items, (str(lek["QueueSK"]) if lek else None)

    def get_my_queues(
        self, caller: CallerContext, item_limit: int = 25
    ) -> MyReviewQueues:
        queues = self.directory.queues_for(caller)
        # A scoped caller's counts cover only the items its scope admits, item by
        # item (one projected pass per queue); Admins and unscoped callers keep the
        # cheap whole-queue counts.
        scoped = not caller.is_admin and bool(normalize_scope(caller.allowed_versions))
        owned = self._withdraw_held_test_run_items(
            caller,
            [
                r
                for r in self.store.all_owned(caller.reviewer_key)
                if self._sees(caller, r)
            ],
        )
        mine_by_queue: dict[str, int] = {}
        for r in owned:
            mine_by_queue[r.ref.partition] = mine_by_queue.get(r.ref.partition, 0) + 1

        def summarise(entry) -> ReviewQueueSummary:
            ref, definition, rq = entry
            client = self.store.thread_client()
            profiles = self._scoped_profiles(caller, ref, client) if scoped else None
            counted = None
            if profiles is not None:
                try:
                    counted = self._profile_index_counts(ref, profiles, client)
                except DynamoDBError:
                    # Still being built: the projected pass below counts instead.
                    logger.warning(
                        "event=review_profile_index_unreadable", exc_info=True
                    )
            if counted is not None:
                depth, unclaimed, oldest_at = counted
                claimed = max(0, depth - unclaimed)
            elif scoped:
                depth = unclaimed = claimed = 0
                oldest_at: Optional[str] = None
                for row in self.store.queue_scope_rows(ref, client=client):
                    if not self._admits(caller, row.get("Profile")):
                        continue
                    depth += 1
                    if row.get("State") == QueueItemState.OPEN.value:
                        unclaimed += 1
                    else:
                        claimed += 1
                    if oldest_at is None:
                        oldest_at = row.get("EnqueuedAt")
            else:
                depth = self.store.count_queue(ref, open_only=False, client=client)
                unclaimed = self.store.count_queue(ref, open_only=True, client=client)
                claimed = max(0, depth - unclaimed)
                oldest, _ = self.store.query_queue(
                    ref, open_only=False, limit=1, client=client
                )
                oldest_at = oldest[0].enqueued_at if oldest else None
            return ReviewQueueSummary(
                profile=ref.profile,
                name=definition.id,
                display_name=definition.name,
                description=definition.description or None,
                priority=definition.priority,
                depth=depth,
                unclaimed=unclaimed,
                claimed=claimed,
                claimed_by_me=mine_by_queue.get(ref.partition, 0),
                oldest_enqueued_at=oldest_at,
                is_default_queue=definition.id.lower() == rq.default_queue.lower(),
                enabled=definition.enabled,
                claim_cap=rq.max_claims_per_reviewer,
                checklist=list(definition.checklist),
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            summaries = list(pool.map(summarise, queues))
        summaries.sort(key=lambda s: (-s.priority, s.profile, s.name))
        from .bulk_settings import effective_sync_limit
        from .review_routing_setting import review_routing_enabled_provider
        from .routing import default_queue

        default = default_queue(self.store)
        return MyReviewQueues(
            queues=summaries,
            my_claim_count=len(owned),
            items=self.list_queue_items(
                caller,
                None,
                claimable=False,
                limit=item_limit,
                cursor=None,
                with_token=False,
            ),
            default_queue_enabled=bool(default is not None and default.enabled),
            bulk_skip_sync_limit=effective_sync_limit(),
            review_routing_enabled=review_routing_enabled_provider().get(),
        )

    def _caller_refs(
        self, caller: CallerContext, ref: Optional[QueueRef]
    ) -> list[tuple[QueueRef, int]]:
        if ref is not None:
            # An undefined queue is a bad argument for everyone (Admin or not),
            # decided before membership so the answer can't probe membership.
            rq_defined = self.directory.queues_config(ref.profile)
            if rq_defined is None or rq_defined.queue(ref.queue) is None:
                raise ReviewValidationError("UNKNOWN_QUEUE", "the queue isn't defined")
            if not caller.is_admin:
                if not self.directory.in_scope(caller, ref.profile):
                    raise ReviewAccessDenied(
                        "OUT_OF_SCOPE", "the profile is outside your scope"
                    )
                if not self.directory.is_member(caller, ref.profile, ref.queue):
                    raise ReviewAccessDenied(
                        "NOT_A_MEMBER", "you are not a member of this queue"
                    )
            rq = self._rq(ref.profile)
            definition = rq.queue(ref.queue)
            return [(ref, definition.priority if definition else 50)]
        refs = [(r, d.priority) for r, d, _ in self.directory.queues_for(caller)]
        if caller.is_admin:
            # Admins also see queues that are no longer in configuration (D35).
            known = {r.partition for r, _ in refs}
            for row in self.store.list_registry():
                partition = str(row.get("SK", ""))
                if partition and partition not in known:
                    refs.append((QueueRef.from_partition(partition), 0))
        return refs

    def list_queue_items(
        self,
        caller: CallerContext,
        ref: Optional[QueueRef],
        *,
        claimable: bool,
        limit: int,
        cursor: Optional[str],
        with_token: bool = True,
    ) -> ReviewItemPage:
        """One queue, or a merge of all the caller's queues (FR-9 order).

        The token is sealed and bound to the caller and the listing (the queue, or
        all queues, and whether only claimable items are listed). Its position is a
        sort key or a merge frontier, never a document key, so it names nothing the
        caller was not returned. ``with_token=False`` returns the first page only.
        """
        refs = self._caller_refs(caller, ref)
        listing = {
            "queue": ref.queue if ref is not None else None,
            "claimable": claimable,
        }
        if ref is not None:
            after = None
            if cursor:
                position = keys.decode_cursor(
                    cursor,
                    operation=OP_LIST_QUEUE_ITEMS,
                    principal=caller.reviewer_key,
                    listing=listing,
                )
                after = keys.position_value(
                    position, "a", keys.SORT_KEY_RE, operation=OP_LIST_QUEUE_ITEMS
                )
            # A scoped caller reads only the profiles its scope admits
            # (``QueueProfileIndex``). Until that index holds every item, the items
            # outside the scope are read and left out, a bounded number of pages, so
            # a page can be short, or empty with a token, behind a long run of them.
            # The token carries the sort key of the last item read, sealed, so it
            # reveals neither.
            items, resume = self._queue_page(
                caller,
                ref,
                open_only=claimable,
                limit=limit,
                after=after,
                max_pages=LIST_MAX_PAGES,
                withheld=self._test_run_item_filter(caller),
            )
            token = None
            if resume and with_token:
                token = keys.encode_cursor(
                    {"a": resume},
                    operation=OP_LIST_QUEUE_ITEMS,
                    principal=caller.reviewer_key,
                    listing=listing,
                )
            return ReviewItemPage(
                items=self._views(items, caller, filtered=True), next_token=token
            )
        frontier = None
        if cursor:
            position = keys.decode_cursor(
                cursor,
                operation=OP_LIST_QUEUE_ITEMS,
                principal=caller.reviewer_key,
                listing=listing,
            )
            frontier = _frontier_from(position)
        # A merge over every queue the caller may list, ordered by
        # K = (-priority, enqueued ms, partition, h16(document key)). The cursor is
        # one frontier position F, the K of the last item settled: every item with
        # a K up to F has been returned or left out. Each queue resumes just after
        # F (or from its start, or is skipped), so the cursor has one size whatever
        # the number of queues. A queue whose priority changes during a paging
        # session may skip or repeat its items within that session.
        # A run's items the caller is not shown are left out of each queue's read,
        # which is then settled up to the last item read, as for the scope.
        withheld = self._test_run_item_filter(caller)
        candidates: list[tuple[tuple[int, int, str, str], ReviewItemRecord]] = []
        cut: Optional[tuple[int, int, str, str]] = None
        for r, priority in refs:
            neg_p = -priority
            part = r.partition
            after = _resume_after(neg_p, part, frontier)
            if after is _SKIP:
                continue
            items, resume = self._queue_page(
                caller,
                r,
                open_only=claimable,
                limit=limit,
                after=after,
                # A run's items the caller is not shown are read past, so a queue
                # whose head holds them still contributes a page.
                max_pages=1 if withheld is None else LIST_MAX_PAGES,
                withheld=withheld,
            )
            for item in items:
                candidates.append(
                    ((neg_p, item.enqueued_at_ms, part, keys.h16(item.doc_key)), item)
                )
            if resume:
                # Every item of this queue up to ``resume`` has been read (returned
                # or left out); one after it may sort before the others' items.
                ms, _, h = resume.partition("#")
                k_last = (neg_p, int(ms), part, h)
                cut = k_last if cut is None or k_last < cut else cut
        # Only candidates up to the cut are settled: beyond it, a queue that stopped
        # at its read limit may hold items that sort earlier.
        settled = sorted(
            (c for c in candidates if cut is None or c[0] <= cut), key=lambda c: c[0]
        )
        taken = [c for c in settled if self._sees(caller, c[1])][:limit]
        next_frontier = None
        if len(taken) == limit:
            next_frontier = taken[-1][0]
            more = cut is not None or any(c[0] > next_frontier for c in candidates)
            if not more:
                next_frontier = None
        elif cut is not None:
            next_frontier = cut
        token = None
        if next_frontier is not None and with_token:
            token = keys.encode_cursor(
                {"f": list(next_frontier)},
                operation=OP_LIST_QUEUE_ITEMS,
                principal=caller.reviewer_key,
                listing=listing,
            )
        return ReviewItemPage(
            items=self._views([c[1] for c in taken], caller, filtered=True),
            next_token=token,
        )

    def list_my_work(
        self, caller: CallerContext, *, limit: int, cursor: Optional[str]
    ) -> ReviewItemPage:
        after = None
        if cursor:
            position = keys.decode_cursor(
                cursor, operation=OP_LIST_MY_WORK, principal=caller.reviewer_key
            )
            after = keys.position_value(
                position, "a", keys.SORT_KEY_RE, operation=OP_LIST_MY_WORK
            )
        items, lek = self.store.query_owner(
            caller.reviewer_key, limit=limit, after=after
        )
        # Before the counter is repaired, so a withdrawn claim is not counted.
        items = self._withdraw_held_test_run_items(caller, items)
        if not cursor:
            self.repair_counter(caller.reviewer_key)
        token = None
        if lek:
            token = keys.encode_cursor(
                {"a": lek["OwnerSK"]},
                operation=OP_LIST_MY_WORK,
                principal=caller.reviewer_key,
            )
        # The caller's own items, within their scope as it is now.
        return ReviewItemPage(
            items=self._views(
                [i for i in items if self._sees(caller, i)], caller, filtered=True
            ),
            next_token=token,
        )

    def get_item_detail(
        self, caller: CallerContext, object_key: str
    ) -> ReviewItemDetail:
        record = self._load(object_key)
        self._check_access(caller, record)
        # A case item has no document to read, so none can be missing and withdraw
        # it; with none, it has no sections and no earlier results.
        document = self._document(object_key) if record.subject == "document" else None
        rq = self._rq(record.profile)
        definition = rq.queue(record.queue)
        drafts = {
            d.section_id: d for d in self.store.list_drafts(object_key, record.cycle_id)
        }
        sections: list[ReviewSectionDetail] = []
        doc_sections = {
            str(s.section_id): s for s in (getattr(document, "sections", None) or [])
        }
        for section_id in record.sections:
            s = doc_sections.get(section_id)
            if s is None and doc_sections:
                # Removed by a regroup during review: its draft, if any, is skipped
                # by the finalize run, so it is no longer offered for editing.
                continue
            d = drafts.get(section_id)
            sections.append(
                ReviewSectionDetail(
                    section_id=section_id,
                    document_class=getattr(s, "classification", None),
                    result_uri=getattr(s, "extraction_result_uri", None),
                    draft_uri=f"s3://{self.output_bucket}/{d.s3_key}" if d else None,
                    draft_revision=d.revision if d else None,
                    draft_updated_by=d.updated_by if d else None,
                    draft_updated_at=d.updated_at if d else None,
                    page_ids=[str(p) for p in (getattr(s, "page_ids", None) or [])],
                    reasons=_reason_views(record, section_id),
                )
            )
        history = [
            ReviewHistoryEntryView(
                at=h.at,
                event=h.event,
                actor=h.actor,
                details=json.dumps(h.details) if h.details else None,
            )
            for h in self.store.list_history(object_key, record.cycle_id)
        ]
        my_count = self.store.counter(caller.reviewer_key)
        can_claim, blocked = self._claimability(
            caller, record, my_count, rq.max_claims_per_reviewer
        )
        lists = definition or rq
        latest, earlier = latest_and_earlier(record)
        questionnaire = self._questionnaire_of(record)
        answers = (
            self.store.get_answers(object_key, record.cycle_id)
            if questionnaire is not None
            else None
        )
        # Read whatever the item records: a release that predates results may
        # have rewritten the item without its ResultOutcome while the row stays.
        result = self.store.get_result(object_key, record.cycle_id)
        earlier_results = self._earlier_results(document, record)
        content = self._content(record)
        return ReviewItemDetail(
            item=item_view(
                record, caller, queue_name=definition.name if definition else None
            ),
            queue_name=definition.name if definition else display_name(record.queue),
            sections=sections,
            checklist=list(definition.checklist) if definition else [],
            reject_reasons=list(
                definition.reject_reasons if definition else rq.reject_reasons
            ),
            release_reasons=list(lists.release_reasons),
            accepted_reasons=[
                ReviewReasonEntryView(**e.model_dump())
                for e in lists.reasons_for(ReviewResult.ACCEPTED)
            ],
            rerouted_reasons=[
                ReviewReasonEntryView(**e.model_dump())
                for e in lists.reasons_for(ReviewResult.REROUTED)
            ],
            review_result=_result_view(latest, rq) if latest else None,
            review_results=[_result_view(e, rq) for e in earlier],
            claim_cap=rq.max_claims_per_reviewer,
            my_claim_count=my_count,
            history=history,
            machine_output_manifest_uri=record.machine_manifest_uri,
            can_claim=can_claim,
            claim_blocked_reason=blocked,
            questionnaire=questionnaire.to_json() if questionnaire else None,
            extracted_data=record.extracted_data_mode,
            document_pages=record.document_pages_mode,
            answers=_json(answers["answers"]) if answers else None,
            answers_revision=answers["revision"] if answers else None,
            answers_updated_at=answers["updated_at"] if answers else None,
            answers_updated_by=answers["updated_by"] if answers else None,
            result=_json(result) if result else None,
            earlier_results=_json(earlier_results) if earlier_results else None,
            content=_json(content) if content else None,
            drafts=_json(answers["drafts"]) if answers and answers["drafts"] else None,
        )

    def _content(self, record: ReviewItemRecord) -> list[dict[str, Any]]:
        """The content parts the item shows: a case item's, fixed when it was
        created. A document's item shows its document instead."""
        if record.subject == "document":
            return []
        return self.store.get_content(record.doc_key, record.cycle_id)

    def _earlier_results(
        self, document: Any, record: ReviewItemRecord
    ) -> list[dict[str, Any]]:
        """What earlier items of the document's current processing recorded.

        Each earlier result, oldest first, with the notes people left in that
        item's history (on a skip, a completion, a rejection or a send-back),
        so an approval queue shows what the data-check queue answered. The item's
        own cycle is left out: its history is shown with it already.
        """
        refs = [
            ref
            for ref in (getattr(document, "review_results", None) or [])
            if ref.get("cycle_id") != record.cycle_id
        ]
        earlier = []
        for result in resolve_results(refs, self.store.get_result, record.doc_key):
            notes = [
                {
                    "at": h.at,
                    "event": h.event,
                    "actor": h.actor,
                    "note": str(h.details.get("note")),
                }
                for h in self.store.list_history(record.doc_key, result["cycle_id"])
                if h.details.get("note")
            ]
            earlier.append({"result": result, "notes": notes})
        return earlier

    def document_results(
        self, caller: CallerContext, object_key: str
    ) -> list[dict[str, Any]]:
        """The review results of a document's current processing, oldest first.

        Admin only (and a direct invoke). Read from the document's references; a
        result saved moments ago, whose item is still finalizing and whose run has
        not yet recorded its reference, is included from the item itself. A case
        key is refused: a case item's result is read by key and cycle
        (``get_result``).
        """
        self._require_admin(caller)
        self._document_only(object_key, "A document's results list")
        document = self.document_loader(object_key) if self.document_loader else None
        record = self.store.get_item(object_key)
        refs = current_refs(
            getattr(document, "review_results", None) or [],
            {
                "State": record.state,
                "ResultOutcome": record.result_outcome,
                "Queue": record.queue,
                "CycleId": record.cycle_id,
            }
            if record is not None
            else None,
        )
        return resolve_results(refs, self.store.get_result, object_key)

    def _claimability(
        self, caller: CallerContext, record: ReviewItemRecord, my_count: int, cap: int
    ) -> tuple[bool, Optional[str]]:
        _, now_ms, _ = self._now()
        if record.state == CLAIMED and (record.lease_expires_at_ms or 0) > now_ms:
            if record.owner_key == caller.reviewer_key:
                return False, None
            return False, "ALREADY_CLAIMED"
        if record.state not in (OPEN, CLAIMED):
            return False, "INVALID_STATE"
        if not caller.is_admin and not self.directory.is_member(
            caller, record.profile, record.queue
        ):
            return False, "NOT_A_MEMBER"
        if my_count >= cap:
            return False, "CAP_REACHED"
        return True, None

    # -------------------------------------------------------------- claims

    def claim(
        self, caller: CallerContext, object_key: str, cycle_id: str
    ) -> ReviewItemView:
        return item_view(self._claim(caller, object_key, cycle_id), caller)

    def _claim(
        self,
        caller: CallerContext,
        object_key: str,
        cycle_id: Optional[str],
        *,
        retry_cap: bool = True,
    ) -> ReviewItemRecord:
        old = self._load(object_key)
        self._check_access(caller, old)
        if cycle_id is not None:
            self._check_cycle(old, cycle_id)
        now, now_ms, now_iso = self._now()
        lease_valid = old.state == CLAIMED and (old.lease_expires_at_ms or 0) > now_ms
        if old.state == CLAIMED and lease_valid:
            raise ReviewConflict("ALREADY_CLAIMED", f"claimed by {old.owner_email}")
        if old.state not in (OPEN, CLAIMED):
            raise ReviewConflict("INVALID_STATE", f"the item is {old.state}")
        rq = self._rq(old.profile)
        new = old.model_copy(deep=True)
        reclaim = old.state == CLAIMED and old.owner_key
        self._claim_fields(new, caller, rq.lease_minutes, now_ms, now_iso)
        # A claim is the Annotator assigning the item to themselves: like an Admin
        # assignment it never expires, and the queue's time limit sends a reminder.
        definition = rq.queue(old.queue)
        time_limit = definition.time_limit_minutes if definition else 60
        new.sweep_at_ms = now_ms + time_limit * 60_000
        extra = [
            self.store.counter_txn_item(
                caller.reviewer_key, 1, cap=rq.max_claims_per_reviewer, now_iso=now_iso
            )
        ]
        if reclaim:
            extra.append(
                self.store.counter_txn_item(old.owner_key, -1, now_iso=now_iso)
            )
        event = "reclaimed_expired" if reclaim else "claimed"
        extra.extend(self._history(new, event, caller.email, {}, now_ms, now_iso))
        if old.state == OPEN:
            condition = "#st = :open"
            values: dict[str, Any] = {":open": OPEN}
        else:
            condition = "#st = :claimed AND LeaseExpiresAtMs <= :now"
            values = {":claimed": CLAIMED, ":now": now_ms}
        try:
            self._write(old, new, condition=condition, values=values, extra_txn=extra)
        except DynamoDBTransactionCanceledError as exc:
            if exc.reason_code(1) == "ConditionalCheckFailed":
                # At the cap: a claim the caller holds on a run's item they are
                # not shown is withdrawn first, then the counter is repaired.
                if retry_cap and (
                    self._release_hidden_claims(caller)
                    or self.repair_counter(caller.reviewer_key)
                ):
                    return self._claim(caller, object_key, cycle_id, retry_cap=False)
                raise ReviewConflict(
                    "CAP_REACHED",
                    f"you already hold {rq.max_claims_per_reviewer} claims",
                ) from None
            current = self.store.get_item(object_key)
            if current and current.state == CLAIMED:
                raise ReviewConflict(
                    "ALREADY_CLAIMED", f"claimed by {current.owner_email}"
                ) from None
            raise ReviewConflict(
                "INVALID_STATE", "the item changed; reload it"
            ) from None
        _put_metric("ReviewClaims")
        logger.info("event=review_claimed reclaim=%s", bool(reclaim))
        return new

    def claim_next(
        self, caller: CallerContext, ref: Optional[QueueRef] = None
    ) -> ClaimNextResult:
        refs = self._caller_refs(caller, ref)
        tiers: dict[int, list[QueueRef]] = {}
        for r, priority in refs:
            tiers.setdefault(priority, []).append(r)
        _, now_ms, _ = self._now()
        attempts = 0
        saw_open = False
        cap_hits = 0
        # An item of a Test Studio run's document the caller is not shown is never
        # claimed for them, as no listing returns it. The peeks read past such
        # items as they read past items outside the scope; one run-record lookup
        # serves every tier of the request.
        withheld = self._test_run_item_filter(caller)
        for priority in sorted(tiers, reverse=True):
            candidates: list[ReviewItemRecord] = []
            for r in tiers[priority]:
                candidates.extend(self._claimable_peek(caller, r, now_ms, withheld))
            # Oldest first, except that an item the caller just released goes behind
            # the others: Release keeps its enqueue time, so it would be next again.
            candidates.sort(
                key=lambda i: (
                    self._recently_released_by(caller, i, now_ms),
                    i.enqueued_at_ms,
                    i.doc_key,
                )
            )
            for candidate in candidates:
                saw_open = True
                if attempts >= CLAIM_NEXT_ATTEMPTS:
                    return ClaimNextResult(item=None, reason="CONTENDED")
                attempts += 1
                try:
                    record = self._claim(caller, candidate.doc_key, candidate.cycle_id)
                    return ClaimNextResult(item=item_view(record, caller))
                except ReviewConflict as exc:
                    if exc.code == "CAP_REACHED":
                        cap_hits += 1
                    continue
                except ReviewAccessDenied:
                    continue
        if cap_hits and cap_hits == attempts:
            return ClaimNextResult(item=None, reason="CAP_REACHED")
        return ClaimNextResult(item=None, reason="CONTENDED" if saw_open else "EMPTY")

    def _profile_index_peek(
        self,
        caller: CallerContext,
        ref: QueueRef,
        profiles: Sequence[str],
        now_ms: int,
        withheld: Optional[Callable[[ReviewItemRecord], bool]] = None,
    ) -> list[ReviewItemRecord]:
        """``_claimable_peek`` through ``QueueProfileIndex``."""
        found: list[ReviewItemRecord] = []
        released: list[ReviewItemRecord] = []
        # A scoped caller reads only its admitted profiles' open items
        # (``QueueProfileIndex``), so a backlog of other profiles' items does not
        # hide its own. Each profile is read past the caller's recent releases.
        for profile in profiles:
            after: Optional[str] = None
            kept = 0
            # Bounded like the queue read: a long run of the caller's own recent
            # releases at the head of a profile is not read to its end.
            for _ in range(CLAIM_NEXT_MAX_PAGES):
                items, more = self.store.query_queue_profile(
                    ref.queue,
                    profile,
                    open_only=True,
                    limit=CLAIM_NEXT_SCAN_PAGE,
                    after=after,
                )
                for item in items:
                    if withheld is not None and withheld(item):
                        continue
                    if self._recently_released_by(caller, item, now_ms):
                        released.append(item)
                    else:
                        found.append(item)
                        kept += 1
                if kept >= CLAIM_NEXT_TIER_PEEK or not more or not items:
                    break
                after = keys.queue_sk(items[-1].enqueued_at_ms, items[-1].doc_key)
        found.sort(key=lambda i: (i.enqueued_at_ms, i.doc_key))
        released.sort(key=lambda i: (i.enqueued_at_ms, i.doc_key))
        return (found[:CLAIM_NEXT_TIER_PEEK] + released)[:CLAIM_NEXT_TIER_PEEK]

    def _claimable_peek(
        self,
        caller: CallerContext,
        ref: QueueRef,
        now_ms: int,
        withheld: Optional[Callable[[ReviewItemRecord], bool]] = None,
    ) -> list[ReviewItemRecord]:
        """A queue's oldest open items within the caller's scope, for Claim next.

        Only these are tried, so the attempts are spent on items the caller may
        claim; the queue is read past the items left out (outside the scope, or
        ``withheld``: a Test Studio run's item the caller is not shown), a bounded
        number of pages.
        """
        found: list[ReviewItemRecord] = []
        released: list[ReviewItemRecord] = []
        profiles = self._scoped_profiles(caller, ref)
        if profiles is not None:
            try:
                return self._profile_index_peek(caller, ref, profiles, now_ms, withheld)
            except DynamoDBError:
                # Still being built: the bounded read below answers instead.
                logger.warning("event=review_profile_index_unreadable", exc_info=True)
        start: Optional[dict] = None
        for page in range(CLAIM_NEXT_MAX_PAGES):
            # The first read is the peek itself, so a queue whose oldest items are
            # in scope costs no more than that; the larger reads only follow items
            # that were left out.
            limit = CLAIM_NEXT_TIER_PEEK if page == 0 else CLAIM_NEXT_SCAN_PAGE
            items, start = self.store.query_queue(
                ref, open_only=True, limit=limit, start_key=start
            )
            for item in items:
                if not self._sees(caller, item):
                    continue
                if withheld is not None and withheld(item):
                    continue
                # An item the caller just released is not counted towards the peek,
                # so the queue is read on past a run of them to an item they did not.
                # A tier holding only such items therefore costs the full bounded scan
                # on each Next item until the window lapses; that cost is accepted.
                if self._recently_released_by(caller, item, now_ms):
                    released.append(item)
                else:
                    found.append(item)
            if len(found) >= CLAIM_NEXT_TIER_PEEK or not start:
                break
        return (found + released)[:CLAIM_NEXT_TIER_PEEK]

    @staticmethod
    def _recently_released_by(
        caller: CallerContext, record: ReviewItemRecord, now_ms: int
    ) -> bool:
        """Whether the item's latest result is the caller's own release,
        recorded within ``RECENT_RELEASE_MS``."""
        if not record.recorded_results:
            return False
        latest = record.recorded_results[-1]
        if latest.review_result != ReviewResult.RELEASED.value:
            return False
        if (latest.reviewed_by or "").lower() != (caller.email or "").lower():
            return False
        try:
            at = datetime.fromisoformat(str(latest.reviewed_at).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return False
        if at.tzinfo is None:
            # Every result is stamped in UTC (``iso``); read a stamp without a zone
            # as UTC too, never as the host's local time.
            at = at.replace(tzinfo=timezone.utc)
        # A release stamped ahead of this clock (skew between writer and reader)
        # does not count as recent for ever.
        return 0 <= now_ms - _ms(at) < RECENT_RELEASE_MS

    def _owned_live(
        self, caller: CallerContext, object_key: str, cycle_id: str
    ) -> ReviewItemRecord:
        record = self._load(object_key)
        self._check_access(caller, record)
        self._check_cycle(record, cycle_id)
        if record.state != CLAIMED:
            raise ReviewConflict("INVALID_STATE", f"the item is {record.state}")
        if record.owner_key != caller.reviewer_key:
            logger.warning("Rejecting review-queue operation: NOT_LEASE_HOLDER")
            raise ReviewAccessDenied(
                "NOT_LEASE_HOLDER", "you don't hold this item's claim"
            )
        return record

    def _lease_condition(
        self, owner_key: str, now_ms: int
    ) -> tuple[str, dict[str, Any]]:
        return (
            "#st = :claimed AND OwnerKey = :me AND LeaseExpiresAtMs > :now",
            {":claimed": CLAIMED, ":me": owner_key, ":now": now_ms},
        )

    def _raise_lease_failure(self, object_key: str, owner_key: str) -> None:
        current = self.store.get_item(object_key)
        _, now_ms, _ = self._now()
        if current is None:
            raise ReviewItemNotFound("ITEM_NOT_FOUND", "the review item doesn't exist")
        if current.state != CLAIMED:
            raise ReviewConflict("INVALID_STATE", f"the item is {current.state}")
        if current.owner_key != owner_key:
            raise ReviewAccessDenied(
                "NOT_LEASE_HOLDER", "you don't hold this item's claim"
            )
        if (current.lease_expires_at_ms or 0) <= now_ms:
            raise ReviewConflict(
                "LEASE_EXPIRED", "your claim expired; claim the item again"
            )
        raise ReviewConflict("INVALID_STATE", "the item changed; reload it")

    def renew(
        self, caller: CallerContext, object_key: str, cycle_id: str
    ) -> ReviewItemView:
        old = self._owned_live(caller, object_key, cycle_id)
        _, now_ms, _ = self._now()
        new = old.model_copy(deep=True)
        minutes = old.lease_minutes or self._rq(old.profile).lease_minutes
        new.lease_expires_at_ms = now_ms + minutes * 60_000
        new.lease_warned_for_ms = None
        new.sweep_at_ms = new.lease_expires_at_ms - warning_lead_ms(minutes)
        condition, values = self._lease_condition(caller.reviewer_key, now_ms)
        try:
            self._write(old, new, condition=condition, values=values)
        except DynamoDBTransactionCanceledError:
            self._raise_lease_failure(object_key, caller.reviewer_key)
        return item_view(new, caller)

    def release(
        self,
        caller: CallerContext,
        object_key: str,
        cycle_id: str,
        reason: str,
        review_note: Optional[str] = None,
    ) -> ReviewItemView:
        """Give an assigned item back to its queue unfinished (Release), saying why."""
        if not reason or not reason.strip():
            raise ReviewValidationError("REASON_REQUIRED", "choose a release reason")
        old = self._owned_live(caller, object_key, cycle_id)
        rq = self._rq(old.profile)
        definition = rq.queue(old.queue)
        entry = resolve_reason(
            (definition or rq).reasons_for(ReviewResult.RELEASED),
            reason,
            result=ReviewResult.RELEASED,
        )
        now, now_ms, now_iso = self._now()
        new = old.model_copy(deep=True)
        new.state = OPEN
        self._release_fields(new)
        released = record_result(
            new,
            ReviewResult.RELEASED,
            by=caller.email,
            at=now_iso,
            queue=old.queue,
            reason=entry,
            note=review_note,
        )
        new.status_sequence += 1
        extra = [self.store.counter_txn_item(caller.reviewer_key, -1, now_iso=now_iso)]
        extra.extend(
            self._history(
                new,
                "released",
                caller.email,
                {
                    "reason": reason,
                    "result": ReviewResult.RELEASED.value,
                    **({"note": review_note} if review_note else {}),
                    "review": _review_details(released),
                },
                now_ms,
                now_iso,
            )
        )
        try:
            self._write(
                old,
                new,
                condition="#st = :claimed AND OwnerKey = :me",
                values={":claimed": CLAIMED, ":me": caller.reviewer_key},
                extra_txn=extra,
            )
        except DynamoDBTransactionCanceledError:
            self._raise_lease_failure(object_key, caller.reviewer_key)
        self._republish_in_review(new, now)
        return item_view(new, caller)

    def _republish_in_review(
        self, record: ReviewItemRecord, now: datetime, *, document: Any = _UNREAD
    ) -> None:
        """Publish the status object again at the sequence the action's write took.

        With the questionnaire results the document references (``document``, read
        here when the caller has not read it). Best effort: a failure is logged
        (with no note text) and never fails the action; the next publish writes a
        later sequence. A case item has no status object.
        """
        if not self.output_bucket or record.subject == "case":
            return
        machine_ref = (
            RunRef(
                run_id=record.phase1_run_id, manifest_uri=record.machine_manifest_uri
            )
            if record.phase1_run_id
            else None
        )
        try:
            status_object.write(
                self.s3,
                self.output_bucket,
                record,
                ReviewStatus.IN_REVIEW,
                sequence=record.status_sequence,
                run_id=record.phase1_run_id,
                machine_ref=machine_ref,
                now=now,
                results=results_of_document(
                    self._loaded(record.doc_key) if document is _UNREAD else document,
                    self.store,
                ),
            )
        except Exception:  # noqa: BLE001 — best effort (D23)
            logger.warning(
                "event=review_status_publish_failed sequence=%d",
                record.status_sequence,
            )

    def _loaded(self, object_key: str) -> Any:
        """The document, or ``None`` with no loader; never withdraws (best effort)."""
        return self.document_loader(object_key) if self.document_loader else None

    # -------------------------------------------------------------- drafts

    def _read_json_uri(self, uri: Optional[str]) -> Any:
        if not uri:
            return None
        try:
            return self.s3.get_json_content(uri)
        except Exception:  # noqa: BLE001 — the diff base is best effort
            logger.warning("event=review_draft_base_unreadable", exc_info=True)
            return None

    def save_draft(
        self,
        caller: CallerContext,
        object_key: str,
        cycle_id: str,
        section_id: str,
        data: Any,
        base_revision: Optional[int],
    ) -> ReviewDraftView:
        old = self._owned_live(caller, object_key, cycle_id)
        self._document_only(object_key, "A section draft")
        if not old.corrections_allowed:
            # The queue shows the extracted data read-only or not at all: the
            # service refuses the correction, not only the screen.
            logger.warning("Rejecting a correction: CORRECTIONS_NOT_ALLOWED")
            raise ReviewValidationError(
                "CORRECTIONS_NOT_ALLOWED",
                "this queue's extracted data is view only or hidden",
            )
        if section_id not in old.sections:
            raise ReviewValidationError("BAD_ARGUMENT", "the section isn't in review")
        if not isinstance(data, dict):
            raise ReviewValidationError(
                "BAD_ARGUMENT", "draft data must be a JSON object"
            )
        # The review record of a section result is written when a completed
        # review is applied. A posted one is dropped, so a draft cannot mark a
        # section as reviewed. So is a posted edit trail: the server writes
        # ``_editHistory`` when the review's edits are applied (finalize).
        data = {
            k: v for k, v in data.items() if k not in (REVIEW_KEY, EDIT_HISTORY_KEY)
        }
        body = json.dumps(data, separators=(",", ":"))
        if len(body.encode("utf-8")) > MAX_DRAFT_BYTES:
            raise ReviewValidationError(
                "DRAFT_TOO_LARGE", "the draft exceeds 2,000,000 bytes"
            )
        if draft_depth(data) > MAX_DRAFT_DEPTH:
            raise ReviewValidationError(
                "BAD_ARGUMENT", "the draft is nested too deeply"
            )
        current = self.store.get_draft(object_key, cycle_id, section_id)
        current_rev = current.revision if current else 0
        if base_revision is not None and base_revision != current_rev:
            raise ReviewConflict("STALE_DRAFT", "a newer draft was saved; reload it")
        now, now_ms, now_iso = self._now()
        revision = current_rev + 1
        s3_key = DRAFT_KEY_FORMAT.format(
            doc=object_key, cycle=cycle_id, section=section_id, revision=revision
        )
        # Always against the stored section result, never the previous draft:
        # the changed fields then cover every save of the cycle, not the last.
        section = None
        document = self.document_loader(object_key) if self.document_loader else None
        for s in getattr(document, "sections", None) or []:
            if str(s.section_id) == section_id:
                section = s
        base = self._read_json_uri(getattr(section, "extraction_result_uri", None))
        diff = changed_fields(base, data)
        self.s3.write_content(body, self.output_bucket, s3_key, "application/json")
        authors = sorted(set((current.authors if current else [])) | {caller.email})
        draft = DraftRecord(
            doc_key=object_key,
            cycle_id=cycle_id,
            section_id=section_id,
            S3Key=s3_key,
            revision=revision,
            updated_by=caller.email,
            updated_at=now_iso,
            authors=authors,
            changed_fields=diff[:MAX_CHANGED_FIELDS],
            changed_fields_truncated=len(diff) > MAX_CHANGED_FIELDS,
            size_bytes=len(body.encode("utf-8")),
            logged_for_claim_ms=current.logged_for_claim_ms if current else None,
            expires_after=old.expires_after,
        )
        new = old.model_copy(deep=True)
        minutes = old.lease_minutes or self._rq(old.profile).lease_minutes
        new.lease_expires_at_ms = now_ms + minutes * 60_000
        new.lease_warned_for_ms = None
        new.sweep_at_ms = new.lease_expires_at_ms - warning_lead_ms(minutes)
        new.has_draft = True
        new.draft_updated_at = now_iso
        new.draft_updated_by = caller.email
        extra: list[dict[str, Any]] = []
        if draft.logged_for_claim_ms != old.claimed_at_ms:
            draft.logged_for_claim_ms = old.claimed_at_ms
            extra.extend(
                self._history(
                    new,
                    "draft_saved",
                    caller.email,
                    {"section": section_id},
                    now_ms,
                    now_iso,
                )
            )
        extra.insert(
            0,
            self.store.draft_txn_item(
                draft, expected_revision=current.revision if current else None
            ),
        )
        condition, values = self._lease_condition(caller.reviewer_key, now_ms)
        try:
            self._write(old, new, condition=condition, values=values, extra_txn=extra)
        except DynamoDBTransactionCanceledError as exc:
            if exc.reason_code(1) == "ConditionalCheckFailed":
                raise ReviewConflict(
                    "STALE_DRAFT", "a newer draft was saved; reload it"
                ) from None
            self._raise_lease_failure(object_key, caller.reviewer_key)
        return ReviewDraftView(
            section_id=section_id,
            revision=revision,
            draft_uri=f"s3://{self.output_bucket}/{s3_key}",
            updated_at=now_iso,
            lease_expires_at=iso_from_ms(new.lease_expires_at_ms),
            changed_field_count=len(diff),
        )

    def save_answers(
        self,
        caller: CallerContext,
        object_key: str,
        cycle_id: str,
        answers: Any,
        base_revision: Optional[int],
        drafts: Any = None,
    ) -> ReviewAnswersDraftView:
        """Save the holder's questionnaire answers as a draft.

        For the item's holder, as a signed-in person, under the same lease rules as
        a section draft: saving extends the lease, and the draft is kept, by item
        and cycle, when the item is skipped, reassigned or released. Answers are
        checked as they are saved (types, choice keys, ranges, lengths; required
        answers are not enforced until Submit), and the answer of a question its
        Show when condition hides is cleared. ``drafts``, the edited text of the
        item's editable draft parts, are saved with them; left out, the saved ones
        are kept. The values are never logged; the history records that answers
        were saved, once per claim.
        """
        old = self._owned_live(caller, object_key, cycle_id)
        self._require_person(caller)
        questionnaire = self._questionnaire_of(old)
        if questionnaire is None:
            raise ReviewValidationError(
                "NO_QUESTIONNAIRE", "this item has no questionnaire"
            )
        normalised = check_answers(questionnaire, answers, mode="draft")
        body = _json(normalised)
        # The bound the result applies, so the person learns it while typing.
        check_answers_size(normalised)
        if drafts is not None:
            drafts = check_drafts(self._content(old), drafts)
        current = self.store.get_answers(object_key, cycle_id)
        current_rev = current["revision"] if current else 0
        if drafts is None:
            drafts = current["drafts"] if current else {}
        if base_revision is not None and base_revision != current_rev:
            raise ReviewConflict(
                "STALE_ANSWERS", "newer answers were saved; reload them"
            )
        _, now_ms, now_iso = self._now()
        new = old.model_copy(deep=True)
        minutes = old.lease_minutes or self._rq(old.profile).lease_minutes
        new.lease_expires_at_ms = now_ms + minutes * 60_000
        new.lease_warned_for_ms = None
        new.sweep_at_ms = new.lease_expires_at_ms - warning_lead_ms(minutes)
        new.has_draft = True
        new.draft_updated_at = now_iso
        new.draft_updated_by = caller.email
        logged = current["logged_for_claim_ms"] if current else None
        extra: list[dict[str, Any]] = []
        if logged != old.claimed_at_ms:
            logged = old.claimed_at_ms
            extra.extend(
                self._history(
                    new,
                    "answers_saved",
                    caller.email,
                    {"questionnaire_version": questionnaire.version},
                    now_ms,
                    now_iso,
                )
            )
        extra.insert(
            0,
            self.store.answers_txn_item(
                object_key,
                cycle_id,
                answers_json=body,
                revision=current_rev + 1,
                expected_revision=current_rev if current else None,
                questionnaire_version=questionnaire.version,
                updated_by=caller.email,
                updated_at=now_iso,
                logged_for_claim_ms=logged,
                expires_after=old.expires_after,
                drafts_json=_json(drafts) if drafts else None,
            ),
        )
        condition, values = self._lease_condition(caller.reviewer_key, now_ms)
        try:
            self._write(old, new, condition=condition, values=values, extra_txn=extra)
        except DynamoDBTransactionCanceledError as exc:
            if exc.reason_code(1) == "ConditionalCheckFailed":
                raise ReviewConflict(
                    "STALE_ANSWERS", "newer answers were saved; reload them"
                ) from None
            self._raise_lease_failure(object_key, caller.reviewer_key)
        return ReviewAnswersDraftView(
            revision=current_rev + 1,
            updated_at=now_iso,
            lease_expires_at=iso_from_ms(new.lease_expires_at_ms),
            answers=body,
            drafts=_json(drafts),
        )

    def _result_txn(
        self,
        caller: CallerContext,
        record: ReviewItemRecord,
        *,
        answers: Any,
        channel: Optional[str],
        outcome: str,
        document: Any = _UNREAD,
        drafts: Any = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """The transact item that saves the item's result, and history details.

        For an item with a questionnaire: refused unless the caller holds the item
        and is a signed-in person. ``answers`` and ``drafts`` left out are the
        saved draft's. On Submit (``complete``) every rule is checked; a Reject
        records what was answered without enforcing required answers. The result
        holds the item's content parts, and the drafts when it has any. An item
        with no questionnaire saves no result, and refuses answers.
        """
        questionnaire = self._questionnaire_of(record)
        if questionnaire is None:
            if answers or drafts:
                raise ReviewValidationError(
                    "NO_QUESTIONNAIRE", "this item has no questionnaire"
                )
            return [], {}
        if record.owner_key != caller.reviewer_key:
            logger.warning("Rejecting a questionnaire answer: NOT_LEASE_HOLDER")
            raise ReviewAccessDenied(
                "NOT_LEASE_HOLDER",
                "only the person the item is assigned to answers its questionnaire",
            )
        self._require_person(caller)
        via = channel or DEFAULT_CHANNEL
        if via not in CHANNELS:
            raise ReviewValidationError("BAD_ARGUMENT", "channel must be web_ui or api")
        parts = self._content(record)
        guards: list[dict[str, Any]] = []
        if answers is None or (drafts is None and editable_drafts(parts)):
            draft = self.store.get_answers(record.doc_key, record.cycle_id)
            if answers is None:
                answers = draft["answers"] if draft else {}
            if drafts is None:
                drafts = draft["drafts"] if draft else {}
            # The draft read is the one submitted: an autosave landing between
            # this read and the write cancels the write instead of being lost.
            guards.append(
                self.store.answers_check_txn_item(
                    record.doc_key,
                    record.cycle_id,
                    draft["revision"] if draft else None,
                )
            )
        checked = check_answers(
            questionnaire,
            answers,
            mode="submit" if outcome == "complete" else "reject",
        )
        drafts = check_drafts(parts, drafts or {})
        _, _, now_iso = self._now()
        content = list(parts)
        if record.subject == "document":
            if document is _UNREAD:
                document = self._document(record.doc_key)
            content.append(
                document_part(
                    s3=self.s3,
                    doc_key=record.doc_key,
                    document=document,
                    section_ids=record.sections,
                    extracted_data=record.extracted_data_mode,
                    input_bucket=os.environ.get("INPUT_BUCKET"),
                )
            )
        result = build_result(
            queue=record.queue,
            cycle_id=record.cycle_id,
            content=content,
            questionnaire=questionnaire,
            outcome="complete" if outcome == "complete" else "rejected",
            user=caller.email,
            via=via,
            submitted_at=now_iso,
            answers=checked,
            drafts=drafts if parts else None,
        )
        txn = self.store.result_txn_item(
            record.doc_key,
            record.cycle_id,
            result_json=result_json(result),
            queue=record.queue,
            outcome=result["outcome"],
            submitted_at=now_iso,
            expires_after=record.expires_after,
        )
        return [txn, *guards], {
            "questionnaire_version": questionnaire.version,
            "via": via,
        }

    def get_result(
        self, caller: CallerContext, object_key: str, cycle_id: str
    ) -> Optional[dict[str, Any]]:
        """An item's result, by document and cycle; ``None`` when it has none.

        Admin only (and a direct invoke, which runs as one): results are read by
        integrators, and the item's own screen gets its result with the item.
        """
        self._require_admin(caller)
        if not keys.CYCLE_ID_RE.match(cycle_id or ""):
            raise ReviewValidationError("BAD_ARGUMENT", "cycleId is not valid")
        return self.store.get_result(object_key, cycle_id)

    def get_questionnaire_version(
        self, caller: CallerContext, queue_id: str, version: int
    ) -> Questionnaire:
        """A saved version of a queue's questionnaire (Admin)."""
        self._require_admin(caller)
        queue_id = (queue_id or "").strip().lower()
        if not _QUEUE_ID_RE.match(queue_id) or version < 1:
            raise ReviewValidationError("BAD_ARGUMENT", "no such questionnaire version")
        found = self.directory.queue_defs.get_questionnaire(queue_id, version)
        if found is None:
            raise ReviewItemNotFound(
                "QUESTIONNAIRE_NOT_FOUND", "no such questionnaire version"
            )
        return found

    # -------------------------------------------------------- dispositions

    def _disposable(
        self, caller: CallerContext, object_key: str, cycle_id: str
    ) -> ReviewItemRecord:
        """The item a disposition applies to: the caller's claim, or any claim (Admin)."""
        record = self._load(object_key)
        self._check_access(caller, record)
        self._check_disposable(caller, record, cycle_id)
        return record

    def _check_disposable(
        self, caller: CallerContext, record: ReviewItemRecord, cycle_id: str
    ) -> None:
        """Refuse a disposition of a record that is not the caller's to dispose."""
        self._check_cycle(record, cycle_id)
        if record.state != CLAIMED:
            raise ReviewConflict("INVALID_STATE", f"the item is {record.state}")
        if record.owner_key != caller.reviewer_key and not caller.is_admin:
            logger.warning("Rejecting review-queue disposition: NOT_LEASE_HOLDER")
            raise ReviewAccessDenied(
                "NOT_LEASE_HOLDER", "you don't hold this item's claim"
            )

    def _disposition_condition(
        self, caller: CallerContext, record: ReviewItemRecord, now_ms: int
    ):
        if record.owner_key == caller.reviewer_key:
            return self._lease_condition(caller.reviewer_key, now_ms)
        # Admin completing someone else's claim: the claim must still be held.
        return "#st = :claimed AND OwnerKey = :owner", {
            ":claimed": CLAIMED,
            ":owner": record.owner_key,
        }

    def _finalize(
        self,
        caller: CallerContext,
        object_key: str,
        cycle_id: str,
        *,
        disposition: str,
        apply: Callable[[ReviewItemRecord], None],
        result: ReviewResult,
        reason_entry: Optional[ReasonEntry] = None,
        review_note: Optional[str] = None,
        details: Optional[Mapping[str, Any]] = None,
        extra_txn: Sequence[dict[str, Any]] = (),
        document: Any = _UNREAD,
    ) -> ReviewItemView:
        """Move the item the caller holds to FINALIZING and send its finalize message.

        ``details`` go into the history entry, with the reason and the note.
        """
        view, _ = self._finalize_item(
            caller,
            object_key,
            cycle_id,
            disposition=disposition,
            apply=apply,
            access="holder",
            result=result,
            reason_entry=reason_entry,
            review_note=review_note,
            details={
                **dict(details or {}),
                **({"reason": reason_entry.key} if reason_entry else {}),
                **({"note": review_note} if review_note else {}),
            },
            extra_txn=extra_txn,
            document=document,
        )
        return view

    def _skippable(
        self, caller: CallerContext, object_key: str, cycle_id: str
    ) -> ReviewItemRecord:
        """The item Skip All Reviews applies to: OPEN, or CLAIMED by the caller (any
        claim for an Admin), within the caller's scope and queues. Never a case
        item, which has no machine results to finish with."""
        record = self._load(object_key)
        self._check_access(caller, record)
        self._document_only(object_key, "Skip review")
        self._check_cycle(record, cycle_id)
        if record.state not in (OPEN, CLAIMED):
            raise ReviewConflict("INVALID_STATE", f"the item is {record.state}")
        if (
            record.state == CLAIMED
            and record.owner_key != caller.reviewer_key
            and not caller.is_admin
        ):
            logger.warning("Rejecting skip of a review another reviewer holds")
            raise ReviewHeldByOther()
        return record

    def _finalize_item(
        self,
        caller: CallerContext,
        object_key: str,
        cycle_id: str,
        *,
        disposition: str,
        apply: Callable[[ReviewItemRecord], None],
        access: str,
        result: ReviewResult,
        reason_entry: Optional[ReasonEntry],
        review_note: Optional[str],
        details: Mapping[str, Any],
        extra_txn: Sequence[dict[str, Any]] = (),
        document: Any = _UNREAD,
    ) -> tuple[ReviewItemView, bool]:
        """Move the item to FINALIZING; return its view and whether the finalize
        message was sent.

        ``access`` is ``holder`` (the claimant, or an Admin on a claim: Complete,
        Reject) or ``skip`` (Skip review and Skip All Reviews: an OPEN item, the
        caller's own claim, or for an Admin any claim). A claimant other than the
        caller is told their claim ended. The review result is recorded in the
        same write, and the status object is republished at the sequence it took.
        """
        if access == "skip":
            old = self._skippable(caller, object_key, cycle_id)
        else:
            old = self._disposable(caller, object_key, cycle_id)
        now, now_ms, now_iso = self._now()
        new = old.model_copy(deep=True)
        apply(new)
        recorded = record_result(
            new,
            result,
            by=caller.email,
            at=now_iso,
            queue=old.queue,
            reason=reason_entry,
            note=review_note,
        )
        new.status_sequence += 1
        details = {
            **dict(details),
            "result": result.value,
            "review": _review_details(recorded),
        }
        new.state = FINALIZING
        new.disposition = disposition
        new.disposed_by = caller.email
        new.disposed_at = now_iso
        if new.subject == "document":
            new.finalize_attempt = 1
            new.finalize_token = finalize_token(object_key, old.cycle_id, 1)
            new.finalize_execution_name = finalize_execution_name(
                object_key, new.finalize_token
            )
            new.finalize_requested_at = now_iso
            new.finalize_resend_count = 0
        owner = old.owner_key
        self._release_fields(new)
        new.sweep_at_ms = now_ms + FINALIZE_SWEEP_MS
        extra = (
            [self.store.counter_txn_item(owner, -1, now_iso=now_iso)] if owner else []
        )
        # The item's result, written once in the same transaction as FINALIZING.
        extra.extend(extra_txn)
        extra.extend(
            self._history(
                new,
                _HISTORY_EVENTS[disposition],
                caller.email,
                details,
                now_ms,
                now_iso,
            )
        )
        if access == "skip":
            if old.state == OPEN:
                condition, values = "#st = :st", {":st": OPEN}
            else:
                condition, values = (
                    "#st = :st AND OwnerKey = :owner",
                    {
                        ":st": CLAIMED,
                        ":owner": old.owner_key,
                    },
                )
        else:
            condition, values = self._disposition_condition(caller, old, now_ms)
        try:
            self._write(old, new, condition=condition, values=values, extra_txn=extra)
        except DynamoDBTransactionCanceledError:
            if access != "holder":
                raise ReviewConflict(
                    "INVALID_STATE", "the item changed; reload it"
                ) from None
            self._raise_lease_failure(object_key, owner or caller.reviewer_key)
        self._republish_in_review(new, now, document=document)
        if new.subject == "case":
            # No run: the result goes to the workflow, and the item ends.
            new = self.finish_case_item(new)
            sent = new.state != FINALIZING
        else:
            sent = self._send_finalize(new)
        if not sent and access == "skip":
            try:
                _, ms, iso_now = self._now()
                self.store.put_history(
                    new.doc_key,
                    new.cycle_id,
                    FINALIZE_SEND_FAILED_EVENT,
                    "system",
                    {k: v for k, v in details.items() if k == "jobId"},
                    keys.history_ttl(new),
                    now_ms=ms,
                    now_iso=iso_now,
                )
            except Exception:  # noqa: BLE001 — best effort; the sweeper resends
                logger.warning("event=review_history_put_failed", exc_info=True)
        _put_metric(
            DISPOSITION_METRIC,
            dimensions=[{"Name": "Kind", "Value": _METRIC_KINDS[disposition]}],
        )
        notify_claimant = access == "skip" and old.owner_key != caller.reviewer_key
        if notify_claimant and old.state == CLAIMED and old.owner_email:
            self.notify.claim_released(new, old.owner_email, disposition)
        logger.info("event=review_disposed disposition=%s", disposition)
        return item_view(new, caller), sent

    def skip_all_reviews(
        self,
        caller: CallerContext,
        object_key: str,
        cycle_id: str,
        *,
        reason: str,
        review_note: Optional[str] = None,
        source: str = "ui",
        job_id: Optional[str] = None,
    ) -> tuple[ReviewItemView, bool]:
        """Skip All Reviews on a queue item, or an Admin's Skip review
        (``source="review_queue"``): finish it with its machine results.

        Allowed on an OPEN item, the caller's own claim, or (Admin) any claim, in
        the caller's scope. Recorded as the ``skipped`` disposition and review
        result with the reason, note, source and bulk job id. Returns the view and
        whether the finalize message was sent (a failed send is resent by the
        sweeper and recorded in the item's history).
        """
        from .statuses import SKIP_ALL_REASONS

        if reason not in SKIP_ALL_REASONS:
            raise ReviewValidationError(
                "REASON_REQUIRED",
                "reason must be one of: " + ", ".join(SKIP_ALL_REASONS),
            )
        review_note = (review_note or "").strip() or None
        if review_note and len(review_note) > MAX_NOTE:
            raise ReviewValidationError("BAD_ARGUMENT", "the note is too long")

        def apply(r: ReviewItemRecord) -> None:
            if r.questionnaire_version and not caller.is_admin:
                # A questionnaire queue is a gate: skipping it would send the
                # document on with no answers. Only an Admin may (Skip review),
                # and the skip records no questionnaire result.
                logger.warning("Rejecting skip of a questionnaire item: ROLE")
                raise ReviewAccessDenied(
                    "QUESTIONNAIRE_REQUIRED",
                    "this item's questionnaire must be answered; only an Admin can "
                    "skip it",
                )
            r.skip_job_id = job_id

        return self._finalize_item(
            caller,
            object_key,
            cycle_id,
            disposition="skipped",
            apply=apply,
            access="skip",
            result=ReviewResult.SKIPPED,
            # The Skip All Reviews reasons are sentences, not keys: the reason is
            # its own key, as reject and release reasons are.
            reason_entry=ReasonEntry.plain(reason),
            review_note=review_note,
            details={
                "reason": reason,
                **({"note": review_note} if review_note else {}),
                "source": source,
                **({"jobId": job_id} if job_id else {}),
            },
        )

    def _send_finalize(self, record: ReviewItemRecord) -> bool:
        """Send the finalize message; return whether it was sent. A failure is
        logged and healed by the sweeper."""
        if self.finalize_sender is None:
            logger.error("event=review_finalize_send_failed reason=no_sender")
            _put_metric("ReviewFinalizeSendFailures")
            return False
        try:
            self.finalize_sender.send(record)
        except Exception:  # noqa: BLE001 — recorded; the sweeper resends (FR-11)
            logger.error("event=review_finalize_send_failed", exc_info=True)
            _put_metric("ReviewFinalizeSendFailures")
            return False
        try:
            _, _, now_iso = self._now()
            self.store.client.update_item(
                keys.item_key(record.doc_key),
                "SET FinalizeSentAt = :t",
                expression_attribute_values={
                    ":t": now_iso,
                    ":tok": record.finalize_token,
                },
                condition_expression="FinalizeToken = :tok",
                return_values="NONE",
            )
        except Exception:  # noqa: BLE001 — best effort bookkeeping
            logger.debug("FinalizeSentAt not recorded", exc_info=True)
        return True

    def complete(
        self,
        caller: CallerContext,
        object_key: str,
        cycle_id: str,
        checklist: Optional[Sequence[bool]] = None,
        review_result: str = ReviewResult.ACCEPTED.value,
        reason: Optional[str] = None,
        review_note: Optional[str] = None,
        *,
        answers: Any = None,
        channel: Optional[str] = None,
        drafts: Any = None,
    ) -> ReviewItemView:
        """Complete (Submit) an item: ``accepted``, or ``rerouted`` with a reroute
        reason (routing then decides where the document goes).

        With a questionnaire, the answers (``answers``, or the saved draft when
        left out) are checked against the item's version and saved as its result
        in the same write: a required answer missing, or any other check failing,
        refuses the call with ``ANSWERS_INVALID``. ``drafts`` are the edited text of
        its editable draft parts (left out, the saved ones). In a View-only or
        Hidden queue no correction is applied.
        """
        result = ReviewResult(review_result)
        if result not in (ReviewResult.ACCEPTED, ReviewResult.REROUTED):
            raise ReviewValidationError(
                "BAD_ARGUMENT", "reviewResult must be accepted or rerouted"
            )
        record = self._load(object_key)
        # Access first: a caller who may not work this item learns nothing about its
        # queue's checklist or reasons from the argument checks below.
        self._check_access(caller, record)
        rq = self._rq(record.profile)
        definition = rq.queue(record.queue)
        reason_entry = resolve_reason(
            (definition or rq).reasons_for(result), reason, result=result
        )
        template = list(definition.checklist) if definition else []
        if checklist is not None and len(checklist) != len(template):
            raise ReviewValidationError(
                "BAD_ARGUMENT", "the checklist doesn't match the queue's template"
            )
        # Refused here as the write below refuses it, before anything is read
        # or copied for a caller who cannot complete the item.
        self._check_disposable(caller, record, cycle_id)
        if record.subject == "case":
            return self._complete_case(
                caller,
                record,
                result,
                reason_entry,
                review_note,
                answers=answers,
                drafts=drafts,
                channel=channel,
                checklist=checklist,
                template=template,
            )
        document = self._document(object_key)
        result_txn, result_details = self._result_txn(
            caller,
            record,
            answers=answers,
            channel=channel,
            outcome="complete",
            document=document,
            drafts=drafts,
        )
        if not record.corrections_allowed:
            # Corrections are refused in this queue, so none is applied: a draft
            # saved while the item was in an Edit queue (before a move) is dropped.
            for draft in self.store.list_drafts(object_key, record.cycle_id):
                self.store.delete_draft(object_key, record.cycle_id, draft.section_id)
        decision = self._restart_for(record, document)
        if decision.start == EXTRACTION:
            # Before the write: once the item is FINALIZING the run may start,
            # and extraction writes over the results these are copies of.
            self._keep_base_results(record, document, decision)

        def apply(r: ReviewItemRecord) -> None:
            r.checklist = list(checklist) if checklist is not None else None
            r.checklist_template = template
            r.restart_step = decision.start
            r.restart_sections = list(decision.sections)
            _same_presentation(record, r)
            if result_txn:
                r.result_outcome = "complete"

        return self._finalize(
            caller,
            object_key,
            cycle_id,
            disposition="complete",
            apply=apply,
            result=result,
            reason_entry=reason_entry,
            review_note=review_note,
            details={
                "restart_step": decision.start,
                "restart_sections": list(decision.sections)[
                    :MAX_HISTORY_RESTART_SECTIONS
                ],
                **result_details,
            },
            extra_txn=result_txn,
            document=document,
        )

    # ----------------------------------------- the run after a completed review

    def _configuration(self, record: ReviewItemRecord) -> Any:
        """What ``configuration_of`` returns for the item's profile and revision.

        ``None`` when no resolver was given or it raises.
        """
        if self.configuration_of is None:
            return None
        try:
            return self.configuration_of(record.profile, record.config_revision)
        except Exception:  # noqa: BLE001 — the mode is then unknown, see _mode_of
            logger.warning("event=review_configuration_unresolved", exc_info=True)
            return None

    def _mode_of(
        self, record: ReviewItemRecord, *, resolved: Any = _UNREAD
    ) -> Optional[str]:
        """The processing mode the item's document runs in, or ``None``.

        The mode the item recorded when a run placed it. An item placed by hand
        (Send to review) records none, so its mode is resolved from its profile
        at its revision. It is unknown (``None``) when there is no resolver, the
        resolver raises, or the configuration could not be read: the resolver
        then answers Pipeline mode as a default, which is a guess.

        ``resolved`` is what ``_configuration`` returned, for a caller that has
        already read it.
        """
        if record.processing_mode:
            return record.processing_mode
        if resolved is _UNREAD:
            resolved = self._configuration(record)
        if resolved is None:
            return None
        if getattr(resolved, "config", None) is None:
            logger.warning("event=review_mode_unknown reason=configuration_unreadable")
            return None
        return resolved.mode

    def _restart_for(
        self, record: ReviewItemRecord, document: Any, *, mode: Any = _UNREAD
    ) -> RestartDecision:
        """Where the run after completing this review starts.

        Decided from the document as it now is, against the sections it had when
        it was placed (``run_plan.restart.decide_restart``). With no known mode
        the run starts at applying the review's changes and extracts nothing: a
        guessed Pipeline mode on a BDA document would start it over and lose the
        reviewer's corrections.

        An extraction start whose sections do not fit a run plan names none,
        which means every processed section.

        ``mode`` is what ``_mode_of`` returned, for a caller that has it.
        """
        if mode is _UNREAD:
            mode = self._mode_of(record)
        if mode is None:
            return RestartDecision(start=APPLY_REVIEW_CHANGES)
        decision = decide_restart(
            document,
            kind=RunKind.REVIEW_COMPLETED,
            mode=mode,
            baseline_layout=record.placed_layout or None,
        )
        if decision.start != EXTRACTION:
            return decision
        try:
            encode(
                RunPlan(
                    kind=RunKind.REVIEW_COMPLETED,
                    start=EXTRACTION,
                    sections=list(decision.sections),
                    cycle_id=record.cycle_id,
                )
            )
        except ValueError:
            # Too many sections, or a plan over its size limit (RunPlanError and
            # pydantic's ValidationError are both ValueErrors).
            return RestartDecision(start=EXTRACTION)
        return decision

    def _keep_base_results(
        self, record: ReviewItemRecord, document: Any, decision: RestartDecision
    ) -> None:
        """Copy the result of each drafted section the run extracts again.

        A section the run extracts again gets a new result under the same key.
        Where the reviewer saved a draft for it, the result they started from is
        copied to ``BASE_KEY_FORMAT`` first. A section with no draft, or with no
        result, has nothing to keep. A failed copy raises, and the review is not
        completed: the copy is the same on a second attempt.
        """
        from idp_common.utils import parse_s3_uri

        drafted = {
            draft.section_id
            for draft in self.store.list_drafts(record.doc_key, record.cycle_id)
        }
        if not drafted:
            return
        named = set(decision.sections)
        for section in getattr(document, "sections", None) or []:
            section_id = str(section.section_id)
            uri = getattr(section, "extraction_result_uri", None)
            if (
                getattr(section, "excluded", False)
                or (named and section_id not in named)
                or section_id not in drafted
                or not uri
            ):
                continue
            bucket, key = parse_s3_uri(uri)
            self.s3.copy_object(
                bucket,
                key,
                self.output_bucket,
                BASE_KEY_FORMAT.format(
                    doc=record.doc_key, cycle=record.cycle_id, section=section_id
                ),
            )

    def completion_plan(
        self, caller: CallerContext, object_key: str, cycle_id: str
    ) -> ReviewCompletionPlanView:
        """What finishing the review runs: after Complete, and after Send back.

        Each is the step the run starts at, every step of the run with its state
        and, for a completion that extracts again, the sections and why. The
        completion is decided as ``complete`` decides it, so it is what
        ``complete`` then stores. With no known mode both are listed with the
        steps of Pipeline mode.

        For the holder of the item, and for an Admin on an item that is open or
        claimed. Reads only, except that the review of a document that no longer
        exists is withdrawn, as opening it does.
        """
        record = self._holder_or_admin(caller, object_key, cycle_id)
        self._document_only(object_key, "The completion plan")
        document = self._document(object_key)
        resolved = self._configuration(record)
        config = getattr(resolved, "config", None)
        enabled = step_enabled(config) if config is not None else {}
        # The mode complete() decides with, so this is what it then stores.
        known_mode = self._mode_of(record, resolved=resolved)
        decision = self._restart_for(record, document, mode=known_mode)
        mode = known_mode or PIPELINE
        sent_back = decide_restart(document, kind=RunKind.SENT_BACK, mode=mode)
        return ReviewCompletionPlanView(
            complete=planned_run(
                decision.start,
                mode,
                kind=RunKind.REVIEW_COMPLETED,
                enabled=enabled,
                sections=decision.sections,
                causes=decision.causes,
            ),
            send_back=planned_run(
                sent_back.start, mode, kind=RunKind.SENT_BACK, enabled=enabled
            ),
        )

    def reject(
        self,
        caller: CallerContext,
        object_key: str,
        cycle_id: str,
        reason: str,
        review_note: Optional[str] = None,
        *,
        answers: Any = None,
        channel: Optional[str] = None,
        drafts: Any = None,
    ) -> ReviewItemView:
        """Reject the item: the document ends as ``REJECTED``, as it always has.

        With a questionnaire, the answers given (``answers``, or the saved draft)
        are recorded as the result with ``outcome: "rejected"``, with ``drafts`` as
        ``complete`` takes them; they are checked, but required answers are not
        enforced.
        """
        if not reason or not reason.strip():
            raise ReviewValidationError("REASON_REQUIRED", "choose a reject reason")
        record = self._load(object_key)
        # Access first: a caller who may not work this item learns nothing about its
        # queue's reject reasons from the argument check below.
        self._check_access(caller, record)
        rq = self._rq(record.profile)
        definition = rq.queue(record.queue)
        reason_entry = resolve_reason(
            (definition or rq).reasons_for(ReviewResult.REJECTED),
            reason,
            result=ReviewResult.REJECTED,
        )
        self._check_disposable(caller, record, cycle_id)
        if record.subject == "case":
            self._check_case_open(record)
        result_txn, result_details = self._result_txn(
            caller,
            record,
            answers=answers,
            channel=channel,
            outcome="rejected",
            drafts=drafts,
        )

        def apply(r: ReviewItemRecord) -> None:
            _same_presentation(record, r)
            if result_txn:
                r.result_outcome = "rejected"

        return self._finalize(
            caller,
            object_key,
            cycle_id,
            disposition="rejected",
            apply=apply,
            result=ReviewResult.REJECTED,
            reason_entry=reason_entry,
            review_note=review_note,
            details=result_details,
            extra_txn=result_txn,
        )

    def _safe_registry(
        self, ref: QueueRef, groups: Sequence[str], emails: Sequence[str], now_iso: str
    ) -> None:
        try:
            self.store.put_registry(
                ref, member_groups=groups, member_emails=emails, now_iso=now_iso
            )
        except Exception:  # noqa: BLE001 — the sweeper refreshes the registry
            logger.warning("event=review_registry_put_failed", exc_info=True)

    # ---------------------------------------------------------- supervisor

    def _supervised(
        self, caller: CallerContext, object_key: str, cycle_id: str
    ) -> ReviewItemRecord:
        self._require_admin(caller)
        record = self._load(object_key)
        self._check_cycle(record, cycle_id)
        return record

    def force_release(
        self, caller: CallerContext, object_key: str, cycle_id: str
    ) -> ReviewItemView:
        old = self._supervised(caller, object_key, cycle_id)
        if old.state != CLAIMED:
            raise ReviewConflict("INVALID_STATE", f"the item is {old.state}")
        _, now_ms, now_iso = self._now()
        new = old.model_copy(deep=True)
        former = old.owner_email
        new.state = OPEN
        self._release_fields(new)
        extra = (
            [self.store.counter_txn_item(old.owner_key, -1, now_iso=now_iso)]
            if old.owner_key
            else []
        )
        extra.extend(
            self._history(
                new,
                "force_released",
                caller.email,
                {"former_owner": former},
                now_ms,
                now_iso,
            )
        )
        try:
            self._write(
                old,
                new,
                condition="#st = :claimed",
                values={":claimed": CLAIMED},
                extra_txn=extra,
            )
        except DynamoDBTransactionCanceledError:
            raise ReviewConflict(
                "INVALID_STATE", "the item changed; reload it"
            ) from None
        if former:
            self.notify.claim_released(new, former, "force_release")
        return item_view(new, caller)

    def reassign(
        self, caller: CallerContext, object_key: str, cycle_id: str, assignee_email: str
    ) -> ReviewItemView:
        old = self._supervised(caller, object_key, cycle_id)
        if old.state not in (OPEN, CLAIMED):
            raise ReviewConflict("INVALID_STATE", f"the item is {old.state}")
        email = assignee_email.strip().lower()
        info = self.user_lookup(email) if self.user_lookup else None
        assignee = self._assignee_context(email, info)
        refusal = self._assignment_refusal(assignee, old)
        if refusal is not None:
            raise ReviewValidationError("ASSIGNEE_NOT_ELIGIBLE", refusal)
        if old.state == CLAIMED and old.owner_key == assignee.reviewer_key:
            raise ReviewValidationError(
                "BAD_ARGUMENT", "the user already holds the claim"
            )
        new, former_email = self._set_owner(
            old, assignee, "reassigned", caller.email, {"to": email}
        )
        self.notify.item_reassigned(new, email)
        if former_email:
            self.notify.claim_released(new, former_email, "reassign")
        return item_view(new, caller)

    def _assignee_context(self, email: str, info: Optional[UserInfo]) -> CallerContext:
        """The assignee as their own calls would be: their groups and their scope.

        HITL work is assigned to Annotators only (Admins assign). Reviewers work every
        Production queue and claim their own work; they are never assigned it.
        Raises ``ASSIGNEE_NOT_ELIGIBLE`` for anyone else, and when the assignee's
        scope cannot be read.
        """
        from idp_common.notifications.keys import normalize_recipient_key

        groups = set(info.groups) if info else set()
        if info is None or not info.exists or "Annotator" not in groups:
            raise ReviewValidationError(
                "ASSIGNEE_NOT_ELIGIBLE", "the user isn't an Annotator"
            )
        return CallerContext(
            reviewer_key=normalize_recipient_key(email),
            email=email,
            groups=frozenset(groups),
            is_admin="Admin" in groups,
            allowed_versions=self._assignee_scope(info, groups),
        )

    def _assignment_refusal(
        self, assignee: CallerContext, item: ReviewItemRecord
    ) -> Optional[str]:
        """Why ``item`` cannot be assigned to ``assignee``, or ``None`` when it can.

        The assignee's own calls are held to their configuration-profile scope, so
        work they could never open is not assigned to them, and the queue must list
        them under Eligible Annotators. Membership is judged as an Annotator's alone:
        neither Admin nor Reviewer (who works every Production queue, but claims that
        work and is never assigned it) widens it, so the decision rests on the
        Annotator group, the list and the scope, which is all the Assign dialog's
        candidates carry. The one decision both Assign and that list make.
        """
        if not self._admits(assignee, item.profile):
            return "the Annotator's configuration scope doesn't include this item"
        as_annotator = assignee.model_copy(
            update={"is_admin": False, "groups": assignee.groups - {"Reviewer"}}
        )
        if not self.directory.is_member(as_annotator, item.profile, item.queue):
            return "the Annotator isn't eligible for this queue"
        return None

    def eligible_assignees(
        self,
        caller: CallerContext,
        items: Sequence[tuple[str, str]],
        candidates: Sequence[UserInfo],
    ) -> list[str]:
        """The candidates every one of ``items`` (``(objectKey, cycleId)``) can be
        assigned to, by email: what the Assign dialog offers.

        Admin only. Each candidate is judged as ``reassign`` judges an assignee
        (``_assignee_context``, ``_assignment_refusal``). A scope that cannot be read
        refuses the whole call (``ASSIGNEE_NOT_ELIGIBLE``), as it refuses an
        assignment, rather than leaving that Annotator out of a list that would then
        read as complete. An item that no longer exists or has a newer cycle raises,
        as assigning it would.
        """
        self._require_admin(caller)
        records = [self._supervised(caller, key, cycle) for key, cycle in items]
        eligible: list[str] = []
        for info in candidates:
            if not info.exists or "Annotator" not in info.groups:
                continue
            assignee = self._assignee_context(info.email.strip().lower(), info)
            if all(self._assignment_refusal(assignee, r) is None for r in records):
                eligible.append(assignee.email)
        return sorted(set(eligible))

    def _assignee_scope(self, info: UserInfo, groups: set[str]) -> Optional[list[str]]:
        """The assignee's ``allowedConfigVersions``; ``None`` when unrestricted.

        An Admin is unscoped and is not looked up. A lookup that fails refuses the
        assignment rather than reading as "unrestricted". A service built without
        a ``scope_lookup`` (``create_review_queue_service`` always gives one)
        applies no scope here.
        """
        if "Admin" in groups or self.scope_lookup is None:
            return None
        try:
            return self.scope_lookup(info)
        except Exception as exc:  # noqa: BLE001 — fail closed on any lookup failure
            logger.warning(
                "Refusing review assignment: assignee scope unavailable (%s)",
                type(exc).__name__,
            )
            raise ReviewValidationError(
                "ASSIGNEE_NOT_ELIGIBLE",
                "the Annotator's configuration scope could not be read",
            ) from None

    def take_over(
        self, caller: CallerContext, object_key: str, cycle_id: str
    ) -> ReviewItemView:
        """An Admin takes an item assigned to someone else, to edit and finish it.

        The draft is keyed by item and cycle, so it stays with the item. An open
        item is claimed instead (``claim``); a finished or finalizing one can't
        change hands.
        """
        old = self._supervised(caller, object_key, cycle_id)
        if old.state == OPEN:
            raise ReviewConflict(
                "NOT_ASSIGNED", "the item isn't assigned; claim it instead"
            )
        if old.state != CLAIMED:
            raise ReviewConflict("INVALID_STATE", f"the item is {old.state}")
        if old.owner_key == caller.reviewer_key:
            raise ReviewConflict("ALREADY_YOURS", "the item is already assigned to you")
        new, former_email = self._set_owner(
            old,
            caller,
            "taken_over",
            caller.email,
            {"former_owner": old.owner_email},
        )
        logger.info("event=review_taken_over")
        if former_email:
            self.notify.claim_released(new, former_email, "take_over")
        return item_view(new, caller)

    def _set_owner(
        self,
        old: ReviewItemRecord,
        owner: CallerContext,
        event: str,
        actor: Optional[str],
        details: Mapping[str, Any],
        *,
        retry_cap: bool = True,
    ) -> tuple[ReviewItemRecord, Optional[str]]:
        """Assign ``old`` (OPEN or CLAIMED) to ``owner``; returns the new record
        and the former owner's email (``None`` when it was unassigned).

        Moves both claim counters and writes one history event in the same
        transaction. When the owner's counter is at the cap it is repaired once
        and the write retried, as ``_claim`` does.
        """
        _, now_ms, now_iso = self._now()
        rq = self._rq(old.profile)
        new = old.model_copy(deep=True)
        former_key, former_email = (
            (old.owner_key, old.owner_email) if old.state == CLAIMED else (None, None)
        )
        self._claim_fields(new, owner, rq.lease_minutes, now_ms, now_iso)
        # An assignment never expires; the sweep at the queue's time limit only
        # sends the assignee a reminder.
        definition = rq.queue(old.queue)
        time_limit = definition.time_limit_minutes if definition else 60
        new.sweep_at_ms = now_ms + time_limit * 60_000
        extra = [
            self.store.counter_txn_item(
                owner.reviewer_key,
                1,
                cap=rq.max_claims_per_reviewer,
                now_iso=now_iso,
            )
        ]
        if former_key:
            extra.append(self.store.counter_txn_item(former_key, -1, now_iso=now_iso))
        extra.extend(self._history(new, event, actor, details, now_ms, now_iso))
        try:
            self._write(
                old,
                new,
                condition="#st = :st",
                values={":st": old.state},
                extra_txn=extra,
            )
        except DynamoDBTransactionCanceledError as exc:
            if exc.reason_code(1) == "ConditionalCheckFailed":
                if retry_cap and self.repair_counter(owner.reviewer_key):
                    return self._set_owner(
                        old, owner, event, actor, details, retry_cap=False
                    )
                raise ReviewConflict(
                    "CAP_REACHED", "the reviewer is at their claim cap"
                ) from None
            raise ReviewConflict(
                "INVALID_STATE", "the item changed; reload it"
            ) from None
        return new, former_email

    def move(
        self,
        caller: CallerContext,
        object_key: str,
        cycle_id: str,
        target_queue: str,
        review_note: Optional[str] = None,
    ) -> ReviewItemView:
        old = self._supervised(caller, object_key, cycle_id)
        if old.state not in (OPEN, CLAIMED):
            raise ReviewConflict("INVALID_STATE", f"the item is {old.state}")
        return self._move(caller, old, target_queue, review_note)

    def _move(
        self,
        caller: CallerContext,
        old: ReviewItemRecord,
        target_queue: str,
        review_note: Optional[str],
        *,
        reroute: Optional[ReasonEntry] = None,
    ) -> ReviewItemView:
        """Put the item OPEN in another queue: an Admin's Move, or, with
        ``reroute``, the reroute of a case item by its holder."""
        target = self._rq(old.profile).queue(target_queue)
        if target is None:
            raise ReviewValidationError(
                "UNKNOWN_QUEUE", "the queue isn't defined in the item's profile"
            )
        if target.id.lower() == old.queue.lower():
            raise ReviewValidationError(
                "BAD_ARGUMENT", "the item is already in that queue"
            )
        # Fixed from the target as stored now, not from the cached listing: an
        # Admin's change to its questionnaire must apply to the items moved after.
        target = self.directory.queue_defs.read_current(target.id) or target
        now, now_ms, now_iso = self._now()
        new = old.model_copy(deep=True)
        former_key, former_email = (
            (old.owner_key, old.owner_email) if old.state == CLAIMED else (None, None)
        )
        new.state = OPEN
        self._release_fields(new)
        new.queue = target.id
        new.priority = target.priority
        result = ReviewResult.REROUTED if reroute else ReviewResult.MOVED
        moved = record_result(
            new,
            result,
            by=caller.email,
            at=now_iso,
            queue=old.queue,
            reason=reroute,
            note=review_note,
        )
        new.status_sequence += 1
        extra = (
            [self.store.counter_txn_item(former_key, -1, now_iso=now_iso)]
            if former_key
            else []
        )
        if new.subject == "case":
            # A case item keeps the questions it was asked, and the answers saved.
            new.questionnaire_queue = old.questionnaire_queue or old.queue
        else:
            # The item answers the target queue's questionnaire and shows what that
            # queue shows. Answers saved for the old queue's questions are discarded
            # (keeping them across a move is a later increment).
            for name, value in presentation(target).items():
                setattr(new, name, value)
            extra.append(
                {"Delete": {"Key": keys.answers_key(old.doc_key, old.cycle_id)}}
            )
        extra.extend(
            self._history(
                new,
                "rerouted" if reroute else "moved",
                caller.email,
                {
                    "from": old.queue,
                    "to": target.id,
                    "result": result.value,
                    **({"reason": reroute.key} if reroute else {}),
                    **({"note": review_note} if review_note else {}),
                    "review": _review_details(moved),
                },
                now_ms,
                now_iso,
            )
        )
        condition, values = (
            self._disposition_condition(caller, old, now_ms)
            if reroute
            else ("#st = :st", {":st": old.state})
        )
        try:
            self._write(old, new, condition=condition, values=values, extra_txn=extra)
        except DynamoDBTransactionCanceledError:
            if reroute:
                self._raise_lease_failure(
                    old.doc_key, old.owner_key or caller.reviewer_key
                )
            raise ReviewConflict(
                "INVALID_STATE", "the item changed; reload it"
            ) from None
        self._republish_in_review(new, now)
        groups, emails = self.directory.members(new.profile, new.queue)
        self._safe_registry(new.ref, groups, emails, now_iso)
        if former_email and not reroute:
            self.notify.claim_released(new, former_email, "move")
        return item_view(new, caller)

    # --------------------------------------------------- queue administration

    @staticmethod
    def _definition(
        args: Any, existing: Optional[QueueDefinition] = None
    ) -> QueueDefinition:
        """The definition the arguments describe.

        What is left out takes the default for a new queue. An update keeps the
        stored ``enabled`` and each stored reason list when they are left out; an
        explicit empty list clears the accepted or rerouted reasons (the reject and
        release lists need at least one).
        """
        fields: dict[str, Any] = {
            "id": args.id,
            "name": args.name or "",
            "description": args.description or "",
            "priority": 50 if args.priority is None else args.priority,
            "checklist": args.checklist or [],
            "time_limit_minutes": (
                DEFAULT_TIME_LIMIT_MINUTES
                if args.time_limit_minutes is None
                else args.time_limit_minutes
            ),
            "eligible_annotators": args.eligible_annotators or [],
        }
        for name in (
            "reject_reasons",
            "release_reasons",
            "accepted_reasons",
            "rerouted_reasons",
        ):
            given = getattr(args, name)
            if given is not None:
                fields[name] = [
                    v.model_dump() if hasattr(v, "model_dump") else v for v in given
                ]
            elif existing is not None:
                fields[name] = [
                    v.model_dump() if hasattr(v, "model_dump") else v
                    for v in getattr(existing, name)
                ]
        if args.enabled is not None:
            fields["enabled"] = args.enabled
        elif existing is not None:
            fields["enabled"] = existing.enabled
        # Kept when an update leaves them out, so a client written before these
        # settings existed changes nothing it does not know about.
        for name in ("extracted_data", "document_pages"):
            value = getattr(args, name)
            if value is not None:
                fields[name] = value
            elif existing is not None:
                fields[name] = getattr(existing, name)
        return QueueDefinition.model_validate(fields)

    def _with_questionnaire(
        self,
        definition: QueueDefinition,
        submitted: Any,
        existing: Optional[QueueDefinition],
    ) -> tuple[QueueDefinition, bool]:
        """The definition with its questionnaire, and whether that is a new version.

        Left out (``submitted`` is ``None``), the stored questionnaire is kept. A
        submitted one that differs from the stored version is saved as the next
        version: one more than any version ever saved under the queue's id. The
        first questionnaire of a queue that had a checklist gets its items as
        optional yes/no questions ``check_1``, ``check_2``, …, and from then on the
        queue has no checklist: a checklist sent with a queue that has a
        questionnaire is refused.
        """
        current = existing.questionnaire if existing is not None else None
        if submitted is None:
            if current is None:
                return definition, False
            if definition.checklist:
                raise ReviewValidationError(
                    "BAD_ARGUMENT",
                    "this queue has a questionnaire, which replaces its checklist",
                )
            return (
                definition.model_copy(update={"questionnaire": current}),
                False,
            )
        spec = spec_from_input(submitted)
        if current is None:
            checklist = definition.checklist or (
                existing.checklist if existing is not None else []
            )
            spec = with_checklist(spec, checklist)
            if not spec.questions:
                # Nothing asked and nothing to carry over: no version to save.
                return definition, False
        elif definition.checklist:
            raise ReviewValidationError(
                "BAD_ARGUMENT",
                "this queue has a questionnaire, which replaces its checklist",
            )
        elif spec.same_questions(current):
            return (
                definition.model_copy(
                    update={"questionnaire": current, "checklist": []}
                ),
                False,
            )
        defs = self.directory.queue_defs
        earlier = defs.list_questionnaires(definition.id)
        check_key_stability(spec, [*earlier, *([current] if current else [])])
        version = (
            max(
                defs.latest_questionnaire_version(definition.id),
                current.version if current is not None else 0,
                *(q.version for q in earlier),
            )
            + 1
        )
        questionnaire = Questionnaire(
            id=definition.id, version=version, questions=list(spec.questions)
        )
        return (
            definition.model_copy(
                update={"questionnaire": questionnaire, "checklist": []}
            ),
            True,
        )

    def create_queue(
        self, caller: CallerContext, args: CreateQueueArgs
    ) -> QueueDefinition:
        """Create a queue (Admin). Refused when the id is taken (``QUEUE_EXISTS``)."""
        self._require_admin(caller)
        definition, new_version = self._with_questionnaire(
            self._definition(args), args.questionnaire, None
        )
        return self.directory.queue_defs.put(
            definition,
            create=True,
            # Named only when a version is saved: a queue with no questionnaire is
            # written by exactly the call it always was.
            **({"new_questionnaire": True} if new_version else {}),
        )

    def update_queue(
        self, caller: CallerContext, args: UpdateQueueArgs
    ) -> QueueDefinition:
        """Replace a queue's definition (Admin).

        ``args.version`` is the version the caller read; if the queue has been
        written since, the update is refused with ``QUEUE_CHANGED`` rather than
        undoing that write. A caller that sends no version is checked against the
        version of the consistent read made here: its fields replace whatever that
        read found, and it is refused only if another write lands between that
        read and this one, which protects the fields this merges from the stored
        definition (``enabled`` and the reason lists).
        """
        self._require_admin(caller)
        defs = self.directory.queue_defs
        defs.invalidate()
        queue_id = args.id.strip().lower()
        # A consistent read, so the version taken for a caller that sent none is
        # current; get() as well, which seeds the Default queue if it was never
        # listed.
        existing = defs.read_current(queue_id) or defs.get(queue_id)
        definition, new_version = self._with_questionnaire(
            self._definition(args, existing), args.questionnaire, existing
        )
        expected = args.version
        if expected is None and existing is not None:
            expected = existing.version
        return defs.put(
            definition,
            create=False,
            expected_version=expected,
            **({"new_questionnaire": True} if new_version else {}),
        )

    def list_queues(
        self, caller: CallerContext, args: ListQueuesArgs
    ) -> tuple[list[QueueDefinition], Optional[str]]:
        """One page of the queue definitions, by id, and the next page's token (Admin).

        Read past this process's cache and strongly consistent: the list is what
        an Admin edits a queue from, and the version an update is checked against
        comes from it.
        """
        self._require_admin(caller)
        after = None
        if args.next_token:
            position = keys.decode_cursor(
                args.next_token, operation=OP_LIST_QUEUES, principal=caller.reviewer_key
            )
            after = keys.position_value(
                position, "after", _QUEUE_ID_RE, operation=OP_LIST_QUEUES
            )
        page, last_id = self.directory.queue_defs.list_page(
            clamp_limit(args.limit), after, fresh=True
        )
        token = None
        if last_id is not None:
            token = keys.encode_cursor(
                {"after": last_id},
                operation=OP_LIST_QUEUES,
                principal=caller.reviewer_key,
            )
        return page, token

    def delete_queue(self, caller: CallerContext, queue_id: str) -> int:
        """Admin: delete a queue, moving its items to Default; return how many.

        OPEN and CLAIMED items move with :meth:`move` (unassigned; an assignee is
        told), and HOLDING items are re-pointed at Default before they activate.
        Refused while an item is FINALIZING, because its finalize run still
        reads the queue (``QUEUE_FINALIZING``).

        The definition is deleted first and the items are moved after it, so a
        delete that is refused (``QUEUE_CHANGED``, or a fault) has moved nothing.
        Items in a queue that no longer exists are a state the rest of the service
        already handles — a HOLDING item activates into Default, the overview lists
        the queue's items, and an Admin can move them — and deleting the queue again
        moves whatever a run that failed part-way left behind.
        """
        self._require_admin(caller)
        queue_id = queue_id.strip().lower()
        if queue_id == DEFAULT_QUEUE_ID:
            raise ReviewValidationError(
                "PROTECTED_QUEUE", "the Default queue can't be deleted"
            )
        if self.store.in_flight(queue_id, (FINALIZING,)):
            raise ReviewConflict(
                "QUEUE_FINALIZING",
                "an item in this queue is being finalized; try again in a minute",
            )
        self.directory.queue_defs.delete(queue_id)
        ref = QueueRef(queue=queue_id)
        live: list[ReviewItemRecord] = []
        start: Optional[dict[str, Any]] = None
        while True:
            page, start = self.store.query_queue(
                ref, open_only=False, limit=100, start_key=start
            )
            live.extend(page)
            if not start:
                break
        moved = 0
        for item in live:
            try:
                self.move(caller, item.doc_key, item.cycle_id, DEFAULT_QUEUE_ID)
                moved += 1
            except (ReviewConflict, ReviewItemNotFound, ReviewValidationError) as exc:
                # Changed since the listing (disposed, withdrawn, already moved):
                # it no longer needs moving.
                logger.info("event=review_queue_delete_item_skipped code=%s", exc.code)
        default = self._rq("").queue(DEFAULT_QUEUE_ID)
        _, _, now_iso = self._now()
        for item in self.store.in_flight(queue_id, (HOLDING,)):
            try:
                self.store.transition(
                    item.doc_key,
                    expected_version=item.version,
                    set_={
                        "Queue": DEFAULT_QUEUE_ID,
                        "Priority": default.priority if default else item.priority,
                    },
                    condition="#st = :holding",
                    values={":holding": HOLDING},
                )
                moved += 1
            except DynamoDBTransactionCanceledError:
                # Activated or withdrawn meanwhile: activation re-points it.
                logger.info("event=review_queue_delete_hold_changed")
        logger.info("event=review_queue_deleted moved=%d", moved)
        return moved

    def overview(self, caller: CallerContext) -> ReviewQueuesOverview:
        """Queue health for Admins, including queues no longer in configuration."""
        self._require_admin(caller)
        configured = {
            r.partition: (r, d, rq) for r, d, rq in self.directory.queues_for(caller)
        }
        registry = {str(row.get("SK")): row for row in self.store.list_registry()}
        partitions = list(dict.fromkeys([*configured, *registry]))

        def health(partition: str) -> ReviewQueueHealth:
            client = self.store.thread_client()
            ref = QueueRef.from_partition(partition)
            depth = self.store.count_queue(ref, open_only=False, client=client)
            unclaimed = self.store.count_queue(ref, open_only=True, client=client)
            oldest, _ = self.store.query_queue(
                ref, open_only=False, limit=1, client=client
            )
            loads: dict[str, int] = {}
            in_progress = 0
            start = None
            while True:
                page, start = self.store.query_queue(
                    ref, open_only=False, limit=100, start_key=start, client=client
                )
                for item in page:
                    if item.state == CLAIMED and item.owner_email:
                        loads[item.owner_email] = loads.get(item.owner_email, 0) + 1
                        if item.has_draft:
                            in_progress += 1
                if not start:
                    break
            entry = configured.get(partition)
            if entry:
                _, definition, rq = entry
                summary = ReviewQueueSummary(
                    profile=ref.profile,
                    name=definition.id,
                    display_name=definition.name,
                    description=definition.description or None,
                    priority=definition.priority,
                    is_default_queue=definition.id.lower() == rq.default_queue.lower(),
                    enabled=definition.enabled,
                    claim_cap=rq.max_claims_per_reviewer,
                    checklist=list(definition.checklist),
                    defined_in_config=True,
                )
            else:
                summary = ReviewQueueSummary(
                    profile=ref.profile,
                    name=ref.queue,
                    display_name=display_name(ref.queue),
                    priority=0,
                    defined_in_config=False,
                )
            summary.depth = depth
            summary.unclaimed = unclaimed
            summary.claimed = max(0, depth - unclaimed)
            summary.in_progress = in_progress
            summary.annotators = len(loads)
            summary.oldest_enqueued_at = oldest[0].enqueued_at if oldest else None
            reviewers = [
                ReviewerLoad(email=e, claimed=n) for e, n in sorted(loads.items())
            ]
            return ReviewQueueHealth(summary=summary, reviewers=reviewers)

        with ThreadPoolExecutor(max_workers=8) as pool:
            queues = list(pool.map(health, partitions))
        queues.sort(
            key=lambda h: (
                not h.summary.defined_in_config,
                -h.summary.priority,
                h.summary.profile,
                h.summary.name,
            )
        )
        return ReviewQueuesOverview(queues=queues)

    # -------------------------------------------------------------- system

    def withdraw(
        self,
        doc_key: str,
        reason: str,
        *,
        actor: Optional[str] = None,
        expected_cycle: Optional[str] = None,
        history_event: Optional[str] = None,
        details: Optional[Mapping[str, Any]] = None,
    ) -> bool:
        """Withdraw a live item (abort, reprocess, supersede, missing document).

        Returns False when the document has no live item. The history entry is
        ``withdrawn`` with the reason, unless ``history_event`` names another
        event (a send-back); ``actor`` and ``details`` go into the entry.

        With ``expected_cycle``, a live item of another cycle raises
        ``ReviewConflict`` (``CYCLE_CHANGED``) and nothing is changed: the caller
        acted on a review that has since been replaced.

        A case key returns False and changes nothing: the callers are a document's
        paths (reprocess, abort, delete, routing, the sweeper), and a document never
        has an item under one.
        """
        if keys.is_case_key(doc_key):
            return False
        old = self.store.get_item(doc_key)
        if old is None or old.state not in {s.value for s in LIVE_ITEM_STATES}:
            return False
        if expected_cycle is not None and old.cycle_id != expected_cycle:
            raise ReviewConflict(
                "CYCLE_CHANGED", "the document has a newer review cycle"
            )
        _, now_ms, now_iso = self._now()
        new = old.model_copy(deep=True)
        former_key, former_email = (
            (old.owner_key, old.owner_email) if old.state == CLAIMED else (None, None)
        )
        new.state = WITHDRAWN
        self._release_fields(new)
        new.withdrawn_reason = reason
        new.withdrawn_at = now_iso
        result_details: dict[str, Any] = {}
        if history_event == ReviewResult.SENT_BACK.value:
            sent_back = record_result(
                new,
                ReviewResult.SENT_BACK,
                by=actor,
                at=now_iso,
                queue=old.queue,
                note=(details or {}).get("note") or None,
            )
            result_details["review"] = _review_details(sent_back)
        extra = (
            [self.store.counter_txn_item(former_key, -1, now_iso=now_iso)]
            if former_key
            else []
        )
        extra.extend(
            self._history(
                new,
                history_event or "withdrawn",
                actor,
                {"reason": reason, **dict(details or {}), **result_details},
                now_ms,
                now_iso,
            )
        )
        try:
            self._write(old, new, extra_txn=extra)
        except DynamoDBTransactionCanceledError:
            # Raced with another writer: try once more from a fresh read.
            return self._withdraw_retry(
                doc_key,
                reason,
                actor=actor,
                expected_cycle=expected_cycle,
                history_event=history_event,
                details=details,
            )
        self._clear_outputs(doc_key)
        if reason == "reprocessed" and former_email:
            self.notify.claim_released(new, former_email, "reprocessed")
        logger.info("event=review_withdrawn reason=%s", reason)
        return True

    def _withdraw_retry(self, doc_key: str, reason: str, **options: Any) -> bool:
        current = self.store.get_item(doc_key)
        if current is None or current.state not in {s.value for s in LIVE_ITEM_STATES}:
            return False
        return self.withdraw(doc_key, reason, **options)

    def authorize_send_back(
        self, caller: CallerContext, object_key: str, cycle_id: str
    ) -> ReviewItemRecord:
        """The item a caller may send back to be processed again.

        The holder of the item may, and an Admin may for an item that is open or
        claimed. Anyone else is refused, and so is an item in another state: a
        review that is being finalized or has ended cannot be sent back.

        This only authorises. The caller then asks the reprocess service for the
        run, which withdraws the review. A case item has no document to process,
        so it is refused.
        """
        record = self._holder_or_admin(caller, object_key, cycle_id)
        self._document_only(object_key, "Send back")
        return record

    def _holder_or_admin(
        self, caller: CallerContext, object_key: str, cycle_id: str
    ) -> ReviewItemRecord:
        """The item, for its holder, or for an Admin while it is open or claimed.

        Anyone else is refused (``NOT_LEASE_HOLDER``), and so is an item in
        another state or of another cycle. Changes nothing.
        """
        record = self._load(object_key)
        self._check_access(caller, record)
        self._check_cycle(record, cycle_id)
        if caller.is_admin:
            if record.state not in (OPEN, CLAIMED):
                raise ReviewConflict("INVALID_STATE", f"the item is {record.state}")
            return record
        if record.state != CLAIMED:
            raise ReviewConflict("INVALID_STATE", f"the item is {record.state}")
        if record.owner_key != caller.reviewer_key:
            logger.warning("Rejecting review-queue operation: NOT_LEASE_HOLDER")
            raise ReviewAccessDenied(
                "NOT_LEASE_HOLDER", "you don't hold this item's claim"
            )
        return record

    def _clear_outputs(self, doc_key: str) -> None:
        if self.output_bucket:
            try:
                status_object.delete(self.s3, self.output_bucket, doc_key)
            except Exception:  # noqa: BLE001
                logger.warning("event=review_status_delete_failed", exc_info=True)
        if self.document_service is not None and hasattr(
            self.document_service, "update_review_attributes"
        ):
            try:
                self.document_service.update_review_attributes(
                    doc_key,
                    {},
                    remove_attrs=(
                        *TRACKING_REVIEW_ATTRIBUTES,
                        *REVIEW_OWNER_ATTRIBUTES,
                    ),
                )
            except Exception:  # noqa: BLE001 — a missing tracking row is fine
                logger.warning("event=review_tracking_clear_failed", exc_info=True)

    def purge_document(self, doc_key: str) -> int:
        _, _, now_iso = self._now()
        return self.store.purge_document(doc_key, now_iso=now_iso)

    def repair_counter(self, reviewer_key: str) -> bool:
        now, _, now_iso = self._now()
        actual = self.store.count_owner(reviewer_key)
        idle = iso(now - timedelta(seconds=COUNTER_IDLE_SECONDS))
        return self.store.repair_counter(
            reviewer_key, actual, idle_before_iso=idle, now_iso=now_iso
        )

    # ------------------------------------------------------------ case items

    def live_case_item(self, case_id: str, step_id: str) -> Optional[ReviewItemRecord]:
        """The step's item while it is live (open, claimed or finishing), else ``None``."""
        record = self.store.get_item(keys.case_item_key(case_id, step_id))
        if record is None or record.state not in {s.value for s in LIVE_ITEM_STATES}:
            return None
        return record

    def create_case_item(
        self,
        case: CaseSubject,
        *,
        queue: str,
        questionnaire_version: Optional[int] = None,
        content: Sequence[Mapping[str, Any]] = (),
    ) -> ReviewItemRecord:
        """Put a workflow case's step in ``queue`` for a person to answer (CR-9).

        For the workflows stack, which calls it with its own IAM grant rather than
        through the API. The queue must exist, be on and ask questions. The item
        answers ``questionnaire_version``, which must exist, or else the queue's
        current version, and shows ``content``, its parts (CR-3, ``parts``). It is
        written OPEN with its content and a ``created`` history entry, in one
        transaction. While the step has a live item, a create is refused
        (``LIVE_ITEM``) and a retried call finds that item with
        :meth:`live_case_item`; once the item has ended, a create starts a new cycle.
        """
        parts_json = content_json(content) if content else None
        definitions = self.directory.queue_defs
        definition = definitions.read_current(queue)
        if definition is None or not definition.enabled:
            raise ReviewValidationError(
                "UNKNOWN_QUEUE", "the queue doesn't exist or is off"
            )
        fixed = presentation(definition)
        if questionnaire_version is not None:
            asked = definitions.get_questionnaire(definition.id, questionnaire_version)
            if asked is None or not asked.questions:
                raise ReviewValidationError(
                    "UNKNOWN_QUESTIONNAIRE", "the queue has no such questionnaire"
                )
            fixed["questionnaire_version"] = asked.version
        if not fixed["questionnaire_version"]:
            raise ReviewValidationError("NO_QUESTIONNAIRE", "the queue asks nothing")
        key = keys.case_item_key(case.case_id, case.step_id)
        # The write is refused unless the step has no item or its item has ended.
        old = self.store.get_item(key)
        now, now_ms, now_iso = self._now()
        ttl = calculate_ttl(self.retention_days, now=now)
        record = ReviewItemRecord(
            doc_key=key,
            case=case,
            cycle_id=keys.new_cycle_id(now_ms),
            profile="",
            queue=definition.id,
            state=OPEN,
            version=old.version + 1 if old else 1,
            priority=definition.priority,
            enqueued_at=now_iso,
            enqueued_at_ms=now_ms,
            activated_at=now_iso,
            history_count=1,
            expires_after=ttl,
            history_expires_after=ttl,
            **fixed,
        )
        history = self.store.history_txn_items(
            key,
            record.cycle_id,
            "created",
            None,
            {
                "queue": definition.id,
                "questionnaire_version": fixed["questionnaire_version"],
            },
            ttl,
            now_ms=now_ms,
            now_iso=now_iso,
        )
        try:
            self.store.put_case_item(
                record, replaces=old, history=history, content_json=parts_json
            )
        except DynamoDBTransactionCanceledError:
            raise ReviewConflict(
                "LIVE_ITEM", "the step already has an item in review"
            ) from None
        logger.info("event=review_case_item_created queue=%s", definition.id)
        return record

    def _check_case_open(self, record: ReviewItemRecord) -> None:
        """Refuse a case item's ending once its step has timed out, or when the
        item has lost the case its result is published for."""
        case = record.case
        if case is None:
            raise ReviewConflict("CASE_UNREADABLE", "the item has lost its case")
        if case.timeout_at and self._now()[2] >= case.timeout_at:
            raise ReviewConflict("CASE_TIMED_OUT", "the case's step has timed out")

    def _complete_case(
        self,
        caller: CallerContext,
        record: ReviewItemRecord,
        result: ReviewResult,
        reason_entry: Optional[ReasonEntry],
        review_note: Optional[str],
        *,
        answers: Any,
        drafts: Any,
        channel: Optional[str],
        checklist: Optional[Sequence[bool]],
        template: list[str],
    ) -> ReviewItemView:
        """Submit a case item, or reroute it (CR-11); no document is processed.

        Submit saves its result as a document's item does, then publishes it for
        the workflow (:meth:`finish_case_item`). A reroute moves it to its reason's
        target queue, with its questions, content and saved answers.
        """
        self._check_case_open(record)
        if result is ReviewResult.REROUTED:
            if answers is not None or drafts is not None:
                raise ReviewValidationError(
                    "BAD_ARGUMENT", "a reroute keeps the saved answers; save them first"
                )
            return self._move(
                caller, record, reason_entry.target, review_note, reroute=reason_entry
            )
        result_txn, result_details = self._result_txn(
            caller,
            record,
            answers=answers,
            channel=channel,
            outcome="complete",
            drafts=drafts,
        )

        def apply(r: ReviewItemRecord) -> None:
            r.checklist = list(checklist) if checklist is not None else None
            r.checklist_template = template
            _same_presentation(record, r)
            if result_txn:
                r.result_outcome = "complete"

        return self._finalize(
            caller,
            record.doc_key,
            record.cycle_id,
            disposition="complete",
            apply=apply,
            result=result,
            reason_entry=reason_entry,
            review_note=review_note,
            details=result_details,
            extra_txn=result_txn,
        )

    def finish_case_item(self, record: ReviewItemRecord) -> ReviewItemRecord:
        """Publish a finalizing case item's result for its workflow, then end it.

        A put that fails leaves the item FINALIZING, and the sweeper calls this
        again. Returns the item as it then is.
        """
        try:
            result = self.store.get_result(record.doc_key, record.cycle_id)
            publish_case_result(self.s3, self.output_bucket, record, result)
        except Exception:  # noqa: BLE001 — the sweeper publishes it again
            logger.error("event=review_case_result_publish_failed", exc_info=True)
            _put_metric("ReviewCaseResultPublishFailures")
            return record
        done = record.model_copy(deep=True)
        done.state = (
            QueueItemState.REJECTED.value
            if record.disposition == "rejected"
            else QueueItemState.COMPLETE.value
        )
        done.sweep_at_ms = None
        done.finalized_at = self._now()[2]
        try:
            return self._write(record, done)
        except DynamoDBTransactionCanceledError:
            logger.info("event=review_case_end_skipped reason=state_changed")
            return record

    def expire_case_item(self, key: str, cycle_id: str) -> bool:
        """Withdraw a case item, as ``expired``, when its step times out (CR-13).

        For the workflows stack: the step's ``TimeoutSeconds`` is the item's clock
        and the workflow is the one told, so nothing is published. An open or
        claimed item is withdrawn and its holder's claim freed (True); an item of
        another cycle, one being finished and one that has ended are left (False).
        """
        if not keys.is_case_key(key):
            raise ReviewValidationError("BAD_ARGUMENT", "the key isn't a case item's")
        for _ in range(3):
            old = self.store.get_item(key)
            if (
                old is None
                or old.cycle_id != cycle_id
                or old.state not in (OPEN, CLAIMED)
            ):
                return False
            _, now_ms, now_iso = self._now()
            new = old.model_copy(deep=True)
            new.state = WITHDRAWN
            self._release_fields(new)
            new.withdrawn_reason = "expired"
            new.withdrawn_at = now_iso
            extra = (
                [self.store.counter_txn_item(old.owner_key, -1, now_iso=now_iso)]
                if old.state == CLAIMED and old.owner_key
                else []
            )
            extra.extend(
                self._history(
                    new, "withdrawn", None, {"reason": "expired"}, now_ms, now_iso
                )
            )
            try:
                self._write(old, new, extra_txn=extra)
            except DynamoDBTransactionCanceledError:
                continue  # Another writer won: read the item again.
            logger.info("event=review_case_item_expired")
            return True
        raise ReviewConflict("INVALID_STATE", "the item keeps changing; try again")


# ------------------------------------------------------------------ factory


def create_finalize_sender(document_service: Any = None) -> Optional[FinalizeSender]:
    queue_url = os.environ.get("QUEUE_URL", "")
    if not queue_url:
        return None
    import boto3

    if document_service is None:
        from idp_common.docs_service import create_document_service

        document_service = create_document_service(mode="dynamodb")
    return FinalizeSender(
        boto3.client("sqs"),
        queue_url,
        os.environ.get("WORKING_BUCKET"),
        document_service,
        input_bucket=os.environ.get("INPUT_BUCKET"),
        output_bucket=os.environ.get("OUTPUT_BUCKET"),
    )


def create_resubmitter(document_service: Any = None) -> DocumentResubmitter:
    """A :class:`DocumentResubmitter` from the environment (``QUEUE_URL`` may be
    unset: :meth:`DocumentResubmitter.resubmit` then raises
    :class:`ResubmitNotConfigured`)."""
    import boto3

    if document_service is None:
        from idp_common.docs_service import create_document_service

        document_service = create_document_service(mode="dynamodb")
    return DocumentResubmitter(
        boto3.client("sqs"),
        os.environ.get("QUEUE_URL", ""),
        os.environ.get("WORKING_BUCKET"),
        document_service,
        input_bucket=os.environ.get("INPUT_BUCKET"),
        output_bucket=os.environ.get("OUTPUT_BUCKET"),
    )


def create_review_queue_service(
    configuration_of: Optional[Callable[[str, Optional[int]], Any]] = None,
) -> Optional[ReviewQueueService]:
    """The service from the environment, or ``None`` when no table is configured.

    ``configuration_of`` is passed to the service; only the review queues
    resolver, which completes reviews, gives one.
    """
    store = create_review_store()
    if store is None:
        return None
    from idp_common.docs_service import create_document_service

    from .caller_scope import user_scope_lookup

    documents = create_document_service(mode="dynamodb")
    pool = os.environ.get("USER_POOL_ID", "")
    return ReviewQueueService(
        store,
        QueueDirectory(),
        finalize_sender=create_finalize_sender(documents),
        document_loader=documents.get_document,
        user_lookup=cognito_user_lookup(pool) if pool else None,
        scope_lookup=user_scope_lookup(cache={}),
        output_bucket=os.environ.get("OUTPUT_BUCKET", ""),
        document_service=documents,
        configuration_of=configuration_of,
        tracking_table=_lazy_tracking_table(),
    )


def _lazy_tracking_table() -> Optional[Callable[[], Any]]:
    """``TRACKING_TABLE`` as a zero-argument callable built on first use, or ``None``."""
    name = os.environ.get("TRACKING_TABLE")
    if not name:
        return None
    built: list[Any] = []

    def table() -> Any:
        if not built:
            import boto3

            built.append(boto3.resource("dynamodb").Table(name))
        return built[0]

    return table


def create_case_item_service() -> Optional[ReviewQueueService]:
    """The service the workflows stack writes case items with, or ``None`` when
    ``HITL_TABLE_NAME`` is unset. It wires no document loader, tracking table,
    finalize sender or output bucket: creating and expiring a case item uses none of
    them (ending one publishes its result to the output bucket, which the services
    that finish case items are built with)."""
    store = create_review_store()
    if store is None:
        return None
    return ReviewQueueService(
        store,
        QueueDirectory(store.queue_defs),
        retention_days=int(os.environ.get("DATA_RETENTION_IN_DAYS") or 365),
    )
