# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""All DynamoDB access for review queues, through ``DynamoDBClient``.

Queue items are written whole: :meth:`ReviewStore.replace_item` puts the full
record under an optimistic ``Version`` condition and derives the sparse GSI keys
from its state (:func:`index_attributes`), so a state and its index placement
can't disagree. Drafts, history, counters and the registry are separate items in
the same table (see :mod:`.keys`).

With ``document_history_table`` set, a document's queue history item has a twin:
the document history entry (``idp_common.document_history``) in the tracking table,
written in the same transaction, and the queue item is marked ``Mirrored`` so the
history read does not show it twice. A case item's history has no twin.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any, Callable, Iterator, Mapping, Optional, Sequence

from idp_common.dynamodb.client import (
    CONDITIONAL_CHECK_FAILED,
    DynamoDBClient,
    DynamoDBError,
)

from . import keys
from .exceptions import ReviewValidationError
from .models import DraftRecord, HistoryEntry, QueueRef, ReviewItemRecord, to_dynamo
from .queue_defs import QueueDefStore
from .statuses import TERMINAL_ITEM_STATES, QueueItemState

logger = logging.getLogger(__name__)

#: History entries kept per cycle; further entries are dropped (HistoryTruncated).
MAX_HISTORY_PER_CYCLE = 200

_INDEX_ATTRIBUTES = (
    "QueuePK",
    "QueueSK",
    "OpenPK",
    "QueueProfilePK",
    "OwnerPK",
    "OwnerSK",
    "SweepPK",
    "SweepSK",
)
_NAMES = {"#st": "State", "#v": "Version"}


def index_attributes(record: ReviewItemRecord) -> dict[str, str]:
    """The GSI key attributes an item carries in its current state."""
    state = record.state
    out: dict[str, str] = {}
    if state in (QueueItemState.OPEN.value, QueueItemState.CLAIMED.value):
        out["QueuePK"] = record.ref.partition
        out["QueueSK"] = keys.queue_sk(record.enqueued_at_ms, record.doc_key)
        if record.profile:
            out["QueueProfilePK"] = keys.queue_profile_pk(record.queue, record.profile)
    if state == QueueItemState.OPEN.value:
        out["OpenPK"] = record.ref.partition
    if state == QueueItemState.CLAIMED.value and record.owner_key:
        out["OwnerPK"] = keys.owner_pk(record.owner_key)
        out["OwnerSK"] = keys.owner_sk(
            record.claimed_at_ms or record.enqueued_at_ms, record.doc_key
        )
    if (
        state
        in (
            QueueItemState.HOLDING.value,
            QueueItemState.CLAIMED.value,
            QueueItemState.FINALIZING.value,
        )
        and record.sweep_at_ms is not None
    ):
        out.update(keys.sweep_keys(record.sweep_at_ms, record.doc_key))
    return out


def item_to_dynamo(record: ReviewItemRecord) -> dict[str, Any]:
    item = keys.item_key(record.doc_key)
    item.update(record.to_attributes())
    item.update(index_attributes(record))
    return item


def is_condition_failure(exc: Exception) -> bool:
    return isinstance(exc, DynamoDBError) and exc.error_code == CONDITIONAL_CHECK_FAILED


def _refuse_case_key(record: ReviewItemRecord) -> None:
    """Refuse a document's item under a case key, which is a case item's partition."""
    if record.subject == "case":
        logger.warning("Rejecting a review placement: CASE_KEY")
        raise ReviewValidationError(
            "CASE_KEY", "a document whose key has a case item's shape can't be reviewed"
        )


def _after_condition(
    sort_name: str, start_key: Optional[dict[str, Any]], after: Optional[str]
) -> tuple[str, Optional[dict[str, Any]]]:
    """The range condition that resumes a query strictly after a sort key."""
    if start_key is not None and after is not None:
        raise ValueError("give start_key or after, not both")
    if after is None:
        return "", None
    return f" AND {sort_name} > :after", {":after": after}


