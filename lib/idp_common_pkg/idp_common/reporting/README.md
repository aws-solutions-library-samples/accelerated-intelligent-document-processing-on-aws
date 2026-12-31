# Reporting Module

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

## Overview

The Reporting module provides comprehensive functionality for saving document processing data to reporting storage in structured formats for analytics and reporting purposes. It supports saving evaluation results, metering data, and document sections as Parquet files in S3, with automatic AWS Glue table creation and partition projection for efficient querying with Amazon Athena.

## Key Components

### Multi-instance sections: one row per INSTANCE (#715)

A class flagged `x-aws-idp-multi-instance` produces
`inference_result = {"instances": [ … ]}`. Left alone, `_flatten_json_data`
`json.dumps`'s that list into a **single opaque `inference_result.instances`
column**: N columns collapse to 1 and every existing dashboard query against the
class's fields returns NULL.

So `_multi_instance_records` fans a wrapped section out into **one parquet row per
instance**, with a `record_index` column — the same column names a single-record
class produces, so existing queries keep working. Glue tables are
crawler-discovered, so there is no static column list to update.

Two things to know:

- ⚠️ `(document_id, section_id)` is **no longer unique** for such a table; the key
  is `(document_id, section_id, record_index)`. `COUNT(DISTINCT document_id)`
  undercounts instances of the class, because one document can contain several.
  The analytics agent is told this for flagged classes.
- The decision is driven by **config**, not by the shape of the output, so a
  Designate-mode class that happens to name its own array `instances` keeps its
  existing reporting shape. An empty `instances` list falls back to the single-row
  path.

### Glue descriptions from the class schema (`schema_columns.py`)

