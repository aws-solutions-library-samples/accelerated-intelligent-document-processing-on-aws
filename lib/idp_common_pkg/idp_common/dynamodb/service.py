# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
DynamoDB service for handling document operations directly.

This module provides the DocumentDynamoDBService class for managing document
storage and retrieval through direct DynamoDB operations, bypassing AppSync.
"""

import datetime
import json
import logging
import re
import time
import uuid
from decimal import Decimal
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Sequence,
    Tuple,
)

from botocore.exceptions import BotoCoreError, ClientError

from idp_common import testrun_documents
from idp_common.dynamodb.client import (
    CONDITIONAL_CHECK_FAILED,
    DynamoDBClient,
    DynamoDBError,
)
from idp_common.dynamodb.ttl import calculate_ttl
from idp_common.models import (
    Document,
    Page,
    Section,
    Status,
    coerce_config_overrides,
    coerce_revision,
    deserialize_issue_list,
    serialize_issue_list,
    shorten_class_reasons,
)
from idp_common.review_queues.statuses import LEGACY_PENDING
from idp_common.stored_pages import (
    PAGES_ATTRIBUTE,
    PAGES_COMPRESSED_ATTRIBUTE,
    PAGES_STORED_ATTRIBUTES,
    REVIEW_HISTORY_ATTRIBUTE,
    REVIEW_HISTORY_COMPRESSED_ATTRIBUTE,
    UNWRITTEN_ATTRIBUTES_RESERVE,
    append_review_history_entries,
    expand_stored_pages,
    expand_stored_review_history,
    is_item_size_error,
    pack_pages,
    pack_review_history,
    page_list_budget,
    stored_pages,
    updated_attributes_size,
)
from idp_common.utils import cumulative_metering, merge_metering_data

logger = logging.getLogger(__name__)

# REVIEW_HISTORY_ATTRIBUTE, imported above, is the tracking-row attribute holding
# a document's review history: the legacy review's records, and an entry for each
# reprocess that superseded a finished review (``idp_common.run_plan.reprocess``).
# A long history is folded into REVIEW_HISTORY_COMPRESSED_ATTRIBUTE; see
# ``idp_common.stored_pages``.

#: What ``read_review_record`` reads: the history, who finished the last review,
#: and the queue cycle it was.
REVIEW_RECORD_ATTRIBUTES = (
    REVIEW_HISTORY_ATTRIBUTE,
    REVIEW_HISTORY_COMPRESSED_ATTRIBUTE,
    "HITLStatus",
    "HITLReviewedBy",
    "HITLReviewedByEmail",
    "ReviewCycleId",
    "ReviewQueue",
)

#: Tracking-row attribute holding the usage of step attempts that failed
#: transiently and were retried, which ``Metering`` cannot keep (#2155). See
#: ``DocumentDynamoDBService.record_failed_attempt_usage``.
FAILED_ATTEMPT_METERING_ATTRIBUTE = "FailedAttemptMetering"
#: The tracking row's references to the review results of the document's current
#: processing: a list of ``{Queue, CycleId}``, oldest first (issue #1980).
REVIEW_RESULTS_ATTRIBUTE = "ReviewResults"


def review_results_from_item(item: Dict[str, Any]) -> List[Dict[str, str]]:
    """The review result references a tracking row holds, oldest first."""
    refs = []
    for entry in item.get(REVIEW_RESULTS_ATTRIBUTE) or []:
        if isinstance(entry, dict) and entry.get("Queue") and entry.get("CycleId"):
            refs.append(
                {"queue": str(entry["Queue"]), "cycle_id": str(entry["CycleId"])}
            )
    return refs


_FAILED_ATTEMPT_KEY_SEPARATOR = "|"


def failed_attempt_key(execution_arn: str, attempt_id: str) -> str:
    """The ``FailedAttemptMetering`` map key of one attempt of one execution."""
    return f"{execution_arn}{_FAILED_ATTEMPT_KEY_SEPARATOR}{attempt_id}"


#: How long another execution's failed-attempt entries are kept before a tracker
#: invocation for a different execution removes them. Removal is only housekeeping
#: (it stops the map growing with every reprocess), and an entry younger than this
#: may belong to an execution still running, or one whose completion event
#: EventBridge is still retrying (for up to 24 hours), whose tracker has yet to
#: read it. Seven days is well past both for any execution that does not sit on a
#: failed attempt for a week.
STALE_FAILED_ATTEMPT_SECONDS = 7 * 24 * 3600


class FailedAttemptUsage(NamedTuple):
    """One execution's failed-attempt usage, read from the tracking row."""

    #: The usage of every failed attempt of the execution, summed.
    metering: Dict[str, Any]
    #: The map keys that usage came from.
    keys: List[str]
    #: Keys of other executions old enough to remove (``STALE_FAILED_ATTEMPT_SECONDS``)
    stale_keys: List[str]


def failed_attempt_entry(metering: Dict[str, Any], recorded_at: float) -> str:
    """The stored value of one failed attempt: its usage and when it was recorded."""
    return json.dumps(
        {"recordedAt": int(recorded_at), "metering": metering}, default=str
    )


def summarize_failed_attempts(
    entries: Mapping[str, Any], execution_arn: str, now: float
) -> FailedAttemptUsage:
    """Sum the ``FailedAttemptMetering`` entries that belong to ``execution_arn``.

    Another execution's entry is listed as stale only when it was recorded more
    than ``STALE_FAILED_ATTEMPT_SECONDS`` before ``now``, so a tracker invocation
    for one execution cannot remove an entry another execution's tracker still
    has to read. An entry whose key or value cannot be read is stale.
    """
    total: Dict[str, Any] = {}
    keys: List[str] = []
    stale_keys: List[str] = []
    for entry_key, raw in entries.items():
        arn, separator, _attempt = str(entry_key).rpartition(
            _FAILED_ATTEMPT_KEY_SEPARATOR
        )
        try:
            value = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            value = None
        if not isinstance(value, dict) or not isinstance(value.get("metering"), dict):
            logger.warning(f"Unreadable failed-attempt usage under {entry_key}")
            stale_keys.append(entry_key)
            continue
        if not separator or arn != execution_arn:
            try:
                recorded_at = float(value.get("recordedAt"))
            except (TypeError, ValueError):
                recorded_at = 0.0
            if now - recorded_at > STALE_FAILED_ATTEMPT_SECONDS:
                stale_keys.append(entry_key)
            continue
        keys.append(entry_key)
        total = merge_metering_data(
            total, convert_decimals_to_native(value["metering"])
        )
    return FailedAttemptUsage(total, keys, stale_keys)


# TypeDateIndex hash-key values. A test-run document, by the shared rule
# (``testrun_documents.has_test_run_marker``: a ``TestSetId``, or a
# ``SubmissionSource`` of ``test-studio``), gets its own ItemType so it never
# appears in the production Document List, while staying efficiently queryable on
# its own; the readers that leave test-run documents out by partition (the
# Analytics agent's run list) must see every such row. Any other submission source,
# such as the PII anonymizer's redacted copies, is production work and is written
# as ``document``.
# ``testrun`` is the ItemType of the ``testrun#<id>`` record the test runner writes.
ITEM_TYPE_DOCUMENT = "document"
ITEM_TYPE_TEST_DOCUMENT = "test-document"
ITEM_TYPE_TEST_RUN = "testrun"

#: ``WorkflowStatus`` for each document status that ENDS a document's life.
#: The document service derives ``WorkflowStatus`` from ``ObjectStatus``, and the
#: UI and the test-set resolvers read it, so getting it wrong reports a finished
#: document as still running.
_TERMINAL_WORKFLOW_STATUS = {
    Status.COMPLETED: "SUCCEEDED",
    # Terminal and successful: a preprocessing hook produced a redacted copy that
    # is processed as its own document, which is the requested outcome rather
    # than a failure. `idp_sdk` classifies it in `SUCCESS_DOCUMENT_STATES` for the
    # same reason.
    Status.REDACTED_SUPERSEDED: "SUCCEEDED",
    Status.FAILED: "FAILED",
    Status.ABORTED: "ABORTED",
    # Terminal disposition reached by a successful finalize execution: a
    # reviewer rejected the document in a review queue. Not a processing
    # failure, so the workflow itself SUCCEEDED.
    Status.REJECTED: "SUCCEEDED",
    # Refused at the ingest malware gate. Terminal and not successful: no output
    # exists because the document was never admitted to the pipeline.
    Status.QUARANTINED: "FAILED",
    Status.MALWARE_SCAN_FAILED: "FAILED",
}

#: Every status a document passes THROUGH. Enumerated rather than reached by an
#: `else`, because the two sets together are what makes a newly added status
#: visible: this function used to answer "RUNNING" for anything it did not
#: recognise, so a terminal status nobody considered was stored as a document
#: still being worked on — and REDACTED_SUPERSEDED was already in exactly that
#: position. `MALWARE_SCANNING` is here because a document waiting on a scan
#: verdict has been accepted and will change again, even though no pipeline stage
#: is running for it.
_IN_FLIGHT_DOCUMENT_STATUSES = frozenset(
    {
        Status.PENDING_UPLOAD,
        Status.IN_PROGRESS,
        Status.MALWARE_SCANNING,
        Status.QUEUED,
        Status.RUNNING,
        Status.PREPROCESSING,
        Status.OCR,
        Status.CLASSIFYING,
        Status.EXTRACTING,
        Status.ASSESSING,
        Status.POSTPROCESSING,
        Status.HITL_IN_PROGRESS,
        Status.SUMMARIZING,
        Status.RULE_VALIDATION_POLICY_CLASSIFICATION,
        Status.RULE_VALIDATION,
        Status.RULE_VALIDATION_ORCHESTRATOR,
        Status.EVALUATING,
    }
)


def _workflow_status_for(status: Status) -> str:
    """Map a document status to the ``WorkflowStatus`` attribute to store.

    A status in neither table is a `Status` member added without deciding whether
    it ends a document's life. That is reported rather than raised — this is a
    derived display attribute, and failing a document's status write over it would
    turn a cosmetic omission into a stuck pipeline — so the caller still gets a
    usable answer and the log names the member to fix.
    """
    terminal = _TERMINAL_WORKFLOW_STATUS.get(status)
    if terminal is not None:
        return terminal
    if status not in _IN_FLIGHT_DOCUMENT_STATUSES:
        logger.warning(
            "Document status %s is in neither _TERMINAL_WORKFLOW_STATUS nor "
            "_IN_FLIGHT_DOCUMENT_STATUSES in idp_common/dynamodb/service.py; "
            "storing WorkflowStatus=RUNNING, which is wrong if it is terminal",
            getattr(status, "value", status),
        )
    return "RUNNING"


def convert_floats_to_decimal(obj):
    """
    Recursively convert float values to Decimal for DynamoDB compatibility.

    Args:
        obj: Object that may contain float values

    Returns:
        Object with floats converted to Decimal
    """
    if isinstance(obj, float):
        return Decimal(str(obj))
    elif isinstance(obj, dict):
        return {key: convert_floats_to_decimal(value) for key, value in obj.items()}
    elif isinstance(obj, list):
        return [convert_floats_to_decimal(item) for item in obj]
    else:
        return obj


#: One ``SET`` clause of the whole-document update: ``#Name = :Name``.
_SET_CLAUSE_RE = re.compile(r"^(#\w+) = (:\w+)$")
_PLACEHOLDER_RE = re.compile(r"[#:]\w+")


def _restrict_update(
    update_expression: str,
    names: Dict[str, str],
    values: Dict[str, Any],
    only: Sequence[str],
) -> tuple[str, Dict[str, str], Dict[str, Any]]:
    """The whole-document update cut down to the attributes in ``only``.

    The clauses that set or remove any other attribute are dropped, and so are
    the names and values only they used: DynamoDB refuses an update that
    declares a placeholder it does not use.

    Raises:
        ValueError: a ``SET`` clause is not ``#Name = :Name``, so which attribute
            it writes cannot be told; or nothing in ``only`` is written.
    """
    wanted = set(only)
    set_part, _, remove_part = update_expression.partition(" REMOVE ")
    sets = [c for c in set_part.removeprefix("SET ").split(", ") if c]
    removes = [r for r in remove_part.split(", ") if r]
    kept_sets = []
    for clause in sets:
        match = _SET_CLAUSE_RE.match(clause)
        if match is None:
            raise ValueError(f"cannot tell which attribute {clause!r} writes")
        if names.get(match.group(1)) in wanted:
            kept_sets.append(clause)
    kept_removes = [r for r in removes if names.get(r, r) in wanted]
    if not kept_sets:
        raise ValueError("the update writes none of the attributes named")
    expression = "SET " + ", ".join(kept_sets)
    if kept_removes:
        expression += " REMOVE " + ", ".join(kept_removes)
    used = set(_PLACEHOLDER_RE.findall(expression))
    return (
        expression,
        {k: v for k, v in names.items() if k in used},
        {k: v for k, v in values.items() if k in used},
    )


def convert_decimals_to_native(obj):
    """
    Recursively convert Decimal values to int or float for JSON serialization.

    Args:
        obj: Object that may contain Decimal values (e.g. from DynamoDB)

    Returns:
        Object with Decimals converted to int (if whole) or float
    """
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    elif isinstance(obj, dict):
        return {k: convert_decimals_to_native(v) for k, v in obj.items()}
    elif isinstance(obj, (list, tuple)):
        return [convert_decimals_to_native(i) for i in obj]
    return obj


def serialize_page_classification_signals(page: Any) -> Dict[str, Any]:
    """Serialize a Page's OPTIONAL classification signals for DynamoDB.

    Returns only the keys that have a value: ``ClassConfidence`` (the
    classifier's confidence in ``Class``, as a Decimal — DynamoDB rejects
    floats), ``ClassReason`` (the model's stated evidence) and ``Boundary``
    (the ``start``/``continue`` signal ``sectionSplitting: llm_determined``
    splits on). A page that produced none of them adds no attributes, so items
    stay byte-identical to what older code wrote.

    Named ``ClassConfidence`` rather than ``Confidence`` because a page item
    already carries ``TextConfidenceUri``, which is OCR confidence — a different
    measurement entirely. The prefix ties this one to the sibling ``Class``.

    Shared by the live doc item writer (update_document) and the run-record
    writer (create_document_run) so a version snapshot never carries fewer
    signals than the live document.
    """
    signals: Dict[str, Any] = {}
    if page.confidence is not None:
        signals["ClassConfidence"] = Decimal(str(float(page.confidence)))
    if getattr(page, "classification_reason", None):
        signals["ClassReason"] = page.classification_reason
    candidates = getattr(page, "classification_candidates", None)
    if candidates:
        # Ranked alternatives ("80% W-2, 15% 1099") from topk mode. Stored as a
        # list of maps rather than a JSON string so the UI can render it without
        # a parse step, mirroring ConfidenceThresholdAlerts.
        signals["ClassCandidates"] = [
            {
                "Class": str(candidate.get("class", "")),
                "Probability": Decimal(str(float(candidate.get("probability", 0.0)))),
            }
            for candidate in candidates
            if isinstance(candidate, dict) and candidate.get("class")
        ]
    if page.document_boundary:
        signals["Boundary"] = page.document_boundary
    return signals


def serialize_page_ocr_locations(page: Any) -> Dict[str, Any]:
    """Serialize where a Page's raw OCR response and OCR confidence live.

    ``TextUri`` holds the parsed text. Two more OCR outputs sit beside it and are
    read back when a document is rebuilt from the tracking item (Reprocess, Send
    back for reprocessing): ``TextConfidenceUri``, the per-line OCR confidence the
    confidence assessment and the table parser read, and ``RawTextUri``, the raw
    OCR response. Without them a rebuilt page had no confidence location and its
    raw location pointed at the parsed text, so the assessment ran with no OCR
    confidence at all (GitHub #2258).

    Returns only the keys the reader cannot recover by itself. The ``Pages``
    list is inline in the item and uncapped, and the item has DynamoDB's
    409,600-byte ceiling (see the alert caps below), so a location is omitted
    when it is the OCR step's own sibling of ``TextUri``
    (``_sibling_ocr_output``), which ``get_document`` derives. That is every page
    the standard OCR path writes, so those items stay byte-identical to what
    older code wrote. What is stored is what the derivation cannot reach: a
    location in another layout, such as Blueprint mode's raw ``result.json`` beside
    ``parsedResult.json``, or a confidence location replaced after OCR.
    ``RawTextUri`` is also omitted when it equals ``TextUri``; for a ``TextUri``
    in the OCR layout the reader then returns the derived ``rawText.json``, not
    ``TextUri``, which is the OCR step's raw location.

    Shared by the live doc item writer (update_document) and the run-record
    writer (create_document_run), as ``serialize_page_classification_signals``
    is.
    """
    locations: Dict[str, Any] = {}
    text_uri = page.parsed_text_uri or page.raw_text_uri
    page_id = page.page_id
    if page.text_confidence_uri and page.text_confidence_uri != _sibling_ocr_output(
        text_uri, page_id, "textConfidence.json"
    ):
        locations["TextConfidenceUri"] = page.text_confidence_uri
    if (
        page.raw_text_uri
        and page.raw_text_uri != text_uri
        and page.raw_text_uri != _sibling_ocr_output(text_uri, page_id, "rawText.json")
    ):
        locations["RawTextUri"] = page.raw_text_uri
    # The image reviewers see in place of ImageUri, when a hook set one; omitted
    # otherwise, so every other page's item is unchanged.
    if getattr(page, "review_image_uri", None):
        locations["ReviewImageUri"] = page.review_image_uri
    return locations


