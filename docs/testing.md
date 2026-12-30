---
title: "Testing"
description: "Every test layer and tier in this repo, what it proves, and whether CI runs it"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Testing

Every test layer and tier in this repository: what it proves, how to run it, whether
CI runs it for you, and where its results are recorded. This is a map of the tiers,
not an index of individual test functions — there are thousands of those across
hundreds of test modules, and one added inside a suite that already runs needs no
change here. `make test-list` enumerates the suites themselves, and the section on
[what `make test` does not run](#suites-make-test-does-not-run) is the one place the
suite-level exceptions are written down. If you are looking for **what a given
release was actually validated against**, that is the
[Release Validation Records](./release-validation/README.md); this page describes the
methods, not any particular run of them.

The organising fact: **most of what protects this repo runs on every pull request,
but the tiers that need a deployed stack cannot.** Roughly a dozen methods below run
only when a person asks for them, which is why each one has a written procedure and a
record of its last run.

## The layers at a glance

| Layer | Needs AWS? | Runs in CI? | Entry point |
|---|---|---|---|
| [1. Offline test suites](#1-offline-test-suites) | no | ✅ both CIs, but through two other targets — see below | `make test` |
| [2. Static gates](#2-static-gates-lint-types-and-hand-written-scanners) | no | ✅ both CIs | `make lint-cicd` · `make typecheck` · `make terraform-check` · `make images-smoke` |
| [3. Web UI unit tests](#3-web-ui-unit-tests) | no | ✅ both CIs | `make ui-test` |
| [4. Security scanning](#4-security-scanning-sast-and-sca) | no | ✅ both CIs (`dep-audit` nightly and when a dependency file changes) | `make srt-scan` · `make dep-audit` |
| [5. Integration smoke suite](#5-integration-smoke-suite-ci-only) | **yes** | ⚠️ GitLab **scheduled** (primary suite nightly) + manual button — not a merge gate | pipeline `integration_tests` |
| [6. Live-stack tiers](#6-live-stack-tiers-manual-plus-the-weekly-probe-schedule) | **yes** | ❌ manual, except the ZAP DAST and deploy-variant rows (GitLab weekly schedule, while it is active) | see the table |
| [7. Benchmarks](#7-benchmarks) | **yes** | ❌ manual | `make benchmark-release` |

`make test` and `make lint` are the two commands to run before opening a pull
request. `make all` is both.

`make premerge` is the command to run before *merging* when CI has not reported on
the head yet: it runs every gate both CIs run (the `SHARED_GATES` list in
`scripts/tests/test_ci_gate_parity.py`, read by `scripts/premerge.py`), carries on
past a failure and exits non-zero if any gate failed. It needs network access and
Node, and it checks the working tree rather than the merge result, so merge the base
branch in first. `make premerge PREMERGE_ARGS=--list` prints the plan without running
anything.

## 1. Offline test suites

`make test` discovers and runs every non-integration suite in the repo — the
`idp_common` library, `idp_cli`, `idp_sdk`, `idp_feature_sdk`, the feature platform,
the per-Lambda suites, the config library, and the repo's own tooling tests under
`scripts/`, with the handful of documented exceptions [below](#suites-make-test-does-not-run).
`make test-list` prints the discovered roots without running them, which is the honest
answer to "is my new suite actually being run?".

```bash
make test                                   # everything, auto-discovered
make test TEST_CPUS=4                       # the same, on at most 4 CPUs
make test TEST_CPUS=1                       # one suite at a time, output shown live
make test-list                              # which roots were discovered
cd lib/idp_common_pkg && make test-unit     # one root, isolated
make test-integration-all                   # only the integration-marked tests (needs AWS)
```

`make test` runs several suites at once, by default on every CPU of the machine, and
prints each suite's output as one block when that suite ends. `TEST_CPUS` sets how many
CPUs the running suites share, and `make test-packages-cicd` reads it too.

**`make test` itself runs in neither CI.** CI runs the same suites through three other
targets — `make test-cicd -C lib/idp_common_pkg`, `make coverage-all-cicd`, which runs
every suite a coverage tree measures, and `make test-packages-cicd` for the rest. The
last of those runs `scripts/run_all_tests.py --ci`, which calculates its list as every
registered suite that no coverage tree measures, so registering a suite is what puts it
on a pull request.
`scripts/tests/test_src_lambda_tests_in_ci.py` checks the result: every directory
holding a tracked `test_*.py` must be in one of the three, and one that is in none is a
test failure. A suite that genuinely cannot
run in the shared gate goes in the excluded registry [below](#suites-make-test-does-not-run)
with a reason.

Both of those targets run every suite with the AWS environment **removed** — no
region, no credentials, no profile, the shared AWS config file neutralised and the
instance metadata service disabled — because that is what a CI runner supplies. The
wrapper is defined once, in `make/hermetic_aws.mk`, and included by the root
`Makefile` and by `lib/idp_common_pkg/Makefile`; `make test-integration` there
deliberately does **not** use it, because integration tests need real credentials.

A suite that needs a region or placeholder credentials must therefore supply them
in its own `conftest.py`, where `os.environ.setdefault` reinstates them after the
wrapper has taken the machine's real ones away. Inheriting either from the shell
means the suite passes where it was written and fails where it is gated, and there
are two distinct ways that happens:

- **A region.** A Lambda handler the suite imports builds a boto3 client at module
  scope, so importing it needs a resolvable region and botocore raises
  `NoRegionError` during collection without one. A developer machine supplies one
  from the shared AWS config file; a runner supplies nothing.
- **Credentials.** botocore freezes the session's credentials object into a client
  when the client is *constructed*, so a client built at import time with none
  resolvable can never sign — no matter how many credentials appear later, including
  the ones `moto` sets when a fixture starts. A developer box on EC2 resolves
  credentials from the instance metadata service without anyone noticing; a runner
  cannot reach it. The symptom is `AttributeError: 'NoneType' object has no
  attribute 'access_key'` out of `botocore/auth.py`, which does not mention
  credentials at all.

A corollary worth knowing: **anything a test module does to `os.environ` at import
time affects the whole session.** `-m "not integration"` deselects tests *after*
collection has imported their modules, so even a file whose tests never run can
change the environment every later module is imported under.

`scripts/tests/test_offline_suites_are_hermetic.py` checks all of this, and checks
the stripping wrapper itself by measurement: it builds an environment that supplies
a region and credentials through every source, puts it through the wrapper, and
requires that neither survives.

**AWS sessions in one test process share the data botocore has parsed.** On its own,
each new session lists every service's data directory and parses its JSON files again,
which is most of the cost of creating a client in a test
(`scripts/tests/shared_botocore_cache.py` has the measurement). The `conftest.py` at the
repository root makes each session reuse what earlier ones parsed. Every session still
has its own loader, credentials and region. Two things follow:

- **A package with its own `pytest.ini` has to turn it on itself**, because pytest does
  not load the root `conftest.py` for it. Copy `_share_botocore_cache`, and the line that
  calls it, from the root file into that package's `conftest.py`.
  `scripts/tests/test_shared_botocore_cache.py` fails and names the package until you do.
- **Copy a parsed service model before you change it.** The object that
  `Session.get_service_data` returns is the one every later session in the process uses.
  When a test process ends, the same `conftest.py` compares the shared data with the
  files it came from, and fails the run if a test changed it.

botocore changes some of that data in place itself, and the check accepts those changes.
The first time a client calls an S3 operation, botocore takes the bucket out of that
operation's URL in the parsed model (`remove_bucket_from_url_paths_from_model` in
`botocore/handlers.py`). It takes the account ID out of an S3 Control operation's host
name in the same way, and it fills in an endpoint's defaults when it looks the endpoint
up. Making any of these changes a second time has no effect, so a later session behaves
as it would with fresh data.

There is **no standing failure set** — **Expected standing failures: 0** on a
correctly installed tree, and the enumerated list of accepted failures in
[`full-test-battery`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/full-test-battery/SKILL.md)
is empty. So treat any failure as a real regression until proven otherwise.
`scripts/tests/test_standing_failure_baseline.py` holds that claim, this page and the
two skills that repeat it to the same number, so they cannot drift apart again, and
`make test` itself compares the failures it observed against that table — a failure
it does not declare and a declared row whose test passed both fail the run.

Most surprising failures are still a stale virtualenv missing the pinned `[test]`
extras — but **do not expect a broken install to announce itself as an
`ImportError`.** Several Lambdas catch a missing `idp_common` on purpose and degrade
(`feature-platform/main-stack-extensions/lambdas/apply_feature_config_preset/index.py`
logs at ERROR and applies a config preset without recording a revision), so a
suite that exercises the non-degraded path fails on a bare assertion instead. Two
tests in `test_apply_feature_config_preset.py`
(`test_remove_hands_the_pipeline_back_to_default_then_deletes` and
`test_remove_keeps_an_active_profile_when_there_is_no_default_to_fall_back_to`) were
misread as a standing failure of this repo for exactly that reason. With
`idp_common` unimportable that file reports `2 failed, 18 passed`; with the pin the
`make` targets export (`PYTHONPATH` naming every `lib/*` package root, absolute) it
reports `20 passed`, on the same interpreter and the same commit. Measured identically under Python 3.12 and
3.13, so it is not a version incompatibility. Check that
`python3 -c "import idp_common; print(idp_common.__file__)"` resolves inside your own
checkout before reading anything else — an editable install can silently point at a
different, or deleted, checkout. The diagnosis
order, the per-suite expected totals, and how to prove a failure is inherited are in
the [`full-test-battery`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/full-test-battery/SKILL.md)
procedure. Conventions for **writing** tests — pytest markers, `moto`, conftest
layout — are in
[`testing-qa`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/testing-qa/SKILL.md).

### Suites `make test` does not run

Auto-discovery means a suite cannot be *forgotten*, not that every suite is *run*.
`scripts/run_all_tests.py` refuses to run at all when it finds a directory holding a
`test_*.py` that is in neither of its two registries — the roots it runs, and the
roots it excludes with a written reason — so tests in a new location cannot be
silently skipped. An exclusion covers **only the directory named**: nesting under an
excluded directory used to inherit the exclusion, which meant excluding `scripts`
quietly accepted every future test directory beneath it, so each excluded directory
is now listed on its own. That check backs `make test`, which runs in **neither** CI, so
`scripts/tests/test_testing_doc.py` re-derives it on every pull request, where
`pytest scripts/tests` does run.

These are the directories in the excluded registry. They are listed because a suite
that exists and never runs is otherwise indistinguishable from one that passes:

| Not run by `make test` | Why |
|---|---|
| `scripts` | `scripts/test_api_rbac.py` is the live RBAC harness driven by `make api-test` against a deployed stack (layer 6), not a pytest suite; collecting it picks up its `test_email()` helper as a test |
| `src/lambda/ocr_benchmark_deployer` | `test_local.py` needs `huggingface_hub`, which is not a test dependency |
| `samples/lambda-hook-inference/GENAIIDP-chandra-ocr-hook` | `test_local.py` is a manual local-run script and collects zero pytest tests (measured) |
| `lib/idp_sdk/idp_sdk/_core` | source, not tests: `test_studio_processor.py` is the Test Studio processor module, which the `test_` prefix makes look like a suite |
| `lib/idp_common_pkg/manual_tests/agents` | operator-run scripts, not a suite: each one drives real Bedrock, Athena or DynamoDB against a deployed stack and bills model calls. Run by hand (`python manual_tests/agents/test_analytics.py -q "…"`); `norecursedirs` in `lib/idp_common_pkg/pytest.ini` keeps a bare `pytest` from collecting them |

Adding an exclusion, or lifting one of these, fails that guard until this table and
the registry agree — it is checked in both directions, so a row that outlives the
exclusion it describes fails too.

### The `integration`-marked tier runs nightly on GitLab, and on no merge request

Separate from the directory exclusions above, the tests marked
`@pytest.mark.integration` are deselected from every suite on this page. **The
mechanism is the runner, not a config file.** `scripts/run_all_tests.py` runs one
`pytest -m "not integration" <root>` subprocess per root, so the filter applies to
every root it discovers — including a new package under `lib/`, which inherits
nothing. Only `lib/idp_common_pkg/pytest.ini` carries `addopts = -m "not
integration"` of its own; `lib/idp_sdk` and `lib/idp_cli_pkg` have an empty
`addopts`, and the root `pytest.ini` deliberately sets none, because an `addopts`
there would silently change collection for every suite that resolves to it.

Those tests call live AWS — real Bedrock, Textract, S3 and DynamoDB rather than
`moto` — and within `idp_common` they are the only ones that do. (Layers 5 to 7
below need AWS too, but none of them is a marked pytest suite.) They run with
`make test-integration-all`, or per-package with `make test-integration`. In CI
**one job runs them**: GitLab's `integration_marked_tests`, which runs
`make test-integration-all` on the scheduled `develop` pipeline, with a manual
button on a push to `develop`, using the CI account's credentials. It is advisory
(`allow_failure: true`) and is to be made blocking after a week of green runs. No
merge-request pipeline runs the tier on either platform, and GitHub never does,
because it needs AWS credentials and bills Bedrock per run. `make test` does not
run it either.

That job deploys no stack and creates no AWS resource, so not every test in the
tier runs there, and which ones do not is fixed:

| Skips in the nightly job | Why |
|---|---|
| The SDK's stack-bound tests in `lib/idp_sdk/tests/integration` (all but the two that create and validate a config file) | they drive a deployed stack named by `IDP_STACK_NAME`, which the job does not set; with it unset each one skips and says so. Release validation runs them against its reference stack |
| `test_remote_arm64_builder_live.py` | it needs Docker with buildx on the host and creates a CodeBuild project, a role and a log group, so it runs only with `IDP_REMOTE_ARM64_LIVE_BUCKET` set |

Everything else runs: the Bedrock service-tier and OpenAI Responses tests, the
rule-discovery smoke test, the two agentic extraction tests (S3 in moto, Bedrock
and Textract real), and the ConfBench catalogue check against HuggingFace
(`CONFBENCH_NETWORK_TESTS=1`). The job sets `IDP_INTEGRATION_REQUIRE_MODEL_ACCESS=1`,
which makes the OpenAI and global-profile tests fail on an access error rather
than skip, because the CI account has those models enabled. The models, the
regions and the role's grant are in footnote ⁶ of
[`CI_TEST_COVERAGE.md`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/scripts/sdlc/docs/CI_TEST_COVERAGE.md).

⚠️ **GitLab's `integration_tests` job is a different thing with a similar name.**
It is the deploy-driven smoke suite in [layer 5](#5-integration-smoke-suite-ci-only)
— a CodePipeline stack deployment — and it never invokes `pytest -m integration`.
Reading the stage name as coverage of this tier is what let 14 of its 23 tests sit
failing on tooling faults until a release validation found them
([#1307](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1307)):
the tier was uncovered, and the exemption recording that it was local-only cited
the stage as the reason it did not need to be. `test_ci_gate_parity.py`'s
`test_the_integration_pytest_tier_runs_only_in_its_nightly_gitlab_job` measures
where the tier runs instead of asserting a job name: if any other job or
workflow starts running it, that test fails, and so does a change that makes the
nightly job blocking on a merge request.

Two consequences worth keeping in mind when adding one of these tests. The marker,
not the directory, is what makes a test part of this tier — `make test-integration`
runs `pytest -m "integration"` over its whole *package* tree, so an
integration-marked test
under `tests/unit/` is in it. And because the nightly job reports rather than
gates, a broken one is noticed a night later at the earliest, by whoever reads
that job: a test whose seams are all mocked needs no credentials and belongs in
the default gate, where a merge request notices it.

### Making sure a run tests this checkout

`idp_common` and the SDKs are **editable installs**, so `import idp_common` reads
whatever pointer is in the active interpreter's `site-packages` — not necessarily this
checkout. Where more than one checkout is worked on at once and `python3` resolves to a
shared interpreter rather than a per-project virtualenv, that directory is shared and the
last `pip install -e` wins for all of them. `make test-cicd` is itself a writer: its
`test-unit-cicd` target runs `pip install -e ".[test]"` unless `SKIP_INSTALL=1` is set,
so running the gate repoints the pointer as a side effect.

Nothing raises when this happens. The imported package is real and self-consistent, just
a different revision, so it shows up as an unrelated-looking assertion failure or as a
**green run whose coverage number describes another tree**.

**Through `make`, the pin is applied for you.** `PYTEST_HERMETIC` in
`make/hermetic_aws.mk` — the wrapper every pytest invocation in both Makefiles goes
through — exports an absolute `PYTHONPATH` naming every first-party root of the checkout
the makefile belongs to, and `scripts/run_all_tests.py` passes the same value to each of
the pytest subprocesses `make test` starts. The set is derived from
`lib/*/pyproject.toml`, the same rule that decides what `FIRST_PARTY_EDITABLES` installs,
so a package added under `lib/` is pinned without anyone adding it anywhere;
`scripts/tests/test_first_party_pythonpath.py` asserts the three implementations of that
rule agree, and measures the wrapper by importing all five packages under it. A caller's
own `PYTHONPATH` is kept, after the pin. `make test FIRST_PARTY_PYTHONPATH=` suppresses
it, for deliberately testing an installed copy.

**Running `pytest` directly, pin it yourself — every root, and absolute.** The packages
import each other, so a pin naming `lib/idp_common_pkg` alone is refused by the next one;
and a relative pin is dropped by any subprocess started in another directory, which
several suites do start. `scripts/tests/first_party_provenance.py` is what refuses, and it
is called from `lib/idp_common_pkg/tests/conftest.py`,
`feature-platform/main-stack-extensions/tests/conftest.py`, `scripts/tests/conftest.py`,
`scripts/tests/test_model_surface_consistency.py` and
`lib/idp_sdk/tests/unit/test_config_operations_region.py`. It compares **checkout
identity**, deriving each side's root by walking up to `.git`, so a git worktree validates
against itself and passes while a worktree *nested inside* another checkout is correctly
refused. Before refusing it tries to repair: it puts this checkout's own roots first on
`sys.path` and reports having done so, since that fixes the process in hand and not the
environment. It still refuses when the package was already imported — re-importing one
other modules hold references to leaves two live copies — and when this checkout has no
copy to prefer. **A refusal is not a failing test; it is a run that did not happen**, and
the message says so, because a collection error at the end of a long log reads as "some
tests failed".

Fix it durably by installing with the interpreter you actually want
(`<your-venv>/bin/python -m pip install -e "lib/idp_common_pkg[test]"`, by path and never
by bare name — see [dependency-confusion.md](dependency-confusion.md)).
`scripts/check_first_party_deps.py`, which runs in both CIs and after every `make setup`,
reports an editable pointer into another checkout as a failure — it answers "from source,
and from *which* source", where answering only the first half is how this condition stayed
invisible while the control that looked like it covered it was green.
`IDP_ALLOW_FOREIGN_FIRST_PARTY=1` downgrades both that failure and the pytest-side
refusal to a note when you are deliberately testing an installed copy; it is a
per-invocation switch, so it is not in `scripts/tests/gate_exemptions.json`, for the
reason that file records for `ALLOW_SHARED_BRANCH`.

## 2. Static gates (lint, types, and hand-written scanners)

`make lint` is the local gate; `make lint-cicd` is the same set in check-only mode
and is what both CIs run. Several members of the set are not linters at all but
hand-written scanners for classes of defect that have each shipped at least once:

| Gate | What it catches |
|---|---|
| `make ruff-lint` · `make format` | Python style and formatting (88 cols, Python 3.12) over every tracked `.py` file except a named per-file debt list |
| `make check-lint-debt` | that debt list staying honest: an excluded file that *gained* a finding, one that is now clean and should be delisted, a dead path, a bare directory name in one of the three generated arrays, or a tracked file ruff's walk never reaches (which is what covers the top-level `exclude` array, whose bare names are deliberate). `ruff.toml` excluded five bare directory names until [#975](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/975), which match at any depth, so 442 of 1230 tracked `.py` files were read by neither gate. Use `python3 scripts/check_lint_debt.py --explain <path>` to ask whether one file is linted — no `ruff` invocation answers that correctly |
| `make check-ui-i18n-catalog` | the UI's committed English message catalog (`src/ui/src/i18n/en.json`) drifting from the `defineMessages` calls it was extracted from, and a translation catalog that would fail the UI build (malformed ICU, an argument or plural the English does not have, an id the English no longer has). Check-only: it re-extracts into a temporary file and diffs; `make ui-i18n-extract` is the writer. Without `src/ui/node_modules`, or on a machine the installed `@formatjs/cli` ships no native binary for, it reports a skip, never a pass; in CI either is a failure ([#1770](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1770)) |
| `make check-ui-string-debt` | a hardcoded user-facing string added to the UI: a file carrying more findings than `scripts/ui_string_debt.json` pins for it, a file not in that baseline carrying any (a new file and a converted file both start at zero), an entry that is now vacuous or names a vanished path, or a counting configuration (`src/ui/eslint.i18n.config.js`) whose hash is not the one the counts were measured with, so a widened exclude list cannot lower every count silently. Strings inside `const ALL_CAPS = ...` declarations are not counted (a declared gap, with its numbers, in the ratchet's docstring). Use `python3 scripts/check_ui_string_debt.py --explain <path>` to see one file's findings; `--write` re-records a smaller count and refuses a larger one without `--allow-new-debt "<reason>"` ([#1770](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1770)) |
| `make cfn-lint` | any file declaring `AWSTemplateFormatVersion` — discovered by **content**, so a new template cannot escape it. Fails on errors only |
| `make check-arn-partitions` | hardcoded `arn:aws:` / `amazonaws.com` instead of `${AWS::Partition}` / `${AWS::URLSuffix}` — GovCloud compatibility |
| `make check-filtered-scans` | DynamoDB `Scan` with a filter expression that cannot see all matches |
| `make check-data-plane-tags` | the `idp:plane=data` tag on the Lambdas that must carry it |
| `make check-markdown-links` | a relative Markdown link that resolves to nothing, an `#anchor` naming a heading that has since been retitled, a **published** `docs/` page linking relatively to one `docs-site/setup.sh` does not symlink (resolves on GitHub, 404s on the site), and a code fence that swallows content, which would otherwise leave this gate blind to the rest of the file. Every tracked `.md` file, from `git ls-files`. Anchors are slugified by `github-slugger`'s rule, which `scripts/tests/test_markdown_links.py` verifies against the real package over every heading in the tree. External `http(s)` URLs are **not** fetched, so a green result says nothing about them ([#1068](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1068)) |
| `make validate-buildspec` | a malformed CodeBuild buildspec file added to the tree, and a loop in a multi-line command that cannot report its own failure. The solution builds nothing in CodeBuild at deploy time, so the tree tracks no buildspec file and the target reports that there is nothing to validate |
| `make codegen-check` | generated GraphQL types drifting from the schema |
| `make typecheck` | `basedpyright` over every tracked `.py` file — this is what both CIs run. `make typecheck-pr` narrows it to the files a branch changes, for local latency, and is a gate in neither |
| `make api-test-static` | an API operation added without authorization, and drift between the dispatcher's generated required-groups manifest and `scripts/api_rbac_expectations.yaml` — see [layer 6](#6-live-stack-tiers-manual-plus-the-weekly-probe-schedule) for the live half |
| `python3 scripts/check_first_party_deps.py` | a first-party package in the **current environment** that came from a package index rather than from `lib/`, which on public PyPI is [somebody else's code](./dependency-confusion.md) |
| `scripts/tests/test_doc_install_commands.py` (part of `make coverage-all-cicd`) | a `pip install` **documented** in a fenced code block that could resolve a first-party name from an index — a bare name, or a path install missing a sibling the package requires by name. The environment checker above cannot see an instruction nobody has run yet |
| `python3 scripts/sdlc/validate_service_role_permissions.py` | the CloudFormation service role missing a permission the templates need |
| `scripts/tests/test_agent_capabilities.py` (part of `make test-packages-cicd`) | an agent, tool, MCP tool or `claude -p` harness with no entry in `scripts/tests/agent_capabilities.yaml`, an entry whose surface is gone, and an entry that takes document-derived or external text and reads private data with an external output that no named control limits and no recorded finding lists. Surfaces are derived from source by AST. It checks the manifest's declarations, not whether they are true; the [`agent-capability-review`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/agent-capability-review/SKILL.md) skill is the audit that re-reads them. `scripts/tests/test_analytics_role_grants.py` bounds the IAM grants of the roles those entries name |
| `scripts/tests/test_page_role_operation_parity.py` (part of `make coverage-all-cicd`) | a web UI page that a Cognito group can open, by the route guards and role checks on its way, sending an API operation that `scripts/api_rbac_expectations.yaml` refuses that group, which no entry records as an open finding, as a call the UI does not send for that group (with what stops it), or as a page of refusals the group's side navigation does not link; and an entry that is no longer measured. Pages, role checks and calls are derived from `src/ui/src` as text, one group at a time; what the derivation cannot see is listed in the module's docstring |
| `scripts/tests/test_threat_model_evidence.py` (part of `make test-packages-cicd`) | an entry under `security/threat-modeling/` (every one the export builder reads) whose mitigations neither cite a test, gate or `make` target that resolves nor say `UNVERIFIED`, and a rise in the pinned count of `UNVERIFIED` entries |

Three of these gates guard the **gates themselves**:
`scripts/tests/test_ci_gate_parity.py` fails if a gate runs in one CI and not the
other, or if `lint-cicd` becomes weaker than local `make lint`;
`scripts/tests/test_nested_stack_parameters.py` checks parent-to-nested stack
parameter wiring that `cfn-lint`'s own rule cannot see; and
`scripts/tests/test_lint_debt_gate.py` drives `check-lint-debt` through each
failure mode it claims, because a ratchet nobody has watched fail is not a
ratchet. All three exist because every gap they cover was originally found by
hand, months late.

`make typecheck` reads every tracked `.py` file — `git ls-files '*.py' | wc -l` and
`basedpyright`'s `filesAnalyzed` agree exactly, and that identity, rather than any
particular count, is what `scripts/tests/test_pyright_config.py` asserts by deriving
the set from `git ls-files` rather than from a list. Run those two commands for
today's figure rather than looking for one on this page: it changes with almost every
merge, and a written-down count has gone stale in three separate documents at once.
The `include` array once named six paths and reached 432 of the 1,230 tracked at the
time, and two `NameError`-class defects reached `develop` through the gap.

Reading every file is a weaker property than it sounds, and the same suite now
covers the difference. `basedpyright` honours `PYTHONPATH`, which neither the
`make` target nor either CI sets, so with `reportMissingImports` configured `"none"`
the shared `idp_common` library did not resolve and no call into it could produce a
diagnostic — zero errors over a file count that matched `git ls-files` exactly,
hiding eleven real ones ([#1109](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1109)).
`pyrightconfig.json`'s `extraPaths` fixes resolution in the configuration rather
than the environment, using relative paths so it cannot resolve against another
checkout, and the suite asserts that first-party imports really do resolve — by
running basedpyright, not by inspecting the JSON.

### The Terraform offline gate

`make terraform-check` is a static gate that is not part of `make lint`, because it
needs network access and about two gigabytes of cache. Each CI runs it as its own job,
`terraform_checks`. It works in these steps:

1. It translates `template.yaml`, with the nested templates read from source, into a
   temporary directory using `terraform/translator` in `--offline` mode. No AWS call
   is made.
2. It installs each binary in `TERRAFORM_CHECK_BINARIES` into a cache. By default
   these are the floor and latest-stable releases of both Terraform and OpenTofu,
   pinned in the `Makefile` and mirrored in both CI configs. An archive is accepted
   only when its SHA256 matches both the release's published `SHA256SUMS` and the
   hash committed in `scripts/terraform_binaries.lock.json`.
3. It runs `init -backend=false` and `validate` on the generated module with each
   binary. Provider versions are pinned exactly through an override file: `aws` and
   `time` from the lock file, and `awscc` to the vendored schema's version. Errors
   fail the gate. Warnings are counted and printed but do not fail it.
   With each pinned **Terraform** release it then plans every variant's module
   offline. It runs `terraform test` over generated runs that use `command = plan`,
   with `mock_provider` blocks for `aws` and `time`, under three parameter sets: the
   defaults, every `"true"`/`"false"` parameter inverted at once (with the companion
   values the template's rules then need), and, on the standard variant, a probe
   that sets `DeployInVPC=true` without a VPC and expects the template rule
   `DeployInVPCRequiresParams` to refuse it. A run that errors fails the gate.
4. It runs `make terraform-binary-tests`: the translator and SDK tests that run a real
   Terraform binary offline, over the cache the previous steps filled. Elsewhere those
   tests skip when there is no cache; here `IDP_REQUIRE_TERRAFORM_CACHE=1` makes a
   missing binary or provider a failure, so this job is where they are guaranteed to
   run.
5. It runs `make terraform-scan-diff`: a pinned `checkov` (`CHECKOV_VERSION` in the
   `Makefile`) over the CloudFormation templates and over the generated module,
   failing on a Terraform finding the CloudFormation side does not have unless
   `scripts/terraform_scan_baseline.json` explains it. Findings on checks with no
   CloudFormation counterpart are pinned per check and resource type in
   `scripts/terraform_scan_tf_only_baseline.json`, so a new one fails too. Every
   in-tree feature-platform extension is compared the same way, its template with
   the module `--extension` generates from it, and its findings are named
   `extension:<dir>/...` in both baselines.
6. It runs `make terraform-replay-releases`: the current translator, offline, over the
   template tree of every release listed in `terraform/tools/replay_releases.json`,
   each read with `git archive` from the commit recorded there. Any translation
   failure, a template the translator cannot read, or a recorded commit missing from
   the clone fails the gate, naming the release. This step needs the repository's
   history, so both CI jobs check out full history; it needs no network of its own.
   A release is added to the file when it is tagged.

The gate proves that the generated HCL parses, that its references resolve, and that
every resource and attribute type-checks against the pinned provider schemas, on the
oldest and newest releases the module claims to support. The mock plan adds what
`validate` cannot see, because `validate` treats every input variable as unknown: a
`count` or `for_each` that does not resolve, a mapping lookup whose key a parameter
selects and the mapping lacks, a failing variable validation, and a template rule.
It covers two corners of the parameter space rather than every combination, and the
other enumerated parameters keep their defaults.

A real `terraform plan` is not possible offline. The module reads
`aws_caller_identity`, which the provider answers by calling AWS even with
`-refresh=false`, fake credentials and every
`skip_*` provider setting. The mocks answer every data source without a call and
leave a resource's computed attributes unknown, as a first plan against empty state
does, but they skip the real provider's own plan logic. A data source's attributes
get generated values (random strings, zero, false, empty collections), except for the
partition, region and account id, which get realistic values per variant: the
`govcloud` variant is planned in the `aws-us-gov` partition, so its GovCloud-only
lookups and branches are evaluated. The plan runs with no AWS credentials, no
`TF_VAR_*` variables, and its proxy pointed at a closed local port. OpenTofu is validated but not planned: its test
framework fills mocked computed attributes with random strings at plan time, and the
AWS provider's validators and the module's expressions reject them where an ARN, an
identifier or a custom resource's JSON result is expected.

Nothing the gate runs reaches AWS: the generated module is never applied, and its
binary tests run `terraform plan` and `terraform apply -auto-approve` offline, on
fixtures with local state that hold only `terraform_data` resources and the
module's own variables and rules. So a value AWS would reject at apply time, an IAM
policy grammar error, or an ordering problem between resources is outside what it
can see. The
release replay shows that the current translator still translates the templates of
older releases; it does not show that a deployment of one of them upgrades to the
current module, which is the weekly Terraform-upgrade run's question. The
translator's and bridge's own unit tests run in `make test` (layer 1) and are not
repeated here. `scripts/tests/test_terraform_check.py` covers the gate's own checks
offline: refusing an archive that matches neither hash, failing on an error while
passing on warnings, and keeping the provider pins inside the module's declared
ranges.

### The image build smoke test

`make images-smoke` runs the publish-time container image build
(`lib/idp_sdk/idp_sdk/_core/images`) with the real tools: Docker with the
`idp-publish` BuildKit builder, uv, a CPython 3.12 and the pinned Maven container. It
builds one image per recipe from directories in today's tree (a Python function with
the shared `idp_common` layer, one with code only, the chat-stream function on the
Lambda Web Adapter recipe, and the DMN engine on the java recipe), all for
`linux/arm64` with no emulation. It builds them twice into different directories, the
second time with BuildKit's cache and the build's own caches bypassed, and fails
unless:

- the two `images.json` files are byte-identical, so the digests depend on the
  build's inputs (the source, the resolved pins, the pinned base images and the
  tool versions) and not on where or when the build ran;
- every `.py` under `/var/task` in every Python image has a CPython 3.12 `.pyc` in
  unchecked-hash mode, which is what spares a cold start from compiling every module
  it imports;
- no file under either build directory belongs to another user (the Maven stage runs
  as the host user);
- neither `images.json` nor any file of a layer the build added holds a path of the
  machine that built it (the checkout, the build directory, the interpreter);
- every hashed row of every `.dist-info/RECORD` in a Python image matches the file it
  names. The build rewrites each console script's interpreter line to the runtime's
  after installing it, and a row left as the installer wrote it holds a hash of the
  build machine's interpreter path, which neither the path check nor a comparison of
  two builds from the same checkout can see;
- every pin in every Python image's lock is installed in that image.

It needs network access for the base images and the package index, and no AWS. Each CI
runs it as its own job, `images_smoke`: on GitHub on the runner's Docker, on GitLab
with a docker-in-docker service on the `sandbox:amd64` runner, because the service
must run privileged and the default runners do not allow that. Without a Docker
daemon it prints `SKIPPED` and exits 0, except where `IMAGES_SMOKE_REQUIRE_DOCKER=1` is set, as both CIs do, so a job that
cannot reach Docker fails rather than passing having checked nothing. The engine's
logic beyond these properties (build options, digests by content, cache keys,
mirror settings reaching `uv` and `npm`) is unit-tested against stand-in tools in
`lib/idp_sdk/tests/unit/test_images_*.py` and `test_publish_image_stage.py`.

### Whether any of this actually blocks a merge

Parity means both CIs *run* a gate. Whether a red gate can *stop* a merge is a
repository setting, and today it does not: **neither `develop` nor `main` has any
branch protection** — and `main` is the branch releases are cut from — so every
gate in this table is advisory. A pull request can be merged with all checks red,
and because the gate workflows are `pull_request`-only, a direct push to either
branch runs none of them.

```bash
make check-branch-protection    # reads the live setting via the GitHub API
```

The check derives the expected required-check list by parsing
`.github/workflows/*.yml` for the job names GitHub turns into status-check contexts,
rather than from a hardcoded list that would drift on the next rename. It then
asserts protection is enabled, that every context a PR produces is required, that
stale approvals are dismissed, that force-push and deletion are blocked, that an
approving review is required, and that `enforce_admins` is on — without it an
administrator can push straight past everything else. It also names the contexts
that must **stay** advisory: the docs, dependency-manifest and dependency-audit
workflows are path-filtered, and `Test Results` is a check run an action creates behind an `if:`,
so none of them reports on every PR and requiring one would leave a check pending
forever and block every merge.

Three details are worth knowing about what it reads. Thirteen of the fifteen shared gates
live in `developer-tests.yml`, the SRT scan in `security-checks.yml`, and the
dependency audit in the path-filtered `dep-audit.yml`, whose context can never be
required; because a context is a *job*, and the first two workflows hold nine jobs
and one, the fifteen gates produce ten requireable contexts. ⚠️ **Requiring only
the lint context is therefore weaker than it looks**: the test suites are their own
contexts, so all ten have to be required
for a red test run to block a merge. It reads **both** enforcement mechanisms,
classic branch protection and
rulesets, because a branch can be fully governed by a ruleset while the classic
endpoint reports nothing. And it distinguishes "not protected" from "cannot see":
the classic endpoint needs repository **admin** and answers 404 without it, so the
tool cross-checks `GET /repos/{slug}/branches/{branch}`, which carries a
`protected` boolean and is readable with plain `pull` access. `--json` therefore
reports `protected: null` — not `false` — when the state genuinely could not be
determined.

It is opt-in and blocks nothing: it needs network access and a token (`pull` access
is enough to reach a verified answer about whether the branch is protected *and* to
compare the required-check list, because `GET /repos/{slug}/branches/{branch}`
carries a nested `protection.required_status_checks` object at that scope;
`administration:read` is what the other five assertions — approvals, stale-review
dismissal, force-push and deletion blocks, `enforce_admins` — need, and a run
without it reports those five as **unread**, not as satisfied). One invocation reads
one branch, so answering the question for this repository takes two — add
`BRANCH_PROTECTION_ARGS=--branch=main` for the second. With no token or no network it
exits 0 with an explanation; otherwise its steady-state result here is exit 1 with a
single `not_protected` finding on each branch, which is the expected answer rather
than a regression.

The absence of protection is a **known, accepted residual**, not an open task, and
the decision is recorded in closed
[issue #933](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/933):
enabling classic protection needs repository **admin**, which no contributor and no
CI token here has. Nothing in the repository can substitute, because enforcement is
server-side — a merge taken through GitHub's own Merge button runs no code from this
tree. So the condition for making this a required, blocking check, run with
`--fail-on-skip`, is a repository **setting** changing: either somebody with
repository admin enables protection, or an organization or enterprise owner
publishes a **branch ruleset** targeting these branches, which needs no repository
admin at all. Its own parsing and assertion logic is covered offline by
`scripts/tests/test_check_branch_protection.py`.

## 3. Web UI unit tests

```bash
make ui-test        # Vitest, jsdom — no browser
make ui-build       # lint + typecheck + production Vite build
```

Both CIs run the Vitest suite. Nothing in this layer opens a browser — layer 6's
UX review and first-time-user stories are the tiers that do.

**If you are splitting a local run across lanes, note that these two share
`src/ui/node_modules` with `make lint-cicd`.** Both reinstall that directory with
`npm ci`, which deletes it before rebuilding it, and so do the three UI targets
`lint-cicd` performs itself (`ui-lint`, `ui-build-only`, `codegen-check`) — so
"lint in one lane, UI tests in another" is two lanes writing one directory, which
is how three gates once went red with three unrelated-looking missing-module
errors. Every one of those targets now takes an exclusive lock on that directory,
so the second lane waits rather than racing; it tells you it is waiting, and it
gives up with an error after a bounded wait instead of hanging. The cost in a
single serial run is one `flock` and no output. Neither CI is affected either way:
both split these gates across separate runners with separate checkouts, so nothing
there contends. See the comment above the UI section of the `Makefile` and
`scripts/ui_deps_lock.sh`.

## 4. Security scanning (SAST and SCA)

```bash
make srt-scan       # Sample Security Review Tool: SAST over the checkout
make dep-audit      # every pinned Python + Node dependency against OSV (fails on HIGH+)
```

Both run in **both** CIs, and neither needs AWS. `srt-scan` runs on every pull
request. `dep-audit` runs nightly on `develop`, and on a pull or merge request that
touches something that can change its verdict (a `requirements*.txt`,
`pyproject.toml`, `uv.lock`, `package.json`, `package-lock.json`, `.npmrc` or `uv.toml`, the
allowlist, the audit's scripts or its CI definition). Its verdict also depends on
OSV's advisory database, which changes without a commit, so a newly published
advisory is reported by the nightly run within a day, or by the next change that
touches a dependency file, rather than turning an unrelated pull request red. They cover
different things and one does not imply the other: SRT's `syft` stage builds an SBOM
(inventory only, no vulnerability matching), so dependency CVEs are `dep-audit`'s
job alone.

Findings are triaged in place rather than waved through: bandit findings take a
line-scoped `# nosec <ID> - <reason>`, unreachable advisories go in
`scripts/security/dep_audit_allowlist.json` with a justification (an entry that
no longer matches any finding fails the audit, so delete it once the advisory is
withdrawn or the package is upgraded), and security-matrix/Checkov findings go in
`scripts/srt/issues.json`. Procedures:
[`srt-security-scan`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/srt-security-scan/SKILL.md).

`dep-audit` also prints an **unmapped advisories** section. GitHub publishes many
advisories as *unreviewed*, with no affected package attached; matching by package
and version, as OSV, `npm audit` and Dependabot do, can never report one. The
section lists each unreviewed advisory from the last 60 days whose summary opens
with a pinned package's name and a range that includes the pinned version. It is a
list to review, not a gate: it is read from prose, and it never changes the exit
code. It needs a GitHub token (`GITHUB_TOKEN`, `GH_TOKEN` or a `gh` login), and
says "not checked" without one; `make dep-audit DEP_AUDIT_ARGS=--no-unmapped`
skips it. GitLab's `dep_audit` job runs it. GitHub's `dep_audit` workflow
passes `--no-unmapped`, because the Actions token's hourly request limit is shared
by every job in the repository and one run of this report uses about a third of
it. The one GitHub workflow that does run it is the daily dependency steward
(`.github/workflows/dep-steward.yml`), which acts on these advisories before they
are mapped; that is one run a day against the same shared budget.

An advisory in that list is triaged the same way as any other: bump the package
if a fix can be installed, and otherwise add an allowlist entry, marked
`"unmapped": true`, whose reason names the vulnerable code and why it is not
reached here. The marked entry moves the advisory into a separate allowlisted
list, and it keeps suppressing the advisory once GitHub maps it and OSV reports
it. The audit reads a marked entry's advisory by id on every run, whatever its
age, and fails the entry as stale once the advisory no longer names a pinned
version. On a run that does not read it, such as GitHub's `--no-unmapped` run,
the entry is listed as not checked rather than stale. An entry without the marker
does not match an unmapped advisory.

Published, redacted snapshots of the four security tests per release live in
[`security/test-results/<version>/`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/tree/develop/security/test-results),
produced by `make security-results`.

GitHub also scans the repository through settings rather than anything in this
tree: CodeQL code scanning (its `Analyze (…)` checks on pull requests and pushes to
`develop`, plus a weekly run), secret scanning with push protection, and Dependabot
security updates. None of them is a gate. For when every security test runs (per
pull request, nightly, weekly or at release validation), see
[When each security test runs](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/security/README.md#when-each-security-test-runs).

## 5. Integration smoke suite (CI only)

The GitLab pipeline's `integration_tests` job deploys a stack and drives fourteen
numbered steps through it — default config, Blueprint mode, rule validation, concurrent
batch processing, Test Studio evaluation, agentic extraction on a large table,
single- and multi-document discovery, test comparison, API RBAC, IAM permissions
boundary, and pipeline hooks. It needs AWS credentials, so it is **GitLab-only**: a
change merged through a GitHub pull request has not run it.

⚠️ **It runs nightly, not per-merge-request, so a green MR pipeline does not mean
the deploy works.** It was automatic on `develop` and on non-Draft MRs, which put
62–113 minutes onto every pipeline after a 45-minute check stage. It is now the
nightly schedule, a weekly variant-probe schedule (below), and a **manual play button**, available on any MR targeting
`develop` and on a `develop` pipeline.

The nightly runs the primary suite only. The deployment-variant probes (ZAP DAST,
tenant isolation and the deploy variants in [section 6](#6-live-stack-tiers-manual-plus-the-weekly-probe-schedule)) run on a separate
**weekly** schedule, so a probe failure is never read as a nightly regression.
The schedule itself is a GitLab project setting (**Build › Pipeline schedules**,
carrying `IDP_RUN_PROBES=true`), not something in this repository; the probes run
only while it exists and is active.
Two more weekly schedules, while they are active, run the primary suite in
`eu-central-1` and `ca-central-1`; each result is labelled with its region, in the
same Slack channel. A second nightly schedule, while it is active (carrying
`IDP_IAC=terraform`), runs the primary suite against a
[Terraform deployment](./terraform.md) of the accelerator instead of a
CloudFormation stack, labelled `NIGHTLY TERRAFORM RUN`. It is told apart from the
CloudFormation nightly by that variable alone, so it leaves the UX review stack and
the nightly first-time-user stories to the CloudFormation nightly, and the two runs
queue for the same deploy lock rather than overlapping. Straight after its apply it
plans the deployment again, and a plan that is not empty fails the run, naming the
changed addresses. A weekly schedule carrying `IDP_TERRAFORM_VPC=true` as well, while
it is active, runs the same Terraform run with the stack deployed into the
pipeline's persistent test VPC (`DeployInVPC=true`), labelled
`WEEKLY TERRAFORM VPC RUN`. To run that mode by hand, set
`IDP_IAC=terraform` for the deploy driver, `scripts/sdlc/codebuild_deployment.py`, in an account made for it such as a leased test-pool account (outside CodeBuild it refuses to start without `IDP_SDLC_ALLOW_LOCAL=1`, because its first step deletes the resources it judges leaked by earlier CI runs);
how it differs from the CloudFormation run, and the CI pipeline-stack update it
needs before the schedule is turned on, are in the coverage document below.

Two things follow. **Click the button before merging anything that touches the
deploy path** — `template.yaml`, `publish.py`, `patterns/`, `nested/`, `src/`,
`lib/`, `config_library/`, `feature-platform/`, `iam-roles/`, `scripts/` — because
it is the only pre-merge signal this tier has left. And because a breaking change
can merge and surface a night later (a week later, for a variant probe) with other
merges on top of it, **a scheduled failure is triaged by bisecting the merges since
the last green run**, not by reading the pipeline's own commit. The trade is written out in full in
[`scripts/sdlc/docs/CI_TEST_COVERAGE.md`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/scripts/sdlc/docs/CI_TEST_COVERAGE.md).

Per-step detail, what each step asserts, and how to reproduce a single step by hand
are in [`scripts/sdlc/docs/CI_TEST_COVERAGE.md`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/scripts/sdlc/docs/CI_TEST_COVERAGE.md).

## 6. Live-stack tiers (manual, plus the weekly probe schedule)

Each of these needs a deployed stack (or deploys its own) and has a written
procedure, and each but the first-time-user stories and the translated-screen review is mandatory for a release.
Several also run in CI in some form, on GitLab only, so a GitHub pull request covers
none of them: the dynamic API RBAC matrix is step 12 of the GitLab
`integration_tests` deployment (`scripts/sdlc/codebuild_deployment.py` shells out to
`make api-test` against the stack that job deploys); the ZAP DAST, tenant isolation
and deploy-variant rows run on the weekly variant-probe schedule, a scheduled pipeline of its own
separate from the nightly; the load probe runs on a weekly schedule of its own that deploys
nothing; the UX review runs unattended as the advisory
`ai_ux_test` job on merge requests that change `src/ui/`; and the first-time-user
stories run as advisory jobs on merge requests that change `CHANGELOG.md` and every
night against the review stack. Note when `integration_tests` runs: automatically
only in the scheduled pipelines; on a merge request to `develop` and on `develop`
itself it is a manual button, and on any other branch it does not run, so nothing
exercises a change before it merges unless someone presses that button. The rest of
the rows run only when a person asks.

| Tier | What only a live stack can prove | Command | Procedure |
|---|---|---|---|
| API RBAC — dynamic (also runs in the GitLab `integration_tests` job) | that the **deployed** resolver enforces authorization per Cognito group and configuration-profile scope, not just that the code looks right | `make api-test STACK_NAME=…` | [`api-rbac-test`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/api-rbac-test/SKILL.md) |
| Cognito authorization behaviour | that the pre-token group-mapping trigger and client attribute permissions behave as the docs claim — they do not always | `make live-auth-checks` · `make verify-idp-federation` | [`live-auth-checks`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/live-auth-checks/SKILL.md) |
| **UX review (browser)** | that a person can actually complete each flow in the web UI, and how it feels doing so — functional pass/fail **plus** usability findings. One of the tiers here that open a browser, beside the first-time-user stories and the translated-screen review below | `make ux-test STACK_NAME=…` | [`ux-test`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/ux-test/SKILL.md) |
| **First-time-user stories (browser)** | that a person new to the product can do what the published documentation says they can, by following it literally — each story is one intent attempted as one persona and judged against what that persona's role should be able to do, with every hesitation, dead end and gap between the docs and the screens recorded as it goes. Advisory in GitLab CI on merge requests and nightly; not a release tier | `make ai-ux-test-stories-local STORY=…` | [`ux-test-stories`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/ux-test-stories/SKILL.md) |
| Translated-screen review (browser) | what only a rendered screen of the translated web UI shows: English left on a French (Canada) or Korean screen, text that bypasses the message catalog, text cut off by its layout, a term wrong for its place, a placeholder shown raw, and house-style typography, in `fr-CA` and then in the pseudo-locale `en-XA` by default, and in `ko` when `LOCALE=ko` names it. A Bedrock model looks at every screen a URL reaches in the confined browser and may only navigate, hover and take snapshots and screenshots, so it changes nothing and posts nothing; its findings are claims for a person to adjudicate, and the screenshots are not redacted. Spends Bedrock on your credentials within `MAX_USD`. No CI runs it; the release UX review may add it, and it is not a release tier on its own | `make ai-ux-translation-review STACK=…` (`LOCALE=`, `WEB_URL=` or `BUILD_DIR=`, `MAX_USD=`) | [Reviewing translated screens](../src/ui/src/i18n/README.md#reviewing-translated-screens) |
| Inbox end to end | that a message posted through `idp_common.notifications` (direct, Cognito group fan-out, idempotency key, dedupe key) is the one the **deployed** API lists, counts and marks read for its recipient, and that another user cannot reach it. Creates and removes a temporary Cognito group, two users and their Inbox items | `make stacktest-inbox STACK_NAME=…` | [`run-stack-tests`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/run-stack-tests/SKILL.md) |
| Review queues end to end | that a document routed under a profile with review queues on reaches the **deployed** queue, can be claimed, edited and completed through the API with a real Annotator token, and finishes with the final status object, an unchanged machine manifest and a final manifest. Creates and removes a temporary profile, Annotator, Admin and document, and lists that Annotator on the Default queue for the duration of the run (`CHECK_EVENTS=1` adds a temporary EventBridge rule and SQS queue) | `make stacktest-review-queues STACK_NAME=…` | [`run-stack-tests`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/run-stack-tests/SKILL.md) |
| Review routing and run plan | that the **deployed** Review Routing step places each showcase sample in the review queue its routing rule names, leaves a Test Studio document alone and falls back to the Default queue when a routing rule's queue is missing; and, read from each run's execution history, that a completed review continues from applying the review, a rejected one schedules no task, a sent-back one starts at classification and a reprocess from a later step skips the steps before it. Also that an Author cannot save routing rules, that the routing test changes nothing and that a routing table survives a DMN export and import. No CI runs it. Creates the queues `approvals`, `compliance` and `specialist` and the profile `review-routing-showcase` when they do not exist, temporary users and documents, and removes what it created afterwards; allow most of an hour | `make stacktest-review-routing STACK_NAME=…` | [`scripts/review_routing_live_check.py`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/scripts/review_routing_live_check.py) (its header describes the subcommands, among them `pre-upgrade` and `post-upgrade`, which check a stack update from both sides, `capture-switch` and `check-switch`, which check that an update leaves the Review Routing switch as it was, `reasons-and-restart`, which checks the reason a reviewer reads, what finishing a review runs and a review completed after a regroup, and `scenario-rounds`, which takes the scenario invoices through their review rounds) |
| ZAP DAST (also on the weekly probe schedule, while it is active) | that the deployed HTTP surface has no exploitable finding | `make stacktest-zap STACK_NAME=…` | [`run-stack-tests`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/run-stack-tests/SKILL.md) |
| Tenant isolation (also on the weekly probe schedule, while it is active) | that a stack deployed with `TenantIsolationMode=Strict` keeps two tenants apart: each tenant's users read their own document and are refused the other's, strict-mode ingest refuses an upload outside every tenant's prefixes, and the generated per-tenant access points refuse a cross-tenant upload. Creates and removes throwaway profiles, tenants, Cognito users, two IAM roles and an access point stack | `make stacktest-tenancy` (self-deploys a Strict stack) · `make verify-tenant-isolation STACK_NAME=…` (an existing Strict stack) | [`run-stack-tests`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/run-stack-tests/SKILL.md) |
| Load probe (also on its own weekly schedule, while it is active) | that a few dozen sample packets submitted at once, at the stack's own concurrency and with a fast model prone to throttling, finish without a single document failing for a transient cause, and that every section that extracted a value carries confidence. Covers split-then-classify, holistic packet classification, agentic extraction and, given a decider ARN, decision-model confidence, one new configuration profile per arm. Step-level retries are reported as a trend and not asserted. Refuses before creating anything when its document cap or estimated-cost cap is exceeded; deploys nothing | `make stacktest-load STACK_NAME=…` (`DRY_RUN=1` touches nothing) | [`run-stack-tests`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/run-stack-tests/SKILL.md) |
| PII tokenize and restore (also on the weekly probe schedule, while it is active) | that the PII Anonymization extension's tokenize-and-restore mode protects a document against **real** Textract and Comprehend, which the offline tokenizer suite replaces with fakes: a generated page of synthetic values, laid out as the tokenizer's hard cases (a name whose given names and surname sit in separate table cells, an address read one line at a time, two unrelated street lines one above the other), goes through a temporary tokenize profile with `detect_on_parsed_text` and `detect_on_confidence_text` on. It fails if any value survives in a text artifact in the Output bucket, if an extracted field holds no token or a token of the wrong address component, or if the restored result puts a value in the wrong field. It refuses to run against an installed extension whose version is not the checkout's; `INSTALL=1` installs it, and `UNINSTALL=1` removes an extension the run installed, with the two buckets its template retains. `match_misread_names` is not covered, because a generated page has no handwriting | `make stacktest-pii-tokenize STACK_NAME=…` | [`run-stack-tests`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/run-stack-tests/SKILL.md) |
| Decision-model window | that the largest request each caller builds (section classification and extraction confidence, in `text`, `both` and `images`, at the largest `max_pages` and the `max_input_tokens` cap) is answered by a **deployed** Strands Decider, that the decider's measured token count never beats the pipeline's estimate plus `PROMPT_RESERVE_TOKENS`, and that its window, prompt and per-image cost still match the constants in `idp_common.decision_model`, probed either side of the window. On demand only; installs and removes the decider extension when asked, and never touches the host | `make stacktest-decision-window STACK_NAME=… [INSTALL=1] [UNINSTALL=1]` · `ENDPOINT=…` · `DRY_RUN=1` touches nothing | [`run-stack-tests`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/run-stack-tests/SKILL.md) |
| Deploy variants (also on the weekly probe schedule, while it is active) | that each hosting/parameter combination actually creates and serves | `make stacktest-hosting-global` · `make stacktest-waf` · `make stacktest-hosting-private` (VPC) · `make stacktest-jobsapi` (VPC) · `python3 scripts/sdlc/run_stacktest.py ecrrepo --template-url …` (a repository of your own, `ExternalImageRepositoryUri`) — list them with `make stacktest-list` | [`run-stack-tests`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/run-stack-tests/SKILL.md) |
| Template transforms | that a **transformed** template deploys and processes a real document — the only tier that can | `make transform-deploy-test-headless` · `make transform-deploy-test-govcloud` · both: `make transform-deploy-test-all` | [`transform-deploy-test`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/transform-deploy-test/SKILL.md) |
| Seller Entitlement Service e2e | that the service deploys into a seller account, grants correctly, and **refuses** correctly | `make stacktest-seller` | [`run-stack-tests`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/run-stack-tests/SKILL.md) |
| Analytics interpreter network reach | what a session on the AWS-managed Bedrock AgentCore Code Interpreter the analytics agent runs Python on can reach: public DNS and HTTPS, a raw TCP connection, Amazon S3 in the session's region and in another region, the regional STS endpoint, a PUT to a presigned URL (and whether the object arrives), and whether any AWS credential source is present. Compares each with the posture recorded in `scripts/sdlc/sandbox_network_probe.py` and prints a pass/fail table. Needs no stack; creates and deletes a throwaway bucket | `make stacktest-sandbox-network` | [`run-stack-tests`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/run-stack-tests/SKILL.md) |
| AWS Continuum penetration test (manual, once per release; no CI schedule runs it) | what an automated attacker finds against a **deployed** stack: AWS's managed penetration-testing service (`aws securityagent`, AWS Continuum) logs in as an Admin, an Author and a Viewer and probes the web UI and REST API through a CloudFront proxy the run deploys, because the service tests only hosts whose ownership it has verified and an API Gateway host cannot serve the verification file. Deploys the proxy and a throwaway stack with `WebUIHosting=APIGateway` (or reuses `STACK_NAME`), creates the three test users, a service role and a context bucket, creates the pentest, and, only with `CONFIRM=1`, starts a FULL job, waits for it, exports the findings with credential-shaped strings masked, and tears everything down. A run bills up to about 50 USD per task-hour, capped by `MAX_TASK_HOURS` (at least 20). Findings are triaged by a person; they are not a pass or fail verdict | `make stacktest-continuum MAX_TASK_HOURS=20 TEMPLATE_URL=… ADMIN_EMAIL=…` (`DRY_RUN=1` prints the plan and touches nothing; `CONFIRM=1` starts the job; `ACTION=teardown RUN_ID=…` removes what a run left) | [`run-stack-tests`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/run-stack-tests/SKILL.md) |
| Terraform property parity (also on a Terraform schedule carrying `IDP_TERRAFORM_PARITY=true`, while it is active, against a CloudFormation twin the run deploys) | that a Terraform deployment of the release stores the same configuration as a CloudFormation deployment of it with the same parameters, every resource of the main and nested stacks read back through Cloud Control, beyond the explained differences in `terraform/tools/parity_baseline.json`. Read-only; needs both deployments | `make terraform-parity CFN_STACK=… TF_STACK=…` | [`release-validation`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/release-validation/SKILL.md) (tier I) |
| In-place upgrade (X→Y) | that an existing customer stack survives `update-stack` without rollback **and still works afterwards** | `make stacktest-upgrade` (pointer) | [`test-upgrade`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/test-upgrade/SKILL.md) |
| In-place upgrade with an extension installed (also on the weekly CloudFormation-upgrade schedule, while it is active, from the newest published release to the build under test) | that a CloudFormation stack of the newest published release, created from its version-pinned `idp-main_<version>.yaml` with that release's published `docs-by-status` extension installed and seeded with one processed document, an Admin user and a profile of the test's own, upgrades in the order the [v0.6.18 to v0.7.0 migration page](./migration-v0618-to-v070.md#upgrade-order) gives: updating the main stack first is refused by `idp-cli upgrade check` and by `ImageBootstrapPreflight`, each naming the extension stack and the export it imports, before any function or custom resource other than the image bootstrap's own is touched, and the stack rolls back with the extension still working; the extension then updates to the build's version and the main stack after it, `idp-cli upgrade check` passes afterwards, the integration suite's Step 3 processes `lending_package.pdf`, the extension is still registered and answering, the seeded document, user and profile are kept, no function carries the upgrade shim, and both stacks' `UpgradeNeutraliser` ran, the main one shimming as many functions as the check said it would. When the build changes no export the extension imports, the refusal is recorded as not applicable. Deploys and deletes one stack and one extension stack, and writes `result.json` and `summary.txt` in its work directory | `make stacktest-cfn-upgrade STACK_NAME=… TO_TEMPLATE_URL=…` | [`release-validation`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/release-validation/SKILL.md) (tier N) |
| Migration from `genai-idp-terraform` (also on the weekly Terraform-migration schedule, while it is active) | that a deployment of the separate [`awslabs/genai-idp-terraform`](https://github.com/awslabs/genai-idp-terraform) implementation, at one of the releases the driver pins (the weekly schedule takes a different one each week) and seeded with documents, users, a configuration edit, a baseline and a test set, moves onto this repository's module with every phase of `idp-cli terraform migrate-from-genai-idp-terraform`, keeping every object and item, and that afterwards both users sign in to the new deployment with their old passwords and keep their scope, a new document is processed by the new deployment only, and destroying the old deployment leaves the adopted resources and the Region's API Gateway CloudWatch role setting in place; the teardown sets that setting back to its value at the start before deleting the role upstream pointed it at. `VARIANT=mcp` also deploys upstream's MCP integration and runs the guide's manual procedure for it before `plan`, then checks that the old gateway and resource server are gone and that the new deployment has its own gateway; it has not been run yet. `VARIANT=mcp-datasets` adds both Test Studio datasets and checks that every dataset record and file is kept without being downloaded again, and cannot pass at the pinned upstream releases, whose dataset stacks never complete. Deploys and destroys both deployments: measured end to end at 166 minutes, 76 of them waiting on DynamoDB's two time-to-live intervals and 33 the adoption apply and writes `result.json` and `summary.txt` in its work directory | `make stacktest-terraform-migration OLD_NAME=… NEW_NAME=… TERRAFORM_MODULE_URL=…` | [`release-validation`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/release-validation/SKILL.md) (tier J) |
| In-place Terraform upgrade (X→Y) (also on the weekly Terraform-upgrade schedule, while it is active, from the newest published release to the build under test) | that a **Terraform** deployment of release X, seeded with documents, two users, a configuration edit, a baseline and a test set, survives `idp-cli deploy --terraform` against release Y's module: every bucket, table, user pool and key keeps its physical identity (so a `moved` block that is missing shows up as the replacement it would cause), every object and item is still there apart from the rewrites an upgrade makes by design (each named in `UPGRADE_REWRITES` and `upgrade_item_change` in the driver, such as the configuration library copy and the new revision of `default`, while the stored revisions must come through unchanged), both users sign in with their old passwords and keep their scope, the configuration edit, saved in a profile of the test's own because an upgrade re-saves `default` from the release, is still in that profile, the label stack moves to the new version, and a document uploaded afterwards still processes. It never passes `--terraform-allow-replace-stateful`, so a plan the deploy guard refuses fails the run and names the addresses; it records every address the upgrade plan destroys or replaces, and fails when the re-plan straight after the upgrade is not empty, judged by the same check as the nightly Terraform run's re-plan. The Terraform counterpart of the in-place upgrade row above; deploys and destroys one deployment, and writes `result.json` and `summary.txt` in its work directory | `make stacktest-terraform-upgrade STACK_NAME=… ADMIN_EMAIL=… FROM_MODULE_URL=… TO_MODULE_URL=…` | [`release-validation`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/release-validation/SKILL.md) (tier K) |
| Terraform with CloudFormation denied (also on the weekly Terraform no-CloudFormation schedule, while it is active, against the module the build publishes) | that the Terraform module deploys and runs where every `cloudformation:` action is denied, which the offline guard in `terraform/translator/tests/test_offline_templates.py` can only check in the module's text. It runs `idp-cli deploy --terraform --terraform-no-label` with credentials from an `sts:AssumeRole` of the deploy role carrying a session policy that denies `cloudformation:*`, after a control call shows the role alone may call CloudFormation and a probe shows the policy refuses `ListStacks` and the Cloud Control `ListResources` and still allows ordinary reads; then the re-plan under the same deny must be empty, no CloudFormation stack named after the deployment may exist, `samples/lending_package.pdf` must be processed to a SUCCEEDED state machine execution, and, under a fresh denied session, `idp-cli process --dir` and `idp-cli status --document-id --wait` by `--stack-name` must process a second copy (completed, or held for review by the routing rules) and log that the deployment was resolved through its Parameter Store contract and not through CloudFormation. The host has the feature platform on and `EnableExtensionTerraformRunner=true`, which since the runner's removal in 0.7.1 keeps only the runner's state location, and the sample extension is then installed with `idp-feature-cli deploy --terraform` and a local state (using the template URL from the command the web UI's Terraform configuration shows), re-planned (empty), updated (its `LogLevel` changed, which its functions must then carry) and uninstalled, each under a fresh denied session. Next, through the web UI's API, `startExtensionTerraformRun` and `getExtensionTerraformRun` must each be refused with the message that the runner was removed in 0.7.1, and the host's state must hold no ECS resource or other resource of the runner and still hold its state bucket. Last, the extension is installed with `idp-feature-cli deploy --terraform --terraform-state runner` from a directory of its own, whose state object in that bucket must then hold its resources, and destroyed the same way, after which that object must be gone or empty. After each install `listInstalledFeatures` must list it as installed by Terraform, and after each uninstall nothing of it may remain. CloudTrail must then hold no CloudFormation or Cloud Control event by any of those sessions or by a role named after the deployment, judged only once CloudTrail has delivered the probe's refused calls for both services; the roles the local-state install created are shown to be named after the deployment. It covers the deploy, the re-plan, one document's processing and the sample extension's lifecycle with a local state and with the runner's state, not every function: the agents, the other features and the extension's own page are not driven, and the update changes a parameter rather than the version. Refused calls by the deploy session fail the run too, with no exception, and are counted separately: with the label off, `idp-cli deploy` reads no label and so makes no CloudFormation call. The deny is on the deploying identity only, not a service control policy over the account, so the deployment's own roles are covered by the CloudTrail check alone. A role-chained session lasts one hour, so the apply has to finish inside it. Deploys and destroys one deployment and one extension, creates no IAM role of its own (CI deploys the host with `DeployInVPC=true` in its test VPC), and writes `result.json`, `summary.txt` and `cloudtrail-events.json` in its work directory. Given the headless module's URL (`idp-terraform-headless-<version>.zip`, which every release publishes) it runs the same deploy, re-plan, label check, document and CloudTrail check on that module and leaves out the `idp-cli` by-stack-name phase and the extension phases, because the headless module has no web UI, Cognito or feature platform, and so no Parameter Store host contract for `idp-cli` to resolve it through; that run is the headless module's apply test | `make stacktest-terraform-no-cloudformation MODULE_URL=…` | [Terraform deployment](./terraform.md#what-still-uses-cloudformation) |

### The UX review, and recording it

`make ux-test STACK_NAME=…` prepares a throwaway Cognito user and a session, then a
person or the assistant drives the flows in `scripts/ux_flows.yaml` in a real browser
and reports functional pass/fail per flow plus ranked usability findings. It is
deliberately not a script: a shell script can assert that a page returned 200, not
that the page made sense.

The review can also be **recorded as a narrated, captioned video**, so a finding can
be shown to the team instead of re-demonstrated live:

```bash
make ux-record-deps                                    # ffmpeg, ffprobe, boto3, Pillow
./scripts/ux_recorder.py start --stack <STACK> --persona Admin --url-contains cloudfront \
    --say "We start on the Test Studio sets tab."
./scripts/ux_recorder.py mark "Open the annotation queue" --say "We open the queue …"
./scripts/ux_recorder.py stop --say "That ends the review."
AWS_PROFILE=default ./scripts/ux_recorder.py render --voice Ruth   # --dry-run first
```

The recorder attaches a second DevTools session to the tab being driven, captures
frames only when the screen changes, and re-paces the result for a viewer: idle
gaps clamped, paused stretches dropped, narration spoken by Amazon Polly, every
click drawn on the frame that was on screen when it happened. Output — `review.mp4`,
`review.srt`, `segments.json`, `review.md` — lands under gitignored
`scratch/ux-recordings/`, in a session directory that also holds the tab's address
and title and a click log (`events.jsonl`, `timeline.json`) that labels clicks with
text from the page. **A recording of a live stack shows real documents and
nothing is redacted: never commit the session directory or attach any of it to a
pull request.** One exception is a finished product-demo video its author chooses
to publish: the author uploads that `demo.mp4`, and nothing else from the session, to
get its asset URL for the demo videos page. The MR UX test's mp4 of the CI review
stack, which holds only shipped example data, is the other. What a click label can
hold is set out under Privacy in
[`ux-test`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/ux-test/SKILL.md#privacy).
Details:
[`scripts/README.md`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/scripts/README.md#ux-review-and-demo-recorder-ux_recorderpy).

**On a merge request the same review runs unattended.** When a non-Draft MR to
`develop` changes `src/ui/`, the advisory `ai_ux_test` job tests the MR's UI build in
a confined headless browser against the long-lived review stack `idp-ux-nightly`, and
appends its findings and a narrated video to the automated code-review comment for
that commit. It gates nothing. `make ai-ux-test-local MR=<iid>` runs the same test in
Docker as a dry run, and `make ai-ux-browser` starts only the confined browser, with
DevTools on `127.0.0.1:9222`, for an interactive session on a machine with no local
Chrome. Contract:
[`ux-test-ci`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/ux-test-ci/SKILL.md).

### First-time-user stories

[`scripts/ux_stories.toml`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/scripts/ux_stories.toml)
holds stories that say only what a person wants, each with the personas it runs as and
whether each persona's role should be able to do it, be refused, or not be offered it
at all. A model that knows the product only through this documentation attempts each
story in a confined headless browser, searching and reading these pages through tools
of its own and noting every hesitation and dead end as it goes. Every tool call is
journalled, and the verdict — done, stuck, refused as the docs say, offered a control
the docs say the role lacks, and so on — is computed from that journal and the
persona's expected access, never from the model's prose, so one run of a story can be
compared with the next. Each story is told to change nothing on the shared review
stack, and a best-effort guard in front of the browser refuses the saves it
recognises: a story whose task ends in a save stops at that step and says so.

`make ai-ux-test-stories-local STORY=<id>` runs a story in Docker as a dry run
(`MR=<iid>` runs the stories that MR's added CHANGELOG entries select, and
`INTERACTIVE=1` lets you watch it live), `make ai-ux-test-stories-pair` starts the
confined browser and prints the command for a Claude session you start to play the
user, and `make ai-ux-test-stories-list` and
`make ai-ux-test-stories-search Q="…"` are the authoring loop. In CI, the advisory
`ai_ux_test_stories` job runs the stories a non-Draft MR's added CHANGELOG entries
select and replies in the code-review thread, and every night the nightly set runs
and feeds a digest of regressions; none of it gates anything. Procedure:
[`ux-test-stories`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/ux-test-stories/SKILL.md);
unattended contract:
[`ux-test-stories-ci`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/ux-test-stories-ci/SKILL.md).

## 7. Benchmarks

`make benchmark-release VERSION=… PREV=…` runs the release-vs-release A/B —
accuracy, completeness, cost, latency and confidence calibration against the
previous published release. The wider suite in `benchmarks/` (a config × document-size
matrix with exact ground truth) is what produces the published
[Configuration Guidance](./benchmarking/config-guidance.md) and is the gate for any
change that could move accuracy or cost.

Start at the [Benchmarking Guide](./benchmarking/index.md); read
`benchmarks/matrices/METHODOLOGY.md` before writing down a number, and the
[`run-benchmarks`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/run-benchmarks/SKILL.md)
procedure before running one.

## Where results are recorded

A test that leaves no record cannot be cited later, so three of the layers above
write one:

| Record | What it holds |
|---|---|
| [Release Validation Records](./release-validation/README.md) | one file per release, never overwritten: every tier that needs a live stack, its verdict, and what it found |
| [`security/test-results/<version>/`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/tree/develop/security/test-results) | redacted per-test snapshots of SRT, ZAP DAST, RBAC static + dynamic and, when it was run for that release, the AWS Continuum penetration test |
| [Release Benchmark Audit Trail](./benchmarking/releases/README.md) | the release-vs-release A/B, with `n` and spread on every claim |

Everything else — raw logs, probe output, UX recordings — stays in gitignored
`scratch/`. Records are public-safe by construction: account ids, VPC/subnet/security-group
ids, API hostnames, pool ids, stack physical ids and local paths are replaced with
placeholders.

## Running the whole battery

One release validation exercises every layer on this page in a fixed order, on real
stacks, and writes the three records above. It is a two-day job, driven by the
[`release-validation`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/.claude/skills/release-validation/SKILL.md)
procedure — the umbrella over every per-tier procedure linked here. The per-tier
`make` targets stay runnable on their own, which is how you validate a single change
without validating a release.
