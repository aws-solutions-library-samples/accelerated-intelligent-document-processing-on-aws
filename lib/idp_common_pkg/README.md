Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# IDP Common Package

This package contains common utilities and services for the GenAI IDP Accelerator patterns.

## 📑 Documentation Structure

This README provides a high-level overview of the package. For detailed documentation:

- [**Core Data Models**](idp_common/README.md): Central document model, compression support, and key classes
- [**OCR**](idp_common/ocr/README.md): Document text extraction using AWS Textract
- [**Classification**](idp_common/classification/README.md): Document type identification using LLMs or SageMaker
- [**Extraction**](idp_common/extraction/README.md): Structured information extraction from documents
- [**Evaluation**](idp_common/evaluation/README.md): Accuracy measurement against ground truth
- [**Summarization**](idp_common/summarization/README.md): Document summary generation
- [**DynamoDB**](idp_common/dynamodb/README.md): Document tracking storage in the TrackingTable, plus the [document service factory](idp_common/docs_service_README.md) most Lambdas call
- [**Reporting**](idp_common/reporting/README.md): Analytics data storage and management
- [**BDA**](idp_common/blueprints/README.md): Integration with Bedrock Data Automation

## ✨ Components

### Core Services

- **Core Data Model**: Central document processing pipeline structure ([models.py](idp_common/models.py))
- **OCR**: Text extraction using AWS Textract
- **Classification**: Document type identification using LLMs and SageMaker/UDOP
- **Extraction**: Structured field extraction using LLMs
- **Evaluation**: Results comparison against ground truth
- **Summarization**: Document summary generation
- **DynamoDB**: Document tracking writes/reads against the TrackingTable, reached through the `docs_service` factory
- **API adapter**: `idp_common.api_adapter`, which normalizes an API Gateway request into the resolver event shape for the UI's REST dispatcher, and holds the error shapes it answers with: an unexpected error becomes a generic 500 with a request id (`internal_error_payload`), and `ReportedServerError` is the 500 whose message a resolver wrote for the caller
- **Group claim**: `idp_common.cognito_groups.groups_from_claim`, the one parser for the `cognito:groups` claim in every form a transport delivers (a list, the REST API's `Admin,Reviewer`, the HTTP API's `[Admin Reviewer]`, a JSON-encoded list), reading a malformed claim as no groups; `is_unreadable_claim` tells a malformed claim from an empty one. Every reader of the claim calls it, and a Lambda or extension backend without `idp_common` imports a byte-identical committed copy of `cognito_groups.py` (kept in step by `scripts/tests/test_cognito_groups_vendored.py`), so the module stays standard-library only. Group names must not contain a comma, whitespace, a square bracket or a double quote ([RBAC](../../docs/rbac.md#group-names))
- **Reporting**: Analytics data storage
- **Discovery**: Automated document class schema generation using LLMs
- **Document deletion**: `idp_common.delete_documents`, the one implementation the Web
  UI resolver, the CLI and the SDK all delete through ([notes below](#document-deletion))

### AWS Service Clients

- Bedrock client with retry logic
- S3 client operations
- CloudWatch metrics
- DynamoDB client for TrackingTable operations

### Configuration

- DynamoDB-based configuration management
- Support for default and custom configuration merging

## 🚀 Getting Started

### Installation

> ⚠️ **Always install from a local checkout — never by bare name.**
> `idp_common` is first-party: it lives in this repo and is **not published to
> PyPI**. The name `idp-common` on public PyPI is registered by an unrelated
> third party, so `pip install idp_common` installs *someone else's package*.
> Every command below therefore uses a path (`./` or `-e`). See
> [Installing First-Party Packages Safely](../../docs/dependency-confusion.md).

To minimize Lambda package size, install only the components you need. Run these
from the repository root:

```bash
# Install core functionality only (minimal dependencies)
pip install -e "lib/idp_common_pkg[core]"

# Install with specific component support
pip install -e "lib/idp_common_pkg[ocr]"
pip install -e "lib/idp_common_pkg[classification]"
pip install -e "lib/idp_common_pkg[extraction]"
pip install -e "lib/idp_common_pkg[evaluation]"
pip install -e "lib/idp_common_pkg[reporting]"
pip install -e "lib/idp_common_pkg[docs_service]"
pip install -e "lib/idp_common_pkg[image]"

# Install everything
pip install -e "lib/idp_common_pkg[all]"

# Install multiple components
pip install -e "lib/idp_common_pkg[ocr,classification]"
```

To install every first-party package at once (the usual setup), use `make setup`
— it installs them in a single pip invocation so the sibling names resolve
locally rather than from an index.

For Lambda functions, specify only the required components in requirements.txt:

```
../../lib/idp_common_pkg[extraction]
```

### Basic Usage

```python
from idp_common import get_config
from idp_common.models import Document
from idp_common import ocr, classification, extraction, evaluation, reporting
from idp_common.docs_service import create_document_service

# Get configuration (merged from Default and Custom records in the DynamoDb Configuration Table)
cfg = get_config()

# Create a document object
document = Document(
    input_bucket="my-bucket",
    input_key="my-document.pdf",
    output_bucket="output-bucket"
)

# OCR Processing
ocr_service = ocr.OcrService()
document = ocr_service.process_document(document)

# Document Classification
classification_service = classification.ClassificationService(config=cfg)
document = classification_service.classify_document(document)

# Field Extraction for a section
extraction_service = extraction.ExtractionService(config=cfg)
document = extraction_service.process_document_section(document, section_id="section-1")

# Evaluate extraction results
expected_document = Document.from_s3(bucket="baseline-bucket", input_key=document.input_key)
evaluation_service = evaluation.EvaluationService(config=cfg)
document = evaluation_service.evaluate_document(document, expected_document)

# Save evaluation results to reporting storage
reporter = reporting.SaveReportingData("reporting-bucket")
reporter.save(document, data_to_save=["evaluation_results"])

# Record document state in the TrackingTable (DynamoDB)
document_service = create_document_service()
updated_document = document_service.update_document(document)
```

## 📦 Handling Large Documents

The Document model includes automatic compression support for documents exceeding Step Functions payload limits (256KB):

```python
# Handle input - automatically detects and decompresses if needed
document = Document.load_document(
    event_data=event["document"], 
    working_bucket=working_bucket, 
    logger=logger
)

# Process document...
# (your processing logic here)

# Prepare output - automatically compresses if document is large
response = {
    "document": document.serialize_document(
        working_bucket=working_bucket, 
        step_name="classification", 
        logger=logger
    )
}
```

See the [Core Data Models documentation](idp_common/README.md) for more details on document compression features.

## Document deletion

`idp_common.delete_documents` is the one implementation behind the Web UI's
`deleteDocument` resolver, `idp-cli`, the SDK and the PII extension's delete of a
superseded original. `delete_single_document` removes every version and delete marker of
the document's input object (the exact key only, so `a.pdf` does not reach `a.pdf.bak`),
all versions of its output objects, its list-index row, its run (version) records and its
tracking record. Both buckets are versioned, and a versionless `delete_object` would only
add a delete marker over bytes that stay readable as a noncurrent version.

Three things about it are worth knowing before you call it or extend it.

**Every step records its own failure and the remaining steps still run, so `success` is
`len(errors) == 0` rather than "the function returned".** A caller must read `success`;
a call that returns is not a call that worked. The reason the steps are independent is
that the cleanup spans S3 and DynamoDB and so cannot be one transaction — abandoning the
rest of the cleanup after one fault leaves more behind than it removes.

**One ordering rule is load bearing: the tracking record is kept when list-entry cleanup
failed.** Every strategy for finding the list-index row is reached through that record's
queued timestamp, so deleting it after a failed cleanup leaves the orphaned row
unreachable — and the retry the reported failure asks for then finds no metadata, runs no
strategy, and reports success with the row still listed.

Note the bound: **only** a list-entry failure holds the record back. An S3 failure —
either bucket — does not, so those cases delist the document while leaving objects
behind. Calling `delete_single_document` again on the same key still completes the purge,
because it re-lists the prefix and the surviving versions are found; what is gone is the
route *from the web UI*, which has no row left to select. That asymmetry is why the purge
accumulates its per-key refusals across every batch and reports after the last one rather
than stopping at the first: a delete that reports a failure should not also have reclaimed
less than one that said nothing.

**A fault must not come back as a value a caller cannot distinguish from absence.** `[]`
from the shard query means "this shard holds no entry for this document" and `False` from
the cascade means "there was no entry to delete", so neither can also mean "the query
failed" — those raise. The same applies at the S3 boundary and less obviously, because
`DeleteObjects` answers HTTP 200 for a batch it refused entirely: per-key outcomes arrive
in an `Errors` array and the service model declares no exception for them, so that array
has to be read or a denied purge counts as a completed one.

Each bucket's purge reads the whole version listing before it deletes anything. Deleting
page by page made the next page's `VersionIdMarker` name a version that had just been
deleted, and moto then ended the listing there, so a key with more than 1,000 versions
was reported purged with the rest still in the bucket. Whether S3 itself resumes from a
deleted marker has not been measured; listing first removes the dependency.

Two consequences for the deployment side. Both buckets are versioning-enabled, so the
purge enumerates versions (`s3:ListBucketVersions` on each bucket) and deletes them by
version id (`s3:DeleteObjectVersion` on each bucket's objects) — **neither action is in
SAM's `S3CrudPolicy`**, which grants the unversioned `s3:ListBucket` and
`s3:DeleteObject`, so a role for this path needs them granted explicitly, on the Input
bucket as well as the Output bucket. `scripts/tests/test_delete_document_s3_grants.py`
checks both roles that run this path, per bucket, and that neither grants the versioned
actions anywhere else. When the input purge fails, for example because the caller's own
credentials lack those actions, the input object is still deleted the versionless way, so
the upload is not left as the current object, and the failure is reported. And a sort key cannot appear in a `Query` `FilterExpression`:
DynamoDB refuses it, so the selection of list rows belonging to a document is the
client-side predicate `list_entry_names_document` rather than a server-side filter. That
costs nothing a filter was saving, since a `FilterExpression` is applied after the items
are read and consumes no extra read capacity. Note the asymmetry — `Scan` *does* permit
key attributes in a filter, so a filtered scan naming `PK` or `SK` elsewhere is not the
same mistake. `scripts/tests/test_dynamodb_query_filter_keys.py` guards the query form
tree-wide, at source, because the expression is rejected by the service rather than by
any library: neither a mock nor `moto` refuses it.

## Document attributes

`Document.attributes` holds caller-supplied key-value attributes (an account id, a
claim number) that a caller attached at upload. It is separate from
`Document.metadata`, which carries internal processing data. The pipeline reads it
only where a profile opts in to sending listed keys to a prompt (below). The user-facing description, with the input routes and limits,
is [docs/document-attributes.md](../../docs/document-attributes.md).

`idp_common.document_attributes` is the one implementation of the rules; the SDK,
the queue sender (through `Document.from_s3_event`), the reprocess service
(`idp_common.run_plan.reprocess`, which the reprocess resolver runs), the upload
API's resolver (`uploadDocument`), the MCP `process` tool and the document deleter
(`idp_common.delete_documents`) all call it.

- `validate_attributes(candidate)` returns the set or raises
  `AttributeValidationError` naming every violation. Use it on any route with a
  caller to answer.
- `sanitize_attributes(candidate)` keeps what satisfies the rules and reports the
  rest as `(key, reason)` pairs, considering keys in sorted order so which ones
  survive the count and size bounds is deterministic.
- `read_object_attributes(metadata, bucket, s3_client, *, document_key)` is the S3
  intake route: inline `idp-attr-<name>` metadata (`-` in the name becomes `_`) and
  the `idp-attributes-uri` sidecar, which must be in the same bucket at exactly the
  document's key plus `.idp-attributes.json` (`sidecar_key_for(document_key)`) and
  is read up to the 32 KB bound. When the metadata also carries
  `idp-attributes-sha256` (`SIDECAR_SHA256_METADATA_KEY`, the value
  `sidecar_sha256(body)` gives), a sidecar whose bytes do not hash to it is dropped;
  `uploadDocument` signs that field into every POST that uses a sidecar, and an
  object without it is read as before. It never raises for
  bad input.
- `idp_common.models.attributes_dropped_issue(dropped)` builds the document-level
  `ingest_attributes_dropped` warning, naming keys and reasons but never values.
  It is in `models` so that `document_attributes` imports nothing from it.
- `encode_for_upload(attributes, base_metadata)` picks the transport for an
  upload: inline when that reproduces the set exactly (every value a printable-ASCII
  string with no leading, trailing or repeated whitespace, which a header loses in
  transit, and no `-` in a key) and the whole metadata block,
  `base_metadata` included, fits S3's 2 KB limit; otherwise a sidecar body the
  caller uploads first. The SDK and the upload API's resolver both use it, so the
  two routes choose alike; the resolver writes the sidecar itself and signs only
  its URI into the presigned POST.
- `sidecar_key_for(document_key)` is the one key a document's sidecar may have.
  Intake reads only that key, and `delete_single_document` purges only that key
  with the document, never the object an `idp-attributes-uri` value names.
- `prompt_block(attributes, keys)` renders the opted-in keys for a model prompt
  (`classification.prompt_attributes`, `extraction.prompt_attributes`, both `[]` by
  default) inside `<document-attributes>` tags with every value XML-escaped, or
  returns `None` when no listed key is present, so a call without one is unchanged.
  `ExtractionService._with_attribute_block` appends it as the last content item in
  `_build_prompt_content` (which every extraction path, shards included, goes
  through), `_get_default_prompt_content` and after a custom prompt Lambda's content;
  `ClassificationService._with_attribute_block` does the same for the page, packet
  and section-classification calls and skips the splitting stage.
  `redact_prompt_text(text)` replaces every block for a log line; the Bedrock
  client's request log applies it.
- `loggable_metadata(metadata)` replaces attribute values with `<redacted>`.
  `from_s3_event` logs metadata only through it, because a value can be personal
  data.

`idp_common.attribute_lookup` is the attribute index (user-facing description:
[Looking documents up by attribute](../../docs/document-attributes.md#looking-documents-up-by-attribute)).
For each indexed value a document carries, one lookup item is written into the
tracking table in the document's own partition, `PK = doc#<key>`,
`SK = attr#<attribute key>#<normalised value>`, carrying the same string as
`AttributeLookup`, the hash key of the one generic `AttributeLookupIndex` (range key
`PK`, `KEYS_ONLY`). Only lookup items carry `AttributeLookup`, so the index is sparse.

- `normalise_value(value)` is the one definition of a value's index form,
  type-tagged (`s:`, `n:`, `b:`), so `1`, `"1"` and `true` never collide. Strings are
  NFC-normalised; whole-valued numbers are written as integers.
- `desired_lookups(attributes, indexed_keys)` is the set a document should have
  (one per list element, bounded per document); `sync_document_lookups(table,
  object_key, attributes, indexed_keys, expires_after=...)` writes those and deletes
  every other `attr#` item in the partition. It does nothing when no key is
  indexed. `DocumentDynamoDBService.create_document(..., indexed_attribute_keys=...)`
  calls it after writing the row, and logs and continues if it fails, so intake
  (`queue_sender`) and a reprocess from the beginning (`ReprocessService`, given an
  `indexed_keys_loader`) re-sync a document without risking it.
- `delete_document_lookups(table, object_key)` is called by
  `delete_single_document`, whatever the index holds now.
- `lookup_documents(table, key, value, *, indexed_keys, allowed_config_versions,
  hide_test_run_documents, limit, exclusive_start_key)` is the shared answer behind
  the API operation, the SDK and the MCP tool. It refuses a key that is not indexed
  (`AttributeNotIndexed`), re-reads each hit's document item, keeps it only when its
  stored attributes still hold the value and the caller's scope allows its profile,
  leaves out a Test Studio run's document when `hide_test_run_documents` is set
  (`idp_common.testrun_documents`; the API sets it for a caller without Test
  Studio), and returns the raw `last_key`. A scoped caller's token must be sealed
  (`idp_common.page_tokens`); `encode_unsealed_token` is for the SDK only.
- `IndexedKeysStore(configuration_table)` holds the stack-wide indexed keys in one
  item, `AttributeIndex#__settings`, which does not begin with `Config` and so is
  never read as a profile. `get()` is a consistent read returning `[]` by default.
- `backfill_lookups(table, indexed_keys, dry_run=False)` re-syncs every document
  with a paginated scan.

Three properties to keep when extending it:

- **An empty set is invisible.** `to_dict()` emits `attributes` and the tracking
  item gets `DocumentAttributes` only when the set is non-empty, so a document
  without attributes serialises byte-for-byte as before.
- **The intake snapshot is authoritative.** `from_s3_event(..., read_attributes=False)`
  skips the read for a caller that already holds the stored set: the malware-gate
  verdict path does, and copies the set and its drop warning from the tracking row,
  so a sidecar edited during the scan cannot change them. The reprocess service
  copies them from the row for the same reason when a run starts at the beginning
  and recreates the row (`ReprocessService._start_over`); a run that starts at a
  later step keeps the row.
- **`update_document` never writes them.** Only `create_document` does, so a
  whole-document update from a payload without attributes cannot clear them.

## ⚙️ Configuration

The configuration module retrieves and merges configuration from DynamoDB:

```python
# Get configuration with default table name from CONFIGURATION_TABLE_NAME environment variable
config = get_config()

# Or specify a table name explicitly
config = get_config(table_name="my-config-table")
```

## 🧪 Testing

```bash
# Install the package with test dependencies
pip install -e ".[test]"

# Run all tests
pytest

# Run with coverage report
pytest --cov=idp_common --cov-report=term-missing

# Run tests and generate reports
pytest --junitxml=test-results.xml --cov=idp_common --cov-report=xml:coverage.xml

# Run tests in parallel
pytest -xvs
```

## 📝 Development Notes

This package uses a unified Document-based approach across all services:

1. All services accept and return Document objects
2. Each service updates the Document with its results
3. Results are properly encapsulated in the Document model
4. Large results (like extraction attributes) are stored in S3 with only URIs in the Document

Key benefits:
- Consistency across all services
- Simplified data flow in serverless functions
- Better resource usage with the focused document pattern
- Improved maintainability with standardized interfaces
