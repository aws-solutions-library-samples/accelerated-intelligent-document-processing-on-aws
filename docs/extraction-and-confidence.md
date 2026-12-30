---
title: "Extraction & Confidence"
description: "Extraction configuration, per-field confidence scoring, and bounding-box geometry (consolidates the former Extraction, Assessment, and Assessment Bounding Boxes guides)"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Extraction & Confidence

Information extraction transforms unstructured document content into structured
data. As of **config format 0.6**, per-field **confidence** and **geometry (bounding
boxes)** are treated as **outputs of extraction**, not a separate downstream
stage. Their settings live under `extraction.confidence.*` and
`extraction.geometry.*`; human-in-the-loop review is configured under the
top-level `hitl.*` block.

This guide covers customizing extraction, confidence assessment and bounding
boxes in one place, because in the current model extraction produces the value,
its confidence, and its location together.

> **Config format 0.6 at a glance**
>
> - `extraction.confidence.{enabled, mode, model, list_batch_size, image, system_prompt, task_prompt, ...}` — confidence scoring (formerly the top-level `assessment` block).
> - `extraction.geometry.{mode, task_prompt_bbox}` — field bounding boxes (formerly `assessment.geometry_mode` / `assessment.ground_geometry_in_ocr`).
> - `hitl.{enabled, confidence_threshold}` — Review Routing: whether documents are held for review, and the confidence threshold (top-level).
> - Existing pre-v0.6 configs are **migrated automatically on read** — no manual edit is required. See [Granular Assessment Retirement](migration-granular-retirement.md).

---

## What to expect

Each point below is stated in full, with its measurement, in the section it links to.

