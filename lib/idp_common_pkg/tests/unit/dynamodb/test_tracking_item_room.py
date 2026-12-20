# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A write the tracking item has no room for is made by storing the page list smaller.

Classification's whole-document write sizes the page list against what that write
holds, and the per-section writes after it grow ``Sections`` without re-sizing
it, so a long document's item can reach DynamoDB's 409,600-byte ceiling with no
single write too large. Every later write was then refused: the remaining section
writes, and the workflow tracker's final status write, which left a failed
document reading RUNNING (GitHub #2499).

These run the service's own writers against moto, with moto's own size check
replaced by one written to DynamoDB's published accounting
(``test_page_list_storage._item_size``, independent of the code under test) and
applied to the item an update leaves. Moto's check is not used because it adds
a replaced attribute's new size to the whole old item, so it refuses any rewrite
of a large attribute on a large item, which DynamoDB does not, and it uses its
own ceiling of 405,000 bytes.
"""

from datetime import datetime, timezone

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws
from moto.dynamodb.models import dynamo_type

from idp_common.dynamodb import service as service_module
from idp_common.dynamodb.client import DynamoDBClient, DynamoDBError
from idp_common.dynamodb.service import DocumentDynamoDBService
from idp_common.models import Document, Page, Section, Status
from idp_common.stored_pages import (
    PAGES_ATTRIBUTE,
    PAGES_COMPRESSED_ATTRIBUTE,
    compress_pages,
    stored_pages,
)

from .test_page_list_storage import (
    ITEM_LIMIT,
    KEY,
    REGION,
    TABLE,
    _document,
    _item_size,
)

pytestmark = pytest.mark.unit

ITEM_KEY = {"PK": f"doc#{KEY}", "SK": "none"}
SIZE_REFUSAL = "Item size to update has exceeded the maximum allowed size"


class _SizeLimitedTable:
    """A moto table that refuses, as DynamoDB does, an update leaving the item
    over the ceiling, and records every update it is asked for."""

    def __init__(self, table, limit=ITEM_LIMIT):
        self._table = table
        self.limit = limit
        self.updates = []

    def __getattr__(self, name):
        return getattr(self._table, name)

    def update_item(self, **kwargs):
        self.updates.append(kwargs["UpdateExpression"])
        before = self._table.get_item(Key=kwargs["Key"], ConsistentRead=True)
        response = self._table.update_item(**kwargs)
        after = self._table.get_item(Key=kwargs["Key"], ConsistentRead=True)["Item"]
        if _item_size(after) > self.limit:
            self._table.put_item(Item=before["Item"])
            raise ClientError(
                {"Error": {"Code": "ValidationException", "Message": SIZE_REFUSAL}},
                "UpdateItem",
            )
        return response


@pytest.fixture
def table(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.setattr(dynamo_type.LimitedSizeDict, "__setitem__", dict.__setitem__)
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name=REGION)
        resource.create_table(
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
        yield resource.Table(TABLE)


@pytest.fixture
def limited(table):
    return _SizeLimitedTable(table)


@pytest.fixture
def service(limited):
    client = DynamoDBClient(table_name=TABLE, region=REGION)
    client.table = limited
    return DocumentDynamoDBService(dynamodb_client=client)


PAGES, REASON_BYTES, SECTIONS = 1508, 400, 40


def _classified(service, pages=PAGES, reason_bytes=REASON_BYTES):
    """A long document as classification writes it: sections not yet extracted."""
    document = _document(pages, reason_bytes, sections=SECTIONS)
    extracted = {s.section_id: s.extraction_result_uri for s in document.sections}
    for section in document.sections:
        section.extraction_result_uri = None
    service.create_document(
        Document(id=KEY, input_key=KEY, queued_time="2026-12-09T10:00:00Z")
    )
    service.update_document(document)
    return document, extracted


def _grow_sections_to(
    table, document, extracted, free_bytes, *, but_last=True, ceiling=ITEM_LIMIT
):
    """Store every section as extraction leaves it, except the last when
    ``but_last``, each section's result link padded so the item is left
    ``free_bytes`` under the ceiling. Written straight to the table: the shape
    the per-section writes leave, without one write per section."""
    item = table.get_item(Key=ITEM_KEY, ConsistentRead=True)["Item"]
    sections = list(item["Sections"])
    grown = sections[:-1] if but_last else sections
    for stored in grown:
        stored["OutputJSONUri"] = extracted[stored["Id"]]
    pad = ceiling - free_bytes - _item_size({**item, "Sections": sections})
    assert pad > 0, "the premise: the item has room before the sections grow"
    grown[0]["OutputJSONUri"] += "x" * pad
    table.update_item(
        Key=ITEM_KEY,
        UpdateExpression="SET Sections = :s",
        ExpressionAttributeValues={":s": sections},
    )
    item = table.get_item(Key=ITEM_KEY, ConsistentRead=True)["Item"]
    assert ceiling - free_bytes - 8 <= _item_size(item) <= ceiling - free_bytes
    return item


def _bare_page_document():
    """One page carrying nothing but its id: its list compresses to more bytes."""
    document = Document(id=KEY, input_key=KEY, status=Status.CLASSIFYING)
    document.pages["1"] = Page(page_id="1")
    return document


def _raw(table):
    return table.get_item(Key=ITEM_KEY, ConsistentRead=True)["Item"]


def _assert_every_page_kept(item, count=PAGES):
    pages = stored_pages(item)
    assert [int(p["Id"]) for p in pages] == list(range(1, count + 1))
    assert all(p["Class"] for p in pages)


class TestTheLastSectionWrite:
    def test_lands_on_an_item_the_earlier_sections_filled(self, service, table):
        document, extracted = _classified(service)
        _grow_sections_to(table, document, extracted, free_bytes=20)
        last = document.sections[-1]
        last.extraction_result_uri = extracted[last.section_id]

        service.update_document_section(KEY, SECTIONS - 1, last)

        item = _raw(table)
        assert item["Sections"][-1]["OutputJSONUri"] == extracted[last.section_id]
        assert _item_size(item) <= ITEM_LIMIT
        _assert_every_page_kept(item)

    def test_lands_when_placed_by_id(self, service, table):
        document, extracted = _classified(service)
        _grow_sections_to(table, document, extracted, free_bytes=20)
        last = document.sections[-1]
        last.extraction_result_uri = extracted[last.section_id]

        service.update_document_section(KEY, None, last)

        item = _raw(table)
        assert item["Sections"][-1]["OutputJSONUri"] == extracted[last.section_id]
        _assert_every_page_kept(item)

    def test_lands_when_the_page_list_is_stored_inline(self, service, table):
        document, extracted = _classified(service, pages=250, reason_bytes=150)
        assert PAGES_ATTRIBUTE in _raw(table), "the premise: the list is inline"
        _grow_sections_to(table, document, extracted, free_bytes=20)
        last = document.sections[-1]
        last.extraction_result_uri = extracted[last.section_id]

        service.update_document_section(KEY, SECTIONS - 1, last)

        item = _raw(table)
        assert item["Sections"][-1]["OutputJSONUri"] == extracted[last.section_id]
        assert PAGES_ATTRIBUTE not in item
        _assert_every_page_kept(item, count=250)

    def test_leaves_room_for_the_writes_after_it(self, service, table, limited):
        document, extracted = _classified(service)
        _grow_sections_to(table, document, extracted, free_bytes=20)
        last = document.sections[-1]
        last.extraction_result_uri = extracted[last.section_id]
        service.update_document_section(KEY, SECTIONS - 1, last)
        # The reserve is left as well as the refused write's own bytes, so the
        # next write does not have to make room again.
        assert ITEM_LIMIT - _item_size(_raw(table)) >= 40_000


class TestTheTrackersFailedRunWrite:
    """The workflow tracker writes a failed run as status and completion time."""

    def _failed(self):
        return Document(
            id=KEY,
            input_key=KEY,
            status=Status.FAILED,
            completion_time=datetime.now(timezone.utc).isoformat(),
        )

    def test_lands_on_an_item_at_the_ceiling(self, service, table):
        document, extracted = _classified(service)
        _grow_sections_to(table, document, extracted, free_bytes=10, but_last=False)

        service.update_document(self._failed())

        item = _raw(table)
        assert item["ObjectStatus"] == "FAILED"
        assert item["WorkflowStatus"] == "FAILED"
        assert item["CompletionTime"]
        assert _item_size(item) <= ITEM_LIMIT
        _assert_every_page_kept(item)

    def test_lands_when_dynamodb_counts_more_than_this_module(
        self, service, table, limited
    ):
        # DynamoDB's refusal is the authority. Here it refuses an item this
        # module's measure says has room, even with the reserve, so the list is
        # stored in half its size rather than in the form it already has.
        limited.limit = 360_000
        document, extracted = _classified(service)
        _grow_sections_to(
            table, document, extracted, free_bytes=10, but_last=False, ceiling=360_000
        )
        before = _item_size(
            {PAGES_COMPRESSED_ATTRIBUTE: _raw(table)[PAGES_COMPRESSED_ATTRIBUTE]}
        )

        service.update_document(self._failed())

        item = _raw(table)
        assert item["ObjectStatus"] == "FAILED"
        assert (
            _item_size({PAGES_COMPRESSED_ATTRIBUTE: item[PAGES_COMPRESSED_ATTRIBUTE]})
            <= before // 2
        )
        _assert_every_page_kept(item)

    def test_the_premise_it_is_refused_without_making_room(self, table):
        # The item at the ceiling refuses the same write when it is made as is.
        client = DynamoDBClient(table_name=TABLE, region=REGION)
        client.table = _SizeLimitedTable(table)
        plain = DocumentDynamoDBService(dynamodb_client=client)
        document, extracted = _classified(plain)
        _grow_sections_to(table, document, extracted, free_bytes=10, but_last=False)
        expression, names, values = plain._document_to_update_expressions(
            self._failed()
        )
        with pytest.raises(DynamoDBError) as refused:
            client.update_item(
                key=ITEM_KEY,
                update_expression=expression,
                expression_attribute_names=names,
                expression_attribute_values=values,
            )
        assert SIZE_REFUSAL in str(refused.value)

    def test_is_refused_when_there_is_no_page_list_to_shrink(self, service, table):
        document, extracted = _classified(service)
        item = _grow_sections_to(
            table, document, extracted, free_bytes=10, but_last=False
        )
        # Fill the item with sections alone: no page list, nothing to store smaller.
        sections = item["Sections"]
        sections[0]["OutputJSONUri"] += "x" * _item_size(
            {
                k: item[k]
                for k in (PAGES_ATTRIBUTE, PAGES_COMPRESSED_ATTRIBUTE)
                if k in item
            }
        )
        table.update_item(
            Key=ITEM_KEY,
            UpdateExpression="SET Sections = :s REMOVE Pages, PagesCompressed",
            ExpressionAttributeValues={":s": sections},
        )
        before = _raw(table)
        assert ITEM_LIMIT - 20 <= _item_size(before) <= ITEM_LIMIT

        with pytest.raises(DynamoDBError) as refused:
            service.update_document(self._failed())
        assert SIZE_REFUSAL in str(refused.value)
        assert _raw(table) == before


class TestTheStatusWrite:
    def test_lands_on_an_item_at_the_ceiling(self, service, table):
        # The tracker's last resort when a completion write cannot fit.
        document, extracted = _classified(service)
        _grow_sections_to(table, document, extracted, free_bytes=10, but_last=False)

        service.update_document_status(
            KEY,
            Status.COMPLETED,
            extra_attributes={"CompletionTime": "2026-12-09T10:05:00+00:00"},
        )

        item = _raw(table)
        assert item["ObjectStatus"] == "COMPLETED"
        assert item["CompletionTime"] == "2026-12-09T10:05:00+00:00"
        _assert_every_page_kept(item)


class TestAWholeDocumentWrite:
    def test_carrying_pages_lands_beside_sections_it_does_not_write(
        self, service, table
    ):
        # A whole-document write with no sections sizes the page list against
        # itself and the reserve; the stored Sections take more than the reserve.
        document, extracted = _classified(service)
        _grow_sections_to(table, document, extracted, free_bytes=10, but_last=False)
        stored_before = _raw(table)
        assert _item_size({"Sections": stored_before["Sections"]}) > 40_000

        update = _document(PAGES, REASON_BYTES, sections=SECTIONS)
        update.sections = []
        update.status = Status.EXTRACTING
        update.start_time = "2026-12-09T10:01:00Z"
        service.update_document(update)

        item = _raw(table)
        assert item["ObjectStatus"] == "EXTRACTING"
        assert item["Sections"] == stored_before["Sections"]
        assert _item_size(item) <= ITEM_LIMIT
        _assert_every_page_kept(item)


class TestTheRefitWrite:
    def test_the_list_is_sized_to_leave_the_write_and_the_reserve(
        self, service, table, monkeypatch
    ):
        # The reason caps are coarse, so the stored size alone cannot show what
        # the list was sized to: the budget it is packed to is read instead,
        # against literals, so changing the reserve is a failure here.
        document, extracted = _classified(service)
        item = _grow_sections_to(
            table, document, extracted, free_bytes=10, but_last=False
        )
        budgets = []
        real = service_module.pack_pages

        def spy(pages, **kwargs):
            budgets.append(kwargs["budget"])
            return real(pages, **kwargs)

        monkeypatch.setattr(service_module, "pack_pages", spy)
        service._refit_stored_pages(ITEM_KEY, item, pending_bytes=1_234)
        rest = {k: v for k, v in item.items() if k != PAGES_COMPRESSED_ATTRIBUTE}
        assert budgets == [ITEM_LIMIT - _item_size(rest) - 1_234 - 40_000]

    def test_a_list_replaced_since_the_read_is_not_overwritten(self, service, table):
        _classified(service)
        stale = _raw(table)
        newer = [{"Id": 1, "Class": "W2"}]
        table.update_item(
            Key=ITEM_KEY,
            UpdateExpression="SET PagesCompressed = :p",
            ExpressionAttributeValues={":p": compress_pages(newer)},
        )

        made = service._refit_stored_pages(ITEM_KEY, stale, pending_bytes=1_000)

        # True: the item changed, so the refused write is worth making again.
        assert made is True
        assert [int(p["Id"]) for p in stored_pages(_raw(table))] == [1]

    def test_an_item_without_pages_makes_no_room(self, service, table):
        service.create_document(
            Document(id=KEY, input_key=KEY, queued_time="2026-12-09T10:00:00Z")
        )
        assert (
            service._refit_stored_pages(ITEM_KEY, _raw(table), pending_bytes=1_000)
            is False
        )

    def test_a_list_with_no_smaller_form_is_left_alone(self, service, table, limited):
        # One bare page inline: compressing it only makes it larger, so nothing
        # is written and the caller raises the refusal.
        service.create_document(
            Document(id=KEY, input_key=KEY, queued_time="2026-12-09T10:00:00Z")
        )
        service.update_document(_bare_page_document())
        before = _raw(table)
        assert PAGES_ATTRIBUTE in before
        count = len(limited.updates)
        made = service._refit_stored_pages(ITEM_KEY, before, pending_bytes=500_000)
        assert made is False
        assert len(limited.updates) == count
        assert _raw(table) == before

    def test_a_page_write_that_cannot_shrink_is_not_made_again(
        self, service, table, limited
    ):
        # The item is full of sections the write does not set, and the page list
        # it carries is already as small as it goes: the refusal is raised after
        # one attempt rather than a second identical one.
        document = _bare_page_document()
        document.sections = [
            Section(section_id="1", classification="W2", page_ids=["1"])
        ]
        service.create_document(
            Document(id=KEY, input_key=KEY, queued_time="2026-12-09T10:00:00Z")
        )
        service.update_document(document)
        item = _raw(table)
        assert PAGES_ATTRIBUTE in item
        sections = item["Sections"]
        sections[0]["OutputJSONUri"] += "x" * (ITEM_LIMIT - 10 - _item_size(item))
        table.update_item(
            Key=ITEM_KEY,
            UpdateExpression="SET Sections = :s",
            ExpressionAttributeValues={":s": sections},
        )
        update = _bare_page_document()
        update.start_time = "2026-12-09T10:01:00Z"
        count = len(limited.updates)
        with pytest.raises(DynamoDBError) as refused:
            service.update_document(update)
        assert SIZE_REFUSAL in str(refused.value)
        assert len(limited.updates) == count + 1

    def test_a_section_write_refused_for_another_reason_is_not_retried(
        self, service, table, limited, monkeypatch
    ):
        document, extracted = _classified(service)
        reads = []
        real_get = service.client.get_item
        monkeypatch.setattr(
            service.client,
            "get_item",
            lambda *a, **k: reads.append(a) or real_get(*a, **k),
        )
        real_update = limited.update_item

        def throttled(**kwargs):
            limited.updates.append(kwargs["UpdateExpression"])
            raise ClientError(
                {
                    "Error": {
                        "Code": "ProvisionedThroughputExceededException",
                        "Message": "Rate exceeded",
                    }
                },
                "UpdateItem",
            )

        monkeypatch.setattr(limited, "update_item", throttled)
        count = len(limited.updates)
        with pytest.raises(DynamoDBError) as refused:
            service.update_document_section(KEY, 0, document.sections[0])
        assert refused.value.error_code == "ProvisionedThroughputExceededException"
        assert len(limited.updates) == count + 1
        assert reads == []
        assert real_update

    def test_another_error_is_not_retried(self, service, limited):
        _classified(service)
        count = len(limited.updates)
        with pytest.raises(DynamoDBError) as refused:
            service.update_document(
                Document(id=KEY, input_key=KEY, status=Status.FAILED),
                expected_status=Status.COMPLETED,
            )
        assert refused.value.error_code == "ConditionalCheckFailedException"
        assert len(limited.updates) == count + 1
