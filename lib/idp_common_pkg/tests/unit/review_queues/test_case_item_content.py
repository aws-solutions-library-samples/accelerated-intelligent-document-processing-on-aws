# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What a case item shows beside its questionnaire (CR-3, CR-4).

The item's content parts are written with it, in its create transaction, and its
detail returns them. Submit records them in the result; the result published for the
workflow leaves them out. Moto.
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from idp_common.review_queues.api_models import CreateQueueArgs
from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.exceptions import ReviewValidationError
from idp_common.review_queues.models import CallerContext
from idp_common.review_queues.parts import MAX_CONTENT_BYTES
from idp_common.review_queues.queue_defs import DEFAULT_QUEUE_ID, QueueDefinition
from idp_common.review_queues.service import (
    ReviewQueueService,
    create_case_item_service,
)
from idp_common.review_queues.store import ReviewStore

from ._case_item import CASE_ID, KEY, STEP_ID, case_subject
from ._table import REGION
from .test_case_item_endings import _Bucket

pytestmark = pytest.mark.unit

ANN = "ann@example.com"
ANNOTATOR = CallerContext(reviewer_key=ANN, email=ANN, groups=frozenset({"Annotator"}))
ADMIN = CallerContext(
    reviewer_key="admin@example.com",
    email="admin@example.com",
    groups=frozenset({"Admin"}),
    is_admin=True,
)
QUESTIONS = {"questions": [{"key": "covered", "label": "Covered?", "type": "yes_no"}]}
ANSWERS = {"covered": True}
LETTER = {"name": "letter", "label": "Letter", "text": "Dear clinic", "editable": True}
PARTS = [
    {"type": "reason", "data": {"text": "Dental cleaning, $95: no rule covers it"}},
    {
        "type": "line_items",
        "data": {"items": [{"description": "Dental cleaning", "amount": "95.00"}]},
    },
    {"type": "draft", "data": LETTER},
    {"type": "draft", "data": {**LETTER, "name": "summary", "editable": False}},
    {"type": "document", "data": {"key": "claims/1042/bill.pdf", "label": "Vet bill"}},
]


@pytest.fixture
def env(review_table, monkeypatch):
    monkeypatch.setattr(
        "idp_common.review_queues.service._put_metric", lambda *a, **k: None
    )
    monkeypatch.setenv("HITL_TABLE_NAME", review_table)
    store = ReviewStore(review_table, region=REGION)
    store.queue_defs.put(
        QueueDefinition(id=DEFAULT_QUEUE_ID, eligible_annotators=[ANN]), create=True
    )
    bucket = _Bucket()
    service = ReviewQueueService(
        store,
        QueueDirectory(store.queue_defs),
        notifier=MagicMock(),
        s3=bucket,
        output_bucket="out",
    )
    service.create_queue(
        ADMIN,
        CreateQueueArgs(
            id="adjusters", eligible_annotators=[ANN], questionnaire=QUESTIONS
        ),
    )
    return SimpleNamespace(
        store=store, service=service, cases=create_case_item_service(), bucket=bucket
    )


def _claimed(env, content=PARTS):
    record = env.cases.create_case_item(
        case_subject(), queue="adjusters", content=content
    )
    env.service.claim(ANNOTATOR, KEY, record.cycle_id)
    return record


def _published(env, record) -> dict:
    key = f"cases/{CASE_ID}/{STEP_ID}/review/result-{record.cycle_id}.json"
    return env.bucket.objects[("out", key)]


def test_the_content_is_written_with_the_item_and_its_detail_returns_it(env):
    record = env.cases.create_case_item(
        case_subject(), queue="adjusters", content=PARTS
    )

    assert env.store.get_content(KEY, record.cycle_id) == PARTS
    detail = env.service.get_item_detail(ANNOTATOR, KEY)
    assert json.loads(detail.content) == PARTS


def test_an_item_with_no_content_shows_none(env):
    record = _claimed(env, content=())

    assert env.store.get_content(KEY, record.cycle_id) == []
    assert env.service.get_item_detail(ANNOTATOR, KEY).content is None
    env.service.complete(ANNOTATOR, KEY, record.cycle_id, answers=ANSWERS)
    assert env.store.get_result(KEY, record.cycle_id)["content"] == []


@pytest.mark.parametrize(
    ("content", "code"),
    [
        ([{"type": "chart", "data": {}}], "BAD_ARGUMENT"),
        ([{"type": "reason", "data": "x" * MAX_CONTENT_BYTES}], "CONTENT_TOO_LARGE"),
    ],
)
def test_content_it_cannot_show_creates_no_item(env, content, code):
    with pytest.raises(ReviewValidationError) as exc:
        env.cases.create_case_item(case_subject(), queue="adjusters", content=content)

    assert exc.value.code == code
    assert env.store.get_item(KEY) is None


def test_submit_records_the_parts_and_publishes_none(env):
    record = _claimed(env)

    env.service.complete(ANNOTATOR, KEY, record.cycle_id, answers=ANSWERS)

    assert env.store.get_result(KEY, record.cycle_id)["content"] == PARTS
    assert "content" not in _published(env, record)
