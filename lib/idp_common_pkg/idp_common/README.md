Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# IDP Common Core Data Models

This document describes the core data models for the IDP processing pipeline. For a high-level overview of the entire package, see the [main README](../README.md).

## 📑 Module Structure

The IDP Common library provides these main modules:

- **Models**: Core document representation (this document)
- **[Bedrock](bedrock/README.md)**: Utilities for working with Amazon Bedrock LLMs
- **[Classification](classification/README.md)**: Document classification services
- **[Extraction](extraction/README.md)**: Field extraction services
- **[Evaluation](evaluation/README.md)**: Result evaluation tools
- **[Rule Validation](rule_validation/README.md)**: Business rule validation and compliance checking
- **[OCR](ocr/README.md)**: Text extraction using AWS Textract
- **[Summarization](summarization/README.md)**: Document summarization services
- **[Blueprints](blueprints/README.md)**: Blueprint mode on Amazon Bedrock Data Automation or Amazon Textract Insights (`idp_common.bda` remains as a compatibility alias)
- **[Document Service Factory](docs_service_README.md)**: The `create_document_service()` entry point Lambdas use to record document state (always DynamoDB-backed)
- **Document Failure** (`document_failure.py`): recording *why* a document failed before the handler re-raises — see [Recording a document-level failure](#-recording-a-document-level-failure) below
- **Document deletion** (`delete_documents.py`): the irreversible cleanup path behind `idp-cli delete-documents`, the SDK's `batch.delete_documents()` and the UI's delete action — see [Selecting documents to delete](#-selecting-documents-to-delete) below
- **[Reporting](reporting/README.md)**: Analytics data storage
- **[Assessment](assessment/README.md)**: Confidence scoring and bounding boxes
- **[Discovery](discovery/README.md)**: Document class and schema discovery
- **[Schema](schema/README.md)**: Dynamic Pydantic model generation from JSON Schema
- **[Agents](agents/README.md)**: Conversational AI agent framework
- **[Model Finetuning](model_finetuning/README.md)**: Nova fine-tuning utilities
- **[DynamoDB](dynamodb/README.md)**: Document tracking and HITL state management
- **[Review queues](review_queues/README.md)**: HITL review queues — the routing step (routing rules, their inputs, DMN XML), the apply-review step, claims and leases, drafts, dispositions, durable finalize, the sweeper and the `review/status.json` status contract
- **[Decision tables](decision_tables/README.md)**: A small, deterministic decision-table engine (hit policy `FIRST`, S-FEEL unary tests) and a DMN XML reader and writer. Review routing evaluates its rules with it; it has no AWS dependency
- **[Run plan](run_plan/README.md)**: Where a run starts and what it skips — the step list, the `RunPlan` a message carries, the one sender (`send_run`), eligibility and clearing for a reprocess, and the reprocess service every surface calls
- **Field values** (`field_values.py`): which extracted values are absent and which required fields are missing. A light module with no assessment or rule-validation dependency, so the routing step reads the predicates the assessment step applies
- **Field diff** (`field_diff.py`): the values an edit changed between two extraction results, with list rows matched by content, so a row removed or added is one change. The one diff both edit histories use: a production section's (`document_history.field_edits.diff_fields`) and a Test Studio label's (`review_queues.testset_labels.field_diffs`), and the one a review draft's changed fields come from (`review_queues.draft_diff.changed_fields`). `row_gaps` gives the unmatched rows gap by gap, which the apply-review merge (`review_queues.apply_review.merge_corrections`) reads to tell rows removed, added or changed in place from a gap whose pairing would be a guess
- **Field paths** (`field_paths.py`): reading a value at a field path in an extraction result, and reading a number exactly (`exact_numeric_reading`). Shared by symbolic rule validation and routing tests
- **[Notifications](notifications/README.md)**: Host Inbox messages — `notify()` to users or Cognito groups, with dedupe, idempotency, muting, retention and a per-user cap
- **[Image](image/README.md)**: Image resizing and format conversion
- **[S3](s3/README.md)**: S3 read/write utilities
- **[Utils](utils/README.md)**: Common utility functions
- **[Metrics](metrics/README.md)**: Performance and token tracking
- **[Config](config/README.md)**: Configuration loading, merging, validation, and typed models
- **[CloudFormation custom resources](cfn/README.md)**: the contract every custom-resource handler follows (`custom_resource.run`): what a Delete does in each stack status, adopt-or-create, the physical id's companion record, and always answering; `cfn.testing` for handler suites
- **[Hooks](hooks/README.md)**: Helpers for authoring pipeline-hook Lambdas (load / mutate / return a Document)
- **[Monitoring](monitoring/README.md)**: Shared monitoring foundation (logs, X-Ray, Step Functions, stack discovery)
- **Test-set drafting runs** (`testset_label_jobs.py`): which test runs drafted a Test Studio set's labels, read from its labeling-job records and `labelJobId` pointer. The test-set resolver (a set's configuration profile and confidence fingerprint) and the test-execution aggregation (whether a scoring run measures a configuration against labels it drafted) both use it, so they agree. A FAILED job labeled nothing and is not a drafting run; the run an older pointer named, when it has no job record, is one
- **MCP access** (`mcp_access.py`): who an MCP caller is and what they may do. One table (`MCP_TOOL_POLICY`) of the roles each MCP tool admits, whether it writes and whether it is limited to callers with no configuration scope; the resolution of a Cognito access token to a principal (a signed-in user's groups and `allowedConfigVersions`, or a client-credentials app); the signed `_caller` block the gateway interceptor passes to the MCP handler, bound to one gateway request; and the filters the handler applies to documents: the configuration scope, and the Test Studio run-document rule for a Viewer or Reviewer (`withholds_test_run_documents`, `document_keys_not_withheld`, `require_document_keys_not_withheld`, over `document_scope.hides_test_run_document`; the last also refuses a key no document is tracked under, through `document_scope.refuse_withheld_document`). The interceptor and the handler both call it, and `scripts/api_rbac_expectations.yaml` (`mcp_tools:`) mirrors the table, checked by `make api-test-static`
- **Document scope** (`document_scope.py`): the checks for an operation that acts on one document by key. The configuration-profile scope (`require_document_scope`, `assert_document_in_scope`), refused with one message for a document out of scope, with no profile, or not tracked; and the Test Studio run-document rule of `testrun_documents`: `hides_test_run_document` (a caller with none of Admin, Author and Annotator, and a run's document), `refuse_withheld_document` (its refusal, for a caller's groups, which by default also refuses such a caller a key no document is tracked under, so a missing key and a withheld one get one answer; `refuse_untracked=False` keeps only the run rule, for a key that need not be a document; the review-queue, section-review and process-changes resolvers and the MCP named-document check apply it), `assert_not_hidden_test_run_document` (the same for a caller's verified claims), `authorize_document_read` (the scope and the run rule in one call, for an operation that acts on a document with the service's own access, such as a chat turn), and `is_test_run_document_key` (the document half alone, with the reads it needs), which the writers of a document's evaluation baseline use to refuse a run's document to every role with `TEST_RUN_BASELINE_REFUSAL`
- **Page tokens** (`page_tokens.py`): sealed `nextToken`s for API listings. `seal` encrypts a store position with KMS under the stack's key (`PAGE_TOKEN_KMS_KEY_ARN`), bound by encryption context to the operation, the verified caller and the arguments that select the listing (the caller and the listing hashed), valid for one hour; `unseal` returns it or refuses it (`PageTokenRefused`, a bad argument), and a KMS or configuration fault is `PageTokenUnavailable` (a server fault). Standard library plus lazy `boto3`, so the two document-list resolvers and the chat-session list resolver vendor it byte for byte (`list_documents_gsi_resolver/test_page_tokens_vendored.py`)
- **MCP service credentials** (`mcp_credentials.py`, with `mcp_gateway.py` for the gateway's client list): create, update, rotate and revoke client-credentials apps for the MCP server, and the daily sweep. The credential manager Lambda and `idp-cli mcp credentials` both call it. The registry row is authoritative, since the gateway interceptor reads it on every call; the gateway's allowed-client list follows it. A gateway update can take minutes, so a caller that has to answer quickly can leave that step for later. `revoke_credential(defer_cleanup=True)` writes only the revoked row, marked `cleanupPending`, and `finish_revocation` later removes the gateway entry, app client and secret. `create_credential`/`rotate_credential(gateway_deadline=...)` keep the credential and its one-time secret when the deadline passes, mark the row `gatewayPending`, and `finish_gateway_add` later admits the client, never one that has been revoked. `CredentialServices.defer` schedules that finishing work, and `sweep` finishes whatever is still marked. Without either option every step runs inline, as for the CLI and SDK. A no-overlap rotation whose replacement is still `gatewayPending` keeps the old credential, for at most a day, and marks the replacement `revokeOnActivation`; `finish_gateway_add` revokes the old credential once the replacement is admitted. Known limit: the gateway's allowed-client list is read, modified and written back as a whole. `update_allowed_clients` re-reads and retries until its own change has landed, but a concurrent writer can still drop another writer's change. The interceptor reads the registry row on every call and refuses a revoked or disabled credential regardless. The daily sweep puts the list back in line, so a dropped addition can leave a new credential refused at the gateway until then
- **Cognito app-client updates** (`cognito_user_pool_client.py`): `update_user_pool_client_preserving(cognito, user_pool_id, client_id, **changes)` changes some fields of a user-pool app client and keeps the rest. `UpdateUserPoolClient` clears every field it is not sent, so the helper reads the client and sends back each described field that is a member of the update's input shape in the client's own botocore model, then applies `changes`. A read-only field the describe returns (`ClientSecret`, the dates, `ClientType`) is never sent, and no writable field is dropped. A field the service has but the installed botocore model lacks is invisible to both calls and is cleared. The SDK's `AdminAuthFlow`, `scripts/rbac_common.py` and the federated sign-in live check use it; the template's Web UI OAuth URL Lambda cannot import `idp_common` and applies the same filter inline. Standard library only
- **API arguments** (`api_arguments.py`): the page tokens and enumerated arguments of the web UI's API operations. `encode_page_token` / `decode_page_token` carry a DynamoDB `LastEvaluatedKey` and refuse, with a plain `ValueError` (HTTP 400 at the dispatcher), a token that does not decode, that names attributes other than the queried key's, or that names another partition than the listing's; `encode_opaque_token` / `decode_opaque_token` bind another service's continuation token to the listing it came from; `validate_start_key` applies the key check to a key decoded elsewhere; `require_choice` checks a `String` argument the operation treats as an enumeration. Tokens are encoded, not signed: they bound a caller to positions within a listing they may already read, so they are for a listing whose page holds everything it read; one that filters after the read seals its token with `page_tokens`
- **Caller-safe error text** (`api_adapter.py`): `caller_safe_error_message`, `caller_safe_error_summary` and `caller_error_text`, for a resolver that reports a failure in its result rather than by raising. An unexpected exception is logged in full, with its traceback and a request id, and the result carries a generic message and that id (or, for one item among several, the AWS error code or exception class). A `ValueError`, the refusal of the caller's input, keeps its message
- **Step Functions history** (`stepfunctions_history.py`): the one rule for reading an execution history and naming the state that failed — see [Naming the state that failed](#-naming-the-state-that-failed) below

## 🗃️ Key Classes

### Document

The `Document` class is the central data structure for the entire IDP pipeline with automatic compression support for large documents:

```python
@dataclass
class Document:
    """
    Core document type that is passed through the processing pipeline.
    Each processing step enriches this object.
    
    The Document class provides comprehensive support for handling large documents
    in Step Functions workflows through automatic compression and decompression.
    """
    # Core identifiers
    id: Optional[str] = None            # Generated document ID
    input_bucket: Optional[str] = None  # S3 bucket containing the input document
    input_key: Optional[str] = None     # S3 key of the input document
    output_bucket: Optional[str] = None # S3 bucket for processing outputs
    
    # Processing state and timing
    status: Status = Status.QUEUED
    initial_event_time: Optional[str] = None
    queued_time: Optional[str] = None
    start_time: Optional[str] = None
    completion_time: Optional[str] = None
    workflow_execution_arn: Optional[str] = None
    
    # Document content details
    num_pages: int = 0
    pages: Dict[str, Page] = field(default_factory=dict)
    sections: List[Section] = field(default_factory=list)
    summary_report_uri: Optional[str] = None
    
    # Processing metadata
    metering: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)
    trace_id: Optional[str] = None
    config_version: Optional[str] = None
    evaluation_status: Optional[str] = None
    evaluation_report_uri: Optional[str] = None
    evaluation_results_uri: Optional[str] = None
    rule_validation_result: Optional[RuleValidationResult] = None
    evaluation_result: Any = None
    summarization_result: Any = None
    errors: List[str] = field(default_factory=list)
    
    # HITL metadata
    hitl_metadata: List[HitlMetadata] = field(default_factory=list)
    hitl_status: Optional[str] = None
    hitl_triggered: bool = False
    # None = "nothing to say about the review"; [] = "no sections pending".
    # See "The two review lists are Optional on purpose" below.
    hitl_sections_pending: Optional[List[str]] = None
    hitl_sections_completed: Optional[List[str]] = None
    
    # Confidence alerts
    confidence_alert_count: int = 0
    # Required fields left absent, summed over sections
    missing_required_field_count: int = 0
```

#### The two review lists are `Optional` on purpose

`hitl_sections_pending` and `hitl_sections_completed` default to `None`, unlike
every other collection on `Document`, and the default carries meaning that
`DocumentDynamoDBService.update_document` depends on:

| Value | Means | What the writer does |
|---|---|---|
| `None` | This document object has nothing to say about the review | Emits no clause; the stored attribute is left alone |
| `[]` | No sections are pending (or none completed) | Writes the empty list, clearing the stored attribute |
| `["sec-2"]` | These sections are outstanding | Writes the list |

`[]` is a fact worth persisting: it is the state a document reaches when its last
section is reviewed, and `complete_section_review` derives `all_completed` from the
**stored** list on the next review — so a stale list there is what put `HITLStatus`
back to `InProgress` on a finished document (#1214), and `HITLStatus` is what the
web UI's review queue and its per-document badges are driven by. `None` is the state
of every `Document` a pipeline step builds, since none of them touch review state,
and those steps write the **whole** document — so a writer that cannot tell the two
apart either never clears the list, which was the defect, or clears it on behalf of
callers that never meant to, which is worse because nothing reports it.

⚠️ **`[]` can only reach one of these fields by an in-process assignment.** Neither
transport into a `Document` can produce it:

| Route | An empty list arrives as |
|---|---|
| `Document.from_dict` (Step Functions payload, SQS body, a feature hook's hand-built `updatedDocument`) | `None` |
| `DocumentDynamoDBService._dynamodb_item_to_document` (a stored `[]`, the normal state of a reviewed document) | `None` |
| `Document.to_dict` (outbound) | omitted entirely |

That is what bounds the change's reach. There are exactly four sites that assign one
of these lists a literal `[]` — `complete_section_review` and the `processChanges`
resolver on `pending`, `processresults_function` and `bda_processresults_function` on
`completed` — each of them in the same process as its own `update_document` call, and
they are the only code that can clear a stored attribute. Every other caller of
`update_document` emits no clause for these two attributes, which is byte-identical
to what the old truthiness test did. Two reasons that matters beyond the fresh-model
case: a hook may spell out the whole document and include `"hitl_sections_pending":
[]` as boilerplate, which read literally would destroy a live review list; and an
unrelated whole-document write against an already-reviewed document (an abort, a
section re-grouping, an SDK rerun) would otherwise re-assert the stored `[]` and
become a lost update against a concurrent re-trigger.

Two consequences for anyone touching this:

- **Read them as `document.hitl_sections_pending or []`.** Every reader in the
  repository already does.
- **Do not change one side of that table without the others.** A writer that needs
  an empty list to survive serialization has to change `to_dict` *and* the two
  inbound coercions, and changing `to_dict` alone also changes the pipeline-hook
  payload contract documented in `docs/feature-platform.md`. The pairing is pinned by
  `test_neither_transport_can_carry_an_empty_review_list` in
  `tests/unit/dynamodb/test_service_hitl_sections_clear.py`.

### Page

The `Page` class represents individual pages within a document:

```python
@dataclass
class Page:
    """Represents a single page in a document."""
    page_id: str
    image_uri: Optional[str] = None
    raw_text_uri: Optional[str] = None
    parsed_text_uri: Optional[str] = None
    text_confidence_uri: Optional[str] = None
    classification: Optional[str] = None
    confidence: float = 0.0
    tables: List[Dict[str, Any]] = field(default_factory=list)
    forms: Dict[str, str] = field(default_factory=dict)
```

**Key URIs:**
- `image_uri`: S3 URI to the page image (JPG format)
- `raw_text_uri`: S3 URI to the raw Textract response (full JSON with all metadata)
- `parsed_text_uri`: S3 URI to the parsed text content (markdown format)
- `text_confidence_uri`: S3 URI to condensed text confidence data (optimized for assessment prompts)

### Section

The `Section` class represents a logical section of the document (typically with a consistent document class):

```python
@dataclass
class Section:
    """Represents a section of pages with the same classification."""
    section_id: str
    classification: str
    confidence: float = 1.0
    page_ids: List[str] = field(default_factory=list)
    extraction_result_uri: Optional[str] = None
    attributes: Optional[Dict[str, Any]] = None
    confidence_threshold_alerts: List[Dict[str, Any]] = field(default_factory=list)
    missing_required_fields: List[Dict[str, Any]] = field(default_factory=list)
```

### Status

The document processing status is represented by the `Status` enum:

```python
class Status(Enum):
    """Document processing status."""
    PENDING_UPLOAD = "PENDING_UPLOAD"  # Jobs API: a job before its files arrive (never a document status)
    IN_PROGRESS = "IN_PROGRESS"  # Jobs API: a job file being processed (never a document status)
    MALWARE_SCANNING = "MALWARE_SCANNING"  # Held at the ingest gate awaiting a GuardDuty verdict
    QUEUED = "QUEUED"  # Initial state
    RUNNING = "RUNNING"  # Workflow started
    PREPROCESSING = "PREPROCESSING"  # Preprocessing hook running (e.g. PII redaction)
    OCR = "OCR"  # OCR processing
    CLASSIFYING = "CLASSIFYING"  # Document classification
    EXTRACTING = "EXTRACTING"  # Information extraction
    ASSESSING = "ASSESSING"  # Confidence assessment
    POSTPROCESSING = "POSTPROCESSING"  # Post-processing
    HITL_IN_PROGRESS = "HITL_IN_PROGRESS"  # Held in a review queue
    SUMMARIZING = "SUMMARIZING"  # Document summarization
    RULE_VALIDATION_POLICY_CLASSIFICATION = "RULE_VALIDATION_POLICY_CLASSIFICATION"  # Policy classification
    RULE_VALIDATION = "RULE_VALIDATION"  # Policy rule validation
    RULE_VALIDATION_ORCHESTRATOR = "RULE_VALIDATION_ORCHESTRATOR"  # Policy rule consolidation
    EVALUATING = "EVALUATING"  # Evaluation
    COMPLETED = "COMPLETED"  # All processing completed
    FAILED = "FAILED"  # Processing failed
    ABORTED = "ABORTED"  # User cancelled
    REDACTED_SUPERSEDED = "REDACTED_SUPERSEDED"  # Original superseded by its redacted copy
    REJECTED = "REJECTED"  # A reviewer rejected the document (terminal, not success)
    QUARANTINED = "QUARANTINED"  # Malware found at the ingest gate; never processed
    MALWARE_SCAN_FAILED = "MALWARE_SCAN_FAILED"  # No malware verdict obtainable; refused (fail-closed)
```

`PENDING_UPLOAD` and `IN_PROGRESS` are members, but they are Jobs API
statuses (a job's and a job file's) and no document tracking record stores them in
`ObjectStatus`. `JOB_LEVEL_STATUSES` names those two, and `DOCUMENT_STATUS_VALUES`
is every other member's value, in enum order: the statuses a document can be
recorded with. `idp-cli delete-documents --status-filter`, `idp-cli status
--object-status` and the SDK's `batch.delete_documents(status_filter=...)` all
accept exactly that set. There is no `PROCESSING` status; a document being
processed carries its current step (`OCR`, `EXTRACTING`, ...).

```python
from idp_common.models import DOCUMENT_STATUS_VALUES

assert "EXTRACTING" in DOCUMENT_STATUS_VALUES
assert "PROCESSING" not in DOCUMENT_STATUS_VALUES
```

The malware statuses are reachable only when the `MalwareScanning` stack parameter
is not `DISABLED`. A `QUARANTINED` or `MALWARE_SCAN_FAILED` document has no pages,
no sections and no workflow execution; the verdict travels on the document's
`malware_scan_status` / `malware_scan_result` / `malware_scan_threat` /
`malware_scan_reasons` / `malware_scan_time` fields rather than as a
`ProcessingIssue`, which is a Section field and so has nowhere to attach on a
document that never reached classification. See
[malware-scanning.md](../../../docs/malware-scanning.md).

## 📦 Document Compression for Large Documents

The Document class includes automatic compression support to handle large documents that exceed Step Functions payload limits (256KB). This is essential for processing multi-page documents with extensive content.

### Compression Methods

```python
# Automatic compression when document exceeds threshold
compressed_data = document.compress(working_bucket, "processing_step")
# Returns: {"document_id": "...", "input_key": "...", "s3_uri": "...",
#           "sections": [...], "compressed": True, ...}
# The wrapper carries the document's identity (DOCUMENT_IDENTITY_FIELDS
# plus document_id).

# Restore full document from compressed data. Raises ValueError when the stored
# body names another document than the identity fields the wrapper carries; a
# wrapper written before it carried them is checked on the fields it has.
restored_document = Document.decompress(working_bucket, compressed_data)

# Handle either compressed or regular document data
document = Document.from_compressed_or_dict(data, working_bucket)
```

### Lambda Function Integration Utilities

```python
# Handle input - automatically detects and decompresses if needed
document = Document.load_document(
    event_data=event["document"], 
    working_bucket=working_bucket, 
    logger=logger
)

# Prepare output - automatically compresses if document is large
response_data = document.serialize_document(
    working_bucket=working_bucket, 
    step_name="classification", 
    logger=logger,
    size_threshold_kb=200  # Optional: custom threshold
)
```

### Key Compression Features

- **Automatic Detection**: Utility methods automatically detect compressed vs uncompressed documents
- **Size Threshold**: Configurable compression threshold (default 0KB - always compress)
- **Section Preservation**: Section IDs are preserved in compressed payloads for Step Functions Map operations
- **Profile from the wrapper**: `decompress` takes `config_version` and `config_revision` from the wrapper when it carries them, so the pipeline-hooks dispatcher can hold a run to its profile and revision whatever a hook writes into the body
- **Transparent Handling**: Lambda functions work seamlessly with both compressed and uncompressed documents
- **S3 Storage**: Compressed documents are stored in `s3://working-bucket/compressed_documents/{document_id}/`

## 🔄 Common Operations

### Document Creation

```python
# Create an empty document
document = Document(
    id="doc-123",
    input_bucket="my-input-bucket",
    input_key="documents/sample.pdf",
    output_bucket="my-output-bucket"
)

# Create from an S3 event
document = Document.from_s3_event(s3_event, output_bucket="my-output-bucket")

# Create from a dictionary
document = Document.from_dict(document_dict)

# Create from a JSON string
document = Document.from_json(document_json_string)

# Create from baseline files in S3
document = Document.from_s3(bucket="baseline-bucket", input_key="documents/sample.pdf")
```

`Document.from_s3` returns pages and sections in ID order: numeric IDs numerically
(page 10 after page 9), then any other ID by string. The evaluation's per-packet
section details follow the baseline's section order, so the same baseline gives the
same output in every process.

### Document Serialization

```python
# Convert to dictionary
document_dict = document.to_dict()

# Convert to JSON
document_json = document.to_json()
```

## 📄 Working with Sections and Pages

The document model makes it easy to work with sections and pages:

```python
# Get a specific page
page = document.pages["1"]

# Get all pages in a section
section = document.sections[0]
pages = [document.pages[page_id] for page_id in section.page_ids]

# Add a new section
document.sections.append(Section(
    section_id="new-section",
    classification="invoice",
    page_ids=["1", "2", "3"]
))

# Add a new page
document.pages["new-page"] = Page(
    page_id="new-page",
    image_uri="s3://bucket/image.jpg",
    classification="form"
)
```

## 🛠️ Building a Document from Scratch Example

```python
from idp_common.models import Document, Page, Section, Status

# Create an empty document
document = Document(
    id="invoice-123",
    input_bucket="input-bucket",
    input_key="invoices/invoice-123.pdf",
    output_bucket="output-bucket",
    status=Status.RUNNING
)

# Add pages
document.pages["1"] = Page(
    page_id="1",
    image_uri="s3://output-bucket/invoices/invoice-123.pdf/pages/1/image.jpg",
    raw_text_uri="s3://output-bucket/invoices/invoice-123.pdf/pages/1/rawText.json",
    parsed_text_uri="s3://output-bucket/invoices/invoice-123.pdf/pages/1/result.json",
    classification="invoice",
    confidence=0.98
)

document.pages["2"] = Page(
    page_id="2",
    image_uri="s3://output-bucket/invoices/invoice-123.pdf/pages/2/image.jpg",
    raw_text_uri="s3://output-bucket/invoices/invoice-123.pdf/pages/2/rawText.json",
    parsed_text_uri="s3://output-bucket/invoices/invoice-123.pdf/pages/2/result.json",
    classification="invoice",
    confidence=0.97
)

# Update number of pages
document.num_pages = len(document.pages)

# Add a section
document.sections.append(Section(
    section_id="1",
    classification="invoice",
    confidence=0.98,
    page_ids=["1", "2"],
    extraction_result_uri="s3://output-bucket/invoices/invoice-123.pdf/sections/1/result.json"
))
```

## 📊 Loading a Document for Evaluation Example

```python
from idp_common.models import Document

# Load actual document from processing results
actual_document = Document.from_dict(processed_result["document"])

# Load expected document from baseline files
expected_document = Document.from_s3(
    bucket="baseline-bucket",
    input_key=actual_document.input_key
)

# Now both documents can be compared for evaluation
```

## 🔗 Integration with Services

The document model integrates with all IDP services:

```python
from idp_common import ocr, classification, extraction, evaluation, rule_validation
from idp_common.docs_service import create_document_service

# OCR Processing
ocr_service = ocr.OcrService()
document = ocr_service.process_document(document)

# Document Classification
classification_service = classification.ClassificationService(config=config)
document = classification_service.classify_document(document)

# Field Extraction
extraction_service = extraction.ExtractionService(config=config)
document = extraction_service.process_document_section(document, section_id="1")

# Rule Validation
rule_validation_service = rule_validation.RuleValidationService(config=config)
document = rule_validation_service.validate_document(document)

# Rule Validation Orchestration
orchestrator = rule_validation.RuleValidationOrchestratorService(config=config)
document = orchestrator.consolidate_and_save(document, config=config, multiple_sections=True)

# Document Evaluation
evaluation_service = evaluation.EvaluationService(config=config)
document = evaluation_service.evaluate_document(document, expected_document)

# Document Class Discovery (generates JSON Schema for new document types)
from idp_common.discovery.classes_discovery import ClassesDiscovery
discovery = ClassesDiscovery(input_bucket="bucket", input_prefix="doc.pdf", region="us-west-2")
# With local file bytes (no S3 read):
result = discovery.discovery_classes_with_document(
    input_bucket="local", input_prefix="doc.pdf",
    file_bytes=open("doc.pdf", "rb").read(), save_to_config=False
)
schema = result["schema"]  # JSON Schema dict

# Record document state in the TrackingTable (DynamoDB)
document_service = create_document_service()
document = document_service.update_document(document)
```

## 🧯 Recording a document-level failure

`document_failure.py` is what a Lambda handler calls in the `except` block it is
about to re-raise from, so the document's own record carries the explanation. It
exists because a raise is invisible to a reader: none of the pipeline's task states
has a `Catch`, and `workflow_tracker` writes only a bare `Document` of status plus
completion time for a FAILED execution, so the pre-raise write is the only
opportunity there is.

```python
from idp_common.document_failure import (
    RULE_VALIDATION_FAILED_CODE, RULE_VALIDATION_FAILED_MESSAGE,
    RULE_VALIDATION_STAGE, SectionDiagnosis,
    persist_failed_section, persist_failed_document, summarize_errors,
)

try:
    document = service.do_work(document)
except Exception as error:
    persist_failed_section(            # one section, atomic — use inside a Map
        document_service=document_service,
        document=document,
        error=error,
        diagnosis=SectionDiagnosis(
            section_id=section_id,
            stage=RULE_VALIDATION_STAGE,
            code=RULE_VALIDATION_FAILED_CODE,
            message=RULE_VALIDATION_FAILED_MESSAGE,        # fixed template
            root_cause=summarize_errors(document.errors,   # variable text
                                        fallback=f"{type(error).__name__}: {error}"),
        ),
        section_index=section_index,
    )
    raise                              # unchanged: same type, message, traceback
```

Pick the writer by what the handler owns. `persist_failed_section` issues
`SET Sections[i] = :section`, which is what a handler running inside a `Map` needs
— concurrent iterations do not read-modify-write over each other.
`persist_failed_document` issues one whole-document `update_document`, for a handler
that already owns that write and holds every section.

### The rules it holds, and why they are here rather than at each call site

1. **The original exception propagates unchanged.** Every failure inside the persist
   is logged and swallowed, and neither function ever raises. A DynamoDB write that
   fails while trying to make an exception more visible must not surface in its
   place, or the Step Functions cause reports an unavailable table instead of the
   actual failure.
2. **Only an issue with the same `code` is replaced.** A retried document does not
   collect one issue per attempt, and a diagnosis another stage wrote — the thing a
   reader most needs alongside this one — is not deleted.
3. **A transient failure records nothing**, because the state machine is about to
   retry it and a marked section would show red for the length of the ladder (eight
   attempts at 2.5x backoff from ten seconds) and then clear. `failure_is_transient`
   is the same predicate the extraction and assessment handlers use. Of the three
   call sites this is load-bearing at exactly one — the rule-validation orchestrator,
   which re-raises the caught exception unchanged; the other two raise an exception
   they synthesise from a status check, which carries no transient verdict. The
   residual is that an exhausted ladder leaves the sections unmarked.
4. **Variable-length text goes in `root_cause`.** `ProcessingIssue.__post_init__`
   bounds that field (and every string leaf of `details`) because they share one
   DynamoDB item with a 400 KB ceiling. `message` is written to DynamoDB and is
   **not** bounded, so every `*_MESSAGE` constant here is a fixed template with no
   interpolation — a test asserts that.

### Why the diagnosis goes on a section, never on the document

The obvious alternative is to persist `document.errors`, which is what these stages
actually write. It is the wrong answer twice: `_document_to_update_expressions` has
never persisted `errors`, and `errors` is the scattered free-text signal
`ProcessingIssue` was introduced to replace.

A new document-level `ProcessingIssues` attribute is also declined, for the reason
already recorded where classification faced the same choice
(`ClassificationService._record_unclassified_page_issues`): `ProcessingIssues` is
a **Section** field in the API schema, so a document-level issue bumps
`ProcessingIssueCount` — which the document list does read — and then has no text to
show behind the badge. Giving it text means a new DynamoDB attribute, a resolver
shaping it, a schema type and a UI surface.

So each call site names the section or sections the failure belongs to, and travels
the path that is already persisted and already rendered. Where a diagnosis is
genuinely document-scope and no section can be named, it is left in the exception
and the log rather than attributed to a section by guess — `processresults_function`
does exactly that with `document.errors`, and a test pins it.

⚠️ **Which write you pick decides whether the document list's badge moves.**
`ProcessingIssueCount` is written by `update_document` and **not** by
`update_document_section`, so a failure recorded through `persist_failed_section`
shows on the Sections panel but can leave the list badge at its previous value.
Neither list resolver recovers it — both return the stored value (the GSI resolver
through `TypeDateIndexV2`'s projection), and neither returns `Sections` to derive
from. This is not an oversight to patch at that writer: it does
not read the item, the per-section handler has already narrowed `document.sections`
to its own section (so a local count would be 1 and would clobber a larger correct
one), and ten sections are being written concurrently. Correcting it needs an atomic
increment, which is not idempotent across an eight-attempt retry ladder, and it would
have to cover `extraction_failed` too.

### Adding a new failure code

The codes meaning "the stage raised" are declared in `FAILURE_CODES` here and in
`EXTRACTION_FAILED_CODE` in `extraction/failure.py` (which extraction also writes,
without raising, for a section a content filter blocked; the section still has no
trustworthy result, which is what **Failed** means to a reader). The UI renders those as
**Failed** and every other error-severity code as **Incomplete**, from a hand-written
literal in `src/ui/src/components/common/processing-issues-utils.ts`. That is a
different language, so nothing about adding a code here would make it appear there —
`scripts/tests/test_failure_code_ui_parity.py` fails when the two disagree in either
direction. Add the code to the `ProcessingIssue` docstring's inventory too.

## 🐢 Lazy submodule loading, and where `mock.patch` goes wrong

`idp_common/__init__.py` loads every submodule through `__getattr__`, so `import
idp_common` costs the standard library and nothing else. That is what lets a Lambda
install `idp_common[core]` without dragging in the `[all]` dependency set — nothing
imports Strands, pypdfium2 or the Textract parser until something asks for it.
`tests/unit/test_lazy_submodule_loading.py` measures that in a fresh interpreter, which
is the only place it can be measured: by the time a test suite is running, half the
library is imported.

The loader defers to `importlib`, which means to `sys.modules`. It deliberately keeps no
cache of its own: a second cache beside `sys.modules` can hold a **different object for
the same name**, and `unittest.mock.patch` resolves its target through `sys.modules`, so
a patch applied to one copy is invisible to code holding the other (#1159).

⚠️ **Removing that cache does not make patching safe, and the difference is worth
understanding before writing a test.** The duplication that prompted #1159 is created
outside this package: `coverage` imports each `--cov=<module>` target inside a
`sys_modules_saved()` block and then deletes every `sys.modules` entry that import
added, while the module objects survive as attributes of their parent packages. Any
later import of such a name re-executes the file and yields a second object. Nothing in
`__init__.py` can prevent that.

**So patch at the point of use, and check how the consumer reached the name** — the two
cases need different targets and the wrong one fails silently, as a mock that records
zero calls:

| How the consumer imports it | Patch target |
|---|---|
| Module-level `from idp_common import s3`, then `s3.write_content(...)` | `idp_common.<consumer module>.s3.write_content` — the consumer's own captured object |
| Function-local `from idp_common.image import f` inside the method | `idp_common.image.f` — the name is resolved from `sys.modules` at call time |

## 🧭 Naming the state that failed

`stepfunctions_history.py` answers one question about a Step Functions execution
history — which state the terminal failure is attributable to — and it exists because
four callers answered it separately and each got it wrong in its own way.

```python
from idp_common.stepfunctions_history import failing_state, terminal_failure

state = failing_state(events)          # events in either direction; None if unknowable
failure = terminal_failure(events)     # + the error text; None if nothing failed
```

The four are the error-analyzer agent tool, the CodeBuild deployment harness, the
monitoring timeline (`idp_common.monitoring.stepfunctions_service`) and the web UI's
execution viewer. Two of them reported a `Catch` handler instead of the state that failed
(#1139, #1168); two reported the **first** failure in the history instead of the one the
execution ended on (#1185).

**Why the last failure and not the first.** The unified workflow retries throttles,
service exceptions and timeouts in many places, so a failed execution routinely carries a
`TaskFailed` it went on to survive. Taking the earliest one names a state that succeeded
and an error nobody needs to act on. Note the shape of a `Retry`: it re-runs the **task**,
not the state, so the history holds one `TaskStateEntered` for that state and the retried
attempt appears as another schedule/start pair beneath it.

**Why "the last state entered before the failure" is the wrong answer.** A `Catch` that
routes to a `Fail` state enters that handler *before* the terminal `ExecutionFailed`
arrives, and `FailStateEntered` is a real `HistoryEventType` that matches a
`StateEntered` suffix like any other transition. So the history reads:

```
TaskStateEntered:  Extraction      <- the state that actually failed
TaskFailed
FailStateEntered:  <handler>
ExecutionFailed
```

Both the chronological spelling ("the last state entered") and the reverse-order one
("the first state entered we see") name the handler, and both read as obviously right.
The rule that works keeps the two sources apart: the **state** comes from the last
task-level failure, the **error text** from the terminal event. Nine of this workflow's
states route a caught failure to a `Fail` state, so this is the ordinary case, not an
edge one.

Two things to know before relying on the answer:

- It returns `None` rather than a placeholder when the window holds no state transition
  older than the failure. Callers render their own "unknown", because a confident wrong
  state name costs more than an admitted gap — it sends a reader to the wrong log group.
  `failing_state_is_resolvable(events, more_pages=...)` is the matching stop condition
  for a caller paging backwards from the failure, and it deliberately refuses to call an
  execution-level failure resolved while pages remain: the handler's own transition
  would otherwise satisfy it.
- Attribution here infers causality from **adjacency**, so inside a concurrent `Map` or
  `Parallel` — whose branches share one history and therefore interleave — it can name a
  sibling branch's state. Walking `previousEventId` is the exact fix, and the UI's
  execution resolver now does it; this module still uses adjacency, because its callers
  report one state name for the whole execution rather than per-instance status. Such a
  walk has to start from an **outcome** event: a `TaskStateEntered` precedes its own
  `TaskScheduled`, so walking back from a state transition reaches the *previous* state's
  events — and it has to be a walk rather than one hop, since a failure event names
  `TaskStarted`, which names `TaskScheduled`, which names the transition.
- One failure event needs no inference at all: `EvaluationFailed` carries the state name
  in its own detail, and `state` is a *required* member of that shape, so where the event
  exists the name is always there. It is believed over adjacency.

**The failure vocabulary is a rule about capability, not a list of spellings.** An event
type can carry a failure exactly when its own detail shape declares both `error` and
`cause`; sixteen of the `HistoryEventType` values do, and fifteen of those are treated as
failures. The rule everyone writes first — "the name ends in `Failed`, `TimedOut` or
`Aborted`" — additionally admits nine container and transition events that carry no error
text whatsoever (`MapStateFailed`, `ParallelStateFailed`, `MapIterationFailed`,
`TaskStateAborted` and five more). Each of those reports only that something inside it
failed, and that something is itself in the vocabulary and arrives earlier, so admitting
them would move attribution outward from the state that failed to the state containing it.
`ExecutionAborted` is the one capable type deliberately held out: an abort is an
externally requested stop that `describe_execution` reports as a status, so an execution
cancelled while healthy reports no failure rather than one naming whichever state it
happened to be in — a confident wrong answer, which costs more than an admitted gap. On an
execution aborted *after* a genuine failure the exclusion changes the state named not at
all; the task-level event is matched on its own account either way.
The classification is asserted against the bundled service model for every member of the
enum, so a type the service adds later has to be placed rather than defaulting into or out
of the vocabulary.

The module imports nothing outside the standard library, deliberately — the CodeBuild
deployment harness (`scripts/sdlc/codebuild_deployment.py`) is one of its callers and
cannot afford `strands`, which the error-analyzer agent tool pulls in. That is also why
the vocabulary is spelled out as a literal here and the derivation from the model lives in
the tests.

### Failures inside a Distributed Map

A document of more sections than the unified workflow's inline threshold runs its section
loops as Distributed Maps, and every sharded section runs its shards as one. A
Distributed Map's iterations are child executions with histories of their own, so the
failing step is in a child, and the document's history holds only the Map state, its
`MapRunStarted` event and `MapRunFailed`. Read the child with the same module:

```python
from idp_common.stepfunctions_history import child_executions, failed_child

failure = failed_child(sfn_client, events)
children = child_executions(sfn_client, events, statuses=None, with_history=False)
```

- `failed_child(client, events, *, max_pages=None, depth=2)` follows only the Map Run
  the failure ended in (`terminal_map_run_arn`), lists one failed or timed-out child of
  it, reads its history, and descends while that child's own failure is a Map Run's.
  It returns the child (`mapRunArn`, `executionArn`, `name`, `status`, `depth`,
  `parent`, `events`) plus `failure`, which is `terminal_failure` of its history, or
  `None`. A Map Run the workflow retried and recovered from is not followed, because
  it still lists the child that failed before the retry.
- `child_executions(client, events, *, statuses=("FAILED", "TIMED_OUT"), with_history=True, depth=2, limit=None, max_pages=None)`
  lists the children of every Map Run in `events` (`statuses=None` for all) and,
  with `with_history`, reads their histories and their own Map Runs.
- `map_run_arns`, `list_map_run_children` and `execution_events` are the parts:
  the Map Run ARNs a history records, one Map Run's children (paginated
  `ListExecutions(mapRunArn=...)`), and one execution's history (paginated
  `GetExecutionHistory`, oldest first).

The module builds no client: pass a Step Functions client. The caller needs
`states:ListExecutions` on the Map Runs and `states:GetExecutionHistory` on the child
executions (`execution:<state machine>/<label>:<id>`). An INLINE Map writes no
`MapRunStarted`, so a history without one costs no call.

## 🧹 Selecting documents to delete

`delete_documents.py` deletes customer data irreversibly, so its two selectors —
`get_documents_by_batch(table, batch_id)` and `get_documents_by_pattern(table, pattern)`
— are held to two rules that are easy to lose in a refactor.

**A selector matches by path segment, not by substring.** `batch-1` selects
`batch-1/a.pdf` and not `batch-10/b.pdf`; the purge of a document's outputs covers
`invoice.pdf` and everything under `invoice.pdf/`, not `invoice.pdf.bak/`. A caller who
wants a broad match asks for it with `get_documents_by_pattern`, where the breadth is
visible in the argument. The predicates are named functions (`_is_in_batch`,
`_is_document_output`) for that reason: a selector in front of an irreversible operation
is worth reading on its own.

**An empty result means "nothing matched", and a failure raises.** Both selectors return
`List[str]`, which has no room to report a failure, and an empty list is the ordinary
answer for an empty batch — so a handler that returned `[]` on error reported a failure
as a successful no-op: `delete_documents([])` answers `success=True, deleted_count=0`.
So:

- A selector that is not a string raises `TypeError`, and an empty string raises
  `ValueError`, both before any scan is issued. `None` is the shape this arrives in —
  `batch_id=record.get("id")` where the id is absent — and the empty string is refused
  because neither reading of it ("everything", "nothing") is what a caller meant. Use
  `pattern="*"` to select every document.
- A `status_filter` that is not in `DOCUMENT_STATUS_VALUES` raises `ValueError`
  before any scan is issued. No document record carries any other value (there is no
  `PROCESSING`, and `PENDING_UPLOAD` is a Jobs API status), so the scan would select
  nothing and the delete would report success. The SDK makes the same check first and
  raises its own `IDPConfigurationError`.
- A scan failure propagates. Nothing is caught, and that is per exception class rather
  than an omission: every shape DynamoDB declares for `Scan` is an operational fault
  (three throttles, a missing table, a server error, all `ClientError`), the client-side
  family is `BotoCoreError`, and both shipped callers turn an empty selection into a
  reported success. Propagating cannot widen a delete, since a raise selects nothing.
- A record's document key is read from its partition key (`PK = "doc#<key>"`), not
  from its `ObjectKey` attribute. `PK` is the table's hash key, declared as a string,
  so every record DynamoDB returns has one, and it is the identity the deleter
  addresses. `ObjectKey` has no type guarantee — one written as a DynamoDB `N` arrives
  as a `Decimal`, and a `NULL` or missing one arrives as `None` or not at all — so a
  selector that read it either raised on such a record, failing the whole delete
  (#2165), or skipped it, returning a **partial** list. Reading `PK`, the record is
  selected on the same terms as every other, and one `WARNING` counts and names the
  selected records whose `ObjectKey` could not be read. `ObjectKey` is the
  fallback only when `PK` is not a string; a string `PK` without the `doc#` prefix, or a
  record with no usable key at all, raises `TypeError`, because its membership is
  unknown. This scan cannot return either from a real table.
- A document is selected once. Each output-version run adds a `run#<id>` record under
  the document's `PK`, so the scan sees a document once per run plus once for the
  document record, and the selectors de-duplicate the keys, keeping first-seen order.
- `status_filter` is matched exactly against the document record's `ObjectStatus`, the
  attribute `DocumentDynamoDBService` writes the status to (#2189). Run records carry
  no status, so they never select a document for a status its document record does not
  have. The filter is evaluated by DynamoDB during the scan, so a value no document
  holds selects nothing rather than raising.

Callers need not add their own handling to stay safe, but should expect to see these:
`idp_sdk`'s `batch.delete_documents()` re-raises as `IDPProcessingError` and
`idp-cli delete-documents` prints the cause and exits 1.

## 🧹 Reporting a delete that did not finish

The same rule the selectors follow now holds inside the cleanup itself: **a value that
means "there was nothing there" cannot also mean "the call failed".**
`_query_shard_for_object_key` returns `[]` for a shard holding no entry for the document,
`_try_exact_list_deletion` returns `False` for a key that was not there, and
`delete_single_document` records `False` as `list_entries: False` **with no error** — so a
throttled shard query used to be reported as a completed delete while the row stayed in
the document list, with nothing anywhere saying so.

- **A fault in the list-entry cleanup propagates** to `delete_single_document`, which
  records it in `errors` and answers `success=False`. The three fallback strategies swallow
  nothing except a `ValueError` from `calculate_shard`: an unparseable `QueuedTime` is a
  property of the record, cannot be got past by retrying, and must not abort the rest of
  the document's cleanup.
- **A throttle is retried before it becomes a failure.** `_call_with_retry` wraps every
  DynamoDB and S3 call on this path: four attempts, exponential backoff from 0.2 s capped
  at 2 s, no further attempt started once `RETRY_MAX_ELAPSED_SECONDS` of retrying is
  spent, and the final attempt's exception raised unchanged so a caller can still read
  the error code. Read that budget precisely: it gates attempt *starts*, so what the
  ladder adds is the budget **plus at most one more attempt** — and under sustained
  throttling with a bare client in botocore's `legacy` mode, whose own ladder spends 25 s
  inside the first attempt, this layer contributes one attempt and no sleeps. Its value there is that it
  stops rather than multiplies. Which faults are worth another attempt comes from botocore's own
  `ThrottledRetryableChecker` and `TransientRetryableChecker` rather than a list written
  here — throttles, 5xx and connection failures are retried; `ValidationException`,
  `AccessDeniedException` and `ResourceNotFoundException` are not.
- ⚠️ **The retry is deliberately small, because it is not the only one.** A client built
  as `boto3.resource("dynamodb")` with no `Config` runs botocore's default retry mode,
  which is `legacy` (10 DynamoDB attempts, 25.5 s of backoff) before botocore 1.44.0 and
  `standard` (4 attempts, plus a per-client retry quota) from 1.44.0 — so the two layers
  multiply either way. This one lives in
  the module rather than at each caller's client construction for one reason: the module
  is handed a `Table` and cannot configure the client underneath it, and a ladder here
  cannot be bypassed by a new caller that forgets to pass a `Config`.
- **The document record is kept when list-entry cleanup failed.** Every list-entry
  strategy is reached through that record's `QueuedTime`, so deleting it after a failed
  cleanup left the orphaned row unreachable — the retry the reported failure asks for
  found no metadata, ran no strategy, and answered `success=True` with the row still
  listed. An S3 failure does not hold the record back; only a list-entry failure does.
- ⚠️ **The record is kept when cleanup *raises*, which is narrower than "whenever a row
  is left behind".** The three strategies can also simply find nothing — a row more than
  one shard away, a `QueuedTime` differing from the one the row was written under, or the
  swallowed `ValueError` path — and that is `list_entries: False` with no error, so the
  record is deleted and the row becomes unreachable exactly as before. That case is
  unchanged by this and is not reported as a failure.
- ⚠️ **A failed delete leaves the document visible with its content already gone.** The
  kept `doc#` record is what the UI's document list reads (`ItemType="document"` on
  `TypeDateIndex`), while the input object and the output versions are deleted earlier in
  the same attempt — so the row remains and opens a document whose bytes are no longer
  there. That is the honest state for a delete that did not finish, and re-running the
  delete is what clears it, but it is worth knowing before reading the list.
- **Retrying a delete is safe, and the residual is in the reporting.** `DeleteItem` here
  carries no condition expression, so re-issuing it cannot delete twice or corrupt
  anything; what a retry can lose is the *evidence*, since a row removed by an attempt
  whose response was lost returns no `ALL_OLD` attributes and reads as "there was nothing
  to delete". That understates the cleanup and never overstates it.

## 📝 Best Practices

1. **Always use the Document.load_document() method** to handle input data in Lambda functions
2. **Always use document.serialize_document()** to prepare output data
3. **Keep the Document model as the central data structure** across all processing steps
4. **Store large data in S3** and reference by URI in the Document model
5. **Use Section objects** to group related pages by document type
