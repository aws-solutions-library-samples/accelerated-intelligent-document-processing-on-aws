# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Field edits of a section result: the server-built ``_editHistory`` and the save.

A section result (``<document>/sections/<id>/result.json``) carries the list of
edits made to it in ``_editHistory``. The server builds that list: a client's copy
is never written, one entry is appended per save (with a ``historyId`` that names
the document history entry recording the same edit), and the list is capped. The
entry has the shape the web UI's field edits table reads::

    {"timestamp", "editedBy", "predictionEdits": {"changedFields", "changeCount",
     "diffs": {path: {"originalValue", "newValue"}}, "otherChangedKeys"?},
     "baselineEdits": {…}, "historyId", "source", "cycleId"?}

Two keys of a section result are server-owned: ``_editHistory`` (above) and
``review``, the record a finished review queue cycle writes
(``review_queues.apply_review``). A save never writes either from the posted
object; the stored values are kept. A save that changes top-level keys other than
``inference_result`` (``document_class``, ``metadata``, ``explainability_info``, …)
is written and recorded too, with those keys named in ``otherChangedKeys``.

:func:`save_section_edits` is the direct save of ``saveDocumentSectionEdits``: the
stored object must still be the one the editor loaded (``base_hash``, the sha256
of its bytes), and the Put is conditional on its ETag, so two saves from the same
base cannot both land.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from pydantic import BaseModel

from .models import DocumentHistoryEntry

logger = logging.getLogger(__name__)

__all__ = [
    "EDIT_HISTORY_KEY",
    "MAX_EDIT_HISTORY_ENTRIES",
    "REVIEW_KEY",
    "STALE_EDIT_MESSAGE",
    "SavedSection",
    "StaleEditError",
    "build_edit_entry",
    "diff_fields",
    "edit_history_id",
    "entry_to_history",
    "other_changed_keys",
    "save_section_edits",
    "server_edit",
    "sha256_hex",
    "stored_edit_history",
    "with_server_history",
]

#: The attribute of a section result that holds its edits.
EDIT_HISTORY_KEY = "_editHistory"
#: The attribute of a section result holding its review record, which only a
#: finished review queue cycle writes.
REVIEW_KEY = "review"
#: A section result keeps at most this many edit entries (the newest).
MAX_EDIT_HISTORY_ENTRIES = 100
#: The refusal of a save whose base is no longer the stored object.
STALE_EDIT_MESSAGE = "STALE_EDIT: the section was saved since you opened it; reload it"

_INFERENCE_RESULT = "inference_result"
#: S3 error codes of a conditional write that lost.
_CONFLICT_CODES = ("PreconditionFailed", "ConditionalRequestConflict", "412", "409")
_MISSING_CODES = ("NoSuchKey", "404", "NotFound")


class StaleEditError(ValueError):
    """The section (or its baseline) was saved since the editor loaded it."""

    def __init__(self, message: str = STALE_EDIT_MESSAGE) -> None:
        super().__init__(message)


class SavedSection(BaseModel):
    """What a save wrote, for the editor's next save (``SectionEditsSaved``)."""

    section_id: str
    #: The section result as stored now (the exact JSON text).
    saved_data: str
    #: sha256 of ``saved_data``'s bytes: the next save's ``base_hash``.
    base_hash: str
    baseline_data: Optional[str] = None
    baseline_base_hash: Optional[str] = None
    history_recorded: bool = False

    def to_api(self) -> dict[str, Any]:
        """The ``SectionEditsSaved`` GraphQL shape (camelCase)."""
        return {
            "sectionId": self.section_id,
            "savedData": self.saved_data,
            "baseHash": self.base_hash,
            "baselineData": self.baseline_data,
            "baselineBaseHash": self.baseline_base_hash,
            "historyRecorded": self.history_recorded,
        }


