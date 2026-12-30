# Jobs API (Machine-to-Machine) — Threat Analysis

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 1.3 |
| **Last Updated** | 2026-12-25 |
| **Applies to release** | v0.7.1 |
| **Feature** | Jobs REST API (`EnableJobsApi=true`) |
| **Classification** | Internal |

> **A second authentication realm.** The Jobs API authenticates against a
> separate Cognito user pool with OAuth `client_credentials` clients that are
> *not* subject to the Cognito group RBAC model the rest of the threat model
> assumes, which is why it is modelled on its own.

## 1. Feature Overview

`EnableJobsApi=true` stands up a machine-to-machine batch submission API
**in addition to** the Web UI (it does not remove the UI — that is the separate
`idp-cli deploy --headless` template transform). It provides:

- A **PRIVATE** API Gateway REST API with `/jobs` endpoints
- A **separate Cognito user pool** (`ApiUserPool`) with a `client_credentials`
  app client and a `GenerateSecret: true` client secret
- OAuth scopes `idp-api/jobs.read` and `idp-api/jobs.write`
- Supporting Lambdas: `ApiHandlerFunction` (`POST /jobs`, `GET /jobs/{job_id}`), `BatchPreProcessorFunction` (unpacks an uploaded `.zip` from the Staging bucket into the Input bucket) and `JobTracker` (packages `results.zip`)

> **Parameter rename (v0.6.2, breaking).** `EnableHeadless` → `EnableJobsApi`.
> Existing stacks must supply the new name on their next update.

## 2. Architecture

```mermaid
flowchart TD
    M2M[Machine Client] -->|"client_credentials grant<br/>client_id + secret"| Pool[Cognito ApiUserPool<br/>SEPARATE from Web UI pool]
    Pool -->|"access token, scope jobs.read|jobs.write"| M2M
    M2M -->|"POST /jobs + Bearer"| VPCe[VPC Endpoint]
    VPCe --> API["API Gateway PRIVATE<br/>resource policy: Deny unless<br/>aws:SourceVpce matches"]
    API -->|Cognito authorizer| Pool
    API --> Handler[ApiHandlerFunction]
    Handler --> S3[(S3 Input Bucket)]
    S3 --> Pipeline[Normal processing pipeline]
```

**Required parameters**: `EnableJobsApi=true` requires VPC parameters
(`JobsApiRequiresVPC` rule) and an `ApiGatewayVpcEndpointId`.

The method-level scopes are declared in `template.yaml`: `POST /jobs` requires
`idp-api/jobs.write` and `GET /jobs/{job_id}` requires `idp-api/jobs.read`
(`AuthorizationScopes` on each method), while the default `ApiAppClient` is
allowed both. The `--headless` template transform keeps the Jobs API.

## 3. Threat Analysis

### JOB.T01: Jobs API Clients Bypass the Cognito Group RBAC Model

