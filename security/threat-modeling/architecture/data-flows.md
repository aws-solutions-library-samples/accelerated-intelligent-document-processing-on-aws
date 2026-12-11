# Data Flows

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 3.5 |
| **Last Updated** | 2026-11-17 |
| **Applies to release** | v0.6.16 |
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
> outbound interface (§2.6), the MCP server (§4.4) and the Terraform deployment
> route (§5.3). In-flight fixes are cited by issue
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
- `onError: fail` is terminal **here**: a failed preprocessing hook stops the execution rather than falling through to processing the un-redacted original (a fail-**closed** design; see PII.T03). At this hook point any error is caught to `PreprocessingHookFailed`; at the other six, `HookFatalError` — what `onError: fail` raises — is caught first and routed to a terminal failure state, and other errors route forward (HOOK.T07, closed by issue #919).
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

**Sensitive data exposure**: Full document text is sent to Textract and to the configured model endpoint. Where the configured model is an OpenAI GPT-5.x variant, that text goes to the `bedrock-mantle` OpenAI Responses API — a **different model family within TB4** than the Anthropic/Nova default. Deployments with data-residency or model-vendor constraints must account for this (see PM.T08). Extracted PII/sensitive data flows through Lambda memory and is written to S3.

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

**Trust boundary crossings**:
- TB3→TB4: Lambda sends document text to Textract and Bedrock (Anthropic/Nova **or** OpenAI via mantle)
- TB3→TB6: page images to a decision model, when configured

### 2.3 BDA Mode Processing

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

**Trust boundary crossings**:
- TB3→TB4: Lambda provides S3 URI to BDA service; BDA reads document directly from S3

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
> token — applies the reviewer's drafts or ends the document `REJECTED`. The four
> hooks before the review point run in both executions; rule validation,
> summarization, evaluation and the post-review hooks run in the finalize
> execution only. Queue operations are `Admin` + `Annotator` (eligibility per
> queue) with supervision `Admin` only (HITL.T02). The **legacy** flow
> marks sections pending while the workflow continues, and is reviewed through
> `claimReview`, `completeSectionReview` and `skipAllSectionsReview` under the
> `Admin`/`Reviewer` groups; those operations refuse a document a queue manages.
>
> **Bulk review** (`bulk_review_resolver`, `Admin`/`Reviewer`) skips many pending
> reviews at once, with a required reason, or sends finished production documents
> to the Default queue (`sendToReview`). Each document is checked against the
> caller's `allowedConfigVersions` by its own profile, and a by-profile request is
> refused outright for a profile outside it. Large requests are paged by
> `BulkReviewWorkerFunction` from `BulkReviewJobQueue`; with **Resubmit for
> downstream processing** (on by default) a skipped document is sent back through
> `DocumentQueue`, so summarization, evaluation and the post-processing hook run on
> results no one reviewed.

### 2.5 Document Version Snapshot

```mermaid
sequenceDiagram
    participant Report as Reporting / Finalize Lambda
    participant S3 as S3 Output Bucket (versioned)
    participant DDB as DynamoDB Document Table

    Report->>S3: Read final result objects
    Report->>DDB: create_document_run: manifest of pinned S3 versionIds
    Note over DDB: Immutable run record (Pages, FileCount,<br/>ConfidenceThresholdAlerts, ProcessingIssues)
    Report->>DDB: Retain for DataRetentionInDays
```

**Security-relevant characteristics**: Re-processing no longer overwrites prior
results — each run is retained as an immutable snapshot addressed by pinned S3
object versions. This **increases data retention surface**: deleted-then-
reprocessed content remains readable through version history until retention
expires. `deleteDocumentVersion` is Admin-only; `listDocumentVersions` requires an
assigned group, and within that has no per-document scope. Version bytes are fetched via
`getFilePresignedUrl` with an explicit `versionId` — see UI.T02/UI.T06 for the
key-scoping gap that applies to those reads.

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
    WT->>Out: Write <document>/review/status.json (in_review, then complete or rejected, last)
    Out-->>Bus: Every Output-bucket object event (no consumer in the stack)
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
- `status.json` carries the reviewer's email and any reject note, and is readable
  through the scope-checked object reads by any caller whose scope covers the
  document; the Output bucket's EventBridge configuration has no per-prefix filter,
  so every object key in that bucket reaches the account's default bus.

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
    APIGW->>Disp: Normalized event {field, arguments, identity}
    Disp->>Disp: Validate arguments vs schema-derived spec (400 on bad shape)
    Disp->>Resolver: Invoke mapped resolver
    Resolver->>Resolver: Check cognito:groups -> PermissionError = 403
    Resolver->>Resolver: Check allowedConfigVersions scope -> in-band 200 deny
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

Two mechanical details are load-bearing when reading resolver code: the REST
authorizer places claims at `requestContext.authorizer.claims` and flattens
`cognito:groups` into a comma-joined string, which
`idp_common.api_adapter._coerce_groups` restores to a list before any group
comparison; and the REST API's CloudFormation logical id is `HttpApi` although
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
throttling is handled by API Gateway stage limits and Lambda concurrency.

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

**Security note**: Configuration includes model IDs, prompts, extraction schemas, and processing parameters. Malicious configuration could influence all subsequent document processing (PM.T06). On this flow the config-version scope lookup **fails closed**: a missing IAM grant, an unwired UsersTable or a claims set carrying no `email` all refuse the request rather than reading as "this caller has no restriction". An *empty page* — no UsersTable row for the caller — still means unrestricted, which is the opt-in-scoping default. One shared implementation is used by every REST consumer, with `scripts/tests/test_scope_lookup_fail_closed.py` gating key provenance and failure handling across the class; AUTH.T07 records what that gate does not cover, including the one module it discovers and suppresses.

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
Cognito hostnames only for `connect-src`); `script-src` is `'self'` and the
jsDelivr npm path, with neither `'unsafe-inline'` nor `'unsafe-eval'`, so inline
script and string evaluation do not run, while `style-src` keeps `'unsafe-inline'`
(UI.T01, UI.T07). The two SPA GET routes are
`AuthorizationType: NONE` (the SPA shell and hashed assets are not secrets; auth
happens inside the app against `/op`), but the PRIVATE endpoint policy and the
optional WAF WebACL still gate them.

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
| Covered by `make api-test` | Cells exist (`run_chat_session_idor_suite`) and have not yet been run against a deployment |
| Covered by the WAF / stage throttling | **No** — the WebACL is associated with the REST API stage; Lambda concurrency is the bound here |

