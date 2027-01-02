---
title: "Benchmarking Guide"
description: "The repeatable benchmark harness across document sizes and configuration options, and how to read its results"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Benchmarking Guide — How the IDP Benchmark Suite Works

This page answers how the benchmark suite measures a configuration and what each number
it reports means. It documents the harness for the people who maintain it and run it
for each release. If you are choosing a configuration, start with
[Benchmarks by Problem Set](../benchmark-guidance/index.md), which gives measured
guidance for each problem set described in [IDP Fundamentals](../idp-fundamentals/index.md):
digitization (OCR), splitting and section classification, key information extraction,
and confidence assessment.

The benchmark suite (`benchmarks/` in the repo) is a repeatable, scientific harness
that runs the accelerator end-to-end across a controlled matrix of **document
types/sizes** and **configuration options**, then quantifies every result on seven
dimensions. It exists to serve two audiences:

- **Users** — an empirical, transparent basis for choosing configuration options
  (the published results are in the [Configuration Guidance](./config-guidance.md) paper).
- **Maintainers** — a regression gate: re-run the same matrix on any change and diff
  against a committed baseline to catch accuracy/cost/robustness regressions.

> To *run* it, see the `run-benchmarks` skill and `benchmarks/matrices/METHODOLOGY.md`.
> This page explains how it is designed and what the numbers mean.

## The three benchmark documents

This section of the docs holds three distinct, non-overlapping documents. Keep them
separate — they answer different questions and are regenerated on different cadences:

| Document | Question it answers | Cadence |
|----------|--------------------|---------|
| **This guide** (`index.md`) | *How does the suite work and what do the numbers mean?* | Evergreen; edit when the harness changes. |
| [Configuration Guidance](./config-guidance.md) | *Which config (OCR / mode / assessment / model) should I pick?* — cross-config at one release | Refreshed per release. |
| [Benchmark Studies](./studies/) | *One question each*, asked once during development and not regenerated per release — prompt caching, classification confidence, multi-instance sections, the seven advanced-extraction refinements, schema restatement, greedy decoding on tool use | Added when a one-off question is measured; the [index](./studies/) lists each study's verdict. |
| [Release Audit Trail](./releases/) | *Is upgrading from the last published release safe / cheaper / faster?* — release-vs-release | **One new entry per release** (never overwritten). |

The release audit trail is the durable history: `docs/benchmarking/releases/vX.Y.Z.md`
compares each `develop` prerelease to the previous **published** release, and the
[index](./releases/) table links them all. Raw data lives (unpublished) under
`benchmarks/results/<release>/<suite>/` — **one complete set per release**, per
[`benchmarks/results/RETENTION.md`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/benchmarks/results/RETENTION.md).

## What it measures (seven dimensions)

| Dimension | Definition |
|-----------|------------|
| **Success / failure** | Did the document complete? Failure phase + Bedrock error class are captured (e.g. input-overflow `ValidationException`). |
| **Completeness** | For list-bearing docs: fraction of ground-truth rows recovered, plus the *truncation point* (longest contiguous prefix) and duplicate/gap counts. |
| **Accuracy** | Exact field/cell match against ground truth (synthetic) or the stack's evaluation `weighted_overall_score` (reference docs). |
| **Confidence calibration** | Mean confidence, %-below-threshold (alert rate), and — where a match flag exists — separation between confidence on correct vs incorrect values. Over-confidence on wrong values is a regression even when accuracy holds. |
| **Latency** | Wall-clock per document (and per phase where available). |
| **Token use** | Per-phase, per-model, per-unit (input / output / cache-read / cache-write) from the document's metering. |
| **Cost** | Metering priced with `config_library/pricing.yaml`, broken out by phase (OCR / Extraction / Assessment / Summarization / Lambda). |

Three of these have more than one instrument, and picking the wrong one has produced
wrong conclusions here before:

| Metric | Reads | Use it for |
|---|---|---|
| `scalar_accuracy` | The text the document **renders** (`"$685.50"`) | Comparability with historical baselines. Do **not** use it to judge value normalization — a correctly-typed `685.5` scores as a miss. |
| `typed_accuracy` | The schema-**typed** target (`685.5`) | Whether **scalar** values came back correctly typed. Defined only for a document whose truth declares `fields_typed`, which is the `kv_form` document and nothing else — see below. Absent, not zero, on every other row. |
| `cell_accuracy` | Per-cell typed match on list rows, matched by `SEQ` tag | Value fidelity *inside* lists. Completeness answers "did the row come back"; this answers "with the right value". Defined only for a document that has a list attribute — absent, not zero, on a flat key/value form. Read it with `cells_compared`. |
| `sections_correct` | Section count vs `expected_sections`, as 1.0/0.0 | Boundary detection. Nothing else can see an over-split: a document split into 3 sections still reports `completeness_recall` 1.0 and status `COMPLETED`. The mean over repeats **is** the pass rate. |
| `n_gaps` | Truth `SEQ` ids **absent** from the extraction | Completeness. It is an *extraction* metric and says nothing about confidence — a document can have `n_gaps` 0 and every recovered row unscored. |
| `conf_coverage` | Extracted list rows carrying a confidence, over all extracted list rows | Whether the confidence surface covers the data. This is the quantity the `assessment_coverage_incomplete` guard fires on, computed by the same function (`idp_common.assessment.batching.confidence_coverage`) so the measurement and the guard cannot drift apart. |
| `mean_confidence` | The mean of the confidence values that **exist** | The calibration question. It is silent about rows that have no confidence at all — that is `conf_coverage`'s job, and the two move independently. |

**`typed_accuracy` is a scalar-field metric and only one corpus document can carry
it.** `kv_form` is the flat key/value form, and its generator emits the typed scalar
expectations the metric scores against. Every other synthetic document comes from the
`bank_statement` generator, whose two scalar fields are an account number with leading
zeros and a date *range* — both of which a typed schema correctly leaves as strings, so
there is no typed scalar to score. On those rows the pair is **absent rather than
null**, and `typed_truth_unavailable` says so and names `cell_accuracy` as the
per-value instrument that does apply there. Null would have claimed the other thing a
missing value means in these artifacts — measured, and nothing to join — which reads in
a published table as a blank cell instead of as a metric that was never applicable.

So the grid the model table is computed on (`core_synth`, all `bank_statement`) cannot
carry a typed-accuracy column, and the configuration guidance omits it rather than
printing blanks. The suites that do produce it are `enforcement` and `forcing`, both of
which name `kv_form` and must be run with `--class kv_form` for it, because configs are
built per document class.

**`cells_compared` is the column whose blank means one thing, and `cell_accuracy` is
not.** On a document with no list attribute — `kv_form`, the flat key/value form —
`cell_accuracy` and `cells_compared` are both **absent**, with
`cell_truth_unavailable` saying so and naming `scalar_accuracy` and `typed_accuracy`
as the per-value instruments that apply there. On a document that *has* a list and
returned none of its rows, both columns are present: `cell_accuracy` is null, because
0/0 is undefined and a `1.0` there would be the "a null column scores 1.000" blind
spot in its purest form, and `cells_compared` is the literal `0` it compared. In
`summary.json` those two states differ on `cell_accuracy` alone — absent against
present-and-null. **In the CSV they do not**, because `DictWriter` renders an absent
key and a null value as the same empty cell: a blank `cells_compared` means "this
document has no list" and nothing else, while a blank `cell_accuracy` is either that
or a list that joined nothing, which `cells_compared`'s `0` and
`cell_truth_unavailable` tell apart. Both states used to be the same pair of blanks in
both artifacts, so a reader could not tell a metric that never applied from a run that
returned nothing — which is the reading that hides row loss, since a model returning
10 rows of 400 scores 1.000 over the 20 cells it returned. **Never read
`cell_accuracy` without `cells_compared` beside it**; both are in `summary.json` and
in the CSV.

