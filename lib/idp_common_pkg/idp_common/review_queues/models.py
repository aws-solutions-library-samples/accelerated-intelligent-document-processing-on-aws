# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Internal records of ``idp_common.review_queues``.

``ReviewItemRecord`` mirrors the stored queue item: its fields are the snake_case
form of the DynamoDB attribute names (``LeaseExpiresAtMs`` ↔
``lease_expires_at_ms``). GSI key attributes are not modelled; the store derives
them from the state. API shapes live in :mod:`.api_models`.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Literal, Mapping, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..workflows.ids import CASE_ID_PATTERN, ID_PATTERN
from .keys import is_case_key, queue_partition
from .statuses import ReviewResult, ReviewStatus

#: The top-level key of a section result that holds its review record, written
#: when a completed review is applied (``apply_review``).
REVIEW_KEY = "review"


def _pascal(name: str) -> str:
    return "".join(part[:1].upper() + part[1:] for part in name.split("_"))


def from_dynamo(value: Any) -> Any:
    """``Decimal`` → ``int``/``float``, recursively; sets become sorted lists."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: from_dynamo(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [from_dynamo(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(from_dynamo(v) for v in value)
    return value


def to_dynamo(value: Any) -> Any:
    """``float`` → ``Decimal``, recursively (the resource API rejects floats)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: to_dynamo(v) for k, v in value.items() if v is not None}
    if isinstance(value, (list, tuple)):
        return [to_dynamo(v) for v in value]
    return value


class CallerContext(BaseModel):
    """Who is calling, from verified claims only."""

    model_config = ConfigDict(frozen=True)

    reviewer_key: str
    email: str
    groups: frozenset[str] = frozenset()
    is_admin: bool = False
    #: ``None`` = unscoped; a list = the profiles the caller may see.
    allowed_versions: Optional[list[str]] = None


class QueueRef(BaseModel):
    """A system-wide queue. ``profile`` is the item's profile where one is known;
    it is display context only and never part of the queue's key."""

    model_config = ConfigDict(frozen=True)

    queue: str
    profile: str = ""

    @property
    def partition(self) -> str:
        return queue_partition(self.queue)

    @classmethod
    def from_partition(cls, partition: str) -> "QueueRef":
        prefix, _, queue = partition.partition("#")
        if prefix != "Q" or not queue:
            raise ValueError(f"not a queue partition: {partition!r}")
        return cls(queue=queue)


class ReviewReason(BaseModel):
    kind: Literal[
        "low_confidence",
        "blueprint_confidence",
        "missing_required",
        "extraction_failed",
    ]
    section_id: str
    field: Optional[str] = None
    label: Optional[str] = None
    score: float
    threshold: float


class UserInfo(BaseModel):
    """One user as the user directory reports them.

    ``email`` is the address the lookup was asked for (lowercased by callers that
    use it as a key). ``issued_email`` is the address as the directory stores it,
    letter case included, and ``sub`` the immutable Cognito identifier: the two
    values a configuration-scope lookup must receive (``caller_scope``).
    """

    email: str
    exists: bool
    groups: frozenset[str] = frozenset()
    issued_email: str = ""
    sub: str = ""


class _Record(BaseModel):
    model_config = ConfigDict(
        alias_generator=_pascal, populate_by_name=True, extra="ignore"
    )

    @classmethod
    def from_item(cls, item: Mapping[str, Any]):
        return cls.model_validate(from_dynamo(dict(item)))

    def to_attributes(self) -> dict[str, Any]:
        """Stored attributes (PascalCase), ``None`` omitted, floats as Decimal."""
        return to_dynamo(self.model_dump(by_alias=True, exclude_none=True))


class ManualRequest(_Record):
    """Why and by whom a document was sent to review by hand (Send to review)."""

    reason: str
    note: Optional[str] = None
    requested_by: str
    requested_at: str
    #: The tracking row's ``HITLStatus`` before the send (restored on abandon).
    prior_hitl_status: Optional[str] = None
    #: The tracking row's ``HITLCompleted`` before the send (restored on abandon).
    prior_hitl_completed: Optional[bool] = None


