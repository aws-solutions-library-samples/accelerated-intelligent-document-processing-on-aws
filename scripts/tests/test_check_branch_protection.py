# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for scripts/sdlc/check_branch_protection.py.

The script under test answers "do this repo's CI gates actually block a merge?"
by deriving the expected required-check list from ``.github/workflows/*.yml`` and
comparing it against the live GitHub API. These tests cover both halves —
parsing and assertion — **entirely offline**, using recorded API payloads, so
they run in CI with no token and no network.

Two behaviours are worth stating outright because getting either wrong makes the
script pass vacuously:

* ``on:`` is a YAML 1.1 boolean, so ``yaml.safe_load`` yields the key ``True``,
  not ``"on"``. Read only ``"on"`` and every workflow looks trigger-less, the
  expected list comes out empty, and nothing is ever reported as missing.
* a path-filtered ``pull_request`` trigger must NOT become a required check. Such
  a workflow does not run on a PR touching no matching path, so the check is
  never reported and a required one would sit pending forever, blocking every
  merge. This repo has three of those (``build-docs.yml``,
  ``generate-dep-manifest.yml``, ``dep-audit.yml``).

* the derivation must keep producing **all three** contexts that have to be
  required, not just the lint one. See ``MUST_BE_REQUIRED``: a guard covering one
  of the three let a plausible ``paths:`` filter drop both security gates out of
  the required set with the whole suite green.
* "cannot see" is not "not protected". The classic-protection endpoint needs
  repository admin and answers 404 without it, so a 404 alone cannot distinguish
  an unprotected branch from an invisible one. The tool resolves that with two
  further reads and reports a tri-state; these tests pin all four states.

The recorded payloads follow the shape of
``GET /repos/{owner}/{repo}/branches/{branch}/protection`` and
``GET /repos/{owner}/{repo}/rules/branches/{branch}``.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess  # nosec B404 - `make -n` only; -n never executes a recipe
import sys
from pathlib import Path
from textwrap import dedent
from typing import Any, Dict

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "sdlc" / "check_branch_protection.py"


def _load_script():
    """Load the checker by path (scripts/sdlc isn't on sys.path).

    Registered in ``sys.modules`` *before* execution: the module defines
    ``@dataclass`` types, and dataclasses resolves ``cls.__module__`` through
    ``sys.modules``, so an unregistered module fails to import with an obscure
    ``AttributeError: 'NoneType' object has no attribute '__dict__'``.
    """
    spec = importlib.util.spec_from_file_location("check_branch_protection", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


mod = _load_script()

EXPECTED = ["Dependency Audit (SCA)", "Static Checks (lint, types, scans)"]

# Every check context that MUST come out of the derivation as required-eligible,
# mapped to a gate command that anchors it to real work.
#
# Naming all three is the whole point of this constant. The guard it replaces
# checked only the job running `make lint-cicd`, so adding a `paths:` filter to
# `security-checks.yml`'s `pull_request` trigger — a change a maintainer might
# plausibly make to save CI minutes — collapsed the derived required set to
# ['Static Checks (lint, types, scans)'] with every test in this file still green. Both
# security gates silently dropped out, and worse, the tool would then have
# reported them under `unknown_required_checks`, actively advising an
# administrator to UN-require the SRT scan and the dependency audit.
#
# The names are asserted directly because that is the string branch protection
# has to match; the gate command is asserted alongside so that keeping the name
# while gutting the job's work also fails.
# The three test jobs are listed for the same reason the SRT gate is. (The
# dependency audit is in MUST_STAY_ADVISORY: dep-audit.yml is path-filtered.)
# `developer-tests.yml` used to be ONE job, so requiring the context that ran
# `make lint-cicd` happened to require the unit suites, the package suites and the
# UI tests along with it. It is now four independent jobs and each is its own
# context, so requiring only the lint one would leave every test suite advisory —
# a strictly weaker gate than before the split, reached by a change that looks like
# a speedup. Naming them here is what makes that regression fail. The Terraform
# offline gate is its own job for the same reason, so it is listed too.
MUST_BE_REQUIRED = {
    "Static Checks (lint, types, scans)": "make lint-cicd",
    "Scripts Coverage (gate suites)": "make coverage-all-cicd",
    "Unit Tests (idp_common)": "make test-cicd",
    "Package and Lambda Test Suites": "make test-packages-cicd",
    "UI Unit Tests": "npx vitest run",
    "SRT Security Review": "make srt-scan",
    "Terraform Checks (offline translate + validate)": "make terraform-check",
    "DMN Engine Build and Tests": "make dmn-engine-test",
    "Image Build Smoke": "make images-smoke",
}

# The mirror image: contexts this repo does produce, but not on every pull
# request, so requiring one would leave it pending forever and block every merge.
# Deliberately NOT asserted as required-eligible.
MUST_STAY_ADVISORY = {
    "build": "build-docs.yml is paths-filtered",
    "Generate Dependency Manifests": "generate-dep-manifest.yml is paths-filtered",
    "Dependency Audit (SCA)": (
        "dep-audit.yml is paths-filtered to the files that can change its verdict, "
        "and also runs nightly; a PR touching none of them never reports it"
    ),
    "Emulator Tests (advisory)": (
        "emulator-tests.yml is paths-filtered to the files whose connections it "
        "tests; a PR touching none of them never reports it"
    ),
    "Test Results": "action-created via check_name:, behind a conditional step",
    "AI PR Review (advisory)": (
        "ai-pr-review.yml is an advisory model review, not a gate: a job-level "
        "`if:` excludes drafts, its `branches:` filter selects only develop, and "
        "its `types:` are narrowed. Any one of those three makes requiring the "
        "context wrong, and the `if:` makes it actively misleading — GitHub "
        "reports a conditionally skipped job as SUCCEEDING, so the gate would "
        "pass on every draft PR without a review having run."
    ),
}

# ⚠️ Declared BELOW MUST_STAY_ADVISORY, not above it. Exemption discovery attaches
# the comment block immediately preceding a constant to that constant, and
# MUST_STAY_ADVISORY is found by its comment's PROSE rather than by its name — so a
# declaration inserted between the two detaches it, and
# scripts/tests/gate_exemptions.json's entry for it then reads as vanished.
#
# The one workflow whose trigger and job SHAPE has been decided deliberately: it
# narrows `branches:`, narrows `types:` and carries a job-level `if:` on a named
# job, and its context is pinned advisory above with the reason. Named as a single
# file rather than derived from that set, because the set answers a different
# question — "may this context be required?" — and using it here silently widened
# two assertions to workflows nobody had decided about.
SHAPE_DECIDED_WORKFLOW = "ai-pr-review.yml"


def _fully_protected(contexts: list[str] | None = None) -> Dict[str, Any]:
    """A recorded protection payload with everything this repo should require.

    ``enforce_admins`` is enabled here. It used to be ``False``, which meant this
    fixture — the suite's own definition of "fully protected" — described a
    configuration where an administrator can push straight past every required
    check and the review requirement. That is not the target state.
    """
    return {
        "required_status_checks": {
            "strict": True,
            "contexts": list(EXPECTED if contexts is None else contexts),
            "checks": [
                {"context": name, "app_id": 15368}
                for name in (EXPECTED if contexts is None else contexts)
            ],
        },
        "required_pull_request_reviews": {
            "dismiss_stale_reviews": True,
            "require_code_owner_reviews": False,
            "required_approving_review_count": 1,
            "bypass_pull_request_allowances": {"users": [], "teams": [], "apps": []},
        },
        "enforce_admins": {"enabled": True},
        "allow_force_pushes": {"enabled": False},
        "allow_deletions": {"enabled": False},
        "required_conversation_resolution": {"enabled": True},
    }


def _write_workflow(directory: Path, name: str, body: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(dedent(body), encoding="utf-8")


# --------------------------------------------------------------------------- #
# Deriving the expected check list from workflow YAML
# --------------------------------------------------------------------------- #


@pytest.mark.unit
def test_context_is_job_name_when_set_else_job_id(tmp_path: Path) -> None:
    """GitHub names the status check after the job's `name:`, else the job id."""
    _write_workflow(
        tmp_path,
        "w.yml",
        """
        name: W
        on:
          pull_request:
            branches: ["**"]
        jobs:
          named_job:
            name: Human Readable Name
            runs-on: ubuntu-latest
            steps: [{run: "true"}]
          unnamed_job:
            runs-on: ubuntu-latest
            steps: [{run: "true"}]
        """,
    )
    assert mod.expected_contexts(mod.discover_check_contexts(tmp_path)) == [
        "Human Readable Name",
        "unnamed_job",
    ]


@pytest.mark.unit
def test_on_key_parsed_as_yaml_boolean_is_handled(tmp_path: Path) -> None:
    """`on:` loads as the key True; missing that empties the expected list."""
    _write_workflow(
        tmp_path,
        "w.yml",
        """
        name: W
        on:
          pull_request:
        jobs:
          j:
            name: J
            runs-on: ubuntu-latest
            steps: [{run: "true"}]
        """,
    )
    contexts = mod.discover_check_contexts(tmp_path)
    assert mod.expected_contexts(contexts) == ["J"], (
        "a bare `pull_request:` trigger must still yield a required-eligible "
        "context — if this is empty, the True-vs-'on' key handling regressed and "
        "the script would report a pass against no expectation at all"
    )


@pytest.mark.unit
def test_quoted_on_key_is_also_handled(tmp_path: Path) -> None:
    """`"on":` loads as the string key; both spellings must work."""
    _write_workflow(
        tmp_path,
        "w.yml",
        """
        name: W
        "on":
          pull_request:
            branches: ["**"]
        jobs:
          j:
            name: J
            runs-on: ubuntu-latest
            steps: [{run: "true"}]
        """,
    )
    assert mod.expected_contexts(mod.discover_check_contexts(tmp_path)) == ["J"]


@pytest.mark.unit
@pytest.mark.parametrize("filter_key", ["paths", "paths-ignore"])
def test_path_filtered_pull_request_is_not_required_eligible(
    tmp_path: Path, filter_key: str
) -> None:
    """A required check that never reports blocks every merge forever."""
    _write_workflow(
        tmp_path,
        "w.yml",
        f"""
        name: W
        on:
          pull_request:
            {filter_key}:
              - 'docs/**'
        jobs:
          j:
            name: J
            runs-on: ubuntu-latest
            steps: [{{run: "true"}}]
        """,
    )
    contexts = mod.discover_check_contexts(tmp_path)
    assert mod.expected_contexts(contexts) == []
    assert "pending forever" in contexts[0].reason


@pytest.mark.unit
def test_non_pull_request_workflow_is_not_required_eligible(tmp_path: Path) -> None:
    """A push/schedule-only job never reports on a PR, so it cannot be required."""
    _write_workflow(
        tmp_path,
        "w.yml",
        """
        name: W
        on:
          push:
            branches: [main]
        jobs:
          j:
            name: J
            runs-on: ubuntu-latest
            steps: [{run: "true"}]
        """,
    )
    contexts = mod.discover_check_contexts(tmp_path)
    assert mod.expected_contexts(contexts) == []
    assert contexts[0].reason == "not triggered by pull_request"


@pytest.mark.unit
def test_matrix_job_is_excluded_because_context_is_suffixed(tmp_path: Path) -> None:
    """GitHub appends the matrix leg to the context, so it isn't static."""
    _write_workflow(
        tmp_path,
        "w.yml",
        """
        name: W
        on:
          pull_request:
            branches: ["**"]
        jobs:
          j:
            name: J
            runs-on: ubuntu-latest
            strategy:
              matrix:
                python: ["3.12", "3.13"]
            steps: [{run: "true"}]
        """,
    )
    contexts = mod.discover_check_contexts(tmp_path)
    assert mod.expected_contexts(contexts) == []
    assert "matrix" in contexts[0].reason


# --------------------------------------------------------------------------- #
# Conditional shapes that must NOT become required, tested in the direction
# MUST_BE_REQUIRED cannot test
#
# MUST_BE_REQUIRED asserts that three named contexts ARE eligible. That is the
# same direction as the bug these tests exist for: a derivation that wrongly
# calls a *conditional* context eligible keeps every MUST_BE_REQUIRED assertion
# green while advising an administrator to require a check that never reports on
# the branch. Only an assertion that a conditional shape comes out advisory
# catches it, so each shape below is constructed explicitly.
# --------------------------------------------------------------------------- #


@pytest.mark.unit
@pytest.mark.parametrize(
    ("filter_block", "checked_branch"),
    [
        # The concrete regression: narrowing security-checks.yml to `main` to save
        # CI minutes. `SRT Security Review` keeps its name and its `make srt-scan`
        # step, so MUST_BE_REQUIRED still passes, but the job no longer runs on a
        # PR targeting `develop`.
        ("branches: [main]", "develop"),
        ("branches: [main, 'release/*']", "develop"),
        ("branches-ignore: [develop]", "develop"),
        ("branches-ignore: ['dev*']", "develop"),
        # `release/*` must not match `release/a/b`: `*` stops at `/` in GitHub's
        # filter-pattern syntax, so this branch is genuinely not selected.
        ("branches: ['release/*']", "release/a/b"),
        # A negation that revokes an earlier match, in GitHub's documented
        # in-order precedence.
        ("branches: ['**', '!develop']", "develop"),
    ],
)
def test_branch_filter_that_excludes_the_checked_branch_is_advisory(
    tmp_path: Path, filter_block: str, checked_branch: str
) -> None:
    """A `branches:` filter that does not select the branch is the same hazard as `paths:`.

    GitHub leaves the check of a branch-filtered workflow **pending**, so
    requiring it blocks every merge into that branch permanently.
    """
    _write_workflow(
        tmp_path,
        "w.yml",
        f"""
        name: W
        on:
          pull_request:
            {filter_block}
        jobs:
          j:
            name: SRT Security Review
            runs-on: ubuntu-latest
            steps: [{{run: "make srt-scan"}}]
        """,
    )
    contexts = mod.discover_check_contexts(tmp_path, checked_branch)
    assert mod.expected_contexts(contexts) == [], (
        f"a pull_request filter that does not select {checked_branch!r} must not "
        f"yield a required-eligible context — requiring it would leave a check "
        f"pending forever and block every merge into that branch"
    )
    assert checked_branch in contexts[0].reason


@pytest.mark.unit
@pytest.mark.parametrize(
    ("filter_block", "checked_branch"),
    [
        ("branches: ['**']", "develop"),
        ("branches: [develop]", "develop"),
        ("branches: ['dev*']", "develop"),
        ("branches: ['**']", "release/a/b"),
        ("branches-ignore: [main]", "develop"),
        ("branches: ['!main', '**']", "develop"),
    ],
)
def test_branch_filter_that_selects_the_checked_branch_stays_eligible(
    tmp_path: Path, filter_block: str, checked_branch: str
) -> None:
    """The guard must not be so blunt that it makes every filtered workflow advisory.

    A `branches:` list that *does* select the branch is benign — treating it as a
    hazard would drop the two real required contexts out of the expected list and
    make `missing_required_checks` silently unable to fire.
    """
    _write_workflow(
        tmp_path,
        "w.yml",
        f"""
        name: W
        on:
          pull_request:
            {filter_block}
        jobs:
          j:
            name: J
            runs-on: ubuntu-latest
            steps: [{{run: "true"}}]
        """,
    )
    contexts = mod.discover_check_contexts(tmp_path, checked_branch)
    assert mod.expected_contexts(contexts) == ["J"]


@pytest.mark.unit
def test_block_sequence_branch_filter_is_read_the_same_as_flow_style() -> None:
    """The real workflows write `branches:` as a block sequence, not a flow list.

    Asserted against the live tree so the guard is exercised in exactly the YAML
    shape this repository uses — `branches:` as a block sequence containing `"**"`
    in both requireable workflows — rather than only in the flow-style fixtures
    above.

    The assertion is on the *reason* rather than on eligibility, so that it keeps
    testing what it says it tests. `**` must select every branch, so no context
    may ever be held back for a `branches` reason; if the block-sequence form were
    misread, every required context would silently drop out of the expected list
    and `missing_required_checks` could no longer fire. Checking the reason string
    keeps this test from also firing when a context becomes advisory for an
    unrelated reason, such as a job-level `if:`.

    Scoped to the contexts that are *meant* to be requireable, i.e. everything not
    pinned in :data:`MUST_STAY_ADVISORY`. A workflow may legitimately narrow
    `branches:` — ai-pr-review.yml filters to `develop` — and for such a workflow a
    `branches` reason is the correct answer rather than a misread. Asserting it of
    every context would make this test fail for the one shape it is not about, and
    the fix would be to loosen the assertion, which is how a guard stops guarding.
    """
    for branch in ("develop", "main", "release/1.2"):
        for ctx in mod.discover_check_contexts(mod.WORKFLOWS_DIR, branch):
            if ctx.workflow == SHAPE_DECIDED_WORKFLOW:
                continue
            assert "branches" not in ctx.reason, (
                f"{ctx.context!r} was held back from the required list for "
                f"{branch!r} with reason {ctx.reason!r}, but every requireable "
                f"workflow here filters on `**`, which selects all branches"
            )


@pytest.mark.unit
def test_untranslatable_branch_pattern_is_advisory_not_assumed_benign() -> None:
    """Filter-pattern syntax this tool cannot translate must fail towards advisory.

    `+` and character ranges are part of GitHub's syntax. Guessing that an
    untranslated pattern matches would advise requiring a check that may never
    report; guessing it does not is harmless.
    """
    assert mod._branch_pattern_to_regex("rel[0-9]") is None
    assert mod._branch_pattern_to_regex("dev+") is None
    assert mod._branch_filter_admits(["dev+"], "develop", exclude=False) is None
    assert mod._branch_filter_admits(["dev+"], "develop", exclude=True) is None


@pytest.mark.unit
def test_job_level_if_condition_is_advisory(tmp_path: Path) -> None:
    """A job behind an `if:` does not run on every PR, so it must not be required.

    The failure mode is quieter than a pending check and no less serious: GitHub
    reports a conditionally skipped job as *successful*, so a required context on
    a draft-excluded job passes on every draft PR without the gate having run.
    """
    _write_workflow(
        tmp_path,
        "w.yml",
        """
        name: W
        on:
          pull_request:
            branches: ["**"]
        jobs:
          developer_tests:
            name: Static Checks (lint, types, scans)
            if: github.event.pull_request.draft == false
            runs-on: ubuntu-latest
            steps: [{run: "make lint-cicd"}]
        """,
    )
    contexts = mod.discover_check_contexts(tmp_path, "develop")
    assert mod.expected_contexts(contexts) == [], (
        "a job behind an `if:` must not be required-eligible: it keeps its name "
        "and its gate command, so a name-and-gate assertion cannot catch this"
    )
    assert "`if:`" in contexts[0].reason


@pytest.mark.unit
def test_no_workflow_in_this_repo_has_a_conditional_shape_we_would_miss() -> None:
    """The live tree must stay inside the shapes the derivation reasons about.

    Recorded so that adding one of these to a real workflow is a deliberate act
    with a test to update, rather than a silent change in what gets required.

    "Deliberate" is spelled as an entry in :data:`MUST_STAY_ADVISORY`: a workflow
    every one of whose contexts is pinned there has already had the decision made
    and written down, so the shapes below cannot change what gets required — the
    answer is "nothing" either way. ai-pr-review.yml is such a workflow, and it
    carries all three shapes at once (narrowed `types:`, narrowed `branches:`, a
    job-level `if:` on a named job). Anything NOT pinned there is still asserted,
    which is what keeps this from becoming a blanket.
    """
    for path in sorted(mod.WORKFLOWS_DIR.glob("*.y*ml")):
        data = mod.yaml.safe_load(path.read_text(encoding="utf-8"))
        # Narrowed to the ONE workflow the decision was made for. Keying the skip
        # on "every context is in MUST_STAY_ADVISORY" also exempted build-docs.yml
        # and generate-dep-manifest.yml, which this test used to assert on -- so a
        # change adding `types:` to either would have stopped being reported, and
        # the broadening would have been invisible because the test still passed.
        if path.name == SHAPE_DECIDED_WORKFLOW:
            continue

        triggers = mod._normalize_triggers(data.get(True, data.get("on")))
        pr = triggers.get("pull_request")
        if isinstance(pr, dict):
            assert "types" not in pr, (
                f"{path.name} narrows `types:`, which this tool does not evaluate; "
                f"decide explicitly whether its context may still be required"
            )
        for job_id, job in (data.get("jobs") or {}).items():
            if isinstance(job, dict) and job.get("if") is not None:
                assert not job.get("name"), (
                    f"{path.name}::{job_id} gained a job-level `if:` — it is now "
                    f"advisory, which is correct, but confirm nothing expects it "
                    f"in the required list"
                )


@pytest.mark.unit
def test_gate_attribution_ignores_prose_that_looks_like_a_target(
    tmp_path: Path,
) -> None:
    """`apt-get install make curl` must not be reported as a gate `make curl`."""
    _write_workflow(
        tmp_path,
        "w.yml",
        """
        name: W
        on:
          pull_request:
            branches: ["**"]
        jobs:
          j:
            name: J
            runs-on: ubuntu-latest
            steps:
              - run: apt-get install make curl -y
              - run: make lint-cicd
        """,
    )
    gates = mod.discover_check_contexts(tmp_path)[0].gates
    assert "make lint-cicd" in gates, "a real Makefile target must be attributed"
    assert "make curl" not in gates


@pytest.mark.unit
def test_unconditional_action_check_name_is_required_eligible(tmp_path: Path) -> None:
    """An action-created check that always reports can safely be required."""
    _write_workflow(
        tmp_path,
        "w.yml",
        """
        name: W
        on:
          pull_request:
            branches: ["**"]
        jobs:
          j:
            name: J
            runs-on: ubuntu-latest
            steps:
              - uses: some/action@v1
                with:
                  check_name: Always Reports
        """,
    )
    contexts = mod.discover_check_contexts(tmp_path)
    assert mod.expected_contexts(contexts) == ["Always Reports", "J"]
    action = next(c for c in contexts if c.context == "Always Reports")
    assert action.created_by_action and action.required_eligible


@pytest.mark.unit
def test_conditional_action_check_name_is_advisory(tmp_path: Path) -> None:
    """A check run behind an `if:` is not created on every PR, so it can't be required."""
    _write_workflow(
        tmp_path,
        "w.yml",
        """
        name: W
        on:
          pull_request:
            branches: ["**"]
        jobs:
          j:
            name: J
            runs-on: ubuntu-latest
            steps:
              - uses: some/action@v1
                if: always() && hashFiles('r.xml') != ''
                with:
                  check_name: Sometimes Reports
        """,
    )
    contexts = mod.discover_check_contexts(tmp_path)
    assert mod.expected_contexts(contexts) == ["J"]
    action = next(c for c in contexts if c.context == "Sometimes Reports")
    assert action.created_by_action and not action.required_eligible
    assert "conditional" in action.reason


@pytest.mark.unit
def test_invalid_yaml_raises_rather_than_silently_reporting_no_jobs(
    tmp_path: Path,
) -> None:
    _write_workflow(tmp_path, "bad.yml", "name: W\n  bad: [indent\n")
    with pytest.raises(ValueError, match="invalid YAML"):
        mod.discover_check_contexts(tmp_path)


@pytest.mark.unit
def test_missing_workflows_directory_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        mod.discover_check_contexts(tmp_path / "nope")


# --------------------------------------------------------------------------- #
# The real workflows in this repo (offline: reads files, no network)
# --------------------------------------------------------------------------- #


@pytest.mark.unit
def test_this_repos_workflows_yield_a_non_empty_expected_list() -> None:
    """Guards the vacuous-pass failure mode against the real workflow files."""
    contexts = mod.discover_check_contexts(mod.WORKFLOWS_DIR)
    expected = mod.expected_contexts(contexts)
    assert expected, (
        "no required-eligible check context derived from .github/workflows/ — "
        "the script would then have nothing to assert and would report a pass"
    )
    # The gates job must be in the list: it carries lint, typecheck and the unit
    # suites. Asserted via its gate commands, not its display name, so renaming
    # the job does not silently empty this test.
    lint_jobs = [c for c in contexts if "make lint-cicd" in c.gates]
    assert lint_jobs, "no workflow job runs `make lint-cicd`"
    assert all(c.required_eligible for c in lint_jobs), (
        "the job running `make lint-cicd` is not required-eligible; if its "
        "pull_request trigger gained a paths: filter, that gate now silently "
        "skips on PRs that touch no matching path"
    )


@pytest.mark.unit
def test_every_context_that_must_be_required_is_in_the_derived_required_set() -> None:
    """All three, not just the lint one — see MUST_BE_REQUIRED for why.

    This is the assertion that fails when a `paths:` filter is added to
    `security-checks.yml`, which is what previously slipped through green.
    """
    expected = set(
        mod.expected_contexts(mod.discover_check_contexts(mod.WORKFLOWS_DIR))
    )
    missing = sorted(set(MUST_BE_REQUIRED) - expected)
    assert not missing, (
        f"these contexts dropped out of the derived required set: {missing}. "
        f"Derived: {sorted(expected)}. A context that is not required-eligible is "
        f"one the tool will not ask to be required — and if it is already "
        f"required, the tool will report it as unknown and advise removing it."
    )


@pytest.mark.unit
@pytest.mark.parametrize(("context", "gate"), sorted(MUST_BE_REQUIRED.items()))
def test_context_that_must_be_required_is_eligible_and_runs_its_gate(
    context: str, gate: str
) -> None:
    """Each required context exists, is eligible, and still runs its gate.

    Two assertions rather than one: the name is what branch protection matches on,
    and the gate command is what makes requiring it worth anything. Renaming the
    job fails the first; keeping the name while removing the work fails the second.
    """
    matches = [
        c
        for c in mod.discover_check_contexts(mod.WORKFLOWS_DIR)
        if c.context == context
    ]
    assert matches, f"no workflow job produces the context {context!r}"
    for match in matches:
        assert match.required_eligible, (
            f"{context!r} is not required-eligible ({match.reason!r}). If its "
            f"pull_request trigger gained a paths: filter, this gate now skips "
            f"silently on PRs touching no matching path and the tool would advise "
            f"un-requiring it."
        )
        assert any(gate in attributed for attributed in match.gates), (
            f"{context!r} no longer runs {gate!r}; it is still required-eligible "
            f"but no longer gates what it is required for. Attributed: "
            f"{match.gates}"
        )


@pytest.mark.unit
def test_path_filtered_repo_workflows_are_reported_as_advisory_only() -> None:
    """build-docs, generate-dep-manifest and dep-audit are path-filtered on purpose."""
    contexts = mod.discover_check_contexts(mod.WORKFLOWS_DIR)
    advisory = {c.workflow for c in contexts if not c.required_eligible}
    assert {"build-docs.yml", "generate-dep-manifest.yml", "dep-audit.yml"} <= advisory


@pytest.mark.unit
@pytest.mark.parametrize(("context", "why"), sorted(MUST_STAY_ADVISORY.items()))
def test_context_that_must_stay_advisory_is_not_required_eligible(
    context: str, why: str
) -> None:
    """A required check that does not always report blocks every merge forever."""
    matches = [
        c
        for c in mod.discover_check_contexts(mod.WORKFLOWS_DIR)
        if c.context == context
    ]
    assert matches, f"the context {context!r} is no longer derived at all"
    for match in matches:
        assert not match.required_eligible, (
            f"{context!r} became required-eligible, but {why} — requiring it would "
            f"leave a check pending forever on every PR that does not trigger it"
        )


@pytest.mark.unit
def test_action_created_check_run_is_derived_from_check_name() -> None:
    """`Test Results` is a check run an action creates, not a job.

    No job-level parsing can find it, so `check_name:` is read off the step. It
    matters that it is derived at all: if it were not, and somebody required it,
    the tool would report it as a name nothing produces and advise removing it.
    """
    contexts = mod.discover_check_contexts(mod.WORKFLOWS_DIR)
    results = [c for c in contexts if c.context == "Test Results"]
    assert len(results) == 1, "expected exactly one `Test Results` context"
    assert results[0].created_by_action
    assert results[0].workflow == "developer-tests.yml"
    assert "conditional" in results[0].reason


# --------------------------------------------------------------------------- #
# Asserting against recorded API payloads
# --------------------------------------------------------------------------- #


@pytest.mark.unit
def test_unprotected_branch_is_a_finding_that_names_the_issue() -> None:
    """The 404 case: what this repo looks like today.

    The remedy has to cite the decision record (#933, closed as not-planned) and
    name **both** routes to protection. "Needs repository admin" alone is
    incomplete: an organization or enterprise branch ruleset reaches the same
    outcome at a different permission, and this repository demonstrably inherits
    enterprise rulesets already, so a reader told only about admin would conclude
    the situation is more closed than it is.
    """
    findings = mod.evaluate(None, EXPECTED, "develop", status=404)
    assert [f.key for f in findings] == ["not_protected"]
    remedy = findings[0].remedy
    assert "#933" in remedy
    assert "ADMIN" in remedy or "admin" in remedy
    assert "ruleset" in remedy, (
        "the remedy must name the ruleset route as well as repository admin; they "
        "are different permissions and only one of them is out of reach for an "
        "organization owner"
    )
    for name in EXPECTED:
        assert name in findings[0].message, (
            "the finding must name the checks that should be required, so the "
            "reader can act on it without re-deriving the list"
        )


# --------------------------------------------------------------------------- #
# "cannot see" vs "not protected", and rulesets as the second mechanism
# --------------------------------------------------------------------------- #

# Recorded verbatim from GET /repos/{slug}/rules/branches/develop on
# 2026-09-18 with a token whose permissions are
# {"admin": false, "maintain": true, "pull": true, "push": true, "triage": true}.
# Every rule is inherited from the `amazon` enterprise and every one is
# REPOSITORY-scoped, so none of them protects the branch — the repository's five
# active rulesets are four target=repository and one target=tag. This payload is
# why a non-empty response must not be read as "protected".
REAL_BRANCH_RULES_RESPONSE = [
    {
        "type": "repository_visibility",
        "parameters": {"public": True, "internal": False, "private": True},
        "ruleset_source_type": "Enterprise",
        "ruleset_source": "amazon",
        "ruleset_id": 5369255,
    },
    {
        "type": "repository_visibility",
        "parameters": {"public": True, "internal": True, "private": False},
        "ruleset_source_type": "Enterprise",
        "ruleset_source": "amazon",
        "ruleset_id": 5369259,
    },
    {
        "type": "repository_delete",
        "ruleset_source_type": "Enterprise",
        "ruleset_source": "amazon",
        "ruleset_id": 14294791,
    },
    {
        "type": "repository_transfer",
        "ruleset_source_type": "Enterprise",
        "ruleset_source": "amazon",
        "ruleset_id": 14294817,
    },
]


@pytest.mark.unit
def test_repository_scoped_ruleset_rules_do_not_protect_a_branch() -> None:
    """The live response is non-empty yet protects no branch — see the payload note."""
    assert mod.branch_scoped_rules(REAL_BRANCH_RULES_RESPONSE) == []
    assert mod.ruleset_required_check_names(REAL_BRANCH_RULES_RESPONSE) == []


@pytest.mark.unit
def test_branch_scoped_rule_types_are_kept_including_unknown_ones() -> None:
    """Filtering is by the `repository_` prefix, so a new branch rule type counts."""
    rules = REAL_BRANCH_RULES_RESPONSE + [
        {"type": "pull_request"},
        {"type": "some_future_branch_rule"},
    ]
    assert [r["type"] for r in mod.branch_scoped_rules(rules)] == [
        "pull_request",
        "some_future_branch_rule",
    ]


@pytest.mark.unit
def test_verified_absent_is_distinguished_from_unverifiable() -> None:
    """A 404 without admin means "cannot see", not "not protected".

    Reporting the ambiguous case as absent would be a false all-clear in exactly
    the situation that matters most: right after somebody enables protection.
    """
    verified = mod.ProtectionState(
        state=mod.PROTECTION_VERIFIED_ABSENT,
        classic_status=404,
        admin_permission=False,
        protected_flag=False,
    )
    findings = mod.evaluate(None, EXPECTED, "develop", 404, state=verified)
    assert [f.key for f in findings] == ["not_protected"]
    assert "verified" in findings[0].message
    assert verified.protected is False

    unverifiable = mod.ProtectionState(
        state=mod.PROTECTION_UNVERIFIABLE,
        classic_status=404,
        admin_permission=False,
        protected_flag=None,
    )
    findings = mod.evaluate(None, EXPECTED, "develop", 404, state=unverifiable)
    assert [f.key for f in findings] == ["protection_unverifiable"]
    assert "NOT a clean bill of health" in findings[0].message
    assert unverifiable.protected is None, (
        "the tri-state must stay tri-state: collapsing unknown to False is the "
        "false all-clear this state exists to prevent"
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("classic_status", "protected_flag", "summary", "rules", "expected_state"),
    [
        (404, False, None, [], "verified_absent"),
        (404, None, None, [], "unverifiable"),
        # Protected but with nothing readable to compare against: still ambiguous.
        (404, True, None, [], "unverifiable"),
        # `protected: true` with an `enabled: false` protection block is the
        # ruleset-only shape, which must not be read as classic protection.
        (404, True, {"enabled": False}, [], "unverifiable"),
        # The non-admin path on a branch that IS protected: the nested
        # `protection` object carries the required-check list, so the state is
        # protected-and-partly-checkable.
        (
            404,
            True,
            {"enabled": True, "required_status_checks": {"contexts": ["x"]}},
            [],
            "protected_branch_summary",
        ),
        (404, True, None, [{"type": "pull_request"}], "protected_by_ruleset"),
        # A ruleset governs the branch, so that classification wins even when the
        # summary would also have been usable.
        (
            404,
            True,
            {"enabled": True, "required_status_checks": {"contexts": ["x"]}},
            [{"type": "pull_request"}],
            "protected_by_ruleset",
        ),
        (200, True, None, [], "protected_classic"),
    ],
)
def test_protection_state_classification(
    monkeypatch: pytest.MonkeyPatch,
    classic_status: int,
    protected_flag: bool | None,
    summary: object,
    rules: list[dict],
    expected_state: str,
) -> None:
    """Every state, from the three reads that produce them."""
    classic = _fully_protected() if classic_status == 200 else None
    monkeypatch.setattr(
        mod, "fetch_protection", lambda *_a, **_k: (classic, classic_status)
    )
    monkeypatch.setattr(mod, "fetch_admin_permission", lambda *_a, **_k: False)
    monkeypatch.setattr(
        mod, "fetch_branch_summary", lambda *_a, **_k: (protected_flag, summary)
    )
    monkeypatch.setattr(
        mod,
        "fetch_branch_rules",
        lambda *_a, **_k: (REAL_BRANCH_RULES_RESPONSE + rules, 200),
    )
    state = mod.resolve_protection_state(mod.DEFAULT_REPO, "develop", "t")  # noqa: S106
    assert state.state == expected_state


def _good_ruleset() -> list[dict]:
    """A ruleset that genuinely answers all six questions.

    Parameter shape recorded from the live
    ``GET /repos/home-assistant/core/rules/branches/dev`` response: the review
    settings sit in the ``pull_request`` rule's ``parameters``, and
    ``strict_required_status_checks_policy`` sits in the ``required_status_checks``
    rule's ``parameters`` alongside the context list.
    """
    return [
        {
            "type": "pull_request",
            "parameters": {
                "required_approving_review_count": 1,
                "dismiss_stale_reviews_on_push": True,
            },
        },
        {"type": "non_fast_forward"},
        {"type": "deletion"},
        {
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": True,
                "required_status_checks": [
                    {"context": name, "integration_id": 15368} for name in EXPECTED
                ],
            },
        },
    ]


@pytest.mark.unit
def test_ruleset_protection_is_evaluated_not_just_reported() -> None:
    """A branch governed only by a ruleset must still be checked, not assumed fine."""
    bare = mod.ProtectionState(
        state=mod.PROTECTION_RULESET,
        classic_status=404,
        branch_rules=[{"type": "creation"}],
    )
    keys = {f.key for f in mod.evaluate(None, EXPECTED, "develop", 404, state=bare)}
    assert keys == {
        "ruleset_no_required_status_checks",
        "ruleset_no_pull_request_review",
        "ruleset_force_pushes_allowed",
        "ruleset_deletions_allowed",
    }


@pytest.mark.unit
def test_fully_configured_ruleset_has_no_findings() -> None:
    """The clean case must be clean only when the rule *parameters* are also good.

    This fixture previously carried a bare ``{"type": "pull_request"}``, which is a
    rule that requires no approval and keeps stale approvals — so the test was
    asserting that a toothless ruleset is fine. The parameters below are the live
    shape of a correctly configured ruleset.
    """
    rules = _good_ruleset()
    state = mod.ProtectionState(
        state=mod.PROTECTION_RULESET,
        classic_status=404,
        branch_rules=rules,
        ruleset_required_checks=mod.ruleset_required_check_names(rules),
    )
    assert mod.evaluate(None, EXPECTED, "develop", 404, state=state) == []
    assert state.protected is True


# --------------------------------------------------------------------------- #
# A ruleset rule can be present and toothless
#
# These three assert in the *opposite* direction from the test above: the rule
# type is present, so the "does the rule exist" question passes, and the finding
# has to come from reading the rule's parameters. Before this round the tool
# looked only at rule types, so every one of these configurations — no approval
# required, stale approvals carried forward, no strict policy — was reported as
# fully protected.
# --------------------------------------------------------------------------- #


@pytest.mark.unit
@pytest.mark.parametrize(
    ("mutate", "expected_key"),
    [
        pytest.param(
            lambda rules: rules[0]["parameters"].update(
                {"required_approving_review_count": 0}
            ),
            "ruleset_no_approving_review",
            id="zero-approvals",
        ),
        pytest.param(
            lambda rules: rules[0].pop("parameters"),
            "ruleset_no_approving_review",
            id="no-parameters-object-at-all",
        ),
        pytest.param(
            lambda rules: rules[0]["parameters"].update(
                {"dismiss_stale_reviews_on_push": False}
            ),
            "ruleset_stale_reviews_kept",
            id="stale-approvals-kept",
        ),
        pytest.param(
            lambda rules: rules[3]["parameters"].pop(
                "strict_required_status_checks_policy"
            ),
            "ruleset_not_strict",
            id="not-strict",
        ),
    ],
)
def test_present_but_toothless_ruleset_rule_is_a_finding(
    mutate: Any, expected_key: str
) -> None:
    rules = _good_ruleset()
    mutate(rules)
    state = mod.ProtectionState(
        state=mod.PROTECTION_RULESET,
        classic_status=404,
        branch_rules=rules,
        ruleset_required_checks=mod.ruleset_required_check_names(rules),
    )
    findings = mod.evaluate(None, EXPECTED, "develop", 404, state=state)
    keys = [f.key for f in findings]
    assert expected_key in keys, (
        f"a ruleset whose rule is present but toothless produced {keys or 'no'} "
        f"findings; the type check passes and only the parameters reveal it"
    )
    assert all(f.remedy for f in findings), "every finding must say how to fix it"


@pytest.mark.unit
def test_ruleset_bypass_actors_are_not_asserted_vacuously() -> None:
    """The rules endpoint cannot see bypass actors, so nothing claims to check them.

    A finding keyed on bypass actors would have to be derived from data this read
    does not return. This pins the deliberate omission so that a later reader does
    not "fix" it by inventing one.
    """
    rules = _good_ruleset()
    state = mod.ProtectionState(
        state=mod.PROTECTION_RULESET,
        classic_status=404,
        branch_rules=rules,
        ruleset_required_checks=mod.ruleset_required_check_names(rules),
    )
    keys = {f.key for f in mod.evaluate(None, EXPECTED, "develop", 404, state=state)}
    assert not {k for k in keys if "bypass" in k}


# --------------------------------------------------------------------------- #
# The branch-summary path: protected, non-admin, and still checkable
# --------------------------------------------------------------------------- #


def _summary_state(contexts: list[str]) -> Any:
    return mod.ProtectionState(
        state=mod.PROTECTION_SUMMARY,
        classic_status=404,
        admin_permission=False,
        protected_flag=True,
        summary_protection={
            "enabled": True,
            "required_status_checks": {"contexts": list(contexts)},
        },
    )


@pytest.mark.unit
def test_branch_summary_required_checks_are_compared_not_reported_unverifiable() -> (
    None
):
    """The whole point of finding 2: do not discard data already fetched.

    ``GET .../branches/{branch}`` is readable with plain ``pull`` access and its
    nested ``protection`` object carries the required-check list. Before this
    round only the ``protected`` boolean was kept, so a non-admin run against a
    protected branch classified ``unverifiable`` and exited 1 while holding the
    exact list it needed to compare.
    """
    state = _summary_state(EXPECTED)
    assert state.protected is True
    assert state.summary_required_checks == sorted(EXPECTED)
    assert state.live_required_checks() == sorted(EXPECTED)

    keys = [f.key for f in mod.evaluate(None, EXPECTED, "develop", 404, state=state)]
    assert "protection_unverifiable" not in keys
    assert "missing_required_checks" not in keys
    assert keys == ["protection_detail_unreadable"]


@pytest.mark.unit
def test_branch_summary_path_reports_a_missing_required_check() -> None:
    """The comparison must be real: drop one context and the finding appears."""
    state = _summary_state(EXPECTED[1:])
    findings = mod.evaluate(None, EXPECTED, "develop", 404, state=state)
    keys = [f.key for f in findings]
    assert "missing_required_checks" in keys
    missing = next(f for f in findings if f.key == "missing_required_checks")
    assert EXPECTED[0] in missing.message


@pytest.mark.unit
def test_branch_summary_path_never_prints_a_clean_bill_of_health() -> None:
    """Five of the six questions are unreadable here and must be reported as such.

    The failure mode this guards is the opposite of a false alarm: a run that
    cannot read ``enforce_admins`` must not exit 0, because ``enforce_admins:
    false`` exempts exactly the people doing the merging. So the summary path
    always carries ``protection_detail_unreadable`` and the gate always fails
    until an admin-scoped token confirms the rest.
    """
    state = _summary_state(EXPECTED)
    findings = mod.evaluate(None, EXPECTED, "develop", 404, state=state)
    assert findings, "an unread setting is not a verified-good setting"
    detail = next(f for f in findings if f.key == "protection_detail_unreadable")
    assert "unverified, not verified-good" in detail.message
    assert "administration:read" in detail.remedy


@pytest.mark.unit
def test_branch_summary_state_is_labelled_in_the_report(
    capsys: pytest.CaptureFixture[str],
) -> None:
    state = _summary_state(EXPECTED)
    mod.print_report(
        mod.DEFAULT_REPO,
        "develop",
        [],
        mod.evaluate(None, EXPECTED, "develop", 404, state=state),
        state,
    )
    out = capsys.readouterr().out
    assert "branch summary" in out.lower(), (
        "the state label must name the mechanism the conclusion came from"
    )
    assert "nested protection.required_status_checks" in out, (
        "the list that was actually compared must be visible in the report, not "
        "only in --json"
    )


@pytest.mark.unit
def test_ruleset_required_checks_count_towards_classic_protection() -> None:
    """Both mechanisms gate at once, so the union is what actually blocks a merge."""
    payload = _fully_protected(contexts=["Static Checks (lint, types, scans)"])
    state = mod.ProtectionState(
        state=mod.PROTECTION_CLASSIC,
        classic=payload,
        classic_status=200,
        ruleset_required_checks=["Dependency Audit (SCA)"],
    )
    assert mod.evaluate(payload, EXPECTED, "develop", 200, state=state) == []


@pytest.mark.unit
def test_required_but_conditional_check_is_not_reported_as_unknown() -> None:
    """`Test Results` is produced, just not always — do not advise removing it."""
    payload = _fully_protected(contexts=EXPECTED + ["Test Results"])
    findings = mod.evaluate(
        payload, EXPECTED, "develop", derived=EXPECTED + ["Test Results"]
    )
    assert [f.key for f in findings] == ["required_but_not_always_reported"]
    assert "do NOT" in findings[0].remedy


@pytest.mark.unit
def test_fully_configured_protection_has_no_findings() -> None:
    assert mod.evaluate(_fully_protected(), EXPECTED, "develop") == []


@pytest.mark.unit
def test_missing_required_check_is_reported_by_name() -> None:
    """The drift case: a job renamed, or a new gate never added to protection."""
    payload = _fully_protected(contexts=["Static Checks (lint, types, scans)"])
    findings = mod.evaluate(payload, EXPECTED, "develop")
    keys = [f.key for f in findings]
    assert keys == ["missing_required_checks"]
    assert "Dependency Audit (SCA)" in findings[0].message


@pytest.mark.unit
def test_required_check_no_workflow_produces_is_reported() -> None:
    """A stale required name never reports, so it blocks merges indefinitely."""
    payload = _fully_protected(contexts=EXPECTED + ["Renamed Away"])
    findings = mod.evaluate(payload, EXPECTED, "develop")
    assert [f.key for f in findings] == ["unknown_required_checks"]
    assert "Renamed Away" in findings[0].message


@pytest.mark.unit
def test_checks_read_from_either_response_shape() -> None:
    """The API returns both `checks:` and the deprecated flat `contexts:`."""
    checks_only = _fully_protected()
    checks_only["required_status_checks"]["contexts"] = []
    assert mod.evaluate(checks_only, EXPECTED, "develop") == []

    contexts_only = _fully_protected()
    contexts_only["required_status_checks"]["checks"] = []
    assert mod.evaluate(contexts_only, EXPECTED, "develop") == []


@pytest.mark.unit
def test_protection_with_no_required_checks_is_a_finding() -> None:
    """ "Protected" without required checks still does not gate a merge."""
    payload = _fully_protected()
    del payload["required_status_checks"]
    findings = mod.evaluate(payload, EXPECTED, "develop")
    assert "no_required_status_checks" in [f.key for f in findings]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("mutate", "expected_key"),
    [
        (
            lambda p: p["required_status_checks"].__setitem__("strict", False),
            "not_strict",
        ),
        (
            lambda p: p["required_pull_request_reviews"].__setitem__(
                "dismiss_stale_reviews", False
            ),
            "stale_reviews_kept",
        ),
        (
            lambda p: p["required_pull_request_reviews"].__setitem__(
                "required_approving_review_count", 0
            ),
            "no_approving_review",
        ),
        (
            lambda p: p.__setitem__("required_pull_request_reviews", None),
            "no_pull_request_reviews",
        ),
        (
            lambda p: p["allow_force_pushes"].__setitem__("enabled", True),
            "force_pushes_allowed",
        ),
        (
            lambda p: p["allow_deletions"].__setitem__("enabled", True),
            "deletions_allowed",
        ),
        # enforce_admins was fetched and never examined. With it off, an admin can
        # push straight past every setting above, so protection can read as
        # complete while remaining bypassable by whoever is most likely merging.
        (
            lambda p: p["enforce_admins"].__setitem__("enabled", False),
            "admins_not_enforced",
        ),
        (
            lambda p: p.__setitem__("enforce_admins", None),
            "admins_not_enforced",
        ),
        # A bypass list makes "1 approval required" mean nothing for its members.
        (
            lambda p: p["required_pull_request_reviews"][
                "bypass_pull_request_allowances"
            ].__setitem__("apps", [{"slug": "some-app"}]),
            "pull_request_review_bypass_allowed",
        ),
    ],
)
def test_each_weakened_setting_is_reported(mutate, expected_key: str) -> None:
    payload = _fully_protected()
    mutate(payload)
    assert expected_key in [f.key for f in mod.evaluate(payload, EXPECTED, "develop")]


# --------------------------------------------------------------------------- #
# Input validation and the offline/no-token contract
# --------------------------------------------------------------------------- #


@pytest.mark.unit
@pytest.mark.parametrize("repo", ["not-a-slug", "owner/name/extra", "owner/na me"])
def test_invalid_repo_slug_is_rejected_before_any_request(repo: str) -> None:
    """The slug is interpolated into an API URL, so it is validated first."""
    with pytest.raises(ValueError, match="invalid repo slug"):
        mod.fetch_protection(repo, "develop", "unused-token")  # noqa: S106


@pytest.mark.unit
def test_invalid_branch_name_is_rejected_before_any_request() -> None:
    with pytest.raises(ValueError, match="invalid branch name"):
        mod.fetch_protection(mod.DEFAULT_REPO, "bad branch", "unused-token")  # noqa: S106


@pytest.mark.unit
def test_invalid_slug_is_rejected_by_every_endpoint_wrapper() -> None:
    """Validation must not be left behind on the newer reads."""
    with pytest.raises(ValueError, match="invalid repo slug"):
        mod.fetch_branch_summary("not-a-slug", "develop", "t")  # noqa: S106
    with pytest.raises(ValueError, match="invalid repo slug"):
        mod.fetch_branch_rules("not-a-slug", "develop", "t")  # noqa: S106
    with pytest.raises(ValueError, match="invalid repo slug"):
        mod.resolve_protection_state("not-a-slug", "develop", "t")  # noqa: S106


@pytest.mark.unit
def test_every_api_call_is_a_get_with_no_body(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tool must stay read-only now that it reads four endpoints, not one.

    Asserted on the request objects it actually builds rather than by reading the
    source, so adding a write would fail here rather than pass review.
    """
    seen: list[Any] = []

    class _FakeResponse:
        status = 200

        def read(self) -> bytes:
            return b"{}"

        def __enter__(self) -> "_FakeResponse":
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

    # `timeout` defaults to None so that a production call which stopped passing
    # one is recorded as None and caught below, rather than silently satisfying a
    # stub default. A GET with no timeout in a CI gate hangs instead of failing,
    # and a required check that hangs blocks every pull request with no error to
    # read — so the value the production code passes is asserted, not ignored.
    def _urlopen(request: Any, timeout: float | None = None) -> _FakeResponse:
        seen.append((request, timeout))
        return _FakeResponse()

    monkeypatch.setattr(mod.urllib.request, "urlopen", _urlopen)
    mod.resolve_protection_state(mod.DEFAULT_REPO, "develop", "t")  # noqa: S106

    assert len(seen) == 4, "expected the four documented reads"
    for request, timeout in seen:
        assert request.get_method() == "GET"
        assert request.data is None
        assert request.full_url.startswith("https://api.github.com/")
        assert timeout == mod.REQUEST_TIMEOUT, (
            f"every request must carry an explicit timeout; got {timeout!r} for "
            f"{request.full_url}"
        )
        assert isinstance(timeout, (int, float)) and timeout > 0


@pytest.mark.unit
def test_no_token_skips_cleanly_and_fail_on_skip_makes_it_an_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Offline default is exit 0; --fail-on-skip is the future blocking mode."""
    monkeypatch.setattr(mod, "resolve_token", lambda: None)

    assert mod.main([]) == 0
    out = capsys.readouterr().out
    assert "SKIPPED" in out and "no GitHub token" in out

    assert mod.main(["--fail-on-skip"]) == 2


@pytest.mark.unit
def test_unreachable_api_skips_cleanly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No network must not be reported as a protection failure."""
    monkeypatch.setattr(mod, "resolve_token", lambda: "t")  # noqa: S106

    def _boom(*_args: object, **_kwargs: object):
        raise mod.NetworkUnavailable("Name or service not known")

    monkeypatch.setattr(mod, "fetch_protection", _boom)
    assert mod.main([]) == 0
    assert "unreachable" in capsys.readouterr().out
    assert mod.main(["--fail-on-skip"]) == 2


@pytest.mark.unit
def test_main_exit_codes_and_json_report(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """1 on findings, 0 when protection is correct; --json stays machine-readable."""
    monkeypatch.setattr(mod, "resolve_token", lambda: "t")  # noqa: S106
    real_expected = mod.expected_contexts(
        mod.discover_check_contexts(mod.WORKFLOWS_DIR)
    )

    monkeypatch.setattr(
        mod,
        "resolve_protection_state",
        lambda *_a, **_k: mod.ProtectionState(
            state=mod.PROTECTION_VERIFIED_ABSENT,
            classic_status=404,
            admin_permission=False,
            protected_flag=False,
        ),
    )
    assert mod.main(["--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["protected"] is False
    assert report["protection_state"] == "verified_absent"
    assert report["protection_reads"]["branch_protected_flag"] is False
    assert report["expected_required_checks"] == real_expected
    assert "Test Results" in report["action_created_contexts"]

    # The issue is a decision record, and the JSON has to say so rather than
    # emitting a bare number a consumer would read as an open tracking issue.
    # #933 is closed as not-planned, and what would make this check blocking is a
    # repository *setting* changing — so the trigger is stated as its own field.
    record = report["decision_record"]
    assert record["issue"] == 933
    assert record["state"] == "closed"
    assert record["state_reason"] == "not_planned"
    assert "933" in record["url"]
    trigger = record["blocking_gate_trigger"]
    assert "admin" in trigger and "ruleset" in trigger, (
        "the trigger must name both routes to protection, and must not be phrased "
        f"as an issue closing: {trigger!r}"
    )
    assert "issue" not in trigger.lower(), (
        "the trigger for making this blocking is a repository setting changing, "
        "not an issue state; #933 is already closed"
    )
    # A run reads one branch, and the JSON names the ones it did not read. `main`
    # is the branch releases are cut from and is equally unprotected; it went
    # unexamined for months because only `develop` was ever checked.
    assert report["shared_branches"] == ["develop", "main"]
    assert report["branches_not_read_by_this_run"] == ["main"]

    monkeypatch.setattr(
        mod,
        "resolve_protection_state",
        lambda *_a, **_k: mod.ProtectionState(
            state=mod.PROTECTION_CLASSIC,
            classic=_fully_protected(contexts=real_expected),
            classic_status=200,
            admin_permission=True,
            protected_flag=True,
        ),
    )
    assert mod.main([]) == 0
    assert "✅" in capsys.readouterr().out


@pytest.mark.unit
def test_json_reports_null_protected_when_the_state_is_unverifiable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`protected` must be null, not false, when the answer could not be read.

    A periodic run that emitted `false` here would report a clean "still
    unprotected, nothing changed" in the one case where something did change.
    """
    monkeypatch.setattr(mod, "resolve_token", lambda: "t")  # noqa: S106
    monkeypatch.setattr(
        mod,
        "resolve_protection_state",
        lambda *_a, **_k: mod.ProtectionState(
            state=mod.PROTECTION_UNVERIFIABLE,
            classic_status=404,
            admin_permission=False,
            protected_flag=None,
        ),
    )
    assert mod.main(["--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["protected"] is None
    assert report["protection_state"] == "unverifiable"
    assert [f["key"] for f in report["findings"]] == ["protection_unverifiable"]


@pytest.mark.unit
def test_empty_expectation_refuses_to_report_a_pass(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An empty derived list means the parser broke, not that all is well."""
    monkeypatch.setattr(mod, "discover_check_contexts", lambda *_a, **_k: [])
    assert mod.main([]) == 3
    assert "refusing to report a pass" in capsys.readouterr().out


#: Targets that must never reach this check. Everything ``lint-cicd`` runs is
#: reached transitively from it, so naming these three is naming the whole gate set.
_LINT_ENTRY_POINTS = ("lint", "fastlint", "lint-cicd")

_MAKE_TARGET_RE = re.compile(r"^([a-zA-Z0-9_.-]+):", re.MULTILINE)
#: ``make`` / ``$(MAKE)`` in COMMAND position — at the start of a line, or after a
#: shell operator, ``if`` or ``!``. Matching a bare ``make`` anywhere would follow
#: target names out of English prose ("run `make ruff-lint` locally") and out of
#: help strings, which is how a mention would become a false failure.
_SUBMAKE_RE = re.compile(
    r"(?:^|[;&|(]|\bif\s+|!\s+)\s*(?:\$\(MAKE\)|make)((?:\s+[^;&|)]+)?)"
)
_MAKE_WORD_RE = re.compile(r"[a-zA-Z0-9_.-]+")


def _make_dry_run(target: str) -> str:
    """``make -n <target>`` output. Non-zero exit is tolerated, stdout is the datum.

    ``-n`` prints the recipe without running it, and crucially **expands the
    prerequisite closure** — which is the whole reason this replaces a text read of
    the three lint recipes.
    """
    return subprocess.run(  # noqa: S603
        ["make", "-n", target],  # noqa: S607
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    ).stdout


def _targets_reaching_this_check() -> tuple[set[str], list[str]]:
    """Walk out from the lint entry points, returning (visited, offending sites)."""
    declared = set(
        _MAKE_TARGET_RE.findall((REPO_ROOT / "Makefile").read_text(encoding="utf-8"))
    )
    visited: set[str] = set()
    frontier = list(_LINT_ENTRY_POINTS)
    offenders: list[str] = []

    while frontier:
        target = frontier.pop()
        if target in visited:
            continue
        visited.add(target)
        for line in _make_dry_run(target).splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if SCRIPT.name in stripped:
                offenders.append(f"`make {target}` runs the script: {stripped[:100]}")
            # `make -n` does NOT recurse into a sub-make written as a literal
            # `make <target>` inside a recipe, so those are followed by hand.
            for match in _SUBMAKE_RE.finditer(stripped):
                named = [
                    word
                    for word in _MAKE_WORD_RE.findall(match.group(1) or "")
                    if word in declared
                ]
                if "check-branch-protection" in named:
                    offenders.append(
                        f"`make {target}` invokes `make check-branch-protection`: "
                        f"{stripped[:100]}"
                    )
                frontier.extend(word for word in named if word not in visited)

    return visited, offenders


@pytest.mark.unit
def test_the_script_is_wired_into_the_makefile_but_not_into_lint() -> None:
    """It must be runnable, and no lint target may reach it.

    Both halves matter. Without the target nobody can run it; reached from
    ``lint-cicd`` it would fail every branch for a condition no contributor can fix,
    because neither ``develop`` nor ``main`` is protected and enabling protection
    needs a permission nobody working in this tree has.

    The condition for lifting this is a repository **setting** changing — somebody
    with repository admin enabling protection, or an organization or enterprise
    owner publishing a branch ruleset that targets these branches. It is
    deliberately not "an issue closing": issue #933 is already closed, as a record
    of the decision that this is out of the repository's reach, and a gate wired up
    on the strength of that closure would red-line every branch forever.

    **Reachability is computed, not pattern-matched.** Reading the three lint
    recipes' own text is not enough and used to be all this did: adding
    ``check-branch-protection`` as a prerequisite of ``check-arn-partitions`` — one
    word, on a target ``lint``, ``fastlint`` **and** ``lint-cicd`` all run — makes the
    check blocking in all three at once, and a text read of the three recipes cannot
    see it. ``make -n`` computes that closure, so the property is computable and is
    now computed. Verified by mutation: five routes (prerequisite of
    ``check-arn-partitions``, of ``lint-cicd`` itself, of ``check-lint-debt`` two hops
    out, a sub-make inside a recipe, and the script invoked directly) all fail here
    and none of them failed the text read.
    """
    makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    assert "\ncheck-branch-protection:" in makefile
    assert "scripts/sdlc/check_branch_protection.py" in makefile

    visited, offenders = _targets_reaching_this_check()
    # Non-vacuity: the walk has to have actually expanded past its three seeds, or a
    # `make` that printed nothing would pass this silently.
    assert len(visited) > len(_LINT_ENTRY_POINTS) + 5, (
        f"the reachability walk only reached {sorted(visited)} — it is not "
        "expanding, so a pass here proves nothing. Is `make` available?"
    )
    assert "check-arn-partitions" in visited, (
        "check-arn-partitions is run by all three lint targets, so the walk must "
        f"reach it; it reached {sorted(visited)}"
    )
    assert not offenders, (
        "a lint target reaches check-branch-protection. It needs network and a "
        "token and reports 'not protected' on develop and main alike, so in a lint "
        "gate it red-lines every branch. Add it only once protection has actually "
        "been enabled — not because an issue closed:\n  " + "\n  ".join(offenders)
    )


@pytest.mark.unit
def test_neither_ci_configuration_nor_shared_gates_reaches_this_check() -> None:
    """The other two routes to blocking, neither visible from the Makefile.

    Adding it to ``SHARED_GATES`` would require it in *both* CIs; naming it directly
    in a CI configuration bypasses the Makefile walk above entirely.

    ⚠️ **What this does not cover**, so the residual is declared rather than implied.
    Each of these still passes: a wrapper script in ``scripts/`` that both CIs call;
    ``python -m check_branch_protection``; a spelling assembled through a shell or
    YAML variable; a GitHub composite action that runs it; and a GitLab
    ``include: local:`` pulling in a file this test does not read. The two arms below
    are a literal-text read of the CI configurations, not a reachability computation
    like the Makefile one — there is no ``make -n`` equivalent for a CI pipeline.
    """
    # Read the LIST, not the file. The claim is "it is not a gate CI must run",
    # and `check-branch-protection` appearing anywhere in the parity module is a
    # much broader condition than that — the module now registers it by name as
    # deliberately out of CI, with the #933 reason, which is the correct state and
    # the opposite of what this asserts against.
    parity_module = (
        REPO_ROOT / "scripts" / "tests" / "test_ci_gate_parity.py"
    ).read_text(encoding="utf-8")
    shared_gates = re.search(
        r"^SHARED_GATES = \[(.*?)^\]", parity_module, re.MULTILINE | re.DOTALL
    )
    assert shared_gates, "SHARED_GATES is no longer a literal list in the parity module"
    assert "check-branch-protection" not in shared_gates.group(1), (
        "adding this to SHARED_GATES would require it in both CIs, which is "
        "exactly what it must not be"
    )

    gitlab = REPO_ROOT / ".gitlab-ci.yml"
    workflows = sorted(mod.WORKFLOWS_DIR.glob("*.y*ml"))
    # Vacuity is guarded per CI, not over the union: `len(configs) >= 2` was
    # satisfied by the GitHub workflows alone, leaving the GitLab arm unprotected.
    assert gitlab.is_file(), f"{gitlab} is missing — the GitLab arm would be vacuous"
    assert workflows, (
        f"no workflows under {mod.WORKFLOWS_DIR} — the GitHub arm would be vacuous"
    )

    for path in [gitlab, *workflows]:
        text = path.read_text(encoding="utf-8")
        for spelling in ("check-branch-protection", SCRIPT.name):
            assert spelling not in text, (
                f"{path.relative_to(REPO_ROOT)} names {spelling}: this check is "
                "opt-in and must not run in either CI while protection is off, or "
                "every pipeline goes red for a condition nobody here can fix"
            )


# --------------------------------------------------------------------------- #
# The two properties a future edit is most likely to quietly remove
# --------------------------------------------------------------------------- #


@pytest.mark.unit
def test_the_branch_summary_cross_check_read_is_actually_made(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The read that tells "not protected" apart from "cannot see" must happen.

    The classic-protection endpoint needs repository admin and answers **404**, not
    403, when admin is absent — deliberately, so as not to disclose whether
    protection exists. A 404 is therefore equally consistent with "not protected"
    and with "protected, invisible to this token", and a tool that read only that
    endpoint would print a clean "still unprotected, nothing changed" in precisely
    the case where something changed.

    ``resolve_protection_state`` resolves it by also reading
    ``GET .../branches/<branch>``, which carries a ``protected`` boolean at plain
    ``pull`` scope. The state-classification test above pins what the tool *does*
    with that flag; this one pins that the request is issued at all, because
    dropping the call is how the distinction would be lost while every
    classification assertion stayed green.
    """
    requested: list[str] = []

    def _record(path: str, _token: str):
        requested.append(path)
        if path.endswith("/protection"):
            return None, 404
        if "/rules/branches/" in path:
            return [], 200
        if "/branches/" in path:
            return {"protected": False}, 200
        return {"permissions": {"admin": False}}, 200

    monkeypatch.setattr(mod, "_api_get", _record)
    state = mod.resolve_protection_state(mod.DEFAULT_REPO, "develop", "t")  # noqa: S106

    summary_read = f"repos/{mod.DEFAULT_REPO}/branches/develop"
    assert summary_read in requested, (
        "the branch-summary cross-check read was not issued; without it a 404 from "
        f"the classic endpoint cannot be disambiguated. Requested: {requested}"
    )
    assert state.state == mod.PROTECTION_VERIFIED_ABSENT
    assert state.protected_flag is False

    # And the mirror image: with that read unavailable, the answer must degrade to
    # `unverifiable` rather than to `verified_absent`.
    def _no_summary(path: str, _token: str):
        if path.endswith("/protection"):
            return None, 404
        if "/rules/branches/" in path:
            return [], 200
        if "/branches/" in path:
            return None, 404
        return {"permissions": {"admin": False}}, 200

    monkeypatch.setattr(mod, "_api_get", _no_summary)
    blind = mod.resolve_protection_state(mod.DEFAULT_REPO, "develop", "t")  # noqa: S106

    assert blind.state == mod.PROTECTION_UNVERIFIABLE
    assert blind.protected is None, (
        "with the cross-check read unavailable the tri-state must report null, not "
        "false — false would be a false all-clear"
    )


@pytest.mark.unit
def test_the_decision_record_is_never_written_as_pending_work() -> None:
    """#933 may be cited as a decision record, never as an open tracking issue.

    The issue is closed as not-planned: enabling branch protection needs a
    permission nobody working in this tree has. Text of the form "once #933
    closes" or "until #933 is closed" describes a trigger that has **already
    fired**, and firing it means making a gate blocking that reports "not
    protected" forever — red-lining every branch for a condition no contributor
    can fix. That is the opposite of what the wording intended, which is why it is
    asserted against rather than left to review.

    Matched with a regex rather than a fixed phrase list, because a list of exact
    strings is trivially paraphrased around — ``TODO #933:`` without parentheses,
    ``FIXME(#933)``, "pending #933" and "when #933 is resolved" all read as pending
    and none of them contains any of the literal phrasings a phrase list would
    hold. The pattern is a **pending marker** within one clause of the issue
    reference, in either order, which covers those four and ten more without
    enumerating them.

    ⚠️ **What it does not cover**, stated rather than implied. Coverage is by file:
    it reads the four documents that describe this control, so prose elsewhere in
    the repository is outside it. And it keys on a marker word, so a paraphrase
    using none of them — "the check will be enabled in due course, see #933" — still
    passes. It is a ratchet against the constructions that actually occurred here,
    not a proof that the wording is right.
    """
    # Two halves, either order, within a short window: a pending marker, and the
    # issue reference. `[^\n]{0,40}` keeps it to one clause, so "…closed issue #933.
    # Once protection is enabled…" — which is correct text — does not match.
    # `closes` / `is closed` are deliberately NOT in the trailing half: "#933 is
    # closed as not-planned" is the correct statement of fact, while the pending
    # forms of it ("until #933 is closed", "once #933 closes") all carry a leading
    # marker and so are caught by the first alternative anyway.
    pending = re.compile(
        r"(?:"
        r"(?:once|until|when|after|pending|todo|fixme|tbd|blocked\s+on|awaiting|"
        r"tracked\s+(?:by|in)|post)\b[^\n]{0,40}#\s?933"
        r"|#\s?933[^\n]{0,40}\b(?:tracks|is\s+resolved|is\s+fixed|lands|pending)\b"
        r")",
        re.IGNORECASE,
    )
    # Reported as a list of `<file>:<line>` rather than by asserting on the file
    # text, so a failure names the offending line instead of dumping the whole file
    # into pytest's assertion output.
    covered = (
        SCRIPT,
        REPO_ROOT / "Makefile",
        REPO_ROOT / "docs" / "testing.md",
        REPO_ROOT / "scripts" / "sdlc" / "docs" / "CI_TEST_COVERAGE.md",
    )
    offenders: list[str] = []
    saw_a_reference = False
    for path in covered:
        assert path.is_file(), f"{path} is missing — this arm would be vacuous"
        for lineno, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if "933" in line:
                saw_a_reference = True
            match = pending.search(line)
            if match:
                rel = path.relative_to(REPO_ROOT)
                offenders.append(f"{rel}:{lineno}: matched {match.group(0)!r}")

    # Non-vacuity: every one of these files is supposed to cite the issue as a
    # decision record, so a run that saw no reference at all is not measuring.
    assert saw_a_reference, (
        "none of the covered files mentions issue 933 — either the citation was "
        "dropped from all four, or this test is reading the wrong paths"
    )
    assert not offenders, (
        "issue #933 is described as pending at these sites. It is closed as "
        "not-planned; cite it as the decision record and state the real trigger — a "
        "repository setting changing — instead:\n  " + "\n  ".join(offenders)
    )
