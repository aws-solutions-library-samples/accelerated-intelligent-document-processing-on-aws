# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A document delete removes its history entries (``hist#``, IDP-0015).

The entries share the document's tracking-table partition, so the delete removes
them on every path, with or without a review store.
"""

import os

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from moto import mock_aws

from idp_common.delete_documents import delete_single_document

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

REGION = "us-east-1"
KEY = "inv.pdf"


@pytest.fixture()
def env():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=REGION)
        table = ddb.create_table(
            TableName="tracking",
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
        s3 = boto3.client("s3", region_name=REGION)
        for bucket in ("in-bucket", "out-bucket"):
            s3.create_bucket(Bucket=bucket)
        s3.put_object(Bucket="in-bucket", Key=KEY, Body=b"%PDF")
        table.put_item(Item={"PK": f"doc#{KEY}", "SK": "none", "ObjectKey": KEY})
        for i in range(3):
            table.put_item(
                Item={
                    "PK": f"doc#{KEY}",
                    "SK": f"hist#{1000 + i:013d}#doc#s{i}",
                    "Event": "uploaded",
                }
            )
        table.put_item(Item={"PK": f"doc#{KEY}", "SK": "run#r1"})
        # Another document's history is left alone.
        table.put_item(Item={"PK": "doc#other.pdf", "SK": "hist#0000000001000#doc#s0"})
        yield table, s3


def _partition(table, key):
    return table.query(KeyConditionExpression=Key("PK").eq(f"doc#{key}"))["Items"]


@pytest.mark.unit
class TestHistoryDeleted:
    def test_history_records_deleted(self, env):
        table, s3 = env
        result = delete_single_document(KEY, table, s3, "in-bucket", "out-bucket")
        assert result["errors"] == []
        assert result["deleted"]["history_records"] == 3
        assert result["deleted"]["run_records"] == 1
        assert _partition(table, KEY) == []
        assert len(_partition(table, "other.pdf")) == 1

    def test_deleted_without_a_review_store(self, env):
        table, s3 = env
        delete_single_document(
            KEY, table, s3, "in-bucket", "out-bucket", review_store=None
        )
        assert not [i for i in _partition(table, KEY) if i["SK"].startswith("hist#")]

    def test_a_dry_run_deletes_nothing(self, env):
        table, s3 = env
        delete_single_document(KEY, table, s3, "in-bucket", "out-bucket", dry_run=True)
        assert len(_partition(table, KEY)) == 5

    def test_a_failed_history_delete_is_reported_and_the_rest_still_runs(
        self, env, monkeypatch
    ):
        table, s3 = env

        def boom(*_args, **_kwargs):
            raise RuntimeError("secret detail")

        monkeypatch.setattr("idp_common.delete_documents._delete_history_records", boom)
        result = delete_single_document(KEY, table, s3, "in-bucket", "out-bucket")

        # Reported by exception type only, so the message carries no AWS detail.
        assert result["errors"] == ["Error deleting history records: RuntimeError"]
        assert result["deleted"]["history_records"] == 0
        assert result["deleted"]["run_records"] == 1
        assert [
            i["SK"] for i in _partition(table, KEY) if not i["SK"].startswith("hist#")
        ] == []
