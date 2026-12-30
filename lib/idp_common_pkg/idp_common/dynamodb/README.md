# DynamoDB Module - Direct DynamoDB Integration

The `dynamodb` module provides direct DynamoDB integration for the IDP Common package. It is **the only** path by which Lambda functions read and write document tracking state: they interact with the TrackingTable through this module, either directly or through the [document service factory](../docs_service_README.md), which always returns `DocumentDynamoDBService`. AWS AppSync was removed from the solution — see [AppSync → REST API Migration](../../../../docs/migration-appsync-to-rest.md).

## Overview

The module provides:

- Direct DynamoDB operations using boto3
- Document CRUD operations against the TrackingTable
- Transaction support for atomic operations
- Error handling and logging
- TTL support for document expiration

## Key Components

### DynamoDBClient

Low-level client for DynamoDB operations. Always pass `table_name` explicitly when
the table is not the TrackingTable: the constructor falls back to the
`TRACKING_TABLE` environment variable.

| Method | What it does |
|---|---|
| `put_item(item, condition_expression=None, *, expression_attribute_names=None, expression_attribute_values=None)` | Insert or replace an item, optionally conditionally |
| `update_item(key, update_expression, ..., condition_expression=None)` | Update (upsert) an item |
| `get_item(key, *, consistent_read=False, projection_expression=None, expression_attribute_names=None)` | Retrieve one item by key, or `None` |
| `delete_item(key, *, condition_expression=None, expression_attribute_names=None, expression_attribute_values=None, return_values=None)` | Delete an item, optionally conditionally |
| `batch_get_items(keys, *, consistent_read=False, projection_expression=None, expression_attribute_names=None, max_attempts=6)` | Get many items: de-duplicated, chunked at 100, `UnprocessedKeys` retried |
| `batch_write_items(*, put_items=(), delete_keys=(), max_attempts=6)` | Put and/or delete many items: deletes de-duplicated, chunked at 25, `UnprocessedItems` retried |
| `transact_write_items(transact_items)` | Execute a transaction (`Put`, `Update`, `Delete`, `ConditionCheck`). An item without `TableName` gets the client's table; an item that names its own table keeps it, so one transaction can write a second table (a review queue's history item and its document history twin) |
| `scan(...)` | One page of a scan, with optional filter |
| `scan_all(...)` | Scan every page, following `LastEvaluatedKey` |
| `query(key_condition_expression, expression_attribute_names=None, expression_attribute_values=None, limit=None, exclusive_start_key=None, *, index_name=None, scan_index_forward=None, filter_expression=None, projection_expression=None, select=None, consistent_read=None)` | One page of a query |
| `query_pages(key_condition_expression, *, ..., page_size=None, exclusive_start_key=None, max_pages=None)` | Yield raw query responses, following `LastEvaluatedKey` until it is absent or `max_pages` is reached |
| `query_count(key_condition_expression, *, ..., index_name=None, filter_expression=None, consistent_read=None)` | Sum `Count` over every page with `Select=COUNT` |

The keyword-only options on `query`, `get_item`, `delete_item` and `put_item` are
sent to DynamoDB only when set, so existing positional calls behave as before.

**A filtered query must paginate.** `Limit` bounds the items DynamoDB *examines*, not
the items that match, so one page of a filtered query can hold fewer matches than
exist, or none. Iterate `query_pages` (or use `query_count`) instead of reading a
single `query` response.

**`batch_get_items` raises instead of returning a partial result.** Keys DynamoDB
leaves in `UnprocessedKeys` are re-submitted with exponential backoff and full
jitter; when `max_attempts` runs out the call raises
`DynamoDBUnprocessedKeysError`, a `DynamoDBError` with
`error_code == "UnprocessedKeys"` whose `items` holds the rows read before it gave
up, for a caller that can use a partial answer on purpose. `batch_write_items` does the same with
`error_code == "UnprocessedItems"`. A batch of up to 100 keys with nothing
unprocessed behaves as it always did.

