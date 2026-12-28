# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Keys and item shape of document history entries in the tracking table.

An entry lives in the document's partition, beside the tracking row and the run
items: ``PK = doc#<key>``, ``SK = hist#<atMs:013d>#<source>#<sourceId>``. The row's
Put writes only ``SK = none``, so a replacement of the row keeps every entry.

Entries never carry the attributes that put an item on a tracking-table GSI or that
the row's readers key on (``FORBIDDEN_ATTRIBUTES``).
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from .models import DocumentHistoryEntry


def _to_dynamo(value: Any) -> Any:
    # Lazy: review_queues imports this package for its history twin.
    from idp_common.review_queues.models import to_dynamo

    return to_dynamo(value)


def _plain(value: Any) -> Any:
    from idp_common.dynamodb.service import convert_decimals_to_native

    return convert_decimals_to_native(value)


HISTORY_SK_PREFIX = "hist#"
RECORD_TYPE = "history"

#: Attributes a history item must never carry: GSI keys and projections of the
#: tracking table and the row attributes other readers select on.
FORBIDDEN_ATTRIBUTES = frozenset(
    {
        "ItemType",
        "InitialEventTime",
        "ObjectKey",
        "ObjectStatus",
        "Sections",
        "AttributeLookup",
        "Metering",
        "ConfidenceAlertCount",
        "QueuedTime",
        "TestSetId",
        "SubmissionSource",
        "HITLStatus",
        "HITLReviewHistory",
        "HITLReviewHistoryCompressed",
        "HITLTriggered",
        "HITLCompleted",
        "HITLPending",
        "HITLSectionsPending",
        "HITLSectionsCompleted",
        "HITLSectionsSkipped",
    }
)


def doc_pk(object_key: str) -> str:
    return f"doc#{object_key}"


def history_sk(at_ms: int, source: str, source_id: str) -> str:
    return f"{HISTORY_SK_PREFIX}{int(at_ms):013d}#{source}#{source_id}"


def history_key(entry: DocumentHistoryEntry) -> dict[str, str]:
    return {
        "PK": doc_pk(entry.object_key),
        "SK": history_sk(entry.at_ms, entry.source, entry.source_id),
    }


def to_item(entry: DocumentHistoryEntry, ttl: Optional[int]) -> dict[str, Any]:
    """The tracking-table item of ``entry`` (resource-API types)."""
    item: dict[str, Any] = {
        **history_key(entry),
        "RecordType": RECORD_TYPE,
        "At": entry.at,
        "Event": entry.event,
        "Source": entry.source,
        "SourceId": entry.source_id,
        "Details": _to_dynamo(entry.details),
    }
    if entry.actor:
        item["Actor"] = entry.actor
    if entry.cycle_id:
        item["CycleId"] = entry.cycle_id
    if entry.run_id:
        item["RunId"] = entry.run_id
    if entry.legacy:
        item["Legacy"] = True
    if ttl:
        item["ExpiresAfter"] = int(ttl)
    return item


def at_ms_from_sk(sk: str) -> int:
    return int(sk[len(HISTORY_SK_PREFIX) :].split("#", 1)[0])


def from_item(item: Mapping[str, Any]) -> DocumentHistoryEntry:
    """The entry stored as ``item``."""
    pk = str(item["PK"])
    return DocumentHistoryEntry(
        object_key=pk[len("doc#") :],
        at=str(item.get("At", "")),
        at_ms=at_ms_from_sk(str(item["SK"])),
        event=str(item["Event"]),
        actor=item.get("Actor"),
        source=str(item.get("Source", "")),
        source_id=str(item.get("SourceId", "")),
        cycle_id=item.get("CycleId"),
        run_id=item.get("RunId"),
        details=_plain(item.get("Details") or {}),
        legacy=bool(item.get("Legacy", False)),
    )


def queue_twin_put(table_name: str, h_item: Mapping[str, Any]) -> dict[str, Any]:
    """The document history ``Put`` mirroring one queue history item.

    ``h_item`` is the queue item (``PK = DOC#<key>``, ``SK = H#<cycle>#<ms>#<hex4>``)
    as ``ReviewStore.history_txn_items`` builds it. The twin takes the queue item's
    event, actor, details and TTL, and ``source_id = <cycle>.<ms>.<hex4>`` so a
    retry of the same transaction writes the same key.
    """
    pk = str(h_item["PK"])
    sk = str(h_item["SK"])
    _, cycle_id, ms, hex4 = sk.split("#", 3)
    entry = DocumentHistoryEntry(
        object_key=pk[len("DOC#") :],
        at=str(h_item["At"]),
        at_ms=int(ms),
        event=str(h_item["Event"]),
        actor=h_item.get("Actor"),
        source="queue",
        source_id=f"{cycle_id}.{int(ms)}.{hex4}",
        cycle_id=cycle_id,
        details=_plain(dict(h_item.get("Details") or {})),
    )
    return {
        "Put": {
            "TableName": table_name,
            "Item": to_item(entry, h_item.get("ExpiresAfter")),
        }
    }
