# Threat ID Glossary

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 3.9 |
| **Last Updated** | 2026-12-29 |
| **Applies to release** | v0.7.1 |
| **Classification** | Internal |
| **Total Threat IDs** | 141 |

## 1. Threat ID Naming Convention

Threat IDs follow the pattern: `{CATEGORY}.T{NN}`

| Prefix | Category | Scope | Document |
|--------|----------|-------|----------|
| **PM** | Pipeline Mode | Textract + Bedrock processing threats | [pipeline-mode.md](architecture/pipeline-mode.md) |
| **BDA** | BDA Mode | Blueprint mode processing threats (Bedrock Data Automation or Amazon Textract Insights) | [architecture/bda-mode.md](architecture/bda-mode.md) |
| **AGT** | Agent Analysis | Multi-agent AI system threats | [feature-threats/agent-analysis.md](feature-threats/agent-analysis.md) |
| **CHAT** | Companion Chat | Conversational AI and streaming threats | [feature-threats/companion-chat.md](feature-threats/companion-chat.md) |
| **MCP** | MCP Integration | Model Context Protocol / external tool threats | [feature-threats/mcp-integration.md](feature-threats/mcp-integration.md) |
| **KB** | Knowledge Base | RAG and knowledge base threats | [feature-threats/knowledge-base.md](feature-threats/knowledge-base.md) |
| **AUTH** | Authentication/RBAC | Identity, authorization, and access threats | [feature-threats/rbac-authentication.md](feature-threats/rbac-authentication.md) |
| **SDK** | SDK/CLI | Programmatic access and automation threats | [feature-threats/sdk-cli.md](feature-threats/sdk-cli.md) |
| **HOOK** | Lambda Hooks | Customer-managed extensibility threats | [feature-threats/lambda-hooks.md](feature-threats/lambda-hooks.md) |
| **UI** | Web UI | Frontend and API threats | [feature-threats/web-ui.md](feature-threats/web-ui.md) |
| **RPT** | Reporting/Analytics | Data analytics, evaluation, discovery, test sets, document versions | [feature-threats/reporting-analytics.md](feature-threats/reporting-analytics.md) |
| **FEAT** | Feature Platform | Installable extension / feature-platform threats | [feature-threats/feature-platform.md](feature-threats/feature-platform.md) |
| **JOB** | Jobs API | Machine-to-machine Jobs REST API threats | [feature-threats/jobs-api.md](feature-threats/jobs-api.md) |
| **PII** | PII Anonymization | Preprocessing hook + PII redaction extension threats | [feature-threats/pii-anonymization.md](feature-threats/pii-anonymization.md) |
| **SELL** | Seller Entitlement Service | Seller-account activation endpoint for paid extensions (only doc whose assets belong to the SELLER, not the customer) | [feature-threats/seller-entitlement-service.md](feature-threats/seller-entitlement-service.md) |
| **HITL** | Review Queues | HITL review queues, the per-user Inbox, the review finalize execution | [feature-threats/review-queues.md](feature-threats/review-queues.md) |
| **TEN** | Tenant Isolation | Tenants sharing one stack: declarations, `TenantIsolationMode`, `TenantGrantSource`, per-tenant access points | [feature-threats/tenant-isolation.md](feature-threats/tenant-isolation.md) |
| **WF** | Workflows | Workflows preview: the Workflow API's two routes and service roles, workflow definitions and their steps, DMN decisions, triggers, case data | [feature-threats/workflows.md](feature-threats/workflows.md) |

## 2. Complete Threat ID Reference

