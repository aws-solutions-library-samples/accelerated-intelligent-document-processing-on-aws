# Data Flows

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 3.11 |
| **Last Updated** | 2026-12-25 |
| **Applies to release** | v0.7.1 |
| **Classification** | Internal |

> **v3.0 update.** All UI flows were rewritten: AppSync GraphQL + subscriptions
> are replaced by the API Gateway REST dispatcher (`POST /op/{field}`) with
> polling for status, and a Lambda Function URL for chat streaming. The A2I
> human-review flow is replaced by the built-in review portal. New flows added
> for the preprocessing/PII hook, the Feature Platform UI bundle, and the
> Jobs API.

> **Sources.** The flows below are taken from `template.yaml`, the nested stacks,
> `patterns/unified/statemachine/workflow.asl.json`, the queue sender and queue
> processor, the chat stream processor, the review-queue and bulk-review modules,
> the MCP interceptor and handler, `idp_common.decision_model` and the Terraform
> deployment code in `lib/idp_sdk`. They include the optional malware gate at
> ingest (§2.1), decision models (§2.2), both human-review paths, bulk review and
> the finalize execution (§2.4), the Inbox and the review status object as an
> outbound interface (§2.6), the MCP server (§4.4), the Terraform deployment
> route (§5.3), the Workflows preview (`nested/workflows`, `EnableWorkflows=true`;
> §5.4), extension installs on a Terraform host and the extension Terraform
> runner (`feature-platform/main-stack-extensions`, §5.5), host values in
> Parameter Store across host updates (`idp_feature_sdk.host_values`,
> `idp_sdk._core.host_value_drift`; §5.6), the client values `idp-cli` and the SDK
> read from the same path (`idp_sdk._core.stack_info`; §5, §5.6), section search
> (§2.2, §4.2) and the section Distributed Maps for large documents (§2.2). In-flight fixes are cited by issue
> number and marked **pending**; nothing marked pending is a control today.

## 1. Overview

This document describes the primary data flows through the GenAI IDP Accelerator, identifying where data crosses trust boundaries, undergoes transformation, and is persisted. Each flow is analyzed for security-relevant characteristics.

## 2. Document Processing Flow (Core Pipeline)

### 2.1 Document Ingestion

```mermaid
sequenceDiagram
    participant User as User / System
    participant S3 as S3 Input Bucket
    participant EB as EventBridge
    participant QS as Queue Sender Lambda
    participant SQS as SQS Queue
    participant QP as Queue Processor Lambda
    participant DDB as DynamoDB
    participant SFN as Step Functions

    User->>S3: Upload document (S3 PutObject / presigned URL)
    S3->>EB: Object created event
    EB->>QS: Trigger Lambda
    QS->>DDB: Create document tracking record (profile and revision resolved)
    opt MalwareScanning on
        QS->>DDB: Status MALWARE_SCANNING (not enqueued)
        Note over QS: GuardDuty verdict arrives via EventBridge
        QS->>DDB: THREATS_FOUND -> QUARANTINED, unscannable -> MALWARE_SCAN_FAILED (no workflow)
    end
    opt TenantIsolationMode=Strict
        QS->>DDB: Read tenant declarations (ConfigurationTable)
        Note over QS: Key's tenant must own the resolved profile, else FAILED;<br/>read failure raises (retried, alarmed); re-checked after a malware hold
    end
    QS->>SQS: Enqueue document reference
    SQS->>QP: Dequeue message
    QP->>DDB: Conditional counter increment (admission control)
    QP->>SFN: Start execution (deterministic name, document reference, config)
```

**Data in transit**: Document bytes (S3 upload), S3 object key references (SQS messages), configuration JSON (Step Functions input).

**Trust boundary crossings**:
- TB1→TB2: User uploads document over HTTPS
- TB3 internal: S3 → EventBridge → Lambda → SQS → Lambda → Step Functions

**Security controls**:
- S3 bucket policy restricts upload access; a bucket policy denies any request where `aws:SecureTransport` is false
- SQS encryption at rest with the stack's **KMS customer-managed key** (`KmsMasterKeyId: CustomerManagedEncryptionKey` on every queue and DLQ) — not SSE-SQS
- Step Functions input validated by Queue Processor Lambda
- Under `TenantIsolationMode=Strict`, `queue_sender.enforce_tenant_boundary` refuses a document whose key and resolved profile belong to different tenants, and fails closed when the declarations cannot be read (`TenantIsolationLookupFailedAlarm`); a tenant uploader may also write through a per-tenant S3 Access Point, which the Input bucket policy delegates to (TEN.T01, TEN.T02, TEN.T05)
- With `EnableWorkflows=true` the queue sender does not process objects under `workflow-intake/` (they start workflow cases) or under `workflow-records/` (JSON records that lookup steps read); a case's `run_profile` step submits documents under `workflows/`, which are processed and malware-gated like any upload (WF.T06)
- A document waiting for its malware-scan verdict can be aborted; a later clean verdict does not start it, and a threat verdict still quarantines it (PM.T09)
- **Admission control** bounds concurrent processing (below)

**Admission control, in detail.** This is the control that prevents an upload
burst from becoming unbounded Step Functions and Bedrock spend, so it is worth
stating precisely rather than as "a counter". A slot is taken with a DynamoDB
`ADD active_count :inc` under a `ConditionExpression` of `active_count < :max`,
so admission is decided atomically and a conditional-check failure — not a
comparison in Lambda memory — is what rejects work over the limit. Around that
core: `reconcile_counter` corrects drift against the real number of running
executions under its own conditional write; drift is emitted as a CloudWatch
metric, so a leaked slot becomes visible rather than silently eroding capacity;
`check_circuit_breaker` can stop admission entirely; SQS visibility is extended
during a downstream outage rather than letting messages expire; and
`execution_name_for` derives the Step Functions execution name deterministically
from the input key and message id, so a redelivered SQS message cannot start a
second execution for the same document. The failure mode to model here is a
**leaked slot** (capacity lost until reconciliation) rather than over-admission.
See SDK.T04.

### 2.1a Preprocessing Hook (runs first, both modes)

```mermaid
sequenceDiagram
    participant SFN as Step Functions
    participant Disp as Pipeline Hooks Dispatcher
    participant Hook as Preprocessing Hook Lambda
    participant Bedrock as Amazon Bedrock
    participant S3In as S3 Input Bucket

    SFN->>Disp: Preprocessing step (before BDA/pipeline routing)
    Disp->>Hook: Invoke with source document reference
    Note over Hook: Document status shows PREPROCESSING
    Hook->>S3In: Read source document
    Hook->>Bedrock: (PII feature) detect PII in document
    Bedrock-->>Hook: PII spans
    Hook->>S3In: Write redacted copy "(REDACTED)" + config-version tag
    Hook-->>Disp: {halt: true|false}
    alt halt = true
        Disp-->>SFN: End execution (replacement document re-enters pipeline)
    else halt = false
        Disp-->>SFN: Continue to routing
    end
```

**Security-relevant characteristics**:
- The hook runs **before** any classification/extraction model sees the document, which is the point of the PII feature — but the **detection call itself sends the un-redacted document to Bedrock** (TB3→TB4). This is an accepted, documented residual exposure (see PII.T01).
- Writing the redacted copy back to the *input* bucket creates a re-entrancy risk; a marker + guard prevents redaction loops (PII.T02).
- `onError: fail` is terminal **here**: a failed preprocessing hook stops the execution rather than falling through to processing the un-redacted original (a fail-**closed** design; see PII.T03). At this hook point any error is caught to `PreprocessingHookFailed`; at the other six, `HookFatalError` — what `onError: fail` raises — is caught first and routed to a terminal failure state, and other errors reach the point's policy step, which fails the document when a hook there declares `onError: fail`, or when that check itself cannot complete, and otherwise continues (HOOK.T07, closed by issue #919).
- For a document held by a review queue, this hook runs again in the finalize execution (§2.4).

**Trust boundary crossings**: TB3→TB6 (hook is customer/feature-managed), TB3→TB4 (PII detection call).

### 2.2 Pipeline Mode Processing

```mermaid
sequenceDiagram
    participant SFN as Step Functions
    participant OCR as OCR Lambda
    participant Textract as Amazon Textract
    participant Class as Classification Lambda
    participant Extract as Extraction Lambda
    participant Bedrock as Bedrock (Anthropic/Nova)
    participant Mantle as Bedrock Mantle (OpenAI GPT-5.x)
    participant Decider as Decision model Lambda (GENAIIDP-*, TB6)
    participant S3 as S3 Output Bucket

    SFN->>OCR: Invoke with document reference
    OCR->>Textract: DetectDocumentText / AnalyzeDocument (TABLES+LAYOUT)
    Textract-->>OCR: OCR results (text, layout, tables, confidence, geometry)
    OCR->>S3: Store OCR output + pageData.json

    SFN->>Class: Invoke with OCR text
    alt section_classification.method: decision_model (split-then-classify)
        Class->>Decider: lambda:InvokeFunction GENAIIDP-* (page images + class descriptions, one choice question per section)
        Decider-->>Class: Probability per class
    else LLM
        Class->>Bedrock: Prompt with document text + class definitions
        Bedrock-->>Class: Classification result
    end
    Class->>S3: Store classification output

    SFN->>Extract: Invoke with OCR text + classification
    alt model is OpenAI GPT-5.x
        Extract->>Mantle: Responses API prompt (document text)
        Mantle-->>Extract: Structured data
    else Anthropic / Nova
        Extract->>Bedrock: Converse prompt with extraction schema
        Bedrock-->>Extract: Structured data + per-field confidence (integrated)
    end
    Extract->>Extract: Ground geometry against pageData.json (ocr_only)
    opt extraction.confidence.method: decision_model (mode: separate)
        Extract->>Decider: One request per page: page image + a yes/no question per extracted value
        Decider-->>Extract: Probabilities (a value's confidence is its highest across pages)
    end
    Extract->>S3: Store extraction output + explainability_info
```

**Data transformation**: Raw document → OCR text/layout → classified document type → structured JSON extraction with per-field confidence and bounding boxes.

> **v0.6 change.** Confidence and bounding-box geometry are now **outputs of
> extraction** (`confidence.mode: integrated`), not a separate Assessment
> stage; the standalone Assessment step auto-skips. The former `Assess`
> participant is retained only for `confidence.mode: separate`.

**Sensitive data exposure**: Full document text is sent to Textract and to the configured model endpoint. Where the configured model is an OpenAI GPT-5.x variant, that text goes to the `bedrock-mantle` OpenAI Responses API — a **different model family within TB4** than the Anthropic/Nova default. Deployments with data-residency or model-vendor constraints must account for this (see PM.T08). A `global.` model id routes the request to any commercial Region, and some models (Claude Sonnet 5.6 and Opus 5.6) have no EU or Canada geography profile, so the model a profile selects decides where inference runs (PM.T11). With `ocr.backend: textract-insights` each page goes to a stack-scoped Amazon Textract Insights project instead of Textract's synchronous API. A step whose model is `LambdaHook` sends its request, with images and documents by S3 reference, to the customer's `GENAIIDP-*` function instead of Bedrock (§8.1). Extracted PII/sensitive data flows through Lambda memory and is written to S3.

