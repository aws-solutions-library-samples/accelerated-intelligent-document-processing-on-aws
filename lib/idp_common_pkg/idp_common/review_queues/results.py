# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""An item's result: its outcome and answers, and what it showed.

A result is written once, with the item, when a person submits (``complete``) or
rejects an item whose queue has a questionnaire. It is stored per cycle
(``DOC#<docKey>`` / ``RESULT#<cycleId>``), never on the document, and has the
shape downstream steps read::

    {
      "queue": "customer-changes",
      "cycle_id": "1762944128000a3f9c2e1",
      "content": [{"type": "document", "key": "...", "version": "...",
                   "sections": [{"id": "1", "data_version": "..."}]}],
      "questionnaire": {"id": "customer-changes", "version": 3},
      "outcome": "complete",
      "submitted_by": {"user": "...", "kind": "person", "via": "web_ui"},
      "submitted_at": "2026-11-12T10:42:08.000Z",
      "answers": {...},
      "labels": {...}
    }

``content`` lists what the item showed as typed parts, so items that later show
several documents, none, or other content keep this shape. A document part records
the S3 version of the document and of each shown section's extracted data, so the
item can be reopened as it was while the stack's data retention keeps those
versions. A version that cannot be read is ``null``; the result is still saved. A
case item's content is its parts (``parts``), and its result adds ``drafts``, the
edited text of its editable draft parts by name.

A case item's result is also published for its workflow, as
``s3://<OutputBucket>/cases/<caseId>/<stepId>/review/result-<cycleId>.json``
(:func:`publish_case_result`); the object's S3 event resumes the step.

``submitted_by.kind`` is ``person`` (only signed-in users submit results today)
and ``via`` is the channel the client declared: ``web_ui`` or ``api``. ``sdk`` and
``cli`` are reserved for a later increment. The channel is self-reported; the user
and the kind are verified.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Literal, Mapping, Optional, Sequence

from .exceptions import ReviewValidationError
from .keys import CASE_PART_PATTERN, CYCLE_ID_RE
from .questionnaire import Questionnaire, answer_labels, check_answers_size

logger = logging.getLogger(__name__)

#: The channels a client may declare when it submits a result.
Channel = Literal["web_ui", "api"]
CHANNELS: tuple[str, ...] = ("web_ui", "api")
#: Every value ``submitted_by.via`` may hold, including the reserved ones.
ALL_CHANNELS: tuple[str, ...] = ("web_ui", "api", "sdk", "cli")
DEFAULT_CHANNEL: Channel = "api"
#: The most sections a document part lists. A document with more lists the first
#: ones and says so (``sections_truncated``); nothing is dropped silently.
MAX_CONTENT_SECTIONS = 200
#: A result, whole, always fits its DynamoDB row (400 KB). The answers are bounded
#: at 16 KB, the labels by the questionnaire (64 KB), a case item's content at 200 KB
#: and its drafts at 64 KB (``parts``), and a document's content by
#: ``MAX_CONTENT_SECTIONS``, so this is never reached by anything a limit admits.
MAX_RESULT_BYTES = 360 * 1024
#: The most result references a document keeps for one processing. Placements in
#: a row are bounded at 10 (``routing.max_consecutive_placements``); Send to review
#: can add more, and past this bound the oldest are dropped.
MAX_RESULT_REFS = 50


def _version(s3: Any, bucket: Optional[str], key: Optional[str]) -> Optional[str]:
    """The current version id of an object, or ``None`` when it cannot be read."""
    if not bucket or not key:
        return None
    reader = getattr(s3, "object_version", None)
    if reader is None:
        return None
    try:
        version = reader(bucket, key)
    except Exception:  # noqa: BLE001 — recorded as unknown, never blocks a result
        logger.warning("event=review_result_version_unreadable")
        return None
    return version if isinstance(version, str) and version else None


def _split_uri(uri: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    if not uri or not uri.startswith("s3://"):
        return None, None
    bucket, _, key = uri[len("s3://") :].partition("/")
    return (bucket or None), (key or None)


def document_part(
    *,
    s3: Any,
    doc_key: str,
    document: Any,
    section_ids: Sequence[str],
    extracted_data: str,
    input_bucket: Optional[str],
) -> dict[str, Any]:
    """The ``document`` content part of an item that showed this document.

    Sections are listed only when the item showed the extracted data (``edit`` or
    ``view_only``), each with the version of its result object.
    """
    bucket = getattr(document, "input_bucket", None) or input_bucket
    part: dict[str, Any] = {
        "type": "document",
        "key": doc_key,
        "version": _version(s3, bucket, doc_key),
        "sections": [],
    }
    if extracted_data == "hidden":
        return part
    if len(section_ids) > MAX_CONTENT_SECTIONS:
        part["sections_truncated"] = True
    by_id = {
        str(getattr(s, "section_id", "")): s
        for s in (getattr(document, "sections", None) or [])
    }
    for section_id in list(section_ids)[:MAX_CONTENT_SECTIONS]:
        section = by_id.get(str(section_id))
        result_bucket, result_key = _split_uri(
            getattr(section, "extraction_result_uri", None)
        )
        part["sections"].append(
            {
                "id": str(section_id),
                "data_version": _version(s3, result_bucket, result_key),
            }
        )
    return part


def build_result(
    *,
    queue: str,
    cycle_id: str,
    content: Sequence[Mapping[str, Any]],
    questionnaire: Questionnaire,
    outcome: Literal["complete", "rejected"],
    user: str,
    via: str,
    submitted_at: str,
    answers: Mapping[str, Any],
    drafts: Optional[Mapping[str, str]] = None,
) -> dict[str, Any]:
    """The result in its published shape. ``answers`` and ``drafts`` are already
    checked; ``drafts`` are left out of the result when ``None``."""
    result = {
        "queue": queue,
        "cycle_id": cycle_id,
        "content": [dict(part) for part in content],
        "questionnaire": {"id": questionnaire.id, "version": questionnaire.version},
        "outcome": outcome,
        "submitted_by": {"user": user, "kind": "person", "via": via},
        "submitted_at": submitted_at,
        "answers": dict(answers),
        "labels": answer_labels(questionnaire, answers),
    }
    if drafts is not None:
        result["drafts"] = dict(drafts)
    return result


def result_json(result: Mapping[str, Any]) -> str:
    """The result as compact JSON.

    Refused when its answers are over 16 KB (``ANSWERS_TOO_LARGE``, which the
    person can fix by shortening them), and, as a safety net that no limit lets
    a result reach, when the whole result would not fit its row.
    """
    check_answers_size(result.get("answers") or {})
    text = json.dumps(result, separators=(",", ":"), ensure_ascii=False)
    if len(text.encode("utf-8")) > MAX_RESULT_BYTES:
        raise ReviewValidationError(
            "RESULT_TOO_LARGE", "the result is too large to save"
        )
    return text


def case_result_key(record: Any) -> str:
    """Where a case item's result is published, in the Output bucket."""
    case = record.case
    return f"cases/{case.case_id}/{case.step_id}/review/result-{record.cycle_id}.json"


_PART = CASE_PART_PATTERN.strip("^$")
_CASE_RESULT_KEY = re.compile(
    rf"cases/({_PART})/({_PART})/review/result-({CYCLE_ID_RE.pattern.strip('^$')})\.json"
)


def case_result_ids(key: str) -> Optional[tuple[str, str, str]]:
    """The case, step and cycle ids of a key :func:`case_result_key` makes; ``None``
    for any other key."""
    match = _CASE_RESULT_KEY.fullmatch(key)
    if not match:
        return None
    case_id, step_id, cycle_id = match.groups()
    return case_id, step_id, cycle_id


def publish_case_result(
    s3: Any, bucket: str, record: Any, result: Mapping[str, Any]
) -> str:
    """Write a case item's saved result for its workflow; return the object's key.

    The result, without the content the workflow gave the item, with the
    correlation id, the case and the item, and the reason the reviewer chose. Never
    the review note, which stays out of events.
    """
    case = record.case
    latest = record.recorded_results[-1] if record.recorded_results else None
    body = {
        "correlation_id": case.correlation_id,
        "case": case.model_dump(
            include={"case_id", "workflow_id", "workflow_revision", "step_id", "seq"}
        ),
        "item": {"key": record.doc_key, "cycle_id": record.cycle_id},
        "outcome": result["outcome"],
        "reason": (
            {"key": latest.review_reason, "label": latest.review_reason_label}
            if latest is not None and latest.review_reason
            else None
        ),
        "queue": result["queue"],
        "questionnaire": result["questionnaire"],
        "submitted_by": result["submitted_by"],
        "submitted_at": result["submitted_at"],
        "answers": result["answers"],
        "labels": result["labels"],
        "drafts": result.get("drafts", {}),
    }
    key = case_result_key(record)
    s3.write_content(
        json.dumps(body, separators=(",", ":"), ensure_ascii=False),
        bucket,
        key,
        "application/json",
    )
    return key


# ------------------------------------------------------------- references


def result_ref(queue: str, cycle_id: str) -> dict[str, str]:
    """A document's reference to one result: the item's queue and cycle."""
    return {"queue": str(queue), "cycle_id": str(cycle_id)}


def with_ref(refs: Sequence[Mapping[str, Any]], queue: str, cycle_id: str) -> list:
    """``refs`` with this result's reference appended, once, oldest first.

    A reference already present (the same cycle) is not added again, so a
    re-sent finalize message leaves the list as it was.
    """
    out = [result_ref(r["queue"], r["cycle_id"]) for r in refs]
    if not any(r["cycle_id"] == cycle_id for r in out):
        out.append(result_ref(queue, cycle_id))
    if len(out) > MAX_RESULT_REFS:
        logger.warning("event=review_result_refs_trimmed count=%d", len(out))
        out = out[-MAX_RESULT_REFS:]
    return out


def resolve_results(
    refs: Sequence[Mapping[str, Any]], get_result: Any, doc_key: str
) -> list[dict[str, Any]]:
    """The results ``refs`` name, oldest first, read each time they are asked for.

    ``get_result(doc_key, cycle_id)`` is ``ReviewStore.get_result``. A reference
    whose result cannot be found is skipped with a warning, never invented.
    """
    results = []
    for ref in refs:
        cycle_id = str(ref.get("cycle_id") or "")
        result = get_result(doc_key, cycle_id) if cycle_id else None
        if result is None:
            logger.warning("event=review_result_missing")
            continue
        results.append(result)
    return results


def current_refs(
    refs: Sequence[Mapping[str, Any]], item: Optional[Mapping[str, Any]]
) -> list[dict[str, str]]:
    """The result references of a document's current processing, oldest first.

    ``refs`` are the document's own; ``item`` is its queue item as stored
    (``State``, ``ResultOutcome``, ``Queue``, ``CycleId``), or ``None``. A result
    saved moments ago, whose item is still finalizing and whose run has not yet
    recorded its reference, is included from the item. Once the run has finished
    the document's references are the record, so a reprocess, which clears them,
    never brings an old result back.
    """
    out = [result_ref(r["queue"], r["cycle_id"]) for r in refs]
    if (
        item
        and item.get("State") == "FINALIZING"
        and item.get("ResultOutcome")
        and item.get("CycleId")
        and not any(r["cycle_id"] == item["CycleId"] for r in out)
    ):
        out.append(result_ref(item.get("Queue") or "", item["CycleId"]))
    return out


def document_results(document: Any, store: Any) -> list[dict[str, Any]]:
    """The results ``document`` references, read from ``store``; ``[]`` for none."""
    refs = getattr(document, "review_results", None) or []
    doc_key = getattr(document, "input_key", None)
    if not refs or not doc_key:
        return []
    return resolve_results(refs, store.get_result, doc_key)