### PM — Pipeline Mode (11 threats)

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| PM.T01 | Prompt injection via document content | Tampering, EoP | 9 (Very High) |
| PM.T02 | OCR manipulation / adversarial documents | Tampering | 4 (Medium) |
| PM.T03 | Model output manipulation / hallucination | Tampering, ID | 6 (High) |
| PM.T04 | Cross-step data poisoning | Tampering | 3 (Medium) |
| PM.T05 | Textract service dependency | DoS | 4 (Medium) |
| PM.T06 | Configuration tampering | Tampering, EoP | 8 (Critical) |
| PM.T07 | Few-shot example poisoning | Tampering | 2 (Low) |
| PM.T08 | Document content sent to a non-Anthropic model family (OpenAI via `bedrock-mantle`) | ID | 4 (Medium) |
| PM.T09 | Weaponized document exploits a file parser on the processing path | EoP, DoS | 3 (Medium) |
| PM.T10 | Caller-supplied document attributes are untrusted metadata carried to results | Tampering, ID | 2 (Low) |
| PM.T11 | The selected model ID decides where inference runs and under which account data terms | ID | 4 (Medium) |

### BDA — BDA Mode (5 threats)

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| BDA.T01 | BDA service opacity | ID, Repudiation | 4 (Medium) |
| BDA.T02 | BDA output format mapping errors | Tampering | 2 (Low) |
| BDA.T03 | BDA project configuration tampering | Tampering, EoP | 3 (Medium) |
| BDA.T04 | BDA service availability | DoS | 4 (Medium) |
| BDA.T05 | S3 cross-access via BDA | ID | 2 (Low) |

### AGT — Agent Analysis (6 threats)

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| AGT.T01 | SQL injection via natural language | Tampering, ID | 6 (High) |
| AGT.T02 | Arbitrary code execution via AgentCore | Tampering, EoP | 4 (Medium) |
| AGT.T03 | Agent routing manipulation | EoP | 4 (Medium) |
| AGT.T04 | Conversation history poisoning | Tampering | 2 (Low) |
| AGT.T05 | Cross-user data leakage via Athena | ID | 6 (High) |
| AGT.T06 | Deployment data sent outside the deployment by an opt-in agent | ID | 3 (Medium) |

### CHAT — Companion Chat (6 threats)

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| CHAT.T01 | Prompt injection via chat messages | Tampering, EoP | 9 (Very High) |
| CHAT.T02 | Conversation session hijacking | Spoofing, ID | 3 (Medium) |
| CHAT.T03 | Chat streaming Function URL — missing group + session-ownership enforcement | ID, EoP | 6 (High) |
| CHAT.T04 | Conversation history data exposure | ID | 3 (Medium) |
| CHAT.T05 | Streaming response denial of service | DoS | 4 (Medium) |
| CHAT.T06 | Client-supplied caller identity on the agent streaming route | Spoofing | 3 (Medium) |

### MCP — MCP Integration (7 threats)

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| MCP.T01 | Data exfiltration via MCP tools | ID | 8 (Critical) |
| MCP.T02 | Malicious tool injection | Tampering, EoP | 3 (Medium) |
| MCP.T03 | MCP response injection | Tampering | 6 (High) |
| MCP.T04 | Unauthorized external service access | Spoofing, EoP | 6 (High) |
| MCP.T05 | External MCP client abuse | Spoofing, DoS | 4 (Medium) |
| MCP.T06 | AgentCore gateway lifecycle attacks | DoS, Tampering | 2 (Low) |
| MCP.T07 | MCP client secret exposure and credential mismanagement | ID, EoP | 3 (Medium) |

### KB — Knowledge Base (4 threats)

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| KB.T01 | Knowledge Base poisoning | Tampering | 6 (High) |
| KB.T02 | RAG context injection | Tampering, EoP | 6 (High) |
| KB.T03 | Vector store data exposure | ID | 2 (Low) |
| KB.T04 | Excessive RAG retrieval | ID, DoS | 4 (Medium) |