def sha256_hex(data: bytes) -> str:
    """Lowercase hex sha256 of ``data``."""
    return hashlib.sha256(data).hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _ms_of(iso: Any) -> Optional[int]:
    """Epoch milliseconds of an ISO-8601 time, or None when it does not parse."""
    if not isinstance(iso, str) or not iso:
        return None
    try:
        parsed = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def _inference(result: Any) -> Any:
    return result.get(_INFERENCE_RESULT, {}) if isinstance(result, Mapping) else {}


def diff_fields(before: Any, after: Any) -> dict[str, dict[str, Any]]:
    """Field path → ``{originalValue, newValue}`` for every value that differs,
    over the two results' ``inference_result``.

    :func:`idp_common.field_diff.diff_field_values`, the diff the Test Studio label
    edit history uses too. A leaf only one side has is a change from or to
    ``None``. List rows are matched by content, so a row removed or added is one
    change at the row's path carrying the whole row (``Lines[3]``), and only a row
    paired with a differing row is diffed value by value: compared by position,
    removing one row recorded every value of every later row as changed."""
    from idp_common.field_diff import diff_field_values

    return diff_field_values(_inference(before), _inference(after))


#: Top-level keys :func:`other_changed_keys` does not report: the extracted values
#: (diffed leaf by leaf instead) and the two server-owned keys.
_NOT_OTHER_KEYS = frozenset({_INFERENCE_RESULT, EDIT_HISTORY_KEY, REVIEW_KEY})


def other_changed_keys(before: Any, after: Any) -> list[str]:
    """The sorted top-level keys, other than ``inference_result``, ``_editHistory``
    and ``review``, whose values differ between the two results. A key only one
    side has differs. Keys rather than leaf paths, because some of these values
    (``explainability_info``) are large and a leaf diff of them would swamp the
    trail."""
    a = before if isinstance(before, Mapping) else {}
    b = after if isinstance(after, Mapping) else {}
    missing = object()
    return sorted(
        str(key)
        for key in set(a) | set(b)
        if key not in _NOT_OTHER_KEYS and a.get(key, missing) != b.get(key, missing)
    )


def _side(
    diffs: Mapping[str, Mapping[str, Any]], other_keys: Optional[list[str]] = None
) -> dict[str, Any]:
    side: dict[str, Any] = {
        "changedFields": list(diffs),
        "changeCount": len(diffs),
        "diffs": {path: dict(change) for path, change in diffs.items()},
    }
    if other_keys:
        side["otherChangedKeys"] = list(other_keys)
    return side


def edit_history_id(section_id: str, base_tag: str) -> str:
    """The deterministic id of one save: the section and the object it replaced."""
    return sha256_hex(f"{section_id}\n{base_tag}".encode("utf-8"))[:32]


def build_edit_entry(
    *,
    edited_by: str,
    prediction: Mapping[str, Mapping[str, Any]],
    baseline: Optional[Mapping[str, Mapping[str, Any]]] = None,
    history_id: str,
    source: str,
    cycle_id: Optional[str] = None,
    timestamp: Optional[str] = None,
    other_keys: Optional[list[str]] = None,
) -> dict[str, Any]:
    """One ``_editHistory`` entry, in the shape the web UI's field edits table reads.

    ``other_keys`` names the prediction's changed top-level keys outside
    ``inference_result`` (:func:`other_changed_keys`)."""
    entry: dict[str, Any] = {
        "timestamp": timestamp or _now_iso(),
        "editedBy": edited_by or "unknown",
        "predictionEdits": _side(prediction, other_keys),
        "baselineEdits": _side(baseline or {}),
        "historyId": history_id,
        "source": source,
    }
    if cycle_id:
        entry["cycleId"] = cycle_id
    return entry


def stored_edit_history(stored: Any) -> list[Any]:
    """The ``_editHistory`` list of a stored result; empty when it has none."""
    history = stored.get(EDIT_HISTORY_KEY) if isinstance(stored, Mapping) else None
    return list(history) if isinstance(history, list) else []