class PolicyFailure(_Record):
    """A policy rule the document failed, as the reviewer is shown it.

    Stored as the map ``{RuleId, Policy, Name, Reason, Pages}``.
    """

    #: ``<policy type>.<rule key>``.
    rule_id: str = ""
    policy: str = ""
    #: The rule's key: the id without its policy type.
    name: str = ""
    #: The explanation policy rule validation stored for the rule, shortened.
    reason: str = ""
    #: The page numbers the explanation cites.
    pages: list[int] = Field(default_factory=list)


class RoutedBy(_Record):
    """The routing rule that placed a document in its queue, and what it read.

    ``inputs``, ``reason`` and ``policy_failures`` are bounded when the record is
    built (``routing_step``), not by a validator, so an item that was stored
    always loads.
    """

    table_id: str = ""
    #: The matched rule; empty when the table's default outcome applied.
    rule_id: str = ""
    rule_label: str = ""
    profile: str = ""
    config_revision: Optional[int] = None
    #: The queue the outcome named, and the queue the document was placed in.
    #: They differ when the named queue is missing or disabled.
    outcome_queue: str = ""
    placed_queue: str = ""
    #: ``""``, ``queue_missing``, ``queue_disabled`` or ``evaluation_error``.
    fallback_reason: str = ""
    #: The input values the decision read, by expression text.
    inputs: dict[str, Any] = Field(default_factory=dict)
    evaluated_at: str = ""
    #: What the reviewer reads: the reason with the document's values filled in.
    #: Empty on an item written before routing rules had a reason.
    reason: str = ""
    #: The reason as the Admin wrote it, placeholders unfilled; empty when the
    #: routing rule has none.
    reason_template: str = ""
    #: ``admin`` (the Admin's text), ``fallback`` (generated), or ``""`` on an
    #: item written before routing rules had a reason.
    reason_source: str = ""
    #: The policy rules the document failed, whichever routing rule placed it:
    #: the first of them, and how many there are in all.
    policy_failures: list[PolicyFailure] = Field(default_factory=list)
    policy_failure_count: int = 0
    #: For an outcome that runs the document again (``run_from``): the step, the
    #: profile it names, and the settings it changes for that run (keys and
    #: values). ``None`` for any other outcome, and for a part the outcome does
    #: not name, so a placement is stored as before.
    start_at: Optional[str] = None
    to_profile: Optional[str] = None
    overrides: Optional[dict[str, Any]] = None
    #: The stage of the table that decided, for a table at a hook point
    #: (``post_ocr`` and the others). ``None`` at the Review Routing step.
    stage: Optional[str] = None


class ReviewResultEntry(_Record):
    """How one review ended: a review result (stored as a PascalCase map).

    Every action that ends a review (and an Admin's Move) records one, in the
    record's ``recorded_results``. Notes may hold personal data: they reach the
    status object, the section record and single-document views only, never
    events, Inbox messages, metrics, logs or S3 metadata.
    """

    #: A :class:`~.statuses.ReviewResult` value.
    review_result: str
    #: The reason's key in the queue's list for that result; ``None`` when the
    #: list was empty (no reason asked) or the result takes none.
    review_reason: Optional[str] = None
    review_reason_label: Optional[str] = None
    #: A reroute's target: another queue or a named external team.
    review_target: Optional[str] = None
    review_note: Optional[str] = Field(default=None, max_length=1000)
    reviewed_by: Optional[str] = None
    reviewed_at: str
    #: The queue the review ended in (for ``moved``, the queue it left).
    review_queue: Optional[str] = None

    @property
    def result(self) -> ReviewResult:
        return ReviewResult(self.review_result)


#: What an item is about: a document's review, or a step of a workflow case.
Subject = Literal["document", "case"]


class CaseDocument(_Record):
    """A document a case item names."""

    object_key: str = Field(min_length=1, max_length=1024)
    label: Optional[str] = Field(default=None, max_length=200)