| Attribute | Value |
|-----------|-------|
| **Threat ID** | JOB.T01 |
| **Category** | STRIDE: Elevation of Privilege |
| **Description** | The Jobs API authenticates against its **own** Cognito user pool (`ApiUserPool`), entirely separate from the Web UI's `UserPool`. Its clients are OAuth `client_credentials` principals with **scopes**, not Cognito **groups**. Consequently none of the authorization machinery this threat model documents for the UI API applies: there are no Admin/Author/Reviewer/Viewer groups, no `allowedConfigVersions` config-version scoping, and no per-operation resolver group checks. A principal holding a `jobs.write` token can submit documents for processing without being any named user, and its submissions are not constrained to a configuration version. |
| **Attack Vector** | An attacker who obtains the client id + secret (from CI configuration, a `.env` file, a build log, or an over-shared secrets store) mints tokens indefinitely and submits arbitrary documents for processing, or reads the status and results of jobs created by the same app client via `jobs.read`. |
| **Impact** | Unauthorized document submission and processing (cost amplification, injection of adversarial documents that reach the models — PM.T01), and disclosure of job metadata. Not bounded by config-version scope, so a compromised client is not limited to one tenant's configuration the way a scoped UI user is. |
| **Likelihood** | Low (requires the client secret **and** network position inside the VPC) |
| **Severity** | High |
| **Affected Components** | `ApiUserPool`, `ApiResourceServer`, `ApiAppClient`, `ApiGateway` (PRIVATE), `ApiHandlerFunction` |
| **Mitigations** | The API is **`EndpointConfiguration: PRIVATE`** with a resource policy that **denies** any invocation whose `aws:SourceVpce` does not match the supplied VPC endpoint — so the endpoint is not reachable from the internet at all, and a leaked secret alone is insufficient without network access. Scopes are **separated by intent** (`jobs.read` vs `jobs.write`), so a read-only integration need not hold write capability. The feature is **off by default** (`EnableJobsApi=false`) and, when enabled, is guarded by a CloudFormation rule requiring VPC parameters. The separate user pool means a Jobs API secret compromise does **not** grant Web UI access or expose human user accounts. A job is readable only by the app client that created it: `POST /jobs` records the creating principal, and another client's job, or a caller with no resolvable principal, gets 404. |
| **Residual risk / recommendation** | The two-realm design is deliberate and sound, but it must be **documented as such** so operators do not assume UI RBAC covers this path. A single shared client with both scopes is the default shape; recommend (1) issuing separate clients per integration with the narrowest scope, (2) rotating the client secret on a schedule, and (3) noting explicitly in the deployment docs that Jobs API submissions are **not** config-version scoped. With the single default client every integration shares one principal, so per-job read scoping separates nothing until separate clients are issued, and job records written before the creating principal was recorded are readable by any authenticated caller. |
| **Evidence** | `src/lambda/api_handler/test_index.py::TestGetJob::test_get_job_different_principal_returns_404`; `src/lambda/api_handler/test_index.py::TestGetJob::test_get_job_missing_principal_returns_404`; `src/lambda/api_handler/test_index.py::TestGetJob::test_get_job_legacy_record_without_created_by_is_readable`; UNVERIFIED: the citations cover per-principal read scoping; the endpoint policy and scope separation are not matched to a test |

### JOB.T02: Jobs API Is Outside the Automated Authorization Test Harness

