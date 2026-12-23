# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Token-aware confidence list-batch sizing.

These tests exist because a wrong value here has already cost a document: a
simple-mode run extracted all 800 rows of a transaction list, then the Assessment
step truncated on a 25-row batch, the recovery ladder bisected, and Step Functions
retried the 900-second Lambda five times (~6,200s) before the document ended
ABORTED.

The central property under test is that there is NO correct constant. The batch
size that fits one confidence call is a function of its inputs — the confidence
model's output cap, the row's width in confidence leaves, whether the geometry mode
adds a per-cell bounding box, and the output of the fields every batch repeats — so any fixed number is right for one shape and wrong for
the rest. ``extraction.confidence.list_batch_size`` is therefore a CEILING on the
derivation, never a target.

Deliberately NOT changed here: the shipped default stays 25. Defaulting it to 0
would be written into ``Config#default`` on every stack update, and every release
up to and including v0.6.7 rejects 0 (``gt=0``) — which wedges a rollback the same
way an empty pricing block did. Adopting a derived-by-default ceiling needs its own
change, with a live upgrade test.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from idp_common.assessment.batching import (
    compute_token_aware_batch_size,
    count_row_columns,
)
from idp_common.bedrock.sizing import (
    _ABS_MAX_LIST_BATCH,
    _CONFIDENCE_OUTPUT_OVERHEAD_TOKENS,
    CONFIDENCE_DOES_NOT_FIT,
    confidence_leaf_count,
    confidence_per_row_tokens,
    confidence_rows_per_call,
    partition_confidence_fields,
)

NOVA_LITE = "us.amazon.nova-lite-v1:0"
NOVA_PRO = "us.amazon.nova-pro-v1:0"  # 10,000-token output cap
SONNET5_1M = "us.anthropic.claude-sonnet-5:1m"  # 128,000-token output cap
CLAUDE3 = "us.anthropic.claude-3-haiku-20240307-v1:0"  # 8,192-token output cap


def _row(n_cols: int) -> dict[str, str]:
    return {f"Column{i}": "value" for i in range(n_cols)}


# ---------------------------------------------------------------------------
# The arithmetic: floor(cap * 0.5 / (cols * 40 * bbox_mult)), capped at 50
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    ("cap", "cols", "geometry", "expected"),
    [
        # Nova Lite (10,000). Bounding boxes triple the per-cell cost.
        (10_000, 1, "llm_grounded", 41),
        (10_000, 3, "llm_grounded", 13),
        (10_000, 6, "llm_grounded", 6),
        (10_000, 8, "llm_grounded", 5),
        # Same model without bounding boxes: three times as many rows fit.
        (10_000, 3, "ocr_only", 41),
        (10_000, 8, "ocr_only", 15),
        # A smaller cap shrinks everything.
        (8_192, 3, "llm_grounded", 11),
        # A large cap hits the reliability ceiling, not the token math.
        (128_000, 3, "llm_grounded", _ABS_MAX_LIST_BATCH),
    ],
)
def test_rows_per_call_arithmetic(cap, cols, geometry, expected):
    """Pins the derived value for each (cap, columns, geometry) combination.

    The spread in this table IS the point: 41 rows and 5 rows are both correct
    answers for the same model, so neither the historical pinned default of 25 nor
    the historical derived value of 50 can be right for both.
    """
    assert confidence_rows_per_call(cap, cols, geometry) == expected


@pytest.mark.unit
def test_no_single_constant_satisfies_the_table():
    """Guards the reasoning, not just the numbers: assert that the correct value
    genuinely varies, so a future 'simplification' back to a constant fails."""
    values = {
        confidence_rows_per_call(10_000, cols, "llm_grounded") for cols in (1, 3, 6, 8)
    }
    assert len(values) > 1


# ---------------------------------------------------------------------------
# Column counting across rows, not off row 0
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_column_count_uses_the_widest_row_not_the_first():
    """Extraction does not guarantee uniform rows. Measuring only ``rows[0]``
    under-counts the width, which INFLATES the batch — the direction that
    truncates. A narrow first row must not shrink the measured width."""
    rows = [{"Date": "2024-01-05"}] + [_row(3) for _ in range(9)]
    assert count_row_columns(rows) == 3
    # Nova PRO shares Nova Lite's 10,000 cap but has no measured loop ceiling, so
    # the token math is visible: 3 bbox columns -> 13.
    assert compute_token_aware_batch_size(NOVA_PRO, rows, "llm_grounded", 25) == 13