**Decision models.** When a configuration selects a decision model, page images
(by default; at most `max_pages` per section) and the configuration's class
descriptions or extraction questions go to a Lambda function the customer deploys,
named `GENAIIDP-*`, and its answer becomes the section's class or a value's
confidence. `idp_common.decision_model.invoker` refuses a function name without the
prefix, and the classification, extraction (including the advanced-extraction
shard runtime) and assessment functions hold `lambda:InvokeFunction` on
`GENAIIDP-*` only, asserted by `scripts/tests/test_decision_model_invoke_grants.py`.
What the function does with the images, and where it runs its model, is outside
this stack. A refused or failed call fails the section; it is never converted into
an LLM call, so a decision model that is down is an availability failure rather
than a silent change of model.

**Section vectors (v0.7.1).** With `SectionVectorSearch=ENABLED` and
`classification.section_vectors.enabled` on the profile, the classification
function sends each section's first page images to Cohere Embed v4 on Bedrock and
writes the vectors, with the document key, its profile and page ids as metadata,
to the stack's S3 Vectors index (on the stack key). A reprocess replaces only the
keys the previous run wrote, the document delete path removes them, and a daily
sweep removes those of documents past their tracking row's expiry. The Analytics
agent reads them (§4.2).

**Few-shot example images** are read only from the Configuration bucket (v0.7.1):
an example image path in another bucket, a whole-bucket path or a local path
outside `ROOT_DIR` is skipped with a warning, so a profile cannot direct a
processing function to read another bucket its role can reach.

**Large documents (v0.7.1).** A document of more than 30 sections runs its
extraction and assessment loop (`ProcessSectionsDistributed`) and its
policy-rule-validation loop (`ValidatePolicyRulesBySectionDistributed`) as
Distributed Maps: each section is a child execution of the same state machine,
started with the document execution's ARN and input, and the section results are
written to the working bucket under `map_results/` and read back by the assembly
step. The child carries the same post-extraction hook (`PostChildExtractionHook`),
with the same terminal routing for `onError: fail` (HOOK.T07). The state machine's
role starts executions of itself only (the grant the shard Map already used), and
the multipart-upload actions it holds for the result objects name the
`map_results/` prefix only. A document of 30 sections or
fewer keeps the inline loops.

**Trust boundary crossings**:
- TB3→TB4: Lambda sends document text to Textract and Bedrock (Anthropic/Nova **or** OpenAI via mantle), and, for section search, page images to the embedding model
- TB3→TB6: page images to a decision model, when configured

### 2.3 Blueprint Mode Processing (Bedrock Data Automation or Textract Insights)

```mermaid
sequenceDiagram
    participant SFN as Step Functions
    participant BDALambda as BDA Lambda
    participant BDA as Bedrock Data Automation
    participant S3 as S3 Output Bucket

    SFN->>BDALambda: Invoke with document reference
    BDALambda->>BDA: Submit document for processing (S3 URI)
    BDA-->>BDALambda: Processing results (classification + extraction)
    BDALambda->>BDALambda: Map BDA output → standard format
    BDALambda->>S3: Store normalized output
```

**Data transformation**: Raw document → BDA-processed results → normalized to standard pipeline output format.

The diagram shows Bedrock Data Automation, the default `blueprint_service`; with
`blueprint_service: textract-insights` the same step submits the document to the
profile's Amazon Textract Insights project and reads its result the same way. When
the job outlasts `BDACallbackTimeoutSeconds`, `DescribeDataAutomationTimeoutStep`
asks the service for the job's status with read-only grants and fails the document
naming the service's error. A profile that selects Blueprint mode with no linked
project runs in Pipeline mode and records a warning on the document when it has
Pipeline-mode prompts to fall back to; one without them fails before OCR with
`BlueprintProjectNotLinkedError` (v0.7.1). A blueprint sync or cleanup refuses a
profile name that does not exist, and the orphaned-blueprint cleanup deletes only
blueprints of a project the configuration table records as the stack's own (BDA.T03).

**Trust boundary crossings**:
- TB3→TB4: Lambda provides S3 URI to the blueprint service, which reads the document directly from S3

### 2.4 Shared Processing Tail

```mermaid
sequenceDiagram
    participant SFN as Step Functions
    participant HITL as HITL Check Lambda
    participant DDB as DynamoDB
    participant Reviewer as Reviewer (Web UI portal)
    participant RV as Rule Validation Lambda
    participant Bedrock as Amazon Bedrock
    participant PRVHook as Post-Rule-Validation Hook
    participant Sum as Summarization Lambda
    participant Eval as Evaluation Lambda
    participant S3 as S3 Output Bucket
    participant Report as Reporting Lambda

    SFN->>HITL: Check review routing (ProcessResults set review_hold / review_outcome)
    alt Review queue holds the document (HITL on, Default queue enabled)
        HITL->>DDB: Status HITL_IN_PROGRESS; execution ends (SUCCEEDED)
        Note over Reviewer: Eligible Annotator (or Admin) claims, drafts, completes or rejects
        Reviewer->>DDB: Item -> FINALIZING with single-use finalize token
        Reviewer->>SFN: Resolver sends document to DocumentQueue; queue processor starts the finalize execution
        Note over SFN: Finalize run re-enters at preprocessing; drafts copied over results (complete) or status REJECTED (rejected)
    else Legacy HITL triggered
        HITL->>DDB: Mark sections PENDING_REVIEW; workflow continues
        Note over Reviewer: Decoupled — Reviewer claims and saves corrections out-of-band (completeSectionReview)
    end

    SFN->>RV: Validate extracted data against rules
    RV->>Bedrock: Optional AI-assisted rule evaluation
    RV-->>SFN: Validation results
    SFN->>PRVHook: Dispatch postRuleValidation hook (incl. skip paths)

    SFN->>Sum: Generate document summary
    Sum->>Bedrock: Summarization prompt
    Sum-->>SFN: Summary text

    SFN->>Eval: Compare results to ground truth (if available)
    Eval->>S3: Store evaluation report

    SFN->>Report: Save metering/reporting data
    Report->>S3: Write Parquet file to reporting bucket
    Report->>DDB: Update document record; snapshot immutable run version
```

> **Two review paths, neither using Amazon A2I or SageMaker.** Human review is
> built into the Web UI. **Review queues** (v0.6.13) hold a document whose
> configuration enables HITL while the Default queue is enabled: the first
> execution ends `HITL_IN_PROGRESS`, nothing that produces final output runs on
> unreviewed data, and a second (finalize) execution — started by the
> review-queues resolver through `DocumentQueue` and named from a single-use
> token — applies the reviewer's drafts or ends the document `REJECTED`. The
> second execution starts from the step its run plan names (Apply Review Changes,
> or, in Pipeline mode, extraction for the sections the review added, re-paged or
> left without a result), so `preprocessing`, `postOcr` and `postClassification`
> run in the first execution only, `postRuleValidation` runs in both, `postExtraction`
> runs again for re-extracted sections, and summarization, evaluation and the
> post-review hooks run in the finalize execution only; a rejected document's second
> execution only records `REJECTED` (HOOK.T04). Queue operations admit `Admin`,
> `Reviewer` and `Annotator` — an Annotator works the queues that list them as
> eligible, and a Reviewer every Production queue — with supervision `Admin` only
> (HITL.T02). The **legacy** flow
> marks sections pending while the workflow continues, and is reviewed through
> `claimReview`, `completeSectionReview` and `skipAllSectionsReview` under
> `Admin` and `Reviewer`, with `Annotator` also admitted to `claimReview`,
> `completeSectionReview` and `releaseReview` for test-set documents in their
> `allowedTestSets` only; `completeSectionReview` refuses a finished production
> review and a non-Admin who does not own the review, and those operations refuse a
> document a queue manages.
>
> **Bulk review** (`bulk_review_resolver`, `Admin`/`Reviewer`) skips many pending
> reviews at once, with a required reason, or sends finished production documents
> to the Default queue (`sendToReview`). Each document is checked against the
> caller's `allowedConfigVersions` by its own profile, and a by-profile request is
> refused outright for a profile outside it. Large requests are paged by
> `BulkReviewWorkerFunction` from `BulkReviewJobQueue`; with **Resubmit for
> downstream processing** (on by default) a skipped document is sent back through
> `DocumentQueue`, so summarization, evaluation and the post-processing hook run on
> results no one reviewed. The worker reads the requester's groups before each page
> and stops the job (`role_revoked`) once they no longer hold the role it was
> submitted with (v0.7.1).

### 2.5 Document Version Snapshot

```mermaid
sequenceDiagram
    participant Report as Reporting / Finalize Lambda
    participant S3 as S3 Output Bucket (versioned)
    participant DDB as DynamoDB Document Table

    Report->>S3: Read final result objects
    Report->>DDB: create_document_run: manifest of pinned S3 versionIds
    Note over DDB: Immutable run record (manifest URI, file and page counts,<br/>profile and revision, metering, report URIs, alerts)
    Report->>DDB: Retain for DataRetentionInDays
```

**Security-relevant characteristics**: Re-processing no longer overwrites prior
results — each run is retained as an immutable snapshot addressed by pinned S3
object versions. This **increases data retention surface**: deleted-then-
reprocessed content remains readable through version history until retention
expires. `deleteDocumentVersion` is Admin-only; `listDocumentVersions`,
`getDocumentVersion` and `compareDocumentVersions` require an assigned group and
check the document's profile against the caller's `allowedConfigVersions`. Version
bytes are fetched via `getFilePresignedUrl` with an explicit `versionId`, under the
same document scope (UI.T06).

### 2.6 Inbox and the Review Status Object

```mermaid
sequenceDiagram
    participant WT as WorkflowTracker / review-queues resolver
    participant Cog as Cognito (ListUsersInGroup)
    participant NT as NotificationsTable
    participant Out as Output bucket
    participant Bus as Default EventBridge bus
    participant UI as Recipient's browser
    participant NR as Notifications resolver

    WT->>Cog: Expand group recipients at post time
    WT->>NT: One row per recipient (assignment, release, take-over, reminder, items waiting)
    WT->>Out: Write <document>/review/status.json (in_review, then complete, rejected or not_reviewed, last)
    Out-->>Bus: Every Output-bucket object event (consumed in the stack only by the workflows stack's DocumentResultRule)
    UI->>NR: listInboxMessages / mark / delete (POST /op/{field})
    NR->>NT: Query the caller's own partition (key from verified claims)
    NR-->>UI: Messages; body rendered as sanitized markdown, link only as an in-app route
```

**Security-relevant characteristics**:
- No API operation posts a message; content comes only from platform code, and the
  recipient key is derived from verified claims, so no Inbox operation takes a user
  argument.
- Group addressing is expanded when the message is posted, so membership is read
  from Cognito at that moment; the "items waiting" announcement is addressed to the
  whole `Annotator` and `Admin` groups rather than to a queue's eligible Annotators
  (HITL.T03).
- `status.json` carries the review result, reason, reviewer's email and review
  note (which may hold personal data), any questionnaire results, and the routing
  reason (which can hold extracted values). It is readable through the scope-checked
  object reads by an Admin, Reviewer or Annotator whose scope covers the document,
  and refused to an Author or Viewer, as are reviewers' saved drafts (v0.7.1). Skip review publishes
  it as `not_reviewed`; withdrawal deletes it. The Output bucket's EventBridge
  configuration has no per-prefix filter, so every object key in that bucket reaches
  the account's default bus, where with `EnableWorkflows=true` the workflows stack
  consumes run manifests, `review/status.json` and `cases/` objects.

