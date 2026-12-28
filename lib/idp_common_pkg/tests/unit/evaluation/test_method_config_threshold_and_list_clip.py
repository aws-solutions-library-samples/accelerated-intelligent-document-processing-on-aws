# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A method-config ``threshold``, and clip-under-threshold on a list of objects.

stickler-eval 1.1.0 changed two scores that need neither Bedrock nor scipy:

- A ``threshold`` in ``x-aws-idp-evaluation-method-config`` sets the field's
  match threshold. Stickler 1.0.2 ignored it.
- ``x-aws-idp-evaluation-clip-under-threshold: true`` on a list of objects
  scores an item below its match threshold as 0. Stickler 1.0.2 applied the
  flag only to other fields.

These tests run the real ``EvaluationService`` and Stickler, without mocking the
comparison.
"""

import warnings

import pytest

from idp_common.evaluation.service import EvaluationService
from idp_common.models import Section


@pytest.fixture(autouse=True)
def _suppress_stickler_single_doc_warning():  # pyright: ignore[reportUnusedFunction]
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message="Single-document confidence metrics",
            category=UserWarning,
        )
        yield


def _evaluate(properties, expected, actual, defs=None):
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "t",
        "x-aws-idp-document-type": "T",
        "type": "object",
        "properties": properties,
    }
    if defs:
        schema["$defs"] = defs
    svc = EvaluationService(
        region="us-east-1", config={"classes": [schema]}, max_workers=1
    )
    section = Section(section_id="1", classification="T", page_ids=["1"])
    return svc.evaluate_section(section, expected, actual)


def _name_field(**keys):
    return {"name": {"type": "string", "x-aws-idp-evaluation-method": "FUZZY", **keys}}


# FUZZY scores "Acme Corp" against "Acme Corporation" at about 0.72.
EXPECTED = {"name": "Acme Corporation"}
ACTUAL = {"name": "Acme Corp"}


@pytest.mark.unit
def test_fuzzy_without_a_threshold_matches():
    attribute = _evaluate(_name_field(), EXPECTED, ACTUAL).attributes[0]
    assert attribute.matched
    assert attribute.score == pytest.approx(0.72, abs=0.01)


@pytest.mark.unit
def test_a_method_config_threshold_sets_the_match_threshold():
    field = _name_field(**{"x-aws-idp-evaluation-method-config": {"threshold": 0.9}})
    attribute = _evaluate(field, EXPECTED, ACTUAL).attributes[0]
    assert not attribute.matched


@pytest.mark.unit
def test_the_field_threshold_takes_precedence_over_the_method_config_one():
    field = _name_field(
        **{
            "x-aws-idp-evaluation-threshold": 0.5,
            "x-aws-idp-evaluation-method-config": {"threshold": 0.9},
        }
    )
    attribute = _evaluate(field, EXPECTED, ACTUAL).attributes[0]
    assert attribute.matched


@pytest.mark.unit
def test_a_method_config_threshold_outside_0_to_1_fails_the_section():
    field = _name_field(**{"x-aws-idp-evaluation-method-config": {"threshold": 85}})
    result = _evaluate(field, EXPECTED, ACTUAL)
    assert result.metrics["failure_type"] == "schema_configuration_error"
    attribute = result.attributes[0]
    assert not attribute.matched
    reason = attribute.reason or ""
    assert "Schema configuration error" in reason
    # Not the field-threshold error, which has the same prefix.
    assert "comparator-config" in reason


@pytest.mark.unit
def test_a_quoted_method_config_threshold_is_read_as_a_number():
    """Configurations quote numbers; the mapper converts this one as it does
    ``x-aws-idp-evaluation-threshold``, rather than Stickler failing the section."""
    field = _name_field(**{"x-aws-idp-evaluation-method-config": {"threshold": "0.9"}})
    result = _evaluate(field, EXPECTED, ACTUAL)
    assert result.metrics.get("failure_type") is None
    assert not result.attributes[0].matched

    field = _name_field(**{"x-aws-idp-evaluation-method-config": {"threshold": "0.5"}})
    assert _evaluate(field, EXPECTED, ACTUAL).attributes[0].matched


@pytest.mark.unit
def test_a_method_config_threshold_that_is_not_a_number_fails_the_section():
    field = _name_field(**{"x-aws-idp-evaluation-method-config": {"threshold": "high"}})
    result = _evaluate(field, EXPECTED, ACTUAL)
    assert result.metrics["failure_type"] == "schema_configuration_error"
    assert not result.attributes[0].matched


@pytest.mark.unit
def test_on_numeric_exact_the_field_threshold_is_a_tolerance_not_a_precedence():
    """``x-aws-idp-evaluation-threshold`` is NUMERIC_EXACT's tolerance, so a
    method-config ``threshold`` is that field's match threshold even beside it."""
    field = {
        "amount": {
            "type": "number",
            "x-aws-idp-evaluation-method": "NUMERIC_EXACT",
            "x-aws-idp-evaluation-threshold": 0.01,
            "x-aws-idp-evaluation-method-config": {"threshold": 0.0},
        }
    }
    attribute = _evaluate(field, {"amount": 100}, {"amount": 250}).attributes[0]
    assert attribute.score == 0.0
    assert attribute.matched


