# Threat Model — Executive Summary

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 3.8 |
| **Last Updated** | 2026-12-29 |
| **Applies to release** | v0.7.1 |
| **Classification** | Internal |
| **System** | GenAI Intelligent Document Processing (IDP) Accelerator |

## 1. Purpose

This document provides an executive-level summary of the threat model for the GenAI IDP Accelerator, a serverless intelligent document processing solution deployed on AWS. The threat model identifies security risks across the system's architecture, features, and integrations, and documents the controls in place to mitigate them.

## 2. System Summary

The GenAI IDP Accelerator automates document processing using generative AI. It processes documents through a configurable pipeline (OCR → Classification → Extraction → Assessment → Validation → Evaluation) with two processing modes:

- **Pipeline Mode**: Amazon Textract + Amazon Bedrock foundation models
- **Blueprint Mode** (formerly BDA mode): Amazon Bedrock Data Automation or Amazon Textract Insights (integrated processing)

The system includes a web UI, multi-agent AI assistant, SDK/CLI for automation, human-in-the-loop review, extensibility via Lambda hooks and MCP integrations, comprehensive analytics/reporting, an off-by-default section search that stores embeddings of each section's page images and that the Analytics agent queries within the caller's configuration-profile scope, and — as an off-by-default preview — Workflows, which compile customer-authored definitions and DMN rule sets into Step Functions state machines reachable through a Cognito route and a SigV4-only IAM API.

From v0.7.0 every Lambda function is an arm64 container image built when the release
is published, and a deployed stack builds nothing: the stack copies the release's
images from the artifacts bucket into its own ECR repository, pinned by digest, and
deploys the prebuilt web UI. An in-place upgrade runs an upgrade neutraliser that keeps
the previous release's custom resources from deleting state. Extensions read the host's
values from Parameter Store, and on a Terraform deployment install as Terraform modules
that the operator applies with the operator's own credentials. `idp-cli` and the SDK locate a
deployment from the same Parameter Store values when it publishes them, so they need
no CloudFormation stack to read.

### Key Metrics

| Metric | Value |
|--------|-------|
| **AWS Services Used** | 15+ (Bedrock incl. Data Automation/AgentCore, Textract incl. Textract Insights, Lambda, ECR, Step Functions, DynamoDB, S3, **API Gateway**, Cognito, Athena, Glue, OpenSearch, CloudFront, WAF, SQS, EventBridge, CloudWatch, Systems Manager Parameter Store) |
| **Lambda Functions** | 140+, all container images except the inline image bootstrap |
| **DynamoDB Tables** | 17 across the parent and nested stacks (20 with Workflows enabled) |
| **S3 Buckets** | 13 (Workflows adds none from v0.7.0); `SectionVectorSearch=ENABLED` adds an S3 Vectors bucket and index for section search |
| **UI API operations** | 249 declared on the single `POST /op/{field}` route, 42 of them the Workflow API's and routable only with Workflows enabled |
| **Processing Modes** | 2 (Pipeline, BDA) |
| **RBAC Roles** | 5 (Admin, Author, Reviewer, Annotator, Viewer), plus the `PiiRevealer` capability group and a separate M2M OAuth realm for the Jobs API |
| **UI hosting modes** | 2 (CloudFront, API Gateway S3 proxy) |

## 3. Threat Model Results

### 3.1 Threats Identified

| Category | Count |
|----------|-------|
| **Total threats identified** | **141** |
| Critical risk (score 8-9) | 8 |
| High risk (score 6-7) | 35 |
| Medium risk (score 3-5) | 73 |
| Low risk (score 1-2) | 25 |

### 3.2 STRIDE Distribution

| STRIDE Category | Count | Key Concern |
|----------------|-------|-------------|
| **Tampering** | 61 | Prompt injection, configuration manipulation, data/ground-truth poisoning, reviewer-controlled output, routing that decides what is reviewed |
| **Information Disclosure** | 59 | Data exfiltration via extensibility points, object-read scoping, review metadata, token/credential exposure, Terraform state kept on local disk |
| **Elevation of Privilege** | 50 | RBAC bypass, hook/feature privilege escalation, deployment-role breadth, per-object authorization that is opt-in per resolver, parser exploits |
| **Denial of Service** | 26 | Resource exhaustion, cost escalation, redaction loops, service dependency |
| **Spoofing** | 19 | Token theft, caller-identity spoofing, credential compromise |
| **Repudiation** | 9 | Insufficient audit trail, BDA opacity, review history that is not tamper-evident |

