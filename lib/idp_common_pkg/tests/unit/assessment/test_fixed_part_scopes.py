# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A section whose fixed part does not fit beside one row of its list (#2805).

``assess_results_batched`` slices a section's longest list and sends every other
field (the fixed part) with each slice. When the fixed part alone left no room for
one row under the confidence model's output cap, sizing clamped the batch to one
row and the batcher sent one call per row, every one of which carried the fixed
part and truncated at the cap. Sizing now says "does not fit" and the batcher
scores the fixed part in groups that fit and the list on its own.

The fake confidence model here truncates exactly when a call's output, counted
with this file's own leaf counter, exceeds the cap, so a call planned to truncate
shows up as a truncated call rather than as a clean one.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from idp_common.assessment import batching as mod
from idp_common.assessment.batching import (
    _UNASSESSED_DEADLINE_REASON,
    assess_results_batched,
    format_split_stats_report,
)
from idp_common.assessment.service import AssessmentCoreResult
from idp_common.bedrock.sizing import (
    CONFIDENCE_DOES_NOT_FIT,
    confidence_fixed_part_fits,
    confidence_rows_for_per_row_tokens,
    confidence_rows_per_call,
    partition_confidence_fields,
)

NOVA_LITE = "us.amazon.nova-lite-v1:0"  # 10,000-token output cap, 12-row ceiling
NOVA_PRO = "us.amazon.nova-pro-v1:0"  # 10,000-token output cap, no row ceiling
CAP = 10_000
PER_CELL = 40  # ocr_only
OVERHEAD = 1_500


def _leaves(node: Any) -> int:
    """Confidence leaves a correct answer emits, counted independently of the
    module under test: one per scalar, recursing through groups and lists."""
    if isinstance(node, dict):
        return sum(_leaves(v) for v in node.values())
    if isinstance(node, list):
        return sum(_leaves(v) for v in node)
    return 1


def _rows(prefix: str, n: int, cols: int) -> list[dict[str, str]]:
    return [
        {"id": f"{prefix}{i}", **{f"c{j}": f"{prefix}{i}-{j}" for j in range(cols - 1)}}
        for i in range(n)
    ]


def _grant_award_section() -> dict[str, Any]:
    """The shape reported in #2805: about 25 scalars, 3 objects and 3 lists, the
    longest (``budget``, 13 rows of 4 columns, 160 tokens a row) being the one
    sliced. Everything else is 10,120 estimated tokens, more than the cap."""
    section: dict[str, Any] = {f"S{i}": f"scalar {i}" for i in range(25)}  # 1,000
    for name in ("applicant", "program", "award"):
        section[name] = {f"{name}_{j}": f"v{j}" for j in range(20)}  # 800 each
    section["terms"] = _rows("t", 12, 10)  # 4,800
    section["history"] = _rows("h", 6, 8)  # 1,920
    section["budget"] = _rows("b", 13, 4)  # sliced
    return section