class CaseSubject(_Record):
    """The workflow case a case item is about, fixed when the item is created.

    Stored as the map ``Case`` on the item. Times are ISO 8601 with an offset, and
    are kept in UTC to the millisecond, so they compare as text.
    """

    #: A case id as the workflows stack makes one, so the item's key is a case key.
    case_id: str = Field(pattern=CASE_ID_PATTERN)
    workflow_id: str
    #: The workflow's name; ``None`` when it has none.
    workflow_name: Optional[str] = Field(default=None, max_length=200)
    workflow_revision: int
    #: The step that created the item, and the seq of its ``task_created`` event.
    step_id: str = Field(pattern=ID_PATTERN)
    #: What the step asks of the person: the step's title, else its task type's.
    step_title: Optional[str] = Field(default=None, max_length=200)
    seq: int
    #: What the workflow knows the item by when its result comes back.
    correlation_id: str = Field(min_length=1, max_length=256)
    #: The case's title, made from its identifiers (``workflows.cases.case_title``)
    #: when a workflow's step creates the item.
    title: str = Field(min_length=1, max_length=200)
    reason: Optional[str] = Field(default=None, max_length=2000)
    due_at: Optional[str] = None
    #: When the step times out: the item takes no ending after it.
    timeout_at: Optional[str] = None
    #: The documents the item names: none, one or several.
    documents: list[CaseDocument] = Field(default_factory=list, max_length=50)
    #: Set when a test case created the item.
    test: bool = False

    @field_validator("due_at", "timeout_at")
    @classmethod
    def _utc(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            raise ValueError("a time needs its offset")
        utc = moment.astimezone(timezone.utc).isoformat(timespec="milliseconds")
        return utc.replace("+00:00", "Z")


class ReviewItemRecord(_Record):
    """The queue item of a document's current review cycle, or of a case's step."""

    # Identity and placement
    #: The document's key, or a case item's ``CASE#<caseId>#<stepId>``.
    doc_key: str
    #: Set on a case item (``subject`` is ``case``).
    case: Optional[CaseSubject] = None
    #: A document's item, when a workflow case's step read the document: the case's
    #: title (``routing.case_title_of``).
    case_title: Optional[str] = Field(default=None, max_length=200)
    cycle_id: str
    profile: str
    config_revision: Optional[int] = None
    queue: str
    state: str
    version: int = 0
    priority: int = 50
    enqueued_at: str
    enqueued_at_ms: int
    holding_at: Optional[str] = None
    activated_at: Optional[str] = None
    # Reasons
    reasons: list[ReviewReason] = Field(default_factory=list)
    reason_count: int = 0
    sections: list[str] = Field(default_factory=list)
    announce_groups: list[str] = Field(default_factory=list)
    announce_emails: list[str] = Field(default_factory=list)
    # Phase 1
    phase1_execution_arn: Optional[str] = None
    phase1_run_id: Optional[str] = None
    machine_manifest_uri: Optional[str] = None
    phase1_metering_json: Optional[str] = None
    # Claim and lease
    owner_key: Optional[str] = None
    owner_email: Optional[str] = None
    claimed_at: Optional[str] = None
    claimed_at_ms: Optional[int] = None
    lease_expires_at_ms: Optional[int] = None
    lease_minutes: Optional[int] = None
    lease_warned_for_ms: Optional[int] = None
    #: When the sweeper next looks at the item (drives ``SweepSK``).
    sweep_at_ms: Optional[int] = None
    # Draft and escalation
    has_draft: bool = False
    draft_updated_at: Optional[str] = None
    draft_updated_by: Optional[str] = None
    escalated: bool = False
    # Disposition
    disposition: Optional[str] = None
    disposed_by: Optional[str] = None
    disposed_at: Optional[str] = None
    checklist: Optional[list[bool]] = None
    checklist_template: Optional[list[str]] = None
    #: Written before review results; read only by review_results.legacy_result.
    complete_note: Optional[str] = None
    #: Written before review results; read only by review_results.legacy_result.
    reject_reason: Optional[str] = None
    #: Written before review results; read only by review_results.legacy_result.
    reject_note: Optional[str] = None
    #: The review results of the document's current processing, oldest first and
    #: the latest last, at most ``review_results.MAX_REVIEW_RESULTS``. Carried
    #: into the next cycle by a reroute, a send-back or a routing hold.
    recorded_results: list[ReviewResultEntry] = Field(default_factory=list)
    # Finalize
    finalize_token: Optional[str] = None
    finalize_execution_name: Optional[str] = None
    finalize_attempt: int = 0
    finalize_requested_at: Optional[str] = None
    finalize_sent_at: Optional[str] = None
    finalize_resend_count: int = 0
    finalize_started_at: Optional[str] = None
    final_run_id: Optional[str] = None
    final_manifest_uri: Optional[str] = None
    finalized_at: Optional[str] = None
    # Manual send and bulk skip
    #: ``"manual"`` for an item created by Send to review (no phase-1 run).
    origin: Optional[Literal["manual"]] = None
    manual_request: Optional[ManualRequest] = None
    #: The bulk Skip All Reviews job that skipped the item, if any.
    skip_job_id: Optional[str] = None
    # Routing
    #: The rule that placed the document; ``None`` on an item written before
    #: routing rules existed.
    routed_by: Optional[RoutedBy] = None
    #: 1 for a first placement; one more for each placement that follows a
    #: completed review of the same document without a new upload in between.
    placement_count: int = 1
    #: The processing mode of the run that placed the document (``pipeline`` or
    #: ``bda``): the mode a send-back of this review runs in, so the steps it can
    #: start at. ``None`` on an item placed by hand (Send to review) or written
    #: before the mode was recorded.
    processing_mode: Optional[str] = None
    #: The usage of the runs before this placement, when it follows a completed
    #: review: the tracker adds it to the baseline at activation.
    carried_metering_json: Optional[str] = None
    #: The document's sections when it was placed: section id to a digest of the
    #: section's pages (``run_plan.restart.layout_of``). A section the reviewer
    #: regrouped is told apart against it when the review is completed. Empty on
    #: an item written before the layout was recorded, and for a document with
    #: more sections than a layout records.
    placed_layout: dict[str, str] = Field(default_factory=dict)
    #: Where the run after this review starts, decided when the review is
    #: completed: ``apply_review_changes`` or ``extraction``. ``None`` until
    #: then, and on an item completed before the start was recorded.
    restart_step: Optional[str] = None
    #: The sections that run extracts again, for an extraction start. Empty means
    #: every processed section.
    restart_sections: list[str] = Field(default_factory=list)
    # Questionnaire and content, fixed when the item is queued (``presentation``)
    #: The version of the queue's questionnaire the item answers; ``None`` when
    #: the queue asked no questions when it was queued, and on an item written
    #: before questionnaires existed or rewritten by a release that predates them.
    questionnaire_version: Optional[int] = None
    #: The queue whose questionnaire that version is, when it is not ``queue``: a
    #: case item keeps its questions when it is moved. ``None`` reads as ``queue``.
    questionnaire_queue: Optional[str] = None
    #: ``edit``, ``view_only`` or ``hidden``; ``None`` reads as ``edit``.
    extracted_data: Optional[str] = None
    #: ``shown`` or ``not_shown``; ``None`` reads as ``shown``.
    document_pages: Optional[str] = None
    #: ``complete`` or ``rejected`` once the item's result is saved
    #: (``RESULT#<cycleId>``); ``None`` when it has none.
    result_outcome: Optional[str] = None
    # Other
    withdrawn_reason: Optional[str] = None
    withdrawn_at: Optional[str] = None
    status_sequence: int = 0
    history_count: int = 0
    history_truncated: bool = False
    expires_after: Optional[int] = None
    #: The tracking row's ``ExpiresAfter`` when the item was placed: the TTL of the
    #: cycle's history entries (``keys.history_ttl``), which must not take a HOLDING
    #: item's provisional TTL. Activation fills it when it is missing.
    history_expires_after: Optional[int] = None

    @property
    def ref(self) -> QueueRef:
        return QueueRef(profile=self.profile, queue=self.queue)

    @property
    def subject(self) -> Subject:
        """``case`` for an item under a case key, else ``document``.

        Read from the key, so an item in a case partition is never taken for a
        document, even one whose ``Case`` map is missing.
        """
        return "case" if is_case_key(self.doc_key) else "document"

    @property
    def extracted_data_mode(self) -> str:
        return self.extracted_data or "edit"

    @property
    def document_pages_mode(self) -> str:
        return self.document_pages or "shown"

    @property
    def corrections_allowed(self) -> bool:
        """Whether the item's extracted data may be corrected and regrouped."""
        return self.extracted_data_mode == "edit"


def presentation(queue: Any) -> dict[str, Any]:
    """What an item of ``queue`` is fixed to when it is queued (or moved there).

    The current questionnaire version when the queue asks questions, and the two
    content settings. Read from a ``QueueDefinition``; anything without those
    attributes reads as a queue with no questionnaire, in Edit mode.
    """
    questionnaire = getattr(queue, "questionnaire", None)
    return {
        "questionnaire_version": (
            questionnaire.version
            if questionnaire is not None and questionnaire.questions
            else None
        ),
        "extracted_data": getattr(queue, "extracted_data", None) or "edit",
        "document_pages": getattr(queue, "document_pages", None) or "shown",
    }


class DraftRecord(_Record):
    doc_key: str = ""
    cycle_id: str = ""
    section_id: str
    s3_key: str = Field(alias="S3Key")
    revision: int
    updated_by: Optional[str] = None
    updated_at: Optional[str] = None
    authors: list[str] = Field(default_factory=list)
    changed_fields: list[str] = Field(default_factory=list)
    changed_fields_truncated: bool = False
    size_bytes: int = 0
    logged_for_claim_ms: Optional[int] = None
    expires_after: Optional[int] = None


class HistoryEntry(_Record):
    at: str
    event: str
    actor: Optional[str] = None
    details: dict[str, Any] = Field(default_factory=dict)


class ReviewDecision(BaseModel):
    """What ProcessResults should do with a document (see :mod:`.routing`)."""

    mode: Literal["legacy", "queues"]
    hold: bool = False
    outcome: Optional[Literal["complete", "rejected"]] = None
    cycle_id: Optional[str] = None
    queue: Optional[str] = None
    reasons: list[ReviewReason] = Field(default_factory=list)
    sections: list[str] = Field(default_factory=list)


class RunRef(BaseModel):
    run_id: str
    manifest_uri: Optional[str] = None


class StatusReason(BaseModel):
    kind: Literal[
        "low_confidence",
        "blueprint_confidence",
        "missing_required",
        "extraction_failed",
    ]
    section_id: str
    field: Optional[str] = None
    label: Optional[str] = None
    score: float
    threshold: float


class StatusTimestamps(BaseModel):
    enqueued_at: str
    disposed_at: Optional[str] = None
    finalized_at: Optional[str] = None
    updated_at: str


class StatusPolicyFailure(BaseModel):
    """A policy rule the document failed, as a consumer sees it."""

    rule_id: str = ""
    policy: str = ""
    name: str = ""
    reason: str = ""
    pages: list[int] = Field(default_factory=list)


class StatusRoutedBy(BaseModel):
    """The routing rule that placed the document, as a consumer sees it."""

    table_id: str = ""
    rule_id: str = ""
    rule_label: str = ""
    placed_queue: str = ""
    fallback_reason: str = ""
    #: What the reviewer reads, and where it came from: ``admin``, ``fallback``,
    #: or ``""`` for a placement made before routing rules had a reason.
    reason: str = ""
    reason_source: str = ""
    #: The first failed policy rules, and how many the document failed in all.
    policy_failures: list[StatusPolicyFailure] = Field(default_factory=list)
    policy_failure_count: int = 0


class StatusReviewResult(BaseModel):
    """One review result, as a consumer sees it (``$defs.reviewResult``)."""

    model_config = ConfigDict(extra="forbid")

    review_result: ReviewResult
    review_reason: Optional[str] = None
    review_reason_label: Optional[str] = None
    review_target: Optional[str] = None
    review_note: Optional[str] = None
    reviewed_by: Optional[str] = None
    reviewed_at: str
    review_queue: Optional[str] = None


class StatusObject(BaseModel):
    """``<docKey>/review/status.json`` (schema ``status_object.schema.json``)."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.2"] = "1.2"
    document_key: str
    status: ReviewStatus
    sequence: int
    cycle_id: str
    profile: str
    queue: str
    run_id: Optional[str] = None
    machine_output: Optional[RunRef] = None
    final_output: Optional[RunRef] = None
    reasons: list[StatusReason] = Field(default_factory=list)
    reason_count: int = 0
    sections_in_review: list[str] = Field(default_factory=list)
    escalated: bool = False
    #: ``None`` for ``in_review`` and ``not_reviewed``.
    disposition: Optional[Literal["complete", "rejected"]] = None
    reviewer: Optional[str] = None
    #: Set only when the latest result is ``rejected``.
    reject_reason: Optional[str] = None
    reject_note: Optional[str] = None
    routed_by: Optional[StatusRoutedBy] = None
    # The latest review result, flat; ``None`` before any review ended.
    review_result: Optional[ReviewResult] = None
    review_reason: Optional[str] = None
    review_reason_label: Optional[str] = None
    review_target: Optional[str] = None
    review_note: Optional[str] = None
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[str] = None
    review_queue: Optional[str] = None
    #: The earlier review results, oldest first (the latest is the flat fields).
    review_results: list[StatusReviewResult] = Field(default_factory=list)
    timestamps: StatusTimestamps
    #: The questionnaire results of the document's current processing, oldest
    #: first, in the shape ``results.build_result`` gives them. Left out entirely
    #: when there are none (``StatusObject.dump``).
    results: Optional[list[dict[str, Any]]] = None

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        """As pydantic dumps it, except that an object with no questionnaire
        results has no ``results`` key at all, whoever dumps it."""
        data = super().model_dump(**kwargs)
        if self.results is None:
            data.pop("results", None)
        return data

    def dump(self) -> dict[str, Any]:
        """The object as written."""
        return self.model_dump(mode="json")


class TrackerReviewContext(BaseModel):
    kind: Literal["hold", "finalize"]
    item: ReviewItemRecord
    token: Optional[str] = None
    outcome: Optional[Literal["complete", "rejected"]] = None


class ReviewReportingInfo(BaseModel):
    cycle_id: str
    review_status: str
    disposition: Optional[str] = None
    profile: str
    queue: str
    reviewer: Optional[str] = None
    reviewed_at: Optional[str] = None
    enqueued_at: Optional[str] = None
    reason_count: int = 0
    top_reason_kind: Optional[str] = None
    reject_reason: Optional[str] = None
    escalated: bool = False
    machine_run_id: Optional[str] = None
    final_run_id: Optional[str] = None
    #: The routing rule's reason as written, placeholders unfilled: reporting is
    #: read across profiles, so it gets no document values. ``None`` when the
    #: routing rule has no reason, or no routing rule placed the document.
    routing_reason: Optional[str] = None


class SweepReport(BaseModel):
    visited: int = 0
    expired: int = 0
    warned: int = 0
    holds_healed: int = 0
    holds_reaped: int = 0
    finalize_resent: int = 0
    finalize_retried: int = 0
    finalize_failed: int = 0
    finalize_healed: int = 0
    withdrawn: int = 0
    backlog: int = 0
    registry_refreshed: int = 0
    #: Items given their ``QueueProfilePK`` by the one-time profile-index pass.
    profile_index_backfilled: int = 0