### AUTH — Authentication & RBAC (16 threats)

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| AUTH.T01 | Privilege escalation via group manipulation | EoP | 4 (Critical severity) |
| AUTH.T02 | JWT token theft / replay | Spoofing | 6 (High) |
| AUTH.T03 | Insufficient authorization granularity | EoP | 6 (High) |
| AUTH.T04 | Cognito user pool misconfiguration | Spoofing, ID | 3 (Medium) |
| AUTH.T05 | Refresh token abuse | Spoofing | 3 (Medium) |
| AUTH.T06 | Cross-tenant data access (multi-stack) | ID | 2 (Low) |
| AUTH.T07 | Config-version scope bypass (fail-open scope lookup) | EoP, ID | 6 (High) |
| AUTH.T08 | Silently-ignored schema authorization directives | EoP | 6 (High) |
| AUTH.T09 | Insecure direct object reference (IDOR / BOLA) | ID, EoP | 6 (High) |
| AUTH.T10 | Token lifecycle — post-logout token reuse (stateless JWT) | Spoofing, EoP | 3 (Medium) |
| AUTH.T11 | Weak transport security (TLS downgrade / cleartext) | ID, Tampering | 3 (Medium) |
| AUTH.T12 | Missing input-shape validation (type confusion via lost schema validation) | Tampering, DoS | 3 (Medium) |
| AUTH.T13 | Group assignment from a user-writable attribute (external IdP mapping) | Spoofing, EoP | 4 (Medium) |
| AUTH.T14 | Alternate entry path bypassing an operation's group check (streaming Function URL) | EoP, Spoofing | 3 (Medium) |
| AUTH.T15 | Authentication material in resolver logs (name-based redaction denylist) | ID | 4 (Medium) |
| AUTH.T16 | Per-object authorization is opt-in per resolver — the default deny covers the group floor only | EoP | 6 (High) |

> **`AUTH.T14` and `AUTH.T16` are not in sequence with the rest, on purpose.**
> `AUTH.T14` is the alternate-entry-path threat on the streaming Function URL;
> its code-level residual was named `GAP-07`, which is resolved and recorded as
> such in `scripts/api_rbac_expectations.yaml`, so do not expect to find
> `AUTH.T14` in the code. `AUTH.T16` — per-object authorization being opt-in
> per resolver — was drafted as `AUTH.T14` and
> renumbered, because a concurrent change had already assigned that identifier to
> the threat above. A threat identifier is this model's primary key; two threats
> sharing one is worse than a renumbering.

### SDK — SDK/CLI (12 threats)

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| SDK.T01 | Credential exposure on developer machines | ID | 6 (High) |
| SDK.T02 | Insecure automation pipelines | Spoofing, ID | 6 (High) |
| SDK.T03 | SDK supply chain attack | Tampering | 3 (Medium) |
| SDK.T04 | Batch processing abuse | DoS | 4 (Medium) |
| SDK.T05 | Deployment service role is broad by design | EoP | 3 (Medium) |
| SDK.T06 | Terraform working directory and state disclosure | ID, Tampering | 6 (High) |
| SDK.T07 | Terraform module integrity | Tampering, EoP | 4 (Medium) |
| SDK.T08 | Destructive Terraform plan or migration | DoS, Tampering | 4 (Medium) |
| SDK.T09 | MCP credentials managed with AWS credentials | EoP, R | 3 (Medium) |
| SDK.T10 | The default artifacts bucket name is held by another account | Tampering, ID | 3 (Medium) |
| SDK.T11 | A writer of the artifacts bucket or an image repository changes the code a stack runs | Tampering, EoP, DoS | 3 (Medium) |
| SDK.T12 | The upgrade neutraliser rewrites the previous release's functions | EoP, Tampering, DoS | 3 (Medium) |

### HOOK — Lambda Hooks (11 threats)

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| HOOK.T01 | Malicious customer code execution | Tampering, EoP | 4 (Critical severity) |
| HOOK.T02 | Data exfiltration via post-processing hook | ID | 8 (Critical) |
| HOOK.T03 | Inference hook result tampering | Tampering | 3 (Medium) |
| HOOK.T04 | Hook Lambda timeout / failure cascade | DoS | 4 (Medium) |
| HOOK.T05 | Privilege escalation via hook IAM role | EoP | 3 (Medium) |
| HOOK.T06 | Preprocessing hook sees raw source document; can halt or replace it | Tampering, ID, DoS | 6 (High) |
| HOOK.T07 | `onError: fail` does not halt the workflow at six of seven hook points | Tampering, R | 6 (High) |
| HOOK.T08 | Decision model answers set classification and confidence without an independent check | Tampering | 3 (Medium) |
| HOOK.T09 | `GENAIIDP-*` grant lets configuration send document content to any function so named | ID, EoP | 3 (Medium) |
| HOOK.T10 | Decision model failure or cost amplification stops or inflates processing | DoS | 4 (Medium) |
| HOOK.T11 | A hook-only profile's content reaches a model outside the hook | ID | 2 (Low) |