**Trust boundary crossings**: TB3 internal (Cognito read, DynamoDB, S3, EventBridge);
TB3→TB1 (messages to the browser).

## 3. Web UI Data Flows

### 3.1 Authentication + API Request Flow

```mermaid
sequenceDiagram
    participant Browser as Browser
    participant Host as CloudFront OR API Gateway S3 proxy
    participant Cognito as Cognito User Pool
    participant WAF as WAFv2 (optional)
    participant APIGW as API Gateway REST
    participant Disp as HTTP API Dispatcher Lambda
    participant Resolver as Resolver Lambda

    Browser->>Host: Load SPA (React app)
    Host-->>Browser: Static assets from S3 UI bucket
    Browser->>Cognito: Authenticate (username/password or SSO)
    Cognito-->>Browser: JWT tokens (ID, Access, Refresh)

    Browser->>WAF: POST /op/{field} + Bearer JWT
    WAF->>APIGW: (allow-listed IP only; default Block)
    APIGW->>APIGW: Cognito authorizer: AUTHENTICATE only (401 if invalid)
    APIGW->>Disp: Proxy event (verified claims + Authorization header)
    Disp->>Disp: Build identity from verified claims + identity.idToken; refuse an asserted identity (403); group floor (403)
    Disp->>Disp: Validate arguments vs schema-derived spec (400 on bad shape)
    Disp->>Resolver: Invoke mapped resolver
    Resolver->>Resolver: Check cognito:groups -> PermissionError = 403
    Resolver->>Resolver: Check allowedConfigVersions scope -> deny, or rows filtered
    Resolver-->>Browser: Result
```

**Critical control note**: the Cognito authorizer performs **no group
evaluation** — it only proves the token is valid. It could not do more: there is
a single authorized route (`POST /op/{field}`), so there is nothing
per-operation for a gateway-level policy to attach to. Every group and scope
decision therefore lives in the code behind the dispatcher. A resolver that
omits its check ships an operation that *looks* protected in `schema.graphql`
but is open to any authenticated user (AUTH.T08). This is why the automated
authorization harness (`make api-test` / `make api-test-static`) is a **primary**
control rather than a nice-to-have.

**The dispatcher denies by default.** `authz.py` refuses any field with no entry
in the generated `api_rbac_manifest.json` before routing, and enforces each
declared operation's group list; `ddb_direct._REQUIRED_GROUPS` additionally gates
the in-process handlers. That floor decides only which groups may call an
operation: the per-object checks — scope, ownership, review-queue eligibility —
are inside the resolvers and are opt-in per resolver. The 403 mapping still keys
partly on error-message prefixes, so a reworded bare `Exception` becomes a 500,
which now answers a generic `InternalError` with a request id. See AUTH.T16.
Every resolver event carries the caller's raw validated ID token as
`identity.idToken`, which a custom resolver that logs its whole event would log, and
an invocation that brings its own `identity` is not taken as the caller.

Two mechanical details are load-bearing when reading resolver code: the REST
authorizer places claims at `requestContext.authorizer.claims` and flattens
`cognito:groups` into a comma-joined string, which
`idp_common.api_adapter._coerce_groups` (the parser in
`idp_common.cognito_groups`) restores to a list before any group comparison; and the REST API's CloudFormation logical id is `HttpApi` although
its type is `AWS::ApiGateway::RestApi`.

**Trust boundary crossings**: TB1→TB2 (browser to CloudFront/Cognito), TB2→TB3 (JWT to API Gateway → dispatcher → resolvers).

### 3.2 Status Update Flow (polling — replaces subscriptions)

```mermaid
sequenceDiagram
    participant Browser as Browser
    participant APIGW as API Gateway REST
    participant Resolver as Resolver Lambda
    participant DDB as DynamoDB

    loop Polling interval while documents in flight
        Browser->>APIGW: POST /op/listDocuments (+ JWT)
        APIGW->>Resolver: Dispatch
        Resolver->>DDB: Query tracking table
        DDB-->>Resolver: Current statuses
        Resolver-->>Browser: Document list + statuses
    end
```

**Security note**: AppSync real-time subscriptions are gone. Status freshness is
now bounded by the poll interval, and each poll is a fully re-authorized
request — removing the class of threat where a long-lived subscription outlives
the authorization decision that established it. The trade-off is request volume;
the template sets no stage-level throttling, so the account's API Gateway limits and
the optional WAF are what bound it. Paged listings return sealed page tokens, bound
to the operation, the verified caller and the listing, and accepted for one hour
(`idp_common.page_tokens`).

### 3.3 Configuration Management Flow

```mermaid
sequenceDiagram
    participant Browser as Browser
    participant APIGW as API Gateway REST
    participant Disp as Dispatcher
    participant Lambda as Config Resolver Lambda
    participant Users as DynamoDB Users Table
    participant S3 as S3 Config Bucket
    participant DDB as DynamoDB Config Table

    Browser->>APIGW: POST /op/updateConfiguration (+ JWT)
    APIGW->>Disp: Authenticated event
    Disp->>Lambda: Dispatch
    Lambda->>Lambda: Enforce Admin/Author group
    Lambda->>Users: Query allowedConfigVersions for caller
    Note over Lambda,Users: Resolver role MUST have UsersTable<br/>Query/GetItem or the request is DENIED (AUTH.T07)
    Lambda->>Lambda: Validate config schema + migrate v0.5->v0.6
    Lambda->>S3: Write config YAML
    Lambda->>DDB: Update config version record
    Lambda-->>Browser: Confirmation
```

**Security note**: Writing `default` or a stack-managed profile is Admin-only on every route, and an Author creates a profile only under a name their own scope already covers (an unscoped Author any new name, a scoped Author a name one of their patterns matches), so a create widens no one's access; the profile a copy reads (`copyOf`) is scope-checked too. Within a profile an Author may edit, the settings that decide what a step invokes or which safety policy applies are Admin-only (v0.7.1): a non-Admin save or revision restore that changes the `routing`, `hitl`, `malware_scanning`, `model_routing`, `preprocessing`, `postprocessing` or `value_protection` section, a step's `postHook` list, or any field naming a function or resource a step invokes (`model_lambda_hook_arn`, a decision model's `endpoint`, any other `arn` or `*_arn`) is refused with 403 naming the settings (`idp_common.config.admin_settings`, from which the served schema also marks them read-only), while a copy keeps what it copied. A web UI save that sets or changes a LambdaHook or `lambda` decision-model function to a name without the `GENAIIDP-` prefix is refused for an Admin too, and a bare LambdaHook name or `name:alias` must carry the prefix as a full ARN already had to. `setActiveVersion` refuses the names the configuration table reserves for its own records. Configuration includes model IDs, prompts, extraction schemas, and processing parameters. Malicious configuration could influence all subsequent document processing (PM.T06). On this flow the config-version scope lookup **fails closed**: a missing IAM grant, an unwired UsersTable or a claims set carrying no `email` all refuse the request rather than reading as "this caller has no restriction". An *empty page* — no UsersTable row for the caller — still means unrestricted, which is the opt-in-scoping default. One shared implementation is used by every REST consumer, with `scripts/tests/test_scope_lookup_fail_closed.py` gating key provenance and failure handling across the class; AUTH.T07 records what that gate does not cover, including the one module it discovers and suppresses.

### 3.4 Document Upload Flow (UI)

```mermaid
sequenceDiagram
    participant Browser as Browser
    participant APIGW as API Gateway REST
    participant Lambda as Upload Resolver Lambda
    participant S3 as S3 Input Bucket

    Browser->>APIGW: POST /op/uploadDocument (+ JWT)
    APIGW->>Lambda: Dispatch
    Lambda->>Lambda: Enforce Admin/Author group
    Lambda->>S3: Generate presigned PUT URL (short expiry)
    Lambda-->>Browser: Presigned URL
    Browser->>S3: Direct upload via presigned URL (HTTPS)
```

**Security note**: `uploadDocument` and `uploadSampleDocument` check the caller's
scope on the profile the upload will resolve to (AUTH.T07). Since v0.7.1 they also
refuse a profile or revision that does not exist, an upload over an existing
document while it is in a review queue or outside the caller's scope, and a revision
other than the profile's published one unless the caller could restore that
revision (an Author for a profile they can edit, an Admin for `default` or a
stack-managed profile); reprocessing applies the same revision rule.

### 3.5 Web UI Hosting Modes

```mermaid
flowchart LR
    subgraph Mode1[WebUIHosting=CloudFront default]
        B1[Browser] --> CF[CloudFront + OAC] --> S3A[S3 UI Bucket]
        CF -.ResponseHeadersPolicy.-> B1
    end
    subgraph Mode2[WebUIHosting=APIGateway]
        B2[Browser] --> AG["API Gateway GET / and /proxy+<br/>AuthorizationType: NONE"] --> S3B[S3 UI Bucket]
        AG -.security headers set per-method.-> B2
    end
```

**Security note**: In `APIGateway` hosting mode there is **no CloudFront**, so
the CloudFront `ResponseHeadersPolicy` does not apply; the SPA document and
asset responses, and their 4xx/5xx error responses, set
`Content-Security-Policy`, `X-Content-Type-Options`, `Strict-Transport-Security`,
`X-Frame-Options`, and `Referrer-Policy` per-method instead. The two modes send
the same content security policy (`SecurityHeadersPolicy` in `template.yaml`, the
`WebUiSecurity` mapping in `nested/api-resolvers/template.yaml`, held equal by
`scripts/tests/test_csp_policies_in_sync.py`) apart from `frame-ancestors`, which
is `'self'` with CloudFront and `'none'` with API Gateway to match each mode's
`X-Frame-Options`. The policy is `default-src 'self'` with explicit sources for
images, frames, styles, fonts, media, workers and connections (AWS service and
Cognito hostnames only for `connect-src`); `script-src` is `'self'` only (the
Monaco editor is served from the same origin), with neither `'unsafe-inline'` nor `'unsafe-eval'`, so inline
script and string evaluation do not run, while `style-src` keeps `'unsafe-inline'`
(UI.T01, UI.T07). The two SPA GET routes are
`AuthorizationType: NONE` (the SPA shell and hashed assets are not secrets; auth
happens inside the app against `/op`), but the PRIVATE endpoint policy and the
optional WAF WebACL still gate them.

In both modes the bucket holds the web UI built once when the release is published:
the stack's `WebUIDeployment` custom resource copies the published bundle in and
writes `runtime-config.json` from the stack's values (pool ids, API and streaming
URLs, Region), which the UI fetches before it starts. No stack builds the UI. Hashed
assets and the Monaco editor's files under `monaco/<version>/` are served immutable
and `index.html` and `runtime-config.json` with `no-cache`; under API Gateway hosting `GET /api` redirects to `/api/index.html`
(UI.T04, UI.T05).

### 3.6 Tenant Grants (`TenantGrantSource`, v0.6.14)

