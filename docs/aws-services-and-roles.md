---
title: "AWS Services and IAM Role Requirements for GenAI IDP Accelerator"
description: "AWS services used and IAM role requirements"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# AWS Services and IAM Role Requirements for GenAI IDP Accelerator

This document outlines the AWS services used by the GenAI Intelligent Document Processing (IDP) Accelerator solution, along with the IAM role scopes needed for deployment and operation.

> **Architecture note:** The solution now uses a **unified pattern stack** (`patterns/unified/`) controlled by the `use_aws_blueprints` configuration flag, rather than the historical separate Pattern 1/2/3 stacks. "Blueprint mode" (`use_aws_blueprints: true`) uses Bedrock Data Automation or Amazon Textract Insights, as the profile's `blueprint_service` chooses; "Pipeline mode" (`use_aws_blueprints: false`) uses Textract OCR + Bedrock classification/extraction. References to "Pattern 1/2/3" below are retained only where they aid historical understanding.

## AWS Services Used

### Core Infrastructure Services

| Service | Usage | Deployment | Runtime |
|---------|-------|------------|---------|
| **Amazon S3** | Stores input documents, processed outputs, and web UI assets | ✓ | ✓ |
| **Amazon DynamoDB** | Tracks document processing, manages configurations and concurrency, stores each user's [Inbox](./web-ui.md#inbox) messages (`NotificationsTable`), and holds HITL review queues, assignments and Test Studio queue summaries (`HITLTable`) | ✓ | ✓ |
| **AWS Lambda** | Executes document processing functions and business logic | ✓ | ✓ |
| **AWS Step Functions** | Orchestrates document processing workflows and the data-mart rollup schema-migration (`DataMartMigrationStateMachine`, retry-safe/chunked/resumable — see [reporting-sql-layer.md](./reporting-sql-layer.md) §Track A and [data-mart-migration-runbook.md](./data-mart-migration-runbook.md)) | ✓ | ✓ |
| **Amazon SQS** | Queues documents for processing and handles throttling; carries bulk Skip All Reviews jobs (`BulkReviewJobQueue` and its dead-letter queue, in the API resolvers stack) | ✓ | ✓ |
| **Amazon EventBridge** | Triggers document processing workflows when files are uploaded | ✓ | ✓ |
| **Amazon CloudFront** | Delivers the web UI with global distribution (default hosting mode) | ✓ | ✓ |
| **Amazon API Gateway** | Backs the web UI's data API — a REST API with a Cognito User Pools authorizer in front of a dispatcher Lambda, which is how every UI query and mutation reaches the backend (see [AppSync → REST API Migration](./migration-appsync-to-rest.md)). Can alternatively serve the web UI itself (S3 proxy) for VPC-based deployments (see [API Gateway Hosting](./apigateway-hosting.md)) | ✓ | ✓ |
| **Amazon ECR** | Holds the container image of every Lambda function (all except `ImageBootstrapFunction`) in the stack's own repository, `ImageRepository`, which the image bootstrap fills at deployment from the published release, or in a repository you own (`ExternalImageRepositoryUri`) | ✓ | ✓ |
| **Amazon ECS (AWS Fargate)** | Optional, Terraform deployments only (`EnableExtensionTerraformRunner=true`): the extension Terraform runner, one Fargate task per install, update or uninstall of an extension, started by an Admin from the web UI (see [Extensions on a Terraform host](./feature-platform.md#extensions-on-a-terraform-host)) | ✓ | ✓ |
| **AWS CloudFormation** | Deploys and manages the solution infrastructure | ✓ | |
| **AWS SAM** | Simplifies serverless application deployment | ✓ | |
| **AWS CodeBuild** | Not used by a deployed stack: container images and the web UI are built when a release is published. A publish from source may use it in the publishing account for two optional images (see [Publishing from source](#publishing-from-source-not-part-of-a-deployed-stack)), and an in-place upgrade of a stack created before 0.7 deletes that stack's old CodeBuild projects (a Terraform re-apply of the previous module recreates them) | (upgrade only) | |
| **AWS Systems Manager (Parameter Store)** | Stores and retrieves runtime configuration/settings parameters | ✓ | ✓ |

### AI/ML Services

| Service | Usage | Deployment | Runtime |
|---------|-------|------------|---------|
| **Amazon Bedrock** | Provides foundation models for document understanding | ✓ | ✓ |
| **Amazon Bedrock Guardrails** | Enforces content safety, information security, model usage policies, and [Automated Reasoning Checks](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-automated-reasoning.html) | ✓ | ✓ |
| **Amazon Textract** | Extracts text and data from documents (OCR) in Pipeline mode | | ✓ |
| **Amazon SageMaker (MLflow)** | Optional managed MLflow tracking server for logging processing metrics/experiments. Set `EnableMLflow=true` and give the server's ARN in `MlflowTrackingURI` (required when enabled). ⚠️ See the note below before relying on it. | | ✓ |
| **Amazon Bedrock Knowledge Base** | Enables semantic document querying (optional) — backed by S3 Vectors (default) or OpenSearch Serverless | ✓ | ✓ |
| **Bedrock Data Automation (BDA)** | Automates document processing workflows (Blueprint mode, `use_aws_blueprints: true`) | ✓ | ✓ |
| **Amazon Textract Insights** | Optional service for Blueprint mode, selected per profile with `blueprint_service: textract-insights`, and an optional Pipeline mode OCR backend (`ocr.backend: textract-insights`); see [Amazon Textract Insights](./textract-insights.md). Blueprint projects and blueprints are created at runtime by the sync; the stack-scoped OCR project is created by a custom resource Lambda, not by CloudFormation itself | | ✓ |
| **Amazon Bedrock AgentCore** | Optional MCP gateway for external application access (enabled via `EnableMCP`) | ✓ | ✓ |
| **Amazon Comprehend** | Optional PII detection (`DetectPiiEntities`) for the PII Anonymization extension's tokenize-and-restore mode. Used only when that extension is installed and a profile runs that mode | | ✓ |

> ⚠️ **MLflow logging does not currently reach the tracking server.** `EnableMLflow=true`
> creates the `MLflowLoggerFunction` in the pattern stack and hands it `MlflowTrackingURI`,
> and the function's one caller is the test-results resolver in `nested/api-resolvers/`.
> The parent stack does not pass the pattern stack's `MLflowLoggerFunctionArn` output down
> to that stack, so the resolver's `MLFLOW_LOGGER_FUNCTION_ARN` is always empty and the
> logger is never invoked. The parameters above are wired correctly and the tracking server
> is not charged for runs it never receives; nothing else is affected. Tracked in
> [issue #1553](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1553).

### Auth & API Services

| Service | Usage | Deployment | Runtime |
|---------|-------|------------|---------|
| **Amazon Cognito** | Manages user authentication and authorization. The User Pool fronts the UI's REST API as a **User Pools authorizer** (authentication only — per-role authorization is enforced in each resolver, see [rbac.md](./rbac.md)), and the Identity Pool's authenticated role SigV4-signs the chat streaming Lambda Function URL | ✓ | ✓ |
| **Amazon SES** (optional) | Sends the user pool's invitation, verification and password-reset emails when `CognitoEmailSesIdentityArn` names a verified SES identity; otherwise unused, and Cognito sends with its own email. Cognito calls SES with its service-linked role `AWSServiceRoleForAmazonCognitoIdpEmailService` (`ses:SendEmail`, `ses:SendRawEmail`), so no role of the stack holds an SES permission. See [Sending Cognito's emails through Amazon SES](./deployment.md#sending-cognitos-emails-through-amazon-ses) | — | ✓ |
| **AWS WAF** | Protects the UI's REST API from unwanted sources (optional) — a REGIONAL WAFv2 WebACL associated with the REST API stage, enabled when `WAFAllowedIPv4Ranges` is set to anything other than the allow-all default. The web ACL logs every request it allows or blocks to the CloudWatch Logs group `aws-waf-logs-<StackName>-api` (retention `LogRetentionDays`, customer-managed key); WAF adds its delivery permission to the account's CloudWatch Logs resource policy when the logging configuration is created | ✓ | ✓ |
| **AWS Marketplace (Agreement / Catalog / Entitlement)** | Subscription checks for paid Feature Platform extensions. In the **host** stack, buyer-side `SearchAgreements`. In the optional **Seller Entitlement Service** (deployed separately, into a *seller* account), seller-side `SearchAgreements` + `ListEntities` | — | ✓ |

### Monitoring & Operations

| Service | Usage | Deployment | Runtime |
|---------|-------|------------|---------|
| **Amazon CloudWatch** | Provides monitoring, logging, and alerting | ✓ | ✓ |
| **AWS X-Ray** | Distributed tracing for the Lambda functions and state machines, controlled by `EnableXRayTracing` (default `true`). Traced functions need `xray:PutTraceSegments` / `xray:PutTelemetryRecords`: SAM attaches its X-Ray managed policy to any execution role it generates, and the roles declared explicitly in the templates carry `AWSXrayWriteOnlyAccess`. Billed per trace recorded — see [monitoring.md](./monitoring.md#x-ray-tracing), which also covers what `EnableXRayTracing=false` does not reach | — | ✓ |
| **AWS SNS** | Delivers operational alerts and notifications | ✓ | ✓ |
| **AWS KMS** | Manages encryption keys for secure data storage | ✓ | ✓ |
| **Amazon GuardDuty** | Optional Malware Protection for S3 on the input bucket, gating document ingest on a clean scan verdict. Only when `MalwareScanning` is not `DISABLED`; with `CREATE_PLAN` the stack creates the protection plan (needing GuardDuty permissions at deploy time), with `GATE_ONLY` it creates nothing and reads verdicts from a plan managed elsewhere. See [malware-scanning.md](./malware-scanning.md) | ✓ | ✓ |

### Analytics & Reporting

| Service | Usage | Deployment | Runtime |
|---------|-------|------------|---------|
| **AWS Glue** | Data Catalog (database + tables) and crawler for evaluation/reporting metrics, including the `metering_hourly`, `metering_daily`, `metering_docs_hourly`, `metering_docs_daily`, `control_plane_hourly`, and `data_plane_lambda_hourly` rollup tables added by the Reporting SQL Layer | ✓ | ✓ |
| **Amazon Athena** | Queries evaluation/metering/rollup tables for analytics; scheduled `DataMartRollupFunction` writes `INSERT INTO` the rollup tables hourly + daily | ✓ | ✓ |
| **AWS Resource Groups Tagging API** | The `DataMartRollupFunction` uses `tag:GetResources` both to discover Lambdas in this stack's tree (root, nested, and default-named feature stacks, the last discovered under `aws:cloudformation:stack-name` on either deployment type) and to read the `idp:feature-id` tag those Lambdas carry, for control-plane cost attribution | | ✓ |
| **Amazon OpenSearch Serverless** | Optional vector store for the Bedrock Knowledge Base (the default vector store is S3 Vectors; `KnowledgeBaseVectorStore: OPENSEARCH_SERVERLESS` selects this instead) | ✓ | ✓ |

## IAM Role Requirements

### Enterprise Deployment Considerations

For organizations with Service Control Policies (SCPs) that mandate permissions boundaries on all IAM roles, the solution provides comprehensive support through the `PermissionsBoundaryArn` parameter. This optional parameter can be specified during deployment to attach a permissions boundary to all IAM roles (both explicit roles and implicit roles created by AWS SAM functions).

> **The boundary is optional for the stack but required by the delegated
> deployment role.** If you deploy through the example CloudFormation service role
> in [iam-roles/cloudformation-management/](../iam-roles/cloudformation-management/README.md),
> a boundary is **mandatory**: that stack's `CreatedRolePermissionsBoundaryArn`
> parameter has no default, and the same ARN must be passed here as
> `PermissionsBoundaryArn`. The service role's `iam:CreateRole` grant carries an
> `iam:PermissionsBoundary` condition, which is the mechanism that stops a
> delegated deployment identity from being able to create a role more powerful
> than itself. Deploying with an empty `PermissionsBoundaryArn` through that role
> fails on `iam:CreateRole` by design. Deploying with administrator credentials is
> unaffected.
>
> Do **not** confuse that with the service-role template's second, optional
> parameter `ServiceRolePermissionsBoundaryArn`, which caps the deployment role
> itself and must be left blank or set to a *wide* policy. Passing the tight
> runtime boundary there stops the role deploying anything.
>
> If the IDP stack already exists and was deployed before that role was hardened,
> read "Updating an Existing Deployment" in the service role's README first: three
> detectable configurations wedge the update in `UPDATE_ROLLBACK_FAILED`.

**Usage:**
```bash
aws cloudformation deploy \
  --template-file template.yaml \
  --parameter-overrides PermissionsBoundaryArn=arn:aws:iam::123456789012:policy/MyPermissionsBoundary \
  --capabilities CAPABILITY_IAM
```

When no permissions boundary is specified, roles deploy normally, ensuring backward compatibility.

### Publishing from source (not part of a deployed stack)

`idp-cli publish` may also use AWS CodeBuild in the **publishing** account: an image whose build steps need native arm64 (the Strands Decider image, and the Test Set Generator's container on a host without QEMU) is built there when the publishing host cannot build it, by a CodeBuild project and a CloudWatch Logs group the publish creates once per Region and reuses, running as an IAM service role. That role is created either in advance by [`iam-roles/publisher/IDP-Publisher-Role.yaml`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/iam-roles/publisher/README.md) (named to the publish with `IDP_REMOTE_ARM64_ROLE_ARN`, so the publish needs no IAM write) or by the publish itself. It can be assumed only by that project, and can only write its own log group, read staged build inputs and write build outputs under `idp-remote-arm64-builds/` of the artifacts bucket. [`iam-roles/publisher/IDP-Publisher-Role.yaml`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/iam-roles/publisher/README.md) also creates a least-privilege publisher role for publishing, this builder included. The permissions the publishing identity needs for it, and how to remove the three resources, are in [Deployment](./deployment.md#images-whose-build-runs-arm64-code-the-remote-arm64-builder). A deployed stack creates and needs none of it.

### Deployment Roles

Deploying this solution requires an IAM role/user with the following permissions.

> **Ready-to-use CloudFormation service role:** Rather than granting these
> permissions directly to deploying users, administrators can provision the
> example **CloudFormation service role** in
> [iam-roles/cloudformation-management/](../iam-roles/cloudformation-management/README.md).
> It bundles the deployment permissions below into a single role that
> CloudFormation assumes on a user's behalf, so developers/DevOps can deploy and
> manage IDP stacks with only `iam:PassRole`, plus the `ssm:GetParameter` an
> extension install makes, both in the managed policy the role's stack creates,
> instead of broad administrator access. See also [Deployment → Administrator Access Requirements](./deployment.md#administrator-access-requirements).
>
> That role is a **deployment** role, not a least-privilege one. It still holds
> `cloudformation:*` plus a service wildcard for each service the templates
> deploy, because a CloudFormation service role must be able to create, update,
> **and roll back** every resource type in every optional feature of the
> templates. What contains
> it is not narrow actions but three constraints, which its own template now
> requires: a mandatory `CreatedRolePermissionsBoundaryArn` (its `iam:CreateRole`
> grant carries an `iam:PermissionsBoundary` condition, so it cannot mint a role
> outside the boundary), a `ManagedStackNamePrefix` that scopes its IAM
> role/policy grants to resource names beginning with that prefix, and a trust
> policy that admits only the CloudFormation service principal in the same
> account. Read the "Read This Before Granting the Role" and "What Remains Broad,
> and Why" sections of that
> [README](../iam-roles/cloudformation-management/README.md) before granting it.

#### Essential Permissions
* `cloudformation:*` - Create and manage CloudFormation stacks
* `iam:*` - Create and manage IAM roles and policies. This is the one entry the
  example service role deliberately does **not** grant as a wildcard: it holds a
  named list of role/policy actions, scoped to the stack name prefix, with
  `iam:CreateRole` gated on the permissions boundary and explicit denies on
  removing that boundary, editing the boundary policy, editing the service role
  itself, and creating IAM users or access keys
* `lambda:*` - Create and configure Lambda functions
* `states:*` - Create and manage Step Functions state machines
* `s3:*` - Create buckets and manage S3 resources
* `dynamodb:*` - Create and configure DynamoDB tables
* `sqs:*` - Create and configure SQS queues
* `events:*` - Create and configure EventBridge rules
* `cloudfront:*` - Create and configure CloudFront distributions
* `cognito-idp:*` - Create and configure Cognito user pools 
* `cognito-identity:*` - Create and configure Cognito identity pools for AWS service access
* `apigateway:*` - Create and configure the UI ⇄ backend REST API (and the optional API Gateway UI host)
* `appsync:*` - **Legacy, retained for upgrades only.** No template creates an AppSync API any more (see [AppSync → REST API Migration](./migration-appsync-to-rest.md)); the grant remains so that an in-place update of a stack created *before* that migration can delete the AppSync resources it still owns. Safe to drop once no pre-migration stacks remain.
* `logs:*` - Create and configure CloudWatch log groups
* `cloudwatch:*` - Create and configure CloudWatch dashboards and alarms
* `sns:*` - Create and configure SNS topics

#### Feature-Specific Permissions
* `bedrock:*` - Create and invoke Bedrock resources (all modes)
* `ecr:*` - Create the stack's image repository and set its policies (the images are written into it by the image bootstrap's own role, not by the deployment role)
* `glue:*` - Create the reporting database and tables (evaluation reporting).
  `athena:*` is needed to *query* that data, not to deploy it — no template
  declares an `AWS::Athena` resource, so the example service role does not grant it
* `aoss:*` / `opensearch-serverless:*` - Create OpenSearch Serverless collections (Knowledge Base feature, only when `KnowledgeBaseVectorStore: OPENSEARCH_SERVERLESS`; the default S3 Vectors store does not need this)
* `s3vectors:*` - Create the section search vector bucket and index (only when `SectionVectorSearch: ENABLED`; see [Section Search](section-search.md)). The knowledge base's S3 Vectors store is created by its own custom-resource Lambda and does not need this
* `kms:*` - Create KMS keys for encryption
* `wafv2:*` - Configure WAF rules (optional)
* `ec2:*` - Create the VPC-attached resources used by the private/VPC hosting
  variants and the optional bastion host
* `scheduler:*` / `secretsmanager:*` - Optional scheduled jobs and stored secrets
* `ssm:*` - Configuration parameters
* `iam:CreateServiceLinkedRole` for `email.cognito-idp.amazonaws.com` - Only with `CognitoEmailSesIdentityArn` set, and only the first time a user pool in the account sends through SES: Cognito creates its `AWSServiceRoleForAmazonCognitoIdpEmailService` role with the credentials of the principal applying the user pool change. The example CloudFormation service role already allows service-linked roles
* CodeBuild project lifecycle actions only (`codebuild:CreateProject`, `UpdateProject`, `BatchGetProjects`, `DeleteProject` and the visibility and webhook actions, no `codebuild:StartBuild`) - **Upgrade only.** No template declares a CodeBuild project; an in-place upgrade of a stack created before 0.7 deletes that stack's old projects, which needs these (see `LegacyCodeBuildProjectLifecycle` in `iam-roles/cloudformation-management/IDP-Cloudformation-Service-Role.yaml`)

> **Runtime-only services are not deployment permissions.** `textract:*` and
> `sagemaker:*` are not needed to *create* the stack: no template declares an
> `AWS::Textract` or `AWS::SageMaker` resource. Textract is called at runtime by the
> OCR Lambda, and SageMaker (MLflow tracking) at runtime by the evaluation path —
> both via the scoped Lambda execution roles described under
> [Runtime Roles](#runtime-roles) — so the example CloudFormation service role grants
> neither.

> **Note:** Earlier releases used Amazon SageMaker to host a UDOP classification endpoint (the former "Pattern 3"). The unified architecture no longer deploys a SageMaker inference endpoint; document classification is performed by Bedrock foundation models (with optional custom/fine-tuned model ARNs). SageMaker now appears only in the optional MLflow tracking integration.

### Runtime Roles

The solution creates various IAM roles to run different components of the system.

Every Lambda function with a log group declared in its template has a role that denies `logs:CreateLogGroup` on that group. The template creates the group with its retention period and encryption key before the function exists, so the deny changes nothing while the group is there. If the group is deleted, by a stack delete while the function is still running or by hand, the deny stops Lambda from recreating it on the function's next log delivery with no retention and no key. A function whose group was deleted by hand on a running stack keeps running, but its logs are dropped until the group exists again. To restore it, recreate the group under the same name with the stack's retention period and encryption key (`aws logs create-log-group --log-group-name <name> --kms-key-id <key ARN>`, then `aws logs put-retention-policy`); a stack update does not recreate a resource that was deleted outside CloudFormation.

Key role scopes include:

#### Document Processing Roles
* **Queue Processing Role**:
  * `sqs:ReceiveMessage`, `sqs:DeleteMessage`, `sqs:GetQueueAttributes`
  * `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem`
  * `states:StartExecution`
  * `states:ListExecutions` (read-only, scoped to this stack's state machine — used to reconcile the workflow-concurrency counter against the executions that are really running, so a leaked counter cannot permanently stop the stack admitting documents)
  * `states:StopExecution` (scoped to executions of this stack's own state machine — used only to stop an execution the processor has just started when the document was aborted while that start was in flight, so the abort is not overwritten by a running workflow)
  * `s3:GetObject` on the Configuration bucket's `config_revisions/*` prefix, and `s3:ListBucket` on that bucket conditioned on the same prefix (reads the body of the configuration revision a document is pinned to, so BDA or Pipeline routing follows that revision; the prefix-scoped `ListBucket` is the grant every revision-body reader carries, because S3 answers a missing key with 403 rather than 404 to a caller with no `ListBucket`)
  * `cloudwatch:PutMetricData` (restricted by an `IAM` condition to the stack's own metric namespace — publishes the concurrency-counter drift the `ConcurrencyCounterDriftAlarm` watches)
  * `logs:CreateLogStream`, `logs:PutLogEvents`, with `logs:CreateLogGroup` denied on its own log group

* **Workflow Tracker Role** (the Lambda that records a run of the state machine when it ends):
  * `events:PutEvents` on the account's `default` event bus only, conditioned on `events:source` being `idp.workflow-tracker`: publishes the [IDP Document Status Change](document-status-events.md) event after it writes a document's final status
  * `cloudwatch:PutMetricData` (restricted to the stack's own metric namespace)
  * `sqs:SendMessage` on the DocumentQueue: the run a routing rule's `run_from` action asks for, queued once the run that asked for it has ended (see [Review Routing](./review-routing.md#outcomes))
  * `s3:GetObject` on `config_revisions/*` in the Configuration bucket, and `s3:ListBucket` limited to that prefix: the profile a `run_from` outcome names is checked at the revision the run will be pinned to
  * `lambda:InvokeFunction` on the Job Tracker function, on a stack with the Jobs API: when the run a `run_from` action asks for isn't queued, the tracker finishes the /Jobs API file itself, and hands a job it completed to the Job Tracker for its results zip
  * the Tracking, Concurrency, review-queue and Inbox table, Working, Output and Input bucket, and reporting-function grants its other work needs

* **Step Functions Execution Role** (the document processing state machine, `DocumentProcessingStateMachine` in `patterns/unified/template.yaml`):
  * `lambda:InvokeFunction` on each function a task state invokes
  * `states:StartExecution`, `states:DescribeExecution`, `states:StopExecution` on this state machine (its bare and labelled ARNs) and its child executions: the shard Maps and the section Maps of a large document are Distributed Maps whose iterations are child executions of the same state machine, started and stopped by their Map Runs as this role
  * `s3:GetObject`, `s3:PutObject`, `s3:ListBucket` on the working bucket, and `s3:ListMultipartUploadParts`, `s3:AbortMultipartUpload` on its `map_results/*` prefix, where the Distributed section Maps' `ResultWriter` exports their results with a multipart upload
  * `kms:GenerateDataKey`, `kms:Encrypt`, `kms:Decrypt` on the customer-managed key, conditioned on `kms:ViaService` being S3, because the working bucket's default encryption is that key and S3 calls KMS as the uploader of that export
  * CloudWatch Logs delivery for the state machine's log group (`CloudWatchLogsFullAccess`)

* **Step Function Execution Resolver Role** (`GetStepFunctionExecutionResolverFunction` in `nested/api-resolvers/template.yaml`, the processing-flow view of a document):
  * `states:DescribeExecution` and `states:GetExecutionHistory` on `execution:<stack name>-*:*`, which also covers a Distributed Map's child executions at both levels: a section's child execution (`execution:<state machine>/<Map Run label>:<id>`) and a shard's child execution started inside one, whose ARN may carry the section Map's label ahead of the shard Map's (`execution:<state machine>/<section label>/<shard label>:<id>`); the grant's `*` matches either shape
  * `states:ListExecutions` on the document processing state machine and its Map Runs (`mapRun:<state machine>/*`), to list the child executions of a Map Run named in the history; both resource types are granted for the reason given under the Agent Roles

* **OCR Processing Role**:
  * `textract:AnalyzeDocument`, `textract:DetectDocumentText`
  * `textract:StartDocumentInsights`, `textract:GetDocumentInsights` on the account and Region's Textract `project/*` and `job/*` (the `textract-insights` OCR backend; Textract reads the page image and writes its job output with this role's S3 and KMS grants)
  * `s3:GetObject`, `s3:PutObject`
  * `logs:*`

* **Classification Role**:
  * `bedrock:InvokeModel`, `bedrock:InvokeModelWithResponseStream`, `bedrock:GetInferenceProfile`
  * `bedrock:ApplyGuardrail` (when Guardrails configured)
  * `s3:GetObject`, `s3:PutObject`
  * `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem` (tracking & configuration tables)
  * `cloudwatch:PutMetricData`
  * `logs:*`
  * `s3vectors:PutVectors`, `QueryVectors`, `GetVectors`, `DeleteVectors` on the section vector index, only when `SectionVectorSearch` is `ENABLED` (stores each section's embedding; see **Section search roles** below)
  * (Optional custom classification model invoked via Lambda hook / custom model ARN; no SageMaker endpoint is used.)

* **Section search roles** (only when `SectionVectorSearch` is `ENABLED`; see [Section Search](section-search.md#encryption-and-permissions)). Every grant names the one section vector index, and each role also gets `kms:Decrypt` on the stack's key, which every S3 Vectors call on an encrypted index needs:
  * the document delete resolver (`DeleteDocumentResolverFunction`) and the workflow tracker: `s3vectors:QueryVectors`, `GetVectors`, `DeleteVectors`, to delete a document's vectors with it
  * the agent chat processor, the chat stream processor, the agent processor and the MCP handler: `s3vectors:QueryVectors`, `GetVectors`, for the Analytics agent's `search_document_sections` tool
  * the daily sweep (`SectionVectorSweepFunction`, a role of its own): `s3vectors:ListVectors`, `GetVectors`, `DeleteVectors`, and `logs:CreateLogGroup` denied on its log group

* **Extraction Role**:
  * `bedrock:InvokeModel`
  * `bedrock:ApplyGuardrail` (when Guardrails configured)
  * `s3:GetObject`, `s3:PutObject`
  * `logs:*`

* **Routing Role** (the Review Routing step, which decides after policy rule validation whether a document is held in a review queue, continues, ends as rejected, or ends so a routing rule's `run_from` action runs it again under another profile; the same function evaluates a [routing table at a hook point](./review-routing.md#tables-at-hook-points), invoked by the pipeline hooks dispatcher, whose role holds `lambda:InvokeFunction` on this one function for it, and `s3:GetObject` on the Configuration bucket's `config_revisions/` prefix, with `s3:ListBucket` on that prefix, to read the tables of the revision a document is pinned to):
  * `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem`, `dynamodb:Query` on `HITLTable` and its indexes (only on a stack that has one): the document's review item, the queue definitions, the item of a document it places and its history. No delete
  * `dynamodb:GetItem`, `dynamodb:UpdateItem` on the Tracking table (the review attributes of the document's row, and the routing record of a `run_from` outcome, `RoutingRerun`, which keeps the values the routing rule read out of the execution), and `dynamodb:PutItem` on it for the document history entries it records (see **Document history writers** below)
  * SAM `DynamoDBReadPolicy` on the Configuration table, `s3:GetObject` on `config_revisions/*` in the Configuration bucket and `s3:ListBucket` limited to that prefix (the configuration at the revision the document is pinned to). No write
  * `s3:GetObject` on the Output bucket (section results and the policy rule validation summary) and `s3:DeleteObject` limited to `*/review/*` in it (the status object of a review the run withdraws). No write to the Output bucket
  * `s3:GetObject`, `s3:PutObject` on `compressed_documents/*` in the Working bucket (the document passed between states)
  * `kms:Encrypt`, `kms:Decrypt`, `kms:ReEncrypt*`, `kms:GenerateDataKey*`, `kms:DescribeKey` on the customer-managed key
  * `cloudwatch:PutMetricData`, limited to the stack's namespace
  * `lambda:InvokeFunction` on the DMN engine's `live` alias only, for a [routing table](./review-routing.md#engines) that names the `kie` engine. Headless stacks have no engine and no such grant
  * `logs:CreateLogStream`, `logs:PutLogEvents`

* **Apply Review Changes Role** (the first step of the run that follows a completed review, which writes the reviewer's corrections onto the section results):
  * `dynamodb:GetItem`, `dynamodb:UpdateItem`, `dynamodb:Query` on `HITLTable` and its indexes (only on a stack that has one): the document's review item and the reviewer's drafts. It creates no item
  * `dynamodb:GetItem`, `dynamodb:UpdateItem` on the Tracking table (the document's row after the review is applied), and `dynamodb:PutItem` on it for the document history entries it records: the completed review and the reviewer's field edits (see **Document history writers** below)
  * SAM `DynamoDBReadPolicy` on the Configuration table, `s3:GetObject` on `config_revisions/*` in the Configuration bucket and `s3:ListBucket` limited to that prefix. No write
  * `s3:GetObject`, `s3:PutObject` on the Output bucket (the section results it rewrites and the drafts it reads). No delete
  * `s3:GetObject`, `s3:PutObject` on `compressed_documents/*` in the Working bucket (the document passed between states)
  * `kms:Encrypt`, `kms:Decrypt`, `kms:ReEncrypt*`, `kms:GenerateDataKey*`, `kms:DescribeKey` on the customer-managed key
  * `cloudwatch:PutMetricData`, limited to the stack's namespace
  * `logs:CreateLogStream`, `logs:PutLogEvents`

* **Textract Insights OCR Project Role** (custom resource Lambda managing the stack-scoped OCR project for the `textract-insights` OCR backend; commercial partition only):
  * `textract:CreateProject`, `textract:GetProject`, `textract:UpdateProject`, `textract:DeleteProject` on the account and Region's Textract `project/*`
  * `textract:ListProjects` on `*` (a collection operation with no resource to scope it to; used only to find its own project by name)
  * `kms:Encrypt`, `kms:Decrypt`, `kms:ReEncrypt*`, `kms:GenerateDataKey*`, `kms:DescribeKey` on the customer-managed key
  * `logs:CreateLogGroup` denied on its own log group, as for every function with a declared group

* **BDA Integration Role** (Blueprint mode, `use_aws_blueprints: true`):
  * `bedrock:InvokeDataAutomationAsync`
  * `textract:StartDocumentInsights` on the stack's own account and Region's Textract `project/*`, `job/*` and `blueprint/*` (a profile with `blueprint_service: textract-insights`; Textract reads the input and writes the results with this role's S3 and KMS grants)
  * `textract:GetDocumentInsights` on the account and Region's Textract `job/*`, and `bedrock:GetDataAutomationStatus` on the account's `data-automation-invocation/*` (read-only: when the wait for a job's result ends, `DescribeDataAutomationTimeoutStep` asks the service for the job's status so the step can name it)
  * `bedrock:GetDataAutomationProject`, `bedrock:ListDataAutomationProjects`, `bedrock:GetBlueprint`, `bedrock:GetBlueprintRecommendation`
  * `s3:GetObject`, `s3:PutObject`
  * `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem`
  * `cloudwatch:PutMetricData`
  * No SSM action: the results function reads no Parameter Store parameter
  * `logs:*`

#### Web UI & API Roles
* **API Dispatcher Role** (the single Lambda behind `POST /op/{field}`, which fans a request out to the per-field resolver Lambdas and serves the DynamoDB-direct fields in process):
  * SAM `DynamoDBCrudPolicy` on the Tracking, Discovery Tracking and Agent tables, for the DynamoDB-direct fields it serves itself
  * `kms:Decrypt`, `kms:GenerateDataKey` on the customer-managed key that encrypts those tables
  * `lambda:InvokeFunction` on the stack's resolver functions (by function-name prefix) and the main-stack resolver ARNs in its field → function map
  * `ssm:GetParameter` on the stack's field → function map parameter, read at cold start

* **API Gateway CloudWatch Logging Role** (created when `LogLevel` is `INFO` or `DEBUG` and `ManageApiGatewayAccountSettings` is `true`, the default):
  * Managed policy `AmazonAPIGatewayPushToCloudWatchLogs` (assumed by `apigateway.amazonaws.com`)
  * Registered as the account-level API Gateway CloudWatch role (`AWS::ApiGateway::Account`) to enable REST API stage access logging. This setting is per account per region and is retained on stack deletion so other stacks' logging keeps working. `idp-cli delete` (and `delete --terraform`, which also keeps the role's policy attachment) keeps the role while the setting names it and deletes it once the setting names another role or none. With `ManageApiGatewayAccountSettings=false` neither the role nor the setting is created and the deployment uses the role the Region already has — see [Monitoring](./monitoring.md#manageapigatewayaccountsettings--one-deployment-per-region-owns-the-api-gateway-logging-role).

* **Configuration Resolver Role** (API resolver Lambda for configuration CRUD + Z3 RuleJSON generation):
  * `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem`, `dynamodb:DeleteItem`, `dynamodb:Query`
  * `s3:GetObject` (configuration bucket)
  * `kms:Encrypt`, `kms:Decrypt`, `kms:GenerateDataKey*`
  * `bedrock:InvokeModel` (foundation models + inference profiles, for Z3 RuleJSON translation via `generateRuleJson` mutation)
  * `bedrock:DeleteDataAutomationProject`, `bedrock:GetDataAutomationProject`, `bedrock:DeleteBlueprint`, `bedrock:ListBlueprints` (deleting a profile's linked BDA project and the blueprints this stack created for it)
  * `textract:DeleteProject`, `textract:GetProject`, `textract:DeleteBlueprint`, `textract:ListBlueprints` on the account and Region's Textract `project/*` and `blueprint/*` (deleting a profile's linked Textract Insights project and its blueprints)
  * `dynamodb:GetItem`, `dynamodb:Query` on `HITLTable` (the table only, and only on a stack that has one), to check that each review queue a [routing rule](./review-routing.md) names is a production queue when a profile's routing rules are saved. No write: this role never creates, changes or seeds a queue

* **Notifications Resolver Role** (API resolver Lambda that serves each user's own [Inbox](./web-ui.md#inbox)):
  * `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem`, `dynamodb:Query`, `dynamodb:BatchGetItem`, `dynamodb:BatchWriteItem` on `NotificationsTable` and its `UnreadIndex`. Deletes go through `BatchWriteItem`; there is no `DeleteItem`, Cognito or configuration access
  * `kms:Encrypt`, `kms:Decrypt`, `kms:ReEncrypt*`, `kms:GenerateDataKey*`, `kms:DescribeKey` on the customer-managed key

* **Review Queues Resolver Role** (API resolver Lambda for the review queue operations: queue lists, claims, drafts, dispositions and the Admin supervisor actions):
  * `dynamodb:GetItem`, `PutItem`, `UpdateItem`, `DeleteItem`, `Query`, `BatchGetItem`, `BatchWriteItem`, `ConditionCheckItem` on `HITLTable` and its indexes, and the Inbox producer set on `NotificationsTable`
  * `dynamodb:GetItem`, `PutItem`, `Query`, `UpdateItem` on the Tracking table (`PutItem` for the document history entry each queue action records; see **Document history writers** below); `Scan`, `GetItem`, `Query` on the Configuration table; `GetItem`, `Query` on the Users table
  * `sqs:SendMessage` on the DocumentQueue (finalize runs); S3 read/write of `review/` objects in the Output bucket and writes to the Working bucket
  * `cognito-idp:ListUsersInGroup`, `ListUsers`, `AdminListGroupsForUser` on the user pool; the customer-managed key (data encryption, and sealing page tokens); `cloudwatch:PutMetricData` in the stack's namespace
  * `lambda:InvokeFunction` on the Reprocess Document Resolver function (`sendBackReviewItem` asks it for the run) and on the DMN engine's `live` alias (`testRoutingTable` evaluates a table that names the `kie` engine), and on no other function; and `s3:GetObject` on `config_revisions/*` in the Configuration bucket with `s3:ListBucket` limited to that prefix (`testRoutingTable` reads the configuration a document is pinned to). The bulk review roles below do not have these grants

* **Bulk Review Resolver Role** (API resolver Lambda for `bulkSkipAllReviews`, `getBulkReviewJob`, `listBulkReviewJobs`, `cancelBulkReviewJob`, `deleteBulkReviewJob` and `sendToReview`):
  * The Review Queues Resolver's grants (the skips go through the same review queue service), including the customer-managed key for sealing the job list and job result page tokens
  * `dynamodb:GetItem`, `PutItem`, `UpdateItem`, `BatchGetItem` and `Query` on the Tracking table, and `Query` on its `TypeDateIndex` (selection by configuration profile and date; `PutItem` for the document history entries the skips record)
  * `sqs:SendMessage` on `BulkReviewJobQueue` (requests above `hitl.bulk_skip_sync_limit`), and `sqs:GetQueueAttributes` on the DocumentQueue

* **Bulk Review Worker Role** (SQS-triggered Lambda that advances bulk Skip All Reviews jobs):
  * The Bulk Review Resolver's DynamoDB (including `dynamodb:PutItem` on the Tracking table for the document history), S3, KMS, Inbox and metric grants
  * `sqs:ReceiveMessage`, `DeleteMessage`, `GetQueueAttributes`, `ChangeMessageVisibility` and `SendMessage` on `BulkReviewJobQueue` and its dead-letter queue (continuations, and failing a dead-lettered job)
  * `sqs:SendMessage` and `GetQueueAttributes` on the DocumentQueue (resubmissions, paced by its depth)

* **Document List Resolver Role** (API resolver Lambda for `listDocuments` and `getDocumentCount`):
  * `dynamodb:Query` on the Tracking table's `TypeDateIndex` and `TypeDateIndexV2`
  * `dynamodb:Query`, `dynamodb:GetItem` on the Users table and its indexes (the caller's configuration scope)
  * `kms:Decrypt`, `kms:DescribeKey` on the customer-managed key, and `kms:Encrypt` on it only with the encryption context `purpose = idp-page-token` (sealing `listDocuments` page tokens)

* **Fine-tuning Jobs Resolver Role** (API resolver Lambda for the fine-tuning job operations and `listAvailableModels`):
  * SAM `DynamoDBCrudPolicy` on the Tracking table, and SAM `StepFunctionsExecutionPolicy` on the fine-tuning state machine
  * `bedrock:GetCustomModel`, `ListCustomModels`, `GetCustomModelDeployment`, `ListCustomModelDeployments`, `DeleteCustomModelDeployment`, `DeleteCustomModel` on the account's custom models and deployments
  * `kms:Decrypt`, `kms:GenerateDataKey*`, `kms:DescribeKey` on the customer-managed key, and `kms:Encrypt` on it only with the encryption context `purpose = idp-page-token` (sealing `listFinetuningJobs` page tokens)

* **Upload Resolver Role** (API resolver Lambda for `uploadDocument`, `listSampleDocuments` and `uploadSampleDocument`):
  * SAM `S3WritePolicy` on the Input, Output and Evaluation Baseline buckets (the write targets an upload's presigned POST may name), and `S3ReadPolicy` on the Configuration bucket (the bundled samples). No write on the Configuration or Test Set bucket
  * `s3:ListBucket` on the Output bucket, and no object read there: a new document's key is refused when the Output bucket already holds another document's outputs at that path
  * SAM `DynamoDBReadPolicy` on the Configuration table (the config prefix mappings)
  * `dynamodb:GetItem` on the Tracking table: a document's `HITLStatus`, so a section-result upload for a document in a review queue is refused, and the document that owns an Output- or Evaluation-Baseline-bucket upload
  * `dynamodb:Query`, `dynamodb:GetItem` on the Users table and its indexes (the caller's configuration scope)
  * `kms:Encrypt`, `kms:Decrypt`, `kms:ReEncrypt*`, `kms:GenerateDataKey*`, `kms:DescribeKey` on the customer-managed key
  * `cloudwatch:PutMetricData`, limited to the stack's namespace

* **Reprocess Document Resolver Role** (API resolver Lambda for `reprocessDocument`, which runs a document again from the beginning or from a later step):
  * SAM `DynamoDBCrudPolicy` on the Tracking table: the document's row is recreated for a run from the beginning and updated for a run from a later step, and the document history entries it records (see **Document history writers** below)
  * `dynamodb:GetItem`, `PutItem`, `UpdateItem`, `DeleteItem`, `Query`, `ConditionCheckItem`, `BatchWriteItem` on `HITLTable` and its indexes (only on a stack that has one), to withdraw the document's review, and the Inbox producer set on `NotificationsTable`
  * SAM `DynamoDBReadPolicy` on the Configuration table (the config prefix mappings and each profile's processing mode). No write
  * `s3:GetObject` on `config_revisions/*` in the Configuration bucket, and `s3:ListBucket` limited to that prefix: the configuration at the revision a document is pinned to, which decides the steps a run can start at
  * `sqs:SendMessage` on the DocumentQueue
  * SAM `S3ReadPolicy` on the Input bucket and `S3CrudPolicy` on the Output bucket (deleting the output a run produces again)
  * `s3:PutObject` on `compressed_documents/*` in the Working bucket: the document a run from a later step queues. No read
  * `dynamodb:Query`, `dynamodb:GetItem` on the Users table and its indexes (the caller's configuration scope)
  * `kms:Encrypt`, `kms:Decrypt`, `kms:ReEncrypt*`, `kms:GenerateDataKey*`, `kms:DescribeKey` on the customer-managed key
  * `cloudwatch:PutMetricData`, limited to the stack's namespace

* **Feature Platform Resolver Role** (`FeaturePlatformLambdaRole` in `feature-platform/main-stack-extensions/template.yaml`, shared by the Feature Platform's API resolver functions: the installed and catalog lists, launch URLs, the entitlement check, subscribe and unsubscribe, hook registration and configuration presets). This entry records only the conditional simulator grant; the role's other statements are in the template:
  * Only when `FeaturePlatformSimulatorControlFunctionArn` is set: `lambda:InvokeFunctionUrl` and `lambda:InvokeFunction` on that one function ARN, so `unsubscribeFeature` can call a marketplace simulator's IAM-authorized control endpoint with a SigV4 signature. Both actions are what the [Lambda Developer Guide](https://docs.aws.amazon.com/lambda/latest/dg/urls-auth.html) states an `AWS_IAM` function URL call needs; the Cognito Authentication Role entry below holds the same pair for the chat function URL. `InvokeFunction` also allows a direct invoke of that function. With the parameter empty, the default, the role holds no Lambda invoke permission. Every function sharing the role holds the grant while it is configured, although only `unsubscribeFeature` uses it. See [A simulator with an IAM-authorized control endpoint](./feature-platform.md#a-simulator-with-an-iam-authorized-control-endpoint)

* **Process Changes Resolver Role** (API resolver Lambda for `processChanges`, which queues a run after saved edits, `getProcessChangesPlan`, which reads where that run would start and its steps and writes nothing, `updateDocumentSections`, which saves a new page grouping, and `saveDocumentSectionEdits`, which saves edited field values to a section result):
  * SAM `DynamoDBCrudPolicy` on the Tracking table (the document's row, and the document history entries it records; see **Document history writers** below)
  * `dynamodb:GetItem`, `dynamodb:DeleteItem` on `HITLTable` (the table only, and only on a stack that has one): the document's review item, to check that the caller holds it before a page grouping is saved during a review, and the reviewer's drafts of the sections that grouping removes. It creates and changes no item
  * `dynamodb:GetItem`, `dynamodb:Scan` on the Configuration table, `s3:GetObject` on `config_revisions/*` in the Configuration bucket and `s3:ListBucket` limited to that prefix: the processing mode of the configuration a document is pinned to. No write
  * `sqs:SendMessage` on the DocumentQueue
  * SAM `S3CrudPolicy` on the Output and Working buckets
  * `s3:ListBucket` on the Input bucket (list only, no object access): clearing a document's rule validation files before a run lists the documents stored beneath its key, whose outputs share its output prefix and are left alone
  * SAM `S3CrudPolicy` on the Evaluation Baseline bucket: `saveDocumentSectionEdits` rewrites the baseline copy of the section when the editor saves the baseline too
  * `dynamodb:Query`, `dynamodb:GetItem` on the Users table and its indexes (the caller's test-set and configuration scope)
  * `kms:Encrypt`, `kms:Decrypt`, `kms:ReEncrypt*`, `kms:GenerateDataKey*`, `kms:DescribeKey` on the customer-managed key

* **Delete Document Resolver Role** (API resolver Lambda for deleting documents from the web UI):
  * SAM `S3CrudPolicy` on the Input and Output buckets
  * `s3:ListBucketVersions` on the Input and Output buckets and `s3:DeleteObjectVersion` on their objects: both buckets are versioned, and a delete removes every version and delete marker of the document's keys. `S3CrudPolicy` grants only the unversioned forms. Its `s3:ListBucket` on the Input bucket also covers the listing that finds documents stored beneath a deleted key, as the Reprocess resolver's `S3ReadPolicy` does for a reprocess
  * `kms:Encrypt`, `kms:Decrypt`, `kms:ReEncrypt*`, `kms:GenerateDataKey*`, `kms:DescribeKey` on the customer-managed key

* **Document history writers**. The document history is stored in the Tracking table beside the document's run records. Every Lambda that records it has `DOCUMENT_HISTORY_TABLE` set to the Tracking table and `dynamodb:PutItem` on that table. A DynamoDB policy cannot restrict a sort-key prefix, so the grant is table-wide. Queue events are written in the same transaction as the queue's own history item, so a missing `PutItem` would refuse the review action. Besides the roles above, the writers are:
  * the Review Queue Sweeper role: `dynamodb:GetItem`, `PutItem`, `UpdateItem` on the Tracking table (lease expiry and finalize)
  * the Queue Sender role (SAM `DynamoDBCrudPolicy` on the Tracking table), which records each upload and re-upload, plus `s3:GetObject` on the section result objects (`*/sections/*/result.json`) in the Output bucket, to carry the field edit history of the section results a re-upload removes into the document history
  * the Workflow Tracker, Complete Section Review, Abort Workflow, Process Results and BDA Process Results roles, through the SAM `DynamoDBCrudPolicy` on the Tracking table they already hold
  * `scripts/tests/test_document_history_wiring.py` checks the variable and the grant for every writer

* **Inbox producers**. A Lambda that posts Inbox messages through `idp_common.notifications` needs the grants listed in the [notifications module README](../lib/idp_common_pkg/idp_common/notifications/README.md#producer-iam):
  * `dynamodb:PutItem`, `dynamodb:UpdateItem`, `dynamodb:DeleteItem`, `dynamodb:GetItem`, `dynamodb:Query`, `dynamodb:BatchGetItem`, `dynamodb:BatchWriteItem`, `dynamodb:ConditionCheckItem` on `NotificationsTable` and its `UnreadIndex`
  * read access to the Configuration table (for retention and the per-user cap)
  * `cognito-idp:ListUsersInGroup` on the user pool, when the function's environment has `USER_POOL_ID`: that variable is what lets the Inbox expand a group recipient. A producer without `USER_POOL_ID` cannot post to a group (the post is refused before any Cognito call) and holds no Cognito grant for the Inbox
  * `cloudwatch:PutMetricData`
  * KMS use of the customer-managed key that encrypts the table

* **Cognito grants**. Every function in every template that has `USER_POOL_ID`, imports code that creates a Cognito user pools client, or holds a `cognito-idp` grant is checked by `scripts/tests/test_cognito_grants.py`: its role must grant each Cognito action its handler can reach and no other, on the stack's user pool only.

* **Configuration Resolver Role**, tenant additions: `dynamodb:Scan` on the UsersTable (the table only, not its indexes), so that saving a [tenant](./multi-tenancy.md) can refuse one that would leave a stored user scope crossing a tenant boundary.
* **Test Runner Role**, tenant additions: `dynamodb:Query` and `dynamodb:GetItem` on the UsersTable and its indexes, to check the caller's configuration scope before a test run starts.
* **PII Anonymizer Feature API Role**: `ssm:GetParameter` on the parameters `/<StackName>/tenant-isolation-mode` and `/<StackName>/tenant-grant-source`, which carry the stack's `TenantIsolationMode` and `TenantGrantSource`.
* **Test Set Generator Feature API Role**: `ssm:GetParameter` on the same two parameters, and `dynamodb:GetItem` and `dynamodb:Query` on the UsersTable and its indexes, to resolve a caller's configuration scope before a generation job names or reads a profile.
* **Value Protection Resolver Role** (`revealProtectedValues`, `protectReviewEdits`): read on the Configuration table and bucket (the document's profile), `dynamodb:GetItem` on the Tracking table, `dynamodb:Query` and `GetItem` on the UsersTable and its indexes (the caller's scope), and `lambda:InvokeFunction` on functions tagged `idp:feature-id`, with an explicit deny on functions tagged `idp:api-resolver`, the same pair the pipeline hooks dispatcher holds.
* **PII Tokenizer Role** (PII Anonymization extension, tokenize-and-restore mode):
  * `dynamodb:Query`, `PutItem` and `BatchWriteItem` on the extension's token vault table, and `dynamodb:GetItem` on the Configuration table, to check the document's profile before processing
  * `s3:GetObject` on the Working bucket (the document reference the hook dispatcher passes); `s3:GetObject`, `PutObject` and `DeleteObjectVersion` on the Output bucket's `*/pages/*` keys, and `s3:ListBucketVersions` on that bucket, to rewrite a page's OCR artifacts and image and delete the versions holding the originals; `s3:GetObject` on `*/sections/*` to read the results it restores
  * `s3:GetObject` and `PutObject` on the extension's restricted bucket, under `originals/` and `detokenized/`
  * `comprehend:DetectPiiEntities` on `*`, which is the only resource the action accepts
  * `bedrock:InvokeModel`, used only when a profile selects the LLM detection method
  * `dynamodb:GetItem` on the vault (its retention record) and `dynamodb:PutItem` on the extension's reveal audit table, for the review screen's real-values view
  * KMS use of the main stack's customer-managed key

* **API Dispatcher, Document Versions, Delete Document, Abort Workflow, Copy-to-Baseline, Test Results, Abort Test Runs and Delete Tests resolver roles**, scope additions: `dynamodb:Query` and `dynamodb:GetItem` on the UsersTable and its indexes, to resolve the caller's configuration scope before acting on one document or test run.
* **Delete Tests Resolver Role**, reporting additions: `s3:ListBucket` on the Reporting bucket, and `s3:GetObject` and `s3:DeleteObject` on its objects (with `kms:Decrypt` through S3 on a supplied bucket's own key), to delete a deleted test run's rows from the reporting database, and `lambda:InvokeFunction` on itself (by the stack's name pattern, as Copy-to-Baseline does), because it deletes those rows in an asynchronous invocation of its own. It deletes only the objects the reporting writer named for the run's documents, and reads an object stored under an earlier release's name to confirm whose rows it holds before deleting it.
* **Document Versions and Copy-to-Baseline resolver roles**: `s3:ListBucket` on the Input bucket (list only, no object access), to find the documents stored beneath a document's key, whose outputs share its output prefix and which a version delete or a baseline copy must leave alone.
* **Document Versions Resolver Role**, attribute-lookup additions (`lookupDocumentsByAttribute`, `listIndexedAttributeKeys`; see [Document Attributes](./document-attributes.md#looking-documents-up-by-attribute)): `dynamodb:GetItem` on the Configuration table, conditioned on `dynamodb:LeadingKeys` so it reads only the one item holding the indexed attribute keys; the lookup index itself is reached through the role's existing SAM `DynamoDBCrudPolicy` on the Tracking table, and its page tokens are sealed under the customer-managed key it already holds.
* **Document Versions Resolver Role**, document history additions (`listDocumentHistory`): `dynamodb:GetItem` and `dynamodb:Query` on `HITLTable` (the table only, and only on a stack that has one), read only, for the review history written before the document history existed; the history entries themselves are read through the role's SAM `DynamoDBCrudPolicy` on the Tracking table, and its page tokens are sealed under the customer-managed key it already holds.
* **AgentCore MCP Handler Role**, the `review_results` tool: `dynamodb:GetItem` on the review queue table only, conditioned to document partitions (`dynamodb:LeadingKeys` `DOC#*`) and to the attributes of a result and an item's state (`dynamodb:Attributes`, with `dynamodb:Select` `SPECIFIC_ATTRIBUTES`), so it reads results and nothing else in that table and writes nothing. The grant is held by the handler's role, so the IAM condition, not the tool's code, is what limits it. The handler does not invoke the review queues function, so no answering or queue administration is reachable from it.
* **AgentCore MCP Handler Role**, the `lookup_documents` tool: `dynamodb:Query` on the Tracking table's `AttributeLookupIndex` only, and `dynamodb:BatchGetItem` on the Tracking table, to read the matching document items.

* **User Management Role** (API resolver Lambda for `createUser`, `updateUser`, `deleteUser`, `listUsers`, `setUserTenant` and `selectActiveTenant`, with which a user chooses their active tenant when [`TenantSelection`](./multi-tenancy.md#letting-a-user-choose-among-their-tenants) is `UserSelect`):
  * `dynamodb` CRUD on the UsersTable
  * `dynamodb:GetItem` on the ConfigurationTable, restricted by a `dynamodb:LeadingKeys` condition to the single key `TenantIndex#__index` (reads the [tenant declarations](./multi-tenancy.md) so that a user's configuration scope cannot be set across tenants)
  * `cognito-idp:AdminCreateUser`, `AdminDeleteUser`, `AdminAddUserToGroup`, `AdminListGroupsForUser`, `ListUsers`, `ListUsersInGroup` (the Annotator group's members, for the user list) on the stack's user pool. Group membership changes after a user is created are made by the User Sync Role below, not this one
  * `kms:Encrypt`, `kms:Decrypt`, `kms:GenerateDataKey*`, `kms:DescribeKey` on the stack's customer-managed key

* **User Sync Role** (`UserSyncFunction`, which consumes the UsersTable's DynamoDB stream and mirrors user rows into Cognito):
  * read access to the UsersTable stream, added by the SAM `DynamoDB` event source
  * `cognito-idp:AdminCreateUser`, `AdminDeleteUser`, `AdminAddUserToGroup`, `AdminRemoveUserFromGroup` on the stack's user pool
  * `kms:Decrypt` on the stack's customer-managed key, which encrypts the UsersTable and so its stream

* **External IdP Group Mapping Role** (the Cognito pre-token trigger, deployed only when federation with group mapping is configured):
  * `cognito-idp:AdminGetUser`, `AdminListGroupsForUser`, `AdminAddUserToGroup`, `AdminRemoveUserFromGroup` on the stack's user pool (a separate policy, to avoid a circular dependency on the pool)
  * Only when `TenantGrantSource=IdpClaim`, to write the tenant the claim grants: `dynamodb:GetItem`, `PutItem`, `UpdateItem`, `DeleteItem` on the UsersTable and `dynamodb:Query` on its `EmailIndex`; `dynamodb:GetItem` on the ConfigurationTable restricted by `dynamodb:LeadingKeys` to `TenantIndex#__index`; and `kms:Encrypt`, `kms:Decrypt`, `kms:GenerateDataKey*`, `kms:DescribeKey` on the stack's customer-managed key. Under any other grant source the trigger holds no data-plane grant

* **Cognito Authentication Role** (the Identity Pool's authenticated role, assumed by the browser):
  * `lambda:InvokeFunctionUrl` and `lambda:InvokeFunction` on the chat streaming function only, for the browser's SigV4-signed Function URL call: the pair the [Lambda guide](https://docs.aws.amazon.com/lambda/latest/dg/urls-auth.html) requires, for the reasons in the `ChatStreamInvoke` template comment. The REST API is reached with the Cognito **ID token**, so no `execute-api:Invoke` grant is required.
  * **No S3 and no KMS.** This **authenticated role** grants **nothing** on the Input and Output buckets, and **no** `s3:GetObject`, `s3:GetObjectVersion` or `s3:ListBucket` on any bucket in the deployment ([issue #1033](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1033)). ⚠️ A single `authenticated` role is attached with **no `RoleMappings`**, so every signed-in user holds exactly this role regardless of Cognito group — including a user in no group, which self-signup produces — with no resolver in the path to apply a group check, a per-document check or a per-user scope check. That is why the document read path runs through `getFileContents` / `getFilePresignedUrl` / `getFilePresignedUrls` instead: the browser asks the backend for a presigned URL and the resolver applies the dispatcher's group floor, a bucket allow-list, the per-user key scope on the Configuration and Test Set buckets, and the owning document's `ConfigVersion` against the caller's `allowedConfigVersions` on the Input and Output ones. The KMS grant went with the S3 one — a presigned URL minted by the resolver is decrypted under the resolver's role, which holds its own grant on the key. See [RBAC](./rbac.md) for what the per-document check does and does not close.
  * `ssm:GetParameter` (for settings — the UI reads its runtime settings blob, which includes the stack's bucket names, directly from Parameter Store. ⚠️ The names being readable is not a grant: with no S3 action on this role there is no bucket those names open)

* **Knowledge Base Query Role**:
  * `bedrock:InvokeModel`
  * `bedrock:Retrieve`
  * `bedrock:RetrieveAndGenerate`
  * `bedrock:ApplyGuardrail` (when Guardrails configured)
  * No direct vector-store permissions: `bedrock:Retrieve` reaches the vector store through the Knowledge Base Service Role below
  * `logs:*`

* **Knowledge Base Service Role**:
  * `bedrock:InvokeModel`
  * `aoss:APIAccessAll` (OpenSearch Serverless) **or** `s3vectors:GetIndex`, `s3vectors:QueryVectors`, `s3vectors:PutVectors`, `s3vectors:GetVectors`, `s3vectors:DeleteVectors` on the stack's single vector index (default S3 Vectors store)
  * `s3:ListBucket`, `s3:GetObject` (when using S3 data source)

* **S3 Vectors Manager Role** (custom-resource Lambda, default S3 Vectors store only):
  * `s3vectors:CreateVectorBucket`, `s3vectors:GetVectorBucket`, `s3vectors:DeleteVectorBucket` on `bucket/*` in the deploying account and Region — the bucket segment is a wildcard because the Lambda lowercases and sanitizes the stack-derived bucket name, which CloudFormation cannot reproduce for every stack name
  * `s3vectors:CreateIndex`, `s3vectors:DeleteIndex` on `bucket/*/index/<index name>` (the index name is exact)
  * `s3vectors:ListIndexes`, and `s3vectors:DeleteIndex` on any index, on the stack's own vector bucket only, named exactly — deleting the stack deletes every index in that bucket before the bucket, because S3 Vectors will not delete a bucket that still holds an index. Not granted when `pS3VectorBucketName` names the bucket
  * `bedrock:CreateKnowledgeBase`, `bedrock:DeleteKnowledgeBase`, `bedrock:GetKnowledgeBase`, `bedrock:UpdateKnowledgeBase`, `bedrock:ListKnowledgeBases`
  * `iam:PassRole` on the Knowledge Base Service Role only, with an `iam:PassedToService` condition naming Bedrock (granted in a separate policy, because naming that role in this one would be a circular dependency)

#### Monitoring & Evaluation Roles
* **CloudWatch Dashboard Role**:
  * `cloudwatch:GetDashboard`, `cloudwatch:PutDashboard`
  * `logs:DescribeLogGroups`

* **Workflow Tracking Role**:
  * `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem`
  * `s3:ListBucketVersions` on the Input and Output buckets, and `s3:DeleteObjectVersion` on their objects: when a redacted copy supersedes an original, every version of the original's upload and of its output objects is deleted
  * `cloudwatch:PutMetricData`
  * `logs:*`
  
* **Evaluation Function Role**:
  * `s3:GetObject` (from baseline bucket)
  * `s3:PutObject`, `s3:GetObject` (for output bucket)
  * `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem` — evaluation results are written straight to the tracking table; backend workers do not call the UI API
  * `bedrock:InvokeModel` (for LLM-based evaluations)
  * `cloudwatch:PutMetricData`
  * `logs:*`

* **Reporting / Analytics Roles** (evaluation reporting & analytics UI):
  * `glue:GetDatabase`, `glue:GetTable`, `glue:GetPartitions` (reporting database/tables)
  * `athena:StartQueryExecution`, `athena:GetQueryExecution`, `athena:GetQueryResults`, `athena:StopQueryExecution`
  * `s3:GetObject`, `s3:PutObject`, `s3:ListBucket` (reporting/Athena results buckets)
  * With `ReportingBucketKmsKeyArn` set, `kms:Decrypt` and `kms:GenerateDataKey` on that key for the Test Results resolver (`TestResultsResolverFunction`), only through Amazon S3 in the stack's Region: Athena reads the reporting data and writes the query results with the resolver's credentials
  * `logs:*`

* **Agent Roles** (the functions that run the analytics agent: `AgentChatProcessorFunction`, `ChatStreamProcessorFunction`, `AgentProcessorFunction`, and `AgentCoreMCPHandlerFunction` for the MCP `search` tool):
  * `bedrock-agentcore:*CodeInterpreter*` session actions on the AWS-managed interpreter only (`arn:<partition>:bedrock-agentcore:*:aws:code-interpreter/*`)
  * `lambda:InvokeFunction` on the document lookup function (`LookupFunction`) only. `AgentCoreMCPHandlerFunction` may also invoke the reprocess resolver (`ReprocessDocumentResolverFunction`), which is what its `reprocess` tool asks to process documents again: the resolver checks the caller the tool acts for, clears the outputs the run produces again and queues the documents under its own role. The MCP handler holds no `s3:DeleteObject`
  * `cloudformation:DescribeStacks`, `DescribeStackResources` and `ListStackResources` on its own stack, for `AgentCoreMCPHandlerFunction` only: its batch tools (`get_results`, `status`, `run`, `reprocess`) go through the IDP SDK, which checks the stack's state and reads its outputs and resources before serving
  * On the reporting bucket, the three chat and agent processors hold read (`S3ReadPolicy`) plus `s3:PutObject` under `athena-results/` (where Athena writes query results with the caller's credentials); `ChatStreamProcessorFunction` also reads the output bucket and writes only `<document key>/summary/fulltext.txt` there, for Chat with Document
  * With `ReportingBucketKmsKeyArn` set, all four hold `kms:Decrypt` and `kms:GenerateDataKey` on that key, only through Amazon S3 in the stack's Region: the Analytics agent's Athena queries read the reporting data and the query results, and write the results, with the function's credentials
  * `dynamodb:Query` on the Tracking table's `TypeDateIndex` for all four: the Analytics agent's Athena tool lists the Test Studio runs and their documents (`ItemType` `testrun` and `test-document`) to leave their rows out of a query for a role without Test Studio (`ChatStreamProcessorFunction` already reads the table and its indexes), and `states:ListExecutions` on the `GSIBackfill` state machine, to read that list only once the index backfill has finished
  * `dynamodb:GetItem` and `dynamodb:Query` on `UsersTable` and its `EmailIndex` for `AgentChatProcessorFunction` and `AgentProcessorFunction` (`ChatStreamProcessorFunction` already reads it for Chat with Document): the Error Analyzer's tools resolve the signed-in user's `allowedConfigVersions` from it and apply it to every document, log and trace they read
  * Asserted, with the S3 object access each function declares and the Tracking index and backfill grants above, by `scripts/tests/test_analytics_role_grants.py`
  * `states:ListExecutions` for `AgentChatProcessorFunction`, `ChatStreamProcessorFunction` and `AgentProcessorFunction` on the document processing state machine and its Map Runs (`mapRun:<state machine>/*`): the Error Analyzer follows a failure inside a Distributed Map (the section loop of a large document, or a section's shard Map) to the child execution it happened in. Both resource types are granted because the service authorization reference lists both for `ListExecutions` without saying which a `mapRunArn` request is checked against. The child's history is read under the existing `states:DescribeExecution`/`states:GetExecutionHistory` grant on `execution:<stack name>*`

* **Save Reporting Data Role** (`SaveReportingDataFunctionV2`, writes each document's reporting Parquet):
  * Read and write on the reporting bucket (SAM `S3CrudPolicy`), read on the output bucket (`S3ReadPolicy`)
  * Read-only on the configuration table (`DynamoDBReadPolicy`)
  * `s3:GetObject` on the Configuration bucket's `config_revisions/*` prefix, and `s3:ListBucket` on that bucket conditioned on the same prefix (reads the configuration revision a document is pinned to, so its report's classes match the configuration it ran under)
  * `glue:CreateTable`, `glue:GetTable`, `glue:UpdateTable`, `glue:GetDatabase` (the reporting database's tables)
  * `cloudwatch:PutMetricData` (restricted to the stack's own metric namespace), and use of the stack's KMS key
  * With `ReportingBucketKmsKeyArn` set, `kms:Decrypt` and `kms:GenerateDataKey` on that key, only through Amazon S3 in the stack's Region

* **Data-Mart Rollup Lambda Role** (`DataMartRollupFunction`, scheduled hourly + daily + reconciler + migration state-machine task-mode invocations):
  * `athena:StartQueryExecution`, `athena:GetQueryExecution`, `athena:GetQueryResults`, `athena:StopQueryExecution` (writes rollup tables via `INSERT INTO`)
  * `glue:GetDatabase`, `glue:GetTable`, `glue:GetPartitions`, `glue:CreatePartition`, `glue:BatchCreatePartition` (partition management on rollup tables)
  * `glue:GetDatabases`, `glue:GetTables` — required by the rollup Lambda's direct Glue-catalog scan of `document_sections_*` tables (used to build the `doc_class` CTE that fills in `document_class` for historical metering rows). On a missing grant, `get_tables` raises `AccessDeniedException` and the discovery function re-raises it so the invocation errors and the DLQ alarm fires — a permissions regression here surfaces immediately rather than degrading every historical row to `'unknown'` in the rollup output
  * `ssm:GetParameter`, `ssm:PutParameter` on `/idp/<stack-name>/data-mart-rollup/*` — the state machine's two-phase migration marker (`state=in_progress` after purge, `state=completed` on success). Read by `_check_marker_state`, written by `_write_marker` — both are task-mode invocations of this Lambda
  * `s3:DeleteObject` on the four rollup prefixes (`metering_hourly/*`, `metering_daily/*`, `metering_docs_hourly/*`, `metering_docs_daily/*`) under the reporting bucket — used by the migration state machine's `InitialPurge` task, scoped to date= partitions inside the migration window so older aggregates outside the window are preserved
  * `cloudwatch:GetMetricData`, `cloudwatch:ListMetrics` (`*` — API doesn't support resource-level scoping) for reading `AWS/Lambda/Duration`, `AWS/Lambda/Invocations`, `IDPControlPlane/AthenaBytesScanned`, `IDPControlPlane/BedrockInputTokens`, `IDPControlPlane/BedrockOutputTokens`
  * `tag:GetResources` (`*` — account-scoped API) for tag-based Lambda discovery
  * `cloudformation:ListStackResources` (scoped to this stack + its nested stacks) to walk the stack tree
  * `lambda:GetFunctionConfiguration` (scoped to functions in this account/region) for accurate per-Lambda memory + architecture in the cost estimate
  * `s3:GetObject`, `s3:PutObject`, `s3:ListBucket`, `s3:GetBucketLocation` (reporting bucket only; `GetBucketLocation` is also needed by Athena's `StartQueryExecution` on the OutputLocation bucket). `HeadObject` calls are authorized by `s3:GetObject` — there is no `s3:HeadObject` IAM action
  * `s3:AbortMultipartUpload`, `s3:ListBucketMultipartUploads`, `s3:ListMultipartUploadParts` (reporting bucket only) — part of AWS's reference policy for Athena `INSERT INTO`, which switches to a multipart upload once a result part exceeds its buffer
  * `sqs:SendMessage` on its DLQ (async-failure destination)
  * KMS on the stack CMK

* **Data-Mart Migration State-Machine Role** (`DataMartMigrationStateMachine`, invoked by the CFN custom-resource dispatcher on every `MigrationVersion` change):
  * `lambda:InvokeFunction` on `DataMartRollupFunction` only — the state machine drives every migration step by invoking that Lambda in task modes (`check_marker_state`, `check_lake_state`, `purge_rollup_prefixes`, `write_marker`, `plan_migration_chunks`, `backfill`, `backfill_daily_range`, `check_hours_failed`)
  * CloudWatch Logs delivery — `logs:CreateLogDelivery`, `logs:GetLogDelivery`, `logs:UpdateLogDelivery`, `logs:DeleteLogDelivery`, `logs:ListLogDeliveries`, `logs:PutResourcePolicy`, `logs:DescribeResourcePolicies`, `logs:DescribeLogGroups` (`*` resource — the SFN service creates the delivery, not the state machine itself)
  * X-Ray write permissions — `xray:PutTraceSegments`, `xray:PutTelemetryRecords`, `xray:GetSamplingRules`, `xray:GetSamplingTargets`. Granted **unconditionally** in the template — `EnableXRayTracing` gates whether the function's `Tracing` mode is `Active` or `PassThrough`, not the permissions themselves

* **Data-Mart Migration Dispatcher Role** (`DataMartMigrationDispatcherFunction`, CFN custom-resource entry point):
  * `states:StartExecution` on `DataMartMigrationStateMachine` only — starts the state machine asynchronously and returns SUCCESS to CFN immediately; the migration continues after the CustomResource completes
  * `ssm:DeleteParameter` on `/idp/<stack-name>/data-mart-rollup/*` — deletes the SSM migration marker on `ForceFresh=true` (so the state machine's `CheckMarker` sees `ParameterNotFound` and takes the full-flow branch), and cleans it up on stack Delete so a same-name recreate starts clean. Read access is deliberately NOT granted here — the marker is read from the rollup Lambda's own role, not this one
  * No KMS grant on the dispatcher role. The dispatcher does not encrypt or decrypt any customer data — its only writes are `states:StartExecution` (no customer-data payload beyond `days` / `chunk_hours` / `version` / `anchor`) and `ssm:DeleteParameter`; the SSM parameter's own encryption is handled by SSM's service-owned key, not the stack CMK

* **Metering Hour Migration Lambda Role** (`MeteringHourMigrationFunction`, one-shot CFN custom resource):
  * `s3:ListBucket` (reporting bucket) for listing pre-migration parquet files
  * `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject` (scoped to `metering/*` under the reporting bucket) for the copy-then-delete relocation
  * KMS on the stack CMK
  * See [Reporting SQL Layer](reporting-sql-layer.md) §2.3 for the migration's purpose (backwards-compat upgrade to the `hour`-partitioned metering layout)

* **Customer Managed KMS Key Grant Check Role** (the SAM-generated role of `CustomerManagedKmsKeyGrantCheckFunction`, the `Custom::CustomerManagedKmsKeyCloudFrontGrantCheck` handler that checks a supplied [`CustomerManagedKmsKeyArn`](./customer-managed-kms-key.md) lets the Web UI's CloudFront distribution decrypt). The function and its role exist only when a key is supplied (condition `UseSuppliedKmsKey`):
  * `kms:GetKeyPolicy` on the supplied key only (the key ARN the image bootstrap's `CustomerManagedKmsKeyCheckG2` returns)
  * `cloudformation:DescribeStacks` on the stack's own stack ARN only, which the custom-resource contract reads to tell a create, an update, a rollback and a delete apart
  * A deny of `logs:CreateLogGroup` on the function's own log group, so Lambda cannot recreate the group after a stack delete removes it
  * No data-plane access and no other KMS action

* **Control-Plane Lambda cost-telemetry (in-band, all control-plane Lambdas that hit Athena or Bedrock):**
  * `cloudwatch:PutMetricData` scoped to namespace `IDPControlPlane` (already granted via the existing app-metrics grant)
  * The `idp_common.metrics.emit_control_plane_cost_metric` helper emits `IDPControlPlane/{AthenaBytesScanned,BedrockInputTokens,BedrockOutputTokens}` with dims `[Component, FunctionName, Model?]` for the rollup Lambda to aggregate.

* **Glue Crawler Service Role**:
  * `glue:*` (managed `AWSGlueServiceRole`) for crawling reporting data
  * `s3:GetObject`, `s3:ListBucket`
  * `kms:Decrypt`, `kms:DescribeKey`
  * With `ReportingBucketKmsKeyArn` set, `kms:Decrypt` on that key, only through Amazon S3 in the stack's Region (the crawler only reads the reporting bucket)

* **Image Bootstrap Role** (`ImageBootstrapFunction`, the inline handler of the three `Custom::IdpImageBootstrap` resources: `ImageBootstrapPreflight`, which refuses a stack name over 25 characters on a new stack, an update while another stack imports an export the release changes, and an update that would add more than one tracking-table index; `CustomerManagedKmsKeyCheckG2`, which keeps [`CustomerManagedKmsKeyArn`](./customer-managed-kms-key.md) a creation-time choice and checks a supplied key before anything uses it; and `ImageBootstrap`, which copies the release's container images into the stack's `ImageRepository` or, with `ExternalImageRepositoryUri`, checks that they are in that repository):
  * `cloudformation:DescribeStacks` and `cloudformation:ListStackResources` on the stack's own stack ARN only, to tell a new stack from an upgrade, a rollback and a delete, and for the key check to tell whether the stack holds its own key; `cloudformation:ListImports` on `*`, because the action has no resource-level permissions
  * `s3:GetObject` on `<artifacts bucket>/<prefix>/*/images/*` only, the published image layouts (an earlier version's is read for garbage collection and on a rollback); `kms:Decrypt` on `ArtifactsBucketKmsKeyArn` only when that key is supplied
  * In a separate policy attached after the repository exists: the ECR layer-upload, `PutImage`, `ListImages`, `DescribeImages` and `BatchDeleteImage` actions on `ImageRepository` only, or `ecr:DescribeImages` and `ecr:ListImages` on the external repository; and `lambda:InvokeFunction` on the function itself, so a copy that needs more than one invocation continues in another
  * `kms:DescribeKey` on the supplied `CustomerManagedKmsKeyArn` only, and only when a key is supplied, for the key check; no other permission on either key: ECR encrypts what is pushed to a KMS-encrypted repository itself
  * `dynamodb:DescribeTable` on `<stack>-TrackingTable-*` only: on an update the preflight reads the tracking table's indexes, to refuse an update that would add more than one; and, on the upgrade that creates the key check, the check reads the key the table is encrypted with, to refuse a changed `CustomerManagedKmsKeyArn`
  * `ec2` network-interface actions only when `DeployInVPC` is true; its own log group, and a deny of `logs:CreateLogGroup` on it

* **Upgrade Neutraliser Role** (`UpgradeNeutraliserFunction`, the handler of `UpgradeNeutraliser`, which during an upgrade from a release whose functions were zip files shims the previous release's custom-resource functions so that their Deletes are answered without acting, and removes the shim on a rollback):
  * `cloudformation:DescribeStacks` and `cloudformation:ListStackResources` on the stack and its nested stacks only, to read the status and walk the tree
  * `lambda:ListFunctions` on `*` (the action has no resource-level permissions), and `lambda:ListTags` on the functions whose names start with the stack's name, to find the previous release's functions by the tags CloudFormation put on them
  * `lambda:GetFunctionConfiguration`, `GetFunctionCodeSigningConfig`, `UpdateFunctionConfiguration` and `InvokeFunction` on those functions, only where the `aws:cloudformation:stack-id` tag names this stack or one it nests and the `aws:cloudformation:logical-id` tag is one of the `Targets` (the functions that back a custom resource in a supported release); a deny of `lambda:InvokeFunction` on every function tagged `idp:api-resolver=true`. The MCP credential manager is a resolver that also backs a custom resource, so it is a target; no released copy of it carries the tag, so the neutraliser's probe reaches the previous release's copy while this release's is denied. These grants persist after the upgrade and reach this release's functions of the same logical ids too: the role can change their configuration and invoke them, though not their code, their role or anything outside this stack's tree
  * `lambda:PublishLayerVersion`, `ListLayerVersions` and `DeleteLayerVersion` on the `<StackName>-idp-upgrade-shim` layer only; `lambda:GetLayerVersion` on `*`, because a configuration update that sets a layer list needs it on every layer in the list, AWS-owned ones included; `lambda:GetCodeSigningConfig`
  * `s3:ListBucketVersions` and `s3:DeleteObjectVersion` on the engine artifact bucket an earlier release declared, which the upgrade removes (`LegacyCleanup`)
  * `logs:DeleteLogGroup` on `/aws/codebuild/<StackName>-webui-build` and `/aws/codebuild/<StackName>-PATTERNSTACK-*-docker-build` only, to delete the log groups CodeBuild created for an earlier release's web UI and pattern image builds (`LegacyBuildProjects`). The function deletes only the group named by such a project's physical name in this stack's tree; see [the migration page](./migration-v0618-to-v070.md#codebuild-log-groups-of-earlier-releases)
  * `logs:DescribeLogGroups` on the account's log groups in the stack's Region (`log-group:*`), since the action cannot be scoped to individual log group names, to check that a group it may not delete exists before it names it for deleting by hand: the group of an `UnscopedBuildProjects` project (a generated name), or of a `LegacyBuildProjects` project whose physical name does not start with the stack's. It reads group metadata only, never log events
  * `sns:Publish` on the stack's `AlertsTopic`, and `kms:GenerateDataKey` and `kms:Decrypt` on the stack's key for that encrypted topic, to alert the `AdminEmail` address when a rollback could not remove the shim from every function
  * no other KMS permission: it never writes a function's environment. `ec2` network-interface actions only when `DeployInVPC` is true; its own log group, and a deny of `logs:CreateLogGroup` on it

#### Build & Optional Feature Roles
* **Web UI Deployer Role** (`WebUIDeployerFunction`, the handler of `WebUIDeployment`, which copies the release's prebuilt web UI into `WebUIBucket` and writes `runtime-config.json`):
  * `cloudformation:DescribeStacks` on the stack's own stack ARN only, to tell a rollback from a stack delete
  * `s3:GetObject` on `<artifacts bucket>/<prefix>/*/webui/*` only, the published UI bundles (a rollback reads the previous version's); `kms:Decrypt` on `ArtifactsBucketKmsKeyArn` only when that key is supplied
  * `s3:GetObject`, `s3:GetObjectVersion`, `s3:PutObject` and `s3:DeleteObject` on `WebUIBucket`'s objects and `s3:ListBucket` on the bucket, with an explicit deny of `s3:PutObject` and `s3:DeleteObject` under `features/`, which the feature stacks own. It deletes only files of the generation two deployments back that it wrote itself
  * `kms:GenerateDataKey` and `kms:Decrypt` on the stack's key
  * `cloudfront:CreateInvalidation` and `cloudfront:GetInvalidation` on the stack's distribution, under CloudFront hosting only
  * `ec2` network-interface actions only when `DeployInVPC` is true; its own log group, and a deny of `logs:CreateLogGroup` on it

* **No CodeBuild roles.** A deployed stack has no CodeBuild project and no role for one: every image is built when the release is published and copied into the stack's own ECR repository by its image bootstrap. A stack created before 0.7 had them; an in-place upgrade deletes them, and a Terraform re-apply of the previous module recreates them, so the deployment service role keeps the CodeBuild project lifecycle and nothing else (see `iam-roles/cloudformation-management/README.md`).

* **Malware Scan Role** (optional malware scanning, `MalwareScanning: CREATE_PLAN`) — assumed by `malware-protection-plan.guardduty.<url-suffix>`, never by a Lambda:
  * `s3:GetObject`, `s3:GetObjectVersion` on the input bucket's objects — reading what it scans.
  * `s3:PutObjectTagging`, `GetObjectTagging`, `PutObjectVersionTagging`, `GetObjectVersionTagging` on the same — writing the `GuardDutyMalwareScanStatus` verdict onto the object.
  * `s3:PutObject` on the single key `malware-protection-resource-validation-object`, GuardDuty's write probe — **not** the bucket, so a scanner cannot modify the documents it scans.
  * `s3:ListBucket`, `s3:GetBucketNotification`, `s3:PutBucketNotification` on the bucket itself — ownership check, and asserting that EventBridge notifications are on.
  * `events:PutRule`/`DeleteRule`/`PutTargets`/`RemoveTargets`/`DescribeRule`/`ListTargetsByRule`, scoped to `rule/DO-NOT-DELETE-AmazonGuardDutyMalwareProtectionS3*` and conditioned on `events:ManagedBy` — GuardDuty manages its own object-notification rule.
  * `kms:Decrypt`, `kms:GenerateDataKey` on the stack's customer-managed key, conditioned on `kms:ViaService: s3.<region>.<url-suffix>`. ⚠️ **Required, not optional:** the input bucket is SSE-KMS, so without this every scan returns `ACCESS_DENIED` and — failing closed — every document is refused.
  * No wildcard resource in any statement, asserted by `scripts/tests/test_malware_scanning_template.py`.
  * Accepts `PermissionsBoundaryArn` and attaches it when set.

* **AgentCore Gateway Manager Role** (optional MCP integration, `EnableMCP: true`) — the custom-resource function that creates, updates and deletes the gateway:
  * `bedrock-agentcore:*` — gateway and gateway target lifecycle (list, get, create, update, delete). `Resource: "*"`: the gateway id is assigned by the service.
  * `logs:DeleteDeliverySource`, `logs:DeleteDeliveryDestination` on `Resource: "*"`, and `logs:DeleteLogGroup` on `/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/*` only — on delete, removes the log group and delivery resources that gateways created by earlier versions have. Nothing in the function creates them.
  * `iam:GetRole`, `iam:PassRole` on the gateway execution role only — no IAM write.
  * `kms:Encrypt`, `Decrypt`, `ReEncrypt*`, `GenerateDataKey*`, `DescribeKey` on the stack's customer-managed key.

* **AgentCore Gateway Execution Role** (optional MCP integration, `EnableMCP: true`):
  * `lambda:InvokeFunction` (MCP handler)
  * `bedrock-agentcore:InvokeAgentRuntime`
  * `logs:*`

* **DMN engine role** (the DMN engine stack, created on every stack except a headless one; see [workflows-design.md](./workflows-design.md#infrastructure)):
  * **DMN Engine Function Role**: its own log group and X-Ray write and, with `DeployInVPC` on, AWS's `AWSLambdaVPCAccessExecutionRole` managed policy for the function's network interfaces in the VPC. The engine reads no file and calls no service.

* **Workflow runtime roles** (optional workflows, `EnableWorkflows: true`; see [workflows-design.md](./workflows-design.md#infrastructure)):
  * **Workflow Steps Function Role**: `dynamodb:GetItem`, `PutItem`, `UpdateItem`, `Query`, `ConditionCheckItem` on the cases and policies tables; `dynamodb:GetItem`, `Query` on the definitions table; the stack's customer-managed key; `lambda:InvokeFunction` on the DMN engine's `live` alias; its own log group; X-Ray write.
  * **Workflow State Machine Role**, the execution role of every workflow state machine, trusted by Step Functions in the stack's account only: `lambda:InvokeFunction` on the workflow steps function only; the CloudWatch Logs log-delivery actions, which accept no resource ARN (`Resource: "*"`); X-Ray write.
  * **Workflow API Function Role**, in addition: `states:CreateStateMachine`, `DescribeStateMachine`, `UpdateStateMachine`, `TagResource` and `StartExecution` on `stateMachine:<StackName>-wf-*` only, and `iam:PassRole` on the Workflow State Machine Role only, conditioned on `iam:PassedToService` naming Step Functions. For triggers: `lambda:CreateEventSourceMapping` (`Resource: "*"`; the action accepts no resource ARN) and `DeleteEventSourceMapping`, `UpdateEventSourceMapping` on `event-source-mapping:*`, all conditioned on `lambda:FunctionArn` naming the Workflow Trigger Function; `sqs:GetQueueUrl` and `GetQueueAttributes` on the account's queues tagged `idp:workflow-source` = `true`; and `dynamodb:DeleteItem` on the definitions table's `TRIG#` items.
  * **Workflow Trigger Function Role**: `dynamodb:GetItem`, `BatchGetItem`, `Query` on the definitions table; `dynamodb:GetItem`, `PutItem`, `UpdateItem`, `Query` on the cases table; the stack's customer-managed key; `states:StartExecution` on `stateMachine:<StackName>-wf-*` only; `s3:GetObject` on `InputBucket/workflow-intake/*` only; `sqs:ReceiveMessage`, `DeleteMessage`, `GetQueueAttributes` on the account's queues tagged `idp:workflow-source` = `true`, and `kms:Decrypt` through SQS only; its own log group; X-Ray write. See [workflows-design.md](./workflows-design.md#triggers).

* **Extension Terraform roles** (Feature Platform on a Terraform deployment only; see [Extensions on a Terraform host](./feature-platform.md#extensions-on-a-terraform-host)):
  * **Extension Terraform Function Role** (`ExtensionTerraformFunction`, the Admin-only `getExtensionTerraformConfiguration`, `startExtensionTerraformRun` and `getExtensionTerraformRun`): `s3:GetObject` on the catalog object and on `<artifacts bucket>/<prefix>/extensions/*`; `dynamodb:GetItem` on `InstalledFeatures`; the stack's key. With the runner on, also: the runs table; `s3:GetObject` and a prefix-conditioned `s3:ListBucket` on the runner's state bucket; `ecs:RunTask` on the runner's task definition family, conditioned on its cluster; `ecs:DescribeTasks` on that cluster's tasks; `iam:PassRole` on the runner's two roles, conditioned on `ecs-tasks`; `logs:GetLogEvents` on the runner's log group; `ec2:DescribeVpcs`, `DescribeSubnets`, `DescribeVpcBlockPublicAccessOptions` and `DescribeVpcBlockPublicAccessExclusions` (`Resource: "*"`; no resource-level support), to find the default VPC of a host not in a VPC and whether VPC Block Public Access lets a task with a public IP there reach AWS.
  * **Extension Terraform Runner Execution Role** (`EnableExtensionTerraformRunner=true`): pulls the runner image from the host's image repository (`ecr:GetAuthorizationToken` on `*`, which supports no resource ARN) and writes the runner's log group. Trusted by `ecs-tasks` in the account only.
  * **Extension Terraform Runner Task Role** (`EnableExtensionTerraformRunner=true`): applies an extension's Terraform module. Its IAM statements are inline; its statements for an extension's other resources are in two managed policies, `ExtensionTerraformRunnerFunctionsPolicy` and `ExtensionTerraformRunnerDataPolicy`, because IAM allows 10,240 characters of inline policy per role. Nothing CloudFormation made can be written, tagged or passed (a Deny on the `aws:cloudformation:stack-id` tag). Its writes are scoped to resources named `<StackName>-feature-*`, and, for IAM roles and policies, `iam:PassRole`, Lambda functions, state machines and ECR repositories, to resources tagged `idp:extension-runner=<StackName>`, which every resource a run creates carries; S3 buckets (`*-feature-*`, `*-cfnbridge-*`) and HTTP APIs (`/apis/*`) are scoped by pattern only. Creating a role or writing its policies requires the extension role boundary: the stack's `PermissionsBoundaryArn`, or `ExtensionRoleBoundaryPolicy`, a managed policy this stack creates that allows the services extension functions call and no IAM permission write. Denies `iam:DeleteRolePermissionsBoundary` and `sts:AssumeRole*`. Reads its state bucket, runs table, the catalog, the published modules and `/idp/<StackName>/*` parameters, and uses the stack's key. Trusted by `ecs-tasks` in the account only; only the function above starts it.

* **Seller Entitlement Service — Activation Role** (`feature-platform/seller-entitlement-service/`, deployed **standalone into an AWS Marketplace seller account**, *not* part of the main stack):
  * `aws-marketplace:SearchAgreements`, `DescribeAgreement`, `GetAgreementTerms`, `GetEntitlements`, `ResolveCustomer` — seller-side entitlement reads. `Resource: "*"`: these actions do **not** support resource-level permissions. Read-only by design (no `BatchMeterUsage`/catalog writes), asserted by a static test.
  * `kms:Sign` on the stack's own asymmetric `TokenSigningKey` only — **not** `GetPublicKey`, `PutKeyPolicy`, or `ScheduleKeyDeletion`, so a compromised function cannot re-point trust.
  * `dynamodb:UpdateItem` on the stack's `ActivationsTable` only — write-only, so the function cannot read or delete the seller's customer roster.
  * `logs:CreateLogStream`, `logs:PutLogEvents` (via `AWSLambdaBasicExecutionRole`).
  * Accepts `PermissionsBoundaryArn` and attaches it when set.
  * Deploying operator additionally needs `marketplace-catalog:ListEntities` for the ownership preflight, plus the usual CloudFormation/IAM/KMS/DynamoDB create permissions.

> **Container-image Lambdas:** Every Lambda function except `ImageBootstrapFunction` is an arm64 **container image** in the stack's Amazon ECR repository (`ImageRepository`, or the repository named by `ExternalImageRepositoryUri`). The repository policy of `ImageRepository` lets the Lambda service pull (`ecr:BatchGetImage`, `ecr:GetDownloadUrlForLayer`) for this account's functions, and the pattern stack's function roles also carry a shared managed policy (`LambdaECRAccessPolicy`) granting `ecr:GetDownloadUrlForLayer`, `ecr:BatchGetImage` and `ecr:BatchCheckLayerAvailability` on that repository only.

## Service Quotas Considerations

For high-volume document processing, consider requesting quota increases for:

| Service | Quota to Increase | Typical Default |
|---------|-------------------|----------------|
| Amazon Bedrock | On-demand InvokeModel tokens per minute | Varies by model |
| Amazon Bedrock | On-demand InvokeModel requests per minute | Varies by model |
| Amazon Bedrock | ApplyGuardrail requests per minute | Varies by region |
| Amazon Textract | DetectDocumentText / AnalyzeDocument transactions per second | 10-25 TPS |
| AWS Lambda | Concurrent executions | 1,000 executions |
| AWS Step Functions | State transitions per second | 2,000 transitions |
| Amazon SQS | API requests per queue | Very high by default |
| Amazon CloudWatch | PutMetricData API requests per second | 150 requests/second |
| Amazon Athena | Active DML/DDL queries | 20-25 queries |
| Amazon Cognito | Emails sent per day with the default email configuration (`CognitoEmailSesIdentityArn` empty) | Low; not adjustable. Set `CognitoEmailSesIdentityArn` to send with SES's quota instead |
| Bedrock Data Automation | Concurrent jobs (Blueprint mode) | Varies by region |

## Security Recommendations

When deploying this solution, consider the following security best practices:

1. **Encryption**:
   * Enable SSE-KMS encryption for all S3 buckets
   * Use customer-managed CMKs for sensitive data; to use a centrally managed key of your own rather than the one the stack creates, see [Customer Managed KMS Key](./customer-managed-kms-key.md)
   * Enable encryption for DynamoDB tables

2. **Network Security**:
   * Use CloudFront security features (geo-restrictions, HTTPS, etc.) or a private API Gateway endpoint for [VPC-based hosting](./apigateway-hosting.md)
   * Configure AWS WAF to protect web interfaces

3. **Authentication**:
   * Enforce MFA for admin users in Cognito
   * Set strong password policies
   * Limit admin access to necessary personnel

4. **IAM Best Practices**:
   * Use least privilege principles for all roles
   * Regularly audit and rotate credentials
   * Enable CloudTrail logging for all API actions

5. **Content Safety & Control**:
   * Configure Bedrock Guardrails with appropriate topic filters
   * Set up content blocking for sensitive information
   * Implement trace logging for guardrail activations
   * Use different guardrail configurations for different environments (dev/test/prod)

6. **Data Protection**:
   * Implement lifecycle policies for S3 objects
   * Configure appropriate retention policies for logs and data
   * Consider data residency requirements when selecting regions
