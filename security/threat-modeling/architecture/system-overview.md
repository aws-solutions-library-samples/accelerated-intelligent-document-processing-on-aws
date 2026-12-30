# System Overview

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 3.12 |
| **Last Updated** | 2026-12-29 |
| **Applies to release** | v0.7.1 |
| **Classification** | Internal |
| **System Name** | GenAI Intelligent Document Processing (IDP) Accelerator |

> **v3.0 architecture update.** This document was rewritten for the v0.6 line.
> Material changes from v2.0: **AWS AppSync is fully removed** (replaced by an
> API Gateway REST API + polling + a Lambda Function URL for chat streaming);
> **ALB Web UI hosting is removed** (replaced by API Gateway S3-proxy hosting);
> **Amazon A2I / SageMaker HITL is removed** (replaced by a built-in review
> portal in the Web UI); and the **Feature Platform**, **Jobs API**, and
> **preprocessing hook** are new trust-boundary-crossing surfaces.

> **Sources.** The sections below are taken from `template.yaml`, the nested
> stacks it deploys (`patterns/unified`, `nested/api-resolvers`, `nested/bedrockkb`,
> `nested/multi-doc-discovery`, the feature-platform main-stack extensions, and
> `nested/workflows`, deployed only with `EnableWorkflows=true`),
> `patterns/unified/statemachine/workflow.asl.json`,
> `scripts/api_rbac_expectations.yaml`, the dispatcher / queue-processor /
> review-queue / MCP interceptor source, the Terraform translator
> (`terraform/translator`), `lib/idp_sdk/idp_sdk/_core/terraform_deploy.py`, and,
> for the publish, image delivery and upgrade path, `lib/idp_sdk/idp_sdk/_core/publish.py`,
> `image_bootstrap_handler.py`, `oci_ecr.py`, `upgrade.py`, `src/lambda/upgrade_neutraliser`
> and `src/lambda/webui_deployer`. The
> main user pool has **five** role groups and one capability group; **249** operations are declared for the
> dispatcher, 42 of them the Workflow API's and routable only with
> `EnableWorkflows=true`, with the group distribution in §5 taken from
> `scripts/api_rbac_expectations.yaml`; §5 names what each layer does *not* cover;
> §5.2 covers the three non-REST authenticated entry points (chat streaming, the
> Jobs API and the MCP gateway), §5.3 admission control and §5.4 the review-queue
> surface; §6 states encryption per store; §7 covers the two deployment routes
> (CloudFormation and the experimental Terraform module), §7.1
> deployment-time privilege, §7.2 the Terraform route and §7.3 how a release's
> images and web UI reach a stack and how an in-place upgrade from a release with
> zip functions is kept from running the old release's Deletes. Where a gap's fix is in flight it is cited by issue
> number and marked **pending** — a pending fix is not a control, and nothing below
> should be read as one.

## 1. System Purpose

The GenAI IDP Accelerator is an AWS-deployed intelligent document processing solution that automates the extraction, classification, and analysis of information from documents using generative AI. It provides a configurable, serverless pipeline that processes documents through multiple stages—preprocessing, OCR, classification, extraction (with integrated confidence and bounding-box geometry), rule validation, summarization, and evaluation—with optional human-in-the-loop (HITL) review.

## 2. Unified Architecture

The system uses a **unified deployment model** with two processing modes selectable at runtime via the `use_aws_blueprints` configuration flag (`use_bda` is still accepted and read as it):

- **Pipeline Mode** (`use_aws_blueprints: false`, default): Uses Amazon Textract (or Bedrock LLM OCR, BDA-as-OCR or Textract Insights) for OCR and Amazon Bedrock foundation models (Claude, Nova, OpenAI GPT-5.x via `bedrock-mantle`) for classification, extraction, and confidence; optionally a customer-deployed decision model (a `GENAIIDP-*` Lambda function) names sections under split-then-classify or scores extracted values.
- **Blueprint Mode** (`use_aws_blueprints: true`, formerly BDA mode): hands OCR, splitting, classification and extraction to an AWS managed blueprint service chosen by `blueprint_service` — Amazon Bedrock Data Automation (the default) or, since v0.7.0, Amazon Textract Insights — with results mapped back into the standard pipeline output format.

Both modes share common infrastructure for document ingestion, preprocessing, queueing, tracking, human review, rule validation, evaluation, reporting, and the web UI.

```mermaid
flowchart TD
    subgraph Ingestion
        S3Input[S3 Input Bucket] --> EB[EventBridge]
        EB --> QS[Queue Sender Lambda]
        GD[GuardDuty Malware Protection<br/>optional] -.->|verdict via EventBridge| QS
        QS --> SQS[SQS Queue]
        SQS --> QP[Queue Processor Lambda]
    end

    subgraph Processing
        QP --> SF[Step Functions State Machine]
        SF --> Pre[Preprocessing Hook]
        Pre --> Decision{use_aws_blueprints?}

        Decision -->|false| Pipeline[Pipeline Mode]
        Decision -->|true| BDA[BDA Mode]

        subgraph Pipeline[Pipeline Mode]
            OCR[Textract / BDA OCR] --> Classification[Bedrock Classification]
            Classification --> Extraction[Bedrock Extraction + Confidence + Geometry]
        end

        subgraph BDA[BDA Mode]
            BDAInvoke[BDA Invoke] --> BDAProcess[BDA Process Results]
        end
    end

    subgraph SharedTail[Shared Processing Tail]
        Pipeline --> HITL[HITL Check]
        BDA --> HITL
        HITL -->|review queue on| Hold[HITL_IN_PROGRESS<br/>finalize run after review]
        HITL --> RuleVal[Rule Validation]
        RuleVal --> PostHook[Post-Rule-Validation Hook]
        PostHook --> Summary[Summarization]
        Summary --> Eval[Evaluation]
    end

    subgraph Output
        Eval --> S3Output[S3 Output Bucket]
        Eval --> DDB[DynamoDB Document Table]
        Eval --> Reporting[Reporting / Athena]
    end
```

> **Note on the preprocessing hook.** `preprocessing` runs *first*, before the
> BDA/pipeline routing, so it fires in both modes and even when OCR is
> disabled. It operates on the source document itself and may return
> `halt: true` to end the execution. This is the extension point the bundled
> **PII Anonymization** feature consumes. See HOOK.T06 and PII.T01–T03.

## 3. Key Components

### 3.1 Infrastructure Layer

