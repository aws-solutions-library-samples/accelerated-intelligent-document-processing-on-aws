# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""API shapes for the review-queue operations.

Views mirror the GraphQL types in ``schema.graphql`` (camelCase aliases; dump
with ``model_dump(by_alias=True, mode="json")``). Argument models bound every
input; a validation failure becomes a ``ValueError`` whose message names the
argument but never echoes its value (``summarize_validation_error``).
"""

from __future__ import annotations

import json
from typing import Any, Literal, Optional

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    ValidationInfo,
    field_validator,
)
from pydantic.alias_generators import to_camel

from idp_common import page_tokens
from idp_common.notifications.api_models import summarize_validation_error
from idp_common.review_queues.queue_defs import (
    MAX_REASONS,
    QUEUE_REF_PATTERN,
    REASON_KEY_PATTERN,
)
from idp_common.run_plan.planned import PlannedRun

__all__ = ["summarize_validation_error"]

DEFAULT_LIMIT = 25
MAX_LIMIT = 100
MAX_NOTE = 1000
MAX_DRAFT_BYTES = 2_000_000
MAX_DRAFT_DEPTH = 64
#: The largest ``answers`` or ``drafts`` argument, as text: well above the 16 KB of
#: answers and 64 KB of drafts an item takes, so the size refusal comes from their
#: own checks, which name it.
MAX_ANSWERS_BYTES = 256 * 1024
CYCLE_ID_PATTERN = r"^[0-9a-f]{21}$"


def clamp_limit(limit: Any) -> int:
    if limit is None:
        return DEFAULT_LIMIT
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError("BAD_ARGUMENT: limit must be an integer")
    return max(1, min(MAX_LIMIT, limit))


class _View(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    def dump(self) -> dict[str, Any]:
        return self.model_dump(by_alias=True, mode="json")


class ReviewReasonView(_View):
    kind: str
    section_id: str
    field: Optional[str] = None
    label: Optional[str] = None
    score: float
    threshold: float


class ReviewSendInfoView(_View):
    """Why a document was sent to review by hand (Send to review)."""

    reason: str
    note: Optional[str] = None
    requested_by: str
    requested_at: str


class ReviewPolicyFailureView(_View):
    """A policy rule the document failed, with the explanation stored for it."""

    #: ``<policy type>.<rule key>``.
    rule_id: str = ""
    policy: str = ""
    #: The rule's key: the id without its policy type.
    name: str = ""
    reason: str = ""
    #: The page numbers the explanation cites.
    pages: list[int] = Field(default_factory=list)


class ReviewRoutedByView(_View):
    """The routing rule that placed an item in its queue."""

    table_id: str = ""
    #: Empty when the table's default outcome applied.
    rule_id: str = ""
    rule_label: str = ""
    placed_queue: str = ""
    #: Empty, or why the item is in the Default queue instead of the queue the
    #: rule named: ``queue_missing``, ``queue_disabled``, ``evaluation_error``.
    fallback_reason: str = ""
    #: The input values the decision read, as a JSON object.
    inputs: Optional[str] = None
    #: What the reviewer reads: the routing rule's reason with the document's
    #: values. ``None`` on an item placed before routing rules had a reason.
    reason: Optional[str] = None
    #: ``admin`` (the routing rule's own reason) or ``fallback`` (generated).
    reason_source: Optional[str] = None
    #: The first policy rules the document failed, whichever routing rule
    #: placed it, and how many it failed in all.
    policy_failures: list[ReviewPolicyFailureView] = Field(default_factory=list)
    policy_failure_count: int = 0


class RoutingTestResult(_View):
    """What a routing table decides for a document (``testRoutingTable``).

    The result of an evaluation that places nothing.
    """

    #: ``hold`` when the outcome is a queue, ``continue`` when it is no review,
    #: ``rerun`` when it runs the document again under another profile.
    decision: str
    #: The rule that matched; ``None`` when the table's default outcome applied.
    matched_rule_id: Optional[str] = None
    rule_label: Optional[str] = None
    #: ``queue``, ``no_review`` or ``run_from``.
    outcome_kind: str
    #: For a ``run_from`` outcome: the step and the profile the document would
    #: run again from and under, and the settings it would change.
    start_at: Optional[str] = None
    profile: Optional[str] = None
    overrides: Optional[dict[str, Any]] = None
    #: The queue the outcome names.
    outcome_queue: Optional[str] = None
    #: The queue a run would place the document in: the outcome's queue, or the
    #: Default queue when that one is missing or disabled.
    placed_queue: Optional[str] = None
    #: Empty, or why the placed queue is the Default queue: ``queue_missing``,
    #: ``queue_disabled``, ``evaluation_error``.
    fallback_reason: str = ""
    #: The input values the decision read, as a JSON object.
    inputs: Optional[str] = None
    #: References that could not be resolved for this document: a class the
    #: configuration does not have, a section result that could not be read.
    stale_references: list[str] = Field(default_factory=list)
    #: What the reviewer would read: the routing rule's reason with this
    #: document's values. ``None`` when the outcome is no review.
    reason: Optional[str] = None
    #: ``admin`` (the routing rule's own reason) or ``fallback`` (generated,
    #: because the routing rule has none or it could not be rendered).
    reason_source: Optional[str] = None


class ReviewReasonEntryView(_View):
    """One entry of a queue's reason list (accepted or rerouted reasons)."""

    key: str
    label: str
    target: Optional[str] = None


