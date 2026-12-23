# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Reads of a document's history, newest first, a page at a time.

A read runs in two phases:

1. ``hist#`` entries: one Query of the document's partition,
   ``begins_with(SK, "hist#")``, ``ScanIndexForward=False``, with the kind applied
   as a ``FilterExpression`` on ``Event``. ``Limit`` bounds the items *examined*,
   so a filtered page can be short, or empty with a next position.
2. The legacy phase (:mod:`.legacy`), once the ``hist#`` entries are exhausted:
   the pre-upgrade sources, sorted newest first and paged by offset.

A position is ``{"p": "h", "k": <LastEvaluatedKey>}`` or ``{"p": "l", "o": n}``.
The API seals it (``idp_common.page_tokens``); the SDK, which runs with the
operator's AWS credentials, passes it as an unsealed base64 token
(:func:`encode_unsealed_token` / :func:`decode_unsealed_token`).
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
from typing import TYPE_CHECKING, Any, Mapping, Optional

from pydantic import BaseModel, Field

from . import legacy
from .keys import HISTORY_SK_PREFIX, doc_pk, from_item
from .models import DocumentHistoryEntry, DocumentHistoryPage, HistoryKind

if TYPE_CHECKING:
    from idp_common.dynamodb.client import DynamoDBClient

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
#: Longest unsealed token accepted.
MAX_UNSEALED_TOKEN_LENGTH = 4096


class HistoryRead(BaseModel):
    """One page of a history read and where the next page starts."""

    entries: list[DocumentHistoryEntry] = Field(default_factory=list)
    #: ``None`` when there is nothing more to read.
    next_position: Optional[dict[str, Any]] = None


def clamp_limit(limit: Any) -> int:
    """``limit`` bounded to 1..``MAX_LIMIT``; ``DEFAULT_LIMIT`` when unset."""
    if limit is None or limit == "":
        return DEFAULT_LIMIT
    try:
        value = int(limit)
    except (TypeError, ValueError) as exc:
        raise ValueError("BAD_ARGUMENT: limit must be a number") from exc
    return max(1, min(MAX_LIMIT, value))


def _bad_cursor() -> ValueError:
    return ValueError("BAD_CURSOR: nextToken is not valid")


def validate_position(
    object_key: str, position: Optional[Mapping[str, Any]]
) -> Optional[dict[str, Any]]:
    """``position`` when it is a valid position in this document's history.

    Raises ``ValueError("BAD_CURSOR: …")`` otherwise.
    """
    if position is None:
        return None
    if not isinstance(position, Mapping):
        raise _bad_cursor()
    phase = position.get("p")
    if phase == "h":
        key = position.get("k")
        if (
            not isinstance(key, Mapping)
            or set(key) != {"PK", "SK"}
            or key.get("PK") != doc_pk(object_key)
            or not str(key.get("SK", "")).startswith(HISTORY_SK_PREFIX)
        ):
            raise _bad_cursor()
        return {"p": "h", "k": {"PK": key["PK"], "SK": key["SK"]}}
    if phase == "l":
        offset = position.get("o")
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise _bad_cursor()
        return {"p": "l", "o": offset}
    raise _bad_cursor()


def _kind_filter(kind: HistoryKind) -> tuple[Optional[str], dict[str, Any]]:
    events = kind.events()
    if events is None:
        return None, {}
    values = {f":e{i}": event for i, event in enumerate(sorted(events))}
    return f"#e IN ({', '.join(values)})", values


def _entries(items: list[Mapping[str, Any]]) -> list[DocumentHistoryEntry]:
    out: list[DocumentHistoryEntry] = []
    for item in items:
        try:
            out.append(from_item(item))
        except Exception:  # noqa: BLE001 — one unreadable entry skips that entry
            logger.debug("history item skipped: unreadable event %r", item.get("Event"))
    return out


def list_history(
    tracking: "DynamoDBClient",
    object_key: str,
    kind: HistoryKind = HistoryKind.ALL,
    limit: Any = DEFAULT_LIMIT,
    position: Optional[Mapping[str, Any]] = None,
    *,
    hitl: Optional["DynamoDBClient"] = None,
    s3: Any = None,
) -> HistoryRead:
    """One page of the document's history, newest first.

    ``tracking`` reads the tracking table; ``hitl`` (optional) the review queues'
    table for the legacy phase; ``s3`` the section results. ``position`` is the
    previous page's ``next_position``.
    """
    limit = clamp_limit(limit)
    position = validate_position(object_key, position)
    entries: list[DocumentHistoryEntry] = []
    offset = 0
    if position is None or position["p"] == "h":
        filter_expression, filter_values = _kind_filter(kind)
        response = tracking.query(
            "PK = :pk AND begins_with(SK, :p)",
            {"#e": "Event"} if filter_expression else None,
            {":pk": doc_pk(object_key), ":p": HISTORY_SK_PREFIX, **filter_values},
            limit,
            position["k"] if position else None,
            scan_index_forward=False,
            filter_expression=filter_expression,
        )
        entries = _entries(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if last_key:
            return HistoryRead(
                entries=entries,
                next_position={
                    "p": "h",
                    "k": {"PK": last_key["PK"], "SK": last_key["SK"]},
                },
            )
        if len(entries) >= limit:
            return HistoryRead(entries=entries, next_position={"p": "l", "o": 0})
    else:
        offset = position["o"]
    older = legacy.collect(object_key, kind, tracking=tracking, hitl=hitl, s3=s3)
    page = older[offset : offset + (limit - len(entries))]
    end = offset + len(page)
    return HistoryRead(
        entries=entries + page,
        next_position={"p": "l", "o": end} if end < len(older) else None,
    )


# ------------------------------------------------- unsealed tokens (SDK)


def encode_unsealed_token(position: Optional[Mapping[str, Any]]) -> Optional[str]:
    """A URL-safe base64 token for ``position`` (``None`` for none)."""
    if position is None:
        return None
    raw = json.dumps(dict(position), sort_keys=True, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")


def decode_unsealed_token(token: Optional[str]) -> Optional[dict[str, Any]]:
    """The position in a token from :func:`encode_unsealed_token`.

    Raises ``ValueError("BAD_CURSOR: …")`` for a token that is not one.
    """
    if not token:
        return None
    if not isinstance(token, str) or len(token) > MAX_UNSEALED_TOKEN_LENGTH:
        raise _bad_cursor()
    try:
        value = json.loads(base64.urlsafe_b64decode(token.encode("ascii")))
    except (binascii.Error, UnicodeError, ValueError) as exc:
        raise _bad_cursor() from exc
    if not isinstance(value, dict):
        raise _bad_cursor()
    return value


def list_history_page(
    tracking: "DynamoDBClient",
    object_key: str,
    kind: HistoryKind = HistoryKind.ALL,
    limit: Any = DEFAULT_LIMIT,
    next_token: Optional[str] = None,
    *,
    hitl: Optional["DynamoDBClient"] = None,
    s3: Any = None,
) -> DocumentHistoryPage:
    """:func:`list_history` with an unsealed token (the SDK's read)."""
    read = list_history(
        tracking,
        object_key,
        kind,
        limit,
        decode_unsealed_token(next_token),
        hitl=hitl,
        s3=s3,
    )
    return DocumentHistoryPage(
        entries=read.entries, next_token=encode_unsealed_token(read.next_position)
    )