### UI — Web UI (7 threats)

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| UI.T01 | Cross-site scripting (XSS) | Tampering, ID | 6 (High) |
| UI.T02 | Presigned upload URL abuse | Spoofing, Tampering | 2 (Low) |
| UI.T03 | UI API abuse (REST dispatcher) | Tampering, ID, DoS | 6 (High) |
| UI.T04 | Hosting origin misconfiguration (CloudFront / API Gateway S3 proxy) | ID | 2 (Low) |
| UI.T05 | Client-side configuration exposure | ID | 2 (Low) |
| UI.T06 | Object reads carry no document **ownership** axis (both per-user axes are enforced on the key, and the owning document's configuration profile on the document buckets) | ID, EoP | 6 (High) |
| UI.T07 | Security-header / CSP divergence between hosting modes | Tampering, ID | 3 (Medium) |

### RPT — Reporting & Analytics (9 threats)

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| RPT.T01 | Reporting data tampering | Tampering, Repudiation | 2 (Low) |
| RPT.T02 | Athena query data exposure | ID | 6 (High) |
| RPT.T03 | Glue catalog manipulation | Tampering | 2 (Low) |
| RPT.T04 | Evaluation data manipulation | Tampering | 3 (Medium) |
| RPT.T05 | Discovery prompt injection via sample docs | Tampering, EoP | 6 (High) |
| RPT.T06 | Test Studio uncontrolled processing costs | DoS | 4 (Medium) |
| RPT.T07 | Ground-truth tampering via the Test Set visual editor | Tampering, Repudiation | 6 (High) |
| RPT.T08 | Extended data retention via document version history | ID | 3 (Medium) |
| RPT.T09 | Pre-deployed test sets are downloaded from public dataset repositories | Tampering | 2 (Low) |

### FEAT — Feature Platform (8 threats)

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| FEAT.T01 | Feature UI bundle executes unsandboxed in the host origin | Tampering, ID, EoP | 8 (Critical) |
| FEAT.T02 | Feature registry enumeration by any authenticated user | ID | 2 (Low) |
| FEAT.T03 | Feature stack IAM privilege and host resource access | EoP, Tampering | 6 (High) |
| FEAT.T04 | Stale or downgraded feature bundle served to users | Tampering, DoS | 3 (Medium) |
| FEAT.T05 | Test Set Generator's model-written HTML reaches the network while rendering | ID, Tampering | 2 (Low) |
| FEAT.T06 | An extension builds third-party code and model weights into an in-account image | Tampering, ID | 3 (Medium) |
| FEAT.T07 | The removed extension Terraform runner's state bucket and role boundary still govern the extensions it installed | EoP, Tampering, ID | 3 (Medium) |
| FEAT.T08 | Host values in Parameter Store can change under an installed extension | Tampering, EoP, DoS | 3 (Medium) |

### JOB — Jobs API (3 threats)

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| JOB.T01 | Jobs API clients bypass the Cognito group RBAC model | EoP | 6 (High) |
| JOB.T02 | Jobs API is outside the automated authorization test harness | EoP (detection gap) | 2 (Low) |
| JOB.T03 | Static client secret with no rotation mechanism | Spoofing | 2 (Low) |

### PII — PII Anonymization & Preprocessing (7 threats)

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| PII.T01 | Un-redacted document content reaches the detection model | ID | 4 (Medium) |
| PII.T02 | Redaction loop / re-entrancy via input-bucket writeback | DoS | 3 (Medium) |
| PII.T03 | Redaction bypass — un-redacted document processed on hook failure | ID, Tampering | 6 (High) |
| PII.T04 | Redaction mapping table as a re-identification oracle | ID, EoP | 6 (High) |
| PII.T05 | Companion config-version pairing misconfiguration | ID | 3 (Medium) |
| PII.T06 | Token vault as a re-identification oracle (tokenize-and-restore mode) | ID | 3 (Medium) |
| PII.T07 | Original content survives tokenization (tokenize-and-restore mode) | ID | 6 (High) |

### SELL — Seller Entitlement Service (10 threats)

> The only threat set whose protected assets belong to the **seller** (signing
> key, customer roster, revenue) rather than the deploying customer.

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| SELL.T01 | Service deployed into an account that does not own the product | DoS | 6 (High) |
| SELL.T02 | Spoofed buyer identity in the request body | S, EoP | 9 (Very High) |
| SELL.T03 | Resource-policy over-exposure (`Principal: '*'`) | EoP | 6 (High) |
| SELL.T04 | Cost/quota exhaustion by an arbitrary AWS account | DoS | 4 (Medium) |
| SELL.T05 | Signing-key compromise or trust re-pointing | S, Tampering | 8 (Critical) |
| SELL.T06 | Token misuse — replay, sharing, weak verifier | S, Tampering | 4 (Medium) |
| SELL.T07 | Product-existence oracle | ID | 2 (Low) |
| SELL.T08 | Activation-service outage locks out paying customers | DoS | 6 (High) |
| SELL.T09 | Customer roster disclosure | ID | 4 (Medium) |
| SELL.T10 | Allow-list bypass left enabled in production | EoP | 4 (Medium) |

### HITL — Review Queues (7 threats)

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| HITL.T01 | Queue listings show items outside the caller's profile scope | ID | 2 (Low) |
| HITL.T02 | Reviewer-controlled drafts become the document's final output | Tampering, R | 3 (Medium) |
| HITL.T03 | Review metadata reaches readers beyond the queue's audience | ID | 2 (Low) |
| HITL.T04 | Resolvers serving Annotator operations hold write grants on authorization and workflow state | EoP | 3 (Medium) |
| HITL.T05 | Bulk Skip All Reviews releases unreviewed output at scale | Tampering, R, DoS | 3 (Medium) |
| HITL.T06 | Routing rules and run options decide which documents a person reviews | Tampering, EoP | 3 (Medium) |
| HITL.T07 | Document history keeps review notes and edited values for the document's retention | ID, Tampering, R | 2 (Low) |

### TEN — Tenant Isolation (5 threats)

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| TEN.T01 | Cross-tenant access in a shared stack | ID, EoP | 6 (High) |
| TEN.T02 | Access-point delegation trusts every access point in the account | EoP, ID | 3 (Medium) |
| TEN.T03 | An external grant source decides tenancy | Spoofing, EoP | 3 (Medium) |
| TEN.T04 | The sign-in trigger holds UsersTable write under `IdpClaim` | EoP, Tampering | 3 (Medium) |
| TEN.T05 | Tenant declarations are an authorization input and a single point of failure | Tampering, DoS | 2 (Low) |

### WF — Workflows (7 threats)

| ID | Short Name | STRIDE | Risk |
|----|-----------|--------|------|
| WF.T01 | A service principal is admitted to the Workflow IAM API | Spoofing, EoP | 3 (Medium) |
| WF.T02 | A workflow definition directs model calls, queue messages and document processing | Tampering, ID, EoP | 3 (Medium) |
| WF.T03 | Workflows and cases are not narrowed by configuration-profile or tenant scope | ID | 4 (Medium) |
| WF.T04 | A DMN model carries code or exhausts the engine | EoP, DoS | 3 (Medium) |
| WF.T05 | Untrusted document content and model output decide a case's verdict | Tampering | 6 (High) |
| WF.T06 | Intake objects, source queues and records start cases and feed them data | Spoofing, Tampering | 3 (Medium) |
| WF.T07 | Case data and workflow resources outlive their use | ID, R | 2 (Low) |

## 3. STRIDE Abbreviations

| Abbreviation | Full Name |
|-------------|-----------|
| **S** | Spoofing |
| **T** | Tampering |
| **R** | Repudiation |
| **ID** | Information Disclosure |
| **DoS** | Denial of Service |
| **EoP** | Elevation of Privilege |
