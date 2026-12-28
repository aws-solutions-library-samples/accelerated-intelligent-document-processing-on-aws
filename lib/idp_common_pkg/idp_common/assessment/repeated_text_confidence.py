# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Correct a confidence score the model read off the wrong occurrence of a repeated text.

The confidence model sees the page's OCR as ``{OCR_TEXT_CONFIDENCE}``, a table of
line text and OCR confidence with no positions. When the same short text is printed
on the page more than once with different OCR confidences, the model cannot tell
which row of that table is the extracted value and may copy the confidence of the
wrong one. On a W-2, box 12's vertical "Code" label is read as single-letter lines
(``C`` at 78.6, ``C`` at 68.2, ...) beside the codes themselves (``C`` at 98.9), and
the model scored the code ``C`` at 0.786, the label letter's figure, which put it
under the review threshold on every W-2.

OCR grounding (:mod:`idp_common.assessment.ocr_grounding`) runs after the confidence
pass and places each list row's values on the page using the row's other values and
row order, so for a list row it does know which occurrence the value is.
:func:`reconcile_repeated_text_confidence` uses that: it replaces a list-row leaf's
``confidence`` with the grounded line's OCR confidence when, and only when,

- the grounded box lies inside an OCR line whose text is the extracted value
  verbatim (so its OCR confidence is a confidence for exactly this string — a
  case-insensitive or fuzzy match is not enough),
- another OCR line on the section's pages carries the same verbatim text with a
  different OCR confidence, and
- the model's score is that other line's OCR confidence in one of the spellings a
  model writes it in — the table's figure (78.6 as 0.786) or that figure at two
  decimals, rounded or cut (0.79, 0.78) — and is none of the grounded line's, which
  is the evidence that the model scored the wrong row of the table rather than
  judging the value itself. Nova Lite was measured writing both 0.786 and 0.78 for
  the same W-2 field on identical requests. A score
  of 1.0 is never read that way: it is also what a model writes for a value it is
  certain of, and a sibling line at 100.0 is common, so matching it would move
  confident scores by a rounding step for no reason.

Everything else keeps the model's score. Scalars are left alone on purpose: with no
row and no model box, grounding has no positional evidence for choosing between two
occurrences of a scalar, so replacing the model's pick with grounding's would trade
one guess for another.

A reconciled leaf records the model's score as ``model_confidence`` and is tagged
``confidence_source: "ocr_grounded_line"``. Because the stored threshold alerts were
built from the model's score before grounding ran, the caller passes the alerts to
:func:`apply_reconciled_alerts` so the two never disagree.
"""

import logging
from typing import Any, Dict, Iterator, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: Value written to ``confidence_source`` on a reconciled leaf.
CONFIDENCE_SOURCE_GROUNDED_LINE = "ocr_grounded_line"

#: Reason written over the model's ``confidence_reason`` on a reconciled leaf, when
#: the model gave one (its reason described the line it mistakenly read).
RECONCILED_REASON = (
    "OCR confidence of the line holding this value; the confidence model had read "
    "the OCR confidence of another line with the same text"
)

#: Absorbs float error when comparing a model score with a spelling of a figure.
_FLOAT_TOLERANCE = 1e-6


def _table_confidence(line: Dict[str, Any]) -> Optional[float]:
    """A line's OCR confidence on the 0-1 scale, rounded as the prompt table shows it."""
    conf = line.get("confidence")
    if not isinstance(conf, (int, float)) or isinstance(conf, bool):
        return None
    return round(round(float(conf), 1) / 100.0, 3)


def _spellings(figure: float) -> Tuple[float, ...]:
    """The scores a model writes for a table figure: 0.786, 0.79 and 0.78 for 78.6."""
    cents = figure * 100
    return (
        figure,
        round(figure, 2),
        int(cents + _FLOAT_TOLERANCE) / 100.0,
    )


def _is_spelling_of(score: float, figure: float) -> bool:
    return any(abs(score - s) <= _FLOAT_TOLERANCE for s in _spellings(figure))


def _contains_center(line: Dict[str, Any], box: Dict[str, Any]) -> bool:
    outer = ((line.get("geometry") or {}).get("boundingBox")) or {}
    try:
        cx = float(box["left"]) + float(box["width"]) / 2
        cy = float(box["top"]) + float(box["height"]) / 2
        left, top = float(outer["left"]), float(outer["top"])
        right, bottom = left + float(outer["width"]), top + float(outer["height"])
    except (KeyError, TypeError, ValueError):
        return False
    return left <= cx <= right and top <= cy <= bottom


def _iter_list_row_leaves(
    assessment: Any, value: Any, path: str = "", in_row: bool = False
) -> Iterator[Tuple[str, Dict[str, Any], Any]]:
    """Yield ``(alert path, leaf, extracted value)`` for every leaf inside a list row.

    Paths are spelled the way the threshold alerts spell them: ``codes[1].code``.
    """
    if isinstance(assessment, dict):
        if "confidence" in assessment:
            if in_row:
                yield path, assessment, value
            return
        for key, child in assessment.items():
            sub = value.get(key) if isinstance(value, dict) else None
            yield from _iter_list_row_leaves(
                child, sub, f"{path}.{key}" if path else str(key), in_row
            )
    elif isinstance(assessment, list):
        for idx, child in enumerate(assessment):
            sub = value[idx] if isinstance(value, list) and idx < len(value) else None
            yield from _iter_list_row_leaves(child, sub, f"{path}[{idx}]", True)


