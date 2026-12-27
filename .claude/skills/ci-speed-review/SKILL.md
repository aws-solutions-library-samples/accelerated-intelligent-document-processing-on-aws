---
name: ci-speed-review
description: "Use for 'why is CI slow?', 'speed up the test run' or 'review CI wall-clock time': a manual, holistic review of the static CI jobs on both platforms that finds the bottlenecks and proposes changes that cut wall-clock time without reducing coverage."
---

# CI Speed Review: cut the wall-clock time of the static CI run without losing coverage

Use this skill when asked to look at how long CI takes as a whole: "why does every PR
wait 40 minutes?", "find the bottlenecks in CI", "make the test run faster without
dropping coverage". It covers the static, no-AWS jobs that both CIs run on every pull
or merge request (lint, types, the test suites, the coverage ratchet, the Terraform,
DMN and image-build checks, the SRT scan). It does not cover `integration_tests` or
the other scheduled deploy tiers, which are not merge gates (see "CI parity between
GitHub and GitLab" in `CLAUDE.md`).

This is a procedure, run by hand, and it is deliberately not a gate. It adds no
script, `make` target or CI job, and it must not leave one behind: the 0.7.1 cycle
builds no new gate tooling (`.claude/rules/lint-and-gates.md`), and a time limit on
a test fails on a slow runner rather than on a slow test. It uses the commands that
already exist plus short throwaway scripts under `scratch/`. It drives no AWS stack.
It needs `gh` with read access to the GitHub repository and `glab` with access to the
GitLab project; the remote gate runner in the development account is optional.

The deliverable is a report under `scratch/ci-speed-<date>/` with before and after
timings, and one pull request per independent change, each verified by real CI
timings before and after.

## How this repository's CI is laid out, and where to read it

Do not trust a list of jobs written in prose, including this one; read the
configuration.

- **GitHub**: `.github/workflows/developer-tests.yml` holds the parallel test and lint
  jobs; the SRT scan is in `security-checks.yml`; `dep-audit.yml` is path-filtered and
  runs only when a dependency file changes. The shared setup is the composite action
  `.github/actions/python-env`. `developer-tests.yml` triggers on `pull_request` and
  `workflow_dispatch` only, so there are no `develop` push runs to sample; a `develop`
  sample is a dispatch (`gh workflow run developer-tests.yml --ref develop`).
- **GitLab**: `.gitlab-ci.yml`, stage `fast_checks`, runs the same gates on every push
  and merge request, in Kubernetes pods whose CPU count is set per job by
  `KUBERNETES_CPU_LIMIT`. The nightly schedule also runs `integration_tests`, which is
  hours long and not what a merge request waits for, so leave it out of the critical
  path.
- **The suites inside the jobs**: `scripts/run_all_tests.py` (the registry, and
  `make test-packages-cicd` as `--ci`, with suites run concurrently within
  `TEST_CPUS`), `scripts/coverage_all.py` (`make coverage-all-cicd`, every coverage
  tree, each given an explicit worker share), `scripts/check_coverage_debt.py` (the
  ratchet and the tree registry `TREES`), and `lib/idp_common_pkg/Makefile`
  (`test-unit-cicd`, the `idp_common` suite under `PYTEST_PARALLEL`).
- **Which gates must exist on both sides**: `SHARED_GATES` in
  `scripts/tests/test_ci_gate_parity.py`. **Which contexts must be required**:
  `MUST_BE_REQUIRED` in `scripts/tests/test_check_branch_protection.py`.
- **Background**: `scripts/sdlc/docs/CI_TEST_COVERAGE.md` and `docs/testing.md`.

## Step 1: measure from real CI, on both platforms

Local timings are a guide to where time goes; they are never the before and after
figure. The shared development host is loaded by other sessions, and its CPU count,
memory and installed tools differ from both CI runners.

### Pick the samples

Take several runs per platform, at least three, and report the spread (minimum,
median, maximum) rather than one figure. GitHub's hosted runners vary a lot between
runs: in #3201 the UI job, which that change did not touch, took between 9.6 and 16.3
minutes across one afternoon's runs, about 1.7 times. GitLab's pods were much steadier
in the same comparison.

- Prefer runs that **started close together**: a `develop` dispatch and PR runs
  started within the same few minutes meet the same runner fleet. #3201's fairest pair
  was a dispatch on `develop` and two PR runs, all started at 16:20 UTC.
- Use **successful** runs only. A failed job stops early, and a cancelled one stops
  wherever it was.
- Use an **unchanged job in the same run as a control**. If the job you did not touch
  is 30% slower in the "after" run, that runner was slow, and the job you did change
  has to be read against that.
- `gh run rerun <id>` replays the original event payload, so it measures the same code
  again. That makes it a valid way to take another sample of one commit, and the wrong
  way to measure a newer base.

### GitHub

```bash
# Recent runs of the workflow: id, event, branch, head, start and end
gh api "repos/{owner}/{repo}/actions/workflows/developer-tests.yml/runs?status=success&per_page=30" \
  --jq '.workflow_runs[] | [.id, .event, .head_branch, .head_sha[0:9], .run_started_at, .updated_at] | @tsv'

# Every job of one run, with its start and end
gh api "repos/{owner}/{repo}/actions/runs/<run-id>/jobs?per_page=100" \
  --jq '.jobs[] | [.id, .name, .started_at, .completed_at] | @tsv'

# The steps of one job: setup, install, test, coverage and artifact steps each get a line
gh api "repos/{owner}/{repo}/actions/runs/<run-id>/jobs?per_page=100" \
  --jq '.jobs[] | select(.name == "<job name>") | .steps[] | [.name, .started_at, .completed_at] | @tsv'

# A job's log, for pytest's own summary line and xdist's worker line
gh api "repos/{owner}/{repo}/actions/jobs/<job-id>/logs" > scratch/ci-speed-<date>/<job-id>.log
grep -n "created: \|workers \[\| passed\|measuring " scratch/ci-speed-<date>/<job-id>.log
```

Do the arithmetic (durations, medians, the critical path) in a short Python script
under `scratch/` that reads the saved JSON, rather than in a shell pipeline.

The `Unit Tests (idp_common)` job uploads an artifact, `test-reports`, holding
`test-results.xml`, the JUnit record with the `time` of every test case:
`gh run download <run-id> -n test-reports -D scratch/ci-speed-<date>/<run-id>`.
The other trees write their JUnit records beside their coverage reports on the runner
(`run_record_path` in `scripts/check_coverage_debt.py`) but do not upload them, so for
those trees the per-test figures come from a local run (Step 2).

### GitLab

Reach the GitLab API only through `glab`, with the host of the `origin` remote.

```bash
glab api --hostname <gitlab-host> "projects/<project-id>/pipelines?ref=develop&status=success&per_page=20"
glab api --hostname <gitlab-host> "projects/<project-id>/pipelines/<pipeline-id>/jobs?per_page=100"
glab api --hostname <gitlab-host> "projects/<project-id>/jobs/<job-id>/trace" > scratch/ci-speed-<date>/gl-<job-id>.log
```

Each job carries `duration` and `queued_duration`. Report the queue time separately: a
job that waits ten minutes for a pod is a runner-capacity problem, not a test problem,
and nothing in this tree changes it. GitLab runs `fast_checks` on every branch push,
so pushing a branch gives a GitLab sample with no merge request.

### Name the critical path

The critical path is the job a pull request actually waits for: the latest-finishing
job among the checks that must pass, per run. On GitHub that is the longest job of
`developer-tests.yml`, compared with the SRT job of `security-checks.yml`, which runs
in parallel. On GitLab it is the longest non-manual job of `fast_checks` that is not
`allow_failure: true`.

Write down, per sample, the longest job and the second longest, and the gap between
them. The gap is the most any change to the longest job can save before the second
one becomes the critical path. #3077's split of `unit_tests` was justified that way: a
replay of 40 runs showed a median saving of about 10 minutes, and showed that once the
suite got about 30% faster the split would save nothing, because `Terraform Checks`
would then be the limit. After #3201 `Terraform Checks` was the longest GitHub job in
every run that PR measured. Re-measure rather than assuming either is still true.

## Step 2: break the critical path down

For the critical-path job, and for any job within a few minutes of it, account for
the whole duration:

| Phase | Where to read it |
|---|---|
| Runner start, container pull, checkout | The first steps of the job in the jobs API |
| Environment and install (`python-env` on GitHub, `&python_setup` on GitLab; Node, `npm ci`, cfn-lint where a job asks for them) | The setup steps; on GitLab the trace's section timestamps |
| Collection | pytest's time to its first result, and the `--collect-only` measurement below |
| Test time | pytest's own summary line (`N passed ... in 1234.56s`) |
| Coverage combine and the ratchet | The coverage and ratchet steps |
| Artifact upload and result publishing | The last steps |

Then look inside pytest. Pin the checkout first: run through `make`, or, for a direct
`pytest`, put every `lib/*` package root of this checkout on `PYTHONPATH`, absolute
(read the value from `make --dry-run -C lib/idp_common_pkg test-unit`). A `REFUSED:`
line from the provenance guard means the run did not happen. Keep local workers low on
the shared host (`-n 2`), and run whole-tree measurements on the remote gate runner
(`make remote-gate TARGET="<target>"`) rather than locally.

- **Per-file and per-test durations.** `make test-cicd -C lib/idp_common_pkg
  SKIP_INSTALL=1 PYTEST_PARALLEL="-n 2" PYTEST_ARGS="--durations=50" COV_FLOOR=` for the
  `idp_common` suite; for a single coverage tree, `python3 scripts/coverage_all.py
  --only <tree> --workers <the share CI gives it>`. From CI's `test-results.xml`, sum
  the `time` of the test cases per file: a file of many cheap cases is a different
  problem from one expensive case. `--durations` also separates `setup` from `call`,
  and expensive setup repeated per case was most of the cost #3200 removed.
- **How evenly the xdist workers are loaded.** pytest does not report per-worker
  time. Write a few-line plugin under `scratch/` that, in `pytest_runtest_logreport`,
  appends the worker id (`PYTEST_XDIST_WORKER`), the node id and the duration to a
  file per worker, and load it with `-p` and `scratch/` on `PYTHONPATH`. Uneven totals
  usually mean one huge parametrised file or one slow test finishing last; xdist's
  `--dist` mode decides how tests are dealt out.
- **Per-worker setup cost.** Every xdist worker imports and collects the whole suite
  before it runs a test, so collection cost is paid once per worker. In the same
  plugin, record the time from `pytest_sessionstart` to the first test, per worker.
- **Collection cost.** Time `pytest --collect-only -q -p no:randomly <root>`, best of
  three, on as idle a host as you can get. For the cost per module, add a
  `pytest_collect_file` or `pytest_pycollect_makemodule` hook to the scratch plugin
  that records the CPU time of each module's import, as #3099 did, or use
  `python -X importtime`. Look for work done at import: parsing every template,
  scanning the tree, starting `git`.
- **The workers the job actually started.** Read xdist's `created: N/N workers` line
  from the log and compare it with the CPUs the job has. Read it; do not infer it from
  the configuration.

## Step 3: find the bottlenecks

These are the kinds this repository has already had. Read the linked pull requests
for what was measured and what was done; each one is a worked example of the whole
procedure.

- **Serial suites that could run in parallel (#3103).** `make test` and
  `make test-packages-cicd` used to run one suite at a time. They now run suites
  concurrently within `TEST_CPUS`, the slowest first. The list of slow suites in
  `scripts/run_all_tests.py` was timed before #3098 and #3200 made many suites cheaper,
  so check whether its order still starts the slowest suites first. #3103 also removed
  suites that ran twice, once in the package job and once under coverage.
- **Jobs that could be split (#3077, done in #3201).** Two steps in one job that do not
  read each other's output can be two jobs. The split pays only when that job is the
  critical path by more than the second job's margin, and it costs a second
  environment build. A new job is a new requireable context, so `MUST_BE_REQUIRED`,
  the coverage-closure tests in `scripts/tests/test_coverage_debt.py`
  (`--require-tree` and `--measured-elsewhere`), `scripts/tests/test_documented_counts.py`
  and the documents that describe the jobs all move with it. Read the suites a job runs
  before removing a toolchain from it: some `scripts/tests` files run basedpyright,
  Node or the UI's Vitest live.
- **Wrong worker counts (#3075 and #3201).** With `psutil` installed, `-n auto` counts
  physical cores, which started 2 workers on GitHub's 4-vCPU runners; inside a GitLab
  pod it counts the node's cores, which started more workers than the pod's CPU
  limit. `PYTEST_XDIST_AUTO_NUM_WORKERS`, which xdist reads first, is now set to the
  job's CPUs on the jobs that use `-n auto`. `coverage_all.py` passes each tree an
  explicit share instead, and its `cpu_count()` still counts the node's CPUs inside a
  GitLab pod.
- **Expensive collection or parsing (#3099, #3191, #3183).** Module-level work in test
  files, repeated in every worker. What worked: parse each template once per process
  and hand each caller a copy (`gate_premises.load_template`); use libyaml's
  `CSafeLoader` where PyYAML has it, falling back to `SafeLoader`; look for the
  searched name in a file's text before parsing it (#3186 for #3183, and
  `test_custom_resource_physical_ids.py` in #3099); build a directory index once
  instead of walking the tree per lookup.
- **Repeated botocore or model loading (#3098).** Every new AWS session used to re-list
  and re-parse botocore's service data. A `conftest.py` now shares the parsed data
  between the sessions of one test process, and checks at the end that no test changed
  it. A new pytest root with its own `pytest.ini` does not load the repository-root
  `conftest.py`, so check that `scripts/tests/test_shared_botocore_cache.py` covers it.
- **A few very slow tests (#3180, done in #3200).** Most of the cost turned out to be
  setup repeated for every case (a template parsed per case, a preset merged per save,
  moto copying whole tables, images drawn one byte at a time), which can be done once
  without dropping any case. Dropping cases came last, and only with the fault
  injection in Step 5.
- **Duplicated environment builds across jobs.** Every Python job builds the same
  environment through `python-env` or `&python_setup`. Sum the setup steps across
  jobs: that is runner time, and it is wall-clock time only on the critical-path job.
  A split adds one, so count it in the trade.
- **Test-isolation problems that force serial runs (#3205, #3206).**
  `patch.dict(sys.modules, ...)` around an import removes every module the block
  imported for the first time, and numpy cannot be imported twice in one process, so
  the next test to need it fails depending on order. A `sys.path.pop(0)` that removes
  the wrong entry lets `idp_cli` resolve to another checkout. These look like "this
  suite has to run serially" and are not. Probe with `-p no:randomly`, pairs of files
  in one process, and single tests run alone. The fixes are `modules_stubbed` in
  `lib/idp_common_pkg/tests/unit/_handler_loading.py` and removing a path entry by
  value.

## Step 4: propose and rank the changes

For each candidate, write down:

1. **The wall-clock time it saves on the critical path**, not in the job it touches. A
   saving in a job that is not on the critical path saves runner minutes and no
   waiting, until that job becomes the critical path. Use the per-run samples from
   Step 1: the new critical path of a run is the longest of the other jobs and the
   changed job's new estimate. Replaying the saving over many runs, as #3077 did, gives
   a median and the share of runs with no gain.
2. **The risk**, in roughly increasing order: a test-only change that keeps every test
   ID and every assertion; a worker count or concurrency change; a CI layout change
   (both CIs, the parity, closure and branch-protection tests, and the documents); a
   change that reduces the cases a test runs. A change to product code to make tests
   faster is out of scope for this skill.
3. **What it depends on.** Some savings disappear after another lands. #3077 was
   ordered after #3073 (#3098) for that reason. Re-measure after each merge before
   starting the next dependent change.

Rank by saving against risk, and put the ranking in the report with the reasoning for
each rank.

## Step 5: prove that coverage is not reduced, for every change

A faster run that checks less is not the goal, and each of these is required for
every change:

- **The same test IDs.** Collect before and after with
  `pytest --collect-only -q -p no:randomly` per affected root, sort both lists, and
  compare them (`comm -3`). Every ID that disappears needs a written reason in the PR,
  one per ID or per group of cases with the same reason, as #3200 gave for each reduced
  file. A renamed test is a removal and an addition; say so. Also compare passed and
  skipped counts from the CI logs before and after: a missing tool turns tests into
  skips, and a skip count that rises is coverage lost.
- **The coverage ratchet and the per-tree reports.** `make check-coverage-debt-cicd`
  (with `make coverage-all-cicd` first), or the CI run of the PR, must pass with no
  change to `scripts/coverage_debt.json`. Compare the tree totals and the per-file
  figures before and after. Never use `--write` to make it pass.
- **Fault injection for every test made cheaper.** For a test whose setup was cached,
  whose cases were reduced or whose input was shrunk, inject faults into the product
  lines the dropped or changed cases ran, one at a time, and show the cheaper test
  still fails. Copy the file aside under `scratch/` first, restore it from that copy,
  delete `__pycache__` between faults and run with `-B`. Report each fault with what
  failed before and after, as #3200 did in its tables, including faults neither version
  catches. #3182 is the larger version of the same method over 369 faults; its
  tables show what "unnoticed" looks like.
- **CI parity.** `scripts/tests/test_ci_gate_parity.py` must still pass, and any gate
  moved on one platform moves on the other.

## Step 6: deliver

- **The report**: `scratch/ci-speed-<date>/report.md`, with the commit measured, the
  run and pipeline IDs sampled, the before figures with their spread, the critical path
  and its margin, the breakdown from Step 2, the ranked candidates, and for each change
  made, the after figures from its own CI runs. Distinguish what was measured, what
  was inferred and what is still unknown.
- **One pull request per independent change**, branched from `develop` (`fix/` or
  `feature/`), each with its before and after timings from real CI in its description.
  A timing change is the one case where a PR's own CI run is the measurement, so it
  cannot be batched with unrelated work: a batch's run would measure the batch. Take
  the "before" from a `develop` dispatch started at the same time as the PR's run.
- **The other gates still apply.** A change to tests or CI configuration needs its CI
  run; it is not a documentation change, so it does not merge on local checks.

## Hazards learned in this cycle

- **Runner variance.** GitHub runners vary by up to about 1.7 times for the same job.
  Never compare one "before" run with one "after" run taken hours apart. Use
  simultaneous samples and an unchanged control job.
- **`-n auto` is per process.** Each pytest process that asks for `auto` asks for the
  whole machine, so four concurrent trees each on `-n auto` ask for four machines.
  That is why `coverage_all.py` and `run_all_tests.py` hand out explicit shares within
  a budget. `coverage_all.py --only <tree>` hands that tree every CPU; pass
  `--workers N` to reproduce the share CI gives it.
- **A coverage tree may decline xdist.** `Tree.serial` in
  `scripts/check_coverage_debt.py` keeps a tree serial. No tree declares it today, and
  both attempts to justify one were measured down; the bar is a paired measurement, per
  file, at the worker count CI gives that tree.
- **Suites that run their subject as a subprocess undercount coverage when measured
  the wrong way.** Measured with plain `pytest --cov -n auto`, the `scripts/hooks`
  suites lost 10 to 33 points, which looks like a worker-count effect. The cause is the
  missing subprocess instrumentation: the subprocess measures nothing unless
  `COVERAGE_PROCESS_START` is set, which `coverage_all.py` arranges
  (`subprocess_coverage_env`). Measure such a tree through `coverage_all.py`, and
  before believing a coverage drop, re-measure the file's own suite alone.
- **Never `pkill` or `killall` by pattern.** The host is shared, and a pattern matches
  other sessions' processes; `pkill -f remote_gate.py` once killed every session's gate
  client. Record the PID of what you start and kill only that PID. `pgrep -f <script>`
  also matches the shell running the check, so use a sentinel file for liveness.
- **Do not use `git stash` across worktrees.** The stash is shared by every worktree of
  the repository, and concurrent sessions have popped each other's stashes. To prove a
  test red, copy files aside under `scratch/` and copy them back.
- **`make premerge-remote` duplicates GitHub CI.** It runs the same gates for about an
  hour and a few dollars, on a CodeBuild host that is neither CI runner, so its timings
  are not CI timings. Use the PR's own CI run as both the gate and the "after" figure,
  and use the remote runner only for a single heavy measurement the host cannot take
  (`make remote-gate TARGET="<target>"`).
- **GitHub refuses a push that changes `.github/workflows/` through a token without
  the `workflow` scope.** If the configured credential lacks it, push through the `gh`
  credential (`gh auth setup-git`) rather than dropping the workflow change from the
  PR.
- **Do not merge `develop` in just to stay current.** Every merge starts a new CI run
  and changes what the "after" figure measures. Merge it only when the PR conflicts
  (a conflicting PR gets no GitHub checks at all), when a change it depends on has
  landed, or immediately before the final measurement and merge.