class ReviewResultView(_View):
    """How one review ended (``ReviewResultEntry``)."""

    review_result: str
    review_reason: Optional[str] = None
    review_reason_label: Optional[str] = None
    review_target: Optional[str] = None
    review_note: Optional[str] = None
    reviewed_by: Optional[str] = None
    reviewed_at: str
    review_queue: Optional[str] = None
    #: The queue's name as people see it (a readable form of the id when the
    #: queue is no longer defined). In views only, not in the status object.
    review_queue_name: Optional[str] = None


class ReviewCaseDocumentView(_View):
    """A document a case item names."""

    object_key: str
    label: Optional[str] = None


class ReviewCaseView(_View):
    """The workflow case a case item is about (``CaseSubject``)."""

    case_id: str
    workflow_id: str
    workflow_name: Optional[str] = None
    workflow_revision: int
    step_id: str
    step_title: Optional[str] = None
    #: The seq of the step's ``task_created`` event.
    seq: int
    correlation_id: str
    #: The case's title, as the item's creator gave it.
    title: str
    reason: Optional[str] = None
    due_at: Optional[str] = None
    timeout_at: Optional[str] = None
    documents: list[ReviewCaseDocumentView] = Field(default_factory=list)
    #: Set when a test case created the item.
    test: bool = False


class ReviewItemView(_View):
    #: A document's key, or a case item's ``CASE#<caseId>#<stepId>``.
    object_key: str
    #: ``document``, or ``case`` for a case item.
    subject: str = "document"
    #: The workflow case a case item is about; ``None`` for a document's item.
    case: Optional[ReviewCaseView] = None
    #: A document's item, when a workflow case's step read the document: the case's title.
    case_title: Optional[str] = None
    cycle_id: str
    profile: str
    queue: str
    #: The queue's name; ``None`` when its definition is gone or was not read.
    queue_name: Optional[str] = None
    priority: int
    state: str
    review_status: str
    enqueued_at: str
    reasons: list[ReviewReasonView] = Field(default_factory=list)
    reason_count: int = 0
    sections: list[str] = Field(default_factory=list)
    owner_email: Optional[str] = None
    claimed_at: Optional[str] = None
    lease_expires_at: Optional[str] = None
    is_mine: bool = False
    has_draft: bool = False
    draft_updated_at: Optional[str] = None
    draft_updated_by: Optional[str] = None
    escalated: bool = False
    #: The latest review result, without its note (listings carry no notes).
    review_result: Optional[str] = None
    review_reason: Optional[str] = None
    review_reason_label: Optional[str] = None
    review_target: Optional[str] = None
    version: int = 0
    sent_to_review: Optional[ReviewSendInfoView] = None
    #: ``None`` for an item placed before routing rules existed, or by hand.
    routed_by: Optional[ReviewRoutedByView] = None
    #: ``pipeline`` or ``bda``: the mode of the run that placed the document, so
    #: the steps a send-back can start at. ``None`` when it was not recorded.
    processing_mode: Optional[str] = None