```mermaid
sequenceDiagram
    participant IdP as External IdP
    participant Cog as Cognito User Pool
    participant Trig as Pre-token trigger
    participant Cfg as ConfigurationTable (tenant index)
    participant Users as UsersTable
    participant Ent as Entitlement system / Admin
    participant UM as user_management or SDK

    alt TenantGrantSource=IdpClaim
        IdP->>Cog: Fresh federated sign-in (group / role claim)
        Cog->>Trig: TokenGeneration event
        Trig->>Cog: AdminGetUser (linked to configured provider?)
        Trig->>Cfg: GetItem TenantIndex#__index (skipped for an Admin)
        Trig->>Users: Write one tenant's pattern or the deny marker
        Note over Trig,Cog: Write failure raises: the sign-in fails
    else TenantGrantSource=Api
        Ent->>UM: setUserTenant (Admin) or SDK with IAM credentials
        UM->>Cfg: Read tenant declarations
        UM->>Users: Write one tenant's pattern or the deny marker
    end
```

**Trust boundary crossings**: the identity provider's claim (outside every boundary
in this model) crosses TB2 into TB3 as an authorization input, and under `Api` an
external entitlement system writes it. Either way the source, not an Admin, now
decides tenancy (TEN.T03). Under `IdpClaim` the trigger holds UsersTable write and
a CMK grant that it holds in no other mode (TEN.T04). An Admin cannot edit a scope
under either source, and Admins are never granted a tenant.

## 4. Agent & Chat Data Flows

### 4.1 Companion Chat Flow

There are **two transports** for chat, and they differ in their authorization
properties. This matters: the streaming transport is a separate internet-facing
endpoint that does not traverse the REST dispatcher.

