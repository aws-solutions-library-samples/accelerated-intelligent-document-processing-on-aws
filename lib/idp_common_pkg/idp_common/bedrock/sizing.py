# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Model-aware auto-sizing of shard budgets and confidence list-batch sizes.

The right shard size and confidence list-batch size depend on the MODEL's input
context window and output cap — values a user can't reasonably set by hand. This
module is the single source of truth that derives them from the model's limits
(``bedrock.model_utils``) minus a configurable **context buffer**, so the
pipeline auto-sizes and the user only ever sets one intuitive knob
(``extraction.context_buffer``, default 0.30).

Every derivation is returned as a structured ``SizingPlan`` AND logged (INFO) so
the exact numbers — and the reasoning behind them — are traceable in CloudWatch
and surfaced in the processing report.

Two independent budgets are derived:

- **Input (shard) budget** — how much OCR text + images one agent/shard may hold.
  ``usable_input = max_input_tokens × (1 - context_buffer)``; from that we
  subtract an output reserve (the model may emit up to its output cap) and a
  flat image reserve (``_TOKENS_PER_IMAGE`` per image, which is NOT what an image
  costs on every model; see that constant), and what remains is the per-shard
  OCR-text budget, held under a hard cap: the window less the prompt overhead
  and the images at their real per-family cost (:func:`image_window_tokens`).
  Pages are then grouped to fit.
- **Output (list-batch) budget** — how many list rows one confidence call may
  score. ``usable_output = max_output_tokens × (1 - context_buffer)``; divided
  by an estimated per-row confidence-output cost (bigger for bbox geometry).

Importing this module loads no boto3 or PIL, and it never imports PIL; looking up
a model's limits imports ``bedrock.model_utils``, which loads boto3. Safe to call
from any path.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

# Flat input tokens reserved per page image one agent may attach. This is NOT a
# per-image cost on every model, and it is not the rule
# ``model_utils.estimate_image_tokens`` applies. It was chosen as a generous
# full-page figure before the per-family rules existed, and happens to sit just
# above the standard-tier Claude cap (1,568, Sonnet 4.6 and earlier). On the
# models with a larger rule it under-states one image, measured for a 300-dpi page as sent to an agent
# (us-west-2, 2026-12-25): Claude Sonnet 5 reported 4,761 tokens at full size and
# 3,999 at the 2,000 px the many-image cap clamps a 20-image request to; GPT-6
# Astra's rule gives 9,984 and 3,705 for the same two sizes. Nova Pro's rule books
# 2,610, the largest figure it returns for any image size (the page reports 1,611).
#
# It does not overflow the window in practice because the reserve beside it is
# far larger than what a request uses. The output reserve (89,600 on a 200K
# Claude) is subtracted from the input side, but Bedrock does not count
# ``maxTokens`` against the input window: Sonnet 5 accepted a 111,176-token
# prompt with ``maxTokens`` 128,000, measured. So on the shipped defaults a
# Sonnet 5 section that one agent reads with 20 attached pages (a 27-page
# package of about 30,000 OCR characters, about 7,600 tokens by the chars/4 estimate, so
# within ``single_agent_token_limit``; Bedrock counted 15,958) sent at most
# 110,296 prompt tokens (55% of the window, two agent requests, in-process
# through ``ExtractionService.process_document_section``), although the plan had
# booked 32,000 for its images. The case that comes nearest the window is a
# conversation that adds a ``view_image`` copy of every attached page: 40 page
# images at 2,000 px plus 16,000 tokens of text measured 175,920 on Sonnet 5,
# before the system prompt and the agent's own turns, which is conversation
# growth this reserve does not bound for any figure (the distinct-page limit and
# the conversation manager do).
#
# Replacing the figure with ``estimate_image_tokens`` for the extraction model is
# not the safe change it looks like: with 20 images at 4,000 to 4,784 each beside
# the 89,600 output reserve, Sonnet 5's shard budget would fall from 12,000 to
# 18,000 OCR tokens (by prompt size) to the ``_MIN_SHARD_TOKEN_BUDGET`` floor and
# ``single_agent_token_limit`` would clamp to 0, re-sharding every default
# deployment against an overflow that was not observed.
#
# The one place nothing absorbs the shortfall is a model the limits file does not
# know (an application inference profile ARN, say): its fallback limits carry an
# 8,000-token output cap, so there is almost no output reserve, and its images are
# priced by the legacy (w*h)/750 rule. Ten 300-dpi A4 pages there come to about
# 116,000 tokens beside an 88,000-token shard, over its 180,000-token window. So
# the shard budget is ALSO held under a hard window cap,
# :func:`image_window_tokens`, which prices the images one agent can carry with
# ``estimate_image_tokens`` at the size they are sent. At the default
# ``context_buffer`` and ``max_images_per_agent`` that cap binds for no model in
# ``model_config_limits.yaml`` (their plans are unchanged); a much smaller buffer
# can make it bind on the 300K Nova models (below about 0.035), which is the cap
# doing its job. It is what keeps the property ``test_sizing_image_reserve.py``
# pins true for every model. The cap is the window itself, with no
# ``context_buffer`` behind it: where it binds, the planned text, prompt and
# images add up to the whole window, and the margin is only what the estimates
# over-state. The image side over-states (the render box is larger than a real
# page); the text side may not, because chars/4 under-counts dense numeric text
# (the 27-page package above: about 7,600 estimated, 15,958 counted). It is a bound on
# a model sized with fallback limits, not a guarantee.
_TOKENS_PER_IMAGE = 1600


def image_reserve_tokens(images: int) -> int:
    """Input tokens to reserve for ``images`` attached page images."""
    return int(images) * _TOKENS_PER_IMAGE


