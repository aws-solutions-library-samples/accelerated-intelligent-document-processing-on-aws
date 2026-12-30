<!-- Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved. -->
<!-- SPDX-License-Identifier: MIT-0 -->

# Security

This directory is the home for the accelerator's security artifacts, so that
coverage and results are **auditable and easy to review**.

For an orientation to the threat model before the corpus itself, see the published
[Threat Model](../docs/threat-model.md) page.

```
security/
├── README.md            ← you are here: coverage, goals, how to run each test
├── threat-modeling/     ← STRIDE threat model, mitigations, per-feature threats
└── test-results/        ← curated, public-safe result snapshots, one folder per release
```

## The four security tests

Each test has a clear goal, an owning script/tool, and an operator skill. Raw
output goes to gitignored `scratch/`/`.srt/`; **curated, redacted summaries are
published under [`test-results/`](./test-results/)** (see that directory's
README for the curation process).

| Test | Goal / coverage | Run with | Owning script | Skill |
|------|-----------------|----------|---------------|-------|
| **SRT** — SAST & dependency scan | Static analysis (Bandit, Semgrep, Checkov), dependency inventory (Syft), and a security-matrix review across the whole repo. Gate = any **HIGH** finding whose `status` is `Open` **or `reopened`** — `reopened` is what SRT records when a finding it had marked resolved/suppressed is detected again, so only `suppressed`/`resolved` are accepted dispositions. | `make srt-scan` (or `make srt`) | `scripts/srt/run.py`; suppression register `scripts/srt/issues.json` | [`srt-security-scan.md`](../.claude/skills/srt-security-scan/SKILL.md) |
| **ZAP DAST** — dynamic API scan | OWASP ZAP baseline/active scan of the deployed UI API (`POST /op/{field}`), seeded from a generated OpenAPI spec of every operation. Gate = any **High** alert. | `make stacktest-zap STACK_NAME=…` | `scripts/sdlc/run_stacktest.py zapdast`; rules `scripts/sdlc/zap-rules.conf` | [`run-stack-tests.md`](../.claude/skills/run-stack-tests/SKILL.md) |
| **RBAC static** — authorization scan | Offline (no AWS, CI-safe) cross-check of the API op universe vs. schema `@aws_cognito_user_pools` directives vs. the expectations file, catching drift and missing server-side checks. | `make api-test-static` | `scripts/sdlc/scan_api_rbac.py`; expectations `scripts/api_rbac_expectations.yaml` | [`api-rbac-test.md`](../.claude/skills/api-rbac-test/SKILL.md) |
| **RBAC dynamic** — live authorization tests | Against a deployed stack: temporary Cognito users (one per group + config-version-scoped Author + a second user for IDOR) exercise every op × every role + unauthenticated + malformed/expired tokens, plus the AppSec mandatory-cases checklist (IDOR, token lifecycle, TLS, input validation, deleted-resource). Gate = any hard failure. | `make api-test STACK_NAME=…` | `scripts/test_api_rbac.py` | [`api-rbac-test.md`](../.claude/skills/api-rbac-test/SKILL.md) |

### Additionally: AWS Continuum penetration test

A fifth, manual test is published in the same snapshot. `make stacktest-continuum` has the
AWS Continuum service probe a throwaway stack as signed-in Admin, Author and Viewer users
([`run-stack-tests.md`](../.claude/skills/run-stack-tests/SKILL.md)). It bills per task-hour,
so it is run once per release and has no gate: its findings are triaged by a maintainer
and fixed directly. The snapshot's `continuum.md` records only counts, a coarse category
and a disposition for each finding; the export itself stays in gitignored `scratch/`. See
[`test-results/README.md`](./test-results/README.md).

### Additionally: Seller Entitlement Service tests

The [Seller Entitlement Service](../feature-platform/seller-entitlement-service/README.md)
has its own security tests, kept **separate from the four above** because it is a
different thing: it deploys into an AWS Marketplace **seller** account rather than
a customer's, and its protected assets (token signing key, customer roster,
revenue) belong to the seller. Its threats are `SELL.T01–T10`.