**(a) Streaming transport — Lambda Function URL (the UI's default path)**

```mermaid
sequenceDiagram
    participant Browser as Browser
    participant IdPool as Cognito Identity Pool
    participant FURL as Lambda Function URL (AuthType=AWS_IAM)
    participant Proc as Chat Stream Processor (LWA/FastAPI)
    participant DDB as DynamoDB Chat tables
    participant Bedrock as Amazon Bedrock
    participant Tools as Agent Tools (Athena, MCP, etc.)

    Browser->>IdPool: Exchange Cognito JWT for temp AWS credentials
    IdPool-->>Browser: SigV4 credentials (CognitoAuthorizedRole)
    Browser->>FURL: POST /chat/agent or /chat/document (SigV4-signed, ID token in x-idp-id-token)
    FURL->>FURL: IAM authZ: lambda:InvokeFunctionUrl on caller role
    FURL->>Proc: Invoke (RESPONSE_STREAM)
    Proc->>Proc: Verify ID token (key set, issuer, client, token_use, expiry); 401 without one
    Proc->>Proc: Group check from verified claims (403)
    Proc->>DDB: Claim or check session owner in ChatSessionOwnersTable (403 for another user's)
    Proc->>DDB: Load session memory keyed on the verified sub
    Proc->>Bedrock: Invoke model with context + tools

    loop Tool Use
        Bedrock-->>Proc: Tool call request
        Proc->>Tools: Execute tool (Athena query, MCP call, etc.)
        Tools-->>Proc: Tool result
        Proc->>Bedrock: Continue with tool result
    end

    Bedrock-->>Proc: Token deltas
    Proc-->>Browser: SSE frames (text/event-stream), streamed
    Proc->>DDB: Persist chat turn (attributed to the verified caller)
```

**Security-relevant characteristics of the streaming transport**:

| Property | Status |
|---|---|
| Network exposure | Public Function URL (no CloudFront/WAF/VPC in front) |
| Authentication | SigV4 via `AuthType=AWS_IAM` — unauthenticated callers rejected by Lambda |
| Authorization granularity | `lambda:InvokeFunctionUrl` and `lambda:InvokeFunction` on the chat function, granted to the shared `CognitoAuthorizedRole` and nothing narrower — the role is common to **all five RBAC groups** (`Admin`, `Author`, `Reviewer`, `Annotator`, `Viewer`), so the IAM gate cannot distinguish Admin from Reviewer |
| Group (RBAC) enforcement | **Enforced from the verified ID token** before the stream opens: Admin/Author/Viewer on `/chat/agent` (Admin-only under tenant isolation), any assigned group on `/chat/document` |
| Session ownership | **Enforced.** The route registers the session id to the caller's verified `sub` in `ChatSessionOwnersTable`, or answers 403 when another user owns it; the agent processor checks again and keys memory on the `sub` (CHAT.T03) |
| Caller identity available | **Verified.** The browser sends its Cognito ID token in `x-idp-id-token`; the endpoint verifies it against the user pool's key set and answers 401 without it. Nothing identity-like is read from the request body (CHAT.T06) |
| CORS | `AllowOrigins: "*"`, `AllowCredentials: false` (safe: SigV4 in headers, no cookies) |
| Covered by `make api-test` | Cells exist (`run_chat_session_idor_suite` in `scripts/api_security_cases.py`); they report only when the suite runs against a deployment |
| Covered by the WAF / stage throttling | **No** — the WebACL is associated with the REST API stage; Lambda concurrency is the bound here |

See CHAT.T03 (streaming-path authorization) and CHAT.T06 (caller identity) for the
full analysis.

Chat with Document follows the document's profile on both transports: with
`chat.enabled: false` a turn is refused, a profile that cannot be read refuses the
turn rather than using defaults, and with `chat.model: LambdaHook` every turn goes to
the profile's `GENAIIDP-*` function rather than to Bedrock. While the active profile
is hook-only (`model_routing.require_lambda_hook`) the agent chat is refused, with
HTTP 503 when the setting cannot be read (HOOK.T11).

Since v0.7.1 both transports refuse a Chat-with-Document turn on a document the
caller may not read before the turn is accepted, with the 403 `getDocument` gives
(outside their configuration-profile scope, or a Test Studio run's document for a
role without Test Studio, and for a Viewer or Reviewer a key no document is tracked
under), and the processor checks again. On the REST route a `sendChatDocumentMessage` carrying a processor method
(`assistant_*`) and a user identity is refused unless the owner registry already
records that user as the session's owner, and never creates an owner record. Both
routes take an optional `locale`, which only selects the language of the agents'
prompts and is ignored unless it exactly matches one of the UI's translated
languages.

**(b) Non-streaming transport — REST resolver (fallback; GovCloud without streaming)**

```mermaid
sequenceDiagram
    participant Browser as Browser
    participant APIGW as API Gateway REST
    participant Resolver as agent_chat / send_chat_document resolver
    participant DDB as DynamoDB Chat tables
    participant Proc as Chat Processor Lambda

    Browser->>APIGW: POST /op/sendAgentChatMessage (+ JWT)
    APIGW->>Resolver: Dispatch
    Resolver->>Resolver: Enforce group (Admin/Author/Viewer)
    Resolver->>DDB: Claim/verify session ownerSub == caller sub
    Note over Resolver: Mismatch -> "Unauthorized: session belongs to another user"
    Resolver->>Proc: Invoke processor (persistUserMessage=false)
    Resolver-->>Browser: Ack; UI polls for the final answer
```

**Trust boundary crossings**:
- TB1→TB3: User message via the Function URL (SigV4) **or** the REST API (JWT)
- TB3→TB4: Conversation context sent to Bedrock
- TB3→TB5: Analytics queries to Athena
- TB3→TB6: MCP tool calls to customer-managed agents, only in a conversation that enabled External MCP agents and holds no Analytics or Error Analyzer results

### 4.2 Agent Analysis Flow

```mermaid
sequenceDiagram
    participant Lambda as Agent Processor Lambda
    participant Bedrock as Orchestrator (Bedrock)
    participant Analytics as Analytics Agent
    participant Athena as Amazon Athena
    participant AgentCore as Bedrock AgentCore
    participant MCP as MCP Agents

    Lambda->>Bedrock: User query + tools
    Bedrock-->>Lambda: Route to analytics agent
    Lambda->>Analytics: Execute analytics query
    Analytics->>Athena: SQL query over processed data
    Athena-->>Analytics: Query results
    Analytics->>AgentCore: Execute Python visualization code
    AgentCore-->>Analytics: Generated chart/analysis
    Analytics-->>Lambda: Analysis result
```

**Security note**: Natural language → SQL translation creates SQL injection risk; the Analytics agent's queries return only rows in the signed-in user's configuration scope, and a query that cannot be limited is refused (AGT.T05); for a role without Test Studio they also leave out rows whose key's first folder has a Test Studio run id's shape, which covers a run since deleted (v0.7.1). The agent's Python runs in an AgentCore Code Interpreter session and executes AI-generated code: before it runs, a check on its text limits it to listed modules and literal file names in the working directory, and every call first installs a guard in the session's Python process that refuses processes, sockets and name resolution, native code, reads of `/proc`, `/sys` and `/dev`, and writes outside the working and temporary directories; code does not run if the guard cannot be installed, and the session is stopped when the answer ends (AGT.T02). With section search on, the agent's `search_document_sections` tool queries the stack's S3 Vectors index filtered to the caller's literal profile names, checks every hit against its tracking row's profile and the Test Studio rule, drops a hit it refuses or whose document no longer exists, and refuses a turn with no recorded caller. Both dialogs that call `submitAgentQuery` may pass a `locale`, which the orchestrator passes to the Analytics and Error Analyzer agents only.

### 4.3 External MCP Agents (outbound, from chat)

```mermaid
sequenceDiagram
    participant Agent as Agent Lambda
    participant Bedrock as Amazon Bedrock
    participant MCPLambda as MCP Gateway Lambda
    participant ExtService as External Service / API

    Agent->>Bedrock: Prompt with MCP tool definitions
    Bedrock-->>Agent: Tool call (MCP tool)
    Agent->>MCPLambda: Invoke MCP Lambda with tool parameters
    MCPLambda->>ExtService: Call external API / service
    ExtService-->>MCPLambda: Response
    MCPLambda-->>Agent: Tool result
```

**Trust boundary crossings**: TB3→TB6→External. MCP agents can call external services, introducing data exfiltration and injection risks. External MCP agents are off unless a conversation enables them ("Enable External MCP agents", or `enableExternalMcpAgents: true`), and neither opt-in agent is used once Analytics or Error Analyzer results are in the conversation, so a conversation holding query results over every document is not offered to an external tool.

### 4.4 MCP Server Flow (external clients into the stack, `EnableMCP=true`)

```mermaid
sequenceDiagram
    participant Client as MCP client (Amazon Quick, MCP Connector, ...)
    participant Cog as Cognito User Pool
    participant GW as AgentCore Gateway (JWT authorizer)
    participant Int as MCP identity interceptor Lambda
    participant Reg as McpCredentialsTable / UsersTable
    participant SM as Secrets Manager (caller-signing key)
    participant H as MCP handler Lambda
    participant Data as Tracking table / S3 / reporting

    Client->>Cog: Authorization code (user) or client_credentials (service credential)
    Cog-->>Client: Access token
    Client->>GW: tools/list or tools/call (+ Bearer access token)
    GW->>GW: Validate token; client id must be on the allow-list
    GW->>Int: Request interception (headers passed)
    Int->>Reg: User: AdminGetUser + allowedConfigVersions; service: registry row (role, profiles, write tools, expiry)
    Int->>Int: authorize_tool; drop any client-sent _caller
    Int->>SM: Signing key (cached per container)
    Int-->>GW: Arguments + HMAC-signed _caller bound to the gateway request id
    GW->>H: Invoke tool
    H->>H: verify_caller (refuse without a valid block); authorize_tool again
    H->>Data: Read or start work within the caller's scope
    H-->>GW: Result (+ provenance field naming document-derived text)
    GW->>Int: Response interception (tools/list filtered to callable tools)
    Int-->>Client: Response
```

**Security-relevant characteristics**:
- MCP tools act as the principal behind the token, with that principal's role and
  configuration scope: `process`/`reprocess` Admin or Author, `status`/`get_results`
  Admin, Author, Reviewer or Viewer, `lookup_documents` Admin, Author or Viewer,
  filtered by scope, `search` Admin, Author or Viewer and only for an unscoped
  caller, `review_results` Admin only and only for an unscoped caller. Annotator
  reaches no tool. `process` from an S3 location reads with the handler's own role,
  so it is limited to unscoped callers. For a Viewer or Reviewer `get_results` and
  `status` leave out or refuse a Test Studio run's documents; `reprocess` returns
  the documents it queued, and `status` by `document_ids` refuses the whole request
  when one named document is one the caller may not read (v0.7.1).
- Service credentials are created, narrowed, rotated with overlap and revoked by an
  Admin on the MCP Configuration page (`mcp_credential_manager`, Admin-only
  operations); each has its own Cognito app client, its secret is shown once and
  stored in Secrets Manager, and the gateway's allowed-client list follows the
  registry. A daily schedule revokes expired credentials; switching MCP off,
  deleting the stack or downgrading revokes every one.
- The stack-created client (`MCPConnectorClient`) appears as "Default
  (stack-created)" and starts disabled under `TenantIsolationMode=Strict` or an
  external `TenantGrantSource`. Both stack-created clients' IDs and secrets are
  read from Secrets Manager (`MCPConnectorClientSecretArn`, `MCPClientSecretArn`),
  not from stack outputs.
- Results carrying document text carry a `provenance` field; it informs the
  client's model and constrains nothing in this stack (MCP.T03).
- Not behind the WAF, and not reached by the REST dispatcher; `make api-test`
  drives it through `scripts/api_rbac_mcp.py` on a stack where MCP is enabled.

**Trust boundary crossings**: TB1→TB2 (token to the gateway), TB2→TB3
(interceptor and handler), TB3→TB1 (document results to an external client and
its model). See MCP.T01–T06.

## 5. SDK/CLI Data Flow

```mermaid
sequenceDiagram
    participant CLI as SDK/CLI Client
    participant AWS as AWS APIs (IAM credentials)
    participant S3 as S3 Buckets
    participant Resolver as API resolver Lambdas
    participant DDB as Tracking / configuration tables

    CLI->>AWS: Operator's AWS credentials (boto3 chain)
    CLI->>S3: Upload documents / read results
    CLI->>Resolver: lambda:InvokeFunction (identity: null)
    CLI->>DDB: Read tracking and configuration records
    loop Monitor
        CLI->>DDB: Poll document status
    end
```

**Security note**: The SDK and CLI act with the operator's own AWS credentials. They call AWS APIs directly and invoke API resolver Lambdas directly with an event carrying no `identity`, which those resolvers treat as an IAM-authorized service call, so the Cognito group and configuration-scope checks for signed-in users do not apply and IAM is the control (SDK.T01, SDK.T02). The agents in `idp-cli chat` and the SDK chat run as the operator. Only commands that must act as a user, such as `idp-cli tenancy verify`, sign in through Cognito.

**How the SDK finds the deployment (v0.7.1).** `idp-cli` and the SDK's `StackInfo` read the host's client values under `/idp/<StackName>/` (§5.6) with `ssm:GetParameters` when every value a command needs is published there, and otherwise read the stack through CloudFormation, whole, never a mix of the two. So for those commands the Parameter Store values decide which state machine, queue, tables and functions the operator's credentials act on. The test runner is found with `DescribeStackResource` on the API resolver stack rather than by listing the account's functions. The SDK binds each stack's table, bucket, Region, retention period and External MCP Agents secret per call (`idp_common.deployment_env`) instead of setting them in the process environment, so one process working with two stacks cannot have a call read or write the other's.

### 5.1 Jobs API Flow (machine-to-machine, `EnableJobsApi=true`)

```mermaid
sequenceDiagram
    participant M2M as Machine Client
    participant ApiPool as Cognito ApiUserPool (separate pool)
    participant VPCe as VPC Endpoint
    participant JobsAPI as API Gateway PRIVATE /jobs
    participant Handler as Api Handler Lambda
    participant S3 as S3 Input Bucket

    M2M->>ApiPool: client_credentials grant (client id + secret)
    ApiPool-->>M2M: Access token with scope idp-api/jobs.read|jobs.write
    M2M->>VPCe: POST /jobs (+ Bearer token)
    VPCe->>JobsAPI: Resource policy: deny unless aws:SourceVpce matches
    JobsAPI->>JobsAPI: Cognito authorizer validates token
    JobsAPI->>Handler: Dispatch
    Handler->>S3: Submit document(s) for processing
```

**Security-relevant characteristics**:
- Uses a **separate Cognito user pool** (`ApiUserPool`) from the Web UI pool — so Jobs API clients are *not* subject to the five-group RBAC model at all. Authorization is by OAuth **scope** (`jobs.read` / `jobs.write`), not Cognito group.
- The client has a **static secret** (`GenerateSecret: true`); there are no per-document or per-config-version restrictions on what a `jobs.write` client may submit.
- Endpoint is `PRIVATE` with a resource policy denying any request whose `aws:SourceVpce` doesn't match the supplied endpoint — so exposure is VPC-scoped, not internet-scoped.
- **Not covered** by `make api-test` (which targets the UI `/op` route). The Jobs API stack test (`make stacktest-jobsapi`, and the weekly variant probe) calls the API from inside the VPC with a client-credentials token and asserts the no-token refusal, the creating client's own read and the fixed error body; no test presents a single-scope or second-client token (JOB.T02).

See [JOB.T01–T03](../feature-threats/jobs-api.md).

### 5.2 Feature Platform / Extension Install + Load Flow

```mermaid
sequenceDiagram
    participant Admin as Admin
    participant SSM as Parameter Store /idp/host/*
    participant CFN as CloudFormation
    participant FeatStack as Feature Stack (own template)
    participant Art as Release artifacts (images/ layout)
    participant ECR as Extension's own ECR repository
    participant Reg as host-fp-register-feature
    participant Deployer as Feature ui-deployer
    participant WebUIB as S3 Web UI Bucket
    participant Host as Host SPA (browser)
    participant APIGW as API Gateway REST

    Admin->>SSM: idp-feature-cli deploy reads ContractVersion (ssm:GetParameter)
    Admin->>CFN: Deploy feature stack (console, idp-feature-cli, optional --role-arn)
    CFN->>SSM: Resolve host values (ssm:GetParameters, HostValueSource=ssm)
    CFN->>FeatStack: Create feature resources
    FeatStack->>Art: ImageBootstrap reads the release manifest (SHA-256 pinned) and image blobs
    FeatStack->>ECR: Copy this extension's images, then create functions by digest
    FeatStack->>Reg: Custom resource invokes the host install function by fixed name
    Reg->>Reg: Record registration (hostValues, artifact, deployer)
    FeatStack->>Deployer: Run ui-deployer
    Deployer->>WebUIB: Write features/<id>/v<ver>/ui-bundle.js (Cache-Control 300)
    Note over Deployer,WebUIB: Scoped write: only its own prefix

    Host->>APIGW: POST /op/listInstalledFeatures (any authenticated user)
    APIGW-->>Host: Feature registry incl. uiBundlePath
    Host->>Host: createElement('script') src=./<path>/ui-bundle.js (relative to index.html)
    WebUIB-->>Host: Bundle bytes (SAME ORIGIN as host SPA)
    Host->>Host: Bundle calls IdpFeatures.register(); gets React,<br/>Cloudscape, amplify, IdpFeatureHost.generateClient
    Host->>APIGW: Feature-initiated API calls using the USER'S session
```

**Trust boundary crossings**: TB6→TB1. This is the sharpest boundary crossing
added since v2.0: the feature's JavaScript executes **in the host SPA's origin**,
inside the authenticated user's session, with a host-provided API client. It is
**not** sandboxed (no iframe, no CSP isolation — the content security policy of
both hosting modes admits same-origin script, and the bundle is same-origin). Installing a feature grants it the effective
privilege of every user who loads the UI. Install is Admin-gated and the
ui-deployer's S3 write is prefix-scoped, but there is **no integrity check**
(no SRI hash, no signature) on the bundle at load time: `FeatureLoader` appends
a `<script>` whose `src` is `./<feature>/ui-bundle.js`, relative to `index.html`
so that it resolves under `/` (CloudFront) and `/api/` (API Gateway hosting),
with `crossOrigin` set and **no `integrity` attribute**, so nothing binds the
bytes reviewed at install time to the bytes the browser executes later. The
controls that do apply are the bucket's write permissions and the install-time
decision to trust the feature.

**Install-time crossings.** The install reads the host's values from Parameter
Store as two principals: the identity running `idp-feature-cli deploy`
(`ContractVersion`, before anything is created; it stops rather than falling back
to the exports) and the principal CloudFormation creates the stack as (the
`--role-arn` service role, or the caller). The extension's image bootstrap copies
its images from the release's published layout, named by a manifest key and
SHA-256 stamped into the template, into the extension's own ECR repository before
any function that pulls one exists; its role reaches only that repository, the
release's `images/` prefix and its own stack. Registration is a direct invoke of
`<host>-fp-register-feature` (and `-register-feature-hooks`,
`-apply-feature-config-preset`) by fixed name; an `unregisterFeature` naming an
older version than the registered one deletes nothing. On an upgrade the
extension's own neutraliser, ordered last, keeps the replaced release's custom
resources from unregistering it. An extension's backend HTTP API logs one line per
request, never a body, to a log group of its own on the host's key (v0.7.1).

**Marketplace simulator (optional, v0.7.1).** With
`FeaturePlatformSimulatorControlEndpoint` and
`FeaturePlatformSimulatorControlFunctionArn` set, the Feature Platform resolver
SigV4-signs its Unsubscribe call to that `AWS_IAM` function URL, holding
`lambda:InvokeFunctionUrl` and `lambda:InvokeFunction` on that one function only, and
`idp-feature-cli` signs its simulator calls for the endpoint the host publishes.
Left empty, the default, the calls stay unsigned as before.

See [FEAT.T01–T04 and FEAT.T06](../feature-threats/feature-platform.md); host values
are §5.6 and FEAT.T08.

### 5.3 Terraform Deployment Flow (experimental)

```mermaid
sequenceDiagram
    participant Op as Operator (idp-cli deploy --terraform, or own root config)
    participant Art as S3 artifact bucket (templates + module zip + sha256 + pointer)
    participant Dir as Working directory (main.tf, tfvars, state)
    participant TF as terraform / tofu
    participant AWS as AWS APIs (hashicorp/aws provider)
    participant Bridge as Custom-resource bridge Lambda + bucket
    participant Label as Label stack (CloudFormation, optional)
    participant SDK as idp-cli / SDK (later calls)

    Op->>Art: Read pointer + module zip (signed, retried unsigned on refusal; sha256 checked against the pointer)
    Op->>Dir: Extract the checked module to .idp-module/; write main.tf (local source), terraform.tfvars, idp-cli-parameters.json (owner-only)
    Op->>TF: init (no download: the module is local) + plan
    TF-->>Op: Plan
    Op->>Op: Refuse delete/replace of a stateful or retained resource unless --terraform-allow-replace-stateful
    Op->>TF: apply (deploying credentials, or --terraform-assume-role-arn)
    TF->>AWS: Create roles (PermissionsBoundaryArn), key, buckets, functions ...
    TF->>Bridge: Run each custom-resource handler as CloudFormation would
    TF->>Label: Create/update read-only label stack (unless enable_cfn_stack_label = false) + resource directory object
    TF->>Dir: Write state (every setting and resource attribute, incl. client secrets)
    SDK->>Label: DescribeStacks / ListStackResources (with the label)
    Note over SDK,Label: The SDK's hook answers resource lookups from the resource directory object
```

**Security-relevant characteristics**:
- The state, and the `idp-cli` working directory around it, holds every setting
  and every resource attribute, including the Cognito app client secrets and the
  MCP client secrets' `SecretString`, in clear. Since v0.7.1 a new `idp-cli`
  deployment keeps it in an S3 bucket `idp-cli` creates or checks (versioned,
  public access blocked, TLS-only, SSE-S3, with a DynamoDB lock table), so read
  access to that bucket is read access to those secrets; a directory an earlier
  deploy used keeps its backend, and with `--terraform-state local` the state stays
  on the operator's disk, where losing it loses Terraform's only record of the
  deployment. `--terraform-plan-only` runs every check and writes the plan as text
  without applying.
- There is no CloudFormation service role and no rollback: calls are made with the
  credentials Terraform runs with, and a failed apply leaves what it created.
- The module checksum check in `idp-cli` covers the bytes `idp-cli` reads, against
  a pointer in the same bucket, and those are the bytes Terraform deploys:
  `idp-cli` extracts them into `.idp-module/` and `terraform init` downloads
  nothing.
- `idp-cli` and the SDK resolve a Terraform deployment's resources through the
  resource directory object, so its integrity rests on write access to the bridge
  bucket.
- The bridge reads a changed physical id on an update as a replacement and sends
  the handler a delete for the old id, as CloudFormation does. Every first-party
  custom-resource handler keeps the id it was sent (system overview §7), so an
  update that runs a handler again does not run its delete step.
- Every resource is a `hashicorp/aws` resource; the module no longer uses the
  `awscc` provider or Cloud Control. With the label stack off
  (`--terraform-no-label`, or `enable_cfn_stack_label = false`) the deployment
  makes no CloudFormation call. `idp-cli` and the SDK still address it by
  `--stack-name` for the commands that work on documents, through the client
  values the host publishes under `/idp/<host>/` (contract revisions 2, 3 and 7),
  which a caller reads with `ssm:GetParameters` and no `cloudformation:`
  permission; revision 3 adds the values the configuration, Test Studio, chat,
  attributes and tenancy commands read (function names and ARNs of the API
  resolver stack, the web API URL, table names and three stack parameters), and
  revision 7 the stack's `DataRetentionInDays`, which the SDK's chat uses for the
  expiry of the memory it writes; none of them is secret. The commands that work on
  the stack itself still need it.
- The host publishes `/idp/<host>/HostDeploymentTool = terraform` beside its host
  values, and its extensions install as Terraform modules (§5.5).

**Migration from `genai-idp-terraform`.** `idp-cli terraform
migrate-from-genai-idp-terraform` reads the old deployment's state, disables its
upload rule (`freeze`), waits for in-flight documents, and has the new deployment
import the old buckets, tables, KMS key and Cognito user pool, applying only the
plan it checked. Data, users, passwords and group memberships carry over; the
module's key policy replaces the adopted key's. Each phase is a dry run until
`--apply` and prints how to back out.

**Trust boundary crossings**: TB7→TB3 (the deploying principal creates every
runtime control), TB7→TB1 (state and working files on the operator's machine or
backend), TB3→TB1 (resource directory read by `idp-cli`/SDK).

### 5.4 Workflows Flow (preview, `EnableWorkflows=true`)

```mermaid
sequenceDiagram
    participant User as Signed-in person
    participant Svc as Service (extension role or customer system)
    participant Disp as Host dispatcher
    participant IamApi as WorkflowsIamApi (AWS_IAM)
    participant Api as Workflow API Lambda
    participant SFN as Workflow state machine (StackName-wf-*)
    participant Steps as Workflow steps Lambda
    participant Dmn as DMN engine Lambda
    participant In as Input bucket
    participant Out as Output bucket
    participant Sig as Document signal Lambda
    participant HITL as HITLTable

    User->>Disp: POST /op/{workflow op} (+ ID token)
    Disp->>Api: identity.idToken (group floor applied)
    Api->>Api: Verify ID token (key set, issuer, client, token_use, expiry)
    Svc->>IamApi: POST /op/{op} (SigV4)
    IamApi->>Api: Proxy event (requestContext.apiId, userArn)
    Api->>Api: apiId must be this stack's; service role from registrations
    Api->>SFN: compile / activate (create state machine) / startCase
    SFN->>Steps: Each step
    Steps->>Dmn: Evaluate decision (engine has no service grants)
    Steps->>In: Submit document under workflows/
    Out-->>Sig: Run manifest / review/status.json / cases/ result (EventBridge)
    Sig->>SFN: SendTaskSuccess / SendTaskFailure
    Steps->>HITL: Review item under CASE# keys
    Steps->>Steps: Agent step: one inference profile; SQS send to tagged queues
```

**Security-relevant characteristics**:
- Two routes reach one function. On the Cognito route the function verifies the
  forwarded ID token itself and ignores `identity.claims`. On the IAM route the
  caller is the SigV4 principal, admitted only with a registered service role and
  only on events naming the stack's own IAM API id.
- Registrations come from an extension's install (its own stack's roles, within its
  catalog entry's declared service roles; `pending` for an install from source until
  an Admin approves) or from an Admin. Changes take effect within 60 seconds, and a
  read failure admits nothing.