def with_server_history(
    stored: Any, edited: Mapping[str, Any], entry: Optional[Mapping[str, Any]]
) -> dict[str, Any]:
    """``edited`` with the server's ``_editHistory``: the stored list (any list in
    ``edited`` is discarded), plus ``entry`` when given, keeping the newest
    :data:`MAX_EDIT_HISTORY_ENTRIES`."""
    out = {k: v for k, v in edited.items() if k != EDIT_HISTORY_KEY}
    history = stored_edit_history(stored)
    if entry is not None:
        history.append(dict(entry))
    if history:
        out[EDIT_HISTORY_KEY] = history[-MAX_EDIT_HISTORY_ENTRIES:]
    return out


def _with_server_owned(
    stored: Any, edited: Mapping[str, Any], entry: Optional[Mapping[str, Any]]
) -> dict[str, Any]:
    """:func:`with_server_history`, with the stored ``review`` record in place of
    any the posted object carries (none when the stored result has none).

    Not part of :func:`with_server_history` itself: a review queue's finalize
    writes through that with a draft that has no ``review``, deliberately
    dropping the base's record of an earlier cycle before the new one is written.
    """
    out = with_server_history(stored, edited, entry)
    out.pop(REVIEW_KEY, None)
    if isinstance(stored, Mapping) and REVIEW_KEY in stored:
        out[REVIEW_KEY] = stored[REVIEW_KEY]
    return out


def server_edit(
    stored: Any,
    edited: Mapping[str, Any],
    *,
    edited_by: str,
    section_id: str,
    base_tag: str,
    source: str,
) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
    """``edited`` as the server writes it over ``stored``, and its edit entry.

    The server's ``_editHistory`` (:func:`with_server_history`) and the stored
    ``review`` record, plus one entry for the changes over ``inference_result``
    and to any other top-level key (:func:`other_changed_keys`); no entry when
    nothing changed. ``base_tag`` names the stored object (its ETag), for the
    entry's id. For a save that has no base check (the legacy section review);
    the direct save is :func:`save_section_edits`.
    """
    diffs = diff_fields(stored, edited)
    other_keys = other_changed_keys(stored, edited)
    if not diffs and not other_keys:
        return _with_server_owned(stored, edited, None), None
    entry = build_edit_entry(
        edited_by=edited_by,
        prediction=diffs,
        history_id=edit_history_id(section_id, base_tag),
        source=source,
        other_keys=other_keys,
    )
    return _with_server_owned(stored, edited, entry), entry


def _changes(side: Any) -> list[dict[str, Any]]:
    if not isinstance(side, Mapping):
        return []
    diffs = side.get("diffs") if isinstance(side.get("diffs"), Mapping) else {}
    if diffs:
        return [
            {
                "field": str(path),
                "from": (change or {}).get("originalValue"),
                "to": (change or {}).get("newValue"),
            }
            for path, change in diffs.items()
        ]
    # An entry that recorded which fields changed but not their values.
    fields = side.get("changedFields")
    return [{"field": str(f)} for f in fields] if isinstance(fields, list) else []


def _count(side: Any, changes: list[dict[str, Any]]) -> int:
    if isinstance(side, Mapping) and isinstance(side.get("changeCount"), int):
        return int(side["changeCount"])
    return len(changes)


