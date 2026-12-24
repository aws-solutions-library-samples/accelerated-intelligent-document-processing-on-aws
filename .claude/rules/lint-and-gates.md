# Lint and gate rules

Applies to every change. It lists the local gates to run, how lint debt and gate
exemptions are handled, and how CI parity is kept.

## Must
- Before every commit, run `make lint` (or `make fastlint`), `make test` and
  `make typecheck`.
- Read the SRT result on the PR before merging; both CIs run it on every PR. Run
  `make srt-scan` locally only when you need the answer before CI does, and then
  read its findings table instead of trusting the exit code.
- Run `make dep-audit` whenever dependencies change. Both CIs run it only nightly
  and when a change touches a dependency file, the allowlist, the audit's scripts
  or its CI definition, so it is not a check every PR gets.
- Use `make lint-cicd` when you need the CI-equivalent run. A UI-lint checksum hit
  is a skip, not a pass.
- When the shared host is loaded, run heavy gates with `make premerge-remote`
  (or `make remote-gate TARGET="<target>"` for one of them).
- To find out whether a file is linted, run
  `python3 scripts/check_lint_debt.py --explain <path>`. Ruff's own probes
  misreport excluded files.
- To pay down lint debt, fix the file and run `scripts/check_lint_debt.py --write`.
  For formatting debt, name the path explicitly in `ruff format <path>`.
- Register every gate exemption in `scripts/tests/gate_exemptions.json`, and
  for each entry:
  - give one member's worth of reason
  - compute the premise where possible (otherwise write `JUDGEMENT`)
  - add a ratchet, or a stated `ratchetGap`
  - name the exemption constant with a word from the exemption vocabulary
- When you fix an SRT finding in source, delete its entry in
  `scripts/srt/issues.json` too. Give every suppression and every dep-audit
  allowlist entry a specific justification.
- Treat the whole-tree `make typecheck` as the type gate.
  `make typecheck-pr` is a local convenience only.
- Keep the GitHub and GitLab gate sets identical when you add or move a gate.
- Before you merge a change on the deploy path, make sure it has had a GitLab
  `integration_tests` run. Spend that run once per batch, not once per PR.
  Every `integration_tests` job and every scheduled deploy run share the
  `integration_deploy` resource group, which runs one job at a time, in no
  set order, for one to three hours each. So a queue of separately tested PRs
  runs one after another and can take most of a day. Get each PR's evidence from
  its review, its GitHub CI and live checks in the dev account. Then merge the
  ready PR heads into one batch branch and run a single `integration_tests` job
  on its merge request. Merge the batch only when that job is green, and bisect
  the batch if it fails.
- Look for serial bottlenecks before you queue work, and fix them yourself
  rather than waiting or asking. A serial bottleneck is any shared one-at-a-time
  resource: the deploy lock, one runner, an account quota, a reviewer, or one
  agent's context. Before you add work to one, estimate the queue in front of it.
  If that queue is longer than the work, batch or parallelise the work, or move
  it somewhere else, such as the dev account or a local run of the same harness.
  Then report the change in your next update instead of asking first.
- Apply that to work already in flight, not only to new work. At every status
  check, scheduled wakeup or progress report, list everything that is waiting
  and what it waits on. That includes a CI run, a deploy slot, another PR's
  merge, a quota reset or a reply. For each wait, decide again whether it is
  still the fastest safe path. You have three remedies:
  - Batch it with other work that needs the same run.
  - Run the same check locally or in the dev account.
  - Judge that the run cannot change the answer. Every effect the change can have
    must already be checked by gates that passed, as a version bump is by its
    version gates. Then cancel the run, merge on the gates that passed, and say
    why in a PR comment.

  Also stop work that waits on a merge when it only needs the code. Start it on
  the branch head instead.