# The largest page image the shipped OCR settings produce: pages render at 300 dpi
# and are then fitted inside this box (``ocr.service.DEFAULT_TARGET_WIDTH`` and
# ``DEFAULT_TARGET_HEIGHT``, asserted equal by a test). US Letter and A4 at 300 dpi
# fit inside it, so pricing this box never under-prices a default page sent at
# full size. A page clamped to the many-image dimension keeps its aspect ratio, so
# the clamped box is NOT an upper bound on a clamped page (US Letter clamps to
# 1545x2000, wider than the box's 1444x2000); a clamped page is therefore priced as
# a square of that dimension, which bounds every aspect ratio. A configuration that
# renders larger pages is priced as this box, which changes nothing for Claude
# (its tier cap binds first) or Nova (a flat figure per image), but under-prices
# the two rules that scale with area: OpenAI's patches and the legacy (w*h)/750.
_MAX_DEFAULT_PAGE_PX = (2600, 3600)
# Above this many image blocks Bedrock caps every image at 2,000 px per side
# (``image.BEDROCK_MANY_IMAGE_COUNT_THRESHOLD`` and
# ``image.BEDROCK_MANY_IMAGE_MAX_DIMENSION``, mirrored here so this module does
# not import PIL; a test asserts they are equal). The loader fits pages for
# TWICE the attached count, because a ``view_image`` result can add a copy of a
# page to the same request (see ``ExtractionService._load_document_images``).
_MANY_IMAGE_COUNT_THRESHOLD = 20
_MANY_IMAGE_MAX_DIMENSION = 2000
_VIEW_IMAGE_COPY_FACTOR = 2


def image_window_tokens(model_id: str | None, images: int) -> int:
    """Real input tokens of up to ``images`` page images in one request.

    Each image is priced by ``model_utils.estimate_image_tokens`` for
    ``model_id`` at the size it is sent: the largest default page
    (:data:`_MAX_DEFAULT_PAGE_PX`), or, when the request is sized for more than
    the many-image threshold of blocks, a square of the many-image dimension cap
    (which bounds a clamped page of any aspect ratio). The result is the worst
    over every count from 1 to ``images``, because a smaller count is sent at
    full size and can cost more in total (ten full-size pages against twenty
    clamped ones on the legacy rule). 0 for a text-only model. Used as a hard
    cap beside the flat :func:`image_reserve_tokens`, never in place of it.
    """
    from idp_common.bedrock.model_utils import (
        estimate_image_tokens,
        model_accepts_images,
    )

    if not model_accepts_images(model_id):
        return 0
    worst = 0
    w0, h0 = _MAX_DEFAULT_PAGE_PX
    for count in range(1, max(0, int(images)) + 1):
        if count * _VIEW_IMAGE_COPY_FACTOR > _MANY_IMAGE_COUNT_THRESHOLD:
            # Any page clamped to this dimension fits a square of it.
            side = min(_MANY_IMAGE_MAX_DIMENSION, max(w0, h0))
            w, h = side, side
        else:
            w, h = w0, h0
        worst = max(worst, count * estimate_image_tokens(w, h, model_id))
    return worst


# --- Per-row confidence OUTPUT token estimate -------------------------------
# These used to be duplicated: this module carried a flat per-ROW figure (40, or
# 120 under bbox geometry) while assessment.batching carried a per-CELL figure
# and multiplied by the row's column count. The two disagreed by a factor of the
# column count, because the flat 120 IS the per-cell formula evaluated at exactly
# one column (1 x 40 x 3.0) frozen as if it were universal. This module now owns
# the single estimator (``confidence_rows_per_call``) and assessment.batching
# imports it, so a wide table can never be sized as if it were one column wide.
#
# Fraction of the model's output cap a single assessment call may target. A batch
# sized to the FULL cap truncates on any per-row estimate error, so leave
# headroom for the scalar/group assessments that ride every call and for the
# model being chattier than a chars/4 estimate. 0.5 (was 0.7) because confidence
# output is variable — the model over-generates on a heavy multimodal prompt — and
# sitting on the truncation edge makes the first call rely on the adaptive
# splitter to bisect, which doubles the sequential call count and, under slow
# Bedrock, ran shard Lambdas into their 900s wall.
_OUTPUT_SAFETY_FRACTION = 0.5
# Confidence output per row is driven by the row's COLUMN COUNT, not by the length
# of the extracted values: each scalar column emits a fixed-ish leaf like
# ``"ColumnName": {"confidence": 0.97},`` (column-name tokens + envelope), plus an
# occasional short ``confidence_reason`` on low-confidence cells. Empirically
# (Nova Lite, live-measured on a 6-column financial row) a clean per-cell cost is
# ~28 output tokens; budget ~40 for the column name, the reason allowance on
# sub-0.9 cells, and model chattiness.
_PER_CELL_CONFIDENCE_TOKENS = 40.0
# ``geometry.mode`` in {"llm", "llm_grounded"} appends a per-cell bounding-box
# instruction, so each leaf also emits ``bbox``/``page`` coordinates — measured at
# ~3x the output. Applied ON TOP of the per-cell cost.
_BBOX_GEOMETRY_MULTIPLIER = 3.0
# Column count assumed when the caller cannot supply one (``compute_sizing_plan``
# runs per section BEFORE extraction, so no rows exist yet). Six is the width of a
# typical transaction table and is deliberately not 1: under-estimating the width
# is what produced a permissive batch size. The AUTHORITATIVE size is recomputed
# from the real rows at assessment time by ``compute_token_aware_batch_size``.
_ASSUMED_LIST_COLUMNS = 6
# Output cap assumed when the model is unknown or its limits lookup fails. Small
# on purpose: an unknown model must batch conservatively rather than optimistically.
_FALLBACK_CONFIDENCE_OUTPUT_CAP = 8_000

