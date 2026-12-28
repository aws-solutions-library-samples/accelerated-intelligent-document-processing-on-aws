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
    other_changed_keys,
    save_section_edits,
    server_edit,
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


def _lines(rows, **extra):
    return {"inference_result": {"Lines": rows, **extra}}


def _rows(count):
    return [{"n": str(i), "amount": f"{i}.00"} for i in range(count)]


@pytest.mark.unit
class TestDiffFieldsByRow:
    """A production section edit compares list rows by content (#3025), with the
    same implementation as the Test Studio label edit history (#2994)."""

    def test_removing_one_row_records_one_change(self):
        rows = _rows(10)
        assert diff_fields(_lines(rows), _lines(rows[:3] + rows[4:])) == {
            "Lines[3]": {"originalValue": rows[3], "newValue": None}
        }

    def test_adding_one_row_records_one_change(self):
        rows = _rows(10)
        added = {"n": "new", "amount": "9.99"}
        assert diff_fields(_lines(rows), _lines(rows[:2] + [added] + rows[2:])) == {
            "Lines[2]": {"originalValue": None, "newValue": added}
        }

    def test_an_edit_inside_a_row_is_one_value(self):
        rows = _rows(4)
        after = [dict(r) for r in rows]
        after[2]["amount"] = "7.77"
        assert diff_fields(_lines(rows), _lines(after)) == {
            "Lines[2].amount": {"originalValue": "2.00", "newValue": "7.77"}
        }

    def test_a_row_removed_and_another_added_at_one_index_keeps_both(self):
        """Two gaps reach index 3 from both sides; neither row may be lost."""
        rows = {k: {"n": k} for k in "ABCDEFP"} | {
            f"X{i}": {"n": f"X{i}"} for i in range(1, 5)
        }
        before = [rows[k] for k in "ABCDEF"]
        after = [rows["X1"], rows["X2"], rows["X3"], rows["X4"], rows["B"], rows["P"]]
        diffs = diff_fields(_lines(before), _lines(after))
        assert diffs["Lines[3]"] == {
            "originalValue": rows["D"],
            "newValue": rows["X4"],
        }

    def test_one_implementation_for_both_edit_histories(self, monkeypatch):
        from idp_common import field_diff
        from idp_common.review_queues.testset_labels import field_diffs

        calls = []
        real = field_diff.diff_field_values

        def spy(before, after):
            calls.append((before, after))
            return real(before, after)

        monkeypatch.setattr(field_diff, "diff_field_values", spy)
        rows = _rows(5)
        before, after = _lines(rows), _lines(rows[1:])
        assert diff_fields(before, after) == field_diffs(before, after)
        assert len(calls) == 2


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

    def test_a_removed_row_is_one_change_on_both_sides(self):
        rows = _rows(8)
        body = json.dumps(_lines(rows), indent=2).encode()
        self.s3.put_object(Bucket=OUTPUT, Key=KEY, Body=body)
        self.s3.put_object(Bucket=BASELINE, Key=KEY, Body=body)
        edited = json.dumps(_lines(rows[:5] + rows[6:]))
        self._save(
            edited,
            base_hash=sha256_hex(body),
            baseline_bucket=BASELINE,
            baseline=edited,
            baseline_base_hash=sha256_hex(body),
        )
        entry = json.loads(self._stored())["_editHistory"][-1]
        removed = {"Lines[5]": {"originalValue": rows[5], "newValue": None}}
        assert entry["predictionEdits"]["diffs"] == removed
        assert entry["baselineEdits"]["diffs"] == removed
        (item,) = history_items(self.table, OBJECT_KEY)
        assert item["Details"]["change_count"] == 1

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


# ------------------------------------------------ server-owned review, other keys

FORGED_REVIEW = {"confirmed": True, "cycle_id": "forged-cycle"}
GENUINE_REVIEW = {"confirmed": False, "cycle_id": "cycle-1", "reviewer": "rev"}