| Test | Goal / coverage | Run with |
|------|-----------------|----------|
| **Template security (static)** | 16 assertions on the invariants that live in CloudFormation, where handler tests cannot see them and `cfn-lint` only checks syntax: SigV4 required, no `Authorization: NONE`, resource policy pinned to `POST /activate`, throttling + reserved concurrency, marketplace grants read-only, `kms:Sign` only, `dynamodb:UpdateItem` only, asymmetric key, no wildcard key-policy principal, retain policies, SSE/PITR, caching explicitly off, no hardcoded account ids. Every assertion is **mutation-tested**. | `make test-packages-cicd` (per commit in CI) |
| **Payload robustness (fuzz)** | ~60 hostile payloads asserting the handler never raises, never 5xx, and never reflects input: wrong JSON types, deep nesting, CRLF/null-byte log forging, injection and template strings, homoglyphs, format specifiers, huge numbers. | `make test-packages-cicd` (per commit in CI) |
| **Live activation (dynamic)** | Against a deployed stack: unsigned → 403, unentitled → 403 with no internal detail, unknown product byte-identical to unentitled, malformed → 400 not 502, hostile corpus over signed HTTP, and a real signature verification against the published public key. | `python feature-platform/seller-entitlement-service/tests/dynamic_activation_test.py --endpoint … --product-id …` (manual) |

These are **not** part of the curated `test-results/` snapshot: the first two are
ordinary unit suites in the per-commit gate, and the third needs a deployed seller
stack plus a subscribed buyer account. Fold them in if a release ever needs
seller-side evidence.

> **ZAP DAST does not apply to this service, and that is a finding rather than an
> omission.** ZAP cannot SigV4-sign, so every request it sends is refused by the
> `AWS_IAM` authorizer *before the Lambda is invoked* — an active scan would report
> a clean 403 wall and prove nothing about the parser. The payload-robustness
> corpus covers that goal directly instead.

## When each security test runs

The tests above are described by what they check. This section says when each one
runs: on every pull request or merge request, on a schedule, at release validation,
or only when someone runs it. Three things make the answer less obvious than it
looks:

- **GitHub and GitLab run the same per-change gates** (asserted by
  `scripts/tests/test_ci_gate_parity.py`). GitLab also runs them on every branch
  push, while GitHub runs them on pull requests only.
- **Everything that needs a deployed stack runs on GitLab only**, because only
  GitLab holds AWS credentials. A GitHub pull request is therefore covered by none
  of the live tests.
- **No check blocks a merge on GitHub**, because neither `develop` nor `main` has
  branch protection. A red security gate is visible, not enforced. See "Visible is
  not blocking" in [`CLAUDE.md`](../CLAUDE.md) and `make check-branch-protection`.

