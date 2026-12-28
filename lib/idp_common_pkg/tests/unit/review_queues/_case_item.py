# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A case item as the review table stores one, for the case item suites.

Nothing in the library creates one yet, so the suites write it to the table
themselves, with no profile, as a case item has.
"""

import time

from idp_common.review_queues import keys
from idp_common.review_queues.models import (
    CaseDocument,
    CaseSubject,
    ReviewItemRecord,
)
from idp_common.review_queues.queue_defs import ASSIGNMENT_LEASE_MINUTES
from idp_common.review_queues.store import item_to_dynamo

CASE_ID = "c-0193a5b2c4d5e6f708192a3b4c5d6e7f"
STEP_ID = "adjust"
CYCLE = "0" * 21
KEY = keys.case_item_key(CASE_ID, STEP_ID)

_clock = [int(time.time() * 1000)]


def case_subject(**overrides) -> CaseSubject:
    fields = dict(
        case_id=CASE_ID,
        workflow_id="claim-review",
        workflow_name="Claim review",
        workflow_revision=3,
        step_id=STEP_ID,
        step_title="An adjuster decides the line",
        seq=7,
        correlation_id="tk-example",
        title="Claim 1042: dental cleaning",
        reason="Dental cleaning, $95: no rule covers it",
        due_at="2099-12-09T10:00:00.000Z",
        timeout_at="2099-12-15T10:00:00.000Z",
        documents=[
            CaseDocument(object_key="claims/1042/bill.pdf", label="Bill"),
            CaseDocument(object_key="claims/1042/notes.pdf"),
        ],
    )
    fields.update(overrides)
    return CaseSubject(**fields)


def case_item(
    *,
    case_id: str = CASE_ID,
    key: str = "",
    queue: str = "adjusters",
    state: str = "OPEN",
    owner=None,
    **extra,
) -> ReviewItemRecord:
    """A case item in ``queue``; CLAIMED when ``owner`` (a ``CallerContext``) holds it.

    Keyed by ``case_id`` and ``STEP_ID`` unless ``key`` is given.
    """
    _clock[0] += 1000
    now_ms = _clock[0]
    fields = dict(
        doc_key=key or keys.case_item_key(case_id, STEP_ID),
        case=case_subject(case_id=case_id),
        cycle_id=CYCLE,
        profile="",
        queue=queue,
        state=state,
        enqueued_at="2026-12-08T10:00:00.000Z",
        enqueued_at_ms=now_ms,
        version=1,
        expires_after=int(time.time()) + 86_400,
    )
    if owner is not None:
        fields.update(
            state="CLAIMED",
            owner_key=owner.reviewer_key,
            owner_email=owner.email,
            claimed_at="2026-12-08T10:01:00.000Z",
            claimed_at_ms=now_ms,
            lease_minutes=ASSIGNMENT_LEASE_MINUTES,
            lease_expires_at_ms=now_ms + ASSIGNMENT_LEASE_MINUTES * 60_000,
            sweep_at_ms=now_ms + 60 * 60_000,
        )
    fields.update(extra)
    return ReviewItemRecord(**fields)


def put_case_item(store, **kwargs) -> ReviewItemRecord:
    """Write :func:`case_item` to the store's table; return it."""
    record = case_item(**kwargs)
    store.client.put_item(item_to_dynamo(record))
    return record
