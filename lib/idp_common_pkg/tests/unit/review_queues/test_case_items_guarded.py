# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A case item is never taken for a document (CR-1, CR-2).

A case item, the review of a workflow case's step, lives in the review table under
its own partition, ``CASE#<caseId>#<stepId>``, which is also its API key. No
document item can be written there, and purging a document never deletes one.
Moto.
"""

import pytest

from idp_common.review_queues import keys
from idp_common.review_queues.exceptions import ReviewValidationError
from idp_common.review_queues.models import ReviewItemRecord
from idp_common.review_queues.queue_defs import DEFAULT_QUEUE_ID, QueueDefinition
from idp_common.review_queues.store import ReviewStore

from ._case_item import CASE_ID, CYCLE, KEY, case_item, put_case_item
from ._table import REGION
from .test_routing_step import _S3, _decide, _document, _section

pytestmark = pytest.mark.unit

ANN = "ann@example.com"


@pytest.fixture
def store(review_table):
    review_store = ReviewStore(review_table, region=REGION)
    for definition in (
        QueueDefinition(id=DEFAULT_QUEUE_ID, eligible_annotators=[ANN]),
        QueueDefinition(id="adjusters", priority=80, eligible_annotators=[ANN]),
    ):
        review_store.queue_defs.put(definition, create=True)
    return review_store


def _stored(store) -> dict:
    return store.get_item(KEY).model_dump()


class TestKeysAndRecord:
    def test_a_case_item_is_stored_under_its_key_with_its_case(self, store):
        record = put_case_item(store)

        raw = store.client.get_item({"PK": KEY, "SK": keys.ITEM_SK})
        assert raw["Case"]["CaseId"] == CASE_ID
        loaded = store.get_item(KEY)
        assert (loaded.subject, loaded.case) == ("case", record.case)
        assert [d.object_key for d in loaded.case.documents] == [
            "claims/1042/bill.pdf",
            "claims/1042/notes.pdf",
        ]

    def test_its_rows_share_its_partition_and_documents_keep_theirs(self):
        assert KEY == f"CASE#{CASE_ID}#adjust"
        for row in (
            keys.item_key(KEY),
            keys.answers_key(KEY, CYCLE),
            keys.result_key(KEY, CYCLE),
        ):
            assert row["PK"] == KEY
        assert keys.item_key("claims/1042/bill.pdf")["PK"] == "DOC#claims/1042/bill.pdf"

    def test_the_subject_is_read_from_the_key(self):
        # An item in a case partition stays a case item without its Case map.
        assert case_item(case=None).subject == "case"
        assert case_item(key="claims/1042/bill.pdf", case=None).subject == "document"


class TestDocumentsNeverTakeACasePartition:
    def _document_item(self, **fields) -> ReviewItemRecord:
        """What routing or Send to review would write for a document keyed ``KEY``."""
        return ReviewItemRecord(
            doc_key=KEY,
            cycle_id="1" * 21,
            profile="lending",
            queue=DEFAULT_QUEUE_ID,
            state="HOLDING",
            version=2,
            enqueued_at="2026-12-08T11:00:00.000Z",
            enqueued_at_ms=2,
            **fields,
        )

    def test_both_document_writers_refuse_the_key(self, store):
        existing = put_case_item(store)
        before = _stored(store)
        writes = (
            lambda: store.put_holding(self._document_item(phase1_execution_arn="a")),
            lambda: store.put_holding(self._document_item(), supersede=existing),
            lambda: store.put_manual_holding(self._document_item(), replaces=None),
            lambda: store.put_manual_holding(self._document_item(), replaces=existing),
        )
        for write in writes:
            with pytest.raises(ReviewValidationError) as exc:
                write()
            assert exc.value.code == "CASE_KEY"
        assert _stored(store) == before

    def test_routing_refuses_to_place_such_a_document(self, store):
        put_case_item(store, queue=DEFAULT_QUEUE_ID)
        before = _stored(store)
        s3 = _S3()
        document = _document(KEY, _section(KEY, s3, "1", alert=True))

        with pytest.raises(ReviewValidationError, match="CASE_KEY"):
            _decide(document, store, s3)

        assert _stored(store) == before
        assert store.list_history(KEY, CYCLE) == []
        assert s3.deleted == []

    def test_purging_such_a_document_deletes_nothing(self, store):
        put_case_item(store)
        before = _stored(store)
        store.put_history(KEY, CYCLE, "claimed", ANN, {}, None, now_ms=1, now_iso="t")

        assert store.purge_document(KEY, now_iso="2026-12-08T12:00:00.000Z") == 0

        assert _stored(store) == before
        assert [h.event for h in store.list_history(KEY, CYCLE)] == ["claimed"]