See CHAT.T03 (streaming-path authorization) and CHAT.T06 (caller identity) for the
full analysis.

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

**Security note**: Natural language → SQL translation creates SQL injection risk. AgentCore code execution is sandboxed but executes AI-generated code.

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
  Admin, Author, Reviewer or Viewer, `search` Admin, Author or Viewer and only for an
  unscoped caller (the reporting tables cannot be filtered per row). Annotator
  reaches no tool. `process` from an S3 location reads with the handler's own role,
  so it is limited to unscoped callers.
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
    participant Cognito as Cognito User Pool
    participant APIGW as API Gateway REST
    participant S3 as S3 Buckets

    CLI->>Cognito: Authenticate (SRP / username+password)
    Cognito-->>CLI: JWT tokens
    CLI->>APIGW: POST /op/{field} operations (config, status, etc.)
    CLI->>S3: Upload documents (presigned URLs)
    loop Monitor
        CLI->>APIGW: Poll document status
    end
```

**Security note**: SDK/CLI stores credentials locally on developer machines. Tokens are short-lived but refresh tokens provide extended access. The CLI is subject to exactly the same resolver-side group/scope checks as the browser — there is no privileged CLI bypass.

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
- **Not covered** by `make api-test` (which targets the UI `/op` route).

See [JOB.T01–T03](../feature-threats/jobs-api.md).

### 5.2 Feature Platform / Extension Install + Load Flow

```mermaid
sequenceDiagram
    participant Admin as Admin
    participant CFN as CloudFormation
    participant FeatStack as Feature Stack (own template)
    participant Deployer as Feature ui-deployer
    participant WebUIB as S3 Web UI Bucket
    participant Host as Host SPA (browser)
    participant APIGW as API Gateway REST

    Admin->>CFN: Deploy feature stack (out-of-band, console/CLI)
    CFN->>FeatStack: Create feature resources + register feature
    FeatStack->>Deployer: Run ui-deployer
    Deployer->>WebUIB: Write features/<id>/v<ver>/ui-bundle.js (Cache-Control 300)
    Note over Deployer,WebUIB: Scoped write: only its own prefix

    Host->>APIGW: POST /op/listInstalledFeatures (any authenticated user)
    APIGW-->>Host: Feature registry incl. uiBundlePath
    Host->>Host: createElement('script') src=/<path>/ui-bundle.js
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
a `<script>` whose `src` is `/<feature>/ui-bundle.js` with `crossOrigin` set and
**no `integrity` attribute**, so nothing binds the bytes reviewed at install time
to the bytes the browser executes later. The controls that do apply are the
bucket's write permissions and the install-time decision to trust the feature.