# Fallbacks when the model is unknown (limits lookup fails). Conservative so an
# unknown model still shards rather than trying a giant single call.
_FALLBACK_INPUT_TOKENS = 180_000
_FALLBACK_OUTPUT_TOKENS = 8_000

# Ceiling on the output reserve, as a fraction of the USABLE INPUT window.
#
# The input budget reserves room for the model's own response by subtracting the
# full usable output window. That is only sensible while a model's output cap is
# small relative to its context window — which held for every Claude/Nova/GPT
# family. xAI Grok 4.6 breaks it: a 524,288-token output cap against a 500,000
# input window means the naive reserve (367,001) EXCEEDS the usable input
# (350,000), driving the shard budget negative and clamping it to
# _MIN_SHARD_TOKEN_BUDGET — so the model with the largest context window would
# shard into 2,000-token pieces.
#
# 0.65 is deliberate, and the constraint is TWO-SIDED — read both directions
# before changing it:
#
#   * LOWERING it re-shards existing models. The binding case is the 200K/128K
#     Claude families: their usable output is 89,600, which is exactly 64.00% of
#     their 140,000 usable input, so any fraction >= 0.64 leaves them untouched
#     while 0.63 raises their shard budget to 19,800 and 0.50 to 38,000.
#     0.64 is the true boundary; 0.65 sits just above it.
#   * RAISING it starves the model this exists for. A bigger cap means less
#     clamping, so Grok's shard budget falls: 90,500 at 0.65, 73,001 at 0.70,
#     3,000 at 0.90, and back to the floor at 1.00 (which is the unclamped
#     behavior).
#
# So 0.65 maximizes the new model's shard budget subject to disturbing no
# existing model. Note the no-op is buffer-INDEPENDENT: the comparison reduces to
# max_output/max_input, so it holds at every ``context_buffer``, not just the
# 0.30 default. test_reserve_clamp_does_not_change_existing_models pins every
# pre-existing row across a range of buffers.
_MAX_OUTPUT_RESERVE_FRACTION_OF_INPUT = 0.65

# Floors/ceilings so derived values stay sane regardless of arithmetic.
_MIN_SHARD_TOKEN_BUDGET = 2_000
_MIN_LIST_BATCH = 1
# Cap list-batch well below the raw output-token math: a very large batch (e.g.
# 500 rows) is a RELIABILITY risk (the model under-enumerates long lists) and a
# LATENCY risk (one slow call), independent of whether the tokens fit. The
# self-healing ladder can always shrink further; starting moderate is safer.
_ABS_MAX_LIST_BATCH = 50
# Per-model-family ceilings on rows per confidence call, applied UNDER the token
# math and under the operator's ``list_batch_size``. These are not token limits:
# they are where a model's greedy decoding was MEASURED to degenerate on the
# repetitive output a confidence batch asks for. Nova Lite (v1) at temperature 0,
# asked to score 25 near-identical rows, emitted the same
# ``{"Date": {"confidence": 1.0}, ...}`` object 189 times until it hit its
# 10,000-token cap — on 4/4 offline replays and on every live small_narrow run
# (each costing ~60 s and 10,000 output tokens before the adaptive splitter
# recovered the rows at 12). The same inputs at 13 rows: 0/4 offline, 1/5 live;
# at 8 rows: 0/8. The fit-by-tokens answer for that row shape is 41, so no token
# constant expresses this. Measured on nova-lite; nova-micro is the smaller
# sibling and gets the same ceiling; Nova Pro/Premier/Nova 2 are unmeasured and
# deliberately NOT listed (an unmeasured cap would be a guess in either direction).
_MODEL_LIST_BATCH_CEILINGS: tuple[tuple[str, int], ...] = (
    (r"amazon\.nova-(lite|micro)", 12),
)
# Floor and per-call overhead for the OUTPUT budget a confidence call requests
# (``confidence_output_budget``). A degenerate response — the repetition loop
# above — otherwise runs to the model's full cap; requesting only what a correct
# answer needs turns a 10,000-token / 60 s failure into a ~2,000-token / 8 s one,
# and the adaptive splitter recovers either way. The overhead covers the scalar
# and group leaves, the JSON envelope and a code fence; the floor keeps a
# scalar-only document from ever being budgeted below what a verbose answer needs.
_CONFIDENCE_OUTPUT_OVERHEAD_TOKENS = 1_500
_MIN_CONFIDENCE_OUTPUT_BUDGET = 2_000
# What :func:`confidence_rows_for_per_row_tokens` returns when the part of the
# call that rides EVERY batch (the scalars, groups and other lists) leaves no
# room for even one row under the output cap. No batch size can fix that: every
# call would carry the same fixed part and truncate. Callers must score the
# fixed part separately (``partition_confidence_fields``) instead of slicing the
# list into one-row calls bound to truncate (#2805). Falsy on purpose, so a
# caller that forgets to check fails loudly at ``range(0, n, 0)`` rather than
# silently planning truncating calls.
CONFIDENCE_DOES_NOT_FIT = 0


