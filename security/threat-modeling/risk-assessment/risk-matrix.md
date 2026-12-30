# Risk Assessment Matrix

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 3.9 |
| **Last Updated** | 2026-12-29 |
| **Applies to release** | v0.7.1 |
| **Classification** | Internal |
| **Total Threats Identified** | 141 |

## 1. Risk Scoring Methodology

### Likelihood Scale

| Rating | Score | Description |
|--------|-------|-------------|
| **Low** | 1 | Requires specialized skills, insider access, or unlikely conditions |
| **Medium** | 2 | Feasible with moderate effort by authenticated users or sophisticated attackers |
| **High** | 3 | Readily exploitable with common tools or by any authenticated user |

### Severity Scale

| Rating | Score | Description |
|--------|-------|-------------|
| **Low** | 1 | Minimal impact, cosmetic or informational |
| **Medium** | 2 | Moderate impact on confidentiality, integrity, or availability for limited scope |
| **High** | 3 | Significant impact on confidentiality, integrity, or availability |
| **Critical** | 4 | Severe impact: complete data breach, system compromise, or total service loss |

### Risk Score

**Risk = Likelihood × Severity**

| Risk Score | Risk Level | Action Required |
|------------|-----------|-----------------|
| 1-2 | **Low** | Accept or monitor |
| 3-4 | **Medium** | Mitigate with standard controls |
| 6 | **High** | Prioritize mitigation |
| 8-9 | **Very High** | Immediate mitigation required |
| 12 | **Critical** | Block deployment until mitigated |

## 2. Complete Risk Register

> Derived from [`deliverables/threat-model.tc.json`](../deliverables/threat-model.tc.json),
> which [`scripts/build_threat_model.py`](../scripts/build_threat_model.py) generates
> from the Markdown corpus. Re-derive after adding a threat rather than editing these
> tables by hand — at v3.1 this register silently fell 15 threats behind the export
> (83 of 98, missing every `SELL.*` entry) because it was edited by hand instead.

### Critical Risk (Score 8–9)

| Threat ID | Threat | Risk | Component | Status |
|-----------|--------|------|-----------|--------|
| CHAT.T01 | Prompt Injection via Chat Messages | **9** | Companion Chat | Mitigated |
| PM.T01 | Prompt Injection via Document Content | **9** | Pipeline Mode | Partially Mitigated |
| SELL.T02 | Spoofed Buyer Identity in the Request Body | **9** | Seller Entitlement Service | Mitigated |
| FEAT.T01 | Feature UI Bundle Executes Unsandboxed in the Host Origin | **8** | Feature Platform | Partially Mitigated |
| HOOK.T02 | Data Exfiltration via Post-Processing Hook | **8** | Lambda Hooks | Partially Mitigated |
| MCP.T01 | Data Exfiltration via MCP Tools | **8** | MCP Integration | Partially Mitigated |
| PM.T06 | Configuration Tampering | **8** | Pipeline Mode | Mitigated |
| SELL.T05 | Signing-Key Compromise or Trust Re-Pointing | **8** | Seller Entitlement Service | Mitigated |

### High Risk (Score 6–7)

