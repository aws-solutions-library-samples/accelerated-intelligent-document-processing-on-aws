---
title: "Confidence Assessment Benchmarks"
tableOfContents:
  maxHeadingLevel: 3
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Confidence Assessment Benchmarks

Confidence assessment gives every extracted value a score, so a person reviews the values
most likely to be wrong instead of every value.
[Confidence Assessment](../idp-fundamentals/confidence-assessment.md) explains how it works.

## Improving confidence

**Your definitions.** The scoring model reads each field's description when it judges a
value. Say what a right value looks like. Mark the fields you can't do without as required:
an empty required field goes to review even though it has no score. See
[Improving confidence](../idp-fundamentals/confidence-assessment.md#improving-accuracy).

**Data quality.** Poor scans cause more extraction mistakes, and catching those mistakes is
the job confidence does. We measure it on [ConfBench](../extensions/confbench-testset.md),
which adds scan noise to real invoices.

**Settings.**

| Setting | What it changes | Benchmarks |
|---|---|---|
| Scoring mode | A separate scoring pass, scores inside the extraction call, or none | [CF-03](#separate-or-integrated-scoring) |
| Scoring model | The model that scores each value | [CF-02](#scoring-model) |
| Confidence threshold | The score below which a value goes to review | [CF-01](#planned), [CF-04](#planned) |
| Page images | Whether the scoring model sees the pages | [CF-06](#planned) |

## Results

<details>
<summary>What the metrics mean</summary>

- *AUROC:* the chance that a wrong value scores lower than a right one. 0.5 is a coin flip.
- *Calibration error:* the gap between the scores and the measured accuracy.
- *Values below threshold:* the share of values the threshold sends to review.
- *Errors below threshold:* the share of wrong values the threshold sends to review.
- *ECARB at a 30% review budget:* review the 30% of values with the lowest scores, and count how many times as many wrong values you find as a random 30% review would. 1× is no better than random, which the charts draw as a dashed line; the most possible is about 3.3×.
- *Errors caught reviewing 30% of values:* the share of wrong values a reviewer finds by
  checking the 30% of values with the lowest scores. Checking 30% picked at random finds
  about 30%.

Full definitions: Stickler's [Confidence Metrics](https://awslabs.github.io/stickler/Advanced/confidence-metrics/), which computes AUROC and calibration error.

[Benchmark Datasets](datasets.md) describes each dataset.

</details>

<!-- BEGIN GENERATED FAQ -->

### Scoring model

![Haiku 5.5 catches errors like Sonnet 5.5, at a fifth the cost: AUROC and ECARB at a 30% review budget against cost per 1,000 documents, one point per scoring model](../../images/benchmark-guidance/CF-02-fields.svg)

*Bands show ±2 standard errors. Dashed lines mark coin flip (50%, no better than chance) and random review (1×, what reviewing a random 30% of values catches).*

**Finding** (0.7.1.dev1-a78e7ec, December 2026; data `sha256:aec4fa067556`): Claude Haiku 5.5 is a good place to start. On RealKIE invoices, reviewing the 30% of values it was least sure of found 2.6 times as many wrong values as reviewing a random 30% (this ratio is ECARB). That's as many as Claude Sonnet 5.5 and Claude Sonnet 5.6, for a fifth of the cost. Amazon Nova Lite, the preset's default, did no better than a random review (1.0 times). Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1.dev1-a78e7ec, December 2026, us-west-2. Source: 15 Test Studio runs, listed in `benchmarks/results/guidance/CF-02.json`.*

Amazon Nova Lite, the preset's scoring model, caught 31%, what reviewing a random 30% finds. Amazon Nova 2 Lite caught 45%, fewer than Claude Haiku 5.5's 79%, and cost more ($31 against $26 per 1,000 invoices). Claude Sonnet 5.6 caught 81%, as many as Claude Sonnet 5.5, for $125. Synthetic W-2 forms aren't shown: after Claude Haiku 5.5 extraction a run has about one wrong value, too few to compare scoring models.

| | |
|---|---|
| **Changes** | Scoring model |
| **Everything else** | The [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices) |
| **Models** | OCR: Amazon Textract (Layout) · Extraction: Claude Haiku 5.5, single-pass · Scoring: varies (the setting under test). |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | Scoring model | AUROC | ECARB at a 30% review budget | Errors caught reviewing 30% of values | Calibration error | Scoring tokens per page | Total tokens per page | Cost per 1,000 documents (USD) |
|---|---|---|---|---|---|---|---|---|
| RealKIE | Amazon Nova Lite (preset default) | 0.51 ± 0.01 | 1.0× ± 0.1× | 0.31 ± 0.02 | 0.24 ± 0.01 | 7,883 ± 802 | 14,666 ± 815 | **$20.0 ± $0.07** |
| RealKIE | Amazon Nova 2 Lite | 0.68 ± 0.01 | 1.5× ± 0.0× | 0.45 ± 0.01 | 0.24 ± 0.01 | **4,357 ± 93** | **11,139 ± 88** | $31.0 ± $0.02 |
| RealKIE | **Claude Haiku 5.5 (baseline)** | 0.88 ± 0.04 | 2.6× ± 0.3× | 0.79 ± 0.08 | **0.16 ± 0.01** | 10,464 ± 766 | 17,249 ± 768 | $25.9 ± $0.22 |
| RealKIE | Claude Sonnet 5.5 | 0.91 ± 0.05 | 2.6× ± 0.2× | 0.78 ± 0.07 | 0.18 ± 0.01 | 9,074 ± 214 | 15,871 ± 191 | $121 ± $0.34 |
| RealKIE | Claude Sonnet 5.6 | 0.92 ± 0.06 | 2.7× ± 0.4× | 0.81 ± 0.11 | 0.18 ± 0.02 | 8,966 ± 9.76 | 15,751 ± 27 | $125 ± $0.28 |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Separate or integrated scoring

![Integrated scoring costs W-2 accuracy; off is cheapest: weighted accuracy against cost per 1,000 documents, one point per confidence mode](../../images/benchmark-guidance/CF-03-fields.svg)

*Bands show ±2 standard errors. Cost axes differ by dataset.*

**Finding** (0.7.1.dev1-a78e7ec, December 2026; data `sha256:1a170d048549`): If people review values by confidence, a separate scoring pass is a good place to start. If nobody does, turn confidence off: accuracy stayed the same and cost fell 13% to 33%. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1.dev1-a78e7ec, December 2026, us-west-2. Source: 18 Test Studio runs, listed in `benchmarks/results/guidance/CF-03.json`.*

On synthetic W-2 forms integrated scoring lowered accuracy from 0.997 to 0.98 to save $1.09 per 1,000 forms. On RealKIE invoices it ran as a separate pass anyway: the accelerator scores a document with line items in a separate pass even when integrated scoring is on.

| | |
|---|---|
| **Changes** | Confidence mode |
| **Everything else** | The [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices); [Fake-W2-Tax-Forms (synthetic W-2 forms, 45 fields)](datasets.md#fake-w2-tax-forms-synthetic-w-2-forms-45-fields) |
| **Models** | OCR: Amazon Textract (Layout) · Extraction: Claude Haiku 5.5, single-pass · Scoring: varies (the setting under test). |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | Confidence mode | Weighted accuracy | AUROC | ECARB at a 30% review budget | Extraction tokens per page | Scoring tokens per page | Total tokens per page | Cost per 1,000 documents (USD) | Median seconds per document | [Cost per error prevented](marginal-cost-of-error.md) vs Off |
|---|---|---|---|---|---|---|---|---|---|---|
| RealKIE | **Separate (recommended)** | 0.8 ± 0.07 | 0.88 ± 0.04 | 2.6× ± 0.4× | 6,684 ± 190 | 10,817 ± 2,288 | 17,501 ± 2,474 | $22.4 ± $0.43 | 32 ± 4.7 | no measurable gain |
| RealKIE | Integrated | 0.8 ± 0.07 | 0.81 ± 0.07 | 2.3× ± 0.3× | 6,803 ± 20 | 9,913 ± 518 | 16,716 ± 537 | $22.3 ± $0.21 | 32 ± 8.35 | no measurable gain |
| RealKIE | Off | 0.8 ± 0.07 | — | — | 6,787 ± 12 | — | **6,787 ± 12** | **$19.4 ± $0.03** | **15 ± 0.25** | — |
| Fake-W2 (synthetic) | **Separate (recommended)** | 1 ± 0 | **1 ± 0** | 3.3× ± 0.0× | 7,424 ± 35 | 10,697 ± 64 | 18,122 ± 65 | $7.98 ± $0.03 | 27 ± 0.12 | no measurable gain |
| Fake-W2 (synthetic) | Integrated | 0.98 ± 0.01 | 0.91 ± 0.03 | 3.3× ± 0.0× | 10,333 ± 63 | — | 10,333 ± 63 | $6.89 ± $0.03 | 24 ± 0.38 | no measurable gain |
| Fake-W2 (synthetic) | Off | 1 ± 0 | — | — | 7,426 ± 24 | — | **7,426 ± 24** | **$5.35 ± $0.01** | **15 ± 0.27** | — |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Decision model for confidence scoring

![An LLM scores confidence better than the Strands Decider 2B, for less: AUROC and ECARB at a 30% review budget against cost per 1,000 documents, one point per who scores the values](../../images/benchmark-guidance/CF-08-fields.svg)

*Bands show ±2 standard errors. Dashed lines mark coin flip (50%, no better than chance) and random review (1×, what reviewing a random 30% of values catches).*

**Finding** (0.6.15-develop-d1be93f, November 2026; data `sha256:794bbdbd5b0f`): Not yet; score confidence with an LLM, such as Claude Haiku 5.5. The Strands Decider 2B, reading page images, told right values from wrong ones less well (AUROC 0.68 against 0.80) and cost more than three times as much ($104 against $29 per 1,000 invoices). Reviewing its least-sure 30% of values found 2.0 times as many errors as a random review, against 2.5 times for Claude Haiku 5.5, too close to call. Claude Sonnet 5.5 found the most, 3.0 times, for $130. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.6.15-develop-d1be93f, November 2026, us-east-1. Source: 12 Test Studio runs, listed in `benchmarks/results/guidance/CF-08.json`.*

The decision model is the Strands Decider 2B (StrandsAgents/strands-decider-2B-qwen3.5-v1-2610, 8-bit), on an AWS Lambda function with 10 GB of memory; its cost is that function's duration, with cold starts left out. It asks one yes/no question per extracted value against each page image of the section (up to 20 pages). Extraction ran on Claude Haiku 5.5 for every value. Reading OCR text instead of page images could not be measured on this release: the accelerator sent each section's whole text in one request, longer than the 4,096 tokens the model reads, so half the invoices got no score (issue #2032). Its raw scores are not calibrated, so its calibration error depends on how often values are wrong and does not carry over to other documents.

| | |
|---|---|
| **Changes** | Who scores each extracted value: an LLM or a decision model (one yes/no question per value) |
| **Everything else** | The [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices) |
| **Models** | OCR: Amazon Textract (Layout) · Extraction: Claude Haiku 5.5, single-pass · Scoring: varies (the setting under test). |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | Who scores each extracted value: an LLM or a decision model (one yes/no question per value) | AUROC | ECARB at a 30% review budget | Errors caught reviewing 30% of values | Calibration error | Scoring tokens per page | Total tokens per page | Cost per 1,000 documents (USD) | Median seconds per document |
|---|---|---|---|---|---|---|---|---|---|
| RealKIE | **LLM · Claude Haiku 5.5 (baseline)** | 0.8 ± 0.03 | 2.5× ± 0.4× | 0.76 ± 0.11 | 0.06 ± 0.02 | 15,178 ± 673 | 22,295 ± 568 | **$29.0 ± $0.54** | 84 ± 8.54 |
| RealKIE | LLM · Claude Sonnet 5.5 | **0.9 ± 0.01** | **3.0× ± 0.0×** | **0.91 ± 0.01** | 0.05 ± 0.02 | **12,305 ± 2,129** | 19,272 ± 2,305 | $130 ± $8.39 | **52 ± 17** |
| RealKIE | Decision model · page images | 0.68 ± 0.11 | 2.0× ± 0.5× | 0.6 ± 0.14 | 0.3 ± 0.02 | — | **7,064 ± 64** | $104 ± $10.2 | 114 ± 29 |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-east-1 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Planned

We haven't run these yet.

- Routing review by confidence (CF-01)
- Confidence thresholds (CF-04)
- Classification confidence (CF-05)
- Page images for the scoring model (CF-06)

<!-- END GENERATED FAQ -->
