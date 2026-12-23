# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Confidence→accuracy curve behind the review-effort estimator.

The estimator answers "how many documents must a human review to reach 99%
accuracy?" That number is only meaningful given ``P(correct | confidence)`` for
*this* test set. This module owns that curve: its representation, how it is built
from observations, how it blends with a prior when observations are scarce, and
the estimate it produces.

The curve is stored as per-bin empirical accuracy — the same shape Stickler's
``ECEMetric`` emits. It is explainable (the bins can be shown to a user), needs
no inference-time dependency, serializes to a few hundred bytes, and composes
additively: folding in new observations is incrementing two counters per bin.
Isotonic regression would be smoother but requires refitting over retained raw
observations.

Everything here assumes low confidence implies a likely error, monotonically.
Two failure modes break that assumption and are detected explicitly:

1. *Overconfidence* — the model is wrong **and** confident, so errors hide in the
   high-confidence zone worst-first review never visits. The estimator cannot see
   these by construction, so ``calibration_health`` reports the ECE that reveals
   them and ``audit_sample_size`` reserves review budget for a random sample of
   that zone.
2. *Degenerate confidence* — every field scores ~0.9, so worst-first ordering is
   arbitrary. ECE is near-zero here (a single bin is trivially well-calibrated),
   so ``bin_coverage`` is tracked separately.

