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
from itertools import zip_longest

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws
from moto.dynamodb.models import dynamo_type

from idp_common.dynamodb import service as service_module
from idp_common.dynamodb.client import DynamoDBClient, DynamoDBError
from idp_common.dynamodb.service import (
    DocumentDynamoDBService,
    set_section_alerts,
    set_section_missing_required_fields,
)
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
        # The item an update leaves is in its own response when it asked for
        # ALL_NEW, as the service's writes do; reading it again cost a copy of an
        # item near the ceiling on every write.
        if kwargs.get("ReturnValues") == "ALL_NEW":
            after = response["Attributes"]
        else:
            after = self._table.get_item(Key=kwargs["Key"], ConsistentRead=True)["Item"]
        if _item_size(after) > self.limit:
            # A refused update leaves the item as it was, and an update that would
            # have created the item leaves no item at all.
            if "Item" in before:
                self._table.put_item(Item=before["Item"])
            else:
                self._table.delete_item(Key=kwargs["Key"])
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


def test_an_all_new_response_is_the_item_a_read_returns(service, table):
    """The premise of ``_SizeLimitedTable`` sizing an ALL_NEW update from its
    response: moto returns the whole item, keys included, as a read does. Without
    the keys the size would be under-counted by more than the margins here."""
    document, _extracted = _classified(service)
    response = table.update_item(
        Key=ITEM_KEY,
        UpdateExpression="SET ObjectStatus = :s",
        ExpressionAttributeValues={":s": "RUNNING"},
        ReturnValues="ALL_NEW",
    )
    read = table.get_item(Key=ITEM_KEY, ConsistentRead=True)["Item"]
    assert response["Attributes"] == read
    assert _item_size(response["Attributes"]) == _item_size(read)


@pytest.mark.parametrize("return_values", ["ALL_NEW", "NONE"])
def test_a_refused_first_write_leaves_no_item(limited, table, return_values):
    """An update that would create the item over the ceiling is refused the way
    DynamoDB refuses it, and leaves no item, as there was none to restore."""
    with pytest.raises(ClientError) as refused:
        limited.update_item(
            Key=ITEM_KEY,
            UpdateExpression="SET Payload = :p",
            ExpressionAttributeValues={":p": "x" * (ITEM_LIMIT + 1)},
            ReturnValues=return_values,
        )
    assert refused.value.response["Error"]["Code"] == "ValidationException"
    assert refused.value.response["Error"]["Message"] == SIZE_REFUSAL
    assert "Item" not in table.get_item(Key=ITEM_KEY, ConsistentRead=True)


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


# Section writes are held to the document-wide budgets.
#
# The per-section caps (50 confidence alerts, 50 missing required fields) alone
# let a long document's sections hold many times the document-wide budgets
# between them and fill the item. Measured with the real writers against this
# module's size-limited table: with 50 alerts and 50 missing required fields per
# section, named like ``Transactions[i].Amount``, the 45th section write of a
# 1,500-page, 300-section document was refused. A section that carries either
# list is now given what the budgets leave after the other stored sections, with
# its true counts in the ``...Total`` fields: before the write, from a read of
# ``Sections``, and again from the consistent read made when DynamoDB refuses
# the write for the item's size (which covers a sibling write landing between
# the two), before any room is made in the page list.

ALERT_BUDGET = service_module._MAX_STORED_ALERTS_PER_DOCUMENT
MISSING_BUDGET = service_module._MAX_STORED_MISSING_REQUIRED_PER_DOCUMENT
PER_SECTION = service_module._MAX_STORED_ALERTS_PER_SECTION


def _alerts(count, first_confidence=0.5):
    # Distinct confidences, so the worst-first choice of a subset is visible.
    return [
        {
            "attribute_name": f"Transactions[{i}].Amount",
            "confidence": round(first_confidence + i / 1000, 3),
            "confidence_threshold": 0.9,
        }
        for i in range(count)
    ]


def _missing(count):
    return [
        {
            "attribute_name": f"Transactions[{i}].Date",
            "confidence": 0.0,
            "confidence_threshold": 0.9,
        }
        for i in range(count)
    ]


