---
title: "GenAI IDP Accelerator Cost Considerations"
description: "Framework for estimating solution costs"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# GenAI IDP Accelerator Cost Considerations

> **INFORMATION DOCUMENT**  
> This document provides conceptual guidance on the cost factors to consider when using the GenAI Intelligent Document Processing (GenAIIDP) Accelerator solution.

This document provides a framework for understanding the cost elements of running the GenAI IDP Accelerator solution. It outlines the primary contributors to cost and provides guidance on cost optimization across both processing modes.

## Key Cost Drivers

The primary cost drivers for the GenAI IDP Accelerator solution include:

### 1. Document Processing Services

Both processing modes are present in every deployment, and the `use_aws_blueprints`
configuration flag selects which one runs. Document-processing cost therefore
follows the mode each document was processed under, not a deployment-time choice.

#### Blueprint mode (`use_aws_blueprints: true`)
- **Bedrock Data Automation**: The main cost component in this mode, charged per document processed.
- **Amazon Bedrock**: Used for summarization (if enabled) and the shared tail.

#### Pipeline mode (`use_aws_blueprints: false`, the default)
- **Amazon Textract**: Costs based on the number of pages processed, when the Textract OCR backend is used.
- **Converted documents** (text, CSV, Excel and Word files): no per-page charge. The OCR step renders these pages itself with local libraries instead of calling an OCR service, so their `converted/document_conversion` metering row is priced at $0.00. What they cost is the Lambda compute that rendering uses, which is metered and priced with the rest of that function's work.
- **Amazon Bedrock**: Costs based on the models used, input tokens processed, and output tokens generated — across classification, extraction, assessment and summarization. This is normally the largest line in this mode.
- **Cohere Embed v4 embeddings**: Section classification by embeddings ([Section classification by embeddings](classification.md#section-classification-by-embeddings)) meters each embedding call's input tokens, and the default pricing prices them at $0.12 per million input tokens, the InputTokenCount rate in the AWS price list for `us-east-1`. Text and image calls are priced at that one rate, because an image is billed as input tokens by its pixel count (about 196 pixels per token, so roughly 1,000 tokens for a page scaled to 512 pixels). The price list also lists a second, lower Embed v4 usage type ("Units", $0.00000002 per unit) without saying how it relates to these calls, so your bill may be lower than the estimate; the higher rate is the default so the estimate does not understate spend. The rows cover the `us.`, `eu.` and `global.cohere.embed-v4:0` profiles at the `us-east-1` rate. Multi-document discovery's embedding calls are not metered, so they are not in the estimate.

### 2. Storage Costs

- **Amazon S3**: Costs based on the amount of data stored and storage duration.
- **Amazon DynamoDB**: Costs based on the stored document metadata.

### 3. Processing Infrastructure

- **AWS Lambda**: Costs based on request count, duration, and memory usage. Every function in the solution runs on arm64, so the default pricing uses the arm64 `us-east-1` list prices: $0.0000133334 per GB-second (`lambda/duration`) and $0.20 per million requests (`lambda/requests`).
- **AWS Step Functions**: Costs based on state transitions for workflow orchestration.
- **Amazon SQS**: Costs based on message count for document queue management.

### 4. Additional Services (and the always-on floor)

- **Amazon CloudWatch**: Costs for logs and metrics.
- **Amazon Cognito**: Costs based on monthly active users.
- **Amazon API Gateway**: Costs based on REST API requests. The UI polls for document and job status, so request volume scales with the number of open browser tabs as well as document throughput; polling pauses on hidden tabs.
- **Bedrock Knowledge Base**: Costs for queries and storage if this optional feature is used.

### The split that matters for setting a budget

The drivers above divide into two groups that behave completely differently, and
a budget set without separating them will be wrong in one direction or the other:

| | What it is | How it scales |
|---|---|---|
| **Per-document** | Bedrock inference (classification, extraction, assessment, summarization, and the `LLM` comparisons of [evaluation](evaluation.md) when it is enabled), Textract or BDA, the Lambda and Step Functions work around them | Linear in documents × pages, and **dominated by Bedrock inference**. Retries multiply it: a document that retries a Bedrock call several times pays for each attempt |
| **Always-on** | S3 and DynamoDB storage, CloudWatch logs and metrics, Cognito monthly active users, the API Gateway requests the UI's polling makes, and — if enabled — a Bedrock Knowledge Base vector store | Roughly flat per month. Independent of how many documents you process, including when you process none |

Two consequences. First, a deployment that processes nothing still costs money,
so a budget must leave room for the floor — the customer-managed KMS key the stack
always creates is part of it, billed per key per month.

Second, an optional feature can move the floor by far more than document volume
does, and the Knowledge Base is the clearest case: which vector store you pick
decides how much. The default `OPENSEARCH_SERVERLESS` provisions an OpenSearch
Serverless collection billed for its provisioned capacity whether or not you query
it, while the `S3_VECTORS` alternative is priced as storage. The other optional
resource billed for existing rather than for being used is the bastion host
(`DeployBastionHost=true`, default `false`), an EC2 instance charged by the hour for
as long as it is running.

## Cost Optimization Strategies

1. **Right-size your model selection**:
   - Use simpler models for routine document processing
   - Reserve more powerful models for complex documents requiring higher accuracy

2. **Configure OCR features appropriately**:
   - Only enable Textract features you need (e.g., TABLES, FORMS, SIGNATURES)
   - Select processing options based on document requirements

3. **Implement prompt caching**:
   - The solution supports prompt caching, which bills a cached prompt prefix at a tenth of the input price on most Claude models (a twentieth on Claude Sonnet 5.5, Opus 5.5, Sonnet 5.6 and Opus 5.6) when it is read again within five minutes
   - It can also cost more: a cached prefix that is not read again within that window is billed at about 25% more than with no cache point (on the prefix only, not the whole request), and a prefix below the model's minimum (1,024 tokens on Claude Sonnet 5) is never cached ([prompt caching study](./benchmarking/studies/prompt-caching.md))
   - Especially effective when using few-shot examples, as these can be cached across invocations

4. **Optimize document preprocessing**:
   - Compress images before processing to reduce Token costs

5. **Implement tiered storage**:
   - Move older processed documents to S3 Infrequent Access or Glacier
   - Implement lifecycle policies based on document age

6. **Monitor and alert on costs**:
   - Set up AWS Budgets to track spending
   - Create alerts for unusual processing volumes

7. **Optimize knowledge base usage** (if used):
   - Limit knowledge base queries to essential use cases
   - Implement caching for common queries

## Cost Monitoring and Estimation

### Built-in Web UI Cost Estimation

The GenAI IDP Accelerator solution includes a built-in cost estimation feature in the web UI that calculates and displays the actual processing costs for each document. This feature:

- Tracks and displays costs per service/API used during document processing
- Breaks down costs by input tokens, output tokens, and page processing
- Shows the total estimated cost for each document processed: the **Estimated Cost** of a reprocessed document is the sum of all its runs, each run counted once
- Enables per-page cost analysis for detailed cost monitoring
- Uses service pricing from the solution configuration, which can be modified to reflect any pricing variations or special agreements

This real-time cost tracking helps you monitor actual usage patterns and optimize costs based on real-world usage.

**Model calls whose result was not used are still counted.** An Advanced-mode
(agentic) extraction run that stops on an error, or that ends without a valid
extraction, adds the tokens of every model call it completed to the document's
metering under its step. The case you will see in the estimate is a failed
[validation escalation](extraction-and-confidence.md#schema-validation-and-model-escalation): it keeps the original result, the document
continues, and the escalation's calls appear under `ExtractionEscalation`. When an
extraction attempt fails with a transient error and Step Functions retries it, the
calls of the failed attempt are not counted; only the attempt that finishes is.

**A classification or summarization attempt that fails transiently records what it
spent.** The step is retried, so the document keeps its `CLASSIFYING` or `SUMMARIZING`
status rather than being shown as failed, and the usage of the calls the attempt
completed is kept on the document's tracking record, under the execution and the
attempt. Every failed attempt is kept, so a step that failed transiently several times
counts all of them, each once. The workflow tracker adds them to the execution's usage
when the execution ends, whether it then fails or a retry succeeds, so the usage
reported for the execution and the document's **Estimated Cost** both include them.
Page-level classification works differently: the pages each attempt classified are
cached, and every later attempt restores them with their usage, so their usage is
already in the attempt that finishes and is not kept apart. While a retry is in
progress, the **Estimated Cost** does not yet include the failed attempts' usage.

**Pages an OCR retry recovers are counted.** When the OCR step is retried, for
example after Textract or Bedrock throttling, the retry reuses the pages the failed
attempt had finished instead of processing them again. This happens only for PDFs,
the one input whose pages a retry skips. Each page of a PDF stores the usage it was
billed for next to its OCR output, and the retry adds that usage back, so the
document's OCR usage counts every page once however many attempts it took. See
[the OCR module README](../lib/idp_common_pkg/idp_common/ocr/README.md#pages-recovered-by-a-retry-are-still-metered).

**A workflow that fails still reports what it spent.** A workflow execution that
ends `FAILED`, `TIMED_OUT` or `ABORTED` writes its usage to the reporting `metering`
table like one that succeeds, with `execution_status` saying how it ended, so the
reports show actual spend including failed attempts. Its usage is what the stages
that ran had recorded on the document's tracking record: the step that failed, and
the shards of a section map that finished before another shard failed, are not in
it, except for the classification and summarization attempts described above. Each execution is reported once, under its `execution_arn`, and reprocessing a
failed document is a new execution with a record of its own. To see the failed
attempts on their own, filter on `execution_status`; see
[Reporting Database](reporting-database.md#metering-table).

**Advanced-mode extraction counts the calls that compact its conversation.** When an
agentic extraction's conversation grows too large for the model's context window,
the agent summarizes its oldest turns with an extra call to the extraction model.
Those calls are counted under the section's `Extraction` step and the extraction
model, whether or not the extraction then succeeds.

**Validation escalation is one row in both extraction modes.** The calls a
[validation escalation](extraction-and-confidence.md#schema-validation-and-model-escalation)
makes to the escalation model are metered under the context
`ExtractionEscalation`, whether the section was extracted in Simple or Advanced
mode. Documents that earlier releases processed in Simple mode carry those calls
under `Extraction-Escalation` instead, so a query over the `metering` table that
groups escalation cost across releases should match both spellings, for example
`context IN ('ExtractionEscalation', 'Extraction-Escalation')`.

**The correction pass is a row of its own.** The calls of Advanced extraction's
opt-in [correction pass](extraction-and-confidence.md) are metered under the
context `ExtractionCorrection`, on the model it ran on
(`extraction.agentic.correction_pass.model_id`, or the extraction model when that
is empty), so its cost appears beside the Extraction row rather than inside it.
The confidence re-score of the values it changed is metered under `Assessment`.

#### Editing the pricing table

Administrators change prices on the **Pricing** page. The shipped rates come from
`config_library/pricing.yaml` and are stored at deployment as the stack's default
pricing; what you save is stored separately as custom pricing.

A price is a non-negative decimal number, optionally with an exponent: `0.0015`,
`6.0E-8` and `.5` are prices. Hexadecimal (`0x10`), `Infinity`, `NaN` and digit
separators (`1_000`) are not, because the cost reports and the web UI read them
differently. A sign and surrounding spaces are not accepted either, so that every
saved price has one form. A missing price (`null`) is refused as well. Earlier
releases stored a null sent to the backend as `0.0`, so such a price now reads as a
plain zero: it is valued at $0 and is not listed for correction. The Pricing page
marks an invalid value and will not save the table until it is corrected, and the
backend refuses to store one.

A custom table saved by an earlier release can still hold such a value. It still
loads, and the page lists the value for correction. A value whose only problem is
surrounding spaces is still priced, because the reports and the web UI both read it.
Any other invalid value is reported as unpriced until it is corrected, in the cost
reports and in the document's Estimated Cost table alike. That holds even for a unit
that would cost nothing if the table did not list it (one the solution treats as
non-chargeable, such as Bedrock `totalTokens`) and for a row whose count is 0.

The Pricing page saves the whole table, and the stack prices with the shipped
defaults with your saved table laid over them, model by model and unit by unit:

- A rate you saved overrides the default rate for that unit of that model.
- A unit or model you added that the defaults do not have is kept.
- A default unit or model your saved table does not mention is priced at its
  default rate. So a model that a later release adds to `pricing.yaml` is priced
  on a stack that saved the page before the upgrade.
- A model listed more than once is one model: its units are combined, and for a
  unit more than one row lists, the last row's rate applies. The cost reports,
  the hourly control-plane cost table and the document's Estimated Cost table
  all read a repeated name this way.

Two consequences follow:

- ⚠️ A rate that a later release corrects in `pricing.yaml` does not reach a unit
  your saved table holds, even if you never edited that unit, because every save
  stores the whole table. Saving once pins the defaults of that moment for every
  row in the table.
- A default row cannot be deleted. The saved table records no deletions, so a
  deleted default row would be back at its default rate once the table is saved and
  the page reloaded; the Pricing page therefore disables **Delete unit** on every
  row from the default price list and says why. A row removed in the JSON or YAML
  view, or left out of an imported file, comes back in the same way. To have a
  default model cost nothing in the reports, set its rates to `0` instead. Rows you
  added stay deletable, and every row stays editable.

To put one default row back to its default rate, choose **Restore default price**
on that row; it is available when the row's price differs from the default.

To pick up the current defaults for every row, choose **Restore default (All)** on
the Pricing page, which discards the saved table, and then re-apply your own
changes. The button is enabled whenever the table on the page differs from the
defaults: a price that differs by any amount (the same value in a different
notation, such as `2.2E-6` and `0.0000022`, does not count), a row the defaults do
not have, or a default row removed in the JSON or YAML view or by an import and not yet saved.

### What the estimate cannot express: prices that change with request size

The estimate multiplies a token count by one rate per unit. A model that instead
charges a different rate above a size threshold cannot be expressed that way, so
it is reported at one of its two rates. One model offered here works like that:

- **OpenAI GPT-6 Astra** bills input above **272,000 tokens** at roughly double,
  and the estimate uses its standard rate, so a request over that line is
  **under-reported**. This is easy to hit by accident, because the accelerator
  derives its shard and summarization budgets from the model's declared window.
  See [OpenAI models](openai-models.md) for the derived budgets and two ways to
  remove the discrepancy.

**Long-context Claude models (a `:1m` model ID) are not such a case.** The `:1m`
suffix selects the 1M-token context window, and that window is priced at the
model's standard per-token rates — a 900K-token request costs the same per token
as a 9K-token one. There is one rate, and the estimate reports it. Bedrock's
published price list confirms it: every one of the six models offered with the
suffix has exactly one input-token rate per routing mode and service tier, with no
token-volume band at all (AWS Price List offer file
`AmazonBedrockFoundationModels`, version 20260911124410, retrieved 2026-09-17),
and Anthropic states the same directly in its
[long context pricing](https://platform.claude.com/docs/en/about-claude/pricing#long-context-pricing).

Before v0.6.9 these models were reported at a premium — 2× input, 1.5× output —
on every request. That premium was the rate card of an earlier Claude 1M-context
beta and applied to none of the models offered with the suffix, so it simply
overstated their cost, by up to 1.8× in document cost tables, the Athena rollups,
benchmark summaries and evaluation reports. Nothing was ever overspent; the defect
was in the rate card, not in what Bedrock charged. If you compare reports across
that upgrade, expect reported `:1m` costs to drop
([#899](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/899)).

A banded price like Astra's cannot be resolved by the cost report itself: token
counts are summed per processing step and model across every call made on a
document before any price is looked up, so the report cannot tell one
250,000-token request from ten 25,000-token ones. Charging a band off that sum
would be wrong, not approximate. It could be resolved where the metering record is
first written, which does see one request at a time — everywhere except the
agentic extraction path, where the agent framework reports only usage already
accumulated across the agent loop. Until then, only the per-request numbers in
your AWS bill, or a Cost and Usage Report, settle a large-request bill exactly.

### `DocumentEstimatedCost` — a CloudWatch metric you can alarm on

The cost of each processing run is also emitted to CloudWatch when the run's
reporting data is written, in the namespace named after your stack, alongside a
companion metric:

| Metric | Unit | Meaning |
|---|---|---|
| `DocumentEstimatedCost` | None (USD) | One datapoint per completed run of a document, carrying exactly the cost written to that run's metering rows: a reprocess or a finished review emits the cost of the stages it ran, not the document's total. Use `Sum` over a period for spend in that period, `Average` for cost per run, `Maximum` for the most expensive single run, `SampleCount` for runs completed |
| `UnpricedMeteringRows` | Count | How many of that document's metering rows had no price in `pricing.yaml`, or listed a unit whose price cannot be read. **Read this alongside the cost.** A non-zero value means the cost figure is short by an unknown amount, which is what a model missing from the pricing table looks like |

A document for which *no* row could be priced emits **no** cost datapoint rather
than a zero — a zero would read as a free document, pull the average down and
make a rolling sum under-report. A document priced at a genuine zero does emit
one. This matches the metering table, which writes NULL rather than `0.00` for an
unpriced row.

**Neither metric carries dimensions, deliberately.** CloudWatch bills per metric
per distinct dimension combination, so a `DocumentId` dimension would be one
billable metric per document, and a `DocumentClass` or `Model` dimension grows
with your taxonomy and your model choices. A cost metric that costs more than the
spend it reports is not a cost control. The namespace is already the stack name,
so deployments are separated without a dimension, and the per-document,
per-model, per-class breakdown already exists in the metering table, the Athena
rollups and the UI's cost panel. What those cannot do is drive an alarm, which is
the only thing this metric adds.

> **The metric reports; it does not enforce.** Nothing in the stack throttles,
> queues or stops processing when spend rises. `MaxConcurrentWorkflows` is the
> only ex-ante lever the stack has, it is set at deploy time, and nothing moves it
> at runtime.

To alarm on a spend rate, create an alarm on `Sum` of `DocumentEstimatedCost`
over a period that matches how fast you want to know — a 1-hour period with a
threshold at a few percent of your monthly expectation catches a runaway within
the hour, long before AWS billing data exists for it. That alarm is yours to
create: the stack does not create one, because the right threshold depends
entirely on your volume.

### AWS Cost Management Tools

The stack creates no budget. In addition to the built-in cost tracking, set these
up yourself:

- **AWS Cost Explorer**: Analyze and visualize your costs and usage over time
- **AWS Budgets**: Set a monthly cost budget and receive alerts when spend crosses
  a threshold — see the recommended starting amount below
- **AWS Cost and Usage Reports**: Generate detailed reports on your AWS costs and usage

#### Recommended starting budget

⚠️ **Scope the budget before you choose an amount, because the obvious scoping
does not work.** An account-wide budget is the only one this solution can be sure
is measuring something, and it measures *everything* in the account — so it is
the right answer only where the stack has the account to itself. Filtering a
budget to this stack's resource tags is the natural alternative and it would
report a figure far below real spend, for two reasons that compound:

1. **This solution's dominant cost carries no taggable resource.** Per-document
   Bedrock inference is on-demand model invocation, and AWS is explicit that
   [you cannot assign tags to on-demand models](https://repost.aws/knowledge-center/bedrock-add-cost-allocation-tags).
   There is no tagged resource in the request, so no resource-tag cost filter can
   see that spend. Amazon Textract API calls are the same. A stack-tag filter
   captures the Lambda, DynamoDB and S3 line items — the small ones — and misses
   the inference bill entirely.
2. **A tag reaches a cost filter only after it is activated.** Cost-allocation
   tags, including the `aws:cloudformation:stack-name` tag CloudFormation applies
   for you, do nothing until someone **activates** them in the payer account's
   Billing console. That is an account-level manual step, it can take up to 24
   hours to take effect, and it is forward-looking only — it does not
   retroactively tag spend already recorded.

So: **deploy the stack into its own AWS account if you need the number to be this
stack's**, and budget the account. If you must share an account, the route to
per-stack attribution is
[Bedrock application inference profiles](#cost-attribution-with-bedrock-application-inference-profiles)
below plus activated cost-allocation tags — and confirm in Cost Explorer that
your filter actually returns your spend before you trust a budget built on it.

There is no single recommended amount, because per-document cost across the
configurations this solution supports spans roughly two orders of magnitude.
Measured figures from the v0.6.16 benchmark bracket it. The OCR benchmark corpus
(20 real documents, extracted with Claude Sonnet 4.6) cost **$0.02–0.03 per
document** in simple mode, as the mean of each configuration
(`benchmarks/results/v0.6.16/core/summary.json`, rendered with
`benchmarks/harness/aggregate.py --reference-tables`). With the shipped default
(Claude Sonnet 5) on synthetic bank statements, a one-page form cost about $0.035
per document, 100-row statements $0.13–0.21 and 400-row statements $0.47–0.67,
as means over the nineteen configurations of the grid
([§5.5](benchmarking/config-guidance.md#55-recommendations-by-document-profile)).
The whole grid of 133 runs over seven statements (from a one-page, 5-row form to
17 pages and 800 rows, both extraction modes) cost **$53.39** with the shipped
default, **$87.51** with Claude Opus 5.5 and **$107.68** with Claude Opus 5 (both priced
at the `global.` rates; Opus 5.5's `us.` rates are 10% higher since
[#2812](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2812));
GPT-6 Astra cost at least $141.45, a lower bound because its long-context pricing
band is not modelled
([§5.1](benchmarking/config-guidance.md#51-extraction-model--the-full-grid)). A
66-page, 3,200-row statement cost $1.67–2.15 in advanced mode with the shipped
default
([§5.2](benchmarking/config-guidance.md#largest-document-tested-66-pages-3200-rows)).
See [the configuration guidance](benchmarking/config-guidance.md) for the full
matrix. Pick from your own arm of that range rather than averaging it.

The method, in order:

1. **Measure before you guess.** Process 20–50 representative documents and read
   the per-document cost from the web UI's cost panel, from
   `DocumentEstimatedCost`, or by querying `SUM(estimated_cost)` grouped by
   `document_id` in the metering table. That is your real per-document figure,
   for your documents, with your configuration.
2. **Budget = (monthly document volume × measured cost per document) + the
   always-on floor, then add 50% headroom.** The headroom is not padding: it is
   what stops a normal month of growth, or a retry-heavy day, from alarming at
   100% and training you to ignore the alert.
3. **If you have no measurement yet, start at $500 for a pilot.** It is well
   above a thousand-document month at the cheap end of the range above and well
   below a runaway, so the first notification tells you which regime you are in.
   Then replace it with the figure from step 2 after the first full month.

Set the threshold where you want to *find out*, not where you want to stop. An
80% notification is the useful one; by 100% the month is already spent. And note
that AWS Budgets refreshes up to three times a day and billing data itself lags
usage, so a budget is a monthly guardrail — the CloudWatch metric above is what
tells you within the hour.

## Cost Attribution with Bedrock Application Inference Profiles

Amazon Bedrock [Application Inference Profiles](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-profiles-create.html) let you tag Bedrock model invocations with custom cost-allocation tags (e.g., project, team, or migration program identifiers). Because all Bedrock calls in the GenAI IDP Accelerator are driven by model IDs in the configuration, you can enable cost attribution **without any code changes** — just create an inference profile and update the configuration.

### Why Use Application Inference Profiles?

By default, Bedrock usage appears in AWS Cost Explorer as a single line item per model. Application inference profiles enable you to:

- **Attribute Bedrock costs** to specific projects, teams, or migration programs using AWS cost-allocation tags
- **Track costs per workload** when multiple applications share the same AWS account
- **Support MAP (Migration Acceleration Program) tagging** — e.g., `map-migrated: migDNDBZMXMLZ`
- **Separate cost reporting** across different IDP document processing pipelines

### Step-by-Step Setup

#### Step 1 — Create an Application Inference Profile in the Bedrock Console

1. Open the **Amazon Bedrock Console** → **Inference** → **Inference profiles**
2. Click **Create inference profile**
3. Select the **foundation model** currently used in your IDP configuration (e.g., `us.anthropic.claude-sonnet-4-5-20250929-v1:0`)
4. Add your cost-allocation tags. For example:
   - `map-migrated`: `migDNDBZMXMLZ`
   - `project`: `my-idp-workload`
5. Note the **Application Inference Profile ARN** after creation — it will look like:
   ```
   arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/abcdef123456
   ```

> **💡 Tip:** Create separate inference profiles for each processing stage (classification, extraction, assessment) if you need per-stage cost breakdowns.
>
> Under `classification.strategy: split_then_classify` classification is **two** separately
> metered stages — `Splitting` and `SectionClassification` — each with its own
> model field, so it can take two inference profiles. Under `combined` (*Split and
> classify together (one call)* in the editor) it is one stage metered as
> `Classification`.

#### Step 2 — Update the IDP Configuration (No Code Change Needed)

1. In the IDP web UI, go to **Configuration › View/Edit Configuration** and open the profile from **Configuration Profiles**
2. Choose **View › JSON View** or **View › YAML View**
3. Find the `model` or `model_id` fields in the relevant processing step sections — for example:
   - **Classification**: `classification.combined.llm.model` (or, under `strategy: split_then_classify`, each call's `llm.model`: `classification.split_then_classify.splitting.llm.model` and `classification.split_then_classify.section_classification.llm.model`)
   - **Extraction**: `extraction.model`
   - **Assessment (confidence)**: `extraction.confidence.model`
   - **Summarization**: `summarization.model`
4. **Replace** the standard model ID or cross-region inference profile ID with the new **Application Inference Profile ARN**

   **Before:**
   ```yaml
   model: us.anthropic.claude-sonnet-4-5-20250929-v1:0
   ```

   **After:**
   ```yaml
   model: arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/abcdef123456
   ```

5. Click **Save Changes**

> **⚠️ Note:** Application inference profiles are region-specific. If you are using cross-region inference profiles (e.g., `us.*` or `eu.*` prefixes) for multi-region routing, be aware that an application inference profile pins invocations to the region where it was created. See the [EU Region Model Support](./eu-region-model-support.md) doc for details on cross-region behavior.

### Verifying Cost Attribution

After processing documents with the updated configuration:

1. Go to **AWS Cost Explorer**
2. Group by your cost-allocation tag (e.g., `map-migrated`)
3. Bedrock invocations made through the application inference profile will now appear under the tagged allocation

> **📝 Note:** Cost allocation tags may take up to 24 hours to appear in Cost Explorer after first use. You must also [activate the tags](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/activating-tags.html) in the Billing console if they are user-defined tags.

## Disclaimer

The GenAI IDP Accelerator solution is designed to provide cost transparency and efficiency. However, actual costs will depend on your specific implementation, document characteristics, and processing needs. Always refer to the official AWS pricing pages for the most current pricing information for all services used.

## References

- [AWS Lambda Pricing](https://aws.amazon.com/lambda/pricing/)
- [Amazon S3 Pricing](https://aws.amazon.com/s3/pricing/)
- [Amazon Textract Pricing](https://aws.amazon.com/textract/pricing/)
- [Amazon Bedrock Pricing](https://aws.amazon.com/bedrock/pricing/)
- [Amazon Bedrock Data Processing Jobs Pricing](https://aws.amazon.com/bedrock/pricing/data-processing-jobs/)
- [AWS Step Functions Pricing](https://aws.amazon.com/step-functions/pricing/)
- [Amazon SageMaker Pricing](https://aws.amazon.com/sagemaker/pricing/)
- [Amazon DynamoDB Pricing](https://aws.amazon.com/dynamodb/pricing/)
- [Amazon CloudWatch Pricing](https://aws.amazon.com/cloudwatch/pricing/)