def entry_to_history(
    object_key: str,
    section_id: str,
    edit_entry: Mapping[str, Any],
    source: str = "edit",
    *,
    source_id: Optional[str] = None,
    legacy: bool = False,
) -> DocumentHistoryEntry:
    """The ``field_edited`` document history entry of one ``_editHistory`` entry.

    The changes are the prediction's; an entry that changed only the baseline (a
    Test Studio label) gives the baseline's. ``baseline`` says whether the
    baseline was changed too. ``other_changed_keys`` (present when the entry has
    any) names the prediction's changed top-level keys outside
    ``inference_result``.
    """
    prediction = edit_entry.get("predictionEdits")
    baseline = edit_entry.get("baselineEdits")
    changes = _changes(prediction)
    count = _count(prediction, changes) if changes else 0
    if not changes:
        changes = _changes(baseline)
        count = _count(baseline, changes)
    history_id = str(source_id or edit_entry.get("historyId") or "")
    details: dict[str, Any] = {
        "section_id": str(section_id),
        "changes": changes,
        "change_count": count,
        "history_id": history_id,
        "baseline": bool(_changes(baseline)),
    }
    other_keys = (
        prediction.get("otherChangedKeys") if isinstance(prediction, Mapping) else None
    )
    if isinstance(other_keys, list) and other_keys:
        details["other_changed_keys"] = [str(key) for key in other_keys]
    return DocumentHistoryEntry.new(
        object_key,
        "field_edited",
        source=source,
        source_id=history_id,
        actor=edit_entry.get("editedByEmail") or edit_entry.get("editedBy") or None,
        cycle_id=edit_entry.get("cycleId") or None,
        details=details,
        legacy=legacy,
        now_ms=_ms_of(edit_entry.get("timestamp")),
    )


# ------------------------------------------------------------------ the save


def _error_code(error: Exception) -> str:
    response = getattr(error, "response", None) or {}
    return str((response.get("Error") or {}).get("Code") or "")


def _read(s3: Any, bucket: str, key: str) -> tuple[Optional[bytes], Optional[str]]:
    """The object's bytes and ETag; ``(None, None)`` when it does not exist."""
    from botocore.exceptions import ClientError

    try:
        response = s3.get_object(Bucket=bucket, Key=key)
    except ClientError as error:
        if _error_code(error) in _MISSING_CODES:
            return None, None
        raise
    return response["Body"].read(), response.get("ETag")


def _parse(data: Any, what: str) -> dict[str, Any]:
    value = json.loads(data) if isinstance(data, (str, bytes)) else data
    if not isinstance(value, dict):
        raise ValueError(f"BAD_ARGUMENT: {what} must be a JSON object")
    return value


def _put(s3: Any, bucket: str, key: str, body: bytes, etag: Optional[str]) -> None:
    """Write ``body`` only over the object with ``etag`` (or only where there is
    none); a lost race is a :class:`StaleEditError`."""
    from botocore.exceptions import ClientError

    condition = {"IfMatch": etag} if etag else {"IfNoneMatch": "*"}
    try:
        s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=body,
            ContentType="application/json",
            **condition,
        )
    except ClientError as error:
        if _error_code(error) in _CONFLICT_CODES:
            raise StaleEditError() from None
        raise


def _encode(data: Mapping[str, Any]) -> bytes:
    return json.dumps(data, indent=2).encode("utf-8")