| Attribute | Value |
|-----------|-------|
| **Threat ID** | JOB.T02 |
| **Category** | STRIDE: Elevation of Privilege (detection gap) |
| **Description** | `make api-test` / `make api-test-static` derive their operation universe from the UI dispatcher (`FIELD_FUNCTION_MAP` ∪ `ddb_direct._HANDLED` ∪ `FIELD_ALIASES`) and drive `POST /op/{field}`. The Jobs API's `/jobs` routes are **not** in that universe, so neither the static scan nor the live group and scope matrix asserts their authorization behavior. A regression that dropped a route's method-level scope requirement, or that let one app client read another's job, would not fail either of them. |
| **Attack Vector** | Not directly attackable — this is a **detection** gap that allows another defect to ship undetected. |
| **Impact** | An authorization regression on the Jobs API reaches production without a failing test, unlike the equivalent regression on the UI API. |
| **Likelihood** | Low |
| **Severity** | Medium |
| **Affected Components** | `scripts/test_api_rbac.py`, `scripts/sdlc/scan_api_rbac.py`, `scripts/api_rbac_expectations.yaml`, `scripts/sdlc/jobs_api_probe.py` |
| **Mitigations** | The Jobs API surface is **small and static** (two `/jobs` routes, against the UI API's full operation set), so the review burden is low and drift is unlikely. Authorization is enforced by the API Gateway Cognito authorizer plus method-level `AuthorizationScopes` in the template — declarative IaC rather than per-resolver imperative code, which is the class of defect the UI harness exists to catch (AUTH.T08). **A live call of the API (v0.7.0).** The `jobsapi` deploy-variant probe (`make stacktest-jobsapi`, and the weekly variant-probe schedule while that schedule is active) deploys a short-lived Lambda into the stack's private subnets, calls the private API from there with a client-credentials token for the stack's `ApiAppClient`, and checks the create, get, unknown-job, non-zip, server-error and no-token answers: a request with no token must be refused 401 by the Cognito authorizer, the creating client must read its own job, and a server error must be the fixed message with a request id and none of the underlying error. The handler's per-principal read scoping (another client's job answers 404) is unit-tested. |
| **Residual risk / recommendation** | What is now tested live is **authentication** (a missing token is refused) and the owner's own read; what is **not** tested is the scope and ownership half of authorization. The probe's token carries both scopes, so no test presents a `jobs.read`-only token to `POST /jobs` or a `jobs.write`-only token to `GET /jobs/{job_id}`, and none presents a second client's token, a token from the Web UI's user pool, or an expired token; dropping a method's `AuthorizationScopes` would therefore pass every gate. The probe runs by hand or on the weekly schedule, not on a merge request, so a regression it does catch surfaces up to a week later. Recommend adding a read-only and a write-only client (or one per scope) to the probe and asserting each is refused on the other route, and a second client asserting the 404 on another client's job. |
| **Evidence** | `scripts/sdlc/tests/test_jobs_api_probe.py::test_an_unauthenticated_call_must_be_refused`; `scripts/sdlc/tests/test_jobs_api_probe.py::test_the_documented_answers_pass`; `src/lambda/api_handler/test_index.py::TestGetJob::test_get_job_different_principal_returns_404`; `make stacktest-jobsapi`; UNVERIFIED: the probe's offline tests check its request list and its verdicts, not a deployed API; nothing in this review ran the probe against a stack, and no test covers the method-level scopes |

### JOB.T03: Static Client Secret with No Rotation Mechanism

| Attribute | Value |
|-----------|-------|
| **Threat ID** | JOB.T03 |
| **Category** | STRIDE: Spoofing |
| **Description** | `ApiAppClient` is created with `GenerateSecret: true`. The client id/secret pair is long-lived, has no built-in rotation or expiry, and is typically stored in a CI system or application configuration to mint tokens. Unlike a human user's credentials, there is no MFA, no password policy, and no global sign-out equivalent. |
| **Attack Vector** | Secret leaks via source control, CI logs, container image layers, or an over-broad secrets-store grant; the holder mints valid tokens until the secret is manually rotated. |
| **Impact** | Persistent unauthorized access at the granted scopes for as long as the secret remains valid — potentially indefinitely, since nothing forces rotation. |
| **Likelihood** | Low |
| **Severity** | Medium |
| **Affected Components** | `ApiAppClient`, consuming integrations |
| **Mitigations** | Access tokens minted from the secret are themselves short-lived. The PRIVATE endpoint means the secret is unusable without VPC network position (the dominant compensating control — see JOB.T01). Rotation is possible at any time by updating the client. CloudTrail records token issuance and API invocations for detection. |
| **Residual risk / recommendation** | Document a rotation procedure and cadence; prefer sourcing the secret from AWS Secrets Manager with automatic rotation over embedding it in CI configuration. Consider per-integration clients so one leak has a bounded blast radius and can be revoked independently. |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target |

## 4. Security Controls Summary

| Control | Implementation | Threats Mitigated |
|---------|---------------|-------------------|
| **PRIVATE endpoint + VPCe resource policy** | `Deny` unless `aws:SourceVpce` matches; no internet reachability | JOB.T01, JOB.T03 |
| **Separate authentication realm** | Dedicated `ApiUserPool`; a Jobs API compromise does not reach the Web UI or human accounts | JOB.T01 |
| **Scope separation** | `idp-api/jobs.read` vs `idp-api/jobs.write` | JOB.T01 |
| **Off by default** | `EnableJobsApi=false`; VPC parameters required when enabled (`JobsApiRequiresVPC`) | JOB.T01 |
| **Short-lived access tokens** | Cognito `client_credentials` token TTL | JOB.T03 |
| **Deploy-variant stack test** | `make stacktest-jobsapi` (and the weekly variant probe) calls the private API from inside its VPC with a client-credentials token: create, get, unknown job, non-zip, server error and no token (401). It does not test the method-level scopes or another client's token | JOB.T02 (partial) |
| **Audit logging** | CloudTrail; the handler logs each job it creates or reads and each principal mismatch | All |
| **Error disclosure** | A failed AWS call or an unexpected error answers with a fixed message and the Lambda request id, and the full error goes to the function's log only, on both routes (from v0.7.0 a failed DynamoDB read in `GET /jobs/{job_id}` is answered with the same 500 rather than API Gateway's 502); a library `ValueError` keeps its 400 status with a fixed message, and only the handler's own validation text is returned (`src/lambda/api_handler/test_index.py::TestErrorResponsesCarryNoServiceDetail`) | JOB.T01 |

## 5. Open Items

| Item | Threat | Status |
|------|--------|--------|
| Jobs API submissions are not config-version scoped | JOB.T01 | **Accepted by design** — document explicitly so UI RBAC is not assumed to apply |
| No scope-negative or cross-client test of the Jobs API | JOB.T02 | **Partially Mitigated** — the stack test now calls the API and asserts the no-token 401; a read-only and a write-only client, and a second client, remain to be added |
| Client secret rotation not automated or documented | JOB.T03 | **Open** — recommend Secrets Manager + per-integration clients |