| Test | Every PR / MR | Scheduled | Release validation | Otherwise |
|------|---------------|-----------|--------------------|-----------|
| **SRT** (SAST, dependency inventory, security matrix) | Yes, both CIs: GitHub `security-checks.yml` → `SRT Security Review`, GitLab `srt_security_review` (GitLab also runs it on every branch push) | Inside every scheduled GitLab pipeline on `develop`, as part of the same job set | Tier A (offline gates) and tier B (curated into the snapshot) | `make srt-scan` |
| **Dependency audit** (SCA against OSV) | Yes, both CIs: GitHub `Dependency Audit (SCA)`, GitLab `dep_audit` | Daily on `develop` through `.github/workflows/dep-steward.yml`, which runs the audit and opens version bumps for what it finds | Tier A | `make dep-audit` |
| **RBAC static** (offline authorization scan) | Yes, both CIs, inside `make api-test-static` in the static-checks job | Inside every scheduled GitLab pipeline | Tier B | `make api-test-static` |
| **RBAC dynamic** (live authorization matrix) | No. On a GitLab MR to `develop` it runs only when someone presses the manual `integration_tests` button, where it is step 12 | Nightly, as step 12 of GitLab `integration_tests` | Tier B | `make api-test STACK_NAME=…` |
| **ZAP DAST** (dynamic API scan) | No | Weekly, on the GitLab variant-probe schedule (`IDP_RUN_PROBES=true`), only while that schedule is active in the GitLab project | Tier B | `make stacktest-zap STACK_NAME=…` |
| **Tenant isolation** (`TenantIsolationMode=Strict`) | No | Weekly, on the same variant-probe schedule, while it is active | A live-stack tier the release validation runs | `make stacktest-tenancy` |
| **AWS Continuum penetration test** | No | None | Tier L, once per release; findings are triaged, there is no pass or fail | `make stacktest-continuum` |
| **Cognito authorization behaviour** | No | None | — | `make live-auth-checks`, `make verify-idp-federation`, when changing the pre-token trigger, `getStepFunctionExecution` or client attribute permissions |
| **Static guards** (committed account ids, threat-model currency and evidence) | Yes, both CIs: `check-account-ids` and `check-threat-model-currency` in `make lint-cicd`, `test_threat_model_evidence.py` in `make test-packages-cicd` | — | Tier A | `make lint` |
| **Seller Entitlement Service**: template security and payload fuzz | Yes, both CIs, in `make test-packages-cicd` | — | — | `make test-packages-cicd` |
| **Seller Entitlement Service**: live activation | No | None | — | Manual; needs a deployed seller stack (see above) |
| **CodeQL** (GitHub code scanning) | Yes, on GitHub pull requests and pushes to `develop`: the `Analyze (python)`, `Analyze (javascript-typescript)` and `Analyze (actions)` checks | Weekly, on GitHub's own schedule | — | — |
| **GitHub secret scanning with push protection** | Every push to GitHub: a push carrying a recognised provider secret is refused | Continuous over the repository | — | — |
| **Dependabot security updates** | — | GitHub opens a pull request when an advisory affects a dependency | — | Triaged with the [`dependabot-prs`](../.claude/skills/dependabot-prs/SKILL.md) skill |

The release-validation tier letters refer to
[`release-validation`](../.claude/skills/release-validation/SKILL.md). Tier B runs
`make security-results`, which writes the snapshot under
[`test-results/<version>/`](./test-results/). The per-release verdicts are in the
[Release Validation Records](../docs/release-validation/README.md).

The last three rows are **GitHub repository settings, not files in this tree**.
CodeQL uses GitHub's *default setup*, so there is no workflow file for it in
`.github/workflows/`. Its alerts and the secret-scanning alerts are visible only to
maintainers, in the repository's Security tab, and are not curated into
`test-results/`. Neither is a gate: nothing in either CI reads their results. Since
this file cannot keep a setting in sync, read the live state rather than trusting
this table:

```bash
gh api repos/<owner>/<repo>/code-scanning/default-setup   # CodeQL languages, suite, schedule
gh api repos/<owner>/<repo> --jq .security_and_analysis    # secret scanning, push protection, Dependabot
```

The schedules are GitLab project settings (**Build › Pipeline schedules**), so a
scheduled row runs only while its schedule exists and is active. What each schedule
runs is in [`docs/testing.md`](../docs/testing.md) (sections 5 and 6) and
[`scripts/sdlc/docs/CI_TEST_COVERAGE.md`](../scripts/sdlc/docs/CI_TEST_COVERAGE.md).

### How the tests relate to the threat model

