---
title: "GenAIIDP Architecture"
description: "Detailed component architecture and data flow"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# GenAIIDP Architecture

## Flow Overview

1. Documents uploaded to Input S3 bucket trigger EventBridge events
2. Queue Sender Lambda records event in tracking table and sends to SQS
3. Queue Processor Lambda:
   - Picks up messages in batches
   - Manages workflow concurrency using DynamoDB counter
   - Starts Step Functions executions
4. Step Functions workflow runs the steps for the processing mode the `use_aws_blueprints` configuration flag selects, generating output in the Output S3 bucket
5. Workflow completion events update tracking and metrics

![Architecture Diagram](../images/IDP.UnifiedPatterns.drawio.png)

## Components

- **Storage**: S3 buckets for input documents and JSON output
- **Message Queue**: Standard SQS queue for high throughput
- **Functions**: Lambda functions for queue operations
- **Step Functions**: Document processing workflow orchestration
- **DynamoDB**: Tracking and concurrency management
- **CloudWatch**: Comprehensive monitoring and logging
- **Web UI**: Browser-based interface for document management and visualization
  - CloudFront distribution for global availability (default), or API Gateway for VPC-based hosting (see [API Gateway Hosting](./apigateway-hosting.md))
  - Cognito user authentication
  - An API Gateway REST API with a dispatcher Lambda for UI-backend interactions
- **Evaluation**: Document processing accuracy assessment system
- **Document Knowledge Base**: Optional Bedrock Knowledge Base for document querying

## Modular Design Overview

The solution uses a modular architecture with nested CloudFormation stacks, keeping a common infrastructure for queueing, tracking, and monitoring separate from the processing workflow. This design enables:

- Both processing modes sharing one set of core infrastructure, with no duplication between them
- Processing changes confined to the pattern stack, leaving queueing, tracking and the Web UI untouched
- Centralized monitoring and management across both modes
- Per-mode configuration and tuning, held in configuration rather than in the template
- Optional features that apply to both modes:
  - Document summarization (controlled by configuration `summarization.enabled` property)
    - This feature also enables the "Chat with Document" functionality
    - This feature does not use the Bedrock Knowledge Base but stores a full-text text file in S3
  - Document Knowledge Base (using Amazon Bedrock)
  - Automated accuracy evaluation against baseline data

## Stack Structure

### Main Stack (template.yaml)

The main template handles all pattern-agnostic resources and infrastructure:

- S3 Buckets (Input, Output, Working, Configuration, Evaluation Baseline)
- SQS Queues and Dead Letter Queues
- DynamoDB Tables (Execution Tracking, Concurrency, Configuration, and the Inbox
  `NotificationsTable`)
- Lambda Functions for:
  - Queue Processing
  - Queue Sending
  - Workflow Tracking
  - Document Status Lookup
  - Evaluation
  - UI Integration and API Resolvers
- The [Inbox](./web-ui.md#inbox) message store: `NotificationsTable` (one partition per
  user, a sparse `UnreadIndex` for unread counts, DynamoDB TTL for retention), exported
  to producers as the stack Output `NotificationsTableName`. Platform components post
  through the `idp_common.notifications` service; the API resolvers stack's
  Notifications resolver serves each user's own Inbox. Headless deployments omit the
  table
- CloudWatch Alarms and Dashboard
- SNS Topics for Alerts
- Web UI Infrastructure:
  - CloudFront Distribution (default) or API Gateway ([API Gateway Hosting](./apigateway-hosting.md))
  - S3 Bucket for static web assets
  - `WebUIDeployment` custom resource, which copies the release's prebuilt UI into that bucket and writes its `runtime-config.json`