def _score(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _score(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_score(v) for v in value]
    return {"confidence": 0.9, "confidence_reason": "legible"}


class CapHonestModel:
    """Scores everything it is sent, unless the answer would not fit the cap, in
    which case it truncates and scores nothing (as a real truncation does)."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def assess_results(self, *, extraction_results, **kw):
        self.calls.append(extraction_results)
        if _leaves(extraction_results) * PER_CELL + OVERHEAD > CAP:
            return AssessmentCoreResult(
                enhanced_assessment={},
                parsing_succeeded=False,
                truncated=True,
                duration_seconds=1.0,
                metering={"Assessment/m": {"outputTokens": CAP}},
            )
        return AssessmentCoreResult(
            enhanced_assessment={k: _score(v) for k, v in extraction_results.items()},
            parsing_succeeded=True,
            truncated=False,
            duration_seconds=1.0,
            metering={"Assessment/m": {"outputTokens": 100}},
        )

    def _resolve_confidence_escalation_model(self, class_label: str):
        return None


def _run(svc: CapHonestModel, section: dict[str, Any], **kw: Any) -> dict[str, Any]:
    return assess_results_batched(
        svc,
        class_label="GrantAward",
        extraction_results=section,
        document_text="...",
        page_images=[],
        batch_size=0,
        confidence_model_id=NOVA_LITE,
        geometry_mode="ocr_only",
        escalation_enabled=False,
        **kw,
    )


def _all_leaves(node: Any) -> list[Any]:
    if isinstance(node, dict) and "confidence" in node:
        return [node]
    if isinstance(node, dict):
        return [leaf for v in node.values() for leaf in _all_leaves(v)]
    if isinstance(node, list):
        return [leaf for v in node for leaf in _all_leaves(v)]
    return []


# --------------------------------------------------------------------------- #
# Sizing
# --------------------------------------------------------------------------- #
@pytest.mark.unit
def test_does_not_fit_is_exactly_one_row_past_the_cap():
    """The boundary is the estimate of a one-row call: fixed + row + overhead."""
    fits = CAP - OVERHEAD - 160
    assert confidence_fixed_part_fits(CAP, 160, fits)
    assert not confidence_fixed_part_fits(CAP, 160, fits + 1)
    assert confidence_rows_for_per_row_tokens(CAP, 160, fixed_tokens=fits) == 1
    assert (
        confidence_rows_for_per_row_tokens(CAP, 160, fixed_tokens=fits + 1)
        == CONFIDENCE_DOES_NOT_FIT
    )
    # A pinned ceiling of one row does not make the fixed part smaller.
    assert (
        confidence_rows_for_per_row_tokens(CAP, 160, ceiling=1, fixed_tokens=fits + 1)
        == CONFIDENCE_DOES_NOT_FIT
    )
    # No fixed part: the result is still never below one row.
    assert confidence_rows_for_per_row_tokens(CAP, 50_000) == 1
    assert confidence_rows_for_per_row_tokens(CAP, 50_000, fixed_tokens=0) == 1


@pytest.mark.unit
def test_the_family_ceiling_does_not_turn_does_not_fit_into_one_row():
    assert (
        confidence_rows_per_call(
            CAP, 4, "ocr_only", model_id=NOVA_LITE, fixed_tokens=CAP
        )
        == CONFIDENCE_DOES_NOT_FIT
    )
    assert confidence_rows_per_call(CAP, 4, "ocr_only", model_id=NOVA_LITE) == 12


@pytest.mark.unit
def test_partition_places_every_field_once_in_order_and_each_group_fits():
    section = _grant_award_section()
    fixed = {k: v for k, v in section.items() if k != "budget"}
    groups = partition_confidence_fields(fixed, CAP, "ocr_only")
    flat = [k for g in groups for k in g]
    assert flat == list(fixed)
    for group in groups:
        assert sum(_leaves(fixed[k]) for k in group) * PER_CELL + OVERHEAD <= CAP
    # 1,000 + 3 x 800 + 4,800 = 8,200 fits the 8,500 left after the overhead;
    # history's 1,920 does not fit beside it.
    assert groups == [
        [*(f"S{i}" for i in range(25)), "applicant", "program", "award", "terms"],
        ["history"],
    ]


@pytest.mark.unit
def test_partition_leaves_room_for_the_per_call_overhead():
    """212 scalars are 8,480 tokens, which fits the 8,500 the overhead leaves; 213
    are 8,520, which fits the bare cap but not a call, so they take two groups."""
    assert (
        len(
            partition_confidence_fields(
                {f"S{i}": "v" for i in range(212)}, CAP, "ocr_only"
            )
        )
        == 1
    )
    groups = partition_confidence_fields(
        {f"S{i}": "v" for i in range(213)}, CAP, "ocr_only"
    )
    assert [len(g) for g in groups] == [212, 1]


@pytest.mark.unit
def test_partition_gives_a_field_too_large_for_one_call_a_group_of_its_own():
    fields = {"a": "x", "huge": {f"k{i}": "v" for i in range(300)}, "b": "y"}
    assert partition_confidence_fields(fields, CAP, "ocr_only") == [
        ["a"],
        ["huge"],
        ["b"],
    ]


# --------------------------------------------------------------------------- #
# The batcher
# --------------------------------------------------------------------------- #
@pytest.mark.unit
def test_the_reported_section_makes_four_calls_and_none_truncates():
    """Before #2805 this section made 13 one-row calls for ``budget``, each
    carrying the 10,120-token fixed part, and every one truncated. Now: one call
    for the scalars, objects and ``terms``; one for ``history``; and ``budget``
    alone in two batches (12 rows, Nova Lite's ceiling, then 1)."""
    section = _grant_award_section()
    svc = CapHonestModel()
    result = _run(svc, section)

    assert len(svc.calls) == 4
    assert [sorted(c) for c in svc.calls] == [
        sorted(
            [*(f"S{i}" for i in range(25)), "applicant", "program", "award", "terms"]
        ),
        ["history"],
        ["budget"],
        ["budget"],
    ]
    assert [len(c["budget"]) for c in svc.calls if "budget" in c] == [12, 1]
    stats = result["split_stats"]
    assert stats["truncated_calls"] == 0
    assert stats["separate_scopes"] == 3
    assert stats["unrecoverable_rows"] == 0
    assert stats["unrecoverable_fields"] == 0
    assert "3 separate scopes" in format_split_stats_report({**stats, "splits": 1})


@pytest.mark.unit
def test_every_field_and_row_is_sent_once_and_scored():
    section = _grant_award_section()
    svc = CapHonestModel()
    result = _run(svc, section)

    sent_fields = [k for c in svc.calls for k in c if not isinstance(c[k], list)]
    assert sorted(sent_fields) == sorted(
        k for k, v in section.items() if not isinstance(v, list)
    )
    for name in ("budget", "terms", "history"):
        sent_ids = [r["id"] for c in svc.calls for r in c.get(name, [])]
        assert sent_ids == [r["id"] for r in section[name]], name

    assessment = result["assessment"]
    assert list(assessment) == list(section)
    assert _leaves(section) == len(_all_leaves(assessment))
    assert all(leaf["confidence"] == 0.9 for leaf in _all_leaves(assessment))
    assert result["parsing_succeeded"] is True


@pytest.mark.unit
def test_a_section_that_fits_is_scored_the_ordinary_way():
    """A small fixed part leaves the batching unchanged: one scope, every batch
    carrying the fixed part, no ``separate_scopes``."""
    section = {"S0": "x", "budget": _rows("b", 30, 4)}
    svc = CapHonestModel()
    result = _run(svc, section)
    assert [len(c["budget"]) for c in svc.calls] == [12, 12, 6]
    assert all("S0" in c for c in svc.calls)
    assert result["split_stats"]["separate_scopes"] is None


@pytest.mark.unit
def test_a_scope_inside_a_scope_is_split_again_and_terminates():
    """A group can fit as a whole and still not fit as batches. ``notes`` is a
    list of long strings: one leaf an item when the group is packed (5 x 40), but
    sized per row from its value length (about 400 tokens a row). Packed, the
    205 scalars and ``notes`` fit one call (8,400 of 8,500); batched, the scalars
    leave no room for one 400-token row, so that group is split again."""
    section: dict[str, Any] = {f"S{i}": "v" for i in range(205)}  # 8,200
    section["notes"] = ["x" * 200] * 5
    section["budget"] = _rows("b", 20, 4)
    svc = CapHonestModel()
    result = _run(svc, section)
    assert [sorted(c) for c in svc.calls] == [
        sorted(f"S{i}" for i in range(205)),
        ["notes"],
        ["budget"],
        ["budget"],
    ]
    assert not any(_leaves(c) * PER_CELL + OVERHEAD > CAP for c in svc.calls), (
        "a call was planned past the cap"
    )
    assert result["split_stats"]["truncated_calls"] == 0
    assert result["split_stats"]["separate_scopes"] == 3
    assert all(leaf["confidence"] == 0.9 for leaf in _all_leaves(result["assessment"]))
    assert _leaves(section) == len(_all_leaves(result["assessment"]))


@pytest.mark.unit
def test_no_time_for_any_scope_scores_nothing_and_says_why():
    section = _grant_award_section()
    svc = CapHonestModel()
    result = _run(svc, section, deadline_epoch=0.0)
    assert svc.calls == []
    stats = result["split_stats"]
    assert stats["deadline_reached"] is True
    assert stats["unrecoverable_rows"] == 13 + 12 + 6
    leaves = _all_leaves(result["assessment"])
    assert leaves and all(leaf["confidence"] is None for leaf in leaves)
    assert all(
        leaf["confidence_reason"] == _UNASSESSED_DEADLINE_REASON for leaf in leaves
    )


@pytest.mark.unit
def test_a_deadline_after_the_first_scope_leaves_a_scored_prefix(monkeypatch):
    section = _grant_award_section()
    svc = CapHonestModel()
    monkeypatch.setattr(mod, "_deadline_allows", lambda *_a: not svc.calls)
    result = _run(svc, section, deadline_epoch=1.0)
    assert len(svc.calls) == 1
    assessment = result["assessment"]
    assert assessment["S0"]["confidence"] == 0.9
    assert all(r["c0"]["confidence"] == 0.9 for r in assessment["terms"])
    for name in ("history", "budget"):
        assert all(
            r["c0"]["confidence"] is None
            and r["c0"]["confidence_reason"] == _UNASSESSED_DEADLINE_REASON
            for r in assessment[name]
        ), name
    assert result["split_stats"]["deadline_reached"] is True
    assert result["split_stats"]["unrecoverable_rows"] == 13 + 6


class _FakeClock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def time(self) -> float:
        return self.now


class SlowCapHonestModel(CapHonestModel):
    """Every call takes 60 seconds of fake clock time."""

    def __init__(self, clock: _FakeClock) -> None:
        super().__init__()
        self.clock = clock

    def assess_results(self, **kw):
        self.clock.now += 60.0
        return super().assess_results(**kw)


@pytest.mark.unit
def test_the_next_scope_is_priced_at_one_call_not_at_the_last_scope(monkeypatch):
    """The first scope (25 scalars and a 60-row list) takes five 60-second calls.
    With 250 seconds left beyond the reserve when ``budget`` comes up, the next
    call fits, so ``budget`` must start and score a prefix of four 12-row batches.
    Priced at the whole previous scope (300 s), it scored none of its rows."""
    clock = _FakeClock()
    monkeypatch.setattr(mod, "time", SimpleNamespace(time=clock.time))
    section: dict[str, Any] = {f"S{i}": "v" for i in range(25)}  # 1,000
    section["items"] = _rows("i", 60, 2)  # 4,800, sliced at 12: five calls
    section["terms"] = {f"t{j}": "v" for j in range(70)}  # 2,800: its own scope
    section["budget"] = _rows("b", 70, 4)
    svc = SlowCapHonestModel(clock)
    deadline = clock.now + mod._DEADLINE_SAFETY_RESERVE_SECONDS + 300 + 60 + 250
    result = _run(svc, section, deadline_epoch=deadline)

    assert [len(c["budget"]) for c in svc.calls if "budget" in c] == [12, 12, 12, 12]
    rows = result["assessment"]["budget"]
    assert all(r["c0"]["confidence"] == 0.9 for r in rows[:48])
    assert all(
        r["c0"]["confidence"] is None
        and r["c0"]["confidence_reason"] == _UNASSESSED_DEADLINE_REASON
        for r in rows[48:]
    )
    assert result["split_stats"]["deadline_reached"] is True


class InventsKeys(CapHonestModel):
    """Also answers about a field it was not asked about, with a low score."""

    def assess_results(self, *, extraction_results, **kw):
        core = super().assess_results(extraction_results=extraction_results, **kw)
        if "S0" not in extraction_results and core.enhanced_assessment:
            core.enhanced_assessment["S0"] = {"confidence": 0.1}
        return core


@pytest.mark.unit
def test_a_scope_cannot_overwrite_a_field_another_scope_scored():
    """A model can return keys it was not asked about. Only a scope's own fields
    are taken from its answer, so a later scope cannot overwrite S0's real score."""
    svc = InventsKeys()
    result = _run(svc, _grant_award_section())
    assert sum("S0" in c for c in svc.calls) == 1
    assert result["assessment"]["S0"]["confidence"] == 0.9


class PrimaryNeverScoresRows(CapHonestModel):
    """The primary model drops every row; the escalation model scores them."""

    def __init__(self, escalation_model: str) -> None:
        super().__init__()
        self.escalation_model = escalation_model
        self.escalation_rows: list[int] = []

    def assess_results(self, *, extraction_results, model_id_override=None, **kw):
        if model_id_override == self.escalation_model:
            self.escalation_rows.append(len(extraction_results.get("budget", [])))
            return super().assess_results(extraction_results=extraction_results, **kw)
        core = super().assess_results(extraction_results=extraction_results, **kw)
        core.enhanced_assessment.pop("budget", None)
        return core

    def _resolve_confidence_escalation_model(self, class_label: str):
        return self.escalation_model


@pytest.mark.unit
def test_a_smaller_cap_escalation_model_keeps_the_one_row_floor():
    """Nova Pro fits 170 scalars beside a row; Claude 3 Haiku (8,192) does not.
    The escalation batch keeps the one-row floor rather than falling back to the
    primary model's 14-row batch, which would plan escalation calls past its cap."""
    haiku = "us.anthropic.claude-3-haiku-20240307-v1:0"
    section: dict[str, Any] = {f"S{i}": "v" for i in range(170)}  # 6,800
    section["budget"] = _rows("b", 20, 3)
    svc = PrimaryNeverScoresRows(haiku)
    assess_results_batched(
        svc,
        class_label="GrantAward",
        extraction_results=section,
        document_text="...",
        page_images=[],
        batch_size=0,
        confidence_model_id=NOVA_PRO,
        geometry_mode="ocr_only",
        escalation_enabled=True,
        escalation_model=haiku,
        max_escalation_rounds=1,
    )
    assert svc.escalation_rows and set(svc.escalation_rows) == {1}