**Transactions report which item cancelled them.** A cancelled
`transact_write_items` raises `DynamoDBTransactionCanceledError`, a `DynamoDBError`
subclass carrying `cancellation_reasons` (one entry per transact item, in request
order) and `reason_code(index)`, which returns the code for one item (`"None"` when it
did not cause the cancellation or the index is out of range,
`"ConditionalCheckFailed"` for a false condition). `ConditionCheck` items get the
table name injected like the other operation types, and the caller's list is never
mutated.

**Expected condition failures log at DEBUG.** Conditions are routine control flow
(create-if-absent, optimistic concurrency, dedupe), so a
`ConditionalCheckFailedException` from `put_item`, `update_item` or `delete_item`,
and a transaction cancelled only with `None` / `ConditionalCheckFailed` reasons, are
logged at DEBUG. They still raise. Every other `ClientError` logs at ERROR.

### `calculate_ttl`

`idp_common.dynamodb.calculate_ttl(days, *, now=None) -> int` returns the epoch
seconds `days` after `now` (default: the current UTC time; a naive `now` is treated
as UTC), the value a DynamoDB TTL attribute holds. `days` may be fractional.
`DocumentDynamoDBService.calculate_ttl(days)` delegates to it.

`put_item()` and `update_item()` both take an optional `condition_expression`,
evaluated by DynamoDB against the item as it exists at write time and surfaced as a
`DynamoDBError` with `error_code == "ConditionalCheckFailedException"`. **Pass one
whenever the value you are writing was computed from a value you read.** Without it
the write is unconditional, so two callers that read the same state both succeed and
the loser's contribution is gone with nothing raising — the read cannot serve as its
own guard, because nothing ties it to the write. `attribute_exists(<key>)` is the
narrowest useful form: `update_item` is an upsert, so with no condition an item
deleted between the read and the write is silently re-created holding only the
attributes the expression sets.

**Prefer a targeted `update_item` over a `put_item` that re-lists the attributes to
keep.** `put_item` replaces the whole item, so any attribute absent from the dict is
deleted; a hand-maintained list of attributes to carry forward fails silently and
permanently the first time somebody adds a field and does not extend it.
`scripts/tests/test_config_head_writers.py` enforces this for the configuration
profile head record, which is where it went wrong.

### DocumentDynamoDBService

High-level service for document operations:
- `create_document(document, expires_after=None, *, review_history=None)` - Create
  new documents with list partitioning. The row is written whole, so a caller that
  recreates the row of a document with a review history (a reprocess from the
  beginning) passes it as `review_history`, or it is gone
- `read_review_record(object_key)` - A consistent read of the row's review
  attributes, none of which is on the `Document` model: `HITLReviewHistory`,
  `HITLStatus`, who finished the last review and its queue cycle and queue
  (`REVIEW_RECORD_ATTRIBUTES`). Empty when there is no row. A folded history
  (**HITLReviewHistoryCompressed**, below) is expanded, so `HITLReviewHistory` is
  the whole of it
- `append_review_history(object_key, entries)` - Append entries to
  `HITLReviewHistory` with `list_append`, as every writer of it does, so a
  concurrent append is not lost, then fold the history if it no longer fits
  (`idp_common.stored_pages.append_review_history_entries`). Requires the row to
  exist. A reprocess that supersedes a finished review records it this way
  (`idp_common.run_plan.reprocess`)
- `update_document(document, expected_status=None, unless_status=None)` - Update
  existing documents. With `expected_status`, the write lands only if the stored
  `ObjectStatus` is still that value; with `unless_status`, it lands unless the
  stored `ObjectStatus` is that value (a record with no status, or no record, is
  written as without it). Either way a refusal raises `DynamoDBError` with error
  code `ConditionalCheckFailedException`, and the two cannot be combined. The
  queue processor writes RUNNING after `StartExecution` with
  `unless_status=ABORTED`, and stops the execution when that is refused