class ReviewItemPage(_View):
    items: list[ReviewItemView] = Field(default_factory=list)
    next_token: Optional[str] = None


class ReviewQueueSummary(_View):
    profile: str
    #: The queue id: what items, links and the queue arguments use.
    name: str
    #: What people see ("Loan Review" for the queue id "loan_review").
    display_name: str = ""
    description: Optional[str] = None
    priority: int
    depth: int = 0
    unclaimed: int = 0
    claimed: int = 0
    claimed_by_me: int = 0
    #: Assigned items whose Annotator has saved work (a draft); the rest of
    #: ``claimed`` is assigned but not started.
    in_progress: int = 0
    #: Distinct Annotators holding the queue's assigned items.
    annotators: int = 0
    oldest_enqueued_at: Optional[str] = None
    is_default_queue: bool = False
    #: When off, no documents are added to the queue.
    enabled: Optional[bool] = None
    claim_cap: int = 10
    checklist: list[str] = Field(default_factory=list)
    defined_in_config: bool = True


class MyReviewQueues(_View):
    queues: list[ReviewQueueSummary] = Field(default_factory=list)
    my_claim_count: int = 0
    items: ReviewItemPage = Field(default_factory=ReviewItemPage)
    #: Whether the Default queue exists and is enabled (Send to review needs it).
    default_queue_enabled: bool = False
    #: The bulk Skip All Reviews inline limit in force.
    bulk_skip_sync_limit: int = 50
    #: Review Routing (``hitl.enabled``) of the active profile: with it off, no
    #: document is held, whatever the routing rules say. ``None`` when the
    #: profile could not be read.
    review_routing_enabled: Optional[bool] = None


class ReviewSectionDetail(_View):
    section_id: str
    document_class: Optional[str] = None
    result_uri: Optional[str] = None
    draft_uri: Optional[str] = None
    draft_revision: Optional[int] = None
    draft_updated_by: Optional[str] = None
    draft_updated_at: Optional[str] = None
    page_ids: list[str] = Field(default_factory=list)
    reasons: list[ReviewReasonView] = Field(default_factory=list)


class ReviewHistoryEntryView(_View):
    at: str
    event: str
    actor: Optional[str] = None
    details: Optional[str] = None  # AWSJSON