`schema_columns.iter_schema_columns` walks a class's JSON Schema and yields the
`document_sections_<class>` columns it produces, each with its description: one
column per leaf attribute (`inference_result.<group>.<attribute>`, lowercased,
with `#/$defs/` references resolved and a property's own keys overriding the
definition's), and one column per list. The analytics agent's schema prompt and
the reporting writer both read this walk, so the two cannot disagree about which
columns a class has.

`_create_or_update_glue_table` writes the descriptions to Glue: the class
description as the table `Description` and each attribute's description as the
column `Comment`, plus fixed descriptions for the writer's own columns
(`STANDARD_SECTION_COLUMN_COMMENTS`). Values are collapsed to one line and cut
to Glue's limits (255 characters for a comment, 2,048 for a description).

⚠️ They are **filled, never rewritten.** `_merge_glue_columns(..., comments)` sets
a `Comment` only on a column that has none, and the table description is replaced
only when it is empty or the legacy generic text. Each document is reported under
its own configuration version, so rewriting on difference would alternate between
two versions' descriptions and archive a table version on each switch; it would
also overwrite a comment curated in the catalog. A table that predates this is
backfilled by the next document of its class, in one `UpdateTable`.

⚠️ That depends on the scheduled `DocumentSectionsCrawler` in `template.yaml`,
which crawls the same tables: it is configured to merge new columns
(`"Tables": {"AddOrUpdateBehavior": "MergeNewColumns"}`), so a crawl leaves
existing columns and their comments alone. A crawler that replaced the column list
would wipe the comments and the writer would refill them on every crawl.
The crawler names the tables it creates after the prefix directories itself; the
table-ownership rule under "File Naming Convention" governs only the tables this writer
creates and updates.
`scripts/tests/test_section_crawler_keeps_columns.py` pins the setting.

### SaveReportingData Class

The `SaveReportingData` class is the main component of the reporting module. It provides methods to save different types of document data to a reporting bucket in Parquet format, including automated cost calculation capabilities.

```python
from idp_common.reporting import SaveReportingData
from idp_common.models import Document

# Initialize the SaveReportingData class with a reporting bucket
reporter = SaveReportingData(reporting_bucket="my-reporting-bucket")

# Initialize with pricing configuration for cost calculation
config = {
    "pricing": [
        {
            "name": "bedrock/us.anthropic.claude-3-sonnet-20240229-v1:0",
            "units": [
                {"name": "inputTokens", "price": "3.0e-6"},
                {"name": "outputTokens", "price": "1.5e-5"}
            ]
        }
    ]
}
reporter = SaveReportingData(
    reporting_bucket="my-reporting-bucket",
    database_name="my-glue-database",  # Optional for Glue table creation
    config=config  # Optional for cost calculations
)

# Save specific data types for a document
results = reporter.save(document, data_to_save=["evaluation_results", "metering"])
```

#### Constructor Parameters

- **reporting_bucket** (str): S3 bucket name for storing reporting data
- **database_name** (str, optional): AWS Glue database name for automatic table creation and updates
- **config** (Dict[str, Any], optional): Configuration dictionary containing pricing data and other settings

When `config` is provided with pricing information, the system automatically calculates unit costs and estimated costs for all metering data.

### Pricing a document's metering (`pricing.py`)

`idp_common.reporting.pricing` is the one implementation of "metering row to
estimated dollars". `SaveReportingData` uses it for the metering Parquet rows and the
`DocumentEstimatedCost` metric, and the SDK's fit check uses it for its per-document
estimates, so the figures agree. It imports nothing heavier than the configuration
models, so it does not need pyarrow.

```python
from idp_common.config.models import IDPConfig
from idp_common.reporting.pricing import build_pricing_map, estimate_metering_cost

pricing = build_pricing_map(IDPConfig.model_validate(config).pricing)
cost = estimate_metering_cost(document.metering, pricing)
cost.estimated_cost_usd   # None when no row had a price
cost.unpriced_row_count   # rows left out of the figure
```

`unit_cost(pricing, service_api, unit, value)` documents the resolution rules: an
exact pricing key with a longest-suffix walk, no substring matching, and `None`
rather than $0.00 for a unit nothing declares non-chargeable.

### Deleting documents' reporting objects (`document_objects.py`)

`delete_document_objects(s3_client, bucket, document_ids, since=, until=)` deletes
the Parquet objects that hold the rows of the given documents, which is what the
Delete Tests resolver calls for a deleted Test Studio run's documents. A file name
the writer builds is the document id encoded by `object_names.encode_name_component`
followed by `_` or `.parquet`; the encoding is injective and never contains `_`, so
the part before the first `_` names exactly one document, and a name that merely
starts with the same characters (another run's, or a longer key's) is never
selected. A name from an earlier release (`/` written as `_`) is ambiguous, so such
an object is deleted only after its owner metadata or its `document_id` column shows
it holds these documents' rows only; one that cannot be read is left and reported in
`CleanupResult.unverified`. The bucket is listed folder by folder, `date=` partitions
outside `[since, until]` are not listed, and the Athena query-result folders are
never listed.

Both functions delete through `delete_every_version(s3_client, bucket, keys)`. The
reporting bucket is versioned, and a delete without a version id only writes a
delete marker, leaving the rows recoverable as a noncurrent version until the
lifecycle rule expires it (`DataRetentionInDays`). So for each key under
`REPORTING_ROW_FOLDERS` it lists every version and delete marker of exactly that key
(`ListObjectVersions` with the key as prefix, filtered to the key) and deletes them
by `VersionId`. It lists everything before deleting anything, collects every refusal
and then raises. A key outside those folders is deleted without its versions and
logged. The caller needs `s3:ListBucketVersions` and `s3:DeleteObjectVersion`; the
stack grants them to the Delete Tests resolver on those folders only. The writer
uses it too, when it removes an object stored under an earlier release's name after
writing the same rows under the current one, and holds the two actions on the
folders of those earlier names. The metering hour migration
(`src/lambda/metering_hour_migration`, and `scripts/migrate_metering_hour_partition.py`)
uses it to delete each old-layout `metering/date=X/<file>.parquet` it has moved to
`date=X/hour=HH/`, and its role holds the two actions on `metering/date=*` only,
with an explicit deny on `metering/date=*/hour=*` (`MeteringHourMigrationFunction`
in `template.yaml`).

`keys_deleted_with_versions_left(s3_client, bucket, prefix, *, delimiter=None, stop=None)`
returns the keys under a prefix whose latest entry is a delete marker: objects deleted
without a version id, whose earlier versions are still recoverable. `stop` is asked
after each listing page, and a true answer ends the listing with the keys found so far,
which is how the metering migration keeps the listing inside its time budget.

Pass these functions a client from `reporting_s3_client(region=None, *, workers=8)`,
which retries adaptively and holds two connections per worker: `delete_every_version`
lists each key's versions, so many workers sharing a default client meet S3's
request-rate limit. `scripts/migrate_metering_hour_partition.py` builds one with its
`--concurrency` and uses it for both the move and the sweep. The custom resource
builds its own client instead, with adaptive retries capped at three attempts and short
timeouts, because it must answer CloudFormation within its invocation. The metering
migration passes its result to `delete_every_version` to remove the copies an
earlier release's migration left behind.

`delete_deleted_runs_objects(s3_client, bucket, run_exists, ...)` is the sweep behind
`idp-cli clean-test-run-reporting`: it selects objects whose documents all sit under
a folder with the run-id shape (`TEST_RUN_ID_FOLDER_PATTERN`, which the Analytics
agent's query filter imports from here) whose run `run_exists` reports gone, and
defaults to a dry run.

## Features

- **Modular Design**: Each data type has its own processing method, making it easy to add support for new data types
- **Parquet Format**: Data is saved in Parquet format, which is optimized for analytics workloads
- **Hierarchical Storage**: Data is organized in a hierarchical structure by date/document with unique timestamped filenames
- **Flexible Schema**: Each data type has its own schema definition, allowing for specialized data structures
- **Dynamic Schema Inference**: Automatically infers schemas for document sections without predefined structures
- **Partition Projection**: Uses AWS Glue partition projection for efficient querying without MSCK REPAIR operations
- **Automatic Table Discovery**: AWS Glue Crawler automatically discovers new section types and creates tables
- **Unique File Naming**: Timestamp-based filenames prevent overwrites when documents are reprocessed
- **Error Handling**: Comprehensive error handling with detailed logging and graceful failure recovery
- **AWS Athena Ready**: All data is immediately queryable through Amazon Athena with optimized partition pruning
- **Cost Calculation**: Automated unit cost and estimated cost calculation for metering data based on configuration
- **Pricing Configuration**: Dynamic loading and caching of pricing data from configuration sources
- **Cost Analytics**: Enhanced metering data with cost information for detailed financial analysis

## Cost Calculation Features

The reporting module includes comprehensive cost calculation capabilities that automatically enhance metering data with cost information:

### Pricing Configuration

Pricing data is loaded from the configuration dictionary passed to the constructor. The configuration supports multiple services and units:

```python
config = {
    "pricing": [
        {
            "name": "bedrock/us.anthropic.claude-3-sonnet-20240229-v1:0",
            "units": [
                {"name": "inputTokens", "price": "3.0e-6"},
                {"name": "outputTokens", "price": "1.5e-5"},
                {"name": "cacheReadInputTokens", "price": "1.5e-6"},
                {"name": "cacheWriteInputTokens", "price": "1.875e-5"}
            ]
        },
        {
            "name": "textract/analyze_document", 
            "units": [
                {"name": "pages", "price": "0.0015"}
            ]
        },
        {
            "name": "bedrock/us.amazon.nova-pro-v1:0",
            "units": [
                {"name": "inputTokens", "price": "8.0e-7"},
                {"name": "outputTokens", "price": "3.2e-6"}
            ]
        }
    ]
}

# Initialize with cost calculation enabled
reporter = SaveReportingData(
    reporting_bucket="my-reporting-bucket",
    database_name="my-glue-database",
    config=config
)
```

### Cost Calculation Process

1. **Configuration Loading**: Pricing data is loaded from the config dictionary and cached for performance
   - A price is read with `idp_common.config.models.read_price`, never bare `float()`. It accepts a non-negative decimal with an optional exponent (`PRICE_PATTERN`) whose value is finite, with surrounding whitespace tolerated (`PRICE_WHITESPACE`: the characters both `float()` and JavaScript's `Number()` skip), and anything else makes that unit **unpriced**. `build_pricing_map` records such a unit as `None` rather than leaving it out, so it is unpriced in every case: left out, it read as a unit the entry does not list, which is `$0.00` when the unit is declared non-chargeable or its count is 0 (the web UI's `toPricingLookup` keeps it as `null` for the same reason). An entry whose every price is invalid, or that lists no units, still matches its key, so its units are unpriced rather than priced from a shorter key the suffix walk would otherwise reach, which is also how the web UI's cost panel treats it. `PricingConfig` refuses anything `parse_price` rejects on save (whitespace included), and a null price, which `PricingUnit` otherwise reads as `"0.0"` (so a processing configuration or a stored record holding one still loads, valued at zero). The web UI reads prices with the same rule (`readPrice` in `src/ui/src/components/pricing-layout/price-format.ts`) and saves them with the same rule (`parsePrice`), so a price is valued here exactly as the web UI values it. A `PricingConfig` read back from storage is validated under `STORED_PRICING_CONTEXT`, which logs an invalid price and keeps it instead of failing the load, so a table saved before the check existed still loads.
2. **Service Matching**: The pricing key is resolved by **exact** match on `service_api`, then on progressively shorter `/`-delimited suffixes of it (longest wins). This is the same rule the benchmark harness uses (`benchmarks/harness/lib.py::price_metering`), so a benchmark cost and a reported cost for the same metering map agree.
3. **Unit Matching**: The unit name is matched **exactly** within the resolved entry
4. **Cost Calculation**: `estimated_cost = value × unit_cost` for each metering record
5. **Miss Handling**: Three misses, and only one of them is free:
   - *Unit absent from an entry that exists, and **declared** non-chargeable for that service* → `$0.00`. The declaration is `idp_common.metering_units.NON_CHARGEABLE_METERING_UNITS`, one entry per `(service, unit)` pair, each naming the authority it comes from and what that source showed. **The population basis is that a unit appearing in no priced entry of AWS's published price list is treated as non-chargeable** — `totalTokens` and `requests` on Bedrock are there because no Bedrock usagetype names a total token count and every one of the 3,841 `On-demand Inference` products is priced in tokens, images or video and none per request. ⚠️ That step from *absent* to *free* is an accepted assumption, not something the price list states: a unit AWS charges for but publishes no dimension for would be classified as free here. The module's docstring carries the risk and the one partial bound measured against it.
   - *One of the two **prompt-cache** units absent from a Bedrock entry* → decided **per pricing key**, not per service, by `idp_common.metering_units.EXPECTED_CACHE_UNIT_OMISSIONS`. Whether a cache read costs anything is a property of the model: AWS prices one at $0.625/MTok on Nova Premier and publishes no cache dimension at all for Claude 3 Haiku, in any of the 17 regions it serves it from. So a member of that register names the price-list model it was read against, and records whether AWS publishes a **non-zero** rate for the dimension. If it does not, the omission is `$0.00` — there is no rate for the zero to hide. If it does, the member is **not** shielded and the unit is reported: what justifies omitting a rate AWS publishes is that the model cannot meter the unit on this code path (absent from `bedrock.client.CACHEPOINT_SUPPORTED_MODELS`, and not an implicit cacher), and that premise is about this tree rather than about AWS, so it can go stale in one commit. Both halves are checked per member by `tests/unit/reporting/test_cache_unit_omission_basis.py`. The two cache units were declared at *service* scope until GitHub #1206, which priced a cache read at `$0.00` on eleven different models' behalf from one reason, nine of them with no recorded basis — and a cache unit absent from a Bedrock entry the register does not name is now reported, which is what makes a pricing row added later, or a user's own edited pricing table, visible rather than silently free.
   - *Unit absent from an entry that exists, and **not** declared* → **unpriced**, same as a missing entry. `bedrock.client.numeric_usage` forwards every numeric member of a Converse `usage` block into metering by design, so a field AWS adds arrives here without anyone adding it — and reading its absence from `pricing.yaml` as "free" priced a new billable dimension at exactly `$0.00`, in the cheap direction, with nothing to query for (GitHub #1212). A metered count of `0` is still `$0.00` whatever the unit: cost is `count × rate`, so there is no spend for a zero to hide.
   - *No entry for `service_api` at all* → **unpriced**: `_get_unit_cost` returns `None` and both `unit_cost` and `estimated_cost` are written as SQL `NULL`, with a `WARNING` naming the service. `SUM()` ignores NULLs exactly as it would zeros, so totals are unchanged, but the gap is queryable (`WHERE unit_cost IS NULL`) instead of masquerading as something free.

   **Declaring a unit free is a gate exemption** and is registered as one, in
   `scripts/tests/gate_exemptions.json`. Two ratchets apply, both in
   `tests/unit/reporting/test_non_chargeable_units.py`: every entry must currently
   shield a unit that some metering writer really produces and some shipped pricing
   entry really omits (a dead entry would pre-declare whatever next arrived under
   that name), and the entry count is pinned. The two `bedrock` entries, plus the
   `lambda_hook` `totalTokens` entry that cites the same Bedrock price list, are asserted
   against a committed digest of it, re-derivable with
   `python3 lib/idp_common_pkg/tests/unit/reporting/bedrock_price_list_digest.py --refresh`
   and re-checkable live with `CHECK_AWS_PRICE_LIST=1`.

   `EXPECTED_CACHE_UNIT_OMISSIONS` is registered separately and ratcheted
   differently: **universe closure** rather than a pinned count, because its member
   set is *derived* from `config_library/pricing.yaml` and asserted equal in both
   directions. A Bedrock entry that omits a cache rate without a registered basis
   fails, and a member whose entry has since gained the rate fails too. That also
   closes a gap the older, enum-derived guard had — `pricing.yaml` doubles as the
   set of model ids configuration validation accepts, so three entries were
   configurable while being named by no template enum and no shipped preset, and
   nothing covered them. Its price-list half comes from a second digest over **both**
   Bedrock offer files (Anthropic's models are published under
   `AmazonBedrockFoundationModels` and everything else under `AmazonBedrock`):
   `python3 lib/idp_common_pkg/tests/unit/reporting/bedrock_cache_dimension_digest.py --refresh`.

   **The benchmark harness follows the same split**, which is what keeps the two cost figures comparable rather than only the matching rule (GitHub #1146). `price_metering` returns a `Priced` whose `.total` is unavailable unless every entry priced; a metering key with no entry is named in the row's `cost_unpriced` and the row reports no cost, rather than a total below truth. The harness cannot write a queryable `NULL` per metering record the way a database column can, so it withholds the row's scalar `cost` instead — same rule, different granularity.

> **There is no fuzzy/substring matching.** It was removed in GitHub issue #926.
> It had accepted a pricing key that was merely a substring of the requested
> model id (or the reverse) and a unit name that was merely a substring of the
> requested unit — and because `inputTokens` is the first unit in every pricing
> row, `cacheReadInputTokens` bound to it, pricing cache reads at the **fresh
> input** rate: up to 10x their real cost, always in the expensive direction.
> The fallback ran only when the exact lookup found nothing, so a model with a
> complete pricing entry was never mispriced; a model with no entry, or an entry
> missing `cacheReadInputTokens`, was.
> `tests/unit/reporting/test_pricing_lookup.py` pins the rates by hand and
> asserts every selectable model has an exact pricing entry.

### Each run reports only its own usage

`save_metering_data` receives `document.metering`, which holds only the current run's
usage. A resubmitted document (Process Changes, a review finalize, the SDK rerun)
arrives at `queue_processor.start_workflow` carrying the usage of its earlier runs,
which is moved into `document.metering_baseline` there; callers of SaveReportingData
strip `metering_baseline` from the payload. So each run writes one set of metering
rows and one `DocumentEstimatedCost` datapoint for the stages it ran, and a
document's rows summed over its runs give its total. The tracking-table `Metering`
attribute keeps the cumulative total (`idp_common.utils.cumulative_metering`), which
is what the Web UI's Estimated Cost shows. Rows already written for documents
reprocessed before this split was introduced are not rewritten.

### One record per execution, whatever its status

`save(document, data_to_save, execution_status=...)` passes the execution's terminal
status to `save_metering_data`, which writes it to every row as `execution_status`
alongside `execution_arn` (from `document.workflow_execution_arn`). When the ARN is
known the parquet object is named after the execution
(`<doc>_exec_<execution name>_results.parquet`) rather than the write time, so writing
the same execution twice in one hour replaces the object. Both columns are NULL when
the caller supplies neither, as on rows written before they existed.

The workflow tracker reports every execution this way. For one that did not succeed
(`FAILED`, `TIMED_OUT`, `ABORTED`) there is no output document, so the tracker takes
the tracking row's cumulative `Metering` and subtracts the `metering_baseline` of the
execution input's start document (`idp_common.utils.subtract_metering`), and reports
that usage only — no sections or rule-validation rows. After SaveReportingData answers
200 it writes a `meter#<execution ARN>` marker to the concurrency table, so a
redelivered event for the same execution in a later hour (and so a later partition) is
not reported again.

### One rate per unit: pricing sees sums, never single requests

Step 4 prices an **aggregate**. By the time `save_metering_data` runs, every call
made on a document in this run has been merged by `idp_common.utils.merge_metering_data`,
which adds values per (metering key, unit); the Athena rollups
(`src/lambda/data_mart_rollup`), the Web UI document cost table, the benchmark
harness and the Test Studio results resolver all sum further, across documents
and hours. So a metering value is "all input tokens this step spent on this
model", and nothing downstream can recover how many requests produced it or how
large the largest one was.

That matters for any model whose price depends on the size of an individual
request. One model offered here has such a band: **OpenAI GPT-6 Astra**, whose
input above 272,000 tokens per request costs roughly double (see
`docs/openai-models.md`). It is priced at its standard rate throughout, which
under-reports a genuinely oversized request and is correct for everything else.

Claude's `:1m` variants are **not** such a case, though they were treated as one
until v0.6.9: the 1M context window is priced at the model's standard rates, so
there is only one rate to report. See the long-context note in
`config_library/pricing.yaml` and `docs/cost-calculator.md`.

**Where banding could and could not be implemented.** Not here, and not anywhere
downstream of `merge_metering_data()` — a threshold applied to these sums would be
wrong rather than approximate, since ten 30K-token calls sum to 300K and would be
charged a premium none of them incurred. It *would* be implementable at the
emission site: `BedrockClient._invoke_with_retry` in `bedrock/client.py` builds
the metering key with that one request's `usage` dict already in a local variable,
and `merge_metering_data` merges strictly by key string, so emitting long calls
under a premium-rated key and short calls under the base key would be exactly
correct — not approximate — and would need no change here. The exception is the
Strands agentic path (`extraction/agentic_idp.py`), which sees only
`response.metrics.accumulated_usage` — a running sum with no per-call breakdown —
so banding there would need new per-call instrumentation (a `stream_async` /
`ModelStopReason.usage` reader or a model-call hook; both idioms are already used
in `agents/common/`).

Two consequences for this module's callers:

- **Metering keys name the model that was invoked**, so they carry no `:1m`
  suffix — `idp_common.bedrock.model_utils.metering_model_id` strips it at the
  two emission sites (`bedrock/client.py`, `extraction/agentic_idp.py`), the same
  way the client strips it before calling Bedrock. A service-tier suffix
  (`:flex`, `:priority`) is kept, because it re-prices every request made in it
  and has its own pricing entry.
- **`:1m` pricing entries are retained anyway**, at the base model's rates, so
  that a `:1m` key still resolves to an exact price rather than falling through to
  the substring match or to $0.0. Such keys still arrive from metering written
  before the change and, for the agent-cost path, from the Athena rollups, which
  build the key from the raw configured model ID. (The entries are also the
  model-ID list configuration validation accepts; see
  `idp_common.config.merge_utils._load_valid_bedrock_models`.)

### Enhanced Metering Schema

When cost calculation is enabled, metering records include additional fields:

| Field | Type | Description |
|-------|------|-------------|
| unit_cost | double | Cost per unit in USD (e.g., $0.000003 per token) |
| estimated_cost | double | Total calculated cost (value × unit_cost) |

### Cost Calculation Methods

The following methods support the cost calculation functionality:

#### `_get_pricing_from_config() -> Dict[str, Dict[str, float]]`
Loads and caches pricing data from the configuration dictionary.

**Returns**: Dictionary mapping service names to unit costs

**Example**:
```python
# Automatically called during metering data processing
pricing_map = reporter._get_pricing_from_config()
# Result: {
#   "bedrock/us.anthropic.claude-3-sonnet-20240229-v1:0": {
#     "inputTokens": 0.000003,
#     "outputTokens": 0.000015
#   }
# }
```

#### `_get_unit_cost(service_api: str, unit: str) -> float`
Retrieves the unit cost for a specific service API and unit combination.

**Parameters**:
- `service_api`: The service identifier (e.g., "bedrock/us.anthropic.claude-3-sonnet-20240229-v1:0")
- `unit`: The unit of measurement (e.g., "inputTokens", "pages")
- `value`: The metered count for this row. It decides the absent-unit case, and
  it defaults to `1` rather than to `0` on purpose: a caller who forgets it gets
  the strict answer (a NULL to investigate) rather than the lenient one (a zero
  nobody sees).

**Returns**: Unit cost in USD; `0.0` if the entry lists the unit, or omits one
that is declared non-chargeable for that service or metered as zero; `None` if
there is no entry for `service_api` at all, **or** if the entry omits a unit that
is neither (**unpriced** — the caller records NULL). Never returns a related
model's price.

**Example**:
```python
# Get cost per input token for Claude
cost = reporter._get_unit_cost(
    "bedrock/us.anthropic.claude-3-sonnet-20240229-v1:0", 
    "inputTokens"
)
# Result: 0.000003
```

#### `clear_pricing_cache()`
Clears the cached pricing data to force reload from configuration.

**Example**:
```python
# Clear cache after configuration update
reporter.clear_pricing_cache()
```

> **Glue table lifecycle**: the `metering` Glue table is now managed
> declaratively by CloudFormation (`AWS::Glue::Table` in `template.yaml`)
> with a `date`+`hour` partition-projection over
> `s3://<reporting-bucket>/metering/date=YYYY-MM-DD/hour=HH/`. The
> previously-documented in-code `_create_or_update_metering_glue_table`
> helper has been removed — `SaveReportingData` writes parquet under
> that same layout and the table becomes queryable in Athena
> automatically. For any additional custom tables (e.g. document-section
> tables, rule-validation tables) the class still creates Glue entries
> on-demand via `_create_or_update_glue_table` and
> `_create_or_update_rule_validation_glue_table`.

### Cost Analysis Examples

With cost calculation enabled, you can perform detailed cost analysis:

```python
from idp_common.reporting import SaveReportingData
from idp_common.models import Document

# Initialize with cost calculation
config = {"pricing": [...]}  # Your pricing configuration
reporter = SaveReportingData(
    reporting_bucket="my-reporting-bucket",
    config=config
)

# Process document with cost calculation
document = Document.from_dict(document_data)
results = reporter.save(document, data_to_save=["metering"])

# The metering data now includes:
# - unit_cost: Cost per token/page/operation
# - estimated_cost: Total cost for each operation
```

### Performance Considerations

- **Caching**: Pricing configuration is cached after first load to avoid repeated parsing
- **Lazy Loading**: Pricing data is only loaded when first metering record is processed
- **Memory Efficient**: Cache stores only processed pricing data, not raw configuration
- **Error Handling**: Invalid pricing entries are skipped with warning logs

### Cost Calculation Logging

The system provides detailed logging for cost calculation operations:

```
INFO - Found 15 pricing entries in configuration
INFO - Successfully loaded 45 pricing entries from configuration  
INFO - Using partial match for bedrock/claude-3/inputTokens: bedrock/us.anthropic.claude-3-sonnet-20240229-v1:0/inputTokens = $0.000003
WARNING - No unit cost mapping found for service_api='custom/service', unit='unknown_unit'. Using $0.0
```

## Supported Data Types

### Evaluation Results

The module supports saving document evaluation results, which include:

1. **Document-level metrics**: Overall accuracy, precision, recall, F1 score, etc.
2. **Section-level metrics**: Metrics for each document section
3. **Attribute-level details**: Detailed information about each attribute, including expected vs. actual values, match status, and confidence

```python
# Save evaluation results for a document
result = reporter.save_evaluation_results(document)
```

### Metering Data

The module supports saving document processing metering data for cost tracking and analytics:

```python
# Save metering data for a document
result = reporter.save_metering_data(document)
```

**Partitioning:** `save_metering_data` partitions rows by **write time**
(= document completion time, since the writer runs at workflow end) —
NOT by queue time. Every metering row lands under
`metering/date=<YYYY-MM-DD>/hour=<HH>/` reflecting the completion
timestamp.

**Columns:** `document_id`, `context`, `service_api`, `unit`, `value`,
`number_of_pages`, `unit_cost`, `estimated_cost`, `timestamp` (completion
time — same as partition), `initial_event_time` (original queue time,
preserved for consumers who need queue-time semantics), `config_version`
(the configuration profile the document was processed under).

**Semantic note for consumers of raw `metering`:** `WHERE date = 'X'`
means "docs completed on X", NOT "docs queued on X". Filter on
`initial_event_time` explicitly when you need queue-time semantics.

**Rollup tables (populated by the scheduled `DataMartRollupFunction`,
main stack):** for aggregate cost/volume queries over wide date ranges,
consumers should read from the pre-aggregated Athena tables rather
than raw metering:

- `metering_hourly` — hourly cost rollup, hour × config_version × service_api × unit (`sum_value`, `sum_cost`)
- `metering_daily` — daily cost rollup, day × config_version × service_api × unit (`sum_value`, `sum_cost`)
- `metering_docs_hourly` — hourly doc/pages/runs rollup, hour × config_version (`n_docs`, `sum_pages`, `n_runs`), aggregated via MAX-per-doc to avoid fanning `number_of_pages` out by service/unit rows
- `metering_docs_daily` — daily doc/pages/runs rollup, day × config_version (`n_docs`, `sum_pages`, `n_runs`), where `n_docs` is a doc-hours count (a doc processed across two hours counts twice)
- `n_docs` counts documents and `n_runs` counts runs — one run is one `(document_id, timestamp)` pair, so a reprocessed document raises `n_runs` only. `SUM(n_runs)` is exact over any set of rows; `SUM(n_docs)` is an upper bound on distinct documents
- `control_plane_hourly` — per-Lambda cost attribution for control-plane infra. `est_bedrock_cost` is NULL (unpriced) for a row whose Bedrock tokens have no usable rate — no pricing entry for the model, or no valid input or output token price on it — rather than 0.0; a side with no tokens costs nothing at any rate (`_bedrock_side_cost` in `src/lambda/data_mart_rollup/index.py`)

See [`docs/reporting-sql-layer.md`](../../../../docs/reporting-sql-layer.md)
for the tier picker (`<2h → raw`, `2-24h → hourly`, `>24h → daily`),
the tagging model, and the migration path for the new `hour` partition
key.

### Document Sections

The module supports saving document section extraction results as Parquet files with dynamic schema inference. This functionality processes each section in the document, loads the extraction results from S3, and saves them in a structured, partitioned format suitable for analytics.

#### Key Features

- **Dynamic Schema Inference**: Automatically constructs PyArrow schemas from JSON data without requiring predefined schemas
- **Flexible Data Handling**: Supports various JSON structures (objects, arrays, primitives)
- **Nested JSON Flattening**: Converts nested objects to flat structure using dot notation
- **Partition Structure**: Organizes data with section_type and date-based partitioning
- **Error Resilience**: Continues processing other sections if individual sections fail
- **Comprehensive Logging**: Detailed logging for monitoring and debugging

#### Usage

```python
# Save document sections along with other data types
data_to_save = ["sections"]  # New option
results = reporter.save(document, data_to_save)

# Or combine with existing functionality
data_to_save = ["evaluation_results", "metering", "sections"]
results = reporter.save(document, data_to_save)
```

#### Requirements

For the sections functionality to work, your `Document` object must have:

1. **Sections**: A list of `Section` objects in `document.sections`
2. **Extraction Results**: Each section should have `extraction_result_uri` pointing to S3 JSON file
3. **Classification**: Each section should have a `classification` field for partitioning

#### Data Processing

**Schema Inference**: The method dynamically infers PyArrow schemas by analyzing the JSON data:
- **Strings**: Mapped to `pa.string()`
- **Integers**: Mapped to `pa.int64()`
- **Floats**: Mapped to `pa.float64()`
- **Booleans**: Mapped to `pa.bool_()`
- **Lists/Objects**: Converted to JSON strings and mapped to `pa.string()`
- **Mixed Types**: Defaults to `pa.string()`

**JSON Flattening**: Nested JSON structures are flattened using dot notation:

```json
// Input JSON
{
  "customer": {
    "name": "John Doe",
    "address": {
      "street": "123 Main St",
      "city": "Anytown"
    }
  },
  "items": ["item1", "item2"]
}

// Flattened Output
{
  "customer.name": "John Doe",
  "customer.address.street": "123 Main St", 
  "customer.address.city": "Anytown",
  "items": "[\"item1\", \"item2\"]"  // Arrays become JSON strings
}
```

**Metadata Fields**: Each record includes the following metadata fields:
- `section_id`: The unique identifier of the section
- `document_id`: The document identifier
- `section_classification`: The section's classification/type
- `section_confidence`: Confidence in the section's CLASSIFICATION (not its
  extracted fields). **Null when the classifier produced no score**, which is the
  default — see [classification confidence](../classification/README.md#classification-confidence-confidence-classification_reason).
  It previously carried a hardcoded 1.0 for every row, so historical partitions
  cannot be compared against new ones on this column
- `timestamp`: The timestamp when the document was processed

## Storage Structure

Data is stored in S3 with the following structure:

```
reporting-bucket/
├── evaluation_metrics/
│   ├── document_metrics/
│   │   └── date=YYYY-MM-DD/
│   │       ├── doc-id_20240115_143052_123_results.parquet
│   │       ├── doc-id_20240115_143127_456_results.parquet  # Same doc, reprocessed
│   │       └── another-doc-id_20240115_144001_789_results.parquet
│   ├── section_metrics/
│   │   └── date=YYYY-MM-DD/
│   │       ├── doc-id_20240115_143052_123_results.parquet
│   │       └── another-doc-id_20240115_144001_789_results.parquet
│   └── attribute_metrics/
│       └── date=YYYY-MM-DD/
│           ├── doc-id_20240115_143052_123_results.parquet
│           └── another-doc-id_20240115_144001_789_results.parquet
├── metering/
│   └── date=YYYY-MM-DD/
│       └── hour=HH/
│           ├── doc-id_20240115_143052_123_results.parquet
│           └── another-doc-id_20240115_144001_789_results.parquet
├── metering_hourly/
│   └── date=YYYY-MM-DD/
│       └── hour=HH/
│           └── <athena INSERT output>.parquet
├── metering_daily/
│   └── date=YYYY-MM-DD/
│       └── <athena INSERT output>.parquet
├── metering_docs_hourly/
│   └── date=YYYY-MM-DD/
│       └── hour=HH/
│           └── <athena INSERT output>.parquet
├── metering_docs_daily/
│   └── date=YYYY-MM-DD/
│       └── <athena INSERT output>.parquet
├── control_plane_hourly/
│   └── date=YYYY-MM-DD/
│       └── hour=HH/
│           └── data.parquet
└── document_sections/
    ├── invoice/
    │   └── date=YYYY-MM-DD/
    │       ├── doc-id_section_1.parquet
    │       └── doc-id_section_4.parquet
    ├── receipt/
    │   └── date=YYYY-MM-DD/
    │       └── doc-id_section_2.parquet
    └── bank_statement/
        └── date=YYYY-MM-DD/
            └── doc-id_section_3.parquet
```

### File Naming Convention

All files use a unique timestamp-based naming convention to prevent overwrites:
- **Format**: `{escaped_doc_id}_{timestamp}_results.parquet`
- **Timestamp**: `YYYYMMDD_HHMMSS_mmm` (includes milliseconds)
- **Example**: `invoice-123_20240115_143052_123_results.parquet`

This ensures that if the same document is processed multiple times in the same day, each processing attempt creates a separate file, preserving all data for analysis and debugging.

`{escaped_doc_id}` and every other name part come from `object_names.py`, and each
mapping there is injective, so no two documents share an object:

- `encode_name_component` keeps `A-Z a-z 0-9 . -` and writes every other UTF-8 byte,
  and a leading `.`, as `~XX`. It never emits `_`, which is why `_` can separate the
  parts of a name (`<doc>_section_<id>.parquet`, `<doc>_<timestamp>_results.parquet`,
  `<doc>_exec_<execution name>_results.parquet`). A key of kept characters only keeps
  the name earlier releases gave it; they wrote `/` and `\` as `_`, which made
  `a/b.pdf` and `a_b.pdf` one object.
- `section_type_prefix` lowercases the class and writes `/ \ : * ? " < > | ~` as
  `~XX`, so classes that differ other than by case get distinct prefixes. Other
  classes keep their earlier prefix.
- `legacy_section_table_name` is the earlier table name and cannot be injective,
  because Athena table names hold only `a-z 0-9 _`.
  `_create_or_update_named_section_table` treats a table as the class's own only when
  its location's key path is the class's prefix (the bucket may differ, and a trailing
  `/` is ignored) and returns None otherwise; `_create_or_update_glue_table` then tries
  `alternate_section_table_name` (the legacy name plus 12 hex digits of a SHA-256 of
  the lowercased class). Neither ever repoints another class's table. A class whose
  name holds one of the escaped characters therefore moves to the alternate table at
  upgrade, and its earlier rows stay in the earlier one.
- `resolve_section_table_name(section_type, table_locations)` answers which table holds a class's rows, from a mapping of the section tables that exist to their locations: a candidate (`section_table_candidates`, in the writer's order) that already holds the class's data (`table_belongs_to_class`), otherwise the first that does not exist, which is the one the writer will create, and None when both hold other classes' data. With no mapping it returns the legacy name. The writer and the analytics agent's schema prompt (`agents/analytics/schema_provider.py`) both use these helpers, so the agent names the tables the writer creates.
- An encoded name longer than `MAX_ENCODED_NAME` (600) characters is replaced by `~h`
  plus the SHA-256 of the value, which keeps the key under S3's 1,024-byte limit; each
  non-ASCII byte takes three characters, so a long key in Korean reaches it. No escape
  starts `~h`, so the two forms cannot meet.

`_save_records_as_parquet(..., document_id=..., legacy_key=...)` records a SHA-256 of
the document id in the object's metadata (`idp-document-id-sha256`) and refuses to
replace an object that holds another document's rows. It first writes with a
conditional `PutObject` (`IfNoneMatch="*"`), which succeeds when nothing is at the key,
so a first write costs one request; only when S3 answers that an object is there (412,
or 409 for a write in flight) does it run the owner check below (`HeadObject`, and
`GetObject` for an object with no owner metadata) and then write unconditionally. A
bucket or endpoint that does not support conditional writes answers 501
(`NotImplemented`); that answer takes the same path, the owner check followed by an
unconditional write, so such a bucket costs every write the extra requests but loses
none (`_CHECK_BEFORE_WRITE_CODES` in `save_reporting_data.py`). An object written by an earlier
release has no such metadata, so its `document_id` column is read instead. When
`legacy_key` (the name an earlier release used) differs from the new key and holds only
this document's rows, it is deleted, so a reprocessed document is not counted twice
(within one `date=` partition: a run with a new event time writes a new partition, as
before). An object that exists but cannot be read (a `ClientError` on `GetObject`) is treated
as another document's, so that one write is refused and an error is logged. A failed
`HeadObject` other than a 404 lets the write go ahead: a 403 is how S3 answers for a
missing object when the caller may not list the bucket, any other failure is not
transient or has outlasted the writer's retries, and the names are injective, so losing the rows would be the worse
outcome (the failure is logged as an error). A writer that declines returns `statusCode: 409` and logs
an error. The `save_reporting_data` Lambda still returns 200 for the call: its callers send
several data sets in one call, and the workflow tracker records the execution's metering
as reported only on a 200, so passing one writer's 409 on would leave metering that was
written unrecorded and let a later redelivery count it twice. Each result `save()` returns carries `data_type`, the `data_to_save` entry it answers, and the Lambda logs an error for every result that is not a 2xx and adds a datapoint to `ReportingDataNotSaved` (dimension `DataSet`, namespace `METRIC_NAMESPACE`, which is the stack name). Its response then names those data sets in `notSaved`. A writer that raises (an S3
write that still failed after the retries below, for example) is answered as a
`statusCode: 500` result for its own data set, and `save()` goes on to the next data set.

Every S3 call the writer makes for its objects (`PutObject`, `HeadObject`, `GetObject`,
and the removal of an object under its earlier name) goes through `ReportingS3Retry` (`s3_retry.py`), the only retry ladder for those
calls: the client makes one attempt per call (`_S3_CLIENT_CONFIG`). A failure
`utils.transient_errors.is_transient_error` calls transient (`SlowDown`, HTTP
500/502/503/504, `RequestTimeout`, `InternalError`, a dropped connection) is tried up
to `MAX_ATTEMPTS` (8) times, with full-jitter waits capped at `0.5 s * 2^n` and at
`MAX_DELAY_SECONDS` (8 s). The waits of one writer add up to at most
`MAX_TOTAL_DELAY_SECONDS` (8 s), and no retry is begun that could not end, counting the
costliest attempt measured, within `MAX_RETRY_WINDOW_SECONDS` (10 s) of the writer's
creation. Each attempt is bounded too: the client's `connect_timeout` (2 s) and
`read_timeout` (3 s) end an attempt that makes no progress for that long, and a
timeout is transient, so it is retried while the budgets allow. So the last retry,
begun at most 10 s after the writer's creation, gives up by about 15 s if S3 stops
answering, which is the workflow tracker's longest wait for the step's answer. That
wait runs from 2 to 15 s (`REPORTING_MIN_READ_SECONDS` to
`REPORTING_MAX_READ_SECONDS` in `workflow_tracker/index.py`), shorter when the
tracker's own invocation is short of time, and it is the only place the tracker
learns that a run's usage was saved and writes its usage marker. The window bounds
when a retry begins, not when the step answers: every call still makes its first
attempt after the window, the read timeout bounds a wait between bytes rather than a
whole transfer, and time before the writer is created (a cold start, the
configuration read) is outside it. A step that answers after the tracker stops
waiting still saves its data, and the tracker logs a warning and leaves the marker
unwritten, as for any answer it stops waiting for. With the invocation's deadline published (the Lambda does), a wait is shortened
to end before it, and an attempt as expensive as the worst one measured is not begun
when it cannot finish (`idp_common.lambda_deadline`). A 404, 403, 409, 412 or 501 is
not retried.

S3 refuses a key of a `DeleteObjects` call inside a 200 answer, so no `ClientError`
carries that key's code. `document_objects.delete_every_version` therefore raises
its `RuntimeError` from a `ClientError` built from the per-key error (a transient
code such as `SlowDown` first), so a throttled removal of an earlier-named object is
retried like a throttled write and a refusal such as `AccessDenied` is not. A removal
that still fails, or an earlier object whose owner cannot be checked (a `HeadObject`
that fails, or an object with no owner metadata that cannot be read or holds no
usable `document_id`), leaves the document's rows under both names, so it can be
counted twice. In either case the writer logs an ERROR naming the object, `save()`
lists it in the data set's result as `earlierObjectsLeft`, and the Lambda logs an
ERROR and adds a `ReportingDataNotSaved` datapoint for that data set. The data set is
not named in `notSaved`, because its rows were saved, so the tracker still writes the
usage marker. A `HeadObject` on the earlier name answered 403 is read as no object
and is not reported, because that is how S3 answers for a missing object when the
caller may not list the bucket, and an object that is there answers 200 to a caller
that may read it.

The window is shared by the whole `save()` call and is not restarted for each data set,
so a data set written late gets what is left of it. `save()` therefore writes
`metering` first, because its result is what decides whether the tracker writes the
usage marker. A data set written later, after the writers before it have spent part of
the window (`sections` on a packet with many sections, whose writer first reads each
section's result from S3, for example), may get fewer retry attempts, or none. Any data
set that is lost this way is a 500 result, counted in `ReportingDataNotSaved` with an
ERROR line, as above.

The sections,
document-review and rule-validation
writers pass a `legacy_key`, and so does the metering writer for an execution-named
object, because a redelivery in the same hour replaces it; the evaluation writers and
the time-named metering objects do not, because each run writes a new object there.

This structure is designed to be compatible with AWS Glue and Amazon Athena for analytics. The document sections are partitioned by `section_type` (classification) as the first partition level, followed by a single date-based partition using the format `YYYY-MM-DD`. Each file is uniquely named with the document ID and section ID to avoid conflicts, and the document ID is included as a column in the Parquet data for filtering and analysis.

### Partition Structure Benefits

The new single date partition structure provides several advantages:

- **Simplified Queries**: Natural date range queries like `WHERE date BETWEEN '2024-01-01' AND '2024-01-31'`
- **Efficient Pruning**: Athena can efficiently prune partitions based on date ranges
- **Cleaner Organization**: Single date partition is easier to understand and maintain
- **Better Performance**: Reduced partition overhead compared to three-level partitioning
- **Future-Proof**: Easier to extend and modify partition strategies

## AWS Glue Integration

The reporting module is designed to work seamlessly with AWS Glue and Amazon Athena:

### Automatic Table Creation

The reporting module provides two types of automatic table creation:

#### Predefined Tables (CloudFormation)
- **Evaluation Tables**: `document_evaluations`, `section_evaluations`, `attribute_evaluations`
- **Metering Table**: `metering`
- Created during stack deployment via CloudFormation

#### Dynamic Section Tables (Runtime)
When processing documents with new section types, the `SaveReportingData` class automatically:
- **Creates New Tables**: Generates a Glue table for each unique section type (e.g., `document_sections_invoice`, `document_sections_w2`)
- **Updates Schemas**: Adds new columns when new fields are detected in extraction results. The update merges into the table's existing columns rather than replacing them, so a column an earlier document contributed is kept, as the document sections crawler's `MergeNewColumns` policy also keeps it. Unlike that policy, the update also corrects column types (below). Names are compared lowercased, because Glue stores column names in lowercase while the extraction schema's field names keep their casing, so a document whose fields the table already has makes no `UpdateTable` call. A column whose stored type differs from the type `_convert_schema_to_glue_columns` maps it to is corrected in place; an existing column with no type is left alone. `_create_or_update_rule_validation_glue_table` uses the same merge (`SaveReportingData._merge_glue_columns`). On create, both helpers pass the document's columns through the same merge against an empty table, so names that differ only by case collapse into one column instead of reaching `CreateTable` as duplicates. On update, `UpdateTable` replaces the table-level `Parameters`, so both helpers send the existing parameters overlaid with their own keys (`SaveReportingData._merge_glue_table_parameters`): a parameter a crawler or an operator added is kept, and a key the code manages is reset to the code's value. `_create_or_update_rule_validation_glue_table` returns `False` when the table already has every column, as `_create_or_update_glue_table` does
- **Configures Partitions**: Sets up partition projection for efficient date-based queries
- **Normalizes Names**: Converts section types to lowercase for S3 path consistency (e.g., "W2" → "w2")

This automatic table creation eliminates manual table management and ensures data is immediately queryable in Athena.

### Partition Projection Configuration

All tables use AWS Glue partition projection to eliminate the need for `MSCK REPAIR TABLE` operations:

```yaml
# Example partition projection for date-based partitioning
projection.enabled: "true"
projection.date.type: "date"
projection.date.format: "yyyy-MM-dd"
projection.date.range: "2024-01-01,NOW+1YEARS"
projection.date.interval: "1"
projection.date.interval.unit: "DAYS"
storage.location.template: "s3://bucket/path/date=${date}/"
```

The range has no fixed end: Athena resolves `NOW` when it plans a query. The rule
validation tables use `2020-01-01,NOW`. A `document_sections_*` table an earlier
release created with the fixed end `2030-12-31` is updated the next time the writer
saves a section of its class, because the writer compares the `projection.*`
parameters it manages with the stored ones and updates the table when one differs.

### AWS Glue Crawler for Document Sections

The document sections crawler automatically:

- **Discovers New Section Types**: Creates tables for new document classifications
- **Updates Schemas**: Adapts to changes in extraction result structures
- **Configurable Schedule**: Runs manually, every 15 minutes, hourly, or daily
- **Partition Discovery**: Automatically discovers new date partitions

### Benefits

- **No Manual Maintenance**: Tables and partitions are automatically managed
- **Immediate Availability**: New data is queryable immediately without manual intervention
- **Optimized Performance**: Partition projection provides efficient query performance
- **Schema Evolution**: Automatic adaptation to changing data structures

## Extending the Module

To add support for a new data type:

1. Add a new method to the `SaveReportingData` class:

```python
def save_document_metadata(self, document: Document) -> Optional[Dict[str, Any]]:
    """
    Save document metadata to the reporting bucket.
    
    Args:
        document: Document object containing metadata
        
    Returns:
        Dict with status and message, or None if no metadata
    """
    # Define schema specific to document metadata
    metadata_schema = pa.schema([
        ('document_id', pa.string()),
        ('input_key', pa.string()),
        ('created_at', pa.timestamp('ms')),
        ('page_count', pa.int32()),
        ('file_size', pa.int64()),
        # Add other metadata fields as needed
    ])
    
    # Implementation for saving document metadata
    # ...
    
    return {
        'statusCode': 200,
        'body': "Successfully saved document metadata"
    }
```

2. Update the `save` method to call this new method when the data type is requested:

```python
if 'document_metadata' in data_to_save:
    logger.info("Processing document metadata")
    result = self.save_document_metadata(document)
    if result:
        results.append(result)
```

## Usage in Lambda Functions

The module is designed to be used in Lambda functions for saving document data to reporting storage:

```python
from idp_common.models import Document
from idp_common.reporting import SaveReportingData

def handler(event, context):
    # Extract parameters from the event
    document_dict = event.get('document')
    reporting_bucket = event.get('reporting_bucket')
    data_to_save = event.get('data_to_save', [])
    
    # Convert document dict to Document object
    document = Document.from_dict(document_dict)
    
    # Use the SaveReportingData class to save the data
    reporter = SaveReportingData(reporting_bucket)
    results = reporter.save(document, data_to_save)
    
    # Return success if all operations completed
    return {
        'statusCode': 200,
        'body': "Successfully saved data to reporting bucket"
    }
```

That is the shape of the success response. When a writer declines or fails a data
set (a result whose `statusCode` is not 2xx), the deployed Lambda
(`src/lambda/save_reporting_data/index.py`) still answers 200, names the data sets in
`notSaved` and changes the body:

```python
{
    'statusCode': 200,
    'body': "Saved data to reporting bucket, except: sections",
    'notSaved': ['sections'],
}
```

## Dependencies

The reporting module has the following dependencies:

- `boto3`: For AWS S3 operations
- `pyarrow`: For Parquet file creation and schema definition
- `idp_common.models`: For the Document data model

When deploying Lambda functions that use this module, ensure that these dependencies are included in the deployment package.