- `get_document(object_key, consistent_read=False, with_policy_rule_validation=False)` -
  Retrieve documents by object key. The default read is eventually consistent, so
  pass `consistent_read=True` when deciding from a write that has just landed.
  `update_document` stores `rule_validation_result` as a JSON string, and a read
  restores it from that form only with `with_policy_rule_validation=True`. The
  runs that requeue a document read from its row (saved edits, a completed
  review) rely on the result being absent, because policy rule validation skips a
  document that already carries one and those runs must validate again. A run
  that starts after the stage (`idp_common.run_plan.reprocess`) sets the flag and
  keeps the result
- `remove_attributes(object_key, names)` - Remove named attributes from an
  existing tracking row. `update_document` sets attributes and never removes one,
  so a caller that cleared part of a document (a result a run will produce
  again) removes the attributes that held it
- `claim_for_execution(object_key)` - A conditional write that changes nothing
  and returns False if the document is ABORTED or has no tracking record. The
  queue processor calls it immediately before starting an execution, so a
  QUEUED document aborted after the processor read it is not started. A
  document aborted while held at the malware gate never reaches the queue: its
  abort is written with `mark_aborted(expected_status=MALWARE_SCANNING)`, and the
  queue sender does not admit an ABORTED row when its verdict arrives
- `mark_aborted(object_key, *, malware_scan_version_id, expected_status=None,
  completion_time=None)` - The abort write: a targeted `UpdateItem` of the
  status, workflow status and completion time, conditional on
  `MalwareScanVersionId` still being the version the caller read (absent when
  it read none) and, with `expected_status`, on that status. Never a write-back
  of the document read, so a same-key re-upload in between is not stamped
  ABORTED with the old upload's version. From `MALWARE_SCANNING` it also sets
  `MalwareAbortedBeforeVerdict`, which Reprocess refuses on
- `update_document_section(document_id, section_index, section)` - Write one
  section as `SET Sections[i]`, for the per-section steps inside the
  `ProcessSections` map. `section_index` is the section's position in the full
  document the map iterates, written as given: during the map that list is the
  authority, since a postClassification hook may have reshaped it without the
  stored item knowing. Pass `section_index=None` when the caller cannot know that
  position (the assessment step, whose incoming document holds only its own
  section): the stored `Sections` are read and the section is written at the slot
  carrying its `Id` — preferring the copy with its extraction result URI when a
  hook-reshaped list briefly holds two — conditional on that slot still carrying
  the `Id`. If no slot does, or it keeps changing, nothing is written and `{}` is
  returned
- `list_documents()` - List documents with date filtering
- `list_documents_date_hour()` - List by specific date/hour
- `list_documents_date_shard()` - List by date/shard
- `calculate_ttl()` - Generate TTL timestamps (delegates to the module-level `calculate_ttl`)
- `record_failed_attempt_usage(object_key, execution_arn, attempt_id, metering)`,
  `get_failed_attempt_usage(object_key, execution_arn)` and
  `remove_failed_attempt_usage(object_key, keys, ...)` - Keep the usage of step
  attempts that failed transiently and were retried, apart from `Metering`, which
  every attempt's first write replaces. The step Lambdas record through the
  module-level `record_failed_attempt`, which logs rather than raises; the workflow
  tracker reads an execution's entries and adds them to its usage, on failure folding
  them into `Metering` in the same write that removes them, so a redelivered event
  does not add them twice

#### Document run (version) records

Each successful processing run of a document is recorded as an immutable "run"
item so prior results can be retained and compared (see the user-facing
[Document Versions](../../../../docs/document-versions.md) guide and the
companion `idp_common.document_versions` module, which pins each run's output
S3 object versions into a manifest):

