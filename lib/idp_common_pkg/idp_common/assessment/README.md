Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Assessment Service for IDP Accelerator

This module provides the **standalone confidence assessment step** for the IDP
Accelerator. As of config **v0.6**, confidence is an **output of extraction**:
its settings live under `extraction.confidence.*` (and geometry under
`extraction.geometry.*`), not a top-level `assessment.*` block. This service
implements the standalone step that runs on the Simple (non-agentic) path when
`extraction.confidence.mode: separate` (the default). On the agentic path, and
for `integrated` mode, confidence is produced inside extraction and this
standalone step auto-skips.

> **Granular assessment is retired.** The former `GranularAssessmentService` /
> `granular_service.py` and the `extraction.confidence.granular` config field
> have been **deleted**. Large lists are handled by the standalone large-list
> batching described below (plus a bounded missing-row retry). Any leftover
> `granular.*` keys still validate but are ignored. See
> `docs/migration-granular-retirement.md`.

> **A group answered with a list is read as the group (#3035).** The confidence
> model sometimes returns a group (object) field, or a group nested in one, as a
> list. `_finalize_assessment` reads it through `normalise_group_assessment` when
> the list's shape says which field each entry is for: objects keyed by the group's
> own fields (no key repeated, which covers a one-element list holding the whole
> group), one entry per field in the schema's order where each entry has that
> field's shape and no two fields share a shape (so `bha_1` to `bha_4`, all
> `{vibration_feet}`, are not read by position), or a one-element list holding a
> single leaf. A list it cannot read
> becomes a null-confidence leaf (`UNREADABLE_LIST_REASON`), which
> `_missing_scalar_fields` reports and the missing-field retry re-scores, instead of
> the default 0.5 it used to get, which counted as scored and so was never retried.
> The same applies to a one-element list holding a simple field's leaf.

