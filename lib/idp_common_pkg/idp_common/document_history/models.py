# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Pydantic models of a document history entry and a page of entries."""

from __future__ import annotations

import json
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator

from .events import FIELD_EDIT_EVENTS, HISTORY_EVENTS, RESULT_EVENTS, REVIEW_EVENTS

#: A string value in ``details`` longer than this is cut.
MAX_DETAIL_STRING = 500
#: At most this many entries of ``details["changes"]`` are kept.
MAX_CHANGES = 100
#: ``details`` serialised to JSON is kept under this many bytes.
MAX_DETAILS_BYTES = 32 * 1024


class HistoryKind(str, Enum):
    """Which entries a history read returns."""

    ALL = "all"
    FIELD_EDITS = "field_edits"
    REVIEW = "review"
    REVIEW_RESULTS = "review_results"

    @classmethod
    def parse(cls, value: Optional[str]) -> "HistoryKind":
        """``None`` → ``ALL``; ``"FIELD_EDITS"`` or ``"field_edits"`` → the member."""
        if value is None or value == "":
            return cls.ALL
        try:
            return cls(str(value).lower())
        except ValueError as exc:
            raise ValueError(f"BAD_ARGUMENT: unknown history kind {value!r}") from exc

    def events(self) -> Optional[frozenset[str]]:
        """The event codes this kind keeps, or ``None`` for every event."""
        if self is HistoryKind.FIELD_EDITS:
            return FIELD_EDIT_EVENTS
        if self is HistoryKind.REVIEW:
            return REVIEW_EVENTS
        if self is HistoryKind.REVIEW_RESULTS:
            return RESULT_EVENTS
        return None


def _cap_value(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_DETAIL_STRING:
        return value[:MAX_DETAIL_STRING]
    if isinstance(value, dict):
        return {k: _cap_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_cap_value(v) for v in value]
    return value


def cap_details(details: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Bound ``details``: long strings cut, ``changes`` cut, then a size bound.

    A cut sets ``truncated: true``; cutting ``changes`` also records
    ``change_count``, the number there were.
    """
    out = _cap_value(dict(details or {}))
    changes = out.get("changes")
    if isinstance(changes, list) and len(changes) > MAX_CHANGES:
        out["change_count"] = len(changes)
        out["changes"] = changes[:MAX_CHANGES]
        out["truncated"] = True
    while len(json.dumps(out, default=str).encode()) > MAX_DETAILS_BYTES:
        changes = out.get("changes")
        if isinstance(changes, list) and len(changes) > 1:
            out.setdefault("change_count", len(changes))
            out["changes"] = changes[: len(changes) // 2]
            out["truncated"] = True
            continue
        # Nothing left to halve: keep only the scalar values.
        out = {k: v for k, v in out.items() if not isinstance(v, (dict, list))}
        out["truncated"] = True
        break
    return out


class DocumentHistoryEntry(BaseModel):
    """One server-written, append-only history entry of a document."""

    object_key: str
    at: str = Field(description="ISO-8601 UTC time of the event")
    at_ms: int = Field(description="Epoch milliseconds of the event (sort order)")
    event: str
    actor: Optional[str] = None
    source: str
    source_id: str
    cycle_id: Optional[str] = None
    run_id: Optional[str] = None
    details: dict[str, Any] = Field(default_factory=dict)
    legacy: bool = False

    @field_validator("event")
    @classmethod
    def _known_event(cls, value: str) -> str:
        if value not in HISTORY_EVENTS:
            raise ValueError(f"unknown document history event {value!r}")
        return value

    @field_validator("details", mode="before")
    @classmethod
    def _capped(cls, value: Any) -> dict[str, Any]:
        return cap_details(value if isinstance(value, dict) else {})

    @classmethod
    def new(
        cls,
        object_key: str,
        event: str,
        *,
        source: str,
        source_id: str,
        actor: Optional[str] = None,
        cycle_id: Optional[str] = None,
        run_id: Optional[str] = None,
        details: Optional[dict[str, Any]] = None,
        legacy: bool = False,
        now_ms: Optional[int] = None,
    ) -> "DocumentHistoryEntry":
        """An entry stamped ``now`` (or ``now_ms``), with ``at`` in ISO-8601 UTC."""
        import time
        from datetime import datetime, timezone

        ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        at = (
            datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
        return cls(
            object_key=object_key,
            at=at,
            at_ms=ms,
            event=event,
            actor=actor,
            source=source,
            source_id=source_id,
            cycle_id=cycle_id,
            run_id=run_id,
            details=details or {},
            legacy=legacy,
        )

    @property
    def id(self) -> str:
        """A stable id: the entry's sort key without its prefix."""
        from .keys import history_sk

        return history_sk(self.at_ms, self.source, self.source_id)

    def to_api(self) -> dict[str, Any]:
        """The ``DocumentHistoryEntry`` GraphQL shape (camelCase)."""
        return {
            "id": self.id,
            "at": self.at,
            "event": self.event,
            "actor": self.actor,
            "source": self.source,
            "cycleId": self.cycle_id,
            "runId": self.run_id,
            "legacy": self.legacy,
            "details": json.dumps(self.details, default=str),
        }


class DocumentHistoryPage(BaseModel):
    """A page of history entries, newest first."""

    entries: list[DocumentHistoryEntry] = Field(default_factory=list)
    next_token: Optional[str] = None
