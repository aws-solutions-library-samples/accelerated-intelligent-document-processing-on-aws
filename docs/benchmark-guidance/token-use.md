---
title: "Token Use and Cost"
tableOfContents:
  maxHeadingLevel: 3
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Token Use and Cost

Every step after digitization sends tokens to a model, and tokens are what you pay for. We
report tokens, not prices, because tokens stay the same when prices change. To estimate cost,
multiply each step's tokens by the current price of its model.

## Using fewer tokens

**Your definitions.** The accelerator sends your field descriptions and few-shot examples
with every request, so they add tokens to every section. Prompt caching reads a repeated
prompt prefix at a reduced rate.

**Data quality.** Page images cost tokens in every step that reads them, and long files cost
more in every step.

**Settings.**

| Setting | What it changes | Benchmarks |
|---|---|---|
| Models | Each step's model sets its price and how many tokens it writes | [TU-05](#planned) |
| Prompt caching | Reads a repeated prompt prefix at a reduced rate | [TU-02](#planned) |
| Page images | Adds image tokens to each step that reads them | [TU-03](#planned) |
| All of the above | The cheapest configuration that keeps accuracy | [TU-04](#lowest-cost-configuration) |

Some benchmarks here reuse runs from other pages.

## Results

<details>
<summary>What the metrics mean</summary>

- *Tokens per page:* input, output and prompt cache reads and writes, per step.
- *Share of input from cache:* Amazon Bedrock bills cache reads at a reduced rate.
- *Accuracy:* where a benchmark trades tokens against it.

[Benchmark Datasets](datasets.md) describes each dataset.

</details>

<!-- BEGIN GENERATED FAQ -->

### Lowest-cost configuration

![Claude Haiku 5.5 and Layout only: same accuracy, a sixth the cost: weighted accuracy against cost per 1,000 documents, one point per configuration](../../images/benchmark-guidance/TU-04-fields.svg)

*Bands show ±2 standard errors. Cost axes differ by dataset.*

**Finding** (0.7.1.dev1-a78e7ec, December 2026; data `sha256:68fda818ccf7`): Claude Haiku 5.5 extraction with Textract Layout only is a good place to start. With confidence off it cost $21 per 1,000 invoices, against $147 for the default, at the same weighted accuracy. Scoring confidence with Claude Haiku 5.5 raises that to $29. Test it on your own documents.

<details>
<summary>Details</summary>

*Measured on each dataset's preset, not the baseline setup.*

*Measured on release 0.7.1.dev1-a78e7ec, December 2026, us-west-2. Source: 18 Test Studio runs, listed in `benchmarks/results/guidance/TU-04.json`.*

On synthetic W-2 forms it cost $5 per 1,000 against $34 for the default, and scored higher (0.998 against 0.966). Scoring with Claude Haiku 5.5 added $8 per 1,000 invoices and gave confidence that separates right from wrong values better than the default's (AUROC 0.71, against 0.47).

| | |
|---|---|
| **Changes** | Configuration |
| **Everything else** | As each dataset's [preset](index.md#baseline-setup) sets it |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices); [Fake-W2-Tax-Forms (synthetic W-2 forms, 45 fields)](datasets.md#fake-w2-tax-forms-synthetic-w-2-forms-45-fields) |
| **Models** | OCR: varies (the setting under test) · Extraction: varies (the setting under test) · Scoring: varies (the setting under test). |
| **Runs** | 3 per document, per value; N = 20 documents × 3 runs |

| Dataset | Configuration | Weighted accuracy | Documents with every field right | Total tokens per page | Cost per 1,000 documents (USD) | Median seconds per document | [Cost per error prevented](marginal-cost-of-error.md) vs Haiku 5.5, no scoring |
|---|---|---|---|---|---|---|---|
| RealKIE | Preset default | 0.81 ± 0.06 | 0.07 ± 0.07 | 21,549 ± 1,531 | $147 ± $3.18 | 37 ± 6.54 | no measurable gain |
| RealKIE | Claude Haiku 5.5, Layout only, confidence off | 0.83 ± 0.07 | 0.05 ± 0 | **7,107 ± 29** | **$20.7 ± $0.06** | **21 ± 3.87** | — |
| RealKIE | **Claude Haiku 5.5, Layout only, Claude Haiku 5.5 scoring (recommended)** | 0.82 ± 0.07 | 0.03 ± 0.03 | 21,445 ± 1,334 | $28.6 ± $0.17 | 35 ± 2.17 | no measurable gain |
| Fake-W2 (synthetic) | Preset default | 0.97 ± 0.01 | 0.22 ± 0.12 | 15,247 ± 35 | $33.8 ± $0.74 | 22 ± 0.24 | no measurable gain |
| Fake-W2 (synthetic) | Claude Haiku 5.5, Layout only, confidence off | 1 ± 0 | **0.82 ± 0.03** | **7,445 ± 64** | **$5.39 ± $0.05** | **15 ± 0.22** | — |
| Fake-W2 (synthetic) | **Claude Haiku 5.5, Layout only, Claude Haiku 5.5 scoring (recommended)** | 1 ± 0 | 0.77 ± 0.03 | 18,053 ± 96 | $7.89 ± $0.05 | 27 ± 0.78 | no measurable gain |

*A bold figure beats every other in its column, for that dataset, by more than twice the combined standard error. The bold name is the reference configuration.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Latency and throughput

![Most documents finish in under a minute: 95th-percentile seconds per document (p95) against cost per 1,000 documents, one point per dataset](../../images/benchmark-guidance/TU-06-fields.svg)

*Bands show ±2 standard errors. Cost axes differ by dataset.*

**Finding** (0.7.1.dev1-a78e7ec, December 2026; data `sha256:8212c05b11d4`): With the baseline setup and 20 documents sent at once to a stack doing nothing else, a RealKIE invoice (4 pages on average) took 27 seconds at the median and 59 seconds at the 95th percentile, a synthetic W-2 form 25 and 28 seconds, and a DocSplit packet (15 pages on average) 52 and 66 seconds. Those runs processed about 49 pages per minute of invoices, 25 of W-2 forms and 229 of packets. The times end where Test Studio's evaluation starts. A run's throughput depends on how quickly its 20 documents were started as well as on how long each took, so it is not the stack's capacity: a larger batch is limited by the stack's concurrency limit (100 workflows by default; these runs used 20) and by the account's Bedrock and Textract quotas. Time it on your own documents and volumes.

<details>
<summary>Details</summary>

*Measured on release 0.7.1.dev1-a78e7ec, December 2026, us-west-2. Source: 9 Test Studio runs, listed in `benchmarks/results/guidance/TU-06.json`.*

The cost here is higher than the same setup's cost on the other pages ($26 against $22 per 1,000 RealKIE invoices in EX-16), and is not comparable with it: with 20 documents sent at once, each writes its prompt to the cache instead of reading the entry an earlier document wrote.

| | |
|---|---|
| **Changes** | Nothing: the baseline setup, timed |
| **Everything else** | The baseline setup. Each run sends its documents at once to a stack running nothing else, one run at a time, so a run's documents run concurrently (20 at a time, under the stack's limit of 100); the rest as in the [baseline setup](index.md#baseline-setup) |
| **Datasets** | [RealKIE-FCC-Verified (20 invoices)](datasets.md#realkie-fcc-verified-20-invoices); [Fake-W2-Tax-Forms (synthetic W-2 forms, 45 fields)](datasets.md#fake-w2-tax-forms-synthetic-w-2-forms-45-fields); [DocSplit-Poly-Seq (20 packets)](datasets.md#docsplit-poly-seq-20-packets) |
| **Models** | OCR: Amazon Textract (Layout) · Extraction: Claude Haiku 5.5, single-pass · Scoring: Claude Haiku 5.5. Classification by dataset: DocSplit — Claude Haiku 5.5, holistic. |
| **Runs** | 3 per document, per value; N: RealKIE — 20 documents × 3 runs; Fake-W2 (synthetic) — 20 documents × 3 runs; DocSplit — 20 packets × 3 runs |

| Dataset | Nothing: the baseline setup, timed | Median seconds per document (p50) | 95th-percentile seconds per document (p95) | Pages per minute | Documents per minute | Cost per 1,000 documents (USD) |
|---|---|---|---|---|---|---|
| RealKIE | **Baseline setup (baseline)** | 27 ± 6.06 | 59 ± 8.24 | 49 ± 4.48 | 12 ± 1.11 | $26.0 ± $0.16 |
| Fake-W2 (synthetic) | **Baseline setup (baseline)** | 25 ± 0.43 | 28 ± 0.59 | 25 ± 2.36 | 25 ± 2.36 | $7.96 ± $0.04 |

*The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

![How long does a document take, and how many pages per minute does a stack process?: 95th-percentile seconds per document (p95) against cost per 1,000 packets, one point per dataset](../../images/benchmark-guidance/TU-06-packet.svg)

*Bands show ±2 standard errors.*

| Dataset | Nothing: the baseline setup, timed | Median seconds per packet (p50) | 95th-percentile seconds per packet (p95) | Pages per minute | Documents per minute | Cost per 1,000 packets (USD) |
|---|---|---|---|---|---|---|
| DocSplit | **Baseline setup (baseline)** | 52 ± 8.87 | 66 ± 8.06 | 229 ± 11 | 15 ± 0.77 | $122 ± $2.30 |

*The bold name is the value the [baseline setup](index.md#baseline-setup) uses.*

*Costs use on-demand prices for us-west-2 from [config_library/pricing.yaml](../../config_library/pricing.yaml) as of 2026-12-23. Amazon Bedrock and Amazon Textract only; Lambda and other AWS charges are not included.*

</details>

### Planned

We haven't run these yet.

- Prompt caching in extraction (TU-02)
- Token cost of page images (TU-03)
- Tokens per extraction model (TU-05)

<!-- END GENERATED FAQ -->