See [FEAT.T01–T04](../feature-threats/feature-platform.md).

### 5.3 Terraform Deployment Flow (experimental)

```mermaid
sequenceDiagram
    participant Op as Operator (idp-cli deploy --terraform, or own root config)
    participant Art as S3 artifact bucket (templates + module zip + sha256 + pointer)
    participant Dir as Working directory (main.tf, tfvars, state)
    participant TF as terraform / tofu
    participant AWS as AWS APIs (aws + awscc providers, Cloud Control)
    participant Bridge as Custom-resource bridge Lambda + bucket
    participant Label as Label stack (CloudFormation)
    participant SDK as idp-cli / SDK (later calls)

    Op->>Art: Read pointer + module zip (signed, retried unsigned on refusal; sha256 checked against the pointer)
    Op->>Dir: Extract the checked module to .idp-module/; write main.tf (local source), terraform.tfvars, idp-cli-parameters.json (owner-only)
    Op->>TF: init (no download: the module is local) + plan
    TF-->>Op: Plan
    Op->>Op: Refuse delete/replace of a stateful or retained resource unless --terraform-allow-replace-stateful
    Op->>TF: apply (deploying credentials, or --terraform-assume-role-arn)
    TF->>AWS: Create roles (PermissionsBoundaryArn), key, buckets, functions ...
    TF->>Bridge: Run each custom-resource handler as CloudFormation would
    TF->>Label: Create/update read-only label stack + resource directory object
    TF->>Dir: Write state (every setting and resource attribute, incl. client secrets)
    SDK->>Label: DescribeStacks / ListStackResources
    Note over SDK,Label: The SDK's hook answers resource lookups from the resource directory object
```

**Security-relevant characteristics**:
- The state, and the `idp-cli` working directory around it, holds every setting
  and every resource attribute, including the Cognito app client secrets and the
  MCP client secrets' `SecretString`, in clear. Without a configured backend it
  stays on the operator's disk, and losing it loses Terraform's only record of the
  deployment.
- There is no CloudFormation service role and no rollback: calls are made with the
  credentials Terraform runs with, and a failed apply leaves what it created.
- The module checksum check in `idp-cli` covers the bytes `idp-cli` reads, against
  a pointer in the same bucket, and those are the bytes Terraform deploys:
  `idp-cli` extracts them into `.idp-module/` and `terraform init` downloads
  nothing.
- `idp-cli` and the SDK resolve a Terraform deployment's resources through the
  resource directory object, so its integrity rests on write access to the bridge
  bucket.
- Feature-platform extensions still install as their own CloudFormation stacks.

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

## 7. Knowledge Base Data Flow

```mermaid
sequenceDiagram
    participant Lambda as KB Lambda
    participant S3 as S3 KB Source Bucket
    participant BedrockKB as Bedrock Knowledge Base
    participant OpenSearch as OpenSearch Serverless
    participant Pipeline as Processing Pipeline

    Lambda->>S3: Upload reference documents
    Lambda->>BedrockKB: Trigger data source sync
    BedrockKB->>S3: Read source documents
    BedrockKB->>BedrockKB: Chunk, embed documents
    BedrockKB->>OpenSearch: Store vector embeddings

    Pipeline->>BedrockKB: RAG query (retrieve relevant context)
    BedrockKB->>OpenSearch: Vector similarity search
    OpenSearch-->>BedrockKB: Matching chunks
    BedrockKB-->>Pipeline: Retrieved context for augmented prompts
```