> Counts sum to more than 141 because a threat may carry multiple STRIDE categories.

### 3.3 Mitigation Status

| Status | Count | Percentage |
|--------|-------|------------|
| **Mitigated** | 63 | 45% |
| **Partially Mitigated** | 74 | 52% |
| **Open** (real gap, needs work) | **0** | **0%** |
| **Accepted** | 4 | 3% |

No threat is **Open** at this release. JOB.T02 (the Jobs API sits outside the
automated group and scope harness) is Partially Mitigated: its stack test now calls
the API and asserts that a request with no token is refused, and the per-scope and
cross-client cases remain untested. CHAT.T03 and CHAT.T06 are Mitigated: the chat streaming
Function URL verifies the caller's Cognito ID token, applies the RBAC group checks
from it, and binds each chat session and its memory to the verified `sub`. UI.T07 (no CSP in
API-Gateway/GovCloud hosting mode) was closed in v0.6.x, and UI.T06 is now
**Partially Mitigated**: the browser's Identity Pool role grants no S3, so every
document read is an API call behind a group floor, a fail-closed bucket allow-list
and a per-document configuration-profile check — what remains is that the product
records no document owner, so a caller whose profile scope is unset reads any
document through the resolver. The remaining JOB.T02 work is a test change; see
[risk-matrix §5](../risk-assessment/risk-matrix.md#5-recommendations).

**Status of the recently merged fixes.** Their effect differs per threat, so each
is stated rather than grouped. **Closed, and the threat with it:** #919, so `onError:
fail` is terminal at all seven hook points (HOOK.T07, Mitigated). **Closed, threat
kept Partially Mitigated:** #928, so the API dispatcher denies by default (AUTH.T16
remains Partially Mitigated on the remaining 403-mapping fallback), and #927, which
confines the deployment service role's IAM writes and `iam:PassRole` to names
starting with the stack-name prefix and requires every role it creates to carry a
permissions boundary; the role's service wildcards stay broad by design, so SDK.T05
is Partially Mitigated at score 3. **Closed, and the threats with it:** CHAT.T03 and
CHAT.T06, by the chat streaming endpoint verifying the caller's Cognito ID token and
recording an owner per chat session; see
[companion-chat CHAT.T06](../feature-threats/companion-chat.md#chatt06-client-supplied-caller-identity-on-the-agent-streaming-route).
#921 (consistent log redaction, AUTH.T15) is likewise closed without changing that
threat's status. The status columns in this model deliberately do not credit an unmerged fix, because a
threat model that counts intentions as controls is worse than one that is merely
out of date.

## 4. Key Risk Areas

### 4.1 Prompt Injection (Highest Impact)

Prompt injection remains the top threat vector across document processing (PM.T01), chat interactions (CHAT.T01), knowledge base retrieval (KB.T02), and discovery (RPT.T05). The system processes untrusted document content through LLM prompts, creating inherent injection risk. PM.T01 is Partially Mitigated: the optional Bedrock Guardrail is not applied to the Classification, OCR or Assessment functions, and human review of low-confidence values is the backstop.

**Mitigations**: Prompt engineering with guardrails, input/output tagging, Bedrock Guardrails, output schema validation, evaluation framework for accuracy monitoring, human review for critical documents.

### 4.2 Data Exfiltration via Extensibility Points

MCP integrations (MCP.T01) and post-processing Lambda hooks (HOOK.T02) can send processed document data to external systems. While this is by design for integration purposes, it creates data exfiltration channels.

**Mitigations**: IAM least-privilege, customer-managed VPC with egress controls, audit logging, security review documentation. Partially mitigated — additional VPC egress controls recommended.

### 4.3 Configuration as Attack Surface

The system's high configurability (prompts, schemas, model selection, agent tools) means configuration tampering (PM.T06) has critical impact. A compromised admin account could alter processing behavior for all documents.

**Mitigations**: five-group RBAC — `Admin`, `Author`, `Reviewer`, `Annotator`, `Viewer`, with configuration writes limited to `Admin` and `Author`, an Author confined to the profiles their scope covers, kept off `default` and the stack-managed profiles, and refused the Admin-only settings (review routing and the review gate, malware scanning, the hook-only model policy, pre- and postprocessing hooks, value protection, every step's hook list and every function or endpoint a step invokes) — plus configuration versioning, JSON Schema validation and audit logging. Note that Cognito's group `Precedence` values (1 to 5 from v0.7.0) only order the groups in the token; no group carries an IAM role, roles are decided by group name, and no group inherits another's permissions.

### 4.4 Authentication & Authorization

The API Gateway Cognito authorizer only authenticates the JWT. Group evaluation happens in two places: the API dispatcher enforces each operation's declared groups and refuses an undeclared operation, and the resolver Lambdas enforce everything narrower — configuration-profile and test-set scope, ownership, and review-queue eligibility. A resolver missing one of those checks exposes the objects it guards to every caller the operation's groups admit (AUTH.T03, AUTH.T08, AUTH.T16). A deployment can be one tenant's, or shared by several tenants (v0.6.14), in which case those same scope checks are what separate one tenant from another (TEN.T01–T05).

HITL review queues (v0.6.13) add 40 operations and give the `Annotator` group production documents in the queues it is eligible for; their per-item operations check eligibility and profile scope and fail closed, the listings and a scoped caller's queue counts filter each item by its own profile (HITL.T01), and only an item's holder can write it (HITL.T02).

Workflows (v0.6.17 preview, off by default) add a second API — `WorkflowsIamApi`, SigV4 only, admitting extension roles and customer systems that hold a registered service role — and run customer-authored definitions as Step Functions state machines that call one configured model, send to tagged SQS queues and evaluate DMN decisions in an engine with no service grants. Workflows and cases are scoped by group only, not by configuration profile or tenant (WF.T03), and a case's verdict rests on values extracted from the submitter's document (WF.T05). See [`workflows.md`](../feature-threats/workflows.md).

Tenant isolation (v0.6.14) lets several tenants share one stack. Tenant declarations tie Input-bucket prefixes to a profile name pattern and are enforced when mappings, tenants and scopes are written. `TenantIsolationMode=Strict` makes isolation fail closed, and `TenantGrantSource` moves who grants a user's tenant to the identity provider's claim or an entitlement system. Isolation is enforced by the application rather than by IAM, Admins are cross-tenant, and the defaults (`Off`, `Manual`) leave an unscoped non-Admin unrestricted, so a shared stack should run `Strict` (TEN.T01). Under `Strict` the bucket policies delegate to every S3 Access Point the account owns, so restricting access point creation is a prerequisite the template cannot enforce (TEN.T02).

**Mitigations**: A default-deny group floor at the dispatcher and per-operation resolver authorization for every declared operation, config-version scope checks, object-level ownership checks, and — because the boundary is now imperative code rather than a declarative gateway rule — an **automated authorization test harness** (`make api-test` / `make api-test-static`) that fails the CI gate on any missing or regressed check. Cognito threat protection (advanced security) is not configured by the template; a deployment can enable it on the user pool.

The dispatcher now denies an undeclared operation by default (**issue #928**,
closed), but that floor decides only which groups may call an operation. Every
narrower check — configuration-profile and test-set scope, ownership, and
review-queue eligibility — is still written by hand in the resolver that does the
work, so the harness remains what catches a missing one (AUTH.T16).

### 4.5 The Release and Deployment Path (v0.7.0)

Because the code every function runs is now built once at publish time and copied
into each stack, write access to the artifacts bucket, and to any repository a
deployment names with `ExternalImageRepositoryUri`, is authority over the code of
every stack deployed from it: the digests pin what a stack deploys to what its
template names, but the same bucket holds the templates (SDK.T11). During an in-place
upgrade the upgrade neutraliser holds configuration rights over the previous release's
functions of that stack, bounded by tag and removed on rollback (SDK.T12). Installed
extensions take the host's identity, and `idp-cli` and the SDK the deployment's
addresses, from Parameter Store values that a host update, or any principal allowed to
write them, can change; drift is reported and re-applied by `idp-cli` (FEAT.T08). The in-account extension Terraform runner was removed in 0.7.1; on a
Terraform host that used it, the runner's retained state bucket decides what the next
update of the extensions it installed does, and the boundary on the roles it created
has data access that is the reach of the code it installed (FEAT.T07). The choice of model also decides where inference runs: a
`global.` profile routes to any commercial Region (PM.T11).

## 5. Recommendations

### Immediate (Partially Mitigated Critical/High Risks)

1. **Run the live authorization cells for the chat streaming Function URL
   (CHAT.T03, CHAT.T06)** — the endpoint verifies the caller's ID token and the
   session owner, and `make api-test` has cells for it that report only when the
   suite runs against a deployment
2. **Move existing Terraform state off local disk (SDK.T06)** — a new
   `idp-cli deploy --terraform` deployment keeps its state in an idp-cli-managed
   S3 backend (public access blocked, versioned, encrypted, TLS-only) with a lock
   table, but a directory an earlier deploy used keeps the backend it has, and
   `--terraform-state local` still writes `terraform.tfstate` unencrypted to the
   working directory; that state holds account IDs, ARNs and secrets such as the
   MCP client secrets, so move a local state with one deploy using
   `--terraform-state s3`, or use a backend of your own
3. **Make per-object authorization structural (AUTH.T16)** — the
   dispatcher's default deny (**issue #928**, closed) covers the group floor only;
   scope, ownership and review-queue eligibility are hand-written per resolver, and
   the 403 status still derives partly from error-message text
4. **Give documents an owner to scope reads against (UI.T06)** — every document
   read is now an API call under a group floor, a fail-closed bucket allow-list and
   three caller-derived scope checks, one of them the owning document's
   configuration profile; the browser's Identity Pool role grants no S3, so there is
   no path around them, and every operation on a single document applies the
   profile scope. Under the default `TenantIsolationMode: Off` the profile axis
   narrows a *scoped* caller only, and scoping is opt-in per user, so a caller whose
   scope is unset still reads any document by key; `Strict` refuses such a caller
   every document, and tenant declarations confine each user's scope to one tenant.
   What is still missing is a per-*user* ownership attribute (**issue #1033**,
   partial)
5. **Add bundle integrity verification (SRI) to the Feature Platform (FEAT.T01)** —
   installed extension UI code runs unsandboxed in the host origin with the user's session
6. **Implement VPC egress controls** for MCP Lambda functions to prevent unauthorized data exfiltration
7. **Publish secure hook deployment guide** with reference VPC architecture and IAM templates
8. **Enhance SDK credential management** with credential helper integration
9. **Control who can write the release and the host values (SDK.T11, FEAT.T08)** —
   publish with `iam-roles/publisher` or a role no broader, restrict writes to the
   artifacts bucket and any external image repository, and restrict
   `ssm:PutParameter` on `parameter/idp/<StackName>/*` to the host's deploying
   principals
10. **On a Terraform host that used the extension Terraform runner, limit who can write
   its retained state bucket (FEAT.T07)**, and manage the extensions it installed with
   `idp-feature-cli deploy --terraform --terraform-state runner`
11. **Schedule the chat streaming Function URL cells** — `make api-test` covers that transport (`run_chat_session_idor_suite`), but it runs only when invoked, so a runtime regression there is caught at the next live run rather than by CI

### Ongoing

1. **Monitor evaluation metrics** for accuracy degradation indicating prompt injection attacks
2. **Periodic authorization review** via `make api-test` against a live stack, reviewing the op×role matrix report and any WARN gaps
3. **Athena query pattern monitoring** for anomalous data access
4. **Agent usage analytics** to detect tool invocation anomalies

## 6. Compliance

The threat model has been developed using:
- **STRIDE methodology** for systematic threat identification
- **Risk scoring** (Likelihood × Severity) for prioritization
- **AWS Well-Architected Framework** security pillar alignment
- **AWS Threat Model Template** requirements

## 7. Document References

| Document | Description |
|----------|-------------|
| [System Overview](../architecture/system-overview.md) | Unified architecture, components, trust boundaries |
| [Data Flows](../architecture/data-flows.md) | All data flow diagrams with security analysis |
| [STRIDE Analysis](../threat-analysis/stride-analysis.md) | Full STRIDE analysis across all components |
| [Risk Matrix](../risk-assessment/risk-matrix.md) | Complete risk register with scoring |
| [Implementation Guide](implementation-guide.md) | Security controls implementation details |
| [Threat ID Glossary](../threat-id-glossary.md) | All 141 threat IDs with cross-references |
