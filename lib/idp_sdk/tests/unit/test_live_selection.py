# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Offline checks on what the live integration suite accepts and selects.

`tests/live_selection.py` holds the expectations `tests/integration/` applies to
a deployed stack. They run only against a live stack, so these tests are what
stops a wrong expectation from reaching a release validation: a hand list of
five states failed there on a stack with review routing on, and the download
test skipped on it for want of a completed batch.
"""

from types import SimpleNamespace

import pytest
from tests.live_selection import (
    REPORTABLE_DOCUMENT_STATES,
    is_reportable_document_state,
    select_download_candidate,
)

from idp_sdk.models.base import DocumentState

pytestmark = pytest.mark.unit


def _runtime_statuses():
    models = pytest.importorskip("idp_common.models")
    values = sorted(s.value for s in models.Status)
    # A derived list that comes back empty would collect as a skip, not a
    # failure, and take the guarantee with it.
    assert values, "idp_common.models.Status has no members"
    return values


def test_every_runtime_status_is_accepted():
    """Every status the pipeline writes to the tracking table is reportable."""
    rejected = [v for v in _runtime_statuses() if not is_reportable_document_state(v)]
    assert rejected == []


def test_every_sdk_state_is_accepted():
    assert REPORTABLE_DOCUMENT_STATES == frozenset(DocumentState)
    assert all(is_reportable_document_state(s) for s in DocumentState)


def test_the_review_hold_state_is_accepted():
    """The state that failed the release validation, named explicitly."""
    assert is_reportable_document_state("HITL_IN_PROGRESS")
    assert is_reportable_document_state(DocumentState.HITL_IN_PROGRESS)


def test_a_string_no_enum_defines_is_not_accepted():
    assert not is_reportable_document_state("NOT_A_REAL_STATE")


class _FakeBatchOps:
    def __init__(self, statuses):
        self._statuses = statuses

    def list(self, limit):
        batches = [SimpleNamespace(batch_id=b) for b in self._statuses][:limit]
        return SimpleNamespace(batches=batches)

    def get_status(self, batch_id):
        completed, awaiting_review = self._statuses[batch_id]
        return SimpleNamespace(completed=completed, awaiting_review=awaiting_review)


def _client(statuses):
    return SimpleNamespace(batch=_FakeBatchOps(statuses))


def test_a_completed_batch_is_preferred_over_one_in_review():
    client = _client({"in-review": (0, 2), "done": (1, 0)})
    candidate = select_download_candidate(client)
    assert candidate is not None
    assert (candidate.batch_id, candidate.reason) == ("done", "completed")
    assert candidate.file_types == ["summary"]


def test_a_stack_where_every_document_waits_for_review_still_has_a_candidate():
    """No completed batch at all: the review-held batch is used, with sections."""
    client = _client({"failed-only": (0, 0), "in-review": (0, 3)})
    candidate = select_download_candidate(client)
    assert candidate is not None
    assert (candidate.batch_id, candidate.reason) == ("in-review", "awaiting_review")
    # A held document stops before summarization, so a summary request would
    # download nothing and prove nothing.
    assert candidate.file_types == ["sections"]


def test_no_candidate_when_nothing_has_produced_output():
    assert select_download_candidate(_client({"a": (0, 0), "b": (0, 0)})) is None
