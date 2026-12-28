# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A document whose key starts with ``CASE#`` is reviewed like any other.

A case item's key is ``CASE#<caseId>#<stepId>``, and only that whole shape makes a
key a case item's (``keys.is_case_key``). A document's S3 key may begin with the
literal text ``CASE#`` as well (``CASE#1234.pdf``): such a document is stored under
``DOC#<key>``, as it was before case items existed, and is placed, listed, claimed,
completed, withdrawn and purged as any document is. Moto.
"""

from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from idp_common.review_queues import keys
from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.models import CallerContext, QueueRef
from idp_common.review_queues.queue_defs import DEFAULT_QUEUE_ID
from idp_common.review_queues.service import ReviewQueueService
from idp_common.workflows.cases import new_case_id

from ._case_item import CASE_ID, KEY, STEP_ID, case_item, case_subject
from .test_routing_step import _S3, _decide, _document, _section, store  # noqa: F401
from .test_send_to_review import _row, _send, env  # noqa: F401

pytestmark = pytest.mark.unit

#: Keys a document may have that begin with the case prefix: none is a case item's.
DOCUMENT_KEYS = [
    "CASE#1234.pdf",
    "CASE#claims/a.pdf",
    f"CASE#{CASE_ID}",
    f"CASE#{CASE_ID}#{STEP_ID}.pdf",
    f"CASE#{CASE_ID}#{STEP_ID}/a.pdf",
    f"CASE#{CASE_ID.upper()}#{STEP_ID}",
    f"CASE#c-1#{STEP_ID}",
    f"CASE#{CASE_ID}#Adjust",
    f"CASE#{CASE_ID}#",
    "CASE#",
    f"case#{CASE_ID}#{STEP_ID}",
    f"DOC#CASE#{CASE_ID}#{STEP_ID}",
    f"CASE#{CASE_ID}#{STEP_ID}\n",
]
#: Case items' keys, as ``case_item_key`` writes them.
CASE_KEYS = [
    KEY,
    keys.case_item_key("c-" + "0" * 32, "a"),
    keys.case_item_key("c-" + "f" * 32, "review_dental-2"),
]
REVIEWER = CallerContext(
    reviewer_key="rev@x", email="rev@x", groups=frozenset({"Reviewer"})
)


def _service(review_env):
    return ReviewQueueService(
        review_env.store,
        QueueDirectory(review_env.store.queue_defs),
        notifier=MagicMock(),
        finalize_sender=MagicMock(),
        s3=MagicMock(),
        output_bucket="out",
    )


class TestThePredicate:
    @pytest.mark.parametrize("key", DOCUMENT_KEYS)
    def test_a_document_key_with_the_prefix_is_a_documents(self, key):
        assert keys.is_case_key(key) is False
        assert keys.doc_pk(key) == f"DOC#{key}"
        assert case_item(key=key, case=None).subject == "document"

    @pytest.mark.parametrize("key", CASE_KEYS)
    def test_a_case_items_key_is_a_case_items(self, key):
        assert keys.is_case_key(key) is True
        assert keys.doc_pk(key) == key
        assert case_item(key=key, case=None).subject == "case"

    def test_every_case_the_workflows_stack_starts_has_a_case_key(self):
        for _ in range(50):
            assert keys.is_case_key(keys.case_item_key(new_case_id(), STEP_ID))

    @pytest.mark.parametrize(
        "fields", [{"case_id": "c-1"}, {"case_id": "1234.pdf"}, {"step_id": "Adjust"}]
    )
    def test_a_case_item_cannot_be_made_with_a_key_that_is_not_a_case_key(self, fields):
        # Otherwise its item would be written under DOC# and read as a document's.
        with pytest.raises(ValidationError):
            case_subject(**fields)


class TestRouting:
    @pytest.mark.parametrize("key", ["CASE#1234.pdf", "CASE#claims/a.pdf"])
    def test_routing_places_the_document_under_its_doc_partition(self, store, key):  # noqa: F811
        s3 = _S3()
        document = _document(key, _section(key, s3, "1", alert=True))

        decision = _decide(document, store, s3)

        assert decision.decision == "hold"
        raw = store.client.get_item({"PK": f"DOC#{key}", "SK": keys.ITEM_SK})
        assert raw is not None and raw["DocKey"] == key
        assert store.client.get_item({"PK": key, "SK": keys.ITEM_SK}) is None
        record = store.get_item(key)
        assert (record.state, record.subject) == ("HOLDING", "document")


class TestAReviewCycle:
    @pytest.mark.parametrize("key", ["CASE#1234.pdf", "CASE#claims/a.pdf"])
    def test_send_list_claim_complete_and_purge(self, env, key):  # noqa: F811
        _row(env, key)
        _send(env, key)
        service = _service(env)
        item = env.store.get_item(key)
        assert (item.state, item.subject) == ("OPEN", "document")

        page = service.list_queue_items(
            REVIEWER,
            QueueRef(queue=DEFAULT_QUEUE_ID),
            claimable=True,
            limit=50,
            cursor=None,
        )
        assert [(i.object_key, i.subject) for i in page.items] == [(key, "document")]

        service.claim(REVIEWER, key, item.cycle_id)
        assert env.store.get_item(key).state == "CLAIMED"
        service.complete(REVIEWER, key, item.cycle_id)
        done = env.store.get_item(key)
        assert (done.state, done.disposition) == ("FINALIZING", "complete")
        service.finalize_sender.send.assert_called_once()

        assert service.purge_document(key) > 0
        assert env.store.get_item(key) is None
        assert env.store.list_history(key, item.cycle_id) == []


class TestAnItemThePreviousReleaseWrote:
    """The previous release wrote every document's item under ``DOC#<key>``."""

    KEY = "CASE#1234.pdf"

    def _put_previous(self, review_env):
        record = case_item(key=self.KEY, case=None, profile="claims", state="OPEN")
        item = {
            **record.to_attributes(),
            "PK": f"DOC#{self.KEY}",
            "SK": "ITEM",
        }
        review_env.store.client.put_item(item)
        return record

    def test_it_is_read(self, env):  # noqa: F811
        record = self._put_previous(env)
        loaded = env.store.get_item(self.KEY)
        assert loaded is not None
        assert (loaded.doc_key, loaded.cycle_id, loaded.subject) == (
            self.KEY,
            record.cycle_id,
            "document",
        )

    def test_it_is_withdrawn(self, env):  # noqa: F811
        self._put_previous(env)
        assert _service(env).withdraw(self.KEY, "reprocessed") is True
        assert env.store.get_item(self.KEY).state == "WITHDRAWN"

    def test_it_is_purged(self, env):  # noqa: F811
        self._put_previous(env)
        assert _service(env).purge_document(self.KEY) == 1
        assert env.store.get_item(self.KEY) is None