def _seed(table, document, extracted, alerts, missing, free_bytes, last=None):
    """Store sections 0..n-1 as the per-section writer leaves them, with
    ``alerts[i]``/``missing[i]`` entries, and pad the item to ``free_bytes``
    under the ceiling. The stored maps are built with the module's own
    serializers, written straight to the table. ``last``, when given, is the
    (alerts, missing) the final slot already holds."""
    item = _raw(table)
    stored = list(item["Sections"])
    counts = list(zip_longest(alerts, missing, fillvalue=0))
    if last is not None:
        counts += [(0, 0)] * (len(stored) - 1 - len(counts)) + [last]
    for index, (n_alerts, n_missing) in enumerate(counts):
        model = document.sections[index]
        data = dict(stored[index])
        data["OutputJSONUri"] = extracted[data["Id"]]
        section = Section(
            section_id=model.section_id,
            classification=model.classification,
            page_ids=model.page_ids,
            confidence_threshold_alerts=_alerts(n_alerts),
            missing_required_fields=_missing(n_missing),
        )
        set_section_alerts(data, section)
        set_section_missing_required_fields(data, section)
        stored[index] = data
    pad = ITEM_LIMIT - free_bytes - _item_size({**item, "Sections": stored})
    assert pad > 0, "the premise: the item has room before it is padded"
    stored[0]["OutputJSONUri"] += "x" * pad
    table.update_item(
        Key=ITEM_KEY,
        UpdateExpression="SET Sections = :s",
        ExpressionAttributeValues={":s": stored},
    )
    item = _raw(table)
    assert ITEM_LIMIT - free_bytes - 8 <= _item_size(item) <= ITEM_LIMIT - free_bytes
    return item


def _last_section(document, extracted, n_alerts=PER_SECTION, n_missing=PER_SECTION):
    last = document.sections[-1]
    last.extraction_result_uri = extracted[last.section_id]
    last.confidence_threshold_alerts = _alerts(n_alerts, first_confidence=0.3)
    last.missing_required_fields = _missing(n_missing)
    return last


def _page_list(item):
    return item[PAGES_COMPRESSED_ATTRIBUTE]


def _before_the_siblings(real):
    """A ``_read_stored_sections`` that returns the stored sections without
    their lists: a read made before the sibling writes that filled the item."""

    def read(key):
        return [
            {
                k: v
                for k, v in entry.items()
                if k
                not in (
                    "ConfidenceThresholdAlerts",
                    "ConfidenceThresholdAlertsTotal",
                    "MissingRequiredFields",
                    "MissingRequiredFieldsTotal",
                )
            }
            for entry in real(key)
        ]

    return read