class ReviewItemDetail(_View):
    item: ReviewItemView
    #: The item's queue as people see it: its name, or a readable form of its id
    #: when the queue is no longer defined.
    queue_name: Optional[str] = None
    sections: list[ReviewSectionDetail] = Field(default_factory=list)
    checklist: list[str] = Field(default_factory=list)
    reject_reasons: list[str] = Field(default_factory=list)
    release_reasons: list[str] = Field(default_factory=list)
    accepted_reasons: list[ReviewReasonEntryView] = Field(default_factory=list)
    rerouted_reasons: list[ReviewReasonEntryView] = Field(default_factory=list)
    #: The latest review result of the document's current processing, note
    #: included; ``None`` before any review ended.
    review_result: Optional[ReviewResultView] = None
    #: The earlier review results, oldest first.
    review_results: list[ReviewResultView] = Field(default_factory=list)
    claim_cap: int = 10
    my_claim_count: int = 0
    history: list[ReviewHistoryEntryView] = Field(default_factory=list)
    machine_output_manifest_uri: Optional[str] = None
    can_claim: bool = False
    claim_blocked_reason: Optional[str] = None
    #: The questionnaire version the item answers (AWSJSON), or ``None``.
    questionnaire: Optional[str] = None
    #: What the item shows: ``edit``, ``view_only`` or ``hidden``, and ``shown``
    #: or ``not_shown``. Display settings, not access control.
    extracted_data: str = "edit"
    document_pages: str = "shown"
    #: The answers saved as a draft (AWSJSON), and their revision.
    answers: Optional[str] = None
    answers_revision: Optional[int] = None
    answers_updated_at: Optional[str] = None
    answers_updated_by: Optional[str] = None
    #: The item's submitted result (AWSJSON), once it has one.
    result: Optional[str] = None
    #: The results of earlier items of the document's current processing, oldest
    #: first, each with the notes left on that item (AWSJSON list of
    #: ``{result, notes}``), or ``None`` when there are none.
    earlier_results: Optional[str] = None
    #: The content parts the item shows, in order (AWSJSON list of ``{type,
    #: data}``, ``parts``), or ``None`` when it has none.
    content: Optional[str] = None
    #: The edited text of its editable draft parts saved with the answers, by
    #: name (AWSJSON), or ``None`` when there is none.
    drafts: Optional[str] = None


class ReviewAnswersDraftView(_View):
    revision: int
    updated_at: str
    lease_expires_at: Optional[str] = None
    #: The answers as saved (AWSJSON): checked, with hidden questions cleared.
    answers: str
    #: The drafts as saved (AWSJSON), by draft name.
    drafts: str


class ClaimNextResult(_View):
    item: Optional[ReviewItemView] = None
    reason: Optional[str] = None


class ReviewDraftView(_View):
    section_id: str
    revision: int
    draft_uri: str
    updated_at: str
    lease_expires_at: Optional[str] = None
    changed_field_count: int = 0


class ReviewCompletionPlanView(_View):
    """What finishing a review runs, for each of the two ways to finish it."""

    #: The run that follows Complete.
    complete: PlannedRun
    #: The run that follows Send back.
    send_back: PlannedRun


class ReviewerLoad(_View):
    email: str
    claimed: int


class ReviewQueueHealth(_View):
    summary: ReviewQueueSummary
    reviewers: list[ReviewerLoad] = Field(default_factory=list)


class ReviewQueuesOverview(_View):
    queues: list[ReviewQueueHealth] = Field(default_factory=list)


# ------------------------------------------------------------------ arguments


class _Args(BaseModel):
    model_config = ConfigDict(
        extra="forbid", populate_by_name=True, alias_generator=to_camel
    )


class NoArgs(_Args):
    """An operation that takes no arguments (any argument is refused)."""


class ItemCycleArgs(_Args):
    object_key: str = Field(min_length=1, max_length=1024)
    cycle_id: str = Field(pattern=CYCLE_ID_PATTERN)


ItemArgs = ItemCycleArgs

#: The most items one Assign dialog asks about (``listAnnotators(items:)``).
MAX_ASSIGN_ITEMS = 100


class ListAnnotatorsArgs(_Args):
    """``listAnnotators``: every Annotator, or with ``items`` only those every one of
    those items can be assigned to (the Assign dialog)."""

    items: Optional[list[ItemCycleArgs]] = Field(
        default=None, min_length=1, max_length=MAX_ASSIGN_ITEMS
    )


class ItemKeyArgs(_Args):
    object_key: str = Field(min_length=1, max_length=1024)


class ClaimNextArgs(_Args):
    # Queues are system-wide, so a queue is named by queueName alone. queueProfile
    # is still accepted, and ignored, for callers written when queues belonged to a
    # configuration profile.
    queue_profile: Optional[str] = Field(default=None, min_length=1, max_length=256)
    queue_name: Optional[str] = Field(default=None, pattern=QUEUE_REF_PATTERN)