- Workflows and cases are scoped by group, not by `allowedConfigVersions` or tenant,
  in this release (WF.T03).
- Triggers are objects under `workflow-intake/` and messages on account queues
  tagged `idp:workflow-source=true`, mapped at activation. Actions send only to
  queues tagged `idp:workflow-target=true` (WF.T02, WF.T06).
- Records under `workflow-records/` are data: they are not processed as documents.
- The DMN engine refuses models that name code, and its role grants nothing beyond
  logs and X-Ray. Agent steps invoke only `WorkflowsAgentModelId`, with the stack
  guardrail when one is configured (WF.T02, WF.T04).
- Workflow state machines and event source mappings are created by the Workflow
  API, not by CloudFormation, and outlive a stack deletion (WF.T07).
- The state machines log errors without execution data, and metrics in
  `IDP/Workflows` carry no case data. With `DeployInVPC=true` every workflow function, the DMN engine included, is attached to the VPC; with it `false` they run outside a VPC.

**Trust boundary crossings**: TB1→TB3 (Cognito route); in-account service
principal→TB9 (IAM route); TB9→TB3 (Input and Output reads, Test Set reads for calibration cases, `workflows/`
submissions, `HITLTable` case items, tracking and configuration reads); TB9→TB4
(agent steps); TB9→customer queues (actions and triggers). See WF.T01–WF.T07.

### 5.5 Extension Install on a Terraform Host (generated configuration and runner)

```mermaid
sequenceDiagram
    participant Admin as Admin (web UI) or operator
    participant Disp as Host dispatcher
    participant XTF as ExtensionTerraformFunction (Admin only)
    participant Cat as Catalog (ConfigurationBucket)
    participant Art as Module zip + .sha256 + terraform/latest.json (artifacts or seller bucket)
    participant ECS as Runner task (ECS Fargate, runner task role)
    participant SSM as Parameter Store /idp/host/*
    participant State as Runner state bucket + runs table
    participant AWS as AWS APIs
    participant Reg as host-fp-register-feature

    alt Operator pipeline (idp-feature-cli deploy --terraform, or generated files)
        Admin->>Disp: getExtensionTerraformConfiguration(featureId, action)
        Disp->>XTF: Group floor Admin; function checks the group again
        XTF->>Cat: Catalog entry for the extension
        XTF->>Art: Pointer, zip and .sha256; checked against each other and the release
        XTF-->>Admin: main.tf (module source ...zip?checksum=sha256:...), tfvars, backend.tf, commands
        Note over Admin,AWS: Applied from the operator's own pipeline, with its credentials and its own state
    else In-account runner (EnableExtensionTerraformRunner=true)
        Admin->>Disp: startExtensionTerraformRun(featureId, action)
        Disp->>XTF: Admin only; id and action validated
        XTF->>State: Conditional lock row (409 while another run holds it)
        XTF->>Cat: Catalog entry; module read and checked as above
        XTF->>ECS: ecs:RunTask (task definition, cluster) with RUN_ID, FEATURE_ID, ACTION only
        ECS->>Cat: Read the catalog entry again
        ECS->>Art: Read and check the module again
        ECS->>SSM: aws_ssm_parameter data sources (host values)
        ECS->>AWS: terraform plan / apply or destroy (runner tag on every resource; refuses a plan replacing data)
        AWS->>Reg: Extension's custom-resource bridge registers through the host's handler
        ECS->>State: State object, lock file and applied module zip; run row SUCCEEDED/FAILED; lock released
    end
```

**Security-relevant characteristics**:
- Both routes take the module the host's catalog names, from the release's
  `<prefix>/extensions/<id>` in the artifacts bucket or a marketplace entry's
  seller bucket for the Region, and refuse a zip that does not match both its
  pointer's sha256 and its `.sha256`, or a pointer behind the release
  `latest.json` names. The check proves integrity, not publisher authenticity:
  pointer, checksum and zip share a bucket.
- On the operator route `terraform init` checks the checksum in the module source;
  `idp-feature-cli deploy --terraform` downloads and checks the zip itself. State is
  local, in the operator's S3 backend, or, with `--terraform-state runner` (v0.7.1),
  in the runner's state bucket the host publishes as
  `ExtensionTerraformStateBucketName`, where the install also tags the resources,
  puts the runner's permissions boundary (`ExtensionTerraformPermissionsBoundaryArn`)
  on their roles and records the module as the runner does, so either route can
  update or uninstall what the other installed; it refuses when both places hold a
  state. The state holds the extension's resource attributes. On a host that
  publishes `LoggingBucketName` (revision 4) an extension module sends its
  custom-resource bridge bucket's access logs there.
- On the runner route the task role is the principal that creates the extension's
  roles and functions (FEAT.T07): writes need the runner tag or a
  `<host>-feature-*` name, CloudFormation-tagged resources are denied, every role
  it creates carries the extension role boundary, and it may assume no role. Its S3
  bucket and HTTP API patterns are wider than this host, and since v0.7.1 it holds
  `logs:PutResourcePolicy` on `*`, which API Gateway requires to turn on an
  extension API's access logging and which can change the account's CloudWatch Logs
  resource policies, and code it installs runs
  with the boundary's data access. State is one object per extension in a
  retained, versioned bucket on the host's key, TLS-only, with access logging.
  The run's log (Admin-only) names the extension's resources and the host values it
  read. With `DeployInVPC=true` the task runs in the host's subnets (the egress
  subnets when set); otherwise in the default VPC with a public IP. Terraform's
  providers come from the image, so a run reaches no registry.
