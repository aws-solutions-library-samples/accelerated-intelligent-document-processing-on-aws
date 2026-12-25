# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A second long list must not ride every batch of the section's longest list.

``assess_results_batched`` slices a section's longest list and sends every other
field with each slice, unsliced. When one of those other fields is itself a long
list, it escapes the per-call row ceiling that keeps Amazon Nova Lite out of its
temperature-0 repetition loop (``bedrock.sizing.model_list_batch_ceiling``), and
every call re-emits it. Measured on an ExtractBench Pro settlement shard (192
``event_hours`` rows, 99 ``site_events`` rows): every call, one-row slices
included, ran past the last ``site_events`` row to the output budget, so the
splitter bisected all 64 batches down to single rows and reported an 83-character
row as too large for the model.

The fake model here behaves the way Nova Lite did: any call holding a list longer
than its 12-row ceiling loops to the budget and comes back truncated with nothing
scored; any other call scores everything it was sent.
"""

from __future__ import annotations

from typing import Any

import pytest

from idp_common.assessment.batching import (
    assess_results_batched,
    format_split_stats_report,
    merge_split_stats,
)
from idp_common.assessment.service import AssessmentCoreResult

NOVA_LITE = "us.amazon.nova-lite-v1:0"  # 10,000-token output cap, 12-row ceiling
LOOP_CEILING = 12


def _event_hours(n: int) -> list[dict[str, Any]]:
    return [
        {"hour_ref": f"TS{i:02d}-HE{i % 24}", "counted": True, "credited_kw": i * 1.5}
        for i in range(n)
    ]


def _site_events(n: int) -> list[dict[str, Any]]:
    return [{"ref": f"TS{i:02d}-20260623", "shortfall_kw": None} for i in range(n)]


def _settlement_shard() -> dict[str, Any]:
    return {
        "customer": "Example Cold Storage",
        "sites": None,
        "event_hours": _event_hours(192),
        "site_events": _site_events(99),
        "counted_site_hours": None,
    }


def _score(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _score(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_score(v) for v in value]
    return {"confidence": 0.9, "confidence_reason": "legible"}


class LoopsPastTheCeiling:
    """Truncates, scoring nothing, whenever a call holds a list longer than the
    loop ceiling; otherwise scores every field and row it was sent."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def assess_results(self, *, extraction_results, **kw):
        self.calls.append(extraction_results)
        if any(
            isinstance(v, list) and len(v) > LOOP_CEILING
            for v in extraction_results.values()
        ):
            return AssessmentCoreResult(
                enhanced_assessment={},
                parsing_succeeded=False,
                truncated=True,
                duration_seconds=65.0,
                metering={"Assessment/m": {"outputTokens": 9_700}},
            )
        return AssessmentCoreResult(
            enhanced_assessment={k: _score(v) for k, v in extraction_results.items()},
            parsing_succeeded=True,
            truncated=False,
            duration_seconds=12.0,
            metering={"Assessment/m": {"outputTokens": 1_000}},
        )

    def _resolve_confidence_escalation_model(self, class_label: str):
        return None


def _run(svc: LoopsPastTheCeiling, section: dict[str, Any]) -> dict[str, Any]:
    return assess_results_batched(
        svc,
        class_label="demand_response_settlement",
        extraction_results=section,
        document_text="...",
        page_images=[],
        batch_size=25,
        confidence_model_id=NOVA_LITE,
        geometry_mode="ocr_only",
        escalation_enabled=False,
    )


def _row_scored(row: Any) -> bool:
    return (
        isinstance(row, dict)
        and bool(row)
        and all(
            isinstance(leaf, dict) and leaf.get("confidence") == 0.9
            for leaf in row.values()
        )
    )


@pytest.mark.unit
def test_no_call_carries_a_list_past_the_ceiling_and_none_truncates():
    svc = LoopsPastTheCeiling()
    result = _run(svc, _settlement_shard())

    assert (
        max(len(v) for c in svc.calls for v in c.values() if isinstance(v, list))
        <= LOOP_CEILING
    )
    stats = result["split_stats"]
    assert stats["truncated_calls"] == 0
    assert stats["splits"] == 0
    assert stats["oversized_row_fields"] == []
    assert stats["unrecoverable_rows"] == 0
    # 99 rows in 12-row batches, then 192 rows in 12-row batches.
    assert len(svc.calls) == 9 + 16


@pytest.mark.unit
def test_every_row_of_both_lists_is_sent_once_and_scored():
    section = _settlement_shard()
    svc = LoopsPastTheCeiling()
    result = _run(svc, section)

    for name, key in (("event_hours", "hour_ref"), ("site_events", "ref")):
        sent = [r[key] for c in svc.calls for r in c.get(name) or []]
        assert sent == [r[key] for r in section[name]], name
        rows = result["assessment"][name]
        assert len(rows) == len(section[name])
        assert all(_row_scored(r) for r in rows), name
    # The longest list's batches carry no copy of the other list.
    assert not any(c.get("site_events") for c in svc.calls if c.get("event_hours"))
    # The scalars ride the batches of the scope they were grouped into only.
    assert sum("customer" in c for c in svc.calls) == 9
    assert result["assessment"]["customer"]["confidence"] == 0.9
    assert list(result["assessment"]) == list(section)


@pytest.mark.unit
def test_the_report_names_the_list_that_was_scored_on_its_own():
    svc = LoopsPastTheCeiling()
    stats = _run(svc, _settlement_shard())["split_stats"]
    assert stats["separated_lists"] == ["site_events"]
    assert stats["separate_scopes"] == 2
    report = format_split_stats_report(stats)
    assert "site_events" in report
    assert "did not leave room for one row" not in report
    merged = merge_split_stats(stats, {"separated_lists": ["sites"]})
    assert merged is not None
    assert merged["separated_lists"] == ["site_events", "sites"]


