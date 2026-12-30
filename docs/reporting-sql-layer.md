---
title: "Reporting SQL Layer"
description: "Athena rollup tables over the raw metering data for cost and volume questions across wide time ranges"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Reporting SQL Layer — rollup tables on top of `metering`

**Status:** Shipped (Phase 1).

## 1. Overview

A SQL layer on top of the raw `metering` Parquet lake that lets
consumers (idp-monitor, in-tree analytics agents, and any future
dashboard/report) answer "additive-over-wide-range" cost and volume
questions in KB-scale scans instead of GB-scale.

Six new Athena/Glue tables and one scheduled rollup Lambda; no
other infrastructure. This doc is the reference for the shape of the
tables, the partitioning contract, and the tagging model that drives
control-plane cost attribution.

Related module docs (developer tier):

- [`lib/idp_common_pkg/idp_common/reporting/README.md`](../lib/idp_common_pkg/idp_common/reporting/README.md) — the write path (`save_reporting_data.py`).
- [`docs/reporting-database.md`](reporting-database.md) — Glue database + table catalogue reference.

---

## 2. Tables

| # | Table | Grain | Populated by |
|---|---|---|---|
| 1 | `metering_hourly` | hour × config_version × service_api × unit | Scheduled hourly rollup Lambda, Athena `INSERT INTO` from raw `metering` |
| 2 | `metering_daily` | date × config_version × service_api × unit | Same rollup Lambda, `INSERT INTO` from `metering_hourly` |
| 3 | `metering_docs_hourly` | hour × config_version | Same rollup Lambda, `INSERT INTO` from raw `metering` via a MAX-per-doc subquery |
| 4 | `metering_docs_daily` | date × config_version | Same rollup Lambda, `INSERT INTO` from `metering_docs_hourly` |
| 5 | `control_plane_hourly` | hour × function_name × component × bedrock_model | Same rollup Lambda, writes Parquet directly from CloudWatch data |
| 6 | `data_plane_lambda_hourly` | hour × function_name × component | Same rollup Lambda, writes Parquet from CloudWatch `AWS/Lambda` Duration/Invocations for `idp:plane=data` Lambdas (Lambda compute cost only — Bedrock/Textract API costs are in `metering_hourly` per doc and are not repeated here; the same Lambdas' compute is *also* metered per doc, see below) |

**Column split — cost vs docs (Phase 1 change).** Cost columns
(`sum_value`, `sum_cost`) live on `metering_hourly` / `metering_daily`
because they aggregate cleanly per (service_api, unit). Document-level
metrics (`n_docs`, `sum_pages`, `n_runs`) live on the separate `metering_docs_*`
tables at the coarser (hour, config_version) grain — `number_of_pages`
is stamped identically on every metering row for a given document, so
grouping by `service_api` would fan out the page count by the number
of (service_api, unit) combinations a doc touched (e.g. a 10-page doc
touching 6 service rows would report 60 pages). The `metering_docs_*`
tables aggregate via a `MAX(number_of_pages) GROUP BY document_id`
subquery to collapse the fan-out.

**`metering` holds Lambda compute rows as well as API cost.** Besides the
Bedrock, Textract and BDA rows, the pipeline's processing Lambdas record their own
invocation on the document they processed, under the metering keys
`<context>/lambda/requests` (unit `requests`) and `<context>/lambda/duration`
(unit `gb_seconds`) — `OCR/lambda/duration`, `Extraction/lambda/requests` and
so on. A key is split at its first `/` when it is written, so in the tables
`service_api` is `lambda/requests` or `lambda/duration`, the step is the separate
`context` column of raw `metering`, and `metering_hourly` and `metering_daily` do
not carry `context` at all. Those rows are priced from the `lambda/requests` and
`lambda/duration` entries in `config_library/pricing.yaml`. The functions that
do are the ones calling `idp_common.utils.lambda_metering.calculate_lambda_metering`
(`git grep -l calculate_lambda_metering -- patterns/` lists them). Other
`idp:plane=data` Lambdas do not: in the pattern stack the BDA-branch Lambdas, the
results-processing Lambda and the pipeline-hooks dispatcher, and every data-plane
Lambda in the main stack (the queue sender and processor, the workflow and job
trackers, the batch pre-processor, the decompressor, the reporting-data saver and
the section-review completer).
So `metering`, `metering_hourly` and `metering_daily` carry *part* of the
data-plane Lambda cost per document, and `data_plane_lambda_hourly` carries all
of it, measured from CloudWatch. Do not add the two together. For an all-in
total that adds `control_plane_hourly` and `data_plane_lambda_hourly` to the
metering cost, leave the Lambda rows out of the metering side:

```sql
SELECT SUM(COALESCE(sum_cost, 0)) AS api_cost,
       COUNT_IF(sum_cost IS NULL) AS unpriced_groups
FROM metering_hourly
WHERE "date" >= date_format(current_date - interval '7' day, '%Y-%m-%d')
  AND service_api NOT LIKE 'lambda/%'
```

`sum_cost` is NULL for a group with no pricing entry, so a bare `SUM(sum_cost)`
understates the total without saying so; `unpriced_groups` says how many groups the
figure leaves out.

The same predicate applies to raw `metering` and to `metering_daily`. It does not
exclude LambdaHook OCR rows (`service_api` `lambda_hook/<function>`, whose seventh
character is `_` rather than `/`), which are the cost of an external OCR provider
rather than of the pipeline's own compute.

**Columns on `metering_hourly` / `metering_daily`** (cost per service/unit):
`hour_ts` (or `day`), `config_version`, `service_api`, `unit`,
`sum_value`, `sum_cost`.

**Columns on `metering_docs_hourly` / `metering_docs_daily`** (doc-grain
volume/pages/runs): `hour_ts` (or `day`), `config_version`,
`document_class`, `n_docs`, `sum_pages`, `n_runs`.

**`n_docs` counts documents, `n_runs` counts runs.** A run is one
`(document_id, timestamp)` pair in raw `metering` — a single pass of the
pipeline over one document. So a document processed once contributes
`n_docs = 1, n_runs = 1`, and the same document reprocessed later
contributes `n_docs = 1, n_runs = 2`. "How many documents do we hold?" is
an `n_docs` question; "how much processing did we do?" is an `n_runs` one,
and a stack with reprocessing in it answers them with different numbers.

**Naming note — `n_docs` counts differently at hour vs day grain, and
`n_runs` does not.** On `metering_docs_hourly`, `n_docs = COUNT(DISTINCT
document_id)` within the cell — accurate for that cell. On
`metering_docs_daily`, `n_docs = SUM(hourly n_docs)`, which counts a
document once per hour it appeared in — a "doc-hours" count, not a
cross-day unique count. For strict cross-day unique-doc counts, query raw
`metering` with `COUNT(DISTINCT document_id)`.

`n_runs` carries no equivalent caveat, and that is the point of having it:
a run belongs to exactly **one** `(hour, config_version, document_class)`
cell, so `SUM(n_runs)` over any set of rows — any range, any grain, either
table — is the exact run count for that set. `SUM(n_docs)` is only ever an
upper bound on distinct documents, because a document that spans cells is
counted once in each. The shape of that error is exact even though its size
is not: `SUM(n_docs)` over-counts a document by one for every extra cell it
occupies — each additional hour, configuration version or class it ran
under — while `SUM(n_runs)` reconciles with raw `metering` exactly. So the
gap is a function of how much a stack reprocesses, not of how much it
processes, and the only figure worth having is the one you measure on the
stack in front of you.

⚠️ The hourly `n_runs` is a `COUNT(DISTINCT timestamp)` taken **per
document and then summed**, never at cell level. A batch upload stamps
several documents with the same instant, so a cell-level distinct count
collapses them and loses one run for every pair of documents that share a
timestamp — which on a stack fed by batch uploads is most of them. Both
spellings compile and both return a plausible number, so the difference is
only visible by reconciling against raw `metering`.

**Where status/timing data actually lives** — NOT on `metering`.
`metering` carries only cost primitives: `document_id`, `context`,
`service_api`, `unit`, `value`, `number_of_pages`, `unit_cost`,
`estimated_cost`, `timestamp`, `initial_event_time`, `config_version`.
Document status (`SUCCESS`/`FAILED`/`ABORTED`), pipeline stage,
error text, and wall-clock duration are in the tracking DynamoDB
table, not in Athena. A future `document_lifecycle` table (Phase 2)
would move these into the SQL layer for KPI queries.

**All six tables are append-only.** A partition is written once and
never rewritten. The write-time partitioning of `metering` (see §2.3)
means metering rows never land in past partitions, so no
`INSERT OVERWRITE` / trailing-window / Iceberg complexity is needed.

**Consumer tier picker.** Consumers pick the cheapest sufficient table
by requested range **and by the metric they're asking for**. Cost
(`sum_value`/`sum_cost`) is on `metering_*`; volume (`n_docs`/`sum_pages`)
is on `metering_docs_*`:

| Requested range | Cost tier | Volume tier (docs, pages, runs) | Live tail (current partial bucket) |
|---|---|---|---|
| `< 2h` | raw `metering` (partition-pruned to hour) | raw `metering` (`COUNT(DISTINCT document_id)`, `MAX(number_of_pages)` per doc) | n/a — whole window is "current" |
| `2h – 24h` | `metering_hourly` | `metering_docs_hourly` | raw `metering` for the current hour |
| `> 24h` | `metering_daily` | `metering_docs_daily` (note: `n_docs` is a doc-hours count at day grain — see §2 for the strict-unique-doc pattern) | `metering_hourly` / `metering_docs_hourly` for the current day |

Sealed hour and day rows never change once written, so consumer
`SELECT`s against them are safe candidates for Athena result reuse.
**Result reuse is NOT enabled automatically.** Athena's per-query
`ResultReuseConfiguration.ResultReuseByAgeConfiguration.Enabled` is
off by default and the `primary` workgroup this pipeline uses has no
default reuse TTL set. Consumers who want it must set it explicitly
on each `StartQueryExecution` (e.g. `MaxAgeInMinutes=60` for a
one-hour cache). The rollup Lambda's own `INSERT`s never benefit
from reuse — Athena caches SELECT results only.

### 2.3 `metering` partitioning: write time, not queue time

`save_reporting_data.py` partitions metering rows by write time
(= document completion time, since the writer runs at workflow end):

- Every metering row lands in the current partition. No time-travel
  into past partitions.
- Rollups become trivially append-only — no re-materialization window.
- Dashboard time filters ("last 24h") match user intent — "docs
  completed in the last 24h" — since completion = write time.
- `initial_event_time` is preserved as a column on the row for
  consumers that need queue-time semantics.
- Each run of a document writes only its own usage. A reprocess or a
  finished review lands in the partition of the time it completed and
  carries the stages that run executed, never the earlier runs' usage
  again, so the earlier partitions stay correct as they are.

`metering` also gains an `hour` partition key so the current-hour tail
query in the tier picker partition-prunes to ~40 MB instead of scanning
the whole day.

**Semantic consequence for consumers of raw `metering`:** the
predicate `WHERE date = '2026-08-18'` shifts meaning from "docs
queued that day" to "docs completed that day". Consumers who need
queue-time semantics filter on the `initial_event_time` column
explicitly.

**Upgrade cutover — partition semantics differ before and after.**
The migration custom resource that relocates historical
`date=X/*.parquet` files into `date=X/hour=HH/` subdirs infers the
hour from each file's own `timestamp` column. Before Phase 1, that
`timestamp` was queue-derived; after Phase 1, new writes are
completion-derived. So on any given stack:

- **New writes (post-upgrade)** — `date`/`hour` partition = completion time.
- **Historical rows (pre-upgrade, migrated in place)** — `date`/`hour`
  partition = queue time (whatever the `timestamp` column said at the
  time). Dates aren't relocated by the migration — only hours are added.

A query spanning the cutover mixes both semantics silently. At the
`hour` grain this affects any document whose processing crossed an
hour boundary, not just midnight — a document queued at 15:58 and
completing at 16:04 lands in the queue-derived `hour=15` bucket
before the cutover and the completion-derived `hour=16` bucket after
it. At the `date` grain the mismatch reduces to docs that crossed
midnight during processing. If you need the cutover boundary
programmatically, look at the earliest `hour_ts` in
`metering_hourly` — that's the point new-semantic rows start
appearing.

**Upgrade ordering — why the writer updates first.** The migration takes a
one-shot snapshot of the old-layout key list. Anything written at
`metering/date=X/*.parquet` *after* that listing but *before* the writer starts
emitting the new layout is unreachable by the new `date=X/hour=HH/` projection
— not an error, just silently absent from `metering` and every rollup built on
it. `SaveReportingDataFunctionV2` is the sole writer of `metering/` parquet, so
`MeteringHourMigrationCustomResourceG2` declares
`DependsOn: SaveReportingDataFunctionV2` and the full ordering is:

```
SaveReportingDataFunctionV2  →  migration custom resource  →  MeteringTable
       (new layout live)            (relocates history)       (new projection)
```

**Residual window, and what to do about it.** Lambda finishes in-flight
invocations on the *previous* code version, so a container that started just
before the writer updated can still emit one old-layout file after the
migration listed. That shrinks the exposure from the whole stack update (tens
of minutes) to roughly one invocation duration — but it is not zero. If your
deployment ingests continuously and you care about complete cost history:

1. Quiesce ingestion for the update (stop uploading to the input bucket), **or**
2. after `UPDATE_COMPLETE`, re-run the standalone migration, which is
   idempotent and picks up exactly these stragglers:

```bash
python scripts/migrate_metering_hour_partition.py --bucket <reporting-bucket> --dry-run
python scripts/migrate_metering_hour_partition.py --bucket <reporting-bucket>
```

Both the custom resource and the script delete each relocated original with every
version and delete marker it has, because the reporting bucket is versioned and a
delete without a version id would leave the moved rows recoverable under the old
name. A migration in an earlier release deleted each original without a version id,
so the moved rows of a stack that migrated before stay recoverable under the old name
behind a delete marker. On upgrade the custom resource runs again
(`MigrationVersion` changed) and deletes every version of each old-layout key whose
latest entry is a delete marker; the script does the same after a clean run, and
`--dry-run` only counts them. The custom resource's sweep runs within the time its
invocation has left and stops early rather than leave CloudFormation unanswered. If
it stops early, or cannot list or delete, the stack update still succeeds, and the
only record is a warning or error in the `MeteringHourMigrationFunction` log group (CloudFormation names it `<stack name>-MeteringHourMigrationFunctionLogGroup-<suffix>`), where the sweep logs how many files it
cleared. Check that log group after the upgrade, and run the script to delete the
rest, because updating the stack again does not re-run the custom resource while
`MigrationVersion` is unchanged. Otherwise the versions expire with the bucket's
noncurrent-version retention (`DataRetentionInDays`) on a bucket the stack created;
on a bucket supplied through `ReportingBucketName` they expire only if that bucket's
own lifecycle rules expire noncurrent versions, so run the script there. The identity that runs the script needs
`s3:ListBucketVersions` (with the prefixes `metering/` and `metering/date=*`) and
`s3:DeleteObjectVersion` on `metering/date=*`, besides `s3:ListBucket`,
`s3:GetObject`, `s3:PutObject` and `s3:DeleteObject`.

To check whether any straggler exists at all, list for old-layout keys — a
metering parquet whose path has no `hour=` segment:

```bash
aws s3 ls s3://<reporting-bucket>/metering/ --recursive \
  | grep '\.parquet$' | grep -v '/hour='
```

---

## Rollup Lambda

`DataMartRollupFunction` (`src/lambda/data_mart_rollup/index.py`).
Two EventBridge schedules dispatch based on the `mode` field:

- `{"mode": "hourly"}` — every hour at :05 UTC. Writes
  `metering_hourly`, `metering_docs_hourly`, and `control_plane_hourly`
  for the previous sealed hour.
- `{"mode": "daily"}` — every day at 00:15 UTC. Writes `metering_daily`
  and `metering_docs_daily` for the previous sealed day, reading from
  the corresponding hourly tables.

**Idempotency:** the handler checks whether the target partition
already has data before writing (Athena `LIMIT 1` for the metering
tables; S3 HEAD for `control_plane_hourly`). Duplicate EventBridge
fires are safe — the second run skips.

**Ad-hoc invocations** default to `hourly` mode (the more common case).

---

## 10. Cost observability — data plane vs control plane

The dashboard surfaces two independent cost KPIs so operators can
distinguish "what did processing documents cost me" from "what is the
IDP infrastructure itself costing me while idle or serving my UI".

### 10.1 Data plane cost

**Definition:** any AWS spend attributable to processing a specific
document. Lambda invocations of the per-doc pipeline (OCR /
Classification / Extraction / Assessment / Summarization / Evaluation /
BDA path / Rule Validation / ingest + tracking / pipeline hooks).
Bedrock tokens on the extraction path. Textract calls.

**Source:** raw `metering` per-doc rows, rolled up into
`metering_hourly` and `metering_daily`.

### 10.2 Control plane cost

**Definition:** every other IDP AWS spend that runs regardless of
whether documents are processing — dashboard resolvers, scheduled
AI-summary agents, natural-language agents, test-set polling,
test-run aggregation, config resolvers, capacity planners, discovery,
fine-tuning, agent chat, the rollup Lambda itself.

**Classifier:** *what triggered the invocation*, not what it queried.
Doc-arrived → data plane. User-triggered / scheduled / admin →
control plane.

**Storage:** `control_plane_hourly` table:

```sql
CREATE EXTERNAL TABLE control_plane_hourly (
  hour_ts             timestamp,
  function_name       string,
  component           string,     -- 'monitor-dashboard', 'monitor-agent',
                                  -- 'test-runner', 'test-results',
                                  -- 'analytics-agent', 'rollup-lambda', etc.
  bedrock_model       string,     -- nullable; only for Bedrock invocations
  invocations         bigint,    -- per (function, hour); see scopes below
  duration_ms_sum     bigint,    -- per (function, hour)
  athena_bytes_sum    bigint,    -- per (function, component); bytes SCANNED
  bedrock_tokens_in   bigint,
  bedrock_tokens_out  bigint,
  est_lambda_cost     double,    -- per (function, hour)
  est_athena_cost     double,    -- per (function, component); includes the floor
  est_bedrock_cost    double,
  athena_queries      bigint     -- per (function, component); the floor's divisor
)
PARTITIONED BY (date string, hour string)
```

⚠️ **Three column scopes share one row shape.** A row is one
`(function, component, bedrock_model)`, but not every column varies at
that grain:

| Columns | Scope | Carried on |
|---|---|---|
| `invocations`, `duration_ms_sum`, `est_lambda_cost` | per (function, hour) | ONE row — the function's own component |
| `athena_bytes_sum`, `athena_queries`, `est_athena_cost` | per (function, component) | one row per component |
| `bedrock_tokens_in/out`, `est_bedrock_cost` | per (function, component, model) | every row |

No column double-counts, so `SUM()` never over-reports. Reading a
*single* row's `invocations` is still wrong: a zero means "counted on a
sibling row", not "idle".

`est_bedrock_cost` is `NULL` when the row used Bedrock tokens the pricing
cannot price: the model has no pricing entry, or its entry has no usable
input or output token price (the unit is not listed, or its price is not
valid). That is the same unpriced-versus-free distinction the `metering`
table draws, and the rollup logs an ERROR naming the entry. `SUM()` skips the
`NULL`, so a total is the priced part only (and `NULL` when no row in it
is priced, which `COALESCE(SUM(...), 0)` turns back into 0); find the gap with
`WHERE est_bedrock_cost IS NULL AND bedrock_tokens_in + bedrock_tokens_out > 0`.
Hours written before this behaviour shipped store `0.0` for such a row, and
partitions are not rewritten.

⚠️ **One grouping under-reports, and it is the obvious one to reach for.**
Because `Duration` and `Invocations` are AWS/Lambda metrics with no
custom dimensions (§10.5), a function's whole compute cost sits on its
own component's row. So `GROUP BY component` over `est_lambda_cost` or
`invocations` gives the host component the full amount and every
co-hosted component **zero** — not a small error but the entire figure,
misplaced. Group those two by `function_name`; `component` is a safe
grouping key only for the Athena and Bedrock columns.

⚠️ **`est_athena_cost` is not `athena_bytes_sum` × $5/TB.** Athena bills a
**10 MB minimum per query**, so the cost is
`max(athena_bytes_sum, 10 MiB × athena_queries)` priced at $5/TB.
Pricing on bytes alone understates by the ratio of the floor to the real
scan, and that ratio is largest exactly where this solution operates:
many small queries. Measured on a live stack over 24 h — 264 queries
scanning 4.79 MiB — bytes-only pricing gave $0.0000251 against a true
$0.0138, **551× under**, and over 1000× for the analytics agent alone.
That is why `athena_queries` is in the table: without the divisor the
figure cannot be checked from the row, and a near-zero Athena cost on the
dashboard is indistinguishable from a bug. `athena_bytes_sum` stays the
bytes actually scanned, because it is a usage fact.

⚠️ **Hours written before this shipped are priced on bytes alone.**
Rollup partitions are immutable and nothing backfills them, so those rows
keep the older, far lower `est_athena_cost`, and their `athena_queries`
reads `NULL` (Athena resolves Parquet columns by name, and the older
files have no such column). A query spanning the deploy silently mixes
the two bases, and because the older half is the cheaper-looking one, a
cost-over-time chart shows what looks like a runaway query appearing on
deploy day. The same boundary is also the Bedrock-attribution cut-over:
in older rows a shared Lambda's whole Bedrock spend sits under the host's
own component, so a `GROUP BY component` over token or Bedrock-cost
columns mixes two attribution schemes across it as well. Filter with
`WHERE athena_queries IS NOT NULL` for either kind of query, or chart the
two periods as separate series:

```sql
-- Athena cost per day, floor-priced rows only.
SELECT "date", SUM("est_athena_cost") AS athena_cost
FROM control_plane_hourly
WHERE "athena_queries" IS NOT NULL
GROUP BY "date"
ORDER BY "date"
```

Three deliberate imprecisions in that direction, all pricing at one
floor where AWS charges nothing: a query scanning 0 bytes (DDL), a
fully-pruned partition, and — the largest — a **failed or cancelled**
execution, because the emitter publishes the metric before it inspects
the terminal state, so a failed query still counts toward the query
count. Under bytes-only pricing a failure cost nothing, since it scans
almost nothing; against the floor it adds a full 10 MiB. At this
solution's query rate all three together are cents a day, and they err
high — the right direction for a number whose credibility problem was
understatement. A stack retrying a malformed agent-generated query is
where this is worth remembering.

Cardinality: ~20 control-plane Lambdas × few components × few models
= ~50-100 rows/hour, ~40K rows/month. No `control_plane_daily` — the
hourly table is small enough that a daily rollup on top would be
pure overhead.

**Population — same rollup Lambda that writes the metering rollups.**
Every hour, for the sealed hour N-1:

1. Discover control-plane Lambda ARNs via a three-stage walk:
   first `cloudformation:ListStackResources` on the root stack and
   its nested-stack children (`_enumerate_stack_tree` — needed
   because nested-stack Lambdas carry the nested stack's
   `aws:cloudformation:stack-name` tag, not the root's, and a
   pure-tag query on the root name would miss most of the fleet);
   then `resourcegroupstaggingapi:GetResources` on the
   `aws:cloudformation:stack-name` key and on the `idp:stack-name` key
   (which an extension installed by its Terraform module carries),
   keeping values that start with `<root>-feature-`, to add the feature stacks
   (`_feature_stack_names` — an installed feature is its own *root*
   stack, so the walk above cannot reach it); then
   `GetResources` again, filtered on all the discovered stack names
   (`_get_resources_by_tag`, which batches the names because the
   filter caps at 25 values). Every Lambda in that set that does
   *not* carry `idp:plane=data` (see §10.3) is treated as
   control-plane.
2. For each ARN, call CloudWatch `GetMetricData`:
   - `AWS/Lambda/Duration` and `Invocations` (native, all Lambdas)
   - `IDPControlPlane/AthenaBytesScanned` (custom, emitted by
     control-plane Lambdas that hit Athena)
   - `IDPControlPlane/BedrockInputTokens` / `BedrockOutputTokens`
     (custom, dimensioned by Model)
3. Multiply by pricing constants → `est_*_cost` columns.
4. Write one Parquet row per (function, component, model) for the
   sealed hour under
   `s3://reporting/control_plane_hourly/date=…/hour=…/`. Append-only.

**Component labels** — values of the `component` column:

| Category | What runs here | Typical trigger |
|---|---|---|
| `monitor-dashboard` | Dashboard resolver (compute only — see below) | Page open in IDP Monitor UI |
| `monitor-agent` | Monitor's AI agents: the scheduled agents, and the AI Summary path inside the dashboard resolver, which emits this label for its Bedrock spend (see §10.5) | EventBridge cron, or opening a dashboard with an AI Summary |
| `analytics-agent` | Natural-language → SQL agent, agent-chat processor | User question / chat |
| `chat-orchestrator` | Chat companion's top-level orchestrator agent (routes user prompts to specialised sub-agents) | User chat |
| `error-analyzer` | Chat companion's error-analysis agent | User question about a failed doc |
| `code-intelligence` | Chat companion's code-intelligence agent (DeepWiki MCP) | User question about the codebase |
| `quick-start` | Chat companion's quick-start / bootstrap agent | User setup flow |
| `external-mcp` | Chat companion's user-registered external MCP agent | User invokes an installed MCP server |
| `doc-chat` | Chat-with-document + streaming chat | User chat about a specific doc |
| `test-set-mgmt` | Test set CRUD + S3 polling | Test Studio UI + on-open scan |
| `test-runner` | Kick off test runs + copy files | User clicks "Run test" |
| `test-results` | Aggregate test runs + serve dashboard reads, including the Athena scans those reads issue | Scheduled end-of-run sweep + results page open |
| `config-mgmt` | Config CRUD, apply-preset custom resource | Config UI + feature installs |
| `capacity-planner` | Capacity calculation tool | User action |
| `policy-discovery` | Policy Discovery API + async processor | Admin action |
| `finetuning` | Fine-tuning job management | Admin action |
| `user-mgmt` | Cognito user CRUD + directory sync | Admin action |
| `api-dispatch` | Main REST API dispatcher + document status lookup | Every UI page load |
| `agent-core` | AgentCore MCP handler + gateway manager | Agent runtime invocation |
| `blueprint-optimization` | LLM-driven blueprint (schema) optimizer | Admin action |
| `circuit-breaker` | Bedrock throttle backpressure manager | Throttle event |
| `version-check` | Version-check resolver | Every UI page load |
| `multi-doc-discovery` | Multi-doc discovery orchestration | Admin batch tool |
| `rollup-lambda` | The rollup Lambda itself | EventBridge cron |
| `feature:<id>` | Each Lambda of a Feature Platform extension that carries the `idp:feature-id` tag its template applies | Whatever that extension does |
| `other-control` | Fallback for Lambdas that don't match a category | — |

**Data-plane component labels** — round-24 UI polish. Data-plane rows
in `data_plane_lambda_hourly` are labeled with the pipeline stage
they belong to (the mapping matches on the stage name embedded in
the CFN-generated Lambda ID):

| Category | Stage / Lambda |
|---|---|
| `ocr` | Textract OCR stage |
| `classification` | Document classifier |
| `extraction` | Field extraction (traditional or agentic) |
| `assessment` | Extraction confidence assessment |
| `summarization` | Document summarizer |
| `evaluation` | Per-doc evaluation against baseline |
| `rule-validation` | Rule-based validation + policy classification |
| `process-results` | Post-processing / results aggregation |
| `routing` | Review routing decision after policy rule validation |
| `apply-review-changes` | Applies a completed review to the section results |
| `shard-runtime` | Shard runtime (agentic extraction fan-out) |
| `save-reporting` | `SaveReportingDataFunctionV2` |
| `workflow-tracker` | Step-Functions workflow state tracker |
| `queue-processor` | Doc-arrival queue processor |
| `queue-sender` | S3-event → SQS forwarder |
| `pipeline-hooks` | Pipeline-hooks dispatcher |
| `bda` | Bedrock Data Automation invocation, completion, project-setup |
| `batch-ingest` | Jobs API batch ingest (zip extract → input bucket) |
| `job-tracker` | Per-doc status-change events on the Jobs API path |
| `post-processing` | Dispatcher for the user-supplied custom post-processor |
| `hitl-review` | HITL section-review completion callback |

`_component_for_lambda()` resolves the label, and both rollups call it.
A resource that declares `idp:feature-id` is attributed to
`feature:<id>`; otherwise the label comes from a substring match on the
function name in `_component_for_function()`, and anything unmatched
lands under `other-control`. The declared tag outranks the name match
because the name is the feature's to choose — see §10.3.

⚠️ **That resolution gives the Lambda's *own* component, and for Athena
and Bedrock the own component is only the fallback.** Those two read the
`Component` dimension baked into the metric at emit time, using the own
component only for a signature that carries none. So a tagged extension
Lambda that emits its own label has its **compute** attributed by the tag
and its **Athena and Bedrock** attributed by the emitted label, and the
two can differ. Live example: the Monitor extension's dashboard
resolver is tagged `idp:feature-id=idp-monitor`, so its compute lands on
`feature:idp-monitor`, while the AI-summary path running inside that same
function emits `Component=monitor-agent` and its **Bedrock** spend reports
there.

⚠️ **Athena spend reaches only the components that emit it, and that set
is not closed.** `AthenaBytesScanned` is published by three call sites
today — the analytics agent's query tool (`analytics-agent`), the rollup's
own INSERTs (`rollup-lambda`), and the test-results resolver's scans
(`test-results`) — and any component added later that calls
`emit_control_plane_cost_metric` with `athena_bytes` joins them. Every
other component's `athena_bytes_sum`, `athena_queries` and
`est_athena_cost` are zero by construction, including `monitor-dashboard`,
whose reads go through the feature's own API and emit no metric.

So do **not** write a fixed `component IN (...)` list: it is correct only
until the next emitter is added, and it fails silently by dropping that
component's spend. Discover the set from the data, and read a zero as
"this component does not report Athena" rather than "it ran no queries":

```sql
-- Which components actually report Athena spend, and how much.
SELECT "component",
       SUM("athena_queries")   AS queries,
       SUM("est_athena_cost")  AS athena_cost
FROM control_plane_hourly
WHERE "date" >= date_format(current_date - interval '7' day, '%Y-%m-%d')
  AND "athena_queries" > 0
GROUP BY "component"
ORDER BY athena_cost DESC
```

This is deliberate — the emitted label records *which part* of the
feature spent the money, which a resource tag cannot — but it means
`WHERE component LIKE 'feature:%'` does **not** capture an extension's
full spend. Group an extension's emitted labels together with its
`feature:` label when totalling it, which is what the Monitor's own cost
grouping does.

⚠️ The `feature:` prefix is load-bearing. A feature id may be any
string, including a label in the table above, so an unprefixed value
would merge a feature into that component's row.

⚠️ The data-plane labels above are the pipeline stages, and a
feature-supplied Lambda carrying **both** `idp:plane=data` and
`idp:feature-id` would be labelled `feature:<id>` there too — so
"`other-control` on a data-plane row is always a bug" holds, but
`feature:<id>` on one is not a pipeline stage and is not covered by
that table. No bundled extension contributes a data-plane Lambda
today.

For a **data-plane** row, `other-control` is always a bug — the Lambda carries
`idp:plane=data`, so a label saying "control" contradicts the table it sits in.
`scripts/tests/test_data_plane_component_labels.py` pins the mapping against
`DATA_PLANE_ALLOWLIST` (see the Component column in §10.4) so a new pipeline
stage cannot be added without a label, and a rule reordering cannot silently
move a stage between buckets. Rule **order** matters — first match wins, so a
broader pattern placed above a narrower one steals the label; the BDA and
`rule-validation` rules sit above the pipeline stages for exactly that reason
(`BDAProcessResultsFunction` contains `processresultsfunction`, and
`RuleValidationPolicyClassificationFunction` contains
`classificationfunction`).

### 10.3 Tagging convention + controls

**Rule (allowlist model):** only per-doc-arrival Lambdas carry
`idp:plane=data`. Everything else is *implicitly* control plane.

This inverts the naive "tag everything" approach so the maintenance
surface is tiny — data plane is a stable set; adding a new
control-plane feature (autotune, hooks, agents, etc.) requires zero
tagging work.

**Enforcement — `scripts/check_data_plane_tags.py`, wired into `make
lint` / `fastlint` / `lint-cicd`:** the linter checks that every
Lambda in the `DATA_PLANE_ALLOWLIST` list exists in its template AND
carries `Properties.Tags: idp:plane: data`. A rename, removal, or
missing tag fails the build. This turns a silent misattribution (the
Lambda's cost quietly falls into `other-control`) into a loud CI
failure.

**When adding a new pipeline stage:** add the Lambda's logical ID to
`DATA_PLANE_ALLOWLIST` in `scripts/check_data_plane_tags.py` **and**
add `Tags: idp:plane: data` in the CFN block. If the Lambda is
control plane (user/schedule/admin-triggered, not per-doc-arrival),
don't touch either.

**Stack scoping** uses the CloudFormation-native
`aws:cloudformation:stack-name` tag (present on every stack-created
resource — no custom tagging work required) on a CloudFormation
deployment. On a Terraform deployment the deployment's own functions
carry `idp:stack-name` instead, with the same values, and an extension
installed by its Terraform module carries `idp:stack-name` too, so
stack scoping and feature discovery also use that key there (see
[Differences from CloudFormation](terraform.md#differences-from-cloudformation-and-current-limitations)).

**Component attribution for a Feature Platform extension** uses the
`idp:feature-id` tag the feature's own template applies, read from the
same `GetResources` response that discovers the Lambda. A tagged
resource is attributed to `feature:<id>`; an untagged one falls through
to `_COMPONENT_RULES` and then to `other-control`, so attribution
degrades rather than failing.

⚠️ The tag is applied per resource and the bundled extensions apply it
sparsely — to the Lambdas the host must reach by tag, such as a pipeline
hook or a bootstrap processor, since that is what its IAM condition
needs. None sets it in `Globals.Function`, and the two templates a new
extension starts from set it on no Lambda. So installing a bundled
extension prices all of its compute, but reports only its tagged
Lambdas under `feature:<id>`. Attributing a whole extension is a
one-line `Globals.Function` tag in that extension's template. This is the same declared-tag model as
`idp:plane=data` and for the same reason: `_COMPONENT_RULES` matches
the function *name*, which a feature chooses, so a feature that names
its Lambdas its own way is silently misattributed — the IDP Monitor's
`<stack>-idp-monitor-dashboard-resolver` matches no rule even though
its logical id would have. What this attributes is **Lambda compute**,
which dominates control-plane cost for most of the fleet but not for
the agent Lambdas, where Bedrock tokens do; compute
can only be attributed at the resource, because `Duration` and
`Invocations` are AWS-native metrics with no custom dimensions. The
emitted `Component` remains the finer signal for Athena and Bedrock,
and §10.5 is where that split and its one hard limit are written out.
Measure the ratio on your own stack rather than taking one from here:
any figure computed before Athena's per-query floor was applied
(§10.2) understated Athena by orders of magnitude.

**Untagged Lambda default at runtime:** treated as control plane —
the safe default, since we track control plane cost. If a data-plane
Lambda slips through without a tag, its cost is *misattributed* to
`other-control`, not lost — and the linter catches this in CI first.

### 10.4 Data-plane Lambda allowlist

Applied classifier: *what triggered the invocation*. If cost scales
with production doc arrival, it's data plane.

**Data-plane Lambdas** (all in `DATA_PLANE_ALLOWLIST`). The **Component**
column is the `component` value its `data_plane_lambda_hourly` rows carry.
`scripts/tests/test_data_plane_component_labels.py` enforces the allowlist ↔
label mapping against `_component_for_function`, but it does so via its own
`EXPECTED_COMPONENT` map — **nothing parses this table**, so keep the rules, that
map, and this column in step by hand when adding a stage.

⚠️ **Rule literals must stay at or under 24 characters.** Lambda function names
cap at 64 chars and CloudFormation truncates the *logical-ID* segment to fit, so
`_component_for_function` receives a prefix of the logical ID on any stack whose
name is long enough. A longer literal matches the full logical ID — and so
passes a naive test — while matching nothing a real deployment emits.

| Lambda | Template | Component | Trigger |
|---|---|---|---|
| `OCRFunction` | `patterns/unified/template.yaml` | `ocr` | Doc arrival (Step Functions) |
| `ClassificationFunction` | `patterns/unified/template.yaml` | `classification` | Doc arrival |
| `ExtractionFunction` | `patterns/unified/template.yaml` | `extraction` | Doc arrival |
| `AssessmentFunction` | `patterns/unified/template.yaml` | `assessment` | Doc arrival |
| `SummarizationFunction` | `patterns/unified/template.yaml` | `summarization` | Doc arrival |
| `EvaluationFunction` | `patterns/unified/template.yaml` | `evaluation` | Doc arrival |
| `ProcessResultsFunction` | `patterns/unified/template.yaml` | `process-results` | Per-doc pipeline result stitching |
| `RoutingFunction` | `patterns/unified/template.yaml` | `routing` | Per-doc review routing decision |
| `ApplyReviewChangesFunction` | `patterns/unified/template.yaml` | `apply-review-changes` | Per-doc, the first step of the run that follows a completed review |
| `PipelineHooksDispatcherFunction` | `patterns/unified/template.yaml` | `pipeline-hooks` | Sync-invoked per doc (PII, etc.) |
| `ShardRuntimeFunction` | `patterns/unified/template.yaml` | `shard-runtime` | Per-doc/per-shard Bedrock batch runtime |
| `InvokeBDAFunction` | `patterns/unified/template.yaml` | `bda` | Per-doc BDA invocation (Blueprint mode) |
| `BDAProcessResultsFunction` | `patterns/unified/template.yaml` | `bda` | Per-doc BDA result parsing |
| `BDACompletionFunction` | `patterns/unified/template.yaml` | `bda` | Per-doc BDA completion |
| `RuleValidationFunction` | `patterns/unified/template.yaml` | `rule-validation` | Per-doc rule validation |
| `RuleValidationOrchestrationFunction` | `patterns/unified/template.yaml` | `rule-validation` | Per-doc orchestration |
| `RuleValidationPolicyClassificationFunction` | `patterns/unified/template.yaml` | `rule-validation` | Per-doc policy classification |
| `WorkflowTracker` | `template.yaml` | `workflow-tracker` | SF state change per doc |
| `QueueSender` | `template.yaml` | `queue-sender` | S3 upload event per doc |
| `QueueProcessor` | `template.yaml` | `queue-processor` | SQS batch trigger from doc queue |
| `BatchPreProcessorFunction` | `template.yaml` | `batch-ingest` | Jobs API batch ingest |
| `JobTracker` | `template.yaml` | `job-tracker` | SQS per-doc status-change events |
| `SaveReportingDataFunctionV2` | `template.yaml` | `save-reporting` | Async per doc (Evaluation / RuleValidation) |
| `PostProcessingDecompressor` | `template.yaml` | `post-processing` | SQS per-doc custom post-processor dispatcher |
| `CompleteSectionReviewFunction` | `template.yaml` | `hitl-review` | HITL callback — resumes paused Step Function once per doc that needs review |

**Explicitly NOT data plane (in the same templates):**
`TestExecutionAggregationFunction` (post-run orchestration),
`TestRunSweeperFunction` (scheduled reconciliation of finished test runs
— it reads a run's documents, so its cost scales with test volume, but
its trigger is a schedule rather than a document arrival; `test-results`
component),
`MLflowLoggerFunction` (per-run write-up),
`BDAOCRProjectFunction` / `TextractInsightsOCRProjectFunction` (one-shot CFN custom
resources), `TestFileCopierFunction` (test-run seeding — scales with
test volume, not prod docs — `test-runner` component),
`CircuitBreakerManagerFunction` (alarm/health-check),
`BackfillWorkerFunction` (admin one-shot),
`FinetuningProcessDocumentFunction` (training-set processing),
`DataMartRollupFunction` (this rollup itself), and all API resolvers /
chat / auth / admin functions.

**Test-run cost split:** kickoff, file-copy, aggregation, and MLflow
write-up are control plane (`test-runner` + `test-results`
components). The actual document processing that runs against test
docs — OCR, Extraction, etc. — goes through the same data-plane
Lambdas as production docs and appears under Data Plane Cost.

### 10.5 Custom-metric emission — what each component measures

The rollup Lambda queries CloudWatch for three metric types per
control-plane Lambda:

| Metric | Emitted by | How |
|---|---|---|
| `AWS/Lambda/Duration` + `Invocations` | Native (all Lambdas) | Zero code — CloudWatch emits automatically. |
| `IDPControlPlane/AthenaBytesScanned` (dims: `Component`, `FunctionName`) | Any control-plane Lambda that runs an Athena query | Emit at end of `athena.get_query_execution`, one `PutMetricData` call with `bytes_scanned` value. |
| `IDPControlPlane/BedrockInputTokens` / `BedrockOutputTokens` (dims: `Component`, `FunctionName`, `Model`) | Any control-plane Lambda that calls Bedrock | Emit at end of every `converse` / `invoke_model` response with the token counts from the response envelope. |

`FunctionName` is load-bearing — the rollup Lambda **discovers** metrics
with a `ListMetrics` filter on `FunctionName` alone (not `Component`), so
a Lambda whose emitter-side hardcoded component label differs from the
rollup-side derived label (e.g. a Lambda that vendors the analytics
agent — emitted as `analytics-agent` but mapped to a different
component by `_COMPONENT_RULES`) still has its metrics found. Discovery
returns each metric's full dim set, which is then read back verbatim,
because CloudWatch matches on the *complete* dimension set and a subset
query returns zero datapoints silently.

**`Component` decides which row the Athena and Bedrock usage lands on.**
It is not merely informational: one Lambda can host more than one
component, and then the emitted label is the only thing that can tell
them apart. The live case is the agent-chat processor. The orchestrator
builds each specialised agent as a *tool* in its own process, so one
invocation can emit six components — `chat-orchestrator` plus
`analytics-agent`, `code-intelligence`, `error-analyzer`,
`external-mcp` and `quick-start` — and `_component_for_function` maps
that function's name to `analytics-agent` for all of them. Reading the
metrics back under that single per-function label filed every
sub-agent's Bedrock spend under `analytics-agent`, which is the
dominant cost on that function.

⚠️ **Lambda compute does not split, and this is a hard limit rather than
a gap to close.** `Duration` and `Invocations` are AWS/Lambda metrics
with no custom dimensions, and a function cannot report its own billed
duration, so there is no measurement that attributes a shared
function's compute between the components inside it. The rollup stamps
it on the row for the Lambda's **own** component
(`_component_for_lambda`) and zeroes it elsewhere. Two alternatives were
rejected: stamping whichever component sorts first hands the agent
Lambda's whole compute to `analytics-agent` while looking like a
measurement, and splitting pro-rata means inventing a weighting. So the
residual is: for a multi-component Lambda, `est_lambda_cost` grouped by
`component` attributes all of it to the resource's own component. Group
by `function_name` for compute, and by `component` for Athena and
Bedrock. Compute is the dominant term for most control-plane Lambdas but
not for the agent function, where Bedrock tokens are — which is why the
split is worth having even with compute unsplittable.

**`SampleCount` on `AthenaBytesScanned` is the query count.** The emitter
publishes it exactly once per query, so the rollup reads both `Sum` and
`SampleCount` off every discovered signature. That count is what Athena's
10 MB-per-query billing minimum is applied against (see §10.2); nothing
extra is emitted for it.

Both custom metrics are one-line calls to a shared helper —
`idp_common.metrics.emit_control_plane_cost_metric(...)` — that
callers get for free via `idp_common`. Fire-and-forget; logs a
warning (never raises) on CloudWatch failure so the calling Lambda's
business logic keeps working. `FunctionName` is auto-populated from
`AWS_LAMBDA_FUNCTION_NAME` — callers pass only `component` (and
`bedrock_model` for Bedrock metrics).

**Phase 1 emitter coverage** (`AthenaBytesScanned` only). Three
in-repo call sites: the analytics agent's Athena tool
(`lib/idp_common_pkg/idp_common/agents/analytics/tools/athena_tool.py`),
the test-results resolver
(`nested/api-resolvers/src/lambda/test_results_resolver/index.py`),
and the rollup Lambda's own self-cost accounting
(`src/lambda/data_mart_rollup/index.py`).

**Phase 2 emitter coverage** (`BedrockInputTokens` /
`BedrockOutputTokens`). Wired via a reusable Strands
`ControlPlaneCostHook`
(`lib/idp_common_pkg/idp_common/agents/common/cost_metrics.py`) that
registers on `AfterInvocationEvent`, reads the agent's cumulative
`event_loop_metrics.accumulated_usage`, and emits the per-invocation
delta with the concrete `bedrock_model` used at inference time.
Registered on all six in-tree Strands agents through the
`with_cost_hook(hooks, component, model_id)` one-liner in the same
module — the analytics chat agent (`analytics-agent`), chat
orchestrator (`chat-orchestrator`), error analyzer (`error-analyzer`),
code-intelligence agent (`code-intelligence`), quick-start agent
(`quick-start`), and external MCP agent (`external-mcp`). The
marketplace idp-monitor's `monitor-agent` picks up the same hook via
its own repo. The hook is asymmetric-regression-safe (one counter
dropping doesn't re-emit the other from scratch), thread-safe (the
usage read and the state update are guarded by one internal lock, so
overlapping invocations sharing one hook neither tear the delta nor
mistake a stale read for a counter reset; Strands' default
concurrent-invocation mode already refuses overlapping calls on one
agent), and zero-side-skipping
(a 0-valued CloudWatch datum is never emitted). **Latent gap**: the
hook doesn't yet read `cacheReadInputTokens` / `cacheWriteInputTokens`
— no in-repo agent has prompt caching enabled today, so the counters
stay accurate until the first one does; wiring cache tokens is a
tracked follow-up.

---

## Consumer contract

Consumers of these tables (idp-monitor, in-tree analytics agents,
future dashboards):

- **Read-only.** The rollup Lambda is the sole writer. Never `INSERT`
  from a consumer.
- **Pick the tier** by requested range (see §2). Live tail from raw
  `metering` for the current hour/day is expected.
- **Sum rows per document across runs.** Every metering row is the
  usage of one run; a document reprocessed later contributes a new set
  of rows with that run's own usage. The sum over a document's rows is
  its total; there is no cumulative row to subtract. Rows written for
  documents reprocessed before this rule was introduced are not
  rewritten and may repeat an earlier run's usage.
- **Assume append-only.** A partition, once written, never changes.
  Athena result reuse is safe for sealed partitions — enable it
  explicitly on each `StartQueryExecution` via
  `ResultReuseConfiguration.ResultReuseByAgeConfiguration` (it's off
  by default on the `primary` workgroup this pipeline uses).
- **Freshness:** hourly rollup for hour N lands at N+1:05 UTC. Daily
  rollup for day D lands at D+1 00:15 UTC. Consumers can display "as
  of HH:05" for hourly and "as of 00:15" for daily.
- **Schema drift:** columns may be added; existing columns never
  removed or retyped without a version bump on the table name.

---

## Phase 2 — upcoming features planned for future work

> **Status: proposed / planned, not committed.** This section lists
> features and integrations that are **candidates for future PRs**, not
> guarantees. Scope, timing, and priority will be decided per-item as
> work is picked up. Nothing here is in flight today.

Phase 1 (this doc's subject) delivered **infrastructure and correctness**:
the five rollup tables, the scheduled Lambda that populates them, the
migration custom resource, the tagging model, write-time partitioning
on raw metering. Phase 2 is the follow-on that delivers **integration**
(consumers reading the tables) and **the data types Phase 1 deliberately
deferred**.

Tracked as four parallel workstreams. Ordering within a track is
dependency-sensitive; tracks are independent.

### Track A — new tables (data Phase 1 had nowhere to put)

- **`document_lifecycle`** — one row per document with `status`
  (`SUCCESS` / `FAILED` / `ABORTED` / `REDACTED_SUPERSEDED`), pipeline
  `stage`, `error_message`, `queued_at`, `completed_at`, `duration_ms`,
  `config_version`. Written by `WorkflowTracker` on every state
  transition (currently DynamoDB-only). Enables true success/failure
  rates, latency percentiles, and stage-level failure attribution —
  today's `get_volume_metrics` hardcodes `failed: 0, success_rate: 1.0`
  because status data doesn't exist in Athena.
- **`document_confidence`** — aggregate confidence-alert queries. Today
  the confidence data is visible only in the per-doc UI; Phase 2 makes
  "docs with confidence drops in the last week" a single query.
- **`latency_hourly`** — pre-bucketed p50/p90/p99 histograms per
  `(hour, service_api)`. Current dashboard latency comes from X-Ray +
  a 500-doc tracking-DDB sample; Phase 2 lifts that to a single-row
  scan at any range.
- ✅ **`document_class` in the metering grain** — **SHIPPED**. Extends
  `metering_hourly` / `metering_daily` / `metering_docs_hourly` /
  `metering_docs_daily` grain from
  `(hour, config_version, service_api, unit)` to
  `(hour, config_version, document_class, service_api, unit)`.
  Write-side: `save_reporting_data.save_metering_data` computes
  `document_class` per document using the 0/1/N rule over
  `document.sections` (0 → 'unknown', 1 → that class, >1 → 'mixed');
  `Section.excluded` sections are filtered out, so a W2 with an
  instructions page reads as `'w2'` and not `'mixed'` (a correctness
  improvement over the previous read-side query). Rollup-side: the
  rollup Lambda's `INSERT` queries use a CTE + `COALESCE(m.document_class,
  dc.document_class, 'unknown')` — the `doc_class` CTE joins
  `document_sections_*` so historical rows lacking the column still
  bucket correctly. The CTE date-partition-prunes each UNION arm to
  `WHERE date BETWEEN <target-1d> AND <target+1d>`, so one hourly
  rollup INSERT reads ~3 date partitions per `document_sections_*`
  table rather than the full retention window — without that prune a
  20-table stack fanning out one rollup would peak past S3's
  per-prefix 5500 GET/s cap and trip `HIVE_S3_THROTTLING`. The ±1 day
  slop covers the UTC-day-boundary case — a document processed near
  midnight can land its metering row in `date=X` while the
  `document_sections_*` write for the same document lands in
  `date=X+1` (they are separate writers on separate cadences), so
  pruning to a single day would miss the join for those documents.
  `document_sections_*` UNION runs
  offline once per rollup hour, not per widget query. Consumers that
  `SUM` across the grain are unaffected by the new dimension; a naive
  `COUNT(*)` on rollup rows would over-count. Migration to the
  widened grain is orchestrated by the `DataMartMigrationStateMachine`
  (SFN, STANDARD type) — the earlier Lambda-only design capped
  completion at Lambda's 45 min async-retry budget, insufficient for
  real-volume windows. The state machine chunks the retention window
  into 1 h slices with `MaxConcurrency=8` (paired with the rollup
  Lambda's `ReservedConcurrentExecutions=12`), each chunk a Lambda
  invocation with its own 3-retry budget via SFN-native retry.
  Migration `mode: backfill` runs only the two schema-widened arms
  (`metering_hourly`, `metering_docs_hourly`) via an `arms=[…]`
  payload; the other two hourly arms (`control_plane_hourly`,
  `data_plane_lambda_hourly`) don't have `document_class` and are
  populated by the routine `:05` cron, so including them here would
  be wasted work. `BackfillDailyRange` fires after MigrateChunks and
  writes the two daily rollups from the now-populated hourly.
  Idempotency via a two-phase SSM marker (`state=in_progress` after
  purge and before backfill; `state=completed` only after all chunks
  clean **and** no partial-hour failures) makes restarts non-
  destructive resumption rather than restart. See
  [data-mart-migration-runbook.md](data-mart-migration-runbook.md)
  for operations. `idp-monitor` performance plan documents the widget-
  side consumer.

### Track B — consumer integration (make Phase 1's tables actually pay off)

- **Analytics chat agent** — extend `schema_provider.py` to describe
  all 5 rollup tables to the LLM. Add tier-picker guidance in the
  prompt (`<2h → raw`, `2-24h → hourly`, `>24h → daily`). Add
  cost-vs-docs split guidance: never `SELECT sum_pages FROM metering_hourly`;
  always route volume/pages to `metering_docs_*`. Roughly half a day
  of prompt work + testing.
- **`analytics_cost_service.py`** — route wide-range queries through
  the tier picker rather than always scanning raw metering.
- **Marketplace `idp-monitor` dashboard** (external repo, the primary
  intended consumer) — full tier picker in the dashboard resolver,
  read volume/pages from `metering_docs_*`, read per-Lambda cost from
  `control_plane_hourly`, fall back to raw metering for the current-hour
  tail, set `ResultReuseConfiguration` explicitly on every
  `StartQueryExecution`.

### Track C — producers (metrics with no emitter today)

- ✅ **Bedrock token emission** from control-plane Lambdas — **SHIPPED**.
  Implemented via `ControlPlaneCostHook` in
  `lib/idp_common_pkg/idp_common/agents/common/cost_metrics.py`,
  wired on all six in-tree Strands agents (`analytics-agent`,
  `chat-orchestrator`, `error-analyzer`, `code-intelligence`,
  `quick-start`, `external-mcp`) plus the marketplace idp-monitor's
  `monitor-agent`. See §10.5 for the emission mechanics. Verified
  live on `idp-dev-fix`: a chat session produced `bedrock_tokens_in
  = 203,255` and `est_bedrock_cost = $0.2519` in the next `:05`
  rollup — first time this column has been non-zero on that stack.
- **`config_library/pricing.yaml` integration.** `BEDROCK_PRICING`
  is currently hardcoded in `data_mart_rollup/index.py` and drifts on
  every new Bedrock model — this is the class-of-bug that produced the
  1000× overstate reviewer #2 caught. `pricing.yaml` is the canonical
  unit-price source used by the data plane. Blocked on factoring out a
  lightweight `read_bedrock_prices()` — the current reader is coupled
  to `IDPConfig` init that the rollup Lambda doesn't hold. Once fixed,
  kills the drift by construction.

### Track D — operational hardening

- ✅ **Backfill mode for the rollup Lambda.** **SHIPPED**.
  `{"mode": "backfill", "start": "…", "end": "…"}` iterates hourly and
  invokes all four per-doc rollup functions per hour, using the same
  `HeadObject`-skip idempotency guard so reruns are safe. Partial
  failures (a rollup failed for one table but not the other three on
  one hour) are recorded per-hour in the return dict rather than
  aborting the whole run — matches the reconciler's use case where an
  individual gap should not block filling in others.
- ✅ **Reconciler on hourly schedule.** **SHIPPED**. A separate
  EventBridge rule (`DataMartRollupReconcileSchedule`) fires
  `{"mode": "reconcile"}` at `:35` each hour — 30 min after the `:05`
  hourly, so it never chases a rollup still in flight. Scans the
  trailing 24 h and delegates to `mode: backfill` for the trailing
  range; already-written partitions are no-ops. Cheap when nothing is
  missing; self-heals gaps left by missed schedules or exhausted
  async-retry budgets.
- ✅ **Alarm on rollup absence.** **SHIPPED**. `DataMartRollupAbsenceAlarm`
  fires on `AWS/Lambda/Invocations == 0` for four consecutive 1-hour
  windows on the `DataMartRollupFunction`. Catches the class of failure
  where the EventBridge schedule was dropped from the stack in a
  redeploy — a real regression class observed on a development stack;
  the DLQ alarm only fires when invocations *fail*, not when they
  *never happen*. `TreatMissingData: breaching` because a Lambda with
  zero invocations emits no `Invocations` sample at all.
  ⚠️ **Fresh-install noise is unavoidable, not eliminated.** CloudWatch
  treats an alarm whose entire evaluation range is missing as breaching
  regardless of `EvaluationPeriods` / `DatapointsToAlarm`, so a new
  alarm created at t=0 moves to ALARM on its first evaluation even at
  `EvaluationPeriods=4`. Operators receive one ALARM→OK pair on every
  fresh install; the four-hour window only mitigates the *latency* of
  the follow-up OK notification. Real outages of ≥ 4 h are still caught
  — and any real outage of that duration is separately visible via the
  DLQ alarm. See the alarm's own block comment for the same rationale.

- **Doc updates going forward.** Any Phase 2 table added must include
  a doc-drift lint check that fails if the doc's grain description
  doesn't match the actual `PartitionKeys` and `GROUP BY` in the SQL —
  reviewer #2 caught two "doc says X, SQL says Y" mismatches.

### Suggested sequencing (indicative)

These groupings show a natural dependency order if the work is picked
up; they aren't a commitment to ship in any particular window.

- **2a — marketplace repo:** dashboard tier picker + result-reuse
  configuration. Highest-value item because it turns the KB-vs-GB scan
  win from theoretical to real for the primary consumer.
- **2b — this repo:** analytics agent integration, Bedrock emission
  wiring, `pricing.yaml` refactor.
- **2c — this repo:** `document_lifecycle` + `document_confidence`
  tables. Bigger scope, needs its own design doc before implementation.
- **2d — cross-repo:** latency histograms + `document_class` in the
  metering grain. Needs classification service change first.

### What Phase 2 explicitly does NOT do

- **Change any Phase 1 table shape.** Adding columns is allowed;
  removing or renaming is not without a version bump on the table
  name.
- **Re-aggregate historical data.** Phase 2 tables written after
  their deploy contain data from that point forward only. Backfilling
  a lifecycle table for months of pre-Phase-2 tracking-DDB history is
  out of scope.
- **Discover a feature installed under a non-default stack name.** A
  feature stack named by the `idp-feature-cli` default,
  `<host>-feature-<id>`, is found through the tag query described in
  §10.2 and its Lambdas are priced like any other control-plane
  Lambda; an extension author need not register with the reporting
  pipeline. One installed with `--stack-name` is not found, because the
  stack name is the only signal the rollup's grants can reach.
