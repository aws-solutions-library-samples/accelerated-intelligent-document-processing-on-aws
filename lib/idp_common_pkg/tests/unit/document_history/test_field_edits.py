# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The server-built ``_editHistory`` and the direct field-edit save."""

import json
from unittest import mock

import boto3
import pytest
from moto import mock_aws

from idp_common.document_history import DocumentHistoryStore
from idp_common.document_history.field_edits import (
    MAX_EDIT_HISTORY_ENTRIES,
    StaleEditError,
    build_edit_entry,
    diff_fields,
    entry_to_history,
    save_section_edits,
    sha256_hex,
    with_server_history,
)

from ._table import (
    REGION,
    TRACKING_TABLE,
    create_tracking_table,
    history_items,
    put_row,
)

OBJECT_KEY = "in/doc.pdf"
KEY = f"{OBJECT_KEY}/sections/1/result.json"
OUTPUT = "fe-output-bucket"
BASELINE = "fe-baseline-bucket"

PRIOR_ENTRY = {
    "timestamp": "2026-01-01T00:00:00+00:00",
    "editedBy": "earlier",
    "predictionEdits": {"changedFields": ["Total"], "changeCount": 1, "diffs": {}},
}


def _result(total="10", history=None):
    data = {"inference_result": {"Total": total, "Vendor": {"Name": "Acme"}}}
    if history is not None:
        data["_editHistory"] = history
    return data


@pytest.mark.unit
class TestEditHistoryShape:
    def test_entry_from_and_to(self):
        diffs = diff_fields(_result("10"), _result("12"))
        assert diffs == {"Total": {"originalValue": "10", "newValue": "12"}}
        entry = build_edit_entry(
            edited_by="alice",
            prediction=diffs,
            history_id="h1",
            source="direct-edit",
            timestamp="2026-12-02T10:00:00+00:00",
        )
        # The shape FieldEditsTable.tsx reads.
        assert entry["predictionEdits"] == {
            "changedFields": ["Total"],
            "changeCount": 1,
            "diffs": {"Total": {"originalValue": "10", "newValue": "12"}},
        }
        assert entry["baselineEdits"]["changeCount"] == 0
        assert entry["editedBy"] == "alice" and entry["historyId"] == "h1"
        history = entry_to_history(OBJECT_KEY, "1", entry)
        assert history.event == "field_edited" and history.source == "edit"
        assert history.source_id == "h1" and history.actor == "alice"
        assert history.details == {
            "section_id": "1",
            "changes": [{"field": "Total", "from": "10", "to": "12"}],
            "change_count": 1,
            "history_id": "h1",
            "baseline": False,
        }
        assert history.at == "2026-12-02T10:00:00.000Z"

    def test_server_history_strips_client_copy_and_caps(self):
        stored = _result(history=[{"n": i} for i in range(MAX_EDIT_HISTORY_ENTRIES)])
        edited = _result("12", history=[{"forged": True}])
        out = with_server_history(stored, edited, {"n": "new"})
        assert {"forged": True} not in out["_editHistory"]
        assert len(out["_editHistory"]) == MAX_EDIT_HISTORY_ENTRIES
        assert out["_editHistory"][-1] == {"n": "new"}
        assert out["_editHistory"][0] == {"n": 1}

    def test_large_values_truncated(self):
        big = "x" * 5000
        diffs = diff_fields(_result("1"), _result(big))
        entry = build_edit_entry(
            edited_by="a", prediction=diffs, history_id="h", source="s"
        )
        history = entry_to_history(OBJECT_KEY, "1", entry)
        assert len(history.details["changes"][0]["to"]) == 500
        many = {f"F{i}": {"originalValue": 0, "newValue": i} for i in range(150)}
        entry = build_edit_entry(
            edited_by="a", prediction=many, history_id="h", source="s"
        )
        history = entry_to_history(OBJECT_KEY, "1", entry)
        assert len(history.details["changes"]) == 100
        assert history.details["truncated"] is True
        assert history.details["change_count"] == 150


