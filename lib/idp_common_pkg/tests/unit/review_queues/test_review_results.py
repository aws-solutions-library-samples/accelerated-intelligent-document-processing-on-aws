# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Review results: recording, the cap, legacy items, reason checks and carrying."""

from __future__ import annotations

import pytest

from idp_common.config.routing_validation import REVIEW_RESULT_CHOICES
from idp_common.review_queues import review_results
from idp_common.review_queues.exceptions import ReviewValidationError
from idp_common.review_queues.models import ReviewItemRecord
from idp_common.review_queues.queue_defs import ReasonEntry
from idp_common.review_queues.review_results import (
    MAX_REVIEW_RESULTS,
    carried_for_manual_send,
    carried_results,
    latest_and_earlier,
    legacy_result,
    record_result,
    resolve_reason,
)
from idp_common.review_queues.statuses import ReviewResult

pytestmark = pytest.mark.unit

AT = "2026-11-30T10:00:00.000Z"
FRAUD = ReasonEntry(key="fraud_team", label="Reroute to Fraud team", target="Fraud")
CHECKED = ReasonEntry(key="checked", label="Checked against the page")


def _item(**overrides) -> ReviewItemRecord:
    fields = dict(
        doc_key="a.pdf",
        cycle_id="0" * 21,
        profile="p",
        queue="default",
        state="CLAIMED",
        enqueued_at="2026-11-30T09:00:00.000Z",
        enqueued_at_ms=1,
    )
    fields.update(overrides)
    return ReviewItemRecord(**fields)


def _record(item, result, n=0, **kw):
    return record_result(
        item, result, by="ann@example.com", at=f"{AT}#{n}", queue="default", **kw
    )


class TestRecording:
    def test_a_result_carries_every_attribute(self):
        item = _item()
        entry = _record(item, ReviewResult.REROUTED, reason=FRAUD, note="  forged  ")
        assert item.recorded_results == [entry]
        assert entry.model_dump() == {
            "review_result": "rerouted",
            "review_reason": "fraud_team",
            "review_reason_label": "Reroute to Fraud team",
            "review_target": "Fraud",
            "review_note": "forged",
            "reviewed_by": "ann@example.com",
            "reviewed_at": f"{AT}#0",
            "review_queue": "default",
        }

    def test_cap_drops_oldest_at_20(self):
        item = _item()
        for n in range(MAX_REVIEW_RESULTS + 3):
            _record(item, ReviewResult.MOVED, n)
        assert len(item.recorded_results) == MAX_REVIEW_RESULTS == 20
        assert item.recorded_results[0].reviewed_at == f"{AT}#3"
        assert item.recorded_results[-1].reviewed_at == f"{AT}#22"

    def test_results_round_trip_through_the_stored_item(self):
        item = _item()
        _record(item, ReviewResult.ACCEPTED, reason=CHECKED, note="ok")
        stored = item.to_attributes()
        assert stored["RecordedResults"][0]["ReviewResult"] == "accepted"
        assert ReviewItemRecord.from_item(stored).recorded_results == (
            item.recorded_results
        )

    def test_latest_and_earlier(self):
        item = _item()
        first = _record(item, ReviewResult.REROUTED, 0, reason=FRAUD)
        second = _record(item, ReviewResult.ACCEPTED, 1)
        assert latest_and_earlier(item) == (second, [first])
        assert latest_and_earlier(_item()) == (None, [])

    def test_record_has_no_escalation_fields(self):
        fields = set(ReviewItemRecord.model_fields)
        assert not fields & {
            "escalation_note",
            "escalated_by",
            "escalated_at",
            "escalated_from_queue",
        }
        assert "escalated" in fields


class TestLegacyItems:
    """Items written before review results read their one result from the item."""

    def test_legacy_complete_result(self):
        item = _item(
            disposition="complete",
            disposed_by="ann@example.com",
            disposed_at=AT,
            complete_note="fine",
        )
        entry = legacy_result(item)
        assert (entry.review_result, entry.review_note, entry.reviewed_at) == (
            "accepted",
            "fine",
            AT,
        )
        assert review_results.results_of(item) == [entry]

    def test_legacy_reject_result(self):
        item = _item(
            disposition="rejected",
            disposed_at=AT,
            reject_reason="Illegible",
            reject_note="page 2",
        )
        entry = legacy_result(item)
        assert (entry.review_result, entry.review_reason, entry.review_note) == (
            "rejected",
            "Illegible",
            "page 2",
        )

    @pytest.mark.parametrize("disposition", ["removed", "skipped"])
    def test_legacy_skip_result(self, disposition):
        item = _item(disposition=disposition, disposed_at=AT, complete_note="dup")
        entry = legacy_result(item)
        assert (entry.review_result, entry.review_note) == ("skipped", "dup")

    def test_an_item_with_no_disposition_has_no_result(self):
        assert legacy_result(_item()) is None
        assert review_results.results_of(_item()) == []


