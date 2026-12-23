# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``IDPClient.attributes`` (#1851): a thin layer over ``idp_common.attribute_lookup``.

The stack's tables are moto tables, the tracking table built from the template's
own ``TrackingTable`` definition, and the stack-resource lookup is replaced, so what
is under test is the SDK's use of the library, not CloudFormation.
"""

from pathlib import Path

import boto3
import pytest
import yaml
from moto import mock_aws

from idp_common import attribute_lookup as al
from idp_sdk import IDPClient
from idp_sdk.exceptions import IDPValidationError
from idp_sdk.models import AttributeLookupResult

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]


def _tracking_definition():
    class _Loader(yaml.SafeLoader):
        pass

    _Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    template = yaml.load((REPO / "template.yaml").read_text(), Loader=_Loader)
    return template["Resources"]["TrackingTable"]["Properties"]


@pytest.fixture
def client(monkeypatch):
    props = _tracking_definition()
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        tracking = ddb.create_table(
            TableName="sdk-tracking",
            KeySchema=props["KeySchema"],
            AttributeDefinitions=props["AttributeDefinitions"],
            GlobalSecondaryIndexes=[
                {k: g[k] for k in ("IndexName", "KeySchema", "Projection")}
                for g in props["GlobalSecondaryIndexes"]
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        ddb.create_table(
            TableName="sdk-config",
            KeySchema=[{"AttributeName": "Configuration", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "Configuration", "AttributeType": "S"}
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        names = {"TrackingTable": "sdk-tracking", "ConfigurationTable": "sdk-config"}
        import idp_sdk._core.stack_info as stack_info

        monkeypatch.setattr(
            stack_info.StackInfo,
            "_get_table_name",
            lambda self, logical_id: names.get(logical_id, ""),
        )
        for i in range(3):
            key = f"doc{i}.pdf"
            attrs = {"account_id": "A" if i < 2 else "B", "n": i}
            tracking.put_item(
                Item={
                    "PK": f"doc#{key}",
                    "SK": "none",
                    "ObjectKey": key,
                    "ObjectStatus": "COMPLETED",
                    "ConfigVersion": "p",
                    "DocumentAttributes": attrs,
                }
            )
        yield IDPClient(stack_name="s", region="us-east-1"), tracking


def test_nothing_is_indexed_until_an_admin_sets_keys(client):
    c, _ = client
    assert c.attributes.indexed_keys() == []
    with pytest.raises(IDPValidationError, match="not indexed"):
        c.attributes.lookup("account_id", "A")


def test_set_backfill_and_look_up(client):
    c, tracking = client
    assert c.attributes.set_indexed_keys(["n", "account_id"]) == ["account_id", "n"]
    dry = c.attributes.backfill_index(dry_run=True)
    assert (
        dry.dry_run
        and dry.written == 6
        and al.existing_lookup_keys(tracking, "doc0.pdf") == []
    )
    done = c.attributes.backfill_index()
    assert (done.documents, done.written, done.deleted) == (3, 6, 0)

    page = c.attributes.lookup("account_id", "A")
    assert isinstance(page, AttributeLookupResult)
    assert sorted(d.document_id for d in page.documents) == ["doc0.pdf", "doc1.pdf"]
    assert page.documents[0].attributes["account_id"] == "A"
    assert page.documents[0].status == "COMPLETED"
    # Typed values: 1 the number is not "1" the string.
    assert [d.document_id for d in c.attributes.lookup("n", 1).documents] == [
        "doc1.pdf"
    ]
    assert c.attributes.lookup("n", "1").documents == []


def test_lookup_pages_with_the_returned_token(client):
    c, _ = client
    c.attributes.set_indexed_keys(["account_id"])
    c.attributes.backfill_index()
    seen, token = [], None
    while True:
        page = c.attributes.lookup("account_id", "A", limit=1, next_token=token)
        seen += [d.document_id for d in page.documents]
        token = page.next_token
        if not token:
            break
    assert sorted(seen) == ["doc0.pdf", "doc1.pdf"]


def test_invalid_keys_are_refused_with_the_sdk_exception(client):
    c, _ = client
    with pytest.raises(IDPValidationError):
        c.attributes.set_indexed_keys(["Not A Key"])
    c.attributes.set_indexed_keys(["account_id"])
    with pytest.raises(IDPValidationError):
        c.attributes.lookup("account_id", {"nested": 1})