- Treat a wait you can only explain as "it was already queued" as a defect.
- Treat a red gate as blocking even though branch protection isn't enforced.
- When one session manages several PRs, spend GitHub CI once per batch, not once
  per PR, because waiting for a full runner pass on each PR in turn is the
  bottleneck. Verify each PR locally with `make premerge` (or the suites it
  touches), then merge the PR heads into one batch branch and open a single PR
  to `develop`. Merge that PR only when its full CI run is green, and close the
  individual PRs as superseded. `work-the-backlog` applies the same idea through
  `backlog/staging`.
- Decide whether a PR needs CI before waiting for it. A change that cannot
  affect any gate's result (documentation or comment text, CHANGELOG entries,
  skill and rule prose) may merge without waiting for the full CI run or the
  advisory AI review. First run the local checks that cover it:
  `make check-markdown-links`, `make fastlint` for a comment in a code file, and
  `scripts/tests/test_claude_rules.py` for `.claude/` changes. Then post a PR
  comment naming the checks you ran and why CI adds nothing, and merge with
  `ALLOW_UNCHECKED_MERGE=1`.
- Fix every finding against a PR's own diff in that PR before it merges, whether
  it came from the advisory AI review, a nested reviewer, a live test or your own
  check. File a new issue only for a defect that pre-dates the diff and lies
  outside its scope, and check that at the merge base. Fix a failure in a batch
  or nightly run in the batch when its cause is in the batch.
- Label a bug found in code merged to `develop` within the previous 14 days
  `escaped` as well as `bug`. In every backlog check-in and release status
  report, give the new `escaped` issues in the last seven days and the net
  closure ratio (issues closed divided by issues opened over the same period).
- In the 0.7.1 cycle, build no new gate tooling (a checker script, `make`
  target, CI job, meta-test, registry or exemption list) unless it replaces an
  existing gate. A fix's own regression test is not gate tooling.

## Must not
- Hand-edit the exclusion arrays in `ruff.toml`, or grow lint debt without
  `--allow-new-debt "<reason>"`.
- Exempt a directory when a file will do, or a file when a line will do.
- Attach one justification to a whole set of members.
- Write counts of files, gates, tests or other items into prose. Describe how to
  derive the number instead; `scripts/tests/test_documented_counts.py` enforces
  this.
- Unpin the `cfn-lint` version, or add a gate to one CI only.
- Put `[skip ci]` (or any equivalent) in a commit message, or skip hooks with
  `--no-verify`.
- Merge without CI when a change touches code, templates, IAM, dependency
  manifests, CI configuration, hooks, gate or suppression registries, or anything
  else on the deploy path, or when any check on the PR has already failed.
- Merge a PR while a finding against its own diff is open, or move such a finding
  into a new issue so the PR can merge.

## Verify with
- `make lint-cicd` and `make typecheck`
- `make test-hooks`
- `scripts/tests/test_gate_exemption_registry.py`,
  `scripts/tests/test_ci_gate_parity.py`, `scripts/tests/test_documented_counts.py`

## Sources
- [CLAUDE.md](../../CLAUDE.md): lint coverage, cfn-lint and the link checker, the
  gate exemption registry, and CI parity
- [.claude/skills/code-review/SKILL.md](../skills/code-review/SKILL.md): pre-submit checks
- [.claude/skills/srt-security-scan/SKILL.md](../skills/srt-security-scan/SKILL.md): SRT
  triage and suppression
- [.claude/skills/testing-qa/SKILL.md](../skills/testing-qa/SKILL.md): how to write a gate
  exemption
- [.claude/skills/work-the-backlog/SKILL.md](../skills/work-the-backlog/SKILL.md): batching
  PRs behind one CI run, fixing findings in the PR that caused them, and the
  `escaped` label and closure ratio in check-ins
- [scripts/sdlc/docs/REMOTE_GATE_RUNNER.md](../../scripts/sdlc/docs/REMOTE_GATE_RUNNER.md):
  running the gates on the remote gate runner