- Container image delivery:
  - `ImageRepository`, the stack's own Amazon ECR repository (none when `ExternalImageRepositoryUri` names one you own)
  - `ImageBootstrap`, the custom resource that copies the release's images from the artifacts bucket into it before any function is created. Every Lambda function is an arm64 container image built when the release is published, except the bootstrap's own `ImageBootstrapFunction`; see [Container-Based Lambda Deployment](./deployment.md#container-based-lambda-deployment)
- Authentication:
  - Cognito User Pool and Client
  - Identity Pool for secure AWS resource access

The UI-facing API itself lives in the `nested/api-resolvers/` nested stack, described below.

### Nested Stacks

The main template stays under CloudFormation's per-template resource limit by
delegating whole subsystems to nested stacks. The `Created` column says which ones
every deployment creates and which are conditional:

| Logical id | Source | Created | Contents |
|---|---|---|---|
| `PATTERNSTACK` | `patterns/unified/` | Always | The Step Functions state machine and every processing Lambda for both the Blueprint and Pipeline modes, plus the pattern CloudWatch dashboard |
| `APIRESOLVERSTACK` | `nested/api-resolvers/` | Always | The API Gateway REST API and dispatcher Lambda the Web UI calls, and the resolver Lambdas behind it |
| `MULTIDOCDISCOVERYSTACK` | `nested/multi-doc-discovery/` | Always | The discovery workflow that infers blueprints from sample documents. The resources exist in every deployment and sit idle until someone starts a discovery job |
| `DMNENGINESTACK` | `nested/dmn-engine/` | Always, except on a headless stack | The DMN decision engine, a Java Lambda with SnapStart, which [routing tables](./review-routing.md#engines) with `engine: kie` and [workflows](./workflows-design.md) call |
| `DOCUMENTKB` | `nested/bedrockkb/` | `Condition: ShouldCreateDocumentKnowledgeBase` | The optional Bedrock Knowledge Base and its ingestion resources |
| `FeaturePlatformStack` | `feature-platform/main-stack-extensions/` | `Condition: IsFeaturePlatformEnabled` | The `InstalledFeatures` table and the registration/hook resolver Lambdas that third-party features call at install time |
| `WORKFLOWSSTACK` | `nested/workflows/` | `Condition: IsWorkflowsEnabled` | The [workflows](./workflows-design.md) feature: its API, trigger, step and document-signal Lambdas, its tables, and the role of the state machines it creates per workflow |

`APIRESOLVERSTACK` was historically named `nested/appsync/` with the logical id
`APPSYNCSTACK`, from when the Web UI talked to AWS AppSync. AppSync has since been
removed and the directory and logical id renamed; see
[migration-appsync-to-rest.md](./migration-appsync-to-rest.md).

For detailed information about configuration capabilities, see [configuration.md](./configuration.md).

## Unified Pattern Architecture

The solution uses a **Unified Pattern** that combines both Blueprint and pipeline processing modes into a single deployment. The `use_aws_blueprints` configuration flag (set via the UI) controls which processing path is used at runtime:

![Unified Architecture](../images/IDP.UnifiedPatterns.drawio.png)

- **Pipeline mode** (`use_aws_blueprints: false`, default) — OCR → Classification → Extraction → Assessment → Policy Rule Validation → Review Routing → Summarization → Evaluation
- **Blueprint mode** (`use_aws_blueprints: true`) — an AWS managed blueprint service, Amazon Bedrock Data Automation or [Amazon Textract Insights](./textract-insights.md) as `blueprint_service` chooses, splits, classifies and extracts: BDA Invoke → Assemble Document → Policy Rule Validation → Review Routing → Summarization → Evaluation

### Shared Processing Steps

Both modes share a common tail in the workflow:
- **Policy Rule Validation** — Checks the extracted data against the profile's policy rules (when enabled)
- **Review Routing** — Evaluates the profile's routing rules and holds the document in a review queue when one says so (see [Review Routing](./review-routing.md))
- **Summarization** — Generates document summaries using Bedrock LLM
- **Evaluation** — Compares results against ground truth baselines (when available)

### Run plans

Every run carries a **run plan** that says at which step it starts and which optional
steps it skips. The workflow's first state, `CheckRunPlan`, sends the run to its start
step; a step the run does not do is not entered and fires no hook.

| Run | Starts at | Who decides |
|---|---|---|
| A new upload | The beginning | — |
| A reprocess | The step that was chosen | The person who starts it |
| After a completed review | **Apply Review Changes**, which writes the reviewer's corrections into the document; then policy rule validation, Review Routing, summarization and evaluation | The system |
| After a completed review in which the page grouping was changed (Pipeline mode) | **Extraction**, for the sections that were added, whose pages changed or that have no extracted values; then Apply Review Changes and the steps after it | The system |
| After a review that is sent back | **Classification** in Pipeline mode, the beginning in Blueprint mode | The system |
| After a review that is removed or skipped | Policy rule validation | The system |
| After a rejected review | Nowhere: the document ends `REJECTED` without invoking a Lambda function | The system |
| Process Changes after saved edits | The first step the edits affect: classification, extraction or policy rule validation | The system |

A reviewer is not asked for a step. The dialog that finishes a review, and the
confirmation of Process Changes, list the steps the run will do before it starts. A
run that extracts sections again after a completed review passes two states after
the Pipeline assembly, `CheckReviewToApply` and `SelectAssembledDocument`, which send
it to `ApplyReviewChangesStep` before policy rule validation. See
[Reprocessing](./document-versions.md#reprocessing) and
[How a review ends](./review-queues.md#how-a-review-ends).

## Deployment

For detailed information on deploying this solution, see [deployment.md](./deployment.md).

The unified pattern is deployed as a single nested stack (`PATTERNSTACK`) containing the Lambda functions for both processing modes — the BDA branch, the pipeline branch, and the shared tail — so both paths are always present and neither needs a redeployment to switch to. There is no pattern selector parameter; the processing mode is controlled entirely by the `use_aws_blueprints` configuration flag set via the UI.

> **Note**: The separate Pattern 1 and Pattern 2 deployments have been deprecated in favor of this unified architecture. See [pattern-1.md](./pattern-1.md) and [pattern-2.md](./pattern-2.md) for historical reference.

## Integrated Monitoring

The solution creates an integrated CloudWatch dashboard that combines metrics from the main stack and the pattern stack:

1. The main stack creates a dashboard with core metrics:
   - Queue performance
   - Overall workflow statistics
   - General error tracking
   - Resource utilization

2. The pattern stack creates one dashboard covering both processing modes:
   - OCR performance
   - Classification metrics
   - Extraction stats
   - Model-specific metrics
   - BDA API and job-execution metrics

3. The `DashboardMerger` Lambda function combines these two dashboards

Because both branches are always deployed, the widgets for both modes are always
present; a mode you are not using reads as flat rather than as absent. See
[monitoring.md](./monitoring.md#mode-specific-monitoring) for the per-mode widget
groups.

For detailed information about monitoring capabilities, see [monitoring.md](./monitoring.md).

## Web UI Architecture

The solution includes a React-based web user interface for document management and visualization:

![Web UI](../images/WebUI.png)

For detailed information about the Web UI, its features, and usage, see [web-ui.md](./web-ui.md).

1. **Authentication**: Amazon Cognito provides secure user authentication and authorization
   - Admin users are created during deployment
   - Optional self-signup can be enabled with domain restrictions
   - Identity pools provide secure, temporary AWS credentials

- **Content Delivery**: CloudFront distribution serves the static web assets (default), or API Gateway (as an S3 proxy on the existing REST API) for VPC-based hosting (see [API Gateway Hosting](./apigateway-hosting.md))
   - Global availability and low latency (CloudFront) or private network access (API Gateway with `ApiGatewayVisibility=PRIVATE`)
   - WAF integration for added security (optional)
   - Geographical restrictions can be applied

3. **API Layer**: An API Gateway REST API connects the UI to backend services
   - Every UI operation goes through a single `POST /op/{field}` route, integrated
     with a dispatcher Lambda that validates the request's argument shape and
     forwards it to the resolver Lambda registered for that field
   - A Cognito user-pool authorizer on the method authenticates the caller and
     rejects an unauthenticated request with 401 before any Lambda runs;
     **authorization** is then enforced inside each resolver from the caller's
     `cognito:groups` claim, returning 403 for an authenticated user who lacks the
     required group
   - Status changes reach the UI by polling (`src/ui/src/hooks/use-polling.ts`),
     which pauses while the browser tab is hidden, rather than by a push
     subscription
   - Companion-chat tokens are the one exception to the single route: they stream
     from a dedicated Lambda Function URL (`InvokeMode=RESPONSE_STREAM`) that the
     browser reads directly, signing the request with SigV4 using Cognito
     identity-pool credentials
   - REST (API Gateway v1) rather than HTTP API (v2), because only REST supports a
     PRIVATE endpoint type and a WAFv2 web ACL on the stage — both of which this
     solution needs for private-network and GovCloud deployments

   The GraphQL schema at `nested/api-resolvers/src/api/schema.graphql` is retained,
   but no GraphQL service evaluates it. It is a typed contract: the UI generates
   its TypeScript types from it, the build generates the dispatcher's argument
   validation spec from it, and `make api-test-static` checks the per-resolver
   group requirements against it. See
   [migration-appsync-to-rest.md](./migration-appsync-to-rest.md) for the full
   before-and-after and [rbac.md](./rbac.md) for the authorization model.

4. **Document Operations**: The UI supports:
   - Document upload and S3 presigned URL generation
   - Status tracking and results visualization
   - Configuration management
   - Knowledge base querying (when enabled)

## Optional Features

### Document Summarization

When enabled via the configuration `summarization.enabled` property (default: true), the solution provides document summarization in both processing modes:

- Summarization is a dedicated step in the shared tail, using Bedrock models, so it runs the same way whichever mode produced the extraction
- Summarization provides a concise overview of the document content
- Results can be viewed in the Web UI and downloaded or printed
- Configuration settings control summarization behavior

### Document Knowledge Base

The solution optionally integrates with Amazon Bedrock Knowledge Base:

- Processed documents are indexed in a knowledge base
- Enables natural language querying of document content
- Supports various Bedrock models (Amazon Nova, Anthropic Claude)
- Exposed to the UI as operations on the REST API, so knowledge-base queries use
  the same authenticated route as every other UI operation

For detailed information about the Knowledge Base integration, see [knowledge-base.md](./knowledge-base.md).

### Accuracy Evaluation

The solution includes a comprehensive evaluation system:

1. **Baseline Data**: Ground truth data stored in the evaluation baseline bucket
2. **Automatic Evaluation**: When enabled, each processed document is automatically evaluated against baseline data if available
3. **Metrics**: 
   - Extraction accuracy for key-value pairs
   - Classification accuracy across document types
   - Summarization quality assessment
4. **UI Integration**: Results visualized in the web interface
5. **CloudWatch Metrics**: Aggregated accuracy metrics for monitoring

For detailed information about the evaluation system, see [evaluation.md](./evaluation.md).

### Bedrock Guardrails Integration

The solution supports optional Amazon Bedrock Guardrails integration:

- Define content boundaries for Bedrock model outputs
- Apply guardrails to all Bedrock model interactions in both processing modes
- Support for all Guardrail policy types, including content filters, topic restrictions, PII detection, and [Automated Reasoning Checks](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-automated-reasoning.html) for formal verification of model outputs
- Support for both DRAFT and versioned guardrails
- Configuration parameters:
  - `BedrockGuardrailId` - ID of an existing Bedrock Guardrail
  - `BedrockGuardrailVersion` - Version of the guardrail to use (e.g., DRAFT, 1, 2)
- The guardrail is applied to:
  - Extraction, both the standard and the agentic modes
  - Summarization (when enabled)
  - Rule validation
  - Chat with Document, the Agent Companion chat and the analytics agents
  - Discovery, both single-document and multi-document
  - Knowledge Base interactions (when enabled)
- It is not applied to these steps, each for its own reason:
  - **Classification.** Applying the guardrail broke classification when guardrail
    support was added, so it is disabled for that function. The failure mode was not
    recorded and has not been re-measured.
  - **OCR with the Bedrock backend**, **assessment** and **LLM evaluation**. Their
    model output is page text, a confidence document and a match verdict, which the
    next step reads directly. A guardrail intervention would put the guardrail's
    blocked-output message in its place. They have never sent the guardrail, and
    enabling it is a behaviour change that has not been measured.
  - **Embeddings** for multi-document discovery and for section classification
    with `section_classification.method: embeddings`, which return vectors rather
    than text.
  - **Rule authoring** in the configuration editor, which translates rule text an
    administrator types rather than document text.
- OpenAI GPT-5.x models are served through the Responses API on the
  `bedrock-mantle` endpoint, and their requests do not carry the guardrail on any
  step. When a guardrail is configured, the first such request in each Lambda
  process logs a warning saying so.
- Which model calls apply the guardrail is enforced by
  `scripts/tests/test_model_call_guardrail.py`. It finds every Bedrock model call in
  the main stack's Lambda and library code, and every Lambda in the main stack and
  its nested stacks that may invoke a model. Each one must apply the guardrail or be
  listed with its own reason. Separately deployed extensions, such as the feature
  platform's, are outside that check.

### Malware Scanning on Ingest

Bedrock Guardrails inspect the text sent to and returned by a model. They do not
read the uploaded file, so they cannot detect a malicious PDF or Office document,
whose payload is in the file's structure rather than its extracted text. A
separate, optional control covers that: Amazon GuardDuty Malware Protection for
S3 scans each upload, and the pipeline admits the document only once the verdict
is clean.

- Off by default. Enabled with the `MalwareScanning` parameter —
  `CREATE_PLAN` has the stack create the GuardDuty protection plan, `GATE_ONLY`
  gates on a plan a central security account manages.
- The gate runs **before** the Step Functions execution starts, so a refused
  document never reaches OCR, page rendering or Bedrock, and never occupies a
  concurrency slot.
- Three document statuses: `MALWARE_SCANNING` while the verdict is outstanding,
  `QUARANTINED` for a detection, `MALWARE_SCAN_FAILED` when GuardDuty could
  return no verdict and the policy fails closed.
- The verdict is recorded on the document — scan status, result, threat name,
  skip reasons, timestamp — and shown in the web UI on the document itself,
  including on clean documents.
- Policy lives in the configuration (`malware_scanning.on_unscannable`,
  `malware_scanning.alert_on_block`) so it is versioned and editable in the
  Visual Editor; the `AllowUnscannableDocuments` stack parameter is a ceiling
  over it.

For the full design, the operational detail and what the gate does **not** cover,
see [malware-scanning.md](./malware-scanning.md).

### Post-Processing Lambda Hook

The solution supports an optional post-processing Lambda hook integration:

- Automatically triggered via EventBridge after a document is successfully processed
- Configured via the `PostProcessingLambdaHookFunctionArn` parameter
- Enables custom downstream processing of document extraction results
- Can be used for integration with other systems such as:
  - Enterprise document management systems
  - Business process workflows
  - Data analytics pipelines
  - Custom notification systems
- Receives the document processing details and output location

For comprehensive implementation guidance, use cases, and code examples, see [post-processing-lambda-hook.md](./post-processing-lambda-hook.md).

Note that this stack parameter is a different mechanism from the `postprocessing`
**pipeline hook** described in the next section, despite the similar name. This one
fires asynchronously via EventBridge *after* the Step Functions execution has
finished and receives a snapshot of the document it cannot change; the pipeline hook
runs *inside* the workflow and can return a modified document.

## Extension Points

Three mechanisms let you add behaviour to a deployment without forking the
templates or the pipeline code. They operate at different layers and solve
different problems, so the first question is which layer your change belongs at.

### Pipeline hooks — change what happens to a document

A pipeline hook is your own Lambda, invoked synchronously at a named point in the
Step Functions workflow, that can read and optionally rewrite the document as it
passes through. Seven hook points exist:

| Hook point | Fires |
|---|---|
| `preprocessing` | Before any processing, on the raw input |
| `postOcr` | After OCR, before classification |
| `postClassification` | After classification, before extraction |
| `postExtraction` | After extraction |
| `postRuleValidation` | After rule validation |
| `postSummarization` | After summarization |
| `postprocessing` | After evaluation, as the workflow's last step |

Four of the seven fire in both Blueprint and pipeline modes, for two different reasons.
`preprocessing` is the first state of a run that starts at the beginning, so it runs
before the `use_aws_blueprints` choice is made and even when OCR is disabled. The two branches
rejoin at policy rule validation, so `postRuleValidation`, `postSummarization` and
`postprocessing` all sit on the shared tail. A hook fires only on a run that does its
step: a run that starts later (a reprocess from a later step, the run after a
completed review) does not fire the hooks of the steps before its start. Only `postOcr`,
`postClassification` and `postExtraction` are on the pipeline branch alone; a
Blueprint-mode document never reaches them. All seven are dispatched by a
single `PipelineHooksDispatcherFunction` in the pattern stack, which invokes your
Lambda, applies its response, and enforces the guardrails; you never wire a state
machine transition yourself. A hook returns its changes under the
`updatedDocument` key (`idp_common.hooks.UPDATED_DOCUMENT_KEY`), and a
`preprocessing` hook may additionally return `halt=True` to stop the document
before any work is spent on it. Every hook point is inert unless enabled in the
active configuration profile, which means a hook can be turned on, retargeted, or
switched off by activating a different profile — no redeployment.

Reach for a pipeline hook when the document itself needs to change: redacting PII
before extraction, calling a third-party enrichment service, or gating documents
that fail a business precondition. The helpers live in
`lib/idp_common_pkg/idp_common/hooks/` and the dispatcher in
`patterns/unified/src/pipeline_hooks_function/`. See
[feature-platform.md](./feature-platform.md#pipeline-hooks).

### Feature Platform — add a whole feature, including UI

A Feature Platform feature is a separate CloudFormation stack that a customer
deploys alongside an existing IDP stack and that registers itself with the host at
install time. Its `ui-deployer/` custom resource copies the feature's UMD bundle
into the host's Web UI bucket so the feature's screens appear in the running UI,
then calls the host's registration Lambdas — `RegisterFeature`,
`RegisterFeatureHooks` and `ApplyFeatureConfigPreset` — by direct
`lambda:InvokeFunction` on ARNs the host exports as
`<MainStackName>-RegisterFeatureFunctionArn` and siblings. Registration records the
feature in the host's `InstalledFeatures` DynamoDB table, optionally binds the
feature's own Lambda to one of the pipeline hook points above, and optionally seeds
configuration defaults. Uninstalling reverses each step.

Reach for the Feature Platform when the addition is a product rather than a step:
it has its own screens, its own resources, its own lifecycle, and is installed and
removed independently of the host stack. Nothing in the host template needs to
change to accept one. See
[feature-platform-developer-guide.md](./feature-platform-developer-guide.md).

### `idp_common` extras — compose the library a Lambda actually needs

`lib/idp_common_pkg` is published as a single distribution with optional
dependency groups, so each Lambda installs only the subpackages it uses and stays
within Lambda's package-size limits. A Lambda's `requirements.txt` names the
extras it needs, for example `../../lib/idp_common_pkg[extraction,docs_service]`.
The available extras are `core`, `ocr`, `classification`, `extraction`,
`assessment`, `evaluation`, `rule_validation`, `reporting`, `agents`, `synthesis`,
`docs_service`, `multi_document_discovery`, `code_intel`, `image`, and `all`.

This is the extension point for adding a capability *to the library*: a new
service module goes in its own subpackage with its own extra, and only the
functions that opt in pay for its dependencies. Always install from the local
checkout rather than by bare name — the package names belong to unrelated parties
on public PyPI. See [dependency-confusion.md](./dependency-confusion.md).

> An `appsync` extra is still declared for backward compatibility with
> out-of-tree code that referenced it. It is vestigial: the module it existed for
> was removed with AppSync and no `requirements.txt` in this repository installs
> it.

### Two narrower substitution points

Beyond the three above, two smaller seams are worth knowing about because they
avoid writing a hook for what is really a swap:

- **`model_id: "LambdaHook"`** replaces a Bedrock model call with your own Lambda
  for an individual pipeline step, receiving a Converse-shaped payload. Use it to
  plug in a non-Bedrock OCR or inference provider. See
  [lambda-hook-inference.md](./lambda-hook-inference.md).
- **`PostProcessingLambdaHookFunctionArn`**, described in the previous section,
  delivers a completed document to a downstream system asynchronously.

## Additional Documentation

- [classification.md](./classification.md) - Details on document classification capabilities
- [extraction-and-confidence.md](./extraction-and-confidence.md) - Details on data extraction, confidence, and geometry capabilities
- [troubleshooting.md](./troubleshooting.md) - Troubleshooting guidance and common issues
