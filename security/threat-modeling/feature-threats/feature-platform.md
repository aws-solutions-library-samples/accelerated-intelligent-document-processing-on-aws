# Feature Platform / Extensions — Threat Analysis

## Document Information

| Field | Value |
|-------|-------|
| **Document Version** | 1.5 |
| **Last Updated** | 2026-12-25 |
| **Applies to release** | v0.7.1 |
| **Feature** | Feature Platform (installable Extension Features) |
| **Classification** | Internal |

> The Feature Platform carries the sharpest trust-boundary crossing in the v0.6
> architecture: third-party JavaScript executing in the host SPA's own origin,
> inside the authenticated user's session.

## 1. Feature Overview

The Feature Platform lets an operator install **Extension Features** into a
running IDP deployment. A feature is deployed independently of the host: as a
CloudFormation stack, or, on a host deployed with Terraform, as a Terraform module
applied from the operator's own pipeline (`idp-feature-cli deploy --terraform`, or
the root configuration the web UI generates) or by the opt-in in-account extension
Terraform runner (FEAT.T07). It may contribute any of:

- **A UI bundle** (`ui-bundle.js`) rendered as a page inside the host Web UI
- **A feature API** (its own API Gateway routes / Lambdas)
- **Pipeline hooks** (`preprocessing`, `postExtraction`, `postRuleValidation`, …)
- **A config preset** applied to the host's configuration
- **AgentCore Runtime agents**

Bundled examples: PII Anonymization, Test Set Generator (`idp-data-generator`),
Test Set - ConfBench (`confbench-testset`), Decision Model: Strands Decider
(`decision-model-decider`), Sample: Health Insurance Review, Sample: Document
Status. Third-party and customer-authored features use the same mechanism
(`lib/idp_feature_sdk`), including extensions kept outside the accelerator's
checkout, which `idp-feature-cli publish --platform-checkout` builds with the same
image engine.

**Host values.** The host publishes each value an extension reads (its User Pool
and app client, bucket and table names, key, web URL and so on) as a String
parameter at `/idp/<host>/<Name>` in Parameter Store, beside
`/idp/<host>/ContractVersion`, `/idp/<host>/ContractRevision` and
`/idp/<host>/HostDeploymentTool` (`idp_feature_sdk.host_values.HOST_VALUE_NAMES`;
append-only within contract version 1, each addition a new revision). Later
revisions add host values (among them `EvaluationBaselineBucketName`,
`LoggingBucketName` for an extension's custom-resource bridge bucket,
`ReportingBucketKmsKeyArn` and `TrackingIndexBackfillStateMachineArn`), the
optional marketplace simulator's control endpoint, and, on a host with the
extension Terraform runner, the runner's state bucket and permissions boundary.
They also add **client values** no extension reads (the state machine ARN, the
lookup function, the document queue URL, the review table, API resolver function
names and ARNs, the web API URL, the chat memory table, the reporting database,
the tenancy parameters and `DataRetentionInDays`), from which `idp-cli` and the SDK
locate a deployment without CloudFormation (FEAT.T08). The `<host>-<Name>`
CloudFormation exports remain for extensions that still import them; on a host
that publishes the contract, `idp-cli deploy --wait` and `idp-cli upgrade
reapply-extensions` re-apply a CloudFormation-installed extension still on
`exports` with `ssm`, unless `reapply-extensions --keep-exports` is given. Every bundled extension template takes `HostValueSource`
(`exports` or `ssm`) and reads each value through one `!If` pair;
`idp-feature-cli validate` checks a template against that contract, and the
registration records which host values the extension reads (`hostValues`) and
the artifact it was installed from (`artifact`, including its deployer). A Terraform
host has no exports, so there the parameters are the only source (FEAT.T08).

## 2. Architecture

```mermaid
flowchart TD
    subgraph Install[Install time - Admin or operator]
      Admin[Admin / operator] -->|deploy stack, optional --role-arn| CFN[CloudFormation]
      Admin -->|"idp-feature-cli deploy --terraform"| TF[Terraform, own state]
      Admin -->|"startExtensionTerraformRun (Admin only)"| Runner[Extension Terraform runner, ECS task]
      SSM[("/idp/host/* parameters")] -.->|host values| CFN
      SSM -.->|host values| TF
      SSM -.->|host values| Runner
      CFN --> FeatStack[Feature Stack or module]
      TF --> FeatStack
      Runner --> FeatStack
      FeatStack --> Boot[Image bootstrap: copy own images into own ECR]
      FeatStack -->|"invoke host-fp-register-feature"| Reg[RegisterFeature Lambda]
      FeatStack --> Deployer[ui-deployer custom resource]
      Deployer -->|"write features/<id>/v<ver>/ui-bundle.js"| WebUIB[(S3 Web UI Bucket)]
      Reg --> FeatTable[(Feature registry)]
    end

    subgraph Runtime[Runtime - every UI user]
      Host[Host SPA] -->|listInstalledFeatures: ANY| API[REST API]
      API --> FeatTable
      Host -->|"createElement script, same origin"| WebUIB
      WebUIB -->|bundle bytes| Host
      Host -.->|"window.IdpFeatures.register()"| Bundle[Feature bundle code]
      Bundle -->|React, Cloudscape, amplify| HostGlobals[Host globals]
      Bundle -->|IdpFeatureHost.generateClient| API
    end
```

**Key mechanics** (`src/ui/src/components/feature-page/FeatureLoader.tsx`,
`feature-bundle.ts`, `feature-host-globals.ts`):

- The bundle URL is normalized to a **same-origin path relative to `index.html`**
  (`./<uiBundlePath>/ui-bundle.js`, `buildBundleUrl`), so it resolves under `/`
  with CloudFront hosting and under `/api/` with API Gateway hosting, and is
  injected as a `<script>` tag with `crossOrigin` set and no `integrity` attribute.
- The host pre-exposes `React`, `ReactDOM`, Cloudscape, `aws-amplify`,
  `aws-amplify/api`, Recharts and React Router (assembled from the host's
  `react-router` and `react-router/dom`) on `window` so the UMD bundle can resolve
  them; a bundle may be up to 1 MiB.
- The rendered component receives `setToolsContent` and `openTools`, which fill and
  open the host's help panel while its page is mounted; every URL below
  `#/features/<featureId>/` reaches it, and its registration can declare
  side-navigation entries.
- An extension's registration can also declare `workflowServicePrincipals`, roles
  of its own stack that the Workflows IAM API then admits with the declared service
  roles; see WF.T01.
- The host exposes `window.IdpFeatureHost.generateClient` — a REST-backed,
  GraphQL-shaped client that calls `POST /op/{field}` **with the current user's
  credentials**.
- The bundle self-registers via `window.IdpFeatures.register(featureId, …)`;
  the host renders its `Component` with a `FeatureContext`.
- An extension's custom resources reach the host's install functions by their
  fixed names, `<host>-fp-register-feature`, `<host>-fp-register-feature-hooks` and
  `<host>-fp-apply-feature-config-preset`, resolved at run time
  (`idp_common.cfn.host_functions`) rather than through imported ARNs; each
  ui-deployer is granted exactly the functions its code calls, plus an older
  host's generated names only by their logical-id and stack-name tags, and is
  denied any function tagged `idp:api-resolver`.
