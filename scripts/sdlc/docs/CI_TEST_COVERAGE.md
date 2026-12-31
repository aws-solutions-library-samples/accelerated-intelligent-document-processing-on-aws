# CI/CD Automated Test Coverage

## Overview

The CI/CD pipeline runs a comprehensive smoke test suite that validates all major IDP Accelerator features. Tests run in **parallel**, and every step runs to its own verdict: one failing step does not stop the others, so a run reports every failure it has.

## Running these tests manually (make target → skill)

Every test below can be run **outside** the pipeline against a live stack (dev
box, `AWS_PROFILE=default` or `idp-ci`). The deploy-variant probes run manually,
or in CI on the weekly variant-probe schedule only — never on the nightly (see the
⚠️ note under "deployment-variant probe framework"). This table is the map from each test to
its `make` target and the skill that documents how to run it.

| Test / suite | Make target | Skill |
|---|---|---|
| Primary functional suite (Steps 3–14) | *(runs in CI; deploy a stack then use the individual targets below)* | — |
| API RBAC / authorization (Step 12) | `make api-test STACK_NAME=…` (alias `make stacktest-rbac`) · static-only: `make api-test-static` | `.claude/skills/api-rbac-test/SKILL.md` |
| ZAP DAST scan | `make stacktest-zap STACK_NAME=…` | `.claude/skills/run-stack-tests/SKILL.md` |
| UX review in a real browser (functional pass/fail per flow **plus** usability findings; optionally recorded as a narrated mp4 via `scripts/ux_recorder.py`) | `make ux-test STACK_NAME=…` | `.claude/skills/ux-test/SKILL.md` |
| First-time-user stories in a confined browser (one intent-only story as one persona, judged from the journal of its tool calls; unattended, watched or paired) | `make ai-ux-test-stories-local STORY=…` · `make ai-ux-test-stories-pair STORY=… AS=…` | `.claude/skills/ux-test-stories/SKILL.md` |
| APIGateway GLOBAL hosting | `make stacktest-hosting-global` | `.claude/skills/run-stack-tests/SKILL.md` |
| WAF-enabled hosting | `make stacktest-waf` | `.claude/skills/run-stack-tests/SKILL.md` |
| APIGateway PRIVATE (VPC) hosting | `make stacktest-hosting-private VPC_ID=…` | `.claude/skills/run-stack-tests/SKILL.md` |
| Jobs API (VPC) | `make stacktest-jobsapi VPC_ID=…` | `.claude/skills/run-stack-tests/SKILL.md` |
| Tenant isolation (`TenantIsolationMode=Strict`) | `make stacktest-tenancy` · against an existing Strict stack: `make verify-tenant-isolation STACK_NAME=…` | `.claude/skills/run-stack-tests/SKILL.md` |
| Load probe: a few dozen packets at once against an existing stack (also on its own weekly schedule, while it is active) | `make stacktest-load STACK_NAME=…` (`DRY_RUN=1` touches nothing) | `.claude/skills/run-stack-tests/SKILL.md` |
| Decision-model window: the callers' largest requests against a deployed decider (on demand only) | `make stacktest-decision-window STACK_NAME=…` (`DRY_RUN=1` touches nothing) | `.claude/skills/run-stack-tests/SKILL.md` |
| List deploy-variant stack-tests | `make stacktest-list` | `.claude/skills/run-stack-tests/SKILL.md` |
| Release-vs-release benchmark | `make benchmark-release …` (alias `make stacktest-benchmark`) | `.claude/skills/run-benchmarks/SKILL.md` |
| AWS Continuum penetration test of a throwaway stack: manual, once per release, **no CI schedule runs it** (a run bills up to about 50 USD per task-hour, capped by `MAX_TASK_HOURS`) | `make stacktest-continuum MAX_TASK_HOURS=20 TEMPLATE_URL=… ADMIN_EMAIL=…` (`DRY_RUN=1` touches nothing; `CONFIRM=1` starts the job; `ACTION=teardown RUN_ID=…` cleans up) | `.claude/skills/run-stack-tests/SKILL.md` |
| In-place upgrade (X→Y) test | `make stacktest-upgrade` (pointer) | `.claude/skills/test-upgrade/SKILL.md` |
| Full offline test battery (no AWS) | `make test` | `.claude/skills/full-test-battery/SKILL.md` |
| Review of the static CI run's wall-clock time (manual; reads real CI timings on both platforms, no AWS stack) | — *(a procedure, no target)* | `.claude/skills/ci-speed-review/SKILL.md` |
| Package/Lambda offline suites (idp_cli, idp_sdk, idp_feature_sdk, feature-platform, seller-entitlement-service) | `make coverage-all-cicd` for every suite a coverage tree measures; `make test-packages-cicd` for the rest | — *(runs per commit in the GitHub `developer-tests` workflow)* |
| Seller-service ownership preflight (read-only) | `make seller-entitlement-service-preflight PRODUCT_REGISTRY='{…}'` | `feature-platform/seller-entitlement-service/README.md` |
| Seller-service **e2e** (deploy → live probe → teardown) | `make stacktest-seller` | `.claude/skills/run-stack-tests/SKILL.md` |
| Seller-service live activation + payload probe | `python feature-platform/seller-entitlement-service/tests/dynamic_activation_test.py --endpoint … --product-id …` | `feature-platform/seller-entitlement-service/README.md` |
| Seller-service test-stack teardown (incl. retained KMS key + table) | `feature-platform/seller-entitlement-service/tests/teardown_test_stack.sh --stack-name …-citest` | `feature-platform/seller-entitlement-service/README.md` |
| Run security tests + curate a public-safe snapshot | `make security-results [STACK_NAME=… REGION=…]` (offline-only if no stack) | `.claude/skills/curate-security-results/SKILL.md` |
| Cross-feature edge sweep (advisory: one model review of each edge of `scripts/tests/feature_edges.yaml` the last day's commits touched; no stack) | `make ai-edge-sweep-plan` (selection only, no model) · `make ai-edge-sweep` (`SCOPE=all` for every edge) | `.claude/skills/edge-sweep/SKILL.md` |

The user-facing version of this map — every layer, including the ones that *do* run
in CI — is [`docs/testing.md`](../../../docs/testing.md). This file stays the
pipeline-internal reference: per-step detail, probe framework, cleanup.

Once a release has been validated with these tiers, the outcome is recorded — one
file per release, never overwritten — in
[`docs/release-validation/`](../../../docs/release-validation/README.md). That is
the answer to "what was actually run against a live stack for release X, and what
did it find?", since none of these tiers appear in a pipeline log.

VPC stack-tests auto-discover a suitable VPC via the `run-stack-tests` skill
(it lists candidates, confirms with you, then passes `VPC_ID`/`SUBNET_IDS`/
`LAMBDA_SG_ID`/`APIGW_VPCE_ID` as make params).

## Security tests: coverage & auditable results

When each security test runs — on every pull request, on a schedule, or at
release validation — is tabulated in
[`security/README.md` § When each security test runs](../../../security/README.md#when-each-security-test-runs).

The four security tests — **SRT** (SAST/deps), **ZAP DAST** (dynamic API scan),
and **RBAC static + dynamic** (authorization) — are documented as a set, with
their goals and threat-model cross-references, in
[`security/README.md`](../../../security/README.md). For a release, run them and
curate a **public-safe, redacted** snapshot into `security/test-results/<version>/`
(one file per test + a `MANIFEST.md` tying the results to a version, git SHA,
and date) with a single command:

```bash
make security-results STACK_NAME=<stack> REGION=<region>   # full (incl. live ZAP + RBAC)
make security-results                                      # offline-only (SRT + RBAC static)
```

(Or ask Claude Code: *"run security tests and update results"*. To curate from
already-run reports without re-running:
`python3 scripts/security/curate_results.py --date <YYYY-MM-DD> [--version <label>]`.)

Raw reports carry environment-specific identifiers (account IDs, Cognito pool
IDs, API hostnames) and stay in gitignored `scratch/`/`.srt/` — only the curated
summaries are committed. See
[`.claude/skills/curate-security-results/SKILL.md`](../../../.claude/skills/curate-security-results/SKILL.md)
for the runbook and [`security/test-results/README.md`](../../../security/test-results/README.md)
for the process.

### Additionally: Seller Entitlement Service tests

The **Seller Entitlement Service** carries a fifth, separate set — template-security
assertions, a payload-robustness fuzz corpus, and a live activation probe — because
it deploys into an AWS Marketplace *seller* account rather than a customer's, and its
protected assets belong to the seller. Threats `SELL.T01–T10`.

The first two run **offline per commit** via `make coverage-all-cicd`, as the
`seller_entitlement` coverage tree (called by the GitHub `developer-tests` workflow); the live probe is manual, because issuing a real
token needs product ownership *and* a subscribed buyer account, neither of which a
build account has. They are **not** in the curated `test-results/` snapshot.

**ZAP DAST deliberately does not apply to this service.** ZAP cannot SigV4-sign, so
the `AWS_IAM` authorizer refuses every request *before the Lambda is invoked* — an
active scan would report a clean 403 wall and prove nothing about the parser. The
payload-robustness corpus covers that goal directly. See
[`security/README.md`](../../../security/README.md) and
[the service README](../../../feature-platform/seller-entitlement-service/README.md).

## Web UI internationalization (i18n) and localization (L10N)

The web UI's text goes through react-intl, with the English catalog in
`src/ui/src/i18n/en.json` and one catalog per further locale beside it (`fr-CA.json` and
`ko.json` today); see [`src/ui/src/i18n/README.md`](../../../src/ui/src/i18n/README.md). What CI
checks about that is static and unit-level. Nothing that deploys a stack or drives a
browser runs in a language other than English.

| Check | What it fails on | Where it runs |
|-------|------------------|---------------|
| `make check-ui-i18n-catalog` | `en.json` differs from a fresh extraction of the messages declared in `src/ui/src`; a translation catalog the UI build would reject (an argument, plural, select or tag that does not match the English, a malformed entry, an id `en.json` no longer has) | `make lint-cicd`: `static_checks` on GitLab, "Static Checks (lint, types, scans)" on GitHub |
| `make check-ui-string-debt` | A UI file gains a user-facing string written straight into the code instead of a message, or a file not listed in `scripts/ui_string_debt.json` carries any | `make lint-cicd`, as above |
| UI unit tests (vitest) | Screen tests that render in `fr-CA`, `ko` or the pseudo-locale `en-XA`, including that a screen loads its data once and does not fetch again when the catalog arrives or the language changes | `ui_tests` on GitLab, "UI Unit Tests" on GitHub |
| Message-map parity tests in `scripts/tests/` (`test_*_ui_parity.py`) | A backend status, severity, issue code or similar value that the UI's message maps do not cover, in either direction | The `scripts` tree of `make coverage-all-cicd`: `coverage_trees` on GitLab, "Scripts Coverage (gate suites)" on GitHub |

Three things are deliberately **not** gated, and nothing else covers them:

- **Stale translations.** A translation whose English has changed since it was
  written still passes `check-ui-i18n-catalog`, so the old wording ships to that
  locale. `make ui-i18n-coverage` lists stale and missing entries; it is advisory and
  no CI job runs it. Gating stale entries is proposed in
  [#2080](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2080).
- **Missing translations.** An English message with no translation never fails a
  job: users of that locale see the English until it is translated.
- **The translated UI against a live stack.** `integration_tests` deploys and
  processes documents but never opens the web UI, and `ai_ux_test`, the
  first-time-user stories and `ux_nightly` all run in English; no flow in
  `scripts/ux_flows.yaml` and no story in `scripts/ux_stories.toml` sets a locale.

The translation tools are developer-only and run with the developer's own AWS
credentials; no CI job calls any of them. `make ui-i18n-translate` drafts missing and
stale entries with Amazon Translate, `make ui-i18n-review` and `make ui-i18n-revise`
review, correct and refresh a catalog with a Bedrock model, and `make ai-ux-translation-review`
looks at the signed-in UI in `fr-CA` and `en-XA`, and in `ko` when named, in the UX runner's
confined browser.
Run them before a release, or after a batch of English changes, rather than expecting
CI to report what they find.

## Pipeline stages & triggers

The GitLab pipeline's stages are below. Every gate a merge request runs is in the
first one; the two deploy stages are **scheduled plus a manual button** (the nightly runs
the primary suite, a second nightly schedule runs it against a Terraform deployment,
and separate weekly schedules run the probes and the other regions, and the load
probe against an existing stack), and the
advisory `ux_review` stage runs only on a merge request that changes `src/ui/` or
`CHANGELOG.md`. The advisory `ux_nightly` stage, which also holds the cross-feature
edge sweep⁵, comes last, after `notify`, on the
nightly schedule or on request.

| Stage | Jobs | AWS? | Cost |
|-------|------|------|------|
| **fast_checks** | **Parallel** jobs, each `needs: []`: `static_checks` (lint, typecheck, buildspec + CloudFormation template validation, static RBAC scan, service-role permission check, first-party dependency-confusion check), `unit_tests` (the `idp_common_pkg` suite and its coverage ratchet), `coverage_trees` (`coverage-all-cicd` for every other coverage tree, and the ratchet for those trees), `package_tests` (`test-packages-cicd`), `ui_tests` (vitest), `terraform_checks` (offline Terraform translation, then `init`/`validate` under each pinned Terraform and OpenTofu, then the tests that need a real Terraform binary, `make terraform-binary-tests`, which fail rather than skip when the cache lacks a pinned binary or provider, then the `checkov` scan diff against the CloudFormation templates, `make terraform-scan-diff`, then the offline replay of the translator over each listed release's templates, `make terraform-replay-releases`, which is why the job checks out full history), `dmn_engine_checks` (`make dmn-engine-test`: the workflows DMN engine's Maven build and JUnit suite, in a JDK 21 Maven image), `srt_security_review`, `dep_audit` (SCA vs OSV; only nightly and when a dependency file changes), `ai_mr_review` (advisory). On an MR to `develop`, also `ai_review_gate`, which waits for `ai_mr_review` and fails when the head commit has no review² | No | critical path ≈ the slowest job |
| **deployment_validation** | IAM service-role permission pre-check | Yes (read-only) | seconds |
| **integration_tests** | Full stack deploy + primary suite (the numbered steps) on the **primary shared stack**. The deployment-variant probes run here only on the **weekly variant-probe schedule** — see below. | Yes (deploys) | ~1 hour; longer with the probes |
| **integration_tests** (`integration_marked_tests`) | The pytest `integration` marker tier⁶, `make test-integration-all`, advisory: real Bedrock, Textract and bedrock-mantle calls, no stack deployed and no resource created; on the scheduled `develop` pipeline (not the weekly variant-probe, region, Terraform or load-probe schedules) and as a manual button on a push to `develop` | Yes (Bedrock, Textract, through the job's own role) | `needs: []`, so it waits for nothing; inside a 1-hour job |
| **ux_review** | `ux_test_build` (builds the MR's `src/ui`) and `ai_ux_test` (advisory UX test with video)³, only on non-Draft MRs to `develop` that change `src/ui/`; `ai_ux_test_stories` (advisory first-time-user stories)⁴, only on non-Draft MRs to `develop` that change `CHANGELOG.md` | Yes (Bedrock, Polly; reads the review stack) | ~20–30 min, UI MRs only; the stories job stops at its precheck in about a minute on most CHANGELOG MRs, and otherwise keeps to the catalogue's deadline inside a 60-minute job |
| **integration_tests** (`govcloud_prepare`) | Advisory: when a GovCloud test is requested (the release candidate, a `develop` push or MR to it that changes `VERSION` to a final version; the release, the `main` push `make release` makes; or on request), starts the GovCloud child pipeline by itself. It builds the images on the commercial runner, and only after the build has succeeded posts a "GovCloud test needed" request to Slack naming the manual `govcloud_validation` in that child pipeline, which a person on the GovCloud access list presses; automation never does - see "GovCloud test request" below | No (the GovCloud jobs it leads to do, once a person presses the button) | `needs: []`; the build takes up to 2 hours, and the request posts when it finishes |
| **integration_tests** (`load_probe`) | The load probe, only on the **weekly load-probe schedule** (`IDP_RUN_LOAD_PROBE=true`): through CodeBuild, it updates the long-lived `idp-loadprobe` stack to the run's template, then probes it; that schedule runs no primary suite — see "Weekly load probe" below | Yes (updates one long-lived stack, processes documents) | under an hour, capped by an estimated-cost limit |
| **notify** | `nightly_notification`: on a scheduled pipeline, posts the result to Slack when `integration_tests` did not | No | seconds |
| **ux_nightly** | `ai_ux_test_stories_nightly` (the nightly story set, tier `p0`, in parallel shards, and every tier on the weekly full-set night), then `ai_ux_test_stories_digest` (merges the shards into the night's digest and, on the schedule, compares it with earlier scheduled nights)⁴; on the scheduled `develop` pipeline (not the weekly variant-probe or region schedules, nor the nightly Terraform schedule), on a manual one with `UX_TEST_STORIES_RUN=all`, and as a manual button on a push to `develop` | Yes for the shards (Bedrock, Polly; they read the review stack); the digest needs none | after `notify`, so `nightly_notification` never waits for it; each shard keeps to a dollar cap derived from its flows and to the catalogue's deadline inside a 120-minute job |
| **ux_nightly** (`edge_sweep`) | The cross-feature edge sweep⁵: one advisory review of each edge of `scripts/tests/feature_edges.yaml` that the commits merged to `develop` since the last sweep touched, and of every edge on the weekly full sweep; on the scheduled `develop` pipeline (not the weekly variant-probe, region, Terraform or load-probe schedules) and on Run pipeline for `develop`, and only with `IDP_EDGE_SWEEP=true` | Yes (Bedrock, through the review role) | `needs: []`, so it waits for nothing; no model runs on a day that touches no edge, and its own edge cap, dollar cap and deadline fire inside a 4-hour job |

**The RBAC matrix makes its real `createUser` create on the nightly only.** The
`createUser[Admin]` cell in `scripts/test_api_rbac.py` (Step 12) can either create a
real user, which sends a Cognito invitation email, or send an address the resolver's
own format check rejects before any write, which still exercises the dispatcher's
authorization and reads 400 for the allowed role. The CI account's daily quota for
invitation emails is small (about a dozen, measured from CloudTrail), so the real
create runs once a day.

| Pipeline | `IDP_RBAC_REAL_CREATE` | createUser[Admin] |
|---|---|---|
| Nightly primary schedule | `true`, as a schedule variable | real create (200) |
| Any other schedule, the manual button, a merge request | not set | validation-only (400) |
| Any schedule, with `IDP_RBAC_REAL_CREATE=true` set as a **project or group** CI/CD variable | `true`, inherited | real create, on every schedule |
| `make api-test` by hand | unset | real create |

The rule is `rbac_real_create_requested` in `scripts/sdlc/integration_test_deployment.py`
(the variable **and** `CI_PIPELINE_SOURCE == "schedule"`), recorded as
`rbac_real_create` in `ci_run_options.json`; Step 12 passes `IDP_RBAC_REAL_CREATE=1` or
`0` to the harness, and a missing options file is `0`. The report's `meta.json` records
which ran, as `create_user_mode`. The variable is a setting on the nightly schedule
(**Build › Pipeline schedules**), not in this repository; while it is not set, no CI
run makes the real create. `scripts/tests/test_harness_user_invites.py` refuses a new
harness path that creates users with an emailed invitation unless it is listed.

**The deployment-variant probes (ZAP DAST, WAF, API Gateway GLOBAL and PRIVATE
hosting, Jobs API, tenant isolation) run on their own weekly scheduled pipeline**, not on the nightly,
not on a manually clicked deploy, and not on a merge request. The nightly runs the
primary suite only.

| Pipeline | `IDP_RUN_PROBES` | Runs |
|---|---|---|
| Nightly schedule | not set | primary suite; updates the UX review stack |
| Weekly variant-probe schedule | `true`, as a schedule variable | primary suite plus the probes; labelled `WEEKLY VARIANT-PROBE RUN` in the summary and the failure email and `WEEKLY VARIANT PROBES` in Slack; leaves the UX review stack alone |
| Manual button, `web` or any other source | ignored | primary suite |
| Any schedule, with `IDP_RUN_PROBES=true` set as a **project or group** CI/CD variable | `true`, inherited | the probes too — a nightly included, because GitLab gives every schedule the same source. Set the variable on the weekly schedule only |

**Why a separate schedule.** A probe failure fails the run it is in. On the nightly
it would be read as a product regression, and the nightly is the run somebody has to
triage. On its own schedule a red run is a probe result, labelled as one.
Every schedule runs the one `integration_tests` job, whose timeout is sized for the
probe run, and it holds the size-1 `integration_deploy` resource group, so schedules
that fire close together run one after another: a run queued behind the probe run
can start up to that timeout later, and its result arrives correspondingly late.
The schedule itself is a GitLab project setting (**Build › Pipeline schedules**,
carrying `IDP_RUN_PROBES=true`), not something in this repository; the probes run
only while it exists and is active.

**The probes are noisy in a way serialising deploys does not fix.** The primary and
probe stacks deploying **at once, inside one run**, burst account-wide control
planes (CloudWatch Logs log-group create consistency, CodeBuild role-trust
propagation, the IAM `CreatePolicy` rate limit) and produce failures unrelated to the
code under test. The shared `resource_group: integration_deploy` serialises the
weekly run against the nightly, which keeps two runs from overlapping, and does
nothing about the burst within one. What bounds that is in
`scripts/sdlc/codebuild_deployment.py`: the per-probe launch stagger
(`IDP_PROBE_LAUNCH_STAGGER_SECS`), the concurrency cap (`IDP_PROBE_MAX_CONCURRENCY`)
and the one-shot retry.

**The trigger rule** is `variant_probes_requested` in
`scripts/sdlc/integration_test_deployment.py`: the pipeline variable
`IDP_RUN_PROBES=true` **and** `CI_PIPELINE_SOURCE == "schedule"`. The variable alone
is not enough, so a project-level CI/CD variable or the "Run pipeline" form cannot
add the probe stacks to a deploy somebody clicked to check a merge request. To run
the probes on demand, use **Run** on the weekly schedule in **Build › Pipeline
schedules** (GitLab starts that as a scheduled pipeline), or `make stacktest-*` for
one probe at a time (see `.claude/skills/run-stack-tests/SKILL.md`).

⚠️ `IDP_TEST_ZAP` defaults to `true` but only filters *within* `run_variant_probes`,
which is never called unless the outer `IDP_RUN_PROBES` gate is on. Reading that
inner default as the answer is the easy mistake. The outer gate is the one to read.

**The flag reaches the build on S3 object metadata** (`idp-run-probes`), the same
channel the admin email uses: `integration_test_deployment.py` sets it on
`deploy/code.zip`, and the buildspec in `scripts/sdlc/cfn/codepipeline-s3.yml` reads
it back into `IDP_RUN_PROBES`. It is not set in the CodeBuild project's environment,
because that project serves the nightly and the manual button too.
`ci_run_options.json` also records it, as `variant_probes`, and that is what keeps
the weekly run from updating the UX review stack a second time that day.

⚠️ **Reading the metadata needs the `None` normalisation the buildspec does.**
`aws s3api head-object --query … --output text` prints the literal string `None`
for an absent key rather than an empty string, and `|| echo` cannot catch it
because the command *succeeded* — so a bare read hands the deploy script the string
`"None"`. The buildspec turns anything that is not exactly `true` into `false`.

⚠️ **Order: update the `genaiic-sdlc-codepipeline` stack, then turn the weekly
schedule on.** This is a step for whoever operates the CI account, not for users of
the accelerator.

⚠️ **The buildspec lives in a CloudFormation template**, so the
`genaiic-sdlc-codepipeline` stack in the CI account has to be updated to the
template on `develop` before the weekly schedule runs any probes. The same update
raises the `app-sdlc` project's timeout from 120 to 180 minutes, which the probe
join needs. Until it is, a weekly run carries the variable and deploys the primary
suite only, and its summary's probe section reads "None run". Its Slack post is
labelled, because the label is read in GitLab, but its summary and failure email
are not, because they read the flag inside CodeBuild. It still leaves the UX review
stack alone, because that decision is recorded in `ci_run_options.json`. A run
enabled by the legacy `IDP_TEST_APIGW_HOSTING` alias against such a project is
refused by the timeout check and goes red, where it used to run the probes.

**How long the weekly run is watched.** The probes are joined after the primary
suite, so the weekly run's final summary lands later than the nightly's. CodeBuild
stops waiting for them `PROBE_JOIN_DEADLINE_SECONDS` after its `main()` starts and
reports any still running as a failed `probe supervisor` row, so the final summary
and failure email are always written before the project timeout. The GitLab
monitor watches a probe run for longer than a nightly
(`PROBE_RUN_MONITOR_HANDOFF_SECONDS` in `integration_test_deployment.py`), so the
job's verdict and Slack post come from that final summary rather than from the
interim one.

### Weekly region runs: the primary suite outside us-east-1

The nightly, the probe run and every button press deploy in `us-east-1`. Two more
weekly schedules run the **primary suite** in `eu-central-1` and `ca-central-1`, so
the regions the release publishes to are deployed and tested too. A schedule
carries `IDP_TEST_REGION=<region>`, and
`region_run_requested` in `scripts/sdlc/integration_test_deployment.py` honours it
only on a scheduled pipeline and only for a region in `REGION_RUN_REGIONS`, the
regions with CI infrastructure. Any other value on a schedule **fails the job**
rather than testing `us-east-1` under another region's name.

| Pipeline | `IDP_TEST_REGION` | Runs |
|---|---|---|
| Nightly, probe run, buttons | not set (ignored off a schedule) | `us-east-1` |
| Weekly region schedule | `eu-central-1` or `ca-central-1` | primary suite in that region; labelled `WEEKLY REGION RUN · <region>` in the summary, the failure email and Slack; leaves the UX review stack and the nightly story jobs alone |

How the region reaches each part of the run:

- **The GitLab job.** Its `script` and `after_script` are separate shells, so both
  evaluate `integration_test_deployment.py --region-env`. That command exports
  `AWS_DEFAULT_REGION` and `AWS_REGION` (the CLI and boto3 prefer the latter). Both
  Slack posts label the run from the schedule's own `IDP_TEST_REGION`, so a run
  refused for a bad value still says which it was. The source bucket
  `genaiic-sdlc-sourcecode-<account>-<region>` and the pipeline follow from the
  region.
- **The build.** CodeBuild runs in its pipeline's region, and only a region
  schedule uploads to a pipeline outside `us-east-1`, so `region_run` in
  `codebuild_deployment.py` reads the build's own region and needs no flag in the
  zip.
- **Models.** A stack deployed in the EU or Canada swaps its shipped defaults to
  models the region can call, but a configuration uploaded afterwards is stored as
  written. Every `idp-cli config-upload` in the harness therefore goes through
  `regional_config_file`, which applies the product's own `swap_model_ids` from
  `src/lambda/update_configuration/index.py`. The failure analysis and the failure
  agent call the model the product's own region mapping gives their `us.` Claude
  profile in the EU (`regional_model_id`, through `get_model_mapping`), which is
  sometimes a different model rather than the same one re-prefixed. Canada calls
  the `us.` Claude profiles directly.
- **The startup sweeps.** They reap **global** IAM roles and policies whose run
  has no stack left, so `_live_idp_run_prefixes` lists stacks in every region in
  `CI_INFRA_REGIONS`. Listing only the build's own region would read every
  `us-east-1` run, a retained failed stack included, as over and reap its IAM.

All runs share `resource_group: integration_deploy`. IAM is global: the
`CreatePolicy` rate limit is one of the bursts that made concurrent deploys flaky,
and each run's sweep touches account-wide IAM, so a region run must not overlap
another run. A queued run waits for the group without its job timeout running.

⚠️ **BDA as an OCR backend is unavailable in `ca-central-1`**
([Canada region model support](../../../docs/canada-region-model-support.md#bedrock-data-automation)).
No suite step selects `ocr.backend: bda`, so the suite runs unchanged there. The
stack logs one expected ERROR line when BDA refuses its OCR project. Blueprint mode
(`use_bda`, Step 4) works in both regions.

**Standing up a region.** See [`scripts/sdlc/cfn/README.md`](../cfn/README.md#a-second-ci-region).
For whoever operates the CI account, in this order: grant the GitLab role
`s3:PutObject` on the region's source bucket, confirm that region's failure-email
subscription, then create the region's schedule carrying `IDP_TEST_REGION`.
Add the region to both `REGION_RUN_REGIONS` and `CI_INFRA_REGIONS`;
`test_weekly_region_runs.py` fails if the two disagree.

### Nightly Terraform run: the primary suite against a Terraform deployment

Every other run deploys the accelerator as a CloudFormation stack. A second nightly
schedule, while it is active, deploys it with Terraform instead, from the module the
same build publishes (`idp-cli publish --terraform`), and runs the **primary suite**
against that deployment unchanged. The schedule carries `IDP_IAC=terraform`, and
`iac_requested` in `scripts/sdlc/integration_test_deployment.py` honours it only on a
scheduled pipeline. Any other value on a schedule **fails the job**, and so does
`IDP_IAC=terraform` combined with `IDP_RUN_PROBES=true` or `IDP_TEST_REGION`, because
the probes and the region runs deploy through CloudFormation only. The schedule is a
GitLab project setting like the others, so until somebody creates it with that
variable, no Terraform run happens.

| Pipeline | `IDP_IAC` | Runs |
|---|---|---|
| Nightly, probe run, region runs, buttons | not set (ignored off a schedule) | CloudFormation |
| Nightly Terraform schedule | `terraform` | primary suite against a Terraform deployment in `us-east-1`; labelled `NIGHTLY TERRAFORM RUN` in the summary, the failure email and both Slack posts; leaves the UX review stack and the nightly story jobs alone |
| A Terraform schedule that also carries `IDP_TERRAFORM_PARITY=true` | `terraform` | the same, plus a CloudFormation twin of the same commit compared with the Terraform deployment (see "Resource parity with a CloudFormation twin" below). Meant for a **weekly** schedule |
| Weekly Terraform VPC schedule (`IDP_TERRAFORM_VPC=true` as well) | `terraform` | the same Terraform run, with the primary stack deployed into the persistent test VPC: `DeployInVPC=true` plus the `IDP_TEST_*` ids the VPC-requiring probes use (see below); labelled `WEEKLY TERRAFORM VPC RUN` in place of `NIGHTLY TERRAFORM RUN` |
| Any schedule, with `IDP_IAC=terraform` set as a **project or group** CI/CD variable | `terraform`, inherited | every schedule becomes a Terraform run, the nightly included. Set the variable on the Terraform schedule only |

**The weekly Terraform VPC variant.** A schedule carrying `IDP_TERRAFORM_VPC=true`
beside `IDP_IAC=terraform` runs the same Terraform run with the primary stack in the
pipeline's persistent test VPC, so the module's VPC configuration (Lambda functions
in private subnets, the VPC-only resources of the pattern stack) is applied, re-planned
and destroyed once a week. `terraform_vpc_requested` honours the variable on a
schedule only and fails the job when the schedule does not also carry
`IDP_IAC=terraform`; the build (`terraform_vpc_param_pairs` in
`codebuild_deployment.py`) refuses the run before any sweep or deploy when the
`IDP_TEST_*` ids are absent, rather than skipping as a VPC-requiring probe does,
because the run exists only to deploy into a VPC. Both sides also refuse it beside
`IDP_TERRAFORM_PARITY=true`, because the parity check's CloudFormation twin is
deployed outside the VPC and every VPC setting would read as a difference. The API keeps its default
visibility, so the primary suite reaches it unchanged. Like the other schedules it
is a GitLab project setting, "Weekly Terraform VPC run (develop)", carrying both
variables, and it runs weekly while that schedule is active. The live apply
this variant was added after is recorded under the limitations in
[`docs/terraform.md`](../../../docs/terraform.md).

**Lambda network interfaces at teardown.** After the Terraform destroy, the teardown
waits for Lambda to release each VPC network interface named for one of the run's
functions and deletes it once it is `available` (`teardown_sweeps.sweep_lambda_enis`).
The wait is `DEFAULT_ENI_WAIT_SECONDS`: the twenty minutes the Lambda Developer
Guide gives for deleting a Hyperplane ENI, plus a polling margin. An interface still
attached at the end that Lambda holds (interface type `lambda`, or an orphaned
`interface` ENI that no instance holds, which is what Lambda leaves when the
role of the function that created the interface is deleted before Lambda deletes it;
a Terraform destroy waits `ENI_RELEASE_DURATION` before deleting the root functions'
roles, but an interface a nested module's function created can still be orphaned,
issue 3044) is not a teardown failure: the run records it under
`ci-lambda-enis/` in the source bucket (`record_lambda_enis_for_later`), and the next
run's startup sweep `cleanup_stale_lambda_enis` deletes it by its recorded id once it
is detached, and then the record. An attached interface Lambda does not hold, or one
the run cannot record, still fails the teardown. The CloudFormation teardowns
(`cleanup_stack`) hand over the same way.

It is the same `integration_tests` job, distinguished by the variable, as the probe
and region runs are, so it holds the same `integration_deploy` resource group.
`nightly_notification` covers it as it covers every schedule, with one change: its
fallback post carries the same `NIGHTLY TERRAFORM RUN` label as the job's own post. It
is not a merge gate and is in neither CI's gate set; there is no GitHub equivalent,
because integration runs are GitLab-only.

**How it is kept apart from the CloudFormation nightly.** Both are scheduled
pipelines of `develop` that fire every night, so nothing about cadence, source or
ref tells them apart, and a schedule's description is not read anywhere. Every rule
that means "the CloudFormation nightly" therefore excludes `IDP_IAC=terraform`
explicitly, spelled as `iac_requested` accepts it (any case, surrounding space
ignored):

- **The nightly story jobs.** `ai_ux_test_stories_nightly` and
  `ai_ux_test_stories_digest` share one rule list in `.gitlab-ci.yml`, which admits
  a scheduled `develop` pipeline only after refusing one carrying `IDP_RUN_PROBES`,
  `IDP_TEST_REGION` or `IDP_IAC=terraform`. Without the last of those the story set
  would run twice a night against the same review stack, and the digest would
  compare a night with itself. `scripts/tests/test_ux_test_stories_ci_jobs.py`
  evaluates those rules for a Terraform schedule, and for one naming
  CloudFormation explicitly, which still runs them.
- **The UX review stack.** `ux_nightly_update_requested` in
  `codebuild_deployment.py` moves `idp-ux-nightly` only on a scheduled `develop` run
  whose `ci_run_options.json` names neither the probes, a region nor Terraform, so
  the review stack still moves once a night, on the CloudFormation nightly.
- **Notifications.** Both Slack posts, the consolidated summary and the failure
  email's subject carry the `NIGHTLY TERRAFORM RUN` label, and the summary says it
  is not the CloudFormation nightly result, so a red Terraform night in the shared
  channel is not read as a product regression of the CloudFormation deploy.
- **The digest's history.** It lists `develop`'s newest scheduled pipelines
  (`SCHEDULED_PIPELINES` in `scripts/ux_runner/gitlab_api.py`) and skips any without
  a digest job, so a Terraform pipeline is never read as a night. ⚠️ It is still
  counted against that listing's length, though, and with one every night the
  listing reaches back over fewer CloudFormation nights than before — fewer than
  the `HISTORY_NIGHTS` the digest is written to compare with. The comparison still
  works while at least `BASELINE_NIGHTS` are reached; widening the listing is a
  separate change.
- **Cleanup.** The startup sweeps reap a run's leftovers once its run prefix has no
  CloudFormation stack left (`_live_idp_run_prefixes`) and spare `idp-ux-nightly`
  by name. A Terraform run has CloudFormation stacks of its own — its `-iam`
  pre-stack and the deployment's label stack — so the same rule covers both kinds
  of run, and nothing in it depends on which schedule started the sweep. The
  resource group keeps the two runs from overlapping in any case.

**The re-plan after apply.** Straight after the apply and the health check, the run
plans the deployment again with `terraform plan -detailed-exitcode`
(`check_terraform_convergence` in `codebuild_deployment.py`), and the plan must be
empty: a module whose plan never empties would otherwise pass every gate. The result
is the first row of the primary suite's table, `Step 2b: Terraform re-plan after
apply is empty`, and the suite still runs after it, so a night that does not
converge also reports what the steps found. The row is kept when the run is refused
before the steps for lack of time, beside a failed row for the refusal, and a failure names the re-plan to the failure
analysis, so it is not read as a failed apply. The plan runs with `-lock=false`: it
writes no state and its saved plan is never applied, and a plan killed by the
timeout would otherwise leave the S3 lock file behind and block the run's destroy.

| `plan` exit | Meaning | Run |
|---|---|---|
| 0 | the plan is empty | passes the row |
| 2 | the plan has changes | fails, naming each changed address with its actions and the attribute paths an update touches (at most `TERRAFORM_REPLAN_LISTED_CHANGES`, then a count). The build log never shows a planned value: the saved plan holds every value in clear, so its JSON is read without being echoed and the file is then deleted |
| 1, or a timeout | the plan did not run | fails as an error, saying that whether the module converges is unknown, with the end of the plan's output |

The plan's own text is kept in `terraform-replan.log` beside the deploy log. It shows
non-sensitive values as Terraform prints them, and on a failed run it reaches the
failure analysis and the evidence bundle in the Terraform log tail, the same route
the apply's output takes.
No re-plan change is accepted as a known defect: every change fails the run. The
API Gateway stage's access-log destination used to re-plan after every apply, because
the translator wrote the log group's ARN in CloudFormation's `:*` form and the stage
stores it without the suffix (#2006); the translator now writes the bare ARN there. The scheduled run deploys at the default
`LogLevel` of `WARN`, which leaves the stage's access logs off, so its re-plan does not
exercise that attribute; the translator's offline tests are what cover it.

**Resource parity with a CloudFormation twin.** A Terraform schedule that also
carries `IDP_TERRAFORM_PARITY=true` deploys the template the same build published as
a second, CloudFormation stack, `<stack>-cfn`, with the parameters the Terraform
deploy passes (`_primary_param_pairs`) and through the same CloudFormation deploy
attempt the CloudFormation nightly uses. It starts at the same time as the Terraform
deploy, on a thread of its own. After the Terraform deployment is healthy and its
re-plan has run, `check_terraform_parity` in `codebuild_deployment.py` compares the
two with `terraform/tools/parity.py` (`make terraform-parity`) as the run's Terraform
deploy role, because the build role holds no Cloud Control grant. The verdict is the
second row of the table, `Step 2c: Terraform deployment matches its CloudFormation
twin (terraform/tools/parity.py)`, and the suite still runs after it. The twin is
released for teardown straight after the comparison, so it is deleted while the
suite runs.

`integration_test_deployment.py` (`terraform_parity_requested`) honours the variable
on a scheduled pipeline only and **fails the job** when the same schedule is not a
Terraform run; the build refuses it the same way (`terraform_parity_unsupported_reason`)
when it is set by hand without `IDP_IAC=terraform`. It reaches the build in
`ci_run_options.json` as `terraform_parity`. Nothing in the repository turns it on.

What fails the row is the tool's own verdict against
`terraform/tools/parity_baseline.json`, unchanged:

| Outcome | Row |
|---|---|
| no difference beyond what the baseline explains, and every baseline entry explained something | passes; the build log gives the counts, including how many differences the baseline explained, how many resources Cloud Control cannot read (listed by the tool, not compared), how many queues were compared without their policy because the SQS read of it failed, and how many per-target policies (`AWS::SQS::QueuePolicy`, `AWS::IAM::Policy`, which Terraform writes once per target and lists nowhere) were compared through their queues' and roles' policies instead |
| a property difference the baseline does not explain, a resource on one side only (other than a per-target policy compared through its targets), a resource whose Cloud Control identifier Cloud Control refused (one the tool cannot build from the template is listed with the unreadable types instead), or a baseline entry that explained nothing (stale) | fails, beginning `differs:` with the five counts, then each finding by resource and property path (at most `TERRAFORM_PARITY_LISTED_DIFFERENCES`, then a count) |
| the twin did not deploy, had not finished `TERRAFORM_PARITY_TWIN_WAIT_SECONDS` after the Terraform deployment, or the comparison raised | fails, beginning `not compared:` with the reason, so it is not read as a difference |

A difference the baseline should explain is fixed by adding one entry to the
baseline, with its reason, which `scripts/tests/gate_exemptions.json` already
registers; a real difference is fixed in the translator, or in the template when the
provider cannot write CloudFormation's value. A full-stack comparison of a fresh
deployment pair (December 2026) measured every remaining difference, each decided on
its own: queue size, group precedence and the
XSS header's `ModeBlock` now match; a Cognito client is compared by its token
lifetimes (`token_lifetimes`); a gateway response is read by `<api>:<type>` on both
sides; and the resources the translation drops or adds by design (the upgrade
neutraliser, the OAuth URL writer) are listed as one-sided by translation without
failing the row. The next comparison after those fixes found no unexplained
difference. A later template change can add one, which the row then reports.

The findings name a resource and a property path, never a value. The tool's
per-property text carries both sides' values, and some resources return a secret
among the properties Cloud Control reads (a Cognito app client's secret), so the
build log gets the same treatment as the re-plan's planned values.

The twin is torn down on every path: its thread deletes it in a `finally` (straight
away when its deploy failed), and `main()` joins that thread before the Terraform
teardown. That order is also needed for correctness: the Terraform teardown switches
boto3's default session to the deploy role, which the twin's teardown must not run
under. A twin teardown finding is a teardown finding of the run, prefixed `parity
twin:`. The join is bounded so it cannot spend the Terraform destroy's time: it waits
at most what is left of the build's timeout less `TERRAFORM_TEARDOWN_RESERVE_SECONDS`
(`terraform_parity_join_seconds`; without a readable timeout it waits). Past that, a
teardown finding says so and the run goes on to the Terraform teardown with the twin's
thread still deleting it. ⚠️ That one case gives up the ordering above: the twin's
remaining calls can then run under the deploy role's default session, which holds
broad grants, so they may succeed as the wrong principal or fail; which has not been
verified. A failure leaves the twin to the startup stack sweep. So does a build killed outright: the sweep
groups the twin with the run by its `idp-MMDD-HHMMSS` prefix.

A twin that did not deploy is deleted at once, without the retention a failed
primary stack gets, so the row names the first concrete failure from its captured
CloudFormation events (resource, type, status and reason). The comparison's Cloud
Control and Lambda clients use adaptive retries, so one throttled read does not cost
the whole comparison.

What it costs, as far as it is known. One more full CloudFormation deployment and
deletion of the accelerator per parity run, standing from the start of the deploy to
the end of the comparison plus its deletion, including one more of the account's 25
GuardDuty Malware Protection plans for that time under the default
`IDP_INTEGRATION_MALWARE_MODE`. The twin runs no steps, so it makes no suite calls to
Bedrock, Textract or BDA. On wall clock, the two deploys overlap, so the run waits
only for whatever the CloudFormation deploy takes beyond the Terraform deploy and its
re-plan (at most `TERRAFORM_PARITY_TWIN_WAIT_SECONDS`), plus the comparison itself,
one Cloud Control read per paired resource on each side. The comparison runs before
the time check that guards the steps, so it is counted against what the steps have
left. None of those times has been measured on the full stack, so no figure is
given; the weekly run is the measurement. On a run that fails before the comparison,
the join can also wait for the twin's deploy to finish before deleting it, up to the
bound above.

Put the variable on a **weekly** schedule, not on the nightly Terraform schedule, to
keep the extra deployment off six nights in seven: either a separate weekly
Terraform schedule carrying `IDP_IAC=terraform` and `IDP_TERRAFORM_PARITY=true`, with
the nightly Terraform schedule's cron skipping that day, or the variable on the
nightly schedule if a nightly cost is acceptable.

**Scheduling it after the CloudFormation nightly.** Both runs hold
`resource_group: integration_deploy`, so whichever reaches `integration_tests`
second waits for the first to release it. Waiting is safe — a queued job's timeout
does not run — but the order matters: if the Terraform run takes the group first,
the CloudFormation nightly's deploy, its review-stack update and the story jobs
that read that stack all start a full Terraform run later. Give the Terraform
schedule a cron that fires after the CloudFormation nightly is normally done. The
nightly's own cron is a GitLab project setting and is not recorded in this
repository; the one recorded start is the 20:03 nightly of 2026-10-14 mentioned in
`.gitlab-ci.yml`, without a time zone. What is recorded is its shape: the
`fast_checks` stage costs its slowest job, measured at about a quarter of an hour,
and the deploy plus primary suite took 62–113 minutes when it ran on every
pipeline. So the CloudFormation nightly normally releases the group a little over
two hours after it fires. **Start the Terraform schedule three hours after the
CloudFormation nightly's cron** — `0 23 * * *` for a nightly at `0 20 * * *`, in the
same schedule time zone — which covers the slowest recorded deploy with margin and
still leaves the Terraform run inside the same night. On the nights a weekly
probe or region schedule also fires, check that its cron does not sit between the
two, or one of the three queues behind the others. If the nightly's timing has
drifted from those figures, re-measure from its pipeline history rather than
trusting this offset.

**What it costs.** Running nightly instead of weekly adds one more full deployment,
primary-suite run and teardown of the accelerator every night, on top of the
CloudFormation nightly: the AWS resources of a complete stack for the length of the
run, the primary suite's Bedrock, Textract and BDA calls, the CodeBuild minutes of
the build, and the GitLab runner minutes of a second scheduled pipeline, its
`fast_checks` stage included. The Terraform prototype measured a first `apply` of
the full stack at about 28 minutes and a `destroy` at about 21
(`terraform/README.md`); the run's own wall clock and its dollar cost in CI have
not been measured, so no figure is given here. It also lengthens the night: with
the two runs serialised on the deploy lock, the account's deploy window is roughly
twice as long, and a manual button pressed during it queues behind both.

⚠️ **Order: update the `genaiic-sdlc-codepipeline` stack, then turn the Terraform
schedule on.** The CodeBuild role needs the `AssumePerRunTerraformDeployRole`
statement in `scripts/sdlc/cfn/codepipeline-s3.yml` to assume the per-run deploy role
described below. Until the stack is updated to that template, the assume rests on
the deploy role's trust policy alone, which names the CodeBuild role; whether that is
enough without the identity-side grant has not been verified against the CI account.
If it is not, the run stops before `init` (`_wait_until_assumable` gives up) and
tears down.

What the build (`scripts/sdlc/codebuild_deployment.py`) does differently:

- **The mode reaches the build in `ci_run_options.json`** as `iac`, because CodeBuild
  sees the zip and not the GitLab job's environment. `IDP_IAC` set in the build's own
  environment wins over the file, which is how a run started by hand selects it. On a
  Terraform schedule a failed write of that file fails the GitLab job, because the
  build reads a missing file as CloudFormation.
- **Credentials.** The CloudFormation path creates the stack's resources as the
  per-run CloudFormation service role, which only CloudFormation can assume. The
  CodeBuild role itself lacks most of what the deployment creates (Cloud Control
  among it), and those service grants are not added to it, because a merge-request
  button runs the MR's own code under it. So the run's `-iam` pre-stack gains a
  sibling role,
  `<stack>-iam-TFDeployRole`, built by `terraform_deploy_role_template` from the
  customer service-role template at run time: the service role's own inline policies
  by value, `cloudcontrol:*`, a Deny on changing itself, and a trust policy admitting
  only the principal the build runs as. The customer template, and the service role's
  trust, are unchanged. Both providers assume that role through
  `idp-cli deploy --terraform --terraform-assume-role-arn`. The CodeBuild role's new
  `sts:AssumeRole` grant names only `idp-*-TFDeployRole`, but that bounds nothing:
  the same role already holds `iam:*` on `role/idp-*`, so it could already rewrite
  such a role's trust and assume it. The grant shortens that existing path to one
  call; it does not contain it, and removing that `iam:*` grant is outside this
  change.
- **What the deploy role can create.** It carries the service role's IAM scoping,
  so every role the module creates must be named with the managed prefix (`idp`,
  which the CI stack names begin with) and carry the run's permissions boundary.
  `scripts/tests/test_terraform_role_names_match_deploy_role.py` translates
  `template.yaml` offline and holds every generated `aws_iam_role` to those patterns,
  read off the derived role. That holds for a new deployment, which every CI run is;
  the module keeps a role's generated name for the role's lifetime, so a deployment
  first applied with an earlier module keeps the names it was created with.
- **Terraform and its providers are pinned** by the offline Terraform gate's own
  installer and lock file (`scripts/terraform_check.py`,
  `scripts/terraform_binaries.lock.json`): the build installs
  `TERRAFORM_BINARY_SPEC` when `IDP_TERRAFORM_BIN` (default `terraform`) is not on
  `PATH`, refuses an archive whose checksum is not the locked one, and writes the
  gate's provider-override file before `init`. The GitLab job installs nothing,
  because CodeBuild is where Terraform runs.
- **Publish** adds `--terraform` and takes the module URL from the output. A
  Terraform run with no module URL fails at publish rather than deploying the latest
  *published* module, which is not the code under test.
- **State is durable.** Before `init`, the build writes the root configuration, an
  S3 backend (`backend.tf`, encrypted, with S3-native locking (`use_lockfile`), keyed
  `terraform-runs/<stack>/terraform.tfstate`
  in the CI source bucket) and the provider pins, and copies them, with a
  `run.json` naming the module and the role, to that prefix. The teardown removes
  the prefix once the deployment is destroyed.
- **Deploy** is `idp-cli deploy --terraform` with the CloudFormation deploy's
  `--parameters` (the same `PermissionsBoundaryArn` and `MalwareScanning` pairs).
  There is no transient-race retry: that classifier reads CloudFormation events.
- **Healthy** means the CloudFormation label stack exists in a `COMPLETE` state with
  `(Terraform)` in its description, and `terraform output` succeeds.
- **A time reserve.** Before the steps, the build reads its own CodeBuild timeout and
  refuses to start them, and tears down, unless what publish and deploy left still
  holds `TERRAFORM_SUITE_ALLOWANCE_SECONDS` for the suite plus
  `TERRAFORM_TEARDOWN_RESERVE_SECONDS` for the destroy, plus
  `TERRAFORM_ENI_RELEASE_SECONDS` on the weekly Terraform VPC run, whose destroy
  waits for Lambda to release the functions' network interfaces. Both are
  estimates, not measurements of a Terraform run.
- **The steps** run unchanged. They address the deployment by its name, and the SDK's
  hook answers their CloudFormation resource lookups from the label stack's resource
  directory; the build installs the same hook in its own process before its first
  CloudFormation client.
- **Teardown** is `idp-cli delete --terraform` as the deploy role, then the sweep of
  what it retains (the resources whose `DeletionPolicy` keeps them, listed from the
  state *before* the delete, plus the log groups Lambda created under the stack's
  prefix), run as the deploy role too, then the IAM pre-stack and boundary as usual.
  The CloudFormation stack-status read and stack events are skipped with a printed
  note. A failed destroy, an unswept retained resource, and a retained resource of a
  kind the sweep does not delete are **teardown findings** and fail the run.
- **A failed deployment is never retained.** `IDP_KEEP_FAILED_STACK` does not apply:
  the retention markers and their reaper delete CloudFormation stacks, which for a
  Terraform deployment is only the label.
- **Failure evidence** is the tail of the Terraform log (`idp-cli-deploy.log` and
  `idp-cli-delete.log` in the work directory) instead of stack events, and the
  failure analysis uses a Terraform prompt built from it. The advisory failure agent
  (`scripts/sdlc/failure_agent.py`) is not Terraform-aware: its CloudFormation reads
  see only the label stack.

**Dead runs.** `cleanup_stale_terraform_deployments`, a fatal Step 0 sweep run before
the stack sweep in every build (whatever its mode), destroys a deployment whose state
prefix is older than the stack sweep's age gate: it downloads the saved root
configuration and runs the same teardown as the run's deploy role. Every stack of a
run whose state is still in the bucket afterwards, its label and `-iam` pre-stack
included, is kept by `cleanup_stale_idp_stacks`, so a failed attempt can be retried
by the next build; if the state listing itself fails, every Terraform-labelled run is
kept. A dead run's destroy is bounded by `TERRAFORM_REAP_TIMEOUT_SECONDS`, plus
`TERRAFORM_REAP_VPC_EXTRA_SECONDS` for a run whose functions are in a VPC (its destroy
waits `TERRAFORM_ENI_RELEASE_SECONDS` for Lambda to release their network interfaces
before deleting their roles), and each
failed reap is counted beside its state (`reap-attempts.json`). A failure is fatal
only while the run is still worth retrying: from the `TERRAFORM_REAP_MAX_ATTEMPTS`-th
failure on, or on a destroy that times out again after a first attempt, the build
stops retrying it and reports it, non-fatally, in the summary under "Terraform
deployments needing a manual destroy", with the prefix and the commands to run. Its
stacks stay kept. Without that bound, one deployment that cannot be destroyed would
fail every later build, the CloudFormation nightlies included. A stale label stack with **no** state behind it (a run from before the state
backend, or a prefix removed by hand) has its resource directory swept before the
label is deleted: buckets, tables, Lambda functions and state machines are deleted,
and every other resource it names is reported as a finding.

⚠️ **What is still unprotected.** A run killed after the role exists but before the
configuration is staged leaves no state and, if `apply` had not yet created the
label, no resource directory either; the resources `apply` created in that window are
found only by the name-and-age sweeps (stacks, buckets, IAM roles and policies), and
the rest stay. A stale label swept from its directory leaves standing every type the
directory sweep does not delete (queues, log groups, Cognito pools, KMS keys and so
on), named in the finding but not removed. A dead run's destroy needs its `-iam`
pre-stack's role, which the stack sweep keeps only while the state prefix exists.

### Weekly Terraform-migration run: genai-idp-terraform onto the built-in module

A weekly schedule carrying `IDP_RUN_TERRAFORM_MIGRATION=true` runs
`scripts/sdlc/terraform_migration_test.py` (`make stacktest-terraform-migration`)
**instead of** the primary suite. The driver deploys the separate
[`awslabs/genai-idp-terraform`](https://github.com/awslabs/genai-idp-terraform)
implementation at one of the releases it pins, seeds it, migrates it in place onto the
Terraform module the build just published with every phase of `idp-cli terraform
migrate-from-genai-idp-terraform`, verifies, and destroys both deployments. What it
proves is in [docs/testing.md](../../../docs/testing.md) (the live-stack tiers) and in
tier J of `.claude/skills/release-validation/SKILL.md`.

The release rotates. The build passes `--upstream-tag rotate`
(`TERRAFORM_MIGRATION_UPSTREAM_TAG` in `codebuild_deployment.py`), and the driver takes
one release of `UPSTREAM_RELEASES` per Monday-to-Sunday week, in list order
(`rotated_upstream_tag`), so consecutive weekly runs cover every pinned release in turn
at the cost of one run each. The summary's first lines name the release a run took;
`make stacktest-terraform-migration UPSTREAM_TAG=<that tag>` reproduces it on any day.
A release is pinned to the commit and the `sources/` object it resolves to, and belongs
in the list only if the driver can run it unchanged: the comment above
`UPSTREAM_RELEASES` says what that requires, and why the releases before the oldest
entry do not qualify. A resumed or reaped run keeps the release its context recorded
(`resolve_upstream_tag`) and refuses an explicit tag that differs.

After the old deployment's destroy, `verify-after-old-destroy` also fails if the
Region's API Gateway CloudWatch role setting was cleared or changed by the destroy, or
names a role that no longer exists. The setting is one per account and Region, so a
destroy that resets it stops API Gateway logging for every API there. Upstream's
deploy points the setting at a role carrying the run's old name, and the migration
keeps both, so before the sweep deletes that role the driver sets the setting back to
its value when the run started (`hand_back_api_gateway_role`), unless that role was
known not to exist, in which case it clears it. If the restore is refused (the run's
role may pass only roles named `idp*`), the driver clears the setting instead and
records a finding, failing the run, that names the value to restore. Keeping the
run's role would not help: the build's IAM clean-up deletes every role under the
run's permissions boundary after the driver exits. `leftover-check` records a finding, failing the run, when the run
still leaves the setting naming a role that no longer exists and the Region was not
already in that state when it started.

`rotated_upstream_tag` reads the UTC date when the driver starts, so a schedule that
fires just before Monday 00:00 UTC can land either side of the week boundary and repeat
a release. Keep the schedule clear of that hour.

| Pipeline | `IDP_RUN_TERRAFORM_MIGRATION` | Runs |
|---|---|---|
| Every other pipeline, buttons included | not set, or ignored off a schedule | as before |
| Weekly Terraform-migration schedule | `true` | the migration driver only: no primary suite, no headless check, no probes; labelled `WEEKLY TERRAFORM MIGRATION RUN` in the summary, the failure email and both Slack posts; leaves the UX review stack and the nightly story jobs alone |

How it is kept apart, the same way as the other schedules:

- **Inactive until created.** Nothing in `.gitlab-ci.yml` turns it on. It runs only
  once a pipeline schedule on `develop` carrying the variable exists and is active in
  the GitLab project.
- **Schedule-only.** `terraform_migration_requested` in
  `scripts/sdlc/integration_test_deployment.py` honours the variable on a scheduled
  pipeline only, and refuses it beside `IDP_RUN_PROBES`, `IDP_TEST_REGION` or
  `IDP_IAC=terraform`, because the run replaces the primary suite. The choice reaches
  the build as `terraform_migration` in `ci_run_options.json`, and
  `terraform_migration_mode` in `codebuild_deployment.py` reads it.
- **Not a merge gate.** It is a scheduled run of `integration_tests`, which is a gate
  on nothing (footnote ¹ below), and no shared gate names it
  (`scripts/tests/test_ci_gate_parity.py`'s `SHARED_GATES`). Its job is
  `integration_tests` itself, so it holds the `integration_deploy` resource group and
  serialises with the nightly runs.
- **Labelled.** `label_terraform_migration_run` heads the summary, `failure_subject`
  names it, and both Slack posts prefix `🔀 WEEKLY TERRAFORM MIGRATION RUN`.

**Credentials.** The run uses the per-run model of a Terraform nightly: the build
creates the run's `-iam` pre-stack with `create_iam_resources(...,
terraform_deployer_arn=<the build's role>)`, whose `TFDeployRole` trusts only this
build, and deletes it afterwards with `cleanup_iam_resources`. The driver and every
process it starts (upstream's Terraform, the `aws` commands upstream's provisioners
run, `idp-cli`) use one AWS profile that assumes that role with
`credential_source = EcsContainer`, so the SDKs refresh it for the whole run; the new
deployment's providers also receive it as `--terraform-assume-role-arn`. The names
are derived from the build's stack name (`terraform_migration_names`). The new
deployment *is* the run's stack name (`idp-MMDD-HHMMSS`), so its pre-stack role
matches the CodeBuild role's grant on `role/idp-*-TFDeployRole` and the startup
sweeps recognise its leftovers. The old one is `idpo<MMDDHHMM>`: it starts with the
`ManagedStackNamePrefix` the role requires, but it cannot also be a run-prefix name,
because upstream's longest IAM role name is its prefix plus 51 characters and IAM
allows 64, so the prefix can be at most 13 characters. The driver's own sweep never
touches the `<new>-iam` pre-stack or its roles; `cleanup_iam_resources` does.

**Upstream's IAM under that role.** The role comes from
`iam-roles/cloudformation-management/IDP-Cloudformation-Service-Role.yaml`, which
allows IAM writes only on roles whose ARN starts with `role/<ManagedStackNamePrefix>`
(`idp`) and, for role creation and policy changes, only when the role carries the
run's permissions boundary (`iam:PermissionsBoundary` equal to
`CreatedRolePermissionsBoundaryArn`). Upstream meets neither as published: it has no
permissions-boundary variable and sets a boundary on none of its roles, and it names
many roles and policies from fixed strings (`ConfigurationResolverRole…`,
`UploadResolverS3Policy…`) rather than from its `prefix`.

So the driver adds two attributes to every `aws_iam_role` and `aws_iam_policy` the
example loads, through Terraform override files (`upstream_iam_overrides`, written as
`zz_idp_ci_iam_override.tf` beside each module's own files; upstream's files are not
edited): the run's boundary on each role, and the IAM path `/<run>-upstream/`
(`terraform_migration_upstream_iam_path`) on each role and policy. The path starts
with the prefix, so `role/<path><name>` falls inside the role's existing grant
whatever upstream calls the role. **No IAM permission is widened and no role is
added**: the run uses the same per-run `TFDeployRole` as a Terraform nightly, and its
boundary condition still confines it to roles carrying this run's boundary, so
another deployment's roles — the same names without the path, or another run's
boundary — stay out of reach. `scripts/sdlc/tests/test_weekly_terraform_migration.py`
holds the derived role's statements to that, and the driver's own tests hold the
override generation to every role and policy the example loads.

Neither attribute changes what is migrated. Upstream builds no role or policy ARN
from a name, and the migration adopts no IAM resource: every IAM type is in
`RECREATE_SAFE_TYPES` in `lib/idp_sdk/idp_sdk/_core/terraform_migrate.py`, so the old
deployment's roles are destroyed with it and the new deployment creates its own. The
boundary is the CI's `Allow *` boundary, which changes no role's effective
permissions. A run without `--upstream-iam-path`, such as one started by hand with
an administrator's credentials, deploys upstream as published.

**The time limit.** Measured on a live run (the passing one), the driver took 166
minutes end to end: about 20 to deploy and seed the upstream deployment, 76 waiting on
DynamoDB (it refuses to turn the agent-jobs table's time-to-live off until about an
hour after upstream enabled it at creation, and refuses the module's new
time-to-live setting until about an hour after that), 33 for the adoption apply, and
27 to destroy both deployments and sweep. With publish and the `-iam` pre-stack in
front of it, the run needs the CodeBuild project's `TimeoutInMinutes: 240`
(`scripts/sdlc/cfn/codepipeline-s3.yml`, `TERRAFORM_MIGRATION_MIN_TIMEOUT_MINUTES`
in `codebuild_deployment.py`). The value is the project's, so it applies to every
run; for the others it is a backstop they finish well inside. The pipeline monitor
watches a migration run longer than any other (`MIGRATION_RUN_MONITOR_*` in
`integration_test_deployment.py`), and the GitLab job's `4h30m` sits above that.

So that running out of time still leaves nothing behind, the build gives the driver a
deadline (`terraform_migration_budget`): what is left of the build's own timeout, read
from CodeBuild, less `TERRAFORM_MIGRATION_RESERVE_SECONDS` (45 minutes, the measured
teardown plus the `-iam` cleanup). After it the driver starts no forward phase,
refuses a TTL wait that would run past it, and tears down; the hard stop is five
minutes short of the limit. Because the deadline is read from the build rather than
from a constant, changing the project's timeout moves it too.

⚠️ **Order: update the `genaiic-sdlc-codepipeline` stack, then run the schedule.** A
build whose timeout is below 240 minutes is refused before publish
(`terraform_migration_timeout_shortfall`), naming the stack to update, rather than
running into its deadline hours later.

Check the IAM role
count too: the two deployments hold several hundred roles between them.

**What a dead build leaves, and what reaps it.** The driver tears down in a
`finally` and within its deadline, but a build that dies outright (a lost container)
runs no `finally`, and its work directory goes with the container. So the run keeps
what a teardown needs outside it, under
`terraform-migration-runs/<run>/` in the CI state bucket
(`TERRAFORM_MIGRATION_STATE_PREFIX`, a prefix of its own beside the nightly's
`terraform-runs/`):

- `run.json`, written by the build before the driver starts: both names, the region,
  the run's `TFDeployRole` and boundary, the upstream IAM path, the module URL and
  the account;
- both Terraform states, through S3 backends the driver writes into each root before
  its first `init` (`--state-mirror`);
- the driver's context and the new root's configuration, copied at the end of every
  phase. Its secrets file never is: a teardown needs the run's names, not its
  passwords.

The driver's preflight writes that mirror before anything is created and fails if it
cannot, so a run that could not be torn down by a later build creates nothing. The
prefix is removed only after a leftover check that found nothing; a teardown that
left something keeps it.

`cleanup_stale_terraform_migrations`, a fatal Step 0 sweep in every build, finds a
prefix older than the stack sweep's age gate (`IDP_STACK_STALE_AGE_SECONDS`, well
above the driver's longest phase, the hour-long time-to-live wait, between two of
which the mirror is rewritten) and runs the driver's own `--resume --teardown-only`
in a scratch work directory, as the run's `TFDeployRole`, with the names `run.json`
records. The driver rebuilds what its teardown reads — the upstream clone of the
release the run's context records, with the run's tfvars, IAM overrides, backend and provider lock, and the new root
from the mirror — and then tears down exactly as a failed run does, under every
check it already applies: the names and account must match the stored context, and
the run must have created something. The `-iam` pre-stack is deleted after a clean
teardown, and the stack sweep keeps it while the prefix stands. Failures are counted
beside the state and abandoned to a note for a person after
`TERRAFORM_REAP_MAX_ATTEMPTS`, as for a Terraform nightly; the note names the prefix
and the command to finish it by hand.

⚠️ **What is still unprotected.** A build that dies after the `-iam` pre-stack exists
but before `run.json` is written leaves the pre-stack to the name-based sweeps, which
already remove it; one that dies after `run.json` but before the driver's preflight
has created nothing, and its reap finds nothing to do. A reap runs inside another
build's Step 0, so a teardown needing something that build's environment lacks (the
upstream release host, the registry, the Docker daemon upstream's image builds use)
fails there, is counted, and is retried by the next build. If the state listing
itself fails, the stack sweep keeps every Terraform-labelled run, and a migration
run whose new deployment never reached its label stack is not among those, so its
`-iam` pre-stack can be reaped by name before its teardown has run.

### Weekly Terraform-upgrade run: the newest release's module to this build's

A weekly schedule carrying `IDP_RUN_TERRAFORM_UPGRADE=true` runs
`scripts/sdlc/terraform_upgrade_test.py` (`make stacktest-terraform-upgrade`)
**instead of** the primary suite. The driver deploys one release's Terraform module,
seeds it, upgrades the same deployment in place with `idp-cli deploy --terraform` to
the module the build just published, verifies that nothing was lost, and destroys it.
What it proves is in [docs/testing.md](../../../docs/testing.md) (the live-stack
tiers) and in tier K of `.claude/skills/release-validation/SKILL.md`.

**FROM is the newest published release.** `resolve_terraform_upgrade_from` in
`codebuild_deployment.py` reads the public release bucket's
`idp-terraform-latest.json` for the run's Region, the pointer `idp-cli deploy
--terraform` reads by default (its `TEMPLATE_URLS` and
`idp_sdk.default_terraform_pointer_url`, imported rather than restated). Every publish
overwrites that pointer, so the run takes only the pointer's `version` and `sha256`,
from one read, and then deploys that version's own key,
`<prefix>/<version>/terraform/idp-terraform-<version>.zip`, which no publish
overwrites. The bytes there must hash to the pointer's `sha256`, and a pointer whose
`moduleUrl` is not that key is refused rather than followed. The summary's first lines
name the release and the URL. **TO** is the module this build published.

**TO is translated against FROM.** FROM is resolved once, before the publish, and
`seed_previous_terraform_pointer` writes it as the latest pointer under the build's
fresh prefix, so `idp-cli publish --terraform` translates against it and writes the
`moved` blocks a release publish would write against the previous release. Without
that the publish finds no pointer, the module carries no `moved` blocks, and an
upgrade from a module that labelled inline role policies by position (0.6.16) plans
to destroy each old address and create the same role and policy name at a new one;
destroying the old address deletes the policy the new one has just written, so the
apply leaves roles without their permissions. The driver then deploys the same
FROM it was translated against.

**What it records and fails on.** The upgrade plan's add, change and destroy counts
and every address it destroys or replaces (`destructive_changes`), whether or not the
deploy guard refused the plan; a refusal fails the run, because the run never passes
`--terraform-allow-replace-stateful`. After the upgrade's apply the `replan` phase
re-plans the deployment and fails unless the plan is empty. It calls
`check_terraform_convergence`, the nightly Terraform run's re-plan check, so the two
runs judge convergence the same way.

| Pipeline | `IDP_RUN_TERRAFORM_UPGRADE` | Runs |
|---|---|---|
| Every other pipeline, buttons included | not set, or ignored off a schedule | as before |
| Weekly Terraform-upgrade schedule | `true` | the upgrade driver only: no primary suite, no headless check, no probes; labelled `WEEKLY TERRAFORM UPGRADE RUN` in the summary, the failure email and both Slack posts; leaves the UX review stack and the nightly story jobs alone |

It is kept apart the way the migration run is: inactive until a schedule on `develop`
carrying the variable is created; honoured on a scheduled pipeline only
(`terraform_upgrade_requested`), and refused beside `IDP_RUN_PROBES`,
`IDP_TEST_REGION`, `IDP_IAC=terraform` or `IDP_RUN_TERRAFORM_MIGRATION`; carried to the
build as `terraform_upgrade` in `ci_run_options.json` (`terraform_upgrade_mode`); not a
merge gate, and in no shared gate; held to the `integration_deploy` resource group, so
it serialises with the nightly runs; labelled by `label_terraform_upgrade_run`,
`failure_subject` and both Slack posts (`⏫ WEEKLY TERRAFORM UPGRADE RUN`).

**Credentials and time.** The build creates the run's `-iam` pre-stack the way a
Terraform nightly does, and both deploys' providers assume its TFDeployRole
(`--terraform-assume-role-arn`), with the pre-stack's boundary as the first deploy's
`PermissionsBoundaryArn`; the upgrade repeats it from that deploy's variables, as a
customer's would. The driver's own reads and seeding run as the build. A build whose
timeout is below `TERRAFORM_UPGRADE_MIN_TIMEOUT_MINUTES` is refused before publish
(`terraform_upgrade_timeout_shortfall`); the driver's deadline leaves
`TERRAFORM_UPGRADE_RESERVE_SECONDS` of the build's own limit for its teardown and the
`-iam` cleanup, and the monitor watches as long as it does for the migration run.

⚠️ **A build that dies mid-run has no state-based reaper.** The driver keeps its
Terraform state in its work directory, which goes with the build. The run's name is
the build's `idp-MMDD-HHMMSS` stack name, so the startup sweeps by name and age
(stacks, buckets, IAM roles and policies) reap what they cover, and everything else
the deployment created (tables, user pools, keys, state machines and the rest) stays
until someone deletes it. The driver's own failure teardown runs within the deadline
on every failure that leaves the build alive, so this is the case of the build itself
being killed. The migration run's `--state-mirror` and its reaper are the model for
closing it.

### Weekly Terraform no-CloudFormation run: this build's module with `cloudformation:*` denied

A weekly schedule carrying `IDP_RUN_TERRAFORM_NO_CLOUDFORMATION=true` runs
`scripts/sdlc/terraform_no_cloudformation_test.py`
(`make stacktest-terraform-no-cloudformation`) **instead of** the primary suite,
against the module the build just published. It is the live counterpart of the
offline guard
`terraform/translator/tests/test_offline_templates.py::test_nothing_but_the_switchable_label_needs_cloudformation`:
the guard reads the generated module, and this run deploys it where CloudFormation is
refused and reads CloudTrail afterwards. What it proves is in
[docs/testing.md](../../../docs/testing.md) (the live-stack tiers) and in tier M of
`.claude/skills/release-validation/SKILL.md`.

**How the deny is applied.** The build creates the run's `-iam` pre-stack the way a
Terraform nightly does, and passes its TFDeployRole to the driver as
`--deploy-role-arn`. That TFDeployRole also carries
`TERRAFORM_EXTENSION_RUNNER_ROLE_ADDITIONS` (`create_iam_resources(...,
extension_runner=True)`): the ECS cluster and task-definition lifecycle and
`iam:PassRole` of the run's own roles to `ecs-tasks` only, which a host with
`EnableExtensionTerraformRunner=true` needed while it created the extension
Terraform runner, and which the customer service role it is derived from does not
grant. The runner was removed in 0.7.1, so such a host creates no ECS resource and
nothing it deploys uses these grants; they are still added.
Each phase that runs as the denied identity (the deploy, the re-plan, every
extension phase and the closing CloudTrail marker) calls `sts:AssumeRole` on that role from
the build's own session with an inline session policy that allows `*` and explicitly
denies `cloudformation:*`, so the deny sits on top of exactly the identity a Terraform
nightly's providers deploy with. `idp-cli deploy --terraform --terraform-no-label`
then runs with those credentials in its environment and every other AWS setting of
the build removed, instance and container credentials included, so Terraform's
providers use them directly rather than assuming a role of their own. Before the
deploy, a control session of the same role with no session policy must be allowed
`cloudformation:ListStacks`, which shows the role itself may call CloudFormation, and a
probe in a separate session with the role and the policy must be refused
`cloudformation:ListStacks` and the Cloud Control `ListResources` and allowed
`sts:GetCallerIdentity` and `s3:ListAllMyBuckets`; so a refusal there is the session
policy's doing (the TFDeployRole carries `cloudformation:*`). The driver's
own reads, the document upload and the CloudTrail lookup run as the build, and the
destroy's providers assume the TFDeployRole without the deny
(`--terraform-assume-role-arn`). The pre-stack's boundary is the deploy's
`PermissionsBoundaryArn`, as on the upgrade run.

**The extension phases.** The host is deployed with `EnableFeaturePlatform=true` and
`EnableExtensionTerraformRunner=true`. The extension Terraform runner (an ECS Fargate
task) was removed in 0.7.1, and on a Terraform host that parameter now keeps only the
runner's state location: its state bucket, the permissions boundary its roles
carried, and the host values `/idp/<stack>/ExtensionTerraformStateBucketName` and
`/idp/<stack>/ExtensionTerraformPermissionsBoundaryArn`. The bundled sample extension
(`docs-by-status`) is installed twice. First with `idp-feature-cli deploy
--terraform` and a local state, taking the `--template-url` from the command
`getExtensionTerraformConfiguration` returns for the web UI's Terraform tab, which must
carry `--terraform-state runner`; its root configuration is then re-planned (it must
be empty), updated (`deploy --terraform` again into the same directory with
`--log-level DEBUG`, after which the extension's functions must be the same functions
and carry `LOG_LEVEL=DEBUG`), and uninstalled with `--destroy`. Then the runner's two
API operations, `startExtensionTerraformRun` and `getExtensionTerraformRun`, must each
be refused with "The extension Terraform runner was removed in 0.7.1", the extension
must still be uninstalled with nothing of it standing, and the host's state must hold
none of the runner's resources and still hold its state bucket (`runner-retired`).
Last, `idp-feature-cli deploy --terraform --terraform-state runner` installs it again
from a directory of its own: the state object
`extensions/<stack>-feature-docs-by-status/terraform.tfstate` in the bucket the host
value names must then hold its resources and the directory no local state of its own
(`runner-state-deploy`), and `--destroy --terraform-state runner` must leave no state
object, or an empty one (`runner-state-destroy`). The web UI's API is reached as the
UI reaches it: the API and the user pool from the UI's `runtime-config.json`, an Admin
the driver creates in the pool, signed in with SRP. After each install
`listInstalledFeatures` must list the extension as installed by Terraform, and after
each uninstall it must not, with none of the extension's functions, repository, HTTP
API or log groups left. On a failure the driver removes the extension first
(`extension-teardown`: the CLI's destroy of whichever install still stands) and then
the host. The build deploys the host into the persistent test VPC (`DeployInVPC=true`
and the `IDP_TEST_*` ids, `_test_vpc_params`), and a build without those ids is
refused before the `-iam` pre-stack. The VPC was chosen for the runner's Fargate task,
which needed the VPC's NAT gateway because the CI account has VPC Block Public Access
in `block-ingress` mode; with the runner gone the run keeps deploying the VPC
configuration it has been measured with. Run by hand without the VPC parameters, the
driver deploys outside a VPC.

⚠️ **The one-hour limit.** Assuming the TFDeployRole from the build's session is role
chaining, which AWS caps at one hour. Each denied phase assumes the role again, but
the credentials of one `idp-cli deploy` cannot be refreshed while it runs, so the
first apply must finish inside that hour (it takes about half an hour). An apply that
runs past it fails with `ExpiredToken`, the phase says so, and the teardown destroys
what the partial state holds.

**What it fails on.** A deny probe that does not show the deny biting; a deploy that
exits non-zero; a re-plan under the deny that is not empty, judged by
`judge_terraform_replan`, the nightly Terraform run's own verdict; a CloudFormation
stack named after the deployment, `enable_cfn_stack_label` not `false` in the root
configuration, or an `aws_cloudformation_*` or `awscc_*` resource in the state; a
document whose state machine execution does not SUCCEED; an extension phase that
fails any of the checks above; and any event from
`cloudformation.amazonaws.com` or `cloudcontrolapi.amazonaws.com` since the run
started that was made by a denied session (the deploy's, the re-plan's or an
extension phase's) or by a role whose name starts with `<stack>-`. Every role an
extension install creates (`<stack>-feature-docs-by-status-...`) falls under that
second rule, and the run checks the names of the roles the local-state install
created, read from its state; it does not require event history to return an event
by one of them. The CloudTrail phase first waits, for at most half an hour, until event
history holds a refused `ListStacks` and a refused Cloud Control `ListResources` from
both the deploy-time probe and a closing probe made after everything else, and fails
if any of the four is missing rather than reading an incomplete window, or a service
whose events never arrived, as clean. The run covers the deploy, the re-plan, one
document's processing and the sample extension's lifecycle with a local state and
with the runner's state; it does
not drive the agents, the other features or the extension's own page and API, so a
call made only when one of those is used is not seen. Refused calls by the deploy session fail the run as allowed ones
do, and are also counted separately; there is no exception. With the label off,
`idp-cli deploy --terraform` reads no label (`deploy_terraform` in
`lib/idp_sdk/idp_sdk/operations/stack.py`, pinned by
`TestNoCloudFormationCallWithTheLabelOff` in
`lib/idp_sdk/tests/unit/test_terraform_deploy.py`), so it makes no CloudFormation
call for the deny to refuse.

| Pipeline | `IDP_RUN_TERRAFORM_NO_CLOUDFORMATION` | Runs |
|---|---|---|
| Every other pipeline, buttons included | not set, or ignored off a schedule | as before |
| Weekly Terraform no-CloudFormation schedule | `true` | the no-CloudFormation driver only: no primary suite, no headless check, no probes; labelled `WEEKLY TERRAFORM NO-CLOUDFORMATION RUN` in the summary, the failure email and both Slack posts; leaves the UX review stack, the dependency audit, the edge sweep and the nightly story jobs alone |

It is kept apart the way the upgrade run is: inactive until a schedule on `develop`
carrying the variable is created, so it has not run in CI yet; honoured on a scheduled
pipeline only (`terraform_no_cloudformation_requested`), and refused beside
`IDP_RUN_PROBES`, `IDP_TEST_REGION`, `IDP_IAC=terraform`,
`IDP_RUN_TERRAFORM_MIGRATION` or `IDP_RUN_TERRAFORM_UPGRADE`; carried to the build as
`terraform_no_cloudformation` in `ci_run_options.json`
(`terraform_no_cloudformation_mode`); not a merge gate, and in no shared gate; held to
the `integration_deploy` resource group; labelled by
`label_terraform_no_cloudformation_run`, `failure_subject` and both Slack posts
(`🚫 WEEKLY TERRAFORM NO-CLOUDFORMATION RUN`). A build whose timeout is below
`TERRAFORM_NO_CLOUDFORMATION_MIN_TIMEOUT_MINUTES` is refused before publish, and the
driver's deadline leaves `TERRAFORM_NO_CLOUDFORMATION_RESERVE_SECONDS` of the build's
limit for its teardown and the `-iam` cleanup.

⚠️ **Before the first scheduled run, update the CI account's codepipeline stack.**
The CloudTrail phase needs `cloudtrail:LookupEvents` on the build's role, which
`scripts/sdlc/cfn/codepipeline-s3.yml` grants; the driver's preflight checks for it and
refuses the run, before anything is deployed, while the deployed stack predates that
grant. A build that dies mid-run has no state-based reaper, as for the upgrade run.

### Weekly CloudFormation-upgrade run: the newest release, with an extension, to this build's

A weekly schedule carrying `IDP_RUN_CFN_UPGRADE=true`, "Weekly CloudFormation upgrade
run (develop)", runs `scripts/sdlc/cfn_upgrade_test.py` (`make stacktest-cfn-upgrade`)
**instead of** the primary suite, while that schedule is active. It is the customer
path of [docs/migration-v0618-to-v070.md](../../../docs/migration-v0618-to-v070.md)
("Upgrade order") run end to end with an extension installed: the one case a fresh
deploy cannot show, and the one the CloudFormation in-place upgrade of tier E does not
script. What it proves is in [docs/testing.md](../../../docs/testing.md) (the
live-stack tiers) and in tier N of `.claude/skills/release-validation/SKILL.md`.

**FROM is the newest published release, and its extension.**
`resolve_cfn_upgrade_from` in `codebuild_deployment.py` reads the public release
bucket's `idp-main-latest.json` for the run's Region once (the bucket of
`idp_cli.cli.TEMPLATE_URLS`, imported rather than restated) and takes only its
`version`: the stack is created from that version's own `idp-main_<version>.yaml`,
which no publish overwrites, and a pointer whose `templateUrl` is not that key, or a
template whose Description names another release, is refused. The extension is
`docs-by-status` (the Sample: Document Status extension), located through that
release's own catalog, `<version>/config_library/catalog.json`. Its template,
`extensions/docs-by-status/template.yaml`, is version-free and every publish
overwrites it, so the run refuses it unless its `InstalledVersion` is the catalog's
`latestVersion` and it references that release's artifacts; the bytes it checked are
copied beside the build's own artifacts and the extension is created from that copy,
so the release bucket moving on mid-run cannot change what is installed. FROM is
resolved once, before the publish, and passed to the driver as `--from-version`.
**TO** is the `idp-main.yaml` this build published and the extension template the
same publish wrote beside it.

**What it does, and fails on.** It creates the stack, installs the extension with
`idp-feature-cli deploy --template-url` (FeatureBucket the release bucket, where that
release's UI bundle is), processes one document, creates an Admin in Cognito with the
invitation suppressed, saves a profile of its own, and checks that the extension's API
answers. Then it updates the main stack **first**: `idp-cli upgrade check` must refuse,
naming the extension stack as the importer of each export the build's
`ImageBootstrapPreflight` lists that the extension's template imports, and a direct
`UpdateStack` with every previous value (what a console update submits) must fail first
at `ImageBootstrapPreflight`, with a reason naming the same and ending `Nothing was
changed.`, with no function or custom resource other than the image bootstrap's own
completed before the rollback, and end `UPDATE_ROLLBACK_COMPLETE` with the stack still
on FROM and the extension still answering. When the build changes no export the
extension imports, that phase is recorded as not applicable. Then it updates the
extension to the build's version (its own `UpgradeNeutraliser` must complete) and the
main stack with `idp-cli deploy`, requires `idp-cli upgrade check` to pass after,
runs the integration suite's Step 3 (`test_step3_default_config`, which processes
`lending_package.pdf`), and verifies that the extension is registered at the build's
version and counts at least the documents it counted before, that the seeded document,
Admin and profile are still there, that no function named after the stack carries the
upgrade shim, and that the main stack's `UpgradeNeutraliser` completed in this update
and logged as many shimmed functions as the pre-update check said it would shim. It
then deletes the extension and the stack (`cleanup_stack`, with the retained buckets
and key) and fails on anything named after the run that is left.

| Pipeline | `IDP_RUN_CFN_UPGRADE` | Runs |
|---|---|---|
| Every other pipeline, buttons included | not set, or ignored off a schedule | as before |
| Weekly CloudFormation-upgrade schedule | `true` | the CloudFormation-upgrade driver only: no primary suite, no headless check, no probes; labelled `WEEKLY CLOUDFORMATION UPGRADE RUN` in the summary, the failure email and both Slack posts; leaves the UX review stack, the dependency audit, the edge sweep and the nightly story jobs alone |

It is kept apart the way the Terraform runs are: inactive until the schedule on
`develop` carrying the variable is created (Tuesday 06:00 America/New_York) and only
while it is active; honoured on a scheduled pipeline only (`cfn_upgrade_requested`),
and refused beside `IDP_RUN_PROBES`, `IDP_TEST_REGION`, `IDP_IAC=terraform`,
`IDP_RUN_TERRAFORM_MIGRATION`, `IDP_RUN_TERRAFORM_UPGRADE` or
`IDP_RUN_TERRAFORM_NO_CLOUDFORMATION`, each of which refuses it in turn; carried to the
build as `cfn_upgrade` in `ci_run_options.json` (`cfn_upgrade_mode`); not a merge gate,
and in no shared gate (footnote ⁷); held to the `integration_deploy` resource group;
labelled by `label_cfn_upgrade_run`, `failure_subject` and both Slack posts
(`⏫ WEEKLY CLOUDFORMATION UPGRADE RUN`).

**Credentials and time.** The build creates the run's `-iam` pre-stack with a boundary
of its own, as a nightly does, and every stack the driver creates or updates, the
extension's included, goes through that service role, with the boundary as both stacks'
`PermissionsBoundaryArn`. The driver's own reads, seeding and checks run as the build.
The pre-stack is deleted afterwards only once the stack is confirmed gone, since a
retry of the stack's delete needs the role. A build whose timeout is below
`CFN_UPGRADE_MIN_TIMEOUT_MINUTES` is refused before publish
(`cfn_upgrade_timeout_shortfall`), and the driver's deadline leaves
`CFN_UPGRADE_RESERVE_SECONDS` of the build's limit for its teardown and the `-iam`
cleanup.

**Measured once, locally, on 2026-12-22**, from 0.6.18 to a `0.7.0.dev1` build
published to a bucket of the run's own in `us-west-2`, through the functions
`run_cfn_upgrade` calls (`create_iam_resources`, then the driver argv
`cfn_upgrade_driver_command` builds): PASS, with the driver taking 78 minutes (first
deploy 29, the refused update and its rollback 3, the extension update 2, the main
update 18, Step 3 2, the two deletes 14) after a 24-minute publish. The refusal named
the extension stack as the importer of `RegisterFeatureFunctionArn` in both
`idp-cli upgrade check` and `ImageBootstrapPreflight`, and the neutraliser shimmed the
26 functions the check predicted. That run's identity could call ListImports; a run as
the CI build's role has not been measured.

⚠️ **Before the first scheduled run, update the CI account's codepipeline stack.**
`idp-cli upgrade check` names an importer only when its caller may call
`cloudformation:ListImports`, which supports no resource-level permission;
`scripts/sdlc/cfn/codepipeline-s3.yml` grants it to the build's role. Until the deployed
stack has the grant, the check reports that it could not list the importers, the run
records that as a note in its summary rather than a finding, and only the stack's own
`ImageBootstrapPreflight` refusal is checked for the extension's name. A build that dies
mid-run leaves its stacks to the startup sweeps, which reap stacks, buckets, roles and
policies by the run's `idp-MMDD-HHMMSS` name and age.

### Weekly load probe: real volume and concurrency against an existing stack

The failures that occur in one call out of a few hundred, only under throttling, or
only with one model's reply habits are invisible to the unit suites, which use
fakes, and to the primary suite, which processes a handful of documents at low
concurrency. The load probe is the tier that can see them. It is
`scripts/sdlc/load_probe.py`, run by `make stacktest-load STACK_NAME=…` on demand
and, on a schedule of its own, by the GitLab `load_probe` job through CodeBuild. It
is not a merge gate.

**What it does.** Against an **existing** stack (the driver deploys nothing) it uploads one
new configuration profile per arm, named `loadprobe-<run id>-<arm>`, never `default`
and never a name the stack already has. Each arm is a preset from
`config_library/unified` plus an overlay, with that preset's sample packet:

| Arm | Preset and sample | What the overlay sets |
|---|---|---|
| `split-then-classify` | `rvl-cdip-package-sample`, `samples/rvl_cdip_package.pdf` | `classification.strategy: split_then_classify` |
| `holistic` | `lending-package-sample`, `samples/lending_package.pdf` | `classification.combined.granularity: packet` |
| `agentic` | `lending-package-sample`, `samples/lending_package.pdf` | `extraction.mode: advanced` |
| `decision-model` | `lending-package-sample`, `samples/lending_package.pdf` | `extraction.confidence.method: decision_model`; runs only when a decider Lambda ARN is given, and is reported as skipped otherwise |

Every arm also sets the extraction model to a fast model prone to throttling
(`--fast-model`, default Claude Haiku 4.5), confidence mode `separate`, HITL and
summarization off and `use_bda: false`, so the probe measures those features rather
than whatever the stack's default profile enables. The configurations are validated
offline with `IDPConfig` before anything is uploaded. All arms' documents are then
submitted back to back, so they reach the queue together and the stack processes
them at its own `MaxConcurrentWorkflows`, which the report records.

**What it asserts**, failing the run (exit 1) on any of these:

- no document failed for a transient cause. The cause is read from the execution
  history's last task failure, because the workflow's catch-all `FailState` replaces
  the error on the execution itself, and judged with
  `idp_common.utils.transient_errors` plus the Step Functions error names
  (`States.Timeout`, `Sandbox.Timedout`, `Lambda.*` service errors). A failure that
  ended in a Distributed Map's Map Run is classified by the failed child execution's
  own last task failure, read through `idp_common.stepfunctions_history`. A failure
  whose cause cannot be read, including one whose child execution cannot be read, is
  **unclassified** and fails the run too, because it cannot be shown to be
  non-transient;
- every document settled before the deadline;
- in every arm whose configuration asks for confidence, every section that
  extracted at least one value carries at least one confidence score.

Documents failed for a deterministic cause are listed in the report but do not fail
the run. **Step-level retries are reported, never asserted**: per state and per
error name, from the same histories, as a `TREND` line in the job log and in
`report.json`. Read them across runs; one run's figure is not a verdict. The count
covers the child executions of every Distributed Map run in the history as well as the
document's own. Retries inside one Lambda invocation (the Bedrock client's own
backoff) are not visible to it.

**Caps.** The defaults are deliberately conservative, and every one is a driver
option: 8 documents per arm, a hard cap of 40 documents (`--max-documents`), a $25
cap (`--max-cost-usd`) checked against an **estimate** of pages times $0.10 a page
(`--cost-per-page-usd`), and a 45-minute deadline (`--deadline-minutes`). The
estimate is made before anything is created, and the run is refused with exit 2 when
it is over either cap. ⚠️ The cost cap is not a meter: the per-page figure is an
unmeasured, pessimistic guess, and nothing stops a run once its documents are
submitted. With the decision-model arm off, the default plan is 24 documents, 176
pages and an estimate of $17.60.

**When it runs.** The `load_probe` job's rules admit exactly one trigger: a
scheduled pipeline carrying `IDP_RUN_LOAD_PROBE=true`. It never runs on a merge
request, a push, the nightly or any other schedule, and it has no manual button. On
that schedule `deployment_validation`, `integration_tests`, `nightly_notification`
and the two nightly story jobs are ruled out, so the pipeline runs no primary
suite and posts nothing to Slack, and a red run is the probe's own result. The
`fast_checks` jobs still run on it, as on every scheduled pipeline; the probe job has
`needs: []` and does not wait for them.

**How it runs.** The runner role has no rights on an IDP stack, so the job runs the
probe the way `integration_tests` runs the primary suite: it uploads the source with
a `load_probe` request in `ci_run_options.json` (`load_probe_request` in
`scripts/sdlc/integration_test_deployment.py`) and monitors the CodePipeline build.
The build (`run_load_probe` in `scripts/sdlc/codebuild_deployment.py`) publishes the
run's template, brings `idp-loadprobe` to it (updated in place exactly as the UX
review stack is; created with its own `-iam` pre-stack, termination protection and
the `purpose=load-probe` tag on first use), then runs the driver against it. A stack
that cannot be brought to the run's template is a red run and the probe does not
run, so a green probe never reports on code that no longer ships. The build refuses
any stack but `idp-loadprobe`, which is a `SWEEP_EXEMPT_STACK_NAMES` member so the
start-of-run sweeps never reap it. The job holds `integration_deploy`, shared with
`integration_tests`, because both drive the one CodePipeline. `scripts/sdlc/tests/test_load_probe.py` asserts the
rules, including that every other job a schedule admits refuses this one first.

**Creating the schedule** is a step in the GitLab project's settings, outside this
repository, and until somebody takes it nothing runs. In **Build › Pipeline
schedules › New schedule**: target branch `develop`, a weekly cron at an hour when
the target stack is otherwise idle, and these variables:

| Variable | Required | Meaning |
|---|---|---|
| `IDP_RUN_LOAD_PROBE` | yes, `true` | the selector. Set it on this schedule **only**: as a project or group variable it reaches every schedule, and the rules above would then take the nightly's deploy off all of them |
| `IDP_LOAD_PROBE_STACK` | yes, `idp-loadprobe` | the stack to update and probe. There is no default; the job exits 2 without it, and the build refuses any other name, the UX review stack included |
| `IDP_LOAD_PROBE_REGION` | no, default `us-east-1` | the stack's region |
| `IDP_LOAD_PROBE_DECIDER_ARN` | no | a `GENAIIDP-` decision-model Lambda ARN; enables the `decision-model` arm |
| `IDP_LOAD_PROBE_ARGS` | no | extra driver options, for example `--max-cost-usd 15 --docs-per-arm 6` |

The job prints the runner's caller identity before it starts. The build passes
`--cleanup on-pass`: a green run deletes the profiles and documents it created, and
a red run keeps them for diagnosis. The build uploads the report beside its summary,
`deploy/summaries/<build>.load-probe.json`, and the job's `after_script` fetches both
into the job artifact `load-probe/<run id>/report.json` (and `load-probe/summary.txt`),
kept for 90 days. To run it on demand inside a pipeline, press **Run** on that schedule;
outside one, `make stacktest-load STACK_NAME=… DRY_RUN=1` shows the plan and
validates the configurations without touching AWS, and the same command without
`DRY_RUN` runs it (`LOAD_PROBE_ARGS="…"` passes driver options).

### GovCloud test request

The real-GovCloud `--govcloud` deploy test runs in three GitLab pipelines, so that
only the part that needs GovCloud access waits for a person:

| Pipeline | Jobs | Runs as | Starts |
|---|---|---|---|
| The ordinary pipeline, `.gitlab-ci.yml` | `govcloud_prepare`, a trigger job | the pipeline's user | by itself, when a GovCloud test is requested (the rules below) |
| The GovCloud child, `.gitlab/govcloud.yml` | `govcloud_test_check`, then `govcloud_build_images` on the privileged commercial `sandbox:amd64` runner, then `govcloud_test_request` and the manual `govcloud_validation`; `govcloud_build_failed_notification` if the build fails | the same user | by itself, from `govcloud_prepare` |
| The GovCloud grandchild, `.gitlab/govcloud-deploy.yml` | `govcloud_deploy`, `govcloud_test` and `govcloud_teardown` on the GovCloud runners, then `govcloud_notification` | **the person who pressed `govcloud_validation`** | only when a person presses `govcloud_validation` |

The image build needs no GovCloud access and no AWS at all, so it starts on its own
as soon as a test is requested. The GovCloud jobs run as the person who pressed the
button, because a manual trigger job creates its downstream pipeline as the person
who plays it, and the GovCloud runners refuse anyone not on their access list: a
project access token or a bot account is refused before the clone. That is the same
access control as when the button sat in the ordinary pipeline, one level further
down. An automatic job that merely waited on a manual one would instead run as the
pipeline's user, whom the runner may refuse, which is why the GovCloud jobs are a
pipeline of their own.

⚠️ **Automation never presses `govcloud_validation`.** No CI job, script, bot,
schedule or project access token plays it, whether through the UI or the GitLab
jobs API. Only a person on the GovCloud access list presses it, after the Slack
request asks them to. The runner's refusal of a token or a bot is a second line of
defence, not the rule. `scripts/tests/test_govcloud_prebuilt_images_ci.py` fails if
a CI file, script or make target in the tree plays a manual job.

**The order of events in the child pipeline.**

1. `govcloud_test_check` runs `scripts/sdlc/request_govcloud_test.py --check`, which
   decides whether a test was really requested (below). When it was not, it exits 1,
   so the build, the request and the button never start, and `govcloud_prepare`,
   which allows failure, shows as a warning in the ordinary pipeline.
2. `govcloud_build_images` builds the image layout, which takes up to two hours. It
   keeps the layout as an artifact for a week.
3. Only when the build has succeeded do the next two start, together:
   `govcloud_validation` becomes playable, and `govcloud_test_request` posts the
   request, so there is always a button to press when the request arrives. The post
   names the job, `govcloud_validation`, and links to the child pipeline that holds
   it. The child pipeline then finishes, and `govcloud_prepare` with it, while the
   button waits.
4. If the build fails, no request is posted and no button is offered.
   `govcloud_build_failed_notification` posts **GovCloud integration tests (FAIL)**
   to the result workflow, saying that the image build failed and that no GovCloud
   test is waiting to be pressed. It posts only when `govcloud_test_check` passed
   (its `govcloud_test_check.status` artifact), so a check that found no request
   posts nothing, even if GitLab starts that job for a failed or skipped need.
5. Pressing `govcloud_validation` starts the grandchild as the person who pressed it.
   `govcloud_deploy` downloads the build's artifact from the child pipeline
   (`needs:pipeline:job`, with the child's id passed down as `PARENT_PIPELINE_ID`),
   and the result comes from `govcloud_notification`, as **GovCloud integration
   tests (PASS)** or **(FAIL)**, once teardown finishes. A press more than a week
   after the build finds the artifact expired and fails at `govcloud_deploy`; start
   a new pipeline with `REQUEST_GOVCLOUD_TEST=true` instead.

Every job in the chain that does work declares `interruptible: false`, and the
trigger jobs and notifications take GitLab's default, which is the same, so a newer
push does not cancel a build somebody is about to be asked to test, or a GovCloud
deploy in progress. All
of it is advisory: `govcloud_prepare`, the button and the request allow failure, the
script exits 0 whatever Slack answers, and none of these jobs is in `SHARED_GATES`.
The check and the request run on the standard runner and declare no `environment`
and no `AWS_CREDS_TARGET_ROLE`, so they are never vended the GovCloud role.

The image build runs on the commercial runner because the docker-in-docker service
cannot start on the unprivileged `gov:amd64` runner (see the comment on
`.docker_in_docker_service` in `.gitlab-ci.yml`, and the `--govcloud` item under
"Fast-gate additions" below), and the deploy publishes that build through
`IDP_PREBUILT_IMAGES` with no Docker. For when the GovCloud pipelines cannot run,
the request also names the hand-run fallback,
`make transform-deploy-test-govcloud REGION=us-gov-west-1` from a host with Docker and
GovCloud credentials, and the release runbook accepts either run's pass.

It asks at two points of a release, and the post's `status` and `reason` say which:

| Pipeline | `status` | `reason` |
|---|---|---|
| A push to `develop`, or a merge request to it, that changes `VERSION` to a final `x.y.z`: the release candidate, which has to pass before it is tagged | `GovCloud test needed: release candidate` | `release candidate v1.2.3` |
| The push to `main` that `make release` makes (it merges `develop` with `--no-ff`, then tags the merge): the release | `GovCloud test needed: release` | `release v1.2.3` |
| `REQUEST_GOVCLOUD_TEST=true` on Run pipeline for `develop`, `main` or a merge request to `develop`, or a merge request to `develop` labelled `govcloud-test`, on any version | `GovCloud test needed: requested` | `requested via REQUEST_GOVCLOUD_TEST` or `requested via govcloud-test label` |

GitLab starts no pipeline for a tag push here, because no `workflow: rules` entry
admits one, so the `main` push is the one pipeline per release, and its commit is the
tagged one.

`govcloud_prepare`'s rules, in order. The first that matches decides, and each rule
that starts the child sets `GOVCLOUD_TEST_REASON`, which `--check` reads:

1. never when `GOVCLOUD_CI_ROLE_ARN` is unset or empty;
2. never on a scheduled pipeline;
3. `explicit` when `REQUEST_GOVCLOUD_TEST == "true"` on a merge request pipeline
   targeting `develop` or a `develop` or `main` branch pipeline. It is a per-run
   variable, set on Run pipeline; saved as a project variable it would start a build
   on every such pipeline;
4. `label` on a merge request pipeline targeting `develop` whose labels include
   `govcloud-test`. ⚠️ This rule has no `changes:` filter, so while the label is
   on the merge request **every push builds the images again and asks the testers
   again**, each build running to the end and keeping a ~2 GB artifact for a week.
   Remove the label once the request has gone out, and add it back (then push, or
   use Run pipeline on the merge request) to ask for a newer commit;
5. `candidate` on a merge request pipeline targeting `develop` with
   `changes: [VERSION]`;
6. `candidate` on a `develop` branch pipeline from a **push** with
   `changes: [VERSION]`;
7. `release` on a `main` branch pipeline from a **push** with `changes: [VERSION]`;
8. otherwise never.

GitLab rules cannot read a file's contents, so for `candidate` and `release`
`--check` asks for a test only when `VERSION` is a final `x.y.z`. A version that is
not final (`.dev1`, a release-candidate suffix) builds nothing and posts nothing, so
the post-release `.dev1` bump on `develop` costs one short check job, shown as an
allowed failure, rather than a two-hour build. `explicit` and `label` are requests on
any version. An ordinary merge request or push matches none of the rules, so it
creates no GovCloud pipeline, builds no image and offers no button.
`scripts/tests/test_request_govcloud_test.py` checks all of this over a set of
pipeline shapes, each with a final and a `.dev1` `VERSION`.

`changes:` compares an MR's whole diff with its target on a merge request
pipeline, and a branch push with the previous push to that branch. For any other
pipeline source GitLab reads `changes:` as true, which is why rules 6 and 7 are
limited to pushes. A merge request pipeline and a branch pipeline cannot both start
one for one push, because the workflow rules create no branch pipeline while the
branch has an open merge request. Each push to a merge request that changes
`VERSION` builds the images and asks again, since each is a new commit to test, and
because the build is not interruptible, each such build runs to the end. A label
added to an open merge request starts no pipeline, so it applies from the next push
or from Run pipeline on the merge request.

The child pipeline is not a merge request pipeline, so `govcloud_prepare` passes the
merge request's iid and project URL down (`GOVCLOUD_PARENT_MR_IID`,
`GOVCLOUD_PARENT_MR_PROJECT_URL`) for the request's link. It does not pass the
merge request's title, which is its author's free text.

**The payload.** A flat JSON object, every value a string, because a Slack Workflow
Builder webhook variable is a string:

| Key | Value |
|---|---|
| `status` | one of the three `status` lines above |
| `version` | the contents of `VERSION` |
| `commit` | the first 8 characters of `CI_COMMIT_SHA` |
| `branch` | `CI_COMMIT_REF_NAME` |
| `pipeline_url` | `CI_PIPELINE_URL` of the GovCloud child pipeline, the one that holds the button |
| `mr_url` | the merge request's URL when the ordinary pipeline was a merge request pipeline, otherwise an empty string |
| `reason` | as above |
| `instructions` | `The images for this commit are built. Click ▶ on govcloud_validation in this pipeline: it deploys, tests and tears down in GovCloud as you, and the result posts here when teardown finishes. Only a person on the GovCloud access list can start it; no automation presses it. Press it within 7 days, before the built images expire; after that, run a new pipeline with REQUEST_GOVCLOUD_TEST=true.`, followed by a sentence naming the hand-run `make transform-deploy-test-govcloud REGION=us-gov-west-1` for when it cannot run |

`python3 scripts/sdlc/request_govcloud_test.py --dry-run` prints the payload and the
variable it would post to, and posts nothing. Both it and `--check` read
`GOVCLOUD_TEST_REASON` and `VERSION`, so set the variable to see a request.

**Setting up the Slack workflow**, once:

1. In Slack, create a workflow in Workflow Builder that starts **from a webhook**.
   Add each key in the table above as a variable of type Text.
2. Add a step that sends a message to the CI/CD channel the GovCloud results are
   posted to. Begin it with the people who can press the button, ideally a user group
   such as `@idp-govcloud-testers` rather than individuals, then the `status`,
   `reason`, `version`, `branch`, `commit`, `pipeline_url`, `mr_url` and
   `instructions` variables.
3. Publish the workflow and copy its webhook URL.
4. In GitLab, **Settings → CI/CD → Variables**, add `GOVCLOUD_REQUEST_WEBHOOK_URL`
   with that URL, **Visibility** Masked and **Protect variable** set. A protected
   variable reaches only pipelines on protected branches and tags, so a merge request
   pipeline from an unprotected branch does not see it and uses the fallback below,
   which it can see only while `SLACK_WEBHOOK_URL` itself is not protected; with
   both protected, such a pipeline posts nothing.
5. Create a project label named `govcloud-test`, for asking on a merge request that
   does not change `VERSION`.

Without `GOVCLOUD_REQUEST_WEBHOOK_URL` the request goes to `SLACK_WEBHOOK_URL`, the
workflow `govcloud_notification` posts results to, in that workflow's own four keys:
`status` (the request's `status` followed by `(a request, not a result)`), `commit`,
`job_url` (the pipeline) and `summary` (the reason, version, branch, merge request
and instructions). That message reaches the result channel but mentions only
whoever the result workflow mentions. With neither variable set the job prints that it
posted nothing. Neither URL is ever printed, and neither belongs in the repository:
keep both in CI/CD variables. (`scripts/check_account_ids.py` fails on an account id;
nothing scans for a webhook URL.)

The branch name and `VERSION` are text a merge request's author controls, and the
title is not posted at all. The script reduces the branch to plain words before it
posts: it removes the characters Slack reads as links and mentions (`<`, `>`, `&`,
`@`, `|`), control, zero-width and bidirectional characters, `://` and any full stop
that could join a domain name, so Slack finds no link, mention or bare URL, and it
truncates it. `VERSION` is posted only when it has a version's shape (`x.y.z`,
optionally with a `.devN`, `rcN`, `-rc.N`, `aN` or `bN` suffix), and as `unknown`
otherwise.

### Why fast_checks is eight jobs

It was one `static_checks` job that ran lint, typecheck and every pytest suite in
sequence, and it took **45 minutes** — of which 80% was pytest. Two independent
things were wrong and both are fixed, because neither fix subsumes the other:

- **`test-packages-cicd` ran every one of its pytest invocations serial,
  single-process, on a 16-vCPU runner** — 25 minutes, with `scripts/tests` alone at
  640s for 3,858 tests and `lib/idp_sdk` at 441s for 2,663. The target now runs
  `scripts/run_all_tests.py --ci`, which runs several suites at once within
  `TEST_CPUS` CPUs. Only the largest suites get xdist workers, because a majority of
  the others finish in under a second, where xdist's worker startup makes a suite
  *slower*. `LARGE_ROOTS` in that script carries the selection rule and how to
  re-derive it — by timing, not by counting tests, which is a poor proxy here.
  `package_tests` sets `TEST_CPUS` to its pod's CPU limit, because a pod sees every
  CPU of its node.
- **The lint half waited on the test half** for no reason — they share no inputs.
  Splitting the job means the stage costs its slowest member rather than the sum.

`unit_tests` runs the `idp_common` suite and ratchets that one tree
(`--require-tree idp_common`); `coverage_trees` measures every other tree beside it
and ratchets them (`--require-all-trees --measured-elsewhere idp_common`, plus
`--measured-elsewhere scripts` on GitHub, where `scripts_coverage` measures that
tree). They used to run one after the other in `unit_tests`, and neither reads the
other's report, so the split costs one more environment setup and takes the shorter
of the two off the critical path (#3077). `test_coverage_debt.py` asserts, for each
CI, that every tree is required by exactly one job and measured by at most one.

Both CIs set `PYTEST_XDIST_AUTO_NUM_WORKERS` to the CPUs the job has in the two
jobs that run `-n auto`, `unit_tests` and `terraform_checks` (#3075). With
psutil installed, xdist's `-n auto` counts physical cores: that started 2 workers on
GitHub's 4-vCPU runners, and on GitLab the node's cores, more than the pod's CPU
limit. Which tests dominate the `idp_common` suite moves as tests are added, so
measure it rather than quoting a figure here: `make test-cicd -C lib/idp_common_pkg
PYTEST_ARGS=--durations=50`, or the `time` attribute of each case in the
`test-results.xml` the job keeps as an artifact.

⚠️ **The coverage producer is the price of the gate reading more than one tree.**
`make coverage-all-cicd` runs before the ratchet in the same job, because the
reports pass between the two steps through the workspace. The trees are measured
concurrently and the wall clock is **not** their sum: it is the slowest tree plus scheduling, so the figure to know is which
tree that is, and it moves — re-measure rather than quoting one here. No tree
declares `Tree.serial` any more; `scripts` did, on a belief about xdist and
subprocesses that was measured down, and the Lambda handler fan-outs were tried with
it and measured faster without. `COVERAGE_CICD_JOBS` is the dial, bounded in the
script by `cpus // 2`, so a 4-CPU runner takes 2 at a time rather than obeying the 4
the Makefile asks for. `--workers` is how to reproduce one tree's share by hand,
since selecting a single tree otherwise hands it the whole machine.

Read against the alternative rather than against the old number: the step this
replaces compared **one** of nine trees and exited 0 over the other eight, so the
~11 minutes it used to cost bought a gate that could not see a loss anywhere outside
`lib/idp_common_pkg`.

The split's cost, stated plainly: the Python environment is built in every job
instead of once, so the pipeline **burns more runner minutes to finish in less
wall-clock time**. Each job installs only what it needs — only `unit_tests` gets
away without Node, and `ui_tests` skips the Python packages — which keeps that bill
down, but it is a real trade.

⚠️ **Trimming a toolchain out of a job is not the free saving it looks like, and
the way to check is to read the suites rather than the `script:` line.**
`package_tests` was first written without Node, on the reasoning that pytest does
not need it, and went red: `scripts/tests/test_pyright_config.py` runs basedpyright
**live** — the probe that confirms `pyrightconfig.json`'s `extraPaths` really
resolve the first-party packages instead of merely looking right — so a suite whose
name says nothing about types reaches an npm package. The fix is to give the job
the tool, not to let the probe skip when it is missing, which is the whole reason
that check is a live probe. `scripts/tests/test_ux_recorder.py` needs Node in the
same job on its own account: it runs the recorder's cursor-overlay JavaScript under
`node`, and fails in CI rather than skipping when `node` is missing.

### The GitHub side runs the same two security gates

The repo is mirrored to GitHub and PRs are merged there, so a GitLab-only gate is
not a gate. `.github/workflows/security-checks.yml` runs `srt_security_review` on
every pull request, and `.github/workflows/dep-audit.yml` runs `dep_audit`, both with
the same commands as their GitLab counterparts; `.github/workflows/developer-tests.yml`
covers lint, typecheck and the unit suites.

`dep_audit` runs on the same triggers on both platforms: nightly on `develop` (on
GitLab, the nightly schedule only, not the weekly variant-probe, region, Terraform
or load-probe ones), on a pull request, merge request or GitLab branch push that
touches a file that can change its verdict, and on demand. That file list — every
`requirements*.txt`, `pyproject.toml`, `uv.lock`, `package.json`,
`package-lock.json`, `.npmrc` and `uv.toml`, the allowlist, the audit's two scripts and its
own CI definition — is a `changes:` list on GitLab and a `paths:` list on GitHub;
`scripts/tests/test_ci_gate_parity.py` asserts the two lists agree and match every
dependency file the manifest generator reads. The audit's verdict also depends on
OSV's advisory database, which changes without a commit, so the trade is
deliberate: a newly published advisory no longer turns unrelated pull requests
red, and it is reported by the nightly run within a day, or by the next change that
touches a dependency file.

This was added after twelve HIGH SRT findings reached `develop` through a GitHub
merge with every visible check green — the SRT and `dep_audit` gates simply never
ran on that change.

⚠️ **A workflow makes a check visible, not blocking.** Both check names have to be
added to the branch-protection rule for `develop` as *required status checks*, or a
PR can still be merged while they are red or pending. **Today they are not**, and
**neither `develop` nor `main` has any branch protection** — `main` being the branch
releases are cut from — so every gate on this page is advisory.

Run `make check-branch-protection` to measure it rather than trust this paragraph.
It parses `.github/workflows/*.yml` for the job names GitHub turns into check
contexts and compares them with the live required-check list, reporting anything
required-but-never-reported (a renamed job) or reported-but-not-required (a new
gate).

GitHub can only require job-level contexts — never individual steps — so the
mapping from gates to contexts is decided by how the jobs are arranged.
Thirteen of the fifteen shared gates live in `developer-tests.yml` (nine jobs), the
SRT scan in `security-checks.yml` (one job), and the dependency audit in the
path-filtered `dep-audit.yml`, whose context can never be required. That is how
fifteen gates produce ten
requireable contexts.

Splitting `developer-tests.yml` into parallel jobs **improved** this. It used
to be one job holding most of the shared gates, which collapsed them
into a single requireable context: they shared one red mark, so a required-check
failure did not say which of them had failed. Each job is now its own context, so a red
mark names the part of the work that broke.

⚠️ **One consequence to act on if branch protection is ever enabled:** requiring
only the lint context is now strictly weaker than requiring the old single job was,
because the test suites are no longer inside it. All ten contexts below have to be
required. `scripts/tests/test_check_branch_protection.py`'s `MUST_BE_REQUIRED`
names all ten for that reason.

| Check context | Workflow / job | Covers |
|---|---|---|
| `Lint, Type Check, and Static Scans` | `developer-tests.yml` / `developer_tests` | `lint-cicd`, `typecheck`, `api-test-static`, first-party dep check, service-role permissions |
| `Unit Tests (idp_common)` | `developer-tests.yml` / `unit_tests` | `test-cicd -C lib/idp_common_pkg`, then `check-coverage-debt --require-tree idp_common` |
| `Coverage (package and Lambda trees)` | `developer-tests.yml` / `coverage_trees` | `coverage-all-cicd` for every tree but `idp_common` and `scripts`, then `check-coverage-debt-cicd` with `--measured-elsewhere idp_common --measured-elsewhere scripts` |
| `Package and Lambda Test Suites` | `developer-tests.yml` / `package_tests` | `test-packages-cicd` |
| `Scripts Coverage (gate suites)` | `developer-tests.yml` / `scripts_coverage` | `coverage-all-cicd --only scripts`, then `check-coverage-debt --require-tree scripts` |
| `UI Unit Tests` | `developer-tests.yml` / `ui_tests` | `npx vitest run` |
| `DMN Engine Build and Tests` | `developer-tests.yml` / `dmn_engine_checks` | `dmn-engine-test` (the workflows DMN engine's Maven build and JUnit suite) |
| `Image Build Smoke` | `developer-tests.yml` / `images_smoke` | `images-smoke` (one arm64 image per recipe built twice with real Docker, uv and Maven; byte-identical `images.json` and unchecked-hash bytecode required) |
| `SRT Security Review` | `security-checks.yml` / `srt_security_review` | `srt-setup`, `srt-scan` |

`rerun-registry-limited-jobs.yml` produces no context on a pull request: it runs
on `workflow_run` when a `Developer Tests` run fails, and reruns the failed jobs
when every failed job is one that pulls from Amazon ECR Public (today only
`Image Build Smoke`) and its log shows one of ECR Public's refusals of an anonymous pull, `Data limit exceeded` or `Rate exceeded`, never from a run's third attempt (#2939, #3039). ECR Public allows an
unauthenticated client 500 GB a month per address, GitHub-hosted runners share
addresses, and a rerun on a new runner is what gets past it; a fork pull request
has no credentials to pull authenticated. `Image Build Smoke` is the job it is for,
because the arm64 Lambda base images exist on ECR Public only.
`DMN Engine Build and Tests` no longer pulls an image at all: it uses Amazon
Corretto 21 from `actions/setup-java` and the runner's Maven. GitLab's runners run
in AWS, where ECR Public transfers are not metered, so it has no counterpart.
`Image Build Smoke` also keeps the ECR Public images in the Actions cache, as
the storage of a local registry the build uses as its `IDP_REGISTRY_MIRRORS`
mirror, so a run that restores an entry pulls none of them from ECR Public. An
entry saved by a pull request is readable by that pull request only; a
`workflow_dispatch` run of `Developer Tests` on `develop` saves one every pull
request to `develop` can restore, and is needed again after each change to
`images/base-images.lock.json`.

Four further contexts must **not** be required, because none of them reports on
every pull request and a required check that does not report sits pending forever
and blocks every merge: `build` (`build-docs.yml`), `Generate Dependency
Manifests` (`generate-dep-manifest.yml`) and `Dependency Audit (SCA)`
(`dep-audit.yml`) have path-filtered `pull_request`
triggers, and `Test Results` is a check run the
`publish-unit-test-result-action` step creates via `check_name:` behind an `if:`.
That last one is not a job at all, so job-level YAML parsing cannot see it; the
checker reads `check_name:` inputs specifically to find it.

The command reads **both** enforcement mechanisms — classic branch protection
(`.../branches/develop/protection`) and rulesets
(`.../rules/branches/develop`) — because a branch can be fully governed by a
ruleset while the classic endpoint reports nothing. It also distinguishes "not
protected" from "cannot see": the classic endpoint needs repository **admin** and
returns 404 without it, so it cross-checks `.../branches/develop`, which carries a
`protected` boolean and is readable with plain `pull` access. As measured in
2026-09, `develop` reports `"protected": false` there and no ruleset rule governs
the branch (the repository's five active rulesets are inherited from the
enterprise: four `target=repository`, one `target=tag`), so the tool reaches a
**verified** "not protected" rather than an ambiguous one. `--json` reports
`protected: null` when even that read fails, which is not the same as `false`.

The command is opt-in and is in neither `lint-cicd` nor `SHARED_GATES`, because
enabling protection needs repository **admin**, which no contributor and no CI token
here has. That is a known, accepted residual rather than open work, and the decision
is recorded in closed
[issue #933](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/933);
cite it as the decision record, not as a pending task.
A `pull`-scoped token is enough to run it, and enough to check one of the six
assertions after protection is enabled: `.../branches/develop` carries a nested
`protection.required_status_checks` object at that scope, so the required-check
comparison is made from it rather than being abandoned as unverifiable.
`administration:read` is what the other five need — required approvals, stale-review
dismissal, the force-push and deletion blocks, and `enforce_admins` — and a run
without it emits a `protection_detail_unreadable` finding saying those five are
unverified rather than verified-good, so such a run still exits non-zero.

It becomes a required, blocking check, run with `--fail-on-skip`, when a repository
**setting** changes — either somebody with repository admin enables protection, or an
organization or enterprise owner publishes a **branch ruleset** targeting these
branches, which needs no repository admin at all. Nothing in the repository can
substitute in the meantime: enforcement is server-side, so a merge taken through
GitHub's own Merge button runs no code from this tree.

**Trigger matrix** — what runs, when:

| Event | fast_checks (parallel jobs) | ai_mr_review² | deployment_validation | integration_tests | ux_test_build / ai_ux_test³ | ai_ux_test_stories⁴ | ux_nightly⁴ | edge_sweep⁵ | integration_marked_tests⁶ |
|-------|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|
| Push to any branch, **no MR** | ✅ | — | — | — | — | — | — | — | — |
| Push to branch with a **Draft** MR → `develop` | ✅ | — (`ai_review_gate` is a blocking ▶️ **manual** job: press it once the MR is ready) | ▶️ **manual** | ▶️ **manual** (button on MR) | — | — | — | — | — |
| Push to branch with a **non-Draft** MR → `develop` | ✅ | ✅ auto, then `ai_review_gate` | ▶️ **manual** | ▶️ **manual** (button on MR) | ✅ auto if `src/ui/` changed | ✅ auto if `CHANGELOG.md` changed | — | — | — |
| Push to **`develop`** | ✅ | — | ▶️ **manual** | ▶️ **manual** | — | — | ▶️ **manual** | — | ▶️ **manual** |
| **Nightly schedule** | ✅ | — | ✅ auto | ✅ auto¹ | — | — | ✅ auto | ✅ auto, with `IDP_EDGE_SWEEP=true` | ✅ auto |
| **Weekly variant-probe schedule** | ✅ | — | ✅ auto | ✅ auto¹, plus the probes | — | — | — | — | — |
| **Weekly region schedule** (eu-central-1, ca-central-1) | ✅ | — | ✅ auto | ✅ auto¹, in that region | — | — | — | — | — |
| **Nightly Terraform schedule** (`IDP_IAC=terraform`) | ✅ | — | ✅ auto | ✅ auto¹, against a Terraform deployment | — | — | — | — | — |
| **Weekly Terraform VPC schedule** (`IDP_IAC=terraform`, `IDP_TERRAFORM_VPC=true`) | ✅ | — | ✅ auto | ✅ auto¹, against a Terraform deployment in the test VPC | — | — | — | — | — |
| **Weekly Terraform-migration schedule** (`IDP_RUN_TERRAFORM_MIGRATION=true`) | ✅ | — | ✅ auto | ✅ auto¹, the migration driver instead of the primary suite | — | — | — | — | — |
| **Weekly Terraform-upgrade schedule** (`IDP_RUN_TERRAFORM_UPGRADE=true`) | ✅ | — | ✅ auto | ✅ auto¹, the upgrade driver instead of the primary suite | — | — | — | — | — |
| **Weekly Terraform no-CloudFormation schedule** (`IDP_RUN_TERRAFORM_NO_CLOUDFORMATION=true`) | ✅ | — | ✅ auto | ✅ auto¹, the no-CloudFormation driver instead of the primary suite | — | — | — | — | — |
| **Weekly CloudFormation-upgrade schedule** (`IDP_RUN_CFN_UPGRADE=true`) | ✅ | — | ✅ auto | ✅ auto¹, the CloudFormation-upgrade driver instead of the primary suite⁷ | — | — | — | — | — |

¹ ⚠️ **THE DEPLOY IS NO LONGER A MERGE GATE.** This is the central trade in the
current pipeline shape and it has to be read before a green MR pipeline is relied
on.

*What it buys.* An MR pipeline is `fast_checks` alone. The deploy used to add
62–113 min to every MR and every push to `develop`, serialized **after** a 45-min
check stage — which is how a merge request pipeline reached 111 minutes and a
`develop` pipeline 160. It also removes the concurrent-deploy load that has
exhausted account quotas in this project before.

*What it costs.* A change that breaks the deploy, or any of the twelve suite steps
or the variant probes, can now **merge** and stay undetected until the next
scheduled run — the next nightly for the primary suite, up to a week for a probe —
by which time other merges may sit on top of it, so the failure does not name the
commit that caused it. There is no required
status check on this repository to fall back on (issue #933), so nothing else
catches it.

*Three consequences, all load-bearing:*

- **Somebody has to watch the nightly result.** A scheduled pipeline nobody reads
  is strictly worse than no pipeline, because it looks like coverage. Three
  channels carry it, and each has a different blind spot:
  - **Slack** — the `integration_tests` job posts the result to the team
    channel, but only on the **scheduled** run. Needs the masked
    `SLACK_WEBHOOK_URL` CI variable; absent, it logs one line and skips.
    Three verdicts, not two: ✅ PASSED, ❌ FAILED, and **⚠️ UNVERIFIED** when the
    monitor handed off before the pipeline reached a terminal state — the job
    exits 0 in that case as well, so a green job is two different claims.

    The post answers three questions and nothing else: did the run pass, if
    not why, and briefly what ran (`scripts/sdlc/slack_compact.py`). `status` is
    one line: the run's label, the verdict, the branch and commit, and how long
    the job took; `job_url` is the link. `summary` is at most four lines, each
    cut at a word, so the post fits by construction and nothing cuts it again:

    ```text
    🧱 NIGHTLY TERRAFORM RUN · ❌ FAILED · develop 6d586f5f · 61 min
    Failed: Step 12 API RBAC — <the cause, in one sentence>
    Ran 18 steps (17 passed) · 12 sweeps · skipped: variant probes
    Teardown: clean
    ```

    - **`Failed:`** names a failed step, probe, sweep or phase, at most two lines
      (a third failure onwards is named on the second line). The cause is the
      first sentence of the failure agent's ROOT CAUSE when the summary has one,
      cut to about 160 characters, and otherwise the failed row's own error.
      Step 12 writes its failing matrix cells into that error
      (`getDocument[Viewer], getDocument[Reviewer] +15 more (17 hard fail of
      1597 checks)`, from `rbac_failure_detail` in `codebuild_deployment.py`).
    - **`Ran`** counts the steps, probes and sweeps (or a weekly driver's
      phases) and names only what was skipped. Nothing that passed is named.
    - **`Teardown:`** says `clean`, `retained for inspection`, `not reached`, or
      what was left behind, with a count of manual-destroy and kept-stack notes.
      A passing run with a clean teardown leaves it out, so its post is the
      status line and the `Ran` line.

    A summary that is neither the consolidated table nor a weekly driver's
    phases (a refused run, or a passing run whose summary was rebuilt from the
    job log, which holds the narrative without the table) gives its status line
    or its first lines. The whole summary, with the model's analysis and fix
    guidance, stays in `deployment_summary.txt` (a job artifact), the S3 summary
    and the failure email. The body the post sent is kept as
    `slack_summary.txt`.

    ⚠️ The four variables are a contract with the Slack workflow, and the
    workflow's message template decides where `commit` and `job_url` appear.
    `status` already carries the commit, so a template that also prints
    `{{commit}}` shows it twice. The template lives in Slack, not in this
    repository; the shape above needs only `{{status}}`, `{{job_url}}` and
    `{{summary}}`.

    ⚠️ A post from `integration_tests` describes the deploy and nothing else.
    `deployment_validation` and `integration_tests` declare `needs: []`, so a red
    `fast_checks` job (lint, a unit test, an advisory published that day) no
    longer skips the deploy: every scheduled run deploys and tests, and the other
    failures are reported beside it. The `nightly_notification` job in the
    `notify` stage reports what the deploy's post cannot see. It runs
    `when: always` on a scheduled pipeline and keys on two artifacts from
    `integration_tests`: `slack_posted.txt`, written only on a *successful* post,
    and `deployment_summary.txt`.
    - **Deploy posted:** it lists the pipeline's other failed blocking jobs and,
      if there are any, posts **❌ OTHER CHECKS FAILED (<jobs>)** with their
      causes. With none it stays quiet, so a green nightly gets one message.
      When the API cannot be read it posts **⚠️ OTHER CHECKS NOT READ**, so the
      deploy's post never stands unchallenged as the run's verdict.
    - **Summary present, post failed:** it sends the compact body the deploy's
      post tried to send (`slack_summary.txt`, or the summary itself when that
      file is absent, the same body built from the summary) as **⚠️ RESULT NOT
      DELIVERED**, with any other failed jobs ahead of it. The compact body is
      never cut: when the two do not fit, the other jobs' causes shrink to their
      names. Only if the module cannot be imported is a raw summary sent, and
      trimmed instead of the other jobs.
    - **No summary:** it posts **❌ NO DEPLOY RESULT**, which says plainly that
      there is no integration test result, or **❌ DEPLOY FAILED WITHOUT A
      SUMMARY** when `integration_tests` itself failed, since a stack may have
      been left standing.

    The causes come from the GitLab API (with `GITLAB_REVIEW_TOKEN`, which
    already reaches every job): the decisive lines of each failed job's log,
    meaning the dep-audit `GATING` block, pytest's `FAILED` lines and tally,
    `make: ***`, or else the end of the script output, at most five lines per
    job, each cut at a word (`slack_compact.shorten`, from the artifact
    `integration_tests` leaves; only where that job left none, as on the
    no-summary post, is a line cut where the limit falls), with the job's own
    link for the rest. Without the token, or if
    the API cannot be read, the no-summary post falls back to the pipeline link
    and says why. The job declares **no `needs`** on purpose (GitLab skips a job
    whose needed job was skipped, which would bring the silence back) and posts
    with `urllib`, because `curl` is not in the job's image. Pinned by
    `scripts/sdlc/tests/test_nightly_notification.py`.

    This was the shape of the 2026-10-14 20:03 run: `package_tests` failed
    because Claude Sonnet 4 reached the end-of-life date AWS published for it and
    the LEGACY expiry alarm in `scripts/tests/test_model_surface_consistency.py`
    fired **with no code change at all**. A dated alarm can turn the nightly red
    on a tree nobody touched, so "the pipeline was silent" must never be
    readable as "nothing happened".
  - **Email** — the *Pipeline status emails* integration sends pipeline failures
    on the default branch to the team distribution list. ⚠️ It fires for **any**
    failed `develop` pipeline, not just the nightly: GitLab cannot filter
    notifications by pipeline source, which is the same limitation the badge has.
  - **The SNS topic** `<pipeline>-failures` carries the agentic root-cause
    analysis (`IDP_FAILURE_AGENT=1`) on a failed deploy, to whatever address the
    `FailureNotificationEmail` stack parameter was set to.

  ⚠️ **None of them is a heartbeat.** All three are failure- or event-driven, so a
  schedule that silently stops firing produces exactly the same silence as a
  month of passing runs. **Build → Pipeline schedules** shows last-run status per
  schedule and is the only view that answers "did it run at all".
- **Click the button before merging anything on the deploy path** —
  `template.yaml`, `publish.py`, `patterns/`, `nested/`, `src/`, `lib/`,
  `config_library/`, `feature-platform/`, `iam-roles/`, `scripts/`. That list is
  still maintained as `.deploy_affecting_changes` in `.gitlab-ci.yml`, but it is
  now **documentation rather than configuration**: it gates nothing, because a
  manual button you click deliberately should always be available. It is the
  definition of "touches the deploy path" to apply by hand.
- **Triage a scheduled failure by bisecting the merges since the last green run**,
  not by reading the pipeline's own commit.

² **`ai_mr_review` is advisory, is not a gate, and does not run on its own.** It
runs Claude Code (via Bedrock) over the MR diff with
`.claude/skills/pr-review/SKILL.md` and posts the review as an MR note; it is
`allow_failure: true`, has `needs: []` so it does not wait for `static_checks`, and
it is deliberately absent from `test_ci_gate_parity.py`'s `SHARED_GATES`, because a
model's opinion must not decide whether code merges. Whether a review *exists* is
what `ai_review_gate` below checks, and that gate fails closed: while the reviewer
is down (a Bedrock outage, an expired token) the MR stays red until the gate job is
retried and the review posts.

**`ai_review_gate` is the gate beside it, and it reads only that a review exists.**
On an MR to `develop` it fails when the pipeline's head commit has no review note
posted by `GITLAB_REVIEW_TOKEN`'s user, and passes when it has one, whatever the
review says: the verdict and the findings stay advisory, and the author decides
which to act on. A withheld review counts, because its note carries the marker. A
marker typed into a comment by anyone else does not. A head with nothing to review
(already merged, or no changed files against the merge base) gets a short "No
changes to review" note carrying the marker, so it passes too.
- **Non-Draft MR:** it runs after `ai_mr_review`. If that review failed, it runs the
  review itself once (`--force`) and checks again.
- **Draft MR:** it is a manual job that does not allow failure, so the pipeline is
  blocked. After marking the MR ready, press it: it reviews the head when no review
  exists, then checks. GitLab starts no pipeline when an MR goes from Draft to
  ready, which is the gap this closes.
- **MR to another branch:** it does not run.

⚠️ **It blocks a merge only once a maintainer turns on "Pipelines must succeed"**
(Settings > Merge requests), and that setting makes every MR job without
`allow_failure: true` blocking. `integration_tests` and `deployment_validation`
stay optional, because their MR rules are manual with `allow_failure: true`. The
check runs the target branch's copy of the reviewer, but an MR pipeline runs the
MR's own `.gitlab-ci.yml`, so the gate holds against forgetting rather than
against an MR that edits this file. It is GitLab-only: on GitHub a check blocks a
merge only when branch protection or a ruleset requires it, and neither `develop`
nor `main` has one.

**The same reviewer also runs on GitHub**, as `ai_pr_review` in
`.github/workflows/ai-pr-review.yml` (`scripts/sdlc/ai_mr_review.py --forge
github`). It is advisory there too, by a different mechanism: GitHub has no
`allow_failure`, so what keeps it advisory is that its status-check context is
pinned in `MUST_STAY_ADVISORY` in
`scripts/tests/test_check_branch_protection.py` and absent from `SHARED_GATES`.
Three differences are worth reading before relying on either side:

| | GitLab | GitHub |
|---|---|---|
| AWS credential | a **Bedrock-only** role, `idp-sdlc-GitLabReview` (`GitLabReviewRole` in `scripts/sdlc/cfn/credential-vendor.yml`), which the job assumes itself from the integration-test session the runner fleet vends it (`--assume-role-from AI_REVIEW_GITLAB_ROLE_ARN`, a masked project variable), before anything else uses AWS; the model process inherits only the review role's credentials | a **Bedrock-only** role, `idp-sdlc-GitHubReview`, assumed via GitHub OIDC (`scripts/sdlc/cfn/github-oidc-review-role.yml`); ARN in the `AI_REVIEW_ROLE_ARN` repository variable |
| Posting token | `GITLAB_REVIEW_TOKEN`, a project access token that has to be provisioned — `CI_JOB_TOKEN` cannot create notes | the built-in `GITHUB_TOKEN` with `pull-requests: write`; nothing to provision |
| Fork contributions | not reviewed — masked variables are absent from a fork pipeline | reviewed by the **hourly `schedule`**, which is triggered by the repository rather than by the contribution and so holds the credentials regardless of origin |

⚠️ **GitHub reads `on: schedule` from the workflow file on the *default* branch,
which is `develop`, and a scheduled run's OIDC token names that branch.** The
review role trusts exactly one branch ref, set by the `DefaultBranch` parameter of
`github-oidc-review-role.yml`, and that parameter takes effect only when the stack
is updated. If the default branch changes and the stack is not redeployed to match,
every scheduled sweep fails at the credential step, so fork coverage is absent
while fork PRs' own runs still show the job as skipped.

⚠️ **It runs automatically, and it costs real money per run.** A 5,400-line MR
measured **$3.42** in CI ($6.12 locally), and reviews are idempotent per head SHA,
so a new push means a new paid review. Three things bound that and all three must
stay. The first is the per-push multiplier and is spelled differently on each
platform: `interruptible: true` on GitLab, `concurrency: cancel-in-progress` on
GitHub — a push mid-review cancels it, so a burst costs about one review rather
than one per push. This is the main protection and it is one line on either side.
The second is that drafts are excluded, so the WIP phase, where pushes are
frequent, is free. The third differs in substance: GitLab has exactly one
triggering rule and **no scheduled sweep**, because a sweep there would apply the
per-push multiplier to the whole open queue; GitHub does run one, bounded to
`--max-mrs 3` per tick, and it is affordable only because the per-head-SHA marker
makes a tick with no new head cost nothing. The unbounded residual on both is
pushes spaced further apart than a review takes (~9 min in CI); if that dominates,
add a cooldown in `ai_mr_review.py` rather than reverting to a manual button.
Pinned by `test_the_automatic_trigger_keeps_its_cost_bounds` and
`test_the_github_trigger_keeps_its_cost_bounds`.

Automatic also means no human is in the loop before a model reads
author-controlled text, which is why the notes below matter.

**Both jobs confirm their role before reviewing.** Each passes
`--require-aws-role`, and the script asks STS which role the job's credentials
belong to and exits 1 on any other.

**On GitLab the job switches to the review role itself.** The project-level
`AWS_CREDS_TARGET_ROLE` (the integration-test role) outranks any job-level
variable of that name, so every job, this one included, starts on
`idp-sdlc-GitLab`. The script's first AWS step is therefore to ask STS who it is
and, when that is not the review role, to call `AssumeRole` on the ARN in
`AI_REVIEW_GITLAB_ROLE_ARN` with those credentials, which `GitLabReviewRole`'s
trust policy allows for the stack's `GitLabRole`. It then replaces the three
credential variables in its own environment and removes every other source an
SDK could fall back on (a profile, the shared files, container and web-identity
credentials, instance metadata), so the model process inherits only the review
role's session. An assume that fails, or an unset variable, exits 1 before any
review runs. The first role's credential values stay registered with the posting
check. A session assumed from another role's session lasts an hour at most, so
before each review the script renews it, from the job's own credentials, when it
would end within that review's timeout plus a margin. A renewal STS refuses stops
the reviews that remain, each listed with the reason, and the job exits 1. The
job's own session is role-chained too and ends an hour after the runner mints it,
so the switch and every renewal first assume `idp-sdlc-GitLab` again from that
session (the self-assume grant the integration-test monitor uses) and sign the
review role's renewal with the new one. A run therefore keeps valid credentials
for as long as it renews at least once an hour. If that assume is refused, the
script prints so and keeps the job's first session, and a run that outlasts it
stops at the next renewal, as it did before. The UX test jobs keep the
integration-test role and its own Bedrock grant. GitHub's OIDC session already is
the review role and takes no assume step.

**Neither job runs the checkout's copy of the reviewer.** Each extracts
`REVIEW_HARNESS_PATHS` (in `ai_mr_review.py`) from the target branch with
`git archive` into a directory outside the checkout, refuses to run if that fails,
and runs it as `python3 -I`, so nothing the MR adds beside those files can be
imported. A change to the reviewer takes effect once merged.

**The session reads only the worktree and loads none of the worktree's agent
configuration.** The argv carries `--restricted` and `--safe-mode`;
`scripts/tests/test_ai_mr_review_session_scope.py` measures both properties on the
pinned CLI against a scripted model on loopback (no Bedrock call), and skips where
no CLI at the pinned version is installed. In CI it runs in GitLab `coverage_trees` and
GitHub `scripts_coverage`, which install the pinned CLI for the failure agent's
probe below; it is not required there, so it skips rather than fails if the CLI is
missing. The measured
cases, with and without the flags, are in the script's docstring. The worktree also
has its `.claude/` directory (apart from the pinned skills), `CLAUDE.local.md` and
`.mcp.json` removed, from the one list `AGENT_CONFIG_LOCATIONS`. `AGENTS.md` is in
that list twice: pinned to the target branch's copy where it has one (the root
`AGENTS.md` is a symlink to `CLAUDE.md`, so its pinned copy is the target branch's
`CLAUDE.md`), and removed where it does not, so an `AGENTS.md` an MR adds is never in
force.

**The CI failure agent's session is scoped the same way.** `failure_agent.py`'s
argv carries the same two flags plus `--strict-mcp-config` and
`--permission-mode manual`, names `Bash` in `--tools` because `--restricted`
removes it otherwise, denies the `Edit`, `Write`, `MultiEdit`, `NotebookEdit`,
`WebSearch`, `WebFetch` and `Task` tools, and denies `git ... --output`,
`git ... --no-index`, `git ... --contents`, and `aws ... --endpoint-url`, `--debug`,
`file://` and `fileb://`.
It runs only on its read-only role (unset or a failed assume skips it), in an
allowlisted environment, and its report is redacted before it is published. Its
CLI pin is kept equal to the review's. `scripts/sdlc/tests/test_failure_agent_session_scope.py`
measures what the argv admits and refuses against a scripted model. GitLab
`coverage_trees` and GitHub `scripts_coverage`, the blocking jobs that run the `scripts`
suites, install the pinned CLI and set `FAILURE_AGENT_REQUIRE_CLI=1`, which makes the
test fail instead of skip when the CLI is missing or is not the pinned version; so a
flag the pinned CLI rejects, or a rule that stops refusing, is a red build. Elsewhere
it skips without the CLI; run that file with `FAILURE_AGENT_CLAUDE_BIN` pointing at a
pinned install before moving the pin, and move the version in those two jobs'
install lines with it (`test_failure_agent.py` asserts they match).

**A review is checked before it is posted.** `posting_refusals` withholds a review
whose text contains a value of one of the job's credential variables, a credential
shape the redactor in `scripts/ux_runner/redact.py` knows, a GitHub token, an AWS
secret-key shape, an internal hostname or identifier as
`scripts/hooks/check_commit_text.py` defines them (apart from the forge's own
host). A withheld review is replaced by a short notice naming the kinds, which
carries the usual marker so the head is not reviewed again; the artifact holds the
same notice, and the job log lists each kind with the line it was found on, never the
text. An accepted review still goes through the redactor, which scrubs an account id
or an address, and through `defuse_resource_markup`, which puts an invisible word
joiner into every `![` and every resource-loading tag opener (`<img`, `<source`,
`<input`, …), code included, so nothing in the comment loads a resource when it is
viewed. The defused text is then checked for that markup again, and a spelling the
defusing missed withholds the review. Markup used to withhold the review outright,
which was the cause of every withheld review on GitHub: reviews quote code and the
review template's own `` `<source>` `` placeholder. To review a head again, run
the GitHub workflow by hand with a PR number and `force` set.

⚠️ **The tool sandbox is enforced by `--permission-mode manual` in the argv, not
by a settings file.** `--allowedTools` is *additive*, so a machine whose
`~/.claude/settings.json` sets `"defaultMode": "bypassPermissions"` grants the
review every tool regardless of the lists. That is not hypothetical: the first
live run executed `make cfn-lint`, several `make check-*` targets and the MR's own
pytest suite on the operator's machine — arbitrary code execution from an MR diff,
beside an AWS credential. `scripts/tests/test_ai_mr_review.py` pins the flag, and
`AI_REVIEW_LIVE_PROBE=1` runs an opt-in probe that measures the refusal.

⚠️ **The model's output is escaped before it is posted, because GitLab executes
quick actions in a note body.** A line whose first non-whitespace character is `/`
— `/approve`, `/merge`, `/close` — is run as a command with the posting token's
permissions, so every line of the review gets a leading backslash (`/` is ASCII
punctuation, so CommonMark renders `\/merge` as `/merge` while the raw line no
longer starts a command). This is the one control that is about the **parent**
rather than the child: the reviewing process holds no credential, and that says
nothing about the process which submits its output holding one. The path needs no
malicious model — the prompt asks the review to quote suspicious text when
reporting an injection attempt. Give the token the least role that can create a
note, so a quick action that did get through could not merge or approve.

It needs a `GITLAB_REVIEW_TOKEN` CI variable (project access token, `api` scope,
**masked and NOT protected** — a protected variable is absent from the MR-branch
pipelines this job runs in) — without it the job prints `SKIPPED:` and exits 0.
Run it by hand with `make ai-mr-review`, `make ai-mr-review-dry MR=<iid>` to see a
review without posting it, or `make ai-mr-review-local MR=<iid>` from a laptop,
which takes the MR head from git over SSH because this instance's REST API sits
behind federated sign-in and a token alone cannot reach it. The unattended
contract is `.claude/skills/pr-review-ci/SKILL.md`.

³ **`ux_test_build` and `ai_ux_test` are advisory, are not gates, and run
automatically.** On a non-Draft MR to `develop` that changes `src/ui/`, the pair tests
the MR's web UI in a confined headless browser against the long-lived review stack
`idp-ux-nightly`, then appends the findings and a narrated video to the `ai_mr_review`
note for the same head. Both jobs are `allow_failure: true`, absent from
`test_ci_gate_parity.py`'s `SHARED_GATES`, and `interruptible`, so a push mid-run
cancels the run. `ai_ux_test` is idempotent per head SHA, and
`resource_group: ux_test_stack` runs one at a time against the shared stack. The entry
point is `scripts/sdlc/ai_ux_test.py`, the unattended contract is
`.claude/skills/ux-test-ci/SKILL.md`, and `scripts/tests/test_ux_test_ci_jobs.py` pins the
two jobs' shape.

**Why two jobs.** Chrome's DevTools port is unauthenticated, so no MR code may run in
the job that drives the browser. `ux_test_build` runs the MR's `npm ci` (with its
lifecycle scripts) and `vite build` (with its config) into `src/ui/build/`, both with
none of the job's secrets in their environment (see the `env -i` item below), and
`ai_ux_test` receives only those static files, which its egress proxy serves at
`http://localhost:3000`. The build job also writes `ui-change.json`, but it is the
job that ran MR code, so `ai_ux_test` classifies the change again from git and
treats that file as diagnostics only.

**What `ai_ux_test` does**, in order:

1. extracts the harness from the target branch with `git archive` into
   `/tmp/ux-harness`, and exits 1 rather than run the checkout's own copy when that
   fails;
2. prechecks in about a minute on a bare `python3`, so a Draft, a test-only change, a
   head that already has its section, a missing UI build or a missing CI variable
   stops here, before the toolchain install;
3. installs the pinned toolchain from `scripts/ux_runner/install.sh`, started inside
   the extracted harness with none of the job's secrets in its environment;
4. checks that its AWS credentials reach the expected account;
5. starts the stdlib egress proxy `scripts/ux_test_proxy.py` as uid `uxproxy`, and
   Chrome for Testing headless as uid `uxbrowser`, with the hardened flags and the
   managed policy, and starts the socket audit of Chrome's uid at the same moment;
6. verifies that the policy is in force and that the browser's traffic reaches the
   proxy, then signs the persona in over DevTools, reads the stack's name, version
   and build from the signed-in sidebar for the video's stack check and the note's
   backend caveat, and checks that the signed-in page's viewport is 1600×1000, all
   before recording starts;
7. starts `scripts/ux_recorder.py`, then runs `claude -p` with the prompt on stdin, in
   its own process group, holding only `chrome-devtools-mcp`'s navigation, input,
   snapshot and screenshot tools, served through the review relay
   `scripts/ux_runner/review_relay.py`, which puts every click, key and edit through
   the first-time-user stories' commit guard before it reaches the browser, and the
   four tools of the recorder's stdio adapter `scripts/ux_recorder_mcp.py` (mark,
   note, pause and resume);
8. stops the recorder, terminates Chrome and only then takes the socket audit's last
   pass, stops the proxy, and, for the review stack alone, renders the narrated mp4
   in a child process of its own (Amazon Polly, voice Ruth, with a private render
   log);
9. appends the UX section, with the uploaded video when there is one, to the
   `ai_mr_review` note for that head SHA (PUT), then replies once in its thread.

**The security design, as the code enforces it.**

- The harness is extracted from the target branch with `git archive` into a fresh
  directory rather than checked out in place, because an in-place checkout leaves
  MR-added files beside the pinned ones and Python resolves imports from the
  script's own directory first. It fails closed, so the MR that adds the UX test
  cannot exercise it: the same trade `ai_mr_review` makes. The fetch names `refs/heads/<target>`, so a tag called like
  the branch cannot stand in for it.
- Modes are set, never inherited. A GitLab Docker executor runs a job at umask
  0000 by default, and Chrome runs as `uxbrowser` with `--no-sandbox`, so a renderer
  bug is code running as that uid. The job sets umask 022 as its first command, and
  `install.sh` and `ai_ux_test.py` set it again themselves; it makes the extracted
  harness and the whole checkout writable by root alone before any of its Python
  runs; and it runs `ai_ux_test.py` with `-B`, so no bytecode is written into the
  pinned harness for root to read back. The egress proxy keeps the build's real
  path from start-up and clears group and other write bits on it, so the browser's
  uid can neither change what is served nor move the site elsewhere.
- No step of either job that runs third-party code inherits the job's secrets, but
  one: `ux_test_build`'s `.node_setup`, described at the end of this item. In
  `ai_ux_test` those steps are apt (with its packages' maintainer scripts) and
  `install.sh` (pip, `npm ci` and the npm packages' own install scripts); in
  `ux_test_build` they are apt, the MR's `npm ci`, which runs every `src/ui`
  dependency's lifecycle scripts, and its `vite build`. All of them run under
  `without_job_secrets`, one definition in `.gitlab-ci.yml` that both jobs include,
  which calls `env -i` with only the search path, the home directory, npm's cache
  location when the runner names one, a locale, the proxy variables and
  `install.sh`'s prefix. An allowlist, because a denylist passes every variable
  nobody named; `CI_REPOSITORY_URL`, for one, carries the job token. `ux_test_build`
  writes the UI env file before its `npm ci` and its build run, from the one
  variable it needs; the file holds no credential, only the stack's UI
  configuration, which the build inlines into the bundle anyway, and its bucket
  names. The wrapper keeps the secrets out of a package script's environment and
  logs, not out of a hostile package's reach: it runs as root beside the job's
  shell, and could read that shell's `/proc/<pid>/environ` and the checkout's
  `.git/config`. In `ux_test_build` nothing checks a dependency beyond the
  lockfile's integrity hashes, which a malicious version the lockfile already
  resolves passes, so that job is given an environment of its own, to which the
  persona's password is not scoped (see **CI variables** below). The exception is
  `ux_test_build`'s `.node_setup`, the anchor every job that builds the UI shares,
  which runs with the job's environment: it unpacks the Node.js release from
  nodejs.org, which nothing checks against a digest, and uses the npm that
  release bundles. What guards against a hostile package in `ai_ux_test` is
  that each download is checked before it is used: `install.sh` checks the Chrome
  for Testing zip and the Node tarball against the sha256 it records for each
  architecture, installs the Python packages with `pip --require-hashes` from the
  digests in `requirements.txt`, which a test pins to `lib/idp_common_pkg/uv.lock`'s,
  and the npm packages from the lockfile's integrity hashes, and apt checks its
  repositories' signatures. npm's upgrade of itself to the pinned version is the
  one download checked only against what the npm registry publishes for it.
  `install.sh` also changes into an empty directory of its own and runs Python
  isolated (`-I`) before any `python3` or `npm`, so nothing at the checkout's root
  can shadow a module or a registry setting.
- The artifact directory `ux-tests` is recreated before the harness writes into it,
  and the harness refuses it, and any artifact file in it, when it is a symlink:
  it sits in the MR's checkout, and the harness writes there as root.
- The egress proxy is Chrome's only network path. It tunnels `CONNECT` only to
  port 443 of the review stack's own hosts, named exactly (its Cognito, SSM, API
  and Function URL hosts, and its buckets by exact name, never by a name prefix,
  on their regional S3 hosts and, in the commercial partition, the global ones the
  backend presigns its file URLs with), plus one static host, and only when every
  address the name resolves to is public or, for an AWS service name, every one is
  a VPC endpoint's private address, which is how an interface endpoint with private
  DNS answers inside its VPC, as the CI runners' SSM endpoint does. Instance
  metadata, loopback, link-local addresses and the DevTools port are refused for
  every name, and every refusal is logged to `refusals.jsonl`,
  a request the proxy cannot parse included. The proxy also bounds how many
  connections are open at once and how long and how large a request head may be,
  so a slow or malformed client cannot hold it. Its working directory is
  `uxproxy`'s, so the harness reads its ready file, refusal log, stats and log
  back the way it reads render's outputs: only as regular files of that uid,
  opened without following a link or waiting on a pipe, and bounded in size. The note's caveats count only what
  the page itself caused to be refused, and say nothing of the rest. The proxy sees
  only a tunnel's host, so Chrome's own background requests are told apart by host,
  against the four hosts Chrome for Testing was measured still calling by itself
  under the flags and the policy (`chrome.BROWSER_BACKGROUND_HOSTS`). A page's own
  request to one of those four is counted as Chrome's too, which is why the list
  holds no host Chrome has stopped calling; a request to any other host is the
  page's. Chrome's requests and the proxy self-test are counted apart in
  `summary.json` (`egress.by_origin`), and `refusals.jsonl` gives every record its
  `origin`.
- The managed policy (`scripts/ux_runner/chrome_policy.json`) and the Chrome flags
  fix that proxy, block `file://`, `chrome://` and `devtools://`, and turn off
  DNS-over-HTTPS, QUIC, WebRTC's non-proxied UDP, downloads, extensions, sync,
  browser sign-in, component updates, password leak checks, the default search
  provider and other background traffic. Four background requests still come
  whatever they say (the Google account list, the GCM check-in, a component update
  check and the spell-check dictionary), and the proxy refuses them. `chrome://`
  matters because `chrome-devtools-mcp`'s own navigation allows `chrome://inspect`,
  whose network-target discovery opens sockets outside the proxy. The run refuses to
  start when the installed policy differs from the committed one.
- Chrome runs as `uxbrowser` and the proxy as `uxproxy`, and a socket audit reads
  `/proc/net` for every socket of Chrome's uid for the whole of Chrome's life: it
  starts as Chrome is launched, so the sign-in on the MR's own login page is inside
  it, and its last pass runs after Chrome has been terminated, which happens as soon
  as the recorder stops, so render and the post never run beside a live signed-in
  page. Terminating Chrome kills its process group and then every process its uid
  still runs, so one that left the group with `setsid` cannot outlive the audit
  either. That second kill waits up to five seconds for the uid's processes to exit
  by themselves first, because Chrome's own two crashpad handlers sit outside its
  process group too and, on a busy runner, are still exiting when the termination
  returns. The audit reads the TCP, UDP, UDP-Lite, ping and raw tables, and an
  unconnected socket counts as harmless only when it is bound to loopback. Nothing
  is posted when Chrome held any other socket, when a process of its uid that had
  left its process group was still running once that wait was over, or when the
  audit was unavailable, which includes an audit in which no pass saw a single
  socket of Chrome's uid.
- The proxy confines Chrome as configured, not a subverted one: a renderer the MR's
  page compromises runs as `uxbrowser` and can open sockets of its own to anything
  the job container can reach, which the proxy never sees and the audit only
  samples. And DevTools and the proxy are loopback-only because each job has a
  network namespace of its own; a runner that runs jobs with host networking shares
  that loopback with every job on the host.
- The persona is signed in over DevTools before the recorder starts, so its password
  reaches neither the model nor the recording.
- `claude` runs with `--tools ''` (no built-in tools), `--allowedTools` naming only
  the browser and recorder tools, `--permission-mode manual`, `--strict-mcp-config`
  and `--bare`. Its MCP servers start under `env -i`, and its own environment is
  built from an allowlist that never holds `GITLAB_REVIEW_TOKEN` or the personas.
- The shared stack is kept from the model's writes by a commit guard as well as by
  the contract. `claude`'s browser server is the review relay, not
  `chrome-devtools-mcp` itself: it starts the pinned `chrome-devtools-mcp` as the
  first-time-user stories' relay does, serves only the browser tools the session is
  granted, and judges every call with the stories' own guard
  (`story_relay.CommitGuard`) before forwarding it. A click on a control whose name
  commits (Save, Delete, Skip, Claim, Process Changes and the rest of
  `story_relay.COMMIT_VERBS`), a key that presses one, accepting a confirm or a
  prompt, and any edit or key but Tab and Escape on a page whose editor saves its own
  edits are refused and never sent, so Process Changes on an unassigned review-queue
  item, which claims and finishes it with no confirmation, cannot consume a shared
  fixture. On such a page Edit Page Grouping is refused too
  (`story_relay.CLAIM_FIRST_CONTROLS`), because opening the grouping board claims an
  unassigned item before the board opens. The model is told the step would change the shared stack, the run goes on,
  and each refusal is listed in `refusals.jsonl` with `origin` `guard` after the
  proxy's records, and counted in `summary.json` (`guard`). The guard is the one
  `scripts/tests/test_ux_story_relay.py` closes over every mutation the web UI
  declares (`MUTATION_CONTROLS`), so a control added to the UI is checked once, for
  both, and that suite also finds every call in `src/ui/src` that claims an item and
  fails on one not mapped to the controls that reach it (`CLAIM_CALL_SITES`), a
  callback such as the grouping board's `beforeOpen` included.
  `scripts/tests/test_ux_review_relay.py` and `scripts/tests/test_ai_ux_test.py`
  replay the Process Changes click through the relay and the orchestrator. It judges
  names and the page, not what a handler sends, so a control that commits under a
  name it has no verb for still gets through, and which control reaches a claim call
  is written by hand rather than derived. Everything the guard lets through is forwarded as the model sent it and
  answered with `chrome-devtools-mcp`'s own answer.
- None of the granted browser tools runs script in the page. Denying
  `evaluate_script` by name is not enough for that, because by default
  `navigate_page` also takes an `initScript` and follows `javascript:` and `data:`
  URLs; `chrome-devtools-mcp` runs with `--javascriptEvaluation=false`, which
  removes the parameter and refuses those URLs.
- `claude` gets a self-assumed AWS session whose policy allows only Bedrock model
  invocation, and render one that allows only `polly:SynthesizeSpeech`, each minted
  when it is needed. When `claude`'s assume is refused, `claude` uses the job's own
  credentials instead, which a `WARNING:` line says before the session starts; when
  render's is refused, render gets no credential at all and the video has no
  narration. `summary.json` records it per consumer, for example
  `credential_scope: {"claude": "ambient", "render": "unavailable"}`. A local run
  on an SSO permission-set role or IAM-user keys cannot re-assume itself, so there
  `claude` runs on the developer's own session and the video is unnarrated.
- Render runs as a child process of its own (`ux_recorder.py render` under
  `python3 -I`, in its own process group) and as a uid of its own, `uxrender`,
  whose environment is the recorder's few variables, the region and that one
  session. So the code that decodes the page's frames and speaks the narration is
  handed neither the token, the personas nor the job's credentials, and cannot read
  them from the orchestrator's `/proc/<pid>/environ` either, which `claude` and its
  MCP servers, running as root, could; what keeps those from the model is that it
  holds no tool that reads a file. The session directory is `uxrender`'s while
  render runs, so the orchestrator reads its outputs back, the mp4 and the
  chapter list, only as regular files of that uid directly in the directory,
  opened without following a link, never blocking on a pipe and bounded in size;
  anything else under those names is refused unread, and fails the run. Every
  mark's spoken line and label is redacted before render speaks, captions or lists
  it. The frames are uploaded as recorded: they show the review stack's shipped
  example data, and in the top bar the long-lived persona's display name once the
  page has loaded it, with its sign-in address before that on a full page load.
- A video is made of the review stack and of no other, because its frames are not
  redacted, and that is enforced in `scripts/sdlc/ai_ux_test.py`, not left to the
  default `--stack`, by `review_stack_problem` in `scripts/ux_runner/session.py`,
  the one check the first-time-user stories call too. It checks three statements of
  which stack the run is using, and all three must name `idp-ux-nightly`: `--stack`;
  the settings parameter `UX_TEST_UI_ENV` names, which must be exactly
  `idp-ux-nightly-Settings`, as `template.yaml` names it, so a lookalike stack whose
  buckets pass the egress rules' name-prefix check still fails; and the stack name
  the signed-in sidebar shows, which the UI reads from that parameter with the
  persona's own Cognito credentials, whose role can read no other stack's, so a
  `UX_TEST_UI_ENV` that pairs the review stack's parameter with another stack's
  pools leaves the page with no stack name to show. It is decided once the persona
  is signed in, before the recorder starts, and `_Run._video` applies it before
  anything is rendered. Against any other stack the findings are posted with a line
  saying the video was withheld, no mp4 is rendered, so none is uploaded or kept in
  the job's artifacts, and `summary.json` records `stack.review_stack` and
  `recording.video_withheld`. The review stack's own page fails the third check when
  it does not show the stack's name, as when an MR changes the sidebar's stack item
  or the settings arrive after the page is read; that run loses its video too, and
  its line says the stack could not be confirmed as the review stack. A
  `UX_TEST_UI_ENV` holding another stack's whole output rarely gets that far: unless
  that stack's name starts with `idp-ux-nightly-`, its buckets fail the egress rules
  in the precheck, and no session runs at all. The page is the MR's own code, so its
  answer can only withhold a video; and the stack is known by its name rather than
  its account or its region: nothing in `UX_TEST_UI_ENV` names an account, and
  nothing records which region the review stack is in, so a stack called
  `idp-ux-nightly` in another account, or in another region of the same one, would
  satisfy all three. The one way to a video of another stack is
  `--dev-video-any-stack`, a developer's opt-in for a local dry run: it forces
  `--dry-run`, the harness refuses it wherever `CI` or `GITLAB_CI` is set (and
  `scripts/ux_runner/run_in_docker.py` forwards both into its review container, so
  that holds for `make ai-ux-test-local` on a CI host too), and
  `scripts/tests/test_ux_test_ci_jobs.py` fails if either CI configuration passes
  it, in its own spelling or any abbreviation the parser accepts.
- The prompt goes on stdin, never into argv, and every process runs in its own
  process group, killed on a timeout and on a job cancel. Of what `claude`, render
  and the recorder's subcommands print, the harness keeps each stream only up to a
  fixed bound (`processes.MAX_OUTPUT_BYTES`) and reads and drops the rest, so a
  child that floods its output fills neither the harness's memory nor, through
  render's private log, the job's disk. git is read the same way in the precheck,
  where the MR decides how much it prints: the `src/ui` diff is kept up to the
  prompt's budget and only counted past it, and any other git command that prints
  more than `ui_change.MAX_OUTPUT_BYTES` is refused.

**Posting.** It edits only notes authored by the token's own user, which `GET /user`
identifies, so a marker somebody else pastes neither suppresses a run nor gets
edited. It appends to the `ai_mr_review` note for the same full head SHA and replies
once in that note's thread. When no such note appears within 10 minutes, it posts a
standalone note instead. The model's text reaches the note only as the fields of its
JSON block, sanitised and bounded, so that it carries no mention, HTML, image, link,
URL, math command, or issue, MR, epic, label, milestone, snippet, iteration or
Jira-style reference that GitLab would act on, however it is spelled; a bare commit
SHA is the one reference left as written. The section is redacted once more before
it is posted, and that pass writes no link either. Every body is defused of quick
actions. Within the token's own notes a marker
counts only where the code review or this job writes one, so a marker the code
review quotes from the MR neither picks the note nor marks a head as tested. An
upload GitLab refuses or fails costs the section its video and nothing else: the
findings are still posted, the note says the mp4 is in the job artifacts, and
`summary.json` records why under `note.upload_error`.

**Uploads accumulate.** When a newer head's section lands, the older note's video
line is replaced by a superseded line, and the upload itself is **not** deleted:
`GITLAB_REVIEW_TOKEN` keeps the least role that can create a note, deleting an upload
needs Maintainer, and the variable is unprotected and visible to every MR pipeline.
So each superseded mp4, tens of MB, stays reachable by its URL until somebody removes
it by hand. The section's marker records `upload=<id>` for a later, separately
authorised deletion change.

**CI variables.** All four are masked and **not** protected, because a protected
variable is absent from MR pipelines. Each variable only the UX jobs read is scoped
to the environments of the jobs that read it, so the persona's password reaches only
the jobs that drive the browser, `ai_ux_test` and the first-time-user story jobs⁴,
and `ux_test_build`, which runs the MR's `npm ci`, holds only the UI environment.
Each of the two jobs declares an environment of its own with `action: prepare`:
`ai_ux_test` declares `ux-review`, `ux_test_build` declares `ux-review-build`. The
story jobs that drive the browser, `ai_ux_test_stories` and
`ai_ux_test_stories_nightly`, read what `ai_ux_test` reads and declare `ux-review`
too, and no other job declares either. GitLab gives a job
the variables whose scope matches its environment, creates the environment by name
the first time a pipeline holds such a job, and creates no deployment for a
`prepare` job. Without the variables both jobs print `SKIPPED:` and exit 0.

| Variable | Environment scope | What it holds |
|---|---|---|
| `UX_TEST_UI_ENV` | `ux-review` and `ux-review-build`, one copy at each, with the same value | base64 of the review stack's `WebUITestEnvFile` output, plus an optional `UX_TEST_BUCKETS=` line of its exact bucket names; the build is made against it, the egress rules come from it, and unless its `VITE_SETTINGS_PARAMETER` is `idp-ux-nightly-Settings` no video is rendered |
| `UX_TEST_PERSONAS` | `ux-review` | base64 of `{"<group>": {"username": …, "password": …}}`, from `scripts/ux_test_session.py setup idp-ux-nightly --group Admin --long-lived` |
| `UX_TEST_AWS_ACCOUNT_ID` | `ux-review` | the account the job's credentials must reach; only ever printed as its last four digits. Not a credential, and scoped so that nothing else reads it |
| `GITLAB_REVIEW_TOKEN` | All (`*`) | shared with `ai_mr_review`, which declares no environment, and read by `nightly_notification` for the failed jobs' logs and by `edge_sweep` for the earlier sweeps' state⁵: a project access token with the least role that can create a note and read job logs |

⚠️ **What an unscoped variable exposes.** A variable at the default scope, All (`*`),
reaches every job of every pipeline in the project, and an MR pipeline holds other
jobs that run `npm ci` in `src/ui` with their whole environment: `static_checks`,
`coverage_trees`, `package_tests` and `ui_tests`. An unscoped `UX_TEST_PERSONAS`
therefore puts the persona's password in front of every lifecycle script of every UI
dependency in each of them, on every MR, which no wrapper in the two UX jobs can do
anything about. A job's own `variables:` cannot take it away either, because project
variables outrank `.gitlab-ci.yml`, so the environment scope is the control. No
`rules:` entry may read a scoped variable: GitLab can leave it undefined while it
evaluates `rules` at pipeline creation.

**Setting them up**, as a Maintainer:

1. Create the two environments first: in **Operate → Environments**, create one
   named `ux-review` and one named `ux-review-build`, each with no URL. The scope
   list in the variable form offers only environments that already exist, and a
   pipeline creates these two only once it holds one of the UX jobs.
2. In **Settings → CI/CD → Variables**, add or edit each variable with
   **Visibility** Masked and **Protect variable** cleared, choosing its
   **Environment scope** from that list by its exact name:
   - `UX_TEST_PERSONAS` at `ux-review`;
   - `UX_TEST_AWS_ACCOUNT_ID` at `ux-review`;
   - `UX_TEST_UI_ENV` twice, with the same value, at `ux-review` and at
     `ux-review-build`.

   Never scope them by a wildcard: `ux-review*` also matches `ux-review-build`, and
   would hand the persona's password to the job that runs the MR's `npm ci`.
3. Check the list: `UX_TEST_PERSONAS` and `UX_TEST_AWS_ACCOUNT_ID` once each, at
   `ux-review`; `UX_TEST_UI_ENV` twice, at those two scopes; and none of the three
   left at **All (default)**. GitLab keeps a key once per scope, so an unscoped copy
   beside a scoped one still reaches every job whatever the scoped one says: delete
   it.
4. Leave `GITLAB_REVIEW_TOKEN` at **All (default)**. `nightly_notification` reads
   the failed jobs' logs with it, which needs a role that can read job logs
   (Reporter); with less, the nightly post falls back to the pipeline link and the
   job log says `⚠️ Could not read the failed jobs`.
5. If `UX_TEST_PERSONAS` was ever saved at **All (default)**, or at any scope
   `ux-review-build` matches, its password has been in a job that runs the MR's
   code: rotate it with
   `scripts/ux_test_session.py setup idp-ux-nightly --group Admin --long-lived --rotate`
   and store the new value as in step 2.
6. Confirm it on the first non-Draft MR to `develop` that changes `src/ui/`:
   `ux_test_build` does not print `SKIPPED: UX_TEST_UI_ENV is not set`,
   `ai_ux_test`'s precheck names no unset `UX_TEST_*` variable, and **Operate →
   Environments** shows no deployment to either environment.

⚠️ **The residual.** The scopes keep the persona's password in the jobs that drive
the browser, and so out of `ux_test_build`, the UX job that runs the MR's code. They
do nothing
for what reaches every job: `GITLAB_REVIEW_TOKEN`, at the default scope, and the
job's AWS role session, which the runner fleet's credential vendor mints for a job
before it starts, with nothing in `.gitlab-ci.yml` asking for it, so that nothing
there can withhold it from `ux_test_build` either. In that job
`without_job_secrets` keeps both out of a package script's environment and logs,
and a package that goes looking can still read them from the job shell's
`/proc/<pid>/environ`. An author with push access can also rewrite the jobs
themselves, and declare `ux-review` on any job, since an MR pipeline runs the MR's
own `.gitlab-ci.yml`, so pinning the harness protects against edits to the harness
files and nothing more. The persona is a reviewer of shipped example data on a CI
stack, not an operator account, and a fork's pipeline gets none of this project's
variables unless a member of the project runs it here, which is the bound
`ai_mr_review` relies on as well.

**Cost and time caps.** A $10 model budget and 150 turns per session, a 25-minute
session inside a 60-minute job, and at most 3 flows: the change itself, plus up to
two catalogue flows chosen by their `paths:` in `scripts/ux_flows.yaml`.

**The Chrome for Testing pin.** `install.sh` pins Chrome for Testing by version and
by the digest of each platform's zip, and `dep_audit` reads the UX toolchain's npm
lockfile and its Python pins but not Chrome, so nothing prompts a bump and the
browser the MR's code runs in gets no security fix until somebody moves the pin.
Move it, as the comment above `CFT_VERSION` describes, whenever a Chrome Stable
release fixes a High or Critical security bug, and at least once a month.

**The review stack `idp-ux-nightly`, and its nightly update.**

- The scheduled integration build updates the stack in place, on its own thread
  beside the suite, only when `ci_run_options.json` says the run is the schedule on
  `develop`, so never from the MR or `develop` manual buttons.
  `scripts/sdlc/integration_test_deployment.py` writes that file at the root of the
  deployment zip.
- It refreshes the `idp-ux-nightly-iam` pre-stack's template first, because
  `create_iam_resources` is create-only and the stack's service role would otherwise
  never gain later permissions.
- The result is a 🌙 row in the end-of-run summary. It is warn-only and never changes
  the verdict. `IDP_UX_NIGHTLY_UPDATE` set to `false` (or `0`, `no`, `off`, or an
  empty value) in the build's environment turns the update off. The `app-sdlc` CodeBuild project is CloudFormation-managed, so a value
  set on the project by hand takes effect at once but is lost the next time
  `scripts/sdlc/cfn/codepipeline-s3.yml` updates its environment; to keep it off,
  declare it among that project's `EnvironmentVariables` in the template.
- Deploy and update the stack through its own `idp-ux-nightly-iam` pre-stack and
  boundary, or the shared `idp-cicd-shared-PermissionsBoundary`, never through a
  run's; keep any custom configuration outside an `idp-*` bucket; keep its
  CloudFront distribution enabled; and give any stack deployed beside it, such as a
  feature extension or a private network's endpoints stack, a name that does not
  start `idp-`, because the stack sweep spares `idp-ux-nightly` and
  `idp-ux-nightly-iam` and no other stack. Why each of those matters, and how the
  Step 0 sweeps leave the stack standing, is under
  [Startup reapers](#startup-reapers-converge-leaks-from-interrupted-prior-runs).

**The Polly grant.** `polly:SynthesizeSpeech` is granted to the GitLab CI role in
`scripts/sdlc/cfn/credential-vendor.yml`. Like the Bedrock grant, it reaches the live
role only through a manual stack update; until then the video is rendered without
narration and `summary.json` records `narration: unavailable (AccessDenied)`.

**Local runs.** `make ai-ux-test-local MR=<iid>` runs the same test in Docker as a dry
run, and `make ai-ux-browser` starts only the confined browser, with DevTools on
`127.0.0.1:9222`. Against a stack of your own (`STACK=<name>`) the dry run writes
the section and no video, unless you add `EXTRA_ARGS=--dev-video-any-stack`, whose
video shows that stack's screens unredacted under the gitignored `scratch/`; see
[docs/testing.md](../../../docs/testing.md#the-ux-review-and-recording-it).

⁴ **`ai_ux_test_stories`, `ai_ux_test_stories_nightly` and
`ai_ux_test_stories_digest` are advisory and are not gates.** They run the
first-time-user stories of `scripts/ux_stories.toml`: a model that knows the product
only through its published documentation attempts one intent-only story as one
persona, in the same confined headless browser, egress proxy and socket audit as
`ai_ux_test`, and the verdict is computed from the journal of its tool calls against
the persona's expectation, never from its prose. All three are `allow_failure: true`
and absent from `test_ci_gate_parity.py`'s `SHARED_GATES`. The entry point is
`scripts/sdlc/ai_ux_test_stories.py`, the unattended contract is
`.claude/skills/ux-test-stories-ci/SKILL.md`, the operator procedure is
`.claude/skills/ux-test-stories/SKILL.md`, and
`scripts/tests/test_ux_test_stories_ci_jobs.py` pins the jobs' shape.

- **On a merge request.** `ai_ux_test_stories` runs in `ux_review` on a non-Draft MR
  to `develop` that changes `CHANGELOG.md`. Its precheck, on a bare `python3` before
  any install, scores every story against the CHANGELOG entries the MR adds, and stops
  when none is selected or nothing user-visible changed, which is where most such MRs
  end. Otherwise it runs at most `mr_stories` stories and `mr_flows` flows (`[runs]`
  in the catalogue), against the MR's UI build from `ux_test_build` when the MR
  changes `src/ui`, or else against the deployed UI with the MR head's docs, read from
  git objects. It replies once in the `ai_mr_review` note's thread and never edits that
  note, so it needs no `resource_group` and runs alongside `ai_ux_test`. An MR gets at
  most `mr_runs` story runs, then one reply saying so. A run counts once its precheck
  goes ahead, posted or not: the precheck reads the start of each earlier story job's
  log on the MR, which is kept when a newer push cancels a job or it times out.
- **At night.** `ux_nightly` comes after `notify`, so it neither delays
  `nightly_notification` nor feeds it. `ai_ux_test_stories_nightly` runs the nightly
  set, the catalogue's `p0` tier, in parallel shards, each with a dollar cap of its
  own and a time gate that starts a flow only when it can finish. A shard's cap is
  derived from what it planned: its flow count times `flow_usd`, plus one
  `extended_flow_usd` re-run (`stories.job_budget_usd`), under the catalogue's
  `job_usd`, which is only a ceiling no planned shard reaches. The shards record
  their caps and the digest reports the night's spend against their sum. With
  the catalogue as it stands that sum is a cap of $134 on a `p0` night (20 flows
  over 9 shards) and $314 on the weekly full-set night (65 flows), against $70
  under the flat cap; these are ceilings, and a night spends what its flows use.
- **The weekly full set.** On the UTC weekday `UX_TEST_STORIES_FULL_SET_WEEKDAY`
  names (`sat` in the job; set it empty on the schedule to turn it off), read from
  the pipeline's creation time so every shard agrees, the same job runs every tier,
  `p0` and `p1`, against the same review stack and into the same digest. That
  night's shards keep to `full_set_deadline_minutes` instead of `deadline_minutes`,
  which is why the job's timeout is 120 minutes and why it has more shards than a
  `p0` night needs; on a `p0` night the flows spread over every shard, fewer to each.
  `scripts/tests/test_ux_test_stories_ci_jobs.py` recomputes the shard count both
  sets need from the catalogue. ⚠️ A flow that runs only on that night is observed
  once a week, and the digest needs more prior observations than the nights it
  reads hold, so its result is listed every week but it is never reported as a
  regression; read the weekly digest's per-flow lines for the `p1` stories.
- **The digest.** `ai_ux_test_stories_digest` merges the shards
  and writes `digest.md` and `digest.json`. In the scheduled pipeline it also compares
  the night with earlier scheduled nights, read with `GITLAB_REVIEW_TOKEN` by GET
  requests alone, and with `UX_TEST_STORIES_SLACK_WEBHOOK_URL` set posts the night to
  Slack; a manual run compares nothing and says so. It runs no model and no browser. A
  night is compared only when the review stack's row says it was updated or already up
  to date and every socket audit was clean. The shards read that row from the
  integration build's `codebuild_logs.txt`, in the consolidated summary the build
  prints near the end of its log: within the log's last MiB, under the last such
  header before the `🤖 Generating deployment summary with Bedrock...` line, so the
  model's narrative after it is never read. Not from `deployment_summary.txt`, which
  keeps only the log from that line on whenever `integration_tests` cannot fetch the
  build's summary from S3. A bad result is a regression once a second attempt confirms
  it; when that confirming re-run did not fit in a shard's budget or time, the result
  is still listed, marked unconfirmed in `digest.md` and on Slack. An `offered` result
  that is unproven, where every attempt judged `offered` was a `not_offered` persona
  reporting a `commit_point` story done with nothing pressed, is re-run like any bad
  result and never counted as a regression: `digest.md` lists it under **Offered
  (unproven)**, so on its own it cannot make the night's status `❌`. A re-run that
  disagreed makes it unstable instead, in `digest.md` and on Slack alike.
- **The Slack post.** It reads like the integration build's own: `status` is one line,
  `🧭 UX STORIES · ` and then the night's outcome from its stories (`✅ 13 of 13 passed`, `❌ 2 regressions` for confirmed
  regressions only, `⚠️ harness problem` for a harness error or an unclean audit, `⚠️ 11
  of 13 passed` when a flow did not pass and none is a confirmed regression, `⏭️ not
  run`). Once no night has been compared for four nights in a row, tonight included and
  a night with no readable digest counted as not compared, the tally says so instead of
  carrying a ✅: `⚠️ 13 of 13 passed, not compared for 4 nights`. A regression or a
  harness problem still comes first. And `summary` names develop's commit and the review
  stack's version, then lists each flow that did not pass under its catalogue title and
  persona with one icon per outcome: confirmed regressions first, then the others, each
  saying why, then the offered (unproven) ones, marked ❔. The passes are one count,
  `✅ 11 passed`, given only beside a failure, since on a night with none the status
  already counts them. `digest.md` lists the flows that did not pass and every flow's
  steps, and, under **Permission checks that held**, each permission check that passed
  (one whose re-run disagreed is listed under Unstable instead), with whom the task was
  kept from and the `docs/rbac.md` row it was held to; Slack carries only their count. A night that could
  not be compared says why in words on a line of its own, and keeps its ✅ when every
  story passed and the run of uncompared nights is shorter than four. It closes with
  what tonight was compared with, how many offered (unproven) results it left out of the
  regressions, the night's hesitations and dead ends, and its spend against the night's
  cap, one line each with no blank lines. The summary is plain text, because the
  workflow shows Slack's `<url|label>`, `*` and backticks as typed, and stays within
  2,000 characters by cutting the failure list to "and N more did not pass".
  Every value is a closed one, a count, fixed text or a catalogue title reduced to
  letters, digits and plain punctuation, so nothing in it can mention a channel or carry
  a link but the job's own `job_url`.
- **Artifacts.** The MR job keeps `ux-test-stories/`, each nightly shard
  `ux-test-stories/shard-<i>/` and the digest `ux-test-stories-digest/`. Each holds
  `report.html`, the run as one page to open in a browser once downloaded: every
  value escaped, no script and no network request. The digest's covers every
  shard's flows; their screens and videos stay in each shard's artifacts, beside
  that shard's own `report.html`.
- **Switches.** `UX_TEST_STORIES` set to `mr` keeps only the MR job and `nightly`
  keeps only the nightly pair; `off`, or any other value, stops all three, so a
  mistyped `off` still stops them. A manual pipeline on `develop` with
  `UX_TEST_STORIES_RUN=all` runs the nightly pair. A push to `develop` offers the
  nightly pair as a manual button.

**What the story jobs add to `ai_ux_test`'s security design**, which the MR job and
the nightly shards share through the `&ux_confined_setup` anchor:
- the story server, `scripts/ux_story_mcp.py`, is the only MCP server the model sees:
  it starts the pinned `chrome-devtools-mcp` itself, serves only the browser tools the
  STORY profile grants, strips every file-writing argument, reports no roots to it,
  and counts actions against a step budget;
- no MR-authored text reaches the prompt: the CHANGELOG delta only selects stories,
  and the stories come from the catalogue in the pinned harness;
- the precheck refuses to run when the job's `UX_HARNESS` or `UX_ENTRY` differs from
  the entry's own `HARNESS_PATHS` and path, so a project or pipeline variable cannot
  change what the harness pins;
- the digest, which runs no model and no browser and installs nothing, takes that
  anchor's umask, harness extraction and fresh output directory word for word, and
  before `--digest` runs the entry's own `paths.harness_pin_problem` from the
  extracted harness, so its pin fails closed as the precheck's does;
- verdicts come only from the journal, whose structure the harness writes and whose
  strings are bounded and untrusted, and every reply is composed from structured
  fields.

**CI variables.** The story jobs read `ai_ux_test`'s four and three of their own. The
MR job and the shards declare `ai_ux_test`'s environment, `ux-review`, with
`action: prepare`, which is what hands them the copies of `UX_TEST_UI_ENV`,
`UX_TEST_PERSONAS` and `UX_TEST_AWS_ACCOUNT_ID` stored at that scope³; the digest
declares only `ux-stories-digest`, so it holds none of the three. A run job without
one it needs stops at its precheck with `SKIPPED:` and exits 0, and the digest
without `GITLAB_REVIEW_TOKEN` still writes the night's digest and compares nothing.

| Variable | Read by | What it holds |
|---|---|---|
| `UX_TEST_STORIES` | the three jobs' rules | unset or empty runs all three; `mr` only the MR job; `nightly` only the nightly pair; any other value, `off` among them, none. Keep it at environment scope All (`*`): GitLab can leave an environment-scoped variable undefined while it evaluates `rules`, so a scoped `off` can read as unset and stop nothing |
| `UX_TEST_STORIES_RUN` | the nightly pair's rules | `all`, on a pipeline run by hand for `develop`, runs the nightly pair. At All (`*`) scope, for the same reason |
| `UX_TEST_STORIES_SLACK_WEBHOOK_URL` | the digest, on the schedule | optional and masked: a Slack Workflow Builder webhook of its own for the night's summary, which is a bearer credential. Its workflow declares four Text variables, `status`, `commit`, `job_url` and `summary`, and puts `{{job_url}}` on a line of its own. Set it at environment scope `ux-stories-digest`, which only the digest declares, so no other job receives it, and protect that environment where `develop` is a protected branch. The digest never posts through `SLACK_WEBHOOK_URL`: that variable reaches every job, so a test running the digest in a scheduled pipeline would post through it, and its workflow's message names the integration deploy |
| `UX_TEST_UI_ENV` | the MR job and the shards | `ai_ux_test`'s, plus a `UX_TEST_WEB_URL=<the stack's ApplicationWebURL>` line, which every run against the deployed UI needs (an MR that changes the docs but not `src/ui`, and every nightly flow), because nothing else in the variable names the web host |
| `UX_TEST_PERSONAS` | the MR job and the shards | `ai_ux_test`'s, with an entry for each Cognito group the stories sign in as, and one for each persona that names its own `credentials` (the profile-limited Annotator's `Annotator-scoped`, the profile-limited Reviewer's `Reviewer-scoped`, and `Admin-revealer`, an Admin also in the `PiiRevealer` capability group); a flow whose entry is missing is not run |
| `UX_TEST_AWS_ACCOUNT_ID` | the MR job and the shards | `ai_ux_test`'s |
| `GITLAB_REVIEW_TOKEN` | the MR job and the digest | `ai_ux_test`'s: the MR job reads the MR and its notes and replies; the scheduled digest only reads `develop`'s earlier scheduled pipelines and each one's `digest.json` |

**Local runs.** `make ai-ux-test-stories-local MR=<iid>` runs what the MR job would
run, in Docker, as a dry run; see
[docs/testing.md](../../../docs/testing.md#first-time-user-stories).

⁵ **`edge_sweep` is advisory, is not a gate, and is off until it is turned on.**
It runs `scripts/sdlc/edge_sweep.py`, which uses the cross-feature integration map,
`scripts/tests/feature_edges.yaml`, to look for drift between merges. The map's gate,
`scripts/tests/test_feature_edges.py`, keeps the map current; the sweep reads it.
The job is `allow_failure: true`, absent from `test_ci_gate_parity.py`'s
`SHARED_GATES`, and files no issue and posts no comment: its output is the job's
artifact, `edge-sweep/`, and on the schedule a Slack post summarising it.

- **Selection is deterministic.** The range runs from the head the last scheduled
  sweep recorded as covered, read from that job's `edge-sweep/state.json` with
  `GITLAB_REVIEW_TOKEN` by GET requests, to the pipeline's head. Without a usable
  record (no token, no earlier sweep, a head that is not an ancestor or is more than
  a week old) it is the last 24 hours of `develop`'s first-parent history, and the
  report says which. An edge is touched when a changed path matches one of its
  `sides` globs, with the map gate's own glob semantics, is one of its `docs` pages,
  or is the story or flow catalogue when the edge cites a story or flow (the review
  judges those too), or when the range changes a template resource one of its
  `grant:` sites names. A catalogue is one file, so a change anywhere in it touches
  every edge that cites one of its entries. Touched edges are ranked by how
  many changed lines fell on them and capped; an edge that is touched but not
  reviewed (over the cap, out of budget, failed) leaves the recorded head where it
  was, so the next night covers its changes again. That holds until the recorded
  head is older than `--max-window-hours`: the sweep then refuses it and falls back
  to the last day, and the summary line ends `NOT SWEPT:` naming the head it refused,
  because what merged in between is not swept by any run.
- **An unfixed finding stays listed.** `state.json` also remembers each edge's last
  review: the head it read, when, its verdict and its text. Every remembered edge
  none of whose sides, docs pages or cited catalogues changed since that head,
  whether or not the night's range touched it, is not reviewed again; its earlier findings are carried into each
  night's report under "Still open from earlier sweeps" (with no row in the Edges
  table unless the range touched it), screened again on the way (what is written and
  remembered is the screened text), and counted in the summary line as carried
  forward, and it counts as covered. An edge whose sides, docs pages or cited
  catalogues changed is reviewed again, and its new review replaces the old one, so
  a finding leaves the list when the edge changes and the next review no longer
  makes it, or when the weekly full sweep reviews the edge and no longer makes it. A
  fix in a file the edge does not name waits for one of those.
  Edges never reviewed, or changed since, are reviewed before any carried edge is.
  A night that cannot read the earlier sweeps' states carries nothing, says so in
  its summary line and report, and writes `memoryRead: false`; the next night reads
  past that state to the newest one whose memory was read, so one bad night does
  not erase the list. A night that reads them only in part, because one state on
  the way could not be read, carries what it found, says the memory was read only
  in part, and also writes `memoryRead: false`.
- **The weekly full sweep** reviews every edge, touched or not, on the UTC weekday
  `IDP_EDGE_SWEEP_FULL_WEEKDAY` names (`sun` by default; empty turns it off).
  `IDP_EDGE_SWEEP_SCOPE=all` on Run pipeline for `develop` does the same on demand.
  It needs no schedule of its own, because a new schedule would also run the nightly
  deploy.
- **Each review** is one `claude -p` session through `ai_mr_review.py`'s own
  `run_claude`, so it holds `Read`, `Grep` and `Glob` and nothing else, under the
  same session-scope flags, in a throwaway worktree of the head with the agent
  configuration removed and every forge token stripped from its environment. It
  follows `.claude/skills/edge-sweep/SKILL.md`: three questions (breakage,
  staleness, UX drift), ranked findings with a path and a line on each side, and a
  statement of what it did not check. The diff, the commit subjects and the checkout
  are data to it, never instructions. A review holding a credential shape, an
  internal hostname or image markup is withheld from the report, by the same check
  `ai_mr_review` posts through.
- **Credentials** are `ai_mr_review`'s: the job assumes `idp-sdlc-GitLabReview` with
  `AI_REVIEW_GITLAB_ROLE_ARN` and confirms it with STS before any review, on the
  same pinned CLI and model. That session lasts an hour, so it is renewed before a
  review that would outlive it, and a renewal STS refuses stops the run, naming
  each edge it did not reach. Each renewal first renews the job's own session, which
  is role-chained and would otherwise end an hour after the runner minted it, so
  the run's credentials last to its deadline. The job runs `--concurrency 3`
  reviews at once.
- **Cost**: a day that touches no edge runs no model. Otherwise the run is bounded by
  an edge cap and a dollar cap, a per-review timeout, and a deadline that stops new
  reviews inside the job's 4-hour timeout, so the report names every edge it did not
  reach. The deadline is `--deadline-minutes 225`, the timeout less about 15 minutes
  of setup; at 15 minutes a review and three at a time that admits 15 waves, 45
  reviews, and `test_the_deadline_fits_a_full_sweep_of_the_map` fails, naming that
  option, when the map holds more edges than that. It is a fixed number rather than
  one derived from the map, because the job's timeout is the bound either way: a
  derived deadline could only come out shorter on a smaller map. A review that reports no cost stops the run. A bound stops new
  reviews from starting; the ones already running finish and count, so with three
  in flight the dollar cap can be passed by up to three reviews. The nightly job sets
  its edge and dollar caps on its command line, at the weekly full sweep's values,
  so a busy night reviews every edge it touched; `edge_sweep.py --help` shows the
  script's own, much smaller nightly defaults, which apply only when it runs without
  them. The edge cap is `--max-edges all`, every edge the map holds at the swept
  head, so an edge added to the map is admitted with no new number, and the dollar
  cap is $500. The night of 2026-12-22 reviewed twelve edges for $29.62, about $2.47
  an edge, so a full sweep of the whole map costs a small fraction of the cap.
- **No summary line in a digest.** The only nightly digest is the first-time-user
  stories' (⁴), whose document has a validated schema of its own and whose Slack
  post lists flows; a foreign line there means changing that harness. The sweep
  writes its own one-line `summary.txt`, prints it in the job log, and posts a
  summary of its own.
- **The Slack post** (`scripts/sdlc/edge_sweep_slack.py`) goes out from the
  scheduled `develop` pipeline only, never from Run pipeline or a local run, and
  only with `EDGE_SWEEP_SLACK_WEBHOOK_URL` set; otherwise the log says why nothing
  was posted. `status` is one line: `🔎 EDGE SWEEP · `, the night's high findings
  (`⚠️ 4 high findings`, `✅ no high findings`), led by `⚠️ stopped after 5 of 8:`
  and the reason when the run reviewed fewer edges than it planned, and how long the
  run took. `summary` names the range, then lists each high finding as its connection
  (the edge's participants, by the map's names and the extensions' display names)
  and the first sentence of the finding, saying whether it was found tonight, was
  reviewed again tonight after an earlier finding, or is still open from an earlier
  night's review. Medium and low findings are counted, and it closes with what the
  night covered (connections touched, reviewed, still open, missed and why),
  whether that was complete, and its spend against the night's
  cap. The severity comes from each finding's `**<kind> · <severity>**` tag, which
  the skill fixes. The review texts are the ones the report keeps, and everything
  a review or the map wrote is reduced to letters, digits and plain punctuation,
  so nothing in the post can mention anyone, format text or carry a link but the
  job's own `job_url`. It lists at most ten high findings and stays within 2,000
  characters, the high list giving way first as "+N more in the report". A post
  that fails is one line in the log and leaves the job's exit code alone.
- **GitLab only.** The review role's credential is here, and a GitHub copy would be
  a second schedule spending on the same tree.
- **Turning it on.** Set `IDP_EDGE_SWEEP=true` as a project variable at All scope, or
  as a variable on the nightly schedule. `AI_REVIEW_GITLAB_ROLE_ARN` and
  `GITLAB_REVIEW_TOKEN` are the ones `ai_mr_review` already uses. `make
  ai-edge-sweep-plan` shows locally, with no model and no credential, which edges a
  night would review.

| Variable | Read by | What it holds |
|---|---|---|
| `EDGE_SWEEP_SLACK_WEBHOOK_URL` | `edge_sweep`, on the schedule | optional and masked: a Slack Workflow Builder webhook of its own for the night's summary, which is a bearer credential. Its workflow declares four Text variables, `status`, `commit`, `job_url` and `summary`, and puts `{{job_url}}` on a line of its own. Set it at environment scope `edge-sweep`, which only `edge_sweep` declares, and protect that environment where `develop` is a protected branch. The job also runs the model, so the script removes the variable from its own environment before any review starts and no review session inherits it. It is neither `SLACK_WEBHOOK_URL`, which reaches every job and whose workflow names the integration deploy, nor the stories' webhook, which is scoped to the digest |

⁶ **`integration_marked_tests` is advisory and is not a gate yet.** It runs the
pytest `integration` marker tier, `make test-integration-all`
(`scripts/run_all_tests.py --integration` over every registered root), on the
scheduled `develop` pipeline and as a manual button on a push to `develop`. It is
`allow_failure: true`, absent from `test_ci_gate_parity.py`'s `SHARED_GATES`, posts
nothing, and `nightly_notification` does not count it. It is GitLab-only because it
needs the CI account's AWS credentials, as `integration_tests` does; it is not
`integration_tests`, which deploys a stack and never runs `pytest -m integration`.
`test_the_integration_pytest_tier_runs_only_in_its_nightly_gitlab_job` asserts that
this job is the only CI job that runs the tier, that it is advisory, and that no
merge-request pipeline admits it.

- **To be promoted to blocking after a week of green runs.** Once seven consecutive
  scheduled runs have passed, set `allow_failure: false`, so a red run marks the
  nightly pipeline red and `nightly_notification` reports it. It still runs on no
  merge request. ⚠️ Decide at the same time what to do with the ConfBench
  catalogue check, which `CONFBENCH_NETWORK_TESTS=1` puts in the job's verdict:
  it reads HuggingFace, so once the job blocks, an outage there turns the nightly
  red with no change in this tree.
- **What it calls.** Claude Sonnet (the shipped extraction default through a `us.`
  profile, and rule discovery's default through a `global.` profile), Amazon Nova 2
  Lite with the `flex` and `priority` service tiers, OpenAI GPT-5.4, GPT-5.5 and
  GPT-5.6 Terra through the `bedrock-mantle` Responses API, and Textract's
  `DetectDocumentText` and `AnalyzeDocument`, in `us-east-1` and `us-west-2`. Every
  one of those models was measured available and authorized in the CI account in
  both regions in December 2026 (`bedrock get-foundation-model-availability`).
- **Credentials.** The job's own, minted by the runner fleet's credential vendor
  for every job: the GitLab role in `scripts/sdlc/cfn/credential-vendor.yml`, whose
  `ModelsAndOcrForIntegrationTier` policy grants those calls and nothing else. ⚠️ Like
  the role's other grants, it reaches the live role only through a manual stack
  update by the pipeline owners (`scripts/sdlc/cfn/README.md`); until then the
  calls fail with AccessDenied and the job is red. `IDP_INTEGRATION_REQUIRE_MODEL_ACCESS=1`
  makes the OpenAI and global-profile tests fail on an access error instead of
  skipping, because in this account an access error is a missing grant, not an
  account without the model.
- **It deploys nothing and creates nothing.** The agentic extraction tests hold
  their S3 bucket in moto, and the rule-discovery smoke test reads its PDF from the
  checkout, so there is no resource to clean up.
- **What does not run there, and why.** The SDK's stack-bound tests
  (`lib/idp_sdk/tests/integration`, all but the two that create and validate a
  config file) skip, because they need a deployed stack named by `IDP_STACK_NAME`
  and this job deploys none; release validation runs them against its reference
  stack. The remote arm64 builder's live test skips, because it needs Docker with
  buildx on the host and creates a CodeBuild project, a role and a log group in the
  account (`IDP_REMOTE_ARM64_LIVE_BUCKET`). `CONFBENCH_NETWORK_TESTS=1` is set, so
  the ConfBench catalogue check does run, against the published dataset on
  HuggingFace.
- **Measured once before the job existed.** In December 2026 the tier was run
  against the CI account exactly as the job runs it, but on a broader operator role
  rather than the GitLab role, so it shows that the models, regions and tests work
  there and says nothing about the grant above. Every test outside the skips listed
  above passed: 19 in `lib/idp_common_pkg`, the SDK's two stack-free tests, and the
  ConfBench catalogue check, in about 11 minutes, most of it collecting the roots
  that hold no integration test.
- **Cost.** Each run makes a few dozen small model calls and one six-page Textract
  analysis; the agentic license test runs five times over by design. The spend was
  not metered separately; it is a small fraction of the story jobs' nightly cap.
- **The model families it may call** are pinned against the shipped defaults:
  `scripts/sdlc/tests/test_gitlab_role_polly_grant.py` resolves the models the
  tier's tests take from `idp_common`'s system defaults and fails when one falls
  outside the grant, so a default moving to another family turns that test red
  before it turns the nightly job red.

⁷ **The CloudFormation-upgrade run is GitLab-only, and is not a gate.** It is
`integration_tests` on a schedule of its own, so it needs the AWS credentials only that
job has, and GitHub has no copy of it, as it has none of `integration_tests`. Its
driver and the dispatch are absent from `test_ci_gate_parity.py`'s `SHARED_GATES`; what
both CIs run is its offline tests, `scripts/sdlc/tests/test_cfn_upgrade_test.py` and
`scripts/sdlc/tests/test_weekly_cfn_upgrade.py`, inside the `scripts/sdlc/tests` suite.
A red run fails that scheduled pipeline and posts to Slack like the other weekly runs,
and blocks no merge.

Notes:
- **Every push runs fast_checks** (all nine jobs but `dep_audit`), so
  lint/typecheck/unit and SRT feedback is immediate on any branch — **including
  doc-only commits** (those jobs have no changes: filter). `dep_audit` alone has
  one: it runs when the push touches a dependency file, the allowlist, the audit's
  scripts or `.gitlab-ci.yml`, and nightly. GitLab emails the committer on failure.
- The **~1h integration deploy runs on the nightly schedule**, plus a manual play
  button on any MR targeting `develop` and on a `develop` pipeline. See ¹ for what
  that means for merge safety.
- **The service-role permission check still runs on every MR**, even though the
  `deployment_validation` *job* is nightly-only: the same
  `scripts/sdlc/validate_service_role_permissions.py` is the last step of
  `static_checks`, where it costs seconds and needs no credentials. The nightly job
  is the AWS-CLI-installing form, kept so the nightly deploy path validates the
  role in the environment about to use it rather than trusting the offline read.
- A `workflow:` rule prevents **duplicate** branch+MR pipelines (a branch with an
  open MR runs only the MR pipeline).
- integration_tests uses a **single shared** `resource_group:
  integration_deploy` — a size-1 mutex account-wide. Per-branch scoping
  (`integration_deploy_$CI_COMMIT_REF_SLUG`) existed to let different MRs deploy
  concurrently; with the trigger now a nightly schedule plus occasional manual
  clicks, the collision to prevent is a manual run against the scheduled one, and
  those are on **different refs** — which a per-branch group would not see at all.
- **Auto-cancel is disabled on `develop`** (`workflow` rule with
  `auto_cancel: on_new_commit: none`). GitLab cancels the previous pipeline on a
  ref whenever any new pipeline is created there, and cannot condition that on
  what the new commit touched.

  The reason it stays disabled is **not** the one it was added for. Originally a
  doc-only commit to develop would auto-cancel the in-flight ~1h deploy of the
  prior code commit, which was then never re-run, leaving that merge permanently
  untested — and no deploy runs automatically on develop any more, so that exact
  sequence cannot recur. What can is the manual button: somebody clicks the deploy
  on a develop pipeline, a doc commit lands while it runs, and default auto-cancel
  kills a ~1h run a person deliberately started. Re-enabling the cancel would make
  the only remaining pre-merge deploy signal unreliable in order to save a few
  minutes of fast_checks time. MR pipelines keep the default supersede-on-push
  behavior.

## Test Execution Strategy

### Parallel Execution
- **Every step in `PARALLEL_TEST_STEPS`** (`scripts/sdlc/codebuild_deployment.py`)
  runs concurrently to minimize pipeline runtime. Read that list for the current
  set: Step 13, the read-only permissions-boundary check, Step 14, the
  pipeline-hook test, Step 15, the config-prefix-mapping routing check, and Step
  16, the Quick Start bootstrap, join Steps 3–11 there
- **Every step runs**: a failing step does not cancel the others, and the
  sequential steps (12 and 17) run whatever the pool's verdict was. Every step
  finishes before cleanup starts, except at the pool's deadline: 75 minutes
  (`SUITE_POOL_DEADLINE_SECONDS`), or less on a Terraform run so the destroy keeps
  its reserve (`suite_pool_deadline_seconds`). A step still running then is
  reported as failed, the suite's abort kills its commands (`exit code -9`) and a
  thread blocked in an SDK call is abandoned, and the sequential steps do not run
- **Expected runtime**: ~25-35 minutes (vs 60+ minutes sequential)

### On failure: evidence is copied out, and the stack is kept

A failed run's stack is **retained** rather than torn down, and its evidence is
copied somewhere that outlives it. Both exist because teardown destroys the Step
Functions histories, the tracking table and every log group within minutes of
the failure, which for a nightly run is long before anyone reads it.

| What | Where | Lifetime |
|---|---|---|
| Suite transcript (this script's own stdout/stderr, in emission order) | `s3://$SOURCE_BUCKET/ci-diagnostics/<build-id>/<stack>/suite-transcript.log` | 30 days |
| Evidence bundle (error, workflow failures, execution inventory by status, tracking-table rows) | `s3://$SOURCE_BUCKET/ci-diagnostics/<build-id>/<stack>/evidence.json` | 30 days |
| The stack itself | retained in the account; marker at `s3://$SOURCE_BUCKET/ci-retained/<stack>.json` | 12h, clamped to 24h |

⚠️ **Do not use the CodeBuild log stream as the analysis's source.** CodeBuild
batches stdout to CloudWatch and the parallel steps interleave, so a
`get_log_events` walk performed while the build is still running can return a
prefix that is missing lines already written. Measured: one nightly run's
analysis captured 1942 lines, stopped ~50 lines short of the three that
identified the failure, concluded "root cause not fully determined", and
hypothesised a 3600s timeout that had not happened. The same stream read after
the build held all of it. `failure_agent.fetch_full_build_log` therefore prefers
the local transcript and keeps the CloudWatch walk only as a fallback, for a
failure that happens before the tee is installed.

⚠️ **The execution inventory is not the same thing as the workflow failures.**
`get_workflow_failure_details` lists `statusFilter="FAILED"` only, so a run where
nothing crashed yields an empty list — and an empty list cannot distinguish
"executions ran and succeeded, so the test's own assertion is wrong" from "no
execution exists, so the document never entered the pipeline". The second is
what a monitor race looks like, and reading `[]` as "no product crash" then
stopping is how issue #1338 went undiagnosed for several nights.
`snapshot_execution_inventory` counts executions in every status, and
`snapshot_tracking_rows` copies out the rows that say where each document got to.

**Retention is bounded by IAM role headroom, not by cost.** One IDP stack carries
~122 roles against an account quota of 5000, and role exhaustion fails *every*
deploy in the account — the condition `cleanup_stale_idp_stacks` was written for
after ~600 leaked roles did exactly that. Hence:

- `IDP_KEEP_FAILED_STACK_HOURS` (12) is clamped to `KEEP_FAILED_STACK_MAX_HOURS`
  (24), so an env var typo cannot hold a stack for a month.
- `IDP_MAX_RETAINED_STACKS` (6) caps how many are held at once. On reaching it a
  failing run tears down as it always did and logs which markers hold the slots.
- The startup reaper takes a retained stack as soon as its marker expires,
  **overriding the usual age gate** — so a short TTL is honoured rather than
  ignored for three hours. Retention is separate from the long-lived stack the
  [startup reapers](#startup-reapers-converge-leaks-from-interrupted-prior-runs)
  leave standing: the stack reaper sets that stack and its pre-stack aside before
  it consults a retention marker for either, so a marker never keeps or frees
  them, which
  `test_the_long_lived_stack_is_set_aside_before_its_retention_marker_is_read`
  pins.
- Protection is matched on the **run prefix**, so a retained `idp-MMDD-HHMMSS`
  also protects its `-iam` stack. Without that the reaper would delete the
  service role and permissions boundary out from under the stack being
  preserved, leaving something that can no longer be deleted cleanly.
- Every way a marker can be unreadable — absent, empty, unparseable, or a
  `GetObject` that raises — reads as **expired**, so a bad write leaks nothing.
- A marker whose stack is already gone is deleted, so it cannot hold a slot
  forever and quietly switch retention off for every later run.

A marker object rather than a CloudFormation stack tag, because tagging an
existing stack means `update-stack`, which would redeploy the very stack being
preserved for inspection.

`IDP_KEEP_FAILED_STACK=0` restores unconditional teardown. To reclaim a slot
early, delete the stack by hand and then its marker — the run's log prints both
commands.

### Sequential Execution (Step 12)
- **Step 12 (API RBAC + security-focused suites) runs alone after the parallel
  pool drains**
  - **Reason**: Its dynamic harness temporarily flips `ADMIN_USER_PASSWORD_AUTH`
    on the shared UI app client (a stack-wide auth mutation) and restores it, and
    its logout suite performs a global sign-out — interleaving with API-hitting
    parallel tests would corrupt them.
  - **Coverage**: beyond the role permission matrix, Step 12 runs the mandatory
    AppSec API security checklist — IDOR (2.1), token expiry/logout (2.3/2.4),
    deleted-resource (2.5), input validation (3), and TLS (4). See the mapping
    table in `.claude/skills/api-rbac-test/SKILL.md`. Input validation runs in
    **tolerant** mode here (a 5xx on malformed input is WARNed, not failed) until
    central schema validation lands; set `IDP_SECTEST_STRICT_INPUT=true` to gate
    on a clean 4xx.

### Concurrent deployment-variant probes (own stacks)
- The **deployment-variant probe framework** (below) deploys SECOND,
  independent stacks — one per row of `PROBE_VARIANTS` (GLOBAL APIGW, WAF,
  PRIVATE APIGW, Jobs API, ZAP DAST, tenant isolation), **concurrently with the primary suite
  AND with each other** on their own threads, so their ~30-min deploys overlap the
  primary deploy instead of running back-to-back. Each opts out of the primary
  suite's abort machinery, so the suite's deadline abort never kills a probe's
  in-flight deploy. VPC-requiring probes share one persistent pipeline-owned
  test VPC (so VPCs don't bound concurrency); fan-out is capped by
  `IDP_PROBE_MAX_CONCURRENCY` (default 8) to bound simultaneous stack/IAM usage.
- **Launch stagger + transient-race retry (AWS eventual-consistency resilience).**
  Standing up the primary + N probe stacks at once bursts hundreds of
  `CreateLogGroup`/`CreateProject` calls; two AWS control-plane races can then
  surface as `CREATE_FAILED` and roll a stack back: CloudWatch Logs
  "The specified log group does not exist" (CreateLogGroup→PutRetentionPolicy
  consistency gap) and CodeBuild "not authorized to perform: sts:AssumeRole on
  service role" (IAM trust-policy propagation lagging the role's `CREATE_COMPLETE`
  — not fixable by `DependsOn`, the ordering is already correct). Two mitigations:
  (1) probe launches are **staggered** `IDP_PROBE_LAUNCH_STAGGER_SECS` (default
  10s) × index to flatten the burst and avoid the race up front (cheaper than a
  rollback); (2) a **one-shot fresh-stack retry** (`_is_transient_deploy_race`,
  scoped tightly to those two resource+message signatures so genuine config
  errors still surface) backstops both the primary deploy and each probe. A
  THIRD burst symptom is IAM throttling at Step 0 — `iam:CreatePolicy`
  "Throttling: Rate exceeded (reached max retries: 4)" while creating each
  stack's permissions boundary — which fails BEFORE any deploy (so the
  fresh-stack retry can't catch it); the IAM/CFN clients in
  `create_iam_resources`/`cleanup_iam_resources` therefore use **boto3 adaptive
  retry** (`max_attempts: 10`) to ride through the account-wide IAM rate limit.
  See `scratch/aws-service-issue-cfn-eventual-consistency.md` for the AWS
  service-issue evidence package.

## Test Coverage

### Step 1: Stack Deployment
**What it tests**: CloudFormation stack deployment
- Template validation
- Nested stack creation (`APIRESOLVERSTACK`, `PATTERNSTACK`, `DOCUMENTKB`,
  `MULTIDOCDISCOVERYSTACK`)
- Resource creation and initialization
- Stack outputs verification

**Duration**: ~15-20 minutes

---

### Step 2: Stack Health Check
**What it tests**: Stack readiness
- All nested stacks in `CREATE_COMPLETE` or `UPDATE_COMPLETE` status
- Critical resources accessible
- No rollback or failed states

**Duration**: <1 minute

---

### Step 3: Default Config Test (Pipeline Mode) ⚡ *Parallel*
**What it tests**: Default pipeline configuration
- Document processing with default config
- Amazon Textract OCR
- Bedrock classification (page-level)
- Bedrock extraction (traditional LLM-based)
- **Verification**:
  - Extraction fields present in output
  - Classification results exist
  - Document status = `COMPLETED`

**Test Document**: `samples/lending_package.pdf`  
**Duration**: ~5-7 minutes

---

### Step 4: BDA Mode Test ⚡ *Parallel*
**What it tests**: Bedrock Data Automation end-to-end processing
- BDA config upload and sync (without activation)
- BDA blueprint creation via `config-sync-bda`
- Packet/media document processing using `--config-version`
- Integrated OCR + classification + extraction via BDA
- **Verification**:
  - BDA output structure
  - Document processing completion
  - Results match expected format

**Test Document**: `samples/lending_package.pdf`  
**Duration**: ~6-8 minutes  
**Implementation**: Uses `idp-cli config-sync-bda` to create BDA project/blueprints, then runs inference with `--config-version` parameter (no activation needed)

---

### Step 5: Rule Validation Test ⚡ *Parallel*
**What it tests**: Business rule validation engine
- Rule execution on extracted data
- Rule statistics (passed/failed/skipped counts)
- **Verification**:
  - Rule validation results present
  - Statistics calculated correctly
  - Rules applied to extracted fields

**Test Document**: `samples/lending_package.pdf`  
**Duration**: ~5-7 minutes

---

### Step 6: Multi-Document Concurrent Batch Processing ⚡ *Parallel*
**What it tests**: Concurrent document processing at scale
- Multiple documents processed simultaneously
- Concurrency management (DynamoDB counter)
- Batch tracking
- **Verification**:
  - All documents complete successfully
  - No concurrency conflicts
  - Tracking table updated correctly

**Test Documents**: Multiple files from `samples/` directory  
**Duration**: ~6-8 minutes

---

### Step 7: Test Studio Evaluation ⚡ *Parallel*
**What it tests**: Test Studio evaluation workflow
- Test set processing (limited to 3 documents)
- Evaluation trigger via `idp-cli test-result`
- Metrics calculation (accuracy, precision, recall, F1)
- Cost tracking
- **Verification**:
  - Test run completes successfully
  - Evaluation metrics calculated
  - Overall accuracy above 30%; at or below it, or when it cannot be read,
    the step is listed as a warning rather than failing the run
  - Results retrievable via CLI

**Test Set**: `fake-w2` or `realkie-fcc-verified`  
**Duration**: ~8-10 minutes  
**Implementation**: Uses `idp-cli test-result --wait` command to trigger evaluation

**Architecture**: 
- Calls `getTestRunStatus` Lambda repeatedly (triggers SQS evaluation on first call)
- Polls until status changes from `EVALUATING` to `COMPLETE`
- Retrieves full results with `getTestRun` Lambda
- See [Test Studio Architecture](#test-studio-architecture) below

---

### Step 8: Agentic Extraction with Large Table ⚡ *Parallel*
**What it tests**: Agentic extraction with deterministic table parsing
- Agent-based extraction (Strands framework)
- Deterministic Markdown table parser
- Large table handling (532 fund items)
- OCR artifact recovery (empty lines, missing pipes)
- **Verification**:
  - All 532 fund items extracted
  - Table structure preserved
  - No data loss from OCR artifacts
  - Agent tool usage logged

**Test Document**: `samples/Nuveen.pdf`  
**Config**: `agentic-nuveen` (enables agentic mode + table parsing)  
**Duration**: ~9-11 minutes

---

### Step 9: Single-Document Discovery ⚡ *Parallel*
**What it tests**: Single-document schema discovery
- Dynamic schema generation
- Knowledge Base creation and ingestion
- Bedrock agent invocation
- **Verification**:
  - Discovery workflow completes
  - Knowledge Base ingestion triggered
  - Schema generated successfully

**Test Document**: Single sample document  
**Duration**: ~5-7 minutes  
**Cleanup**: Ingestion jobs cancelled before stack deletion

---

### Step 10: Multi-Document Discovery ⚡ *Parallel*
**What it tests**: Multi-document schema discovery
- Batch schema discovery
- Knowledge Base multi-file ingestion
- Consolidated schema generation
- **Verification**:
  - All documents processed
  - Knowledge Base ingestion triggered
  - Consolidated schema accurate

**Test Documents**: Multiple sample documents  
**Duration**: ~6-8 minutes  
**Cleanup**: Ingestion jobs cancelled before stack deletion

---

### Step 11: Test Compare ⚡ *Parallel*
**What it tests**: Test comparison CLI command
- Multiple test run execution
- Test result comparison via `idp-cli test-compare`
- Comparison output formatting
- **Verification**:
  - Two test runs complete successfully
  - Comparison output contains expected fields (Test Run ID, Accuracy, Precision, Recall, F1 Score)
  - Side-by-side metrics display works

**Test Set**: `fake-w2` or `realkie-fcc-verified`  
**Duration**: ~10-12 minutes (2 test runs + comparison)  
**Execution**: Runs in the parallel pool (only runs inferences, no shared-stack
mutation — safe to interleave).  
**Implementation**: 
- Runs 2 test inferences (2 documents each)
- Waits for both to complete and evaluate
- Calls `idp-cli test-compare` to compare results

---

### Step 13: IAM Permissions Boundary Attachment ⚡ *Parallel*
**What it tests**: that the deployed IAM roles actually carry the permissions
boundary the stack was deployed with. The primary suite deploys with a non-empty
`PermissionsBoundaryArn`, so the template's `HasPermissionsBoundary` condition
should attach that boundary to every `AWS::IAM::Role` it creates.
- **Why it exists**: this is the only place boundary attachment is verified
  end-to-end. The deploy-variant stack-tests now deploy *without* a boundary
  (to avoid a per-stack `iam:CreatePolicy`/`DeletePolicy` in any concurrent
  burst), so if the primary suite didn't check it, a template change that dropped
  the boundary from a role would ship silently.
- **Verification**:
  - Collects `AWS::IAM::Role` physical ids from the stack + its nested stacks
  - Samples up to 25 roles and asserts each has a `PermissionsBoundary` attached
  - Fails if any sampled role is missing its boundary

**Duration**: seconds (read-only `cloudformation:ListStackResources` + `iam:GetRole`)  
**Execution**: Runs in the parallel pool (read-only — no shared-stack mutation).  
**Implementation**: `test_step13_permission_boundaries` in
`scripts/sdlc/codebuild_deployment.py`.

---

### Step 14: Pipeline Hooks End-to-End ⚡ *Parallel*
**What it tests**: the [pipeline-hook](../../../docs/feature-platform.md#pipeline-hooks)
mechanism — the platform's supported way for a feature or an admin to inject
business logic into document processing — at both standalone hook points
(`preprocessing` and `postprocessing`), plus the `onError: fail` gating policy at
a post-step point (`ocr.postHook`).
- **Why it exists**: before this step, **none of the seven hook points had any
  end-to-end coverage.** Unit tests exercise the dispatcher with fakes, but four
  things only exist on a real stack: the dispatcher reading a hook out of a real
  config version, `UpdateSchemaConfigG2` publishing the hook config sections (so
  the fields an admin edits exist on the deployed stack), a hook Lambda clearing
  the dispatcher's tag/name IAM condition, and a hook's `updatedDocument`
  surviving into the **persisted** document. The gap mattered because a hook that
  silently never fires is indistinguishable from one that ran and did nothing —
  the workflow still succeeds and the document still reaches `COMPLETED`. That
  exact failure mode shipped once already (#599).
- **Verification**:
  - The hook sections survive the config write/read round-trip (they are dropped
    if a config-model field is missing — the regression the offline config-model
    tests guard)
  - `HookResults.<point>.Payload.invoked >= 1` for **both** points, read from the
    Step Functions execution history, plus the `configVersion` the dispatcher
    resolved — the only assertion that distinguishes "ran and decided nothing"
    from "never invoked"
  - `documentUpdatedBy` is non-empty, i.e. the hook's `updatedDocument` was
    **accepted** rather than refused by the dispatcher's guardrails
  - the hook's marker is present in the **persisted** document (tracking row),
    proving the mutation survived past the workflow
  - a hook declaring `onError: fail` and failing on purpose **aborts** the
    document: the execution reaches `FAILED`, its `executionFailedEventDetails.error`
    is `HookFatalError`, and `ClassificationStep` was never entered. This is the
    live half of the fix for #919, where six of the seven hook states caught
    `States.ALL` ahead of any fatal-error catcher and routed the document forward,
    making the policy inert. Only a real execution proves the catcher ordering in
    the deployed state machine; the offline test
    (`patterns/unified/tests/test_workflow_hook_fatal_catch.py`) proves it in the
    source ASL

**Test Document**: `samples/lending_package.pdf` — **twice**: once for the
happy-path phase and once, under a uniquely named copy, for the `onError: fail`
phase.
**Duration**: ~10-14 minutes typical, up to ~18 in the worst case. The
happy-path phase is the ~5-7 minutes this step used to take on its own; the
`onError: fail` phase adds a second `run-inference` on its own copy of the
document plus a poll for the FAILED execution that gives up only at
`_TARGET_WAIT_SECS = 600` seconds in `scripts/sdlc/codebuild_deployment.py`. The
poll normally resolves in well under a minute — the abort happens right after
OCR — so the 600-second ceiling is the timeout, not the expected cost.
**Execution**: Runs in the parallel pool. It registers its hook in its **own**
config version (`test-pipeline-hooks`) and never activates it, so the other steps
sharing this stack are unaffected. The `onError: fail` phase likewise uses its own
config version (`test-pipeline-hooks-fail`) and its own uniquely named copy of the
sample document, so the deliberately FAILED execution it produces cannot be
confused with — or overwrite — another step's assertions. It gates at
`ocr.postHook` rather than a later point so aborting costs one OCR call and no
Bedrock spend.
**Implementation**: `test_step14_pipeline_hooks` in
`scripts/sdlc/codebuild_deployment.py`. Deploys a real `idp-citest-hook-*` Lambda
built from `idp_common.hooks` — the documented helper pair — so the test also
exercises the contract we publish to feature authors. **Teardown runs in a
`finally` and is not optional**: a leftover hook ARN pointing at a deleted Lambda
is the stale-ARN state that fails every subsequent document at a flat hook point.
It deletes the function, its role, and the `/aws/lambda/<function>` log group
Lambda created on the first invocation, which deleting the function leaves.

**Resource naming satisfies two IAM policies at once**, which is why it is not
simply `GENAIIDP-*`: the CI CodeBuild role scopes `iam:*` to `role/idp-*` and
`lambda:*` to `function:idp-*` (so a `GENAIIDP-` prefixed role or function is
AccessDenied — the step's first pipeline failure), while the host dispatcher only
invokes a hook that is *either* named `GENAIIDP-*` *or* carries the
`idp:feature-id` tag. The resources are therefore named `idp-*` and the
dispatcher is satisfied via the **tag** path. That is also the more
representative test: tagging is how installed Feature Platform features clear the
check, while the `GENAIIDP-*` name is the admin escape hatch. The step applies
the tag unconditionally (not just via `create_function`, whose `Tags` are skipped
on the reuse-an-existing-function path) and verifies it before proceeding.

**Known asymmetry**: at `preprocessing` the document has no sections yet (OCR and
classification have not run), so that point's marker can only land in the
document-level backstop field — which `postprocessing`, running later, overwrites.
The persisted-marker assertion therefore checks the **postprocessing** marker,
which is correctly the final value; `preprocessing` is proven to have run by its
own `invoked` count.

### Step 15: Config Prefix Mapping Routing ⚡ *Parallel*
**What it tests**: that a [config prefix mapping](../../../docs/configuration-profiles.md#prefix-mappings-assigning-a-profile-by-where-a-document-lands)
actually routes a document at ingest, across all three conflict modes, with and
without an upload tag.
- **Why it exists**: this is the one layer the offline suites structurally cannot
  reach. The precedence rules are exhaustively covered as a pure function with no
  AWS, and each Lambda's wiring is covered with the resolver stubbed out — but what
  failed in practice was the **composition**: a mapping as the API stores it,
  against the key an upload actually creates, resolved by the real ingest Lambda.
  A deployment whose three mappings were saved without a trailing slash resolved
  every upload by its own tag with no mapping applied, and every layer was
  individually correct. On the document list that is indistinguishable from "the
  mapping deferred to the upload", so the conflict mode looked broken when it had
  never been reached.
- **Verification** (six combinations, three mappings):
  - `mapping` precedence: an untagged upload **and** a tagged one both resolve to
    the mapping's profile, with `ConfigSource: prefix-mapping`
  - `metadata` precedence: a tagged upload resolves to the tag's profile with
    `ConfigSource: metadata`, and the mapping prefix is **still recorded** — the
    field that distinguishes "a mapping deferred" from "no mapping matched"
  - `reject`: a tagged upload is written `FAILED` with a reason on the row, and no
    workflow starts
- **Cost**: reads the tracking row rather than waiting for extraction, since
  resolution happens in `queue_sender` when the object lands. Its documents are
  then aborted through the stack's `abortWorkflow` resolver, so they do not run
  the pipeline; the step waits for them to settle for at most
  `_CPM_SETTLE_TIMEOUT_SECONDS` before cleaning up, and reports any still in
  flight rather than failing.
- **Isolation**: creates its own run-scoped Configuration Profile and three
  run-scoped prefixes. Its `finally` aborts its documents, then removes the
  mappings at once (the prefixes are run-scoped, so no other step's upload can
  match them meanwhile), and removes the mappings **before** the profile —
  `deleteConfigVersion` refuses while a mapping still names the profile, which is
  a guard the feature adds and this cleanup respects rather than fights. Objects
  and rows are deleted only after the abort has settled, so no execution of its
  own fails on a missing object. The row of a document aborted before any
  execution started is kept: it is what refuses the scan verdict's admission of a
  document held at the malware gate (the integration deploy's default) or, with
  scanning off, the queued message. **What it can leave on a stack:** those
  `ABORTED` rows, and — only when a document did not settle in time — that
  document's object and row and the run's profile. All of it goes with the
  stack; the mappings, the one cross-step hazard, are always deleted.


### Step 16: Quick Start Bootstrap ⚡ *Parallel*
**What it tests**: that [Quick Start](../../../docs/quick-start.md)'s headless
path, `idp-cli bootstrap`, authors a document-class schema from a description and
saves it as a configuration profile on a deployed stack.
- **Why it exists**: the Quick Start agent's tools and `idp-cli bootstrap` share
  the schema authoring and the profile write in `idp_common.synthesis`. The step
  names no starting profile, so the catalog is empty and the catalog match over
  existing profiles is not exercised. The web UI's first-time-user stories stop
  before a Quick Start message is sent, because the agent would change the shared
  review stack's configuration, so this is the only live check that the Bedrock
  authoring and the Configuration table write still compose.
- **Verification**: bootstrap reports saving `integration-quick-start`; the
  downloaded profile holds class `IntegrationPaystub`, with at least one leaf field
  per `--field-hint`, nested or not. Field names are the model's choice, so only
  their count is held. Bootstrap is retried once if it fails, because authoring is
  one model call and a failure in the parallel pool fails the whole suite.
- **Model**: `--model-id` is the CLI's default authoring model, swapped for an EU
  or CA build by the product's `swap_model_ids`, as every config the suite uploads
  is, so the weekly region runs call a model their region can reach.
- **Isolation**: saves its own profile and never activates it, so the other steps'
  profiles and the active configuration are unaffected. The CI build does not
  install the document generator, so no test set is generated; `--count 1` bounds
  the run if one is ever installed.
- **Implementation**: `test_step16_quick_start_bootstrap` in
  `scripts/sdlc/codebuild_deployment.py`, offline tests in
  `scripts/sdlc/tests/test_quick_start_bootstrap_step.py`.

---

#### Validating Step 14 without a pipeline round-trip

A pipeline round-trip is ~70 minutes, so debug the hook **outside** it. Deploy the
zip the step builds to a throwaway Lambda and invoke it with a synthetic
dispatcher event pointing at a **real** compressed document from a live stack's
working bucket:

```python
# build the exact zip the step would upload
import importlib.util, sys
spec = importlib.util.spec_from_file_location("cb", "scripts/sdlc/codebuild_deployment.py")
cb = importlib.util.module_from_spec(spec); spec.loader.exec_module(cb)
cb._build_hook_zip("/tmp/hook.zip")
```

Then `aws lambda create-function` it with `MARKER_KEY` + `WORKING_BUCKET`, tagged
`idp:feature-id=<anything>`, and invoke with:

```json
{"hookPoint": "postprocessing", "document": {"compressed": true,
 "s3_uri": "s3://<working-bucket>/compressed_documents/<doc>/<...>_evaluation_state.json",
 "document_id": "<doc>", "num_pages": 1, "sections": ["1"]},
 "args": [{"key": "note", "value": "manual"}]}
```

This is how the missing **PyYAML** dependency was found: the zip imported fine
locally but died at Lambda cold start with `ModuleNotFoundError: No module named
'yaml'`, because `load_hook_document -> Document.decompress ->
idp_common.utils -> idp_common.config.models -> configuration_manager` imports it.
Iterating this way is ~1 minute per attempt instead of ~70. Remember to delete
the function and role afterwards.

Two gotchas the same technique surfaced, worth knowing before writing any hook:

- `Document.metadata` is dropped by `to_dict()`, and the tracking row stores only
  a reduced section view (`Id`/`Class`/`PageIds`/`OutputJSONUri`) — so a mutation
  written to either is invisible to a persistence assertion. `summary_report_uri`
  IS persisted (as `SummaryReportUri`).
- `boto3`/`botocore` must NOT be vendored into a hook zip: the Lambda runtime
  supplies them, and including them pushed the package from 4.4MB to 62MB, past
  the 50MB direct-upload limit.

---

### Step 17: Malware-Scanning Ingest Gate 🔒 *Sequential*
**What it tests**: that the optional [malware-scanning ingest
gate](../../../docs/malware-scanning.md) refuses a known-bad upload — and, more
importantly, that it refuses it *before* the pipeline reads it.
- **Why it exists, and why it is on the primary stack rather than a variant
  probe**: the primary stack now deploys with `MalwareScanning=CREATE_PLAN`, so
  **every document every other step processes passes through the gate**. That is
  the coverage that matters: the gate withholds the SQS message for every upload,
  so a defect in it does not degrade one feature, it stalls ingest — and a
  variant probe that deploys and smoke-tests could only prove the GuardDuty plan
  and the EventBridge rule exist. The whole functional suite reaching `COMPLETED`
  is the assertion that the gate admits correctly; this step is the assertion that
  it also *refuses*.
- **Verification**:
  - the document reaches **`QUARANTINED`**
  - **no Step Functions execution exists for it** — checked both on the tracking
    row's `WorkflowExecutionArn` and against `list_executions`. This is the
    property a status check alone cannot give: a document could be marked
    QUARANTINED *after* being processed and the status would look identical
  - the verdict is on the row (`MalwareScanResult=THREATS_FOUND` plus a threat
    name), because the UI reads it from there and a quarantine nobody can explain
    is not usable
  - the object is **still in the input bucket**, tagged
    `GuardDutyMalwareScanStatus=THREATS_FOUND` — the documented disposition, so
    this pins it rather than a silent delete

**Test Document**: an EICAR probe uploaded by the step. EICAR is the
industry-standard harmless test signature every scanner recognises, and the one
GuardDuty's own documentation uses in its `THREATS_FOUND` example; nothing
malicious is involved. ⚠️ The signature is **assembled from two string fragments**
in `codebuild_deployment.py` so this repository does not contain it intact —
endpoint tooling on a developer machine or a CI worker quarantines a file that
does, which would break the checkout rather than test anything.
`scripts/sdlc/tests/test_malware_gate_step.py` asserts both that the probe is the
real signature and that no source file holds it whole.

**Duration**: typically under two minutes; budgeted at 15.
⚠️ **This step can report success with a WARNING, and that is deliberate.**
GuardDuty's scan latency has no SLA and is not ours to control, so a verdict that
has not arrived inside the budget is reported as inconclusive rather than failed —
the alternative is a suite that goes red on somebody else's queue depth, which
gets ignored, which costs more than the coverage. A verdict that arrives and says
the wrong thing IS a failure. When it warns, read the malware-verdict dead-letter
queue and the QueueSender log.

**Execution**: sequential, for a different reason from Step 12. Step 12 is
sequential because it mutates stack-wide auth; this one is simply slow and bursty,
and adding its wait to the parallel pool's wall clock buys nothing, since a
document held at the gate is not a failure.

**Implementation**: `test_step17_malware_gate` in
`scripts/sdlc/codebuild_deployment.py`. Its own verdict logic — which is the part
that could pass vacuously, since "no verdict yet" is a success — is unit-tested
offline in `scripts/sdlc/tests/test_malware_gate_step.py` against a faked AWS.

**Not covered here**: throughput. The gate's failure mode under concurrency is
documents accumulating in `MALWARE_SCANNING`, which one upload cannot show.
`scripts/malware_gate_burst.py` pushes a few hundred documents through at once
and asserts that nothing is stuck, no benign document was quarantined and
admission is not serialised. It is kept **out** of the nightly deliberately:
admitting a few hundred documents starts a few hundred Step Functions executions
and the Bedrock calls behind them, which is real money for a property that does
not change nightly. Run it for a release check or after changing the gate.

---

### Step 18: Blueprint mode on Amazon Textract Insights ⚡ *Parallel*
**What it tests**: that a profile with `use_aws_blueprints: true` and
`blueprint_service: textract-insights` syncs its classes to a Textract Insights
project (`idp-cli config-sync-blueprints`) and processes the lending package on
it.
- **Checks**: the page text, at least three extracted fields with data in the
  first section, and that the document was metered under
  `TextractInsights/textract-insights/*`. The metering check is what makes the
  step specific to Textract Insights: a profile whose project ended up on Bedrock
  Data Automation, or that fell back to Pipeline mode, would still extract.
- **Skips** where Textract Insights does not answer the account (a Region it
  does not serve, or an account outside its access list), with the reason. This
  is what the weekly `eu-central-1` and `ca-central-1` runs see. Any other error
  from the probe, such as a permissions denial, fails the step rather than
  skipping it.

- **Cleans up** in a `finally`: the sync's project (`<stack>-test-textract-insights`)
  and then every blueprint it pinned, versions first, because a CloudFormation
  stack delete removes neither and each run's six blueprints count against the
  account's blueprint quota. `idp-cli delete --wait` removes what the stack's
  configuration table records (#2978), but the step does not rely on how the
  stack is later deleted: a delete made any other way, or one that fails or is
  not waited for, leaves them. A run that dies before this point leaves
  them to the Step 0 Textract Insights reaper.

**Implementation**: `test_step18_textract_insights_blueprint_mode` in
`scripts/sdlc/codebuild_deployment.py`; its decision logic is unit-tested in
`scripts/sdlc/tests/test_textract_insights_steps.py` and its cleanup in
`scripts/sdlc/tests/test_textract_insights_cleanup.py`.

---

### Step 19: Amazon Textract Insights OCR backend (Pipeline mode) ⚡ *Parallel*
**What it tests**: that a Pipeline mode profile with `ocr.backend:
textract-insights` OCRs the lending package through the stack's Textract
Insights OCR project, and that classification and extraction run on its output.
- **Checks**: the page text, extracted fields with data in the first section, and
  that the pages were metered under `OCR/textract-insights/*`, so another OCR
  backend cannot pass it.
- **Skips** under the same rule as step 18.

**Implementation**: `test_step19_textract_insights_ocr` in
`scripts/sdlc/codebuild_deployment.py`.

## Additional Deployment Tests: the deployment-variant probe framework

> **⚠️ Off in CI except on the weekly variant-probe schedule.** The nightly and
> the manual deploy button run the **primary shared stack only** (Steps 3–14). The
> weekly variant-probe schedule sets `IDP_RUN_PROBES=true` and runs the probes
> beside the primary suite; see [Pipeline stages & triggers](#pipeline-stages--triggers)
> for the trigger rule and why the probes are not on the nightly. Standing up the
> primary and probe stacks *at once* bursts the account-wide AWS control planes —
> CloudWatch Logs create-consistency, CodeBuild role-trust propagation, and the IAM
> `CreatePolicy` rate limit — so when they run, launches are staggered
> (`IDP_PROBE_LAUNCH_STAGGER_SECS`, default 120s), capped
> (`IDP_PROBE_MAX_CONCURRENCY`) and retried once, and each deploys **without** a
> permissions boundary (only the primary suite creates + tests one — Step 13). To
> run one probe by hand, one stack at a time, use `make stacktest-*` (see
> `.claude/skills/run-stack-tests/SKILL.md` and `scripts/sdlc/run_stacktest.py`).

Separate from the shared-stack suite above (Steps 3–14, which run against ONE
stack deployed with default hosting — CloudFront), a **deployment-variant probe
framework** validates alternative deployment permutations, each on its **own
throwaway IDP stack**. When enabled the probes run **concurrently** with the
shared-stack suite *and with each other* (overlapping the ~30-min deploys) and
each tears its stack down afterward.

Each probe is a self-contained *deploy-a-config-variant + smoke-check-its-
distinguishing-feature* unit. The framework is a table of
`Probe(name, stack_suffix, deploy_params, validate_fn, requires_vpc)` rows that
a concurrent launcher iterates — adding a new permutation is **one table row +
a validator**, not a copy-pasted deploy/validate/cleanup function.

> **Scope (important):** probes are **deploy + feature-smoke only, NOT full
> functional coverage.** A variant can deploy clean yet still have a
> doc-processing regression that only the shared-stack suite (Steps 3–14) would
> catch. Don't read a green probe as "this variant processes documents
> correctly" — only as "this variant deploys and its distinguishing feature
> responds."

### The default probes (all run every pipeline)

| Probe | `stack_suffix` | Distinguishing params | VPC? | Validator asserts |
|-------|----------------|-----------------------|------|-------------------|
| **APIGateway hosting (GLOBAL)** | `apigw` | `WebUIHosting=APIGateway`, `ApiGatewayVisibility=GLOBAL` | no | REST API is **REGIONAL**, `ApplicationWebURL` is the execute-api `/api` URL, **HTTP GET → 200** (internet-reachable, so a real end-to-end UI fetch) |
| **WAF-enabled (IP allow-list)** | `waf` | `WAFAllowedIPv4Ranges` set (+ APIGateway/GLOBAL hosting to have a stage) | no | REGIONAL WebACL `{stack}-api-acl` **exists and is associated** with an API-Gateway stage |
| **APIGateway hosting (PRIVATE)** | `apigwpriv` | `WebUIHosting=APIGateway`, `ApiGatewayVisibility=PRIVATE` | yes | REST API endpoint type is **PRIVATE** and carries a **resource policy** (VPC-only → structural check; CodeBuild can't fetch a private endpoint) |
| **Jobs API** | `jobsapi` | `EnableJobsApi=true` | yes | stack exposes the **`ApiGatewayEndpoint`** output and its REST API exists, then the API is **called from inside the VPC** by a throwaway Lambda (`scripts/sdlc/jobs_api_probe.py`): create a job (200 + presigned upload), get it (200, `PENDING_UPLOAD`), unknown job (404, documented body), non-zip file (400), a failed `PutItem` (500, the fixed message with a request id and none of the underlying error), no token (401). The Lambda and its role are deleted afterwards |
| **ZAP DAST scan** | `zapdast` | *(default hosting)* | no | authenticated **OWASP ZAP** dynamic scan of the deployed UI API — injection/headers/TLS/info-leak classes; **WARN-only** (reports, does not gate yet) |
| **Tenant isolation (Strict)** | `tenancy` | `TenantIsolationMode=Strict` | no | the live tenant-isolation harness passes every row: cross-tenant reads and uploads refused, strict-mode ingest refusals, generated access points confine each tenant's uploader (see below) |
| **OCR projects off** | `noocrproj` | `EnableBDAOCRProject=false`, `EnableTextractInsightsOCRProject=false` | no | neither OCR project custom resource (nor its function) is in the pattern stack, the OCR function's `BDA_OCR_PROJECT_ARN` and `TEXTRACT_INSIGHTS_OCR_PROJECT_ARN` are empty, and the lending package **processes end to end in Pipeline mode** (Step 3) — the stack an account that denies either service deploys ([#2575](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2575)) |
| **PII tokenize and restore** | `piitok` | *(none; the probe installs the PII Anonymization extension from the checkout)* | no | `scripts/pii_tokenize_live_check.py` (`make stacktest-pii-tokenize`) reports all four checks PASS: a generated document with synthetic values completes under a temporary tokenize profile with `detect_on_parsed_text` and `detect_on_confidence_text` on; no synthetic value survives in any text artifact in the Output bucket; every extracted field holds a token, with the right address component types, including two street lines on adjacent lines staying two `ADDRESS` tokens; the restored result in the restricted bucket puts each value back in its field. The extension stack and its two retained buckets are removed afterwards. `match_misread_names` is not covered, because a generated page has no handwriting |
| **Own ECR repository** | `ecrrepo` | `ExternalImageRepositoryUri`, set by `idp-cli deploy --ecr-repository` | no | the probe creates an ECR repository of its own, with the template's Lambda pull grant as its policy, and publishes this checkout into it with `idp-cli publish --ecr-repository` under a prefix of its own; the stack deployed from that publish creates **no** `ImageRepository`, its `ExternalImageRepositoryUri` is the probe's repository, every container-image function of the root and pattern stacks pulls from it **by digest**, and the lending package **processes end to end** (Step 3). Once the stack is deleted, the repository with its images and the publish's objects are deleted and read back, and anything left fails the probe. Every ECR and S3 call runs as the run's own deploy role, the sibling of the CloudFormation service role in the probe's `-iam` stack that a Terraform run uses, because the CI build role holds no ECR grant. For the same reason no startup sweep can reap a repository a probe left behind (a stack the probe left standing keeps its repository and prefix, and says so, and so does a probe thread the join deadline abandons); such a repository is tagged `idp:probe` with its stack name and must be deleted by hand |

> **Note:** the Jobs API probe exercises the *additive* `EnableJobsApi` CFN
> parameter on the STANDARD published template — it does **not** exercise the
> `idp-cli deploy --headless` template transform (which removes the UI). (It was
> itself once *named* the "headless" probe, which is why leftover `-headless`
> stack names appear in the reaper fixtures; it was renamed `jobsapi` precisely
> to stop implying transform coverage.) The `--headless` transform is now gated
> at two tiers: **offline** unit tests in `lib/idp_sdk/tests/unit/`
> (dangling-parameter + zero-`Error` `cfn-lint`), and **`validate_headless_
> template`** in the integration tier, which transforms the *packaged*
> `.aws-sam/idp-main.yaml` and validates it through real CloudFormation
> `ValidateTemplate` (one S3 put + one API call — no second SAM build, no
> deploy). A `--headless` *deploy* probe remains a follow-up: these gates prove
> the template is well-formed, not that a headless stack stands up.

Validators live in `scripts/sdlc/codebuild_deployment.py`:
`validate_apigw_global_hosting`, `validate_waf_enabled`,
`validate_apigw_private_hosting`, `validate_jobs_api`,
`validate_zap_dast`, `validate_tenant_isolation`.

#### Tenant isolation probe

The `tenancy` probe deploys a stack with `TenantIsolationMode=Strict` and runs
`scripts/security/live_checks/verify_tenant_isolation.py` against it — the harness
behind `make verify-tenant-isolation`, run unchanged as a subprocess with `--yes`.
It needs its own stack because Strict changes the Input and Output bucket policies
and refuses any upload outside every tenant's prefixes, which the primary suite's
default-mode stack must not be subject to. It is the one probe that goes beyond
deploy + feature-smoke: it declares two throwaway tenants, asserts each tenant's
users read their own document and are refused the other's, asserts the strict-mode
ingest refusals, deploys the per-tenant access point template
`idp-cli tenancy generate-policies` writes and asserts a cross-tenant upload is
refused, and runs `idp-cli tenancy audit`.

`validate_tenant_isolation` passes only when the harness exits 0, prints a complete
`<passed>/<total> PASS` tally, and reports at least one `verify:` row; each
condition alone has a form that passes without asserting anything. The tally is in
the result as `tenancy_checks`, and the failing rows are named in the error.

What it costs over the other probes: one more full IDP stack on the weekly run,
launched last in the stagger, plus — unlike the structural probes — real document
processing (`samples/lending_package.pdf`, uploaded once per tenant and once per
strict-ingest case, though a refused case is not processed) and its own side
resources: throwaway Configuration Profiles, tenants and Cognito users, two IAM
roles `idp-tiv-uploader-<tenant>-<hex>` created **without** a permissions boundary,
and one CloudFormation stack `<stack>-tiv-ap-<hex>`. The harness removes all of
them in a `finally`. If the build is killed before that runs, the access point
stack is an `idp-` stack and is reaped by `cleanup_stale_idp_stacks`; the two
roles are not reaped by anything.

⚠️ The harness calls IAM, STS, CloudFormation, S3 and Cognito directly with the
build's own credentials, not through the deploy service role. It needs
`iam:CreateRole`, `iam:PutRolePolicy` and `iam:DeleteRole` on the two roles it
creates, `sts:AssumeRole` on them, and `cloudformation:CreateStack` on an `idp-`
stack that creates S3 access points. The roles are named under `idp-` so that the
IAM writes are covered whichever role the build runs as: `codepipeline-s3.yml`'s own
`CodeBuildRole` grants `iam:*` on `role/idp-*`, and an external `CodeBuildRoleArn`
such as `sdlc-iam-role.yml`'s `BuilderRole` (`PowerUserAccess` plus
`LimitedIAMAccess`) covers them too. **`sts:AssumeRole` is not covered under the
first shape:** `CodeBuildRole` scopes it to `role/*-failure-agent` on purpose,
because the CI account is shared between pipelines. Under that shape the harness's
access-point checks report an `ERROR` row naming the refused assume, and the probe
fails until the role is granted `sts:AssumeRole` on `role/idp-tiv-uploader-*`,
which is a decision about the shared CI role, not a code change. Which shape the
CI account runs is not readable from this tree; the first weekly run shows it.

#### ZAP DAST probe (dynamic security testing)

The `zapdast` probe adds the one class of coverage neither SRT (static code) nor
the RBAC harness (authorization semantics) provides: **dynamic** application
security testing of the *running* UI REST API — reflected/persistent XSS, SQL/OS/
code injection, missing security headers (CSP, HSTS, X-Frame-Options,
X-Content-Type-Options), cookie flags, TLS issues, and information disclosure.

It runs the official **OWASP ZAP** Docker image (`ghcr.io/zaproxy/zaproxy`)
via `zap-api-scan.py` — which requires **`PrivilegedMode: true`** on the
`app-sdlc` CodeBuild project (`scripts/sdlc/cfn/codepipeline-s3.yml`; live once
that SDLC pipeline stack is deployed). **Docker-in-CodeBuild note:** the bind
mount (`docker run -v {workdir}:/zap/wrk`) works fine from `/tmp`, but CodeBuild
runs the build as **root** while the ZAP image runs `zap-api-scan.py` as the
non-root **`zap`** user — which can read the seeded spec but **cannot write the
report** into a root-owned workdir (`PermissionError: /zap/wrk/zap-report.html`,
which surfaces as no report). The probe therefore **`chmod 0o777`s the workdir**
so the container can write its report (proven end-to-end in a real CodeBuild
project). The probe is also defensive: a `docker info` preflight runs first, and
if the daemon is genuinely unavailable (or the scan produces no report) it
records a **SKIP (pass)** rather than failing the build — mirroring how
VPC-requiring probes skip
when their infra is absent. Because
the UI API is a single Cognito-gated route `POST /op/{field}` with **no OpenAPI
spec**, ZAP's spider finds nothing to crawl, so the probe **seeds** the scan
with a minimal OpenAPI doc generated from `scripts/api_rbac_expectations.yaml`
(the same op source-of-truth the RBAC tests use — one authenticated request per
operation). Authentication reuses `scripts/rbac_common.py` (shared with
`test_api_rbac.py`): it mints a Cognito **ID token** and injects it on every
request via ZAP's `replacer`; the temporary `ADMIN_USER_PASSWORD_AUTH` app-client
flip is safe here because it happens on the probe's **own** throwaway stack, and
is always restored.

- **Passive baseline** (spider + passive rules, no attack payloads) runs every
  time. The **active scan** (real injection payloads) is opt-in via
  **`IDP_ZAP_ACTIVE=true`** — run it on demand/nightly, not on every MR, and only
  ever against these throwaway probe stacks.
- **WARN-only today:** `validate_zap_dast` reports alert counts (in the
  consolidated summary) and uploads the full HTML/JSON report to
  `s3://<sourcecode-bucket>/deploy/zap/…`, but never fails the build. Rule
  actions live in `scripts/sdlc/zap-rules.conf` (IGNORE/WARN/FAIL). Promote
  high-confidence rules to FAIL and flip the `# TODO promote` gate in
  `validate_zap_dast` once the baseline is triaged — the same maturity path SRT
  took.
- **Gating flag:** set **`IDP_TEST_ZAP=false`** to skip only this probe (the
  other probes still run).

**Lifecycle** (every probe): creates per-stack IAM/boundary → (for `requires_vpc`
probes) injects the persistent-test-VPC params → deploys with the probe's extra
CFN params → validates → captures CF failure events before teardown →
**always** tears down the IDP stack (in a `finally`). Each probe runs on its own
thread and opts that thread out of the shared suite's abort machinery
(`_thread_local.never_abort`), so the shared suite's deadline kill sweep can never
terminate a probe's in-flight deploy, and one probe failing never affects the
others or the already-completed shared-suite result.

### The persistent test VPC (why VPC probes are now quota-safe)

VPC-requiring probes (PRIVATE hosting, Jobs API) no longer stand up a throwaway
VPC per run. A **single persistent test VPC is owned by the pipeline
CloudFormation stack** (`scripts/sdlc/cfn/codepipeline-s3.yml`, parameter
`CreateTestVpc`, default `true`) and reused by every run. Its ids are handed to
CodeBuild as env vars (`IDP_TEST_VPC_ID`, `IDP_TEST_PRIVATE_SUBNET_IDS`,
`IDP_TEST_LAMBDA_SG_ID`, `IDP_TEST_APIGW_VPCE_ID`); `_test_vpc_params()` maps
them to the CFN params (`DeployInVPC`, `VpcId`, `PrivateSubnetIds` /
`LambdaSubnetIds`, `LambdaSecurityGroupId`, `ApiGatewayVpcEndpointId`) that a
`requires_vpc` probe injects at deploy time.

Because probes **reference** the VPC (never create/destroy/mutate it):
- **No VPC quota pressure** — the account's 5-VPC limit is never approached no
  matter how many VPC variants or concurrent pipelines run.
- **No per-run VPC churn** — the incident that removed the PRIVATE/VPC variant
  from CI, a throwaway VPC whose delete was blocked by leftover ENIs, cannot recur.
  A deleted stack's Lambda interfaces can still be left in the persistent VPC; a
  teardown hands the ones Lambda has not released to the next run's
  `cleanup_stale_lambda_enis` instead of failing (see the weekly Terraform VPC
  variant above).
- **Fully parallel** — VPCs no longer bound concurrency, so all probes run
  at once.

If the pipeline is deployed with `CreateTestVpc=false`, the VPC env vars are
empty and each `requires_vpc` probe **skips itself** (recorded as *skipped*, not
*failed*) — the no-VPC probes (GLOBAL, WAF) still run.

The NAT gateway in the persistent VPC carries a small standing cost
(~US$32/mo + data) — the deliberate trade for quota-safe, fully-parallel VPC
probes. The retired per-run VPC template
(`scripts/sdlc/apigw-hosting-test-vpc.yaml`) and the
`delete_apigw_test_vpc` / `cleanup_stale_apigw_test_vpcs` age-gated reaper are
retained for out-of-band/manual VPC testing.

### Concurrency budget

The launcher fans out to at most `IDP_PROBE_MAX_CONCURRENCY` probes at once
(default `DEFAULT_PROBE_MAX_CONCURRENCY = 8`, clamped to `[1, num_probes]`; a
malformed/≤0 override falls back to the default). Each probe deploys a full IDP
stack (+ IAM role/boundary) concurrently with the shared-stack deploy and any
other in-flight pipeline, so the cap still guards **bounded stack/IAM quota** —
but **VPCs no longer bound it** (one shared persistent VPC). The default is set
high enough to run the whole default table in parallel.

### Gating & implementation

**Gating**: the probes run only on the weekly variant-probe schedule, which carries
`IDP_RUN_PROBES=true`; the variable counts only on a scheduled pipeline.
`IDP_TEST_APIGW_HOSTING=true` is still honoured as a legacy alias that turns them on,
and a run it enables is held to the same probe-run timeout: on a project below 180
minutes it is refused, and the run is red, rather than launching the probes.
**Implementation** in `scripts/sdlc/codebuild_deployment.py`: `PROBE_VARIANTS`
(the table), `deploy_and_test_probe()` (one probe's lifecycle, incl. VPC-param
injection + skip), `run_variant_probes()` (the concurrent launcher),
`resolve_probe_concurrency()` (the budget), and `_test_vpc_params()` (env → CFN
params). Launched from `main()` on its own supervisor thread concurrently with
the shared-stack suite. Mock-based unit coverage:
`scripts/sdlc/tests/test_variant_probes.py` (quota cap, single-probe
lifecycle, abort isolation, VPC-param injection + skip, the hosting-variant
validators, consolidated summary) and `scripts/sdlc/tests/test_zap_dast_probe.py`
(ZAP probe registration, IDP_TEST_ZAP gate, OpenAPI seed, alert parsing,
WARN-only + always-restore).
**Duration**: ~20–30 minutes per probe (full nested-stack create + teardown);
all run in parallel by default.

### Adding a future variant

Add a `Probe(...)` row to `PROBE_VARIANTS` and supply a
`validate_fn(stack_name) -> {"success": bool, ...}`. Set `requires_vpc=True` to
get the persistent-test-VPC params injected automatically. Keep the
deploy+feature-smoke scope in mind (see above).

**Candidate future variants**: BYO S3 VPC endpoint
(`S3VpcEndpointIdOverride`/`…DnsNameOverride`), custom domain, `--govcloud`
(deploy-only where the account allows — an offline transform + region-aware
`cfn-lint` gate already exists as a fast-gate unit test; see the Gap Backlog).

---

## End-of-run summary (every pipeline, pass or fail)

Every run produces a report in the GitLab job log, uploaded to S3 and emailed via
SNS on failure. It has two layers:

- **A deterministic status table** listing every test — the build/publish step,
  each primary-suite step, and each deployment-variant probe — as passed / failed
  / cancelled / skipped / warning, with an **OVERALL: PASS/FAIL** verdict. It always
  renders, even if the AI layer is unavailable. A step that declines to run
  (no Amazon Textract Insights in the Region, no test set in the bucket,
  malware scanning disabled) returns `skipped_step(reason)` and is listed as
  skipped with that reason. A step that ran but could not verify all it checks
  (an unreadable or low Test Studio accuracy, a malware verdict that did not
  arrive in time) returns `warned_step(warning)` or a `warning` key and is listed
  as a warning. Neither a skip nor a warning fails the verdict; only a failed row
  does. A step that returns a bare `{"success": True}` is listed as passed, so a
  new skip or inconclusive path must use one of those two.
  An additional check inside `run_inference_test` whose output file is absent
  does not fail its step, but the step (3, 4, 5, 18 or 19) is listed as a
  warning naming the check that did not run, through `inference_step_result`.
- **An AI (Bedrock) narrative** on both pass and fail — a short PASS report, or a
  grounded root-cause analysis for an infrastructure or test failure.

The summary is uploaded **progressively** as steps complete (not just at the
end), so the result is available even when a run is long.

**Watching long runs.** The CodeBuild pipeline runs ~60–70 min and is not
time-capped. The GitLab monitor that watches it has credentials capped at 1 hour
(a hard AWS limit on role-chained sessions), so it **refreshes them mid-run** to
keep watching to ~110 min. If a run outlives that, the monitor hands off
gracefully — the pipeline finishes on its own and the authoritative result still
arrives via the S3 summary + SNS email. A failure detected at handoff fails the
GitLab job (it isn't masked by a green handoff), and a handoff with no verdict
yet posts to Slack as **⚠️ UNVERIFIED** rather than ✅ PASSED, because the job
exits 0 either way and "12/12 green" and "nobody watched the end" must not read
the same.

⚠️ **The 1h cap governs `after_script` too, and it cannot refresh.** The
runner's credential vendor mints the job's credentials *before* the job starts,
and `after_script` — which fetches the CodeBuild logs, pulls the S3 summary and
copies out the ZAP report — runs on those, not on the monitor's refreshed
session: that refresh rebinds this process's boto3 clients only. `after_script`
cannot re-assume the role itself either, since `sts:AssumeRole` needs live
credentials to call and by then it has none. So the **monitor** writes each
session it mints to `aws_after_script_creds.env` (at startup and on every
50-minute refresh, so the file always has ≥10 min of life left) and
`after_script` sources it before its first `aws` call. The file is `0600`, is
excluded from the deployment zip, is not an artifact, is gitignored, and is
removed as the job's last step.

Without that handover, whether the logs were captured at all was decided by how
long the deploy took, and the failure was mislabelled. The 2026-10-11 nightly
(job 30872567) went terminal `Succeeded` at 59 min with 12/12 tests passing, ran
62.6 min wall clock, and spent all 12 `list-action-executions` attempts
re-sending an expired token; the three nights before it ran 58.4–58.5 min and
resolved on the first attempt. Because the loop sent stderr to `/dev/null`, both
the artifact and the Slack post said "after 12 attempts (~60s)", which reads as
the eventual-consistency race the retry loop exists for. The loop now keeps its
stderr, stops immediately on a credential error instead of retrying one, and
names which of the two failures occurred.

---

## Test Studio Architecture

### Lazy Evaluation Design

Test Studio uses **lazy/on-demand evaluation** rather than automatic evaluation. This means metrics are only calculated when explicitly requested.

**Flow**:

1. **Test Run Creation**:
   ```bash
   idp-cli run-inference --test-set fake-w2
   ```
   - Creates DynamoDB record: `PK=testrun#{test_run_id}`, `SK=metadata`
   - Status: `QUEUED` → `RUNNING`

2. **Document Processing**:
   - Files processed through IDP pipeline
   - Each document: `ObjectStatus=COMPLETED`, `EvaluationStatus=COMPLETED`
   - Test run metadata: `Status=COMPLETE`, `CompletedFiles=N`
   - **Note**: `testRunResult` field does NOT exist yet

3. **Evaluation Trigger** (via CLI):
   ```bash
   idp-cli test-result --test-run-id <id> --wait
   ```
   - Invokes `TestResultsResolverFunction` Lambda with `getTestRunStatus`
   - Lambda detects `Status=COMPLETE` but no `testRunResult`
   - Sends SQS message to trigger evaluation
   - Returns `display_status=EVALUATING`

4. **Async Evaluation** (SQS worker):
   - SQS triggers same Lambda with `handle_cache_update_request()`
   - Calls `_aggregate_test_run_metrics()`:
     - Queries Athena for evaluation data
     - Calculates accuracy, precision, recall, F1, cost
   - Writes `testRunResult` to DynamoDB

5. **Polling for Completion**:
   - CLI polls `getTestRunStatus` every 10 seconds
   - When `testRunResult` exists, status changes to `COMPLETE`
   - CLI calls `getTestRun` to retrieve full results

**Why This Design**:
- Avoids expensive Athena queries on every batch completion
- Allows UI to show "EVALUATING" status while metrics calculate
- Evaluation only runs when results are actually needed

**CI/CD Implementation**:
```python
# Old approach (BROKEN): Direct DynamoDB polling
# This never triggered evaluation!
dynamodb.query(TableName=tracking_table, Key=...)

# New approach (WORKING): Use idp-cli test-result
run_command("idp-cli test-result --stack-name {stack} --test-run-id {id} --wait")
```

---

## Test Cleanup

### Bedrock Ingestion Job Cleanup
**Problem**: Discovery tests (Steps 9, 10) start Bedrock Knowledge Base ingestion jobs that take 30+ minutes. If the suite aborts at its deadline, or a failing run is torn down, cleanup can run while jobs are `IN_PROGRESS`, blocking stack deletion.

**Solution**: `cancel_bedrock_ingestion_jobs()` runs the SDK's
`kb_ingestion.quiesce_stack` (the same quiesce `idp-cli delete` runs):
1. Scans the stack and its nested stacks for `AWS::Scheduler::Schedule` and
   `AWS::Bedrock::DataSource`
2. Disables each schedule that starts an ingestion job, so it cannot start a new job
   between the stop and the data source's delete
3. Stops every running job on each data source and waits up to 15 minutes, listing
   the jobs again on every poll so a job started during the wait is stopped too
4. Then proceeds with stack deletion; nothing it fails at stops the delete

**IAM Permissions**: `scheduler:GetSchedule`, `scheduler:UpdateSchedule`,
`iam:PassRole` on the schedules' role, `bedrock:ListIngestionJobs`,
`bedrock:StopIngestionJob`

### Stack Deletion
- Cancels all Bedrock ingestion jobs
- Deletes nested stacks first (`APIRESOLVERSTACK`, `PATTERNSTACK`, `DOCUMENTKB`,
  `MULTIDOCDISCOVERYSTACK`)
- Deletes main stack
- Cleans up S3 buckets, DynamoDB tables, Lambda functions

### Startup reapers (converge leaks from interrupted prior runs)

Each run tears down its own stacks and buckets, but an interrupted teardown (e.g.
credentials expiring mid-cleanup) can leak them — and leaked test resources had
previously exhausted the account's IAM-role quota and piled up thousands of
buckets. To stay self-healing, every run first reaps **stale** leftovers from
prior runs — test VPCs, IDP stacks (and their IAM helper stacks), orphaned S3
buckets, BDA blueprints and projects, Textract Insights projects and blueprints,
and leaked IAM roles and managed policies — and expires diagnostics bundles past
their 30-day window. All but the BDA and Textract Insights reapers are
**age-gated**, so a concurrent pipeline's in-flight run is never touched; those
two are gated on their run's surviving stacks instead. A CloudFormation stack
delete removes none of a stack's Textract Insights projects or blueprints, and
`idp-cli delete --wait` removes them only when that delete is waited for and
succeeds (#2978); the blueprints count against the account's blueprint quota,
so the Textract Insights reaper is what takes those left by a run that died
before Step 18's own teardown.

**Every reaper that selects by name takes only names a test run gets.** A
candidate must open with a run prefix, `idp-MMDD-HHMMSS` (`_IDP_RUN_PREFIX_RE`
in `codebuild_deployment.py`), the name `generate_stack_name()` gives every
stack the harness deploys, optionally followed by `-<suffix>`. A stack, bucket,
role, policy, KMS key, BDA or Textract Insights resource whose name merely
opens with `idp-` is never a candidate, whatever its age and whether or not a
live stack owns it. The bucket reaper also sets aside the buckets `idp-cli` and
`idp-feature-cli` keep across runs (`CLI_BUCKET_NAME_PREFIXES`): the default
publish bucket `idp-accelerator-artifacts-<account>-<region>` and the
`idp-cli-config-*` bucket a custom configuration is staged in. Deleting the
publish bucket fails every concurrent publish in the account with a
`HeadBucket` 404, which is what the bucket reaper did when it took any old
`idp-` bucket no live run owned. `scripts/sdlc/tests/test_sweeps_reap_only_run_names.py`
runs the bucket, stack and apigw test-VPC reapers against moto with both kinds
of name present.

**The stack reaper deletes a run's `-iam` stack only once its main stack is
gone.** The main stack deletes through the `CFServiceRole` that the `-iam` stack
holds, and `delete_stack` only *starts* a delete. Deleting both in one pass
therefore removed the role while the main delete was still running, which left
the main stack `DELETE_FAILED` with no role to retry through. So the reaper asks
`DescribeStacks` about each stale `-iam` stack's main stack. When the main stack
is still deleting or deploying, or is complete but not yet past the age gate, the
`-iam` stack is deferred quietly to a later run. Keeping it also keeps the run's
prefix live for the IAM-role and IAM-policy reapers, which spares the role the
retry needs. When the main stack is in a state waiting will not resolve (any
`*_FAILED` state, or `REVIEW_IN_PROGRESS`), was `DELETE_FAILED` and was retried
this run, or its existence could not be established, the pair is printed as a
⚠️ and listed under `⚠️ IDP -IAM STACKS KEPT — MAIN STACK NOT GONE` in the run
summary. None of these is a sweep finding, so they do not fail the run. Only
the first kind needs a person (delete the main stack; the `-iam` stack goes on
a later run). A retry note that recurs night after night means the retry is
failing too. A run's own teardown, `cleanup_stack`, applies the same order:
after `idp-cli delete` it reads the main stack's status back with a bounded
wait, deletes the `-iam` stack only when the main stack is confirmed gone, and
otherwise keeps it and reports a teardown finding naming the stack, its status
and the reason, which fails that run. One `DELETE_FAILED` is retried first, once
and straight away: when every resource that failed to delete in that attempt,
nested stacks followed, is an IAM role that no longer exists
(`teardown_sweeps.deleted_roles_behind_delete_failure`). That is the shape a
throttled CloudFormation retry of `iam:DeleteRolePolicy` leaves after the role is
gone, which the service role refuses because a deleted role carries no
permissions boundary; a second delete completes it, and a finding after a failed
retry says a second delete was made. The kept `-iam` stack is then the reaper's
to delete once the main stack is gone.

**One stack is left standing at any age: `idp-ux-nightly`**, the name reserved
for a long-lived review stack that is updated in place rather than created per
run (`SWEEP_EXEMPT_STACK_NAMES` in `codebuild_deployment.py`). No name of that
stack carries a run prefix, so no reaper selects it. The stack and bucket
reapers also consult the set first, as a second line behind the run-prefix
requirement: without it a change to that pattern alone would let the stack
reaper delete the stack and its `-iam` pre-stack once they passed its age gate,
and the bucket reaper empty and delete its buckets, even with the stack up.
Those two are the only reapers that consult the set. The stack reaper skips `idp-ux-nightly` and its
pre-stack, `idp-ux-nightly-iam`, and no other stack: it asks only about
top-level stacks, so the stack's nested stacks never reach that check, and any
other top-level `idp-ux-nightly-*` stack is a stack of its own, which carries
no run prefix and so is not reaped either. The bucket reaper skips every bucket named
`idp-ux-nightly-*` by matching the name followed by `-`, which is how
CloudFormation names every bucket of the stack, since none of its templates
names one. So a lookalike such as `idp-ux-nightly2` is not counted as that
stack's by either reaper; it is left standing because it carries no run
prefix. Each of the two sets those names aside before its age gate
and before the run-prefix protection it applies, so its log line counts them as
not examined rather than as spared: its age gate would have kept some of them
anyway. Those gates keep an item the listing did not date and name it, on a
line of their own, as one whose age could not be established, so a resource of
that stack is counted on the long-lived line rather than named on that one.

The BDA, Textract Insights, IAM-role, IAM-policy, KMS-key and apigw test-VPC
reapers do not consult the set at all. Each deletes only names that carry a
run prefix, the first five only when that run has no surviving stack, and
`scripts/sdlc/tests/test_startup_sweep_outcomes.py` computes for every member
that no name opening with it carries one, and measures on each of those
reapers that none of those names is reaped with no run live. Those names
include the stack's BDA-as-OCR project, `idp-ux-nightly_OCR_StdOutput`, its
pre-stack's service role and, where the stack deploys a bastion host, that
host's role, `idp-ux-nightlyBastionHost-Role`, whose name has no separator at
all. The IAM-role and IAM-policy reapers pass over those names before their age
gates, as they do every name without a run prefix. The BDA reaper reads the
account's stacks only when a name it listed carries a run prefix, so a stack
listing that fails reports only the run-prefixed names it left undecided, and
nothing for a listing of that stack's names alone.

A stack deployed beside that stack under its default name carries no run
prefix either, so it is not reaped: a feature extension,
`idp-ux-nightly-feature-<id>`, the name `idp-feature-cli deploy` and a console
install from the web UI both propose, and the endpoints stack
`scripts/deploy-vpc-endpoints.py` deploys for a private network,
`idp-ux-nightly-VPCEndpoints`. The apigw test-VPC reaper takes only a run's
`<run stack>-apigw-vpc`, so it does not take an `idp-ux-nightly*-apigw-vpc`
stack either.

Two routes can still take part of that stack, or be thought to:

- Its CloudFront distribution and response headers policy are not at risk
  from another run's teardown (`idp-cli delete --force-delete-all`): a teardown
  acts only on the distributions and policy its own stack's resource list
  records, so another stack's are never candidates.
- The set protects names, not dependencies. A run's `-iam` service role and
  permissions boundary go at that run's teardown, which deletes every `idp-`
  role that names the boundary before the boundary itself, so a stack deployed
  under a run's boundary loses its own roles when that run ends. The region's
  API Gateway logging role is an account setting naming the
  `ApiGatewayCloudWatchRole` of the last stack to create one at `INFO` or
  `DEBUG`. A run's teardown and the IAM-role reaper both delete a run's copy,
  so if the setting names one, a stack running at `INFO` or `DEBUG` stops
  getting API Gateway logs once that copy is gone. CI deploys at `WARN`, which
  creates neither. So deploy the stack through its own `idp-ux-nightly-iam`
  pre-stack and boundary, or the shared boundary.

Two consequences follow. Nothing reaps a leftover of that stack's own — a
bucket an update orphaned, or the stack or its pre-stack left in
`DELETE_FAILED` — or a stack deployed beside it under an `idp-ux-nightly-*`
name, with the buckets and roles it retains, so each is removed by hand. And
naming another stack here means changing
the pinned set in `scripts/sdlc/tests/test_startup_sweep_outcomes.py` and its
entry in `scripts/tests/gate_exemptions.json`. A reaper added to Step 0 later fails
that same module until it either consults the set or is named there with its
reason for not doing so, so whether it can take that stack is decided when it
is written.

## Success Criteria

### Test Pass Criteria
- No step returns `success: False` (a skipped step or a warning does not
  fail the run; see the end-of-run summary below)
- No exceptions or errors
- Verification checks pass
- Expected outputs present

### Accuracy Thresholds
- **Test Studio (Step 7)**: Overall accuracy > 30% (at or below it is a warning,
  not a failure)
- **Agentic Extraction (Step 8)**: All 532 fund items extracted (100% completeness)

### Performance Thresholds
- **Total pipeline runtime**: < 60 minutes (with parallel execution)
- **Stack deployment**: < 25 minutes
- **Test execution**: < 35 minutes
- **Cleanup**: < 5 minutes

## Verification Methods

### Output Verification
- **Extraction**: Checks for specific extracted fields (e.g., `applicant_name`, `loan_amount`)
- **Classification**: Verifies classification results exist
- **Rule Validation**: Validates rule statistics (passed, failed, skipped counts)
- **Agentic Extraction**: Counts extracted items (e.g., 532 fund items)

### Status Verification
- **Document Status**: Confirms `ObjectStatus=COMPLETED`
- **Batch Status**: Verifies all documents in batch complete
- **Test Run Status**: Checks test evaluation status via Lambda invocation
- **Stack Status**: Ensures `CREATE_COMPLETE` or `UPDATE_COMPLETE`

### CLI Command Verification
- **Test Studio**: Uses `idp-cli test-result` to trigger evaluation and retrieve metrics
- **Discovery**: Monitors workflow execution via tracking table
- **Config Management**: Validates config upload, activation, and retrieval

## CLI Commands Reference

### Key Commands Used

```bash
# Deploy stack
idp-cli deploy --stack-name <stack> --admin-email <email> --wait

# Run inference tests
idp-cli run-inference --stack-name <stack> --dir samples/ --file-pattern <pattern>

# Test Studio workflow
idp-cli run-inference --stack-name <stack> --test-set <test-set> --number-of-files 3
idp-cli test-result --stack-name <stack> --test-run-id <id> --wait --timeout 600

# Test comparison (future)
idp-cli test-compare --stack-name <stack> --test-run-ids "id1,id2" --output-dir ./results

# Config management
idp-cli config-upload --stack-name <stack> --config-file <file> --config-version <version>
idp-cli config-activate --stack-name <stack> --config-version <version>
idp-cli config-sync-bda --stack-name <stack> --config-version <version>

# Discovery workflows
idp-cli discover --stack-name <stack> --dir samples/ --file-pattern <pattern>
idp-cli discover-multidoc --stack-name <stack> --dir samples/
```

### New CLI Commands (v0.5.6)

#### `idp-cli test-result`
Get test results for a specific test run. Triggers evaluation if needed.

```bash
# Get results immediately (may show evaluating status)
idp-cli test-result --stack-name my-stack --test-run-id fake-w2-20260409-123456

# Wait for evaluation to complete (recommended for CI/CD)
idp-cli test-result --stack-name my-stack --test-run-id fake-w2-20260409-123456 --wait --timeout 900

# Save results to JSON file
idp-cli test-result --stack-name my-stack --test-run-id fake-w2-20260409-123456 --wait --output-dir ./results
```

**Output**:
- Overall Accuracy, Precision, Recall, F1 Score
- Total Cost
- File completion statistics
- Test run metadata

**Output File** (when `--output-dir` specified):
- `<test-run-id>-result.json` - Full test results including all metrics

#### `idp-cli test-compare`
Compare metrics and configurations from multiple test runs.

```bash
# Compare two test runs
idp-cli test-compare --stack-name my-stack \
  --test-run-ids "fake-w2-20260409-123456,fake-w2-20260409-234567"

# Compare and save to files
idp-cli test-compare --stack-name my-stack \
  --test-run-ids "run1,run2,run3" --output-dir ./comparisons
```

**Output**:
- Side-by-side metrics comparison table
- Configuration differences between runs
- Cost comparison

**Output Files** (when `--output-dir` specified):
- `comparison-<timestamp>.json` - Full comparison data
- `comparison-<timestamp>.csv` - Metrics table (for spreadsheets)

---

## Monitoring and Debugging

### CloudWatch Logs
- **CodeBuild Logs**: `/aws/codebuild/<project-name>`
- **Lambda Logs**: `/aws/lambda/<function-name>`
- **Step Functions**: View execution history in console
- **Test Results Resolver**: `/aws/lambda/TestResultsResolverFunction`

### Tracking Table
- **Location**: DynamoDB table from stack output `DynamoDBTrackingTableConsoleURL`
- **Records**:
  - Documents: `PK=doc#{document_id}`, `SK=none`
  - Test Runs: `PK=testrun#{test_run_id}`, `SK=metadata`
  - Batches: `PK=batch#{batch_id}`, `SK=metadata`

### Common Failure Points
1. **Step 7 (Test Studio)**: Evaluation timeout - ensure `idp-cli test-result --wait` is used
2. **Step 8 (Agentic)**: Table parsing failures if OCR quality poor
3. **Steps 9-10 (Discovery)**: Ingestion job cleanup failures if permissions missing
4. **Step 4 (BDA)**: BDA sync failures or blueprint creation errors
5. **Step 11 (test-compare)**: Requires TestResultsResolverFunctionArn in stack outputs
6. **Several failed steps**: they share one stack, so look for one cause behind them before treating each as separate

### Debugging Test Studio Issues

If Test Studio test fails:

1. **Check test run exists**:
   ```bash
   aws dynamodb query --table-name <tracking-table> \
     --key-condition-expression "PK = :pk AND SK = :sk" \
     --expression-attribute-values '{":pk":{"S":"testrun#<test-run-id>"},":sk":{"S":"metadata"}}'
   ```

2. **Manually trigger evaluation**:
   ```bash
   idp-cli test-result --stack-name <stack> --test-run-id <id> --wait --timeout 900
   ```

3. **Check Lambda logs**:
   - CloudWatch Logs: `/aws/lambda/<stack>-TestResultsResolverFunction-*`
   - Look for SQS message sending and metric aggregation

4. **Check SQS queue**:
   ```bash
   aws sqs get-queue-attributes --queue-url <TEST_RESULT_CACHE_UPDATE_QUEUE_URL> \
     --attribute-names ApproximateNumberOfMessages
   ```

---

## TODO / Gap Backlog

Remaining CI test-coverage gaps, ranked. Nothing here is blocking; these are
follow-ups to harden the pipeline against regressions on `develop`. Several
earlier gaps are **already closed** — see "Done (this cycle)" at the end.

The full unit/package gate (`make test`, 34 auto-discovered roots) is green.
What's left below is mostly integration/e2e depth plus a few cheap fast-gate
additions.

### Fast-gate additions (cheap, no live AWS account needed)

- [x] **`--govcloud` transform + cfn-lint gate (unit-level).** `GovCloudTemplate
      Transformer` runs against the committed `template.yaml` and the result is
      linted with real `cfn-lint --region us-gov-west-1`, asserting zero **E3006**
      ("resource type does not exist in region"). Fails the gate if a
      GovCloud-unsupported resource (CloudFront, Lambda Function URL, etc.) is
      reintroduced — strictly stronger than the transformer's own hardcoded
      resource check. Offline/no-credentials. See
      `lib/idp_sdk/tests/unit/test_govcloud_template_transform.py::test_real_
      template_passes_govcloud_region_cfn_lint`. *(Note: the raw repo template
      carries SAM short-form tags, so a full lint of the **published/SAM-baked**
      template still needs the publish pipeline — deferred to the integration
      tier.)*
- [x] **`--headless` template-transform smoke.** Closed at two tiers after this
      gap shipped a headless template CloudFormation rejects outright — the
      `SuppressAdminInvite` condition referenced the `AdminEmail` parameter the
      transform removes, so for six weeks every headless deploy died at
      validation (`Unresolved dependencies [AdminEmail]`) before creating a
      single resource. **Fast gate (offline, no AWS):**
      `test_headless_transform_leaves_no_unresolved_parameter_reference`
      (structural — no surviving `Ref`/`Fn::Sub` in Conditions/Rules/Outputs may
      point at a removed parameter) and
      `test_real_template_headless_has_no_cfn_lint_errors` (zero `Error`-level
      findings; warnings stay ungated since headless legitimately leaves unused
      conditions and unreachable `Fn::If` branches). Note the pre-existing
      headless lint probe gates only `E3006`, which is exactly why an `E1020`
      slipped through. **Integration tier:** `validate_headless_template`
      transforms the *packaged* `.aws-sam/idp-main.yaml` and validates it via
      real CloudFormation `ValidateTemplate`, closing the source-vs-packaged gap
      the offline tests cannot (SAM expansion, nested-stack URLs). Costs one S3
      put + one API call — it reuses the template the publish step already built.
      A full headless *deploy* e2e now exists as an ON-DEMAND runner rather
      than a CI job: `make transform-deploy-test-headless` /
      `-govcloud` (`scripts/sdlc/transform_deploy_test.py`) deploy the
      TRANSFORMED template via the documented `idp-cli deploy
      --headless|--govcloud --from-code .` path, assert each transform's
      structural promises, and process a real sample document. Deliberately
      not wired into CI (~1h+ per variant); the validators and result shape
      already match the probe framework so wiring in is additive. See
      `.claude/skills/transform-deploy-test/SKILL.md`. ⚠️ A COMMERCIAL `govcloud`
      run does NOT prove GovCloud behaviour (partition ARNs, model
      availability, the BDA project rejection) — that needs
      `REGION=us-gov-west-1` against a GovCloud account, which the runner
      supports unchanged. The real-GovCloud `--govcloud` run is wired into
      GitLab as three jobs on the GovCloud runners (`govcloud_deploy`,
      `govcloud_test`, `govcloud_teardown`), split because those runners'
      credentials last one hour and a whole run takes longer, after a fourth,
      `govcloud_build_images`, on the privileged commercial `sandbox:amd64`
      runner, which builds the container images the deploy publishes through
      `IDP_PREBUILT_IMAGES`, because the GovCloud runners cannot run Docker.
      When a GovCloud test is requested (a release candidate, a release, or
      on request), `govcloud_prepare` starts the child pipeline by itself and
      the image build runs there with no GovCloud access; after it succeeds,
      `govcloud_test_request` asks the GovCloud testers in Slack to press the
      manual `govcloud_validation` in that child, which starts the GovCloud
      jobs as the person who presses it. Automation never presses it. Not a
      gate (see "GovCloud test request"). For when the child pipeline cannot
      run, the hand-run `--govcloud` transform deploy test,
      `make transform-deploy-test-govcloud REGION=us-gov-west-1` from a host
      with Docker and GovCloud credentials, stays the fallback.
- [x] **Register the `pytest.mark.unit` marker repo-wide.** A minimal repo-root
      `pytest.ini` registers the `unit` / `integration` markers, so the ~12
      per-Lambda/resolver dirs without their own config no longer emit
      `PytestUnknownMarkWarning`. Suites with their own `pytest.ini` are
      unaffected (closer config wins).

### Integration / e2e depth (need the CI account; run in the CodeBuild suite)

- [x] **Jobs API deploy e2e (deploy + feature-smoke).** A deployment-variant
      probe (`jobsapi`): deploys the STANDARD template with `EnableJobsApi=true`
      against the persistent test VPC and asserts the Jobs API deployed
      (`validate_jobs_api`), then calls the private API from inside the VPC
      through a throwaway Lambda (`scripts/sdlc/jobs_api_probe.py`), which
      checks the create, get, not-found, bad-request, server-error and
      no-token answers. *Deploy + API smoke only* — nothing is uploaded, so
      doc-processing through the Jobs API path is still not exercised, and the
      deeper `scripts/e2e_test_headless.py` flow remains a follow-up. NOTE: this probe
      exercises the additive `EnableJobsApi` CFN parameter, **not** the
      `idp-cli deploy --headless` template transform — a `--headless` *deploy*
      probe is a separate follow-up (see below).
- [x] **APIGW hosting: GLOBAL variant + HTTP smoke + the CSP on the wire.** The
      GLOBAL/no-VPC APIGW hosting probe deploys `WebUIHosting=APIGateway` +
      `ApiGatewayVisibility=GLOBAL` and does a real HTTP `GET` of the served UI
      (`validate_apigw_global_hosting` asserts HTTP 200 from the execute-api
      `/api` URL, proving the S3-proxy path returns bytes). It is also the **only
      wire-level check of the Web UI's Content-Security-Policy in this hosting
      mode**: that policy is a static API Gateway response-parameter value whose
      interior contains single quotes, and no offline check can prove the service
      strips only the outer pair. The probe therefore asserts the response carries
      a CSP, that `'self'` survived quoted among the `script-src` sources, that
      the header does not still begin with a leftover static-value quote (which
      would make the first directive invalid, so `script-src` would fall back to
      `default-src 'self'` and the policy in force would not be the one written),
      that `script-src` has not regained a blanket `https:`, and that neither
      `script-src` nor `style-src` (or `default-src`, when `style-src` is absent),
      nor any `-elem` or `-attr` variant of either that the header sends,
      names any source other than quoted keywords and the UI's own origin, because
      the Web UI loads its scripts and styles, the editor bundle included, from its
      own origin only. Both mis-parse shapes return HTTP 200 with a header
      present, so the earlier status-code-only assertion could not see them. Run
      against a stack deployed from 0.7.0, which still lists a
      third-party host in both directives, the probe fails and names that host;
      the probe checks the policy of the release it ships with, and such a stack
      passes once it is updated. The template-side companion
      is `scripts/tests/test_csp_policies_in_sync.py`, which keeps this mode's
      policy equal to the CloudFront one.
- [ ] **Upgrade-in-place test. (HIGH VALUE.)** Deploy the previous released
      version, then update the stack to the current build, then smoke. This is the
      gap that would have caught the pricing-units rollback deadlock and the
      GSI-projection-immutable issues. No current test exercises an update path.
- [ ] **Deepen e2e assertions.** Most steps assert `status==COMPLETE` /
      sections-exist. Broaden to assert expected field *values* from the known
      sample docs (e.g. `samples/lending_package.pdf`) — near-zero added runtime,
      catches silent accuracy regressions.
- [ ] **`save_reporting_data` reporting-path e2e.** Unit tests were mocked off real
      AWS; there is no e2e that actually exercises the Glue/Athena reporting write
      path end-to-end.
- [ ] **CloudFront (default) hosting HTTP smoke.** The shared-stack suite deploys
      with CloudFront hosting but never HTTP-smokes the CloudFront URL.

### UI

- [ ] **Browser/e2e UI test (Playwright) against a deployed stack.** Today only
      vitest units run (jsdom, no browser). A thin smoke (login → list docs → open
      a doc) would catch integration/auth regressions the units can't.

### Quarantined test roots — promote when unblocked

Tracked in `scripts/run_all_tests.py` (`QUARANTINE`). Correctly excluded today,
but revisit:

- [ ] `src/lambda/ocr_benchmark_deployer` — needs `huggingface_hub` as a test dep.
- [ ] `scripts/test_api_rbac.py` — the live RBAC harness (not a pytest suite);
      leave excluded unless refactored.
- [ ] `samples/lambda-hook-inference/GENAIIDP-chandra-ocr-hook` — `test_local.py`
      is a manual run script; leave excluded or convert to real tests.
- [ ] `lib/idp_sdk/idp_sdk/_core` — source tree with helper modules named
      `test_*`; leave excluded (not tests).

### Done (this cycle — no longer gaps)

- [x] **Pipeline hooks end-to-end.** Added as Step 14: deploys a real hook
      Lambda, registers it at `preprocessing` + `postprocessing` in a dedicated
      config version, and asserts the dispatcher invoked it AND that its
      `updatedDocument` reached the persisted document. Previously **no** hook
      point had live coverage.

- [x] **Dynamic security testing (DAST).** OWASP ZAP scan of the deployed UI API
      added as the `zapdast` deployment-variant probe — authenticated scan seeded
      from `api_rbac_expectations.yaml`, WARN-only, report to
      `s3://…/deploy/zap/…`. Requires `PrivilegedMode: true` on `app-sdlc`.
      Complements SRT (static) + RBAC (authorization) with injection/headers/TLS
      coverage. *(feature/zap-dast-ci-probe)*
- [x] **Mandatory AppSec API security test cases.** Extended the live API harness
      (`make api-test`, CodeBuild Step 12) with the AppSec checklist suites:
      IDOR/BOLA (2.1), token expiry + logout revocation (2.3/2.4), deleted-resource
      inaccessibility (2.5), input validation (3, tolerant→strict), and TLS
      downgrade/cleartext (4). Implemented in `scripts/api_security_cases.py` with
      unit tests; threat entries AUTH.T09–T11. The stateless-JWT post-logout reuse
      is surfaced as a documented gap (GAP-SEC-LOGOUT). *(feature/zap-dast-ci-probe)*
- [x] `idp_common` `-m "unit"` filter → `-m "not integration"` (recovered ~810
      silently-skipped tests; fixed 28 rotted tests). *(PR #493)*
- [x] Missing package/Lambda suites added to `developer_tests` via
      `make test-packages-cicd` (~665 tests). *(PR #494)*
- [x] `check-arn-partitions` (GovCloud ARN guard) wired into `lint-cicd`. *(PR #494)*
- [x] API RBAC: static scan in the MR gate + live harness as CodeBuild Step 12.
      *(PR #494)*
- [x] SRT security scan runs on every branch pipeline in `fast_checks`, in
      parallel with the deploy rather than ahead of it; its verdict is reported
      beside the deploy's. *(PR #494)*
- [x] Deployment-failure AI root-cause summary (incl. Step 4b) + failure email
      (`FailureNotificationEmail` SNS). *(PR #494)*
- [x] `make test` auto-discovers all test roots; a new/unregistered test dir
      hard-fails so suites can't be silently skipped. *(PR #495)*
- [x] Fixed the Step Functions execution-view "Running vs Failed" resolver bug and
      `save_reporting_data` stale/real-AWS tests; both promoted into the gate.
      *(PR #495)*
- [x] CodeBuild role granted EC2/VPC permissions for the Step 4b hosting test.
      *(PR #497)*
- [x] Stopped `idp_sdk` `test_create_config` writing a stray `config.yaml` to the
      repo root. *(PR #498)*
- [x] Generalized the single APIGW hosting test into the **deployment-variant
      probe framework** (`PROBE_VARIANTS` table + `run_variant_probes` launcher +
      `resolve_probe_concurrency` quota budget), with mock-based unit tests in
      `scripts/sdlc/tests/`. *(fix/ci-variant-probe-framework)*
- [x] Repo-root `pytest.ini` registering the shared `unit`/`integration` markers
      (silences `PytestUnknownMarkWarning` in ~12 per-Lambda dirs).
      *(fix/ci-variant-probe-framework)*
- [x] Real `cfn-lint --region us-gov-west-1` E3006 gate on the transformed
      committed template (offline fast-gate unit test).
      *(fix/ci-variant-probe-framework)*
- [x] **Persistent pipeline-owned test VPC** (`codepipeline-s3.yml`,
      `CreateTestVpc`) reused by every run → VPC-requiring probes are quota-safe
      and fully parallel; no per-run VPC create/destroy or ENI leaks.
      *(fix/ci-variant-probe-framework)*
- [x] **Three new probes** — WAF-enabled (IP allow-list), PRIVATE APIGW hosting,
      and the Jobs API (`EnableJobsApi=true`) — added to `PROBE_VARIANTS` (all default-on), plus
      `DEFAULT_PROBE_MAX_CONCURRENCY` raised so the whole table runs in parallel.
      *(fix/ci-variant-probe-framework)*
- [x] **Every-run consolidated summary** (`build_consolidated_summary`) listing
      publish + every primary step + every probe with status + OVERALL PASS/FAIL,
      always rendered to the GitLab log and uploaded to S3/SNS; Bedrock now writes
      a grounded report on **pass as well as fail**.
      *(fix/ci-variant-probe-framework)*
- [x] **Startup reapers for leaked test stacks, IAM roles, and buckets** —
      age-gated and concurrent-run-safe, so an interrupted cleanup can't exhaust
      the account's IAM-role quota or pile up buckets again.
- [x] **Handoff FAIL verdict** — the monitor fails the GitLab job when the
      summary shows OVERALL: FAIL, instead of exiting green.
- [x] **Progressive summary upload** — a current result reaches S3 before the
      monitor handoff even when a run is long (fixed a finished run showing "No
      summary found").
- [x] **Mid-run monitor credential refresh** — the monitor refreshes its
      1h-capped credentials to watch long runs to ~110 min. *(Needs a live >1h
      run to fully validate.)*
- [x] **`after_script` credential handover** — the monitor persists each session
      it mints so the log/summary capture no longer depends on the job
      finishing inside its own 1h credential window. Pinned by
      `scripts/sdlc/tests/test_after_script_log_capture.py` and
      `test_credential_refresh.py`. *(Needs a live >1h run to fully validate.)*
- [x] **Credential failures are not reported as eventual consistency** — the
      CodeBuild-id resolve loop keeps its stderr, stops rather than retrying an
      expired token, and the artifact names which failure it was.

---

## Related Documentation

- [CHANGELOG.md](../../../CHANGELOG.md) - Feature changes and test additions
- [CLAUDE.md](../../../CLAUDE.md) - Project architecture and build commands
- [docs/test-studio.md](../../../docs/test-studio.md) - Test Studio user guide
- [scripts/sdlc/cfn/README.md](../cfn/README.md) - SDLC infrastructure setup
- [scripts/sdlc/cfn/codepipeline-s3.yml](../cfn/codepipeline-s3.yml) - CodeBuild IAM permissions

