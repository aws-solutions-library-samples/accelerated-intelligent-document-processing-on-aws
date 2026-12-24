# Web UI — Threat Analysis

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 3.3 |
| **Last Updated** | 2026-12-22 |
| **Applies to release** | v0.7.0 |
| **Feature** | Web UI (React SPA) |
| **Classification** | Internal |

## 1. Feature Overview

The Web UI is a React single-page application (SPA) built with Cloudscape and Vite, providing:
- **Configuration management**: Create/edit document processing configurations via visual editor
- **Document upload**: Upload documents (or bundled samples) for processing
- **Processing monitoring**: Status tracking via **polling** the REST API
- **Results viewer**: View extracted data, confidence, geometry, and processing outputs
- **Human review (HITL)**: Review queues and the legacy review portal — claim, correct, answer a queue's questionnaire, and complete, reroute, reject, release or send back; an Admin's Skip review; the Document List's **Review** menu (Start Review, Release Review, Send to review, Skip All Reviews for a selection); **Home › Jobs** for bulk Skip All Reviews jobs; the per-user Inbox; **Reports › History** on Document Details and the edit page (Timeline, Field Edits, Review Results) (see `review-queues.md`)
- **Agent chat**: Companion Chat and Chat-with-Document (SSE streaming)
- **Test Studio**: Test sets, document browser, ground-truth visual editor; **Add to test set** from the Document List (Admins), which opens Test Studio's "From processed documents" dialog and calls the same `addDocumentsToTestSetByKey` operation
- **Discovery**: AI-assisted configuration generation from sample documents
- **Document version history**: View/compare/delete prior processing runs
- **Configuration Profiles**: a list page and a page per profile; Activate, Delete, BDA sync and RuleJSON generation are offered only to the roles that may perform them, and a refusal is shown when one happens
- **Landing navigation**: with `DefaultFeatureId` set, `LandingFeatureGroups` gives listed non-Admin groups a reduced side navigation; it changes no route or API permission, and pages outside a role's navigation show an access notice. Both are affordances, and every check is repeated server-side
- **Extensions**: Host surface for installed Feature Platform extensions. An extension's bundle URL is relative to the UI's own page, so it loads under either hosting mode. On a Terraform deployment the extension pages show the Terraform root configuration and commands instead of a CloudFormation console link, and with `EnableExtensionTerraformRunner=true` an Admin can start an in-account install, update or uninstall run and watch its log (the three Admin-only `*ExtensionTerraform*` operations; the runner is modelled in `feature-platform.md`). The main stack's **Update** link lists the installed extensions that read host values and opens the console only after an Admin acknowledges that those extensions may keep old values. These are affordances; the operations behind them are checked server-side
- **Administration**: User management, model limits, service tier configuration, the **MCP Configuration** page (Admin-only MCP service credentials; the secret is shown once, see `mcp-integration.md`)

## 2. Architecture

The UI is served by **one of two mutually exclusive hosting modes**, and talks
to the backend over **two transports**.

```mermaid
flowchart TD
    Browser[Browser]

    subgraph Hosting[Hosting: pick ONE]
      CF[CloudFront + OAC<br/>WebUIHosting=CloudFront]
      AGH["API Gateway S3 proxy<br/>WebUIHosting=APIGateway<br/>GET / and /{proxy+} AuthorizationType:NONE"]
    end

    Browser -->|HTTPS| CF --> S3UI[S3 UI Bucket]
    Browser -->|HTTPS| AGH --> S3UI

    Browser -->|Auth| Cognito[Cognito User Pool]
    Browser -->|"JWT: POST /op/{field}"| APIGW[API Gateway REST + optional WAF]
    APIGW -->|authenticate only| Cognito
    APIGW --> Disp[Dispatcher Lambda] --> Resolvers[Resolver Lambdas]

    Browser -->|"SigV4 + ID token SSE: POST /chat/*"| FURL[Lambda Function URL]

    Browser -->|Presigned PUT| S3Input[S3 Input Bucket]
    Browser -->|Presigned GET| S3Any[S3 stack buckets]

    Browser -->|"script src same-origin"| FeatBundle[Feature ui-bundle.js]
```

**How the UI reaches the bucket (v0.7.0).** A deployed stack builds nothing. The
publisher builds `src/ui` once per release, with no stack value in it, and uploads
it to the artifacts bucket as `webui/webui-<hash>.zip` with a manifest listing every
file's path, size, SHA-256, content type and cache class. The stack's
`WebUIDeployment` custom resource (`WebUIDeployerFunction`,
`src/lambda/webui_deployer/`) copies it into the Web UI bucket, writes
`runtime-config.json` beside `index.html` from the stack's values (user pool and
client, identity pool, API and streaming URLs, Region, settings parameter and
sign-in options), and under CloudFront hosting invalidates `index.html` and
`runtime-config.json`. The browser fetches that file before the UI starts and shows
an error page if it is missing or invalid. Hashed assets under `assets/` and the
Monaco editor's files under `monaco/<version>/` are served
`public, max-age=31536000, immutable`, everything else `no-cache`, and the API
Gateway S3 proxy now forwards that `Cache-Control` header. With API Gateway hosting
`GET /api` and `GET /api/` answer a 302 to `/api/index.html`. The Web UI bucket is
SSE-KMS with the deployment's key (#2626). Through 0.6.18 each stack built the UI
in its own CodeBuild project, with the stack's values compiled into the bundle;
that project, its role and its custom resource are gone.