> **A list row with a nested group or an inner list is not "unscored."**
> `batching._row_confidence_missing` used to look exactly one level down, so a
> nested group inside a list row was mistaken for a confidence leaf (a group has no
> `confidence` key, so the lookup returned `None`) and an inner list was skipped by
> the `isinstance(v, dict)` filter entirely. Measured live on a 3-record pay
> statement whose rows carry an `Employee` group and an `Earnings` list: every leaf
> came back at 0.99–1.0 with OCR geometry and `truncated_calls: 0`, and the section
> still reported `assessment_incomplete` (**error**) for all 3 rows after burning a
> `claude-sonnet-5:1m` escalation that recovered 0 — a stronger model reproduces
> the identical shape, so the ladder had no way out. The predicate now recurses
> (`_iter_confidence_leaves`). Pre-existing for any list-of-object attribute whose
> rows contain a group or an inner list; multi-instance sections (GitHub #715) make
> every record a row, so it became universal there.
>
> Two consequences worth knowing: a row whose group carries no leaves at all, next
> to at least one scored scalar leaf, now counts as scored (the old predicate
> flagged it); and for a wrapped class the retry unit is the whole record, so one
> unscored leaf anywhere re-runs that entire record.

> **Multi-instance (#715).** `_get_class_schema` returns the **effective** schema,
> so a flagged class's `instances` array is a real top-level array property here:
> the `attr_type == "list"` branch produces `instances[i]` row keys,
> `resolve_array_item_thresholds` resolves per-record sub-field thresholds, and
> `batching._schema_field_mismatch_reason` does not blacklist the section. Without
> the wrap, `instances` is an unknown key and the whole section collapses to one
> `{"confidence": 0.5}` leaf that the escalation ladder then skips permanently.
> Two known granularity losses for a flagged class: `_format_property_descriptions`
> descends one level under an array, so a nested group/list *inside* a record loses
> its sub-field descriptions in the confidence prompt; and
> `assessment_function/assessment_validator.py` compares one top-level attribute
> (`instances`) rather than per-field.

> **Compact reasons (default prompts).** The shipped confidence prompts ask the
> model to emit `confidence_reason` **only for leaves below 0.9 confidence**;
> confident leaves emit just `{"confidence": <score>}`. Because output tokens
> dominate assessment cost, this materially cuts cost with no effect on the
> scores or threshold/alert logic (`_enhance_dict_assessment` spreads whatever
> leaf keys are present). The many `confidence_reason`-on-every-field examples
> below predate this and are illustrative of the *structure*, not the
> reason-frequency. Widen the 0.9 threshold in the confidence `task_prompt` to
> get a reason on every field.

> **Integrated (simple-path) response shapes.** In `integrated` mode the single
> extraction inference returns values **and** confidence. The service prefers a
> `{"extraction": {...}, "confidence": {...}}` envelope, but also lifts a
> `field_assessment` (or `confidence`) **sibling** key emitted next to the
> extracted fields — stripping it from `inference_result` and promoting it to
> `explainability_info` so the standalone step auto-skips (avoids a redundant
> second Bedrock pass). See `ExtractionService._split_inline_confidence`.

## Overview

The Assessment service is designed to assess the confidence and accuracy of extraction results by analyzing them against source documents using LLMs. It supports both text and image content analysis and provides detailed confidence scores and explanations for each extracted attribute, applying configured confidence thresholds (threshold enrichment) to each field.

## Features

- **LLM-powered confidence assessment** using Amazon Bedrock models
- **Multi-modal analysis** with support for both document text and images
- **Automatic bounding box processing** with spatial localization of extracted fields
- **UI-compatible geometry output** for immediate visualization
- **Optimized token usage** with pre-generated text confidence data, which is smaller than the full OCR results
- **Structured confidence output** with scores and explanations per attribute
- **Prompt template support** with placeholder substitution
- **Image placeholder positioning** for precise multimodal prompt construction
- **Fallback mechanisms** for robust error handling
- **Metering integration** for usage tracking
- **Direct Document model integration**
- **Automatic large-list batching** for long tables (see *Large-list batching* below)

## Usage Example

```python
from idp_common.assessment.service import AssessmentService
from idp_common.models import Document

# Initialize assessment service with configuration
assessment_service = AssessmentService(
    region="us-east-1",
    config=config_dict
)

# Process a single section
document = assessment_service.process_document_section(document, section_id="1")

# Or assess entire document
document = assessment_service.assess_document(document)

# Access assessment results in the extraction results
section = document.sections[0]
extraction_data = s3.get_json_content(section.extraction_result_uri)
assessment_info = extraction_data.get("explainability_info", {})

# Example assessment output:
# {
#   "vendor_name": {
#     "confidence": 0.95,
#     "confidence_reason": "Vendor name clearly visible in header with high OCR confidence"
#   },
#   "total_amount": {
#     "confidence": 0.87,
#     "confidence_reason": "Amount visible but OCR confidence slightly lower due to formatting"
#   }
# }
```

## Configuration

The assessment service uses configuration-driven prompts and model parameters,
under `extraction.confidence` in v0.6:

```yaml
extraction:
  confidence:
    enabled: true                       # Enable/disable confidence processing
    mode: separate                      # off | separate (default) | integrated
    model: "us.amazon.nova-pro-v1:0"
    temperature: 0
    top_k: 5
    top_p: 0.1
    reasoning_effort: low               # only if a reasoning-capable model is selected
    list_batch_size: 25                 # CEILING on rows per batch; the size used is
                                        # derived from the confidence model's output
                                        # cap, row width and geometry mode
    # NOTE: no max_tokens knob — each confidence call requests an OUTPUT BUDGET:
    # what a correct answer over its fields needs (one leaf per scalar and per list
    # cell, ~40 tokens each, x3 with LLM bounding boxes, plus 1,500 overhead),
    # floored at 2,000 and capped at the model's maximum from
    # config_library/model_config_limits.yaml (`bedrock.sizing.confidence_output_budget`).
    # A response that overruns it is handled by the truncation-aware splitting below.
    system_prompt: "You are an expert document analyst..."
    task_prompt: |
      Assess the confidence of extraction results for this {DOCUMENT_CLASS} document.

      Text Confidence Data:
      {OCR_TEXT_CONFIDENCE}

      Extraction Results:
      {EXTRACTION_RESULTS}

      Attributes Definition:
      {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}

      Document Images:
      {DOCUMENT_IMAGE}

      Respond with confidence assessments in JSON format.
```

### `enabled` Configuration Property

The assessment service supports runtime enable/disable control via the `enabled` property:

- **`enabled: true`** (default): Assessment processing proceeds normally
- **`enabled: false`**: Assessment is skipped entirely with minimal overhead

**Cost Optimization**: When `enabled: false`, no LLM API calls are made, resulting in zero assessment costs.

**Example - Disabling Assessment:**
```yaml
extraction:
  confidence:
    enabled: false  # Disables all confidence processing (equivalent to mode: off)
    # Other properties can remain but will be ignored
    model: us.amazon.nova-lite-v1:0
    temperature: 0.0
```

**Behavior When Disabled:**
- Service immediately returns with logging: "Assessment is disabled via configuration"
- No LLM API calls or S3 operations are performed
- Document processing continues to completion
- Minimal performance impact (early return)

## Confidence by a decision model (`assessment/decision_model_confidence.py`)

With `extraction.confidence.method: decision_model`, `assess_results` does not call
Bedrock. `DecisionModelConfidenceScorer` walks the extracted values along the class
schema and asks one `noul` question per leaf. Each page of the section (up to
`decision_model.max_pages`) is one request carrying every question, split into
chunks of `max_questions_per_request`.

- **A value** is asked `decision_model.instructions`, with the field's path, schema
  description and value substituted. Its confidence is its highest P(yes) over the
  pages.
- **An empty value** (absent by `presence.has_extracted_value`: null, blank, or an
  empty container) is asked `decision_model.empty_value_instructions`, whether the
  page shows a value for the field. Its confidence is 1 − the highest P(yes) over the pages, so a
  value the extraction missed scores low. Its reason says no value was extracted
  and names the page most likely to show one. Like any absent value it raises no
  confidence alert
  ([below](#absent-values-raise-no-alert-missing-required-fields-are-counted)); the
  score is in `explainability_info`, and a required field is still listed in
  `missing_required_fields`.

`decision_model.input` sets what each request reads, and every mode is per page:

| `input` | State of one request |
|---|---|
| `images` | the page image |
| `text` | that page's OCR text; a page with no text is skipped |
| `both` | the page image with that page's OCR text |

Pages keep their position in the section, so a page with no image or no text does
not renumber the pages after it. The page texts come from `assess_results(...,
page_texts=...)`, which `process_document_section` and the agentic in-shard path
pass beside the joined `document_text`. Without `page_texts`, `text` reads the
joined text as one text and `both` is refused, because it cannot pair an image with
its own text.

**A page's text is cut to fit `decision_model.max_input_tokens`** (#2032), which
counts the page's text, its image and the longest question together (default 3584:
the 4,096-token window less 512 for the model's own prompt). The text is cut from
the end by `decision_model.fit_text`, at a line break when one is in the last tenth
of the text that fits and mid-line otherwise (#2111), and each
cut is logged at info with the page and the characters dropped. **Text beyond
the limit is cut and never read by the decision model**, so a value that appears
only in the cut part is not seen: it scores low, and an empty field is not checked
against that part. The counts are estimates: the package has no tokenizer, so
`decision_model.estimate_tokens` weights each character by class (a digit,
punctuation mark or non-ASCII character is a token; see the
[decision_model README](../decision_model/README.md#fitting-the-window-max_input_tokens)),
which keeps a dense table or a page of serial numbers inside the window. A request with no text is sent
unchanged. A page whose text would be cut to nothing or to under half of its budget,
because the question and image already fill most of the limit, is not sent:
`fit_text` raises `DecisionModelRefused`, so the section degrades like any refusal
instead of an empty field scoring about 1.0 from no evidence. A question (with the
image, in `images` or `both`) that is over the limit on its own is refused the same
way by `decision_model.require_room`, before any request is built, in every `input`
mode.

The result has the LLM path's parsed shape and goes through the same
`_finalize_assessment`, so thresholds, alerts and explainability are unchanged;
each leaf adds `confidence_source: decision_model`. The batcher still slices large
lists, and a decider call reports `truncated=False` and `parsing_succeeded=True`, so
no truncation retry or escalation to an LLM runs.

Errors propagate. A refused request is logged at warning with its page, and the
`DecisionModelRefused` raised names every refused page; `process_document_section`
logs a warning naming the section. The Assessment Lambda then degrades the section
(see [below](#what-to-alarm-on-when-a-section-ends-up-with-no-confidence-at-all)).
See [`idp_common/decision_model`](../decision_model/README.md) for the client and
its failure contract.

## Large-list batching (`assessment/batching.py`)

A single confidence inference over a large list field (e.g. a 120-row transaction
table) is unreliable: the model under-enumerates or omits the list, leaving most
rows unassessed. The standalone Assessment step handles this itself — it does **not**
depend on granular assessment for large lists.

`process_document_section` runs the assessment through the shared
`idp_common.assessment.batching.assess_results_batched`, which:

1. Finds the single largest list field whose length exceeds the effective batch
   size (derived from the confidence model's output cap, the row's width in
   confidence leaves, the geometry mode and the fields every batch repeats; never larger than the `extraction.confidence.list_batch_size`
   ceiling, default 25; and never larger than a **per-family loop ceiling** where one
   was measured — 12 rows for Amazon Nova Lite/Micro, see
   `bedrock.sizing._MODEL_LIST_BATCH_CEILINGS`).
2. Slices that list into `list_batch_size` chunks and assesses each chunk
   **sequentially**, passing the SAME scalars/context every time so scalar
   assessments and the document context are preserved (scalars come from the first
   batch). Sequential, not a thread pool, is intentional: the historical granular
   path's 20-way fan-out caused a Bedrock prompt-cacheWrite storm — batching
   sequentially avoids it and is why retiring granular is a net cost win.
3. Concatenates the per-row assessments in order and calls
   `reconcile_assessment_to_data` to force the assessment to index-align with the
   extracted data — truncating over-long lists, padding short/omitted ones with
   per-sub-field placeholders (so every un-assessed row is still groundable), and
   fanning any per-row scalar confidence out to per-column leaves.
4. Runs a **bounded missing-row retry**: any rows the model dropped within a
   batch are re-scored in a follow-up pass (missing rows only), so large-list
   coverage reaches 100% without re-scoring rows that already have confidence.

Both `assess_results_batched` and `reconcile_assessment_to_data` are shared with
the agentic in-shard assessment path (`ExtractionService`), so there is exactly one
implementation of large-list assessment. When no list exceeds the batch size the
helper makes a single (still reconciled) call — identical to the previous behavior.

### Truncation-aware adaptive batch splitting

> **Why the Nova Lite ceiling is 12, not a token count.** Live and in 4/4 offline
> replays of the same inputs, Nova Lite at temperature 0 asked to score a 25-row,
> 3-column batch emitted the same `{"Date": {"confidence": 1.0}, ...}` object 189
> times until it hit its 10,000-token cap — ~60 s and 10,000 output tokens per
> document before the splitter recovered the rows at 12. The token math allows 41
> rows for that shape; 13 rows looped 1/5, 8 rows 0/8. Greedy decoding on a long
> run of near-identical objects is the trigger, not input size (it still looped with
> no images, with no OCR text, and 2/3 with no text-confidence block). Two guards now apply: the
> family ceiling above, and — on those two models only — a per-call output budget
> (a loop is now cut off at the budget, ~2,000–4,600 tokens, instead of the cap, and
> recovered the same way). Other confidence models keep requesting their maximum.

A configured `list_batch_size` is a *row* count, but the model's real limit is
its **max output tokens**. When per-row output is large — most notably with
`extraction.geometry.mode: llm`, which asks the model to emit a bounding box for
every cell — even a modest batch can exceed a small-cap model's ceiling (e.g.
Amazon Nova Lite caps at 10,000 output tokens). A truncated response
(`stopReason == "max_tokens"`) is unparseable JSON, and previously the service
silently fell back to a default `0.5` for every field / null-confidence
placeholders for every row — with no signal that anything went wrong.

The core now detects truncation (`AssessmentCoreResult.truncated`) and the
batcher recovers automatically: any slice the model truncates is **recursively
halved and re-assessed** until it parses or bottoms out at a single row —
instead of accepting the placeholder. The recursive splitter
(`_assess_slice_adaptive`) runs in the initial batch loop and in **every**
missing-row retry, so it protects all four confidence code paths uniformly:
the standalone Assessment step (`separate`), the agentic single-agent and
sharded in-shard passes, and the simple/agentic `integrated` path's inline-row
retry (`ExtractionService._retry_missing_integrated_rows`). Simple `separate`
extraction — the granular-assessment replacement — goes through the standalone
step and is fully covered.

A truncated reply is also salvaged: `repair_truncated_json` (`idp_common.utils`)
first closes whatever is open at the end of the reply, and when that does not parse
it cuts the reply after its last complete element and closes the structures open
there, in nesting order. One pass over the reply records every place it can be cut
(before a comma, or after a closing bracket or brace), and a binary search finds the
latest cut that parses, so a reply of any length costs a few dozen parse attempts.
The salvage is what the call keeps when the slice is not halved again: a single
row, a slice the deadline stopped splitting, or a section that took the single-call
path. When the slice is halved, the halves' rows replace it.

The row the cut falls in keeps the fields that were complete before the cut. Its
other populated fields get a leaf with `confidence: None` and the reason
`CUT_ROW_REASON` (`_mark_the_cut_row_unscored` in `service.py`, #2958), added after
the alerts are built so an unscored field raises no alert. A null leaf is what
`_row_confidence_missing` in `batching.py` reads as unscored, so the missing-row
retry re-scores the whole row when the deadline allows; otherwise the row keeps the
scores it has and the coverage audit counts it as unscored. Only the last row of the
last list field in the reply is marked, because that is the only row a cut can leave
half written; nested values inside that row are left as they are. The salvaged reply
itself is not trimmed: dropping the cut row was tried, and a dropped row of a short
list, or a dropped lone field, is re-scored by no rung.

The bound on the repair matters because it is not a model call: the
`deadline_epoch` checks bound every dispatch, but nothing can interrupt a parse, and
a search over every shorter prefix kept a shard's Lambda function busy until its
900-second timeout on a Nova Lite reply cut off at its 10,000-token limit
([#2921](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2921)).
Simple extraction's truncated-reply recovery uses the same function.

The activity is surfaced for visibility (only when a run actually had to shrink):

- **`metadata.assessment_batch_split_stats`** on the section result — a dict with
  `truncated_calls`, `splits`, `halving_stopped_calls`, `min_batch_size_used`,
  `rows_recovered_by_retry`,
  `unrecoverable_rows`, `derived_batch_size`, `configured_batch_size`,
  `escalation_model`, `escalation_rounds`, and `rows_recovered_by_escalation`,
  plus `oversized_row_fields` / `oversized_row_model` /
  `oversized_row_output_cap` / `oversized_row_chars` / `oversized_row_class` when
  the give-up guard below fired.
- An **`⚠ Assessment Batch Splitting`** block in the agentic extraction
  **processing report**.

### Self-healing: token-aware sizing + model escalation

Adaptive splitting recovers a truncated batch by *shrinking* it against the
**same** model. When the model's output cap is the real bottleneck, shrinking
alone can bottom out at a single row and still recover nothing (the failure that
left 34/68 transaction rows with `confidence: null`). Two additions make advanced
mode complete correctly on the first try:

1. **Token-aware first-pass sizing** (`compute_token_aware_batch_size`). Before
   the first call the batch size is derived from four inputs: the confidence
   model's output cap (`bedrock.model_utils.get_model_max_output_tokens`), the
   **confidence-leaf count** of the list's widest row, whether `geometry.mode`
   is `llm`/`llm_grounded` (a per-cell bounding box roughly triples per-row
   output), and the estimated output of **everything else the call carries**.
   The estimator itself lives in `bedrock.sizing`
   (`confidence_rows_per_call`) so this module and `compute_sizing_plan` cannot
   drift apart. Recorded as `derived_batch_size`.

   A row's width is counted at every depth (`bedrock.sizing.confidence_leaf_count`,
   the same count `confidence_output_budget` uses): the model scores a nested group
   field by field and a nested list item by item, so a line item holding six scalars
   and a seven-field group is thirteen wide, not six. And every batch repeats the
   section's scalars, groups and every other list unsliced, so their output is
   reserved first: the rows must fit both in the safety fraction of the cap and in
   what the cap leaves after that fixed part and the per-call overhead. When the
   fixed part is small the fraction is the tighter bound and nothing changes; a
   section heavy in scalars, or carrying a second list, gets a smaller batch instead
   of one planned to overrun the cap.

   When the fixed part leaves no room for even one row (fixed part + one row + the
   per-call overhead exceeds the cap), the sizer returns
   `bedrock.sizing.CONFIDENCE_DOES_NOT_FIT` (0) instead of clamping to one row,
   whatever `list_batch_size` is, because a one-row batch still carries the whole
   fixed part. `assess_results_batched` then scores the section in separate scopes
   (`_assess_in_separate_scopes`): the fixed part packed in extraction order into
   groups that each fit (`bedrock.sizing.partition_confidence_fields`), then the
   sliced list on its own. Each scope goes back through `assess_results_batched`, so
   it keeps batching, the adaptive splitter and every recovery rung, and a group
   whose own list cannot carry the rest of the group is split again. Every
   top-level field is in exactly one scope, so each field and row is scored once;
   `split_stats["separate_scopes"]` counts the scopes. The wall-clock guard is
   checked before each scope, and a refused scope comes back as deadline
   placeholders. The integrated-mode row retry does the same thing more simply: it
   only keeps the target list's rows, so it sends that list on its own. Two cases
   are not split further: a single group or scalar field too large for a call by
   itself, which gets a call of its own and the ordinary truncation handling, and
   an escalation model with a smaller cap than the primary, whose batch keeps the
   one-row floor.

   The same split is made when a top-level list in the fixed part is longer than
   the batch the model's capacity would give it on its own (the operator's
   `list_batch_size` is not the measure) (`split_stats["separated_lists"]` names it).
   Sent unsliced with every batch, such a list is re-emitted by every call and
   escapes the per-call row limit: the reliability ceiling every model gets
   (`_ABS_MAX_LIST_BATCH`) and, on Amazon Nova Lite and Micro, the loop ceiling
   (`bedrock.sizing.model_list_batch_ceiling`), past which Nova Lite repeats rows
   to its output budget instead of ending the list. On a 51-page
   settlement with a 192-row and a 99-row list, every call, one-row slices
   included, ran to the budget (about 9,700 tokens and 65 seconds), so the splitter
   bisected every batch to single rows and reported an 83-character row as too
   large for the model. In its own scope the list is batched like any other. A
   list no longer than its own batch still rides every batch, because a call of
   its own would repeat the page images.

   `reconcile_assessment_to_data` also replaces a list-row column the model
   answered with a bare value (`"hour_ref": "TS09-20270211-HE22"`) instead of a
   confidence object with a null-confidence leaf whose reason says so. Nova Lite
   did that to a key column across whole 12-row batches while scoring the other
   columns, and the row then read as scored, so no recovery rung asked for it
   again. As a null leaf it is retried like any other unscored row.

   A column the answer leaves out of a row entirely gets the same treatment, with
   its own reason (`_UNASSESSED_OMITTED_COLUMN_REASON`). Which columns a row must
   score is decided before the answer is read: the row's populated scalar values
   (`_expected_row_columns`), limited to the columns the class schema declares for
   the list's items when it declares them (`_declared_row_columns`, `$ref`
   resolved). So an off-schema column the extraction produced does not keep a row
   unscored, a null or blank value needs no score, and a group or list column is
   still judged by its own leaves. Every reconcile of a pass (each batch, each
   recovery slice and the final assembly) receives the same `class_schema`, and so
   do the integrated path's reconcile and recovery slices in `ExtractionService`;
   without a schema
   every populated scalar column is expected. Measured on the same settlement:
   Claude Sonnet 5, as the escalation model, scored two of three columns on 24
   rows and left `hour_ref` out, and those rows read as scored. Because a row is
   now often only partly scored, a recovery answer is spliced in column by column
   (`_merge_scored_columns`): a retry that scores the missing column but echoes
   another keeps the first answer's score for that one instead of discarding the
   whole row.

   There is no correct fixed value. On a 10,000-token-cap model without a loop
   ceiling (Nova Pro) with bounding boxes the batch that fits is 41 rows for a
   1-column list, 13 for 3 columns and 5 for 8 (Nova Lite: 12, 12 and 5, because
   its measured loop ceiling binds first); on a 128K-output model the reliability cap of 50 bounds the derivation
   instead of the token math. `list_batch_size` is therefore a **ceiling** on the
   derived size (default 25), never a target — and an *explicit* ceiling is honoured
   in full, so a deliberate pin above 50 is not clamped.

   Two behaviours changed after v0.6.7, both in the safe direction. The column
   count is measured across a sample of rows rather than off `rows[0]`, because a
   first row missing a key made a wide list look narrow and inflated the batch.
   And an unknown model, or a row shape whose width cannot be measured, now sizes
   from a conservative fallback cap instead of returning the configured value —
   silently trusting a permissive configured value on a small-cap model is how a
   25-row batch reached Nova Lite in the first place.

2. **Model-escalation ladder** (`extraction.confidence.escalation_*`). When rows
   are *still* unscored after token-aware shrink + same-model retries, the
   still-missing rows (only those) are re-assessed on a **stronger confidence
   model** with a bigger output cap — the rung that actually fixes small-cap
   truncation. Cheapest-first and bounded by `max_escalation_rounds`; a round
   that recovers nothing stops early. Configure with:

   ```yaml
   extraction:
     confidence:
       escalation_enabled: true          # ON by default
       escalation_model: "us.anthropic.claude-sonnet-5:1m"
       max_escalation_rounds: 2
   ```

   Per-class override: `x-aws-idp-confidence-escalation-model` (mirrors
   `x-aws-idp-extraction-escalation-model`). `escalation_model: null` skips the
   model rung (ladder stays at shrink + retry). Escalation applies uniformly to
   the standalone `separate` step and the `integrated` in-shard/inline retry.

If rows remain unscored even after escalation, `unrecoverable_rows` is non-zero —
reduce per-row output, e.g. switch `extraction.geometry.mode` from `llm` to
`ocr_only` (the default), which derives boxes from OCR value-matching instead of
the model.

**Schema-mismatch guard.** Some "unscored" rows are not a truncation problem at
all: if extraction returns a **list** for an attribute the class schema does *not*
declare as `type: array` (an off-schema/hallucinated field, or one typed as a
scalar), the confidence enhancer collapses it to a single default `{"confidence":
0.5}` leaf, and reconciliation pads the data rows with null placeholders that no
model can fill — escalating them just burns a slow large-model call to re-collapse
the same list. When a `class_schema` is threaded into `assess_results_batched`
(both the standalone and in-shard paths pass it), the ladder detects this via
`_schema_field_mismatch_reason`, **skips both retry and escalation** for the
offending field, records it in `split_stats["schema_mismatch_fields"]`, and emits
an `assessment_schema_mismatch` **error** naming the field and the real fix:
correct the class schema or the extraction prompt so the attribute is defined (as
an array where it should be). A validly array-typed field is never blocked.

The property is dereferenced (`config/schema_utils.deref_schema`) before its
`type` is read, since a property declared as `{"$ref": "#/$defs/Foo"}` carries
none — so a `$defs` group is reported as `declared as 'object'` rather than
mislabelled `'scalar'` (a type the schema contains nowhere).

An **array** declared as a bare `$ref` (hand-authored configs can do this; the
UI's schema editor only emits objects into `$defs`) used to be a genuine
dead-end for the same reason one level down: `_assess_core` also read `type` off
the raw property, treated the attribute as a scalar, and collapsed the model's
per-row list into one default leaf. That read is dereferenced too, so such a
field is now row-scored normally — and only because of that is it correct for
this guard to stop skipping it. Note the two reads are deliberately split: the
**type** is taken from the dereferenced subschema, while the property's own
`x-aws-idp-confidence-threshold` is still read from the raw property, because
honoring a threshold declared on the `$defs` definition instead of the property
is a change to threshold *inheritance* and belongs with `threshold_resolver`'s
rules.

**Oversized-row guard (give up instead of retrying, [#894](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/894)).**
Halving a truncated batch converges only while a *smaller* batch can fit. If the
model still returns `stopReason=max_tokens` with a **single row** in the call,
that one row's confidence output exceeds the model's cap and **no batch size can
work**. The ladder now stops there: it records the terminal condition in
`split_stats["oversized_row_fields"]` (with the model, its output cap, the
offending row's approximate serialized size and the class), **skips the same-model
retry rung entirely**, allows at most **one** escalation round (a bigger output
cap is the only remedy that can legitimately succeed), and emits
`assessment_row_too_large` (**error**).

Before this guard there was no terminal condition for that case: the ladder kept
re-running the impossible call through the retry rounds and the bisection tree, and
the section ended up reporting the generic `assessment_incomplete`. Measured on a
shape that batches (8 rows at batch 4) the guard halves the primary calls, 28 → 14;
32 rows go 112 → 56, and with escalation 42 → 28 total. On the single-outer-row shape
#894 reports, `len(rows) <= batch_size` means `assess_results_batched` takes its
`if not list_fields:` branch and calls the model directly, so
`_assess_slice_adaptive` is not reached on the first pass and the pre-rung skip
cannot fire; the condition is detected inside the first retry round instead. The call
count there is unchanged (2 before, 2 after) and the gain is purely diagnostic.

The observed trigger is a class marked `x-aws-idp-multi-instance: true`: the wrapper
makes the *instance list* the outer list field, so one "row" is a whole instance
(record) carrying its own long inner list (a 100-row `Transactions` table). The
sizer counts such a row by every leaf it emits, inner cells included, so it is sized
as the 201-leaf row it is rather than as a one-column one. That makes the first pass
batch it correctly; it cannot make a single instance whose own output exceeds the
cap fit, which is the case this guard reports.

**Halving breaker (one failed row stops halving for the whole pass).** The guard
above acts on the ladder after the first pass. Inside the first pass, every batch
used to run its own bisection, so when the cause was shared by every batch (a long
list sent with every batch, or rows of the same shape) each batch halved down to
single rows and failed there too. `assess_results_batched` now gives every batch of
its first pass one shared `threading.Event`, set by `_assess_slice_adaptive` when a
single row truncates. From then on a truncated batch of any size is called once and
not halved. Every leaf its reply returned is kept; only reconciliation's padding
for rows the reply did not reach is relabelled with
`_UNASSESSED_HALVING_STOPPED_REASON` (`_mark_halving_stopped`). The unscored rows go
to the ladder, which (the field now being in `oversized_row_fields`) skips the
same-model retry and escalates at most once, or leaves them unscored when no
escalation model is configured. `split_stats["halving_stopped_calls"]` counts the
truncated calls that were not halved (a batch already halving when the breaker
trips can contribute more than one) and the processing report names the count.
The trade-off is deliberate: where the cause is not shared (one unusually large row
among ordinary ones, with a batch size that is merely too large), rows that halving
would have scored on the confidence model go to the escalation model instead, and
stay unscored without one. The batch-1 re-chunk no
longer re-chunks the fan-out at `min_batch_size_used` once the breaker has tripped,
because that size is then the one row that failed. A sequential pass of N batches
therefore makes at most one bisection's worth of calls plus one call per other
batch; in the concurrent fan-out, a batch already halving when the breaker trips
stops at its next split. The
recovery rungs' own slices do not share the breaker. Measured in-process on the
51-page settlement shard with the separate scope above disabled, so the 99-row
list rode every batch again and every batch shared the cause: without the
breaker the pass made 251 calls (210 truncated, 2.15 million output tokens,
1,792 s), because batch 1 ended on a failed row and the fan-out was re-chunked
at one row; with it, 85 calls (35 truncated, 0.57 million output tokens,
552 s). Both scored all 731 expected leaves, since the truncation fell after the
sliced list's rows in each answer.

⚠️ **The 900s timeout reported on #894 is not explained by this loop.** The observed
failure was an Assessment Lambda hitting its 900s wall three times
(`Sandbox.Timedout` x3) after a 45s extraction, with the document stuck in
`ASSESSING`. This guard is not known to fix that, and it should not be cited as its
resolution: `_retry_missing_rows` already broke on no progress (both the retry and
escalation rungs), and the wall-clock deadline guard plus its threading from
`context.get_remaining_time_in_millis()` in the Assessment Lambda were already
present in the release where those timeouts were observed.

The one ladder path that the wall-clock guard did **not** cover — the most concrete
lead on that timeout — has since been closed (#958): the same-model retry **round**
loop had no round-level deadline check, only the escalation loop and further
bisection did, so a sequence of rounds that each recovered *something* while never
bisecting was bounded only by `max_retries`, at a real model call per round. All
three rungs now consult the deadline before starting work. Whether that was the
cause of the observed 900s timeouts is still **not established** — no reproduction
exists.

> This is an **extraction/schema** defect surfaced at assessment time — note that
> traditional (non-agentic) extraction has no schema-validation step, and even the
> agentic `validation` gate won't catch *extra* attributes unless the class schema
> sets `additionalProperties: false` (unknown properties pass JSON-Schema
> validation by default). So an off-schema attribute can reach assessment
> unflagged; this guard is where it becomes visible.

### Structured processing issues + completeness gate

The ladder's `split_stats` are translated into user-surfacing
`ProcessingIssue`s (`idp_common.models.ProcessingIssue`) by
`build_assessment_issues`, so a run that healed (or couldn't heal) is visible
without reading raw metadata. Severity ladder:

| Condition | code | severity |
|-----------|------|----------|
| List extracted for a non-array/off-schema attribute (retry+escalation skipped) | `assessment_schema_mismatch` | **error** |
| A single row still truncated the model — no batch size can fit it (#894) | `assessment_row_too_large` | **error** |
| Rows still unscored after the full ladder | `assessment_incomplete` | **error** |
| Wall-clock guard stopped recovery, but every row ended up scored anyway | `assessment_deadline_reached` | **warning** |
| Wall-clock guard stopped recovery with rows still unscored | `assessment_incomplete` (message names the time budget) | **error** |
| Healed, but needed shrinking/escalation | `assessment_recovered_with_retries` | **info** |
| OCR grounding stopped at the invocation's deadline (less `GROUNDING_RESERVE_SECONDS`, 60 s) before every value was located; those values have no box, and the stop changes no score (#2957) | `assessment_geometry_deadline_reached` (replaces the section's `assessment_geometry_incomplete` note) | **warning** |

`assessment_schema_mismatch` takes precedence over `assessment_incomplete`: when
both fire, the schema mismatch is the true root cause and is emitted alone.
`assessment_row_too_large` ranks next for the same reason — the generic "rows could
not be scored" message sends an operator to shrink `list_batch_size`, which is the
one remedy that provably cannot work when the batch was already a single row.

A **completeness gate** (`audit_explainability`) runs after the ladder on both
the standalone and in-shard paths: it confirms every extracted value has a real
(non-null), in-range confidence and — when `geometry.mode != "off"` — a bounding
box, emitting `assessment_confidence_out_of_range` / `assessment_geometry_incomplete`
for anything structurally wrong.

The geometry half asks a **different question of a list row than of a scalar
field**, and the asymmetry is deliberate:

| Shape | Reports when |
|---|---|
| List row | **any** scored row holding a populated value carries no box |
| Scalar / group field | **no populated field** in the section carries a box |

Both halves test the **leaf's own** value, so a scored but empty cell counts for
neither: an absent value has no place on the page for a box to sit, and a missing
box is the correct outcome rather than a finding. ⚠️ That narrows the list half as
well — a section whose only box-less scored leaves sit in empty cells reported
before and is silent now. Under `ocr_only`, neither half reports when no page carried
OCR geometry: that mode derives every box from value-matching, so a box-less leaf
means no match was attempted rather than that one failed. Both callers — the
assessment service and the extraction service — pass that fact through.

⚠️ The suppression is scoped to `ocr_only` because only there is the premise true.
Under `llm_grounded` the model emits the boxes and OCR only corrects them, so a
box-less leaf on a backend carrying no geometry is a genuine model omission — and
it still reports, with `root_cause` naming the model rather than the match.

The scalar side was counted in neither half before
([#1520](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1520)) —
the counter lived inside the `isinstance(data_val, list)` branch — so the rung
could not fire for a section whose fields are all scalars, which is most of them.
Measured over 571 real sections: **no** list leaf was scored-but-box-less, while
495 scalar ones were, across 222 sections. The rung was counting the case that does
not arise and was blind to the one that does.

⚠️ **The scalar threshold is "nothing was located", not "something is missing",
and loosening it is not the harmless improvement it looks like.** Reporting per
leaf fires on 40% of real sections, and the largest single contributor is
`Language` — values like "English" — followed by `LetterType`, `MemoType` and
`FormType`. Those values are the model's characterization of the document rather
than text on the page, so no box can exist for them and their absence is the
correct outcome rather than a defect. An `info` note that is usually about nothing
teaches an operator to ignore the surface. "No populated field in this section
carries a box" is a different statement and worth making: the highlight feature
produced nothing there at all, which a reviewer opening the section sees and cannot
otherwise explain. It fires on 2% of the same corpus, and the shape mirrors the
`scored_fields <= 0` condition one rung down so the two read alike.

### Omitted fields, as distinct from unscored rows

The recovery and reporting above are built around list **rows**, and a populated
**non-list** field the response omitted outright was invisible to all of it
([#1474](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1474)).
Three separate mechanisms each stopped short of it, which is why a section could
record confidence for 3 of its 6 populated fields and still report unqualified
success with a tick beside Confidence:

- `reconcile_assessment_to_data` padded list fields only, so the field got no
  placeholder — and since geometry grounding attaches a box per confidence leaf,
  no leaf meant no bounding box either.
- Both recovery call sites gate the ladder on there being a list field to retry
  rows *of* (`if all_list_fields:` in `assess_results_batched`; an early return
  whose own comment said "scalar-only classes always land here" in the integrated
  path), so this shape reached **no** rung at all.
- The gate's scalar branch range-checked the leaves it *found*, and an omitted
  field yields none. The coverage rung below it could not reach the section
  either: its denominator counts list rows and it is gated on that being
  non-zero, so a form with no list attribute has a zero denominator.

The cause measured was not truncation — the response was valid JSON carrying the
first three keys, and the same model on the same class answered about all ten
fields for the next section of the same packet. So `_retry_missing_scalars` is one
same-model rung asking about only the still-missing fields, bounded by
`max_retries` and stopping on a round that recovers nothing; it does **not**
escalate, because `escalation_rounds` is a bound shared with the row ladder and
the evidence is that the same model can answer. Whatever survives it is reported
as `assessment_fields_unscored` (**warning**; **error** when no populated field in
the section is scored) and counted in `split_stats` as `scalar_retry_calls`,
`fields_recovered_by_retry` and `unrecoverable_fields`.

Two design points worth not re-deciding by accident:

- **The findings stay out of `gaps`.** That dict is keyed field → row *index* and
  its lengths are the numerator `coverage_from_gaps` divides by a list-row
  denominator, so a scalar entry there makes `unscored_rows` exceed
  `expected_rows` and drives `scored_rows` negative. The coverage denominator is
  therefore **unchanged**, and `conf_coverage` still means what the benchmark
  grids measured; whether it should also count scalar leaves is a separate
  decision with a published-metric consequence.
- **Scalar padding belongs to the final assembly only.** `reconcile_assessment_to_data`
  takes `pad_missing_scalars`, and the intermediate reconciles reach it through
  `_reconcile_rows_only` with padding off. Those callers hand their non-big fields
  on as a slice's `scalars`, and the batched path takes the first slice whose
  `scalars` is non-empty — so padding per chunk would let a first chunk that
  omitted a scalar shadow a later chunk's real score with a null placeholder,
  losing data the pipeline already had.

It also reports **partial coverage**
([#901](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/901)
item 3). The gate already computed which rows carry no confidence, but every
caller discarded that, so a section could return a fraction of its rows scored and
still report unqualified success (one run scored 1,146 leaves where 5-page shards
scored 4,807 — ~24% coverage, no issue raised; the *reason* coverage fell rather
than failing was never established, and this issue makes no claim about it). When
unscored rows reach **5%** of the extracted list rows **or 10 unscored rows in
absolute terms**, whichever comes first, the gate emits
`assessment_coverage_incomplete` — **warning** up to 25% unscored, **error** at or
above 25% **and** at least **10 unscored rows**, and **error** at any list length
when *no* row was scored — carrying `expected_rows`, `scored_rows`,
`unscored_rows` and a per-field breakdown of both the unscored rows and the
expected ones.

Five deliberate choices in those thresholds:

- **5%, not 0%.** Reconciliation pads one assessment entry per extracted row, so a
  run whose model scored every row lands at 0%. Small residual shortfalls are also
  already named precisely by `assessment_incomplete`, so a 1-2 row gap on an 800-row
  table is that issue's business rather than a second document-level alarm. What the
  fraction means on a *short* list is arithmetic and worth stating outright: a single
  unscored row is a shortfall of `1/N`, so **one unscored row fires the warning for
  any section totalling 20 list rows or fewer**. Whether a healthy run ever produces
  that single unscored row is measured, not reasoned, and the answer is that it does
  not — see *Coverage: measured* below.
- **An absolute ceiling of 10 unscored rows on the warning rung.** The 5% above is a
  share, and the second half of its justification — "a 1-2 row gap is
  `assessment_incomplete`'s business" — is not: it names an absolute quantity, which a
  ratio then scales with the document. Expressed only as a fraction the rung passes 39
  unscored rows in silence at 800 rows and 159 at 3,200. So the shortfall is read both
  ways and whichever rung speaks first wins. The ceiling is the error rung's absolute
  floor read in the other direction rather than a second tuned number, and what it
  costs is measured — see *The shape of the warning fraction, and the ceiling under
  it* below.
- **An absolute floor of 10 unscored rows on the error rung.** A fraction alone makes
  short lists fire hardest: one unscored row in a four-row list is 25%, and an error
  renders the section red ("Incomplete") in the Sections panel. Short list attributes
  are ordinary (a two-entry `ENDORSEMENTS` array in `lending-package-sample`). Below
  the floor the shortfall is still reported, as a warning. The floor bounds this
  class for the error rung only; the warning rung still fires on a short list.
- **The floor does not apply when nothing was scored.** `scored_rows == 0` is not a
  short list with a gap in it — the section has no confidence surface anywhere, and
  the message the gate emits at that point says confidence-based review "does not
  apply to any of it". Over the committed grids, every run that crossed 25% with
  fewer than 10 unscored rows — the class the floor exists to hold at warning — had
  `scored_rows == 0`, and the partial case the floor was written for occurred zero
  times, so the floor as shipped only ever downgraded a total absence of coverage.
  Zero scored rows is therefore an error at any list length, and the floor keeps
  governing the partial shortfalls it was argued for. No constant was added: this is
  an exact boundary the gate already computes.
- **Suppressed when the ladder already reported an error.** `build_assessment_issues`
  and this gate run on the same section, and the ladder's error rungs describe the
  same unscored rows *with a cause attached*. Emitting both doubles
  `ProcessingIssueCount` with two counts that can legitimately disagree
  (`unrecoverable_rows` tracks only the largest list field; this gate counts every
  list field), and it would break `assessment_schema_mismatch`'s "emitted alone"
  contract by appending a coverage note under it. Callers pass the ladder's issues in
  as `audit_explainability(..., ladder_issues=...)`; a `warning`/`info` ladder issue
  does not suppress it. The absolute ceiling widens that last overlap, and it is
  accepted rather than overlooked: a shortfall of 10 rows or more on a long list now
  emits a coverage warning where the fraction alone was silent, so a section can
  carry both a `warning`-severity `assessment_incomplete` and a coverage warning
  about the same rows. The double-count argument above is about an **error** the
  ladder has already diagnosed; two warnings naming the same rows cost a reader
  nothing they cannot reconcile. How often the pair actually occurs is not answerable
  from the grids measured below — 6 runs cross the ceiling without crossing 5%, and
  `processing_issues` is null on every one of those grids, so whether any of the 6
  also carried a ladder warning is unrecorded.

Issues are attached to each `Section`
(`section.processing_issues`), rolled up to `Document.processing_issue_count`,
and rendered in the extraction processing report.

#### Coverage: measured

`confidence_coverage(assessment, extraction_results)` returns the figure —
`scored_rows` over `expected_rows`, plus the per-field breakdown — for one section.
It calls `audit_explainability` rather than re-deriving "is this row scored?", so a
measurement and the guard that ships are one computation; `audit_explainability`
puts the very same dict in the issue's `details`. Use it whenever you want the
number unconditionally, because the issue only carries it once one of the rungs has
fired, which is the reason nothing recorded coverage on healthy runs before it
existed.

`expected_rows == 0` (a section with no list attribute) means coverage is
**undefined**, not perfect: `scored_fraction` is `None` so an aggregate drops it. A
corpus mean that scored those as 1.0 would be reporting the share of list-free
documents. The gate declines to fire there for the same reason — there is nothing to
score, which is an extraction finding rather than a coverage one.

⚠️ **An undefined denominator means there was no list to walk, and that is not the
same as nothing having gone wrong.** The walk counts the rows of list-valued
attributes, so it reports no denominator precisely when the attribute holds no
list — which happens both on a document that legitimately has no rows and on one
where the model returned something else entirely in a field the schema declares as
an array. The coverage rung cannot tell those apart and is right to stay quiet in
both: the finding belongs to extraction, and
`extraction_list_field_not_a_list` is what reports it
([#1505](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1505)).

The worked case is worth knowing because the figure beside it misleads. Four
`coresynth__extraction-model-sonnet55` runs on `med_narrow.pdf` carry an undefined
denominator while `rows_extracted` reads **2 of 400** — which looks like rows the
walk could not see, and is not: `Transactions` came back as a prose refusal naming
`SEQ00000` and `SEQ00399`, and the benchmark scorer's identifier scan counted those
two quoted ids as rows. Zero rows were extracted, so `expected_rows == 0` is the
correct answer and the row count is the wrong one. ⚠️ **Do not read a non-zero
`rows_extracted` beside an undefined denominator as a coverage gap** — check what
the field actually holds first.
`benchmarks/tests/test_coverage_threshold_evidence.py::test_an_undefined_coverage_run_extracted_nothing`
carves those four out by grid **and** count, so a fifth instance or the same shape on
another model fails there, and
`test_row_identity_collapse.py::test_a_prose_refusal_inflates_the_row_count`
executes the scan to show where the 2 comes from.

The benchmark harness records it per document
(`benchmarks/harness/analyze.py::score_confidence_coverage` → `conf_rows_expected`,
`conf_rows_scored`, `conf_rows_unscored`, `conf_coverage`,
`conf_unscored_by_field`, `conf_rows_expected_by_field`), and `aggregate.cell_stats`
rolls up the **distribution** per cell — min, max, stdev and CV, not only the mean,
because a mean of 0.99 is equally consistent with every document at 0.99 and with
one document at 0.

##### The observed distribution

Computed over every committed `benchmarks/results/*/*/summary.json` row that
carries the metric — **10,240 coverage-bearing document-runs across 150 grids,
v0.6.8 → v0.6.12**, on Claude, Nova and GPT extraction and confidence models — and
re-derived on every test run by
`benchmarks/tests/test_coverage_threshold_evidence.py`, which classifies each
recorded `(expected, unscored)` pair by calling `audit_explainability` itself rather
than re-stating the rungs:

Shares are over the **10,033 runs where coverage is defined**; the other 207 record an
undefined denominator and are counted in neither column (see the warning above for what
that does and does not mean).

| Shortfall | Runs | Share |
|---|---|---|
| exactly 0 unscored rows — no issue | 9,769 | 97.37% |
| above 0 but below both warning rungs — no issue | 200 | 1.99% |
| the gate fires | 64 | 0.64% |
| …of those, at **warning** severity | 27 | 0.27% |
| ……reported by the 10-row ceiling alone, under 5% | 6 | 0.06% |
| …of those, at **error** severity | 37 | 0.37% |
| ……by the fraction **and** the 10-row floor | 9 | 0.09% |
| ……by having no scored row at all | 28 | 0.28% |

⚠️ **The residual the warning rung leaves is now bounded in rows, not proportional.**
Before the ceiling, the largest shortfall this rung said nothing about was **115
unscored rows of 3,200** (3.6%) on `scale_3200.pdf`, against 24 of 800 (3.0%) when it
was last measured — the share barely moved while the row count grew 4.8×, because the
document grew 4×, which is what a purely multiplicative rung does. With the 10-row
ceiling the largest silent shortfall over the committed grids through v0.6.14 is **8
unscored rows of 202** (4.0%), on three Nova Lite runs of the 17-page document whose
extraction had itself stopped at 202 of 800 rows (6 of 400 before the v0.6.14 grids), and
it cannot exceed 9 whatever the list's length
([#1495](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1495)).

The two error paths are disjoint on this corpus, and together they account for
every run at or above 25%. The median, p90 and p95 are all exactly 0; p99 is
0.0164 and the maximum is 1.0.
So the premise the rungs were argued from — a healthy run lands at 0% because
reconciliation pads one assessment entry per extracted row — holds as an observed
property, not only a code-path reading.

**On short lists, which is the regime #997 asked about, the warning rung has not
been observed firing on a partial gap at all.** 3,511 runs extracted
20 rows or fewer, the range where one unscored row crosses 5%. The number of those
showing a *partial* shortfall — some rows scored, at least one not — is **zero**.
The 28 that do fire there have `scored_rows == 0`: no confidence anywhere in the
section, each one `realkie`'s `LineItems` with the document's scalar block scored
and the list not. Those are the strongest true positives the gate can report, and
they are why `scored_rows == 0` is now an error rather than being held at warning by
the absolute floor.

Two artifact checks worth repeating before reading any of the above as data. The 21
total-shortfall runs each carry six confidence leaves and a mean confidence near
0.97, so the assessment *existed* and simply scored no list row — the figure is not
a missing-artifact artifact. And none of the out-of-range `mean_confidence` rows
identified in #1395 and #1411 is among the coverage outliers: six of them fall in
coverage-bearing grids and all six sit at exactly 0 shortfall.

##### What the denominator counts, and what it does not

`expected_rows` counts rows of **top-level list-valued attributes** of the section's
`inference_result`, and a row counts as scored exactly when
`_row_confidence_missing` says so — which requires **every** confidence leaf in the
row, including leaves inside a nested group or an inner list, to be non-`None`. That
is stricter than a per-cell ratio, not laxer: a column that is `None` on every row
makes every row unscored and reads as 0% coverage, where a cell-counting metric
would score the same section at `(cells − 1) / cells`. A list nested *inside* a
group attribute is not a top-level list and so contributes to neither the numerator
nor the denominator.

##### The shape of the warning fraction, and the ceiling under it

The 5% rung is multiplicative and one half of its justification is not: "a 1-2 row
gap on an 800-row table is `assessment_incomplete`'s business" names an **absolute**
quantity, which a ratio then scales with the list. A rung expressed only as a
fraction therefore leaves a silent band proportional to the section — 0 rows at
`N ≤ 20`, 19 at `N = 400`, 39 at `N = 800`, 159 at `N = 3,200`, 199 at
`N = 4,000` — and that band was observed growing exactly that way: the largest silent
shortfall in the committed grids was **24 unscored rows of 800** (3.0%) until a
3,200-row document was benchmarked, at which point it was **115 of 3,200** (3.6%).
The count grew 4.8× on a 4× larger document at a near-identical share, so 115 is the
same state of the world as 24 rather than a worse one
([#1495](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1495)).

The additive backstop the sentence relies on is real but narrower than it reads:
`split_stats["unrecoverable_rows"]` is computed for the **largest** list field only,
so a residual confined to a smaller list attribute reaches neither
`assessment_incomplete` nor — being divided by the section-wide total — the 5% rung.
`expected_rows_by_field` exists so a recorded run can be read for that case.

So the warning rung reads the shortfall in absolute rows as well, at a ceiling of
**10 unscored rows**, and the band is now bounded at 9 rows whatever the document's
size. The number is **derived, not tuned**:
`_COVERAGE_SHORTFALL_ERROR_MIN_UNSCORED_ROWS` already names "more unscored rows than
a reviewer can be assumed to spot-check by hand", which the error rung reads in one
direction (below it, a large proportion of a tiny list must not render a section red)
and the warning rung needs in the other (at or above it, that much unreviewable data
is worth saying whatever the list length). This is the move
[#1361](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1361)
made for the sibling check in `extraction/service.py`, where `_OCR_ROW_GAP_MIN` is
defined as `_OCR_ROW_ESTIMATE_MIN` for the same reason.

What the derived value costs is measured over the same artifacts, at 10,033 runs with
coverage defined once the v0.6.12 grids are included (PR #1487, where the 3,200-row
document lives). 206 runs sit in the silent band, distributed by unscored rows as 1
(62 runs), 2 (18), 3 (94), 4 (17), 5 (7), 6 (2), 12 (4), 24 (1), 115 (1) — **empty
between 7 and 11**, so the data cannot distinguish any ceiling in `[7, 12]` and the
derived 10 falls inside that band. The curve of what each candidate would newly
report:

| Ceiling | Newly reported runs | Share of defined runs | Warning-rung firing rate after | Largest silent shortfall after |
|---:|---:|---:|---:|---:|
| 3 | 126 | 1.2559% | 1.4652% | 2 |
| 5 | 15 | 0.1495% | 0.3588% | 4 |
| **10** (shipped) | **6** | **0.0598%** | **0.2691%** | **6** |
| 30 | 1 | 0.0100% | 0.2193% | 24 |
| none | 0 | 0 | 0.2093% | 115 |

The mass is at 1–4 unscored rows, which is the band the fraction deliberately leaves
to `assessment_incomplete`, so a ceiling of 5 would buy a 4-row band at 2.5× the new
firing and one of 3 a 2-row band at 21× it, where 10 closes the part that grows with
the document for 6 runs. 30 — the sibling check's own constant, `_OCR_ROW_GAP_MIN`,
which leaves it a silent band of 29 rows — would leave the 24-of-800 shortfall
silent; that one absorbs an additive OCR imprecision (a column heading reprinted per
page) and this one absorbs nothing comparable, because reconciliation pads one
assessment entry per extracted row and healthy runs land at exactly 0.

Severity at the ceiling is always `warning`, structurally: a run crossing the ceiling
without crossing 5% is below the 25% error fraction by arithmetic, and
`scored_rows == 0` implies a shortfall of 1.0, so neither error path is reachable
from the ceiling alone. `extraction.row_shortfall_action` does not govern this code
either, so no deployment can turn it into a failure.

One limit on every firing share above. `processing_issues` postdates every grid
measured here (null on all rows), so the recorded shortfall is the symptom without
the product's verdict beside it, and the shares are an **upper bound** on how often
the gate actually spoke — `_ladder_reported_error` suppresses it whenever the ladder
got there first. The `processing_issues`/`processing_issue_codes` columns added in
#1378 answer this directly on the next grid, at no extra cost.

##### The other limits on the figures above

- **A document-level ratio can dilute a per-section one.** The harness sums over a
  document's sections; the gate runs per section. 9,992 of the 10,033 runs are
  single-section (or record no section count), where the two coincide, and a 0
  aggregate implies 0 in every section — so the 97.37% figure is exact rather than
  averaged. For the 264 nonzero runs the recorded ratio is a *lower* bound on the
  worst section's.
- **No multi-record corpus has been run.** The measured row shapes are flat (three
  or eight scalar cells from
  `benchmarks/corpus/generators/bank_statement.py::_row`, plus `realkie`'s
  `LineItems`). The nested-row shape that the any-leaf-`None` rule is hardest on —
  and that a multi-instance section (#715) makes universal — is covered by
  `test_a_healthy_nested_row_is_scored_not_unscored` rather than by a corpus. That
  unit test is what retired the sharpest form of the original concern:
  `_row_confidence_missing` recurses, so the known-awkward pay-statement shape
  scores clean, and the 100%-unscored figure quoted for it belongs to the one-level
  implementation that rule replaced.
- **Pre-v0.6.8 grids carry no row denominator**, which is why the corpus starts
  there: `conf_rows_expected` was added with the instrument, and the earlier
  artifacts retain only `n_conf_leaves`.

### Lambda wall-clock budget & resume safety

The primary confidence pass and the escalation ladder behind it both spend model
calls inside the 900s Extraction/Assessment Lambdas. To avoid a hard timeout, both
handlers thread the Lambda's `context.get_remaining_time_in_millis()` down as an
absolute `deadline_epoch`. Every path that can spend a model call consults it
against the remaining time minus a 90s safety reserve, pricing one call at
`_ESTIMATED_MODEL_CALL_SECONDS` (60s):

| Where | Granularity | Price of one call | Added |
|---|---|---|---|
| Every batch of the primary pass's sequential loop (`assess_results_batched`) | per batch | `max(slowest dispatch so far, 60s)` | #1488, #2568 |
| The cache-warming batch that precedes a concurrent fan-out | per pass | flat 60s | #1488 |
| Each wave of the concurrent fan-out (up to `max_concurrent_batches` batches) | **per wave** | `max(slowest dispatch so far, 60s)` | #1488, #2568 |
| Further bisection of a truncated slice (`_assess_slice_adaptive`) | per split | `max(measured, 60s)` | 1.5 |
| Every recovery call, retry **and** escalation (`_splice_missing_rows`) | **per chunk** | `max(measured, 60s)` | #958 |
| Before an escalation *round* (`_retry_missing_rows` rung 2) | per round | flat 60s | 1.5 |

**The primary pass prices a dispatch at the slowest one it has measured (#2568).**
A flat price corrects itself for every decision except the last: a wave cleared with
150 s left that takes longer than 60 s eats the reserve the rest of the section's
work needs, and a wave is as slow as its slowest call. So the sequential batches and
the fan-out's waves are priced at the slowest dispatch this pass has already made
(the warm batch counts), never below 60 s. Only the first dispatch is unmeasured.

**The dispatch guard bounds when a call starts, not when it ends.** A confidence
call may block for up to its 300 s read timeout. The Assessment Lambda therefore
gives the pass the function's deadline less 45 s (`_HARD_STOP_RESERVE_SECONDS`),
runs it on a worker thread, and stops waiting for it at that same moment. A pass
that stops on its own guard finishes before then and keeps its partial scores. A
pass still running then is abandoned: its scores, partial or not, are discarded,
the section is degraded (`AssessmentTimedOut`, see the table below), and the
`abandon_event` passed to `process_document_section` stops the abandoned pass
rewriting the extraction result if it finishes later. Past that deadline the
dispatch guard and the Bedrock retry gate refuse, so in that invocation the
abandoned pass begins no new dispatch and no retry; it can still finish calls
already in flight, and start a decision-model request already queued in that
path's pool. Partial scores are kept only when this guard stops the pass itself;
they are discarded when the hard stop or a Lambda timeout ends it.

Three limits of the hard stop. **Metering:** a pass merges its model usage into
the document only when it completes, so a section degraded this way, or by
`RecordAssessmentTimeoutStep`, does not report the confidence-model usage it
incurred. **A late write:** the abandon check and the extraction-result write are
two steps, so a hard stop landing between them lets the pass's scores and the
degrade note both be written, in either order; the section record in DynamoDB
carries the degrade either way. **After the invocation:** a pass thread blocked on
a call resumes when the container next thaws, and the worker threads it started
then read the next invocation's deadline, so a call failing there can be retried
against that budget; its output is still never written.

**60s is a floor, not a ceiling.** Which rows have more than the floor to work
with is a property of where the check sits.
The two `max(measured, 60s)` rows have a just-completed
call of their own to measure — the call that truncated, and the previous recovery
chunk — and they floor it because the next call is the one that matters and these
guards exist for the slow shapes. The four flat rows have no measurement in hand:
the primary pass's first batch has made no call yet, and the fan-out's waves and
the escalation round are priced before they start. On those paths under-pricing a
slow model is self-correcting rather than unbounded, because each one re-reads the
clock before its next dispatch, so a model that ran long is charged in full on the
next decision.

When a check fails the pass or the ladder stops, keeps everything already scored or
recovered, and sets `deadline_reached` — converting a would-be timeout into a soft,
flagged, complete document. On the primary pass the batches it does not run are
always a **trailing suffix**, because rows accumulate positionally and dropping a
middle batch would slide later rows' confidence and bounding boxes onto earlier
rows.

The granularity column is the honest unit: the check bounds a **dispatch unit**,
not a call. Every path reaches the model through `_assess_slice_adaptive`, whose
first call is unconditional once the unit has been cleared, and a truncating model
bisects from there — each further split is checked, but a cleared split makes two
calls. So a chunk the model keeps truncating can finish roughly (bisection depth ×
one call) past the point it was cleared for. That residual is deliberate; pricing a
prospective bisection tree would reintroduce the count cap described next.

**Why none of these checks prices more than one call at a time.** A check that
covers a whole round, or a whole fan-out, has to price it before making any of its
calls, and the only safe price is a worst case — chunks × 60s. That is not a bound
on time, it is a cap on chunk COUNT: with 800s remaining it refuses any round past
11 chunks however fast the model actually is, which for a 200-row list at a
token-aware batch size of 4 discarded recovery that measurably took under a second
and turned a clean section into an error-severity `assessment_incomplete`. Pricing
one call at a time bounds the wall clock exactly and keeps every row the budget did
cover. The concurrent fan-out is held to the same rule, which is why it dispatches
in waves and re-reads the clock before each: a wave runs concurrently so it costs
about one call, and calls that return faster than the estimate leave the budget
intact, so the next wave is allowed on the evidence instead of refused on the
guess. The price of the wave boundary is the straggler — a wave is only as fast as
its slowest call, where one continuous `pool.map` refills a free worker the moment
it frees up — which buys the observation point that makes the budget
self-correcting. That price is paid only where there is a budget to observe: a
caller with no `deadline_epoch` (a local run, a notebook) keeps the single
continuous map, because for it the guard is inert and there is nothing to re-read.
The rule also treats the rungs alike: before #958 the cheap
same-model rung could be refused while the slower, dearer escalation rung
proceeded, because the two sized their chunks differently.

**What an operator sees.** With rows still unscored the section reports
`assessment_incomplete` (**error**) whose message names the time budget and its
remedy — more Lambda time, or less work per section. It does **not** report
`assessment_deadline_reached`: that rung sits below `assessment_incomplete` in the
severity ladder and the guard only fires while rows are missing, so the warning is
reachable only when a later rung went on to score every row anyway.

Per row, the text an operator reads beside the empty confidence in the UI names
the same cause: a row whose batch was never dispatched carries
`_UNASSESSED_DEADLINE_REASON` ("the Lambda invocation time budget was reached
before this row's confidence batch was dispatched"), where a row the model was
asked about and answered short carries `_UNASSESSED_SHORT_RESPONSE_REASON`
("assessment returned fewer items than were extracted"). The boundary is exact
rather than inferred — everything past the last dispatched chunk is the
never-dispatched suffix — and the distinction matters because the two have
different remedies: the first is the time budget, the second is the model's
output budget.

`batch_count` in `metadata.assessment_batch_split_stats` counts the batches that
were **dispatched**, not the batches that were planned, which is how it stays
consistent with `deadline_reached`; the processing report renders it as
"Confidence list batches: N" and the UI as "ran in N batch(es)". `0` is the
honest value for a pass whose cache-warming batch was already refused. Note that
`assessment_parsing_succeeded` is about whether the model's JSON could be *read*
and is `True` on such a pass — it is not evidence that any call was made.

As defense in depth, the Step Functions `ExtractionStep`/`ShardExtractionStep`
retry sets include `States.Timeout` / `Lambda.Unknown`, so a genuine timeout is
retried once and resumes via the per-shard S3 persistence. `AssessmentStep` does
**not** retry a timeout, because the pass persists nothing until it completes and a
retry would repeat it; it catches the timeout codes instead and routes to
`RecordAssessmentTimeoutStep`, which degrades the section — or, when the killed
invocation had already written `explainability_info`, takes the ordinary "skip if
already assessed" short-circuit (#2568).

### What to alarm on when a section ends up with no confidence at all

The rungs above degrade *within* a successful pass. A section can also come out
of this module with **no confidence scores whatsoever**, and there are two ways
that happens. Both live in `assessment/degradation.py`, and both leave the same
trace, by construction rather than by convention:

| Cause | Entry point | Issue code |
|---|---|---|
| The pass ran and failed **deterministically** — the confidence model rejecting the input outright, most often `ValidationException: Input is too long for requested model.` (#901), or Amazon Bedrock's content filter withholding its reply, in which case the issue's remedy names the block rather than the input size, or the request-size guard refusing the confidence request's page images (`RequestImagePayloadTooLarge`, found on the cause chain), in which case the remedy names smaller `extraction.confidence.image` dimensions and says a larger context window does not help (#2601) | `degrade_section_to_no_confidence`, called from the Assessment Lambda's non-transient branch | `assessment_failed_confidence_unavailable` |
| The pass **did not finish in time** (#2568): the Assessment Lambda stopped waiting for it `_HARD_STOP_RESERVE_SECONDS` (45 s) before its timeout, or the Lambda was killed on its timeout and the state machine's `RecordAssessmentTimeoutStep` re-invoked it with `assessment_timed_out`. Any partial scores are discarded; the error is `AssessmentTimedOut` and the remedy names the time limit | `degrade_section_to_no_confidence` with an `AssessmentTimedOut` | `assessment_failed_confidence_unavailable` |
| The pass **never ran**: the section had no `extraction_result_uri`, no `page_ids`, an extraction result whose `inference_result` was empty, or none of its pages present in the document (#1006) | `skip_section_no_confidence`, called from `process_document_section`'s early returns | `assessment_skipped_confidence_unavailable` |

Neither fails the document. For the first that is #901's deliberate trade — the
extraction already succeeded and was already paid for, so losing the advisory
half must not discard it. For the second there is nothing to fail *over*: the
confidence model was never called.

After a degrade the Assessment Lambda also calls `record_no_confidence_in_result`,
because the section's Processing Report reads the extraction `result.json`, which
extraction wrote before the pass and which still shows a Confidence stage as if it
had run. That call writes the issue into `metadata.processing_issues` and the text
report (through `merge_assessment_issues_into_result`, as a successful pass writes
its own issues), and marks the processing flow's Confidence stage `warning` with
*no confidence scores*. It is best effort: if the write fails, the issue is on the
section record only. When the confidence method is `decision_model`, the issue's
message gives the decision-model remedy rather than the LLM one.

That has an observability consequence worth knowing when reading this module's
behaviour operationally. Because such a document **completes**, a systemic
confidence gap moves none of the failure alarms — no failed executions, no
DLQ messages — and `ProcessingIssueCount` is a DynamoDB attribute rather than a
metric, so nothing aggregates it. Both paths therefore publish
`AssessmentConfidenceUnavailable` (value 1 per section) into the parent stack's
metric namespace, and the parent template alarms on ten or more in fifteen
minutes — deliberately on volume, because one such section is an expected outcome
and a steady stream is not (issue #996). **The metric does not distinguish the two
causes**, because the alarm's question is whether sections are coming back without
confidence; the issue `code` and `root_cause` on the section are what separate
them for whoever opens the document.

Two details that are load-bearing rather than tidy. The metric put is wrapped in
its own `try`: these paths exist to avoid failing a document whose extraction
succeeded, so a lost telemetry point is the cheaper failure. And appending to
`document.errors` is **not** a substitute for the issue —
`processresults_function` reads a section document's `errors` only inside its
`Status.FAILED` branch, so on a completing document nothing reads it, which is
exactly how the skip paths stayed silent before #1006.

Three returns from `process_document_section` deliberately record nothing, and
getting that set right is what keeps the alarm's volume threshold meaningful:

- a section whose class is **excluded** — extraction never ran, so no confidence
  is missing;
- a section whose extraction result is flagged `skipped_due_to_empty_attributes`
  *and* whose `metadata.empty_schema_reason` is one of the two deliberate causes
  below. `ExtractionService` skips the model for an empty effective schema
  (`_handle_empty_schema`) and still sets `extraction_result_uri`, so the stub
  arrives here with an empty `inference_result` and is indistinguishable from a
  real gap without the flag;
- a configuration with `extraction.confidence.enabled: false`.

That second bullet covers three situations, which extraction distinguishes at the
producer (`idp_common.empty_schema`) because only one of them is a fault:

| `empty_schema_reason` | What it is | Reported here? |
|---|---|---|
| `class_has_no_attributes` | The class is in configuration and declares no attributes — an authoring choice. Nothing was expected from the section | No |
| `class_unclassified` | Classification determined no class, so the label is the `unclassified` sentinel: a blank page, a page whose classification failed, or a deployment with no document types configured. Routine — one cover sheet in an otherwise normal document lands here, and a dozen such documents in fifteen minutes would clear the default alarm threshold on their own | No. The **classification** stage records it, with the severity only it can judge, and a `root_cause` written from here would send the operator to an Extraction step where nothing is wrong |
| `class_not_configured` | The section carries a **named** class the configuration in force does not contain: renamed or deleted while documents were in flight, or an old document reprocessed under a newer configuration | **Yes**, with a `root_cause` naming the configuration rather than the confidence model. Extraction records the extraction-stage half (`extraction_class_not_configured`) at the same time. Bounded by operator configuration changes rather than by document content, so it cannot reach the threshold on throughput |

A stub written before `empty_schema_reason` existed carries no reason at all and
is read as `class_has_no_attributes`, so stored results keep reading back exactly
as they did — and reassessing a backlog of old documents cannot manufacture a
fleet of new alarm points.

An empty `inference_result` **without** the flag is still reported: the class had
a schema, the model returned nothing, and those values now have no confidence.

A `section_id` that is not in the document, or a document with no sections,
**raises** instead: there is no section on which to record anything, so a quiet
return would leave the caller with no signal at all.

**Pages the document does not contain.** The page loop skips a `page_id` absent
from `document.pages`. When *every* page of the section is absent there is no page
text and no page image, and the confidence pass used to run anyway and return a
score per field derived from nothing — a fabricated number, indistinguishable in
the UI, in HITL routing and in the reporting lake from one the model read off the
page. The pass is now skipped for that case, through
`skip_section_no_confidence` like the others. When only *some* pages are absent it
still runs — partial evidence is not no evidence — and records a warning-severity
`assessment_pages_missing` issue naming the absent pages. That one publishes **no**
metric: the section does have confidence scores, so the metric's question is
answered no.

See [Monitoring](../../../../docs/monitoring.md#confidence-assessment-degraded).

## Prompt Template Placeholders

The assessment service supports the following placeholders in prompt templates:

### Standard Placeholders
- `{DOCUMENT_TEXT}` - Parsed document text (markdown format)
- `{DOCUMENT_CLASS}` - Document classification (e.g., "invoice", "contract")
- `{ATTRIBUTE_NAMES_AND_DESCRIPTIONS}` - Formatted list of attributes to extract,
  including nested group members and list-item columns. Subschemas declared as a
  local `$ref` into the class's `$defs` (what the UI's schema editor emits) are
  dereferenced first, so `$ref`-based groups/lists render their real descriptions.
- `{EXTRACTION_RESULTS}` - JSON of extraction results to assess

### OCR Confidence Data
- `{OCR_TEXT_CONFIDENCE}` - **NEW** - Optimized text confidence data, smaller than the full OCR results

### Image Positioning
- `{DOCUMENT_IMAGE}` - Placeholder for precise image positioning in multimodal prompts.
  Presence of this placeholder is the **only** switch for image attachment: the
  section's page images are attached when it is present and omitted when it is not,
  independent of `extraction.geometry.mode`. Visually-evidenced fields (signature /
  checkbox / stamp booleans, handwriting) can only be judged from the image, so the
  page images are sent even when the model is not asked for bounding boxes. Drop the
  placeholder from the prompt for a cheaper text-only confidence pass.

## Text Confidence Data Integration

The assessment service automatically uses pre-generated text confidence data when available, providing significant performance and cost benefits:

### Automatic Data Source Selection
1. **Primary**: Uses pre-generated `textConfidence.json` files from OCR processing
2. **Fallback**: Generates text confidence data on-demand from a Textract-shaped raw
   OCR response. This needs the OCR service's dependencies (`pypdfium2`), which the
   deployed Assessment function's `[assessment]` extra does not install, so there it
   logs the failed import and the page has no OCR confidence

When neither yields anything for a page that has OCR output, and the confidence
prompt contains `{OCR_TEXT_CONFIDENCE}`, the section records a warning-severity
`assessment_ocr_confidence_unavailable` issue naming those pages: their values
were scored with an empty OCR-confidence block, and the scores alone do not show
it. The decision-model method and a prompt without the placeholder never read the
block, so they record nothing.

### Token Usage Optimization
```python
# Traditional approach (high token usage)
prompt = f"OCR Data: {raw_textract_response}"  # ~50,000 tokens

# Optimized approach (low token usage)  
prompt = f"Text Confidence Data: {text_confidence_data}"  # ~5,000 tokens
```

### Data Format
The text confidence data provides essential information in a minimal format:

```json
{
  "page_count": 2,
  "text_blocks": [
    {
      "text": "INVOICE #12345",
      "confidence": 98.7
    },
    {
      "text": "Date: March 15, 2024",
      "confidence": 95.2
    }
  ]
}
```

## Automatic Bounding Box Processing

The assessment service now includes **automatic spatial localization** capabilities that convert LLM-provided bounding box coordinates to UI-compatible geometry format without any configuration.

### How It Works

1. **Enhanced Prompts**: Prompt templates request both confidence scores and spatial coordinates
2. **Automatic Detection**: Service detects when LLM provides `bbox` and `page` data
3. **Coordinate Conversion**: Converts from 0-1000 normalized scale to 0-1 geometry format
4. **UI Integration**: Outputs geometry format compatible with existing visualization

### Example Assessment with Spatial Data

**LLM Response (with bbox data):**
```json
{
  "InvoiceNumber": {
    "confidence": 0.95,
    "confidence_reason": "Clear text with high OCR confidence",
    "bbox": [100, 200, 300, 250],
    "page": 1
  },
  "VendorAddress": {
    "State": {
      "confidence": 0.99,
      "confidence_reason": "State clearly visible",
      "bbox": [230, 116, 259, 126], 
      "page": 1
    }
  }
}
```

**Automatic Conversion Output:**
```json
{
  "InvoiceNumber": {
    "confidence": 0.95,
    "confidence_reason": "Clear text with high OCR confidence",
    "confidence_threshold": 0.9,
    "geometry": [{
      "boundingBox": {
        "top": 0.2,
        "left": 0.1,
        "width": 0.2,
        "height": 0.05
      },
      "page": 1
    }]
  },
  "VendorAddress": {
    "State": {
      "confidence": 0.99,
      "confidence_reason": "State clearly visible",
      "confidence_threshold": 0.9,
      "geometry": [{
        "boundingBox": {
          "top": 0.116,
          "left": 0.23,
          "width": 0.029,
          "height": 0.01
        },
        "page": 1
      }]
    }
  }
}
```

### Supported Attribute Types

**All attribute types support automatic bounding box processing:**

- ✅ **Simple Attributes**: Direct conversion of bbox → geometry
- ✅ **Group Attributes**: Recursive processing of nested bbox data
- ✅ **List Attributes**: Individual bbox conversion for each list item

### Enhanced Prompt Requirements

To enable spatial localization, include these instructions in your `task_prompt`:

```yaml
extraction:
  geometry:
    mode: llm_grounded
  confidence:
    task_prompt: |
      <spatial-localization-guidelines>
      For each field, provide bounding box coordinates:
      - bbox: [x1, y1, x2, y2] coordinates in normalized 0-1000 scale
      - page: Page number where the field appears (starting from 1)

      Coordinate system:
      - Use normalized scale 0-1000 for both x and y axes
      - x1, y1 = top-left corner of bounding box
      - x2, y2 = bottom-right corner of bounding box
      - Ensure x2 > x1 and y2 > y1
      - Make bounding boxes tight around the actual text content
      </spatial-localization-guidelines>

      For each attribute, provide:
      {
        "attribute_name": {
          "confidence": 0.95,
          "confidence_reason": "Clear explanation",
          "bbox": [100, 200, 300, 250],
          "page": 1
        }
      }
```

### Benefits

- **No Configuration Required**: Works automatically when LLM provides bbox data
- **Backward Compatible**: Existing assessments without bbox continue working
- **UI Ready**: Geometry format works immediately with existing visualizations
- **Consistent**: applies uniformly across the standalone step and the agentic in-shard path

## Grounding Geometry in Real OCR Data

The bounding boxes produced above are **LLM-estimated**. When the OCR backend supplies real
geometry (Textract or the Mistral OCR LambdaHook), a post-LLM enrichment pass grounds each
field's box in the actual OCR coordinates from the consolidated per-page `pageData.json`
artifact (see `idp_common/ocr/README.md`). Implemented in `idp_common.assessment.ocr_grounding`
and used by the standalone assessment step (`service.py`) and the agentic in-shard path alike.

```python
from idp_common.assessment.ocr_grounding import (
    load_page_ocr_data,
    ground_assessment_geometry,
)

# Read pageData.json for the section's pages (keyed by 1-indexed page number).
page_data = load_page_ocr_data(document.pages, sorted_page_ids)

# Replace LLM-estimated boxes with real OCR boxes where the extracted value matches a line.
enhanced_assessment = ground_assessment_geometry(
    enhanced_assessment, extraction_results, page_data
)
```

Key behaviors:

- **Tiered matching** of each extracted value to OCR `lines[]`: exact → value-in-line →
  **number found only inside a longer number** → multi-line span (boxes unioned) →
  same date/number/phone by type → line fragment covering at least half the value →
  token-overlap fuzzy (≥ 0.6) → character similarity (≥ 0.8) → **fragment covering less
  than half the value**, ranked last.

  That last tier is the whole of
  [#1519](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1519).
  A fragment used to rank as an ordinary line-fragment match with no size
  requirement, which put boxes on a single digit for a form id, on a single letter
  for an author name, and on a different author entirely. It also *suppressed* the
  right answer: any candidate short-circuits the fuzzy and character passes, so
  where OCR had misread one character inside a sentence, a 29%-coverage column
  header won and the line resembling the whole value — 0.9706 similarity — was never
  computed.

  **It is demoted rather than dropped, and that is measured.** Dropping sub-half
  fragments removes 14 wrong boxes and 48 right ones: most of them point at a value
  that genuinely is on the page, spread over several lines (a three-line address, a
  specification assembled from consecutive rows). No absolute-size rule does better
  than break-even, because short real content is indistinguishable from short junk —
  the property that separates them is spatial. Ranking the fragment below the
  whole-string tiers instead loses **no** box and moves 10 onto a better line, over
  50 measured sections.

  ⚠️ The cost is real and is paid elsewhere: the character-similarity pass now runs
  whenever no whole-string candidate exists, and it is an O(n·m) dynamic program per
  line. `_levenshtein_can_reach` is an **exact** O(1) ceiling in front of it
  (`similarity ≤ min(len)/max(len)`, computed over the same stripping the scorer
  applies), without which grounding went from 4.6s to 25.4s over those sections, 98%
  of it in that one function. Keep the guard if you touch the tiers.

  The **number inside a longer number** tier (`_TIER_SUBSTRING_EMBEDDED`) is
  [#1565](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1565).
  A number value is searched in several surface forms (`75.0` also as `75` and
  `75.00`), and a short form is contained by coincidence in any longer number — `75`
  in an invoice id `08337510`, `6.0` in `126.00`. As an ordinary value-in-line hit it
  tied with the line that prints the value, so reading order or proximity to the LLM
  box chose between them. A hit now counts as a whole token only when neither
  neighbour continues a digit run: an ASCII digit, or a `.` `,` or date `/`
  followed by a digit, joins the run; a space, `$`, `%`, a unit, a sign, a hyphen, a
  colon, a ratio's slash or closing punctuation does not. Three refinements keep
  correct boxes that rule alone would demote:

  - A comma followed by one or two digits is a **decimal comma**, so `1250` in
    `1250,00` is whole. No surface form renders a decimal comma, so for a European
    amount the integer part is the only form that matches at all.
  - An occurrence inside a longer number that *is* the value with more zeros
    (`075.00`, `75.000`, an item number `0075`; compared unsigned) is whole.
  - Only a **date's slash** joins: two slashes (`12/17/2024`), or one beside a
    four-digit year (`12/2024`). `120/80`, `75/100`, `10/325` and `3/12` print
    numbers that are values in their own right, so their slash is a boundary.

  **It is demoted by exactly one place, not rejected.** A digit run holding the value
  is sometimes the right line — the model dropped the cents (`272243` for
  `272243.34`) or misread one digit of a long number — and there the box is how a
  reviewer finds the error. Placed directly below value-in-line and above span, the
  tier changes one comparison only: a whole-token line beats an embedded one. With
  nothing better the embedded line still supplies the box, and the same passes are
  skipped as for any value-in-line hit. A date's slash is in the joining set because
  a date component is not a free-standing number; without it, `17` for `$17.49` found
  a "whole" `17` inside `12/17/2024`. A colon (times) was measured in the joining set
  as well and did worse, so it is a boundary.

  ⚠️ **The rule reads one line at a time, so it has a known cost.** Where the right
  line holds the value embedded and another line prints the same digits whole, the
  whole line now wins even when the LLM box points at the right one. That is the
  intended outcome for a coincidence, and the wrong one for three shapes the rule
  cannot tell apart from it: a list written without spaces (`20` in `10,20,30` reads
  as part of one number), a value that is itself a date component (a month `12` in
  `12/2024`), and a value the model truncated (`14` for `14.8` beside `14 days`).
  The date-slash test also accepts a residual: a ratio written in a date's shape
  (`1/1000`, `FY 2024/25`) is read as a date, so in a section that also prints a
  date with a slash suffix it can lose its box to that line.

  **Measured on lines derived from the PDF text layer of the repository's sample
  documents, not on Textract output.** Over the text-layer PDFs in `samples/` (97
  pages, cut into sections of up to 3 pages), every printed number of two or more
  digits outside a date was grounded as a value, as a string and as a float, with
  `schema_hint={"type": "number"}`, plus two perturbed sets — decimals dropped, and a
  long number missing a digit — that model values no line prints. With no
  disambiguator 1,608 boxes moved onto a line printing the value and 4 moved off
  one; with a noisy LLM box (proximity), 70 moved on and 31 off. Every loss was a
  perturbed value. That zero for printed values is weak evidence on its own: the
  measurement judges a box by whether its line prints the value as a whole token,
  so it cannot tell two lines printing the same number apart, and its value set has
  no space-free lists, date components, ratios, European decimal commas or
  zero-padded amounts. Those shapes are pinned by the tests in
  `test_ocr_grounding.py` instead. The harness was ad hoc and is not kept in the
  repository.

  `geometry_source` changes only where a line holds the value's own form embedded
  and another of its forms whole (`1250` against `Ref 12500 total 1,250`): the box is
  the same, and the tag now names the form that matched whole, `"ocr-normalized"`.
  Over the same sample documents (all but the 17-page fund factsheet, left out of
  that pass for time) none of 11,466 unchanged boxes changed tag.
- **Word boundaries for every value but a number**
  ([#2456](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2456)).
  A string, date or phone value is found in a line as a whole word only when
  neither edge meets a letter or digit on the line that would continue it
  (`_word_starts`; a punctuation edge, or a neighbour of a script whose letters are
  not read, is clear), so `PA` is
  whole in `Philadelphia, PA 19104`, `PA.` and `PA-19104`, and not in `Patient`,
  `SPA` or `PA19104`. A value spelled with internal punctuation (`P.A.`, `A-1`,
  `12/05`) is a token whose parts that mark joins, so the same mark followed by a
  letter or digit continues it (`_internal_marks`, `_edge_kind_at`): `p.a` is cut,
  not whole, in `p.a.c.e`, exactly as `pa` is in `patient`, and the character after
  the mark decides the edge kind. Only a mark the value itself contains is read this
  way. For a value without one the punctuation joins two words rather than
  continuing one (`Co` in `Co-op`, `Smith` in `Smith-Jones`, `Neil` in `O'Neil`), so
  it stays a boundary; reading every `.` or `-` beside a letter as a continuation
  would reject those. A possessive `'s` after a value's own apostrophe ends the
  token (`_is_possessive`), so `O'Neil` is whole in `O'Neil's` and a short name such
  as `D'Or` keeps its candidate in `D'Or's`. An edge where a letter meets a digit is **glued**
  (`_edge_kind`): `kg` in `10kg`, `USD` in `USD1,250.00` and `CA` in `CA95112` are
  usually the word, and `M` in `M1` or `B` in `4B` usually a letter of a code, so
  a glued occurrence is kept at any length and ranked as `_TIER_SUBSTRING_EMBEDDED`,
  below a line printing the value on its own. A unit column under a header such as
  `Weight (kg)`, which is a whole-word line, is handled by row evidence (below). An
  edge where two letters or two digits
  meet **cuts** through a word. A letter is read only in Latin, Greek and Cyrillic,
  plus combining marks (`_word_class`): Han, Kana and Thai have no spaces between
  words, and Arabic, Hebrew and Hangul attach articles and particles to the word
  they govern, so a value inside a longer run of those letters keeps plain
  substring matching. A digit is read in every script, so `3a` is not whole in
  `13a` or `１３a`. Numbers keep the digit-run rule above.

  A line holding the value only inside a longer word (cut) ranks as
  `_TIER_SUBSTRING_INSIDE_WORD`, one place below a glued line and two below a
  whole-word line, so the two weaker shapes keep the order the short-value rule
  gives them (`Smith` in `Ref 2Smith` beats `Smithson`). It is demoted rather than
  rejected for the reason the number tier is: the line may still be the right one
  (OCR that ran two words together), and with nothing better it keeps the box. It
  sits above span, so the same passes are skipped as before. For a
  value of at most `_SHORT_VALUE_MAX_LEN` characters after normalization such a line
  is **not a candidate at all**, and neither is a line that is a piece of the value
  cut mid-word (`A` for `PA`): the field takes the no-match path, so `ocr_only`
  emits no box and `llm_grounded` keeps the model's box tagged `"llm"`. Four
  characters is derived from `_LEVENSHTEIN_MATCH_THRESHOLD` rather than chosen: it is
  the longest value for which one differing character already falls below the
  character-similarity threshold, so the ladder accepts no approximate evidence for
  it anywhere else either (`_short_value_max_len`). A short value with no whole-word line
  runs the fuzzy and character-similarity passes that an embedded hit used to
  short-circuit; those passes are bounded by per-page indexes (see *Indexed
  value→line matching* below), not skipped, because they can still supply a box for
  such a value (`pa` against a decomposed `pá`, `main` against `mains`). The tier of
  a line is decided by `_substring_tier`, which reads every occurrence's edges in one
  pass (`_best_occurrence`). Narrowing a match made on a whole occurrence to its
  words counts whole occurrences only, by the same rule that ranked the line
  (`_whole_starts_of`): whole words for a string, so `PA` on the line `Patient
  lives in PA` is boxed to its own word, and whole numbers by the digit-run rule
  for a number (`_whole_number_starts`, which `_only_inside_longer_number` also
  reads), so `75` on `Total 75 and 750` is boxed to the word `75`.

  A **decomposed string**'s sub-key (an assessment that split one string field into
  sub-keyed fragments) is grounded as a fragment only when it is a piece of the
  extracted string by the matcher's own rule (`_is_piece_of`, which asks
  `_substring_tier` whether a line holding the string would be a candidate for the
  key). A plain substring test took `PA` as a piece of `Patient Services Inc` and
  grounded it on an unrelated `PA` elsewhere on the page; a short key inside a
  longer word of the string is no longer a piece, while a longer key inside a word,
  and a number inside a longer number, still are, because the matcher keeps those
  as demoted candidates. The check reads the key as written: a fragment the matcher
  would find only through a reformatted variant (a date written another way) is not
  a piece, as it was not before.

  **Measured on lines from the PDF text layer of `samples/`, not on Textract
  output.** Grounding every distinct letter-bearing word of 51 sections (up to three
  pages each) with no disambiguator put the box on a line holding the word only
  inside a longer word for 62% of one-character values, 57% of two, 16% of three, 13%
  of four and 1-4% from five on, though every value was printed as a whole word in
  its section. With the rule, 824 of those 7,290 words and 51 of 9,173 two-word
  phrases moved onto a whole-word line, 19 more kept their line and were narrowed to
  the word, and no box was lost or moved off a whole-word line. Every value it
  grounds is printed as a whole word somewhere in its section, so it cannot see the
  glued shapes; those are pinned by tests instead. With a noisy model
  box (the word's own box plus Gaussian noise of 0.03), 156 boxes moved onto the
  value's own line and 2 moved off it to another whole occurrence of the same common
  word, because narrowing moved the box centres the proximity tie-break compares.
  The 800 date- and phone-shaped values of the same pages were unchanged. The
  measurement judges a box by the same whole-word property the rule implements, so
  it shows where boxes moved, not that they moved to the occurrence a model meant;
  the harness was ad hoc and is not kept in the repository.

  The rules added after it (internal punctuation, the inside-word tier, whole-number
  narrowing, the sub-key check, the sweep indexes) were measured on the same corpus,
  with two more value sets (every number-shaped word, every word holding internal
  `.`, `-`, `/` or `'`) and the table-cell mode described under row evidence, each
  judged by the definition of a whole token the code now uses. Whole-number
  narrowing narrowed 5 of 2,954 number boxes to a word of the same line. The
  internal-punctuation rule moved 2 of 9,173 phrases and 5 table cells onto a
  whole-token line. The inside-word tier, the sub-key check and the sweep indexes
  moved nothing; for the tier that is because every corpus value is printed whole
  somewhere in its section, so its tie never decides, and the shape is pinned by
  tests. No box moved off a whole occurrence onto a weaker one.

- **Row evidence for a value repeated down a list** (`_row_needles`,
  `_row_evidence`, `_prefer_row_evidence`). A column value such as a unit is often
  printed once more on its own in the column header, `Weight (kg)` above `Flour
  10kg`. The header is then the only whole-word line, so it outranks every row and
  row order hands it to every row; tier and position cannot tell a header from a
  row. What can is that a row's line also carries the row's other values and the
  header carries none. `match_value_to_geometry` is not otherwise given them, so
  `_ground_node` passes each list item's scalar values down as `row_values`. When
  the pick's **visual row** (the lines on its page whose vertical centre falls in
  its line, or which hold its centre, found through a per-page index sorted by top,
  `_vertical_index`) lacks some of them, every candidate holding the value on a
  single line as a whole word or number, or written against a number
  (`_TIER_SUBSTRING_EMBEDDED` or better; substring tiers are collected even when the
  exact-index fast path matched), is scored by how many of the row's values its
  visual row carries, whole by `_substring_tier`'s rule. The pick is replaced only by
  a line carrying more of the row's values than it does. That covers two header
  shapes: one printing the unit alone carries none of the row's values, and one
  holding it as the rows do (`Unit: kg` above `Flour 10 kg`, the same tier) makes
  row order count the header as a row, so each pick is the previous row's line and
  carries only the values the two rows share. The evidence is further bounded so
  that it moves a pick only when it identifies a row:

  - The winner must carry at least two of the row's values, or all of them when the
    row has one. One shared value is not enough because it is usually on other rows
    too, and because a correct pick can lack evidence of its own: a cell wrapped
    onto a second visual line, or a value OCR misread. Measured on the same corpus,
    accepting one shared value moved `5` of `Page 1 of 5` onto `06/05` through `1`
    and `of`.
  - A line holding the value only inside a longer word is never a winner, so a
    whole-word `Smith` is not moved onto `Smithson` by a shared first name.
  - Under `llm_grounded` the winner must also be nearer the model's box than the
    pick: the box is that mode's own evidence of which row was meant.
  - Equal winners (identical rows) are told apart by row order counted over the
    eligible candidates that can be rows: not the pick, and not a line with no
    evidence at a better tier than the winners, such as a header reprinted on a
    later page. The winner nearest that position is taken, the later one on a tie,
    because a line counted that is not a row sits above the rows more often than
    below them.

  ⚠️ Two residuals. When none of the row's values is printed as extracted (a
  reformatted date, a normalized name), nothing on the page tells the header from
  the rows and the header still wins. And a correct pick whose visual row shows fewer
  of its values than another row's (a wrapped cell, a misread value) is moved to
  that row when it carries two of them, or the only one in a one-value row, so
  identical rows can take each other's boxes; a pick shifted onto an identical twin
  carries all the row's values and is kept. The same holds when a row loses two
  values on its own line (a wrapped description and a misread price) while it
  shares the rest with another row: it carries only the shared value, the other
  row carries that and more, and the row takes the other row's box. Requiring the
  winner to carry every value the pick carries does not separate the two, because
  the other row carries the shared value as well; the shape is indistinguishable
  from a header shifting the pick onto the previous row, which is what the rule
  exists to correct.

  Measured on the same corpus, in a mode that grounds each word of a 2–10-word line
  as a table cell (occurrence index = rank of its line among lines printing it
  whole, the line's other words as `row_values`): against the code before these
  follow-ups, 223 of 7,872 boxes moved onto the cell's own line, 6 onto a whole
  occurrence from an embedded one, 25 between two other lines holding the word
  (mostly identical form labels such as `Date of Birth (mm/dd/yyyy)`, and
  neighbouring cells of one visual row), and none onto a weaker occurrence. That
  mode cannot exercise the residuals, because a cell's row values come from its own
  line by construction; they are pinned by tests. Over 1,500 random synthetic unit
  columns (three header shapes or none, one to three pages, glued or spaced units,
  rows drawn with repeats), every row under a header was wrong before and 6,333 of
  6,686 are right after; the 353 still wrong are identical rows under a header at
  the rows' tier, and no row that was right became wrong. On a 300-row, four-column
  synthetic table, grounding took 1.02 s before and 1.26 s after with the rows on
  one line and no header, and 1.01 s and 1.62 s with a `(kg)` header, where the
  second figure includes the work that now gives each row its own box.
- **Row order counts the rows that carry the value** (`_OccurrenceRanks`,
  `_align_row_occurrence`). Under `ocr_only`, `_ground_node` passes each list leaf an
  `occurrence_index` that `_choose_candidate` uses to index the candidates sorted
  into reading order. That index is the leaf's **rank among the list's items that
  carry the value**, not the item's position in the list: in a column reading `F`,
  `M`, `M` the second row is the first `M`, and its position 1 pointed at the third
  row's line while the third clamped onto the same one. An item carries a value when
  any of its scalars, in any field and in the groups inside it, is that value by
  `_occurrence_key`: numbers compare by value and dates by the date they name, as
  the matcher's format variants do, and anything else by its normalized text. A list
  inside an item is ranked on its own. A decomposed-string fragment is ranked among
  the items whose strings hold it as a piece (`_is_piece_of`).

  The rank alone is wrong for a row holding the value in two fields (a unit price
  equal to the line total), because the row prints it once when OCR reads the row
  as one line and twice when it reads each cell as a line of its own. So the walk
  also passes a `_RowOccurrence`, which carries how many fields of each earlier
  carrying item hold the value, and `_align_row_occurrence` walks the candidates:
  each earlier item accounts for one line per field when its visual row offers that
  many from where it starts, and for one line otherwise, and the leaf takes its
  field's position among its own row's lines on the same test. Counting visual
  rows instead (one per row, whatever it holds) fails for a form whose list items
  sit side by side on one visual row, which it counts as one row; on the corpus
  below that put 808 more boxes off their own line than the plain rank.

  The walk counts a line towards an item only when the line looks like that item's
  row. Each `_RowOccurrence` also carries every carrying item's other values, and an
  item's share starts at the first line from the cursor whose visual row carries all
  of them, by `_row_evidence`'s rule, or failing that the first carrying any of them.
  A header, a note above the table or a summary line printing the value carries
  none of the row's values and is passed over rather than taking the first rank,
  and another row printing the value in a different column carries a different
  item's values. When no later line carries any of the item's values (nothing it
  holds besides this value is printed as extracted), nothing is passed over. An
  item also does not start on the visual row where the previous item's share ended
  when a later line's row carries all of its values: that row is the previous
  item's, and its other line printing the value carries the item's values only
  because the row does. On the W-2 of `samples/lending_package.pdf`, box 12 lists
  `A $500.00` twice, and its 12a band also holds a `$500.00` from box 6 and the
  `a` of the vertical "Code" label, so without this rule the second `A $500.00`
  took that band's other lines instead of 12c. When no later row carries all of
  the item's values (items printed side by side), the row is kept. Two
  rules settle a line that carries the row and prints the value only in another
  form, which the matcher ranks equal to one printing it as extracted: the first
  such line gives way to the next line carrying the row that prints the value as
  extracted (a quantity `10kg` reads as the `10` of `10.00` on the row above), and a
  field that takes one line of its visual row takes the one printing the value as
  extracted before a bridged one beside it (a bare `31` printed left of `$ 31.00`).
  The evidence read for a value, and where the walk stands after each item, are
  cached on the list's ranks and shared by every leaf holding the value; without
  the second, a list whose rows' other values are not printed costs the cube of its
  rows, because each leaf rescans the page for every earlier item.

  The verbatim preference that `_choose_candidate` applies to scalars (#1520) stays
  off across the whole pool under a row mapping. A version that applied it when the
  lines printing the value as extracted were at least as many as the items carrying
  it lost more than it fixed when the model extracts an amount in another format
  than the page prints it (`100` against `100.00`) and another cell prints it as
  extracted: it then kept the other cells and dropped the rows.

  `match_value_to_geometry` called directly, with `occurrence_index` and no
  `row_occurrence`, indexes candidates as before; only the walk passes the new
  information.

  ⚠️ Residuals:

  - The row test needs the item to have other values printed on the page. An item
    holding only the repeated value (a one-column list) has none, so a header or a
    note above the table printing the value still takes the first rank and shifts
    every row below it by one; the list position used before was right there by
    coincidence. The same holds for an unextracted column printing the value on an
    item's own visual row (a quantity `100` beside an amount extracted as `100` and
    printed `100.00`): it is on the right row, so the test cannot pass it over, and
    the field may take the quantity's box. For the same reason a field whose own
    cell matches only in another form (`Due 10` for `10.00`) takes an unextracted
    cell on its visual row that prints the value as extracted.
  - Two identical items, one row printing the value in another form than the
    other (`10` and `10.00`), both take the row printing it as extracted, because
    the first item's line gives way to the next line carrying the same values.
  - Items side by side on one visual row (cards, a two-up form) that each hold the
    value in two fields take each other's lines, because the first item finds two
    lines on its visual row and takes both.
  - Fields holding the same value are matched to a row's lines in the record's key
    order, which is the schema's order, not the order the page prints them in. When
    the two differ, the two fields swap boxes.

  Measured on the same corpus, in a mode that makes every 2–10-word line of a
  section a row of one list (each word a field) and grounds it through
  `ground_assessment_geometry`, so the index comes from the walk: of 16,464 leaves,
  6,742 moved onto their own line, 115 moved off it to another line printing the
  value whole, 88 moved between two other such lines, and none moved onto a line
  printing the value only in another form or inside a longer token. Of the 115, 114
  sit below a line printing the value that is no item's field (prose, a one-word
  label, a longer cell) that also carries some of the row's other words, so the
  row test cannot tell it from the row. With only half the lines sampled as rows, so that non-row
  lines printing the same words sit between them, 2,343 moved onto their own line,
  1,001 off it (every one below such a line) and none onto a worse match. Over 1,500
  random synthetic tables (names, statuses and amounts drawn from small pools, rows
  sometimes repeated, the four header shapes of the row-evidence measurement, one to
  three pages, one line per row or one per cell, and a weight column printing each
  row's quantity as `1kg`, `2 kg`, …), 5,202 cells moved onto their own row and none
  moved off it; that includes the identical rows under a header that the row
  evidence alone leaves wrong. With a total column equal to the price half the time
  and, in 30% of the tables, a note line above the table quoting one row, 9,949
  moved on and none moved off. The harnesses do not produce the side-by-side and
  key-order residuals; hand-built cases put them where they were before the row test
  (3 of 8 and 2 of 6 boxes right, against 8 and 4 before this change), and how often
  real documents have them is not measured. `match_value_to_geometry` called
  directly gives byte-identical results on the word and table-cell modes above. On
  the 300-row, four-column table, grounding took 1.33 s before and 1.33 s after with
  the rows on one line and no header, 2.09 s and 1.94 s with a line per cell and a
  `(kg)` header, and 1.44 s and 1.60 s when the rows' other values are not printed
  (best of three runs each). A single repeated column of 800 rows whose other
  values are not printed took 3.14 s before and 4.64 s after, and 1,600 rows 12.7 s
  and 21.2 s.
- **Word-span narrowing** of a value found inside a longer line (the value-in-line
  tiers, `_TIER_SUBSTRING`, `_TIER_SUBSTRING_EMBEDDED` and
  `_TIER_SUBSTRING_INSIDE_WORD`): `_word_span_box` joins the
  line's `words[]` in the order the line lists them, normalizes the result the way
  `_normalize` normalizes a line while tracking which word each character came from,
  finds the value there, and returns the union of the words it covers. So
  `"14.05.2024"` in `"Issue Date 14.05.2024"` gets that word's box rather than the
  line's. It returns `None`, keeping the line box, when the line has fewer than two
  words, the value is not in the joined words (for instance words listed in another
  order than the line text), the value occurs there more than once, or it covers a
  word with no box. Matching and tiers are unchanged, but narrowing happens while
  each candidate is built (`_build_match(..., narrow_to=)`), so the spatial
  tie-break (`llm_grounded`, nearest to the LLM box) compares the narrowed boxes:
  which of several equal-tier candidates wins can change, toward the line whose
  value words sit where the model pointed. The row-order tie-break (`ocr_only` list
  items, `_reading_order_key`) deliberately does **not**: a narrowed candidate
  carries its line box under a private key (`_ORDER_BOX_KEY`, stripped before the
  geometry is returned), and rows are ordered by that, so narrowing never changes
  which occurrence a list item is given, not even for two columns on one visual row
  printing the same amount. `TestNarrowedBoxesFeedTheTieBreaks` pins all three. Narrowing does not itself change how a candidate is tagged in `geometry_source`, and `ocr_confidence` stays the line's: it is
  the value the HITL review screens and earlier artifacts already show, and changing
  it to a per-word figure would move confidence alerts, which this change does not
  set out to do. On a 36-page Arabic/English benchmark (333 targets, Textract OCR,
  scored by ink coverage, each value grounded on its own with no LLM box and no row
  index, i.e. the `ocr_only` scalar path) this moved CORRECT boxes from 70.0% to
  88.6% — 62 better, none worse: every value previously given a LOOSE whole-line
  box.
  The benchmark harness was ad hoc and is not kept in the repository; the
  dataset is private.

  Two things this deliberately does not change. **It records no provenance of its
  own:** a narrowed box carries the same `geometry_source` as the line box it
  replaced, so a stored artifact cannot tell the two apart. That is a choice, not
  an oversight — `"ocr-weak"` exists because a fragment-based box is *weaker*
  evidence of location, whereas a word-span box is the same match located more
  precisely, and a new tag would split every downstream count of `"ocr"` boxes
  for no change in trust. Whether narrowing fired is recoverable by comparing the
  box with its line in `pageData.json`. **It does not reorder rows,** as above.
- **Spatial disambiguation** of repeated values: when a value matches multiple lines, the
  candidate nearest the LLM-estimated box wins; with no usable reference box the field keeps
  its LLM box (so identical amounts across table rows don't collapse onto one line).
- **Coordinates stay 0–1**: `pageData` geometry is already normalized, so grounded boxes skip
  the 0–1000 → 0–1 rescale that LLM boxes go through. No mixed scales in `explainability_info`.
- **Additive output**: a matched field gets `geometry_source`
  (`"ocr"`/`"ocr-paragraph"`/`"ocr-normalized"`/`"ocr-fuzzy"`/`"ocr-weak"`/`"llm"`) and, when available,
  `ocr_confidence` (0–1). `"ocr-weak"` marks a box whose matched line covers less than
  half the value, which is how to count such boxes in a stored artifact without
  re-deriving the tiers. Grounding itself never modifies the LLM
  `confidence`/`confidence_reason`; the one step that may, run after it, is the
  repeated-text reconciliation below.
- **Repeated-text reconciliation** (`repeated_text_confidence.py`): the confidence
  prompt's `{OCR_TEXT_CONFIDENCE}` table has no positions, so when a short value is
  printed more than once with different OCR confidences the model can copy the
  wrong line's figure (the W-2 box-12 code `C` at 98.9 scored 0.786, the figure of
  the vertical "Code" label's `C`). `reconcile_repeated_text_confidence` runs after
  `ground_assessment_geometry` over the same `page_data_by_page` and replaces a
  **list-row** leaf's `confidence` with its grounded line's OCR confidence only when
  the grounded line's text is the value verbatim, another line on the scope's pages
  has that text with a different confidence, and the model's score is that other
  line's figure as the table prints it (78.6 as 0.786) or at two decimals, rounded or
  cut (0.79, 0.78) — Nova Lite was measured writing both 0.786 and 0.78 for the same
  field on identical requests — is no spelling of the grounded line's figure, and is
  below 1.0. The leaf keeps the model's score as `model_confidence` and gets
  `confidence_source: "ocr_grounded_line"`; a `confidence_reason` is replaced. A leaf
  with no `confidence_threshold` is skipped. It returns one record per change, and
  `apply_reconciled_alerts` rebuilds those paths' threshold alerts so the stored
  alerts match the stored scores. Scalars are skipped because `ocr_only` grounding
  has no positional evidence for picking between two occurrences of a scalar; a
  case-insensitive match (`"A"` boxed on the label letter `"a"`) is not evidence
  either. It is called at all three grounding sites: the standalone step
  (`process_document_section`), each shard (`_ground_shard_assessment`, whose records
  the shard runner applies to the shard's own alerts) and the merge
  (`_attach_explainability`, only when the alert paths index the merged rows, since
  shard-local paths cannot be matched). Replayed over 2,558 scored leaves in 15
  saved runs of the lending package it changed only that W-2 leaf. Tests:
  `tests/unit/assessment/test_repeated_text_confidence.py`.
- **Config gate**: `extraction.geometry.mode` (`ocr_only` default | `llm_grounded` | `llm` | `off`). The legacy `assessment.ground_geometry_in_ocr: false` maps to `llm`; old configs are migrated on read.
- **Safe fallback**: absent `pageData.json`, `geometryAvailable: false`, or no value match →
  keep the LLM-estimated box (identical to prior behavior). `pageData.json` is read from S3, so
  the `{OCR_TEXT_CONFIDENCE}` prompt and token budget are unchanged.

### Per-shard grounding (sharded agentic path)

In the sharded agentic path each shard **grounds its own rows against only its own
pages** immediately after its in-shard confidence assessment (in
`ExtractionService._build_assess_runner` → `_ground_shard_assessment`), rather than
deferring one full-section grounding sweep to the merge step. This matters because
grounding is `O(rows × pages)` fuzzy line-matching: a large multi-page table
(e.g. 1,440 rows over 24 pages) grounded once at merge time is single-threaded, has
no wall-clock guard, and could exceed the merge Lambda's 900s ceiling. Grounding
per-shard makes it scale exactly like the confidence assessment does — each shard's
work is bounded to its own ~N rows × ~5 pages and runs concurrently across shards.
Scoping to the shard's pages also improves correctness: a row's value can only appear
on its own pages, so cross-page false matches are avoided.

The merge step then re-runs `ground_assessment_geometry(..., skip_grounded=True)`,
which is a near-instant no-op over leaves that already carry a `geometry_source`
(everything the shards grounded) and only grounds any **residual** leaves — e.g.
reconcile-padded placeholder rows the assessment LLM omitted. The non-sharded
single-agent path still grounds once at the end (`skip_grounded=True` is a no-op
there because no leaf is pre-grounded), so behavior is identical.

### Grounding is bounded by the invocation's deadline

The single-agent path's one sweep is the full-section `O(values × lines)` work the
per-shard split avoids, and it runs after a confidence pass that may already have
stopped at its own deadline. On a long section it ran the extraction Lambda into its
900-second limit with no log output, and the document was lost (#2957): measured on
a synthetic section with half the values lacking a verbatim OCR line, 3,000 rows over
100 pages took about 170 s. So `ground_assessment_geometry` takes `deadline_epoch`
and checks it once per leaf (`_GroundingBudget`), and an optional
`GroundingOutcome` that it fills with the leaves grounded and left and whether it
stopped. Every caller passes `grounding_deadline(deadline)`, the invocation's
deadline less `GROUNDING_RESERVE_SECONDS` (60 s, a judgement covering the coverage
audit, the report and the writes that follow): the extraction step's post-merge
pass, each shard's own pass, and the standalone Assessment step. When the post-merge
or standalone pass stops, the section gets `geometry_deadline_issue`
(`assessment_geometry_deadline_reached`, warning) in place of the audit's
`assessment_geometry_incomplete` note, which would otherwise blame the OCR match for
boxes nothing tried to find. A shard's pass that stops records nothing, because the
merge's `skip_grounded` pass grounds what it left: in an invocation of its own on the
Step Functions runtime, and in the same, nearly spent invocation on the in-process
runtime, where that pass's own stop is what records the warning. The repeated-text reconciliation
that follows (`reconcile_repeated_text_confidence`) builds its text-to-lines index
once per call rather than scanning every line for each leaf, so it is no longer the
same quadratic shape. Tests: `tests/unit/assessment/test_grounding_deadline.py`.

### Indexed value→line matching (performance)

`match_value_to_geometry` builds, once per page and caches on the `pageData` dict,
a normalized-line list plus an **exact-text → lines index**, then does an
index-first pass across all pages before any linear scan. Because EXACT is the most
precise tier, a value that equals an OCR line verbatim (the overwhelmingly common
case for table cells) resolves as an O(1) dict hit and skips the substring / span /
token-overlap / Levenshtein passes entirely; a tier-aware early-out likewise skips
the fuzzy ladder whenever a hit that it cannot beat already exists. This took a
1,440-row section from ~64s to ~2s with byte-identical output. When nothing matches
exactly (reformatting, OCR noise) the full fuzzy ladder still runs, so match quality
is unchanged.

The token-overlap and character-similarity passes are bounded by two more per-page
indexes (`_sweep_indexes`): token → lines holding it, and stripped length → lines
of that length. The token pass visits only lines sharing a token with the value,
since any other line has an overlap of 0; the character pass visits only lengths
that pass the same exact ceiling `_levenshtein_can_reach` applies
(`_length_can_reach`). Neither changes a result: over the sample corpus described
under the word-boundary rule every box was unchanged, as was every call the test suite makes. They matter most for a
short value found only inside longer words, which since #2456 has no candidate to
stop at: on a synthetic 1,800-line page `M` took 10.8 ms per call before and 3.3 ms
after (3.0 ms before #2456), `PA` 8.1 ms and 1.7 ms (1.6 ms), and a value matching
nothing about 6.9 ms and 0.8 ms. A value that does match a whole word got slower,
by the internal-punctuation check on every occurrence: `Card` 1.44 ms and 1.62 ms,
`Deposit` 1.48 ms and 1.74 ms. Without the evaluation module the length index is
not built and the character pass applies the ceiling per line, as before. `_ground_shard_assessment` logs the row count + duration so a
regression can never again be a silent multi-minute hang.

### Images omitted in OCR-geometry modes

In `geometry.mode: ocr_only` (default) and `off`, `assess_results` **drops the page
images from the confidence prompt** — the model is never asked for boxes (geometry
comes from OCR value-matching), so the images only bloat the request (~1.7K input
tokens each; a 5-page shard ≈ 8.7K) and, on a small multimodal model like Nova Lite,
materially raise latency and the odds of a max-output-token truncation on large
tables. In `llm`/`llm_grounded` the images are kept (the model needs them to estimate
boxes).

See the *Geometry / Bounding Boxes* section of `docs/extraction-and-confidence.md`
for the user-facing description.

## Multimodal Assessment

The service supports sophisticated multimodal prompts with precise image positioning:

### Image Placeholder Usage
```python
task_prompt = """
Analyze the extraction results for accuracy.

Extraction Results:
{EXTRACTION_RESULTS}

{DOCUMENT_IMAGE}

Based on the document image above and the OCR confidence data below, 
assess each extracted field:

{OCR_TEXT_CONFIDENCE}
"""
```

### Automatic Image Handling
- Supports both single and multiple document images
- Processes all document pages without image count restrictions
- Graceful fallback when images are unavailable
- Info logging for image count monitoring

## Attribute Types and Assessment Formats

The assessment service supports three distinct attribute types, each requiring a specific assessment response format. The service automatically detects the attribute type from your document class configuration and handles the assessment processing accordingly.

### 1. Simple Attributes

For basic single-value extractions like dates, amounts, or names.

**Configuration Example:**
```yaml
attributes:
  - name: "InvoiceNumber"
    attributeType: "simple"  # or omit for default
    description: "The invoice number from the document"
  - name: "TotalAmount"
    attributeType: "simple"
    description: "The total amount due"
```

**Expected Assessment Response:**
```json
{
  "InvoiceNumber": {
    "confidence": 0.92,
    "confidence_reason": "Invoice number clearly visible in standard location"
  },
  "TotalAmount": {
    "confidence": 0.87,
    "confidence_reason": "Amount visible but OCR confidence slightly lower due to formatting"
  }
}
```

### 2. Group Attributes

For nested object structures with multiple related fields that are logically grouped together.

**Configuration Example:**
```yaml
attributes:
  - name: "VendorDetails"
    attributeType: "group"
    description: "Vendor contact information"
    groupAttributes:
      - name: "VendorName"
        description: "Name of the vendor company"
      - name: "VendorAddress"
        description: "Vendor's business address"
      - name: "VendorPhone"
        description: "Vendor's contact phone number"
```

**Expected Assessment Response:**
```json
{
  "VendorDetails": {
    "VendorName": {
      "confidence": 0.95,
      "confidence_reason": "Company name clearly printed in header"
    },
    "VendorAddress": {
      "confidence": 0.88,
      "confidence_reason": "Address visible with good OCR quality"
    },
    "VendorPhone": {
      "confidence": 0.82,
      "confidence_reason": "Phone number partially blurred but readable"
    }
  }
}
```

### 3. List Attributes

For arrays of items where each item has the same structure, such as line items, transactions, or entries.

**Configuration Example:**
```yaml
attributes:
  - name: "LineItems"
    attributeType: "list"
    description: "Individual line items on the invoice"
    listItemTemplate:
      itemDescription: "A single invoice line item"
      itemAttributes:
        - name: "Description"
          description: "Item description or service name"
        - name: "Quantity"
          description: "Number of items or hours"
        - name: "UnitPrice"
          description: "Price per unit"
        - name: "Total"
          description: "Line item total (quantity × unit price)"
```

**Expected Assessment Response:**
```json
{
  "LineItems": [
    {
      "Description": {
        "confidence": 0.94,
        "confidence_reason": "Service description clearly printed"
      },
      "Quantity": {
        "confidence": 0.91,
        "confidence_reason": "Quantity number easily readable"
      },
      "UnitPrice": {
        "confidence": 0.89,
        "confidence_reason": "Unit price in standard currency format"
      },
      "Total": {
        "confidence": 0.93,
        "confidence_reason": "Total amount calculation clearly visible"
      }
    },
    {
      "Description": {
        "confidence": 0.87,
        "confidence_reason": "Description text slightly compressed but readable"
      },
      "Quantity": {
        "confidence": 0.95,
        "confidence_reason": "Quantity clearly printed in quantity column"
      },
      "UnitPrice": {
        "confidence": 0.88,
        "confidence_reason": "Unit price readable with minor OCR uncertainty"
      },
      "Total": {
        "confidence": 0.92,
        "confidence_reason": "Line total properly formatted and clear"
      }
    }
  ]
}
```

### Service Processing Behavior

The assessment service automatically handles each attribute type differently:

**Simple Attributes:**
- Expects a single confidence assessment object
- Adds confidence threshold to the assessment data
- Creates alerts for low confidence scores

**Group Attributes:**
- Processes each sub-attribute within the group independently
- Applies confidence thresholds to each sub-attribute
- Creates individual alerts for each sub-attribute that falls below threshold

**List Attributes:**
- Processes each array item separately (individual assessment per list item)
- Applies the same confidence thresholds to all items in the list
- Creates alerts using array notation (e.g., "LineItems[0].Description", "LineItems[1].Total")
- **Important**: Does NOT create aggregate assessments - each item must be assessed individually

### Absent values raise no alert; missing required fields are counted

`assessment/presence.py` holds the two rules that read the **extracted values**,
which the alert builders above never see
([#1527](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1527)).

- **`exclude_absent_value_alerts(alerts, assessment, extraction_results)`** drops
  every alert raised on a confidence leaf whose own extracted value is absent
  (`has_extracted_value`: `_is_populated_value` from #1474, applied recursively, so
  an object or list holding only null, blank or empty members is absent too). The
  leaf's score and reason stay in `explainability_info`. The walk names leaves
  exactly as `enrich_assessment_with_thresholds` names alerts, and an alert beneath
  an absent leaf (as `_check_confidence_alerts` reports for a leaf's sub-fields) is
  dropped with it. A populated string the model scored as sub-keyed fragments keeps
  its fragment alerts, since there is no per-fragment value to test.
- **`collect_missing_required_fields(extraction_results, class_schema, assessment)`**
  lists the fields the class schema's JSON Schema `required` arrays require and the
  extraction left absent: per present object, per existing list row, one entry for
  an absent required object rather than one per child, nothing for a schema with no
  `required`, and the multi-instance wrapper's own `required: ["instances"]`
  ignored. Entries have the alert shape (`attribute_name`, `confidence`,
  `confidence_threshold`), with the score read from the assessment leaf at the same
  path when there is one. The list is evaluated per section against that section's
  class schema; the document's `missing_required_field_count` is the sum over its
  sections.

They are applied where each mode stores its alerts, so every producer upstream is
covered by one call: `AssessmentService.process_document_section` (`separate`),
`ExtractionService._attach_explainability` (`integrated`, and `separate` run
inside agentic shards), and
`create_confidence_threshold_alerts` in the BDA result processor, which skips a
key-value entry whose `value` is absent. `ExtractionService._save_results` builds
`missing_required_fields` for every confidence mode, including none, and the
`separate` Assessment step rebuilds it with scores. Because `ConfidenceAlertCount`,
`review_queues.routing.legacy_section_triggers` and the `low_confidence` review
reasons all read `confidence_threshold_alerts`, none of them sees an absent value.
Legacy HITL does not route on `missing_required_fields`; review-queue routing does,
as `missing_required` reasons, while `hitl.route_missing_required_fields` is on (see
`review_queues/README.md`).

One path judges list rows it cannot place. On the agentic sharded path, when the
integrated retry did not rebuild the alert surface, each alert's row index counts
from its shard's first row (upstream #813), so matching it against the merged data
would test the wrong row and could drop a real alert on a populated row.
`_attach_explainability` therefore passes `row_indexes_are_global=False` there, and
alerts carrying a row index are kept unjudged.

The tracking item stores the list as `MissingRequiredFields` beside
`ConfidenceThresholdAlerts`, bounded the same way (at most 50 per section and 300
per document, with `MissingRequiredFieldsTotal` recorded when a section's list was
truncated), and the document count as `MissingRequiredFieldCount`. The row reader
restores that total as `Section.missing_required_total`, as it restores
`ConfidenceThresholdAlertsTotal` as `Section.confidence_alert_total`, so a document
reloaded from the row writes the true figure back rather than the stored subset's
length, and `run_plan.clearing.recount` counts the larger of the two. Assigning a
new list to the section discards the loaded total, so a step that rebuilds the list
on a reloaded document does not carry the old figure forward. The document list's
`TypeDateIndexV2` projects that count, so the list shows it for every document
processed since the count was introduced; an older row, or one served from
`TypeDateIndex` while `TypeDateIndexV2` backfills after an upgrade, shows a dash.

### Assessment Response Requirements

**Critical Guidelines:**

1. **Structure Matching**: Assessment response must exactly mirror the extraction result structure
2. **List Processing**: For list attributes, assess each array item individually, never as an aggregate
3. **Nested Consistency**: Group attributes require confidence assessments for all sub-attributes
4. **Individual Focus**: Each confidence assessment should evaluate a specific field, not summarize multiple fields

**Common Mistakes to Avoid:**

```json
// ❌ WRONG: Aggregate assessment for list
{
  "LineItems": {
    "confidence": 0.85,
    "confidence_reason": "Overall line items look good"
  }
}

// ✅ CORRECT: Individual item assessments
{
  "LineItems": [
    {
      "Description": {"confidence": 0.94, "confidence_reason": "..."},
      "Quantity": {"confidence": 0.91, "confidence_reason": "..."}
    },
    {
      "Description": {"confidence": 0.87, "confidence_reason": "..."},
      "Quantity": {"confidence": 0.95, "confidence_reason": "..."}
    }
  ]
}
```

## Complete Assessment Output Example

Here's a comprehensive example showing all three attribute types in a single assessment:

```json
{
  "inference_result": {
    "InvoiceNumber": "INV-12345",
    "VendorDetails": {
      "VendorName": "ACME Corporation",
      "VendorAddress": "123 Business St, City, ST 12345",
      "VendorPhone": "(555) 123-4567"
    },
    "LineItems": [
      {
        "Description": "Professional Services",
        "Quantity": "40",
        "UnitPrice": "$125.00",
        "Total": "$5,000.00"
      },
      {
        "Description": "Materials",
        "Quantity": "10",
        "UnitPrice": "$25.00", 
        "Total": "$250.00"
      }
    ]
  },
  "explainability_info": [
    {
      "InvoiceNumber": {
        "confidence": 0.92,
        "confidence_reason": "Invoice number clearly visible in standard header location",
        "confidence_threshold": 0.85
      },
      "VendorDetails": {
        "VendorName": {
          "confidence": 0.95,
          "confidence_reason": "Company name clearly printed in document header with high OCR confidence",
          "confidence_threshold": 0.90
        },
        "VendorAddress": {
          "confidence": 0.88,
          "confidence_reason": "Address visible with good OCR quality, standard formatting",
          "confidence_threshold": 0.80
        },
        "VendorPhone": {
          "confidence": 0.82,
          "confidence_reason": "Phone number readable but slightly compressed in layout",
          "confidence_threshold": 0.75
        }
      },
      "LineItems": [
        {
          "Description": {
            "confidence": 0.94,
            "confidence_reason": "Service description clearly printed in line item table",
            "confidence_threshold": 0.80
          },
          "Quantity": {
            "confidence": 0.91,
            "confidence_reason": "Quantity number clearly visible in quantity column",
            "confidence_threshold": 0.85
          },
          "UnitPrice": {
            "confidence": 0.89,
            "confidence_reason": "Unit price in standard currency format, well aligned",
            "confidence_threshold": 0.85
          },
          "Total": {
            "confidence": 0.93,
            "confidence_reason": "Total amount clearly calculated and displayed",
            "confidence_threshold": 0.85
          }
        },
        {
          "Description": {
            "confidence": 0.87,
            "confidence_reason": "Description text slightly compressed but fully readable",
            "confidence_threshold": 0.80
          },
          "Quantity": {
            "confidence": 0.95,
            "confidence_reason": "Quantity clearly printed with excellent OCR confidence",
            "confidence_threshold": 0.85
          },
          "UnitPrice": {
            "confidence": 0.88,
            "confidence_reason": "Unit price readable with standard formatting",
            "confidence_threshold": 0.85
          },
          "Total": {
            "confidence": 0.92,
            "confidence_reason": "Line total properly formatted and clearly visible",
            "confidence_threshold": 0.85
          }
        }
      ]
    }
  ],
  "metadata": {
    "assessment_time_seconds": 4.23,
    "assessment_parsing_succeeded": true
  }
}
```

## Error Handling and Fallbacks

The assessment service includes comprehensive error handling:

### Parsing Failures
- Automatic fallback to default confidence scores (0.5) when LLM response parsing fails,
  including a reply that is valid JSON but not an object (a bare number, string or
  `null`, or a one-element array holding one)
- In the batched path (`assess_results_batched`, which accepts any service with
  `assess_results`), a call whose service returns a non-object assessment is read as
  a reply that left every field out, with a warning: its rows become unscored
  placeholders for the recovery ladder, on the sliced, single-call and retry paths
  alike
- Detailed error logging for troubleshooting
- Continued processing of other sections

### Data Source Fallbacks
- Primary: Pre-generated text confidence files
- Secondary: On-demand text confidence generation from raw OCR
- Tertiary: Graceful degradation without OCR confidence data

### Template Validation
- Validates required placeholders in prompt templates
- Fallback to default prompts when template validation fails
- Flexible placeholder enforcement for partial templates

## Integration Example

```python
import json
from idp_common.assessment.service import AssessmentService
from idp_common.models import Document
from idp_common import s3

def lambda_handler(event, context):
    # Initialize service
    assessment_service = AssessmentService(
        region=os.environ['AWS_REGION'],
        config=event.get('config', {})
    )
    
    # Get document from event
    document = Document.from_dict(event['document'])
    
    # Assess all sections in the document
    assessed_document = assessment_service.assess_document(document)
    
    # Return updated document
    return {
        'document': assessed_document.to_dict()
    }
```

## Best Practices

### Prompt Design
- Use `{OCR_TEXT_CONFIDENCE}` instead of raw OCR data for optimal token usage
- Position `{DOCUMENT_IMAGE}` strategically in multimodal prompts
- Include clear instructions for confidence scoring (0.0 to 1.0 scale)

### Configuration
- Set appropriate temperature (0 for deterministic assessment)
- Output tokens are not configurable — the confidence pass requests the model
  maximum (so long list assessments aren't truncated), except on Nova Lite/Micro,
  where each call requests a row-sized output budget (see *Truncation-aware
  adaptive batch splitting*)
- Use system prompts to establish assessment criteria

### Performance
- Leverage pre-generated text confidence data for best performance
- Monitor assessment timing and token usage through metering data
- Consider image limits for large multi-page documents

## Service Classes

### AssessmentService

Main service class for document assessment:

```python
class AssessmentService:
    def __init__(self, region: str = None, config: Dict[str, Any] = None)
    
    def process_document_section(self, document: Document, section_id: str) -> Document
    def assess_document(self, document: Document) -> Document
    
    # Internal methods for text confidence data and prompt building
    def _get_text_confidence_data(self, page) -> str
    def _build_content_with_or_without_image_placeholder(...) -> List[Dict[str, Any]]
```

### Assessment Models

Data models for structured assessment results:

```python
@dataclass
class AttributeAssessment:
    confidence: float
    confidence_reason: str

@dataclass 
class AssessmentResult:
    attributes: Dict[str, AttributeAssessment]
    metadata: Dict[str, Any]
```
