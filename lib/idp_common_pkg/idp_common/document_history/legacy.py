# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The history a document has from before ``hist#`` entries were written.

A history read ends with this "legacy phase", after the document's ``hist#``
entries. It reads the sources that held a document's history before, and maps each
record that no ``hist#`` entry mirrors to a :class:`DocumentHistoryEntry` with
``legacy=True``:

* the tracking row's ``HITLReviewHistory`` entries without ``historyId``;
* the review queue's history items (``DOC#<key>`` / ``H#…``, every cycle) without
  ``Mirrored``;
* the queue item's ``RecordedResults``, only when the document has no native
  review result entry;
* each section result's ``_editHistory`` entries without ``historyId`` (read from
  S3, at most :data:`MAX_S3_WORKERS` objects at a time).

Every new write marks its source (``Mirrored`` on the queue item, ``historyId`` in
the dicts), so nothing is shown twice. The mapping of ``HITLReviewHistory`` is the
one the web UI used (``direct-edit-model.tsx`` ``documentReviewHistory``).
"""

from __future__ import annotations

import hashlib
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Optional, Sequence

from idp_common.stored_pages import (
    REVIEW_HISTORY_ATTRIBUTE,
    REVIEW_HISTORY_COMPRESSED_ATTRIBUTE,
    REVIEW_HISTORY_ELIDED_ACTION,
    stored_review_history,
)

from .events import HISTORY_EVENTS, RESULT_EVENTS
from .keys import HISTORY_SK_PREFIX, doc_pk
from .models import DocumentHistoryEntry, HistoryKind

if TYPE_CHECKING:
    from idp_common.dynamodb.client import DynamoDBClient

logger = logging.getLogger(__name__)

#: Section results read from S3 at the same time.
MAX_S3_WORKERS = 8
#: ``source`` of every entry this module builds.
LEGACY_SOURCE = "legacy"
#: The section id a Skip All Reviews record carries in ``HITLReviewHistory``.
SKIP_ALL_SECTION = "ALL_SKIPPED"

#: How a stored review result's ``review_result`` reads as a history event.
_RESULT_EVENT = {
    "accepted": "completed",
    "rerouted": "completed",
    "rejected": "rejected",
    "released": "released",
    "skipped": "removed",
    "sent_back": "sent_back",
    "moved": "moved",
}


def _text(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and value else None


def _plain(value: Any) -> Any:
    from idp_common.dynamodb.service import convert_decimals_to_native

    return convert_decimals_to_native(value)


def _digest(*parts: Any) -> str:
    raw = json.dumps(parts, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def instant_ms(at: Optional[str]) -> int:
    """Epoch milliseconds of an ISO-8601 time; 0 (the oldest) when it does not parse."""
    if not at:
        return 0
    try:
        parsed = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return 0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def _entry(
    object_key: str,
    event: str,
    at: str,
    source_id: str,
    *,
    at_ms: Optional[int] = None,
    actor: Optional[str] = None,
    cycle_id: Optional[str] = None,
    details: Optional[dict[str, Any]] = None,
) -> Optional[DocumentHistoryEntry]:
    if event not in HISTORY_EVENTS:
        logger.debug("legacy history record skipped: unknown event %r", event)
        return None
    return DocumentHistoryEntry(
        object_key=object_key,
        at=at,
        at_ms=instant_ms(at) if at_ms is None else at_ms,
        event=event,
        actor=actor,
        source=LEGACY_SOURCE,
        source_id=source_id,
        cycle_id=cycle_id,
        details=details or {},
        legacy=True,
    )


# --------------------------------------------------------------- the row


def review_history_entries(
    object_key: str, records: Optional[Iterable[Mapping[str, Any]]]
) -> list[DocumentHistoryEntry]:
    """The row's ``HITLReviewHistory`` records without ``historyId``, as entries.

    The legacy review writes ``reviewedAt`` and ``reviewedBy``/``reviewedByEmail``
    (a finished section has no ``action``; Skip All Reviews is ``skip_all``);
    ``timestamp``, ``user`` and ``action`` are read too, for records in that shape.
    """
    out: list[DocumentHistoryEntry] = []
    for raw in records or []:
        if not isinstance(raw, Mapping) or raw.get("historyId"):
            continue
        record = _plain(dict(raw))
        at = _text(record.get("timestamp")) or _text(record.get("reviewedAt"))
        section_id = _text(record.get("sectionId"))
        event = _text(record.get("action")) or (
            "section_reviewed" if section_id else None
        )
        if not at or not event:
            continue
        details: dict[str, Any] = {}
        if event == REVIEW_HISTORY_ELIDED_ACTION:
            # The marker of entries elided from a long history. Entries with a
            # historyId are still shown from their own history entries, so the
            # marker is shown only for those that had none.
            unmirrored = int(record.get("elidedUnmirrored") or 0)
            if unmirrored <= 0:
                continue
            details["elided_entries"] = unmirrored
        for key, name in (
            ("reason", "reason"),
            ("note", "note"),
            ("jobId", "job_id"),
            ("startStep", "start_step"),
            ("supersededReviewBy", "superseded_review_by"),
            ("requestedVia", "requested_via"),
        ):
            if _text(record.get(key)):
                details[name] = record[key]
        if section_id and section_id != SKIP_ALL_SECTION:
            details["section_id"] = section_id
        if record.get("resubmitted") is False:
            details["resubmitted"] = False
        entry = _entry(
            object_key,
            event,
            at,
            f"row.{_digest(record)}",
            actor=_text(record.get("user"))
            or _text(record.get("reviewedByEmail"))
            or _text(record.get("reviewedBy")),
            details=details,
        )
        if entry:
            out.append(entry)
    return out


# ------------------------------------------------------------- the queue


def queue_history_entries(
    object_key: str, items: Iterable[Mapping[str, Any]]
) -> list[DocumentHistoryEntry]:
    """The queue's ``H#`` items without ``Mirrored``, as entries (the event as is)."""
    out: list[DocumentHistoryEntry] = []
    for item in items:
        if item.get("Mirrored"):
            continue
        sk = str(item.get("SK", ""))
        try:
            _, cycle_id, ms, hex4 = sk.split("#", 3)
            at_ms = int(ms)
        except ValueError:
            logger.debug("legacy history record skipped: queue key %r", sk)
            continue
        entry = _entry(
            object_key,
            str(item.get("Event", "")),
            str(item.get("At", "")),
            f"q.{cycle_id}.{at_ms}.{hex4}",
            at_ms=at_ms,
            actor=_text(item.get("Actor")),
            cycle_id=cycle_id,
            details=_plain(dict(item.get("Details") or {})),
        )
        if entry:
            out.append(entry)
    return out