Both surface through ``EstimateConfidence`` so a caller can weaken or refuse the
numbers rather than presenting a prior-driven guess as measurement.
"""

from __future__ import annotations

import bisect
import logging
import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# Ten fixed 0.1-wide bins, matching Stickler's ECEMetric bin edges so its output
# folds in without rebinning.
BIN_COUNT = 10
BIN_WIDTH = 1.0 / BIN_COUNT

# Bayesian shrinkage pseudo-count: observations in a bin before the measured rate
# fully displaces the prior. Below this the two blend proportionally, so a bin
# with 2 observations doesn't swing the estimate on noise.
PRIOR_STRENGTH = 20.0

# Below this many total observations the curve is reported as prior-driven
# regardless of distribution — too little data to call anything "measured".
MIN_OBSERVATIONS_FOR_MEASURED = 30

# A curve is only usable for worst-first ordering if confidence actually varies.
# Fewer populated bins than this means the signal is degenerate.
MIN_BINS_FOR_SIGNAL = 3

# Expected Calibration Error above which we consider confidence untrustworthy
# and recommend reviewing everything instead of a small worst-first sample.
ECE_UNRELIABLE_THRESHOLD = 0.15

# Quality tiers, expressed as label accuracy (1 - baseline_error). A tier is
# earned from measurement, never asserted by a user.
GOLD_ACCURACY = 0.99
SILVER_ACCURACY = 0.95


class QualityTier(str, Enum):
    """A test set's label-quality tier, derived from its measured curve.

    Deliberately not a user-set field. GOLD requires the curve to be measured on
    this set, because a 99% figure computed from a cross-set prior is not evidence
    about *these* labels.
    """

    GOLD = "gold"
    SILVER = "silver"
    BRONZE = "bronze"
    # Confidence cannot be trusted to rank correctness here (degenerate, or
    # worse-than-chance ranking), so no accuracy claim is defensible. Distinct
    # from BRONZE, which is a low-but-meaningful claim.
    UNRATED = "unrated"


TIER_EXPLANATIONS = {
    QualityTier.GOLD: (
        "at least 99% estimated label accuracy, measured on this test set "
        "(not extrapolated from a prior)"
    ),
    QualityTier.SILVER: (
        "at least 95% estimated label accuracy, with the confidence curve at "
        "least partially measured on this test set"
    ),
    QualityTier.BRONZE: (
        "below 95% estimated label accuracy, or accuracy is still estimated from "
        "a cross-set prior rather than measured here — review or score this set "
        "to earn a higher tier"
    ),
    QualityTier.UNRATED: (
        "confidence cannot be trusted to rank errors on this set, so no accuracy "
        "claim is defensible — reviewing a subset would not be meaningful"
    ),
}


# AUROC below which confidence cannot usefully *rank* correctness, which is the
# only thing worst-first review needs from it. 0.5 is chance; anything at or under
# this is no better than reviewing at random.
#
# A separate gate from ECE, because the two can disagree completely: calibration
# asks "is 0.9 really 90%?" while discrimination asks "are the wrong answers the
# ones with low scores?". A well-calibrated grader can rank at chance level, and
# only ranking justifies reviewing a subset.
AUROC_UNRELIABLE_THRESHOLD = 0.55

# Enough observations to trust an AUROC estimate at all. Below this the ranking
# statistic is noise and the gate would fire on samples that are merely thin
# rather than genuinely undiscriminating.
MIN_OBSERVATIONS_FOR_AUROC = 100

# Default effort model: a flat heuristic that ignores field complexity, document
# variance and annotator speed. Replace with real per-annotator timings once
# claim→complete durations are recorded.
# Effort model. Review cost is driven by the fields a reviewer actually opens —
# the ones flagged below their confidence threshold — not by every field in the
# document. Charging per field made a 244-field bank statement cost ~58 minutes to
# review, and made effort independent of how many fields were actually suspect, so
# "review the worst documents first" appeared to save almost no time over reviewing
# everything.
DEFAULT_SECONDS_PER_ALERT = 14.0
DEFAULT_SECONDS_PER_PAGE = 20.0
DEFAULT_SECONDS_PER_DOC = 30.0
DEFAULT_FIELDS_PER_DOC = 12.0
DEFAULT_PAGES_PER_DOC = 2.4

# Assumed share of fields below threshold when a set carries no assessment data to
# count alerts from. Roughly the observed field-level error rate on drafted labels;
# only a fallback, since real alert counts are available once a set is labeled.
DEFAULT_ALERT_RATE = 0.15

# Upper bound on the high-confidence audit sample. See _audit_sample_size for the
# detection-power reasoning behind 30.
AUDIT_SAMPLE_TARGET = 30

# Most points the review burndown series carries, endpoints included. A set of any
# size gets at most this many, spaced evenly across the review depths, so the
# response and the chart that draws it stay the same size however large the set
# grows. 500 is about one point per pixel of the dialog's chart, so the sampled
# curve is indistinguishable from the full one there.
MAX_BURNDOWN_POINTS = 500


def bin_index(confidence: float) -> int:
    """Return the reliability-table bin a confidence value falls in.

    Confidence of exactly 1.0 belongs in the top bin rather than overflowing.
    """
    if confidence <= 0.0:
        return 0
    if confidence >= 1.0:
        return BIN_COUNT - 1
    return min(int(confidence / BIN_WIDTH), BIN_COUNT - 1)


def bin_midpoint(index: int) -> float:
    return (index + 0.5) * BIN_WIDTH


class EstimateConfidence(str, Enum):
    """How much the numbers derived from a curve can be trusted.

    Exposed to the UI so a cold-start estimate is never rendered with the same
    authority as a measured one.
    """

    # No observations for this set: a generic prior is doing all the work.
    PRIOR = "prior"
    # Some review observations, but not enough (or not spread widely enough) to
    # displace the prior.
    PARTIALLY_MEASURED = "partially-measured"
    # Enough observations, spread over enough of the confidence range, that the
    # curve reflects this set.
    MEASURED = "measured"
    # Confidence does not predict correctness here (miscalibrated or
    # degenerate). Worst-first review is not justified.
    UNRELIABLE = "unreliable"


@dataclass
class CalibrationHealth:
    """Whether confidence can be trusted to rank correctness on this set."""

    ece: Optional[float]
    bin_coverage: int
    total_observations: int
    # Set when confidence is present but useless for ordering.
    degenerate: bool = False
    overconfident: bool = False
    # Ranking power: P(a wrong field scores lower than a correct one). None until
    # there are enough observations to estimate it.
    auroc: Optional[float] = None
    # Set when confidence ranks correctness no better than chance. Distinct from
    # `degenerate`: confidence may vary across many bins (so coverage looks
    # healthy) and still put the errors in the wrong places.
    undiscriminating: bool = False

    @property
    def reliable(self) -> bool:
        if self.total_observations == 0:
            return True  # Nothing measured yet — not evidence of a problem.
        return not (self.degenerate or self.overconfident or self.undiscriminating)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ece": self.ece,
            "auroc": self.auroc,
            "binCoverage": self.bin_coverage,
            "totalObservations": self.total_observations,
            "degenerate": self.degenerate,
            "overconfident": self.overconfident,
            "undiscriminating": self.undiscriminating,
            "reliable": self.reliable,
        }


@dataclass
class ConfidenceCurve:
    """A reliability table over confidence bins.

    ``correct[i]`` / ``total[i]`` are raw counts for bin ``i``, so folding in new
    observations is pure addition and the curve can be merged with any other curve
    over the same bins.
    """

    correct: List[float] = field(default_factory=lambda: [0.0] * BIN_COUNT)
    total: List[float] = field(default_factory=lambda: [0.0] * BIN_COUNT)
    # Identity, so a curve is never reused across a config change that shifts what
    # confidence means.
    test_set_id: Optional[str] = None
    config_version: Optional[str] = None
    # The revision family the curve belongs to: a hash of the configuration's
    # confidence-relevant subset (#698). None for the pooled / aggregate curves.
    confidence_fingerprint: Optional[str] = None
    review_observations: int = 0
    scoring_observations: int = 0
    # Which stored curve a CurveStore read actually returned: "revision" (the
    # profile's curve for the requested revision fingerprint), "config" (the
    # profile pooled across revisions — asked for, or the fallback for a revision
    # family with no observations yet), "aggregate" (the set-wide curve, either
    # because none was asked for or as a fallback), or "none" (nothing stored; the
    # estimator will lean on the global prior). Not persisted. Lets a caller say
    # when an estimate silently fell back to a blend of every configuration (#759,
    # #698).
    served_from: Optional[str] = None

    # -- construction ----------------------------------------------------

    @classmethod
    def from_observations(
        cls, observations: Iterable[Tuple[float, bool]], **kwargs: Any
    ) -> "ConfidenceCurve":
        curve = cls(**kwargs)
        curve.add_observations(observations)
        return curve

    def add_observations(
        self, observations: Iterable[Tuple[float, bool]], source: str = "review"
    ) -> int:
        """Fold ``(confidence, correct)`` pairs in. Returns the count accepted.

        Non-finite or out-of-range confidences are dropped rather than clamped: a
        confidence of NaN or 5.0 signals an upstream bug, and binning it silently
        would corrupt the curve in a way that is hard to trace back.
        """
        accepted = 0
        for confidence, correct in observations:
            if confidence is None:
                continue
            try:
                value = float(confidence)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(value) or not (0.0 <= value <= 1.0):
                logger.warning(
                    "Dropping out-of-range confidence observation: %r", confidence
                )
                continue
            index = bin_index(value)
            self.total[index] += 1.0
            if correct:
                self.correct[index] += 1.0
            accepted += 1

        if source == "scoring":
            self.scoring_observations += accepted
        else:
            self.review_observations += accepted
        return accepted

    def add_ece_bins(self, bins: Sequence[Dict[str, Any]]) -> int:
        """Fold in Stickler ``ECEMetric`` bins from a scoring run.

        A scoring run measures correctness across the *whole* confidence range,
        including the high-confidence zone worst-first review never reaches, so
        this is the highest-fidelity source the curve has.
        """
        accepted = 0
        for entry in bins or []:
            count = entry.get("count") or 0
            if not count:
                continue
            accuracy = entry.get("accuracy")
            if accuracy is None:
                continue
            bin_range = entry.get("range") or []
            if len(bin_range) != 2:
                continue
            # Bin by its own midpoint so Stickler's edges map onto ours even if
            # its bin count were to change.
            index = bin_index((float(bin_range[0]) + float(bin_range[1])) / 2.0)
            self.total[index] += float(count)
            self.correct[index] += float(count) * float(accuracy)
            accepted += int(count)
        self.scoring_observations += accepted
        return accepted

    # -- the curve itself ------------------------------------------------

    @property
    def total_observations(self) -> float:
        return sum(self.total)

    @property
    def bin_coverage(self) -> int:
        """How many bins carry at least one observation."""
        return sum(1 for t in self.total if t > 0)

    def accuracy_at(
        self, confidence: float, prior: Optional["ConfidenceCurve"] = None
    ) -> float:
        """``P(correct | confidence)``, blended with a prior when data is thin.

        With few observations in a bin the measured rate is noise, so it is shrunk
        toward the prior with weight ``n / (n + PRIOR_STRENGTH)``. With no prior
        available the fallback is the bin's own confidence value — what a perfectly
        calibrated model would give, and the most neutral assumption available.
        """
        index = bin_index(confidence)
        observed_n = self.total[index]
        neutral = bin_midpoint(index)

        prior_rate = neutral
        if prior is not None and prior.total[index] > 0:
            prior_rate = prior.correct[index] / prior.total[index]

        if observed_n <= 0:
            return prior_rate

        observed_rate = self.correct[index] / observed_n
        weight = observed_n / (observed_n + PRIOR_STRENGTH)
        return weight * observed_rate + (1.0 - weight) * prior_rate

    def reliability_table(
        self, prior: Optional["ConfidenceCurve"] = None
    ) -> List[Dict[str, Any]]:
        """Per-bin view for display."""
        table = []
        for index in range(BIN_COUNT):
            total = self.total[index]
            table.append(
                {
                    "binStart": round(index * BIN_WIDTH, 2),
                    "binEnd": round((index + 1) * BIN_WIDTH, 2),
                    "observations": int(total),
                    "observedAccuracy": (
                        self.correct[index] / total if total > 0 else None
                    ),
                    "blendedAccuracy": self.accuracy_at(bin_midpoint(index), prior),
                }
            )
        return table

    def calibration_health(self) -> CalibrationHealth:
        """Detect the two failure modes that invalidate worst-first review.

        ECE here is computed against bin midpoints (we keep counts, not raw
        confidences), which is the standard binned ECE estimator.
        """
        total = self.total_observations
        if total <= 0:
            return CalibrationHealth(ece=None, bin_coverage=0, total_observations=0)

        error = 0.0
        for index in range(BIN_COUNT):
            n = self.total[index]
            if n <= 0:
                continue
            observed = self.correct[index] / n
            error += (n / total) * abs(observed - bin_midpoint(index))

        coverage = self.bin_coverage
        # Degenerate: confidence barely varies, so there is nothing to rank by.
        # Checked independently of ECE because a single bin is trivially
        # "well-calibrated" (ECE ~ 0) while being useless for ordering.
        degenerate = (
            coverage < MIN_BINS_FOR_SIGNAL and total >= MIN_OBSERVATIONS_FOR_MEASURED
        )
        # Overconfident: mass sits in high-confidence bins whose observed accuracy
        # is materially worse than claimed.
        overconfident = (
            error > ECE_UNRELIABLE_THRESHOLD and self._high_confidence_error() > 0.1
        )
        # Undiscriminating: the failure ECE and bin coverage both miss — spread-out,
        # well-calibrated scores that still put the errors at the confident end.
        auroc = self.auroc()
        undiscriminating = (
            auroc is not None
            and total >= MIN_OBSERVATIONS_FOR_AUROC
            and auroc <= AUROC_UNRELIABLE_THRESHOLD
        )

        return CalibrationHealth(
            ece=error,
            auroc=auroc,
            bin_coverage=coverage,
            total_observations=int(total),
            degenerate=degenerate,
            overconfident=overconfident,
            undiscriminating=undiscriminating,
        )

    def auroc(self) -> Optional[float]:
        """P(a wrong field scores lower than a correct one), from bin counts.

        The probability that a randomly chosen incorrect field has lower confidence
        than a randomly chosen correct one — what worst-first review depends on,
        and what ECE does not measure.

        Computed from the stored bin counts rather than raw pairs, so it needs no
        extra state. Ties inside a bin contribute 0.5, which is why a single-bin
        curve scores 0.5 (chance) instead of appearing perfect. Returns None when
        either class is absent, since ranking is then undefined rather than good.

        Binning discards within-bin ordering, so this reads *lower* than an AUROC
        over raw confidences. The bias is one-directional and therefore safe for a
        reliability gate: it can call a good ranker mediocre, but will not call a
        chance-level ranker good. Use Stickler's unbinned ``AUROCMetric`` when
        reporting AUROC as a metric; use this one for the gate.
        """
        correct_per_bin = [self.correct[i] for i in range(BIN_COUNT)]
        wrong_per_bin = [self.total[i] - self.correct[i] for i in range(BIN_COUNT)]
        n_correct = sum(correct_per_bin)
        n_wrong = sum(wrong_per_bin)
        if n_correct <= 0 or n_wrong <= 0:
            return None

        # Concordant pairs: wrong in a lower bin than correct. Ties count half.
        concordant = 0.0
        for w_index in range(BIN_COUNT):
            w = wrong_per_bin[w_index]
            if w <= 0:
                continue
            higher = sum(correct_per_bin[w_index + 1 :])
            concordant += w * (higher + 0.5 * correct_per_bin[w_index])
        return concordant / (n_correct * n_wrong)

    def _high_confidence_error(self) -> float:
        """Confidence-minus-accuracy gap in the top three bins (>=0.7).

        Worst-first review never reaches this zone, so a gap here means errors are
        hiding where the estimator cannot see them.
        """
        weighted, mass = 0.0, 0.0
        for index in range(7, BIN_COUNT):
            n = self.total[index]
            if n <= 0:
                continue
            observed = self.correct[index] / n
            weighted += n * max(0.0, bin_midpoint(index) - observed)
            mass += n
        return weighted / mass if mass > 0 else 0.0

    def assess_estimate_confidence(self) -> EstimateConfidence:
        health = self.calibration_health()
        if not health.reliable:
            return EstimateConfidence.UNRELIABLE
        total = self.total_observations
        if total <= 0:
            return EstimateConfidence.PRIOR
        if (
            total < MIN_OBSERVATIONS_FOR_MEASURED
            or health.bin_coverage < MIN_BINS_FOR_SIGNAL
        ):
            return EstimateConfidence.PARTIALLY_MEASURED
        # Only a scoring run measures the high-confidence zone; review-only
        # observations arrive worst-first and leave that end prior-driven.
        if self.scoring_observations <= 0:
            return EstimateConfidence.PARTIALLY_MEASURED
        return EstimateConfidence.MEASURED

    # -- persistence -----------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return {
            "correct": [float(c) for c in self.correct],
            "total": [float(t) for t in self.total],
            "testSetId": self.test_set_id,
            "configVersion": self.config_version,
            "confidenceFingerprint": self.confidence_fingerprint,
            "reviewObservations": int(self.review_observations),
            "scoringObservations": int(self.scoring_observations),
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "ConfidenceCurve":
        if not data:
            return cls()
        correct = [float(c) for c in (data.get("correct") or [])]
        total = [float(t) for t in (data.get("total") or [])]
        # Tolerate a stored curve with a different bin count rather than
        # crashing: pad or truncate to the current shape.
        correct = (correct + [0.0] * BIN_COUNT)[:BIN_COUNT]
        total = (total + [0.0] * BIN_COUNT)[:BIN_COUNT]
        return cls(
            correct=correct,
            total=total,
            test_set_id=data.get("testSetId"),
            config_version=data.get("configVersion"),
            confidence_fingerprint=data.get("confidenceFingerprint"),
            review_observations=int(data.get("reviewObservations", 0) or 0),
            scoring_observations=int(data.get("scoringObservations", 0) or 0),
        )


def quality_tier(
    baseline_error: float,
    estimate_confidence: "EstimateConfidence",
    calibration: "CalibrationHealth",
) -> "QualityTier":
    """Derive a test set's quality tier from its measured curve.

    Gated on *measurement*, not just on the number: a 99% accuracy computed from a
    cross-set prior says nothing about these labels, so it cannot earn GOLD. An
    unreliable curve is UNRATED rather than a low tier, because the estimate means
    nothing — it is not evidence that the labels are bad.
    """
    if not calibration.reliable:
        return QualityTier.UNRATED

    accuracy = 1.0 - baseline_error
    if accuracy >= GOLD_ACCURACY and estimate_confidence is EstimateConfidence.MEASURED:
        return QualityTier.GOLD
    if accuracy >= SILVER_ACCURACY and estimate_confidence in (
        EstimateConfidence.MEASURED,
        EstimateConfidence.PARTIALLY_MEASURED,
    ):
        return QualityTier.SILVER
    return QualityTier.BRONZE


@dataclass
class ReviewEstimate:
    """The estimator's output, plus how much to trust it."""

    docs_to_review: int
    total_docs: int
    implied_cutoff: Optional[float]
    residual_error: float
    baseline_error: float
    effort_minutes: float
    effort_minutes_per_doc: float
    estimate_confidence: EstimateConfidence
    audit_sample_size: int
    calibration: CalibrationHealth
    docs_to_review_low: int
    docs_to_review_high: int
    recommend_review_all: bool
    burndown: List[Dict[str, Any]]

    @property
    def tier(self) -> "QualityTier":
        return quality_tier(
            self.baseline_error, self.estimate_confidence, self.calibration
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "qualityTier": self.tier.value,
            "qualityTierReason": TIER_EXPLANATIONS[self.tier],
            "docsToReview": self.docs_to_review,
            "docsToReviewLow": self.docs_to_review_low,
            "docsToReviewHigh": self.docs_to_review_high,
            "totalDocs": self.total_docs,
            "impliedCutoff": self.implied_cutoff,
            "residualError": self.residual_error,
            "baselineError": self.baseline_error,
            "effortMinutes": self.effort_minutes,
            "effortMinutesPerDoc": self.effort_minutes_per_doc,
            "estimateConfidence": self.estimate_confidence.value,
            "auditSampleSize": self.audit_sample_size,
            "recommendReviewAll": self.recommend_review_all,
            "calibration": self.calibration.to_dict(),
            "burndown": self.burndown,
        }


