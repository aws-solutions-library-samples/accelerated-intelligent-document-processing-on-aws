# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Shared large-list assessment batching + reconciliation.

A single assessment inference over a large list field (e.g. a 120-row
transaction table) is unreliable: the model under-enumerates or omits the list
entirely, leaving most rows unassessed. This module holds the two primitives
that make large-list assessment robust, factored out so BOTH the standalone
Assessment step (``AssessmentService.process_document_section``) and the agentic
in-shard path (``ExtractionService``) share exactly one implementation:

- :func:`reconcile_assessment_to_data` — force the per-field assessment to
  index-align with the extracted data (truncate over-long lists, pad short/omitted
  ones with per-sub-field placeholders, fan a per-row confidence out to per-column
  leaves) so ``explainability_info[0][field][i]`` lines up with
  ``inference_result[field][i]`` for every list cell.
- :func:`assess_results_batched` — slice the single largest oversized list field
  into ``list_batch_size`` chunks, assess each chunk with the SAME scalars/context,
  concatenate the per-row assessments in order, and reconcile against the full data.

The module is deliberately import-light (no strands / PIL / boto3 at top level)
so it is cheap to import from the assessment service and unit-testable without the
agentic stack. Metering is accumulated with ``utils.merge_metering_data`` — the
canonical token-count merge — so this module carries no dependency on the
extraction package.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Iterator
from typing import Any, Callable

from idp_common import utils
from idp_common.field_values import _is_populated_value

logger = logging.getLogger(__name__)

# --- Token-aware batch sizing (see compute_token_aware_batch_size) ------------
# The per-row/per-cell token estimate, the output safety fraction and the absolute
# batch ceiling now live in ``idp_common.bedrock.sizing`` and are imported here, so
# there is ONE estimator. They used to be duplicated between the two modules, and
# the copies disagreed by a factor of the column count.
# Legacy value-length-based multiplier, kept ONLY as the fallback estimate for
# scalar/opaque rows where per-column counting doesn't apply (non-dict rows).
_CONFIDENCE_ENVELOPE_MULTIPLIER = 8.0
# Bounding-box multiplier for that same opaque-row fallback. Mirrors
# ``bedrock.sizing._BBOX_GEOMETRY_MULTIPLIER``; kept local because the fallback
# applies it to a value-length estimate rather than to a per-column one.
_BBOX_GEOMETRY_MULTIPLIER_FALLBACK = 3.0
# Rows are not guaranteed uniform — an extraction can omit a key on some rows — and
# sizing off row 0 alone under-counts the width of every other row, which inflates
# the batch. Counting keys over EVERY row is O(rows x columns) on data already in
# memory, so there is no sampling window: a window would just move the same bug
# from row 0 to the first N rows (an 800-row statement whose first 25 rows are
# narrow would still be sized as if the whole list were narrow).

# Wall-clock safety reserve (seconds). Before starting a NEW recovery round —
# a same-model retry round or the slow, big-model escalation round — the ladder
# checks that an estimated round fits in the Lambda's remaining time minus this
# reserve. If not, it stops and flags ``deadline_reached`` rather than risk a hard
# task timeout (which the ASL now retries, but we still prefer to avoid). See plan
# "Lambda timeout & resume".
_DEADLINE_SAFETY_RESERVE_SECONDS = 90.0

# Assumed cost of one confidence model call when estimating whether the next
# dispatch fits before the deadline. #894 recorded ~60 s per call on Nova Lite.
#
# This value is the FLOOR, never a ceiling, and which guards have more than the
# floor to work with differs — so do not read it as "every guard prices a call at
# max(measured, 60)".
#
#   * Where a measured duration IS in hand, the guard floors at this value rather
#     than trusting it: a call that has just been made is the best evidence
#     available, but the call that matters is the NEXT one, and the shapes these
#     guards exist for (a single oversized row against a small output cap) are the
#     slow ones. That is ``_assess_slice_adaptive`` (the duration of the call it
#     just made, before deciding to bisect) and ``_splice_missing_rows`` (the
#     duration of the previous recovery chunk).
#   * Where none is in hand the bare constant is the whole estimate. That is the
#     primary pass — its first batch has made no call yet — including the
#     cache-warming call and each wave of the concurrent fan-out, and the
#     round-level check in ``_retry_missing_rows``. Under-pricing a slow model is
#     self-correcting on those paths rather than unbounded, because each one
#     re-reads the clock before the next dispatch and refuses it on what the
#     previous one actually cost in wall-clock terms.
_ESTIMATED_MODEL_CALL_SECONDS = 60.0

# --- Confidence-coverage shortfall thresholds (#901 item 3) -------------------
# ``audit_explainability`` knows exactly how many extracted list rows carry a real
# confidence score. When materially fewer rows are scored than were extracted, the
# document is still returned (extraction is correct and paid for) but its
# confidence surface can no longer be used for HITL triage — so say so out loud
# instead of reporting plain success, which is what happened in #901 (coverage fell
# to ~24% of the leaves a smaller-shard run produced, with the document reporting
# success and no issue at all).
#
# Why 5% for "materially short": reconciliation pads the assessment to exactly one
# entry per extracted row, so a run whose model scored every row lands at 0%
# shortfall. The threshold is not 0 because the ladder ALREADY reports small
# residual shortfalls precisely (``assessment_incomplete`` names the exact row
# count), and a 1-2 row gap on an 800-row table is that issue's job, not a second
# document-level alarm — 5% is the point where a reader should stop trusting the
# confidence surface as a whole rather than a few rows in it.
#
# Note that those are two justifications of different shapes, and only one of them is
# proportional. "Stop trusting the surface as a whole" is a share and a fraction is
# the right instrument for it; "a 1-2 row gap is the other issue's business" is
# ABSOLUTE, and a fraction alone scales it with the list, so a rung expressed only as
# a fraction passes 39 unscored rows in silence at 800 rows and 159 at 3,200. The
# backstop that would otherwise discharge the second justification is narrower than
# it reads, too: ``split_stats["unrecoverable_rows"]`` is computed for the LARGEST
# list field only, so a residual confined to a smaller list attribute reaches neither
# ``assessment_incomplete`` nor — being divided by the section-wide total — the
# fraction. ``_COVERAGE_SHORTFALL_WARNING_MIN_UNSCORED_ROWS`` below is the absolute
# instrument for the absolute half of the justification. See "The shape of the warning
# fraction, and the ceiling under it" in this package's README.
#
# What the fraction does to a SHORT list is arithmetic: a single unscored row is a
# shortfall of 1/N, so one unscored row fires the warning for any section totalling
# ``int(1 / _COVERAGE_SHORTFALL_WARNING_FRACTION)`` rows or fewer — 20 at the value
# below. #997 asked whether a healthy run produces that single unscored row often
# enough to make the rung noise, and that is now MEASURED rather than argued, over
# the committed benchmark grids, by this module's own ``confidence_coverage``: 6,672
# coverage-bearing document-runs across 38 grids (v0.6.8 → v0.6.11), of which 6,493
# — 97.3% — sit at exactly 0 unscored rows, and a 0 aggregate implies 0 in every
# section, so that share is exact per section rather than diluted. The figures and
# the method are written up under "Coverage: measured" in this package's README; the
# short-list result is that among the 2,452 single-section runs extracting 20 rows
# or fewer, the number showing a PARTIAL shortfall — one or two rows of a short list
# unscored, the shape that would make the warning rung noise — is ZERO. The 21 that
# do fire there have NO scored row at all. So the fractions below stay where #912
# put them, now as an observed property.
#
# Why 25% for error severity: at a quarter of the rows unscored the surface is no
# longer a usable sample of the document — the #901 run was ~76% unscored. Below
# that it is a warning: coverage is degraded but the scored majority is still
# informative.
#
# Why an ABSOLUTE floor on the error rung as well as the fraction: a fraction alone
# makes short lists fire hardest. One unscored row in a four-row list is 25%, and an
# error renders the section red ("Incomplete") in the Sections panel — so a shipped
# two-entry list attribute (e.g. ENDORSEMENTS in lending-package-sample) with a
# single ``None`` confidence leaf would present as an error-severity document
# defect. Error severity is reserved for a shortfall that is large in ABSOLUTE rows
# of unreviewable data, not merely large as a proportion of a tiny list: below the
# floor the same shortfall is still reported, as a warning ("Degraded"), and the
# ladder's own ``assessment_incomplete`` still names the exact rows. 10 unscored
# rows is more data than a reviewer can be assumed to spot-check by hand, and it is
# ~1% of the #901 shape (912 of 1,200 unscored), so the case the guard exists for is
# unaffected.
#
# The floor is NOT applied when NOTHING was scored, and that exception is what the
# measurement above changed (#997). Of the 6,672 runs, 21 cross the error fraction
# with fewer than 10 unscored rows — exactly the class the floor exists to keep at
# warning severity — and all 21 have ``scored_rows == 0``: a section whose only list
# attribute carries no confidence anywhere. The partial case the floor was written
# for, "one ``None`` leaf in a two-entry ENDORSEMENTS array", occurs zero times in
# the same corpus. So as measured the floor only ever downgraded a TOTAL absence of
# a confidence surface, which is the strongest form of the condition the error rung
# exists to report — the issue's own message at that point says confidence-based
# review "does not apply to any of it". Zero scored rows is therefore error severity
# at any list length, and the floor keeps governing the partial shortfalls it was
# argued for. This adds no constant: ``scored_rows == 0`` is an exact boundary the
# function already computes, not a tuned number.
_COVERAGE_SHORTFALL_WARNING_FRACTION = 0.05
_COVERAGE_SHORTFALL_ERROR_FRACTION = 0.25
_COVERAGE_SHORTFALL_ERROR_MIN_UNSCORED_ROWS = 10

# Why an ABSOLUTE CEILING on the warning rung as well as the fraction (#1495), and
# why it introduces no new number.
#
# A fraction bounds the silent band in PROPORTION to the list, so the number of rows
# that can be left unscored with no report at all is bounded only by how long the
# longest list is: 39 rows at 800, 159 at 3,200, 199 at 4,000. Measured, the largest
# silent shortfall in the committed benchmark grids moved from 24 unscored rows of
# 800 (3.0%) to 115 of 3,200 (3.6%) when a 3,200-row document was first benchmarked —
# the count grew 4.8x while the share barely moved, because the document grew 4x. 115
# is not a worse state of the world than 24, it is the same state measured on a
# bigger document, which is the signature of a purely multiplicative rung.
#
# ``_COVERAGE_SHORTFALL_ERROR_MIN_UNSCORED_ROWS`` already names the quantity this
# needs: "more unscored rows than a reviewer can be assumed to spot-check by hand".
# The error rung reads it in one direction — below it, a large PROPORTION of a tiny
# list must not render a section red — and the warning rung needs the same quantity
# read in the other: at or above it, that much unreviewable data must be said out
# loud whatever the list length. So this is DERIVED from that constant rather than
# tuned, exactly as ``_OCR_ROW_GAP_MIN = _OCR_ROW_ESTIMATE_MIN`` is in
# ``extraction/service.py`` (#1361, the same defect in the sibling check). Below it,
# the fraction and the ladder's own ``assessment_incomplete`` — which names the exact
# rows — remain the right instruments.
#
# What the derived value costs is MEASURED, over the artifacts the fractions were
# measured on extended with the v0.6.12 grids of PR #1487, where the 3,200-row
# document lives: 10,240 coverage-bearing document-runs, of which 10,033 have
# coverage defined. 206 of those sit in the silent band, and their distribution
# is 1 row (62 runs), 2 (18), 3 (94), 4 (17), 5 (7), 6 (2), 12 (4), 24 (1), 115 (1) —
# EMPTY between 7 and 11, so the data cannot distinguish any ceiling in [7, 12] and
# the derived 10 sits inside that band. It newly reports 6 runs, 0.0598% of the
# defined runs, taking the warning rung from 0.2093% to 0.2691% and leaving a largest
# silent shortfall of 6 rows (from 115). A ceiling of 5 would cost 15 runs (0.1495%)
# and one of 3 would cost 126 (1.2559%), because that is where the mass is — the
# small gaps the fraction deliberately leaves to ``assessment_incomplete``. The curve
# and the method are written up under "The shape of the warning fraction, and the
# ceiling under it" in this package's README. The curve itself is a one-off
# measurement and that write-up is where it lives;
# ``benchmarks/tests/test_coverage_threshold_evidence.py`` re-derives the parts a
# committed corpus can carry on every test run — the zero-shortfall premise, the
# firing share, the silent-band residual, and that nothing the ceiling newly reports
# is an error — each through the real ``audit_explainability`` rather than a restated
# rung.
#
# Severity at the ceiling is always ``warning``, and structurally so rather than by
# convention: a run that crosses the ceiling without crossing
# ``_COVERAGE_SHORTFALL_WARNING_FRACTION`` is by arithmetic below
# ``_COVERAGE_SHORTFALL_ERROR_FRACTION`` as well, and ``scored_rows == 0`` implies a
# shortfall of 1.0, so neither error path is reachable from the ceiling alone.
_COVERAGE_SHORTFALL_WARNING_MIN_UNSCORED_ROWS = (
    _COVERAGE_SHORTFALL_ERROR_MIN_UNSCORED_ROWS
)


def _deadline_allows(deadline_epoch: float | None, estimated_seconds: float) -> bool:
    """True if ``estimated_seconds`` of work fits before ``deadline_epoch`` minus
    the safety reserve. Always True when no deadline was threaded in (local /
    non-Lambda use), so behavior is unchanged outside Lambda."""
    if deadline_epoch is None:
        return True
    remaining = deadline_epoch - time.time()
    return remaining - _DEADLINE_SAFETY_RESERVE_SECONDS >= estimated_seconds


def _to_float(v: Any, default: float = 0.0) -> float:
    try:
        if v is None or (isinstance(v, str) and not v.strip()):
            return default
        return float(v)
    except (ValueError, TypeError, OverflowError):
        # OverflowError: an integer literal too large for a float, which
        # json.loads returns as an int.
        return default


# A path that addresses a list row, e.g. ``cost_elements[3].unit_cost``. In the
# batched flow, row indexes in alert paths are local to the slice that produced
# them (the core enumerates the rows it was handed), so two slices can emit the
# same indexed path for DIFFERENT rows. Indexed alerts are therefore never
# deduped here — an alert we cannot key uniquely is an alert we must not drop.
_INDEXED_ALERT_PATH_RE = re.compile(r"\[\d+\]")


def dedupe_alerts(alerts: Any) -> Any:
    """Collapse repeated confidence alerts for the same non-indexed attribute path.

    Every slice is assessed with the SAME scalars/context (see the module
    docstring), so a non-list attribute is re-assessed once per slice and
    contributes its alert once per slice. The merge already treats those repeats
    as redundant for the *assessment* — it keeps the first slice's scalars and
    discards the rest — but the alert list is a plain ``extend``, so the same
    finding lands N times. On a 512-row workbook that produced 2,603 alerts over
    16 distinct group paths (~163 copies each), and the duplicated list was the
    dominant share of a tracking item that breached DynamoDB's 409,600-byte
    ceiling: the write is where a document is LOST, because a section that will
    not fit fails the whole run with no result at all.

    This makes the alerts obey the rule the assessment merge already applies,
    and it drops no finding:

    - Only paths WITHOUT a row index are deduped. Indexed paths pass through
      untouched (see ``_INDEXED_ALERT_PATH_RE`` above for why).
    - Where two copies of one path disagree, the LOWEST confidence wins — the
      alert asserts "this attribute scored below threshold", and the worst
      score is the strongest true form of that claim. A missing or non-numeric
      ``confidence`` coerces to 1.0, so a scoreless copy never displaces a
      scored one. Deduping on the whole record instead would let float jitter
      across slices defeat the collapse.
    - Entries that are not dicts, or that carry no string ``attribute_name``,
      pass through untouched.
    - First-appearance order is preserved, and the collapse is idempotent.

    PRECONDITION on the caller: within one list, a non-indexed path must
    identify one finding. Every producer that reaches the current call sites
    satisfies this by construction — they walk the assessment **dict**, and list
    rows always carry an ``[i]`` suffix, so a single pass cannot emit the same
    non-indexed path twice; repeats can only come from re-assessing the same
    scalars. The BDA path is the counter-example and must NOT be routed here:
    ``patterns/unified/src/bda_processresults_function/index.py`` builds alerts
    by iterating *pages* and using the raw key-value key as ``attribute_name``,
    so the same key found on two pages is two findings sharing one path.
    (It assigns ``section.confidence_threshold_alerts`` directly and never
    reaches this function; if that ever changes, put the page in the path
    first.)
    """
    if not isinstance(alerts, list):
        return alerts

    kept: list[Any] = []
    index_by_name: dict[str, int] = {}

    for alert in alerts:
        name = alert.get("attribute_name") if isinstance(alert, dict) else None
        if not isinstance(name, str) or _INDEXED_ALERT_PATH_RE.search(name):
            kept.append(alert)
            continue
        seen_at = index_by_name.get(name)
        if seen_at is None:
            index_by_name[name] = len(kept)
            kept.append(alert)
            continue
        if _to_float(alert.get("confidence"), 1.0) < _to_float(
            kept[seen_at].get("confidence"), 1.0
        ):
            kept[seen_at] = alert

    if len(kept) != len(alerts):
        logger.info(
            "Collapsed %d duplicate confidence alerts (%d -> %d); scalars are "
            "re-assessed once per slice and each repeat re-alerted.",
            len(alerts) - len(kept),
            len(alerts),
            len(kept),
        )
    return kept