**Which encoding a grid you are reading uses is told by the reason columns, not by the
blank.** A row carrying `typed_truth_unavailable` and `cell_truth_unavailable` was
scored under the encoding above, so an absent metric there means "never applicable"
and nothing else. A row carrying neither column was scored under the earlier one,
where both pairs are present and null on a document they do not apply to, and a blank
is therefore *not* distinguishable from a measurement that came back empty. Every grid
committed under `benchmarks/results/` up to and including `v0.6.11` is of that earlier
vintage — they are not rescored, since scoring is a point-in-time read of a stack's
output and `RETENTION.md` records how short that window is — so check for the columns
before reading one of their blanks.

`conf_coverage` is `None`, not `1.0`, for a document with no list attribute: coverage
is undefined there, and `cell_stats` drops it rather than averaging it in. The cell
roll-up carries min, max, stdev and CV as well as the mean, because a mean of 0.99 is
equally consistent with every document at 0.99 and with one document at 0. The
per-field breakdown (`conf_unscored_by_field`) is in `summary.json` only — the CSV
carries the four scalars.

**Did the feature under test actually engage?** `analyze.py` also reads the audit block
each section records about itself, because a delta of zero is uninterpretable without
it — no effect, or no opportunity? `forced_tool_honored_rate` (a forced tool the model
answered in prose has measured nothing), `coercions` / `coercion_refusals`, and
`validation_valid_rate` are reported per run and rolled up per cell.

**Did the pipeline warn about anything?** Five stages emit structured
`ProcessingIssue`s — extraction, classification and assessment from inside the
services, plus rule validation and postprocessing from the pipeline handlers —
covering 28 codes including `extraction_rows_below_ocr_estimate`,
`assessment_coverage_incomplete` and `extraction_validation_failed`. `analyze.py`
records them per run as `processing_issues` (the count, `0` on a clean
run and never null), `processing_issues_by_severity` / `_by_code` / `_by_stage`
(tallies), and `processing_issue_detail` (every issue verbatim, which is where the
message a reader needs lives). `cell_stats` merges the tallies per cell over **all**
its runs including the failed ones, and `aggregate.py` prints a `⚠` line at scoring
time naming the codes. The CSV carries the count plus the severity and code tallies
rendered flat.

Read these **before** reading a completeness figure. A check that fires into a field
nobody reads is indistinguishable, in the results tree, from a check that does not
fire — so until these existed a run whose extraction reported losing rows was
recorded identically to a clean one, which is how a warned run came to be described
as a silent one. Nothing in the recorder enumerates issue codes: the tallies are
keyed on each issue's own values, so a code added to any service is recorded without
a harness change.

⚠️ **A zero here does not cover everything, and this is the part to know before
trusting one.** The figures come from the section's `result.json`. Some issues are
recorded onto the section's DynamoDB record *after* that file is written, and are
written into it only partly or not at all, so a `processing_issues: 0` is silent
about them rather than evidence they did not fire:

- **The assessment skip code** — `assessment_skipped_confidence_unavailable` — never
  reaches `result.json`. This is the one that matters. It is **error** severity on a
  document that **completes**, because not failing it is the whole purpose of that
  path, so a section that came back with *no confidence scores at all* reads here as
  `processing_issues: 0, success: true` with no `status` to fall back on. And it is
  live in what you measure: across `results/v0.6.11/`, `resolved.assessment` is
  `separate` on 4,192 rows against 516 `integrated` and 257 `off`, and the skip path
  is the standalone one.
- **The assessment degrade code** — `assessment_failed_confidence_unavailable` — is
  written into the section's `result.json` on a best-effort basis, so it is usually
  counted here. It is missed when that file already holds the confidence pass's
  scores (the failure came after they were written) or when the write itself fails;
  in both cases the code is only on the DynamoDB record.
- **`rule_validation` and `postprocessing`** — smaller, because these accompany a
  document the harness already records as failed, so what is lost is the reason
  rather than the event.

The tracking record is not read instead because it would need de-duplicating against
the S3 copy of everything earlier, it is another large attribute fetched per run, and
it is deleted with its stack while the S3 artifacts outlive it. So the boundary is
declared and closed: universe-closure tests over the declared stage constants and
over the codes `assessment/degradation.py` declares, plus computed checks that that
module writes to S3 only in its best-effort result writer and that the skip path never
calls it, so a third such stage or code — or the boundary ceasing to be true — fails a
test rather than going quietly unread.

Scoring is **resolver-free** — it reads S3 output and DynamoDB metering directly, so it
works on any stack version (useful for cross-release comparisons).

## The two corpora (ground-truth strategy)

**A. Synthetic, exact ground truth.** Generators (`benchmarks/corpus/generators/`)
produce documents whose field values are known and whose every list row carries a
unique `SEQnnnnn` tag. This makes completeness and accuracy measurable *exactly*, and
lets us treat document size (rows/pages), row width (token density), list count, text
length, and OCR noise as **controlled variables**. Generators are deterministic (no
RNG) so a regenerated corpus is byte-stable and results are reproducible.

**B. Reference, real labeled sets.** Existing curated test sets (RealKIE-FCC,
OCR-Benchmark, bank-statement samples) provide real-world messiness the synthetic set
can't emulate, scored against the stack's evaluation baselines.

## The two matrices

**Configuration matrix** (`benchmarks/matrices/config_matrix.yaml`). Full-factorial
over every knob is combinatorially huge and largely redundant (accuracy is empirically
flat across several axes), so the suite tests:
- a curated set of **core cells** — the decision-relevant combinations of OCR backend ×
  extraction mode × assessment mode; and
- **one-axis sweeps** — vary a single knob (geometry, escalation, extraction model,
  confidence model, reasoning effort) with everything else held at a fixed default, so
  each knob's marginal effect is isolated (scientific control).

Every generated cell is validated against the real config loader
(`merge_config_with_defaults(..., validate=True)`) before it can run.

**Document matrix** (`benchmarks/matrices/doc_matrix.yaml`). Names the synthetic docs to
generate (size series, width/list/noise variants, a non-list key/value form) and the
reference test sets to reference, with each doc's ground-truth pointer and config class.

## How a run executes

1. **Generate the corpus** — `gen_corpus.py` writes PDFs + `<id>.truth.json`.
2. **Expand configs** — `make_configs.py` merges each matrix cell onto a base config per
   document class, validates, and writes full v0.6 config variants.
3. **Run the matrix** — `run_matrix.py` registers each synthetic doc as a test set,
   uploads the config variants as `Config#bench-*` versions (it **never** mutates
   `Config#default`), launches each (cell × doc) via the stack test runner, and polls the
   tracking table to completion. `--estimate` prints projected doc-count/cost/time first.
   Reference corpora (the two 20-document real labeled sets, plus `bank_real`)
   are launched as **test sets** through the TestRunner with the cell's config
   built onto the corpus's own base config, and every document is scored with
   the stack's evaluation (`analyze.score_reference`). That needs the cells built
   for the corpus's class too — `make_configs.py --suite <suite> --class realkie`
   (and `ocr_bench`) with the same `--set` overrides — and the test set present
   on the stack. A corpus whose index is missing is reported with the exact
   command to build it and recorded in the runmap as `docs_unlaunchable`, so a
   partial grid never reads as complete (#766).
4. **Score & aggregate** — `aggregate.py` scores every run on the seven dimensions, rolls
   them into `results/<release>/<suite>/summary.{json,csv}` with a `meta.json` (commit,
   stack, pricing hash, date), diffs against `results/baseline.json` to flag regressions,
   and emits figures.

### BDA cells

A cell whose configuration sets `use_aws_blueprints: true` — the `ocr: bda` axis value, in the
`core-bda-*` cells — is a Blueprint-mode cell. The product sends a document to BDA only when a
BDA project is linked to its configuration profile. With none linked it processes the
document in Pipeline mode, the run completes normally, and the document carries a
`routing_bda_project_not_linked` warning (see
[Configuration profiles](../configuration-profiles.md)). Releases up to 0.6.18 record no
such warning.

`run_matrix.py` therefore links a project before it launches a BDA cell. For every
uploaded version whose configuration selects Blueprint mode it runs the product's own sync,
`idp-cli config-sync-bda --direction idp-to-bda`, which creates the profile's BDA project,
pushes each document class to a blueprint and links the project to the profile, and then
reads `BdaProjectArn` back from the profile's row. A version that cannot be linked, or
whose sync exits 0 without linking anything, is not launched: its cells are listed in the
runmap and in `summary.json`'s `meta` (`bda_project_failed_versions`,
`cells_skipped_bda_project`) and the grid exits non-zero. The linked projects are recorded
in `bda_projects`. They and their blueprints are not stack resources, so deleting the stack
leaves them behind; delete them with `aws bedrock-data-automation
delete-data-automation-project` and `delete-blueprint` when you tear the stack down.

