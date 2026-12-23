# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""listDocumentsByDateRange lists a document that was submitted more than once.

Each submission writes its own list entry, so a window holding two submissions of
one document yields two entries naming the same ``ObjectKey``. BatchGetItem refuses
a request that names one key twice, which failed the whole page. Each document is
now read once and the page still has one row per entry, each with its own
``ListPK``/``ListSK``.

The table is moto's, which refuses a duplicate key the way DynamoDB does, and the
shard query and batch read are the resolver's own.
"""

import importlib.util
import os
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("TRACKING_TABLE_NAME", "IDP-TrackingTable")

TABLE = "IDP-TrackingTable"
KEY = "invoices/march.pdf"
OTHER = "invoices/april.pdf"


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "list_documents_range_index_resubmitted", Path(__file__).with_name("index.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["list_documents_range_index_resubmitted"] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()


def _entry(timestamp, key):
    return {
        "PK": "list#2026-01-01#s#00",
        "SK": f"ts#{timestamp}#id#{key}",
        "ObjectKey": key,
    }


@pytest.fixture
def table(monkeypatch):
    monkeypatch.setenv("TRACKING_TABLE_NAME", TABLE)
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        created = resource.create_table(
            TableName=TABLE,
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
        for key in (KEY, OTHER):
            created.put_item(
                Item={
                    "PK": f"doc#{key}",
                    "SK": "none",
                    "ObjectKey": key,
                    "ObjectStatus": "COMPLETED",
                    "InitialEventTime": "2026-01-01T02:00:00Z",
                }
            )
        monkeypatch.setattr(index, "dynamodb", resource)
        yield created


def _list(limit=50):
    return index.handler(
        {
            "info": {"fieldName": "listDocumentsByDateRange"},
            "arguments": {
                "startDateTime": "2026-01-01T00:00:00Z",
                "endDateTime": "2026-01-01T03:59:59Z",
                "limit": limit,
            },
            "identity": {
                "claims": {"cognito:groups": ["Admin"], "email": "a@example.com"}
            },
        },
        None,
    )


@pytest.mark.unit
def test_a_resubmitted_document_is_listed_once_per_submission(table):
    first = _entry("2026-01-01T01:00:00.000Z", KEY)
    second = _entry("2026-01-01T02:00:00.000Z", KEY)
    table.put_item(Item=first)
    table.put_item(Item=second)
    table.put_item(Item=_entry("2026-01-01T01:30:00.000Z", OTHER))

    result = _list()

    rows = [(d["ObjectKey"], d["ListSK"]) for d in result["Documents"]]
    assert sorted(rows) == sorted(
        [
            (KEY, first["SK"]),
            (KEY, second["SK"]),
            (OTHER, f"ts#2026-01-01T01:30:00.000Z#id#{OTHER}"),
        ]
    )


@pytest.mark.unit
def test_each_key_is_requested_once(table, monkeypatch):
    table.put_item(Item=_entry("2026-01-01T01:00:00.000Z", KEY))
    table.put_item(Item=_entry("2026-01-01T02:00:00.000Z", KEY))
    real_client = boto3.client("dynamodb", region_name="us-east-1")
    requested = []

    class _Recording:
        def batch_get_item(self, RequestItems):
            requested.extend(k["PK"]["S"] for k in RequestItems[TABLE]["Keys"])
            return real_client.batch_get_item(RequestItems=RequestItems)

    monkeypatch.setattr(index.boto3, "client", lambda *a, **k: _Recording())

    _list()

    assert requested == [f"doc#{KEY}"]