@pytest.mark.unit
def test_a_short_second_list_still_rides_every_batch():
    """A second list no longer than its own batch is cheaper sent with every
    batch than in a call of its own, which would repeat the page images."""
    section = {
        "customer": "x",
        "event_hours": _event_hours(30),
        "site_events": _site_events(5),
    }
    svc = LoopsPastTheCeiling()
    result = _run(svc, section)
    assert all(len(c["site_events"]) == 5 for c in svc.calls)
    assert result["split_stats"]["separate_scopes"] is None
    assert result["split_stats"]["separated_lists"] == []


class EchoesTheKeyColumnOnce(LoopsPastTheCeiling):
    """Answers the first call with ``hour_ref`` echoed as its value in every row,
    as Nova Lite did on whole 12-row batches, and scores everything after that."""

    def assess_results(self, *, extraction_results, **kw):
        core = super().assess_results(extraction_results=extraction_results, **kw)
        if len(self.calls) == 1 and not core.truncated:
            for row, data in zip(
                core.enhanced_assessment.get("event_hours") or [],
                extraction_results.get("event_hours") or [],
            ):
                row["hour_ref"] = data["hour_ref"]
        return core


@pytest.mark.unit
def test_a_column_answered_with_its_value_is_asked_again_and_scored():
    section = {"customer": "x", "event_hours": _event_hours(10)}
    svc = EchoesTheKeyColumnOnce()
    result = _run(svc, section)

    rows = result["assessment"]["event_hours"]
    assert all(_row_scored(r) for r in rows)
    assert len(svc.calls) == 2
    assert [r["hour_ref"] for r in svc.calls[1]["event_hours"]] == [
        r["hour_ref"] for r in section["event_hours"]
    ]
    assert result["split_stats"]["rows_recovered_by_retry"] == 10


@pytest.mark.unit
def test_a_column_answered_with_its_value_is_never_kept_as_its_assessment():
    """With no recovery call left, the column carries a null confidence and the
    reason, never the extracted value in place of a confidence object."""
    from idp_common.assessment.batching import reconcile_assessment_to_data

    data = {"event_hours": _event_hours(2)}
    assessment = {
        "event_hours": [
            {
                "hour_ref": data["event_hours"][i]["hour_ref"],
                "counted": {"confidence": 0.9},
                "credited_kw": {"confidence": 0.9},
            }
            for i in range(2)
        ]
    }
    rows = reconcile_assessment_to_data(assessment, data)["event_hours"]
    for row in rows:
        assert row["hour_ref"]["confidence"] is None
        assert "bare value" in row["hour_ref"]["confidence_reason"]
        assert row["counted"] == {"confidence": 0.9}


@pytest.mark.unit
def test_a_column_answered_with_null_is_marked_unscored_too():
    from idp_common.assessment.batching import reconcile_assessment_to_data

    data = {"event_hours": _event_hours(1)}
    assessment = {
        "event_hours": [
            {"hour_ref": None, "counted": {"confidence": 0.9}, "credited_kw": None}
        ]
    }
    row = reconcile_assessment_to_data(assessment, data)["event_hours"][0]
    assert row["hour_ref"]["confidence"] is None
    assert row["credited_kw"]["confidence"] is None
    assert row["counted"] == {"confidence": 0.9}


@pytest.mark.unit
def test_a_pinned_batch_size_of_one_does_not_separate_a_short_list():
    """The threshold is the model's capacity, not the operator's ceiling."""
    section = {
        "customer": "x",
        "event_hours": _event_hours(4),
        "site_events": _site_events(3),
    }
    svc = LoopsPastTheCeiling()
    result = assess_results_batched(
        svc,
        class_label="demand_response_settlement",
        extraction_results=section,
        document_text="...",
        page_images=[],
        batch_size=1,
        confidence_model_id=NOVA_LITE,
        geometry_mode="ocr_only",
        escalation_enabled=False,
    )
    assert result["split_stats"]["separated_lists"] == []
    assert all(len(c["site_events"]) == 3 for c in svc.calls)


@pytest.mark.unit
def test_a_long_list_of_opaque_rows_is_batched_without_the_value_sizer(monkeypatch):
    """Sizing a list of strings takes the opaque-row path, which imports the
    extraction package. The probe counts such a list at one leaf a row instead,
    and still gives a long one batches of its own."""
    from idp_common.assessment import batching as mod

    sized: list[Any] = []
    real = mod.compute_token_aware_batch_size

    def recording(model_id, rows, geometry_mode, configured, **kw):
        # The probe asks with no ceiling (0); the notes scope's own batching,
        # which sizes it as its sliced list like any section, asks with 25.
        if configured == 0:
            sized.append(rows)
        return real(model_id, rows, geometry_mode, configured, **kw)

    monkeypatch.setattr(mod, "compute_token_aware_batch_size", recording)
    notes = [f"note {i}" for i in range(60)]
    section = {"customer": "x", "event_hours": _event_hours(200), "notes": notes}
    svc = LoopsPastTheCeiling()
    result = assess_results_batched(
        svc,
        class_label="demand_response_settlement",
        extraction_results=section,
        document_text="...",
        page_images=[],
        batch_size=25,
        confidence_model_id=NOVA_LITE,
        geometry_mode="ocr_only",
        escalation_enabled=False,
    )
    assert not any(rows is notes for rows in sized)
    assert result["split_stats"]["separated_lists"] == ["notes"]
    assert result["split_stats"]["truncated_calls"] == 0