| Component | Service | Purpose |
|-----------|---------|---------|
| **Input/Output Storage** | Amazon S3 (13 buckets in `template.yaml`; `EnableWorkflows=true` adds none since v0.7.0, when the DMN engine became a container image and `EngineArtifactBucket` was removed; a Terraform deployment adds the custom-resource bridge's bucket, and one that had the Feature Platform's extension Terraform runner, removed in 0.7.1, keeps the runner's retained state bucket); with `SectionVectorSearch=ENABLED` (v0.7.1, off by default, Pipeline mode only, left out of the GovCloud and headless templates) also an Amazon S3 Vectors vector bucket and index of the stack's own (`SectionVectorBucket`, `SectionVectorIndex`), which hold section embeddings rather than objects | Document upload, processing output, configuration, reporting, test sets, evaluation baseline, Web UI assets, section embeddings |
| **Container images** (v0.7.0) | Amazon ECR (`ImageRepository`, one per stack that owns images; none with `ExternalImageRepositoryUri`) | Every Lambda function except the inline `ImageBootstrapFunction` is an arm64 image pulled by digest; `ImageBootstrap` copies the release's images in from the artifacts bucket before any function is created (§7.3) |
| **Document Queue** | Amazon SQS (20 queues incl. DLQs) | Decouples ingestion from processing; manages throughput |
| **Event Routing** | Amazon EventBridge | S3 events → Lambda, Step Functions status tracking, GuardDuty malware verdicts → queue sender (when `MalwareScanning` is on), scheduled sweepers; the Output bucket also sends every object event to the default bus for external consumers of `review/status.json`, consumed in the stack only when `EnableWorkflows=true`, by the workflows stack's `DocumentResultRule` (run manifests, `review/status.json` and `cases/` results); with workflows on, Input-bucket objects under `workflow-intake/` start workflow cases (`WorkflowIntakeRule`) |
| **Workflow Orchestration** | AWS Step Functions (5 state machines) | Multi-step document processing, agentic shard Distributed Map, and, for a document of more than 30 sections (v0.7.1), the extraction, assessment and policy-rule-validation section loops as Distributed Maps whose sections run as child executions of the same state machine, with their results written to the working bucket's `map_results/` prefix; with `EnableWorkflows=true` the Workflow API also creates one STANDARD state machine per compiled workflow revision (`<StackName>-wf-<workflowId>-r<n>`) at run time, which CloudFormation does not create and does not delete with the stack |
| **Document Tracking** | Amazon DynamoDB (17 tables across the parent and nested stacks; 20 with `EnableWorkflows=true`) | Tracking, Concurrency, Configuration, Users, Agent, ChatSessions, ChatMessages, **`ChatSessionOwnersTable`** (the owner of each chat session id), IdHelperChatMemory, **`McpCredentialsTable`** (the MCP service-credential registry, when `EnableMCP=true`), DiscoveryTracking, BootstrapTracking, **`HITLTable`** (review queues, items, drafts, history), **`NotificationsTable`** (each user's Inbox), plus ChatDocumentSessions, BDAMetadata and InstalledFeatures in nested stacks, and, with workflows on, `WorkflowsTable`, `CasesTable` and `PoliciesTable`; a Terraform deployment that had the extension Terraform runner keeps `ExtensionTerraformRunsTable`, which nothing reads or writes since the runner was removed in 0.7.1 |
| **UI API Layer** | **Amazon API Gateway REST** (`POST /op/{field}`) | Single Cognito-authorized route + dispatcher to resolver Lambdas; with `EnableWorkflows=true` the Workflow API's operations are dispatcher fields on the same route, plus a separate SigV4-only REST API (`WorkflowsIamApi`) for service callers |
| **Chat Streaming** | **AWS Lambda Function URL** (`AuthType=AWS_IAM`, `RESPONSE_STREAM`) | SSE token-delta streaming for the two chat flows |
| **Jobs API** (optional) | Amazon API Gateway REST (PRIVATE) | `EnableJobsApi=true`: `/jobs` endpoints for machine-to-machine batch submission |
| **Edge / WAF** | CloudFront, optional WAFv2 (REGIONAL) | SPA delivery with a content security policy in both hosting modes; optional IP allow-list WebACL on the REST API stage, whose requests are logged to `aws-waf-logs-<StackName>-api` (`ApiWafLogGroup`, KMS-encrypted) |
| **Authentication** | Amazon Cognito (2 user pools + 1 identity pool) | Main user pool (**5 RBAC groups**: Admin, Author, Reviewer, Annotator, Viewer), which also holds the MCP app clients (`ExternalAppClient` for signed-in users, `MCPConnectorClient` and each Admin-created client-credentials app); Identity Pool mints the SigV4 credentials the chat Function URL requires; separate M2M pool for the Jobs API. The main pool's invitation, verification and password-reset emails go through Cognito's own sender, or, with `CognitoEmailSesIdentityArn` (v0.7.1), through that verified Amazon SES identity as the sending account, from `CognitoEmailFromAddress` when set; the stack grants no SES permission, and the identity's owner then controls the sender of those emails |
| **Secrets** | AWS Secrets Manager (CMK-encrypted) | With `EnableMCP=true`: the stack-created MCP clients' IDs and secrets (`McpConnectorClientSecret`, `McpUserClientSecret`, published as the ARNs `MCPConnectorClientSecretArn` and `MCPClientSecretArn`, never as values), one secret per Admin-created MCP credential under `<StackName>/mcp/credentials/`, and the key that signs MCP caller identities (`McpCallerSigningSecret`) |
| **Encryption keys** | AWS KMS customer-managed key | One deployment CMK — the stack-owned `CustomerManagedEncryptionKey` (`EnableKeyRotation: true`, retained on stack deletion), or since v0.6.16 a key the customer supplies through `CustomerManagedKmsKeyArn`, in which case the stack creates none — used, since v0.7.0, by every bucket except the S3 access-log bucket, the section-vector bucket when it exists (whose key policy also admits the S3 Vectors indexing service; a supplied key needs that statement in its own policy), every DynamoDB table (`InstalledFeaturesTable` included), the SQS queues, the Secrets Manager secrets, the image repository, the sealed page tokens of paged API listings, and every explicitly declared log group of the main stack and its nested stacks except `ImageBootstrapLogGroup`, which the key's own creation waits for (§6); the optional bastion host adds a second key of its own |
| **Compute** | AWS Lambda (140+ functions, every one an arm64 container image except the inline `ImageBootstrapFunction` of each image-owning stack; no Lambda layer) | Processing logic, API resolvers, agents, hooks |
| **Monitoring** | Amazon CloudWatch | Alarms, dashboards, KMS-encrypted log groups |

### 3.2 AI/ML Services

| Service | Usage |
|---------|-------|
| **Amazon Bedrock** | Foundation models (Claude 3.x–5, Nova) for classification, extraction, confidence, summarization, agent chat |
| **Amazon Bedrock (`bedrock-mantle`)** | OpenAI GPT-5.x (Sol/Terra/Luna) via the OpenAI Responses API — a **non-Anthropic model family** reachable with document content (see PM.T08) |
| **Amazon Bedrock Data Automation (BDA)** | Whole-pipeline processing (Blueprint mode) **or** OCR-only engine (`ocr.backend: bda`) |
| **Amazon Textract** | OCR (DetectDocumentText, AnalyzeDocument incl. `TABLES`/`LAYOUT`) |
| **Amazon Bedrock Knowledge Bases** | RAG retrieval over OpenSearch Serverless or S3 Vectors |
| **Amazon Bedrock AgentCore** | MCP Gateway (external tool access) and AgentCore Runtime (e.g. Test Set Generator) |
| **Decision models** (optional) | A customer-deployed Lambda function named `GENAIIDP-*` (for example the Strands Decider) answering System One yes/no or choice questions with page images, for section classification (`section_classification.method: decision_model`) and extraction confidence (`extraction.confidence.method: decision_model`); a TB6 component, invoked by `idp_common.decision_model.invoker` |
| **Amazon Athena / Glue** | SQL analytics over processed document data |

### 3.3 Application Features

| Feature | Description | Key Services |
|---------|-------------|--------------|
| **Web UI** | React/Cloudscape SPA for configuration, monitoring, review; since v0.7.0 built once when the release is published, with no stack value compiled in, and deployed by the `WebUIDeployment` custom resource, which writes the stack's values to `runtime-config.json` beside `index.html` (§7.3) | CloudFront **or** API Gateway S3 proxy, S3, REST API, Cognito |
| **Agent Analysis** | Multi-agent AI for interactive document analysis; the Analytics agent's Python runs in an AgentCore Code Interpreter session behind a code check and a run-time guard (AGT.T02), and the session is stopped when each answer ends | Bedrock, Athena, AgentCore |
| **Section search** (v0.7.1, `SectionVectorSearch=ENABLED` plus `classification.section_vectors.enabled` on a profile) | The classification step embeds each section's first page images with Cohere Embed v4 and writes the vectors to the stack's S3 Vectors index; the Analytics agent's `search_document_sections` tool queries it and returns only sections of documents the caller may read (their configuration-profile scope, checked again against each hit's tracking row, and the Test Studio rule), and refuses a turn with no recorded caller. Vectors are replaced on reprocess, deleted with the document, and swept daily after the tracking row expires (`SectionVectorSweepFunction`) | Bedrock, S3 Vectors, Lambda |
| **Companion Chat** | Multi-turn conversational AI with SSE streaming | **Lambda Function URL**, Bedrock, DynamoDB |
| **MCP Integration** | MCP server for external clients (`EnableMCP`, default `false`): tools act as the signed-in caller or as an Admin-managed service credential, with that principal's role and configuration scope; plus External MCP agents in chat, opt-in per conversation | AgentCore Gateway, gateway interceptor Lambda, MCP handler Lambda, Cognito app clients, Secrets Manager, DynamoDB (`McpCredentialsTable`) |
| **RBAC** | **5-group** role-based access control, plus config-version scope (`allowedConfigVersions`) and test-set scope (`allowedTestSets`) | Cognito Groups, resolver Lambdas |
| **Human Review (HITL)** | **Built-in review in the Web UI** (no A2I/SageMaker): the legacy Reviewer flow, and **review queues** (v0.6.13) worked by eligible Annotators with Admin supervision, a per-user Inbox, a second (finalize) execution per reviewed document, and Admin/Reviewer bulk operations (Bulk Skip All Reviews as background jobs, Send to review) — see §5.4 | REST API, DynamoDB (`HITLTable`, `NotificationsTable`), S3, SQS (`BulkReviewJobQueue`), Step Functions |
| **Malware scanning** (optional) | GuardDuty Malware Protection for S3 holds each upload at ingest until a verdict arrives; `QUARANTINED` and `MALWARE_SCAN_FAILED` documents never start a workflow (PM.T09) | GuardDuty, EventBridge, Lambda |
| **Configuration prefix mappings** | An Input-bucket prefix decides a document's Configuration Profile and so its visibility partition; Admin-only CRUD (AUTH.T07) | DynamoDB, Lambda |
| **Discovery** | AI-driven configuration generation from sample documents | Bedrock, Lambda, multi-doc-discovery ECR container |
| **SDK/CLI** | Programmatic access for automation and integration | Python packages; the operator's AWS credentials (IAM), with Cognito sign-in only for commands that act as a user, such as `tenancy verify` |
| **Knowledge Base** | Document Knowledge Base over the Output bucket, queried by users through `queryKnowledgeBase` | Bedrock KB, OpenSearch Serverless / S3 Vectors |
| **Pipeline Hooks** | `preprocessing` + per-step `postHook` extensibility | Lambda, customer-managed code |
| **Feature Platform / Extensions** | Installable extensions that inject **UI bundles into the host SPA origin** and register their own APIs; an extension's catalog entry may carry translated names and descriptions, which the UI renders as text. With `FeaturePlatformSimulatorControlEndpoint` and `FeaturePlatformSimulatorControlFunctionArn` (v0.7.1, a test aid for a marketplace simulator) the Feature Platform resolver SigV4-signs its Unsubscribe call to that IAM-authorized function URL and holds `lambda:InvokeFunctionUrl` and `lambda:InvokeFunction` on that one function only | S3 (WebUIBucket), CloudFormation, Lambda |
| **PII Anonymization** | Bundled preprocessing extension that redacts PII pre-inference | Bedrock, S3, DynamoDB (mapping table) |
| **Document Versions** | Immutable per-run snapshots with pinned S3 object versions | S3 versioning, DynamoDB |
| **Test Studio** | Test sets, document browser, **ground-truth visual editor** | REST API, Lambda, S3 (TestSetBucket) |
| **Test Set Generator** | Synthetic labeled test-set generation | AgentCore Runtime, Bedrock |
| **Reporting** | Analytics database with Athena, Glue, Parquet | S3, Glue, Athena |
| **Rule Validation** | Configurable business rule checks on extracted data | Lambda, Bedrock |
| **Evaluation** | Automated accuracy measurement against ground truth | Lambda, S3 |
| **Quick Start** | Conversational config bootstrap agent; Admin-only, and off on the server when `EnableQuickStartWidget=false` (v0.6.16) | Bedrock, AgentCore |
| **Review routing** (v0.6.16) | A per-profile routing table, Admin-only to change and importable from DMN, decides whether a processed document is held for review and in which production queue, or runs again under another profile or with other settings; tables at hook points after OCR, classification, extraction and policy rule validation can also run it again, or change the settings of its later steps; review outcomes include send-back for reprocessing (HITL.T06) | Lambda, DynamoDB (`HITLTable`), Step Functions |
| **Document attributes** (v0.6.16) | Uploader-supplied key-value pairs carried from upload to results and the post-processing hook (PM.T10) | S3 metadata, DynamoDB |
| **Workflows** (preview, `EnableWorkflows=true`) | Workflow definitions and rule sets compiled to Step Functions state machines that process documents under a profile, wait for a matched document, evaluate DMN decisions on an Apache KIE engine, look up policies, totals and JSON records, ask a person through a review-queue item, call one configured Bedrock inference profile, and send to SQS queues tagged as workflow targets (WF.T01–WF.T07) | Step Functions, Lambda (including a Java DMN engine), DynamoDB, S3, EventBridge, SQS, API Gateway (SigV4), Bedrock |
| **Decision models** | Optional classification and extraction-confidence calls to a deployment-named decision model, including the Strands Decider extension, whose image is built at publish time (HOOK.T08 to HOOK.T10, FEAT.T06) | Lambda, ECR |

## 4. Trust Boundaries

```mermaid
flowchart TD
    subgraph TB1[Trust Boundary: Internet / End User]
        Browser[Web Browser]
        CLI[SDK/CLI Client]
        M2M[M2M Clients / External MCP]
    end

    subgraph TB7[Trust Boundary: Deployment / IaC]
        Deployer[Deploying principal: CloudFormation or Terraform apply]
        TFState[Terraform state + idp-terraform working directory]
        Label[Read-only label stack + resource directory object]
        Publisher[Publishing principal: idp-cli publish]
        Artifacts[Artifacts bucket: templates, OCI image layout, web UI zip, module]
        Boot[ImageBootstrap + WebUIDeployment + UpgradeNeutraliser]
        Repo[Stack ECR repository, or ExternalImageRepositoryUri]
    end

    subgraph TB2[Trust Boundary: AWS Edge]
        CF[CloudFront Distribution]
        Cognito[Cognito User Pools]
        WAF[Optional WAFv2 IP allow-list]
    end

    subgraph TB3[Trust Boundary: AWS Account - Application Layer]
        APIGW[API Gateway REST: POST /op/field]
        Disp[HTTP API Dispatcher Lambda]
        FURL[Lambda Function URL: chat SSE]
        JobsAPI[Jobs API PRIVATE]
        S3Buckets[S3 Buckets]
        Lambda[Resolver + Processing Lambdas]
        SFN[Step Functions]
        SQS[SQS Queue]
        DDB[DynamoDB Tables]
        EB[EventBridge]
    end

    subgraph TB4[Trust Boundary: AWS Managed AI Services]
        Bedrock[Amazon Bedrock - Anthropic/Nova]
        Mantle[Bedrock Mantle - OpenAI GPT-5.x]
        Textract[Amazon Textract]
        BDA[Bedrock Data Automation]
        BedrockKB[Bedrock Knowledge Bases]
        AgentCore[Bedrock AgentCore Gateway + Runtime]
    end

    subgraph TB3b[Application Layer: MCP path]
        Interceptor[MCP identity interceptor Lambda]
        MCPHandler[MCP handler Lambda]
        Secrets[Secrets Manager: MCP client secrets + caller-signing key]
    end

    subgraph TB5[Trust Boundary: Analytics Layer]
        Athena[Amazon Athena]
        Glue[AWS Glue]
        OpenSearch[OpenSearch Serverless / S3 Vectors]
    end

    subgraph TB6[Trust Boundary: Customer-Managed Extensions]
        HookLambda[Pipeline Hook Functions]
        CustomMCP[Custom MCP Agents]
        Decider[Decision model Lambda GENAIIDP-*]
        FeatStack[Installed Feature Stacks]
        FeatBundle[Feature UI Bundles - run in host SPA origin]
    end

    Browser --> CF --> APIGW
    Browser --> WAF --> APIGW
    Browser --> CF --> S3Buckets
    Browser -->|SigV4 Cognito Identity Pool| FURL
    CLI --> Cognito --> APIGW
    M2M -->|client_credentials| JobsAPI
    M2M -->|Cognito access token| AgentCore
    AgentCore -->|validated token| Interceptor
    Interceptor -->|signed caller block| AgentCore
    AgentCore --> MCPHandler
    Interceptor --> Secrets
    MCPHandler --> Secrets
    MCPHandler --> S3Buckets
    MCPHandler --> DDB
    APIGW --> Disp --> Lambda
    FURL --> Bedrock
    JobsAPI --> Lambda
    Lambda --> DDB
    Lambda --> S3Buckets
    Lambda --> Bedrock
    Lambda --> Mantle
    Lambda --> Textract
    Lambda --> BDA
    Lambda --> BedrockKB
    Lambda --> AgentCore
    Lambda --> Athena
    Lambda --> HookLambda
    Lambda --> CustomMCP
    Lambda -->|page images + questions| Decider
    S3Buckets --> EB --> Lambda
    Lambda --> SQS
    SQS --> Lambda
    Lambda --> SFN
    BedrockKB --> OpenSearch
    FeatStack -->|writes ui-bundle.js| S3Buckets
    S3Buckets -->|served same-origin| FeatBundle
    FeatBundle -->|host credentials| APIGW
    Deployer --> TFState
    Deployer --> Label
    Deployer -->|creates roles, key, buckets| S3Buckets
    CLI -->|SDK hook reads resource directory| Label
    Publisher -->|images, web UI, stamped templates| Artifacts
    Deployer -->|reads template| Artifacts
    Artifacts -->|digest-checked copy| Boot
    Boot -->|writes images| Repo
    Repo -->|pull by digest| Lambda
    Boot -->|web UI + runtime-config.json| S3Buckets
```

### Trust Boundary Descriptions

| Boundary | Description | Controls |
|----------|-------------|----------|
| **TB1: Internet/End User** | Untrusted external users and clients | TLS 1.2+, authentication required |
| **TB2: AWS Edge** | CDN, identity, optional WAF, and the MCP gateway's token check | CloudFront OAC, Cognito JWT validation, optional WAFv2 IP allow-list (default-block WebACL, requests logged), the same content security policy in both hosting modes (`SecurityHeadersPolicy` in `template.yaml`, the `WebUiSecurity` mapping in `nested/api-resolvers/template.yaml`, held in sync by `scripts/tests/test_csp_policies_in_sync.py`; `default-src 'self'` with named sources per resource kind, and `script-src 'self'` with no `'unsafe-inline'` or `'unsafe-eval'`, while `style-src` keeps `'unsafe-inline'` — UI.T01, UI.T07), and the AgentCore Gateway's JWT authorizer, which admits access tokens only from the stack's MCP app clients |
| **TB3: Application Layer** | Core application infrastructure | IAM roles, least-privilege Lambda execution roles, a **default-deny group floor at the dispatcher** with every narrower check (scope, ownership, review-queue eligibility) in the resolver Lambdas. The resolvers take their caller from the invocation event, so who may invoke them is part of the model: the dispatcher's invoke grant names each resolver its routing map uses, every resolver is tagged `idp:api-resolver=true`, and the roles whose invoke grants are name or tag patterns are denied functions carrying that tag (`scripts/tests/test_resolver_invoke_grants.py`); the upgrade neutraliser's role is denied every function carrying that tag, with no exception (SDK.T12). Network placement is optional: with `DeployInVPC=true` every function of the main stack and its nested stacks, those that run only during a stack operation included, is attached to `PrivateSubnetIds` and `LambdaSecurityGroupId` (since v0.7.0; `scripts/tests/test_every_function_in_vpc.py`), and the functions the endpoint inventory (`scripts/vpc_endpoint_inventory.yaml`) says must reach a service with no usable VPC endpoint use `EgressSubnetIds` and `EgressSecurityGroupId` when they are set, so the other subnets can have no route to the internet; with `ApiGatewayVisibility=PRIVATE` the REST API is reachable only through the VPC endpoint and every function uses the supplied security group. On the MCP path the same role and scope model is applied by `idp_common.mcp_access` in two halves — the gateway interceptor and the MCP handler — joined by an HMAC-signed caller block (§5.2) |
| **TB4: Managed AI Services** | AWS-managed AI/ML services | Service-linked roles, encryption in transit/at rest, an optional Bedrock guardrail, applied when configured through `idp_common/bedrock/guardrail.py` on the shared client and on the agentic extraction, Chat with Document, discovery and rule-translation paths (OpenAI GPT-5.x models do not receive it, and a warning is logged); note GPT-5.x is a non-Anthropic model family on Bedrock |
| **TB5: Analytics Layer** | Data analytics and search | IAM; Athena queries run in the account's `primary` workgroup, which the stack neither creates nor configures; OpenSearch Serverless encryption policy; the section-search index (v0.7.1) is the stack's own S3 Vectors index on the stack key, written only by the classification function, read by the four functions that run the Analytics agent, and deleted from by the document delete resolver, the workflow tracker and the daily sweep, each grant naming that one index |
| **TB6: Customer Extensions** | Customer/third-party hooks, MCP agents, decision models, and **installed features** | Separate IAM roles, invocation-only permissions from core: the pipeline functions that run classification, extraction (including the advanced-extraction shard runtime) and assessment hold `lambda:InvokeFunction` on `GENAIIDP-*` only, which carries both `LambdaHook` inference and decision models (`scripts/tests/test_decision_model_invoke_grants.py`). Which function a profile names is an Admin decision since v0.7.1: every setting naming something a step invokes (`model_lambda_hook_arn`, a decision model's `endpoint`, any other `arn` or `*_arn` field), every step's `postHook` list and the `preprocessing`, `postprocessing`, `hitl`, `malware_scanning`, `model_routing`, `value_protection` and `routing` sections are refused to a non-Admin save or revision restore (`idp_common.config.admin_settings`), and a web UI save refuses a LambdaHook or `lambda` decision-model function whose name does not start with `GENAIIDP-`, for an Admin too. Those roles, and the pipeline-hook dispatcher's, are denied any function tagged `idp:api-resolver=true`, so a stack named with that prefix does not put the API resolvers in reach (`scripts/tests/test_resolver_invoke_grants.py`). A decision model receives page images and the class descriptions or extraction questions, and its answer becomes the section's class or a value's confidence; a refused or failed call fails the section rather than falling back to an LLM. External MCP agents in chat are off unless enabled per conversation, and neither opt-in agent runs once Analytics or Error Analyzer results are in the conversation. **Feature UI bundles execute in the host SPA's origin with the user's session** — see FEAT.T01. `onError: fail` is terminal at **every** hook point: each of the seven routes `HookFatalError` (what `onError: fail` raises) to a terminal failure state (HOOK.T07, closed by **issue #919**). Under queue review `postRuleValidation`, and `postExtraction` for re-extracted sections, run in both executions (§5.4). Installed extensions read the host's identity from `/idp/<host>/*` Parameter Store values, which a host update or any account principal with `ssm:PutParameter` there can change (FEAT.T08). Since v0.7.1 `idp-cli` and the SDK also locate a deployment from that path, including its state machine, lookup function, document queue and review table, when every value they need is published there, so the same writers decide which resources those commands act on (FEAT.T08) |
| **TB7: Deployment / IaC** | The principal that creates the deployment — through CloudFormation, optionally with the shipped CloudFormation service role, or through `terraform apply` of the generated module — and what that route leaves behind: Terraform state, the `idp-cli` working directory, the read-only label stack and the resource directory object the SDK reads. Since v0.7.0 it also holds the **publishing principal** and the artifacts bucket it writes, because every function image and the web UI a stack deploys are built at publish time and copied in from that bucket by the stack's own custom resources (§7.3), and the **upgrade neutraliser**, which during an in-place upgrade from a release with zip functions rewrites those old functions' configuration (SDK.T12). No principal inside the deployment applies an extension's module: the extension Terraform runner's task role, which an Admin could start from the web UI on a Terraform host with `EnableExtensionTerraformRunner=true`, was removed in 0.7.1 with the runner, and on a Terraform host the operator applies an extension's generated configuration with the operator's own credentials (FEAT.T07) | CloudTrail attribution, `iam:PassRole` gating, `scripts/sdlc/validate_service_role_permissions.py` in both CI systems. The shipped service role confines IAM writes and `iam:PassRole` to the stack-name prefix and requires the created-role boundary on every role it creates, but holds `cloudformation:*` and service-wide wildcards on the services the stack uses, so passing it is a broad grant (§7.1, SDK.T05). A Terraform deployment has no service role: every call is made with the credentials Terraform runs with, and the state holds every setting and the Cognito client secrets in clear (§7). The image list's SHA-256 and every image digest are stamped into the templates, so what a stack deploys is what its template names; who wrote the template rests on the artifacts bucket's write permissions (SDK.T11) |
| **TB9: Workflows** (`EnableWorkflows=true` only) | The Workflow API and its two routes; the per-revision state machines and the Lambdas their steps run in; the DMN engine, which is in a nested stack of its own, exists on every stack except a headless one whether or not workflows are on, and also evaluates review routing tables that name `kie`; the triggers (Input-bucket objects under `workflow-intake/`, and messages on customer queues mapped at activation); and the principals admitted to the IAM route: extension roles registered at install as `workflowServicePrincipals` and customer roles an Admin registers | **Cognito route:** a field on the host `POST /op/{field}` route behind the same authorizer and default-deny group floor; the Workflow API function then verifies the caller's ID token itself, from `identity.idToken`, against the user pool's key set, issuer, web UI app client, `token_use` and expiry, and does not read `identity.claims`. Workflows and cases are scoped by group only, not by `allowedConfigVersions` (WF.T03). **IAM route:** a separate REST API (`WorkflowsIamApi`) whose single `POST /op/{field}` method is `AWS_IAM` and whose resource policy admits only principals of the stack's account; a caller also needs a registered service role (`designer`, `case-starter`, `verdict-confirmer`, `policy-librarian`), and the handler accepts the route's events only when `requestContext.apiId` equals the stack's own IAM API id. An extension may register only `AWS::IAM::Role` resources of its own stack, within the service roles its catalog entry declares; one installed from source stays `pending` until an Admin approves it. Changes reach the route within 60 seconds, and a registration that cannot be read admits nothing. Activating, retiring, reversing, task operations and registration are person-only (WF.T01). **Steps:** the DMN engine's role grants only its logs and X-Ray, only the workflow functions, the Review Routing function and the `testRoutingTable` resolver may invoke it, and it refuses DMN models that name code (WF.T04); agent steps invoke only `WorkflowsAgentModelId`, with the stack guardrail when one is configured; actions send only to queues in the account and Region tagged `idp:workflow-target=true`, and triggers read only queues tagged `idp:workflow-source=true` (WF.T02, WF.T06). Documents are submitted under `InputBucket/workflows/` and processed by the host like any upload; objects under `workflow-records/` are read as data by lookup steps and are not processed as documents. A human-task step writes its review item to `HITLTable` under `CASE#` keys only. With `DeployInVPC=true` the workflow functions, the DMN engine included, are attached to the VPC like every other function (since v0.7.0). See [`workflows.md`](../feature-threats/workflows.md) |
| **TB8: Tenant (inside one stack)** | Several tenants sharing one deployment, each a set of Input-bucket prefixes tied to a profile name pattern; the principals who decide tenancy (Admins under `TenantGrantSource=Manual`, the identity provider's role administration under `IdpClaim`, an entitlement system under `Api`) and whoever deploys the per-tenant S3 Access Points | Write-time boundary checks on mappings, tenants and scopes; under `TenantIsolationMode=Strict` or an external grant source, unscoped non-Admins denied, unscopable surfaces closed, MCP tools scoped like the UI with the stack-created MCP client starting disabled, ingest tenant check, access-point delegation with confining policies. Attribute mappings, which choose a profile from a document attribute, are bounded by the ingest tenant check on the resolved profile. Workflows, when enabled, are scoped by group only and are not partitioned by tenant (WF.T03); a document a workflow submits under `workflows/` is subject to the ingest tenant check. Enforced by the application, not by IAM; Admins are cross-tenant. See [`tenant-isolation.md`](../feature-threats/tenant-isolation.md) (TEN.T01–T05) |

> **Critical boundary note (new in v3.0).** TB6 now contains code that executes
> *inside* TB1's browser context at the host's origin: an installed feature's
> `ui-bundle.js` is injected via `document.createElement('script')` and is
> handed a host API client. Unlike a hook Lambda (which is isolated by IAM),
> a feature UI bundle is **not** isolated from the host session. Installing a
> feature is therefore equivalent to granting it the privileges of every user
> who visits the UI. See [FEAT.T01](../feature-threats/feature-platform.md).
>
> The load mechanism is worth stating precisely, because it determines what a
> control would have to do: the SPA's `FeatureLoader` appends a `<script>` whose
> `src` is `/<feature>/ui-bundle.js` on its own origin, with `crossOrigin`
> set but **no `integrity` attribute**. There is therefore no subresource-integrity
> pin between the bundle written to the Web UI bucket at install time and the
> bundle the browser executes; the controls that apply are the bucket's write
> permissions and the install-time review of the feature, not verification at
> load time. The content security policy does not change this: the bundle is
> served from the SPA's own origin, which `script-src 'self'` admits.

## 5. Authorization Model

### 5.1 The Web UI API edge

Every UI call is a `POST /op/{field}` against a **single** API Gateway REST
route. Because there is one route, there is no per-operation gateway control at
all: the authorization decision lives almost entirely in the code behind the
dispatcher. The "what it does NOT do" column is the load-bearing half of this
table.

| Layer | What it does | What it does NOT do |
|-------|--------------|---------------------|
| WAFv2 (optional) | IP allow-list, default-block WebACL on the REST stage; requests logged to `aws-waf-logs-<StackName>-api` | No authn/authz. Not associated with the chat Function URL or the MCP gateway |
| API Gateway resource policy | When `ApiGatewayVisibility=PRIVATE`, restricts to the VPC interface endpoint | No user authz |
| Cognito authorizer (`COGNITO_USER_POOLS`) | **Authenticates** the ID token; 401 on missing/invalid/expired | **No group evaluation.** It cannot do per-operation authorization, because every operation shares one route |
| Dispatcher (`http_api_dispatcher`) | Normalizes the event, validates argument shape (400), routes to a resolver Lambda or an in-process handler, maps denials to 403. It builds every resolver event from the claims the authorizer verified, passes the raw validated ID token as `identity.idToken` beside `identity.claims`, and refuses with 403 an invocation that carries its own `identity` (`idp_common.api_adapter.normalize_event`); an unexpected failure is answered as a generic `InternalError` with a request id, and the detail goes only to the log | **Denies by default.** `authz.py` checks the caller's groups against the generated field-level manifest before routing, and a field with no entry is refused with 403 rather than forwarded (AUTH.T16, **issue #928** closed). Its 403 mapping now keys on the exception **type** first (`PermissionError`/`AuthorizationError`), with the conventional message prefix retained as a fallback — so a reworded exception raised as one of those types keeps its status, and one raised as a bare `Exception` still depends on its wording |
| In-process handlers (`ddb_direct`, 11 ops) | **Enforces `cognito:groups`** from its own `_REQUIRED_GROUPS` table before touching DynamoDB — the only group check at dispatcher level | Returns without denying for any field absent from that table, so the check is opt-in per field |
| **Resolver Lambda** (about 45 functions, including the Workflow API function when workflows are on) | **Enforces `allowedConfigVersions` and `allowedTestSets` scope, per-object ownership and review-queue eligibility**, and repeats the group check | Nothing forces a per-object check to exist or to match the right object (AUTH.T16) |

**249 operations** are declared — 47 mapped directly by the
`FIELD_FUNCTION_MAP` published to SSM at
`/${StackName}/http-api/field-function-map`, **192** aliased onto shared
resolvers by `FIELD_ALIASES`, and 11 served in process by `ddb_direct`. Those
three sets sum to 250, not 249, because one field (`getCircuitBreakerStatus`)
appears in both `FIELD_FUNCTION_MAP` and `ddb_direct._HANDLED`; the distinct
union is 249, which is exactly the number of entries in
`scripts/api_rbac_expectations.yaml`. 42 of them are the Workflow API's
(`listWorkflows` and the 41 aliases onto it, `conditional: workflows`); with
`EnableWorkflows=false` they answer 404 `NotFound`, so 207 are routable. Their
required-group distribution:

| Required groups | Without workflows | Workflow API only | Total |
|---|---|---|---|
| Admin only | 62 | 9 | 71 |
| Admin + Author | 45 | 16 | 61 |
| Any assigned group, whichever one (`ANY_GROUP`) | 28 | 0 | 28 |
| Admin + Author + Viewer | 16 | 12 | 28 |
| Admin + Annotator + Reviewer | 17 | 0 | 17 |
| Admin + Annotator + Author | 13 | 0 | 13 |
| Admin + Reviewer | 10 | 3 | 13 |
| Any authenticated user, group or no group (`ANY`) | 8 | 0 | 8 |
| All five groups | 2 | 0 | 2 |
| IAM/backend only (Cognito callers rejected) | 2 | 0 | 2 |
| Admin + Author + Reviewer | 2 | 2 | 4 |
| Admin + Annotator | 1 | 0 | 1 |
| Annotator only | 1 | 0 | 1 |

The tenant operations (`listTenants`, `putTenant`, `deleteTenant`, `setUserTenant`)
and the MCP credential operations (`listMcpCredentials`, `createMcpCredential`,
`updateMcpCredential`, `rotateMcpCredential`, `revokeMcpCredential`,
`setMcpCredentialTenant`, served by `mcp_credential_manager` and present only when
`EnableMCP=true`) are all Admin only; a scoped Admin may grant a credential only
profiles inside their own `allowedConfigVersions`, inside one tenant, and cannot
create an unscoped one. The bulk review operations (`bulkSkipAllReviews`,
`sendToReview` and the four job operations, in `bulk_review_resolver`) are Admin +
Reviewer. Test Studio queue, labelling and test-set operations admit Admin, Author
and Annotator (Admin and Annotator for `listTestSetQueues`, Annotator alone for
`claimTestSetDocument`), so a Reviewer works production review queues only. On a
test-set document with a review copy the resolver refuses an Author every write to
the labels, so there only Admin and the assigned Annotator edit them.

`ANY_GROUP` is resolved at build time into every group `template.yaml` creates unless it is marked `idp:group-kind: capability`, which grants a permission rather than a role (the PiiRevealer group), so a
group added there joins those 28 without an edit per operation; what they refuse is a
caller an administrator has not placed in any group, which domain-scoped self-signup
produces. Every document read requires an assigned group: most are in that set, the two
date-partition listings (`listDocumentsDateShard`, `listDocumentsDateHour`) are
narrowed to Admin, Author and Annotator because their rows include Test Studio run
documents, and Test Studio run documents are left out of listings, lookups and reads
for Viewers and Reviewers. The set includes the reads that return an object
key, an `s3://` URI, a list of extracted attribute names or a model-written page
description rather than a value, because those compose into one chain that was measured
running end to end for a groupless caller. ⚠️ That is a check on the **API**, and the
**document** bytes are behind it rather than beside it.
`CognitoIdentityPoolSetRole` attaches one `authenticated` role with no `RoleMappings`,
so whatever that role can read is readable by every authenticated user irrespective of
group, with no resolver in the path to apply a check of any kind — which is why it
grants **nothing** on the document buckets, **no** `s3:GetObject`,
`s3:GetObjectVersion` or `s3:ListBucket` on any bucket, and **no** KMS action. Its two
inline policies are `lambda:InvokeFunction` and `lambda:InvokeFunctionUrl` on the
chat-streaming function and `ssm:GetParameter` on the settings parameter. A document read is therefore an API call
— `getFileContents`, `getFilePresignedUrl` or `getFilePresignedUrls`, each declared
`ANY_GROUP` — so the distribution above does bound the bytes (see UI.T06 and
AUTH.T03). The two buckets partitioned per user — Configuration and Test Set — are
absent from that role for the same reason, so the configuration-revision store and the
test-set documents are likewise reachable only through a resolver that applies the
caller's scope to the key. ⚠️ What the distribution does **not** supply is
per-document authorization: on the document buckets the resolver matches the owning
document's `ConfigVersion` against the caller's `allowedConfigVersions`, which refuses
a *scoped* caller a document outside their profiles. Under the default
`TenantIsolationMode: Off` it refuses an *unscoped* caller nothing, scoping being
opt-in per user; under `Strict` an unscoped non-admin resolves to a scope that matches
no profile and is refused every document. Per-user document ownership is not modelled
at all; per-*tenant* isolation is, through tenant declarations (see
[Multi-Tenant Isolation](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/docs/multi-tenancy.md)).

Stored objects are served inline only for passive types (PDF, raster images, plain
text, CSV, Markdown, JSON); any other type is served as an attachment, and active
types (XML, SVG, HTML, script) as `application/octet-stream`. Paged listings return
page tokens sealed with the stack key (`idp_common.page_tokens`), bound to the
operation, the verified caller and the listing's arguments, and accepted for one
hour.

The object reads apply three further rules (v0.7.1). A document's review status
object, the drafts reviewers save under its `review/` prefix and a workflow case's
review result are served only to Admins, Reviewers and Annotators. For a Viewer or
Reviewer an Input, Output or Evaluation Baseline object that no tracked document
owns is refused with the same 403 a Test Studio run's object gets, and the document
reads answer a key no document is tracked under as they answer a withheld one, so
the answer does not say whether the key exists. The file-read resolver no longer
reads the reporting bucket, which nothing in the web UI opens; a request for it is
refused. `getStepFunctionExecution` serves the stack traces of failed processing
functions to Admins only; every other role sees each failure's error type and
message.

Beyond the group check, **72** operations verify config-version scope, **11** filter
their result rows by it, and **29** verify per-object ownership; no Workflow API
operation carries any of the three.
[`scripts/api_rbac_expectations.yaml`](../../../scripts/api_rbac_expectations.yaml)
is the manifest of record for all of this and is asserted by
`make api-test-static` in both CI systems and by the live matrix in
`make api-test`. Its `known_gaps` block holds **two** entries, of which one is an accepted *authorization* gap and the other is a limitation of the live harness — `GAP-SEC-INCONCLUSIVE-5XX`, which records that a 5xx response scores a matrix cell INCONCLUSIVE rather than as a pass, and that a resolver refusal raised as a bare `Exception` still produces one. Not-found refusals answer 404 (`errorType: "ResourceNotFound"`); the gap entry itself enumerates what remains at 500, rather than this page quoting a count that goes stale. The authorization gap: **GAP-02**: the `queryKnowledgeBase`
*resolver* performs no group check of its own, so the dispatcher's floor — which
requires an assigned group — is the only group gate on it.

Two mechanical details matter when reading resolver code. The REST authorizer
places claims at `requestContext.authorizer.claims` (not where an AppSync-era
resolver would look) and flattens `cognito:groups` into a **comma-joined
string**; `idp_common.api_adapter._coerce_groups` restores it to a list with the
parser in `idp_common.cognito_groups`, which `document_scope.caller_groups`
also uses, so that one parser is load-bearing for every group check in the
system. And the
CloudFormation logical id of the REST API is `HttpApi` even though its resource
type is `AWS::ApiGateway::RestApi` — a name to read carefully rather than a
second API.

The GraphQL schema (`schema.graphql`) is retained as the source for input-shape
validation and as documentation of intent. Its 437 `@aws_cognito_user_pools`
directives are **advisory only** — nothing enforces them at runtime now that
AppSync is gone (see AUTH.T08).

### 5.2 The other authenticated entry points

The REST route is not the whole edge. Three further paths, and a fourth with
`EnableWorkflows=true`, authenticate differently and do **not** pass through the
dispatcher or the resolvers:

| Entry point | Authentication | Authorization |
|---|---|---|
| **Chat streaming Function URL** (`ChatStreamProcessorUrl`) | `AuthType=AWS_IAM`; the browser SigV4-signs with credentials from the Cognito **Identity Pool**, and also presents its Cognito **ID token** in `x-idp-id-token` | The endpoint verifies the ID token (signature against the user pool's key set, issuer, app client, `token_use`, expiry) and answers 401 without one. The group checks of both chat routes and the Chat-with-Document scope check run on the verified claims, and each session id is checked against its owner in `ChatSessionOwnersTable` before the stream opens. Since v0.7.1 `/chat/document` also refuses, before the turn is accepted, a document the caller may not read, with the 403 `getDocument` gives (outside their configuration-profile scope, or a Test Studio run's document for a role without Test Studio), and `sendChatDocumentMessage` does the same on the REST route. Nothing identity-like is read from the request body; the optional `locale` field only selects the language of the agents' prompts, and only an exact match for one of the UI's translated languages changes them. See CHAT.T03 and CHAT.T06 |
| **Jobs API** (optional, `EnableJobsApi=true`) | A separate `ApiUserPool` with OAuth **client-credentials** scopes (`idp-api/jobs.write`, `jobs.read`) | Scope-based, PRIVATE-endpoint only. A distinct realm from the Cognito group model — see JOB.T01–T03 |
| **MCP server** (optional, `EnableMCP`, default `false`) | A Cognito **access token** from the main user pool, validated by the AgentCore Gateway's JWT authorizer against an allow-list of app clients: `ExternalAppClient` for a signed-in user (authorization-code flow), and client-credentials apps for services — the stack-created `MCPConnectorClient` and each credential an Admin creates on the MCP Configuration page. `idp_common.mcp_gateway` keeps the allow-list in step with the credential registry | The gateway interceptor (`McpIdentityInterceptorFunction`) resolves the token to a principal with `idp_common.mcp_access.resolve_caller`: a user takes their own Cognito groups and `allowedConfigVersions`; a service credential takes the role, configuration profiles, write-tools setting and expiry recorded in `McpCredentialsTable`. It refuses a tool the principal may not call, filters `tools/list`, discards any client-sent `_caller` argument and adds one HMAC-signed with `McpCallerSigningSecret` and bound to the gateway request id. The handler (`agentcore_mcp_handler`) verifies that block and refuses the call without it, then applies the principal's scope to every document it reads or returns. Tool policy (`MCP_TOOL_POLICY`): `process`/`reprocess` Admin or Author, `status`/`get_results` the four document roles, `lookup_documents` Admin, Author or Viewer, filtered by scope, `search` Admin/Author/Viewer and only for an unscoped caller, `review_results` Admin only and only for an unscoped caller; Annotator reaches no tool. For a Viewer or Reviewer `get_results` and `status` leave out or refuse a Test Studio run's documents, and `status` by `document_ids` (v0.7.1) refuses the whole request when one named document is one a scoped caller, a Viewer or a Reviewer may not read. Credentials expire and are revoked by a daily sweep (`McpCredentialSweepSchedule`); switching MCP off, deleting the stack or downgrading revokes every one. See MCP.T01–T06 |
| **Workflows IAM route** (`EnableWorkflows=true`) | SigV4 (`AuthorizationType: AWS_IAM`) on `WorkflowsIamApi`, whose resource policy admits principals of the stack's account | A registered service role for the operation, from an extension's approved registration or an Admin's (TB9). The handler accepts the route's events only from that API's id. Throttled at 25 requests per second with a burst of 50. See WF.T01 |

When `WebUIHosting=APIGateway`, two further methods (`GET /` and `GET /{proxy+}`)
serve the SPA from S3 with `AuthorizationType: NONE`. That is deliberate: they
serve public static assets, and the WAF plus the endpoint policy are the only
controls that apply to them. Together with the CORS `OPTIONS` method
(`HttpApiOptionsMethod`), which is also `AuthorizationType: NONE`, that makes
**three** unauthenticated methods out of the REST API's four — the fourth,
`POST /op/{field}`, is the only `COGNITO_USER_POOLS` one. All three are
allow-listed explicitly in check **S5** of the static scan, so a *fourth*
unauthenticated method cannot be added without the gate noticing. Check S5 reads
`nested/api-resolvers/template.yaml`; the Workflows IAM API's method is defined in
`nested/workflows/template.yaml`.

Two properties of the MCP path are worth modelling rather than assuming. The
gateway forwards tool arguments the schema does not declare, verbatim, and an
`UpdateGateway` that omits the interceptor removes it; the signed caller block is
what makes either fail closed, since a call reaching the handler without a valid
signature is refused rather than served unattributed. A user's groups are read from the access token,
so a group change reaches MCP when the token is refreshed; the interceptor reads the
account with `AdminGetUser` (refusing a disabled account or a `sub` mismatch) and
caches the resolved user for up to 30 seconds (`USER_CACHE_SECONDS`), so disabling a
user or changing their scope takes effect within that window. Tool results that carry document text say so in a
`provenance` field, which the MCP Connector passes to its client's model; that is a
label for the client, not a control in this stack (MCP.T03).

CORS is wildcard-origin on both the REST route and the Function URL. Because
credentials travel in headers (bearer token or SigV4) and `AllowCredentials` is
false, this is not itself the authorization gap — but it does mean any origin can
drive both APIs with credentials it can obtain.

Under `TenantIsolationMode=Strict` or an external `TenantGrantSource` (the
`DeniesUnscopedCaller` condition in `template.yaml`) the stack writes an empty
`streamUrl` into the Web UI's `runtime-config.json` (through 0.6.18 the UI build was
given an empty `VITE_STREAM_URL`), so it uses the REST chat path, which carries verified
Cognito claims and can be scoped. The streaming function itself refuses any turn it
cannot attribute to a verified caller (`chat_stream_processor/app.py`), which on the
Function URL is every turn. The Function URL and its Identity Pool grant still
exist in those modes, but they serve nothing. In the same modes MCP tools are scoped
like the UI (an unscoped non-Admin resolves to a scope that matches no profile), and the stack-created MCP client
starts disabled until an Admin narrows it on the MCP Configuration page.

### 5.3 Admission control at ingestion

Not authorization, but the same category of control a reader may assume rather
than verify: the queue processor is what stops an upload burst from becoming
unbounded Step Functions and Bedrock spend. Admission is a DynamoDB counter
incremented with `ADD active_count :inc` under a `ConditionExpression` of
`active_count < :max`, so the decision is atomic rather than a read-then-write
race. Around it: `reconcile_counter` corrects drift against the real count of
running executions under its own conditional write; drift is emitted as a metric
so a leaked slot is visible rather than silent; a circuit breaker can stop
admission entirely; SQS visibility is extended during a downstream outage
instead of dropping work; and executions are named deterministically — from the
input key and message id, or for a review-queue finalize run from its single-use
finalize token — so a redelivered SQS message cannot start a second execution for
the same document. The queue processor also holds `states:StopExecution`, scoped
to this stack's processing state machine, to stop a workflow it started for a
document that was aborted while the start was in flight. When `MalwareScanning`
is on, the queue sender does not enqueue an upload until its GuardDuty verdict
arrives, so a held document occupies no slot. The failure mode worth modelling here is a
*leaked* slot — capacity lost until reconciliation runs — rather than
over-admission. See SDK.T04.

### 5.4 The review-queue surface

Review queues are the largest change to the authorization surface since the REST
migration: its operations sit behind the same dispatcher floor, in three resolvers
(`review_queues_resolver`, new operations in `test_set_resolver`, and
`notifications_resolver` for the Inbox). What they decide is **who can reach a
production document**: the `Annotator` group, otherwise confined to the test sets
in `allowedTestSets`, works the production items of every queue that lists it as
eligible, the `Reviewer` group works every Production queue without being listed, and an
Admin supervises.

- **Per-item operations** check queue eligibility (keyed on the `email` claim) and
  the item's configuration profile against `allowedConfigVersions`, and fail closed
  on everything they cannot evaluate. **Listings** apply the same profile check to
  each item they return, since a queue holds several profiles' items (HITL.T01);
  since v0.7.1 a scoped caller's listing and **Next item** start at their own
  profiles' items through the table's `QueueProfileIndex`. `listAnnotators`, given
  the selected items, returns only the Annotators every one of them can be assigned
  to, judged as Assign judges an assignee, and Assign judges a user who is both an
  Annotator and a Reviewer by the queue's Eligible Annotators list too.
- **Test Studio run documents** (v0.7.1): review routing recognises a run's
  document by its markers or its run folder and does not place it in a queue, and
  the queue operations that name a document, the listings, **Next item**, the legacy
  review operations and bulk review leave out or refuse a run's document for a
  caller without Test Studio.
- **Writes** are conditioned in DynamoDB on the item's version, state and holder,
  so only the holder saves or completes and a stale writer is refused (HITL.T02).
- **The finalize execution** is started by the review-queues resolver itself,
  which holds `sqs:SendMessage` on `DocumentQueue`; the message body is built
  server-side from the tracking row. The second execution starts from the step its run
  plan names, so `preprocessing`, `postOcr` and `postClassification` run in the
  first execution only, `postRuleValidation` runs in both, `postExtraction` runs
  again for re-extracted sections, and summarization, evaluation and the post-review
  hooks run in the finalize execution only (HOOK.T04).
- **The Inbox** has no posting operation; reads are keyed on the caller's verified
  identity. Group-addressed messages are expanded with `ListUsersInGroup` at post
  time, so `WorkflowTracker`, the review-queues resolver and the test-set resolver
  hold that Cognito read (HITL.T03).
- **New write grants** worth knowing: the test-set resolver can write the
  UsersTable (it records an assignee's `allowedTestSets`), and the review-queues
  resolver can update any tracking row and read the whole Output bucket (HITL.T04).
  The test-set resolver also reads the ConfigurationTable, to check a saved label
  against its class schema, and loads only a profile within the writer's scope.
- **Outbound:** `<document>/review/status.json` records the review result, reason,
  reviewer and review note (which may hold personal data), any questionnaire
  results, and the routing reason (which can hold extracted values); Skip review
  publishes it as `not_reviewed`, and only a withdrawal deletes it. Through the API
  it, the saved drafts and a workflow case's review result are served only to
  Admins, Reviewers and Annotators (v0.7.1); the Output bucket's EventBridge feed
  carries every object event to the account's default bus (HITL.T03).

The legacy Reviewer operations remain for documents a queue does not manage, and
refuse one it does (`QUEUE_MANAGED`); `uploadDocument` and `processChanges` refuse
to overwrite a document's sections while it is in review.

**Bulk review** (`bulk_review_resolver`, Admin + Reviewer) finishes many pending
reviews without anyone checking them (`bulkSkipAllReviews`, with a required reason
and a dry run) or puts finished production documents into the Default review queue
(`sendToReview`). A by-profile request is refused unless the profile is in the
caller's `allowedConfigVersions`; a selected-documents request reports an
out-of-scope or unknown key as `NOT_PERMITTED` per document. Large requests run as
background jobs on `BulkReviewJobQueue` (`BulkReviewWorkerFunction`), and a Reviewer
lists, cancels and deletes only the jobs they requested, keyed on the verified
caller. Since v0.7.1 the worker reads the requester's groups before every page and
stops the job as Failed (`role_revoked`) when they no longer hold Reviewer or Admin,
or no longer hold Admin for a job submitted as one. The resolver holds `sqs:SendMessage` on `DocumentQueue` (resubmission for
downstream processing), write access to `<document>/review/` objects and read access
to the whole Output bucket.

## 6. Data Classification

> **How encryption is actually configured (restated in v3.2).** There is one
> stack-owned KMS customer-managed key, `CustomerManagedEncryptionKey`, with
> `EnableKeyRotation: true`. Since v0.7.0 **every bucket but one** encrypts with
> it: the S3 access-log bucket uses SSE-S3 (`AES256`), because S3 requires that of a
> server access-log destination. The Web UI asset bucket moved to SSE-KMS in this
> release; under CloudFront hosting the key policy lets the CloudFront service
> decrypt for distributions of this account (`AWS:SourceArn`), and a supplied key
> needs the same statement before the update (`CustomerManagedKmsKeyCloudFrontGrantCheck`
> refuses the update without it). Every DynamoDB table, `InstalledFeaturesTable`
> included (re-encrypted in place on the upgrade), the SQS queues, the Secrets
> Manager secrets, the image repository and every explicitly declared CloudWatch
> log group of the main stack and its nested stacks also use the key; the one
> log-group exception is `ImageBootstrapLogGroup`, because the key's creation waits
> for the checks that function answers, and it logs image digests, stack names and
> a supplied key's ARN. The knowledge-base stack's functions, the custom-resource
> handlers and the Feature Platform's install hooks now log to groups the stack
> declares with the key and `LogRetentionDays`, where through 0.6.18 they took
> Lambda's automatically created groups, which an update leaves in place
> (`scripts/tests/test_log_group_encryption.py`, `scripts/tests/test_bucket_encryption.py`).
> Every function with a declared log group denies itself `logs:CreateLogGroup` on
> it, so a deleted group is not recreated without its key and retention. **Every
> bucket** blocks public access, carries a bucket policy that denies any request
> where `aws:SecureTransport` is false, and enables versioning, so cleartext access
> is refused at the bucket rather than merely discouraged at the client. Two properties of the key policy
> should be modelled rather than assumed: it grants the account root full
> `kms:*`, and it carries **no `kms:ViaService` condition**, so a principal in the
> account that holds the key's data actions can use it directly rather than only
> through the services that hold the data. Since v0.6.16 the stack key has
> `DeletionPolicy: Retain` and `UpdateReplacePolicy: Retain`, so the buckets the
> stack retains on deletion stay readable afterwards, and the key with its
> root-delegated policy outlives the stack until someone schedules its deletion.
> A new stack can instead take a customer's own key (`CustomerManagedKmsKeyArn`):
> a create-time custom resource checks that it is an enabled, symmetric,
> encrypt/decrypt customer managed key in the stack's account and Region, and any
> later change that sets, clears or swaps the key is refused. The check does not
> read the key policy, so a policy that admits `DescribeKey` but withholds the
> data actions passes and the stack fails at its first write. A supplied key is
> administered outside the stack: disabling it, scheduling its deletion or
> narrowing its policy makes every store in the deployment unreadable, and the
> stack raises no alarm on the key's state. A Terraform deployment adds one bucket of its own, the custom-resource
> bridge's, which is SSE-KMS with the same key and TLS-only, and holds
> custom-resource responses, the label stack's template and the resource directory
> (§7).

| Data Type | Classification | Storage | Encryption |
|-----------|---------------|---------|------------|
| Source documents | Customer Confidential | S3 Input Bucket | SSE-KMS (stack CMK); TLS-only bucket policy |
| Extracted data / results | Customer Confidential | S3 Output Bucket, DynamoDB | SSE-KMS (stack CMK); TLS-only bucket policy; DynamoDB SSE-KMS |
| Document version snapshots | Customer Confidential | S3 (pinned object versions) | SSE-KMS (stack CMK); versioning enabled |
| Configuration | Internal | S3 Config Bucket, DynamoDB | SSE-KMS (stack CMK); DynamoDB SSE-KMS |
| User credentials | Restricted | Cognito | AWS-managed encryption |
| Chat conversations | Customer Confidential | DynamoDB | DynamoDB SSE-KMS (stack CMK) + TTL |
| Inbox messages and preferences | Customer Confidential | DynamoDB (`NotificationsTable`, partitioned per user) | DynamoDB SSE-KMS (stack CMK) + TTL |
| Review queues, items, drafts, history | Customer Confidential | DynamoDB (`HITLTable`); draft bodies and `review/status.json` in the Output bucket | DynamoDB SSE-KMS (stack CMK); SSE-KMS (stack CMK) |
| MCP client IDs and secrets, MCP caller-signing key | Restricted | AWS Secrets Manager (`<StackName>/mcp/...`); the credential registry (role, profiles, expiry, no secret) in DynamoDB (`McpCredentialsTable`) | Secrets Manager with the stack CMK; DynamoDB SSE-KMS (stack CMK). Stack outputs carry only the secret ARNs |
| **PII redaction mappings** | **Restricted** | DynamoDB (feature-owned table) | **SSE with CMK; opt-in storage only** |
| Reporting data | Customer Confidential | S3 Reporting Bucket (Parquet) | SSE-KMS (stack CMK), or for an existing bucket (`ReportingBucketName`) its own key (`ReportingBucketKmsKeyArn`), on which the reporting function and the functions that query the data hold `kms:Decrypt` and `kms:GenerateDataKey` through Amazon S3 only (`kms:ViaService`) and the crawler `kms:Decrypt` |
| Section embeddings (`SectionVectorSearch=ENABLED`) | Customer Confidential (derived from page images) | S3 Vectors `SectionVectorIndex`, with each vector's document key, profile and page ids as metadata | SSE-KMS (stack CMK); deleted with the document and swept daily after its tracking row expires |
| Test sets + ground truth | Customer Confidential | S3 TestSetBucket | SSE-KMS (stack CMK) |
| Web UI assets (incl. feature `ui-bundle.js`) and `runtime-config.json` | Public | S3 WebUIBucket | SSE-KMS (stack CMK) since v0.7.0; the content is public by design, so the concern here is integrity, not confidentiality (FEAT.T01, §7.3) |
| Container images | Internal (code, no data) | ECR `ImageRepository`; the release's OCI layout in the artifacts bucket | ECR KMS encryption with the stack CMK; immutable tags; the artifacts bucket's own encryption |
| S3 access logs | Internal | S3 Logging Bucket | SSE-S3 (`AES256`) — S3 is the writer |
| Knowledge Base vectors | Customer Confidential | OpenSearch Serverless / S3 Vectors | Encryption at rest |
| Processing logs | Internal | CloudWatch Logs | KMS-encrypted log groups (all declared groups except `ImageBootstrapLogGroup`) |
| Workflow definitions, cases, policy records and running totals | Customer Confidential | DynamoDB (`WorkflowsTable`, `CasesTable`, `PoliciesTable`; workflows only) | DynamoDB SSE-KMS (stack CMK); point-in-time recovery; retained on stack deletion (WF.T07) |
| Workflow records and intake objects | Customer Confidential | S3 Input bucket (`workflow-records/`, `workflow-intake/`) | SSE-KMS (stack CMK) |

## 7. Deployment Model

- **Deployment method**: AWS SAM (CloudFormation) via `publish.py` / `idp-cli deploy`, or — experimental — Terraform 1.7 or later or OpenTofu 1.10 or later with the module generated from the same templates (§7.2)
- **Build and runtime**: since v0.7.0 `idp-cli publish` builds every Lambda function as an arm64 container image (Python 3.12) and the React/Vite web UI on the publishing host, and a deployed stack builds nothing: no stack declares a CodeBuild project or a Lambda layer, and no stack runs a UI build (§7.3)
- **UI hosting**: `WebUIHosting=CloudFront` (default) or `APIGateway` (S3 proxy on the REST API; VPC-capable, GovCloud-compatible). The same bundle serves both modes, reading the stack's values from `runtime-config.json` at load time. Both send the same content security policy, apart from `frame-ancestors` (`'self'` with CloudFront, `'none'` with API Gateway, matching each mode's `X-Frame-Options`). **ALB hosting removed in v0.6.0.**
- **Regions**: All commercial AWS regions with required service availability; **GovCloud supported** via `idp-cli publish/deploy --govcloud` (full Web UI) or `--headless`. Both transformed templates keep `ImageBootstrap`, its preflight, the image repository and `UpgradeNeutraliser` (`--headless` removes the web UI deployer with the rest of the UI; `--govcloud` removes the chat streaming function, whose Function URL GovCloud does not offer), and both transforms refuse a template whose `Metadata.IdpTransformFormat` is not the layout they read, so an older `idp-cli` stops rather than removing the wrong resources
- **MCP**: `EnableMCP` defaults to `false`, so a new stack has no MCP gateway, clients, secrets or MCP Configuration page unless it is set. The console and `idp-cli deploy` keep an existing stack's value; a tool that sends only named parameters (the AWS CLI, `idp-cli deploy --terraform`, the Terraform module) turns MCP off unless `EnableMCP=true` is passed, and turning it off revokes every MCP service credential
- **Multi-tenancy**: one stack per tenant, or several tenants in one stack through
  tenant declarations (Input-bucket prefixes tied to a profile name pattern). With
  `TenantIsolationMode: Off` (the default) declarations are enforced when mappings,
  tenants and user scopes are written; `Strict` also denies unscoped non-admins,
  refuses documents whose key and profile belong to different tenants at ingest,
  makes the cross-document agent and Knowledge Base surfaces Admin-only, scopes MCP
  tools like the UI (with the stack-created MCP client disabled until narrowed),
  and lets the Input and Output bucket policies delegate to per-tenant S3
  Access Points. `TenantGrantSource` decides who writes a non-Admin's scope
  (`Manual`, `IdpClaim` or `Api`); under the two external sources an unscoped
  non-Admin is denied whatever the isolation mode, and Admin scope edits are
  refused. Under `IdpClaim`, `TenantSelection=UserSelect` (v0.6.16) lets a user
  the provider grants several tenants choose the active one among exactly those
  (`selectActiveTenant`). Admins are cross-tenant in every mode. Threats: TEN.T01–T05 in
  [`tenant-isolation.md`](../feature-threats/tenant-isolation.md)
- **Infrastructure as Code**: `template.yaml` + nested stacks (`api-resolvers`, `bedrockkb`, `multi-doc-discovery`, feature-platform, and `workflows` with `EnableWorkflows=true`); feature-platform extensions install as CloudFormation stacks on a CloudFormation host, and, since v0.7.0, as Terraform modules on a Terraform host, applied by the operator with the generated Terraform commands or `idp-feature-cli deploy --terraform`; the in-account extension Terraform runner was removed in 0.7.1, and a host that used it keeps its state bucket, managed with `idp-feature-cli deploy --terraform --terraform-state runner` (FEAT.T07). A host of this release publishes the values extensions read in Parameter Store (`/idp/<StackName>/<Name>`) beside the exports it keeps, and the installers of this release have extensions read them there (`HostValueSource=ssm`) when the host publishes them; `idp-cli deploy --wait` and `idp-cli upgrade reapply-extensions` move CloudFormation-installed extensions still on `exports` to `ssm`. The contract is at revision 7 in v0.7.1 (`/idp/<StackName>/ContractRevision`, within contract version 1): beside the host values extensions read (revision 4 adds `LoggingBucketName`, revision 6 `ReportingBucketKmsKeyArn` and `TrackingIndexBackfillStateMachineArn`, and `EvaluationBaselineBucketName` is published too), the host publishes **client values** that `idp-cli` and the SDK read to address the deployment with `ssm:GetParameters` instead of CloudFormation (the state machine ARN, lookup function, document queue URL and review table from revision 2, the API resolver stack's function names, the web API URL, the chat memory table, the reporting database and tenancy parameters from revision 3, the simulator control endpoint from revision 5 when set, and `DataRetentionInDays` from revision 7), and, on a host that had the extension Terraform runner, its state bucket and permissions boundary, which `--terraform-state runner` reads. A reader uses those values only when all it needs are published, and otherwise reads the stack through CloudFormation, never a mix
- **Deleting a deployment** (v0.7.1): `idp-cli delete` and the SDK's stack delete stop the stack's running Glue crawlers and Knowledge Base ingestion jobs and disable its ingestion schedules first. With `--wait`, once the stack is `DELETE_COMPLETE`, they delete the Bedrock Data Automation and Textract Insights projects the configuration table records as the stack's own and only the blueprints named for the stack that no other project uses, the two retained Knowledge Base roles chosen from the deleted stack's own resources, and each Lambda network interface whose description names one of the stack tree's functions exactly (never by name prefix, never detaching one). The API Gateway logging role is kept while the Region's account setting names it. `idp-cli remove-deleted-stack-resources` recognises a deleted stack as this solution's only by its template description. These calls run with the operator's credentials, which need the delete permissions the documentation lists
- **Custom resources across updates**: every first-party custom-resource function reports the physical id it was sent on an update, and on a create one built from the stack name and the logical id (the vendored `cfnresponse.py` beside each packaged handler, and a `physical_id` helper in each inline one). CloudFormation, and the Terraform bridge (§7.2), read a changed id on an update as a replacement and then send a Delete for the old id. Before 0.6.18 a function that chose no id reported its log stream name, which changes between runs, so an update that ran it again could be followed by its Delete step: for `TestSetBucketAutoDeleteFunction` that empties the Test Set bucket, for `TestSetBucketNotificationFunction` it clears the bucket's notification, and for `WebUIClientOAuthUrlsFunction` it removes the web UI's sign-in URLs from the app client. A stack updated to 0.6.18 keeps the id it already holds. `scripts/tests/test_custom_resource_physical_ids.py` asserts that every inline function in every discovered template passes an id on every response. Since v0.7.0 a handler's Delete acts only where the custom-resource contract (`idp_common.cfn.custom_resource`) reads the owning stack's status as really removing the resource: a stack delete destroys, a rollback removes only what that update created, a cleanup Delete after a rename keeps the state the renamed successor adopted, and an unreadable status keeps. Every custom resource whose function this release replaces is renamed with a `G2` suffix (`terraform/translator/renames.yaml`), because CloudFormation cannot change a custom resource's `ServiceToken`. Custom-resource responses are no longer echoed to the function log: the vendored `cfnresponse.py` logs the status, the physical id and the names of the `Data` keys, and the inline function that resolves the external OIDC identity provider's client configuration sends its response with a sender of its own, marked `NoEcho` (`scripts/tests/test_custom_resource_response_logging.py`)

### 7.1 Deployment-time privilege

Deployment is itself a trust boundary (TB7 above), and the most privileged one:
the deploying principal creates the IAM roles, the KMS key and the buckets that
every runtime control in this document depends on. The repository ships an
*optional* CloudFormation **service role**
(`iam-roles/cloudformation-management/IDP-Cloudformation-Service-Role.yaml`) to let
an operator deploy without holding administrator rights. Its IAM half is contained:
`iam:CreateRole` and the role-policy actions are allowed only on roles named with
`ManagedStackNamePrefix` and only when the role carries the boundary named by
`CreatedRolePermissionsBoundaryArn`; `iam:PassRole` is confined to the same prefix
with an `iam:PassedToService` condition; and stripping a boundary, editing either
boundary policy, creating IAM users or keys, and modifying the role itself are
denied. Its service half is not narrowed: it holds `cloudformation:*` and
service-wide wildcards with `Resource: "*"` on the services the stack uses, so
whoever can pass it can change any resource of those services in the account.
Treat `iam:PassRole` on it as a broad grant and scope who holds it accordingly. See
SDK.T05.

A Terraform deployment uses no service role. Every call is made with the
credentials Terraform runs with — administrator-level, or a role modelled on the
service role above passed as `--terraform-assume-role-arn` — plus, with an external
OIDC identity provider, `secretsmanager:GetSecretValue` on its client secret, which
the module reads at plan time, and, with a customer-managed key,
`kms:GenerateDataKey`/`kms:Decrypt` on it. The module keeps the secret values it
handles out of plan and apply output: it generates the MCP caller signing secret's
value with the `hashicorp/random` provider's `random_password`, whose result is
sensitive, and the custom-resource bridge returns no data for a handler that answers
`NoEcho`. Since v0.7.0 the module uses no `awscc` provider, so no Cloud Control action is needed,
and with the label stack turned off (`--terraform-no-label`,
`enable_cfn_stack_label = false`) the deployment makes no CloudFormation call at
all. Every role the module creates, the custom-resource bridge's included,
takes `PermissionsBoundaryArn` when it is set.

The example service role no longer grants `codebuild:*` (v0.7.0): no template
declares a CodeBuild project, and the role keeps only the project lifecycle that an
upgrade from a release before 0.7 needs to delete the old projects, with no action
that starts a build (SDK.T05).

Publishing is a separate privilege. The principal that runs `idp-cli publish`
writes the templates, the image layout and the web UI bundle every deployment from
that bucket runs, and from an x86_64 host it also creates and runs the remote arm64
builder's CodeBuild project in the publishing account (FEAT.T06).
`iam-roles/publisher/IDP-Publisher-Role.yaml` is a least-privilege role for it:
the artifacts bucket and its objects, template validation, an optional push to one
ECR repository, the bucket's key, and the builder's project and log group by name,
with no IAM write (the template creates the builder's service role itself);
`scripts/tests/test_publisher_role.py` derives the calls from the publisher's code.
Whoever holds write access to the artifacts bucket holds the equivalent of a
deployment's code (SDK.T11).

The Region's API Gateway CloudWatch logging role is one setting per account and
Region. By default the stack creates that role and sets it
(`ApiGatewayCloudWatchRole`, `ApiGatewayAccount`, both retained on deletion);
with `ManageApiGatewayAccountSettings=false` (v0.6.16) it creates neither and
relies on the Region's existing setting, so several deployments in one Region do
not overwrite one another. With that setting absent, stage creation at an INFO or
DEBUG log level fails at create rather than running unlogged. Deleting or
replacing the shared role later stops REST API execution logging for every
deployment in the Region, and the stack raises no alarm for it. Since v0.7.1 both
`idp-cli delete` paths read the setting: they keep this deployment's retained role,
with its policy attachment, while the setting names it, delete it once the setting
names another role or none, and report a setting that names a deleted role.

### 7.2 Terraform deployment (experimental)

The module is generated by `terraform/translator` from the published templates and
published beside them as a zip with a SHA-256 checksum file and an
`idp-terraform-latest.json` pointer. It is used from the operator's own root
configuration or written and applied by `idp-cli deploy --terraform`. What this
route adds to the trust model:

- **State is a credential store.** Terraform state holds every setting passed and
  every resource attribute, including the Cognito app client secrets and the
  `SecretString` of the MCP client secrets, in clear. Since v0.7.1 a new
  `idp-cli deploy --terraform` deployment keeps its state in S3 by default
  (`--terraform-state s3`): a bucket `idp-cli` creates or checks, with versioning,
  public access blocked, a TLS-only bucket policy and SSE-S3 (`AES256`) default
  encryption, and a DynamoDB lock table. A working directory an earlier deploy used keeps the backend it
  has, so an existing local state (`./idp-terraform/<stack-name>`) stays local until
  a deploy with `--terraform-state s3` moves it, and `--terraform-state local` keeps a
  new one on disk. Whoever can read that bucket reads every secret the state holds.
  `idp-cli` writes `terraform.tfvars` and `idp-cli-parameters.json` readable by
  their owner only (`write_private` in
  `lib/idp_sdk/idp_sdk/_core/terraform_deploy.py`), and moves a migrated local state
  out of the directory into a private backup; protecting a backend the operator
  wrote is the operator's responsibility. `--terraform-plan-only` runs the deploy's
  checks and writes the plan as text without applying anything; the plan text stays
  in the directory until deleted.
- **Module integrity.** `idp-cli` reads the archive once (a signed read, retried
  unsigned if S3 refuses it), checks it against the pointer's `sha256`, and
  extracts those bytes into `.idp-module/` in the working directory; `main.tf`
  points at that local directory, so `terraform init` downloads no module and the
  bytes checked are the bytes deployed. The pointer sits in the same bucket as the
  archive, so the check detects corruption rather than a writer of that bucket.
  The module is translated from the stamped templates, so the image list's key and
  SHA-256 and every function's image digest are inside the checked archive. A module
  an operator generates with the translator, with or without a plug-in
  (`--plugin`, whose Python code runs when it is loaded), carries no published
  checksum.
- **No `awscc`, no Cloud Control (v0.7.0).** Every resource is a `hashicorp/aws`
  resource. Upgrading a deployment made with an earlier module imports each
  `awscc` resource at its new address and refuses a plan that would recreate one
  (`idp-cli terraform adopt-awscc` for a root configuration of the operator's own).
- **Images and web UI (v0.7.0).** The module has no CodeBuild project and no Lambda
  layer. Its image bootstrap (`aws_lambda_invocation.image_bootstrap`) copies the
  release's images from the published layout into an ECR repository the module
  creates, before any function that uses them, with the same digest checks as the
  CloudFormation stack (§7.3), and its web UI deployer copies the published bundle and
  writes `runtime-config.json`.
- **Custom-resource bridge.** CloudFormation custom resources run through a bridge
  Lambda (`<stack>-cfn-bridge`) that calls each handler as CloudFormation would. Its
  own policy grants no `lambda:InvokeFunction`; each handler grants it through a
  resource policy naming the bridge role. Its bucket is SSE-KMS with the stack key,
  TLS-only and public-access-blocked. The bridge records each resource's physical
  id and treats a new id on an update as CloudFormation does, as a replacement
  followed by a delete for the old id, so the stable ids described in §7 keep an
  update from running a handler's delete step. With `DeployInVPC=true` the bridge
  is attached to the VPC like every other function (v0.7.0).
- **Renamed custom resources are forgotten, not destroyed (v0.7.0).** The module
  drops each custom resource `renames.yaml` lists with a `removed` block carrying
  `lifecycle { destroy = false }`, so no earlier release's handler receives a
  Delete, and leaves out the template's `UpgradeNeutraliser`, which has nothing to
  do under Terraform. `idp-terraform.json` lists those addresses as
  `forgottenAddresses`. OpenTofu before 1.10 cannot read the block, so `idp-cli`
  refuses it before `init`.
- **The read-only label stack** (optional since v0.7.0; `stack_name`, one `WaitConditionHandle`, tags
  `ManagedBy=Terraform` and `ReadOnly=true`) lets `idp-cli` and the SDK address the
  deployment by `--stack-name`. Its parameters' allowed values are exactly their
  applied values, so a CloudFormation update of them is refused, and `NoEcho`
  parameters are left out. `idp-cli deploy` and `delete` without `--terraform`
  refuse a label stack. The SDK installs a hook on the CloudFormation clients it
  creates that answers resource lookups for a label stack from the resource
  directory object in the bridge bucket, so a principal who can write that object
  decides which resources `idp-cli` and SDK callers act on for that deployment; the
  object's integrity rests on the bucket's IAM permissions. Since v0.7.1 those
  callers read the host's client values in Parameter Store first (§7) and use the
  label and the directory object only when the values are not all published, and
  the label's one resource carries a hash of its parameters and outputs, so each
  apply that changes a setting updates the label.
- **Destroy in a VPC (v0.7.1).** The root module waits between deleting its
  VPC-attached functions and deleting their roles (`time_sleep.lambda_eni_release`),
  so Lambda can release their network interfaces; a retained API Gateway logging role
  keeps its policy attachment on destroy.
- **Destructive plans.** `idp-cli deploy --terraform` refuses a plan that deletes or
  replaces a data-holding or retained resource unless given
  `--terraform-allow-replace-stateful`, and a plan that deletes a forgotten address
  whatever its type. A first deploy that finds no state for a name whose label stack
  exists is refused rather than planning the deployment a second time (v0.7.1). Managed-policy attachments are keyed by policy rather than
  position (v0.7.0), so an upgrade that inserts a policy no longer detaches another.
  A failed apply is not rolled back; a deploy that stops before its apply puts the
  state it changed for an `awscc` adoption back.
- **Migration from `genai-idp-terraform`.** `idp-cli terraform
  migrate-from-genai-idp-terraform` has the new deployment adopt the old one's
  buckets, tables, KMS key and Cognito user pool. Each phase is a dry run until
  `--apply`. The module's key policy replaces the adopted key's; the adopted pool's
  users keep their passwords and their group memberships, which become
  authorization in the new deployment's group model; the old deployment's upload
  rule is disabled by the `freeze` phase, and an apply in the old deployment's
  directory afterwards would re-enable it and contend for resources both now hold.
- **Offline checks.** `make terraform-check` (both CIs) translates `template.yaml`,
  runs `init -backend=false` and `validate` with each pinned Terraform and OpenTofu
  release, runs the translator's binary tests (offline `plan` and `apply` on
  fixtures holding only `terraform_data` resources), replays the current translator
  over each listed release's templates, and runs `make terraform-scan-diff`, which
  fails on a pinned `checkov` finding the generated Terraform has and the
  CloudFormation templates do not, for the main module and, since v0.7.1, for each
  in-tree extension's module against its own template, unless it has a reasoned entry in
  `scripts/terraform_scan_baseline.json` (or, for checks with no CloudFormation
  counterpart, a pinned count in `scripts/terraform_scan_tf_only_baseline.json`).
  With each pinned Terraform release the gate also plans the generated module
  offline against mock providers, with no AWS credentials and its proxy pointed at
  a closed local port, under the default parameters, with every true/false
  parameter inverted at once and with a probe one of the template's rules must
  refuse, and plans the GovCloud variant in its own partition (#2738); that
  evaluates the module's `count`s, lookups, validations and template rules.
  OpenTofu is validated but not planned, because its mocks fill computed attributes
  with values the provider's validators reject. No provider is configured that could call AWS, no real
  provider plans it and it is never applied, and a scanner sees only what its
  rules look at.

### 7.3 Container images, the web UI deployment and the in-place upgrade (v0.7.0)

Through 0.6.18 a stack built part of itself: CodeBuild projects in the deployed
account built the web UI and the pattern images, and Lambda layers carried
`idp_common`. From v0.7.0 everything is built by `idp-cli publish`, and the stack's
own custom resources only copy and check what was published. What this path adds to
the trust model, all read in the templates and code rather than measured on a
deployed stack:

- **Image delivery.** The publish uploads the images as one OCI image layout to
  `<prefix>/<version>/images/` of the artifacts bucket, with the image list under a
  content-addressed key, and stamps that key (`ManifestKey`), the list's SHA-256
  (`ManifestSha256`) and every function's digest into the templates. Each stack
  that owns images (the root, and each extension stack for its own) has an inline
  `ImageBootstrapFunction`, the one function that is not an image, serving three
  custom resources: `ImageBootstrapPreflight`, which runs first and refuses an
  update while another stack imports an export this release changes, an
  `ExternalImageRepositoryUri` that is the previous release's pattern-stack
  repository, and an update from a tracking table that would need two new indexes
  at once; `CustomerManagedKmsKeyCheckG2`, the creation-time key check; and
  `ImageBootstrap`, which copies the images into `ImageRepository` (immutable tags,
  encrypted with the stack key, scan on push when `EnableECRImageScanning=true`, pull
  admitted only to the Lambda service for this account's functions) before any
  function is created. The copy refuses an image list whose bytes do not match
  `ManifestSha256`, a manifest that does not match its digest and a blob whose hash
  differs, and keeps exactly the current and previous generations. Its role reads
  only `*/images/*` under the artifacts prefix and writes only that repository.
- **External repository.** With `ExternalImageRepositoryUri` the stack creates no
  repository and the bootstrap only lists and describes the operator's repository
  to check every image is present; it never writes there. Functions still pull by
  digest. The operator's repository policy and lifecycle decide whether the images
  stay, and the parameter's description warns against naming another stack's own
  repository, whose bootstrap deletes that stack's older generations.
- **What the digests prove.** They prove that a stack deploys what its template
  names, and that an image or image list replaced in the bucket after publishing is
  refused. They do not prove who wrote the template: the templates, the layout and
  the web UI bundle share a bucket, so its write permissions are a control on every
  deployment made from it (SDK.T11).
- **Web UI deployment.** `WebUIDeployment` (`src/lambda/webui_deployer`) copies the
  published `webui/webui-<hash>.zip` into the Web UI bucket, checking each file
  against the SHA-256 in the bundle's own manifest, writes `runtime-config.json`
  from the stack's values (user pool, identity pool, API and streaming URLs, Region,
  settings parameter, sign-in options; no secret), invalidates `index.html` and
  `runtime-config.json` under CloudFront, and keeps two generations of files. Its
  role reads only `*/webui/*` of the artifacts prefix, writes only the Web UI
  bucket, and is denied writes under `features/`, which belongs to the extensions'
  UI deployers. The zip is not pinned by a digest in the template, so the manifest
  check detects corruption rather than substitution.
- **The in-place upgrade.** An upgrade from a release with zip functions replaces
  every function, so each custom resource is renamed (`...G2`) or removed, and
  CloudFormation then sends the old one a Delete that runs the previous release's
  code. `UpgradeNeutraliser` runs after every other resource of the root stack and
  before any cleanup, and attaches a shim layer to each such old function so those
  Deletes are answered without acting, removing it again if the update rolls back.
  Its role may change the configuration of, and invoke, only functions of this
  stack's tree, identified by CloudFormation's own `aws:cloudformation:stack-id` and
  `aws:cloudformation:logical-id` tags, whose logical id is one of the old
  custom-resource functions of a supported release; it never changes their code and
  compares `CodeSha256` afterwards. It also deletes the CodeBuild log groups an
  older release's builds left outside the stack, by name. `idp-cli upgrade check`
  runs the same pre-flight before the update and `idp-cli upgrade restore-shims`
  removes a shim a failed rollback left behind (SDK.T12). `idp_common.cfn.custom_resource`
  makes every first-party handler's Delete act only when the stack is really
  removing the resource (§7).

## 8. Security Test Coverage

Four automated test suites back this threat model; results are snapshotted per
release under [`security/test-results/<version>/`](../../test-results/):

| Test | Scope | Threats exercised |
|------|-------|-------------------|
| **SRT** (SAST, IaC, SBOM) | Static analysis and IaC; dependency CVEs are covered separately by `make dep-audit` | Cross-cutting |
| **ZAP DAST** | Authenticated dynamic scan of the REST API | UI.T01, UI.T03, AUTH.T11 |
| **RBAC static** (`make api-test-static`) | Op↔schema↔expectations drift, missing server-side checks; for MCP (checks M1–M5 in `scripts/sdlc/scan_api_rbac.py`), that the `mcp_tools:` table, `MCP_TOOL_POLICY`, the handler's tools and the gateway schema agree, that no tool admits a role its REST equivalent refuses, and that the interceptor and handler call the shared checks | AUTH.T03, AUTH.T08, MCP.T05 |
| **RBAC dynamic** (`make api-test`) | Live multi-role matrix, scope, IDOR, token lifecycle, input validation, TLS; on a stack with MCP, role, listing, scope and forged-caller-block cells per MCP tool (`scripts/api_rbac_mcp.py`); on a stack that isolates tenants it gives its test users a temporary scope matching every profile and reports the cells it cannot exercise there as skipped, never as passed | AUTH.T03, T07–T12, MCP.T05 |

These coverage limits are worth stating alongside that table, because a reader can
otherwise take it as broader assurance than it is. The static suite
covers the chat Function URL routes (S6–S9 in `scan_api_rbac.py`), and the live
suite has cells for that transport (`run_chat_session_idor_suite` in
`scripts/api_security_cases.py`), so a runtime regression on the paths described in
§5.2 is caught only when that suite runs against a deployment (CHAT.T03, CHAT.T06).
The Workflows IAM route is outside both RBAC suites: S5 reads only the host API
template, and neither suite drives the Workflows IAM API (WF.T01). And the static suite asserts each operation against the
expectations manifest and the dispatcher refuses an operation with no entry
(**issue #928**, closed), but neither asserts that a resolver's per-object check —
scope, ownership, review-queue eligibility — exists and matches the right object,
which is the AUTH.T16 residual. The MCP presence checks (M4) see that the shared
checks are called, not what a caller does with the result; the behaviour is held by
the unit suites `lib/idp_common_pkg/tests/unit/test_mcp_access.py` and
`lib/idp_common_pkg/tests/unit/lambdas/test_agentcore_mcp_handler_scope.py`.

None of the four suites deploys or scans a Terraform deployment. The Terraform
route is covered offline by `make terraform-check` and the translator's own tests
(`terraform/translator/tests/`), and a deployed module by `make terraform-parity`,
which compares it resource by resource with a CloudFormation stack of the same
release and is run by hand. `make stacktest-terraform-no-cloudformation` (by hand,
or on a weekly GitLab schedule while it is active) deploys the module under
credentials that deny `cloudformation:*`, processes one document and fails on any
CloudFormation or Cloud Control call from that path; it does not exercise every
function. Release validation also runs it against each release's headless module. The image delivery and upgrade path (§7.3) is covered offline by the unit
suites of `idp_sdk._core.image_bootstrap_handler`, `oci_ecr` and
`src/lambda/upgrade_neutraliser`, and on deployed stacks only by the release's
upgrade and integration runs, which this threat model does not snapshot.

See [`security/README.md`](../../README.md) for how to run each, and
`security/threat-modeling/README.md` for how this corpus is kept current
(`make check-threat-model-currency`).