The RBAC suites map to specific threat IDs in
[`threat-modeling/feature-threats/rbac-authentication.md`](./threat-modeling/feature-threats/rbac-authentication.md)
— e.g. AUTH.T09 (IDOR), AUTH.T10 (token lifecycle), AUTH.T11 (TLS), AUTH.T12
(input-shape validation). SRT and ZAP provide broad SAST/DAST coverage
complementary to the per-feature threat analysis. The full threat register is in
[`threat-modeling/threat-id-glossary.md`](./threat-modeling/threat-id-glossary.md),
and [`threat-modeling/README.md`](./threat-modeling/README.md) lists the open items
requiring action, with each one's status (at the 0.7.0 review no threat is
**Open**; the listed items are Partially Mitigated with a named residual, or
Mitigated and kept as the record of what their fix covered).

Read the **Open** list with one convention in mind: a mitigation that depends on a
change which has not merged is recorded as *pending*, with its issue number, and
does **not** upgrade the threat's status. So an Open threat with a named issue is
still an Open threat today.

#### Known coverage gaps in the automated tests

The threat model records where these four tests do **not** reach, so a green
gate is not mistaken for full coverage:

| Surface | Covered? | Threat |
|---------|----------|--------|
| UI API `POST /op/{field}` (every declared operation × 5 groups) | **Yes** — RBAC static + dynamic | AUTH.T03, AUTH.T08 |
| A field the dispatcher can route but nothing behind it authorizes | **Partly** — the dispatcher refuses an operation with no manifest entry (issue #928), and the static scan checks that each declared scope or ownership rule has an enforcement pattern; checks narrower than the group floor are still written per resolver | AUTH.T16 |
| Hook failure containment across the seven pipeline hook points | **Yes** — offline state-machine tests assert that `onError: fail` reaches a terminal failure state at each point (`patterns/unified/tests/test_workflow_hook_fatal_catch.py`) | HOOK.T07 |
| Breadth of the shipped CloudFormation deployment service role | **Partly** — `scripts/sdlc/validate_service_role_permissions.py` checks the role has what the stack needs, not that it has no more | SDK.T05 |
| Chat streaming **Lambda Function URL** (`/chat/*`) | **Partly** — offline tests of the stream processor cover the ID-token, group and session-owner checks (`src/lambda/chat_stream_processor/tests/test_route_identity.py`), and `make api-test` has live cells for this transport that report only when run against a deployment | CHAT.T03, CHAT.T06 |
| **Jobs API** (`/jobs`, M2M OAuth realm) | **Partly** — the Jobs API stack test, run by hand or on the weekly schedule, asserts the unauthenticated refusal and the creating client's own read; no test presents a single-scope or second-client token | JOB.T02 |
| Object-read key scoping — per-user axes (`getFileContents`, `getFilePresignedUrl`, `getFilePresignedUrls`) | **Yes** — out-of-scope-key cases for both axes and all three fields, offline (`get_file_contents_resolver/test_key_scope.py`) | UI.T06 |
| Object-read key scoping — per **document** | **Partly** — the configuration-profile axis is covered offline (`get_file_contents_resolver/test_document_scope.py`: out-of-profile document, unidentifiable key, unstamped document, whole-batch refusal), and the absence of the browser's own S3 grant is pinned (`scripts/tests/test_browser_s3_grants.py`). Document *ownership* is not modelled at all, so for a caller with no `allowedConfigVersions` there is no out-of-scope case to write | UI.T06, #1033 |
| CSP in `WebUIHosting=APIGateway` mode | **Partly** — the API Gateway hosting stack test (`validate_apigw_global_hosting` in `scripts/sdlc/codebuild_deployment.py`, run by hand or on the weekly variant-probe schedule) fetches the web UI's page and asserts its Content-Security-Policy names no origin but the web UI's own in `script-src` and `style-src`; the private (VPC-only) variant cannot be fetched from the test runner and is checked only structurally, and ZAP scans the API, not that mode's page responses | UI.T07 |
| Feature UI bundle integrity | **No** — no SRI/digest check exists to test | FEAT.T01 |
| Seller activation endpoint — auth, IAM, payload robustness | **Yes** — template-security + payload-fuzz suites, per commit | SELL.T02, T03, T05, T07, T09 |
| Seller activation endpoint — deployed stage behaviour | **Manual only** — the live test needs a deployed seller stack | SELL.T02, T07 |
| Seller activation — positive path (token issued and verifies) | **No** — needs product ownership *and* a subscribed buyer account, so it cannot run in a build account | SELL.T06 |
| Buyer-side token verification and grace period | **No** — implemented in the closed-source extension repo, outside this gate | SELL.T06, T08 |

Closing these is tracked in
[`threat-modeling/risk-assessment/risk-matrix.md` §5](./threat-modeling/risk-assessment/risk-matrix.md#5-recommendations).

### Regenerating the threat model export

`threat-modeling/deliverables/threat-model.tc.json` is **generated** from the
Markdown corpus — do not hand-edit it:

```bash
python3 security/threat-modeling/scripts/build_threat_model.py          # regenerate
python3 security/threat-modeling/scripts/build_threat_model.py --check  # CI drift gate
```

The `--check` form is now gated, together with the currency check below, by:

```bash
make check-threat-model-currency
```

### Keeping the threat model current

The corpus describes a system that keeps moving, so
[`threat-modeling/README.md`](./threat-modeling/README.md)'s Document Information
table carries a machine-readable `Last reviewed against version` field, and
`make check-threat-model-currency` fails when it falls more than one release behind
the repository's `VERSION`. One release means the gate fires once per release
cycle, at a point where there is real change to review; zero would fail the build
the moment `VERSION` is bumped at the *start* of a cycle, and two or more is how
this model previously came to describe an API that had already been replaced.

When it fires, the remedy is a review — re-derive the architecture documents from
the templates, read the `CHANGELOG.md` entries since the recorded version for new
entry points and for controls that were *removed*, update the affected entries,
regenerate the export, and bump the field **last**. The full procedure is in that
README's "Re-reviewing for currency" section. Editing the field on its own clears
the gate while turning a staleness signal into false assurance, which is worse than
the red build.

## CI gating (where these run automatically)

- **SRT** runs in the GitLab CI `security_review` stage on MRs targeting
  `develop`; the pipeline fails on any open-or-reopened HIGH finding.
- **RBAC static** is CI-safe and runs offline.
- **Threat model currency + export drift** run offline via
  `make check-threat-model-currency`, called by `make lint-cicd`, so both GitLab
  and GitHub execute them on every merge/pull request.
- **ZAP DAST** and **RBAC dynamic** need a live stack; they are on-demand
  `make stacktest-*` / `make api-test` targets (see
  [`run-stack-tests.md`](../.claude/skills/run-stack-tests/SKILL.md) for why they were
  moved out of the always-on pipeline).
- **Seller-service template-security + payload-fuzz** run offline per commit via
  `make test-packages-cicd`, called by the GitHub `developer-tests` workflow. Note
  that workflow previously ran only `lib/idp_common_pkg` plus the UI, so the
  package/Lambda suites — `idp_cli`, `idp_sdk`, `idp_feature_sdk`, the
  feature-platform resolvers, and this service — were **ungated** and ran only on
  developers' machines. The seller-service **live** test is manual (it needs a
  deployed seller stack; see that service's README for why it cannot run in a
  build account).

## Publishing a result snapshot

**One command** runs the tests and curates a public-safe snapshot into
`security/test-results/<version>/`:

```bash
make security-results STACK_NAME=<stack> REGION=<region>   # full (incl. live ZAP + RBAC)
make security-results                                      # offline-only (SRT + RBAC static)
```

**Or ask Claude Code:** *"run security tests and update results"* — it follows
the [`curate-security-results`](../.claude/skills/curate-security-results/SKILL.md)
skill.

To curate from already-run reports (no re-run):

```bash
python3 scripts/security/curate_results.py --date <YYYY-MM-DD> [--version <label>]
```

See [`test-results/README.md`](./test-results/README.md) for the full runbook
(and the step-by-step breakdown of what the one command does).