ROW = {
    "type": "object",
    "properties": {
        "sku": {"type": "string", "x-aws-idp-evaluation-method": "EXACT"},
        "desc": {"type": "string", "x-aws-idp-evaluation-method": "EXACT"},
    },
}


def _rows_field(clip):
    field = {
        "type": "array",
        "items": {"$ref": "#/$defs/Row"},
        "x-aws-idp-evaluation-match-threshold": 0.8,
    }
    if clip:
        field["x-aws-idp-evaluation-clip-under-threshold"] = True
    return {"rows": field}


ROWS_EXPECTED = {
    "rows": [{"sku": "S1", "desc": "Widget"}, {"sku": "S2", "desc": "Gadget"}]
}
# The second row pairs with the expected one but scores 0.5, below 0.8, so
# clipping drops the list score from 0.75 to 0.5.
ROWS_ACTUAL = {
    "rows": [{"sku": "S1", "desc": "Widget"}, {"sku": "S2", "desc": "Gizmo"}]
}


@pytest.mark.unit
def test_clip_under_threshold_scores_a_list_item_below_its_match_threshold_as_zero():
    clipped = _evaluate(
        _rows_field(clip=True), ROWS_EXPECTED, ROWS_ACTUAL, defs={"Row": ROW}
    ).attributes[0]
    unclipped = _evaluate(
        _rows_field(clip=False), ROWS_EXPECTED, ROWS_ACTUAL, defs={"Row": ROW}
    ).attributes[0]
    assert clipped.score == pytest.approx(0.5)
    assert unclipped.score == pytest.approx(0.75)


# ``evaluation_threshold`` on the attribute reports the configured threshold the
# field was scored against, whichever spelling configured it.

_REPORTED_VALUES = {
    "EXACT": ("string", "Acme Corporation", "Acme Corp"),
    "FUZZY": ("string", "Acme Corporation", "Acme Corp"),
    "LEVENSHTEIN": ("string", "Acme Corporation", "Acme Corp"),
    "DATE": ("string", "2024-01-05", "2024-01-06"),
    "NUMERIC_EXACT": ("number", 100, 250),
}


def _reported(method, **keys):
    kind, expected, actual = _REPORTED_VALUES[method]
    field = {"v": {"type": kind, "x-aws-idp-evaluation-method": method, **keys}}
    return _evaluate(field, {"v": expected}, {"v": actual}).attributes[0]


def _method_config(threshold):
    return {"x-aws-idp-evaluation-method-config": {"threshold": threshold}}


@pytest.mark.unit
@pytest.mark.parametrize("method", sorted(_REPORTED_VALUES))
def test_a_method_config_threshold_is_reported_on_the_attribute(method):
    attribute = _reported(method, **_method_config(0.6))
    assert attribute.evaluation_threshold == pytest.approx(0.6)