class ListQueueItemsArgs(ClaimNextArgs):
    claimable: bool = False
    limit: Optional[int] = None
    next_token: Optional[str] = Field(
        default=None, max_length=page_tokens.MAX_TOKEN_LENGTH
    )


class ListMyWorkArgs(_Args):
    limit: Optional[int] = None
    next_token: Optional[str] = Field(
        default=None, max_length=page_tokens.MAX_TOKEN_LENGTH
    )


class MyQueuesArgs(_Args):
    item_limit: Optional[int] = None


class SaveDraftArgs(ItemArgs):
    section_id: str = Field(min_length=1, max_length=64)
    data: Any
    base_revision: Optional[int] = Field(default=None, ge=0)

    @field_validator("data", mode="before")
    @classmethod
    def parse_json(cls, v: Any) -> Any:
        if isinstance(v, str):
            if len(v.encode("utf-8")) > MAX_DRAFT_BYTES * 2:
                raise ValueError("draft data is too large")
            try:
                return json.loads(v)
            except json.JSONDecodeError as exc:
                raise ValueError("data must be JSON") from exc
        return v


def _parse_answers(v: Any, info: ValidationInfo) -> Any:
    """``answers`` or ``drafts`` as an object: AWSJSON arrives as its text."""
    if isinstance(v, str):
        if len(v.encode("utf-8")) > MAX_ANSWERS_BYTES:
            raise ValueError(f"{info.field_name} are too large")
        try:
            return json.loads(v)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{info.field_name} must be JSON") from exc
    return v


class _AnswerArgs(ItemArgs):
    #: The questionnaire answers by key (AWSJSON); left out, the saved draft.
    answers: Optional[Any] = None
    #: The edited text of the item's editable draft parts, by name (AWSJSON); left
    #: out, the saved ones.
    drafts: Optional[Any] = None
    #: The channel the client declares: ``web_ui`` or ``api`` (the default).
    channel: Optional[Literal["web_ui", "api"]] = None

    _parse = field_validator("answers", "drafts", mode="before")(_parse_answers)


class CompleteArgs(_AnswerArgs):
    checklist: Optional[list[bool]] = Field(default=None, max_length=20)
    #: ``rerouted`` completes with a reroute reason: routing decides the queue.
    review_result: Literal["accepted", "rerouted"] = "accepted"
    #: A key of the queue's accepted or rerouted list.
    reason: Optional[str] = Field(default=None, max_length=200)
    review_note: Optional[str] = Field(default=None, max_length=MAX_NOTE)


class SaveAnswersArgs(ItemArgs):
    answers: Any
    base_revision: Optional[int] = Field(default=None, ge=0)
    #: Left out, the saved drafts are kept.
    drafts: Optional[Any] = None

    _parse = field_validator("answers", "drafts", mode="before")(_parse_answers)


class QuestionnaireVersionArgs(_Args):
    queue_id: str = Field(pattern=QUEUE_REF_PATTERN)
    version: StrictInt = Field(ge=1)


class ReleaseArgs(ItemArgs):
    reason: str = Field(min_length=1, max_length=200)
    review_note: Optional[str] = Field(default=None, max_length=MAX_NOTE)


class RejectArgs(_AnswerArgs):
    reason: str = Field(min_length=1, max_length=200)
    review_note: Optional[str] = Field(default=None, max_length=MAX_NOTE)


class SkipReviewArgs(ItemArgs):
    """An Admin's Skip review: one of the Skip All Reviews reasons."""

    reason: str = Field(min_length=1, max_length=200)
    review_note: Optional[str] = Field(default=None, max_length=MAX_NOTE)


class ReassignArgs(ItemArgs):
    assignee_email: str = Field(
        min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+$"
    )


class MoveArgs(ItemArgs):
    target_queue: str = Field(pattern=QUEUE_REF_PATTERN)
    review_note: Optional[str] = Field(default=None, max_length=MAX_NOTE)


