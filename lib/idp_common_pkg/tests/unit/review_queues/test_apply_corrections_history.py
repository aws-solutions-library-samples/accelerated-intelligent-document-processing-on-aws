# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A queue review's field edits are recorded at finalize, once.

``finalize.apply_corrections`` against moto: the output bucket through the real
``idp_common.s3`` helpers and a tracking table holding the document history.
"""

import json
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

import idp_common.s3 as s3_module
from idp_common.document_history import DocumentHistoryStore
from idp_common.review_queues.finalize import apply_corrections
from idp_common.review_queues.models import DraftRecord, ReviewItemRecord
from tests.unit.document_history._table import (
    TRACKING_TABLE,
    create_tracking_table,
    history_items,
    put_row,
)

pytestmark = pytest.mark.unit

REGION = "us-east-1"
BUCKET = "apply-corrections-history"
KEY = "claims/packet.pdf"
CYCLE = "0123456789abcdef01234"
DISPOSED_AT = "2026-11-16T09:30:00.000Z"
REVIEWER = "reviewer@example.com"
RESULT_KEY = f"{KEY}/sections/1/result.json"
DRAFT_KEY = f"{KEY}/review/drafts/{CYCLE}/1.json"
EARLIER = {"timestamp": "2026-01-01T00:00:00+00:00", "editedBy": "someone"}


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        monkeypatch.setattr(s3_module, "_s3_client", None)
        client = boto3.client("s3", region_name=REGION)
        client.create_bucket(Bucket=BUCKET)
        table = create_tracking_table()
        put_row(table, KEY, expires_after=1_900_000_000)
        yield SimpleNamespace(
            s3=client, table=table, history=DocumentHistoryStore(TRACKING_TABLE)
        )


def _put(env, key, body):
    env.s3.put_object(Bucket=BUCKET, Key=key, Body=json.dumps(body).encode())


def _stored(env):
    return env.s3.get_object(Bucket=BUCKET, Key=RESULT_KEY)["Body"].read()


def _document():
    return SimpleNamespace(
        input_key=KEY,
        sections=[
            SimpleNamespace(
                section_id="1", extraction_result_uri=f"s3://{BUCKET}/{RESULT_KEY}"
            )
        ],
    )


def _item():
    return ReviewItemRecord(
        doc_key=KEY,
        cycle_id=CYCLE,
        profile="default",
        queue="default",
        state="FINALIZING",
        version=5,
        enqueued_at="2026-11-16T09:00:00.000Z",
        enqueued_at_ms=1,
        sections=["1"],
        disposition="complete",
        disposed_by=REVIEWER,
        disposed_at=DISPOSED_AT,
    )


def _drafts():
    return [
        DraftRecord(
            doc_key=KEY, cycle_id=CYCLE, section_id="1", S3Key=DRAFT_KEY, revision=2
        )
    ]


def _seed(env, draft_total=120):
    _put(
        env, RESULT_KEY, {"inference_result": {"Total": 100}, "_editHistory": [EARLIER]}
    )
    # A draft written before drafts were stripped carries a client list: not kept.
    _put(
        env,
        DRAFT_KEY,
        {"inference_result": {"Total": draft_total}, "_editHistory": [{"forged": 1}]},
    )


def _apply(env, item):
    return apply_corrections(
        _document(), _drafts(), s3_module, BUCKET, item=item, history=env.history
    )


def test_review_edits_recorded_once_at_finalize(env):
    _seed(env)
    assert _apply(env, _item()) == 1
    stored = json.loads(_stored(env))
    assert stored["inference_result"] == {"Total": 120}
    earlier, entry = stored["_editHistory"]
    assert earlier == EARLIER
    assert entry["cycleId"] == CYCLE and entry["editedBy"] == REVIEWER
    assert entry["timestamp"] == DISPOSED_AT
    assert entry["predictionEdits"]["diffs"] == {
        "Total": {"originalValue": 100, "newValue": 120}
    }
    (item,) = history_items(env.table, KEY)
    assert item["Event"] == "field_edited" and item["CycleId"] == CYCLE
    assert item["SourceId"] == entry["historyId"]
    assert item["Details"]["section_id"] == "1"
    assert int(item["ExpiresAfter"]) == 1_900_000_000


def test_finalize_retry_is_idempotent(env):
    _seed(env)
    _apply(env, _item())
    first = _stored(env)
    _apply(env, _item())
    assert _stored(env) == first
    assert len(json.loads(first)["_editHistory"]) == 2
    assert len(history_items(env.table, KEY)) == 1


def test_released_draft_records_nothing(env):
    # A draft the reviewer left unchanged, and a copy with no review item (the
    # draft of a review that was not completed), record no edit.
    _seed(env, draft_total=100)
    _apply(env, _item())
    assert json.loads(_stored(env))["_editHistory"] == [EARLIER]
    _seed(env)
    _apply(env, None)
    stored = json.loads(_stored(env))
    assert stored["_editHistory"] == [EARLIER]
    assert stored["inference_result"] == {"Total": 120}
    assert history_items(env.table, KEY) == []


def test_a_removed_row_is_recorded_as_one_change(env):
    """The finalize diff matches list rows by content, as the editor's save does
    (#3025): removing one row of ten records one change, not one per later value."""
    rows = [{"n": str(i), "amount": f"{i}.00"} for i in range(10)]
    _put(env, RESULT_KEY, {"inference_result": {"Lines": rows}})
    _put(env, DRAFT_KEY, {"inference_result": {"Lines": rows[:3] + rows[4:]}})
    assert _apply(env, _item()) == 1
    (entry,) = json.loads(_stored(env))["_editHistory"]
    assert entry["predictionEdits"]["diffs"] == {
        "Lines[3]": {"originalValue": rows[3], "newValue": None}
    }
    (item,) = history_items(env.table, KEY)
    assert item["Details"]["change_count"] == 1
