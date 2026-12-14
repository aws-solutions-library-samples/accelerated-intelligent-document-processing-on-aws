# Security Controls Implementation Guide

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 3.5 |
| **Last Updated** | 2026-12-13 |
| **Applies to release** | v0.6.18 |
| **Classification** | Internal |

## 1. Overview

This guide details the security controls implemented in the GenAI IDP Accelerator
to mitigate the 132 identified threats. Controls are organized by security domain
and mapped to the specific threats they address.

> **A control listed here is a control that exists in the shipped templates and
> code.** Where a control is instead the subject of an open change, it is marked
> **pending** with its issue number and must not be read as present. Of the
> changes this guide has tracked that way, the dispatcher's default deny (**#928**),
> uniform hook failure containment (**#919**) and the converged log-redaction
> denylist (**#921**) have merged and are described below as controls; the
> deployment service role's permissions boundary and stack-name-prefix confinement
> of its IAM writes (**#927**) have merged while its service wildcards stay broad by
> design; and the chat streaming transport verifies the caller's ID token and the
> session owner (§3.1a).

## 2. Authentication & Identity (AUTH)

### 2.1 Amazon Cognito User Pool

**Threats mitigated**: AUTH.T01, AUTH.T02, AUTH.T04, AUTH.T05

| Control | Implementation | Configuration |
|---------|---------------|---------------|
| Self-signup | `AllowAdminCreateUserOnly: true` unless `AllowedSignUpEmailDomain` is set, in which case web UI sign-up is limited to those email domains and a self-registered user holds no group | CloudFormation |
| Strong password policy | Minimum 8 chars, mixed case, numbers, symbols | Cognito config |
| Token lifetimes | Access: 1 hour, Refresh: configurable | Cognito config |
| Threat protection (advanced security) | Not configured by the template; the deployer can enable it on the user pool | Deployer |
| Admin-only group management | IAM policies on `cognito-idp:Admin*` operations | IAM policies |

### 2.2 RBAC (Five Groups)

**Threats mitigated**: AUTH.T01, AUTH.T03, PM.T06, PM.T07, KB.T01, RPT.T05

| Role | Group Name | Allowed Operations |
|------|-----------|-------------------|
| **Admin** | `{StackName}-Admin` | All operations including user management, KB management, BDA project config |
| **Author** | `{StackName}-Author` | Edit existing configuration profiles other than `default` and stack-managed ones, document upload, processing, agent access, test studio |
| **Reviewer** | `{StackName}-Reviewer` | Legacy document review (`claimReview`, `completeSectionReview`), view results |
| **Annotator** | `{StackName}-Annotator` | Test-set annotation within `allowedTestSets`, and production **review-queue** items in the queues that list them as eligible (v0.6.13) |
| **Viewer** | `{StackName}-Viewer` | Read-only access to results and dashboards |

**Enforcement layers** (the API Gateway Cognito authorizer **only authenticates** — it performs no group evaluation):
1. **Dispatcher group floor**: `authz.py` checks `cognito:groups` against a manifest
   generated from `scripts/api_rbac_expectations.yaml` before routing, and refuses an
   operation with no entry (default deny). Resolvers repeat the group check and raise
   `PermissionError` (→ HTTP 403); every 403 names the refusing layer in
   `errors[0].authzControl`.
2. **Config-version scope**: scope-aware resolvers additionally check the caller's
   `allowedConfigVersions` (from the UsersTable) — denials return an in-band
   `Unauthorized` body with HTTP 200.
3. **Object-level authorization**: owner-scoped keys / `ownerSub`-vs-caller checks on
   user-owned resources (chat sessions, agent jobs, Inbox messages), test-set scope
   (`allowedTestSets`), and review-queue eligibility plus holder-only conditional
   writes on queue items (HITL.T02). These are opt-in per resolver
   (AUTH.T16).
4. **UI authorization**: React components conditionally rendered based on role
   (**presentation only — never a security control**; the API is directly callable).

> `@aws_cognito_user_pools` directives in `schema.graphql` are **documentation and
> defense-in-depth intent only** — no gateway enforces them (AUTH.T08).

### 2.3 JWT Validation

**Threats mitigated**: AUTH.T02, AUTH.T03, AUTH.T10, AUTH.T11

- API Gateway's Cognito User Pools authorizer validates the JWT signature against Cognito JWKS
- Token expiration enforced by the authorizer (401 on expired/invalid)
- Group claims forwarded to the dispatcher and consumed by resolvers for authorization
- HTTPS-only communication (TLS 1.2+); no cleartext HTTP
- **Known gap**: a global sign-out revokes refresh tokens but a still-valid access/ID
  token remains accepted until `exp` (**GAP-SEC-LOGOUT**, WARN — AUTH.T10)

## 3. API Security (UI, SDK)

### 3.1 UI REST API (`POST /op/{field}`)

**Threats mitigated**: UI.T03, AUTH.T03, AUTH.T08, AUTH.T12, CHAT.T02

| Control | Implementation |
|---------|---------------|
| **Authentication** | API Gateway Cognito User Pools authorizer (authenticate only) |
| **Authorization** | Default-deny group floor in the dispatcher, then per-object checks (scope, ownership, queue eligibility) **inside each resolver Lambda** |
| **Error disclosure** | Unexpected errors answer a generic 500 `InternalError` with a request id; the detail is logged server-side only. Errors API Gateway returns itself, before a request reaches the dispatcher, carry a fixed body naming only their response type (`HttpApiGatewayResponse4xx`) or `Internal server error` (`HttpApiGatewayResponse5xx`), instead of the service's message, which for a signed request repeats the request and the caller's role. The Jobs API answers a failed AWS call or an unexpected error the same way, with a fixed message and the request id, and returns only its own validation text |
| **Input-shape validation** | Dispatcher validates `arguments` against a build-time spec generated from `schema.graphql`; rejects unknown/missing/wrong-typed/out-of-enum args with HTTP 400 |
| **Network posture** | Optional `ApiGatewayVisibility=PRIVATE` + VPCe resource policy; optional WAFv2 default-Block IP allow-list on the stage |
| **Rate limiting** | API Gateway account-level throttling (the template sets no stage limit) and the optional WAFv2 IP allow-list; the dispatcher has no reserved concurrency |
| **Security headers** | `nosniff`, HSTS, `X-Frame-Options: DENY`, `Referrer-Policy` on `/op` responses and gateway 4xx/5xx |
| **Automated testing** | `make api-test-static` (drift/missing-check scan) + `make api-test` (live op×role, scope, IDOR, token-lifecycle, input-validation, TLS suites) |

> **No GraphQL engine is in the request path.** Query-depth/complexity limits and
> introspection controls are **not applicable** — do not cite them as controls.

### 3.1a Chat Streaming Function URL

**Threats mitigated**: CHAT.T03, CHAT.T06

| Control | Implementation |
|---------|---------------|
| **Authentication** | `AuthType=AWS_IAM`; browser signs with SigV4 using Cognito Identity Pool credentials; `lambda:InvokeFunctionUrl` and `lambda:InvokeFunction` on the chat function granted to `CognitoAuthorizedRole`. The browser also sends its Cognito ID token in `x-idp-id-token`, which the endpoint verifies (`idp_common.cognito_id_token`) before anything else; no valid token is a 401 |
| **CORS** | `AllowCredentials: false`, SigV4 in headers, no cookies |
| **Group authorization** | Enforced from the verified token's `cognito:groups` before the stream opens: Admin/Author/Viewer on `/chat/agent`, any assigned group on `/chat/document` |
| **Session ownership** | Enforced: each session id is registered to its first user's `sub` in `ChatSessionOwnersTable`, and a request under another user's id is a 403; agent memory is keyed on the user and the session |
| **Caller identity** | Taken only from the verified ID token (`sub`, `email`, `cognito:groups`); a `callerSub` in the request body is ignored (CHAT.T06) |
| **Rate limiting** | Lambda concurrency only — **not** covered by API Gateway throttling or the WAF WebACL |
| **Automated testing** | Unit tests drive both routes with real token verification (`src/lambda/chat_stream_processor/tests/test_route_identity.py`); the static scan covers the routes (S6–S9); `make api-test` cells exist and report only when the suite runs against a deployment |

### 3.2 CloudFront Distribution

**Threats mitigated**: UI.T01, UI.T04

| Control | Implementation |
|---------|---------------|
| **Origin Access Control** | OAC for S3 origin (replaces OAI) |
| **HTTPS enforcement** | Redirect HTTP to HTTPS, TLS 1.2 minimum |
| **Response headers** | CSP (see caveat), X-Frame-Options, X-Content-Type-Options, HSTS, Referrer-Policy |
| **S3 bucket policy** | Only CloudFront OAC can read UI bucket |

> **CSP caveat (UI.T01/UI.T07).** `script-src` is
> `'self' https://cdn.jsdelivr.net/npm/`, with neither `'unsafe-inline'` nor
> `'unsafe-eval'`, so inline script and string evaluation do not run. The last
> entry is the CDN `@monaco-editor/react` loads Monaco from at runtime, and it
> admits any package jsDelivr serves from npm. Same-origin script, including
> installed feature bundles, is admitted by `'self'`, and `style-src` keeps
> `'unsafe-inline'` for Monaco's runtime styles, so the CSP is defence in depth and
> React escaping remains the control of record for XSS. The same policy is emitted
> in `WebUIHosting=APIGateway` mode (§3.2a), where it is a static header on the two
> SPA methods rather than a CloudFront policy.

### 3.2a API Gateway Web UI Hosting (`WebUIHosting=APIGateway`)

**Threats mitigated**: UI.T04, UI.T07

| Control | Implementation |
|---------|---------------|
| **Origin access** | S3-proxy integration assumes a dedicated `WebUIProxyRole` scoped to the Web UI bucket |
| **Routes** | `GET /` → `index.html`, `GET /{proxy+}` → asset key; both `AuthorizationType: NONE` (SPA shell/assets are not secrets) |
| **Network posture** | PRIVATE endpoint policy and WAF WebACL still apply to these routes |
| **Security headers** | `Content-Security-Policy`, `nosniff`, HSTS, `X-Frame-Options: DENY`, `Referrer-Policy` set per-method. The CSP mirrors the CloudFront policy from a single `WebUiSecurity` mapping, with `frame-ancestors 'none'` to match the `DENY` above (see caveat in §3.2) |
| **Missing keys** | S3 4xx mapped to 404; HashRouter means deep links need no server-side rewrite |

### 3.3 Presigned URLs

**Threats mitigated**: UI.T02

| Control | Implementation |
|---------|---------------|
| **Short expiration** | Short expiration on upload URLs |
| **Minting authorization** | `uploadDocument` requires the Admin/Author group (server-side) |
| **Read allow-list** | `getFilePresignedUrl`/`getFileContents` restrict the target to this stack's buckets (`_validate_bucket`), and fail closed if the allow-list is unset |
| **Read key scope** | `getFileContents`, `getFilePresignedUrl` and `getFilePresignedUrls` match the requested **key** against the caller's scope for the two per-user-partitioned buckets — `allowedConfigVersions` against the profile in a `config_revisions/<profile>/` key, `allowedTestSets` against the test set in a `<test_set_id>/` key — in the one function all three fields call before any S3 call (`_validate_key_scope`, reached from `_parse_and_validate_one`) |
| **Read document scope** | On the Input, Output and Evaluation Baseline buckets the same choke point resolves the **document** owning the key from the tracking table and matches its `ConfigVersion` against the caller's `allowedConfigVersions` (`document_scope`). Fail-closed on an unidentifiable key and on an unstamped document; on the batch field one refusal fails the whole request, so it is not a per-key authorization oracle |
| **No browser read path** | The Identity Pool's `authenticated` role grants no S3 and no KMS, so there is no bucket the browser can read with the signed-in user's own credentials and every document byte goes through the three operations above (`scripts/tests/test_browser_s3_grants.py`) |

> **Read-scoping residual (UI.T06).** The per-document check runs on the
> configuration-profile axis, because that is the only per-document axis the
> product records — nothing says which *user* a document belongs to, and a tenant is
> expressed only as a set of profiles (tenant declarations). For a
> **scoped** caller it is a real refusal; for an **unscoped** one (no
> `allowedConfigVersions`, which is a user row's default, since scoping is opt-in
> per user) it is a deliberate no-op, so a caller holding any one of the five
> groups still reads any document's bytes through the resolver. That is the default,
> `TenantIsolationMode: Off`; under `Strict` an unscoped non-admin is refused every
> document instead. Closing the rest needs a per-user document ownership model —
> issue #1033. Partially Mitigated.

## 4. Data Protection

### 4.1 Encryption at Rest

**Threats mitigated**: CHAT.T04, KB.T03, RPT.T01

Verified against `template.yaml`, `nested/api-resolvers/template.yaml` and
`patterns/unified/template.yaml` at v0.6.17. The stack creates its own KMS
customer-managed key (`CustomerManagedEncryptionKey`) unless
`CustomerManagedKmsKeyArn` (new stacks only) names an existing key, in which case
that key is used instead, and most data stores are bound to it.

| Resource | Encryption |
|----------|-----------|
| S3 buckets | 11 of 13 (12 of 14 with Workflows enabled, which adds `EngineArtifactBucket`) use the stack's KMS **customer-managed key**; `LoggingBucket` and `WebUIBucket` use `AES256` (they hold access logs and public static assets). Every bucket additionally carries a bucket policy denying any request where `aws:SecureTransport` is false |
| SQS queues and DLQs | All **20** (17 in `template.yaml`, one of them the malware-verdict DLQ created only when `MalwareScanning` is on, 2 in `nested/api-resolvers/template.yaml` — the bulk-review queue and its DLQ — and 1 in `patterns/unified/template.yaml`) set `KmsMasterKeyId` to the stack CMK — **not** SSE-SQS. None falls back to SSE-SQS |
| DynamoDB tables | All 16 in the three templates (14 in `template.yaml`, including `HITLTable`, `NotificationsTable`, `ChatSessionOwnersTable` and `McpCredentialsTable`, and one in each nested template), and the three Workflows tables in `nested/workflows/template.yaml`, set `SSESpecification` with `SSEType: KMS` and the stack CMK — **not** the AWS-owned default key. The feature platform's `InstalledFeaturesTable`, in its own nested stack, uses the AWS-managed key |
| OpenSearch Serverless | Encryption at rest (AWS-managed) |
| CloudWatch Logs | **124 of the 127** log groups declared in the three templates (66 + 38 + 23) set `KmsKeyId` to the stack CMK, `HttpApiDispatcherLogGroup` among them. The three exceptions are the `StacknameCheckFunction`, `ReadPreviousIDPPatternFunction` and `CustomerManagedKmsKeyCheckFunction` custom-resource groups, which handle no request data. The groups of `nested/multi-doc-discovery` and `nested/workflows` all set `KmsKeyId`. Retention is a **separate** statistic for the same 127 resources — all 127 set `RetentionInDays` — so the two counts must not be merged. `scripts/tests/test_log_group_encryption.py` enforces both. See AUTH.T15 |

> **Two residual notes on the key itself.** When the stack creates the key, its key policy grants the account
> root `kms:*` and sets no `kms:ViaService` condition, so the key is usable by any
> principal in the account that IAM permits, not only by the services that hold
> the stack's data. That is the common CloudFormation pattern and it keeps the key
> recoverable, but it means the key policy is not itself a second boundary — IAM
> is the only one. Sizing the blast radius of the CMK therefore means reading the
> IAM policies, not the key policy.
>
> The second: the `Allow CloudWatch Logs to use the key` statement
> (`template.yaml`, `Sid: Allow CloudWatch Logs to use the key`) grants the five data actions to
> `logs.${AWS::URLSuffix}` on `Resource: "*"` with **no `Condition` block**, so it
> is not scoped by `kms:EncryptionContext:aws:logs:arn` to the stack's own log
> group ARNs. Any log group in the account that names this key can therefore use
> it, which matters mainly for the audit story — a `kms:Encrypt` call attributed to
> the Logs service does not by itself identify which log group it served. Adding an
> encryption-context condition is the scoping change, and it needs care rather than
> a blanket edit: the adjacent CloudWatch Alarms statement carries a comment
> explaining that it must stay unconditional, because gating it broke every alarm
> notification on a default deployment. That comment applies to the alarms
> statement, not to this one.

### 4.2 Encryption in Transit

| Resource | Protocol |
|----------|----------|
| All API calls | HTTPS / TLS 1.2+ |
| Chat streaming | HTTPS SSE (`text/event-stream`) over the Lambda Function URL |
| AWS service calls | TLS via AWS SDK |
| CloudFront | HTTPS only |

### 4.3 Data Isolation

**Threats mitigated**: AGT.T05, CHAT.T02, AUTH.T06, TEN.T01–T05

| Mechanism | Implementation |
|-----------|---------------|
| **Single-tenant** | One CloudFormation stack per environment or tenant |
| **Shared stack (v0.6.14)** | Tenant declarations (prefixes plus a profile pattern) enforced when mappings, tenants and scopes are written; `TenantIsolationMode=Strict` denies unscoped non-Admins, refuses cross-tenant documents at ingest, closes the agent, Knowledge Base, MCP and chat-stream surfaces, and delegates the Input and Output buckets to per-tenant S3 Access Points; `TenantGrantSource` selects who grants tenants. Enforced by the application, not by IAM; Admins are cross-tenant. See [`tenant-isolation.md`](../feature-threats/tenant-isolation.md) |
| **User-scoped queries** | `ChatSessionsTable` is keyed `PK=userId`; `ChatMessagesTable` is keyed `PK=sessionId` and relies on **explicit resolver ownership checks** (`_verify_session_ownership` / `ownerSub`), not the key alone |
| **Session isolation** | UUID-based conversation session IDs |
| **Stack isolation** | Separate Cognito pools, S3 buckets, DynamoDB tables per stack |

## 5. AI/ML Security

### 5.1 Prompt Injection Defense

**Threats mitigated**: PM.T01, CHAT.T01, KB.T02, RPT.T05

| Layer | Control |
|-------|---------|
| **Prompt engineering** | System prompts with clear role boundaries, input/output tags separating user content from instructions |
| **Bedrock Guardrails** | Optional content filtering, topic denial policies, PII detection |
| **Output validation** | JSON Schema validation of all model outputs |
| **Context isolation** | RAG/KB context marked as reference data, not instructions |
| **Assessment step** | Verification layer checking extraction quality |

### 5.2 Model Output Validation

**Threats mitigated**: PM.T03, BDA.T02, HOOK.T03

| Validation | Implementation |
|-----------|---------------|
| **Schema validation** | JSON Schema enforcement on extraction outputs |
| **Confidence thresholds** | Configurable minimum confidence for classification |
| **Type checking** | Field type validation (dates, numbers, strings) |
| **Evaluation framework** | Ground truth comparison for accuracy monitoring |

### 5.3 Agent Security

**Threats mitigated**: AGT.T01, AGT.T02, AGT.T03

| Control | Implementation |
|---------|---------------|
| **Athena read-only** | IAM role with SELECT-only permissions on Glue catalog |
| **AgentCore sandbox** | AWS-managed isolation (no credentials, no persistent storage; no public internet access; reaches Amazon S3 in the session's region and the instance metadata service, which lists no role) |
| **Tool-level auth** | Each agent tool validates caller permissions |
| **Audit logging** | All tool invocations logged with parameters and results |

## 6. Extensibility Security

### 6.1 Lambda Hooks

**Threats mitigated**: HOOK.T01, HOOK.T02, HOOK.T03, HOOK.T04, HOOK.T05

| Control | Implementation |
|---------|---------------|
| **Invocation-only** | Pipeline roles hold `lambda:InvokeFunction` only on functions named `GENAIIDP-*` in this account and Region (HOOK.T09) |
| **Separate IAM** | Hook Lambdas use customer-managed IAM roles (not platform roles) |
| **Output validation** | Platform validates hook return value schema |
| **Timeout handling** | Step Functions state timeout on hook invocation |
| **Error handling** | Catch states with DLQ for hook failures |

**Customer recommendations**:
- Use VPC with restrictive egress for post-processing hooks
- Apply least-privilege IAM to hook execution roles
- Implement input validation in hook code
- Enable CloudWatch logging on hook Lambdas

### 6.2 MCP Integration

**Threats mitigated**: MCP.T01, MCP.T02, MCP.T03, MCP.T04, MCP.T05, MCP.T06

| Control | Implementation |
|---------|---------------|
| **IaC-managed tools** | MCP tool definitions in CloudFormation (not runtime-configurable) |
| **Separate IAM roles** | Each MCP Lambda has dedicated execution role |
| **Response sanitization** | Tool output validated and size-limited |
| **Parameter validation** | Input schemas enforced per tool |
| **Authentication** | Cognito auth required for external MCP clients |
| **Gateway monitoring** | CloudWatch alarms on AgentCore Gateway status |

### 6.3 Workflows (preview, `EnableWorkflows=true`)

**Threats mitigated**: WF.T01, WF.T02, WF.T03, WF.T04, WF.T05, WF.T06, WF.T07

| Control | Implementation |
|---------|---------------|
| **Off by default** | `EnableWorkflows=false` deploys no workflow resource |
| **Cognito route** | Dispatcher group floor, then the Workflow API function verifies the forwarded ID token itself; per-operation group lists in `scripts/api_rbac_expectations.yaml` |
| **IAM route** | `WorkflowsIamApi` with `AWS_IAM`, an account-only resource policy, the own-API-id check and registered service roles; person-only operations never open to a service |
| **Registrations** | Extension roles of its own stack within its catalog declaration, `pending` until an Admin approves otherwise; Admin-only direct registration; 60-second cache that admits nothing on a read error |
| **Activation** | Admin-only, of the exact compiled draft |
| **Execution bounds** | One inference profile, queues tagged `idp:workflow-target=true`, submissions only under `InputBucket/workflows/`, `CASE#` review items only |
| **DMN guards** | `dmn_guard` before storage and evaluation, `ModelGuard` in the engine; the engine's role grants only its logs and X-Ray |
| **Data** | Tables on the stack key with point-in-time recovery; error-only state-machine logs; metrics without case data |

Workflows and cases are scoped by group only (WF.T03); do not enable workflows on a
stack whose users are partitioned by configuration profile or tenant unless every
user who holds a workflow group may see every case.

## 7. Infrastructure Security

### 7.1 IAM Least Privilege

**Threats mitigated**: Multiple (all components)

| Principle | Implementation |
|-----------|---------------|
| **Per-function roles** | Each Lambda function has its own execution role |
| **Resource-scoped policies** | IAM policies reference specific resource ARNs |
| **No wildcards** | Avoid `*` in resource specifications where possible |
| **Service-linked roles** | Use AWS-managed roles for Bedrock, Textract, BDA access |

### 7.2 S3 Bucket Security

**Threats mitigated**: PM.T04, BDA.T05, RPT.T01, RPT.T04

| Control | Implementation |
|---------|---------------|
| **Block public access** | `BlockPublicAcls`, `BlockPublicPolicy`, `IgnorePublicAcls`, `RestrictPublicBuckets` all enabled |
| **Bucket policies** | Restrict access to specific IAM roles and CloudFront OAC |
| **Versioning** | Enabled on every bucket except the Workflows engine-artifact bucket |
| **Lifecycle policies** | Automatic cleanup of temporary files and query results |
| **Server-side encryption** | Stack KMS customer-managed key on 11 of 13 buckets; `AES256` on the logging and Web UI buckets |

### 7.3 DynamoDB Security

**Threats mitigated**: CHAT.T04, AGT.T04

| Control | Implementation |
|---------|---------------|
| **Encryption** | `SSEType: KMS` with the stack's customer-managed key on all 16 tables in the three templates |
| **Per-table IAM** | Lambda roles scoped to specific tables |
| **Point-in-time recovery** | Optional PITR for critical tables |
| **TTL** | Conversation records with configurable TTL |

### 7.4 Monitoring & Alerting

**Threats mitigated**: Multiple (detection and response)

| Control | Implementation |
|---------|---------------|
| **CloudWatch Alarms** | 37 alarms in the core and nested templates, on Lambda errors, SQS depth, Step Functions failures |
| **CloudWatch Logs** | All Lambda functions log to CloudWatch |
| **CloudTrail** | API-level audit trail for AWS service calls |
| **Custom metrics** | Processing success rates, latency, costs |
| **Dashboard** | CloudWatch dashboard with operational metrics |

## 8. Network Security

### 8.1 Default Configuration

| Control | Status |
|---------|--------|
| **Minimal public Lambda exposure** | Lambda functions are invoked via API Gateway, SQS, EventBridge, or Step Functions. **One exception**: `ChatStreamProcessorFunction` has a public Function URL for SSE chat streaming — gated by `AuthType=AWS_IAM` (SigV4), but **not** behind API Gateway, the WAF, or a VPC endpoint. See CHAT.T03. |
| **HTTPS everywhere** | All communication over TLS 1.2+ |
| **CloudFront as WAF endpoint** | Optional WAF integration for additional protection |

### 8.2 Optional VPC Configuration

For deployments requiring network-level isolation:

| Control | Implementation |
|---------|---------------|
| **VPC Lambda** | Lambda functions deployed in customer VPC |
| **Private subnets** | Processing Lambdas in private subnets |
| **VPC endpoints** | PrivateLink endpoints for AWS service access |
| **NAT gateway** | Controlled internet egress through NAT |
| **Security groups** | Fine-grained network access control |

## 9. Compliance Mapping

### AWS Well-Architected Security Pillar

| Principle | Controls |
|-----------|----------|
| **Identity and access management** | Cognito, RBAC, IAM least-privilege |
| **Detection** | CloudWatch alarms, CloudTrail, custom metrics |
| **Infrastructure protection** | VPC (optional), security groups, TLS |
| **Data protection** | Encryption at rest/in transit, S3 bucket policies |
| **Incident response** | CloudWatch alarms, DLQ monitoring, operational dashboards |

## 10. Implementation Checklist

### Pre-Deployment

- [ ] Review and customize RBAC role permissions for your organization
- [ ] Configure Cognito password policy and advanced security settings
- [ ] Review the stack's KMS customer-managed key policy — it grants the account root `kms:*` and sets no `kms:ViaService` condition, so IAM is the only boundary on its use
- [ ] Review Lambda hook security requirements, and make `postRuleValidation` and `postExtraction` hooks idempotent if review queues are used — they can run in both executions of a reviewed document
- [ ] Decide `MalwareScanning` (and `AllowUnscannableDocuments`) for any deployment that accepts documents from outside the organisation (PM.T09)
- [ ] Plan VPC configuration if network isolation is required
- [ ] For a stack shared by several tenants: declare tenants, run `idp-cli tenancy audit`, restrict `s3:CreateAccessPoint` and `s3:PutAccessPointPolicy` to the access point deployer, then update with `TenantIsolationMode=Strict` and run `idp-cli tenancy verify` (TEN.T01, TEN.T02); choose `TenantGrantSource` and `RefreshTokenValidityHours` together if tenants are granted from outside the stack (TEN.T03)

### Post-Deployment

- [ ] Create Cognito users with appropriate group assignments; after upgrading from v0.6.12, review the groups of any user whose persona was changed in User Management, since the earlier sync could add `Reviewer` to an Author, Annotator or Viewer
- [ ] Set each review queue's **Eligible Annotators** deliberately — an empty list admits no Annotator, and an Annotator removed from a queue keeps the items already assigned to them
- [ ] Run `make api-test-static` and `make api-test` — verify every operation's resolver-side group/scope check passes and no new WARN gaps appeared
- [ ] Confirm any newly added API operation has an entry in `scripts/api_rbac_expectations.yaml` (the static scan fails on drift)
- [ ] Test RBAC permissions across all five groups (`Admin`, `Author`, `Reviewer`, `Annotator`, `Viewer`) — and note that `Precedence` orders IAM-role selection only, so no group inherits another's permissions
- [ ] Configure CloudWatch alarm notifications
- [ ] Review CloudTrail logging coverage
- [ ] Document Lambda hook deployment procedures
- [ ] Establish evaluation baseline for accuracy monitoring

### Ongoing Operations

- [ ] Periodic API authorization audit (`make api-test` against a live stack; review the op×role matrix report)
- [ ] Review the chat streaming Function URL path separately — it is outside the WAF WebACL, and its `make api-test` cells (CHAT.T03, CHAT.T06) need a live run
- [ ] Re-review the threat model each release cycle — `make check-threat-model-currency` fails the build when `security/threat-modeling/README.md`'s `Last reviewed against version` field falls more than one release behind `VERSION`
- [ ] Review CloudWatch alarm history for security events
- [ ] Monitor Athena query patterns for anomalies
- [ ] Review and rotate SDK/CLI credentials
- [ ] Update Bedrock Guardrails policies as needed
- [ ] Maintain evaluation ground truth data integrity