def enrich_assessment_with_thresholds(
    assessment: dict[str, Any],
    class_schema: dict[str, Any],
    default_confidence_threshold: float = 0.9,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Attach ``confidence_threshold`` to every confidence leaf and build alerts.

    The *integrated* confidence paths (the extraction inference emits confidence
    inline, whether via the simple free-text prompt or the agentic tool call)
    produce raw ``{confidence, confidence_reason}`` leaves with NO threshold and
    NO ``confidence_threshold_alerts`` — unlike the standalone/separate path,
    which enriches them in ``AssessmentService.assess_results``. This helper adds
    the same enrichment so all confidence modes share one output contract:
    each leaf gains ``confidence_threshold`` (from the field's
    ``x-aws-idp-confidence-threshold`` or the default), and a flat list of
    threshold-violation alerts is returned.

    Pure/importable (no S3/Bedrock). Mutates a copy; returns
    ``(enriched_assessment, alerts)``. Scalars, groups, and list rows (per-column
    leaves) are all handled recursively.
    """
    from idp_common.config.schema_constants import (
        SCHEMA_PROPERTIES,
        SCHEMA_TYPE,
        TYPE_ARRAY,
        X_AWS_IDP_CONFIDENCE_THRESHOLD,
    )
    from idp_common.config.schema_utils import deref_schema

    if not isinstance(assessment, dict):
        return assessment, []
    properties = (class_schema or {}).get(SCHEMA_PROPERTIES, {}) or {}
    alerts: list[dict[str, Any]] = []

    def _enrich_leaf_container(node: Any, threshold: float, path: str) -> Any:
        """Recursively add threshold to every {confidence,...} leaf under node."""
        # A NaN or infinite threshold (a malformed schema value) falls back to
        # the default, as ``_safe_float_conversion`` does for the leaf the
        # separate step stores, so the stored leaf and alert agree.
        finite_threshold = utils.finite_float(threshold)
        threshold = (
            default_confidence_threshold
            if finite_threshold is None
            else finite_threshold
        )
        if isinstance(node, dict):
            if "confidence" in node:
                conf = (
                    _to_float(node.get("confidence"), None)
                    if node.get("confidence") is not None
                    else None
                )
                # A NaN or infinite score is malformed rather than absent: read
                # it as 0.0 so it alerts, as Blueprint mode does and as 1S-TopK's
                # stand-in does for a NaN probability (it clamps an infinite one
                # instead). This builder produces the stored alerts for the
                # separate confidence step too. Compared directly,
                # ``nan < threshold`` is False and raised no alert.
                if conf is not None and utils.finite_float(conf) is None:
                    conf = 0.0
                out = {**node, "confidence_threshold": threshold}
                if conf is not None and conf < threshold:
                    alerts.append(
                        {
                            "attribute_name": path,
                            "confidence": conf,
                            "confidence_threshold": threshold,
                        }
                    )
                return out
            return {
                k: _enrich_leaf_container(v, threshold, f"{path}.{k}" if path else k)
                for k, v in node.items()
            }
        if isinstance(node, list):
            return [
                _enrich_leaf_container(v, threshold, f"{path}[{i}]")
                for i, v in enumerate(node)
            ]
        return node

    def _enrich_leaf_with_field_thresholds(
        node: Any, field_thresholds: dict[str, float], fallback: float, path: str
    ) -> Any:
        """Enrich a list-item dict using per-sub-field thresholds."""
        if not isinstance(node, dict):
            return _enrich_leaf_container(node, fallback, path)
        if "confidence" in node:
            # Shouldn't happen at item level, but safety
            return _enrich_leaf_container(node, fallback, path)
        result = {}
        for k, v in node.items():
            sub_threshold = field_thresholds.get(k, fallback)
            sub_path = f"{path}.{k}" if path else k
            result[k] = _enrich_leaf_container(v, sub_threshold, sub_path)
        return result

    enriched: dict[str, Any] = {}
    for attr_name, attr_assessment in assessment.items():
        prop_schema = properties.get(attr_name, {}) or {}
        threshold = _to_float(
            prop_schema.get(
                X_AWS_IDP_CONFIDENCE_THRESHOLD, default_confidence_threshold
            ),
            default_confidence_threshold,
        )

        # For array-type fields, resolve per-sub-field thresholds from $ref/$defs.
        # ``type`` may be a union list (e.g. ["array", "null"]), so normalize.
        #
        # Read the type and the ``items`` shape off the DEREFERENCED subschema:
        # a property declared as ``{"$ref": "#/$defs/TxnList"}`` carries neither,
        # so the raw read left this path resolving zero per-sub-field thresholds
        # and falling back to the uniform container threshold — while the
        # standalone path (``AssessmentService._assess_core``) resolved them, so
        # the same schema and the same confidences produced HITL alerts in
        # ``confidence: separate`` and none in ``integrated``. The threshold on
        # the property itself stays a RAW read, matching _assess_core: honoring
        # one declared on the $defs definition is a threshold-INHERITANCE change.
        deref_prop_schema = deref_schema(prop_schema, class_schema)
        raw_type = deref_prop_schema.get(SCHEMA_TYPE)
        declared_types = raw_type if isinstance(raw_type, list) else [raw_type]
        is_array = TYPE_ARRAY in declared_types or isinstance(attr_assessment, list)
        if is_array and isinstance(attr_assessment, list):
            from idp_common.assessment.threshold_resolver import (
                resolve_array_item_thresholds,
            )

            item_thresholds = resolve_array_item_thresholds(
                deref_prop_schema, class_schema, threshold
            )
            if item_thresholds:
                enriched[attr_name] = [
                    _enrich_leaf_with_field_thresholds(
                        item, item_thresholds, threshold, f"{attr_name}[{i}]"
                    )
                    for i, item in enumerate(attr_assessment)
                ]
            else:
                # No per-sub-field thresholds resolved — use uniform threshold
                enriched[attr_name] = _enrich_leaf_container(
                    attr_assessment, threshold, attr_name
                )
        else:
            enriched[attr_name] = _enrich_leaf_container(
                attr_assessment, threshold, attr_name
            )
    return enriched, alerts


#: Per-row ``confidence_reason`` for a row reconciliation had to pad because the
#: model's assessment held fewer items than the data — the model was asked about
#: the row and did not answer about it.
_UNASSESSED_SHORT_RESPONSE_REASON = (
    "Not individually assessed (assessment returned fewer items than were extracted)."
)

#: Per-row ``confidence_reason`` for a row whose confidence batch was never
#: DISPATCHED, because the remaining invocation time could not hold it (#1488).
#: Distinct from the reason above because this is the text an operator reads PER
#: FIELD in the UI, and the two have different remedies: a short response points
#: at the model's output budget, where this points at the time budget, whose
#: levers are the Assessment function's timeout and the work per section. Saying
#: the assessment "returned fewer items" here would be false — no call was made.
#: ``confidence_reason`` for a row whose confidence batch Amazon Bedrock withheld
#: (a content-filter or guardrail block). The other batches stand, and the
#: recovery rungs still offer the row to the model.
_UNASSESSED_CONTENT_FILTER_REASON = (
    "Not individually assessed (Amazon Bedrock withheld the confidence model's "
    "reply for this row's batch: a content filter or a guardrail blocked it)."
)

_UNASSESSED_DEADLINE_REASON = (
    "Not individually assessed (the Lambda invocation time budget was reached "
    "before this row's confidence batch was dispatched; allow more Assessment "
    "function time, or reduce the work per section)."
)

#: ``confidence_reason`` for a POPULATED non-list field the confidence response
#: omitted outright. Distinct from both reasons above because the shortfall is not a
#: count mismatch and not an undispatched batch: the model returned well-formed JSON
#: that simply did not carry the key, so "returned fewer items than were extracted"
#: is the wrong sentence — nothing was enumerated short. Measured cause (#1474): a
#: small confidence model (``nova-lite``) answering about a 10-field form returned a
#: valid object holding only the first three keys, while the same model on the same
#: class in the same run answered about all ten for the next section.
_UNASSESSED_OMITTED_FIELD_REASON = (
    "Not assessed (the confidence response omitted this field). The extracted value "
    "is unaffected, but it carries no confidence, so threshold-based review does not "
    "cover it — treat it as unverified."
)


#: ``confidence_reason`` for a list-row column the confidence response answered
#: with a bare value (``"hour_ref": "TS09-20270211-HE22"``, a number, or ``null``)
#: where a confidence object belongs. Measured on Amazon Nova Lite over 12-row batches of a key
#: column: whole batches came back with that column echoed and the other columns
#: scored, which read as a scored row, so no recovery rung re-asked for it.
_UNASSESSED_VALUE_RETURNED_REASON = (
    "Not individually assessed (the confidence response returned a bare value "
    "for this field where a confidence object belongs)."
)

#: ``confidence_reason`` for a populated list-row column the confidence response
#: left out of that row's answer while scoring the row's other columns. Measured on
#: Claude Sonnet 5 as the escalation model: 24 rows came back with two of their
#: three columns scored and the key column absent, which read as scored rows.
_UNASSESSED_OMITTED_COLUMN_REASON = (
    "Not individually assessed (the confidence response left this column out of "
    "the row's answer)."
)

#: ``confidence_reason`` for a row of a batch the confidence model truncated after
#: halving had already stopped for the pass, because a single row elsewhere had
#: exhausted the model's output budget (see :func:`_assess_slice_adaptive`).
_UNASSESSED_HALVING_STOPPED_REASON = (
    "Not individually assessed (the confidence model ran out of output budget on "
    "this row's batch, and smaller batches were not tried because a single row "
    "had already run out of it)."
)


def _is_content_filter_block(error: BaseException) -> bool:
    """``bedrock_utils.is_content_filter_block``, imported where it is used."""
    from idp_common.utils.bedrock_utils import is_content_filter_block

    return is_content_filter_block(error)


def _row_placeholder(
    data_row: Any, reason: str = _UNASSESSED_SHORT_RESPONSE_REASON
) -> dict[str, Any]:
    """A null-confidence placeholder shaped like ``data_row``, carrying ``reason``.

    Module-level and reason-parameterised so a caller that KNOWS why a row is
    unscored can say so; ``reconcile_assessment_to_data`` keeps the default,
    which is the only cause it can infer from its own two arguments.
    """
    # Mirror the data row's sub-fields so grounding can attach a box per
    # populated sub-field from its actual value.
    if isinstance(data_row, dict):
        leaves = {
            sub: {"confidence": None, "confidence_reason": reason}
            for sub, sv in data_row.items()
            if sv is not None and not isinstance(sv, (dict, list))
        }
        if leaves:
            return leaves
    # Scalar row element (or all-null/nested row): single neutral leaf.
    return {"confidence": None, "confidence_reason": reason}


def _declared_row_columns(
    field: str, class_schema: dict[str, Any] | None
) -> frozenset[str] | None:
    """The scalar columns the class schema declares for the rows of list ``field``.

    These are the columns a confidence answer for a row is expected to score
    (when the row holds a value for them). Group and list columns are left out:
    their leaves are judged by :func:`_row_confidence_missing`'s recursion, not by
    presence. Returns None when the schema does not say (no schema, the field is
    not in it, or its items are not declared as an object with properties); the
    caller then expects the row's own populated scalar columns.
    """
    from idp_common.config.schema_constants import (
        SCHEMA_ITEMS,
        SCHEMA_PROPERTIES,
        SCHEMA_TYPE,
        TYPE_ARRAY,
        TYPE_OBJECT,
    )
    from idp_common.config.schema_utils import deref_schema

    if not isinstance(class_schema, dict) or not class_schema:
        return None
    properties = class_schema.get(SCHEMA_PROPERTIES)
    if not isinstance(properties, dict) or not isinstance(properties.get(field), dict):
        return None
    prop = deref_schema(properties[field], class_schema)
    if prop.get(SCHEMA_TYPE) != TYPE_ARRAY or not isinstance(
        prop.get(SCHEMA_ITEMS), dict
    ):
        return None
    item_props = deref_schema(prop[SCHEMA_ITEMS], class_schema).get(SCHEMA_PROPERTIES)
    if not isinstance(item_props, dict) or not item_props:
        return None
    return frozenset(
        name
        for name, spec in item_props.items()
        if not isinstance(spec, dict)
        or deref_schema(spec, class_schema).get(SCHEMA_TYPE)
        not in (TYPE_OBJECT, TYPE_ARRAY)
    )


def _expected_row_columns(data_row: Any, declared: frozenset[str] | None) -> list[str]:
    """Columns of ``data_row`` a confidence answer for it must score.

    A column is expected when the row holds a value for it (a blank or null value
    needs no score, as for top-level fields) and it is a scalar. When the schema
    declares the row's columns (``declared``), only declared columns are expected,
    so an off-schema column the extraction produced does not keep a row unscored
    for ever. The answer itself never decides what is expected: a column it left
    out is exactly what this exists to find.
    """
    if not isinstance(data_row, dict):
        return []
    return [
        sub
        for sub, sv in data_row.items()
        if not isinstance(sv, (dict, list))
        and _is_populated_value(sv)
        and (declared is None or sub in declared)
    ]


def reconcile_assessment_to_data(
    assessment: dict[str, Any],
    extraction_results: dict[str, Any],
    *,
    pad_missing_scalars: bool = True,
    class_schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Force per-field assessment to index-align with the extracted data.

    The assessment LLM frequently emits a *different* number of list-item
    assessments than the data has rows (a 120-row table may come back with
    only 44 row assessments). Downstream consumers (HITL, UI) index
    ``explainability_info[0][field][i]`` against ``inference_result[field][i]``,
    so a length mismatch silently misattributes confidence to the wrong row —
    and in the sharded path the drift compounds across shards on merge.

    For every list-valued data field this truncates an over-long assessment
    list and pads a too-short one so ``len(assessment[field]) ==
    len(data[field])`` exactly — including the case where the model OMITTED
    the list field entirely (common for large tables: the shard extracted N
    rows but the assessment response left the field out, so without this every
    such row would be unassessed AND ungroundable).

    Crucially, each padded row is a **per-sub-field placeholder mirroring the
    data row's structure** — a ``{"confidence": null, ...}`` leaf for each
    sub-field the data row populated (e.g. ``date``, ``description``,
    ``amount``). This gives OCR geometry grounding a real value to match per
    sub-field, so an un-assessed row still gets a correct bounding box from its
    extracted values; only the LLM ``confidence`` is null. A scalar/non-dict
    row element falls back to a single neutral leaf.

    A populated **non-list** field the response omitted entirely gets the same
    treatment at leaf granularity: a null-confidence placeholder mirroring its
    extracted value, so it is groundable and visible rather than absent (#1474).
    A list-row column answered with a bare value instead of a confidence object
    becomes a null-confidence leaf too, so the row is retried rather than read as
    scored, and so does an expected column the row's answer left out entirely
    (:func:`_expected_row_columns`: populated scalar columns, limited to the ones
    ``class_schema`` declares for the list's items when it declares them).
    One that already carries a leaf is left alone, null confidence included. A
    field whose extracted value is absent (``None``, blank, empty container) is
    not padded — there is nothing to be confident about.

    ⚠️ ``pad_missing_scalars=False`` is for the INTERMEDIATE reconciles only —
    :func:`_assess_slice_adaptive` per chunk and :func:`_splice_missing_rows` per
    recovery slice, both of which reach it through :func:`_reconcile_rows_only`.
    Those callers index-align one slice's rows and then hand the non-big fields on
    as that slice's ``scalars``, and the batched path picks the FIRST slice whose
    ``scalars`` is non-empty (``left["scalars"] or right["scalars"]`` in the
    bisection merge, ``if not merged_assessment`` in the chunk loop). Padding
    there makes every slice's ``scalars`` non-empty by construction, so a first
    chunk that omitted a scalar would shadow a later chunk's REAL score with a
    null placeholder — data the pipeline already had, lost to the fix for data it
    did not. Scalar padding therefore belongs only to the FINAL assembly, which is
    where the gap was; ``True`` stays the default so a new final-assembly caller
    gets it without opting in.

    Mutates and returns ``assessment``.
    """
    if not isinstance(assessment, dict):
        return assessment

    def _expand_row_to_per_column(
        row_assess: Any, data_row: Any, declared: frozenset[str] | None
    ) -> Any:
        """Normalize a per-ROW confidence into per-COLUMN leaves, and mark a
        column answered with a bare value unscored.

        Some models (esp. integrated mode) emit ONE ``{"confidence", ...}`` object
        for an entire list row. Downstream (HITL, UI, grounding) index confidence
        per sub-field, so when the data row is a dict but the assessment row is a
        single confidence leaf, fan that one score out across the row's populated
        scalar columns (preserving the model's confidence/reason on each). A row
        that already carries per-column leaves passes through, except that a
        populated scalar column answered with a bare value (the extracted value, a
        number or ``null``) instead of a confidence object is replaced with a
        null-confidence leaf, so the recovery rungs ask for it again. Scalar row
        elements pass through.
        """
        if (
            isinstance(row_assess, dict)
            and "confidence" in row_assess
            and isinstance(data_row, dict)
        ):
            leaf = {
                "confidence": row_assess.get("confidence"),
                "confidence_reason": row_assess.get("confidence_reason"),
            }
            cols = {
                sub: dict(leaf)
                for sub, sv in data_row.items()
                if sv is not None and not isinstance(sv, (dict, list))
            }
            if cols:
                return cols
        if isinstance(row_assess, dict) and isinstance(data_row, dict):
            # A populated scalar column answered with a bare value is no
            # assessment of it. Left in place it reads as part of a scored row,
            # so the row is never re-asked and the value sits where the UI and
            # grounding expect a confidence object.
            echoed = [
                sub
                for sub, sv in data_row.items()
                if sv is not None
                and not isinstance(sv, (dict, list))
                and sub in row_assess
                and not isinstance(row_assess[sub], (dict, list))
            ]
            # An expected column the answer left out entirely is the same gap: the
            # other columns' leaves make the row read as scored. Which columns are
            # expected comes from the schema and the data, never from the answer.
            # (A whole-row leaf only reaches here when the row has no scalar value
            # to fan out to; the guard keeps column keys off a confidence leaf.)
            omitted = (
                []
                if "confidence" in row_assess
                else [
                    sub
                    for sub in _expected_row_columns(data_row, declared)
                    if sub not in row_assess
                ]
            )
            if echoed or omitted:
                row_assess = dict(row_assess)
                for sub in echoed:
                    row_assess[sub] = {
                        "confidence": None,
                        "confidence_reason": _UNASSESSED_VALUE_RETURNED_REASON,
                    }
                for sub in omitted:
                    row_assess[sub] = {
                        "confidence": None,
                        "confidence_reason": _UNASSESSED_OMITTED_COLUMN_REASON,
                    }
        return row_assess

    for field, data_val in extraction_results.items():
        if not isinstance(data_val, list):
            continue
        declared = _declared_row_columns(field, class_schema)
        target = len(data_val)
        assessed = assessment.get(field)
        assessed = assessed if isinstance(assessed, list) else []
        if len(assessed) > target:
            assessed = assessed[:target]
        elif len(assessed) < target:
            assessed = assessed + [
                _row_placeholder(data_val[i]) for i in range(len(assessed), target)
            ]
        # Normalize any per-row scalar confidence to per-column leaves so every
        # list-item field gets its own confidence + geometry downstream.
        assessment[field] = [
            _expand_row_to_per_column(assessed[i], data_val[i], declared)
            for i in range(target)
        ]

    # A POPULATED non-list field the response omitted gets the same
    # null-confidence placeholder a short list row does (#1474). Until this, the
    # loop above skipped it on the first `continue` and the field was left with no
    # assessment entry at all — and because that one object carries confidence,
    # threshold AND geometry together, all three went missing at once: the UI shows
    # a value with no score and no bounding box, since grounding attaches a box per
    # confidence leaf and there was no leaf to attach one to.
    #
    # Only an ABSENT entry is filled — nothing already present is replaced. The
    # test is emptiness, deliberately not "carries no ``confidence`` leaf": the
    # latter also fires on an entry of some other shape (a leaf under a different
    # key), and padding would then DESTROY a real assessment to report it as
    # missing, turning a reporting gap into data loss. A null confidence the model
    # chose to emit is likewise its statement about the field, not an absence to
    # paper over, so it stays. Whether such an entry still leaves the field
    # effectively unscored is a question for the audit, which reports without
    # overwriting (``_missing_scalar_fields``).
    if pad_missing_scalars:
        for field, data_val in extraction_results.items():
            if isinstance(data_val, list) or not _is_populated_value(data_val):
                continue
            existing = assessment.get(field)
            if existing is not None and existing != {} and existing != []:
                continue
            assessment[field] = _row_placeholder(
                data_val, _UNASSESSED_OMITTED_FIELD_REASON
            )
    return assessment


def _reconcile_rows_only(
    assessment: dict[str, Any],
    extraction_results: dict[str, Any],
    class_schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """:func:`reconcile_assessment_to_data` with scalar padding suppressed.

    The shape the ``reconcile=`` parameter of :func:`_assess_slice_adaptive`
    expects (with ``class_schema`` bound by the caller). Named rather than a
    ``partial`` so the call sites say which reconciliation they mean; see that
    function's docstring for why an intermediate slice must not pad.
    ``class_schema`` must be the one the final reconcile uses, or a slice would
    expect different row columns from the section.
    """
    return reconcile_assessment_to_data(
        assessment,
        extraction_results,
        pad_missing_scalars=False,
        class_schema=class_schema,
    )


def _rows_only_reconciler(
    class_schema: dict[str, Any] | None,
) -> Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]:
    """:func:`_reconcile_rows_only` with ``class_schema`` bound."""

    def _reconcile(
        assessment: dict[str, Any], extraction_results: dict[str, Any]
    ) -> dict[str, Any]:
        return _reconcile_rows_only(assessment, extraction_results, class_schema)

    return _reconcile


def _assessment_object(core: Any, scope: str) -> dict[str, Any]:
    """``core.enhanced_assessment`` as a dict, or ``{}`` when it is not one.

    ``assess_results_batched`` accepts any service with ``assess_results``, and
    the reconcile passes a non-dict through unchanged, so every reader here would
    otherwise call ``.get`` on it. A non-dict has assessed nothing, so it is read
    as a reply that left every field out, and its rows go to the ladder.
    """
    assessment = getattr(core, "enhanced_assessment", None)
    if isinstance(assessment, dict):
        return assessment
    logger.warning(
        "Assessment for %s returned %s instead of an object; treating it as "
        "unassessed.",
        scope,
        type(assessment).__name__,
    )
    return {}


def _iter_confidence_leaves(node: Any) -> Iterator[dict[str, Any]]:
    """Yield every confidence leaf in an assessment subtree.

    A leaf is a dict carrying a ``confidence`` key. Groups (nested objects) and
    inner lists are traversed rather than mistaken for leaves.
    """
    if isinstance(node, dict):
        if "confidence" in node:
            yield node
            return
        for value in node.values():
            yield from _iter_confidence_leaves(value)
    elif isinstance(node, list):
        for item in node:
            yield from _iter_confidence_leaves(item)


def _row_confidence_missing(row_assess: Any) -> bool:
    """True if a reconciled list-row assessment still lacks a real confidence.

    A row is 'missing' when it carries no confidence leaf at all (the null
    placeholder case) or when any leaf it does carry has ``confidence is None``
    — i.e. the model didn't actually score it.

    **Recurses.** It used to look one level down only::

        leaves = [v for v in row_assess.values() if isinstance(v, dict)]
        return any(leaf.get("confidence") is None for leaf in leaves)

    which treated a NESTED GROUP inside a row as a leaf. A group has no
    ``confidence`` key of its own, so ``leaf.get("confidence")`` was None and the
    row was reported unscored **however well the model had scored it** — and an
    inner list was skipped entirely by the ``isinstance(v, dict)`` filter, so a
    row consisting only of scalars-plus-a-list could not be judged at all.

    Under that one-level rule, measured live on a 3-record pay statement whose
    rows carry an ``Employee`` group and an ``Earnings`` list: every leaf came
    back at 0.99–1.0 confidence with OCR geometry, ``truncated_calls: 0`` — and
    the section still reported ``assessment_incomplete`` (**error**, rendering it
    Incomplete in the UI) for all 3 rows after burning a `claude-sonnet-5:1m`
    escalation call that recovered 0, because a stronger model reproduces the
    identical shape. The ladder had no way out. **That 100%-unscored figure
    belongs to the one-level rule above, not to the recursive one below** — the
    same shape scores clean here, which
    ``test_a_healthy_nested_row_is_scored_not_unscored`` pins in both directions.
    Reading it as current behaviour is what
    [#997](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/997)
    did, and it inverted the conclusion about how noisy the coverage rung is.

    Pre-existing for any list-of-object attribute whose rows contain a group or
    an inner list; multi-instance sections (#715) make every record a row, so it
    became universal there.
    """
    if not isinstance(row_assess, dict):
        return True
    leaves = list(_iter_confidence_leaves(row_assess))
    if not leaves:
        return True
    return any(leaf.get("confidence") is None for leaf in leaves)


def _missing_row_indices(assessment_list: Any, data_list: Any) -> list[int]:
    if not isinstance(assessment_list, list) or not isinstance(data_list, list):
        return []
    n = min(len(assessment_list), len(data_list))
    return [i for i in range(n) if _row_confidence_missing(assessment_list[i])]


def _missing_scalar_fields(assessment: Any, extraction_results: Any) -> list[str]:
    """Populated NON-LIST fields carrying no real confidence, in extraction order.

    The scalar counterpart of :func:`_missing_row_indices`, and deliberately the
    same predicate as :func:`_row_confidence_missing` applies per row: a field is
    missing when it carries no confidence leaf at all, or when a leaf it does carry
    has ``confidence is None``. Both halves are needed — the first is the model
    omitting the key (#1474), the second is the null placeholder
    :func:`reconcile_assessment_to_data` leaves in its place, which a recovery pass
    must still treat as work to do.

    One function so the recovery rung, the completeness gate and any test assert
    the same rule. A measurement that restates "is this field scored?" measures a
    different predicate from the one that ships, which is the trap
    :func:`confidence_coverage` documents for rows.

    **Residual:** a group (dict) field that is PARTLY scored is not reported, since
    one scored sub-field yields a leaf. Scalars are what #1474 measured and what
    the omission affects; partial groups want a per-sub-field walk and are left to
    the audit's range checks for now.
    """
    if not isinstance(assessment, dict) or not isinstance(extraction_results, dict):
        return []
    missing: list[str] = []
    for field, value in extraction_results.items():
        if isinstance(value, list) or not _is_populated_value(value):
            continue
        leaves = list(_iter_confidence_leaves(assessment.get(field)))
        if not leaves or any(leaf.get("confidence") is None for leaf in leaves):
            missing.append(field)
    return missing


def _schema_field_mismatch_reason(
    field: str, class_schema: dict[str, Any] | None
) -> str | None:
    """Return a human-readable reason a list ``field`` can NEVER be row-scored,
    or None when the field IS validly list-typed in the class schema.

    The confidence enhancer (``AssessmentService.assess_results``) keys per-row
    scoring off the schema: a field the schema declares ``type: array`` gets a
    list of per-row leaves, but a field that is MISSING from the schema (an
    off-schema/hallucinated attribute) or declared as a scalar (``type: string``
    etc.) is collapsed to a single default ``{"confidence": 0.5}`` leaf. When the
    EXTRACTED data for such a field is a list, reconciliation then pads it to N
    null placeholders that ``_missing_row_indices`` reports as unscored — forever.
    A stronger model repeats the identical collapse, so escalating those rows only
    burns a large-model call. This detects that dead-end so the ladder can skip it
    and the report can name the true root cause (extraction produced list-valued
    data for an attribute the class schema does not define as an array).

    Returns None (do not skip) when no schema was threaded in, so behavior is
    unchanged for callers that don't supply one.

    The property is dereferenced before its ``type`` is read, because a property
    declared as ``{"$ref": "#/$defs/Foo"}`` carries no ``type`` of its own. That
    matters twice:

    * A ``$defs`` **group** resolves to ``type: object``, so the reason now names
      ``'object'`` instead of claiming ``'scalar'`` and sending whoever reads it
      hunting for a ``type: string`` that does not exist. Same skip decision.
    * A ``$defs`` **array** (hand-authored configs can put one there; the UI's
      schema editor only emits objects) resolves to ``type: array``, so the field
      is recognized as validly list-typed and is no longer skipped. This is only
      correct because ``_assess_core`` now dereferences before reading ``type``
      too — previously that attribute really was collapsed to a single default
      leaf, so skipping was the right call and only the label was wrong. Do not
      relax this guard without checking the enhancer still sees the same type.
    """
    from idp_common.config.schema_constants import (
        SCHEMA_PROPERTIES,
        SCHEMA_TYPE,
        TYPE_ARRAY,
    )
    from idp_common.config.schema_utils import deref_schema

    if not isinstance(class_schema, dict) or not class_schema:
        return None
    properties = class_schema.get(SCHEMA_PROPERTIES)
    if not isinstance(properties, dict):
        return None
    if field not in properties:
        return (
            f"attribute '{field}' is not defined in the class schema "
            "(extraction produced an off-schema/hallucinated field); its "
            "list rows cannot be confidence-scored"
        )
    prop_type = deref_schema(properties.get(field) or {}, class_schema).get(SCHEMA_TYPE)
    if prop_type != TYPE_ARRAY:
        return (
            f"attribute '{field}' is declared as '{prop_type or 'scalar'}' in "
            "the class schema but extraction returned a list; its rows cannot be "
            "confidence-scored as a list"
        )
    return None


def count_row_columns(rows: Any) -> int | None:
    """Widest confidence-leaf count across a list's rows, or None if not countable.

    Takes the whole row list (not one row) and returns the MAXIMUM count over
    EVERY dict row. Sizing off ``rows[0]`` alone under-counts whenever extraction
    omitted a key on that row, and under-counting the width inflates the batch —
    the direction that truncates. A bare dict is accepted and treated as a single
    row. Returns None when no dict row yields a leaf, which tells the caller to use
    the value-length fallback.

    A row's width is the number of confidence leaves it emits, counted at every
    depth (:func:`idp_common.bedrock.sizing.confidence_leaf_count`), not its
    top-level scalar keys: the model scores a nested group or a nested list leaf
    by leaf, so a row holding six scalars and a group of seven emits thirteen
    leaves. Counting only the six sized such a row at under half its output.
    """
    from idp_common.bedrock.sizing import confidence_leaf_count

    if isinstance(rows, dict):
        candidates: list[Any] = [rows]
    elif isinstance(rows, (list, tuple)):
        candidates = list(rows)
    else:
        return None
    widest = 0
    for row in candidates:
        if not isinstance(row, dict):
            continue
        widest = max(widest, confidence_leaf_count(row))
    return widest or None


def compute_token_aware_batch_size(
    model_id: str | None,
    sample_row: Any,
    geometry_mode: str | None,
    configured_batch_size: int,
    fixed_results: Any = None,
) -> int:
    """Derive a list-batch size that fits the confidence model's output cap.

    ``sample_row`` should be the list's ROW LIST; a single dict is accepted and
    treated as one row. The row width is measured across every row
    (:func:`count_row_columns`) rather than off row 0.

    ``fixed_results`` is everything else the call carries — the section's scalars,
    groups and every other list, all of which ride every batch unsliced. When
    given, its estimated output is reserved before rows are fitted, so a section
    whose fixed part is larger than the safety fraction leaves free is sized to
    what actually remains (see
    :func:`idp_common.bedrock.sizing.confidence_rows_for_per_row_tokens`).

    Why this exists: when the confidence model has a small output ceiling (Nova
    Lite: 10,000) and each row emits a confidence leaf per column — tripled again
    by the per-cell bounding-box block under ``geometry.mode: llm``/
    ``llm_grounded`` — a 25-row batch overruns the cap and the response truncates.
    That is the failure that left 34/68 rows unscored, and the failure whose
    recovery ladder ran an Assessment Lambda into its 900-second wall five times
    and lost a document. Sizing the FIRST pass to the model's real budget means it
    fits without the adaptive splitter having to bisect down from 25.

    ``configured_batch_size`` is a user CEILING, not a target: the result is never
    larger. Pass 0 (or any non-positive value) for "no user ceiling", in which case
    only the absolute reliability ceiling applies.

    The result is :data:`idp_common.bedrock.sizing.CONFIDENCE_DOES_NOT_FIT` (0)
    when ``fixed_results`` leaves no room for one row under the cap, whatever the
    ceiling: every call would carry that fixed part and truncate, so the caller
    must score it separately rather than slice the list (#2805). Otherwise the
    result is at least 1.

    An unknown model, or a row shape whose width cannot be measured, now yields a
    CONSERVATIVE derived size rather than the configured value — previously either
    case silently returned the configured 25, which is how a permissive default
    reached a small-cap model.
    """
    from idp_common.bedrock.sizing import (
        CONFIDENCE_DOES_NOT_FIT,
        confidence_leaf_count,
        confidence_per_row_tokens,
        confidence_rows_for_per_row_tokens,
        confidence_rows_per_call,
        model_list_batch_ceiling,
    )

    # No early return for a ceiling of 1: a pinned batch of one still carries the
    # whole fixed part, so it has to go through the fit check like any other.
    ceiling = configured_batch_size if configured_batch_size > 0 else None

    output_cap: int | None = None
    if model_id:
        from idp_common.bedrock.model_utils import get_model_max_output_tokens

        try:
            output_cap = get_model_max_output_tokens(model_id)
        except Exception as e:  # noqa: BLE001 - unknown model → conservative cap
            logger.warning(
                "compute_token_aware_batch_size: no output cap known for "
                "confidence model %s (%s); sizing conservatively instead of "
                "trusting the configured batch size %s",
                model_id,
                e,
                configured_batch_size,
            )
    else:
        logger.warning(
            "compute_token_aware_batch_size: no confidence model id supplied; "
            "sizing conservatively instead of trusting the configured batch "
            "size %s",
            configured_batch_size,
        )

    fixed_tokens: float | None = None
    if fixed_results is not None:
        fixed_tokens = confidence_leaf_count(fixed_results) * confidence_per_row_tokens(
            1, geometry_mode
        )

    num_columns = count_row_columns(sample_row)
    if num_columns is not None:
        result = confidence_rows_per_call(
            output_cap,
            num_columns,
            geometry_mode,
            ceiling,
            model_id=model_id,
            fixed_tokens=fixed_tokens,
        )
        per_row_tokens = confidence_per_row_tokens(num_columns, geometry_mode)
    else:
        # Scalar/opaque rows: per-column counting does not apply, so fall back to
        # the value-length heuristic on the first element.
        from idp_common.extraction.sharding import estimate_tokens

        first = (
            sample_row[0]
            if isinstance(sample_row, (list, tuple)) and sample_row
            else sample_row
        )
        try:
            per_row_tokens = (
                estimate_tokens(json.dumps(first, default=str))
                * _CONFIDENCE_ENVELOPE_MULTIPLIER
            )
        except Exception:  # noqa: BLE001 - unserializable row → assumed width
            per_row_tokens = 0.0
        if per_row_tokens <= 0:
            # Unmeasurable row: fall back to the assumed column width rather than
            # to the configured ceiling.
            per_row_tokens = confidence_per_row_tokens(None, geometry_mode)
        else:
            if (geometry_mode or "").lower() in ("llm", "llm_grounded"):
                per_row_tokens *= _BBOX_GEOMETRY_MULTIPLIER_FALLBACK
            # FLOOR the value-length estimate at the cost of one confidence leaf.
            # ``json.dumps("Robert Smith")`` is ~3 tokens, so the x8 envelope
            # predicts ~24 output tokens for a row that really emits 40-120 — about
            # 5x optimistic, and optimism here means a batch that truncates. Even a
            # scalar row emits at least one leaf, so the per-cell figure is a valid
            # floor. Without this the estimate is also non-monotonic: a 1-character
            # scalar estimates 0 and lands on the conservative assumed width, while
            # a 12-character scalar estimates low enough to reach the ceiling.
            per_row_tokens = max(
                per_row_tokens, confidence_per_row_tokens(1, geometry_mode)
            )
        result = confidence_rows_for_per_row_tokens(
            output_cap, per_row_tokens, ceiling, fixed_tokens=fixed_tokens
        )
        family = model_list_batch_ceiling(model_id)
        if family is not None and result != CONFIDENCE_DOES_NOT_FIT:
            result = max(1, min(result, family))

    # Logged unconditionally. Previously suppressed when the result equalled the
    # configured value, which hid the sizing decision from exactly the operator most
    # likely to be debugging it — someone who pinned a ceiling.
    logger.info(
        "Token-aware batch sizing: model=%s cap=%s geometry=%s leaves/row=%s "
        "per_row~%d fixed~%s -> batch %s (configured ceiling %s)",
        model_id or "(none)",
        output_cap if output_cap else "unknown",
        geometry_mode,
        num_columns if num_columns is not None else "n/a",
        int(per_row_tokens),
        int(fixed_tokens) if fixed_tokens is not None else "n/a",
        (
            "none: the fixed part leaves no room for one row"
            if result == CONFIDENCE_DOES_NOT_FIT
            else result
        ),
        ceiling if ceiling is not None else "none",
    )
    return result


def _new_split_stats() -> dict[str, Any]:
    """Accumulator recording adaptive batch-split activity for visibility.

    Surfaced in extraction/assessment metadata + the processing report so a run
    that had to shrink its assessment batches (because the model truncated at its
    max-output-token ceiling) is observable rather than silent.
    """
    return {
        "truncated_calls": 0,  # assessment calls that hit max_tokens
        "splits": 0,  # times a slice was halved and re-assessed
        # Truncated calls NOT halved because a single row had already run out
        # of the model's output budget in this pass (see _assess_slice_adaptive).
        "halving_stopped_calls": 0,
        "min_batch_size_used": None,  # smallest row-slice actually assessed
        "rows_recovered_by_retry": 0,  # unscored rows rescued in the retry phase
        "unrecoverable_rows": 0,  # rows still unscored after all recovery
        # #1474 scalar rung. The row counters above cannot carry these: a section
        # with no list attribute has no rows, which is exactly the shape whose
        # omitted fields went unreported, so a shared counter would read 0 for the
        # only case this rung exists to cover.
        "scalar_retry_calls": 0,  # calls made to re-ask for omitted non-list fields
        "fields_recovered_by_retry": 0,  # omitted non-list fields rescued
        "unrecoverable_fields": 0,  # populated non-list fields still unscored
        "derived_batch_size": None,  # token-aware first-pass batch size (1.1)
        "configured_batch_size": None,  # the static list_batch_size for contrast
        "escalation_model": None,  # model the ladder escalated to (1.2), if any
        "rows_recovered_by_escalation": 0,  # rows rescued by the bigger model
        "escalation_rounds": 0,  # bounded ladder rounds actually run
        "deadline_reached": False,  # ladder stopped early on the wall-clock guard (1.5)
        "batch_count": None,  # number of list batches (item 4)
        "concurrent_batches": None,  # batches run concurrently after cache warm (item 4)
        # #2805: how many separate scopes the section was scored in because the
        # fields riding every list batch left no room for one row under the cap.
        # None when the section was scored the ordinary way.
        "separate_scopes": None,
        # Lists that were scored in a scope of their own instead of riding every
        # batch of the section's longest list unsliced, because each is longer
        # than one confidence call on its own would carry. Unsliced, such a list
        # bypasses the per-call row ceiling that keeps Nova Lite out of its
        # repetition loop, and every batch re-emits it.
        "separated_lists": [],
        # List fields whose recovery was SKIPPED because the data is a list but the
        # class schema does not define them as arrays (off-schema or scalar-typed).
        # A stronger model can't fix a schema mismatch, so escalation is futile —
        # see _schema_field_mismatch_reason / _retry_missing_rows.
        "schema_mismatch_fields": [],
        # #894 terminal condition: list field(s) where the model STILL truncated
        # its response with exactly ONE row in the call. There is no smaller batch
        # than one row, so halving cannot converge and re-running the same call is
        # pure waste — the ladder gives up for that field instead of spending the
        # remaining rungs on it, and reports the real cause.
        # See _record_oversized_row / _assess_slice_adaptive.
        "oversized_row_fields": [],
        "oversized_row_model": None,  # model that truncated on a single row
        "oversized_row_output_cap": None,  # that model's max output tokens
        "oversized_row_chars": None,  # approx serialized size of the offending row
        "oversized_row_class": None,  # document class the row belongs to
    }


def _record_min_batch(stats: dict[str, Any], size: int) -> None:
    cur = stats.get("min_batch_size_used")
    stats["min_batch_size_used"] = size if cur is None else min(cur, size)


def _record_oversized_row(
    stats: dict[str, Any],
    *,
    big_field: str,
    row: Any,
    model_id: str | None,
) -> None:
    """Record the #894 terminal condition: a SINGLE row still truncated the model.

    The adaptive splitter halves a truncating batch, which converges only while a
    smaller batch can fit. When a call carrying exactly ONE row still comes back
    with ``stopReason=max_tokens``, that row's own confidence output exceeds the
    model's max-output-token cap and **no batch size can work** — the row itself is
    too big (the observed case: a multi-instance wrapper makes one "row" a whole
    bank statement carrying a 100-row inner ``Transactions`` list; see #894).

    Recording it here lets the ladder skip the futile same-model retry rung and lets
    :func:`build_assessment_issues` report the ACTUAL cause with the numbers an
    operator needs: the model, its output cap, the field, and the row's approximate
    serialized size.

    The ``logger.error`` fires **once per field per section** (the first time the
    condition is recorded for that field). Every row of a long list can hit it — one
    probe produced 81 identical error lines — and the message is a diagnosis of the
    field, not of the row, so repeating it only buries everything else in the log.
    """
    fields = stats.setdefault("oversized_row_fields", [])
    first_for_field = big_field not in fields
    if first_for_field:
        fields.append(big_field)

    try:
        row_chars = len(json.dumps(row, default=str))
    except Exception:  # noqa: BLE001 - unserializable row → size unknown
        row_chars = None
    if row_chars is not None:
        prev_chars = stats.get("oversized_row_chars")
        stats["oversized_row_chars"] = (
            row_chars if prev_chars is None else max(int(prev_chars), row_chars)
        )

    output_cap: int | None = None
    if model_id:
        try:
            from idp_common.bedrock.model_utils import get_model_max_output_tokens

            output_cap = get_model_max_output_tokens(model_id)
        except Exception:  # noqa: BLE001 - unknown model → cap unknown
            output_cap = None
        # Keep the model with the LARGEST known cap that still truncated: if the
        # escalation model (bigger cap) also failed on one row, naming it is far
        # more actionable than naming the small primary.
        prev_cap = stats.get("oversized_row_output_cap") or 0
        if not stats.get("oversized_row_model") or (output_cap or 0) > prev_cap:
            stats["oversized_row_model"] = model_id
            stats["oversized_row_output_cap"] = output_cap

    if not first_for_field:
        # Already diagnosed for this field — see the docstring. Keep a cheap trace
        # for anyone counting how many rows hit it.
        logger.debug(
            "Assessment: another single-row truncation on '%s' (~%s chars).",
            big_field,
            row_chars if row_chars is not None else "unknown",
        )
        return

    logger.error(
        "Assessment giving up on '%s': the model (%s, max output tokens %s) "
        "truncated its response with a SINGLE row in the call (~%s chars "
        "serialized). No smaller batch exists, so shrinking/retrying cannot help. "
        "Fix: use a confidence model with a larger output budget, or reduce the "
        "size of each list item (e.g. avoid wrapping a class that already contains "
        "a long inner list in a multi-instance list) — not a smaller batch size. "
        "(Logged once per field; further single-row truncations on '%s' are at "
        "DEBUG.)",
        big_field,
        model_id or "(unknown)",
        output_cap if output_cap else "unknown",
        row_chars if row_chars is not None else "unknown",
        big_field,
    )


def _oversized_row_summary(stats: dict[str, Any]) -> str:
    """One-line, actionable summary of the #894 terminal condition for reports."""
    fields = ", ".join(f"'{f}'" for f in (stats.get("oversized_row_fields") or []))
    cap = stats.get("oversized_row_output_cap")
    chars = stats.get("oversized_row_chars")
    cls = stats.get("oversized_row_class")
    return (
        f"⚠ Row too large to score (retries stopped): {fields}"
        + (f" of class '{cls}'" if cls else "")
        + f" — confidence model {stats.get('oversized_row_model') or '(unknown)'} "
        f"(max output tokens {cap if cap else 'unknown'}) truncated with a single "
        f"row in the call"
        + (f" (~{chars} chars serialized)" if chars else "")
        + ". No batch size can fit one row, so shrinking was abandoned; use a "
        "confidence model with a larger output budget or make each list item "
        "smaller."
    )


def split_stats_are_notable(stats: dict[str, Any] | None) -> bool:
    """True when the run actually had to shrink batches (worth surfacing).

    A clean run (no truncation, no splits, no leftover unscored rows) is not
    notable — callers omit the metadata block entirely in that case to avoid
    noise.

    The scalar rung's counters are included (#1474): the section that prompted it
    had no list attribute, so every row-shaped term here was 0 and the metadata
    block was omitted — which is how a run that silently dropped three of six
    populated fields left no trace in its own artifact beyond the missing keys
    themselves. ``fields_recovered_by_retry`` counts as notable even though the
    outcome was good, for the same reason ``rows_recovered_by_escalation`` does:
    recovery happening at all says the first pass came back short.
    """
    if not stats:
        return False
    return bool(
        stats.get("truncated_calls")
        or stats.get("splits")
        or stats.get("unrecoverable_rows")
        or stats.get("escalation_rounds")
        or stats.get("rows_recovered_by_escalation")
        or stats.get("schema_mismatch_fields")
        or stats.get("oversized_row_fields")
        or stats.get("scalar_retry_calls")
        or stats.get("fields_recovered_by_retry")
        or stats.get("unrecoverable_fields")
        # A section scored in separate scopes is worth reporting even when every
        # call succeeded: it says which lists were too long to ride together.
        or stats.get("separate_scopes")
    )


def merge_split_stats(
    a: dict[str, Any] | None, b: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Additively merge two split-stats accumulators (for the sharded path, where
    each shard produces its own). Counters sum; ``min_batch_size_used`` takes the
    smaller non-null. Returns None only when both inputs are None."""
    if not a and not b:
        return None
    a = a or _new_split_stats()
    b = b or _new_split_stats()
    merged = _new_split_stats()
    for key in (
        "truncated_calls",
        "splits",
        "halving_stopped_calls",
        "rows_recovered_by_retry",
        "unrecoverable_rows",
        "rows_recovered_by_escalation",
        "escalation_rounds",
        # #1474 scalar rung. Summed like every other counter here — a sharded
        # section asks each shard about its own fields, so the omissions and the
        # recoveries are disjoint across shards and add up.
        "scalar_retry_calls",
        "fields_recovered_by_retry",
        "unrecoverable_fields",
    ):
        merged[key] = a.get(key, 0) + b.get(key, 0)
    mins = [
        v
        for v in (a.get("min_batch_size_used"), b.get("min_batch_size_used"))
        if v is not None
    ]
    merged["min_batch_size_used"] = min(mins) if mins else None
    # Sizing fields: keep the smaller derived size (most-constrained shard) and
    # the (shared) configured size; escalation_model is whichever shard set one.
    derived = [
        v
        for v in (a.get("derived_batch_size"), b.get("derived_batch_size"))
        if v is not None
    ]
    merged["derived_batch_size"] = min(derived) if derived else None
    # ``is not None``, not ``or``: a legitimate configured value can be falsy, and
    # ``or`` would silently discard it in favour of the other shard's.
    _cfg_a = a.get("configured_batch_size")
    merged["configured_batch_size"] = (
        _cfg_a if _cfg_a is not None else b.get("configured_batch_size")
    )
    merged["escalation_model"] = a.get("escalation_model") or b.get("escalation_model")
    merged["deadline_reached"] = bool(
        a.get("deadline_reached") or b.get("deadline_reached")
    )
    # Union the schema-mismatch fields across shards (order-preserving, deduped) so
    # a mismatch surfaced by any shard is reported once for the merged section.
    merged_mismatch: list[str] = []
    for src in (a.get("schema_mismatch_fields"), b.get("schema_mismatch_fields")):
        for fld in src or []:
            if fld not in merged_mismatch:
                merged_mismatch.append(fld)
    merged["schema_mismatch_fields"] = merged_mismatch
    # #894: union the oversized-row fields; keep the LARGEST known output cap that
    # still truncated (the strongest evidence: "even a model with cap N could not
    # score one row") and the biggest offending row seen.
    merged_oversized: list[str] = []
    for src in (a.get("oversized_row_fields"), b.get("oversized_row_fields")):
        for fld in src or []:
            if fld not in merged_oversized:
                merged_oversized.append(fld)
    merged["oversized_row_fields"] = merged_oversized
    caps = [
        (src.get("oversized_row_output_cap") or 0, src)
        for src in (a, b)
        if src.get("oversized_row_model")
    ]
    if caps:
        _, worst = max(caps, key=lambda pair: pair[0])
        merged["oversized_row_model"] = worst.get("oversized_row_model")
        merged["oversized_row_output_cap"] = worst.get("oversized_row_output_cap")
    chars = [
        v
        for v in (a.get("oversized_row_chars"), b.get("oversized_row_chars"))
        if v is not None
    ]
    merged["oversized_row_chars"] = max(chars) if chars else None
    merged["oversized_row_class"] = a.get("oversized_row_class") or b.get(
        "oversized_row_class"
    )
    # Batch counts sum across shards; concurrency takes the max any shard used.
    bc = [v for v in (a.get("batch_count"), b.get("batch_count")) if v is not None]
    merged["batch_count"] = sum(bc) if bc else None
    cc = [v for v in (a.get("concurrent_batches"), b.get("concurrent_batches")) if v]
    merged["concurrent_batches"] = max(cc) if cc else None
    sc = [v for v in (a.get("separate_scopes"), b.get("separate_scopes")) if v]
    merged["separate_scopes"] = sum(sc) if sc else None
    merged_separated: list[str] = []
    for src in (a.get("separated_lists"), b.get("separated_lists")):
        for fld in src or []:
            if fld not in merged_separated:
                merged_separated.append(fld)
    merged["separated_lists"] = merged_separated
    return merged


def format_split_stats_report(stats: dict[str, Any] | None) -> str:
    """Human-readable processing-report block for adaptive batch splitting.

    Returns an empty string when nothing notable happened.
    """
    if not split_stats_are_notable(stats):
        return ""
    assert stats is not None
    lines = [
        "Assessment Batch Splitting (model truncated output):",
        f"  - Truncated assessment calls: {stats.get('truncated_calls', 0)}",
        f"  - Batch splits performed: {stats.get('splits', 0)}",
        f"  - Smallest batch assessed: {stats.get('min_batch_size_used')}",
        f"  - Rows recovered on retry: {stats.get('rows_recovered_by_retry', 0)}",
        f"  - Rows still unscored: {stats.get('unrecoverable_rows', 0)}",
    ]
    if stats.get("derived_batch_size") is not None:
        lines.append(
            f"  - Token-aware first-pass batch size: "
            f"{stats.get('derived_batch_size')} "
            f"(configured {stats.get('configured_batch_size')})"
        )
    if stats.get("escalation_model"):
        lines.append(
            f"  - Escalated confidence model: {stats.get('escalation_model')} "
            f"(rounds: {stats.get('escalation_rounds', 0)}, rows recovered: "
            f"{stats.get('rows_recovered_by_escalation', 0)})"
        )
    if stats.get("schema_mismatch_fields"):
        fields_str = ", ".join(stats["schema_mismatch_fields"])
        lines.append(
            f"  - ⚠ Schema mismatch (retry/escalation skipped): {fields_str} — "
            "extraction returned a list for attribute(s) the class schema does not "
            "define as arrays; fix the schema/extraction prompt."
        )
    if stats.get("oversized_row_fields"):
        lines.append("  - " + _oversized_row_summary(stats))
    if stats.get("halving_stopped_calls"):
        lines.append(
            f"  - Truncated calls not halved: "
            f"{stats.get('halving_stopped_calls')} (a single row had already "
            "run out of the model's output budget, so their rows went to the "
            "escalation model, or were left unscored without one)"
        )
    if stats.get("deadline_reached"):
        lines.append(
            "  - ⏱ Self-healing stopped early: Lambda wall-clock budget reached "
            "(any rows still unscored were not attempted, to avoid a timeout)."
        )
    if stats.get("batch_count"):
        conc = stats.get("concurrent_batches") or 1
        mode = f"{conc}-way concurrent (cache-warmed)" if conc > 1 else "sequential"
        lines.append(
            f"  - Confidence list batches: {stats.get('batch_count')} ({mode})"
        )
    if stats.get("separate_scopes"):
        if stats.get("separated_lists"):
            lines.append(
                f"  - Scored in {stats.get('separate_scopes')} separate scopes: "
                f"{', '.join(stats.get('separated_lists') or [])} would otherwise "
                "have been sent unbatched with every batch of a longer list, and "
                "each is longer than one confidence call carries."
            )
        else:
            lines.append(
                f"  - Scored in {stats.get('separate_scopes')} separate scopes: the "
                "fields sent with every list batch did not leave room for one row "
                "under the model's output cap."
            )
    return "\n".join(lines)


def build_assessment_issues(
    stats: dict[str, Any] | None,
    *,
    section_id: str | None = None,
    confidence_model: str | None = None,
    geometry_mode: str | None = None,
) -> list[Any]:
    """Translate assessment ``split_stats`` into structured ``ProcessingIssue``s.

    ONE place that maps the batch-splitting/escalation accumulator into the
    user-surfacing issue contract, so both the standalone Assessment step and the
    agentic in-shard path emit identical issues. Returns ``[]`` when nothing
    notable happened (a clean run produces no issues). Severity ladder (only the
    FIRST matching rung is emitted):

    - ``schema_mismatch_fields`` set → ``assessment_schema_mismatch`` (**error**):
      extraction returned list-valued data for an attribute the class schema does
      not define as an array; the enhancer collapsed it so no model can score its
      rows. Takes precedence — the true fix is upstream (schema/extraction), not a
      stronger confidence model.
    - else ``oversized_row_fields`` set AND rows unscored → ``assessment_row_too_large``
      (**error**, #894): the model truncated with a single row in the call, so the
      row's own confidence output exceeds its output cap and NO batch size can fit
      it. Reported ahead of the generic incomplete rung because the generic message
      ("rows could not be scored") sends the operator to shrink the batch size,
      which is the one remedy that provably cannot work here.
    - else ``unrecoverable_rows > 0`` → ``assessment_incomplete`` (**error**): rows
      are still unscored after the full self-healing ladder. When
      ``deadline_reached`` is also set, the message names the time budget as the
      cause and gives its remedy, because the rung below cannot be reached in that
      case — the wall-clock guard only fires while rows are missing, which is
      precisely this rung's condition. Do not read the ordering as "a deadline stop
      is reported as a warning": with rows outstanding it is an error, and the
      severity is right, since the rows are unscored either way.
    - else ``deadline_reached`` → ``assessment_deadline_reached`` (**warning**):
      the wall-clock guard stopped recovery on a section whose coverage was
      nonetheless completed — the remaining work was unnecessary. Reachable when
      a later rung finished the rows after an earlier one was cut short.
    - else rows were ACTUALLY recovered (retry or escalation counters > 0) →
      ``assessment_recovered_with_retries`` (**info**): self-healed, but
      token-inefficiently (worth flagging).
    - else a call truncated but NOTHING was recovered and nothing is missing
      (e.g. the model truncated on an empty/near-empty list because extraction
      produced few/no rows) → ``assessment_truncated`` (**warning**): report the
      truncation honestly WITHOUT claiming a recovery that never happened.

    IMPORTANT: this deliberately does NOT claim "recovered" merely because a call
    truncated. A truncation with 0 rows recovered and 0 unrecoverable is not a
    success — it usually means extraction under-produced rows (see the
    extraction-side ``extraction_incomplete`` issue) and the confidence pass hit
    its ceiling on whatever little was there.

    **Schema-mismatch takes precedence over all rungs.** When
    ``schema_mismatch_fields`` is set, the unscored rows are NOT a model/truncation
    problem — extraction produced list-valued data for an attribute the class
    schema does not define as an array, so the confidence enhancer collapsed it and
    no model can score it per-row. That is emitted as ``assessment_schema_mismatch``
    (**error**) naming the offending field(s) and the true fix (correct the
    extraction schema / prompt), instead of a misleading "escalation failed" story.
    """
    from idp_common.models import ProcessingIssue

    if not split_stats_are_notable(stats):
        return []
    assert stats is not None

    unrecoverable = int(stats.get("unrecoverable_rows", 0) or 0)
    escalation_model = stats.get("escalation_model")
    derived = stats.get("derived_batch_size")
    configured = stats.get("configured_batch_size")
    recovered_by_retry = int(stats.get("rows_recovered_by_retry", 0) or 0)
    recovered_by_escalation = int(stats.get("rows_recovered_by_escalation", 0) or 0)
    total_recovered = recovered_by_retry + recovered_by_escalation
    # #1474 scalar rung, counted separately from the row totals above because the
    # units differ — see the recovery rung below.
    fields_recovered = int(stats.get("fields_recovered_by_retry", 0) or 0)
    schema_mismatch_fields = list(stats.get("schema_mismatch_fields") or [])

    # Compose a technical root-cause string shared by all severities.
    parts: list[str] = []
    if confidence_model:
        parts.append(f"confidence model {confidence_model}")
    if geometry_mode:
        parts.append(f"geometry.mode {geometry_mode}")
    if derived is not None and configured is not None:
        parts.append(f"token-aware batch {derived} (configured {configured})")
    if stats.get("truncated_calls"):
        parts.append(f"{stats['truncated_calls']} truncated call(s)")
    if escalation_model:
        parts.append(
            f"escalated to {escalation_model} "
            f"(recovered {recovered_by_escalation} row(s))"
        )
    root_cause = "; ".join(parts)

    # Highest precedence: a schema mismatch is the TRUE root cause when it fired.
    # The unscored rows are not a model/truncation problem — extraction produced a
    # list for an attribute the class schema does not define as an array, so the
    # confidence enhancer collapsed it to one default leaf and reconciliation padded
    # the data rows with null placeholders no model can fill. Name the field(s) and
    # point at the real fix (correct the extraction schema/prompt) so the report
    # doesn't tell a misleading "escalation failed" story.
    if schema_mismatch_fields:
        fields_str = ", ".join(f"'{f}'" for f in schema_mismatch_fields)
        return [
            ProcessingIssue(
                stage="assessment",
                severity="error",
                code="assessment_schema_mismatch",
                message=(
                    f"Extraction returned list-valued data for {fields_str}, which "
                    "the class schema does not define as a list attribute; those "
                    "rows cannot be confidence-scored. This is an extraction/schema "
                    "mismatch — fix the class schema or extraction prompt (a "
                    "stronger confidence model cannot resolve it, so escalation was "
                    "skipped). Consider enabling Advanced (agentic) extraction, "
                    "which validates output against the schema and drops off-schema "
                    "fields before assessment."
                ),
                root_cause=(
                    (root_cause + "; " if root_cause else "")
                    + f"off-schema/non-array attribute(s) {fields_str} extracted as "
                    "list(s); confidence enhancer collapsed to a scalar leaf"
                ),
                section_id=section_id,
                details=dict(stats),
            )
        ]

    # #894: next precedence — a row whose OWN confidence output exceeds the model's
    # cap. The ladder stopped instead of retrying, and the generic
    # "rows could not be scored" message would send the operator to shrink
    # ``list_batch_size``, which cannot help (the batch was already one row).
    oversized_fields = list(stats.get("oversized_row_fields") or [])
    if oversized_fields and unrecoverable > 0:
        fields_str = ", ".join(f"'{f}'" for f in oversized_fields)
        cap = stats.get("oversized_row_output_cap")
        chars = stats.get("oversized_row_chars")
        cls = stats.get("oversized_row_class")
        oversized_model = stats.get("oversized_row_model") or confidence_model
        return [
            ProcessingIssue(
                stage="assessment",
                severity="error",
                code="assessment_row_too_large",
                message=(
                    f"{unrecoverable} row(s) of {fields_str}"
                    + (f" in class '{cls}'" if cls else "")
                    + " have no confidence score: confidence model "
                    f"{oversized_model or '(unknown)'} (max output tokens "
                    f"{cap if cap else 'unknown'}) truncated its response with a "
                    "SINGLE row in the call"
                    + (f" (~{chars} chars serialized)" if chars else "")
                    + ", so no batch size can fit one row and batch shrinking was "
                    "abandoned rather than retried. Fix: choose a confidence model "
                    "with a larger output budget, or make each list item smaller "
                    "(e.g. do not wrap a class that already contains a long inner "
                    "list in a multi-instance list) — reducing "
                    "extraction.confidence.list_batch_size cannot help."
                ),
                root_cause=(
                    (root_cause + "; " if root_cause else "")
                    + f"single row of {fields_str} exceeds the confidence model's "
                    f"output budget (cap {cap if cap else 'unknown'} tokens"
                    + (f", row ~{chars} chars" if chars else "")
                    + ")"
                ),
                section_id=section_id,
                details=dict(stats),
            )
        ]

    if unrecoverable > 0:
        chain = f" after escalation to {escalation_model}" if escalation_model else ""
        # When the wall-clock guard is what stopped recovery, say so HERE rather than
        # relying on the assessment_deadline_reached rung below: that rung is
        # unreachable in this case, because the guard can only fire while rows are
        # still missing, which is exactly the condition this rung matches. Severity
        # stays `error` — rows really are unscored, and the operator impact is the
        # same — but the remedy differs (more Lambda time or less work per section,
        # not a different model), so the cause has to travel with the issue an
        # operator actually sees. See the note on this ladder's ordering above.
        timed_out = bool(stats.get("deadline_reached"))
        # Two different causes reach this rung with the deadline flag set, and they
        # have opposite remedies, so do not give one message for both. If nothing
        # truncated, the rows simply ran out of budget and more time helps. If a call
        # DID truncate, the rows were attempted and the model could not fit them --
        # saying they "were not attempted" would be false, and more time would not
        # help; a smaller batch or a larger-output model is the fix.
        #
        # Both causes can also be true of DIFFERENT rows of one section, and this
        # message cannot split them: ``truncated_calls`` is a section-wide count
        # and ``unrecoverable`` is counted after recovery, so neither attributes a
        # cause to a row. The per-row attribution lives on the row instead, in the
        # ``confidence_reason`` reconciliation and the dispatch guard write
        # (``_UNASSESSED_SHORT_RESPONSE_REASON`` /
        # ``_UNASSESSED_DEADLINE_REASON``), where the boundary is exact. Do not add
        # a third variant here that claims a split these aggregates cannot support.
        truncated_any = bool(stats.get("truncated_calls"))
        if timed_out and not truncated_any:
            budget = (
                " Recovery stopped early to stay inside the Lambda time budget, so "
                "the rows still unscored were not re-attempted rather than proven "
                "unscorable: allow more time (a larger Assessment Lambda timeout) "
                "or reduce the work per section (lower "
                "extraction.confidence.list_batch_size, or smaller sections)."
            )
        elif timed_out:
            budget = (
                " The model truncated its response on these rows AND recovery then "
                "stopped early to stay inside the Lambda time budget, so both apply:"
                " lower extraction.confidence.list_batch_size or use a confidence "
                "model with a larger output budget, and allow more Lambda time."
            )
        else:
            budget = ""
        return [
            ProcessingIssue(
                stage="assessment",
                severity="error",
                code="assessment_incomplete",
                message=(
                    f"{unrecoverable} list row(s) could not be confidence-scored"
                    f"{chain}; those rows have no confidence.{budget}"
                ),
                root_cause=root_cause
                or f"{unrecoverable} rows unrecoverable after self-healing",
                section_id=section_id,
                details=dict(stats),
            )
        ]

    if stats.get("deadline_reached"):
        return [
            ProcessingIssue(
                stage="assessment",
                severity="warning",
                code="assessment_deadline_reached",
                message=(
                    "Confidence self-healing stopped early to stay within the "
                    "Lambda time budget. Every row of the batched list field is "
                    "scored, so no row is known to be missing a score; a later "
                    "section may fare worse, because the budget is per Lambda "
                    "invocation."
                ),
                root_cause=root_cause or "wall-clock budget reached",
                section_id=section_id,
                details=dict(stats),
            )
        ]

    if total_recovered > 0 or fields_recovered > 0:
        # Genuinely self-healed — what was unscored is now scored. Rows and fields
        # are counted in DIFFERENT units and are not summed: a row is one item of a
        # list attribute, a field is a whole non-list attribute the response omitted
        # (#1474). Adding them would produce a number that is true of neither.
        healed: list[str] = []
        if total_recovered > 0:
            healed.append(
                f"{total_recovered} row(s) after batch shrinking"
                + (" and model escalation" if recovered_by_escalation else "")
            )
        if fields_recovered > 0:
            healed.append(f"{fields_recovered} omitted field(s) after re-asking")
        # The batch-shrinking remedy is advice about ROW recovery — a smaller
        # per-row output budget is what shrinking responds to. It does not apply to
        # an omitted field, where the response was well within budget and the model
        # simply did not carry the key, so it is only appended when rows were the
        # thing recovered.
        advice = (
            " (token-inefficient — consider geometry.mode ocr_only or a "
            "larger-output confidence model)."
            if total_recovered > 0
            else ". The extracted values and their confidence are complete."
        )
        return [
            ProcessingIssue(
                stage="assessment",
                severity="info",
                code="assessment_recovered_with_retries",
                message="Confidence recovered: " + "; ".join(healed) + advice,
                root_cause=root_cause,
                section_id=section_id,
                details=dict(stats),
            )
        ]

    # ⚠️ This is the ladder's TERMINAL branch, and it asserts a specific cause, so
    # it must require the evidence for it. It used to be reached unconditionally,
    # which was safe only while every way of being "notable" implied truncation or
    # row trouble. Adding the #1474 scalar counters to ``split_stats_are_notable``
    # broke that premise: a section whose ONLY notable activity was a successful
    # field recovery passed the gate, matched no row-shaped rung above (its
    # ``unrecoverable_rows`` is 0 and ``total_recovered`` counts rows only), and
    # landed here — reporting "the confidence model truncated its output" with
    # ``truncated_calls: 0`` in its own details, which rendered a healthy section as
    # Degraded and pointed the operator at a remedy for a problem it did not have.
    # Measured on a 464-section run: `packet_0024` section 1, 9 fields recovered,
    # nothing truncated.
    #
    # So: no truncation, nothing unscored, nothing recovered — there is nothing to
    # report, and saying so is the honest answer rather than inventing a cause.
    if not stats.get("truncated_calls"):
        return []

    # A call truncated but NOTHING was recovered and nothing is left unscored.
    # Do NOT claim recovery. This is a degraded (warning) outcome — the confidence
    # model hit its output ceiling; on an empty/near-empty list this is usually a
    # downstream symptom of extraction under-producing rows.
    return [
        ProcessingIssue(
            stage="assessment",
            severity="warning",
            code="assessment_truncated",
            message=(
                "The confidence model truncated its output; no rows were scored "
                "by the truncated call. If extraction returned few/no rows this is "
                "usually an extraction shortfall — consider Advanced (agentic) "
                "extraction or a larger-output confidence model."
            ),
            root_cause=root_cause or "confidence model output truncated",
            section_id=section_id,
            details=dict(stats),
        )
    ]


def _ladder_reported_error(ladder_issues: list[Any] | None) -> bool:
    """True when ``build_assessment_issues`` already emitted an **error** issue.

    Used to suppress the coverage rung: the ladder's error rungs
    (``assessment_schema_mismatch``, ``assessment_row_too_large``,
    ``assessment_incomplete``) describe the SAME unscored rows *with a cause
    attached*, so emitting the coverage issue as well double-counts
    ``ProcessingIssueCount`` and can state a second, different row count. It also
    breaks the schema-mismatch rung's deliberate "emitted alone" contract, and would
    append "the extracted values themselves are unaffected" directly beneath a
    diagnosis that says extraction produced off-schema data.

    Accepts ``ProcessingIssue`` objects, plain dicts, or bare code/severity-less
    values, so either composition site can pass whatever it has.
    """
    for issue in ladder_issues or []:
        severity = (
            issue.get("severity")
            if isinstance(issue, dict)
            else getattr(issue, "severity", None)
        )
        if str(severity or "").lower() == "error":
            return True
    return False


def coverage_from_gaps(
    gaps: dict[str, list[int]], extraction_results: dict[str, Any] | None
) -> dict[str, Any]:
    """Confidence coverage over extracted list rows, from an audit's ``gaps``.

    ``scored_rows / expected_rows``, where ``expected_rows`` counts every row of
    every list-valued extracted attribute and a row is *scored* exactly when
    :func:`_row_confidence_missing` says it is not missing. Splitting this out of
    :func:`audit_explainability` means the number a processing issue reports, the
    number a benchmark records and the number a test asserts are one computation
    rather than three — see :func:`confidence_coverage`.

    ``unscored_fraction`` and ``scored_fraction`` are **reporting** values, rounded
    to 4 places so a processing issue's ``details`` reads cleanly. They are not what
    the ``_COVERAGE_SHORTFALL_*`` thresholds are compared against:
    :func:`audit_explainability` divides the two exact integers itself, because
    comparing a rounded ratio moves each rung by up to half a rounding step. At the
    shipped 0.05, 100 unscored rows out of 2001 is 0.04997501…, which rounds to
    exactly 0.05 and would fire a warning the unrounded value does not.

    ``expected_rows_by_field`` is the DENOMINATOR beside the existing
    ``unscored_rows_by_field`` numerator, so a per-field coverage ratio is
    recoverable from the figure a run records. Without it a section with two list
    attributes is unreadable in the one direction that matters: the fractions divide
    by the section-wide row total, so a SHORT attribute that is *wholly* unscored
    beside a large, fully-scored one lands below the warning fraction — and, while it
    is shorter than ``_COVERAGE_SHORTFALL_WARNING_MIN_UNSCORED_ROWS``, below the
    warning rung's absolute ceiling as well — and the ladder's own
    ``unrecoverable_rows`` cannot cover it either, because that counts only the
    LARGEST list field. Both numbers are per field here so that case can be read off
    a recorded artifact rather than reasoned about (#997).
    """
    per_field_expected = {
        f: len(v) for f, v in (extraction_results or {}).items() if isinstance(v, list)
    }
    expected_rows = sum(per_field_expected.values())
    unscored_rows = sum(len(idxs) for idxs in gaps.values())
    scored_rows = expected_rows - unscored_rows
    return {
        "expected_rows": expected_rows,
        "scored_rows": scored_rows,
        "unscored_rows": unscored_rows,
        "unscored_fraction": (
            round(unscored_rows / expected_rows, 4) if expected_rows else 0.0
        ),
        "scored_fraction": (
            round(scored_rows / expected_rows, 4) if expected_rows else None
        ),
        "unscored_rows_by_field": {f: len(idxs) for f, idxs in gaps.items()},
        "expected_rows_by_field": per_field_expected,
    }


def confidence_coverage(
    assessment: dict[str, Any] | None,
    extraction_results: dict[str, Any] | None,
) -> dict[str, Any]:
    """Measure confidence coverage for one section: scored rows over extracted rows.

    The instrument for #997. The ``assessment_coverage_incomplete`` thresholds were
    originally reasoned off the reconciliation code path — a run whose model scored
    every row should land at 0% shortfall — with nothing in this repository
    recording coverage on real output, so the false-positive rate of the warning
    rung was not known. This makes the figure something a caller can record
    unconditionally instead of only learning it when the guard already fired, and
    the committed benchmark grids now carry it: 97.3% of 6,672 coverage-bearing
    document-runs sit at exactly 0 unscored rows, which is what turned the
    thresholds from reasoned into observed. See "Coverage: measured" in this
    package's README for the distribution and what it still cannot answer.

    It deliberately calls :func:`audit_explainability` rather than re-deriving the
    rule. A measurement that reimplements "is this row scored?" measures a
    *different* predicate from the one that ships, and would then agree or disagree
    with the guard for reasons having nothing to do with the data.

    ``assessment`` is the per-field assessment dict — ``explainability_info[0]`` as
    written to a section's ``result.json`` — and ``extraction_results`` is the
    matching ``inference_result``.

    Returns the dict :func:`coverage_from_gaps` describes. ``expected_rows == 0``
    means the section has no list-valued attribute, so coverage is undefined rather
    than perfect: ``scored_fraction`` is ``None`` there, and callers aggregating
    across a corpus must drop those rather than counting them as 100%.
    """
    gaps, _issues = audit_explainability(assessment, extraction_results)
    return coverage_from_gaps(gaps, extraction_results)


def audit_explainability(
    assessment: dict[str, Any] | None,
    extraction_results: dict[str, Any] | None,
    *,
    geometry_mode: str | None = None,
    section_id: str | None = None,
    ladder_issues: list[Any] | None = None,
    geometry_available: bool | None = None,
) -> tuple[dict[str, list[int]], list[Any]]:
    """Verify every extracted value has correctly-structured explainability.

    The completeness gate (plan 1.3): after the ladder runs, confirm the emitted
    assessment actually covers the data. Returns a list of the row indices per
    field that are still un-scored (as a dict) PLUS any structural ``ProcessingIssue``s.
    Checks, per config:

    - Every list row / scalar leaf has a real (non-null) ``confidence``.
    - **Populated non-list fields are present at all (#1474):** one with a value
      and no confidence leaf — or a null one — emits
      ``assessment_fields_unscored``, ``error`` when NO populated field in the
      section is scored and ``warning`` otherwise. This is the check the scalar
      branch's comment claimed and did not perform: it range-checked the leaves it
      found, and an omitted field yields none, so absence was silent. It is kept out
      of ``gaps`` on purpose — see the comment at the emission site for why putting
      it there corrupts the coverage arithmetic.
    - When ``geometry_mode not in (None, "off")``, a confidence leaf carries a
      geometry block (``bbox``/``geometry``) — flagged as a *warning*, not an
      error, since geometry is advisory enrichment. The two halves of this rung ask
      different questions, for reasons measured at the emission site: **any**
      box-less list row reports, while a **scalar** field reports only when no
      populated field in the section carries a box at all, and only when
      ``geometry_available`` is not ``False`` — a document whose OCR backend emitted
      no geometry never attempted a match, so every one of its sections would
      otherwise report with a cause that did not apply. Counting scalars happened
      in neither half before (#1520), so the rung could not fire for a section whose
      fields are all scalars — which is most of them.
    - Confidence values are within [0, 1].
    - **Coverage (#901 item 3):** the share of extracted list rows that actually
      carry a confidence. A materially short section emits
      ``assessment_coverage_incomplete`` — ``warning`` at or above
      ``_COVERAGE_SHORTFALL_WARNING_FRACTION`` of the rows **or** at or above
      ``_COVERAGE_SHORTFALL_WARNING_MIN_UNSCORED_ROWS`` unscored rows in absolute
      terms, whichever comes first, so the band this rung passes in silence does not
      grow with the list (#1495), ``error`` for a *partial* shortfall
      only past ``_COVERAGE_SHORTFALL_ERROR_FRACTION`` **and**
      ``_COVERAGE_SHORTFALL_ERROR_MIN_UNSCORED_ROWS`` absolute unscored rows (a
      fraction alone makes a one-row gap in a four-row list an error), and ``error``
      at any list length when ``scored_rows == 0``, where the section has no
      confidence surface at all rather than a short one — so partial coverage is
      visible instead of the section reporting unqualified success. This is a
      *symptom* report computed from the final data; it deliberately makes no claim
      about the cause.

      Pass ``ladder_issues`` (the return of :func:`build_assessment_issues` for the
      same section) to suppress this rung when the ladder already reported an
      error-severity issue: that issue covers the same rows *with* a cause, so both
      would double-count ``ProcessingIssueCount``. Callers that compose
      ``build_assessment_issues(...) + audit_issues`` should always pass it.

    Returns ``(gaps, issues)`` where ``gaps`` maps ``field -> [missing row idx]``
    (fed back into the ladder once by the caller) and ``issues`` is a list of
    ``ProcessingIssue`` for anything structurally wrong that is NOT just a missing
    confidence (those are represented by the ladder's own split_stats issue) plus
    the coverage-shortfall issue described above.
    """
    from idp_common.models import ProcessingIssue

    gaps: dict[str, list[int]] = {}
    issues: list[ProcessingIssue] = []
    if not isinstance(assessment, dict) or not isinstance(extraction_results, dict):
        return gaps, issues

    want_geometry = bool(geometry_mode) and geometry_mode != "off"
    out_of_range = 0
    missing_geometry_rows = 0
    row_geometry_total = 0
    missing_geometry_scalars = 0
    scalar_geometry_total = 0

    def _leaf_confidences(node: Any) -> list[dict[str, Any]]:
        """All ``{confidence: ...}`` leaves under a row/scalar assessment node."""
        if isinstance(node, dict):
            if "confidence" in node:
                return [node]
            leaves: list[dict[str, Any]] = []
            for v in node.values():
                leaves.extend(_leaf_confidences(v))
            return leaves
        return []

    def _has_geometry(leaf: dict[str, Any]) -> bool:
        geo = leaf.get("geometry") or leaf.get("bbox") or leaf.get("bounding_box")
        return bool(geo)

    def _scalar_leaf_values(node: Any, value: Any) -> list[tuple[dict[str, Any], Any]]:
        """``(leaf, that leaf's OWN value)`` under a non-list field.

        Pairing matters because the populated-ness test is a property of the leaf,
        not of the field holding it: ``_is_populated_value`` is true for the dict
        ``{"State": None, "ZipCode": ""}`` — it is a non-empty container — while
        every leaf beneath it has nothing to locate. Testing the field would count
        those leaves as wanting a box and report that none was found, about values
        that do not exist.

        A group whose extraction value is a plain string (the assessment model split
        one value into sub-keyed fragments) yields ``None`` per child and so is
        counted for nothing, which is the conservative direction: silence about a
        shape this rung cannot reason over beats a note it cannot justify.
        """
        if not isinstance(node, dict):
            return []
        if "confidence" in node:
            return [(node, value)]
        pairs: list[tuple[dict[str, Any], Any]] = []
        for key, child in node.items():
            child_value = value.get(key) if isinstance(value, dict) else None
            pairs.extend(_scalar_leaf_values(child, child_value))
        return pairs

    for field, data_val in extraction_results.items():
        assessed = assessment.get(field)
        if isinstance(data_val, list):
            if not isinstance(assessed, list):
                gaps[field] = list(range(len(data_val)))
                continue
            # Audit EVERY data row. A trailing row the model omitted (assessed
            # shorter than data) is a genuine gap the completeness gate must catch —
            # iterating only min(len) would silently under-report exactly those
            # missing rows.
            for i in range(len(data_val)):
                if i >= len(assessed) or _row_confidence_missing(assessed[i]):
                    gaps.setdefault(field, []).append(i)
                    continue
                for leaf in _leaf_confidences(assessed[i]):
                    conf = leaf.get("confidence")
                    if isinstance(conf, (int, float)) and not (0.0 <= conf <= 1.0):
                        out_of_range += 1
                # Geometry is counted per leaf against the leaf's OWN value, the same
                # test the scalar half applies. Counting every scored row leaf
                # regardless would make the two halves disagree: a list of scored but
                # empty cells would be the section's only counted leaves, so
                # ``nothing_located`` would hold and the note would say nothing was
                # located about values that are not on the page — the false alarm the
                # scalar threshold exists to avoid.
                if want_geometry:
                    for leaf, leaf_value in _scalar_leaf_values(
                        assessed[i], data_val[i]
                    ):
                        if leaf.get("confidence") is None:
                            continue
                        if not _is_populated_value(leaf_value):
                            continue
                        row_geometry_total += 1
                        if not _has_geometry(leaf):
                            missing_geometry_rows += 1
        else:
            # Scalar/group: verify a confidence leaf exists and is in range.
            #
            # The range half only ever examined leaves it FOUND, so the comment's
            # first clause was not implemented: for an omitted field ``assessed``
            # is None, ``_leaf_confidences`` returns [], and the loop body never
            # ran — absence produced nothing to check and the audit stayed silent
            # on the one thing it was looking at (#1474). Presence is now its own
            # question, asked below over every populated non-list field at once.
            for leaf in _leaf_confidences(assessed):
                conf = leaf.get("confidence")
                if isinstance(conf, (int, float)) and not (0.0 <= conf <= 1.0):
                    out_of_range += 1
            # Geometry was counted in the list branch only, so this rung could not
            # fire for a scalar field at all — the same row/scalar asymmetry as
            # #1474. Measured over 571 real sections: **no** list leaf was
            # scored-but-box-less, while 495 scalar ones were, in 222 sections. The
            # rung was therefore counting the case that does not arise and
            # structurally blind to the one that does (#1520).
            #
            # Each leaf is tested against its OWN value rather than the field's —
            # see ``_scalar_leaf_values`` for why a group makes those differ.
            if want_geometry:
                for leaf, leaf_value in _scalar_leaf_values(assessed, data_val):
                    if leaf.get("confidence") is None:
                        continue
                    if not _is_populated_value(leaf_value):
                        continue
                    scalar_geometry_total += 1
                    if not _has_geometry(leaf):
                        missing_geometry_scalars += 1

    if out_of_range:
        issues.append(
            ProcessingIssue(
                stage="assessment",
                severity="warning",
                code="assessment_confidence_out_of_range",
                message=f"{out_of_range} confidence value(s) fell outside [0,1].",
                root_cause="model emitted out-of-range confidence",
                section_id=section_id,
                details={"out_of_range_leaves": out_of_range},
            )
        )
    # A section where NOTHING was located is the scalar half's condition, and it is
    # deliberately not "any box-less scalar".
    #
    # ⚠️ Reporting per leaf here would be noise, measured: it fires on 40% of real
    # sections, and the largest single contributor is ``Language`` (values like
    # "English"), followed by ``LetterType``/``MemoType``/``FormType`` — fields whose
    # value is the model's characterization of the document and is nowhere on the
    # page, so no box can exist for them and their absence is the correct outcome
    # rather than a defect. An info note that is usually about nothing is how
    # ``extraction_sparse`` became background, and an operator learns to ignore the
    # surface rather than the code.
    #
    # "No populated field in the section carries a box" is a different statement and
    # one worth making: the highlight feature produced nothing at all there, which an
    # operator opening the section will see and cannot otherwise explain. It fires on
    # 2% of the same corpus. The shape mirrors the ``scored_fields <= 0`` condition
    # this function already uses one rung down, so the two rungs read alike.
    # ⚠️ The condition spans BOTH halves, because "no scalar carries a box" is a
    # much weaker statement than the one this rung makes and a far more common
    # state: one unmatched ``Language`` beside a fully grounded table satisfies it,
    # and a note claiming nothing was located would be a plain false alarm there.
    geometry_total = row_geometry_total + scalar_geometry_total
    geometry_missing = missing_geometry_rows + missing_geometry_scalars
    # ⚠️ ``geometry_available=False`` means no page carried OCR geometry at all, so
    # no match was ever attempted. Every section of such a document satisfies
    # "nothing was located", and the rung would publish ``root_cause="value could
    # not be matched to OCR lines"`` about work that never ran — on every section at
    # once, which an operator cannot act on per section because the cause is the
    # document's OCR backend. The 2% figure above is measured where geometry IS
    # available and says nothing about this population, so the rung declines it
    # rather than reporting it with a cause it cannot support. ``None`` means the
    # caller did not say, and is treated as available so an existing caller keeps
    # its behaviour.
    nothing_located = geometry_total > 0 and geometry_missing == geometry_total
    # Gating the WHOLE emission, not just ``nothing_located``: with no geometry
    # anywhere, every scored populated leaf is box-less, so a section holding a list
    # would still report through ``missing_geometry_rows`` and blame
    # ``geometry.mode`` for a match that was never attempted. Suppressing one half
    # and not the other is the shape that makes a note hard to read rather than
    # merely noisy.
    #
    # ⚠️ **Only under ``ocr_only``, because only there is the premise true.** That
    # mode derives every box from value-matching, so no OCR geometry means no match
    # was attempted. Under ``llm_grounded`` the model emits the boxes and OCR only
    # corrects them, so a box-less leaf on a backend that carries no geometry is a
    # genuine model omission — which is precisely what the ``root_cause`` below
    # reports for that mode, and suppressing it would make that branch unreachable
    # on every such backend.
    suppressed_no_ocr_geometry = (
        geometry_mode == "ocr_only" and geometry_available is False
    )
    if not suppressed_no_ocr_geometry and (missing_geometry_rows or nothing_located):
        issues.append(
            ProcessingIssue(
                stage="assessment",
                severity="info",
                code="assessment_geometry_incomplete",
                # The two conditions report different things, so they say different
                # things: summing both counts under the list half's wording would
                # publish a figure including scalars this rung declines to report
                # individually.
                #
                # ⚠️ Written inline rather than assigned to a local first, because
                # `scripts/tests/test_info_code_ui_parity.py` reads this argument
                # from source to check the code reports an absence and not a repair.
                # A bare name defeats that reader — it fails loudly rather than
                # passing vacuously — and a conditional expression keeps **both**
                # messages in its view.
                message=(
                    f"No scored field in this section has a bounding box under "
                    f"geometry.mode '{geometry_mode}' ({geometry_missing} leaf/leaves)."
                    if nothing_located
                    else f"{missing_geometry_rows} scored leaf/leaves have no bounding "
                    f"box under geometry.mode '{geometry_mode}'."
                ),
                root_cause=(
                    "value could not be matched to OCR lines"
                    if geometry_mode == "ocr_only"
                    else "model omitted a box for some cells"
                ),
                section_id=section_id,
                details={
                    # Stays list-rows-only, which is what it counted before the
                    # scalar half existed, so its definition is unchanged. ⚠️ The
                    # VALUE can be lower for identical input, because a row leaf
                    # whose own value is empty is no longer counted — which is what
                    # a consumer comparing runs across an upgrade will notice. The
                    # new keys carry the rest.
                    "missing_geometry_leaves": missing_geometry_rows,
                    "missing_geometry_rows": missing_geometry_rows,
                    "row_leaves_wanting_geometry": row_geometry_total,
                    "missing_geometry_scalars": missing_geometry_scalars,
                    "scalar_leaves_wanting_geometry": scalar_geometry_total,
                    "nothing_located": nothing_located,
                },
            )
        )

    # Unscored POPULATED non-list fields (#1474). Reported separately from the
    # coverage rung below, for two reasons that both matter:
    #
    # 1. These findings must NOT go into ``gaps``. That dict is keyed field -> row
    #    INDEX and its lengths are the numerator ``coverage_from_gaps`` divides by a
    #    denominator counting list rows only, so a scalar entry there makes
    #    ``unscored_rows`` exceed ``expected_rows`` and drives ``scored_rows``
    #    negative — a corrupted measurement reported as a fixed bug.
    # 2. The coverage rung cannot reach this section at all: its denominator is
    #    ``expected_rows``, which counts list rows, and the rung is gated on that
    #    being non-zero. A form with ten scalar attributes and no list has a zero
    #    denominator, so no share of it is ever unscored enough to report. That is
    #    why the measured section showed ``Status: SUCCESS`` with a tick beside
    #    Confidence while three of its six populated fields carried none.
    #
    # Whether the coverage DENOMINATOR should also count scalar leaves is a separate
    # question with a published-metric consequence (``confidence_coverage`` feeds the
    # benchmark ``conf_coverage`` column, defined over list rows, and the committed
    # grids were measured that way), so it is not answered here. This issue makes the
    # shortfall visible without redefining that number.
    #
    # Deliberately NOT suppressed by ``ladder_issues``, unlike the coverage rung: a
    # ladder error is about list rows, these are different values, and reporting both
    # is two findings rather than one counted twice.
    unscored_fields = _missing_scalar_fields(assessment, extraction_results)
    if unscored_fields:
        populated_fields = [
            f
            for f, v in extraction_results.items()
            if not isinstance(v, list) and _is_populated_value(v)
        ]
        scored_fields = len(populated_fields) - len(unscored_fields)
        named = ", ".join(f"'{f}'" for f in unscored_fields[:5])
        if len(unscored_fields) > 5:
            named += f", +{len(unscored_fields) - 5} more"
        # ``scored_fields == 0`` is the limit case rather than a partial shortfall,
        # the same distinction the coverage rung draws: there is no confidence
        # surface over this section's fields at all, so no threshold applies to any
        # of them. A partial shortfall stays a warning at any count — no fraction is
        # imposed here, because the thresholds in this module are measured rather
        # than argued and there is no distribution for scalar omission yet.
        # ``unrecoverable_fields`` in split_stats is what will supply one.
        severity = "error" if scored_fields <= 0 else "warning"
        if scored_fields <= 0:
            message = (
                f"None of the {len(populated_fields)} populated field(s) in this "
                f"section carry a confidence score ({named}), so it has no "
                "confidence surface at all and threshold-based review (HITL) does "
                "not apply to any of it. The extracted values themselves were "
                "kept; treat every field as unverified."
            )
        else:
            message = (
                f"{len(unscored_fields)} of {len(populated_fields)} populated "
                f"field(s) carry no confidence score ({named}). The extracted "
                "values themselves are unaffected, but confidence-based review "
                "(HITL thresholds) does not cover these fields, and neither does "
                "the bounding-box overlay — treat them as unverified."
            )
        issues.append(
            ProcessingIssue(
                stage="assessment",
                severity=severity,
                code="assessment_fields_unscored",
                message=message,
                # Says what is true of the data, not what the recovery rung did.
                # "re-asking did not recover them" would be false whenever the
                # rung did not run — the wall-clock guard refuses a round, and a
                # direct caller of this gate has no rung at all — and this gate
                # is a symptom report computed from the final assessment, which
                # cannot see which rungs were spent.
                root_cause=(
                    "the confidence response did not score these fields and "
                    "recovery did not fill them in"
                ),
                section_id=section_id,
                details={
                    "unscored_fields": unscored_fields,
                    "populated_fields": len(populated_fields),
                    "scored_fields": max(scored_fields, 0),
                },
            )
        )

    # Coverage shortfall (#901 item 3): make PARTIAL confidence coverage visible.
    # The per-field gaps above are computed anyway but were previously discarded by
    # every caller, so a section could come back with a fraction of its rows scored
    # and still report unqualified success. Thresholds and their rationale live on
    # _COVERAGE_SHORTFALL_* above.
    #
    # Suppressed entirely when the ladder already emitted an error for this section (see
    # ``ladder_issues``): that issue is the same shortfall with a cause attached, and
    # emitting both double-counts ProcessingIssueCount with two counts that can
    # legitimately disagree (``unrecoverable_rows`` tracks only the largest list
    # field; this audit counts every list field).
    coverage = coverage_from_gaps(gaps, extraction_results)
    total_list_rows = coverage["expected_rows"]
    unscored_list_rows = coverage["unscored_rows"]
    if total_list_rows and not _ladder_reported_error(ladder_issues):
        # The EXACT ratio, not coverage["unscored_fraction"] — that one is rounded to
        # 4 places for reporting, and comparing the rounded value moves every rung by
        # up to half a rounding step. 100 unscored of 2001 is 0.04997501…, which
        # rounds to exactly 0.05 and would fire a warning that the threshold does not
        # actually call for.
        shortfall = unscored_list_rows / total_list_rows
        # Two instruments, deliberately: the fraction answers "can this section's
        # confidence surface still be trusted as a whole", the absolute ceiling
        # answers "is this more unreviewable data than a reviewer can hand-check",
        # and the second question does not scale with the list (#1495).
        if (
            shortfall >= _COVERAGE_SHORTFALL_WARNING_FRACTION
            or unscored_list_rows >= _COVERAGE_SHORTFALL_WARNING_MIN_UNSCORED_ROWS
        ):
            scored = coverage["scored_rows"]
            # A PARTIAL shortfall needs BOTH a large proportion and a large absolute
            # number of unscored rows to be an error — see
            # _COVERAGE_SHORTFALL_ERROR_MIN_UNSCORED_ROWS. ``scored == 0`` is not a
            # partial shortfall: the section has no confidence surface at all, which
            # is the limit case of the condition the error rung reports, so the
            # absolute floor does not apply to it (#997 — measured; see the threshold
            # comment block above for the 21 runs that establish it).
            severity = (
                "error"
                if (
                    scored == 0
                    or (
                        shortfall >= _COVERAGE_SHORTFALL_ERROR_FRACTION
                        and unscored_list_rows
                        >= _COVERAGE_SHORTFALL_ERROR_MIN_UNSCORED_ROWS
                    )
                )
                else "warning"
            )
            worst = sorted(gaps.items(), key=lambda kv: -len(kv[1]))[:3]
            worst_str = ", ".join(f"'{f}' ({len(idxs)} row(s))" for f, idxs in worst)
            # No row scored at all is a different statement from partial coverage:
            # "covers only part of this section" is false at zero, and claiming the
            # extracted data is fine is a claim this audit cannot make when nothing
            # was scored (the cause may be upstream of confidence entirely).
            if scored == 0:
                message = (
                    f"None of the {total_list_rows} extracted list row(s) carry a "
                    f"confidence score ({worst_str}), so this section has no "
                    "confidence surface at all and confidence-based review (HITL "
                    "thresholds) does not apply to any of it. The extracted values "
                    "themselves were kept; treat every row as unverified."
                )
            elif shortfall < _COVERAGE_SHORTFALL_WARNING_FRACTION:
                # Reached on the absolute ceiling alone, so the share is small and
                # leading with it would understate the finding: "96% of rows carry a
                # confidence score" is the true sentence about 115 unscored rows of
                # 3,200 that a reader would act least on. Lead with the row count,
                # which is the quantity this rung is about (#1495). The message says
                # what is true of the document, not how the guard decided — the
                # reasoning for the rung lives on the constant above.
                message = (
                    f"{unscored_list_rows} of {total_list_rows} extracted list "
                    f"row(s) carry no confidence score ({worst_str}). That is only "
                    f"{shortfall:.1%} of the section, so confidence-based review "
                    "(HITL thresholds) still covers most of it — but it does not "
                    "cover these rows, and there are enough of them to need "
                    "checking individually. The extracted values themselves are "
                    "unaffected; treat the unscored rows as unverified."
                )
            else:
                message = (
                    f"Only {scored} of {total_list_rows} extracted list row(s) "
                    f"({(1 - shortfall):.0%}) carry a confidence score; "
                    f"{unscored_list_rows} row(s) are unscored ({worst_str}). "
                    "The extracted values themselves are unaffected, but "
                    "confidence-based review (HITL thresholds) covers only part "
                    "of this section — treat unscored rows as unverified."
                )
            issues.append(
                ProcessingIssue(
                    stage="assessment",
                    severity=severity,
                    code="assessment_coverage_incomplete",
                    message=message,
                    root_cause=(
                        f"{unscored_list_rows}/{total_list_rows} list rows have no "
                        "confidence after the self-healing ladder finished"
                    ),
                    section_id=section_id,
                    # The SAME dict the measurement instrument returns, so the
                    # figure in a processing issue and the figure a benchmark or a
                    # test records can never be two different computations.
                    details=dict(coverage),
                )
            )
    return gaps, issues


def _mark_halving_stopped(row_assess: Any, data_row: Any) -> Any:
    """Give the padding of a not-halved truncated batch its real reason.

    Only padding reconciliation made for a row the truncated reply did not reach
    (a leaf carrying :data:`_UNASSESSED_SHORT_RESPONSE_REASON`) is relabelled,
    at the row's top level: a padded group column keeps the generic reason.
    Every leaf the reply did return is kept as it is, scored or null, as is a
    leaf reconciliation added for another reason (an omitted or echoed column):
    replacing a partly scored row wholesale would discard the real scores in it.
    """
    if row_assess is None:
        return _row_placeholder(data_row, _UNASSESSED_HALVING_STOPPED_REASON)
    if not isinstance(row_assess, dict):
        return row_assess

    def _relabel(leaf: Any) -> Any:
        if (
            isinstance(leaf, dict)
            and leaf.get("confidence") is None
            and leaf.get("confidence_reason") == _UNASSESSED_SHORT_RESPONSE_REASON
        ):
            return {**leaf, "confidence_reason": _UNASSESSED_HALVING_STOPPED_REASON}
        return leaf

    if "confidence" in row_assess:
        return _relabel(row_assess)
    return {key: _relabel(leaf) for key, leaf in row_assess.items()}


def _assess_slice_adaptive(
    one_call,
    *,
    base_results: dict[str, Any],
    big_field: str,
    rows: list[Any],
    reconcile,
    stats: dict[str, Any],
    min_slice: int = 1,
    deadline_epoch: float | None = None,
    model_id: str | None = None,
    halving_breaker: threading.Event | None = None,
) -> dict[str, Any]:
    """Assess ``rows`` for ``big_field`` and, if the model TRUNCATES the response
    (``AssessmentCoreResult.truncated``), recursively halve the slice and retry
    until it parses or the slice reaches ``min_slice`` rows.

    A truncated call yields unparseable JSON → default/placeholder scores for the
    whole slice, so retrying the *same* size is futile; the output is too big for
    the model's cap (common with ``geometry.mode: llm``, which adds a bounding box
    per cell). Halving shrinks the output until it fits. Records activity in
    ``stats`` for downstream visibility. Sequential (no fan-out), consistent with
    the batcher's cost model.

    **Wall-clock guard (1.5):** ``deadline_epoch`` (absolute epoch seconds) bounds
    the recursion — each halving step doubles the number of sequential model calls,
    so a small-cap model that keeps truncating (e.g. Nova Lite over an
    ``llm_grounded`` batch too large for its output cap) can otherwise fan a single
    batch into dozens of ~60s calls and run a shard/merge Lambda into its 900s
    wall. When the next call wouldn't fit before the deadline (minus safety
    reserve), the recursion stops, flags ``deadline_reached``, and keeps the
    truncated slice's best-effort scores rather than risk a hard task timeout.
    No-op when ``deadline_epoch`` is None (local / no context).

    **Terminal condition (#894):** when the call carries exactly ONE row and the
    response STILL truncates, halving has nowhere left to go — that single row's
    confidence output does not fit the model's cap, so no batch size can work. The
    condition is recorded via :func:`_record_oversized_row` (which also names
    ``model_id`` and its output cap in the log) and the caller's retry rung is
    skipped, instead of spending further rungs re-running the same impossible call
    and then reporting a generic "rows could not be scored".

    **Halving breaker:** ``halving_breaker`` is shared by every batch of one
    primary pass. The terminal condition above sets it, and from then on a
    truncated batch of any size in that pass is not halved: the rows its reply
    did not reach get :data:`_UNASSESSED_HALVING_STOPPED_REASON` (leaves the
    reply returned are kept, see :func:`_mark_halving_stopped`), and its
    unscored rows go to the ladder, which
    for an oversized field skips the same-model retry and escalates at most
    once. When one row cannot fit, the cause is usually shared by the other
    batches (a long list sent with every batch, or rows of the same shape), and
    halving each of them to single rows multiplied calls that all ended the
    same way. With the breaker, a sequential pass of N batches makes at most one
    bisection's worth of calls plus one call per other batch; in the concurrent
    fan-out, a batch already halving when the breaker trips stops at its next
    split.

    Returns ``{"rows": [per-row assessment...], "scalars": {enhanced non-big
    fields}, "alerts": [...], "metering": {...}, "duration": float}`` where
    ``rows`` is index-aligned to the input ``rows``.
    """
    slice_results = dict(base_results)
    slice_results[big_field] = rows
    core = one_call(slice_results)
    _record_min_batch(stats, len(rows))

    truncated = bool(getattr(core, "truncated", False))
    should_split = truncated and len(rows) > min_slice and len(rows) > 1
    if truncated:
        stats["truncated_calls"] += 1

    # #894 terminal condition: one row in the call and it STILL truncated. Halving
    # is exhausted and re-running is futile — record the real cause (row too large
    # for this model's output cap) so the caller skips the retry rung and the
    # operator gets an actionable message instead of "shrink the batch size".
    if truncated and len(rows) == 1:
        _record_oversized_row(
            stats, big_field=big_field, row=rows[0], model_id=model_id
        )
        if halving_breaker is not None:
            halving_breaker.set()
    halving_stopped = (
        should_split and halving_breaker is not None and halving_breaker.is_set()
    )
    if halving_stopped:
        should_split = False
        stats["halving_stopped_calls"] = stats.get("halving_stopped_calls", 0) + 1
        logger.warning(
            "Assessment truncated for '%s' over %d rows; not halving, because a "
            "single row has already run out of the model's output budget in this "
            "pass. These rows go to the recovery ladder.",
            big_field,
            len(rows),
        )

    # Wall-clock guard: a split doubles the number of sequential calls, so stop
    # recursing when the two halves (each ~ one model call) wouldn't fit before the
    # deadline. Estimate from the call we just made (its real duration), floored at
    # _ESTIMATED_MODEL_CALL_SECONDS.
    if should_split and deadline_epoch is not None:
        est_call_seconds = max(
            float(getattr(core, "duration_seconds", 0.0) or 0.0),
            _ESTIMATED_MODEL_CALL_SECONDS,
        )
        if not _deadline_allows(deadline_epoch, est_call_seconds):
            stats["deadline_reached"] = True
            logger.warning(
                "Assessment adaptive-split for '%s' stopping early (%d rows): "
                "wall-clock deadline reached; keeping best-effort scores.",
                big_field,
                len(rows),
            )
            should_split = False

    if not should_split:
        enhanced = reconcile(
            _assessment_object(core, f"'{big_field}' over {len(rows)} rows"),
            slice_results,
        )
        enhanced_rows = (
            enhanced.get(big_field) if isinstance(enhanced.get(big_field), list) else []
        )
        # Pad/truncate to exactly len(rows) so indices stay aligned.
        enhanced_rows = list(enhanced_rows)[: len(rows)]
        if halving_stopped:
            enhanced_rows = [
                _mark_halving_stopped(
                    enhanced_rows[i] if i < len(enhanced_rows) else None, rows[i]
                )
                for i in range(len(rows))
            ]
        scalars = {k: v for k, v in enhanced.items() if k != big_field}
        return {
            "rows": enhanced_rows,
            "scalars": scalars,
            "alerts": list(core.confidence_threshold_alerts or []),
            "metering": core.metering or {},
            "duration": core.duration_seconds or 0.0,
        }

    # Truncated with room to shrink: split in half and recurse.
    stats["splits"] += 1
    mid = len(rows) // 2
    logger.warning(
        "Assessment truncated for '%s' over %d rows; splitting into %d + %d "
        "and retrying with smaller batches.",
        big_field,
        len(rows),
        mid,
        len(rows) - mid,
    )
    left = _assess_slice_adaptive(
        one_call,
        base_results=base_results,
        big_field=big_field,
        rows=rows[:mid],
        reconcile=reconcile,
        stats=stats,
        min_slice=min_slice,
        deadline_epoch=deadline_epoch,
        model_id=model_id,
        halving_breaker=halving_breaker,
    )
    right = _assess_slice_adaptive(
        one_call,
        base_results=base_results,
        big_field=big_field,
        rows=rows[mid:],
        reconcile=reconcile,
        stats=stats,
        min_slice=min_slice,
        deadline_epoch=deadline_epoch,
        model_id=model_id,
        halving_breaker=halving_breaker,
    )
    # The truncated parent call still consumed real output tokens (and wall
    # time) before we decided to split — fold its metering/duration in so cost
    # dashboards reflect the TRUE spend, including the wasted truncated attempt.
    # (Discarding it would under-report cost by exactly the wasted work this
    # feature exists to make visible.)
    merged_metering = utils.merge_metering_data(left["metering"], right["metering"])
    merged_metering = utils.merge_metering_data(merged_metering, core.metering or {})
    # Scalars come from the first (left) sub-slice; both carry the same context.
    return {
        "rows": left["rows"] + right["rows"],
        "scalars": left["scalars"] or right["scalars"],
        "alerts": dedupe_alerts(left["alerts"] + right["alerts"]),
        "metering": merged_metering,
        "duration": left["duration"]
        + right["duration"]
        + (core.duration_seconds or 0.0),
    }


def _confidence_output_cap(model_id: str | None) -> int | None:
    """The confidence model's output cap, or None when it is unknown.

    None makes ``bedrock.sizing`` use its conservative fallback cap, the same one
    :func:`compute_token_aware_batch_size` sizes against for that model.
    """
    if not model_id:
        return None
    from idp_common.bedrock.model_utils import get_model_max_output_tokens

    try:
        return get_model_max_output_tokens(model_id)
    except Exception:  # noqa: BLE001 - unknown model → conservative fallback cap
        return None


def _deadline_placeholders(scope: dict[str, Any]) -> dict[str, Any]:
    """Unscored placeholders for a scope no call was made for (deadline stop)."""
    out: dict[str, Any] = {}
    for key, value in scope.items():
        if isinstance(value, list):
            out[key] = [_row_placeholder(v, _UNASSESSED_DEADLINE_REASON) for v in value]
        elif _is_populated_value(value):
            out[key] = _row_placeholder(value, _UNASSESSED_DEADLINE_REASON)
    return out


class _CallTimer:
    """Delegates to a confidence service and records its slowest single call.

    The separate-scope path prices the next scope at ONE call, the rule every
    other dispatch here follows. A scope can make many calls (a list sliced into
    batches, recovery rungs), so timing the whole scope would price the next one
    at several calls and refuse work the remaining time could hold.
    """

    def __init__(self, service: Any) -> None:
        self._service = service
        self._lock = threading.Lock()
        self.slowest = 0.0

    def assess_results(self, **kwargs: Any) -> Any:
        started = time.time()
        try:
            return self._service.assess_results(**kwargs)
        finally:
            elapsed = time.time() - started
            with self._lock:
                self.slowest = max(self.slowest, elapsed)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._service, name)


def _own_batch_capacity(
    model_id: str | None, rows: list[Any], geometry_mode: str | None
) -> int:
    """Rows of ``rows`` one confidence call on ``model_id`` carries on its own.

    Measured against the model's capacity with no operator ceiling, so a pinned
    ``list_batch_size: 1`` does not give every two-row list a call of its own.
    A list whose rows are not objects (strings, numbers) is counted as one leaf a
    row through ``bedrock.sizing`` directly: the value-length fallback in
    :func:`compute_token_aware_batch_size` would import the extraction package
    into the Assessment Lambda for it.
    """
    if count_row_columns(rows) is not None:
        return compute_token_aware_batch_size(model_id, rows, geometry_mode, 0)
    from idp_common.bedrock.sizing import confidence_rows_per_call

    return max(
        1,
        confidence_rows_per_call(
            _confidence_output_cap(model_id), 1, geometry_mode, model_id=model_id
        ),
    )


def _assess_in_separate_scopes(
    assess_scope: Callable[[dict[str, Any]], dict[str, Any]],
    *,
    slowest_call: Callable[[], float],
    extraction_results: dict[str, Any],
    sliced_key: str,
    confidence_model_id: str | None,
    geometry_mode: str | None,
    configured_batch_size: int,
    deadline_epoch: float | None,
    class_label: str,
    class_schema: dict[str, Any] | None,
    default_confidence_threshold: float | None,
    separated_lists: list[str] | None = None,
) -> dict[str, Any]:
    """Score a section whose fixed part does not fit beside one row of its list,
    or whose fixed part holds a list too long to send unbatched.

    ``assess_results_batched`` slices the longest list and sends every other field
    with each slice. When that fixed part alone leaves no room for one row under
    the confidence model's output cap, every slice is bound to truncate (#2805:
    13 one-row calls, each returning exactly the 10,000-token cap). Here the
    section is split into SCOPES instead: the fixed part packed into groups whose
    estimated output fits the cap
    (:func:`idp_common.bedrock.sizing.partition_confidence_fields`), then the
    sliced list on its own. Each scope goes through ``assess_scope`` (the batcher
    itself), so a scope keeps list batching, the adaptive splitter, the retry and
    escalation rungs and the scalar rung. Every top-level field is in exactly one
    scope, and only that scope's answer for it is kept, so every field and every
    row is scored once.

    ``separated_lists`` names the second case: lists in the fixed part that are
    longer than the batch the batcher would give each on its own. Sent with every
    slice, such a list escapes the per-call row ceiling and is re-emitted by every
    call; on Amazon Nova Lite a 99-row list sent that way looped past its last row
    to the output budget on every call, each one-row slice included, so the
    splitter bisected every batch to single rows and reported an 83-character row
    as too large for the cap. Scoring it in its own scope batches it like any
    other list. The scopes are formed the same way in both cases.

    Recursion terminates: every scope holds fewer top-level fields than the
    section, and a scope holding only a list has no fixed part to overflow.

    The wall-clock guard is checked before each scope at the price of one call:
    the slowest single call measured so far (``slowest_call``), as on the batch
    path, never the duration of a whole earlier scope. A refused scope and
    every scope after it come back as unscored placeholders carrying the deadline
    reason, with ``deadline_reached`` set.
    """
    from idp_common.bedrock.sizing import partition_confidence_fields

    fixed = {k: v for k, v in extraction_results.items() if k != sliced_key}
    groups = partition_confidence_fields(
        fixed, _confidence_output_cap(confidence_model_id), geometry_mode
    )
    scopes = [{k: fixed[k] for k in group} for group in groups]
    scopes.append({sliced_key: extraction_results[sliced_key]})
    if separated_lists:
        logger.warning(
            "assess_results_batched: %s would ride every '%s' batch unbatched, and "
            "each is longer than one confidence call on %s carries on its own. "
            "Scoring the section in %d separate scope(s) instead: %d for the other "
            "fields and 1 for '%s' on its own, so every list is batched.",
            ", ".join(f"'{k}'" for k in separated_lists),
            sliced_key,
            confidence_model_id or "the confidence model",
            len(scopes),
            len(groups),
            sliced_key,
        )
    else:
        logger.warning(
            "assess_results_batched: the fields that ride every '%s' batch leave no "
            "room for one row under the output cap of %s, so every batch would "
            "truncate. Scoring the section in %d separate scope(s) instead: %d for "
            "the other fields and 1 for '%s' on its own (#2805).",
            sliced_key,
            confidence_model_id or "the confidence model",
            len(scopes),
            len(groups),
            sliced_key,
        )

    merged_assessment: dict[str, Any] = {}
    merged_alerts: list[dict[str, Any]] = []
    merged_metering: dict[str, Any] = {}
    duration_seconds = 0.0
    parsing_succeeded = True
    stats: dict[str, Any] | None = None
    deadline_stop = False
    skipped_rows = 0
    scope_count = 0
    for scope in scopes:
        if deadline_stop or not _deadline_allows(
            deadline_epoch, max(_ESTIMATED_MODEL_CALL_SECONDS, slowest_call())
        ):
            if not deadline_stop:
                logger.warning(
                    "assess_results_batched: stopping before scope %s - the "
                    "remaining invocation time cannot hold another confidence "
                    "call; leaving it and any later scope unscored (#1488).",
                    list(scope),
                )
            deadline_stop = True
            merged_assessment.update(_deadline_placeholders(scope))
            skipped_rows += sum(len(v) for v in scope.values() if isinstance(v, list))
            scope_count += 1
            continue
        out = assess_scope(scope)
        scope_assessment = out.get("assessment") or {}
        for key in scope:
            if key in scope_assessment:
                merged_assessment[key] = scope_assessment[key]
        merged_alerts.extend(out.get("alerts") or [])
        merged_metering = utils.merge_metering_data(
            merged_metering, out.get("metering") or {}
        )
        duration_seconds += float(out.get("duration_seconds") or 0.0)
        parsing_succeeded = parsing_succeeded and bool(out.get("parsing_succeeded"))
        stats = merge_split_stats(stats, out.get("split_stats"))
        # A scope that was itself split counts as the scopes it was scored in.
        scope_count += int((out.get("split_stats") or {}).get("separate_scopes") or 1)

    split_stats = stats or _new_split_stats()
    split_stats["configured_batch_size"] = configured_batch_size
    split_stats["separate_scopes"] = scope_count
    for fld in separated_lists or []:
        if fld not in split_stats["separated_lists"]:
            split_stats["separated_lists"].append(fld)
    if deadline_stop:
        split_stats["deadline_reached"] = True
        split_stats["unrecoverable_rows"] = (
            split_stats.get("unrecoverable_rows", 0) + skipped_rows
        )

    # Extraction order, then the same final alignment the single-call and batched
    # paths end with (pads anything no scope returned).
    ordered = {
        k: merged_assessment[k] for k in extraction_results if k in merged_assessment
    }
    ordered = reconcile_assessment_to_data(
        ordered, extraction_results, class_schema=class_schema
    )
    split_stats["unrecoverable_fields"] = len(
        _missing_scalar_fields(ordered, extraction_results)
    )
    if split_stats.get("oversized_row_fields"):
        split_stats["oversized_row_class"] = class_label
    if class_schema is not None and default_confidence_threshold is not None:
        _, merged_alerts = enrich_assessment_with_thresholds(
            ordered, class_schema, default_confidence_threshold
        )
    return {
        "assessment": ordered,
        "alerts": dedupe_alerts(merged_alerts),
        "metering": merged_metering,
        "parsing_succeeded": parsing_succeeded,
        "duration_seconds": duration_seconds,
        "split_stats": split_stats,
    }


def assess_results_batched(
    assessment_service: Any,
    *,
    class_label: str,
    extraction_results: dict[str, Any],
    document_text: str,
    page_images: list[Any],
    batch_size: int,
    ocr_text_confidence: str = "",
    page_texts: list[str] | None = None,
    max_retries: int = 2,
    confidence_model_id: str | None = None,
    geometry_mode: str | None = None,
    escalation_enabled: bool = False,
    escalation_model: str | None = None,
    max_escalation_rounds: int = 2,
    deadline_epoch: float | None = None,
    max_concurrent_batches: int = 1,
    class_schema: dict[str, Any] | None = None,
    default_confidence_threshold: float | None = None,
) -> dict[str, Any]:
    """Assess one scope, batching large list fields across multiple inferences.

    A single assessment call over a large list (e.g. 120 transaction rows) is
    unreliable — the model under-enumerates or omits the list, leaving rows
    unassessed. When the largest list field exceeds ``batch_size``, the list is
    sliced into batches; each batch is assessed with the SAME scalars/context (so
    scalar assessments and the document context are preserved) but only that
    batch's rows, and the per-row assessments are concatenated in order.
    Scalar/group assessments come from the first batch.

    Concurrency (item 4): batches are INDEPENDENT and may run concurrently when
    ``max_concurrent_batches > 1``. To avoid the cacheWrite storm that made the
    original design sequential, the FIRST batch runs alone to warm the prompt
    cache (static instructions + per-doc image/OCR block), THEN the remaining
    batches fan out across a bounded thread pool and hit the warm cache. Row
    order is preserved (ordered chunks + ``pool.map``). ``max_concurrent_batches
    <= 1`` keeps the original fully-sequential behavior.

    **Wall-clock bound (#1488).** When ``deadline_epoch`` is given, no dispatch is
    started that the remaining invocation time cannot hold: per batch on the
    sequential path, before the cache-warming batch, and before each wave of the
    fan-out, which re-reads the clock between waves so a model faster than the
    estimate is not refused work it had time for. What a stop leaves out is always
    a TRAILING suffix of batches, whose rows come back present and unscored with
    ``deadline_reached`` set — never a batch from the middle, which would slide
    later rows' confidence and bounding boxes onto earlier rows.

    ``assessment_service`` must expose the pure inference core
    ``assess_results(class_label, extraction_results, document_text, page_images,
    ocr_text_confidence, page_texts) -> AssessmentCoreResult``. ``page_texts`` (the
    OCR text per page) is passed through for the decision model, which reads one
    page at a time.

    If a batch's response is TRUNCATED at the model's max-output-token ceiling
    (e.g. ``geometry.mode: llm`` makes per-row output too large for a small-cap
    model like Nova Lite), that slice is recursively halved and re-assessed until
    it fits — instead of accepting default 0.5 / null-placeholder scores. This
    activity is recorded and returned under ``split_stats`` for visibility.

    **Self-healing (this module's robustness spine):**
    - **Token-aware first-pass sizing (1.1):** when ``confidence_model_id`` is
      given, the effective batch size is shrunk (never grown) to fit the model's
      output cap via :func:`compute_token_aware_batch_size`, so the FIRST pass
      already fits instead of relying on the adaptive splitter to bisect from 25.
    - **Model-escalation ladder (1.2):** when ``escalation_enabled`` and an
      ``escalation_model`` is available, rows still unscored after token-aware
      shrink + same-model retries are re-assessed on the stronger model (bigger
      output cap) — the step that actually fixes small-cap truncation. Bounded by
      ``max_escalation_rounds``. **Guarded against schema mismatch:** when
      ``class_schema`` is supplied and a "missing"-row list field is not declared
      ``type: array`` in it (an off-schema/hallucinated attribute or a
      scalar-typed one that extraction returned as a list), the enhancer collapses
      it to a single default leaf that no model can turn into per-row scores — so
      both retry and escalation are SKIPPED for that field (recorded in
      ``schema_mismatch_fields``) instead of wasting a large-model call.
    - **Oversized-row terminal condition (#894):** if the model still truncates
      with a SINGLE row in the call, no batch size can fit that row — halving is
      abandoned, the same-model retry rung is skipped, escalation is capped at one
      round, and the cause is recorded in ``oversized_row_fields`` (surfaced as
      ``assessment_row_too_large``). Previously the ladder spent every remaining rung
      re-running the impossible call and then reported a generic
      ``assessment_incomplete``, whose remedy (a smaller batch) cannot work.

    Returns ``{"assessment", "alerts", "metering", "parsing_succeeded",
    "duration_seconds", "split_stats"}``. Falls back to a single call (still
    reconciled) when no list field exceeds the batch size.
    """
    split_stats = _new_split_stats()
    split_stats["configured_batch_size"] = batch_size

    # 1.1 Token-aware first-pass sizing: fit the batch to the confidence model's
    # output cap BEFORE the first call, so a small-cap model (Nova Lite, 10K) does
    # not truncate (bbox geometry roughly triples the per-row output). ``batch_size``
    # is a user CEILING and may be 0 meaning "no ceiling, derive it".
    all_list_fields_probe = [
        v for v in extraction_results.values() if isinstance(v, list) and v
    ]
    # Pass the whole row list: the widest row governs the batch, and rows are not
    # guaranteed uniform. Sized even when confidence_model_id is empty, so a missing
    # model falls back to a conservative size rather than to the configured ceiling.
    #
    # Only sized when there IS a list. With no list fields nothing below slices rows,
    # so the derived value would be unused — and computing it would import
    # ``extraction.sharding`` for the opaque-row fallback, pulling the whole
    # extraction package (and strands) into the Assessment Lambda for a number it
    # never reads.
    #
    # The longest list is the one sliced below; everything else in
    # ``extraction_results`` rides every batch unsliced (``_assess_slice_adaptive``
    # copies ``base_results`` and replaces only that list), so it is passed as the
    # fixed part of every call's output.
    effective_batch_size = batch_size
    widest_list: list[Any] = []
    fixed_results: dict[str, Any] = {}
    if all_list_fields_probe:
        sliced_key = max(
            (k for k, v in extraction_results.items() if isinstance(v, list) and v),
            key=lambda k: len(extraction_results[k]),
        )
        widest_list = extraction_results[sliced_key]
        fixed_results = {k: v for k, v in extraction_results.items() if k != sliced_key}
        effective_batch_size = compute_token_aware_batch_size(
            confidence_model_id,
            widest_list,
            geometry_mode,
            batch_size,
            fixed_results=fixed_results,
        )
        split_stats["derived_batch_size"] = effective_batch_size
        from idp_common.bedrock.sizing import CONFIDENCE_DOES_NOT_FIT

        # A list in the fixed part rides every slice UNSLICED, so every call
        # re-emits all of it and it escapes the per-call row limit: the reliability
        # ceiling every model gets (``_ABS_MAX_LIST_BATCH``, past which models
        # under-enumerate) and, on Nova Lite and Micro, the loop ceiling
        # (``model_list_batch_ceiling``) past which the model repeats rows until
        # the output budget instead of ending the list. Measured on Nova Lite: a 99-row list riding a 192-row list's 3-row batches made
        # every call, one-row slices included, run to the budget (~9,700 tokens,
        # ~65 s), so the splitter bisected all 64 batches to single rows. Any list
        # in the fixed part longer than the batch it would get on its own is
        # therefore scored in its own scope.
        separated_lists = [
            k
            for k, v in fixed_results.items()
            if isinstance(v, list)
            and v
            and len(v) > _own_batch_capacity(confidence_model_id, v, geometry_mode)
        ]

        # #2805: the fixed part alone leaves no room for one row, so every slice of
        # the list would carry it and truncate. Score the section as separate
        # scopes instead: the fixed part in groups that each fit, and the list on
        # its own, each through this same function so every scope keeps the
        # batching, retry and escalation rungs. Each field is in exactly one scope.
        # The same split handles the unsliced long list above: its group's scope
        # slices it like any other list.
        if effective_batch_size == CONFIDENCE_DOES_NOT_FIT or separated_lists:
            timed_service = _CallTimer(assessment_service)

            def _assess_scope(scope: dict[str, Any]) -> dict[str, Any]:
                return assess_results_batched(
                    timed_service,
                    class_label=class_label,
                    extraction_results=scope,
                    document_text=document_text,
                    page_images=page_images,
                    batch_size=batch_size,
                    ocr_text_confidence=ocr_text_confidence,
                    page_texts=page_texts,
                    max_retries=max_retries,
                    confidence_model_id=confidence_model_id,
                    geometry_mode=geometry_mode,
                    escalation_enabled=escalation_enabled,
                    escalation_model=escalation_model,
                    max_escalation_rounds=max_escalation_rounds,
                    deadline_epoch=deadline_epoch,
                    max_concurrent_batches=max_concurrent_batches,
                    class_schema=class_schema,
                    default_confidence_threshold=default_confidence_threshold,
                )

            return _assess_in_separate_scopes(
                _assess_scope,
                slowest_call=lambda: timed_service.slowest,
                extraction_results=extraction_results,
                sliced_key=sliced_key,
                confidence_model_id=confidence_model_id,
                geometry_mode=geometry_mode,
                configured_batch_size=batch_size,
                deadline_epoch=deadline_epoch,
                class_label=class_label,
                class_schema=class_schema,
                default_confidence_threshold=default_confidence_threshold,
                separated_lists=separated_lists,
            )

    # Resolve the escalation model once (per-call override handled by caller via
    # config precedence). None -> the ladder's model step is skipped.
    ladder_escalation_model = escalation_model if escalation_enabled else None

    # Identify list fields large enough to warrant batching (uses the effective,
    # token-aware size so small-cap models batch sooner).
    list_fields = {
        k: v
        for k, v in extraction_results.items()
        if isinstance(v, list) and len(v) > effective_batch_size
    }

    # Passed only when given, so a service whose assess_results predates the
    # argument keeps working.
    per_page = {"page_texts": page_texts} if page_texts is not None else {}

    def _one_call(results: dict[str, Any]) -> Any:
        return assessment_service.assess_results(
            class_label=class_label,
            extraction_results=results,
            document_text=document_text,
            page_images=page_images,
            ocr_text_confidence=ocr_text_confidence,
            **per_page,
        )

    # 1.2 Escalation call closure + token-aware batch size for the STRONGER model
    # (a bigger output cap fits more rows per call). Built once so the ladder can
    # re-run only the still-missing rows on it. None when escalation is off.
    escalation_one_call: Callable[[dict[str, Any]], Any] | None = None
    escalation_batch_size = effective_batch_size
    if ladder_escalation_model and max_escalation_rounds > 0:

        def _escalation_call(results: dict[str, Any]) -> Any:
            return assessment_service.assess_results(
                class_label=class_label,
                extraction_results=results,
                document_text=document_text,
                page_images=page_images,
                ocr_text_confidence=ocr_text_confidence,
                model_id_override=ladder_escalation_model,
                **per_page,
            )

        escalation_one_call = _escalation_call
        if all_list_fields_probe:
            # The scope decision above is made on the PRIMARY model. An escalation
            # model whose cap is smaller than the fixed part (a configuration that
            # escalates to a smaller model) keeps the previous one-row floor here;
            # the ladder's oversized-row guard bounds what that costs.
            escalation_batch_size = max(
                1,
                compute_token_aware_batch_size(
                    ladder_escalation_model,
                    widest_list,
                    geometry_mode,
                    batch_size,
                    fixed_results=fixed_results,
                ),
            )

    def _recovery_call(call: Callable[[dict[str, Any]], Any] | None):
        """``call`` for a recovery rung: a reply Bedrock withheld scores nothing
        rather than raising, so the section keeps what earlier calls scored and
        the row stays a placeholder. Its billed usage is kept. The first call of
        a section still raises, which degrades the section (#901)."""
        if call is None:
            return None

        def recovering(results: dict[str, Any]) -> Any:
            try:
                return call(results)
            except Exception as e:
                if not _is_content_filter_block(e):
                    raise
                from idp_common.assessment.service import AssessmentCoreResult

                logger.warning(
                    "A confidence recovery call was withheld by Amazon Bedrock "
                    "(%s); keeping the rows it covered unscored.",
                    e,
                )
                return AssessmentCoreResult(metering=utils.failure_metering(e))

        return recovering

    recovery_one_call = _recovery_call(_one_call)
    recovery_escalation_call = _recovery_call(escalation_one_call)

    # All list fields (any size) — used to target missing-row retries even when
    # no list is large enough to require batching.
    all_list_fields = {
        k: v for k, v in extraction_results.items() if isinstance(v, list) and v
    }

    if not list_fields:
        core = _one_call(extraction_results)
        merged_assessment = reconcile_assessment_to_data(
            _assessment_object(core, "the section"),
            extraction_results,
            class_schema=class_schema,
        )
        merged_alerts = list(core.confidence_threshold_alerts or [])
        merged_metering = core.metering or {}
        duration_seconds = core.duration_seconds or 0.0
        # Retry missing rows for the largest list (small lists can still drop
        # rows — esp. agentic single-shot cramming values+confidence in one call).
        if core.truncated:
            split_stats["truncated_calls"] += 1
        if all_list_fields:
            big = max(all_list_fields, key=lambda k: len(all_list_fields[k]))
            merged_assessment, merged_alerts, merged_metering, dur = (
                _retry_missing_rows(
                    recovery_one_call,
                    extraction_results=extraction_results,
                    big_field=big,
                    merged_assessment=merged_assessment,
                    merged_alerts=merged_alerts,
                    merged_metering=merged_metering,
                    batch_size=effective_batch_size,
                    max_retries=max_retries,
                    split_stats=split_stats,
                    escalation_one_call=recovery_escalation_call,
                    escalation_model=ladder_escalation_model,
                    escalation_batch_size=escalation_batch_size,
                    max_escalation_rounds=max_escalation_rounds,
                    deadline_epoch=deadline_epoch,
                    class_schema=class_schema,
                    model_id=confidence_model_id,
                )
            )
            duration_seconds += dur
            split_stats["unrecoverable_rows"] = len(
                _missing_row_indices(
                    merged_assessment.get(big), extraction_results.get(big)
                )
            )
        # #1474: the scalar rung, OUTSIDE the ``if all_list_fields`` above. That
        # gate is what left a scalar-only section with no recovery path, so this
        # one is deliberately unconditional — the fields it rescues exist whether
        # or not the section also has a list.
        merged_assessment, merged_alerts, merged_metering, scalar_dur = (
            _retry_missing_scalars(
                recovery_one_call,
                extraction_results=extraction_results,
                merged_assessment=merged_assessment,
                merged_alerts=merged_alerts,
                merged_metering=merged_metering,
                max_retries=max_retries,
                split_stats=split_stats,
                deadline_epoch=deadline_epoch,
            )
        )
        duration_seconds += scalar_dur
        split_stats["unrecoverable_fields"] = len(
            _missing_scalar_fields(merged_assessment, extraction_results)
        )
        # #894: name the class in the oversized-row report/issue (the ladder itself
        # only knows the field), so the operator can find the offending class in
        # config without cross-referencing the section id.
        if split_stats.get("oversized_row_fields"):
            split_stats["oversized_row_class"] = class_label

        # Alert surface (upstream #813): row indexes in per-core alerts are LOCAL
        # to the slice each core was handed, so accumulating them yields paths
        # like transactions[6] for the merged list's row 16 — mislabeled, and
        # colliding across slices. When the schema and default threshold are
        # available, REGENERATE the surface from the merged assessment instead:
        # enrich_assessment_with_thresholds enumerates the full merged list, so
        # paths are globally indexed by construction, and the retry path's
        # slice-relative alerts stop mattering because they are no longer part
        # of the surface. The stored list is a derived copy of
        # explainability_info (see dedupe_alerts' docstring); this makes it a
        # pure projection of it. Without a schema the per-core accumulation
        # remains (there is nothing to resolve thresholds against).
        if class_schema is not None and default_confidence_threshold is not None:
            _, merged_alerts = enrich_assessment_with_thresholds(
                merged_assessment, class_schema, default_confidence_threshold
            )
        return {
            "assessment": merged_assessment,
            "alerts": dedupe_alerts(merged_alerts),
            "metering": merged_metering,
            "parsing_succeeded": core.parsing_succeeded,
            "duration_seconds": duration_seconds,
            "split_stats": split_stats,
        }

    # Batch by the largest list field; the other list fields ride EVERY batch
    # unsliced (which is why the sizer reserves them), and their assessments are
    # taken from the first batch. Only lists no longer than their own batch get
    # here; a longer one was given a scope of its own above.
    big_field = max(list_fields, key=lambda k: len(list_fields[k]))
    rows = extraction_results[big_field]
    merged_assessment: dict[str, Any] = {}
    merged_alerts: list[dict[str, Any]] = []
    merged_metering: dict[str, Any] = {}
    big_field_acc: list[Any] = []
    # Reports whether the model's JSON could be READ, not whether it was asked.
    # The batched path has nothing that sets it False — truncation is handled by
    # the adaptive splitter and reported as ``truncated_calls`` — so a run that
    # made no call at all because the deadline refused every batch also reports
    # True. Do NOT overload it to mean "assessment happened": that would route a
    # wall-clock stop into the parse-failure surface, whose remedy is a different
    # model or a smaller batch. ``deadline_reached`` plus ``batch_count`` are what
    # say how much was actually run.
    parsing_succeeded = True
    duration_seconds = 0.0

    chunks = [
        rows[start : start + effective_batch_size]
        for start in range(0, len(rows), effective_batch_size)
    ]
    # Planned, not final: ``batch_count`` is re-set from the batches that were
    # actually DISPATCHED once the dispatch below is done, because the processing
    # report and the UI both read it as "confidence assessment ran in N batch(es)"
    # and a deadline stop leaves a trailing suffix of these planned batches
    # unrun (#1488).
    split_stats["batch_count"] = len(chunks)
    split_stats["concurrent_batches"] = 1
    # Shared by every batch of this pass, the warm batch and the fan-out alike:
    # once one row has run out of the output budget, no batch is halved again.
    halving_breaker = threading.Event()

    def _assess_chunk(chunk: list[Any], stats: dict[str, Any]) -> dict[str, Any]:
        # Same scalars/context every batch; only the big list is sliced. If the
        # model truncates the chunk's response, _assess_slice_adaptive halves it
        # and retries until it fits (recording the activity in ``stats``).
        # ``stats`` is a PER-CHUNK accumulator when running concurrently (merged
        # back afterward) so the shared split_stats dict is never mutated from
        # multiple threads.
        try:
            return _assess_slice_adaptive(
                _one_call,
                base_results=extraction_results,
                big_field=big_field,
                rows=chunk,
                reconcile=_rows_only_reconciler(class_schema),
                stats=stats,
                deadline_epoch=deadline_epoch,
                model_id=confidence_model_id,
                halving_breaker=halving_breaker,
            )
        except Exception as e:
            # One batch Bedrock withheld (a content-filter or guardrail block on
            # these rows) costs these rows their scores, not the section its
            # whole confidence pass: placeholders keep the later batches' rows
            # aligned, and the recovery rungs below still offer these rows.
            if not _is_content_filter_block(e):
                raise
            logger.warning(
                "Confidence batch of %d row(s) for '%s' was withheld by Amazon "
                "Bedrock (%s); leaving those rows unscored.",
                len(chunk),
                big_field,
                e,
            )
            return {
                "rows": [
                    _row_placeholder(row, _UNASSESSED_CONTENT_FILTER_REASON)
                    for row in chunk
                ],
                "scalars": {},
                "alerts": [],
                "metering": utils.failure_metering(e),
                "duration": 0.0,
            }

    # Concurrency (item 4): a single confidence call over a large list is slow,
    # and batches are INDEPENDENT (each scores different rows with identical
    # scalars/context). But naively fanning out all batches cold makes every call
    # miss the prompt cache and pay the expensive cacheWrite (the storm the
    # sequential design avoided). So: run the FIRST batch alone to WARM the cache
    # (static instructions + the per-doc image/OCR block), THEN fan the rest out
    # concurrently — they hit the warm cache. When max_concurrent_batches <= 1
    # this degrades to the original sequential loop.
    #
    # Thread-safety: each concurrent chunk gets its OWN split-stats accumulator;
    # they are merged back into the shared split_stats deterministically after the
    # pool joins (no concurrent mutation of the shared dict).
    # ⚠️ Every dispatch below is bounded by the remaining invocation time. Only a
    # TRAILING suffix of chunks is ever skipped, never one in the middle: rows are
    # accumulated positionally into ``big_field_acc``, so dropping a middle chunk
    # would slide later rows' confidence and bounding boxes onto earlier rows —
    # the defect 0.6.12 fixed by making partial per-shard collation discard rather
    # than emit. Skipping a suffix leaves the tail rows simply unscored, which the
    # coverage check reports.
    #
    # ⚠️ Each dispatch is priced at the SLOWEST dispatch this pass has measured, never
    # below ``_ESTIMATED_MODEL_CALL_SECONDS`` (#2568). The flat price corrects itself
    # for every decision but the last: a wave cleared with 150 s left (the 90 s
    # reserve plus one 60 s call) that takes longer than 60 s eats the reserve the
    # rest of the section's work needs, and a wave is as slow as its slowest call.
    # That is the shape reported on one large section in #2568: the guard stopped
    # the pass with under a minute left and the invocation was then killed on its
    # timeout, losing every score. The high-water mark is the rule
    # ``lambda_deadline.attempt_cannot_finish`` already follows for the same reason:
    # the dispatch that matters is the next one, and the best evidence of what it
    # costs is what this section's dispatches have cost so far. The first dispatch
    # has nothing measured and keeps the flat price.
    sliced_results: list[dict[str, Any]] = []
    slowest_dispatch = 0.0

    def _dispatch_price() -> float:
        return max(_ESTIMATED_MODEL_CALL_SECONDS, slowest_dispatch)

    if not chunks:
        pass
    elif max_concurrent_batches <= 1 or len(chunks) == 1:
        for idx, chunk in enumerate(chunks):
            if not _deadline_allows(deadline_epoch, _dispatch_price()):
                split_stats["deadline_reached"] = True
                logger.warning(
                    "assess_results_batched: stopping before batch %d/%d — the "
                    "remaining invocation time cannot hold another confidence "
                    "call. %d row(s) will be left unscored rather than losing the "
                    "section to a hard task timeout (#1488).",
                    idx + 1,
                    len(chunks),
                    sum(len(c) for c in chunks[idx:]),
                )
                break
            dispatch_started = time.time()
            sliced_results.append(_assess_chunk(chunk, split_stats))
            slowest_dispatch = max(slowest_dispatch, time.time() - dispatch_started)
    else:
        # Warm the cache with batch 0 (writes directly to shared stats).
        warmed = _deadline_allows(deadline_epoch, _dispatch_price())
        if warmed:
            dispatch_started = time.time()
            sliced_results.append(_assess_chunk(chunks[0], split_stats))
            slowest_dispatch = max(slowest_dispatch, time.time() - dispatch_started)
        else:
            # No time even for the cache-warming batch. Score nothing rather than
            # be killed: `scored_rows == 0` is an error-severity coverage issue at
            # any list length, which is a reported outcome instead of a lost one.
            split_stats["deadline_reached"] = True
            logger.warning(
                "assess_results_batched: no invocation time left for any of %d "
                "confidence batch(es); leaving all %d row(s) unscored (#1488).",
                len(chunks),
                len(rows),
            )

        # B3 — Fan-out inherits the batch size batch 0 actually SUCCEEDED on. If
        # batch 0 truncated and the adaptive splitter had to shrink it (recorded as
        # ``min_batch_size_used``), the full ``effective_batch_size`` is too big for
        # this model+payload — so re-chunk the REMAINING rows at the proven smaller
        # size instead of letting every fanned-out batch independently re-discover
        # the truncation (N parallel truncation storms). Only ever shrinks.
        proven = split_stats.get("min_batch_size_used")
        # Nothing was warmed, so nothing after it may run either: the suffix rule
        # above means the skipped rows have to be a suffix, and with batch 0
        # skipped that suffix is every row.
        remaining_rows = rows[len(chunks[0]) :] if warmed else []
        # ``min_batch_size_used`` is the smallest size TRIED. After the breaker
        # tripped it is the one row that did not fit, so re-chunking at it would
        # send every remaining row in a call of its own, each ending the same way.
        if (
            proven
            and proven < effective_batch_size
            and split_stats.get("truncated_calls", 0) > 0
            and not halving_breaker.is_set()
        ):
            logger.info(
                "assess_results_batched: batch 1 succeeded at %d rows (configured "
                "%d truncated); re-chunking remaining %d row(s) at %d for fan-out.",
                proven,
                effective_batch_size,
                len(remaining_rows),
                proven,
            )
            rest = [
                remaining_rows[s : s + proven]
                for s in range(0, len(remaining_rows), proven)
            ]
        else:
            rest = [
                remaining_rows[s : s + effective_batch_size]
                for s in range(0, len(remaining_rows), effective_batch_size)
            ]
        # Planned again (see the note at the first assignment): the authoritative
        # count is set from the dispatched batches below.
        split_stats["batch_count"] = 1 + len(rest)

        if rest:
            import concurrent.futures as _cf

            workers = min(int(max_concurrent_batches), len(rest))
            split_stats["concurrent_batches"] = workers
            logger.info(
                "assess_results_batched: cache warmed on batch 1/%d; fanning out "
                "remaining %d batch(es) across %d worker(s)",
                1 + len(rest),
                len(rest),
                workers,
            )
            # Each concurrent chunk accumulates into its OWN stats dict; merge
            # them into the shared split_stats after the pool joins.
            per_chunk_stats = [_new_split_stats() for _ in rest]

            # The fan-out is dispatched in WAVES of up to ``workers`` chunks, and
            # the remaining invocation time is re-read before each one, against the
            # price of ONE model call — a wave runs concurrently, so a wave costs
            # about one call. When the clock runs out the undispatched trailing
            # suffix is left unscored rather than started; starting it is what gets
            # the invocation killed on the wall clock, and a Lambda killed that way
            # raises no exception, so the handler's degrade path (#901) never runs
            # and a complete, validated, already-persisted extraction is discarded
            # with the document (#1488).
            #
            # ⚠️ Do NOT price the whole fan-out up front as
            # ``(budget // one_call) * workers`` chunks. That is not a bound on
            # time, it is a cap on chunk COUNT: it refuses a trailing suffix on a
            # worst-case estimate that a fast model never reaches, and the error is
            # worst exactly where the chunk count is large relative to the budget —
            # a 200-row list at a token-aware batch size of 4 is ~50 chunks, where
            # the rows it refuses are rows the model would have scored in under a
            # second each, and those come back ``confidence: null`` and can trip the
            # error rung of the coverage check on a section that would otherwise
            # have scored completely. #958 rejected that arithmetic for the recovery
            # rungs for the same reason; the primary pass is held to it too.
            # Re-reading the clock per wave self-corrects instead: calls that return
            # faster than the estimate leave the budget intact and the next wave is
            # allowed on the evidence rather than on the guess.
            #
            # The cost of the wave boundary is the straggler — a wave is only as
            # fast as its slowest call, where one continuous ``pool.map`` over every
            # chunk refills a free worker the moment it frees up. That cost buys the
            # observation point, so it is paid only where there is a budget to
            # observe: with no ``deadline_epoch`` there is nothing to re-read and
            # nothing to refuse, so that caller keeps the single continuous map it
            # had before #1488 rather than paying a straggler per wave for a guard
            # that is inert for it. Both branches dispatch the same chunks in the
            # same order; the only difference is how many ``map`` calls it takes.
            dispatched = 0
            with _cf.ThreadPoolExecutor(max_workers=workers) as pool:
                if deadline_epoch is None:
                    # map preserves input order → results stay index-aligned.
                    sliced_results.extend(
                        pool.map(_assess_chunk, rest, per_chunk_stats)
                    )
                    dispatched = len(rest)
                while dispatched < len(rest):
                    if not _deadline_allows(deadline_epoch, _dispatch_price()):
                        split_stats["deadline_reached"] = True
                        logger.warning(
                            "assess_results_batched: stopping the fan-out after %d "
                            "of %d batch(es) — the remaining invocation time cannot "
                            "hold another wave of %d. Leaving %d row(s) unscored "
                            "rather than losing the section to a hard task timeout "
                            "(#1488).",
                            dispatched,
                            len(rest),
                            workers,
                            sum(len(c) for c in rest[dispatched:]),
                        )
                        break
                    wave = slice(dispatched, dispatched + workers)
                    # map preserves input order → results stay index-aligned, so
                    # what a stop leaves out is always a TRAILING suffix.
                    dispatch_started = time.time()
                    sliced_results.extend(
                        pool.map(_assess_chunk, rest[wave], per_chunk_stats[wave])
                    )
                    slowest_dispatch = max(
                        slowest_dispatch, time.time() - dispatch_started
                    )
                    dispatched += len(rest[wave])
            # Only the dispatched prefix ran; the rest hold untouched zero-valued
            # accumulators, and merging those would be a no-op either way.
            for cs in per_chunk_stats[:dispatched]:
                # Sum every counter a worker could have incremented (including the
                # escalation counters — a worker can escalate inside its adaptive
                # split), and OR-merge the wall-clock `deadline_reached` flag so a
                # cutoff hit inside a concurrent worker still surfaces
                # `assessment_deadline_reached`. Batch_count/concurrent_batches are
                # set by the caller (below), not per-chunk, so they are not summed.
                for key in (
                    "truncated_calls",
                    "splits",
                    "halving_stopped_calls",
                    "rows_recovered_by_retry",
                    "rows_recovered_by_escalation",
                    "escalation_rounds",
                    "unrecoverable_rows",
                ):
                    split_stats[key] = split_stats.get(key, 0) + cs.get(key, 0)
                if cs.get("deadline_reached"):
                    split_stats["deadline_reached"] = True
                if cs.get("escalation_model") and not split_stats.get(
                    "escalation_model"
                ):
                    split_stats["escalation_model"] = cs["escalation_model"]
                # #894: an oversized-row terminal condition discovered INSIDE a
                # worker must survive the join, or the post-join retry rung would
                # still fire on the impossible rows and the reported issue would be
                # the generic "incomplete" one instead of the real cause.
                _oversized = split_stats.setdefault("oversized_row_fields", [])
                for fld in cs.get("oversized_row_fields") or []:
                    if fld not in _oversized:
                        _oversized.append(fld)
                _cs_cap = cs.get("oversized_row_output_cap") or 0
                if cs.get("oversized_row_model") and (
                    not split_stats.get("oversized_row_model")
                    or _cs_cap > (split_stats.get("oversized_row_output_cap") or 0)
                ):
                    split_stats["oversized_row_model"] = cs["oversized_row_model"]
                    split_stats["oversized_row_output_cap"] = cs.get(
                        "oversized_row_output_cap"
                    )
                if cs.get("oversized_row_chars") is not None:
                    split_stats["oversized_row_chars"] = max(
                        int(split_stats.get("oversized_row_chars") or 0),
                        int(cs["oversized_row_chars"]),
                    )
                cs_min = cs.get("min_batch_size_used")
                if cs_min is not None:
                    _record_min_batch(split_stats, cs_min)
            split_stats["concurrent_batches"] = workers

    # The batches that actually RAN. One entry per dispatched chunk, so this is
    # the planned count minus whatever trailing suffix the deadline refused —
    # which is what makes the metric agree with ``deadline_reached`` instead of
    # reporting batches that were never sent. The processing report renders it as
    # "Confidence list batches: N" and the UI as "ran in N batch(es)", so a
    # planned figure there would be a false claim about work done; 0 is the honest
    # answer when even the cache-warming batch was refused.
    split_stats["batch_count"] = len(sliced_results)

    # Accumulate per-row assessments IN ORDER (chunks were built in order and
    # concurrency preserved it), so big_field_acc lines up with rows.
    for sliced in sliced_results:
        big_field_acc.extend(sliced["rows"])
        merged_metering = utils.merge_metering_data(merged_metering, sliced["metering"])
        merged_alerts.extend(sliced["alerts"])
        duration_seconds += sliced["duration"]
        if not merged_assessment and sliced["scalars"]:
            merged_assessment = dict(sliced["scalars"])
    # Rows past the last DISPATCHED chunk get their own per-row reason before the
    # reconciliation below pads the remainder (#1488). Reconciliation can only
    # infer one cause from its two arguments — "the assessment returned fewer
    # items than were extracted" — and that is false here: no call was made for
    # these rows. This is the string an operator reads PER FIELD in the UI, and
    # the two causes have different remedies, so the distinction has to reach the
    # row and not only the section-level issue. The boundary is exact: everything
    # from ``len(big_field_acc)`` on is a trailing suffix no chunk covered, while
    # a null row BELOW it really is a model that answered short, which keeps the
    # default reason. ``_row_confidence_missing`` reads the confidence and not the
    # reason, so these rows are still offered to every recovery rung and a rung
    # that scores one replaces the placeholder wholesale.
    if split_stats.get("deadline_reached") and len(big_field_acc) < len(rows):
        big_field_acc.extend(
            _row_placeholder(rows[i], _UNASSESSED_DEADLINE_REASON)
            for i in range(len(big_field_acc), len(rows))
        )
    merged_assessment[big_field] = big_field_acc
    # Final alignment against the full extraction (pads any residual gap).
    merged_assessment = reconcile_assessment_to_data(
        merged_assessment, extraction_results, class_schema=class_schema
    )
    merged_assessment, merged_alerts, merged_metering, dur = _retry_missing_rows(
        recovery_one_call,
        extraction_results=extraction_results,
        big_field=big_field,
        merged_assessment=merged_assessment,
        merged_alerts=merged_alerts,
        merged_metering=merged_metering,
        batch_size=effective_batch_size,
        max_retries=max_retries,
        split_stats=split_stats,
        escalation_one_call=recovery_escalation_call,
        escalation_model=ladder_escalation_model,
        escalation_batch_size=escalation_batch_size,
        max_escalation_rounds=max_escalation_rounds,
        deadline_epoch=deadline_epoch,
        class_schema=class_schema,
        model_id=confidence_model_id,
    )
    duration_seconds += dur

    # #1474 scalar rung — see the single-call branch above. A batched section
    # reaches here too: batching slices the big LIST, and the scalars ride every
    # batch, so a response that omits a scalar key omits it on the batch the
    # merged scalars came from.
    merged_assessment, merged_alerts, merged_metering, scalar_dur = (
        _retry_missing_scalars(
            recovery_one_call,
            extraction_results=extraction_results,
            merged_assessment=merged_assessment,
            merged_alerts=merged_alerts,
            merged_metering=merged_metering,
            max_retries=max_retries,
            split_stats=split_stats,
            deadline_epoch=deadline_epoch,
        )
    )
    duration_seconds += scalar_dur

    # Count rows still unscored after all recovery, for visibility.
    split_stats["unrecoverable_rows"] = len(
        _missing_row_indices(merged_assessment.get(big_field), rows)
    )
    split_stats["unrecoverable_fields"] = len(
        _missing_scalar_fields(merged_assessment, extraction_results)
    )

    # #894: name the class in the oversized-row report/issue (see the single-call
    # branch above).
    if split_stats.get("oversized_row_fields"):
        split_stats["oversized_row_class"] = class_label

    # Alert surface regeneration — see the identical block on the single-call
    # branch above for the full rationale (upstream #813): per-core alert row
    # indexes are slice-local; rebuilding from the merged assessment makes them
    # global by construction.
    if class_schema is not None and default_confidence_threshold is not None:
        _, merged_alerts = enrich_assessment_with_thresholds(
            merged_assessment, class_schema, default_confidence_threshold
        )
    return {
        "assessment": merged_assessment,
        "alerts": dedupe_alerts(merged_alerts),
        "metering": merged_metering,
        "parsing_succeeded": parsing_succeeded,
        "duration_seconds": duration_seconds,
        "split_stats": split_stats,
    }


def _splice_missing_rows(
    call,
    *,
    rows: list[Any],
    base_results: dict[str, Any],
    big_field: str,
    merged_assessment: dict[str, Any],
    merged_alerts: list[dict[str, Any]],
    merged_metering: dict[str, Any],
    missing: list[int],
    batch_size: int,
    stats: dict[str, Any],
    recovery_counter: str,
    deadline_epoch: float | None = None,
    model_id: str | None = None,
    class_schema: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], float, bool, bool]:
    """One recovery pass over the ``missing`` indices with ``call``.

    Chunks the missing indices by ``batch_size``, runs each chunk through the
    adaptive splitter (so a chunk the model truncates is halved), and splices any
    recovered real scores back by original index. Increments ``stats`` under
    ``recovery_counter`` (``rows_recovered_by_retry`` for the same-model retry,
    ``rows_recovered_by_escalation`` for the stronger-model round). Best-effort:
    a failed call keeps the placeholder.

    Returns ``(merged_metering, added_duration, recovered_any, stopped_early)``.
    ``stopped_early`` is True only when THIS pass hit the wall-clock guard below.
    The caller must not infer that from ``stats['deadline_reached']``: that flag is
    sticky and shared — the bisection guard sets it, and it is OR-merged out of
    concurrent workers before this function is ever called — so reading it would
    stop a rung that had budget, which is the defect this guard exists to avoid.
    """
    added_duration = 0.0
    recovered_any = False
    stopped_early = False
    # Measured seconds for the last CHUNK in this pass, used to price the next one.
    # For a chunk that bisected this is the whole recursion subtree, not one call, so
    # it over-prices the next chunk -- deliberately: it is floored, never lowered, so
    # the estimate is conservative in the safe direction. None until a chunk
    # completes.
    measured_call_seconds: float | None = None
    for start in range(0, len(missing), batch_size):
        idx_chunk = missing[start : start + batch_size]
        # Wall-clock guard (#958), at CHUNK granularity. Checking a whole ROUND
        # against a worst-case aggregate (chunks x 60s) does not bound time, it caps
        # the CHUNK COUNT: with 800s left it refuses any round past 11 chunks however
        # fast the model is, which for a 200-row list at the token-aware batch size
        # of 4 threw away recovery that measurably took under a second. Pricing ONE
        # call and stopping mid-pass keeps every row the budget did cover and applies
        # identically to the retry and escalation rungs -- both reach the model
        # through here -- so the cheap rung can no longer be refused while the
        # slower, dearer one proceeds.
        #
        # The residual: this bounds CHUNKS, not CALLS, and a chunk can be more than
        # one call. Every rung reaches the model through _assess_slice_adaptive,
        # whose first one_call() is unconditional -- the deadline is consulted
        # before the chunk and then again only before each further BISECTION, which
        # clears two calls at a time -- so a chunk the model keeps truncating can
        # finish roughly (bisection depth x one call) past the point this check
        # cleared it for. That applies identically to the primary batch pass and the
        # concurrent fan-out, which consult the same predicate at the same
        # granularity. Pricing a prospective bisection TREE here instead would mean
        # refusing a chunk on a worst case a non-truncating model never reaches,
        # which is the chunk-COUNT cap this guard exists to avoid.
        est_call_seconds = max(
            measured_call_seconds or 0.0, _ESTIMATED_MODEL_CALL_SECONDS
        )
        if not _deadline_allows(deadline_epoch, est_call_seconds):
            stats["deadline_reached"] = True
            stopped_early = True
            logger.warning(
                "assess_results_batched: stopping '%s' recovery with %d row(s) "
                "still unscored - the next call, estimated at %.0fs, would exceed "
                "the Lambda time budget. Rows already recovered are kept.",
                big_field,
                len(missing) - start,
                est_call_seconds,
            )
            break
        try:
            sliced = _assess_slice_adaptive(
                call,
                base_results=base_results,
                big_field=big_field,
                rows=[rows[i] for i in idx_chunk],
                reconcile=_rows_only_reconciler(class_schema),
                stats=stats,
                deadline_epoch=deadline_epoch,
                model_id=model_id,
            )
        except Exception as e:  # noqa: BLE001 - retry is best-effort
            logger.warning("Missing-row recovery call failed: %s", e)
            continue
        retry_rows = sliced["rows"]
        merged_metering = utils.merge_metering_data(merged_metering, sliced["metering"])
        merged_alerts.extend(sliced["alerts"])
        added_duration += sliced["duration"]
        measured_call_seconds = float(sliced["duration"] or 0.0)
        for local_i, orig_i in enumerate(idx_chunk):
            if local_i >= len(retry_rows):
                continue
            if not _row_confidence_missing(retry_rows[local_i]):
                merged_assessment[big_field][orig_i] = retry_rows[local_i]
                recovered_any = True
                stats[recovery_counter] += 1
                continue
            # A partial answer still carries real scores for some columns (it
            # scored the omitted column but echoed another, say). Keep those,
            # column by column, instead of discarding the whole row.
            merged_row, improved = _merge_scored_columns(
                merged_assessment[big_field][orig_i], retry_rows[local_i]
            )
            if improved:
                merged_assessment[big_field][orig_i] = merged_row
                recovered_any = True
                if not _row_confidence_missing(merged_row):
                    stats[recovery_counter] += 1
    return merged_metering, added_duration, recovered_any, stopped_early


def _merge_scored_columns(current: Any, retry: Any) -> tuple[Any, bool]:
    """Take each column of ``retry`` that carries a confidence where ``current``
    does not, and keep ``current``'s leaf everywhere else.

    Per column at the top level of a row of per-column leaves. A whole-row leaf
    on either side, or a group column, is left to the all-or-nothing rule of the
    caller. Returns ``(row, improved)``.
    """

    def _scored(leaf: Any) -> bool:
        return isinstance(leaf, dict) and leaf.get("confidence") is not None

    def _is_leaf(leaf: Any) -> bool:
        return isinstance(leaf, dict) and "confidence" in leaf

    if (
        not isinstance(current, dict)
        or not isinstance(retry, dict)
        or "confidence" in current
        or "confidence" in retry
    ):
        return current, False
    merged = dict(current)
    improved = False
    for key, leaf in retry.items():
        old = merged.get(key)
        if (
            _scored(leaf)
            and _is_leaf(leaf)
            and (old is None or (_is_leaf(old) and not _scored(old)))
        ):
            merged[key] = leaf
            improved = True
    return merged, improved


def _retry_missing_scalars(
    one_call,
    *,
    extraction_results: dict[str, Any],
    merged_assessment: dict[str, Any],
    merged_alerts: list[dict[str, Any]],
    merged_metering: dict[str, Any],
    max_retries: int,
    split_stats: dict[str, Any] | None = None,
    deadline_epoch: float | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any], float]:
    """Re-ask for ONLY the populated non-list fields the response left unscored.

    The scalar counterpart of :func:`_retry_missing_rows`, and the gap that made
    #1474 unrecoverable rather than merely unreported. Both of this module's
    recovery call sites gate the row ladder on ``if all_list_fields:``, so a
    section whose attributes are all scalars reached **no** recovery rung at all:
    the ladder that exists to rescue unscored data could not be offered the one
    shape of loss it was not written for. The measured case is a 10-field form
    where the confidence model returned a valid object holding the first three
    keys; re-asking about the remaining three is a cheap call that the same model
    answers, which is not a hypothesis — the next section of the same packet, same
    class and same model, returned all ten in one pass.

    One rung only, same model, bounded by ``max_retries``, stopping early on a
    round that recovers nothing. **Escalation is deliberately not wired in here.**
    The row ladder escalates because small-cap truncation is a budget problem a
    bigger output cap actually fixes; the measured cause here is a short answer
    from a model that demonstrably can produce the long one, and
    ``split_stats['escalation_rounds']`` is a shared bound that this rung spending
    would silently take away from the rows. If a run shows fields surviving this
    rung, that is the evidence for adding the escalation step, and
    ``unrecoverable_fields`` is where it will show up.

    Each round asks about the still-missing fields **only** — the same narrowing
    :func:`_splice_missing_rows` applies to rows — so the prompt shrinks as fields
    are recovered and a model that omitted keys under a long field list is not
    handed the same long list again.

    Wall-clock guarded on the same terms as every other rung (#958): one call is
    priced at the larger of ``_ESTIMATED_MODEL_CALL_SECONDS`` and the last measured
    duration, and a round that will not fit is not started. Best-effort — a failed
    call keeps the placeholders.

    Returns updated ``(assessment, alerts, metering, added_duration)``.
    """
    stats = split_stats if split_stats is not None else _new_split_stats()
    added_duration = 0.0
    measured_call_seconds: float | None = None

    for _round in range(max(0, max_retries)):
        missing = _missing_scalar_fields(merged_assessment, extraction_results)
        if not missing:
            break
        est_call_seconds = max(
            measured_call_seconds or 0.0, _ESTIMATED_MODEL_CALL_SECONDS
        )
        if not _deadline_allows(deadline_epoch, est_call_seconds):
            stats["deadline_reached"] = True
            logger.warning(
                "assess_results_batched: stopping field recovery with %d "
                "populated field(s) still unscored (%s) — the next call, estimated "
                "at %.0fs, would exceed the Lambda time budget. Fields already "
                "recovered are kept.",
                len(missing),
                ", ".join(f"'{f}'" for f in missing),
                est_call_seconds,
            )
            break
        try:
            core = one_call({f: extraction_results[f] for f in missing})
        except Exception as e:  # noqa: BLE001 - recovery is best-effort
            logger.warning("Missing-field recovery call failed: %s", e)
            break
        stats["scalar_retry_calls"] += 1
        if core.truncated:
            stats["truncated_calls"] += 1
        merged_metering = utils.merge_metering_data(
            merged_metering, core.metering or {}
        )
        merged_alerts.extend(core.confidence_threshold_alerts or [])
        added_duration += core.duration_seconds or 0.0
        measured_call_seconds = float(core.duration_seconds or 0.0)

        retry_assessment = _assessment_object(core, "a scalar retry")
        recovered_any = False
        for field in missing:
            candidate = retry_assessment.get(field)
            leaves = list(_iter_confidence_leaves(candidate))
            # Accept only a REAL score. A retry that omits the field again, or
            # answers with a null leaf, must leave the placeholder in place —
            # overwriting it would replace a placeholder that says why the field is
            # unscored with one that says nothing, and would count as a recovery.
            if not leaves or any(leaf.get("confidence") is None for leaf in leaves):
                continue
            merged_assessment[field] = candidate
            stats["fields_recovered_by_retry"] += 1
            recovered_any = True
        if not recovered_any:
            logger.warning(
                "assess_results_batched: field recovery round recovered nothing "
                "for %s; stopping this rung.",
                ", ".join(f"'{f}'" for f in missing),
            )
            break

    return merged_assessment, merged_alerts, merged_metering, added_duration


def _retry_missing_rows(
    one_call,
    *,
    extraction_results: dict[str, Any],
    big_field: str,
    merged_assessment: dict[str, Any],
    merged_alerts: list[dict[str, Any]],
    merged_metering: dict[str, Any],
    batch_size: int,
    max_retries: int,
    split_stats: dict[str, Any] | None = None,
    escalation_one_call: Callable[[dict[str, Any]], Any] | None = None,
    escalation_model: str | None = None,
    escalation_batch_size: int | None = None,
    max_escalation_rounds: int = 0,
    deadline_epoch: float | None = None,
    class_schema: dict[str, Any] | None = None,
    model_id: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any], float]:
    """Re-assess ONLY the list rows the model left unscored, splicing real scores
    back by index so large-list confidence coverage reaches 100% (not just null
    placeholders).

    **Schema-mismatch guard:** ``big_field`` may look permanently unscored not
    because the model dropped rows but because the extracted data is a list while
    the class schema does not declare the field as ``type: array`` (an off-schema
    attribute, or one typed as a scalar). The confidence enhancer collapses such a
    field to a single default leaf, so its rows are padded to null placeholders
    that never recover — no model can fix a schema mismatch. When ``class_schema``
    is supplied and flags this, BOTH recovery rungs are skipped for the field, the
    reason is recorded in ``split_stats['schema_mismatch_fields']``, and the rows
    are left as-is (surfaced by the caller as a schema-mismatch issue, not a futile
    escalation).

    **Oversized-row guard (#894):** likewise, when the adaptive splitter already
    truncated with a SINGLE row of ``big_field`` in the call
    (``split_stats['oversized_row_fields']``), the same-model retry rung is skipped
    outright and escalation is capped at ONE round. Retrying cannot converge — the
    batch was already one row — and each futile round costs a full model call (on a
    batching shape, 8 rows at batch 4, this halves the primary calls 28 → 14).

    The self-healing ladder, cheapest-first:
    1. **Same-model retry** — up to ``max_retries`` rounds on ``one_call`` (each
       chunk through the adaptive splitter, so a truncating chunk is halved). A
       round that recovers nothing stops this rung early.
    2. **Model escalation** — if rows are STILL missing and ``escalation_one_call``
       + ``escalation_model`` are set, re-assess only the residual rows on the
       stronger model (bigger output cap — the step that actually fixes small-cap
       truncation). Bounded by ``max_escalation_rounds``; a round that recovers
       nothing stops.

    **Wall-clock guard (1.5, extended by #958):** ``deadline_epoch`` (absolute epoch
    seconds, from the Lambda ``context.get_remaining_time_in_millis()``) bounds
    **both** rungs, and the check is per model CALL, not per round: before each chunk
    ``_splice_missing_rows`` prices one call at ``_ESTIMATED_MODEL_CALL_SECONDS`` (or
    the last measured duration, whichever is larger) and stops the pass if it will
    not fit in remaining time minus the safety reserve, keeping every row already
    recovered. Escalation additionally checks that ONE call fits before starting a
    round, so a round that cannot begin is not counted as one. Pricing a whole round
    up front — chunks × 60s — is what this deliberately does NOT do: that caps chunk
    count rather than bounding time, and measurably refused recovery that completed
    in a fraction of the budget. No-op when ``deadline_epoch`` is None.

    The retry rung was unguarded until #958: it stopped only after
    ``max_retries`` rounds or on a round that recovered nothing, so a sequence of
    rounds that each recovered *something* while never bisecting was unbounded in
    wall-clock terms. That was the one ladder path the guard did not cover, and the
    most concrete lead on the 900-second Assessment Lambda timeouts in #894.

    Sequential (no fan-out); best-effort (a failed call keeps the placeholder).
    Returns updated ``(assessment, alerts, metering, added_duration)``."""
    rows = extraction_results.get(big_field)
    if not isinstance(rows, list):
        return merged_assessment, merged_alerts, merged_metering, 0.0
    stats = split_stats if split_stats is not None else _new_split_stats()
    base_results = {k: v for k, v in extraction_results.items() if k != big_field}
    added_duration = 0.0

    # Schema-mismatch guard: if the "missing" rows are an artifact of the field
    # not being an array in the class schema (off-schema/scalar-typed, so the
    # enhancer collapsed it to one default leaf), NO model can score them per-row.
    # Record the reason and skip BOTH rungs — escalating here only burns a slow
    # large-model call to re-collapse the same list. (Only skip when the field is
    # ACTUALLY affected — i.e. it currently has missing rows — so a validly-typed
    # field is never blocked.)
    mismatch_reason = _schema_field_mismatch_reason(big_field, class_schema)
    if mismatch_reason and _missing_row_indices(merged_assessment.get(big_field), rows):
        stats.setdefault("schema_mismatch_fields", [])
        if big_field not in stats["schema_mismatch_fields"]:
            stats["schema_mismatch_fields"].append(big_field)
        logger.warning(
            "assess_results_batched: skipping retry/escalation for '%s' — %s. "
            "A stronger model cannot fix a schema mismatch; leaving rows unscored "
            "and flagging the root cause.",
            big_field,
            mismatch_reason,
        )
        return merged_assessment, merged_alerts, merged_metering, added_duration

    # #894 oversized-row guard: the first pass already proved the model truncates
    # with a SINGLE row of this field in the call, so every same-model retry round
    # would re-run the identical impossible call (each ~60s) and then bisect it again,
    # ending in the same unscored rows plus a misleading "shrink the batch" remedy.
    # Skip rung 1 entirely and allow at most ONE escalation round: a model with a
    # bigger output cap is the only remedy that can legitimately succeed, and one
    # round is enough to find out (a round that recovers nothing stops the ladder).
    oversized = big_field in (stats.get("oversized_row_fields") or [])
    retry_rounds = max_retries
    escalation_rounds_allowed = max_escalation_rounds
    if oversized:
        retry_rounds = 0
        escalation_rounds_allowed = min(max_escalation_rounds, 1)
        logger.error(
            "assess_results_batched: NOT retrying '%s' on %s — a single row already "
            "truncated the model's output, so no smaller batch exists and retrying "
            "cannot converge. %s",
            big_field,
            model_id or "the configured confidence model",
            (
                f"Trying at most one escalation round on a stronger model "
                f"({escalation_model})."
                if escalation_one_call is not None
                and escalation_model
                and escalation_rounds_allowed
                else "Leaving the rows unscored and reporting the root cause."
            ),
        )

    # Rung 1: same-model retry rounds.
    for _round in range(retry_rounds):
        missing = _missing_row_indices(merged_assessment.get(big_field), rows)
        if not missing:
            break
        # The wall-clock guard for this rung lives inside _splice_missing_rows, per
        # CHUNK rather than per round (#958). A round-level check has to price the
        # whole round before making any of its calls, and the only safe price is a
        # worst-case one — which turns the guard into a cap on chunk COUNT rather
        # than a bound on time, and so refuses rounds that would have finished in a
        # fraction of the budget remaining. See the comment at that check.
        logger.info(
            "assess_results_batched: retrying %d unscored '%s' rows (round %d)",
            len(missing),
            big_field,
            _round + 1,
        )
        merged_metering, dur, recovered_any, stopped_early = _splice_missing_rows(
            one_call,
            rows=rows,
            base_results=base_results,
            big_field=big_field,
            merged_assessment=merged_assessment,
            merged_alerts=merged_alerts,
            merged_metering=merged_metering,
            missing=missing,
            batch_size=batch_size,
            stats=stats,
            recovery_counter="rows_recovered_by_retry",
            deadline_epoch=deadline_epoch,
            model_id=model_id,
            class_schema=class_schema,
        )
        added_duration += dur
        # THIS pass hit the wall-clock guard, so the budget is spent: start no
        # further round. Deliberately not ``stats["deadline_reached"]`` — that flag
        # is sticky and shared (the bisection guard sets it, and it is OR-merged out
        # of concurrent workers before this function is called), so reading it would
        # end the rung after one round whenever anything earlier had tripped it, even
        # while the per-chunk guard was permitting every call it made. That is the
        # same "refuse work the budget allows" mistake the per-chunk check replaced.
        if stopped_early:
            break
        # #894: the retry itself can be the first place a slice bisects down to one
        # row and still truncates. Stop this rung as soon as that is known instead
        # of spending the remaining rounds on the same impossible call.
        if big_field in (stats.get("oversized_row_fields") or []):
            logger.error(
                "assess_results_batched: stopping retries for '%s' — a single row "
                "still truncated the model's output; no smaller batch exists.",
                big_field,
            )
            escalation_rounds_allowed = min(escalation_rounds_allowed, 1)
            break
        if not recovered_any:
            logger.info("Missing-row retry made no progress; stopping retries.")
            break

    # Rung 2: model escalation for whatever is still missing. A stronger model
    # with a bigger output cap does not truncate on the residual rows that a
    # small-cap model (Nova Lite, 10K) kept dropping — this is the rung that
    # fixes the investigated failure.
    if (
        escalation_one_call is not None
        and escalation_model
        and escalation_rounds_allowed
    ):
        esc_batch = escalation_batch_size or batch_size
        for _eround in range(escalation_rounds_allowed):
            missing = _missing_row_indices(merged_assessment.get(big_field), rows)
            if not missing:
                break
            # Wall-clock guard, priced at ONE call rather than the whole round.
            # _splice_missing_rows below applies the same check per chunk (#958), so
            # this only decides whether the round can START — which it has to, or the
            # escalation_model/escalation_rounds stats below would record a round
            # that never made a call. It must NOT be priced at chunks × 60s the way
            # it used to be: that could only refuse work the per-chunk guard would
            # have allowed, and measured on 200 rows with 800s remaining it refused
            # escalation outright and left all 200 rows unscored, where the same run
            # with no deadline recovered every one of them. Escalation is the rung
            # that actually fixes small-output-cap truncation, so refusing it on a
            # worst-case estimate was the costliest instance of that mistake.
            if not _deadline_allows(deadline_epoch, _ESTIMATED_MODEL_CALL_SECONDS):
                stats["deadline_reached"] = True
                logger.warning(
                    "assess_results_batched: skipping escalation of %d '%s' rows — "
                    "not even one call fits in the Lambda time budget; stopping "
                    "self-healing and flagging deadline_reached.",
                    len(missing),
                    big_field,
                )
                break
            logger.warning(
                "assess_results_batched: escalating %d still-unscored '%s' rows "
                "to stronger confidence model %s (round %d/%d)",
                len(missing),
                big_field,
                escalation_model,
                _eround + 1,
                escalation_rounds_allowed,
            )
            stats["escalation_model"] = escalation_model
            stats["escalation_rounds"] += 1
            merged_metering, dur, recovered_any, _esc_stopped = _splice_missing_rows(
                escalation_one_call,
                rows=rows,
                base_results=base_results,
                big_field=big_field,
                merged_assessment=merged_assessment,
                merged_alerts=merged_alerts,
                merged_metering=merged_metering,
                missing=missing,
                batch_size=esc_batch,
                stats=stats,
                recovery_counter="rows_recovered_by_escalation",
                deadline_epoch=deadline_epoch,
                model_id=escalation_model,
                class_schema=class_schema,
            )
            added_duration += dur
            if not recovered_any:
                logger.info("Escalation round made no progress; stopping ladder.")
                break

    return merged_assessment, merged_alerts, merged_metering, added_duration
