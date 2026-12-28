# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A long review history fits its tracking item, and every reader gets it.

Every finished section review, Skip All Reviews and superseded review appends an
entry to ``HITLReviewHistory``, and nothing removed one, so a document with many
sections reviewed many times pushed its item past DynamoDB's 409,600-byte limit:
the append raised and the reviewer's change was lost, the failure #2439 fixed for
the page list. The history is now folded into a compressed attribute when it
outgrows its budget, and its oldest entries are elided behind one marker entry
when even that does not fit (``idp_common.stored_pages``).

The table is a real ``moto`` table and the writers are the real ones, because
what is under test is what ``list_append``, a conditional fold and a refused
write leave in the item. ⚠️ ``moto`` is a reimplementation, not DynamoDB: its
item limit is 405,000 bytes and it counts a rewritten attribute's new size
before subtracting the old one, so it refuses some writes DynamoDB would accept.
Nothing here has run against a DynamoDB endpoint. Sizes are measured with
DynamoDB's published size rules, written here rather than taken from the code
under test.
"""

import ast
import hashlib
import importlib.util
import json
import random
import re
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from idp_common import stored_pages
from idp_common.document_history import legacy
from idp_common.document_history.carry import carry_before_row_replaced
from idp_common.document_history.events import EVENT_LABELS, LEGACY_EVENTS
from idp_common.dynamodb.client import DynamoDBClient
from idp_common.dynamodb.service import DocumentDynamoDBService
from idp_common.models import Document, Page, Section, Status
from idp_common.review_queues import legacy_skip, review_skip
from idp_common.stored_pages import (
    REVIEW_HISTORY_ATTRIBUTE,
    REVIEW_HISTORY_COMPRESSED_ATTRIBUTE,
    REVIEW_HISTORY_ELIDED_ACTION,
    REVIEW_HISTORY_MAX_BYTES,
    REVIEW_HISTORY_STORED_ATTRIBUTES,
    UNWRITTEN_ATTRIBUTES_RESERVE,
)

pytestmark = pytest.mark.unit

TABLE = "tracking"
REGION = "us-east-1"
BUCKET = "s3://idp-stack-outputbucket-1a2b3c4d5e6f"
KEY = "loan-files/2026/full-loan-file-000123.pdf"
ROW = {"PK": f"doc#{KEY}", "SK": "none"}
ITEM_LIMIT = 409_600
USER = "3f2a9c1e-1111-4222-8333-944455556666"
EMAIL = "reviewer.name@example.com"


def _ddb_size(value):
    """DynamoDB's published size rules, independent of the code under test."""
    if value is None or isinstance(value, bool):
        return 1
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    if isinstance(value, (int, float, Decimal)):
        digits = str(abs(Decimal(str(value))).normalize()).replace(".", "")
        return (max(len(digits.lstrip("0")), 1) + 1) // 2 + 1
    if isinstance(value, dict):
        return (
            3
            + len(value)
            + sum(len(k.encode("utf-8")) + _ddb_size(v) for k, v in value.items())
        )
    if isinstance(value, (list, tuple, set)):
        return 3 + len(value) + sum(_ddb_size(v) for v in value)
    raise TypeError(type(value))


def _item_size(item):
    return sum(len(k.encode("utf-8")) + _ddb_size(v) for k, v in item.items())


def _section_review(n, key=KEY):
    """A finished section's record, in the shape ``complete_section_review`` writes."""
    record = {
        "sectionId": str(n % 1000 + 1),
        "reviewedBy": USER,
        "reviewedByEmail": EMAIL,
        "reviewedAt": f"2026-12-01T{n // 3600 % 24:02d}:{n // 60 % 60:02d}:"
        f"{n % 60:02d}.{n:06d}+00:00",
    }
    record["historyId"] = hashlib.sha256(
        json.dumps([key, record], sort_keys=True).encode("utf-8")
    ).hexdigest()[:32]
    return record


def _legacy_review(n):
    """A record from before history ids existed: the document history has no copy."""
    record = _section_review(n)
    del record["historyId"]
    return record


#: The words a classification reason is drawn from, seeded, so the reasons
#: compress about as well as a model's prose does rather than as a repeated
#: string would.
_WORDS = (
    "the page shows an account summary table with balances deposits withdrawals "
    "statement period header footer bank logo customer name address transaction "
    "list continues from previous page running total date description amount"
).split()


