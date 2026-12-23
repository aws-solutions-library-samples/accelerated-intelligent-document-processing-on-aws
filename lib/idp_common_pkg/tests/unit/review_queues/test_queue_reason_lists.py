# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A queue's reason lists, one per review result (moto HITLTable)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from idp_common.review_queues.api_models import CreateQueueArgs, UpdateQueueArgs
from idp_common.review_queues.directory import QueueDirectory
from idp_common.review_queues.models import CallerContext
from idp_common.review_queues.queue_defs import (
    DEFAULT_REJECT_REASONS,
    DEFAULT_RELEASE_REASONS,
    QueueDefinition,
    ReasonEntry,
)
from idp_common.review_queues.service import ReviewQueueService
from idp_common.review_queues.statuses import ReviewResult
from idp_common.review_queues.store import ReviewStore

from ._table import REGION

pytestmark = pytest.mark.unit

ADMIN = CallerContext(
    reviewer_key="admin@example.com",
    email="admin@example.com",
    groups=frozenset({"Admin"}),
    is_admin=True,
)
FRAUD = {"key": "fraud_team", "label": "Reroute to Fraud team", "target": "Fraud"}
CHECKED = {"key": "checked", "label": "Checked"}


@pytest.fixture
def service(review_table):
    store = ReviewStore(review_table, region=REGION)
    return ReviewQueueService(store, QueueDirectory(store.queue_defs))


def test_existing_queue_reads_empty_new_lists():
    item = QueueDefinition(id="old").to_item()
    del item["AcceptedReasons"], item["ReroutedReasons"]
    definition = QueueDefinition.from_item(item)
    assert definition.accepted_reasons == [] and definition.rerouted_reasons == []
    assert definition.reject_reasons == list(DEFAULT_REJECT_REASONS)
    assert definition.release_reasons == list(DEFAULT_RELEASE_REASONS)


def test_release_reasons_stored_as_SkipReasons():
    item = QueueDefinition(id="q", release_reasons=["A"]).to_item()
    assert item["SkipReasons"] == ["A"] and "ReleaseReasons" not in item


def test_keyed_lists_round_trip():
    definition = QueueDefinition(
        id="q", accepted_reasons=[CHECKED], rerouted_reasons=[FRAUD]
    )
    item = definition.to_item()
    assert item["AcceptedReasons"] == [{"Key": "checked", "Label": "Checked"}]
    assert item["ReroutedReasons"] == [
        {"Key": "fraud_team", "Label": "Reroute to Fraud team", "Target": "Fraud"}
    ]
    assert QueueDefinition.from_item(item) == definition


def test_an_invalid_stored_entry_is_skipped():
    item = QueueDefinition(id="q").to_item()
    item["AcceptedReasons"] = [{"Key": "Not A Key", "Label": "x"}, CHECKED_ITEM]
    item["ReroutedReasons"] = [{"Key": "no_target", "Label": "x"}]
    definition = QueueDefinition.from_item(item)
    assert [r.key for r in definition.accepted_reasons] == ["checked"]
    assert definition.rerouted_reasons == []


CHECKED_ITEM = {"Key": "checked", "Label": "Checked"}


def test_rerouted_requires_target():
    with pytest.raises(ValidationError, match="target"):
        QueueDefinition(id="q", rerouted_reasons=[{"key": "a", "label": "A"}])


def test_duplicate_keys_refused():
    with pytest.raises(ValidationError, match="twice"):
        QueueDefinition(id="q", accepted_reasons=[CHECKED, CHECKED])


def test_a_key_must_match_the_pattern():
    with pytest.raises(ValidationError):
        ReasonEntry(key="Fraud Team", label="x")


def test_reasons_for_each_result():
    definition = QueueDefinition(
        id="q",
        accepted_reasons=[CHECKED],
        rerouted_reasons=[FRAUD],
        reject_reasons=["Illegible"],
        release_reasons=["Out of time"],
    )
    assert [r.key for r in definition.reasons_for(ReviewResult.ACCEPTED)] == ["checked"]
    assert [r.target for r in definition.reasons_for(ReviewResult.REROUTED)] == [
        "Fraud"
    ]
    # Plain lists read as entries whose key is the label.
    [reject] = definition.reasons_for(ReviewResult.REJECTED)
    assert (reject.key, reject.label) == ("Illegible", "Illegible")
    assert definition.reasons_for(ReviewResult.MOVED) == []


def test_update_omitting_lists_keeps_stored(service):
    service.create_queue(
        ADMIN,
        CreateQueueArgs.model_validate(
            {
                "id": "claims",
                "rejectReasons": ["Illegible"],
                "releaseReasons": ["Out of time"],
                "acceptedReasons": [CHECKED],
                "reroutedReasons": [FRAUD],
            }
        ),
    )
    updated = service.update_queue(ADMIN, UpdateQueueArgs(id="claims", name="Claims 2"))
    assert updated.reject_reasons == ["Illegible"]
    assert updated.release_reasons == ["Out of time"]
    assert [r.key for r in updated.accepted_reasons] == ["checked"]
    assert [r.key for r in updated.rerouted_reasons] == ["fraud_team"]


def test_explicit_empty_clears_accepted(service):
    service.create_queue(
        ADMIN,
        CreateQueueArgs.model_validate({"id": "claims", "acceptedReasons": [CHECKED]}),
    )
    updated = service.update_queue(
        ADMIN, UpdateQueueArgs.model_validate({"id": "claims", "acceptedReasons": []})
    )
    assert updated.accepted_reasons == []


def test_an_empty_reject_list_is_refused(service):
    service.create_queue(ADMIN, CreateQueueArgs(id="claims"))
    with pytest.raises(ValidationError):
        service.update_queue(
            ADMIN, UpdateQueueArgs.model_validate({"id": "claims", "rejectReasons": []})
        )


def test_a_new_queue_gets_the_defaults(service):
    created = service.create_queue(ADMIN, CreateQueueArgs(id="claims"))
    assert created.reject_reasons == list(DEFAULT_REJECT_REASONS)
    assert created.release_reasons == list(DEFAULT_RELEASE_REASONS)
    assert created.accepted_reasons == [] and created.rerouted_reasons == []


def test_skip_reasons_is_not_an_argument():
    with pytest.raises(ValidationError):
        UpdateQueueArgs.model_validate({"id": "claims", "skipReasons": ["A"]})
