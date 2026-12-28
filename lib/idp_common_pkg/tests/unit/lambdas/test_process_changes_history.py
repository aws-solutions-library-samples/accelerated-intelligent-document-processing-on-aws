# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Process Changes and a regroup record the document's history (IDP-0015).

The real resolver ``handler`` against moto (the Process Changes environment).
"""

import json

import boto3
import pytest
from boto3.dynamodb.conditions import Key

from idp_common.document_history import DocumentHistoryEntry, DocumentHistoryStore

from .test_process_changes_caller_checks import (
    OBJECT_KEY,
    OUTPUT_BUCKET,
    RESULT_KEY,
    TRACKING,
    _seed,
    process_changes_env,
)

OLD_EDIT = {
    "timestamp": "2026-03-01T10:00:00+00:00",
    "editedBy": "old-editor",
    "predictionEdits": {
        "changedFields": ["a"],
        "changeCount": 1,
        "diffs": {"a": {"originalValue": 0, "newValue": 1}},
    },
}


@pytest.fixture
def env():
    with process_changes_env() as built:
        yield built


def _admin_event(field, arguments):
    return {
        "info": {"fieldName": field},
        "identity": {
            "username": "admin",
            "claims": {
                "cognito:username": "admin",
                "email": "admin@example.com",
                "cognito:groups": ["Admin"],
            },
        },
        "arguments": {"objectKey": OBJECT_KEY, **arguments},
    }


def _history(env):
    return env.tracking.query(
        KeyConditionExpression=Key("PK").eq(f"doc#{OBJECT_KEY}")
        & Key("SK").begins_with("hist#")
    )["Items"]


_SHAPES = [
    pytest.param(
        {
            "modifiedSections": [],
            "modifiedPages": [{"pageId": 1, "textModified": True}],
        },
        "page_text_edited",
        id="page-text",
    ),
    pytest.param(
        {"modifiedSections": [], "modifiedPages": [{"pageId": 1, "classReset": True}]},
        "page_class_reset",
        id="class-reset",
    ),
    pytest.param(
        {
            "modifiedSections": [
                {"sectionId": "1", "classification": "invoice", "pageIds": ["1"]}
            ],
            "modifiedPages": [],
        },
        "reextracted",
        id="reextract",
    ),
    pytest.param(
        {
            "modifiedSections": [
                {"sectionId": "1", "classification": "receipt", "pageIds": ["1"]}
            ],
            "modifiedPages": [],
        },
        "changes_processed",
        id="reclassify",
    ),
    pytest.param(
        {
            "modifiedSections": [
                {"sectionId": "1", "classification": "invoice", "pageIds": ["1"]}
            ],
            "modifiedPages": [{"pageId": 1, "textModified": True}],
        },
        "changes_processed",
        id="mixed",
    ),
]


@pytest.mark.unit
@pytest.mark.parametrize("changes, code", _SHAPES)
def test_event_code_by_shape(env, changes, code):
    _seed(env)
    result = env.mod.handler(_admin_event("processChanges", changes), None)
    assert result["success"] is True, result
    (item,) = _history(env)
    assert item["Event"] == code
    assert item["SourceId"] == result["processingJobId"]
    assert item["Actor"] == "admin@example.com"
    assert item["Details"]["start"]


@pytest.mark.unit
def test_survives_process_changes_reextraction(env):
    _seed(env)
    boto3.client("s3").put_object(
        Bucket=OUTPUT_BUCKET,
        Key=RESULT_KEY,
        Body=json.dumps({"inference_result": {"a": 1}, "_editHistory": [OLD_EDIT]}),
    )
    DocumentHistoryStore(TRACKING).record(
        DocumentHistoryEntry.new(
            OBJECT_KEY, "uploaded", source="doc", source_id="v:1", now_ms=1
        )
    )
    changes = {
        "modifiedSections": [
            {"sectionId": "1", "classification": "invoice", "pageIds": ["1"]}
        ],
        "modifiedPages": [],
    }
    assert env.mod.handler(_admin_event("processChanges", changes), None)["success"]
    events = sorted(item["Event"] for item in _history(env))
    # The entry from before stays, the run is recorded, and the deleted result's
    # pre-history edit was copied in before it was deleted.
    assert events == ["field_edited", "reextracted", "uploaded"]
    assert not env.result_exists()


@pytest.mark.unit
@pytest.mark.parametrize("changes, code", _SHAPES)
def test_a_run_a_routing_rule_asked_for_is_given_up(env, changes, code):
    """The document was aborted before that run was queued. Its late event must not
    delete the edits and take over the run Process Changes queues."""
    from idp_common.dynamodb.service import DocumentDynamoDBService
    from idp_common.run_plan.routing_rerun import already_handed_off, rerun_token

    execution = "arn:aws:states:us-east-1:123456789012:execution:sm:run-1"
    _seed(
        env,
        ObjectStatus="ABORTED",
        WorkflowExecutionArn=execution,
        RoutingRerun={
            "token": rerun_token(execution),
            "routed_by": {"rule_id": "rescan"},
        },
    )
    documents = DocumentDynamoDBService(table_name=TRACKING)
    assert not already_handed_off(documents, OBJECT_KEY, execution)

    result = env.mod.handler(_admin_event("processChanges", changes), None)

    assert result["success"] is True, result
    assert already_handed_off(documents, OBJECT_KEY, execution)
    entries = {item["Event"]: item for item in _history(env)}
    assert set(entries) == {code, "rerun_by_routing_not_run"}
    assert entries["rerun_by_routing_not_run"]["Details"]["reason"] == "aborted"


@pytest.mark.unit
def test_regroup_recorded(env):
    _seed(env)
    result = env.mod.handler(
        _admin_event(
            "updateDocumentSections",
            {"sections": [{"sectionId": "1", "pageIds": ["1"], "classification": "x"}]},
        ),
        None,
    )
    assert result["success"] is True, result
    (item,) = _history(env)
    assert item["Event"] == "page_grouping_edited"
    assert item["Details"]["sections"] == [
        {"section_id": "1", "page_ids": ["1"], "classification": "x"}
    ]
    assert item["Details"]["section_count"] == 1