- `create_document_run(document, run_id, manifest_uri, file_count, expires_after)`
  - Writes `PK = doc#<key>`, `SK = run#<run_id>` and increments a
    `VersionCount` counter on the doc item.
  - The run record's metering is `document.metering` only, the usage of that
    run, so the version of a reprocess shows what the reprocess cost.
- `list_document_runs(object_key)` - All runs for a document, newest first.
- `get_document_run(object_key, run_id)` - A single run record.
- `delete_document_run(object_key, run_id)` - Remove a run record and decrement
  `VersionCount` (S3 artifact cleanup is the caller's responsibility via
  `document_versions.delete_run_artifacts`).

#### The document's partition

`PK = doc#<key>` holds the document row (`SK = none`), its run records (`SK =
run#…`) and its history entries (`SK = hist#…`, written by
[`idp_common.document_history`](../document_history/README.md)). Only the
`SK = none` item is the document: the row's Put replaces that item alone, so run
records and history entries survive it, and the GSI attribute backfill
(`src/lambda/backfill_gsi_attributes`) touches a `doc#` item only when its `SK` is
`none`. `delete_documents.delete_single_document` deletes the run records and the
history entries with the row, by `begins_with(SK, …)` queries of the partition.

**Purging output before a re-run:**

```python
delete_current_output_objects(
    s3_client, output_bucket: str, input_key: str,
    subprefixes: Sequence[str] | None = None,
    *, input_bucket: str | None = None,
) -> int   # number of objects deleted
```