def _verbatim_index(
    page_data_by_page: Dict[int, Dict[str, Any]],
) -> Dict[str, List[Tuple[int, Dict[str, Any]]]]:
    """Every OCR line of the section keyed by its stripped text, in page order.

    Built once per call. Looking the lines up for each leaf instead read every
    line of every page once per leaf, which on a long single-agent section
    (thousands of list-row leaves, tens of thousands of lines) is the same
    quadratic shape as whole-section grounding and ran for minutes.
    """
    index: Dict[str, List[Tuple[int, Dict[str, Any]]]] = {}
    for page_no, page_data in page_data_by_page.items():
        if not isinstance(page_data, dict):
            continue
        for line in page_data.get("lines") or []:
            if isinstance(line, dict):
                text = str(line.get("text") or "").strip()
                index.setdefault(text, []).append((page_no, line))
    return index


def _reconciled_confidence(
    leaf: Dict[str, Any],
    value: Any,
    page_data_by_page: Dict[int, Dict[str, Any]],
    verbatim_index: Optional[Dict[str, List[Tuple[int, Dict[str, Any]]]]] = None,
) -> Optional[float]:
    """The grounded line's OCR confidence when the leaf qualifies, else None."""
    if not isinstance(value, str) or not value.strip():
        return None
    model = leaf.get("confidence")
    if not isinstance(model, (int, float)) or isinstance(model, bool):
        return None
    if float(model) >= 1.0:
        # Certainty, not a figure copied from the table (see the module docstring).
        return None
    threshold = leaf.get("confidence_threshold")
    if not isinstance(threshold, (int, float)) or isinstance(threshold, bool):
        # Without the leaf's threshold the alert for it could not be rebuilt, and a
        # leaf whose score and alert disagree is worse than an uncorrected score.
        return None
    geometry = leaf.get("geometry")
    if not (isinstance(geometry, list) and len(geometry) == 1):
        return None
    box = (
        (geometry[0] or {}).get("boundingBox")
        if isinstance(geometry[0], dict)
        else None
    )
    page = geometry[0].get("page") if isinstance(geometry[0], dict) else None
    if not isinstance(box, dict) or page not in page_data_by_page:
        return None

    text = value.strip()
    if verbatim_index is None:
        verbatim_index = _verbatim_index(page_data_by_page)
    verbatim: List[Tuple[int, Dict[str, Any]]] = verbatim_index.get(text, [])
    if len(verbatim) < 2:
        return None
    grounded = [
        line
        for page_no, line in verbatim
        if page_no == page and _contains_center(line, box)
    ]
    if len(grounded) != 1:
        return None
    grounded_conf = _table_confidence(grounded[0])
    if grounded_conf is None or _is_spelling_of(float(model), grounded_conf):
        return None
    for _page_no, line in verbatim:
        if line is grounded[0]:
            continue
        other = _table_confidence(line)
        if other is not None and _is_spelling_of(float(model), other):
            return grounded_conf
    return None


def reconcile_repeated_text_confidence(
    enhanced_assessment: Dict[str, Any],
    extraction_results: Dict[str, Any],
    page_data_by_page: Dict[int, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Reconcile list-row confidences with their grounded OCR line, in place.

    Run it after :func:`~idp_common.assessment.ocr_grounding.ground_assessment_geometry`
    over the same ``page_data_by_page``. See the module docstring for the rule.

    Returns one record per reconciled leaf, ``{"attribute_name", "confidence",
    "model_confidence", "confidence_threshold"}``, for
    :func:`apply_reconciled_alerts`. Never raises: a malformed input reconciles
    nothing.
    """
    changes: List[Dict[str, Any]] = []
    if not isinstance(enhanced_assessment, dict) or not page_data_by_page:
        return changes
    try:
        verbatim_index = _verbatim_index(page_data_by_page)
        for path, leaf, value in _iter_list_row_leaves(
            enhanced_assessment, extraction_results
        ):
            new_conf = _reconciled_confidence(
                leaf, value, page_data_by_page, verbatim_index
            )
            if new_conf is None:
                continue
            model_conf = leaf["confidence"]
            leaf["model_confidence"] = model_conf
            leaf["confidence"] = new_conf
            leaf["confidence_source"] = CONFIDENCE_SOURCE_GROUNDED_LINE
            if leaf.get("confidence_reason"):
                leaf["confidence_reason"] = RECONCILED_REASON
            changes.append(
                {
                    "attribute_name": path,
                    "confidence": new_conf,
                    "model_confidence": model_conf,
                    "confidence_threshold": float(leaf["confidence_threshold"]),
                }
            )
    except Exception as e:  # noqa: BLE001 - reconciliation is advisory
        logger.warning("Repeated-text confidence reconciliation skipped: %s", e)
        return changes
    if changes:
        logger.info(
            "Reconciled %d list-row confidence(s) with their grounded OCR line: %s",
            len(changes),
            ", ".join(
                f"{c['attribute_name']} {c['model_confidence']}->{c['confidence']}"
                for c in changes
            ),
        )
    return changes


def apply_reconciled_alerts(
    alerts: Optional[List[Dict[str, Any]]], changes: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Rebuild the threshold alerts of the reconciled leaves.

    Drops every alert naming a reconciled path and adds one back when the new score
    is still under the leaf's threshold, so the stored alerts and the stored scores
    agree. Alerts for other paths are returned unchanged and in order.
    """
    result = list(alerts or [])
    if not changes:
        return result
    changed = {c["attribute_name"] for c in changes}
    result = [
        a
        for a in result
        if not (isinstance(a, dict) and a.get("attribute_name") in changed)
    ]
    for c in changes:
        if c["confidence"] < c["confidence_threshold"]:
            result.append(
                {
                    "attribute_name": c["attribute_name"],
                    "confidence": c["confidence"],
                    "confidence_threshold": c["confidence_threshold"],
                }
            )
    return result