## 3. Threat Analysis

### UI.T01: Cross-Site Scripting (XSS)

| Attribute | Value |
|-----------|-------|
| **Threat ID** | UI.T01 |
| **Category** | STRIDE: Tampering, Information Disclosure |
| **Description** | Document processing results displayed in the UI could contain malicious HTML/JavaScript. If results are rendered without proper sanitization, XSS could execute in the user's browser. Document-derived content is inherently attacker-influenced: an uploaded document's text, extracted field values, class names, summaries, and model-generated `confidence_reason` strings all reach the DOM. |
| **Attack Vector** | Upload a document containing XSS payloads in text content; extracted values containing script tags are rendered in the results viewer, section tables, processing-issue popovers, markdown panes, or another user's Inbox, where a message body interpolating the uploaded file name is rendered through `SafeMarkdown` (HITL.T03). Secondary vector: a prompt-injected model response (PM.T01) emits an active payload into a field the UI renders as markdown/HTML. |
| **Impact** | Session token theft, unauthorized API calls from the user's browser (with their full role), data exfiltration |
| **Likelihood** | Medium |
| **Severity** | High |
| **Affected Components** | Web UI (React), results viewer, configuration editor, markdown/SafeMarkdown renderers, feature UI bundles |
| **Mitigations** | Stored documents open in the browser only for passive types (PDF, raster images, plain text, CSV, Markdown, JSON); every other type is served as an attachment, and XML, SVG, HTML and script types are served as `application/octet-stream`, so an uploaded active document does not render on the bucket origin. React JSX auto-escaping is the primary control; document-derived markdown is routed through a `SafeMarkdown` renderer. **CSP is a partial control only** — see the residual risk below. Tokens are held in memory/session storage rather than cookies, so there is no cookie-theft path, but an XSS payload can still call the API as the user. The ZAP DAST probe (`make stacktest-zap`) checks response headers; in CI it runs on the weekly variant-probe schedule, not on every build or merge request, and it reports rather than gates. |
| **Residual risk** | The shipped CSP is a partial anti-XSS control. `script-src` is `'self'`, with neither `'unsafe-inline'` nor `'unsafe-eval'`, in both hosting modes, so an inline `<script>` element, an inline event-handler attribute, a `javascript:` URL and string evaluation (`eval`, `new Function`) do not run. The policy admits script from one source, the page's own origin, which includes every installed feature's same-origin UI bundle (FEAT.T01) and the Monaco editor, which the UI build copies into `monaco/<version>/vs/` beside `index.html` so that `@monaco-editor/react` loads it from there. `object-src 'none'`, `base-uri 'none'`, `form-action 'self'`, `frame-ancestors`, and a hostname-restricted `connect-src` (`'self'`, `https://*.amazonaws.com`, `https://*.amazoncognito.com`, `https://*.on.aws`, `https://*.s3-accelerate.amazonaws.com`, `wss://*.amazonaws.com`, and `ws://localhost:*` for the local development server) are further hardening (they block plugin execution, base-tag hijacking, and `fetch`/`XHR`/WebSocket exfiltration). The resource directives name specific sources: `default-src 'self'` is set, `style-src` allows `'self'`, inline styles (`'unsafe-inline'` remains there, because Monaco adds `<style>` elements at runtime and the markdown print view writes one, and neither takes a nonce), `font-src` is `'self' data:`, `media-src` is `'self'`, `worker-src` is `'self' blob:` (Monaco starts its language workers from same-origin `blob:` URLs, and the pdf.js worker is a same-origin asset), and `img-src`/`frame-src` allow `'self'`, `data:` (plus `blob:` for images) and `https://*.amazonaws.com`, the S3 hosts presigned URLs use. That last source is the whole of `amazonaws.com` rather than this deployment's buckets, so CSP alone does not limit a page load to the deployment's own buckets; rendered markdown is held to them by `SafeMarkdown` (`src/ui/src/components/common/safe-markdown-policy.ts`), which loads an image only from a `data:image/` URL, a `blob:` URL of the page's own origin, the page's own origin, or an S3 URL for one of the deployment's own buckets, shows any other image as a link, removes `<style>` elements with their text, renders no `srcset`, `<picture>` or `<source>`, and keeps a `style` attribute only for layout and typography properties whose value cannot name a resource. Rendered markdown still admits external `http(s)` links, which navigate only when the user follows them; printing a report writes the document name as text. React escaping remains the control of record for UI.T01; the CSP is defence in depth behind it. **See also UI.T07: the same policy is now emitted in `WebUIHosting=APIGateway` mode too.** |
| **Evidence** | `nested/api-resolvers/src/lambda/get_file_contents_resolver/test_index.py::test_script_bearing_types_are_forced_to_download`; `src/ui/src/components/common/__tests__/SafeMarkdown.test.tsx::SafeMarkdown loads nothing from another origin`; `src/ui/src/components/common/__tests__/markdown-surfaces.test.ts::markdown and raw HTML reach the page only through SafeMarkdown`; `scripts/tests/test_csp_policies_in_sync.py::test_every_fetch_directive_names_specific_sources`; `scripts/tests/test_csp_policies_in_sync.py::test_script_src_admits_no_inline_or_evaluated_script`; UNVERIFIED: the citations cover the markdown renderer and the content policy; JSX escaping and token storage are not covered by a dedicated test |