| Threat ID | Threat | Risk | Component | Status |
|-----------|--------|------|-----------|--------|
| AGT.T01 | SQL Injection via Natural Language | **6** | Agent Analysis | Mitigated |
| AGT.T05 | Cross-User Data Leakage via Athena | **6** | Agent Analysis | Partially Mitigated |
| AUTH.T02 | JWT Token Theft/Replay | **6** | Authentication/RBAC | Mitigated |
| AUTH.T03 | Insufficient Authorization Granularity | **6** | Authentication/RBAC | Mitigated |
| AUTH.T07 | Config-Version Scope Bypass (Fail-Open Scope Lookup) | **6** | Authentication/RBAC | Partially Mitigated |
| AUTH.T08 | Silently-Ignored Schema Authorization Directives | **6** | Authentication/RBAC | Mitigated |
| AUTH.T09 | Insecure Direct Object Reference (IDOR / BOLA) | **6** | Authentication/RBAC | Mitigated |
| AUTH.T16 | Per-Object Authorization Is Opt-In Per Resolver (Default Deny Covers the Group Floor Only) | **6** | Authentication/RBAC | Partially Mitigated (#928 closed; per-object checks remain opt-in) |
| CHAT.T03 | Chat Streaming Function URL — Missing Group and Session-Ownership Enforcement | **6** | Companion Chat | **Mitigated** (ID token verified, session owner recorded) |
| FEAT.T03 | Feature Stack IAM Privilege and Host Resource Access | **6** | Feature Platform | Partially Mitigated |
| HOOK.T06 | Preprocessing Hook Operates on the Raw Source Document and Can Halt or Replace It | **6** | Lambda Hooks | Mitigated |
| HOOK.T07 | `onError: fail` Does Not Halt the Workflow at Six of Seven Hook Points | **6** | Lambda Hooks | **Mitigated** — terminal at all seven hook points (#919 closed) |
| JOB.T01 | Jobs API Clients Bypass the Cognito Group RBAC Model | **6** | Jobs API | Mitigated |
| KB.T01 | Knowledge Base Poisoning | **6** | Knowledge Base | Partially Mitigated |
| KB.T02 | RAG Context Injection | **6** | Knowledge Base | Partially Mitigated |
| MCP.T03 | MCP Response Injection | **6** | MCP Integration | Partially Mitigated |
| MCP.T04 | Unauthorized External Service Access | **6** | MCP Integration | Partially Mitigated |
| PII.T03 | Redaction Bypass — Un-Redacted Document Processed on Hook Failure | **6** | PII Anonymization | Mitigated |
| PII.T04 | Redaction Mapping Table as a Re-Identification Oracle | **6** | PII Anonymization | Mitigated |
| PII.T07 | Original Content Survives Tokenization (tokenize-and-restore mode) | **6** | PII Anonymization | Partially Mitigated |
| PM.T03 | Model Output Manipulation | **6** | Pipeline Mode | Mitigated |
| RPT.T02 | Athena Query Data Exposure | **6** | Reporting/Analytics | Mitigated |
| RPT.T05 | Discovery Feature — Prompt Injection via Sample Documents | **6** | Reporting/Analytics | Mitigated |
| RPT.T07 | Ground-Truth Tampering via the Test Set Visual Editor | **6** | Reporting/Analytics | Partially Mitigated |
| SDK.T01 | Credential Exposure on Developer Machines | **6** | SDK/CLI | Partially Mitigated |
| SDK.T02 | Insecure Automation Pipelines | **6** | SDK/CLI | Partially Mitigated |
| SDK.T06 | Terraform Working Directory and State Disclosure | **6** | SDK/CLI | Partially Mitigated |
| SELL.T01 | Service Deployed Into an Account That Does Not Own the Product | **6** | Seller Entitlement Service | Mitigated |
| SELL.T03 | Resource-Policy Over-Exposure (`Principal: '*'`) | **6** | Seller Entitlement Service | Mitigated |
| SELL.T08 | Unavailability of the Activation Service Locks Out Paying Customers | **6** | Seller Entitlement Service | Partially Mitigated |
| TEN.T01 | Cross-Tenant Access in a Shared Stack | **6** | Tenant Isolation | Partially Mitigated |
| UI.T01 | Cross-Site Scripting (XSS) | **6** | Web UI | Partially Mitigated |
| UI.T03 | UI API Abuse (REST dispatcher) | **6** | Web UI | Mitigated |
| UI.T06 | Object Reads Carry No Document Ownership Axis | **6** | Web UI | **Partially Mitigated** (#1033; residual is the missing ownership axis) |
| WF.T05 | Untrusted Document Content and Model Output Decide a Case's Verdict | **6** | Workflows | Partially Mitigated |

### Medium Risk (Score 3–5)

| Threat ID | Threat | Risk | Component | Status |
|-----------|--------|------|-----------|--------|
| AGT.T02 | Arbitrary Code Execution via AgentCore | **4** | Agent Analysis | Partially Mitigated |
| AGT.T03 | Agent Routing Manipulation | **4** | Agent Analysis | Mitigated |
| AUTH.T01 | Privilege Escalation via Group Manipulation | **4** | Authentication/RBAC | Mitigated |
| AUTH.T13 | Group Assignment From a User-Writable Attribute (External IdP Mapping) | **4** | Authentication/RBAC | Partially Mitigated |
| AUTH.T15 | Authentication Material in Resolver Logs (Name-Based Redaction Denylist) | **4** | Authentication/RBAC | Partially Mitigated (#921 closed; the denylist is name-based) |
| BDA.T01 | BDA Service Opacity | **4** | BDA Mode | Partially Mitigated |
| BDA.T04 | BDA Service Availability | **4** | BDA Mode | Mitigated |
| CHAT.T05 | Streaming Response Denial of Service | **4** | Companion Chat | Partially Mitigated |
| HOOK.T01 | Malicious Customer Code Execution | **4** | Lambda Hooks | Partially Mitigated |
| HOOK.T04 | Hook Lambda Timeout/Failure Cascade | **4** | Lambda Hooks | Mitigated |
| HOOK.T10 | Decision Model Failure or Cost Amplification Stops or Inflates Processing | **4** | Lambda Hooks | Mitigated |
| KB.T04 | Excessive RAG Retrieval | **4** | Knowledge Base | Partially Mitigated |
| MCP.T05 | External MCP Client Abuse | **4** | MCP Integration | Partially Mitigated |
| PII.T01 | Un-Redacted Document Content Reaches the Detection Model | **4** | PII Anonymization | Accepted |
| PM.T02 | OCR Manipulation / Adversarial Documents | **4** | Pipeline Mode | Mitigated |
| PM.T05 | Textract Service Dependency | **4** | Pipeline Mode | Mitigated |
| PM.T08 | Document Content Sent to a Non-Anthropic Model Family (OpenAI via `bedrock-mantle`) | **4** | Pipeline Mode | Partially Mitigated |
| PM.T11 | The Selected Model ID Decides Where Inference Runs and Under Which Account Data Terms | **4** | Pipeline Mode | Partially Mitigated |
| RPT.T06 | Test Studio — Uncontrolled Processing Costs | **4** | Reporting/Analytics | Mitigated |
| SDK.T04 | Batch Processing Abuse | **4** | SDK/CLI | Mitigated |
| SDK.T07 | Terraform Module Integrity | **4** | SDK/CLI | Partially Mitigated |
| SDK.T08 | Destructive Terraform Plan or Migration | **4** | SDK/CLI | Mitigated |
| SDK.T10 | The Default Artifacts Bucket Name Is Held by Another Account | **3** | SDK/CLI | Mitigated |
| SDK.T11 | A Writer of the Artifacts Bucket or an Image Repository Changes the Code a Stack Runs | **3** | SDK/CLI | Partially Mitigated |
| SDK.T12 | The Upgrade Neutraliser Rewrites the Previous Release's Functions | **3** | SDK/CLI | Partially Mitigated |
| SELL.T04 | Cost and Quota Exhaustion by an Arbitrary AWS Account | **4** | Seller Entitlement Service | Partially Mitigated |
| SELL.T06 | Token Misuse — Replay, Sharing, and Verifier Weakness | **4** | Seller Entitlement Service | Partially Mitigated |
| SELL.T09 | Customer Roster Disclosure | **4** | Seller Entitlement Service | Mitigated |
| SELL.T10 | Allow-List Bypass Left Enabled in Production | **4** | Seller Entitlement Service | Accepted |
| AGT.T06 | Deployment Data Sent Outside the Deployment by an Opt-in Agent | **3** | Agent Analysis | Partially Mitigated |
| AUTH.T04 | Cognito User Pool Misconfiguration | **3** | Authentication/RBAC | Mitigated |
| AUTH.T05 | Refresh Token Abuse | **3** | Authentication/RBAC | Mitigated |
| AUTH.T10 | Token Lifecycle — Post-Logout Token Reuse (Stateless JWT) | **3** | Authentication/RBAC | Accepted |
| AUTH.T11 | Weak Transport Security (TLS downgrade / cleartext) | **3** | Authentication/RBAC | Mitigated |
| AUTH.T12 | Missing Input-Shape Validation (Type Confusion via Lost Schema Validation) | **3** | Authentication/RBAC | Mitigated |
| AUTH.T14 | Alternate Entry Path Bypassing an Operation's Group Check (Streaming Function URL) | **3** | Authentication/RBAC | Mitigated |
| BDA.T03 | BDA Project Configuration Tampering | **3** | BDA Mode | Partially Mitigated |
| CHAT.T02 | Conversation Session Hijacking | **3** | Companion Chat | Mitigated |
| CHAT.T04 | Conversation History Data Exposure | **3** | Companion Chat | Mitigated |
| CHAT.T06 | Client-Supplied Caller Identity on the Agent Streaming Route | **3** | Companion Chat | **Mitigated** — no route reads an identity from the request body |
| FEAT.T04 | Stale or Downgraded Feature Bundle Served to Users | **3** | Feature Platform | Partially Mitigated |
| FEAT.T06 | An Extension Builds Third-Party Code and Model Weights into an In-Account Image | **3** | Feature Platform | Partially Mitigated |
| FEAT.T07 | The Removed Extension Terraform Runner's State Bucket and Role Boundary Still Govern the Extensions It Installed | **3** | Feature Platform | Partially Mitigated |
| FEAT.T08 | Host Values in Parameter Store Can Change Under an Installed Extension | **3** | Feature Platform | Partially Mitigated |
| HITL.T02 | Reviewer-Controlled Drafts Become the Document's Final Output | **3** | Review Queues | Partially Mitigated |
| HITL.T04 | Resolvers Serving Annotator Operations Hold Write Grants on Authorization and Workflow State | **3** | Review Queues | Partially Mitigated |
| HITL.T05 | Bulk Skip All Reviews Releases Unreviewed Output at Scale | **3** | Review Queues | Partially Mitigated |
| HITL.T06 | Routing Rules and Run Options Decide Which Documents a Person Reviews | **3** | Review Queues | Partially Mitigated |
| HOOK.T03 | Inference Hook Result Tampering | **3** | Lambda Hooks | Mitigated |
| HOOK.T05 | Privilege Escalation via Hook IAM Role | **3** | Lambda Hooks | Mitigated |
| HOOK.T08 | Decision Model Answers Set Classification and Confidence Without an Independent Check | **3** | Lambda Hooks | Partially Mitigated |
| HOOK.T09 | `GENAIIDP-*` Grant Lets Configuration Send Document Content to Any Function So Named | **3** | Lambda Hooks | Partially Mitigated |
| MCP.T02 | Malicious Tool Injection | **3** | MCP Integration | Partially Mitigated |
| MCP.T07 | MCP Client Secret Exposure and Credential Mismanagement | **3** | MCP Integration | Mitigated |
| PII.T02 | Redaction Loop / Re-Entrancy via Input-Bucket Writeback | **3** | PII Anonymization | Partially Mitigated |
| PII.T05 | Companion Config-Version Pairing Misconfiguration | **3** | PII Anonymization | Partially Mitigated |
| PII.T06 | Token Vault as a Re-Identification Oracle (tokenize-and-restore mode) | **3** | PII Anonymization | Partially Mitigated |
| PM.T04 | Cross-Step Data Poisoning | **3** | Pipeline Mode | Mitigated |
| PM.T09 | Weaponized Document Exploits a File Parser on the Processing Path | **3** | Pipeline Mode | Partially Mitigated |
| RPT.T04 | Evaluation Data Manipulation | **3** | Reporting/Analytics | Mitigated |
| RPT.T08 | Extended Data Retention via Document Version History | **3** | Reporting/Analytics | Partially Mitigated |
| SDK.T03 | SDK Supply Chain Attack | **3** | SDK/CLI | Mitigated |
| SDK.T05 | Deployment Service Role Is Broad by Design | **3** | SDK/CLI | Partially Mitigated — IAM writes are confined to the stack-name prefix and every created role must carry the required boundary; the service wildcards stay broad |
| SDK.T09 | MCP Credentials Managed with AWS Credentials | **3** | SDK/CLI | Partially Mitigated |
| TEN.T02 | Access-Point Delegation Trusts Every Access Point in the Account | **3** | Tenant Isolation | Partially Mitigated |
| TEN.T03 | An External Grant Source Decides Tenancy | **3** | Tenant Isolation | Partially Mitigated |
| TEN.T04 | The Sign-In Trigger Holds UsersTable Write Under `IdpClaim` | **3** | Tenant Isolation | Partially Mitigated |
| UI.T07 | Security-Header and CSP Divergence Between Hosting Modes | **3** | Web UI | Mitigated |
| WF.T01 | A Service Principal Is Admitted to the Workflow IAM API | **3** | Workflows | Partially Mitigated |
| WF.T02 | A Workflow Definition Directs Model Calls, Queue Messages and Document Processing | **3** | Workflows | Partially Mitigated |
| WF.T03 | Workflows and Cases Are Not Narrowed by Configuration-Profile or Tenant Scope | **4** | Workflows | Partially Mitigated |
| WF.T04 | A DMN Model Carries Code or Exhausts the Engine | **3** | Workflows | Partially Mitigated |
| WF.T06 | Intake Objects, Source Queues and Records Start Cases and Feed Them Data | **3** | Workflows | Partially Mitigated |

### Low Risk (Score 1–2)

| Threat ID | Threat | Risk | Component | Status |
|-----------|--------|------|-----------|--------|
| AGT.T04 | Conversation History Poisoning | **2** | Agent Analysis | Mitigated |
| AUTH.T06 | Cross-Tenant Data Access (Multi-Stack) | **2** | Authentication/RBAC | Mitigated |
| BDA.T02 | BDA Output Format Mapping Errors | **2** | BDA Mode | Mitigated |
| BDA.T05 | S3 Cross-Access via BDA | **2** | BDA Mode | Mitigated |
| FEAT.T02 | Feature Registry Enumeration by Any Authenticated User | **2** | Feature Platform | Accepted |
| FEAT.T05 | Test Set Generator's Model-Written HTML Reaches the Network While Rendering | **2** | Feature Platform | Mitigated |
| HITL.T01 | Queue Listings Show Items Outside the Caller's Profile Scope | **2** | Review Queues | Mitigated |
| HITL.T03 | Review Metadata Reaches Readers Beyond the Queue's Audience | **2** | Review Queues | Partially Mitigated |
| HITL.T07 | The Document History Keeps Review Notes and Edited Values for the Document's Retention | **2** | Review Queues | Partially Mitigated |
| HOOK.T11 | A Hook-Only Profile's Content Reaches a Model Outside the Hook | **2** | Lambda Hooks | Partially Mitigated |
| JOB.T02 | Jobs API Is Outside the Automated Authorization Test Harness | **2** | Jobs API | Partially Mitigated — the stack test asserts the unauthenticated refusal; the per-scope and cross-client cases are untested |
| JOB.T03 | Static Client Secret with No Rotation Mechanism | **2** | Jobs API | Partially Mitigated |
| KB.T03 | Vector Store Data Exposure | **2** | Knowledge Base | Partially Mitigated |
| MCP.T06 | AgentCore Gateway Lifecycle Attacks | **2** | MCP Integration | Mitigated |
| PM.T07 | Few-Shot Example Poisoning | **2** | Pipeline Mode | Mitigated |
| PM.T10 | Caller-Supplied Document Attributes Are Untrusted Metadata Carried to Results | **2** | Pipeline Mode | Partially Mitigated |
| RPT.T01 | Reporting Data Tampering | **2** | Reporting/Analytics | Mitigated |
| RPT.T03 | Glue Catalog Manipulation | **2** | Reporting/Analytics | Mitigated |
| RPT.T09 | Pre-Deployed Test Sets Are Downloaded from Public Dataset Repositories | **2** | Reporting/Analytics | Partially Mitigated |
| SELL.T07 | Product-Existence Oracle | **2** | Seller Entitlement Service | Mitigated |
| TEN.T05 | Tenant Declarations Are an Authorization Input and a Single Point of Failure | **2** | Tenant Isolation | Mitigated |
| UI.T02 | Presigned Upload URL Abuse | **2** | Web UI | Mitigated |
| UI.T04 | Hosting Origin Misconfiguration | **2** | Web UI | Mitigated |
| UI.T05 | Client-Side Configuration Exposure | **2** | Web UI | Mitigated |
| WF.T07 | Case Data and Workflow Resources Outlive Their Use | **2** | Workflows | Partially Mitigated |

## 3. Risk Distribution Summary

```mermaid
pie title Risk Distribution (141 Threats)
    "Critical (8-9)" : 8
    "High (6-7)" : 35
    "Medium (3-5)" : 73
    "Low (1-2)" : 25
```

### By Component

| Component | Critical | High | Medium | Low | Total |
|-----------|----------|------|--------|-----|-------|
| Agent Analysis | 0 | 2 | 3 | 1 | 6 |
| Authentication/RBAC | 0 | 6 | 9 | 1 | 16 |
| BDA Mode | 0 | 0 | 3 | 2 | 5 |
| Companion Chat | 1 | 1 | 4 | 0 | 6 |
| Feature Platform | 1 | 1 | 4 | 2 | 8 |
| Jobs API | 0 | 1 | 0 | 2 | 3 |
| Knowledge Base | 0 | 2 | 1 | 1 | 4 |
| Lambda Hooks | 1 | 2 | 7 | 1 | 11 |
| MCP Integration | 1 | 2 | 3 | 1 | 7 |
| PII Anonymization | 0 | 3 | 4 | 0 | 7 |
| Pipeline Mode | 2 | 1 | 6 | 2 | 11 |
| Reporting/Analytics | 0 | 3 | 3 | 3 | 9 |
| Review Queues | 0 | 0 | 4 | 3 | 7 |
| SDK/CLI | 0 | 3 | 9 | 0 | 12 |
| Seller Entitlement Service | 2 | 3 | 4 | 1 | 10 |
| Tenant Isolation | 0 | 1 | 3 | 1 | 5 |
| Web UI | 0 | 3 | 1 | 3 | 7 |
| Workflows | 0 | 1 | 5 | 1 | 7 |
| **Total** | **8** | **35** | **73** | **25** | **141** |

### By STRIDE Category

A threat may carry more than one STRIDE category, so these counts sum to more
than the threat total.

| STRIDE Category | Threats | Highest Risk |
|----------------|---------|--------------|
| **Spoofing** | 19 | Critical |
| **Tampering** | 61 | Critical |
| **Repudiation** | 9 | High |
| **Information Disclosure** | 59 | Critical |
| **Denial of Service** | 26 | High |
| **Elevation of Privilege** | 50 | Critical |

### Mitigation Status

| Status | Count | Description |
|--------|-------|-------------|
| **Mitigated** | 63 | Controls implemented and verified |
| **Partially Mitigated** | 74 | Some controls in place, additional measures recommended |
| **Open** | 0 | Real gap with no effective control today; none at this release |
| **Accepted** | 4 | Risk accepted with documented rationale |

#### Open items

None of these entries is an open gap: the model has no `Open` threat at this
release. **One is `Partially Mitigated` with its gap named** (JOB.T02: the Jobs API
stack test calls the API and asserts that a request with no token is refused, but no
test presents a single-scope or second-client token). **Two are `Mitigated`** (CHAT.T03, CHAT.T06)
by the chat streaming endpoint verifying the caller's ID token. **Two are `Partially
Mitigated` with a named residual** (SDK.T05, whose IAM writes are confined to the
stack-name prefix under a required permissions boundary while its service wildcards
stay broad; UI.T06, no document-ownership axis). **Three are new in v0.7.0 and
`Partially Mitigated`**, listed because each names who holds an authority the
deployment depends on (SDK.T11, FEAT.T07, FEAT.T08). **One is `Mitigated`** (HOOK.T07),
kept here as the record of what its fix covered rather than as an outstanding item.
A fix still in flight is **not** a control: where a change is open against a gap the
issue is named, but the status stays *Open* until that change merges.

| Threat ID | Threat | Component | Fix in flight |
|-----------|--------|-----------|---------------|
| CHAT.T03 | Chat Streaming Function URL — Missing Group and Session-Ownership Enforcement | Companion Chat | Closed: ID token verified, session owner recorded |
| CHAT.T06 | Client-Supplied Caller Identity on the Agent Streaming Route | Companion Chat | Closed: no body identity is read |
| HOOK.T07 | `onError: fail` Does Not Halt the Workflow at Six of Seven Hook Points | Lambda Hooks | #919 |
| JOB.T02 | Jobs API Is Outside the Automated Authorization Test Harness | Jobs API | Partially Mitigated: the stack test asserts the unauthenticated refusal; the scope and cross-client cases are untested |
| SDK.T05 | Deployment Service Role Is Broad by Design | SDK/CLI | #927 closed; residual is the broad service wildcards |
| UI.T06 | Object reads carry no document **ownership** axis (the profile axis is enforced) | Web UI | #1033 — partial, now Partially Mitigated |
| SDK.T11 | A Writer of the Artifacts Bucket or an Image Repository Changes the Code a Stack Runs | SDK/CLI | Partially Mitigated: digest pins prove a stack deploys what its template names, not who wrote it; restrict who can write the bucket and any external repository |
| FEAT.T07 | The Removed Extension Terraform Runner's State Bucket and Role Boundary Still Govern the Extensions It Installed | Feature Platform | Partially Mitigated (runner removed in 0.7.1): limit who can write its retained state bucket |
| FEAT.T08 | Host Values in Parameter Store Can Change Under an Installed Extension | Feature Platform | Partially Mitigated: restrict `ssm:PutParameter` on the host's parameters |

## 4. Top Priority Threats

Ranked by risk score, then by how much work remains (Open → Partially Mitigated → Mitigated):

| Priority | Threat ID | Description | Risk Score | Status |
|----------|-----------|-------------|------------|--------|
| 1 | PM.T01 | Prompt Injection via Document Content | 9 | Partially Mitigated |
| 2 | CHAT.T01 | Prompt Injection via Chat Messages | 9 | Mitigated |
| 3 | SELL.T02 | Spoofed Buyer Identity in the Request Body | 9 | Mitigated |
| 4 | FEAT.T01 | Feature UI Bundle Executes Unsandboxed in the Host Origin | 8 | Partially Mitigated |
| 5 | HOOK.T02 | Data Exfiltration via Post-Processing Hook | 8 | Partially Mitigated |
| 6 | MCP.T01 | Data Exfiltration via MCP Tools | 8 | Partially Mitigated |
| 7 | PM.T06 | Configuration Tampering | 8 | Mitigated |
| 8 | SELL.T05 | Signing-Key Compromise or Trust Re-Pointing | 8 | Mitigated |
| 9 | CHAT.T03 | Chat Streaming Function URL — Missing Group and Session-Ownership Enforcement | 6 | **Mitigated** (ID token verified, session owner recorded) |
| 10 | HOOK.T07 | `onError: fail` Does Not Halt the Workflow at Six of Seven Hook Points | 6 | **Mitigated** (#919 closed) |
| 11 | UI.T06 | Object Reads Carry No Document Ownership Axis | 6 | **Partially Mitigated** (#1033; residual is the missing ownership axis) |
| 12 | AUTH.T07 | Config-Version Scope Bypass (Fail-Open Scope Lookup) | 6 | Partially Mitigated |
| 13 | AUTH.T16 | Per-Object Authorization Is Opt-In Per Resolver (Default Deny Covers the Group Floor Only) | 6 | Partially Mitigated (#928 closed; per-object checks remain opt-in) |
| 14 | FEAT.T03 | Feature Stack IAM Privilege and Host Resource Access | 6 | Partially Mitigated |
| 15 | TEN.T01 | Cross-Tenant Access in a Shared Stack | 6 | Partially Mitigated |
| 16 | SDK.T06 | Terraform Working Directory and State Disclosure | 6 | Partially Mitigated |

## 5. Recommendations

### Immediate Actions

These are code/config changes, not documentation work, and are ordered by
effort-to-value:

1. **Run the chat streaming Function URL cells (CHAT.T03 + CHAT.T06)** — the
   endpoint now verifies the caller's Cognito ID token, applies the
   Admin/Author/Viewer group on `/chat/agent` and the group floor on
   `/chat/document`, and checks each session id against its recorded owner before
   any memory or history loads. `make api-test` has cells for this transport
   (`run_chat_session_idor_suite`), which report only when the suite runs against
   a deployment.
2. **Document ownership for read scoping (UI.T06)** — give documents a per-user
   ownership attribute (tenancy is now expressed through tenant declarations and
   `TenantIsolationMode: Strict`) and derive the permitted key from it, instead of trusting the
   supplied `s3Uri`. Three of the four controls this needs are in place (#1033): the
   Identity Pool role is narrowed to no S3 at all, so every document read is an API
   call; the bucket allow-list fails closed; and all three axes the product records
   are derived from the caller rather than trusted — a `config_revisions/<profile>/`
   key against `allowedConfigVersions`, a Test Set bucket key against
   `allowedTestSets`, and, on the document buckets, the owning document's
   `ConfigVersion` against `allowedConfigVersions`. What is left is that the profile
   axis is the only per-**document** axis there is, and it narrows a *scoped* caller
   only: with scoping opt-in per user, a caller whose scope is unset still reads any
   document. Supplying an ownership axis is a data-model change and not a check,
   which is why this stays on the list. It also bounds RPT.T08 and PII.T05.
3. **Jobs API scope-negative test (JOB.T02)** — the stack test now asserts the
   unauthenticated refusal; add a read-only and a write-only client, each refused
   on the other route, and a second client refused another client's job, so the
   gate asymmetry with the UI API closes.
4. **Deployment service role (SDK.T05)** — the shipped role's IAM writes and
   `iam:PassRole` are confined to names starting with `ManagedStackNamePrefix`,
   every role it creates or re-permissions must carry the
   `CreatedRolePermissionsBoundaryArn` boundary, and removing a boundary is denied
   (**issue #927**, closed). Its service wildcards stay broad by design, so treat
   `iam:PassRole` on the role as authority over every resource of those services,
   and set the stack's `PermissionsBoundaryArn` to the same boundary.
5. **Per-object authorization by construction (AUTH.T16)** — the dispatcher's
   default deny (**issue #928**, closed) covers the group floor; the checks narrower
   than it (scope, ownership, review-queue eligibility) are still hand-written per
   resolver, and the 403 mapping still keys partly on error-message prefixes. A
   shared per-object primitive, or an `object_scoped_roles` cell for every operation
   whose group list admits a scoped role, is the structural fix behind items 1–3:
   each of those is an instance of a check that was simply not written.

### Next Actions (Critical/High Risk, Partially Mitigated)

1. **Feature bundle integrity (FEAT.T01, FEAT.T04)**: record a SHA-384 digest of
   each `ui-bundle.js` at install time and set `script.integrity` in
   `FeatureLoader` — the single highest-value hardening for the Feature Platform,
   converting silent bundle substitution into a blocked load
2. **MCP Data Exfiltration (MCP.T01)**: Implement VPC egress controls for MCP Lambda functions; establish MCP agent security review process
3. **Post-Processing Hook Exfiltration (HOOK.T02)**: Document customer-side VPC and egress control requirements; provide reference architecture for secure hook deployment
4. **SDK Credential Management (SDK.T01, SDK.T02)**: Implement credential helper integration; provide secure automation pipeline templates
5. **Hook IAM Scoping (HOOK.T05, MCP.T04)**: Publish IAM role templates for hook Lambdas with least-privilege configurations
6. **XSS defense-in-depth (UI.T01)**: `script-src` carries no scheme source,
   `'unsafe-inline'` or `'unsafe-eval'`, and Monaco is served from the web UI's own
   origin, so neither `script-src` nor `style-src` names a third-party host
7. **Ground-truth change visibility (RPT.T07)**: surface/alert on baseline
   `_editHistory` mutations for high-value test sets
8. **Log redaction (AUTH.T15)**: every resolver now applies the one canonical
   denylist (**issue #921**, closed). What remains is that it matches key names,
   so a credential under an unlisted key or in free text is logged; value-shaped
   detection for the highest-risk patterns (bearer tokens, JWTs, access-key ids)
   would cover that. The image bootstrap's log group is the one log group of the
   main stack left on default encryption, because the deployment's key waits for
   the checks that function answers
9. **Config-version scope residuals (AUTH.T07)**: every REST consumer now uses the
   one fail-closed lookup in `idp_common/config_scope.py`, which prefers the
   immutable Cognito `sub` over the email it can diverge from (see
   [`docs/external-idp.md`](../../../docs/external-idp.md)). What remains is to
   reach the rows the `sub` back-fill cannot match, to give the class gate a rule
   about the matcher, and to bring `idp_common/testset_scope.py` (the
   `allowedTestSets` axis) onto the same `sub` join. Chat-with-Document on the
   streaming transport is scoped the same way as on the REST path: the endpoint
   forwards the email and sub of the ID token it verifies
10. **External-IdP group mapping (AUTH.T13)**: keep group assignment sourced from
   provider claims the user cannot edit. All five roles are now mappable
   (**issue #968**); what remains is to set `ExternalIdPAnnotatorGroupName` on any
   federated deployment that uses annotators, since at its empty default
   `Annotator` is managed outside the IdP's joiner/leaver process
11. **Tenant isolation in a shared stack (TEN.T01, TEN.T02, TEN.T04)**: deploy a
   shared stack with `TenantIsolationMode=Strict` and run `idp-cli tenancy audit`
   first, since under the defaults an unscoped non-Admin is unrestricted; restrict
   `s3:CreateAccessPoint` and `s3:PutAccessPointPolicy` to the access point
   deployer before switching (the SCP in
   [Multi-Tenant Isolation](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/docs/multi-tenancy.md)), because the bucket
   policies delegate to every access point the account owns; and condition the
   sign-in trigger's UsersTable `UpdateItem` on the scope attributes under
   `IdpClaim`

12. **Who can write the release and the host values (SDK.T11, FEAT.T08)**: the
   artifacts bucket holds both the templates and the images and web UI they name by
   digest, so write access to it, and to any repository named by
   `ExternalImageRepositoryUri`, is authority over the code of every stack deployed
   from it; publish with `iam-roles/publisher` or a role no broader. Restrict
   `ssm:PutParameter` on `parameter/idp/<StackName>/*` to the principals that deploy
   the host, because installed extensions take the host's identity from those values
   and `idp-cli` and the SDK locate the deployment's state machine, queue, tables and
   functions from them
13. **What the removed extension Terraform runner left (FEAT.T07)**: on a Terraform
   host that used the runner, keep `EnableExtensionTerraformRunner` as it was, limit
   who can write the runner's retained state bucket, and manage the extensions it
   installed with `idp-feature-cli deploy --terraform --terraform-state runner`,
   because that state decides what their next update or uninstall does and the
   fallback boundary on the roles it created allows data access to the host's
   buckets and tables
14. **Data residency of the model choice (PM.T11)**: deny `global.` inference
   profiles at the account level where residency matters, and review the account's
   Bedrock data-retention mode before enabling a model that requires one

### Ongoing Monitoring

1. **Prompt Injection Detection**: Monitor evaluation metrics for accuracy degradation that may indicate ongoing prompt injection attacks
2. **Authorization Audit**: Periodic review of resolver-Lambda authorization checks for completeness — automated by `make api-test-static` (drift + missing-check scan) and `make api-test` (live op×role matrix)
3. **Athena Query Monitoring**: Alert on unusual query patterns or data volumes
4. **Agent Usage Monitoring**: Track agent tool invocation patterns for anomalies
