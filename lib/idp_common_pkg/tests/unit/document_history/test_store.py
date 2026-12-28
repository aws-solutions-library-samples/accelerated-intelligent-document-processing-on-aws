# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import logging
from unittest import mock

import pytest
from moto import mock_aws

from idp_common.document_history import DocumentHistoryEntry, DocumentHistoryStore
from idp_common.document_history.store import ROW_MISSING

from ._table import TRACKING_TABLE, create_tracking_table, history_items, put_row

KEY = "in/doc.pdf"


def _entry(source_id="m-1", event="reprocessed", details=None):
    return DocumentHistoryEntry(
        object_key=KEY,
        at="2026-12-02T10:00:00Z",
        at_ms=1_764_669_600_000,
        event=event,
        actor="alice",
        source="doc",
        source_id=source_id,
        details=details or {},
    )


@pytest.mark.unit
class TestStore:
    def setup_method(self):
        self.mock = mock_aws()
        self.mock.start()
        self.table = create_tracking_table()
        self.store = DocumentHistoryStore(TRACKING_TABLE)

    def teardown_method(self):
        self.mock.stop()

    def test_ttl_copied_from_row(self):
        put_row(self.table, KEY, expires_after=1_900_000_000)
        assert self.store.record(_entry())
        (item,) = history_items(self.table, KEY)
        assert int(item["ExpiresAfter"]) == 1_900_000_000

    def test_row_without_ttl_writes_entry_without_ttl(self):
        put_row(self.table, KEY)
        assert self.store.row_expires_after(KEY) is None
        assert self.store.record(_entry())
        (item,) = history_items(self.table, KEY)
        assert "ExpiresAfter" not in item

    def test_no_row_skips_entry(self):
        assert self.store.row_expires_after(KEY) is ROW_MISSING
        assert self.store.record(_entry()) is False
        assert history_items(self.table, KEY) == []

    def test_explicit_ttl_skips_row_read(self):
        with mock.patch.object(self.store, "row_expires_after") as read:
            assert self.store.record(_entry(), expires_after=5)
        read.assert_not_called()
        (item,) = history_items(self.table, KEY)
        assert int(item["ExpiresAfter"]) == 5

    def test_record_is_idempotent_for_same_source_id(self):
        put_row(self.table, KEY, expires_after=10)
        assert self.store.record(_entry(details={"n": 1}))
        assert self.store.record(_entry(details={"n": 2}))
        (item,) = history_items(self.table, KEY)
        assert item["Details"] == {"n": 1}

    def test_record_many(self):
        put_row(self.table, KEY, expires_after=10)
        written = self.store.record_many([_entry("a"), _entry("b"), _entry("a")])
        assert written == 2
        assert len(history_items(self.table, KEY)) == 2

    def test_failed_write_logs_no_details(self, caplog):
        put_row(self.table, KEY, expires_after=10)
        with (
            mock.patch.object(
                self.store.client, "put_item", side_effect=RuntimeError("boom")
            ),
            mock.patch("idp_common.metrics.put_metric") as metric,
            caplog.at_level(logging.WARNING),
        ):
            assert self.store.record(_entry(details={"note": "SECRET-NOTE"})) is False
        assert "document_history_put_failed code=reprocessed" in caplog.text
        assert "SECRET-NOTE" not in caplog.text
        metric.assert_called_once_with("DocumentHistoryWriteFailures", 1)


@pytest.mark.unit
def test_history_store_from_env(monkeypatch):
    from idp_common.document_history import history_store_from_env

    monkeypatch.delenv("DOCUMENT_HISTORY_TABLE", raising=False)
    monkeypatch.delenv("TRACKING_TABLE", raising=False)
    assert history_store_from_env() is None
    monkeypatch.setenv("TRACKING_TABLE", "t1")
    with mock_aws():
        assert history_store_from_env().table_name == "t1"
        monkeypatch.setenv("DOCUMENT_HISTORY_TABLE", "t2")
        assert history_store_from_env().table_name == "t2"