### UI.T02: Presigned Upload URL Abuse

| Attribute | Value |
|-----------|-------|
| **Threat ID** | UI.T02 |
| **Category** | STRIDE: Spoofing, Tampering |
| **Description** | S3 presigned URLs for document upload could be shared or reused to upload documents without re-authenticating |
| **Attack Vector** | Intercepted or shared presigned PUT URL used to upload documents outside the normal authentication flow |
| **Impact** | Unauthorized document upload, processing of malicious documents, storage/processing cost abuse |
| **Likelihood** | Low |
| **Severity** | Medium |
| **Affected Components** | S3 Input Bucket, `upload_resolver` |
| **Mitigations** | Minting the URL requires the **Admin/Author** group (enforced server-side in `upload_resolver`); `uploadDocument` mints only for the Input, Output and Evaluation Baseline buckets, and an Output or Baseline key must sit beneath a tracked document that is in the caller's profile scope; in the Output bucket it writes only a page's text, and refuses that for a document in a review queue; it writes no Evaluation Baseline object of a Test Studio run's document; and when it puts document attributes in a sidecar it signs the sidecar's SHA-256 into the upload, and intake uses the sidecar only if it still matches; upload file names must be plain names (no `/`, `\`, `.`, `..` or control characters), and the resolver's role cannot write the Configuration or Test Set buckets; short expiration; S3 bucket lifecycle policies; the concurrency counter and SQS bound runaway processing. Trailing-slash pseudo-object keys are skipped by the Queue Sender so console "folder" artifacts don't start executions. |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target |

### UI.T03: UI API Abuse (REST dispatcher)

| Attribute | Value |
|-----------|-------|
| **Threat ID** | UI.T03 |
| **Category** | STRIDE: Tampering, Information Disclosure, Denial of Service |
| **Description** | The UI API is a **single API Gateway REST route** — `POST /op/{field}` — fronted by a Cognito authorizer that **only authenticates**. Any authenticated user can name *any* routable operation in the path (the list is `operations` in `scripts/api_rbac_expectations.yaml`). The dispatcher applies a field-level group floor from a generated manifest before routing and refuses an undeclared operation (AUTH.T16), so a caller outside an operation's declared groups is refused there; every narrower decision — configuration-profile and test-set scope, ownership, review-queue eligibility — is made inside the resolver, so an operation whose resolver omits one is reachable by every caller its group list admits. Separately, a caller can drive high request volume or expensive operations (bulk list/scan ops, agent invocations) to degrade the API or run up model cost. |
| **Attack Vector** | An authenticated low-privilege user (e.g. Reviewer/Viewer) enumerates operation names from the JS bundle or `schema.graphql` and calls privileged ones directly with `curl`, bypassing UI navigation gating; or floods a costly operation. |
| **Impact** | Privilege escalation / unauthorized data access where a server-side check is missing; API performance degradation; Bedrock cost amplification |
| **Likelihood** | Medium |
| **Severity** | High |
| **Affected Components** | API Gateway REST API, `http_api_dispatcher`, all resolver Lambdas, `ddb_direct` handlers |
| **Mitigations** | **The dispatcher's default-deny group floor** plus **per-object checks inside each resolver** (the authorization boundary — see AUTH.T03/T08/T16). Static check S10 of `make api-test-static` fails when an operation whose arguments name a configuration profile, a stored object or a session declares no scope for it. Every 403 carries `errors[0].authzControl`, naming which layer refused, and an unexpected server error answers a generic 500 `InternalError` with a request id while the detail (which can name internal resources) is logged server-side only. **Central input-shape validation** in the dispatcher rejects unknown/missing/wrong-typed/out-of-enum arguments with HTTP 400 before routing (AUTH.T12). **Automated authorization testing is the primary regression control**: `make api-test-static` fails on op↔schema↔expectations drift or a missing enforcement pattern, and `make api-test` drives the live op×role matrix with per-role Cognito users plus unauthenticated/tampered-token calls. Optional WAFv2 IP allow-list (default-Block WebACL) on the stage; `ApiGatewayVisibility=PRIVATE` restricts invocation to a VPC endpoint. API Gateway stage throttling and Lambda reserved concurrency bound volume. |
| **Notes** | There is **no GraphQL engine** in the request path, so the classic GraphQL abuse vectors (introspection, deeply-nested queries, query batching, aliasing amplification) **do not apply** — `schema.graphql` is the input-validation source and documentation of intent. No query-depth or complexity limit exists, and none is credited here. |
| **Evidence** | `make api-test-static`; `make api-test`; UNVERIFIED: the citations have not been matched to each listed mitigation |

### UI.T04: Hosting Origin Misconfiguration

| Attribute | Value |
|-----------|-------|
| **Threat ID** | UI.T04 |
| **Category** | STRIDE: Information Disclosure |
| **Description** | A misconfigured UI origin could expose S3 bucket contents beyond the SPA, serve stale/cached sensitive data, or allow cache poisoning. Applies to both hosting modes: CloudFront (OAC → S3) and the API Gateway S3 proxy. |
| **Attack Vector** | Manipulate cache keys or exploit misconfigured origin access to reach unintended S3 objects; in APIGateway mode, traverse the `{proxy+}` path to a non-UI key in the Web UI bucket |
| **Impact** | Exposure of S3 bucket contents beyond the UI; cached content served to the wrong user |
| **Likelihood** | Low |
| **Severity** | Medium |
| **Affected Components** | CloudFront distribution, API Gateway `GET /` + `GET /{proxy+}` methods (`WebUIRootMethod`, `WebUIProxyMethod`), S3 UI bucket, `WebUIProxyRole`, `WebUIDeployment` / `WebUIDeployerFunction` |
| **Mitigations** | CloudFront Origin Access Control (OAC) with a restrictive S3 bucket policy; in APIGateway mode the proxy integration assumes a dedicated `WebUIProxyRole` holding `s3:GetObject` on the Web UI bucket and `kms:Decrypt` on the deployment's key only, so traversal cannot reach other stack buckets, and a missing key maps to 404. The stage root (`WebUIRootMethod`) answers a 302 whose `Location` is the fixed `/<stage>/index.html` with the request's query string re-encoded, so the redirect target cannot be pointed elsewhere. The Web UI bucket holds only the prebuilt UI, its `runtime-config.json` (public stack identifiers, UI.T05) and feature bundles — no customer documents — and is SSE-KMS with the deployment's key; with `CustomerManagedKmsKeyArn` and CloudFront hosting, a key whose policy does not let CloudFront decrypt fails the stack operation before any UI object is written with it (`CustomerManagedKmsKeyCloudFrontGrantCheck`). **Caching.** `index.html` and `runtime-config.json` are `no-cache` and are invalidated on each deployment under CloudFront, so a changed stack value or a new UI is served on the next load; only content-hashed files under `assets/` and the Monaco editor's files under `monaco/<version>/` (named after the pinned npm version) are immutable, and the API Gateway proxy forwards the object's `Cache-Control`. Feature bundles are served with `Cache-Control: max-age=300` (matching the CloudFront TTL) so a republished hotfix propagates in minutes instead of being pinned for a year. **What the deployer writes.** `WebUIDeployerFunction` writes only the files the bundle's manifest lists, refuses an unsafe path, a duplicate, a file whose bytes do not match the manifest's SHA-256, and any key the deployment owns (`runtime-config.json`, its own record, the encryption marker); it never writes or deletes under `features/`, and its role denies both there, so a UI deployment cannot overwrite an extension's bundle. A Delete removes nothing (the bucket is retained), and an update rollback removes only what that update's create wrote. |
| **Residual risk** | The manifest check is internal consistency, not provenance: the deployer trusts the bundle zip the template names in the artifacts bucket, so whoever can write that bucket decides the UI's code, as they decide the templates (SDK.T and FEAT.T entries cover the artifacts bucket). `WebUIProxyRole` can read every object in the Web UI bucket, including the deployment's file-list record, which names the UI's files and nothing else. |
| **Evidence** | `src/lambda/webui_deployer/test_index.py::TestBundle::test_a_bundle_naming_a_key_it_may_not_write_is_refused`; `src/lambda/webui_deployer/test_index.py::TestBundle::test_a_file_that_does_not_match_its_digest_is_refused`; `src/lambda/webui_deployer/test_index.py::TestFeaturesUntouched::test_no_deploy_cleanup_or_reencryption_changes_features`; `src/lambda/webui_deployer/test_index.py::TestBundle::test_only_the_two_immutable_classes_are_immutable_whatever_the_manifest_says`; `scripts/tests/test_webui_deployer_template.py::test_the_role_denies_writes_under_features`; `scripts/tests/test_webui_deployer_template.py::test_the_s3_proxy_forwards_cache_control`; UNVERIFIED: OAC and the proxy role's scope are not matched to a test here, and nothing in this review was measured against a deployed stack |

### UI.T05: Client-Side Configuration Exposure

| Attribute | Value |
|-----------|-------|
| **Threat ID** | UI.T05 |
| **Category** | STRIDE: Information Disclosure |
| **Description** | The React SPA needs configuration values (Cognito user pool and client IDs, identity pool ID, REST API endpoint, chat Function URL, Region, the settings parameter's name, sign-in options). From v0.7.0 they are not compiled into the JavaScript: the stack writes them to `runtime-config.json` beside `index.html`, which the browser fetches before the UI starts and which the hosting layer serves without authentication, as it serves the bundle. These could be used to discover and target backend services |
| **Attack Vector** | Fetch `runtime-config.json`, or read the values from browser developer tools, to identify backend endpoints |
| **Impact** | Knowledge of backend endpoints enables targeted attacks against the REST API, the chat Function URL, Cognito, or S3 |
| **Likelihood** | Medium |
| **Severity** | Low |
| **Affected Components** | `runtime-config.json` (written by `WebUIDeployment`), `src/ui/src/runtime-config.ts`, Web UI JavaScript bundle |
| **Mitigations** | All backend services require authentication; the runtime configuration contains only public endpoint identifiers and holds no secret, bucket name or values the UI resolves at run time (the settings parameter's contents are read through the authenticated role); authorization is enforced server-side. Security does not depend on endpoint obscurity. The bundle itself is the same for every stack: `make ui-build-only`, which both CIs run through `make lint-cicd`, builds with a marker in every `VITE_` variable and fails if one reaches the build output, so a broken development-only fallback in `runtime-config.ts` cannot ship one stack's values to another, and `scripts/tests/test_webui_deployer_template.py` fails if the deployment's runtime-config keys differ from the UI's `RuntimeConfig` type or if any resource sets a `VITE_` variable. Under tenant isolation or an external grant source the file carries no stream URL (AUTH.T14). Note the corollary for UI.T03: because the endpoint and operation names are inherently public, **server-side authorization is the only thing standing between a Viewer and an Admin operation.** |
| **Evidence** | `make ui-build-only`; `scripts/tests/test_webui_deployer_template.py::test_runtime_config_keys_are_the_ui_type`; `scripts/tests/test_webui_deployer_template.py::test_no_vite_variable_is_set_on_any_resource`; `scripts/tests/test_webui_deployer_template.py::test_runtime_config_reads_no_runtime_resolved_setting`; UNVERIFIED: that the runtime configuration holds no secret is read from the template, not asserted by a test |

### UI.T06: Object Reads Carry No Document Ownership Axis

| Attribute | Value |
|-----------|-------|
| **Threat ID** | UI.T06 |
| **Category** | STRIDE: Information Disclosure, Elevation of Privilege |
| **Description** | `getFileContents`, `getFilePresignedUrl` and `getFilePresignedUrls` accept caller-supplied `s3Uri` values (with an optional `versionId`, per entry on the batch field) and return the bytes, or presigned GET URLs for them. Three server-side controls apply to every request, all of them in `_parse_and_validate_one` — the one function every field and every batch entry passes through before S3 is touched: the dispatcher's field-level group floor (each is declared **`ANY_GROUP`**, so a caller in *no* group is refused), the **bucket** allow-list, and **key** authorization. Key authorization has two halves covering different buckets. For the Configuration and Test Set buckets — the two partitioned **per user** — the key itself is matched against `allowedConfigVersions` / `allowedTestSets`. For the Input, Output and Evaluation Baseline buckets the object belongs to a *document* (a baseline object is written under its document's key), so `document_scope` resolves the owning document from the tracking table and matches its `ConfigVersion` against the caller's `allowedConfigVersions`. ⚠️ **That is the only per-document axis this deployment records.** There is no document-owner attribute in the product, so "is this document yours" cannot be asked; a tenant is a set of profiles and Input prefixes (TEN.T01), so the profile check is also the tenant check. Because scoping is opt-in per user under the default `TenantIsolationMode=Off` with `TenantGrantSource=Manual`, a caller whose `allowedConfigVersions` is unset — the default, and what self-signup produces — is bounded by the group floor alone and may read any document's bytes by key: another user's document results, evaluation baselines, reporting Parquet, and prior document versions via `versionId`. **Group membership is not per-document authorization**, and no setting of it supplies one. |
| **Attack Vector** | An authenticated user calls `getFilePresignedUrl` (or `getFilePresignedUrls` with a list) for `s3://<output-bucket>/<other-users-doc>/sections/1/result.json`, or enumerates keys through `listDocumentVersions`, `listDocumentsDateHour` or `listDocumentsDateShard` (all `ANY_GROUP`, so that arm needs an assigned group — any one of the five will do), then fetches the bytes. ⚠️ **Every route to the bytes is an API operation.** `CognitoIdentityPoolSetRole` attaches one `authenticated` role with no role mappings, so whatever that role can read is readable by every signed-in user with no resolver in the path; the role accordingly grants **nothing** on the Input and Output buckets, **no** `s3:GetObject`, `s3:GetObjectVersion` or `s3:ListBucket` on any bucket, and **no** KMS action ([#1033](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1033)). A self-registered caller in no group who runs `cognito-identity get-id` and `get-credentials-for-identity` with their own ID token and assumes that role fails at `s3api get-object`, because the vended credentials can read no bucket. What is left is the presign or inline-read call itself, which needs an assigned group and, for a document outside the caller's profile scope, is refused; see AUTH.T03 residuals (1) and (3). |
| **Impact** | Cross-user disclosure of document content and extracted data within the deployment, bounded to objects in the stack's own document buckets, and bounded further to callers whose configuration-profile scope is unset — a scoped caller is refused a document outside their profiles. |
| **Likelihood** | Medium (requires an assigned group, a caller whose `allowedConfigVersions` is unset, and a key. It stays at Medium rather than dropping: an unset scope is the default state of a user row, the key-returning operations are `ANY_GROUP` and so reachable by all five groups, and a group member in that state reads any document through the resolver exactly as `listDocuments` lists it for them) |
| **Severity** | High |
| **Affected Components** | `get_file_contents_resolver` (`_parse_and_validate_one`, `_validate_bucket`, `_validate_key_scope`, `_handle_presigned_url`, `_handle_presigned_urls`, `_handle_file_contents`, `key_scope`, `document_scope`, `s3_targets`), the tracking table, `CognitoAuthorizedRole`, S3 input/output/reporting/baseline buckets |
| **Mitigations** | **Test Studio run documents** are refused to a caller without a Test Studio group (Viewer, Reviewer) on the same choke point (`document_scope`, `testrun_documents`), and served objects carry an inline-safe `Content-Type` or are forced to download (UI.T01). **The browser holds no S3 grant.** `CognitoAuthorizedRole` carries two inline policies — `lambda:InvokeFunction` on the chat-streaming Function URL and `ssm:GetParameter` on the settings parameter — and no S3 or KMS statement, so there is no bucket a signed-in user's own credentials can read and every document byte the UI displays comes from one of the three operations above. `scripts/tests/test_browser_s3_grants.py` fails if an S3 statement reappears on the role under any policy name. A **bucket allow-list** built from injected env vars prevents the resolver being used as a generic S3-read gadget for arbitrary or third-party buckets, and fails **closed** — an unset allow-list refuses every request rather than skipping validation. Presigned URLs are short-lived; the URI must be `s3://` form, is parsed literally (preserving `#` in keys) and must be in canonical form, so two spellings of one key cannot derive different authorization answers. **Per-user key scope** matches a Configuration-bucket `config_revisions/<profile>/<nnnnnn>.json.gz` against `allowedConfigVersions` and every Test Set bucket key (`<test_set_id>/…`, covering source documents, ground truth and published baseline snapshots) against `allowedTestSets`, through the canonical fail-closed lookups (`idp_common.config_scope`, `idp_common.testset_scope`). **Per-document scope** finds the document owning an Input-, Output- or Evaluation Baseline-bucket key (including test-run labels staged under `<test_run_id>/<key>/`) by walking the key's `/` boundaries longest-first against the tracking table — longest-first because uploads may nest, and prefix-walking rather than a list of known artifact segments because an unrecognised artifact prefix would otherwise read as "not document-scoped" and pass — then applies `allowedConfigVersions` to its `ConfigVersion`. The ordering is strict rather than optimised: trying ancestors followed by a *known* artifact segment first would put a shorter ancestor ahead of the true owner for an artifact prefix it does not know, and authorize a nested document's artifact against its parent. It fails closed on both halves: a scope that cannot be evaluated denies, a key no tracked document owns denies, and a document carrying no `ConfigVersion` denies a scoped caller. Every refusal raises the identical non-disclosing message, naming neither bucket, key, document nor profile, and the object is never read, so a refusal is not an existence oracle; on the batch field a single refusal fails the **whole** request, because per-entry refusals would turn one call into an N-key authorization oracle. The list is capped server-side (`MAX_BATCH_OBJECTS`, refused rather than truncated) and the distinct documents one call may look up more tightly still (`document_scope.MAX_DOCUMENT_LOOKUP_BATCHES`, where one round trip resolves up to 100 candidate document keys), so a caller-supplied list cannot amplify one API call into unbounded DynamoDB reads. Past that cap the caller gets the same opaque refusal rather than a distinguishable "too broad" error, because round-trip count is a function of which candidate documents exist and a different status class would be an existence oracle. Under `TenantIsolationMode=Strict` or an external `TenantGrantSource`, an unscoped non-Admin resolves to a scope no profile matches, so `document_scope` refuses them every document rather than admitting all of them; a shared stack depends on that (TEN.T01). Under the default modes the design assumption is that every authenticated user belongs to one organization's deployment, which is what makes the remaining gap acceptable for most deployments. |
| **Residual risk / recommendation** | **Document ownership is not modelled, so the per-document check can only ask the profile question.** For a **scoped** caller that is a real boundary: a page image or section result stamped with a profile outside their `allowedConfigVersions` is refused before S3 is touched. For an **unscoped** caller — a UsersTable row that sets no scope, or no row at all — under the default modes the check is deliberately a no-op, because scoping is opt-in per user, so a caller in any one of the five groups may still read any document's bytes through the resolver. That is the same reach `listDocuments` already gives them, and it is the whole of the per-document boundary this product can express. Recommend giving documents an ownership or tenancy attribute and deriving the permitted key from it; that is the one change that would close the rest, and it is a data-model change rather than a read-path one. Note also that the broad read sits on `get_file_contents_resolver`'s own role, which makes that function the single component whose compromise yields every document. Coverage: the out-of-scope-key cases for both per-user axes are offline (`get_file_contents_resolver/test_key_scope.py`), the per-document cases likewise (`test_document_scope.py`), and the browser's grant is pinned in both directions by `scripts/tests/test_browser_s3_grants.py`. |
| **Evidence** | `scripts/tests/test_browser_s3_grants.py`; `nested/api-resolvers/src/lambda/get_file_contents_resolver/test_key_scope.py`; `nested/api-resolvers/src/lambda/get_file_contents_resolver/test_document_scope.py`; UNVERIFIED: the citations have not been matched to each listed mitigation |

### UI.T07: Security-Header and CSP Divergence Between Hosting Modes

| Attribute | Value |
|-----------|-------|
| **Threat ID** | UI.T07 |
| **Category** | STRIDE: Tampering, Information Disclosure |
| **Description** | Response security headers are attached by the hosting layer, and the two hosting modes attach them in different places. The `SecurityHeadersPolicy` that carries the **Content-Security-Policy** is a CloudFront `ResponseHeadersPolicy` gated on `Condition: UseCloudFrontHosting`, so in `WebUIHosting=APIGateway` mode (required for `--govcloud`, and used for private/VPC-only deployments) there is no CloudFront, and the SPA's headers come from the API Gateway methods `WebUIRootMethod` and `WebUIProxyMethod`. If the two sets diverge, one mode loses the CSP or part of it. |
| **Attack Vector** | An XSS payload (UI.T01) that the CloudFront CSP's `connect-src` restriction would limit from exfiltrating to an arbitrary origin runs without that restriction in an APIGateway/GovCloud deployment whose methods lack the CSP. |
| **Impact** | Loss of the plugin/`base-uri` hardening and of the `connect-src` restriction on API-shaped exfiltration precisely in the deployments most likely to be handling regulated data (GovCloud, private VPC). (Neither mode closes image-based exfiltration — see UI.T01's residual risk.) |
| **Likelihood** | Low (requires a UI.T01 XSS to chain from) |
| **Severity** | Medium |
| **Affected Components** | `SecurityHeadersPolicy` (main template, `UseCloudFrontHosting`), `WebUIRootMethod` / `WebUIProxyMethod` (api-resolvers template) |
| **Mitigations** | Both hosting modes now emit the same CSP: in APIGateway mode it is a static integration-response value on the SPA document and asset methods, held once in `Mappings -> WebUiSecurity -> ContentSecurityPolicy` of the api-resolvers template and pinned against the CloudFront copy by `scripts/tests/test_csp_policies_in_sync.py`. The only intended difference from the CloudFront policy is `frame-ancestors 'none'` instead of `'self'`, matching that mode's stricter `X-Frame-Options: DENY` (a CSP `frame-ancestors` overrides `X-Frame-Options`, so copying `'self'` verbatim would *relax* framing there). `nosniff`, HSTS, `X-Frame-Options: DENY` and `Referrer-Policy` remain set per-method, and on the `/op` Lambda responses and the 4xx/5xx gateway responses. APIGateway mode is also typically deployed PRIVATE (VPC-only) or behind the WAF IP allow-list. |
| **Residual risk / recommendation** | `scripts/tests/test_csp_policies_in_sync.py` asserts the two copies match directive-for-directive (with `frame-ancestors` as the one asserted difference) and that neither `script-src` regains a blanket scheme source, so drift fails the build rather than reaching a GovCloud deployment. Every response of both SPA methods carries the CSP: the root's only response, a 302 to `index.html`, and all three of the asset method's (200/404/500), not just the 200 — a 404 for a missing asset key is still a response from the SPA's own origin. The CSP is deliberately **not** added to the API's `DEFAULT_4XX`/`DEFAULT_5XX` gateway responses or the `/op` JSON responses (non-HTML bodies, already served `nosniff`). The header itself is only observable against a deployed stage (`make stacktest-*`, APIGateway variants). |
| **Evidence** | `scripts/tests/test_csp_policies_in_sync.py`; UNVERIFIED: the citations have not been matched to each listed mitigation |

## 4. Security Controls Summary

| Control | Implementation | Threats Mitigated |
|---------|---------------|-------------------|
| **React XSS protection** | JSX auto-escaping; `SafeMarkdown` for document-derived markdown | UI.T01 |
| **CSP (partial)** | CloudFront `ResponseHeadersPolicy`, mirrored as a static header on the two SPA methods in APIGateway mode — `object-src`/`base-uri`/`form-action`/`frame-ancestors`/`connect-src` hardening, and `script-src` limited to `'self'` (no host source, no blanket `https:`, no `'unsafe-inline'`, no `'unsafe-eval'`, so inline script and string evaluation do not run; the Monaco editor is served from the same origin), `default-src 'self'`, and the image, style, font, media, frame and worker directives naming specific sources. Partial because same-origin script, which includes every installed feature's UI bundle, is admitted and `style-src` keeps `'unsafe-inline'` | UI.T01 (partial), UI.T07 |
| **Rendered-markdown resource policy** | `SafeMarkdown` (`safe-markdown-policy.ts`): images only from the app's origins and the deployment's buckets, no `<style>`, no `srcset`, restricted inline style; pinned by `SafeMarkdown.test.tsx` and `markdown-surfaces.test.ts` | UI.T01 |
| **Security header trio** | `nosniff` + HSTS + `X-Frame-Options: DENY` on SPA responses, `/op` responses, and gateway 4xx/5xx — **both** hosting modes | UI.T01, UI.T07 |
| **Presigned upload limits** | Admin/Author group to mint; short expiration | UI.T02 |
| **Resolver-side authorization** | Per-operation `cognito:groups` checks in every resolver Lambda | UI.T03 |
| **Input-shape validation** | Dispatcher validates `arguments` against a schema-derived spec; 400 on bad shape | UI.T03 |
| **Automated authorization testing** | `make api-test` / `make api-test-static` — op×role matrix, drift scan | UI.T03 |
| **Bucket allow-list on file reads** | `_validate_bucket` restricts reads to this stack's buckets, and an **unset** allow-list refuses every request rather than skipping the check | UI.T06 (partial) |
| **Key-level authorization on file reads** | `key_scope` applies the caller's `allowedConfigVersions` / `allowedTestSets` to Configuration- and Test-Set-bucket keys; `document_scope` applies `allowedConfigVersions` to the **document** owning an Input-, Output- or Evaluation Baseline-bucket key. Each allow-listed bucket has a declared read rule, and a bucket without one is refused. Both fail closed, and both run in the shared `_parse_and_validate_one` | UI.T06 (partial) |
| **No browser S3 grant** | `CognitoAuthorizedRole` holds no S3 or KMS statement, so every document byte is read through `getFileContents` / `getFilePresignedUrl` / `getFilePresignedUrls`; pinned by `scripts/tests/test_browser_s3_grants.py` | UI.T06 |
| **Origin access** | CloudFront OAC; scoped `WebUIProxyRole` (Web UI bucket read and key decrypt only) in APIGateway mode; fixed-target stage-root redirect | UI.T04 |
| **Prebuilt UI deployment** | Built once at publish with no stack value in it; `WebUIDeployment` writes only manifest-listed, digest-matching files, never under `features/` (role deny), and writes `runtime-config.json`; Web UI bucket SSE-KMS with the deployment's key | UI.T04, UI.T05 |
| **Cache classes** | `no-cache` for `index.html` and `runtime-config.json` (invalidated under CloudFront), immutable only for hashed assets and the editor's files under `monaco/<version>/` (named after the pinned npm version), `Cache-Control` forwarded by the API Gateway proxy | UI.T04 |
| **No build-environment value in the bundle** | `make ui-build-only` fails if any `VITE_` value reaches `build/` | UI.T05 |
| **Vendored `xlsx` tarball** | The SheetJS build is committed as `src/ui/vendor/xlsx-0.20.2.tgz` and installed from there, so no install fetches it from a CDN; `scripts/tests/test_vendored_npm_tarballs.py` checks it against the `package-lock.json` integrity hash, which npm does not check for a local tarball | UI.T01 |
| **Optional WAF** | WAFv2 REGIONAL default-Block WebACL with IPv4 allow-list on the API stage | UI.T03, UI.T07 || **Private endpoint** | `ApiGatewayVisibility=PRIVATE` + VPCe resource policy | UI.T03, UI.T07 |
| **HTTPS-only / TLS 1.2+** | CloudFront + execute-api minimum TLS policy; no port 80 | UI.T01, UI.T05, AUTH.T11 |
| **DAST** | Authenticated ZAP scan (headers, injection, disclosure), `make stacktest-zap` by hand and the weekly variant-probe schedule in CI; reports, does not gate | UI.T01, UI.T03, UI.T07 |

## 5. Open Items

| Item | Threat | Status |
|------|--------|--------|
| Per-**document** authorization on the object-read operations | UI.T06 | **Partially Mitigated** — narrowed, not closed. `document_scope` matches the owning document's `ConfigVersion` against the caller's `allowedConfigVersions`, which refuses a **scoped** caller a document outside their profiles; for an **unscoped** caller (no `allowedConfigVersions`, which is the default) it is a deliberate no-op, so any group member reads any document's bytes through the resolver. Closing the rest needs a document ownership or tenancy attribute to derive the permitted key from — a data-model change, not a read-path one |
| Identity Pool grants the document buckets to every authenticated user | UI.T06 | **Closed** (#1033) — `CognitoAuthorizedRole` holds no S3 and no KMS statement, so a self-registered caller in no group who obtains credentials on that role cannot read any bucket. Every document byte is read through `getFileContents` / `getFilePresignedUrl` / `getFilePresignedUrls`, where the group floor, the bucket allow-list and both key checks apply. The option not taken — group-scoped `RoleMappings` — and the obstacles each shape ran into are in [Identity Pool group scoping](../../../docs/planning/identity-pool-group-scoping-plan.md) |
| CSP in `WebUIHosting=APIGateway` mode | UI.T07 | **Closed** — static CSP header on `WebUIRootMethod`/`WebUIProxyMethod`, held in the `WebUiSecurity` mapping |
| `unsafe-inline` / `unsafe-eval` in `script-src` | UI.T01 | **Closed** — neither is in `script-src` in either hosting mode. `style-src` keeps `'unsafe-inline'` for Monaco's runtime `<style>` elements and the markdown print view |
| `script-src` scheme source | UI.T01 | **Closed** — `'self'` only |
| `script-src` and `style-src` third-party CDN source | UI.T01 | **Closed** — the UI build copies Monaco into `monaco/<version>/vs/` and `@monaco-editor/react` loads it from there (`src/ui/src/monaco-loader-config.ts`), so neither directive names a host other than `'self'` |