#: The page-output layout every OCR backend writes (``OcrService``):
#: ``<prefix>/pages/<page id>/result.json`` (parsed text) beside
#: ``rawText.json`` and ``textConfidence.json``.
_OCR_PARSED_TEXT_URI = re.compile(
    r"^(?P<dir>s3://.+/pages/(?P<page>[^/]+)/)result\.json$"
)


def _sibling_ocr_output(text_uri: Any, page_id: str, filename: str) -> Optional[str]:
    """The OCR output ``filename`` beside a page's parsed text, or ``None``.

    This is how a standard OCR page's confidence and raw locations are read,
    for every row and not only old ones: ``serialize_page_ocr_locations``
    stores neither when they are these siblings, so removing this derivation
    would leave every such page without them again (#2258). Derived only when
    ``text_uri`` has the OCR step's own layout for this page id, so a location
    written by anything else (Blueprint mode stores ``parsedResult.json``) is never
    guessed at.
    """
    if not isinstance(text_uri, str):
        return None
    match = _OCR_PARSED_TEXT_URI.match(text_uri)
    if not match or match.group("page") != str(page_id):
        return None
    return f"{match.group('dir')}{filename}"


# Confidence alerts are stored INLINE in the tracking item, and EVERY section's
# alerts live in the same item's `Sections` list, so the list is bounded here or
# not at all. Unbounded, it can push the item past DynamoDB's 409,600-byte
# ceiling — at which point the write fails and the document is left with no
# result at all, which is how two production documents were lost (#814). That
# case was duplication and was fixed by deduping; these caps address the part
# dedupe cannot touch: per-row alerts carry a row index, are legitimately
# distinct, and are exempt from the collapse (their indexes are slice-local,
# #813). A wide table with many sub-threshold cells reaches the same ceiling with
# no duplication at all — 512 rows x 8 columns is ~4,096 alerts, ~450 KB at the
# ~110 bytes a serialized alert occupies (#821).
#
# Nothing is lost that cannot be recovered: this list is a DERIVED convenience
# copy. Every field's confidence and threshold is in `explainability_info` in the
# extraction result on S3, and the Web UI's own count already prefers that data,
# falling back to this list only when it is absent
# (`confidence-alerts-utils.ts::getDocumentConfidenceAlertCount`).
#
# Two layers, because the writers see different things. `update_document_section`
# writes ONE section atomically (`SET Sections[i] = :section`), so it cannot
# fair-share the budget across sections — the per-section cap is the first bound
# on that path. A section that carries alerts is also held to what the
# document-wide budget leaves after the other stored sections, from a read of
# `Sections` alone, and again when DynamoDB refuses it for the item's size
# (`DocumentDynamoDBService._section_held_to_budget`); without that, a long
# document's sections filled the item between them (#2499). The whole-document
# writers get the document-wide budget as well, fair-shared across sections.
_MAX_STORED_ALERTS_PER_SECTION = 50
_MAX_STORED_ALERTS_PER_DOCUMENT = 1000

# Missing required fields (#1527) are stored inline beside the alerts, so they are
# bounded the same way for the same reason: one entry per required cell of a
# long table can reach the item ceiling on its own. The full list is recomputable
# from the section's inference_result and class schema. The document budget is
# smaller than the alerts' because the two share the item: at roughly 70 bytes
# plus the path per entry, a full alert list is already about a third of the
# 409,600-byte ceiling, and an equal second budget would leave little for pages,
# processing issues and metering.
_MAX_STORED_MISSING_REQUIRED_PER_SECTION = 50
_MAX_STORED_MISSING_REQUIRED_PER_DOCUMENT = 300


def _worst_first_subset(
    alerts: List[Dict[str, Any]], limit: int
) -> List[Dict[str, Any]]:
    """The ``limit`` LOWEST-confidence alerts, in their original relative order.

    Lowest-confidence because these are the findings a reviewer most needs to
    see; original order because a stable list keeps the item from churning
    between otherwise identical writes. A missing or unreadable ``confidence``
    sorts last (treated as 1.0), so a scoreless entry never displaces a scored
    one — the same rule ``dedupe_alerts`` uses when it collapses copies.
    """

    def _score(index_and_alert: Any) -> Any:
        index, alert = index_and_alert
        raw = alert.get("confidence") if isinstance(alert, dict) else None
        try:
            score = 1.0 if raw is None else float(raw)
        except (TypeError, ValueError):
            score = 1.0
        return (score, index)

    worst = sorted(enumerate(alerts), key=_score)[:limit]
    return [alert for _, alert in sorted(worst, key=lambda pair: pair[0])]


def allocate_alert_budget(
    sections: List[Section], total: int = _MAX_STORED_ALERTS_PER_DOCUMENT
) -> Dict[str, int]:
    """How many alerts each section may store, keyed by ``section_id``.

    Only for the writers that see the whole document. Returns each section's full
    demand when the document fits the budget, so the common case is unaffected.
    Over budget, it is fair-shared: sections are served smallest-demand first,
    each getting at most an equal share of what is left, so a section with three
    alerts keeps all three and its unused share flows to the sections that want
    more. A section can be allotted zero when there are more alerting sections
    than budget — its true count is still recorded, and the full data is in
    ``explainability_info`` either way.
    """
    demand = {
        section.section_id: len(section.confidence_threshold_alerts or [])
        for section in sections or []
    }
    return _fair_share(demand, total)


def allocate_missing_required_budget(
    sections: List[Section], total: int = _MAX_STORED_MISSING_REQUIRED_PER_DOCUMENT
) -> Dict[str, int]:
    """``allocate_alert_budget`` for ``missing_required_fields``.

    A separate budget because the two lists share one item but answer different
    questions; a document with many missing required fields must not crowd out
    its confidence alerts, nor the reverse.
    """
    demand = {
        section.section_id: len(section.missing_required_fields or [])
        for section in sections or []
    }
    return _fair_share(demand, total)


def _fair_share(demand: Dict[str, int], total: int) -> Dict[str, int]:
    """Split ``total`` across ``demand``, smallest demand first (see above)."""
    if sum(demand.values()) <= total:
        return demand

    allotted: Dict[str, int] = {}
    remaining = total
    # Deterministic order (demand, then id) so two identical documents allot
    # identically — the write must not depend on dict ordering.
    order = sorted(demand, key=lambda sid: (demand[sid], str(sid)))
    for position, section_id in enumerate(order):
        share = remaining // (len(order) - position)
        take = min(demand[section_id], share)
        allotted[section_id] = take
        remaining -= take
    return allotted


def serialize_confidence_threshold_alerts(
    section: Section, limit: Optional[int] = None
) -> List[Dict[str, Any]]:
    """
    Serialize a Section's confidence threshold alerts to the DynamoDB/GraphQL
    camelCase shape (``attributeName``/``confidence``/``confidenceThreshold``).

    Shared by the doc item writers (update_document,
    update_document_section) and the run-record writer (create_document_run) so
    a version snapshot carries the same low-confidence data the live document
    does — the UI's "Low Confidence Fields" count reads this field.

    Capped at ``_MAX_STORED_ALERTS_PER_SECTION``, and at ``limit`` when the
    caller has a document-wide budget to spend (see ``allocate_alert_budget``).
    Callers should use ``set_section_alerts`` rather than calling this directly,
    so the true count travels with a truncated list.
    """
    alerts = list(section.confidence_threshold_alerts or [])
    cap = _MAX_STORED_ALERTS_PER_SECTION
    if limit is not None:
        cap = min(cap, max(limit, 0))
    if len(alerts) > cap:
        alerts = _worst_first_subset(alerts, cap)

    alerts_data: List[Dict[str, Any]] = []
    for alert in alerts:
        alerts_data.append(
            convert_floats_to_decimal(
                {
                    "attributeName": alert.get("attribute_name"),
                    "confidence": alert.get("confidence"),
                    "confidenceThreshold": alert.get("confidence_threshold"),
                }
            )
        )
    return alerts_data


def set_section_alerts(
    section_data: Dict[str, Any], section: Section, limit: Optional[int] = None
) -> None:
    """Write a section's alerts into its item map, recording the true count.

    One helper for all three writers so a truncated list can never be stored
    without the figure that says it was truncated. ``ConfidenceThresholdAlerts``
    holds what fits; ``ConfidenceThresholdAlertsTotal`` appears only when
    something was dropped, so an unaffected document's item is byte-identical to
    before. The row reader restores the total as ``Section.confidence_alert_total``,
    and review routing counts it, so "17 alerts" is told apart from "17 of 412".

    The total written is the larger of the list's length and the total the section
    already carries. A section loaded from a capped row holds the stored subset
    and the true figure; writing it back must not shrink the figure to the
    subset's length. A section with a total and an empty list still writes the
    total.
    """
    alerts = section.confidence_threshold_alerts or []
    total = max(len(alerts), section.confidence_alert_total or 0)
    if not total:
        return
    stored = serialize_confidence_threshold_alerts(section, limit=limit)
    if alerts:
        section_data["ConfidenceThresholdAlerts"] = stored
    if len(stored) < total:
        section_data["ConfidenceThresholdAlertsTotal"] = total
        logger.warning(
            "Section %s: storing %d of %d confidence alerts in the tracking item "
            "(inline alerts are capped so the item cannot breach DynamoDB's "
            "409,600-byte limit); full per-field confidence remains in the "
            "extraction result's explainability_info",
            section.section_id,
            len(stored),
            total,
        )


def set_section_missing_required_fields(
    section_data: Dict[str, Any], section: Section, limit: Optional[int] = None
) -> None:
    """Write a section's missing required fields into its item map (#1527).

    Same camelCase shape as ``ConfidenceThresholdAlerts`` (``attributeName``,
    ``confidence``, ``confidenceThreshold``) and the same bounding as
    ``set_section_alerts``: ``MissingRequiredFields`` holds what fits, in schema
    order, and ``MissingRequiredFieldsTotal`` appears only when something was
    dropped. Omitted entirely when there is nothing to report, so a section with
    no required fields missing is byte-identical to what older code wrote.

    As in ``set_section_alerts``, the total written is the larger of the list's
    length and ``Section.missing_required_total``, so a section loaded from a
    capped row and written back keeps the true figure rather than the stored
    subset's length, and a total with an empty list still writes the total.
    """
    entries = list(section.missing_required_fields or [])
    total = max(len(entries), section.missing_required_total or 0)
    if not total:
        return
    cap = _MAX_STORED_MISSING_REQUIRED_PER_SECTION
    if limit is not None:
        cap = min(cap, max(limit, 0))
    stored = [
        convert_floats_to_decimal(
            {
                "attributeName": entry.get("attribute_name"),
                "confidence": entry.get("confidence"),
                "confidenceThreshold": entry.get("confidence_threshold"),
            }
        )
        for entry in entries[:cap]
        if isinstance(entry, dict)
    ]
    if entries:
        section_data["MissingRequiredFields"] = stored
    if len(stored) < total:
        section_data["MissingRequiredFieldsTotal"] = total


def _carries_stored_lists(section_data: Mapping[str, Any]) -> bool:
    """Whether a section's item map holds alerts or missing required fields,
    the lists the document-wide budgets bound."""
    return bool(
        section_data.get("ConfidenceThresholdAlerts")
        or section_data.get("MissingRequiredFields")
    )


def _read_alert_shaped_list(raw: Any) -> List[Dict[str, Any]]:
    """Stored ``attributeName``/``confidence``/``confidenceThreshold`` maps back
    to the in-memory snake_case shape."""
    entries: List[Dict[str, Any]] = []
    for entry in raw or []:
        if not isinstance(entry, dict):
            continue
        entries.append(
            {
                "attribute_name": entry.get("attributeName"),
                "confidence": entry.get("confidence"),
                "confidence_threshold": entry.get("confidenceThreshold"),
            }
        )
    return entries


def serialize_processing_issues(section: Section) -> List[Dict[str, Any]]:
    """
    Serialize a Section's structured processing issues to compact camelCase
    dicts mirroring the GraphQL ``ProcessingIssue`` type. ``details`` is
    JSON-encoded so the tracking item stays a flat, schema-friendly shape.
    """
    return serialize_issue_list(section.processing_issues or [])


def record_failed_attempt(
    service: Any,
    object_key: str,
    execution_arn: Optional[str],
    lambda_context: Any,
    metering: Dict[str, Any],
    where: str,
) -> None:
    """Record a transiently failed step attempt's usage, never raising (#2155).

    For a Lambda handler about to re-raise a ``TransientError``: the usage goes to
    ``FailedAttemptMetering`` (``DocumentDynamoDBService.record_failed_attempt_usage``)
    under this execution and this invocation's request id, and a failure to write
    it is logged, so it cannot replace the error Step Functions retries on.
    Without an execution ARN in the event there is no execution for the tracker
    to report the usage under, so nothing is written.
    """
    if not metering:
        return
    if not execution_arn:
        logger.warning(
            f"The {where} attempt that failed with a transient error carried usage, "
            "but the event names no execution; it is not recorded"
        )
        return
    attempt_id = getattr(lambda_context, "aws_request_id", None) or uuid.uuid4().hex
    try:
        service.record_failed_attempt_usage(
            object_key, execution_arn, str(attempt_id), metering
        )
        logger.info(
            f"Recorded the usage of the {where} attempt that failed with a "
            "transient error, for the workflow tracker to report"
        )
    except Exception as e:
        logger.error(
            f"Failed to record the failed {where} attempt's usage: {e}", exc_info=True
        )


