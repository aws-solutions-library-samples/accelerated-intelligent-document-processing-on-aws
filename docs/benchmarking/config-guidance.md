---
title: "Configuration Guidance"
description: "Measured guidance for choosing configuration options, from the benchmark suite"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

> **This is the evergreen "which configuration should I pick?" paper** — a cross-config
> comparison measured on the release named below. Releases after that one were not
> re-measured for this paper, so its figures describe that release. For
> **release-over-release** comparisons (is the upgrade safe / cheaper / faster?), see
> the [Release Benchmark Audit Trail](releases/).

# GenAIIDP Configuration Guidance — Empirical Guidance for Document Extraction at Scale

**Release:** v0.7.1 edition · **Region:** us-west-2 · **Stack:** `IDPUpg070071`, created
from the published `idp-main_0.7.0.yaml` and upgraded in place to the published
`idp-main_0.7.1.yaml` (the [v0.7.1 release-validation record](../release-validation/v0.7.1.md)
carries its provenance); every pipeline result set records the harness commit `7d75d18923`
(the `v0.7.1` tag plus the version bump) and `meta.stack_version` `0.7.1` ·
**Models:** extraction Claude Sonnet 4.6 — **the cross-version control, not the shipped
default** — in §2–§4 and §7; the extraction, classification and confidence models are
*varied* in §5 · classification Nova 2 Lite (the shipped default) · confidence Nova Lite
(the shipped default) · summarization disabled (unscored)
**Pricing:** `config_library/pricing.yaml` sha256 `4ba0c351a85f…`, the hash every result set
of this edition records in its `meta`. Costs are each run's metered usage, read from the
stack's tracking table and priced with that file. They do **not** come from the reporting
bucket, so the reporting writes this release dropped under Amazon S3 `SlowDown`
(fixed by [#3272](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/pull/3272))
do not affect any cost on this page. Figures quoted from the v0.6.16 edition for comparison
were priced with sha256 `7a617cea2aa5…`; the two files differ in the Claude Opus `us.` rows
(the regional band, 1.1× the `global.` rates, since
[#2812](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2812))
and the AWS Lambda rate (arm64), so a dollar difference across the two editions mixes price
and usage.
**Measured:** runs launched 2026-12-31 02:41 to 13:17 UTC and scored 15:00 to 15:45 UTC —
**3,659 scored rows across 31 pipeline result sets** (2,821 synthetic runs and 838
reference-corpus documents, $1,793.18 by the rows' own cost), on one stack at one build, six
to eleven suites at a time.

⚠️ **Two models' cost figures are lower bounds wherever a request may have crossed a price
band.** `pricing.yaml` holds one flat rate per model, and that is wrong for two of the swept
models:

- **Claude Haiku 5.5** is billed 5× on every token type for a request above 100,000 input
  tokens.
- **GPT-6 Astra** moves to a long-context band for a request above 272,000 input tokens.

On this edition's grid the bound can be narrowed. Every **simple-mode** run of either model
used fewer input tokens in its whole extraction phase than the band threshold (at most
114,338 for Haiku 5.5 on the 17-page document, 74,008 below it, and at most 192,794 for
Astra), so no single request in those runs can have crossed it, and their figures are true
measurements. **Advanced-mode** runs make many requests whose individual sizes the metering
does not record, so their figures, and every grid total that includes them, stay lower
bounds. Where this page compares Haiku 5.5 or Astra on cost over advanced runs it states two
dollar figures and a **one-sided bound** ("at least X% less") in the direction the bias
allows. Claude Sonnet 5, **Sonnet 5.5** and **Sonnet 5.6** are priced identically on input
and output ($2.20/$11.00 per MTok, `us.`) and the two newer models are half the price on
cache reads, so the three compare directly. Claude Opus 5, 5.5 and 5.6 are all priced at the
`us.` regional band, so they compare directly with each other too. See each model's row in
[Benchmarking](index.md#which-models-are-actually-measured).

⚠️ **The two `core-bda-*` cells now run Blueprint mode, and are therefore reported apart from
everything else.** On every earlier edition these cells ran Pipeline mode, because no Amazon
Bedrock Data Automation (BDA) project was linked to their configuration profiles; the harness
now links one, and every one of this edition's 333 runs of those cells took the BDA branch
(`processing_path: bda`). In Blueprint mode BDA classifies and extracts the document itself,
so the extraction, classification and confidence models a suite varies, and the extraction
mode and assessment setting the two cells differ by, are not used. Their rows are left out of
every pipeline table and model comparison below and pooled in [§2e](#2e-blueprint-mode-the-first-measurement),
which is the **first measurement of Blueprint mode in this paper**. The BDA rows of the
v0.6.16 and earlier editions were Pipeline-mode runs and are not a Blueprint mode baseline.

### Scope of this edition

Every number in the sections below is measured on v0.7.1 unless the section's first sentence
says otherwise. **This is a trimmed refresh**: the suites named "not re-measured" below did
not run on this release, and their sections keep the v0.6.16 (or earlier) figures.

| Section | On v0.7.1? | Data |
|---|---|---|
| §2 configuration matrix (21 cells × 7 synthetic docs) | ✅ re-measured | `core` synthetic slice: 147 runs, of which **133 are the 19 Pipeline-mode cells** (all completed, exact ground truth) and 14 the two Blueprint mode cells (§2e). At the **control** model — the suite carries no model override, so §2 is a cross-*configuration* result and the shipped default's own grid is §5.1's. The grid gained the structured-outputs pair (`so-off`, `so-on`) since the v0.6.16 edition |
| §2c real-corpus accuracy | ✅ **re-measured, ONE arm** | `core` reference slice — **838 scored rows**: 760 Pipeline-mode documents (19 cells × 2 corpora × 20) and 78 Blueprint mode documents (2 of 80 not scored). At the **control** model only; the v0.6.8 two-model pair is carried over and says so |
| §2d ExtractBench Pro, Simple and Advanced at the shipped defaults | ❌ **not re-measured here** | measured on the 0.7.1 development build at commit `94f32a9`; `benchmarks/results/v0.7.1/extractbenchpro/`. Its benchmark, EX-17, is re-measured on [Benchmarks by Problem Set](../benchmark-guidance/extraction.md#agentic-extraction-on-hard-documents) |
| §2e Blueprint mode | ✅ **first measurement** | the `core-bda-*` cells of 21 result sets pooled: 255 synthetic runs and 78 reference-corpus documents |
| §2.1 integrated + simple hazard | ✅ re-measured, one model per mode | `intconf` (8 runs, **control** model) and `advverify__extraction-model-sonnet5` (8 runs, shipped default), **4 repeats** per cell — **neither hazard observed**, 8/8 each |
| §3 scaling | ✅ **re-measured, 3 repeats, control only** | `scaling` (42 runs, 25 → 3,200 rows). Sonnet 5 at the 3,200-row point is §5.2's `astracap` |
| §4 cost level and variance | ✅ re-measured | `cost` (control) and `cost__extraction-model-sonnet5`, n=5 per cell, 25 runs each, all 50 complete at recall 1.000 |
| §5.1 extraction-model sweep | ✅ **all 11 models** | `coresynth__extraction-model-*` for `sonnet5`, `sonnet5-1m`, `sonnet55`, `sonnet56`, `haiku55`, `opus5`, `opus55`, `opus56`, `astra` (133 Pipeline-mode runs each; **Sonnet 5.6 and Opus 5.6 for the first time**); `simplegrid__extraction-model-*` for `nova-lite` and `nova-pro` (56 Pipeline-mode runs each — neither finishes the agentic path, #895), with `simplegrid` as their comparable control |
| §5.2 premium head-to-head | ⚠️ **two of the three pairs** | `astravalue` (100 runs) and `astracap` (12 — **2 repeats** per cell, the committed default) re-measured. **`opus55value` did not run**; its subsection keeps the v0.6.16 figures and says so, and §5.1's grid carries the Opus 5.5 / Opus 5 comparison on this release |
| §5.3 classification model | ✅ **all 3** | `nova_2_lite` (default), `sonnet5`, `haiku55`, 133 Pipeline-mode runs each |
| §5.4 confidence model | ✅ **all 3** | `nova_lite` (default), `nova_2_lite`, `sonnet5`, 133 Pipeline-mode runs each, plus the offline calibration report over them |
| §5.5 recommendations by document profile | ✅ re-derived | from §3, §5.1, §5.2 and the per-document breakdown of §5.1's arms |
| §5.6 classification granularity, modality and strategy | ❌ **not re-measured** | `clsvariants` did not run; the section keeps the v0.6.16 figures |
| §6 standing hazards and backlog | ✅ re-measured | `intconf`, `advverify__extraction-model-sonnet5` — **neither observed**, 8/8 each — and every backlog item re-read against this edition's grids |
| §7 knob A/Bs | ⚠️ **the knobs 0.7.1 touched, plus the grid's arms** | re-measured: `sizerab` (three arms), `midetectadv` (multi-instance detection on sharded Advanced, #772), `advscale` (the Advanced cell across the large documents, under the new `single_agent_token_limit` default), and the restatement and structured-outputs arms inside `core`. **Not re-measured**: `enforcement`, `enforcecost`, `forcing`, `boundaryab`, `boundary` (their subsections keep the v0.6.16 figures) and `multiinstance` (v0.6.8 figures) |

Knob changes in the 0.7.1 `CHANGELOG.md` that **no suite measures**, so nothing on this page
measures them: the opt-in correction pass for sharded Advanced extraction (measured on the
development build in §2d), `x-aws-idp-row-key` shard merge, `packet.schema_enforcement` for
packet classification, section vector search, the Distributed Map path for documents of more
than 30 sections, and the Simple extraction repetition-loop stop (Nova 2 Lite is not on the
extraction axis).

⚠️ **`typed_accuracy` is absent from every table in this edition, and that is a gap rather
than a choice.** It is defined only for a document whose truth declares typed scalar
fields, which is the `kv_form` generator alone, and no `kv_form` document ran in this
edition ([#1490](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1490)).
It is the one metric that would separate a value extracted with the right *type* from one
that merely matches as a string.

Appendix A lists the exact directory behind every section.

> Reproducible via the `benchmarks/` harness (run the `run-benchmarks` skill). Every number
> here is produced from live runs by `benchmarks/harness/aggregate.py` (and, for §5.6,
> `benchmarks/harness/run_classification_bench.py`); none are recalled from memory. The data
> for every re-measured section is in the working tree under `benchmarks/results/v0.7.1/`,
> and the v0.6.16 sets the carried-over sections cite are beside it under
> `benchmarks/results/v0.6.16/` — see Appendix A for the exact directory per section. Per
> [`benchmarks/results/RETENTION.md`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/benchmarks/results/RETENTION.md)
> only one complete set is retained per release; the v0.6.8 slices the oldest carried-over
> blocks cite are in git history (`git checkout <sha> -- benchmarks/results/v0.6.8/`).
>
> **How the measurement differs from the v0.6.16 edition.** The scorer did not change. The
> grid has 21 cells instead of 19 (the structured-outputs pair), and the two Blueprint mode
> cells ran Blueprint mode for the first time, so every pipeline figure below is over the 19
> Pipeline-mode cells and the Blueprint cells are in §2e. `intconf` and `advverify` ran at
> their committed 4 repeats (v0.6.16: 3); `scaling` at 3 repeats, above its committed 1, as
> in the v0.6.16 edition; `astracap` at its committed 2 (v0.6.16: 3). Every suite was
> validated against v0.7.0, the release the stack was created from. One suite's first launch
> died on a transient Amazon DynamoDB error in the harness's own polling, after 16 of 147
> runs; it was relaunched in full, and the scored `coresynth__extraction-model-sonnet5` set is
> the relaunch.

## Abstract

We benchmark the GenAI IDP accelerator across a controlled matrix of **configuration
options** (OCR backend, extraction mode, assessment mode, the feature-option arms, the
extraction, classification and confidence **models**, Blueprint mode, and the
classification **granularity, modality and strategy**) and **document types and sizes**
(synthetic documents with exact ground truth, plus three real labelled corpora). We quantify
seven dimensions per configuration: success/failure, list completeness, per-row field
accuracy, confidence calibration, latency, token use, and cost.

Headline results at v0.7.1:

1. **Claude Sonnet 5.6 is the only arm at ceiling on the whole grid at the default's
   price.** It completed 133 of 133 Pipeline-mode runs at **recall 1.0000 and cell accuracy
   1.0000 over all 83,790 `cells_compared`**, for **$60.59** over the grid, against the
   shipped default Claude Sonnet 5's recall 0.9876 over 81,154 cells for $61.76 — the two are
   priced identically on input and output, so that is 2% less on one draw per cell. Claude
   Opus 5 is also at 1.0000 / 1.0000 over the full 83,790, for **$119.14, 1.97× Sonnet 5.6**.
   No premium arm beat Sonnet 5.6 on any document of the grid (§5.1, §5.5).
2. **The premium models did not earn their price on any profile measured.** Opus 5.6 and
   GPT-6 Astra reach recall 1.0000 but lose one configuration cell's values (cell accuracy
   0.9925 over 83,790), at $98.51 and at least $150.25, 1.63× and at least 2.48× Sonnet 5.6.
   On the 66-page, 3,200-row document only advanced mode completes, and there Sonnet 5 costs
   $1.66–2.22 against Astra's $2.12–4.32 per document (§5.1, §5.2).
3. **The shipped default's simple-mode truncation on the 17-page document is much rarer than
   on v0.6.16, and still reports success.** Sonnet 5 returned all 800 rows on **12 of 14**
   simple-mode runs of `large_narrow` (v0.6.16: 6 of 13) and 141 rows on the other 2, each
   `COMPLETED` and each flagged `extraction_rows_below_ocr_estimate`; in advanced mode every
   arm returned 800 of 800 on 5 of 5 (§5.1, §5.5). One draw per cell, so read the change as the
   variability of a bimodal behaviour as much as a release effect.
4. **🚨 Claude Sonnet 5.5 still loses most of a 400-row list, although
   [#1494](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1494)
   is closed.** 13 of its 133 runs return 2 to 20 rows of a 400- or 800-row list, every one in
   simple mode, and **two of them carry no completeness issue at all** (§5.1).
5. **Blueprint mode is measured for the first time, and it does not finish the 17-page
   document.** On the six other synthetic documents it returned every row on 220 of 220 runs
   at a flat **$0.04 per page** whatever the cell's settings, with cell accuracy 1.0000 on five
   documents and 0.8863 on `manylists_400`. On `large_narrow` **all 35 runs failed** after about
   7,200 s, on a BDA service error. Its scalar scores read 0.000 because of a field-name
   mismatch ([#3271](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/3271)),
   so Blueprint mode accuracy is read here from the list and cell metrics only, and **99.8% of
   its confidence leaves are below 0.9** (§2e).
6. **Advanced (agentic) extraction is still the cheaper mode on table-heavy documents.** On
   the 19 Pipeline-mode cells at the control model, Textract TABLES with advanced extraction
   costs **$0.3006 per document against simple mode's $0.5150**, both at recall 1.000 and cell
   accuracy 1.000 over 4,410 `cells_compared`; at the shipped default on one 400-row document,
   **$0.247 against $0.531**, means of five repeats. The exceptions are Textract LAYOUT, where
   advanced mode is **2.3×** simple's cost, and `integrated` confidence on the agentic path (§2,
   §4).
7. **Simple mode now accepts the 66-page document, and leaves almost all of it without
   confidence.** At the control model it returned all 3,200 rows on 3 of 3 runs, at cell
   accuracy 1.000, with **3.2% of rows confidence-scored**, where every earlier edition
   recorded a refusal; at 1,200 and 1,600 rows it scored 93–95% and 21–81% of rows. Advanced
   mode holds recall 1.000 **and** full confidence coverage at every size from 25 to 3,200
   rows, 21 of 21 runs. At the shipped default the same 66-page request is accepted too and
   truncated to 10 and 43 rows (§3, §5.2).
8. **On a real labelled corpus simple mode is as accurate as advanced at less than half the
   cost.** On RealKIE-FCC-Verified the matched pair scores **0.776 simple against 0.760
   advanced** weighted accuracy, at **$0.1447 against $0.2996** per document; five cells running
   the identical simple configuration span **0.776–0.785**. `sectionSplitting: disabled` is the
   best cell for the fifth edition running, at 0.814 (§2c).
9. **The Sonnet 5 confidence grader ranks wrong values; the default does not.** Pooled over
   the confidence sweep, Sonnet 5 as the grader reaches an unbinned AUROC of **0.970** over 40
   wrong cells in 8 confidence bins, against **0.210** for the Nova Lite default, whose scores
   all fall in one bin. All 40 errors are on the Bedrock-LLM OCR cell, so this is a
   40-observation measurement. Sonnet 5 costs **$151.05 against $75.15** over the grid (§5.4).
10. **Neither premium classification model earns its price.** Every arm produces downstream
    recall 1.0000 and gets 131–133 of 133 boundaries right, and Sonnet 5 raises the grid bill
    from **$77.71 to $91.63** (§5.3).
11. **Neither standing list-loss hazard was observed on this release.** `integrated` confidence with simple
    extraction is recall 1.000 and cell accuracy 1.000 on **4 of 4 repeats** at the same cost
    as `separate`, and the advanced-mode tool-decline list loss is **0 of 8** at the shipped
    default (§2.1).
12. **The cheap end completes everything and returns about half the rows.** Neither Nova model
    can finish the agentic path
    ([#895](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/895)),
    so both ran the smaller `simplegrid` matrix, where they completed **56 of 56 Pipeline-mode
    runs** at mean recall **0.5637** (Nova Pro) and **0.5387** (Nova Lite), with no run above 400
    rows complete (§5.1).

> **What changed between releases** is tracked separately in the
> [Release Audit Trail](releases/) — this paper focuses on *choosing a configuration at the
> current release*.

---

## 1. Methodology (summary)

See `benchmarks/matrices/METHODOLOGY.md` for the full protocol. In brief:
- **Synthetic corpus (exact GT):** generated bank statements whose every transaction row
  carries a unique `SEQnnnnn` tag, so completeness and accuracy are measured exactly, and
  size, row width, list count, text length and OCR noise are controlled variables.
- **Reference corpora (real, labelled):** `RealKIE-FCC-Verified` (20 documents, one class)
  and `OmniAI-OCR-Benchmark` (20 documents, nine classes), run as Test Studio test sets and
  scored by the product's own evaluation against their labels. **Both were run for this
  release** (`core` suite), at the control model only.
- **Classification corpus (real, labelled per page):** the first 20 packets of
  `DocSplit-Poly-Seq` (RVL-CDIP-derived, 13 classes, 298 pages), run through
  `benchmarks/harness/run_classification_bench.py` and scored per page and per section
  against its labels (§5.6, not re-run on this release).
- **Config matrix:** 21 curated *core* cells — the OCR × mode × assessment decision space
  plus the feature-option arms (enforcement, forcing, structured outputs, schema
  restatement, section splitting) and the two Blueprint mode cells — a two-cell scaling
  series, a repeated-measures cost suite, the two hazard re-verification suites (`intconf`,
  `advverify`), the knob suites named in the scope table, and the model sweeps. Control arms
  live in a separate `control_cells:` block and are excluded from `core_cells`.
- **Scoring is resolver-free** (reads S3 + DynamoDB metering directly); costs priced from
  `pricing.yaml`; calibration from `explainability_info` confidence leaves. The branch each
  run took is read from its execution (`processing_path`), so a Blueprint mode cell is never
  trusted to have run Blueprint mode; all 333 of this edition's did.

### Configuration axes measured
| Axis | Values |
|------|--------|
| OCR | Textract LAYOUT, Textract TABLES, Bedrock-LLM; and Blueprint mode on BDA in place of the whole pipeline (§2e) |
| Extraction mode | simple (1 call) · advanced (agentic sharding + table tool) |
| Assessment | off · separate (Nova Lite pass) · integrated (inline) |
| Enforcement | `off` · `warn` (shipped default) · `escalate` |
| Forcing | off (shipped default) · on |
| Structured outputs | off (shipped default) · on |
| Schema restatement | on (shipped default) · off |
| Section splitting | `llm_determined` (shipped default) · `disabled` |
| **Extraction model** (§5) | Nova Lite · Nova Pro · **Sonnet 5** (default) · Sonnet 5 `:1m` · Sonnet 5.5 · Sonnet 5.6 · Opus 5 · Opus 5.5 · Opus 5.6 · Haiku 5.5 · GPT-6 Astra (`us.`, and `global.` in §5.2) · Sonnet 4.6 (control) — all eleven swept models measured on this release |
| **Classification model** (§5) | **Nova 2 Lite** (default) · Sonnet 5 · Haiku 5.5 |
| **Confidence model** (§5) | **Nova Lite** (default) · Nova 2 Lite · Sonnet 5 |
| **Classification variant** (§5.6) | `page` or `packet` granularity × text and/or images × `combined` or `split_then_classify` — seven named combinations, Nova 2 Lite — *not re-run* |
| Confidence batch size | shipped (ceiling 12 since #861) · pinned 8 · pinned 13 — re-measured, §7 |
| Geometry | ocr_only (all cells) |
| Reasoning effort | low (all cells) |

**Axes not varied.** OCR DPI is held at 300 (the shipped default since #740); geometry at
`ocr_only`; multi-instance settings are measured separately in §7. Classification
granularity, modality and strategy are held at the shipped default — `page` granularity,
text and images, `combined` — in every pipeline cell of §2–§5.5; §5.6 is the only place
they vary, on a different corpus and through a different driver.

---

## 2. Configuration matrix (21 configurations, 7 synthetic documents with exact ground truth)

Mean over 7 bank-statement (transaction-list) documents spanning 5 → 800 rows and varying
row width, list count and description length (`tiny_form`, `small_narrow`, `med_narrow`,
`large_narrow`, `wide_400`, `manylists_400`, `longdesc_100`). `recall` = distinct
ground-truth rows recovered ÷ total (exact, via SEQ tags); `cell acc` = per-row typed value
match, keyed by SEQ tag, reported beside the `cells_compared` it was computed over.
Extraction model **Sonnet 4.6, the cross-version control** — the `core` suite carries no
model override, so §2 is a cross-*configuration* result at one model, and the shipped
default's own grid is §5.1's. **The 19 Pipeline-mode cells ran 133 runs with 0 failures, and
every one of the 133 produced exactly one section.** The two Blueprint mode cells are in §2e.

**Eighteen of the nineteen Pipeline-mode cells are at recall 1.000 and cell accuracy 1.000
over 4,410 `cells_compared` each, on all 7 documents — including the 800-row, 17-page one.**
The nineteenth is Bedrock-LLM OCR (finding 4). Every figure below sits inside that result, so
the grid separates the configurations on **cost, wall-clock and value fidelity** rather than
on completeness.

### 2a. OCR backend, extraction mode and confidence mode

`leaves < 0.9` is a **count** of confidence leaves below the 0.9 alert threshold, not a
percentage, over the per-cell leaf total in the next column.

| OCR / mode / assessment | recall | cell acc | `cells_compared` | cost/doc | mean conf | leaves < 0.9 | conf leaves | valid rate | wall_s | fails |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Textract TABLES / simple / separate | 1.000 | 1.000 | 4,410 | $0.5150 | 0.9933 | 0 | 6,661 | 1.000 | 219 | 0 |
| Textract TABLES / simple / off | 1.000 | 1.000 | 4,410 | $0.3989 | n/a | n/a | 0 | 1.000 | 64 | 0 |
| Textract TABLES / simple / integrated | 1.000 | 1.000 | 4,410 | $0.5187 | 0.9930 | 0 | 6,661 | 1.000 | 277 | 0 |
| **Textract TABLES / advanced / separate** | 1.000 | 1.000 | 4,410 | **$0.3006** | 0.9901 | 0 | 6,663 | 1.000 | **76** | 0 |
| ⚠️ Textract TABLES / advanced / integrated | 1.000 | 1.000 | 4,410 | **$2.2649** | 0.9912 | 0 | 6,664 | 1.000 | **391** | 0 |
| Textract LAYOUT / simple / separate | 1.000 | 1.000 | 4,410 | $0.4242 | 0.9936 | 0 | 6,664 | 1.000 | 181 | 0 |
| Textract LAYOUT / advanced / separate | 1.000 | 1.000 | 4,410 | $0.9661 | 0.9915 | 0 | 6,664 | 1.000 | 199 | 0 |
| **⚠️ Bedrock-LLM / simple / separate** | **0.9996** | **0.9883** | 4,408 | $0.3446 | 0.9977 | 0 | 6,661 | 1.000 | 163 | 0 |

`cells_compared` is the **total** over the 7 documents (2 scored values per row, so
2 × 2,205 truth rows), while the cost, confidence and wall columns are means. Cost CV within
a cell is large because the 7 documents differ 160× in row count; that is *between-document*
spread and tells you nothing about reproducibility. §4 measures cost variance properly, with
repeats on one document.

### 2b. Feature-option arms: enforcement, forcing, structured outputs, schema restatement, section splitting

All are Textract TABLES + `separate`; `restate-*` are advanced, the rest simple. `sections`
is the total across the 7 documents, where the ground truth is **7** (one per document).
Every arm is at recall 1.000 and cell accuracy 1.000 over **4,410 `cells_compared`**, so the
columns that discriminate are cost and the validation pair.

| cell | recall | cell acc | `cells_compared` | cost/doc | sections (truth 7) | valid rate | val errors |
|---|---:|---:|---:|---:|---:|---:|---:|
| `enforce-off` | 1.000 | 1.000 | 4,410 | $0.5145 | 7 | not measured (validation off) | — |
| `enforce-warn` *(shipped default)* | 1.000 | 1.000 | 4,410 | $0.5132 | 7 | 1.000 | 0 |
| `enforce-escalate` | 1.000 | 1.000 | 4,410 | $0.5143 | 7 | 1.000 | 0 |
| `force-off` *(shipped default)* | 1.000 | 1.000 | 4,410 | $0.5177 | 7 | 1.000 | 0 |
| `force-on` | 1.000 | 1.000 | 4,410 | $0.5158 | 7 | 1.000 | 0 |
| `so-off` *(shipped default)* | 1.000 | 1.000 | 4,410 | $0.5161 | 7 | 1.000 | 0 |
| `so-on` | 1.000 | 1.000 | 4,410 | **$0.4776** | 7 | 1.000 | 0 |
| `restate-on` *(shipped default)* | 1.000 | 1.000 | 4,410 | $0.3071 | 7 | 1.000 | 0 |
| `restate-off` | 1.000 | 1.000 | 4,410 | $0.3591 | 7 | 1.000 | 0 |
| `split-llm` *(shipped default)* | 1.000 | 1.000 | 4,410 | $0.5140 | 7 | 1.000 | 0 |
| `split-disabled` | 1.000 | 1.000 | 4,410 | $0.5081 | 7 | 1.000 | 0 |

⚠️ **Five rows of this grid run the identical configuration, so read the spread between them
as the noise floor.** `enforce-warn`, `force-off`, `so-off` and `split-llm` each resolve to
exactly the same settings as §2a's `core-tt-simple-sep` — every one is the shipped default on
the axis it names. Those five cost **$0.5132–0.5177 per document** on one draw each. A
difference smaller than that band between two simple cells of this table is not a measured
effect.

**Findings**

1. **Completeness is solved across the Pipeline-mode decision space, up to and including the
   800-row / 17-page document, and on table-bearing OCR advanced mode is the cheaper mode.**
   Eighteen of the nineteen cells are at recall 1.000 over 4,410 `cells_compared`, on all 7
   documents, and every run produced one section. On matched OCR backends with `separate`
   assessment, simple → advanced is **$0.5150 → $0.3006 for TABLES (0.58×)** and **$0.4242 →
   $0.9661 for LAYOUT (2.28×)**. Advanced TABLES is also much the faster, 76 s against 219 s,
   because simple mode's single long response, and its confidence pass over the whole list,
   dominate the wall-clock on the larger documents; on LAYOUT the two are close (199 s
   against 181 s). The v0.6.16 edition measured the same TABLES pair at $0.5592 → $0.3020;
   the advanced cell is unchanged and the simple cell 8% cheaper. Almost all of that is the
   confidence pass on `large_narrow`, which cost $0.40 against $0.68 and metered about 29% fewer
   assessment input tokens over the seven documents — the same pass that now stops one row short of the
   800 (finding 2), so the saving and the unscored row are probably one effect.
2. **There is no completeness cliff in this grid at the control model.** All nineteen cells
   returned **800 of 800 rows on `large_narrow`**, one draw each. What this does *not*
   establish is that 800 rows is comfortable in simple mode for every model: §5.1's per-model
   grid shows the same request landing on either side of a single-response limit for five of
   the nine Claude and Astra arms. Read §2 as "the control model clears this corpus" and §3 and
   §5.1 as where the limit actually is. ⚠️ **Eleven of the thirteen simple-mode cells that
   score confidence report `assessment_incomplete` on `large_narrow`**: nine with **799 of 800**
   rows confidence-scored, `force-on` with 797 and `so-on` with 644. That is the time-bounded
   confidence pass (#1488) stopping short, not a row loss, and §3 measures the same 799 of 800
   on 3 of 3 draws. On v0.6.16 one simple-mode cell of this grid did it and the scaling suite's
   800-row point was fully scored on 3 of 3. The cause of the change was not established: the
   pass is bounded by time, and this edition ran six to eleven suites at once on one stack, so
   load is one candidate.
3. **`integrated` + simple costs the same as `separate`, because it *is* `separate`.**
   Recall 1.000 and cell accuracy 1.000 over 4,410 cells on all 7 documents, **0 of 6,661
   confidence leaves below 0.9**, at $0.5187 against `separate`'s $0.5150 — inside the
   identical-default band above — because a simple-mode section whose class declares a list
   is routed to the separate confidence pass automatically (#795). §2.1 has the
   repeated-measures confirmation.

   ⚠️ **On the *agentic* path `integrated` is the most expensive cell in the grid by a wide
   margin: $2.2649 against `advanced`/`separate`'s $0.3006, 7.5×, at 391 s against 76 s.**
   Completeness is unaffected, so this is a cost and latency finding, and it is concentrated
   on the four documents of 400 rows or more, which cost **$2.43–7.50** each against
   $0.11–0.25 for the three smaller ones. Every one of those four runs carries
   `extraction_output_truncated`, with extraction output of **128,357–388,300 tokens**: the
   agent is emitting inline assessment, overrunning its output budget and retrying. §4
   reproduces the cost shape with five repeats on one document. **Use `separate` on the
   agentic path.**
4. **⚠️ Bedrock-LLM OCR is the only backend that gets *values* wrong, and the only one that
   lost a row.** It returned 2,204 of 2,205 rows (399 of 400 on `med_narrow`) at **cell
   accuracy 0.9883**, the only one of the nineteen below 1.000: 0.9436–0.9962 on the four
   documents of 400 rows or more and 1.000 on the three smaller ones. The v0.6.16 edition
   measured 0.9956 on the same cell; one draw per document, and the `med_narrow` run alone
   (0.9436) accounts for most of the fall. Its scalar fields, which compare the document's
   `Account Number` and `Statement Period` by label, are right **10 times in 14**, where every
   other cell gets 13 or 14 of 14; `Account Number` is exactly the fixed-width identifier this
   backend perturbs — the digit insertion root-caused in the [v0.6.6 audit](releases/v0.6.6.md).
   The scorer repaired **42 perturbed row identifiers** on each of `med_narrow`, `wide_400` and
   `large_narrow` before joining (`rows_id_repaired`, #1500), which is what makes those
   accuracy figures a comparison of values rather than an artefact of the join. It is the
   cheapest simple-mode cell in the grid ($0.3446). **Do not use it where identifiers or
   amounts matter.**
5. **LAYOUT-only is the cheapest complete option in simple mode and the dearest in advanced**
   ($0.4242 simple, $0.9661 advanced), with confidence indistinguishable from TABLES (0.9936
   / 0.9915). In advanced mode LAYOUT is **3.2× TABLES** ($0.9661 against $0.3006), which §4
   reproduces with repeats on one document: LAYOUT emits no Markdown tables, so the table tool
   has nothing to parse and the agent writes the rows out itself (20,795–42,771 extraction
   output tokens per run on the four large documents, against 474–1,899 for TABLES). Every
   LAYOUT run of 100 rows or more carries `extraction_row_count_unverified` (#1489), and
   correctly: there is no table to check a row count against. That issue is `info` and reports
   the absence of evidence, not a shortfall.
6. **Validation is clean in every cell.** Every cell with validation on reports `valid rate`
   1.000 with 0 errors, including `enforce-escalate`; on v0.6.16 the two runs that split a
   400-row document each carried one error, and no run split a document on this release.
7. **`force-on` (forced tool use) is schema-valid, honoured, and complete.** Valid rate 1.000,
   attempted and honoured on 7 of 7 documents with no skips, recall 1.000 and cell accuracy
   1.000 over 4,410 cells, at $0.5158 — inside the identical-default band, so not measurably
   more expensive. The dedicated A/B in §7 was not re-run on this release.
8. **`so-on` (Bedrock structured outputs) is honoured, complete, and the cheapest simple
   TABLES cell on this draw.** Structured outputs were applied on 7 of 7 documents (applied
   rate 1.0), at recall 1.000 and cell accuracy 1.000 over 4,410 cells, for **$0.4776 against
   the $0.5132–0.5177 band, 7% below it**. Its extraction output was smaller than the
   default's on every document of 100 rows or more (12–18%; 12,415 against 14,990 tokens at
   400 rows),
   which is consistent with the constrained response carrying less formatting; one draw per
   document, so the saving is a direction, not a settled figure. It also scored the fewest
   confidence leaves on `large_narrow` (644 of 800 rows, `assessment_incomplete`). The
   `so-on` cell of every extraction model in §5.1 also reports applied rate 1.0, except GPT-6
   Astra, for which the setting is unavailable and is recorded as skipped.
9. **`enforce-escalate` costs nothing on clean documents** ($0.5143, inside the band) because
   there is nothing to escalate: no validation error in the cell means no re-extraction.
10. **Schema restatement off costs more on this draw** ($0.3591 against $0.3071, +17%, one
    draw per document). §7 explains why the release grids do not settle that sign.
11. **`split-disabled` is a no-op on this corpus** (7 sections either way, $0.5081 against
    $0.5140), because every document is a single statement. It is wrong by construction on
    packets, where it also **loses rows** (§7).

### 2c. Real-corpus accuracy (RealKIE-FCC-Verified, OmniAI-OCR-Benchmark)

Both reference corpora run as Test Studio test sets — 20 documents each, every one of the 21
cells — and are scored by the product's own evaluation against their labels
(`weighted_accuracy` for extracted fields, `class_accuracy` for classification; the
harness's exact-key metrics do not apply to a document whose truth lives on the stack
rather than in `corpus/docs/`, so `cells_compared`, `cell_accuracy`, `scalar_accuracy` and
`completeness_recall` are absent on these rows — absent, not zero. Each row says which
scorer produced it in `scored_against`).

v0.7.1 ran both corpora at the **control only**. The 19 Pipeline-mode cells scored **760 of
760 (cell, corpus, document) triples**, 0 parse failures and 0 scoring refusals: RealKIE
**0.760–0.814** weighted accuracy across the 19 cells (corpus mean 0.7804), OCR-Benchmark
**0.971–0.998** (mean 0.9948), class accuracy **1.000 in every Pipeline-mode cell of both
corpora**. The two Blueprint mode cells are reported in §2e. Render the per-cell tables from
the committed artifact with

```bash
python3 benchmarks/harness/aggregate.py \
    --reference-tables benchmarks/results/v0.7.1/core/summary.json
```

**The four tables further down are the v0.6.8 pair** — one grid at the shipped default and
one at the control, on one stack, which is what makes the model comparison in their
finding 2 a comparison of models rather than of releases. **1,520 documents, 1,520
completed, 0 parse failures.** They are not re-measured: no Sonnet 5 arm has run on these
corpora since.

#### ⚠️ On real documents simple mode is at least as accurate as advanced mode, at about half the cost

This is the comparison the synthetic grid **cannot** make, and the reason running these
corpora matters more than the row count suggests. §2's cells score 1.000 on recall almost
everywhere on exact-ground-truth synthetic documents, so the grid ranks little. RealKIE ranks
them:

| RealKIE cell | mode | weighted accuracy | cost/doc | wall |
|---|---|---|---|---|
| `split-disabled` | simple | **0.814** | $0.1246 | 40 s |
| `so-on` | simple | 0.798 | $0.1323 | 51 s |
| `core-tl-simple-sep` | simple | 0.794 | $0.0916 | 43 s |
| `force-on` | simple | 0.794 | $0.1404 | 39 s |
| `core-tt-simple-off` | simple | 0.787 | $0.1396 | 23 s |
| `core-tt-simple-sep` | simple | 0.776 | $0.1447 | 55 s |
| `core-tl-adv-sep` | advanced | 0.783 | $0.2071 | 46 s |
| `core-tt-adv-int` | advanced | 0.771 | $0.4597 | 44 s |
| `restate-on` | advanced | 0.769 | $0.3451 | 54 s |
| `restate-off` | advanced | 0.761 | $0.3123 | 55 s |
| `core-tt-adv-sep` | advanced | **0.760** | $0.2996 | 58 s |

**The matched pair favours simple mode on cost and is level on accuracy**:
`core-tt-simple-sep` at 0.776 for $0.1447 against `core-tt-adv-sep` at 0.760 for $0.2996 —
2.1× the cost for 1.6 points less, and on LAYOUT 0.794 for $0.0916 against 0.783 for $0.2071,
2.3× the cost for 1.1 points less. The fourteen simple-mode cells span **0.774–0.814** and the
five advanced cells **0.760–0.783**; the best advanced cell (LAYOUT, 0.783) is below eight of
the fourteen simple cells. ⚠️ **Five simple cells here run the identical configuration** —
`core-tt-simple-sep`, `enforce-warn`, `force-off`, `so-off` and `split-llm` — and they score
**0.776–0.785**, so a 0.9-point spread on this corpus is one draw's noise, and the matched-pair
gap is about twice that. What five consecutive editions agree on is the **cost**: on the
matched OCR backends advanced mode is about **2.1–2.3×** the price on these documents and has
not once been measurably more accurate. That is consistent with these forms carrying few long
tables for the table tool to parse; the run does not break the cost down by tool call, so
that is an inference. The two readings this does *not* support: it says nothing about
completeness at scale, which is §3's territory and where advanced mode is unambiguously
better; and RealKIE's documents are not long lists, so this is a statement about labelled
real-world forms rather than about tabular extraction generally.

**`split-disabled` is the best RealKIE cell again**, at 0.814 — 1.6 points above the next
cell — and the cheapest simple TABLES cell. It was the best cell at v0.6.16 (0.814), v0.6.14
(0.836), v0.6.13 (0.811) and in the v0.6.8 control grid (0.842), so five editions agree on
it: on a single-class corpus of single-section documents the classifier's boundary pass can
only introduce error. It remains wrong for packets (§7). **`so-on` is the second-best cell,
at 0.798**, 1.3 points above the top of the identical-configuration band, on one draw per
document; it is a first measurement and does not establish an effect on its own.

OCR-Benchmark does not discriminate the same way — every Pipeline-mode cell but one lands
between 0.995 and 0.998, and `core-llm-simple-sep` is the only one below 0.99 (0.971). These
reference-corpus figures are scored by the product's own evaluation against labels rather
than by a row identifier, so they were never affected by the identifier defect described in
§2 finding 4.

⚠️ **This is one arm, so it is not a model comparison.** Only the control ran, so the
v0.6.8 two-model pair below is still the only like-for-like comparison of the shipped
default against the control on these corpora. Comparing a v0.7.1 control figure with a
v0.6.8 default figure would be a cross-release difference wearing a model label.

**All 760 Pipeline-mode triples produced a score.** A grader leaf that answers on a 0–100
scale where the scale is 0.0–1.0 is refused by the harness rather than averaged
([#1395](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1395));
the v0.6.13 edition lost four OCR-Benchmark rows to that refusal, and neither the v0.6.14,
the v0.6.16 nor this run lost any.
### RealKIE-FCC-Verified (20 docs, 1 class) — extraction Sonnet 5 (shipped default), v0.6.8
| cell | docs | completed | weighted accuracy | class accuracy | parse failures | cost/doc | wall |
|---|---|---|---|---|---|---|---|
| `core-tt-simple-sep` | 20 | 20 | 0.777 | 1.000 | 0 | $0.1934 | 43 s |
| `core-tt-simple-int` | 20 | 20 | 0.765 | 1.000 | 0 | $0.1937 | 39 s |
| `core-tt-simple-off` | 20 | 20 | 0.759 | 1.000 | 0 | $0.1913 | 29 s |
| `core-tt-adv-sep` | 20 | 20 | 0.776 | 1.000 | 0 | $0.4110 | 49 s |
| `core-tt-adv-int` | 20 | 20 | 0.789 | 1.000 | 0 | $0.5810 | 61 s |
| `core-tl-simple-sep` | 20 | 20 | 0.771 | 1.000 | 0 | $0.1447 | 38 s |
| `core-tl-adv-sep` | 20 | 20 | 0.797 | 1.000 | 0 | $0.3655 | 59 s |
| `core-bda-simple-sep` | 20 | 20 | 0.754 | 1.000 | 0 | $0.1935 | 39 s |
| `core-bda-adv-sep` | 20 | 20 | 0.782 | 1.000 | 0 | $0.4268 | 57 s |
| `core-llm-simple-sep` | 20 | 20 | 0.731 | 1.000 | 0 | $0.1619 | 52 s |
| `enforce-off` | 20 | 20 | 0.759 | 1.000 | 0 | $0.1985 | 41 s |
| `enforce-warn` | 20 | 20 | 0.764 | 1.000 | 0 | $0.1944 | 39 s |
| `enforce-escalate` | 20 | 20 | 0.771 | 1.000 | 0 | $0.2518 | 40 s |
| `force-off` | 20 | 20 | 0.764 | 1.000 | 0 | $0.1930 | 43 s |
| `force-on` | 20 | 20 | 0.803 | 1.000 | 0 | $0.1980 | 37 s |
| `restate-on` | 20 | 20 | 0.786 | 1.000 | 0 | $0.4041 | 52 s |
| `restate-off` | 20 | 20 | 0.785 | 1.000 | 0 | $0.3757 | 48 s |
| `split-llm` | 20 | 20 | 0.764 | 1.000 | 0 | $0.1943 | 39 s |
| `split-disabled` | 20 | 20 | 0.771 | 1.000 | 0 | $0.1737 | 43 s |

### OmniAI-OCR-Benchmark (20 docs, 9 classes) — extraction Sonnet 5 (shipped default), v0.6.8
| cell | docs | completed | weighted accuracy | class accuracy | parse failures | cost/doc | wall |
|---|---|---|---|---|---|---|---|
| `core-tt-simple-sep` | 20 | 20 | 0.997 | 1.000 | 0 | $0.0411 | 26 s |
| `core-tt-simple-int` | 20 | 20 | 0.997 | 1.000 | 0 | $0.0410 | 25 s |
| `core-tt-simple-off` | 20 | 20 | 0.997 | 1.000 | 0 | $0.0403 | 20 s |
| `core-tt-adv-sep` | 20 | 20 | 0.998 | 1.000 | 0 | $0.0914 | 30 s |
| `core-tt-adv-int` | 20 | 20 | 0.998 | 1.000 | 0 | $0.1365 | 38 s |
| `core-tl-simple-sep` | 20 | 20 | 0.998 | 1.000 | 0 | $0.0300 | 25 s |
| `core-tl-adv-sep` | 20 | 20 | 0.998 | 1.000 | 0 | $0.0488 | 30 s |
| `core-bda-simple-sep` | 20 | 20 | 0.997 | 1.000 | 0 | $0.0299 | 26 s |
| `core-bda-adv-sep` | 20 | 20 | 0.996 | 1.000 | 0 | $0.0340 | 30 s |
| `core-llm-simple-sep` | 20 | 20 | 0.973 | 1.000 | 0 | $0.0268 | 26 s |
| `enforce-off` | 20 | 20 | 0.997 | 1.000 | 0 | $0.0429 | 25 s |
| `enforce-warn` | 20 | 20 | 0.997 | 1.000 | 0 | $0.0410 | 26 s |
| `enforce-escalate` | 20 | 20 | 0.996 | 1.000 | 0 | $0.0411 | 25 s |
| `force-off` | 20 | 20 | 0.997 | 1.000 | 0 | $0.0410 | 26 s |
| `force-on` | 20 | 20 | 0.996 | 1.000 | 0 | $0.0445 | 25 s |
| `restate-on` | 20 | 20 | 0.997 | 1.000 | 0 | $0.0880 | 30 s |
| `restate-off` | 20 | 20 | 0.998 | 1.000 | 0 | $0.0787 | 30 s |
| `split-llm` | 20 | 20 | 0.988 | 1.000 | 0 | $0.0410 | 25 s |
| `split-disabled` | 20 | 20 | 0.996 | 1.000 | 0 | $0.0410 | 25 s |

### RealKIE-FCC-Verified (20 docs, 1 class) — extraction Sonnet 4.6 (control), v0.6.8
| cell | docs | completed | weighted accuracy | class accuracy | parse failures | mean conf | cost/doc | wall |
|---|---|---|---|---|---|---|---|---|
| `core-tt-simple-sep` | 20 | 20 | 0.805 | 1.000 | 0 | 0.908 | $0.1434 | 42 s |
| `core-tt-simple-int` | 20 | 20 | 0.805 | 1.000 | 0 | 0.879 | $0.1433 | 40 s |
| `core-tt-simple-off` | 20 | 20 | 0.805 | 1.000 | 0 | not scored | $0.1401 | 29 s |
| `core-tt-adv-sep` | 20 | 20 | 0.783 | 1.000 | 0 | 0.860 | $0.3796 | 69 s |
| `core-tt-adv-int` | 20 | 20 | 0.770 | 1.000 | 0 | 0.966 | $0.4480 | 68 s |
| `core-tl-simple-sep` | 20 | 20 | 0.788 | 1.000 | 0 | 0.903 | $0.0883 | 36 s |
| `core-tl-adv-sep` | 20 | 20 | 0.797 | 1.000 | 0 | 0.912 | $0.2700 | 60 s |
| `core-bda-simple-sep` | 20 | 20 | 0.806 | 1.000 | 0 | 0.900 | $0.1434 | 40 s |
| `core-bda-adv-sep` | 20 | 20 | 0.784 | 1.000 | 0 | 0.913 | $0.2852 | 68 s |
| `core-llm-simple-sep` | 20 | 20 | 0.792 | 1.000 | 0 | 0.878 | $0.1137 | 57 s |
| `enforce-off` | 20 | 20 | 0.808 | 1.000 | 0 | 0.904 | $0.1437 | 41 s |
| `enforce-warn` | 20 | 20 | 0.799 | 1.000 | 0 | 0.898 | $0.1418 | 42 s |
| `enforce-escalate` | 20 | 20 | 0.801 | 1.000 | 0 | 0.910 | $0.1991 | 40 s |
| `force-off` | 20 | 20 | 0.804 | 1.000 | 0 | 0.895 | $0.1420 | 41 s |
| `force-on` | 20 | 20 | 0.798 | 1.000 | 0 | 0.924 | $0.1465 | 45 s |
| `restate-on` | 20 | 20 | 0.780 | 1.000 | 0 | 0.884 | $0.3824 | 69 s |
| `restate-off` | 20 | 20 | 0.784 | 1.000 | 0 | 0.860 | $0.3579 | 65 s |
| `split-llm` | 20 | 20 | 0.805 | 1.000 | 0 | 0.903 | $0.1433 | 40 s |
| `split-disabled` | 20 | 20 | 0.842 | 1.000 | 0 | 0.929 | $0.1260 | 44 s |

### OmniAI-OCR-Benchmark (20 docs, 9 classes) — extraction Sonnet 4.6 (control), v0.6.8
| cell | docs | completed | weighted accuracy | class accuracy | parse failures | mean conf | cost/doc | wall |
|---|---|---|---|---|---|---|---|---|
| `core-tt-simple-sep` | 20 | 20 | 0.997 | 1.000 | 0 | 0.960 | $0.0334 | 24 s |
| `core-tt-simple-int` | 20 | 20 | 0.997 | 1.000 | 0 | 0.961 | $0.0334 | 24 s |
| `core-tt-simple-off` | 20 | 20 | 0.997 | 1.000 | 0 | not scored | $0.0328 | 19 s |
| `core-tt-adv-sep` | 20 | 20 | 0.997 | 1.000 | 0 | 0.964 | $0.0575 | 34 s |
| `core-tt-adv-int` | 20 | 20 | 0.998 | 1.000 | 0 | 0.980 | $0.1016 | 38 s |
| `core-tl-simple-sep` | 20 | 20 | 0.998 | 1.000 | 0 | not measurable | $0.0223 | 24 s |
| `core-tl-adv-sep` | 20 | 20 | 0.997 | 1.000 | 0 | 0.963 | $0.0494 | 34 s |
| `core-bda-simple-sep` | 20 | 20 | 0.998 | 1.000 | 0 | not measurable | $0.0223 | 24 s |
| `core-bda-adv-sep` | 20 | 20 | 0.998 | 1.000 | 0 | 0.966 | $0.0409 | 34 s |
| `core-llm-simple-sep` | 20 | 20 | 0.973 | 1.000 | 0 | 0.972 | $0.0190 | 24 s |
| `enforce-off` | 20 | 20 | 0.997 | 1.000 | 0 | 0.961 | $0.0338 | 24 s |
| `enforce-warn` | 20 | 20 | 0.997 | 1.000 | 0 | 0.959 | $0.0334 | 24 s |
| `enforce-escalate` | 20 | 20 | 0.997 | 1.000 | 0 | not measurable | $0.0334 | 24 s |
| `force-off` | 20 | 20 | 0.997 | 1.000 | 0 | 0.963 | $0.0335 | 24 s |
| `force-on` | 20 | 20 | 0.998 | 1.000 | 0 | 0.959 | $0.0350 | 24 s |
| `restate-on` | 20 | 20 | 0.997 | 1.000 | 0 | 0.963 | $0.0756 | 34 s |
| `restate-off` | 20 | 20 | 0.995 | 1.000 | 0 | 0.961 | $0.0797 | 37 s |
| `split-llm` | 20 | 20 | 0.997 | 1.000 | 0 | 0.963 | $0.0334 | 24 s |
| `split-disabled` | 20 | 20 | 0.997 | 1.000 | 0 | not measurable | $0.0334 | 24 s |

**Findings from the v0.6.8 pair** (the four tables above; re-measured figures for the
control arm are in the paragraphs before them)

1. **The OCR benchmark is at ceiling for every configuration but one.** 0.996–0.998 weighted
   accuracy in 18 of 19 cells at both models (v0.6.0: ≈0.87); the one exception is
   Bedrock-LLM OCR at **0.973**, the same backend that gets values wrong on the synthetic
   grid. Mode, assessment, forcing, restatement and splitting make no measurable difference
   on these documents, and the whole corpus costs $0.02–0.05 per document in simple mode.
2. **RealKIE is a harder corpus, and the control model is slightly better on it than the
   default.** Sonnet 4.6 scores 0.77–0.84 across the cells; Sonnet 5 0.73–0.80 — a
   consistent 2–5 points lower on 18 of 19 cells, at 30–40% higher cost. This is the one
   place in the study where the shipped default is measurably worse than the cheaper model,
   and the reason the v0.6.8 edition's model-selection table recommended Sonnet 4.6 for
   single-class real forms. No Sonnet 5 arm ran on these corpora since, so that comparison is
   not re-measured.
3. **Advanced mode buys nothing on real forms.** RealKIE 0.77–0.80 advanced against
   0.76–0.81 simple at 2.1–3.0× the cost; the OCR benchmark is identical. The agentic path
   earns its premium on long lists (§3), not on forms.
4. **`split-disabled` is the best RealKIE cell at the control model (0.842 vs 0.805) and
   the cheapest** — on a single-class corpus of single-section documents, the classifier's
   boundary pass can only introduce error, and here it introduces about 4 points of it. At
   Sonnet 5 the effect is within noise (0.771 vs 0.764). It remains wrong for packets (§7).
5. **`enforce-escalate` costs +40% on RealKIE at the control model and +30% at Sonnet 5
   ($0.199 / $0.252) for 0.0–0.7 points** — unlike the synthetic grid, real forms *do*
   produce validation failures, and every one is a paid re-extraction. This is what the arm's
   price looks like on a corpus that exercises it.
6. **Forcing is the best Sonnet 5 cell on RealKIE (0.803 vs 0.764 for `force-off`)** and
   neutral at the control model (0.798 vs 0.804). One draw per document, so read the 4 points
   as suggestive; it is consistent with the v0.6.7 real-corpus A/B, which found forcing
   accuracy-neutral-to-positive on 322 paired documents.

**Two columns above read as words rather than as numbers.**

The `class accuracy` column reads 1.000 everywhere because both corpora are single-class
per document as configured here.

`mean conf` reads **`not scored`** for `core-tt-simple-off` in both control tables, and that
is the whole of what happened: that arm turns the confidence pass off, so no confidence was
produced to average. It is not a confidence of zero, and the distinction matters — a zero
there would say the grader was certain of nothing.

`mean conf` reads **`not measurable`** in four OCR-benchmark cells —
`core-tl-simple-sep`, `core-bda-simple-sep`, `enforce-escalate` and `split-disabled` — and
that needs the cause spelled out, because a confidence is a probability and the v0.6.8
grid's means for these cells are above 1.0 (1.29–1.63 in `benchmarks/results/v0.6.8/core/`).

- **The arithmetic is correct; one input was off scale.** A single grader leaf answered on
  a 0–100 scale where the scale is 0.0–1.0, and the row mean is taken over all fifteen
  leaves of the document, so one `100` drags the row far above 1.0 and the per-cell mean
  with it. Every affected row records `n_conf_leaves: 15` and `pct_conf_below_0.9: 0.0`, and
  the multiset `[0.9839] × 12 + [0.9841] × 2 + [100.0]` reproduces the committed
  `7.585 / 15 / 0.0` triple exactly
  ([#1395](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1395),
  whose fix makes the harness refuse an out-of-range leaf rather than average it).
- **It is 21 rows of the 11,080 committed rows that carry a confidence at all** (0.19%),
  two documents — both bank checks — in four of the 121 committed grids. Rendering those four
  grids reproduces **19** such cells in total, of which the four above are the ones this
  page publishes. Values at or below 1.0 are unaffected: the defect can only push a mean
  up, never down.
- **No corrected number is published for these four**, because a correct one would need the
  grids re-scored against the extracted values, and the rows do not carry them. Naming the
  cells is the honest alternative to quietly re-rendering the table with the affected rows
  dropped, which would move a published figure with nothing saying so.

Both spellings are what `aggregate.py --reference-tables` prints, so the `mean conf`
column above remains a transcription of the committed artifact rather than an editorial
reading of it. Render the control grid for yourself with

```bash
python3 benchmarks/harness/aggregate.py \
    --reference-tables benchmarks/results/v0.6.8/core/summary.json
```

### 2d. ExtractBench Pro: Simple and Advanced extraction at the shipped defaults

This subsection was not re-measured for this edition; it keeps the measurement made on the
0.7.1 development build at commit `94f32a9`, on a stack created from it in us-west-2 on
2026-12-28 and deleted afterwards, a few days before the release this page otherwise
describes. Its benchmark, EX-17, is re-measured on the published build on
[Benchmarks by Problem Set](../benchmark-guidance/extraction.md#agentic-extraction-on-hard-documents).
ExtractBench Pro's documents are hard in a different way from the synthetic statements and
the two reference corpora: values are read off charts and drawings, counted under rules
stated elsewhere in the document, or decoded with the document's own terminology
([Benchmark Datasets](../idp-fundamentals/benchmark-datasets.md#extractbench-pro)).

**What ran.** The 26-document stratified sample (`extractbenchpro-stratified`, 688 pages,
1 to 56 pages a document) through Test Studio, with the stack-managed `extractbenchpro`
profile as shipped: Claude Sonnet 5.5 extraction, one class per document matched by file
name, and separate confidence scoring with Amazon Nova Lite and escalation. Beside its
classes, the profile departs from the solution defaults in four settings: Claude Sonnet 5.5
in place of the default extraction model, Claude Sonnet 5; section splitting disabled; and
summarization and rule validation off, so the costs below include neither step. Every other
setting, confidence scoring and the agentic settings included, is the solution default,
which is what "the shipped defaults" means in this subsection's title. Three arms,
two runs each, started in two overlapping waves of one run per arm:

- **Simple**: the profile unchanged.
- **Advanced**: `extraction.mode: advanced` and nothing else, so the shipped agentic
  defaults apply: a section of up to 12,000 OCR tokens and 30 pages goes to one agent,
  and a longer one is split into shards of five pages. 20 of the 26 documents were
  sharded in both runs.
- **Advanced with the correction pass**: the same, plus
  `extraction.agentic.correction_pass.enabled: true`.

Every run's output confirms the arm it is named for: all 26 documents of a Simple run
report the traditional extraction method, all 26 of an Advanced run the agentic one,
every document reports Claude Sonnet 5.5, and the correction pass reports a status on
each of the 20 sharded documents in its runs and on none of the others.

**Two scores.** *Value F1* is the dataset's own metric, computed with the ExtractBench
evaluator (`llama-extract-bench` 1.2.0, unified value F1, grounding not scored) from each
document's extraction, and is the metric of the first table in
[#2878](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2878).
*Cell accuracy* is matched values over compared values from the stack's own evaluator,
the metric of the measurements in
[Extraction and confidence](../extraction-and-confidence.md). Both are means over the 26
documents, on a 0 to 100 scale, and a document that did not finish would score 0 in
both; none failed in any run. The mean over documents is the unit here because pooling the
cells instead weights the few documents with thousands of values over the rest; the
pooled cell accuracy is in `summary.json` beside each mean.

| Run | Value F1 | Cell accuracy | Documents failed | Cost (USD) | Median / longest seconds a document |
|---|---|---|---|---|---|
| Simple, run 1 | **55.2** | **46.3** | 0 of 26 | 29.05 | 304 / 1,513 |
| Simple, run 2 | **51.5** | **42.1** | 0 of 26 | 27.56 | 309 / 1,510 |
| Advanced, run 1 | 36.5 | 19.8 | 0 of 26 | 27.11 | 270 / 563 |
| Advanced, run 2 | 36.4 | 19.3 | 0 of 26 | 23.83 | 238 / 537 |
| Advanced + correction pass, run 1 | 39.6 | 23.1 | 0 of 26 | 31.94 | 285 / 1,037 |
| Advanced + correction pass, run 2 | 39.3 | 22.6 | 0 of 26 | 33.14 | 300 / 1,086 |

Cost is each document's metered usage priced with `config_library/pricing.yaml` (sha256
`4ba0c351a85f`): Amazon Bedrock, Amazon Textract ($10.32 a run, the same in every arm)
and AWS Lambda. Per document that is $1.06 to $1.12 for Simple, $0.92 to $1.04 for
Advanced and $1.23 to $1.27 with the correction pass.

**Simple is measurably more accurate on this set.** Averaging each arm's two runs per
document, Simple is ahead of Advanced by **16.9 ± 14.3 points of value F1** (two standard
errors of the paired difference over the 26 documents), higher on 17 documents and lower
on 6, and by **24.7 ± 13.6 points of cell accuracy**. The stack's weighted accuracy agrees
(0.53 against 0.34, paired difference 0.19 ± 0.13); that is the Finding of
[EX-17](../benchmark-guidance/extraction.md#agentic-extraction-on-hard-documents), whose
table states the same figures with unpaired standard errors. At about the same cost per
document, the arm to use on documents like these is Simple.

**Advanced's large wins are the documents whose answer Simple could not finish.** On three
documents Simple returned almost nothing, value F1 0.0 to 2.5, and flagged each
`extraction_incomplete` in both runs: the two largest in the sample,
`payment_remittance_01` and `payroll_audit_packet_01` (13,480 and 8,966 expected values),
and `show_entry_check_01` (1,406). Advanced, with ten shards each, scored 23.8 to 65.1 on
them. Size alone does not predict it: Simple scored 99.4 to 100 on the next four largest
documents (2,268 to 3,805 values). The flag does: no other document carried it in either
run. Advanced was also ahead, by 2.8 to 10.8 points, on three documents the single-agent
default sent to one agent (`fund_structure_file_01`, `med_gas_shutdown_notice_01` and
`water_loss_audit_02`). Of the other 23 documents, 17 were sharded, and shards lose the
values that depend on more than one part of a document, which is the failure #2878 set
out to fix: the 12,000-token default keeps only the short sections whole.

**The correction pass is a small gain that two runs do not establish.** It changed 12 and
9 of the 20 sharded sections in its two runs and reported no corrections on the others.
Against Advanced, paired over the 26 documents, it moved value F1 by **+3.0 ± 3.1** and cell
accuracy by +3.3 ± 3.6; over the 20 sharded documents alone, by +4.3 ± 3.4 and +3.4 ± 4.0.
Pooled over every cell, its cell accuracy did not rise at all (14.7 in both runs, against
Advanced's 15.6 and 14.6), because its gains are on documents with few values.
It cost 28% more per run in total and 47% more in Bedrock spend, and its longest document
took about twice as long. The prototype in
[Extraction and confidence](../extraction-and-confidence.md) gained 12.6 and 19.1 points of
cell accuracy on the multi-shard documents, from results sharded everywhere; the built-in
pass, which refuses corrections that rewrite a populated list and starts from results the
single-agent limit had already improved, gained much less here, and these runs do not
show which difference accounts for it. Leave it off unless a measurement on your own
documents shows a gain.

**How these compare with the earlier tables.** The #2878 description reports mean value F1
49.7 for Simple over the same 26 documents in two local runs; this deployed run, with
confidence on, measured 55.2 and 51.5. It reports 37.6 for Advanced on
12 of the documents in one run, before the merge fixes and the single-agent limit; Advanced
at the shipped defaults measured 36.5 and 36.4 over all 26, so the two figures are over
different documents. The deployed runs in
[Extraction and confidence](../extraction-and-confidence.md) report cell accuracy 13.6 and
14.3 for Advanced with sharding everywhere, and 36.2 and 38.1, with 2 of 26 documents lost
in each run, for a 150,000-token single-agent limit; the shipped 12,000-token default
measured 19.8 and 19.3 with no document lost, and Simple 46.3 and 42.1.

**Two documents score 0 in every run of every arm, and the cause is the page image.**
`time_location_chart_02` and `wireline_log_03` are single pages many feet long (160.6 by
31.9 inches and 8.5 by 182.5 inches). When `ocr.image.target_width` and `target_height`
are not set, OCR renders every page within a 2,600 by 3,600 pixel ceiling, which leaves
these two about 16 and 20 pixels per inch (2,601 by 517 and 168 by 3,601 pixels).
Textract found no text line on the log and four lines of tick marks on the chart, and the
extraction model, given the same image, returned every value empty rather than guessing,
so both score 0 in every arm. Raising the ceiling is bounded by Bedrock's 8,000-pixel limit
on an image side, which still leaves the log under 45 pixels per inch; whether any
setting makes these documents readable was not tested.

**Why one document scores very differently between runs.** Seven documents moved by 10
points of value F1 or more between Simple's two runs, two between Advanced's and six with
the correction pass. In each one examined, the values that moved depend on one decision
made once for the whole document, and every value downstream of it moved together:

- `drilling_report_bundle_01` (Simple, 100.0 and 20.0): the second run returned 24 of the 30
  values empty, every one of them a derived total, and flagged `extraction_sparse`; the
  first worked all 30 out.
- `rezoning_notice_packet_01` (Simple, 90.5 and 4.8): the second run counted a wider set of
  parcels, 87 mailed notices against the true 60, and every district total grew with it.
  No processing issue was raised.
- `med_gas_shutdown_notice_01` (one agent in both correction-pass runs, so the pass did not
  run; 71.4 and 100.0): one run counted more outlets as losing supply in every department,
  and both totals followed.

So a run-to-run swing on one document is one interpretation step going two ways, not
scattered errors. That it is the model's reading of the rule or diagram, rather than
something in the pipeline, is an inference from the extracted values; the model's
reasoning was not inspected. Compare configurations on these documents over repeated runs,
and read a single document's score as one draw.

**Confidence scoring barely separates right from wrong values here.** Field-confidence
AUROC was 0.45, 0.60 and 0.39 for the three arms (`benchmarks/results/guidance/EX-17.json`),
against 0.5 for a random ordering, so on this set a low score is little guide to which
values to review.

The run-level figures, the per-document scores and the paired statistics are in
`benchmarks/results/v0.7.1/extractbenchpro/`; the Test Studio run IDs, the stack's
weighted accuracy, tokens and billed usage are in `benchmarks/results/guidance/EX-17.json`.

### 2e. Blueprint mode: the first measurement

This subsection is new in this edition. In Blueprint mode the product hands the whole
document to Amazon Bedrock Data Automation (BDA), which splits, classifies and extracts it
against the blueprints the harness created from each class (see
[BDA cells](index.md#bda-cells)); the pipeline's OCR, classification, extraction and
confidence steps do not run. Every run below took the BDA branch, read from its execution,
and metered BDA pages and nothing from the pipeline. Because BDA reads none of the settings
the cells and the suites vary — the extraction mode, the assessment setting and every model
override — the two `core-bda-*` cells of every result set measure **one configuration**, and
their rows are pooled here: 21 result sets (`core`, the 15 `coresynth` sweeps, the 3
`simplegrid` sets and the 2 `cost` sets), 255 synthetic runs and 78 reference-corpus
documents.

⚠️ **Scalar accuracy reads 0.000 on every Blueprint mode run, and that is a naming defect,
not a measurement.** BDA returns each field under the blueprint's property name, which drops
the spaces of the class schema's name (`AccountNumber` for `Account Number`), so the scorer
finds no scalar field to compare
([#3271](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/3271)).
**Blueprint mode accuracy on this page is therefore read from the list metrics only** —
`completeness_recall` and `cell_accuracy`, whose row and column keys do match — and its
scalar accuracy is not measurable on this release. Do not average the 0.000 into anything.

| document | runs | completed | recall | cell acc | `cells_compared` | cost/doc | wall (median) | mean conf | leaves < 0.9 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `tiny_form` (5 rows, 1 page) | 35 | 35 | 1.0000 | 1.0000 | 350 | $0.0400 | 24 s | 0.858 | 68% |
| `small_narrow` (100 rows, 3 pages) | 35 | 35 | 1.0000 | 1.0000 | 7,000 | $0.1200 | 55 s | 0.609 | 100% |
| `longdesc_100` (100 rows, 4 pages) | 35 | 35 | 1.0000 | 1.0000 | 7,000 | $0.1600 | 82 s | 0.577 | 100% |
| `med_narrow` (400 rows, 9 pages) | 45 | 45 | 1.0000 | 1.0000 | 36,000 | $0.3600 | 254 s | 0.547 | 100% |
| `wide_400` (400 rows, 9 pages) | 35 | 35 | 1.0000 | 1.0000 | 28,000 | $0.3600 | 193 s | 0.762 | 100% |
| `manylists_400` (400 rows in 4 lists, 9 pages) | 35 | 35 | 1.0000 | **0.8863** | 28,000 | $0.3600 | 245 s | 0.435 | 100% |
| **`large_narrow` (800 rows, 17 pages)** | 35 | **0** | — | — | 0 | — | **7,201 s** | — | — |

(`med_narrow` has ten more runs than the others because the two `cost` suites run the
Blueprint mode cell five times each on it. `leaves < 0.9` is the share of confidence leaves
below 0.9, and the mean confidence is BDA's own)

**What Blueprint mode does on these documents:**

1. **It returns every row of every document up to 400 rows, at a flat price.** 220 of 220
   completed runs on the six smaller documents are at recall 1.0000, over 106,350
   `cells_compared`. Cost is **$0.04 per page** on every run ($0.0400–0.0401 a page), so it
   depends on nothing but the page count. Against the control model's Pipeline mode on the
   same documents (§2a, one draw each) that is dearer than simple mode on the one-page form
   ($0.040 against $0.029) and cheaper from 100 rows up ($0.36 against $0.52–0.84 at 400
   rows), and close to advanced mode's $0.14–0.40 at 100 to 400 rows.
2. ⚠️ **It does not finish the 17-page document.** All 35 runs on `large_narrow`, across
   every result set, failed: each BDA job ended with a service error after about 7,200
   seconds, and the accelerator then reported `BlueprintJobTimedOut` when its
   `BDACallbackTimeoutSeconds` of 7,200 s ran out. Other documents on the same BDA projects
   completed in the same hours, so this is the document and not the project. It is BDA
   service behaviour, not a release regression: no earlier edition measured Blueprint mode on
   this document (the "BDA" rows that completed it in 86–825 s on v0.6.16 were Pipeline mode).
   A failed run here costs about two hours of wall-clock and a workflow slot before it
   reports; no metering was readable for it, so its cost is not known rather than $0.
3. **It gets cell values wrong on one layout.** On `manylists_400`, where the 400 rows are
   split across four lists on the same pages, 17 of 35 runs score cell accuracy below 1.000 —
   15 at 0.7388 and 2 at 0.97 — and 18 score 1.000. Every row is returned; it is values that
   go wrong. Which column the 0.7388 runs miss was not examined.
4. ⚠️ **Its confidence is low on almost everything.** BDA's mean confidence is 0.43–0.86 per
   document, and **99.8% of its confidence leaves fall below 0.9**, including every leaf of
   every document above one page, on runs whose values are right. A review queue fed by the
   0.9 alert threshold would send every Blueprint mode document to review. On this corpus the
   score does not separate right from wrong; a threshold for Blueprint mode needs to be chosen
   on its own scale and on your own documents.

**On the reference corpora** the picture is split. On RealKIE-FCC-Verified both Blueprint
mode cells scored all 20 documents, at weighted accuracy **0.780 and 0.777** (the cells do
not differ in Blueprint mode, so this is two draws of one configuration) and class accuracy
1.000, for **$0.1621 per document** — level with the Pipeline-mode cells' corpus mean of
0.7804. On OmniAI-OCR-Benchmark each cell scored 19 of 20 documents, at class accuracy
**0.000** and weighted accuracy 0.018 and 0.035. ⚠️ **Read the OCR-Benchmark figures as not
measurable, not as Blueprint mode getting nine classes wrong.** A class accuracy of exactly
0 on every scored document is the shape a naming mismatch between BDA's classes and the test
set's labels would produce, of the kind #3271 describes for fields; that is an inference, and
which names BDA returned was not examined. The two unscored documents are the two rows the
`core` set is short of its planned 987; one OmniAI document is inferred, not verified, to have
produced no scoreable Blueprint mode output.

**Guidance.** On statements of up to 400 rows and 9 pages Blueprint mode returns every row
at a price that depends only on page count, which is cheaper than simple Pipeline mode from
100 rows up. Do not use it, on this evidence, for a single list of several hundred rows over
17 pages, which it did not complete once in 35 runs, and do not use the 0.9 confidence
threshold with it. Its scalar accuracy cannot be judged until #3271 is fixed.
[Blueprint mode](../benchmark-guidance/extraction.md#blueprint-mode) on Benchmarks by Problem
Set (EX-16) compares it with Pipeline mode on real documents.

---

## 2.1 Integrated confidence with simple mode: list truncation fixed in v0.6.8

**What v0.7.1 measures.** On the 7-document grid, `simple/integrated` recall is **1.000 on
every document** at cell accuracy 1.000 over 4,410 `cells_compared`, including
`manylists_400` (0.552 at v0.6.7) and the 800-row `large_narrow`. The repeated-measures
suite that established the hazard (`intconf`: the integrated cell and a `separate` control
on the same 100-row document, `longdesc_100`, at its committed **4 repeats** each this
edition, against 3 in the v0.6.16 edition) reads, at the control model — the only arm that
ran:

| extraction model | cell | recall per repeat | cell acc (`cells_compared`) | cost/doc | min–max | mean conf |
|---|---|---|---|---|---|---|
| Sonnet 4.6 (control) | simple / **integrated** | **1.000 ×4** | 1.000 (200 ×4) | $0.2043 | $0.2042–0.2045 | 0.9970–0.9980 |
| Sonnet 4.6 (control) | simple / separate | 1.000 ×4 | 1.000 (200 ×4) | $0.2041 | $0.2040–0.2042 | 0.9973–0.9987 |

At v0.6.5 the first row read **0.000 ×4** (1–10 rows returned, none matching). The reason
the two cells cost the same to within $0.0002 is that they *are* the same mechanism: a
simple-mode section whose class declares a list field is routed to the separate confidence
pass regardless of the `integrated` setting (#795; `metadata.confidence_mode_effective`
records it). A class can opt back into true inline scoring with
`x-aws-idp-allow-integrated-lists: true`, and these numbers do not cover that path. Both
arms produced one section per run and **0 of 2,456 confidence leaves below 0.9**.

**The advanced-mode counterpart was not observed either, and it is the arm measured at the
shipped default.** `advverify__extraction-model-sonnet5` (the agentic cell with `integrated` and
`separate` confidence on `longdesc_100`, 4× each, Sonnet 5): **8 of 8 runs complete**,
recall 1.000 and cell accuracy 1.000 over 200 `cells_compared` per run, one section each.
Cost is `integrated` **$0.1565** mean ($0.1240–0.1905) against `separate` **$0.1207**
($0.1071–0.1601), so integrated is about 30% dearer on the agentic path at this size, with
overlapping ranges; each cell's first repeat wrote the prompt cache (about 21,000
cache-write tokens) and is among its dearest runs. At v0.6.5 the agent declined the table
tool over one bad column and returned the whole 100-row list as `null` — the tool-decline
hazard the v0.6.6/v0.6.7 editions tracked (#666/#668) — and it did not recur.

> These are repeated measures on the one document each hazard fired on. The grid adds
> single draws on six more; none fired. The v0.6.5 evidence tables that documented the
> mechanism are retained in that edition (`git checkout` per Appendix A) and are not
> restated here.

---

## 3. Scaling limits by document size

Simple vs advanced, Textract TABLES + separate confidence, one transaction list of N rows
(~48 rows/page), and exactly one section in every run — 42 of 42. Extraction model
**Sonnet 4.6, the cross-version control**: the `scaling` suite carries no model override.
**Three draws per mode per size**; the cost and wall columns are means of three, and the
coverage column gives the range where the draws differ. For the shipped default at the top
of this range, §5.2's `astracap` suite is the measurement.

⚠️ **Read the `conf coverage` column beside the recall column.** From 800 rows up simple mode
returns every row and reports `COMPLETED`, and some of those rows carry no confidence score.

| rows | pages | SIMPLE status | simple recall | simple cell acc (`cells_compared`) | conf coverage | simple $ | wall | ADVANCED status | adv recall | adv cell acc (`cells_compared`) | adv $ | wall |
|-----:|------:|---|---:|---|---:|---:|-----:|---|---:|---|------:|-----:|
| 25 | 1 | COMPLETED ×3 | 1.000 | 1.000 (50) | 1.000 | $0.0447 | 27 s | COMPLETED ×3 | 1.000 | 1.000 (50) | $0.0625 | 28 s |
| 100 | 3 | COMPLETED ×3 | 1.000 | 1.000 (200) | 1.000 | $0.1434 | 49 s | COMPLETED ×3 | 1.000 | 1.000 (200) | $0.0890 | 39 s |
| 400 | 9 | COMPLETED ×3 | 1.000 | 1.000 (800) | 1.000 | $0.5221 | 194 s | COMPLETED ×3 | 1.000 | 1.000 (800) | $0.2683 | 140 s |
| 800 | 17 | COMPLETED ×3 | 1.000 | 1.000 (1,600) | **0.9988 ×3** | $1.3386 | 511 s | COMPLETED ×3 | 1.000 | 1.000 (1,600) | $0.5583 | 81 s |
| 1,200 | 25 | **COMPLETED ×3 ⚠️** | 1.000 | 1.000 (2,400) | **0.931–0.951** | $2.2548 | 929 s | COMPLETED ×3 | 1.000 | 1.000 (2,400) | $0.7598 | 100 s |
| 1,600 | 33 | **COMPLETED ×3 ⚠️** | 1.000 | 1.000 (3,200) | **0.214–0.806** | $3.0259 | 987 s | COMPLETED ×3 | 1.000 | 1.000 (3,200) | $1.0155 | 139 s |
| 3,200 | 66 | **COMPLETED ×3 ⚠️** | 1.000 | 1.000 (6,400) | **0.032 ×3** | $4.2314 | 1,252 s | COMPLETED ×3 | 1.000 | 1.000 (6,400) | **$1.9303** | **251 s** |

`cells_compared` is per run. Advanced-mode confidence coverage is 1.000 at every size. The
suite ran beside other lanes on one stack, so wall-clock carries their load.

![Completeness and cost against rows, simple and advanced, scaling suite at the control model](../../images/benchmark-v0.7.1-scaling.png)

(the left panel is flat at 1.000 for both modes, which is the point: completeness does not
tell the two modes apart on this series, and confidence coverage, which the chart does not
plot, does)

**Advanced mode is at recall 1.000, cell accuracy 1.000 and full confidence coverage at every
size from 25 to 3,200 rows, on 21 of 21 runs**, one section per document throughout. Sharding
keeps each call small, so neither the single-response truncation nor an input-context limit
nor the confidence pass's time budget is reached.

Per-row **cell accuracy is 1.000 in every run of both modes** — at no size does either mode
return a row with a *wrong* value.

### How simple mode behaves as documents grow

The simple-mode column above is not a gradient. It has one sharp boundary in what is
extracted and a slope in what is confidence-scored, and they want different responses from a
deployment:

1. **25 → 400 rows / 1 → 9 pages: it completes, with everything.** `COMPLETED`, recall 1.000,
   cell accuracy 1.000, every row confidence-scored, on all three draws at every size.
2. **800 rows / 17 pages: every row, and all but one scored.** All three draws stop the
   confidence pass at 799 of 800 rows (`assessment_incomplete`); at v0.6.16 all three scored
   800. The confidence pass is already a large part of the bill here — **$0.40 of $1.34 per
   document**, against $0.04 for the same pass in advanced mode — and of the wall-clock.
3. ⚠️ **1,200 to 3,200 rows / 25 to 66 pages: every row is extracted and returned, and a
   growing share of them has no confidence.** All nine runs report `COMPLETED`, recall 1.000
   and cell accuracy 1.000 over 2,400 to 6,400 `cells_compared`. And all nine carry
   `assessment_incomplete`: the confidence pass scored **1,117–1,141 of 1,200 rows, 343–1,289
   of 1,600 and 102 of 3,200**, then stopped to stay inside the Lambda's time budget, so the
   remaining rows come back with `confidence: null` and a per-row reason naming the time
   budget ([#1488](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1488)).
   The 1,600-row point varies by almost 4× between runs of the same document. A consumer that
   gates review on confidence has to handle the unscored rows, because an unscored row raises
   no confidence alert.

⚠️ **The 3,200-row, 66-page document is no longer refused in simple mode at the control
model.** Every earlier edition recorded it `FAILED` in about 46 s, refused before extraction
as too long for one request; on v0.7.1 all three draws extracted all 3,200 rows in about 21
minutes and confidence-scored 102 of them (3.2%). The extraction phase metered **204,301 input
tokens** per run, about 3,100 per page, the same rate as the smaller sizes — and above the
200,000-token window `model_config_limits.yaml` records for Sonnet 4.6; whether that was one
request or more, and what changed since v0.6.16 to let it through, was not established. At
the shipped default the same document is now accepted too, and truncated to 10 and 43 rows
(§5.2); on Astra it is still refused. So in regime 3 neither `status` nor
`completeness_recall` tells you what is missing — `conf_coverage` and the
`assessment_incomplete` issue do.

> **The per-page input-token figures** for simple-mode extraction are **2,552, 7,958, 26,616,
> 51,433, 76,482, 101,733 and 204,301 tokens at 1, 3, 9, 17, 25, 33 and 66 pages**, identical
> on every draw, and the first six identical to the v0.6.16 edition to the token: about
> **3,100 tokens per page** over the 3–66-page span, with the 1-page point below that line
> because fixed overhead dominates it.

### The row-shortfall setting (not exercised by this table)

`extraction.row_shortfall_action` is the knob that lets an observed row shortfall decide the
outcome, added at 0.6.10 for the truncated-but-`COMPLETED` shape — a run that returns a
fraction of a list and reports success, which §5.1 measures on five extraction models at 17
pages, on Sonnet 5.5 at 9 and on Sonnet 5 at 66 (§5.2). **Nothing in this suite exercises
it**: no run here lost a row, so `extraction_rows_below_ocr_estimate` never fired. The knob
is described here because it is the control a reader reaches for after reading about
truncation, not because this table measures it.

The `extraction_rows_below_ocr_estimate` detection is unchanged — the rows extracted against
the rows in the section's OCR tables of the same width, a floor of 30 and a "fewer than half"
ratio — and under `fail` the partial rows and the diagnosis are written before the section
fails, so a truncated run reports `FAILED` with a message naming the rows extracted, the OCR
estimate and the remedy. When the matched evidence is under 30 rows while 30 or more rows came
back, the section carries `extraction_row_count_unverified` (`info`) instead of silence
(#1489). It reports the absence of evidence and never a shortfall. ⚠️ **Its floor cuts both
ways**: a list truncated to *fewer* than 30 rows on a document without exact-width tables is
reported by neither issue, which is exactly the shape of Sonnet 5.5's 10-row Textract LAYOUT
run on `manylists_400` in §5.1. ⚠️ **And an `info` issue is all a truncation above 30 rows gets
where there is no table to match**: Sonnet 5 `:1m`'s 43-row LAYOUT run on the 800-row document
and Opus 5.5's 300-row advanced LAYOUT run on a 400-row one (§5.1) each carry only
`extraction_row_count_unverified`.

**The default is `warn`.** The reason is the check's evidence, not caution: matched tables
are summed over the whole section on width alone, and a 2- or 3-property array modelling an
entity *group* is structurally identical to one modelling table rows. On the default preset a
completely correct extraction of `Bank-Statement.account_summary` (2 properties, 5 rows)
scores 0.13, because a monthly statement's 31-row two-column Daily Balance table is counted as
evidence about it. Nine such fields ship in the config library, so `fail` as a default would
fail correct extractions.
[Extraction and confidence](../extraction-and-confidence.md#why-fail-is-opt-in-and-what-to-check-before-turning-it-on)
lists the shapes to check before turning it on. What none of this establishes is the
**false-failure** rate against real corpora: the group-shaped-array problem was found by
reading the shipped schemas, **not measured** on a document set.

### Simple-mode size limit, and what to do beyond it

On v0.6.7 simple mode reported "complete" at 1,200 rows and recovered 0.72–0.79 of the rows
at 3,200 — and that completeness was an artefact of a different behaviour: the classifier
split every large document into 6–18 sections, each small enough to extract. With #726/#817
every document is one section and that scaffolding is gone. Three things follow:

1. **The simple-mode envelope for a complete, fully scored result on this corpus is 400 rows /
   9 pages.** At 800 rows the control model returns every row but stops the confidence pass
   one row short on this release, and §5.1 measures the *same* 17-page document in simple mode
   returning between 0 and 141 of 800 rows on some runs of five of the nine Claude and Astra
   arms while reporting `COMPLETED`, the shipped default among them (2 of its 14 runs). The
   single long response is what varies, and which side of the limit a run lands on moves with
   the model and with the input text. **Treat ~400 rows / ~9 pages as the comfortable
   simple-mode envelope and 800 as the edge of it**; use advanced mode above that.
2. **Above the envelope, simple mode returns the rows without most of the confidence.** At
   1,200 to 3,200 rows the extraction is complete at the control model and 5–7%, 19–79% and
   97% of the rows are unscored across three draws. That is not improved by tuning the
   extraction: the remedy at every size above the envelope is advanced mode, which returns
   every row with confidence at all seven sizes. The `assessment_incomplete` message names two
   other remedies — more Lambda time, or less work per section — and on this evidence they
   treat the confidence half only.
3. ⚠️ **No single column summarises a simple-mode run at size.** `COMPLETED` is not evidence
   of completeness — §5.1's truncated-but-completed runs are the proof — and recall 1.000 is
   not evidence that the document is review-ready, because from 800 rows some rows are
   unscored. Read `status`, `completeness_recall`, `cells_compared` **and** `conf_coverage`
   together.

### Advanced mode: cost and processing time as documents grow

Advanced (agentic sharding) holds **recall 1.000, cell accuracy 1.000 and full confidence
coverage from 25 through 3,200 rows / 66 pages** at the control model, on 21 of 21 runs, on
denominators from 50 to 6,400 `cells_compared` per run — and, in the premium study (§5.2), at
Sonnet 5 and GPT-6 Astra too.

The practical limits are **cost and wall-clock**, and at the control model both stay modest:
**$1.9303 and 251 s at 3,200 rows** (mean of three, $1.73–2.33), against $0.0625 and 28 s at
25 rows. Cost is close to **linear in rows from 400 upward** — $0.00067, $0.00070, $0.00063,
$0.00063 and $0.00060 per row at 400, 800, 1,200, 1,600 and 3,200 rows — so there is no cost
cliff at the top of this series; the 25-row point is the outlier, at $0.0025 per row, because
the fixed per-document overhead dominates a one-page document.

**From 100 rows upward advanced mode is the cheaper mode as well as the complete one**:
$0.0890 against simple's $0.1434 at 100 rows, $0.2683 against $0.5221 at 400, $0.5583 against
$1.3386 at 800, $1.0155 against $3.0259 at 1,600, and **$1.9303 against $4.2314 at 3,200,
under half** — and simple mode from 800 rows up still leaves rows unscored that advanced mode
scores in full. Only the one-page document is cheaper in simple mode ($0.0447 against
$0.0625). Above 400 rows much of the difference is the confidence pass, which costs
$0.04–0.22 per document in advanced mode from 800 to 3,200 rows and $0.40–1.16 in simple mode.
For the shipped default at the 3,200-row size, §5.2's `astracap` measures Sonnet 5 at
**$1.66–2.22 over two repeats, 263 s mean**.

---

## 4. Cost and its run-to-run variation (5 repeats of one 400-row document)

Agentic-advanced cost is **non-deterministic run-to-run** (the agent's turn count varies,
and so does how much of the prompt the cache already holds), so a single sample cannot
resolve a cost difference between configs. The suite measures cost with repeats and reports
mean ± stdev + coefficient of variation (CV); a cost difference is only trustworthy when it
exceeds the sampling spread.

Same document (`med_narrow`, 400 rows / 9 pages), 5 repeats per cell, 25 runs per model —
one suite at the shipped default and one at the control. In **both** suites all 25 runs
returned `COMPLETED` at **recall 1.000**, **cell accuracy 1.000 over 800 `cells_compared`
per run** and **one section**, so every figure below is a cost comparison between
configurations that all did the job, with no completeness difference confounding it. The
Blueprint mode cell (`BDA / advanced / separate`) is in both tables because the suite names
it; it ran Blueprint mode, so its extraction mode and assessment setting do not apply and
its scalar accuracy is not measurable (§2e).

Extraction model **Sonnet 5**, the shipped default (`cost__extraction-model-sonnet5`):

| config (OCR / mode / assessment) | cost mean ± stdev | CV | min–max | sections/run |
|----------------------------------|-------------------|---:|---------|---|
| Textract TABLES / advanced / separate | **$0.247 ± $0.035** | 14.1% | $0.221–0.309 | 1 ×5 |
| Textract TABLES / advanced / integrated | $0.290 ± $0.038 | 13.0% | $0.249–0.324 | 1 ×5 |
| Blueprint mode (`core-bda-adv-sep`) | $0.360 ± $0.000 | 0.0% | $0.360–0.360 | 1 ×5 |
| Textract TABLES / **simple** / separate | $0.531 ± $0.002 | **0.4%** | $0.530–0.535 | 1 ×5 |
| Textract LAYOUT / advanced / separate | $0.918 ± $0.144 | 15.7% | $0.746–1.096 | 1 ×5 |

The same five cells at the **control model, Sonnet 4.6** (`cost`, also 5 repeats, all
complete, one section each):

| config | cost mean ± stdev | CV | min–max |
|---|---|---:|---|
| Textract TABLES / advanced / separate | **$0.246 ± $0.009** | 3.5% | $0.231–0.251 |
| Blueprint mode (`core-bda-adv-sep`) | $0.360 ± $0.000 | 0.0% | $0.360–0.360 |
| Textract TABLES / simple / separate | $0.522 ± $0.000 | **0.1%** | $0.522–0.523 |
| Textract LAYOUT / advanced / separate | $1.258 ± $0.049 | 3.9% | $1.236–1.345 |
| ⚠️ Textract TABLES / advanced / integrated | **$2.401 ± $0.048** | 2.0% | $2.366–2.454 |

**Findings**

- **At 400 rows advanced mode is the cheaper one, by about half.** On the matched Textract
  TABLES pair, advanced costs **$0.247 against simple's $0.531** at Sonnet 5 and **$0.246
  against $0.522** at the control. The ranges do not overlap: the dearest TABLES advanced run
  at Sonnet 5 ($0.309) is below the cheapest simple run ($0.530). The v0.6.16 edition measured
  $0.252 against $0.536 at Sonnet 5, so the shape and the level are unchanged.
- **Blueprint mode costs the same on every run**, $0.360 for the nine-page document at either
  model, because it is priced per page and reads neither model setting; it sits between the
  two TABLES modes.
- **Most of the advanced-mode spread at the shipped default is the first run of each cell
  paying for the prompt cache.** At Sonnet 5 the first TABLES advanced run wrote 28,600
  cache-write tokens and cost $0.309, and the next four $0.221–0.236. At the control the same
  cell wrote none on any run and is at CV 3.5%; that the prompt was already cached by other
  lanes' runs on the stack is the likely reading, not a verified one. The five repeats of a cell run back to back on one document, so
  later repeats read what the first wrote. A deployment processing many similar documents sees
  the warm figure; a one-off document sees the cold one.
- **Simple mode is the predictable one at both models**, at CV 0.1% and 0.4%. One of the five
  Sonnet 5 simple runs gets one of the document's two scalar fields wrong (`scalar_accuracy`
  0.5) while every row's values are right; every other run of both suites has both scalar
  fields right.
- **Budget the maximum, not the mean.** The largest gap between a cell's mean and its own
  worst run is Sonnet 5's TABLES advanced `separate` cell, **$0.309 against a $0.247 mean, 25%
  above it**, and Sonnet 5's LAYOUT advanced cell, 19% above. **No cell exceeds the harness's
  CV > 0.25 unreliable-at-current-n flag** on this release (v0.6.16: one), so every mean here
  is resolved at n=5.
- ⚠️ **The agentic + `integrated` cell is not a clean configuration cost at the control.** At
  Sonnet 4.6 it is **$2.401 against the `separate` cell's $0.246 — 9.8× —** and all five runs
  carry `extraction_output_truncated`, with extraction output averaging **128,356 tokens
  against the `separate` cell's 485**: the agent is emitting inline assessment, overrunning
  its output budget and retrying, and the dollar figure is mostly that retry. At Sonnet 5 the
  same cell reads $0.290, 17% above `separate`, and carries `assessment_incomplete` on 5 of 5
  runs, with 1–5 rows of 400 unscored. Both arms reach recall 1.000 and cell accuracy 1.000 over
  800 cells. Use `separate` on the agentic path; §2a measures the same contrast across seven
  document sizes.
- **LAYOUT / advanced is the dearest advanced option at both models, not the cheapest.** Its
  *minimum* run ($0.746 at Sonnet 5, $1.236 at the control) sits above the TABLES advanced
  cell's *maximum* ($0.309, $0.251), so the ordering holds run-to-run rather than only on the
  mean. Extraction is where it goes: $0.827 of its $0.918 at Sonnet 5, with extraction output
  of about 30,900 tokens per run against 428 for TABLES — LAYOUT text carries no Markdown table
  for the tool to parse, so the agent writes the rows out itself. At the control the cell
  costs $1.258, against $0.917 on the v0.6.16 edition for the same configuration; the cause of
  that rise was not examined, and the new `extraction.agentic.single_agent_token_limit`
  default (a short section goes to one agent) is one candidate.
- **Why advanced costs anything at all, given the deterministic table tool:** it is a
  multi-turn agent loop, and each turn re-sends the growing conversation as *input* tokens,
  most of them cache reads. With one section per document that loop now runs once, and on a
  table the tool parses the agent's own output is small.

> **Model note.** §4's Sonnet 5 table is the only Sonnet 5 measurement in §2–§4; §2 and §3
> are at the control, so compare §4's control table with those and read the Sonnet 5 table
> against §5. Do not compare absolute dollars across the two tables — only shapes.

> Methodology note: run these cells with `--suite cost` (or `--repeats ≥5`); the harness
> flags any cell with cost CV > 0.25 as unreliable-at-current-n, and
> `aggregate.py --compare` only reports a cost regression when the mean shift exceeds the
> combined sampling spread. That treatment covers accuracy and completeness too
> ([index.md](index.md)).

---

## 5. Choosing models by document type

Everything above holds the extraction model at the cross-version control. This section
varies it — and the classification and confidence models — on the **same 19-cell ×
7-document Pipeline-mode grid** (`coresynth`, 133 Pipeline-mode runs per model; the two
Blueprint mode cells of each set are left out, because Blueprint mode does not use the swept
model), plus a dedicated premium study on the documents where a premium model *could*
matter, plus (§5.6, not re-run) the classification configuration on a labelled packet corpus.
Every model row below is computed by the same scorer on the same documents; rows are directly
comparable.

Models: Amazon Nova Lite and Nova Pro (the cheap end), Claude Haiku 5.5, Claude Sonnet 4.6
(the study's cross-version control), **Claude Sonnet 5 (the shipped default)**, Sonnet 5 `:1m`
(the 1M-token-context variant), Claude Sonnet 5.5, **Claude Sonnet 5.6**, Claude Opus 5, Claude
Opus 5.5, **Claude Opus 5.6**, and OpenAI GPT-6 Astra (`us.`, and `global.` in §5.2). Sonnet 5.6
and Opus 5.6 are measured for the first time. Nova 2 Lite classification and Nova Lite
confidence are held at their defaults except where they are the axis.

### 5.1 Extraction model — the full grid

**Every selectable extraction model was measured on v0.7.1.** Nine ran the 19-cell ×
7-document `coresynth` grid; the two Nova models cannot complete the agentic path
([#895](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/895))
and ran `simplegrid`, its 8 simple-mode Pipeline cells, instead, so they are reported against
that matrix's own control and never averaged in. The grid's documents run to **800 rows / 17
pages**; the larger sizes are §3's and §5.2's territory. **All 1,197 Pipeline-mode runs of the
nine-arm grid completed**, and all 168 of the three `simplegrid` sets.

#### Model selection at a glance

One row per selectable model. Each completeness column is `recall` with the number of runs
that returned the whole list, over the document profile's runs of the grid (both modes unless
the column says otherwise); accuracy is the profile's mean cell accuracy where it is below
1.000. The cost per document is the grid mean, which mixes simple and advanced cells, and is
comparable only within the same matrix. Latency is the median end-to-end `wall_s` per
document, under the load of six to eleven concurrent suites.

| Model | Cost tier (`us.` $/MTok in / out) | ≤ 1-page form | ≤ 100 rows / 3–4 pp | 400 rows / 9 pp | 800 rows / 17 pp, simple | 800 rows / 17 pp, advanced | Grid cost/doc | Median wall/doc | Window, and largest single request measured |
|---|---|---|---|---|---|---|---:|---:|---|
| Amazon Nova Lite *(simplegrid)* | lowest, $0.06 / $0.24 | 1.000 (8/8) | 1.000 (16/16), **cell acc 0.866** | **0.173 (0/24)** | **0.251 (0/8)** | cannot run (#895) | $0.131 ‡ | 99 s | 300K; returns at most 241 of 400 rows at 9 pp |
| Amazon Nova Pro *(simplegrid)* | low, $0.80 / $3.20 | 1.000 (8/8) | 0.998 (15/16), **cell acc 0.964** | **0.235 (0/24)** | **0.247 (0/8)** | cannot run (#895) | $0.181 ‡ | 181 s | 300K; returns at most 201 of 400 rows at 9 pp |
| Claude Haiku 5.5 | lowest Claude, $0.11 / $0.55 (5× above 100K input) | 1.000 (19/19) | 1.000 (38/38) | 0.969 (55/57) | **0.788 (11/14)** | 1.000 (5/5) | $0.202 † | 126 s | 1M; 17 pp complete on 11 of 14 simple runs |
| Claude Sonnet 4.6 *(control)* | standard, $3.30 / $16.50 | 1.000 (19/19) | 1.000 (38/38) | 1.000 (56/57) | 1.000 (14/14) | 1.000 (5/5) | $0.578 | 129 s | 200K; **66 pp accepted and complete**, 3% confidence-scored (§3) |
| **Claude Sonnet 5** *(shipped default)* | standard, $2.20 / $11.00 | 1.000 (19/19) | 1.000 (38/38) | 1.000 (57/57) | 0.882 (12/14) | 1.000 (5/5) | $0.464 | 144 s | 200K; 26 pp complete 5/5; 66 pp accepted, **truncated to 10–43 rows** (§5.2) |
| Claude Sonnet 5 `:1m` | standard, $2.20 / $11.00 | 1.000 (19/19) | 1.000 (38/38) | 1.000 (57/57) | **0.734 (10/14)** | 1.000 (5/5) | $0.454 | 144 s | 1M; 17 pp complete on 10 of 14 simple runs |
| Claude Sonnet 5.5 | standard, $2.20 / $11.00 | 1.000 (19/19) | 1.000 (38/38) | **0.796 (45/57)** | 0.930 (13/14) | 1.000 (5/5) | $0.429 | 102 s | 1M; 17 pp complete on 13 of 14 simple runs |
| **Claude Sonnet 5.6** | standard, $2.20 / $11.00 | 1.000 (19/19) | 1.000 (38/38) | **1.000 (57/57)** | **1.000 (14/14)** | 1.000 (5/5) | $0.456 | 143 s | 1M; 17 pp complete on 14 of 14 |
| Claude Opus 5 | premium, $5.50 / $27.50 | 1.000 (19/19) | 1.000 (38/38) | 1.000 (57/57) | 1.000 (14/14) | 1.000 (5/5) | $0.896 | 180 s | 200K; 17 pp complete on 14 of 14 |
| Claude Opus 5.5 | premium, $4.40 / $22.00 | 1.000 (19/19) | 1.000 (38/38) | 0.996 (56/57) | 0.929 (13/14) | 1.000 (5/5) | $0.706 | 143 s | 200K; 17 pp complete on 13 of 14 simple runs |
| Claude Opus 5.6 | premium, $4.40 / $22.00 | 1.000 (19/19), **cell acc 0.974** | 1.000 (38/38), cell acc 0.987 | 1.000 (57/57) | 1.000 (14/14) | 1.000 (5/5) | $0.741 | 129 s | 1M; 17 pp complete on 14 of 14 |
| OpenAI GPT-6 Astra | premium, $11.00 / $55.00 | 1.000 (19/19), **cell acc 0.974** | 1.000 (38/38) | 1.000 (57/57) | 1.000 (14/14), cell acc 0.964 | 1.000 (5/5) | $1.130 ◊ | 123 s | 1.05M; 17 pp complete 14/14; **26 pp: no usable row**, 66 pp refused (§5.2) |

(‡ over `simplegrid`'s 8 simple-mode cells, against $0.469 for that matrix's Sonnet 4.6
control; † a lower bound, see below; ◊ a lower bound, see below. The `cells_compared` behind
each column are in the tables that follow. The window is the model's input window in
`config_library/model_config_limits.yaml`; by each family's documented image rule a 200K window
holds about 43 pages of full-size page images and a 1M window about 210, but the simple-mode
extraction phases measured here metered from about 3,100 input tokens a page (Sonnet 4.6) to
5,900 (Sonnet 5 at 66 pages), and both of those models accepted a 66-page request that their
recorded 200K window should not hold, so neither figure is a measured ceiling — the column
gives the largest document each model was measured on in one request)

**The full grid.** Ranked by completeness:

| extraction model | runs | completed | mean recall | mean cell accuracy | `cells_compared` | grid cost | wall/doc (mean) | % conf leaves < 0.9 |
|---|---:|---:|---|---|---:|---|---:|---|
| **Claude Sonnet 5.6** | 133 | **133** | **1.0000** | **1.0000** | **83,790** | **$60.59** | 184 s | 0.000% |
| Claude Opus 5 | 133 | **133** | **1.0000** | **1.0000** | **83,790** | $119.14 | 264 s | 0.001% |
| Claude Opus 5.6 | 133 | 133 | **1.0000** | 0.9925 | 83,790 | $98.51 | 205 s | 0.003% |
| GPT-6 Astra | 133 | 133 | **1.0000** | 0.9925 | 83,790 | $150.25 ◊ | 177 s | 0.002% |
| Claude Opus 5.5 | 133 | 133 | 0.9906 | 1.0000 | 81,990 | $93.89 | 221 s | 0.009% |
| Claude Sonnet 5 *(shipped default)* | 133 | 133 | 0.9876 | 0.9998 | 81,154 | $61.76 | 234 s | 0.003% |
| Claude Sonnet 5 `:1m` | 133 | 133 | 0.9720 | 0.9999 | 77,832 | $60.37 | 224 s | 0.004% |
| Claude Haiku 5.5 | 133 | 133 | 0.9645 | 0.9997 | 77,630 | $26.87 † | 181 s | 0.001% |
| **Claude Sonnet 5.5** | 133 | 133 | **0.9049** ※ | 1.0000 ※ | 72,882 | $57.05 | 175 s | 0.000% |
| *Claude Sonnet 4.6 (control, §2)* | 133 | 133 | 1.0000 | 0.9994 | 83,788 | $76.93 | 197 s | 0.002% |

⚠️ **Read `cells_compared` alongside the accuracy columns, not after them.** A cell the arm
never returned is a cell it is not scored on, so an arm that returns fewer rows is graded on
a smaller denominator — the range here is 72,882 to 83,790, a 15% spread. That is why the
recall column is the one to rank on and the accuracy column is a statement about the rows an
arm *did* return. Sonnet 5.5's 1.0000 over 72,882 cells and Sonnet 5.6's 1.0000 over 83,790
are not the same achievement.

**Sonnet 5.6 is the cheapest arm at ceiling on the full denominator.** Claude Sonnet 5.6
completed 133 of 133 runs at **recall 1.0000 and cell accuracy 1.0000 over all 83,790
cells**, with no short run on any document, in either mode, for **$60.59**. Claude Opus 5 did
the same for **$119.14, 1.97×**; both are flat-rate, so that is a true ratio. The shipped
default, Sonnet 5, cost **$61.76** for recall 0.9876 over 81,154 cells; Sonnet 5 and Sonnet 5.6
are priced identically on input and output and Sonnet 5.6 is half the price on cache reads, so
the two compare directly, and on one draw per cell Sonnet 5.6 is 2% cheaper and complete where
Sonnet 5 is not. Three properties of Sonnet 5.6 make some of its columns non-comparable with
Sonnet 5's, and none affects the accuracy or completeness above: it **rejects a forced
`toolChoice`**, so its `force-on` cell ran the prose path with `forced_tool_attempted` 0; its
thinking **cannot be disabled**; and its default window is 1M with no `:1m` id, which widens
the derived agentic shard budget.

**The premium arms buy nothing over Sonnet 5.6 on this corpus.** Opus 5 matches it at 1.97×
the price. **Opus 5.6 and GPT-6 Astra reach recall 1.0000 and lose one configuration cell's
values**: in `enforce-off` — validation and coercion off — each scores **0.5000** on two
documents (Opus 5.6 on `tiny_form` and `small_narrow`, Astra on `tiny_form` and
`large_narrow`), one of the two scored columns wrong on every row, and 1.0000 in every other
cell, for cell accuracy 0.9925 over 83,790 cells. For Astra that is the shape the v0.6.8 and
v0.6.16 editions traced to amounts emitted as strings; for Opus 5.6 the extracted values were
not inspected, so the same cause is inferred. **Keep `extraction.validation` and `coercion` at
their defaults with either model.** Opus 5.6 costs **$98.51, 1.63× Sonnet 5.6**, and Astra's
**$150.25 is a lower bound**, so Sonnet 5.6 is **at least 59% less** than Astra for a better
result. Opus 5.5 ($93.89) is 21% below Opus 5 on the same `us.` regional band, and is short
on two runs (below).

**Where the arms below the top fall short, it is the list, and it is mostly simple mode on
the 17-page document.** Five of the nine arms return a partial 800-row list on some
simple-mode runs of `large_narrow`, each run `COMPLETED`; in advanced mode **every arm returned
800 of 800 on 5 of 5**:

| arm | simple-mode runs on `large_narrow` returning all 800 | rows returned on the short runs | what the short runs report |
|---|---:|---|---|
| Sonnet 5 *(default)* | 12 of 14 | 141, 141 (`force-on`, `so-on`) | `extraction_rows_below_ocr_estimate` on both |
| Sonnet 5 `:1m` | 10 of 14 | 43, 43, 43, 92 | `extraction_rows_below_ocr_estimate` on 3; ⚠️ only `extraction_row_count_unverified` (`info`) on the Textract LAYOUT run |
| Sonnet 5.5 | 13 of 14 | 10 (`so-on`) | `extraction_rows_below_ocr_estimate` |
| Haiku 5.5 | 11 of 14 | 0 (`force-on`), 0 (`so-on`), 20 (`split-disabled`) | `extraction_incomplete` on the two empty runs, `extraction_rows_below_ocr_estimate` on the other |
| Opus 5.5 | 13 of 14 | 0 (`so-on`) | `extraction_incomplete` |

So per-document recall on `large_narrow` is 0.913 for the default (v0.6.16: 0.672, 6 of 13
runs complete), and the shortfall is flagged on every default run. One draw per cell, so read
the improvement as much as the variability of a bimodal behaviour as a release effect. Two
further short runs are off that document: Haiku 5.5's `force-on` cell also returned 0 of 400
rows on `wide_400` and 100 of 400 on `manylists_400`, and ⚠️ **one Opus 5.5 run lost rows in
advanced mode**: Textract LAYOUT on `med_narrow` returned 300 of 400 rows with only
`assessment_truncated` and `extraction_row_count_unverified` (`info`) to show for it, the one
advanced-mode row loss in the 1,197 runs. All four runs in the grid that returned **no rows at
all** are in the forced-tool or structured-outputs cells (three Haiku 5.5, one Opus 5.5), and those
cells hold most of the other short runs too; whether constrained decoding makes a truncated or
empty response more likely on long lists is not established by one draw per cell.

※ ⚠️ **Do not read Sonnet 5.5's row as "cheap and perfectly accurate". Its mean recall hides
a bimodal failure, and its cell accuracy is computed on the rows it chose to return.** 13 of
its 133 runs lose most of the list, every one of them in simple mode, 12 on a 400-row
document. [#1494](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1494)
is closed, and the behaviour is measured again on this release:

| rows returned | runs | documents | cells compared per run | what the run reports |
|---|---:|---|---:|---|
| **2** of 400 | 1 | `med_narrow` | 0 | `extraction_list_field_not_a_list` and `extraction_validation_failed` |
| **10** of 400 or 800 | 7 | `med_narrow` (3), `manylists_400` (2), `wide_400` (1), `large_narrow` (1) | 20 | `extraction_rows_below_ocr_estimate` on 5; ⚠️ **nothing** on the Textract LAYOUT run on `manylists_400`, and only `assessment_recovered_with_retries` on the `so-on` run on `wide_400` |
| **12** of 400 | 3 | `med_narrow` | 24 | `extraction_rows_below_ocr_estimate` |
| **20** of 400 | 2 | `med_narrow`, `manylists_400` (both `so-on`) | 40 | `extraction_rows_below_ocr_estimate` |

(the 10-row line counts six 400-row runs and the one 800-row run of the previous table)

So "cell accuracy 1.0000" on those runs means **100% correct on the 2 to 20 rows it returned**.
Per-document recall is **0.591 on `med_narrow`, 0.847 on `manylists_400`, 0.949 on
`wide_400`** and 0.948 on `large_narrow`, against 1.0000 on the three smaller documents. On a
400-row list this model is the **worst** Claude arm in the table, as in the v0.6.14 and
v0.6.16 editions. **Detection still has the structural gap, and it is wider than on v0.6.16**:
two of the thirteen short runs carry no completeness issue at all — a Textract LAYOUT run,
which emits no Markdown tables to check a row count against, and a Textract TABLES run with
structured outputs on — and each returned 10 rows, under the 30-row floor below which even
`extraction_row_count_unverified` does not fire.

**Recommendation: do not select Claude Sonnet 5.5 for list extraction on documents of a few
hundred rows in simple mode.** It is sound on the smaller documents and in advanced mode (15 of
15 complete at 400 rows, 5 of 5 at 800). It **rejects a forced `toolChoice`** (its `force-on`
cell measures the prose path), rejects `temperature`/`top_p`/`top_k` (the accelerator strips
them for this model id), and its default window is 1M with no `:1m` id, which makes its derived
agentic shard budget far wider than Sonnet 5's.

**Claude Haiku 5.5 is at ceiling up to 100 rows, at a measured fraction of the default's
price, and short above it in simple mode.** It is at recall 1.0000 and cell accuracy 1.0000
over 7,790 cells on the three documents of 100 rows or fewer (57 of 57 runs), and on the two
100-row documents it costs **$0.068 per document in simple mode against Sonnet 5's $0.180** on the
same cells — and those simple-mode
figures are true measurements, because no Haiku 5.5 simple-mode run on those documents used
more than 29,873 input tokens in its whole extraction phase, far below the 100,000-token band.
That is **0.38× the default's cost** on documents of that size. Above 100 rows it falls short
in simple mode (40 of 42 complete at 400 rows, 11 of 14 at 800), and in advanced mode it is
complete on 20 of 20 runs at 400 and 800 rows for a figure that is a lower bound (†). Its grid
total of $26.87 is a lower bound for the same reason and carries no ratio.

† Haiku 5.5's grid figure includes advanced-mode runs, whose individual requests may cross
the 100,000-token band, so it is a **lower bound**; its simple-mode figures on documents of up
to 400 rows are exact (see the header). ◊ GPT-6 Astra's grid figure includes advanced-mode
runs and is a **lower bound** for the 272,000-token band; its simple-mode figures are exact.
Sonnet 5, 5.5 and 5.6 are priced identically on input and output, so their $61.76, $57.05 and
$60.59 compare directly. `wall/doc` is the mean of each run's end-to-end `wall_s` (OCR,
classification, extraction and the confidence pass together), populated on all 133 rows of
every arm. The arms ran in parallel lanes on one stack within the same eleven hours, with
different lanes beside them, so wall-clock carries their load; compare it within this table
rather than with other sections.

**Forcing and structured outputs on the newer models.** Sonnet 5.5, Sonnet 5.6, Opus 5.5 and
Opus 5.6 all reject a forced `toolChoice`; their `force-on` cells reach `COMPLETED` with
`toolChoice: auto`, so the completion count there is not a result on the forcing axis.
Bedrock structured outputs (`so-on`) were applied on 7 of 7 documents for every Claude arm and
are unavailable for GPT-6 Astra, whose `so-on` cell records the skip and runs unconstrained.

**The cheap end does not fail, it silently under-returns**, which is the more dangerous shape.
On the `simplegrid` matrix (8 simple-mode Pipeline cells × 7 documents, 56 runs per arm):

| extraction model (`simplegrid`) | runs | completed | mean recall | mean cell accuracy | `cells_compared` | grid cost | % confidence leaves < 0.9 |
|---|---:|---:|---|---|---:|---|---|
| `simplegrid` control (Sonnet 4.6) | 56 | 56 | 1.0000 | 0.9985 | 35,278 | $26.23 | 0.000% |
| Amazon Nova Pro | 56 | **56** | **0.5637** | 0.8530 | 10,936 | $10.13 | 0.000% |
| Amazon Nova Lite | 56 | **56** | **0.5387** | 0.6945 | 9,820 | $7.32 | 0.206% |

Both Nova arms completed **every run with no error** and returned **about half the rows**.
Nova Pro's 0.8530 cell accuracy is computed over 10,936 cells against the control's 35,278 —
it is "85% accurate on the rows it chose to return", not 85% accurate. On the three documents
of 100 rows or fewer both return every row (Nova Pro bar four rows on one run) but not every
value: Nova Pro is at cell accuracy 0.929 on `small_narrow` and 1.000 on `longdesc_100`, Nova
Lite at 0.847 and 0.886. Above 100 rows both return a fraction of the list — per-document mean
recall from 0.097 to 0.501, and no single run above 0.603 (241 of 400 rows, Nova Lite on
`manylists_400`; Nova Pro's best is 201 of 400) — `COMPLETED` every time.

⚠️ **And the confidence signal does not catch it.** Nova Lite flags **0.206%** of its
confidence leaves and Nova Pro **none**, on arms that returned about half the rows. There is
no safety net in the model's own confidence here; the completeness signals in `extraction_*`
are what catch it. **Neither model is viable for list extraction above 100 rows, and neither is
accurate on values at 100**; their dollar figures can be priced only against this matrix's own
Sonnet 4.6 control ($26.23 over 35,278 cells), never against the nine-arm grid.

### 5.2 Is a premium model worth it?

Three premium questions, one method: hold everything but `extraction.model` fixed, choose the
documents by **page count** — page images, not OCR text, are what fill a request — and repeat
every cell, so that "no" is a reportable answer. Two of the three suites ran on v0.7.1, on
2026-12-31; the third, `opus55value`, did not, and its subsection keeps the v0.6.16
measurement.

| suite | the pair, and what it asks | runs | completed | mean recall | mean cell accuracy | `cells_compared` | suite cost |
|---|---|---:|---:|---|---|---:|---|
| `astravalue` | Sonnet 5 against GPT-6 Astra — does a larger window buy data? | 100 | **100** | 0.9000 | 0.9998 | 72,500 | $96.86 ◊ |
| `astracap` | both models at the 66-page / 3,200-row ceiling, 2 repeats | 12 | **10** | 0.6680 | 1.0000 | 51,306 | $25.68 ◊ |
| `opus55value` *(v0.6.16, not re-run)* | Opus 5.5 against Opus 5 — is the newer model cheaper for the same result? | 40 | 40 | 1.0000 | 1.0000 | 20,000 | $15.78 |

Mean confidence over the two re-measured suites is 0.9881 on `astravalue` and 0.9843 on
`astracap`, and almost nothing is scored low anywhere in them: **66 of 116,933** confidence
leaves fall below 0.9 on `astravalue` and **0 of 76,913** on `astracap`. A review queue fed by
a 0.9 threshold would see essentially nothing from any of these arms — including, as the Astra
columns below show, from the runs that returned no usable row at all.

◊ Both Astra-bearing suite totals are **lower bounds** and carry no cost *ratio*, for the reason
given in the header. Where this section compares the two on cost over advanced runs it states
two dollar figures from the same suite and a **one-sided bound** over them; Astra's bias makes
"Sonnet 5 is at least X% less" safe. Astra's simple-mode figures are exact.

⚠️ **The first repeat of a cell pays for the prompt cache, and in these suites that is often
visible.** Each cell's five (or two) repeats run back to back on one document; the first
writes the cache and the rest read it, so the first is frequently the dearest run — Astra's
first `astracap` advanced run cost $4.32 against $2.12 for the second. Means below include the
first run; where a comparison depends on it, the warm repeats are stated too.

#### Opus 5.5 compared with Opus 5

The dedicated pair was not re-measured on this release; the table below is the v0.6.16
measurement, priced while both models' `us.` rows carried the `global.` rates. On this
release's grid (§5.1), both at the `us.` regional band, Opus 5.5 cost **$93.89 against Opus
5's $119.14, 21% less**, at cell accuracy 1.0000 on both, with Opus 5.5 short on two of 133
runs and Opus 5 on none. Opus 5.6, at the same rates as Opus 5.5, cost $98.51 and was complete
on 133 of 133 with one cell's values wrong (§5.1).

The suite is **two documents** — `small_narrow` (3 pp / 100 rows) and `med_narrow` (9 pp /
400 rows) — × two modes × two models × 5 repeats.

| arm | 3 pp / 100 rows | 9 pp / 400 rows | `cells_compared` | arm cost |
|---|---|---|---:|---|
| Opus 5 · simple | 1.0000 · 1.0000 · $0.26 | 1.0000 · 1.0000 · $0.96 | 5,000 | $6.08 |
| **Opus 5.5 · simple** | 1.0000 · 1.0000 · **$0.23** | 1.0000 · 1.0000 · **$0.82** | 5,000 | **$5.23** |
| Opus 5 · advanced | 1.0000 · 1.0000 · $0.14 | 1.0000 · 1.0000 · $0.35 | 5,000 | $2.48 |
| **Opus 5.5 · advanced** | 1.0000 · 1.0000 · **$0.11** | 1.0000 · 1.0000 · **$0.29** | 5,000 | **$1.99** |

(v0.6.16; each document column: `recall · cell accuracy · cost/doc`, means of 5.
`cells_compared` and `arm cost` are totals over that arm's 10 runs)

On v0.6.16 quality was a tie at the ceiling on identical denominators, and Opus 5.5 was **16%
less** over the same 10,000 cells (14% in simple mode, 20% in advanced). Both arms ran at
`reasoning_effort: low`, the shipped extraction default.

#### Sonnet 5 compared with GPT-6 Astra: does the larger context window extract more?

Four documents chosen so that the window is the variable: `small_narrow` (3 pp) and
`med_narrow` (9 pp) fit both models easily; `large_narrow` (17 pp) is the first document on
which Sonnet 5 in one request has returned a partial list; `dense_250` (26 pp, 8 columns, 4
interleaved lists, OCR noise) is the hardest. 5 repeats per cell, 100 runs, **100 completed**.

| cell | 3 pp / 100 rows | 9 pp / 400 rows | **17 pp / 800 rows** | **26 pp / 250 rows, dense** |
|---|---|---|---|---|
| Sonnet 5 · simple | 1.0000 · 1.0000 · $0.15 (1,000) | 1.0000 · 1.0000 · $0.53 (4,000) | **1.0000** · 1.0000 · $1.45 (8,000) | 1.0000 · 1.0000 · $1.10 (2,500) |
| Astra · simple | 1.0000 · 1.0000 · $0.36 (1,000) | 1.0000 · 1.0000 · $1.19 (4,000) | 1.0000 · 1.0000 · $2.60 (8,000) | **0.0000** · *not scored* · $1.33 (0) |
| `global.` Astra · simple | 1.0000 · 1.0000 · $0.25 (1,000) | 1.0000 · 1.0000 · $0.88 (4,000) | 1.0000 · 1.0000 · $2.00 (8,000) | **0.0000** · *not scored* · $1.00 (0) |
| **Sonnet 5 · advanced** | 1.0000 · 1.0000 · $0.09 (1,000) | 1.0000 · 1.0000 · $0.25 (4,000) | **1.0000 · 1.0000 · $0.49** (8,000) | **1.0000 · 0.9988 · $1.13** (2,500) |
| Astra · advanced | 1.0000 · 1.0000 · $0.14 (1,000) | 1.0000 · 1.0000 · $0.34 (4,000) | 1.0000 · 1.0000 · $0.73 (8,000) | 1.0000 · 0.9984 · $3.38 (2,500) |

(each cell: `recall · cell accuracy · cost/doc`, means of 5, with that cell's `cells_compared` in
parentheses. *not scored* means no row matched a truth key, so there was no cell to grade)

**Verdict: still no.** Read it column by column.

- **Where both models fit (3 and 9 pages)** both are at ceiling, and Astra costs more in every
  cell.
- **On the 17-page document Sonnet 5 matched Astra in simple mode on this release.** Both
  returned all 800 rows on 5 of 5 runs (Sonnet 5 on v0.6.16: 2 of 5), and Sonnet 5 cost $1.45
  against Astra's $2.60 (`us.`) and $2.00 (`global.`), both exact. Three of Sonnet 5's five runs
  left 1–3 rows unscored (`assessment_incomplete`). In advanced mode Sonnet 5 returns all 800 on
  5 of 5 for $0.49, a fifth of Astra's simple-mode price.
- **On the 26-page document the window buys nothing, and it fails without a usable signal.**
  Sonnet 5 in simple mode returns all 250 rows in 5 of 5 at cell accuracy 1.0000 over 2,500
  cells. Astra returns **no row that matches a truth key** — 0 of 250, no cell scored, status
  `COMPLETED` — on both the `us.` and the `global.` endpoint, 5 of 5 each, as in the v0.6.13,
  v0.6.14 and v0.6.16 editions. The run carries **757 confidence leaves, the count the complete
  runs carry**, mean confidence 0.99 and coverage 1.000. Its one processing issue is
  `extraction_row_count_unverified`, and ⚠️ **that is not a detection**: the same `info` issue
  appears on all ten Sonnet 5 `dense_250` runs, which returned every row, because this
  document's 8-column tables do not match the item schema's width. Nothing distinguishes the
  empty Astra result from a complete one.
- **Advanced Sonnet 5 does the job on all four documents** — recall 1.0000 everywhere, cell
  accuracy 1.0000 on three and 0.9988 on `dense_250` (Astra advanced 0.9984 there) — and it is
  the cheapest arm that does. Over the two advanced arms' identical **15,500 cells** it is
  **$9.77 against Astra's $22.92, at least 57% less**. Astra's advanced arm is not more accurate
  in any cell.

**What Astra is measurably good at here:** a `global.` endpoint that costs less than `us.` on
the same documents ($20.64 against $27.40 over 13,000 cells, $16.46 against $20.30 on the warm
repeats), and implicit prompt caching with no `<<CACHEPOINT>>` markers. What it is not, on this
evidence, is a reason to pay for extraction that Sonnet 5 already gets right at a fraction of
the price.

#### Largest document tested: 66 pages, 3,200 rows

| cell | repeats 0 · 1 (`recall · cell accuracy`) | conf coverage | `cells_compared` (total) | $/doc |
|---|---|---|---:|---|
| Sonnet 5 · simple | ⚠️ **`COMPLETED` with 10 and 43 of 3,200 rows** (0.003 · 1.000, 0.013 · 1.000) | 1.000 of the rows returned | 106 | $1.95 · $2.04 |
| Astra · simple | **FAILED** ×2 (too long) | — | 0 | $1.05 · $1.05 |
| **Sonnet 5 · advanced, default shards** | **1.0000 · 1.0000** ×2 | **1.000 ×2** | 12,800 | **$2.22 · $1.66** |
| Astra · advanced, default shards | 1.0000 · 1.0000 ×2 | 1.000 ×2 | 12,800 | $4.32 · $2.12 |
| Sonnet 5 · advanced, 25-page "wide" shards | 1.0000 · 1.0000 ×2 | **0.995 ×2** | 12,800 | $2.06 · $1.70 |
| Astra · advanced, 25-page "wide" shards | 1.0000 · 1.0000 ×2 | 0.9994 ×2 | 12,800 | $3.47 · $2.03 |

Three results, in the order they matter.

⚠️ **Simple mode on Sonnet 5 now accepts this document and truncates it, where it used to
refuse it.** On v0.6.16 all six simple-mode runs were turned away up front as too long for one
request, nothing attempted and nothing wrong returned. On v0.7.1 Astra still refuses it in
about 85 s (the $1.05 is the OCR and classification that preceded the refusal), but Sonnet 5
accepted it on both runs, returned **10 and 43 of 3,200 rows**, and reported `COMPLETED` with
`extraction_rows_below_ocr_estimate` — flagged, but under the default `warn` a success. Each
run metered **388,240 extraction input tokens**, almost twice the 200,000-token window
`model_config_limits.yaml` records for Sonnet 5, and 835 and 2,320 output tokens; whether that
was one request or several was not established. The
control model in §3 accepts the same document and returns every row. What changed since
v0.6.16 to let the request through was not established. **Do not run a document of this size
in simple mode on any model.**

**Both models hold the ceiling on the agentic path at default shards:** 3,200 of 3,200 rows at
cell accuracy 1.0000 with every row confidence-scored, on all four runs. Sonnet 5 costs
**$1.66–2.22** against Astra's **$2.12–4.32** on the same document; on the means ($1.94 against
$3.22) Sonnet 5 is **at least 39% less**, and on the warm second repeat of each at least 21%
less — bounds, not ratios. At the ceiling the premium model buys nothing and costs more.

**The 25-page "wide" shard buys nothing on Sonnet 5.** It costs about the same as the default
shard ($1.70–2.06 against $1.66–2.22) and leaves 0.5% of the rows without confidence on 2 of 2
runs (`assessment_incomplete`), where the default shard scores 100%. **Leave `shard_pages` at
its default on Sonnet 5.** On Astra the wide shard is the cheaper Astra configuration on the
first repeat and level on the second ($3.47 and $2.03 against $4.32 and $2.12), at 99.94%
coverage, and dearer than default-shard Sonnet 5 on both.

### 5.3 Classification model

At v0.6.7 Nova 2 Lite over-split every document 2–3×, which made Claude Haiku 4.5 the
better classifier on that release. That was a prompt defect, fixed in #817, and the axis has
been measured with the fixed prompt ever since. On v0.7.1 the axis is **Nova 2 Lite · Claude
Haiku 5.5 · Claude Sonnet 5**, each over the 19 Pipeline-mode cells × 7 documents of
`coresynth` at the control extraction model (Sonnet 4.6), 133 runs per arm, with one section
the truth for every document.

| classification model | runs | completed | sections correct | mean recall | mean cell accuracy | `cells_compared` | classification $/doc | total $/doc | grid cost |
|---|---:|---:|---:|---|---|---:|---|---|---|
| **Nova 2 Lite** *(shipped default)* | 133 | **133** | 131 / 133 | **1.0000** | 0.9994 | 83,788 | **$0.0069** | $0.584 | $77.71 |
| Claude Haiku 5.5 | 133 | **133** | **133 / 133** | **1.0000** | 0.9998 | 83,790 | $0.0081 † | $0.566 † | $75.22 † |
| Claude Sonnet 5 | 133 | **133** | **133 / 133** | **1.0000** | 0.9993 | 83,788 | $0.1257 | $0.689 | $91.63 |

† Haiku 5.5's dollar figures are **lower bounds** — banded pricing, see the header.

**All three arms complete every run on essentially the same 83,788–83,790 cells**, so these rows
need no denominator caveat and the differences between them are as small as they look.

**Guidance: keep Nova 2 Lite. Upgrading the classification model buys nothing measurable.** The
classifier is at its ceiling on this corpus: the boundary is right on 133 of 133 runs under
Haiku 5.5 and Sonnet 5, and on **131 of 133 under the default**, which split `manylists_400` in
two on two cells (`enforce-warn` and the LAYOUT simple cell), each returning every row. Across
the four editions that measured this axis each arm has missed 0–2 boundaries in 133 per
edition, which is one classifier draw in about a hundred. Downstream recall is 1.0000 in all
three and cell accuracy differs in the fourth decimal — the one row short on two arms is the
Bedrock-LLM OCR cell's 399 of 400, the same shape as §2.

What the upgrade does change is the bill. Sonnet 5's classification phase costs **$0.1257 per
document against the default's $0.0069 — 18×** — which lifts the whole-grid cost from **$77.71
to $91.63, 18% more**. Haiku 5.5's grid is $2.49 below the default's although its classification
phase is about $0.16 higher over the grid; the rest is draw-to-draw variation in the other
phases, and its figure is a lower bound.

The one boundary shape the default is known to get wrong — a reprinted running header, §7 — is
not a model problem either (the v0.6.7 probe measured Haiku 4.5 and Sonnet 5 failing the same
shape). Where classifiers *do* differ is the confidence score they emit: the v0.6.7
[classification-confidence study](studies/classification-confidence.md) measured Haiku 4.5's
calibration separation at 0.207 against Nova 2 Lite's 0.044 on DocSplit-Poly-Seq, so if you
*act* on classification confidence, read that study. Haiku 4.5 itself is not in the sweep;
`--set classification_model=haiku45` reproduces it on demand.

### 5.4 Confidence model

Re-measured in full on v0.7.1 — the 19 Pipeline-mode cells × 7 documents of `coresynth`, 133
runs per model, extraction held at the control (Sonnet 4.6):

| confidence model | runs | completed | mean recall | mean cell accuracy | `cells_compared` | mean confidence | leaves below 0.9 | coverage (mean, lowest run) | assessment $/doc | total $/doc | grid cost | wall |
|---|---:|---:|---|---|---:|---|---|---|---|---|---|---|
| **Nova Lite** *(shipped default)* | 133 | **133** | 1.0000 | 0.9997 | 83,790 | 0.9929 | **0** of 119,868 | **0.9997**, 0.979 | **$0.086** | **$0.565** | **$75.15** | 184 s |
| Nova 2 Lite | 133 | **133** | 1.0000 | 0.9997 | 83,790 | 0.9949 | 2 of 114,452 | 0.9903, **0.613** | $0.227 | $0.691 | $91.90 | 208 s |
| Claude Sonnet 5 | 133 | **133** | 1.0000 | 0.9997 | 83,790 | 0.9731 | **678** of 119,959 | **1.0000**, 1.000 | $0.642 | $1.136 | **$151.05** | **136 s** |

**All three arms completed every run on the identical 83,790 cells at identical recall and
cell accuracy**, so on this corpus the confidence model changes nothing about what is
extracted; the columns that differ are the score itself, its coverage, its cost and its
wall-clock.

**Discrimination is measurable on this edition, and it separates the graders.** The offline
calibration report (`aggregate.py --calibration` over the three summaries, Blueprint mode rows
left out; [Confidence Calibration](studies/confidence-calibration.md) describes the method)
pools each grader's `separate`-mode runs:

| confidence grader (`separate`) | runs | cells | wrong cells | ECE (mean-conf) | AUROC (unbinned) | populated bins | shipped verdict |
|---|---:|---:|---:|---:|---:|---:|---|
| **Nova Lite** *(default)* | 112 | 70,506 | 42 | 0.006 | **0.210** | **1** | degenerate, undiscriminating |
| Nova 2 Lite | 111 | 66,902 | 39 | 0.004 | 0.243 | 1 | degenerate, undiscriminating |
| **Claude Sonnet 5** | 112 | 70,560 | 40 | 0.029 | **0.970** | **8** | reliable |

⚠️ **This is a 40-observation measurement.** The extraction is too accurate to give more: every
wrong cell in all three arms is on the Bedrock-LLM OCR cell (`core-llm-simple-sep`), on four
documents, so the AUROC ranks about 40 wrong cells against 70,000 right ones, from one cell's
runs. What it does show is that the two Nova graders put every cell in one confidence bin, so
any ordering of their scores is arbitrary, while Sonnet 5 spreads them over eight bins and
puts the wrong ones near the bottom. The v0.6.8 study measured the same ordering (0.417, 0.465
and 0.859).

**Guidance: keep Nova Lite unless the score orders a review queue.** The default is the
cheapest at **$0.565 per document**, its coverage is essentially full (ten simple-mode runs on
the 800-row document left one to 17 rows unscored), and a 0.9 threshold on it flags nothing on
this corpus. **Nova 2 Lite is worse on every column the choice turns on**: +22% over the grid
($91.90 against $75.15), slower (208 s against 184 s), and it left **17–39% of the rows
unscored on four simple-mode `large_narrow` runs** (`assessment_incomplete`), where the default
left at most 2%.

**Sonnet 5 as the confidence model is the only grader here whose score ranks wrong values, and
it is a far more conservative scorer.** It scores **678 of 119,959** leaves below 0.9, against 0
and 2 for the Nova arms, for **$151.05 against $75.15** over the same grid, 2.01×, almost all of
it in the assessment phase ($0.642 per document against $0.086). That is about the 631 it
flagged in the v0.6.16 edition on the same grid. On the one cell with wrong values it lowered
its score where the Nova graders did not:

| confidence model | cell accuracy on that cell | `cells_compared` | mean confidence on that cell | leaves below 0.9 |
|---|---|---:|---|---|
| Nova Lite *(default)* | 0.9943 | 4,410 | 0.9972 | **0** of 6,664 |
| Nova 2 Lite | 0.9949 | 4,410 | 1.0000 | **0** of 6,664 |
| **Claude Sonnet 5** | 0.9949 | 4,410 | **0.9597** | **123** of 6,666 |

**The two cheap confidence models are blind here**: with about 0.5% of cells wrong they score
that cell at 0.997–1.000 and flag nothing, so a review queue fed by them would have caught none
of the corrupted identifiers. **Sonnet 5 does see them** — 123 of 6,666 leaves on that cell,
1.8%, against 0.5% on the rest of the grid. Most of what it flags (555 of 678 leaves) is on cells
with no wrong value at all, so its queue is mostly right values.

So: **Nova Lite is right where the extraction is trustworthy and the score is for after-the-fact
triage.** If the score gates human review *and* the corpus produces wrong values, Sonnet 5 is the
only confidence model in this grid that ranks them, at about 7.5× the assessment cost. Measure
the separation on your own error-bearing sample before paying that.

![Reliability diagram per confidence grader and mode, v0.7.1 confidence sweep](../../images/benchmark-v0.7.1-confidence-reliability.png)

### 5.5 Recommendations by document profile

**The headline of this edition's model axis is the same as the last four: on a large
document the *mode* matters more than the model, and this edition adds one model that does not
need it.** Measured on `large_narrow` (800 rows of ground truth, 17 pages), **all nine
`coresynth` arms return 800 of 800 rows in advanced mode** — 5 of 5 runs each, recall 1.0000 and
cell accuracy 1.0000 over 8,000 cells per arm. In the fourteen simple-mode cells the same nine
split into two groups, and the shipped default is in the second one:

| arm | simple mode (14 cells) | advanced mode (5 cells) |
|---|---|---|
| **Claude Sonnet 5.6** | 14/14 completed, **800 / 800 on all 14 (1.0000)**, 22,400 cells, acc 1.0000, $1.26/doc | 5/5, 800/800, 8,000 cells, acc 1.0000, $0.93/doc |
| Claude Opus 5 | 14/14, **800 / 800 on all 14**, 22,400 cells, acc 1.0000, $2.24/doc | 5/5, 800/800, acc 1.0000, $2.53/doc |
| Claude Opus 5.6 | 14/14, **800 / 800 on all 14**, 22,400 cells, acc 1.0000, $1.92/doc | 5/5, 800/800, acc 1.0000, $1.94/doc |
| GPT-6 Astra | 14/14, **800 / 800 on all 14**, 22,400 cells, acc 0.9643 (`enforce-off`), $2.73/doc | 5/5, 800/800, acc 1.0000, $2.38/doc ◊ |
| Claude Sonnet 5.5 | 14/14 "succeeded", 800 on 13, 10 on 1 (0.9295), 20,820 cells, acc 1.0000 | 5/5, 800/800, acc 1.0000, $0.91/doc |
| Claude Opus 5.5 | 14/14 "succeeded", 800 on 13, 0 on 1 (0.9286), 20,800 cells, acc 1.0000 | 5/5, 800/800, acc 1.0000, $1.45/doc |
| **Claude Sonnet 5** *(shipped default)* | 14/14 "succeeded", **800 on 12, 141 on 2 (0.8823)**, 19,764 cells, acc 0.9991, $1.20/doc | 5/5, 800/800, acc 1.0000, $1.02/doc |
| Claude Haiku 5.5 | 14/14 "succeeded", 800 on 11, 0–20 on 3 (0.7875), 17,640 cells, acc 0.9988 | 5/5, 800/800, acc 1.0000, $0.40/doc † |
| Claude Sonnet 5 `:1m` | 14/14 "succeeded", 800 on 10, 43–92 on 4 (0.7340), 16,442 cells, acc 1.0000 | 5/5, 800/800, acc 1.0000, $1.02/doc |

(the two Nova arms are not in this table: they ran the smaller `simplegrid` matrix and neither
finishes the agentic path, #895 — see §5.1. Costs are means over the cells of that mode)

⚠️ **The arms at the bottom do not fail on this document — they truncate, and report success.**
Five arms return 0 to 141 rows on some simple-mode runs, each `COMPLETED`, and the `cell_accuracy`
column stays at 0.999 or above **because it is computed on the rows they did return** — the
denominators are 16,442 to 20,820 cells against the complete arms' 22,400. Almost all of the
truncated runs carry `extraction_rows_below_ocr_estimate` (or, on the empty runs,
`extraction_incomplete`), so a deployment reading processing issues sees them; one reading
status does not. **Rank by completeness, never by completion rate, and never by an accuracy
figure without its denominator.**

With that in front of it, the per-profile answer. "Cheapest arm at ceiling" means the cheapest
arm that reaches recall 1.0000 *and* cell accuracy 1.0000 on that profile's documents, on a
denominator stated in the same cell, among arms whose cost can be quoted.

| Document profile | Cheapest arm at ceiling | Mode | Measured basis | Notes |
|---|---|---|---|---|
| Small forms, ≤ 1 page, few fields | **any model but Opus 5.6 and Astra with validation off; Nova Lite is the cheapest** | simple | `tiny_form`: Nova Lite and Nova Pro 8/8 at recall 1.0000 and cell accuracy 1.0000 over 80 cells on `simplegrid`, at $0.013 and $0.015/doc; every `coresynth` arm 19/19 at recall 1.0000, and cell accuracy 1.0000 over 190 cells for every arm but Opus 5.6 and Astra (0.9737, their `enforce-off` cells) | Effectively free: Nova Lite at $0.013/doc and the default at $0.043/doc produce the same result, and most of either figure is OCR; pick on price |
| Statements ≤ ~100 rows / ≤ 4 pages | **Claude Haiku 5.5** | simple | `small_narrow` and `longdesc_100`: Haiku 5.5 38/38 at recall 1.0000 and cell accuracy 1.0000 over **7,600 cells**, **$0.068/doc in simple mode against Sonnet 5's $0.180 (0.38×)**, an exact figure because no request crossed the band | **Not** the Nova models: they return every row and get 4–15% of values wrong (§5.1). Every Claude arm and Astra are at 1.0000 / 1.0000 here, so the default and Sonnet 5.6 ($0.18/doc in simple mode) are the choice if you want one model for every size |
| Statements ~400 rows / ~9 pages | **Claude Sonnet 5.6** in simple mode, or **any Claude or Astra arm but Opus 5.5 in advanced mode** | simple, or advanced | `med_narrow`, `wide_400`, `manylists_400`: Sonnet 5.6 57/57 at recall 1.0000 and cell accuracy 1.0000 over 45,600 cells, $0.585/doc in simple mode and $0.426 in advanced; the default 57/57 at recall 1.0000, cell accuracy 0.9997, $0.601 and $0.480 | ⚠️ **Do not use Claude Sonnet 5.5 here in simple mode** — recall 0.59–0.95 on the three documents, two short runs unreported (§5.1). Haiku 5.5 is complete on 15 of 15 advanced runs at $0.202/doc, a lower bound, and short on 2 of 42 simple ones. Advanced mode costs about half of simple mode here (§4) |
| **Statements ~800 rows / ~17 pages** | **any Claude or Astra arm in `advanced` mode**; in simple mode, only Sonnet 5.6 of the standard-price arms | **advanced** | `large_narrow`: all nine arms 5/5 at 800/800 rows, 8,000 cells, accuracy 1.0000 in advanced; Sonnet 5.6 also 14/14 in simple. Cheapest advanced arms whose cost can be quoted: Sonnet 5.5 $0.91, Sonnet 5.6 $0.93, Sonnet 5 and `:1m` $1.02 per document | **This is a configuration decision more than a model decision.** In simple mode the default returned the whole list on 12 of 14 runs |
| 1,000+ rows / 25–66 pages | **the shipped default, advanced, at `shard_pages: default`** | **advanced** | `astracap` on 3,200 rows / 66 pages: Sonnet 5 2/2 at recall 1.0000, cell accuracy 1.0000 over 12,800 cells and full confidence coverage, for **$1.66–2.22 against Astra's $2.12–4.32** per document. §3's `scaling` series holds 1.000 / 1.000 with full coverage through the same ceiling at the control model, 21 of 21 | Simple mode at 25–66 pages returns every row with **5–97% unscored** at the control (§3), and at 66 pages truncates to 10–43 rows on the default and is refused on Astra (§5.2). No other model was measured at these sizes |

**Where a premium model is actually required: nowhere in this corpus.** The premium end — Opus
5, Opus 5.6 and Astra — buys a complete 800-row list in *simple* mode, and Sonnet 5.6 does the
same at the standard price, while advanced mode gets every arm there for less than simple mode
costs. On no profile is a premium model the only one that completes: at 66 pages the only arms
that complete are the advanced ones, and Sonnet 5 is the cheaper of the two measured.

**Over the grid as a whole the answers are two.** **Claude Sonnet 5.6 is complete and exact on
every run** — recall 1.0000 and cell accuracy 1.0000 over **83,790 cells** — for **$60.59**,
about the shipped default's $61.76 and half of Claude Opus 5's $119.14 for the same result. The
default over the same grid reaches recall 0.9876 over 81,154 cells, all of the gap being two
simple-mode runs on the 17-page document.

So, plainly. **Keep the shipped default and turn on advanced mode for documents above ~400
rows** is right on cost — on table documents it is the cheaper mode as well as the complete one
— and it is what the per-profile table recommends at 800 rows and up. **Consider Claude Sonnet
5.6** where simple mode has to hold at 800 rows: it is the one standard-price arm that did, on
one draw per cell, with the caveats in §5.1 (no forced tool choice, thinking always on). **Use
Haiku 5.5** for statements and forms of up to about 100 rows, at about four tenths of the
default's cost. Nothing above those is worth buying on this corpus: the most expensive arm in the
sweep loses one configuration cell's values and costs at least 2.48× Sonnet 5.6.

**Documents whose values have to be worked out rather than read off a table follow a different
rule** (§2d, measured on the development build). Where a value is counted under a rule stated
elsewhere in the document, read off a chart or drawing, or decoded with the document's own
terminology, **keep simple mode**: on ExtractBench Pro it scored 55.2 and 51.5 mean value F1
against advanced mode's 36.5 and 36.4 at about the same cost, because advanced mode's shards
each see only five pages and the 12,000-token single-agent default keeps only short sections
whole. Switch a document to advanced mode when simple mode flags it `extraction_incomplete`:
on the three such documents advanced mode scored 23.8 to 65.1 where simple mode returned
almost nothing. Leave the correction pass off unless your own measurement shows it pays: it
added 3.0 ± 3.1 points for 28% more cost. No arm is near a ceiling on this set, and the long
single-page charts score 0 in every mode (§2d), so none of these is a configuration that
extracts such documents reliably.

### 5.6 Classification granularity, modality and strategy

This section was not re-measured on v0.7.1: the `clsvariants` driver did not run, so the table
and findings below are the v0.6.16 measurement, the third of these settings after the v0.6.13
and v0.6.14 editions'. `benchmarks/harness/run_classification_bench.py --variants` ran seven
named combinations on the first 20 packets of `DocSplit-Poly-Seq` (RVL-CDIP-derived, 13
classes, 298 pages, 5–20 pages per packet), with Nova 2 Lite — the shipped classification
default — on every call and `topk` class confidence (3 candidates). One run per variant per
packet, 140 document runs, on 2026-11-28, on the v0.6.16 stack. The scores are classification
scores; the pipeline runs on to extraction, which matters only where an extraction failure
takes a document out of the scored set.

| variant | granularity | sees | strategy |
|---|---|---|---|
| `page-both` *(the shipped default)* | page | text + images | `combined` |
| `page-text` | page | text | `combined` |
| `packet-both` | packet | text + images | `combined` |
| `packet-text` | packet | text | `combined` |
| `packet-images` | packet | images | `combined` |
| `split-then-classify-packet` | packet | text + images | `split_then_classify` |
| `split-then-classify-page` | page | text + images | `split_then_classify` |

Three metrics. **`class_accuracy`** is the share of pages given their true class.
**`boundary_accuracy`** is the share of true sections whose page range the variant reproduced,
whatever class it gave them, and **`label_accuracy`** is the share of those boundary-matched
sections that got the right class; the product `split_accuracy_without_order` is exactly
`boundary × label`. `label_accuracy` is undefined on a packet where no boundary matched, so its
document count can be lower than the other two.

**Every variant scored all 20 packets.** The content-filter refusal that took `packet_0018` out
of four variants' scored sets on v0.6.14 did not recur, and the two failure modes the v0.6.13
edition reported (image-bearing packet variants failing 18–20-page packets,
[#1676](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1676),
and `page-text` failing on a page with no OCR text,
[#1677](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1677))
stay closed. The comparison below is therefore over all 20 packets.

| variant | packets unscored (of 20) | class accuracy | boundary accuracy | label accuracy | calibration separation | classification $/page | $/document |
|---|---:|---:|---:|---:|---:|---:|---:|
| `page-both` *(default)* | 0 | 0.839 | 0.501 | 0.936 | 0.039 | $0.00096 | $0.0143 |
| `page-text` | 0 | 0.763 | 0.512 | 0.902 | **0.075** | $0.00093 | $0.0138 |
| `packet-both` | 0 | 0.785 | **0.736** | 0.817 | 0.062 | $0.00052 | $0.0077 |
| `packet-text` | 0 | 0.704 | 0.557 | 0.870 | 0.062 | $0.00035 | $0.0052 |
| `packet-images` | 0 | **0.870** | 0.590 | 0.898 | 0.037 | **$0.00026** | **$0.0039** |
| `split-then-classify-packet` | 0 | 0.773 | 0.675 | 0.926 | 0.036 | $0.00072 | $0.0106 |
| `split-then-classify-page` | 0 | **0.869** | 0.711 | **0.979** | 0.015 | $0.00097 | $0.0144 |

(`packet-images` scored 297 of the 298 pages; every other variant scored all 298. Label
accuracy is over the 16–19 packets per variant on which at least one boundary matched. Accuracy
columns: means of the per-packet figures over the 20 packets, the same reading the
v0.6.14 edition used over its 19. Calibration separation is `mean(conf | right) − mean(conf |
wrong)` over all pages the variant scored, and the cost columns are over the documents whose
metering read — all 20 on every variant)

**What this measures, with n = 20.**

1. **Page-level `split_then_classify` beat the default on every accuracy column on this run, at
   the default's price.** It had the best label accuracy of the seven variants, was level with
   `packet-images` on class accuracy (0.869 against 0.870, a fiftieth of a packet apart,
   over 297 scored pages for `packet-images` and 298 for every other variant) and
   second to `packet-both` on boundaries (0.711 against 0.736). It reproduced 0.711 of true section boundaries against the default's 0.501, gave
   the right class to 0.979 of the sections it bounded against 0.936, and to 0.869 of pages
   against 0.839, for the same classification spend per page. On v0.6.14 the same variant had
   the third-best boundary accuracy (0.684, behind `packet-both` and
   `split-then-classify-packet`) but trailed the default on class accuracy (0.782 against
   0.815) and tied it on labels (0.921 against 0.926). On the **19 packets both editions
   scored on every variant** its class accuracy moved 0.782 → 0.862 and its label accuracy
   0.921 → 0.978, while its boundary accuracy moved only 0.684 → 0.696. One packet moves a
   19-packet mean by up to 0.053, so its boundary lead over the default is consistent across
   two editions and its label and class gains are about one to one-and-a-half packets' worth.
2. **Packet granularity still places boundaries better than the default, by a variable
   margin.** The four packet-level variants reproduce **0.557–0.736** of true section boundaries
   against **0.501** for `page-both`. On the 19 shared packets their boundary accuracy moved by
   −0.018 to +0.043 between v0.6.14 and this run (`packet-both` 0.710 → 0.753, `packet-text`
   0.605 → 0.587, `packet-images` 0.600 → 0.589), each inside one packet's worth, so the fall
   the v0.6.14 edition recorded from v0.6.13 neither reversed nor continued. The direction —
   packet granularity bounds sections better than page granularity under `combined` — holds in
   all three editions.
3. **The packet boundary gain is not free on labels.** Every `combined` packet variant gives the
   right class to fewer of the sections it bounds correctly (0.817–0.898, against the default's
   0.936), and only `packet-images` beats the default on page class accuracy (0.870 against
   0.839).
4. **Packet granularity is cheaper per page**, as the token arithmetic said: `packet-images`
   costs 27% of the default's classification spend per page, `packet-text` 36% and
   `packet-both` 54%. `split-then-classify-packet` costs 74% of it, because it makes a
   splitting call and then one classification call per section; `split-then-classify-page`
   costs the same as the default. Classification is a small share of a document's total bill
   on the default model (the v0.6.7 study measured about 3%), so this is a saving on a small
   line.
5. **Page-level `split_then_classify` reports a confidence that barely separates right from
   wrong.** Its calibration separation is **0.015** (v0.6.14: 0.007), against 0.037–0.075 for
   every `combined` variant; the packet-level `split_then_classify` variant reads 0.036 here
   (v0.6.14: 0.013). A score that is nearly the same for right and wrong pages gives a review
   queue little to act on. Every figure here is small next to the 0.207 the v0.6.7 study
   measured for Haiku 4.5.

**Guidance, and its limits.** On this corpus packet granularity is the cheaper call and the
better boundary detector under `combined`, and page-level `split_then_classify` beat the default on all three
accuracy columns at the default's price, with the best label accuracy of the seven variants, though with a confidence that
barely separates right from wrong. **Keep the shipped `page-both` default for now**: the leader
changed between the two editions that scored all seven variants on the same packets, and a
change of default needs more than one run per packet on one model. Treat every number in this
table as **direction, not ranking**: 20 packets, one run each, one model. If section boundaries
and labels matter more to you than a usable classification confidence, `split-then-classify-page`
is the variant to trial on your own documents first. A second model, repeats, and a corpus with
longer packets are what would turn this into a recommendation to change the shipped default.

---

## 6. Product improvement backlog (surfaced by this study)

Items closed since earlier editions are struck through; the open ones are ordered by how much
data they can cost a customer. Each says whether this edition re-measured it.

1. **🚨 Simple mode still reports `COMPLETED` on a truncated list, and two shapes of it are
   reported by nothing (P0, re-measured).** #843 made the common case *visible*:
   `extraction_rows_below_ocr_estimate` is on both of the shipped default's truncated
   simple-mode runs on the 17-page document (§5.1), `extraction_incomplete` on the runs that
   return no rows at all, and `extraction_list_field_not_a_list` catches the prose-refusal
   shape. Neither makes it *terminal* by default — that is
   `extraction.row_shortfall_action: fail`, which §3 explains is opt-in for a reason. What is
   still **silent** is a list truncated below 30 rows: on this release two Claude Sonnet 5.5
   runs returned 10 rows of 400 with no completeness issue, one on Textract LAYOUT (no
   exact-width table to compare with) and, new on this release, one on Textract TABLES with
   structured outputs on (§5.1), because both row checks and the
   `extraction_row_count_unverified` report sit behind the same 30-row floor. And a truncation
   **above** 30 rows on a document without matching tables gets only the `info` issue: Sonnet 5
   `:1m`'s 43-of-800 LAYOUT run and Opus 5.5's 300-of-400 advanced LAYOUT run. A floor on the
   *expected* rows rather than the *returned* rows would close the first shape.
2. **🚨 Simple mode on the shipped default accepts a 66-page document and returns 10 to 43 of
   its 3,200 rows (P1, new).** On v0.6.16 the request was refused before extraction; on v0.7.1
   it is accepted and truncated on 2 of 2 runs, flagged `extraction_rows_below_ocr_estimate`
   and reported `COMPLETED` (§5.2). The control model now returns every row of the same
   document (§3). What changed to let the request through was not established. Routing a
   simple-mode section of that size to advanced mode would close it.
3. **In simple mode from 800 rows up the confidence pass leaves rows unscored (P1,
   re-measured over three draws).** §3 measures **1 row of 800, 5–7% at 1,200 rows, 19–79% at
   1,600 and 97% at 3,200** unscored, reported as `assessment_incomplete`; at 800 rows this is new
   on this release (v0.6.16: fully scored), and §2 shows it on 11 of 13 simple cells. An unscored
   row raises no confidence alert, so a review queue fed by confidence alerts sees none of them.
   Advanced mode has no such gap at any size measured, and its confidence pass costs $0.04–0.22
   where the simple-mode one costs $0.40–1.16 at those sizes; routing a simple-mode section of
   that size to advanced mode would close it.
4. **Blueprint mode does not finish an 800-row, 17-page single-list statement (P1, new).** All
   35 runs failed on a BDA service error after about 7,200 s, each holding a workflow for two
   hours before reporting `BlueprintJobTimedOut` (§2e). Other documents on the same projects
   completed. Whether the limit is the list length, the page count or the layout is not
   established by one document.
5. **Blueprint mode results cannot be scored on their scalar fields, and on OmniAI-OCR-Benchmark
   not at all (P2, new,
   [#3271](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/3271)).**
   BDA names fields with the blueprint's property names, so every scalar score reads 0.000 and
   every OmniAI class score reads 0.000 (§2e). Its confidence also sits below 0.9 on 99.8% of
   leaves, so the shipped 0.9 alert threshold flags every Blueprint mode document.
6. ~~**The `AssessmentStep` memory failure on large documents (#1678).**~~ **Not observed on
   this release either**: every run of the nine-arm extraction grid completed, including all
   126 simple-mode runs on the 17-page document. Three editions of zero is a measurement of
   absence, not a proof.
7. ~~**Packet-level classification with images fails 18–20-page packets on Nova 2 Lite
   (#1676).**~~ **Closed and measured on v0.6.16**; not re-measured on this release (§5.6).
8. ~~**Text-only page classification fails the whole document on a page with no OCR text
   (#1677).**~~ **Closed and measured on v0.6.16**; not re-measured on this release (§5.6).
9. **Packet-level boundary accuracy fell between the v0.6.13 and v0.6.14 measurements (P3,
   not re-measured).** On v0.6.16 every packet variant's boundary accuracy moved by less than
   one packet's worth from v0.6.14 (§5.6). Repeats would settle whether the v0.6.13 figures
   were the outlier.
10. **A section can fail in extraction on a content-filter refusal (P2, re-measured, did not
    recur).** No run of any v0.7.1 result set carries `extraction_failed`; on v0.6.16 one Opus
    5.5 grid run lost a section this way. The section is marked `extraction_failed` at `error`
    severity and the document reports `COMPLETED`, so it is not silent when it happens; whether
    such a refusal should fail the whole document is the product question.
11. **`sectionSplitting: disabled` on a packet loses the second document's rows, not just its
    boundary (P2, not re-measured).** On v0.6.16 the extraction of the merged section returned
    only the first statement's 20 rows of 40 on 8 of 10 runs, as on v0.6.14 (7 of 10), v0.6.13
    (8 of 10) and v0.6.8 (4 of 5) (§7). Every merged run carries
    `extraction_multi_instance_suspected`, so it is reported — but as a warning on a run that
    completes.
12. **GPT-6 Astra returns a full-looking result whose every row key is unusable on a 26-page
    document (P2, re-measured).** 10 of 10 simple-mode runs on `dense_250` across both endpoints,
    in four editions running: 0 of 250 rows match a truth key, while the run carries 757
    confidence leaves, coverage 1.000 and mean confidence 0.99. Its one processing issue,
    `extraction_row_count_unverified`, also appears on every complete Sonnet 5 run of the same
    document, so it does not distinguish the two (§5.2). What is clear is that the failure
    needs to be *detectable*.
13. **Claude Opus 5.6 and GPT-6 Astra get one column wrong with validation off (P3, new for
    Opus 5.6).** In `enforce-off` both score 0.5000 cell accuracy on two documents of seven and
    1.0000 everywhere else (§5.1). With the shipped validation default the values are right;
    the guide's advice is to keep it.
14. **The 25-page "wide" agentic shard is not worth setting on Sonnet 5 (P3, re-measured).** On
    v0.7.1 it costs about the same as the default shard and leaves 0.5% of rows unscored on 2 of
    2 runs (§5.2). On Astra the same setting is the cheaper Astra configuration on a cold cache,
    so the `max_pages_per_shard` guidance should be per model.
15. **The agent's turn count is not visible in the metering, so agentic cost is a range a
    customer cannot fully explain (P2, re-measured).** Advanced `separate` cells run at CV
    **14.1–15.7%** at the shipped default and **3.5–3.9%** at the control, against simple
    mode's 0.1% and 0.4% on the same document (§4). On the TABLES cell at the default most of it
    is the first run's prompt-cache write, which the token counts show; on LAYOUT, where the
    agent writes the rows out itself, the default's cell ranged **$0.746 → $1.096 across five
    identical runs** of one 400-row, one-section document. Bounding it, or surfacing it, would
    make an agentic budget explainable instead of empirical.
16. **Nova Lite cannot run the agentic path —
    [#895](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/895)
    (not re-measured).** The issue is closed; both Nova models ran only the simple-mode
    `simplegrid` matrix in this edition, so nothing here tests the agentic path on them.
17. **A class wrapped with `x-aws-idp-multi-instance` whose instances hold a long list could not
    finish confidence assessment —
    [#894](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/894)
    (closed; not re-measured).** The `multiinstance` suite did not run in this edition, so §7's
    figures for it are v0.6.8's and the fix has no benchmark measurement yet.
18. ~~**The TestRunner rejected any compressed configuration carrying a float (#892).**~~
    **Closed by #893** (`parse_float=Decimal`).
19. ~~**`sectionSplitting: llm_determined` over-split single documents (#726).**~~ **Closed by
    #817**: 133 of 133 single-section documents in §2 at one section, and 1 of 1 at every size in
    §3 on all three draws. The reprinted running-header shape is still split by the generic
    prompt (0/5 at both prompts on v0.6.16, §7); #750 was closed by a per-class `BOUNDARY:`
    description in the one configuration it was reported on, not by a prompt change.
20. ~~**Forced tool use serialised group attributes to JSON strings on Sonnet 5 (#783).**~~
    **Closed by #794**: valid rate 1.000 on every forced section in §2.
21. ~~**Integrated confidence + simple extraction returned partial lists.**~~ **Closed by #795**:
    1.000 on 7 of 7 documents and 4 of 4 repeats (§2.1).
22. ~~**The bedrock_llm backend appeared to lose rows (#1500).**~~ **Closed** as a scorer defect:
    with identifiers repaired that cell is at recall 0.9996, one row of 2,205 short (§2, finding
    4). Its real defect — wrong values, 0.9883 cell accuracy and 10 of 14 scalar fields — is
    unchanged.
23. **Reference-corpus cells in the standard release run.** This edition ran them (§2c) at the
    control model only. A sampled variant (5 documents per corpus) at the shipped default would
    restore the two-model comparison in every release audit at a fraction of the price.

---

## 7. Individual configuration options, A/B tested

Each pair below differs on exactly one config key, on the same deployed stack with identical
code, `repeats: 3` or more. Extraction model Sonnet 4.6 (the matrix's control) unless stated;
the point of each is the *delta*, not the absolute. Each subsection says in its first sentence
whether it was re-measured on v0.7.1 (2026-12-31) or carries an earlier edition's figures.

### `extraction.validation` and `extraction.coercion`

**Not re-measured on v0.7.1** — the `enforcement` and `enforcecost` suites did not run; the
bank-statement rows below are the v0.6.16 measurement and the `kv_form` rows are carried from
v0.6.8. The `enforce-*` cells of this release's §2 grid (one draw per document) agree with
them: `off`, `warn` and `escalate` at $0.5145, $0.5132 and $0.5143 per document, recall and cell
accuracy 1.000, valid rate 1.000 and 0 errors where validation is on.

| arm | corpus | n | recall | cell acc | typed acc | coercions | validation errors | valid rate | cost/doc |
|---|---|---|---|---|---|---|---|---|---|
| `enforce-off` | bank statements (`small_narrow`, `valuenoise_100`) | 6 | 1.000 | 1.000 | — | not recorded | n/a (off) | n/a | $0.1443 |
| `enforce-warn` *(default)* | same | 6 | 1.000 | 1.000 | — | not recorded | **0** | **1.000** | $0.1445 |
| `enforce-warn` | `valuenoise_100` (`enforcecost` suite) | 5 | 1.000 | 1.000 | — | not recorded | 0 | 1.000 | $0.1446 |
| `enforce-escalate` | same | 5 | 1.000 | 1.000 | — | not recorded | 0 | 1.000 | $0.1447 |
| `enforce-off` | `kv_form` (v0.6.8) | 3 | — | — | 1.000 | 0 | n/a | n/a | $0.030 |
| `enforce-warn` | `kv_form` (v0.6.8) | 3 | — | — | 1.000 | 0 | 0 | 1.000 | $0.028 |

**Guidance: leave `warn` on.** It costs nothing ($0.1445 against $0.1443) and, with one section
per document, produces **zero** spurious errors. `escalate` costs nothing either on this corpus
($0.1447 against $0.1446), because on a clean document validation never fails and nothing is
re-extracted; its price is paid only when validation fails, which RealKIE (§2c, v0.6.8) shows
real forms do. The coercion count is not recorded on the bank-statement rows, so this table
says nothing about how often coercion repairs a value on that corpus; the v0.6.8 `kv_form`
measurement recorded 0 at either setting. The models on which validation measurably matters
are GPT-6 Astra and Claude Opus 5.6, each of which gets one column wrong with validation off
(§5.1).

### `extraction.forced_tool.enabled`

**Not re-measured on v0.7.1** — the `forcing` suite did not run; the table is the v0.6.16
measurement (bank statements; the `kv_form` rows are not re-run). This release's §2 grid has
one draw per document of the pair at the control: `force-on` $0.5158 against `force-off`
$0.5177, both at recall and cell accuracy 1.000, forcing honoured on 7 of 7.

⚠️ **Claude Opus 5.5, Opus 5.6, Sonnet 5.5 and Sonnet 5.6 reject a forced `toolChoice`, so this
axis has no measurement for any of them.** Bedrock refuses `tool_choice` of type `tool` or `any`
for each. Their `force-on` cells still reach `COMPLETED` — they run with `toolChoice: auto` — so
the completion count is not a result on this axis; the harness records `forced_tool_attempted`
as unset and the refusal in `forced_tool_skips`.

Every other arm of this release's sweeps **honoured forcing at rate 1.00** on every attempt (7 per
grid, one per forced section). That is what makes the neutrality finding below a measurement
rather than an absence — without a confirmed honour rate, "no effect" and "never applied"
produce the same numbers.

| arm | corpus | n | honoured | recall | cell acc | valid rate | cost/doc |
|---|---|---|---|---|---|---|---|
| `force-off` *(default)* | bank statements (`longdesc_100`, `valuenoise_100`) | 6 | — | 1.000 | 1.000 | 1.000 | $0.1747 |
| `force-on` | same | 6 | **6/6** | 1.000 | 1.000 | **1.000** | $0.1774 |

**Guidance: accuracy-neutral and cost-neutral (+1.5% on v0.6.16), honoured on every call, and
schema-valid.** Enable it for the structural guarantee (a malformed-JSON parse failure becomes
impossible for declared fields) if your corpus produces parse failures; do not enable it for
accuracy. ⚠️ One caution, standing across editions and sharper on this one: on the 800-row,
17-page document in simple mode `force-on` is where several arms truncate — on v0.7.1 the
shipped default's `force-on` run returned **141 of 800** and Haiku 5.5's **0 of 800**, and
Haiku 5.5's `force-on` cell also returned 0 of 400 on `wide_400` (§5.1). At the **control**
model (§2) both arms return all 800 rows. Neither arm is safe at that size in simple mode.

### `classification.document_shape.sectionSplitting` and the boundary prompt

**Not re-measured on v0.7.1** — the `boundaryab` and `boundary` suites did not run, so the
table and results below are the v0.6.16 measurement (`boundaryab`, 60 runs, and `boundary`,
30 runs, which repeats three of its cells). This release's §2 grid agrees on the one shape it
covers: `split-llm` and `split-disabled` produced one section on each of the seven
single-statement documents. Boundary detection judged on `sections_correct` (1.0/0.0 per run;
the mean over 5 repeats is the pass rate). Classification model Nova 2 Lite (the shipped
default).

| cell | one 3-page statement (unpaginated) | same, paginated | reprinted running header | two statements in one file |
|---|---|---|---|---|
| `split-llm` *(current prompt, default)* | **1.00** (1,1,1,1,1) | 1.00 | **0.00** (3,3,3,3,3) | **1.00** (2,2,2,2,2) |
| `split-llm-v067prompt` *(control: the v0.6.7 prompt)* | **0.60** (2,1,1,1,2) | 1.00 | 0.00 (3,3,3,3,3) | 1.00 |
| `split-disabled` | 1.00 | 1.00 | 1.00 | **0.00** (1,1,1,1,1 — merged), **recall 0.60** |

The `boundary` suite's repeat of `split-llm` and `split-disabled` on three of these documents
agrees on every boundary: 5 of 5 correct for `split-llm` on each, and 5 of 5 merged for
`split-disabled` on the two-statement file.

Three results:

- **The current prompt keeps the unpaginated statement whole on every run, and the v0.6.7
  prompt does not.** Under the control prompt the statement was split in two on 2 of 5 runs,
  both carrying `extraction_validation_failed`; under the current prompt it is whole on 5 of 5.
  Across the three editions that ran this A/B the current prompt is 15 of 15 and the control 10
  of 15 (2/5, 5/5 and 3/5), on the same stack, same model and the prompt text the only
  difference. That is the shape #817 targeted and the reason §2 produces one section on almost
  every run.
- **The reprinted running header is still split into three, under both prompts.** A document
  whose every page re-prints the title-and-account block is split into three sections, 5 of 5.
  This is the remaining over-split shape of the generic prompt, and `sectionSplitting: disabled`
  is not the answer to it (next point).
- ⚠️ **`disabled` is wrong by construction on a packet, and it loses rows there, not only the
  boundary.** Two statements in one file become one section on 10 of 10 runs across the two
  suites — and on **8 of the 10** only the first statement's 20 rows of 40 come back (recall
  0.500; 4 of 5 in each suite). Every merged run carries `extraction_multi_instance_suspected`,
  and the eight short ones also `extraction_rows_below_ocr_estimate`, so the loss is reported
  as a warning on a run that completes. That was not new on v0.6.16: v0.6.14 measured 7 of
  10, v0.6.13 8 of 10 and the committed v0.6.8 `boundaryab` grid 4 of 5. `split-llm` splits the
  file correctly and returns all 40 on 10 of 10. On a single-class corpus of single documents
  `disabled` is harmless and buys nothing (§2b: $0.5081 against $0.5140 on this release).

**Guidance: keep `llm_determined` and the shipped prompt.** If your corpus has a reprinted running
header on every page, expect 3 sections per document from the generic prompt; a class-level
`BOUNDARY:` sentence in the class description is the measured fix for that shape (#750), and
advanced mode (which rejoins the section before validation) is the fallback. Do not turn
splitting off on a corpus that can contain more than one document per file.

**Two values this cell does not cover.** `sectionSplitting` has a third value, `page`, which
asserts one document per page; it is not in this matrix. Like `disabled` it is an assertion
rather than a preference, and it is the right answer only for a corpus of single-page documents.
Granularity is a separate axis from this cell and is measured in §5.6 on a labelled packet
corpus, where `packet` granularity under the `combined` strategy placed boundaries correctly
more often than `page`; see
also [Classification](../classification.md#page-versus-packet-granularity-opposite-failure-modes).

### `x-aws-idp-multi-instance` and `extraction.multi_instance_detection`

**The wrapper and the simple-mode detection rows are not re-measured** — the `multiinstance`
and `midetect` suites have not run since v0.6.8, so the table and the first three bullets below
are the v0.6.8 measurement. #894, the 🚨 row, has since been closed and has no benchmark
measurement of the fix yet. **Detection on sharded Advanced sections is re-measured on v0.7.1**
(`midetectadv`, the last bullet).

Same design as the v0.6.7 study: `twodocs_2x20` is two complete 20-row statements in one
forced section with globally unique `SEQ` tags; `small_narrow` is one 100-row statement.
`repeats: 3`, simple mode, Sonnet 4.6.

| cell | document | runs complete | rows extracted | recall | scalar acc | cost/doc |
|---|---|---|---|---|---|---|
| `mi-silent` (wrapper off, detection off) | two statements | 3/3 | 40, 40, 40 | 1.00 | 1.00 | $0.077 |
| `mi-detected` (detection on) | two statements | 3/3 | 40, 20, 20 | **0.67** | 1.00 | $0.066 |
| `mi-wrapped` (`x-aws-idp-multi-instance: true`) | two statements | 3/3 | 40, 40, 40 | **1.00** | **1.00** | $0.079 |
| `mi-silent` | one 100-row statement | 3/3 | 100 ×3 | 1.00 | 1.00 | $0.142 |
| `mi-detected` | one 100-row statement | 3/3 | 100 ×3 | 1.00 | 1.00 | $0.142 |
| **🚨 `mi-wrapped`** | one 100-row statement | **0/3** — Assessment timed out 3 × 900 s | 100 ×3 (extraction was complete) | — | — | $0.045 + retries |

- **`mi-silent`'s 40 rows are still the trap**, not the control: it merges two accounts'
  transactions into one statement's list, recall 1.00, semantically wrong, no warning. A
  completeness metric prefers the arm that is quietly wrong.
- **The wrapper recovers the records correctly on the packet** (40 rows as two statements,
  3 of 3) — **and fails the document outright on a single long statement**, which is
  [#894](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/894):
  the confidence pass sizes its batches over the *instance* list, so one "row" is a whole
  100-transaction statement, every Nova Lite call truncates, and the recovery ladder runs
  until the Lambda dies, three times. Extraction itself was complete every time.
- **Detection (`extraction.multi_instance_detection`) is cost-free and accuracy-neutral where
  there is nothing to detect**: on the 9-run `midetect` grid (three single-record documents,
  3 repeats) detection on and off are identical to the cent ($0.127) with recall and scalar
  accuracy 1.000 both ways. On the packet it still under-extracts 2 of 3 times when the class
  is not wrapped — detection *warns*, it does not *extract*.
- **On sharded Advanced sections (#772, re-measured on v0.7.1)** each shard is asked about its
  own pages and the section reports the largest answer as a lower bound. On the `midetectadv`
  suite (Claude Sonnet 4.6, 3 repeats, 18 runs) the warning fired on **3 of 3** runs of the
  two-statement `twodocs_2x600` and 3 of 3 of the three-statement `threedocs_3x400`, each
  saying the pages hold "at least 2" records where extraction returned 1, and on **none** of
  the 3 runs of the one-statement `scale_1200` or of the detection-off arm. Completeness,
  scalar and cell accuracy were 1.000 in every run of both arms, every transaction row
  extracted; the warning on the multi-statement documents is the configuration finding
  described above, not a loss. **Detection costs nothing measurable here**: per document,
  detection on cost $0.7315, $0.7898 and $0.8041 against detection off's $0.7571, $0.7820 and
  $0.7957, each pair inside its own three-run range, with extraction input tokens about 1–2%
  higher and output tokens about 3–6% higher when it is on. The development-build measurement
  of December 2026 on the ExtractBench Pro sample (every probed section answered 1, no
  warning, mean weighted score −0.2 points, inside the run-to-run spread) was not repeated.

**Guidance:** the v0.6.7 advice stands with one addition. Run detection once as a diagnostic;
where it fires and the records are genuinely absent, set `x-aws-idp-multi-instance: true`
and migrate baselines — **but on a class that carries a list of more than a few dozen rows,
measure it on your own documents first**: #894 is closed, and no benchmark has yet measured the
fix on this shape. On sharded Advanced sections detection is now reported, at no measurable
cost. Use `x-aws-idp-instance-array` when the records are already inside a declared array.

### `extraction.confidence.list_batch_size`

**Re-measured on v0.7.1** (`sizerab`, three arms, on the fixture the v0.6.8 measurement used,
`tiny_form` and `small_narrow`, 5 repeats per document per arm, Sonnet 4.6 extraction, Nova Lite
confidence). This release changes how a second long list is batched (#3169), and v0.6.13 changed
batch sizing from top-level column count to leaf by leaf, so this is the first measurement of
the knob since both.

| `list_batch_size` | n | recall | cell acc (`cells_compared`) | assessment $/doc | total $/doc | wall s/doc | mean conf |
|---|---|---|---|---|---|---|---|
| shipped default (ceiling 12) | 10 | 1.000 | 1.000 (1,050) | **$0.0029** | **$0.0859** | 31 | 0.996 |
| pinned 13 | 10 | 1.000 | 1.000 (1,050) | $0.0029 | $0.0859 | 32 | 0.996 |
| pinned 8 | 10 | 1.000 | 1.000 (1,050) | $0.0032 | $0.0862 | 31 | 0.996 |

(means over the two documents; on `small_narrow` the assessment phase costs $0.0053, $0.0053 and
$0.0059 per document, on `tiny_form` $0.0004 on every arm)

**Guidance: leave it alone.** The default and a pinned 13 are identical to the cent, and pinning
8 is marginally *more* expensive (more calls), the same ordering as v0.6.8's measurement. Every
run of every arm scored every row (coverage 1.000) with no truncated confidence call. These
fixtures are 5- and 100-row lists; the batching change of #3169 is about a *second* long list in
one section, which neither fixture has, so it is not measured here.

### Advanced extraction across the large documents — `extraction.agentic.single_agent_token_limit`

**New on v0.7.1** (`advscale`: the Advanced TABLES cell on the six documents where advanced mode
is the only complete option, 2 repeats each, 12 runs, Sonnet 4.6). 0.7.1 sends a section whose
OCR text fits under `single_agent_token_limit` (default 12,000 tokens) and `single_agent_page_limit`
(30 pages) to one agent instead of sharding it. This suite measures the Advanced cell at those
defaults; it has no arm with the limit off, so it says what the shipped default does at size, not
what the limit changes.

| document | rows / pages | recall | cell acc (`cells_compared` per run) | cost/doc (two runs) | wall |
|---|---|---:|---|---|---:|
| `med_narrow` | 400 / 9 | 1.000 ×2 | 1.000 (800) | $0.246, $0.333 | 143 s |
| `large_narrow` | 800 / 17 | 1.000 ×2 | 1.000 (1,600) | $0.473, $0.690 | 87 s |
| `dense_250` | 250 / 26, dense | 1.000 ×2 | 1.000 (500) | $1.908, $2.306 | 115 s |
| `scale_1200` | 1,200 / 25 | 1.000 ×2 | 1.000 (2,400) | $0.679, $0.921 | 111 s |
| `scale_1600` | 1,600 / 33 | 1.000 ×2 | 1.000 (3,200) | $0.901, $1.247 | 215 s |
| `scale_3200` | 3,200 / 66 | 1.000 ×2 | 1.000 (6,400) | $1.978, $2.102 | 312 s |

**Advanced mode holds the ceiling on every large document at the shipped defaults**: 12 of 12
runs at recall 1.000 and cell accuracy 1.000, every row confidence-scored, one section each.
`dense_250` is the dearest per row by far — about $2.11 for 250 rows, against $2.04 for 3,200 on
`scale_3200` — with about 36,400 extraction output tokens per run against 4,700 for the 3,200-row
document. Its 8-column tables do not match the schema's width, so the likely reading is that the
table tool parses nothing and the agent writes the rows out; the run does not record its tool
calls, so that is an inference. The other five documents reproduce §3's advanced column within each pair's spread.

### `extraction.agentic.restate_schema_in_system_prompt`

From the §2 grid (advanced, Sonnet 4.6 control, 7 documents, one draw each, re-measured on
v0.7.1): `restate-on` $0.3071, `restate-off` $0.3591, recall and cell accuracy 1.000 both. The
+17% comes from two documents: on `med_narrow` and `wide_400` the `restate-off` run emitted about
15,500–16,000 extraction output tokens against about 490–950 for `restate-on`, the size of the
agent writing the rows out itself rather than the table tool parsing them; on the other five
documents the off arm was within $0.04 of the on arm or cheaper. The run does not record which
tool calls the agent made, so that reading of the output-token gap is an inference. On v0.6.16
the same pair showed the same +18% from two different documents (`wide_400` and
`manylists_400`), which is what a bimodal behaviour measured one draw per document looks like.

A dedicated 50-run A/B on Sonnet 4.6 at v0.6.10 measured what the difference is. Details and the
full tables are in [studies/schema-restatement-tokens.md](studies/schema-restatement-tokens.md);
the decision-relevant numbers, measured 2026-09-20 on v0.6.10 with 25 runs per arm across three
synthetic documents (not re-measured since, and measured before the v0.6.16 table-tool change):

| | Result | Significance |
|---|---|---|
| Quality | `completeness_recall`, `cell_accuracy` and `scalar_accuracy` **1.000 in all 50 runs**, both arms, zero failures, identical `cells_compared` | both arms at the ceiling; a degradation affecting fewer than ~1 run in 10 is not excluded |
| Input-side tokens | **−5.2%** on `manylists_400` (175,912 → 166,731) and **−6.7%** on `longdesc_100` | *p* = 1.3 × 10⁻⁸ and *p* = 0.008 (distributions completely separated) |
| Input-side tokens, third document | **+9.5%** on `valuenoise_100` — the opposite direction | *p* = 0.22, **not significant**; within-arm spread on that document is 20%, so the arm effect is swamped |
| Extraction **output** tokens | **+17.4%** on `manylists_400` (13,501 → 15,849), **+14.1%** on `valuenoise_100` | *p* = 1.2 × 10⁻⁵ and *p* = 0.016 |
| Extraction cost | **+7.5%** on `manylists_400`; +8.2% and +2.6% on the others | **not significant** on any document (*p* ≥ 0.13) |
| Total cost | **+5.3%**, +6.6%, +1.8% | **not significant** |

**Turn it off for shard headroom, not for dollars.** The input saving the dedicated A/B measured
is genuine but cheap: it is almost entirely **cache reads**, so 9,181 fewer input-side tokens is
worth about **$0.007** — while 2,347 more output tokens cost about **$0.039**. Those two figures
reconcile its measured extraction-cost difference (+$0.0319/doc) to the cent. ⚠️ **The release
grids do not settle the sign on their own.** At one draw per document they put `restate-off`
*above* `restate-on` on this release ($0.3591 against $0.3071, +17%), on v0.6.16 (+18%) and on
v0.6.14 (+3.4%), and *below* it on v0.6.13 and v0.6.12. The two most recent are the largest and in
the direction the dedicated A/B's output-token finding predicts, but each rests on two documents
at one draw each, and since the table-tool change an agent that writes rows out costs far more
relative to one that does not, which magnifies a single bimodal draw. Since #775 the reclaimed
tokens are real shard budget, so headroom is the reason to use this knob; whether it moves a
shard count still depends on the document sitting near a boundary.

⚠️ **The output-token increase is the part to watch, and it is bimodal rather than
uniform.** On `manylists_400` every `restate-on` run emitted 13,406–13,590 output
tokens, while five of fifteen `restate-off` runs emitted 20,201–20,368 — a mode the
`on` arm never entered (Fisher *p* = 0.042). The remaining ten sat only 100–250 tokens
above the `on` arm. So the risk of turning it off is not a slightly chattier agent
every time; it is a roughly one-in-three chance of a run that emits half again as much.
Measured on one model and one document shape.

### `classification.combined.llm.model` — see §5.3

Re-measured on the full grid: Nova 2 Lite, Haiku 5.5 and Sonnet 5 are compared in §5.3, and the
default stays. The running-header shape is the one boundary case still open in the generic
prompt, and it is not model-dependent.

### `extraction.confidence.model` — see §5.4

Nova Lite (default), Nova 2 Lite and Sonnet 5 as the confidence model, on the same grid and on
the one cell with wrong values to be found. Short version: the default is right unless your
review queue depends on the score catching wrong values, in which case only Sonnet 5 lowered its
score on them — at several times the assessment cost.

---

## 8. Measured elsewhere: latency, Blueprint mode on real documents, and discovery

Three configurations this paper does not measure, or measures only on synthetic statements,
are measured on [Benchmarks by Problem Set](../benchmark-guidance/index.md), re-measured on the
published v0.7.1 build in December 2026, with each figure beside its results file:

- **Latency percentiles and throughput** for the baseline setup:
  [Latency and throughput](../benchmark-guidance/token-use.md#latency-and-throughput)
  (TU-06).
- **Blueprint mode** on Bedrock Data Automation and on Textract Insights against Pipeline
  mode on real documents: [Blueprint mode](../benchmark-guidance/extraction.md#blueprint-mode)
  (EX-16). §2e of this page is the synthetic-statement measurement.
- **Discovery output quality**, what multi-document discovery proposes against a known
  class set: [Discovery output quality](index.md#discovery-output-quality).

## Appendix A — Data & reproduction

Every number re-measured in this edition is in the working tree under
**`benchmarks/results/v0.7.1/`** — 31 pipeline result sets for this refresh, named `<suite>` or
`<suite>__<axis>-model-<value>` (or `__conf-batch-<value>`), where the suffix is the `--set`
override the suite ran with, spelled the way `make_configs.py`'s `override_slug` spells it
(hyphens for underscores, so `sonnet5_1m` becomes `sonnet5-1m`); beside them are `corefast/`
(the release A/B) and `extractbenchpro/` (§2d, the development build). Sections marked *not
re-measured* cite the v0.6.16 directory instead, under `benchmarks/results/v0.6.16/` with the
same names. Each pipeline set holds `summary.json` (per-run rows plus a `meta` block recording
the stack, commit and `pricing.yaml` hash), `summary.csv` and `cell_stats.csv`.

| Section | Directory | Suite / overrides |
|---|---|---|
| §2, §2b | `v0.7.1/core/` — synthetic slice | `core` at the control model, 147 synthetic runs with exact ground truth, 133 of them the 19 Pipeline-mode cells. The feature-option arms of §2b are cells of this same grid (`enforce-*`, `force-*`, `so-*`, `restate-*`, `split-*`) |
| §2c | `v0.7.1/core/` — reference slice | the same run's two reference corpora, 838 documents scored (760 Pipeline-mode). **ONE arm only:** the control model. The v0.6.8 pair is in git history |
| §2d | `v0.7.1/extractbenchpro/` and `guidance/EX-17.json` | measured on the 0.7.1 development build at `94f32a9`, not re-run for this edition; see the notes below |
| §2e | the `core-bda-simple-sep` and `core-bda-adv-sep` rows of `v0.7.1/core/`, every `v0.7.1/coresynth__*/`, the three `v0.7.1/simplegrid*/` and the two `v0.7.1/cost*/` sets | pooled; 255 synthetic runs and 78 reference-corpus documents, every one `processing_path: bda` |
| §2.1, §6 | `v0.7.1/intconf/`, `v0.7.1/advverify__extraction-model-sonnet5/` | 8 runs each (4 repeats per cell); neither standing hazard observed, 8/8 |
| §3 | `v0.7.1/scaling/` | 42 runs, 25 → 3,200 rows, **3 repeats**, at the control model |
| §4 | `v0.7.1/cost/`, `v0.7.1/cost__extraction-model-sonnet5/` | 5 repeats × 5 cells at the control and at the shipped default |
| §5.1 — the nine-arm grid | `v0.7.1/coresynth__extraction-model-sonnet5/`, `…-sonnet5-1m/`, `…-sonnet55/`, `…-sonnet56/`, `…-haiku55/`, `…-opus5/`, `…-opus55/`, `…-opus56/`, `…-astra/` | `coresynth --set extraction_model=<m>`, 147 runs each, 133 of them Pipeline mode |
| §5.1 — the two Nova arms | `v0.7.1/simplegrid/`, `…/simplegrid__extraction-model-nova-lite/`, `…/simplegrid__extraction-model-nova-pro/` | 63 runs each, 56 of them Pipeline mode; `simplegrid/` is their Sonnet 4.6 control |
| §5.2 | `v0.7.1/astravalue/`, `v0.7.1/astracap/`; `v0.6.16/opus55value/` | 100 + 12 runs (`astracap` at its committed 2 repeats); `opus55value` not re-run |
| §5.3 | `v0.7.1/coresynth__classification-model-nova-2-lite/`, `…-haiku55/`, `…-sonnet5/` | `coresynth --set classification_model=<m>`, default included as an explicit arm |
| §5.4 | `v0.7.1/coresynth__confidence-model-nova-lite/`, `…-nova-2-lite/`, `…-sonnet5/` | `coresynth --set confidence_model=<m>`, default included as an explicit arm; the calibration table is `aggregate.py --calibration` over the three, with the `core-bda-*` rows removed |
| §5.6 | `v0.6.16/clsvariants/` | not re-run on v0.7.1 |
| §7 | `v0.7.1/sizerab/`, `…/sizerab__conf-batch-b8/`, `…/sizerab__conf-batch-b13/`, `v0.7.1/midetectadv/`, `v0.7.1/advscale/`, and the `restate-*` cells of `v0.7.1/core/`; `v0.6.16/enforcement/`, `…/enforcecost/`, `…/forcing/`, `…/boundaryab/`, `…/boundary/` | the v0.7.1 sets are this edition's knob measurements; the v0.6.16 sets back the subsections marked not re-measured. `multiinstance` has no set since v0.6.8 (git history) |
| release A/B | `v0.7.1/corefast/`, and `v0.7.0-rvprev/corefast/` | the two sides of [releases/v0.7.1.md](releases/v0.7.1.md); no section of this page cites them |

- §2d's data is in `benchmarks/results/v0.7.1/extractbenchpro/` (`summary.json` per run and per
  document, `stats.json` with the paired differences, `meta.json` with the stack, commit, arms,
  scorers and `pricing.yaml` hash) and in `benchmarks/results/guidance/EX-17.json` (the Test
  Studio run IDs, the stack's weighted accuracy, tokens and billed usage, and the pinned
  Finding). Value F1 was computed with the ExtractBench evaluator from each document's
  extraction, outside the stack. The EX-17 benchmark is re-measured on the published build by
  Benchmarks by Problem Set, which may update that file; the figures in §2d are the
  development-build ones.
- The restatement axis of §7 has a second, dedicated source: it was re-measured on its own grid
  at v0.6.10 (`benchmarks/results/v0.6.10/restate710*/`, Sonnet 4.6, 25 runs per arm) and written
  up in [studies/schema-restatement-tokens.md](studies/schema-restatement-tokens.md).
- Earlier releases' slices are pruned per
  [`RETENTION.md`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/benchmarks/results/RETENTION.md);
  restore the v0.6.8 set the carried-over blocks cite with
  `git checkout <pre-v0.6.9-audit sha> -- benchmarks/results/v0.6.8/`.
- Corpus manifest + generators: `benchmarks/corpus/` (regenerable; PDFs/configs gitignored).
  Matrices + methodology: `benchmarks/matrices/`.
- **Scale of this edition:** **3,659 scored rows across 31 pipeline result sets** — 2,821
  synthetic runs and 838 reference-corpus documents, $1,793.18 by the rows' own cost. **37 rows
  did not complete (1.01%)**: 35 are the Blueprint mode runs on `large_narrow` (§2e, a BDA service
  error) and 2 the expected simple-mode refusal of the 66-page document on Astra (§5.2). Every
  failed row also carries `cost_unread`, so it is left out of the cost means rather than counted
  as $0; `cost_unpriced` and `sections_unread` are 0 in every set. Planned and scored rows match
  in every set except `core`, which scored 985 of 987: two OmniAI-OCR-Benchmark documents in the
  Blueprint mode cells. The v0.6.16 edition had 9 of 3,368 incomplete (0.27%), all the then
  simple-mode refusal of the 66-page document.
- One stack: `IDPUpg070071`, created from the published 0.7.0 template and upgraded in place to
  the published `idp-main_0.7.1.yaml`; every pipeline set's `meta` records the same commit
  (`7d75d18923`), `stack_version` `0.7.1` and the same `pricing.yaml` hash. The pipeline suites'
  runs launched between 2026-12-31 02:41 UTC and 13:17 UTC, up to eleven suites at a time on the
  stack (`--max-inflight 4` each), so wall-clock figures carry load from the other lanes; cost
  and accuracy do not. Every suite ran with `--native-upload --validate-against-release v0.7.0`,
  `--class bank_statement` and an explicit `--repeats` where it departs from the suite's default.

```bash
source .venv/bin/activate && export PYTHONPATH=$PWD/lib/idp_common_pkg
python3 benchmarks/harness/gen_corpus.py
M=benchmarks/harness/make_configs.py
R="python3 benchmarks/harness/run_matrix.py --stack <S> --native-upload --validate-against-release v0.7.0 --max-inflight 4 --timeout-min 180"

# §2 grid, §2b feature arms, §2c real corpora, §2e Blueprint mode — at the CONTROL model,
# one suite: the three classes are the synthetic corpus and the two reference test sets
for c in bank_statement realkie ocr_bench; do python3 $M --suite core --class $c; done; $R --suite core --repeats 1
# §3 scaling, §4 cost, §2.1 + §6 hazards
python3 $M --suite cost --class bank_statement; $R --suite cost --repeats 5
python3 $M --suite scaling --class bank_statement; $R --suite scaling --repeats 3
python3 $M --suite intconf --class bank_statement; $R --suite intconf
python3 $M --suite cost --class bank_statement --set extraction_model=sonnet5; $R --suite cost --set extraction_model=sonnet5 --repeats 5
python3 $M --suite advverify --class bank_statement --set extraction_model=sonnet5; $R --suite advverify --set extraction_model=sonnet5
# §5.1 extraction sweep — nine arms on coresynth, two Nova arms plus their control on simplegrid
for m in sonnet5 sonnet5_1m sonnet55 sonnet56 haiku55 opus5 opus55 opus56 astra; do python3 $M --suite coresynth --class bank_statement --set extraction_model=$m; $R --suite coresynth --set extraction_model=$m --repeats 1; done
python3 $M --suite simplegrid --class bank_statement; $R --suite simplegrid --repeats 1
for m in nova_lite nova_pro; do python3 $M --suite simplegrid --class bank_statement --set extraction_model=$m; $R --suite simplegrid --set extraction_model=$m --repeats 1; done
# §5.3 classification sweep, §5.4 confidence sweep — default is an explicit arm in both
for m in nova_2_lite haiku55 sonnet5; do python3 $M --suite coresynth --class bank_statement --set classification_model=$m; $R --suite coresynth --set classification_model=$m --repeats 1; done
for m in nova_lite nova_2_lite sonnet5; do python3 $M --suite coresynth --class bank_statement --set confidence_model=$m; $R --suite coresynth --set confidence_model=$m --repeats 1; done
# §5.2 premium studies
python3 $M --suite astravalue --class bank_statement; $R --suite astravalue --repeats 5
python3 $M --suite astracap --class bank_statement; $R --suite astracap
# §7 knob suites
python3 $M --suite sizerab --class bank_statement; $R --suite sizerab
for b in b8 b13; do python3 $M --suite sizerab --class bank_statement --set conf_batch=$b; $R --suite sizerab --set conf_batch=$b; done
for s in midetectadv advscale; do python3 $M --suite $s --class bank_statement; $R --suite $s; done
# score: python3 benchmarks/harness/aggregate.py --run benchmarks/results/run-<stamp> --out benchmarks/results/v0.7.1/<suite>[__<slug>]
# §5.4 calibration (no AWS): copy the three confidence summaries without their core-bda-* rows, then
#   python3 benchmarks/harness/aggregate.py --calibration <the three copies> --calibration-group confidence_model,assessment
```
