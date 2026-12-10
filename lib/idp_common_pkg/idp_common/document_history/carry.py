# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Copy pre-history records into the document history before they are destroyed.

Before the history existed, field edits lived only in each section result's
``_editHistory`` and legacy reviews only in the tracking row's
``HITLReviewHistory``. Reprocess, Process Changes and a re-upload delete section
results (and a re-upload replaces the row), so just before they do, the entries
no history entry records yet (those without a ``historyId``) are copied in as
``legacy`` entries. Keys are deterministic, so copying the same record twice
writes the same item. Best-effort: nothing here raises.

The records are mapped by the legacy reader's own mappers
(:mod:`.legacy`), so a copied record has the key and the shape the read of the
unmarked sources gives it, and is never shown twice.
"""

from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterable, Optional, Sequence

from idp_common.stored_pages import (
    REVIEW_HISTORY_ATTRIBUTE,
    REVIEW_HISTORY_COMPRESSED_ATTRIBUTE,
    stored_review_history,
)

from .legacy import edit_history_entries, review_history_entries
from .models import DocumentHistoryEntry

logger = logging.getLogger(__name__)

__all__ = [
    "carry_before_row_replaced",
    "carry_review_history",
    "carry_section_edits",
    "section_id_of_uri",
]

_MAX_WORKERS = 8
_SECTION_RESULT = re.compile(r".+/sections/(?P<section>[^/]+)/result\.json$")


def section_id_of_uri(uri: str) -> Optional[str]:
    """The section id in ``…/sections/<id>/result.json``, or None."""
    match = _SECTION_RESULT.match(uri or "")
    return match.group("section") if match else None


def _read_json(s3: Any, uri: str) -> Any:
    from idp_common.utils import parse_s3_uri

    bucket, key = parse_s3_uri(uri)
    try:
        body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    except Exception as error:  # noqa: BLE001 — a missing result has nothing to copy
        code = (getattr(error, "response", None) or {}).get("Error", {}).get("Code")
        if code not in ("NoSuchKey", "404", "NotFound"):
            logger.warning(
                "event=document_history_carry_read_failed error=%s",
                type(error).__name__,
            )
        return None
    return json.loads(body)


def carry_section_edits(
    s3: Any, store: Any, object_key: str, uris: Iterable[Optional[str]]
) -> int:
    """Copy the unmarked ``_editHistory`` entries of these section results.

    ``s3`` is a boto3 S3 client, ``store`` a ``DocumentHistoryStore`` (None
    copies nothing). Returns the number of entries written. Never raises.
    """
    if store is None:
        return 0
    targets = [
        (uri, section_id)
        for uri in dict.fromkeys(u for u in uris if u)
        if (section_id := section_id_of_uri(uri)) is not None
    ]
    if not targets:
        return 0
    try:

        def entries_of(target: tuple[str, str]) -> list[DocumentHistoryEntry]:
            uri, section_id = target
            return edit_history_entries(object_key, section_id, _read_json(s3, uri))

        with ThreadPoolExecutor(
            max_workers=min(_MAX_WORKERS, len(targets)),
            thread_name_prefix="history-carry",
        ) as pool:
            entries = [e for batch in pool.map(entries_of, targets) for e in batch]
        written = store.record_many(entries) if entries else 0
    except Exception as error:  # noqa: BLE001 — carrying never fails the action
        logger.warning(
            "event=document_history_carry_failed kind=edits error=%s",
            type(error).__name__,
        )
        return 0
    if written:
        logger.info("event=document_history_carried kind=edits entries=%d", written)
    return written


def carry_review_history(
    store: Any, object_key: str, entries: Optional[Sequence[Any]]
) -> int:
    """Copy the unmarked records of a row's ``HITLReviewHistory``.

    Returns the number of entries written. Never raises.
    """
    if store is None or not entries:
        return 0
    try:
        mapped = review_history_entries(object_key, entries)
        written = store.record_many(mapped) if mapped else 0
    except Exception as error:  # noqa: BLE001 — carrying never fails the action
        logger.warning(
            "event=document_history_carry_failed kind=reviews error=%s",
            type(error).__name__,
        )
        return 0
    if written:
        logger.info("event=document_history_carried kind=reviews entries=%d", written)
    return written


def carry_before_row_replaced(s3: Any, store: Any, object_key: str) -> Optional[bool]:
    """Before a re-upload replaces the tracking row: copy the row's unmarked
    ``HITLReviewHistory`` and its section results' unmarked ``_editHistory``.

    One read of the row (``Sections``, ``HITLReviewHistory``). Returns whether a
    row existed (a re-upload), or None when that is not known (no store, or the
    read failed). Never raises.
    """
    if store is None:
        return None
    from .keys import doc_pk

    try:
        row = store.client.get_item(
            {"PK": doc_pk(object_key), "SK": "none"},
            projection_expression="PK, #s, #h, #hc",
            expression_attribute_names={
                "#s": "Sections",
                "#h": REVIEW_HISTORY_ATTRIBUTE,
                "#hc": REVIEW_HISTORY_COMPRESSED_ATTRIBUTE,
            },
        )
    except Exception as error:  # noqa: BLE001 — carrying never fails the action
        logger.warning(
            "event=document_history_carry_failed kind=row error=%s",
            type(error).__name__,
        )
        return None
    if row is None:
        return False
    carry_review_history(store, object_key, stored_review_history(row))
    carry_section_edits(
        s3,
        store,
        object_key,
        [
            section.get("OutputJSONUri")
            for section in row.get("Sections") or []
            if isinstance(section, dict)
        ],
    )
    return True