@pytest.mark.unit
class TestSaveSectionEdits:
    def setup_method(self):
        self.mock = mock_aws()
        self.mock.start()
        self.s3 = boto3.client("s3", region_name=REGION)
        for bucket in (OUTPUT, BASELINE):
            self.s3.create_bucket(Bucket=bucket)
        self.table = create_tracking_table()
        put_row(self.table, OBJECT_KEY, expires_after=1_900_000_000)
        self.store = DocumentHistoryStore(TRACKING_TABLE)
        self.body = json.dumps(_result("10", history=[PRIOR_ENTRY]), indent=2).encode()
        self.s3.put_object(Bucket=OUTPUT, Key=KEY, Body=self.body)

    def teardown_method(self):
        self.mock.stop()

    def _stored(self, bucket=OUTPUT):
        return self.s3.get_object(Bucket=bucket, Key=KEY)["Body"].read()

    def _save(self, edited, base_hash=None, **kw):
        return save_section_edits(
            s3=self.s3,
            store=self.store,
            bucket=OUTPUT,
            key=KEY,
            edited=edited,
            actor="alice",
            base_hash=base_hash or sha256_hex(self.body),
            object_key=OBJECT_KEY,
            section_id="1",
            **kw,
        )

    def test_server_builds_edit_history_and_strips_client_value(self):
        edited = _result("12", history=[{"forged": True}])
        saved = self._save(json.dumps(edited))
        stored = self._stored()
        assert saved.saved_data == stored.decode()
        assert saved.base_hash == sha256_hex(stored)
        data = json.loads(stored)
        assert data["inference_result"]["Total"] == "12"
        history = data["_editHistory"]
        assert history[0] == PRIOR_ENTRY and len(history) == 2
        assert history[1]["editedBy"] == "alice"
        assert history[1]["predictionEdits"]["diffs"] == {
            "Total": {"originalValue": "10", "newValue": "12"}
        }
        (item,) = history_items(self.table, OBJECT_KEY)
        assert item["Event"] == "field_edited"
        assert item["SourceId"] == history[1]["historyId"]
        assert item["Details"]["history_id"] == history[1]["historyId"]
        assert int(item["ExpiresAfter"]) == 1_900_000_000
        assert saved.history_recorded is True

    def test_stale_base_hash_refused(self):
        with pytest.raises(StaleEditError, match="^STALE_EDIT"):
            self._save(_result("12"), base_hash=sha256_hex(b"something else"))
        assert self._stored() == self.body
        assert history_items(self.table, OBJECT_KEY) == []

    def test_if_match_conflict_is_stale(self):
        # Another save lands between this save's read and its write: the hash
        # check passed, and the conditional Put is what refuses.
        real_get = self.s3.get_object

        def get_then_overwrite(**kwargs):
            response = real_get(**kwargs)
            self.s3.put_object(Bucket=OUTPUT, Key=KEY, Body=b'{"other": 1}')
            return response

        with mock.patch.object(self.s3, "get_object", side_effect=get_then_overwrite):
            with pytest.raises(StaleEditError):
                self._save(_result("12"))
        assert self._stored() == b'{"other": 1}'
        assert history_items(self.table, OBJECT_KEY) == []

    def test_baseline_written_with_same_entry(self):
        saved = self._save(
            _result("12"),
            baseline_bucket=BASELINE,
            baseline=_result("13"),
            baseline_base_hash=None,
        )
        prediction = json.loads(self._stored())
        baseline = json.loads(self._stored(BASELINE))
        assert baseline["inference_result"]["Total"] == "13"
        assert baseline["_editHistory"] == [prediction["_editHistory"][-1]]
        assert saved.baseline_base_hash == sha256_hex(self._stored(BASELINE))
        (item,) = history_items(self.table, OBJECT_KEY)
        assert item["Details"]["baseline"] is True
        # A wrong baseline hash is stale; a null one (the editor could not hash
        # the baseline it loaded) is accepted over the stored object.
        common = dict(
            s3=self.s3,
            store=self.store,
            bucket=OUTPUT,
            key=KEY,
            actor="alice",
            object_key=OBJECT_KEY,
            section_id="1",
            baseline_bucket=BASELINE,
        )
        with pytest.raises(StaleEditError):
            save_section_edits(
                **common,
                edited=_result("14"),
                base_hash=saved.base_hash,
                baseline=_result("15"),
                baseline_base_hash=sha256_hex(b"an older baseline"),
            )
        again = save_section_edits(
            **common,
            edited=_result("14"),
            base_hash=saved.base_hash,
            baseline=_result("15"),
            baseline_base_hash=None,
        )
        baseline = json.loads(self._stored(BASELINE))
        assert baseline["inference_result"]["Total"] == "15"
        assert len(baseline["_editHistory"]) == 2
        assert again.baseline_base_hash == sha256_hex(self._stored(BASELINE))

    def test_null_baseline_hash_still_conditional(self):
        # The baseline changes between the server's read and its write.
        self.s3.put_object(Bucket=BASELINE, Key=KEY, Body=b'{"inference_result": {}}')
        real_get = self.s3.get_object

        def get(**kwargs):
            response = real_get(**kwargs)
            if kwargs["Bucket"] == BASELINE:
                self.s3.put_object(Bucket=BASELINE, Key=KEY, Body=b'{"other": 1}')
            return response

        with mock.patch.object(self.s3, "get_object", side_effect=get):
            with pytest.raises(StaleEditError):
                self._save(
                    _result("10"),
                    baseline_bucket=BASELINE,
                    baseline=_result("13"),
                    baseline_base_hash=None,
                )
        assert self._stored(BASELINE) == b'{"other": 1}'

    def test_no_change_writes_nothing(self):
        put = mock.patch.object(self.s3, "put_object", wraps=self.s3.put_object)
        with put as spy:
            saved = self._save(_result("10", history=[{"forged": True}]))
        spy.assert_not_called()
        assert saved.history_recorded is False
        assert saved.base_hash == sha256_hex(self.body)
        assert history_items(self.table, OBJECT_KEY) == []
