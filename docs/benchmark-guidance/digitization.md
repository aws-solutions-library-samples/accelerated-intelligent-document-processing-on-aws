---
title: "Digitization (OCR) Benchmarks"
tableOfContents:
  maxHeadingLevel: 3
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Digitization (OCR) Benchmarks

Digitization turns each page into page text that the later steps read.
[Digitization (OCR)](../idp-fundamentals/digitization.md) explains how it works.

We don't benchmark OCR on its own today. We measure its effect on the steps after it: each
benchmark here scores the extraction accuracy an OCR reader produces, because that is what
lands in your database. To compare readers on OCR alone, use public OCR benchmarks.

## Improving digitization

**Your definitions.** The reader doesn't use them: it reads every page the same way. When a
value is wrong, open [View Page Text](../web-ui.md#view-page-text) first. If the value is
right in the page text, the fix is in your classification or extraction definitions.

**Data quality.** Scan at 300 DPI, and turn on preprocessing for photos and poor scans. See
[Improving digitization](../idp-fundamentals/digitization.md#improving-accuracy).

**Settings.**

| Setting | What it changes | Benchmarks |
|---|---|---|
| OCR reader (`ocr.backend`) | Amazon Textract, a vision model, or a specialized OCR model | [DG-01](#ocr-reader-and-extraction-accuracy) to [DG-03](#planned) |
| Resolution (`ocr.image.dpi`) | The DPI the accelerator renders pages at | [DG-04](#page-resolution) |
| Preprocessing (`ocr.image.preprocessing`) | Cleans up shadows, uneven lighting and low contrast | [DG-05](#planned) |
| Textract features (`ocr.features`) | Tables, layout and signatures | [DG-06](#textract-features) |

## Results

<details>
<summary>What the metrics mean</summary>

- *Weighted accuracy:* Stickler's field-weighted score against ground truth.
- *Documents with every field right:* the share of documents with no wrong field.

Full definitions: Stickler's [Thresholds and Metrics](https://awslabs.github.io/stickler/Getting-Started/thresholds-and-metrics/), and [Field Weighting](../evaluation.md#field-weighting-for-business-criticality) in the evaluation guide.

[Benchmark Datasets](datasets.md) describes each dataset.

</details>

<!-- BEGIN GENERATED FAQ -->

### OCR reader and extraction accuracy

![Textract Layout only matches the other readers: weighted accuracy against cost per 1,000 documents, one point per OCR reader](../../images/benchmark-guidance/DG-01-fields.svg)

*Bands show ±2 standard errors. Cost axes differ by dataset.*

**Finding** (0.7.1, December 2026; data `sha256:906e5e559048`): Amazon Textract with Layout only is a good place to start: on RealKIE invoices it scored as well as the other readers, for a third of the cost of Textract with tables. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1, December 2026, us-west-2. Source: 18 Test Studio runs, listed in `benchmarks/results/guidance/DG-01.json`.*

On OmniAI bank checks, Textract with Layout only got every field right on 50% of checks, against 17% with Amazon Nova 2 Lite, which cost less ($4.75 against $7.94 per 1,000).

| | |
|---|---|
| **Changes** | OCR reader |
| **Everything else** | The [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices); [OmniAI-OCR-Benchmark, bank checks (20)](datasets.md#omniai-ocr-benchmark-bank-checks-20) |
| **Models** | OCR: varies (the setting under test) · Extraction: Claude Haiku 5.5, single-pass · Scoring: Claude Haiku 5.5. Classification by dataset: OmniAI, bank checks — Claude Haiku 5.5, holistic. |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | OCR reader | Weighted accuracy | Documents with every field right | OCR tokens per page | Total tokens per page | Cost per 1,000 documents (USD) | [Cost per error prevented](marginal-cost-of-error.md) vs cheapest |
|---|---|---|---|---|---|---|---|
| RealKIE | **Textract, layout only (recommended)** | 0.79 ± 0.07 | 0 ± 0 | — | 16,969 ± 282 | **$22.5 ± $0.48** | — |
| RealKIE | Textract, tables and layout | 0.8 ± 0.07 | 0 ± 0 | — | 18,465 ± 1,409 | $68.8 ± $0.14 | no measurable gain |
| RealKIE | Amazon Nova 2 Lite vision | 0.78 ± 0.07 | 0 ± 0 | 1,932 ± 184 | 16,691 ± 227 | $25.2 ± $1.74 | no measurable gain |
| OmniAI, bank checks | **Textract, layout only (recommended)** | 0.99 ± 0 | **0.4 ± 0.1** | — | **21,604 ± 102** | $7.90 ± $0.10 | $0.10 |
| OmniAI, bank checks | Textract, tables and layout | 0.99 ± 0 | 0.27 ± 0.03 | — | 22,246 ± 72 | $18.7 ± $0.04 | $0.42 |
| OmniAI, bank checks | Amazon Nova 2 Lite vision | 0.96 ± 0.02 | 0.12 ± 0.03 | 688 ± 7.48 | 21,889 ± 56 | **$4.64 ± $0.03** | — |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Page resolution

![Lower resolution saved nothing; keep 300 DPI: weighted accuracy against cost per 1,000 documents, one point per page resolution](../../images/benchmark-guidance/DG-04-fields.svg)

*Bands show ±2 standard errors.*

**Finding** (0.7.1, December 2026; data `sha256:1ac5b685ff47`): 300 DPI is a good place to start: on RealKIE invoices, 200 and 150 DPI scored no better (0.77 to 0.80 for all three). The cost differences between resolutions are small and not stable: on this release 150 DPI cost $24 per 1,000 invoices against $26 at 300 DPI, and on 0.6.15.dev1 it cost more. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1, December 2026, us-west-2. Source: 9 Test Studio runs, listed in `benchmarks/results/guidance/DG-04.json`.*

| | |
|---|---|
| **Changes** | `ocr.image.dpi` |
| **Everything else** | The [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices) |
| **Models** | OCR: Amazon Textract (Layout) · Extraction: Claude Haiku 5.5, single-pass · Scoring: Claude Haiku 5.5. |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | `ocr.image.dpi` | Weighted accuracy | Total tokens per page | Cost per 1,000 documents (USD) | [Cost per error prevented](marginal-cost-of-error.md) vs 150 DPI |
|---|---|---|---|---|---|
| RealKIE | **300 DPI (preset default)** | 0.8 ± 0.07 | 17,009 ± 643 | $25.9 ± $0.38 | no measurable gain |
| RealKIE | 200 DPI | 0.79 ± 0.07 | 16,918 ± 188 | $26.0 ± $0.08 | no measurable gain |
| RealKIE | 150 DPI | 0.77 ± 0.08 | **12,719 ± 863** | **$24.1 ± $0.23** | — |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Textract features

![Layout only scores best and costs least: weighted accuracy and documents with every field right against cost per 1,000 documents, one point per Textract features](../../images/benchmark-guidance/DG-06-fields.svg)

*Bands show ±2 standard errors. Cost axes differ by dataset.*

**Finding** (0.7.1, December 2026; data `sha256:405c64833ab3`): Layout only is a good place to start: it got every field right on 82% of W-2 forms, against 58% with the preset's tables, layout and signatures, for the lowest cost. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1, December 2026, us-west-2. Source: 24 Test Studio runs, listed in `benchmarks/results/guidance/DG-06.json`.*

| | |
|---|---|
| **Changes** | `ocr.features` |
| **Everything else** | The [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices); [Fake-W2-Tax-Forms (W-2 forms, 45 fields)](datasets.md#fake-w2-tax-forms-w-2-forms-45-fields) |
| **Models** | OCR: varies (the setting under test) · Extraction: Claude Haiku 5.5, single-pass · Scoring: Claude Haiku 5.5. |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | `ocr.features` | Weighted accuracy | Documents with every field right | OCR tokens per page | Total tokens per page | Cost per 1,000 documents (USD) | [Cost per error prevented](marginal-cost-of-error.md) vs Layout only (recommended) |
|---|---|---|---|---|---|---|---|
| RealKIE | **Layout only (recommended)** | 0.8 ± 0.07 | 0 ± 0 | — | 17,317 ± 719 | **$25.9 ± $0.56** | — |
| RealKIE | Tables, layout, signatures (preset default) | 0.79 ± 0.07 | 0 ± 0 | — | 17,351 ± 805 | $68.6 ± $0.16 | no measurable gain |
| RealKIE | Tables only | 0.79 ± 0.07 | 0.02 ± 0.03 | — | 18,791 ± 3,286 | $67.5 ± $0.91 | no measurable gain |
| RealKIE | Tables, layout, signatures, forms | 0.77 ± 0.08 | 0 ± 0 | — | 18,250 ± 682 | $270 ± $0.21 | no measurable gain |
| Fake-W2 | **Layout only (recommended)** | **1 ± 0** | **0.82 ± 0.03** | — | **18,059 ± 53** | **$7.93 ± $0.04** | — |
| Fake-W2 | Tables, layout, signatures (preset default) | 0.96 ± 0.02 | 0.58 ± 0.12 | — | 18,758 ± 130 | $18.5 ± $0.07 | no measurable gain |
| Fake-W2 | Tables only | 0.94 ± 0.01 | 0.38 ± 0.18 | — | 18,758 ± 57 | $18.5 ± $0.03 | no measurable gain |
| Fake-W2 | Tables, layout, signatures, forms | 0.96 ± 0.01 | 0.55 ± 0.06 | — | 18,733 ± 128 | $68.5 ± $0.07 | no measurable gain |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Planned

We haven't run these yet.

- Vision models as readers (DG-02)
- Specialized OCR models or Textract (DG-03)
- Image preprocessing on poor scans (DG-05)
- Scan quality (DG-07)
- Handwriting (DG-08)

<!-- END GENERATED FAQ -->
