---
title: "Deploying IDP in a Private Network"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Deploying IDP in a Private Network

This runbook deploys the GenAI IDP Accelerator in a **fully private / air-gapped environment**:

- Web UI served via **API Gateway** — an S3 proxy on the same private REST API that backs the UI's data operations (no CloudFront, no ALB, no public internet)
- REST API (Web UI **and** data operations) reachable **only from inside the VPC** via an **execute-api Interface VPC Endpoint** (no public endpoint)
- All Lambda → AWS service traffic routed through **VPC Interface Endpoints**
- Browser → S3 presigned uploads routed through **global S3** (default, via NAT) or optionally through a **bring-your-own S3 Interface VPC Endpoint** (opt-in via `S3PresignedUrlViaVpcEndpoint=true`)
- Internet-facing features (MCP Gateway, Knowledge Base) **disabled**

> For standard public deployments, see [Deployment Guide](./deployment.md). For the full
> reference on this hosting mode (including public/regional variants), see
> [API Gateway Hosting Guide](./apigateway-hosting.md).

---

## Architecture overview

```
Browser (VPN/DC client)
    │
    │ HTTPS
    ▼
execute-api Interface VPC Endpoint (PrivateDnsEnabled=true)
    │
    ▼
API Gateway REST API (private, stage: /api)
    ├── GET  /            → S3 proxy → Web UI bucket / index.html
    ├── GET  /{proxy+}    → S3 proxy → Web UI bucket / <key>
    └── POST /op/{field}  → Lambda dispatcher (data operations, Cognito-authed)

    browser also calls (via VPN/DC):
        ├── Cognito user-pool          (public — needs egress, see WorkSpaces note)
        └── S3 presigned upload     → global s3.amazonaws.com (default, via NAT)
                                       OR BYO S3 Interface VPC Endpoint (opt-in)

Lambda functions (in VPC subnets, attached to LambdaSecurityGroup)
    │
    └── all AWS API calls → VPC Interface / Gateway Endpoints
        (Bedrock, Textract, SQS, States, KMS, Logs, CloudWatch, SSM,
         Lambda, Events, Athena, STS, S3, DynamoDB, ...)
```

The Web UI and the data API are served from **one origin and one stage** on the private
REST API, so there is no CORS between them and VPC access is inherited from the
execute-api endpoint. **No S3 VPC endpoint is created for UI hosting** — API Gateway reaches
the Web UI bucket over AWS-internal networking via an IAM role (`WebUIProxyRole`), not through
a customer VPCE. Browser uploads use global S3 by default (via NAT); set
`S3PresignedUrlViaVpcEndpoint=true` to route them through a **bring-your-own** S3 Interface VPC
Endpoint instead (requires corporate network DNS/routing to VPCE hostnames).

---

## Two deployment models

API Gateway hosting does **not** create any S3 VPC endpoint — the UI is served by the private
REST API, not by an S3-fronting ALB. The two models below differ only in whether browser
presigned **uploads** route through a bring-your-own S3 Interface VPCE.

| Mode | What you supply | What the stack creates |
|------|-----------------|------------------------|
| **A. Global-S3 uploads (default)** | VPC id, subnet ids, Lambda SG (or stack-managed), execute-api VPCE id. | The private REST API + WebUI S3 proxy. Browser uploads go to global `s3.amazonaws.com` via NAT. `scripts/deploy-vpc-endpoints.py` adds the service endpoints. |
| **B. Customer-managed S3 VPCE uploads** | Everything in A **plus** a pre-existing S3 Interface VPCE in the VPC, its `vpce-id`, its full DNS name (with random suffix), and `S3PresignedUrlViaVpcEndpoint=true`. | Nothing extra — the stack reads the VPCE id and DNS name from parameters and rewrites presigned upload URLs to use it. |

Mode B fits central-network-account topologies where one team manages all VPC endpoints and IDP is one of many tenants.

---

## Prerequisites

### 1. Build tools