def _document(pages, sections):
    """A document as processing leaves it, with ``sections`` sections."""
    rng = random.Random(2470)
    document = Document(id=KEY, input_key=KEY, status=Status.COMPLETED, num_pages=pages)
    for i in range(1, pages + 1):
        page = Page(
            page_id=str(i),
            image_uri=f"{BUCKET}/{KEY}/pages/{i}/image.jpg",
            raw_text_uri=f"{BUCKET}/{KEY}/pages/{i}/rawText.json",
            parsed_text_uri=f"{BUCKET}/{KEY}/pages/{i}/result.json",
            text_confidence_uri=f"{BUCKET}/{KEY}/pages/{i}/textConfidence.json",
            classification="Bank-Statement",
            confidence=0.93,
        )
        # About 300 bytes, as the measurement used.
        page.classification_reason = " ".join(rng.choice(_WORDS) for _ in range(60))[
            :300
        ]
        page.document_boundary = "start" if i == 1 else "continue"
        document.pages[str(i)] = page
    per = -(-pages // sections)
    ids = [str(i) for i in range(1, pages + 1)]
    document.sections = [
        Section(
            section_id=str(n + 1),
            classification="Bank-Statement",
            confidence=0.91,
            page_ids=ids[n * per : (n + 1) * per],
            extraction_result_uri=f"{BUCKET}/{KEY}/sections/{n + 1}/result.json",
        )
        for n in range(sections)
    ]
    return document


@pytest.fixture
def table(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("AWS_REGION", REGION)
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
def service(table):
    return DocumentDynamoDBService(
        dynamodb_client=DynamoDBClient(table_name=TABLE, region=REGION)
    )


def _raw(table):
    return table.get_item(Key=ROW, ConsistentRead=True)["Item"]


class _AtomicTable:
    """moto's table, with DynamoDB's atomicity restored for a refused update.

    Measured on moto 5.1.8: an update refused for the item's size keeps the SET
    actions it applied before the check, where DynamoDB changes nothing. Without
    this the retry after a fold would be judged against an item the refused
    write had already half changed. It restores the item as it was before the
    refused update, and leaves moto's own size check deciding the refusal.
    """

    def __init__(self, table):
        self._table = table

    def __getattr__(self, name):
        return getattr(self._table, name)

    def update_item(self, **kwargs):
        before = self._table.get_item(Key=kwargs["Key"], ConsistentRead=True).get(
            "Item"
        )
        try:
            return self._table.update_item(**kwargs)
        except ClientError as e:
            if "maximum allowed size" in str(e) and before is not None:
                self._table.put_item(Item=before)
            raise


def _write(service, document):
    service.create_document(
        Document(id=KEY, input_key=KEY, queued_time="2026-12-09T10:00:00Z")
    )
    service.update_document(document)


def _assert_tail(history, entries):
    """``history`` is ``entries`` with its oldest elided behind one marker."""
    marker, kept = history[0], history[1:]
    assert marker["action"] == REVIEW_HISTORY_ELIDED_ACTION
    assert kept == entries[len(entries) - len(kept) :]
    assert int(marker["elidedEntries"]) + len(kept) == len(entries)
    assert marker["elidedFrom"] == entries[0]["reviewedAt"]
    assert marker["elidedThrough"] == entries[-len(kept) - 1]["reviewedAt"]


# A 2,000-page document split into 1,000 sections: the measured case where the
# rest of the item leaves the history the least room (about 48 KB).
LARGE = (2000, 1000)


class TestAppendsKeepFitting:
    """The service's ``append_review_history``, on a document as processing left it."""

    def test_the_premise_the_inline_history_overflows(self, service, table):
        _write(service, _document(*LARGE))
        rest = _item_size(_raw(table))
        entries = [_section_review(n) for n in range(300)]
        assert rest + _ddb_size(entries) + len(REVIEW_HISTORY_ATTRIBUTE) > ITEM_LIMIT

    def test_every_append_is_written_and_the_whole_history_reads_back(
        self, service, table
    ):
        _write(service, _document(*LARGE))
        entries = [_section_review(n) for n in range(300)]
        for start in range(0, len(entries), 50):
            service.append_review_history(KEY, entries[start : start + 50])

        raw = _raw(table)
        assert _item_size(raw) <= ITEM_LIMIT
        assert REVIEW_HISTORY_COMPRESSED_ATTRIBUTE in raw
        assert service.read_review_record(KEY)[REVIEW_HISTORY_ATTRIBUTE] == entries
        assert stored_pages.stored_review_history(raw) == entries, (
            "nothing should be elided at this length"
        )

    def test_the_history_stays_within_its_budget(self, service, table):
        _write(service, _document(*LARGE))
        for start in range(0, 300, 50):
            service.append_review_history(
                KEY, [_section_review(n) for n in range(start, start + 50)]
            )
        raw = _raw(table)
        history = {k: raw[k] for k in REVIEW_HISTORY_STORED_ATTRIBUTES if k in raw}
        assert _item_size(history) <= REVIEW_HISTORY_MAX_BYTES

    def test_a_short_history_is_written_exactly_as_before(self, service, table):
        _write(service, _document(20, 4))
        entries = [_section_review(n) for n in range(8)]
        service.append_review_history(KEY, entries)
        raw = _raw(table)
        assert raw[REVIEW_HISTORY_ATTRIBUTE] == entries
        assert REVIEW_HISTORY_COMPRESSED_ATTRIBUTE not in raw

    def test_a_long_history_is_elided_oldest_first_behind_a_marker(
        self, service, table, caplog
    ):
        _write(service, _document(20, 4))
        entries = [_section_review(n) for n in range(1000)]
        with caplog.at_level("WARNING", logger="idp_common.stored_pages"):
            for start in range(0, len(entries), 100):
                service.append_review_history(KEY, entries[start : start + 100])

        raw = _raw(table)
        assert _item_size(raw) <= ITEM_LIMIT
        history = service.read_review_record(KEY)[REVIEW_HISTORY_ATTRIBUTE]
        _assert_tail(history, entries)
        assert int(history[0]["elidedUnmirrored"]) == 0
        assert "Elided " in caplog.text


class TestAnAppendTheItemHasNoRoomFor:
    """An item already at the limit, as a writer from before this change left it."""

    @pytest.fixture
    def atomic(self, service, table):
        service.client.table = _AtomicTable(table)
        return service.client.table

    @pytest.fixture
    def full(self, service, table):
        _write(service, _document(*LARGE))
        item = _raw(table)
        entries = []
        while _item_size({**item, REVIEW_HISTORY_ATTRIBUTE: entries}) < 400_000:
            entries.append(_section_review(len(entries)))
        table.put_item(Item={**item, REVIEW_HISTORY_ATTRIBUTE: entries})
        return entries

    def test_the_premise_the_append_alone_is_refused(self, table, full):
        with pytest.raises(Exception, match="maximum allowed size"):
            table.update_item(
                Key=ROW,
                UpdateExpression="SET #h = list_append(#h, :e)",
                ExpressionAttributeNames={"#h": REVIEW_HISTORY_ATTRIBUTE},
                ExpressionAttributeValues={
                    ":e": [_section_review(n) for n in range(60_000, 60_060)]
                },
            )

    def test_the_service_folds_and_writes_the_entries(
        self, service, table, full, atomic
    ):
        new = [_section_review(n) for n in range(60_000, 60_060)]
        service.append_review_history(KEY, new)
        assert service.read_review_record(KEY)[REVIEW_HISTORY_ATTRIBUTE] == full + new
        assert _item_size(_raw(table)) <= ITEM_LIMIT

    def test_a_skip_all_is_written(self, table, full, atomic):
        row = _raw(table)
        table.put_item(Item={**row, "HITLStatus": "Review Pending"})
        document = MagicMock(sections=[], hitl_sections_completed=[])
        legacy_skip.skip_legacy_review(
            atomic,
            lambda _k: document,
            KEY,
            username="bob",
            user_email="bob@example.com",
            reason="low_value",
            require_offered=True,
        )
        history = stored_pages.stored_review_history(_raw(table))
        skip = history.pop()
        assert history == full
        assert skip["action"] == "skip_all"
        assert skip["reason"] == "low_value"
        assert _raw(table)["HITLStatus"] == "Review Skipped"

    def test_a_section_review_is_written(self, table, full, monkeypatch):
        mod = _load(
            "complete_section_review_full",
            "src/lambda/complete_section_review/index.py",
            monkeypatch,
            TRACKING_TABLE_NAME=TABLE,
        )
        document = MagicMock(
            sections=[MagicMock(section_id="1"), MagicMock(section_id="2")],
            hitl_sections_pending=["1", "2"],
            hitl_sections_completed=[],
        )
        service = MagicMock()
        service.get_document.return_value = document
        facade = MagicMock()
        facade.Table.return_value = _AtomicTable(table)
        with (
            patch.object(mod, "create_document_service", return_value=service),
            patch.object(mod, "dynamodb", facade),
            patch.object(mod, "confirm_test_set_baseline_reviewed"),
            patch.object(mod, "_record_section_reviewed"),
            patch.object(mod, "trigger_reprocessing"),
        ):
            response = mod.complete_section_review(KEY, "1", username="rev-9")
        history = response[REVIEW_HISTORY_ATTRIBUTE]
        assert history[:-1] == full
        assert (history[-1]["sectionId"], history[-1]["reviewedBy"]) == ("1", "rev-9")
        assert history == stored_pages.stored_review_history(_raw(table))

    def test_another_refusal_still_raises(self, table, full, atomic):
        # Something other than the history fills the item: the retry is refused
        # too, and the caller sees DynamoDB's error, as it did before.
        update = {
            "Key": ROW,
            "UpdateExpression": (
                "SET #h = list_append(if_not_exists(#h, :none), :e), Filler = :f"
            ),
            "ExpressionAttributeNames": {"#h": REVIEW_HISTORY_ATTRIBUTE},
            "ExpressionAttributeValues": {
                ":none": [],
                ":e": [_section_review(60_000)],
                ":f": "x" * 405_000,
            },
        }
        with pytest.raises(ClientError, match="maximum allowed size"):
            stored_pages.append_review_history_entries(atomic, update)
        raw = _raw(table)
        assert "Filler" not in raw
        # Nothing a fold could do would make room, so the history is left whole.
        assert stored_pages.stored_review_history(raw) == full

    def test_a_row_deleted_before_the_fold_is_not_written_back(
        self, service, table, full, caplog
    ):
        # The document is deleted between the refused append and the fold's read.
        # The fold has nothing to fold, and must not write a row back; the retried
        # append then reports that the row is gone.
        class _DeletedAfterRefusal(_AtomicTable):
            def __init__(self, table):
                super().__init__(table)
                self.updates = []

            def update_item(self, **kwargs):
                self.updates.append(kwargs)
                try:
                    return super().update_item(**kwargs)
                except ClientError as e:
                    if "maximum allowed size" in str(e):
                        self._table.delete_item(Key=kwargs["Key"])
                    raise

        from idp_common.dynamodb.client import DynamoDBError

        deleting = _DeletedAfterRefusal(table)
        service.client.table = deleting
        with caplog.at_level("WARNING", logger="idp_common.stored_pages"):
            with pytest.raises(DynamoDBError) as raised:
                service.append_review_history(KEY, [_section_review(60_000)])
        assert "conditional request failed" in str(raised.value)
        assert "Item" not in table.get_item(Key=ROW, ConsistentRead=True)
        # The refused append and its retry, and no fold between them.
        assert len(deleting.updates) == 2
        assert "Could not fold" not in caplog.text

    def test_a_history_is_not_elided_for_room_it_cannot_make(self, table, atomic):
        # The room is taken by something other than the history, which the
        # document history has no copy of: a fold cannot help, so none is made.
        records = [_legacy_review(n) for n in range(60)]
        table.put_item(
            Item={**ROW, "Filler": "x" * 380_000, REVIEW_HISTORY_ATTRIBUTE: records}
        )
        update = {
            "Key": ROW,
            "UpdateExpression": (
                "SET #h = list_append(if_not_exists(#h, :none), :e), Big = :b"
            ),
            "ExpressionAttributeNames": {"#h": REVIEW_HISTORY_ATTRIBUTE},
            "ExpressionAttributeValues": {
                ":none": [],
                ":e": [_section_review(1)],
                ":b": "y" * 40_000,
            },
        }
        with pytest.raises(ClientError, match="maximum allowed size"):
            stored_pages.append_review_history_entries(atomic, update)
        assert _raw(table)[REVIEW_HISTORY_ATTRIBUTE] == records

    @pytest.mark.parametrize(
        "code, message",
        [
            ("ConditionalCheckFailedException", "The conditional request failed"),
            ("ValidationException", "Invalid UpdateExpression: syntax error"),
        ],
    )
    def test_any_other_error_is_raised_without_a_fold(self, code, message):
        error = ClientError({"Error": {"Code": code, "Message": message}}, "UpdateItem")
        table = MagicMock()
        table.update_item.side_effect = error
        with pytest.raises(ClientError) as raised:
            stored_pages.append_review_history_entries(
                table, {"Key": ROW, "UpdateExpression": "SET x = :x"}
            )
        assert raised.value is error
        assert table.update_item.call_count == 1
        table.get_item.assert_not_called()

    def test_the_service_reports_a_connection_failure_as_before(self, service):
        from botocore.exceptions import EndpointConnectionError

        from idp_common.dynamodb.client import DynamoDBError

        service.client.table = MagicMock()
        service.client.table.update_item.side_effect = EndpointConnectionError(
            endpoint_url="https://dynamodb.us-east-1.amazonaws.com"
        )
        with pytest.raises(DynamoDBError):
            service.append_review_history(KEY, [_section_review(1)])


class TestConcurrentAppends:
    def test_a_fold_planned_before_an_append_is_refused(self, table):
        entries = [_section_review(n) for n in range(200)]
        table.put_item(Item={**ROW, REVIEW_HISTORY_ATTRIBUTE: entries})
        plan = stored_pages.plan_review_history_fit(_raw(table))
        assert plan is not None
        # Another reviewer appends between the read and the fold.
        table.update_item(
            Key=ROW,
            UpdateExpression="SET #h = list_append(#h, :e)",
            ExpressionAttributeNames={"#h": REVIEW_HISTORY_ATTRIBUTE},
            ExpressionAttributeValues={":e": [_section_review(999)]},
        )
        with pytest.raises(Exception, match="ConditionalCheckFailed"):
            table.update_item(Key=ROW, **plan)
        assert _raw(table)[REVIEW_HISTORY_ATTRIBUTE][-1] == _section_review(999)

    def test_a_fold_planned_before_the_history_was_replaced_is_refused(self, table):
        # Cleared (a test-set reset) and appended to again as many times: the
        # count matches, and the fold would put the old entries back.
        entries = [_section_review(n) for n in range(200)]
        table.put_item(Item={**ROW, REVIEW_HISTORY_ATTRIBUTE: entries})
        plan = stored_pages.plan_review_history_fit(_raw(table))
        assert plan is not None
        newer = [_section_review(n) for n in range(5000, 5200)]
        table.put_item(Item={**ROW, REVIEW_HISTORY_ATTRIBUTE: newer})
        with pytest.raises(Exception, match="ConditionalCheckFailed"):
            table.update_item(Key=ROW, **plan)
        assert _raw(table)[REVIEW_HISTORY_ATTRIBUTE] == newer

    def test_a_fold_that_loses_the_race_folds_from_a_fresh_read(self, table):
        entries = [_section_review(n) for n in range(200)]
        table.put_item(Item={**ROW, REVIEW_HISTORY_ATTRIBUTE: entries})
        stale = _raw(table)
        late = _section_review(999)
        table.update_item(
            Key=ROW,
            UpdateExpression="SET #h = list_append(#h, :e)",
            ExpressionAttributeNames={"#h": REVIEW_HISTORY_ATTRIBUTE},
            ExpressionAttributeValues={":e": [late]},
        )
        stored_pages.fit_review_history(table, ROW, stale)
        raw = _raw(table)
        assert REVIEW_HISTORY_COMPRESSED_ATTRIBUTE in raw
        assert REVIEW_HISTORY_ATTRIBUTE not in raw
        assert stored_pages.stored_review_history(raw) == [*entries, late]

    def test_a_fold_against_a_changed_compressed_history_is_refused(self, table):
        entries = [_section_review(n) for n in range(300)]
        folded = stored_pages._compress_list(entries[:100])
        table.put_item(
            Item={
                **ROW,
                REVIEW_HISTORY_COMPRESSED_ATTRIBUTE: folded,
                REVIEW_HISTORY_ATTRIBUTE: entries[100:],
            }
        )
        plan = stored_pages.plan_review_history_fit(_raw(table))
        assert plan is not None
        table.update_item(
            Key=ROW,
            UpdateExpression="SET #c = :c",
            ExpressionAttributeNames={"#c": REVIEW_HISTORY_COMPRESSED_ATTRIBUTE},
            ExpressionAttributeValues={":c": stored_pages._compress_list(entries[:99])},
        )
        with pytest.raises(Exception, match="ConditionalCheckFailed"):
            table.update_item(Key=ROW, **plan)

    def test_a_history_that_keeps_changing_is_left_as_it_is(self, table, caplog):
        entries = [_section_review(n) for n in range(200)]
        table.put_item(Item={**ROW, REVIEW_HISTORY_ATTRIBUTE: entries})
        racing = MagicMock(wraps=table)
        error = type("ClientError", (Exception,), {})("conditional")
        error.response = {"Error": {"Code": "ConditionalCheckFailedException"}}
        racing.update_item.side_effect = error
        racing.get_item.side_effect = lambda **kw: table.get_item(**kw)
        with caplog.at_level("WARNING", logger="idp_common.stored_pages"):
            stored_pages.fit_review_history(racing, ROW)
        assert racing.update_item.call_count == 3
        assert "concurrent appends" in caplog.text
        assert _raw(table)[REVIEW_HISTORY_ATTRIBUTE] == entries


class TestAFoldThatCannotBeMadeNow:
    def test_a_refused_fold_leaves_the_append_written(self, service, table, caplog):
        # The append succeeds and the fold after it is throttled: the reviewer's
        # entry is kept, the call succeeds, and the fold waits for the next append.
        entries = [_section_review(n) for n in range(200)]
        table.put_item(
            Item={**ROW, "ObjectKey": KEY, REVIEW_HISTORY_ATTRIBUTE: entries}
        )
        assert (
            _item_size({REVIEW_HISTORY_ATTRIBUTE: entries}) > REVIEW_HISTORY_MAX_BYTES
        )

        class _ThrottledFold:
            def __init__(self, table):
                self._table = table
                self.folds = 0

            def __getattr__(self, name):
                return getattr(self._table, name)

            def update_item(self, **kwargs):
                if "#c" in kwargs.get("ExpressionAttributeNames", {}):
                    self.folds += 1
                    raise ClientError(
                        {
                            "Error": {
                                "Code": "ProvisionedThroughputExceededException",
                                "Message": "Rate of requests exceeds the allowed",
                            }
                        },
                        "UpdateItem",
                    )
                return self._table.update_item(**kwargs)

        throttled = _ThrottledFold(table)
        service.client.table = throttled
        late = _section_review(5000)
        with caplog.at_level("WARNING", logger="idp_common.stored_pages"):
            service.append_review_history(KEY, [late])
        raw = _raw(table)
        assert raw[REVIEW_HISTORY_ATTRIBUTE] == [*entries, late]
        assert REVIEW_HISTORY_COMPRESSED_ATTRIBUTE not in raw
        # Tried once, not retried as if it had lost a race.
        assert throttled.folds == 1
        assert "Could not fold the review history" in caplog.text
        assert "concurrent appends" not in caplog.text

    def test_an_entry_that_is_not_a_record_is_elided_without_a_time(
        self, service, table
    ):
        # A history holding a value that is not a record (no writer here makes
        # one, but the attribute is open to any writer). It is counted when it is
        # elided, and contributes no time to the marker's span.
        legacy_entries = [_legacy_review(n) for n in range(1, 3000)]
        stored = ["reviewed by hand", *legacy_entries]
        table.put_item(
            Item={
                **ROW,
                "ObjectKey": KEY,
                REVIEW_HISTORY_COMPRESSED_ATTRIBUTE: stored_pages._compress_list(
                    stored
                ),
            }
        )
        # Without a history id, like every stored entry, so elision is oldest first.
        late = _legacy_review(9000)
        service.append_review_history(KEY, [late])
        history = service.read_review_record(KEY)[REVIEW_HISTORY_ATTRIBUTE]
        marker, kept = history[0], history[1:]
        assert marker["action"] == REVIEW_HISTORY_ELIDED_ACTION
        elided = int(marker["elidedEntries"])
        assert kept == [*stored[elided:], late]
        assert elided > 1
        assert int(marker["elidedUnmirrored"]) == elided
        assert marker["elidedFrom"] == legacy_entries[0]["reviewedAt"]
        assert marker["elidedThrough"] == legacy_entries[elided - 2]["reviewedAt"]
        assert marker["timestamp"] == marker["elidedThrough"]


class TestWholeRowWrites:
    def test_a_recreated_row_carries_a_long_history_folded(self, service, table):
        entries = [_section_review(n) for n in range(400)]
        service.create_document(
            Document(id=KEY, input_key=KEY, queued_time="2026-12-09T10:00:00Z"),
            review_history=entries,
        )
        raw = _raw(table)
        assert REVIEW_HISTORY_ATTRIBUTE not in raw
        assert stored_pages.stored_review_history(raw) == entries

    def test_a_recreated_row_carries_a_short_history_inline(self, service, table):
        entries = [_section_review(n) for n in range(3)]
        service.create_document(
            Document(id=KEY, input_key=KEY, queued_time="2026-12-09T10:00:00Z"),
            review_history=entries,
        )
        assert _raw(table)[REVIEW_HISTORY_ATTRIBUTE] == entries

    def test_an_append_after_a_fold_starts_a_new_inline_list(self, service, table):
        entries = [_section_review(n) for n in range(400)]
        service.create_document(
            Document(id=KEY, input_key=KEY, queued_time="2026-12-09T10:00:00Z"),
            review_history=entries,
        )
        late = _section_review(5000)
        service.append_review_history(KEY, [late])
        raw = _raw(table)
        assert raw[REVIEW_HISTORY_ATTRIBUTE] == [late]
        assert stored_pages.stored_review_history(raw) == [*entries, late]


# --------------------------------------------------------------- the readers


def _repo_root():
    for parent in Path(__file__).resolve().parents:
        if (parent / "nested" / "api-resolvers").is_dir():
            return parent
    raise RuntimeError("could not locate the repository root")


def _load(name, relative, monkeypatch, **env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    path = _repo_root() / relative
    monkeypatch.syspath_prepend(str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


#: A history with a folded part and an inline part, as an append after a fold
#: leaves it.
FOLDED = [_section_review(n) for n in range(40)]
INLINE = [_section_review(n) for n in range(40, 43)]


@pytest.fixture
def folded(table):
    table.put_item(
        Item={
            **ROW,
            "ObjectKey": KEY,
            "ObjectStatus": "COMPLETED",
            "HITLStatus": "Review Skipped",
            "HITLCompleted": True,
            "Sections": [],
            REVIEW_HISTORY_COMPRESSED_ATTRIBUTE: stored_pages._compress_list(FOLDED),
            REVIEW_HISTORY_ATTRIBUTE: INLINE,
        }
    )
    return FOLDED + INLINE


class TestEveryReaderGetsTheWholeHistory:
    def test_the_review_record(self, service, folded):
        assert service.read_review_record(KEY)[REVIEW_HISTORY_ATTRIBUTE] == folded
        assert REVIEW_HISTORY_COMPRESSED_ATTRIBUTE not in service.read_review_record(
            KEY
        )

    def test_get_document_api(self, folded, monkeypatch):
        mod = _load(
            "ddb_direct_history",
            "nested/api-resolvers/src/lambda/http_api_dispatcher/ddb_direct.py",
            monkeypatch,
            TRACKING_TABLE_NAME=TABLE,
            DISCOVERY_TABLE_NAME="discovery",
            AGENT_TABLE_NAME="agent",
            USERS_TABLE_NAME="users",
        )
        monkeypatch.delenv("TENANT_ISOLATION_MODE", raising=False)
        out = mod._get_document(
            {
                "arguments": {"ObjectKey": KEY},
                "identity": {"claims": {"cognito:groups": ["Admin"], "sub": "s"}},
            }
        )
        assert REVIEW_HISTORY_COMPRESSED_ATTRIBUTE not in out
        assert out[REVIEW_HISTORY_ATTRIBUTE] == folded

    @pytest.mark.parametrize(
        "relative",
        [
            "src/lambda/chat_with_document_processor/index.py",
            "src/lambda/chat_stream_processor/vendored/chat_with_document_processor.py",
        ],
    )
    def test_chat_with_document(self, folded, monkeypatch, relative):
        mod = _load(
            "chat_with_document_history",
            relative,
            monkeypatch,
            TRACKING_TABLE_NAME=TABLE,
        )
        assert mod._get_document_record(KEY)[REVIEW_HISTORY_ATTRIBUTE] == folded

    def test_section_review_response(self, folded, monkeypatch):
        mod = _load(
            "complete_section_review_history",
            "src/lambda/complete_section_review/index.py",
            monkeypatch,
            TRACKING_TABLE_NAME=TABLE,
        )
        assert mod.build_document_response(KEY)[REVIEW_HISTORY_ATTRIBUTE] == folded

    def test_error_analyzer_record(self, folded, monkeypatch):
        from idp_common.agents.error_analyzer.tools import dynamodb_tool

        monkeypatch.setenv("TRACKING_TABLE_NAME", TABLE)
        with patch.object(dynamodb_tool, "authorize_document"):
            result = dynamodb_tool.fetch_document_record(object_key=KEY)
        document = result["document"]
        assert REVIEW_HISTORY_COMPRESSED_ATTRIBUTE not in document
        assert document[REVIEW_HISTORY_ATTRIBUTE] == folded

    def test_the_range_listing(self, folded, monkeypatch):
        path = "nested/api-resolvers/src/lambda/list_documents_range_resolver/index.py"
        for name in ("stored_pages", "page_tokens", "testrun_documents"):
            monkeypatch.delitem(sys.modules, name, raising=False)
        mod = _load("list_range_history", path, monkeypatch)
        docs = mod._batch_get_documents(TABLE, [KEY])
        (doc,) = docs.values() if isinstance(docs, dict) else docs
        assert REVIEW_HISTORY_COMPRESSED_ATTRIBUTE not in doc
        assert doc[REVIEW_HISTORY_ATTRIBUTE] == folded

    def test_the_skip_rows(self, table, folded):
        assert legacy_skip.read_review_row(table, KEY)[REVIEW_HISTORY_ATTRIBUTE] == (
            folded
        )
        assert review_skip.read_row(table, KEY)[REVIEW_HISTORY_ATTRIBUTE] == folded

    def test_a_bulk_skip_sees_its_own_skip_after_a_fold(self, table):
        # _skipped_by_job reads the LAST entry: after a fold the inline list is
        # gone, and only the expanded history still ends with the skip.
        skip = {"action": "skip_all", "jobId": "job-1", "reviewedAt": "2026-12-02"}
        table.put_item(
            Item={
                **ROW,
                REVIEW_HISTORY_COMPRESSED_ATTRIBUTE: stored_pages._compress_list(
                    [*FOLDED, skip]
                ),
            }
        )
        assert review_skip._skipped_by_job(review_skip.read_row(table, KEY), "job-1")

    def test_the_document_history(self, table):
        records = [_legacy_review(n) for n in range(5)]
        table.put_item(
            Item={
                **ROW,
                REVIEW_HISTORY_COMPRESSED_ATTRIBUTE: stored_pages._compress_list(
                    records[:3]
                ),
                REVIEW_HISTORY_ATTRIBUTE: records[3:],
            }
        )
        client = DynamoDBClient(table_name=TABLE, region=REGION)
        entries = legacy.collect(KEY, tracking=client, s3=MagicMock())
        assert sorted(e.at for e in entries) == [r["reviewedAt"] for r in records]

    def test_the_carry_before_a_reupload(self, table):
        records = [_legacy_review(n) for n in range(5)]
        table.put_item(
            Item={
                **ROW,
                "Sections": [],
                REVIEW_HISTORY_COMPRESSED_ATTRIBUTE: stored_pages._compress_list(
                    records[:3]
                ),
                REVIEW_HISTORY_ATTRIBUTE: records[3:],
            }
        )
        store = MagicMock()
        store.client = DynamoDBClient(table_name=TABLE, region=REGION)
        store.record_many.side_effect = lambda mapped: len(mapped)
        assert carry_before_row_replaced(MagicMock(), store, KEY) is True
        (mapped,) = store.record_many.call_args.args
        assert sorted(e.at for e in mapped) == [r["reviewedAt"] for r in records]

    def test_the_test_set_reset_clears_both_forms(self):
        source = (
            _repo_root() / "nested/api-resolvers/src/lambda/test_set_resolver/index.py"
        ).read_text()
        (attrs,) = [
            ast.literal_eval(node.value)
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Assign)
            and any(getattr(t, "id", None) == "_HITL_ATTRS" for t in node.targets)
        ]
        assert set(REVIEW_HISTORY_STORED_ATTRIBUTES) <= set(attrs)


# --------------------------------------------------------------- the codec


class TestElision:
    def test_entries_the_document_history_keeps_go_first(self):
        old_unmirrored = [_legacy_review(n) for n in range(100)]
        mirrored = [_section_review(n) for n in range(100, 900)]
        entries = [*old_unmirrored, *mirrored]
        encoded = stored_pages._elide_review_history(entries, 8_000, KEY)
        assert len(encoded) <= 8_000
        marker, *kept = stored_pages._decompress_list(encoded, "history")
        assert kept[:100] == old_unmirrored
        assert kept[100:] == mirrored[len(mirrored) - (len(kept) - 100) :]
        assert int(marker["elidedUnmirrored"]) == 0
        assert int(marker["elidedEntries"]) == len(entries) - len(kept)

    def test_entries_without_a_copy_go_once_the_others_are_gone(self):
        entries = [*(_legacy_review(n) for n in range(400)), _section_review(900)]
        encoded = stored_pages._elide_review_history(entries, 4_000, KEY)
        marker, *kept = stored_pages._decompress_list(encoded, "history")
        assert _section_review(900) not in kept
        assert kept == entries[400 - len(kept) : 400]
        assert int(marker["elidedUnmirrored"]) == 400 - len(kept)

    def test_a_second_elision_adds_to_the_first_marker(self):
        first = stored_pages._decompress_list(
            stored_pages._elide_review_history(
                [_section_review(n) for n in range(800)], 8_000, KEY
            ),
            "history",
        )
        again = [*first, *(_section_review(n) for n in range(800, 1200))]
        marker, *kept = stored_pages._decompress_list(
            stored_pages._elide_review_history(again, 8_000, KEY), "history"
        )
        assert int(marker["elidedEntries"]) + len(kept) == 1200
        assert marker["elidedFrom"] == _section_review(0)["reviewedAt"]
        assert sum(1 for e in kept if e.get("action")) == 0

    def test_the_fewest_entries_are_elided(self):
        entries = [_section_review(n) for n in range(800)]
        encoded = stored_pages._elide_review_history(entries, 8_000, KEY)
        marker, *kept = stored_pages._decompress_list(encoded, "history")
        one_more = stored_pages._compress_list(
            [
                stored_pages._elided_marker(
                    None, entries[: len(entries) - len(kept) - 1]
                ),
                *entries[len(entries) - len(kept) - 1 :],
            ]
        )
        assert len(one_more) > 8_000

    def test_a_target_nothing_fits_leaves_the_marker(self):
        encoded = stored_pages._elide_review_history(
            [_section_review(n) for n in range(50)], 0, KEY
        )
        (marker,) = stored_pages._decompress_list(encoded, "history")
        assert int(marker["elidedEntries"]) == 50


class TestPlan:
    def test_a_history_within_its_budget_is_left_alone(self):
        item = {
            **ROW,
            REVIEW_HISTORY_ATTRIBUTE: [_section_review(n) for n in range(50)],
        }
        assert stored_pages.plan_review_history_fit(item) is None

    def test_a_history_over_its_budget_is_folded(self):
        entries = [_section_review(n) for n in range(200)]
        assert _ddb_size(entries) > REVIEW_HISTORY_MAX_BYTES
        plan = stored_pages.plan_review_history_fit(
            {**ROW, REVIEW_HISTORY_ATTRIBUTE: entries}
        )
        assert plan is not None
        assert plan["UpdateExpression"] == "SET #c = :c REMOVE #h"
        assert plan["ExpressionAttributeValues"][":n"] == 200
        assert (
            stored_pages._decompress_list(
                plan["ExpressionAttributeValues"][":c"], "history"
            )
            == entries
        )

    def test_a_full_item_leaves_the_history_less_room(self):
        entries = [_section_review(n) for n in range(50)]
        item = {**ROW, "Filler": "x" * 405_000, REVIEW_HISTORY_ATTRIBUTE: entries}
        assert _ddb_size(entries) < REVIEW_HISTORY_MAX_BYTES
        assert stored_pages.plan_review_history_fit(item) is not None

    def test_pending_bytes_are_left_room(self):
        entries = [_section_review(n) for n in range(50)]
        item = {**ROW, "Filler": "x" * 370_000, REVIEW_HISTORY_ATTRIBUTE: entries}
        assert stored_pages.plan_review_history_fit(item) is None
        assert stored_pages.plan_review_history_fit(item, pending_bytes=35_000)

    def test_a_forced_fold_at_least_halves_the_history(self):
        entries = [_section_review(n) for n in range(50)]
        item = {**ROW, REVIEW_HISTORY_ATTRIBUTE: entries}
        plan = stored_pages.plan_review_history_fit(item, force=True)
        assert plan is not None
        assert len(plan["ExpressionAttributeValues"][":c"]) <= _ddb_size(entries) // 2

    def test_a_forced_fold_shrinks_a_history_already_compressed(self):
        # DynamoDB refused an append although the estimate says the history fits:
        # recompressing alone would write the same value and the retry would be
        # refused again, so the fold must shrink it.
        compressed = stored_pages._compress_list(
            [_section_review(n) for n in range(500)]
        )
        item = {**ROW, "Filler": "x" * 300_000}
        item[REVIEW_HISTORY_COMPRESSED_ATTRIBUTE] = compressed
        assert stored_pages.plan_review_history_fit(item) is None
        plan = stored_pages.plan_review_history_fit(item, force=True)
        assert plan is not None
        assert len(plan["ExpressionAttributeValues"][":c"]) <= len(compressed) // 2

    @pytest.mark.parametrize(
        "inline, folded", [(True, True), (True, False), (False, True)]
    )
    def test_every_name_and_value_the_plan_declares_is_used(self, inline, folded):
        # DynamoDB refuses an update that declares a name or value its
        # expressions do not use; moto does not check, so it is checked here.
        entries = [_section_review(n) for n in range(600)]
        item = dict(ROW)
        if folded:
            item[REVIEW_HISTORY_COMPRESSED_ATTRIBUTE] = stored_pages._compress_list(
                entries[:300]
            )
        if inline:
            item[REVIEW_HISTORY_ATTRIBUTE] = entries[300:]
        plan = stored_pages.plan_review_history_fit(item, force=True)
        assert plan is not None
        text = plan["UpdateExpression"] + " " + plan["ConditionExpression"]
        used = set(re.findall(r"[#:]\w+", text))
        assert set(plan["ExpressionAttributeNames"]) <= used
        assert set(plan["ExpressionAttributeValues"]) <= used
        assert used <= set(plan["ExpressionAttributeNames"]) | set(
            plan["ExpressionAttributeValues"]
        )

    def test_a_forced_fold_of_no_history_is_nothing(self):
        assert stored_pages.plan_review_history_fit(dict(ROW), force=True) is None

    def test_the_budget_composes_with_the_page_lists_reserve(self):
        assert REVIEW_HISTORY_MAX_BYTES < UNWRITTEN_ATTRIBUTES_RESERVE


class TestPack:
    def test_a_history_that_fits_is_inline(self):
        entries = [_section_review(n) for n in range(10)]
        assert stored_pages.pack_review_history(entries, other_bytes=1000) == {
            REVIEW_HISTORY_ATTRIBUTE: entries
        }

    def test_one_that_does_not_is_compressed(self):
        entries = [_section_review(n) for n in range(300)]
        packed = stored_pages.pack_review_history(entries, other_bytes=1000)
        assert list(packed) == [REVIEW_HISTORY_COMPRESSED_ATTRIBUTE]
        assert stored_pages.stored_review_history(packed) == entries


class TestReading:
    def test_folded_entries_come_before_inline_ones(self):
        item = {
            REVIEW_HISTORY_COMPRESSED_ATTRIBUTE: stored_pages._compress_list(FOLDED),
            REVIEW_HISTORY_ATTRIBUTE: INLINE,
        }
        assert stored_pages.stored_review_history(item) == FOLDED + INLINE

    def test_an_item_with_nothing_folded_is_returned_as_it_is(self):
        item = {**ROW, REVIEW_HISTORY_ATTRIBUTE: INLINE}
        assert stored_pages.expand_stored_review_history(item) is item
        assert stored_pages.expand_stored_item(item) is item

    def test_a_corrupt_folded_history_still_reads_the_inline_entries(self, caplog):
        item = {
            REVIEW_HISTORY_COMPRESSED_ATTRIBUTE: "not base64!",
            **{REVIEW_HISTORY_ATTRIBUTE: INLINE},
        }
        assert stored_pages.stored_review_history(item) == INLINE
        assert "Could not read the compressed review history" in caplog.text

    def test_the_whole_item_reader_expands_both(self):
        pages = [{"Id": 1, "Class": "W2"}]
        item = {
            stored_pages.PAGES_COMPRESSED_ATTRIBUTE: stored_pages.compress_pages(pages),
            REVIEW_HISTORY_COMPRESSED_ATTRIBUTE: stored_pages._compress_list(FOLDED),
        }
        expanded = stored_pages.expand_stored_item(item)
        assert set(expanded) == {stored_pages.PAGES_ATTRIBUTE, REVIEW_HISTORY_ATTRIBUTE}
        assert expanded[REVIEW_HISTORY_ATTRIBUTE] == FOLDED


class TestTheDocumentHistoryShowsWhatWasLost:
    def _marker(self, unmirrored):
        return {
            "action": REVIEW_HISTORY_ELIDED_ACTION,
            "elidedEntries": Decimal(10),
            "elidedUnmirrored": Decimal(unmirrored),
            "elidedFrom": "2026-12-01T00:00:00+00:00",
            "elidedThrough": "2026-12-01T01:00:00+00:00",
            "timestamp": "2026-12-01T01:00:00+00:00",
        }

    def test_records_with_no_copy_of_their_own_are_reported(self):
        (entry,) = legacy.review_history_entries(KEY, [self._marker(4)])
        assert entry.event == REVIEW_HISTORY_ELIDED_ACTION
        assert entry.details == {"elided_entries": 4}
        assert entry.at == "2026-12-01T01:00:00+00:00"

    def test_a_marker_for_records_still_shown_is_not(self):
        assert legacy.review_history_entries(KEY, [self._marker(0)]) == []

    def test_the_event_is_declared_and_labelled(self):
        assert REVIEW_HISTORY_ELIDED_ACTION in LEGACY_EVENTS
        assert EVENT_LABELS[REVIEW_HISTORY_ELIDED_ACTION]