## 8. Lambda Hook Data Flows

### 8.1 Inference Hook

```mermaid
sequenceDiagram
    participant SFN as Step Functions
    participant Hook as Customer Lambda Hook
    participant ExtModel as External Model / API

    SFN->>Hook: Invoke with document data + context
    Hook->>ExtModel: Custom inference call
    ExtModel-->>Hook: Model results
    Hook-->>SFN: Results in expected format
```

`LambdaHook` inference and decision models (§2.2) share one control: the pipeline
functions may invoke only functions named `GENAIIDP-*`. Anything deployed in the
account under that prefix is therefore invocable with document content by those
functions, and who may create such a function is an account-level decision outside
this stack.

### 8.2 Post-Processing Hook

```mermaid
sequenceDiagram
    participant SFN as Step Functions
    participant Decomp as Decompressor Lambda
    participant Hook as Customer Lambda Hook
    participant ExtSys as External System

    SFN->>Decomp: Invoke with compressed results
    Decomp->>Decomp: Decompress document data
    Decomp->>Hook: Invoke with full document results
    Hook->>ExtSys: Push results to external system
    Hook-->>Decomp: Acknowledgment
```

**Trust boundary crossings**: TB3→TB6. Customer-managed Lambda hooks receive full document processing results and can send data to arbitrary external systems.