@pytest.mark.unit
def test_null_values_still_count_as_columns():
    """A null cell still emits a confidence leaf, so it must not reduce the count."""
    assert count_row_columns([{"A": None, "B": None, "C": None}]) == 3


@pytest.mark.unit
def test_nested_values_are_counted_leaf_by_leaf():
    """A nested group emits one confidence leaf per scalar inside it, and a nested
    list one per item, so they count toward the row's width rather than being
    dropped: 1 scalar + a 1-leaf group + a 2-item list = 4."""
    assert count_row_columns([{"A": "x", "B": {"nested": 1}, "C": [1, 2]}]) == 4


@pytest.mark.unit
def test_bare_dict_is_accepted_as_a_single_row():
    """Back-compat: callers used to pass one row."""
    assert count_row_columns(_row(4)) == 4
    assert compute_token_aware_batch_size(
        NOVA_LITE, _row(3), "llm_grounded", 25
    ) == compute_token_aware_batch_size(NOVA_LITE, [_row(3)], "llm_grounded", 25)


@pytest.mark.unit
def test_opaque_scalar_rows_are_floored_at_one_confidence_leaf():
    """For non-dict rows the width cannot be counted, so the estimate falls back to
    value length x8. ``json.dumps("Robert Smith")`` is ~3 tokens, predicting ~24
    output tokens for a row that really emits 40-120 — about 5x optimistic, and
    optimism here means a batch that truncates. The estimate is floored at the cost
    of one confidence leaf so a list of short strings cannot reach the ceiling."""
    short = ["Robert Smith"] * 200
    bbox = compute_token_aware_batch_size(CLAUDE3, short, "llm_grounded", 25)
    plain = compute_token_aware_batch_size(CLAUDE3, short, "ocr_only", 25)
    # Floored at 1 column: 8,192 x 0.5 / (1 x 40 x 3) = 34 -> ceiling 25 binds;
    # without bbox 8,192 x 0.5 / 40 = 102 -> ceiling 25 binds. The floor's job is to
    # stop the x8 estimate producing something ABOVE these.
    assert bbox <= 25 and plain <= 25
    assert bbox <= plain
    # Monotonic: a longer scalar must not yield a LARGER batch than a short one.
    longer = ["Robert Smith " * 40] * 200
    assert compute_token_aware_batch_size(
        CLAUDE3, longer, "llm_grounded", 25
    ) <= compute_token_aware_batch_size(CLAUDE3, short, "llm_grounded", 25)


@pytest.mark.unit
def test_column_count_scans_every_row_not_a_window():
    """There is no sampling window. A window would move the row-0 bug to the first N
    rows: an 800-row statement whose first 25 rows are narrow would still be sized as
    if the whole list were narrow."""
    rows = [{"Date": "x"}] * 25 + [_row(10)] * 775
    assert count_row_columns(rows) == 10
    # Sized for 10 columns (12), not for 1 column (which would reach the ceiling).
    assert compute_token_aware_batch_size(NOVA_LITE, rows, "ocr_only", 25) == 12


@pytest.mark.unit
def test_non_dict_rows_report_no_countable_columns():
    assert count_row_columns(["a", "b"]) is None
    assert count_row_columns(None) is None
    assert count_row_columns([]) is None


# ---------------------------------------------------------------------------
# The configured value is a ceiling, and 0 means "no ceiling"
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_configured_value_is_a_ceiling_never_a_target():
    """A ceiling BELOW the derived size wins; the derivation never grows past it."""
    rows = [_row(3) for _ in range(40)]
    # ocr_only 3-column derives 41, which is above the shipped ceiling of 25, so the
    # ceiling binds and the batch stays at 25 rather than growing (Nova Pro: same
    # 10,000 cap, no measured loop ceiling).
    assert confidence_rows_per_call(10_000, 3, "ocr_only") == 41
    assert compute_token_aware_batch_size(NOVA_PRO, rows, "ocr_only", 25) == 25
    # With bounding boxes the derivation (13) is below the ceiling and wins.
    assert compute_token_aware_batch_size(NOVA_PRO, rows, "llm_grounded", 25) == 13


