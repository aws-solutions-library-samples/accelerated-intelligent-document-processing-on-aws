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

**Finding** (0.6.15.dev1, November 2026; data `sha256:15a2ef1b44c8`): Single-pass is a good place to start for most documents. Agentic extraction may do better on exceptionally long or complex extractions, such as invoices or receipts with many line items. On [RealKIE](../idp-fundamentals/benchmark-datasets.md#realkie-fcc-verified) invoices with more than about 100 line items, single-pass got almost no line items right, and agentic with Claude Haiku 5.5 got 44% to 79%. Below that, single-pass scored as well or better, for about the same cost or less. Agentic costs here are a floor: we can't price its calls over 100,000 tokens, which Claude Haiku 5.5 charges more for. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on each dataset's preset, not the baseline setup.*

*Measured on release 0.6.15.dev1, November 2026, us-east-1. Source: 62 Test Studio runs (12 failed documents left out of the scores), listed in `benchmarks/results/guidance/EX-01.json`.*

Single-pass scored as well as agentic or better up to 100 line items, and cost about the same there with the 5.5 models. Above 100 line items, agentic with Claude Haiku 5.5 scored as well as with Claude Sonnet 5.5 for at least $316 against $1,073 per 1,000 invoices; Claude Haiku 5.5's agentic calls over 100,000 tokens bill at its long-context rate and can't be priced from our metering, so its cost could be up to about two thirds of Claude Sonnet 5.5's. Only 5 RealKIE invoices have more than 100 line items, and Test Studio could not score the longest (1,490 items) because its evaluation step timed out.

| | |
|---|---|
| **Changes** | Extraction mode |
| **Everything else** | As each dataset's [preset](index.md#baseline-setup) sets it |
| **Datasets** | [RealKIE-FCC-Verified, all 75 invoices](datasets.md#realkie-fcc-verified-all-75-invoices) |
| **Models** | OCR: Amazon Textract (Tables, Layout, Signatures) · Extraction: varies (the setting under test) · Scoring: Amazon Nova Lite, escalating to Claude Sonnet 5. |
| **Runs** | 3 per document, per value; N = 74–75 documents × 3 runs; a document that failed in a run is left out of that run |

*N = 70 invoices × 3 runs. Datasets: [RealKIE, all](datasets.md#realkie-fcc-verified-all-75-invoices). A line-item score is Stickler's score for the list: matched rows over the larger of the true and returned row counts.*

<table class="strata">
<caption>Claude Haiku 5.5</caption>
<thead>
<tr><th rowspan="2">Line items</th><th rowspan="2">Invoices</th><th colspan="2" class="group">Line-item score</th><th colspan="2" class="group">Weighted accuracy</th><th colspan="2" class="group">Cost per 1,000 invoices</th><th rowspan="2" class="group">Agentic costs</th></tr>
<tr><th class="group">Single‑pass</th><th>Agentic</th><th class="group">Single‑pass</th><th>Agentic</th><th class="group">Single‑pass</th><th>Agentic</th></tr>
</thead>
<tbody>
<tr><td>No line items</td><td>4</td><td class="group">—</td><td>—</td><td class="group">0.70</td><td>0.68</td><td class="group">$22.0</td><td>$43.2</td><td class="group">2.0×</td></tr>
<tr><td>1–20</td><td>41</td><td class="group"><strong>0.69</strong></td><td>0.57</td><td class="group">0.84</td><td>0.83</td><td class="group">$73.2</td><td>$69.6</td><td class="group">1.0×</td></tr>
<tr><td>21–100</td><td>25</td><td class="group">0.53</td><td>0.49</td><td class="group">0.80</td><td>0.79</td><td class="group">$104</td><td>$105</td><td class="group">1.0×</td></tr>
<tr><td>101–300</td><td>2</td><td class="group">0.02</td><td><strong>0.44</strong></td><td class="group">0.75</td><td>0.72</td><td class="group">$248</td><td>$238</td><td class="group">1.0×</td></tr>
<tr><td>More than 300</td><td>2</td><td class="group">0.00</td><td><strong>0.79</strong></td><td class="group">0.89</td><td>0.98</td><td class="group">$228</td><td>$316</td><td class="group">1.4×</td></tr>
<tr><td><strong>All invoices</strong></td><td>74</td><td class="group">0.57</td><td>0.52</td><td class="group">0.82</td><td>0.81</td><td class="group">$89.8</td><td>$91.3</td><td class="group">1.0×</td></tr>
</tbody>
</table>

<table class="strata">
<caption>Claude Sonnet 5.5</caption>
<thead>
<tr><th rowspan="2">Line items</th><th rowspan="2">Invoices</th><th colspan="2" class="group">Line-item score</th><th colspan="2" class="group">Weighted accuracy</th><th colspan="2" class="group">Cost per 1,000 invoices</th><th rowspan="2" class="group">Agentic costs</th></tr>
<tr><th class="group">Single‑pass</th><th>Agentic</th><th class="group">Single‑pass</th><th>Agentic</th><th class="group">Single‑pass</th><th>Agentic</th></tr>
</thead>
<tbody>
<tr><td>No line items</td><td>4</td><td class="group">—</td><td>—</td><td class="group">0.79</td><td>0.84</td><td class="group">$29.5</td><td>$33.9</td><td class="group">1.2×</td></tr>
<tr><td>1–20</td><td>41</td><td class="group">0.65</td><td>0.64</td><td class="group">0.84</td><td>0.86</td><td class="group">$130</td><td>$123</td><td class="group">0.9×</td></tr>
<tr><td>21–100</td><td>25</td><td class="group">0.51</td><td>0.52</td><td class="group">0.78</td><td>0.79</td><td class="group">$218</td><td>$198</td><td class="group">0.9×</td></tr>
<tr><td>101–300</td><td>2</td><td class="group">0.22</td><td>0.49</td><td class="group">0.81</td><td>0.72</td><td class="group">$544</td><td>$576</td><td class="group">1.1×</td></tr>
<tr><td>More than 300</td><td>2</td><td class="group">0.10</td><td><strong>0.77</strong></td><td class="group">0.90</td><td>0.98</td><td class="group">$581</td><td>$1,073</td><td class="group">1.8×</td></tr>
<tr><td><strong>All invoices</strong></td><td>74</td><td class="group">0.57</td><td>0.62</td><td class="group">0.82</td><td>0.84</td><td class="group">$178</td><td>$181</td><td class="group">1.0×</td></tr>
</tbody>
</table>


*Invoices grouped by the line items their ground truth holds. Each score and cost is a mean over the row's invoices; only invoices every run of every value scored are counted, each once. The line-item score is the share of rows matched: matched rows over the larger of the true and returned row counts. Cost is each invoice's own Amazon Bedrock and Amazon Textract metering, without the invoices left out, so it can be lower than the run cost in the table above, averaged over runs that share no prompt cache; Agentic costs is agentic's cost over single-pass's for the same model. No line-item score for invoices with no line items. Bold: the better mode, where the gap exceeds twice its standard error.* Datasets: [RealKIE, all](datasets.md#realkie-fcc-verified-all-75-invoices). N = 74 invoices × 3 runs.

Test Studio could not score 1 invoice for Agentic · Claude Haiku 5.5: its evaluation step timed out, although extraction finished (1,490 line items, 3 of 3 runs). Left out of every column.

Test Studio could not score 1 invoice for Agentic · Claude Sonnet 5.5: its evaluation step timed out, although extraction finished (1,490 line items, 3 of 3 runs). Left out of every column.

*Costs use on-demand prices for us-east-1 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

![Averaged over whole datasets, the two modes score within the noise: weighted accuracy against cost per 1,000 documents, one point per extraction mode and model](../../images/benchmark-guidance/EX-01-fields.svg)

*Bands show ±2 standard errors.*

| Dataset | Extraction mode | Weighted accuracy | Extraction tokens per page | Total tokens per page | Cost per 1,000 documents (USD) | Median seconds per document | [Cost per error prevented](marginal-cost-of-error.md) vs Agentic · Haiku 5.5 |
|---|---|---|---|---|---|---|---|
| RealKIE, all | Single-pass · Claude Haiku 5.5 | 0.82 ± 0.04 | 7,673 ± 11 | **26,263 ± 1,091** | $108 ± $7.45 | 52 ± 2.33 | no measurable gain |
| RealKIE, all | Agentic · Claude Haiku 5.5 | 0.81 ± 0.04 | 38,874 ± 1,241 | 50,089 ± 1,853 | $105 ± $1.92 | 60 ± 1.67 | — |
| RealKIE, all | Single-pass · Claude Sonnet 5.5 | 0.82 ± 0.04 | **7,428 ± 20** | 33,542 ± 1,190 | $200 ± $2.55 | 54 ± 9.18 | no measurable gain |
| RealKIE, all | Agentic · Claude Sonnet 5.5 | 0.84 ± 0.03 | 24,766 ± 3,108 | 37,144 ± 4,911 | $227 ± $46.1 | 59 ± 9.6 | no measurable gain |

Failed documents per run: Agentic · Claude Haiku 5.5: 1, 1, 1; Agentic · Claude Sonnet 5.5: 1, 1, 1.

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error.*

*Costs use on-demand prices for us-east-1 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Extraction model

![Claude Haiku 5.5 scores as well as any model, for the least: weighted accuracy against cost per 1,000 documents, one point per extraction model](../../images/benchmark-guidance/EX-02-fields.svg)

*Bands show ±2 standard errors. Cost axes differ by dataset.*

**Finding** (0.7.1.dev1-a78e7ec, December 2026; data `sha256:3112d6e5b501`): Claude Haiku 5.5 is a good place to start. On RealKIE invoices no model got a measurably higher weighted accuracy, and Claude Haiku 5.5 cost the least: $22 per 1,000 invoices, against $39 to $692 for the other models. Claude Sonnet 5.6, Claude Opus 5.6, OpenAI GPT-6 Astra and xAI Grok 4.6 each got every field right on 10% of invoices, against none for Claude Haiku 5.5; xAI Grok 4.6 cost the least of those four, $56. Test it on your own documents.

**The economics:** On RealKIE invoices, OpenAI GPT-6 Astra scored no measurably better than Claude Haiku 5.5, so the extra $670 per 1,000 documents buys nothing measurable.

| Instead of Haiku 5.5 | Extra cost per 1,000 documents | Extra documents right per 1,000 documents | [Cost per document it gets right](marginal-cost-of-error.md) |
|---|---|---|---|
| Nova 2 Lite | +$16.6 | no measurable difference | no measurable gain |
| Sonnet 5.5 | +$63.1 | no measurable difference | no measurable gain |
| Sonnet 5.6 | +$72.8 | no measurable difference | no measurable gain |
| Opus 5.5 | +$141 | no measurable difference | no measurable gain |
| Opus 5.6 | +$139 | no measurable difference | no measurable gain |
| GPT-6 Astra | +$670 | no measurable difference | no measurable gain |
| Grok 4.6 | +$33.8 | no measurable difference | no measurable gain |

*RealKIE invoices, N = 20 documents × 3 runs. A difference within twice the combined standard error is no measurable difference. Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23.*

<details>
<summary>Details</summary>

*Measured on release 0.7.1.dev1-a78e7ec, December 2026, us-west-2. Source: 48 Test Studio runs, listed in `benchmarks/results/guidance/EX-02.json`.*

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
| RealKIE | Amazon Nova 2 Lite | 0.76 ± 0.08 | 0 ± 0 | **2,039 ± 489** | 44,056 ± 27,632 | $38.8 ± $13.7 | 37 ± 2.75 | no measurable gain |
| RealKIE | **Claude Haiku 5.5 (baseline)** | 0.79 ± 0.07 | 0 ± 0 | 6,777 ± 18 | **16,674 ± 488** | **$22.3 ± $0.09** | 28 ± 1.86 | — |
| RealKIE | Claude Sonnet 5.5 | 0.82 ± 0.07 | 0 ± 0 | 6,797 ± 36 | 19,280 ± 1,359 | $85.3 ± $1.53 | 32 ± 4.5 | no measurable gain |
| RealKIE | Claude Sonnet 5.6 | 0.85 ± 0.07 | 0.1 ± 0 | 7,026 ± 6.22 | 21,560 ± 708 | $95.1 ± $0.98 | 35 ± 2.51 | no measurable gain |
| RealKIE | Claude Opus 5.5 | 0.82 ± 0.07 | 0.05 ± 0 | 6,911 ± 6.27 | 21,773 ± 254 | $163 ± $3.07 | 37 ± 0.84 | no measurable gain |
| RealKIE | Claude Opus 5.6 | 0.83 ± 0.07 | 0.1 ± 0 | 6,930 ± 0.7 | 21,720 ± 895 | $161 ± $0.46 | 33 ± 1.63 | no measurable gain |
| RealKIE | OpenAI GPT-6 Astra | 0.84 ± 0.07 | 0.1 ± 0 | 11,227 ± 4.76 | 26,214 ± 927 | $692 ± $1.29 | 37 ± 0.88 | no measurable gain |
| RealKIE | xAI Grok 4.6 | 0.84 ± 0.06 | 0.1 ± 0 | 3,352 ± 30 | 18,051 ± 428 | $56.1 ± $0.81 | 38 ± 3.44 | no measurable gain |
| Fake-W2 | Amazon Nova 2 Lite | 0.85 ± 0.03 | 0 ± 0 | **4,306 ± 0.7** | 15,598 ± 64 | $9.07 ± $0.03 | 27 ± 1.12 | no measurable gain |
| Fake-W2 | **Claude Haiku 5.5 (baseline)** | 1 ± 0 | 0.78 ± 0.03 | 7,423 ± 18 | 18,117 ± 143 | **$7.42 ± $0.07** | 27 ± 0.69 | — |
| Fake-W2 | Claude Sonnet 5.5 | 1 ± 0 | 0.78 ± 0.03 | 6,256 ± 4.47 | 16,970 ± 58 | $20.7 ± $0.48 | 25 ± 0.83 | no measurable gain |
| Fake-W2 | Claude Sonnet 5.6 | 1 ± 0 | 0.95 ± 0 | 6,531 ± 6.15 | 17,257 ± 93 | $24.7 ± $0.95 | 26 ± 0.17 | no measurable gain |
| Fake-W2 | Claude Opus 5.5 | 1 ± 0 | 0.87 ± 0.03 | 6,426 ± 6.18 | 17,170 ± 10 | $43.1 ± $3.29 | 28 ± 0.39 | no measurable gain |
| Fake-W2 | Claude Opus 5.6 | 1 ± 0 | 0.95 ± 0 | 6,381 ± 0 | 17,077 ± 232 | $44.8 ± $3.19 | 27 ± 0.78 | no measurable gain |
| Fake-W2 | OpenAI GPT-6 Astra | 1 ± 0 | 0.8 ± 0 | 4,693 ± 1.64 | **15,382 ± 70** | $98.2 ± $0.10 | **24 ± 0.18** | no measurable gain |
| Fake-W2 | xAI Grok 4.6 | 0.99 ± 0 | 0.72 ± 0.07 | 5,471 ± 9.51 | 16,201 ± 41 | $20.5 ± $0.23 | 44 ± 4.01 | no measurable gain |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Reasoning effort

![More reasoning effort adds cost, not accuracy: weighted accuracy against cost per 1,000 documents, one point per reasoning effort](../../images/benchmark-guidance/EX-03-fields.svg)

*Bands show ±2 standard errors.*

*Fake-W2: every value scored 0.99 or higher, too easy to separate.*

**Finding** (0.7.1.dev1-a78e7ec, December 2026; data `sha256:5ee5280be6a8`): Low effort is a good place to start. With Claude Sonnet 5.5, medium and high effort scored no better than low on RealKIE invoices or W-2 forms, and high cost more on both. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1.dev1-a78e7ec, December 2026, us-west-2. Source: 18 Test Studio runs, listed in `benchmarks/results/guidance/EX-03.json`.*

| | |
|---|---|
| **Changes** | `extraction.reasoning_effort`, on Claude Sonnet 5.5 (Claude Haiku 5.5 takes no effort setting) |
| **Everything else** | The [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices); [Fake-W2-Tax-Forms (W-2 forms, 45 fields)](datasets.md#fake-w2-tax-forms-w-2-forms-45-fields) |
| **Models** | OCR: Amazon Textract (Layout) · Extraction: Claude Sonnet 5.5, single-pass · Scoring: Claude Haiku 5.5. |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | `extraction.reasoning_effort`, on Claude Sonnet 5.5 (Claude Haiku 5.5 takes no effort setting) | Weighted accuracy | Documents with every field right | Extraction tokens per page | Total tokens per page | Cost per 1,000 documents (USD) | Median seconds per document | [Cost per error prevented](marginal-cost-of-error.md) vs Low (preset default) |
|---|---|---|---|---|---|---|---|---|
| RealKIE | **Low (preset default)** | 0.82 ± 0.07 | 0 ± 0 | 6,800 ± 37 | 18,537 ± 2,305 | $84.8 ± $2.50 | 39 ± 8.24 | — |
| RealKIE | Medium | 0.82 ± 0.07 | 0 ± 0 | 6,805 ± 44 | 18,742 ± 1,353 | $84.9 ± $2.54 | 36 ± 7.57 | no measurable gain |
| RealKIE | High | 0.82 ± 0.07 | 0 ± 0 | 7,047 ± 1.51 | 21,954 ± 989 | $96.7 ± $0.20 | 35 ± 0.68 | no measurable gain |
| Fake-W2 | **Low (preset default)** | 1 ± 0 | 0.8 ± 0 | 6,254 ± 4.47 | 16,978 ± 106 | $21.3 ± $0.52 | 24 ± 0.39 | — |
| Fake-W2 | Medium | 1 ± 0 | 0.8 ± 0 | 6,261 ± 12 | 17,208 ± 286 | **$20.0 ± $0.16** | 24 ± 0.15 | — |
| Fake-W2 | High | 1 ± 0 | 0.8 ± 0 | 6,734 ± 107 | 17,479 ± 153 | $25.2 ± $1.20 | 27 ± 1.01 | — |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Document modality

![Image and OCR text together keep forms and checks right: weighted accuracy and documents with every field right against cost per 1,000 documents, one point per what the extraction model reads](../../images/benchmark-guidance/EX-06-fields.svg)

*Bands show ±2 standard errors. Cost axes differ by dataset.*

**Finding** (0.7.1.dev1-a78e7ec, December 2026; data `sha256:e13261819cc3`): Page image plus OCR text is a good place to start. On W-2 forms and bank checks, OCR text alone scored lowest (W-2s 0.92 against 0.998; checks 0.89 against 0.993), and the page image alone got every field right on fewer W-2 forms (67% against 80%). On RealKIE invoices all three scored about the same (0.76 to 0.79). Our image-only runs still paid for OCR; skipping it would save about $10 per 1,000 pages. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1.dev1-a78e7ec, December 2026, us-west-2. Source: 27 Test Studio runs, listed in `benchmarks/results/guidance/EX-06.json`.*

| | |
|---|---|
| **Changes** | What the extraction model reads: the page image, the OCR text, or both |
| **Everything else** | OCR text from Amazon Bedrock Data Automation standard output; single-pass extraction on Claude Haiku 5.5; the rest as in the [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices); [Fake-W2-Tax-Forms (W-2 forms, 45 fields)](datasets.md#fake-w2-tax-forms-w-2-forms-45-fields); [OmniAI-OCR-Benchmark, bank checks (20)](datasets.md#omniai-ocr-benchmark-bank-checks-20) |
| **Models** | OCR: bda · Extraction: Claude Haiku 5.5, single-pass · Scoring: Claude Haiku 5.5. Classification by dataset: OmniAI, bank checks — Claude Haiku 5.5, holistic. |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | What the extraction model reads: the page image, the OCR text, or both | Weighted accuracy | Documents with every field right | Extraction tokens per page | Total tokens per page | Cost per 1,000 documents (USD) | Median seconds per document | [Cost per error prevented](marginal-cost-of-error.md) vs cheapest |
|---|---|---|---|---|---|---|---|---|
| RealKIE | **Page image and OCR text (baseline)** | 0.78 ± 0.07 | 0 ± 0 | 7,181 ± 51 | 18,053 ± 1,775 | $50.9 ± $0.59 | 86 ± 24 | no measurable gain |
| RealKIE | OCR text only | 0.79 ± 0.07 | 0 ± 0 | **2,592 ± 9.01** | 17,112 ± 1,312 | $49.1 ± $0.79 | 76 ± 27 | no measurable gain |
| RealKIE | Page image only | 0.76 ± 0.07 | 0 ± 0 | 5,804 ± 21 | **15,481 ± 563** | $48.9 ± $0.85 | 53 ± 11 | — |
| Fake-W2 | **Page image and OCR text (baseline)** | 1 ± 0 | **0.8 ± 0** | 7,847 ± 61 | 18,506 ± 238 | $14.0 ± $0.06 | **30 ± 0.6** | no measurable gain |
| Fake-W2 | OCR text only | 0.92 ± 0.02 | 0.02 ± 0.03 | 7,950 ± 18 | 19,367 ± 466 | $14.2 ± $0.07 | 36 ± 1.52 | no measurable gain |
| Fake-W2 | Page image only | 0.99 ± 0 | 0.67 ± 0.09 | **6,312 ± 89** | **17,044 ± 296** | **$13.6 ± $0.07** | 32 ± 0.99 | — |
| OmniAI, bank checks | **Page image and OCR text (baseline)** | **0.99 ± 0.01** | 0.38 ± 0.03 | 8,114 ± 29 | 21,832 ± 216 | $13.9 ± $0.13 | 25 ± 0.97 | under $0.01 |
| OmniAI, bank checks | OCR text only | 0.89 ± 0.08 | 0.07 ± 0.03 | **5,169 ± 28** | **19,220 ± 418** | $13.5 ± $0.15 | 24 ± 1.24 | — |
| OmniAI, bank checks | Page image only | 0.98 ± 0.01 | 0.37 ± 0.24 | 7,662 ± 84 | 21,524 ± 164 | $13.5 ± $0.06 | 26 ± 1.02 | same cost |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Deterministic table parsing

![Table parsing adds cost without adding accuracy: line-item score per document against rows in the list (ground truth)](../../images/benchmark-guidance/EX-07-by-size-realkie-long.svg)

*One point per document per table parsing, a tool that turns Textract's tables into rows by code instead of the model retyping them; each line is its running median.*

**Finding** (0.6.15.dev1, November 2026; data `sha256:0d33f855dde0`): Off is a good place to start. On 18 long RealKIE invoices (8 to 33 pages), agentic extraction with table parsing on scored no better than with it off (line-item score 52% against 56%), cost more (at least $257 against $210 per 1,000 invoices) and took longer. Test it on your own long tables.

<details>
<summary>Details</summary>

*Measured on release 0.6.15.dev1, November 2026, us-east-1. Source: 6 Test Studio runs (6 failed documents left out of the scores), listed in `benchmarks/results/guidance/EX-07.json`.*

| | |
|---|---|
| **Changes** | Deterministic table parsing (`extraction.agentic.table_parsing.enabled`): a tool that turns Textract's tables into rows by code, instead of the model retyping them |
| **Everything else** | Agentic extraction on Claude Haiku 5.5, with Textract reading tables and layout (the parser reads Textract's tables); the rest as in the [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified, long invoices (19 invoices, 8 to 33 pages)](datasets.md#realkie-fcc-verified-long-invoices-19-invoices-8-to-33-pages) |
| **Models** | OCR: Amazon Textract (Tables, Layout) · Extraction: Claude Haiku 5.5, agentic · Scoring: Claude Haiku 5.5. |
| **Runs** | 3 per document, per value; N = 18 documents × 3 runs; a document that failed in a run is left out of that run |

*N = 18 documents × 3 runs. Datasets: [RealKIE, long](datasets.md#realkie-fcc-verified-long-invoices-19-invoices-8-to-33-pages). A line-item score is Stickler's score for the list: matched rows over the larger of the true and returned row counts.*

| Dataset | Deterministic table parsing (`extraction.agentic.table_parsing.enabled`): a tool that turns Textract's tables into rows by code, instead of the model retyping them | Line-item score | Weighted accuracy | Total tokens per page | Cost per 1,000 documents (USD) | Median seconds per document | [Cost per error prevented](marginal-cost-of-error.md) vs Off |
|---|---|---|---|---|---|---|---|
| RealKIE, long | **On (baseline)** | — | 0.76 ± 0.1 | 96,578 ± 42,525 | $257 ± $11.3 | 336 ± 62 | no measurable gain |
| RealKIE, long | Off | — | 0.81 ± 0.08 | 60,188 ± 26,127 | **$210 ± $43.4** | **267 ± 26** | — |

Failed documents per run: On: 1, 1, 1; Off: 1, 1, 1.

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-east-1 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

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

**Finding** (0.7.1.dev1-a78e7ec, December 2026; data `sha256:0b0d1189556e`): Keep both on; they're a cheap safety net. Validation checks each value against the schema and records what fails. Coercion converts values to the schema's types, for example "$6.00" to 6.0. On RealKIE invoices, accuracy was the same with them on or off for every model, and they added at most 9% to the cost (Claude Haiku 5.5: $26 against $24 per 1,000 invoices). Validation records a missing required field but doesn't fix it.

<details>
<summary>Details</summary>

*Measured on release 0.7.1.dev1-a78e7ec, December 2026, us-west-2. Source: 24 Test Studio runs, listed in `benchmarks/results/guidance/EX-10.json`.*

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
| Validation and coercion on | 0.80 ± 0.04 | 0.82 ± 0.03 | 0.82 ± 0.04 | 0.76 ± 0.04 |
| Validation and coercion off | 0.79 ± 0.04 | 0.82 ± 0.03 | 0.82 ± 0.04 | 0.76 ± 0.04 |

**Documents with every field right**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Claude Opus 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|---|
| Validation and coercion on | 0.00 | 0.00 | 0.07 ± 0.02 | 0.00 |
| Validation and coercion off | 0.00 | 0.00 | 0.07 ± 0.02 | 0.00 |

**Median seconds per document**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Claude Opus 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|---|
| Validation and coercion on | 34.12 ± 1.98 | 33.32 ± 2.74 | 37.85 ± 0.11 | 37.06 ± 2.49 |
| Validation and coercion off | **28.35 ± 0.69** | 29.95 ± 0.26 | 40.47 ± 1.62 | 36.28 ± 1.97 |

**Cost per 1,000 documents (USD)**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Claude Opus 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|---|
| Validation and coercion on | $26.0 ± $0.13 | $85.3 ± $1.24 | $165 ± $0.55 | $46.2 ± $0.55 |
| Validation and coercion off | **$23.9 ± $0.96** | $84.0 ± $0.82 | $160 ± $0.65 | $46.1 ± $0.38 |

*The [baseline setup](index.md#baseline-setup) is *Validation and coercion on* with *Claude Haiku 5.5*. A bold figure beats every other in its table by more than twice the combined standard error.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Retrying failed fields with a stronger model

![Escalation never ran: validation never failed: weighted accuracy against cost per 1,000 documents, one point per what a validation failure does](../../images/benchmark-guidance/EX-11-fields.svg)

*Bands show ±2 standard errors.*

*Fake-W2: every value scored 0.99 or higher, too easy to separate.*

**Finding** (0.7.1.dev1-a78e7ec, December 2026; data `sha256:6290e591ebd4`): Warn, which only records validation failures, is a good place to start. On RealKIE invoices, escalating failed fields to Claude Sonnet 5.5 ran on few of them (its Claude Sonnet 5.5 calls averaged under 1,000 input tokens per invoice), added about 7% to the cost ($24 against $22 per 1,000 invoices) and gave no measurable gain in accuracy (0.80 against 0.79). On W-2 forms validation never failed, so escalation never ran. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1.dev1-a78e7ec, December 2026, us-west-2. Source: 12 Test Studio runs, listed in `benchmarks/results/guidance/EX-11.json`.*

On W-2 forms escalation never ran, so the differences there are run-to-run variation, including a cost difference wider than its standard errors.

| | |
|---|---|
| **Changes** | `extraction.validation.fail_action`, escalating to Claude Sonnet 5.5 (`reject` only flags the section, so it cannot change a value) |
| **Everything else** | The [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices); [Fake-W2-Tax-Forms (W-2 forms, 45 fields)](datasets.md#fake-w2-tax-forms-w-2-forms-45-fields) |
| **Models** | OCR: Amazon Textract (Layout) · Extraction: varies (the setting under test) · Scoring: Claude Haiku 5.5. |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | `extraction.validation.fail_action`, escalating to Claude Sonnet 5.5 (`reject` only flags the section, so it cannot change a value) | Weighted accuracy | Documents with every field right | Extraction tokens per page | Total tokens per page | Cost per 1,000 documents (USD) | Median seconds per document | [Cost per error prevented](marginal-cost-of-error.md) vs Warn (recommended) |
|---|---|---|---|---|---|---|---|---|
| RealKIE | **Warn (recommended)** | 0.79 ± 0.07 | 0 ± 0 | 6,781 ± 7.68 | 16,787 ± 311 | **$22.3 ± $0.10** | 34 ± 4.98 | — |
| RealKIE | Escalate to Claude Sonnet 5.5 | 0.8 ± 0.07 | 0 ± 0 | 6,789 ± 6.38 | 16,765 ± 160 | $23.8 ± $0.98 | 32 ± 2.83 | no measurable gain |
| Fake-W2 | **Warn (recommended)** | 1 ± 0 | 0.78 ± 0.03 | 7,436 ± 40 | 18,243 ± 269 | $7.98 ± $0.04 | 29 ± 2.13 | — |
| Fake-W2 | Escalate to Claude Sonnet 5.5 | 1 ± 0 | 0.82 ± 0.07 | 7,424 ± 36 | 18,265 ± 235 | **$7.40 ± $0.03** | 27 ± 0.21 | — |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Schema enforcement

![The forced tool costs W-2 accuracy; structured output matches the prompt: weighted accuracy against cost per 1,000 documents, one point per schema enforcement, by model](../../images/benchmark-guidance/EX-12-fields.svg)

*Bands show ±2 standard errors. Cost axes differ by dataset.*

**Finding** (0.7.1.dev1-a78e7ec, December 2026; data `sha256:82fd48a3082f`): Structured output, or the schema in the prompt, is a good place to start; structured output is off by default and works with Claude models only ([Schema enforcement](../schema-enforcement.md)). Avoid the forced tool: with Claude Haiku 5.5 it lowered W-2 accuracy from 0.995 to 0.91. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1.dev1-a78e7ec, December 2026, us-west-2. Source: 42 Test Studio runs, listed in `benchmarks/results/guidance/EX-12.json`.*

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
| Forced tool | 0.82 ± 0.03 | — | 0.63 ± 0.06 |
| Structured output | 0.79 ± 0.04 | 0.82 ± 0.03 | — |

**RealKIE: documents with every field right**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|
| Schema in prompt | 0.07 ± 0.02 | 0.03 ± 0.02 | 0.00 |
| Forced tool | 0.00 | — | 0.00 |
| Structured output | 0.00 | 0.00 | — |

**RealKIE: cost per 1,000 documents (USD)**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|
| Schema in prompt | $26.7 ± $1.30 | $91.2 ± $1.34 | $32.3 ± $6.68 |
| Forced tool | $22.1 ± $0.10 | — | $22.1 ± $0.18 |
| Structured output | $22.5 ± $0.04 | $85.1 ± $1.45 | — |

**Fake-W2: weighted accuracy**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|
| Schema in prompt | 0.99 ± 0.00 | 1.00 ± 0.00 | 0.85 ± 0.01 |
| Forced tool | 0.91 ± 0.01 | — | 0.83 ± 0.01 |
| Structured output | 1.00 ± 0.00 | 1.00 ± 0.00 | — |

**Fake-W2: documents with every field right**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|
| Schema in prompt | 0.73 ± 0.07 | 0.78 ± 0.02 | 0.00 |
| Forced tool | 0.03 ± 0.02 | — | 0.00 |
| Structured output | 0.80 | 0.80 | — |

**Fake-W2: cost per 1,000 documents (USD)**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 | Amazon Nova 2 Lite |
|---|---|---|---|
| Schema in prompt | $7.99 ± $0.02 | $20.9 ± $0.09 | $8.53 ± $0.04 |
| Forced tool | $7.38 ± $0.01 | — | $8.81 ± $0.04 |
| Structured output | $7.39 ± $0.02 | $19.9 ± $0.07 | — |

*The [baseline setup](index.md#baseline-setup) is *Structured output* with *Claude Haiku 5.5*.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Schema enforcement and long lists

![Structured output can lose line items; asking for every row helps: list recall against cost per 1,000 documents, one point per schema enforcement, by model](../../images/benchmark-guidance/EX-14-fields.svg)

*Bands show ±2 standard errors.*

**Finding** (0.6.17.dev1-799757b, December 2026; data `sha256:5aef06c27da1`): If your documents have lists, start with the schema in the prompt. Structured output lost line items: the average list score fell from 0.55 to 0.44 with Claude Haiku 5.5 and from 0.59 to 0.52 with Claude Sonnet 5.5, and it scored the same when we ran it on 0.7.1. Weighted accuracy fell only with Haiku 5.5, from 0.83 to 0.79. If you use structured output, ask for every row in the list's description. That brought Sonnet 5.5 back to 0.58 and Haiku 5.5 to 0.49, and on 0.7.1 to 0.60 and 0.52. Avoid the forced tool: it returned the string `"null"` for missing numbers, and Claude Sonnet 5.5, Opus 5.5, Sonnet 5.6 and Opus 5.6 don't support it ([supported models](../schema-enforcement.md#supported-models)).

<details>
<summary>Details</summary>

*Measured on release 0.6.17.dev1-799757b, December 2026, us-east-1. Source: 63 Test Studio runs, listed in `benchmarks/results/guidance/EX-14.json`.*

These runs used a build from before structured output was released. We also ran four of the setups on 0.7.1 (build `0.7.1-develop-495c1df`): structured output, with and without "list every row", for Claude Haiku 5.5 and Claude Sonnet 5.5, on the same 75 invoices, 3 runs each. Their figures are marked "0.7.1" here and come from `benchmarks/results/guidance/reruns/0.7.1-develop-495c1df/EX-14.json`. The Finding, the chart and the tables further down use the earlier build. In all 900 results on 0.7.1, structured output was applied and nothing fell back to the prompt.

One thing differs between the builds' invoice requests: structured output now lets `Agency` and `Advertiser`, the two required fields, come back as null. The prompt and forced tool requests are the same, so we didn't rerun them. Comparing a 0.7.1 figure with the prompt therefore compares two builds.

List recall below pools the line items of all 75 invoices, so the longest ones decide it: one invoice has 1,490 of them. Averaging Stickler's list score over the 71 invoices with line items gives them equal weight:

| | Claude Haiku 5.5 | Claude Sonnet 5 | Claude Sonnet 5.5 | Claude Opus 5.5 |
|---|---|---|---|---|
| Schema in prompt | 0.55 | 0.56 | 0.59 | 0.65 |
| Forced tool | 0.39 | 0.56 | — | — |
| Structured output | 0.44 | 0.56 | 0.52 | 0.62 |
| Structured output, 0.7.1 | 0.44 | — | 0.53 | — |
| Structured output, list every row | 0.49 | — | 0.58 | — |
| Structured output, list every row, 0.7.1 | 0.52 | — | 0.60 | — |

The comparisons below are between the same invoices, ±2 standard errors.

Structured output's drop from the prompt is measurable for Claude Haiku 5.5 (0.11 ± 0.05) and Claude Sonnet 5.5 (0.07 ± 0.04), and 0.7.1 scored the same as the earlier build (within 0.01 for both). For Claude Opus 5.5 the drop shows only on the 5 invoices with more than 100 line items. Claude Sonnet 5 shows none. Weighted accuracy counts the whole list as one field. It fell for Claude Haiku 5.5 (0.04 ± 0.02), and not measurably for the other models.

[EX-12](#schema-enforcement) ran five of these setups on a 0.7.1 build, on 20 of these invoices. Claude Haiku 5.5 dropped by the same amount: 0.67 to 0.51 there, 0.66 to 0.51 here on the same invoices. For Claude Sonnet 5.5, 20 invoices are too few to tell. We haven't run Textract Tables, Claude Sonnet 5 or Claude Opus 5.5 on 0.7.1.

On invoices with more than 30 line items, the models sometimes return one row for the whole table ("… 392 spots", with the total as the rate). They do it with the schema in the prompt too, but both kinds of enforcement make it more frequent. The replies weren't cut off, and Textract Tables didn't prevent it. Claude Sonnet 5 kept its rows.

"List every row" adds this to the description of the `LineItems` list: "Return one entry for every row printed in the document, in document order. List every row, however many there are; never combine, total or summarize rows." We haven't tried it with the schema in the prompt. It raised structured output's list score on both builds:

| | Claude Haiku 5.5 | Claude Sonnet 5.5 |
|---|---|---|
| Gain over structured output, earlier build | 0.05 ± 0.04 | 0.06 ± 0.04 |
| Gain over structured output, 0.7.1 | 0.08 ± 0.05 | 0.07 ± 0.05 |
| Difference from the prompt, earlier build | −0.06 ± 0.05 | −0.01 ± 0.04 |
| Difference from the prompt, 0.7.1 (two builds) | −0.03 ± 0.05 | +0.01 ± 0.04 |

So Claude Sonnet 5.5 gets back to the prompt's level. Claude Haiku 5.5 gets back about half of what it lost on the earlier build and about three quarters on 0.7.1.

Very long lists are hit or miss. The invoices with 247, 309 and 392 line items come back complete in some runs and as a few rows in others. With "list every row", Claude Sonnet 5.5 returned them complete in 2 of 9 tries on the earlier build and 8 of 9 on 0.7.1. That is why its pooled list recall rose from 0.22 to 0.33 while its average list score barely moved. No setup returned more than 3 rows of the 1,490-item invoice.

More rows cost more. On 0.7.1, "list every row" took Claude Sonnet 5.5 from $114 to $152 per 1,000 invoices. The prompt cost $125 on the earlier build. Don't compare Claude Haiku 5.5's costs: they depend on how much cached prompt each run reused. Structured output cost $34 on the earlier build and $42 on 0.7.1.

Share of invoices that passed schema validation:

| | Claude Haiku 5.5 | Claude Sonnet 5 | Claude Sonnet 5.5 | Claude Opus 5.5 |
|---|---|---|---|---|
| Schema in prompt | 0.96 | 0.90 | 0.96 | 0.99 |
| Forced tool | 0.80 | 0.86 | — | — |
| Structured output | 1.00 | 1.00 | 1.00 | 1.00 |
| Structured output, 0.7.1 | 0.96 | — | 0.97 | — |
| Structured output, list every row | 1.00 | — | 1.00 | — |
| Structured output, list every row, 0.7.1 | 0.96 | — | 0.98 | — |

On 0.7.1, every structured output failure was a null `Agency`. The earlier build couldn't leave a required field empty, so Claude Haiku 5.5 wrote the string `"null"` there on three invoices. On 0.7.1 that string never appeared. A null in a required field was the prompt's only kind of failure too. Mark a field required only if every document has it. Most of the forced tool's failures were numbers returned as the string `"null"`.

On OmniAI, every setup passed schema validation and weighted accuracy was level. Structured output got more documents fully right with Claude Haiku 5.5 (0.42 against 0.39) and fewer with Claude Sonnet 5.5 (0.46 against 0.47). Delivery notes have 36 optional fields and structured output allows 28, so they used the prompt. OmniAI's list recall isn't shown: its nested shift cells match almost nothing in any setup. Counted by employee, Claude Sonnet 5.5 with structured output missed 25 to 30 of 384 employees in 2 of 3 runs; the prompt missed 1.

| | |
|---|---|
| **Changes** | Schema enforcement (`extraction.structured_output.enabled`, `extraction.forced_tool.enabled`) |
| **Everything else** | The [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified, all 75 invoices](datasets.md#realkie-fcc-verified-all-75-invoices); [OmniAI-OCR-Benchmark, all 9 formats (293 documents)](datasets.md#omniai-ocr-benchmark-all-9-formats-293-documents) |
| **Models** | OCR: varies (the setting under test) · Extraction: varies (the setting under test) · Scoring: Claude Haiku 5.5. Classification by dataset: OmniAI — Claude Haiku 5.5, holistic. |
| **Runs** | 3 per document, per value; N: RealKIE, all — 75 documents × 3 runs; OmniAI — 293 documents × 3 runs |

**RealKIE, all: list recall**

| | Claude Haiku 5.5 | Claude Sonnet 5 | Claude Sonnet 5.5 | Claude Opus 5.5 |
|---|---|---|---|---|
| Schema in prompt | 0.15 ± 0.01 | 0.22 ± 0.00 | 0.21 ± 0.01 | **0.36 ± 0.04** |
| Forced tool | 0.06 ± 0.01 | 0.20 ± 0.01 | — | — |
| Structured output | 0.09 ± 0.01 | 0.22 ± 0.01 | 0.13 ± 0.01 | 0.21 ± 0.01 |
| Structured output, list every row | 0.17 ± 0.03 | — | 0.22 ± 0.04 | — |
| Schema in prompt, Textract Tables | 0.16 ± 0.00 | — | — | — |
| Structured output, Textract Tables | 0.10 ± 0.01 | — | — | — |

**RealKIE, all: weighted accuracy**

| | Claude Haiku 5.5 | Claude Sonnet 5 | Claude Sonnet 5.5 | Claude Opus 5.5 |
|---|---|---|---|---|
| Schema in prompt | 0.83 ± 0.02 | 0.82 ± 0.02 | 0.83 ± 0.02 | 0.85 ± 0.02 |
| Forced tool | 0.80 ± 0.02 | 0.82 ± 0.02 | — | — |
| Structured output | 0.79 ± 0.02 | 0.83 ± 0.02 | 0.83 ± 0.02 | 0.85 ± 0.02 |
| Structured output, list every row | 0.80 ± 0.02 | — | 0.83 ± 0.02 | — |
| Schema in prompt, Textract Tables | 0.82 ± 0.02 | — | — | — |
| Structured output, Textract Tables | 0.77 ± 0.02 | — | — | — |

**RealKIE, all: documents with every field right**

| | Claude Haiku 5.5 | Claude Sonnet 5 | Claude Sonnet 5.5 | Claude Opus 5.5 |
|---|---|---|---|---|
| Schema in prompt | 0.04 ± 0.00 | 0.03 ± 0.01 | 0.03 ± 0.01 | 0.05 ± 0.01 |
| Forced tool | 0.00 | 0.02 ± 0.00 | — | — |
| Structured output | 0.01 ± 0.01 | 0.03 ± 0.01 | 0.01 ± 0.01 | 0.04 ± 0.01 |
| Structured output, list every row | 0.00 | — | 0.02 ± 0.00 | — |
| Schema in prompt, Textract Tables | 0.02 ± 0.00 | — | — | — |
| Structured output, Textract Tables | 0.00 | — | — | — |

**RealKIE, all: cost per 1,000 documents (USD)**

| | Claude Haiku 5.5 | Claude Sonnet 5 | Claude Sonnet 5.5 | Claude Opus 5.5 |
|---|---|---|---|---|
| Schema in prompt | $41.9 ± $2.25 | $132 ± $2.84 | $125 ± $4.15 | $240 ± $7.72 |
| Forced tool | $31.5 ± $0.87 | $130 ± $2.37 | — | — |
| Structured output | $34.3 ± $2.64 | $126 ± $1.50 | $112 ± $0.87 | $211 ± $1.79 |
| Structured output, list every row | $44.2 ± $4.05 | — | $131 ± $5.97 | — |
| Schema in prompt, Textract Tables | $96.5 ± $1.28 | — | — | — |
| Structured output, Textract Tables | $91.9 ± $0.54 | — | — | — |

**OmniAI: weighted accuracy**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 |
|---|---|---|
| Schema in prompt | 0.96 ± 0.00 | 0.97 ± 0.00 |
| Forced tool | 0.97 ± 0.00 | — |
| Structured output | 0.96 ± 0.00 | 0.97 ± 0.00 |
| Schema in prompt, Textract Tables | 0.96 ± 0.00 | — |
| Structured output, Textract Tables | 0.96 ± 0.00 | — |

**OmniAI: documents with every field right**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 |
|---|---|---|
| Schema in prompt | 0.39 ± 0.00 | **0.47 ± 0.00** |
| Forced tool | 0.41 ± 0.01 | — |
| Structured output | 0.42 ± 0.01 | 0.46 ± 0.00 |
| Schema in prompt, Textract Tables | 0.37 ± 0.00 | — |
| Structured output, Textract Tables | 0.38 ± 0.00 | — |

**OmniAI: cost per 1,000 documents (USD)**

| | Claude Haiku 5.5 | Claude Sonnet 5.5 |
|---|---|---|
| Schema in prompt | $9.51 ± $0.01 | $29.4 ± $0.06 |
| Forced tool | **$8.91 ± $0.10** | — |
| Structured output | $9.21 ± $0.01 | $29.0 ± $0.18 |
| Schema in prompt, Textract Tables | $20.6 ± $0.04 | — |
| Structured output, Textract Tables | $20.5 ± $0.12 | — |

*The [baseline setup](index.md#baseline-setup) is *Structured output* with *Claude Haiku 5.5*. A bold figure beats every other in its table by more than twice the combined standard error.*

*Costs use on-demand prices for us-east-1 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Blueprint mode

![Blueprint mode matched Pipeline accuracy at five to seven times the cost: weighted accuracy and documents with every field right against cost per 1,000 documents, one point per the processing mode and, in Blueprint mode, the managed service](../../images/benchmark-guidance/EX-16-fields.svg)

*Bands show ±2 standard errors. Cost axes differ by dataset.*

**Finding** (0.7.1.dev1-a78e7ec, December 2026; data `sha256:c4dffeed7f9a`): Pipeline mode is a good place to start. On RealKIE invoices, Blueprint mode scored within the noise of Pipeline mode on both services (weighted accuracy 0.78 against 0.79) and cost about seven times as much: $162 per 1,000 invoices against $22. On W-2 forms, Textract Insights scored as Pipeline mode did (weighted accuracy 1.00 on both, and 80% of forms with every field right on both), Bedrock Data Automation scored measurably lower (0.95, and 10% of forms with every field right), and both cost $40 per 1,000 forms against $8. The Blueprint mode costs are floors on W-2 forms: they leave out the charge Textract Insights adds for fields beyond 30 per blueprint, and the W-2 class has 44. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on release 0.7.1.dev1-a78e7ec, December 2026, us-west-2. Source: 18 Test Studio runs, listed in `benchmarks/results/guidance/EX-16.json`.*

| | |
|---|---|
| **Changes** | The processing mode (`use_aws_blueprints`) and, in Blueprint mode, the AWS managed service that runs the blueprints (`blueprint_service`) |
| **Everything else** | Pipeline mode runs the baseline setup. A Blueprint mode value hands OCR, classification and extraction to the managed service, with one blueprint per class made from the preset's classes by a blueprint sync; its confidence is the service's own. Human review is off for every value (`hitl.enabled: false`): with the preset's review setting on, Blueprint mode held every document for review, which Pipeline mode did not; the rest as in the [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices); [Fake-W2-Tax-Forms (W-2 forms, 45 fields)](datasets.md#fake-w2-tax-forms-w-2-forms-45-fields) |
| **Models** | OCR: Amazon Textract (Layout) · Extraction: varies (the setting under test) · Scoring: varies (the setting under test). |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | The processing mode (`use_aws_blueprints`) and, in Blueprint mode, the AWS managed service that runs the blueprints (`blueprint_service`) | Weighted accuracy | Documents with every field right | Median seconds per document | Cost per 1,000 documents (USD) | [Cost per error prevented](marginal-cost-of-error.md) vs Pipeline mode (recommended) |
|---|---|---|---|---|---|---|
| RealKIE | **Pipeline mode (recommended)** | 0.79 ± 0.07 | 0 ± 0 | **31 ± 2.47** | **$22.4 ± $0.19** | — |
| RealKIE | Blueprint · Bedrock Data Automation | 0.78 ± 0.1 | 0 ± 0 | 47 ± 13 | $162 | no measurable gain |
| RealKIE | Blueprint · Textract Insights | 0.78 ± 0.09 | **0.05 ± 0** | 163 ± 84 | $162 | no measurable gain |
| Fake-W2 | **Pipeline mode (recommended)** | 1 ± 0 | 0.8 ± 0 | 28 ± 0.63 | **$7.87 ± $0.20** | — |
| Fake-W2 | Blueprint · Bedrock Data Automation | 0.95 ± 0.02 | 0.1 ± 0 | 36 ± 3.83 | $40.0 | no measurable gain |
| Fake-W2 | Blueprint · Textract Insights | 1 ± 0 | 0.8 ± 0 | 27 ± 4.59 | $40.0 | no measurable gain |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Agentic extraction on hard documents

![Single-pass scored higher on hard documents, unless output runs out: weighted accuracy against cost per 1,000 documents, one point per extraction mode and the correction pass](../../images/benchmark-guidance/EX-17-fields.svg)

*Bands show ±2 standard errors.*

**Finding** (0.7.1-develop-94f32a9, December 2026; data `sha256:0cc6a10ab1c7`): Keep single-pass extraction on documents like these. On ExtractBench Pro it scored 0.53 weighted accuracy against agentic's 0.34, higher on 18 of the 26 documents and lower on 5, in two runs each with no document failed. Use agentic for a document single-pass cannot finish: on three documents it returned almost nothing and flagged each `extraction_incomplete`. The correction pass scored 0.40 for about 28% more total cost over its two runs; two runs do not establish that gain.

<details>
<summary>Details</summary>

*Measured on each dataset's preset, not the baseline setup.*

*Measured on release 0.7.1-develop-94f32a9, December 2026, us-west-2. Source: 6 Test Studio runs, listed in `benchmarks/results/guidance/EX-17.json`.*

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
| ExtractBench Pro | Single-pass (Simple, preset default) | 0.53 ± 0.15 | **0.21 ± 0.04** | **6,584 ± 15** | 43,923 ± 6,465 | $1,095 | 306 ± 5.23 | no measurable gain |
| ExtractBench Pro | Agentic (Advanced) | 0.34 ± 0.13 | 0 ± 0 | 23,456 ± 178 | **31,621 ± 786** | **$1,033** | **254 ± 32** | — |
| ExtractBench Pro | Agentic, correction pass on | 0.4 ± 0.14 | 0.02 ± 0.04 | 24,269 ± 891 | 42,132 ± 569 | $1,260 | 292 ± 16 | no measurable gain |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

*Costs come from one run of each value, the one that wrote the most prompt cache (the earliest, on a tie): the other runs read cache an earlier run wrote, which a document processed once would not.*

</details>

### Planned

We haven't run these yet.

- Field descriptions (EX-04)
- Few-shot examples for extraction (EX-05)
- Sections with several records (EX-13)
- Splitting errors and extraction (EX-15)

<!-- END GENERATED FAQ -->
