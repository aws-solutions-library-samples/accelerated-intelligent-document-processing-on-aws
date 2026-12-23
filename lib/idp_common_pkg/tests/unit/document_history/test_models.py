# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json

import pytest
from pydantic import ValidationError

from idp_common.document_history import (
    EVENT_LABELS,
    HISTORY_EVENTS,
    DocumentHistoryEntry,
    HistoryKind,
)
from idp_common.document_history.keys import (
    FORBIDDEN_ATTRIBUTES,
    from_item,
    queue_twin_put,
    to_item,
)
from idp_common.document_history.models import MAX_DETAIL_STRING, MAX_DETAILS_BYTES


def _entry(**kw):
    base = dict(
        object_key="a/b.pdf",
        at="2026-12-02T10:00:00Z",
        at_ms=1_764_669_600_000,
        event="reprocessed",
        actor="alice",
        source="doc",
        source_id="m-1",
    )
    base.update(kw)
    return DocumentHistoryEntry(**base)


@pytest.mark.unit
class TestModels:
    def test_entry_key_shape_and_attributes(self):
        entry = _entry(cycle_id="c1", run_id="r1", details={"start": "extraction"})
        item = to_item(entry, 1234)
        assert item["PK"] == "doc#a/b.pdf"
        assert item["SK"] == "hist#1764669600000#doc#m-1"
        assert item["RecordType"] == "history"
        assert item["ExpiresAfter"] == 1234
        assert item["CycleId"] == "c1" and item["RunId"] == "r1"
        assert "Legacy" not in item
        assert not (set(item) & FORBIDDEN_ATTRIBUTES)
        assert from_item(item) == entry

    def test_legacy_written_only_when_true(self):
        assert to_item(_entry(legacy=True), None)["Legacy"] is True
        assert "ExpiresAfter" not in to_item(_entry(), None)

    def test_unknown_event_refused(self):
        with pytest.raises(ValidationError):
            _entry(event="something_new")

    def test_every_event_has_a_label(self):
        assert set(EVENT_LABELS) == set(HISTORY_EVENTS)

    def test_details_size_capped(self):
        long = "x" * (MAX_DETAIL_STRING + 50)
        changes = [
            {"field": f"f{i}", "from": "y" * 400, "to": "z" * 400} for i in range(150)
        ]
        entry = _entry(event="field_edited", details={"note": long, "changes": changes})
        assert len(entry.details["note"]) == MAX_DETAIL_STRING
        assert entry.details["truncated"] is True
        assert entry.details["change_count"] == 150
        assert len(json.dumps(entry.details).encode()) <= MAX_DETAILS_BYTES

    def test_kind_parse(self):
        assert HistoryKind.parse(None) is HistoryKind.ALL
        assert HistoryKind.parse("FIELD_EDITS") is HistoryKind.FIELD_EDITS
        with pytest.raises(ValueError, match="BAD_ARGUMENT"):
            HistoryKind.parse("nope")
        assert HistoryKind.ALL.events() is None
        assert HistoryKind.FIELD_EDITS.events() == {"field_edited"}

    def test_queue_twin_put(self):
        h_item = {
            "PK": "DOC#a/b.pdf",
            "SK": "H#0123456789abcdef01234#1764669600000#beef",
            "At": "2026-12-02T10:00:00Z",
            "Event": "claimed",
            "Actor": "bob",
            "Details": {"queue": "q1"},
            "ExpiresAfter": 99,
        }
        put = queue_twin_put("tracking", h_item)["Put"]
        assert put["TableName"] == "tracking"
        item = put["Item"]
        assert item["PK"] == "doc#a/b.pdf"
        assert item["SK"] == (
            "hist#1764669600000#queue#0123456789abcdef01234.1764669600000.beef"
        )
        assert item["CycleId"] == "0123456789abcdef01234"
        assert item["Event"] == "claimed" and item["Actor"] == "bob"
        assert item["ExpiresAfter"] == 99
        assert item["Details"] == {"queue": "q1"}


@pytest.mark.unit
def test_new_stamps_time():
    entry = DocumentHistoryEntry.new(
        "k.pdf", "uploaded", source="doc", source_id="v1", now_ms=1_764_669_600_123
    )
    assert entry.at == "2025-12-02T10:00:00.123Z"
    assert entry.at_ms == 1_764_669_600_123