def _audit_sample_size(reviewed: int, auto_accepted: int) -> int:
    """How many high-confidence documents to spot-check at random.

    Worst-first review is blind to confident errors by construction, so a set can
    be certified accurate while the auto-accepted zone is quietly wrong. A small
    random sample from that zone is the only way to catch it, and the only source
    of observations for the high-confidence end of the curve.

    Sized for *detection power*, not as a fraction of review depth: ~30 samples
    gives a better-than-even chance of seeing at least one error if 2%+ of the
    auto-accepted zone is wrong (1 - 0.98^30 ≈ 45%). Scaling with review depth
    would be backwards, because the case most needing an audit is the one where
    almost nothing was reviewed.

    Capped at 30 (and at 10% of the pool for small pools) so it stays cheap
    insurance rather than a second review pass.
    """
    if auto_accepted <= 0:
        return 0
    target = min(AUDIT_SAMPLE_TARGET, max(5, int(round(0.10 * auto_accepted))))
    return min(target, auto_accepted)


def _worst_first_runs(
    doc_confidences: Optional[Sequence[Optional[float]]],
    doc_counts: Optional[Sequence[int]],
    total_docs: int,
) -> List[Tuple[float, int]]:
    """The worst-first document ordering as ascending ``(confidence, count)`` runs.

    A document with no confidence is ``-1.0``, so it sorts first: an unlabeled or
    unscored document is the least trustworthy thing in the set, not the most. The
    runs hold at most ``total_docs`` documents.

    When the confidences stand for fewer documents than ``total_docs`` (a caller
    read a bounded page), the measured distribution is extrapolated over the
    remainder rather than padded with the "no confidence" sentinel, which would sort
    to the front and suppress impliedCutoff and every burndown cutoff to null. The
    fill is quantile-preserving: the ``i``-th of ``missing`` extra documents takes
    the measured value at position ``floor(i * measured / missing)``, counted per
    run here rather than materialised.
    """
    if not doc_confidences:
        # No per-doc confidence: assume documents spread evenly across the curve.
        per_bin, extra = divmod(total_docs, BIN_COUNT)
        return [
            (bin_midpoint(i), per_bin + (1 if i < extra else 0))
            for i in range(BIN_COUNT)
            if per_bin + (1 if i < extra else 0) > 0
        ]

    if doc_counts is None:
        counts: Sequence[int] = [1] * len(doc_confidences)
    elif len(doc_counts) != len(doc_confidences):
        raise ValueError("doc_counts must have one entry per confidence")
    else:
        counts = doc_counts

    merged: Dict[float, int] = {}
    for confidence, count in zip(doc_confidences, counts):
        value = -1.0 if confidence is None else float(confidence)
        count = max(0, int(count))
        if count:
            merged[value] = merged.get(value, 0) + count

    present = sum(merged.values())
    if present < total_docs:
        measured = sorted((v, c) for v, c in merged.items() if v >= 0)
        measured_docs = sum(c for _, c in measured)
        if measured_docs:
            missing = total_docs - present
            start = 0
            for value, count in measured:
                first = -(-start * missing // measured_docs)  # ceil
                end = min(missing, -(-(start + count) * missing // measured_docs))
                if end > first:
                    merged[value] += end - first
                start += count

    runs: List[Tuple[float, int]] = []
    remaining = total_docs
    for value, count in sorted(merged.items()):
        if remaining <= 0:
            break
        take = min(count, remaining)
        runs.append((value, take))
        remaining -= take
    return runs


def _even_depths(ordered_docs: int, count: int) -> List[int]:
    """``count`` (at least 2) depths spread evenly from 0 to ``ordered_docs``, both
    included."""
    last = count - 1
    # Rounded i * ordered_docs / last, in integer arithmetic.
    return [(i * ordered_docs + last // 2) // last for i in range(count)]


def _burndown_depths(
    ordered_docs: int, marker: int, boundaries: Sequence[int] = ()
) -> List[int]:
    """Review depths to chart.

    Every depth ``0..ordered_docs`` while that fits in ``MAX_BURNDOWN_POINTS``.
    Past the cap: 0, ``ordered_docs``, ``marker`` and every entry of ``boundaries``
    (where the per-document error changes, the only places the residual curve
    bends), topped up to the cap with evenly spaced depths. Between two adjacent
    boundaries the residual falls by the same amount per document, so straight
    lines through these points draw the curve exactly. With more boundaries than
    the cap holds, the even grid alone is used, with ``marker`` substituted for its
    nearest grid point.
    """
    if ordered_docs + 1 <= MAX_BURNDOWN_POINTS:
        return list(range(ordered_docs + 1))
    required = {0, ordered_docs, marker} | {
        b for b in boundaries if 0 < b < ordered_docs
    }
    if len(required) <= MAX_BURNDOWN_POINTS:
        depths = set(required)
        count = MAX_BURNDOWN_POINTS - len(required) + 2
        # A grid point that lands on a required depth adds nothing, so grow the
        # grid until the cap is filled; each pass adds at least one new depth.
        while len(depths) < MAX_BURNDOWN_POINTS and count <= ordered_docs + 1:
            depths = required | set(_even_depths(ordered_docs, count))
            count += max(1, MAX_BURNDOWN_POINTS - len(depths))
        depths = sorted(depths)
        # The last pass may overshoot; drop surplus grid points, never required ones.
        surplus = len(depths) - MAX_BURNDOWN_POINTS
        if surplus > 0:
            optional = [d for d in depths if d not in required]
            drop = set(optional[:: max(1, len(optional) // surplus)][:surplus])
            depths = [d for d in depths if d not in drop]
        return depths
    depths = _even_depths(ordered_docs, MAX_BURNDOWN_POINTS)
    last = MAX_BURNDOWN_POINTS - 1
    if marker not in depths and 0 < marker < ordered_docs:
        nearest = min(range(1, last), key=lambda i: abs(depths[i] - marker))
        depths[nearest] = marker
        depths.sort()
    return depths


def estimate_for_target(
    curve: ConfidenceCurve,
    target_accuracy: float,
    total_docs: int,
    doc_confidences: Optional[Sequence[Optional[float]]] = None,
    prior: Optional[ConfidenceCurve] = None,
    fields_per_doc: float = DEFAULT_FIELDS_PER_DOC,
    pages_per_doc: float = DEFAULT_PAGES_PER_DOC,
    alerts_per_doc: float | None = None,
    seconds_per_alert: float = DEFAULT_SECONDS_PER_ALERT,
    seconds_per_page: float = DEFAULT_SECONDS_PER_PAGE,
    seconds_per_doc: float = DEFAULT_SECONDS_PER_DOC,
    doc_counts: Optional[Sequence[int]] = None,
) -> ReviewEstimate:
    """How many documents must be reviewed to reach ``target_accuracy``?

    Walks the documents worst-confidence-first and accumulates the expected
    number of wrong fields remaining. Reviewing a document is assumed to fix its
    fields, so residual error after reviewing the ``N`` worst is the expected
    error over the *unreviewed* remainder. The answer is the smallest ``N`` whose
    residual error meets the target.

    ``doc_confidences`` is the per-document minimum confidence. Without it the
    estimate falls back to spreading documents evenly across the curve, which is
    far cruder, so callers should pass real values whenever they have them.

    ``doc_counts``, when given, is how many documents of the set each entry of
    ``doc_confidences`` stands for, so a caller extrapolating a sample across a large
    set passes the sample and its multiplicities instead of a list as long as the
    set. Without it every entry is one document.

    The work is bounded by the number of distinct confidences plus
    ``MAX_BURNDOWN_POINTS``, independent of ``total_docs``: ``burndown`` holds every
    review depth up to that cap and evenly spaced depths beyond it, while every
    total (``docs_to_review``, ``residual_error``, ``baseline_error``, effort) is
    computed over the whole ordering.

    ``target_accuracy`` is a percentage (99.0), matching the UI slider.
    """
    total_docs = max(0, int(total_docs))
    target_error_fraction = max(0.0, (100.0 - float(target_accuracy)) / 100.0)

    if total_docs == 0:
        return ReviewEstimate(
            docs_to_review=0,
            total_docs=0,
            implied_cutoff=None,
            residual_error=0.0,
            baseline_error=0.0,
            effort_minutes=0.0,
            effort_minutes_per_doc=0.0,
            estimate_confidence=curve.assess_estimate_confidence(),
            audit_sample_size=0,
            calibration=curve.calibration_health(),
            docs_to_review_low=0,
            docs_to_review_high=0,
            recommend_review_all=False,
            burndown=[],
        )

    # Worst-first ordering, held as (confidence, count) runs rather than one entry
    # per document, so the walk below costs the number of distinct confidences and
    # not the number of documents in the set.
    runs = _worst_first_runs(doc_confidences, doc_counts, total_docs)
    run_values = [value for value, _ in runs]
    run_counts = [count for _, count in runs]
    # Expected wrong fields per document at its run's confidence. A document with no
    # confidence data gets the neutral prior rather than being treated as certainly
    # wrong.
    run_errors = [
        max(0.0, 1.0 - curve.accuracy_at(0.5 if value < 0 else value, prior))
        * fields_per_doc
        for value in run_values
    ]
    # run_starts[j] is the worst-first position of run j's first document, and
    # errors_before[j] the expected errors in every document ahead of it.
    run_starts: List[int] = []
    errors_before: List[float] = []
    position, accumulated = 0, 0.0
    for count, error in zip(run_counts, run_errors):
        run_starts.append(position)
        errors_before.append(accumulated)
        position += count
        accumulated += count * error
    ordered_docs = position
    total_expected_errors = accumulated
    total_fields = fields_per_doc * ordered_docs
    baseline_error = total_expected_errors / total_fields if total_fields > 0 else 0.0

    def residual_at(reviewed: int) -> float:
        """Expected error over the documents left after reviewing the worst
        ``reviewed``; non-increasing in ``reviewed``."""
        if total_fields <= 0 or reviewed >= ordered_docs:
            return 0.0
        j = bisect.bisect_right(run_starts, reviewed) - 1
        removed = errors_before[j] + (reviewed - run_starts[j]) * run_errors[j]
        return max(0.0, total_expected_errors - removed) / total_fields

    def confidence_of(index: int) -> float:
        """Confidence of the document at worst-first position ``index``."""
        return run_values[bisect.bisect_right(run_starts, index) - 1]

    # The smallest review depth whose residual error meets the target. Residual
    # error never rises as more documents are reviewed, so this is a binary search
    # rather than a walk over every depth. The tolerance makes a residual that equals
    # the target exactly (5.0% against 95%) meet it whatever the last bit of the
    # floating-point sum says.
    meets_target = target_error_fraction + 1e-12
    low_n, high_n = 0, ordered_docs
    while low_n < high_n:
        mid = (low_n + high_n) // 2
        if residual_at(mid) <= meets_target:
            high_n = mid
        else:
            low_n = mid + 1
    docs_to_review = low_n

    implied_cutoff = (
        None
        if docs_to_review == 0 or confidence_of(docs_to_review - 1) < 0
        else round(confidence_of(docs_to_review - 1), 4)
    )

    # Residual error at each charted review depth: every depth while the set is
    # small, and at most MAX_BURNDOWN_POINTS depths beyond that, always including
    # zero, the whole set, docs_to_review and every run boundary, so the curve keeps
    # its endpoints, the target marker sits on a plotted point, and a sharp drop
    # over a few documents is not drawn as a gentle slope. Every figure in a point is
    # exact for its depth, and the curve is a straight line between the points.
    burndown: List[Dict[str, Any]] = []
    for n in _burndown_depths(ordered_docs, docs_to_review, run_starts):
        cutoff = None
        if n > 0:
            value = confidence_of(n - 1)
            cutoff = None if value < 0 else round(value, 4)
        burndown.append(
            {
                "docsReviewed": n,
                "residualErrorPct": round(residual_at(n) * 100.0, 4),
                "cutoff": cutoff,
            }
        )

    # Per document: open and orient, check each flagged field, skim the pages to
    # confirm nothing unflagged is wrong. A document with no alerts still costs the
    # overhead and the skim — that is the "labels are correct, mark reviewed" path.
    alerts = (
        fields_per_doc * DEFAULT_ALERT_RATE
        if alerts_per_doc is None
        else alerts_per_doc
    )
    seconds_per_document = (
        seconds_per_doc + alerts * seconds_per_alert + pages_per_doc * seconds_per_page
    )
    auto_accepted = total_docs - docs_to_review
    audit = _audit_sample_size(docs_to_review, auto_accepted)
    # The audit sample is real review work, so its cost belongs in the estimate.
    seconds = (docs_to_review + audit) * seconds_per_document

    estimate_confidence = curve.assess_estimate_confidence()
    calibration = curve.calibration_health()

    # Uncertainty band, tightening as observations accumulate: a prior-driven
    # estimate can be substantially wrong in either direction, so it is reported as
    # a range rather than a point value.
    spread = {
        EstimateConfidence.PRIOR: 0.5,
        EstimateConfidence.PARTIALLY_MEASURED: 0.25,
        EstimateConfidence.MEASURED: 0.1,
        EstimateConfidence.UNRELIABLE: 0.5,
    }[estimate_confidence]
    low = max(0, int(math.floor(docs_to_review * (1.0 - spread))))
    high = min(total_docs, int(math.ceil(docs_to_review * (1.0 + spread))))

    # When confidence doesn't rank correctness, a small worst-first sample is not
    # justified — say so instead of returning a number that looks actionable.
    recommend_review_all = (
        estimate_confidence == EstimateConfidence.UNRELIABLE or not calibration.reliable
    )

    return ReviewEstimate(
        docs_to_review=docs_to_review,
        total_docs=total_docs,
        implied_cutoff=implied_cutoff,
        residual_error=residual_at(docs_to_review),
        baseline_error=baseline_error,
        effort_minutes=seconds / 60.0,
        # Exposed so a caller can price a different review depth without having to
        # divide out the audit sample that effort_minutes already includes.
        effort_minutes_per_doc=seconds_per_document / 60.0,
        estimate_confidence=estimate_confidence,
        audit_sample_size=audit,
        calibration=calibration,
        docs_to_review_low=low,
        docs_to_review_high=high,
        recommend_review_all=recommend_review_all,
        burndown=burndown,
    )