- The runner manages only extensions it installed and refuses the Strands Decider
  and the Test Set Generator. An extension that declares Workflow API service roles
  is published without a Terraform module and cannot be installed by either route.

**Trust boundary crossings**: TB1→TB3 (Admin request); TB3→TB7 (the runner task
role is a deploying principal that lives inside the deployment, started by a web
UI request); publisher or seller bucket→TB7 (the module applied); TB7→TB6 (code the
run installs). See FEAT.T07.

### 5.6 Host Values in Parameter Store and Host Updates

```mermaid
sequenceDiagram
    participant HostDeploy as Host deployment (CloudFormation or Terraform)
    participant SSM as Parameter Store /idp/host/Name
    participant ExtCfn as Extension stack (HostValueSource=ssm)
    participant ExtTf as Extension module (Terraform)
    participant CLI as idp-cli deploy / upgrade check / reapply-extensions
    participant UI as Web UI Update link

    HostDeploy->>SSM: Write each host and client value (String), ContractVersion, ContractRevision, HostDeploymentTool
    ExtCfn->>SSM: resolve:ssm at create/update only (value then kept)
    ExtTf->>SSM: Read at every plan
    CLI->>HostDeploy: Change set (or saved Terraform plan) of the host update
    CLI->>CLI: Which values will/may change; which extensions read them (hostValues + template references)
    alt An affected extension cannot be applied again
        CLI-->>CLI: Refuse the update (unless --allow-stale-extensions)
    end
    CLI->>HostDeploy: Update the host
    CLI->>SSM: Snapshot values before and after
    CLI->>ExtCfn: Re-apply with its running template, references pinned to the versions read
    UI-->>UI: Lists extensions reading host values; console link only after Admin acknowledgement
    CLI->>SSM: reapply-extensions: parameter history vs each extension's last update
```

**Security-relevant characteristics**:
- A parameter, unlike an imported export, can be overwritten by any principal with
  `ssm:PutParameter` on it, and a host update can change it with nothing refusing.
  No runtime role in the deployment writes a host value. Nothing compares a value
  with the host's template, and re-apply and every Terraform plan take the value the
  parameter holds now (FEAT.T08).