Deletes the *current* output artifacts for a document key. Used by the queue
sender and the reprocess resolver so a re-upload sharing a filename cannot
inherit the previous document's results: OCR's retry-safe recovery reads
`pages/`, and without the purge it would reinstate stale output (issue #719).

⚠️ **`subprefixes` is a safety scope, and it defaults to `None` — meaning
unscoped.** The queue sender passes `("pages/",)`: scoping to the one subprefix
OCR recovery actually reads makes it impossible for an upload of `foo` to remove
a nested document at `foo/bar.pdf/*`. The reprocess path uses the broad delete
and passes `input_bucket`, which lists the documents stored beneath the key
(`document_versions.nested_document_keys`) and skips their outputs.
`run_plan.clearing` passes `("rule_validation/",)` and `input_bucket` to clear a
policy rule validation result, because a document can be stored beneath that
folder too, and deletes nothing when it has no input bucket. A caller that passes
neither gets a delete of everything under `<key>/` except `runs/`. No purge deletes
a run manifest, at any depth (`document_versions.is_run_manifest`, the write-once
rule uploads are refused by).

The same ownership rule (`document_versions.is_own_output`) bounds the other
operations that act on a document's output prefix: `list_current_output_versions`
and `snapshot_output_versions` (with `input_bucket`), `delete_run_artifacts`
(always to `<key>/`, and with `input_bucket` excluding nested documents),
`delete_documents.delete_single_document`, and the copy-to-baseline resolver.

Failures are swallowed so ingest still proceeds, and emit the
`StaleOutputPurgeFailed` metric — alarmed, because the alternative is silent stale
extraction.

> **GSI safety.** Run items deliberately omit the `ItemType` and
> `InitialEventTime` attributes so they never enter the `TypeDateIndex` GSI
> (which keys on both), and `VersionCount` is **not** in that GSI's INCLUDE
> projection. Document versioning therefore required **no GSI schema change** —
> GSIs cannot be modified without replacing/rehydrating the index.

### JobDynamoDBService

Service for managing batch job records (used by the `/jobs` REST API):
- `create_job_record()` - Create a job metadata record with optional TTL and metadata
- `get_job_record()` - Retrieve a job record by job ID (Files map values returned as Status enum)
- `update_job_files()` - Replace the entire Files map on a job record
- `update_file_status()` - Update a single file's status within a job record

## Usage

### Basic Usage

```python
from idp_common.dynamodb import DocumentDynamoDBService
from idp_common.models import Document, Status

# Initialize service (uses TRACKING_TABLE env var)
service = DocumentDynamoDBService()

# Create a document
document = Document(
    input_key="my-document.pdf",
    status=Status.QUEUED,
    queued_time="2024-01-01T12:00:00Z"
)

# Create in DynamoDB
service.create_document(document)

# Update document
document.status = Status.RUNNING
updated_doc = service.update_document(document)

# Retrieve document
retrieved_doc = service.get_document("my-document.pdf")
```

### Advanced Usage

```python
# Custom client configuration
from idp_common.dynamodb import DynamoDBClient, DocumentDynamoDBService

client = DynamoDBClient(
    table_name="my-tracking-table",
    region="us-east-1"
)
service = DocumentDynamoDBService(dynamodb_client=client)

# Explicit timeouts, for a caller that must finish inside a short Lambda timeout
# (the workflow tracker does this). `client_config` replaces the default
# `idp_common.aws_retry.DYNAMODB_RETRY_CONFIG`, so restate its retries; the same
# `config` argument is on `DynamoDBClient`.
from botocore.config import Config

service = DocumentDynamoDBService(
    client_config=Config(
        connect_timeout=3,
        read_timeout=5,
        retries={"mode": "standard", "total_max_attempts": 6},
    )
)

# Create with TTL
ttl = service.calculate_ttl(days=30)
service.create_document(document, expires_after=ttl)

# List documents with filtering
results = service.list_documents(
    start_date_time="2024-01-01T00:00:00Z",
    end_date_time="2024-01-31T23:59:59Z",
    limit=100
)

# Query by date and hour
hourly_docs = service.list_documents_date_hour(
    date="2024-01-01",
    hour=14
)
```

### Job Operations

```python
from idp_common.job_service import create_job_service
from idp_common.models import Status

# Initialize service (uses TRACKING_TABLE env var)
job_service = create_job_service()

# Create a job record
job_service.create_job_record(
    job_id="a1b2c3d4",
    metadata={"source": "api"}
)

# Get job record (Files values returned as Status enum)
record = job_service.get_job_record("a1b2c3d4")

# Update a single file's status
job_service.update_file_status("a1b2c3d4", "doc.pdf", Status.COMPLETED)

# Replace entire Files map
job_service.update_job_files("a1b2c3d4", {
    "doc_a.pdf": Status.COMPLETED,
    "doc_b.pdf": Status.IN_PROGRESS,
})
```

## Data Structure Compatibility

The attribute names this module writes still match the field names in the
retained GraphQL contract at `nested/api-resolvers/src/api/schema.graphql`. That
file is no longer served by a live GraphQL service: it is now a typed contract
used for UI type codegen (`src/ui/codegen.config.mjs` reads it) and as the
authoritative baseline for the REST dispatcher's input-shape validation and
per-resolver RBAC checks. Keep the names below in sync with it — a mismatch
shows up as a missing field in the UI, not as a schema error.

### Document Table Structure
- **PK**: `doc#{ObjectKey}` - Primary partition key
- **SK**: `none` - Sort key (always "none" for documents)
- **ObjectKey**: Document identifier
- **ObjectStatus**: Document processing status
- **Pages**: List of page objects with Id, Class, ImageUri, TextUri (the parsed
  text) and OcrPageDataUri, plus two OCR locations: TextConfidenceUri (the
  per-line OCR confidence) and RawTextUri (the raw OCR response). `get_document`
  restores both, so a document rebuilt from the row for Reprocess or Send back
  keeps the OCR confidence the confidence assessment reads. When TextUri is the
  OCR step's `<prefix>/pages/<page id>/result.json`, the reader derives them as
  the sibling `textConfidence.json` and `rawText.json`, and the writer omits a
  location equal to the derived one, so the uncapped inline list does not grow
  for those pages and rows written before the attributes existed read the same
  way. They are stored only when they cannot be derived: Blueprint mode's raw
  `result.json` beside `parsedResult.json`, or a confidence location replaced
  after OCR. RawTextUri is also omitted when it equals TextUri. RawTextUri is
  read by the Python services only and is not on the API `Page` type; the web UI
  reads TextConfidenceUri from the row, so for standard OCR pages, where it is
  derived rather than stored, the UI does not receive it
- **PagesCompressed**: the same page list, written instead of **Pages** when the
  inline list does not fit its budget: what the rest of the write leaves under
  DynamoDB's 409,600-byte item limit, less a reserve for attributes the update
  does not rewrite, and never more than 200,000 bytes
  (`page_list_budget` in `idp_common/stored_pages.py`). The rest matters because
  **Sections** also grows with the document. It holds the list's JSON,
  gzip-compressed and base64-encoded into a string. If even that does not fit,
  each page's `ClassReason` is shortened from the middle to the largest cap in
  `_CLASS_REASON_STORAGE_CAPS` that fits, and keeps the `… [N bytes elided] …`
  marker in its text; nothing else on a page changes. The per-section writes
  (`update_document_section`) grow **Sections** after the page list was sized, so
  an item can reach the limit with no single write too large. When DynamoDB
  refuses a write for the item's size, the service makes room in the page list
  and makes the write once more: a write that carries the page list is rebuilt
  with the list sized against what the item actually holds beside it (one
  consistent read), and any other write — a section, or the workflow tracker's
  status for a failed run — first re-stores the stored list smaller, leaving the
  refused write's bytes and the reserve free. `update_document_status` makes room
  the same way. The re-store is conditional on the stored list being the one
  read: a compressed list must be unchanged, and an inline list must hold as many
  pages, so a concurrent write of an inline list with the same page count is not
  detected. It never drops a page; only reasons are
  shortened, as above. A second refusal raises. A **Sections** list whose
  entries alone, without their alert lists (below), approach the limit still
  fails the write, and the workflow tracker then writes the terminal status and
  completion time alone (through
  `update_document_status`, which makes room as above), so the document does not
  read as running. `update_document` removes the
  form it did not write. An item carries both only if a writer from before this
  form existed rewrote **Pages**, and then readers take **Pages**, the newer copy.
  Run items (`create_document_run`) are stored the same way. `get_document`,
  `get_document_run` and `list_document_runs` read either form, and any code that
  reads the item itself must pass it through
  `idp_common.stored_pages.expand_stored_pages`, which returns it with the list
  in **Pages** (and the item unchanged when it was stored inline), or through
  `expand_stored_item`, which also expands the review history (below). The
  `listDocumentsByDateRange` resolver, whose image has no `idp_common`, carries a
  verbatim copy of the module, checked by
  `tests/unit/test_stored_pages_vendored.py`
- **Sections**: List of section objects with Id, PageIds, Class, OutputJSONUri.
  Entries written one at a time by `update_document_section` are held to the
  document-wide budgets for their stored lists
  (`_MAX_STORED_ALERTS_PER_DOCUMENT`, `_MAX_STORED_MISSING_REQUIRED_PER_DOCUMENT`)
  as well as the per-section caps (`_MAX_STORED_ALERTS_PER_SECTION`,
  `_MAX_STORED_MISSING_REQUIRED_PER_SECTION`). With the per-section caps alone a
  long document's sections held many times the budgets between them and filled
  the item. A section carrying confidence alerts or missing required fields costs
  one consistent read of the stored **Sections** before its write (the read the
  placement by `Id` makes already serves). The read is projected to **Sections**
  but billed, like any `GetItem`, by the size of the whole item, so on an item
  near the limit it costs about 100 read units. The section is written with the
  lowest-confidence alerts and the first missing required fields the budgets
  leave after the entries every other stored section holds (none when they are
  spent), with its true counts in `ConfidenceThresholdAlertsTotal` and
  `MissingRequiredFieldsTotal`, the same shape any capped write leaves. The row
  reader restores both totals on the `Section` (`confidence_alert_total`,
  `missing_required_total`), and every writer stores the larger of the list's
  length and that total, so a load followed by a write keeps them. Assigning a
  new list to the section discards its total (`Section.__setattr__`), because a
  step that rebuilds the list has the complete one. A section
  carrying neither is written without a read. The sections written first are
  served first; the other sections are not rewritten, because a sibling Map
  iteration may be writing them, and the next whole-document write fair-shares
  the budgets across every section again. Until then a section held to none
  shows no stored entries, only its `...Total`. Concurrent section writes can read the
  same remaining budget, so the stored total can exceed it by what they write
  between them; when DynamoDB refuses a section for the item's size, the section
  is held again from the consistent read made there before any room is made in
  the page list, and if the held section is refused too, room is made in the page
  list as above.
- **HITLReviewHistory**: The review history: one entry per finished section
  review, Skip All Reviews and superseded review, oldest first, appended with
  `list_append` so concurrent reviewers cannot lose an entry. Every writer
  (`append_review_history`, `complete_section_review`, `skip_legacy_review`) goes
  through `idp_common.stored_pages.append_review_history_entries`, which asks for
  the updated item and folds the history when it outgrows its budget, and, if
  DynamoDB refuses an append because the item would exceed its limit, folds the
  history and writes the append once more
- **HITLReviewHistoryCompressed**: The folded part of the review history, as
  gzip-compressed, base64-encoded JSON in a string. A fold moves the whole
  history here and removes **HITLReviewHistory**, so later appends start a new
  inline list and the full history is this attribute's entries followed by the
  inline ones (`stored_review_history`). The history, both attributes together,
  is held to `REVIEW_HISTORY_MAX_BYTES` (32,000 bytes), which is inside the page
  list's `UNWRITTEN_ATTRIBUTES_RESERVE`, and less when the rest of the item leaves
  less room. A fold is conditional on neither attribute having changed since the
  item was read, and is retried from a fresh read when a concurrent append wins.
  When the compressed history exceeds 24,000 bytes, its oldest entries are
  removed until it is within 16,000, entries with a `historyId` first (the
  document history keeps its own copy of those), and replaced by one marker entry
  at the head of the list: `action: review_history_elided`, with `elidedEntries`,
  `elidedUnmirrored` (removed entries that had no `historyId`), `elidedFrom` and
  `elidedThrough`. A warning is logged. The document history's own entry for a
  `historyId` record is written best effort, so a record whose entry failed to
  write is still removed as one that has a copy. Measured at 37 to 57 bytes per
  compressed entry (uniform to varied entries), elision starts after roughly 420 to
  600 entries. A forced fold (after a refusal) is skipped when the rest of the item
  and the refused write fill it without the history, so no fold that cannot make
  room elides anything. A fold is also conditioned on the last inline entry the
  read saw, so a history cleared and appended to again since is not overwritten.
  A recreated row
  (`create_document(review_history=...)`) is written in the same form
  (`pack_review_history`). Code that reads the item itself passes it through
  `expand_stored_item` (both lists) or `expand_stored_review_history`; the
  test-set reset clears both attributes
- **Metering**: JSON string of the document's cumulative metering: `Document.metering_baseline` (the usage of earlier runs) plus `Document.metering` (this run's own), written as `idp_common.utils.cumulative_metering(document)`. Reading the row back puts that total in `Document.metering`
- **FailedAttemptMetering**: Map from `<execution ARN>|<attempt id>` to the JSON
  usage of one step attempt that failed transiently and was retried, with the time
  it was recorded. Never written by `update_document`. The workflow tracker reads an
  execution's entries when it ends; it removes them when it folds them into
  `Metering` on failure, keeps them on success, and removes another execution's
  entries once they are older than `STALE_FAILED_ATTEMPT_SECONDS` (#2155)
- **TTL**: ExpiresAfter timestamp

### List Partition Structure
- **PK**: `list#{date}#s#{shard}` - Time-based partition key
- **SK**: `ts#{timestamp}#id#{ObjectKey}` - Sort key for chronological ordering
- **ObjectKey**: Document identifier
- **QueuedTime**: When document was queued

### Job Record Structure
- **PK**: `job#{job_id}` - Primary partition key
- **SK**: `metadata` - Sort key (always "metadata" for job records)
- **Files**: Map of filenames to status values (e.g., `{"doc.pdf": "COMPLETED"}`)
- **CreatedAt**: ISO 8601 timestamp of job creation
- **UpdatedAt**: ISO 8601 timestamp of last update
- **Metadata**: Optional JSON string of job metadata
- **ExpiresAfter**: Optional TTL timestamp

## Error Handling

The module provides comprehensive error handling:

```python
from idp_common.dynamodb import DynamoDBError

try:
    service.create_document(document)
except DynamoDBError as e:
    logger.error(f"DynamoDB operation failed: {e}")
    logger.error(f"Error code: {e.error_code}")
```

A `DynamoDBError` raised from a failed call chains the botocore error it wraps
(`raise ... from`), so `idp_common.utils.transient_errors.is_transient_error` sees a
throttle or a 5xx underneath it and a Lambda handler can let the state machine retry
the step.

## Retries

`DynamoDBClient` builds its resource with `idp_common.aws_retry.DYNAMODB_RETRY_CONFIG`:
botocore's `standard` mode with 6 attempts per call. The mode is set rather than
inherited because botocore 1.44.0 changed the default from `legacy` (10 attempts,
25.5 s of backoff) to `standard` (4 attempts), and 4 attempts ride out a 5-second
throttle burst only 14% of the time. `aws_retry`'s docstring has the measurements, and
`tests/unit/test_aws_retry.py` drives this client through a real botocore client to
check them. The configuration table's resource in `ConfigurationManager` uses the same
setting.

## Environment Variables

The module uses these environment variables:

- `TRACKING_TABLE` - DynamoDB table name
- `AWS_REGION` - AWS region

## Historical: migrating code written before AppSync was removed

> **This section is a historical note, not a live choice.** AppSync is gone from
> the solution and `idp_common.appsync` no longer exists, so there is no "AppSync
> vs DynamoDB" decision to make — direct DynamoDB is the only option. The steps
> below apply only if you are porting old code (an out-of-tree fork, an old
> branch, or a stale copy of a resolver) that still imports the deleted module;
> those imports fail with an `ImportError`. New code should call
> `create_document_service()` from [`docs_service`](../docs_service_README.md).

1. Replace imports:
   ```python
   # Old
   from idp_common.appsync import DocumentAppSyncService
   
   # New
   from idp_common.dynamodb import DocumentDynamoDBService
   ```

2. Update service initialization:
   ```python
   # Old
   service = DocumentAppSyncService(api_url=appsync_url)
   
   # New
   service = DocumentDynamoDBService(table_name=table_name)
   ```

3. Method names are unchanged, so call sites do not need edits:
   ```python
   service.create_document(document)
   service.update_document(document)
   service.get_document(object_key)
   ```

## Performance Considerations

- **Transactions**: Document creation uses DynamoDB transactions for consistency
- **Sharding**: List partitions are sharded by time to distribute load
- **Pagination**: All list operations support pagination via `exclusive_start_key`
- **Filtering**: Date-based filtering uses efficient query operations when possible

## Logging

The module provides detailed logging at DEBUG and INFO levels:
- Operation success/failure
- Performance metrics
- Data conversion warnings
- Error details with context

## Testing

The module is designed to be easily testable with mocked DynamoDB clients:

```python
from unittest.mock import Mock
from idp_common.dynamodb import DocumentDynamoDBService

# Mock client for testing
mock_client = Mock()
service = DocumentDynamoDBService(dynamodb_client=mock_client)

# Test operations
service.create_document(test_document)
mock_client.transact_write_items.assert_called_once()
```