class SendBackArgs(ItemArgs):
    """Send a document in review back to be processed again.

    The call names no step: where the run starts is the reprocess service's
    decision.
    """

    review_note: Optional[str] = Field(default=None, max_length=MAX_NOTE)


class TestRoutingArgs(ItemKeyArgs):
    """Evaluate a routing table against a document, placing nothing."""

    # Not a test class: the name is the operation's (``testRoutingTable``).
    __test__ = False

    #: A routing section to try in place of the configuration's own: a JSON
    #: object, or its text. Left out, the configuration is tested as it is.
    routing: Optional[Any] = None


class ReasonEntryArgs(_Args):
    """One accepted or rerouted reason (``ReviewReasonEntryInput``)."""

    key: str = Field(pattern=REASON_KEY_PATTERN)
    label: str = Field(min_length=1, max_length=200)
    target: Optional[str] = Field(default=None, min_length=1, max_length=200)


class _QueueDefinitionArgs(_Args):
    """A queue definition as the API takes it (``ReviewQueueDefinitionInput``).

    Every field but ``id`` may be left out. The service fills what is missing:
    with the defaults for a new queue, and for an update with the stored
    ``enabled`` and the stored reason lists.
    """

    id: str = Field(min_length=1, max_length=64)
    name: Optional[str] = Field(default=None, max_length=80)
    description: Optional[str] = Field(default=None, max_length=300)
    priority: Optional[int] = None
    checklist: Optional[list[str]] = None
    reject_reasons: Optional[list[str]] = None
    release_reasons: Optional[list[str]] = None
    accepted_reasons: Optional[list[ReasonEntryArgs]] = Field(
        default=None, max_length=MAX_REASONS
    )
    rerouted_reasons: Optional[list[ReasonEntryArgs]] = Field(
        default=None, max_length=MAX_REASONS
    )
    time_limit_minutes: Optional[int] = None
    eligible_annotators: Optional[list[str]] = None
    enabled: Optional[bool] = None
    #: The questionnaire (AWSJSON: an object with ``questions``). Left out, an
    #: update keeps the stored one; a change saves a new version.
    questionnaire: Optional[Any] = None
    #: ``edit``, ``view_only`` or ``hidden``; an update keeps the stored value
    #: when left out.
    extracted_data: Optional[Literal["edit", "view_only", "hidden"]] = None
    #: ``shown`` or ``not_shown``; an update keeps the stored value when left out.
    document_pages: Optional[Literal["shown", "not_shown"]] = None
    #: The version an update was built from. A create ignores it.
    version: Optional[StrictInt] = Field(default=None, ge=0)

    @field_validator("questionnaire", mode="before")
    @classmethod
    def bound_questionnaire(cls, v: Any) -> Any:
        """The argument is bounded before it is read; the service checks the rest."""
        if v is None:
            return v
        text = v if isinstance(v, str) else json.dumps(v, default=str)
        if len(text.encode("utf-8")) > MAX_ANSWERS_BYTES:
            raise ValueError("questionnaire is too large")
        return v

    #: Sent by clients written when a queue had a threshold of its own. Accepted
    #: and ignored: queues have none.
    confidence_threshold: Optional[Any] = None


class CreateQueueArgs(_QueueDefinitionArgs):
    """``createReviewQueue``'s input."""


class UpdateQueueArgs(_QueueDefinitionArgs):
    """``updateReviewQueue``'s input."""


class ListQueuesArgs(_Args):
    limit: Optional[int] = None
    next_token: Optional[str] = Field(
        default=None, max_length=page_tokens.MAX_TOKEN_LENGTH
    )


def draft_depth(value: Any, depth: int = 0) -> int:
    if depth > MAX_DRAFT_DEPTH:
        return depth
    if isinstance(value, dict):
        return max([draft_depth(v, depth + 1) for v in value.values()] or [depth + 1])
    if isinstance(value, list):
        return max([draft_depth(v, depth + 1) for v in value] or [depth + 1])
    return depth