@pytest.mark.unit
def test_nova_lite_never_exceeds_its_measured_loop_ceiling():
    """Nova Lite at temperature 0 looped the same row object to its 10,000-token cap
    on every 25-row batch (4/4 offline replays, 4/4 live), while 13 rows looped 1/5
    and 8 rows 0/8. The token math says 41 for this shape, so the family ceiling
    (12) binds — under the derivation AND under the operator's ceiling."""
    rows = [_row(3) for _ in range(40)]
    assert compute_token_aware_batch_size(NOVA_LITE, rows, "ocr_only", 25) == 12
    assert compute_token_aware_batch_size(NOVA_LITE, rows, "ocr_only", 50) == 12
    assert compute_token_aware_batch_size(NOVA_LITE, rows, "ocr_only", 0) == 12
    # a LOWER operator ceiling still wins
    assert compute_token_aware_batch_size(NOVA_LITE, rows, "ocr_only", 8) == 8
    # the token math still binds when it is smaller than the family ceiling
    assert (
        compute_token_aware_batch_size(
            NOVA_LITE, [_row(8) for _ in range(40)], "llm_grounded", 25
        )
        == 5
    )
    # nova-micro shares the ceiling; the scalar-row fallback path applies it too
    assert (
        compute_token_aware_batch_size(
            "us.amazon.nova-micro-v1:0", rows, "ocr_only", 25
        )
        == 12
    )
    assert compute_token_aware_batch_size(NOVA_LITE, ["x"] * 40, "ocr_only", 50) == 12


@pytest.mark.unit
def test_unmeasured_families_have_no_loop_ceiling():
    from idp_common.bedrock.sizing import model_list_batch_ceiling

    assert model_list_batch_ceiling(NOVA_LITE) == 12
    assert model_list_batch_ceiling("us.amazon.nova-micro-v1:0") == 12
    assert model_list_batch_ceiling(NOVA_PRO) is None
    assert model_list_batch_ceiling("us.amazon.nova-2-lite-v1:0") is None
    assert model_list_batch_ceiling(SONNET5_1M) is None
    assert model_list_batch_ceiling(None) is None


@pytest.mark.unit
def test_explicit_ceiling_above_the_reliability_cap_is_honoured():
    """``_ABS_MAX_LIST_BATCH`` bounds what the SYSTEM picks when auto-deriving, not
    what an operator asked for. Clamping a deliberate pin of 75 down to 50 would be
    a silent regression against the behaviour earlier releases shipped."""
    rows = [_row(1) for _ in range(200)]
    assert compute_token_aware_batch_size(SONNET5_1M, rows, "ocr_only", 75) == 75


@pytest.mark.unit
def test_no_ceiling_falls_back_to_the_reliability_cap():
    """With no ceiling supplied the reliability cap is the only bound."""
    rows = [_row(1) for _ in range(200)]
    assert (
        compute_token_aware_batch_size(SONNET5_1M, rows, "ocr_only", 0)
        == _ABS_MAX_LIST_BATCH
    )


@pytest.mark.unit
@pytest.mark.parametrize("ceiling", [0, 1, 25, 50, 1000])
def test_result_is_always_at_least_one(ceiling):
    """A zero batch size would make the caller's row slicing step by zero."""
    rows = [_row(30) for _ in range(5)]
    assert compute_token_aware_batch_size(NOVA_LITE, rows, "llm_grounded", ceiling) >= 1


