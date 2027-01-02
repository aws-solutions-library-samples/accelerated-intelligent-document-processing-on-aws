---
title: "Key Information Extraction Benchmarks"
tableOfContents:
  maxHeadingLevel: 3
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Key Information Extraction Benchmarks

Extraction fills your database. For each section, it returns the values of the fields you
defined for the section's document class.
[Key Information Extraction](../idp-fundamentals/extraction.md) explains how it works.

## Drivers of extraction accuracy

Two things matter more than any setting.

**Your definitions.** The model reads each field's description as its instruction. Ask for
the values your database needs, keep values that belong together (a line item's date, rate
and description) in one list, say what each field is and isn't ("the issue date, not the due
date"), and give the format you want. See
[Improving accuracy](../idp-fundamentals/extraction.md#improving-accuracy).

**Your annotations.** A wrong annotation counts as an extraction error, and in our experience
annotation errors are more than half of what Test Studio reports. Check each reported error
and fix the annotation when the extraction was right. See
[Measure with ground truth](../idp-fundamentals/index.md#4-measure-with-ground-truth).

**The dataset behind most of these results.** Most extraction results here come from [RealKIE-FCC-Verified](../idp-fundamentals/benchmark-datasets.md#realkie-fcc-verified): real invoices with ground truth that people checked for every header field and every line item. We lean on it because its ground truth is accurate and its documents are real, varied layouts, not synthetic ones. It is one kind of document, broadcast advertising invoices, many of them with long lists of line items. If your documents have few or no line items, weigh the line-item results less and confirm on your own documents.

**Settings** are what we measure:

| Setting | What it changes | Benchmarks |
|---|---|---|
| *Extraction mode* (`extraction.mode`) | Single-pass: one request per section (`simple`). Agentic: an agent that works through the section in shards (`advanced`) | [EX-01](#agentic-or-single-pass-extraction), [EX-07](#deterministic-table-parsing), [EX-08](#long-lists) |
| *Extraction model* (`extraction.model`) | The model that reads the section | [EX-02](#extraction-model) |
| Reasoning effort (`extraction.reasoning_effort`) | How long the model reasons before it answers | [EX-03](#reasoning-effort) |
| Few-shot examples | Sample documents with their correct values, added to the prompt | [EX-05](#planned) |
| Page images | Whether the model sees the pages as well as the OCR text | [EX-06](#document-modality) |
| Value coercion and schema validation | Type repair and schema checks on every record | [EX-10](#schema-validation-and-value-coercion), [EX-11](#retrying-failed-fields-with-a-stronger-model) |

## Results

<details>
<summary>What the metrics mean</summary>

- *List recall:* the share of ground-truth list cells extracted correctly; a lost row
  lowers it.
- *List precision:* the share of extracted list cells that are correct; an invented or
  misaligned row lowers it.
- *Weighted accuracy:* Stickler's field-weighted score against ground truth.
- *Documents with every field right:* the share of documents with no wrong field.
- *Completeness:* the share of a list's true rows that came back.
- *Accuracy over rows returned:* the share of the values right in the rows that came
  back.

Weighted accuracy counts a whole list as one field, so a lost row barely moves it. Read list recall for lists.

Full definitions: Stickler's [Thresholds and Metrics](https://awslabs.github.io/stickler/Getting-Started/thresholds-and-metrics/) and [Aggregate Metrics](https://awslabs.github.io/stickler/Advanced/aggregate-metrics/), and [Field Weighting](../evaluation.md#field-weighting-for-business-criticality) in the evaluation guide.

[Benchmark Datasets](datasets.md) describes each dataset.

</details>

<!-- BEGIN GENERATED FAQ -->

### Agentic or single-pass extraction

![Agentic extraction helps only on very long extractions, such as 100+ line items: line-item score per invoice against line items per invoice](../../images/benchmark-guidance/EX-01-by-size-realkie-all.svg)

*One point per invoice per extraction mode and model; each line is its running median.*

**Finding** (0.7.1, December 2026; data `sha256:57f060e1a06a`): Single-pass is a good place to start for most documents. Agentic extraction may do better on exceptionally long or complex extractions, such as invoices or receipts with many line items. On [RealKIE](../idp-fundamentals/benchmark-datasets.md#realkie-fcc-verified) invoices with more than about 100 line items, single-pass with Claude Haiku 5.5 got almost no line items right (3% or fewer), and agentic got 34% to 80%; the gain is measurable above 300 line items. Below that, single-pass scored as well, for about the same cost. Agentic costs here are a floor: we can't price its calls over 100,000 tokens, which Claude Haiku 5.5 charges more for. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on each dataset's preset, not the baseline setup.*

*Measured on release 0.7.1, December 2026, us-west-2. Source: 12 Test Studio runs, listed in `benchmarks/results/guidance/EX-01.json`.*

Single-pass scored as well as agentic or better up to 100 line items, and cost about the same there with the 5.5 models. Above 100 line items, agentic with Claude Haiku 5.5 scored as well as with Claude Sonnet 5.5 for at least $316 against $1,073 per 1,000 invoices; Claude Haiku 5.5's agentic calls over 100,000 tokens bill at its long-context rate and can't be priced from our metering, so its cost could be up to about two thirds of Claude Sonnet 5.5's. Only 5 RealKIE invoices have more than 100 line items, and Test Studio could not score the longest (1,490 items) because its evaluation step timed out.

| | |
|---|---|
| **Changes** | Extraction mode |
| **Everything else** | As each dataset's [preset](index.md#baseline-setup) sets it |
| **Datasets** | [RealKIE-FCC-Verified, all 75 invoices](datasets.md#realkie-fcc-verified-all-75-invoices) |
| **Models** | OCR: Amazon Textract (Tables, Layout, Signatures) · Extraction: varies (the setting under test) · Scoring: Amazon Nova Lite, escalating to Claude Sonnet 5. |
| **Runs** | 3 per document, per value; N = 75 documents × 3 runs |

*N = 71 invoices × 3 runs. Datasets: [RealKIE, all](datasets.md#realkie-fcc-verified-all-75-invoices). A line-item score is Stickler's score for the list: matched rows over the larger of the true and returned row counts.*

<table class="strata">
<caption>Claude Haiku 5.5</caption>
<thead>
<tr><th rowspan="2">Line items</th><th rowspan="2">Invoices</th><th colspan="2" class="group">Line-item score</th><th colspan="2" class="group">Weighted accuracy</th><th colspan="2" class="group">Cost per 1,000 invoices</th><th rowspan="2" class="group">Agentic costs</th></tr>
<tr><th class="group">Single‑pass</th><th>Agentic</th><th class="group">Single‑pass</th><th>Agentic</th><th class="group">Single‑pass</th><th>Agentic</th></tr>
</thead>
<tbody>
<tr><td>No line items</td><td>4</td><td class="group">—</td><td>—</td><td class="group">0.71</td><td>0.68</td><td class="group">$18.6</td><td>$47.1</td><td class="group">2.5×</td></tr>
<tr><td>1–20</td><td>41</td><td class="group">0.67</td><td>0.62</td><td class="group">0.84</td><td>0.84</td><td class="group">$72.9</td><td>$68.2</td><td class="group">0.9×</td></tr>
<tr><td>21–100</td><td>25</td><td class="group">0.52</td><td>0.55</td><td class="group">0.80</td><td>0.79</td><td class="group">$102</td><td>$112</td><td class="group">1.1×</td></tr>
<tr><td>101–300</td><td>2</td><td class="group">0.03</td><td>0.34</td><td class="group">0.75</td><td>0.71</td><td class="group">$250</td><td>$248</td><td class="group">1.0×</td></tr>
<tr><td>More than 300</td><td>3</td><td class="group">0.00</td><td><strong>0.80</strong></td><td class="group">0.82</td><td>0.91</td><td class="group">$741</td><td>$450</td><td class="group">0.6×</td></tr>
<tr><td><strong>All invoices</strong></td><td>75</td><td class="group">0.55</td><td>0.56</td><td class="group">0.82</td><td>0.81</td><td class="group">$111</td><td>$102</td><td class="group">0.9×</td></tr>
</tbody>
</table>

<table class="strata">
<caption>Claude Sonnet 5.5</caption>
<thead>
<tr><th rowspan="2">Line items</th><th rowspan="2">Invoices</th><th colspan="2" class="group">Line-item score</th><th colspan="2" class="group">Weighted accuracy</th><th colspan="2" class="group">Cost per 1,000 invoices</th><th rowspan="2" class="group">Agentic costs</th></tr>
<tr><th class="group">Single‑pass</th><th>Agentic</th><th class="group">Single‑pass</th><th>Agentic</th><th class="group">Single‑pass</th><th>Agentic</th></tr>
</thead>
<tbody>
<tr><td>No line items</td><td>4</td><td class="group">—</td><td>—</td><td class="group">0.80</td><td>0.84</td><td class="group">$29.7</td><td>$35.2</td><td class="group">1.2×</td></tr>
<tr><td>1–20</td><td>41</td><td class="group">0.65</td><td>0.67</td><td class="group">0.84</td><td>0.85</td><td class="group">$131</td><td>$104</td><td class="group">0.8×</td></tr>
<tr><td>21–100</td><td>25</td><td class="group">0.50</td><td>0.55</td><td class="group">0.78</td><td>0.78</td><td class="group">$218</td><td>$230</td><td class="group">1.1×</td></tr>
<tr><td>101–300</td><td>2</td><td class="group">0.12</td><td>0.31</td><td class="group">0.80</td><td>0.70</td><td class="group">$511</td><td>$407</td><td class="group">0.8×</td></tr>
<tr><td>More than 300</td><td>3</td><td class="group">0.00</td><td><strong>0.89</strong></td><td class="group">0.82</td><td>0.92</td><td class="group">$885</td><td>$1,163</td><td class="group">1.3×</td></tr>
<tr><td><strong>All invoices</strong></td><td>75</td><td class="group">0.56</td><td>0.65</td><td class="group">0.82</td><td>0.82</td><td class="group">$195</td><td>$193</td><td class="group">1.0×</td></tr>
</tbody>
</table>


*Invoices grouped by the line items their ground truth holds. Each score and cost is a mean over the row's invoices; only invoices every run of every value scored are counted, each once. The line-item score is the share of rows matched: matched rows over the larger of the true and returned row counts. Cost is each invoice's own Amazon Bedrock and Amazon Textract metering, without the invoices left out, so it can be lower than the run cost in the table above, averaged over runs that share no prompt cache; Agentic costs is agentic's cost over single-pass's for the same model. No line-item score for invoices with no line items. Bold: the better mode, where the gap exceeds twice its standard error.* Datasets: [RealKIE, all](datasets.md#realkie-fcc-verified-all-75-invoices). N = 75 invoices × 3 runs.

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

![Averaged over whole datasets, the two modes score within the noise: weighted accuracy against cost per 1,000 documents, one point per extraction mode and model](../../images/benchmark-guidance/EX-01-fields.svg)

*Bands show ±2 standard errors.*

| Dataset | Extraction mode | Weighted accuracy | Extraction tokens per page | Total tokens per page | Cost per 1,000 documents (USD) | Median seconds per document | [Cost per error prevented](marginal-cost-of-error.md) vs Agentic · Haiku 5.5 |
|---|---|---|---|---|---|---|---|
| RealKIE, all | Single-pass · Claude Haiku 5.5 | 0.82 ± 0.04 | 7,661 ± 23 | 26,356 ± 379 | $111 ± $0.34 | 54 ± 3.62 | no measurable gain |
| RealKIE, all | Agentic · Claude Haiku 5.5 | 0.81 ± 0.04 | 37,529 ± 4,337 | 48,931 ± 4,103 | **$102 ± $5.76** | 67 ± 5.18 | — |
| RealKIE, all | Single-pass · Claude Sonnet 5.5 | 0.82 ± 0.04 | **7,364 ± 41** | 27,904 ± 4,924 | $195 ± $15.5 | 56 ± 6.39 | no measurable gain |
| RealKIE, all | Agentic · Claude Sonnet 5.5 | 0.82 ± 0.04 | 24,247 ± 1,607 | 37,710 ± 1,486 | $193 ± $47.1 | 57 ± 13 | no measurable gain |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Extraction model

![Claude Haiku 5.5 scores as well as any model, for the least: weighted accuracy against cost per 1,000 documents, one point per extraction model](../../images/benchmark-guidance/EX-02-fields.svg)

*Bands show ±2 standard errors. Cost axes differ by dataset.*

**Finding** (0.7.1, December 2026; data `sha256:c994b7163bf8`): Claude Haiku 5.5 is a good place to start. On RealKIE invoices no model got a measurably higher weighted accuracy, and Claude Haiku 5.5 cost the least: $23 per 1,000 invoices, against $31 to $692 for the other models. Claude Sonnet 5.6, Claude Opus 5.6 and OpenAI GPT-6 Astra got every field right on 10% to 12% of invoices, and Claude Opus 5.5 and xAI Grok 4.6 on 8%, against none for Claude Haiku 5.5; xAI Grok 4.6 cost the least of those five, $55. Test it on your own documents.

**The economics:** On RealKIE invoices, OpenAI GPT-6 Astra scored no measurably better than Claude Haiku 5.5, so the extra $669 per 1,000 documents buys nothing measurable.

| Instead of Haiku 5.5 | Extra cost per 1,000 documents | Extra documents right per 1,000 documents | [Cost per document it gets right](marginal-cost-of-error.md) |
|---|---|---|---|
| Nova 2 Lite | +$8.41 | no measurable difference | no measurable gain |
| Sonnet 5.5 | +$63.5 | no measurable difference | no measurable gain |
| Sonnet 5.6 | +$72.1 | no measurable difference | no measurable gain |
| Opus 5.5 | +$138 | no measurable difference | no measurable gain |
| Opus 5.6 | +$138 | no measurable difference | no measurable gain |
| GPT-6 Astra | +$669 | no measurable difference | no measurable gain |
| Grok 4.6 | +$32.5 | no measurable difference | no measurable gain |

*RealKIE invoices, N = 20 documents × 3 runs. A difference within twice the combined standard error is no measurable difference. Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23.*

<details>
<summary>Details</summary>

*Measured on release 0.7.1, December 2026, us-west-2. Source: 48 Test Studio runs, listed in `benchmarks/results/guidance/EX-02.json`.*

On W-2 forms every Claude, OpenAI and xAI model scored 0.995 or better, and Amazon Nova 2 Lite 0.85. Claude Sonnet 5.6 and Claude Opus 5.6 got every field right on 95% of W-2 forms, against 78% for Claude Haiku 5.5, for $25 and $45 per 1,000 forms against $7. xAI Grok 4.6 took 44 seconds per W-2 form at the median, against 24 to 28 seconds for the others.

| | |
|---|---|
| **Changes** | Extraction model |
| **Everything else** | The [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices); [Fake-W2-Tax-Forms (W-2 forms, 45 fields)](datasets.md#fake-w2-tax-forms-w-2-forms-45-fields) |
| **Models** | OCR: Amazon Textract (Layout) · Extraction: varies (the setting under test) · Scoring: Claude Haiku 5.5. |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | Extraction model | Weighted accuracy | Documents with every field right | Extraction tokens per page | Total tokens per page | Cost per 1,000 documents (USD) | Median seconds per document | [Cost per error prevented](marginal-cost-of-error.md) vs Haiku 5.5 |
|---|---|---|---|---|---|---|---|---|
| RealKIE | Amazon Nova 2 Lite | 0.76 ± 0.08 | 0 ± 0 | **1,827 ± 543** | 16,867 ± 2,337 | $31.2 ± $5.26 | 40 ± 5.38 | no measurable gain |
| RealKIE | **Claude Haiku 5.5 (baseline)** | 0.79 ± 0.07 | 0 ± 0 | 6,785 ± 15 | 17,323 ± 1,214 | **$22.8 ± $0.82** | 29 ± 4.07 | — |
| RealKIE | Claude Sonnet 5.5 | 0.82 ± 0.07 | 0 ± 0 | 6,811 ± 47 | 19,961 ± 1,881 | $86.3 ± $2.98 | 32 ± 1.67 | no measurable gain |
| RealKIE | Claude Sonnet 5.6 | 0.86 ± 0.06 | 0.1 ± 0 | 7,021 ± 18 | 22,248 ± 994 | $95.0 ± $0.60 | 35 ± 1.01 | no measurable gain |
| RealKIE | Claude Opus 5.5 | 0.82 ± 0.07 | 0.08 ± 0.03 | 6,891 ± 14 | 21,882 ± 979 | $161 ± $0.61 | 38 ± 1.05 | no measurable gain |
| RealKIE | Claude Opus 5.6 | 0.83 ± 0.07 | 0.1 ± 0 | 6,932 ± 2.33 | 21,508 ± 523 | $161 ± $0.73 | 35 ± 2.86 | no measurable gain |
| RealKIE | OpenAI GPT-6 Astra | 0.85 ± 0.07 | 0.12 ± 0.03 | 11,228 ± 8.09 | 26,491 ± 664 | $692 ± $1.85 | 36 ± 2.44 | no measurable gain |
| RealKIE | xAI Grok 4.6 | 0.83 ± 0.07 | 0.08 ± 0.03 | 3,334 ± 27 | 16,694 ± 814 | $55.4 ± $0.92 | 33 ± 3.34 | no measurable gain |
| Fake-W2 | Amazon Nova 2 Lite | 0.85 ± 0.03 | 0 ± 0 | **4,306 ± 0.56** | 15,691 ± 444 | $8.52 ± $0.13 | 27 ± 0.93 | no measurable gain |
| Fake-W2 | **Claude Haiku 5.5 (baseline)** | 1 ± 0 | 0.75 ± 0 | 7,422 ± 15 | 18,172 ± 58 | **$7.45 ± $0.01** | 27 ± 0.23 | — |
| Fake-W2 | Claude Sonnet 5.5 | 1 ± 0 | 0.8 ± 0 | 6,254 ± 4.43 | 16,934 ± 112 | $19.9 ± $0.04 | 24 ± 0.27 | no measurable gain |
| Fake-W2 | Claude Sonnet 5.6 | 1 ± 0 | 0.95 ± 0 | 6,528 ± 9.22 | 17,250 ± 161 | $23.9 ± $0.33 | 26 ± 0.68 | $3.69 |
| Fake-W2 | Claude Opus 5.5 | 1 ± 0 | 0.87 ± 0.03 | 6,422 ± 3.59 | 17,277 ± 167 | $42.7 ± $4.85 | 28 ± 0.29 | no measurable gain |
| Fake-W2 | Claude Opus 5.6 | 1 ± 0 | 0.95 ± 0 | 6,381 ± 0 | 17,324 ± 554 | $44.0 ± $0.90 | 27 ± 0.19 | $8.22 |
| Fake-W2 | OpenAI GPT-6 Astra | 1 ± 0 | 0.82 ± 0.03 | 4,694 ± 0.54 | 15,516 ± 195 | $98.2 ± $0.02 | 23 ± 0.84 | no measurable gain |
| Fake-W2 | xAI Grok 4.6 | 0.99 ± 0 | 0.75 ± 0.06 | 5,527 ± 55 | 16,390 ± 134 | $21.1 ± $0.89 | 42 ± 5.03 | no measurable gain |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Reasoning effort

![More reasoning effort adds cost, not accuracy: weighted accuracy against cost per 1,000 documents, one point per reasoning effort](../../images/benchmark-guidance/EX-03-fields.svg)

*Bands show ±2 standard errors.*

*Fake-W2: every value scored 0.99 or higher, too easy to separate.*

**Finding** (0.7.1, December 2026; data `sha256:2517c866951b`): Low effort is a good place to start. With Claude Sonnet 5.5, medium and high effort scored no better than low on RealKIE invoices or W-2 forms, and high cost more on both. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1, December 2026, us-west-2. Source: 18 Test Studio runs, listed in `benchmarks/results/guidance/EX-03.json`.*

| | |
|---|---|
| **Changes** | `extraction.reasoning_effort`, on Claude Sonnet 5.5 (Claude Haiku 5.5 takes no effort setting) |
| **Everything else** | The [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices); [Fake-W2-Tax-Forms (W-2 forms, 45 fields)](datasets.md#fake-w2-tax-forms-w-2-forms-45-fields) |
| **Models** | OCR: Amazon Textract (Layout) · Extraction: Claude Sonnet 5.5, single-pass · Scoring: Claude Haiku 5.5. |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | `extraction.reasoning_effort`, on Claude Sonnet 5.5 (Claude Haiku 5.5 takes no effort setting) | Weighted accuracy | Documents with every field right | Extraction tokens per page | Total tokens per page | Cost per 1,000 documents (USD) | Median seconds per document | [Cost per error prevented](marginal-cost-of-error.md) vs Low (preset default) |
|---|---|---|---|---|---|---|---|---|
| RealKIE | **Low (preset default)** | 0.81 ± 0.07 | 0 ± 0 | 6,808 ± 49 | 19,167 ± 2,830 | $86.0 ± $3.01 | 41 ± 2.72 | — |
| RealKIE | Medium | 0.82 ± 0.07 | 0 ± 0 | 6,828 ± 13 | 19,934 ± 1,416 | $86.1 ± $0.74 | 34 ± 2.23 | no measurable gain |
| RealKIE | High | 0.83 ± 0.07 | 0 ± 0 | 7,037 ± 25 | 21,783 ± 850 | $96.3 ± $1.05 | 36 ± 3.84 | no measurable gain |
| Fake-W2 | **Low (preset default)** | 1 ± 0 | 0.8 ± 0 | **6,254 ± 4.45** | 16,939 ± 81 | $21.5 ± $0.65 | 25 ± 0.17 | — |
| Fake-W2 | Medium | 1 ± 0 | 0.78 ± 0.03 | 6,261 ± 4.48 | 16,946 ± 88 | **$19.9 ± $0.09** | 25 ± 0.9 | — |
| Fake-W2 | High | 1 ± 0 | 0.8 ± 0 | 6,750 ± 63 | 17,531 ± 332 | $25.3 ± $0.70 | 28 ± 0.41 | — |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Document modality

![Image and OCR text together keep forms and checks right: weighted accuracy and documents with every field right against cost per 1,000 documents, one point per what the extraction model reads](../../images/benchmark-guidance/EX-06-fields.svg)

*Bands show ±2 standard errors. Cost axes differ by dataset.*

**Finding** (0.7.1, December 2026; data `sha256:7805e4438cd4`): Page image plus OCR text is a good place to start. On W-2 forms and bank checks, OCR text alone scored lowest (W-2s 0.90 against 1.00; checks 0.90 against 0.99), and the page image alone got every field right on fewer W-2 forms (57% against 83%). On RealKIE invoices all three scored about the same (0.77 to 0.79). Our image-only runs still paid for OCR; skipping it would save about $10 per 1,000 pages. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1, December 2026, us-west-2. Source: 27 Test Studio runs, listed in `benchmarks/results/guidance/EX-06.json`.*

| | |
|---|---|
| **Changes** | What the extraction model reads: the page image, the OCR text, or both |
| **Everything else** | OCR text from Amazon Bedrock Data Automation standard output; single-pass extraction on Claude Haiku 5.5; the rest as in the [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices); [Fake-W2-Tax-Forms (W-2 forms, 45 fields)](datasets.md#fake-w2-tax-forms-w-2-forms-45-fields); [OmniAI-OCR-Benchmark, bank checks (20)](datasets.md#omniai-ocr-benchmark-bank-checks-20) |
| **Models** | OCR: bda · Extraction: Claude Haiku 5.5, single-pass · Scoring: Claude Haiku 5.5. Classification by dataset: OmniAI, bank checks — Claude Haiku 5.5, holistic. |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | What the extraction model reads: the page image, the OCR text, or both | Weighted accuracy | Documents with every field right | Extraction tokens per page | Total tokens per page | Cost per 1,000 documents (USD) | Median seconds per document | [Cost per error prevented](marginal-cost-of-error.md) vs cheapest |
|---|---|---|---|---|---|---|---|---|
| RealKIE | **Page image and OCR text (baseline)** | 0.79 ± 0.07 | 0 ± 0 | 7,211 ± 26 | 20,971 ± 886 | $51.3 ± $0.77 | 78 ± 39 | no measurable gain |
| RealKIE | OCR text only | 0.79 ± 0.07 | 0 ± 0 | **2,515 ± 19** | **14,209 ± 1,324** | $46.8 ± $0.98 | 56 ± 35 | — |
| RealKIE | Page image only | 0.77 ± 0.08 | 0 ± 0 | 5,807 ± 21 | 15,866 ± 177 | $47.1 ± $0.55 | 67 ± 27 | no measurable gain |
| Fake-W2 | **Page image and OCR text (baseline)** | **1 ± 0** | **0.83 ± 0.03** | 7,834 ± 37 | 18,588 ± 282 | $14.0 ± $0.12 | 43 ± 20 | $0.09 |
| Fake-W2 | OCR text only | 0.9 ± 0.02 | 0.05 ± 0.06 | 7,895 ± 37 | 19,213 ± 296 | $14.1 ± $0.12 | 38 ± 4.31 | no measurable gain |
| Fake-W2 | Page image only | 0.99 ± 0 | 0.57 ± 0.03 | **6,373 ± 45** | **16,961 ± 27** | **$13.5 ± $0.01** | **33 ± 0.73** | — |
| OmniAI, bank checks | **Page image and OCR text (baseline)** | 0.99 ± 0.01 | 0.38 ± 0.03 | 8,092 ± 41 | 21,957 ± 96 | $14.0 ± $0.04 | 24 ± 0.49 | $0.01 |
| OmniAI, bank checks | OCR text only | 0.9 ± 0.08 | 0.07 ± 0.09 | **5,226 ± 61** | **19,029 ± 68** | **$13.2 ± $0.02** | 24 ± 0.73 | — |
| OmniAI, bank checks | Page image only | 0.99 ± 0.01 | **0.5 ± 0.06** | 7,735 ± 33 | 21,579 ± 88 | $13.5 ± $0.06 | 25 ± 0.55 | under $0.01 |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Deterministic table parsing

![Table parsing adds cost without adding accuracy: line-item score per document against rows in the list (ground truth)](../../images/benchmark-guidance/EX-07-by-size-realkie-long.svg)

*One point per document per table parsing, a tool that turns Textract's tables into rows by code instead of the model retyping them; each line is its running median.*

**Finding** (0.7.1, December 2026; data `sha256:56776028ccab`): Table parsing made no measurable difference here. On 19 long RealKIE invoices (8 to 33 pages), agentic extraction with table parsing on and off scored the same (weighted accuracy 0.76 against 0.75), cost about the same (at least $242 against $240 per 1,000 invoices) and took about as long. Test it on your own long tables.

<details>
<summary>Details</summary>

*Measured on release 0.7.1, December 2026, us-west-2. Source: 6 Test Studio runs, listed in `benchmarks/results/guidance/EX-07.json`.*

| | |
|---|---|
| **Changes** | Deterministic table parsing (`extraction.agentic.table_parsing.enabled`): a tool that turns Textract's tables into rows by code, instead of the model retyping them |
| **Everything else** | Agentic extraction on Claude Haiku 5.5, with Textract reading tables and layout (the parser reads Textract's tables); the rest as in the [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified, long invoices (19 invoices, 8 to 33 pages)](datasets.md#realkie-fcc-verified-long-invoices-19-invoices-8-to-33-pages) |
| **Models** | OCR: Amazon Textract (Tables, Layout) · Extraction: Claude Haiku 5.5, agentic · Scoring: Claude Haiku 5.5. |
| **Runs** | 3 per document, per value; N = 19 documents × 3 runs |

*N = 19 documents × 3 runs. Datasets: [RealKIE, long](datasets.md#realkie-fcc-verified-long-invoices-19-invoices-8-to-33-pages). A line-item score is Stickler's score for the list: matched rows over the larger of the true and returned row counts.*

| Dataset | Deterministic table parsing (`extraction.agentic.table_parsing.enabled`): a tool that turns Textract's tables into rows by code, instead of the model retyping them | Line-item score | Weighted accuracy | Total tokens per page | Cost per 1,000 documents (USD) | Median seconds per document | [Cost per error prevented](marginal-cost-of-error.md) vs Off |
|---|---|---|---|---|---|---|---|
| RealKIE, long | **On (baseline)** | — | 0.76 ± 0.09 | 77,399 ± 16,488 | $242 ± $14.3 | 162 ± 22 | no measurable gain |
| RealKIE, long | Off | — | 0.75 ± 0.09 | 67,679 ± 9,149 | $240 ± $4.44 | 119 ± 75 | — |

*The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Long lists

![Single-pass drops rows from 400; agentic with table parsing returns all: completeness per document against rows in the list (ground truth)](../../images/benchmark-guidance/EX-08-by-size-synth-100.svg)

*One small point per document per run, for each extraction mode and table parsing; the large mark is the mean of those runs at each size, matching the table, and each line joins the means.*

**Finding** (0.6.15-develop-d1be93f+fixes-2034-2035-2036, November 2026; data `sha256:e26d6dfc9798`): Agentic extraction is a good place to start for long lists. On synthetic statements with Claude Haiku 5.5, single-pass returned every row at 100 rows, but from 400 rows some statements came back with only the first page's rows (64% of rows at 400 rows, 2% at 1,600), and Amazon Bedrock rejected the 3,200-row requests as too long. Agentic extraction returned every row at every size with table parsing on, and 98% to 100% with it off. On these clean tables, table parsing also made agentic extraction cheaper: from 800 rows it cost less than single-pass even if every call billed at the long-context rate. Real invoices agree on agentic extraction, which found 67% of the line items against 17% for single-pass ([Agentic or single-pass extraction](#agentic-or-single-pass-extraction)), but not on table parsing, which didn't help on long real invoices ([Deterministic table parsing](#deterministic-table-parsing)). Test it on your own documents.

**The economics:** On 800-row statements, agentic extraction with table parsing instead of single-pass saves $128 of extraction per 1,000 documents and gets 302,800 more rows right.

| Instead of Single-pass | Extra extraction cost per 1,000 documents | Extra rows right per 1,000 documents | [Cost per row it saves](marginal-cost-of-error.md) |
|---|---|---|---|
| Agentic, table parsing on | −$128 | +302,800 | more right, for less |
| Agentic, table parsing off | −$68.4 | +302,800 | more right, for less |

*800-row statements, N = 5 documents × 3 runs. A difference within twice the combined standard error is no measurable difference. Costs use on-demand prices for us-east-1 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23.*

<details>
<summary>Details</summary>

*Measured on release 0.6.15-develop-d1be93f+fixes-2034-2035-2036, November 2026, us-east-1. Source: 46 Test Studio runs, listed in `benchmarks/results/guidance/EX-08.json`.*

The synthetic statements are clean three-column tables in one layout, with exact ground truth: each row carries a unique tag, so every returned row is checked against its own true row. They test list length, whether every row comes back, not reading messy real tables (merged cells, wrapped text, headers repeated at page breaks, scans). [Agentic or single-pass extraction](#agentic-or-single-pass-extraction) is the check on real invoices, and on long real invoices [table parsing](#deterministic-table-parsing) cost more, not less. Every value reads Amazon Textract's Tables and Layout, because the table-parsing tool and the accelerator's row-count check need Textract's tables as Markdown.

From 400 to 1,600 rows, single-pass returned part of the list on 27 of 45 statement runs, 24 of them the first page's 43 rows, and the accelerator flagged all 27 with `extraction_rows_below_ocr_estimate`. Every row that came back had the right date and amount. Agentic costs are a floor: our metering can't size its calls, and calls over 100,000 prompt tokens bill at up to five times the rate, which would still cost less than single-pass from 800 rows. Times stop where Test Studio's evaluation starts; it outruns its time limit on a complete list of 1,600 rows or more, so rows are scored by their tags.

| | |
|---|---|
| **Changes** | Extraction mode (`extraction.mode`), and for agentic extraction, deterministic table parsing (`extraction.agentic.table_parsing.enabled`) |
| **Everything else** | Amazon Textract with Tables and Layout for every value; extraction on Claude Haiku 5.5; the rest as in the [baseline setup](index.md#baseline-setup) |
| **Datasets** | [Synthetic statement, 100 rows (3 pages)](datasets.md#synthetic-statement-100-rows-3-pages); [Synthetic statement, 400 rows (9 pages)](datasets.md#synthetic-statement-400-rows-9-pages); [Synthetic statement, 800 rows (17 pages)](datasets.md#synthetic-statement-800-rows-17-pages); [Synthetic statement, 1,600 rows (33 pages)](datasets.md#synthetic-statement-1600-rows-33-pages); [Synthetic statement, 3,200 rows (66 pages)](datasets.md#synthetic-statement-3200-rows-66-pages) |
| **Models** | OCR: Amazon Textract (Tables, Layout) · Scoring: Claude Haiku 5.5. Extraction by dataset: Statement, 100 rows — varies (the setting under test); Statement, 400 rows — varies (the setting under test); Statement, 800 rows — varies (the setting under test); Statement, 1,600 rows — varies (the setting under test); Statement, 3,200 rows — Claude Haiku 5.5, agentic. |
| **Runs** | 3 per document, per value; N = 5 documents × 3 runs |

*N = 25 documents × 3 runs. Datasets: [Statement, 100 rows](datasets.md#synthetic-statement-100-rows-3-pages), [Statement, 400 rows](datasets.md#synthetic-statement-400-rows-9-pages), [Statement, 800 rows](datasets.md#synthetic-statement-800-rows-17-pages), [Statement, 1,600 rows](datasets.md#synthetic-statement-1600-rows-33-pages), [Statement, 3,200 rows](datasets.md#synthetic-statement-3200-rows-66-pages). Completeness is the share of the ground truth's rows that came back, each returned row joined to its true row by the SEQ tag in its description.*

![From 800 rows, single-pass costs more than agentic with table parsing: completeness against extraction cost per 1,000 documents, one point per extraction mode and table parsing](../../images/benchmark-guidance/EX-08-list.svg)

*Bands show ±2 standard errors. Cost axes differ by dataset.*

| Dataset | Extraction mode (`extraction.mode`), and for agentic extraction, deterministic table parsing (`extraction.agentic.table_parsing.enabled`) | Completeness | Accuracy over rows returned | Median seconds per document | Extraction cost per 1,000 documents (USD) | [Extraction cost per wrong row prevented](marginal-cost-of-error.md) vs Agentic, table parsing on |
|---|---|---|---|---|---|---|
| Statement, 100 rows | **Single-pass · Claude Haiku 5.5 (baseline)** | 1 ± 0 | 1 ± 0 | 108 ± 13 | $6.73 ± $0.01 | no measurable gain |
| Statement, 100 rows | Agentic, table parsing on · Claude Haiku 5.5 | 1 ± 0 | 1 ± 0 | **70 ± 5.22** | **$1.80 ± $0.81** | — |
| Statement, 100 rows | Agentic, table parsing off · Claude Haiku 5.5 | 1 ± 0 | 1 ± 0 | 102 ± 8.56 | $11.5 ± $1.64 | no measurable gain |
| Statement, 400 rows | **Single-pass · Claude Haiku 5.5 (baseline)** | 0.64 ± 0.21 | 1 ± 0 | 192 ± 55 | $16.0 ± $3.30 | no measurable gain |
| Statement, 400 rows | Agentic, table parsing on · Claude Haiku 5.5 | 1 ± 0 | 1 ± 0 | **113 ± 11** | **$4.38 ± $1.81** | — |
| Statement, 400 rows | Agentic, table parsing off · Claude Haiku 5.5 | 0.98 ± 0.03 | 1 ± 0 | 188 ± 17 | $36.1 ± $7.24 | no measurable gain |
| Statement, 800 rows | **Single-pass · Claude Haiku 5.5 (baseline)** | 0.62 ± 0.22 | 1 ± 0 | 373 ± 185 | $137 ± $29.2 | no measurable gain |
| Statement, 800 rows | Agentic, table parsing on · Claude Haiku 5.5 | 1 ± 0 | 1 ± 0 | **114 ± 5.13** | **$8.52 ± $3.64** | — |
| Statement, 800 rows | Agentic, table parsing off · Claude Haiku 5.5 | 1 ± 0 | 1 ± 0 | 190 ± 9.66 | $68.4 ± $11.3 | no measurable gain |
| Statement, 1,600 rows | **Single-pass · Claude Haiku 5.5 (baseline)** | 0.02 ± 0 | 1 ± 0 | **169 ± 17** | $117 ± $1.50 | no measurable gain |
| Statement, 1,600 rows | Agentic, table parsing on · Claude Haiku 5.5 | 1 ± 0 | 1 ± 0 | 286 ± 21 | **$15.6 ± $3.70** | — |
| Statement, 1,600 rows | Agentic, table parsing off · Claude Haiku 5.5 | 1 ± 0 | 1 ± 0 | 439 ± 37 | $131 ± $12.8 | no measurable gain |
| Statement, 3,200 rows | **Single-pass · Claude Haiku 5.5 (baseline)** | Not sent | Not sent | Not sent | Not sent | — |
| Statement, 3,200 rows | Agentic, table parsing on · Claude Haiku 5.5 | 1 ± 0 | 1 ± 0 | **630 ± 25** | **$25.0 ± $7.01** | — |
| Statement, 3,200 rows | Agentic, table parsing off · Claude Haiku 5.5 | 1 ± 0 | 1 ± 0 | 910 ± 68 | $284 ± $22.1 | no measurable gain |

Not sent: Statement, 3,200 rows — Single-pass · Claude Haiku 5.5: Amazon Bedrock refused every document's request in all 3 runs (15 in all) as too large for one request (`ExtractionInputTooLarge`), so nothing was extracted.

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-east-1 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Extraction cost counts only the extraction step's Amazon Bedrock calls. OCR, classification, confidence scoring and other AWS charges are left out.*

</details>

### Schema validation and value coercion

![Validation and coercion change nothing measurable; keep them on: weighted accuracy against cost per 1,000 documents, one point per schema validation and value coercion, by extraction model](../../images/benchmark-guidance/EX-10-fields.svg)

*Bands show ±2 standard errors.*

**Finding** (0.7.1, December 2026; data `sha256:251d6e827ef0`): Keep both on; they're a cheap safety net. Validation checks each value against the schema and records what fails. Coercion converts values to the schema's types, for example "$6.00" to 6.0. On RealKIE invoices, weighted accuracy was the same with them on or off for every model, and so was the cost with Claude Sonnet 5.5, Claude Opus 5.5 and Amazon Nova 2 Lite. With Claude Haiku 5.5 they cost $26 against $22 per 1,000 invoices, a gap that comes from the prompt cache, which the runs with them off found already filled, rather than from the checks. Validation records a missing required field but doesn't fix it.

<details>
<summary>Details</summary>

*Measured on release 0.7.1, December 2026, us-west-2. Source: 24 Test Studio runs, listed in `benchmarks/results/guidance/EX-10.json`.*

| | |
|---|---|
| **Changes** | `extraction.validation.enabled` and `extraction.coercion.enabled` together: validation checks the extracted values against the schema, and coercion repairs values of the wrong type or format ("$1,234.00" in a number field) by code; off leaves the model's output exactly as returned |
| **Everything else** | The [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices) |
| **Models** | OCR: Amazon Textract (Layout) · Extraction: varies (the setting under test) · Scoring: Claude Haiku 5.5. |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

**Weighted accuracy**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Claude Opus 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|---|
| Validation and coercion on | 0.79 ± 0.04 | 0.82 ± 0.03 | 0.82 ± 0.04 | 0.76 ± 0.04 |
| Validation and coercion off | 0.79 ± 0.04 | 0.82 ± 0.03 | 0.82 ± 0.04 | 0.77 ± 0.04 |

**Documents with every field right**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Claude Opus 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|---|
| Validation and coercion on | 0.00 | 0.00 | 0.05 | 0.00 |
| Validation and coercion off | 0.00 | 0.00 | **0.10** | 0.00 |

**Median seconds per document**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Claude Opus 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|---|
| Validation and coercion on | 38.63 ± 2.85 | 35.21 ± 3.07 | 39.35 ± 2.23 | 29.60 ± 0.95 |
| Validation and coercion off | 29.55 ± 1.10 | 31.27 ± 0.93 | 40.11 ± 0.83 | 33.29 ± 0.62 |

**Cost per 1,000 documents (USD)**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Claude Opus 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|---|
| Validation and coercion on | $25.8 ± $0.18 | $86.7 ± $1.63 | $163 ± $0.71 | $26.3 ± $0.17 |
| Validation and coercion off | **$22.5 ± $0.10** | $85.5 ± $1.25 | $162 ± $0.48 | $26.2 ± $0.21 |

*The [baseline setup](index.md#baseline-setup) is *Validation and coercion on* with *Claude Haiku 5.5*. A bold figure beats every other in its table by more than twice the combined standard error.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Retrying failed fields with a stronger model

![Escalation never ran: validation never failed: weighted accuracy against cost per 1,000 documents, one point per what a validation failure does](../../images/benchmark-guidance/EX-11-fields.svg)

*Bands show ±2 standard errors.*

*Fake-W2: every value scored 0.99 or higher, too easy to separate.*

**Finding** (0.7.1, December 2026; data `sha256:1b411d51d290`): Warn, which only records validation failures, is a good place to start. On RealKIE invoices, escalating failed fields to Claude Sonnet 5.5 rarely ran (in one run of three, where its Claude Sonnet 5.5 calls averaged under 1,000 input tokens per invoice), made no measurable difference to the cost ($23 against $24 per 1,000 invoices) and gave no measurable gain in accuracy (0.79 for both). On W-2 forms validation never failed, so escalation never ran. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1, December 2026, us-west-2. Source: 12 Test Studio runs, listed in `benchmarks/results/guidance/EX-11.json`.*

On W-2 forms escalation never ran, so the differences there are run-to-run variation, including a cost difference wider than its standard errors.

| | |
|---|---|
| **Changes** | `extraction.validation.fail_action`, escalating to Claude Sonnet 5.5 (`reject` only flags the section, so it cannot change a value) |
| **Everything else** | The [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices); [Fake-W2-Tax-Forms (W-2 forms, 45 fields)](datasets.md#fake-w2-tax-forms-w-2-forms-45-fields) |
| **Models** | OCR: Amazon Textract (Layout) · Extraction: varies (the setting under test) · Scoring: Claude Haiku 5.5. |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | `extraction.validation.fail_action`, escalating to Claude Sonnet 5.5 (`reject` only flags the section, so it cannot change a value) | Weighted accuracy | Documents with every field right | Extraction tokens per page | Total tokens per page | Cost per 1,000 documents (USD) | Median seconds per document | [Cost per error prevented](marginal-cost-of-error.md) vs Escalate to Sonnet 5.5 |
|---|---|---|---|---|---|---|---|---|
| RealKIE | **Warn (recommended)** | 0.79 ± 0.07 | 0 ± 0 | 6,780 ± 10 | 16,663 ± 384 | $23.6 ± $1.86 | 37 ± 0.91 | no measurable gain |
| RealKIE | Escalate to Claude Sonnet 5.5 | 0.79 ± 0.07 | 0 ± 0 | 6,791 ± 17 | 16,698 ± 669 | $22.6 ± $0.63 | **30 ± 5.75** | — |
| Fake-W2 | **Warn (recommended)** | 1 ± 0 | 0.77 ± 0.03 | 7,400 ± 80 | 18,150 ± 266 | $7.93 ± $0.07 | 28 ± 1.02 | — |
| Fake-W2 | Escalate to Claude Sonnet 5.5 | 1 ± 0 | 0.8 ± 0 | 7,433 ± 17 | 18,108 ± 39 | **$7.37 ± $0.02** | 28 ± 0.33 | — |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Schema enforcement

![The forced tool costs W-2 accuracy; structured output matches the prompt: weighted accuracy against cost per 1,000 documents, one point per schema enforcement, by model](../../images/benchmark-guidance/EX-12-fields.svg)

*Bands show ±2 standard errors. Cost axes differ by dataset.*

**Finding** (0.7.1, December 2026; data `sha256:a82e1e5e3d2c`): Structured output, or the schema in the prompt, is a good place to start; structured output is off by default and works with Claude models only ([Schema enforcement](../schema-enforcement.md)). Avoid the forced tool: with Claude Haiku 5.5 it lowered W-2 accuracy to 0.92, against 0.99 with structured output and 1.00 with the schema in the prompt. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1, December 2026, us-west-2. Source: 42 Test Studio runs, listed in `benchmarks/results/guidance/EX-12.json`.*

Structured output scored the same as the schema in the prompt on RealKIE invoices with Claude Haiku 5.5 and Claude Sonnet 5.5. On W-2 forms it does not apply: the W-2 class has 44 optional properties, structured output accepts at most 12 optional and 16 required-but-nullable ones, and the accelerator falls back to the prompt. These runs used the shipped setting, `extraction.structured_output.enabled`, on the 0.7.1 development build.

| | |
|---|---|
| **Changes** | Schema enforcement (`extraction.structured_output.enabled`, `extraction.forced_tool.enabled`) |
| **Everything else** | The [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices); [Fake-W2-Tax-Forms (W-2 forms, 45 fields)](datasets.md#fake-w2-tax-forms-w-2-forms-45-fields) |
| **Models** | OCR: Amazon Textract (Layout) · Extraction: varies (the setting under test) · Scoring: Claude Haiku 5.5. |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

**RealKIE: weighted accuracy**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|
| Schema in prompt | 0.83 ± 0.04 | 0.82 ± 0.04 | 0.76 ± 0.04 |
| Forced tool | 0.81 ± 0.03 | — | 0.63 ± 0.06 |
| Structured output | 0.79 ± 0.03 | 0.81 ± 0.03 | — |

**RealKIE: documents with every field right**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|
| Schema in prompt | 0.10 ± 0.03 | 0.03 ± 0.02 | 0.00 |
| Forced tool | 0.00 | — | 0.00 |
| Structured output | 0.00 | 0.00 | — |

**RealKIE: cost per 1,000 documents (USD)**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|
| Schema in prompt | $28.8 ± $0.67 | $90.8 ± $1.47 | $26.1 ± $0.44 |
| Forced tool | $22.2 ± $0.06 | — | **$22.0 ± $0.03** |
| Structured output | $23.0 ± $0.57 | $85.7 ± $0.88 | — |

**Fake-W2: weighted accuracy**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|
| Schema in prompt | 1.00 ± 0.00 | 1.00 ± 0.00 | 0.86 ± 0.01 |
| Forced tool | 0.92 ± 0.01 | — | 0.83 ± 0.01 |
| Structured output | 0.99 ± 0.00 | 1.00 ± 0.00 | — |

**Fake-W2: documents with every field right**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|
| Schema in prompt | 0.78 ± 0.02 | 0.78 ± 0.02 | 0.00 |
| Forced tool | 0.02 ± 0.02 | — | 0.00 |
| Structured output | 0.77 ± 0.02 | 0.80 | — |

**Fake-W2: cost per 1,000 documents (USD)**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|
| Schema in prompt | $7.99 ± $0.03 | $21.0 ± $0.38 | $8.53 ± $0.01 |
| Forced tool | $7.28 ± $0.05 | — | $8.70 ± $0.02 |
| Structured output | $7.36 ± $0.04 | $19.9 ± $0.02 | — |

*The [baseline setup](index.md#baseline-setup) is *Structured output* with *Claude Haiku 5.5*. A bold figure beats every other in its table by more than twice the combined standard error.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Blueprint mode

![Blueprint mode matched Pipeline accuracy at five to seven times the cost: weighted accuracy and documents with every field right against cost per 1,000 documents, one point per the processing mode and, in Blueprint mode, the managed service](../../images/benchmark-guidance/EX-16-fields.svg)

*Bands show ±2 standard errors. Cost axes differ by dataset.*

**Finding** (0.7.1, December 2026; data `sha256:fe8111cd36d1`): Pipeline mode is a good place to start. On RealKIE invoices, Blueprint mode scored within the noise of Pipeline mode on both services (weighted accuracy 0.78 and 0.79 against 0.79) and cost about seven times as much: $157 to $161 per 1,000 invoices against $22. On W-2 forms, Textract Insights matched Pipeline mode's weighted accuracy (1.00 on both) but got every field right on fewer forms (78% against 83%), Bedrock Data Automation scored measurably lower (0.95, and 10% of forms with every field right), and both cost $39 per 1,000 forms against $7. The Blueprint mode costs are floors on W-2 forms: they leave out the charge Textract Insights adds for fields beyond 30 per blueprint, and the W-2 class has 44. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1, December 2026, us-west-2. Source: 18 Test Studio runs, listed in `benchmarks/results/guidance/EX-16.json`.*

| | |
|---|---|
| **Changes** | The processing mode (`use_aws_blueprints`) and, in Blueprint mode, the AWS managed service that runs the blueprints (`blueprint_service`) |
| **Everything else** | Pipeline mode runs the baseline setup. A Blueprint mode value hands OCR, classification and extraction to the managed service, with one blueprint per class made from the preset's classes by a blueprint sync; its confidence is the service's own. Human review is off for every value (`hitl.enabled: false`): with the preset's review setting on, Blueprint mode held every document for review, which Pipeline mode did not; the rest as in the [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices); [Fake-W2-Tax-Forms (W-2 forms, 45 fields)](datasets.md#fake-w2-tax-forms-w-2-forms-45-fields) |
| **Models** | OCR: Amazon Textract (Layout) · Extraction: varies (the setting under test) · Scoring: varies (the setting under test). |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | The processing mode (`use_aws_blueprints`) and, in Blueprint mode, the AWS managed service that runs the blueprints (`blueprint_service`) | Weighted accuracy | Documents with every field right | Median seconds per document | Cost per 1,000 documents (USD) | [Cost per error prevented](marginal-cost-of-error.md) vs Pipeline mode (recommended) |
|---|---|---|---|---|---|---|
| RealKIE | **Pipeline mode (recommended)** | 0.79 ± 0.07 | 0 ± 0 | **29 ± 3.98** | **$21.8 ± $1.25** | — |
| RealKIE | Blueprint · Bedrock Data Automation | 0.78 ± 0.09 | 0 ± 0 | 198 ± 139 | $161 ± $1.33 | no measurable gain |
| RealKIE | Blueprint · Textract Insights | 0.79 ± 0.09 | **0.05 ± 0** | 55 ± 17 | $157 ± $5.81 | no measurable gain |
| Fake-W2 | **Pipeline mode (recommended)** | 1 ± 0 | **0.83 ± 0.03** | 29 ± 2.17 | **$7.32 ± $0.24** | — |
| Fake-W2 | Blueprint · Bedrock Data Automation | 0.95 ± 0.01 | 0.1 ± 0 | 30 ± 2.98 | $39.3 ± $1.33 | no measurable gain |
| Fake-W2 | Blueprint · Textract Insights | 1 ± 0 | 0.78 ± 0.03 | 30 ± 8.7 | $39.3 ± $1.33 | no measurable gain |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Agentic extraction on hard documents

![Single-pass scored higher on hard documents, unless output runs out: weighted accuracy against cost per 1,000 documents, one point per extraction mode and the correction pass](../../images/benchmark-guidance/EX-17-fields.svg)

*Bands show ±2 standard errors.*

**Finding** (0.7.1, December 2026; data `sha256:4733e02ba8e1`): Keep single-pass extraction on documents like these. On ExtractBench Pro it scored 0.50 weighted accuracy against agentic's 0.33, higher on 18 of the 26 documents and lower on 5, in two runs each with no document failed. Use agentic for a document single-pass cannot finish: on three documents it returned almost nothing and flagged each `extraction_incomplete`. The correction pass scored 0.39 for about 46% more cost ($1,490 against $1,022 per 1,000 documents); two runs do not establish that gain.

<details>
<summary>Details</summary>

*Measured on each dataset's preset, not the baseline setup.*

*Measured on release 0.7.1, December 2026, us-west-2. Source: 6 Test Studio runs, listed in `benchmarks/results/guidance/EX-17.json`.*

Scored with the ExtractBench evaluator, single-pass scored a mean value F1 of 55.2 and 51.5 in its two runs against agentic's 36.5 and 36.4, and cell accuracy (matched values over compared values, from the stack's evaluator) of 46.3 and 42.1 against 19.8 and 19.3; no document failed in any run. Single-pass returned almost nothing on three documents, the two largest among them, and flagged each `extraction_incomplete` in both runs, where agentic scored 24 to 65; it scored 99 to 100 on the next four largest. The correction pass changed 9 to 12 of the 20 sharded sections a run and moved value F1 by 3.0 points on average, within two standard errors (3.1), for 28% more cost (the metered Bedrock, Textract and Lambda cost of its two runs against agentic's; the table's cost comes from one cold run of each and leaves Lambda out). The two single-page charts many feet long scored 0 in every run of every value: the default 2,600 by 3,600 pixel page ceiling leaves about 16 to 20 pixels per inch, OCR finds no text and the model returns every value empty.

| | |
|---|---|
| **Changes** | Extraction mode (`extraction.mode`) and, in agentic mode, the correction pass (`extraction.agentic.correction_pass.enabled`) |
| **Everything else** | The stack-managed `extractbenchpro` profile as shipped: Claude Sonnet 5.5 extraction, one class per document matched by file name, separate confidence scoring with Amazon Nova Lite and escalation. The profile sets Claude Sonnet 5.5, overriding the solution-wide default extraction model, Claude Sonnet 5; summarization and rule validation are off, so the costs include neither; the confidence settings are the solution defaults. Agentic values use the shipped agentic defaults: a section of up to 12,000 OCR tokens and 30 pages goes to one agent, a longer one to shards of five pages; the rest as each dataset's [preset](index.md#baseline-setup) sets it |
| **Datasets** | [ExtractBench Pro, stratified sample (26 documents, 1 to 56 pages)](datasets.md#extractbench-pro-stratified-sample-26-documents-1-to-56-pages) |
| **Models** | OCR: Amazon Textract (Tables, Layout, Signatures) · Extraction: varies (the setting under test) · Scoring: Amazon Nova Lite, escalating to Claude Sonnet 5. |
| **Runs** | 2 per document, per value; N = 26 documents × 2 runs |

| Dataset | Extraction mode (`extraction.mode`) and, in agentic mode, the correction pass (`extraction.agentic.correction_pass.enabled`) | Weighted accuracy | Documents with every field right | Extraction tokens per page | Total tokens per page | Cost per 1,000 documents (USD) | Median seconds per document | [Cost per error prevented](marginal-cost-of-error.md) vs Agentic (Advanced) |
|---|---|---|---|---|---|---|---|---|
| ExtractBench Pro | Single-pass (Simple, preset default) | 0.5 ± 0.14 | **0.15 ± 0** | **6,521 ± 146** | 40,370 ± 17,075 | $1,055 ± $138 | 363 ± 12 | no measurable gain |
| ExtractBench Pro | Agentic (Advanced) | 0.33 ± 0.13 | 0 ± 0 | 23,518 ± 327 | 42,939 ± 16,669 | $1,022 ± $75.1 | 309 ± 20 | — |
| ExtractBench Pro | Agentic, correction pass on | 0.39 ± 0.13 | 0 ± 0 | 23,939 ± 0 | 42,449 ± 0 | $1,490 | **192 ± 9.54** | no measurable gain |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Planned

We haven't run these yet.

- Field descriptions (EX-04)
- Few-shot examples for extraction (EX-05)
- Sections with several records (EX-13)
- Splitting errors and extraction (EX-15)

<!-- END GENERATED FAQ -->