@dataclass
class SizingPlan:
    """The derived, model-aware sizing decisions for one document/section.

    All token figures are estimates (chars/4 + image heuristic). ``notes`` holds
    a human-readable trace of the calculation for the processing report.
    """

    model_id: str
    context_buffer: float
    max_input_tokens: int
    max_output_tokens: int
    # Input side
    image_reserve_tokens: int
    output_reserve_tokens: int
    shard_token_budget: int
    max_pages_per_shard: int
    # Output side
    list_batch_size: int
    geometry_mode: str | None = None
    # Measured per-request prompt overhead (system prompt, rendered task prompt
    # with the class schema, few-shot text, forced toolSpec, agentic restatement)
    # that was SUBTRACTED from the shard budget. 0 when the caller could not
    # measure it (then the blanket buffer alone absorbs it, as before #775).
    prompt_overhead_tokens: int = 0
    # Real tokens of the images one agent can carry, priced per model family
    # (:func:`image_window_tokens`). The shard budget never exceeds what the
    # input window leaves after these and the prompt overhead.
    image_window_tokens: int = 0
    # Whether each value was auto-derived (True) or came from an explicit override.
    overrides: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "context_buffer": self.context_buffer,
            "max_input_tokens": self.max_input_tokens,
            "max_output_tokens": self.max_output_tokens,
            "image_reserve_tokens": self.image_reserve_tokens,
            "output_reserve_tokens": self.output_reserve_tokens,
            "shard_token_budget": self.shard_token_budget,
            "max_pages_per_shard": self.max_pages_per_shard,
            "list_batch_size": self.list_batch_size,
            "geometry_mode": self.geometry_mode,
            "prompt_overhead_tokens": self.prompt_overhead_tokens,
            "image_window_tokens": self.image_window_tokens,
            "overrides": self.overrides,
        }


def _resolve_limits(model_id: str | None) -> tuple[int, int, bool]:
    """Return (max_input_tokens, max_output_tokens, resolved_ok)."""
    if not model_id:
        return _FALLBACK_INPUT_TOKENS, _FALLBACK_OUTPUT_TOKENS, False
    from idp_common.bedrock.model_utils import (
        get_model_max_input_tokens,
        get_model_max_output_tokens,
    )

    try:
        max_in = get_model_max_input_tokens(model_id)
    except Exception:  # noqa: BLE001 - unknown model → conservative fallback
        max_in = _FALLBACK_INPUT_TOKENS
        resolved_in = False
    else:
        resolved_in = True
    try:
        max_out = get_model_max_output_tokens(model_id)
    except Exception:  # noqa: BLE001
        max_out = _FALLBACK_OUTPUT_TOKENS
        resolved_out = False
    else:
        resolved_out = True
    return max_in, max_out, (resolved_in and resolved_out)


def confidence_per_row_tokens(
    num_columns: int | None, geometry_mode: str | None
) -> float:
    """Estimated confidence OUTPUT tokens for one list row.

    ``num_columns`` is the row's confidence-leaf count (its scalar columns plus the
    scalars inside any nested group or list); ``None``/non-positive falls
    back to :data:`_ASSUMED_LIST_COLUMNS`. Bounding-box geometry modes multiply
    the per-cell cost because each leaf also emits coordinates.
    """
    cols = num_columns if (num_columns and num_columns > 0) else _ASSUMED_LIST_COLUMNS
    per_row = cols * _PER_CELL_CONFIDENCE_TOKENS
    if (geometry_mode or "").lower() in ("llm", "llm_grounded"):
        per_row *= _BBOX_GEOMETRY_MULTIPLIER
    return per_row


def confidence_leaf_count(node: Any) -> int:
    """Confidence leaves a correct answer emits for ``node``, counted at every depth.

    One leaf per scalar (a null still emits one), recursing through dicts and
    lists, so a list row carrying a nested group or its own list is counted by
    what it actually emits rather than by its top-level keys. A list whose items
    are scalars counts one leaf per item. This is the count both
    :func:`confidence_output_budget` and the batch sizer use, so the size a call
    is planned at and the budget it then requests cannot disagree.
    """
    if isinstance(node, dict):
        return sum(confidence_leaf_count(v) for v in node.values())
    if isinstance(node, list):
        return sum(
            confidence_leaf_count(item) if isinstance(item, (dict, list)) else 1
            for item in node
        )
    return 1


def _resolved_confidence_cap(output_cap: int | None) -> int:
    return (
        int(output_cap)
        if (output_cap and output_cap > 0)
        else _FALLBACK_CONFIDENCE_OUTPUT_CAP
    )


def confidence_fixed_part_fits(
    output_cap: int | None,
    per_row_tokens: float,
    fixed_tokens: float | None,
) -> bool:
    """Whether a call carrying the fixed part and ONE row fits the output cap.

    The estimate of such a call is ``fixed_tokens + per_row_tokens +``
    :data:`_CONFIDENCE_OUTPUT_OVERHEAD_TOKENS`, the same terms
    :func:`confidence_rows_for_per_row_tokens` subtracts from the cap. True when
    there is no fixed part (``None`` or not positive): the list alone is then the
    whole call, and a row too large for the cap on its own is a different
    condition with a different remedy.
    """
    if fixed_tokens is None or fixed_tokens <= 0:
        return True
    cap = _resolved_confidence_cap(output_cap)
    one_row = max(0.0, float(per_row_tokens))
    return float(fixed_tokens) + one_row + _CONFIDENCE_OUTPUT_OVERHEAD_TOKENS <= cap


def partition_confidence_fields(
    fields: dict[str, Any],
    output_cap: int | None,
    geometry_mode: str | None,
) -> list[list[str]]:
    """Group ``fields`` into confidence calls whose estimated output fits the cap.

    Used when the fixed part of a section does not fit beside its sliced list
    (:data:`CONFIDENCE_DOES_NOT_FIT`). Each field is estimated as its confidence
    leaves (:func:`confidence_leaf_count`) at the per-cell cost, and fields are
    packed greedily, in their extraction order, into groups whose estimate plus
    :data:`_CONFIDENCE_OUTPUT_OVERHEAD_TOKENS` stays within the cap. Every key
    lands in exactly one group, so every field is scored exactly once.

    A field too large for a call on its own gets a group to itself. For a list
    that is what lets the batcher slice it like any other list. For a group or a
    scalar it cannot be split further at this level: its call is the one the
    caller would have made for it anyway, and the truncation path reports it.
    """
    cap = _resolved_confidence_cap(output_cap)
    per_cell = confidence_per_row_tokens(1, geometry_mode)
    room = cap - _CONFIDENCE_OUTPUT_OVERHEAD_TOKENS
    groups: list[list[str]] = []
    current: list[str] = []
    current_tokens = 0.0
    for key, value in fields.items():
        tokens = confidence_leaf_count(value) * per_cell
        if current and current_tokens + tokens > room:
            groups.append(current)
            current, current_tokens = [], 0.0
        current.append(key)
        current_tokens += tokens
    if current:
        groups.append(current)
    return groups