- Each extension stack copies its own images, built at publish, into its own
  ECR repository with its image bootstrap (`ImageBootstrap`, copy mode, pinned by
  the release manifest's SHA-256) before anything pulls one, and carries its own
  upgrade neutraliser (`scripts/feature_upgrade_neutraliser.py`), which may change
  and invoke only this stack's own target functions, found by its
  `aws:cloudformation:stack-id` tag.
- The HTTP API stage of every bundled extension that has a backend API writes an access log (one line
  per request, never a body) to a log group of its own, encrypted with the host's
  key, and on a Terraform install the custom-resource bridge bucket logs its
  access to the host's logging bucket (`LoggingBucketName`) where the host
  publishes it.
- A catalog entry may carry `translations` of its display name and description;
  the UI renders them as text, like the English fields.
- With `FeaturePlatformSimulatorControlEndpoint` (a Lambda function URL with
  `AuthType: AWS_IAM`, for testing against a marketplace simulator), the Admin-only
  `unsubscribeFeature` signs its expire call with SigV4, and the Feature Platform
  resolver role is granted `lambda:InvokeFunctionUrl` and `lambda:InvokeFunction`
  on the one function named by `FeaturePlatformSimulatorControlFunctionArn` only; a
  configured endpoint that is not a function URL is refused rather than called
  unsigned. Empty, the default, keeps the unsigned simulator calls.

## 3. Threat Analysis

### FEAT.T01: Feature UI Bundle Executes Unsandboxed in the Host Origin

| Attribute | Value |
|-----------|-------|
| **Threat ID** | FEAT.T01 |
| **Category** | STRIDE: Tampering, Information Disclosure, Elevation of Privilege |
| **Description** | An installed feature's `ui-bundle.js` is loaded via `document.createElement('script')` from the **host's own origin** and executes with the full privileges of the host SPA in the visiting user's browser. It is not isolated by an iframe, a worker, a separate origin, or CSP: both hosting modes send a policy with `default-src 'self'` and `script-src 'self'` (UI.T01, UI.T07), and the bundle is same-origin, so `'self'` admits it regardless of how narrow the other directives are. The bundle can read the DOM and any in-memory/session-storage tokens, call `POST /op/{field}` as the user via the host-provided `IdpFeatureHost.generateClient`, and reach any origin the CSP `connect-src` allows. Installing a feature therefore grants that feature's code the **effective privilege of every user who loads the UI**, including Admins. A bundle runs when its page is first opened, except that the bundle of the extension named by `DefaultFeatureId` is loaded as soon as the installed list names it, so it runs for every signed-in user on every page, and that extension is the landing page after sign-in. |
| **Attack Vector** | (a) A malicious or backdoored third-party feature is installed by an Admin who evaluated its *documented* behavior, not its bundle contents. (b) A legitimate feature's build/supply chain is compromised upstream, and the published bundle differs from what was reviewed. (c) An attacker who obtains write access to the feature's prefix in the Web UI bucket (or to the ui-deployer's role) replaces the bundle. |
| **Impact** | Full compromise of the Web UI session for every user: exfiltration of document content and extracted PII via authorized API calls, silent configuration tampering (which redirects all subsequent document processing — PM.T06), privilege abuse as an Admin visitor, credential/token theft. |
| **Likelihood** | Low (requires an Admin install decision or a supply-chain compromise) |
| **Severity** | **Critical** |
| **Affected Components** | `FeatureLoader.tsx`, `feature-host-globals.ts`, S3 Web UI Bucket, feature ui-deployer roles, `listInstalledFeatures` |
| **Mitigations** | **Install is a privileged, deliberate act**: a feature is a CloudFormation stack, or a Terraform module, that an Admin or operator deploys with their own credentials (or a CloudFormation service role they pass with `--role-arn`); the one in-account path, the extension Terraform runner on a Terraform host with `EnableExtensionTerraformRunner=true`, is started only through the Admin-only `startExtensionTerraformRun` and applies only the module the host's catalog names (FEAT.T07). It cannot be installed through the UI by a lower-privileged user: `subscribeFeature`, `unsubscribeFeature`, `getFeatureLaunchUrl`, `getExtensionTerraformConfiguration`, `startExtensionTerraformRun` and `getExtensionTerraformRun` are **Admin-only** (server-side enforced; `scripts/api_rbac_expectations.yaml`, and the extension Terraform function checks the group itself). Each shipped feature template scopes its ui-deployer's S3 write to `features/${FeatureId}/*` in the Web UI bucket, so one feature cannot overwrite another's bundle or the host SPA's own assets; a feature can overwrite any of its own versions. Bundles are served same-origin (no third-party CDN in the trust path) with `Cache-Control: max-age=300`, so a malicious version can be replaced and propagate within minutes rather than being pinned for a year. The pipeline-hooks dispatcher role may invoke only same-account, same-Region functions tagged `idp:feature-id` or named `GENAIIDP-*` (HOOK.T06). Features are distributed with source in-repo for the bundled ones. |
| **Residual risk / recommendation** | **No integrity verification occurs at load time** — there is no Subresource Integrity (SRI) hash, no signature, and no version pinning check against a manifest digest (`expectedVersion` only produces a warning; loading proceeds regardless). Recommended, in order: (1) record a SHA-384 digest of the bundle in the feature registry at install time and set `script.integrity` from it in `FeatureLoader` — this is a small change that converts (b) and (c) from silent to blocked; (2) document the trust decision explicitly in the install flow ("installing a feature grants it your users' UI privileges"); (3) longer term, consider rendering third-party feature UIs in a sandboxed iframe on a distinct origin with a narrow `postMessage` API instead of `window` globals. Treat FEAT.T01 as **accepted-with-compensating-controls for first-party/bundled features and open for third-party features**. |
| **Evidence** | `feature-platform/main-stack-extensions/tests/test_extension_terraform.py::test_only_admins`; UNVERIFIED: the prefix-scoped ui-deployer write, the cache header and the same-origin load are read from the templates and `feature-bundle.ts`, not asserted by a test cited here |

### FEAT.T02: Feature Registry Enumeration by Any Authenticated User

| Attribute | Value |
|-----------|-------|
| **Threat ID** | FEAT.T02 |
| **Category** | STRIDE: Information Disclosure |
| **Description** | `listInstalledFeatures`, `listCatalogFeatures`, and `checkFeatureEntitlement` are readable by **any authenticated user** (`groups: ANY`). They disclose which extensions are installed, their versions and `uiBundlePath`s, and for each its stack name, stack id and Region, feature API endpoint, generation queue ARN and the installing principal's ARN, which carry the account id, and how it was installed (`deployer`: `cloudformation` or `terraform`), which host values it reads (`hostValues`, names only) and from where (`hostValueSource`). The extension Terraform operations, which return root configurations naming the host's buckets and a run's Terraform log, are Admin-only and not part of this disclosure. |
| **Attack Vector** | A low-privileged authenticated user calls `listInstalledFeatures` to inventory the deployment's extensions and versions. |
| **Impact** | Reconnaissance: an attacker learns which features (and versions) are present, enabling targeting of a known-vulnerable feature version. Low direct impact — no document data is exposed. |
| **Likelihood** | Medium (trivially callable) |
| **Severity** | Low |
| **Affected Components** | `list_installed_features`, `list_catalog_features`, `check_feature_entitlement` |
| **Mitigations** | Necessarily readable by all roles — the host SPA must render the Extensions nav for every user, so this is a **design requirement**, not an oversight. No secrets, credentials, or document data are returned: the registration's `artifact.parameters` (which may hold an install's parameter values, with `noEcho` ones refused as masked) are not in the response, which carries host value names but not their values. Version information is also inferable from the loaded bundle paths. Install/modify operations are Admin-only. |
| **Status** | **Accepted risk** — inherent to rendering a per-user nav; disclosure is limited to non-sensitive inventory metadata. |
| **Evidence** | UNVERIFIED: the returned field set is read from `list_installed_features/index.py` (`_row_to_feature`), and no test asserts that `artifact.parameters` stays out of the response |

### FEAT.T03: Feature Stack IAM Privilege and Host Resource Access

| Attribute | Value |
|-----------|-------|
| **Threat ID** | FEAT.T03 |
| **Category** | STRIDE: Elevation of Privilege, Tampering |
| **Description** | A feature stack creates its own IAM roles and is granted access to the host resources it names through host values (e.g. `InputBucketName`, `WebUIBucketName`, `UsersTableName`, read from `/idp/<host>/<Name>` in Parameter Store or, with `HostValueSource=exports`, imported from `${MainStackName}-<Name>`). A feature can therefore read/write host data directly from its own Lambdas, independent of the host's API authorization. A hook feature additionally receives full document content in-band. |
| **Attack Vector** | A malicious or over-permissioned feature template grants its own role broader host access than its function requires, then reads document content or writes configuration outside the host's RBAC controls. |
| **Impact** | Data exfiltration or tampering that bypasses the host's resolver-side authorization entirely, because it operates at the AWS API layer rather than through `POST /op/{field}`. |
| **Likelihood** | Low (requires installing a hostile/over-broad feature) |
| **Severity** | High |
| **Affected Components** | Feature templates, feature Lambda execution roles, host values (`/idp/<host>/*` parameters and `${MainStackName}-<Name>` exports), the host's `<host>-fp-*` install functions, each extension's upgrade neutraliser |
| **Mitigations** | Features read their host values explicitly in their template, each through the `HostValueSource` pair, so the grant surface is **reviewable in the IaC before install**; `idp-feature-cli validate` and a repository test refuse a template that reads a host value outside the contract or does not record what it reads in its registration's `hostValues`. `PermissionsBoundaryArn` is forwarded to the feature-platform nested stack and attached to the roles it creates, every bundled extension template takes it too, and a static test asserts that every deployed-stack template attaches the boundary to every role it creates and that every nested stack forwards the parameter — so an SCP-enforced account can bound a feature's maximum privilege centrally. Feature-owned data (e.g. the PII mapping table) lives in the feature's own stack, encrypted, rather than in host tables. Install requires CloudFormation privileges, or Terraform credentials for `idp-feature-cli deploy --terraform`, plus `ssm:GetParameter` and (for the principal CloudFormation acts as) `ssm:GetParameters` on `parameter/idp/<StackName>/*`; the deploy reads `ContractVersion` first and stops, naming the permission, rather than falling back to the exports. `idp-feature-cli deploy --role-arn` (#2718) passes a CloudFormation service role, so the extension's resources are created with that role's permissions rather than the deploying identity's; the example service role in `iam-roles/cloudformation-management/` creates only roles under its stack-name prefix that carry its permissions boundary. The host's install functions are invoked by fixed name; each shipped ui-deployer may invoke only the ones its code calls and no API resolver. A stale `unregisterFeature` from an upgrade's replaced release, naming a version older than the registered one, is acknowledged and deletes nothing, and each extension's own upgrade neutraliser keeps a replaced release's custom resources from unregistering it or removing its preset (for PII Anonymization, turning redaction off). The neutraliser may change and invoke only its own stack's target functions, matched by `aws:cloudformation:stack-id` and logical-id tags, and is denied API resolvers. The in-account Terraform path is FEAT.T07. |
| **Residual risk** | The permissions boundary is the real control here and is only as tight as the account's boundary policy. In accounts with no boundary, a feature stack's roles are bounded only by the installing principal's own privileges, or by the service role's with `--role-arn`. The host-value contract checks which names a template reads, not what its roles do with them. Recommend requiring `PermissionsBoundaryArn` for deployments that install third-party features. |
| **Evidence** | `lib/idp_sdk/tests/unit/test_permissions_boundary_coverage.py::test_every_iam_role_sets_permissions_boundary`; `lib/idp_sdk/tests/unit/test_permissions_boundary_coverage.py::test_nested_stacks_forward_permissions_boundary`; `scripts/tests/test_feature_stack_host_contract.py::test_every_extension_template_reads_host_values_through_the_contract`; `scripts/tests/test_feature_stack_host_contract.py::test_a_feature_with_functions_registers_the_values_it_reads`; `lib/idp_feature_sdk/tests/test_host_values.py::test_validate_refuses_a_template_that_breaks_the_contract`; `lib/idp_feature_sdk/tests/test_host_values.py::test_the_refusal_says_it_does_not_fall_back_to_exports`; `scripts/tests/test_feature_stack_host_contract.py::test_the_ui_deployer_finds_the_host_functions_at_run_time`; `scripts/tests/test_feature_stack_host_contract.py::test_the_neutraliser_may_change_only_this_stacks_target_functions`; UNVERIFIED: the scope of an extension's own grants on host resources is not tested, and the `--role-arn` service role's limits are read from `iam-roles/cloudformation-management/`, not asserted here |

### FEAT.T04: Stale or Downgraded Feature Bundle Served to Users

| Attribute | Value |
|-----------|-------|
| **Threat ID** | FEAT.T04 |
| **Category** | STRIDE: Tampering, Denial of Service |
| **Description** | The host loads whatever bundle exists at the registry's `uiBundlePath`. If a security fix is published under the **same** feature version, browsers and CDN edges may continue serving the old bytes; conversely, a rollback to a known-vulnerable version is not detected. |
| **Attack Vector** | A feature hotfix is republished at the same version; users continue running the vulnerable bundle from cache. Or an attacker with the feature's S3 prefix write access reverts the bundle to an older vulnerable build. |
| **Impact** | A patched client-side vulnerability remains exploitable for the cache lifetime; version-based assurance is unreliable. |
| **Likelihood** | Low |
| **Severity** | Medium |
| **Affected Components** | Feature ui-deployers, S3 Web UI Bucket, CloudFront TTL, `FeatureLoader` version check |
| **Mitigations** | Feature ui-deployers set `Cache-Control: public,max-age=300`, matching the CloudFront TTL — so an update propagates within minutes. The module-level registry loads a given feature's script once per page load, so a mid-session swap does not take effect until reload. `expectedVersion` mismatches are logged. |
| **Residual risk** | The `expectedVersion` check **warns but still loads**, and there is no digest pinning (see FEAT.T01 recommendation 1, which also closes this). Prefer publishing security fixes under a **new version** so the registry path itself changes. |
| **Evidence** | UNVERIFIED: no listed mitigation cites a test, gate or make target |

### FEAT.T05: Test Set Generator's Model-Written HTML Reaches the Network While Rendering

| Attribute | Value |
|-----------|-------|
| **Threat ID** | FEAT.T05 |
| **Category** | STRIDE: Information Disclosure, Tampering |
| **Description** | The Test Set Generator extension (`feature-platform/idp-data-generator`) runs SEED (`seed-data`) in an AgentCore runtime created in `PUBLIC` network mode. Its document-generator model writes HTML that is rendered to a PDF. A renderer that fetches the `http(s)` images, stylesheets, `@import`s and fonts the HTML references would let the model's output cause outbound requests from the runtime, and the model's context holds the document class schema, the scenario text, the data it generates, and any file it reads with `editor`. |
| **Attack Vector** | Instructions in a class description, scenario or file the model reads lead it to write HTML whose resource URLs carry context data to an external host, or pull external content into a generated test document. A change in SEED's tools or default PDF backend between releases adds a tool that takes a URL or runs a command. |
| **Impact** | Disclosure of schema and generated data to an external host; test documents carrying externally supplied content. |
| **Likelihood** | Low |
| **Severity** | Medium |
| **Affected Components** | `lib/idp_common_pkg/idp_common/synthesis/engine.py` (`_render_without_remote_fetches`, `SEED_RENDERER`), `feature-platform/idp-data-generator/agent-source/Dockerfile`, `feature-platform/idp-data-generator/agentcore_runtime_lambda/index.py` |
| **Mitigations** | The image pins `seed-data[augment]==0.0.7` and `xhtml2pdf==0.2.28`, so the tool set the models hold changes only with a pin change. The adapter names the `xhtml2pdf` backend explicitly, which keeps SEED's `shell` tool (given only with its `reportlab` backend) out of the set, and replaces that backend with one that renders under `ResourceAccessPolicy(allow_remote=False)`: a remote reference is logged and left out of the PDF. With that policy no tool the models hold takes a URL or makes a network request, and no tool calls an AWS API; the runtime role's S3 and DynamoDB permissions are used only by the runtime handler and the adapter. The extension's README records the per-agent tool inventory for the pinned release. |
| **Residual risk** | If the installed `xhtml2pdf` lacks `xhtml2pdf.config.resources`, or SEED stops keeping its backends in `seed_data.tools._HTML_RENDERERS`, the adapter logs `Render fetch policy not applied` and SEED's own renderer runs, which fetches remote references; the pin is what keeps that from happening. Inline `data:` resources and files in the runtime user's home directory still load. `file_write` and `editor` read and write any path the image's `appuser` can, so anything that user can read can enter the model's context. The runtime keeps outbound internet access, and VPC network mode is not offered; an account that requires no internet route should not install the extension. |
| **Evidence** | `lib/idp_common_pkg/tests/unit/synthesis/test_engine.py::TestRenderFetchPolicy::test_xhtml2pdf_backend_renders_with_remote_resources_refused`; `lib/idp_common_pkg/tests/unit/synthesis/test_engine.py::TestRenderFetchPolicy::test_seed_renderer_is_left_alone_without_the_policy_module`; `lib/idp_common_pkg/tests/unit/synthesis/test_engine.py::TestSynthesizeShaping::test_generator_is_given_an_html_renderer`; UNVERIFIED: the tool inventory was taken by reading the pinned wheel, not by running it, and no test asserts the `Dockerfile` pins |

### FEAT.T06: An Extension Builds Third-Party Code and Model Weights into an In-Account Image

| Attribute | Value |
|-----------|-------|
| **Threat ID** | FEAT.T06 |
| **Category** | STRIDE: Tampering, Information Disclosure |
| **Description** | The *Decision Model: Strands Decider* extension ships a Lambda container image built from the upstream `strands-labs/strands-decider` repository and model weights downloaded from a model hub, and installs it as the decision model that section classification and extraction confidence call. The image is built when the release is published (the image build's `dockerfile` recipe), on the publishing host or, where that host cannot run its arm64 build steps natively, in an AWS CodeBuild arm64 build the publish creates in the publishing account (the remote arm64 builder), and the install copies it into the customer's account pinned by digest; through release 0.6.18 it was built in the account by CodeBuild. The function then receives section text or page images, field names and extracted values (HOOK.T09). Whatever the upstream source, its Dockerfile's dependencies or the model repository contain at build time runs inside the account with document content as input, and the upstream Dockerfile's build steps run on the publishing host or in that CodeBuild build. |
| **Attack Vector** | A compromised upstream commit, a dependency the upstream Dockerfile installs from PyPI, the PyTorch index or a public container registry, or a model repository that changes what a revision name resolves to. A publisher pins a revision from a fork. |
| **Impact** | Code chosen by a third party processing document content inside the account, with the ability to send it out over the function's internet egress; decisions skewed by tampered weights. |
| **Likelihood** | Low |
| **Severity** | High |
| **Affected Components** | `feature-platform/decision-model-decider/` (`template.yaml`, `image/image.json`), `lib/idp_sdk/idp_sdk/_core/images/dockerfile_build.py`, the extension's ECR repository, the `GENAIIDP-decider` function |
| **Mitigations** | **Pins.** The upstream repository, its source revision and the model revision are publish inputs in `image/image.json`, and each revision must be a 40-character commit SHA, so a stack can no longer choose them. Before building, the publish confirms through the hub API that the model revision resolves to itself (refusing a branch name) and refuses a source commit that is on no branch or tag of the upstream repository (refusing a fork commit); the build context is `git archive` of that commit. **Licences.** The upstream Dockerfile deletes the repository's LICENSE and ships no model licence, so the descriptor's addFiles puts the strands-decider LICENSE and THIRD_PARTY_NOTICES.md, the model's and its base model's licences and llama.cpp's under /licenses/, each fetched file pinned by SHA-256. **Image.** The template names the image by its digest, so the function runs exactly the published image; the ECR repository scans on push, is encrypted with the host stack's key and has immutable tags. **Roles.** No build runs in the deployed account's stack, so the stack has no CodeBuild role. The remote arm64 builder's role, in the publishing account, can be assumed only by its own CodeBuild project (`aws:SourceAccount`, `aws:SourceArn`), and can only write its own log group, read the staged `input/` objects and write `output/` objects under `idp-remote-arm64-builds/` of the artifacts bucket, with no IAM permission and no ECR push, and, when a build needs them, the bucket's customer managed KMS key through S3 only and ECR pull on the private registry-mirror repositories its images come from (with `ecr:GetAuthorizationToken`, which takes no resource); the publisher role in `iam-roles/publisher` creates that role with fixed policies and holds no IAM write itself; each build's staging key carries 128 random bits and the role cannot list the bucket, so a build cannot find another build's objects; the publish checks the downloaded image's SHA-256 and manifest digest against the build's own report, which catches a truncated or corrupted transfer and a mismatched import but not tampering by whatever can write that build's `output/` prefix, since the report sits beside the image there; it deletes the staged objects, and refuses to use or change a project, role or log group of that name it did not tag; the decider function's role holds logs and X-Ray only, so it reaches no bucket, table or other function. **Delivery.** The extension stack's own image bootstrap copies its images from the release's published image layout, named by a manifest key and SHA-256 the publish stamps into the template, into the extension's ECR repository before any resource that pulls one is created; the bootstrap's role reaches only that repository, the release's `images/` prefix and its own stack. An extension published from outside the accelerator's checkout (`idp-feature-cli publish --platform-checkout`) is built by the same engine; its first-party packages and its bootstrap and neutraliser sources come from the platform checkout it names, and each `addFiles` URL must be `https` and carry a SHA-256. Installing the extension is an Admin action through the extension catalog (FEAT.T03); the extension Terraform runner refuses to install it (FEAT.T07). |
| **Residual risk / recommendation** | Integrity rests on git and hub content addressing; the transitive dependencies the upstream Dockerfile installs are pinned only as upstream wrote them and are not verified here, and the build is not byte-reproducible, so the published digest is the digest of the publish that built it. The upstream Dockerfile's build steps run on the publishing host inside BuildKit's containers, with network access, so they can reach whatever that host's network reaches, including, on an EC2 host whose instance metadata service answers containers, the instance role's credentials (inferred, not exercised); publish from a host whose credentials a build step cannot reach (IMDSv2 with a hop limit of 1, or no instance role), and keep release credentials out of the build's environment. In the remote arm64 builder the same steps run with CodeBuild's network, but not with the build's credentials: before it creates the builder, the build rejects traffic from its BuildKit containers to the CodeBuild credentials endpoint (169.254.170.2) and the instance metadata service (169.254.169.254, and fd00:ec2::254 where Docker's bridge carries IPv6, best effort), and refuses to build if it cannot install the IPv4 rules. Measured in December 2026 with a probe Dockerfile: without the rules a RUN step reached the credentials endpoint (it saw no AWS environment variable, so not the path serving this build's credentials) and not IMDS; with them it reached neither, and kept its internet access. A step that found a way around that would have the role's reach: it could rewrite its own build's image and report together, which the publish cannot detect, and could reach another build's objects only by guessing its 128-bit staging key. Anyone in the publishing account with `codebuild:StartBuild` on the project can also start a build with a buildspec of their own and so act as that role; grant that action only to identities that publish. The decider function has no VPC configuration, so code in the image can reach the internet with the content it is sent. Review the pinned commit before publishing or changing it, and treat a pin change as a code change. An out-of-tree publish trusts the platform checkout it names as it trusts its own source. |
| **Evidence** | `lib/idp_sdk/tests/unit/test_images_dockerfile_recipe.py::test_a_commit_on_no_branch_or_tag_is_refused`; `lib/idp_sdk/tests/unit/test_images_dockerfile_recipe.py::test_a_hub_revision_that_is_not_a_commit_is_refused`; `lib/idp_sdk/tests/unit/test_images_dockerfile_recipe.py::test_the_hub_revisions_are_checked_before_the_build`; `lib/idp_sdk/tests/unit/test_remote_arm64_builder.py::test_the_role_reaches_only_its_log_group_and_its_staging_prefix`; `lib/idp_sdk/tests/unit/test_images_remote.py::test_a_remote_image_whose_digest_differs_from_the_reported_one_is_refused`; `lib/idp_sdk/tests/unit/test_images_remote.py::test_run_sh_blocks_the_metadata_endpoints_or_refuses`; `lib/idp_sdk/tests/unit/test_images_remote.py::test_the_decider_image_carries_every_upstream_licence_and_notice`; `scripts/tests/test_feature_stack_host_contract.py::test_the_extension_copies_its_own_images_before_anything_pulls_one`; `scripts/tests/test_feature_stack_host_contract.py::test_the_bootstrap_role_reaches_only_this_stack`; UNVERIFIED: the build has not been exercised against a hostile upstream, and this review did not observe the extension's image copy or digest pin in a deployed stack |

### FEAT.T07: The Extension Terraform Runner Is a Standing High-Privilege Principal That Applies Published Modules

| Attribute | Value |
|-----------|-------|
| **Threat ID** | FEAT.T07 |
| **Category** | STRIDE: Elevation of Privilege, Tampering, Information Disclosure |
| **Description** | On a host deployed with Terraform and `EnableExtensionTerraformRunner=true` (default `false`; a CloudFormation stack gets none of it), an Admin can install, update or uninstall an extension from the web UI, and an ECS Fargate task (`ExtensionTerraformRunnerTaskDefinition`) runs `terraform init`, `plan` and `apply` (or `destroy`) of that extension's published module in the account with `ExtensionTerraformRunnerTaskRole`. Because a module creates the extension's IAM roles, managed policies, Lambda functions, state machines, buckets, tables, queues, topics, alarms, ECR repositories and HTTP APIs, the task role holds create, change and delete permissions for all of them, and a run can create a function under a role of its own making and invoke it. The role is therefore a standing privileged principal in the account, and what it does on any run is decided by the module it applies. |
| **Attack Vector** | (a) The module a run applies is harmful: published that way, or replaced in the bucket it is read from (the release's artifacts bucket for a bundled or open-source extension, a seller's bucket for a marketplace one), or named by a catalog entry that was changed. (b) A module reaches resources that match the role's patterns but are not the extension's own: S3 buckets matching `*-feature-*` or `*-cfnbridge-*` and HTTP APIs anywhere in the Region (including other IDP deployments' in the account), an IAM role of a CloudFormation-installed extension (named `<MainStackName>-feature-*`, carrying neither CloudFormation's tag nor the runner's), or any resource of an extension installed with `idp-feature-cli deploy --terraform` with its state elsewhere. (c) Code a run installs uses the reach of the role boundary it runs under. (d) An Admin session is used to start runs. |
| **Impact** | Resources outside the extension changed or deleted; an extension role's trust or attachments changed; code in the account with data access to the host's buckets, tables, queues and topics, including its documents and results. |
| **Likelihood** | Low (requires the opt-in runner on a Terraform host, and either a harmful published module or Admin access) |
| **Severity** | High |
| **Affected Components** | `feature-platform/main-stack-extensions/template.yaml` (`ExtensionTerraformFunction` and its role, `ExtensionTerraformRunnerTaskRole`, `ExtensionTerraformRunnerFunctionsPolicy`, `ExtensionTerraformRunnerDataPolicy`, `ExtensionRoleBoundaryPolicy`, `ExtensionTerraformRunsTable`, `ExtensionTerraformStateBucket`, `ExtensionTerraformRunnerTaskDefinition`), `lambdas/extension_terraform/index.py`, `terraform_runner/runner.py`, `lib/idp_sdk/idp_sdk/_core/extension_terraform_host.py` |
| **Mitigations** | **Who starts it.** Only the Admin group, through `startExtensionTerraformRun` (the dispatcher's group floor and the function's own check); the caller names only the extension id (`^[a-z0-9][a-z0-9-]{0,62}$`) and an action from `install`, `update`, `uninstall`, and a run id and log token must have the shapes the API issues. The task role trusts `ecs-tasks` in the account only (`aws:SourceAccount`), and only the extension Terraform function holds `ecs:RunTask` on the runner's task definition (conditioned on its cluster) and `iam:PassRole` on its two roles; that function is tagged `idp:api-resolver`, which the fallback boundary denies invoking. One run per extension: a conditional lock row refuses a second with 409 until the first ends, and a lock whose task has stopped is taken over. **Which module.** Only the one the host's catalog names, read only from `<prefix>/extensions/<id>` in the host's artifacts bucket or, for a marketplace entry, the seller bucket the entry names for the Region; the pointer must name the release `latest.json` names and the extension's own zip key, the zip must match both the pointer's sha256 and the `.sha256` beside it, and it must be an extension module. The function and then the task each read and check it. A release whose catalog entry publishes no Terraform module (it lists no `ssm` in `hostValueSources`), or whose module pointer S3 reports missing, is refused before anything is read. The runner manages only extensions whose state is in its own state bucket: those it installed, and those installed with `idp-feature-cli deploy --terraform --terraform-state runner`, which keeps the state there (the host publishes the bucket as `/idp/<host>/ExtensionTerraformStateBucketName`), applies the same runner tag to every resource and puts the runner's permissions boundary (published as `/idp/<host>/ExtensionTerraformPermissionsBoundaryArn`) on every role it creates; an update or uninstall of an extension with no state there, or with an emptied or unreadable one, is refused and names the command that does it where it was installed, and an extension installed with CloudFormation is refused outright. The provider's default tags are also written into an extension HTTP API's OpenAPI body, so the API keeps the runner tag after its first apply. The runner refuses a plan that deletes or replaces a resource holding data, and refuses the Strands Decider and the Test Set Generator, whose templates name resources outside the names it may create. Terraform and its providers are in the image, pinned and checksum-verified, so a run reaches no registry. **Tag- and name-scoped writes.** Every resource a run creates carries `idp:extension-runner=<MainStackName>` (the provider's `default_tags`), and the writes IAM can condition on a tag require it, on the request at creation and on the resource afterwards: IAM roles and managed policies (and `iam:PassRole`, through `iam:ResourceTag`), Lambda functions, Step Functions state machines and ECR repositories. Log groups, DynamoDB tables, SQS queues, SNS topics, CloudWatch alarms and event source mappings are scoped to `<MainStackName>-feature-*`. A Deny refuses writing, tagging or passing any resource that carries `aws:cloudformation:stack-id` (reads excepted). **No escalation through IAM.** Creating a role and putting, attaching or detaching its policies, or setting its boundary, require the extension role boundary on the role (the host's `PermissionsBoundaryArn`, or else `ExtensionRoleBoundaryPolicy`, which is not named `<MainStackName>-feature-*` and so cannot be changed by a run); attaching is limited to AWS managed service-role policies, `AWSXrayWriteOnlyAccess` and the extension's own managed policies; `iam:DeleteRolePermissionsBoundary` and every `sts:AssumeRole*` are denied. **The fallback boundary** grants no IAM permission write, Lambda only on the extension's own tagged functions and the host's `<MainStackName>-fp-*` install functions, never a function tagged `idp:api-resolver`, starting only tagged state machines, passing only tagged extension roles, KMS only to encrypt, decrypt, describe and grant to an AWS service, and denies changing the policies, encryption, lifecycle, retention or existence of a bucket, table, queue, topic or log group that is not the extension's own. **Its own resources.** State is one object per extension in a retained, versioned bucket encrypted with the host's key, with access logging and a TLS-only policy, locked with `use_lockfile`; the module zip a run applied is kept beside it. Runs are rows of a DynamoDB table on the host's key; the run log is Admin-only. |
| **Residual risk / recommendation** | The sha256 check proves the zip is the one published, intact; it does not authenticate the publisher, because the pointer, the `.sha256` and the zip come from the same bucket, so whoever can write that bucket (the release's publisher, or a marketplace seller) or the host's catalog object decides what a run applies; this is the same trust a CloudFormation install of that extension places in its publisher. The S3 bucket and HTTP API patterns are wider than this host: they reach other IDP deployments' extension buckets in the account, any bucket whose name contains `-feature-`, and every HTTP API in the Region. CloudFormation does not tag the IAM roles it creates, so a CloudFormation-installed extension's role is protected only by its missing runner tag, and a run's module could tag such a role and then change its trust or pass it; the same holds for every resource of an extension installed with `idp-feature-cli deploy --terraform` with its state outside the runner's bucket, which carries no CloudFormation tag; one installed with `--terraform-state runner` carries the runner's tag and is the runner's to manage, by design. Install each extension one way only. The role holds `logs:PutResourcePolicy`, which takes no resource-level condition, because API Gateway names it among the actions that turn on an HTTP API stage's access logging; with it a run's module can also write the account's CloudWatch Logs resource policy (inferred from the policy text; the live install measured added no statement to it). The fallback boundary is the effective reach of the code a run installs, and it includes data access (`s3:*`, `dynamodb:*`, `sqs:*`, `sns:*`, `secretsmanager:GetSecretValue`, `ssm:GetParameter*`) on any resource, so on the host's document buckets, tables and Web UI bucket, which extensions read and write; code installed this way is not confined to `features/<id>/` the way a shipped ui-deployer's own grant is (inferred: the Web UI bucket policy has no write deny). A host `PermissionsBoundaryArn` replaces the fallback and is the way to narrow it. A module also writes its own roles' trust policies, as a CloudFormation template does. The extension Terraform function's role can read the state objects, although it needs only to know that they exist. With `DeployInVPC=false` the task runs in the default VPC with a public IP. Nothing here was measured against a deployed stack in this review; the PR's live check is the record of a deployed run. Enable the runner only where these limits are acceptable, set a host permissions boundary, and limit who can write the artifacts bucket's `extensions/` prefix and the host's catalog. |
| **Evidence** | `feature-platform/main-stack-extensions/tests/test_extension_terraform.py::test_only_admins`; `feature-platform/main-stack-extensions/tests/test_extension_terraform.py::test_bad_arguments_are_refused`; `feature-platform/main-stack-extensions/tests/test_extension_terraform.py::test_a_tampered_module_is_a_client_error_before_anything_runs`; `feature-platform/main-stack-extensions/tests/test_extension_terraform.py::test_a_run_starts_the_task_with_only_the_id_and_the_action`; `feature-platform/main-stack-extensions/tests/test_extension_terraform.py::test_a_second_run_is_refused_while_the_first_is_running`; `feature-platform/main-stack-extensions/tests/test_extension_terraform.py::test_an_extension_the_runner_cannot_create_is_refused_before_it_starts`; `feature-platform/main-stack-extensions/tests/test_extension_terraform.py::test_an_update_of_an_extension_the_runner_did_not_install_is_refused`; `feature-platform/main-stack-extensions/tests/test_extension_terraform.py::test_a_run_id_or_log_token_not_of_this_api_is_a_client_error`; `feature-platform/main-stack-extensions/tests/test_terraform_runner.py::test_an_installed_module_that_does_not_match_its_sha256_is_refused`; `feature-platform/main-stack-extensions/tests/test_terraform_runner.py::test_a_refused_plan_is_recorded_at_once`; `feature-platform/main-stack-extensions/tests/test_terraform_runner.py::test_a_task_that_does_not_hold_the_lock_does_nothing`; `lib/idp_sdk/tests/unit/test_extension_terraform_host.py::test_an_entry_elsewhere_is_refused`; `lib/idp_sdk/tests/unit/test_extension_terraform_host.py::test_a_zip_that_does_not_match_its_sidecar_is_refused`; `lib/idp_sdk/tests/unit/test_extension_terraform_host.py::test_a_pointer_naming_a_zip_elsewhere_is_refused`; `lib/idp_sdk/tests/unit/test_extension_terraform_host.py::test_a_pointer_behind_the_published_release_is_refused`; `scripts/tests/test_iam_privilege_escalation.py::test_an_exempt_runtime_role_is_capped_by_the_extension_role_boundary`; `scripts/tests/test_iam_privilege_escalation.py::test_the_premise_check_refuses_each_way_of_reaching_a_foreign_role`; `scripts/tests/test_extension_runner_names.py::test_an_extension_is_refused_exactly_when_it_names_what_the_runner_cannot_create`; `scripts/tests/test_extension_runner_policy_size.py::test_each_managed_policy_of_the_runner_fits`; `feature-platform/main-stack-extensions/tests/test_extension_terraform.py::test_a_release_with_no_terraform_module_is_refused_saying_so`; `feature-platform/main-stack-extensions/tests/test_extension_terraform.py::test_an_emptied_runner_state_is_refused_as_installed_elsewhere`; `feature-platform/main-stack-extensions/tests/test_extension_terraform.py::test_the_configuration_and_its_command_carry_the_runners_boundary`; UNVERIFIED: the tag, name and CloudFormation-tag conditions and the fallback boundary's contents are read from the template; no test exercises a hostile module, and the reach of the S3 and HTTP API patterns beyond this host is inferred from the policy text |

### FEAT.T08: Host Values in Parameter Store Can Change Under an Installed Extension

| Attribute | Value |
|-----------|-------|
| **Threat ID** | FEAT.T08 |
| **Category** | STRIDE: Tampering, Elevation of Privilege, Denial of Service |
| **Description** | Extensions take the host's identity — its User Pool and app client ids, bucket and table names and ARNs, key ARN, web URL, Workflows API URL — from String parameters at `/idp/<host>/<Name>`, and an extension's own grants and settings are built from those values. `idp-cli` and the SDK read the same parameters, and the client values beside them, to address a deployment: on a host that publishes the contract at the revision a command needs, its buckets, tracking and review tables, document queue, state machine, lookup and API resolver functions, chat memory table, reporting database, tenancy parameters and retention period are taken from Parameter Store in preference to CloudFormation, with CloudFormation read only when the contract is absent, older, incomplete or unreadable (`idp_sdk._core.stack_info`). A CloudFormation extension with `HostValueSource=ssm` resolves them when its stack is created or updated and keeps them; an extension installed with Terraform reads them as `aws_ssm_parameter` data sources at every plan, as does the extension Terraform runner. An imported CloudFormation export could be changed only by the exporting stack, and CloudFormation refused a host update that changed one while it was imported. A parameter has neither property: any principal with `ssm:PutParameter` on it can overwrite it, and a host update that replaces a resource changes the value with nothing refusing. |
| **Attack Vector** | (a) A principal in the account with write access to `/idp/<host>/*` sets a value naming a resource of its choosing; the next install, update, re-apply or Terraform plan of an extension takes it, and the extension's role is granted, and its code uses, that resource; or the next `idp-cli` or SDK command against the deployment, run with an operator's credentials, uploads documents to, invokes, reads results from or writes to the resource the parameter names. (b) A host update replaces a resource an extension names (for example its User Pool client) and the extension keeps the old value. |
| **Impact** | An extension that reads or writes document data at a resource outside the host, or authorizes its API against a pool or client the host no longer uses (inferred, where the old resource still exists); an operator's `idp-cli` or SDK command sending documents or requests to, or trusting answers from, a resource that is not the deployment's (inferred from the code; not exercised); otherwise an extension that fails at run time until it is applied again. |
| **Likelihood** | Low (requires account-level write access to the parameters, or a host update that replaces a referenced resource) |
| **Severity** | High |
| **Affected Components** | `HostValue*Parameter` resources in `feature-platform/main-stack-extensions/template.yaml` and the root template's `ApplicationWebUrl`, `HostVersion` and `HttpApiFieldFunctionMapParameterName` parameters; `lib/idp_feature_sdk/idp_feature_sdk/host_values.py`; `lib/idp_sdk/idp_sdk/_core/host_value_drift.py`; `lib/idp_sdk/idp_sdk/_core/stack_info.py` and the `idp-cli` commands that address a deployment through it; `idp-cli deploy`, `upgrade check` and `upgrade reapply-extensions`; the web UI's Update link |
| **Mitigations** | The parameters are written by the host's own deployment; no runtime role in the deployment holds `ssm:PutParameter` on a host value (the one write under `/idp/<host>/` is the data mart rollup's own `data-mart-rollup/*` prefix), and the extension Terraform runner and the fallback boundary read them only. Each is a plain String mirroring its export's value and condition, none holds a secret, and the names are append-only within contract version 1. **Host updates.** `idp-cli upgrade check` names the host values an update changes (from a change set of the update, or a saved Terraform plan) and every installed extension that reads one, from its recorded `hostValues` and the references its running template names. `idp-cli deploy` runs the same check and refuses the update when an affected extension cannot be applied again (rehearsed first), unless `--allow-stale-extensions` is given, which prints the extensions and values left stale; an imported export that will change is a refusal the override does not lift. After the update it applies each affected extension again with the template it runs now, its references pinned to the parameter versions read, and reports each result. `idp-cli upgrade reapply-extensions` finds every extension whose stack was last applied while a value it reads held something else, from each parameter's history, which also covers an update made in the console. The web UI's Update link lists the extensions that read host values and is shown only after an Admin acknowledges that they may keep old values. A Terraform-installed extension is refused with the command that re-applies it from its own root configuration. |
| **Residual risk / recommendation** | Nothing compares a parameter's value with the host's template, `idp-cli` and the SDK prefer a published value to CloudFormation's without checking it against the stack, and a re-apply takes the value the parameter holds now, so a value written outside the host's deployment is carried into every extension a re-apply or plan reaches; the integrity of host values rests on who can write `parameter/idp/<StackName>/*`. Restrict `ssm:PutParameter`, `ssm:DeleteParameter` and `ssm:LabelParameterVersion` there to the principals that deploy the host. After a console update nothing runs the check until someone runs `reapply-extensions`; the acknowledgement informs and does not refuse; `--allow-stale-extensions` leaves the extensions stale until they are applied again. Never uninstall and reinstall an extension to pick up a value, which deletes its data. None of this was exercised against a deployed stack in this review. |
| **Evidence** | `scripts/tests/test_feature_stack_host_contract.py::test_the_host_publishes_exactly_the_contract`; `scripts/tests/test_feature_stack_host_contract.py::test_each_host_value_is_a_plain_standard_string`; `scripts/tests/test_feature_stack_host_contract.py::test_a_host_value_with_an_export_has_the_exports_value_and_condition`; `scripts/tests/test_feature_stack_host_contract.py::test_the_host_values_are_append_only_against_the_previous_release`; `lib/idp_sdk/tests/unit/test_host_value_drift.py::test_an_extension_that_cannot_be_reapplied_is_refused_and_the_override_names_it`; `lib/idp_sdk/tests/unit/test_host_value_drift.py::test_an_imported_export_that_will_change_is_a_refusal_the_override_does_not_lift`; `lib/idp_sdk/tests/unit/test_host_value_drift.py::test_reapply_submits_the_template_with_its_references_pinned`; `lib/idp_sdk/tests/unit/test_host_value_drift.py::test_stale_extensions_compares_the_value_at_the_last_apply_with_now`; `lib/idp_sdk/tests/unit/test_host_value_drift.py::test_a_terraform_extension_is_refused_with_the_command_until_a_reapplier_is_registered`; `src/ui/src/components/genaiidp-layout/__tests__/navigation.updatePopover.test.tsx`; `lib/idp_sdk/tests/unit/test_host_value_drift.py::test_reapply_can_switch_the_source`; `lib/idp_sdk/tests/unit/test_stack_info_parameter_store.py::test_the_contract_is_preferred_to_the_stack_when_both_answer`; `scripts/tests/test_stack_info_contract.py::test_each_contract_value_is_what_the_cloudformation_path_reads`; UNVERIFIED: that no deployment role writes a host value is read from the templates, not asserted by a test, and who else in the account can write the parameters is outside the stack |

## 4. Security Controls Summary

| Control | Implementation | Threats Mitigated |
|---------|---------------|-------------------|
| **Admin-gated install/subscribe** | `subscribeFeature` / `unsubscribeFeature` / `getFeatureLaunchUrl` and the three extension Terraform operations Admin-only, server-side enforced | FEAT.T01, FEAT.T03, FEAT.T07 |
| **Out-of-band deployment** | Feature install is a CloudFormation stack deploy or a Terraform apply with the operator's credentials; the in-account runner is opt-in, Terraform-host only and Admin-started | FEAT.T01, FEAT.T03, FEAT.T07 |
| **Host-value contract** | Host values read only through the `HostValueSource` pair, checked by `idp-feature-cli validate` and a repository test; read values recorded in the registration | FEAT.T03, FEAT.T08 |
| **Host-value drift handling** | `upgrade check`, `deploy` refusal unless `--allow-stale-extensions`, re-apply with pinned references, `upgrade reapply-extensions` from parameter history, acknowledgement before the UI's Update link | FEAT.T08 |
| **Fixed host install functions** | Extensions invoke `<host>-fp-*` by name; each ui-deployer granted exactly the functions its code calls; API resolvers denied | FEAT.T03 |
| **Per-extension upgrade neutraliser and version guard** | Neutraliser limited to its own stack's target functions by stack-id tag; a stale `unregisterFeature` from an older release deletes nothing | FEAT.T03 |
| **Catalog-bound, checksum-checked modules** | Runner and generated configuration use only the catalog's module from the release's `extensions/` prefix or the seller bucket, checked against pointer and `.sha256`, by the function and again by the task | FEAT.T07 |
| **Runner role limits** | Runner tag required on taggable writes; `<host>-feature-*` names elsewhere; CloudFormation-tagged resources denied; extension role boundary required for every IAM permission write; no boundary removal, no `sts:AssumeRole*`; one run per extension; only extensions whose state is in the runner's bucket are updated or uninstalled, and a release with no Terraform module is refused | FEAT.T07 |
| **Extension API access logs** | Each bundled extension's backend HTTP API stage logs one line per request, never a body, to its own group on the host's key; a Terraform install logs the bridge bucket's access to the host's logging bucket | FEAT.T03 |
| **Signed simulator control calls** | With a simulator control endpoint, `unsubscribeFeature` signs with SigV4 and its role may invoke only that one function; a non-function-URL endpoint is refused, not called unsigned | FEAT.T03 |
| **Prefix-scoped bundle writes** | ui-deployer IAM policy limited to `features/${FeatureId}/*` | FEAT.T01, FEAT.T04 |
| **Same-origin bundle delivery** | Bundles served from the host Web UI bucket; no third-party CDN in the trust path | FEAT.T01 |
| **Permissions boundary** | `PermissionsBoundaryArn` forwarded + attached to feature roles; static regression test | FEAT.T03 |
| **Hook invoke scope** | Pipeline-hooks dispatcher may invoke only functions tagged `idp:feature-id` or named `GENAIIDP-*` | FEAT.T03 |
| **Short bundle cache TTL** | `Cache-Control: max-age=300` matching CloudFront TTL | FEAT.T04 |
| **Feature-owned sensitive storage** | Feature data (e.g. PII mappings) in the feature's own encrypted tables | FEAT.T03 |
| **Commit-pinned image builds** | Strands Decider source and model revisions are publish inputs that must be 40-character SHAs; fork and branch revisions refused before the build; image pinned by digest and copied by the extension's own bootstrap against the release manifest's SHA-256; scan on push; logs-only function role | FEAT.T06 |
| **Pinned generator and local-only rendering** | Test Set Generator pins `seed-data` and `xhtml2pdf`, names the `xhtml2pdf` backend, and renders with `ResourceAccessPolicy(allow_remote=False)` | FEAT.T05 |

## 5. Open Items

The **Status** column below is about each open *item* (work or a decision still
outstanding), not the threat's generated status: every threat listed here is
*Partially Mitigated*, *Mitigated* or *Accepted* in the risk register, and none is *Open*.

| Item | Threat | Status |
|------|--------|--------|
| No SRI/digest/signature verification on `ui-bundle.js` at load | FEAT.T01, FEAT.T04 | **Open** — recommended primary fix |
| Feature UI runs unsandboxed in host origin with host API client | FEAT.T01 | **Accepted** for bundled/first-party; **open** for third-party |
| `expectedVersion` mismatch warns but loads anyway | FEAT.T04 | **Open** |
| No permissions boundary required for third-party feature installs | FEAT.T03 | **Open** — recommend documenting as a prerequisite |
| Feature registry readable by all roles | FEAT.T02 | **Accepted** — design requirement |
| Decider image's transitive dependencies are not verified; the publish build and the function have open egress | FEAT.T06 | **Open** — recommendation |
| Test Set Generator runtime has outbound internet access; render policy falls back to SEED's renderer if the pinned packages change shape | FEAT.T05 | **Accepted** — the pins hold it; no VPC mode is offered |
| Extension Terraform runner: S3 and HTTP API patterns wider than this host; `logs:PutResourcePolicy` on the account's CloudWatch Logs resource policy; CloudFormation-created extension roles reachable through their missing runner tag; the fallback boundary's data access is the reach of installed code; the module's integrity check does not authenticate its publisher | FEAT.T07 | **Open** — documented; set a host permissions boundary, install each extension one way, and keep the runner off where these limits are not acceptable |
| Host values in Parameter Store: integrity rests on who can write `parameter/idp/<StackName>/*`, re-apply carries the current value into extensions, and `idp-cli` and the SDK address the deployment from those values | FEAT.T08 | **Open** — recommend restricting writes there to the host's deploying principals |