@pytest.mark.unit
class TestSaveKeepsTheStoredReview:
    """``review`` is written only by a finished review queue cycle, so a save writes
    the stored record, never a posted one (engine: moto S3)."""

    def setup_method(self):
        self.mock = mock_aws()
        self.mock.start()
        self.s3 = boto3.client("s3", region_name=REGION)
        self.s3.create_bucket(Bucket=OUTPUT)
        self.table = create_tracking_table()
        put_row(self.table, OBJECT_KEY, expires_after=1_900_000_000)
        self.store = DocumentHistoryStore(TRACKING_TABLE)

    def teardown_method(self):
        self.mock.stop()

    def _put(self, stored):
        self.body = json.dumps(stored, indent=2).encode()
        self.s3.put_object(Bucket=OUTPUT, Key=KEY, Body=self.body)

    def _save(self, edited):
        return save_section_edits(
            s3=self.s3,
            store=self.store,
            bucket=OUTPUT,
            key=KEY,
            edited=json.dumps(edited),
            actor="alice",
            base_hash=sha256_hex(self.body),
            object_key=OBJECT_KEY,
            section_id="1",
        )

    def _written(self):
        return json.loads(self.s3.get_object(Bucket=OUTPUT, Key=KEY)["Body"].read())

    def test_a_posted_review_is_not_written_where_none_is_stored(self):
        self._put(_result("10"))
        self._save({**_result("12"), "review": FORGED_REVIEW})
        written = self._written()
        assert written["inference_result"]["Total"] == "12"
        assert "review" not in written

    def test_the_stored_review_is_kept_over_a_posted_one(self):
        self._put({**_result("10"), "review": GENUINE_REVIEW})
        self._save({**_result("12"), "review": FORGED_REVIEW})
        written = self._written()
        assert written["inference_result"]["Total"] == "12"
        assert written["review"] == GENUINE_REVIEW

    def test_an_ordinary_edit_keeps_the_stored_review(self):
        # The editor posts the whole object back, review included.
        self._put({**_result("10"), "review": GENUINE_REVIEW})
        self._save({**_result("12"), "review": GENUINE_REVIEW})
        assert self._written()["review"] == GENUINE_REVIEW

    def test_a_review_only_change_writes_and_records_nothing(self):
        self._put(_result("10"))
        saved = self._save({**_result("10"), "review": FORGED_REVIEW})
        assert "review" not in self._written()
        assert saved.history_recorded is False
        assert history_items(self.table, OBJECT_KEY) == []

    def test_a_class_change_beside_a_field_is_recorded(self):
        self._put({**_result("10"), "document_class": {"type": "invoice"}})
        saved = self._save({**_result("12"), "document_class": {"type": "receipt"}})
        written = self._written()
        assert written["document_class"] == {"type": "receipt"}
        entry = written["_editHistory"][-1]
        assert entry["predictionEdits"]["otherChangedKeys"] == ["document_class"]
        assert entry["predictionEdits"]["changedFields"] == ["Total"]
        (item,) = history_items(self.table, OBJECT_KEY)
        assert item["Details"]["other_changed_keys"] == ["document_class"]
        assert saved.history_recorded is True

    def test_a_metadata_only_change_is_written_and_recorded(self):
        self._put({**_result("10"), "metadata": {"pages": 1}})
        saved = self._save({**_result("10"), "metadata": {"pages": 9}})
        written = self._written()
        assert written["metadata"] == {"pages": 9}
        entry = written["_editHistory"][-1]
        assert entry["predictionEdits"]["otherChangedKeys"] == ["metadata"]
        assert entry["predictionEdits"]["changeCount"] == 0
        (item,) = history_items(self.table, OBJECT_KEY)
        assert item["Event"] == "field_edited"
        assert item["Details"]["other_changed_keys"] == ["metadata"]
        assert saved.history_recorded is True


@pytest.mark.unit
class TestServerEdit:
    """The legacy section review's write (``complete_section_review``)."""

    def _edit(self, stored, edited):
        return server_edit(
            stored,
            edited,
            edited_by="rev",
            section_id="1",
            base_tag="etag-1",
            source="section-review",
        )

    def test_a_posted_review_is_not_written_where_none_is_stored(self):
        saved, entry = self._edit(
            _result("10"), {**_result("12"), "review": FORGED_REVIEW}
        )
        assert "review" not in saved
        assert entry is not None

    def test_the_stored_review_is_kept_over_a_posted_one(self):
        saved, _ = self._edit(
            {**_result("10"), "review": GENUINE_REVIEW},
            {**_result("10"), "review": FORGED_REVIEW},
        )
        assert saved["review"] == GENUINE_REVIEW

    def test_a_class_only_change_returns_an_entry(self):
        saved, entry = self._edit(
            {**_result("10"), "document_class": {"type": "invoice"}},
            {**_result("10"), "document_class": {"type": "receipt"}},
        )
        assert entry is not None
        assert entry["predictionEdits"]["otherChangedKeys"] == ["document_class"]
        assert saved["_editHistory"][-1] == entry

    def test_a_removed_row_is_one_change(self):
        rows = _rows(6)
        _, entry = self._edit(_lines(rows), _lines(rows[1:]))
        assert entry is not None
        assert entry["predictionEdits"]["changeCount"] == 1
        assert entry["predictionEdits"]["changedFields"] == ["Lines[0]"]

    def test_no_change_returns_no_entry(self):
        stored = {**_result("10"), "metadata": {"pages": 1}}
        saved, entry = self._edit(stored, json.loads(json.dumps(stored)))
        assert entry is None
        assert "_editHistory" not in saved


@pytest.mark.unit
class TestOtherChangedKeys:
    def test_keys_outside_the_extracted_values_and_server_keys(self):
        before = {
            "inference_result": {"a": 1},
            "_editHistory": [1],
            "review": {"confirmed": False},
            "metadata": {"x": 1},
            "explainability_info": [{"a": 0.5}],
            "gone": True,
        }
        after = {
            "inference_result": {"a": 2},
            "_editHistory": [2],
            "review": {"confirmed": True},
            "metadata": {"x": 1},
            "explainability_info": [{"a": 0.9}],
            "added": None,
        }
        assert other_changed_keys(before, after) == [
            "added",
            "explainability_info",
            "gone",
        ]