class TestASectionWriteIsHeldToTheDocumentBudgets:
    def test_is_given_what_the_budgets_leave(self, service, table, limited):
        # The other sections hold 980 of the 1,000 alerts and 290 of the 300
        # missing fields: the last section keeps its 20 lowest-confidence alerts
        # and its first 10 missing fields, with the true counts beside them, in
        # one write, on an item with room to spare.
        document, extracted = _classified(service)
        alerts = [PER_SECTION] * 19 + [30]
        missing = [PER_SECTION] * 5 + [40]
        assert sum(alerts) == ALERT_BUDGET - 20
        assert sum(missing) == MISSING_BUDGET - 10
        before = _seed(table, document, extracted, alerts, missing, free_bytes=50_000)
        last = _last_section(document, extracted)
        count = len(limited.updates)

        service.update_document_section(KEY, SECTIONS - 1, last)

        item = _raw(table)
        stored = item["Sections"][-1]
        assert stored["OutputJSONUri"] == extracted[last.section_id]
        assert [a["attributeName"] for a in stored["ConfidenceThresholdAlerts"]] == [
            f"Transactions[{i}].Amount" for i in range(20)
        ]
        assert stored["ConfidenceThresholdAlertsTotal"] == PER_SECTION
        assert [m["attributeName"] for m in stored["MissingRequiredFields"]] == [
            f"Transactions[{i}].Date" for i in range(10)
        ]
        assert stored["MissingRequiredFieldsTotal"] == PER_SECTION
        assert len(limited.updates) == count + 1
        assert _page_list(item) == _page_list(before)
        assert item["Sections"][:-1] == before["Sections"][:-1]

    def test_stores_none_when_the_budgets_are_spent_and_keeps_the_counts(
        self, service, table
    ):
        document, extracted = _classified(service)
        _seed(
            table,
            document,
            extracted,
            [PER_SECTION] * 25,
            [PER_SECTION] * 25,
            free_bytes=50_000,
        )
        last = _last_section(document, extracted)

        service.update_document_section(KEY, SECTIONS - 1, last)

        stored = _raw(table)["Sections"][-1]
        assert stored["OutputJSONUri"] == extracted[last.section_id]
        assert stored["ConfidenceThresholdAlerts"] == []
        assert stored["ConfidenceThresholdAlertsTotal"] == PER_SECTION
        assert stored["MissingRequiredFields"] == []
        assert stored["MissingRequiredFieldsTotal"] == PER_SECTION

        # Readers see the same shape a capped whole-document write leaves.
        section = service.get_document(KEY).sections[-1]
        assert section.confidence_threshold_alerts == []
        assert section.confidence_alert_total == PER_SECTION

    def test_is_held_when_placed_by_id(self, service, table, limited):
        document, extracted = _classified(service)
        _seed(
            table,
            document,
            extracted,
            [PER_SECTION] * 25,
            [PER_SECTION] * 25,
            free_bytes=50_000,
        )
        last = _last_section(document, extracted)
        count = len(limited.updates)

        service.update_document_section(KEY, None, last)

        stored = _raw(table)["Sections"][-1]
        assert stored["Id"] == last.section_id
        assert stored["ConfidenceThresholdAlerts"] == []
        assert stored["ConfidenceThresholdAlertsTotal"] == PER_SECTION
        assert len(limited.updates) == count + 1

    def test_does_not_count_the_slot_it_replaces(self, service, table):
        # The slot already holds this section's 50 alerts (extraction wrote it,
        # assessment writes it again) and the others hold 950: not counting the
        # slot, the section fits the budgets and nothing is cut.
        document, extracted = _classified(service)
        _seed(
            table,
            document,
            extracted,
            [PER_SECTION] * 19,
            [0] * 19,
            free_bytes=50_000,
            last=(PER_SECTION, 0),
        )
        last = _last_section(document, extracted)

        service.update_document_section(KEY, SECTIONS - 1, last)

        stored = _raw(table)["Sections"][-1]
        assert len(stored["ConfidenceThresholdAlerts"]) == PER_SECTION
        assert "ConfidenceThresholdAlertsTotal" not in stored
        assert len(stored["MissingRequiredFields"]) == PER_SECTION

    def test_a_section_with_only_missing_fields_is_held(self, service, table):
        # Extraction's shape: missing required fields and no alerts yet. The
        # missing-field budget is spent, so none is stored, only the count.
        document, extracted = _classified(service)
        _seed(
            table,
            document,
            extracted,
            [0] * 6,
            [PER_SECTION] * 6,
            free_bytes=50_000,
        )
        last = _last_section(document, extracted, n_alerts=0)

        service.update_document_section(KEY, SECTIONS - 1, last)

        stored = _raw(table)["Sections"][-1]
        assert stored["MissingRequiredFields"] == []
        assert stored["MissingRequiredFieldsTotal"] == PER_SECTION
        assert "ConfidenceThresholdAlerts" not in stored

    def test_a_section_without_lists_is_written_without_a_read(
        self, service, table, monkeypatch
    ):
        document, extracted = _classified(service)
        reads = []
        real_get = service.client.get_item
        monkeypatch.setattr(
            service.client,
            "get_item",
            lambda *a, **k: reads.append(a) or real_get(*a, **k),
        )
        last = _last_section(document, extracted, n_alerts=0, n_missing=0)

        service.update_document_section(KEY, SECTIONS - 1, last)

        assert reads == []
        assert (
            _raw(table)["Sections"][-1]["OutputJSONUri"] == (extracted[last.section_id])
        )

    def test_a_section_that_fits_is_written_whole(self, service, table, limited):
        document, extracted = _classified(service)
        last = _last_section(document, extracted)
        count = len(limited.updates)

        service.update_document_section(KEY, SECTIONS - 1, last)

        stored = _raw(table)["Sections"][-1]
        assert len(stored["ConfidenceThresholdAlerts"]) == PER_SECTION
        assert "ConfidenceThresholdAlertsTotal" not in stored
        assert len(limited.updates) == count + 1

    def test_a_long_document_s_sections_all_land(self, service, table):
        # The measured case, shortened: 48 sections written one by one, each at
        # both per-section caps. Unbounded, the 45th write was refused.
        document = _document(1500, 400, sections=48)
        service.create_document(
            Document(id=KEY, input_key=KEY, queued_time="2026-12-09T10:00:00Z")
        )
        service.update_document(document)
        for index, section in enumerate(document.sections):
            section.confidence_threshold_alerts = _alerts(PER_SECTION)
            section.missing_required_fields = _missing(PER_SECTION)
            service.update_document_section(KEY, index, section)

        item = _raw(table)
        assert all(s["OutputJSONUri"] for s in item["Sections"])
        assert (
            sum(len(s.get("ConfidenceThresholdAlerts") or []) for s in item["Sections"])
            == ALERT_BUDGET
        )
        assert (
            sum(len(s.get("MissingRequiredFields") or []) for s in item["Sections"])
            == MISSING_BUDGET
        )
        assert all(
            s.get("ConfidenceThresholdAlertsTotal") == PER_SECTION
            for s in item["Sections"][ALERT_BUDGET // PER_SECTION :]
        )
        _assert_every_page_kept(item, count=1500)


class TestARefusedSectionWrite:
    """The read before the write predates sibling writes that filled the item."""

    def test_is_held_from_the_consistent_read_without_touching_pages(
        self, service, table, monkeypatch
    ):
        document, extracted = _classified(service)
        alerts = [PER_SECTION] * 19 + [30]
        missing = [PER_SECTION] * 5 + [40]
        before = _seed(table, document, extracted, alerts, missing, free_bytes=4_000)
        monkeypatch.setattr(
            service,
            "_read_stored_sections",
            _before_the_siblings(service._read_stored_sections),
        )

        service.update_document_section(
            KEY, SECTIONS - 1, _last_section(document, extracted)
        )

        item = _raw(table)
        stored = item["Sections"][-1]
        assert len(stored["ConfidenceThresholdAlerts"]) == 20
        assert stored["ConfidenceThresholdAlertsTotal"] == PER_SECTION
        assert len(stored["MissingRequiredFields"]) == 10
        # The cut made the room: the page list is exactly as it was.
        assert _page_list(item) == _page_list(before)
        assert _item_size(item) <= ITEM_LIMIT

    def test_the_premise_the_whole_section_does_not_fit_there(
        self, service, table, monkeypatch
    ):
        # Without the budget the same write is refused and room is made in the
        # page list instead.
        document, extracted = _classified(service)
        alerts = [PER_SECTION] * 19 + [30]
        missing = [PER_SECTION] * 5 + [40]
        before = _seed(table, document, extracted, alerts, missing, free_bytes=4_000)
        monkeypatch.setattr(
            service_module.DocumentDynamoDBService,
            "_section_held_to_budget",
            staticmethod(lambda *args: None),
        )

        service.update_document_section(
            KEY, SECTIONS - 1, _last_section(document, extracted)
        )

        item = _raw(table)
        assert len(item["Sections"][-1]["ConfidenceThresholdAlerts"]) == PER_SECTION
        assert _page_list(item) != _page_list(before)

    def test_is_held_when_placed_by_id(self, service, table, monkeypatch):
        document, extracted = _classified(service)
        before = _seed(
            table,
            document,
            extracted,
            [PER_SECTION] * 25,
            [PER_SECTION] * 25,
            free_bytes=400,
        )
        monkeypatch.setattr(
            service,
            "_read_stored_sections",
            _before_the_siblings(service._read_stored_sections),
        )
        last = _last_section(document, extracted)

        service.update_document_section(KEY, None, last)

        item = _raw(table)
        stored = item["Sections"][-1]
        assert stored["Id"] == last.section_id
        assert stored["ConfidenceThresholdAlerts"] == []
        assert stored["ConfidenceThresholdAlertsTotal"] == PER_SECTION
        assert _page_list(item) == _page_list(before)

    def test_held_and_still_too_large_then_makes_room_in_the_page_list(
        self, service, table, monkeypatch
    ):
        # Twenty free bytes: even the section with no alerts does not fit, so
        # the page list is stored smaller and the HELD section is written.
        document, extracted = _classified(service)
        before = _seed(
            table,
            document,
            extracted,
            [PER_SECTION] * 25,
            [PER_SECTION] * 25,
            free_bytes=20,
        )
        monkeypatch.setattr(
            service,
            "_read_stored_sections",
            _before_the_siblings(service._read_stored_sections),
        )
        last = _last_section(document, extracted)

        service.update_document_section(KEY, SECTIONS - 1, last)

        item = _raw(table)
        stored = item["Sections"][-1]
        assert stored["OutputJSONUri"] == extracted[last.section_id]
        assert stored["ConfidenceThresholdAlerts"] == []
        assert stored["ConfidenceThresholdAlertsTotal"] == PER_SECTION
        assert len(_page_list(item)) < len(_page_list(before))
        _assert_every_page_kept(item)
        assert _item_size(item) <= ITEM_LIMIT
