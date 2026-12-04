# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Confidence on empty predictions, kept visible next to the calibration metrics.

An *empty prediction* is a field the extractor returned no value for: ``None``, an
empty or whitespace-only string, or an empty container. The definition is
``contract._is_empty_value``, the same predicate that decides a field comparison's
``tn`` / ``fn`` verdict, so a field cannot be empty for the counts and non-empty for
the calibration figures.

Why this module exists (#2052). The evaluation service drops ``None`` values before
it builds the Stickler models, so Stickler's ``prediction_confidences`` never holds a
score for a field the extractor returned as null, and the run-level AUROC, ECE and
Brier score are computed without those fields. A confidence scorer that rates a
**missed** field higher than correctly found values is therefore invisible in those
three numbers: the measured case in #2033 read AUROC 0.68 with empty values left out
and 0.56 with them counted.

The existing figures keep their meaning, because stored reports, the API and the UI
already present them. Empty predictions are reported beside them instead:

* The writer (``EvaluationService``) records the confidence of each empty prediction
  that Stickler dropped under ``EMPTY_PREDICTION_CONFIDENCES_KEY`` in the section's
  ``stickler_comparison_result``.
* The reader (the test-execution aggregation Lambda) counts every empty prediction,
  how many of them were wrong, and how many carried a confidence, and computes the
  calibration metrics over the empty predictions alone and over all fields with the
  empty predictions included. That block lands at ``confidence_metrics.empty_values``.

The module uses only the standard library, so the benchmark harness can import the
same predicate without the ``[evaluation]`` extra.
"""

import logging
import math
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from idp_common.evaluation.contract import _is_empty_value, _is_match_true

logger = logging.getLogger(__name__)

# How many unusable confidences one warning names. A model answering on a
# percentage scale makes every field unusable, so an uncapped list would put a
# whole table's paths into one log line.
MAX_UNUSABLE_NAMED = 20


def describe_unusable(entries: List[str]) -> str:
    """``entries`` joined for a warning, the first ``MAX_UNUSABLE_NAMED`` named."""
    named = ", ".join(entries[:MAX_UNUSABLE_NAMED])
    rest = len(entries) - MAX_UNUSABLE_NAMED
    return f"{named}, ... ({rest} more)" if rest > 0 else named


# Key in a section's ``stickler_comparison_result`` holding ``{field path: confidence}``
# for empty predictions whose confidence Stickler did not record. Absent on results
# written before #2052, which the reader reports as "not measured" rather than zero.
EMPTY_PREDICTION_CONFIDENCES_KEY = "empty_prediction_confidences"


def usable_confidence(value: Any) -> Optional[float]:
    """The confidence as a float when Stickler can score it, otherwise ``None``.

    Stickler's ``ConfidencePair`` accepts only a finite ``int`` or ``float`` (never a
    ``bool``) in [0.0, 1.0], and raises on anything else. One such value used to fail
    the evaluation of its whole section (#2295), so every confidence handed to
    Stickler, here and in the aggregation Lambda, passes through this rule first.

    An unusable value is treated as **missing**, never clamped. A model answering on a
    percentage scale writes ``100``, and clamping that to 1.0 produces a plausible
    figure that hides the defect for good (#1395). The assessment step already reports
    a numeric out-of-range value as an ``assessment_confidence_out_of_range``
    processing issue; a non-numeric one is visible only in the evaluation log.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        return None
    return value


def is_empty_prediction(value: Any) -> bool:
    """True when a predicted value counts as empty. Public name for the shared rule."""
    return _is_empty_value(value)


def _empty_prediction_rows(
    field_comparisons: Optional[Iterable[Mapping[str, Any]]],
) -> List[Mapping[str, Any]]:
    """Rows whose prediction is an empty value at a joinable field path.

    A row without a string ``actual_key`` (a ground-truth list item the prediction has
    no counterpart for) is not an empty prediction of a field: there is no predicted
    field to carry a confidence, which is the same rule Stickler's confidence
    extraction applies.
    """
    rows = []
    for fc in field_comparisons or []:
        if not isinstance(fc, Mapping):
            continue
        if not isinstance(fc.get("actual_key"), str):
            continue
        if is_empty_prediction(fc.get("actual_value")):
            rows.append(fc)
    return rows


def empty_prediction_confidences(
    field_comparisons: Optional[Iterable[Mapping[str, Any]]],
    prediction_confidences: Optional[Mapping[str, Any]],
    confidence_for: Callable[[str], Optional[float]],
) -> Dict[str, float]:
    """Writer side: confidences of empty predictions Stickler did not record.

    ``confidence_for`` maps a field path to the assessment's confidence for it, or
    ``None`` when there is none. Paths already present in ``prediction_confidences``
    are skipped so that no field is scored twice.
    """
    recorded = prediction_confidences or {}
    found: Dict[str, float] = {}
    unusable: List[str] = []
    for fc in _empty_prediction_rows(field_comparisons):
        path = fc["actual_key"]
        if path in recorded or path in found:
            continue
        raw = confidence_for(path)
        confidence = usable_confidence(raw)
        if confidence is None:
            if raw is not None:
                unusable.append(f"{path}={raw!r}")
            continue
        found[path] = confidence
    if unusable:
        logger.warning(
            f"{len(unusable)} empty prediction(s) have a confidence Stickler cannot "
            f"score and are left out of the calibration metrics: "
            f"{describe_unusable(unusable)}"
        )
    return found


def empty_value_observations(
    comparison_result: Mapping[str, Any],
) -> Tuple[int, int, List[Tuple[str, float, bool, float]]]:
    """Reader side: ``(empty_count, empty_wrong, scored)`` for one section.

    ``scored`` holds ``(field path, confidence, is_match, similarity)``, the last
    being the row's comparator ``score`` as Stickler's own pairs carry it, for every empty
    prediction that carried a confidence, whether Stickler recorded it or the writer
    did. ``empty_count`` and ``empty_wrong`` count every empty prediction, with or
    without a confidence.
    """
    recorded = comparison_result.get("prediction_confidences") or {}
    added = comparison_result.get(EMPTY_PREDICTION_CONFIDENCES_KEY) or {}
    empty_count = 0
    empty_wrong = 0
    scored: List[Tuple[str, float, bool, float]] = []
    for fc in _empty_prediction_rows(comparison_result.get("field_comparisons")):
        is_match = _is_match_true(fc.get("match"))
        empty_count += 1
        if not is_match:
            empty_wrong += 1
        path = fc["actual_key"]
        confidence = recorded.get(path)
        if confidence is None:
            confidence = added.get(path)
        # Results written before #2295 can hold an out-of-range value here.
        confidence = usable_confidence(confidence)
        if confidence is None:
            continue
        similarity = fc.get("score")
        if isinstance(similarity, bool) or not isinstance(similarity, (int, float)):
            similarity = 0.0
        scored.append((path, confidence, is_match, float(similarity)))
    return empty_count, empty_wrong, scored


def has_empty_prediction_record(comparison_result: Mapping[str, Any]) -> bool:
    """Whether the writer that produced this result recorded empty-value confidences.

    False for a result written before #2052, where a ``None`` prediction's
    confidence was never kept, so "no scored empty predictions" would be a claim the
    stored data cannot support.
    """
    return EMPTY_PREDICTION_CONFIDENCES_KEY in comparison_result