> **Failure containment across hook points.** `onError: fail` stops the workflow
> at every hook point. At `preprocessing` any error is caught to a terminal
> state; at the other six (`postOcr`, `postClassification`, `postExtraction`,
> `postRuleValidation`, `postSummarization`, `postprocessing`) `HookFatalError`,
> which the dispatcher raises for a failed `onError: fail` hook, is caught first
> and routed to a terminal failure state, while other errors route forward. See
> HOOK.T07, closed by **issue #919**. The post-processing Lambda hook shown in this
> flow is different: EventBridge invokes it after the execution has succeeded, so
> it cannot halt the document, and it is skipped for `HITL_IN_PROGRESS` and
> `REJECTED`.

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
| **Review-queue work** | TB1 | TB3 | High (production document data, reviewer edits) | Group floor (`Admin` + `Annotator`; supervision `Admin`); per-item eligibility and profile scope, fail closed, with listings filtered by each item's own profile (HITL.T01); holder-only conditional writes (HITL.T02) |
| **Bulk review** | TB1 | TB3 | High (finishes reviews no one checked) | `Admin`/`Reviewer`; per-document profile scope, by-profile requests refused outside it; required reason and dry run; Reviewers see and cancel only their own jobs |
| **Review finalize** | TB3 | TB3 | High | Server-built `DocumentQueue` message; token-named execution; hooks before the review point run twice (HOOK.T04) |
| **Inbox** | TB3 | TB1 | Low-Medium (queue, profile, file and user names) | Partition from verified claims; no posting operation; in-app links only; sanitized rendering; group-addressed announcements reach whole groups (HITL.T03) |
| **Review status object and Output-bucket events** | TB3 | TB3 (account bus) | Medium (reviewer email, reject note; object keys on the bus) | `status.json` readable through the scope-checked object reads; every Output-bucket event reaches the default bus with no in-stack consumer (HITL.T03) |
| Chat messages (REST path) | TB1 | TB3→TB4 | Medium-High | Group check + `ownerSub` ownership check |
| **Jobs API submission** | TB1 | TB3 | High | Separate Cognito pool, OAuth scopes, PRIVATE endpoint + VPCe resource policy (JOB.T01) |
| **Feature UI bundle** | TB6 | TB1 | High (runs as the user) | Admin-gated install, prefix-scoped S3 write; **no SRI/signature, same-origin, unsandboxed** (FEAT.T01) |
| **Preprocessing / PII hook** | TB3 | TB6→TB4 | High (un-redacted document) | Fail-closed `onError: fail` (terminal here, as at every other hook point — HOOK.T07, closed by issue #919); re-entrancy guard; detection call still sees raw PII (PII.T01) |
| MCP tool calls (External MCP agents in chat) | TB3 | TB6→External | Variable (depends on tool) | Off unless enabled per conversation; not offered once Analytics or Error Analyzer results are in it; IAM; the external service is the customer's responsibility |
| **MCP server tool calls** (`EnableMCP=true`) | TB1 | TB2→TB3 | High (document results to an external client and its model) | Cognito access token from an allow-listed app client; interceptor resolves the principal's role and scope and refuses or filters tools; HMAC-signed caller block verified by the handler; per-document scope in every tool; `provenance` label on document text (MCP.T01–T06) |
| **MCP service credentials** | TB3 | TB1 (secret shown once) | Restricted (client secrets) | Admin-only operations; a scoped Admin grants only profiles inside their own scope and one tenant; secrets in Secrets Manager under the stack CMK; expiry with a daily revocation sweep; revoked when MCP is switched off |
| **Decision model calls** | TB3 | TB6 | High (page images, class descriptions, extraction questions) | Invoke grant limited to `GENAIIDP-*` and the same prefix checked in `idp_common.decision_model.invoker`; refusal or failure fails the section, never falls back to an LLM; what the function does with the images is the customer's responsibility |
| Lambda hooks | TB3 | TB6 | High (full processing results) | IAM, invocation-only permissions |
| Analytics queries | TB3 | TB5 | High (aggregated processing data) | Athena workgroup, IAM |
| KB retrieval | TB3 | TB4→TB5 | Medium (reference doc chunks) | IAM, encryption |
| SDK/CLI auth | TB1 | TB2 | High (credentials) | SRP protocol, short-lived tokens |
| **Terraform deployment and state** | TB7 | TB3, and the operator's disk or backend | Restricted (state holds every setting and client secret in clear) | Deploying credentials or an assumed role; `PermissionsBoundaryArn` on every created role; owner-only working files; stateful-replacement refusal in `idp-cli`; module checksum checked by `idp-cli` only; backend protection is the operator's |
| Configuration | TB1 | TB3 | Medium (prompts, schemas) | Auth, schema validation, config-version scope |
| **Presigned object reads** | TB3 | TB1 | High (any document object) | Bucket allow-list, plus key scoping for the two per-user-partitioned buckets (`allowedConfigVersions` on `config_revisions/`, `allowedTestSets` on the Test Set bucket), plus document scoping on the Input/Output buckets (the owning document's `ConfigVersion` against `allowedConfigVersions`). The browser's Identity Pool role grants no S3, so there is no path around them. **No ownership axis** — the profile check narrows a scoped caller only (UI.T06) |
| **Configuration revision bodies** | TB3 | TB1 | High (prompts, few-shot examples, every profile's history) | `config_revisions/<profile>/<nnnnnn>.json.gz` in the Configuration bucket. Read only through `getConfigProfileRevision` or `getFileContents`/`getFilePresignedUrl`, both of which match the profile against the caller's `allowedConfigVersions` and fail closed; the bucket is not on the browser's Identity Pool role, so there is no direct-S3 path |
| **Tenant grant (IdP claim or API push)** | External IdP / entitlement system | TB3 (UsersTable) | High (decides a user's tenant) | Linked provider and fresh sign-in only; exactly one tenant or none; failure fails the sign-in or the call; Admin edits refused (TEN.T03, TEN.T04) |
| **Tenant upload via access point** (`Strict`) | TB1 / tenant system | TB3 (Input bucket) | High (customer docs) | Per-tenant access point policy with explicit principal and prefix denies; bucket delegation admits any access point the account owns (TEN.T02); ingest tenant check (TEN.T01) |
| **Test-set ground truth writes** | TB1 | TB3 | Medium (evaluation baselines) | Admin, Author or assigned Annotator on authored ground truth, Admin or assigned Annotator on a document with a review copy; server-built `_editHistory` provenance (RPT.T07) |