Publishing from source needs the tools in [Deployment Guide → Dependencies](./deployment.md#dependencies): AWS CLI, SAM CLI, uv, Python 3.12+, Node.js 26+, and Docker with the buildx plugin, because `idp-cli publish` builds every Lambda container image and the web UI on the publishing machine. Deploying an already-published template needs none of them.

> **Note**: The deployed stack builds nothing and contains no CodeBuild project, so nothing inside the VPC downloads packages. Package registries are reached only by the publishing machine (see [Dependency Mirroring](./dependency-mirroring.md) to point the publish at an internal artifact repository). Inside the VPC, the image bootstrap copies the published images from the artifacts bucket into the stack's ECR repository, which in a VPC with no NAT route needs the endpoints in [Endpoints the stack needs before it is created](#endpoints-the-stack-needs-before-it-is-created).

### 2. VPC requirements

- **At least 2 private subnets in different Availability Zones** — for the Lambdas.
- **DNS resolution enabled** on the VPC — `enableDnsSupport=true` and `enableDnsHostnames=true`.
- **An `execute-api` Interface VPC Endpoint** with `PrivateDnsEnabled: true`, passed as `ApiGatewayVpcEndpointId`. This is what makes the regional `execute-api.<region>.amazonaws.com` hostname resolve to private IPs inside the VPC — it fronts **both the Web UI and the data API**.
- **(Mode B only) DNS resolution for the BYO S3 Interface VPCE** — `PrivateDnsEnabled` is **off** for S3 VPCEs by AWS design; bucket-vhost addressing routes via the per-endpoint `bucket.<vpce-id>-<random>.s3.<region>.vpce.amazonaws.com` name. **VPC DNS resolution is what makes that name resolvable** for in-VPC clients (Lambdas). Browsers only need to resolve this name when `S3PresignedUrlViaVpcEndpoint=true`; with the default (`false`), browsers use `s3.amazonaws.com` via NAT.
- **A Lambda security group** allowing outbound HTTPS, passed as `LambdaSecurityGroupId`. It is required: the stack refuses `DeployInVPC=true` without it.
- **No `0.0.0.0/0 → IGW` or `→ NAT` route** on the Lambda subnets (`PrivateSubnetIds`, and `LambdaSubnetIds` when it differs) — proves no public-internet egress (verify after deployment). A few functions must reach a public endpoint, Cognito above all; give them separate subnets with a NAT or proxy route through [`EgressSubnetIds`](#egress-subnets-for-the-functions-that-need-a-public-endpoint). Without it, review notifications time out in such a VPC.
- **The endpoints the image bootstrap calls, before the stack is created** — see the next section.

#### Endpoints the stack needs before it is created

With `DeployInVPC=true`, `ImageBootstrapFunction` runs in `PrivateSubnetIds` and is the first function the stack runs, on a create and on every update. It reads the published images from the artifacts bucket (S3), writes them to the stack's ECR repository through ECR's layer-upload API (`ecr.api`; `ecr.dkr` is not used), reads the stack's status and the importers of changing exports (`cloudformation`), on an update reads the tracking table's indexes (`dynamodb`, the gateway endpoint), re-invokes itself when a copy outlasts one invocation (`lambda`), and, when `CustomerManagedKmsKeyArn` is set, checks the key (`kms`). In a VPC with no NAT route those endpoints must exist and accept HTTPS from the Lambda security group **before** Step 2, or the deployment fails at `ImageBootstrapPreflight` or `ImageBootstrap`. [Step 3](#step-3-deploy-service-vpc-endpoints)'s script cannot create them then, because it reads the IDP stack's outputs. Create them first with `scripts/create_vpc_endpoints.sh`, which needs no stack and creates the S3 and DynamoDB gateway endpoints and the `ecr.api`, `cloudformation`, `lambda` and `kms` interface endpoints among others, given a security group that allows inbound 443 from the Lambda security group:

```bash
scripts/create_vpc_endpoints.sh \
  --vpc-id <vpc-id> \
  --subnet-ids <private-subnet-a>,<private-subnet-b> \
  --security-group-id <endpoint-sg-id> \
  --region <region>
```

It creates no `codebuild` or `ecr.dkr` endpoint, because no stack of this release uses either. Step 3's template creates the bootstrap's endpoints by default too. The two tools' defaults differ elsewhere, as the [endpoint inventory](#endpoint-inventory) shows: the template creates `glue` only when asked, and creates `execute-api`, `secretsmanager`, `athena`, `ssmmessages` and `ec2messages` by default, which this script creates only with `--with`. On a later run Step 3's script skips the endpoints that already exist. The Lambda service pulls each function's image itself, outside the VPC, so no endpoint is needed for that.

An upgrade of a stack created with `CustomerManagedKmsKeyArn` set also reads the key the stack's tracking table is encrypted with (`dynamodb`), to refuse a changed value; the DynamoDB gateway endpoint the stack's functions already use covers it.

> **Don't have a VPC?** A ready-made, self-contained test VPC (NAT egress + one execute-api
> endpoint) is provided at `scripts/sdlc/apigw-hosting-test-vpc.yaml` and is used by the CI
> deployment test:
> ```bash
> aws cloudformation deploy \
>   --stack-name IDP-TestVPC \
>   --template-file scripts/sdlc/apigw-hosting-test-vpc.yaml \
>   --capabilities CAPABILITY_IAM \
>   --region us-east-1
> aws cloudformation describe-stacks --stack-name IDP-TestVPC \
>   --query 'Stacks[0].Outputs[*].{Key:OutputKey,Value:OutputValue}' --output table
> ```

### 3. Network connectivity

Users must reach the private REST API via VPN, Direct Connect, AWS Client VPN, WorkSpaces, or SSM port forwarding. The regional `execute-api` hostname is **only resolvable inside the VPC** (via the execute-api endpoint's private DNS) or via a VPC DNS forwarder over the VPN. No TLS certificate is required — API Gateway terminates HTTPS with an AWS-managed certificate for the regional `execute-api` domain.

---

## One-click console deployment (CloudFormation)

Every private-mode knob is exposed as a CloudFormation parameter, so the stack can be deployed entirely via the AWS console "Create stack" form — no CLI required.

### Pre-requisites (must complete before clicking Launch)

1. **Publish artifacts** to your S3 bucket once (Step 1 below). One-click reuses `idp-main.yaml` from the artifact bucket. The bucket can live in the same or a different account.
2. **VPC + subnets** — 2+ subnets in 2+ AZs (`enableDnsSupport=true`, `enableDnsHostnames=true`).
3. **execute-api Interface VPC Endpoint** — `vpce-id` with `PrivateDnsEnabled: true` (see Prereq §2), passed as `ApiGatewayVpcEndpointId`.
4. **(Mode B only)** the `vpce-id` and full DNS name (with random suffix) of your existing S3 Interface VPCE.
5. **In a VPC with no NAT route, the endpoints the image bootstrap calls** — see [Endpoints the stack needs before it is created](#endpoints-the-stack-needs-before-it-is-created).

### Launch URL

Construct the 1-click URL once after publishing:

```
https://<region>.console.aws.amazon.com/cloudformation/home?region=<region>#/stacks/create/review?templateURL=https://s3.<region>.amazonaws.com/<bucket>/idp/idp-main.yaml&stackName=IDP-PRIVATE
```

`idp-cli publish` prints the exact URL at the end of its run. Bookmark it for the customer.

### Parameters to set in the console form

#### Required for both modes

| Parameter | Value |
|-----------|-------|
| `AdminEmail` | admin@example.com |
| `WebUIHosting` | `APIGateway` |
| `ApiGatewayVisibility` | `PRIVATE` |
| `DeployInVPC` | `true` |
| `VpcId` | vpc-xxx |
| `PrivateSubnetIds` | subnet-a,subnet-b *(comma-separated, 2+ AZs)* |
| `LambdaSubnetIds` | subnet-a,subnet-b *(can match `PrivateSubnetIds`)* |
| `ApiGatewayVpcEndpointId` | vpce-xxx *(execute-api interface endpoint, `PrivateDnsEnabled: true`)* |
| `LambdaSecurityGroupId` | sg-xxx *(allows outbound HTTPS; required when `DeployInVPC=true`)* |
| `EnableMCP` | `false` |
| `DocumentKnowledgeBase` | `DISABLED` |

#### Optional

| Parameter | When to set |
|-----------|-------------|
| `WAFAllowedIPv4Ranges` | Restrict the API stage (UI + API) to specific CIDRs via the built-in WAFv2 IP allow-list. Needs at least one CIDR; the default, `0.0.0.0/0`, turns the WAF off and allows every IP. |
| `S3PresignedUrlViaVpcEndpoint` | Set to `true` to route browser S3 uploads through a BYO S3 VPCE instead of global S3. Default `false` (uses NAT). |
| `EgressSubnetIds` | Subnets with a NAT or proxy route, when the Lambda subnets have none. Only the functions that need a public endpoint attach to them; see [Egress subnets](#egress-subnets-for-the-functions-that-need-a-public-endpoint). |
| `EgressSecurityGroupId` | A separate security group for those functions, so `LambdaSecurityGroupId` can stay limited to the VPC endpoints. |
| `ArtifactsBucketKmsKeyArn` | Required if artifact bucket is KMS-encrypted. |

#### Mode B only (BYO S3 VPC Endpoint)

| Parameter | Value |
|-----------|-------|
| `S3VpcEndpointIdOverride` | vpce-0123... *(your existing S3 Interface VPCE)* |
| `S3VpcEndpointDnsNameOverride` | vpce-0123-abcdef12.s3.us-east-1.vpce.amazonaws.com *(full DNS, random suffix included, no leading `*.`)* |

> **Both must be set together.** A CloudFormation `Rules` assertion blocks change-set creation if only one is provided. Run `aws ec2 describe-vpc-endpoints --vpc-endpoint-ids <vpce-id> --query 'VpcEndpoints[0].DnsEntries[0].DnsName'` and strip the leading `*.` to get the DNS-name value.

### After clicking "Create stack"

CloudFormation provisions the main stack + nested stacks (API resolvers, Pattern, DocumentKB, MultiDocDiscovery). Expect ~25–35 min.

Then complete the **post-stack** operation the console can't do:

1. **Deploy service VPC endpoints** (Step 3 below) — required so Lambdas can reach Bedrock, Textract, etc.

Once that post-stack step completes, the UI is reachable from any VPN/DC client at the URL in the `ApplicationWebURL` stack output (the execute-api `/api/` URL).

---

## Step 1: Build and publish artifacts

```bash
export PATH="/opt/homebrew/opt/node@26/bin:$PATH"  # macOS with brew node@26
node --version  # must be v26.x or later

idp-cli publish \
  --source-dir . \
  --bucket-basename <bucket-basename> \
  --prefix idp \
  --region <region>
# Example: idp-cli publish --source-dir . --bucket-basename idp-<account-id> --prefix idp --region us-east-1
```

Creates `<bucket-basename>-<region>` if needed, builds every Lambda container image (arm64), the web UI and the templates, and uploads them. Prints the **Template URL** to use in Step 2.

> `publish.py` is deprecated — use `idp-cli publish`.

> **Publishing from an x86_64 host builds two optional images in AWS CodeBuild.** The Strands Decider image (and, without QEMU, the Test Set Generator's container) runs arm64 build steps, so an x86_64 publish builds it in a CodeBuild arm64 build in the publishing account, outside any VPC, which needs CodeBuild access in that account and outbound internet access to the image's upstream sources. This happens at publish time only; the deployed stack is unchanged. Where that is not possible, publish with `IDP_SKIP_DOCKERFILE_IMAGES=1` to leave those images out, or from an arm64 host. See [Deployment](./deployment.md#images-whose-build-runs-arm64-code-the-remote-arm64-builder).

### Enterprise artifact bucket hardening (optional)

Pre-create a compliant bucket (KMS, tags, bucket policy, access logging, block public access) and pass it via `--bucket-basename`. When deploying, pass `ArtifactsBucketKmsKeyArn=<key-arn>` so the functions that read the published artifacts (`ImageBootstrapFunction`, `WebUIDeployerFunction` and `ConfigurationCopyFunction`) get `kms:Decrypt`.

```bash
aws s3api create-bucket --bucket my-idp-artifacts --region us-east-1
aws s3api put-bucket-encryption --bucket my-idp-artifacts \
  --server-side-encryption-configuration '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"aws:kms","KMSMasterKeyID":"<key-arn>"}}]}'
idp-cli publish --source-dir . --bucket-basename my-idp-artifacts --prefix idp --region <region>
```

---

## Step 2: Deploy the IDP stack

### Mode A — global-S3 uploads (recommended for first deploys)

The stack deploys the private REST API + WebUI S3 proxy. Browser presigned uploads go to
global `s3.amazonaws.com` via NAT; no S3 VPC endpoint is involved.

```bash
idp-cli deploy \
  --stack-name IDP-PRIVATE \
  --template-url https://s3.<region>.amazonaws.com/<bucket>/idp/idp-main.yaml \
  --admin-email admin@example.com \
  --region <region> \
  --wait \
  --parameters "WebUIHosting=APIGateway,\
ApiGatewayVisibility=PRIVATE,\
DeployInVPC=true,\
VpcId=<vpc-id>,\
PrivateSubnetIds=<subnet-1>,<subnet-2>,\
LambdaSubnetIds=<subnet-1>,<subnet-2>,\
ApiGatewayVpcEndpointId=<execute-api-vpce-id>,\
EnableMCP=false,\
DocumentKnowledgeBase=DISABLED"
```

### Mode B — customer-managed S3 VPCE for uploads (BYO endpoint)

Set `S3PresignedUrlViaVpcEndpoint=true` plus both `S3VpcEndpointIdOverride` **and** `S3VpcEndpointDnsNameOverride`. The stack rewrites presigned upload URLs to use your S3 VPCE. The deploy fails fast at change-set creation if only one of the two override params is set (CFN `Rules` assertion).

Discover your VPCE's full DNS name (the `vpce-<id>-<random>` suffix is AWS-assigned and **cannot be derived from the id alone**):

```bash
VPCE_ID=vpce-0123456789abcdef0
DNS_NAME=$(aws ec2 describe-vpc-endpoints \
  --vpc-endpoint-ids $VPCE_ID \
  --region <region> \
  --query 'VpcEndpoints[0].DnsEntries[0].DnsName' \
  --output text \
  | sed 's|^\*\.||')
echo $DNS_NAME
# vpce-0123456789abcdef0-abcdef12.s3.us-east-1.vpce.amazonaws.com
```

Add to deploy:

```bash
  --parameters "...,\
S3VpcEndpointIdOverride=$VPCE_ID,\
S3VpcEndpointDnsNameOverride=$DNS_NAME"
```

### Key parameters

| Parameter | Value | Purpose |
|-----------|-------|---------|
| `WebUIHosting` | `APIGateway` | Serve the UI from the REST API (S3 proxy) instead of CloudFront |
| `ApiGatewayVisibility` | `PRIVATE` | REST API (UI + data) only inside VPC via execute-api endpoint |
| `DeployInVPC` | `true` | Place the Lambda functions in the VPC |
| `VpcId` | vpc-id | VPC for the deployment |
| `PrivateSubnetIds` | subnet ids | Private subnets (2+ AZs) |
| `LambdaSubnetIds` | subnet ids | Subnets where Lambdas run (can match `PrivateSubnetIds`) |
| `EgressSubnetIds` | (optional) subnet ids | Subnets with a NAT or proxy route for the few functions that need a public endpoint; empty (default) changes nothing |
| `EgressSecurityGroupId` | (optional) sg-id | Security group for the resources on `EgressSubnetIds` (outbound HTTPS to the NAT or proxy); empty (default) keeps `LambdaSecurityGroupId` |
| `ApiGatewayVpcEndpointId` | `vpce-...` | execute-api Interface VPCE (`PrivateDnsEnabled: true`); fronts UI + API |
| `LambdaSecurityGroupId` | sg-id | Lambda SG allowing outbound HTTPS; required when `DeployInVPC=true` |
| `WAFAllowedIPv4Ranges` | (optional) CIDRs | Stage-level WAFv2 IP allow-list (UI + API). Default `0.0.0.0/0` = WAF off, no IP restriction |
| `S3PresignedUrlViaVpcEndpoint` | (optional) `true`/`false` | Route browser S3 uploads via BYO VPCE (`true`) or global S3 via NAT (`false`, default) |
| `S3VpcEndpointIdOverride` | (Mode B) `vpce-...` | BYO S3 VPCE id |
| `S3VpcEndpointDnsNameOverride` | (Mode B) full DNS w/ suffix | BYO S3 VPCE DNS name (required if id override is set) |
| `EnableMCP` | `false` | Disable AgentCore Gateway (public-only) |
| `DocumentKnowledgeBase` | `DISABLED` | Disable KB (cuts extra VPC endpoints) |
| `ArtifactsBucketKmsKeyArn` | (optional) key arn | Required if artifact bucket is KMS-encrypted |

> `--wait` streams stack events and exits non-zero on failure (useful for CI).

---

## Step 3: Deploy service VPC endpoints

The stack itself creates no service VPC endpoints. You supply the **execute-api** interface
endpoint (fronts the private REST API — UI + data) as `ApiGatewayVpcEndpointId`, and the
remaining service endpoints (Bedrock, Textract, S3, SQS, States, KMS, Logs, monitoring, SSM,
Lambda, Events, Athena, STS, secretsmanager, CloudFormation, ECR API, plus DynamoDB Gateway) come from
`scripts/vpc-endpoints.yaml` via the deploy script:

```bash
python scripts/deploy-vpc-endpoints.py \
  --vpc-id <vpc-id> \
  --stack-name IDP-PRIVATE \
  --region <region>
```

The script:

1. Reads `LambdaSubnetIds` and `LambdaVpcSecurityGroupId` from the IDP stack outputs (the output is the Lambda security group the functions use, which is the `LambdaSecurityGroupId` you supplied)
2. Detects which endpoints already exist in the VPC and skips them (avoids `conflicting DNS domain`)
3. Creates a shared endpoint SG that allows **443 from the Lambda SG**
4. Chooses `LambdaSecurityGroupEgressRule`, which decides whether the endpoints stack adds an outbound HTTPS rule to the Lambda SG; see [What the endpoints stack does to the Lambda security group](#what-the-endpoints-stack-does-to-the-lambda-security-group)
5. Includes the **`monitoring` (CloudWatch) endpoint** required by the `DashboardMerger` custom resource that fires during stack create/update — without it the stack hangs

Pass `--dry-run` to preview without changes.

> **⚠️ The image bootstrap's endpoints must exist before Step 2.** `scripts/vpc-endpoints.yaml` creates them (`ecr.api`, `cloudformation`, `lambda`, `kms` and, with `RouteTableIds`, the S3 gateway endpoint), but this script runs only after the stack exists, so in a VPC with no NAT route create the bootstrap's endpoints first, as [Endpoints the stack needs before it is created](#endpoints-the-stack-needs-before-it-is-created) describes.

Some endpoints are optional and off by default. Each is needed only when the feature
that calls the service runs inside the VPC without an egress route; for example `sns`
for alert notifications, `servicequotas` for the capacity view, and `glue` and
`tagging` for reporting and the data-mart rollup. Name the ones you need with
`--optional-endpoints`:

```bash
python scripts/deploy-vpc-endpoints.py \
  --vpc-id <vpc-id> \
  --stack-name IDP-PRIVATE \
  --region <region> \
  --optional-endpoints sns,servicequotas,glue,tagging
```

An optional endpoint the endpoints stack created on an earlier run is kept on later
runs that do not name it. `check-vpc-endpoints.sh` takes the same
`--optional-endpoints` option.

### What the endpoints stack does to the Lambda security group

`scripts/vpc-endpoints.yaml` takes the Lambda functions' security group as
`LambdaSecurityGroupId`. Both helper scripts pass the group the IDP stack creates in
PRIVATE mode (the `LambdaVpcSecurityGroupId` output, `<StackName>-lambda-sg`, whose
only outbound rule is HTTPS to `0.0.0.0/0`). If you deploy the template yourself you
can pass any group. The template always lets that group in: the endpoint security
group it creates admits HTTPS from it and from the VPC CIDR, which changes the
endpoint group, not yours.

Whether the template also changes **your** group is set by
`LambdaSecurityGroupEgressRule`, which has no default:

| Value | What happens to `LambdaSecurityGroupId` |
|-------|-----------------------------------------|
| `none` | Nothing, on create, update or delete. The functions reach the endpoints through the group's own outbound rules, so the group needs an outbound HTTPS rule that covers the endpoint addresses (allow-all, HTTPS to `0.0.0.0/0`, or HTTPS to the VPC CIDR). |
| `https-to-endpoints` | The stack adds one outbound rule, HTTPS to the endpoint security group (`LambdaToVpcEndpointsEgress`, a standalone `AWS::EC2::SecurityGroupEgress`). ⚠️ This is not additive. When CloudFormation creates that rule it revokes the group's default allow-all outbound rules (measured for IPv4; CloudFormation issues the IPv6 revoke too, which has not been observed on a group that has an IPv6 rule), so a group that allowed all outbound traffic afterwards allows only HTTPS to the endpoints, and the functions lose every other destination, including a NAT or proxy route. Deleting the stack, or changing the value to `none`, removes the rule and does not put the revoked rules back, so the group can be left with no outbound rule at all. Choose it only for a group that has no outbound HTTPS rule of its own. |

`deploy-vpc-endpoints.py` and `check-vpc-endpoints.sh` choose the value for you and
print which they chose and why, and both take `--lambda-egress-rule
none|https-to-endpoints` to set it yourself:

- **A new endpoints stack** gets `none` when the group already allows outbound HTTPS
  to `0.0.0.0/0`, which the stack-created group and a group with the default rule both
  do, and `https-to-endpoints` when it does not (such a group has no IPv4 allow-all
  rule to lose, though CloudFormation would still revoke an IPv6 one). The check is IPv4 only, because the endpoints have
  IPv4 addresses, and it does not recognise narrower rules such as HTTPS to the VPC
  CIDR, so a group that reaches the endpoints that way also gets the rule, which is
  harmless there; pass `--lambda-egress-rule none` to leave it out. When the group's rules cannot be read, it gets
  `none`.
- **An endpoints stack that already stores a value** keeps it.
- **An endpoints stack created before the parameter existed** already owns the rule.
  It gets `none` when the group also has an outbound HTTPS rule to `0.0.0.0/0` of its
  own, so removing the stack's rule changes nothing the functions use, and
  `https-to-endpoints` otherwise, which keeps the rule exactly as it is: the resource
  keeps its logical id and properties, so the update leaves it in place.

With no value, CloudFormation rejects the create or update with
`Parameters: [LambdaSecurityGroupEgressRule] must have values` and changes nothing, so
a deploy command or parameter file written before the parameter existed needs it
added.

⚠️ **An endpoints stack created before this parameter existed may already have
narrowed your group.** If you passed a group that had the default allow-all outbound
rule, the group's only outbound rule is now HTTPS to the endpoint security group, and
deleting that endpoints stack leaves it with none. To check, list the group's outbound
rules:

```bash
aws ec2 describe-security-groups --group-ids <lambda-sg-id> \
  --query 'SecurityGroups[0].IpPermissionsEgress'
```

To hand the group back to your own rules, add the outbound rules you want (for
example the allow-all rule it had, and `--ip-permissions
'IpProtocol=-1,Ipv6Ranges=[{CidrIpv6=::/0}]'` as well if it had an IPv6 one), then
update the endpoints stack with `none`:

```bash
aws ec2 authorize-security-group-egress --group-id <lambda-sg-id> \
  --ip-permissions 'IpProtocol=-1,IpRanges=[{CidrIp=0.0.0.0/0}]'
aws cloudformation deploy --stack-name <endpoints-stack-name> \
  --template-file scripts/vpc-endpoints.yaml \
  --parameter-overrides LambdaSecurityGroupEgressRule=none
```

`aws cloudformation deploy` keeps the stored value of every parameter the command does
not name, so this changes only the rule. An endpoints stack created before `VpcCidr`
was added has no stored value for it, and the command is then rejected without changing
anything; add `VpcCidr=<vpc-primary-cidr>` to the overrides. After that, updating or deleting the
endpoints stack leaves the group alone. Both helper scripts print these two commands,
with your group and stack names filled in, whenever they find an endpoints stack
created before the parameter existed that keeps the rule.

An existing endpoints stack usually has every endpoint already, and then neither
helper deploys anything. On such a run they still print the value they would choose.
If that value is a change, they say it is not applied and print the `aws
cloudformation deploy` command that applies it. If it only keeps the rule an older
stack already has, there is nothing to apply: CloudFormation treats that update as
having no changes, and records the value at the next update that changes something.

### Endpoint inventory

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

> **⚠️ Lambda SG egress requirement**: If your Lambda SG does NOT have a default `0.0.0.0/0` egress rule (common in hardened environments), you must also add egress to the S3 and DynamoDB **Gateway endpoint prefix lists**. The `check-vpc-endpoints.sh` script detects this and prints the required `aws ec2 authorize-security-group-egress` commands. Without these rules, custom resource Lambdas (InitializeConcurrencyTable, ConfigurationCopy, dataset deployers) will time out because they cannot reach DynamoDB or send cfnresponse via S3.

> **Mode B note**: if you bring your own VPCEs for some/all services, set the corresponding `Create*Endpoint=false` flags in the `vpc-endpoints.yaml` parameters. The script auto-detects existing ones.

> **Cross-account Bedrock note**: if you use the [Cross-Account Bedrock](./cross-account-bedrock.md) feature (`BedrockHubRoleArn` set), the **STS interface VPC endpoint is mandatory** — Lambdas need it for `sts:AssumeRole` against the hub-account role. The endpoint is already in `scripts/vpc-endpoints.yaml`; just verify it deployed.

---

## Web UI S3 access — security model

API Gateway hosting creates **no S3 VPC endpoint**. The REST API serves the SPA by proxying
GET requests to the Web UI bucket over AWS-internal networking, authenticated with an IAM role
(`WebUIProxyRole`) rather than through a customer VPCE. The proxy integration and the private
endpoint live in the api-resolvers nested stack (`nested/api-resolvers/template.yaml`) and the
main `template.yaml` (`WebUIProxyRole`, and the APIGateway branch of `WebUIBucketPolicy`).

Authorization for *which* buckets can be read or written is enforced at three layers:

| Layer | Mechanism | Where |
|---|---|---|
| API | Stage-level WAFv2 IP allow-list (`WAFAllowedIPv4Ranges`) + Cognito auth on `POST /op/{field}` | `nested/api-resolvers/template.yaml` |
| IAM | `WebUIProxyRole` (read-only, Web UI bucket) + per-Lambda execution-role policies (least-privilege) | `template.yaml` |
| Bucket | Web UI bucket policy restricts reads to the API Gateway proxy role | `template.yaml::WebUIBucketPolicy` (APIGateway branch) |

### Mode B — BYO S3 VPCE for uploads

When `S3PresignedUrlViaVpcEndpoint=true`, browser presigned **uploads** route through your
bring-your-own S3 Interface VPCE. Your central network team owns that endpoint's policy; IDP
just consumes it via `S3VpcEndpointIdOverride` + `S3VpcEndpointDnsNameOverride`. Apply your
own scoping (e.g. `aws:PrincipalAccount`, bucket ARNs) on that endpoint policy as needed. Each
app bucket is additionally pinned to the VPCE via an `aws:sourceVpce` condition in
`template.yaml::*BucketPolicy`.

---

## Security group matrix

Every VPC-resident Lambda attaches to `LambdaSecurityGroupId`, which you supply, so the egress you set on it is the egress every function has. That includes the API resolver functions and `CircuitBreakerManagerFunction`, and the `LambdaVpcSecurityGroupId` stack output returns that same group, which is what `deploy-vpc-endpoints.py` and `check-vpc-endpoints.sh` read.

The template also declares a fallback group, `<StackName>-lambda-sg`, created only in PRIVATE mode when no `LambdaSecurityGroupId` is supplied. The stack's parameter rules require `LambdaSecurityGroupId` whenever `DeployInVPC=true`, and PRIVATE mode requires `DeployInVPC=true`, so a deployment that passes those rules never creates it. Its egress is outbound 443 to `0.0.0.0/0` rather than the endpoint security group and the S3 and DynamoDB gateway prefix lists, because the stack knows neither of those: the endpoint security group is created afterwards by `scripts/vpc-endpoints.yaml`, from this stack's output, and the gateway endpoints are yours. Narrow egress belongs on the group you supply.

> **Upgrading a PRIVATE stack from 0.6.18 or earlier:** the update moves the API resolver functions and `CircuitBreakerManagerFunction` onto your `LambdaSecurityGroupId` and tries to delete `<StackName>-lambda-sg`. Then re-run `deploy-vpc-endpoints.py` with the same `--stack-name` and `--endpoints-stack-name` as before. It compares the `LambdaSecurityGroupId` the endpoints stack was deployed with against the stack's current `LambdaVpcSecurityGroupId` output and, when they differ, updates the endpoints stack so `VpcEndpointSecurityGroup` admits your group on 443, keeping every other parameter, including each endpoint flag, `RouteTableIds` and the endpoints' subnets, at its previous value. Pass `--subnet-ids` only to move the endpoints to other subnets. `--dry-run` shows the change first, and a second run reports nothing to deploy. If your endpoints were created outside that script, there is no endpoints stack to update, so add an ingress rule for your group on 443 to the endpoint security group yourself. If a rule in another security group still references `<StackName>-lambda-sg`, CloudFormation cannot delete it; remove that rule and the group afterwards. That is always the case when the endpoints were deployed by the script, because until its re-run the endpoint security group admits `<StackName>-lambda-sg`: the update still completes, and leaves the group behind.
>
> To delete it once the re-run has finished, find it by its `Name` tag, confirm no network interface still uses it (Lambda can take a while to release its interfaces after the functions move), and delete it:
>
> ```bash
> SG=$(aws ec2 describe-security-groups --filters Name=vpc-id,Values=<vpc-id> Name=tag:Name,Values=<StackName>-lambda-sg --query 'SecurityGroups[0].GroupId' --output text)
> aws ec2 describe-network-interfaces --filters Name=group-id,Values=$SG --query 'NetworkInterfaces[].NetworkInterfaceId' --output text
> aws ec2 delete-security-group --group-id $SG
> ```
>
> Run the last command only when the second prints nothing. If it fails with `DependencyViolation`, another rule still references the group; `aws ec2 describe-security-groups --filters Name=ip-permission.group-id,Values=$SG --query 'SecurityGroups[].GroupId'` lists the groups whose ingress names it, so remove that rule from each and run the delete again.

The service endpoints in
`scripts/vpc-endpoints.yaml` use a shared endpoint SG with ingress 443 from the Lambda SG. The
**execute-api** endpoint you supply must allow ingress 443 from both the Lambdas and the
browser's source network:

| Source SG / network | Direction | Port | Purpose |
|-----------|-----------|------|---------|
| `LambdaSecurityGroupId` | ingress → endpoint SG | 443 | All app Lambdas → AWS service endpoints |
| Browser source network | ingress → execute-api endpoint SG | 443 | Browser → private REST API (UI + data) |

### Browser/VPN access — additional ingress

VPN clients are **source-NAT'd to the IP of the VPN-association subnet** (AWS Client VPN, Site-to-Site VPN). Add ingress on the relevant SGs from the **NAT subnet's CIDR**, not the VPN client CIDR.

| Target SG | Add ingress | Port | Reason |
|-----------|-------------|------|--------|
| execute-api endpoint SG | <NAT-subnet-CIDR> (e.g. `10.1.3.0/24`) | 443 | Browser → private REST API (UI + data). |
| BYO S3 VPCE endpoint SG | <NAT-subnet-CIDR> | 443 | Browser → S3 VPCE for presigned upload. **Only needed when `S3PresignedUrlViaVpcEndpoint=true`.** |

**AWS Client VPN example**: client tunnel IPs are 172.16.0.0/22, but inbound packets to the endpoint are seen as coming from the VPN association subnet (e.g. 10.1.3.0/24). Authorize 10.1.3.0/24, not 172.16.0.0/22.

**Site-to-Site VPN over VGW + corporate VPN**: source-NAT happens at the customer firewall. Use the post-NAT IP range advertised into the VPC.

> Production with Direct Connect / Transit Gateway: typically no NAT — clients reach VPC with on-prem IPs. Authorize those CIDRs on the execute-api endpoint SG as part of standard onboarding.

> **Note:** When `S3PresignedUrlViaVpcEndpoint=false` (default), browser uploads go to `s3.amazonaws.com` via NAT/internet — no S3 endpoint SG ingress rule needed for browsers.

---

## Step 4: Access the UI

```bash
aws cloudformation describe-stacks --stack-name IDP-PRIVATE \
  --query 'Stacks[0].Outputs[?OutputKey==`ApplicationWebURL`].OutputValue' \
  --output text
```

Open the URL (the execute-api `/api/` URL) via VPN/DC. Confirm:

- ✅ Login succeeds
- ✅ Upload a doc — status updates live (`QUEUED → OCR → CLASSIFICATION → EXTRACTION → ...`)
- ✅ DevTools → Network for upload POST shows:
  - If `S3PresignedUrlViaVpcEndpoint=true`: host = `<bucket>.bucket.vpce-<id>-<random>.s3.<region>.vpce.amazonaws.com`
  - If `S3PresignedUrlViaVpcEndpoint=false` (default): host = `<bucket>.s3.<region>.amazonaws.com` (via NAT)

### Verify upload path (post-deploy)

```bash
# 1) Check presigned URL mode
LG=$(aws cloudformation describe-stack-resources --stack-name <api-resolvers-nested> \
  --query 'StackResources[?LogicalResourceId==`UploadResolverFunction`].PhysicalResourceId' --output text)
aws lambda get-function-configuration --function-name $LG --region <region> \
  --query 'Environment.Variables.S3_ENDPOINT_URL' --output text
# If S3PresignedUrlViaVpcEndpoint=true:
#   Expect: https://bucket.vpce-<id>-<random>.s3.<region>.vpce.amazonaws.com
# If S3PresignedUrlViaVpcEndpoint=false (default):
#   Expect: None (no env var set — presigned URLs use global s3.amazonaws.com)

# 2) Confirm Lambda subnet routing
aws ec2 describe-route-tables \
  --filters "Name=association.subnet-id,Values=<lambda-subnet-id>" \
  --region <region> \
  --query 'RouteTables[0].Routes[].[DestinationCidrBlock,DestinationPrefixListId,GatewayId]' --output text
# For S3PresignedUrlViaVpcEndpoint=false: NAT route (0.0.0.0/0 → nat-xxx) is expected
# For fully air-gapped (=true): no 0.0.0.0/0 route; only "<vpc-cidr> local" + prefix-list rows
```

### Cognito IDP egress

`cognito-idp.<region>.amazonaws.com` has **no usable VPC Interface Endpoint** for this stack: the user pool has managed login, and AWS refuses PrivateLink access to such a pool. The browser must reach it from outside the VPC, which is normal: end-user browsers on VPN/DC use their own internet via the corporate network.

Functions also call Cognito IDP at runtime: user management and user sync, the external IdP group mapping, the MCP credential functions, every function that sends review notifications (which look up Cognito group members), the review and test-set resolvers, the agent processors when an external MCP agent is configured, and the deploy-time function that registers the Web UI's OAuth URLs when the Web UI is hosted on API Gateway. The ones `DeployInVPC=true` places in the VPC need an egress route to it, which [`EgressSubnetIds`](#egress-subnets-for-the-functions-that-need-a-public-endpoint) gives them. The [endpoint inventory](#endpoint-inventory) lists every caller, with every other service or host that has no usable endpoint.

For testing scenarios where the browser runs **inside the VPC** (WorkSpaces, bastion EC2), provide internet egress via a NAT Gateway in a separate public subnet.

### Egress subnets for the functions that need a public endpoint

The network this option is for: the Lambda subnets (`PrivateSubnetIds`) have no
`0.0.0.0/0` route, and a controlled egress path, a NAT gateway or a forward proxy,
exists only on separate subnets. In such a VPC the functions that call a service with
no usable VPC endpoint cannot work from the Lambda subnets. The main one is Cognito:
the workflow tracker looks up the members of a review queue's Cognito group to send
review notifications, and without a route the call waits until the function's 30-second
timeout.

Set **`EgressSubnetIds`** (comma-separated, two or more Availability Zones) to those
separate subnets. With `DeployInVPC=true`, the functions that need a public endpoint
then attach to them, and every other function stays on
`PrivateSubnetIds`. Which resources move is not a hand-kept list: it is resolved from
the `needs_egress` entries of the [endpoint inventory](#endpoint-inventory) by
`scripts/vpc_egress.py`, and the table at the end of that section is generated from
the same resolution. A test fails when a resource that the inventory says needs egress
is placed in the VPC without the egress subnets, and when any other resource refers to
them. With `EgressSubnetIds` empty, which is the default, the stack deploys the same
resources with the same properties as without the option. It has no effect when
`DeployInVPC=false`.

Set **`EgressSecurityGroupId`** as well to give those resources their own security
group, so that `LambdaSecurityGroupId` can stay limited to the VPC endpoints. The
egress group must allow outbound HTTPS to the NAT or proxy destination, which with a
NAT gateway means `0.0.0.0/0` on port 443, and that rule also reaches the VPC
endpoints. The endpoint security group `scripts/vpc-endpoints.yaml` creates admits
HTTPS from the whole `VpcCidr`, so it admits the egress group without a change as long
as the egress subnets are inside that range. When `EgressSecurityGroupId` is empty the
resources on the egress subnets keep `LambdaSecurityGroupId`. The group has no effect
without `EgressSubnetIds`, and the stack refuses it when `DeployInVPC` is not `true`.

```bash
idp-cli deploy \
  --stack-name IDP-PRIVATE \
  --template-url https://s3.<region>.amazonaws.com/<bucket>/idp/idp-main.yaml \
  --admin-email admin@example.com \
  --region <region> \
  --wait \
  --parameters "DeployInVPC=true,\
VpcId=<vpc-id>,\
PrivateSubnetIds=<no-egress-subnet-1>,<no-egress-subnet-2>,\
EgressSubnetIds=<egress-subnet-1>,<egress-subnet-2>,\
LambdaSecurityGroupId=<lambda-sg-id>,\
EgressSecurityGroupId=<egress-sg-id>"
```

Things to know before relying on it:

- **The egress subnets need the same VPC endpoints reachable as the Lambda subnets.**
  Interface endpoints with private DNS answer from any subnet in the VPC, but the S3
  and DynamoDB Gateway endpoints are attached to route tables, so associate the egress
  subnets' route table with them too (or let that traffic leave through the NAT).
- **Without `EgressSecurityGroupId`, one group serves both sets of subnets.** It must
  then allow outbound HTTPS to the NAT or proxy destination, and the route table, not
  the security group, is what keeps the other functions from reaching the internet.
- ⚠️ **Deploying `scripts/vpc-endpoints.yaml` narrows `LambdaSecurityGroupId`.** The
  template adds an outbound rule to that group (`LambdaToVpcEndpointsEgress`, a
  standalone `AWS::EC2::SecurityGroupEgress` resource), and CloudFormation removes
  the group's default allow-all outbound rule when it creates that resource: in a
  live test, the stack's own requests revoked the IPv4 and IPv6 allow-all rules one
  second before adding the rule to the endpoints group, and a minimal stack holding
  only one such resource did the same to a new group. Afterwards the group's only
  outbound rule is HTTPS to the endpoints security group, and deleting the endpoints
  stack leaves it with no outbound rule at all. This is why a separate
  `EgressSecurityGroupId` is the configuration to prefer. If you keep one group, add
  an outbound rule for HTTPS to the NAT or proxy destination after deploying the
  endpoints, for example
  `aws ec2 authorize-security-group-egress --group-id <lambda-sg-id> --ip-permissions 'IpProtocol=tcp,FromPort=443,ToPort=443,IpRanges=[{CidrIp=0.0.0.0/0}]'`.
- **Every function is in the VPC, so every function the inventory names moves.**
  `DeployInVPC=true` attaches every function (see
  [Every function runs in the VPC](#every-function-runs-in-the-vpc)), so each function
  in the generated table runs on the egress subnets when `EgressSubnetIds` is set, and
  on the Lambda subnets, without a route to its service, when it is not.
- **Callers named only as shared library code are not attached.** OpenAI models on
  Bedrock (`bedrock-mantle`) are reached by the processing functions through the
  shared Bedrock client, and those stay on `PrivateSubnetIds`; leave such models
  unselected in a VPC without egress.
- **Limit what the egress subnets can reach.** The agent processors are among the
  functions attached, and they run agents over text taken from documents. A NAT
  gateway gives them a route to any host, so prefer a forward proxy or a firewall
  that allows only the hosts in the [endpoint inventory](#endpoint-inventory) that
  your configuration uses, such as the Cognito endpoint of your Region.
- **A forward proxy instead of a NAT gateway** works with the same option: give the
  egress subnets a route to the proxy. The stack has no setting that sets
  `HTTPS_PROXY` on these functions, so a proxy that must be named explicitly, rather
  than reached transparently by routing, is not supported.

Check after deployment that only the egress functions run on the egress subnets:

```bash
aws lambda get-function-configuration --function-name <workflow-tracker-function> \
  --region <region> --query 'VpcConfig.SubnetIds'
# returns the EgressSubnetIds subnets; any other function returns PrivateSubnetIds
```

### Every function runs in the VPC

With `DeployInVPC=true`, every Lambda function of the main stack and of every nested
stack it creates is attached to the VPC: the document processing functions, the API
resolvers behind the Web UI, the knowledge base, workflows and multi-document
discovery functions, the feature platform's main-stack extensions, and the functions
that run only while the stack is created, updated or deleted (the custom resources).
There is no exception list. `scripts/tests/test_every_function_in_vpc.py` fails when a
function is added without a `VpcConfig`, and when one keeps a cfn_nag `W89` or checkov
`CKV_AWS_117` suppression saying it needs no VPC. A Terraform deployment's
custom-resource bridge, the one function the Terraform translator adds, is attached
the same way as the functions around it.

Where each function attaches:

| Function | Subnets | Security group |
|---|---|---|
| The ones listed under [Egress subnets](#egress-subnets-for-the-functions-that-need-a-public-endpoint), when `EgressSubnetIds` is set | `EgressSubnetIds` | `EgressSecurityGroupId`, or `LambdaSecurityGroupId` when it is empty |
| The API resolver functions with `ApiGatewayVisibility=PRIVATE` | `LambdaSubnetIds` | the stack's own `LambdaVpcSecurityGroup` |
| Every other function | `PrivateSubnetIds` | `LambdaSecurityGroupId` |

The extensions you install from the feature catalog (the directories under
`feature-platform/` other than `main-stack-extensions`) are separate stacks with their
own parameters. `DeployInVPC` does not reach them.

Things to know before relying on it:

- **A function in the VPC reaches only what its subnets can reach.** Each one needs the
  endpoints of the services it calls, or a NAT or proxy route. The
  [endpoint inventory](#endpoint-inventory) lists the callers of each service. The
  image bootstrap's endpoints (`ecr.api`, `cloudformation`, `lambda`, `kms` and the S3
  gateway endpoint) are on by default in both endpoint tools. Several of the endpoints
  other deploy-time functions call are optional and off by default, so in a VPC with no
  egress turn on the ones your configuration uses, for example `servicequotas` (the
  capacity view),
  `bedrock-data-automation` (the deploy-time OCR project), and `bedrock-agent` and
  `s3vectors` for the default knowledge base. The `s3vectors` endpoint service was
  confirmed in us-west-2 only. Where it does not exist, the knowledge base cannot be
  created from Lambda subnets without a NAT route (its S3 Vectors function is not one
  `EgressSubnetIds` moves), so set `DocumentKnowledgeBase=DISABLED`.
- **Endpoints are not enough on their own.** The functions in the
  [egress table](#endpoint-inventory) call services no endpoint serves: Cognito (the
  IdP group mapping on every federated sign-in, user management and sync, review
  notifications and the review resolvers, and the deploy-time OAuth URL registration
  when the Web UI is hosted on API Gateway), AWS Marketplace (feature entitlement), and
  the knowledge base's OpenSearch Serverless collection at deploy time. In a VPC whose
  Lambda subnets have no NAT route, set
  [`EgressSubnetIds`](#egress-subnets-for-the-functions-that-need-a-public-endpoint).
- ⚠️ **Updating a stack that already uses `DeployInVPC=true` moves the functions that
  used to run outside the VPC.** If its subnets have no NAT route, check the endpoint
  inventory against the features you use, and set `EgressSubnetIds`, before the
  update. A custom resource whose function cannot reach its service may send no
  response at all, and CloudFormation then waits up to an hour for it before failing
  the update, and can wait again during the rollback.
- **Network-interface permissions.** A function whose role AWS SAM generates gets the
  `AWSLambdaVPCAccessExecutionRole` managed policy from SAM. SAM adds it whenever the
  function has a `VpcConfig`, even one that resolves to nothing, so these roles carry
  it on every stack, also with `DeployInVPC=false`: the EC2 network-interface actions
  (`ec2:CreateNetworkInterface`, `DescribeNetworkInterfaces`, `DescribeSubnets`,
  `DeleteNetworkInterface`, `AssignPrivateIpAddresses`, `UnassignPrivateIpAddresses`)
  on `*`, which a stack outside a VPC never uses. This is accepted: removing it would
  mean giving every function its own role. A function with its own role gets the same
  policy under `!If [DeployInVPC, ...]`, so with `DeployInVPC=false` that role carries
  no network-interface grant.
- **Deleting the stack can take longer.** Lambda shares one network interface per
  subnet and security group among the functions that use them, and CloudFormation can
  wait for Lambda to release it while deleting a function. In a live test in December
  2026 with the workflows stack enabled (131 functions, 16 of them on the egress
  subnets), deleting the stack took 31 minutes. Almost every function was deleted in
  about 6 seconds and the last one on the Lambda subnets in 99 seconds, but the two
  functions left on the egress subnets took 20 and 25 minutes, and they decided the
  total. Why that pair waited so much longer was not established, so treat the figure
  as one measurement, not a bound. Delete the IDP stack, and wait for it to finish,
  before deleting the endpoints stack, the security groups or the subnets: they
  cannot be deleted while an interface Lambda has not released is still in them.
  `idp-cli delete --wait` also waits for those interfaces after the stack is gone, as
  [Network interfaces after a delete](#network-interfaces-after-a-delete) describes.

### Network interfaces after a delete

Lambda gives the functions on the same subnets and security groups one shared network
interface per subnet, and deletes it some time after the last of those functions is
gone, up to 20 minutes later according to the Lambda Developer Guide. It deletes it
with the permissions of the execution role of the function that created it, the one
its description names (`AWS Lambda VPC ENI-<function>`). If that role is gone by then,
the interface is left behind as an orphaned interface: type `interface`, status
`available`. It keeps an address in the subnet and keeps the subnet and the security
group from being deleted, and nothing removes it.

CloudFormation waits for the release only for the function it deletes last on an
interface: in a test in December 2026 it took 20 minutes to delete the image bootstrap
function, the last function of the root stack, until Lambda had deleted both of its
interfaces, and only then deleted its role. Every other function's role goes seconds
after the function. So an interface is left behind when the function that created it
is not the last one to go:

- an update replaced or removed that function while the other functions kept using its
  interface, as an upgrade that replaces the functions does, so the interface is named
  for a function the stack no longer holds; or
- in the delete itself, that function was deleted while another function of the stack
  still used the interface, which can happen on subnets the image bootstrap function
  does not use (`LambdaSubnetIds`, `EgressSubnetIds`).

The template cannot keep the roles long enough itself. CloudFormation has no resource
that waits on delete (`AWS::CloudFormation::WaitCondition` waits only on create), so a
wait would have to be a Lambda-backed custom resource. That function would be in the
VPC too, like every function of the solution, and would use the same interfaces, so
they could not be released until it was deleted, and its role would go with it. A
function outside the VPC is not an option either: an account can require every
function to be in a VPC with the `lambda:VpcIds` condition key.

So `idp-cli delete` removes them once the stack is gone. For a stack with
`DeployInVPC=true` it reads, before the delete, the name of every function the stack
and its nested stacks hold, and from the stacks' events every function an earlier
update replaced or removed. When the delete is waited for (`--wait`, which
`--force-delete-all` implies) and completes, it deletes each interface whose
description names one of those functions exactly once it is `available`, waiting up to
25 minutes while one of them is still attached. This runs last, after the other
cleanups the command makes. It never selects an interface by a name prefix, so another
stack whose name starts with this one's is not touched, and it never detaches one.
After a delete that fails it makes one pass without waiting. This needs
`cloudformation:DescribeStackEvents`, `ec2:DescribeNetworkInterfaces` and
`ec2:DeleteNetworkInterface`; what it cannot do is printed as a warning and does not
change the result of the delete.

For a stack already deleted some other way, from the console, with `idp-cli delete`
without `--wait`, or with a release before 0.7.1, run
[`idp-cli remove-deleted-stack-resources`](idp-cli.md#remove-deleted-stack-resources)
at least 25 minutes after the delete, with `--check-stack-regions` naming the stack's
Region. It applies the same rule to every deleted IDP stack CloudFormation still
answers for (about 90 days after the delete), including an earlier deployment of a
name a live stack holds again: it reads the stack's functions by the stack's id, from
its resources and its nested stacks' and from their events, and
deletes each `available` interface whose description names one of those functions
exactly and whose function no longer exists. It reads the stacks of a Region only when
the Region has such an interface, and lists what it cannot resolve under **Warnings**:
a stack whose functions could not be read, and an orphaned interface that no deleted
IDP stack it can read names. It needs `ec2:DescribeNetworkInterfaces`,
`ec2:DeleteNetworkInterface`, `lambda:GetFunction`,
`cloudformation:ListStackResources` and `cloudformation:DescribeStackEvents`. Run it
with `--dry-run` first.

Three cases are left to you:

- **A stack deleted more than about 90 days ago.** CloudFormation no longer answers for
  it, so `remove-deleted-stack-resources` cannot name its functions and does not
  delete its interfaces. It lists them under **Warnings** only when it reads that
  Region anyway, because another deleted IDP stack there is still answered for;
  otherwise it reports nothing about them, and the commands below are the only route.
- **An interface another deployment's functions also use.** Lambda shares an interface
  among all the functions in the account on the same subnet and security groups, so a
  second deployment on the same `PrivateSubnetIds` and `LambdaSecurityGroupId` uses the
  interfaces the first one's functions created. They stay attached until that
  deployment is deleted too, and are then left behind, because the role that created
  them went with the first deployment. `idp-cli delete` names any that are still
  attached when its wait ends, and `remove-deleted-stack-resources` removes them once
  they are detached, if CloudFormation still answers for the first deployment. Give
  each deployment its own Lambda security group to keep their interfaces apart.
- **A nested stack an update removed long before the delete.** CloudFormation answers
  for a deleted nested stack for about 90 days, so after that the names of its
  functions cannot be read, and an interface named for one of them is not found.
  `idp-cli delete` names each such stack in a warning.

To remove what is left by hand, list the deployment's subnets' orphaned interfaces:

```bash
aws ec2 describe-network-interfaces \
  --filters Name=subnet-id,Values=<subnet-1>,<subnet-2> Name=status,Values=available \
    "Name=description,Values=AWS Lambda VPC ENI-<stack name>-*" \
  --query "NetworkInterfaces[?InterfaceType=='interface'].[NetworkInterfaceId,Description]" \
  --output text
```

Check that the function each description names no longer exists
(`aws lambda get-function --function-name <name>` answers
`ResourceNotFoundException`), because the pattern also matches another stack whose name
starts with this one's, and delete each with
`aws ec2 delete-network-interface --network-interface-id <id>`.

A Terraform deployment mostly avoids this, because its module waits before it deletes
the roles. Two cases there still need the removal above: an interface a nested
module's function created that the root's functions also use, and a deployment last
applied with a module released before 0.7.1. See
[Deleting a deployment whose functions are in a VPC](terraform.md#deleting-a-deployment-whose-functions-are-in-a-vpc).

### Monaco editor (served with the web UI)

The code editor behind six surfaces (Configuration, Pricing, Model limits, the
JSON-schema preview, the page-text editor, and the document viewer's markdown/JSON
pane) is served from the web UI's own origin, like the rest of the UI: the UI build
copies the Monaco editor package into `monaco/<version>/vs/` beside `index.html`,
with the package's `LICENSE` and `ThirdPartyNotices.txt` in `monaco/<version>/`, and
the editor loads from there. So the browser needs no route to a public content
delivery network for it, and the content security policy names no third-party script
or style source. The editor's files are served with
`Cache-Control: public, max-age=31536000, immutable` in both hosting modes, like the
UI's hashed assets: the directory is named after the editor's npm version, whose
contents never change, so a browser loads them once and a UI that moves to another
editor version loads them from a new path.

### WorkSpaces option (testing)

WorkSpaces runs a Windows desktop inside the VPC. Setup notes:

1. Register an AWS Directory Service (Simple AD) with WorkSpaces in the same VPC.
2. WorkSpaces directory: `EnableInternetAccess=true`. Set **before** launching — toggling it later requires rebuild (~25 min).
3. NAT Gateway in a **separate public subnet** (with `0.0.0.0/0 → IGW`). It cannot egress traffic from the same subnet it lives in. Private subnet route table: `0.0.0.0/0 → NAT GW`.
4. The execute-api endpoint (`PrivateDnsEnabled: true`) must be in the WorkSpaces VPC so the `/api/` URL resolves to the endpoint's private IPs.

Cost: WorkSpaces AutoStop bundle ~$7.25/mo + NAT GW ~$0.045/hr active. Tear down after testing.

### AWS Client VPN option (testing — replicates customer corporate VPN)

```bash
# 1) Create PKI (server + client cert/key, CA)
brew install easy-rsa openvpn      # macOS
easyrsa init-pki && easyrsa build-ca nopass
easyrsa --san=DNS:server build-server-full server.idp-vpn nopass
easyrsa build-client-full client.idp-vpn nopass

# 2) Import server cert to ACM in the same region
SERVER_CERT_ARN=$(aws acm import-certificate \
  --certificate fileb://pki/issued/server.idp-vpn.crt \
  --private-key fileb://pki/private/server.idp-vpn.key \
  --certificate-chain fileb://pki/ca.crt \
  --region <region> --query CertificateArn --output text)

# 3) Create Client VPN endpoint (use 172.16.0.0/22 as client CIDR)
CVPN=$(aws ec2 create-client-vpn-endpoint \
  --client-cidr-block 172.16.0.0/22 \
  --server-certificate-arn $SERVER_CERT_ARN \
  --authentication-options "Type=certificate-authentication,MutualAuthentication={ClientRootCertificateChainArn=$SERVER_CERT_ARN}" \
  --connection-log-options Enabled=false \
  --dns-servers 10.1.0.2 \
  --vpc-id <vpc-id> --security-group-ids <lambda-sg> \
  --region <region> --query ClientVpnEndpointId --output text)

# 4) Associate with Lambda subnet, authorize VPC CIDR
aws ec2 associate-client-vpn-target-network --client-vpn-endpoint-id $CVPN \
  --subnet-id <lambda-subnet-id> --region <region>
aws ec2 authorize-client-vpn-ingress --client-vpn-endpoint-id $CVPN \
  --target-network-cidr 10.1.0.0/16 --authorize-all-groups --region <region>

# 5) Download .ovpn config; append <cert> + <key> blocks for the client cert/key; connect:
sudo openvpn --config idp-vpn.ovpn --daemon --log /tmp/openvpn.log
```

Authorize the VPN association-subnet CIDR (e.g. `10.1.3.0/24`) on the execute-api endpoint SG (and the BYO S3 VPCE endpoint SG when `S3PresignedUrlViaVpcEndpoint=true`) — see SG matrix above.

### SSM port forwarding option (testing)

See [Deployment Guide → SSM tunneling](./deployment.md) — applies unchanged. Required only when not using VPN/WorkSpaces.

---

## What gets automatically configured

When `WebUIHosting=APIGateway` and `ApiGatewayVisibility=PRIVATE`:

- **REST API** → deployed as `PRIVATE` with a resource policy pinning access to the
  `ApiGatewayVpcEndpointId` execute-api endpoint; serves both the UI (S3 proxy) and data ops (`POST /op/{field}`)
- **Cognito callback / logout URLs** → the execute-api `/api/` URL, registered post-deploy via the `WebUIClientOAuthUrlsG2` custom resource; plus `CustomDomainUrl` (with and without trailing slash) when set
- **Web UI** → the prebuilt UI (relative asset URLs) is copied into the Web UI bucket by the `WebUIDeployment` custom resource and served from `/api/index.html` (`GET /api` redirects there); the `runtime-config.json` it writes sets `cloudFrontDomain` to the execute-api `/api/` URL by default, or `""` when `CustomDomainUrl` is set (the Web UI then uses `window.location.origin` so both URLs work side by side — see [API Gateway Hosting Guide](./apigateway-hosting.md))
- **Web UI bucket policy** → APIGateway branch restricts reads to the `WebUIProxyRole` (API Gateway S3 proxy)
- **App bucket policies** → `aws:sourceVpce` condition restricts access to the BYO S3 VPCE when `S3PresignedUrlViaVpcEndpoint=true`
- **Lambda functions** → every function is placed in the VPC; the API resolvers use `LambdaSubnetIds` with the stack's `LambdaVpcSecurityGroup`, the others `PrivateSubnetIds` with `LambdaSecurityGroupId`, and the functions that need a public endpoint `EgressSubnetIds` when it is set, the API resolvers among them (see [Every function runs in the VPC](#every-function-runs-in-the-vpc)). `ImageBootstrapFunction` and `WebUIDeployerFunction` (in `PrivateSubnetIds`) run during stack operations (see [Endpoints the stack needs before it is created](#endpoints-the-stack-needs-before-it-is-created))
- **`S3_ENDPOINT_URL` env** injected on presigner Lambdas (only when `S3PresignedUrlViaVpcEndpoint=true` or BYO endpoint override is set):
  - `UploadResolverFunction` (browser presigned POST)
  - `DiscoveryUploadResolverFunction`
  - `TestSetResolverFunction`
  - `ApiHandlerFunction` (jobs API presigner)
  - All API resolver Lambdas via the api-resolvers nested-stack `S3EndpointUrl` parameter
- **Lambda S3 client** uses `signature_version=s3v4` + `addressing_style=virtual` when `S3_ENDPOINT_URL` is set; falls back to default `path` style when unset (global S3)

---

## Private REST API DNS resolution in cross-VPC and hybrid networks

### The problem

When `ApiGatewayVisibility=PRIVATE`, the IDP stack deploys the REST API (Web UI **and** data operations) as a **private** API Gateway API that is **only reachable via the execute-api VPC Interface Endpoint** (`com.amazonaws.<region>.execute-api`). The Web UI's runtime configuration (`runtime-config.json`, written into the Web UI bucket at deployment) names — and the Cognito callback/logout URLs are registered with — the API's **regional** hostname:

```
https://<api-id>.execute-api.<region>.amazonaws.com/api/
```

For the browser to reach the API (and load the SPA the API serves), DNS must resolve this hostname to the **private IP addresses** of the execute-api VPC Interface Endpoint. That endpoint also exposes its own VPCE-specific hostname:

```
<vpce-id>.execute-api.<region>.vpce.amazonaws.com
```

**When does this "just work"?**

If the execute-api VPC endpoint is created **in the same VPC** where the browser's DNS queries are resolved (i.e., the VPC's built-in Route 53 Resolver at `<VPC-CIDR-base>+2`), and `PrivateDnsEnabled: true` is set on that endpoint, then DNS resolution works automatically. `PrivateDnsEnabled: true` makes the regional `execute-api.<region>.amazonaws.com` name resolve to the endpoint's private IPs inside that VPC. This is the case when:

- The user is on a VPN whose DNS server is the VPC's `.2` resolver
- The user is on a WorkSpace or EC2 instance in that VPC
- Lambdas are in the same VPC as the endpoint

This is the happy path assumed by the rest of this runbook — Prereq §2 requires `PrivateDnsEnabled: true` on the execute-api endpoint.

**When does it NOT work?**

`PrivateDnsEnabled` only injects the DNS override into the **VPC that owns the endpoint** (AWS creates a managed Route 53 Private Hosted Zone for `execute-api.<region>.amazonaws.com`, scoped to that VPC). It does NOT propagate across:

- VPC peering connections
- Transit Gateway attachments
- Cross-account VPC associations
- On-premises networks connected via Direct Connect or Site-to-Site VPN (unless DNS is forwarded to the VPC resolver)

This is the **central network account** scenario (Mode B): a networking team manages all VPC endpoints in a shared-services VPC, and the IDP workload VPC connects via Transit Gateway or peering. A browser (on corporate VPN) and the Lambdas (in the workload VPC) cannot resolve `<api-id>.execute-api.<region>.amazonaws.com` because the private DNS override lives only in the endpoint's VPC.

### Why this differs from S3

For S3, the IDP stack solves cross-VPC access by rewriting presigned URLs to use the VPCE-specific DNS name (`bucket.vpce-xxx.s3.<region>.vpce.amazonaws.com`). This works because:

1. The IDP stack controls the presigner Lambda and can inject `S3_ENDPOINT_URL`
2. S3 VPCE DNS names are resolvable from any VPC (they are public DNS names that happen to route to VPCE IPs when resolved from within the VPC)
3. No custom headers are needed — S3 uses the `Host` header that the browser sets naturally from the URL

**The private REST API is harder to redirect at the URL layer** because:

1. The SPA origin is fixed when the stack is deployed (the `/api/` stage path the UI is served under, and `cloudFrontDomain` in its `runtime-config.json`), and the Cognito OAuth callback/logout URLs are registered to the regional `<api-id>.execute-api.<region>.amazonaws.com` origin. Swapping in a VPCE hostname would break the single-origin model and the Cognito redirect URLs.
2. You *can* invoke a private API via the VPCE's own hostname (`<vpce-id>.execute-api.<region>.vpce.amazonaws.com`), but only if the request also carries `Host: <api-id>.execute-api.<region>.amazonaws.com` (or an `x-apigw-api-id: <api-id>` header) so API Gateway can route to the correct private API. A browser sets `Host` from the URL and cannot override it for SPA asset loads and navigations, so this path is impractical for an SPA.

> **Note:** Unlike AWS AppSync (which required an `X-AppSync-Domain`/`Host` header and could not be reached over browser WebSockets), the private REST API needs **no** custom-header workaround on the happy path — the DNS-layer fix below makes the ordinary regional hostname resolve to the endpoint and every request works unchanged. Document status is delivered by REST polling, and chat streaming uses a separate Lambda **Function URL** origin that is direct-to-browser and **not** behind the private API, so streaming is unaffected by this DNS problem.

Therefore, the solution operates at the **DNS layer** — making the standard regional REST API hostname resolve to the correct private IPs regardless of which VPC the client is in.

---

### Solution A: Route 53 Private Hosted Zone (recommended)

This is the AWS-recommended approach for cross-VPC and cross-account private API Gateway access — associate a Route 53 Private Hosted Zone for the API's `execute-api` domain with the VPCs that need to resolve it, pointing at the execute-api Interface VPC Endpoint. It is the direct analogue of the pattern AWS documents for reaching any Interface-VPC-Endpoint-fronted service across VPCs (see [Centralized access to VPC private endpoints](https://docs.aws.amazon.com/whitepapers/latest/building-scalable-secure-multi-vpc-network-infrastructure/centralized-access-to-vpc-private-endpoints.html)).

#### How it works

1. Create an **API-ID-scoped** Route 53 Private Hosted Zone (PHZ) named for the exact regional hostname (`<api-id>.execute-api.<region>.amazonaws.com`)
2. In that zone, create an apex `A`-record **alias** to the execute-api VPC Interface Endpoint (`com.amazonaws.<region>.execute-api`)
3. Associate the PHZ with every VPC that needs to resolve the API hostname (workload VPC, shared-services VPC, etc.)
4. For on-premises/hybrid browsers: set up a Route 53 Resolver Inbound Endpoint and configure the corporate DNS to conditionally forward **only this FQDN** to it

> **Why scope to the API ID instead of the whole `execute-api.<region>.amazonaws.com` domain?** Route 53 resolves the **most specific** matching private hosted zone first. A PHZ named for the exact API hostname overrides DNS for *only this API*; every other private API in the region — yours or another team's — keeps resolving normally. A PHZ created at the regional `execute-api.<region>.amazonaws.com` apex would instead intercept **all** API Gateway DNS in every associated VPC, which can break unrelated applications. The scoped approach below is the least-blast-radius default; see [Important considerations](#important-considerations) for the regional-zone alternative and when it makes sense.

#### When to use

- Central network account manages VPC endpoints in a shared VPC
- Workload VPC connects to shared VPC via Transit Gateway or VPC peering
- On-premises users access the IDP UI via Direct Connect or Site-to-Site VPN
- Multiple VPCs need to reach the same private REST API

#### Prerequisites

- The execute-api VPC Interface Endpoint (`com.amazonaws.<region>.execute-api`) must exist in at least one VPC (the central/shared VPC)
- `PrivateDnsEnabled` should be set to **false** on that endpoint. Enabling it makes AWS create a managed PHZ for the *regional* `execute-api.<region>.amazonaws.com` domain inside the endpoint's VPC, which reintroduces the blanket interception the scoped zone is designed to avoid. The scoped PHZ below replaces its function for this API only. (This differs from the single-VPC happy path in Prereq §2, where `PrivateDnsEnabled: true` is exactly what you want.)
- The VPC endpoint must have a security group allowing inbound HTTPS (443) from the source networks
- The API's resource policy must permit access via this endpoint. When `ApiGatewayVisibility=PRIVATE`, IDP pins the policy to the `ApiGatewayVpcEndpointId` you passed; a second execute-api endpoint in a shared VPC must be the same one, or the policy must be widened to include it.

> **Single hostname, single zone.** Unlike AWS AppSync (which exposed a separate `appsync-realtime-api` WebSocket hostname and therefore needed a second zone), the REST API is a single regional hostname. One scoped PHZ covers the UI and all data operations. Document status is delivered by REST polling over this same hostname; chat streaming uses a separate Lambda **Function URL** origin that is not behind the private API and does not need a zone here.

#### Manual steps (no script)

These steps are performed by the networking team or the person managing Route 53 in the account that owns the VPC endpoint.

**Step 1: Identify the API ID and region**

The IDP stack outputs the application URL (`ApplicationWebURL`), which is the regional `execute-api` URL. Extract the API ID:

```bash
# From the IDP stack outputs:
API_URL=$(aws cloudformation describe-stacks --stack-name IDP-PRIVATE \
  --query 'Stacks[0].Outputs[?OutputKey==`ApplicationWebURL`].OutputValue' \
  --output text --region <region>)
echo $API_URL
# Example: https://abcdef1234.execute-api.us-east-1.amazonaws.com/api/

# Strip scheme + path, then split the hostname:
API_HOST=$(echo $API_URL | sed -E 's#https?://##; s#/.*##')
API_ID=$(echo $API_HOST | cut -d. -f1)
REGION=$(echo $API_HOST | cut -d. -f3)
echo "API_ID=$API_ID  REGION=$REGION"
```

**Step 2: Identify the execute-api VPC Endpoint**

```bash
EXECAPI_VPCE_ID=$(aws ec2 describe-vpc-endpoints \
  --filters "Name=service-name,Values=com.amazonaws.${REGION}.execute-api" \
             "Name=vpc-id,Values=<central-vpc-id>" \
  --query 'VpcEndpoints[0].VpcEndpointId' \
  --output text --region $REGION)
echo $EXECAPI_VPCE_ID
```

**Step 3: Create the API-ID-scoped Private Hosted Zone**

Create a PHZ named for the exact regional hostname. Because the zone name is the full API FQDN, Route 53 overrides DNS for *only this API* — other private APIs in the region are unaffected.

```bash
PHZ_ID=$(aws route53 create-hosted-zone \
  --name "${API_ID}.execute-api.${REGION}.amazonaws.com" \
  --vpc VPCRegion=${REGION},VPCId=<central-vpc-id> \
  --caller-reference "idp-execapi-$(date +%s)" \
  --hosted-zone-config Comment="Private DNS for IDP REST API ${API_ID}",PrivateZone=true \
  --query 'HostedZone.Id' --output text | sed 's|/hostedzone/||')

echo "PHZ_ID=$PHZ_ID"
```

**Step 4: Create an apex alias record in the scoped zone**

The zone gets a single record at its **apex** (the record name equals the zone name) aliased to the execute-api VPC endpoint.

```bash
# Get the VPC endpoint's regional DNS name + its hosted zone ID (the alias target).
# Both values come from the same DnsEntries[0] element so they stay consistent.
VPCE_HZ_ID=$(aws ec2 describe-vpc-endpoints \
  --vpc-endpoint-ids $EXECAPI_VPCE_ID \
  --query 'VpcEndpoints[0].DnsEntries[0].HostedZoneId' \
  --output text --region $REGION)

VPCE_DNS=$(aws ec2 describe-vpc-endpoints \
  --vpc-endpoint-ids $EXECAPI_VPCE_ID \
  --query 'VpcEndpoints[0].DnsEntries[0].DnsName' \
  --output text --region $REGION | sed 's|^\*\.||')
# VPCE_DNS looks like: <vpce-id>.execute-api.<region>.vpce.amazonaws.com

# Apex alias in the scoped zone → execute-api VPC endpoint
# EvaluateTargetHealth is false: a VPC interface endpoint is highly available by
# design and exposes no Route 53-evaluable health signal, so true adds no benefit.
aws route53 change-resource-record-sets --hosted-zone-id $PHZ_ID --change-batch '{
  "Changes": [
    {
      "Action": "UPSERT",
      "ResourceRecordSet": {
        "Name": "'${API_ID}'.execute-api.'${REGION}'.amazonaws.com",
        "Type": "A",
        "AliasTarget": {
          "HostedZoneId": "'${VPCE_HZ_ID}'",
          "DNSName": "'${VPCE_DNS}'",
          "EvaluateTargetHealth": false
        }
      }
    }
  ]
}'
```

**Step 5: Associate the PHZ with the workload VPC**

The zone must be associated with every VPC where DNS queries originate.

If the workload VPC is in the **same account**:

```bash
aws route53 associate-vpc-with-hosted-zone \
  --hosted-zone-id $PHZ_ID \
  --vpc VPCRegion=${REGION},VPCId=<workload-vpc-id>
```

If the workload VPC is in a **different account** (cross-account), run the authorize → associate → cleanup sequence:

```bash
# In the account that owns the PHZ (central/networking account):
aws route53 create-vpc-association-authorization \
  --hosted-zone-id $PHZ_ID \
  --vpc VPCRegion=${REGION},VPCId=<workload-vpc-id-in-other-account>

# In the workload account (use that account's credentials/profile):
aws route53 associate-vpc-with-hosted-zone \
  --hosted-zone-id $PHZ_ID \
  --vpc VPCRegion=${REGION},VPCId=<workload-vpc-id-in-other-account>

# Back in the PHZ-owner account (cleanup — recommended):
aws route53 delete-vpc-association-authorization \
  --hosted-zone-id $PHZ_ID \
  --vpc VPCRegion=${REGION},VPCId=<workload-vpc-id-in-other-account>
```

**Step 6 (hybrid/on-prem only): Route 53 Resolver Inbound Endpoint**

If users access the IDP UI from on-premises (via Direct Connect or VPN) and their DNS does not use the VPC's `.2` resolver, you need a Route 53 Resolver Inbound Endpoint:

```bash
# Create resolver inbound endpoint in the VPC associated with the scoped PHZ
RESOLVER_EP=$(aws route53resolver create-resolver-endpoint \
  --creator-request-id "idp-execapi-inbound-$(date +%s)" \
  --name "idp-execapi-inbound" \
  --security-group-ids <sg-allowing-dns-from-onprem> \
  --direction INBOUND \
  --ip-addresses SubnetId=<subnet-1> SubnetId=<subnet-2> \
  --region $REGION \
  --query 'ResolverEndpoint.Id' --output text)

# Get the resolver endpoint IPs
aws route53resolver list-resolver-endpoint-ip-addresses \
  --resolver-endpoint-id $RESOLVER_EP --region $REGION \
  --query 'IpAddresses[].Ip' --output text
```

Then configure your on-premises DNS server (Active Directory, BIND, Unbound, etc.) to **conditionally forward** the **API-specific FQDN** to the resolver endpoint IPs:

- `<api-id>.execute-api.<region>.amazonaws.com`

Scoping the forwarder to this exact name (rather than the regional `execute-api.<region>.amazonaws.com` parent) keeps on-premises resolution of every other API Gateway API on its normal public path. Windows DNS, BIND, and Unbound all support conditional forwarding keyed to a full FQDN.

> **Note**: If your DNS appliance can only forward at a broader suffix, you may forward `execute-api.<region>.amazonaws.com` instead. The blast radius stays contained on the AWS side — the scoped PHZ only answers for this API's hostname, so any other execute-api name forwarded in still resolves via public DNS through the VPC resolver.

> **Note**: If you already have a Route 53 Resolver Inbound Endpoint for other AWS services (e.g., S3, STS), you can reuse it. Just add the API FQDN to your on-premises conditional forwarder configuration.

#### Verification

From a machine using the VPC DNS (or the forwarded DNS path):

```bash
# Should resolve to private IPs (10.x.x.x or 172.x.x.x) of the VPC endpoint ENIs
nslookup ${API_ID}.execute-api.${REGION}.amazonaws.com

# Scoping check — a DIFFERENT private API must still resolve to PUBLIC IPs,
# proving the scoped zone did not capture the whole regional domain:
nslookup some-other-api-id.execute-api.${REGION}.amazonaws.com
# Expect: public API Gateway IPs (not the VPC endpoint ENIs)
```

From the browser (DevTools → Network tab):
- Requests to `<api-id>.execute-api.<region>.amazonaws.com/api/` should succeed (SPA assets load, `POST /op/{field}` data operations return)
- The response should carry the execute-api endpoint id in the `x-amzn-vpce-id` header
- Document status updates should appear as the UI polls, without manual page reload

#### Important considerations

| Consideration | Detail |
|---------------|--------|
| **Scoped zone does not affect other APIs** | Because the PHZ is named for the exact API FQDN, Route 53's most-specific-match means the zone overrides DNS for **only this API**. Other API Gateway APIs in the region (public or private, yours or another team's) keep resolving through normal public DNS. This is the key advantage over a regional-domain PHZ. |
| **One zone per private API** | Each `ApiGatewayVisibility=PRIVATE` API needs its own scoped zone (`<api-id>.execute-api.<region>.amazonaws.com`). Deploying multiple private IDP stacks in the same region simply means another scoped zone per stack — there is no shared zone to maintain and no record-enumeration burden. |
| **Regional-zone alternative** | If you genuinely want a single PHZ to cover **every** private API in a VPC, you can instead create one PHZ at the regional apex `execute-api.<region>.amazonaws.com` and add an alias record per API ID inside it. This is simpler to reason about for a fleet of private APIs, but it **intercepts all API Gateway DNS** in associated VPCs — any private API you do not add a record for will fail to resolve, and any public API in those VPCs breaks. Use it only when every execute-api consumer in those VPCs is private and accounted for. |
| **Endpoint in multiple AZs** | Deploy the execute-api VPC endpoint in at least 2 AZs for high availability. The alias record automatically load-balances across all endpoint ENIs. |
| **PrivateDnsEnabled conflict** | If `PrivateDnsEnabled=true` is set on the execute-api VPC endpoint, AWS creates a managed PHZ for the regional `execute-api.<region>.amazonaws.com` domain in the endpoint's VPC. For VPCs associated with both that managed zone and your scoped zone, the scoped zone wins (most-specific match) — but to avoid confusion and unintended blanket interception, set `PrivateDnsEnabled=false` when using the PHZ approach for cross-VPC access. |
| **No IDP stack changes required** | This is purely a DNS/networking configuration. The IDP stack and frontend code work unchanged — the browser calls the same regional hostname it was built with. |

---

### Summary: which approach to choose

| Scenario | Recommended approach |
|----------|---------------------|
| Single VPC — endpoint in same VPC as browser/Lambdas | No action needed. `PrivateDnsEnabled=true` on the execute-api endpoint handles everything. |
| Cross-VPC (Transit Gateway / peering) — same account | Scoped PHZ associated with every VPC that resolves the API |
| Cross-account — central networking account owns endpoints | Scoped PHZ with cross-account VPC association |
| Hybrid (on-premises browsers via DC/VPN) | Scoped PHZ + Route 53 Resolver Inbound Endpoint + corporate DNS conditional forwarder (scoped to the API FQDN) |

---

## Optional: custom (vanity) domain for the Web UI

By default the UI is reached at the regional execute-api `/api/` URL (the `ApplicationWebURL`
output). You can front it with a vanity hostname (e.g. `https://idp.example.gov`) that resolves
only inside the VPC. This is **optional** and — unlike the former ALB hosting — it uses the
**API Gateway private custom domain** feature. The IDP stack does **not** create the domain,
DNS, or routing; you provision those with the steps below and tell IDP about the hostname via
the `CustomDomainUrl` parameter.

### What changed from ALB hosting

| | v0.5.x (ALB) | v0.6.x (private API Gateway) |
|---|---|---|
| UI served at | root path `/` on an internal ALB | the `/api` **stage path** on the private REST API |
| TLS certificate | on the ALB HTTPS listener (`ALBCertificateArn`) | ACM cert on an API Gateway **private** custom domain name |
| DNS target | alias/CNAME to the internal ALB DNS | Route 53 PHZ **A-alias to the execute-api VPCE DNS name** |
| Extra resources | none | private domain name + **domain name access association** + base path mapping + a domain resource policy |
| OAuth origin | matched root — "just worked" | app under `/api`, OAuth returns to root — see the base-path note below |

The `ALB*` parameters (`ALBVpcId`, `ALBSubnetIds`, `ALBCertificateArn`, `ALBScheme`,
`ALBAllowedCIDRs`) were **removed** in v0.6.

### What `CustomDomainUrl` does (and does not) do

- **Does**: adds `https://idp.example.gov` (with and without a trailing slash) to the Cognito
  App Client callback/logout URLs; adds it to every browser-accessed S3 bucket's CORS origins;
  sets `cloudFrontDomain` to `""` in the UI's `runtime-config.json`, so the SPA's OAuth
  `redirectSignIn`/`redirectSignOut` use `window.location.origin` (see `src/ui/src/aws-exports.js`).
- **Does not**: create the ACM certificate, the API Gateway custom domain name, the base path
  mapping, the domain name access association, or any DNS record.

Value format: **host only** — `https://<host>` with no path or trailing slash (e.g.
`https://idp.example.gov`). Enforced by the parameter's `AllowedPattern`.

### Required AWS resources

1. **ACM certificate** in this region covering the hostname. Private custom domains support
   **RSA-2048** or **ECDSA P-256/P-384** certificates only, and enforce **TLS 1.2**.
2. **API Gateway private custom domain name** — `EndpointConfiguration.Types=[PRIVATE]`,
   routing mode "API mappings only", with the ACM cert and a **resource policy** allowing
   `execute-api:Invoke` only from your execute-api VPC endpoint. (This is a *separate* policy
   from the private API's own resource policy — both must permit the endpoint.)
3. **Base path mapping(s)** from the custom domain to the IDP REST API + the `api` stage (see
   the base-path note below).
4. **Domain name access association** between the private custom domain and your execute-api
   VPC endpoint (the `ApiGatewayVpcEndpointId`). Takes ~15 minutes to become ready.
5. **Route 53 private hosted zone** for the hostname, associated to the VPC, with an
   **A-record (Alias)** to the execute-api VPCE DNS name (add an AAAA alias for dualstack
   endpoints).

> Multi-level base path mappings (e.g. `/team/app`) are not supported for private custom
> domains; single-level base paths (empty or `api`) are fine.

### The `/api` base-path consideration (read before mapping)

The v6 SPA is built with relative asset URLs and served from `/api/index.html`, so its assets are fetched under `/api/`
(this matches the `api` stage on the raw execute-api URL). But with a custom domain the OAuth
redirect is the **domain root** — `window.location.origin + '/'` → `https://idp.example.gov/` —
because `window.location.origin` never includes a path. That interaction drives the base path
mapping:

- A single mapping with base path **`api`** (app at `https://idp.example.gov/api/`) loads the
  SPA and its assets, **but OAuth returns to `https://idp.example.gov/` (root), which that
  mapping does not serve → `Forbidden`.**
- A single **empty** base path mapping answers the OAuth return at the root, with the stage
  root's redirect to `/api/index.html`, **but that redirect and the SPA's `/api/...` requests
  then fail to resolve.**

To satisfy both, create **two base path mappings to the same `api` stage**:

| Base path | Serves |
|---|---|
| *(empty)* | `https://idp.example.gov/`, the OAuth redirect target, which redirects to `/api/index.html` with the query string kept |
| `api` | the SPA (`index.html`, its assets and `runtime-config.json`) at `https://idp.example.gov/api/...` **and the data transport** `POST /api/op/{field}` |

> The `api` mapping is **load-bearing for data operations**, not only for assets: the UI's
> API base (`apiBaseUrl` in its `runtime-config.json`) is `https://idp.example.gov/api` (see below). A deployment that maps only the root
> will load the SPA and then 404 every `/op/{field}` call. Verify both mappings with
> `aws apigateway get-base-path-mappings --domain-name <host>` — you should see one entry with
> `basePath: "(none)"` and one with `basePath: "api"`, both on stage `api`.

`apiBaseUrl` in the UI's `runtime-config.json` is written as **`https://idp.example.gov/api`** whenever `CustomDomainUrl` is
set under APIGateway hosting, so backend data operations (`POST /op/{field}`) travel to the same
origin the browser is on and resolve through the `api` base-path mapping. This is required, not
cosmetic: the raw `<api-id>.execute-api.<region>.amazonaws.com` hostname usually does **not**
resolve for a client outside the VPC that owns the execute-api endpoint, so a UI configured with
it loads the SPA shell from the vanity domain and then fails every data call — Test Studio's
`getTestSets`, document lists, everything — while looking like a backend outage.

Consequence: once `CustomDomainUrl` is set, **access the app via the vanity domain only**. The
raw execute-api URL will serve the shell but its data calls now target the vanity host (which
is the intended single-origin model — the same conclusion the troubleshooting table below
already reaches for OAuth).

Under **CloudFront** hosting the API base stays the execute-api URL: the distribution has one S3
origin and no `/api` behaviour, so a custom domain in front of it cannot route to the API.

> **Validate in a non-production deployment first.** Confirm the full login round-trip *and*
> that the SPA loads and routes correctly through the vanity domain before requesting any
> production DNS change. If a clean single-mapping experience is required, the alternative is
> CloudFront hosting (which serves the UI from the root of its own origin) — but CloudFront is public-facing and
> is generally not used in strict private-network deployments.

### Implementation steps

```bash
REGION=us-east-1
HOST=idp.example.gov
API_ID=<your-rest-api-id>            # from ApplicationWebURL
EXECAPI_VPCE_ID=<execute-api-vpce>   # the ApiGatewayVpcEndpointId

# 1) ACM certificate for the hostname (request + validate, or import). Capture the ARN:
CERT_ARN=<acm-cert-arn>

# 2) Resource policy allowing only your execute-api VPCE (save as domain-policy.json):
cat > domain-policy.json <<EOF
{ "Version":"2012-10-17","Statement":[
  {"Effect":"Allow","Principal":"*","Action":"execute-api:Invoke","Resource":["execute-api:/*"]},
  {"Effect":"Deny","Principal":"*","Action":"execute-api:Invoke","Resource":["execute-api:/*"],
   "Condition":{"StringNotEquals":{"aws:SourceVpce":"$EXECAPI_VPCE_ID"}}}
]}
EOF

# 3) Create the PRIVATE custom domain name:
DN_ID=$(aws apigateway create-domain-name \
  --domain-name "$HOST" \
  --certificate-arn "$CERT_ARN" \
  --security-policy TLS_1_2 \
  --endpoint-configuration '{"types":["PRIVATE"]}' \
  --policy file://domain-policy.json \
  --region $REGION --query domainNameId --output text)

# 4) Base path mappings → the "api" stage (empty + api, per the base-path note):
aws apigateway create-base-path-mapping --domain-name "$HOST" --domain-name-id $DN_ID \
  --rest-api-id $API_ID --stage api --region $REGION                      # empty base path
aws apigateway create-base-path-mapping --domain-name "$HOST" --domain-name-id $DN_ID \
  --rest-api-id $API_ID --stage api --base-path api --region $REGION      # /api

# 5) Associate the domain with the execute-api VPC endpoint:
aws apigateway create-domain-name-access-association \
  --domain-name-arn arn:aws:apigateway:$REGION:<account-id>:/domainnames/$HOST+$DN_ID \
  --access-association-source $EXECAPI_VPCE_ID \
  --access-association-source-type VPCE --region $REGION

# 6) Route 53 private hosted zone + A-alias to the execute-api VPCE DNS name
#    (same alias mechanics as "Solution A" above — reuse VPCE_DNS / VPCE_HZ_ID there).
```

> **GovCloud / non-standard partitions:** the `--domain-name-arn` above uses the
> `arn:aws:` partition. In AWS GovCloud (US) use `arn:aws-us-gov:` (and in China
> `arn:aws-cn:`); substitute the partition that matches your deployment account.

### DNS target for your DNS team

The vanity hostname must ultimately resolve to the **execute-api VPC endpoint's regional DNS
name**:

```
vpce-XXXXXXXXXXXX.execute-api.<region>.vpce.amazonaws.com
```

Recommended: a **Route 53 private hosted zone** for the hostname with an **A-record, Alias=ON**
targeting that VPCE DNS name (and an AAAA alias for dualstack endpoints). If the record must
live in enterprise DNS instead, a **CNAME** to the same VPCE DNS name works — but because the
execute-api endpoint has `PrivateDnsEnabled: true`, a plain CNAME can fail to resolve inside the
VPC that hosts the private API; the Route 53 private-hosted-zone A-alias avoids that interaction.

### After the domain is live

1. Set `CustomDomainUrl=https://idp.example.gov` on the stack (the update rewrites the UI's
   `runtime-config.json`, which switches the OAuth origin to the domain).
2. Confirm the Cognito App Client callback/logout lists include the domain (added automatically
   when the parameter is set).
3. Access the app **only via the vanity domain** — not the raw execute-api `/api/` URL. With a
   custom domain configured, that raw URL will not complete OAuth (its origin has no `/api/`).
4. **Okta/SAML is unchanged**: the IdP still posts its assertion to the Cognito hosted-UI
   `/saml2/idpresponse` endpoint; only the app-facing origin changes.

---

## Troubleshooting

| Issue | Resolution |
|-------|-----------|
| `ModuleNotFoundError: No module named 'boto3'` | Use venv Python. `make setup && source .venv/bin/activate` then retry. |
| `npm error engine Unsupported engine` | Node.js 26+ required. `brew install node@26 && export PATH="/opt/homebrew/opt/node@26/bin:$PATH"` |
| Stack fails with `conflicting DNS domain` | A VPC endpoint already exists for that service. Re-run `deploy-vpc-endpoints.py` — it auto-detects and skips existing ones. |
| **Browser upload fails: `ERR_NAME_NOT_RESOLVED` on `bucket.vpce-...vpce.amazonaws.com`** | (a) Browser is not on the VPN — VPCE host is VPC-DNS-only. (b) Mode B: `S3VpcEndpointDnsNameOverride` was set without the AWS-assigned random suffix. Re-deploy with the full DNS from `aws ec2 describe-vpc-endpoints ... DnsEntries[0].DnsName` minus the `*.` prefix. |
| **Browser upload fails: `Failed to fetch` / connect timeout** | (a) S3 VPCE endpoint SG missing ingress for VPN NAT-subnet CIDR (see SG matrix). (b) VPN association subnet differs from S3 VPCE subnets — return path is fine if SG has the NAT CIDR. |
| **Backend processing fails with `ConnectTimeoutError` on an AWS service endpoint** | Shared endpoint SG (`scripts/vpc-endpoints.yaml`) does not allow ingress from this stack's Lambda SG. Re-run `deploy-vpc-endpoints.py`, or add ingress 443 from the Lambda SG manually. Common when reusing a shared endpoint SG across stacks. |
| **`ConfigurationCopyFunction` times out (5 min) during stack create** | Shared service-endpoint SG (`scripts/vpc-endpoints.yaml`) missing ingress from the Lambda SG, so the function can't reach S3/DynamoDB. Confirm `LambdaSecurityGroupId` is passed and re-run `deploy-vpc-endpoints.py`. Manual unblock: `aws ec2 authorize-security-group-ingress --group-id <endpoint-sg> --protocol tcp --port 443 --source-group <lambda-sg>`. |
| **`DashboardMerger` custom resource times out** | Missing `monitoring` (CloudWatch) Interface VPCE. Re-run `deploy-vpc-endpoints.py` — script now includes it. |
| **OCR Lambda times out / Textract calls hang** | Missing `textract` VPC endpoint. Re-run `deploy-vpc-endpoints.py`. |
| **BDA Lambda fails STS `AssumeRole`** | Missing `sts` VPC endpoint. Re-run `deploy-vpc-endpoints.py`. |
| **403 Forbidden loading the UI** | WAF is enabled and your client IP is not in `WAFAllowedIPv4Ranges`, or (PRIVATE mode) the request did not arrive via the `ApiGatewayVpcEndpointId` execute-api endpoint the API resource policy pins to. |
| **UI unreachable in PRIVATE mode** | The execute-api endpoint's private DNS is off, or its SG blocks your client. Confirm `PrivateDnsEnabled: true` and 443 ingress from your source network. |
| **UI assets 403 or 404, blank page** | Open the UI at `/api/` or `/api/index.html` (`GET /api` redirects there). Asset URLs in `index.html` are relative (`./assets/...`) and resolve under `/api/` only from those URLs. |
| **Login hangs on `cognito-idp.amazonaws.com` (browser inside VPC)** | No VPCE for Cognito IDP. Browser needs internet egress: NAT GW in a public subnet + private route `0.0.0.0/0 → NAT GW`. End-user browsers on VPN don't need this. |
| **`ImageBootstrapPreflight` or `ImageBootstrap` times out** | The image bootstrap runs in the VPC and cannot reach S3, `ecr.api`, `cloudformation`, `lambda`, DynamoDB (on an update) or, with `CustomerManagedKmsKeyArn` set, `kms`. Create the missing endpoints (for example with `scripts/create_vpc_endpoints.sh`), or add a NAT route, then retry the deployment. See [Endpoints the stack needs before it is created](#endpoints-the-stack-needs-before-it-is-created). |
| **`ImageBootstrap` or `WebUIDeployment` fails: `AccessDenied` / `kms:Decrypt`** | Artifact bucket is KMS-encrypted but `ArtifactsBucketKmsKeyArn` was not passed. Redeploy with the key ARN. |
| **`UpdateDefaultConfigG2` custom resource fails: `NoSuchKey`** | Same as above — `ConfigurationCopyFunction` silently skipped due to missing `kms:Decrypt`. Pass `ArtifactsBucketKmsKeyArn`. |
| **Mode B: change-set fails with `S3VpcEndpointDnsNameOverride is required when S3VpcEndpointIdOverride is set`** | Working as intended. Both override params must be supplied together. Set both, or clear both to use Mode A. |
| **Browser UI/API fails: `ERR_NAME_NOT_RESOLVED` on `<api-id>.execute-api.<region>.amazonaws.com`** | Browser cannot resolve the regional REST API hostname. In cross-VPC/hybrid deployments, the execute-api VPC endpoint's `PrivateDnsEnabled` only works within the VPC that owns the endpoint. See "Private REST API DNS resolution" section above — create the API-ID-scoped Route 53 PHZ (`<api-id>.execute-api.<region>.amazonaws.com`), add an apex alias to the execute-api endpoint, and associate it with the VPC where DNS queries originate. |
| **UI loads but data operations (`POST /op/{field}`) fail / time out** | (a) The execute-api endpoint SG is missing ingress 443 from the browser's source network (see SG matrix). (b) The API resource policy pins access to a different `ApiGatewayVpcEndpointId` than the endpoint the request arrived through. Confirm the request carries the pinned endpoint id in `x-amzn-vpce-id`. |
| **`nslookup` resolves the API to public IPs (not VPC endpoint IPs)** | The scoped PHZ is not associated with the VPC where the DNS query runs, or `PrivateDnsEnabled` interference. Verify the association: `aws route53 get-hosted-zone --id <phz-id>` → check the `VPCs` list. |
| **Custom domain: `Forbidden` after login (redirect lands on the domain root)** | The custom domain has only a base-path=`api` mapping, so the OAuth return to `https://<host>/` (root) isn't served. Add the **empty** base path mapping to the `api` stage as well (see "The `/api` base-path consideration"). |
| **Custom domain: shell loads at root but assets 404 under `/api/`** | The **`api`** base path mapping is missing. Add it (in addition to the empty mapping) so `https://<host>/api/...` resolves the SPA assets. |
| **Custom domain: OAuth returns to root but raw execute-api `/api/` URL now fails** | Expected once `CustomDomainUrl` is set — the SPA uses `window.location.origin` (root), which the raw execute-api host has no `/api/` for. Access the app via the vanity domain only. |
| **Custom domain doesn't resolve inside the VPC** | A plain CNAME plus `PrivateDnsEnabled: true` on the execute-api endpoint can fail to resolve within the endpoint's VPC. Use a Route 53 **private hosted zone** with an **A-alias** to the VPCE DNS name instead. |
| **Test Studio: `POST .../op/getTestSets 504` (empty body), other pages fine** | A resolver's own S3 calls were aimed at the S3 **interface VPC endpoint** hostname from a Lambda that is not VPC-attached, so they hang on unroutable private addresses until API Gateway abandons the integration at 29s. Fixed in the accelerator by splitting the presign client (keeps `S3_ENDPOINT_URL`) from the data-plane client (never uses it) in `test_set_resolver` and `upload_resolver`. If you see it on an older build, confirm with `aws lambda get-function-configuration --function-name <stack>-…TestSetResolver… --query '{s3:Environment.Variables.S3_ENDPOINT_URL, vpc:VpcConfig.SubnetIds}'` — an endpoint set with no subnets is the signature — and check the resolver log group for `Task timed out` with no `Returning N test sets` line. Since the same release the dispatcher answers this class of failure with a 504 that *names* the field instead of a bodiless one. |
| **A data operation returns 504 `{"errorType":"Timeout"}`** | The named field took longer than the 29s REST API integration ceiling. That ceiling is not raisable without an account quota increase, so the operation needs to become a start/poll pair rather than a longer timeout. Check the named resolver's log group for what it was waiting on. |

---

## Verification checklist (post-deploy)

- [ ] Stack status `CREATE_COMPLETE`
- [ ] `ApplicationWebURL` output is the execute-api `/api/` URL and loads the UI from inside the VPC
- [ ] (Mode B only) `S3_ENDPOINT_URL` env on `UploadResolverFunction` is `https://bucket.vpce-<id>-<random>.s3.<region>.vpce.amazonaws.com` — it is consumed **only** for presigned URLs handed to the browser; the resolvers' own S3 calls deliberately use the regular S3 endpoint (see the 504 row above)
- [ ] (Custom domain only) the UI's API base is the vanity domain: `aws s3 cp s3://<WebUIBucket>/runtime-config.json -` shows an `apiBaseUrl` of `https://<your-host>/api`, not the execute-api host
- [ ] Lambda subnet route table has no `0.0.0.0/0` route (fully air-gapped) — or the expected NAT route for Mode A uploads
- [ ] Browser DevTools → request to the `/api/` origin succeeds (execute-api endpoint id in `x-amzn-vpce-id`)
- [ ] Login succeeds and live document status updates appear
- [ ] Document upload + processing pipeline completes end-to-end

---

## References

- API Gateway hosting guide — [API Gateway Hosting](./apigateway-hosting.md) (private REST API, WebUI S3 proxy, execute-api endpoint)
- API resolvers stack template — `nested/api-resolvers/template.yaml` (private REST API, WebUI S3 proxy integration, execute-api endpoint wiring)
- VPC endpoints template — `scripts/vpc-endpoints.yaml`; the services it offers are listed in `scripts/vpc_endpoint_inventory.yaml`
- Test VPC template — `scripts/sdlc/apigw-hosting-test-vpc.yaml` (NAT egress + execute-api endpoint)
- Lambda S3 client pattern — `nested/api-resolvers/src/lambda/upload_resolver/index.py`, `src/lambda/api_handler/index.py`
- AWS docs: [Create a private REST API in API Gateway](https://docs.aws.amazon.com/apigateway/latest/developerguide/apigateway-private-apis.html) (private API, execute-api VPC endpoint, resource policy)
- AWS docs: [Custom domain names for private APIs](https://docs.aws.amazon.com/apigateway/latest/developerguide/apigateway-private-custom-domains.html) and the [private custom domain tutorial](https://docs.aws.amazon.com/apigateway/latest/developerguide/apigateway-private-custom-domains-tutorial.html) (private domain name, domain name access association, base path mapping, Route 53 A-alias to the VPCE)
- AWS docs: [Centralized access to VPC private endpoints](https://docs.aws.amazon.com/whitepapers/latest/building-scalable-secure-multi-vpc-network-infrastructure/centralized-access-to-vpc-private-endpoints.html) (Route 53 PHZ pattern for cross-VPC/cross-account/hybrid access to Interface VPC Endpoints)
