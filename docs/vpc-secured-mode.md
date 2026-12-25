---
title: "VPC Secured Mode Guide"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# VPC Secured Mode Guide

This guide covers whats required for supporting the GenAI IDP solution in a VPC-secured environment for enhanced network isolation and security.

## Overview

VPC-secured mode enables the GenAI IDP solution to run within your private network infrastructure, providing:

- Network isolation for every Lambda function of the stack and its nested stacks, including the ones that run only while the stack is created, updated or deleted (see [Every function runs in the VPC](./deployment-private-network.md#every-function-runs-in-the-vpc))
- Private communication between AWS services through VPC endpoints
- Enhanced security through security group controls

## Prerequisites

### VPC Infrastructure

You need an existing VPC with:
- Private subnets (minimum 2 for high availability)
- Public subnets with route to Internet Gateway (minimum 2 for high availability)
- NAT Gateway in each public subnet, with a 0.0.0.0/0 route in each private subnet route table pointing to the respective AZ's NAT Gateway.
- VPC endpoints for required AWS services (see below)
- Security groups for lambda and VPC endpoints (see below)

> **Why a NAT Gateway?** The deployed stack builds nothing: every Lambda function's container image and the web UI are built by `idp-cli publish` on the publishing machine, and the stack contains no CodeBuild project. The NAT Gateway gives the functions in the private subnets a route to any AWS service for which your VPC has no endpoint, such as the `bedrock-data-automation` calls described below, and to the services and hosts that have no usable endpoint at all (listed in the [endpoint inventory](#endpoint-inventory)). With an endpoint for every service the functions call, and those features turned off, the private subnets need no route to the internet.
>
> **NAT only on separate subnets.** If the Lambda subnets must have no `0.0.0.0/0` route, put the NAT route on separate subnets and pass them as the optional `EgressSubnetIds` parameter. Only the functions that must reach a public endpoint (Cognito user pool calls such as review notifications, and the Hugging Face test-set downloads) then attach to those subnets; every other function stays on `PrivateSubnetIds`. The optional `EgressSecurityGroupId` gives them their own security group. The list is generated from the endpoint inventory below; see [Egress subnets](./deployment-private-network.md#egress-subnets-for-the-functions-that-need-a-public-endpoint).

#### Environments Without Internet Access

A stack in a VPC with no outbound internet access downloads no package, base image or build tool: it needs only the VPC endpoints below. Its functions' images are copied at deployment from the artifacts bucket into the stack's own ECR repository by the image bootstrap (`ImageBootstrapFunction`, which runs in `PrivateSubnetIds`), using S3, `ecr.api`, `cloudformation`, `lambda` and, with `CustomerManagedKmsKeyArn` set, `kms`; the Lambda service then pulls each function's image from that repository itself. The prebuilt web UI is copied into the Web UI bucket by `WebUIDeployerFunction`, which also runs in `PrivateSubnetIds` and uses S3; under CloudFront hosting it also asks CloudFront to invalidate the UI, and CloudFront has no VPC endpoint, so without a NAT route that call fails once its retries time out, which the deployer logs as a warning without failing the deployment.

The package registries, base images and BuildKit image are needed only on the machine that runs `idp-cli publish`. To publish from an environment without internet access, point the publish at your internal mirrors with its mirror flags; see [Dependency Mirroring](./dependency-mirroring.md).

### Required VPC Endpoints

> **Note:** VPC-secured deployment is not tied to a processing mode. `DeployInVPC`,
> `VpcId`, `PrivateSubnetIds`, `LambdaSubnetIds` and `LambdaSecurityGroupId` are
> top-level stack parameters, and no condition derives from the `use_aws_blueprints`
> configuration flag — so both pipeline mode and Blueprint mode can run in the VPC.
> ⚠️ The endpoints the [automated script](#automated-endpoint-creation) creates by
> default cover **pipeline mode** (Textract plus the Bedrock runtime). Blueprint mode
> on Bedrock Data Automation (`blueprint_service: bedrock-data-automation`) calls
> `bedrock-data-automation-runtime`, which is off by default: pass
> `--with bedrock-data-automation-runtime` to the script before processing documents
> that way in an environment without outbound internet access. Blueprint mode on
> Textract Insights, and the `textract-insights` OCR backend, use the `textract`
> endpoint, which is created by default.
>
> ⚠️ **The stack creates two OCR projects at deploy time**, one on Bedrock Data
> Automation for the `bda` OCR backend and one on Textract Insights for the
> `textract-insights` backend. Creating the Bedrock Data Automation one calls
> `bedrock-data-automation`, which is off by default, so in a VPC with neither that
> endpoint nor a NAT route the deployment fails on it. Set **`EnableBDAOCRProject`**
> to `false` to deploy without it, or create the endpoint with
> `--with bedrock-data-automation`.
> **`EnableTextractInsightsOCRProject`** does the same for the Textract Insights
> project. Either switch leaves only its OCR backend unavailable; Pipeline mode with
> Textract OCR and Blueprint mode are unaffected. A project that cannot be reached
> fails the deployment within a few minutes, with a message naming its switch.

> **Note:** Gateway endpoints must be associated with the route tables of the private subnets that Lambda functions are deployed into. The [automated script](#automated-endpoint-creation) handles this automatically, but if creating endpoints manually, ensure you select the correct route tables during creation.

#### Endpoint inventory

<!-- vpc-endpoint-inventory:begin (generated by scripts/vpc_endpoint_inventory.py --write-docs; do not edit) -->

Every AWS service the function code of the main stack, its nested stacks and the feature platform's main-stack extensions calls through boto3 is listed in [`scripts/vpc_endpoint_inventory.yaml`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/scripts/vpc_endpoint_inventory.yaml), together with the other hosts it is known to call, and these tables are generated from it. A test reads the literal service names in boto3 client calls and same-file client wrappers and fails on one the inventory does not list; calls it cannot read (other SDKs, plain HTTPS, cross-file wrappers) are listed by hand, and other feature-platform extensions are not covered. The endpoint service name is `com.amazonaws.<region>.<endpoint>`. Both endpoint tools offer the same endpoints: `scripts/vpc-endpoints.yaml` through a `Create<Service>Endpoint` parameter (its two helpers, `deploy-vpc-endpoints.py` and `check-vpc-endpoints.sh`, turn an optional one on with `--optional-endpoints <endpoint>[,<endpoint>...]`), and `scripts/create_vpc_endpoints.sh` through `--with <endpoint>[,<endpoint>...]`. An endpoint that is off by default is needed only when the feature in its row runs inside the VPC without an egress route.

| Endpoint | Type | Used for | Called from | `vpc-endpoints.yaml` | `create_vpc_endpoints.sh` |
|---|---|---|---|---|---|
| `s3` | Gateway | Document, configuration and result storage; CloudFormation custom-resource responses | `src/lambda/queue_sender`, `lib/idp_common_pkg/idp_common/s3`. Most functions. | when `RouteTableIds` is set | created by default |
| `dynamodb` | Gateway | Tracking, configuration, concurrency and review tables | `src/lambda/queue_processor`, `lib/idp_common_pkg/idp_common/dynamodb`. Most functions. | when `RouteTableIds` is set | created by default |
| `execute-api` | Interface | The private REST API (and the Web UI when WebUIHosting=APIGateway), reached by browsers in the VPC | Browsers and other clients inside the VPC; no function calls it through boto3. | `CreateExecuteApiEndpoint` (on by default) | `--with execute-api` |
| `sqs` | Interface | Document queue, review queues and test-run queues | `src/lambda/queue_sender`, `src/lambda/queue_processor`, `lib/idp_common_pkg/idp_common/review_queues` | `CreateSqsEndpoint` (on by default) | created by default |
| `states` | Interface | Starting, inspecting and stopping Step Functions workflows | `src/lambda/queue_processor`, `nested/api-resolvers/src/lambda/abort_workflow_resolver`, `lib/idp_common_pkg/idp_common/monitoring` | `CreateStatesEndpoint` (on by default) | created by default |
| `kms` | Interface | Customer managed key checks (the image bootstrap's key check, the CloudFront decrypt-grant check) and signed pagination tokens | `lib/idp_sdk/idp_sdk/_core/image_bootstrap_handler.py`, `src/lambda/customer_managed_kms_key_grant_check`, `lib/idp_common_pkg/idp_common/page_tokens.py`. Every call to a KMS-encrypted S3 object, table or queue also needs it. | `CreateKmsEndpoint` (on by default) | created by default |
| `logs` | Interface | CloudWatch Logs API calls (error analysis log search, AgentCore gateway log groups) | `src/lambda/agentcore_gateway_manager`, `lib/idp_common_pkg/idp_common/monitoring` | `CreateLogsEndpoint` (on by default) | created by default |
| `bedrock-runtime` | Interface | Model invocation for classification, extraction, assessment, summarization, evaluation, rule validation and chat | `lib/idp_common_pkg/idp_common/bedrock`, `src/lambda/chat_stream_processor`, `src/lambda/chat_with_document_processor` | `CreateBedrockRuntimeEndpoint` (on by default) | created by default |
| `ssm` | Interface | Parameter Store settings lookups | `src/lambda/update_settings`, `lib/idp_common_pkg/idp_common/utils` | `CreateSsmEndpoint` (on by default) | created by default |
| `ssmmessages` | Interface | SSM Session Manager port forwarding to a test bastion | A Session Manager bastion only; no function calls it. | `CreateSsmMessagesEndpoint` (on by default) | `--with ssmmessages` |
| `ec2messages` | Interface | SSM agent traffic for a test bastion | A Session Manager bastion only; no function calls it. | `CreateEc2MessagesEndpoint` (on by default) | `--with ec2messages` |
| `secretsmanager` | Interface | MCP credentials, external MCP agent secrets, OpenSearch index credentials | `src/lambda/mcp_credential_manager`, `src/lambda/mcp_identity_interceptor`, `src/lambda/agentcore_mcp_handler`, `lib/idp_common_pkg/idp_common/agents` | `CreateSecretsManagerEndpoint` (on by default) | `--with secretsmanager` |
| `lambda` | Interface | Function-to-function invocation (dispatcher, agents, decision models, hooks) | `nested/api-resolvers/src/lambda/http_api_dispatcher`, `lib/idp_common_pkg/idp_common/bedrock` | `CreateLambdaEndpoint` (on by default) | created by default |
| `events` | Interface | EventBridge; the workflow tracker's document status events | `src/lambda/workflow_tracker` | `CreateEventsEndpoint` (on by default) | created by default |
| `athena` | Interface | Reporting queries, the analytics agent and data-mart rollup | `src/lambda/data_mart_rollup`, `lib/idp_common_pkg/idp_common/agents` | `CreateAthenaEndpoint` (on by default) | `--with athena` |
| `textract` | Interface | Textract OCR, Textract Insights blueprints and its deploy-time OCR project | `lib/idp_common_pkg/idp_common/ocr`, `lib/idp_common_pkg/idp_common/blueprints`, `src/lambda/textract_insights_ocr_project` | `CreateTextractEndpoint` (on by default) | created by default |
| `sts` | Interface | Role assumption (cross-account Bedrock, Blueprint mode) and caller identity | `lib/idp_common_pkg/idp_common/bedrock`, `lib/idp_common_pkg/idp_common/blueprints`, `nested/bedrockkb/src/s3_vectors_manager` | `CreateStsEndpoint` (on by default) | created by default |
| `monitoring` | Interface | CloudWatch metrics and the deploy-time dashboard merge | `src/lambda/workflow_tracker`, `src/lambda/dashboard_merger`, `lib/idp_common_pkg/idp_common/metrics` | `CreateMonitoringEndpoint` (on by default) | created by default |
| `ecr.api` | Interface | The image bootstrap writing the release's images into the stack's ECR repository through ECR's layer-upload API, on every create and update | `lib/idp_sdk/idp_sdk/_core/image_bootstrap_handler.py`, `lib/idp_sdk/idp_sdk/_core/oci_ecr.py` | `CreateEcrApiEndpoint` (on by default) | created by default |
| `cloudformation` | Interface | The image bootstrap's preflight (stack status, importers of changing exports) and key check, custom-resource stack-status reads, stack lookups, data-mart rollup, feature registration | `lib/idp_sdk/idp_sdk/_core/image_bootstrap_handler.py`, `src/lambda/customer_managed_kms_key_grant_check`, `src/lambda/data_mart_rollup`, `lib/idp_common_pkg/idp_common/monitoring`, `feature-platform/main-stack-extensions/lambdas/register_feature`, `feature-platform/main-stack-extensions/lambdas/get_feature_launch_url` | `CreateCloudFormationEndpoint` (on by default) | created by default |
| `glue` | Interface | Reporting catalog partitions, data-mart rollup and the analytics agent's table names | `lib/idp_common_pkg/idp_common/agents/analytics`, `lib/idp_common_pkg/idp_common/reporting`, `src/lambda/data_mart_rollup` | `CreateGlueEndpoint` (off by default) | created by default |
| `sns` | Interface | Alert notifications (workflow failures, queue alarms, circuit breaker) | `src/lambda/workflow_tracker`, `src/lambda/queue_sender`, `src/lambda/circuit_breaker_manager` | `CreateSnsEndpoint` (off by default) | `--with sns` |
| `servicequotas` | Interface | The capacity view and its alerts | `src/lambda/calculate_capacity` | `CreateServiceQuotasEndpoint` (off by default) | `--with servicequotas` |
| `tagging` | Interface | Resource discovery by tag in the data-mart rollup | `src/lambda/data_mart_rollup` | `CreateTaggingEndpoint` (off by default) | `--with tagging` |
| `bedrock-data-automation` | Interface | The deploy-time Bedrock Data Automation OCR project and Blueprint mode project management. Without it (and without egress) set EnableBDAOCRProject=false, or the deployment fails creating the OCR project. | `src/lambda/bda_ocr_project`, `lib/idp_common_pkg/idp_common/blueprints`, `lib/idp_common_pkg/idp_common/ocr` | `CreateBedrockDataAutomationEndpoint` (off by default) | `--with bedrock-data-automation` |
| `bedrock-data-automation-runtime` | Interface | Blueprint mode on Bedrock Data Automation and the bda OCR backend | `lib/idp_common_pkg/idp_common/blueprints`, `lib/idp_common_pkg/idp_common/ocr`, `patterns/unified/src/bda_processresults_function` | `CreateBedrockDataAutomationRuntimeEndpoint` (off by default) | `--with bedrock-data-automation-runtime` |
| `bedrock` | Interface | Bedrock control plane (inference profile lookups, model fine-tuning) | `lib/idp_common_pkg/idp_common/bedrock`, `lib/idp_common_pkg/idp_common/model_finetuning`, `src/lambda/finetuning_job_creator`, `nested/api-resolvers/src/lambda/finetuning_jobs_resolver` | `CreateBedrockEndpoint` (off by default) | `--with bedrock` |
| `bedrock-agent` | Interface | Document knowledge base ingestion (optional knowledge base stack) | `nested/bedrockkb/src/start_ingestion_job_custom_resource`, `nested/bedrockkb/src/s3_vectors_manager` | `CreateBedrockAgentEndpoint` (off by default) | `--with bedrock-agent` |
| `bedrock-agent-runtime` | Interface | Document knowledge base queries | `nested/api-resolvers/src/lambda/query_knowledgebase_resolver` | `CreateBedrockAgentRuntimeEndpoint` (off by default) | `--with bedrock-agent-runtime` |
| `bedrock-agentcore-control` | Interface | AgentCore gateway and MCP credential provider management | `src/lambda/agentcore_gateway_manager`, `src/lambda/mcp_credential_manager`, `src/lambda/mcp_interceptor_attach` | `CreateBedrockAgentCoreControlEndpoint` (off by default) | `--with bedrock-agentcore-control` |
| `bedrock-agentcore` | Interface | AgentCore Code Interpreter sessions for the analytics agent | `lib/idp_common_pkg/idp_common/agents/analytics/tools/code_interpreter_tools.py`. Called through the bedrock_agentcore SDK, so the boto3 scan cannot see it. | `CreateBedrockAgentCoreEndpoint` (off by default) | `--with bedrock-agentcore` |
| `rds-data` | Interface | Aurora vector store index setup (optional knowledge base stack) | `nested/bedrockkb/src/opensearch_index_custom_resource` | `CreateRdsDataEndpoint` (off by default) | `--with rds-data` |
| `sagemaker.runtime` | Interface | Classification through a SageMaker endpoint you configure | `lib/idp_common_pkg/idp_common/classification` | `CreateSageMakerRuntimeEndpoint` (off by default) | `--with sagemaker.runtime` |
| `wafv2` | Interface | Updating the WAF IP set with the published Lambda service IP ranges (deploy time) | `src/lambda/ipset_updater`. No template deploys this function, so no deployed function calls wafv2 today. | `CreateWafv2Endpoint` (off by default) | `--with wafv2` |
| `xray` | Interface | Trace lookups by the error analyzer agent and monitoring | `lib/idp_common_pkg/idp_common/agents`, `lib/idp_common_pkg/idp_common/monitoring` | `CreateXrayEndpoint` (off by default) | `--with xray` |
| `s3vectors` | Interface | S3 Vectors index management (the knowledge base stack's default vector store, deploy time), and section search's vectors (SectionVectorSearch: written by classification, queried by the Analytics agent, deleted with documents and by the daily sweep; run time). The endpoint service was confirmed in us-west-2 only; check that `com.amazonaws.<region>.s3vectors` exists in your Region before creating it. | `nested/bedrockkb/src/s3_vectors_manager`, `lib/idp_common_pkg/idp_common/section_vectors`, `src/lambda/section_vector_sweep` | `CreateS3VectorsEndpoint` (off by default) | `--with s3vectors` |

Services with an endpoint that neither tool creates:

| Endpoint | Used for | Called from | Why neither tool creates it |
|---|---|---|---|
| `aoss` | OpenSearch Serverless index setup (optional knowledge base stack) | `nested/bedrockkb/src/opensearch_index_custom_resource` | OpenSearch Serverless VPC endpoints are created through the OpenSearch Serverless CreateVpcEndpoint API, not as an EC2 VPC endpoint, so neither tool can create one. |
| `ecs` | Starting and reading the extension Terraform runner's task (Terraform host, EnableExtensionTerraformRunner=true) | `feature-platform/main-stack-extensions/lambdas/extension_terraform` | Only ExtensionTerraformFunction calls it, and the egress subnets carry that function (see the iam entry), because the task it starts needs a route to IAM anyway. |
| `ec2` | Finding the default VPC's subnets, and reading VPC Block Public Access, for the extension Terraform runner on a host not in a VPC | `feature-platform/main-stack-extensions/lambdas/extension_terraform` | Called only when the host is not in a VPC (with DeployInVPC=true the runner uses the host's subnets and makes no EC2 call), so no VPC endpoint is involved. |
| `codebuild` | Retired. No deployed stack contains a CodeBuild project; images and the Web UI are built by the publish | No deployed function calls it. The only call left is in the retired handler of earlier releases' image and Web UI builds, which no template deploys. | No function this release deploys calls CodeBuild. |
| `ecr.dkr` | Retired. The image bootstrap uses ECR's API (ecr.api), not the registry, and Lambda pulls each function's image outside the VPC | — | Nothing in the VPC pulls or pushes images through the registry endpoint except the extension Terraform runner's task, which runs on the egress subnets (see the iam entry). |

Services and hosts an in-VPC function cannot reach through an endpoint. A function that calls one of these needs a NAT or proxy route, or the feature in its row has to be turned off:

| Service or host | Used for | Called from | Why there is no usable endpoint |
|---|---|---|---|
| `cognito-idp` | User pool calls (review notification recipients, user management and sync, IdP group mapping, MCP credentials, external MCP agent tokens) | `src/lambda/user_management`, `src/lambda/user_sync`, `src/lambda/external_idp_group_mapping`, `src/lambda/mcp_credential_manager`, `src/lambda/mcp_identity_interceptor`, `lib/idp_common_pkg/idp_common/notifications/recipients.py`, `lib/idp_common_pkg/idp_common/review_queues/annotators.py`, `lib/idp_common_pkg/idp_common/agents/common/oauth_auth.py`, `src/lambda/workflow_tracker`, `nested/api-resolvers/src/lambda/bulk_review_worker`, `nested/api-resolvers/src/lambda/review_queues_resolver`, `nested/api-resolvers/src/lambda/test_set_resolver`, `nested/api-resolvers/src/lambda/bulk_review_resolver`, `src/lambda/agent_processor`, `src/lambda/agent_chat_processor`, `src/lambda/chat_stream_processor`, `src/lambda/webui_client_oauth_urls`, `src/lambda/get_domain`. The function directories from workflow_tracker on reach Cognito through the review_queues, notifications and agents modules (the agent processors only when an external MCP agent is configured; bulk_review_resolver is inferred from its Cognito grant). They were found by searching imports and IAM grants, which the scan does not enforce. src/lambda/review_queue_sweeper imports the same modules but is not listed, because it has neither USER_POOL_ID nor a Cognito grant, so a notice it addresses to a group is refused before any Cognito call. src/lambda/webui_client_oauth_urls (WebUIClientOAuthUrlsFunction) runs at deploy time when the Web UI is hosted on API Gateway, and src/lambda/get_domain on every stack create and update, to adopt the user pool's existing domain prefix. | The stack's user pool has a domain with managed login, and AWS refuses PrivateLink access to cognito-idp for such a pool ("PrivateLink access is disabled for the user pool that has ManagedLogin configured"). |
| `iam` | Creating, changing and deleting an extension's IAM roles when the extension Terraform runner applies its module (Terraform host, EnableExtensionTerraformRunner=true) | `feature-platform/main-stack-extensions/lambdas/extension_terraform`. The calls are Terraform's, from the runner's ECS task (feature-platform/main-stack-extensions/terraform_runner), which ExtensionTerraformFunction starts on the same subnets as itself; the function itself only starts the task. The task also pulls its image from ECR and calls the services of the extension's resources. | IAM is a global service whose API endpoint is not reachable through a VPC endpoint in most Regions, and an extension module creates IAM roles. |
| `cloudfront` | Invalidating the Web UI's no-cache paths after each Web UI deployment (WebUIHosting=CloudFront) | `src/lambda/webui_deployer`. Best effort. Without a route the call fails once its retries time out, the deployer logs a warning and the deployment succeeds, and the distribution keeps serving the previous runtime-config.json and index.html until its cache expires. | CloudFront is a global service with no VPC endpoint. |
| `marketplace-entitlement` | Feature entitlement checks and unsubscribe (feature platform) | `feature-platform/main-stack-extensions/lambdas/check_feature_entitlement`, `feature-platform/main-stack-extensions/lambdas/unsubscribe_feature` | AWS Marketplace Entitlement Service is not listed among the services that integrate with AWS PrivateLink. |
| `marketplace-agreement` | Buyer-side agreement lookup for feature entitlement (feature platform) | `feature-platform/main-stack-extensions/lambdas/check_feature_entitlement` | The Agreement API is called in us-east-1 whatever the stack's Region, so an endpoint in the stack's own VPC does not serve it unless that VPC is in us-east-1 (`com.amazonaws.us-east-1.agreement-marketplace`). |
| `huggingface.co` | Downloading the sample test-set datasets at deploy time | `src/lambda/docsplit_testset_deployer`, `src/lambda/extractbenchpro_dataset_deployer`, `src/lambda/fcc_dataset_deployer`, `src/lambda/ocr_benchmark_deployer`, `src/lambda/w2_dataset_deployer` | A public internet host, not an AWS service. Disable the test-set parameters, or give these functions egress. |
| `mlflow-tracking-server` | Logging evaluation runs to an MLflow tracking server (MlflowTrackingURI) | `patterns/unified/src/mlflow_logger_function` | Calls go through the mlflow client to the tracking server you configure. Whether a SageMaker managed MLflow server can be reached through an interface endpoint has not been verified for this inventory, so treat it as needing egress. |
| `opensearch-serverless-collection` | Creating the vector index in the knowledge base's OpenSearch Serverless collection (KnowledgeBaseVectorStore=OPENSEARCH_SERVERLESS, deploy time) | `nested/bedrockkb/src/opensearch_index_custom_resource`. Signed HTTPS to the collection endpoint `<collection-id>.<region>.aoss.amazonaws.com` through the opensearch-py client, so the boto3 scan cannot see it. | The knowledge base stack's network policy opens the collection to public access only, so a request through an OpenSearch Serverless VPC endpoint is refused. |
| `bedrock-mantle` | OpenAI models on Bedrock, called through the OpenAI Responses API with SigV4-signed HTTPS | `lib/idp_common_pkg/idp_common/bedrock/openai_responses.py`. Plain HTTPS to `bedrock-mantle.<region>.api.aws`, so the boto3 scan cannot see it. Only configurations that select an OpenAI model call it. | Whether a PrivateLink endpoint serves `bedrock-mantle.<region>.api.aws` has not been verified for this inventory, so treat it as needing egress. |
| `mcp.deepwiki.com` | The code intelligence agent's DeepWiki MCP tool | `lib/idp_common_pkg/idp_common/agents/code_intelligence/agent.py`, `src/lambda/agent_processor`, `src/lambda/agent_chat_processor`, `src/lambda/chat_stream_processor`. The three function directories reach it through the agent registry, found by searching imports; the scan does not enforce them. | A public internet host, not an AWS service. |
| `external-mcp-servers` | External MCP agents connecting to the MCP server URLs you configure | `lib/idp_common_pkg/idp_common/agents/external_mcp/agent.py`, `src/lambda/agent_processor`, `src/lambda/agent_chat_processor`, `src/lambda/chat_stream_processor`. The three function directories reach it through the agent registry, found by searching imports; the scan does not enforce them. | The URLs are yours, so whether they are reachable from the VPC depends on where they are hosted. |

With `DeployInVPC=true` and the `EgressSubnetIds` stack parameter set, these functions are attached to the egress subnets and every other one stays on the Lambda subnets. The list is resolved from the table above by `scripts/vpc_egress.py`. `DeployInVPC=true` places every function in the VPC, so a resource is marked *outside the VPC* only if a test that requires otherwise is failing.

| Resource | Template | Needs | Placement with `EgressSubnetIds` set |
|---|---|---|---|
| `McpIdentityInterceptorFunction` | `template.yaml` | `cognito-idp` | egress subnets |
| `McpCredentialManagerFunction` | `template.yaml` | `cognito-idp` | egress subnets |
| `FccDatasetDeployerFunction` | `template.yaml` | `huggingface.co` | egress subnets |
| `OcrBenchmarkDeployerFunction` | `template.yaml` | `huggingface.co` | egress subnets |
| `RvlCdipNmpDeployerFunction` | `template.yaml` | `huggingface.co` | egress subnets |
| `W2DatasetDeployerFunction` | `template.yaml` | `huggingface.co` | egress subnets |
| `ExtractBenchProDeployerFunction` | `template.yaml` | `huggingface.co` | egress subnets |
| `WorkflowTracker` | `template.yaml` | `cognito-idp` | egress subnets |
| `AgentChatProcessorFunction` | `template.yaml` | `cognito-idp`, `mcp.deepwiki.com`, `external-mcp-servers` | egress subnets |
| `ChatStreamProcessorFunction` | `template.yaml` | `cognito-idp`, `mcp.deepwiki.com`, `external-mcp-servers` | egress subnets |
| `AgentProcessorFunction` | `template.yaml` | `cognito-idp`, `mcp.deepwiki.com`, `external-mcp-servers` | egress subnets |
| `WebUIClientOAuthUrlsFunction` | `template.yaml` | `cognito-idp` | egress subnets |
| `ExternalIdPGroupMappingFunction` | `template.yaml` | `cognito-idp` | egress subnets |
| `GetDomainLambda` | `template.yaml` | `cognito-idp` | egress subnets |
| `WebUIDeployerFunction` | `template.yaml` | `cloudfront` | egress subnets |
| `UserManagementFunction` | `template.yaml` | `cognito-idp` | egress subnets |
| `UserSyncFunction` | `template.yaml` | `cognito-idp` | egress subnets |
| `CheckFeatureEntitlementFunction` | `feature-platform/main-stack-extensions/template.yaml` | `marketplace-entitlement`, `marketplace-agreement` | egress subnets |
| `UnsubscribeFeatureFunction` | `feature-platform/main-stack-extensions/template.yaml` | `marketplace-entitlement` | egress subnets |
| `ExtensionTerraformFunction` | `feature-platform/main-stack-extensions/template.yaml` | `iam` | egress subnets |
| `ReviewQueuesResolverFunction` | `nested/api-resolvers/template.yaml` | `cognito-idp` | egress subnets |
| `BulkReviewResolverFunction` | `nested/api-resolvers/template.yaml` | `cognito-idp` | egress subnets |
| `BulkReviewWorkerFunction` | `nested/api-resolvers/template.yaml` | `cognito-idp` | egress subnets |
| `TestSetResolverFunction` | `nested/api-resolvers/template.yaml` | `cognito-idp` | egress subnets |
| `CreateOSSIndexLambdaFunction` | `nested/bedrockkb/template.yaml` | `opensearch-serverless-collection` | egress subnets |
| `MLflowLoggerFunction` | `patterns/unified/template.yaml` | `mlflow-tracking-server` | egress subnets |

These entries name only shared library code, so `EgressSubnetIds` attaches no function for them, and the functions that reach them through that code stay on `PrivateSubnetIds`. In a VPC whose main subnets have no egress, leave the feature off: `bedrock-mantle` (`lib/idp_common_pkg/idp_common/bedrock/openai_responses.py`).

<!-- vpc-endpoint-inventory:end -->

Three of the endpoints on by default matter at deployment time as well as at run time:

- **`ecr.api`**: the image bootstrap writes the release's images into the stack's ECR repository through ECR's layer-upload API. Without it, or a NAT route, a deployment in the VPC fails at `ImageBootstrap`. No `ecr.dkr` endpoint is needed: the Lambda service pulls each function's image from the repository outside your VPC.
- **`cloudformation`**: the image bootstrap's preflight reads the stack's status and lists the stacks importing an export the release changes; without it a deployment in a VPC with no internet route fails at `ImageBootstrapPreflight`, naming this endpoint. Every other custom-resource handler also reads its stack's status, and some its resource list, to decide what a Delete may remove; one that cannot reach CloudFormation removes nothing, so without this endpoint a stack delete leaves behind what those handlers would have cleaned up (the test-set bucket's contents, issued MCP credentials, the analytics gateway and similar).
- **`lambda`**: besides function-to-function calls, the image bootstrap invokes itself to continue a long copy, and during an upgrade the upgrade neutraliser lists, reconfigures and invokes the previous release's functions.

### Security Group Requirements

Create a security group for Lambda functions with the following rules:

**Outbound Rules:**
- Type: HTTPS
- Protocol: TCP
- Port: 443
- Destination: VPC Interface Endpoint SG
- Description: Allow HTTPS traffic from lambda functions to AWS resources via VPC Interface endpoint

- Type: HTTPS
- Protocol: TCP
- Port: 443
- Destination: S3 Gateway Endpoint 
- Description: Allow HTTPS traffic from lambda functions to S3 Gateway Endpoint

- Type: HTTPS
- Protocol: TCP
- Port: 443
- Destination: DynamoDB Gateway Endpoint 
- Description: Allow HTTPS traffic from lambda functions to  DynamoDB Gateway Endpoint
***Note:*** To re-use this security group for Bastion, use the default outbound rule instead

Create a security group for your VPCEs with the following rules:

**Inbound Rules:**
- Type: HTTPS
- Protocol: TCP
- Port: 443
- Source: Lambda SG
- Description: Allow traffic to resources associated with the SG

**Outbound Rules:**
- Default Outbound rule allowing for all ports on destination 0.0.0.0/0


### Automated Endpoint Creation

Use the provided script to create the VPC endpoints. With no options it creates the
endpoints marked "created by default" in the [endpoint inventory](#endpoint-inventory)
above:

```bash
./scripts/create_vpc_endpoints.sh \
  --vpc-id vpc-12345678 \
  --subnet-ids subnet-aaa,subnet-bbb \
  --security-group-id sg-12345678 \
  --region us-gov-west-1

# Preview without creating
./scripts/create_vpc_endpoints.sh \
  --vpc-id vpc-12345678 \
  --subnet-ids subnet-aaa,subnet-bbb \
  --security-group-id sg-12345678 \
  --region us-gov-west-1 \
  --dry-run

# Also create optional endpoints, for the features that need them
./scripts/create_vpc_endpoints.sh \
  --vpc-id vpc-12345678 \
  --subnet-ids subnet-aaa,subnet-bbb \
  --security-group-id sg-12345678 \
  --region us-gov-west-1 \
  --with sns,servicequotas,execute-api
```

The script skips endpoints that already exist and reports a summary of created/skipped/failed. It needs no IDP stack, so it can create the image bootstrap's endpoints (the S3 and DynamoDB gateway endpoints, `ecr.api`, `cloudformation`, `lambda` and `kms`; DynamoDB is read only on an upgrade of a stack created with `CustomerManagedKmsKeyArn` set) before the stack is created. It exits non-zero if any endpoint fails to create. It creates no `codebuild` or `ecr.dkr` endpoint, which no stack of this release uses. `--with` takes any endpoint from the inventory's `create_vpc_endpoints.sh` column and can be repeated; `--help` lists them.

`create_vpc_endpoints.sh` attaches `--security-group-id` to the endpoints it creates
and changes no security group. The CloudFormation alternative,
`scripts/vpc-endpoints.yaml`, is different: it takes your Lambda security group as
`LambdaSecurityGroupId`, and with `LambdaSecurityGroupEgressRule=https-to-endpoints` it
adds an outbound rule to that group, which makes CloudFormation revoke the group's
default allow-all outbound rules. ⚠️ An endpoints stack created from that template
before the parameter existed has already done this to the group it was given. See
[What the endpoints stack does to the Lambda security group](./deployment-private-network.md#what-the-endpoints-stack-does-to-the-lambda-security-group)
for both values, how to check a group, and how to give it back its own rules.



## Validation

After deployment, verify VPC configuration:

1. **Lambda Functions**: Check that functions are deployed in the specified VPC and subnets. With `DeployInVPC=true` every function of the stack and its nested stacks has a `VpcConfig`; there is no exception list.
2. **Network Connectivity**: Test document processing to ensure all services can communicate through VPC endpoints

**Deleting the stack.** CloudFormation can wait for Lambda to release a function's shared network interface while deleting the function, so deleting the stack takes longer than without a VPC (31 minutes in a live test in December 2026, most of it waiting on two functions), and the subnets and security groups can be removed only once the interfaces are gone. Delete the IDP stack first, and the endpoints, security groups and subnets after it has finished. The [private network guide](./deployment-private-network.md#every-function-runs-in-the-vpc) gives the time measured in a live test.

## Troubleshooting

### Common Issues

#### Image Bootstrap Failures
**Symptoms**: The deployment fails or times out at `ImageBootstrapPreflight` or `ImageBootstrap`, before any other function is created
**Cause**: The image bootstrap runs in the VPC and cannot reach one of the services it calls: S3 (the published images), ECR API (the stack's repository), CloudFormation (the stack's status) or Lambda (continuing a long copy)
**Solution**:
- Create the S3 gateway endpoint and the `ecr.api`, `cloudformation`, `lambda` and `kms` interface endpoints before the stack is created, or give the private subnets a NAT route (see [Endpoints the stack needs before it is created](./deployment-private-network.md#endpoints-the-stack-needs-before-it-is-created))
- Verify security group allows HTTPS traffic to VPC endpoints
- Read the bootstrap's log group (`ImageBootstrapLogGroup` in the stack's resources) for the call that failed

The Lambda service pulls each function's image from the stack's ECR repository itself, outside your VPC, so a function's image pull needs no VPC endpoint.

### Diagnostic Commands

Check VPC endpoint connectivity:
```bash
# Test from EC2 instance in same VPC/subnet
nslookup bedrock-runtime.region.amazonaws.com
curl -I https://bedrock-runtime.region.amazonaws.com
```

Verify security group rules:
```bash
aws ec2 describe-security-groups --group-ids sg-12345678
```

Check Lambda VPC configuration:
```bash
aws lambda get-function-configuration --function-name <function-name>
```