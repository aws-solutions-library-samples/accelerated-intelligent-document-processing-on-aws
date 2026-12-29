---
title: "How We Benchmark Configurations"
description: "How each configuration choice is measured, and what we recommend"
tableOfContents:
  maxHeadingLevel: 3
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# How We Benchmark Configurations

A benchmark measures what one configuration choice does to accuracy, cost and time, on
documents whose correct answers are known. We run every benchmark in
[Test Studio](../test-studio.md), the same tool you can run on your own documents, and
publish the results by problem set: [Digitization](digitization.md),
[Splitting and Section Classification](splitting-and-classification.md),
[Key Information Extraction](extraction.md), [Confidence Assessment](confidence-assessment.md)
and [Token Use and Cost](token-use.md).

## Choosing a configuration

Find the row that describes your documents, start from its configuration, and confirm
it on your own documents ([Measure, Tune, Re-measure](../measure-tune-remeasure.md)).
Change only what a row names, starting from the [baseline setup](#baseline-setup) that
most of these benchmarks also start from. Each row repeats the finding of the benchmark
it links to, measured on that benchmark's dataset, release and models, and names that
release. Those on 0.6.15 builds were measured in us-east-1 in November 2026, and those on
0.7.1.dev1 (`a78e7ec`) and `0.7.1-develop-94f32a9` in us-west-2 in December 2026.

| Your documents | Start from | What the benchmark measured | Benchmark and release |
|---|---|---|---|
| One form per file with a fixed layout, such as W-2 forms or bank checks | Textract with Layout only (`ocr.features`); single-pass extraction with Claude Haiku 5.5, reading the page image as well as the OCR text | On bank checks, OCR text alone scored lowest (0.89 against 0.993 with the page image as well). On RealKIE invoices no set of Textract features scored measurably better than Layout only, which cost the least. On synthetic W-2 forms, Layout only got every field right on 80% of forms, against 55% with tables, layout and signatures, and OCR text alone scored 0.92 against 0.998. | [DG-06](digitization.md#textract-features), [EX-06](extraction.md#document-modality); 0.7.1.dev1 (`a78e7ec`) |
| Invoices or receipts with up to about 100 line items | Textract with Layout only at 300 DPI; single-pass extraction (`extraction.mode: simple`) with Claude Haiku 5.5, and the schema in the prompt (structured output and the forced tool off, the default) | No model got a measurably higher weighted accuracy on RealKIE invoices, and Claude Haiku 5.5 cost the least: $22 per 1,000 invoices, against $39 to $692 for the other models. 200 and 150 DPI scored no better than 300 DPI. Below about 100 line items, single-pass scored as well as agentic extraction or better. Those $22 runs used structured output, which lost line items: with the schema in the prompt the line-item score was 0.67 against 0.51, for $27. | [EX-02](extraction.md#extraction-model), [DG-04](digitization.md#page-resolution), [EX-12](extraction.md#schema-enforcement): 0.7.1.dev1 (`a78e7ec`); [EX-01](extraction.md#agentic-or-single-pass-extraction): 0.6.15.dev1 |
| Long lists: invoices with more than about 100 line items, or statements with hundreds of rows | Agentic extraction (`extraction.mode: advanced`) with Claude Haiku 5.5. Leave table parsing off for real invoices; on clean, regular tables, try it on | On the 4 RealKIE invoices we could score with more than 100 line items, single-pass got almost no line items right, and agentic extraction got 44% to 79%. On synthetic statements, single-pass dropped rows from 400 rows (64% of rows at 400, 2% at 1,600), and agentic extraction returned every row with table parsing on. On 18 long real invoices, table parsing scored no better (line-item score 52% against 56%) and cost more. | [EX-01](extraction.md#agentic-or-single-pass-extraction), [EX-07](extraction.md#deterministic-table-parsing): 0.6.15.dev1; [EX-08](extraction.md#long-lists): `0.6.15-develop-d1be93f+fixes-2034-2035-2036` |
| Documents whose values are worked out rather than read: counted under a rule stated elsewhere, read off a chart or drawing, or decoded with the document's own terms | Single-pass extraction (`extraction.mode: simple`); move a document to agentic extraction when single-pass flags it `extraction_incomplete`. Leave the correction pass off | On ExtractBench Pro, whose documents are synthetic, single-pass with Claude Sonnet 5.5 scored 0.53 weighted accuracy against agentic's 0.34, at about the same cost. On the three documents where single-pass flagged `extraction_incomplete` it returned almost nothing, and agentic scored far higher on value F1 (23.8 to 65.1 against 0.0 to 2.5). The correction pass scored 0.40 for about 28% more cost, a gain two runs do not establish. | [EX-17](extraction.md#agentic-extraction-on-hard-documents); `0.7.1-develop-94f32a9` |
| Files that hold several documents (packets of 5 to 20 pages) | Holistic classification with Claude Haiku 5.5, reading the OCR text only | 88% of sections exactly right from the text alone, against 75% with page images as well, for $2.58 against $26 of classification per 1,000 packets. Claude Sonnet 5.5, holistic, got 91% on 20 packets for $201. | [SC-02](splitting-and-classification.md#page-images-in-the-classification-prompt): `0.6.15-develop-d1be93f+fixes-2034-2035-2036`; [SC-11](splitting-and-classification.md#holistic-or-page-by-page-classification): 0.6.15.dev1 |
| Long packets of 30 to 60 pages | Holistic classification with Claude Haiku 5.5 and a 10-page window (`window_pages`) | 67% of sections exactly right, against 62% with the default 20 pages, for $39 against $103 of classification per 1,000 packets. | [SC-04](splitting-and-classification.md#holistic-window-size-on-long-packets), [SC-14](splitting-and-classification.md#long-or-short-packets); `0.6.15-develop-d1be93f+fixes-2034-2035-2036` |
| Values that people review when confidence is low | Confidence scored in a separate pass, with Claude Haiku 5.5 | Reviewing the 30% of values it was least sure of found 2.6 times as many wrong values as a random 30%, as many as Claude Sonnet 5.5 and 5.6, for a fifth of the cost. Amazon Nova Lite did no better than a random review (1.0 times). | [CF-02](confidence-assessment.md#scoring-model), [CF-03](confidence-assessment.md#separate-or-integrated-scoring); 0.7.1.dev1 (`a78e7ec`) |
| Values nobody reviews by confidence | Confidence assessment off | Accuracy stayed the same and cost fell 13% to 33%. | [CF-03](confidence-assessment.md#separate-or-integrated-scoring); 0.7.1.dev1 (`a78e7ec`) |
| The lowest cost for the accuracy | Claude Haiku 5.5 extraction, Textract with Layout only, confidence off | $21 per 1,000 invoices, against $147 for the default, at the same weighted accuracy. Scoring confidence with Claude Haiku 5.5 raised it to $29. | [TU-04](token-use.md#lowest-cost-configuration); 0.7.1.dev1 (`a78e7ec`) |
| You want an AWS managed service to read and extract (Blueprint mode) | Pipeline mode as in the rows above; if you choose Blueprint mode, compare both services on your documents | On RealKIE invoices both services scored within the noise of Pipeline mode (0.78 against 0.79) for $162 against $22 per 1,000 invoices. On synthetic W-2 forms Textract Insights scored as Pipeline mode did and Bedrock Data Automation lower (0.95 against 1.00), each for $40 against $8 per 1,000 forms. | [EX-16](extraction.md#blueprint-mode); 0.7.1.dev1 (`a78e7ec`) |

How long a document takes and how many pages a stack processes per minute are on
[Latency and throughput](token-use.md#latency-and-throughput) (TU-06).

The rows are starting points, not guarantees. Most extraction rows rest on one kind of
document, RealKIE-FCC-Verified invoices; Blueprint mode is compared with Pipeline mode in
one benchmark only, and handwritten forms and packets with field ground truth are not
covered (see [Limits](#limits)). A result holds
for the release and models it names, and the costs are the on-demand prices in
`config_library/pricing.yaml` as of the date each page states.

## Benchmark process

1. **A test set with ground truth.** A test set is a group of documents with their correct
   answers: every field's value and, for packets, every section's pages and document class.
   Every stack loads several public test sets
   ([Pre-Deployed Test Sets](../test-studio.md#pre-deployed-test-sets)), and
   [Benchmark Datasets](datasets.md) lists the ones these pages use. Findings lead with real
   documents. Where a result comes from synthetic documents, which a program made, we label it.
   To build your own, see
   [Creating Test Sets](../test-studio.md#creating-test-sets) and
   [Draft labeling](../test-studio.md#draft-labeling-unlabeled-documents--ground-truth).
2. **One change from a baseline.** Each benchmark starts from the [baseline setup](#baseline-setup)
   and changes one setting, so the setting accounts for the difference. Each value of the
   setting is its own configuration
   ([Configuration Profiles and Revisions](../test-studio.md#configuration-profiles-and-revisions)).
3. **Repeated runs.** We [run the test set](../test-studio.md#running-tests) more than once
   for each value, on one stack and one release. Each benchmark sets how many times in its
   `runs` entry in
   [benchmarks/matrices/guidance_ablations.yaml](../../benchmarks/matrices/guidance_ablations.yaml),
   so the count differs between benchmarks. Each table states the runs and documents its
   figures rest on.
4. **Scoring.** Test Studio scores each document against its ground truth with the
   open-source [Stickler](https://github.com/awslabs/stickler) library, field by field, with
   each field's comparison method. See
   [Bulk Aggregation with Stickler](../test-studio.md#bulk-aggregation-with-stickler),
   [Field-Level Metrics](../test-studio.md#field-level-metrics),
   [Graded Packet Metrics](../test-studio.md#graded-packet-metrics-run-level) for splitting
   and [Confidence Calibration Metrics](../test-studio.md#confidence-calibration-metrics) for
   confidence.
5. **Cost and time.** Cost comes from each document's metered tokens and requests, priced at
   the on-demand rates in [config_library/pricing.yaml](../../config_library/pricing.yaml).
   Time is the median per document.
6. **Comparison.** Each table reports the mean over the runs with two standard errors. A
   difference counts as measurable only when it exceeds twice the combined standard error.
   Each result names its release, month and region, and the results file behind it.
7. **A Finding names the results it was written for.** After **Finding** come the release
   and month it was written for and a fingerprint of the results it rests on: `data`,
   then `sha256:` and 12 hexadecimal digits. The fingerprint is a hash of the measured figures in the
   benchmark's results file under
   [benchmarks/results/guidance/](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/tree/develop/benchmarks/results/guidance).
   When a benchmark is measured again, its tables show the new results at once. Until
   someone has checked the Finding against them, it says it has not yet been re-confirmed
   on the new results.

## Baseline setup

Most benchmarks start from the same configuration: Amazon Textract with Layout only;
holistic classification reading the page text and images; single-pass extraction; and
confidence scored in a separate pass, all with Claude Haiku 5.5 and no escalation.
Many of them also extract with structured output (`extraction.structured_output.enabled`,
see [Schema enforcement](../schema-enforcement.md)). The benchmarks measured on a 0.6.15
build ran a pre-release build of structured output; those measured on the 0.7.1
development build ran the shipped setting. Each benchmark names its build.
On W-2 forms structured output does not apply, because the W-2 schema exceeds its limits, so
extraction there uses the schema in the prompt. A few benchmarks, such as `EX-01` and `TU-04`, start from each dataset's own
[preset](../../config_library/unified/README.md) instead, and say so.

## Supported conclusions

A benchmark shows:

- how one setting changes accuracy, cost and time on its dataset, with every other setting
  held fixed;
- whether that change is larger than the variation between repeated runs;
- what an accuracy gain costs, as the cost per error prevented
  ([Marginal Cost of Error](marginal-cost-of-error.md));
- a configuration to start your own testing from.

## Limits

- **Your documents.** A result holds for its dataset. Confirm any choice on a test set of
  your own documents; see
  [Measure with ground truth](../idp-fundamentals/index.md#4-measure-with-ground-truth).
- **Other documents of the same kind.** Most standard errors measure how much a result moves
  when the same documents run again, not how much it would move on different documents.
- **Comparisons across benchmarks.** Each benchmark runs its own documents at its own time,
  so the same configuration can differ by a few dollars per 1,000 documents, or a point of
  accuracy, between two benchmarks. Compare values within one benchmark.
- **Synthetic documents.** The W-2 forms, the bank statements and the ExtractBench Pro
  documents are synthetic. The statements test one thing, whether every row of a long list
  comes back, on clean tables. Confirm a synthetic result on real documents of your own.
- **Combined changes.** Changing one setting at a time does not show how two changes
  interact.
- **The whole process.** No dataset we use covers every problem set at once. We measure
  splitting and extraction separately, not how a split error changes the extracted values.
- **Every cost.** Some costs are floors. Claude Haiku 5.5 bills a prompt over 100,000 tokens
  at a higher long-context rate, which we can't price for agentic extraction's calls, and a
  retried AWS Lambda attempt is billed without being metered.
- **Coverage.** The benchmarks cover Pipeline mode; Blueprint mode is compared with it in one
  benchmark, [EX-16](extraction.md#blueprint-mode). Most extraction results
  come from [RealKIE-FCC-Verified](../idp-fundamentals/benchmark-datasets.md#realkie-fcc-verified)
  invoices, real documents with checked ground truth but one kind of document. Handwritten
  forms and packets with field ground truth are not covered yet.
- **Later models and releases.** A result holds for the release and models it names.

## Terms

- **Weighted accuracy:** the share of fields right, weighted by each field's importance,
  scored with Stickler against ground truth. See Stickler's
  [Weighted Overall Score](https://awslabs.github.io/stickler/Guides/Evaluation/bulk-evaluation/#weighted-overall-score).
- **Line-item score:** the share of a list's rows extracted right: matched rows over the
  larger of the true and returned row counts. See Stickler's
  [List Score](https://awslabs.github.io/stickler/Advanced/hungarian-matching/#step-4-list-score).
- **Sections exactly right:** the share of documents in a packet split at the right pages
  and given the right class. See Stickler's
  [Classical Metrics](https://awslabs.github.io/stickler/Guides/Document_Packet_Splitting/#classical-metrics).
- **Grouping score:** a packet score from 0 to 1 for how pages are grouped and ordered, so a
  nearly right section still earns credit. See Stickler's
  [Packet Score](https://awslabs.github.io/stickler/Guides/Document_Packet_Splitting/#proposed-metrics-packet-score).
- **AUROC:** how well confidence separates right values from wrong ones; 50% is a coin flip,
  100% is perfect. See Stickler's [AUROC Calculation](https://awslabs.github.io/stickler/Advanced/confidence-metrics/#auroc-calculation).
- **ECARB (error capture at review budget):** if people review the 30% of values with the
  lowest confidence, how many times as many wrong values they find as a random 30% review
  would. 1× is no better than random; at 30% the most possible is about 3.3×. See Stickler's
  [Error Capture at Review Budget](https://awslabs.github.io/stickler/Advanced/confidence-metrics/#error-capture-at-review-budget).
- **Errors caught reviewing 30% of values:** the same review, as the share of wrong values
  found. See [Error Capture at Review Budget](https://awslabs.github.io/stickler/Advanced/confidence-metrics/#error-capture-at-review-budget).
- **Cost per error prevented:** the extra cost per 1,000 documents divided by the errors it
  removes, against the cheapest option. See [Marginal Cost of Error](marginal-cost-of-error.md).
- **Baseline setup:** the configuration most benchmarks change one setting from; see
  [Baseline setup](#baseline-setup).

## Benchmark status

<!-- BEGIN GENERATED FAQ -->

### Planned

We haven't run these yet.

- Run-to-run variation (TR-01)

<!-- END GENERATED FAQ -->
