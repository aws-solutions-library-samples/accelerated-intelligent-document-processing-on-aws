# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The legacy section review records the document's history (IDP-0015).

A save or a completion with edits gets a server-built ``_editHistory`` entry and a
``field_edited`` history entry; a completed section records ``section_reviewed``,
and its ``HITLReviewHistory`` record carries the entry's ``historyId``. Against
moto, with the fixtures of ``test_index_review_lifecycle.py``.
"""

import json

import pytest
import test_index_review_lifecycle as lifecycle
from boto3.dynamodb.conditions import Key
from test_index_review_lifecycle import (
    DOC_PK,
    OUTPUT_BUCKET,
    OUTPUT_KEY,
    TRACKING_TABLE,
    FakeDocument,
    FakeSection,
    put_doc,
    read_doc,
    run_complete,
    run_save,
    s3_json,
)

# The moto account and the freshly imported resolver of the lifecycle suite.
aws = lifecycle.aws
mod = lifecycle.mod
table = lifecycle.table

OLD = {"timestamp": "2026-01-01T00:00:00+00:00", "editedBy": "earlier"}


@pytest.fixture(autouse=True)
def history_table(monkeypatch):
    monkeypatch.setenv("DOCUMENT_HISTORY_TABLE", TRACKING_TABLE)


def _history(tracking):
    return tracking.query(
        KeyConditionExpression=Key("PK").eq(DOC_PK) & Key("SK").begins_with("hist#")
    )["Items"]


def _stored_before(resolver):
    resolver.s3_client.put_object(
        Bucket=OUTPUT_BUCKET,
        Key=OUTPUT_KEY,
        Body=json.dumps(
            {
                "inference_result": {"total": "10.00"},
                "_editHistory": [OLD],
            }
        ),
    )


@pytest.mark.unit
def test_save_builds_edit_history_and_records_field_edited(mod, table):
    put_doc(table, HITLStatus="InProgress", HITLReviewOwner="rev", ExpiresAfter=1)
    _stored_before(mod)
    run_save(mod, ["Reviewer"])
    stored = s3_json(mod, OUTPUT_BUCKET, OUTPUT_KEY)
    old, entry = stored["_editHistory"]
    assert old == OLD
    assert entry["editedBy"] == "rev" and entry["source"] == "section-review"
    assert entry["predictionEdits"]["diffs"] == {
        "total": {"originalValue": "10.00", "newValue": "42.00"}
    }
    (item,) = _history(table)
    assert item["Event"] == "field_edited"
    assert item["SourceId"] == entry["historyId"]


@pytest.mark.unit
def test_complete_records_section_reviewed_with_history_id(mod, table):
    put_doc(table, HITLStatus="InProgress", HITLReviewOwner="rev")
    _stored_before(mod)
    document = FakeDocument(
        [FakeSection("sec-1", f"s3://{OUTPUT_BUCKET}/{OUTPUT_KEY}")],
        pending=["sec-1"],
    )
    run_complete(
        mod,
        document,
        section_id="sec-1",
        edited_data=json.dumps({"inference_result": {"total": "42.00"}}),
        username="rev",
        user_email="rev@example.com",
    )
    (record,) = read_doc(table)["HITLReviewHistory"]
    items = {item["Event"]: item for item in _history(table)}
    assert set(items) == {"field_edited", "section_reviewed"}
    reviewed = items["section_reviewed"]
    assert reviewed["SourceId"] == record["historyId"]
    assert reviewed["Actor"] == "rev@example.com"
    assert reviewed["Details"]["section_id"] == "sec-1"
    assert items["field_edited"]["Actor"] == "rev@example.com"


@pytest.mark.unit
def test_a_class_only_save_is_recorded(mod, table):
    # A save changing no extracted value but the section's class is written, so it
    # is recorded too, naming the key that changed.
    put_doc(table, HITLStatus="InProgress", HITLReviewOwner="rev", ExpiresAfter=1)
    mod.s3_client.put_object(
        Bucket=OUTPUT_BUCKET,
        Key=OUTPUT_KEY,
        Body=json.dumps(
            {
                "document_class": {"type": "invoice"},
                "inference_result": {"total": "10.00"},
                "_editHistory": [OLD],
            }
        ),
    )
    run_save(
        mod,
        ["Reviewer"],
        edited={
            "document_class": {"type": "receipt"},
            "inference_result": {"total": "10.00"},
        },
    )
    stored = s3_json(mod, OUTPUT_BUCKET, OUTPUT_KEY)
    assert stored["document_class"] == {"type": "receipt"}
    old, entry = stored["_editHistory"]
    assert old == OLD
    assert entry["predictionEdits"]["otherChangedKeys"] == ["document_class"]
    (item,) = _history(table)
    assert item["Event"] == "field_edited"
    assert item["Details"]["other_changed_keys"] == ["document_class"]


@pytest.mark.unit
def test_a_save_keeps_the_stored_review_record(mod, table):
    put_doc(table, HITLStatus="InProgress", HITLReviewOwner="rev", ExpiresAfter=1)
    _stored_before(mod)
    run_save(
        mod,
        ["Reviewer"],
        edited={
            "inference_result": {"total": "42.00"},
            "review": {"confirmed": True, "cycle_id": "c"},
        },
    )
    stored = s3_json(mod, OUTPUT_BUCKET, OUTPUT_KEY)
    assert stored["inference_result"] == {"total": "42.00"}
    assert "review" not in stored
