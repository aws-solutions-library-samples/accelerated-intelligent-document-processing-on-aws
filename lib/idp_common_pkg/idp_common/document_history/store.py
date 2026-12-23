# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Writes of document history entries to the tracking table.

Every writer except a review queue records through :class:`DocumentHistoryStore`
after its own action, best-effort: a conditional Put keyed on a deterministic
``source_id``, so a retried action records once, and a failure is logged (without
the entry's details, which may hold review notes) and counted, never raised.

An entry's TTL is the tracking row's ``ExpiresAfter`` when it is written, so the
history is kept for the document's retention and never outlives the row it was
written beside. With no row there is nothing to keep a history for, and no entry is
written.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Any, Iterable, Optional, Union

from .keys import doc_pk, to_item
from .models import DocumentHistoryEntry

if TYPE_CHECKING:
    from idp_common.dynamodb.client import DynamoDBClient

logger = logging.getLogger(__name__)

#: Metric counted on every failed history write.
FAILURE_METRIC = "DocumentHistoryWriteFailures"


class _Sentinel:
    def __init__(self, name: str) -> None:
        self._name = name

    def __repr__(self) -> str:
        return self._name


#: ``row_expires_after`` result when the tracking row does not exist.
ROW_MISSING: Any = _Sentinel("ROW_MISSING")
#: ``record(expires_after=…)`` default: read the TTL from the tracking row.
USE_ROW: Any = _Sentinel("USE_ROW")


def _count_failure() -> None:
    try:
        from idp_common.metrics import put_metric

        put_metric(FAILURE_METRIC, 1)
    except Exception:  # noqa: BLE001 — metrics must not fail the writer
        logger.debug("%s metric not published", FAILURE_METRIC, exc_info=True)


def _log_failure(entry: DocumentHistoryEntry, error: BaseException) -> None:
    logger.warning(
        "event=document_history_put_failed code=%s source=%s error=%s",
        entry.event,
        entry.source,
        type(error).__name__,
    )
    _count_failure()


class DocumentHistoryStore:
    """Records and reads document history entries in the tracking table."""

    def __init__(
        self, table_name: str, *, client: Optional["DynamoDBClient"] = None
    ) -> None:
        self.table_name = table_name
        if client is None:
            from idp_common.dynamodb.client import DynamoDBClient

            client = DynamoDBClient(table_name=table_name)
        self.client = client

    # ------------------------------------------------------------------ TTL

    def row_expires_after(self, object_key: str) -> Union[int, None, Any]:
        """The tracking row's ``ExpiresAfter``; ``None`` when it has none;
        :data:`ROW_MISSING` when there is no row."""
        row = self.client.get_item(
            {"PK": doc_pk(object_key), "SK": "none"},
            projection_expression="PK, ExpiresAfter",
        )
        if row is None:
            return ROW_MISSING
        ttl = row.get("ExpiresAfter")
        return int(ttl) if ttl is not None else None

    def _resolve_ttl(self, entry: DocumentHistoryEntry, expires_after: Any) -> Any:
        if expires_after is USE_ROW:
            return self.row_expires_after(entry.object_key)
        return expires_after

    # --------------------------------------------------------------- writes

    def record(
        self, entry: DocumentHistoryEntry, *, expires_after: Any = USE_ROW
    ) -> bool:
        """Record ``entry`` once. Never raises.

        Returns ``True`` when the entry is stored (now, or by an earlier attempt of
        the same action), ``False`` when it was not written.
        """
        from idp_common.dynamodb.client import DynamoDBError

        try:
            ttl = self._resolve_ttl(entry, expires_after)
            if ttl is ROW_MISSING:
                logger.info(
                    "event=document_history_skipped reason=no_row code=%s", entry.event
                )
                return False
            self.client.put_item(
                to_item(entry, ttl), condition_expression="attribute_not_exists(SK)"
            )
            return True
        except DynamoDBError as exc:
            if getattr(exc, "error_code", None) == "ConditionalCheckFailedException":
                return True
            _log_failure(entry, exc)
            return False
        except Exception as exc:  # noqa: BLE001 — history never fails the action
            _log_failure(entry, exc)
            return False

    def record_many(
        self, entries: Iterable[DocumentHistoryEntry], *, expires_after: Any = USE_ROW
    ) -> int:
        """Record several entries in batch writes (no conditions: the keys are
        deterministic, so a repeat overwrites with the same item). Never raises.

        Returns the number of distinct entries written.
        """
        items = list(entries)
        if not items:
            return 0
        try:
            ttls: dict[str, Any] = {}
            puts: dict[str, dict[str, Any]] = {}
            for entry in items:
                if entry.object_key not in ttls:
                    ttls[entry.object_key] = self._resolve_ttl(entry, expires_after)
                ttl = ttls[entry.object_key]
                if ttl is ROW_MISSING:
                    continue
                item = to_item(entry, ttl)
                # One request per key: a batch refuses duplicate keys.
                puts.setdefault(f"{item['PK']}\n{item['SK']}", item)
            if puts:
                self.client.batch_write_items(put_items=list(puts.values()))
            return len(puts)
        except Exception as exc:  # noqa: BLE001 — history never fails the action
            _log_failure(items[0], exc)
            return 0


#: Environment variables naming the tracking table, in the order they are read.
TABLE_ENV_VARS = ("DOCUMENT_HISTORY_TABLE", "TRACKING_TABLE")


def history_store_from_env() -> Optional[DocumentHistoryStore]:
    """The store for the tracking table named by ``DOCUMENT_HISTORY_TABLE``, else
    ``TRACKING_TABLE``; ``None`` (and nothing is recorded) when neither is set."""
    for name in TABLE_ENV_VARS:
        table = os.environ.get(name)
        if table:
            return DocumentHistoryStore(table)
    return None