def recorded_result_entries(
    object_key: str, item: Optional[Mapping[str, Any]]
) -> list[DocumentHistoryEntry]:
    """The queue item's ``RecordedResults``, one result event each with
    ``details.review`` (the shape native result entries carry)."""
    if not item:
        return []
    from idp_common.review_queues.models import ReviewResultEntry

    cycle_id = _text(item.get("CycleId"))
    out: list[DocumentHistoryEntry] = []
    for index, raw in enumerate(item.get("RecordedResults") or []):
        try:
            result = ReviewResultEntry.from_item(raw)
        except Exception:  # noqa: BLE001 — one unreadable result skips that result
            logger.debug("legacy history record skipped: unreadable review result")
            continue
        event = _RESULT_EVENT.get(result.review_result)
        if event is None:
            logger.debug(
                "legacy history record skipped: review result %r",
                result.review_result,
            )
            continue
        entry = _entry(
            object_key,
            event,
            result.reviewed_at,
            f"rr.{cycle_id or 'none'}.{index}",
            actor=result.reviewed_by,
            cycle_id=cycle_id,
            details={"review": result.model_dump(exclude_none=True)},
        )
        if entry:
            out.append(entry)
    return out


# ------------------------------------------------------- section edits


def edit_history_entries(
    object_key: str, section_id: str, data: Optional[Mapping[str, Any]]
) -> list[DocumentHistoryEntry]:
    """A section result's ``_editHistory`` entries without ``historyId``, as
    ``field_edited`` entries with the common details
    (``section_id, changes, change_count, history_id, baseline``), mapped by
    :func:`.field_edits.entry_to_history`."""
    from .field_edits import entry_to_history

    history = (data or {}).get("_editHistory")
    if not isinstance(history, list):
        return []
    out: list[DocumentHistoryEntry] = []
    for index, raw in enumerate(history):
        if not isinstance(raw, Mapping) or raw.get("historyId"):
            continue
        source_id = (
            f"edit.{section_id}."
            f"{_digest(raw.get('timestamp'), raw.get('editedBy'), index)}"
        )
        try:
            entry = entry_to_history(
                object_key,
                section_id,
                raw,
                LEGACY_SOURCE,
                source_id=source_id,
                legacy=True,
            )
        except Exception:  # noqa: BLE001 — one unreadable entry skips that entry
            logger.debug("legacy history record skipped: unreadable edit entry")
            continue
        if entry.details.get("changes"):
            out.append(entry)
    return out