def confidence_rows_for_per_row_tokens(
    output_cap: int | None,
    per_row_tokens: float,
    ceiling: int | None = None,
    fixed_tokens: float | None = None,
) -> int:
    """Rows that fit one confidence call, given a per-row output-token estimate.

    ``floor(output_cap x _OUTPUT_SAFETY_FRACTION / per_row_tokens)``, clamped to
    ``[_MIN_LIST_BATCH, ceiling]``. ``ceiling`` defaults to
    :data:`_ABS_MAX_LIST_BATCH`; a caller with a user-configured ceiling passes the
    smaller of the two. An unknown ``output_cap`` uses
    :data:`_FALLBACK_CONFIDENCE_OUTPUT_CAP` rather than trusting a configured value.

    ``fixed_tokens`` is the estimated output of everything ELSE the call carries —
    the scalar and group leaves and every other list, which ride every batch
    unsliced. When given, the rows must also fit in what the cap leaves after it
    and :data:`_CONFIDENCE_OUTPUT_OVERHEAD_TOKENS`, so the whole call's estimate
    stays under the cap. The safety fraction alone does not guarantee that: a
    section with many scalars, or a second list, can carry more fixed output than
    the half of the cap the fraction leaves free. When the fixed part is small the
    fraction is the tighter bound and the result is unchanged; when it is omitted
    (no rows exist yet, as in :func:`compute_sizing_plan`) only the fraction
    applies.

    When a positive ``fixed_tokens`` leaves no room for ONE row
    (:func:`confidence_fixed_part_fits` is False), the result is
    :data:`CONFIDENCE_DOES_NOT_FIT` rather than a clamped 1: every call would
    carry the same fixed part, so every call would be planned to truncate, and
    the caller has to take the fixed part out of the list's calls (#2805). That
    is checked before any ``ceiling``, because a pinned batch of one does not
    shrink the fixed part either. Without ``fixed_tokens`` the result is never
    below 1: a single row too large for the cap on its own is the oversized-row
    condition the batcher reports, not something sizing can split.
    """
    cap = _resolved_confidence_cap(output_cap)
    if not confidence_fixed_part_fits(cap, per_row_tokens, fixed_tokens):
        return CONFIDENCE_DOES_NOT_FIT
    # _ABS_MAX_LIST_BATCH applies ONLY when auto-deriving (no explicit ceiling). An
    # explicit ceiling is a deliberate user choice and is honoured in full: clamping
    # it here would silently turn a pinned 75 into 50, which earlier releases did
    # not do on the path that decides the real batch. The reliability cap therefore
    # bounds what the SYSTEM picks, never what the operator asked for.
    if ceiling is not None:
        limit = max(_MIN_LIST_BATCH, ceiling)
    else:
        limit = _ABS_MAX_LIST_BATCH
    if per_row_tokens <= 0:
        return limit
    budget = cap * _OUTPUT_SAFETY_FRACTION
    if fixed_tokens is not None:
        budget = min(
            budget,
            cap - max(0.0, float(fixed_tokens)) - _CONFIDENCE_OUTPUT_OVERHEAD_TOKENS,
        )
    derived = int(max(0.0, budget) // per_row_tokens)
    return max(_MIN_LIST_BATCH, min(limit, derived))


def model_list_batch_ceiling(model_id: str | None) -> int | None:
    """The measured per-family ceiling on rows per confidence call, or None.

    See :data:`_MODEL_LIST_BATCH_CEILINGS` for why this exists and how it was
    measured; it bounds what the SYSTEM derives and also what the operator's
    ``list_batch_size`` allows, because above it the model does not truncate on
    tokens — it loops until the cap, whatever the cap is.
    """
    if not model_id:
        return None
    lowered = model_id.lower()
    for pattern, ceiling in _MODEL_LIST_BATCH_CEILINGS:
        if re.search(pattern, lowered):
            return ceiling
    return None


def confidence_rows_per_call(
    output_cap: int | None,
    num_columns: int | None,
    geometry_mode: str | None,
    ceiling: int | None = None,
    model_id: str | None = None,
    fixed_tokens: float | None = None,
) -> int:
    """Rows one confidence call can score without truncating.

    ``num_columns`` is the number of confidence leaves one row emits (see
    :func:`confidence_leaf_count`); ``fixed_tokens`` is passed through to
    :func:`confidence_rows_for_per_row_tokens`.

    There is no single correct constant here — the answer is a function of the
    model's output cap, the geometry mode and the column count. On a 10,000-cap
    model with bounding boxes it is 41 rows for a 1-column list, 13 for 3 columns
    and 5 for 8; on Sonnet 5 (128,000) the reliability ceiling binds first. When
    ``model_id`` names a family with a measured degeneration ceiling
    (:func:`model_list_batch_ceiling`) the result never exceeds it — so Nova Lite
    itself gives 12, 12 and 5 for those three shapes.

    :data:`CONFIDENCE_DOES_NOT_FIT` passes through unchanged: the family ceiling
    bounds a batch that exists, it does not turn "no batch fits" into one row.
    """
    rows = confidence_rows_for_per_row_tokens(
        output_cap,
        confidence_per_row_tokens(num_columns, geometry_mode),
        ceiling,
        fixed_tokens=fixed_tokens,
    )
    if rows == CONFIDENCE_DOES_NOT_FIT:
        return rows
    family = model_list_batch_ceiling(model_id)
    if family is not None:
        rows = max(_MIN_LIST_BATCH, min(rows, family))
    return rows


def confidence_output_budget(
    extraction_results: Any,
    geometry_mode: str | None,
    output_cap: int | None,
) -> int:
    """maxTokens to request for ONE confidence call over ``extraction_results``.

    A correct answer emits one leaf per scalar and one leaf per cell of every
    list row (:func:`confidence_per_row_tokens` per row, which is already ~2x the
    measured clean cost), plus :data:`_CONFIDENCE_OUTPUT_OVERHEAD_TOKENS`. The
    budget is that sum, never below :data:`_MIN_CONFIDENCE_OUTPUT_BUDGET` and
    never above the model's cap. Requesting only this — instead of the model's
    full cap — bounds the cost of a degenerate response (see
    :data:`_MODEL_LIST_BATCH_CEILINGS`): a loop is cut off after the budget and
    the batcher's truncation path recovers the rows exactly as before.

    Rows are counted at every depth (a list of instances carrying their own
    lists is scored row by row too); a list whose items are scalars counts one
    leaf per item.
    """
    per_cell = confidence_per_row_tokens(1, geometry_mode)
    leaves = confidence_leaf_count(extraction_results)
    budget = int(leaves * per_cell) + _CONFIDENCE_OUTPUT_OVERHEAD_TOKENS
    budget = max(_MIN_CONFIDENCE_OUTPUT_BUDGET, budget)
    cap = int(output_cap) if (output_cap and output_cap > 0) else None
    if cap is not None:
        budget = min(budget, cap)
    return budget


def compute_sizing_plan(
    *,
    model_id: str | None,
    context_buffer: float = 0.30,
    geometry_mode: str | None = None,
    max_images_per_agent: int = 20,
    default_max_pages_per_shard: int = 5,
    # The model that runs the CONFIDENCE pass. Defaults to ``model_id`` only for
    # back-compat; callers should pass ``extraction.confidence.model``, because the
    # list-batch figure is meaningless when derived from the extraction model.
    confidence_model_id: str | None = None,
    # Confidence-leaf width of the list's rows, when known. ``compute_sizing_plan``
    # runs before extraction, so this is normally None and a conservative width is
    # assumed; the authoritative value is recomputed from real rows at assessment time.
    list_columns: int | None = None,
    # Explicit overrides (None = auto-derive). Kept so power users / tests can pin.
    shard_token_budget_override: int | None = None,
    max_pages_per_shard_override: int | None = None,
    list_batch_size_override: int | None = None,
    # Measured tokens of everything in the request that is NOT page text: system
    # prompt, the task prompt with the class schema rendered in, few-shot text,
    # the forced toolSpec, the agentic schema restatement. Subtracted from the
    # shard budget so page text is budgeted against the room actually left
    # (#775). ``context_buffer`` then stays a pure safety margin ON TOP of it,
    # instead of being the thing that silently absorbs it — which meant a
    # prompt-heavy configuration was over-budgeted and prompt de-duplication
    # could never change a shard count.
    prompt_overhead_tokens: int = 0,
    log_label: str = "extraction",
) -> SizingPlan:
    """Derive shard + list-batch sizing from the model's context/output windows.

    ``context_buffer`` (0.0-0.95) is the fraction of each window kept free as
    safety headroom (default 0.30 — never use more than 70% of a window). All
    outputs are floored to sane minimums. Explicit ``*_override`` args short-
    circuit the corresponding derivation (auto-sizing only fills the gaps).
    """
    buffer = min(max(float(context_buffer), 0.0), 0.95)
    max_in, max_out, resolved = _resolve_limits(model_id)

    usable_input = int(max_in * (1.0 - buffer))
    usable_output = int(max_out * (1.0 - buffer))

    # --- Input (shard) budget ---
    # Reserve room for the model's own output and for page images, then the rest
    # is the per-shard OCR-text budget. The agent may emit up to a full response,
    # but the reserve is capped so a model whose output cap rivals its context
    # window cannot starve its own shard budget (see the constant's comment).
    output_reserve = min(
        usable_output, int(usable_input * _MAX_OUTPUT_RESERVE_FRACTION_OF_INPUT)
    )
    image_reserve = image_reserve_tokens(max_images_per_agent)
    prompt_overhead = max(0, int(prompt_overhead_tokens or 0))
    # The hard cap: the page text, the prompt and the images at their real cost
    # must fit the window itself. With ``max_images_per_agent: 0`` (no limit)
    # nothing bounds the attached count, and this is best-effort: it prices the
    # page ceiling (or the many-image threshold when that is off too), but the
    # repack in ``plan_shards`` can put more pages than the page ceiling in one
    # shard, so the request-size guard (``fit_images_in_request``) is then the
    # only real backstop.
    window_images = image_window_tokens(
        model_id,
        max_images_per_agent
        if max_images_per_agent > 0
        else (int(default_max_pages_per_shard or 0) or _MANY_IMAGE_COUNT_THRESHOLD),
    )
    derived_shard_budget = max(
        _MIN_SHARD_TOKEN_BUDGET,
        min(
            usable_input - output_reserve - image_reserve - prompt_overhead,
            max_in - window_images - prompt_overhead,
        ),
    )
    shard_token_budget = (
        int(shard_token_budget_override)
        if shard_token_budget_override
        else derived_shard_budget
    )
    max_pages_per_shard = (
        int(max_pages_per_shard_override)
        if max_pages_per_shard_override is not None
        else default_max_pages_per_shard
    )

    # --- Output (list-batch) budget ---
    # This is a CONFIDENCE-pass figure, so it must be derived from the confidence
    # model's output cap, not the extraction model's. It previously used
    # ``usable_output`` (the extraction model), which on a Sonnet-5-extracts /
    # Nova-Lite-scores setup computed 128,000 x 0.7 / 120 = 746, clamped to 50, and
    # reported "50 rows" while the assessment path actually used 13. The value here
    # is an UPPER-BOUND estimate for the processing report: the authoritative size
    # is recomputed per field from the real rows by
    # ``assessment.batching.compute_token_aware_batch_size``.
    conf_model = confidence_model_id or model_id
    _, conf_max_out, conf_resolved = _resolve_limits(conf_model)
    per_row = confidence_per_row_tokens(list_columns, geometry_mode)
    derived_list_batch = confidence_rows_per_call(
        conf_max_out if conf_resolved else None,
        list_columns,
        geometry_mode,
        model_id=conf_model,
    )
    list_batch_size = (
        int(list_batch_size_override)
        if list_batch_size_override
        else derived_list_batch
    )

    overrides = {
        k: v
        for k, v in {
            "shard_token_budget": shard_token_budget_override,
            "max_pages_per_shard": max_pages_per_shard_override,
            "list_batch_size": list_batch_size_override,
        }.items()
        if v is not None
    }

    plan = SizingPlan(
        model_id=model_id or "(unknown)",
        context_buffer=buffer,
        max_input_tokens=max_in,
        max_output_tokens=max_out,
        image_reserve_tokens=image_reserve,
        output_reserve_tokens=output_reserve,
        shard_token_budget=shard_token_budget,
        max_pages_per_shard=max_pages_per_shard,
        list_batch_size=list_batch_size,
        geometry_mode=geometry_mode,
        prompt_overhead_tokens=prompt_overhead,
        image_window_tokens=window_images,
        overrides=overrides,
    )

    # Full, traceable calculation log (this is the "trace how the doc is sized"
    # requirement — every number and its derivation is here).
    logger.info(
        "Model-aware sizing (%s): model=%s resolved=%s buffer=%.2f "
        "input_window=%d output_cap=%d | usable_in=%d usable_out=%d "
        "image_reserve=%d(%dimg) image_window=%d output_reserve=%d "
        "prompt_overhead=%d "
        "-> shard_token_budget=%d "
        "max_pages_per_shard=%d | confidence_model=%s(cap=%d resolved=%s) "
        "cols=%s per_row_out=%d(geometry=%s) -> list_batch_size=%d(estimate) "
        "| overrides=%s",
        log_label,
        plan.model_id,
        resolved,
        buffer,
        max_in,
        max_out,
        usable_input,
        usable_output,
        image_reserve,
        max_images_per_agent,
        window_images,
        output_reserve,
        prompt_overhead,
        shard_token_budget,
        max_pages_per_shard,
        conf_model or "(unknown)",
        conf_max_out,
        conf_resolved,
        list_columns if list_columns else f"assumed {_ASSUMED_LIST_COLUMNS}",
        per_row,
        geometry_mode,
        list_batch_size,
        overrides or "none",
    )
    return plan


# --- The correction pass's room (#2876) ---------------------------------------
# The correction pass after a sharded Advanced extraction sends one prompt holding
# the whole section's OCR text, the class schema, the merged result, its empty
# paths and the merge's conflicts, and lets the agent open a few page images. The
# prompt is measured before the call, so the question is only whether it fits.
#
# The room is NOT ``window x (1 - buffer) - the model's output cap``. That is what
# the shard plan subtracts, where it is harmless; here it leaves a 200K Claude
# with 128K output (Sonnet 5, Sonnet 4.6) 140,000 - 128,000 = 12,000 tokens before
# the images, and the pass skipped every section a default deployment shards.
# Bedrock does not draw ``maxTokens`` from the input window (Sonnet 5 accepted a
# 191,352-token prompt with maxTokens 128,000, and Sonnet 4.6 159,506, us-west-2,
# 2026-12-25), so the output only takes room as conversation growth: what the
# agent submits re-enters the next request. That is reserved as the corrections
# the pass can plausibly return, not the model's cap; the request still asks for
# the full cap, so a longer answer is not cut off.
#
# Two limits, the tighter wins:
#
# - buffered: the estimated prompt + the expected output + the images at their
#   real per-family cost (:func:`image_window_tokens`) + the agent's own overhead
#   stay within ``window x (1 - context_buffer)``, the same margin the shard plan
#   keeps;
# - window: the same sum with the prompt counted at
#   :data:`_TEXT_UNDERCOUNT_FACTOR` times its chars/4 estimate stays within the
#   window itself. This is the one that binds on a 200K model, and it is what
#   keeps a request inside the window on text that counts far above chars/4.
#
# A model with no limits row is sized with the fallback limits
# (:func:`_resolve_limits`), so it is bounded too.

#: How many times its chars/4 estimate the correction prompt can really be.
#: Measured on Claude Sonnet 5 in us-west-2 on 2026-12-25: the correction prompts
#: of four ExtractBench Pro sections (17,000 to 65,000 tokens by chars/4) counted
#: 1.07x to 1.56x their estimate, and the OCR text of
#: ``samples/lending_package-long.pdf`` (dense numeric statements, the worst text
#: measured) 2.09x; Sonnet 4.6 counted that text at 1.61x. The figure sits above
#: every one of them. Text that counts higher still can overflow, and is refused by
#: Bedrock before it is billed; the pass then fails and the merge is kept.
_TEXT_UNDERCOUNT_FACTOR = 2.2
#: The answer a correction pass gives regardless of how much it lists. Sonnet 5
#: reasons before it submits, and over six ExtractBench Pro sections its turns
#: added up to 7,989 to 31,836 output tokens (us-west-2, 2026-12-25), for 0 to 29
#: applied corrections: the reasoning, not the corrections, sets the size. Every
#: turn is sent back as input in the agent's next request, which is why the
#: answer is booked in the window at all. The pass's largest request measured
#: 85,262 tokens, on a 16,767-token prompt that opened six pages and took five
#: turns.
_CORRECTION_OUTPUT_BASE_TOKENS = 32_000
#: Output per correctable target (an empty path or a merge conflict) on top of
#: the base: a path, a value and a reason, for the share of them it fills.
_CORRECTION_OUTPUT_TOKENS_PER_TARGET = 25
#: The agent's own input beyond the prompt: the system prompts and the tool
#: specifications sent with every request. Measured at 3,808 on Sonnet 5.
_CORRECTION_AGENT_OVERHEAD_TOKENS = 6_000


@dataclass
class CorrectionPassRoom:
    """Whether one correction-pass prompt fits its model, and the figures."""

    model_id: str
    resolved: bool
    max_input_tokens: int
    max_output_tokens: int
    context_buffer: float
    prompt_tokens: int
    output_reserve_tokens: int
    image_tokens: int
    agent_overhead_tokens: int
    #: The largest prompt, in chars/4 tokens, either limit allows.
    room_tokens: int
    #: Which limit set ``room_tokens``: "window" or "buffered".
    binding: str

    @property
    def fits(self) -> bool:
        return self.prompt_tokens <= self.room_tokens

    def describe(self) -> str:
        """One line for the log and the section's ``correction_pass.reason``."""
        limits = "" if self.resolved else " (no limits row: fallback limits)"
        return (
            f"its prompt (~{self.prompt_tokens:,} tokens by chars/4) does not fit "
            f"{self.model_id}{limits}: a {self.max_input_tokens:,}-token window "
            f"leaves room for ~{max(0, self.room_tokens):,} after "
            f"{self.image_tokens:,} for page images, {self.output_reserve_tokens:,} "
            f"for its answer and {self.agent_overhead_tokens:,} for the agent, with "
            f"the prompt counted at {_TEXT_UNDERCOUNT_FACTOR}x its estimate"
            if self.binding == "window"
            else (
                f"its prompt (~{self.prompt_tokens:,} tokens by chars/4) does not "
                f"fit {self.model_id}{limits}: {1 - self.context_buffer:.0%} of a "
                f"{self.max_input_tokens:,}-token window leaves room for "
                f"~{max(0, self.room_tokens):,} after {self.image_tokens:,} for page "
                f"images, {self.output_reserve_tokens:,} for its answer and "
                f"{self.agent_overhead_tokens:,} for the agent"
            )
        )


def correction_output_reserve(model_id: str | None, targets: int) -> int:
    """Output tokens to book for a correction pass with ``targets`` to correct.

    ``targets`` is the number of empty paths and conflicts the prompt lists. The
    figure is never above the model's output cap. For a model with no limits row
    that cap is the fallback 8,000, below the measured reasoning base, so such a
    model books less for its answer than a listed one. Its images are still priced
    by its own family's rule (a new Claude id with no row gets the Anthropic rule),
    so what keeps it inside its window is that the sizing assumes the fallback
    window of 180,000 input tokens. That is smaller than most current models'
    windows but not all of them: Amazon Nova Micro's is 128,000, so a model like it
    reached through an id that names no model (an application inference profile
    ARN) is sized above its real window, and only the 8,000-token output cap and
    the context buffer bound its request.
    """
    _, max_out, _ = _resolve_limits(model_id)
    expected = (
        _CORRECTION_OUTPUT_BASE_TOKENS
        + max(0, int(targets)) * _CORRECTION_OUTPUT_TOKENS_PER_TARGET
    )
    return min(max_out, expected)


def correction_pass_room(
    *,
    model_id: str | None,
    prompt_tokens: int,
    targets: int,
    images: int,
    context_buffer: float = 0.30,
) -> CorrectionPassRoom:
    """Size one correction-pass request (see the comment above the constants).

    ``prompt_tokens`` is the prompt's chars/4 estimate, ``targets`` the number of
    empty paths and conflicts it lists and ``images`` the most page images the
    agent may open. Logs the calculation at INFO.
    """
    buffer = min(max(float(context_buffer), 0.0), 0.95)
    max_in, max_out, resolved = _resolve_limits(model_id)
    output_reserve = correction_output_reserve(model_id, targets)
    image_tokens = image_window_tokens(model_id, images)
    overhead = _CORRECTION_AGENT_OVERHEAD_TOKENS
    fixed = output_reserve + image_tokens + overhead
    buffered = int(max_in * (1.0 - buffer)) - fixed
    window = int((max_in - fixed) / _TEXT_UNDERCOUNT_FACTOR)
    room, binding = (window, "window") if window <= buffered else (buffered, "buffered")
    plan = CorrectionPassRoom(
        model_id=model_id or "(unknown)",
        resolved=resolved,
        max_input_tokens=max_in,
        max_output_tokens=max_out,
        context_buffer=buffer,
        prompt_tokens=int(prompt_tokens),
        output_reserve_tokens=output_reserve,
        image_tokens=image_tokens,
        agent_overhead_tokens=overhead,
        room_tokens=room,
        binding=binding,
    )
    logger.info(
        "Correction pass sizing: model=%s resolved=%s window=%d output_cap=%d "
        "buffer=%.2f | prompt=%d(chars/4) targets=%d output_reserve=%d "
        "images=%d(%dimg) agent_overhead=%d | buffered_room=%d window_room=%d"
        "(x%.1f) -> room=%d (%s) fits=%s",
        plan.model_id,
        resolved,
        max_in,
        max_out,
        buffer,
        plan.prompt_tokens,
        targets,
        output_reserve,
        image_tokens,
        images,
        overhead,
        buffered,
        window,
        _TEXT_UNDERCOUNT_FACTOR,
        room,
        binding,
        plan.fits,
    )
    return plan