class DocumentDynamoDBService:
    """
    Service for interacting directly with DynamoDB to manage Documents.

    This service provides methods to convert between Document objects and the
    DynamoDB item format, and to create and update documents directly in DynamoDB.
    """

    def __init__(
        self,
        dynamodb_client: Optional[DynamoDBClient] = None,
        table_name: Optional[str] = None,
        client_config: Optional[Any] = None,
    ):
        """
        Initialize the DocumentDynamoDBService.

        Args:
            dynamodb_client: Optional DynamoDBClient instance. If not provided, a new one will be created.
            table_name: Optional DynamoDB table name. Used only if dynamodb_client is not provided.
            client_config: Optional botocore ``Config`` for the client created
                when ``dynamodb_client`` is not provided (see ``DynamoDBClient``).
        """
        self.client = dynamodb_client or DynamoDBClient(
            table_name=table_name, config=client_config
        )

    def _generate_shard_info(self, queued_time: str) -> tuple[str, str]:
        """
        Generate shard information for list partitioning based on queued time.

        Args:
            queued_time: ISO 8601 timestamp string

        Returns:
            Tuple of (list_pk, list_sk) for the list partition
        """
        shards_in_day = 6
        shard_divider = 24 // shards_in_day

        # Extract date and hour from timestamp
        date = queued_time[:10]  # YYYY-MM-DD
        hour_string = queued_time[11:13]  # HH
        hour = int(hour_string)

        # Calculate shard
        hour_shard = hour // shard_divider
        shard_pad = f"{hour_shard:02d}"

        list_pk = f"list#{date}#s#{shard_pad}"
        list_sk = f"ts#{queued_time}#id#{queued_time}"

        return list_pk, list_sk

    def _document_to_create_item(
        self, document: Document, expires_after: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Convert a Document object to a DynamoDB item for creation.

        Args:
            document: The Document object to convert
            expires_after: Optional TTL timestamp for document expiration

        Returns:
            Dictionary compatible with DynamoDB item format
        """
        item = {
            "PK": f"doc#{document.input_key}",
            "SK": "none",
            "ObjectKey": document.input_key,
            "ObjectStatus": document.status.value,
            "InitialEventTime": document.initial_event_time,
            "QueuedTime": document.queued_time,
            # Partitioning on the index hash key, not a FilterExpression over a
            # projected attribute: DynamoDB applies FilterExpression *after* Limit,
            # so where most documents are test artifacts a page of 50 can return 1
            # with no indication the rest were dropped.
            "ItemType": ITEM_TYPE_DOCUMENT,
        }

        if document.submission_source:
            item["SubmissionSource"] = document.submission_source
        if document.test_set_id:
            item["TestSetId"] = document.test_set_id
        # The partition follows the shared test-run rule, read from the markers just
        # written, so the row is hidden by ItemType exactly when the document APIs
        # hide it by its attributes.
        if testrun_documents.has_test_run_marker(item):
            item["ItemType"] = ITEM_TYPE_TEST_DOCUMENT
        # Caller-supplied attributes, snapshotted at intake (#1851). Written only
        # when present, so a document without any gets exactly the item it always
        # did. Floats go in as Decimal; a whole-valued float reads back as an int.
        if document.attributes:
            item["DocumentAttributes"] = convert_floats_to_decimal(
                dict(document.attributes)
            )
        # Which object version the malware gate is waiting on. Written HERE, on
        # create, rather than by a later update: the gate's compare-and-set reads
        # it, so a window in which the row exists without it is a window in which
        # a verdict for a superseded upload could be applied.
        if document.malware_scan_version_id:
            item["MalwareScanVersionId"] = document.malware_scan_version_id

        # The configuration and its provenance are written on the CREATE path too,
        # not only on the update path below. A document refused at ingest — a prefix
        # mapping in `reject` conflict mode — is created and never updated, so
        # without this its row carries no ConfigVersion; and `scope_allows` denies a
        # document with no profile to name to *every* scoped caller, so the person
        # whose upload was refused would see no row at all rather than a failure.
        if document.config_version:
            item["ConfigVersion"] = document.config_version
        if document.config_revision is not None:
            item["ConfigRevision"] = int(document.config_revision)
        if document.config_source:
            item["ConfigSource"] = document.config_source
        if document.config_mapping_prefix:
            item["ConfigMappingPrefix"] = document.config_mapping_prefix
        if document.config_assignment_error:
            item["ConfigAssignmentError"] = document.config_assignment_error
        if document.config_overrides:
            item["ConfigOverrides"] = convert_floats_to_decimal(
                dict(document.config_overrides)
            )
        # Document-level processing issues, which only ingest writes today (#597):
        # the row is created before any section exists, so this is the one channel
        # an ingest-time warning has. The count is written beside it so the
        # document list's badge has text behind it from the first moment the row
        # exists, rather than only after the workflow's first whole-document write.
        if document.processing_issues:
            item["ProcessingIssues"] = serialize_issue_list(document.processing_issues)
            item["ProcessingIssueCount"] = document.processing_issue_count

        if expires_after:
            item["ExpiresAfter"] = expires_after

        return item

    def _document_to_update_expressions(
        self, document: Document, *, page_reserve: int = UNWRITTEN_ATTRIBUTES_RESERVE
    ) -> tuple[str, Dict[str, str], Dict[str, Any]]:
        """
        Convert a Document object to DynamoDB update expressions.

        Args:
            document: The Document object to convert
            page_reserve: Room the page list's budget leaves for the attributes
                this update does not write. ``update_document`` passes a measured
                figure when DynamoDB has refused the write sized by the default.

        Returns:
            Tuple of (update_expression, expression_attribute_names, expression_attribute_values)
        """
        set_expressions = []
        expression_names = {}
        expression_values = {}

        # Always update ObjectStatus
        set_expressions.append("#ObjectStatus = :ObjectStatus")
        expression_names["#ObjectStatus"] = "ObjectStatus"
        expression_values[":ObjectStatus"] = document.status.value

        # Add optional fields if they exist
        if document.queued_time:
            set_expressions.append("#QueuedTime = :QueuedTime")
            expression_names["#QueuedTime"] = "QueuedTime"
            expression_values[":QueuedTime"] = document.queued_time

        if document.start_time:
            set_expressions.append("#WorkflowStartTime = :WorkflowStartTime")
            expression_names["#WorkflowStartTime"] = "WorkflowStartTime"
            expression_values[":WorkflowStartTime"] = document.start_time

        if document.completion_time:
            set_expressions.append("#CompletionTime = :CompletionTime")
            expression_names["#CompletionTime"] = "CompletionTime"
            expression_values[":CompletionTime"] = document.completion_time

        if document.workflow_execution_arn:
            set_expressions.append("#WorkflowExecutionArn = :WorkflowExecutionArn")
            expression_names["#WorkflowExecutionArn"] = "WorkflowExecutionArn"
            expression_values[":WorkflowExecutionArn"] = document.workflow_execution_arn

        # Persist the configuration version (read from the input object's
        # `config-version` S3 metadata at queue time) so the UI/GSI can display
        # which config each document was processed with. Without this the tracking
        # item never carries ConfigVersion and the UI shows "N/A".
        if document.config_version:
            set_expressions.append("#ConfigVersion = :ConfigVersion")
            expression_names["#ConfigVersion"] = "ConfigVersion"
            expression_values[":ConfigVersion"] = document.config_version

        # The revision of that profile the document is pinned to, so a result can
        # be traced back to the exact configuration that produced it even after
        # the profile has been saved again.
        if document.config_revision is not None:
            set_expressions.append("#ConfigRevision = :ConfigRevision")
            expression_names["#ConfigRevision"] = "ConfigRevision"
            expression_values[":ConfigRevision"] = int(document.config_revision)

        # Where that profile came from, and the prefix mapping that decided it.
        # Without these the UI can show WHICH configuration a document used but not
        # WHY, and with four possible sources "why" is the question an operator
        # actually has.
        if document.config_source:
            set_expressions.append("#ConfigSource = :ConfigSource")
            expression_names["#ConfigSource"] = "ConfigSource"
            expression_values[":ConfigSource"] = document.config_source

        if document.config_mapping_prefix:
            set_expressions.append("#ConfigMappingPrefix = :ConfigMappingPrefix")
            expression_names["#ConfigMappingPrefix"] = "ConfigMappingPrefix"
            expression_values[":ConfigMappingPrefix"] = document.config_mapping_prefix

        if document.config_assignment_error:
            set_expressions.append("#ConfigAssignmentError = :ConfigAssignmentError")
            expression_names["#ConfigAssignmentError"] = "ConfigAssignmentError"
            expression_values[":ConfigAssignmentError"] = (
                document.config_assignment_error
            )

        # The settings a routing rule changed for the run (run_from overrides).
        # Three states: ``None`` writes nothing, a dict writes it, and ``{}``
        # removes it, which is what a run that starts without them writes.
        overrides_removed = False
        if document.config_overrides is not None:
            expression_names["#ConfigOverrides"] = "ConfigOverrides"
            if document.config_overrides:
                set_expressions.append("#ConfigOverrides = :ConfigOverrides")
                expression_values[":ConfigOverrides"] = dict(document.config_overrides)
            else:
                overrides_removed = True

        # Both writers of this attribute go through the one mapping. This branch
        # is the one that matters most for a terminal-but-not-failed status:
        # `workflow_tracker` reaches DynamoDB through `update_document`, not
        # `update_document_status`, so it is the path that actually produces
        # REDACTED_SUPERSEDED — and while this read `else: "RUNNING"` the SDK
        # classified that status as terminal while the row said it was running.
        workflow_status = _workflow_status_for(document.status)

        set_expressions.append("#WorkflowStatus = :WorkflowStatus")
        expression_names["#WorkflowStatus"] = "WorkflowStatus"
        expression_values[":WorkflowStatus"] = workflow_status

        if document.num_pages > 0:
            set_expressions.append("#PageCount = :PageCount")
            expression_names["#PageCount"] = "PageCount"
            expression_values[":PageCount"] = document.num_pages

        # Convert pages. Packed below, once every other value of this update is
        # known, because the page list's budget is what the rest leaves (#2439).
        page_removals: List[str] = []
        pages_to_store: List[Dict[str, Any]] = []
        if document.pages:
            pages_data = []
            for page_id, page in document.pages.items():
                # In the DynamoDB schema, page IDs are integers
                try:
                    page_id_int = int(page_id)
                except ValueError:
                    logger.warning(f"Skipping page {page_id} - ID is not an integer")
                    continue

                page_data = {
                    "Id": page_id_int,
                    "Class": page.classification or "",
                    "ImageUri": page.image_uri or "",
                    "TextUri": page.parsed_text_uri or page.raw_text_uri or "",
                    "OcrPageDataUri": page.ocr_page_data_uri or "",
                }
                # Where the page's OCR confidence and raw OCR response live, so
                # a document rebuilt from this item for reprocessing still has
                # them (#2258). Omitted when absent or derivable from TextUri.
                page_data.update(serialize_page_ocr_locations(page))
                # Optional classification signals — the confidence in Class, the
                # model's reason for it, and the "start"/"continue" boundary
                # signal that sectionSplitting: llm_determined splits on.
                # Persisted so a surprising classification or section merge can
                # be audited after the fact instead of re-derived from Lambda
                # logs. Each is omitted when absent.
                page_data.update(serialize_page_classification_signals(page))
                pages_data.append(page_data)

            pages_to_store = pages_data

        # Convert sections
        if document.sections:
            # Every section's alerts land in this one item, so the cap has to be
            # spent across the document rather than per section (#821).
            alert_budget = allocate_alert_budget(document.sections)
            missing_budget = allocate_missing_required_budget(document.sections)
            sections_data = []
            for section in document.sections:
                # Convert page IDs to integers for DynamoDB
                page_ids = []
                for page_id in section.page_ids:
                    try:
                        page_ids.append(int(page_id))
                    except ValueError:
                        logger.warning(
                            f"Skipping page ID {page_id} in section {section.section_id} - not an integer"
                        )

                section_data = {
                    "Id": section.section_id,
                    "PageIds": page_ids,
                    "Class": section.classification,
                    "OutputJSONUri": section.extraction_result_uri or "",
                }

                # Confidence in the section's CLASS (aggregated from its pages),
                # distinct from the per-field ConfidenceThresholdAlerts below.
                # Omitted when not scored.
                if section.confidence is not None:
                    section_data["Confidence"] = Decimal(str(float(section.confidence)))

                # Convert confidence threshold alerts (matching current AppSync
                # interface), bounded so the inline list cannot push the item past
                # DynamoDB's size ceiling (#821). This writer sees every section,
                # so it spends the document-wide budget.
                set_section_alerts(
                    section_data, section, limit=alert_budget.get(section.section_id)
                )
                set_section_missing_required_fields(
                    section_data,
                    section,
                    limit=missing_budget.get(section.section_id),
                )

                # Persist structured processing issues (self-healing observability).
                if section.processing_issues:
                    section_data["ProcessingIssues"] = serialize_processing_issues(
                        section
                    )

                # How many documents (instances) of this class the section holds.
                # Omitted when undetermined (0) so items stay byte-identical to
                # what older code wrote.
                if section.instance_count:
                    section_data["InstanceCount"] = section.instance_count

                # A BDA blueprint match with no usable confidence. Persisted so a
                # reprocess that reloads the document from here (process changes,
                # an extraction rerun) is still held for review in queue mode
                # (GitHub #1581). Omitted when False, like InstanceCount.
                if section.blueprint_unscored:
                    section_data["BlueprintUnscored"] = True

                # Exclusion flags for a section whose class carries
                # x-aws-idp-exclude-from-processing. This is the write that makes
                # the UI's "Skipped" badge possible — the badge is the only
                # explanation a user gets for why an excluded section's panels are
                # empty. Omitted when not excluded, per the convention above.
                if section.excluded:
                    section_data["Excluded"] = True
                    if section.exclusion_reason:
                        section_data["ExclusionReason"] = section.exclusion_reason

                sections_data.append(section_data)

            if sections_data:
                set_expressions.append("#Sections = :Sections")
                expression_names["#Sections"] = "Sections"
                expression_values[":Sections"] = sections_data

        # Add metering data if available. The row stores the document's
        # cumulative usage: earlier runs' baseline plus this run's own
        # (``Document.metering`` holds only the run's own usage, see
        # queue_processor.start_workflow).
        cumulative = cumulative_metering(document)
        if cumulative:
            set_expressions.append("#Metering = :Metering")
            expression_names["#Metering"] = "Metering"
            expression_values[":Metering"] = json.dumps(cumulative, default=str)

        # Add evaluation status & report if available
        if document.evaluation_status:
            set_expressions.append("#EvaluationStatus = :EvaluationStatus")
            expression_names["#EvaluationStatus"] = "EvaluationStatus"
            expression_values[":EvaluationStatus"] = document.evaluation_status

        if document.evaluation_report_uri:
            set_expressions.append("#EvaluationReportUri = :EvaluationReportUri")
            expression_names["#EvaluationReportUri"] = "EvaluationReportUri"
            expression_values[":EvaluationReportUri"] = document.evaluation_report_uri

        # Add summary report if available
        if document.summary_report_uri:
            set_expressions.append("#SummaryReportUri = :SummaryReportUri")
            expression_names["#SummaryReportUri"] = "SummaryReportUri"
            expression_values[":SummaryReportUri"] = document.summary_report_uri

        # Add rule validation result if available
        if document.rule_validation_result:
            set_expressions.append("#RuleValidationResult = :RuleValidationResult")
            expression_names["#RuleValidationResult"] = "RuleValidationResult"
            # Store as JSON string to preserve structure
            rule_validation_dict = {
                "request_id": document.rule_validation_result.request_id,
                "summary": document.rule_validation_result.summary,
                "section_results": document.rule_validation_result.section_results,
                "metadata": document.rule_validation_result.metadata,
                "output_uri": document.rule_validation_result.output_uri,
                "errors": document.rule_validation_result.errors,
                "matched_policy_types": document.rule_validation_result.matched_policy_types,
                "matched_page_ids": document.rule_validation_result.matched_page_ids,
            }
            expression_values[":RuleValidationResult"] = json.dumps(
                rule_validation_dict, default=str
            )
            # Also persist the flat URI scalar the schema/UI read directly
            # (getDocument returns RuleValidationResultUri, and the UI's
            # DocumentViewers renders the Rule Validation tab only when it is
            # present). Without this the report never appears in the doc detail
            # page even though the nested RuleValidationResult is stored. This
            # mirrors the pre-AppSync-removal behaviour, where appsync/service.py
            # set RuleValidationResultUri = output_uri "for backward
            # compatibility"; that line was lost in the move to DynamoDB writes.
            if document.rule_validation_result.output_uri:
                set_expressions.append(
                    "#RuleValidationResultUri = :RuleValidationResultUri"
                )
                expression_names["#RuleValidationResultUri"] = "RuleValidationResultUri"
                expression_values[":RuleValidationResultUri"] = (
                    document.rule_validation_result.output_uri
                )

        # Add trace_id if available
        if document.trace_id:
            set_expressions.append("#TraceId = :TraceId")
            expression_names["#TraceId"] = "TraceId"
            expression_values[":TraceId"] = document.trace_id

        # Malware-scan verdict (GuardDuty Malware Protection for S3). Written by
        # the ingest gate in queue_sender for every scanned document, clean ones
        # included. Truthiness is the right test for all five: none of them has a
        # falsy value that means anything — an empty reasons list is the same
        # statement as an absent one — so a document from a stack with scanning
        # DISABLED emits no clause and its item is untouched.
        if document.malware_scan_status:
            set_expressions.append("#MalwareScanStatus = :MalwareScanStatus")
            expression_names["#MalwareScanStatus"] = "MalwareScanStatus"
            expression_values[":MalwareScanStatus"] = document.malware_scan_status
        if document.malware_scan_result:
            set_expressions.append("#MalwareScanResult = :MalwareScanResult")
            expression_names["#MalwareScanResult"] = "MalwareScanResult"
            expression_values[":MalwareScanResult"] = document.malware_scan_result
        if document.malware_scan_threat:
            set_expressions.append("#MalwareScanThreat = :MalwareScanThreat")
            expression_names["#MalwareScanThreat"] = "MalwareScanThreat"
            expression_values[":MalwareScanThreat"] = document.malware_scan_threat
        if document.malware_scan_reasons:
            set_expressions.append("#MalwareScanReasons = :MalwareScanReasons")
            expression_names["#MalwareScanReasons"] = "MalwareScanReasons"
            expression_values[":MalwareScanReasons"] = list(
                document.malware_scan_reasons
            )
        if document.malware_scan_time:
            set_expressions.append("#MalwareScanTime = :MalwareScanTime")
            expression_names["#MalwareScanTime"] = "MalwareScanTime"
            expression_values[":MalwareScanTime"] = document.malware_scan_time
        # The review results of the current processing (#1980). Written only when
        # there are any, so every other document's update is unchanged; a
        # reprocess, which starts a new list, removes the attribute explicitly.
        if document.review_results:
            set_expressions.append("#ReviewResults = :ReviewResults")
            expression_names["#ReviewResults"] = REVIEW_RESULTS_ATTRIBUTE
            expression_values[":ReviewResults"] = [
                {"Queue": r["queue"], "CycleId": r["cycle_id"]}
                for r in document.review_results
            ]
        if document.malware_scan_version_id:
            set_expressions.append("#MalwareScanVersionId = :MalwareScanVersionId")
            expression_names["#MalwareScanVersionId"] = "MalwareScanVersionId"
            expression_values[":MalwareScanVersionId"] = (
                document.malware_scan_version_id
            )

        # Add Review Status fields if available
        if document.hitl_status:
            set_expressions.append("#HITLStatus = :HITLStatus")
            expression_names["#HITLStatus"] = "HITLStatus"
            expression_values[":HITLStatus"] = document.hitl_status
            # Maintain sparse GSI attribute for pending review queries
            # "PendingReview" = initial trigger, "Review Pending" = after release_review,
            # "InProgress" = after claim_review
            if document.hitl_status in LEGACY_PENDING:
                set_expressions.append("#HITLPendingReview = :HITLPendingReview")
                expression_names["#HITLPendingReview"] = "HITLPendingReview"
                expression_values[":HITLPendingReview"] = "true"
        # `is not None`, NOT truthiness. An empty list is a fact about the review —
        # no sections are pending — and it has to be persisted, because
        # `complete_section_review` derives `all_completed` from the stored list on
        # the NEXT review. Under truthiness the emptying write emitted no clause at
        # all, so the finished sections stayed stored, the review screen kept
        # offering them, and reviewing one of them again re-derived "not finished"
        # and put `HITLStatus` back to `InProgress` on a document already carrying
        # `HITLCompleted` (#1214).
        #
        # This is safe for every other caller of `update_document` because `[]` can
        # only get onto a Document by an in-process assignment: both fields default
        # to `None`, and both loaders below read an empty stored list or payload key
        # back as `None`. So a fresh Document, one rebuilt from a Step Functions
        # payload, and one loaded from DynamoDB all emit no clause here — including
        # a document whose stored list is already `[]`, which would otherwise
        # re-write it and turn an unrelated whole-document write into a lost update
        # against a concurrent re-trigger. See the field declarations in models.py.
        if document.hitl_sections_pending is not None:
            set_expressions.append("#HITLSectionsPending = :HITLSectionsPending")
            expression_names["#HITLSectionsPending"] = "HITLSectionsPending"
            expression_values[":HITLSectionsPending"] = document.hitl_sections_pending
        if document.hitl_sections_completed is not None:
            set_expressions.append("#HITLSectionsCompleted = :HITLSectionsCompleted")
            expression_names["#HITLSectionsCompleted"] = "HITLSectionsCompleted"
            expression_values[":HITLSectionsCompleted"] = (
                document.hitl_sections_completed
            )

        # Always persist confidence alert count (even 0) so GSI has it for listDocuments
        set_expressions.append("#ConfidenceAlertCount = :ConfidenceAlertCount")
        expression_names["#ConfidenceAlertCount"] = "ConfidenceAlertCount"
        expression_values[":ConfidenceAlertCount"] = document.confidence_alert_count

        # Persist the processing-issue count (including 0) so the document list can
        # show/filter on it, mirroring ConfidenceAlertCount — but ONLY when this
        # document object carries the sections the count is derived from.
        #
        # `processing_issue_count` counts the sections' issues plus the
        # document-level ones, so a Document with no sections has no *information*
        # about the count and reports 0 by absence rather than by measurement.
        # Writing that 0 asserts something the object does not know.
        #
        # `workflow_tracker.update_document_completion` is what does it, and by
        # THREE routes rather than one: a FAILED/ABORTED/TIMED_OUT execution (its
        # section-loading branch is gated on SUCCEEDED), a SUCCEEDED execution whose
        # `output_data` is empty, and a raise anywhere inside the enrichment block —
        # all three fall through to the same bare Document of status plus completion
        # time. The `#Sections` attribute survives those writes because it is gated
        # the same way three blocks above; the counter was not, so a section-level
        # issue written by a processing Lambda moments earlier kept its `#Sections`
        # entry while the document list's badge was stamped back to 0. The UI prefers
        # the stored value whenever it is merely non-null (see
        # `map-document-attributes.ts`), so the badge read a green 0 for a document
        # whose own section said it had failed.
        #
        # Gated on the same condition as `#Sections` for the same reason: this
        # writer only claims what the object it was handed can support.
        if document.sections:
            # Required fields left absent (#1527). Gated with the sections for
            # the reason given above: a bare document object knows nothing about
            # this count, so writing its 0 would erase a measured one.
            set_expressions.append(
                "#MissingRequiredFieldCount = :MissingRequiredFieldCount"
            )
            expression_names["#MissingRequiredFieldCount"] = "MissingRequiredFieldCount"
            expression_values[":MissingRequiredFieldCount"] = (
                document.missing_required_field_count
            )

            issue_count = document.processing_issue_count
            set_expressions.append("#ProcessingIssueCount = :ProcessingIssueCount")
            expression_names["#ProcessingIssueCount"] = "ProcessingIssueCount"
            expression_values[":ProcessingIssueCount"] = issue_count

            # HasProcessingIssues currently has NO reader: it is not a GSI key, not
            # projected, not queried, absent from the UI and absent from every Glue
            # and Athena schema. ProcessingIssueCount, written above, is what the
            # document list reads — from the item on `list_documents_range_resolver`
            # and from TypeDateIndexV2's projection on `list_documents_gsi_resolver`.
            # This is written in the shape a
            # sparse index attribute would need — SET only when there are issues,
            # mirroring HITLPendingReview — so it is ready to back one, but do not
            # build a filter on it without also handling the fact that it is never
            # REMOVEd: a document that once carried an issue keeps the attribute
            # after a later run clears it.
            # The document-level list is written under the same gate as the count
            # it contributes to, so the two are always written from one object.
            # SET only, never REMOVEd: `create_document` replaces the whole row, so
            # a new ingest or a reprocess already starts it empty.
            if document.processing_issues:
                set_expressions.append("#DocProcessingIssues = :DocProcessingIssues")
                expression_names["#DocProcessingIssues"] = "ProcessingIssues"
                expression_values[":DocProcessingIssues"] = serialize_issue_list(
                    document.processing_issues
                )

            if issue_count > 0:
                set_expressions.append("#HasProcessingIssues = :HasProcessingIssues")
                expression_names["#HasProcessingIssues"] = "HasProcessingIssues"
                expression_values[":HasProcessingIssues"] = "true"

        if pages_to_store:
            # In whichever form fits what the rest of this update leaves (#2439),
            # with the other form removed so a document that crossed the threshold
            # between two steps does not keep a stale copy beside the current one.
            stored = pack_pages(
                pages_to_store,
                shorten_reasons=shorten_class_reasons,
                budget=page_list_budget(
                    updated_attributes_size(expression_values),
                    reserve=page_reserve,
                ),
                document_key=document.input_key,
            )
            for name in PAGES_STORED_ATTRIBUTES:
                expression_names[f"#{name}"] = name
                if name in stored:
                    set_expressions.append(f"#{name} = :{name}")
                    expression_values[f":{name}"] = stored[name]
                else:
                    page_removals.append(f"#{name}")

        # Build update expression with optional REMOVE clause
        update_expression = "SET " + ", ".join(set_expressions)

        # Remove HITLPendingReview GSI attribute when review is completed/skipped
        remove_expressions = []
        if document.hitl_status:
            if document.hitl_status not in LEGACY_PENDING:
                remove_expressions.append("HITLPendingReview")
        remove_expressions.extend(page_removals)
        if overrides_removed:
            remove_expressions.append("#ConfigOverrides")
        if remove_expressions:
            update_expression += " REMOVE " + ", ".join(remove_expressions)

        # Convert any float values to Decimal for DynamoDB compatibility
        expression_values = convert_floats_to_decimal(expression_values)  # type: ignore[assignment]

        # convert_floats_to_decimal is typed over its own recursive Decimal
        # union, which no longer matches the declared Dict[str, Any].
        return update_expression, expression_names, expression_values  # pyright: ignore[reportReturnType]

    def _dynamodb_item_to_document(
        self, item: Dict[str, Any], *, with_policy_rule_validation: bool = False
    ) -> Document:
        """
        Convert DynamoDB item data to a Document object.

        Args:
            item: The document item returned from DynamoDB
            with_policy_rule_validation: Also restore the policy rule validation
                result from the JSON string this service stores it as. See
                ``get_document``.

        Returns:
            Document object populated with data from DynamoDB
        """
        # Create document with basic properties
        doc = Document(
            id=item.get("ObjectKey"),
            input_key=item.get("ObjectKey"),
            num_pages=int(item.get("PageCount", 0)),  # Ensure PageCount is integer
            queued_time=item.get("QueuedTime"),
            start_time=item.get("WorkflowStartTime"),
            completion_time=item.get("CompletionTime"),
            workflow_execution_arn=item.get("WorkflowExecutionArn"),
            evaluation_report_uri=item.get("EvaluationReportUri"),
            summary_report_uri=item.get("SummaryReportUri"),
            trace_id=item.get("TraceId"),
            initial_event_time=item.get("InitialEventTime"),
            config_version=item.get("ConfigVersion"),
            config_revision=coerce_revision(item.get("ConfigRevision")),
            config_source=item.get("ConfigSource"),
            config_mapping_prefix=item.get("ConfigMappingPrefix"),
            config_assignment_error=item.get("ConfigAssignmentError"),
            config_overrides=coerce_config_overrides(item.get("ConfigOverrides")),
        )

        # Convert status
        object_status = item.get("ObjectStatus")
        if object_status:
            try:
                doc.status = Status(object_status)
            except ValueError:
                logger.warning(f"Unknown status '{object_status}', using QUEUED")
                doc.status = Status.QUEUED

        # Convert metering data - handle both JSON string and native dict formats
        metering_data = item.get("Metering")
        if metering_data:
            try:
                if isinstance(metering_data, str):
                    # It's a JSON string, parse it
                    if metering_data.strip():  # Only parse non-empty strings
                        doc.metering = json.loads(metering_data)
                    else:
                        doc.metering = {}
                else:
                    # It's already a dict/object (native DynamoDB format), use it directly
                    doc.metering = metering_data
            except json.JSONDecodeError:
                logger.warning("Failed to parse metering JSON string, using empty dict")
                doc.metering = {}
            except Exception as e:
                logger.warning(f"Error processing metering data: {e}, using empty dict")
                doc.metering = {}

        # Convert pages, from whichever form they were stored in (#2439).
        pages_data = stored_pages(item)
        if pages_data:
            for page_data in pages_data:
                page_id = str(page_data.get("Id"))
                text_uri = page_data.get("TextUri")
                # Pages in the OCR step's layout store neither location; both
                # are derived from TextUri (see serialize_page_ocr_locations).
                # A page that stores none and matches no layout keeps the
                # parsed text as its raw location, as before (#2258).
                raw_text_uri = (
                    page_data.get("RawTextUri")
                    or _sibling_ocr_output(text_uri, page_id, "rawText.json")
                    or text_uri
                )
                text_confidence_uri = page_data.get(
                    "TextConfidenceUri"
                ) or _sibling_ocr_output(text_uri, page_id, "textConfidence.json")
                doc.pages[page_id] = Page(
                    page_id=page_id,
                    image_uri=page_data.get("ImageUri"),
                    raw_text_uri=raw_text_uri,
                    parsed_text_uri=text_uri,
                    text_confidence_uri=text_confidence_uri,
                    ocr_page_data_uri=page_data.get("OcrPageDataUri") or None,
                    review_image_uri=page_data.get("ReviewImageUri") or None,
                    classification=page_data.get("Class"),
                    # Stored as a DynamoDB Decimal; back to float for the model.
                    # Absent => not scored (None), never a presumed 1.0.
                    confidence=(
                        float(page_data["ClassConfidence"])
                        if page_data.get("ClassConfidence") is not None
                        else None
                    ),
                    classification_reason=page_data.get("ClassReason") or None,
                    classification_candidates=[
                        {
                            "class": candidate.get("Class"),
                            "probability": float(candidate["Probability"])
                            if candidate.get("Probability") is not None
                            else None,
                        }
                        for candidate in page_data.get("ClassCandidates") or []
                    ]
                    or None,
                    document_boundary=page_data.get("Boundary") or None,
                )

        # Convert sections
        sections_data = item.get("Sections", [])
        if (
            sections_data is not None
        ):  # Ensure sections_data is not None before iterating
            for section_data in sections_data:
                # Convert page IDs to strings
                page_ids = [str(page_id) for page_id in section_data.get("PageIds", [])]

                # Convert confidence threshold alerts (matching current AppSync interface)
                confidence_threshold_alerts = []
                alerts_data = section_data.get("ConfidenceThresholdAlerts", [])
                if alerts_data:
                    for alert in alerts_data:
                        confidence_threshold_alerts.append(
                            {
                                "attribute_name": alert.get("attributeName"),
                                "confidence": alert.get("confidence"),
                                "confidence_threshold": alert.get(
                                    "confidenceThreshold"
                                ),
                            }
                        )

                # Convert persisted processing issues back to ProcessingIssue,
                # through the same helper the document-level list uses.
                processing_issues = deserialize_issue_list(
                    section_data.get("ProcessingIssues"),
                    section_id=section_data.get("Id"),
                )

                doc.sections.append(
                    Section(
                        section_id=section_data.get("Id", ""),
                        classification=section_data.get("Class", ""),
                        # Confidence in the CLASS. Absent => not scored.
                        confidence=(
                            float(section_data["Confidence"])
                            if section_data.get("Confidence") is not None
                            else None
                        ),
                        page_ids=page_ids,
                        extraction_result_uri=section_data.get("OutputJSONUri"),
                        confidence_threshold_alerts=confidence_threshold_alerts,
                        # Present only when the stored list was capped: the
                        # section's true alert count.
                        confidence_alert_total=(
                            int(alert_total)
                            if (
                                alert_total := section_data.get(
                                    "ConfidenceThresholdAlertsTotal"
                                )
                            )
                            is not None
                            else None
                        ),
                        missing_required_fields=_read_alert_shaped_list(
                            section_data.get("MissingRequiredFields")
                        ),
                        # The same for the missing required fields.
                        missing_required_total=(
                            int(missing_total)
                            if (
                                missing_total := section_data.get(
                                    "MissingRequiredFieldsTotal"
                                )
                            )
                            is not None
                            else None
                        ),
                        processing_issues=processing_issues,
                        instance_count=int(section_data.get("InstanceCount") or 0),
                        blueprint_unscored=bool(
                            section_data.get("BlueprintUnscored", False)
                        ),
                        # Absent on items written before the flags were persisted,
                        # and on every non-excluded section.
                        excluded=bool(section_data.get("Excluded", False)),
                        exclusion_reason=section_data.get("ExclusionReason"),
                    )
                )

        # Malware-scan verdict. Read back so a document loaded here and written
        # again keeps its verdict instead of silently dropping it — the writer
        # above omits a falsy field, so a load->write round trip would otherwise
        # leave the stored attributes behind on the item while the in-memory
        # document denied having them.
        doc.malware_scan_status = item.get("MalwareScanStatus")
        doc.malware_scan_result = item.get("MalwareScanResult")
        doc.malware_scan_threat = item.get("MalwareScanThreat")
        doc.malware_scan_reasons = list(item.get("MalwareScanReasons") or [])
        doc.malware_scan_time = item.get("MalwareScanTime")
        doc.malware_scan_version_id = item.get("MalwareScanVersionId")
        doc.review_results = review_results_from_item(item)
        doc.malware_aborted_before_verdict = bool(
            item.get("MalwareAbortedBeforeVerdict", False)
        )

        # Read back so a load->write round trip (process changes, an SDK rerun)
        # does not stamp the measured count back to 0 before the workflow's
        # result step recomputes it.
        doc.missing_required_field_count = int(
            item.get("MissingRequiredFieldCount") or 0
        )
        # Read back for the same reason: a load->write round trip must not drop the
        # ingest-time issue from the count it contributes to.
        doc.processing_issues = deserialize_issue_list(item.get("ProcessingIssues"))
        # Read back so a load->write round trip (reprocess, a review finalize run)
        # carries the intake snapshot rather than an empty set.
        stored_attributes = item.get("DocumentAttributes")
        if isinstance(stored_attributes, dict):
            doc.attributes = convert_decimals_to_native(stored_attributes)
        # The same for the alert count: every whole-document write persists it,
        # so a document reloaded here must carry the stored figure, not 0.
        doc.confidence_alert_count = int(item.get("ConfidenceAlertCount") or 0)

        # Where the document came from. Only the create path writes these, so
        # restoring them changes no write. A run that starts from a reloaded
        # document (after assembly, or a reprocess) needs them to keep a Test
        # Studio document out of the review queues.
        doc.submission_source = item.get("SubmissionSource")
        doc.test_set_id = item.get("TestSetId")

        # Convert Review Status fields
        doc.hitl_status = item.get("HITLStatus")
        # `or None`, so an absent attribute AND a stored empty list both read back
        # as "this document object has nothing to say about the review lists". A
        # caller that loads a document and writes it back without touching HITL then
        # emits no clause for them — byte-identical to what the old truthiness test
        # did, which is what keeps this change a no-op for every caller that is not
        # resolving a review. Reading a stored `[]` back as `[]` would instead make
        # every such write re-assert it, and an empty stored list is the normal state
        # of a reviewed document, so that would put an unrelated whole-document write
        # (an abort, a section re-grouping, an SDK rerun) in a position to overwrite
        # a pending list a concurrent re-trigger had just derived. Clearing is
        # reserved for an in-process assignment; see models.py (#1214).
        doc.hitl_sections_pending = item.get("HITLSectionsPending") or None
        doc.hitl_sections_completed = item.get("HITLSectionsCompleted") or None

        # Convert rule validation result if present
        if item.get("RuleValidationResult"):
            try:
                from idp_common.models import RuleValidationResult

                rv_data = item.get("RuleValidationResult")
                if with_policy_rule_validation and isinstance(rv_data, str):
                    rv_data = json.loads(rv_data)
                doc.rule_validation_result = RuleValidationResult(
                    request_id=rv_data.get("request_id"),
                    summary=rv_data.get("summary"),
                    section_results=rv_data.get("section_results"),
                    metadata=rv_data.get("metadata"),
                    output_uri=rv_data.get("output_uri"),
                    errors=rv_data.get("errors"),
                    matched_policy_types=rv_data.get("matched_policy_types"),
                    matched_page_ids=rv_data.get("matched_page_ids"),
                )
            except Exception as e:
                logger.warning(f"Failed to parse RuleValidationResult: {e}")

        return doc

    def create_document(
        self,
        document: Document,
        expires_after: Optional[int] = None,
        *,
        review_history: Optional[Sequence[Mapping[str, Any]]] = None,
        indexed_attribute_keys: Sequence[str] = (),
        on_lookup_sync_failure: Optional[Callable[[], None]] = None,
    ) -> Optional[str]:
        """
        Create a new document in DynamoDB using a transaction.

        Args:
            document: The Document object to create
            expires_after: Optional TTL timestamp for document expiration
            review_history: ``HITLReviewHistory`` for the new row. The row is
                written whole, so a caller recreating the row of a document that
                has a review history passes it here, or it is gone. Not on the
                ``Document`` model: see ``read_review_record``.
            indexed_attribute_keys: The stack's indexed attribute keys
                (``idp_common.attribute_lookup.IndexedKeysStore``). When any are
                given, the document's attribute lookup items are re-synced after
                the row is written; when none are, nothing more is done.
            on_lookup_sync_failure: Called, with no arguments, when that re-sync
                fails, so the caller can publish a metric. The document row is
                written either way, and an exception from the callback is logged
                and dropped.

        Returns:
            The ObjectKey of the created document

        Raises:
            DynamoDBError: If the DynamoDB operation fails
        """
        # Create the main document item
        doc_item = self._document_to_create_item(document, expires_after)
        if review_history:
            # Inline while it fits, folded as an append would leave it otherwise.
            doc_item.update(
                pack_review_history(
                    [dict(e) for e in review_history],
                    other_bytes=updated_attributes_size(doc_item),
                    document_key=document.input_key,
                )
            )

        # Generate shard information for list partition
        list_pk, list_sk = self._generate_shard_info(document.queued_time)

        # Create list item for time-based queries
        list_item = {
            "PK": list_pk,
            "SK": list_sk,
            "ObjectKey": document.input_key,
            "QueuedTime": document.queued_time,
        }

        if expires_after:
            list_item["ExpiresAfter"] = expires_after

        # Execute transaction to create both items
        transact_items = [
            {
                "Put": {
                    "Item": doc_item,
                }
            },
            {
                "Put": {
                    "Item": list_item,
                }
            },
        ]

        self.client.transact_write_items(transact_items)
        logger.info(f"Successfully created document: {document.input_key}")

        if indexed_attribute_keys:
            synced = self.sync_attribute_lookups(
                document, indexed_attribute_keys, expires_after=expires_after
            )
            if not synced and on_lookup_sync_failure is not None:
                try:
                    on_lookup_sync_failure()
                except Exception as e:  # noqa: BLE001 - telemetry never fails a write
                    logger.warning(
                        "The lookup sync failure callback raised (%s)",
                        type(e).__name__,
                    )

        return document.input_key

    def sync_attribute_lookups(
        self,
        document: Document,
        indexed_attribute_keys: Sequence[str],
        *,
        expires_after: Optional[int] = None,
    ) -> bool:
        """Re-sync the document's attribute lookup items (#1851). Never raises.

        The document row is already written when this runs, so a failure here is
        logged and the document still processes: it is then missing from attribute
        lookups until a reprocess or a backfill re-syncs it, which is a smaller
        harm than refusing the document. Returns whether the sync succeeded. The
        log names the document and the error class, never an attribute value.
        """
        from idp_common.attribute_lookup import sync_document_lookups

        try:
            sync_document_lookups(
                self.client.table,
                document.input_key,
                document.attributes,
                list(indexed_attribute_keys),
                expires_after=expires_after,
            )
            return True
        except Exception as e:  # noqa: BLE001 - see docstring
            logger.error(
                "Could not sync the attribute lookup items of %s (%s); it is "
                "missing from attribute lookups until it is re-synced",
                document.input_key,
                type(e).__name__,
            )
            return False

    def update_document(
        self,
        document: Document,
        *,
        expected_status: Optional[Status] = None,
        unless_status: Optional[Status] = None,
        same_execution: Optional[str] = None,
        only: Optional[Sequence[str]] = None,
    ) -> Document:
        """
        Update an existing document in DynamoDB.

        Args:
            document: The Document object to update
            expected_status: When given, the write lands only if the stored
                ``ObjectStatus`` is still this value, so a caller that read the
                document and decided from its status learns, instead of
                overwriting, that something else changed it in between. Aborts
                do not use it: they go through ``mark_aborted``, which also pins
                the write to the upload version read and writes only the abort's
                own fields, rather than writing the whole document back. Raises ``DynamoDBError`` with error_code
                ``ConditionalCheckFailedException`` when it does not hold.
            unless_status: When given, the write lands unless the stored
                ``ObjectStatus`` is this value; a record with no status, or no
                record at all, is written exactly as without it. The queue
                processor uses this for its write after ``StartExecution``: an
                abort that landed after its start claim wrote ABORTED, and that
                write must not be overwritten with RUNNING while the processor
                stops the execution it just started (#1612). Raises
                ``DynamoDBError`` with error_code
                ``ConditionalCheckFailedException`` when the stored status is
                this value. Cannot be combined with ``expected_status``.
            same_execution: When given, the write lands only while the stored
                ``WorkflowExecutionArn`` is absent or is this execution, so a
                writer acting for one run cannot overwrite the row once another
                run has started on it. Raises ``DynamoDBError`` with error_code
                ``ConditionalCheckFailedException`` otherwise. Combines with
                either status condition.
            only: When given, only these attributes are written: the update
                sets and removes no other attribute, so a writer that owns part
                of the row leaves the rest as other writers left it.

        Returns:
            Updated Document object with any data returned from DynamoDB

        Raises:
            DynamoDBError: If the DynamoDB operation fails, including when
                ``expected_status`` does not hold. When DynamoDB refuses the
                write because the item would exceed its size limit, the write is
                made once more after making room (``_room_for_document_write``),
                and a second refusal raises.
        """
        key = {
            "PK": f"doc#{document.input_key}",
            "SK": "none",
        }

        if expected_status is not None and unless_status is not None:
            raise ValueError("expected_status and unless_status are exclusive")

        def build(page_reserve: int) -> Dict[str, Any]:
            update_expression, expression_names, expression_values = (
                self._document_to_update_expressions(
                    document, page_reserve=page_reserve
                )
            )
            if only is not None:
                update_expression, expression_names, expression_values = (
                    _restrict_update(
                        update_expression, expression_names, expression_values, only
                    )
                )
            if expected_status is not None or unless_status is not None:
                # Named by the condition, whether or not the update sets it.
                expression_names["#ObjectStatus"] = "ObjectStatus"
            condition_expression = None
            if unless_status is not None:
                # A missing attribute is allowed explicitly rather than left to how
                # ``<>`` compares against one, so a document with no status (or no
                # record) is written exactly as an unconditional update writes it.
                condition_expression = (
                    "attribute_not_exists(#ObjectStatus) "
                    "OR #ObjectStatus <> :UnlessObjectStatus"
                )
                expression_values[":UnlessObjectStatus"] = unless_status.value
            if expected_status is not None:
                condition_expression = "#ObjectStatus = :ExpectedObjectStatus"
                expression_values[":ExpectedObjectStatus"] = expected_status.value
            if same_execution is not None:
                expression_names["#WorkflowExecutionArn"] = "WorkflowExecutionArn"
                expression_values[":SameExecution"] = same_execution
                same = (
                    "(attribute_not_exists(#WorkflowExecutionArn) "
                    "OR #WorkflowExecutionArn = :SameExecution)"
                )
                condition_expression = (
                    f"({condition_expression}) AND {same}"
                    if condition_expression
                    else same
                )
            return {
                "update_expression": update_expression,
                "expression_attribute_names": expression_names,
                "expression_attribute_values": expression_values,
                "return_values": "ALL_NEW",
                "condition_expression": condition_expression,
            }

        write = build(UNWRITTEN_ATTRIBUTES_RESERVE)
        try:
            response = self.client.update_item(key=key, **write)
        except DynamoDBError as e:
            if not is_item_size_error(e):
                raise
            retry = self._room_for_document_write(key, write, build)
            if retry is None:
                raise
            response = self.client.update_item(key=key, **retry)

        # Convert the response back to a Document object
        updated_item = response.get("Attributes", {})
        updated_document = self._dynamodb_item_to_document(updated_item)

        logger.info(f"Successfully updated document: {document.input_key}")
        return updated_document

    def _room_for_document_write(
        self,
        key: Dict[str, Any],
        write: Mapping[str, Any],
        build: Callable[[int], Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        """The write to make again after DynamoDB refused ``write`` for its size.

        The page list is the one attribute of a tracking item this service can
        store smaller without losing a page, so room is made there (#2499). Its
        budget at a whole-document write is what that write leaves less
        ``UNWRITTEN_ATTRIBUTES_RESERVE``, a figure for the attributes the write
        does not set. Those include ``Sections`` as the per-section writes grow
        it after the page list was sized, which is how an item reaches the
        ceiling with no write of its own being too large.

        - When ``write`` stores the page list, it is built again with the page
          list sized against what the item actually holds beside it, measured
          from a consistent read, and the reserve on top of that.
        - When it does not (the workflow tracker's write for a failed run carries
          only the status and the completion time), the stored list is re-stored
          smaller first (``_refit_stored_pages``) and ``write`` is made again as it
          was.

        Returns ``None`` when neither makes the page list smaller, and the caller
        raises the refusal.
        """
        item = self.client.get_item(key, consistent_read=True)
        if not item:
            return None
        values = write["expression_attribute_values"]
        page_values = [f":{name}" for name in PAGES_STORED_ATTRIBUTES]
        if any(name in values for name in page_values):
            written = set(write["expression_attribute_names"].values())
            kept = {
                name: value
                for name, value in item.items()
                if name not in written and name not in PAGES_STORED_ATTRIBUTES
            }
            retry = build(updated_attributes_size(kept) + UNWRITTEN_ATTRIBUTES_RESERVE)
            retry_values = retry["expression_attribute_values"]

            def page_bytes(candidate: Mapping[str, Any]) -> int:
                return updated_attributes_size(
                    {k: v for k, v in candidate.items() if k in page_values}
                )

            if page_bytes(retry_values) >= page_bytes(values):
                return None
            logger.warning(
                "The tracking item of %s had no room for its update; writing it "
                "again with the page list sized against the %d bytes the item "
                "keeps beside it",
                item.get("ObjectKey"),
                updated_attributes_size(kept),
            )
            return retry
        if not self._refit_stored_pages(
            key, item, pending_bytes=updated_attributes_size(values)
        ):
            return None
        return dict(write)

    def _refit_stored_pages(
        self, key: Dict[str, Any], item: Mapping[str, Any], *, pending_bytes: int
    ) -> bool:
        """Store ``item``'s page list smaller, leaving room for ``pending_bytes``.

        For a write DynamoDB refused because the item would exceed its limit.
        The list is re-packed (``pack_pages``) to what the rest of the item and
        the refused write leave, less ``UNWRITTEN_ATTRIBUTES_RESERVE`` so the
        writes after it have room too, and never to more than half its present
        size when this module's measure says it already fits: DynamoDB's
        refusal is the authority. Every page is kept; only classification
        reasons are shortened, as at any write of a long list.

        The write is conditional on the stored list being the one read, so a
        list another writer replaced in between is never overwritten with this
        older one. Losing that race returns True, because the item changed and
        the refused write is worth making once more.

        Returns False when the item holds no page list or no smaller form exists,
        so there is no room to make here.
        """
        pages = stored_pages(item)
        if not pages:
            return False
        present = {n: item[n] for n in PAGES_STORED_ATTRIBUTES if n in item}
        present_bytes = updated_attributes_size(present)
        rest = {k: v for k, v in item.items() if k not in PAGES_STORED_ATTRIBUTES}
        budget = page_list_budget(
            updated_attributes_size(rest) + pending_bytes,
            reserve=UNWRITTEN_ATTRIBUTES_RESERVE,
        )
        if budget >= present_bytes:
            budget = present_bytes // 2
        stored = pack_pages(
            pages,
            shorten_reasons=shorten_class_reasons,
            budget=budget,
            document_key=item.get("ObjectKey"),
        )
        if updated_attributes_size(stored) >= present_bytes:
            return False

        names: Dict[str, str] = {}
        values: Dict[str, Any] = {}
        sets: List[str] = []
        removes: List[str] = []
        for name in PAGES_STORED_ATTRIBUTES:
            names[f"#{name}"] = name
            if name in stored:
                sets.append(f"#{name} = :{name}")
                values[f":{name}"] = stored[name]
            else:
                removes.append(f"#{name}")
        conditions = []
        compressed = item.get(PAGES_COMPRESSED_ATTRIBUTE)
        if compressed is not None:
            conditions.append(f"#{PAGES_COMPRESSED_ATTRIBUTE} = :OldPagesCompressed")
            values[":OldPagesCompressed"] = compressed
        else:
            conditions.append(f"attribute_not_exists(#{PAGES_COMPRESSED_ATTRIBUTE})")
        inline = item.get(PAGES_ATTRIBUTE)
        if inline is not None:
            # The count, not the list: a list compared whole would put the whole
            # inline list in the request a second time. A writer that replaced
            # the list with one of the same length in between is not detected.
            conditions.append(f"size(#{PAGES_ATTRIBUTE}) = :OldPageCount")
            values[":OldPageCount"] = len(inline)
        else:
            conditions.append(f"attribute_not_exists(#{PAGES_ATTRIBUTE})")
        expression = "SET " + ", ".join(sets)
        if removes:
            expression += " REMOVE " + ", ".join(removes)
        try:
            self.client.update_item(
                key=key,
                update_expression=expression,
                expression_attribute_names=names,
                expression_attribute_values=values,
                return_values="NONE",
                condition_expression=" AND ".join(conditions),
            )
        except DynamoDBError as e:
            if e.error_code != CONDITIONAL_CHECK_FAILED:
                raise
            logger.info(
                "The page list of %s changed before it could be stored smaller",
                item.get("ObjectKey"),
            )
            return True
        logger.warning(
            "Stored the page list of %s in %d bytes instead of %d so a write "
            "the item had no room for can be made",
            item.get("ObjectKey"),
            updated_attributes_size(stored),
            present_bytes,
        )
        return True

    def _update_making_room(
        self,
        key: Dict[str, Any],
        write: Mapping[str, Any],
        *,
        pending_bytes: int,
        shrink: Optional[
            Callable[[Mapping[str, Any]], Optional[Tuple[Dict[str, Any], int]]]
        ] = None,
    ) -> Dict[str, Any]:
        """``update_item(key, **write)``, made again after making room.

        For a write that does not store the page list (a single section, a
        status). When DynamoDB refuses it for the item's size:

        - ``shrink``, when given, is asked first for a smaller form of the write,
          from a consistent read of the item, as ``(write, pending_bytes)``. The
          section writer uses it to hold the section to the document-wide alert
          budgets (``_section_held_to_budget``). A smaller form is made at once.
        - If there is none, or it is refused for the item's size too, the stored
          page list is stored smaller (``_refit_stored_pages``) to leave the
          write's ``pending_bytes`` and the write is made once more.

        Any other error, and the last refusal, propagate.
        """
        try:
            return self.client.update_item(key=key, **write)
        except DynamoDBError as e:
            if not is_item_size_error(e):
                raise
            item = self.client.get_item(key, consistent_read=True)
            if not item:
                raise
            smaller = shrink(item) if shrink is not None else None
            if smaller is not None:
                write, pending_bytes = smaller
                try:
                    return self.client.update_item(key=key, **write)
                except DynamoDBError as again:
                    if not is_item_size_error(again):
                        raise
            if not self._refit_stored_pages(key, item, pending_bytes=pending_bytes):
                raise
            return self.client.update_item(key=key, **write)

    @staticmethod
    def _section_held_to_budget(
        item: Mapping[str, Any],
        slot: int,
        section: Section,
        section_data: Dict[str, Any],
        document_id: str,
    ) -> Optional[Dict[str, Any]]:
        """``section_data`` with its stored lists cut to the document's budgets.

        The per-section caps alone let the sections a long document's Map writes
        one by one hold many times the document-wide budgets
        (``_MAX_STORED_ALERTS_PER_DOCUMENT`` and
        ``_MAX_STORED_MISSING_REQUIRED_PER_DOCUMENT``) and fill the item on their
        own (#2499). So a section that carries either list is given what the
        budgets leave after the entries every other stored section in ``item``
        holds (the slot being written is not counted), and none when they are
        spent: before the write, from a read of ``Sections`` alone, and again if
        DynamoDB refuses the write for the item's size, from the consistent read
        made there. The first sections to be written are served first. The other
        sections are not rewritten, because a sibling Map iteration may be
        writing them; the next whole-document write fair-shares the budgets
        across every section again. Concurrent section writes can each read the
        same remaining budget, so the stored total can exceed it by what they
        write between them, and the check at a refusal is what bounds that.

        Every section is still written, with its true counts in the ``...Total``
        fields as at any capped write. Returns ``None`` when the section already
        fits the budgets, so there is nothing to cut here.
        """
        stored = [
            entry
            for index, entry in enumerate(item.get("Sections") or [])
            if index != slot and isinstance(entry, Mapping)
        ]
        alert_room = max(
            _MAX_STORED_ALERTS_PER_DOCUMENT
            - sum(len(s.get("ConfidenceThresholdAlerts") or []) for s in stored),
            0,
        )
        missing_room = max(
            _MAX_STORED_MISSING_REQUIRED_PER_DOCUMENT
            - sum(len(s.get("MissingRequiredFields") or []) for s in stored),
            0,
        )
        alerts = len(section_data.get("ConfidenceThresholdAlerts") or [])
        missing = len(section_data.get("MissingRequiredFields") or [])
        if alerts <= alert_room and missing <= missing_room:
            return None
        held = {
            name: value
            for name, value in section_data.items()
            if name
            not in (
                "ConfidenceThresholdAlerts",
                "ConfidenceThresholdAlertsTotal",
                "MissingRequiredFields",
                "MissingRequiredFieldsTotal",
            )
        }
        set_section_alerts(held, section, limit=alert_room)
        set_section_missing_required_fields(held, section, limit=missing_room)
        logger.warning(
            "Section %s of %s: storing %d of its %d confidence alerts and %d of "
            "its %d missing required fields in the tracking item, what the "
            "document-wide budgets leave after the other stored sections",
            section.section_id,
            document_id,
            len(held.get("ConfidenceThresholdAlerts") or []),
            alerts,
            len(held.get("MissingRequiredFields") or []),
            missing,
        )
        return held

    def mark_aborted(
        self,
        object_key: str,
        *,
        malware_scan_version_id: Optional[str],
        expected_status: Optional[Status] = None,
        completion_time: Optional[str] = None,
    ) -> None:
        """Write ABORTED onto the upload the caller read, and nothing else.

        A targeted ``UpdateItem`` of the status, the workflow status, the
        completion time and -- when ``expected_status`` is ``MALWARE_SCANNING`` --
        ``MalwareAbortedBeforeVerdict``. Never a write-back of the document the
        caller read: that would also write back its ``MalwareScanVersionId``, and
        a same-key re-upload between the read and the write replaces the row with
        a new upload, which the write-back would then stamp with the old
        version. A verdict for the old upload would then match the row and be
        recorded against bytes it never scanned.

        So the write is pinned to the upload the caller read:
        ``MalwareScanVersionId`` must still equal ``malware_scan_version_id``, or
        be absent when that is empty. With ``expected_status`` the stored
        ``ObjectStatus`` must also still be that value.

        Raises:
            DynamoDBError: with error_code ``ConditionalCheckFailedException``
                when the row is gone, is another upload, or has left
                ``expected_status``; the caller re-reads to find out which.
        """
        sets = [
            "#ObjectStatus = :ObjectStatus",
            "#WorkflowStatus = :WorkflowStatus",
        ]
        names = {"#ObjectStatus": "ObjectStatus", "#WorkflowStatus": "WorkflowStatus"}
        values: Dict[str, Any] = {
            ":ObjectStatus": Status.ABORTED.value,
            ":WorkflowStatus": _workflow_status_for(Status.ABORTED),
        }
        if completion_time:
            sets.append("#CompletionTime = :CompletionTime")
            names["#CompletionTime"] = "CompletionTime"
            values[":CompletionTime"] = completion_time
        if expected_status == Status.MALWARE_SCANNING:
            sets.append("#MalwareAbortedBeforeVerdict = :MalwareAbortedBeforeVerdict")
            names["#MalwareAbortedBeforeVerdict"] = "MalwareAbortedBeforeVerdict"
            values[":MalwareAbortedBeforeVerdict"] = True

        names["#MalwareScanVersionId"] = "MalwareScanVersionId"
        conditions = ["attribute_exists(PK)"]
        if malware_scan_version_id:
            conditions.append("#MalwareScanVersionId = :ReadVersionId")
            values[":ReadVersionId"] = malware_scan_version_id
        else:
            conditions.append("attribute_not_exists(#MalwareScanVersionId)")
        if expected_status is not None:
            conditions.append("#ObjectStatus = :ExpectedObjectStatus")
            values[":ExpectedObjectStatus"] = expected_status.value

        self.client.update_item(
            key={"PK": f"doc#{object_key}", "SK": "none"},
            update_expression="SET " + ", ".join(sets),
            expression_attribute_names=names,
            expression_attribute_values=values,
            return_values="NONE",
            condition_expression=" AND ".join(conditions),
        )
        logger.info(f"Marked {object_key} ABORTED")

    def update_review_attributes(
        self,
        object_key: str,
        set_attrs: Mapping[str, Any],
        remove_attrs: Sequence[str] = (),
    ) -> None:
        """Targeted write of review-queue attributes on the tracking row.

        One ``UpdateItem`` (``SET``/``REMOVE``) of only the named attributes, so
        it never races the whole-document ``update_document`` over other fields.
        Requires the row to exist (``attribute_exists(PK)``). Floats are written
        as ``Decimal``, which the resource API needs: a routing record can hold
        a run's overrides, such as a temperature.
        """
        names: Dict[str, str] = {}
        values: Dict[str, Any] = {}
        sets = []
        for i, (name, value) in enumerate(set_attrs.items()):
            names[f"#s{i}"] = name
            values[f":s{i}"] = convert_floats_to_decimal(value)
            sets.append(f"#s{i} = :s{i}")
        removes = []
        for i, name in enumerate(remove_attrs):
            if name in set_attrs:
                continue
            names[f"#r{i}"] = name
            removes.append(f"#r{i}")
        parts = []
        if sets:
            parts.append("SET " + ", ".join(sets))
        if removes:
            parts.append("REMOVE " + ", ".join(removes))
        if not parts:
            return
        self.client.update_item(
            key={"PK": f"doc#{object_key}", "SK": "none"},
            update_expression=" ".join(parts),
            expression_attribute_names=names,
            expression_attribute_values=values or None,
            return_values="NONE",
            condition_expression="attribute_exists(PK)",
        )

    def read_review_record(self, object_key: str) -> Dict[str, Any]:
        """The review attributes of a document's tracking row, read consistently.

        ``HITLReviewHistory`` and the attributes that say who finished the last
        review and in which queue cycle (``REVIEW_RECORD_ATTRIBUTES``). None of
        them is on the ``Document`` model. Empty when the row does not exist. A
        folded history is expanded, so ``HITLReviewHistory`` is the whole of it.

        Raises:
            DynamoDBError: If the DynamoDB operation fails
        """
        names = {f"#a{i}": name for i, name in enumerate(REVIEW_RECORD_ATTRIBUTES)}
        item = self.client.get_item(
            {"PK": f"doc#{object_key}", "SK": "none"},
            consistent_read=True,
            projection_expression=", ".join(names),
            expression_attribute_names=names,
        )
        return dict(expand_stored_review_history(item or {}))

    def append_review_history(
        self, object_key: str, entries: Sequence[Mapping[str, Any]]
    ) -> None:
        """Append entries to a document's ``HITLReviewHistory``.

        Appended by DynamoDB (``list_append``), as every writer of the attribute
        does, so a concurrent append is not lost, and the history folded after
        if it no longer fits (``idp_common.stored_pages``). Requires the row to
        exist.

        Raises:
            DynamoDBError: If the DynamoDB operation fails
        """
        if not entries:
            return
        try:
            append_review_history_entries(
                self.client.table,
                {
                    "Key": {"PK": f"doc#{object_key}", "SK": "none"},
                    "UpdateExpression": (
                        "SET #h = list_append(if_not_exists(#h, :empty), :entries)"
                    ),
                    "ExpressionAttributeNames": {"#h": REVIEW_HISTORY_ATTRIBUTE},
                    "ExpressionAttributeValues": {
                        ":empty": [],
                        ":entries": [dict(e) for e in entries],
                    },
                    "ConditionExpression": "attribute_exists(PK)",
                },
            )
        except ClientError as e:
            error = e.response.get("Error") or {}
            raise DynamoDBError(
                f"Update item failed: {error.get('Message')}", error.get("Code")
            ) from e
        except BotoCoreError as e:
            raise DynamoDBError(f"BotoCore error: {e}") from e

    def remove_attributes(self, object_key: str, names: Sequence[str]) -> None:
        """Remove the named attributes from a document's tracking row.

        ``update_document`` sets attributes and never removes one, so a caller
        that cleared part of a document (a result a run will produce again)
        removes the attributes that held it. Requires the row to exist.
        """
        self.update_review_attributes(object_key, {}, names)

    def record_failed_attempt_usage(
        self,
        object_key: str,
        execution_arn: str,
        attempt_id: str,
        metering: Dict[str, Any],
    ) -> None:
        """Add one failed step attempt's usage to the tracking row (#2155).

        A step that fails transiently is retried by Step Functions, and each
        attempt starts by writing the document it was given, which replaces the
        row's ``Metering``. The usage of the calls a failed attempt completed is
        therefore kept apart, in ``FailedAttemptMetering``: a map from
        ``failed_attempt_key(execution_arn, attempt_id)`` to that attempt's
        usage and the time it was recorded, as JSON. ``update_document`` never writes the map, so every failed
        attempt of the execution survives until the workflow tracker adds them to
        the execution's usage, on failure and on eventual success.

        Each attempt writes its own key, so a write repeated for the same attempt
        replaces rather than adds, and attempts of one step or of concurrent
        steps never overwrite each other. Requires the row to exist.
        """
        if not metering:
            return
        key = {"PK": f"doc#{object_key}", "SK": "none"}
        names = {"#F": FAILED_ATTEMPT_METERING_ATTRIBUTE}
        # A nested path can be SET only once its parent map exists, and one
        # expression cannot both create the map and set a key inside it.
        self.client.update_item(
            key=key,
            update_expression="SET #F = if_not_exists(#F, :empty)",
            expression_attribute_names=names,
            expression_attribute_values={":empty": {}},
            return_values="NONE",
            condition_expression="attribute_exists(PK)",
        )
        self.client.update_item(
            key=key,
            update_expression="SET #F.#k = :usage",
            expression_attribute_names={
                **names,
                "#k": failed_attempt_key(execution_arn, attempt_id),
            },
            expression_attribute_values={
                ":usage": failed_attempt_entry(metering, time.time())
            },
            return_values="NONE",
            condition_expression="attribute_exists(PK)",
        )

    def get_failed_attempt_usage(
        self, object_key: str, execution_arn: str
    ) -> "FailedAttemptUsage":
        """The failed attempts' usage recorded on the row for one execution.

        Read strongly consistently: the tracker reads it when the execution has
        ended, right after the last attempt wrote it. An entry whose usage cannot
        be parsed is skipped with a warning rather than failing the read.
        """
        item = self.client.get_item(
            {"PK": f"doc#{object_key}", "SK": "none"},
            consistent_read=True,
            projection_expression="#F",
            expression_attribute_names={"#F": FAILED_ATTEMPT_METERING_ATTRIBUTE},
        )
        entries = (item or {}).get(FAILED_ATTEMPT_METERING_ATTRIBUTE) or {}
        return summarize_failed_attempts(entries, execution_arn, time.time())

    def remove_failed_attempt_usage(
        self,
        object_key: str,
        keys: Sequence[str],
        *,
        cumulative_metering_total: Optional[Dict[str, Any]] = None,
        only_if_present: Optional[str] = None,
    ) -> bool:
        """Remove failed-attempt entries, optionally writing ``Metering`` with it.

        With ``cumulative_metering_total`` the row's ``Metering`` is set in the
        same write, which is how the tracker folds an unsuccessful execution's
        failed attempts into the row exactly once: ``only_if_present`` names one
        of the removed keys, and the write lands only while that key is still
        there. Returns False when that condition was refused (another invocation
        folded them first), True otherwise.
        """
        if not keys:
            return True
        names: Dict[str, str] = {"#F": FAILED_ATTEMPT_METERING_ATTRIBUTE}
        values: Dict[str, Any] = {}
        removes = []
        for i, entry_key in enumerate(keys):
            names[f"#k{i}"] = entry_key
            removes.append(f"#F.#k{i}")
        expression = "REMOVE " + ", ".join(removes)
        if cumulative_metering_total is not None:
            names["#Metering"] = "Metering"
            values[":Metering"] = json.dumps(cumulative_metering_total, default=str)
            expression = "SET #Metering = :Metering " + expression
        condition = "attribute_exists(PK)"
        if only_if_present is not None:
            if only_if_present in keys:
                placeholder = f"#k{list(keys).index(only_if_present)}"
            else:
                placeholder = "#present"
                names[placeholder] = only_if_present
            condition += f" AND attribute_exists(#F.{placeholder})"
        try:
            self.client.update_item(
                key={"PK": f"doc#{object_key}", "SK": "none"},
                update_expression=expression,
                expression_attribute_names=names,
                expression_attribute_values=values or None,
                return_values="NONE",
                condition_expression=condition,
            )
        except DynamoDBError as e:
            if e.error_code == CONDITIONAL_CHECK_FAILED:
                return False
            raise
        return True

    def get_document(
        self,
        object_key: str,
        *,
        consistent_read: bool = False,
        with_policy_rule_validation: bool = False,
    ) -> Optional[Document]:
        """
        Get a document from DynamoDB by its object key.

        Args:
            object_key: The object key of the document to retrieve
            consistent_read: Use a strongly consistent read. The default read
                is eventually consistent, so it can miss a write that has just
                landed; a caller re-reading to decide what happened after a
                conditional write was refused needs the current item.
            with_policy_rule_validation: Also restore ``rule_validation_result``.
                ``update_document`` stores it as a JSON string, and a read does
                not restore it from that form unless this is set. The runs that
                requeue a document read this way (saved edits, a completed
                review) depend on the result being absent: policy rule
                validation skips a document that already carries one, and those
                runs must validate again. A caller that keeps the stage's result
                (a run that starts after it) sets this.

        Returns:
            Document object if found, None otherwise

        Raises:
            DynamoDBError: If the DynamoDB operation fails
        """
        key = {
            "PK": f"doc#{object_key}",
            "SK": "none",
        }

        item = self.client.get_item(key, consistent_read=consistent_read)
        if item:
            return self._dynamodb_item_to_document(
                item, with_policy_rule_validation=with_policy_rule_validation
            )
        return None

    def claim_for_execution(self, object_key: str) -> bool:
        """Confirm, atomically, that a document has not been aborted.

        The queue processor calls this immediately before it starts a document's
        Step Functions execution. ``abortWorkflow`` has no execution to stop for
        a QUEUED document, so it writes ABORTED and relies on the processor not
        starting one; a processor that read the document just before that write
        used to start it anyway (#1612). A conditional write is evaluated
        against the item as it is at write time, which a read -- eventually
        consistent by default, and in any case taken earlier -- is not.

        The write changes nothing (``ObjectStatus`` is set to itself), so a
        claim made for a redelivered message whose document has since moved on
        cannot rewind it.

        Returns:
            True if the document exists and is not ABORTED. False if the
            condition was refused: the document is ABORTED, or there is no
            tracking record. The caller tells the two apart by reading it.

        Raises:
            DynamoDBError: If the DynamoDB operation fails for any other reason.
        """
        try:
            self.client.update_item(
                key={"PK": f"doc#{object_key}", "SK": "none"},
                update_expression="SET #ObjectStatus = #ObjectStatus",
                expression_attribute_names={"#ObjectStatus": "ObjectStatus"},
                expression_attribute_values={":Aborted": Status.ABORTED.value},
                return_values="NONE",
                condition_expression=(
                    "attribute_exists(PK) AND #ObjectStatus <> :Aborted"
                ),
            )
        except DynamoDBError as e:
            if e.error_code == CONDITIONAL_CHECK_FAILED:
                return False
            raise
        return True

    def batch_get_documents(self, object_keys: List[str]) -> List[Dict[str, Any]]:
        """Batch get document records by object keys (max 100)."""
        keys = [{"PK": f"doc#{k}", "SK": "none"} for k in object_keys]
        items = self.client.batch_get_items(keys)
        return [
            {
                "document_id": item.get("PK", "").replace("doc#", ""),
                "status": item.get("ObjectStatus", ""),
            }
            for item in items
        ]

    def list_documents(
        self,
        start_date_time: Optional[str] = None,
        end_date_time: Optional[str] = None,
        limit: Optional[int] = None,
        exclusive_start_key: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        List documents with optional date filtering.

        Uses TypeDateIndex GSI when available for efficient querying.
        Falls back to scan if GSI query fails.

        Args:
            start_date_time: Optional start datetime filter (ISO 8601)
            end_date_time: Optional end datetime filter (ISO 8601)
            limit: Optional limit on number of items to return
            exclusive_start_key: Optional key to start scanning from

        Returns:
            Dict containing documents and pagination info

        Raises:
            DynamoDBError: If the DynamoDB operation fails
        """
        # Try GSI query first (efficient)
        try:
            return self._list_documents_via_gsi(
                start_date_time, end_date_time, limit, exclusive_start_key
            )
        except Exception as e:
            logger.warning(f"GSI query failed, falling back to scan: {e}")

        # Fallback to scan
        filter_expression = None
        expression_attribute_values = {}

        if start_date_time and end_date_time:
            filter_expression = "InitialEventTime BETWEEN :start_date AND :end_date"
            expression_attribute_values[":start_date"] = start_date_time
            expression_attribute_values[":end_date"] = end_date_time
        elif start_date_time:
            filter_expression = "InitialEventTime >= :start_date"
            expression_attribute_values[":start_date"] = start_date_time
        elif end_date_time:
            filter_expression = "InitialEventTime <= :end_date"
            expression_attribute_values[":end_date"] = end_date_time

        response = self.client.scan(
            filter_expression=filter_expression,
            expression_attribute_values=(
                expression_attribute_values if expression_attribute_values else None
            ),
            limit=limit or 50,
            exclusive_start_key=exclusive_start_key,
        )

        # Convert items to Document objects
        documents = []
        for item in response.get("Items", []):
            try:
                documents.append(self._dynamodb_item_to_document(item))
            except Exception as e:
                logger.warning(f"Failed to convert item to document: {e}")

        return {
            "Documents": documents,
            "nextToken": response.get("LastEvaluatedKey"),
        }

    def _list_documents_via_gsi(
        self,
        start_date_time: Optional[str] = None,
        end_date_time: Optional[str] = None,
        limit: Optional[int] = None,
        exclusive_start_key: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """List documents using TypeDateIndex GSI for efficient querying."""
        import boto3
        from boto3.dynamodb.conditions import Key

        table = boto3.resource("dynamodb").Table(self.client.table_name)

        query_kwargs: Dict[str, Any] = {
            "IndexName": "TypeDateIndex",
            "Limit": limit or 50,
            "ScanIndexForward": False,
        }

        if start_date_time and end_date_time:
            query_kwargs["KeyConditionExpression"] = Key("ItemType").eq(
                "document"
            ) & Key("InitialEventTime").between(start_date_time, end_date_time)
        elif start_date_time:
            query_kwargs["KeyConditionExpression"] = Key("ItemType").eq(
                "document"
            ) & Key("InitialEventTime").gte(start_date_time)
        elif end_date_time:
            query_kwargs["KeyConditionExpression"] = Key("ItemType").eq(
                "document"
            ) & Key("InitialEventTime").lte(end_date_time)
        else:
            query_kwargs["KeyConditionExpression"] = Key("ItemType").eq("document")

        if exclusive_start_key:
            query_kwargs["ExclusiveStartKey"] = exclusive_start_key

        response = table.query(**query_kwargs)

        documents = []
        for item in response.get("Items", []):
            try:
                documents.append(self._dynamodb_item_to_document(item))
            except Exception as e:
                logger.warning(f"Failed to convert GSI item to document: {e}")

        return {
            "Documents": documents,
            "nextToken": response.get("LastEvaluatedKey"),
        }

    def list_documents_date_hour(
        self, date: Optional[str] = None, hour: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        List documents for a specific date and hour using the list partition.

        Args:
            date: Date in YYYY-MM-DD format (defaults to today)
            hour: Hour in 24-hour format 0-23 (defaults to current hour)

        Returns:
            Dict containing documents and pagination info

        Raises:
            DynamoDBError: If the DynamoDB operation fails
        """
        shards_in_day = 6
        shard_divider = 24 // shards_in_day

        # Use current time if not provided
        now = datetime.datetime.now()
        if date is None:
            date = now.strftime("%Y-%m-%d")
        if hour is None:
            hour = now.hour

        if hour < 0 or hour > 23:
            raise ValueError(
                "Invalid hour parameter - value should be between 0 and 23"
            )

        # Calculate shard
        hour_shard = hour // shard_divider
        shard_pad = f"{hour_shard:02d}"
        hour_pad = f"{hour:02d}"

        list_pk = f"list#{date}#s#{shard_pad}"
        sk_prefix = f"ts#{date}T{hour_pad}"

        response = self.client.query(
            key_condition_expression="PK = :pk AND begins_with(SK, :sk_prefix)",
            expression_attribute_values={
                ":pk": list_pk,
                ":sk_prefix": sk_prefix,
            },
        )

        return {
            "Documents": response.get("Items", []),
            "nextToken": response.get("LastEvaluatedKey"),
        }

    def list_documents_date_shard(
        self, date: Optional[str] = None, shard: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        List documents for a specific date and shard using the list partition.

        Args:
            date: Date in YYYY-MM-DD format (defaults to today)
            shard: Shard number (defaults to current shard)

        Returns:
            Dict containing documents and pagination info

        Raises:
            DynamoDBError: If the DynamoDB operation fails
        """
        shards_in_day = 6
        shard_divider = 24 // shards_in_day

        # Use current time if not provided
        now = datetime.datetime.now()
        if date is None:
            date = now.strftime("%Y-%m-%d")
        if shard is None:
            shard = now.hour // shard_divider

        if shard >= shards_in_day or shard < 0:
            raise ValueError(
                f"Invalid shard parameter value - must be positive and less than {shards_in_day}"
            )

        shard_pad = f"{shard:02d}"
        list_pk = f"list#{date}#s#{shard_pad}"

        response = self.client.query(
            key_condition_expression="PK = :pk",
            expression_attribute_values={
                ":pk": list_pk,
            },
        )

        return {
            "Documents": response.get("Items", []),
            "nextToken": response.get("LastEvaluatedKey"),
        }

    def update_document_status(
        self,
        document_id: str,
        status: Status,
        workflow_execution_arn: Optional[str] = None,
        condition_expression: Optional[str] = None,
        extra_attributes: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Update only the status of a document (lightweight operation).

        This method performs a minimal update that only touches the ObjectStatus field,
        reducing DynamoDB WCU consumption from ~100KB to ~500 bytes. Use this during
        parallel Map operations where multiple Lambda functions update status concurrently.

        Args:
            document_id: The ObjectKey of the document to update
            status: The new Status to set
            workflow_execution_arn: Optional workflow execution ARN
            condition_expression: Optional DynamoDB ConditionExpression. The ingest
                malware gate uses this to make its transition a compare-and-set:
                GuardDuty delivers scan results **at least once**, so an
                unconditional write would let a duplicate verdict enqueue the same
                document twice. Raises ``DynamoDBError`` with error_code
                ``ConditionalCheckFailedException`` when it does not hold, which
                the caller reads as "somebody else already decided this".
                Expression attribute names are the DynamoDB attribute names with a
                ``#`` prefix (e.g. ``#ObjectStatus``), and values are supplied via
                ``extra_attributes`` keys prefixed with ``:``.
            extra_attributes: Optional additional DynamoDB attributes to SET in the
                same write, as ``{"AttributeName": value}``. Keys beginning with
                ``:`` are treated as ConditionExpression *values* only and are not
                written. Used by the gate to land the malware verdict and the
                status in one atomic write — two writes would leave a window where
                a document reads QUARANTINED with no threat name to show.

        Returns:
            Dictionary with the updated document attributes

        Raises:
            DynamoDBError: If the DynamoDB operation fails, including when
                ``condition_expression`` does not hold.
        """
        key = {
            "PK": f"doc#{document_id}",
            "SK": "none",
        }

        workflow_status = _workflow_status_for(status)

        # Build minimal update expression
        set_expressions = [
            "#ObjectStatus = :ObjectStatus",
            "#WorkflowStatus = :WorkflowStatus",
        ]
        expression_names = {
            "#ObjectStatus": "ObjectStatus",
            "#WorkflowStatus": "WorkflowStatus",
        }
        expression_values = {
            ":ObjectStatus": status.value,
            ":WorkflowStatus": workflow_status,
        }

        if workflow_execution_arn:
            set_expressions.append("#WorkflowExecutionArn = :WorkflowExecutionArn")
            expression_names["#WorkflowExecutionArn"] = "WorkflowExecutionArn"
            expression_values[":WorkflowExecutionArn"] = workflow_execution_arn

        for attribute_name, value in (extra_attributes or {}).items():
            if attribute_name.startswith(":"):
                # A ConditionExpression value, not an attribute to write. Kept in
                # the same mapping so a caller supplies its condition and the
                # values it compares against together, rather than in two
                # arguments that can disagree.
                expression_values[attribute_name] = value
                continue
            placeholder = f"#{attribute_name}"
            value_ref = f":{attribute_name}"
            set_expressions.append(f"{placeholder} = {value_ref}")
            expression_names[placeholder] = attribute_name
            expression_values[value_ref] = value

        update_expression = "SET " + ", ".join(set_expressions)

        if condition_expression:
            # An expression attribute NAME is registered only by a SET clause,
            # i.e. by an `extra_attributes` key that does NOT begin with ':'. A
            # condition referencing a name nothing registers is accepted here,
            # rejected by DynamoDB as a ValidationException, and — because a
            # caller guarding a compare-and-set necessarily wraps it in
            # `except` — easy to swallow. The caller then believes its condition
            # did not hold when in fact it never ran. Raised rather than
            # repaired: the fix is to decide what the condition should compare,
            # and silently registering a name would write an attribute the
            # caller never asked for.
            unregistered = sorted(
                set(re.findall(r"#\w+", condition_expression)) - set(expression_names)
            )
            if unregistered:
                raise ValueError(
                    f"condition_expression references {unregistered}, which "
                    f"nothing registers. Add the bare attribute name (no ':' "
                    f"prefix) to extra_attributes so a SET clause registers it; "
                    f"registered here: {sorted(expression_names)}"
                )

        # A status write the item has no room for is made after storing the page
        # list smaller (#2499): the workflow tracker's last-resort write of a
        # finished document's status comes here.
        response = self._update_making_room(
            key,
            {
                "update_expression": update_expression,
                "expression_attribute_names": expression_names,
                "expression_attribute_values": expression_values,
                "return_values": "ALL_NEW",
                "condition_expression": condition_expression,
            },
            pending_bytes=updated_attributes_size(expression_values),
        )

        logger.info(f"Updated document status: {document_id} -> {status.value}")
        return response.get("Attributes", {})

    def update_document_section(
        self,
        document_id: str,
        section_index: Optional[int],
        section: Section,
    ) -> Dict[str, Any]:
        """
        Update a single section in a document (atomic section-level update).

        This method performs an atomic update of a single section using DynamoDB's
        SET Sections[index] = :value expression. This reduces WCU consumption from
        ~100KB to ~5KB per update and avoids read-modify-write race conditions
        during parallel Map operations.

        ``section_index`` is the section's position in the **full** document the
        caller's map iterates, and it is written unconditionally, exactly as given:
        that list is the authority during the map, because a postClassification
        hook may have added, removed or reordered sections that the stored item
        does not yet reflect.

        ``section_index=None`` is for a caller that cannot know that position — the
        assessment step, whose incoming document is the extraction step's
        single-section document, so every section sits at index 0 in it (#1690).
        The stored ``Sections`` are then read and the section is written at the
        slot carrying its ``Id`` (see ``_stored_section_index`` for which copy),
        conditional on that slot still carrying it. If none does, or the slot keeps
        changing under sibling writes, nothing is written and ``{}`` is returned
        rather than overwriting another section.

        A section carrying confidence alerts or missing required fields is held to
        what the document-wide budgets leave after the other stored sections
        (``_section_held_to_budget``), which costs one consistent read of the
        stored ``Sections`` before the write (the ``None`` path's read serves for
        both). A section carrying neither is written without a read.

        Args:
            document_id: The ObjectKey of the document to update
            section_index: The section's position in the full document, or
                ``None`` to place it by ``Id`` in the stored ``Sections``
            section: The Section object with updated data

        Returns:
            Dictionary with the updated document attributes, or ``{}`` when
            ``section_index`` is ``None`` and no stored slot carries the ``Id``

        Raises:
            DynamoDBError: If the DynamoDB operation fails
        """
        key = {
            "PK": f"doc#{document_id}",
            "SK": "none",
        }

        # Convert page IDs to integers for DynamoDB
        page_ids = []
        for page_id in section.page_ids:
            try:
                page_ids.append(int(page_id))
            except ValueError:
                logger.warning(
                    f"Skipping page ID {page_id} in section {section.section_id} - not an integer"
                )

        section_data: Dict[str, Any] = {
            "Id": section.section_id,
            "PageIds": page_ids,
            "Class": section.classification,
            "OutputJSONUri": section.extraction_result_uri or "",
        }

        # Confidence in the section's CLASS, written here for the same reason the
        # exclusion flags below are: this is a whole-map replace, so omitting a key
        # classification already persisted ERASES it. Extraction calls this writer
        # per section, which would otherwise drop the class confidence moments
        # after it was stored.
        if section.confidence is not None:
            section_data["Confidence"] = Decimal(str(float(section.confidence)))

        # Convert confidence threshold alerts. This writer updates ONE section
        # atomically: the per-section cap inside the serializer bounds the section
        # (#821), and a section carrying alerts or missing required fields is then
        # held to the document-wide budgets from a read of the stored Sections
        # (see _section_held_to_budget, #2499).
        set_section_alerts(section_data, section)
        # Whole-map replace, so this must be written here too or it is erased.
        set_section_missing_required_fields(section_data, section)

        # Persist structured processing issues. This write REPLACES the whole
        # section map (`SET #Sections[i] = :section`), so omitting them here does
        # not merely skip them — it ERASES any issues an earlier stage wrote.
        # Extraction persists through this path for immediate UI visibility
        # (patterns/unified/src/extraction_function/index.py:367), so without
        # this the section status icon stayed blank until the collate step
        # rewrote the full document.
        #
        # The truthiness guard is what CLEARS the attribute when a re-run resolved
        # every issue: the caller already replaced its own stage's issues (see
        # ExtractionService._save_results), so an empty list here means "nothing to
        # report", and a full-map replace with the key omitted deletes the stale
        # value. Do not "fix" this into an unconditional write of `[]`.
        if section.processing_issues:
            section_data["ProcessingIssues"] = serialize_processing_issues(section)

        if section.instance_count:
            section_data["InstanceCount"] = section.instance_count

        # See _document_to_update_expressions (GitHub #1581).
        if section.blueprint_unscored:
            section_data["BlueprintUnscored"] = True

        # Exclusion flags, written for the same reason ProcessingIssues are above:
        # classification sets them, then extraction calls THIS writer for every
        # section including the excluded ones it short-circuited
        # (patterns/unified/src/extraction_function/index.py:367). Because this is
        # a whole-map replace, omitting the keys would erase the flags
        # classification had already persisted, and the "Skipped" badge would
        # disappear moments after appearing.
        if section.excluded:
            section_data["Excluded"] = True
            if section.exclusion_reason:
                section_data["ExclusionReason"] = section.exclusion_reason

        if section_index is None:
            return self._write_section_by_id(key, document_id, section_data, section)

        if _carries_stored_lists(section_data):
            held = self._section_held_to_budget(
                {"Sections": self._read_stored_sections(key)},
                section_index,
                section,
                section_data,
                document_id,
            )
            if held is not None:
                section_data = held

        # Use SET Sections[index] = :value for atomic section update
        update_expression = f"SET #Sections[{section_index}] = :section"
        expression_names = {"#Sections": "Sections"}
        expression_values = {":section": section_data}

        def indexed_write(data: Dict[str, Any]) -> Dict[str, Any]:
            return {
                "update_expression": update_expression,
                "expression_attribute_names": expression_names,
                "expression_attribute_values": {":section": data},
                "return_values": "ALL_NEW",
            }

        def held_to_budget(
            item: Mapping[str, Any],
        ) -> Optional[Tuple[Dict[str, Any], int]]:
            held = self._section_held_to_budget(
                item, section_index, section, section_data, document_id
            )
            if held is None:
                return None
            return indexed_write(held), updated_attributes_size({":section": held})

        # The item may have grown since its page list was sized. If DynamoDB
        # refuses this section for the item's size, the section is held to the
        # document-wide budgets first, then room is made in the page list (#2499).
        response = self._update_making_room(
            key,
            indexed_write(section_data),
            pending_bytes=updated_attributes_size(expression_values),
            shrink=held_to_budget,
        )

        logger.info(
            f"Updated section {section_index} ({section.section_id}) for document: {document_id}"
        )
        return response.get("Attributes", {})

    def _write_section_by_id(
        self,
        key: Dict[str, Any],
        document_id: str,
        section_data: Dict[str, Any],
        section: Section,
    ) -> Dict[str, Any]:
        """Write ``section_data`` at the stored slot carrying its ``Id``, or nowhere.

        The write is conditional on the chosen slot still carrying the ``Id``: a
        sibling Map iteration may write that slot between the read and this write
        (after a hook reshaped the list), and an unconditional write would then
        overwrite another section. A refused write is resolved once more from a
        fresh read; a second refusal gives up rather than guess.
        """
        section_id = section_data["Id"]
        for _attempt in range(2):
            stored = self._read_stored_sections(key)
            slot = self._stored_section_index(
                stored, section_id, section_data.get("OutputJSONUri") or ""
            )
            if slot is None:
                logger.warning(
                    f"Not writing section {section_id} of {document_id}: no stored "
                    "section carries that Id, and the caller supplied no position, "
                    "so any slot chosen would be another section's"
                )
                return {}

            def slot_write(data: Dict[str, Any], slot: int = slot) -> Dict[str, Any]:
                return {
                    "update_expression": f"SET #Sections[{slot}] = :section",
                    "expression_attribute_names": {
                        "#Sections": "Sections",
                        "#Id": "Id",
                    },
                    "expression_attribute_values": {
                        ":section": data,
                        ":section_id": section_id,
                    },
                    "return_values": "ALL_NEW",
                    "condition_expression": f"#Sections[{slot}].#Id = :section_id",
                }

            def held_to_budget(
                item: Mapping[str, Any], slot: int = slot
            ) -> Optional[Tuple[Dict[str, Any], int]]:
                held = self._section_held_to_budget(
                    item, slot, section, section_data, document_id
                )
                if held is None:
                    return None
                return (
                    slot_write(held, slot),
                    updated_attributes_size({":section": held}),
                )

            data = section_data
            if _carries_stored_lists(section_data):
                data = (
                    self._section_held_to_budget(
                        {"Sections": stored}, slot, section, section_data, document_id
                    )
                    or section_data
                )
            try:
                response = self._update_making_room(
                    key,
                    slot_write(data),
                    pending_bytes=updated_attributes_size({":section": data}),
                    shrink=held_to_budget,
                )
            except DynamoDBError as e:
                if e.error_code != CONDITIONAL_CHECK_FAILED:
                    raise
                logger.info(
                    f"Sections[{slot}] of {document_id} changed before section "
                    f"{section_id} was written there; resolving its slot again"
                )
                continue
            logger.info(
                f"Updated section {slot} ({section_id}) for document: {document_id}"
            )
            return response.get("Attributes", {})
        logger.warning(
            f"Not writing section {section_id} of {document_id}: its slot kept "
            "changing under concurrent writes"
        )
        return {}

    def _read_stored_sections(self, key: Dict[str, Any]) -> List[Any]:
        """The stored ``Sections`` alone, from a consistent read."""
        item = self.client.get_item(
            key,
            consistent_read=True,
            projection_expression="#Sections",
            expression_attribute_names={"#Sections": "Sections"},
        )
        return list((item or {}).get("Sections") or [])

    @staticmethod
    def _stored_section_index(
        sections: Sequence[Any], section_id: str, output_uri: str
    ) -> Optional[int]:
        """The stored slot for ``section_id``: the copy extraction wrote, if any.

        After a postClassification hook reshapes the section list, the stored list
        can hold the same ``Id`` twice for a while: classification's stale copy and
        the one extraction wrote at the section's map index. Neither position rule
        picks the fresh one in every reshape (first is wrong after an insert, last
        after a removal), but the extraction result URI does, because the stale
        copy predates the extraction. On a reprocess both copies may carry the
        previous run's URI, and the first Id match is taken.
        """
        matches = [
            (index, stored)
            for index, stored in enumerate(sections)
            if isinstance(stored, Mapping) and stored.get("Id") == section_id
        ]
        if not matches:
            return None
        if output_uri:
            for index, stored in matches:
                if stored.get("OutputJSONUri") == output_uri:
                    return index
        return matches[0][0]

    # ------------------------------------------------------------------ #
    # Document runs (versions)
    #
    # Each successful processing run is recorded as an immutable item under
    # the document's partition: PK = doc#<key>, SK = run#<run_id>. The run_id
    # is timestamp-prefixed (see idp_common.document_versions.build_run_id)
    # so a SK-descending query returns newest-first.
    #
    # Run items intentionally carry RecordType="run" and NO ItemType /
    # InitialEventTime attributes: the TypeDateIndex GSI keys on
    # (ItemType, InitialEventTime), so omitting ItemType keeps run items out
    # of the GSI entirely — no index schema change, no re-hydration, no GSI
    # write amplification. Likewise the VersionCount counter maintained on
    # the doc item is NOT in the GSI's INCLUDE projection, so adding it never
    # touches the index definition.
    # ------------------------------------------------------------------ #

    def create_document_run(
        self,
        document: Document,
        run_id: str,
        manifest_uri: str,
        file_count: int = 0,
        expires_after: Optional[int] = None,
        *,
        run_kind: Optional[str] = None,
        run_outcome: Optional[str] = None,
    ) -> str:
        """
        Record an immutable run (version) item for a completed document and
        increment the document's VersionCount.

        Args:
            document: The completed Document (post-processing state)
            run_id: Run identifier (timestamp-prefixed, unique per execution)
            manifest_uri: S3 URI of the run's output-version manifest
            file_count: Number of output objects pinned by the manifest
            expires_after: Optional TTL timestamp (should match the doc item's)
            run_kind: Optional ``RunKind``: ``review_phase1`` / ``review_final``
                for the two runs of a review-queue document, else
                ``routing_rerun`` for the run a routing rule asked for
            run_outcome: Optional ``RunOutcome``: ``rerun_by_routing`` for a run
                a routing rule replaced with another one

        Returns:
            The run_id of the created run item
        """
        item: Dict[str, Any] = {
            "PK": f"doc#{document.input_key}",
            "SK": f"run#{run_id}",
            "RecordType": "run",
            "RunId": run_id,
            "ObjectKey": document.input_key,
            "ManifestUri": manifest_uri,
            "FileCount": file_count,
        }
        if run_kind:
            item["RunKind"] = run_kind
        if run_outcome:
            item["RunOutcome"] = run_outcome

        # Snapshot of the run's metadata (mirrors the doc item's attributes so
        # the UI can render a prior version with the same code paths).
        if document.completion_time:
            item["CompletionTime"] = document.completion_time
        if document.queued_time:
            item["QueuedTime"] = document.queued_time
        if document.start_time:
            item["WorkflowStartTime"] = document.start_time
        if document.initial_event_time:
            # NB: attribute is safe on run items because ItemType is absent;
            # both GSI keys are required for an item to be indexed.
            item["RunInitialEventTime"] = document.initial_event_time
        if document.workflow_execution_arn:
            item["WorkflowExecutionArn"] = document.workflow_execution_arn
        if document.config_version:
            item["ConfigVersion"] = document.config_version
        if document.config_revision is not None:
            item["ConfigRevision"] = int(document.config_revision)
        if document.config_source:
            item["ConfigSource"] = document.config_source
        if document.config_mapping_prefix:
            item["ConfigMappingPrefix"] = document.config_mapping_prefix
        # The settings a routing rule changed for this run, kept with the run
        # after a later run removes them from the document's row.
        if document.config_overrides:
            item["ConfigOverrides"] = dict(document.config_overrides)
        if document.num_pages > 0:
            item["PageCount"] = document.num_pages
        # The run record keeps this run's own usage only, not the cumulative
        # total the document row stores.
        if document.metering:
            item["Metering"] = json.dumps(document.metering, default=str)
        if document.summary_report_uri:
            item["SummaryReportUri"] = document.summary_report_uri
        if document.evaluation_report_uri:
            item["EvaluationReportUri"] = document.evaluation_report_uri
        if (
            document.rule_validation_result
            and document.rule_validation_result.output_uri
        ):
            item["RuleValidationResultUri"] = document.rule_validation_result.output_uri

        if document.sections:
            # Same document-wide alert budget as the live item writer, so a run
            # snapshot is bounded identically (#821).
            alert_budget = allocate_alert_budget(document.sections)
            missing_budget = allocate_missing_required_budget(document.sections)
            sections_data = []
            for section in document.sections:
                page_ids = []
                for page_id in section.page_ids:
                    try:
                        page_ids.append(int(page_id))
                    except ValueError:
                        continue
                section_data: Dict[str, Any] = {
                    "Id": section.section_id,
                    "PageIds": page_ids,
                    "Class": section.classification,
                    "OutputJSONUri": section.extraction_result_uri or "",
                }
                # Snapshot the per-section quality data alongside the structure,
                # exactly as update_document does for the live doc item. Without
                # these, a historical version renders "Low Confidence Fields: 0"
                # and an empty Status for every section, because the UI derives
                # both from these attributes (there is no other source once the
                # run's outputs have been overwritten).
                if section.confidence is not None:
                    section_data["Confidence"] = Decimal(str(float(section.confidence)))
                set_section_alerts(
                    section_data, section, limit=alert_budget.get(section.section_id)
                )
                set_section_missing_required_fields(
                    section_data,
                    section,
                    limit=missing_budget.get(section.section_id),
                )
                if section.processing_issues:
                    section_data["ProcessingIssues"] = serialize_processing_issues(
                        section
                    )
                if section.instance_count:
                    section_data["InstanceCount"] = section.instance_count
                if section.blueprint_unscored:
                    section_data["BlueprintUnscored"] = True
                # Snapshot the exclusion flags too, so a historical version keeps
                # the "Skipped" badge instead of showing an unexplained empty
                # section.
                if section.excluded:
                    section_data["Excluded"] = True
                    if section.exclusion_reason:
                        section_data["ExclusionReason"] = section.exclusion_reason
                sections_data.append(section_data)
            item["Sections"] = sections_data

        run_pages: List[Dict[str, Any]] = []
        if document.pages:
            pages_data = []
            for page_id, page in document.pages.items():
                try:
                    page_id_int = int(page_id)
                except ValueError:
                    continue
                page_snapshot: Dict[str, Any] = {
                    "Id": page_id_int,
                    "Class": page.classification or "",
                    "ImageUri": page.image_uri or "",
                    "TextUri": page.parsed_text_uri or page.raw_text_uri or "",
                    "OcrPageDataUri": page.ocr_page_data_uri or "",
                }
                page_snapshot.update(serialize_page_ocr_locations(page))
                # Snapshot the classification signals too (confidence, reason,
                # boundary), so a historical run can be audited for why its pages
                # were classified — and its sections split — the way they were.
                page_snapshot.update(serialize_page_classification_signals(page))
                pages_data.append(page_snapshot)
            if pages_data:
                run_pages = pages_data

        if expires_after:
            item["ExpiresAfter"] = expires_after

        if run_pages:
            # Bounded like the live item's list (#2439): a run item is the same
            # size problem, written whole once with put_item, so everything else
            # on it is known and only a small margin is reserved.
            item.update(
                pack_pages(
                    run_pages,
                    shorten_reasons=shorten_class_reasons,
                    budget=page_list_budget(
                        updated_attributes_size(item), reserve=1024
                    ),
                    document_key=document.input_key,
                )
            )

        item = convert_floats_to_decimal(item)  # type: ignore[assignment]
        # Idempotent create: EventBridge delivers Step Functions events
        # at-least-once, so the same (stable) run_id can arrive twice. Only the
        # first write should land — and only it should bump VersionCount — so a
        # redelivery does not create a phantom duplicate version or over-count.
        try:
            self.client.put_item(item, condition_expression="attribute_not_exists(PK)")
        except Exception as e:
            error_code = getattr(e, "error_code", None)
            if error_code == "ConditionalCheckFailedException":
                logger.info(
                    f"Run {run_id} already recorded for {document.input_key}; "
                    "skipping duplicate (at-least-once redelivery)"
                )
                return run_id
            raise

        # Maintain a version counter on the doc item (detail-page display).
        # Not projected into the TypeDateIndex GSI, so this is a plain
        # attribute update with no index implications.
        try:
            self.client.update_item(
                key={"PK": f"doc#{document.input_key}", "SK": "none"},
                update_expression="ADD #VersionCount :one",
                expression_attribute_names={"#VersionCount": "VersionCount"},
                expression_attribute_values={":one": 1},
                return_values="NONE",
            )
        except Exception as e:
            logger.warning(
                f"Failed to increment VersionCount for {document.input_key}: {e}"
            )

        logger.info(
            f"Created run record for {document.input_key}: run_id={run_id}, "
            f"{file_count} files pinned"
        )
        return run_id

    def list_document_runs(self, object_key: str) -> List[Dict[str, Any]]:
        """
        List all run (version) items for a document, newest first.

        Returns:
            List of run items (native Python types)
        """
        runs: List[Dict[str, Any]] = []
        exclusive_start_key = None
        while True:
            kwargs: Dict[str, Any] = {
                "key_condition_expression": "PK = :pk AND begins_with(SK, :run)",
                "expression_attribute_values": {
                    ":pk": f"doc#{object_key}",
                    ":run": "run#",
                },
            }
            if exclusive_start_key:
                kwargs["exclusive_start_key"] = exclusive_start_key
            response = self.client.query(**kwargs)
            runs.extend(expand_stored_pages(run) for run in response.get("Items", []))
            exclusive_start_key = response.get("LastEvaluatedKey")
            if not exclusive_start_key:
                break
        # run_id is timestamp-prefixed, so SK order is chronological.
        runs.sort(key=lambda r: r.get("SK", ""), reverse=True)
        return convert_decimals_to_native(runs)  # type: ignore[return-value]

    def get_document_run(
        self, object_key: str, run_id: str
    ) -> Optional[Dict[str, Any]]:
        """Get a single run (version) item for a document."""
        item = self.client.get_item({"PK": f"doc#{object_key}", "SK": f"run#{run_id}"})
        if not item:
            return None
        return convert_decimals_to_native(expand_stored_pages(item))  # type: ignore[return-value]

    def delete_document_run(self, object_key: str, run_id: str) -> bool:
        """
        Delete a run (version) item and decrement the doc's VersionCount.

        S3 artifact cleanup (the pinned object versions and the manifest) is
        the caller's responsibility — see
        idp_common.document_versions.delete_run_artifacts.
        """
        self.client.delete_item({"PK": f"doc#{object_key}", "SK": f"run#{run_id}"})
        try:
            self.client.update_item(
                key={"PK": f"doc#{object_key}", "SK": "none"},
                update_expression="ADD #VersionCount :neg",
                expression_attribute_names={"#VersionCount": "VersionCount"},
                expression_attribute_values={":neg": -1},
                return_values="NONE",
            )
        except Exception as e:
            logger.warning(f"Failed to decrement VersionCount for {object_key}: {e}")
        logger.info(f"Deleted run record for {object_key}: run_id={run_id}")
        return True

    def calculate_ttl(self, days: int = 30) -> int:
        """
        Calculate a TTL timestamp for document expiration.

        Args:
            days: Number of days until expiration

        Returns:
            Unix timestamp (seconds since epoch) for the expiration date
        """
        return calculate_ttl(days)