class TestResolveReason:
    def test_resolve_reason_required_when_list_has_entries(self):
        with pytest.raises(ReviewValidationError) as exc:
            resolve_reason([CHECKED], None, result=ReviewResult.ACCEPTED)
        assert exc.value.code == "REASON_REQUIRED"

    def test_resolve_reason_refuses_unknown_key(self):
        with pytest.raises(ReviewValidationError) as exc:
            resolve_reason([CHECKED], "lunch", result=ReviewResult.ACCEPTED)
        assert exc.value.code == "BAD_ARGUMENT"

    def test_resolve_reason_returns_the_entry(self):
        assert resolve_reason([CHECKED], "checked", result=ReviewResult.ACCEPTED) == (
            CHECKED
        )

    def test_resolve_reason_not_asked_when_the_list_is_empty(self):
        assert resolve_reason([], None, result=ReviewResult.ACCEPTED) is None
        with pytest.raises(ReviewValidationError) as exc:
            resolve_reason([], "checked", result=ReviewResult.ACCEPTED)
        assert exc.value.code == "BAD_ARGUMENT"

    def test_reroute_refused_without_rerouted_reasons(self):
        with pytest.raises(ReviewValidationError) as exc:
            resolve_reason([], None, result=ReviewResult.REROUTED)
        assert exc.value.code == "BAD_ARGUMENT"
        assert "no reroute" in exc.value.message

    def test_release_asks_for_a_release_reason(self):
        with pytest.raises(ReviewValidationError) as exc:
            resolve_reason(
                [ReasonEntry.plain("Out of time")], " ", result=ReviewResult.RELEASED
            )
        assert exc.value.message == "choose a release reason"


class TestCarrying:
    def _finished(self, **overrides):
        item = _item(**overrides)
        _record(item, ReviewResult.REROUTED, reason=FRAUD, note="forged")
        return item

    def test_carry_rules(self):
        finished = self._finished(state="FINALIZING")
        carried = list(finished.recorded_results)
        # The item's own finalize run, and a retry of the run that placed it.
        assert carried_results(
            finished, finalizing=True, retried=False, run_kind=None
        ) == (carried)
        assert carried_results(
            finished, finalizing=False, retried=True, run_kind=None
        ) == (carried)
        # The run a send-back started.
        sent_back = self._finished(state="WITHDRAWN", withdrawn_reason="sent_back")
        assert carried_results(
            sent_back, finalizing=False, retried=False, run_kind="sent_back"
        ) == list(sent_back.recorded_results)
        # A Reprocess (withdrawn as reprocessed, or a run of another kind).
        reprocessed = self._finished(state="WITHDRAWN", withdrawn_reason="reprocessed")
        assert (
            carried_results(
                reprocessed, finalizing=False, retried=False, run_kind="reprocess"
            )
            == []
        )
        assert (
            carried_results(
                sent_back, finalizing=False, retried=False, run_kind="reprocess"
            )
            == []
        )
        # A re-upload of a finished document: its item is never withdrawn.
        done = self._finished(state="COMPLETE")
        assert (
            carried_results(done, finalizing=False, retried=False, run_kind=None) == []
        )
        assert carried_results(None, finalizing=True, retried=True, run_kind=None) == []

    def test_manual_send_carries_only_without_later_queue(self):
        done = self._finished(state="COMPLETE", finalized_at="2026-11-30T11:00:00.000Z")
        row_before = {"QueuedTime": "2026-11-30T08:00:00.000Z"}
        row_after = {"QueuedTime": "2026-11-30T12:00:00.000Z"}
        assert carried_for_manual_send(done, row_before) == list(done.recorded_results)
        assert carried_for_manual_send(done, row_after) == []
        assert carried_for_manual_send(None, row_before) == []
        live = self._finished(state="OPEN", finalized_at="2026-11-30T11:00:00.000Z")
        assert carried_for_manual_send(live, row_before) == []
        unfinished = self._finished(state="COMPLETE")
        assert carried_for_manual_send(unfinished, row_before) == []


def test_review_result_choices_match_enum():
    """The routing inputs offer the two results that reach table evaluation."""
    assert REVIEW_RESULT_CHOICES == (
        ReviewResult.ACCEPTED.value,
        ReviewResult.REROUTED.value,
    )
