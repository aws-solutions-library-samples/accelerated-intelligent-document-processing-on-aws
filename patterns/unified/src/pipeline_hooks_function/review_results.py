# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The review results a hook event carries (issue #1980).

A run that follows a review carries, in its document, references to the results
of the document's current processing (``review_results``: queue and cycle,
oldest first), never the answers. When the dispatcher builds a hook's event it
reads each result from the review table, every time, so a retried hook gets the
same results. They go inline as ``reviewResults``, or, when together they are
large, into the working bucket as ``reviewResultsUri``, as a document already
does.

The dispatcher imports boto3 only, so this reads the table directly. The key
layout is ``idp_common.review_queues.keys.result_key``; a test holds the two equal.

Answers are user input. Nothing here logs them; a hook must treat them as data.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from typing import Any, Callable, Dict, List, Mapping, Optional

logger = logging.getLogger()

#: Results above this, as compact JSON, go to the working bucket instead of the
#: event. A hook is invoked synchronously, with a 6 MB request limit; 64 KB keeps
#: the event small whatever the document is.
INLINE_LIMIT_BYTES = 64 * 1024
#: Where large results are written, under the working bucket.
SPILL_PREFIX = "review_results/"
#: Reads of the review table before the dispatch counts each hook as failed.
READ_ATTEMPTS = 3
#: What a hook's result says when its results could not be read.
READ_FAILED = "the review results this run references could not be read"


def result_key(doc_key: str, cycle_id: str) -> Dict[str, str]:
    """The review table key of a cycle's result (``review_queues.keys``)."""
    return {"PK": f"DOC#{doc_key}", "SK": f"RESULT#{cycle_id}"}


def document_refs(document: Any) -> List[Dict[str, str]]:
    """The result references a document carries, inline or in its wrapper."""
    if not isinstance(document, dict):
        return []
    refs = []
    for ref in document.get("review_results") or []:
        if isinstance(ref, dict) and ref.get("queue") and ref.get("cycle_id"):
            refs.append({"queue": str(ref["queue"]), "cycle_id": str(ref["cycle_id"])})
    return refs


def document_key(document: Any) -> Optional[str]:
    """The document's key: ``input_key`` inline, ``document_id`` in a wrapper."""
    if not isinstance(document, dict):
        return None
    key = document.get("input_key") or document.get("document_id") or document.get("id")
    return str(key) if key else None


def read_results(
    table: Any, doc_key: str, refs: List[Mapping[str, str]]
) -> List[Dict[str, Any]]:
    """The results ``refs`` name, oldest first. A missing one is skipped."""
    results = []
    for ref in refs:
        item = table.get_item(
            Key=result_key(doc_key, ref["cycle_id"]), ConsistentRead=True
        ).get("Item")
        text = (item or {}).get("ResultJson")
        if not text:
            logger.warning("event=review_result_missing")
            continue
        results.append(json.loads(text))
    return results


def event_fields(
    document: Any,
    *,
    table_factory: Callable[[], Any],
    s3: Any,
    working_bucket: str,
    table_name: str = "",
) -> Dict[str, Any]:
    """What a hook event gains for this document: nothing when it carries no
    references, else ``reviewResults`` or ``reviewResultsUri``.

    Raises when a result cannot be read; ``event_fields_or_error`` retries it and
    then reports it as every hook at the point failing, so each hook's ``onError``
    decides (a ``fail`` gate fails the run).
    """
    refs = document_refs(document)
    if not refs:
        return {}
    doc_key = document_key(document)
    if not doc_key or not (table_name or os.environ.get("HITL_TABLE_NAME")):
        raise RuntimeError("review results are referenced but cannot be read")
    results = read_results(table_factory(), doc_key, refs)
    body = json.dumps(results, separators=(",", ":"), ensure_ascii=False)
    if len(body.encode("utf-8")) <= INLINE_LIMIT_BYTES:
        return {"reviewResults": results}
    if not working_bucket:
        raise RuntimeError("review results are too large to inline and no bucket")
    key = f"{SPILL_PREFIX}{uuid.uuid4().hex}.json"
    s3.put_object(
        Bucket=working_bucket,
        Key=key,
        Body=body.encode("utf-8"),
        ContentType="application/json",
    )
    return {"reviewResultsUri": f"s3://{working_bucket}/{key}"}


def event_fields_or_error(
    document: Any,
    *,
    table_factory: Callable[[], Any],
    s3: Any,
    working_bucket: str,
    table_name: str = "",
    attempts: int = READ_ATTEMPTS,
    sleep: Optional[Callable[[float], None]] = None,
) -> "tuple[Dict[str, Any], Optional[str]]":
    """``event_fields``, retried; ``({}, reason)`` when it still fails.

    The caller treats the reason as every hook at the point failing, so each
    hook's ``onError`` applies. Never logs a result.
    """
    for attempt in range(1, attempts + 1):
        try:
            return (
                event_fields(
                    document,
                    table_factory=table_factory,
                    s3=s3,
                    working_bucket=working_bucket,
                    table_name=table_name,
                ),
                None,
            )
        except Exception as exc:  # noqa: BLE001 — reported as a hook failure
            logger.warning(
                "event=review_results_unreadable attempt=%d error=%s",
                attempt,
                type(exc).__name__,
            )
            if attempt < attempts:
                (sleep or time.sleep)(0.5 * attempt)
    return {}, READ_FAILED
