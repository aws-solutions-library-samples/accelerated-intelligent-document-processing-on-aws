# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Simplified document data model for IDP processing.

This module defines the Document class that represents the state of a document
as it moves through the processing pipeline.
"""

import json
import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, ClassVar, Dict, List, Optional, Tuple

from idp_common.aws_retry import S3_RETRY_CONFIG

logger = logging.getLogger(__name__)

#: The fields that say WHICH document a run is processing, beside ``id`` (which
#: the compressed wrapper carries as ``document_id``): where its input is read
#: from, where its outputs go, the execution its tracking row names, and the test
#: set and submission source that decide which document list the row appears in.
#: A step may change a document's content but never these, so
#: :meth:`Document.compress` puts them on the wrapper and
#: :meth:`Document.decompress` refuses a stored body that disagrees with it. The
#: pipeline-hooks dispatcher, which deliberately does not import this package,
#: holds the same tuple, and a test asserts the two stay equal.
DOCUMENT_IDENTITY_FIELDS: Tuple[str, ...] = (
    "input_bucket",
    "input_key",
    "output_bucket",
    "workflow_execution_arn",
    "test_set_id",
    "submission_source",
)


def _identity_value(value: Any) -> Optional[str]:
    """An identity value for comparison: unset (None or empty) is one value."""
    if value is None or value == "":
        return None
    return str(value)


def coerce_revision(value: Any) -> Optional[int]:
    """
    Normalize a configuration revision number from any transport.

    The same value arrives as a str (S3 object metadata), a Decimal (DynamoDB), or
    an int (JSON), and an unparseable value must degrade to None — "no pinned
    revision, use the profile's current configuration" — rather than raising in the
    middle of a document's plumbing.
    """
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def coerce_config_overrides(value: Any) -> Optional[Dict[str, Any]]:
    """A run's overrides as they arrive: a dict, or ``None`` when they are absent.

    ``{}`` stays ``{}`` (the run has none), so a write still removes them from the
    tracking row. Numbers read from DynamoDB arrive as ``Decimal`` and are read
    back as ints and floats.
    """
    if value is None or not isinstance(value, dict):
        return None
    from decimal import Decimal

    def native(item: Any) -> Any:
        if isinstance(item, Decimal):
            return int(item) if item == item.to_integral_value() else float(item)
        return item

    return {str(key): native(item) for key, item in value.items()}


def _optional_int(value: Any) -> Optional[int]:
    """``value`` as an int, or None when it is absent or not a number.

    The normalisation of :func:`coerce_revision`, for a count that arrives as a
    Decimal (DynamoDB), a str or an int (JSON).
    """
    return coerce_revision(value)


class Status(Enum):
    """Document processing status."""

    PENDING_UPLOAD = "PENDING_UPLOAD"  # Pre-s3 upload state only applicable for documents uploaded via /Jobs API
    IN_PROGRESS = "IN_PROGRESS"  # Batch job file is being processed
    MALWARE_SCANNING = "MALWARE_SCANNING"  # Uploaded, held at the ingest gate
    # until GuardDuty Malware Protection reports a verdict. Only reachable when
    # the MalwareScanning stack parameter is not DISABLED; no workflow has
    # started, so there is no execution to abort and nothing to edit.
    QUEUED = "QUEUED"  # Initial state when document is added to queue
    RUNNING = "RUNNING"  # Step function workflow has started
    PREPROCESSING = "PREPROCESSING"  # Preprocessing hook (e.g. PII redaction)
    OCR = "OCR"  # OCR processing
    CLASSIFYING = "CLASSIFYING"  # Document classification
    EXTRACTING = "EXTRACTING"  # Information extraction
    ASSESSING = "ASSESSING"  # Document assessment
    POSTPROCESSING = "POSTPROCESSING"  # Document summarization
    HITL_IN_PROGRESS = "HITL_IN_PROGRESS"  # Human-in-the-loop review in progress
    SUMMARIZING = "SUMMARIZING"  # Document summarization
    RULE_VALIDATION_POLICY_CLASSIFICATION = "RULE_VALIDATION_POLICY_CLASSIFICATION"  # Policy classification for rule validation
    RULE_VALIDATION = "RULE_VALIDATION"  # Rule validation processing
    RULE_VALIDATION_ORCHESTRATOR = "RULE_VALIDATION_ORCHESTRATOR"  # Rule validation orchestration and consolidation
    EVALUATING = "EVALUATING"  # Document evaluation
    COMPLETED = "COMPLETED"  # All processing completed
    FAILED = "FAILED"  # Processing failedy
    ABORTED = "ABORTED"  # User cancelled workflow
    REDACTED_SUPERSEDED = "REDACTED_SUPERSEDED"  # A preprocessing hook (e.g. PII
    # anonymization) produced a redacted copy that is processed as a separate
    # document; this original was intentionally not processed further.
    REJECTED = (
        "REJECTED"  # Human reviewer rejected the document (terminal, not success)
    )
    QUARANTINED = "QUARANTINED"  # GuardDuty Malware Protection reported
    # THREATS_FOUND. Terminal: the document was never admitted to the pipeline,
    # so it has no pages, no sections and no workflow execution. The threat name
    # and the rest of the verdict live on the document's malware_scan_* fields,
    # because ProcessingIssue is a Section field and this document has none.
    MALWARE_SCAN_FAILED = "MALWARE_SCAN_FAILED"  # GuardDuty could not produce a
    # verdict (SKIPPED or FAILED — password-protected file, size/archive quota,
    # SSE-C, access denied, internal error) and the configured policy is to fail
    # closed. Deliberately distinct from QUARANTINED: "we found malware" and "we
    # could not look" call for different operator actions.


#: Jobs API statuses that share the enum but are never a document's
#: ``ObjectStatus``: ``PENDING_UPLOAD`` is a job's status before its files arrive and
#: ``IN_PROGRESS`` a file's status inside a ``job#`` record, which has no
#: ``ObjectStatus`` at all.
JOB_LEVEL_STATUSES = frozenset({Status.PENDING_UPLOAD, Status.IN_PROGRESS})

#: Every status a document tracking record can carry, in enum order. Each writer
#: stores ``document.status.value`` in ``ObjectStatus``, so this is derived from the
#: enum rather than listed: a hand-written list offered ``PROCESSING``, which no
#: record ever carries, and none of the step statuses an in-progress document has.
#: The CLI's status options and the SDK's ``status_filter`` both validate against it.
DOCUMENT_STATUS_VALUES = tuple(
    status.value for status in Status if status not in JOB_LEVEL_STATUSES
)


#: Statuses a workflow can end on with SUCCEEDED while the document is not
#: COMPLETED. The state machine puts them on ``$.document.status`` in Pass
#: states before ``WorkflowComplete`` and the tracker preserves them. ``QUEUED``
#: ends a run a routing rule's ``run_from`` action replaces with another one.
_SUCCEEDED_WRAPPER_STATUSES = frozenset(
    {"REDACTED_SUPERSEDED", "HITL_IN_PROGRESS", "REJECTED", "QUEUED"}
)


def terminal_document_status(
    workflow_status: str, wrapper_status: Optional[str]
) -> "Status":
    """Document status for a finished Step Functions execution.

    ``SUCCEEDED`` maps to ``COMPLETED`` unless the output document carries one of
    ``REDACTED_SUPERSEDED``, ``HITL_IN_PROGRESS`` (phase 1 of a review-queue
    document ended at the review point), ``REJECTED`` (a reviewer rejected it) or
    ``QUEUED`` (a routing rule runs it again, in a run of its own).
    ``ABORTED`` maps to ``ABORTED``; anything else is ``FAILED``.
    """
    if workflow_status == "SUCCEEDED":
        if wrapper_status in _SUCCEEDED_WRAPPER_STATUSES:
            return Status(wrapper_status)
        return Status.COMPLETED
    if workflow_status == "ABORTED":
        return Status.ABORTED
    return Status.FAILED


def document_wrapper_status(output_data: Any) -> Optional[str]:
    """The status the state machine put on the output document's wrapper.

    The output holds the document at the root (``document``), under
    ``Result.document``, or is the document itself. A terminal status set by a
    Pass state before ``WorkflowComplete`` (``REDACTED_SUPERSEDED``,
    ``HITL_IN_PROGRESS``, ``REJECTED``) lives on that wrapper, not inside a
    compressed snapshot serialized earlier in the run.
    """
    if isinstance(output_data, str):
        try:
            output_data = json.loads(output_data)
        except (TypeError, ValueError):
            return None
    if not isinstance(output_data, dict):
        return None
    if "document" in output_data:
        document_data = output_data["document"]
    elif (
        isinstance(output_data.get("Result"), dict)
        and "document" in output_data["Result"]
    ):
        document_data = output_data["Result"]["document"]
    else:
        document_data = output_data
    if not isinstance(document_data, dict):
        return None
    status = document_data.get("status")
    return status if isinstance(status, str) else None


#: Statuses for which the post-processing Lambda hook is not invoked: the
#: document either continues elsewhere (redacted copy, review queue, the run a
#: routing rule asked for) or was rejected, so there is no usable result to hand
#: over.
POST_PROCESSING_SUPPRESSED_STATUSES = frozenset(
    {
        Status.REDACTED_SUPERSEDED,
        Status.HITL_IN_PROGRESS,
        Status.REJECTED,
        Status.QUEUED,
    }
)


@dataclass
class Page:
    """Represents a single page in a document."""

    page_id: str
    image_uri: Optional[str] = None
    raw_text_uri: Optional[str] = None
    parsed_text_uri: Optional[str] = None
    text_confidence_uri: Optional[str] = None
    ocr_page_data_uri: Optional[str] = None
    classification: Optional[str] = None
    confidence: Optional[float] = None
    """Confidence in this page's ``classification``, in ``[0.0, 1.0]``.

    ``None`` means NOT SCORED — no confidence signal exists for this page. That
    is the normal state: the classification prompt has to ask for a score and
    the model has to return one (see the class-assigning call's `confidence` block and GitHub
    #673), and several code paths never produce one at all (the SageMaker
    backend returns no score; pages beyond `maxPagesForClassification` have
    their class extrapolated rather than predicted).

    Distinguishing "not scored" from a number matters because this value reaches
    the reporting lake as `section_confidence` once aggregated: the field used
    to default to a literal ``1.0``/``0.0``, which fed a fabricated *certainty*
    into a column named confidence. ``1.0`` is now reserved for the paths that
    genuinely assert the class deterministically (a document-name regex match, a
    single-class configuration, a page-content regex match) and ``0.0`` for a
    page whose classification errored.

    Not serialized when ``None``, so pages that were never scored round-trip
    unchanged."""
    tables: List[Dict[str, Any]] = field(default_factory=list)
    forms: Dict[str, str] = field(default_factory=dict)

    classification_reason: Optional[str] = None
    """The model's stated justification for this page's ``classification``.

    The default classification prompt has always asked for a
    `classification_reason` ("Detailed reasoning including specific visual and
    textual evidence that led to this classification") — those output tokens
    were paid for on every page and then dropped on the floor, because nothing
    parsed the key back out. Persisting it makes a surprising classification
    explainable after the fact, which is the same argument that applies to
    ``document_boundary`` below.

    ``None`` when the model returned no reason (or a custom prompt does not ask
    for one), and not serialized in that case."""

    classification_candidates: Optional[List[Dict[str, Any]]] = None
    """The classifier's ranked alternative classes for this page, most likely
    first: ``[{"class": "w2", "probability": 0.8}, {"class": "1099",
    "probability": 0.15}]``.

    Produced by a classification call's ``confidence.mode: topk``, which asks the model to
    enumerate and rank candidates rather than self-report one number — that is
    both better calibrated and the direct answer to "what else could this page
    have been?" (the question a reviewer looking at a suspicious classification
    actually has). ``None`` when nothing asked for them, and not serialized in
    that case."""

    document_boundary: Optional[str] = None
    """The classifier's per-page boundary signal: ``"start"`` (this page begins a
    new document) or ``"continue"``. ``None`` means no signal was produced — the
    model omitted it, or the code path never asked for one.

    This is what ``sectionSplitting: llm_determined`` splits on, and it used to
    be discarded immediately after use. That made an unexpected section merge
    effectively un-auditable: section spans alone cannot distinguish "the model
    said continue" from "the model said nothing" from "the code never asked",
    and diagnosing GitHub #565 required re-deriving it from Lambda logs.
    Persisting it keeps the decision inspectable after the fact.

    ``None`` is not serialized, so documents written by older code — and page
    records that never had a boundary — round-trip unchanged."""

    review_image_uri: Optional[str] = None
    """The page image to show people reviewing the document, when it differs from
    ``image_uri``, the image every pipeline step and model reads.

    A pipeline hook sets it; the PII Anonymization extension's tokenize-and-restore
    mode does, so that in its text-only mode models receive a placeholder at
    ``image_uri`` while reviewers see the page with tokens drawn in place of the
    values. Nothing in the pipeline reads it. ``None`` means show ``image_uri``,
    and is not serialized, so older documents round-trip unchanged."""


#: Marker left in place of elided text. It is a signal to the reader and, for
#: ``__post_init__``, the evidence that a value it has to shorten has been through
#: here before — which decides whether to LOG, never whether to bound. Bounding is
#: decided by size alone, so a value that carries the marker and is still oversized
#: (an exception that quoted an already-elided one, say) is not waved through.
_ELISION_MARKER_PREFIX = "… ["
_ELISION_MARKER_SUFFIX = " elided] …"

#: Upper bound on the rendered marker, reserved out of the budget so the elided
#: result is guaranteed to fit rather than overshooting by the marker's length.
_ELISION_MARKER_RESERVE = 64


def _elide_middle(text: str, max_bytes: int, tail_bytes: int) -> str:
    """Bound ``text`` to ``max_bytes`` of UTF-8, removing from the MIDDLE.

    Measured in bytes, not characters, because the limit being defended is
    DynamoDB's 400 KB item ceiling: 2,048 CJK characters are 6,159 bytes.

    The middle goes rather than the tail because of where these strings put the
    part a reader acts on. Exception-derived text — the case this bound exists for —
    puts the class name at the front, whatever the exception chose to echo in the
    middle, and its remedy sentence at the back, so clipping the tail would reliably
    remove the one sentence worth keeping. The extraction and assessment sites are
    built the same way: reason first, a variable-length page-id or field list in the
    middle, remedy last.

    ⚠️ The classification site is **not** that shape. Its page list is at the very
    tail with no remedy after it, so eliding the middle there removes the boundary
    between the model's error text and the start of the page list rather than a
    redundant list. That is tolerable only because the same page ids are in
    ``details["page_ids"]`` and in the unbounded ``message``, and because it takes
    more than 530 page ids on one section to reach. Do not generalise "the middle is
    always redundant" from the other two sites.

    The result is at or under ``max_bytes``, so passing it through again is a no-op.
    """
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    head_bytes = max_bytes - tail_bytes - _ELISION_MARKER_RESERVE
    if head_bytes <= 0:
        # A budget too small to elide within. Keep the head and nothing else.
        return raw[:max_bytes].decode("utf-8", errors="ignore")
    elided = len(raw) - head_bytes - tail_bytes
    marker = f"{_ELISION_MARKER_PREFIX}{elided} bytes{_ELISION_MARKER_SUFFIX}"
    head = raw[:head_bytes].decode("utf-8", errors="ignore")
    tail = raw[-tail_bytes:].decode("utf-8", errors="ignore")
    return f"{head}{marker}{tail}"


def _already_elided(text: str) -> bool:
    return _ELISION_MARKER_PREFIX in text and _ELISION_MARKER_SUFFIX in text


def shorten_class_reasons(
    pages_data: List[Dict[str, Any]], cap: int
) -> List[Dict[str, Any]]:
    """A copy of a stored page list with each ``ClassReason`` bounded to ``cap`` bytes.

    The reason-shortening step of ``idp_common.stored_pages.pack_pages``, which
    takes it as a parameter so that module stays free of ``idp_common`` imports.
    A reason is shortened from the middle (``_elide_middle``); at ``cap`` 0 it is
    replaced by the elision marker alone, so a page whose reason was not stored
    never reads as a page that had none. Pages without a reason are passed
    through unchanged, and nothing else on a page is touched.
    """
    capped = []
    for page in pages_data:
        reason = page.get("ClassReason")
        if not reason:
            capped.append(page)
            continue
        page = dict(page)
        if cap <= 0:
            page["ClassReason"] = (
                f"{_ELISION_MARKER_PREFIX}{len(reason.encode('utf-8'))} bytes"
                f"{_ELISION_MARKER_SUFFIX}"
            )
        else:
            page["ClassReason"] = _elide_middle(reason, cap, cap // 4)
        capped.append(page)
    return capped


@dataclass
class ProcessingIssue:
    """A structured, user-surfacing record of something that went wrong (or was
    auto-healed) during processing.

    Replaces the scattered signals (``split_stats`` / ``parsing_succeeded`` /
    free-text ``document.errors``) with ONE concept that the backend produces,
    DynamoDB persists, GraphQL exposes, and the UI renders as a section status
    icon + tooltip. An issue never fails the document — it flags it.

    Fields:
        stage: Where it arose — ``"classification"`` | ``"extraction"`` |
            ``"assessment"`` | ``"ocr"`` …
        severity: ``"error"`` (incomplete/failed), ``"warning"`` (partial /
            degraded), or ``"info"`` (auto-recovered but worth noting).
        code: Stable machine code, e.g. ``"assessment_incomplete"``,
            ``"assessment_recovered_with_retries"``,
            ``"assessment_deadline_reached"``, ``"extraction_incomplete"``,
            ``"assessment_failed_confidence_unavailable"`` (the confidence pass
            ran and failed deterministically),
            ``"assessment_skipped_confidence_unavailable"`` (it never ran — the
            section had nothing to assess),
            ``"assessment_pages_missing"`` (some of the section's pages were absent
            from the document, so their values were scored without their evidence),
            ``"assessment_ocr_confidence_unavailable"`` (the confidence prompt asks
            for OCR confidence and some pages supplied none),
            ``"extraction_class_not_configured"`` (the section's class is absent
            from the configuration, so there was no schema to extract against),
            ``"extraction_failed"`` (the section's extraction step RAISED — see
            ``idp_common.extraction.failure`` — or a content filter withheld its
            model reply, in which case the section has an empty result and the
            document still completes),
            ``"rule_validation_failed"`` (the section's rule validation raised, so
            it has no compliance verdict),
            ``"rule_validation_not_consolidated"`` (the section was validated but
            consolidating the document's results into one compliance decision
            failed) and ``"section_processing_failed"`` (the collate step found
            this section's processing had failed) — the four codes that report a
            failure rather than flagging a result the pipeline still accepted; the
            last three are written by ``idp_common.document_failure``, and all four
            are the set the UI renders as "Failed" rather than "Incomplete", or
            ``"classification_failed"`` / ``"classification_page_no_content"`` /
            ``"classification_invalid_class_fallback"`` (classification produced no
            usable class for one or more of the section's pages), or
            ``"classification_page_assigned_to_neighbour"`` (a packet call's page
            ranges left pages out, and they were added to this section), or
            ``"classification_confidence_missing"`` (a class confidence was
            requested and the reply gave none; one issue per document, on the
            first unscored section, listing them all in ``details``).
        message: User-friendly one-liner.
        root_cause: Technical detail — model, output cap, rows affected, geometry
            mode, escalation chain tried.
        section_id: The section this pertains to (None for document-level).
        details: Structured payload (split_stats, unrecoverable indices, model
            chain) for the processing report / debugging.
    """

    #: Byte ceilings on the two free-size fields, enforced in ``__post_init__`` so
    #: they bind at EVERY construction site rather than at the ones that remembered.
    #:
    #: **The limit being defended is DynamoDB's 400 KB item ceiling**, and the
    #: failure it produces is the worst available: the section write raises, the
    #: extraction failure path swallows that deliberately so it cannot mask the
    #: original exception, and the section is therefore left completely unmarked —
    #: on precisely the large documents these issues exist to explain.
    #:
    #: Both fields reach that size from ordinary inputs. ``root_cause`` is
    #: overwhelmingly ``f"{type(e).__name__}: {e}"`` from a broad ``except``, and a
    #: Pydantic ``ValidationError`` over a merged long list renders one entry per
    #: offending row echoing its ``input_value``. ``details`` gets there through
    #: authored content rather than an exception: ``_build_extraction_issues``
    #: stores the first five jsonschema messages, and jsonschema embeds
    #: ``repr(instance)`` in each one, so **one** ``minItems`` failure on a 900-row
    #: list is 57,592 characters (jsonschema 4.25.1). The count is bounded by
    #: ``[:5]``; the size is not, and it is the ``[:5]`` that sets the scale — five
    #: such messages, the shape that slice exists for, serialise to **281 KB, 70% of
    #: the ceiling in a single field**, so two fields like it exceed the item limit.
    #:
    #: ``MAX_ROOT_CAUSE_BYTES`` is *not* generous against everything authored in the
    #: tree. The classification site's worst case — three capped reasons, an "and N
    #: more", then the section's whole page list — is 3,915 bytes at 500 page ids,
    #: 96% of the ceiling, and elides somewhere between 530 and 540. That is
    #: acceptable rather than accidental: the same page list is in
    #: ``details["page_ids"]`` and in the unbounded ``message``, so nothing is lost,
    #: and raising the ceiling to fit it would weaken the bound for the
    #: exception-derived text it exists for. Both fields elide the MIDDLE — see
    #: :func:`_elide_middle`, and note the caveat there about where the page list
    #: actually sits at that site.
    #:
    #: ``message`` is a third free-size field and is deliberately left alone. It is
    #: also written to DynamoDB, and the classification site embeds the page list in
    #: it, but every writer composes it from a fixed template plus a page count or
    #: page list — never from an exception — so it is bounded by the section's page
    #: count rather than by document content, which is what makes the other two a
    #: 400 KB risk and this one not. ``classification_confidence_missing`` names
    #: sections across the whole document instead, so it caps what it names itself
    #: (``_MAX_SECTIONS_NAMED`` in ``classification/service.py``).
    MAX_ROOT_CAUSE_BYTES: ClassVar[int] = 4096
    ROOT_CAUSE_TAIL_BYTES: ClassVar[int] = 512

    #: Per-leaf bound on strings inside ``details``. Every oversized ``details``
    #: observed is one long *string* leaf; the structure around it is small. So the
    #: leaves are bounded rather than the payload reshaped, which keeps the keys a
    #: consumer reads present and typed.
    MAX_DETAIL_STRING_BYTES: ClassVar[int] = 1024
    DETAIL_STRING_TAIL_BYTES: ClassVar[int] = 128

    stage: str
    severity: str
    code: str
    message: str
    root_cause: str = ""
    section_id: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Bound the two free-size fields.

        **Nothing is logged unless this construction actually shortened something
        for the first time.** This runs on ``Section.from_dict`` and
        ``Document.from_dict`` — the Step Functions state hand-offs — and on
        ``get_document``'s reconstruction, so a log line here fires on every READ.
        Warning once per read about work done once on write would point an operator
        at a producing invocation they are not looking at.

        Two separate things keep a read quiet, and the order matters. A value that
        already fits comes back identical, so the ordinary read logs nothing without
        needing to recognise anything. The marker check is the second line: it
        suppresses the log, not the bound, for a value that arrives oversized *and*
        already marked — so nothing escapes the ceiling on the strength of a
        substring in it.
        """
        if self.root_cause:
            bounded = _elide_middle(
                self.root_cause, self.MAX_ROOT_CAUSE_BYTES, self.ROOT_CAUSE_TAIL_BYTES
            )
            if bounded != self.root_cause:
                if not _already_elided(self.root_cause):
                    logger.warning(
                        "ProcessingIssue %s: root_cause was %d bytes, elided to %d. "
                        "The unabridged text is in this invocation's log and, for an "
                        "extraction issue, in the section's result.json.",
                        self.code,
                        len(self.root_cause.encode("utf-8")),
                        len(bounded.encode("utf-8")),
                    )
                self.root_cause = bounded
        if self.details:
            self.details = self._bound_details(self.details)

    @classmethod
    def _bound_details(cls, value: Any) -> Any:
        """Recursively bound every string leaf in ``details``.

        Keys, nesting and scalar types are preserved; only oversized strings shrink,
        so a consumer reading ``details["page_ids"]`` still finds a list of strings.
        A string already within the bound is returned unchanged, which is what makes
        a re-read free rather than merely quiet.

        Two things it does change, neither exercised by any caller today and both
        worth knowing before one relies on the opposite:

        * A ``namedtuple`` comes back as a plain ``tuple``. Reconstructing it as
          ``type(value)(...)`` is not an option — a namedtuple's constructor takes
          positional fields, not one iterable — and ``details`` is JSON-serialised on
          the way to DynamoDB, where the distinction does not survive anyway.
        * The returned ``details`` is always a **new** dict, so mutating the dict
          passed to the constructor no longer affects the issue.
        """
        if isinstance(value, str):
            return _elide_middle(
                value, cls.MAX_DETAIL_STRING_BYTES, cls.DETAIL_STRING_TAIL_BYTES
            )
        if isinstance(value, dict):
            return {k: cls._bound_details(v) for k, v in value.items()}
        if isinstance(value, tuple):
            return tuple(cls._bound_details(v) for v in value)
        if isinstance(value, list):
            return [cls._bound_details(v) for v in value]
        return value

    def to_dict(self) -> Dict[str, Any]:
        """Convert to a compact dict (omitting empty optional fields)."""
        result: Dict[str, Any] = {
            "stage": self.stage,
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
        }
        if self.root_cause:
            result["root_cause"] = self.root_cause
        if self.section_id is not None:
            result["section_id"] = self.section_id
        if self.details:
            result["details"] = self.details
        return result

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ProcessingIssue":
        """Create a ProcessingIssue from its dict representation."""
        return cls(
            stage=data.get("stage", ""),
            severity=data.get("severity", "info"),
            code=data.get("code", ""),
            message=data.get("message", ""),
            root_cause=data.get("root_cause", ""),
            section_id=data.get("section_id"),
            details=data.get("details", {}) or {},
        )


def attributes_dropped_issue(dropped: List[Tuple[str, str]]) -> ProcessingIssue:
    """The document-level warning for caller-supplied attributes intake dropped.

    ``dropped`` is ``idp_common.document_attributes.AttributeIntake.dropped``:
    ``(key, reason)`` pairs. Names keys and reasons only, never values (a value
    can be personal data). ``details["dropped"]`` lists the first
    ``MAX_DROPPED_NAMED``; ``details["dropped_count"]`` is the total. The code is
    ``document_attributes.ISSUE_ATTRIBUTES_DROPPED``, spelled out here so the
    construction site states it.
    """
    from idp_common.document_attributes import MAX_DROPPED_NAMED

    count = len(dropped)
    return ProcessingIssue(
        stage="ingest",
        severity="warning",
        code="ingest_attributes_dropped",
        message=(
            f"{count} document attribute(s) supplied with this upload were not "
            "accepted and were dropped. The document was processed with the "
            "attributes that were valid."
        ),
        details={
            "dropped_count": count,
            "dropped": [
                {"key": key, "reason": reason}
                for key, reason in dropped[:MAX_DROPPED_NAMED]
            ],
        },
    )


def serialize_issue_list(issues: List[ProcessingIssue]) -> List[Dict[str, Any]]:
    """A list of issues in the tracking table's camelCase item shape.

    The shape ``idp_common.dynamodb.service.serialize_processing_issues`` writes
    for a section, mirroring the GraphQL ``ProcessingIssue`` type.

    Also used for the *document-level* list (``Document.processing_issues``), which
    is persisted as the item's top-level ``ProcessingIssues``. That list exists for
    the one stage with no section to hang an issue on -- ingest, where
    ``queue_sender`` records that the prefix-mapping read failed (#597).
    """
    issues_data: List[Dict[str, Any]] = []
    for issue in issues:
        issue_item: Dict[str, Any] = {
            "stage": issue.stage,
            "severity": issue.severity,
            "code": issue.code,
            "message": issue.message,
        }
        if issue.root_cause:
            issue_item["rootCause"] = issue.root_cause
        # The GraphQL `lowerBound` field: the issue's count is "at least N" (a
        # sharded section's multi-instance probe, #772). Lifted out of `details`
        # because the API does not expose that blob, and the web UI's record-count
        # badge has to say "at least" where the issue's message does.
        if (issue.details or {}).get("lower_bound") is True:
            issue_item["lowerBound"] = True
        # The GraphQL `extractedCount` field: how many records extraction returned
        # for an issue that reports records missing (#753). Lifted out of
        # `details` for the same reason, so the badge's popover can say "2 of 4"
        # rather than assuming only the first record was extracted.
        extracted = (issue.details or {}).get("extracted_instance_count")
        if isinstance(extracted, int) and not isinstance(extracted, bool):
            issue_item["extractedCount"] = extracted
        if issue.details:
            issue_item["details"] = json.dumps(issue.details, default=str)
        issues_data.append(issue_item)
    return issues_data


def deserialize_issue_list(
    issues_data: Any, section_id: Optional[str] = None
) -> List[ProcessingIssue]:
    """The inverse of :func:`serialize_issue_list`."""
    issues: List[ProcessingIssue] = []
    for iss in issues_data or []:
        details = iss.get("details")
        if isinstance(details, str):
            try:
                details = json.loads(details)
            except (json.JSONDecodeError, TypeError):
                details = {}
        issues.append(
            ProcessingIssue(
                stage=iss.get("stage", ""),
                severity=iss.get("severity", "info"),
                code=iss.get("code", ""),
                message=iss.get("message", ""),
                root_cause=iss.get("rootCause", ""),
                section_id=section_id,
                details=details or {},
            )
        )
    return issues


#: Each ``Section`` list the tracking row caps, and the attribute holding its true
#: length when it was capped. See ``Section.__setattr__``.
_TOTAL_OF_STORED_LIST: Dict[str, str] = {
    "confidence_threshold_alerts": "confidence_alert_total",
    "missing_required_fields": "missing_required_total",
}


@dataclass
class Section:
    """Represents a section of pages with the same classification."""

    section_id: str
    classification: str
    confidence: Optional[float] = None
    """Confidence in this section's ``classification``, in ``[0.0, 1.0]``.

    Aggregated from the section's pages by
    ``ClassificationService._aggregate_page_confidence`` — the MINIMUM across
    them, and ``None`` if any page is unscored. A mean would hide the one page
    the classifier was unsure about, which is the page a reviewer needs to see;
    and a section cannot be scored more confidently than its weakest page.

    ``None`` means NOT SCORED (see :attr:`Page.confidence`). This reaches the
    reporting lake as the `section_confidence` column, so a fabricated ``1.0``
    there is worse than a null.

    Note this is the confidence in the section's CLASS, unrelated to
    ``confidence_threshold_alerts`` below, which are per-extracted-field."""
    page_ids: List[str] = field(default_factory=list)
    extraction_result_uri: Optional[str] = None
    attributes: Optional[Dict[str, Any]] = None
    confidence_threshold_alerts: List[Dict[str, Any]] = field(default_factory=list)
    """Fields whose confidence fell below their threshold. A field whose
    extracted value is absent never appears here (#1527): its score stays in
    ``explainability_info``, and if the class schema requires it, it is listed in
    :attr:`missing_required_fields` instead."""
    confidence_alert_total: Optional[int] = None
    """How many confidence alerts this section really has, when the list above
    holds fewer. The tracking row caps the stored list and records the true
    figure beside it (``ConfidenceThresholdAlertsTotal``); the row reader puts
    it here, so a document reloaded from the row still knows the exact count and
    writes it back unchanged. ``None`` means the list is complete. Review
    routing counts ``max(len(list), total)``. Serialized only when set."""
    missing_required_fields: List[Dict[str, Any]] = field(default_factory=list)
    """Required fields (JSON Schema ``required`` in this section's class schema)
    that extraction left absent, in the same shape as a confidence alert:
    ``attribute_name``, ``confidence``, ``confidence_threshold`` (the last two
    ``None`` when the field has no confidence leaf). Built by
    ``idp_common.assessment.presence.collect_missing_required_fields``; summed
    into ``Document.missing_required_field_count``. In review-queue mode, with
    ``hitl.route_missing_required_fields`` on, each entry is a ``missing_required``
    review reason (``review_queues.reasons.build_reasons``); legacy HITL does not
    trigger on it."""
    missing_required_total: Optional[int] = None
    """How many required fields this section really has missing, when the list
    above holds fewer. The counterpart of :attr:`confidence_alert_total`: the
    tracking row caps the stored list and records the true figure beside it
    (``MissingRequiredFieldsTotal``), the row reader puts it here, and a document
    reloaded from the row writes it back unchanged. ``None`` means the list is
    complete. ``run_plan.clearing.recount`` counts ``max(len(list), total)``.
    Serialized only when set."""
    processing_issues: List["ProcessingIssue"] = field(default_factory=list)
    """Structured issues detected for this section (assessment incomplete,
    recovered-with-retries, extraction incomplete, …). Rolled up to
    ``Document.processing_issues`` and surfaced in the UI."""

    # Exclusion flags (populated by ClassificationService from class config)
    excluded: bool = False
    """True if the classification of this section is marked for exclusion
    (e.g., static instruction or legal pages). Downstream services skip
    excluded sections."""

    exclusion_reason: Optional[str] = None
    """Optional category (e.g., "instructions", "legal") carried over from
    the class configuration for UI/report display."""

    instance_count: int = 0
    """How many separate documents (instances) of this section's class the
    extraction found in this section.

    ``0`` means "not determined" — the default, so sections written by older
    code (or whose extraction failed before producing a result) read back
    unchanged. ``1`` is the normal case. ``> 1`` means the section spans
    several distinct documents of the same class, which classification did not
    split apart; the UI surfaces this so a multi-document section is visible at
    a glance instead of silently collapsing to its first record.

    Populated by ``ExtractionService`` from whichever of these applies:
    the length of a class's declared instance array, or the number of records
    recovered when the model returned a JSON array for a single-object schema.
    """

    blueprint_unscored: bool = False
    """True when BDA matched a blueprint to this section but its confidence was
    unscored (see ``idp_common.utils.parse_blueprint_confidence``), so
    :attr:`confidence` is ``None``.

    Set by the BDA result processor. It is what tells review-queue routing to
    hold the section with a ``blueprint_confidence`` reason, as legacy HITL
    marks the segment for review; a ``None`` confidence alone cannot, because a
    section whose segment did not match a blueprint is unscored too. Serialized
    only when True, by ``to_dict`` and as ``BlueprintUnscored`` in the DynamoDB
    tracking record, so other payloads are unchanged and a reprocess that
    reloads the document is held again.
    """

    def __setattr__(self, name: str, value: Any) -> None:
        """Replacing a stored list discards the true total that described it.

        ``confidence_alert_total`` and ``missing_required_total`` are the true
        lengths of the lists the tracking row capped, so they describe the list
        the section was loaded with. A step that rebuilds a list (extraction,
        assessment, the BDA result processor, a class edit) assigns a complete
        one, and a total left in place would outlive it: the writers and the
        recount take the larger of the two, so the stale figure would win. The
        dataclass ``__init__`` assigns each list before its total, so a section
        built with both keeps both.
        """
        super().__setattr__(name, value)
        total = _TOTAL_OF_STORED_LIST.get(name)
        if total is not None:
            super().__setattr__(total, None)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Section":
        """Create a Section from a dictionary representation."""
        if not data:
            raise ValueError("Cannot create Section from empty data")

        return cls(
            section_id=data.get("section_id", ""),
            classification=data.get("classification", ""),
            # Absent => not scored (None), NOT a presumed 1.0.
            confidence=data.get("confidence"),
            page_ids=data.get("page_ids", []),
            extraction_result_uri=data.get("extraction_result_uri"),
            attributes=data.get("attributes"),
            confidence_threshold_alerts=data.get("confidence_threshold_alerts", []),
            confidence_alert_total=_optional_int(data.get("confidence_alert_total")),
            missing_required_fields=list(data.get("missing_required_fields") or []),
            missing_required_total=_optional_int(data.get("missing_required_total")),
            processing_issues=[
                ProcessingIssue.from_dict(pi)
                for pi in data.get("processing_issues", [])
                if isinstance(pi, dict)
            ],
            excluded=bool(data.get("excluded", False)),
            exclusion_reason=data.get("exclusion_reason"),
            instance_count=int(data.get("instance_count") or 0),
            blueprint_unscored=bool(data.get("blueprint_unscored", False)),
        )

    def to_dict(self) -> Dict[str, Any]:
        """Convert section to dictionary representation."""
        result: Dict[str, Any] = {
            "section_id": self.section_id,
            "classification": self.classification,
            "page_ids": self.page_ids,
            "extraction_result_uri": self.extraction_result_uri,
            "attributes": self.attributes,
            "confidence_threshold_alerts": self.confidence_threshold_alerts,
            "excluded": self.excluded,
            "exclusion_reason": self.exclusion_reason,
        }
        # Omitted when not scored, so an unscored section reads back as None
        # rather than as a presumed 1.0 (see the `confidence` docstring).
        if self.confidence is not None:
            result["confidence"] = self.confidence
        # Only when the alert list above is known to be incomplete.
        if self.confidence_alert_total is not None:
            result["confidence_alert_total"] = self.confidence_alert_total
        # Only emit when non-empty to keep output compact / back-compatible.
        if self.missing_required_fields:
            result["missing_required_fields"] = self.missing_required_fields
        # Only when the list above is known to be incomplete.
        if self.missing_required_total is not None:
            result["missing_required_total"] = self.missing_required_total
        if self.processing_issues:
            result["processing_issues"] = [
                pi.to_dict() for pi in self.processing_issues
            ]
        if self.instance_count:
            result["instance_count"] = self.instance_count
        if self.blueprint_unscored:
            result["blueprint_unscored"] = True
        return result


@dataclass
class RuleValidationResult:
    """Result of criteria validation for a document request."""

    request_id: str
    summary: Optional[Dict[str, Any]] = None
    section_results: Optional[List[Dict[str, Any]]] = None
    metadata: Optional[Dict[str, Any]] = None
    output_uri: Optional[str] = None
    errors: Optional[List[str]] = None
    matched_policy_types: Optional[List[str]] = None
    matched_page_ids: Optional[Dict[str, str]] = None

    @classmethod
    def for_section(
        cls,
        document_id: str,
        section_uri: str,
        timing_metrics: Dict = None,
        chunking_occurred: bool = False,
        chunks_created: int = 0,
    ):
        """Create result for single section processing."""
        section_data = {
            "section_uri": section_uri,
            "timing": timing_metrics or {},
            "chunking_occurred": chunking_occurred,
            "chunks_created": chunks_created,
        }
        return cls(
            request_id=document_id,
            section_results=[section_data],
            metadata={
                "sections_processed": 1,
                "section_output_uri": section_uri,
                "chunking_occurred": chunking_occurred,
                "chunks_created": chunks_created,
            },
            output_uri=section_uri,
        )

    @classmethod
    def for_consolidation(
        cls,
        document_id: str,
        policy_type_uris: List[str],
        summary_uri: str,
        sections_processed: int = 0,
        section_results: Optional[List[Dict[str, Any]]] = None,
    ):
        """Create result for consolidation processing."""
        return cls(
            request_id=document_id,
            summary={
                "policy_type_uris": policy_type_uris,
                "consolidated_summary_uri": summary_uri,
            },
            section_results=section_results,  # Preserve section results from Map state
            metadata={
                "processing_type": "consolidation",
                "sections_processed": sections_processed,
            },
            output_uri=summary_uri,
        )


@dataclass
class HitlMetadata:
    """Represents HITL (Human-In-The-Loop) metadata for a document."""

    execution_id: Optional[str] = None
    record_number: Optional[int] = None
    bp_match: Optional[bool] = None
    extraction_bp_name: Optional[str] = None
    hitl_bp_change: Optional[str] = None
    hitl_triggered: bool = False
    page_array: List[str] = field(default_factory=list)
    review_portal_url: Optional[str] = None  # Added field for review portal URL
    hitl_completed: Optional[bool] = (
        None  # None = unknown, True = completed, False = in progress
    )

    def to_dict(self) -> Dict[str, Any]:
        """Convert HITL metadata to dictionary representation."""
        return {
            "execution_id": self.execution_id,
            "record_number": self.record_number,
            "bp_match": self.bp_match,
            "extraction_bp_name": self.extraction_bp_name,
            "hitl_bp_change": self.hitl_bp_change,
            "hitl_triggered": self.hitl_triggered,
            "page_array": self.page_array,
            "review_portal_url": self.review_portal_url,  # Include review portal URL in dict
            "hitl_completed": self.hitl_completed,  # Include completion status in dict
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "HitlMetadata":
        """Create a HitlMetadata from a dictionary representation."""
        if not data:
            return cls()

        return cls(
            execution_id=data.get("execution_id"),
            record_number=data.get("record_number"),
            bp_match=data.get("bp_match"),
            extraction_bp_name=data.get("extraction_bp_name"),
            hitl_bp_change=data.get("hitl_bp_change"),
            hitl_triggered=data.get("hitl_triggered", False),
            review_portal_url=data.get(
                "review_portal_url"
            ),  # Fix: Include review portal URL
            hitl_completed=data.get("hitl_completed"),  # None if not set
            page_array=data.get("page_array", []),
        )


def _directory_id_order(entry: Tuple[str, str]) -> Tuple[int, int, str]:
    """Sort key for an ``(id, prefix)`` pair listed under ``pages/`` or ``sections/``.

    Numeric IDs sort numerically, so page 10 follows page 9 rather than page 1;
    any other ID sorts after every numeric one, by string. The ID itself is the
    last element, so two IDs with the same number (``"1"`` and ``"01"``) still
    have a fixed order and the result never depends on the input order.
    """
    entry_id = entry[0]
    if entry_id.isdecimal():
        return (0, int(entry_id), entry_id)
    return (1, 0, entry_id)


@dataclass
class Document:
    """
    Core document type that is passed through the processing pipeline.
    Each processing step enriches this object.

    The Document class provides comprehensive support for handling large documents
    in Step Functions workflows through automatic compression and decompression.

    Key Features:
    - Automatic compression for documents exceeding size thresholds
    - Seamless handling of compressed and uncompressed document data
    - Utility methods for Lambda function input/output processing
    - Preservation of section IDs for Step Functions Map operations

    Compression Methods:
    - compress(): Store full document in S3 and return lightweight wrapper
    - decompress(): Restore full document from S3 using compressed wrapper
    - from_compressed_or_dict(): Handle both compressed and regular document data

    Utility Methods:
    - load_document(): Process document input from Lambda events
    - serialize_document(): Prepare document output with automatic compression

    Usage Examples:
        # Handle input in Lambda functions
        document = Document.load_document(event_data, working_bucket, logger)

        # Prepare output with automatic compression
        response = {"document": document.serialize_document(working_bucket, "step_name", logger)}

        # Manual compression/decompression
        compressed_data = document.compress(working_bucket, "processing")
        restored_document = Document.decompress(working_bucket, compressed_data)
    """

    # Core identifiers
    id: Optional[str] = None  # Generated document ID
    input_bucket: Optional[str] = None  # S3 bucket containing the input document
    input_key: Optional[str] = None  # S3 key of the input document
    output_bucket: Optional[str] = None  # S3 bucket for processing outputs

    # Processing state and timing
    status: Status = Status.QUEUED
    initial_event_time: Optional[str] = None
    queued_time: Optional[str] = None
    start_time: Optional[str] = None
    completion_time: Optional[str] = None
    workflow_execution_arn: Optional[str] = None

    # Document content details
    num_pages: int = 0
    pages: Dict[str, Page] = field(default_factory=dict)
    sections: List[Section] = field(default_factory=list)
    summary_report_uri: Optional[str] = None

    # Processing metadata
    metering: Dict[str, Any] = field(default_factory=dict)
    # Usage of earlier runs of this document, moved here at run start so that
    # ``metering`` holds only the current run's own usage. The tracking-table
    # ``Metering`` attribute stores baseline + own (``cumulative_metering``);
    # reporting and the per-run record get ``metering`` only.
    metering_baseline: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)
    trace_id: Optional[str] = None
    config_version: Optional[str] = None  # Configuration Profile to process under
    # Revision of that profile, pinned at queue time. Kept as its own field rather
    # than folded into config_version because config_version is equality-compared
    # against allowedConfigVersions in the RBAC scope checks — a composite value
    # there would either bypass or break scope.
    config_revision: Optional[int] = None
    # WHERE config_version came from — one of idp_common.config.prefix_mappings'
    # SOURCE_* values. There were already three sources before prefix mappings
    # existed (upload metadata, the active-profile pointer, an explicit reprocess
    # request) and the document recorded none of them, so "why did this process
    # under lending r7?" could only be answered by correlating logs across two
    # Lambdas. A fourth source without provenance would make that worse.
    config_source: Optional[str] = None
    # The mapping prefix that decided it, when one did. Recorded even when the
    # mapping LOST a precedence contest: "a mapping was consulted and deferred" is a
    # different fact from "no mapping matched", and only the first explains a
    # surprising profile.
    config_mapping_prefix: Optional[str] = None
    # Why a document was refused at ingest, for a mapping in `reject` conflict mode.
    # Its own attribute because `errors` is deliberately not persisted (see
    # idp_common.document_failure) and a reject happens before any section exists,
    # so the ProcessingIssue channel is unavailable. Without this the person whose
    # upload was refused sees a FAILED document and no reason anywhere.
    config_assignment_error: Optional[str] = None
    # Settings a routing rule's run_from action changed for this run, by dotted
    # key (``idp_common.config.run_overrides``), such as a larger extraction
    # model. The step Lambdas pass them to ``get_config``, which applies them
    # after the pinned revision loads. The queue processor sets them from the run
    # plan for the run the rule asked for, and to ``{}`` for a later run that
    # starts without them. ``None`` says nothing: a write of the document leaves
    # the tracking row's ``ConfigOverrides`` as it is, where ``{}`` removes it.
    config_overrides: Optional[Dict[str, Any]] = None
    submission_source: Optional[str] = None
    test_set_id: Optional[str] = None
    # Class every page must be treated as, instead of classifying. Set when a
    # reviewer corrects a misclassified document and asks for it to be
    # re-extracted: the point of that request is to run extraction under a
    # DIFFERENT class than the pipeline would choose, so leaving classification
    # to the model would re-derive the wrong one and discard the correction.
    forced_document_class: Optional[str] = None
    # A whole section grouping to build instead of classifying, encoded by
    # idp_common.forced_sections. Set when a reviewer re-extracts ONE section of a
    # multi-section test-set document: every other section keeps its ground-truth
    # pages and class, and the corrected section gets the new one. Takes
    # precedence over forced_document_class (apply_forced_document_class).
    forced_sections: Optional[str] = None
    # Caller-supplied key-value attributes (account id, claim number, ...), read
    # once at intake and carried unchanged to the results. Untrusted caller input,
    # validated by idp_common.document_attributes; separate from `metadata`, which
    # holds internal processing data. Empty for a document uploaded without any,
    # and then omitted from to_dict() and the tracking item, so such a document
    # serialises exactly as it did before the field existed.
    attributes: Dict[str, Any] = field(default_factory=dict)
    evaluation_status: Optional[str] = None
    evaluation_report_uri: Optional[str] = None
    evaluation_results_uri: Optional[str] = None
    rule_validation_result: Optional[RuleValidationResult] = None
    evaluation_result: Any = None  # Holds the DocumentEvaluationResult object
    summarization_result: Any = None  # Holds the DocumentSummarizationResult object
    errors: List[str] = field(default_factory=list)

    # Malware-scan verdict (GuardDuty Malware Protection for S3), recorded at the
    # ingest gate for EVERY scanned document — the clean ones included. "The scan
    # ran and found nothing" is the observation an auditor needs, and leaving it
    # unrecorded makes an absent verdict ambiguous between "clean" and "never
    # scanned". Every one of them is unset when the MalwareScanning stack
    # parameter is DISABLED — `None`, except `malware_scan_reasons`, which is an
    # empty list — so an existing deployment's documents are unchanged.
    #
    # These are document-level rather than `ProcessingIssue`s on purpose: a
    # quarantined document never reached classification, so it has no sections to
    # hang an issue on, and `ProcessingIssue` is a Section field in the API schema
    # (see the reasoning in ``idp_common/document_failure.py``).
    malware_scan_status: Optional[str] = (
        None  # GuardDuty scanStatus: COMPLETED | SKIPPED | FAILED
    )
    malware_scan_result: Optional[str] = (
        None  # scanResultStatus: NO_THREATS_FOUND | THREATS_FOUND | UNSUPPORTED | ACCESS_DENIED | FAILED
    )
    malware_scan_threat: Optional[str] = (
        None  # threats[0].name — GuardDuty reports the FIRST detected threat only
    )
    malware_scan_reasons: List[str] = field(
        default_factory=list
    )  # statusReasons, e.g. ["PASSWORD_PROTECTED"]
    malware_scan_time: Optional[str] = None  # ISO8601 time of the verdict event
    #: Which *version of the object* the gate is waiting on, or got a verdict for.
    #:
    #: ⚠️ **This is what stops a clean verdict for one upload from admitting a
    #: different one.** The input bucket is versioned and the document row is keyed
    #: on the object KEY alone, so re-uploading the same filename while a scan is in
    #: flight gives two uploads one row. Without this discriminator, v1's clean
    #: verdict satisfies the gate's compare-and-set while the bucket's current
    #: version is an unscanned v2 — which the pipeline then reads. v2's own verdict
    #: arrives later, finds the row already admitted, and is discarded as a
    #: duplicate. Same-key re-upload is a case this repository already designs for
    #: (issue #719), so this is a live ordering, not a hypothetical one.
    #:
    #: Holds S3's `version-id` when the event carries one, else the object's ETag.
    #: Both the upload event and the GuardDuty verdict are derived the same way, so
    #: the two are comparable; a mismatch leaves the document waiting rather than
    #: admitting it.
    malware_scan_version_id: Optional[str] = None
    #: True when the document was aborted while held at the malware gate, before
    #: any verdict for it was applied. Written by `mark_aborted` and nothing else,
    #: and cleared only by a re-upload, which writes a fresh row. Reprocess refuses
    #: such a document whatever verdict arrives later: a run reads the object the
    #: key holds now, which a verdict recorded after the abort does not vouch for.
    malware_aborted_before_verdict: bool = False
    #: References to the review results of the document's current processing
    #: (issue #1980), oldest first: ``{"queue": ..., "cycle_id": ...}`` per review
    #: item whose questionnaire was answered. Never the answers: those stay with
    #: the item (``review_queues`` ``RESULT#<cycleId>``), and the pipeline hooks
    #: dispatcher and the post-processing Lambda resolve the references when they
    #: build their events. Appended by the finalize message of a review that
    #: saved a result; a reprocess or a Send back starts a new list.
    review_results: List[Dict[str, str]] = field(default_factory=list)

    # HITL metadata
    hitl_metadata: List[HitlMetadata] = field(default_factory=list)
    hitl_status: Optional[str] = None  # PendingReview, InProgress, Completed, Skipped
    hitl_triggered: bool = False  # Whether HITL review was triggered for this document
    # ⚠️ `None` and `[]` are different statements about these two lists, and the
    # difference is what makes them writable at all. `None` means "this document
    # object has nothing to say about the review list", and a writer must leave
    # the stored attribute alone. `[]` means "no sections are pending", which is a
    # fact to persist: it is the state a document reaches when its last section is
    # reviewed, and `complete_section_review` derives `all_completed` from it — so
    # a stale list there is what put `HITLStatus` back to `InProgress` on a
    # finished document (#1214).
    #
    # They were `field(default_factory=list)`, so every Document asserted "no
    # sections pending" by default and `DocumentDynamoDBService` could only tell
    # the two apart by truthiness — which collapses them, dropped the update
    # clause when the list emptied, and left the stale value stored.
    #
    # ⚠️ **Only an in-process assignment can produce `[]` here, and that is
    # deliberate.** Neither transport into a Document can: `from_dict` and
    # `_dynamodb_item_to_document` both read an explicit empty list back as
    # `None`, and `to_dict` omits `None` and `[]` alike. So the four sites that
    # assign one of these lists a literal `[]` — `complete_section_review` and the
    # `processChanges` resolver on `pending`, `processresults_function` and
    # `bda_processresults_function` on `completed` — are the only code that can
    # clear a stored attribute, and each does it in the same process as its
    # `update_document` call with no round trip in between. Every other caller of
    # `update_document` (a fresh Document, one rebuilt from a Step Functions
    # payload, one loaded from DynamoDB) therefore emits no clause for these two
    # attributes, exactly as before this distinction existed. That symmetry is
    # what bounds the blast radius, and it is not a property to break on one side
    # only: `test_service_hitl_sections_clear.py` pins both directions, including
    # a hand-built hook payload carrying `"hitl_sections_pending": []`, which a
    # feature hook's `updatedDocument` may legitimately contain and which must not
    # destroy a live review list.
    #
    # Read them as `document.hitl_sections_pending or []`; every reader in the
    # tree already does.
    hitl_sections_pending: Optional[List[str]] = None
    hitl_sections_completed: Optional[List[str]] = None

    # Confidence alerts (top-level count for GSI projection)
    confidence_alert_count: int = 0

    # Required fields left absent, summed over sections (see
    # Section.missing_required_fields). Kept as a stored count, like
    # confidence_alert_count, because the tracking item caps the per-section
    # lists it stores and a count derived from a truncated list would undercount.
    missing_required_field_count: int = 0

    # Processing issues rolled up from sections (+ any document-level issues).
    # Kept as a top-level count for cheap GSI projection / list filtering,
    # mirroring confidence_alert_count. The full issue objects live on each
    # Section (and are also listed here for document-level convenience).
    processing_issues: List["ProcessingIssue"] = field(default_factory=list)

    @property
    def all_processing_issues(self) -> List["ProcessingIssue"]:
        """All issues across sections + any document-level ones (deduped by
        identity — sections own their issues; document-level issues have no
        section_id)."""
        issues: List["ProcessingIssue"] = list(self.processing_issues)
        for section in self.sections:
            issues.extend(section.processing_issues)
        return issues

    @property
    def processing_issue_count(self) -> int:
        """Total number of processing issues (sections + document-level)."""
        return len(self.all_processing_issues)

    @property
    def has_processing_issues(self) -> bool:
        """True if any processing issue was recorded (any severity)."""
        return self.processing_issue_count > 0

    def to_dict(self) -> Dict[str, Any]:
        """Convert document to dictionary representation."""
        # First convert basic attributes
        result = {
            "id": self.id,
            "input_bucket": self.input_bucket,
            "input_key": self.input_key,
            "output_bucket": self.output_bucket,
            "status": self.status.value,
            "initial_event_time": self.initial_event_time,
            "queued_time": self.queued_time,
            "start_time": self.start_time,
            "completion_time": self.completion_time,
            "workflow_execution_arn": self.workflow_execution_arn,
            "num_pages": self.num_pages,
            "summary_report_uri": self.summary_report_uri,
            "evaluation_status": self.evaluation_status,
            "evaluation_report_uri": self.evaluation_report_uri,
            "evaluation_results_uri": self.evaluation_results_uri,
            "errors": self.errors,
            "metering": self.metering,
            "trace_id": self.trace_id,
            "config_version": self.config_version,
            "config_revision": self.config_revision,
            "config_source": self.config_source,
            "config_mapping_prefix": self.config_mapping_prefix,
            "config_assignment_error": self.config_assignment_error,
            "submission_source": self.submission_source,
            "test_set_id": self.test_set_id,
            # Carried across step boundaries: set before OCR, read at
            # classification. Dropping it here would silently re-enable
            # classification and lose the reviewer's correction.
            "forced_document_class": self.forced_document_class,
            # Same reason: dropping it would re-enable classification and regroup
            # every section of the document.
            "forced_sections": self.forced_sections,
            "confidence_alert_count": self.confidence_alert_count,
            # We don't include evaluation_result or summarization_result in the dict since they're objects
        }

        # Caller-supplied attributes. Omitted when empty so a document uploaded
        # without any serialises exactly as before.
        if self.attributes:
            result["attributes"] = dict(self.attributes)

        # Earlier runs' usage. Omitted when empty so payloads of documents that
        # were never reprocessed are unchanged.
        if self.metering_baseline:
            result["metering_baseline"] = self.metering_baseline

        # The run's overrides. Omitted while unset (``None``), so payloads of
        # documents no routing rule ran again are unchanged; ``{}`` is kept, as
        # it says the run has none.
        if self.config_overrides is not None:
            result["config_overrides"] = dict(self.config_overrides)

        # Required fields left absent (#1527). Omitted at 0, like the issue
        # count below, so payloads of documents without any are unchanged.
        if self.missing_required_field_count:
            result["missing_required_field_count"] = self.missing_required_field_count

        # Processing-issue rollup (top-level count for GSI / list filtering).
        # Only emit when non-zero to keep output compact / back-compatible.
        issue_count = self.processing_issue_count
        if issue_count:
            result["processing_issue_count"] = issue_count
        if self.processing_issues:
            result["processing_issues"] = [
                pi.to_dict() for pi in self.processing_issues
            ]

        # Free-form per-document metadata. Written by producers that expect a
        # LATER stage to read it — classification stores
        # metadata["failed_page_exceptions"] there — so leaving it out of the
        # dict meant it never survived a Step Functions hop and the reader saw
        # nothing (GitHub #706).
        #
        # Round-tripped through json with default=str because callers also stash
        # live objects here (metadata["primary_exception"] holds an Exception
        # instance for in-process re-raise). serialize_document's uncompressed
        # branch returns to_dict() straight to Lambda, whose response serializer
        # has no default=str and would fail on such a value.
        #
        # Omitted when empty so payloads stay byte-identical to what older code
        # wrote.
        if self.metadata:
            result["metadata"] = json.loads(json.dumps(self.metadata, default=str))

        # Convert pages
        result["pages"] = {}
        for page_id, page in self.pages.items():
            result["pages"][page_id] = {
                "page_id": page.page_id,
                "image_uri": page.image_uri,
                "raw_text_uri": page.raw_text_uri,
                "parsed_text_uri": page.parsed_text_uri,
                "text_confidence_uri": page.text_confidence_uri,
                "ocr_page_data_uri": page.ocr_page_data_uri,
                "classification": page.classification,
                "tables": page.tables,
                "forms": page.forms,
            }
            # Confidence and reason are omitted when absent, on the same
            # convention as document_boundary below: a page nobody scored says
            # nothing about its confidence rather than claiming 0.0 or 1.0.
            if page.confidence is not None:
                result["pages"][page_id]["confidence"] = page.confidence
            if page.classification_reason:
                result["pages"][page_id]["classification_reason"] = (
                    page.classification_reason
                )
            if page.classification_candidates:
                result["pages"][page_id]["classification_candidates"] = (
                    page.classification_candidates
                )
            # Omitted when absent so payloads from before this existed — and
            # pages that genuinely produced no boundary signal — are unchanged.
            if page.document_boundary:
                result["pages"][page_id]["document_boundary"] = page.document_boundary
            if page.review_image_uri:
                result["pages"][page_id]["review_image_uri"] = page.review_image_uri

        # Convert sections
        result["sections"] = []
        for section in self.sections:
            section_dict = {
                "section_id": section.section_id,
                "classification": section.classification,
                "page_ids": section.page_ids,
                "extraction_result_uri": section.extraction_result_uri,
                "confidence_threshold_alerts": section.confidence_threshold_alerts,
            }
            if section.confidence_alert_total is not None:
                section_dict["confidence_alert_total"] = section.confidence_alert_total
            if section.missing_required_fields:
                section_dict["missing_required_fields"] = (
                    section.missing_required_fields
                )
            if section.missing_required_total is not None:
                section_dict["missing_required_total"] = section.missing_required_total
            # Same convention as the pages above: omitted when not scored.
            if section.confidence is not None:
                section_dict["confidence"] = section.confidence
            if section.attributes:
                section_dict["attributes"] = section.attributes
            if section.processing_issues:
                section_dict["processing_issues"] = [
                    pi.to_dict() for pi in section.processing_issues
                ]
            # Only emit exclusion fields when set to keep output compact
            # and backward-compatible with existing consumers.
            if section.excluded:
                section_dict["excluded"] = True
                if section.exclusion_reason:
                    section_dict["exclusion_reason"] = section.exclusion_reason
            # Same convention: omit when undetermined (0) so existing payloads
            # are byte-identical.
            if section.instance_count:
                section_dict["instance_count"] = section.instance_count
            if section.blueprint_unscored:
                section_dict["blueprint_unscored"] = True
            result["sections"].append(section_dict)

        # Add rule_validation_result if present (optional)
        if self.rule_validation_result:
            result["rule_validation_result"] = {
                "request_id": self.rule_validation_result.request_id,
                "summary": self.rule_validation_result.summary,
                "section_results": self.rule_validation_result.section_results,
                "metadata": self.rule_validation_result.metadata,
                "output_uri": self.rule_validation_result.output_uri,
                "errors": self.rule_validation_result.errors,
                "matched_policy_types": self.rule_validation_result.matched_policy_types,
                "matched_page_ids": self.rule_validation_result.matched_page_ids,
            }

        # Add the malware-scan verdict when there is one. Emitted only when set,
        # so a document from a stack with scanning DISABLED serialises exactly as
        # it did before — which matters because this dict is what the compressed
        # working-bucket payload and every SQS message carry.
        if self.malware_scan_status:
            result["malware_scan_status"] = self.malware_scan_status
        if self.malware_scan_result:
            result["malware_scan_result"] = self.malware_scan_result
        if self.malware_scan_threat:
            result["malware_scan_threat"] = self.malware_scan_threat
        if self.malware_scan_reasons:
            result["malware_scan_reasons"] = list(self.malware_scan_reasons)
        if self.malware_scan_time:
            result["malware_scan_time"] = self.malware_scan_time
        if self.malware_scan_version_id:
            result["malware_scan_version_id"] = self.malware_scan_version_id
        if self.malware_aborted_before_verdict:
            result["malware_aborted_before_verdict"] = True
        # Only when there are any, so a document no questionnaire queue reviewed
        # serialises exactly as it always did.
        if self.review_results:
            result["review_results"] = [dict(r) for r in self.review_results]

        # Add HITL metadata if it has any values
        if self.hitl_metadata:
            result["hitl_metadata"] = [
                metadata.to_dict() for metadata in self.hitl_metadata
            ]

        # Add Review Status fields
        if self.hitl_status:
            result["hitl_status"] = self.hitl_status
        if self.hitl_triggered:
            result["hitl_triggered"] = self.hitl_triggered
        if self.hitl_sections_pending:
            result["hitl_sections_pending"] = self.hitl_sections_pending
        if self.hitl_sections_completed:
            result["hitl_sections_completed"] = self.hitl_sections_completed

        return result

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Document":
        """Create a Document from a dictionary representation."""
        document = cls(
            id=data.get("id", data.get("input_key")),
            input_bucket=data.get("input_bucket"),
            input_key=data.get("input_key"),
            output_bucket=data.get("output_bucket"),
            num_pages=int(data.get("num_pages", 0)),  # Ensure num_pages is integer
            initial_event_time=data.get("initial_event_time"),
            queued_time=data.get("queued_time"),
            start_time=data.get("start_time"),
            completion_time=data.get("completion_time"),
            workflow_execution_arn=data.get("workflow_execution_arn"),
            evaluation_status=data.get("evaluation_status"),
            evaluation_report_uri=data.get("evaluation_report_uri"),
            evaluation_results_uri=data.get("evaluation_results_uri"),
            summary_report_uri=data.get("summary_report_uri"),
            metering=data.get("metering", {}),
            metering_baseline=data.get("metering_baseline", {}) or {},
            # `or {}` so an absent key and an explicit null both read back as the
            # empty dict the field defaults to.
            metadata=data.get("metadata") or {},
            trace_id=data.get("trace_id"),
            config_version=data.get("config_version"),
            config_revision=coerce_revision(data.get("config_revision")),
            config_source=data.get("config_source"),
            config_mapping_prefix=data.get("config_mapping_prefix"),
            config_assignment_error=data.get("config_assignment_error"),
            config_overrides=coerce_config_overrides(data.get("config_overrides")),
            submission_source=data.get("submission_source"),
            test_set_id=data.get("test_set_id"),
            forced_document_class=data.get("forced_document_class"),
            forced_sections=data.get("forced_sections"),
            attributes=dict(data.get("attributes") or {}),
            errors=data.get("errors", []),
        )

        # Convert status from string to enum
        if "status" in data:
            try:
                document.status = Status(data["status"])
            except ValueError:
                # If the status isn't a valid enum value, use QUEUED as default
                document.status = Status.QUEUED

        # Convert pages
        pages_data = data.get("pages", {})
        for page_id, page_data in pages_data.items():
            document.pages[page_id] = Page(
                page_id=page_id,
                image_uri=page_data.get("image_uri"),
                raw_text_uri=page_data.get("raw_text_uri"),
                parsed_text_uri=page_data.get("parsed_text_uri"),
                text_confidence_uri=page_data.get("text_confidence_uri"),
                ocr_page_data_uri=page_data.get("ocr_page_data_uri"),
                classification=page_data.get("classification"),
                # Absent => not scored (None), NOT a presumed 0.0.
                confidence=page_data.get("confidence"),
                tables=page_data.get("tables", []),
                forms=page_data.get("forms", {}),
                classification_reason=page_data.get("classification_reason"),
                classification_candidates=page_data.get("classification_candidates"),
                document_boundary=page_data.get("document_boundary"),
                review_image_uri=page_data.get("review_image_uri") or None,
            )

        # Convert sections
        sections_data = data.get("sections", [])
        for section_data in sections_data:
            document.sections.append(
                Section(
                    section_id=section_data.get("section_id"),
                    classification=section_data.get("classification"),
                    confidence=section_data.get("confidence"),
                    page_ids=section_data.get("page_ids", []),
                    extraction_result_uri=section_data.get("extraction_result_uri"),
                    attributes=section_data.get("attributes"),
                    confidence_threshold_alerts=section_data.get(
                        "confidence_threshold_alerts", []
                    ),
                    confidence_alert_total=_optional_int(
                        section_data.get("confidence_alert_total")
                    ),
                    missing_required_fields=list(
                        section_data.get("missing_required_fields") or []
                    ),
                    missing_required_total=_optional_int(
                        section_data.get("missing_required_total")
                    ),
                    processing_issues=[
                        ProcessingIssue.from_dict(pi)
                        for pi in section_data.get("processing_issues", [])
                        if isinstance(pi, dict)
                    ],
                    excluded=bool(section_data.get("excluded", False)),
                    exclusion_reason=section_data.get("exclusion_reason"),
                    instance_count=int(section_data.get("instance_count") or 0),
                    blueprint_unscored=bool(
                        section_data.get("blueprint_unscored", False)
                    ),
                )
            )

        # Restore any document-level processing issues (section-level ones are
        # restored on each Section above).
        document.processing_issues = [
            ProcessingIssue.from_dict(pi)
            for pi in data.get("processing_issues", [])
            if isinstance(pi, dict)
        ]

        # Malware-scan verdict. `or []` on the reasons so an absent key and an
        # explicit empty list both read back as "no reasons", which is the same
        # statement for this field — unlike the HITL review lists below, where the
        # two differ.
        document.malware_scan_status = data.get("malware_scan_status")
        document.malware_scan_result = data.get("malware_scan_result")
        document.malware_scan_threat = data.get("malware_scan_threat")
        document.malware_scan_reasons = list(data.get("malware_scan_reasons") or [])
        document.malware_scan_time = data.get("malware_scan_time")
        document.malware_scan_version_id = data.get("malware_scan_version_id")
        document.malware_aborted_before_verdict = bool(
            data.get("malware_aborted_before_verdict", False)
        )
        document.review_results = [
            {"queue": str(r["queue"]), "cycle_id": str(r["cycle_id"])}
            for r in (data.get("review_results") or [])
            if isinstance(r, dict) and r.get("queue") and r.get("cycle_id")
        ]

        # Convert HITL metadata if present
        hitl_metadata_data = data.get("hitl_metadata", [])
        for metadata_item in hitl_metadata_data:
            document.hitl_metadata.append(HitlMetadata.from_dict(metadata_item))

        # Convert Review Status fields
        document.hitl_status = data.get("hitl_status")
        document.hitl_triggered = data.get("hitl_triggered", False)
        # `or None`, so BOTH an absent key and an explicit empty list read back as
        # "this payload says nothing about the review lists". Neither can mean "no
        # sections pending" here: `to_dict` omits an empty list, so no first-party
        # payload can carry one, and the payloads that can are hand-built — a
        # feature hook's `updatedDocument` is validated against an immutable-field
        # list rather than a key allowlist, so a hook that spells out the whole
        # document may include `"hitl_sections_pending": []` as boilerplate. Taking
        # that literally would let it clear the review list of a document actually
        # under review. Clearing is reserved for an in-process assignment; see the
        # field declarations above (#1214).
        document.hitl_sections_pending = data.get("hitl_sections_pending") or None
        document.hitl_sections_completed = data.get("hitl_sections_completed") or None

        # Restore confidence alert count
        document.confidence_alert_count = int(data.get("confidence_alert_count", 0))
        document.missing_required_field_count = int(
            data.get("missing_required_field_count") or 0
        )

        # Convert rule_validation_result if present (optional)
        if "rule_validation_result" in data:
            rv_data = data["rule_validation_result"]
            document.rule_validation_result = RuleValidationResult(
                request_id=rv_data.get("request_id"),
                summary=rv_data.get("summary"),
                section_results=rv_data.get("section_results"),
                metadata=rv_data.get("metadata"),
                output_uri=rv_data.get("output_uri"),
                errors=rv_data.get("errors"),
                matched_policy_types=rv_data.get("matched_policy_types"),
                matched_page_ids=rv_data.get("matched_page_ids"),
            )

        return document

    @classmethod
    def from_s3_event(
        cls,
        event: Dict[str, Any],
        output_bucket: str,
        *,
        read_attributes: bool = True,
    ) -> "Document":
        """Create a Document from an S3 event.

        Reads the object's user metadata, including caller-supplied attributes
        (``idp-attr-*`` and the ``idp-attributes-uri`` sidecar; see
        :mod:`idp_common.document_attributes`). An attribute that breaks a rule is
        dropped and a ``ingest_attributes_dropped`` warning is recorded on the
        document. ``read_attributes=False`` skips them, for a caller that already
        holds the snapshot taken at the original intake.
        """
        import logging

        from idp_common import document_attributes

        logger = logging.getLogger(__name__)

        input_bucket = event.get("detail", {}).get("bucket", {}).get("name", "")
        input_key = event.get("detail", {}).get("object", {}).get("key", "")
        initial_event_time = event.get("time", "")

        # Read S3 metadata to get configuration version if available
        config_version = None
        config_revision = None
        submission_source = None
        test_set_id = None
        forced_document_class = None
        forced_sections = None
        attribute_intake = None
        try:
            import boto3

            s3_client = boto3.client("s3", config=S3_RETRY_CONFIG)
            response = s3_client.head_object(Bucket=input_bucket, Key=input_key)
            metadata = response.get("Metadata", {})
            # Attribute VALUES are never logged: an account or claim number can be
            # personal data. Their names stay visible so a missing one is debuggable.
            logger.info(
                f"S3 metadata for {input_key}: "
                f"{document_attributes.loggable_metadata(metadata)}"
            )
            config_version = metadata.get("config-version")
            config_revision = coerce_revision(metadata.get("config-revision"))
            if config_version:
                logger.info(
                    f"Found config version in S3 metadata: {config_version}"
                    + (f" r{config_revision}" if config_revision else "")
                )
            else:
                logger.info(f"No config-version found in metadata for {input_key}")
            submission_source = metadata.get("submission-source")
            test_set_id = metadata.get("test-set-id")
            forced_document_class = metadata.get("document-class")
            # Decoded and validated where it is applied, at classification, so a
            # malformed value fails the document there instead of here.
            forced_sections = metadata.get("document-sections")
            if forced_sections:
                logger.info(
                    f"Document {input_key} carries a forced section grouping; "
                    "classification will be skipped"
                )
            if forced_document_class:
                logger.info(
                    f"Document {input_key} carries a forced class "
                    f"'{forced_document_class}'; classification will be skipped"
                )
            if submission_source:
                logger.info(
                    f"Document {input_key} submitted by {submission_source}"
                    + (f" for test set {test_set_id}" if test_set_id else "")
                )
            # Last, after every control key has been read, so nothing a caller put
            # in its attributes can cost the document its configuration pin.
            # read_object_attributes does not raise for bad input.
            if read_attributes:
                attribute_intake = document_attributes.read_object_attributes(
                    metadata, input_bucket, s3_client, document_key=input_key
                )
        except Exception as e:
            logger.warning(f"Could not read S3 metadata for {input_key}: {e}")

        document = cls(
            id=input_key,
            input_bucket=input_bucket,
            input_key=input_key,
            output_bucket=output_bucket,
            initial_event_time=initial_event_time,
            status=Status.QUEUED,
            config_version=config_version,  # Add config version to document
            config_revision=config_revision,
            submission_source=submission_source,
            test_set_id=test_set_id,
            forced_document_class=forced_document_class,
            forced_sections=forced_sections,
        )
        if attribute_intake is not None:
            document.attributes = attribute_intake.attributes
            if attribute_intake.dropped:
                logger.warning(
                    f"Dropped {len(attribute_intake.dropped)} invalid document "
                    f"attribute(s) for {input_key}: "
                    + "; ".join(f"{k}: {why}" for k, why in attribute_intake.dropped)
                )
                document.processing_issues.append(
                    attributes_dropped_issue(attribute_intake.dropped)
                )
        return document

    def to_json(self) -> str:
        """Convert document to JSON string."""
        return json.dumps(self.to_dict(), default=str)

    @classmethod
    def from_json(cls, json_str: str) -> "Document":
        """Create a Document from a JSON string."""
        data = json.loads(json_str)
        return cls.from_dict(data)

    @classmethod
    def from_s3(cls, bucket: str, input_key: str) -> "Document":
        """
        Create a Document from baseline results stored in S3.

        This method loads page and section result.json files from the specified
        S3 bucket with the given input_key prefix.

        Args:
            bucket: The S3 bucket containing baseline results
            input_key: The document key (used as prefix for finding baseline files)

        Returns:
            A Document instance populated with data from baseline files
        """
        import logging

        import boto3

        from idp_common.s3 import get_json_content
        from idp_common.utils import build_s3_uri
        from idp_common.utils.transient_errors import reraise_if_transient

        logger = logging.getLogger(__name__)
        s3_client = boto3.client("s3", config=S3_RETRY_CONFIG)

        # Create a basic document structure
        document = cls(
            id=input_key,
            input_key=input_key,
            output_bucket=bucket,
            status=Status.COMPLETED,
        )

        # List all objects with the given prefix to find pages and sections
        prefix = f"{input_key}/"
        logger.info(f"Listing objects in {bucket} with prefix {prefix}")

        try:
            # List pages first
            pages_prefix = f"{prefix}pages/"
            paginator = s3_client.get_paginator("list_objects_v2")
            page_dirs = set()

            # Find all page directories
            for page in paginator.paginate(
                Bucket=bucket, Prefix=pages_prefix, Delimiter="/"
            ):
                for prefix_item in page.get("CommonPrefixes", []):
                    page_dir = prefix_item.get("Prefix")
                    page_id = page_dir.split("/")[-2]  # Extract page ID from path
                    page_dirs.add((page_id, page_dir))

            # Process each page directory in page-ID order. ``page_dirs`` is a
            # set, and string hashing is randomised per process, so iterating
            # it directly gave a different page and section order in each
            # Lambda process - and with it a different order of the per-packet
            # section details and of the sums behind the grouping scores
            # (#2133).
            for page_id, page_dir in sorted(page_dirs, key=_directory_id_order):
                result_key = f"{page_dir}result.json"

                try:
                    # Check if result.json exists
                    s3_client.head_object(Bucket=bucket, Key=result_key)

                    # Load page data from result.json
                    result_uri = build_s3_uri(bucket, result_key)
                    page_data = get_json_content(result_uri)

                    # Create image and raw text URIs
                    image_uri = build_s3_uri(bucket, f"{page_dir}image.jpg")
                    raw_text_uri = build_s3_uri(bucket, f"{page_dir}rawText.json")

                    # Add page to document
                    document.pages[page_id] = Page(
                        page_id=page_id,
                        image_uri=image_uri,
                        raw_text_uri=raw_text_uri,
                        parsed_text_uri=result_uri,
                        classification=page_data.get("classification"),
                        confidence=page_data.get("confidence"),
                        tables=page_data.get("tables", []),
                        forms=page_data.get("forms", {}),
                        classification_reason=page_data.get("classification_reason"),
                    )

                except Exception as e:
                    # A missing or malformed result.json drops this entry, but a
                    # throttled, 5xx or timed-out read must not: a baseline with a
                    # section silently missing scores that section's fields as
                    # misses, and one with every section missing reads as "no
                    # baseline". Let the evaluation retry instead (#2129).
                    reraise_if_transient(e, where="evaluation")
                    logger.warning(f"Error loading page {page_id}: {str(e)}")

            # Update document with number of pages
            document.num_pages = len(document.pages)

            # Now list sections
            sections_prefix = f"{prefix}sections/"
            section_dirs = set()

            # Find all section directories
            for section_page in paginator.paginate(
                Bucket=bucket, Prefix=sections_prefix, Delimiter="/"
            ):
                for prefix_item in section_page.get("CommonPrefixes", []):
                    section_dir = prefix_item.get("Prefix")
                    section_id = section_dir.split("/")[
                        -2
                    ]  # Extract section ID from path
                    section_dirs.add((section_id, section_dir))

            # Process each section directory in section-ID order (see pages).
            for section_id, section_dir in sorted(
                section_dirs, key=_directory_id_order
            ):
                result_key = f"{section_dir}result.json"

                try:
                    # Check if result.json exists
                    s3_client.head_object(Bucket=bucket, Key=result_key)

                    # Load section data from result.json
                    result_uri = build_s3_uri(bucket, result_key)
                    section_data = get_json_content(result_uri)

                    # Get section attributes if they exist in the result
                    attributes = section_data.get("attributes", section_data)

                    # Determine page IDs for this section based on classification
                    # If not available in section_data, we'll try to infer from page classifications
                    section_classification = section_data.get("classification")
                    page_ids = section_data.get("page_ids", [])

                    # If page_ids not found in section data, try to infer from pages
                    if not page_ids and section_classification:
                        for page_id, page in document.pages.items():
                            if page.classification == section_classification:
                                page_ids.append(page_id)

                    # If section_id is numeric, match it to page_id
                    if not page_ids and section_id.isdigit():
                        if section_id in document.pages:
                            page_ids = [section_id]

                    # Add section to document
                    document.sections.append(
                        Section(
                            section_id=section_id,
                            classification=section_classification,
                            confidence=section_data.get("confidence"),
                            page_ids=page_ids,
                            extraction_result_uri=result_uri,
                            attributes=attributes,
                        )
                    )

                except Exception as e:
                    # Transient reads propagate; see the page loop above (#2129).
                    reraise_if_transient(e, where="evaluation")
                    logger.warning(f"Error loading section {section_id}: {str(e)}")

            return document

        except Exception as e:
            logger.error(f"Error building document from S3: {str(e)}")
            raise

    def compress(self, bucket: str, step_name: str = "processing") -> Dict[str, Any]:
        """
        Store full document in S3 and return lightweight wrapper for Step Functions.

        Args:
            bucket: S3 bucket to store the full document
            step_name: Name of the processing step (for unique S3 key)

        Returns:
            Lightweight wrapper containing essential fields and section IDs for Map step
        """
        import logging

        import boto3

        logger = logging.getLogger(__name__)
        s3_client = boto3.client("s3", config=S3_RETRY_CONFIG)

        # Generate unique S3 key with timestamp
        timestamp = str(int(time.time() * 1000))  # milliseconds for uniqueness
        s3_key = f"compressed_documents/{self.id}/{timestamp}_{step_name}_state.json"

        try:
            # Store full document in S3
            full_document_json = self.to_json()
            s3_client.put_object(
                Bucket=bucket,
                Key=s3_key,
                Body=full_document_json,
                ContentType="application/json",
            )

            s3_uri = f"s3://{bucket}/{s3_key}"
            logger.info(f"Compressed document {self.id} to {s3_uri}")

            # Create lightweight wrapper with just section IDs for Map step
            # This significantly reduces payload size for large documents
            sections_for_map = [section.section_id for section in self.sections]

            return {
                "document_id": self.id,
                # The rest of the identity rides along so decompress() can
                # refuse a stored body that names another document.
                **{f: getattr(self, f) for f in DOCUMENT_IDENTITY_FIELDS},
                "s3_uri": s3_uri,
                "timestamp": timestamp,
                "status": self.status.value,
                "num_pages": self.num_pages,
                "sections": sections_for_map,  # For Step Functions Map state
                # config_version travels in the lightweight wrapper so consumers
                # that never decompress (e.g. the pipeline-hooks dispatcher) can
                # still honor the version the document was processed under.
                "config_version": self.config_version,
                "config_revision": self.config_revision,
                # Provenance rides along for the same reason: a consumer reading the
                # wrapper to decide what configuration to load should be able to say
                # where that configuration came from without decompressing.
                "config_source": self.config_source,
                "config_mapping_prefix": self.config_mapping_prefix,
                # The settings a routing rule changed for the run decide the
                # configuration too, so they ride along the same way, and the
                # dispatcher holds them to the run's (only when the run has a
                # value: None means a writer that does not know them).
                **(
                    {"config_overrides": dict(self.config_overrides)}
                    if self.config_overrides is not None
                    else {}
                ),
                "compressed": True,
                # The review result references ride in the wrapper too, so the
                # pipeline-hooks dispatcher can resolve them without
                # decompressing. References only, never answers: a run carries
                # a few dozen bytes per result whatever the results hold.
                **(
                    {"review_results": [dict(r) for r in self.review_results]}
                    if self.review_results
                    else {}
                ),
            }

        except Exception as e:
            logger.error(f"Error compressing document {self.id}: {str(e)}")
            raise

    @classmethod
    def decompress(cls, bucket: str, compressed_data: Dict[str, Any]) -> "Document":
        """
        Restore full Document from S3 using compressed wrapper data.

        Args:
            bucket: S3 bucket containing the compressed document
            compressed_data: Lightweight wrapper from compress() method

        Returns:
            Full Document object with all content restored
        """
        import logging

        import boto3

        from idp_common.utils import parse_s3_uri

        logger = logging.getLogger(__name__)
        s3_client = boto3.client("s3", config=S3_RETRY_CONFIG)

        try:
            # Extract S3 key from URI
            s3_uri = compressed_data.get("s3_uri")
            if not s3_uri:
                raise ValueError("No s3_uri found in compressed data")

            _, s3_key = parse_s3_uri(s3_uri)

            # Retrieve full document from S3
            response = s3_client.get_object(Bucket=bucket, Key=s3_key)
            document_json = response["Body"].read().decode("utf-8")

            # Restore full document
            document = cls.from_json(document_json)
            # The body must be the document the wrapper names. Whoever wrote the
            # reference (a step, or a pipeline hook that stored a body itself),
            # every later step keys the tracking row, the input it reads and the
            # outputs it writes off this identity. A wrapper written before
            # compress() carried a field is checked on the fields it has.
            identity = {"document_id": "id"}
            identity.update({f: f for f in DOCUMENT_IDENTITY_FIELDS})
            for wrapper_key, attr in identity.items():
                if wrapper_key not in compressed_data:
                    continue
                expected = _identity_value(compressed_data[wrapper_key])
                stored = _identity_value(getattr(document, attr))
                if expected != stored:
                    raise ValueError(
                        f"Compressed document {s3_uri} does not match its "
                        f"reference: {wrapper_key} is {stored!r} in the stored "
                        f"document and {expected!r} in the reference"
                    )
            # The review result references a run carries are the wrapper's: the
            # pipeline-hooks dispatcher holds them to the run's own whatever a
            # hook wrote into the body, so the body is never the authority. A
            # wrapper without the key carries none.
            document.review_results = [
                {"queue": str(r["queue"]), "cycle_id": str(r["cycle_id"])}
                for r in (compressed_data.get("review_results") or [])
                if isinstance(r, dict) and r.get("queue") and r.get("cycle_id")
            ]
            # The profile and revision the run processes under are the wrapper's
            # too, for the same reason, when the wrapper carries them. A wrapper
            # without them keeps the body's.
            if "config_version" in compressed_data:
                document.config_version = compressed_data["config_version"]
            if "config_revision" in compressed_data:
                document.config_revision = coerce_revision(
                    compressed_data["config_revision"]
                )
            # The run's overrides as well: a hook's body does not set them.
            if "config_overrides" in compressed_data:
                document.config_overrides = coerce_config_overrides(
                    compressed_data["config_overrides"]
                )

            logger.info(f"Decompressed document {document.id} from {s3_uri}")
            return document

        except Exception as e:
            logger.error(f"Error decompressing document: {str(e)}")
            raise

    @classmethod
    def from_compressed_or_dict(cls, data, bucket=None):
        """
        Create a Document from either compressed data or a regular dict.

        Args:
            data: Either a compressed document reference or a regular document dict
            bucket: S3 bucket name (required if data is compressed)

        Returns:
            Document: The document instance
        """
        if isinstance(data, dict) and data.get("compressed") is True:
            if not bucket:
                raise ValueError("Bucket required for decompressing document")
            return cls.decompress(bucket, data)
        else:
            return cls.from_dict(data)

    @classmethod
    def load_document(cls, event_data, working_bucket, logger=None):
        """
        Utility method to handle document input from Lambda events.
        Automatically handles both compressed and uncompressed documents.

        Args:
            event_data: The document data from the Lambda event
            working_bucket: S3 bucket for decompression
            logger: Optional logger for debug messages

        Returns:
            Document: The document instance
        """
        if isinstance(event_data, dict) and event_data.get("compressed") is True:
            if logger:
                logger.info("Decompressed document from S3")
            return cls.decompress(working_bucket, event_data)
        else:
            if logger:
                logger.info("Loaded uncompressed document")
            return cls.from_dict(event_data)

    def serialize_document(
        self, working_bucket, step_name, logger=None, size_threshold_kb=0
    ):
        """
        Utility method to prepare document output for Lambda responses.
        Automatically compresses documents and returns appropriate response format.

        Args:
            working_bucket: S3 bucket for compression
            step_name: Name of the processing step (for S3 key generation)
            logger: Optional logger for debug messages
            size_threshold_kb: Size threshold in KB for compression (default 0KB - always compress)

        Returns:
            dict: Response data with either compressed reference or document dict
        """
        document_json = json.dumps(self.to_dict(), default=str)
        document_size = len(document_json.encode("utf-8"))
        threshold_bytes = size_threshold_kb * 1024

        if logger:
            logger.info(f"Document size after {step_name}: {document_size} bytes")

        # Compress if document is larger than threshold (default 0KB means always compress)
        if working_bucket and document_size > threshold_bytes:
            if logger:
                logger.info(
                    f"Document size ({document_size} bytes) exceeds {size_threshold_kb}KB threshold, compressing to S3"
                )
            compressed_data = self.compress(working_bucket, step_name)
            return compressed_data
        else:
            if logger:
                logger.info(
                    f"Document size ({document_size} bytes) is under {size_threshold_kb}KB threshold, returning as JSON"
                )
            return self.to_dict()
