---
title: "Release Validation Records"
description: "One record per release of the tests that need a real deployed stack"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Release Validation Records

This page answers which tests that need a real deployed stack were run against each
release, and what they found.

One record per release, capturing **every test that needs a real deployed stack** — the tiers
that cannot run in the CI pipeline and therefore do not appear in any build log. Each record
is written once and never overwritten.

If you are evaluating whether to deploy or upgrade to a given release, this is the record of
what was actually exercised against live AWS infrastructure, and what was found.

This directory covers **validating** a release. For how a release is **published** to S3,
including the failure and recovery paths, see the [Release Runbook](../release-runbook.md).

| Release | Verdict | Record |
|---------|---------|--------|
| **v0.7.1** | ⚠️ No defect blocks the release; the defects traced to this release are fixed on `develop` for the next release, except the main template's size, 245 bytes below CloudFormation's limit, which is filed. The six deploy variants (tenant isolation 23 of 23), both transforms, the CloudFormation upgrade from 0.7.0 (one changed value), the Terraform upgrade of the published module and its CloudFormation-denied deployments (standard and headless) all pass; the release A/B is flat on accuracy at −0.2% cost; 4 of 4 security gates pass and `make test` has no failures. The AWS Continuum penetration test confirmed 4 findings, none Critical or High: 3 fixed and 1 accepted ([`continuum.md`](../../security/test-results/0.7.1/continuum.md)). Also fixed: the incomplete Korean catalog, the Test Studio annotation editor's profile for managed test sets, and the Terraform upgrade test's rules. `make dep-audit` fails on advisories published after the release (fixed on `develop`). Reporting writes lost under storage throttling are fixed on `develop`. The migration from `genai-idp-terraform` to the published module passes. The benchmark refresh is trimmed: 3,659 runs on the published build (37 not completed, none from this release's code), the configuration guidance and models table regenerated, Blueprint mode measured for the first time, 21 of 25 problem-set Findings re-measured (2 confirmed, 19 rewritten), and seven studies and four problem-set benchmarks left on older data. Tier N NOT RUN (no pre-publish run possible) | [v0.7.1.md](./v0.7.1.md) |
| **v0.7.0** | ⚠️ No functional defect found; the AWS Continuum penetration test confirmed 11 findings, and with the 3 it could not validate, 12 are fixed for 0.7.1 and 2 accepted ([`continuum.md`](../../security/test-results/0.7.0/continuum.md)); none is Critical or High, and 0.7.0 deployments should upgrade to 0.7.1 when it is released. Every tier ran except the benchmark guidance refresh (F2/F3, not run by decision for cost). The six deploy variants (tenant isolation 23 of 23), both transforms, the CloudFormation upgrade from 0.6.18 with and without an extension installed, the Terraform upgrade, migration and CloudFormation-denied deployment of the published module all pass; the release A/B is flat on accuracy at −1.4% cost; 4 of 4 security gates pass. `make test` fails at the tag on three generated-file tests the release tag invalidated (fix open) | [v0.7.0.md](./v0.7.0.md) |
| **v0.6.18** | ✅ Ship — a **reduced battery, by decision**, for a patch release whose code was exercised before publication (both CIs including the integration tests, the offline gates with all 11 coverage trees green, a live CloudFormation upgrade, the RBAC suite, the SDK integration tests 13/13, and two live Terraform upgrades on builds of the fix). Against the **published** artifact all four security gates pass with the same counts as v0.6.17, the six deploy variants (tenant isolation 23/23) and both transforms pass, and the 378-run A/B shows **0 regressions** with 189/189 completed each side; the Bedrock LLM OCR runaway that failed on v0.6.17 occurred twice on v0.6.18 and both runs completed (#2505). The Terraform parity gate is red on a parity-tool defect, not a module defect, fixed after release in #2531. Open and informational: the runaway OCR page is still not flagged and doubles that document's cost, and the Jobs API stack test does not reach the changed error responses. Tiers G (browser UX, extension not connected), J, L and F2/F3 not run | [v0.6.18.md](./v0.6.18.md) |
| **v0.6.17** | ⚠️ Superseded by the 0.6.18 patch release, which fixes every defect found — a short record by decision. Against the **published** artifact the six deploy variants (tenant isolation 23/23), both transforms, the CloudFormation upgrade from 0.6.16 (20 minutes, no consistent change in extracted values), all four security gates, every offline gate including `make test`, and the `genai-idp-terraform` migration (25 phases) pass, and all 11 coverage trees are measured with the ratchet green. What did not: one of 189 A/B runs failed, a page with ~959,000 spaces timing out classification on a quadratic regex new in this release (#2505); an **in-place Terraform upgrade from 0.6.16 fails at `terraform plan`** with a dependency cycle (#2522); the AWS Continuum penetration test confirmed 17 findings, 15 fixed and 2 accepted; a threat-model re-review led to six more changes; and a repeated W-2 value landed on the wrong row (#2504). Tier G (browser UX) NOT RUN, and the F2/F3 guidance refresh not run by decision | [v0.6.17.md](./v0.6.17.md) |
| **v0.6.16** | ⚠️ Ship with two product defects for a patch release — **every tier has a result** against the **published** artifact, including the three Terraform tiers new to this record. The 342-run A/B shows **0 regressions**, recall and cell accuracy identical over the same 23,370 compared cells, and advanced-mode extraction about half the cost on 100-row documents. The CloudFormation upgrade from 0.6.15 completed first time with no consistent change in extracted values, all four security gates pass, and the `genai-idp-terraform` migration passed all 26 phases. The two defects are both in paths this release adds or changes: a document **sent back from review, or reprocessed from a step, is scored at 100% confidence and completes unreviewed**, because the tracking table does not persist the page's OCR-confidence location; and an **in-place Terraform upgrade drops one inline policy from the state machine's role** until a second apply. `make test` fails at the tag on five story-catalogue tests that also failed on `develop`, and several test tools needed local fixes to run. Both defects are fixed on `develop` and verified live; a third, `idp-cli reprocess --profile` selecting no configuration profile, was found while verifying them and is fixed too | [v0.6.16.md](./v0.6.16.md) |
| **v0.6.15** | — | **No release-validation record was published for this release.** This table therefore says nothing about which live tiers were or were not exercised against v0.6.15. | — |
| **v0.6.14** | ✅ Ship — **all 8 tiers have a result** against the **published** artifact, with the new tenant-isolation variant passing 23/23 checks in a `TenantIsolationMode=Strict` stack; 12 findings, 4 issues filed. The 342-run A/B shows **0 regressions, 0 improvements**, recall and cell accuracy identical over the same 23,370 compared cells, and the split asymmetry v0.6.13 left open did not appear on v0.6.14. All five product defects the v0.6.13 record filed are fixed. The finding that matters most is in the upgrade path: the first `update-stack` failed when the container-image build did not finish within its custom resource's budget, and its **rollback failed too**, needing a manual `continue-update-rollback`; the second attempt completed in 25 minutes with no consistent change in extracted values. Two new Test Studio defects are filed (#1816, #1817). The guidance refresh (F2–F4), re-run in part after a host restart, is in [#1823](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/pull/1823) | [v0.6.14.md](./v0.6.14.md) |
| **v0.6.13** | ✅ Ship — **all 8 tiers ran** against the **published** artifact, the first record in which the browser UX review (tier G) ran at all; 13 findings, 7 issues filed. The 342-run A/B shows **0 regressions, 0 improvements**, recall and cell accuracy identical over the same 23,370 compared cells; the upgrade applied in 23 minutes with no consistent change in extracted values; the guidance refresh **completed** (31 sets, 3,368 rows, $2,077.09) with unsuccessful rows down from 0.80% to 0.45%. Two product defects are in features this release adds: re-extracting one section in the Test Studio editor rewrites the class of every section in the document (#1672), and packet-granularity classification with page images fails 18–20-page packets on the shipped classification model (#1676) — in the configuration the release's first classification-variant measurement shows is otherwise the more accurate and cheaper one. The #1488 fix holds only partly: 2 of 190 large-document runs still fail in the confidence step, against 15 of 190 | [v0.6.13.md](./v0.6.13.md) |
| **v0.6.12** | ✅ Ship — **7 of 8 tiers pass** against the **published** artifact; tier G (browser UX) NOT RUN for want of a browser is the only tier not done, and tier F is **complete** (the A/B plus the full guidance refresh — 29 result sets, 3,248 scored rows from 2,488 runs, $1,970.55). 16 findings. The A/B over 342 runs shows **0 regressions, 0 improvements, 0 failures either side**, cost +0.1% and wall −0.5%. Two findings matter most, and neither is visible in the A/B. The upgrade **reproducibly changes extracted values** — six Payslip statutory-tax amounts change sign and a section populates one field fewer — while the aggregate diff *hides* it, because the upgrade moved less than two same-version control runs differ from each other. And in simple mode with `assessment: separate`, the separate confidence pass **discards a fully extracted document** on large inputs (17 runs, #1488), scoring `completeness_recall` 1.000 on every one of them. Also: Claude Sonnet 5.5, new here, returns 2–10 rows of 400 on 13 of 133 runs (#1494); on the real labelled corpus simple mode beats advanced at half the cost; and the lowest-covered tree is now `api_resolvers` at 71.01%, the layer this release moved every document read behind | [v0.6.12.md](./v0.6.12.md) |
| **v0.6.11** | ✅ Ship — **7 of 8 tiers pass** against the **published** artifact (UX review NOT RUN, no browser on the host); 18 findings, **none introduced by this release**. Two passes in one record: a prerelease pass, then a published-artifact pass that closed both items the first deferred. The 342-run A/B shows **0 regressions, 0 improvements**; the upgrade changed nothing in extracted values (control-verified); the guidance refresh **completed** — 2,628 runs / 4,794 rows, the first full one since v0.6.7. Most consequential finding is pre-existing: on an 800-row document in simple mode the **shipped default returns 335 of 800 rows while reporting success 13/13**, and advanced mode returns 800/800 for every selectable model | [v0.6.11.md](./v0.6.11.md) |
| **v0.6.9** | ✅ Ship — 11 of 12 tiers pass (UX review NOT RUN, no browser available); 2 findings in the solution, both fixed — including the optional deployment role being unable to create the solution's first nested stack, found and fixed here | [v0.6.9.md](./v0.6.9.md) |
| **v0.6.8** | ✅ Ship — 18 of 18 tiers pass (typecheck baseline unchanged); 4 findings, none in shipped product code — one account quota, three test-tooling (two false-red gates, one unrepeatable test) | [v0.6.8.md](./v0.6.8.md) |
| **v0.6.6** | ✅ Ship — 14 of 14 tiers pass; 3 findings, none in shipped product code | [v0.6.6.md](./v0.6.6.md) |

<!-- APPEND NEW ROWS ABOVE THIS LINE (newest first). -->

## Producing a record

The whole battery is driven by one request to the assistant — e.g. *"validate the 0.6.8
release"* — via the
[`release-validation`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/release-validation/SKILL.md)
skill, which fixes the tier list below, the order, the stacks, the redaction rules, and the
two PRs that carry the results. The per-tier make targets remain runnable on their own.

## What is covered

| Tier | What only a live stack can prove | Make target |
|---|---|---|
| Offline suites, lint, typecheck, dependency audit | — (recorded here for completeness) | `make test` · `make lint-cicd` · `make typecheck` · `make dep-audit` |
| Build + package | the published template lints and validates | `python3 publish.py …` |
| SRT (SAST + deps) | — | `make srt-scan` |
| RBAC static + dynamic | that every API operation's authorization is enforced by the *deployed* resolver, per Cognito group and config-version scope | `make api-test STACK_NAME=…` |
| ZAP DAST | that the deployed API surface has no exploitable HTTP-layer finding | `make stacktest-zap STACK_NAME=…` |
| UX review (browser) | that a person can complete each web-UI flow against this build, and how it feels doing so — the only tier that opens a browser | `make ux-test STACK_NAME=…` |
| Deploy variants (APIGateway GLOBAL / PRIVATE, WAF, Jobs API, tenant isolation) | that each hosting/parameter combination actually creates and serves, and that `TenantIsolationMode=Strict` keeps tenants apart | `make stacktest-hosting-global` · `-waf` · `-hosting-private` · `-jobsapi` · `-tenancy` |
| Template transforms (`--headless`, `--govcloud`) | that a **transformed** template deploys and processes a document — the only tier that can | `make transform-deploy-test-all` |
| Seller Entitlement Service e2e | that the service deploys into a seller account and refuses correctly | `make stacktest-seller` |
| In-place upgrade (X→Y) | that a customer's existing stack survives `update-stack` without rollback **and keeps working** | see [`test-upgrade`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/test-upgrade/SKILL.md) |
| In-place upgrade with an extension installed (X→Y, before the publish) | that updating the main stack before its extension is refused and rolls back, and that the documented order keeps the extension, the data and the users | `make stacktest-cfn-upgrade STACK_NAME=… TO_TEMPLATE_URL=…` |
| Release benchmark A/B | accuracy / completeness / cost / latency vs the previous published release | `make benchmark-release` |

Every method above, plus the layers that *do* run in CI, is described in
[Testing](../testing.md) — this table is only the live-stack subset.

Note the entry point in the first row. `make test` is the local way to run the offline
suites; the targets a pull request actually runs are `make test-cicd -C
lib/idp_common_pkg` and `make test-packages-cicd`. Run the row as written for a
release, but do not read a green pipeline as having covered it, because the two sets
differ in both directions. `make typecheck` is whole-repository where CI runs
`make typecheck-pr` over the files a branch changes, so that half is genuinely
stricter here. The **test** half is not: every suite `make test` runs is now also in
one of the two CI targets, and CI additionally runs one directory `make test`
excludes. `make test-list` prints the split, and `docs/testing.md` records which
targets a pull request runs.

Two companion records hold the detail this one summarises:

- **Security** — the redacted per-test snapshots (SRT, ZAP, RBAC static + dynamic, and AWS Continuum when it was run) live in
  [`security/test-results/<version>/`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/tree/develop/security/test-results).
- **Benchmarks** — the release-vs-release A/B lives in the
  [Release Benchmark Audit Trail](../benchmarking/releases/README.md).

## Redaction

These records are **public-safe by construction**: account IDs, VPC/subnet/security-group
ids, API hostnames, Cognito pool ids, stack physical ids and local paths are replaced with
placeholders (`<ACCOUNT_ID>`, `<VPC_ID>`, `<API_HOST>`, …). Raw logs stay in gitignored
`scratch/`. Never paste a raw probe log into this directory — the same rule the
[security curator](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/curate-security-results/SKILL.md)
enforces mechanically.
