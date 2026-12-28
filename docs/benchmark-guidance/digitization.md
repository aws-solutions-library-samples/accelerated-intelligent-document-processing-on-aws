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

**Finding** (0.7.1.dev1-a78e7ec, December 2026; data `sha256:048db8822b95`): Amazon Textract with Layout only is a good place to start: on RealKIE invoices it scored as well as the other readers, for a third of the cost of Textract with tables. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1.dev1-a78e7ec, December 2026, us-west-2. Source: 18 Test Studio runs, listed in `benchmarks/results/guidance/DG-01.json`.*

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
| RealKIE | **Textract, layout only (recommended)** | 0.79 ± 0.07 | 0.02 ± 0.03 | — | 17,035 ± 987 | **$22.4 ± $0.39** | — |
| RealKIE | Textract, tables and layout | 0.78 ± 0.07 | 0 ± 0 | — | 17,295 ± 138 | $68.8 ± $0.21 | no measurable gain |
| RealKIE | Amazon Nova 2 Lite vision | 0.78 ± 0.07 | 0 ± 0 | 2,096 ± 280 | 16,506 ± 318 | $28.4 ± $4.15 | no measurable gain |
| OmniAI, bank checks | **Textract, layout only (recommended)** | 0.99 ± 0 | **0.5 ± 0.06** | — | **21,643 ± 248** | $7.94 ± $0.19 | $0.09 |
| OmniAI, bank checks | Textract, tables and layout | 0.99 ± 0 | 0.27 ± 0.03 | — | 22,170 ± 125 | $18.7 ± $0.07 | $0.42 |
| OmniAI, bank checks | Amazon Nova 2 Lite vision | 0.96 ± 0.02 | 0.17 ± 0.03 | 687 ± 10 | 22,223 ± 555 | **$4.75 ± $0.17** | — |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Page resolution

![Lower resolution saved nothing; keep 300 DPI: weighted accuracy against cost per 1,000 documents, one point per page resolution](../../images/benchmark-guidance/DG-04-fields.svg)

*Bands show ±2 standard errors.*

**Finding** (0.7.1.dev1-a78e7ec, December 2026; data `sha256:69e2d31dd868`): 300 DPI is a good place to start: on RealKIE invoices, 200 and 150 DPI scored no better (0.79 to 0.80 for all three). The cost differences between resolutions are small and not stable: on this release 150 DPI cost $24 per 1,000 invoices against $26 at 300 DPI, and on 0.6.15.dev1 it cost more. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1.dev1-a78e7ec, December 2026, us-west-2. Source: 9 Test Studio runs, listed in `benchmarks/results/guidance/DG-04.json`.*

| | |
|---|---|
| **Changes** | `ocr.image.dpi` |
| **Everything else** | The [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices) |
| **Models** | OCR: Amazon Textract (Layout) · Extraction: Claude Haiku 5.5, single-pass · Scoring: Claude Haiku 5.5. |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | `ocr.image.dpi` | Weighted accuracy | Total tokens per page | Cost per 1,000 documents (USD) | [Cost per error prevented](marginal-cost-of-error.md) vs 150 DPI |
|---|---|---|---|---|---|
| RealKIE | **300 DPI (preset default)** | 0.8 ± 0.07 | 17,128 ± 748 | $26.2 ± $0.28 | no measurable gain |
| RealKIE | 200 DPI | 0.79 ± 0.07 | 16,679 ± 47 | $26.0 ± $0.10 | no measurable gain |
| RealKIE | 150 DPI | 0.79 ± 0.07 | **12,521 ± 465** | **$23.9 ± $0.09** | — |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Textract features

![Layout only costs least, and nothing scores measurably better: weighted accuracy and documents with every field right against cost per 1,000 documents, one point per Textract features](../../images/benchmark-guidance/DG-06-fields.svg)

*Bands show ±2 standard errors. Cost axes differ by dataset.*

**Finding** (0.7.1.dev1-a78e7ec, December 2026; data `sha256:9c3157a0403e`): Layout only is a good place to start. On RealKIE invoices no set of Textract features scored measurably better, and Layout only cost the least: $26 per 1,000 invoices, against $68 to $270. On synthetic W-2 forms it also got every field right most often, on 80% of forms against 55% with the preset's tables, layout and signatures. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1.dev1-a78e7ec, December 2026, us-west-2. Source: 24 Test Studio runs, listed in `benchmarks/results/guidance/DG-06.json`.*

| | |
|---|---|
| **Changes** | `ocr.features` |
| **Everything else** | The [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices); [Fake-W2-Tax-Forms (synthetic W-2 forms, 45 fields)](datasets.md#fake-w2-tax-forms-synthetic-w-2-forms-45-fields) |
| **Models** | OCR: varies (the setting under test) · Extraction: Claude Haiku 5.5, single-pass · Scoring: Claude Haiku 5.5. |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | `ocr.features` | Weighted accuracy | Documents with every field right | OCR tokens per page | Total tokens per page | Cost per 1,000 documents (USD) | [Cost per error prevented](marginal-cost-of-error.md) vs Layout only (recommended) |
|---|---|---|---|---|---|---|---|
| RealKIE | **Layout only (recommended)** | 0.79 ± 0.07 | 0 ± 0 | — | 16,710 ± 441 | **$26.0 ± $0.15** | — |
| RealKIE | Tables, layout, signatures (preset default) | 0.79 ± 0.07 | 0.02 ± 0.03 | — | 17,837 ± 2,116 | $68.7 ± $0.50 | no measurable gain |
| RealKIE | Tables only | 0.78 ± 0.07 | 0.02 ± 0.03 | — | 20,188 ± 2,644 | $67.9 ± $0.82 | no measurable gain |
| RealKIE | Tables, layout, signatures, forms | 0.77 ± 0.08 | 0 ± 0 | — | 18,706 ± 920 | $270 ± $0.19 | no measurable gain |
| Fake-W2 (synthetic) | **Layout only (recommended)** | **1 ± 0** | **0.8 ± 0** | — | **18,277 ± 340** | **$8.01 ± $0.05** | — |
| Fake-W2 (synthetic) | Tables, layout, signatures (preset default) | 0.96 ± 0.01 | 0.55 ± 0.1 | — | 18,922 ± 265 | $18.5 ± $0.03 | no measurable gain |
| Fake-W2 (synthetic) | Tables only | 0.94 ± 0.02 | 0.48 ± 0.09 | — | 18,818 ± 252 | $18.5 ± $0.04 | no measurable gain |
| Fake-W2 (synthetic) | Tables, layout, signatures, forms | 0.95 ± 0.02 | 0.5 ± 0 | — | 18,662 ± 50 | $68.5 ± $0.03 | no measurable gain |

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
