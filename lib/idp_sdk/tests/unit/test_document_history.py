# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``IDPClient.document.get_history`` (IDP-0015): a thin layer over
``idp_common.document_history``.

The tables are moto tables and the stack-resource lookup is replaced, so what is
under test is the SDK's use of the library: the tables it reads, the region, the
unsealed paging token, the models and the error mapping.
"""

import boto3
import pytest
from moto import mock_aws

from idp_common.document_history import (
    EVENT_LABELS,
    DocumentHistoryEntry,
    DocumentHistoryStore,
)
from idp_common.dynamodb.client import DynamoDBClient
from idp_sdk import DocumentHistoryItem, DocumentHistoryResult, IDPClient
from idp_sdk.exceptions import (
    IDPProcessingError,
    IDPResourceNotFoundError,
    IDPValidationError,
)

pytestmark = pytest.mark.unit

REGION = "eu-west-1"
KEY = "batch/inv.pdf"


def _table(ddb, name):
    return ddb.create_table(
        TableName=name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def stack(monkeypatch):
    with mock_aws():
        # The tables exist in the client's region only: a read in any other
        # region fails, so a passing test shows the region was threaded.
        ddb = boto3.resource("dynamodb", region_name=REGION)
        tracking = _table(ddb, "sdk-tracking")
        hitl = _table(ddb, "sdk-hitl")
        tracking.put_item(Item={"PK": f"doc#{KEY}", "SK": "none", "ObjectKey": KEY})
        store = DocumentHistoryStore(
            "sdk-tracking", client=DynamoDBClient("sdk-tracking", region=REGION)
        )
        for i, event in enumerate(("uploaded", "completed", "field_edited")):
            store.record(
                DocumentHistoryEntry.new(
                    KEY,
                    event,
                    source="doc",
                    source_id=f"s{i}",
                    actor="rev@example.com",
                    details={"note": "a note"},
                    now_ms=1_000 + i,
                ),
                expires_after=None,
            )
        hitl.put_item(
            Item={
                "PK": f"DOC#{KEY}",
                "SK": f"H#{'0' * 21}#{500:013d}#ab12",
                "At": "1970-01-01T00:00:00.500Z",
                "Event": "claimed",
                "Details": {},
            }
        )
        resources = {
            "DocumentsTable": "sdk-tracking",
            "HITLTable": "sdk-hitl",
            "OutputBucket": "out",
        }
        client = IDPClient(stack_name="s", region=REGION)
        monkeypatch.setattr(
            client, "_get_stack_resources", lambda name=None: dict(resources)
        )
        yield client, resources


def test_entries_newest_first_with_labels(stack):
    client, _ = stack
    page = client.document.get_history(KEY)
    assert isinstance(page, DocumentHistoryResult)
    assert all(isinstance(e, DocumentHistoryItem) for e in page.entries)
    assert [e.event for e in page.entries] == [
        "field_edited",
        "completed",
        "uploaded",
        "claimed",
    ]
    assert [e.label for e in page.entries] == [
        EVENT_LABELS[e.event] for e in page.entries
    ]
    assert page.entries[0].details == {"note": "a note"}
    assert page.entries[-1].legacy is True and page.entries[0].legacy is False
    assert page.document_id == KEY and page.next_token is None


def test_kind_and_paging(stack):
    client, _ = stack
    results = client.document.get_history(KEY, kind="review_results")
    assert [e.event for e in results.entries] == ["completed"]
    seen, token = [], None
    for _ in range(10):
        page = client.document.get_history(KEY, limit=1, next_token=token)
        seen += [e.id for e in page.entries]
        token = page.next_token
        if not token:
            break
    assert len(seen) == 4 and len(set(seen)) == 4


def test_without_a_hitl_table_the_queue_history_is_skipped(stack):
    client, resources = stack
    resources["HITLTable"] = ""
    page = client.document.get_history(KEY)
    assert "claimed" not in [e.event for e in page.entries]


@pytest.mark.parametrize(
    "kwargs",
    [{"kind": "everything"}, {"limit": "many"}, {"next_token": "%%%"}],
)
def test_bad_arguments_are_validation_errors(stack, kwargs):
    client, _ = stack
    with pytest.raises(IDPValidationError):
        client.document.get_history(KEY, **kwargs)


def test_no_tracking_table(stack):
    client, resources = stack
    resources["DocumentsTable"] = ""
    with pytest.raises(IDPResourceNotFoundError):
        client.document.get_history(KEY)


def test_a_failed_read_is_a_processing_error(stack):
    client, resources = stack
    resources["DocumentsTable"] = "no-such-table"
    with pytest.raises(IDPProcessingError, match="document history"):
        client.document.get_history(KEY)