- **Simple mode is the default and the cheaper mode on real-world forms; Advanced
  mode is for long lists.** On the v0.6.16 benchmark, Simple mode returned every row
  through about 400 list rows per section, and above that it returned only part of
  the list on some runs while still reporting `COMPLETED`. Advanced mode returned
  every row at every size measured, up to 66 pages and 3,200 rows
  ([Extraction mode: Simple vs Advanced](#extraction-mode-simple-vs-advanced),
  [Large-Document Guidance](#8-large-document-guidance)).
- **A processing issue does not change a document's status.** Completeness signals
  such as `extraction_rows_below_ocr_estimate`, and schema-validation failures, are
  recorded on the section and shown in the Web UI, and the document still reports
  `COMPLETED`. Up to 29 rows of a list can go missing unreported.
  `extraction.row_shortfall_action: fail` is what makes a materially short list fail
  its section, and it does not cover a list that came back with no rows
  ([Detecting a truncated list](#detecting-a-truncated-list),
  [`fail` does not cover a list that lost every row](#fail-does-not-cover-a-list-that-lost-every-row)).
- **Schema validation reports; it rejects nothing.** It is on by default and free at
  its default `fail_action: warn`, and under none of its three actions is a section
  rejected: the extracted values are still stored
  ([Schema validation](#schema-validation-extractionvalidation)).
- **`integrated` confidence is not the cheap option; only `off` is.** On the Advanced
  path `integrated` was the most expensive configuration measured
  ([Confidence mode: separate vs integrated vs off](#confidence-mode-separate-vs-integrated-vs-off)).
- **The default confidence model rarely flags a field.** With Amazon Nova Lite, a
  threshold in the usual 0.75–0.9 range rarely triggers: on the v0.6.16 benchmark
  grid it scored about 6 of 119,951 confidence leaves below 0.9. Choose the
  confidence model and the threshold together
  ([UI visual feedback](#ui-visual-feedback)).
- **Not every model completes Advanced extraction.** Amazon Nova Lite fails
  mid-stream with an invalid tool-use sequence, no successful Advanced run has been
  measured for Nova Pro, and OpenAI GPT-5.x models are refused there. All three run
  Simple extraction, though both Nova models return about half of a list or less
  above 100 rows
  ([Supported models for agentic extraction](#supported-models-for-agentic-extraction)).
- **A field with no extracted value raises no confidence alert and gets no bounding
  box.** A field the class schema marks required that comes back empty is listed as
  a missing required field instead
  ([Absent values and missing required fields](#absent-values-and-missing-required-fields),
  [The four geometry modes](#the-four-geometry-modes)).
- **A deterministic confidence failure does not fail the document.** The extracted
  data is kept and the section records `assessment_failed_confidence_unavailable`
  ([Large-list batching](#large-list-batching-list_batch_size)).

The next section says which extraction mode and confidence mode to choose. The
reference for each setting follows it, and [Best Practices](#10-best-practices) and
[Troubleshooting](#11-troubleshooting) close the page.

---

## 0. Choosing a configuration (start here)

Two independent choices drive everything below:

1. **Extraction mode** — how values are pulled from the document: **Simple** (one inference) or **Advanced/agentic** (a tool-using agent that can shard, validate, and self-correct).
2. **Confidence mode** — how per-field confidence + bounding boxes are produced: **`separate`** (a dedicated confidence pass), **`integrated`** (confidence rides on the extraction inference), or **`off`**.

They combine freely. The tables below give pros/cons and a recommendation; the rest of the guide is the detail.

### Extraction mode: Simple vs Advanced

| | **Simple** (non-agentic) — *default* | **Advanced** (agentic) |
|---|---|---|
| **How it works** | One Bedrock inference returns the structured result | Strands agent with a structured-output tool; can shard large sections, validate against the schema, and self-correct |
| **Pros** | Cheaper on real-world forms (about half the cost, measured); fewest moving parts; works with every model incl. OpenAI GPT-5.x | Complete on long lists where Simple truncates; guaranteed schema compliance; deterministic **table parsing** for big tables; **sharding** for long docs; model **escalation** on validation failure |
| **Cons** | No built-in validation/retry; a single huge section must fit one inference (context-overflow / read-timeout risk); returns part of a long list on some runs (see the warning below) | More inferences → about twice the per-doc cost on real-world forms (measured); requires a model that reliably emits tool use (no OpenAI GPT-5.x, and not Amazon Nova Lite — see below); still in **preview** |
| **Choose when** | Most documents, including real-world forms; sections whose lists stay under about 400 rows | Sections that can hold **more than about 400 list rows**, very large documents, strict schema-validation needs |

> ⚠️ **Simple mode can return part of a long list and still report `COMPLETED`.** On the v0.6.16 benchmark grid, with the shipped default extraction model (Claude Sonnet 5), Simple mode returned every row of each of the three 400-row, 9-page statements on every run. On the 800-row, 17-page statement it returned the whole list on only **6 of 13** runs and **43 to 201 rows** on the other 7, and every one of those runs reported `COMPLETED` ([config-guidance §5.5](./benchmarking/config-guidance.md#55-recommendations-by-document-profile)). No size between 400 and 800 rows was measured, so **treat about 400 list rows per section (9 pages on those statements) as the Simple-mode limit, and use Advanced mode above it**. In Advanced mode all seven models in that grid returned 800 of 800 rows on every run. The limit also depends on the model: Claude Sonnet 5.5 lost most of a 400-row list on 14 of its 133 runs, and both Amazon Nova models return about half of a list or less above 100 rows ([config-guidance §5.1](./benchmarking/config-guidance.md#51-extraction-model--the-full-grid)). Check completeness, not completion status. When a list comes back with fewer than half the rows the section's OCR tables of the same width show (and those tables hold at least 30 rows), the section carries the `extraction_rows_below_ocr_estimate` processing issue, a warning by default; all 7 short runs above carry it. A smaller loss of 30 or more rows is reported as `extraction_partial_row_shortfall` (up to 29 rows can go missing unreported), and a list with no matching OCR table may be reported by nothing ([Detecting a truncated list](#detecting-a-truncated-list)). [`extraction.row_shortfall_action: fail`](#making-a-materially-incomplete-list-fail-the-section--extractionrow_shortfall_action) makes a section carrying the first of those fail instead, but it can also fail correct extractions of small 2- or 3-property arrays, including the default preset's `Bank-Statement.account_summary`, so check [the shapes it misjudges](#why-fail-is-opt-in-and-what-to-check-before-turning-it-on) first. Read [`minItems` in Simple vs Advanced mode](#minitems-on-a-list-field--a-warning-in-simple-mode-a-hard-floor-in-advanced) before adding a row floor, because the two modes treat it differently.

> **Rule of thumb:** start Simple. Move to Advanced when a section can hold a list of more than about 400 rows (see the warning above), when you hit nested-schema accuracy limits, when you need schema-format validation, or when a section is too large for one inference to hold.

> **What the v0.6.16 benchmark measured about the trade.** The answer depends on whether the documents carry OCR tables. On real labelled forms (RealKIE-FCC-Verified, 20 documents, at the study's control extraction model, Claude Sonnet 4.6) the matched Textract TABLES + `separate` pair scored **0.787 weighted accuracy in Simple mode at $0.1445 per document against 0.771 in Advanced mode at $0.3233**. Four cells running the identical Simple configuration spanned 0.775–0.787, so the accuracy difference is about one draw's noise; the cost difference is not, and Advanced mode was not measurably more accurate on these forms in four consecutive editions ([config-guidance §2c](./benchmarking/config-guidance.md#2c-real-corpus-accuracy-realkie-fcc-verified-omniai-ocr-benchmark)). On table-heavy statements Advanced mode is the cheaper mode as well as the complete one, because the table tool parses the section's OCR tables instead of the agent writing the rows out: at the shipped default (Claude Sonnet 5) it returned 800 of 800 rows on every run of the 17-page statement, and on a 400-row statement it cost **$0.252 against Simple's $0.536**, means of five repeats whose ranges do not overlap ([§4](./benchmarking/config-guidance.md#4-cost-and-its-run-to-run-variation-5-repeats-of-one-400-row-document)). At the control model Advanced mode was the cheaper from 100 rows upward, $0.5289 against $1.6249 at 800 rows ([§3](./benchmarking/config-guidance.md#3-scaling-limits-by-document-size)). The exception is Textract LAYOUT OCR, which produces no Markdown tables for the tool to parse; there Advanced mode cost 1.9× Simple mode on the benchmark grid ([§2a](./benchmarking/config-guidance.md#2a-ocr-backend-extraction-mode-and-confidence-mode)).

### Confidence mode: separate vs integrated vs off

| | **`separate`** — *default* | **`integrated`** | **`off`** |
|---|---|---|---|
| **How it works** | A dedicated confidence inference (Simple: the standalone Assessment step; Advanced: one pass **inside each shard**) | Confidence rides on the extraction inference — no separate pass. **Simple** uses **1S-TopK** (the model returns top-K guesses + probabilities per field); **Advanced** has the agent emit confidence via its tools | No confidence produced |
| **Inferences added** | +1 (Simple) / +1 per shard (Advanced) | 0 (Simple, single-shot) / 0–1 (Advanced) | 0 |
| **Pros** | Can use a **cheaper model** than extraction (default Nova Lite); large lists batched reliably; on the Advanced path, far cheaper than `integrated` (see below) | Fewest inferences; one round-trip on the simple path for scalar-only classes | The only mode that measurably saves money |
| **Cons** | Extra inference(s) → extra latency | On the **Simple** path everything (context + values + all confidence) must fit **one** response → truncation risk on large docs/tables; can't use a separate cheaper model; on the **Advanced** path, the most expensive configuration measured | No confidence → no HITL routing, no UI confidence/threshold signals |
| **Choose when** | **Default for almost everyone** | Simple mode, scalar-only classes, small documents where one inference comfortably holds values **and** confidence, and you want to minimize round-trips. Not on the Advanced path | Confidence genuinely not needed (no HITL, no reliability signal) |

> **Recommended defaults:** **Simple + `separate`** for most workloads; **Advanced + `separate`** for complex or large documents. Reach for `integrated` only on small docs where minimizing inferences matters, and `off` only when you don't consume confidence at all.

> ⚠️ **`integrated` is not the cheap option; only `off` is.** Measured on the v0.6.16 benchmark ([config-guidance §2a](./benchmarking/config-guidance.md#2a-ocr-backend-extraction-mode-and-confidence-mode), [§2.1](./benchmarking/config-guidance.md#21-integrated-confidence-with-simple-mode-list-truncation-fixed-in-v068), [§4](./benchmarking/config-guidance.md#4-cost-and-its-run-to-run-variation-5-repeats-of-one-400-row-document)):
>
> - **Simple mode:** `integrated` cost the same as `separate` ($0.5546 against $0.5592 per document over seven statements at the control model, just below the $0.5592–0.5631 spread of four identically configured cells), because a list-bearing class is scored in the separate pass regardless (see the next note).
> - **Advanced mode:** `integrated` cost more. At the shipped default (Claude Sonnet 5) it was **about 11% dearer** on a 100-row statement ($0.1391 against $0.1250, means of three with overlapping ranges) and $0.386 against $0.252 on a 400-row one, where its confidence work did not land as a separate pass (`assessment_incomplete` on 5 of 5 runs, no Assessment-phase spend). At the control model (Claude Sonnet 4.6) it was **8.6× `separate`** over the seven statements ($2.5889 against $0.3020) and 10.3× on the 400-row one, because the agent overran its output budget emitting inline assessment and retried.
> - **`off`:** $0.3998 against `separate`'s $0.5592 per document over the same seven statements in Simple mode at the control model.

> **Simple + `integrated` uses 1S-TopK.** On the Simple path, `integrated` mode asks the model for its **top-K guesses with probabilities** per field (`G1/P1` … `GK/PK`) in one call; the top guess becomes the value and its probability the confidence. Enumerating alternatives yields better-calibrated, less-overconfident scores than a single value + a single confidence number (Tian et al., *"Just Ask for Calibration"*, EMNLP 2023). The output `result.json` is identical in shape to `separate` mode (same `inference_result` + `explainability_info`), so HITL, evaluation, reporting, and the UI are unchanged, and the standalone Assessment step auto-skips — for scalar-only classes; a list-bearing class is scored separately regardless (see the warning below). A field whose top guess comes back with no usable probability is scored 0.0, so it still raises a confidence alert, and its `confidence_reason` in `result.json` says the 0.0 is a stand-in rather than the model's confidence. The prompt is editable in the UI ("Task prompt (1-Stage TopK extraction + confidence - simple)") / `extraction.task_prompt_extraction_with_confidence_topk`. See the [reference config](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/config_library/unified/realkie-fcc-verified/config-1s-topk-with-ocr-image.yaml) and the [extraction library README](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/extraction/README.md#1s-topk-single-stage-extraction--confidence-simple-mode).

> ⚠️ **Simple + `integrated` is automatically scored in a separate pass for list-bearing classes.** On a class that declares any list field (including every multi-instance class, whose `instances` array is a list), a Simple-mode section ignores `integrated` and runs the standalone Assessment step instead. Because it is the same pass, it costs what `separate` costs: on the v0.6.16 benchmark's 100-row statement the two Simple cells cost **$0.2267 and $0.2359**, one run each, at the shipped default (Claude Sonnet 5; `benchmarks/results/v0.6.16/coresynth__extraction-model-sonnet5/`) and $0.2048 against $0.2049 over three repeats at the control model, Claude Sonnet 4.6 ([config-guidance §2.1](./benchmarking/config-guidance.md#21-integrated-confidence-with-simple-mode-list-truncation-fixed-in-v068)), with every row returned in every run. The single 1S-TopK inference it replaces looked cheaper only because it did less work, and its result was not complete: at v0.6.5, before list-bearing classes were routed to the separate pass, Simple + `integrated` returned **10 of 100 rows** while Simple + `separate` returned 100 of 100 in every repeat. The mechanism is output volume: the TopK envelope costs several guesses *per cell*, so a list that fits comfortably in a plain extraction can exceed what the model will emit in one response, and it stops emitting rows rather than erroring. Two changes reduce it — list cells are asked for a **single** guess (`G1/P1` only) instead of four, and the prompt no longer tells the model to make each guess *"as short as possible"* (which also shortened *values*) — but the single-response limit remains. Scalar-only classes keep the single-inference saving, and Advanced extraction is unchanged (sharding keeps each call small). Two per-class opt-outs keep a list-bearing class on 1S-TopK: its own `x-aws-idp-extraction-task-prompt` (the downgrade works by swapping the prompt, so a user-controlled prompt is never half-applied), or the explicit `x-aws-idp-allow-integrated-lists: true` flag for a class whose lists you have **verified come back complete on your own documents** — the [1S-TopK reference config](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/config_library/unified/realkie-fcc-verified/config-1s-topk-with-ocr-image.yaml) sets it on its `Invoice` class for that reason. Where you see the decision: `idp-cli config-validate` (and the SDK validate operation) warns and names the affected classes — the web UI does **not** validate on save, but its **Preview prompts** dialog shows, per class, that the plain prompt is sent; per section, `metadata.confidence_mode_effective: separate` and the **Processing Flow** in the Processing Report record it. It is deliberately *not* a Processing Issue, because that flag is severity-blind and would badge every document. See [config-guidance](./benchmarking/config-guidance.md) for the measured comparison.

> **Large lists & truncation are handled on every path.** Whichever combination you pick, long list fields are assessed in sequential batches (`list_batch_size`), and if the confidence model truncates a batch at its output-token ceiling the batch is **recursively split until it fits** — so you get complete per-cell coverage without tuning. See [Large-list batching](#large-list-batching-list_batch_size). For documents that are large because of a *very large single section* (not just a long list), prefer **Advanced sharding** — see [Large-Document Guidance](#8-large-document-guidance).

---

## 1. Extraction Configuration

The extraction service supports two modes (see
[§0 Choosing a configuration](#0-choosing-a-configuration-start-here) for
pros/cons and a recommendation):

| Mode | Also called | Default | Best for |
|---|---|---|---|
| **Simple** | non-agentic / traditional | ✅ default | Most documents; single-inference extraction |
| **Advanced** | agentic | opt-in | Complex/nested schemas, strict validation, large documents and big tables (shards extraction **and** confidence assessment) |

### Simple (non-agentic) extraction

Simple extraction sends the system prompt and task prompt to Bedrock in a single
inference and parses the structured (JSON or YAML) response. It is the default
and is a good fit for the majority of documents.

```yaml
extraction:
  agentic:
    enabled: false            # Simple mode (default)
  model: anthropic.claude-haiku-4-5-20251001-v1:0
  temperature: 0.0
  reasoning_effort: low       # reasoning-capable models only (see note below)
```

> **Output tokens:** extraction and the confidence pass by default request the
> selected model's **maximum** output — there is no `max_tokens` config knob for
> them. Bedrock's default-when-omitted truncates, so the client sets it
> explicitly from the per-model limits (seeded from
> `config_library/model_config_limits.yaml` and editable in the web UI under
> **View / Edit Model Limits**); completeness matters more than an output cap
> here. The one exception is a confidence call on Amazon Nova Lite/Micro, which
> requests an *output budget* sized to its rows (see the self-healing note under
> [Large-list batching](#large-list-batching-list_batch_size)) because that model
> was measured looping to its cap. (`classification` / `summarization` keep their
> `max_tokens` knob.)
>
> **Reasoning effort:** for reasoning-capable models — Claude Sonnet 5 / Sonnet
> 5.5 / Sonnet 5.6 / Sonnet 4.6 / Opus 4.5–4.8 / Opus 5 / Opus 5.5 / Opus 5.6 /
> Fable 5 / Haiku 5.5
> (`low`|`medium`|`high`|`xhigh`|`max`), OpenAI
> GPT-5.x (`minimal`|`low`|`medium`|`high`), xAI Grok
> (`none`|`low`|`medium`|`high`|`xhigh`, **not** `max`), and OpenAI GPT-6 Astra
> (`none`|`low`|`medium`|`high`|`xhigh`|`max`, **not** `minimal`) — `reasoning_effort` controls how much
> the model reasons before answering. Extraction **defaults to `low`**, because higher
> effort spends more output tokens. Its effect on extraction accuracy has not been
> measured here: every benchmark cell holds effort at `low`
> ([config-guidance](./benchmarking/config-guidance.md#configuration-axes-measured)).
> If you raise it for reasoning-heavy documents, A/B test it on your own documents.
> Ignored by Nova, Sonnet 4.5, and Haiku **4.5** — note the two Haikus differ here:
> Haiku 5.5 is the first Haiku that accepts effort, and its own default is
> `medium` rather than `high`. Sonnet 5.5's own default is `high`, the ordinary
> one — so "it is a 5.5 model" does not predict the default either. Sonnet 5.6
> and Opus 5.6 default to `medium`, and on both effort is the only thinking
> control, because thinking cannot be turned off.

### Advanced (agentic) extraction

Advanced (agentic) extraction uses the Strands agent framework with tools for
structured output, giving superior accuracy and consistency — especially for
complex documents with nested structures or strict schema requirements. It
**shards** large sections and runs both extraction and confidence assessment
per shard.

> **Preview Status**: Agentic extraction is currently in preview. While it
> demonstrates significant improvements in accuracy and reliability, we
> recommend thorough testing in your specific use case before production
> deployment.

**When to enable agentic extraction** — when you need:

- **Schema Compliance**: Guaranteed adherence to defined data structures
- **Data Validation**: Automatic validation with retry mechanisms
- **Complex Structures**: Proper handling of nested objects and arrays
- **Date Standardization**: Consistent date formatting
- **Self-Correction**: Automatic fixing of extraction errors
- **Production Reliability**: Higher accuracy for business-critical data
- **Extensibility**: Future integration with Model Context Protocol (MCP) servers for advanced validation, enrichment, and external data lookups during extraction

```yaml
extraction:
  mode: advanced   # Advanced mode
  model: us.anthropic.claude-sonnet-5
```

> ⚠️ **`extraction.mode` selects the path; `extraction.agentic.enabled` is derived
> from it.** When `mode` is set, `agentic.enabled` is overwritten to match it
> (`advanced` turns it on, `simple` turns it off). A sparse custom configuration
> that sets only `agentic.enabled: true` is still read as Advanced, because the
> configuration migration pins `mode` from it before merging onto the defaults. A
> **full** configuration is different: it already carries `mode: simple`, so
> editing only `agentic.enabled` to `true` in it leaves the document on the Simple
> path. It is not an error, but `idp-cli config-validate`, `idp-cli config-upload`
> and the SDK's `validate` warn about a true flag that the mode overrides. Set
> `mode: advanced` to choose Advanced extraction.

Schema validation, and escalating the failing fields to a stronger model, are
configured under `extraction.validation`, which applies to Simple and Advanced
extraction alike. Both are described once, under
[Schema validation and model escalation](#schema-validation-and-model-escalation).

#### Supported models for agentic extraction

Agentic extraction requires models with tool-use support:

- **Anthropic Claude Sonnet** models (recommended for optimal performance)
  - `us.anthropic.claude-sonnet-5` — the shipped extraction default
  - `us.anthropic.claude-sonnet-4-6` — best balance of speed and cost
  - `us.anthropic.claude-sonnet-4-5-20250929-v1:0` — still selectable, but an AWS
    Health notice puts it in legacy with end of life on 2027-04-08
- **Anthropic Claude Opus** models (for highest accuracy requirements), e.g.
  `us.anthropic.claude-opus-5`
- **Amazon Nova Pro** (AWS native alternative) — **no successful agentic run has
  been measured for Nova Pro**: its advanced cells in the v0.6.8 sweep hit the same
  mid-stream tool-use failure described below and the grid was abandoned, so it is
  unmeasured on this path rather than known to be incapable. Treat it as unproven
  until a benchmark run completes on it

> **⚠️ Amazon Nova Lite does not complete Advanced (agentic) extraction as
> shipped.** On the agentic path Nova Lite fails mid-stream with Bedrock's
> `modelStreamErrorException: Model produced invalid sequence as part of ToolUse`
> — the model emits a `toolUse` block the protocol rejects. The v0.6.8 benchmark
> refresh logged 247 of these in one three-hour window across 40 shard-runtime log
> streams, all of them `us.amazon.nova-lite-v1:0`
> ([#895](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/895)).
> The failure **reproduces on retry with the same request**, so since v0.6.9 it is
> classified as **deterministic**: the shard fails in seconds with a message naming
> the model and the remedies instead of being retried by the state machine.
>
> **Greedy decoding does not help — that is measured.** The setting AWS's
> [Nova tool-use troubleshooting guide](https://docs.aws.amazon.com/nova/latest/userguide/tools-troubleshooting.html)
> recommends for this error, `temperature: 0` with `topP: 1` and `topK: 1`, left Nova
> Lite's failure rate statistically unchanged, and what triggers the failure is the
> request's shape rather than its size. The measurements, the per-model `topK`
> routing table and why the accelerator has no `topK` option are in
> [Greedy decoding and invalid tool-use sequences](benchmarking/studies/greedy-decoding-tool-use.md).
>
> **Remedies**, in the order worth trying: reduce
> `extraction.agentic.shard_token_budget` / `extraction.agentic.max_pages_per_shard`
> so each call emits less; set `extraction.model` to a model measured on this path
> (Claude Sonnet 5, Sonnet 4.6, Opus 5, OpenAI GPT-6 Astra, xAI Grok 4.6); or use
> `extraction.mode: simple`.
>
> **This is specific to Advanced extraction.** Nova Lite remains fully supported —
> and is the shipped default — for the **confidence-assessment** pass
> (`extraction.confidence`), and it works for **Simple** extraction, which needs no
> tool use in its default configuration (the experimental `forced_tool` path is the
> one exception). See
> [Benchmarking → which models are measured](benchmarking/index.md#which-models-are-actually-measured).

> **⚠️ OpenAI GPT-5.x cannot be used with agentic extraction.** All
> `openai.gpt-5.*` models (`openai.gpt-5.4`, `openai.gpt-5.5`, and GPT-5.6
> Sol/Terra/Luna) run on the `bedrock-mantle` Responses API and do not support
> the Converse-based Strands agent loop. Pairing an OpenAI model with
> **Advanced** extraction — `extraction.mode: advanced`, or, in a configuration
> that sets no `mode`, `extraction.agentic.enabled: true` — is a **hard error** in
> `idp-cli config-validate` and raises at runtime. `mode` wins whenever it is set,
> so `mode: simple` with `agentic.enabled: true` runs Simple extraction and is
> accepted. The same rule covers the **escalation model**
> (`extraction.validation.escalation_model`, or a class's
> `x-aws-idp-extraction-escalation-model`) whenever escalation can run on the
> Advanced path — validation enabled and `fail_action: escalate` — because that
> re-extraction runs through the same agent loop. Under Simple extraction,
> escalation is a plain model call and a GPT-5.x escalation model works. OpenAI
> models are fully supported for **Simple (non-agentic) extraction**. See
> [OpenAI GPT-5.x Models](openai-models.md).

> **✅ xAI Grok CAN be used with agentic extraction.** Grok 4.6
> (`us.xai.grok-4.6`, `global.xai.grok-4.6`) is served on the standard Converse
> API and accepts a `toolConfig` with all three `toolChoice` modes, so the Strands
> agent loop works — so alongside Anthropic Claude and OpenAI GPT-6 Astra it is one
> of the families measured on the Advanced path. Its 500K context also yields a
> larger shard budget (~90K tokens)
> than a 200K-context Claude model (~18K). Note that `temperature` / `top_p` are
> rejected by Grok and silently omitted; tune it with `reasoning_effort`
> (`none`|`low`|`medium`|`high`|`xhigh`) instead. See
> [xAI Grok Models](grok-models.md).

> **✅ OpenAI GPT-6 Astra CAN be used with agentic extraction.** Unlike the
> GPT-5.x models above, Astra (`us.openai.gpt-6-astra`,
> `global.openai.gpt-6-astra`) is served on the standard Converse API and emits a
> `toolUse` block under a forced `toolChoice`, so the Strands agent loop works.
> The agentic gate keys on the **route**, not the vendor prefix — which is why one
> OpenAI model is allowed here and the others are not. Its 1.05M context yields
> the largest shard budget of any model offered. `temperature` / `top_p` are
> rejected and silently omitted; tune it with `reasoning_effort`
> (`none`|`low`|`medium`|`high`|`xhigh`|`max`) instead. Watch cost: Astra is the
> priciest model available, and input above 272K tokens bills at roughly double
> the rate recorded in `pricing.yaml`. See
> [OpenAI Models](openai-models.md#gpt-6-astra-converse).

#### Cost considerations

What agentic extraction costs relative to Simple mode depends on the document and
the OCR. On the v0.6.16 benchmark it cost about half of Simple mode on table-heavy
statements with Textract `TABLES` or BDA OCR, because its table tool parses the OCR
tables instead of the model writing every row out, but 1.9× Simple mode with
Textract `LAYOUT`, which produces no tables to parse
([config-guidance §2a](./benchmarking/config-guidance.md#2a-ocr-backend-extraction-mode-and-confidence-mode),
[§4](./benchmarking/config-guidance.md#4-cost-and-its-run-to-run-variation-5-repeats-of-one-400-row-document)),
and 2.1–2.5× Simple mode on real labelled forms, where it was not more accurate
([§2c](./benchmarking/config-guidance.md#2c-real-corpus-accuracy-realkie-fcc-verified-omniai-ocr-benchmark)).
Validation and correction rounds, tool use and retries are what add cost. Outside
this repository's benchmarks, agentic extraction has been reported to improve
accuracy substantially: Claude Sonnet 3.5 gained over 20% on the
[getomni-ai benchmark](https://getomni.ai/blog/ocr-benchmark). What it is designed to buy:

- **100% schema compliance** vs frequent validation failures
- **Reduced manual review** and correction efforts
- **Automatic caching**: For supported models, prompt caching is enabled automatically, and tool caching on Claude models. On Claude a cached prefix read again within five minutes is billed at a tenth of the input price (a twentieth on Claude Sonnet 5.5, Opus 5.5, Sonnet 5.6 and Opus 5.6), a prefix below the model's minimum is never cached, and a prefix written and not read again costs about 25% more than uncached ([prompt caching study](./benchmarking/studies/prompt-caching.md))

##### Dropping the duplicated schema (`restate_schema_in_system_prompt`)

Agentic extraction sends your class schema **three times** per request: as the
tool's input schema (required by the API), restated as JSON in the system prompt,
and again in the schema-reminder tool. Copies 2 and 3 are byte-identical, so the
system-prompt copy is pure duplication — measured at **2,600 of 6,680 schema
tokens (38%)** on the lending `Payslip` class.

```yaml
extraction:
  agentic:
    restate_schema_in_system_prompt: true   # default; false removes copy 2
```

Left **on by default** deliberately. Restating a schema in prose often improves how
closely a model follows it, so this is a token/adherence trade rather than a free
saving — an agent that drifts from the schema on a list-heavy document returns fewer
rows. No such loss appeared in the 50-run measurement below, but that measurement used
one model and three synthetic documents, so on your own documents judge the result on
**completeness**, not on the token count. The schema-reminder tool is unaffected either
way, so the agent can always ask for the schema again mid-run.

> **What to expect if you turn it off: fewer input tokens, no quality change, and a
> slightly higher bill.** Measured over 50 runs, 25 per arm, on Sonnet 4.6 across
> three synthetic documents
> ([full study](benchmarking/studies/schema-restatement-tokens.md)):
>
> - **Quality: no cost.** `completeness_recall`, `cell_accuracy` and
>   `scalar_accuracy` were 1.000 in every one of the 50 runs in both arms, with no
>   failures and identical `cells_compared`. Both arms sit on the ceiling, so this
>   excludes a degradation affecting more than roughly one run in ten; it cannot show
>   an improvement.
> - **Input tokens: a real saving, on the documents where the agent loop is stable.**
>   −5.2% on a 400-row statement (175,912 → 166,731 input-side tokens, *p* = 1.3 ×
>   10⁻⁸) and −6.7% on a 100-row one (*p* = 0.008), with the arms completely
>   separated. On the third document the point estimate went the other way by +9.5%
>   and was not significant, because that document's turn count varied run to run and
>   each turn re-reads the prefix.
> - **Dollars: not a saving.** Extraction cost's central estimate **rose 7.5%** and
>   total cost 5.3% with the restatement off (neither significant, *p* ≥ 0.13),
>   because extraction **output** tokens rose 17.4% (*p* = 1.2 × 10⁻⁵). The
>   arithmetic is one-sided: the input saving is almost all **cache reads** at a tenth
>   of input price, worth ~$0.007 per document, while the extra output is worth
>   ~$0.039.
>
> So the reason to use this knob is **shard headroom**, not cost. Since
> [#775](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/775)
> the pipeline subtracts the measured prompt overhead (system prompt, rendered schema,
> few-shot text, tool schema, this restatement) when it decides how to shard a
> section, where before the schema text was not counted at all — so the reclaimed
> tokens are real budget. Whether the freed headroom changes a given section's shard
> count depends on it sitting near a boundary, and the page ceiling still closes shards
> regardless.

**Visible in the Prompt Preview.** With Extraction mode **Advanced**, the
**Configuration → Preview prompts → System Prompt** tab ends with the
`Expected Schema:` block this setting controls, and it is included in the token
total — so turning the setting off shows the total drop instead of leaving it
unchanged. One caveat the preview states rather than hides: the real block is
generated from a Pydantic model built from your class (every field gains a
`title`, and every optional field — plus, in Advanced mode, every required
*scalar*, so the agent can leave an unreadable cell `null` rather than invent a
value — an `anyOf` with `{"type": "null"}`), so the browser can only approximate
it from the class schema. Cells the agent left `null` because it could not read them
are counted under `metadata.abstained_fields` (scalar cells only — a whole list
returned as null is a defect, not an abstention) and shown in the **Processing
Report**, regardless of whether schema validation is enabled. Expect the real block to be
**larger** than the preview's — roughly 1.7–2.9x on the shipped lending presets —
which makes the previewed saving a floor, not a ceiling.

> **How agentic uses your configuration:** Agentic extraction automatically
> converts your document class configuration (classes, attributes, descriptions,
> types) into Pydantic models internally. Improving your configuration directly
> improves extraction accuracy. The configuration has no way to supply custom
> Pydantic models (your own validators, types or business logic).

#### Automatic retry handling

Agentic extraction automatically handles throttling and transient errors:

- **Automatic retries**: `invoke_agent_with_retry` retries throttling, timeouts and transient Bedrock errors — including an HTTP 500, 502, 503 or 504 and a bare 429 — with exponential backoff starting at 5 seconds
- **Bounded by time, not attempts**: each sleep is capped (`AGENT_MAX_BACKOFF_SECONDS`), the sleeps together are capped (`AGENT_MAX_TOTAL_BACKOFF_SECONDS`; once spent the ladder stops and re-raises), and no sleep runs past the Lambda deadline. Both caps live in `idp_common.timeout_budget`
- **One layer of retries**: the botocore client's own attempts are pinned to the shard time budget (`BOTOCORE_TOTAL_MAX_ATTEMPTS`), so a stalled request is not retried inside the client where the ladder and the deadline check cannot see it
- **Resumes rather than re-sends**: a retry continues the conversation the failed attempt started, so the prompt is not appended twice and rows already mapped by the table tools are not emitted again
- **Bounded by the Lambda deadline inside the agent loop**: a streamed model call that is still generating when fewer than 30 seconds of the Lambda invocation remain is stopped, and no call is started inside that window, so the agent ends with a retryable error instead of being killed at the function timeout, and Step Functions retries the step. The usage of the model calls completed before the stop is kept, and for sharded extraction it is added to the shard's metering once a later attempt completes the shard. The one call stopped mid-stream has reported no usage yet, so its tokens are not metered
- **Step Functions integration**: If retries are exhausted, the error is propagated to Step Functions for workflow-level retry handling
- **No configuration needed**: Retry logic is transparent

#### Deterministic table parsing

For documents with large tables (bank statements, brokerage holdings,
transaction logs), enable the deterministic **table parsing tool** so the agent
extracts tabular data by parsing Markdown tables directly from OCR — instead of
having the LLM regenerate every row (slow, costly, and error-prone for hundreds
of rows):

```yaml
extraction:
  mode: advanced   # selects the agentic path; agentic.enabled is derived from it
  agentic:
    table_parsing:
      enabled: true                  # give the agent a deterministic parse_table tool
      min_confidence_threshold: 95.0 # OCR-confidence target (Textract only)
      min_parse_success_rate: 0.90   # below this, fall back to LLM extraction
      max_empty_line_gap: 3          # tolerate page-break gaps inside a table
      auto_merge_adjacent_tables: true
      lazy_images: true              # skip pre-loading page images when the table
                                     # parse succeeds (big cost saver; see below)
```

When OCR emits a table with a blank header row and the column labels in the rows
under it, and the table runs over several pages that each start it again (a blank
header row, the Markdown separator row, then the same labels), the parser takes
the label rows as the header instead of returning them as data, so they are not
counted as extra items. Four bounds:

- A page that repeats the labels without its own header and separator rows is part
  of the previous page's table, not a new one, so it does not count as a repeat.

- A one-page table in that shape is parsed as before, since one page cannot tell a
  short all-text data row from a label row.
- The check runs over the text the parser is given, so on the sharded path a shard
  holding a single page of the table is not recovered.
- On the table's first page, a first-column row directly under the labels is read
  as a wrapped label, so a category row there, such as `EQUITIES`, becomes the first
  column's name rather than a row. On later pages it stays a row. The parse warning
  gives the number of rows taken as the header.

> **`lazy_images` (default `true`) — cost optimization for table documents.** When
> a pre-flight table parse succeeds, page images are **not** attached to the
> extraction prompt. The deterministic table tool is text/markdown-driven and never
> reads images, and the agent can still fetch a specific page on demand via the
> `view_image` tool. Because the agentic loop re-sends the prompt on every turn,
> pre-loaded images are re-transmitted repeatedly and dominate cost on multi-page
> documents (and push large documents toward context-window limits). A controlled
> A/B measured no change in list completeness or field accuracy with images off on
> the table path. Set `lazy_images: false` for **image-dependent corpora** where the
> model must see page layout/marks even when a table is present.

> **The agent is told what was already parsed.** The pre-flight parse happens
> before the agent runs, so its instructions gain a `PRE-PARSED TABLE DATA
> AVAILABLE` block: how many tables were found, how many rows in total, the column
> list, what the `--- PAGE N ---` markers mean, and the `parse_table` →
> `map_table_to_schema` → `finalize_table_extraction` sequence — ending with the
> point that `finalize` reads the mapped rows from the agent's own state, so it
> never needs to write the rows out itself. That last part is what keeps output
> tokens (and cost) down: an agent that does not know the rows exist re-emits them
> one by one. Both the single-pass and the **sharded** path send this block; on the
> sharded path each shard agent also gets its own concrete page range, plus a note
> that the table and row totals in the block are for the whole section rather than
> for its own pages — so parsing fewer rows than the total is the correct outcome
> for a shard, not an incomplete one. Sharding is
> the default for any multi-page table document, and until
> [issue #900](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/900)
> its agents were the only ones not receiving the block.

> **`parse_table` reads the OCR itself.** The agent calls `parse_table` without
> passing any text: the tool parses the section's own OCR text (each shard's own
> pages, on the sharded path). So the table is parsed from exactly what OCR
> produced, rather than from a copy the model writes out, which would cost as many
> output tokens as the section holds and need not match the OCR. A copy whose
> repeated page headers differ can turn off the recovery of a blank OCR header row
> and count the header as rows. See the
> [extraction module README](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/lib/idp_common_pkg/idp_common/extraction/README.md#table-parsing-tool).

> **Requires Markdown tables in the OCR output.** Table parsing only engages when
> OCR emits Markdown pipe-tables — i.e. **Amazon Textract with the `TABLES`
> feature enabled** (keep `LAYOUT` + `TABLES` in `ocr.features`), or another OCR
> backend that produces Markdown tables. With plain-text OCR the agent falls back
> to LLM extraction (use sharding, below, for large tables in that case).

#### Scalable extraction for large documents (sharding)

For long or dense documents, agentic extraction **shards** a section's pages into
token- and page-budgeted ranges and extracts them concurrently, then merges the
results (list rows concatenated in page order; scalars resolved first-non-null).
This bounds each agent's context — preventing read-timeout / context-overflow
failures a single huge request would hit — and runs shards in parallel.

How the merge treats each kind of value:

- **List rows** from every shard are kept, in page order, including a row that
  holds a single value, such as a daily row whose date was read and whose
  measurements were not. The rows the merge drops are made-up continuations: rows
  at the end of a shard's list, after a row with at least two values, that hold
  nothing at all or nothing but the next number of a row counter. A real last row
  whose only legible value happens to be that next number is dropped too, so each
  drop is recorded in the section's `metadata.shard_dropped_rows` with the field,
  the shard, its pages, the count and the rows themselves. A row with no values
  anywhere else in a list is kept.
- **Nested objects** merge field by field, with the same rule as a top-level
  scalar, so a shard that returned an object's keys with null values does not
  hide the values a later shard found. Lists inside an object are concatenated in
  page order, so a list that several shards each return in full, such as one
  repeated in a page header, appears once per shard. The phantom-row rule
  above applies to top-level list fields only.
- **Rows several shards each extract: declare a row key.** When shards each
  extract the same record, for example detail pages plus a summary page of the same
  records, the merge cannot tell the rows are one record unless the list says which
  field identifies a row. Set `x-aws-idp-row-key` on a top-level list of objects
  (one field such as `award_number`, or a list of fields; **Row key** in the schema
  editor) and rows with the same key from different shards, compared without regard
  to case or spacing, are merged into one row in the place of the first (a key one
  shard returned more than once is left unmerged, since those may be two real rows): the first non-null value of
  each field wins, lists inside the row are joined, and a different value is
  recorded in `metadata.shard_scalar_conflicts` under `<list>[<key>].<field>`. Each
  merge is recorded in `metadata.shard_merged_rows`, and the per-row confidence
  follows the values kept. A row with an empty key is never merged, and the
  configuration refuses a key naming a field the rows do not declare, or set on a
  list nested inside a row, or on a class that also sets `x-aws-idp-multi-instance`
  (whose wrapper moves the lists inside `instances`); the schema editor blocks Save
  for each of these. A list with
  no row key keeps its rows; when rows from different shards hold the same values
  in at least two fields, nothing they both hold differs, and the fields they share
  cover at least half of the sparser row's values, the section carries an
  `extraction_suspected_duplicate_rows` warning naming the list, and
  `metadata.shard_suspected_duplicate_rows` lists the rows. That check compares a
  row only with rows from other shards that hold one of its values, so its cost
  grows about linearly with the list; a value that more than 50 rows hold (a
  currency, a status) does not by itself bring two rows together, and rows
  identical in every value are found whatever they hold. It stops four minutes
  before the Lambda time limit, which leaves room for the correction pass, and a list it did not finish carries an
  `extraction_duplicate_check_incomplete` note saying how many rows it reached
  ([#3034](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/3034)). A single agent's
  result is not merged, so neither applies to an unsharded section
  ([#2857](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2857)).
- **Conflicts.** When two shards return different non-null values for the same
  field, the value from the earlier pages is kept, because a section normally
  states its value of record where it starts. The other value is recorded in
  `metadata.shard_scalar_conflicts`, named by its dotted path (for example
  `assemblies.bha_1.vibration_feet`).
- **The processing report** shows how many shards ran. Their count and page
  ranges are in `metadata.shard_trace`, and the report's extraction stage reads
  "N shards (concurrent)" for a sharded section and "single agent" otherwise.

> **"Shard," not "chunk."** A *shard* is a non-overlapping page range handed to
> one concurrent extraction agent — the term carries the distributed-systems
> sense of *partitioning for parallelism*. It is intentionally distinct from
> *chunking*, which elsewhere in IDP means overlapping text windows (RAG-style)
> or sequential list sub-batches; shards do not overlap and run in parallel.

```yaml
extraction:
  mode: advanced   # selects the agentic path; agentic.enabled is derived from it
  context_buffer: 0.30            # ONE knob: keep 30% of each model window free ON TOP of the measured prompt overhead (auto-sizes everything below)
  agentic:
    runtime: step_functions       # DEFAULT for agentic: per-shard Lambdas defeat the 900s timeout + resume
    max_concurrent_batches: 10    # >1 enables sharding (upper bound on parallelism & shard count)
    shard_token_budget: 0         # 0 = AUTO-size from the model's context window (minus context_buffer)
    max_pages_per_shard: 5        # page ceiling per shard (timeout-critical; fixed default, not model-derived)
    single_agent_token_limit: 12000  # a section with at most this many OCR tokens goes to ONE agent (0 = always shard)
    single_agent_page_limit: 30      # ...and at most this many pages (0 = no page ceiling)
    correction_pass:
      enabled: false                 # opt-in: one more agent corrects a sharded section's merged result
      model_id: ""                   # empty = the extraction model
```

> ⚠️ **Spell `runtime` exactly, because an unrecognised value silently selects
> the runtime this setting exists to avoid.** The only values that select the
> Step Functions runtime are `step_functions`, `stepfunctions` and `sfn` (case
> and surrounding whitespace do not matter). *Anything* else — `step-functions`
> with a hyphen being the easy mistake — falls through to `in_process` with
> nothing logged and nothing reported by `idp-cli config-validate`. The result is
> every shard running via asyncio inside one Lambda, bounded by its 900-second
> limit, which is the failure `step_functions` is there to prevent. The symptom
> is a timeout on a large section rather than a configuration error, so check
> this value's spelling first. The environment variable `EXTRACTION_RUNTIME` is
> read the same way when the config key is unset.

- **Model-aware auto-sizing (default).** `shard_token_budget: 0` means the per-shard OCR-token budget is derived from the extraction model's context window minus `context_buffer`, minus an output reserve and a flat image reserve of 1,600 tokens per page image one agent may attach, **minus the estimated prompt overhead** for the class (system prompt, the task prompt with the schema rendered in, few-shot text, the tool schema and the Advanced-path restatement; the other agent tool specs are not counted; #775) — a 1M-context model (`:1m`) shards much larger than a 200K one, automatically, and a prompt-heavy class shards smaller instead of failing at the window. The confidence list-batch size is also derived, but from the **confidence** model's *output* cap, the row's width in confidence leaves, the geometry mode and the other fields every batch repeats — **not** from `context_buffer`, which governs only the input-window budgets. The budget is also held under the model's whole input window less the prompt overhead and the page images priced by the model family's own rule (the table under the Simple-mode pre-flight estimate below), logged as `image_window_tokens` (it is in the section's `sizing_plan` metadata, not in the Processing Report panel). At the default `context_buffer` that cap changes nothing for a model the solution lists, whose larger output reserve already leaves the room: a Claude Sonnet 5 section read by one agent with 20 attached pages measured at most 110,296 prompt tokens, 55% of its window. It lowers the budget for a model the solution does not list, such as an application inference profile ARN, which is sized with small fallback limits. The derived sizes, including `prompt_overhead_tokens`, are logged and shown in the **Processing Report**. Non-zero values pin an explicit override.
- **`max_pages_per_shard` is the timeout lever.** It stays a small fixed default (5) rather than model-derived: the 900s Lambda limit is about *sequential agent turns per shard* (wall-clock), not context tokens, so a roomy token budget must not collapse a large doc back into one giant shard. Fewer pages/shard ⇒ fewer turns ⇒ each shard Lambda finishes well under 900s.
- **`single_agent_token_limit` keeps a short section whole (default `12000`).** Sharding gives each agent its own pages only, so a value that depends on two parts of a section, such as a total governed by a rule stated on another page, has no agent that can work it out. With a limit set, a section whose whole OCR text is estimated at no more than that many tokens goes to one agent, within the two page rules below; a longer section is sharded as before. The limit is lowered to the room the extraction model's context window leaves for page text after the output and image reserves, and never above the window less the prompt and the page images at their real cost (the derivation the shard budget uses), so on a 200K-context model such as Claude Sonnet 5 it is a few tens of thousands of tokens at most, while a 1M-context model such as Claude Sonnet 5.5 can take the 150,000 used in the ExtractBench Pro prototype. `0` shards every section as before.

  **What the default rests on.** Measured on the 26-document ExtractBench Pro stratified sample with confidence on, two runs per arm (#2873). Cell accuracy is the share of the evaluator's compared values that match.

  | Arm | Claude Sonnet 5.5 (1M context) | Claude Sonnet 5 (200K context) |
  |---|---|---|
  | Sharded (limit `0`) | 13.6 and 14.3, no document lost | 12.2 and 11.4, no document lost |
  | Limit 150,000 (clamped to 18,400 on Sonnet 5) | 36.2 and 38.1, **2 of 26 documents failed** in each run | 14.3 and 15.1, no document lost |

  The three sections between 7,900 and 10,700 tokens that the clamped limit sent to one agent improved in every run on both models (for example from 0 to between 18 and 40 on a 30-page appeals file), and those documents finished in 150 to 490 seconds. On Sonnet 5.5 the 150,000 limit sent every section to one agent: the accuracy gain was large, but sections from about 30,000 tokens up sometimes ran the extraction Lambda function past its 900-second limit twice, and the document failed. On two synthetic bank statements of 1,600 and 3,200 rows (about 26,000 and 51,000 tokens) one agent and the shards were both exact, but one agent spent about 700 and 750 of the 900 seconds extracting and the longer statement's confidence pass did not finish. The default of 12,000 covers the measured short sections and is below what every selectable model's window leaves. A larger limit on a 1M-context model is worth testing on your own documents; watch for documents that fail with a Lambda timeout. A release before 0.7.1 accepts the setting and ignores it, so rolling back to one is safe.

  **Two page rules.** The limit counts OCR text only, so a long section of scanned pages with poor OCR, or of charts, counts as almost nothing, and the token limit alone would send it and every page image to one agent. Sharding was introduced for that case: each shard sees its own pages' images. So a section within the token limit still goes to shards when either of these holds:

  - It has more pages than `single_agent_page_limit` (default `30`, `0` = no ceiling). The measured sections that gained from one agent had 21 to 30 pages and about 300 to 400 OCR tokens a page (measured: 30 pages at 9,100 tokens and 21 pages at 7,900); 30 pages is six shards of the default `max_pages_per_shard` of 5. No section above 30 pages was measured as one agent within 12,000 tokens, so the ceiling keeps the default from reaching sections nobody measured.
  - More of its pages carry little OCR text (under about 100 tokens, a few lines) than `max_images_per_agent` (default `20`) allows one agent to open as images. One agent may look at only that many different pages, so on a section it has to read largely from the images it would miss the rest, where shards each see their own pages. A section with up to 20 such pages can go to one agent, which can then open each of them.

  A section that the page rules send to shards logs the reason (`Sharding although the OCR text is within single_agent_token_limit`).
- **Advanced defaults to the resumable runtime.** `runtime: step_functions` is now the agentic default: each shard is its own Lambda iteration in a nested Step Functions **Distributed Map**, so a very large section is not bound by the single-Lambda 15-minute limit and Step Functions **retries only the incomplete shards** (completed shards are reused from S3). `in_process` (asyncio within one Lambda) remains available but is still bound by that one Lambda's 900s.
- **Confidence *and* bounding-box grounding are sharded too.** Each shard runs its confidence assessment **and grounds its own rows' bounding boxes against only its own pages** — so both scale per-shard and run concurrently. The final merge only concatenates already-scored, already-grounded rows (plus a fast top-up for any rows the assessment LLM omitted); it does **not** re-assess or re-ground the whole section. This keeps the merge step fast even on very large tables (previously a single full-section grounding sweep over thousands of rows could approach the merge Lambda's 900s limit).
- **Bounding boxes stop at the time limit, the section does not.** On a section one agent extracts, nothing is grounded in advance, so the grounding after the confidence pass matches every value against every page of the section; on thousands of rows over a long section that took minutes (about 170 seconds for 3,000 rows over 100 pages, measured with half the values having no verbatim OCR line), after a confidence pass that may have stopped at its own deadline. Grounding now stops 60 seconds before the invocation's deadline, wherever it runs, so the rest of the section can still be saved. The values it did not reach have no bounding box, and the section carries an `assessment_geometry_deadline_reached` warning saying how many; the stop changes no extracted value or confidence score, so any confidence issue the section also carries (for example `assessment_incomplete` when the confidence pass had stopped first) still applies ([#2957](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2957)).
- **The correction pass (opt-in, off by default).** Sharding leaves no agent that sees the whole section, so a value that depends on two parts of it can come back empty or wrong from every shard. With `correction_pass.enabled: true` (**Correction pass** under **Advanced extraction settings**), a sharded section gets one more agent call after its shards are merged. The agent receives the whole section's OCR text, the class schema, the merged result, the paths the result leaves empty and the conflicts the merge recorded; it may open up to six page images; and it returns corrections only: values inside the existing rows, or the rows of a list the merge left empty. Each correction is checked before it is applied: one whose path is not in the result, one that would replace a non-empty object or list (that is, rewrite or add to a list that has rows), and one that would empty a populated value are rejected, and so is any correction to the multi-instance detection probe, and if the corrected result does not validate against the section's shard transport model every correction is discarded; the full class-schema validation that follows applies to the corrected result as to any other. The values it changed are scored for confidence again by the missing-row and missing-field retry, in either confidence mode; that retry also scores any other row or field the section still has unscored. A changed value the retry cannot score is left without a score, and the section reports it (`assessment_fields_unscored` for a field, `assessment_incomplete` for rows), rather than keeping the score of the value it replaced. `correction_pass.model_id` chooses the model; empty uses the extraction model. A section that one agent extracted is not affected.

  The pass is bounded by the invocation's deadline: it does not start with less than 240 seconds left, and the agent is stopped 150 seconds before the deadline, so validation, grounding and the save still have time. It is skipped, and the merge kept, when its prompt does not fit the model's context window. That is decided for what the pass sends: its prompt, counted at 2.2 times the characters-divided-by-four estimate (correction prompts measured 1.1 to 1.6 times it on Claude Sonnet 5, and dense numeric text 2.1 times), six page images at the model's own image rate, the answer it is expected to give (a base plus an allowance for each empty field and conflict it lists, never more than the model's output cap) and the agent's own instructions, inside the whole window and also inside the share `context_buffer` leaves. Bedrock does not take the requested output from the input window, so the model's full output cap is not booked against it. On Claude Sonnet 5 (200,000 tokens) that leaves room for a prompt of about 56,000 to 61,000 estimated tokens, roughly 220,000 to 240,000 characters of section text, schema and merged result, and on Sonnet 4.6, whose page images cost less, about 65,000 to 69,000; a model with no row in the limits file is sized with the same fallback limits the shard plan uses. A skipped pass logs a warning, and `metadata.correction_pass.reason` gives the prompt's size, the room and what took the rest of the window; a model with a larger window in `correction_pass.model_id` (Sonnet 5's `:1m` variant, for example) holds a section that does not fit. What it did is in the section's `metadata.correction_pass`: `status` (`applied`; `no_corrections`; `rejected`, when the agent proposed corrections and every one broke a rule; `discarded`, when the corrected result failed schema validation; `skipped`, when the pass did not finish for lack of time or room; or `failed`), the counts, the reason, and each applied correction with the value it replaced. On the default Step Functions runtime the merge, and so the pass, runs in an invocation of its own.

  **What it was measured to do.** A prototype of the pass was run outside the stack on the sharded results of two runs of the 26-document ExtractBench Pro stratified sample, Advanced extraction with Claude Sonnet 5.5 and Nova Lite confidence ([#2876](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2876)). Over the 24 multi-shard documents:

  | | Run 1 | Run 2 |
  |---|---|---|
  | Sharded, mean cell accuracy | 14.8 | 15.5 |
  | Sharded + correction pass | 27.4 | 34.6 |
  | Gain, in points | +12.6 | +19.1 |
  | Correction time per document, median (longest) | 72 s (244 s) | 77 s (241 s) |

  The two sharded runs differed by 0.7 points, and no document fell. The pass added about $0.35 to $0.44 a document, 42 to 53% of the sharded run's Bedrock cost. The largest gains were on documents whose values need several parts of the document; the three largest documents moved by 6 points at most, and a document whose shards returned wrong values in rows they did extract did not improve, since the pass fills empty values and settles conflicts rather than re-extracting rows. Two caveats: on three documents the filled values changed how the evaluator aligned list rows, so the corrected result was scored over 0.1 to 3.5% more or fewer values than the sharded one (without those three documents the gains are +14.2 and +21.6); and it is one model on 26 documents. The prototype did not re-score the values it changed, which the built-in pass does, and the built-in pass measured over the same sample gained much less (below).

  **The built-in pass on Claude Sonnet 5, the default extraction model.** Run in-process on eight sections of the same sample that the default plan shards (14 to 51 pages), with Sonnet 5 extracting and correcting (us-west-2, December 2026), the pass ran on six and skipped two, of 34 and 51 pages, whose prompts came to about 65,000 and 79,000 estimated tokens, with the reason recorded. On the six, the Stickler weighted score of the merged result went from a mean of 0.12 to 0.23 with the corrections applied (four sections improved, two were unchanged, none fell); the pass cost $0.17 to $0.73 a section at the prices in `pricing.yaml`, which was 36% to 280% on top of the section's other Bedrock cost, and took 84 to 362 seconds. Its largest request was 85,262 tokens, 43% of the window. Six sections is a small sample: read these figures as showing that the pass runs on the default model, not as its expected gain.

  **The built-in pass over the whole sample.** On a stack deployed from the development build in December 2026, two runs of the same 26-document sample with Claude Sonnet 5.5, Nova Lite confidence and every other setting at its default, the pass changed 12 and 9 of the 20 sections the default plan shards (the prototype counted 24 multi-shard documents because its runs sharded every section; the 12,000-token single-agent default keeps four of those whole). Paired against two runs without it, value F1 on those 20 documents rose by 4.3 points (two standard errors 3.4) and cell accuracy by 3.4 (4.0), for 47% more Bedrock cost over the whole run, and the longest document took about twice as long. That is much less than the prototype gained, and within or at the edge of the run-to-run noise, so leave the pass off unless a measurement on your own documents shows a gain. The runs, and how Simple and Advanced extraction compare on the same sample, are in [Configuration Guidance](benchmarking/config-guidance.md#2d-extractbench-pro-simple-and-advanced-extraction-at-the-shipped-defaults).

See [Large-Document Guidance](#8-large-document-guidance) for choosing between
Simple + separate confidence and Advanced sharding.

---

## 2. Document Classes, Attributes & Prompts

### Document classes and attributes

Specify document classes and the fields to extract from each using JSON Schema
format:

```yaml
classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: Invoice
    x-aws-idp-document-type: Invoice
    type: object
    description: "A billing document listing items/services, quantities, prices, payment terms, and transaction totals"
    properties:
      InvoiceNumber:
        type: string
        description: "The unique identifier for this invoice, typically labeled as 'Invoice #', 'Invoice Number', or similar"
      InvoiceDate:
        type: string
        description: "The date when the invoice was issued, typically labeled as 'Date', 'Invoice Date', or similar"
      DueDate:
        type: string
        description: "The date by which payment is due, typically labeled as 'Due Date', 'Payment Due', or similar"
```

The solution ships predefined attributes for common document types (Invoices,
Forms, Letters, Bank Statements, etc.). You can add or edit attributes through
the Web UI: **Configuration → Extraction Attributes tab → select class → Add New
Attribute** (name, display name, description, optional formatting hints).

### Per-class extraction model override

By default all classes use `extraction.model`. Override on a per-class basis with
`x-aws-idp-extraction-model` — useful when certain document types benefit from a
different model. The override works with both Simple and Advanced modes; classes
without it continue to use the global model.

```yaml
extraction:
  model: us.amazon.nova-pro-v1:0  # Default for most classes

classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: simple-receipt
    x-aws-idp-document-type: simple-receipt
    type: object
    properties:
      total:
        type: string
        description: "Total amount"

  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: complex-financial-form
    x-aws-idp-document-type: complex-financial-form
    x-aws-idp-extraction-model: us.anthropic.claude-sonnet-5  # Override!
    type: object
    properties:
      account_number:
        type: string
        description: "Account number"
```

When active it is logged at INFO level:
`Using per-class extraction model override for 'complex-financial-form': ...`

### Per-class extraction prompt overrides

By default every class uses the global `extraction.system_prompt` and
`extraction.task_prompt`. Override either (or both) per class with:

- **`x-aws-idp-extraction-system-prompt`** — overrides the system prompt for that class.
- **`x-aws-idp-extraction-task-prompt`** — overrides the task prompt for that class.

The system-prompt override applies in **Simple** extraction only. In Advanced mode the
agent uses its own built-in system prompt, so neither `x-aws-idp-extraction-system-prompt`
nor `extraction.system_prompt` is sent; the task-prompt override applies in both modes.

This is useful when individual classes were independently optimized (e.g. via
separate AutoTune runs). Because the pipeline classifies first and extracts
per-class, the extraction step always knows which class it is processing. Classes
without these extensions use the global prompts. The override task prompt
supports the same placeholders: `{DOCUMENT_CLASS}`,
`{ATTRIBUTE_NAMES_AND_DESCRIPTIONS}`, `{FEW_SHOT_EXAMPLES}`, `{DOCUMENT_TEXT}`,
`{DOCUMENT_IMAGE}`, `<<CACHEPOINT>>`.

```yaml
extraction:
  model: us.amazon.nova-pro-v1:0
  system_prompt: "You are a document extraction assistant."
  task_prompt: |
    Extract fields from this {DOCUMENT_CLASS} document:
    {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
    Document text: {DOCUMENT_TEXT}

classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: W2
    x-aws-idp-document-type: W2
    x-aws-idp-extraction-system-prompt: "You are an expert W2 tax form data extractor."
    x-aws-idp-extraction-task-prompt: |
      Extract the following attributes from this {DOCUMENT_CLASS} form:
      {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
      Document text: {DOCUMENT_TEXT}
    type: object
    properties:
      employee_name:
        type: string
        description: "Employee name"
```

A class's `x-aws-idp-extraction-task-prompt` must contain `{DOCUMENT_TEXT}` or
`{DOCUMENT_IMAGE}`, the same rule `extraction.task_prompt` follows, because it
replaces that prompt for the class and without one the class's requests carry no
document content. A placeholder written only inside a `{# ... #}` comment does not
count. `idp-cli config-validate`, the SDK's validate operation and `config-upload`
refuse a configuration that breaks the rule, with an error naming the class. A
configuration that is already stored is not re-validated when it is loaded.

> **Note:** These overrides also compose with
> `extraction.custom_prompt_lambda_arn`. When a custom prompt Lambda is
> configured, the per-class prompts are resolved first and passed to the Lambda
> as defaults. The task content the Lambda returns takes final precedence on
> Simple extraction and on single-pass Advanced sections; the system prompt it
> returns is sent on Simple extraction only, because Advanced uses the agent's
> built-in system prompt. Neither is applied to a sharded Advanced section: the
> Lambda returns content for the whole section, and each shard is built from the
> class prompt (or the configured prompt) and that shard's pages. See
> [Custom prompt generator Lambda](#custom-prompt-generator-lambda).

**Extracting one class from text only.** Page images are attached to an extraction
request only when its task prompt contains `{DOCUMENT_IMAGE}`. A class whose
`x-aws-idp-extraction-task-prompt` leaves the placeholder out is therefore extracted
from the OCR text alone, while classes using a prompt that includes it keep their
images. This holds in Simple mode and in Advanced mode, including every shard of a
sharded section, and an Advanced agent for such a class is not given the
`view_image` tool's page pool either. It is a way to keep long, dense sections
(disclosures, terms and conditions) small while form pages keep the images their
checkboxes, signatures and handwriting need.

The confidence pass (`extraction.confidence.mode: separate`) is a request of its own,
and the extraction prompt does not decide what it carries. It attaches page images
whenever `extraction.confidence.task_prompt` contains `{DOCUMENT_IMAGE}`, which the
shipped prompt does. The images' size depends on the mode: in Simple mode the
standalone Assessment step sizes them from `extraction.confidence.image`, and in
Advanced mode the in-shard pass reuses the extraction images, sized by
`extraction.image`.

Under `extraction.confidence.mode: integrated`, the instruction that asks the model
to report confidence is part of `extraction.task_prompt_extraction_with_confidence`,
and a class task prompt replaces that prompt in full. With LLM-box geometry
(`extraction.geometry.mode: llm` or `llm_grounded`) the replaced prompt also carries
`extraction.geometry.task_prompt_bbox`, so a class prompt that reports confidence
inline must carry the bounding-box instruction too, or that class gets no model boxes:
inline confidence means the Assessment step, whose prompt would have carried it, does
not run. The rest of this paragraph describes Advanced extraction; in Simple mode a
class prompt likewise replaces the 1S-TopK prompt, with no warning. Under the default
`two_step` strategy, a class prompt used with integrated confidence that leaves those
instructions out is not asked for confidence inline, so unless the agent reports it
anyway, the standalone Assessment step scores that class instead, which costs the
second inference integrated mode exists to avoid. To keep the single inference, copy
the `<confidence-assessment>` block of the shipped prompt into the class prompt.
Advanced extraction logs a warning naming the class when its prompt has none, and a
section that then produced no inline confidence is reported as
`confidence_mode_effective: separate` in its metadata and as "separate pass
(downgraded: class prompt)" in the Processing Flow.

### Model and prompt configuration

```yaml
extraction:
  mode: advanced   # Advanced mode: for lists above ~400 rows (see §0)
  model: anthropic.claude-sonnet-4-5-20250929-v1:0
  temperature: 0.0           # Keep low for consistency
  top_p: 0.1
  top_k: 5
  reasoning_effort: low      # reasoning-capable models only; output is always model-max

  system_prompt: |
    You are an expert in extracting structured information from documents.
    Focus on accuracy in identifying key fields based on their descriptions.
    For each field, look for both the field label and the associated value.
    When a field is not present, indicate this explicitly rather than guessing.

  task_prompt: |
    Extract the following fields from this {DOCUMENT_CLASS} document:

    {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}

    <few_shot_examples>
    {FEW_SHOT_EXAMPLES}
    </few_shot_examples>

    <<CACHEPOINT>>

    Here is the document to analyze:
    {DOCUMENT_TEXT}

    Format your response as valid JSON:
    {
      "field_name": "extracted value",
      ...
    }
```

**How prompts apply in each mode.** Both modes read the same `task_prompt`
configuration; `system_prompt` is read in Simple mode only:

- **Simple:** `system_prompt` is the Bedrock system message; `task_prompt` is the user message with document content; the model responds with JSON/YAML text that is parsed. No validation or retry.
- **Advanced (agentic):** the agent's system prompt is its own built-in one, and `system_prompt` (like a class's `x-aws-idp-extraction-system-prompt`) is not sent; `task_prompt` is sent as the user message (text/images as content blocks); the agent returns a validated Pydantic model with automatic retry and self-correction.

You do not need separate prompts for agentic extraction — the better you define
your classes and attributes, the more accurate agentic extraction becomes.

### Skipping extraction for excluded classes

If a document class is marked with `x-aws-idp-exclude-from-processing: true` (see
[Excluding Static Pages in the Classification docs](classification.md#excluding-static-pages-eg-instructions-legal-boilerplate)),
`ExtractionService.process_document_section` short-circuits for any section
classified as that class: **no** prompt is built and **no** LLM call is made. A
small stub `result.json` is written so downstream stages behave exactly as they
would for a real section:

```json
{
  "status": "skipped_excluded_class",
  "stage": "extraction",
  "section_id": "1",
  "classification": "PassportApplicationInstructions",
  "excluded": true,
  "exclusion_reason": "instructions",
  "page_ids": ["1", "2", "3", "4"],
  "message": "Section 1 classified as 'PassportApplicationInstructions' ..."
}
```

`section.extraction_result_uri` is set to the stub URI. The stub is produced by
`idp_common.section_exclusion.build_skipped_stub_result` and written by
`idp_common.section_exclusion.write_skipped_stub`. Confidence assessment also
short-circuits for excluded sections (no LLM call, no additional stub — the
extraction stub is authoritative). See the demo at
`notebooks/usecase-specific-examples/ds11-passport-application/demo.ipynb`.

---

## 2b. Output Correctness: Coercion, Validation & Multi-Instance Sections

Three things happen to an extraction result after the model returns it and before
it is stored. All are configurable under **Configuration → Extraction** in the Web
UI, so any of them can be turned off without a redeploy if it causes trouble.

### Value coercion (`extraction.coercion`)

Repairs type/format mismatches deterministically — **no model call, no cost**:

| Input | Field type | Becomes |
|-------|-----------|---------|
| `"$1,234.00"` | `number` | `1234.0` |
| `"1.234,56"` (European) | `number` | `1234.56` |
| `"12.5%"` | `number` | `12.5` (magnitude preserved, **not** divided by 100) |
| `"03/15/2024"` | `string` + `format: date` | `"2024-03-15"` |
| `"March 15, 1980"` | `string` + `format: date` | `"1980-03-15"` |
| `"Yes"` | `boolean` | `true` |
| `'{"City": "Anytown"}'` (a JSON string) | `object` | `{"City": "Anytown"}` — the one cross-type repair that loses nothing |

Every change is recorded in the section's `metadata.coercion`, so nothing is
silently rewritten and you can audit exactly what was changed and why.

**What it refuses to do.** Anything genuinely ambiguous is left untouched and
recorded as a refusal rather than guessed:

- `"01/02/2024"` — January 2nd or February 1st? (`ambiguous_date`)
- `"03/15/24"` — a 2-digit year cannot be assigned a century (1924 or 2024 matters
  for a date of birth)
- `"2024-03-15T09:00:00Z"` into a `date` field — dropping a time component is data loss
- `"1,234.56"` into an `integer` field — rounding would discard data
- Anything across a type family — never string→object, never a scalar wrapped in an array

If your corpus has a known day/month convention, `date_order: MDY` or `DMY`
resolves the all-numeric ambiguous case. It **never** overrides a value that is
already unambiguous (a `15` cannot be a month whatever you set).

> ⚠️ **The refusal covers coercion, not the pipeline.** `ambiguous_date` only
> engages when the model hands back the **raw string**. If the model normalizes
> the date itself, it picks a day/month order silently — and there is **no
> refusal, no ProcessingIssue, and no `metadata.coercion` entry at all**. The
> guess is indistinguishable from a correct reading.
>
> Measured on a single-page invoice containing `Shipment Date: 03/04/1985`
> extracted into a `format: date` field, ground truth `1985-04-03` (D/M/Y):
>
> | extraction model | coercion | value returned | refusal recorded? |
> |---|---|---|---|
> | `us.anthropic.claude-sonnet-4-6` | off | `1985-03-04` | — |
> | `us.anthropic.claude-sonnet-4-6` | **on** | `1985-03-04` | **none** |
> | `us.amazon.nova-lite-v1:0` | off | `1985-03-04` | — |
> | `us.amazon.nova-lite-v1:0` | **on** | `1985-03-04` | **none** |
>
> Both models resolved the ambiguity to M/D/Y on their own and emitted ISO
> directly, so coercion never saw a string and had nothing to refuse. Note that
> `date_order` does not help here either — it also only applies to values
> coercion actually processes.
>
> **What this means for you.** The property that holds is "*coercion* never
> guesses a day/month order", not "the pipeline never does". For date-of-birth,
> effective-date or any field where a transposed day and month is a correctness
> problem rather than a formatting one, do not treat an unflagged date as
> verified.
>
> **Two mitigations, both free.** Instruct the model in the class or field
> description to return dates **verbatim**, which puts the value back on
> coercion's path and makes the refusal authoritative; and/or set `date_order` to
> your corpus convention so that path resolves rather than refuses. Note the
> order matters — `date_order` alone does nothing here, because a
> pre-normalized ISO value never reaches the code `date_order` governs. If your
> corpus mixes D/M/Y and M/D/Y sources, neither mitigation is sufficient and
> numeric dates need review.
>
> **This is a documented limitation, not planned work** — see
> [#717](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/717)
> for the measurement and the reasoning. Detecting it automatically was
> prototyped and rejected: the check can only fire on evidence that the *document*
> is ambiguous, which on a normal US or EU corpus is a large fraction of all
> dates, so it produced warnings faster than anyone could act on them. It cannot
> tell you which reading is right — only that one was chosen.

> **How much does coercion actually change?** Measured on a live stack: modern
> models (Claude Sonnet 4.6, Nova Lite) already return correctly-typed values for
> scalar fields, so coercion often fires **zero** times and changes nothing. It
> fires substantially on **long repetitive list rows** (81 coercions across
> 100-row transaction lists in one benchmark), where model output drifts. Treat it
> as a **safety net for messy output and non-format-tolerant consumers** — Athena
> column typing, rule validation, API clients — rather than as an accuracy
> improver. It did not move evaluation accuracy in either A/B we ran.

### Oversize page images (`metadata.image_downscale`)

Bedrock rejects a single image over 5 MiB and measures the **base64-encoded**
payload, so a stored page image over **3.75 MiB** — reachable from the shipped
defaults, which preserve original resolution — used to fail the whole document with
`ValidationException: image exceeds 5 MB maximum` at the extraction step
([#778](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/778)). Such a page is now downscaled proportionally to fit (same format
first, JPEG only as a fallback), the reduction is logged, and the section records it
per page under `metadata.image_downscale` (original and final bytes, size and format,
passes, reason). A page that already fits leaves no entry. Set the service's
`image.target_width` / `image.target_height` to keep pages inside the budget if you
would rather control the resolution than have it reduced per request; see
[Image Processing Configuration](./configuration.md#effective-per-image-budget-375-mib-enforced-post-base64).

A page more than 20 times as long as it is wide, which Amazon Nova rejects for its
shape, is padded with white to 19:1 rather than resized, because resizing keeps
the ratio. Its entry's `reason` names the padding, and a `WARNING`
names the page. Confidence assessment pads the same way, so the request is no
longer refused for the page's shape. See
[A page more than 20 times as long as it is wide is padded](./configuration.md#a-page-more-than-20-times-as-long-as-it-is-wide-is-padded).

The same mechanism also applies Bedrock's **many-image** dimension cap: a request
carrying more than 20 image blocks caps every image at **2,000 px** per side, so a
section over 20 pages has its pages downscaled to that before the request goes out
([#994](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/994)).
Each reduced page appears in `metadata.image_downscale` with a `reason` naming the
pixel limit rather than the byte limit.

Simple extraction clamps at **21 pages** — the whole section goes out as one request.
Advanced (agentic) extraction is judged per *request*, not per section, so its
threshold depends on how the pages shard. The agent re-sends its attached pages on
every turn and its `view_image` tool can add a further copy of a page to the same
request, so the figure one agent invocation will carry is doubled. On the **shipped
defaults** (`max_concurrent_batches: 10`, `max_pages_per_shard: 5`) each request
carries few enough pages that the clamp engages only at about **101 pages**; at
`max_concurrent_batches: 5` it is about 51, at 2 about 21, and with sharding off
(`max_concurrent_batches: 1`) it is 11. Because `max_concurrent_batches` caps the
number of shards as well as the parallelism, *raising* it makes each request smaller
and the threshold higher. Classification at packet granularity is affected on the same >20-image rule,
which is why `classification.combined.packet.window_pages` ships at 20.

Whether the clamp costs accuracy depends on the model — on Claude 4.7+, Opus 5,
Opus 5.5 and Sonnet 5 it is about 20% below the resolution they would otherwise use,
on older
Claude models it costs nothing, and it has not been measured against extraction
accuracy either way. See
[A request with more than 20 page images](./configuration.md#a-request-with-more-than-20-page-images-caps-every-image-at-2000-px)
for the full trade-off and how to avoid the clamp.

If Bedrock does reject a request over its images, extraction fails with
`ExtractionImageRejected` and a message naming the image count and the largest
dimension, with the remedy that applies (`extraction.image.target_width` /
`target_height`) rather than shard-budget advice that cannot address it — and it
fails on the first attempt instead of retrying a request that will be rejected
identically every time.

### Schema validation (`extraction.validation`)

Validates the result against the **full class JSON Schema** — most importantly the
`format` keywords (`date`, `email`, `uri`, `uuid`) that type validation alone does
not enforce. Runs on both Simple and Advanced extraction.

`fail_action` decides what happens when validation fails:

| `fail_action` | Behaviour | Extra inference? |
|---|---|---|
| `warn` (default) | Records the outcome and raises an `extraction_validation_failed` **warning** on the section; the data is kept | **No — free** |
| `reject` | Same, but the issue is an **error** and the result is recorded as not parsed, so the section's Processing Report reads `FAILED` | **No — free** |
| `escalate` | Re-extracts **only the failing fields** with `escalation_model`, merged back over the fields that already validated | **Yes** |

Validation is **on by default** precisely because the default action is free: it
turns an otherwise-silent schema violation into something visible at no cost —
the issue reaches the document list's **Processing Issues** column and the
**Processing Report** tab, naming the failing fields and the first few concrete
violations, so you do not have to open the section result JSON.
`escalate` is the opt-in that spends money. Only the failing fields are
re-extracted and only those are merged back, so an over-eager escalation cannot
overwrite fields that already validated; if escalation fails, the original
extraction is kept unchanged.

⚠️ **All three actions are visibility settings — none of them rejects a section.**
`reject` records `parsing_succeeded: false`, which is read by the section's
Processing Report and the UI's **Processing Report** tab and by nothing in the
status path, so the extracted values are still stored and the document still
reports `COMPLETED`. The one extraction setting that turns a detected shortfall into
an outcome is
[`extraction.row_shortfall_action`](#making-a-materially-incomplete-list-fail-the-section--extractionrow_shortfall_action),
which fails the Step Functions execution in either mode. The other thing that can fail
a section over a short list is a schema constraint rather than a setting: in Advanced
mode a `minItems` floor is enforced at the agent's tool boundary, so a section that
cannot reach it fails with no rows kept, while in Simple mode the same floor only adds
a warning (see
[`minItems` in Simple vs Advanced mode](#minitems-on-a-list-field--a-warning-in-simple-mode-a-hard-floor-in-advanced)).

The document editor's **Processing report** dialog shows the validation outcome for a
section beside the rest of its report. The report names the extraction modes
**Standard** (Simple on this page) and **Agentic** (Advanced):

![The document editor's Processing report dialog for a payslip section: extraction outcome, schema validation, the processing path and prompt-cache use](../images/extraction-processing-report.png)

> **Moved in config format 0.7.** This block was `extraction.agentic.validation`. Stored
> configurations are migrated automatically on read — no action required.

#### Schema validation and model escalation

Both extraction modes validate their output against the **full class JSON
Schema** — including `format` keywords (`date`, `email`, `uuid`, …) that
type-checking alone misses — and, on failure, can **escalate the failing fields to a
stronger model**:

```yaml
extraction:
  mode: advanced   # or simple; validation runs in both modes
  validation:                  # sits under `extraction`, not under `extraction.agentic`
    enabled: true
    check_formats: true        # enforce JSON-Schema 'format' (ISO-8601 dates, etc.)
    fail_action: escalate      # warn | escalate | reject
    escalation_model: "us.anthropic.claude-opus-4-8"  # stronger tier; blank = retry same model
    min_population_ratio: 0.5  # advisory: warn if <50% of fields populated (silent-loss guard)
```

> `validation` is a sibling of `agentic`, not a child of it. A config that nests
> it under `extraction.agentic` is relocated on load by the migration chain and
> still works, so an older config needs no edit — but write new configs with the
> nesting above, and move the block when you next touch an older one.

- **`fail_action: escalate`** re-extracts only the failing top-level fields with `escalation_model` and merges them back — far cheaper than human review. The re-extraction replaces the original only if it lost no populated data (a list that had rows must not come back null or shorter; a filled value must not come back null) *and* got better field by field; a result that merely has fewer errors in total is not enough, because nulling a whole 100-row list produces one error where 100 unreadable cells produce 100. The decision and its reason appear in the **Processing Report** as `escalation_kept` / `escalation_decision`. `warn` records the outcome and proceeds; `reject` records the result as not parsed, which makes the section's Processing Report read `FAILED` and raises the issue at error severity — it does not change the section's or the document's outcome, and it does not route the section to human review (HITL routing is driven by `hitl.confidence_threshold`, not by this).
- A per-class override `x-aws-idp-extraction-escalation-model` takes precedence over the global `escalation_model`.
- Under Advanced extraction the escalation model must support the agent loop, so an OpenAI GPT-5.x escalation model is refused by `idp-cli config-validate` there (see [Advanced (agentic) extraction](#advanced-agentic-extraction)). If escalation fails at runtime — the model call raises, or its response cannot be read — the original result is kept and the section's `extraction_validation_failed` issue says the escalation failed and why, rather than that the escalation model failed to resolve the violation.
- **`min_population_ratio`** is an advisory completeness heuristic: it flags suspiciously sparse results (e.g. a table that returned zero rows) without failing extraction.
- Outcomes are recorded per section under `metadata.validation` and `metadata.population_check`, and surfaced in the Web UI **Processing Report** tab.

> **`format: date` caveat.** JSON-Schema `format: date` means ISO-8601
> (`YYYY-MM-DD`). The default extraction prompt asks the model for `MM/DD/YYYY`,
> which will fail format validation — set `check_formats: false` or use a
> `pattern` for non-ISO dates.

### Forced tool use (`extraction.forced_tool`) — experimental, off by default

Coercion and validation repair or report a bad result *after* the fact. Forced
tool use tries to make one shape of bad result impossible in the first place: the
class schema is sent to the model as a **required tool** whose input *is* your
schema, rather than described in prose in the prompt, and the API constrains the
reply to that shape.

```yaml
extraction:
  forced_tool:
    enabled: false             # experimental; measure before turning it on
    fallback_to_prompt: true   # a prose answer still gets parsed (recommended)
```

Applies to **Simple** extraction only — Advanced (agentic) extraction already
sends a tool schema. Configurable under **Configuration → Extraction → Schema
Enforcement (experimental)**.

**Why it is off by default.** Forcing constrains the *structure* of the reply, not
the *accuracy* of the values in it. A model that would have emitted a stray key
may instead emit a worse value that fits the schema, so this is not a free
accuracy win and it is not yet proven on real corpora. Measure completeness and
field accuracy on your own documents before enabling it.

**Bedrock structured outputs** is a separate opt-in, `extraction.structured_output`,
which guarantees the reply's shape on Claude models. It needs no forced tool
choice, so it also works on the four models the forced tool cannot reach, Claude
Sonnet 5.5, Opus 5.5, Sonnet 5.6 and Opus 5.6. See [Schema Enforcement](schema-enforcement.md).

**When it is skipped automatically.** Two different things can make forcing
unavailable, and both fall back to the prompt with the reason recorded — so a
before/after comparison can tell "forcing changed nothing" from "forcing never
ran", which are very different results.

- **The route carries no tool configuration at all**: models reached through a
  custom Lambda hook, and the GPT-5.x (Responses API) route.
- **The model carries a tool configuration but rejects a *forced* choice**:
  **Claude Opus 5.5**, **Claude Sonnet 5.5**, **Claude Opus 5.6** and **Claude
  Sonnet 5.6**. All four answer `toolChoice: auto` with a `toolUse` block and
  return a 400 for `{"any": {}}` and `{"tool": {...}}` (the 5.5 models say
  `tool_choice: type "tool" and "any" are not supported for this model`, the 5.6
  models only `The provided request is not valid`), so the forced tool is not
  available on them and the prose schema is used instead. Bedrock structured
  outputs does not need a forced choice, so it is the schema enforcement that works
  on these four models (see [Schema Enforcement](schema-enforcement.md)).

⚠️ **This is per model id, not per family.** Claude **Sonnet 5** and **Opus 5**
both accept a forced choice, as does **Haiku 5.5** — so switching from Sonnet 5 to
Sonnet 5.5 silently turns the forced tool off, and `metadata.forced_tool.skipped`
is where that shows up. Check it before reading a Sonnet 5 → Sonnet 5.5 comparison
as a model difference.

**A fixed failure to know about.** Before this fix, a *group* attribute whose name
contains a space (`Account Holder Address` — normal in human-authored classes,
including the shipped `bank-statement-sample`) came back from Claude Sonnet 5 as a
JSON **string** rather than an object, so every section carrying it failed
validation: the schema's `$defs` entry kept its spaced name and Sonnet 5 did not
resolve the `$ref` pointer to it. Definition names are now made wire-safe like
property names, the pointers are rewritten, and a group the model still returns as
a JSON string is parsed while its field names are restored — so the stored result
carries the names you authored, not the wire spellings. The name map follows each
`$ref` to its definition, so this holds for a class with several groups (the shipped
lending package has three) and never restores one group's names against another's.
A `$ref` to a shared *string* definition (an enum factored into `$defs`) is treated as
a string, so JSON-looking text in it is left alone. If you measured forcing before and
saw every section invalid, that was this ([#783](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/783)).

**What gets recorded.** Each section's `metadata.forced_tool` holds `requested`,
`honored` (the model can accept a tool configuration and still answer in prose),
`renamed_properties`, `renamed_definitions`, and `skipped` with a reason where
applicable. `honored` is
the number to look at first: forcing that is not honored has not been tested.

**Visible in the Prompt Preview.** With Extraction mode **Simple** and this
setting on, **Configuration → Preview prompts** gains a **Tool Schema** tab showing
the exact `toolSpec` — tool name, tool description, and input schema — and its
tokens are added to the previewed total, so the cost of turning enforcement on is
no longer invisible. The tab shows property names **as you authored them** and
says so, because the wire-safe rewriting below is reversed in the stored result;
the token estimate is taken from the compact form actually serialized onto the
request, not from the indentation added for readability.

> **Field names with spaces are handled.** Bedrock restricts top-level tool
> property names to `^[a-zA-Z0-9_.-]{1,64}$`, which several shipped configuration
> presets violate (`"Invoice Number"`). Such names are rewritten to a wire-safe
> form for the request and restored to exactly what you authored in the stored
> result — you never see the sanitized names, and no configuration change is
> needed.

`fallback_to_prompt: false` turns an unhonored force into a **parse failure**
instead of falling back. That loses data by design and exists only to measure how
often forcing is actually honored; leave it on in production.

### Several records in one section (`instance_count`)

Classification splits a document into sections by *class*. When a packet concatenates
several records of the **same** type with no separator, there is no type change to
split on, so they land in one section — and extraction, whose class schema
describes one record, may return only the first record.

Each section now reports an **instance count**. In the Sections panel it is shown
only when there is something to say — a badge beside the section's class when the
count exceeds 1, hoverable for detail. A normal single-instance section shows just
its class name; so does a section whose count was never determined (older
documents, or extraction that failed before producing a result). The raw value is
on the API as `Section.InstanceCount` either way.

If a class's schema is **already modelled as a packet of records** (one top-level
array, one element per record), name that array so the count can be derived:

```yaml
classes:
  - $id: patient_packet
    type: object
    x-aws-idp-instance-array: records   # each element is one record
    properties:
      records:
        type: array
        items:
          type: object
          properties:
            patient_name: { type: string }
```

This changes nothing about extraction output — it only tells the pipeline which
existing array is the instance axis — so it is safe to add to a working config.

If the model returns a JSON **array** for a single-record schema, every record is
now preserved (the first becomes the section result, the rest are recorded in
`metadata.recovered_instances`) and the section is flagged for review rather than
failed.

#### When the model returns a single record for a multi-record section

The hard case is the model returning a **single object** for a several-record
section. Only that one record exists in the response, so nothing can recover the
others — and until recently nothing reported it either: the section was `SUCCESS`,
the document `COMPLETED`, `ProcessingIssueCount` was `0`, and the instance count
was `1`. One record out of three, silently.

Extraction now asks the model, in the **same inference**, how many separate
records (instances) of the class the supplied pages contain. When that answer exceeds the
number of records in the result, the section raises
`extraction_multi_instance_suspected` (severity **warning**) naming both numbers,
reports the model's count as the section's instance count, and emits a
`MultiInstanceSectionsSuspected` CloudWatch metric. The badge in the Sections
panel says the records are *missing*, not that they were extracted, and its
popover says how many were: "only the first" when the result holds one record,
"2 of the 4" when it holds two. A section processed before the extracted count
reached the API keeps the "only the first" wording.

```yaml
extraction:
  multi_instance_detection:
    enabled: true    # OFF by default — turn it on for multi-record corpora
    question: ""     # blank = the shipped wording; supports {DOCUMENT_CLASS}
```

The question is editable, like every other prompt in the system — it is sent as the
description of the auxiliary property. **Two clauses are load-bearing** and should
survive any edit: *"do not count pages, sections or repeated headers"* (without it,
a document carrying an identical banner on each of four pages reads as four
records) and *"DIAGNOSTIC METADATA, not extracted document data"* (so the model
does not treat the field as something to extract from the page).

- **Detection only.** It never changes the extracted data, never fails a section,
  and never turns on a schema flag for you. Fixing the loss is
  `x-aws-idp-multi-instance` (below) or splitting the section.
- **OFF by default — but it is very good at its job.** Measured on two real
  labeled corpora, 80 paired Test Studio runs (same documents both sides, only the
  toggle differing):

  | on 40 real bank-check images, against committed ground truth | |
  |---|---|
  | multi-check images found | **18 of 18** |
  | false alarms on the 22 single-check images | **0** |
  | precision / recall | **1.000 / 1.000** |
  | count reported *exactly* right | **18 of 18** (2 to 8 checks) |
  | token cost | input **+1.8%**, output **−0.5%** |

  It found every multi-check sheet and counted it correctly. **But be precise about
  what those 18 flags mean** — they are a *configuration* finding on this corpus, not
  averted data loss. The extracted rows were counted afterwards: **0 checks missing
  in either arm**. `BANK_CHECK`'s schema is a single `checks` array, so the class
  already models several checks per sheet and nothing was collapsing. What detection
  correctly spotted is that the class never declares its instance axis, so the
  section reports 1 instance for a sheet holding 6 checks — fixed for free with
  `x-aws-idp-instance-array: checks`, no schema change and no baseline migration.

  The distinction matters, because "probe says 6, section says 1" **cannot by itself
  tell you whether records were lost**: `instance_count` is 1 for any class with no
  declared instance axis, whether the records are missing or sitting inside a
  declared array. When detection fires, check the extracted data before concluding
  anything was dropped.

- **Why it is off anyway.** On a corpus with *no* multi-record documents to find, it
  is pure cost: `RealKIE-FCC-Verified` lost about **1.3 accuracy points** with it on
  (0.7678 → 0.7552; worse on 14 of 40 documents, better on 1, sign test
  **p = 0.001**), spread diffusely over four attributes rather than any single
  failure mode. A default has to be safe for the deployment that gets no benefit,
  so the default is off.

- **So: turn it on when a section can hold several records of one class *and the
  class schema describes only one*.** That combination is what loses records; either
  half alone does not. Leave it off otherwise. It is per configuration profile, so a
  multi-record corpus can have it while the rest of your deployment does not.

- **Two uses, and only one is a setting.** As a **diagnostic**, turn it on once, act
  on what it names, turn it off — that is how the `BANK_CHECK` misconfiguration
  above was found. As a **standing guard**, leave it on where a corpus genuinely
  keeps producing merged same-class sections and you want a warning on each one.

### Multi-instance sections (`x-aws-idp-multi-instance`)

Detection tells you records were lost. This **extracts all of them**.

Set `x-aws-idp-multi-instance: true` on a class and its *effective* schema becomes
a list of that class:

```yaml
classes:
  - $id: Pay-Statement
    type: object
    x-aws-idp-multi-instance: true      # <- the only change
    properties:
      CheckNumber: { type: string }
      NetPay:      { type: string }
```

Extraction then requests, and `inference_result` then holds:

```json
{"instances": [
  {"CheckNumber": "77310468", "NetPay": "4,104.59"},
  {"CheckNumber": "77298351", "NetPay": "4,657.95"},
  {"CheckNumber": "77284207", "NetPay": "16,487.56"}
]}
```

You keep authoring the class as **one record** — the wrapper is synthesized, so
you do not degrade a single-record schema by hand.

In the web UI both modes are one control, under **Configuration → Document
Schema →** the class:

> **Records per section**
> - ( ) One record — *the normal case; nothing changes*
> - ( ) Several — this class already lists them → **Record array:** `records ▾`
> - ( ) Several — wrap my single-record class → `instances[ ] → <Class> → { … }`

The two modes are alternatives, so they are one question with three answers rather
than two separate toggles. The record-array picker appears only in the middle
branch, and the shape preview and the baseline-migration warning appear only in the
last one.

**Opt-in per class, never automatic.** Auto-detecting the shape would make every
single-instance section pay for an extra nesting level and would move the
detection problem one stage later. Nothing changes for a class that does not set
the flag.

Two things that used to be gaps are now closed:

- **Discovery suggests it — and never sets it.** When the sample Discovery
  analyzes appears to hold several records of the discovered class, the model is
  asked for a diagnostic count (the same question as the #753 probe, "count
  documents, not pages") and the job carries a suggestion: the job details page
  shows *"This sample appears to contain N 'X' records"* with a one-click
  **Enable several records per section** action, the alternative (section
  splitting) named alongside so the ambiguity is your call. The class setting is
  never changed silently, because the shape change invalidates baselines
  (GitHub #765). See [Discovery](discovery.md#samples-that-hold-several-records-of-one-class).
- **Re-running Discovery on a class keeps the flag** — along with every other
  class-level `x-aws-idp-*` setting; the merge carries authored settings forward
  (GitHub #764), and the suggestion above says so when the flag is already on.

#### Designate or Synthesize?

The two keys are mutually exclusive (config validation rejects both on one class)
and answer opposite questions:

| Your class describes… | Key | Schema change | Downstream impact |
|---|---|---|---|
| **one record** (the normal case) | `x-aws-idp-multi-instance: true` | wrapper synthesized | shape of `inference_result` changes — **migrate baselines** |
| **a packet that already holds an array of records** | `x-aws-idp-instance-array: <property>` | none | none |

If you already hand-authored a `List of DocTypeX` class, stay on
`x-aws-idp-instance-array` — it costs nothing and changes nothing. Migrating to
Synthesize mode is optional; the payoff is correctly-keyed per-instance
confidence, Hungarian record matching in evaluation, and a per-attribute (rather
than one-giant-attribute) evaluation report.

> **An internal list is not a reason to avoid this.** An invoice class with
> `line_items[]` is a *single-instance* class with an internal list.
> `x-aws-idp-multi-instance: true` on it is correct and gives
> `instances[i].line_items[j]` — three invoices in one section. Configuration
> validation only *warns* when a class's top level is nothing but one record
> array, because that is the case that would double-wrap.

#### ⚠ Evaluation baselines must be migrated

This is the one part of the feature that can break a working deployment.
Evaluation compares a prediction against a stored baseline **of the same shape**.
A wrapped prediction against a flat baseline scores every field as
missing-on-one-side, so the class's accuracy collapses to ~0 — measured live: a
correctly-migrated baseline scored **1.000** on the same document where a flat one
scored **0.000**.

Evaluation now logs a warning naming the class and the exact migration command when
it sees the two shapes disagree, in either direction — so it is no longer *silent*.
But the warning is in the evaluation Lambda's log, not on the report, and the score
is still 0: treat it as a safety net, not a substitute for migrating.

Migrate in the same change as the flag:

```bash
# Dry run (default — nothing is written)
python3 scripts/migrate_multi_instance_baselines.py --stack-name MyStack

# Apply, keeping a copy of each original
python3 scripts/migrate_multi_instance_baselines.py --stack-name MyStack \
    --apply --backup-suffix .pre-multi-instance

# Rolling the flag back off again
python3 scripts/migrate_multi_instance_baselines.py --stack-name MyStack \
    --direction unwrap --apply
```

The script is idempotent (safe to re-run after an interruption), touches only
classes that set the flag, and refuses to flatten a multi-record baseline on
rollback because that would discard ground truth you authored.

**It migrates shape, not content.** Wrapping a one-record baseline gives
`instances` of length 1. If the document really contains three records — which is
the reason you turned the flag on — the other two were never in the baseline,
because the old pipeline could not extract them. You have to add them, or
evaluation will score the newly-found records as false positives. The script
lists every document it touched so that work is visible.

#### What else changes

| Area | With the flag on |
|---|---|
| Confidence | keyed `instances[i].Field`; each record scored independently |
| HITL review | alert labels become `instances[i].Field` — correct, but review task labels change |
| Reporting / Athena | **one row per record (instance)**, not per section, with a new `record_index` column. Existing column names are unchanged, so existing queries keep working — but `(document_id, section_id)` is no longer unique |
| Analytics agent | told about `record_index` for flagged classes |
| Z3 rules | address a record explicitly: `…inference_result.instances[0].NetPay`. A rule whose path no longer resolves logs what to write instead — a miss otherwise reads as "optional parameter absent" and the rule quietly stops firing |
| Public SDK | `fields` is unchanged (the raw shape), plus a new `instances` list; `confidence` now walks lists and groups |
| Blueprint mode | not applicable — this is a pipeline-mode (`use_aws_blueprints: false`) feature |
| Advanced (agentic) extraction | the wrapper applies; the #753 detection probe runs on both routes. A section one agent reads reports that agent's count. On a **sharded** section each shard counts the records on its own pages and the section reports the **largest** count as a lower bound: the warning says "at least N", and the section metadata adds `instance_probe_lower_bound: true` and the per-shard counts under `instance_probe_shards` (#772). The popover behind the record-count badge in the Document Sections table says "at least N" too, from the issue's `lowerBound` field in the API |

#### What DEGRADES with the flag on — read this before turning it on

The wrapper moves every one of your properties one level down, and three checks
walk only the **top level** of a class schema. None of them is a correctness bug,
but all three quietly stop doing anything for a flagged class:

| Check | What stops applying |
|---|---|
| BLANK vs MISSING field handling (`x-aws-idp-source-page-types`) | Nothing at the top level carries it any more, so the distinction is not applied at all for a flagged class. |
| "a declared list came back empty" (`extraction_incomplete`) | The only top-level array is now `instances`, so an **inner** list of a record coming back empty no longer raises it — and that is the largest silent-data-loss shape this pipeline has. |
| Confidence-prompt property descriptions | The prompt builder descends one level under an array, so a nested group or list *inside* a record loses its sub-field descriptions. |
| Evaluation report granularity | The per-attribute breakdown becomes **one** attribute (`instances`) carrying every field's rows, instead of one per field. Every row is still there and still drillable — only the grouping is coarser. |

Two more things to know:

- **Few-shot examples are not rewritten.** `x-aws-idp-examples` prompts are
  hand-authored text. If yours show a flat record they now contradict the requested
  `{"instances": […]}` shape — and a flat answer is salvaged as exactly **one**
  instance, so the loss looks like success. Re-author them wrapped. Configuration
  validation warns when a flagged class carries examples.
- **The prompt preview (Preview prompts) shows the un-transformed schema**, and says so — for both
  the wrapper and the detection probe. The preview is
  built in the browser from the class schema as stored, so for a flagged class the
  prompt it renders is not the one the pipeline sends; it now carries a warning to
  that effect rather than quietly misleading you. (It also omits the detection
  probe when that is on.) The section's stored metadata is the authoritative record
  of what was sent. Duplicating the transform in TypeScript was considered and
  rejected: two implementations that must stay in sync are a worse liability than
  one documented divergence.

## 3. Confidence Assessment

Confidence assessment produces a per-field confidence score (0.0–1.0) and an
explanatory reason for each extracted attribute, so you can gauge the reliability
of automated extractions and route uncertain fields to human review. In v0.6 it
is configured under `extraction.confidence`.

### Key features

- **Per-attribute scoring**: Individual confidence scores for each field, recursively for nested groups and list items. When the model answers a group with a list, the list is read as the group if its shape says which field each entry is for (entries keyed by the group's fields, or one entry per field in schema order when no two fields have the same shape); a list it cannot read leaves the field unscored, so the missing-field retry asks again, and the section reports it as `assessment_fields_unscored` if that fails too ([#3035](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/3035)). To keep responses compact, the default prompts ask the model to include a `confidence_reason` **only for lower-confidence leaves (below 0.9)** — a high-confidence value emits just `{"confidence": <score>}`. This cuts assessment output tokens substantially (output tokens dominate assessment cost) without affecting the scores or thresholds. Widen or remove the threshold in the confidence `task_prompt` if you want a reason on every field.
- **Multimodal analysis**: Optionally combines OCR text with document images.
- **Token-optimized**: Uses condensed OCR text confidence data, which is smaller than the full OCR results it is derived from.
- **Large-list batching**: Long list fields (hundreds of rows) are automatically assessed in sequential batches (`list_batch_size`) so every row is scored — see below.
- **UI integration**: Results appear in the web interface with color-coded confidence indicators and (with geometry) bounding-box overlays.

### The three confidence modes

`extraction.confidence.mode` controls *where* per-field confidence and bounding
boxes are produced. For **pros/cons and a recommendation**, see
[§0 Choosing a configuration](#0-choosing-a-configuration-start-here); the table
below is the mechanical reference for *where each combination runs*:

| `confidence.mode` | Extraction mode | Where confidence runs | Standalone Assessment step |
|---|---|---|---|
| `separate` (default) | Simple (non-agentic) | the standalone Assessment step | runs |
| `separate` | Advanced (agentic) | a second inference **inside each extraction shard** | bypassed (skip) |
| `integrated` | Simple (non-agentic) | the single extraction inference itself, in one pass | bypassed (skip) |
| `integrated` | Advanced (agentic) | within the extraction agent's turn (see strategy note) | bypassed (skip) |
| `off` | (any) | nowhere (`enabled: false` is equivalent) | bypassed |

```yaml
extraction:
  confidence:
    enabled: true             # false disables confidence entirely (zero LLM cost)
    mode: separate            # off | separate (default) | integrated
    model: us.amazon.nova-lite-v1:0   # default; far cheaper for the confidence pass
    temperature: 0.0
    top_k: 5
    top_p: 0.1
    reasoning_effort: low     # only used if a reasoning-capable model is selected here
    list_batch_size: 25       # rows per assessment batch for large lists
    system_prompt: |
      You are an expert document analyst specializing in assessing the confidence
      and accuracy of document extraction results.
    task_prompt: |
      # ... see prompt placeholders below
```

> ⚠️ **`extraction.confidence.model` is not covered by the model-id check.**
> `idp-cli config-validate` verifies the model named in `ocr.model_id`,
> `classification`'s model fields, `extraction.model` and
> `summarization.model` — it rejects a typo there, and a model that has reached
> end of life. `extraction.confidence.model` is outside that set, and so are
> `extraction.confidence.escalation_model` and
> `extraction.validation.escalation_model`. A typo or a retired model id in any
> of the three is reported as valid, and surfaces only at run time as a Bedrock
> `ValidationException` on every document that reaches the pass concerned. Check
> these values by hand against `config_library/pricing.yaml` when you change
> them.

**Scoring with a decision model.** `extraction.confidence.method` is `llm`
(the default, the pass described above) or `decision_model`, which asks a deployed
decision model one yes/no question per extracted value and takes the confidence
from its answer distribution. It needs `mode: separate` — under `integrated` the
extraction call scores its own values and no confidence pass runs, so the
combination is refused — and an `extraction.confidence.decision_model.endpoint`.
Because a decision model returns no bounding boxes, it also refuses
`extraction.geometry.mode` `llm` and `llm_grounded`; use `ocr_only` (the default).
Setup, the text window and cost are in
[Decision Models](decision-models.md#3-or-use-it-for-extraction-confidence).

**Behavior when disabled** (`enabled: false` or `mode: off`): the assessment
Lambda is still invoked (minimal overhead) but returns immediately with logging
"Assessment is disabled via configuration" — no LLM calls, no S3 operations.
Defaults to enabled when the property is missing.

> **Migration note:** The previous `IsAssessmentEnabled` CloudFormation parameter
> has been removed in favor of this configuration-based control.

### Running confidence inside extraction (in-shard / integrated)

Confidence does not have to run as a separate downstream step:

- **`separate` on the agentic path** runs a second inference **inside each extraction shard** (over that shard's pages and extracted values) and collates on merge — per-field, page-ordered for list items, first-shard-wins for scalars — then grounds once in OCR geometry over the whole section. This reuses the *same* `AssessmentService.assess_results` core and `ground_assessment_geometry` the standalone step uses, so the `explainability_info` output is identical; only the execution location differs. A single post-merge assessment would re-introduce exactly the context-window pressure sharding removes, hence per-shard.
- **`integrated` on the simple path** is a true single inference: one Bedrock call returns values **and** confidence together. The prompt asks for a `{"extraction": {...}, "confidence": {...}}` envelope; the service splits that (values → `inference_result`, confidence → `explainability_info` after threshold-enrichment + OCR grounding), so the standalone Assessment step auto-skips (the single-inference cost win). For robustness the split also recognizes a `field_assessment` (or `confidence`) **sibling** key placed next to the extracted fields — a shape some models emit — and lifts it the same way (and strips it from `inference_result` so it never leaks). Only a genuinely flat response with no recognizable confidence falls back to the standalone step. Best for **smaller documents** where the whole section fits one inference; for large docs prefer agentic or `separate`. Any list rows the single inference leaves unscored are retried (missing rows only, bounded) so large-list coverage still reaches 100%.
- **`integrated` on the agentic path** produces confidence within the agent's turn. Because extraction is delivered through a tool call, a hidden experimental setting `extraction.agentic.integrated_confidence_strategy` controls how confidence is produced. It is **deliberately not exposed in the config UI**; set it via `idp-cli config-upload` on a throwaway configuration profile to A/B the trade-off. Both values yield identical `explainability_info`:
  - **`two_step`** *(default)*: the agent extracts, then calls `provide_field_assessment` in a **follow-up inference** — a dedicated reflection pass over finalized values (often better-calibrated). ~3 inferences: extract → assess → close.
  - **`single_shot`**: the agent emits values **and** per-field confidence in **one combined tool call**, saving the middle inference. ~2 inferences. Multi-step (patched) extractions may still call `provide_field_assessment` once at the end so every row is assessed (unassessed rows padded with neutral `confidence: null`).

  Both reuse the same prompt cache, so the saving from `single_shot` is one fewer inference, not a change in cached-token economics.

**Automatic bypass of the standalone step.** When extraction has already written
`explainability_info` to the section result, the Assessment Lambda's *intelligent
skip* detects it and returns immediately without a second LLM call — no duplicate
cost and **no state-machine change is required**. The document status stays
`EXTRACTING` while in-shard assessment runs.

### Prompt placeholders

The confidence prompts support the following placeholders:

| Placeholder | Description |
|-------------|-------------|
| `{DOCUMENT_CLASS}` | The classified document type |
| `{EXTRACTION_RESULTS}` | JSON string of extraction results to assess |
| `{ATTRIBUTE_NAMES_AND_DESCRIPTIONS}` | Formatted list of attribute names and descriptions |
| `{DOCUMENT_TEXT}` | OCR text (markdown) of the section's pages |
| `{OCR_TEXT_CONFIDENCE}` | Condensed OCR confidence data (smaller than the full OCR results) |
| `{DOCUMENT_IMAGE}` | **Optional** — inserts document images at the specified position (see [Image Placement](#7-image-placement-cachepoint-output-formats--few-shot)) |

A representative confidence `task_prompt` requesting scores (and geometry, when
using an LLM geometry mode — see §4):

```yaml
extraction:
  confidence:
    task_prompt: |
      <background>
      You are an expert document analysis assessment system. Evaluate the
      confidence of extraction results for a document of class {DOCUMENT_CLASS}.
      </background>

      <assessment-guidelines>
      For each attribute, provide:
      - A confidence score between 0.0 and 1.0 where:
         - 1.0 = Very high confidence, clear and unambiguous evidence
         - 0.8-0.9 = High confidence, strong evidence with minor uncertainty
         - 0.6-0.7 = Medium confidence, reasonable evidence but some ambiguity
         - 0.4-0.5 = Low confidence, weak or unclear evidence
         - 0.0-0.3 = Very low confidence, little to no supporting evidence
      - A clear explanation of the confidence reasoning
      </assessment-guidelines>

      <<CACHEPOINT>>

      <document-image>
      {DOCUMENT_IMAGE}
      </document-image>

      <ocr-text-confidence-results>
      {OCR_TEXT_CONFIDENCE}
      </ocr-text-confidence-results>

      <<CACHEPOINT>>

      <attributes-definitions>
      {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
      </attributes-definitions>

      <extraction-results>
      {EXTRACTION_RESULTS}
      </extraction-results>

      Provide confidence assessments in JSON format. Include "confidence_reason"
      only when confidence is below 0.9:
      {
        "high_confidence_attr": { "confidence": 0.97 },
        "uncertain_attr": {
          "confidence": 0.72,
          "confidence_reason": "faint text, partial OCR match"
        }
      }
```

### Large-list batching (`list_batch_size`)

For documents with large lists (bank statements with hundreds of transactions,
line-item tables, brokerage holdings), a single confidence inference over the
whole section under-enumerates or omits the list, leaving most rows unassessed.
**Every confidence path batches large lists automatically** — the standalone
Assessment step (Simple + `separate`), the in-shard pass (Advanced + `separate`),
and the inline-confidence retry (`integrated`) all share one implementation:

1. It slices the largest list field into `extraction.confidence.list_batch_size`
   chunks (default **25**).
2. Each chunk is assessed **sequentially**, sharing the scalars/context.
3. The concatenated per-row assessments are **reconciled** so **every** list cell
   receives its own confidence and (in an OCR-backed geometry mode) its own
   bounding box.

So large lists are handled with no extra configuration regardless of the
Simple/Advanced or separate/integrated choice. The one knob is `list_batch_size`,
and it is a **ceiling**: the size actually used is derived per list from the
confidence model's output cap, the row's width in confidence leaves, the geometry mode and the other fields every batch repeats, and is
only ever smaller. **Lower** it to force smaller batches than the derivation;
raising it above the derived size has no effect.

Every batch repeats the section's other fields: its scalars, groups and every
other list. When those fields alone would leave no room for even one row under
the confidence model's output cap, no batch size can fit, because each batch would
carry them and truncate. The section is then scored in separate scopes instead:
the other fields in groups that each fit the cap, then the list on its own, in
batches. The same happens when another list is longer than one confidence call
would carry on its own: sent unbatched with every batch, it would get no row
limit, and Amazon Nova Lite can repeat rows past the end of a long list until its
output limit, so it is scored in batches of its own instead. Every field and every
row is still scored once. A row field the model answers with its extracted value
instead of a confidence is treated as unscored and asked about again, and so is a
row field the answer leaves out while scoring the row's other fields. Which fields
a row must score comes from the class schema and the row's extracted values, not
from the answer: a field with no extracted value needs no score, and a field the
schema does not declare for the list's items is not required. A field no model
scores after the retries is reported as an unscored row, where it used to count
as scored. The processing report
shows the number of scopes when it shows the batch-splitting block, and the
section's `split_stats` records it as `separate_scopes`.

```yaml
extraction:
  confidence:
    enabled: true
    mode: separate            # separate (default) | integrated | off
    list_batch_size: 25       # rows per assessment batch for large lists
```

> **Automatic recovery when the model truncates (self-healing).** `list_batch_size`
> is a *row* count, but the model's real limit is its **max output tokens**. When
> per-row output is large — most notably with `geometry.mode: llm`/`llm_grounded`
> (a bounding box per cell, ~3× the output) — a batch can overflow a small-cap
> model's ceiling (e.g. Amazon Nova Lite caps at 10,000 output tokens). A
> truncated response is unparseable, which used to silently assign a default
> `0.5` to every field and leave list rows unscored. Advanced mode now heals this
> automatically, cheapest-first:
>
> 1. **Token-aware first-pass sizing.** The first batch is sized from four inputs:
>    the confidence model's output cap, the **width** of the list's widest row —
>    every confidence leaf it emits, including the fields of a nested group and the
>    items of a nested list — whether the geometry mode adds a bounding box per
>    cell, and the output of everything else the call repeats on every batch (the
>    section's other fields and lists), which is reserved before rows are fitted. On a
>    10,000-token-cap model (Nova Pro) with `llm_grounded` that is 13 rows for a
>    3-column list and 5 for 8 columns; without bounding boxes three times as many
>    fit. This only ever
>    *shrinks* `list_batch_size` — it never grows past your configured ceiling, so
>    raising the ceiling above the derived size has no effect. Where a model family
>    has a **measured loop ceiling** it applies too: Amazon Nova Lite/Micro score at
>    most **12 rows per call**, because at temperature 0 a 25-row batch made Nova Lite
>    repeat the same row object until it hit its 10,000-token cap on every run (~60 s
>    and 10,000 output tokens per document), while 13 rows looped occasionally and 8
>    never. On those two models each call also requests only the **output budget**
>    a correct answer needs (about 40 tokens per scalar or list cell, three times
>    that with LLM bounding boxes, plus overhead; floor 2,000, cap the model's
>    maximum) rather than the model's full cap, so a degenerate response is cut off
>    early and recovered by the steps below instead of running to the cap. Every
>    other confidence model keeps requesting its maximum output.
> 2. **Recursive splitting.** Any batch that still truncates is halved and
>    re-assessed until it fits.
> 3. **Model escalation.** If rows are *still* unscored after shrinking + retries,
>    the remaining rows are re-assessed on a stronger confidence model (bigger
>    output cap). ON by default; configure with:
>
>    ```yaml
>    extraction:
>      confidence:
>        escalation_enabled: true
>        escalation_model: "us.anthropic.claude-sonnet-5:1m"
>        max_escalation_rounds: 2
>    ```
>
>    Per-class override: `x-aws-idp-confidence-escalation-model`. Set
>    `escalation_model: null` to skip the model step.
>
> 4. **Give up when the batch is already one row.** Halving only converges while a
>    *smaller* batch can fit. If the model still truncates with a **single row** in
>    the call, that one row's confidence output exceeds the model's cap and no batch
>    size can work, so the ladder stops there instead of retrying: the futile
>    same-model retry rung is skipped, at most one escalation round runs (a bigger
>    output cap is the only remedy that can legitimately succeed), and the section
>    reports `assessment_row_too_large` (error) naming the model, its output cap,
>    the field and class, and the offending row's approximate serialized size.
>    Before this guard there was no terminal condition for that case: the impossible
>    call was re-run through the retry rounds and the bisection tree, and the section
>    ended up reporting the generic `assessment_incomplete`, whose remedy (a smaller
>    batch) cannot work. Measured on a shape that batches — 8 rows at batch 4 — the
>    guard halves the primary model calls (28 → 14); on the single-outer-row shape
>    that [#894](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/894)
>    reports, the call count is unchanged and what improves is the diagnosis.
>
>    Once one row has failed this way, the rest of the first pass stops halving
>    too: every other batch that truncates is tried once at its size, and the rows
>    its reply did not score go to the escalation model (or are left unscored,
>    saying why, when none is configured). When one row cannot fit, the cause is
>    usually shared by every batch, and halving each batch to single rows
>    multiplied calls that all failed the same way. Where it is not shared (one
>    unusually large row among ordinary ones, with a batch size that is merely too
>    large), the other rows are scored by the escalation model rather than by
>    smaller batches on the confidence model, and without an escalation model they
>    stay unscored. The processing report counts these calls as "Truncated calls
>    not halved". On a 51-page
>    settlement whose second long list was sent with every batch again (the
>    cause every batch shared before the separate scope above), the pass made
>    85 calls in 9 minutes instead of 251 calls in 30, and scored the same fields.
>
>    The known trigger is a **multi-instance class**
>    (`x-aws-idp-multi-instance: true`): the wrapper makes the *instance* array the
>    outer list, so one "row" is a whole instance (record) carrying its own long
>    inner list (e.g. a 100-row `Transactions` table). The batch sizer counts such
>    an instance by every leaf it emits, inner rows included, so the first pass is
>    sized for it; but no batch is smaller than one instance, so ⚠️ **an instance
>    whose own confidence output exceeds the model's cap still cannot be fully
>    assessed** on that model. What this guard changes is the reporting, and the
>    wasted calls on shapes that batch — not the outcome for such an instance. ⚠️ The symptom originally reported on
>    #894 (an Assessment Lambda hitting its 900 s limit three times,
>    `Sandbox.Timedout` ×3, leaving the document in `ASSESSING` after a 45-second
>    extraction) is **not explained by this loop**. What bounds the wall clock is a
>    separate guard that now covers **every** dispatch the pass makes: each batch of
>    the sequential loop, the cache-warming batch, each wave of the concurrent
>    fan-out (#1488) and every recovery call, retry and escalation alike (#958), as
>    further bisections already did. A dispatch the remaining invocation time cannot
>    hold is refused rather than started, which is what keeps a long list — 48 model
>    calls for 1,200 rows at the shipped 25-row ceiling — from running into the
>    900 s wall; a Lambda killed there raises no Python exception, so the degrade
>    path never ran and the document was discarded with its already-persisted
>    extraction. With rows still unscored the section reports
>    `assessment_incomplete` naming the time budget, and those rows carry a per-row
>    reason naming it too (the `assessment_deadline_reached` warning is for a run
>    that was cut short and scored every row regardless). An out-of-memory kill is
>    equally exception-free. Every concurrent batch carries all of the section's
>    page images, and measured offline each one in flight costs about three times
>    its serialised request (roughly 90 MB per batch for a 17-page section's 27 MB
>    request), so memory grows with the request size times
>    `extraction.agentic.max_concurrent_batches`. Request size grows with page count
>    up to 20 pages; above that the client shrinks each image to fit Bedrock's
>    many-image limit, so a 33-page section measured about the same as a 17-page one. A
>    throttled or timed-out Bedrock call used to keep one more copy of its request
>    per retry until the whole retry sequence ended. Measured offline on a 17-page
>    section with the default ten batches, peak memory was about 1.0 GB with no
>    retries, 3.1 GB with six throttled attempts per call or two timed-out ones, and
>    7.1 GB with six timed-out ones. A retry now frees the attempt it replaces, and
>    each of those retry cases measured about 1.1 GB (#1678). Nothing bounds the
>    concurrency term against the function's memory, so for a section with many
>    large page images lower `max_concurrent_batches`. ⚠️ One route to this symptom
>    is **not** covered: the sizing bug itself —
>    a wrongly large batch size makes the pass issue few big calls rather than many
>    small ones, which is not the shape a per-dispatch guard refuses. Until #894 is
>    fixed, score such a class with a large-output-cap confidence model
>    (`escalation_model`), or split the inner list into its own class.
>
> This activity is recorded in the section's
> `metadata.assessment_batch_split_stats` (`derived_batch_size`,
> `escalation_model`, `rows_recovered_by_escalation`, `unrecoverable_rows`,
> `oversized_row_*`, …) and
> (for agentic) an `⚠ Assessment Batch Splitting` block in the processing report.
> If rows remain unscored even after escalation, the durable fix is to reduce
> per-row output — e.g. set `geometry.mode: ocr_only` (the default) so boxes come
> from OCR value-matching rather than the model.

> **Surfaced in the UI.** Whatever the self-healing ladder does (or can't do) is
> recorded as a structured **processing issue** on the section — `severity`
> (error / warning / info), `code` (e.g. `assessment_incomplete`,
> `assessment_row_too_large`, `assessment_coverage_incomplete`,
> `assessment_fields_unscored`,
> `assessment_recovered_with_retries`, `assessment_deadline_reached`), a
> user-facing `message`, and a technical `root_cause`. These are persisted to
> DynamoDB and shown in the Web UI: a **Status** column on the document's Sections
> panel (hover for the message + root cause), a **Processing Issues** count column
> on the document list, and a structured list at the top of the section
> **Processing Report** tab. A document that quietly self-healed — or one where a
> row genuinely couldn't be scored — is therefore visible at a glance.

> **A failed confidence pass no longer fails the document.** Confidence scoring
> runs *after* extraction has written its results and been paid for, so a
> deterministic confidence failure that discards them destroys the expensive part
> to report the loss of the advisory part — two observed runs threw away $17.34 and
> $7.05 of extraction that had scored 1,200 of 1,200 rows at 1.000 cell accuracy,
> because the confidence model rejected an oversized input with
> `ValidationException: Input is too long for requested model.`
> ([#901](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/901)).
> A deterministic (non-retryable) failure in the Assessment step now **degrades**
> instead: the extracted data is returned and the document succeeds, with the
> missing confidence recorded as an error-severity
> `assessment_failed_confidence_unavailable` processing issue on the section.
> Transient failures (throttling, read timeouts, 5xx) are unchanged — they still
> raise so Step Functions retries the section. ⚠️ Because confidence is absent on a
> degraded section, HITL confidence routing and the UI threshold signals do not
> apply to it; check the **Status** column of the Sections panel. The issue is also
> written into the section's `result.json`, so the edit page's **Reports › Processing
> Report** shows it and its Confidence stage reads *no confidence scores*. That write
> is best effort; if it fails, the Status column still has the issue. Re-batching the oversized
> confidence input so the pass *succeeds* rather than degrading is still open as
> part of #901.
>
> **Running out of time degrades the same way.** On a section with a very large
> extraction the confidence pass can need longer than the Assessment function's
> 900 s. The pass stops starting new confidence calls when the next one would not
> fit, pricing each one at the slowest call this section has made so far, and keeps
> the rows it scored (the unscored rows are reported as `assessment_incomplete`). If
> a call already in flight would still run the function into its timeout, the
> function stops waiting 45 s before the timeout (the pass's own deadline is set to
> that moment, so a pass that stops itself finishes first), discards the partial
> scores, and
> records `assessment_failed_confidence_unavailable` with a remedy naming the time
> limit; if the function is killed anyway, the state machine records the same issue
> and does not retry. In each case the document succeeds with its extraction
> ([#2568](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2568)).
>
> **Operators: this is also a CloudWatch signal.** Because a degraded section no
> longer fails its document, a *systemic* confidence failure — a confidence model
> whose input limit every section exceeds, a revoked `bedrock:InvokeModel` grant, a
> model id not enabled in the region — produces no failed executions and moves none
> of the failure alarms. Each degrade therefore publishes
> `AssessmentConfidenceUnavailable` to the stack's own metric namespace. So does a
> section that reached the Assessment step with **nothing to assess** — no
> extraction result, no pages, an empty `inference_result`, or none of its pages
> present in the document — which records
> `assessment_skipped_confidence_unavailable` instead and is likewise invisible in
> the document's own status. The metric covers both, because the alarm's question is
> whether sections are coming back without confidence; the issue code says which
> happened. Two exceptions, and you will meet them on ordinary documents: a section
> whose class is in configuration with **no attributes to extract**, and a section
> **classification could not classify at all**, publish nothing and record nothing
> here, because extraction skipped the model deliberately for both. The second
> covers every page labelled `unclassified` — a blank page, a page whose
> classification failed — so do not expect a data point for those; the
> [classification stage](./classification.md#pages-classification-could-not-classify)
> reports them, where the remedy is. A section whose *named* class is missing from
> the configuration is **not** an exception and does publish: the section was
> expected to hold data and holds none. How often that arrives depends on your
> classification configuration — with `enforceValidClasses` on (the
> default) every call that assigns a class re-prompts and then assigns
> `fallback_class`, so it needs a configuration edit, but `enforceValidClasses:
> false` stores an out-of-vocabulary prediction verbatim, so there the rate follows
> model output and `ConfidenceUnavailableThreshold` is the lever. The setting sits
> in each class-assigning call's own `validation` block
> (`classification.combined.llm.validation.enforceValidClasses`, and
> `classification.split_then_classify.section_classification.llm.validation.enforceValidClasses`).
> `AssessmentConfidenceUnavailableAlarm` fires at ten or more in fifteen
> minutes — on volume, not on the first occurrence, since one such section is an
> expected outcome ([#996](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/996),
> [#1006](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1006)).
> See [Monitoring](./monitoring.md#confidence-assessment-degraded) for the metric,
> the alarm and the causes worth checking first.
>
> **This replaces granular assessment.** The former "granular assessment"
> service (a separate thread-pool fan-out with DynamoDB caching) has been
> **retired and deleted**. Large-list batching is its full replacement: complete
> per-cell confidence and geometry at **substantially lower Bedrock cost** on a
> 120-row bank statement, with equal accuracy (granular actually produced 0%
> geometry). No cost percentage is quoted here deliberately — see "Why there is no
> percentage here" in the retirement note.
> Any legacy `granular.*` keys still validate but are ignored — no config edit is
> required. See [Granular Assessment Retirement](migration-granular-retirement.md).

> For choosing between Simple + `separate` with large-list batching and Advanced
> sharding on large documents, see
> [Large-Document Guidance](#8-large-document-guidance).

---

## 4. Geometry / Bounding Boxes

Geometry gives each extracted field a **bounding box** locating it in the
document, which the Web UI renders as an overlay linking form fields to their
place on the page. Geometry is an output of extraction, configured under
`extraction.geometry`. The UI-compatible geometry format matches Blueprint mode:
`geometry` is an array of `{ boundingBox: {top, left, width, height}, page }`
with normalized 0–1 coordinates and 1-based page numbers, supporting nested
group attributes and list items recursively.

### The four geometry modes

`extraction.geometry.mode` controls where field bounding boxes come from:

A box locates an **extracted value** on the page, so a field the model returned
nothing for is never located — under any mode. That accounts for most missing
boxes in practice, and the viewers now say so per field (see
[What the viewers show](#what-the-viewers-show)).

| `geometry.mode` | Source of boxes | When to choose it |
|---|---|---|
| **`ocr_only`** *(default)* | Real OCR lines only | Almost always. The model is **not** asked for boxes, so no added prompt tokens, and OCR boxes beat LLM-estimated ones |
| **`llm_grounded`** | LLM estimates, corrected against OCR | When values are not present verbatim in the OCR text — reformatted dates, figures read off a chart — so `ocr_only` matches too little |
| **`llm`** | LLM estimates as-is | ⚠️ **Discouraged.** Same prompt and cost as `llm_grounded`, then skips the correction, so it is never the better of the two. Retained for existing configurations |
| **`off`** | None | No geometry produced. The viewers stop offering to locate fields and say why, scoped to the section rather than blaming the document or the mode |

```yaml
extraction:
  geometry:
    mode: ocr_only            # ocr_only (default) | llm_grounded | llm | off
    task_prompt_bbox: |       # only used by llm_grounded / llm modes
      # ... spatial-localization guidelines (see below)
```

> **v0.6 rename.** The LLM-box modes were previously `llm_with_ocr_grounding` /
> `llm_only`, and the legacy `assessment.ground_geometry_in_ocr: false` maps to
> `llm`. Old configs are migrated on read.

### What the viewers show

![Document editor for a payslip: the Gross Pay value outlined on the page image, with each field's confidence and threshold in the Visual Editor](../images/extraction-document-editor-bounding-box.png)

Wherever extracted fields are displayed — the document viewer and the edit page
(a direct edit, a review-queue item or a Test Studio item) —
each field carries one of two controls, so you can tell before clicking whether
that field can be located on the page image. Neither is about the value, which is
displayed either way — they are about whether its *position* is known:

| control | meaning |
|---|---|
| 🔍 **Highlight _field_ on the page image** | The field has a bounding box. Activating it outlines the value on the page image. |
| ⓘ **Why _field_ has no bounding box** | The explanation names which of the four causes applies, since they have different remedies. |

The causes, which have different remedies:

- **No value was extracted.** There is nothing to locate. This is the common case,
  and it is not a geometry problem — if the field should have a value, the thing to
  look at is the extraction prompt or the document.
- **No confidence or bounding-box data was recorded for the field.** The assessment
  step covered some of the section's fields and not this one, so nothing was ever
  looked for. Checking the value against the page cannot reveal this, which is why
  it is stated separately: a packet section displaying ten fields with entries for
  three is an ordinary shape.
- **A value that could not be matched to anything on the page.** The field *does*
  carry assessment data, and matching found nothing. Under `ocr_only` that means
  the value is not present verbatim in the OCR text, which happens when extraction
  canonicalizes it (a reformatted date) or infers it from elsewhere. `llm_grounded`
  is the mode that addresses this class.
- **No field in the section has one.** The cause is shared by every row rather
  than being about any one value. ⚠️ It is reported about the **section**, not the
  document or the configuration: one section of a packet can come back with no
  boxes while its siblings have them under the same `geometry.mode`, so neither
  can be concluded from the viewer.

A section also states its coverage up front — *"6 of 10 fields have a bounding
box"* — so the split is visible without hovering every row. The denominator is the
fields the section **displays**, which is not always the number the assessment
recorded data for: a field with no entry still has a row, still carries a control,
and still counts.

When some fields have no box, a second line says how many of them still hold a
value — *"Fields with a value but no bounding box: 1"*, or *"Fields in this
section with a value …"* while the **Show fields** menu hides some fields, since
the count is always of the whole section. Most fields without a box are empty,
which is the first cause above and needs no looking into. A value with no box is
the case worth asking about, and in a long section it can be one row among
hundreds, so the count tells you whether there is one to look for before you read
every row. It counts every value with no box, so a value the assessment
recorded nothing for counts as well as one that could not be matched to the page,
except in the two section-wide cases below. Open that field's **Why _field_ has
no bounding box** control to see which cause applies.

There is no second line when no bounding box was recorded for the section at
all, or no assessment data was recorded for it: that is a section-wide outcome
(geometry turned off, or the assessment skipped) rather than values that each
failed to be placed on the page, and the rows' controls say which.

### `ocr_only` (default) — OCR grounding via `pageData.json`

In `ocr_only` mode the model is **not** asked for boxes at all. Each field's
geometry is derived by matching the extracted value text against real OCR lines
in the consolidated `pageData.json` artifact (Amazon Textract, or the Mistral OCR
LambdaHook; the Cohere Parse hook contributes boxes for tables and figures only).
This is **cheaper** (no bbox tokens in the response) and **more
accurate** (OCR boxes beat LLM-estimated boxes, which models frequently
hallucinate). A field with no OCR match simply has no geometry (geometry is
advisory).

**Repeated values are disambiguated by row order** — when the same value appears
on several rows (e.g. a repeated amount in a table), the first list item carrying
it maps to the first line printing it in reading order, the second to the second,
and so on. Rows that do not carry the value are not counted, so in a column
reading `F`, `M`, `M` the second row gets the first `M`. A value counts as carried
in whichever field holds it (a debit above a credit of the same amount), and a row
holding it in two fields, such as a unit price equal to the line total, gets one
line per field when OCR prints each cell on its own line and shares one line when
it prints the row as one. A line counts towards a row only when it also carries
that row's other values, so a header, a note or a summary line above the table
that prints the same value is passed over, and so is a second line printing
the value on the row an earlier item already took (another box of a form on the
same band), when a later row carries all of the item's values. That needs the row to have other
values on the page: in a list whose items hold only the repeated value, such a
line still shifts the rows below it. Two fields of one row holding the same value
are matched to its lines in the order the schema lists them, so a page printing
them in the other order swaps their boxes.

**A line resembling the whole value beats a fragment of it.** Matching is tiered,
and a line that is only a short *piece* of the value — one word of a sentence, one
figure from a specification — is ranked **last**, below the fuzzy and
character-similarity passes. It is still used when nothing better is found, so a
value split across several OCR lines keeps a box; it just no longer outranks a line
that resembles the value as a whole. Without that ordering, a value whose OCR text
carried a single misread character could be matched to an unrelated column header
that happened to share one word with it, and the box would land on the header.

**A number printed on its own beats one buried in a longer number.** An amount is
also searched for in its other common forms (`75.0` as `75` and `75.00`), and a
short form can appear by coincidence inside an unrelated figure — `75` inside an
invoice id `08337510`. A line that prints the number as a whole token now outranks
one that only contains its digits inside a longer number, so the box lands on the
amount rather than on whichever line came first. The embedded line is still used
when nothing better exists, so a value whose cents the model dropped, or a long
number with one digit misread, keeps its box on the line it came from. Because the
rule reads one line at a time, a value written inside a list with no spaces
(`10,20,30`) or inside a date, or a value the model shortened (`14` for `14.8`),
now gets the box of another line that prints the same digits on their own.

**A short value matches only a whole word.** A state code, a single-letter
code or any other value of up to four characters that is not a number is found
on a line only where it stands as a word of its own, so `PA` matches
`Philadelphia, PA 19104` and not `Patient`, and `M` matches `Sex: M` and not
`Medical` or `Male`. A value written against a number (`kg` in `10kg`, `PA` in
`PA19104`) still matches, but a line printing the value on its own comes first,
so `M` grounds to `Sex: M` rather than `Room M1`. A digit inside a longer number
(`3a` in `13a`) does not match. A value spelled with punctuation of its own is
read as one token, so `P.A.` matches `Smith P.A.` and not the start of
`P.A.C.E.`, and `U.S.` matches `U.S. law` and not `U.S.C.`; punctuation the value
does not contain still separates words, so `Co` matches `Co-op`, and a possessive
still ends a name, so `O'Neil` matches `O'Neil's`.
When no line prints the value as a word, the field gets no box in `ocr_only` and
keeps the model's box in `llm_grounded`, rather than a box on an unrelated word
that looks like a verbatim OCR match. A longer value printed as a whole word on
one line also beats a line that holds it only inside a longer word (`Smith` in
`Smithson`), and so does a line where it is written against a number
(`Smith` in `Ref 2Smith` beats `Dr. Smithson`); the line holding it inside a longer
word is still used when nothing better exists.
Letters are read for word boundaries in Latin, Greek and Cyrillic text; in
scripts without spaces between words, or that attach particles to words, letters
match as before. Numbers keep their own rule, above.

**A table row's value lands on its row, not on a column header.** A value
repeated down a column, such as a unit, is often printed once more on its own in
the column header (`Weight (kg)` above `Flour 10kg`, `Sugar 5kg`). The header is
then the only line printing the value as a whole word, and every row's field used
to be grounded on it. Grounding now also reads the row's other extracted values:
when another line holding the value as a word, or written against a number,
carries more of them on its visual row than the line it would choose, and carries
at least two (or the only one, for a row with one other value), that line is used
instead. That covers both header shapes: a header that prints the unit on its own
and carries none of the row's values, and a header that holds the unit as the rows
do (`Unit: kg` above `Flour 10 kg`), which shifts every row onto the previous
row's line, a line sharing only some of its values. A row whose cells OCR splits into separate lines is read as one visual
row. In `llm_grounded` the other line must also be nearer the model's box than
the line it replaces. Two limits follow from those bounds. When the row's other
values are not printed on the page as extracted (for example a date the model
reformatted), grounding cannot tell the header from the rows and keeps its
previous choice. And a row whose own line shows fewer of its other values than
another row's line (a cell wrapped onto a second line, a value OCR misread) is
given that row's box when that line carries at least two of them, or the only one
for a row with one other value. Identical rows can still be given each other's
boxes in that case, and so can a row that lost two of its values on its own line
(a wrapped description and a misread amount) while sharing the rest with another
row.

**A value inside a longer line is boxed to its own words.** When the value is
only part of an OCR line — a date after its label (`Issue Date 14.05.2024`), a
name inside a sentence, an amount at the end of a row — the box is narrowed from
the whole line to the words that spell the value, using the per-word boxes the
OCR backend returns and `pageData.json` keeps: Amazon Textract, and the BDA OCR
backend, which adapts its output to the same shape. The highlight then covers the
value, not its label or the other values on the line. Arabic and mixed
Arabic/English lines benefit too wherever the OCR lists the line's words in
reading order.

A value matched as a whole word or a whole number is boxed to that occurrence,
so `Main` on the line `Main Street Maintenance` gets the word `Main`, and `75` on
`Total 75 and 750` the word `75`. The box stays on the whole line when the OCR
backend gives no word boxes (the Mistral hook's paragraph boxes, the Cohere Parse
hook's table and figure boxes, plain LLM OCR), when the value appears on the line
more than once in the way it matched (`PA` twice on `PA to PA`), or when the
line's `words[]` do not spell the value in the same order as the line's own text.
`ocr_confidence` is still the line's.

![Whole-line box versus word-span box on fictional specimen documents: the whole-line box includes the label; the word-span box covers just the certificate number, reference number, application number and recipient name](../images/ocr-grounding-word-span-documents.png)

![Whole-line box versus word-span box on synthetic Arabic and mixed Arabic/English pages: an Arabic-Indic date, Arabic names, a place name inside a sentence, an academic year in calligraphy, a size, an email address, a phone number and a receipt number each highlighted on its own words instead of the whole line](../images/ocr-grounding-word-span-benchmark.png)

**Format-aware matching.** Extraction often canonicalizes a value to a schema
format that differs from how it appears in the document (a date extracted as
`2022-04-04` but printed `04/04/2022`; an amount `1234.00` printed `$1,234.00`; a
phone `+15551234567` printed `(555) 123-4567`). Matching is bridged three ways:

- **Format variants** — the value is re-rendered in common surface forms and each is matched.
- **Type-aware equality** — value and OCR line are parsed as the same logical date/number/phone and compared (robust to any rendering).
- **Character-level Levenshtein** — last resort for OCR noise (e.g. `Acme` vs `Acrne`).

The field's logical type comes from its JSON-Schema `type`/`format` when present,
else inferred from the value. Format-bridged matches are tagged
`geometry_source: "ocr-normalized"` and Levenshtein near-misses `"ocr-fuzzy"`,
distinct from exact `"ocr"` hits so they stay auditable.

When a verbatim hit and a format-bridged one match at the **same tier**, the
verbatim one wins. Without that, the tie is broken by position, so a variant match
on an earlier page takes a box the value's own line should have had.

⚠️ **Same tier only.** Preferring a verbatim hit at a *worse* tier looks like the
same principle and is not, because "verbatim" is meaningful for a string and
arbitrary for a number: `str(600.0)` is `"600.0"`, a substring of `"600.00 NM"`,
and `str(6.0)` is a substring of `"126.00"`. A cross-tier rule therefore ranks a
substring inside an unrelated amount above a variant that matched the right amount
exactly, and the box lands on the wrong figure. A number's realistic renderings are
its variants, not whichever form `str` happens to produce.

**Separators at a line break.** A value written across two OCR lines carries a
separator at the break that the page does not have: the document reads
`510 W. 24th Street, #2` then `Sioux Falls, SD 57105`, and extraction returns the
two joined by `", "`. Multi-line matching joins consecutive lines with a single
space and requires exact equality, so that one extra comma used to defeat it and
the field fell back to whatever fragment matched — in that case a box on the OCR
line `1`. A comma or semicolon **followed by whitespace** is therefore collapsed to
a space on both sides before matching, which also grounds a list the page renders
without separators at all (`Keywords: Particulate matter Air pollution …`).

⚠️ Only `,` and `;`, and only when followed by whitespace. A separator *inside* a
token is digit grouping or OCR noise rather than a join the model inserted, and
`/` is both the separator date variants are built from and the way a model composes
a label that is nowhere on the page (`Request/Approval`). Collapsing either costs
correct boxes rather than adding them.

### `llm_grounded` / `llm` — LLM-estimated boxes

In these modes the assessment/confidence prompt asks the model for boxes.
Include spatial-localization guidelines and request `bbox` + `page` per field:

```yaml
extraction:
  geometry:
    mode: llm_grounded
    task_prompt_bbox: |
      <spatial-localization-guidelines>
      For each field, provide bounding box coordinates:
      - bbox: [x1, y1, x2, y2] coordinates in normalized 0-1000 scale
      - page: Page number where the field appears (starting from 1)

      Coordinate system:
      - Use normalized scale 0-1000 for both x and y axes
      - x1, y1 = top-left corner; x2, y2 = bottom-right corner
      - Ensure x2 > x1 and y2 > y1
      - Make bounding boxes tight around the actual text content
      </spatial-localization-guidelines>

      Provide confidence assessments with spatial localization in JSON:
      {
        "attribute_name": {
          "confidence": 0.85,
          "confidence_reason": "Clear text with high OCR confidence",
          "bbox": [100, 200, 300, 250],
          "page": 1
        }
      }
```

**Automatic coordinate conversion.** When the LLM returns bbox data, the service
automatically detects `bbox`/`page`, converts from the 0–1000 normalized scale to
0–1 decimals, transforms `[x1, y1, x2, y2]` into `{top, left, width, height}`,
and processes nested/list attributes recursively. Reversed coordinates are
auto-corrected; invalid or incomplete boxes are dropped (confidence assessment
continues).

```python
# LLM Response Format
{"StatementDate": {"confidence": 0.95, "bbox": [100, 200, 400, 250], "page": 1}}

# Automatically Converted to UI Format
{"StatementDate": {
  "confidence": 0.95,
  "geometry": [{
    "boundingBox": {"top": 0.2, "left": 0.1, "width": 0.3, "height": 0.05},
    "page": 1
  }]
}}
```

- **`llm_grounded`**: the LLM box is grounded in real OCR coordinates where the value matches, falling back to the LLM box otherwise. The LLM box also disambiguates repeated values by **spatial proximity**.
- **`llm`**: the model's boxes are used as-is with no grounding.

### Grounding in real OCR geometry (`pageData.json`)

For `ocr_only` and `llm_grounded`, grounding is a **post-LLM, server-side
enrichment** step (it does *not* change the prompt or its token budget). After
extraction/assessment, the service reads the consolidated per-page
[`pageData.json`](../lib/idp_common_pkg/idp_common/ocr/README.md) directly from
S3 and matches each extracted value to an OCR line.

For each assessed leaf field, the service:

1. Loads `pageData.json` for the section's pages via `Page.ocr_page_data_uri` (older documents without this artifact are skipped — see fallback).
2. Matches the value against the page's OCR `lines[]`, in precision order: **exact** line → **value contained in a line** as a whole word or number → **a number contained only inside a longer number, or a value written against a number** → **a value of five characters or more contained only inside a longer word** → **multi-line span** (boxes unioned) → **fragment covering at least half the value** → **token-overlap fuzzy** (Jaccard ≥ 0.6) → **character similarity** (≥ 0.8) → **fragment covering less than half the value** (last).
3. When the value is contained in a longer line, narrows that candidate's box to the words that spell it (the backend's word boxes, from Textract or BDA OCR; the line box otherwise). This happens while the candidates are collected, so the next step compares the narrowed boxes.
4. **Disambiguates repeated values spatially** (for `llm_grounded`): all candidates are collected and the one whose box center is nearest the LLM-estimated box is chosen. Without a usable LLM reference box, an ambiguous match keeps the LLM box rather than risk attaching the wrong row's geometry. In `ocr_only`, repeated values in a list are disambiguated by row order instead.
5. **Prefers a list item's own row** (both modes): when another line holding the value carries more of the item's other values on its visual row than the chosen line does, and at least two of them (or the only one, for an item with one other value), that line is chosen instead, so a column header does not take every row's box (see above).
6. On a confident match, **replaces** the field's `geometry` with the real OCR box and adds provenance keys.

**Output additions** on grounded fields:

```json
{
  "account_number": {
    "confidence": 0.95,
    "confidence_reason": "Clear text with high OCR confidence",
    "confidence_threshold": 0.9,
    "geometry": [
      { "boundingBox": { "top": 0.052, "left": 0.447, "width": 0.061, "height": 0.011 }, "page": 1 }
    ],
    "geometry_source": "ocr",
    "ocr_confidence": 0.992
  }
}
```

- **`geometry_source`** — `"ocr"` (grounded in a real OCR line), `"ocr-paragraph"` (grounded in a paragraph-level box shared by sibling lines, as the Mistral hook produces), `"ocr-normalized"` / `"ocr-fuzzy"` (format-bridged / Levenshtein matches), `"ocr-weak"` (the matched line covers less than half the value — the weakest evidence of location, used only when nothing better matched, so treat the highlight as approximate), or `"llm"` (kept the LLM-estimated box).
- **`ocr_confidence`** — the matched OCR line's confidence (0–1), when available. It is informational, with the one exception described next: the LLM `confidence`/`confidence_reason` are otherwise left as the model returned them.

**Repeated text in a list row.** The OCR confidence table the confidence model
reads (`{OCR_TEXT_CONFIDENCE}`) lists each line's text and confidence but not
where the line is. When a short value is printed more than once with different
OCR confidences, the model cannot tell which line is the value and can copy the
wrong line's figure. On a W-2, box 12's vertical "Code" label is read as
single-letter lines beside the codes, and the code `C` (OCR 98.9) was scored
0.786, the label letter `C`'s figure, which put it under the review threshold.
Grounding does know which line a list row's value is on, so after grounding the
service replaces a list-row field's `confidence` with the grounded line's OCR
confidence when all three of these hold:

- the grounded line's text is the value exactly (not a case-insensitive or fuzzy match);
- another line on the section's pages has the same text with a different OCR confidence;
- the model's score is that other line's confidence as the table prints it (78.6 as 0.786) or that figure at two decimals (0.79 or 0.78), is none of those for the grounded line, and is below 1.0.

The model's score is kept as `model_confidence`, the field is tagged
`confidence_source: "ocr_grounded_line"`, a `confidence_reason` the model gave is
replaced with one saying what happened, and the field's threshold alert is
rebuilt from the new score, so the review queue and the stored alerts agree. A
score can move down as well as up. Single (non-list) fields are left alone:
without a row there is no positional evidence for choosing between two
occurrences of a scalar. Over 2,558 scored fields in 15 saved runs of the lending
package, the only field this changed was the W-2 `codes[1].code` above.

**Safe fallback (backward compatibility).** Grounding degrades to exactly the
prior LLM-only behavior — the worst case is no change:

- No `pageData.json` (older documents, or a missing URI) → keep the LLM box.
- OCR backend provides no geometry (plain Bedrock LLM OCR, Chandra hook, `none` backend; `geometryAvailable: false`) → keep the LLM box.
- Value doesn't confidently match any OCR line, or repeated values can't be disambiguated → keep the LLM box.

Because grounding reads `pageData.json` from S3 (not the prompt), it adds **zero
tokens** to the request.

---

## 5. HITL (Human Review)

Fields whose confidence falls below a threshold can be routed to human review.
A field extraction found no value for raises no confidence alert. With review queues,
a *required* field with no value still sends its document to the Default queue while
`hitl.route_missing_required_fields` is on (the default); see
[Absent values and missing required fields](#absent-values-and-missing-required-fields).

Which documents are reviewed, and in which review queue, is decided by the profile's
routing rules (see [Review Routing](./review-routing.md)). The built-in routing
rules are the behaviour described here: a section whose extraction failed, a
confidence alert, or a missing required field, sends the document to the Default
queue. They are evaluated only while the
**Review Routing** switch (`hitl.enabled`) is on, which it is in the profiles a new
stack creates.

**A section a reviewer confirmed raises no alert.** When a review is completed, each
section's result records that it was reviewed, and the fields of a confirmed section
no longer count as confidence alerts or missing required fields for routing, whatever
their scores; a confirmed section whose extraction had failed no longer counts as a
failed extraction either. That is why a document whose review was completed is not sent back to
review by the same low score. Extracting the section again (a reprocess from
extraction, **Re-extract Sections**) removes the record, and its fields raise alerts
again.

HITL is configured under the top-level `hitl` block in v0.6, shown in the Web UI as
**Processing Settings → Review Routing (Optional)**:

```yaml
hitl:
  enabled: true                # the Review Routing switch
  confidence_threshold: 0.85   # fields below this are flagged for review
  route_missing_required_fields: true   # review queues: a required field with no value also holds the document
  notifications:
    retention_days: 30         # 1-365: days an Inbox message is kept
    max_per_user: 50           # 1-200: Inbox messages kept per user
```

Human review integrates confidence scores and geometry so reviewers see exactly
which fields need attention and where they appear on the page. For the full
workflow and the review UI, see
[Human Review](human-review.md).

`hitl.notifications` sets how long [Inbox](web-ui.md#inbox) messages are kept and how
many each user keeps. It is read from the **active** configuration profile, cached
for about 60 seconds, applies to messages written after a change, and applies
whether or not Review Routing (`hitl.enabled`) is on. When a user goes over the cap, expired
messages are removed first, then the oldest read ones, and the oldest unread one
only when every message is unread. See
[Inbox message retention](configuration.md#inbox-message-retention) for the full
reference.

---

## 6. Confidence Thresholds

Confidence thresholds identify extraction results that may require review.
Thresholds can be set globally or per-attribute, and the UI provides immediate
color-coded feedback. The system automatically adds `confidence_threshold` values
to the `explainability_info` based on configuration.

**Global threshold** — system-wide requirement for all attributes:

```json
{
  "explainability_info": [
    {
      "global_confidence_threshold": 0.85,
      "YTDNetPay": { "confidence": 0.92, "confidence_reason": "Clear match found in document" },
      "PayPeriodStartDate": { "confidence": 0.75, "confidence_reason": "Moderate OCR confidence" }
    }
  ]
}
```

**Per-attribute threshold** — override global settings for specific fields:

```json
{
  "explainability_info": [
    {
      "YTDNetPay": { "confidence": 0.92, "confidence_threshold": 0.95, "confidence_reason": "Financial data requires high confidence" },
      "PayPeriodStartDate": { "confidence": 0.75, "confidence_threshold": 0.70, "confidence_reason": "Date fields can accept moderate confidence" }
    }
  ]
}
```

**Mixed** — global default plus per-attribute overrides:

```json
{
  "explainability_info": [
    {
      "global_confidence_threshold": 0.80,
      "CriticalField": { "confidence": 0.85, "confidence_threshold": 0.95, "confidence_reason": "Override: higher threshold for critical data" },
      "StandardField": { "confidence": 0.82, "confidence_reason": "Uses global threshold of 0.80" }
    }
  ]
}
```

### Absent values and missing required fields

A confidence alert is raised only for a field that **has an extracted value**. A
field whose value is absent keeps its `confidence` and `confidence_reason` in
`explainability_info`, where the UI still shows them, but it is left out of the
section's confidence alerts. So it does not count in the document's
`ConfidenceAlertCount`, it does not trigger legacy HITL, and it does not become a
review reason in review-queue mode. The rule is the same in every confidence mode
(`separate`, `integrated`) and in Blueprint mode, with one exception: when Advanced
(agentic) extraction is sharded and `separate` confidence runs inside the shards,
the stored alerts on list rows are numbered from the start of each shard, so they
cannot be matched to the row they describe. Those row alerts are kept as they are,
and only the alerts on fields outside lists are judged.

A value is **absent** when it is null, a blank string, an empty list or object, or
an object or list that holds nothing but those, such as `{"City": null, "Zip": ""}`.
`0` and `false` are values. Each confidence leaf is judged against its own value, so
in a group only the empty sub-fields drop out, and in a list each row's empty cells
drop out. A list with no rows has no confidence leaves at all, so it never alerted.

Absent fields are not all dropped silently. Each section lists the fields its class
schema marks **required** that extraction left absent, as `MissingRequiredFields`.
Each entry has the same shape as a confidence alert (`attributeName`, `confidence`,
`confidenceThreshold`, the last two null when the field has no score). The document
carries the total as `MissingRequiredFieldCount`, and the Web UI shows it beside the
confidence alerts: in Document Details, as a **Missing Required Fields** column in
the sections table (hover the count for the field names), and as an optional column
in the document list. In review-queue mode, with Review Routing on, the Default queue
on and `hitl.route_missing_required_fields` on (the default), each missing required
field is also a review reason, **Missing required: <field>**, so the document is
held in the Default queue. Turn the setting off (**Configuration** ›
**Processing Settings** › **Review Routing (Optional)** › **Review missing required
fields**) to keep missing required fields informational. Legacy HITL, used while the Default queue is
off, does not trigger on them.

In the document list, the **Missing Required Fields** column and the **Processing
Issues** column show a dash, not a 0, for a row that does not carry the count: a
document processed before the count existed, or one whose processing stopped before
any section was written. After an in-place upgrade to a release that adds the list's
`TypeDateIndexV2` index, rows can show a dash in both columns until DynamoDB
finishes building that index, which continues after the stack update reports
complete and takes longer on a larger tracking table. The list keeps working
meanwhile, read from the previous index, and the counts appear without any action
once the build completes. If that stack update rolls back after the index was
created, CloudFormation leaves the index on the table, and retrying the update
fails until `TypeDateIndexV2` is deleted from the tracking table by hand.

"Required" follows JSON Schema `required`:

- A property is required when the `required` array of the object that declares it
  names it.
- A nested object's own `required` applies only when that object has a value. A
  required object that is absent is one entry (`Address`), not one per sub-field;
  an absent object that is not required adds nothing.
- An array's item schema `required` applies to every row the list holds
  (`Rows[2].Amount`), including a null or empty row. A list with no rows adds only
  its own entry, and only when the list itself is required.
- A class whose schema declares no `required` anywhere has a count of 0. For a
  multi-instance class, the `instances` wrapper's own requirement is ignored and
  each record's `required` applies per instance.
- `$ref` into `$defs` is followed. `allOf`, `anyOf`, `oneOf` and conditional
  schemas are not evaluated.

The count is evaluated per section, against that section's class schema, and the
document count is the sum over its sections.

> ⚠️ **A field the extraction genuinely missed no longer raises an alert either.**
> Nothing compares an absent scalar with the page text yet, so a value that is on
> the page but came back empty is now visible only as a missing required field
> (when the schema requires it) or in its own confidence score. Documents processed
> before this change keep their stored alerts until their extraction or confidence
> assessment runs again.

### Thresholds inside lists (arrays)

For `type: array` attributes, each **item sub-field** carries its own threshold,
resolved from the item schema. This works whether the item schema is inline
under `items.properties` or referenced with `$ref` into `$defs`:

```json
{
  "w2_copies": {
    "type": "array",
    "items": { "$ref": "#/$defs/W2CopyItem" }
  },
  "$defs": {
    "W2CopyItem": {
      "type": "object",
      "properties": {
        "w2_box_a_employee_ssn": { "type": "string", "x-aws-idp-confidence-threshold": "0.8" },
        "w2_box_1_wages":        { "type": "number", "x-aws-idp-confidence-threshold": "0.9" },
        "w2_form_year":          { "type": "string" }
      }
    }
  }
}
```

Each row of `w2_copies` is scored per column: `w2_box_a_employee_ssn` against
`0.8`, `w2_box_1_wages` against `0.9`, and `w2_form_year` — which declares no
threshold — against `hitl.confidence_threshold`.

Resolution order for any field is:

1. The field's own `x-aws-idp-confidence-threshold` (for list columns, the one
   inside the resolved `items` / `$defs` schema).
2. The `x-aws-idp-confidence-threshold` on the array attribute itself, if set.
3. `hitl.confidence_threshold`.

This applies to both processing modes. In Blueprint mode, per-field thresholds are
resolved for the blueprint-driven `custom_output` (the section results that match
your class schema). Page-level `standard_output` confidence is generic document
analysis rather than named schema fields, so it uses `hitl.confidence_threshold`.

> **Note:** if `hitl.confidence_threshold` is `0.0`, any field without an explicit
> `x-aws-idp-confidence-threshold` is effectively never flagged. Set a meaningful
> default (e.g. `0.8`) so unannotated fields still get reviewed.

> **Note — nesting depth.** Two resolvers are involved, and they differ below the
> first array level. The path-based resolver (`resolve_threshold_for_path`, used by
> the BDA HITL alert path) walks arbitrary nesting — objects inside array items,
> arrays inside groups, nested arrays. The enrichment function
> (`enrich_assessment_with_thresholds`, used by the pipeline assessment and BDA
> `result.json` paths) resolves only **one** level of array item sub-fields, so a
> threshold declared on a field *below* an array item (e.g.
> `w2_copies[].address.zip`) falls back to `hitl.confidence_threshold` there while
> the HITL alert path honors it. For the common case — flat array items with
> per-field thresholds, which is what `$defs` item schemas normally describe —
> both paths agree exactly. This is pinned by
> `test_resolvers_diverge_on_nesting_below_array_items`, so if you need the deeper
> case, unify the two paths and update that test rather than working around it.

### UI visual feedback

The UI renders confidence with color coding:

- 🟢 **Green**: Confidence meets or exceeds threshold (high confidence)
- 🔴 **Red**: Confidence falls below threshold (requires review)
- ⚫ **Black**: Confidence available but no threshold for comparison

Interface coverage includes the **Visual Editor** tab (split-pane document image
+ form editing, bounding-box overlays, recursive nested display, inline editing
with change tracking), the **JSON Editor** tab, **Reports › History** (the
audit trail with field-level diffs), **smart filters** (low-confidence,
evaluation mismatches, collapsible tree), and nested-data support:

```
FederalTaxes[0]:
  ├── YTD: 2111.2 [Confidence: 67.6% / Threshold: 85.0% - RED]
  └── Period: 40.6 [Confidence: 75.8% - BLACK]

StateTaxes[0]:
  ├── YTD: 438.36 [Confidence: 84.4% / Threshold: 80.0% - GREEN]
  └── Period: 8.43 [Confidence: 83.2% / Threshold: 80.0% - GREEN]
```

**Threshold best practices.** Choose the confidence model and the threshold
together, because with the default confidence model a threshold in the usual
0.75–0.9 range rarely triggers. On the v0.6.16 benchmark grid the default (Amazon
Nova Lite) scored **about 6 of 119,951** confidence leaves below 0.9, including on the
one configuration whose extraction got about 0.4% of values wrong, where it
flagged about 3 of 6,667 leaves
([config-guidance §5.4](./benchmarking/config-guidance.md#54-confidence-model)).
The default score is well calibrated but does not rank the wrong values below the
right ones ([confidence calibration study](./benchmarking/studies/confidence-calibration.md)),
so lowering or raising a threshold moves few fields in or out of review. Claude
Sonnet 5 as the confidence model scored about 631 of 119,969 leaves below 0.9,
and about 132 of 6,669 on that error-bearing configuration, at **$147.51 against
$77.08** for the whole grid. No measurement here supports a particular threshold
value: measure how many wrong values fall below a candidate threshold on a
labelled sample of your own documents, use per-attribute thresholds where data
types differ, and route below-threshold extractions to
[Human Review](human-review.md).

---

## 7. Image Placement, CachePoint, Output Formats & Few-Shot

### Image placement with `{DOCUMENT_IMAGE}`

Both extraction and confidence prompts support precise control over where
document images appear, using the `{DOCUMENT_IMAGE}` placeholder.

- **Without the placeholder**: no page images are attached to the prompt, which is
  sent as text only. This holds for extraction and confidence prompts alike.
- **With the placeholder**: images are inserted exactly where `{DOCUMENT_IMAGE}` appears.
- **With the placeholder more than once**: the prompt is refused, by extraction and
  the confidence pass alike, and the section fails with `found N occurrences, but
  exactly 1 is required`. Both sides of `{FEW_SHOT_EXAMPLES}` count, and so does a
  per-class `x-aws-idp-extraction-task-prompt`. `idp-cli config-validate` reports
  such a prompt before it is used.

```yaml
extraction:
  task_prompt: |
    Extract the following fields from this {DOCUMENT_CLASS} document:

    {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}

    Examine this document image:
    {DOCUMENT_IMAGE}

    Text content:
    {DOCUMENT_TEXT}

    Respond with valid JSON containing the extracted values.
```

Common patterns: **visual-first** (image before instructions), **verification**
(image after text to correct OCR errors), and **mixed content** (image shows
tables/stamps/signatures the text misses). The placeholder works seamlessly with
few-shot examples. For **confidence** prompts, images are only processed when
`{DOCUMENT_IMAGE}` is explicitly present (text-only assessment otherwise) — and
exactly **one** occurrence is required when present. The prompt is the *only*
thing that decides this: `geometry.mode` does not affect whether page images are
attached, because a confidence pass that is never asked for bounding boxes still
needs the image to judge visually-evidenced fields (signature / checkbox / stamp
booleans, handwriting, struck-through values). To make the confidence pass
text-only — e.g. to cut input tokens on a long table — remove `{DOCUMENT_IMAGE}`
from the confidence `task_prompt`.

**Multi-page handling.** Images are processed in page order with no image count
limits (following the Bedrock API removal of image count restrictions); documents
of any length are processed without truncation.

**Benefits:** enhanced accuracy, better table/form handling, improved handwritten
content and visual-only elements (stamps, logos, checkboxes), and OCR-error
verification.

### Image processing configuration

Both extraction and confidence support configurable image dimensions under an
`image:` sub-block. **Empty strings or unspecified dimensions preserve the
original document resolution** for maximum accuracy (this is the default and
recommended for critical extraction):

```yaml
extraction:
  image:
    target_width: ""          # Empty string = no resizing (recommended)
    target_height: ""         # Empty string = no resizing (recommended)
  confidence:
    image:
      target_width: ""
      target_height: ""
```

Configure specific dimensions when optimizing for performance:

```yaml
extraction:
  image:
    target_width: "1200"      # Resize to 1200px wide
    target_height: "1600"     # Resize to 1600px tall
```

**Features**: original-resolution preservation, aspect-ratio-preserving resize,
smart scaling (only downsizes when scale < 1.0), high-quality resampling.

> **Migration from previous versions.** The old behavior defaulted empty strings
> to `951x1268` resizing; the current behavior preserves original resolution. To
> keep the old behavior, set `target_width: "951"` / `target_height: "1268"`
> explicitly.

### Using CachePoint

CachePoint caches the prompt prefix before the tag, which can lower its cost: see the
[prompt caching study](./benchmarking/studies/prompt-caching.md) for when it does and when it costs more.
Enable it by placing `<<CACHEPOINT>>` tags in prompt templates to mark where the
model should cache preceding prompt components:

```yaml
extraction:
  model: us.amazon.nova-pro-v1:0   # Must be a CachePoint-compatible model
  task_prompt: |
    <background>
    You are an expert in business document analysis and information extraction.
    </background>

    <<CACHEPOINT>>  # Cache the instruction portion

    Here is the document to analyze:
    {DOCUMENT_TEXT}
```

**Supported models** include:

- `us.anthropic.claude-haiku-4-5-20251001-v1:0`
- `us.anthropic.claude-haiku-5-5`
- `us.anthropic.claude-sonnet-5` (and the other Claude 4.x/5 Sonnet/Opus IDs)
- `us.anthropic.claude-sonnet-5-5`
- `us.anthropic.claude-sonnet-5-6` and `us.anthropic.claude-opus-5-6` (512-token minimum)
- `us.amazon.nova-lite-v1:0`
- `us.amazon.nova-pro-v1:0`

`CACHEPOINT_SUPPORTED_MODELS` in
[`idp_common/bedrock/client.py`](../lib/idp_common_pkg/idp_common/bedrock/client.py)
is the authoritative list.

**Optimal placement**: separate **static** content (system instructions,
few-shot examples — cacheable) from **dynamic** content (document text — not
cacheable), placing the tag right before the document text. Cached input tokens
are billed at a reduced `cacheReadInputTokens` rate (roughly 10× cheaper than
standard input tokens).

### JSON and YAML output

The extraction service auto-detects and parses both JSON and YAML LLM responses
via `extract_structured_data_from_text()`. YAML usually needs fewer tokens than the
equivalent JSON — no quotes around keys, compact nested syntax, natural multiline
support — though the saving has not been measured here and depends on the shape
of your data. All existing JSON prompts continue to work unchanged —
no configuration changes required, with intelligent fallback between formats if
parsing fails.

```yaml
# JSON response (traditional)
extraction:
  system_prompt: "You are a document assistant. Respond only with JSON. Never make up data."
  task_prompt: |
    Extract the following fields from this {DOCUMENT_CLASS} document and return a JSON object:
    {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
    Document text: {DOCUMENT_TEXT}
    JSON response:

# YAML response (more token-efficient)
extraction:
  system_prompt: "You are a document assistant. Respond only with YAML. Never make up data."
  task_prompt: |
    Extract the following fields from this {DOCUMENT_CLASS} document and return YAML:
    {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}
    Document text: {DOCUMENT_TEXT}
    YAML response:
```

### Few-shot extraction

Improve accuracy by providing examples within each document class configuration
(class-specific — only examples from the same class being processed are
included). Use the `{FEW_SHOT_EXAMPLES}` placeholder in the task prompt:

```yaml
classes:
  - $schema: "https://json-schema.org/draft/2020-12/schema"
    $id: Invoice
    x-aws-idp-document-type: Invoice
    type: object
    description: "A billing document for goods or services"
    properties:
      InvoiceNumber:
        type: string
        description: "The unique identifier for this invoice"
    x-aws-idp-examples:
      - name: "SampleInvoice1"
        x-aws-idp-attributes-prompt: |
          Expected attributes are:
            "InvoiceNumber": "INV-12345"
            "InvoiceDate": "2023-04-15"
            "TotalAmount": "$1,234.56"
        x-aws-idp-image-path: "config_library/unified/examples/invoice-samples/invoice1.jpg"
```

See [Few-Shot Examples](few-shot-examples.md) for detailed guidance.

### Custom prompt generator Lambda

The extraction service supports custom Lambda functions for advanced prompt
generation — injecting business logic (document type-specific processing,
external system integration, conditional processing, compliance requirements,
multi-tenant customization) while leveraging existing IDP infrastructure.

```yaml
extraction:
  model: us.amazon.nova-pro-v1:0
  system_prompt: "Your default system prompt..."
  task_prompt: "Your default task prompt..."
  custom_prompt_lambda_arn: "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-my-extractor"
```

**Lambda requirements:**

- Function name must start with `GENAIIDP-` (required for IAM permissions).
- Must return valid JSON with `system_prompt` and `task_prompt_content` fields.
- Available in Pipeline mode (Patterns 2 and 3 historically).
- **Not applied to sharded Advanced sections.** The Lambda returns the content for
  a whole section, so when Advanced extraction splits a section into shards
  (`extraction.agentic.max_concurrent_batches` above 1 and a section large enough to
  shard), each shard is built from the class's `x-aws-idp-extraction-task-prompt` or
  the configured extraction prompt instead, and neither the content nor the system
  prompt the Lambda returns is used. The Lambda is still invoked for such a section,
  once in each step that prepares it (the Step Functions route's plan step, each
  shard and the merge step; the in-process route once), and what it returns is
  discarded. Its fail-fast rules still apply there, so a Lambda that fails or returns
  an invalid response still fails the section. Each such section logs one warning
  naming it and its class. To apply the Lambda to every section, run Advanced sections
  single-pass (`extraction.agentic.max_concurrent_batches: 1`) or use Simple
  extraction.

**Input payload** provides `config`, `prompt_placeholders` (DOCUMENT_TEXT,
DOCUMENT_CLASS, ATTRIBUTE_NAMES_AND_DESCRIPTIONS, DOCUMENT_IMAGE as S3 URIs),
`default_task_prompt_content`, and `serialized_document`. **Required output:**

```json
{
  "system_prompt": "Your custom system prompt based on document analysis",
  "task_prompt_content": [
    { "text": "Your custom task prompt with business logic applied" },
    { "image_uri": "<preserved_placeholder>" },
    { "cachePoint": true }
  ]
}
```

**Error handling is fail-fast**: Lambda invocation failures, invalid response
format, function errors, and timeouts all cause extraction to fail with detailed
messages. Image bytes are never sent (S3 URIs only) to minimize payload size.
Only `GENAIIDP-*` functions can be invoked (scoped IAM), and all invocations are
logged. For complete examples see `notebooks/examples/demo-lambda/README.md` and
`notebooks/examples/step3_extraction_with_custom_lambda.ipynb`.

---

## 8. Large-Document Guidance

For large documents and big tables:

- **Advanced (agentic) extraction is the better fit above about 400 list rows.** It shards both extraction **and** confidence assessment into token-/page-budgeted ranges, bounding each inference's context and preventing read-timeout / context-overflow failures, and it returned every row with every row confidence-scored at every size measured, up to 3,200 rows, at the benchmark's control model ([config-guidance §3](./benchmarking/config-guidance.md#3-scaling-limits-by-document-size)). For 100+ page documents prefer `runtime: step_functions` and raise `max_concurrent_batches` (e.g. 10). For large tables specifically, enable **table parsing** (§1) when OCR emits Markdown tables.
- **Simple + `separate` confidence still handles large lists** via [large-list batching](#large-list-batching-list_batch_size) (`list_batch_size`) — full per-cell confidence and geometry with no extra configuration. This is the direct replacement for the retired granular assessment.
- **Rule of thumb:** a document that is large only because it contains a long *list* (e.g. a 300-row bank statement) is well served by Simple + separate + batching. A document with a **very large single section** (dense multi-page narrative or multiple large tables) is better served by **Advanced sharding**, which also splits the extraction work, not just the confidence pass.
- **A section whose values depend on several of its parts is better served by Simple, until Simple cannot finish it.** Where a value is counted under a rule stated on another page, read off a chart, or decoded with the document's own terms, one Simple request sees the whole section and a shard sees five pages. On the ExtractBench Pro sample (sections of 1 to 56 pages), Simple at the defaults scored 55.2 and 51.5 mean value F1 in two runs against Advanced's 36.5 and 36.4, at about the same cost. Advanced's clear wins were the three documents where Simple flagged `extraction_incomplete`, and it was also ahead, by 3 to 11 points, on three sections it read with one agent ([config-guidance §2d](./benchmarking/config-guidance.md#2d-extractbench-pro-simple-and-advanced-extraction-at-the-shipped-defaults)). Use that flag to move a document to Advanced.
- **Large-document guidance.** The [sharding defaults](#scalable-extraction-for-large-documents-sharding) are tuned to work out-of-the-box on large documents. The largest document the benchmark suite has measured is 66 pages and 3,200 rows, on which advanced mode at the default model returned every row on all three repeats ([config-guidance](./benchmarking/config-guidance.md#largest-document-tested-66-pages-3200-rows)); larger documents have not been measured.

For corpora where large tables are expected — in practice anything beyond ~400 rows
or ~9 pages per section — use **Advanced** mode, which holds recall 1.000 through
3,200 rows by sharding. Simple mode deliberately does not shard: that is the capability
that distinguishes the two modes. When a Simple-mode section is too large to fit the
model's input window at all, the run **fails** (Bedrock's *Input is too long for
requested model*); the
failure is raised as `ExtractionInputTooLarge` with an explanation and the remedy (the
estimated request size, the window, and "use Advanced extraction or split the document")
in the Step Functions cause and the extraction log, and it is deliberately not retried.
The pre-flight estimate is logged before the call. It counts text at four characters
per token and prices each page image by the model family's documented rule. The
"reported" figures are the usage Bedrock reported for the same images; the rows
marked not measured use the provider's rule unchecked:

| Model family | One 2550 x 3300 page (300 dpi) | Rule |
|---|---|---|
| Claude Sonnet 5 and other Claude 4.7+ models | 4,784 (reported 4,761) | 28 px patches, capped at 4,784 |
| Claude Haiku 4.5 and other earlier Claude models | 1,568 (reported 1,500) | 28 px patches, capped at 1,568 |
| Amazon Nova 2 Lite | 232 (reported 232) | a flat figure per image |
| Amazon Nova Lite and Pro (Nova 1) | 2,610 (reported 1,611) | the largest figure measured for any image size |
| OpenAI GPT-5.5, GPT-5.6 and GPT-6 Astra | 9,984 (reported 9,984 on GPT-6 Astra; GPT-5.5 and GPT-5.6 not measured) | 32 px patches times 1.2, at the size sent |
| OpenAI GPT-5.4 | 2,890 (not measured) | 32 px patches times 1.2, after resizing to 2,048 px and 2,500 patches |
| any other OpenAI model | 9,984 (an estimate, never metered) | the largest OpenAI rule above |
| any other model, such as xAI Grok | 11,220 | width x height / 750 |

Three of those figures are deliberately high. The Nova 1 figure is an upper bound,
because those models resize each image to one of a fixed set of shapes and the count
does not follow from its size; the OpenAI figure for a model no rule names is the
largest OpenAI rule; and the last row is a conservative fallback for a model that
documents no rule.

Bedrock also refuses a request whose total **size** is too large, with the same
*Input is too long* wording and whatever its token count. The accelerator therefore
holds one request's page images under 25,000,000 base64 bytes, re-encoding them in a
fixed number of steps (lower JPEG quality at full size first, then smaller) and
recording each re-encoded page in the section's `metadata.image_downscale`. A section
that still does not fit fails as `ExtractionInputTooLarge` naming that byte limit, and
when Bedrock refuses a request whose token estimate is within the window and whose
images come near that limit, the message also names the request's image bytes and
says a larger window does not help. In Advanced (agentic) extraction the agent
re-sends the pages already in its conversation on every turn and adds a copy each
time it views a page, so every request the agent sends is held to the same budget
just before it is sent, re-encoded the same way, and refused with the same error
when it cannot fit. A page re-encoded there is logged but not recorded in
`metadata.image_downscale`, and because every image in the conversation is
re-encoded, the call where that starts can miss the prompt cache. The
figure comes from one measurement on one model in one Region (accepted at 31.1 MB of
base64 image data, refused at 32.0 MB); see the image library's README for the
detail.

### Detecting a truncated list

Extraction can lose rows while the document still reports `COMPLETED`. Measured on
synthetic bank statements with exact ground truth on the v0.6.16 benchmark grid, with
the shipped default extraction model (Claude Sonnet 5) and each statement as one
section, Simple mode returns the complete list on every run through **400 rows / 9
pages**. On an **800-row, 17-page** statement it returned all 800 rows on 6 of 13 runs
and **43 to 201 rows on the other 7**, each reporting `COMPLETED`
([config-guidance §5.5](./benchmarking/config-guidance.md#55-recommendations-by-document-profile)).
Each of those 7 runs carries `extraction_rows_below_ocr_estimate` (below), so a
deployment that reads processing issues sees the loss and one that reads only the status
does not. At **66 pages** Simple mode is refused before extraction with *Input is too
long for requested model* ([config-guidance §3](./benchmarking/config-guidance.md#how-simple-mode-behaves-as-documents-grow)).
(Earlier figures of "complete through ~1,600 rows" were an artefact of over-splitting,
which cut large statements into 6–18 sections; see the same §3.) Two things make this
particularly easy to miss:

- **Scalar accuracy is unaffected.** The document's non-list fields extract
  perfectly whether the table came back complete, partial, or not at all — so a
  quality metric based on field accuracy looks healthy.
- **A truncated run is *cheaper*.** Cost fell from $1.78 to $1.04 when a run
  truncated, so cost monitoring will not flag it either.

So it must be detected structurally. The signals below are raised as processing
issues — reaching the document list's **Processing Issues** column, the
**Processing Report** tab and the tracking table's sparse
`HasProcessingIssues` attribute — on **both** Simple and Advanced modes:

| Code | Severity | Fires when |
|---|---|---|
| `extraction_incomplete` | warning | A schema-declared list came back **empty, null, or absent from the response entirely**. |
| `extraction_list_field_not_a_list` | **error**, always (`row_shortfall_action` does not govern it) | A field the schema declares as an **array came back as something else** — a string carrying content, a number, a bool, or an object. None of that field's rows reaches confidence scoring, evaluation or any other consumer of the result. ⚠️ **A blank value is deliberately not this code**: `""` says what `[]` says — there were no rows — and a genuinely empty section is legitimate, so a blank joins `extraction_incomplete` at `warning` instead. Covers declared arrays at the top level **and one level into an array of instances** (`outer[].inner`), which is the same traversal the row-count checks use and is a shape shipped presets declare; two levels down is not reached. The shape that motivated it is a model **declining inside the field** rather than failing: measured on a 400-row statement, `Transactions` came back as the string *"The statement contains 400 transactions (SEQ00000 to SEQ00399). They are too many to list in full here without risking errors, so this field is not populated."* The value the model returned is carried in the issue's `details.returned_values` (truncated to 300 characters) with its type in `details.returned_types`, because that sentence is the only record of **why** it declined. ⚠️ **Nothing else in this table can see it.** `extraction_incomplete` tests for absent, null or empty and a string is none of those; all three OCR-grounded checks compare a row **count** and there is no list to count, with full evidence present; the confidence coverage walk correctly reports no denominator. Full-schema validation does report it — as `extraction_validation_failed`, but only when `extraction.validation.enabled` is true and at `warning` severity with a message that reads the same for a total loss as for a reformatted date, and value coercion sees it and correctly refuses (cross-family coercion is forbidden by design) while emitting no issue and being gated on its own toggle. This check reads the class schema against the extracted fields, so **it needs neither toggle**. It is the one code here that is not an estimate: a declared type and a returned value leave nothing to infer, which is why it is `error` and not `warning`. **It does not fail the section** — the result is kept and the processing report reads `COMPLETED WITH ERRORS`; `row_shortfall_action` deliberately does not reach it, so a deployment already on `fail` does not start failing runs that complete today. **What to do:** on the traditional path, switch the class to Advanced (agentic) extraction, which the message recommends; a model that declines on a long list in prose generally completes it through the agentic table path. |
| `extraction_list_truncated` | warning | A list returned **fewer rows than its schema `minItems`** — the one unambiguous truncation signal available without ground truth. |
| `extraction_sparse` | info | Fewer than `min_population_ratio` of the schema's leaf fields were populated. |
| `extraction_rows_below_ocr_estimate` | warning (**error** under `row_shortfall_action: fail`, which is then the only one of these that changes the document's status — see below) | A list of objects returned **fewer than half** the rows found in the section's OCR tables **of the same shape** — tables whose column count equals the list item's property count — and those tables hold at least 30 rows. This is the ground-truth-free signal for the Simple-mode case above (43 rows extracted from an 800-row statement), which passes every other check because the list is non-empty and the scalars are right. Only Markdown tables count (rows starting with a pipe under a `|---|` separator row), segmented where the column count changes as well as at blank gaps and ended by the first prose line, so a table of a *different* width, a form's key/value blocks, a footer or prose line containing a pipe, and lists of scalars do not count against it; lists of the same shape (Deposits and Withdrawals) are judged together as one group, an array of instances is compared through its inner lists, and a multi-instance wrapper whose instances carry no lists is not compared at all. Item schemas defined through `$ref`/`$defs`, as every shipped preset does, are resolved. Reprinted heading rows inflate the estimate slightly, hence the half ratio. ⚠️ Matching is on width **only**, and matched tables are summed over the whole section: a table of the *same* width that has nothing to do with the list — a two-column Daily Balance table beside a two-property account summary — is counted as evidence about it. The check needs OCR that emits Markdown tables: Textract with the `TABLES` feature, or BDA. **That is the shipped default** (`ocr.features: [TABLES, LAYOUT, SIGNATURES]`), so the check is live on every shipped preset except the two `ocr-benchmark` ones, which set LAYOUT only; a config that removes `TABLES` has no pipe tables and the check is inert. In Advanced mode this is a secondary check; the shard runtime's own completeness checks and `minItems` remain the primary guards. |
| `extraction_partial_row_shortfall` | warning, **always** (`row_shortfall_action` does not govern it — see below) | A list of objects returned **fewer rows than the matched OCR tables actually hold** — by more than their reprinted column headings can explain — but **not fewer than half**, so `extraction_rows_below_ocr_estimate` above does not fire. It is the same evidence, the same width matching, the same group sum and the same `maxItems` ceiling as that check, read against the OCR's **data**-row count instead of half the heading-inflated one. ⚠️ **It exists because the half ratio went silent well before half.** On a 17-page 800-row statement the matched evidence is 817 rows, of which 17 are the heading reprinted once per page, and half of 817 is 408.5: an extraction returning **409 of the 800 rows — 48.9% of the document lost** — crossed no bar, carried no processing issue, and its own processing report read `Status: SUCCESS`. The half ratio is a *multiplicative* slack standing in for an *additive* imprecision, so it was about 24x the inflation it was chosen to absorb at 17 pages and the factor grows with the page count. **The residual tolerance is a row gap, not a ratio:** a shortfall smaller than 30 rows is still not reported, so up to **29 rows** can go missing silently — but 29 whatever the document's size, where before the silent band was 408 rows at 800 and 1,600 at 3,200. ⚠️ It inherits the same width-only attribution, and that can only ever *inflate* the evidence, so a firing is a shortfall to **confirm** rather than a certain loss; the issue's `details` carry `ocr_matched_table_rows`, `ocr_heading_rows`, `ocr_estimated_rows` (the bar) and `missing_rows` so the arithmetic is auditable without re-reading the OCR. It needs the same table-emitting OCR, and on a section whose matched evidence is under 60 rows the two bars meet, so no document that small produces it. |
| `extraction_output_truncated` | warning (both modes — see below) | The model's response **stopped before it finished**, so the result holds only the part that was emitted and every list in it is a prefix. The one certain signal in this table — the others are estimates. It comes from extraction stopping a streamed response that had fallen into a repetition loop (the warning then names the loop as the cause, and `extraction_repeated_rows_removed` accompanies it), from the response's own `stopReason` — Bedrock Converse's `max_tokens`, or the `incomplete` that the OpenAI Responses adapter carries over from that API's `status` — or from the JSON repair reader finding an unterminated structure. It needs neither OCR nor a list, so it is the one completeness signal that is live on a LAYOUT-only OCR configuration. ⚠️ Its absence is **not** evidence that the output is complete: a model that abbreviates a long list on its own stops with `end_turn` and a syntactically complete answer, and that is the shape measured on an 800-row statement, where the short runs spent about 2.3k extraction output tokens against the complete runs' 38.5k on the same model — no ceiling was reached. `extraction_rows_below_ocr_estimate` is what covers that case. Both can fire on one section and neither suppresses the other: this one names the cause, that one counts the rows. Severity is `warning` unconditionally — `row_shortfall_action` governs `extraction_rows_below_ocr_estimate` only. **Advanced mode reaches this** by its own route: a shard whose agent turn is cut off at the output ceiling keeps the extraction its tool calls had already committed and validated, and records the truncation, instead of failing the section — which is what it used to do, discarding rows that were complete. That matters most under `confidence.mode: integrated`, where the turn that overruns is the per-field confidence one AFTER the data is safe. Two bounds: only an output-ceiling stop is kept this way (any other agent failure still fails the section), and only an extraction the class schema accepts — an empty result is never invented. Confidence for such a section is scored by the standalone Assessment step instead, so it is complete rather than partial. |
| `extraction_repeated_rows_removed` | warning | Simple extraction's response **ended by repeating the same block of rows**, until the output ceiling cut it off, until extraction stopped the streamed response, or before the model stopped, and, where the response parsed, the repeated rows were removed: each row the response held is kept once. The message and `details.repeated_rows_removed` name the list and the rows removed, and `details.stopped_on_repetition` holds the evidence and the estimated tokens when the response was stopped. A stopped response is a prefix: anything the model had not yet written is absent, the message says so, and the section also carries `extraction_output_truncated`. See the repetition loop paragraph under [`minItems` on a list field](#minitems-on-a-list-field--a-warning-in-simple-mode-a-hard-floor-in-advanced) below. |
| `extraction_duplicate_check_incomplete` | info (Advanced, sharded sections) | The suspected-duplicate check on a list with no `x-aws-idp-row-key` stopped four minutes before the Lambda time limit, before it had compared every row, so duplicates among the rows it did not reach are not reported. The message names each list and how many of its rows were checked. The rows themselves are unchanged. Declaring the list's row key makes the merge combine such rows instead of reporting them. |
| `extraction_time_limit_reached` | warning (Advanced only) | The Lambda time limit stopped an extraction agent before it finished, and the extraction it had already committed, which the class schema accepts, was **kept** instead of being thrown away for a Step Functions retry that starts from nothing and can run out of time again. Later rows or corrections may be missing. Nothing that calls a model runs after it in that invocation: confidence is scored by the standalone Assessment step, and where the merge runs in the same invocation (one agent, or the in-process runtime) escalation is skipped and recorded as `validation.escalation_skipped`. The Step Functions runtime merges in a fresh invocation and escalates as usual. On a sharded section, one time-limited shard with no confidence of its own sends the **whole section** to the Assessment step: the confidence the other shards had already scored is not used, because collating it would make the Assessment step skip the section and leave the kept shard unscored, so that section's confidence costs a full separate pass. An agent is also never given a correction turn with less than about two and a half minutes left. When the agent had committed nothing valid, the step is retried as before. To avoid it, give each agent less to read (lower `max_pages_per_shard` or `single_agent_token_limit`) or split the document. |
| `extraction_unfinished_lists` | warning (Advanced, one agent per section) | The section's OCR text holds a substantial table, and the extraction still has a declared list with no rows, a list whose rows fill a quarter or less of their fields, or a list inside the rows that is empty in every row, after the agent was asked up to three times to finish it or confirm the document does not hold it. A follow-up turn that loses values or does not validate is discarded, so asking never makes the result worse. The document may genuinely hold no such rows, so check the named lists against it. Not raised for a sharded section, where a shard legitimately holds few of a list's rows. |
| `extraction_suspected_duplicate_rows` | warning (Advanced, sharded sections) | Rows that different shards extracted look like the same record (they agree on every value they both hold, at least two of them, and those cover at least half of the sparser row's values) in a list whose schema declares no `x-aws-idp-row-key`. The rows are kept as they are, so the list may hold a record more than once and counts or sums over it may be too high. Declare the field that identifies a row as the list's row key and the merge combines such rows. Two rows are compared only when they share a value that at most 50 rows hold, or are identical in every value. |
| `extraction_row_count_unverified` | info, **always** (`row_shortfall_action` does not govern it) | The two OCR-grounded checks above **did not run** for a list field. Both need OCR tables whose column count **equals** the item schema's property count, and when the section's text holds fewer than 30 such rows neither can say anything either way — at zero matched rows neither is merely quiet, both are structurally unable to fire. Until this code existed that produced exactly what their running and finding nothing produces: no issue, and a processing report reading `Status: SUCCESS`. It fires when a list of objects came back with **30 or more rows** while the matched evidence is under that floor. ⚠️ **It is a statement about the evidence, never about the result** — the row count is *unverified*, equally consistent with a complete list — which is also why it is `info`: two ordinary configurations reach it with nothing wrong, an item schema carrying a property the rendered table does not have (a derived `Balance`) and an OCR configuration that emits no Markdown tables, so at `warning` their reports would move from `SUCCESS` to `COMPLETED WITH WARNINGS` for a condition the operator may have chosen. The `details` tell the two causes apart: `ocr_table_widths` holds every table width found in the section, so `[]` means no table was recognised while `[4]` against `item_property_count: 3` means the evidence is present and the wrong shape. **To restore the checks:** use an OCR backend that renders tables (Textract with the `TABLES` feature, or BDA) and give the item schema one property per rendered column. |

⚠️ **Two of those signals depend on the OCR backend, and the dependency is not
visible from the extraction configuration.** `extraction_rows_below_ocr_estimate`
and `extraction_partial_row_shortfall` both count rows in the section's OCR text,
in Markdown tables whose column count equals the item schema's property count.
Textract with the `TABLES` feature and BDA render tables in that form. The
`bedrock` OCR backend asks a model to transcribe the page and renders whatever
Markdown it returns, so the table may arrive without leading pipes, with an extra
column, with a row-number column added, or as a bulleted list — all of which sum
to **zero** matched rows, at which point neither check is applicable. Choosing
that backend therefore removes two of the completeness signals, and
`extraction_row_count_unverified` is what says so on the affected sections.
`extraction_incomplete`, `extraction_list_truncated`, `extraction_sparse` and
`extraction_output_truncated` read the extraction result rather than the OCR
text, so they are unaffected by the backend.

⚠️ **`info` severity keeps the report's status line, but it is not invisible, and
on such a backend `extraction_row_count_unverified` will be common.** Two UI
surfaces count issues without reading severity, so an `info` issue moves them
exactly as a warning would: the section's status indicator goes from **OK** to the
neutral info label **Info** (the same label `extraction_sparse` gets — **Auto-recovered**
is reserved for the one `info` code that reports an actual repair,
`assessment_recovered_with_retries`), and the document list's **Processing Issues**
count becomes non-zero. Both happen
on every section holding a 30-or-more-row object list, including sections where
nothing is wrong — which is the trade for being able to tell "could not check"
from "checked and found complete" at all.

⚠️ **A default deployment does see this, and carrying Textract's `TABLES` feature is
not enough to avoid it.** The evidence is matched on column width, so what decides
whether the check is reachable is whether the rendered table is **exactly as wide as
the list item's property count** — not whether a table was rendered at all. An item
schema with a derived or document-level property has one column more than the table
and matches nothing. Measured on a live stack running the shipped
`lending-package-sample` preset (Textract with `LAYOUT`, `TABLES` and `SIGNATURES`):
`bank-statement-multipage.pdf` extracted 68 rows for a 5-property
`transaction_details`, the section's OCR text rendered tables **2 and 3 columns
wide**, and the issue fired with `ocr_matched_table_rows: 0` on a list that looks
complete. `details["ocr_table_widths"]` is what tells that case apart from "no table
was recognised": `[2, 3]` against `item_property_count: 5` means the evidence is
present and the wrong shape.

So the configurations where it applies are **any** where an item schema's property
count differs from the rendered table width — which includes shipped presets — plus
the two `ocr-benchmark` presets, which set `LAYOUT` only, and a `bedrock` backend,
which renders its own Markdown and can produce a shape the match rejects.

One further issue is raised by [schema validation](#schema-validation-extractionvalidation)
rather than the completeness checks:

| Code | Severity | Fires when |
|---|---|---|
| `extraction_validation_failed` | warning (error under `fail_action: reject`) | The result still violates the class JSON Schema after extraction (and after escalation, if enabled). |

#### Making a materially incomplete list fail the section — `extraction.row_shortfall_action`

A processing issue, at any severity, does not change a document's status: it is
recorded on the section, counted, and rendered in the UI, and the document still
reports `COMPLETED`. That is true of **every** incompleteness signal in the
pipeline, `error` severity included, and it is why a 1,200-row statement carrying
43 rows reported success — and, because a truncated run is *cheaper* than a
complete one, why neither status nor cost flagged it.

`extraction.row_shortfall_action` is how a deployment makes the
`extraction_rows_below_ocr_estimate` detection decide the outcome:

| Value | Outcome |
|---|---|
| `warn` (default) | Record the issue and report success. |
| `fail` | The rows that *were* extracted, the issue and the processing report are written to the section's `result.json` first; the section then fails with `ExtractionOutputIncomplete`, which is deterministic and in no `Retry` list, so it fails once and in seconds. The document's status is `FAILED`, the Step Functions cause is the sentence naming the rows extracted, the OCR row estimate and the remedy, and the section's own record carries both that shortfall issue and `extraction_failed` — see below. |

It does not change **when** the shortfall is detected — the floor of 30 matching
OCR rows and the "fewer than half" ratio are identical under both values, so the
sections that fail under `fail` are exactly the ones that warn under `warn`. And
it is not Simple-mode-only: the check and the outcome are shared by both modes,
because a truncated Advanced section tells the same lie. Advanced mode shards, so
it reaches this far less often.

⚠️ **It governs `extraction_rows_below_ocr_estimate` and nothing else.** The
sibling `extraction_partial_row_shortfall`, which covers the band between "fewer
rows than the OCR tables hold" and "fewer than half of them", is `warning`
severity under **both** values and is not reachable by this knob. That is
deliberate rather than an omission: a deployment that set `fail` chose it against
the half-ratio bar, and widening the knob to the new band would start failing
documents that complete today. Whether a *materially* short extraction ought to
fail at some bar other than a half is an open product question; what the new code
changes is only whether the loss is **reported**.

##### Where a failed section shows up

A section whose extraction **failed** is recorded on the section itself, so the
document's Sections panel shows which section failed and why — as **Failed** in the
Status column, distinct from the **Incomplete** a section that was flagged but
accepted shows. That applies to every raising extraction failure, not only a row
shortfall: `ExtractionInputTooLarge`, `ExtractionImageRejected`,
`ModelInvalidToolUseSequence` and `ExtractionOutputIncomplete` all leave an
error-severity `extraction_failed` issue whose `root_cause` is the exception's own
explanation and remedy — the same sentence the Step Functions cause reports, which
is unchanged.

Two issues appear together under `row_shortfall_action: fail`, and they say
different things. `extraction_rows_below_ocr_estimate` names what was lost and how
to accept it; `extraction_failed` says the section did not succeed. The first
cannot carry that on its own, because it is written at `warning` severity under
`warn` — where the document completes — and at `error` under `fail`.

The rows that were extracted are still in the section's `result.json` and the
section still points at it, so a partial result stays readable in the Visual
Editor rather than being discarded with the failure.

**A content-filter block fails only its own section.** When Amazon Bedrock's
content filter withholds the extraction model's reply for a section (a
`ValidationException` saying the output was blocked by the content filtering
policy), extraction records an error-severity `extraction_failed` issue on that
section, naming the block, and writes an empty result for it. Advanced mode
regenerates a blocked reply a few times before giving up; Simple mode does not
retry it. The section shows as **Failed** and has no extracted fields; the other
sections keep their results and the document completes. The confidence pass
reports the section as unscored with the same reason. Bedrock can also withhold a
reply without an error, ending it with the stop reason `content_filtered`, or
`guardrail_intervened` when the stack has a guardrail configured (the
`BedrockGuardrailId` and `BedrockGuardrailVersion` stack parameters); the reply is
then empty, cut short, or the guardrail's own message. Extraction, classification,
the confidence pass and summarization handle that as the same block, and the issue
names the stop reason. A guardrail can block the request before the model sees it,
so its issue says the guardrail blocked the request or withheld the reply, and
advises reviewing the guardrail's policies, since a different model meets the same
guardrail. ⚠️ `guardrail_intervened` counts as a block only when the response's
guardrail trace shows a policy that blocked: a guardrail that only masked
sensitive information stops with the same reason, and its masked reply is used as
the answer. In the confidence pass a withheld reply for one batch of list rows
leaves only those rows unscored; the other batches keep their scores. The call that
was withheld was still billed, and its tokens are counted in the document's
metering. With Review Routing on
(`hitl.enabled: true`), the failed section holds the document for review. With
review queues, the built-in routing rule **Failed extractions**
(`builtin-extraction-failed`, which tests the input `extraction_failed_count`) sends
the document to the Default queue, and the review item carries an **Extraction
failed** review reason on that section. A profile whose routing table no longer has
that routing rule holds the document only when another of its routing rules matches
it (see [The built-in routing rules](./review-routing.md#the-built-in-routing-rules)).
When the Default queue is off, the section is marked pending review on the document
page. The section has no fields and no confidence scores, so it raises no confidence
alert; the required fields of its class are missing too, which is why the routing
rule for failed extractions is tried first. With Review Routing off the document
completes; find such documents by the section's **Failed**
status, and expect evaluation to score that section's fields as missed. Classification, the confidence pass and summarization
handle a block on their own model call the same way: see
[Classification](./classification.md#pages-classification-could-not-classify) and
[Summarization Configuration](./configuration.md#summarization-configuration). This applies to extraction run inside the extraction function. A block
inside one shard of a section sharded through the Distributed Map
(`ExtractionShardMap`) still fails the document, as any failed shard does, and
that includes a reply withheld by stop reason.

**A transient failure is not marked.** A throttle or a read timeout is retried by
the state machine, so flagging the section would show it failed for as long as that
ladder runs and then clear itself. Only a failure that will not be retried is
recorded. If a retry ladder exhausts every attempt, the document fails with the
explanation in the Step Functions cause and the section is not flagged.

**A very long explanation is abridged in the middle.** A processing issue's details
are bounded (4 KB for the technical cause, 1 KB per value in its structured payload,
both in bytes) because they all share one DynamoDB record with every other issue on
the section, and some exceptions echo extracted document content — a schema-validation
failure on a 900-row list renders the whole list into its message, about 57,000
characters per failing field. What is removed is the middle, so the failure at the
start and the remedy at the end both survive. The unabridged text is in the section's
`result.json` and in the CloudWatch log for the step.

One case is abridged from a place you might not expect. A classification issue puts
the section's page list at the **end** of its technical cause, so on a section with
more than about 530 pages the abridgement falls inside that list rather than after it.
Nothing is lost: the same page ids are in the issue's structured payload and in its
one-line message, both of which the Sections panel shows.

##### Why `fail` is opt-in, and what to check before turning it on

Not caution — a property of the evidence. Matching is on **width only** and
matched tables are **summed over the whole section**, so any table whose column
count happens to equal the list item's property count is counted as evidence
about that list. For a 2- or 3-property array that models an **entity group**
rather than table rows, that evidence has no legitimate contribution at all, and
a group-shaped array is structurally indistinguishable from a row-shaped one.

The default preset shows it. `Bank-Statement.account_summary` has two properties
(`summary_desc`, `summary_amount`). A monthly statement carries a five-row
two-column Account Summary, a sixty-row five-column transaction table, and a
31-row two-column **Daily Balance** table. A fully correct extraction — all five
summary rows, all sixty transactions — scores `5 / 38 = 0.13` on
`account_summary`, because the Daily Balance table's rows are summed into its
evidence. Under `warn` that is a spurious warning; under `fail` it is a lost
document, and the long transaction list the check exists for passes cleanly.

Several fields of this shape ship in the config library — `account_summary`,
`W2.codes`, `Payslip.FederalTaxes` / `StateTaxes` / `CityTaxes` and
`Medical-Insurance-Invoice.Charges` — and of the narrow arrays in presets with
`TABLES` on, only `Transactions` genuinely models table rows. Three further shapes produce the same spurious failure and are
tracked for narrowing: sibling lists whose property counts *differ* (the
same-width grouping that stops Deposits and Withdrawals accusing each other keys
on equality, so one extra property on one sibling disables it); a nested optional
sub-list, which replaces its parent as the compared target so the parent's own
completeness supplies the evidence that fails it; and any list nested under a
plain object property, which is never compared at all.

##### `maxItems` bounds the evidence, and is the per-field remedy

A declared `maxItems` on a list field is a ceiling on `expected`. If the schema
says a list holds at most fifteen rows and extraction returned fifteen, the
extraction is complete by the config author's own definition, so OCR evidence
above the ceiling is not evidence of a shortfall: a `maxItems: 15` list beside a
40-row table is compared against 15 rather than against the table's 41.
`extraction.validation` already treats trimming a list to its `maxItems` as a
*correction* rather than a loss; this is the same reading.

Three properties of the bound are worth knowing before you rely on it:

- **A width group is bounded only when every list in it declares a ceiling.**
  Lists of the same item-property count share the OCR evidence and are judged as
  one group, so a single undeclared sibling leaves the group's legitimate total
  unbounded and the evidence is used as-is. When every member declares one, the
  group's ceiling is their **sum**.
- ⚠️ **A ceiling below 30 rows takes the field out of the check entirely,** because
  the check only applies where the compared figure is at least 30 rows. Be clear
  about what that costs: it is not only that a small list cannot lose 30 rows, it is
  that a shortfall *relative to the ceiling* also goes unreported — 2 rows extracted
  against a declared `maxItems: 15` is silent, and it was reported before. That is
  the price of `maxItems` being able to take a field out of the check at all, which
  is what makes it a usable per-field opt-out for a group-shaped array such as
  `account_summary`, alongside the sibling protection above. Use it deliberately
  rather than as a side effect of declaring a small bound.
- ⚠️ **A ceiling lower than the rows a document really holds weakens the check in
  proportion, at every size,** because the ceiling *is* the denominator — this is
  not confined to the sub-30 case above. On an 800-row statement, 43 extracted rows
  are a shortfall against the OCR evidence and are *not* a shortfall against a
  declared `maxItems: 80`; with `maxItems: 100`, 50 rows of 500 are silent. So
  declare a ceiling your longest expected document can actually reach, and treat
  `maxItems` as a statement about the data rather than as a tuning knob for this
  check.

**So before setting `fail`:** confirm every array-of-object field in your classes
models table rows rather than an entity group, and that no unrelated table in the
same section shares a width with one of them; where one does, declaring `maxItems`
on the group-shaped field bounds it. `fail` is the right setting for a corpus of
long transaction lists, which is the case it was built for. The remaining
narrowing — which is what would let `fail` be the default — is tracked in
[issue #1046](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1046).

##### `fail` does not cover a list that lost *every* row

⚠️ **`row_shortfall_action: fail` is the only thing deciding the outcome here, and
under it a document that lost 95% of its rows fails while one that lost 100%
completes.** This is worth knowing before you rely on the setting, because the
uncovered case is the worse one.

A width group in which *every* list came back empty is not compared against the
OCR evidence at all. It is reported by `extraction_incomplete`, which is a
warning, and a warning cannot change a document's status — so a section whose OCR
evidences 800 table rows and whose list came back `[]` completes, while the same
section returning 43 of those rows fails.

One other setting does reach the empty case, in **Advanced** mode only: a schema
`minItems` floor, which the agent's tool boundary enforces, so `[]` is rejected
there and a floor the section cannot reach fails it. That is a different mechanism
with a different cost — read
[`minItems` in Simple vs Advanced mode](#minitems-on-a-list-field--a-warning-in-simple-mode-a-hard-floor-in-advanced)
before reaching for it, because it discards the rows rather than saving them. The
rest of this section describes the behaviour with no such floor in force, which is
every shipped preset.

Both populations are real, and the empty one is larger. Of the 3,631 recorded
`COMPLETED` benchmark runs that reach this check's population — the section's OCR
text evidences at least 30 table rows of the list's shape — **99 returned zero
rows** against 65 with partial loss, so `fail` catches the smaller of the two.

**Why it is left that way.** A genuinely empty list is a common, legitimate
outcome — an account with no fees, a statement period with no deposits — and the
check cannot tell it apart from total loss, whereas "43 of 800" has no innocent
reading. Extending the failure to the empty case would therefore fail correct
documents, and the over-attribution described above applies *more* strongly there,
because an empty list scores 0 against whatever evidence is attributed to it. The
recorded corpus cannot bound the false-failure rate either: it contains no
legitimately-empty-list documents that also carry a same-width table, so the case
needs its own measurement. Both that measurement and the narrowing it depends on
are tracked in
[issue #1046](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1046).

**What to do in the meantime.** Treat `extraction_incomplete` on a class you
expect rows from as equivalent in severity to a row shortfall. It reaches the
document list's **Processing Issues** column, the **Processing Report** tab, and
the tracking table's sparse `HasProcessingIssues` attribute, so it is filterable —
which is what has to substitute for document status here.

#### `minItems` on a list field — a warning in Simple mode, a hard floor in Advanced

No shipped preset sets `minItems`; it is something you add.

```yaml
Transactions:
  type: array
  # A floor declares that a document under it is a FAILURE, so pick one no
  # legitimate document of the class falls below — for a statement corpus whose
  # shortest month still carries dozens of rows, a floor well under that count.
  # `minItems: 1` is the value to think twice about: it fails every document
  # whose list is legitimately empty. Read the Advanced-mode note below before
  # setting any floor there.
  minItems: 20
  items: { … }
```

`minItems` is the one completeness signal with **no false positives by
construction**, because the schema author declared the floor rather than a heuristic
inferring it. What it *costs* is not the same in the two extraction modes, and the
difference decides how you should pick the number:

| | Simple (`extraction.mode: simple`) | Advanced (`extraction.mode: advanced`) |
|---|---|---|
| Where the floor is checked | after extraction, on the returned result | **inside** the extraction loop, at the agent's tool boundary — and **per shard** when the section shards |
| A list under the floor | raises `extraction_list_truncated` (**warning**) and, when `extraction.validation.enabled` is on (the default since config format 0.7), a schema violation in `metadata.validation` / `extraction_validation_failed` | is **rejected**; the agent gets a bounded number of correction rounds, and if it still cannot reach the floor the extraction **fails** |
| The rows that were extracted | kept, and visible in the section result | **discarded** — a failed extraction writes no `inference_result` |
| Document status | unchanged: `COMPLETED` | the section fails, so the document fails |

**In Simple mode `minItems` buys visibility and nothing else.** No processing
issue changes a document's status *by virtue of its severity* — including the
`error`-severity `extraction_rows_below_ocr_estimate` above, which fails its
section by **raising** rather than by being an error — and the strongest thing
`extraction.validation.fail_action: reject` does is record
`parsing_succeeded: false`, which the Processing Report and the UI's Processing
Report tab read and the status path does not. So the value is that the loss becomes
something you can filter and alert on, and
`extraction.row_shortfall_action: fail` above is what decides the outcome.

⚠️ **In Advanced mode `minItems` is a hard floor, and an unreachable one costs the
document.** The Pydantic model the agent fills carries the constraint (only scalar
*leaves* are made nullable for transport, not the list bounds), so a short list is
rejected where it is produced. The correction rounds are whole-section agent turns
and each is billed; when they run out, the section fails with *Failed to generate
valid structured output*, carrying no rows and no diagnosis of what was short. That
is a **worse** outcome than `row_shortfall_action: fail`, which writes the partial
rows, the error-severity issue and the Processing Report first and only then fails
the section.

So, in Advanced mode:

- **Set a floor you are willing to fail the document on.** `minItems: 1` on a list
  that is sometimes legitimately empty will fail those documents. A floor near the
  true row count on a corpus where the agent occasionally falls a row short will
  fail those too.
- **If what you want is a signal rather than a failure, use
  `extraction.row_shortfall_action`** — it keeps the data and the explanation.

⚠️ **A whole-section floor cannot be satisfied by any shard, and Advanced mode
shards on the shipped defaults.** This is the ordinary case rather than an edge
case: `max_concurrent_batches` ships at **10** — in `base-extraction.yaml` and in
the Advanced extraction settings the Configuration editor renders — so choosing
Advanced mode is the whole of the opt-in. Sharding then engages whenever the
section exceeds one shard's budget, which at the shipped `max_pages_per_shard: 5`
means any section over **five** pages of ordinary text, and fewer pages when they
are dense enough to fill the shard token budget. Each shard agent's extraction tool
is built from a model that carries **the whole section's row-count bounds**, so the
floor is enforced *per shard*, not at the merge. A shard sees only its page range, so
a `minItems: 100` floor on a 17-page section — four shards at the shipped defaults —
rejects every shard that holds fewer than 100 rows, and a shard over a cover page
holds none at all. The document fails even though it genuinely contains 800 rows.

There is no floor that is both useful and safe here: the only value every shard can
satisfy is no floor. The relaxed per-shard *feedback* validator, which drops
`required` and `minItems` precisely because a shard legitimately holds neither,
governs the agent's self-correction round rather than the tool boundary that rejects
the call, so it does not rescue this. So **if the section shards, do not put
`minItems` on its lists**; use `extraction.row_shortfall_action`, which is evaluated
once on the merged section and is the only completeness lever here that is
shard-aware.

**`required` behaves differently, and needs no such warning.** A shard's tool does
accept `null` for a required list or nested object, so a shard covering pages that
contain none of a required table answers `null` — the answer its instruction asks for
— and is not sent back to correct it. Presence is judged once on the *merged* section,
against the real class schema, where a null property reads as absent and is reported
by `extraction.validation` like any other required-property violation. That split is
why a `required` list is safe on a section that shards and a section-sized `minItems`
is not: a shard holding none of the rows can satisfy `required` (with `null`, or with
`[]`), and can satisfy no row-count floor at all.

Without `minItems`, the OCR-row estimate
(`extraction_rows_below_ocr_estimate`) is what catches a partial Simple-mode list — it
compares the rows extracted with the rows in the section's OCR tables of the same shape,
so 43 of 800 is reported with no `minItems` set at all. What neither signal can do is
distinguish a list that returns 10 of 1,200 rows *from a document whose OCR shows only
10 table rows* from a document that genuinely has 10: with no evidence of the missing
rows, nothing is detectable.

One case is detectable without any of them, and `extraction_output_truncated` is how:
when the response itself stopped before it finished — the model reported the output
ceiling, or the text did not parse and the repair reader found an unterminated
structure — the result is known to be a prefix regardless of what the OCR shows or
what the schema declares. That is the only certain completeness signal here; a model
that abbreviates on its own reports a clean stop, which is why the estimates above
still carry the rest of the work.

A response can also end in a **repetition loop**: the model emits the same block of
rows again and again, until the output ceiling cuts it off or it stops on its own.
Amazon Nova 2 Lite did both on a RealKIE invoice of 80 line items, measured on
2026-12-24 in four runs: twice it spent its full 64,000 output tokens and returned
about 1,020 rows, 83 and 113 of them distinct; once it stopped after 19,209 tokens
with 286 rows, 85 distinct, the last 165 a block of 42 rows repeated. Every repeated row
went on to confidence scoring, which roughly tripled the scoring tokens with Nova 2
Lite as the extraction model and doubled the cost per document in the
[extraction benchmarks](benchmark-guidance/extraction.md). Simple extraction now removes
such a loop before anything else reads the rows: the rows before the loop are kept as
they are, duplicates included, and within the loop each row is kept once. In a response
that was cut off, a list is collapsed when it ends in at least three copies of one block
covering at least ten rows. In a response the model finished, the block must hold at
least three distinct rows and the loop cover at least 30, so a run of identical rows,
such as several equal charges, is never removed. The rule reads only the rows, so a
document whose list really does end in three or more copies of the same block of
distinct rows loses the repeats too; the warning below is how a reviewer finds that
case. The section then carries an
`extraction_repeated_rows_removed` warning naming the list and the rows removed. A
model that re-emits its list out of order rather than in a repeating block (the fourth
run, 188 rows, 83 distinct) is not detected.

Simple extraction also **stops a looping response while it streams**, so the call does
not spend its whole output budget on the loop. The reply is read as it arrives, and
once one list ends in a block of at least three distinct rows repeated four times over
at least 40 rows, the stream is closed and the rows that arrived are trimmed with the
cut-off thresholds above, so a run of identical rows at the end of such a reply is
collapsed too. The stop's evidence is stronger than the trim's, because a stop cannot
see what the model would have written next. On the same invoice, measured on
2026-12-24, six of seven runs with the stop were stopped after 29,000 to 37,000
characters, about 10,000 to 12,000 output tokens, in 33 to 46 seconds, and kept 90 to
117 rows (80 to 95 distinct, against 80 in the document). The seventh ended on its own
after 13,777 tokens with 219 rows, 82 distinct, re-emitted out of order, which neither
the stop nor the trim detects. Four further runs at temperature 0 without the stop, on
the same day, all ran to the ceiling, each spending 64,000 tokens in about 190 to 210
seconds. Raising the temperature does not avoid the loop: at 0.2 three runs of four
still ran to the ceiling, and at 0.5 one of four did while the others returned 21 to 72
of the 80 rows. Nova does not offer a repetition penalty on Bedrock. A 400-row and an
800-row statement were extracted in full with the stop on (400 and 800 rows, 15,739 and
31,381 output tokens, the same as without it), and none of the 75 RealKIE ground-truth
documents (4,237 rows, the longest list 1,490 rows) would have been stopped. A wrong
stop costs more than a wrong trim, because every row and field the model had not yet
written is lost, which is why the stop asks for more evidence; a document whose list
really repeats the same block of three or more distinct rows four times over at least
40 rows would be cut there; Advanced (agentic) extraction is not stopped this way, so
it is the remedy for such a document. The section's warning then says extraction stopped the
response and that anything the model had not yet written is absent, and its
`details.stopped_on_repetition` records the evidence. The section also carries
`extraction_output_truncated`, because its result is a prefix, and that warning names
the loop as the cause and says a larger output budget would not help. Bedrock reports no token usage for
a stopped stream: its `AWS/Bedrock` CloudWatch token metrics counted nothing for such a
call, and its invocation log recorded 0 input and 0 output tokens; the solution's own
token metrics receive nothing for it either. The solution therefore meters the call
with estimates: the characters received at 3 per token (Nova 2 Lite's measured ratio on
these replies), and the prompt's text tokens plus its page images priced as described
under the pre-flight estimate above. For Amazon Nova 1 models, for an OpenAI model other than GPT-5.4,
GPT-5.5, GPT-5.6 and GPT-6 Astra (whose images are estimated by the largest OpenAI rule,
9,984 for the page above, because no rule names it), and for a model whose image token
rule is not documented, the images are left out, so the input figure is a
lower bound. Whether Bedrock bills the tokens generated before the stop could not be
measured from the account.

#### Advanced mode: an empty list is retried when the OCR proves there were rows

In Advanced (agentic) mode, one case does **not** need `minItems` to be caught.
The OCR pre-flight scan already counts Markdown pipe-table rows in the section, so
when it finds a substantial table (>30 rows) and **every** declared list field
comes back with no rows, the extraction loop rejects the result and gives the
agent an explicit correction round naming the field and the row count. If some
list is populated, the check stays quiet — the detected tables plausibly belong to
that one, and an empty sibling may be genuinely absent.

**This check needs no configuration.** It runs on every Advanced-mode section, and
in particular it is *not* behind `extraction.validation.enabled` — a guard against
silent data loss that has to be switched on protects nobody who did not already
know to look. (That argument is also why `extraction.validation.enabled` itself now
defaults to **on** as of config format 0.7; this check stays ungated regardless, so explicitly
turning validation off does not also disable a guard whose whole effect is to ask
the model to try again.) Its only effect is one more agent turn — which is billed,
so the worst case is one wasted turn on a document that genuinely has no rows inside
a detected table — and it can never fail a document.

This closes a real failure mode: an agent declined the deterministic table parser
because one column was OCR-corrupted, then returned the whole 100-row list as
`null` — treating *"I cannot map this cleanly"* as *"therefore no rows"*. The
result was schema-valid, scalar accuracy was 1.000, and the section was reported
COMPLETED. The prompt now states the rule explicitly: declining the tool obliges
the agent to extract the table directly, and one unreadable column means that
cell is `null`, not that the row or the list is dropped.

The **Processing Report** does not contradict itself over this case. With no
`minItems` no schema constraint *is* broken, so the completeness line would
otherwise read `✓ All schema constraints satisfied` immediately above the warning
that the list was empty. Instead it reads `⚠` and says which list returned no rows,
how many rows the OCR found, whether the table tool ran, and that setting
`minItems` would report the same shortfall as a schema violation as well.

---

## 9. Output Format

Confidence and geometry are appended to extraction results in the
`explainability_info` format expected by the UI. The format matches the structure
of `inference_result`, with three attribute shapes:

- **Simple attributes** — a single `{confidence, confidence_reason, confidence_threshold, geometry}` object.
- **Group attributes** — nested objects, one confidence object per sub-attribute.
- **List attributes** — an array with one confidence object per field per item (assess **each item** separately, not as an aggregate).

Complete example (all three shapes, with geometry):

```json
{
  "inference_result": {
    "StatementDate": "2024-01-31",
    "AccountDetails": { "AccountNumber": "1234567890", "RoutingNumber": "021000021" },
    "Transactions": [
      { "Date": "2024-01-15", "Description": "Direct Deposit - Salary", "Amount": "3500.00" },
      { "Date": "2024-01-20", "Description": "ATM Withdrawal", "Amount": "-200.00" }
    ]
  },
  "explainability_info": [
    {
      "StatementDate": {
        "confidence": 0.95,
        "confidence_reason": "Statement date clearly printed in header",
        "confidence_threshold": 0.85,
        "geometry": [{ "boundingBox": {"top": 0.1, "left": 0.1, "width": 0.15, "height": 0.03}, "page": 1 }]
      },
      "AccountDetails": {
        "AccountNumber": {
          "confidence": 0.90,
          "confidence_reason": "Account number clearly visible in account section",
          "confidence_threshold": 0.90,
          "geometry": [{ "boundingBox": {"top": 0.15, "left": 0.2, "width": 0.25, "height": 0.04}, "page": 1 }]
        },
        "RoutingNumber": {
          "confidence": 0.85,
          "confidence_reason": "Routing number printed clearly below account number",
          "confidence_threshold": 0.90,
          "geometry": [{ "boundingBox": {"top": 0.2, "left": 0.2, "width": 0.2, "height": 0.03}, "page": 1 }]
        }
      },
      "Transactions": [
        {
          "Date": {
            "confidence": 0.95, "confidence_reason": "Transaction date clearly printed", "confidence_threshold": 0.80,
            "geometry": [{ "boundingBox": {"top": 0.3, "left": 0.1, "width": 0.12, "height": 0.025}, "page": 1 }]
          },
          "Description": {
            "confidence": 0.88, "confidence_reason": "Description text is clear and complete", "confidence_threshold": 0.75,
            "geometry": [{ "boundingBox": {"top": 0.3, "left": 0.25, "width": 0.35, "height": 0.025}, "page": 1 }]
          },
          "Amount": {
            "confidence": 0.92, "confidence_reason": "Amount properly aligned in currency format", "confidence_threshold": 0.85,
            "geometry": [{ "boundingBox": {"top": 0.3, "left": 0.65, "width": 0.15, "height": 0.025}, "page": 1 }]
          }
        }
      ]
    }
  ],
  "metadata": {
    "assessment_time_seconds": 4.12,
    "assessment_parsing_succeeded": true
  }
}
```

**Response requirements:** match the extraction structure exactly; assess each
list item separately; provide confidence for each sub-attribute of a group; each
assessment includes `confidence` (0.0–1.0) and optionally `confidence_reason`;
the system automatically adds `confidence_threshold` from configuration.

---

## 10. Best Practices

**Extraction**

1. **Choose the mode by list size, not by environment.** Use Advanced (agentic) for sections that can hold more than about 400 list rows, for very large documents, and where you need strict schema validation; use Simple otherwise. On real labelled forms Simple was as accurate at about half the cost ([§0](#extraction-mode-simple-vs-advanced)).
2. **Write clear attribute descriptions** — detail where and how information appears; more specific descriptions yield better extraction (and, in agentic mode, stronger Pydantic validation).
3. **Balance precision vs recall** based on whether false positives or false negatives hurt more for your use case.
4. **Optimize few-shot examples** — diverse, representative examples covering common variations and edge cases.
5. **Use CachePoint strategically** — cache static content, isolate dynamic content, place the tag right before document text.
6. **Optimize image dimensions** — original resolution for forms/tables; smaller for simple text at high volume.
7. **Separate classes for very different layouts** of the same document type.
8. **Test end-to-end** with the full OCR → classification → extraction pipeline.
9. **Choose models by measurement** — the shipped default (Claude Sonnet 5) returned every row in Advanced mode at every document size tested, up to 3,200 rows; Claude Opus 5.5 was exact on every row it returned and complete on 132 of the grid's 133 runs, in both modes, for 64% more (its one short run was a reply withheld by Bedrock's content filter). Amazon Nova Lite and Nova Pro completed every Simple-mode run but returned about half of the rows (mean recall 0.5089 and 0.4959), and neither completes Advanced mode, so use them only for short forms of about one page ([config-guidance §5.1](./benchmarking/config-guidance.md#51-extraction-model--the-full-grid), [§5.5](./benchmarking/config-guidance.md#55-recommendations-by-document-profile)).

**Confidence & geometry**

1. **Be specific about high vs low confidence** in prompts; include reasoning examples.
2. **Cost management** — disable confidence for non-critical classes (`enabled: false`); start text-only before adding images; monitor token usage.
3. **Model selection** — keep the default (Amazon Nova Lite) unless the score gates human review on documents that produce wrong values; Claude Sonnet 5 is the only measured confidence model that lowered its score on wrong values, at 1.91× the grid cost ([config-guidance §5.4](./benchmarking/config-guidance.md#54-confidence-model)). Use `temperature: 0` for deterministic scoring.
4. **Risk-based thresholds** — set them with the confidence model in mind and check them on labelled documents; with the default model a 0.9 threshold flagged nothing on the benchmark grid (see the threshold best practices in [§6](#6-confidence-thresholds)). Use per-attribute overrides where needed.
5. **Keep `ocr_only` geometry** (the default) unless you have a specific reason — it is cheaper and more accurate than LLM boxes.
6. **Lower `list_batch_size`** for large lists only if a chunk under-enumerates — it is a ceiling on a derived size, so raising it does not cut the inference count.
7. **Route below-threshold fields to [Human Review](human-review.md).**

---

## 11. Troubleshooting

**Confidence not running**

- Verify `extraction.confidence.enabled: true` and `mode` is not `off`.
- Confirm the assessment Lambda deployed successfully.
- For agentic + `separate`/`integrated`, remember the standalone step is intentionally bypassed (intelligent skip) once extraction writes `explainability_info` — this is expected, not a failure.

**`Model produced invalid sequence as part of ToolUse` (Advanced extraction)**

- The configured extraction model emitted a `toolUse` block Bedrock rejected
  mid-stream. The same request on the same model reproduces it, so it is **treated as
  deterministic rather than transient** and is not retried
  ([#895](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/895)).
  The failure message names the model and lists models measured on this path.
- Remedies: reduce `extraction.agentic.shard_token_budget` /
  `extraction.agentic.max_pages_per_shard` so each call emits less; set
  `extraction.model` (or a class's `x-aws-idp-extraction-model` override) to a model
  measured on this path; or set `extraction.mode: simple`, which needs no tool use in
  its default configuration. Amazon Nova Lite in particular has not completed the
  Advanced path — see
  [Supported models for agentic extraction](#supported-models-for-agentic-extraction).
- **Inference parameters are not the lever here, despite what AWS's
  [Nova tool-use troubleshooting guide](https://docs.aws.amazon.com/nova/latest/userguide/tools-troubleshooting.html)
  suggests.** Greedy decoding leaves Nova Lite's failure rate statistically
  unchanged, and the shape of the request is what determines the outcome. See the
  note under [Supported models for agentic extraction](#supported-models-for-agentic-extraction)
  and [Greedy decoding and invalid tool-use sequences](benchmarking/studies/greedy-decoding-tool-use.md).

**Template errors**

- Ensure `task_prompt` is defined.
- Validate placeholder syntax; use **exactly one** `{DOCUMENT_IMAGE}` when using images (`"found N occurrences, but exactly 1 is required"`).

**Poor confidence scores**

- Review prompt clarity/specificity; add domain-specific guidance.
- Validate OCR quality and the `{OCR_TEXT_CONFIDENCE}` data.

**High costs**

- Monitor token usage in CloudWatch logs.
- Prefer text-only assessment; trim unnecessary prompt context.
- Use large-list **batching** (Simple + separate) rather than one oversized inference.

**No bounding boxes generated**

- In `ocr_only`/`llm_grounded`, geometry is advisory — a field with no confident OCR match simply has none. Check that OCR provides geometry (`geometryAvailable`) and that `pageData.json` exists for the document.
- In `llm`/`llm_grounded`, confirm the prompt requests `bbox`/`page` data and the model returns valid `[x1, y1, x2, y2]` in 0–1000 scale with 1-based page numbers.
- `geometry.mode: off` produces no geometry by design.

**Invalid coordinates**

- Ensure LLM boxes are in 0–1000 range; reversed coordinates are auto-corrected, malformed ones dropped.

**Confidence threshold / UI issues**

- Verify `confidence_threshold` values are between 0.0 and 1.0 and present in `explainability_info`.
- Confirm color coding (green/red/black) and nested-data display.

**Key metrics to monitor**

- `InputDocumentsForAssessment`, `assessment_time_seconds`, `assessment_parsing_succeeded`, and token-consumption logs in CloudWatch.

---

## Related Documentation

- [Human Review](human-review.md) — HITL workflow and review UI
- [Few-Shot Examples](few-shot-examples.md) — building example sets
- [Decision Models](decision-models.md) — `extraction.confidence.method: decision_model`
- [Configuration Guide](configuration.md) — configuration schema details
- [Granular Assessment Retirement](migration-granular-retirement.md) — v0.6 migration notes
- [OpenAI GPT-5.x Models](openai-models.md) — non-agentic-only model support
- [Classification](classification.md) — excluding static pages
- [Web UI](web-ui.md) — UI integration and display
- [Pipeline Mode Reference](pattern-2.md) — Pipeline mode details
