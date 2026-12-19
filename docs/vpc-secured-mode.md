---
title: "VPC Secured Mode Guide"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# VPC Secured Mode Guide

This guide covers whats required for supporting the GenAI IDP solution in a VPC-secured environment for enhanced network isolation and security.

## Overview

VPC-secured mode enables the GenAI IDP solution to run within your private network infrastructure, providing:

- Network isolation for Lambda functions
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

> **Why a NAT Gateway?** The deployed stack builds nothing: every Lambda function's container image and the web UI are built by `idp-cli publish` on the publishing machine, and the stack contains no CodeBuild project. The NAT Gateway gives the functions in the private subnets a route to any AWS service for which your VPC has no endpoint, such as the `bedrock-data-automation` calls described below. With an endpoint for every service the functions call, the private subnets need no route to the internet.

#### Environments Without Internet Access

A stack in a VPC with no outbound internet access downloads no package, base image or build tool: it needs only the VPC endpoints below. Its functions' images are copied at deployment from the artifacts bucket into the stack's own ECR repository by the image bootstrap (`ImageBootstrapFunction`, which runs in `PrivateSubnetIds`), using S3, `ecr.api`, `cloudformation`, `lambda` and, with `CustomerManagedKmsKeyArn` set, `kms`; the Lambda service then pulls each function's image from that repository itself. The prebuilt web UI is copied into the Web UI bucket by `WebUIDeployerFunction`, which also runs in `PrivateSubnetIds` and uses S3; under CloudFront hosting it also asks CloudFront to invalidate the UI, and CloudFront has no VPC endpoint, so without a NAT route that call fails once its retries time out, which the deployer logs as a warning without failing the deployment.

The package registries, base images and BuildKit image are needed only on the machine that runs `idp-cli publish`. To publish from an environment without internet access, point the publish at your internal mirrors with its mirror flags; see [Dependency Mirroring](./dependency-mirroring.md).

### Required VPC Endpoints

> **Note:** VPC-secured deployment is not tied to a processing mode. `DeployInVPC`,
> `VpcId`, `PrivateSubnetIds`, `LambdaSubnetIds` and `LambdaSecurityGroupId` are
> top-level stack parameters, and no condition derives from the `use_aws_blueprints`
> configuration flag — so both pipeline mode and Blueprint mode can run in the VPC.
> ⚠️ The endpoint list below, and the [automated script](#automated-endpoint-creation),
> cover **pipeline mode** (Textract plus the Bedrock runtime). Blueprint mode on
> Bedrock Data Automation (`blueprint_service: bedrock-data-automation`) calls
> `bedrock-data-automation-runtime`, which neither the list nor the script
> includes; add an interface endpoint for it before processing documents that way
> in an environment without outbound internet access. Blueprint mode on Textract
> Insights, and the `textract-insights` OCR backend, use the `textract` endpoint
> listed below.
>
> ⚠️ **The stack creates two OCR projects at deploy time**, one on Bedrock Data
> Automation for the `bda` OCR backend and one on Textract Insights for the
> `textract-insights` backend. Creating the Bedrock Data Automation one calls
> `bedrock-data-automation`, which the list below does not include, so in a VPC with
> neither that endpoint nor a NAT route the deployment fails on it. Set
> **`EnableBDAOCRProject`** to `false` to deploy without it, or add a
> `com.amazonaws.region.bedrock-data-automation` interface endpoint.
> **`EnableTextractInsightsOCRProject`** does the same for the Textract Insights
> project. Either switch leaves only its OCR backend unavailable; Pipeline mode with
> Textract OCR and Blueprint mode are unaffected. A project that cannot be reached
> fails the deployment within a few minutes, with a message naming its switch.

#### Gateway Endpoints
- **S3**: `com.amazonaws.region.s3`
- **DynamoDB**: `com.amazonaws.region.dynamodb`

> **Note:** Gateway endpoints must be associated with the route tables of the private subnets that Lambda functions are deployed into. The [automated script](#automated-endpoint-creation) handles this automatically, but if creating endpoints manually, ensure you select the correct route tables during creation.

#### Interface Endpoints
- **SQS**: `com.amazonaws.region.sqs` — queue processing
- **Step Functions**: `com.amazonaws.region.states` — workflow orchestration
- **Lambda**: `com.amazonaws.region.lambda` — cross-function invocation, the image bootstrap continuing a long copy, and the upgrade neutraliser, which during an upgrade lists, reconfigures and invokes the previous release's functions
- **CloudWatch Logs**: `com.amazonaws.region.logs` — runtime logging (all functions)
- **CloudWatch Monitoring**: `com.amazonaws.region.monitoring` — metrics publishing
- **KMS**: `com.amazonaws.region.kms` — encryption/decryption
- **SSM**: `com.amazonaws.region.ssm` — Parameter Store lookups
- **STS**: `com.amazonaws.region.sts` — role assumption
- **Bedrock Runtime**: `com.amazonaws.region.bedrock-runtime` — classification, extraction, assessment, summarization, evaluation, rule validation
- **Textract**: `com.amazonaws.region.textract` — OCR processing
- **EventBridge**: `com.amazonaws.region.events` — workflow event routing
- **ECR API**: `com.amazonaws.region.ecr.api` — the image bootstrap writes the release's images into the stack's ECR repository through ECR's layer-upload API; without it, or a NAT route, a deployment in the VPC fails at `ImageBootstrap`
- **CloudFormation**: `com.amazonaws.region.cloudformation` — the image bootstrap's preflight reads the stack's status and lists the stacks importing an export the release changes; without it a deployment in a VPC with no internet route fails at `ImageBootstrapPreflight`, naming this endpoint. Every other custom-resource handler also reads its stack's status, and some its resource list, to decide what a Delete may remove; one that cannot reach CloudFormation removes nothing, so without this endpoint a stack delete leaves behind what those handlers would have cleaned up (the test-set bucket's contents, issued MCP credentials, the analytics gateway and similar)
- **Glue**: `com.amazonaws.region.glue` — reporting catalog
- **Execute API**: `com.amazonaws.region.execute-api` — private API Gateway access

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

Use the provided script to create all required VPC endpoints:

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
```

The script skips endpoints that already exist and reports a summary of created/skipped/failed. It needs no IDP stack, so it can create the image bootstrap's endpoints (the S3 and DynamoDB gateway endpoints, `ecr.api`, `cloudformation`, `lambda` and `kms`; DynamoDB is read only on an upgrade of a stack created with `CustomerManagedKmsKeyArn` set) before the stack is created. It exits non-zero if any endpoint fails to create. It creates no `codebuild` or `ecr.dkr` endpoint, which no stack of this release uses. `--with <endpoint>[,<endpoint>...]` adds optional interface endpoints such as `execute-api`, `secretsmanager` or `sns`; `--help` lists them.



## Validation

After deployment, verify VPC configuration:

1. **Lambda Functions**: Check that functions are deployed in the specified VPC and subnets
2. **Network Connectivity**: Test document processing to ensure all services can communicate through VPC endpoints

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