The scorer then reads the branch each run actually took, so a configuration is never
trusted to have been honoured. `processing_path` on every row is read from the execution's
input, whose `document.use_bda` (written beside `document.use_aws_blueprints`) is the value the workflow's routing step branches on, and
from the run's metering when the execution can no longer be described (Step Functions
keeps it for 90 days): only the BDA branch meters `BDAProject/` pages, and only the
pipeline meters OCR, classification and extraction. `path_mismatch` names any successful
run of a BDA cell that took the pipeline, or whose branch could not be read.
`aggregate.cell_stats` leaves those runs out of every statistic and counts them in
`n_path_mismatch`, and `aggregate.py` and both `--compare` modes print them under
`NOT MEASURED AS LABELLED`. The same rule applies to a summary scored before
`processing_path` existed, from the phases in its rows.

⚠️ **No committed BDA row before v0.7.0 measures BDA.** Every BDA-labelled run in
`benchmarks/results/` from v0.5.16 through v0.6.18 metered the pipeline's OCR,
classification and extraction phases and no BDA pages, because no BDA project was linked on
any benchmark stack, so every BDA figure from those releases on these pages and in the
release audit trail is a Pipeline-mode figure. The committed grids are not rescored;
aggregating any of them with the current harness publishes no figure for its BDA cells.
From v0.7.0 the harness links the projects, and the v0.7.1 guidance refresh is the first
full measurement of the cells in Blueprint mode: 333 runs, every one on the BDA branch
([guide §2e](./config-guidance.md#2e-blueprint-mode-the-first-measurement)). ⚠️ Their
scalar accuracy reads 0.000 because BDA names fields with the blueprint's property names
([#3271](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/3271)),
so read Blueprint mode accuracy from `completeness_recall` and `cell_accuracy` only.

The `bdacheck` suite runs the two BDA cells alone on the `corefast` documents, which is the
quick way to confirm that a stack processes them through BDA. In Blueprint mode BDA itself
classifies and extracts, so the extraction mode and assessment setting the two cells differ
by are not read and the cells measure one configuration. On a stack deployed from the
published v0.6.18 template in December 2026, with the projects linked by the harness, all six
`bdacheck` runs took the BDA branch, metered `BDAProject/` pages and no OCR, classification
or extraction, and cost the same per document in both cells.

## Suites (cost-tiered)

| Suite | Scope | Use |
|-------|-------|-----|
| `smoke` | 2 cells × 2 tiny docs | Per-PR gate (minutes) |
| `bdacheck` | the 2 Blueprint-mode cells × 3 docs (≤100 rows) | Confirms a stack runs the BDA cells through BDA (see [BDA cells](#bda-cells)) |
| `corefast` | 21 decision cells × 3 docs (≤100 rows) × **3 repeats** (189 runs/side) | **Release-vs-release A/B** — the grid that completes on *both* the previous published release and the new one (see notes) |
| `coresynth` | 21 decision cells × 7 synthetic docs (**147 runs**; 133 of them the 19 Pipeline-mode cells, 14 the two Blueprint mode cells) | **Standard single-release run** — the cross-config grid the Configuration Guidance paper reports |
| `simplegrid` | the 9 simple-mode cells of `coresynth` × 7 synthetic docs (**63 runs**; 56 of them Pipeline mode, 7 the Blueprint mode cell) | **Lightweight-model grid** — for a model that cannot run the agentic path (Nova Lite/Pro, [#895](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/895)) the full `coresynth` never finishes; this is what the guide's Nova rows are computed on |
| `core` | `coresynth` + the two 20-document reference corpora | Adds real-world labeled accuracy; several times the cost of `coresynth`, so opt in deliberately |
| `scaling` | simple vs advanced across the size series | The completeness-cliff study |
| `cost` | cost-decision cells × 1 mid doc, repeats≥5 | Cost-difference detection (variance-aware) |
| `intconf` | integrated + separate confidence × 1 list doc, repeats=4 | Re-verifies the integrated-confidence row-loss hazard; the one finding a single-sample grid cannot settle |
| `advverify` | advanced × integrated + separate × 1 list doc, repeats=4 | Re-verifies the **tool-decline** list-loss hazard (an agent that declines the table tool returning the whole list as `null`). Run with `--set extraction_model=sonnet5` |
| `astravalue` | Sonnet 5 vs OpenAI GPT-6 Astra, simple + advanced, 4 docs (3–26 pages) × **5 repeats** (100 runs) | **Does a frontier model at 5× the per-token price earn it for IDP?** See below |
| `astracap` | The same pair plus the 25-page-shard arms on `scale_3200` (66 pages, ~306K tokens on Sonnet 5 and ~284K on Astra by the image rule), repeats=2 | The **ceiling** arm: a document simple mode cannot extract whole in one request (on v0.7.1 Astra refuses it and Sonnet 5 accepts it and truncates to 10–43 of 3,200 rows), so the finding is where one request stops working and sharding takes over. Expensive — opt in deliberately |
| `opus55value` | Claude Opus 5.5 vs Claude Opus 5, simple + advanced, 2 docs (3–9 pages) × **5 repeats** (40 runs) | **Is the newer Opus actually cheaper for the same result?** The comparator is Opus 5 rather than the default, because the claim is a ratio and a ratio needs its denominator on the same documents. See below |
| `full` | core + all one-axis sweeps — including the **extraction-model sweep**, which is what puts a model in the published guide | The deep study for the paper (expensive) |

**Feature A/B suites.** Each pairs two cells that differ on exactly **one** config knob,
on **one** deployed stack with identical code — which attributes a delta to the feature
rather than to anything else that shipped in the same release. All run `repeats: 3` or
more, because each is judged on a *rate* and a single sample cannot resolve one.

| Suite | Question it answers | Judged on |
|-------|---------------------|-----------|
| `enforcement` | Does coercion + validation change what is extracted? | `typed_accuracy`, `cell_accuracy`, `coercions` (a zero-coercion run is not evidence about coercion) |
| `enforcecost` | What does `fail_action: escalate` cost? | `cost` — the only enforcement arm that spends money per failure; kept separate so it is never run by accident |
| `forcing` | Does forcing the schema as a tool improve extraction? | `cell_accuracy`, `completeness_recall`, and `forced_tool_honored_rate` — **not** "did it parse" |
| `restatement` | Does dropping the duplicated schema copy cost completeness? | `completeness_recall`. The gate is completeness, not tokens: a saving that loses list rows is a loss |
| `boundary` | Does boundary detection split correctly in **both** directions? | `sections_correct` on a 3-page single document (must yield 1) *and* a two-section packet (must yield 2). A fix that only stops over-splitting regresses the second |
| `boundaryctl` | Control for `boundary`: what did the **pre-fix** prompt score? | `sections_correct`. Runs the frozen pre-#653 prompt from `benchmarks/matrices/prompts/`, so the claim is a measured delta rather than a single post-fix number |
| `splitcost` | What did making `llm_determined` do real work cost? | `cost`, `repeats: 5` |
| `sizerab` | Does pinning `extraction.confidence.list_batch_size` beat the shipped sizer? Run once per `--set conf_batch=<arm>` | assessment `cost` and `conf_coverage`, `repeats: 5` |
| `midetectadv` | Does multi-instance detection on a sharded Advanced section report the records a section holds, and what does it cost? | the `extraction_multi_instance_suspected` count per document, `cost`, `repeats: 3` |
| `advscale` | Does the Advanced cell hold the ceiling on the documents where it is the only complete option (400 rows to 66 pages)? | `completeness_recall`, `cell_accuracy`, `conf_coverage` and `cost`, `repeats: 2` |

`kv_form` belongs to a different document class, so suites naming it need a second
invocation with `--class kv_form` (configs are per class; the harness prints which docs
it skipped and why).

### Which models are actually measured

"Selectable in the product" and "covered by the published guidance" are different
things, and the difference is the **`extraction_model` sweep** — the one-axis sweep
`full` runs (or, as for every release since v0.6.8, `coresynth --set extraction_model=<m>` once per model),
which is what the [Configuration Guidance](./config-guidance.md) §5 is computed from. A
model only appears there if it has been swept, and the table records when:

| Model | In the sweep | Measured | Note |
|---|---|---|---|
| Nova Lite | ✅ (on `simplegrid`) | ✅ 2026-11-07, v0.6.14 · 2026-11-26, v0.6.16 · re-measured **2026-12-31, v0.7.1** (`simplegrid`, 63 runs, 56 of them Pipeline mode, all completed; [scope](./config-guidance.md#scope-of-this-edition)) | recall **0.539**, cell accuracy 0.695 over 9,820 cells (v0.7.1), against the same matrix's Sonnet 4.6 control at 1.000 over 35,278. Completes every run and returns about half the rows (no run above 400 rows complete); wrong on 11–15% of values even at 100 rows. Simple mode only — it cannot run the agentic path ([#895](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/895)), so it is measured on the simple-mode `simplegrid` matrix rather than `coresynth` — [guide §5.1](./config-guidance.md#51-extraction-model--the-full-grid) |
| Nova Pro | ✅ (on `simplegrid`) | ✅ 2026-11-09, v0.6.14 · 2026-11-26, v0.6.16 · re-measured **2026-12-31, v0.7.1** (`simplegrid`, 63 runs, 56 Pipeline mode, all completed; [scope](./config-guidance.md#scope-of-this-edition)) | recall **0.564**, cell accuracy 0.853 over 10,936 cells (v0.7.1); the same under-return shape as Nova Lite, and simple mode only for the same reason |
| Claude Sonnet 4.6 | held as the sweep's control | ✅ v0.6.14 and v0.6.16 · re-measured **2026-12-31, v0.7.1** (`core` 985 rows including both reference corpora, `simplegrid`, `scaling`, `cost`, `intconf`, the classification and confidence sweeps, `sizerab`, `midetectadv`, `advscale`; [scope](./config-guidance.md#scope-of-this-edition)) | the fixed baseline every sweep varies against, and the model of §2–§4 and §7. On v0.7.1 it accepted the 66-page `scale_3200` in simple mode and returned all 3,200 rows with 3% of them confidence-scored, where earlier releases refused it |
| **Claude Sonnet 5** (default) | ✅ | ✅ v0.6.14 and v0.6.16 · re-measured **2026-12-31, v0.7.1** (`coresynth` 147 runs, plus `cost`, `advverify`, `astravalue`, `astracap`; [scope](./config-guidance.md#scope-of-this-edition)) | 133 of 133 Pipeline-mode runs completed, recall **0.9876** over 81,154 cells (v0.7.1) — all of the shortfall two simple-mode runs on the 17-page document that returned 141 of 800 rows, each `COMPLETED` and flagged; 1.0000 in advanced mode. On the 66-page document simple mode is now accepted and truncated to 10 and 43 rows. Its `pricing.yaml` rows carried Sonnet 4.6's rates, 1.5× its published price, until [#1830](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1830); figures from v0.6.16 on are at the published rates |
| Sonnet 5 `:1m` | ✅ | ✅ v0.6.14 and v0.6.16 · re-measured **2026-12-31, v0.7.1** (`coresynth`, 147 runs; [scope](./config-guidance.md#scope-of-this-edition)) | recall 0.9720, cell accuracy 0.9999 over 77,832 cells (v0.7.1) — the same simple-mode truncation as Sonnet 5, more often (4 of 14 runs short on the 17-page document, one of them reported only as `extraction_row_count_unverified`). Its pricing history is Sonnet 5's. The 1M window rescued no request on this corpus |
| **Claude Sonnet 5.6** | ✅ (added to the `extraction_model` sweep in December 2026) | ✅ **first measured 2026-12-31, v0.7.1**** (`coresynth`, 147 runs; [scope](./config-guidance.md#scope-of-this-edition)) | 133 of 133 Pipeline-mode runs completed at recall **1.0000** and cell accuracy **1.0000** over the full 83,790 cells for **$60.59** (v0.7.1) — the only standard-price arm at ceiling on every document, including 14 of 14 simple-mode runs on the 17-page document, at about the default's cost ($61.76). Its per-token rates in `pricing.yaml` equal Sonnet 5.5's (input and output as Sonnet 5, cache reads half). It **rejects** a forced `toolChoice` (its `force-on` cell measures the prose path), its thinking **cannot be disabled**, it accepts all five `reasoning_effort` levels, and its default window is 1M with no `:1m` id — [guide §5.1](./config-guidance.md#51-extraction-model--the-full-grid) |
| **Claude Opus 5** | ✅ | ✅ v0.6.14 and v0.6.16 · re-measured **2026-12-31, v0.7.1** (`coresynth`, 147 runs; `opus55value` not re-run; [scope](./config-guidance.md#scope-of-this-edition)) | 133 of 133 at recall **1.0000** and cell accuracy **1.0000** over the full 83,790 cells, $119.14 over the grid (v0.7.1) — 1.97× Sonnet 5.6 for the same result |
| **Claude Opus 5.5** | ✅ (`extraction_model` sweep + the `opus55value` pair) | ✅ v0.6.14 and v0.6.16 · re-measured **2026-12-31, v0.7.1** (`coresynth`, 147 runs; `opus55value` not re-run, its v0.6.16 figures stand; [scope](./config-guidance.md#scope-of-this-edition)) | 133 of 133 completed at cell accuracy **1.0000** over 81,990 cells and recall 0.9906 for **$93.89** (v0.7.1), 21% below Opus 5 with both at the `us.` regional band. Two short runs: 0 of 800 rows with structured outputs on the 17-page document (`extraction_incomplete`), and 300 of 400 on an advanced Textract LAYOUT run reported only as `extraction_row_count_unverified`. ⚠️ **The `forcing` axis has no measurement for it**: it rejects a forced `toolChoice`, so its `force-on` cells run the prose path. Thinking cannot be disabled; every benchmark cell sends `reasoning_effort: low`, the shipped extraction default |
| **Claude Opus 5.6** | ✅ (added to the `extraction_model` sweep in December 2026) | ✅ **first measured 2026-12-31, v0.7.1**** (`coresynth`, 147 runs; [scope](./config-guidance.md#scope-of-this-edition)) | 133 of 133 at recall **1.0000** over 83,790 cells and cell accuracy **0.9925** for $98.51 (v0.7.1) — all of the accuracy gap its `enforce-off` cell, where with validation off one of the two scored columns is wrong on every row of two documents; 1.0000 everywhere else. 1.63× Sonnet 5.6. It shares Sonnet 5.6's four behaviours above. `pricing.yaml` prices its `us.` id at the Opus 5.5 `us.` rates, so the two compare directly |
| **OpenAI GPT-6 Astra** | ✅ | ✅ v0.6.14 and v0.6.16 · re-measured **2026-12-31, v0.7.1** (`coresynth` 147 runs, `astravalue` 100, `astracap` 12; [scope](./config-guidance.md#scope-of-this-edition)) | 133 of 133 completed, recall 1.0000 and cell accuracy **0.9925** over 83,790 cells (v0.7.1) — all of it the `enforce-off` cell, where with validation off it emits amounts as strings; $150.25, a **lower bound** (long-context band above 272,000 input tokens; its simple-mode figures are exact). On the 26-page `dense_250` in simple mode it returns no usable row key on 10 of 10 runs, with nothing reporting a problem, and it refuses the 66-page document in simple mode — [guide §5.2](./config-guidance.md#52-is-a-premium-model-worth-it) |
| `global.openai.gpt-6-astra` | ❌ deliberately; measured in `astravalue` only | ✅ v0.6.14 and v0.6.16 · re-measured **2026-12-31, v0.7.1** (20 runs; [scope](./config-guidance.md#scope-of-this-edition)) | same weights, cheaper: $20.64 against `us.`'s $27.40 over 13,000 cells (v0.7.1), $16.46 against $20.30 on the warm repeats; same simple-mode failure on `dense_250` |
| Claude Haiku 4.5 (classification only) | ❌ not on the axis (see below) | 2026-09-12, **v0.6.8** (133 runs) — not re-measured | reproducible on demand with `--set classification_model=haiku45` |
| **Claude Haiku 5.5** | ✅ (`extraction_model` **and** `classification_model` sweeps) | ✅ v0.6.14 and v0.6.16 · re-measured **2026-12-31, v0.7.1** (extraction sweep 147 runs, classification sweep 147 runs; [scope](./config-guidance.md#scope-of-this-edition)) | **Extraction:** 133 of 133 Pipeline-mode runs completed, recall 0.9645, cell accuracy 0.9997 over 77,630 cells (v0.7.1) — at ceiling on every document of 100 rows or fewer, at **0.38× the default's simple-mode cost** there, a true measurement because no such request crossed its price band; short on 5 runs above 100 rows in simple mode, three of them returning no rows. **Classification:** 133 of 133 sections correct, indistinguishable from the Nova 2 Lite default (131 of 133). ⚠️ **Advanced-mode and grid costs cannot be quoted**: Anthropic prices it in two prompt-length bands (5× on every token type above 100,000 input tokens) while `pricing.yaml` holds one flat rate, so every figure that includes an advanced run is a lower bound and carries no ratio. It accepts `reasoning_effort` and a forced `toolChoice`; its prompt-cache minimum is 512 tokens |
| **Claude Sonnet 5.5** | ✅ | ✅ v0.6.14 and v0.6.16 (first measured v0.6.12) · re-measured **2026-12-31, v0.7.1** (`coresynth`, 147 runs; [scope](./config-guidance.md#scope-of-this-edition)) | 133 of 133 completed, recall **0.9049** (v0.7.1) — **13 of its runs return 2–20 rows of a 400- or 800-row list**, all in simple mode, **2 of them with no completeness issue**, although [#1494](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1494) is closed; complete in advanced mode on every run. Do not use it in simple mode for lists of a few hundred rows. Its per-token input and output rates are **identical** to Sonnet 5's ($2.20/$11.00 per 1M, `us.`/`eu.`) with cache reads at half. It **rejects** a forced `toolChoice`, its default window is 1M with no `:1m` id, and its prompt-cache minimum is 512 tokens |
| xAI Grok 4.6 | ❌ | — | not yet measured — see `docs/grok-models.md` for its documented capabilities |

The classification-model axis (Nova 2 Lite default · Sonnet 5 · Haiku 5.5) and the
confidence-model axis (Nova Lite default · Nova 2 Lite · Sonnet 5) were **both swept in
full on v0.6.14, on v0.6.16 and again on v0.7.1** — three arms each, 133 Pipeline-mode runs per arm, most recently on 2026-12-31. The guide's §5.3 and
§5.4 report them.

⚠️ **Haiku 4.5 is not on the classification axis**, and that is deliberate rather than an
omission: `config_matrix.yaml` sweeps `haiku55` and states that `haiku45` is not swept, so
that the axis stays "the same width as before plus one". Both remain axis *values*, so a
named cell or an explicit `--set classification_model=haiku45` covers the 4.5-vs-5.5 pair
on demand, and `advsplitcost__classification-model-haiku45` is a committed result to diff
against. **Read the axis in `config_matrix.yaml`, never a prose list of it** — this
paragraph, the release-validation skill's own copy of the same axis, and a finding in the
v0.6.11 prerelease record each drifted from it independently.

Two numbers the `classification_model` sweep does **not** produce, and which the
guidance for that axis needs: per-page **classification accuracy** and
**confidence calibration separation** (`mean(conf | right) − mean(conf | wrong)`,
[#673](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/673)).
Those come from a separate driver, `benchmarks/harness/run_classification_bench.py`,
which runs a real multi-class corpus with per-page ground truth instead of the
synthetic single-class documents `run_matrix.py` launches — so a model added to the
axis above must also be added to that script's own `MODELS` map. Haiku 5.5 is in both.
Run the Haiku pair as one measurement:

```bash
AWS_PROFILE=default python3 benchmarks/harness/run_classification_bench.py \
    --stack <STACK> --testset docsplit --n 20 --models haiku45,haiku55 --mode topk
```

The separation is the number to read first on a model this cheap: high
`class_accuracy` with a confidence that does not separate right answers from wrong
ones is worse for a user than lower accuracy with an honest confidence, because the
escalation path acts on the number.

#### Comparing classification *configurations*, not just models

The same driver crosses the models with named combinations of
granularity, modality and `classification.strategy` via `--variants` (see `VARIANTS` in the script for the
list). **It has run three times at a size that can show direction: all seven variants, 20
DocSplit packets, Nova 2 Lite, on v0.6.13 (2026-10-31), v0.6.14 (2026-11-10) and v0.6.16
(2026-11-28)**, reported in [guide §5.6](./config-guidance.md#56-classification-granularity-modality-and-strategy)
with the data in `benchmarks/results/v0.6.16/clsvariants/`. Over the 20 packets, all scored by
every variant on v0.6.16, the `combined` packet-granularity variants reproduced 0.557–0.736 of
section boundaries against 0.501 for the page-granularity default, at 27–54% of its
classification cost per page, and page-level `split_then_classify` beat the default on all three accuracy
columns at the default's cost per page, with a confidence that barely separates right from
wrong; the image-bearing packet variants no longer fail long packets
([#1676](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1676)).
⚠️ **That is one model, one run per packet and 20 documents**, and the runs disagree on the
order of the variants by more than one packet's worth, which is enough to measure the
direction of the boundary effect and not enough to rank the variants against each other, so
[#1513](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1513)'s
aim — a recommendation to change the shipped default — still needs a second model and
repeats. The advice in
[Classification](../classification.md#choosing-granularity-modality-and-strategy) is now
measured on the boundary and cost side and still reasoned on the accuracy side.

```bash
# Is packet granularity cheaper, and does it cost accuracy?
AWS_PROFILE=default python3 benchmarks/harness/run_classification_bench.py \
    --stack <STACK> --testset docsplit --n 20 --models nova2lite \
    --variants page-both,packet-both,packet-text --estimate
```

Three things about reading the result:

- **`boundary_accuracy` and `label_accuracy`, not overall section accuracy.**
  `split_accuracy_without_order` requires a section to match on both its page
  range *and* its class, so it cannot show a granularity winning on boundaries
  while losing on labels — and those two call for different fixes. The
  decomposition is exact: `split = boundary × label`.
- **Cost per document *and* per page.** Per-page flatters packet granularity on
  long packets and per-document flatters page granularity on short ones;
  whichever you quote alone will argue for the setting it favours.
- **`classification_by_context`** carries the per-stage tokens, cost and Lambda
  invocation count, so a split-then-classify cell shows whether the money went to
  `Splitting` or `SectionClassification`.
  ⚠️ **Two counts, and the obvious reading of the first one is wrong.**
  `lambda_invocations_per_document` counts Lambda invocations: a 6-page document
  at `page` granularity makes six Bedrock calls inside **one** invocation, so it
  reads `1.0` for `page` and `packet` alike, and in a split-then-classify run the single
  invocation lands under `Classification` while the spend lands under
  `Splitting`/`SectionClassification`, which therefore read `0.0`.
  **`bedrock_calls_per_document`** is the figure the N-calls-to-one claim is
  about, and it is per stage — a split-then-classify page-granularity run over a 6-page
  document measured 6 splitting calls and 6 section classification calls. ⚠️ It is `None` rather
  than `0` when nothing carried a request count, because not every metering entry
  does and "made no calls" is a different claim from "not metered".
  **`classification_output_tokens_per_page`** separates the granularities too,
  and on a more robust basis — it is a mechanical consequence of how many answers
  the model emits rather than of a request count the runtime may or may not
  record. ⚠️ It is still a metering figure, so like the cost figures it is
  computed over the documents whose metering read, not over every document
  scored; compare `n_docs` with the `read(s) FAILED` line to see whether that
  was all of them. Page granularity emits a verdict per
  page, measured at 216.7 against 45.7 for `packet-text` on the same 8-document
  `docsplit` corpus. ⚠️ A token count from a corpus that small is a reliable
  signal — it is a mechanical consequence of how many answers the model emits —
  in a way the accuracy figures from the same run are not. Do not read the one as
  licensing the other.

⚠️ **The matrix is multiplicative and cells drain one at a time** — deliberately,
since a page cell and a packet cell issue very different call volumes for the
same documents, and run concurrently the page cell's per-page burst throttles
the packet cell it is being compared against. `--estimate` prints the document
count before you commit the wall-clock.

The premium cells below live in their own `model_premium_cells` registry, **not** in
`core_cells`, because `core_cells` feeds `core` / `coresynth` / `corefast` / `full`:
putting seven model-pinned cells there inflated the standard grid by 37% and — on the
longest fixtures (`scale_3200`, 66 pages) — added cells that are *expected* to fail, which makes a
release regression gate unreadable.

### Is a premium model worth it?

A model-price question is a **ratio**, so this pair is built to be able to answer
"no". It compares Claude Sonnet 5 against OpenAI GPT-6 Astra (5× the per-token input and output price)
with only `extraction.model` differing.

**Size a fixture by page count, not by text.** This is the finding that shaped the
suite, and it cost five wasted runs to learn. What Simple mode sends is dominated by
**page images**, not OCR text, and what an image costs depends on the model family.
For one 300-DPI Letter page (2550 × 3300):

| | Claude Sonnet 5 | GPT-6 Astra |
|---|---|---|
| the page image, sent at full size (20 pages or fewer in the request) | **4,784** (reported 4,761) | **9,984** (reported 9,984) |
| the page image, clamped to 2,000 px (more than 20 pages in the request) | **4,032** (reported 3,999) | **3,705** (by its rule; not measured) |
| the OCR text of that same page | ~600 | ~600 |

The figures are each family's documented rule as `bedrock.model_utils.estimate_image_tokens`
applies it, checked against the usage Bedrock reported for the same pages (us-west-2,
2026-12-25); the full per-family table is under the pre-flight estimate in
[Extraction and confidence](../extraction-and-confidence.md). Bedrock caps every image in
a request of more than 20 images at 2,000 px per side, so a long document's pages cost
less each than a short one's. A page therefore costs about 5,400 tokens on Sonnet 5 and
10,600 on Astra up to 20 pages, then about 4,600 and 4,300. Against the whole input
window, which is what one Simple-mode request must fit, that puts the token ceiling at
**about 43 pages for Sonnet 5** (200K) and **about 240 for Astra** (1.05M). The measured
results agree for Sonnet 5 at 26 pages: in one request it returned every row of the 26-page
`dense_250` on 5 of 5 runs. At 66 pages they do not: on v0.7.1 Sonnet 5 accepted
`scale_3200` in one request and returned 10 and 43 of its 3,200 rows, where earlier releases
refused it. Each of those runs metered 388,240 extraction input tokens, about 5,900 a page and
almost twice the 200,000-token window `config_library/model_config_limits.yaml` records for
Sonnet 5, with 835 and 2,320 output tokens; whether that was one request or several, and what
lets it through on this release, was not established.

The 81-page and 164-page fixtures the suite first used were refused by both models, and
their logged estimates (964,223 and 1,971,931 tokens) came from the retired estimate of
(width × height) / 750 per image, about 11,220 tokens a page on every model. By Astra's
own rule the 81-page request is about 350,000 tokens, well inside its window, so Astra's
refusal of it was not the token window; Bedrock's limit on a request's size in bytes is
the likelier cause, and it was not re-measured. Four documents separate the two things a
frontier model can actually be paid for (sizes assume ~600 OCR tokens a page on either model):

| Doc | Size (Sonnet 5 / Astra) | What it isolates |
|---|---|---|
| `small_narrow` | 3 pages, ~16K / ~32K | **Control.** An ordinary document where the cheaper model is already at ceiling. Astra should *lose* here on cost-per-correct-field; if it doesn't, the suite is broken |
| `med_narrow` | 9 pages, ~48K / ~95K | **Size that still fits both.** Guards against crediting a capacity win that was never needed |
| `large_narrow` | 17 pages, ~92K / ~180K | Fits both windows; the first cell where Sonnet 5 in one request can return a **partial list** (5 of 13 complete on v0.6.14, 12 of 14 on v0.7.1's grid and 5 of 5 in `astravalue`) while Astra has returned all 800 rows on every run since v0.6.14 |
| `dense_250` | 26 pages, ~120K / ~112K | **Maximally difficult** — 8 columns, 4 interleaved lists, long free text, 15% OCR noise, typed value truth |
| `scale_3200` (`astracap`) | 66 pages, ~306K / ~284K | Over Sonnet 5's window by the image rule, inside Astra's. Neither model extracts it whole in simple mode: Astra refuses it, for a cause other than the token window (not re-measured), and on v0.7.1 Sonnet 5 accepts it and truncates it |

Two things to know before reading the output:

- **Sharding is the alternative to buying a bigger window.** On the agentic path the
  5-page-per-shard default is a *timeout* guard, not a context proxy — its field doc
  says a roomy token budget "must NOT collapse a large doc back into one giant shard",
  and `0` is documented as unsuitable for large docs. So neither suite runs an
  unbounded arm (it would measure a Lambda timeout); `astracap` instead adds
  `astra-adv-wide` / `sonnet5-adv-wide`, which raise it to 25 pages — the tuning a
  user could adopt. If sharded Sonnet 5 matches Astra's completeness for less, the
  honest recommendation is "shard, don't buy".
- **`repeats: 5` also measures Astra's implicit prompt caching**, the one mechanism
  that can close a 4× gap: runs 2–5 re-send an identical prefix, so
  `cacheReadInputTokens` should be non-zero from the second run and cost per document
  should fall. Read the per-run series — a mean hides it. Astra needs no
  `<<CACHEPOINT>>` marker (and rejects an explicit one).

**The deciding metric is cost per correctly-extracted field**, not accuracy and not
cost. A premium model earns its price only where the accuracy gap is large enough that
the cheaper model would need human review to close it. If accuracy ties, the answer is
the cheaper model.

### Is the newer Opus cheaper for the same result?

The same method, one generation apart: Claude Opus 5.5 against Claude Opus 5, with only
`extraction.model` differing. The comparator is Opus 5 rather than the shipped default
because the claim under test names it — Opus 5.5 is cheaper per token, has cheaper cache
reads, and is said to use fewer tokens for the same task — and a ratio needs its
denominator run on the same documents, on the same stack, in the same window.

**Three multipliers compound, so the rate card cannot predict the answer.** Input and
output are 0.8× Opus 5's ($4/$20 per 1M against $5/$25). A cache read is 0.05× input
rather than the 0.1× every other model in `config_library/pricing.yaml` uses, so cached
reads are 0.4× Opus 5's per-token cost, not 0.8×. And "fewer tokens" is a third factor
the price list says nothing about. The rate card alone predicts about −20%; anything
beyond that is the token claim, and anything short of it is worth explaining before it
is published.

Those rates are the `global.` band, and the figures below were priced at it for both
models, because both `us.` rows carried it when they were measured. Both `us.` rows now
carry the regional band, 1.1× the global one ($4.40/$22.00 for Opus 5.5 since
[#2812](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2812),
$5.50/$27.50 for Opus 5 since
[#2852](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2852)),
so a new run of this pair prices them at one band again and keeps the 0.8× ratio; its
absolute costs are 10% above the figures below.

| Doc | Size | What it isolates |
|---|---|---|
| `small_narrow` | 3 pages, ~35K | **Control.** Both models are already at ceiling, so a cost delta here is the rate card and nothing else |
| `med_narrow` | 9 pages, ~108K | 3× the size, still one request in simple mode: where a per-token difference is large enough to read |

Three things to know before reading the output:

- **The documents are a deliberate subset of `astra_docs`.** `large_narrow` (17 pages)
  and `dense_250` (26 pages) are in that set because Astra's window reaches them and
  Sonnet 5's does not — that asymmetry *is* the Astra finding. Opus 5 and Opus 5.5
  share one window and one sizing budget, so both simple-mode arms would be refused on
  both documents: an A/B whose two arms fail identically measures nothing and is still
  billed. The ceiling question belongs to `astracap`, which already owns it.
- **Both arms run at `low` reasoning effort, so the pair is matched on effort.** No cell
  names `reasoning_effort`, so every cell inherits `default_cell`'s `low`, and the
  generated configuration sets `extraction.reasoning_effort: low` on all four. The
  v0.6.16 run records it: `rows[].resolved.reasoning_effort` is `low` on all 40 rows of
  `opus55value` and on all 133 rows of each of the two `coresynth` Opus arms. The models'
  own defaults (`medium` for Opus 5.5, `high` for Opus 5, per the model cards) therefore
  never applied to these figures. The shipped extraction default is also `low`
  (`lib/idp_common_pkg/idp_common/config/system_defaults/base-extraction.yaml`), and no
  preset in `config_library/unified/` overrides it, so this is also what a user who
  switches the model and changes nothing else gets. How the pair compares at a higher
  effort is not measured; re-run with `--set reasoning_effort=medium` or `high` to
  measure it.
- **`repeats: 5` is what makes a cost claim sayable at all**, for the same reason
  `astravalue` uses it: agentic cost is non-deterministic (turn-count spreads around 4×
  have been observed), so a single draw per cell cannot resolve a cost *difference*.
  It also exercises the cache-read rate that is half of the price story — runs 2–5
  re-send an identical prefix, so read the per-run series rather than the mean.

**Forcing cannot be part of this comparison.** Opus 5.5 rejects a forced `toolChoice`,
so with `extraction.forced_tool.enabled` on it falls back to the prose schema and
records the reason in the section metadata, while Opus 5 forces normally. A `forcing`
A/B built on Opus 5.5 would show a delta of zero for a reason that has nothing to do
with forcing.

> **Picking the extraction model.** The committed `default_cell` holds `extraction_model` at
> a **cross-version control** so the release A/B runs on a model every compared release can
> invoke. A single-release study should instead use the product default —
> `make_configs.py --set extraction_model=sonnet5`. Mixing the two is how a
> model-dependent behaviour can look like a code change.

> **Why `corefast` for release comparisons.** Advanced (agentic) mode + granular
> assessment on ≥400-row list documents can exceed the 900 s assessment-Lambda timeout
> on older releases (e.g. v0.5.16), which then retry for hours before failing. A grid
> that must complete on **both** the old and new release therefore uses the ≤100-row
> `corefast` docs. Larger-doc behavior is covered by the single-release `coresynth`/`scaling`
> suites against the current release only.

> **Why `corefast` runs 3 repeats.** Accuracy is stable at `repeats: 1`, which is why the
> broad grids stay there — but the release gate answers a different question: not "how
> accurate is this config" but "**did the release change anything**". At one sample a
> non-deterministic agentic outcome is indistinguishable from a regression, and that is not
> hypothetical: the v0.6.5 fix verification reported a new FAILURE and a −0.143 accuracy drop
> from a `repeats: 1` grid, and **neither reproduced**. Three samples let `--compare` reason
> about failure *rates* and mean-vs-spread instead of a single draw. The spend is bounded
> because `corefast` is deliberately the cheap ≤100-row subset. Do **not** raise
> `core`/`coresynth`/`full` to match — they include the 400/800-row documents.

## Regression thresholds

`aggregate.py --compare` compares per **(cell, doc)**, aggregating across repeats:

- **Failures** — compared as *rates*. `1/3 → 1/3` is the same behaviour, not a new failure;
  `0/3 → 3/3` is a regression. A partial increase (`1/3 → 2/3`) is reported but tagged
  *confirm before believing*, because both sides fail sometimes.
- **Accuracy / completeness** — mean-vs-mean, and the delta must exceed the run-to-run
  spread observed within that (cell, doc) on either side. Thresholds: accuracy ±0.02,
  calibration-separation −0.03.
- **Cost** — mean-vs-mean, +15%, likewise against the observed spread. Agentic cost varies
  ~4× run-to-run, so a single sample cannot resolve a cost difference at all.
- Anything that clears the threshold but not the spread prints as `~ … INCONCLUSIVE, add
  repeats` and is **excluded from both verdict lists** rather than counted as a finding.
- Failed runs are excluded from quality means, so a failure already reported as a failure
  cannot also manufacture an accuracy regression.

With `repeats: 1` this is identical to the old per-run comparison (mean = the single value,
spread = 0). A second, **variance-aware** pass then re-judges cost and quality at the *cell*
level across documents.

> The n=1 limitation this replaces bit at v0.6.5 — see
> [releases/v0.6.5.md §3.1](./releases/v0.6.5.md) for what it cost.

## Reproducibility and reporting rules

- Each results directory records the exact commit, the deployed stack version (read from the
  stack's CloudFormation `Description`, **not** the local git HEAD — those differ whenever a
  run targets a published template), stack name, model IDs, pricing hash, and date.
- Failures are reported explicitly; accuracy is never averaged over only the docs that
  completed without saying so (advanced/large runs are survivorship-sensitive).
- Any cell capped or skipped for cost is logged in `meta.json`, never silently dropped.
- Costs are **estimates** from `pricing.yaml` (intro pricing may apply); the rate date is stated.

## Maintaining the release audit trail — one command per release

Each release cycle, produce one new audit-trail entry comparing the **previous
published release** to the current **`develop`** prerelease:

```bash
make benchmark-release VERSION=0.6.0 PREV=0.5.16
```

This single target (see the repo `Makefile` and the `run-benchmarks` skill):

1. Deploys / reuses a stack from the **published PREV** template, runs `corefast`
   (native-upload configs, held at a shared control model both versions can run).
2. Upgrades the **same stack** in place to `develop` HEAD (`--from-code --clean-build`)
   and re-runs `corefast` with **byte-identical** configs (only the code version differs).
3. Aggregates both, diffs them, and scaffolds
   `docs/benchmarking/releases/v<VERSION>.md` from the template + appends a row to the
   [audit-trail index](./releases/).
4. Promotes the PREV summary to `benchmarks/results/baseline.json`.

Commit the new `docs/benchmarking/releases/v<VERSION>.md`, its figures under `images/`,
the `benchmarks/results/{vPREV,vVERSION}/corefast/` data dirs, and the updated
`baseline.json` and `releases/README.md`. That is the durable, per-release audit trail.

> **Retention.** `benchmarks/results/` keeps **one complete set per release** and nothing
> else: the `corefast` A/B grid behind each audit-trail entry. One-off suite slices
> (`config-*`, `intconf`, `advverify`, post-fix re-runs) are pruned once their finding is
> written into the prose here — the published page is the durable record, and the data stays
> recoverable from git history. Rules and recovery commands:
> [`RETENTION.md`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/benchmarks/results/RETENTION.md).

> The step-by-step mechanics (and the cross-version config-compatibility handling the
> harness performs) are documented in the `run-benchmarks` skill and
> `benchmarks/matrices/METHODOLOGY.md`.

## Re-measuring Benchmarks by Problem Set each release

[Benchmarks by Problem Set](../benchmark-guidance/index.md) recommends configurations as
Configuration Guidance does, so both are re-measured on the same release. One command
re-runs its benchmarks on a deployed stack, collects their results files and renders
the pages:

```bash
make guidance-benchmarks STACK=<stack> REGION=<region> RELEASE=<release> MEASURED="<Month YYYY>"
```

It first prints the estimated spend of each benchmark, priced from its committed
results, and runs nothing until it is given `GUIDANCE_CONFIRM=1`.
`GUIDANCE_ONLY=<IDs or page slugs>` limits it to some benchmarks. Each benchmark is run
as Test Studio runs, three per value, as before; a run that is lost or fails its
benchmark's failure limit is started again once.

Each **Finding** is pinned to the results it was written for: its release, month and a
fingerprint (a SHA-256 over the results file's cells, sample sizes and billed usage),
shown on the page beside the word Finding. A re-run updates every table and chart and
keeps the Finding's old pin, so the page says the Finding has not yet been re-confirmed
on the new results. The command then prints a comparison: for each benchmark, whether
its results moved, the figures its Finding quotes, and every pair of values whose
"measurable difference" verdict (more than twice the combined standard error) changed.
A maintainer re-reads each moved Finding against its page and re-pins it, rewriting it
where it no longer holds (`benchmarks/harness/guidance_release.py confirm`). The
comparison is part of the release validation report rather than a gate: a moved Finding
fails nothing. The `run-benchmarks` and `release-validation` skills hold the procedure.

## Discovery output quality

[Multi-document discovery](../discovery.md#multi-document-collection-discovery) groups a
collection of documents into clusters and proposes a class name and a JSON Schema for
each. This benchmark asks how close what it proposes comes to a class set that is known.

**Method.** `benchmarks/harness/discovery_bench.py` builds a collection from three
pre-deployed test sets whose class of every document is known: four documents of each of
the nine OmniAI-OCR-Benchmark formats (by each document's ground-truth class), four
RealKIE-FCC-Verified invoices and four Fake-W2 forms, 11 classes and 44 documents in
all, taken in name order so that the same stack gives the same collection. Each file is
renamed to a hash, so no file name tells the agent its class. It runs discovery
locally, with the shipped defaults (Cohere Embed v4 embeddings of each first page,
KMeans with the cluster count chosen by silhouette, Claude Sonnet 4.6 for the analysis
and the reflection, `min_cluster_size` 2), and scores discovery's own output:

- **Clustering:** how many classes it proposed against the 11 true ones; purity (the
  share of documents in a cluster whose most common true class is theirs); the adjusted
  Rand index against the true classes (1 is perfect, 0 is chance); how many true classes
  it split across clusters or merged into one; and how many documents it left as noise.
- **Classes recovered:** a true class counts as recovered when one cluster holds at
  least half of its documents and that class is the cluster's most common.
- **Names:** for each recovered class, whether the proposed name holds one of the
  class's keywords (`KEYWORDS` in the script), so `BankCheck` agrees with the bank-check
  class and `BankStatement` does not agree with the credit-card statement class.
- **Fields:** for each recovered class, the share of the preset schema's leaf fields
  whose normalized name equals, contains or is contained in a proposed leaf field name
  (four characters or more). Leaf fields are found by following nested properties,
  array items and `$ref` references into the schema's `$defs`, on both sides. This is a
  lexical lower bound: a field the agent named with a synonym does not count.
- **Cost and time:** the agent's and the reflection's Bedrock tokens, priced from
  `config_library/pricing.yaml`, and the wall-clock time of the run. The 44 embedding
  calls are counted but not priced.

**Result** (0.7.1.dev1 development build at `a78e7ec`, December 2026, us-west-2;
`benchmarks/results/v0.7.1.dev1/discovery/summary.json`). Discovery ran twice on the same
collection and clustered and named it the same way both times (the first run's output is `first-run.json` beside it,
with its field recall omitted as not comparable); the figures are from the second run, the one the field
match above was applied to. Discovery proposed 12
classes for the 11 true ones and recovered all 11, with purity 1.0 (no cluster mixed two
classes), an adjusted Rand index of 0.97 and no noise documents. The one difference from
the true set is a split: the four glossaries became two clusters of two, `Glossary` and
`InvestmentGlossary`. Ten of the 11 recovered classes had a name that agrees; the
credit-card statements were named `BankStatement`. The lexical field match found 77% of
the preset schemas' leaf fields on average, from 40% on the real-estate reports to 100%
on the credit-card statements. The run took 194 seconds and $1.19 of Claude Sonnet 4.6
(175,002 input and 37,038 output tokens).

**What it does not show.** These 11 classes look different from one another, so the
result says little about classes that look alike, such as two kinds of bank form; two
runs of four documents per class cannot give a spread; and the field figure counts
names, not whether the proposed fields extract the right values. Run it on your own collection
before you rely on discovered classes, and review every proposed schema.

## Configurations measured for GitHub issue #1842

[Issue #1842](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1842)
listed the configurations customers ask about that had no measurement. Where each
stands:

| Configuration | Where it is measured, or why it is not |
|---|---|
| Latency percentiles and throughput | TU-06, [Latency and throughput](../benchmark-guidance/token-use.md#latency-and-throughput): p50 and p95 seconds per document and pages per minute for the baseline setup |
| Blueprint mode accuracy and cost | EX-16, [Blueprint mode](../benchmark-guidance/extraction.md#blueprint-mode): Bedrock Data Automation and Textract Insights against Pipeline mode |
| Discovery output quality | [Discovery output quality](#discovery-output-quality) above |
| Classification granularity and strategy | SC-11 and SC-13 on [Splitting and Section Classification](../benchmark-guidance/splitting-and-classification.md) |
| Reasoning effort | EX-03, [Reasoning effort](../benchmark-guidance/extraction.md#reasoning-effort) |
| Grok 4.6 as an extraction model | EX-02, [Extraction model](../benchmark-guidance/extraction.md#extraction-model) |
| Few-shot examples | Out of scope for now: listed as planned (SC-06 and EX-05) on the problem-set pages, with no run yet |
| A second synthetic document class and a multi-class synthetic packet | Out of scope: the problem-set pages measure multi-class packets on DocSplit-Poly-Seq, real packets with known sections, instead of a synthetic packet |
| Claude Sonnet 4.6 as a selectable extraction model | Out of scope: Configuration Guidance measures it as the cross-release control model; the problem-set pages measure the models the presets use now |