@pytest.mark.unit
@pytest.mark.parametrize("method", ["EXACT", "FUZZY", "LEVENSHTEIN", "DATE"])
def test_both_threshold_spellings_report_the_same_threshold(method):
    """``x-aws-idp-evaluation-threshold`` is a tolerance on NUMERIC_EXACT, so
    that method has no equivalent field-level spelling and is left out."""
    by_field = _reported(method, **{"x-aws-idp-evaluation-threshold": 0.6})
    by_method_config = _reported(method, **_method_config(0.6))
    assert by_method_config.evaluation_threshold == by_field.evaluation_threshold
    assert by_method_config.matched == by_field.matched
    assert by_method_config.score == by_field.score


@pytest.mark.unit
def test_a_quoted_method_config_threshold_is_reported_as_a_number():
    attribute = _reported("FUZZY", **_method_config("0.6"))
    assert attribute.evaluation_threshold == pytest.approx(0.6)


@pytest.mark.unit
def test_a_method_config_threshold_of_zero_is_reported_as_zero():
    attribute = _reported("EXACT", **_method_config(0.0))
    assert attribute.evaluation_threshold == 0.0
    assert attribute.matched


@pytest.mark.unit
def test_the_field_threshold_is_reported_when_both_are_set():
    attribute = _reported(
        "FUZZY", **{"x-aws-idp-evaluation-threshold": 0.3, **_method_config(0.6)}
    )
    assert attribute.evaluation_threshold == pytest.approx(0.3)


@pytest.mark.unit
def test_on_numeric_exact_the_method_config_threshold_is_reported_beside_a_tolerance():
    """The tolerance is not a match threshold, so the method-config value is the
    threshold the field was scored against and the one reported."""
    attribute = _reported(
        "NUMERIC_EXACT",
        **{"x-aws-idp-evaluation-threshold": 0.3, **_method_config(0.0)},
    )
    assert attribute.evaluation_threshold == 0.0
    assert attribute.matched

    tolerance_only = _reported(
        "NUMERIC_EXACT", **{"x-aws-idp-evaluation-threshold": 0.3}
    )
    assert tolerance_only.evaluation_threshold == pytest.approx(0.3)


@pytest.mark.unit
def test_a_method_config_without_a_threshold_reports_none():
    attribute = _reported(
        "DATE", **{"x-aws-idp-evaluation-method-config": {"dayfirst": False}}
    )
    assert attribute.evaluation_threshold is None
    assert _reported("FUZZY").evaluation_threshold is None


@pytest.mark.unit
def test_an_llm_method_config_threshold_is_not_reported(monkeypatch):
    """The LLM comparator does not adopt a method-config threshold, so the field
    is not scored against it and it is not reported."""
    from idp_common.evaluation.stickler_backend import comparators

    monkeypatch.setattr(
        comparators, "compare_llm", lambda e, a, **k: (e == a, float(e == a), "stub")
    )
    field = {
        "v": {
            "type": "string",
            "x-aws-idp-evaluation-method": "LLM",
            **_method_config(0.6),
        }
    }
    attribute = _evaluate(field, {"v": "a"}, {"v": "b"}).attributes[0]
    assert attribute.evaluation_threshold is None


@pytest.mark.unit
def test_adopted_comparator_threshold_without_model_metadata_is_none():
    from idp_common.evaluation.stickler_backend.results import (
        adopted_comparator_threshold,
    )

    class _NoExtra:
        json_schema_extra = None

    assert adopted_comparator_threshold(None) is None
    assert adopted_comparator_threshold(_NoExtra()) is None


@pytest.mark.unit
def test_adopted_comparator_threshold_reads_only_a_threshold_the_field_took():
    from stickler.comparators import LevenshteinComparator
    from stickler.structured_object_evaluator.models.comparable_field import (
        ComparableField,
    )

    from idp_common.evaluation.stickler_backend.results import (
        adopted_comparator_threshold,
    )

    adopted = ComparableField(comparator=LevenshteinComparator(threshold=0.9))
    assert adopted_comparator_threshold(adopted) == pytest.approx(0.9)
    # The field states its own threshold, so the comparator's is not adopted.
    stated = ComparableField(
        comparator=LevenshteinComparator(threshold=0.9), threshold=0.3
    )
    assert adopted_comparator_threshold(stated) is None
    # A comparator's default threshold is not adopted either.
    default = ComparableField(comparator=LevenshteinComparator())
    assert adopted_comparator_threshold(default) is None