def save_section_edits(
    *,
    s3: Any,
    store: Any,
    bucket: str,
    key: str,
    edited: Any,
    actor: str,
    base_hash: str,
    object_key: str,
    section_id: str,
    baseline_bucket: Optional[str] = None,
    baseline: Any = None,
    baseline_base_hash: Optional[str] = None,
    source: str = "direct-edit",
) -> SavedSection:
    """Save a section's field edits, and its baseline's, outside a review queue.

    1. The stored result must hash to ``base_hash``, and, when
       ``baseline_base_hash`` is given, the stored baseline to it; otherwise
       :class:`StaleEditError`, and nothing is written. With no
       ``baseline_base_hash`` the baseline is written over the object read here
       (or only where there is none).
    2. The changes are diffed over ``inference_result``, and the prediction's
       other top-level keys compared (:func:`other_changed_keys`). With no
       change, nothing is written and nothing is recorded.
    3. The result is written with the server's ``_editHistory`` and one new
       entry, and the stored ``review`` record (a posted one is never written),
       conditional on the stored ETag; then the baseline (in
       ``baseline_bucket`` at the same key), with the same entry, conditional on
       its ETag, or on there being none.
    4. One ``field_edited`` entry is recorded in ``store`` (best-effort; ``None``
       records nothing).

    ``s3`` is a boto3 S3 client.
    """
    edited_data = _parse(edited, "editedData")
    baseline_data = _parse(baseline, "baselineData") if baseline is not None else None
    if baseline_data is not None and not baseline_bucket:
        raise ValueError(
            "BASELINE_NOT_CONFIGURED: the evaluation baseline bucket is not configured"
        )

    stored_bytes, etag = _read(s3, bucket, key)
    if stored_bytes is None:
        raise ValueError(f"NOT_FOUND: section {section_id} has no result to edit")
    if sha256_hex(stored_bytes) != str(base_hash or "").lower():
        logger.info("event=section_edit_stale section=%s", section_id)
        raise StaleEditError()
    stored = json.loads(stored_bytes)

    stored_baseline: Optional[dict[str, Any]] = None
    baseline_bytes: Optional[bytes] = None
    baseline_etag: Optional[str] = None
    if baseline_data is not None:
        assert baseline_bucket is not None
        baseline_bytes, baseline_etag = _read(s3, baseline_bucket, key)
        current = sha256_hex(baseline_bytes) if baseline_bytes is not None else None
        # No baseline hash: the editor could not hash the baseline it loaded, so
        # there is no base to compare; the conditional Put on the ETag read here
        # still refuses a write racing this one.
        if baseline_base_hash and current != baseline_base_hash.lower():
            logger.info("event=section_edit_stale section=%s baseline=true", section_id)
            raise StaleEditError()
        stored_baseline = json.loads(baseline_bytes) if baseline_bytes else None

    prediction_diffs = diff_fields(stored, edited_data)
    other_keys = other_changed_keys(stored, edited_data)
    baseline_diffs = (
        diff_fields(stored_baseline or {}, baseline_data)
        if baseline_data is not None
        else {}
    )
    saved_text = stored_bytes.decode("utf-8")
    saved_hash = sha256_hex(stored_bytes)
    baseline_text = baseline_bytes.decode("utf-8") if baseline_bytes else None
    baseline_hash = sha256_hex(baseline_bytes) if baseline_bytes else None
    prediction_changed = bool(prediction_diffs or other_keys)
    if not prediction_changed and not baseline_diffs:
        return SavedSection(
            section_id=section_id,
            saved_data=saved_text,
            base_hash=saved_hash,
            baseline_data=baseline_text,
            baseline_base_hash=baseline_hash,
        )

    entry = build_edit_entry(
        edited_by=actor,
        prediction=prediction_diffs,
        baseline=baseline_diffs,
        history_id=edit_history_id(section_id, str(etag or saved_hash)),
        source=source,
        other_keys=other_keys,
    )
    if prediction_changed:
        body = _encode(_with_server_owned(stored, edited_data, entry))
        _put(s3, bucket, key, body, etag)
        saved_text, saved_hash = body.decode("utf-8"), sha256_hex(body)
    if baseline_diffs:
        assert baseline_bucket is not None and baseline_data is not None
        body = _encode(with_server_history(stored_baseline, baseline_data, entry))
        _put(s3, baseline_bucket, key, body, baseline_etag)
        baseline_text, baseline_hash = body.decode("utf-8"), sha256_hex(body)

    recorded = False
    if store is not None:
        recorded = store.record(entry_to_history(object_key, section_id, entry))
    logger.info(
        "event=section_edits_saved section=%s fields=%d other_keys=%d "
        "baseline_fields=%d",
        section_id,
        len(prediction_diffs),
        len(other_keys),
        len(baseline_diffs),
    )
    return SavedSection(
        section_id=section_id,
        saved_data=saved_text,
        base_hash=saved_hash,
        baseline_data=baseline_text,
        baseline_base_hash=baseline_hash,
        history_recorded=recorded,
    )
