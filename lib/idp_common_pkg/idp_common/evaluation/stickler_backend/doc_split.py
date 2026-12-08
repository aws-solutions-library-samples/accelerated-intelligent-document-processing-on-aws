# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Thin adapters over ``stickler.doc_split.*``.

Two things live here:

- ``load_sections_for_doc_split(sections, calculator)`` — the S3 adapter
  that bridges IDP's ``Section`` objects (with ``extraction_result_uri``
  pointing at S3-stored per-section JSON) to the plain-dict shape upstream's
  ``DocSplitClassificationMetrics.load_sections`` accepts.

- ``compute_graded_packet_metrics(gt_sections, pred_sections)`` — R14. Builds
  page-level rows from loaded section dicts and calls
  ``stickler.doc_split.packet_evaluation_metrics.evaluate_packet``. Returns
  ``None`` on failure (metrics are supplemental — the exact-match counters
  above them stand on their own and the pipeline must not fail because these
  couldn't be computed).

- ``attach_page_confidence(page_details, document)`` — annotates each per-page
  row with the classifier's own confidence in the class it predicted, which is
  what makes classification confidence *measurable*: paired with the row's
  existing ``correct`` flag it gives the separation between confident-and-right
  and confident-and-wrong. Without it a reported confidence can only be trusted
  on faith (GitHub #673).
"""

import logging
from typing import Any, Dict, List, Optional, Tuple

# Re-export the concrete class so callers can `from ...stickler_backend import
# DocSplitClassificationMetrics` instead of reaching into stickler directly.
# Note: pandas and numpy land in the Lambda regardless — Python executes
# ``stickler/doc_split/__init__.py`` on any submodule import, and that package
# init imports ``packet_evaluation_metrics``, which imports both (and, on
# 1.0.2 and 1.1.0 alike, nothing else heavy). The re-export is a
# code-organization boundary, not a cold-start optimization.
# ``compute_graded_packet_metrics`` below needs those deps anyway.
from stickler.doc_split.doc_split_classification_metrics import (  # noqa: F401
    DocSplitClassificationMetrics,
)

from idp_common import s3
from idp_common.utils.transient_errors import reraise_if_transient

logger = logging.getLogger(__name__)


def load_sections_for_doc_split(
    sections: List[Any],
    calculator: Any,
) -> List[Dict[str, Any]]:
    """Load section JSON from S3 and shape it for upstream's
    ``DocSplitClassificationMetrics.load_sections``.

    The IDP fork previously subclassed ``load_sections`` to accept ``Section``
    objects directly; upstream 0.5.0 accepts plain dicts (specifically the
    nested ``{section_id, document_class, split_document}`` shape IDP already
    uses natively). This adapter — the S3 dependency and the Section-object
    contract — sits inside ``stickler_backend`` because it's a Stickler-facing
    adapter, not orchestration.

    Failures loading a section's JSON append to ``calculator.errors``, which
    flows into ``calculate_all_metrics()["errors"]`` and out to the markdown
    report; the section is skipped from metrics. A transient failure (throttle,
    5xx, timeout) is raised as ``TransientError`` instead, so the evaluation is
    retried rather than scored against a section that was never read.

    Args:
        sections: IDP ``Section`` objects (typed via duck-typing to avoid a
            hard dependency loop on ``idp_common.models``).
        calculator: A ``stickler.doc_split.DocSplitClassificationMetrics``
            instance whose ``.errors`` list will accumulate load failures.
    """
    loaded: List[Dict[str, Any]] = []
    for section in sections:
        if not getattr(section, "extraction_result_uri", None):
            logger.warning(f"Section {section.section_id} has no extraction_result_uri")
            continue
        try:
            data = s3.get_json_content(section.extraction_result_uri)
        except Exception as e:  # noqa: BLE001 — surface all load failures
            # A transient read is retried rather than reported as a missing
            # section, which would depress the split metrics (#2129).
            reraise_if_transient(e, where="evaluation")
            calculator.errors.append(
                f"Error loading section data from {section.extraction_result_uri}: {e}"
            )
            logger.error(
                f"Error loading section data from {section.extraction_result_uri}: {e}"
            )
            continue
        if not isinstance(data, dict):
            continue
        # Preserve IDP's section_id (upstream defaults to gt_N/pred_N when
        # missing, which would break the section_details tables the UI
        # renders).
        loaded.append({"section_id": section.section_id, **data})
    return loaded


def attach_page_confidence(
    page_details: List[Dict[str, Any]], document: Any
) -> List[Dict[str, Any]]:
    """Annotate each page-level row with the predicted class's confidence.

    Adds ``predicted_confidence`` (a float, or ``None`` for a page the classifier
    did not score) to each row of upstream's ``page_details``, which already
    carries ``ground_truth_class`` / ``predicted_class`` / ``correct``. Those two
    together are the calibration measurement: does a high confidence actually
    coincide with a correct class on YOUR documents? A self-reported number that
    is ~0.95 on right and wrong pages alike is worse than none, and this is what
    makes that visible instead of assumed.

    ``page_index`` is 0-based relative to the document's FIRST page (that is what
    ``_calculate_and_store_page_indices`` writes into each section's
    ``split_document.page_indices``), while ``document.pages`` is keyed by the
    1-based page id — so the offset is derived from the document rather than
    assumed to be 1. A page whose index has no matching page is left unannotated
    rather than mismatched.

    Mutates and returns ``page_details`` — the rows are freshly built by the
    calculator on every call, so there is nothing shared to protect.
    """
    pages = getattr(document, "pages", None) or {}
    numeric_ids = []
    for page_id in pages:
        try:
            numeric_ids.append(int(page_id))
        except (TypeError, ValueError):
            continue
    if not numeric_ids:
        return page_details

    offset = min(numeric_ids)
    for row in page_details:
        if not isinstance(row, dict):
            continue
        index = row.get("page_index")
        if not isinstance(index, int):
            continue
        page = pages.get(str(index + offset))
        if page is None:
            continue
        row["predicted_confidence"] = getattr(page, "confidence", None)
    return page_details


def compute_boundary_and_label_accuracy(
    sections_gt: List[Dict[str, Any]],
    sections_pred: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Split section accuracy into a **boundary** half and a **label** half.

    ``split_accuracy_without_order`` requires a predicted section to match a
    ground-truth one on **both** its page set and its class, so a wrong boundary
    and a wrong label are reported as the same failure. That is the defect
    GitHub issue #1329 names: tuning effort goes to the wrong place, because the
    number cannot say whether the model is splitting the packet wrongly or
    naming the pieces wrongly. The split-then-classify strategy makes the
    distinction actionable — the two halves are separate calls that can use
    separate models — but the distinction is worth having on combined runs too, and it costs
    nothing to compute from data already loaded.

    The decomposition is exact rather than approximate:

        split_accuracy_without_order = boundary_accuracy x label_accuracy

    because ``split`` counts sections matching on page set AND class, while
    ``boundary`` counts those matching on page set and ``label`` is the fraction
    of *those* that also match on class.

    ``label_accuracy`` is ``None``, not ``0.0``, when no section's boundaries
    matched: no label was scored, and reporting zero would present "we never got
    far enough to judge the labels" as "every label was wrong" — the pair of
    readings this function exists to keep apart.

    Returns:
        ``{boundary_accuracy, label_accuracy, total_sections,
        boundary_matched_sections, label_matched_sections}``. Accuracies are
        ``None`` when there is nothing to score.
    """

    def page_set(section: Dict[str, Any]) -> frozenset:
        return frozenset(int(p) for p in (section.get("page_indices") or []))

    out: Dict[str, Any] = {
        "boundary_accuracy": None,
        "label_accuracy": None,
        "total_sections": len(sections_gt),
        "boundary_matched_sections": 0,
        "label_matched_sections": 0,
    }
    if not sections_gt:
        return out

    # Each predicted section may satisfy at most one ground-truth section, so a
    # model that emits the same range twice cannot score it twice.
    unclaimed = list(range(len(sections_pred)))
    boundary_matched = 0
    label_matched = 0

    for gt_section in sections_gt:
        gt_pages = page_set(gt_section)
        if not gt_pages:
            continue
        match_index = None
        for position, pred_index in enumerate(unclaimed):
            if page_set(sections_pred[pred_index]) == gt_pages:
                match_index = position
                break
        if match_index is None:
            continue

        pred_section = sections_pred[unclaimed.pop(match_index)]
        boundary_matched += 1
        if pred_section.get("document_class") == gt_section.get("document_class"):
            label_matched += 1

    out["boundary_matched_sections"] = boundary_matched
    out["label_matched_sections"] = label_matched
    out["boundary_accuracy"] = round(boundary_matched / len(sections_gt), 4)
    if boundary_matched:
        out["label_accuracy"] = round(label_matched / boundary_matched, 4)
    return out


def compute_graded_packet_metrics(
    sections_gt: List[Dict[str, Any]],
    sections_pred: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """R14: build page-level rows from loaded gt/pred section dicts and call
    ``stickler.doc_split.packet_evaluation_metrics.evaluate_packet``.

    Returns ``None`` (rather than raising) on any failure — graded metrics are
    a supplemental enrichment layered on top of the existing exact-match
    counters.

    Rows are keyed by page index; a page present on only one side is skipped
    (``evaluate_packet`` requires both group and predicted-group columns for
    every row).
    """
    try:
        from stickler.doc_split.packet_evaluation_metrics import evaluate_packet
    except ImportError:
        return None

    gt_page_info: Dict[int, Tuple[int, int, str]] = {}
    for group_idx, section in enumerate(sections_gt):
        for page_order, page_idx in enumerate(section.get("page_indices") or []):
            gt_page_info[int(page_idx)] = (
                group_idx,
                page_order,
                section.get("document_class") or "Unknown",
            )

    pred_page_info: Dict[int, Tuple[int, int, str]] = {}
    for group_idx, section in enumerate(sections_pred):
        for page_order, page_idx in enumerate(section.get("page_indices") or []):
            pred_page_info[int(page_idx)] = (
                group_idx,
                page_order,
                section.get("document_class") or "Unknown",
            )

    rows: List[Dict[str, Any]] = []
    for page_idx in sorted(set(gt_page_info) & set(pred_page_info)):
        g_gt, po_gt, cl_gt = gt_page_info[page_idx]
        g_pr, po_pr, cl_pr = pred_page_info[page_idx]
        rows.append(
            {
                "group_id": g_gt,
                "group_id_predicted": g_pr,
                "page_number": po_gt,
                "page_number_predicted": po_pr,
                "class_label": cl_gt,
                "class_label_predicted": cl_pr,
            }
        )

    if not rows:
        return None

    try:
        return evaluate_packet(rows)
    except Exception as e:  # noqa: BLE001 — supplemental metric, never fatal
        logger.warning(f"Graded packet metrics failed: {e}")
        return None