def _read_section(s3: Any, uri: str) -> Optional[dict[str, Any]]:
    from idp_common.utils import parse_s3_uri

    try:
        bucket, key = parse_s3_uri(uri)
        body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        data = json.loads(body.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 — one unreadable section skips it
        logger.warning(
            "event=document_history_legacy_section_unreadable error=%s",
            type(exc).__name__,
        )
        return None
    return data if isinstance(data, dict) else None


def section_edit_entries(
    object_key: str, sections: Sequence[Mapping[str, Any]], s3: Any
) -> list[DocumentHistoryEntry]:
    """The unmarked ``_editHistory`` entries of every section result in S3."""
    targets = [
        (str(s.get("Id", "")), str(s.get("OutputJSONUri")))
        for s in sections or []
        if isinstance(s, Mapping)
        and str(s.get("OutputJSONUri") or "").startswith("s3://")
    ]
    if not targets:
        return []
    with ThreadPoolExecutor(max_workers=min(MAX_S3_WORKERS, len(targets))) as pool:
        bodies = list(pool.map(lambda t: _read_section(s3, t[1]), targets))
    out: list[DocumentHistoryEntry] = []
    for (section_id, _), data in zip(targets, bodies):
        out.extend(edit_history_entries(object_key, section_id, data))
    return out


# -------------------------------------------------------------- collect


def _has_native_result(tracking: "DynamoDBClient", object_key: str) -> bool:
    names = {"#e": "Event", "#l": "Legacy"}
    values: dict[str, Any] = {":pk": doc_pk(object_key), ":p": HISTORY_SK_PREFIX}
    placeholders = []
    for i, event in enumerate(sorted(RESULT_EVENTS)):
        values[f":r{i}"] = event
        placeholders.append(f":r{i}")
    for page in tracking.query_pages(
        "PK = :pk AND begins_with(SK, :p)",
        expression_attribute_names=names,
        expression_attribute_values=values,
        filter_expression=(
            f"#e IN ({', '.join(placeholders)}) AND attribute_not_exists(#l)"
        ),
        projection_expression="SK",
    ):
        if page.get("Items"):
            return True
    return False


def collect(
    object_key: str,
    kind: HistoryKind = HistoryKind.ALL,
    *,
    tracking: "DynamoDBClient",
    hitl: Optional["DynamoDBClient"] = None,
    s3: Any = None,
) -> list[DocumentHistoryEntry]:
    """Every legacy entry of the document that ``kind`` keeps, newest first.

    ``hitl`` is the review queues' table; without it (a headless stack) the queue
    sources are not read. ``s3`` reads the section results (default:
    ``idp_common.s3.get_s3_client()``).
    """
    wanted = kind.events()
    reviews = wanted is None or bool(wanted - {"field_edited"})
    edits = wanted is None or "field_edited" in wanted
    row = tracking.get_item(
        {"PK": doc_pk(object_key), "SK": "none"},
        projection_expression="#h, #hc, #s",
        expression_attribute_names={
            "#s": "Sections",
            "#h": REVIEW_HISTORY_ATTRIBUTE,
            "#hc": REVIEW_HISTORY_COMPRESSED_ATTRIBUTE,
        },
    )
    entries: list[DocumentHistoryEntry] = []
    if reviews and row:
        entries.extend(review_history_entries(object_key, stored_review_history(row)))
    if reviews and hitl is not None:
        from idp_common.review_queues import keys as queue_keys

        items: list[dict[str, Any]] = []
        for page in hitl.query_pages(
            "PK = :pk AND begins_with(SK, :h)",
            expression_attribute_values={
                ":pk": queue_keys.doc_pk(object_key),
                ":h": "H#",
            },
        ):
            items.extend(page.get("Items", []))
        entries.extend(queue_history_entries(object_key, items))
        if not _has_native_result(tracking, object_key):
            entries.extend(
                recorded_result_entries(
                    object_key, hitl.get_item(queue_keys.item_key(object_key))
                )
            )
    if edits and row and row.get("Sections"):
        if s3 is None:
            from idp_common.s3 import get_s3_client

            s3 = get_s3_client()
        entries.extend(section_edit_entries(object_key, row["Sections"], s3))
    if wanted is not None:
        entries = [e for e in entries if e.event in wanted]
    # Newest first; ties keep a fixed order so offsets page consistently.
    entries.sort(key=lambda e: (e.at_ms, e.id), reverse=True)
    return entries