- An extension's grants on host resources are built from these values, so a value
  decides which bucket, table, pool or client the extension is granted and uses.
  Revision 4 adds `LoggingBucketName` and revision 6 `ReportingBucketKmsKeyArn`
  (the reporting bucket's key, so an extension can grant itself that key) and
  `TrackingIndexBackfillStateMachineArn`.
- The same path holds **client values** that `idp-cli` and the SDK read to
  address the deployment (§5): the processing state machine, the lookup function,
  the document queue URL, the review table, the API resolver stack's functions, the
  simulator control endpoint when set (revision 5) and `DataRetentionInDays`
  (revision 7), all named by `ContractRevision` (7 in v0.7.1). So a writer of
  `/idp/<host>/*` also decides which resources those commands act on with the
  operator's credentials (FEAT.T08).
- None of the values is a secret; each is a plain String. A host value mirrors an
  export; a client value has none.

**Trust boundary crossings**: TB3→TB6 (host identity to extension stacks);
TB7→TB3 (host update and re-apply by the operator). See FEAT.T03, FEAT.T08.

## 6. Reporting & Analytics Data Flow

```mermaid
sequenceDiagram
    participant Lambda as Reporting Lambda
    participant S3 as S3 Reporting Bucket
    participant Glue as AWS Glue Crawler
    participant Athena as Amazon Athena
    participant Agent as Analytics Agent

    Lambda->>S3: Write Parquet files (metering, evaluation data)
    Glue->>S3: Crawl and catalog Parquet data
    Glue->>Glue: Update Glue Data Catalog
    Agent->>Athena: SQL query
    Athena->>S3: Read Parquet data
    Athena-->>Agent: Query results
```

**Security-relevant characteristics** (v0.7.1):
- Each document and each class writes reporting data of its own: file names are
  derived from the document key without collisions and a write never replaces a file
  holding another document's rows, and a class whose table name another class's
  prefix already uses gets a table of its own, so one document's or class's rows can
  no longer overwrite or be read as another's. A data set the reporting step does
  not save is logged and counted (`ReportingDataNotSaved`).
- With an existing reporting bucket encrypted with its own key
  (`ReportingBucketName`, `ReportingBucketKmsKeyArn`), the functions that read or
  write the bucket (the reporting function, the four functions that run the
  Analytics agent, the Test Results resolver and the Delete Tests resolver) hold
  `kms:Decrypt` and `kms:GenerateDataKey` on that key through Amazon S3 only, and the
  crawler `kms:Decrypt`; the key's own policy must also admit them. The rule
  validation policy classification function no longer holds reporting-bucket access,
  and the file-read resolver no longer reads the bucket.
- Deleting a Test Studio run deletes the reporting objects the reporting step wrote
  for the run's documents, in the background once the run's record is gone; the
  Delete Tests resolver's role gains list, read and delete on the reporting bucket
  for that.
- The reporting database has no per-user scoping; the Analytics agent's queries are
  limited to the caller's rows (AGT.T05), and a connection a customer makes to it
  from outside the stack is for principals entitled to the whole database.

## 7. Knowledge Base Data Flow

```mermaid
sequenceDiagram
    participant Sched as EventBridge schedule
    participant S3 as S3 Output Bucket
    participant BedrockKB as Bedrock Knowledge Base
    participant Vector as OpenSearch Serverless / S3 Vectors
    participant User as Signed-in user
    participant Resolver as queryKnowledgeBase resolver

    Sched->>BedrockKB: Data source sync (every 30 minutes)
    BedrockKB->>S3: Read processed documents
    BedrockKB->>BedrockKB: Chunk and embed
    BedrockKB->>Vector: Store embeddings

    User->>Resolver: queryKnowledgeBase (any assigned group; conversation bound to its owner)
    Resolver->>BedrockKB: RetrieveAndGenerate
    BedrockKB-->>Resolver: Answer and citations
```

The processing pipeline does not query the Knowledge Base; users do, through
`queryKnowledgeBase`. Under `TenantIsolationMode=Strict` or an external
`TenantGrantSource` that operation is Admin-only (TEN.T01), and while the active
profile is hook-only it is refused. For a caller with `allowedConfigVersions` an
answer that cites a document outside that scope, with no profile recorded or no
longer tracked is withheld, as one citing a Test Studio run document is for a
caller without Test Studio, and a citation that cannot be checked withholds the
answer (v0.7.1). The scheduled sync embeds with the stack's
`KnowledgeBaseEmbeddingModel`, which no profile setting governs. With OpenSearch
Serverless the collection's data access policy is the template's alone, naming the
knowledge base's service role and the index function's role, and that role holds
`aoss:APIAccessAll` on the stack's own collection only and no control-plane grant
(KB.T03). Deleting the deployment removes the ingestion schedule before the data
source, and `idp-cli delete` disables the schedules and stops running ingestion
jobs first. See KB.T01–KB.T04.

## 8. Lambda Hook Data Flows

### 8.1 Inference Hook

```mermaid
sequenceDiagram
    participant Fn as Step Lambda (pipeline steps, evaluation, rule validation, discovery, chat)
    participant S3 as Working / Discovery bucket temp/lambdahook/
    participant Hook as Customer Lambda Hook (GENAIIDP-*)
    participant ExtModel as External Model / API

    Fn->>S3: Stage images and documents (expire after one day)
    Fn->>Hook: Invoke with request + context (v1, or v2 converse / embed)
    Hook->>S3: s3:GetObject on staged references (hook's own role)
    Hook->>ExtModel: Custom inference call
    ExtModel-->>Hook: Model results
    Hook-->>Fn: Results (a v2 reply must echo protocolVersion 2)
```

`LambdaHook` inference and decision models (§2.2) share one control: the
functions that run hookable steps may invoke only functions named `GENAIIDP-*`,
and none tagged `idp:api-resolver`. Beyond the pipeline functions these include
evaluation, rule validation, Z3 rule generation, discovery, the multi-document
discovery embed and save functions, and both Chat with Document functions, so a
hook can receive chat questions and discovery samples as well as pipeline
documents. In agentic extraction and agentic policy discovery every agent turn,
with the whole conversation and the tool specs, goes to the hook. Anything deployed
in the account under that prefix is therefore invocable with document content by
those functions, and who may create such a function is an account-level decision
outside this stack. A profile with `model_routing.require_lambda_hook: true` is
refused on save if any call it can make would go elsewhere, and the features that
cannot use a hook refuse at their routes while it is active; this is a
configuration check, not an IAM control (HOOK.T11). A call sent to a hook is not
covered by the stack's Bedrock guardrail.

**Trust boundary crossings**: TB3→TB6 (request and staged content to the hook);
TB6→External (whatever the hook calls). See HOOK.T03, HOOK.T05, HOOK.T09, HOOK.T11.

### 8.2 Post-Processing Hook

```mermaid
sequenceDiagram
    participant EB as EventBridge
    participant Decomp as Decompressor Lambda
    participant Hook as Customer Lambda Hook
    participant ExtSys as External System

    EB->>Decomp: Execution SUCCEEDED (skipped for HITL_IN_PROGRESS and REJECTED)
    Decomp->>Decomp: Decompress document data
    Decomp->>Hook: Invoke with full document results
    Hook->>ExtSys: Push results to external system
    Hook-->>Decomp: Acknowledgment
```

**Trust boundary crossings**: TB3→TB6. The function is whatever `PostProcessingLambdaHookFunctionArn` names, and the decompressor's invoke grant is that ARN only. Customer-managed Lambda hooks receive full document processing results and can send data to arbitrary external systems.

> **Failure containment across hook points.** `onError: fail` stops the workflow
> at every hook point. At `preprocessing` any error is caught to a terminal
> state; at the other six (`postOcr`, `postClassification`, `postExtraction`,
> `postRuleValidation`, `postSummarization`, `postprocessing`) `HookFatalError`,
> which the dispatcher raises for a failed `onError: fail` hook, is caught first
> and routed to a terminal failure state, while other errors fail the document at a point with an `onError: fail` hook, or when the check that decides this cannot complete. See
> HOOK.T07, closed by **issue #919**. The post-processing Lambda hook shown in this
> flow is different: EventBridge invokes it after the execution has succeeded, so
> it cannot halt the document, and it is skipped for `HITL_IN_PROGRESS` and
> `REJECTED`.

> **Document identity across hook points.** A pipeline hook that returns an
> updated document is held to the run's identity (`id`, `input_key`,
> `input_bucket`, `output_bucket`, `workflow_execution_arn`, `test_set_id`,
> `submission_source`), read by the dispatcher from the inline document or from
> the stored body a compressed reference points at (its role reads the working
> bucket's `compressed_documents/` prefix for that). An update that changes it is
> refused and the run continues with the previous document; `Document.decompress()`
> checks every later load against its reference (HOOK.T01).

## 9. Summary of Cross-Boundary Data Flows

| Flow | From | To | Data Sensitivity | Controls |
|------|------|----|-----------------|----------|
| Document upload | TB1 | TB3 | High (customer docs) | HTTPS, presigned URLs, Admin/Author group |
| OCR processing | TB3 | TB4 | High (full document text) | TLS, IAM roles |
| LLM prompts (Anthropic/Nova) | TB3 | TB4 | High (document text + PII) | TLS, IAM roles, no training opt-out |
| **LLM prompts (OpenAI GPT-5.x via mantle)** | TB3 | TB4 | High (document text + PII) | TLS, IAM roles; **different model family — verify vendor/residency constraints** (PM.T08) |
| **UI API operations** | TB1 | TB3 | High | JWT authn at gateway; default-deny group floor at the dispatcher; scope, ownership and queue-eligibility checks in resolver Lambdas; input-shape validation; optional WAF |
| **Chat streaming (SSE)** | TB1 | TB3→TB4 | Medium | SigV4 on a public Function URL plus a verified Cognito ID token; group checks, session ownership and document-chat scope enforced from it (CHAT.T03, CHAT.T06); not covered by the WAF. Under `Strict` or an external `TenantGrantSource` the UI does not use it |
| **Malware verdict** (optional) | GuardDuty | TB3 | Low (verdict only) | EventBridge rule filtered to the Input bucket; unknown verdicts refuse unless both the config and the stack ceiling allow unscannable files (PM.T09) |
| **Review-queue work** | TB1 | TB3 | High (production document data, reviewer edits) | Group floor (`Admin`, `Reviewer`, `Annotator`; supervision `Admin`); per-item eligibility and profile scope, fail closed, with listings filtered by each item's own profile (HITL.T01); holder-only conditional writes (HITL.T02) |
| **Bulk review** | TB1 | TB3 | High (finishes reviews no one checked) | `Admin`/`Reviewer`; per-document profile scope, by-profile requests refused outside it; required reason and dry run; Reviewers see and cancel only their own jobs; a job stops once its requester loses the role it runs with |
| **Review finalize** | TB3 | TB3 | High | Server-built `DocumentQueue` message; token-named execution; `postRuleValidation`, and `postExtraction` for re-extracted sections, run in both executions (HOOK.T04) |
| **Inbox** | TB3 | TB1 | Low-Medium (queue, profile, file and user names) | Partition from verified claims; no posting operation; in-app links only; sanitized rendering; group-addressed announcements reach whole groups (HITL.T03) |
| **Review status object and Output-bucket events** | TB3 | TB3 (account bus) | Medium (reviewer email, review note, questionnaire answers; object keys on the bus) | `status.json` readable through the scope-checked object reads by Admins, Reviewers and Annotators only; every Output-bucket event reaches the default bus, consumed in the stack only by the workflows stack when enabled (HITL.T03) |
| **Document status events** | TB3 | TB3 (account bus) | Medium (document keys, terminal status, the execution's error name and up to 8,192 characters of its cause, which can quote internal failure detail) | Published by the workflow tracker only after the final status write; its role may put only `idp.workflow-tracker` events on the default bus; any rule in the account can match them and the stack consumes none. The same exposure shape as the Output-bucket events in HITL.T03's third channel, with a different payload: readers are principals of the deployment's own account |
| Chat messages (REST path) | TB1 | TB3→TB4 | Medium-High | Group check + `ownerSub` ownership check |
| **Jobs API submission** | TB1 | TB3 | High | Separate Cognito pool, OAuth scopes, PRIVATE endpoint + VPCe resource policy (JOB.T01) |
| **Feature UI bundle** | TB6 | TB1 | High (runs as the user) | Admin-gated install, prefix-scoped S3 write; **no SRI/signature, same-origin, unsandboxed** (FEAT.T01) |
| **Extension install (CloudFormation)** | TB7 | TB3, TB6 | High (extension roles reach host data) | Installer's credentials or `--role-arn` service role; host values read through the contract; images copied by the extension's own bootstrap against a pinned manifest; registration by fixed install-function name; stale unregister ignored (FEAT.T03, FEAT.T06) |
| **Extension install (Terraform, operator)** | TB7 | TB3, TB6 | High (state holds resource attributes) | Operator's credentials; module from the catalog, `?checksum=sha256` and the CLI's own check; state local or in the operator's backend (FEAT.T03) |
| **Extension Terraform runner** (`EnableExtensionTerraformRunner=true`) | TB1 → TB7 | TB3, TB6 | Restricted (creates IAM roles and functions) | Admin-only start, one run per extension; catalog-bound module checked by function and task; runner tag or name scope on writes, CloudFormation-tagged resources denied, extension role boundary on every created role, no `sts:AssumeRole*`; bucket and HTTP API patterns wider than the host; installed code has the boundary's data access (FEAT.T07) |
| **Host values** (`/idp/<host>/*`) | TB3 | TB6 | Medium (decides which host resources an extension is granted) | Written only by the host's deployment; plain Strings; append-only names; drift check, refusal and re-apply in `idp-cli`; Admin acknowledgement before the UI's Update link; integrity rests on who can write the parameters (FEAT.T08) |
| **Client values** (`/idp/<host>/*`, v0.7.1) | TB3 | Operator (`idp-cli`, SDK) | Medium (decides which state machine, queue, tables and functions a command acts on) | Written only by the host's deployment; used only when every value a command needs is published, otherwise the stack is read through CloudFormation; integrity rests on who can write the parameters (FEAT.T08) |
| **Section search** (`SectionVectorSearch=ENABLED`, v0.7.1) | TB3 | TB4 (embedding), TB5 (index) | Medium-High (embeddings of page images, document keys) | Stack's own S3 Vectors index on the stack key, each grant naming that index; agent tool filtered to the caller's profile scope and the Test Studio rule, every hit re-checked against its tracking row; vectors deleted with the document and swept after expiry |
| **Preprocessing / PII hook** | TB3 | TB6→TB4 | High (un-redacted document) | Fail-closed `onError: fail` (terminal here, as at every other hook point — HOOK.T07, closed by issue #919); re-entrancy guard; detection call still sees raw PII (PII.T01) |
| MCP tool calls (External MCP agents in chat) | TB3 | TB6→External | Variable (depends on tool) | Off unless enabled per conversation; not offered once Analytics or Error Analyzer results are in it; IAM; the external service is the customer's responsibility |
| **MCP server tool calls** (`EnableMCP=true`) | TB1 | TB2→TB3 | High (document results to an external client and its model) | Cognito access token from an allow-listed app client; interceptor resolves the principal's role and scope and refuses or filters tools; HMAC-signed caller block verified by the handler; per-document scope in every tool; `provenance` label on document text (MCP.T01–T06) |
| **MCP service credentials** | TB3 | TB1 (secret shown once) | Restricted (client secrets) | Admin-only operations; a scoped Admin grants only profiles inside their own scope and one tenant; secrets in Secrets Manager under the stack CMK; expiry with a daily revocation sweep; revoked when MCP is switched off |
| **Decision model calls** | TB3 | TB6 | High (page images, class descriptions, extraction questions) | Invoke grant limited to `GENAIIDP-*` and the same prefix checked in `idp_common.decision_model.invoker`; refusal or failure fails the section, never falls back to an LLM; what the function does with the images is the customer's responsibility |
| Lambda hooks | TB3 | TB6 | High (full processing results) | IAM, invocation-only permissions; a pipeline hook's returned document held to the run's identity (HOOK.T01) |
| **LambdaHook inference** | TB3 | TB6 | High (document text, page images, chat turns, agent conversations) | `GENAIIDP-*` invoke grant with `lambda:FunctionName` condition and API-resolver Deny on every function that runs a hookable step; staged content under `temp/lambdahook/`, expired after a day; v2 replies must echo the version; hook-only profiles checked on save and at routes, not in IAM (HOOK.T09, HOOK.T11) |
| Analytics queries | TB3 | TB5 | High (aggregated processing data) | IAM; the account's `primary` Athena workgroup; agent queries limited to the caller's rows (AGT.T05) |
| KB retrieval | TB1 | TB3→TB4/TB5 | Medium (processed document chunks) | Group floor on `queryKnowledgeBase`, conversation bound to its owner; answers citing a document outside a scoped caller's profiles, or a Test Studio run document for a role without Test Studio, withheld, failing closed; Admin-only under `Strict` or an external grant source; IAM, encryption |
| SDK/CLI calls | Operator | TB3 | High | The operator's IAM credentials; no Cognito group or profile scope |
| **Terraform deployment and state** | TB7 | TB3, and the operator's disk or backend | Restricted (state holds every setting and client secret in clear) | Deploying credentials or an assumed role; `PermissionsBoundaryArn` on every created role; owner-only working files; stateful-replacement refusal in `idp-cli`; module checksum checked by `idp-cli` only; a new `idp-cli` deployment's state in a versioned, TLS-only, public-access-blocked S3 bucket with a lock table, whose readers read every secret in it; protection of a backend the operator wrote is the operator's |
| Configuration | TB1 | TB3 | Medium (prompts, schemas) | Auth, schema validation, config-version scope; review, hook, malware, model-routing, value-protection and invoked-function settings Admin-only; LambdaHook and decision-model function names checked for the `GENAIIDP-` prefix on a web UI save |
| **Presigned object reads** | TB3 | TB1 | High (any document object) | Bucket allow-list, plus key scoping for the two per-user-partitioned buckets (`allowedConfigVersions` on `config_revisions/`, `allowedTestSets` on the Test Set bucket), plus document scoping on the Input/Output buckets (the owning document's `ConfigVersion` against `allowedConfigVersions`). The browser's Identity Pool role grants no S3, so there is no path around them. **No ownership axis** — the profile check narrows a scoped caller only (UI.T06) |
| **Configuration revision bodies** | TB3 | TB1 | High (prompts, few-shot examples, every profile's history) | `config_revisions/<profile>/<nnnnnn>.json.gz` in the Configuration bucket. Read only through `getConfigProfileRevision` or `getFileContents`/`getFilePresignedUrl`, both of which match the profile against the caller's `allowedConfigVersions` and fail closed; the bucket is not on the browser's Identity Pool role, so there is no direct-S3 path |
| **Tenant grant (IdP claim or API push)** | External IdP / entitlement system | TB3 (UsersTable) | High (decides a user's tenant) | Linked provider and fresh sign-in only; exactly one tenant or none; failure fails the sign-in or the call; Admin edits refused (TEN.T03, TEN.T04) |
| **Tenant upload via access point** (`Strict`) | TB1 / tenant system | TB3 (Input bucket) | High (customer docs) | Per-tenant access point policy with explicit principal and prefix denies; bucket delegation admits any access point the account owns (TEN.T02); ingest tenant check (TEN.T01) |
| **Workflow API, Cognito route** (`EnableWorkflows=true`) | TB1 | TB9 | High (cases, policies, verdicts) | Dispatcher group floor; ID token verified again by the Workflow API function; group-only scope (WF.T03) |
| **Workflow API, IAM route** | Account principal | TB9 | High | SigV4; account-only resource policy; registered service role; own-API-id check (WF.T01) |
| **Workflow triggers and actions** | Customer queue / Input `workflow-intake/` | TB9 → customer queues | High | Tag-conditioned SQS grants (`idp:workflow-source`, `idp:workflow-target`); intake read limited to the prefix (WF.T02, WF.T06) |
| **Workflow steps to documents and review** | TB9 | TB3 | High | Reads of the stack's own buckets; puts only under `workflows/`; `HITLTable` writes limited to `CASE#` keys (WF.T02) |
| **Test-set ground truth writes** | TB1 | TB3 | Medium (evaluation baselines) | Admin, Author or assigned Annotator on authored ground truth, Admin or assigned Annotator on a document with a review copy; server-built `_editHistory` provenance (RPT.T07) |