@pytest.mark.unit
@pytest.mark.parametrize(
    ("cols", "geometry"),
    [
        (130, "ocr_only"),  # 130 x 40 = 5,200 > 10,000 x 0.5
        (42, "llm_grounded"),  # 42 x 40 x 3 = 5,040 > 10,000 x 0.5
        (400, "ocr_only"),
    ],
)
def test_floor_engages_when_a_single_row_exceeds_the_output_budget(cols, geometry):
    """The ``max(_MIN_LIST_BATCH, ...)`` floor is only reachable when ONE row costs
    more than the whole output budget, which needs ~42 columns with bounding boxes or
    ~126 without. Narrower rows derive >= 1 anyway, so a test using them cannot fail
    if the floor is deleted — verified by mutation. Extracted rows this wide exist
    (wide forms, multi-instance records), so this is the case that pins it."""
    rows = [_row(cols) for _ in range(4)]
    raw = int(10_000 * 0.5 // confidence_per_row_tokens(cols, geometry))
    assert raw == 0, "test input no longer exercises the floor"
    assert compute_token_aware_batch_size(NOVA_LITE, rows, geometry, 25) == 1


@pytest.mark.unit
def test_ceiling_of_one_is_respected():
    assert compute_token_aware_batch_size(SONNET5_1M, [_row(2)], "ocr_only", 1) == 1


# ---------------------------------------------------------------------------
# Unknown model / unmeasurable rows must be conservative, not permissive
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_unknown_model_sizes_conservatively_rather_than_trusting_the_ceiling():
    """Previously an unresolvable output cap returned ``configured_batch_size``
    unchanged, which is how a permissive default reached a small-cap model. It must
    now derive from the conservative fallback cap instead."""
    rows = [_row(3) for _ in range(40)]
    result = compute_token_aware_batch_size(
        "some.unknown.model-v9:0", rows, "llm_grounded", 25
    )
    assert result < 25
    assert result >= 1


@pytest.mark.unit
def test_missing_model_id_sizes_conservatively():
    rows = [_row(3) for _ in range(40)]
    assert compute_token_aware_batch_size(None, rows, "llm_grounded", 25) < 25
    assert compute_token_aware_batch_size("", rows, "llm_grounded", 25) < 25


@pytest.mark.unit
def test_no_rows_still_yields_a_usable_size():
    """``assess_results_batched`` sizes before it knows there are rows; a 0 here
    would make the row slicing step by zero."""
    assert compute_token_aware_batch_size(NOVA_LITE, None, "llm_grounded", 0) >= 1


# ---------------------------------------------------------------------------
# Model comparison
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_bigger_output_cap_allows_a_bigger_batch():
    rows = [_row(8) for _ in range(40)]
    small = compute_token_aware_batch_size(CLAUDE3, rows, "llm_grounded", 0)
    large = compute_token_aware_batch_size(SONNET5_1M, rows, "llm_grounded", 0)
    assert large > small


@pytest.mark.unit
def test_reliability_ceiling_binds_on_a_huge_output_model():
    """The absolute ceiling is retained deliberately: models under-enumerate very
    long lists regardless of whether the tokens fit."""
    rows = [_row(2) for _ in range(200)]
    assert (
        compute_token_aware_batch_size(SONNET5_1M, rows, "ocr_only", 0)
        == _ABS_MAX_LIST_BATCH
    )


# ---------------------------------------------------------------------------
# What one batched call actually carries: nested row leaves, and the fixed part
# ---------------------------------------------------------------------------
#
# The shapes below are DERIVED from the shipped config_library schemas rather than
# hand-written, so the tests cover the rows real classes produce. Every slice call
# carries the sliced rows PLUS everything else in the section (scalars, groups and
# every other list, unsliced), so the planned call is "that, with the sliced list
# replaced by ``batch`` rows".

_CONFIG_LIBRARY = Path(__file__).resolve().parents[5] / "config_library"


def _deref(node: Any, root: dict[str, Any]) -> dict[str, Any]:
    from idp_common.config.schema_utils import deref_schema

    return deref_schema(node, root) if isinstance(node, dict) else {}


def _instance(node: Any, root: dict[str, Any]) -> Any:
    """A fully populated instance of a schema node: every property present, one
    item per array, a short string per scalar."""
    node = _deref(node, root)
    if node.get("type") == "object":
        return {
            k: _instance(v, root) for k, v in (node.get("properties") or {}).items()
        }
    if node.get("type") == "array":
        return [_instance(node.get("items"), root)]
    return "x" * 12


def _sections_with_object_lists() -> list[tuple[str, str, dict[str, Any]]]:
    """(label, sliced list key, section instance) for every list of objects in
    every class of every shipped preset."""
    out: list[tuple[str, str, dict[str, Any]]] = []
    for path in sorted(_CONFIG_LIBRARY.glob("**/config.yaml")):
        cfg = yaml.safe_load(path.read_text())
        for cls in (cfg or {}).get("classes") or []:
            doc = _instance(cls, cls)
            if not isinstance(doc, dict):
                continue
            for key, value in doc.items():
                if not (isinstance(value, list) and isinstance(value[0], dict)):
                    continue
                label = (
                    f"{path.parent.relative_to(_CONFIG_LIBRARY)}:{cls.get('$id')}.{key}"
                )
                out.append((label, key, doc))
    return out


_SECTIONS = _sections_with_object_lists()


def _section(label: str) -> tuple[str, dict[str, Any]]:
    matches = [(k, d) for lbl, k, d in _SECTIONS if lbl == label]
    assert matches, f"no shipped class is labelled {label!r}"
    return matches[0]


def _planned_call_tokens(
    doc: dict[str, Any], key: str, batch: int, geometry: str
) -> float:
    """Estimated output of one call over ``batch`` rows of ``doc[key]``, in the
    estimator's own units, including the per-call overhead the output budget adds."""
    planned = dict(doc)
    planned[key] = doc[key][:1] * batch
    return (
        confidence_leaf_count(planned) * confidence_per_row_tokens(1, geometry)
        + _CONFIDENCE_OUTPUT_OVERHEAD_TOKENS
    )


@pytest.mark.unit
def test_the_shipped_schemas_include_nested_rows_and_heavy_fixed_parts():
    """Guards the two tests below against going vacuous: the derivation must find
    shipped classes, at least one whose rows are wider in leaves than in top-level
    scalars, and at least one whose fixed part exceeds the half of a 10,000-token
    cap that the safety fraction leaves free."""
    assert len(_SECTIONS) >= 10
    nested = [
        lbl
        for lbl, key, doc in _SECTIONS
        if confidence_leaf_count(doc[key][0])
        > sum(1 for v in doc[key][0].values() if not isinstance(v, (dict, list)))
    ]
    assert nested
    heavy = [
        lbl
        for lbl, key, doc in _SECTIONS
        if confidence_leaf_count({k: v for k, v in doc.items() if k != key})
        * confidence_per_row_tokens(1, "llm_grounded")
        > 5_000
    ]
    assert heavy


@pytest.mark.unit
def test_a_nested_row_is_sized_by_every_leaf_it_emits():
    """The ocr-benchmark DELIVERY_NOTE line item carries six top-level scalars and
    a product-spec group holding seven more. Sized off the six, its batch was
    planned at under half its real output."""
    key, doc = _section("unified/ocr-benchmark:DELIVERY_NOTE.items")
    row = doc[key][0]
    assert sum(1 for v in row.values() if not isinstance(v, (dict, list))) == 6
    assert count_row_columns([row]) == 13
    # 13 leaves x 40 tokens, no box: floor(5000 / 520) = 9 on a model with no
    # measured loop ceiling (it was 20 when only the six were counted).
    assert compute_token_aware_batch_size(NOVA_PRO, [row] * 100, "ocr_only", 25) == 9


@pytest.mark.unit
@pytest.mark.parametrize("model", [NOVA_LITE, NOVA_PRO, CLAUDE3])
@pytest.mark.parametrize("geometry", ["llm_grounded", "ocr_only"])
def test_every_shipped_section_plans_a_call_that_fits_the_cap(model, geometry):
    """For every shipped class with a list of objects, the call the sizer plans —
    the sliced rows plus everything that rides with them — must fit the model's
    output cap in the estimator's own units. Whenever it does not, the requested
    output budget is clamped to the cap and the call is planned to truncate.

    A batch of one is exempt: no batch size can do better than one row, and that
    case is the oversized-row terminal condition's to report."""
    from idp_common.bedrock.model_utils import get_model_max_output_tokens

    cap = get_model_max_output_tokens(model)
    over: list[str] = []
    for label, key, doc in _SECTIONS:
        fixed = {k: v for k, v in doc.items() if k != key}
        batch = compute_token_aware_batch_size(
            model, doc[key] * 100, geometry, 25, fixed_results=fixed
        )
        if batch == CONFIDENCE_DOES_NOT_FIT:
            # #2805: the fixed part is scored in its own groups instead, and each
            # group must fit (a single field too large on its own is exempt, as a
            # batch of one is above).
            for group in partition_confidence_fields(fixed, cap, geometry):
                part = {k: fixed[k] for k in group}
                tokens = (
                    confidence_leaf_count(part) * confidence_per_row_tokens(1, geometry)
                    + _CONFIDENCE_OUTPUT_OVERHEAD_TOKENS
                )
                if len(group) > 1 and tokens > cap:
                    over.append(f"{label}: group {group} plans {tokens:.0f} > {cap}")
            continue
        planned = _planned_call_tokens(doc, key, batch, geometry)
        if batch > 1 and planned > cap:
            over.append(f"{label}: batch {batch} plans {planned:.0f} > {cap}")
    assert not over, "\n".join(over)


@pytest.mark.unit
def test_the_fixed_part_of_the_call_is_reserved_before_rows_are_fitted():
    """The shipped Payslip class carries enough scalars and secondary lists that,
    with bounding boxes, its fixed output alone is more than half a 10,000-token
    cap. The rows must be fitted into what is left, not into the full half."""
    key, doc = _section("unified/lending-package-sample:Payslip.FederalTaxes")
    fixed = {k: v for k, v in doc.items() if k != key}
    rows = doc[key] * 100
    without = compute_token_aware_batch_size(NOVA_PRO, rows, "llm_grounded", 25)
    with_fixed = compute_token_aware_batch_size(
        NOVA_PRO, rows, "llm_grounded", 25, fixed_results=fixed
    )
    assert with_fixed < without
    assert _planned_call_tokens(doc, key, with_fixed, "llm_grounded") <= 10_000
    assert _planned_call_tokens(doc, key, without, "llm_grounded") > 10_000


@pytest.mark.unit
def test_a_small_fixed_part_leaves_the_batch_unchanged():
    """When the fixed part fits inside the headroom the safety fraction already
    leaves, reserving it changes nothing — the fraction is the tighter bound."""
    rows = [_row(3) for _ in range(100)]
    fixed = {"AccountHolder": "Jane", "AccountNumber": "123"}
    for model in (NOVA_LITE, NOVA_PRO, CLAUDE3, SONNET5_1M):
        for geometry in ("llm_grounded", "ocr_only"):
            assert compute_token_aware_batch_size(
                model, rows, geometry, 25, fixed_results=fixed
            ) == compute_token_aware_batch_size(model, rows, geometry, 25)


@pytest.mark.unit
@pytest.mark.parametrize("ceiling", [0, 1, 25])
def test_a_fixed_part_larger_than_the_cap_does_not_fit(ceiling):
    """When the fixed part alone exhausts the cap, no batch size fits: the result
    is the explicit "does not fit" (#2805), not a one-row batch every call of which
    would truncate. A pinned ceiling of 1 does not change that, because one row
    still carries the whole fixed part."""
    fixed = {f"F{i}": "x" for i in range(1_000)}
    assert (
        compute_token_aware_batch_size(
            NOVA_PRO, [_row(3)] * 10, "llm_grounded", ceiling, fixed_results=fixed
        )
        == CONFIDENCE_DOES_NOT_FIT
    )
    # Scalar rows take the value-length fallback, and Nova Lite's family ceiling
    # must not turn "does not fit" back into one row either.
    assert (
        compute_token_aware_batch_size(
            NOVA_LITE, ["a value"] * 10, "llm_grounded", ceiling, fixed_results=fixed
        )
        == CONFIDENCE_DOES_NOT_FIT
    )
    # Without the fixed part the same rows fit.
    assert (
        compute_token_aware_batch_size(NOVA_PRO, [_row(3)] * 10, "llm_grounded", 25)
        >= 1
    )


@pytest.mark.unit
def test_an_instance_carrying_its_own_list_is_sized_by_that_list():
    """A multi-instance class makes each document instance one outer row, and an
    instance carrying a 100-row inner table emits a leaf per inner cell. Counted by
    its top-level scalars it was one column wide and sized at the ceiling; counted
    by leaves it is 201 wide, so even a 128K-output model takes only a few."""
    instance = {
        "AccountNumber": "1",
        "Transactions": [{"Date": "d", "Amount": "1"} for _ in range(100)],
    }
    assert count_row_columns([instance] * 3) == 201
    assert compute_token_aware_batch_size(NOVA_PRO, [instance] * 3, "ocr_only", 25) == 1
    # floor(128,000 x 0.5 / (201 x 40)) = 7, against the ceiling of 25 before.
    assert (
        compute_token_aware_batch_size(SONNET5_1M, [instance] * 3, "ocr_only", 25) == 7
    )


@pytest.mark.unit
def test_the_fixed_part_is_reserved_for_scalar_rows_too():
    """A list of bare scalars has no countable row width and is sized from the
    value-length fallback; the fixed part still rides every call and must still be
    reserved there."""
    rows = ["2024-01-05 opening balance"] * 100
    fixed = {f"F{i}": "x" for i in range(60)}  # 60 x 120 = 7,200 with boxes
    without = compute_token_aware_batch_size(NOVA_PRO, rows, "llm_grounded", 25)
    with_fixed = compute_token_aware_batch_size(
        NOVA_PRO, rows, "llm_grounded", 25, fixed_results=fixed
    )
    assert with_fixed < without


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
