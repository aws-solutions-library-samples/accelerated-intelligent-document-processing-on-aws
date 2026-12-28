# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Pre-history records are copied into the history before they are destroyed."""

import json
from unittest import mock

import boto3
import pytest
from moto import mock_aws

from idp_common.document_history import DocumentHistoryStore
from idp_common.document_history.carry import (
    carry_review_history,
    carry_section_edits,
)
from idp_common.document_history.legacy import review_history_entries

from ._table import (
    REGION,
    TRACKING_TABLE,
    create_tracking_table,
    history_items,
    put_row,
)

KEY = "in/doc.pdf"
BUCKET = "carry-output-bucket"
URI = f"s3://{BUCKET}/{KEY}/sections/2/result.json"

UNMARKED = {
    "timestamp": "2026-03-01T10:00:00+00:00",
    "editedBy": "old-editor",
    "predictionEdits": {
        "changedFields": ["Total"],
        "changeCount": 1,
        "diffs": {"Total": {"originalValue": 1, "newValue": 2}},
    },
}
MARKED = {**UNMARKED, "timestamp": "2026-03-02T10:00:00+00:00", "historyId": "h-1"}


@pytest.mark.unit
class TestCarryForward:
    def setup_method(self):
        self.mock = mock_aws()
        self.mock.start()
        self.s3 = boto3.client("s3", region_name=REGION)
        self.s3.create_bucket(Bucket=BUCKET)
        self.table = create_tracking_table()
        put_row(self.table, KEY, expires_after=1_900_000_000)
        self.store = DocumentHistoryStore(TRACKING_TABLE)

    def teardown_method(self):
        self.mock.stop()

    def _put_result(self, history):
        self.s3.put_object(
            Bucket=BUCKET,
            Key=f"{KEY}/sections/2/result.json",
            Body=json.dumps({"inference_result": {}, "_editHistory": history}),
        )

    def test_unmarked_edit_history_carried(self):
        self._put_result([UNMARKED])
        assert carry_section_edits(self.s3, self.store, KEY, [URI, URI]) == 1
        # Copying again writes the same item, not a second one.
        carry_section_edits(self.s3, self.store, KEY, [URI])
        (item,) = history_items(self.table, KEY)
        assert item["Event"] == "field_edited" and item["Legacy"] is True
        assert item["Source"] == "legacy" and item["Actor"] == "old-editor"
        assert item["At"] == "2026-03-01T10:00:00.000Z"
        assert item["Details"]["section_id"] == "2"
        assert item["Details"]["changes"] == [{"field": "Total", "from": 1, "to": 2}]
        assert int(item["ExpiresAfter"]) == 1_900_000_000

    def test_marked_entries_not_carried(self):
        self._put_result([MARKED])
        assert carry_section_edits(self.s3, self.store, KEY, [URI]) == 0
        records = [
            {"sectionId": "1", "reviewedBy": "r", "reviewedAt": "2026-03-01T10:00:00Z"},
            {
                "action": "skip_all",
                "sectionId": "ALL_SKIPPED",
                "reviewedByEmail": "s@example.com",
                "reviewedAt": "2026-03-03T10:00:00Z",
                "reason": "dup",
            },
            {
                "action": "skip_all",
                "reviewedAt": "2026-03-04T10:00:00Z",
                "historyId": "x",
            },
        ]
        assert carry_review_history(self.store, KEY, records) == 2
        events = sorted(i["Event"] for i in history_items(self.table, KEY))
        assert events == ["section_reviewed", "skip_all"]
        (skip,) = review_history_entries(KEY, [records[1]])
        assert skip.actor == "s@example.com"
        assert skip.details == {"reason": "dup"}

    def test_carry_failure_never_raises(self, caplog):
        self._put_result([UNMARKED])
        store = mock.Mock()
        store.record_many.side_effect = RuntimeError("boom")
        assert carry_section_edits(self.s3, store, KEY, [URI]) == 0
        assert (
            carry_review_history(
                store, KEY, [{"sectionId": "1", "reviewedAt": "2026-03-01T10:00:00Z"}]
            )
            == 0
        )
        assert "document_history_carry_failed" in caplog.text
        # A result that is gone has nothing to copy.
        assert (
            carry_section_edits(self.s3, self.store, KEY, [URI.replace("/2/", "/9/")])
            == 0
        )
        assert carry_section_edits(self.s3, None, KEY, [URI]) == 0

    def test_row_history_carried_before_reupload(self):
        from idp_common.document_history import carry_before_row_replaced

        assert carry_before_row_replaced(self.s3, self.store, "in/other.pdf") is False
        self._put_result([UNMARKED])
        self.table.put_item(
            Item={
                "PK": f"doc#{KEY}",
                "SK": "none",
                "ExpiresAfter": 1_900_000_000,
                "Sections": [{"Id": "2", "OutputJSONUri": URI}],
                "HITLReviewHistory": [
                    {
                        "sectionId": "2",
                        "reviewedBy": "r",
                        "reviewedAt": "2026-03-05T10:00:00Z",
                    }
                ],
            }
        )
        assert carry_before_row_replaced(self.s3, self.store, KEY) is True
        events = sorted(i["Event"] for i in history_items(self.table, KEY))
        assert events == ["field_edited", "section_reviewed"]
        assert carry_before_row_replaced(self.s3, None, KEY) is None
