# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Two gaps in the confidence ladder, both measured on an ExtractBench Pro shard.

**A column left out of a row's answer.** A confidence answer for a list row that
scores some of the row's columns and leaves another out entirely used to read as a
scored row: every leaf present had a confidence, so no rung asked about the row
again. Measured: Claude Sonnet 5, as the escalation model, returned 24
``event_hours`` rows with two of three columns scored and ``hour_ref`` absent. The
columns a row must score are now derived from the class schema (the list's item
properties) and the row's populated values, never from the answer, and an
expected column the answer left out becomes a null-confidence leaf the recovery
rungs ask for again.

**Halving after one row has already failed.** When a batch bisects down to one
row and that row still exhausts the model's output budget, halving cannot help
that batch, and the cause is usually shared by the others. Every other batch used
to halve all the way down anyway, each ending the same way. A breaker shared by
the pass now stops halving once a single row has failed, and the batch-1 re-chunk
no longer re-chunks the rest at that one failed row.
"""

from __future__ import annotations

import threading
from typing import Any

from idp_common.assessment.batching import (
    _UNASSESSED_HALVING_STOPPED_REASON,
    _UNASSESSED_OMITTED_COLUMN_REASON,
    _row_confidence_missing,
    assess_results_batched,
    format_split_stats_report,
    merge_split_stats,
    reconcile_assessment_to_data,
)
from idp_common.assessment.service import AssessmentCoreResult

NOVA_LITE = "us.amazon.nova-lite-v1:0"
# The escalation model in the measured configuration.
SONNET = "us.anthropic.claude-sonnet-5:1m"


def _hours(n: int) -> list[dict[str, Any]]:
    return [
        {"hour_ref": f"TS{i:02d}-HE{i % 24}", "counted": True, "credited_kw": i * 1.5}
        for i in range(n)
    ]


SCHEMA = {
    "type": "object",
    "properties": {
        "customer": {"type": "string"},
        "event_hours": {
            "type": "array",
            "items": {"$ref": "#/$defs/Hour"},
        },
    },
    "$defs": {
        "Hour": {
            "type": "object",
            "properties": {
                "hour_ref": {"type": "string"},
                "counted": {"type": "boolean"},
                "credited_kw": {"type": "number"},
                "notes": {"type": "object", "properties": {"text": {}}},
            },
        }
    },
}


def _leaf(confidence: float | None = 0.9) -> dict[str, Any]:
    return {"confidence": confidence}


# --------------------------------------------------------------------------- #
# Fix 1: reconciliation marks an omitted expected column unscored
# --------------------------------------------------------------------------- #
def test_a_column_left_out_of_a_row_answer_is_an_unscored_leaf():
    data = {"event_hours": _hours(2)}
    answer = {
        "event_hours": [
            {"counted": _leaf(), "credited_kw": _leaf()},  # hour_ref left out
            {"hour_ref": _leaf(), "counted": _leaf(), "credited_kw": _leaf()},
        ]
    }
    out = reconcile_assessment_to_data(answer, data, class_schema=SCHEMA)
    first, second = out["event_hours"]
    assert first["hour_ref"] == {
        "confidence": None,
        "confidence_reason": _UNASSESSED_OMITTED_COLUMN_REASON,
    }
    assert first["counted"] == _leaf()
    assert _row_confidence_missing(first)
    assert not _row_confidence_missing(second)


def test_expected_columns_come_from_the_schema_and_the_data_not_the_answer():
    """A populated off-schema column is not expected when the schema declares the
    row's columns; a null or blank value is never expected; a group column is
    judged by its leaves, not by presence. Without a schema, every populated scalar
    column of the row is expected."""
    row = {
        "hour_ref": "TS01-HE1",
        "counted": None,  # nothing to score
        "credited_kw": "",  # blank: nothing to score
        "memo": "off-schema",  # extraction produced a column the schema lacks
        "notes": {"text": "group"},  # a group column
    }
    answer = {"event_hours": [{}]}

    with_schema = reconcile_assessment_to_data(
        {"event_hours": [{}]}, {"event_hours": [row]}, class_schema=SCHEMA
    )["event_hours"][0]
    assert set(with_schema) == {"hour_ref"}

    without_schema = reconcile_assessment_to_data(answer, {"event_hours": [row]})[
        "event_hours"
    ][0]
    assert set(without_schema) == {"hour_ref", "memo"}
    assert without_schema["memo"]["confidence_reason"] == (
        _UNASSESSED_OMITTED_COLUMN_REASON
    )


def test_a_whole_row_leaf_and_a_scored_row_are_left_alone():
    data = {"event_hours": _hours(1)}
    whole = reconcile_assessment_to_data(
        {"event_hours": [{"confidence": 0.8}]}, data, class_schema=SCHEMA
    )["event_hours"][0]
    # Fanned out across the populated columns, as before: nothing is omitted.
    assert {k: v["confidence"] for k, v in whole.items()} == {
        "hour_ref": 0.8,
        "counted": 0.8,
        "credited_kw": 0.8,
    }
    # A null leaf the model chose to emit stays its statement about the column.
    nulled = {"hour_ref": _leaf(None), "counted": _leaf(), "credited_kw": _leaf()}
    out = reconcile_assessment_to_data(
        {"event_hours": [dict(nulled)]}, data, class_schema=SCHEMA
    )["event_hours"][0]
    assert out == nulled


def test_the_integrated_path_reconciles_against_the_schema_too():
    from idp_common.extraction.service import ExtractionService

    row = {"hour_ref": "TS01-HE1", "memo": "off-schema"}
    out = ExtractionService._reconcile_assessment_to_data(
        {"event_hours": [{}]}, {"event_hours": [row]}, class_schema=SCHEMA
    )
    assert set(out["event_hours"][0]) == {"hour_ref"}


class OmitsKeyColumn:
    """Scores every column but ``hour_ref`` on the primary model, the way Claude
    Sonnet 5 answered 24 rows live; the escalation model either scores every
    column or omits the key column too."""

    def __init__(self, escalation_omits: bool = False):
        self.escalation_omits = escalation_omits
        self.primary_calls = 0
        self.escalation_calls = 0

    def assess_results(self, **kw):
        rows = kw["extraction_results"].get("event_hours") or []
        escalated = kw.get("model_id_override") == SONNET
        omit = not escalated or self.escalation_omits
        if escalated:
            self.escalation_calls += 1
        else:
            self.primary_calls += 1
        answer = [
            {col: _leaf() for col in row if not (omit and col == "hour_ref")}
            for row in rows
        ]
        return AssessmentCoreResult(
            enhanced_assessment={"event_hours": answer, "customer": _leaf()},
            parsing_succeeded=True,
            truncated=False,
            duration_seconds=0.1,
            metering={"Assessment/bedrock/model": {"outputTokens": 10}},
        )


def _run(svc, rows, **kw):
    return assess_results_batched(
        svc,
        class_label="settlement",
        extraction_results={"customer": "Example Cold Storage", "event_hours": rows},
        document_text="...",
        page_images=[],
        confidence_model_id=NOVA_LITE,
        geometry_mode="ocr_only",
        class_schema=SCHEMA,
        **kw,
    )


def test_rows_missing_a_column_are_re_asked_and_recovered_by_escalation():
    svc = OmitsKeyColumn()
    result = _run(
        svc,
        _hours(24),
        batch_size=12,
        escalation_enabled=True,
        escalation_model=SONNET,
    )
    rows = result["assessment"]["event_hours"]
    assert all(row["hour_ref"]["confidence"] == 0.9 for row in rows)
    stats = result["split_stats"]
    assert stats["rows_recovered_by_escalation"] == 24
    assert stats["unrecoverable_rows"] == 0
    assert svc.escalation_calls >= 1


def test_rows_no_model_scores_fully_are_reported_unscored():
    svc = OmitsKeyColumn(escalation_omits=True)
    result = _run(
        svc,
        _hours(24),
        batch_size=12,
        escalation_enabled=True,
        escalation_model=SONNET,
    )
    rows = result["assessment"]["event_hours"]
    assert all(
        row["hour_ref"]["confidence"] is None
        and row["hour_ref"]["confidence_reason"] == _UNASSESSED_OMITTED_COLUMN_REASON
        for row in rows
    )
    assert result["split_stats"]["unrecoverable_rows"] == 24


class RetryScoresTheGapButEchoesAnother:
    """The first answer leaves ``hour_ref`` out. Every later answer scores
    ``hour_ref`` but echoes ``counted`` as a bare value, so no single answer scores
    a whole row; together they do."""

    def __init__(self):
        self.calls = 0

    def assess_results(self, **kw):
        rows = kw["extraction_results"].get("event_hours") or []
        self.calls += 1
        if self.calls == 1:
            answer = [
                {col: _leaf() for col in row if col != "hour_ref"} for row in rows
            ]
        else:
            answer = [
                {col: (row[col] if col == "counted" else _leaf(0.8)) for col in row}
                for row in rows
            ]
        return AssessmentCoreResult(
            enhanced_assessment={"event_hours": answer, "customer": _leaf()},
            parsing_succeeded=True,
            truncated=False,
            duration_seconds=0.1,
            metering={"Assessment/bedrock/model": {"outputTokens": 10}},
        )


def test_a_partial_retry_answer_is_kept_column_by_column():
    """A retry answer that scores the omitted column while echoing another is not
    thrown away: the row keeps the first answer's scores and takes the retry's
    score for the column that was missing."""
    svc = RetryScoresTheGapButEchoesAnother()
    result = _run(svc, _hours(6), batch_size=12)
    rows = result["assessment"]["event_hours"]
    for row in rows:
        assert row["hour_ref"] == _leaf(0.8)
        assert row["counted"] == _leaf()
        assert row["credited_kw"] == _leaf()
    stats = result["split_stats"]
    assert stats["rows_recovered_by_retry"] == 6
    assert stats["unrecoverable_rows"] == 0


# --------------------------------------------------------------------------- #
# Fix 2: halving stops for the whole pass once a single row has failed
# --------------------------------------------------------------------------- #
class TruncatesAbove:
    """Truncates any primary call holding more than ``max_rows`` rows, scoring
    nothing; the escalation model scores everything it is sent."""

    def __init__(self, max_rows: int):
        self.max_rows = max_rows
        self.primary_calls: list[int] = []
        self.escalation_calls: list[int] = []
        self._lock = threading.Lock()

    def assess_results(self, **kw):
        rows = kw["extraction_results"].get("event_hours") or []
        escalated = kw.get("model_id_override") == SONNET
        with self._lock:
            (self.escalation_calls if escalated else self.primary_calls).append(
                len(rows)
            )
        if not escalated and len(rows) > self.max_rows:
            return AssessmentCoreResult(
                enhanced_assessment={"customer": _leaf()},
                parsing_succeeded=False,
                truncated=True,
                duration_seconds=0.1,
                metering={"Assessment/bedrock/model": {"outputTokens": 10000}},
            )
        return AssessmentCoreResult(
            enhanced_assessment={
                "event_hours": [{col: _leaf() for col in row} for row in rows],
                "customer": _leaf(),
            },
            parsing_succeeded=True,
            truncated=False,
            duration_seconds=0.1,
            metering={"Assessment/bedrock/model": {"outputTokens": 50}},
        )


def test_one_failed_row_stops_halving_in_every_other_batch():
    """Eight batches of eight rows, every row too large. The first batch bisects
    to its first single row (8, 4, 2, 1 rows), tries that row's sibling, and the
    two halves still pending are called once each without halving (2 and 4 rows):
    7 calls. Each other batch is called once: 14 calls in all, where halving every
    batch to single rows made 8 x 15 = 120."""
    svc = TruncatesAbove(max_rows=0)
    result = _run(svc, _hours(64), batch_size=8, max_concurrent_batches=1)
    stats = result["split_stats"]
    assert len(svc.primary_calls) == 14
    assert stats["oversized_row_fields"] == ["event_hours"]
    assert stats["halving_stopped_calls"] == 2 + 7
    rows = result["assessment"]["event_hours"]
    # The first two rows ran out on their own; every other row is unscored for the
    # stated reason, with no escalation model to send it to.
    reasons = {row["hour_ref"]["confidence_reason"] for row in rows[2:]}
    assert reasons == {_UNASSESSED_HALVING_STOPPED_REASON}
    assert stats["unrecoverable_rows"] == 64
    assert "Truncated calls not halved: 9" in format_split_stats_report(stats)


def test_the_fan_out_is_not_re_chunked_at_the_row_that_failed():
    """With concurrency the warm batch runs first. Its bisection ends on a single
    row that fails, so ``min_batch_size_used`` is 1; re-chunking the remaining
    rows at that size sent each of them in a call of its own."""
    svc = TruncatesAbove(max_rows=0)
    result = _run(svc, _hours(64), batch_size=8, max_concurrent_batches=4)
    assert len(svc.primary_calls) == 14
    assert max(svc.primary_calls[7:]) == 8
    assert result["split_stats"]["halving_stopped_calls"] == 9


def test_stopped_rows_go_to_one_escalation_round():
    svc = TruncatesAbove(max_rows=0)
    result = _run(
        svc,
        _hours(64),
        batch_size=8,
        max_concurrent_batches=4,
        escalation_enabled=True,
        escalation_model=SONNET,
        max_escalation_rounds=3,
    )
    stats = result["split_stats"]
    assert len(svc.primary_calls) == 14
    assert stats["escalation_rounds"] == 1
    assert stats["rows_recovered_by_escalation"] == 64
    assert stats["unrecoverable_rows"] == 0


def test_halving_still_runs_when_no_single_row_fails():
    """Guard against over-applying the breaker: a batch too big for the model, whose
    single rows fit, is still halved until it fits, in every batch."""
    svc = TruncatesAbove(max_rows=2)
    result = _run(svc, _hours(32), batch_size=8, max_concurrent_batches=4)
    stats = result["split_stats"]
    assert stats["halving_stopped_calls"] == 0
    assert stats["oversized_row_fields"] == []
    assert stats["unrecoverable_rows"] == 0
    assert all(
        row["hour_ref"]["confidence"] == 0.9
        for row in result["assessment"]["event_hours"]
    )


class TruncatedReplyScoresSomeColumns:
    """Every primary call truncates. A one-row call returns nothing; a longer one
    still returns its rows with ``counted`` and ``credited_kw`` scored and
    ``hour_ref`` left out, as a reply cut off after the sliced list would."""

    def __init__(self):
        self.calls: list[int] = []

    def assess_results(self, **kw):
        rows = kw["extraction_results"].get("event_hours") or []
        self.calls.append(len(rows))
        answer = (
            []
            if len(rows) == 1
            else [{col: _leaf() for col in row if col != "hour_ref"} for row in rows]
        )
        return AssessmentCoreResult(
            enhanced_assessment={"event_hours": answer, "customer": _leaf()},
            parsing_succeeded=False,
            truncated=True,
            duration_seconds=0.1,
            metering={"Assessment/bedrock/model": {"outputTokens": 10000}},
        )


def test_a_not_halved_batch_keeps_the_scores_its_reply_returned():
    """When halving stops, only padding for rows the reply did not reach is
    relabelled; a partly scored row keeps its scores, and its omitted column keeps
    its own reason."""
    svc = TruncatedReplyScoresSomeColumns()
    result = _run(svc, _hours(8), batch_size=4, max_concurrent_batches=1)
    rows = result["assessment"]["event_hours"]
    assert result["split_stats"]["halving_stopped_calls"] == 2
    # Rows 0 and 1 were each sent alone and got no reply at all.
    assert rows[0]["counted"]["confidence_reason"] == (
        "Not individually assessed (assessment returned fewer items than were "
        "extracted)."
    )
    # Rows 2-7 came from calls that were not halved: their real scores survive.
    for row in rows[2:]:
        assert row["counted"] == _leaf()
        assert row["credited_kw"] == _leaf()
        assert row["hour_ref"]["confidence"] is None
        assert row["hour_ref"]["confidence_reason"] == (
            _UNASSESSED_OMITTED_COLUMN_REASON
        )


def test_a_not_halved_batch_labels_rows_its_reply_did_not_reach():
    """A truncated reply that stops part-way through a batch that is not halved:
    the rows it never reached say why they are unscored."""

    class StopsAfterOneRow(TruncatedReplyScoresSomeColumns):
        def assess_results(self, **kw):
            core = super().assess_results(**kw)
            core.enhanced_assessment["event_hours"] = core.enhanced_assessment[
                "event_hours"
            ][:1]
            return core

    result = _run(StopsAfterOneRow(), _hours(8), batch_size=4, max_concurrent_batches=1)
    rows = result["assessment"]["event_hours"]
    assert rows[4]["counted"] == _leaf()
    for row in rows[5:]:
        assert {leaf["confidence_reason"] for leaf in row.values()} == {
            _UNASSESSED_HALVING_STOPPED_REASON
        }


def test_the_counter_survives_a_shard_merge():
    a = {"halving_stopped_calls": 3}
    b = {"halving_stopped_calls": 4}
    assert merge_split_stats(a, b)["halving_stopped_calls"] == 7