class ReviewStore:
    """Data access for the HITLTable."""

    def __init__(
        self,
        table_name: str,
        region: Optional[str] = None,
        client: Optional[DynamoDBClient] = None,
        client_factory: Optional[Callable[[], DynamoDBClient]] = None,
        document_history_table: Optional[str] = None,
    ):
        self.table_name = table_name
        #: The tracking table that gets each history item's document twin, or
        #: ``None`` for no twin.
        self.document_history_table = document_history_table or None
        self._client_factory = client_factory or (
            lambda: DynamoDBClient(table_name=table_name, region=region)
        )
        self._client = client
        self._lock = threading.Lock()
        self._local = threading.local()
        self._queue_defs: Optional[QueueDefStore] = None
        #: ``(queue, profile)`` pairs whose ``QPROF#`` row this store has written.
        #: The rows are never deleted, so a pair written once needs no further write.
        self._known_queue_profiles: set[tuple[str, str]] = set()

    @property
    def queue_defs(self) -> QueueDefStore:
        """The system-wide queue definitions in this table (cached briefly)."""
        if self._queue_defs is None:
            with self._lock:
                if self._queue_defs is None:
                    self._queue_defs = QueueDefStore(lambda: self.client)
        return self._queue_defs

    @property
    def client(self) -> DynamoDBClient:
        """Built on first use, never at construction (no client at import)."""
        if self._client is None:
            with self._lock:
                if self._client is None:
                    self._client = self._client_factory()
        return self._client

    def thread_client(self) -> DynamoDBClient:
        """A client owned by the calling thread (boto3 resources aren't thread-safe)."""
        client = getattr(self._local, "client", None)
        if client is None:
            client = self._client_factory()
            self._local.client = client
        return client

    # ------------------------------------------------------------------ items

    def get_item(
        self, doc_key: str, *, client: Optional[DynamoDBClient] = None
    ) -> Optional[ReviewItemRecord]:
        raw = (client or self.client).get_item(
            keys.item_key(doc_key), consistent_read=True
        )
        return None if raw is None else ReviewItemRecord.from_item(raw)

    def put_holding(
        self,
        record: ReviewItemRecord,
        *,
        supersede: Optional[ReviewItemRecord] = None,
        history: Sequence[dict[str, Any]] = (),
    ) -> None:
        """Write a HOLDING item for a phase-1 execution (D14).

        Without ``supersede``: create, or overwrite an item of the same
        execution (retry) or a terminal one. With ``supersede``: replace the old
        live cycle in one transaction, releasing its owner's claim slot, with
        ``history`` (``history_txn_items``) last.
        """
        _refuse_case_key(record)
        item = item_to_dynamo(record)
        if supersede is None:
            values: dict[str, Any] = {":arn": record.phase1_execution_arn or ""}
            terminal = sorted(s.value for s in TERMINAL_ITEM_STATES)
            for i, state in enumerate(terminal):
                values[f":t{i}"] = state
            in_list = ", ".join(f":t{i}" for i in range(len(terminal)))
            self.client.put_item(
                item,
                condition_expression=(
                    "attribute_not_exists(PK) OR Phase1ExecutionArn = :arn "
                    f"OR #st IN ({in_list})"
                ),
                expression_attribute_names={"#st": "State"},
                expression_attribute_values=values,
            )
            return
        txn: list[dict[str, Any]] = [
            {
                "Put": {
                    "Item": item,
                    "ConditionExpression": "#v = :old",
                    "ExpressionAttributeNames": {"#v": "Version"},
                    "ExpressionAttributeValues": {":old": supersede.version},
                }
            }
        ]
        if supersede.state == QueueItemState.CLAIMED.value and supersede.owner_key:
            txn.append(
                self.counter_txn_item(
                    supersede.owner_key, -1, now_iso=record.enqueued_at
                )
            )
        txn.extend(history)
        self.client.transact_write_items(txn)

    def put_manual_holding(
        self,
        record: ReviewItemRecord,
        *,
        replaces: Optional[ReviewItemRecord],
        history: Sequence[dict[str, Any]] = (),
    ) -> None:
        """Create a Send to review item (HOLDING, no phase-1 run).

        Allowed only where the document has no item, or its item's cycle has ended
        (complete, rejected or withdrawn) at the ``Version`` read. Raises
        ``DynamoDBTransactionCanceledError`` when that no longer holds.
        """
        _refuse_case_key(record)
        self._put_new_cycle(record, replaces=replaces, history=history)

    def put_case_item(
        self,
        record: ReviewItemRecord,
        *,
        replaces: Optional[ReviewItemRecord],
        history: Sequence[dict[str, Any]] = (),
        content_json: Optional[str] = None,
    ) -> None:
        """Create a case item, under the condition :meth:`put_manual_holding` has,
        with its cycle's content parts (``parts.content_json``) when it has any."""
        if record.subject != "case":
            raise ValueError("put_case_item writes case items only")
        content = []
        if content_json:
            item: dict[str, Any] = {
                **keys.content_key(record.doc_key, record.cycle_id),
                "ContentJson": content_json,
            }
            if record.expires_after:
                item["ExpiresAfter"] = record.expires_after
            content.append({"Put": {"Item": item}})
        self._put_new_cycle(record, replaces=replaces, history=[*content, *history])

    def _put_new_cycle(
        self,
        record: ReviewItemRecord,
        *,
        replaces: Optional[ReviewItemRecord],
        history: Sequence[dict[str, Any]],
    ) -> None:
        terminal = (
            QueueItemState.COMPLETE.value,
            QueueItemState.REJECTED.value,
            QueueItemState.WITHDRAWN.value,
        )
        put: dict[str, Any] = {"Item": item_to_dynamo(record)}
        if replaces is None:
            put["ConditionExpression"] = "attribute_not_exists(PK)"
        else:
            put["ConditionExpression"] = "#v = :old AND #st IN (:t0, :t1, :t2)"
            put["ExpressionAttributeNames"] = {"#v": "Version", "#st": "State"}
            put["ExpressionAttributeValues"] = to_dynamo(
                {
                    ":old": replaces.version,
                    ":t0": terminal[0],
                    ":t1": terminal[1],
                    ":t2": terminal[2],
                }
            )
        self._ensure_queue_profile(record)
        self.client.transact_write_items([{"Put": put}, *history])

    def delete_item_if_cycle(self, doc_key: str, cycle_id: str) -> None:
        """Delete the document's item only while it is still ``cycle_id``'s."""
        self.client.delete_item(
            keys.item_key(doc_key),
            condition_expression="CycleId = :c",
            expression_attribute_values={":c": cycle_id},
        )

    def replace_txn_item(
        self,
        record: ReviewItemRecord,
        *,
        expected_version: int,
        condition: Optional[str] = None,
        values: Optional[Mapping[str, Any]] = None,
        names: Optional[Mapping[str, str]] = None,
    ) -> dict[str, Any]:
        """A transact ``Put`` of the whole item, conditional on its Version."""
        expr = "#v = :expected"
        if condition:
            expr = f"{expr} AND ({condition})"
        all_values = {":expected": expected_version, **to_dynamo(dict(values or {}))}
        all_names = {**_NAMES, **dict(names or {})}
        # Only names the expression uses may be sent.
        used_names = {k: v for k, v in all_names.items() if k in expr}
        return {
            "Put": {
                "Item": item_to_dynamo(record),
                "ConditionExpression": expr,
                "ExpressionAttributeNames": used_names,
                "ExpressionAttributeValues": all_values,
            }
        }

    def replace_item(
        self,
        record: ReviewItemRecord,
        *,
        expected_version: int,
        condition: Optional[str] = None,
        values: Optional[Mapping[str, Any]] = None,
        names: Optional[Mapping[str, str]] = None,
        extra_txn: Sequence[dict[str, Any]] = (),
        client: Optional[DynamoDBClient] = None,
    ) -> None:
        """Replace the item (``record.version`` must already be the new value).

        Index 0 of the transaction is always the item, so callers read
        ``reason_code(0)`` for the item's condition and ``reason_code(1..)`` for
        ``extra_txn``.
        """
        self._ensure_queue_profile(record)
        txn = [
            self.replace_txn_item(
                record,
                expected_version=expected_version,
                condition=condition,
                values=values,
                names=names,
            ),
            *extra_txn,
        ]
        (client or self.client).transact_write_items(txn)

    # ------------------------------------------------- queue profiles (QPROF#)

    def _ensure_queue_profile(self, record: ReviewItemRecord) -> None:
        """Write the ``QPROF#`` row of the item's queue and profile before the item,
        unless this store has written it already.

        Before, and never after, so an item in ``QueueProfileIndex`` is never in a
        partition the scoped read does not know to read: a write that then fails
        leaves a row naming a profile with no item, which costs one empty read. A
        failure here raises, so the item is not written either.
        """
        if "QueueProfilePK" not in index_attributes(record):
            return
        pair = (record.queue, str(record.profile))
        if pair not in self._known_queue_profiles:
            self.put_queue_profile(*pair)

    def put_queue_profile(self, queue: str, profile: str) -> None:
        """Record that ``profile`` has items in ``queue`` (idempotent)."""
        self.client.update_item(
            keys.queue_profile_key(queue, profile),
            "SET Profile = :p, QueueId = :q",
            expression_attribute_values={":p": profile, ":q": queue},
            return_values="NONE",
        )
        with self._lock:
            self._known_queue_profiles.add((queue, profile))

    def queue_profiles(
        self, queue: str, *, client: Optional[DynamoDBClient] = None
    ) -> list[str]:
        """Every profile that has had an item in ``queue``, sorted."""
        names: set[str] = set()
        for page in (client or self.client).query_pages(
            "PK = :pk",
            expression_attribute_values={":pk": keys.queue_profiles_pk(queue)},
            consistent_read=True,
        ):
            for row in page.get("Items", []):
                if row.get("Profile"):
                    names.add(str(row["Profile"]))
        return sorted(names)

    def query_queue_profile(
        self,
        queue: str,
        profile: str,
        *,
        open_only: bool,
        limit: int,
        after: Optional[str] = None,
        client: Optional[DynamoDBClient] = None,
    ) -> tuple[list[ReviewItemRecord], bool]:
        """Up to ``limit`` items of one profile in a queue, oldest first, strictly
        after the ``QueueSK`` ``after``; and whether the profile has more.

        OPEN only filters CLAIMED items out, following pages until ``limit`` items
        are found or the profile's items end: a queue's claimed items of one profile
        are bounded by its reviewers' claims, so the filter reads few extra items.
        """
        names = {"#pk": "QueueProfilePK"}
        values: dict[str, Any] = {":h": keys.queue_profile_pk(queue, profile)}
        condition = "#pk = :h"
        if after is not None:
            names["#sk"] = "QueueSK"
            condition += " AND #sk > :after"
            values[":after"] = after
        filter_expression = None
        if open_only:
            names["#st"] = "State"
            values[":open"] = QueueItemState.OPEN.value
            filter_expression = "#st = :open"
        found: list[ReviewItemRecord] = []
        start: Optional[dict[str, Any]] = None
        while True:
            response = (client or self.client).query(
                condition,
                names,
                values,
                limit - len(found) if filter_expression is None else max(limit, 25),
                start,
                index_name=keys.QUEUE_PROFILE_INDEX,
                scan_index_forward=True,
                filter_expression=filter_expression,
            )
            for raw in response.get("Items", []):
                if len(found) >= limit:
                    return found, True
                found.append(ReviewItemRecord.from_item(raw))
            start = response.get("LastEvaluatedKey")
            if not start:
                return found, False
            if len(found) >= limit:
                return found, True

    def count_queue_profile(
        self,
        queue: str,
        profile: str,
        *,
        open_only: bool,
        client: Optional[DynamoDBClient] = None,
    ) -> int:
        """How many of a queue's items of one profile are OPEN (or OPEN and CLAIMED)."""
        names = {"#pk": "QueueProfilePK"}
        values: dict[str, Any] = {":h": keys.queue_profile_pk(queue, profile)}
        filter_expression = None
        if open_only:
            names["#st"] = "State"
            values[":open"] = QueueItemState.OPEN.value
            filter_expression = "#st = :open"
        return (client or self.client).query_count(
            "#pk = :h",
            expression_attribute_names=names,
            expression_attribute_values=values,
            index_name=keys.QUEUE_PROFILE_INDEX,
            filter_expression=filter_expression,
        )

    def profile_index_state(self) -> dict[str, Any]:
        """Where the backfill pass stopped: the ``QPINDEX`` / ``BACKFILL`` row (empty
        before the first pass and between passes)."""
        return (
            self.client.get_item(
                keys.profile_index_backfill_key(), consistent_read=True
            )
            or {}
        )

    def profile_index_queryable(self) -> bool:
        """Whether ``QueueProfileIndex`` answers a query yet.

        DynamoDB refuses every read of a GSI it is still building over the table's
        existing items, with a ``ValidationException``, and an update can complete
        while it builds. ``False`` then; any other failure raises.
        """
        try:
            self.client.query(
                "#pk = :h",
                {"#pk": "QueueProfilePK"},
                {":h": "QP#~probe"},
                1,
                index_name=keys.QUEUE_PROFILE_INDEX,
            )
            return True
        except DynamoDBError as exc:
            if exc.error_code == "ValidationException":
                return False
            raise

    def queue_profile_index_ready(
        self, queue: str, *, client: Optional[DynamoDBClient] = None
    ) -> bool:
        """Whether every item of ``queue`` carries its ``QueueProfilePK`` and the
        index can be read: the queue's ``QPINDEX`` row has ``ReadyAt``."""
        row = (client or self.client).get_item(
            keys.profile_index_queue_key(queue), consistent_read=True
        )
        return bool(row and row.get("ReadyAt"))

    def profile_index_ready_queues(self) -> set[str]:
        """The queues whose ``QPINDEX`` row has ``ReadyAt``."""
        ready: set[str] = set()
        for page in self.client.query_pages(
            "PK = :pk AND begins_with(SK, :q)",
            expression_attribute_values={":pk": keys.PROFILE_INDEX_PK, ":q": "Q#"},
            consistent_read=True,
        ):
            for row in page.get("Items", []):
                if row.get("ReadyAt"):
                    ready.add(str(row["SK"])[2:])
        return ready

    def unmark_queue_profile_index_ready(self, queue: str) -> None:
        self.client.delete_item(keys.profile_index_queue_key(queue))

    def mark_queue_profile_index_ready(self, queue: str, *, now_iso: str) -> None:
        self.client.put_item(
            {**keys.profile_index_queue_key(queue), "ReadyAt": now_iso}
        )

    def put_profile_index_state(self, state: Mapping[str, Any]) -> None:
        self.client.put_item({**keys.profile_index_backfill_key(), **dict(state)})

    def backfill_queue_profile_page(
        self, queue: str, *, start_key: Optional[dict[str, Any]], limit: int
    ) -> tuple[int, Optional[dict[str, Any]]]:
        """Give one page of a queue's items their ``QueueProfilePK``.

        Returns how many items needed it and the key to resume from. Each write is
        conditional on the item's ``Version`` being the one read: every change to an
        item writes it whole with a new version and derives the attribute itself, so
        an item changed meanwhile already has the key its new state calls for.
        """
        response = self.client.query(
            "QueuePK = :h",
            None,
            {":h": keys.queue_partition(queue)},
            limit,
            start_key,
            index_name=keys.QUEUE_INDEX,
            scan_index_forward=True,
        )
        updated = 0
        for raw in response.get("Items", []):
            record = ReviewItemRecord.from_item(raw)
            wanted = index_attributes(record).get("QueueProfilePK")
            if wanted is None or raw.get("QueueProfilePK") == wanted:
                continue
            if (record.queue, str(record.profile)) not in self._known_queue_profiles:
                # Before the item, so an indexed item's profile is always listed.
                self.put_queue_profile(record.queue, str(record.profile))
            try:
                self.client.update_item(
                    keys.item_key(record.doc_key),
                    "SET QueueProfilePK = :qp",
                    expression_attribute_names={"#v": "Version"},
                    expression_attribute_values={":qp": wanted, ":v": record.version},
                    condition_expression="#v = :v",
                    return_values="NONE",
                )
                updated += 1
            except DynamoDBError as exc:
                if not is_condition_failure(exc):
                    raise
        lek = response.get("LastEvaluatedKey")
        return updated, lek

    def transition(
        self,
        doc_key: str,
        *,
        expected_version: int,
        set_: Mapping[str, Any],
        remove: Sequence[str] = (),
        condition: Optional[str] = None,
        values: Optional[Mapping[str, Any]] = None,
        extra_txn: Sequence[dict[str, Any]] = (),
    ) -> None:
        """Targeted update of some attributes (Version + 1), in one transaction."""
        names: dict[str, str] = {"#v": "Version"}
        vals: dict[str, Any] = {
            ":expected": expected_version,
            ":next": expected_version + 1,
        }
        sets = ["#v = :next"]
        for i, (name, value) in enumerate(set_.items()):
            names[f"#s{i}"] = name
            vals[f":s{i}"] = value
            sets.append(f"#s{i} = :s{i}")
        expr = "SET " + ", ".join(sets)
        if remove:
            for i, name in enumerate(remove):
                names[f"#r{i}"] = name
            expr += " REMOVE " + ", ".join(f"#r{i}" for i in range(len(remove)))
        cond = "#v = :expected"
        if condition:
            cond = f"{cond} AND ({condition})"
            if "#st" in condition:
                names["#st"] = "State"
        vals.update(dict(values or {}))
        txn = [
            {
                "Update": {
                    "Key": keys.item_key(doc_key),
                    "UpdateExpression": expr,
                    "ConditionExpression": cond,
                    "ExpressionAttributeNames": names,
                    "ExpressionAttributeValues": to_dynamo(vals),
                }
            },
            *extra_txn,
        ]
        self.client.transact_write_items(txn)

    def delete_item(self, doc_key: str, *, expected_version: int) -> None:
        self.client.delete_item(
            keys.item_key(doc_key),
            condition_expression="#v = :v",
            expression_attribute_names={"#v": "Version"},
            expression_attribute_values={":v": expected_version},
        )

    # ---------------------------------------------------------------- queries

    def _query(
        self,
        index: str,
        hash_name: str,
        hash_value: str,
        *,
        limit: Optional[int],
        start_key: Optional[dict[str, Any]],
        range_condition: str = "",
        values: Optional[dict[str, Any]] = None,
        client: Optional[DynamoDBClient] = None,
    ) -> tuple[list[ReviewItemRecord], Optional[dict[str, Any]]]:
        vals = {":h": hash_value, **(values or {})}
        response = (client or self.client).query(
            f"{hash_name} = :h{range_condition}",
            None,
            vals,
            limit,
            start_key,
            index_name=index,
            scan_index_forward=True,
        )
        records = [ReviewItemRecord.from_item(i) for i in response.get("Items", [])]
        return records, response.get("LastEvaluatedKey")

    def query_queue(
        self,
        ref: QueueRef,
        *,
        open_only: bool,
        limit: int,
        start_key: Optional[dict[str, Any]] = None,
        after: Optional[str] = None,
        client: Optional[DynamoDBClient] = None,
    ) -> tuple[list[ReviewItemRecord], Optional[dict[str, Any]]]:
        """Items of a queue, oldest first (OPEN only, or OPEN and CLAIMED).

        ``after`` resumes strictly after a ``QueueSK`` (a sealed list cursor's
        position); ``start_key`` resumes from a ``LastEvaluatedKey`` (internal
        paging). At most one of them may be given.
        """
        rc, vals = _after_condition("QueueSK", start_key, after)
        return self._query(
            keys.OPEN_INDEX if open_only else keys.QUEUE_INDEX,
            "OpenPK" if open_only else "QueuePK",
            ref.partition,
            limit=limit,
            start_key=start_key,
            range_condition=rc,
            values=vals,
            client=client,
        )

    def queue_scope_rows(
        self, ref: QueueRef, *, client: Optional[DynamoDBClient] = None
    ) -> Iterator[dict[str, Any]]:
        """Every item of a queue (OPEN and CLAIMED), oldest first, as raw rows.

        Each row carries only ``Profile``, ``State`` and ``EnqueuedAt`` (a projected
        QueueIndex query, followed across pages), so a caller can count the items its
        scope admits without hydrating records (rows are not ``ReviewItemRecord``s).
        """
        pages = (client or self.client).query_pages(
            "#qp = :h",
            expression_attribute_names={
                "#qp": "QueuePK",
                "#p": "Profile",
                "#st": "State",
                "#e": "EnqueuedAt",
            },
            expression_attribute_values={":h": ref.partition},
            index_name=keys.QUEUE_INDEX,
            scan_index_forward=True,
            projection_expression="#p, #st, #e",
        )
        for page in pages:
            yield from page.get("Items", [])

    def count_queue(
        self, ref: QueueRef, *, open_only: bool, client: Optional[DynamoDBClient] = None
    ) -> int:
        index, name = (
            (keys.OPEN_INDEX, "OpenPK") if open_only else (keys.QUEUE_INDEX, "QueuePK")
        )
        return (client or self.client).query_count(
            f"{name} = :h",
            expression_attribute_values={":h": ref.partition},
            index_name=index,
        )

    def query_owner(
        self,
        reviewer_key: str,
        *,
        limit: Optional[int] = None,
        start_key: Optional[dict[str, Any]] = None,
        after: Optional[str] = None,
        client: Optional[DynamoDBClient] = None,
    ) -> tuple[list[ReviewItemRecord], Optional[dict[str, Any]]]:
        """The reviewer's claimed items, oldest first; ``after`` is an ``OwnerSK``."""
        rc, vals = _after_condition("OwnerSK", start_key, after)
        return self._query(
            keys.OWNER_INDEX,
            "OwnerPK",
            keys.owner_pk(reviewer_key),
            limit=limit,
            start_key=start_key,
            range_condition=rc,
            values=vals,
            client=client,
        )

    def all_owned(
        self, reviewer_key: str, *, client: Optional[DynamoDBClient] = None
    ) -> list[ReviewItemRecord]:
        out: list[ReviewItemRecord] = []
        start = None
        while True:
            page, start = self.query_owner(
                reviewer_key, limit=100, start_key=start, client=client
            )
            out.extend(page)
            if not start:
                return out

    def count_owner(self, reviewer_key: str) -> int:
        return self.client.query_count(
            "OwnerPK = :h",
            expression_attribute_values={":h": keys.owner_pk(reviewer_key)},
            index_name=keys.OWNER_INDEX,
        )

    def query_sweep(
        self,
        shard: int,
        until_ms: int,
        *,
        limit: int,
        start_key: Optional[dict[str, Any]] = None,
    ) -> tuple[list[ReviewItemRecord], Optional[dict[str, Any]]]:
        return self._query(
            keys.SWEEP_INDEX,
            "SweepPK",
            keys.sweep_pk(shard),
            limit=limit,
            start_key=start_key,
            range_condition=" AND SweepSK <= :until",
            values={":until": keys.sweep_until(until_ms)},
        )

    def in_flight(self, queue: str, states: Sequence[str]) -> list[ReviewItemRecord]:
        """A queue's items in ``states`` among HOLDING, CLAIMED and FINALIZING.

        Those states carry sweep keys, so every sweep shard is read in full and
        filtered by queue; only in-flight items are on that index.
        """
        wanted = set(states)
        out: list[ReviewItemRecord] = []
        for shard in range(keys.SWEEP_SHARDS):
            start: Optional[dict[str, Any]] = None
            while True:
                page, start = self.query_sweep(
                    shard, 10**13 - 1, limit=100, start_key=start
                )
                out.extend(r for r in page if r.queue == queue and r.state in wanted)
                if not start:
                    break
        return out

    # --------------------------------------------------------------- counters

    def counter(self, reviewer_key: str) -> int:
        raw = self.client.get_item(keys.counter_key(reviewer_key), consistent_read=True)
        return int((raw or {}).get("ActiveClaims", 0))

    def counter_txn_item(
        self,
        reviewer_key: str,
        delta: int,
        *,
        cap: Optional[int] = None,
        now_iso: str,
    ) -> dict[str, Any]:
        update: dict[str, Any] = {
            "Key": keys.counter_key(reviewer_key),
            "UpdateExpression": "SET UpdatedAt = :now ADD ActiveClaims :d",
            "ExpressionAttributeValues": {":now": now_iso, ":d": delta},
        }
        if cap is not None:
            update["ConditionExpression"] = (
                "attribute_not_exists(ActiveClaims) OR ActiveClaims < :cap"
            )
            update["ExpressionAttributeValues"][":cap"] = cap
        return {"Update": update}

    def decrement_counter(self, reviewer_key: str, *, now_iso: str) -> None:
        self.client.update_item(
            keys.counter_key(reviewer_key),
            "SET UpdatedAt = :now ADD ActiveClaims :d",
            expression_attribute_values={":now": now_iso, ":d": -1},
            return_values="NONE",
        )

    def repair_counter(
        self, reviewer_key: str, actual: int, *, idle_before_iso: str, now_iso: str
    ) -> bool:
        """Lower the counter to ``actual`` if it is higher and idle (never raises it)."""
        try:
            self.client.update_item(
                keys.counter_key(reviewer_key),
                "SET ActiveClaims = :actual, UpdatedAt = :now",
                expression_attribute_values={
                    ":actual": actual,
                    ":now": now_iso,
                    ":idle": idle_before_iso,
                },
                condition_expression="ActiveClaims > :actual AND UpdatedAt < :idle",
                return_values="NONE",
            )
            return True
        except DynamoDBError as exc:
            if is_condition_failure(exc):
                return False
            raise

    # --------------------------------------------------------------- registry

    def put_registry(
        self,
        ref: QueueRef,
        *,
        member_groups: Sequence[str],
        member_emails: Sequence[str],
        now_iso: str,
    ) -> None:
        self.client.update_item(
            keys.registry_key(ref.queue),
            "SET FirstSeenAt = if_not_exists(FirstSeenAt, :now), LastSeenAt = :now, "
            "MemberGroups = :g, MemberEmails = :e, MembersUpdatedAt = :now, "
            "QueueProfile = :p, QueueName = :q",
            expression_attribute_values={
                ":now": now_iso,
                ":g": list(member_groups),
                ":e": list(member_emails),
                ":p": ref.profile,
                ":q": ref.queue,
            },
            return_values="NONE",
        )

    def list_registry(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for page in self.client.query_pages(
            "PK = :pk", expression_attribute_values={":pk": keys.REGISTRY_PK}
        ):
            out.extend(page.get("Items", []))
        return out

    def try_announce(
        self, ref: QueueRef, now_ms: int, *, debounce_ms: int = 600_000
    ) -> bool:
        try:
            self.client.put_item(
                {
                    **keys.announce_key(ref.queue),
                    "LastAnnouncedAtMs": now_ms,
                },
                condition_expression="attribute_not_exists(PK) OR LastAnnouncedAtMs < :cutoff",
                expression_attribute_values={":cutoff": now_ms - debounce_ms},
            )
            return True
        except DynamoDBError as exc:
            if is_condition_failure(exc):
                return False
            raise

    # ----------------------------------------------------------------- drafts

    def get_draft(
        self, doc_key: str, cycle_id: str, section_id: str
    ) -> Optional[DraftRecord]:
        raw = self.client.get_item(
            {"PK": keys.doc_pk(doc_key), "SK": keys.draft_sk(cycle_id, section_id)},
            consistent_read=True,
        )
        return None if raw is None else DraftRecord.from_item(raw)

    def draft_txn_item(
        self, draft: DraftRecord, *, expected_revision: Optional[int]
    ) -> dict[str, Any]:
        item = {
            "PK": keys.doc_pk(draft.doc_key),
            "SK": keys.draft_sk(draft.cycle_id, draft.section_id),
            **draft.to_attributes(),
        }
        if expected_revision is None:
            return {
                "Put": {"Item": item, "ConditionExpression": "attribute_not_exists(PK)"}
            }
        return {
            "Put": {
                "Item": item,
                "ConditionExpression": "Revision = :r",
                "ExpressionAttributeValues": {":r": expected_revision},
            }
        }

    def list_drafts(self, doc_key: str, cycle_id: str) -> list[DraftRecord]:
        out: list[DraftRecord] = []
        for page in self.client.query_pages(
            "PK = :pk AND begins_with(SK, :p)",
            expression_attribute_values={
                ":pk": keys.doc_pk(doc_key),
                ":p": keys.draft_prefix(cycle_id),
            },
            consistent_read=True,
        ):
            out.extend(DraftRecord.from_item(i) for i in page.get("Items", []))
        return out

    def delete_draft(self, doc_key: str, cycle_id: str, section_id: str) -> None:
        """Delete a section's draft record of a cycle.

        A record that is not there is not an error. The draft's objects in S3
        are left where they are: nothing reads them without the record.
        """
        self.client.delete_item(
            {"PK": keys.doc_pk(doc_key), "SK": keys.draft_sk(cycle_id, section_id)}
        )

    # ------------------------------------------------ questionnaire answers

    def get_answers(self, doc_key: str, cycle_id: str) -> Optional[dict[str, Any]]:
        """The answers saved as a draft for the cycle's item, or ``None``.

        A dict with ``answers`` (the answers, by key), ``drafts`` (the edited text
        of its editable draft parts, by name), ``revision``,
        ``questionnaire_version``, ``updated_by``, ``updated_at`` and
        ``logged_for_claim_ms``.
        """
        raw = self.client.get_item(
            keys.answers_key(doc_key, cycle_id), consistent_read=True
        )
        if not raw:
            return None
        return {
            "answers": json.loads(raw.get("AnswersJson") or "{}"),
            "drafts": json.loads(raw.get("DraftsJson") or "{}"),
            "revision": int(raw.get("Revision") or 0),
            "questionnaire_version": int(raw.get("QuestionnaireVersion") or 0),
            "updated_by": raw.get("UpdatedBy"),
            "updated_at": raw.get("UpdatedAt"),
            "logged_for_claim_ms": (
                int(raw["LoggedForClaimMs"])
                if raw.get("LoggedForClaimMs") is not None
                else None
            ),
        }

    def answers_txn_item(
        self,
        doc_key: str,
        cycle_id: str,
        *,
        answers_json: str,
        revision: int,
        expected_revision: Optional[int],
        questionnaire_version: int,
        updated_by: str,
        updated_at: str,
        logged_for_claim_ms: Optional[int],
        expires_after: Optional[int],
        drafts_json: Optional[str] = None,
    ) -> dict[str, Any]:
        """A transact ``Put`` of the answers draft, conditional on its revision."""
        item: dict[str, Any] = {
            **keys.answers_key(doc_key, cycle_id),
            "AnswersJson": answers_json,
            "Revision": revision,
            "QuestionnaireVersion": questionnaire_version,
            "UpdatedBy": updated_by,
            "UpdatedAt": updated_at,
        }
        if drafts_json:
            item["DraftsJson"] = drafts_json
        if logged_for_claim_ms is not None:
            item["LoggedForClaimMs"] = logged_for_claim_ms
        if expires_after:
            item["ExpiresAfter"] = expires_after
        if expected_revision is None:
            return {
                "Put": {"Item": item, "ConditionExpression": "attribute_not_exists(PK)"}
            }
        return {
            "Put": {
                "Item": item,
                "ConditionExpression": "Revision = :r",
                "ExpressionAttributeValues": {":r": expected_revision},
            }
        }

    def answers_check_txn_item(
        self, doc_key: str, cycle_id: str, revision: Optional[int]
    ) -> dict[str, Any]:
        """A transact check that the answers draft is still at ``revision``
        (``None``: that there is none)."""
        check: dict[str, Any] = {"Key": keys.answers_key(doc_key, cycle_id)}
        if revision is None:
            check["ConditionExpression"] = "attribute_not_exists(PK)"
        else:
            check["ConditionExpression"] = "Revision = :r"
            check["ExpressionAttributeValues"] = {":r": revision}
        return {"ConditionCheck": check}

    def delete_answers(self, doc_key: str, cycle_id: str) -> None:
        self.client.delete_item(keys.answers_key(doc_key, cycle_id))

    # --------------------------------------------------------------- results

    def result_txn_item(
        self,
        doc_key: str,
        cycle_id: str,
        *,
        result_json: str,
        queue: str,
        outcome: str,
        submitted_at: str,
        expires_after: Optional[int],
    ) -> dict[str, Any]:
        """A transact ``Put`` of the item's result. Written once: a result that
        exists is never replaced."""
        item: dict[str, Any] = {
            **keys.result_key(doc_key, cycle_id),
            "ResultJson": result_json,
            "Queue": queue,
            "CycleId": cycle_id,
            "Outcome": outcome,
            "SubmittedAt": submitted_at,
        }
        if expires_after:
            item["ExpiresAfter"] = expires_after
        return {
            "Put": {"Item": item, "ConditionExpression": "attribute_not_exists(PK)"}
        }

    def get_content(self, doc_key: str, cycle_id: str) -> list[dict[str, Any]]:
        """The content parts of a cycle's item; ``[]`` for none."""
        raw = self.client.get_item(
            keys.content_key(doc_key, cycle_id), consistent_read=True
        )
        return json.loads(raw["ContentJson"]) if raw else []

    def get_result(self, doc_key: str, cycle_id: str) -> Optional[dict[str, Any]]:
        """The result of a cycle's item, in its published shape, or ``None``."""
        raw = self.client.get_item(
            keys.result_key(doc_key, cycle_id), consistent_read=True
        )
        if not raw or not raw.get("ResultJson"):
            return None
        return json.loads(raw["ResultJson"])

    # ---------------------------------------------------------------- history

    def history_txn_items(
        self,
        doc_key: str,
        cycle_id: str,
        event: str,
        actor: Optional[str],
        details: Mapping[str, Any],
        expires_after: Optional[int],
        *,
        now_ms: int,
        now_iso: str,
    ) -> list[dict[str, Any]]:
        """The transact items of one history entry: the queue's own item, then
        its document history twin when the store has a tracking table and the
        item is a document's.

        Callers put these items after every item whose cancellation reason they
        read by index, so the twin never shifts those indices.
        """
        item: dict[str, Any] = {
            "PK": keys.doc_pk(doc_key),
            "SK": keys.history_sk(cycle_id, now_ms),
            "At": now_iso,
            "Event": event,
            "Details": dict(details),
        }
        if actor:
            item["Actor"] = actor
        if expires_after:
            item["ExpiresAfter"] = expires_after
        if not self.document_history_table or keys.is_case_key(doc_key):
            return [{"Put": {"Item": to_dynamo(item)}}]
        from idp_common.document_history.keys import queue_twin_put

        item["Mirrored"] = True
        h_item = to_dynamo(item)
        return [
            {"Put": {"Item": h_item}},
            queue_twin_put(self.document_history_table, h_item),
        ]

    def put_history(
        self,
        doc_key: str,
        cycle_id: str,
        event: str,
        actor: Optional[str],
        details: Mapping[str, Any],
        expires_after: Optional[int],
        *,
        now_ms: int,
        now_iso: str,
    ) -> None:
        """Append one history entry outside an item write (best-effort callers)."""
        self.client.transact_write_items(
            self.history_txn_items(
                doc_key,
                cycle_id,
                event,
                actor,
                details,
                expires_after,
                now_ms=now_ms,
                now_iso=now_iso,
            )
        )

    def list_history(
        self, doc_key: str, cycle_id: str, limit: int = 200
    ) -> list[HistoryEntry]:
        response = self.client.query(
            "PK = :pk AND begins_with(SK, :p)",
            None,
            {":pk": keys.doc_pk(doc_key), ":p": keys.history_prefix(cycle_id)},
            limit,
            scan_index_forward=True,
        )
        return [HistoryEntry.from_item(i) for i in response.get("Items", [])]

    # ------------------------------------------------------------------ purge

    def purge_document(self, doc_key: str, *, now_iso: str) -> int:
        """Delete every item of the document; release a CLAIMED owner's slot first.

        A case key deletes nothing: it is a case item's partition, and no document
        has items there.
        """
        if keys.is_case_key(doc_key):
            logger.info("event=review_purge_skipped reason=case_key")
            return 0
        record = self.get_item(doc_key)
        if record and record.state == QueueItemState.CLAIMED.value and record.owner_key:
            self.decrement_counter(record.owner_key, now_iso=now_iso)
        delete_keys: list[dict[str, Any]] = []
        for page in self.client.query_pages(
            "PK = :pk",
            expression_attribute_values={":pk": keys.doc_pk(doc_key)},
            projection_expression="PK, SK",
        ):
            delete_keys.extend(
                {"PK": i["PK"], "SK": i["SK"]} for i in page.get("Items", [])
            )
        if delete_keys:
            self.client.batch_write_items(delete_keys=delete_keys)
        return len(delete_keys)


#: The environment variable naming the tracking table that gets the document
#: history twin of each queue history item (opt-in: unset, no twin is written).
DOCUMENT_HISTORY_TABLE_ENV = "DOCUMENT_HISTORY_TABLE"


def create_review_store(
    table_name: Optional[str] = None, region: Optional[str] = None
) -> Optional[ReviewStore]:
    """The store for ``HITL_TABLE_NAME``, or ``None`` when it isn't set.

    With ``DOCUMENT_HISTORY_TABLE`` set, each history item gets its document
    history twin in that table.
    """
    name = (
        table_name if table_name is not None else os.environ.get("HITL_TABLE_NAME", "")
    )
    if not name:
        logger.debug("HITL_TABLE_NAME is not set; review queues are unavailable")
        return None
    return ReviewStore(
        name,
        region=region,
        document_history_table=os.environ.get(DOCUMENT_HISTORY_TABLE_ENV) or None,
    )
