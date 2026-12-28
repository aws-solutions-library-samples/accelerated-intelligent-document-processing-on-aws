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

**Release:** v0.6.16 edition · **Region:** us-west-2 · **Stack:** `IDPUpg0615to0616`, created
from the published `idp-main_0.6.15.yaml` and upgraded in place to the published
`idp-main_0.6.16.yaml` (the v0.6.16 record in [release-validation](../release-validation/)
carries its provenance); every pipeline result set records the `v0.6.16` tag's commit ·
**Models:** extraction Claude Sonnet 4.6 — **the cross-version control, not the shipped
default** — in §2–§4 and §7; the extraction, classification and confidence models are
*varied* in §5 · classification Nova 2 Lite (the shipped default) · confidence Nova Lite
(the shipped default) · summarization disabled (unscored)
**Pricing:** `config_library/pricing.yaml` sha256 `7a617cea2aa5…`, which carries Claude
Sonnet 5's published rates. The few v0.6.14 figures this page quotes for comparison were
measured with sha256 `44a79aa06c15…`, whose Sonnet 5 rows were 1.5× the published price on
every token type; each of those is re-priced by dividing the run's Sonnet 5 spend (its
`cost_by_key` entry for `bedrock/us.anthropic.claude-sonnet-5`) by 1.5, which is exact for
any token mix. Figures carried over from the v0.6.8 edition are as priced then.
**Measured:** 2026-11-25 22:55 UTC to 2026-11-26 07:00 UTC — **3,368 scored rows across 31
pipeline result sets** (2,608 synthetic runs and 760 reference-corpus documents, $1,571.67 by
the rows' own cost), on one stack at one build, up to six suites at a time — plus the
classification-variant benchmark (140 document runs on a 20-packet labelled corpus) on
2026-11-28.

⚠️ **Two models' cost figures are lower bounds.** `pricing.yaml` holds one flat rate per
model, and that is wrong for two of the swept models:

- **Claude Haiku 5.5** is billed 5× on every token type above 100,000 input tokens, and
  that threshold is crossed in practice here. Its figures are **lower bounds**.
- **GPT-6 Astra** moves to a long-context band above 272,000 input tokens. Its figures are
  **lower bounds**.

Where this page compares Haiku 5.5 or Astra on cost it states two dollar figures from
the same grid and a **one-sided bound** over them ("at least X% less") in the direction the
bias allows, which is what a bound supports and a ratio is not. Every other arm has a single
flat rate and its cost figure is a true measurement. Claude Sonnet 5 and **Claude Sonnet
5.5** are priced identically on input and output ($2.20/$11.00 per MTok, `us.`/`eu.`) and
Sonnet 5.5 is half the price on cache reads, so the two compare directly. See each model's
row in [Benchmarking](index.md#which-models-are-actually-measured).

⚠️ **Advanced-mode costs on this release are not comparable with earlier editions'.** The
agentic table tool now parses the section's own OCR text instead of a copy the agent writes
out (see the v0.6.16 `CHANGELOG.md`), and on the table-heavy synthetic documents the agent's
extraction output fell from about 15,600 to about 960 tokens per 400-row run at the shipped
default (§4). Advanced-mode cells cost roughly half what they did on v0.6.14 with identical
configurations, simple-mode cells did not move, and several orderings between the two modes
inverted. The table tool's change is the documented cause and the token counts are
consistent with it; the run itself does not record which tool calls the agent made. Cost
reporting also meters more usage than it did (the v0.6.16 `CHANGELOG.md` lists it), so a
cross-release dollar difference mixes the two effects. The
[v0.6.16 release entry](releases/v0.6.16.md#other-tier-f-results) compares every result set
with its v0.6.14 counterpart.

### Scope of this edition

Every number in the sections below is measured on v0.6.16, explicitly marked as carried
over from an earlier edition, or marked where it appears (§2d, §5.5 and §8 among them)
as measured on a later development build.

| Section | On v0.6.16? | Data |
|---|---|---|
| §2 configuration matrix (19 cells × 7 synthetic docs) | ✅ re-measured | `core` synthetic slice (133 runs, 0 failures, exact ground truth), at the **control** model — that suite carries no model override, so §2 is a cross-*configuration* result and the shipped default's own grid is §5.1's |
| §2c real-corpus accuracy | ✅ **re-measured, ONE arm** | `core` reference slice — **760 scored rows over 760 documents** across both corpora, at the **control** model. ⚠️ The *two-model* comparison the v0.6.8 edition published is **not** refreshed: only the control arm ran, so a Sonnet-5 side would be a cross-release figure. Treat §2c as a cross-configuration result on this release, not a model comparison |
| §2d ExtractBench Pro, Simple and Advanced at the shipped defaults | ✅ **measured on a later build**, 0.7.1 development build at commit `94f32a9` | 26-document stratified sample, Claude Sonnet 5.5, confidence on, three arms × two runs (156 documents, 0 failures); `benchmarks/results/v0.7.1/extractbenchpro/` and `benchmarks/results/guidance/EX-17.json` |
| §2.1 integrated + simple hazard | ✅ **re-measured, one model per mode** | `intconf` (6 runs, **control** model) — **closed**, 6/6 complete — and `advverify__extraction-model-sonnet5` (6 runs, shipped default) for the advanced-mode counterpart. ⚠️ No Sonnet 5 `intconf` arm ran, so the simple-mode half is a **one-model** result |
| §3 scaling | ✅ **re-measured, 3 repeats, control only** | `scaling` (42 runs, 25 → 3,200 rows, three draws per mode per size), at the **control** model. Sonnet 5 at the 3,200-row point is §5.2's `astracap` |
| §4 cost level and variance | ✅ re-measured | `cost` (control) and `cost__extraction-model-sonnet5`, n=5 each, 25 runs each, all 50 complete at recall 1.000 |
| §5.1 extraction-model sweep | ✅ **all 9 models** | `coresynth__extraction-model-*` for `sonnet5`, `sonnet5-1m`, `opus5`, `opus55`, `astra`, `haiku55`, `sonnet55` (133 runs each); `simplegrid__extraction-model-*` for `nova-lite` and `nova-pro` (63 each — neither finishes the agentic path, #895), with `simplegrid` as their comparable control |
| §5.2 premium head-to-head | ✅ **all three pairs** | `opus55value` (40 runs), `astravalue` (100), `astracap` (18 — **3 repeats** per cell) |
| §5.3 classification model | ✅ **all 3** | `nova_2_lite` (default), `sonnet5`, `haiku55`, 133 runs each |
| §5.4 confidence model | ✅ **all 3** | `nova_lite` (default), `nova_2_lite`, `sonnet5`, 133 runs each |
| §5.6 classification granularity, modality and strategy | ✅ re-measured — third measurement | `clsvariants`: 7 variants × 20 DocSplit packets, Nova 2 Lite, `topk` class confidence. **n = 20 documents**, all 20 scored by every variant |
| §6 standing hazards | ✅ re-measured | `intconf`, `advverify__extraction-model-sonnet5` — **both closed**, 6/6 each |
| §7 knob A/Bs | ⚠️ **5 of the set** | `enforcement`, `enforcecost`, `forcing`, `boundaryab` and `boundary`, plus the restatement arms inside `core`, were re-measured — on bank statements only, so the `kv_form` rows are **not** refreshed. **`splitcost`, `advsplitcost`, `multiinstance` and `sizerab` did not run**: the `multiinstance` and `sizerab` subsections carry figures from earlier editions and say so in place, and `splitcost` and `advsplitcost` have no subsection on this page |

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
> for every section is in the working tree under `benchmarks/results/v0.6.16/` — see
> Appendix A for the exact directory per section. The one exception is the
> `restate_schema_in_system_prompt` axis in §7, which was also re-measured on its own grid
> at v0.6.10 (`benchmarks/results/v0.6.10/restate710*/`, Sonnet 4.6, 25 runs per arm) and is
> written up in [studies/schema-restatement-tokens.md](studies/schema-restatement-tokens.md);
> its rows carry that date. Per
> [`benchmarks/results/RETENTION.md`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/benchmarks/results/RETENTION.md)
> only one complete set is retained per release; the v0.6.14 set this page compares against
> is beside it under `benchmarks/results/v0.6.14/`, and the v0.6.8 slices the carried-over
> blocks cite are in git history (`git checkout <sha> -- benchmarks/results/v0.6.8/`).
>
> **How the measurement differs from the v0.6.14 edition.** The scorer did not change. Every
> suite ran with an explicit `--repeats`, which raised two of them above their committed
> defaults — `scaling` and `astracap` to 3 (v0.6.14: 1 and 2) — and lowered `intconf` and
> `advverify` below theirs, to 3 (v0.6.14: 4); the sections that use them say so in place. Every suite was
> validated against v0.6.15, the release the stack was created from.

## Abstract

We benchmark the GenAI IDP accelerator across a controlled matrix of **configuration
options** (OCR backend, extraction mode, assessment mode, the feature-option arms, the
extraction, classification and confidence **models**, and the
classification **granularity, modality and strategy**) and **document types and sizes**
(synthetic documents with exact ground truth, plus three real labelled corpora). We quantify
seven dimensions per configuration: success/failure, list completeness, per-row field
accuracy, confidence calibration, latency, token use, and cost.

Headline results at v0.6.16:

1. **Advanced (agentic) extraction is now the cheaper mode on table-heavy documents.** On the
   19-cell × 7-document grid at the control model, Textract TABLES with advanced extraction
   costs **$0.3020 per document against simple mode's $0.5592**, and the BDA-labelled cell,
   which ran the same pipeline (see [§1](#configuration-axes-measured)), **$0.3022 against
   $0.5561**, both at recall 1.000 and cell accuracy 1.000 over 4,410 `cells_compared`, and
   the advanced cells are also the faster ones. At the shipped default on one 400-row
   document the TABLES and BDA-labelled advanced cells cost **$0.252 and $0.246 against simple's
   $0.536**, means of five repeats each. The exceptions are Textract LAYOUT, which produces no Markdown tables for the
   tool to parse and where advanced mode is still **1.9×** simple's cost, and
   `integrated` confidence on the agentic path (§2, §3, §4).
2. **Claude Opus 5.5 is the cheapest arm at ceiling cell accuracy on an essentially full
   denominator.** It completed 133 of 133 runs at **cell accuracy 1.0000 over 83,718
   `cells_compared`** and recall 0.9973 for **$87.51**, against Claude Opus 5's 1.0000 / 1.0000
   over the full 83,790 for $107.68 — **19% less**, a ratio both flat rates support. (Claude
   Sonnet 5.5 is also at cell accuracy 1.0000, but only over the 72,930 cells of the rows it
   returned, finding 4.) Opus 5.5's one short run is a Bedrock-LLM OCR run on the 100-row
   `longdesc_100` that split into two sections, one of which had its extraction reply withheld
   by Bedrock's content filter, leaving 64 of 100 rows. GPT-6 Astra's $141.45 is a lower bound,
   so Opus 5.5 is **at least 38% less** than Astra (§5.1, §5.5).
3. **The shipped default still truncates the 17-page document in simple mode, and still reports
   success.** Sonnet 5's grid recall is **0.9531 over 73,820 cells**, and all of the shortfall
   is one document: on the 800-row `large_narrow` in simple mode it returned all 800 rows on
   **6 of 13 runs** and 43 to 201 rows on the other 7, each `COMPLETED` and each flagged
   `extraction_rows_below_ocr_estimate`. In advanced mode every one of the seven `coresynth`
   arms returned 800 of 800 on 6 of 6. The rule from the last four editions holds: **use
   advanced mode above ~400 rows** (§5.5, §3).
4. **🚨 Claude Sonnet 5.5 still loses most of a 400-row list**
   ([#1494](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1494)).
   14 of its 133 grid runs return between 2 and 20 rows of 400, every one in simple mode, on
   `med_narrow` (9) and `manylists_400` (5). Per-document recall is **0.5395 on `med_narrow`
   and 0.7463 on `manylists_400`**, against 1.0000 on every other document. 13 of the 14 carry
   a completeness issue; the one that does not is a 10-row Textract LAYOUT run, where there is
   no OCR table to check a row count against (§5.1).
5. **Simple mode still leaves part of a very large list without confidence.** In the scaling
   study, three runs per size, simple mode returns every row at 1,200 and 1,600 rows at cell
   accuracy 1.000, with **88–92% and 23–78% of rows confidence-scored**; the 3,200-row
   document is refused before extraction, as on every earlier release. Advanced mode holds
   recall 1.000 **and** full confidence coverage at every size from 25 to 3,200 rows, on 21 of
   21 runs (§3).
6. **On a real labelled corpus simple mode is as accurate as advanced at less than half the
   cost.** On RealKIE-FCC-Verified (20 documents, all 19 cells, scored by the product's own
   evaluation) the matched pair scores **0.787 simple against 0.771 advanced** weighted
   accuracy, at **$0.1445 against $0.3233** per document — the agentic cost reduction of
   finding 1 does not appear on these forms. Four cells running the identical simple
   configuration span **0.775–0.787**, so the accuracy gap is about one draw's noise and the
   cost gap is the finding. `sectionSplitting: disabled` is the best cell for the fourth
   edition running, at 0.814 (§2c).
7. **Neither premium knob on the other two model axes earns its price.** Upgrading the
   **classification** model buys nothing measurable: every arm produces downstream recall
   1.0000 over the same 83,790 cells and gets 131–133 of 133 boundaries right, and the grid
   bill rises from **$78.05 to $95.33** under Sonnet 5. Sonnet 5 as the **confidence** model is
   **a far more conservative scorer, not a more accurate one**: about **631 of 119,969**
   confidence leaves below 0.9 against the default's **6 of 119,951**, for **$147.51 against
   $77.08**, with cell accuracy 0.9997–0.9998 over 83,790 cells in all three arms (§5.3, §5.4).
8. **On the classification-variant corpus, page-level `split_then_classify` beat the shipped
   default on every accuracy column on this run.** Over 20 DocSplit packets it scored page class
   accuracy **0.869**, boundary accuracy **0.711** and label accuracy **0.979**, against the
   default's 0.839, 0.501 and 0.936, at the same classification cost per page; it had the best
   label accuracy of the seven variants, was level with `packet-images` on class accuracy
   (0.869 against 0.870) and second to `packet-both` on boundaries (0.711 against 0.736) — but its confidence
   barely separates right from wrong (0.015). Packet-level variants place boundaries at
   **0.557–0.736** at 27–74% of the default's cost per page. One run per packet, so read this
   as direction rather than ranking (§5.6).
9. **Both standing list-loss hazards stay closed.** `integrated` confidence with simple
   extraction is recall 1.000 and cell accuracy 1.000 on **3 of 3 repeats**, at the same cost
   to the cent as `separate`, and the advanced-mode tool-decline list loss is **0 of 6** at the
   shipped default (§2.1). **131 of the 133 §2 grid runs produced exactly one section**; the
   other two split a 400-row document in two and returned every row (§2).
10. **Bedrock-LLM OCR is still the one backend that gets values wrong.** It returns every row —
    recall 1.000 over 4,410 cells — at **cell accuracy 0.9956**, the only cell of the nineteen
    below 1.000, with **10 of 14 scalar fields right** where every other cell gets 13 or 14
    (§2, finding 4). Do not use it where identifiers or amounts matter.
11. **The cheap end completes everything and returns half the rows.** Neither Nova model can
    finish the agentic path
    ([#895](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/895)),
    so both ran the smaller `simplegrid` matrix, where they completed **63 of 63 runs** at mean
    recall **0.4959** (Nova Pro) and **0.5089** (Nova Lite). Nova Pro's 0.9508 cell accuracy is
    over **7,286 cells** against the same matrix's Sonnet 4.6 control at **39,690** (§5.1).
12. **On documents whose values need rules, charts or custom terms, Simple extraction beats
    Advanced at the shipped defaults** (measured on a later development build, §2d). On the
    26-document ExtractBench Pro sample with Claude Sonnet 5.5 and confidence on, Simple
    scored mean value F1 **55.2 and 51.5** in two runs against Advanced's **36.5 and 36.4**,
    16.9 ± 14.3 points ahead on the paired difference, at about the same cost per document
    ($1.06 to $1.12 against $0.92 to $1.04), with no document failed. Advanced's clear
    wins were the three documents Simple flagged `extraction_incomplete`; it was also
    ahead, by 3 to 11 points, on three others. The opt-in correction pass added
    3.0 ± 3.1 points for 28% more cost.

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
  and `OmniAI-OCR-Benchmark` (20 documents, all bank checks), run as Test Studio test sets and
  scored by the product's own evaluation against their labels. **Both were run for this
  release** (`core` suite), at the control model only.
- **Classification corpus (real, labelled per page):** the first 20 packets of
  `DocSplit-Poly-Seq` (RVL-CDIP-derived, 13 classes, 298 pages), run through
  `benchmarks/harness/run_classification_bench.py` and scored per page and per section
  against its labels (§5.6).
- **Config matrix:** 19 curated *core* cells — the OCR × mode × assessment decision space
  plus the feature-option arms (enforcement, forcing, schema restatement, section splitting) —
  a two-cell scaling series, a repeated-measures cost suite, the two hazard re-verification
  suites (`intconf`, `advverify`), the feature A/B suites for the knobs named in the scope
  table, and the model sweeps. Control arms live in a separate `control_cells:` block and
  are excluded from `core_cells`.
- **Scoring is resolver-free** (reads S3 + DynamoDB metering directly); costs priced from
  `pricing.yaml`; calibration from `explainability_info` confidence leaves.

### Configuration axes measured
| Axis | Values |
|------|--------|
| OCR | Textract LAYOUT, Textract TABLES, BDA (ran the pipeline — see below), Bedrock-LLM |
| Extraction mode | simple (1 call) · advanced (agentic sharding + table tool) |
| Assessment | off · separate (Nova Lite pass) · integrated (inline) |
| Enforcement | `off` · `warn` (shipped default) · `escalate` |
| Forcing | off (shipped default) · on |
| Schema restatement | on (shipped default) · off |
| Section splitting | `llm_determined` (shipped default) · `disabled` |
| **Extraction model** (§5) | Nova Lite · Nova Pro · **Sonnet 5** (default) · Sonnet 5 `:1m` · Sonnet 5.5 · Opus 5 · Opus 5.5 · Haiku 5.5 · GPT-6 Astra (`us.` and `global.`) · Sonnet 4.6 (control) — all nine swept models measured on this release |
| **Classification model** (§5) | **Nova 2 Lite** (default) · Sonnet 5 · Haiku 5.5 |
| **Confidence model** (§5) | **Nova Lite** (default) · Nova 2 Lite · Sonnet 5 |
| **Classification variant** (§5.6) | `page` or `packet` granularity × text and/or images × `combined` or `split_then_classify` — seven named combinations, Nova 2 Lite |
| Confidence batch size | shipped (ceiling 12 since #861) · pinned 8 · pinned 13 — *not re-run, §7* |
| Geometry | ocr_only (all cells) |
| Reasoning effort | low (all cells) |

**Axes not varied.** OCR DPI is held at 300 (the shipped default since #740); geometry at
`ocr_only`; multi-instance settings are measured separately in §7. Classification
granularity, modality and strategy are held at the shipped default — `page` granularity,
text and images, `combined` — in every pipeline cell of §2–§5.5; §5.6 is the only place
they vary, on a different corpus and through a different driver.

⚠️ **The BDA rows in this guide are Pipeline-mode results, not BDA results.** The BDA cells
(`core-bda-*`, shown as "BDA / …" in the tables) set `use_bda: true`, and no BDA project was
linked to their configuration profiles on the benchmark stacks, so the product processed
every one of their runs in Pipeline mode. Every one of those runs metered the pipeline's
OCR, classification and extraction phases and none metered BDA pages. Read them as one more
pipeline configuration, not as a measurement of BDA, and do not choose between BDA
and Textract on the strength of them. The benchmark harness now links a BDA project to a BDA
cell before running it and excludes any run that took the pipeline from that cell's figures;
see [BDA cells](index.md#bda-cells).

---

## 2. Configuration matrix (19 configurations, 7 synthetic documents with exact ground truth)

Mean over 7 bank-statement (transaction-list) documents spanning 5 → 800 rows and varying
row width, list count and description length (`tiny_form`, `small_narrow`, `med_narrow`,
`large_narrow`, `wide_400`, `manylists_400`, `longdesc_100`). `recall` = distinct
ground-truth rows recovered ÷ total (exact, via SEQ tags); `cell acc` = per-row typed value
match, keyed by SEQ tag, reported beside the `cells_compared` it was computed over.
Extraction model **Sonnet 4.6, the cross-version control** — the `core` suite carries no
model override, so §2 is a cross-*configuration* result at one model, and the shipped
default's own grid is §5.1's. **133 runs, 0 failures, and 131 of the 133 produced exactly one
section**: `enforce-escalate` split the 8-column `wide_400` in two (141 + 259 rows) and the
LAYOUT advanced cell split `manylists_400` in two, each returning every row.

**All nineteen cells are at recall 1.000 over 4,410 `cells_compared` each, on all 7
documents — including the 800-row, 17-page one — and eighteen are also at cell accuracy
1.000.** Every figure below sits inside that result, so the grid separates the
configurations on **cost, wall-clock and value fidelity** rather than on completeness.

### 2a. OCR backend, extraction mode and confidence mode

`leaves < 0.9` is a **count** of confidence leaves below the 0.9 alert threshold, not a
percentage, over the per-cell leaf total in the next column — on this grid the fractions are
small enough that a percentage reads as zero almost everywhere.

| OCR / mode / assessment | recall | cell acc | `cells_compared` | cost/doc | mean conf | leaves < 0.9 | conf leaves | valid rate | wall_s | fails |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Textract TABLES / simple / separate | 1.000 | 1.000 | 4,410 | $0.5592 | 0.9937 | 0 | 6,664 | 1.000 | 245 | 0 |
| Textract TABLES / simple / off | 1.000 | 1.000 | 4,410 | $0.3998 | n/a | n/a | 0 | 1.000 | 67 | 0 |
| Textract TABLES / simple / integrated | 1.000 | 1.000 | 4,410 | $0.5546 | 0.9936 | 0 | 6,664 | 1.000 | 188 | 0 |
| **Textract TABLES / advanced / separate** | 1.000 | 1.000 | 4,410 | **$0.3020** | 0.9871 | 0 | 6,664 | 1.000 | **63** | 0 |
| ⚠️ Textract TABLES / advanced / integrated | 1.000 | 1.000 | 4,410 | **$2.5889** | 0.9915 | 0 | 6,664 | 1.000 | **392** | 0 |
| Textract LAYOUT / simple / separate | 1.000 | 1.000 | 4,410 | $0.4311 | 0.9933 | 0 | 6,661 | 1.000 | 227 | 0 |
| Textract LAYOUT / advanced / separate | 1.000 | 1.000 | 4,410 | $0.8227 | 0.9863 | 7 | 6,671 | 0.929 | 135 | 0 |
| BDA / simple / separate | 1.000 | 1.000 | 4,410 | $0.5561 | 0.9938 | 0 | 6,664 | 1.000 | 199 | 0 |
| **BDA / advanced / separate** | 1.000 | 1.000 | 4,410 | **$0.3022** | 0.9875 | 0 | 6,664 | 1.000 | 78 | 0 |
| **⚠️ Bedrock-LLM / simple / separate** | 1.000 | **0.9956** | 4,410 | $0.3465 | 0.9973 | 0 | 6,664 | 1.000 | 171 | 0 |

`cells_compared` is the **total** over the 7 documents (2 scored values per row, so
2 × 2,205 truth rows), while the cost, confidence and wall columns are means. Cost CV within
a cell is large because the 7 documents differ 160× in row count; that is *between-document*
spread and tells you nothing about reproducibility. §4 measures cost variance properly, with
repeats on one document.

### 2b. Feature-option arms: enforcement, forcing, schema restatement, section splitting

All are Textract TABLES + `separate`; `restate-*` are advanced, the rest simple. `sections`
is the total across the 7 documents, where the ground truth is **7** (one per document).
Every arm is at recall 1.000 and cell accuracy 1.000 over **4,410 `cells_compared`**, so the
columns that discriminate are cost and the validation pair.

| cell | recall | cell acc | `cells_compared` | cost/doc | sections (truth 7) | valid rate | val errors |
|---|---:|---:|---:|---:|---:|---:|---:|
| `enforce-off` | 1.000 | 1.000 | 4,410 | $0.5624 | 7 | not measured (validation off) | — |
| `enforce-warn` *(shipped default)* | 1.000 | 1.000 | 4,410 | $0.5605 | 7 | 1.000 | 0 |
| `enforce-escalate` | 1.000 | 1.000 | 4,410 | $0.5308 | **8** | 0.929 | 1 |
| `force-off` *(shipped default)* | 1.000 | 1.000 | 4,410 | $0.5631 | 7 | 1.000 | 0 |
| `force-on` | 1.000 | 1.000 | 4,410 | $0.5485 | 7 | 1.000 | 0 |
| `restate-on` *(shipped default)* | 1.000 | 1.000 | 4,410 | $0.3055 | 7 | 1.000 | 0 |
| `restate-off` | 1.000 | 1.000 | 4,410 | $0.3599 | 7 | 1.000 | 0 |
| `split-llm` *(shipped default)* | 1.000 | 1.000 | 4,410 | $0.5622 | 7 | 1.000 | 0 |
| `split-disabled` | 1.000 | 1.000 | 4,410 | $0.5516 | 7 | 1.000 | 0 |

⚠️ **Four rows of this table run the identical configuration, so read the spread between them
as the noise floor.** `enforce-warn`, `force-off` and `split-llm` each resolve to exactly the
same settings as §2a's `core-tt-simple-sep` — every one is the shipped default on the axis it
names. Those four cost **$0.5592–0.5631 per document** on one draw each. A difference smaller
than that band between two cells of this table is not a measured effect.

**Findings**

1. **Completeness is solved across the whole decision space, up to and including the 800-row
   / 17-page document, and on table-bearing OCR advanced mode is now the cheaper mode.** All
   ten decision cells — every OCR backend, both modes, all three assessment settings — are at
   recall 1.000 over 4,410 `cells_compared` each, on all 7 documents. On matched OCR backends
   with `separate` assessment, simple → advanced is **$0.5592 → $0.3020 for TABLES (0.54×)**,
   **$0.5561 → $0.3022 for BDA (0.54×)** and **$0.4311 → $0.8227 for LAYOUT (1.91×)**.
   Advanced mode is also the **faster** of the two on all three matched pairs — 63 s against
   245 s on TABLES, 78 s against 199 s on BDA, 135 s against 227 s on LAYOUT — because simple
   mode's single long response, and its confidence pass over the whole list, dominate the
   wall-clock on the larger documents. On v0.6.14 the same advanced TABLES and BDA cells cost
   $0.6103 and $0.6136, above their simple counterparts; the header explains the change.
2. **There is no completeness cliff in this grid at the control model.** All nineteen cells
   returned **800 of 800 rows on `large_narrow`**, one draw each. What this does *not*
   establish is that 800 rows is comfortable in simple mode: §5.1's per-model grid shows the
   same request landing on either side of a single-response limit, and §5.1's Sonnet 5 grid
   still truncates that document in simple mode. Read §2 as "the control model clears this
   corpus" and §3 and §5.1 as where the limit actually is. One simple-mode cell (LAYOUT)
   reports `assessment_incomplete` on `large_narrow` with **799 of 800** rows scored: the
   time-bounded confidence pass (#1488) stopping a row short, not a row loss.
3. **`integrated` + simple costs the same as `separate`, because it *is* `separate`.**
   Recall 1.000 and cell accuracy 1.000 over 4,410 cells on all 7 documents, **0 of 6,664
   confidence leaves below 0.9**, at $0.5546 against `separate`'s $0.5592 — just below the
   identical-default band above, so no dearer than the default on this draw — because a simple-mode section whose class declares a list
   is routed to the separate confidence pass automatically (#795). §2.1 has the
   repeated-measures confirmation. Choosing `integrated` in simple mode costs you nothing and
   changes nothing for list-bearing classes.

   ⚠️ **On the *agentic* path `integrated` is the most expensive cell in the grid by a wide
   margin: $2.5889 against `advanced`/`separate`'s $0.3020, 8.6×, at 392 s against 63 s.**
   Completeness is unaffected, so this is a cost and latency finding, and it is concentrated
   on the four documents of 400 rows or more, which cost **$2.63–7.42** each against
   $0.11–0.25 for the three smaller ones. Every one of those four runs carries
   `extraction_output_truncated`, with extraction output of **134,149–388,298 tokens**: the
   agent is emitting inline assessment, overrunning its output budget and retrying. The
   table-tool change that halved the `separate` cell did not reach this one, so the ratio
   between the two widened. §4 reproduces the cost shape with five repeats on one document.
   **Use `separate` on the agentic path.**
4. **⚠️ Bedrock-LLM OCR is the only backend that gets *values* wrong.** It returns every
   row — recall 1.000 over 4,410 cells — at **cell accuracy 0.9956**, the only one of the
   nineteen cells below 1.000: 0.987–0.999 on the four documents of 400 rows or more and
   1.000 on the three smaller ones. Its scalar fields, which compare the document's `Account
   Number` and `Statement Period` by label, are right **10 times in 14**, where every other
   cell gets 13 or 14 of 14 (both wrong on `wide_400`, one of two on `large_narrow` and
   `manylists_400`); `Account Number` is exactly the fixed-width identifier this backend
   perturbs — the digit insertion root-caused in the [v0.6.6 audit](releases/v0.6.6.md). The
   scorer repaired **42 perturbed row identifiers** on each of `med_narrow`, `large_narrow`
   and `wide_400` before joining (`rows_id_repaired`, #1500), which is what makes those
   accuracy figures a comparison of values rather than an artefact of the join. It is the
   cheapest simple-mode cell in the grid ($0.3465). **Do not use it where identifiers or
   amounts matter.**
5. **LAYOUT-only is the cheapest complete option in simple mode and the dearest in advanced**
   ($0.4311 simple, $0.8227 advanced), with confidence indistinguishable from TABLES (0.9933
   / 0.9863). In simple mode TABLES costs 30% more and bought no completeness here. In
   advanced mode LAYOUT is **2.7× TABLES** ($0.8227 against $0.3020) and 2.7× BDA, which §4
   reproduces with repeats on one document: LAYOUT emits no Markdown tables, so the table tool
   has nothing to parse and the agent writes the rows out itself. Every LAYOUT run of 100 rows
   or more also carries `extraction_row_count_unverified` (#1489), and correctly: there is no
   table to check a row count against. That issue is `info` and reports the absence of
   evidence, not a shortfall. The LAYOUT advanced cell is also the one whose `manylists_400`
   run split into two sections, with one validation error and the grid's only 7 confidence
   leaves below 0.9.
6. **Validation is clean except on the two runs that split a document.** Every cell with
   validation on reports `valid rate` 1.000 with 0 errors except `enforce-escalate` and the
   LAYOUT advanced cell, each 0.929 with one error, on the run that split a 400-row document
   into two sections (an `Account Number` schema violation on one of the halves).
   `enforce-escalate`'s re-extraction did not resolve its error. The Bedrock-LLM cell, which
   had the grid's only validation error on v0.6.14, has none on this run.
7. **`force-on` (forced tool use) is schema-valid, honoured, and complete.** Valid rate
   1.000, **attempted and honoured on 7 of 7 documents with no skips** (76 of 76 attempts
   across `core`, reference corpora included), recall 1.000 and cell accuracy 1.000 over
   4,410 cells, at $0.5485 — below the identical-default band ($0.5592–0.5631), so not
   measurably more expensive. §7 has the dedicated A/B.
8. **`enforce-escalate` costs nothing on clean documents** ($0.5308, below the
   identical-default band) because there is little to escalate: one validation error in the
   cell means one re-extraction. Its price is paid only when validation actually fails.
9. **Schema restatement off costs more on this draw** ($0.3599 against $0.3055, +18%, n=7,
   one draw per document). §7 explains why the release grids do not settle that sign.
10. **`split-disabled` is a no-op on this corpus** (7 sections either way, $0.5516 against
    $0.5622), because every document is a single statement. It is wrong by construction on
    packets, where it also **loses rows** (§7).

### 2c. Real-corpus accuracy (RealKIE-FCC-Verified, OmniAI-OCR-Benchmark)

Both reference corpora run as Test Studio test sets — 20 documents each, every one of the 19
cells — and are scored by the product's own evaluation against their labels
(`weighted_accuracy` for extracted fields, `class_accuracy` for classification; the
harness's exact-key metrics do not apply to a document whose truth lives on the stack
rather than in `corpus/docs/`, so `cells_compared`, `cell_accuracy`, `scalar_accuracy` and
`completeness_recall` are absent on these rows — absent, not zero. Each row says which
scorer produced it in `scored_against`).

v0.6.16 ran both corpora at the **control only** — **760 scored rows over 760 (cell,
corpus, document) triples**, 0 parse failures and 0 scoring refusals: RealKIE
**0.759–0.814** weighted accuracy across the 19 cells (corpus mean 0.7776), OCR-Benchmark
**0.968–0.998** (mean 0.9945), class accuracy **1.000 in every cell of both corpora**. Render
the per-cell tables from the committed artifact with

```bash
python3 benchmarks/harness/aggregate.py \
    --reference-tables benchmarks/results/v0.6.16/core/summary.json
```

**The four tables further down are the v0.6.8 pair** — one grid at the shipped default and
one at the control, on one stack, which is what makes the model comparison in their
finding 2 a comparison of models rather than of releases. **1,520 documents, 1,520
completed, 0 parse failures.** They are not re-measured: no Sonnet 5 arm has run on these
corpora since.

#### ⚠️ On real documents simple mode is at least as accurate as advanced mode, at about half the cost — but the gap is now inside the noise floor

This is the comparison the synthetic grid **cannot** make, and the reason running these
corpora matters more than the row count suggests. §2's 19 cells score 1.000 on recall
everywhere on exact-ground-truth synthetic documents, so the grid ranks nothing. RealKIE
ranks them:

| RealKIE cell | mode | weighted accuracy | cost/doc | wall |
|---|---|---|---|---|
| `split-disabled` | simple | **0.814** | $0.1256 | 45 s |
| `core-tt-simple-sep` | simple | 0.787 | $0.1445 | 56 s |
| `core-tt-simple-off` | simple | 0.786 | $0.1400 | 26 s |
| `force-off` *(same configuration as `core-tt-simple-sep`)* | simple | 0.776 | $0.1439 | 49 s |
| `core-tl-adv-sep` | advanced | 0.794 | $0.2371 | 49 s |
| `core-tt-adv-sep` | advanced | **0.771** | $0.3233 | 59 s |
| `restate-on` | advanced | 0.764 | $0.3290 | 49 s |
| `restate-off` | advanced | 0.762 | $0.2925 | 48 s |
| `core-tt-adv-int` | advanced | 0.760 | $0.4283 | 52 s |
| `core-bda-adv-sep` | advanced | 0.759 | $0.2932 | 52 s |

**The matched pair still favours simple mode on cost and is level on accuracy**:
`core-tt-simple-sep` at 0.787 for $0.1445 against `core-tt-adv-sep` at 0.771 for $0.3233 —
2.2× the cost for 1.6 points less. The thirteen simple-mode cells span **0.763–0.814** and the
six advanced cells **0.759–0.794**; the best advanced cell (LAYOUT, 0.794) is above twelve of
the thirteen simple cells, so on this corpus neither mode is uniformly ahead. ⚠️ **Four
simple cells here run the identical configuration** — `core-tt-simple-sep`, `enforce-warn`,
`force-off` and `split-llm` — and they score **0.775–0.787**, so a 1.2-point spread on this
corpus is one draw's noise, and the matched-pair gap is about that size. What four
consecutive editions agree on is the **cost**: on the matched OCR backends advanced mode is
**2.1–2.5×** the price on these documents (TABLES 2.2×, BDA 2.1×, LAYOUT 2.5×) and has not once
been measurably more accurate. The agentic cost reduction §2a measures on the synthetic
statements does not show here — the advanced TABLES cell cost $0.2825 per document on v0.6.14
and $0.3233 now — which is consistent with these forms carrying few long tables for the table
tool to parse; the run does not break the cost down by tool call, so that is an inference. The
two readings this does *not* support: it says nothing about completeness at scale, which is
§3's territory and where advanced mode is unambiguously better; and RealKIE's documents are
not long lists, so this is a statement about labelled real-world forms rather than about
tabular extraction generally.

**`split-disabled` is the best RealKIE cell again**, at 0.814 — 2.0 points above the next
cell, outside the identical-configuration spread — and the cheapest simple cell bar the
LAYOUT and Bedrock-LLM ones. It was the best cell at v0.6.14 (0.836), v0.6.13 (0.811) and in
the v0.6.8 control grid (0.842), so four editions agree on it: on a single-class corpus of
single-section documents the classifier's boundary pass can only introduce error. It remains
wrong for packets (§7).

**The corpus mean fell from 0.7871 on v0.6.14 to 0.7776, and the fall is one document.**
`3aac2d4d…pdf` scores in distinct modes across cells: on v0.6.14 it scored 0.957 on 8 of the
19 cells and 0.511–0.702 on most of the rest; on v0.6.16 it scored 0.532 on 11 of 19 and
never 0.957. Without it the corpus mean is 0.7888 on v0.6.14 and 0.7883 on v0.6.16. Every
cell is one draw, so this cannot be separated from that document's own variation, and which
fields moved was not examined.

OCR-Benchmark does not discriminate the same way — every cell but one lands between
0.995 and 0.998, and `core-llm-simple-sep` is the only one below 0.99 (0.968). These reference-corpus
figures are scored by the product's own evaluation against labels rather than by a row
identifier, so they were never affected by the identifier defect described in §2 finding 4.

⚠️ **This is one arm, so it is not a model comparison.** Only the control ran, so the
v0.6.8 two-model pair below is still the only like-for-like comparison of the shipped
default against the control on these corpora. Comparing a v0.6.16 control figure with a
v0.6.8 default figure would be a cross-release difference wearing a model label.

**All 760 triples produced a score.** A grader leaf that answers on a 0–100 scale where the
scale is 0.0–1.0 is refused by the harness rather than averaged
([#1395](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1395));
the v0.6.13 edition lost four OCR-Benchmark rows to that refusal, and neither v0.6.14 nor this
run lost any. Which documents trip it has varied from run to run, so its absence is two draws
rather than a fix.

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

### OmniAI-OCR-Benchmark (20 bank checks) — extraction Sonnet 5 (shipped default), v0.6.8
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

### OmniAI-OCR-Benchmark (20 bank checks) — extraction Sonnet 4.6 (control), v0.6.8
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

This subsection is measured on a later build than the rest of the page: the 0.7.1
development build at commit `94f32a9`, on a stack created from it in us-west-2 on
2026-12-28 and deleted afterwards. ExtractBench Pro's documents are hard in a different
way from the synthetic statements and the two reference corpora: values are read off
charts and drawings, counted under rules stated elsewhere in the document, or decoded
with the document's own terminology ([Benchmark Datasets](../idp-fundamentals/benchmark-datasets.md#extractbench-pro)).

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

---

## 2.1 Integrated confidence with simple mode: list truncation fixed in v0.6.8

**What v0.6.16 measures.** On the 7-document grid, `simple/integrated` recall is **1.000 on
every document** at cell accuracy 1.000 over 4,410 `cells_compared`, including
`manylists_400` (0.552 at v0.6.7) and the 800-row `large_narrow`. The repeated-measures
suite that established the hazard (`intconf`: the integrated cell and a `separate` control
on the same 100-row document, `longdesc_100`, 3× each this edition, against 4× in the
v0.6.14 edition) reads, at the control model — the only arm that ran:

| extraction model | cell | recall per repeat | cell acc (`cells_compared`) | cost/doc | min–max | mean conf |
|---|---|---|---|---|---|---|
| Sonnet 4.6 (control) | simple / **integrated** | **1.000 ×3** | 1.000 (200 ×3) | $0.2048 | $0.2045–0.2050 | 0.9976–0.9987 |
| Sonnet 4.6 (control) | simple / separate | 1.000 ×3 | 1.000 (200 ×3) | $0.2049 | $0.2049–0.2049 | 0.9969–0.9984 |

At v0.6.5 the first row read **0.000 ×4** (1–10 rows returned, none matching). The reason
the two cells cost the same to within $0.0001 is that they *are* the same mechanism: a
simple-mode section whose class declares a list field is routed to the separate confidence
pass regardless of the `integrated` setting (#795; `metadata.confidence_mode_effective`
records it). A class can opt back into true inline scoring with
`x-aws-idp-allow-integrated-lists: true`, and these numbers do not cover that path. Both
arms produced one section per run and **0 of 1,842 confidence leaves below 0.9**.

**The advanced-mode counterpart is closed too, and it is the arm measured at the shipped
default.** `advverify__extraction-model-sonnet5` (the agentic cell with `integrated` and
`separate` confidence on `longdesc_100`, 3× each, Sonnet 5): **6 of 6 runs complete**,
recall 1.000 and cell accuracy 1.000 over 200 `cells_compared` per run, one section each.
Cost is `integrated` **$0.1391** mean ($0.1203–0.1744) against `separate` **$0.1250**
($0.1069–0.1602), so integrated is about 11% dearer on the agentic path at this size, with
overlapping ranges. At v0.6.5 the agent declined the table tool over one bad column and
returned the whole 100-row list as `null` — the tool-decline hazard the v0.6.6/v0.6.7
editions tracked (#666/#668) — and it did not recur.

> These are repeated measures on the one document each hazard fired on. The grid adds
> single draws on six more; none fired. The v0.6.5 evidence tables that documented the
> mechanism are retained in that edition (`git checkout` per Appendix A) and are not
> restated here.

---

## 3. Scaling limits by document size

Simple vs advanced, Textract TABLES + separate confidence, one transaction list of N rows
(~48 rows/page), and exactly one section in every run that produced one at all — 39 of the
42, the exception being the three 3,200-row simple runs, which produced none. Extraction
model **Sonnet 4.6, the cross-version control**: the `scaling` suite carries no model
override. **Three draws per mode per size**; the cost and wall columns are means of three,
and the coverage column gives the range where the draws differ. For the shipped default at
the top of this range, §5.2's `astracap` suite is the measurement.

⚠️ **Read the `conf coverage` column beside the recall column.** At 1,200 and 1,600 rows
simple mode returns every row and reports `COMPLETED`, and some of those rows carry no
confidence score.

| rows | pages | SIMPLE status | simple recall | simple cell acc (`cells_compared`) | conf coverage | simple $ | wall | ADVANCED status | adv recall | adv cell acc (`cells_compared`) | adv $ | wall |
|-----:|------:|---|---:|---|---:|---:|-----:|---|---:|---|------:|-----:|
| 25 | 1 | COMPLETED ×3 | 1.000 | 1.000 (50) | 1.000 | $0.0431 | 25 s | COMPLETED ×3 | 1.000 | 1.000 (50) | $0.0746 | 51 s |
| 100 | 3 | COMPLETED ×3 | 1.000 | 1.000 (200) | 1.000 | $0.1454 | 69 s | COMPLETED ×3 | 1.000 | 1.000 (200) | $0.1011 | 54 s |
| 400 | 9 | COMPLETED ×3 | 1.000 | 1.000 (800) | 1.000 | $0.5278 | 243 s | COMPLETED ×3 | 1.000 | 1.000 (800) | $0.2939 | 436 s |
| 800 | 17 | COMPLETED ×3 | 1.000 | 1.000 (1,600) | 1.000 | $1.6249 | 675 s | COMPLETED ×3 | 1.000 | 1.000 (1,600) | $0.5289 | 220 s |
| 1,200 | 25 | **COMPLETED ×3 ⚠️** | 1.000 | 1.000 (2,400) | **0.884–0.915** | $2.2383 | 963 s | COMPLETED ×3 | 1.000 | 1.000 (2,400) | $0.7529 | 138 s |
| 1,600 | 33 | **COMPLETED ×3 ⚠️** | 1.000 | 1.000 (3,200) | **0.233–0.776** | $3.1095 | 1,065 s | COMPLETED ×3 | 1.000 | 1.000 (3,200) | $1.0098 | 143 s |
| 3,200 | 66 | **FAILED ×3** | 0.000 | — (0 rows) | — | $1.0543 ‡ | 46 s | COMPLETED ×3 | 1.000 | 1.000 (6,400) | **$1.9256** | **252 s** |

`cells_compared` is per run. ‡ A refused document bills no extraction or assessment phase,
so this figure is **OCR plus classification only** and is not the cost of the work
attempted. Advanced-mode confidence coverage is 1.000 at every size. The suite ran beside
other lanes on one stack, so wall-clock carries their load: the advanced 400-row draws ranged
292–639 s, longer than the 800-row ones, which is load rather than a property of the size.

**Advanced mode is at recall 1.000, cell accuracy 1.000 and full confidence coverage at every
size from 25 to 3,200 rows, on 21 of 21 runs**, one section per document throughout. Sharding
keeps each call small, so neither the single-response truncation nor an input-context limit
nor the confidence pass's time budget is reached.

Per-row **cell accuracy is 1.000 in every run of both modes that returned rows at all** — at
no size does either mode return a row with a *wrong* value.

### How simple mode behaves as documents grow

The simple-mode column above is not a gradient. It is three distinct behaviours with two
sharp boundaries, and they want different responses from a deployment:

1. **25 → 800 rows / 1 → 17 pages: it completes, with everything.** `COMPLETED`, recall
   1.000, cell accuracy 1.000, every row confidence-scored, on all three draws at every size.
   At 800 rows the confidence pass is already a large part of the bill — **$0.67–0.69 of
   $1.62 per document**, against $0.04 for the same pass in advanced mode — and of the
   wall-clock: 675 s against 243 s at 400 rows. The batch-shrinking ladder converges there
   (`assessment_recovered_with_retries` on 3 of 3).
2. ⚠️ **1,200 and 1,600 rows / 25 and 33 pages: every row is extracted and returned, and
   some of them have no confidence.** All six runs report `COMPLETED`, recall 1.000 and cell
   accuracy 1.000 over 2,400 and 3,200 `cells_compared`, validated clean. And all six carry
   `assessment_incomplete`: the confidence pass scored **1,061–1,098 of 1,200 rows and
   372–1,242 of 1,600**, then stopped to stay inside the Lambda's time budget, so the
   remaining rows come back with `confidence: null` and a per-row reason naming the time
   budget ([#1488](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1488)).
   The v0.6.14 edition's single draws read 95% and 80%, at or above the top of these ranges,
   so a single draw overstated what a run can expect; the 1,600-row point in particular
   varies by more than 3× between runs of the same document. A consumer that gates review on
   confidence has to handle the unscored rows, because an unscored row raises no confidence
   alert.
3. **3,200 rows / 66 pages: refused before extraction inference, which is correct.**
   `FAILED` in about 46 s having returned **0 rows and 0 sections**, on 3 of 3, with no
   extraction tokens billed at all — the spend is the OCR and classification that had already
   run. The request is too long for one call; `benchmarks/matrices/config_matrix.yaml` records
   this size as an expected rejection rather than a regression, and §5.2's `astracap`
   reproduces it six times over, three times on Sonnet 5 and three on GPT-6 Astra. Refusing is
   the right outcome: nothing is attempted and nothing wrong is returned.

⚠️ **So in regime 2 neither `status` nor `completeness_recall` tells you what is missing —
`conf_coverage` and the `assessment_incomplete` issue do.** A reader who ranks by recall or
by completion rate concludes simple mode is flawless at 1,600 rows, and on the extraction it
is. What is missing is the confidence on 22–77% of the rows at 1,600.

> ⚠️ **No per-page input-token budget is published for the refused size.** A refused document
> bills **no extraction tokens**, so there is no record of the request. What the suite does
> measure is the simple-mode extraction input on the six sizes that completed — **2,552,
> 7,958, 26,616, 51,433, 76,482 and 101,733 tokens at 1, 3, 9, 17, 25 and 33 pages**,
> identical on every draw and to the v0.6.14 edition to the token, and about **3,100 tokens
> per page** over the 3–33-page span, with the 1-page point below that line because fixed
> overhead dominates it. Extrapolating it to 66 pages would produce a number this suite does
> not support, so none is given.
>
> The product mechanism behind regime 3 is unchanged and is documented rather than measured
> here. Simple mode's pre-flight estimate logs and sends; what refuses an oversized request
> is Bedrock, on the size of the request its page images make, and #994 relieved it by
> clamping every image in a many-image request to 2,000 px per side. Two separate Bedrock
> limits bind: a stricter per-image dimension cap once a request carries more than 20 image
> blocks, and a cap on the total request payload. It is the **payload** limit that produces
> `ExtractionInputTooLarge`, because Bedrock reports an oversized payload with the same
> *"Input is too long for requested model"* wording it uses for a context overflow; the
> per-image dimension rejection has its own distinct wording and is matched separately (see
> the note in `idp_common/utils/bedrock_utils.py`). The clamp cuts pixel area, so it
> relieves both.

### The row-shortfall setting (not exercised by this table)

`extraction.row_shortfall_action` is the knob that lets an observed row shortfall decide the
outcome, added at 0.6.10 for the truncated-but-`COMPLETED` shape — a run that returns a
fraction of a list and reports success, which §5.1 measures on three extraction models at
17 pages and on Sonnet 5.5 at 9. **Nothing in this suite exercises it**: no run here lost a
row, so `extraction_rows_below_ocr_estimate` never fired. The knob is described here because
it is the control a reader reaches for after reading about truncation, not because this table
measures it.

The `extraction_rows_below_ocr_estimate` detection is unchanged — the rows extracted against
the rows in the section's OCR tables of the same width, a floor of 30 and a "fewer than half"
ratio — and under `fail` the partial rows and the diagnosis are written before the section
fails, so a truncated run reports `FAILED` with a message naming the rows extracted, the OCR
estimate and the remedy. Since v0.6.13 the case where that check *cannot run* is reported
too: when the matched evidence is under 30 rows while 30 or more rows came back, the section
carries `extraction_row_count_unverified` (`info`) instead of silence (#1489). It reports
the absence of evidence and never a shortfall. ⚠️ **Its floor cuts both ways**: a list
truncated to *fewer* than 30 rows on a document without exact-width tables is reported by
neither issue, which is exactly the shape of Sonnet 5.5's 10-row Textract LAYOUT run on
`manylists_400` in §5.1.

**The default is `warn`.** The reason is the check's evidence, not caution: matched tables
are summed over the whole section
on width alone, and a 2- or 3-property array modelling an entity *group* is structurally
identical to one modelling table rows. On the default preset a completely correct extraction
of `Bank-Statement.account_summary` (2 properties, 5 rows) scores 0.13, because a monthly
statement's 31-row two-column Daily Balance table is counted as evidence about it. Nine such
fields ship in the config library, so `fail` as a default would fail correct extractions.
[Extraction and confidence](../extraction-and-confidence.md#why-fail-is-opt-in-and-what-to-check-before-turning-it-on)
lists the shapes to check before turning it on.

Two notes on the threshold. It is **not a new number**: the failure fires exactly where the
warning already fired, so no second threshold was chosen to make these cells come out right.
And when the setting was added at 0.6.10, across the 3,631 benchmark runs then recorded that
reach the check's population, non-zero recall was strongly bimodal — 65 runs below 0.5, 3,368
at ~1.000, and **one single run** anywhere in [0.3, 0.5) — so the outcome is insensitive to
the ratio's exact value within that band. Of those 65, three were Advanced-mode runs (of 1,231
Advanced runs in the population) and all three lost real rows, though only one lost them as a
clean stop-early cut: the other two have `truncation_prefix = 0`, meaning the loss is
scattered through the list rather than a prefix. What none of this establishes is the
**false-failure** rate against real corpora: the 65 are all runs that genuinely lost more than
half their rows, and the group-shaped-array problem above was found by reading the shipped
schemas, **not measured** on a document set.

### Simple-mode size limit, and what to do beyond it

On v0.6.7 simple mode reported "complete" at 1,200 rows and recovered 0.72–0.79 of the rows
at 3,200 — and that completeness was an artefact of a different behaviour: the classifier
split every large document into 6–18 sections, each small enough to extract. With #726/#817
every document is one section and that scaffolding is gone. Three things follow:

1. **The simple-mode envelope for a complete result on this corpus is 800 rows / 17 pages,
   and the 800-row point is the one to hold loosely.** At the control model it completes
   with all 800 rows and full confidence on three of three draws here and on all 19 of §2's
   cells — but §5.1 measures the *same* 17-page document in simple mode returning between 0
   and 201 of 800 rows on some runs of three of the seven extraction models while reporting
   `COMPLETED`, the shipped default among them (7 of its 13 runs). The single long response
   is what varies, and which side of the limit a run lands on moves with the model and with
   the input text. **Treat ~400 rows / ~9 pages as the comfortable simple-mode envelope and
   800 as the edge of it**; use advanced mode above that.
2. **Above the envelope, simple mode returns the rows without all of the confidence, then
   stops being available.** At 1,200 and 1,600 rows the extraction is complete and 8–12% and
   22–77% of the rows are unscored across three draws (regime 2); at 3,200 rows the request is
   refused outright (regime 3). Neither is improved by tuning the extraction: the remedy at
   every size above the envelope is advanced mode, which returns every row with confidence at
   all seven sizes. The `assessment_incomplete` message names two other remedies — more
   Lambda time, or less work per section — and on this evidence they treat the confidence
   half only.
3. ⚠️ **No single column summarises a simple-mode run at size.** `COMPLETED` is not evidence
   of completeness — §5.1's truncated-but-completed runs are the proof — and recall 1.000 is
   not evidence that the document is review-ready, because at 1,200 and 1,600 rows some rows
   are unscored. Read `status`, `completeness_recall`, `cells_compared` **and**
   `conf_coverage` together.

### Advanced mode: cost and processing time as documents grow

Advanced (agentic sharding) holds **recall 1.000, cell accuracy 1.000 and full confidence
coverage from 25 through 3,200 rows / 66 pages** at the control model, on 21 of 21 runs, on
denominators from 50 to 6,400 `cells_compared` per run — and, in the premium study (§5.2), at
Sonnet 5 and GPT-6 Astra too.

The practical limits are **cost and wall-clock**, and at the control model both stay modest:
**$1.9256 and 252 s at 3,200 rows** (mean of three, $1.73–2.31), against $0.0746 and 51 s at
25 rows. Cost is close to **linear in rows from 400 upward** — $0.00073, $0.00066, $0.00063,
$0.00063 and $0.00060 per row at 400, 800, 1,200, 1,600 and 3,200 rows — so there is no cost
cliff at the top of this series; the 25-row point is the outlier, at $0.00298 per row,
because the fixed per-document overhead dominates a one-page document.

**From 100 rows upward advanced mode is the cheaper mode as well as the complete one**:
$0.1011 against simple's $0.1454 at 100 rows, $0.2939 against $0.5278 at 400, $0.5289 against
$1.6249 at 800, and at 1,600 rows **$1.0098 against $3.1095, about a third** — and simple mode
at 1,200 and 1,600 rows still leaves rows unscored that advanced mode scores in full. Only the
one-page document is cheaper in simple mode ($0.0431 against $0.0746). Above 400 rows most of
the difference is the confidence pass, which costs $0.04–0.09 per document in advanced mode
from 800 to 1,600 rows and $0.67–1.29 in simple mode. On v0.6.14 the same series crossed over
only at 800 rows; the header explains the change. For the shipped default at the 3,200-row
size, §5.2's `astracap` measures Sonnet 5 at **$1.67–2.15 over three repeats, 268 s mean**.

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
one accuracy difference, a scalar field on the shipped default's simple cell, is in the
findings.

Extraction model **Sonnet 5**, the shipped default (`cost__extraction-model-sonnet5`):

| config (OCR / mode / assessment) | cost mean ± stdev | CV | min–max | sections/run |
|----------------------------------|-------------------|---:|---------|---|
| BDA / advanced / separate | **$0.246 ± $0.030** | 12.2% | $0.229–0.299 | 1 ×5 |
| Textract TABLES / advanced / separate | $0.252 ± $0.046 | 18.2% | $0.228–0.334 | 1 ×5 |
| Textract TABLES / advanced / integrated | $0.386 ± $0.139 | **36.1%** | $0.263–**0.615** | 1 ×5 |
| Textract TABLES / **simple** / separate | $0.536 ± $0.004 | **0.8%** | $0.533–0.543 | 1 ×5 |
| Textract LAYOUT / advanced / separate | $0.659 ± $0.097 | 14.7% | $0.552–0.758 | 1 ×5 |

The same five cells at the **control model, Sonnet 4.6** (`cost`, also 5 repeats, all
complete, one section each):

| config | cost mean ± stdev | CV | min–max |
|---|---|---:|---|
| Textract TABLES / advanced / separate | **$0.244 ± $0.003** | **1.2%** | $0.242–0.248 |
| BDA / advanced / separate | $0.264 ± $0.037 | 14.1% | $0.242–0.331 |
| Textract TABLES / simple / separate | $0.525 ± $0.000 | **0.0%** | $0.525–0.525 |
| Textract LAYOUT / advanced / separate | $0.917 ± $0.160 | 17.5% | $0.670–1.100 |
| ⚠️ Textract TABLES / advanced / integrated | **$2.517 ± $0.022** | 0.9% | $2.506–2.557 |

**Findings**

- **At 400 rows advanced mode is the cheaper one, by about half.** On the matched Textract
  TABLES pair, advanced costs **$0.252 against simple's $0.536** at Sonnet 5 and **$0.244
  against $0.525** at the control, and BDA / advanced is within a cent of it at both models.
  The ranges do not overlap: the dearest TABLES advanced run at Sonnet 5 ($0.334) is below
  the cheapest simple run ($0.533). On v0.6.14 the same cells cost $0.508 and $0.574, at or
  above simple mode. The extraction phase is where it moved: at Sonnet 5 the TABLES advanced
  cell's extraction output averaged **962 tokens per run, against 15,587 on v0.6.14** for the
  same configuration on the same document, while the simple cell's stayed at about 19,300.
- **Most of the advanced-mode spread is the first run of each cell paying for the prompt
  cache.** In five of the six advanced `separate` cells across the two suites the
  dearest of the five runs is the first one, and it is the run that writes the cache (41,581
  cache-write tokens on the first TABLES advanced run at Sonnet 5, 0 on the next four, whose
  costs are $0.228–0.234). The five repeats of a cell run back to back on one document, so
  later repeats read what the first wrote. A deployment processing many similar documents
  sees the warm figure; a one-off document sees the cold one.
- **Simple mode is the predictable one at both models.** The control's simple cell is flat to
  the cent across five runs (CV 0.0%), and at Sonnet 5 the same cell is at CV 0.8%; three of
  its five runs carry `assessment_incomplete` with 388 of 400 rows scored, and the same three
  get one of the document's two scalar fields wrong (`scalar_accuracy` 0.5), while every row's
  values are right. Every advanced cell, and every cell of the control suite, has both scalar
  fields right on every run, so at the shipped default the simple cell is not quite level with
  the advanced ones it is compared with on cost.
- **Budget the maximum, not the mean.** The largest gap between a cell's mean and its own
  worst run is Sonnet 5's agentic + `integrated` cell, **$0.615 against a $0.386 mean, 59%
  above it**; among `separate` cells it is Sonnet 5's TABLES advanced cell, $0.334 against
  $0.252, 32% above, and the control's BDA advanced cell, 25% above. ⚠️ **One cell exceeds
  the harness's CV > 0.25 unreliable-at-current-n flag** — Sonnet 5's agentic + `integrated`
  cell at 0.361 — so its mean is not resolved at n=5. The other nine are.
- ⚠️ **The agentic + `integrated` cell is not a clean configuration cost at either model.** At
  Sonnet 4.6 it is **$2.517 against the `separate` cell's $0.244 — 10.3× —** and all five runs
  carry `extraction_output_truncated`, with extraction output averaging **135,036 tokens
  against the `separate` cell's 914**: the agent is emitting inline assessment, overrunning
  its output budget and retrying, and the dollar figure is mostly that retry. At Sonnet 5 the
  same cell reads $0.386 but carries `assessment_incomplete` on 5 of 5 runs (2–6 rows of 400
  unscored) and **no assessment spend at all** ($0.0000 in the Assessment phase), so the
  confidence work it is priced for did not land as a separate pass — the same shape as the
  v0.6.13 and v0.6.14 editions. Both arms reach recall 1.000 and cell accuracy 1.000 over 800
  cells, by different routes. Use `separate` on the agentic path; §2a measures the same
  contrast across seven document sizes.
- **LAYOUT / advanced is the dearest advanced option at both models, not the cheapest.** Its
  *minimum* run ($0.552 at Sonnet 5, $0.670 at the control) sits above the TABLES advanced
  cell's *maximum* ($0.334, $0.248), so the ordering holds run-to-run rather than only on the
  mean. Extraction is where it goes: $0.594 of its $0.659 at Sonnet 5, against $0.086 of
  $0.252 for TABLES, with extraction output of about 26,600 tokens per run against 962 —
  LAYOUT text carries no Markdown table for the tool to parse, so the agent writes the rows
  out itself.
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
7-document grid** (`coresynth`, 133 runs per model), plus a dedicated premium study on the
documents where a premium model *could* matter, plus (§5.6) the classification
configuration on a labelled packet corpus. Every model row below is computed by the same
scorer on the same documents; rows are directly comparable.

Models: Amazon Nova Lite and Nova Pro (the cheap end), Claude Sonnet 4.6 (the study's
cross-version control), **Claude Sonnet 5 (the shipped default)**, Sonnet 5 `:1m` (the
1M-token-context variant), Claude Opus 5, Claude Opus 5.5, Claude Haiku 5.5, Claude Sonnet
5.5, and OpenAI GPT-6 Astra (`us.` and `global.`). The axis is the same as the v0.6.14
edition's. Nova 2 Lite classification and Nova Lite confidence are held at their defaults
except where they are the axis.

### 5.1 Extraction model — the full grid

**All nine swept models were measured on v0.6.16.** Seven ran the 19-cell × 7-document
`coresynth` grid; the two Nova models cannot complete the agentic path
([#895](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/895))
and ran `simplegrid` instead, so they are reported separately below and never averaged in.
The grid's documents run to **800 rows**; the larger sizes are §3's and §5.2's territory.
**All 931 runs of the seven-arm grid completed.**

| extraction model | runs | completed | mean recall | mean cell accuracy | `cells_compared` | grid cost | wall/doc | % conf leaves < 0.9 |
|---|---:|---:|---|---|---:|---|---:|---|
| **Claude Opus 5.5** | 133 | **133** | 0.9973 | **1.0000** | 83,718 | **$87.51** | 234 s | 0.000% |
| Claude Opus 5 | 133 | **133** | **1.0000** | **1.0000** | **83,790** | $107.68 | 269 s | 0.007% |
| GPT-6 Astra | 133 | 133 | 0.9999 | 0.9737 | 83,780 | $141.45 ◊ | 211 s | 0.000% |
| Claude Haiku 5.5 | 133 | 133 | 0.9665 | 0.9997 | 78,056 | $27.05 † | 181 s | 0.008% |
| Claude Sonnet 5 *(shipped default)* | 133 | 133 | 0.9531 | 0.9997 | 73,820 | $53.39 | 216 s | 0.016% |
| Claude Sonnet 5 `:1m` | 133 | 133 | 0.9520 | 0.9998 | 73,584 | $54.77 | 210 s | 0.003% |
| **Claude Sonnet 5.5** | 133 | 133 | **0.8980** ※ | 1.0000 ※ | 72,930 | $55.51 | 190 s | 0.003% |

⚠️ **Read `cells_compared` alongside the accuracy columns, not after them.** A cell the arm
never returned is a cell it is not scored on, so an arm that returns fewer rows is graded on
a smaller denominator — the range here is 72,930 to 83,790, a 15% spread. That is why the
recall column is the one to rank on and the accuracy column is a statement about the rows an
arm *did* return. The shipped default's 0.9997 over 73,820 cells and Opus 5.5's 1.0000 over
83,718 are not the same achievement.

**Two arms are at ceiling cell accuracy on an essentially full denominator, and the cheaper
one is the newer — for the third edition running.** Claude Opus 5 completed **133 of 133**
runs at **recall 1.0000 and cell accuracy 1.0000 over the full 83,790 cells**. Claude Opus 5.5
completed 133 of 133 at cell accuracy 1.0000 over 83,718 cells and recall 0.9973: one run,
Bedrock-LLM OCR on the 100-row `longdesc_100`, split the document into two sections and
returned 64 of 100 rows because **Bedrock's content filter withheld the extraction reply for
the other section** (`extraction_failed`, severity `error`, status `COMPLETED`). Every other
Opus 5.5 run is complete. Opus 5.5 did this for **$87.51 against $107.68 — 19% less** — and
both are flat-rate, so that one is a true ratio. Both were priced at the `global.` band, which
their `us.` rows carried at the time; Opus 5.5's `us.` row has carried the 1.1× regional band
since [#2812](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2812),
so a new run of it is priced 10% higher per token. It is also the faster of the two, 234 s
against 269 s per document (median 126 s against 136 s). The v0.6.14 edition measured the
pair at 17% less, so the ratio has held across three releases while both arms got cheaper.

**GPT-6 Astra's whole value-accuracy shortfall is one configuration cell.** Its 0.9737 cell
accuracy over 83,780 cells is the lowest in the table, and it is exactly one cell's worth: in
`enforce-off` — validation and coercion off — Astra scores **0.5000 on all seven documents**,
and in each of the other eighteen cells it scores 1.0000. With validation off it emits the
amounts as strings, which the typed match rejects; the v0.6.8 edition (finding 6 below)
recorded the same behaviour. **Keep `extraction.validation` and `coercion` at their defaults
with this model.** Its recall is 0.9999 because three runs came back one or two rows short
(798, 399 and 798); the empty response on the 17-page document that the v0.6.8 and v0.6.14
editions recorded did not recur on any of its 13 simple-mode draws. Its $141.45 is a **lower
bound** (◊), so Opus 5.5 is **at least 38% less** than Astra for a better result.

**The shipped default's whole shortfall is still one document in one mode.** Sonnet 5 is at
recall 1.0000 on every document of 400 rows or fewer (19 of 19 runs each), and on
`large_narrow` in advanced mode (6 of 6). In **simple** mode on `large_narrow` it returned all
800 rows on **6 of 13** runs, and 43 to 201 rows on the other 7, each `COMPLETED` and each
carrying `extraction_rows_below_ocr_estimate` — so the truncation is flagged, not silent. That
is per-document recall 0.672 on `large_narrow`, against 5 of 13 complete on v0.6.14 and 3 of 13
on v0.6.13; one draw per cell, so read the difference as the variability of a bimodal
behaviour rather than as a release effect. Sonnet 5 `:1m` shows the same shape at the same
rate (7 short runs of 13, 43–141 rows, per-document recall 0.664), and Claude Haiku 5.5 a
milder one (3 short of 13 on `large_narrow`, per-document recall 0.857, plus one short run each
on `wide_400` and `manylists_400`). Two of Haiku 5.5's short runs, both `force-on`, returned
**0 rows**, flagged as `extraction_incomplete`.

※ ⚠️ **Do not read Sonnet 5.5's row as "cheap and perfectly accurate". Its mean recall hides
a bimodal failure, and its cell accuracy is computed on the rows it chose to return.** 14 of
its 133 runs lose most of the list, every one of them on a 400-row document and every one in
simple mode
([#1494](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1494)):

| rows returned of 400 | runs | documents | cells compared per run | what the run reports |
|---|---:|---|---:|---|
| **2** | 1 | `med_narrow` | 0 | `extraction_list_field_not_a_list` and `extraction_validation_failed` |
| **10** | 5 | `med_narrow` (3), `manylists_400` (2) | 20 | `extraction_rows_below_ocr_estimate` on 4; **nothing** on the Textract LAYOUT run on `manylists_400` |
| **12** | 5 | `med_narrow` (4), `manylists_400` (1) | 24 | `extraction_rows_below_ocr_estimate` |
| **20** | 3 | `manylists_400` (2), `med_narrow` (1) | 40 | `extraction_rows_below_ocr_estimate` |

So "cell accuracy 1.0000" on those runs means **100% correct on the 10 to 20 rows it returned
out of 400**. Per-document recall is **0.5395 on `med_narrow` (8,196 cells) and 0.7463 on
`manylists_400` (11,344)**, against 1.0000 on every other document, including `wide_400` and
the 800-row one (19 of 19 runs complete on each). On a 400-row list this model is the
**worst** arm in the table. Against the v0.6.14 edition (15 short runs of 133; 0.7413 /
0.8974 / 0.5947 on `med_narrow` / `wide_400` / `manylists_400`) the count is about the same and
the documents it falls on moved again, which is what a bimodal behaviour measured one draw
per cell looks like.

**Detection still has the structural gap.** 13 of the 14 short runs carry an `error`- or
`warning`-severity completeness issue. What stays silent is **one 10-row run on
`manylists_400` under Textract LAYOUT**, which emits no Markdown tables: there is no
exact-width table to check a row count against, and 10 returned rows is under the 30-row
floor below which even `extraction_row_count_unverified` does not fire. A short list on a
document without matching tables is reported by nothing.

**Recommendation: do not select Claude Sonnet 5.5 for list extraction on documents of a few
hundred rows until #1494 is understood.** It is sound on the smaller documents and on the
800-row one. Three further properties of the model make its remaining columns non-comparable,
independent of the above:

- It **rejects a forced `toolChoice`**, so Schema Enforcement falls back to the prose schema and
  `extraction.forced_tool` is recorded as skipped (0 attempts on this grid). Any `forcing` or
  `enforcement` comparison involving this model measures the prose path whatever the knob
  says.
- It rejects `temperature`/`top_p`/`top_k`; the accelerator strips them for this model id, so
  this is invisible here but will fail a call made by any other route.
- **1M is its default window with no `:1m` id**, which makes the derived agentic shard budget
  578,400 tokens against Sonnet 5's 18,400. Wide shards defeat prompt caching, so its cost per
  document is not comparable with Sonnet 5's on the agentic path unless
  `extraction.agentic.shard_token_budget` is pinned.

† No cost *ratio* is published for Haiku 5.5 — two-band pricing, see the header. Its dollar
figure is a lower bound.
◊ GPT-6 Astra's $141.45 is a lower bound — it moves to a long-context band above 272,000 input
tokens that `pricing.yaml` cannot express — so the one cost comparison drawn against it above
is a one-sided bound.
Sonnet 5 and Sonnet 5.5 are priced identically on input and output, so their $53.39 and
$55.51 compare directly: Sonnet 5.5 is 4% dearer over the grid and returns fewer cells (※).
`wall/doc` is the mean of each run's end-to-end `wall_s` (OCR, classification, extraction and
the confidence pass together), populated on all 133 rows of every arm. The arms ran in
parallel lanes on one stack within the same eight hours, with different lanes beside them, so
wall-clock carries their load; compare it within this table rather than with other sections.

**The cheap end does not fail, it silently under-returns**, which is the more dangerous shape:

| extraction model (`simplegrid`) | runs | completed | mean recall | mean cell accuracy | `cells_compared` | grid cost | % confidence leaves < 0.9 |
|---|---:|---:|---|---|---:|---|---|
| `simplegrid` control (Sonnet 4.6) | 63 | 63 | 1.0000 | 0.9996 | 39,690 | $31.47 | 0.010% |
| Amazon Nova Pro | 63 | **63** | **0.4959** | 0.9508 | 7,286 | $10.74 | 0.000% |
| Amazon Nova Lite | 63 | **63** | **0.5089** | 0.7546 | 9,346 | $8.30 | 0.356% |

Both Nova arms completed **every run with no error** and returned **about half the rows**.
Nova Pro's 0.9508 cell accuracy is computed over 7,286 cells against the control's 39,690 — it
is "95% accurate on the rows it chose to return", not 95% accurate. On the three documents of
100 rows or fewer both return every row but not every value: Nova Pro is at cell accuracy
0.941 on `small_narrow` and 1.000 on `longdesc_100`, Nova Lite at 0.876 on both. Above 100 rows
both return a fraction of the list — per-document mean recall from 0.000 to 0.444, and no
single run above recall 0.5 (200 of 400 rows, Nova Pro on `wide_400`; Nova Lite's best is 201
of 800) — `COMPLETED` every time. Nova Pro returned no row at all on any run of `med_narrow` or
`manylists_400`.

⚠️ **And the confidence signal does not catch it.** Nova Lite flags **0.356%** of its
confidence leaves and Nova Pro **none**, on arms that returned about half the rows. There is
no safety net in the model's own confidence here; the completeness signals in `extraction_*`
are what catch it. **Neither model is viable for list extraction above 100 rows, and neither is
accurate on values at 100**; their dollar figures can be priced only against this matrix's own
Sonnet 4.6 control ($31.47 over 39,690 cells), never against the seven-arm grid.

Two value statements follow from the seven-arm grid, both anchored to its own numbers and their
denominators.

**Claude Opus 5 is dominated by Opus 5.5 on this corpus.** The same completeness bar one
content-filter refusal, the same accuracy, essentially the same denominator — and 23% dearer
($107.68 against $87.51) and slower. There is no profile in this grid where Opus 5 is the better
pick.

**Claude Haiku 5.5 matches the default's per-cell accuracy and recall, and its cost cannot be
quoted.** At 0.9997 cell accuracy over 78,056 cells it is indistinguishable from Sonnet 5's
0.9997 over 73,820, and its recall is about a point higher (0.9665 against 0.9531) — both short
of the Opus arms for the same reason, simple-mode truncation on the 17-page document — but it
is the one Claude arm here that returned **no rows at all** on two runs. Its $27.05 is the
cheapest figure in the table and a **lower bound** (†), so no cost ratio for it appears in this
paper. Choose it for accuracy parity on the rows it does return, never on a quoted saving.

> ⚠️ **The v0.6.8 block below is superseded for the model *ranking*, and is retained only for
> its per-document-size detail.** Every swept model has a v0.6.16 row in the tables above, so
> for *which model to pick* read those, and §5.5 for the per-document breakdown on this release.
> What the v0.6.8 grid still carries is its separate simple-mode and advanced-mode tables per
> document.
>
> **Do not mix rows across the two generations.** They were produced on different releases and
> with a different evaluation comparator (`stickler-eval` 0.5.0 → 1.0.0 infers comparators per
> field), so a v0.6.8 accuracy is not like-for-like with a v0.6.16 one, and the dollars are from
> a different `pricing.yaml` and from before the table-tool change. Claude Opus 5.5, Claude Haiku
> 5.5 and Claude Sonnet 5.5 have no row below at all.
>
> ⚠️ **Where a per-document claim below disagrees with the v0.6.16 grid, the grid is the current
> result.** Finding 6 and the simple-mode table record GPT-6 Astra returning an **empty
> response** on the 800-row `large_narrow` document in every simple-mode cell. On v0.6.16 it
> returned all 800 rows on 11 of its 13 simple-mode runs there and 798 on the other two, with no
> empty response. Finding 6's other observation — amounts emitted as strings with enforcement
> off — is what the v0.6.16 grid still measures.

#### Seven-model grid from v0.6.8

| extraction model | runs | fails | recall (a failure counts 0) | cell acc (completed runs) | cost/doc | wall/doc | mean conf |
|---|---|---|---|---|---|---|---|
| **Nova Lite** | 133 | **32** | **0.379** | **0.535** | $0.162 | 559 s | 0.992 |
| **Nova Pro** (simple cells only, see note) | 63 | 0 | **0.482** | 0.96 on the rows it returns; 3 of 7 documents return **0 rows** | $0.174 | 143 s | 0.998 |
| Sonnet 4.6 (control) | 133 | 0 | 0.998 | 1.000 | $0.728 | 199 s | 0.995 |
| **Sonnet 5 (default)** | 133 | 0 | 0.977 | 0.999 | $0.920 | 222 s | 0.995 |
| Sonnet 5 `:1m` | 133 | 0 | 0.964 | 1.000 | $1.404 ⚠️ inflated, see finding 4 | 212 s | 0.994 |
| **Opus 5** | 133 | 0 | **0.993** | 1.000 | $1.291 | 284 s | 0.994 |
| **GPT-6 Astra** | 133 | 0 | 0.924 | **0.902** | $1.286 | 193 s | 0.995 |

The two core cells, which are what a customer actually chooses between:

**Simple mode** (Textract TABLES, separate confidence; 7 documents, 5 → 800 rows):

| model | 5 rows / 1 p | 100 / 3 p | 100 / 4 p (long text) | 400 / 9 p | 400 wide / 9 p | 400 in 4 lists / 9 p | **800 / 17 p** | cost/doc (mean) |
|---|---|---|---|---|---|---|---|---|
| Nova Lite | 1.00 · 1.00 | 1.00 · **0.88** | 1.00 · **0.88** | **0.00** | **0.25** · 0.39 | **0.00** | **0.25** · 0.63 | $0.169 |
| Nova Pro | 1.00 · 1.00 | 0.98 · 0.99 | 1.00 · 1.00 | **0.00** | **0.50** · 0.87 | **0.00** | **0.00** | $0.198 |
| Sonnet 4.6 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | **$0.537** |
| **Sonnet 5** | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | $0.721 |
| Sonnet 5 `:1m` | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | **0.05** · 1.00 | $0.795 ⚠️ inflated, see finding 4 |
| Opus 5 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | $0.885 |
| GPT-6 Astra | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | 1.00 · 1.00 | **0.00** (empty response) | $0.662 |

(each cell is `recall · cell accuracy`; a single value means both are equal)

**Advanced mode** (same OCR and confidence):

| model | 5 / 1 p | 100 / 3 p | 100 / 4 p | 400 / 9 p | 400 wide | 400 × 4 lists | 800 / 17 p | cost/doc (mean) |
|---|---|---|---|---|---|---|---|---|
| Nova Lite | 1.00 | **FAILED** | **FAILED** | **FAILED** | **FAILED** | **FAILED** | **FAILED** | — (6 of 7 fail) |
| Sonnet 4.6 | 1.00 · $0.09 | 1.00 · $0.38 | 1.00 · $0.62 | 1.00 · $1.43 | 1.00 · $1.91 | 1.00 · $1.38 | 1.00 · $2.72 | **$1.217** |
| **Sonnet 5** | 1.00 · $0.12 | 1.00 · $0.47 | 1.00 · $0.76 | 1.00 · $1.98 | 1.00 · $2.03 | 1.00 · $1.50 | 1.00 · $4.77 | $1.661 |
| Sonnet 5 `:1m` ⚠️ dollars inflated, see finding 4 | 1.00 · $0.06 | 1.00 · $0.66 | 1.00 · $1.29 | 1.00 · $3.89 | 1.00 · $4.76 | 1.00 · $2.76 | 1.00 · $4.10 | $2.504 ⚠️ |
| Opus 5 | 1.00 · $0.18 | 1.00 · $0.67 | 1.00 · $0.80 | 1.00 · $2.75 | 1.00 · $3.39 | 1.00 · $2.61 | 1.00 · $6.04 | $2.348 |
| GPT-6 Astra | 1.00 · $0.18 | 1.00 · $0.88 | 1.00 · $1.24 | 1.00 · $3.58 | 1.00 · $2.95 | 1.00 · $3.17 | 1.00 · $6.57 | $2.653 |

(recall and cell accuracy are 1.000 in every completed advanced run of every model; each cell is `recall · $/doc`)

**Findings**

1. **Every Claude model and Astra reach ceiling accuracy on the agentic path; they differ
   only in price.** Advanced mode returned every row with every value right — 4,410 cells
   compared per model — on Sonnet 4.6, Sonnet 5, Sonnet 5 `:1m`, Opus 5 and Astra, at
   $1.22 / $1.66 / $2.50 / $2.35 / $2.65 per document. Opus 5 costs 41% more than Sonnet 5
   for the same result; Astra **at least** 60% more, a bound rather than a ratio because
   its dollar figure is a lower bound (see the header). ⚠️ The `:1m` figure ($2.50) is inflated by the
   pricing defect described in finding 4 and is not the variant's price — `:1m` is billed
   at exactly plain Sonnet 5's rates. The other four carry no `:1m` premium, but this
   block's Sonnet 5 figures were priced at the Sonnet 5 rows as they stood before #1830 (1.5×
   the published rate, and 3× for `:1m`) and are not re-priced here, so every Opus 5 and Astra
   premium over Sonnet 5 in this block is understated.
2. **The cheap end is not usable on lists.** Nova Lite in simple mode returns every row of a
   5-row form and a 100-row statement (with 12% of values wrong) and **none** of a 400-row
   one — two of the three 400-row documents came back with 0 matching rows, `COMPLETED`. On
   the agentic path it fails 6 of 7 documents outright after **247 `invalid sequence as part
   of ToolUse` stream errors**, each retried as transient
   ([#895](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/895));
   its grid took 6 hours where the others took 2.5. **Nova Pro is a step up, not a solution:** on the simple-mode grid it is at or near
   1.000 on the three ≤100-row documents (0.98–1.00 recall, 0.985–1.000 accuracy) and
   returns **0 rows on three of the four documents over 100 rows** and half of the fourth —
   `COMPLETED` every time. Its full grid could not be completed: the advanced cells sat in
   Bedrock stream-error retries (`The system encountered an unexpected error during
   processing`, 105 transient errors in 2.5 hours) with 1 of 7 documents finishing in 28
   minutes, so the grid was stopped and re-run as a simple-mode-only `simplegrid` suite (63
   runs, all `COMPLETED`). Both Nova models are **simple-mode, ≤100-row** models on this
   evidence.
3. **Sonnet 4.6 is the best value in this grid, and Sonnet 5 buys nothing on these
   documents.** Both are at recall 1.000 / accuracy 1.000 on every simple and advanced
   core cell; Sonnet 5 costs **34% more** (simple) and **36% more** (advanced). Sonnet 5 is
   the shipped default for reasons outside this corpus (it is the model the product's
   prompts and tool schemas are tuned on, and #839's Payslip variance is a Sonnet-5-only
   behaviour on real forms), so this is not a recommendation to switch — it is the measured
   price of the default on transaction lists.
4. **The 1M-context variant buys capacity this corpus never needs.** Sonnet 5 `:1m`
   matched Sonnet 5's accuracy at every size that fits — and it *truncated* the 800-row
   document in simple mode (43 rows) where Sonnet 5 returned 800. Its window only helps a
   request that would otherwise be refused, and the v0.6.8 §3 showed the product refusing at
   25 pages regardless of model, so on this corpus there is no request it rescues. Choose it for
   documents between ~200K and ~1M tokens in a single section, and pair it with advanced
   mode.

   ⚠️ **The costs recorded for `:1m` in this edition's tables are inflated and should not
   be read as a price of the variant.** This edition ran before
   [#899](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/899)
   was fixed, when `pricing.yaml` charged a 2× input / 1.5× output premium on every `:1m`
   request. That premium does not exist on these models: the 1M context window is priced
   at the model's standard per-token rates, so `:1m` and plain Sonnet 5 are billed
   identically at every request size. The +10% (simple) / +51% (advanced) deltas this
   edition reported against plain Sonnet 5 are therefore not the price of the variant —
   what is left of the difference is token volume, not rate (in simple mode the `:1m` arm
   also truncated, so it did less work). The rows have not been re-run or repriced. Token
   volumes, accuracy, recall and timings are unaffected; only the dollar columns for
   `:1m` rows are.
5. **Opus 5 is the most complete model in the grid, by one run.** 0.993 grid recall against
   Sonnet 5's 0.977: the difference is that Opus 5 truncated one 400-row document once
   (`enforce-warn` / `wide_400`, 43 rows) where Sonnet 5 truncated the 800-row document
   three times under three OCR/format variants (the v0.6.8 §2, finding 2). Both are at cell accuracy
   1.000. At +23% (simple) / +41% (advanced) — understated, like every Opus 5 premium in this
   block (finding 1) — it is a price for consistency on long lists in simple mode, not for
   accuracy.
6. **GPT-6 Astra gets values wrong where the Claude models do not, and returns nothing on
   the 17-page document.** Grid cell accuracy **0.902**: with enforcement *off* Astra emits
   amounts as strings (`"0.00"`, `"-13.70"`) on every document, which the typed match
   rejects — turn coercion on and they pass, which is a real reason to keep
   `extraction.validation`/`coercion` at their defaults with this model. And in **every**
   simple-mode cell Astra returned an **empty response** on `large_narrow` (`raw_output: ""`,
   `parsing_succeeded: false`, an `extraction_incomplete` warning, status `COMPLETED`) — 8 of
   8 cells here and 5 of 5 repeats in the v0.6.8 §5.2. Its larger window is exactly what lets that
   request be *accepted*; Sonnet 5 refuses it or truncates it.

### 5.2 Is a premium model worth it?

Three premium questions, one method: hold everything but `extraction.model` fixed, choose the
documents by **page count** — page images, not OCR text, are what fill a request (~11,000
tokens per page at 300 DPI against ~600 of text) — and repeat every cell, so that "no" is a
reportable answer. All three suites ran on v0.6.16, on 2026-11-26.

| suite | the pair, and what it asks | runs | completed | mean recall | mean cell accuracy | `cells_compared` | suite cost |
|---|---|---:|---:|---|---|---:|---|
| `opus55value` | Opus 5.5 against Opus 5 — is the newer model cheaper for the same result? | 40 | **40** | **1.0000** | **1.0000** | 20,000 | $15.78 |
| `astravalue` | Sonnet 5 against GPT-6 Astra — does a larger window buy data? | 100 | **100** | 0.8728 | 0.9999 | 68,152 | $94.83 ◊ |
| `astracap` | both models at the 66-page / 3,200-row ceiling, 3 repeats | 18 | **12** | 0.6667 | 1.0000 | 76,800 | $33.33 ◊ |

⚠️ `astracap` ran at **3 repeats** per cell this edition, against its committed default of 2,
which the v0.6.14 edition used. Its run count and refusal count are therefore 18 and 6 here
against 12 and 4 there — the same refusal on every simple-mode draw at both releases.

Mean confidence over the premium study is 0.9905 on `opus55value`, 0.9882 on `astravalue` and
0.9811 on `astracap`, and almost nothing is scored low anywhere in it: **0 of 30,280**
confidence leaves fall below 0.9 on `opus55value`, **53 of 109,529** on `astravalue` and **0 of
115,107** on `astracap`. A review queue fed by a 0.9 threshold would see essentially nothing
from any of these arms — including, as the Astra columns below show, from the runs that
returned no usable row at all.

◊ Both Astra-bearing suite totals are **lower bounds** and carry no cost *ratio*, for the reason
given in the header. Where this section compares the two on cost it states two dollar figures
from the same suite and a **one-sided bound** over them; Astra's bias makes "Sonnet 5 is at
least X% less" safe.

⚠️ **`astracap`'s six incomplete runs are the measured outcome, not a failure of the run.** All
six are the 66-page `scale_3200.pdf` in a **simple-mode** cell — three repeats of Sonnet 5 and
three of Astra — refused as too long for one request, nothing attempted and nothing wrong
returned. Read the suite's 0.6667 mean recall with that in front of it: it is six deliberate
refusals averaged in with twelve runs that did execute, every one of which returned 3,200 of
3,200 rows.

⚠️ **The first repeat of a cell pays for the prompt cache, and in these suites that is often
visible.** Each cell's five (or three) repeats run back to back on one document; the first
writes the cache and the rest read it, so the first is frequently the dearest run — Astra's
first `astracap` advanced run cost $4.26 against $2.10–2.11 for the next two. Means below
include the first run; where a comparison depends on it, the warm repeats are stated too.

#### Opus 5.5 compared with Opus 5

The comparator is Opus 5 rather than the shipped default because the claim under test names Opus
5: cheaper input and output ($4/$20 per 1M against $5/$25), a cache read at 0.05× input where
every other model here is 0.1×, and fewer tokens for the same task. Those three compound, and the
rate card predicts about −20%. Those are the `global.` rates, which both models' `us.` rows
carried when this study ran, so its figures compare the two at one band. Both `us.` rows now carry
the regional band, 1.1× the global one
([#2812](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2812),
[#2852](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2852)),
so a new run keeps the 0.8× ratio and its absolute costs are 10% higher.
The suite is **two documents** — `small_narrow` (3 pp / 100 rows)
and `med_narrow` (9 pp / 400 rows) — × two modes × two models × 5 repeats. The two larger
documents `astravalue` uses are deliberately absent: Opus 5 and Opus 5.5 share one window and one
sizing budget, so in simple mode both arms would be refused on both documents.

| arm | 3 pp / 100 rows | 9 pp / 400 rows | `cells_compared` | arm cost |
|---|---|---|---:|---|
| Opus 5 · simple | 1.0000 · 1.0000 · $0.26 | 1.0000 · 1.0000 · $0.96 | 5,000 | $6.08 |
| **Opus 5.5 · simple** | 1.0000 · 1.0000 · **$0.23** | 1.0000 · 1.0000 · **$0.82** | 5,000 | **$5.23** |
| Opus 5 · advanced | 1.0000 · 1.0000 · $0.14 | 1.0000 · 1.0000 · $0.35 | 5,000 | $2.48 |
| **Opus 5.5 · advanced** | 1.0000 · 1.0000 · **$0.11** | 1.0000 · 1.0000 · **$0.29** | 5,000 | **$1.99** |

(each document column: `recall · cell accuracy · cost/doc`, means of 5. `cells_compared` and
`arm cost` are totals over that arm's 10 runs)

**Quality is a tie at the ceiling, on identical denominators.** All 40 runs reached `COMPLETED`,
every one returned every row, and every returned value was right: recall 1.0000 and cell
accuracy 1.0000 over **10,000 cells compared per model**. So the pair reduces to price, and both
models are flat-rate: **$7.22 against $8.56 over the same 10,000 cells — 16% less** (v0.6.14: 13%
less; v0.6.13: 6%; v0.6.12: 10%). On the warm repeats alone (the second to fifth of each cell)
it is $5.59 against $6.56, 15% less, so the first-run cache write does not drive the result.

**The saving lands in both modes, and in advanced mode it reaches the rate card's prediction.**
Simple mode is $5.23 against $6.08, **14% less**; advanced mode is $1.99 against $2.48, **20%
less**. Across the last three editions advanced mode has measured under 1%, 11% and 20% less, so
the advanced figure is noisy at n=5 and has not settled. Both arms' advanced cells now cost well
under half their simple cells on these table documents, for the reason the header gives. The
whole-grid figure in §5.1 (19% less) includes the 17-page document, where simple mode dominates
the bill.

On wall-clock the 9-page document favours Opus 5 in simple mode (361 s against 414 s) and Opus
5.5 in advanced (88 s against 143 s), means of 5. The suite ran in a parallel lane, so wall-clock
here carries load and does not settle which is faster; the cost and accuracy figures are
unaffected by load.

Both arms ran at the same `reasoning_effort`, `low`: no cell names the axis, so all four inherit
`default_cell`'s value, and `rows[].resolved.reasoning_effort` is `low` on all 40 rows of
`opus55value/summary.json` (and on all 133 rows of each `coresynth` Opus arm in §5.1). The
pair is therefore matched on effort, and the models' own defaults (`medium` for Opus 5.5 and
`high` for Opus 5, per the model cards) do not apply. `low` is also the shipped extraction
default, so this is the comparison a user who changes only the model gets.

#### Sonnet 5 compared with GPT-6 Astra: does the larger context window extract more?

Four documents chosen so that the window is the variable. `small_narrow` (3 pp) and
`med_narrow` (9 pp) fit both models; `large_narrow` (17 pp, about 92,000 tokens on Sonnet 5 by its image rule) is the first
document Sonnet 5 cannot reliably extract whole in one request; `dense_250` (26 pp, 8 columns, 4
interleaved lists, OCR noise) is the hardest. The documents were chosen when every page
image was estimated at about 11,220 tokens, which made `large_narrow` and `dense_250` look
too large for Sonnet 5's window; by the per-family rules both fit it
([Is a premium model worth it?](index.md#is-a-premium-model-worth-it)), which the results
below bear out. 5 repeats per
cell, 100 runs, **100 completed**.

| cell | 3 pp / 100 rows | 9 pp / 400 rows | **17 pp / 800 rows** | **26 pp / 250 rows, dense** |
|---|---|---|---|---|
| Sonnet 5 · simple | 1.0000 · 1.0000 · $0.15 (1,000) | 1.0000 · 1.0000 · $0.53 (4,000) | **0.4567** · 1.0000 · $0.92 (3,654) | 1.0000 · 1.0000 · $1.12 (2,500) |
| Astra · simple | 1.0000 · 1.0000 · $0.35 (1,000) | 1.0000 · 1.0000 · $1.14 (4,000) | **1.0000** · 1.0000 · $2.53 (8,000) | **0.0000** · *not scored* · $1.32 (0) |
| `global.` Astra · simple | 1.0000 · 1.0000 · $0.25 (1,000) | 1.0000 · 1.0000 · $0.86 (4,000) | **0.9998** · 1.0000 · $2.00 (7,998) | **0.0000** · *not scored* · $1.02 (0) |
| **Sonnet 5 · advanced** | 1.0000 · 1.0000 · $0.09 (1,000) | 1.0000 · 1.0000 · $0.25 (4,000) | **1.0000 · 1.0000 · $0.47** (8,000) | **1.0000 · 0.9988 · $1.18** (2,500) |
| Astra · advanced | 1.0000 · 1.0000 · $0.14 (1,000) | 1.0000 · 1.0000 · $0.37 (4,000) | 1.0000 · 1.0000 · $0.72 (8,000) | 1.0000 · 0.9996 · $3.55 (2,500) |

(each cell: `recall · cell accuracy · cost/doc`, means of 5, with that cell's `cells_compared` in
parentheses. *not scored* means no row matched a truth key, so there was no cell to grade)

**Verdict: still no.** Read it column by column.

- **Where both models fit (3 and 9 pages)** both are at ceiling, and Astra costs more in every
  cell.
- **On the 17-page document the window buys data in simple mode.** Astra returns all 800 rows
  on **9 of its 10** simple runs across the two endpoints and 799 on the tenth (v0.6.14: 10 of
  10). Sonnet 5 returned all 800 rows on **2 of 5** runs and 43, 43 and 141 on the other three
  (v0.6.14: 4 of 5), and each short run carries `extraction_rows_below_ocr_estimate`, so it is
  flagged rather than silent. In advanced mode Sonnet 5 returns all 800 on 5 of 5 for $0.47, under
  a fifth of Astra's simple-mode price.
- **On the 26-page document the window buys nothing, and it fails without a usable signal.**
  Sonnet 5 in simple mode returns all 250 rows in 5 of 5 at cell accuracy 1.0000 over 2,500
  cells. Astra returns **no row that matches a truth key** — 0 of 250, no cell scored, status
  `COMPLETED` — on both the `us.` and the `global.` endpoint, 5 of 5 each, as in the v0.6.13
  and v0.6.14 editions. The run carries **757 confidence leaves, exactly the count the complete
  runs carry**, mean confidence 0.99 and coverage 1.000. Its one processing issue is
  `extraction_row_count_unverified`, and ⚠️ **that is not a detection**: the same `info` issue
  appears on all ten Sonnet 5 `dense_250` runs, which returned every row, because this
  document's 8-column tables do not match the item schema's width. Nothing distinguishes the
  empty Astra result from a complete one.
- **Advanced Sonnet 5 does the job on all four documents** — recall 1.0000 everywhere, cell
  accuracy 1.0000 on three and 0.9988 on `dense_250` (Astra advanced 0.9996 there) — and it is
  the cheapest arm that does. Over the two advanced arms' identical **15,500 cells** it is
  **$9.97 against Astra's $23.90, at least 58% less**. The accuracy gained per extra dollar is
  zero in every cell but `dense_250`, where Astra's advanced arm is 0.0008 more accurate for
  three times the price.

**What Astra is measurably good at here:** a complete 800-row list in *simple* mode more often
than Sonnet 5, a `global.` endpoint that cost less than `us.` on the same documents ($20.65
against $26.69 over about 13,000 cells, most of it the `us.` arm's first repeats; $16.51
against $17.57 on the warm repeats), and implicit prompt caching with no `<<CACHEPOINT>>`
markers. What it is not, on this evidence, is a reason to pay for extraction that advanced mode
already gets right at a fraction of the price.

#### Largest document tested: 66 pages, 3,200 rows

| cell | repeats 0 · 1 · 2 (`recall · cell accuracy`) | conf coverage | `cells_compared` (total) | $/doc |
|---|---|---|---:|---|
| Sonnet 5 · simple | **FAILED** ×3 (too long) | — | 0 | $1.06 |
| Astra · simple | **FAILED** ×3 (too long) | — | 0 | $1.05 |
| **Sonnet 5 · advanced, default shards** | **1.0000 · 1.0000** ×3 | **0.9997 · 1.000 · 1.000** | 19,200 | **$2.15 · $1.68 · $1.67** |
| Astra · advanced, default shards | 1.0000 · 1.0000 ×3 | 1.000 ×3 | 19,200 | $4.26 · $2.11 · $2.10 |
| Sonnet 5 · advanced, 25-page "wide" shards | 1.0000 · 1.0000 ×3 | **0.995 ×3** | 19,200 | $2.11 · $1.70 · $1.70 |
| Astra · advanced, 25-page "wide" shards | 1.0000 · 1.0000 ×3 | 0.9994 ×3 | 19,200 | $3.45 · $2.03 · $2.03 |

Three results, in the order they matter.

**Simple mode refuses at this size, and refusing is the right behaviour.** All six simple-mode
runs are turned away up front as too long for one request — on Astra as on Sonnet 5. By each
family's image rule the request is about 306,000 tokens on Sonnet 5, over its window, and about
284,000 on Astra, well inside its 1,050,000, so Astra's refusal is not its token window; the
request byte limit is the likelier cause, and it was not re-measured. Nothing is attempted and nothing wrong is returned: the whole $1.05
is the OCR and classification that preceded the refusal.

**Both models hold the ceiling on the agentic path at default shards:** 3,200 of 3,200 rows at
cell accuracy 1.0000 with essentially every row confidence-scored, on all six runs. Sonnet 5
costs **$1.67–2.15** against Astra's **$2.10–4.26** on the same document; on the means ($1.83
against $2.83) Sonnet 5 is **at least 35% less**, and on the two warm repeats of each at least
20% less — bounds, not ratios. At the ceiling the premium model buys nothing and costs more.
Both advanced arms cost about half what they did on v0.6.14 ($3.76–4.20 for Sonnet 5 there,
re-priced), which is the table-tool change in the header.

**The 25-page "wide" shard buys nothing on Sonnet 5.** It costs the same as the default shard
($1.70–2.11 against $1.67–2.15) and leaves 0.5% of the rows without confidence on 3 of 3 runs
(`assessment_incomplete`), where the default shard scores 99.97–100%. **Leave `shard_pages` at
its default on Sonnet 5.** On Astra the wide shard remains the cheaper Astra configuration
($2.03–3.45 against $2.10–4.26) at 99.94% coverage, and on the means is dearer than default-shard
Sonnet 5 ($2.51 against $1.83).

### 5.3 Classification model

At v0.6.7 Nova 2 Lite over-split every document 2–3×, which made Claude Haiku 4.5 the
better classifier on that release. That was a prompt defect, fixed in #817, and the axis has
been measured with the fixed prompt ever since. On v0.6.16 the axis is **Nova 2 Lite · Claude
Haiku 5.5 · Claude Sonnet 5**, each over the full 19-cell × 7-document `coresynth` grid at the
control extraction model (Sonnet 4.6), 133 runs per arm, with one section the truth for every
document.

| classification model | runs | completed | sections correct | mean recall | mean cell accuracy | `cells_compared` | classification $/doc | total $/doc | grid cost |
|---|---:|---:|---:|---|---|---:|---|---|---|
| **Nova 2 Lite** *(shipped default)* | 133 | **133** | 131 / 133 | **1.0000** | 0.9998 | 83,790 | **$0.0069** | **$0.587** | **$78.05** |
| Claude Haiku 5.5 | 133 | **133** | **133 / 133** | **1.0000** | 0.9997 | 83,790 | $0.0083 † | $0.587 † | $78.08 † |
| Claude Sonnet 5 | 133 | **133** | **133 / 133** | **1.0000** | 0.9997 | 83,790 | $0.1268 | $0.717 | $95.33 |

† Haiku 5.5's dollar figures are **lower bounds** — banded pricing, see the header.

**All three arms are graded on the identical 83,790 cells and complete every run**, so these rows
need no denominator caveat and the differences between them are as small as they look.

**Guidance: keep Nova 2 Lite. Upgrading the classification model buys nothing measurable.** The
classifier is at its ceiling on this corpus: the boundary is right on 133 of 133 runs under
Haiku 5.5 and Sonnet 5, and on **131 of 133 under the default**, which split `manylists_400` in
two on two cells (`split-llm` and the LAYOUT simple cell). Across the three editions that
measured this axis each arm has missed 0–2 boundaries in 133 per edition — the default 0, 1
and 2, Sonnet 5 2, 0 and 0 — which is one classifier draw in about a hundred, and the default's
two misses here returned every row. Downstream recall is 1.0000 in all three and cell accuracy
differs in the fourth decimal.

What the upgrade does change is the bill. Sonnet 5's classification phase costs **$0.1268 per
document against the default's $0.0069 — 18×** — which lifts the whole-grid cost from **$78.05 to
$95.33, 22% more**: classification is about a sixth of the Sonnet 5 arm's per-document bill
against about 1% of the default's. Haiku 5.5's grid is within $0.03 of the default's, although
its classification phase is about $0.19 higher over the grid; the rest is draw-to-draw variation
in the other phases.

The one boundary shape the default still gets wrong — a reprinted running header, §7 — is not a
model problem either (§7's boundary table is Nova 2 Lite; the v0.6.7 probe measured Haiku 4.5 and
Sonnet 5 failing the same shape). Where classifiers *do* differ is the confidence score they emit:
the v0.6.7 [classification-confidence study](studies/classification-confidence.md) measured Haiku
4.5's calibration separation at 0.207 against Nova 2 Lite's 0.044 on DocSplit-Poly-Seq, and §5.6
re-measures Nova 2 Lite on that corpus at the shipped default — so if you *act* on
classification confidence, read that study. Haiku 4.5 itself is not in the sweep;
`--set classification_model=haiku45` reproduces it on demand.

### 5.4 Confidence model

Re-measured in full on v0.6.16 — the whole 19-cell × 7-document `coresynth` grid, 133 runs per
model, extraction held at the control (Sonnet 4.6):

| confidence model | runs | completed | mean recall | mean cell accuracy | `cells_compared` | mean confidence | leaves below 0.9 | coverage | assessment $/doc | total $/doc | grid cost | wall |
|---|---:|---:|---|---|---:|---|---|---|---|---|---|---|
| **Nova Lite** *(shipped default)* | 133 | **133** | 1.0000 | 0.9997 | 83,790 | 0.9918 | **~6** of 119,951 | **1.0000** | **$0.098** | **$0.580** | **$77.08** | 165 s |
| Nova 2 Lite | 133 | **133** | 1.0000 | 0.9998 | 83,790 | 0.9952 | ~**6** of 118,479 | 0.9954 | $0.210 | $0.699 | $92.97 | 264 s |
| Claude Sonnet 5 | 133 | **133** | 1.0000 | 0.9998 | 83,790 | 0.9729 | ~**631** of 119,969 | **1.0000** | $0.630 | $1.109 | **$147.51** | **133 s** |

**All three arms completed every run on the identical 83,790 cells at identical recall and
essentially identical cell accuracy**, so on this corpus the confidence model changes nothing
about what is extracted; the columns that differ are the score itself, its coverage, its cost
and its wall-clock. The low-confidence column is given as a **count of leaves** rather than a
share, because the counts are what decides whether a review queue is worth having.

⚠️ **Confidence *discrimination* cannot be measured on this corpus, so no AUROC column is
published.** The extraction is too accurate for it: across ~78,400–79,400 calibration
observations per arm there are only **33 to 38 errors — an error rate of about 0.05%**, every
one of them on the Bedrock-LLM OCR cell — and `calibration_reliable` is **true on only 18 of
126 scored runs** in both Nova arms and 36 of 126 in the Sonnet 5 arm. On every reliable Nova
run the AUROC is undefined, because the run has no error to rank; Sonnet 5 reports one on three
runs, at unbinned AUROC 0.80, 1.00 and 0.79, over 6, 21 and 6 errors. Three runs and 33 errors
do not support a conclusion about confidence quality. **On this corpus the choice rests on
cost, coverage and threshold behaviour.**

**Guidance: keep Nova Lite.** The default is the cheapest at **$0.580 per document**, its
coverage is full (two runs left one row of 800 unscored), and nothing measurable here
distinguishes its confidence *quality* from the alternatives'. **Nova 2 Lite is worse on the three
columns the choice turns on this edition**, with cell accuracy level: +21% over the grid ($92.97 against $77.08), slower (264 s
against 165 s), and it left **6–36% of the rows unscored on five simple-mode `large_narrow`
runs** (`assessment_incomplete`), where the default left at most one. On v0.6.14 it was the
faster arm, so its wall-clock is not stable enough to choose it on.

**Sonnet 5 as the confidence model is not an accuracy upgrade. It is a far more conservative
scorer, and that is the whole of what it buys.** It scores about **631 of 119,969** leaves below
0.9, against about 6 for either Nova arm, for **$147.51 against $77.08** over the same grid,
1.91×, almost all of it in the assessment phase ($0.630 per document against $0.098). That is
about the 638 it flagged in the v0.6.14 edition on the same grid. Choose the confidence model and
the review threshold together: on either Nova arm a 0.9 threshold is close to inert on this
corpus, and on Sonnet 5 it is the one setting that actually populates the confidence-alerts
filter.

**Whether that conservatism is worth paying for depends on whether your corpus has anything wrong
in it**, and the one grid cell that does is Bedrock-LLM OCR (`core-llm-simple-sep`, 7 runs per
arm), where about 0.4% of cells are wrong:

| confidence model | cell accuracy on that cell | `cells_compared` | mean confidence on that cell | leaves below 0.9 |
|---|---|---:|---|---|
| Nova Lite *(default)* | 0.9952 | 4,410 | 0.9960 | **~3** of 6,667 |
| Nova 2 Lite | 0.9960 | 4,410 | 0.9986 | **~3** of 6,667 |
| **Claude Sonnet 5** | 0.9958 | 4,410 | **0.9575** | **~132** of 6,669 |

Two things follow, and they point in opposite directions. **The two cheap confidence models are
nearly blind here**: with about 0.4% of cells wrong they score that cell at 0.996–0.999 and flag
about 3 leaves, so a review queue fed by them would have caught almost none of the corrupted
identifiers. **Sonnet 5 does see them** — about 132 of 6,669 leaves on that cell, about 2% of
its leaves there against about 0.4% on the rest of the grid. That is the right direction, the
same as in the v0.6.13 and v0.6.14 editions (155 and 173 leaves there), and it is the only
positive evidence in this edition that any of the three scores wrongness rather than just
scoring low. It does not establish that the flagged leaves are the wrong ones; that needs a
per-leaf join this cell's sample is too small to carry. Most of what Sonnet 5 flags (about 498
of 631 leaves) is on cells with no wrong value at all.

So: **Nova Lite is right where the extraction is trustworthy and the score is for after-the-fact
triage.** If the score gates human review *and* the corpus produces wrong values, Sonnet 5 is the
only confidence model in this grid that measurably lowered its score on them, at several times
the assessment cost. Measure the separation on your own error-bearing sample before paying that.

### 5.5 Recommendations by document profile

**The headline of this edition's model axis is the same as the last three: on a large document
the *mode* matters more than the model.** Measured on `large_narrow` (800 rows of ground truth,
17 pages), **all seven `coresynth` arms return 800 of 800 rows in advanced mode** — 6 of 6 runs
each, recall 1.0000 and cell accuracy 1.0000 over 9,600 cells per arm. In the thirteen
simple-mode cells the same seven split into two groups, and the shipped default is in the wrong
one:

| arm | simple mode (13 cells) | advanced mode (6 cells) |
|---|---|---|
| **Claude Opus 5.5** | 13/13 completed, **800 / 800 on all 13 (1.0000)**, 20,800 cells, acc 1.0000, 741 s | 6/6, 800/800, 9,600 cells, acc 1.0000, 203 s |
| Claude Opus 5 | 13/13 completed, **800 / 800 on all 13 (1.0000)**, 20,800 cells, acc 1.0000, 1,095 s | 6/6, 800/800, 9,600 cells, acc 1.0000, 144 s |
| Claude Sonnet 5.5 | 13/13 completed, **800 / 800 on all 13 (1.0000)**, 20,800 cells, acc 1.0000, 646 s | 6/6, 800/800, 9,600 cells, acc 1.0000, 205 s |
| GPT-6 Astra | 13/13 completed, 800 on 11 and 798 on 2 (0.9996), 20,792 cells, acc 0.9614 | 6/6, 800/800, 9,600 cells, acc 1.0000 |
| Claude Haiku 5.5 | 13/13 "succeeded", 800 on 10, 0–141 on 3 (0.7916), 16,466 cells, acc 0.9988 | 6/6, 800/800, 9,600 cells, acc 1.0000 |
| **Claude Sonnet 5** *(shipped default)* | 13/13 "succeeded", **800 on 6, 43–201 on 7 (0.5207)**, 10,830 cells, acc 0.9990 | 6/6, 800/800, 9,600 cells, acc 1.0000, 287 s |
| Claude Sonnet 5 `:1m` | 13/13 "succeeded", 800 on 6, 43–141 on 7 (0.5093), 10,594 cells, acc 0.9988 | 6/6, 800/800, 9,600 cells, acc 1.0000 |

(the two Nova arms are not in this table: they ran the smaller `simplegrid` matrix and neither
finishes the agentic path, #895 — see §5.1. Wall-clock is given where it informs a choice.
Astra's simple-mode accuracy of 0.9614 is its `enforce-off` cell, §5.1)

⚠️ **The arms at the bottom do not fail on this document — they truncate, and report success.**
Sonnet 5 and `:1m` return 43 to 201 rows on 7 of their 13 simple-mode runs each and Haiku 5.5 0
to 141 on 3, each `COMPLETED`, and the `cell_accuracy` column stays at 0.999 **because it is
computed on the rows they did return** — the denominators are 10,594 to 16,466 cells against the
complete arms' 20,800. The truncated runs do carry `extraction_rows_below_ocr_estimate` (or, for
Haiku 5.5's empty run, `extraction_incomplete`), so a deployment reading processing issues sees
them; one reading status does not. **Rank by completeness, never by completion rate, and never by
an accuracy figure without its denominator.**

With that in front of it, the per-profile answer. "Cheapest arm at ceiling" means the cheapest arm
that reaches recall 1.0000 *and* cell accuracy 1.0000 on that profile's documents, on a
denominator stated in the same cell, among arms whose cost can be quoted.

| Document profile | Cheapest arm at ceiling | Mode | Measured basis | Notes |
|---|---|---|---|---|
| One-page statement, 5 rows (`tiny_form`) | **any model, Nova Lite included** | simple | `tiny_form`: all seven `coresynth` arms 19/19 at recall 1.0000, and cell accuracy 1.0000 over 190 cells for every arm but Astra (0.9737, its `enforce-off` cell); both Nova arms 9/9 at 1.0000 / 1.0000 over 90 cells on the `simplegrid` matrix | `tiny_form` is a generated 5-row bank statement, not a form. Nova Lite at $0.013/doc and the default at $0.035/doc produce the same result on it. For models on real invoices, see [Extraction model](../benchmark-guidance/extraction.md#extraction-model) |
| Statements ≤ ~100 rows / ≤ 4 pages | **the shipped default** (Sonnet 5) | simple | `small_narrow` and `longdesc_100`: Sonnet 5 at recall 1.0000, cell accuracy 1.0000 over **3,800 cells each**, $0.13 and $0.21/doc. Every Claude arm and Astra are at recall 1.0000 here bar Opus 5.5's one content-filter refusal (§5.1) | **Not** the cheap end: Nova Lite and Nova Pro return every row and get up to 12% of values wrong (§5.1). Haiku 5.5 and Sonnet 5.5 are also at 1.0000 / 1.0000 over 3,800 cells each; Haiku 5.5's cost cannot be quoted as a saving, and Sonnet 5.5 is unsafe one size up |
| Statements ~400 rows / ~9 pages | **the shipped default** | simple, or advanced | `med_narrow`, `wide_400`, `manylists_400`: Sonnet 5 19/19 each at recall 1.0000 over 15,200 cells, cell accuracy 0.9994–0.9998, $0.47–0.67/doc. Opus 5.5 is 1.0000 / 1.0000 over the same 15,200 at $0.70–0.93/doc | ⚠️ **Do not use Claude Sonnet 5.5 here** — recall 0.54–0.75 on two of the three documents, one short run unreported (§5.1, [#1494](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1494)). Haiku 5.5 dips to 0.95–0.96 on `wide_400` and `manylists_400`. Advanced mode costs about half of simple mode here (§4) |
| **Statements ~800 rows / ~17 pages** | **any model — but in `advanced` mode** | **advanced** | `large_narrow`: all seven arms 6/6 at 800/800 rows, 9,600 cells, accuracy 1.0000 in advanced; three of the seven fall well short in simple | **This is the configuration decision, not a model decision.** In simple mode the default returned the whole list on 6 of 13 runs |
| 1,000+ rows / 25–66 pages | **the shipped default, advanced, at `shard_pages: default`** | **advanced** | `astracap` on 3,200 rows / 66 pages: Sonnet 5 3/3 at recall 1.0000, cell accuracy 1.0000 over 19,200 cells and ≥ 99.97% confidence coverage, for **$1.67–2.15 against Astra's $2.10–4.26** per document. §3's `scaling` series holds 1.000 / 1.000 with full coverage through the same ceiling at the control model | Simple mode **refuses** at 66 pages, and at 25–33 pages returns every row with **8–77% unscored** across three draws (§3). The 25-page wide shard on Sonnet 5 costs the same as the default shard and leaves 0.5% unscored (§5.2) |

**Where a premium model is actually required: nowhere in this corpus, once advanced mode is set.**
The one thing the premium end buys is a complete 800-row list in *simple* mode, where Opus 5.5,
Opus 5 and Sonnet 5.5 reach 1.0000 on 13 of 13 — and advanced mode gets all seven arms there at
9,600 cells and accuracy 1.0000, for less than simple mode costs. If simple mode is a hard
constraint on a document that size, **Opus 5.5 is the arm to pick**: complete and exact on every
document in the grid but for one content-filter refusal, cheaper and faster than Opus 5 on that
document (741 s against 1,095 s), where Sonnet 5.5 is complete at 800 rows but unusable at 400.

**Over the grid as a whole the answers are two, and they differ by 64%.** **Claude Opus 5.5 is
exact on every row it returned and complete on 132 of 133 runs** — cell accuracy 1.0000 over
**83,718 cells**, recall 0.9973 — for **$87.51**, which is **at least 38% below GPT-6 Astra's
$141.45** (a bound, because Astra's figure is a lower bound) and **64% above the shipped default's
$53.39**. Claude Opus 5 is complete and exact on all 133, over 83,790 cells, for $107.68. The
default over the same grid reaches recall 0.9531 over 73,820 cells, all of the gap being simple
mode on the 17-page document.

So, plainly. **Keep the shipped default and turn on advanced mode for documents above ~400 rows**
is right on cost — on table documents it is now the cheaper mode as well as the complete one —
and it is what the per-profile table recommends everywhere. **Pay 64% more for Opus 5.5** where a
complete, exactly-correct list in either mode is worth it — it is the cheaper of the two arms in
this edition that deliver one, and the other (Opus 5) costs 23% more. Nothing above those two is
worth buying: the most expensive arm in the sweep is beaten on cell accuracy by one costing at
least 38% less.

**Documents whose values have to be worked out rather than read off a table follow a different
rule** (§2d, measured on a later development build). Where a value is counted under a rule
stated elsewhere in the document, read off a chart or drawing, or decoded with the document's
own terminology, **keep simple mode**: on ExtractBench Pro it scored 55.2 and 51.5 mean value F1
against advanced mode's 36.5 and 36.4 at about the same cost, because advanced mode's shards
each see only five pages and the 12,000-token single-agent default keeps only short sections
whole. Switch a document to advanced mode when simple mode flags it `extraction_incomplete`:
on the three such documents advanced mode scored 23.8 to 65.1 where simple mode returned
almost nothing. Leave the correction pass off unless your own measurement shows it pays: it
added 3.0 ± 3.1 points for 28% more cost. No arm is near a ceiling on this set, and the
long single-page charts score 0 in every mode (§2d), so none of these is a configuration that
extracts such documents reliably.

### 5.6 Classification granularity, modality and strategy

**This is the third measurement of these settings**, after the v0.6.13 and v0.6.14 editions'.
`benchmarks/harness/run_classification_bench.py --variants` ran seven named combinations on the
first 20 packets of `DocSplit-Poly-Seq` (RVL-CDIP-derived, 13 classes, 298 pages, 5–20 pages per
packet), with Nova 2 Lite — the shipped classification default — on every call and `topk` class
confidence (3 candidates). One run per variant per packet, 140 document runs, on 2026-11-28, on
the same v0.6.16 stack. The scores are classification scores; the pipeline runs on to
extraction, which matters only where an extraction failure takes a document out of the scored
set.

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

1. **🚨 Simple mode still reports `COMPLETED` on a truncated list, and one shape of it is
   reported by nothing (P0, re-measured).** #843 made the common case *visible*:
   `extraction_rows_below_ocr_estimate` is on all seven of the shipped default's truncated
   simple-mode runs on the 17-page document (§5.5), `extraction_incomplete` on the runs that
   return no rows at all, and `extraction_list_field_not_a_list` catches the prose-refusal
   shape (§5.1). Neither makes it *terminal* by default — that is
   `extraction.row_shortfall_action: fail`, which §3 explains is opt-in for a reason. What is
   still **silent** is a list truncated below 30 rows on a document with no exact-width OCR
   table — Sonnet 5.5's 10-row Textract LAYOUT run on `manylists_400` (§5.1) — because both row
   checks and the `extraction_row_count_unverified` report sit behind the same 30-row floor. A
   floor on the *expected* rows rather than the *returned* rows would close it.
2. **In simple mode at 25–33 pages the confidence pass still leaves rows unscored (P1,
   re-measured over three draws).** §3 measures **8–12% unscored at 1,200 rows and 22–77% at
   1,600**, reported as `assessment_incomplete`; the v0.6.14 edition's single draws (5% and 20%)
   sat at the favourable end of that range. An unscored row raises no confidence alert, so a
   review queue fed by confidence alerts sees none of them. Advanced mode has no such gap at
   any size measured, and its confidence pass costs $0.06–0.09 where the simple-mode one costs
   $0.82–1.29 at those sizes; routing a simple-mode section of that size to advanced mode would
   close it.
3. ~~**The `AssessmentStep` memory failure on large documents (#1678).**~~ **Not observed on
   this release either**: every run of the seven-arm extraction grid completed, including all
   91 simple-mode runs on the 17-page document. Two editions of zero is a measurement of
   absence, not a proof.
4. ~~**Packet-level classification with images fails 18–20-page packets on Nova 2 Lite
   (#1676).**~~ **Closed and measured**: every image-bearing packet variant scores those
   packets on this release too (§5.6).
5. ~~**Text-only page classification fails the whole document on a page with no OCR text
   (#1677).**~~ **Closed and measured**: `page-text` scores every packet (§5.6).
6. **Packet-level boundary accuracy fell between the v0.6.13 and v0.6.14 measurements (P3,
   re-measured, not confirmed).** On the 19 DocSplit packets the v0.6.14 and v0.6.16 runs both
   scored, every packet variant's boundary accuracy moved by less than one packet's worth
   (§5.6), so the earlier fall did not reverse and did not continue. Repeats would settle
   whether the v0.6.13 figures were the outlier.
7. **A section can fail in extraction on a content-filter refusal (P2, re-measured).** It did
   not recur on the DocSplit packet that triggered it on v0.6.14 (§5.6), and it did occur once
   on a synthetic bank statement: one Claude Opus 5.5 grid run, Bedrock-LLM OCR on
   `longdesc_100`, had one of its two sections' extraction reply withheld by Bedrock's content
   filter, leaving 64 of 100 rows (§5.1). The section is marked `extraction_failed` at `error`
   severity and the document reports `COMPLETED`, so it is not silent; whether such a refusal
   should fail the whole document is the product question.
8. **`sectionSplitting: disabled` on a packet loses the second document's rows, not just its
   boundary (P2, re-measured).** Merging two statements into one section is the known,
   by-construction cost of `disabled`; the extraction of that merged section also returns only
   the first statement's 20 rows of 40 on 8 of 10 runs on v0.6.16, 7 of 10 on v0.6.14, 8 of 10
   on v0.6.13, and on 4 of 5 in the committed v0.6.8 grid of the same suite, so this is a
   standing behaviour rather than a regression (§7). Every merged run carries
   `extraction_multi_instance_suspected`, and the short ones `extraction_rows_below_ocr_estimate`
   as well, so it is reported — but as a warning on a run that completes.
9. **GPT-6 Astra returns a full-looking result whose every row key is unusable on a 26-page
   document (P2, re-measured).** 10 of 10 simple-mode runs on `dense_250` across both endpoints,
   in three editions running: 0 of 250 rows match a truth key, while the run carries 757
   confidence leaves, coverage 1.000 and mean confidence 0.99. Its one processing issue,
   `extraction_row_count_unverified`, also appears on every complete Sonnet 5 run of the same
   document, so it does not distinguish the two (§5.2). Whether the keys are a response-format
   mismatch or a model behaviour on long inputs is not established; what is clear is that the
   failure needs to be *detectable*.
10. **The 25-page "wide" agentic shard is not worth setting on Sonnet 5 (P3, re-measured).** On
    v0.6.16 it costs the same as the default shard ($1.70–2.11 against $1.67–2.15) and leaves
    0.5% of rows unscored on 3 of 3 runs (§5.2). On Astra the same setting is the cheaper Astra
    configuration, so the `max_pages_per_shard` guidance should be per model.
11. **The agent's turn count is not visible in the metering, so agentic cost is a range a
    customer cannot fully explain (P2, re-measured).** Advanced `separate` cells run at CV
    **12.2–18.2%** at the shipped default and **1.2–17.5%** at the control, against simple
    mode's 0.0% and 0.8% on the same document (§4). On the TABLES and BDA cells most of that is
    the first run's prompt-cache write, which the token counts show; on LAYOUT, where the agent
    writes the rows out itself, the control's cell ranged **$0.670 → $1.100 across five
    identical runs** of one 400-row, one-section document, and its four warm runs alone still
    ranged $0.670–0.988, which the cache does not account for.
    Bounding it, or surfacing it, would make an agentic budget explainable instead of empirical.
12. **Nova Lite cannot run the agentic path —
    [#895](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/895)
    (not re-measured).** The issue is closed; both Nova models ran only the simple-mode
    `simplegrid` matrix in this edition, so nothing here tests the agentic path on them.
13. **A class wrapped with `x-aws-idp-multi-instance` whose instances hold a long list could not
    finish confidence assessment —
    [#894](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/894)
    (closed; not re-measured).** The `multiinstance` suite did not run in this edition, so §7's
    figures for it are v0.6.8's and the fix has no benchmark measurement yet.
14. ~~**The TestRunner rejected any compressed configuration carrying a float (#892).**~~
    **Closed by #893** (`parse_float=Decimal`).
15. ~~**`sectionSplitting: llm_determined` over-split single documents (#726).**~~ **Closed by
    #817**: 131 of 133 single-section documents in §2 at one section (the other two split a
    400-row document in two and returned every row), 1 of 1 at every size in §3 on all three
    draws, 5/5 on the unpaginated statement in §7's boundary A/B under the current prompt. The
    reprinted running-header shape is still split by the generic prompt (0/5 at both prompts,
    §7); #750 was closed by a per-class `BOUNDARY:` description in the one configuration it was
    reported on, not by a prompt change.
16. ~~**Forced tool use serialised group attributes to JSON strings on Sonnet 5 (#783).**~~
    **Closed by #794**: valid rate 1.000 on every forced section in §2 and §7.
17. ~~**Integrated confidence + simple extraction returned partial lists.**~~ **Closed by #795**:
    1.000 on 7 of 7 documents and 3 of 3 repeats (§2.1).
18. ~~**The bedrock_llm backend appeared to lose rows (#1500).**~~ **Closed** as a scorer defect:
    with identifiers repaired that cell is at recall 1.000 (§2, finding 4). Its real defect — wrong
    values, 0.9956 cell accuracy and 10 of 14 scalar fields — is unchanged.
19. **Reference-corpus cells in the standard release run.** This edition ran them (§2c) at the
    control model only. A sampled variant (5 documents per corpus) at the shipped default would
    restore the two-model comparison in every release audit at a fraction of the price.

---

## 7. Individual configuration options, A/B tested

Each pair below differs on exactly one config key, on the same deployed stack with identical
code, `repeats: 3` or more. Extraction model Sonnet 4.6 (the matrix's control) unless stated;
the point of each is the *delta*, not the absolute. Each subsection says whether it was
re-measured on v0.6.16 (2026-11-26) or carries an earlier edition's figures.

### `extraction.validation` and `extraction.coercion`

**Re-measured on v0.6.16 for bank statements; the `kv_form` rows are carried from v0.6.8**,
because no `kv_form` document has run since.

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
measurement recorded 0 at either setting. The one model on which validation measurably matters
is GPT-6 Astra, whose amounts fail the typed match with validation off (§5.1).

### `extraction.forced_tool.enabled`

**Re-measured on v0.6.16** (`forcing`, bank statements; the `kv_form` rows are not re-run).

⚠️ **Claude Opus 5.5 and Claude Sonnet 5.5 reject a forced `toolChoice`, so this axis has no
measurement for either.** Bedrock refuses `tool_choice` of type `tool` or `any` for both models.
Their `force-on` cells still reach `COMPLETED` — they run with `toolChoice: auto` — so the
completion count is not a result on this axis; the harness records `forced_tool_attempted = 0`
and the refusal in `forced_tool_skips`.

Every other arm **honoured forcing at rate 1.00**: `core` at 76 of 76 attempts, synthetic and
reference documents together, and every other sweep arm on every attempt (7 or 8 per grid, one
per forced section). That is what makes the neutrality finding below a measurement rather than
an absence — without a confirmed honour rate, "no effect" and "never applied" produce the same
numbers.

| arm | corpus | n | honoured | recall | cell acc | valid rate | cost/doc |
|---|---|---|---|---|---|---|---|
| `force-off` *(default)* | bank statements (`longdesc_100`, `valuenoise_100`) | 6 | — | 1.000 | 1.000 | 1.000 | $0.1747 |
| `force-on` | same | 6 | **6/6** | 1.000 | 1.000 | **1.000** | $0.1774 |

**Guidance: accuracy-neutral and cost-neutral (+1.5%), honoured on every call, and
schema-valid.** Enable it for the structural guarantee (a malformed-JSON parse failure becomes
impossible for declared fields) if your corpus produces parse failures; do not enable it for
accuracy. One caution, standing across editions: on the 800-row, 17-page document in the
**Sonnet 5** grid (§5.1) *both* arms can truncate in simple mode, and which one truncates more
changes from draw to draw — on v0.6.16 `force-on` returned **43 of 800** against `force-off`'s
**201 of 800**, the reverse of v0.6.14's order, each `COMPLETED` and each carrying
`extraction_rows_below_ocr_estimate`. At the **control** model (§2) both arms return all 800
rows. Neither arm is safe at that size in simple mode.

### `classification.document_shape.sectionSplitting` and the boundary prompt

**Re-measured on v0.6.16** (`boundaryab`, 60 runs, and `boundary`, 30 runs, which repeats three
of its cells). Boundary detection judged on `sections_correct` (1.0/0.0 per run; the mean over
5 repeats is the pass rate). Classification model Nova 2 Lite (the shipped default).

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
  as a warning on a run that completes. That is not new in this release: v0.6.14 measured 7 of
  10, v0.6.13 8 of 10 and the committed v0.6.8 `boundaryab` grid 4 of 5. `split-llm` splits the
  file correctly and returns all 40 on 10 of 10. On a single-class corpus of single documents
  `disabled` is harmless and buys nothing (§2b: $0.5516 against $0.5622).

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

**Not re-measured on v0.6.16** — the `multiinstance` and `midetect` suites did not run in this
edition or the last, so the table and guidance below are the v0.6.8 measurement. #894, the 🚨
row, has since been closed and has no benchmark measurement of the fix yet.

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
- **On sharded Advanced sections (#772, measured on the 0.7.1 development build, December
  2026)** each shard is asked about its own pages and the section reports the largest
  answer as a lower bound. On the new `midetectadv` suite (Claude Sonnet 4.6, Step Functions
  shard runtime, 3 repeats, every section 5 or 6 shards) the count was 1 on all 3 runs of
  the one-statement `scale_1200`, 2 on all 3 runs of `twodocs_2x600`, and "at least 2" on
  all 3 runs of the three-statement `threedocs_3x400`, where no shard held all three; one
  run of each on the in-process runtime gave the same answers. Completeness, scalar and
  cell accuracy were 1.000 in every run of both arms, and extraction tokens rose by about
  2% (input) and 5% (output). On the ExtractBench Pro stratified sample (26 documents,
  Claude Sonnet 5.5, two runs per arm, 20 sections sharded) every probed section answered
  1, so no warning fired, and the mean weighted score moved by −0.2 points over all
  documents (10 better, 18 worse, 24 identical, sign test p = 0.19) against −0.2 to −0.8
  points between two runs of the same arm, so no cost is resolved at this sample size.
  The warning on the multi-statement documents is the configuration finding described
  above, not a loss: every transaction row was extracted in both arms.

**Guidance:** the v0.6.7 advice stands with one addition. Run detection once as a diagnostic;
where it fires and the records are genuinely absent, set `x-aws-idp-multi-instance: true`
and migrate baselines — **but on a class that carries a list of more than a few dozen rows,
measure it on your own documents first**: #894 is closed, and no benchmark has yet measured the
fix on this shape. Use
`x-aws-idp-instance-array` when the records are already inside a declared array.

### `extraction.confidence.list_batch_size`

**Not re-measured on v0.6.16** — the `sizerab` suite did not run in this edition or the last, so
the figures below are the v0.6.8 measurement. v0.6.13 changed how list batches are sized (leaf
by leaf rather than by top-level column count), so treat the table as the before picture for
that change.

At v0.6.8-dev2 the shipped sizing paid one truncated Nova Lite call per 100-row section and a
pinned batch of 8 removed it (−29% assessment cost). #861 shipped a ceiling of 12 and a
Nova-only output budget. Re-measured on the same fixture (`small_narrow`, 5 repeats per arm,
Sonnet 4.6 extraction, Nova Lite confidence):

| `list_batch_size` | n | recall | assessment $/doc | total $/doc | wall s/doc | mean conf |
|---|---|---|---|---|---|---|
| shipped default (ceiling 12) | 10 | 1.000 | **$0.0030** | $0.087 | 37 | 0.999 |
| pinned 13 | 10 | 1.000 | $0.0030 | $0.087 | 38 | 0.999 |
| pinned 8 | 10 | 1.000 | $0.0033 | $0.087 | 36 | 0.999 |

**Guidance: leave it alone.** The default is now within $0.0003/doc of the best pinned
value and the truncation penalty is gone; pinning 8 is marginally *more* expensive (more
calls). The dev2 measurement is retained in [releases/v0.6.8.md](releases/v0.6.8.md) as the
before picture.

### `extraction.agentic.restate_schema_in_system_prompt`

From the §2 grid (advanced, Sonnet 4.6 control, 7 documents, one draw each, re-measured on
v0.6.16): `restate-on` $0.3055, `restate-off` $0.3599, recall and cell accuracy 1.000 both. The
+18% comes from two documents: on `wide_400` and `manylists_400` the `restate-off` run
emitted about 16,000 extraction output tokens against about 950 for `restate-on`, the size of the
agent writing the rows out itself rather than the table tool parsing them; on the other five
documents the two arms are within five cents of each other. The run does not record which tool calls the
agent made, so that reading of the output-token gap is an inference.

A dedicated 50-run A/B on Sonnet 4.6 at v0.6.10 measured what the difference is. Details and the
full tables are in [studies/schema-restatement-tokens.md](studies/schema-restatement-tokens.md);
the decision-relevant numbers, measured 2026-09-20 on v0.6.10 with 25 runs per arm across three
synthetic documents (not re-measured since, and measured before the table-tool change described
in the header):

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
*above* `restate-on` on this release ($0.3599 against $0.3055, +18%) and on v0.6.14 ($0.6343
against $0.6136, +3.4%), and *below* it on v0.6.13 ($0.6164 against $0.6188) and v0.6.12 ($0.6142
against $0.6292). This release's +18% is the largest of the four and in the direction the
dedicated A/B's output-token finding predicts, but it rests on two documents at one draw each,
and since the table-tool change an agent that writes rows out costs far more relative to one
that does not, which magnifies a single bimodal draw. Since #775 the reclaimed tokens are real
shard budget, so headroom is the reason to use this knob; whether it moves a shard count still
depends on the document sitting near a boundary.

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

## 8. Measured elsewhere: latency, Blueprint mode and discovery

Three configurations this paper does not measure are measured on
[Benchmarks by Problem Set](../benchmark-guidance/index.md), on the 0.7.1.dev1 development
build (commit `a78e7ec`) in us-west-2 in December 2026, with each figure beside its
results file:

- **Latency percentiles and throughput** for the baseline setup:
  [Latency and throughput](../benchmark-guidance/token-use.md#latency-and-throughput)
  (TU-06).
- **Blueprint mode** on Bedrock Data Automation and on Textract Insights against Pipeline
  mode: [Blueprint mode](../benchmark-guidance/extraction.md#blueprint-mode) (EX-16).
- **Discovery output quality**, what multi-document discovery proposes against a known
  class set: [Discovery output quality](index.md#discovery-output-quality).

## Appendix A — Data & reproduction

Every number re-measured in this edition is in the working tree under
**`benchmarks/results/v0.6.16/`** — 32 result sets, named `<suite>` or
`<suite>__<axis>-model-<value>`, where the suffix is the `--set` override the suite ran with,
spelled the way `make_configs.py`'s `override_slug` spells it (hyphens for underscores, so
`sonnet5_1m` becomes `sonnet5-1m`). Sections marked *carried over* in the scope table at the top
of this page cite an earlier release's directory instead, which is in git history. Each
pipeline set holds `summary.json` (per-run rows plus a `meta` block recording the stack, commit
and `pricing.yaml` hash), `summary.csv` and `cell_stats.csv`; `clsvariants/` holds the
classification driver's `summary.json`, keyed by variant with a `per_doc` list. The v0.6.14
sets this page compares against are under `benchmarks/results/v0.6.14/`, with the same names.

| Section | Directory (under `benchmarks/results/v0.6.16/`) | Suite / overrides |
|---|---|---|
| §2, §2b | `core/` — synthetic slice | `core` at the control model, 133 synthetic runs with exact ground truth. The feature-option arms of §2b are cells of this same grid (`enforce-*`, `force-*`, `restate-*`, `split-*`) |
| §2c | `core/` — reference slice | the same run's two reference corpora, 760 documents, all scored. **ONE arm only:** the control model |
| §2.1, §6 | `intconf/`, `advverify__extraction-model-sonnet5/` | 6 runs each (3 repeats per arm); both standing hazards closed, 6/6 |
| §3 | `scaling/` | 42 runs, 25 → 3,200 rows, **3 repeats**, at the control model |
| §4 | `cost/`, `cost__extraction-model-sonnet5/` | 5 repeats × 5 cells at the control and at the shipped default |
| §5.1 — the seven-arm grid | `coresynth__extraction-model-sonnet5/`, `…-sonnet5-1m/`, `…-sonnet55/`, `…-haiku55/`, `…-opus5/`, `…-opus55/`, `…-astra/` | `coresynth --set extraction_model=<m>`, 133 runs each |
| §5.1 — the two Nova arms | `simplegrid/`, `simplegrid__extraction-model-nova-lite/`, `simplegrid__extraction-model-nova-pro/` | 63 runs each; `simplegrid/` is their Sonnet 4.6 control |
| §5.2 | `opus55value/`, `astravalue/`, `astracap/` | 40 + 100 + 18 runs (`astracap` at 3 repeats) |
| §5.3 | `coresynth__classification-model-nova-2-lite/`, `…-haiku55/`, `…-sonnet5/` | `coresynth --set classification_model=<m>`, 133 runs each, default included as an explicit arm |
| §5.4 | `coresynth__confidence-model-nova-lite/`, `…-nova-2-lite/`, `…-sonnet5/` | `coresynth --set confidence_model=<m>`, 133 runs each, default included as an explicit arm |
| §5.6 | `clsvariants/` | `run_classification_bench.py --testset docsplit --models nova2lite --mode topk --variants <all seven>` (20 packets, the driver's default), 140 document runs |
| §7 | `enforcement/`, `enforcecost/`, `forcing/`, `boundaryab/`, `boundary/`, and the `restate-on`/`restate-off` cells of `core/` | the knobs re-measured on v0.6.16. **`splitcost`, `advsplitcost`, `multiinstance` and `sizerab` did not run** and have **no** v0.6.16 directory; the `multiinstance` and `sizerab` subsections carry earlier editions' figures and say so in place |
| release A/B | `corefast/`, and `benchmarks/results/v0.6.15-rvprev/corefast/` | the two sides of [releases/v0.6.16.md](releases/v0.6.16.md); no section of this page cites them |

- §2d is not under `benchmarks/results/v0.6.16/`: it was measured on a later development
  build and its data is in `benchmarks/results/v0.7.1/extractbenchpro/` (`summary.json` per
  run and per document, `stats.json` with the paired differences, `meta.json` with the stack,
  commit, arms, scorers and `pricing.yaml` hash) and in
  `benchmarks/results/guidance/EX-17.json` (the Test Studio run IDs, the stack's weighted
  accuracy, tokens and billed usage, and the pinned Finding). Value F1 was computed with the
  ExtractBench evaluator from each document's extraction, outside the stack.
- The restatement axis of §7 has a second, dedicated source: it was re-measured on its own grid
  at v0.6.10 (`benchmarks/results/v0.6.10/restate710*/`, Sonnet 4.6, 25 runs per arm) and written
  up in [studies/schema-restatement-tokens.md](studies/schema-restatement-tokens.md).
- Earlier releases' slices are pruned per
  [`RETENTION.md`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/benchmarks/results/RETENTION.md);
  restore the v0.6.8 set the carried-over blocks cite with
  `git checkout <pre-v0.6.9-audit sha> -- benchmarks/results/v0.6.8/`.
- Corpus manifest + generators: `benchmarks/corpus/` (regenerable; PDFs/configs gitignored).
  Matrices + methodology: `benchmarks/matrices/`.
- **Scale of this edition:** **3,368 scored rows across 31 pipeline result sets** — 2,608
  synthetic runs and 760 reference-corpus documents, $1,571.67 by the rows' own cost — plus
  `clsvariants/`. 9 rows did not complete (0.27%), all of them the expected simple-mode refusal
  on the 66-page document (three in `scaling`, six in `astracap`). The v0.6.14 edition had 5 of
  3,338 (0.15%), the same refusal at one and two repeats instead of three.
- One stack: `IDPUpg0615to0616` at v0.6.16, created from the published 0.6.15 template and
  upgraded in place to the published `idp-main_0.6.16.yaml`; every pipeline set's `meta` records
  the same commit (the `v0.6.16` tag) and the same `pricing.yaml` hash. The pipeline suites ran
  between 2026-11-25 22:55 UTC and 2026-11-26 07:00 UTC, up to six at a time on the stack
  (`--max-inflight 4` each), so wall-clock figures carry load from the other lanes; cost and
  accuracy do not. `clsvariants` ran on 2026-11-28.
- Every pipeline suite ran with `--native-upload --validate-against-release v0.6.15` and an
  explicit `--repeats`. Both sides of the release A/B are config format 0.9 or later, so no flat
  classification keys were written.

```bash
source .venv/bin/activate && export PYTHONPATH=$PWD/lib/idp_common_pkg
python3 benchmarks/harness/gen_corpus.py
M=benchmarks/harness/make_configs.py
R="python3 benchmarks/harness/run_matrix.py --stack <S> --native-upload --validate-against-release v0.6.15 --max-inflight 4"

# §2 grid, §2b feature arms, §2c real corpora, §7 restatement arms — at the CONTROL model,
# one suite: the three classes are the synthetic corpus and the two reference test sets
for c in bank_statement realkie ocr_bench; do python3 $M --suite core --class $c; done; $R --suite core --repeats 1
# §3 scaling, §4 cost, §2.1 + §6 hazards
python3 $M --suite cost --class bank_statement; $R --suite cost --repeats 5
python3 $M --suite scaling --class bank_statement; $R --suite scaling --repeats 3
python3 $M --suite intconf --class bank_statement; $R --suite intconf --repeats 3
python3 $M --suite cost --class bank_statement --set extraction_model=sonnet5; $R --suite cost --set extraction_model=sonnet5 --repeats 5
python3 $M --suite advverify --class bank_statement --set extraction_model=sonnet5; $R --suite advverify --set extraction_model=sonnet5 --repeats 3
# §5.1 extraction sweep — seven arms on coresynth, two Nova arms plus their control on simplegrid
for m in sonnet5 sonnet5_1m sonnet55 haiku55 opus5 opus55 astra; do python3 $M --suite coresynth --class bank_statement --set extraction_model=$m; $R --suite coresynth --set extraction_model=$m --repeats 1; done
python3 $M --suite simplegrid --class bank_statement; $R --suite simplegrid --repeats 1
for m in nova_lite nova_pro; do python3 $M --suite simplegrid --class bank_statement --set extraction_model=$m; $R --suite simplegrid --set extraction_model=$m --repeats 1; done
# §5.3 classification sweep, §5.4 confidence sweep — default is an explicit arm in both
for m in nova_2_lite haiku55 sonnet5; do python3 $M --suite coresynth --class bank_statement --set classification_model=$m; $R --suite coresynth --set classification_model=$m --repeats 1; done
for m in nova_lite nova_2_lite sonnet5; do python3 $M --suite coresynth --class bank_statement --set confidence_model=$m; $R --suite coresynth --set confidence_model=$m --repeats 1; done
# §5.2 premium studies
python3 $M --suite opus55value --class bank_statement; $R --suite opus55value --repeats 5
python3 $M --suite astravalue --class bank_statement; $R --suite astravalue --repeats 5
python3 $M --suite astracap --class bank_statement; $R --suite astracap --repeats 3
# §5.6 classification variants (a different driver, a labelled packet corpus)
python3 benchmarks/harness/run_classification_bench.py --stack <S> --testset docsplit \
    --models nova2lite --mode topk \
    --variants page-both,page-text,packet-both,packet-text,packet-images,split-then-classify-packet,split-then-classify-page
# §7 feature A/Bs
for s in enforcement forcing; do python3 $M --suite $s --class bank_statement; $R --suite $s --repeats 3; done
for s in enforcecost boundaryab boundary; do python3 $M --suite $s --class bank_statement; $R --suite $s --repeats 5; done
# score: python3 benchmarks/harness/aggregate.py --run benchmarks/results/run-<stamp> --out benchmarks/results/v0.6.16/<suite>[__<slug>]
```
