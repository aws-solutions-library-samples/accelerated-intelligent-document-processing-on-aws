# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the dependency steward (`scripts/security/dep_steward.py`).

The steward decides which bumps are merged with no person involved, so the
decisions that put a change on that path are the ones pinned here: which
release is chosen, which class an item lands in, what an unmapped advisory's
summary is read as, and what the override does to a package.json. No network
and no clock: the registry and "now" are passed in.
"""

import datetime as dt
import json
import pathlib
import re
import sys

import pytest

SCRIPT_DIR = pathlib.Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import dep_steward  # noqa: E402

NOW = dt.datetime(2026, 12, 4, 12, 0, tzinfo=dt.timezone.utc)


def _meta(**published):
    """Registry metadata: version -> ISO publish date."""
    return {
        "versions": {v: {} for v in published},
        "time": {v: f"{d}T00:00:00.000Z" for v, d in published.items()},
    }


def _tree(tmp_path, name, version, direct=False, npmrc_age=7):
    d = tmp_path / "ui"
    d.mkdir()
    deps = {name: f"^{version}"} if direct else {"parent": "1.0.0"}
    (d / "package.json").write_text(json.dumps({"dependencies": deps}) + "\n")
    lock = {
        "packages": {
            "": {},
            "node_modules/parent": {"version": "1.0.0"},
            f"node_modules/{name}": {"version": version},
        }
    }
    (d / "package-lock.json").write_text(json.dumps(lock))
    (d / ".npmrc").write_text(f"min-release-age={npmrc_age}\n")
    return d / "package-lock.json"


def _finding(name, version, fixed, kind="gating", severity="HIGH"):
    return {
        kind: [
            {
                "id": "GHSA-aaaa",
                "ecosystem": "npm",
                "package": name,
                "version": version,
                "severity": severity,
                "fixed_in": fixed,
            }
        ]
    }


def _plan(tmp_path, report, lock, meta):
    return dep_steward.plan_items(
        report, [lock], fetch=lambda name: meta, now=NOW, root=tmp_path
    )


@pytest.mark.unit
class TestReleaseChoice:
    def test_the_lowest_release_at_or_above_the_fix_that_is_old_enough(self):
        meta = _meta(
            **{
                "7.0.6": "2025-01-01",
                "7.1.0": "2026-11-20",
                "7.1.1": "2026-11-21",
                "7.2.0": "2026-12-03",
            }
        )
        to, wait = dep_steward.choose_release(meta, (7, 0, 6), (7, 1, 0), 7, NOW)
        assert (to, wait) == ("7.1.0", None)

    def test_a_release_inside_the_age_window_is_not_chosen(self):
        meta = _meta(**{"7.1.0": "2026-11-28", "7.1.2": "2026-11-29"})
        to, wait = dep_steward.choose_release(meta, (7, 0, 6), (7, 1, 0), 7, NOW)
        assert to is None
        assert wait == dt.date(2026, 12, 5)

    def test_a_release_on_another_major_is_never_chosen(self):
        meta = _meta(**{"8.0.0": "2025-01-01"})
        assert dep_steward.choose_release(meta, (7, 0, 6), (7, 1, 0), 7, NOW) == (
            None,
            None,
        )

    def test_below_one_the_minor_is_the_line(self):
        meta = _meta(**{"0.20.3": "2025-01-01", "0.21.0": "2025-01-01"})
        to, _ = dep_steward.choose_release(meta, (0, 20, 2), (0, 20, 3), 7, NOW)
        assert to == "0.20.3"

    def test_a_prerelease_is_never_chosen(self):
        meta = _meta(**{"7.1.0-rc.1": "2025-01-01"})
        assert dep_steward.choose_release(meta, (7, 0, 6), (7, 1, 0), 7, NOW)[0] is None


@pytest.mark.unit
class TestFloor:
    def test_the_fix_on_the_current_line_is_used(self):
        floor, later = dep_steward.required_floor(
            (7, 0, 6), [{"floors": ["6.0.7", "7.1.0"]}]
        )
        assert floor == (7, 1, 0) and later is None

    def test_two_advisories_need_the_higher_fix(self):
        floor, _ = dep_steward.required_floor(
            (3, 4, 17), [{"floors": ["3.4.18"]}, {"floors": ["3.5.0"]}]
        )
        assert floor == (3, 5, 0)

    def test_a_fix_only_on_a_later_major_leaves_the_line_unfixable(self):
        floor, later = dep_steward.required_floor((7, 3, 0), [{"floors": ["8.1.1"]}])
        assert floor is None and later == (8, 1, 1)


@pytest.mark.unit
class TestUnmappedSummaries:
    @pytest.mark.parametrize(
        "summary,floor",
        [
            ("Axios 1.7.6 before 1.21.0 contains a prototype pollution", "1.21.0"),
            ("postcss-selector-parser before 6.1.6 and 7.x before 7.1.8", "6.1.6"),
            ("graphql-core 3.2.12 prior to 3.2.14 has a DoS", "3.2.14"),
            ("PyYAML through 6.0.4 contains a denial of service", None),
            ("picomatch up to and including 4.0.7 allows", None),
            ("A flaw in foo before 1.2", None),
        ],
    )
    def test_only_an_exclusive_bound_names_a_fix(self, summary, floor):
        assert dep_steward.unmapped_floor(summary) == floor

    def test_only_high_and_critical_unmapped_advisories_are_acted_on(self):
        report = {
            "unmapped": {
                "findings": [
                    {
                        "id": f"GHSA-{sev}",
                        "ecosystem": "npm",
                        "package": "axios",
                        "version": "1.20.0",
                        "severity": sev,
                        "summary": "Axios 1.7.6 before 1.21.0 contains a hole",
                    }
                    for sev in ("HIGH", "MEDIUM")
                ]
            }
        }
        [c] = dep_steward.candidates(report)
        assert c["ids"] == ["GHSA-HIGH"]
        assert c["advisories"][0]["floors"] == ["1.21.0"]


@pytest.mark.unit
class TestClassification:
    def test_a_transitive_same_major_bump_is_auto(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        meta = _meta(**{"7.1.0": "2026-11-01"})
        [item] = _plan(
            tmp_path, _finding("cross-spawn", "7.0.6", ["7.1.0"]), lock, meta
        )
        assert item["class"] == "auto" and item["to"] == "7.1.0"
        assert item["override_key"] == "cross-spawn@^7.0.0"
        assert item["lockfile"] == "ui/package-lock.json"

    def test_a_direct_dependency_is_left_for_review(self, tmp_path):
        lock = _tree(tmp_path, "axios", "1.20.0", direct=True)
        meta = _meta(**{"1.21.0": "2026-11-01"})
        [item] = _plan(tmp_path, _finding("axios", "1.20.0", ["1.21.0"]), lock, meta)
        assert item["class"] == "review" and item["to"] == "1.21.0"

    def test_a_fix_on_a_new_major_is_human_and_applies_nothing(self, tmp_path):
        lock = _tree(tmp_path, "parse5", "7.3.0")
        meta = _meta(**{"8.1.1": "2026-01-01"})
        [item] = _plan(tmp_path, _finding("parse5", "7.3.0", ["8.1.1"]), lock, meta)
        assert item["class"] == "human" and "new major" in item["reason"]
        assert "override_key" not in item and "allowlist_proposal" not in item

    def test_a_fix_inside_the_age_window_proposes_an_expiring_entry(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6", npmrc_age=7)
        meta = _meta(**{"7.1.0": "2026-11-28"})
        [item] = _plan(
            tmp_path, _finding("cross-spawn", "7.0.6", ["7.1.0"]), lock, meta
        )
        assert item["class"] == "human"
        [entry] = item["allowlist_proposal"]
        assert entry["expires"] == "2026-12-05"
        assert entry["id"] == "GHSA-aaaa" and entry["package"] == "cross-spawn"
        assert entry["reason"].startswith("REVIEW:")

    def test_the_age_comes_from_the_trees_npmrc(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6", npmrc_age=2)
        meta = _meta(**{"7.1.0": "2026-11-28"})
        [item] = _plan(
            tmp_path, _finding("cross-spawn", "7.0.6", ["7.1.0"]), lock, meta
        )
        assert item["class"] == "auto"

    def test_no_fixed_release_proposes_an_entry_to_revisit(self, tmp_path):
        lock = _tree(tmp_path, "xlsx", "0.20.2")
        [item] = _plan(tmp_path, _finding("xlsx", "0.20.2", []), lock, _meta())
        assert item["class"] == "human"
        [entry] = item["allowlist_proposal"]
        assert entry["expires"] == "2027-01-03"

    def test_python_is_always_human(self, tmp_path):
        lock = _tree(tmp_path, "parent", "1.0.0")
        report = _finding("pillow", "12.3.0", ["12.4.0"])
        report["gating"][0]["ecosystem"] = "PyPI"
        [item] = _plan(tmp_path, report, lock, _meta())
        assert item["class"] == "human" and "Python" in item["reason"]

    def test_an_already_triaged_package_is_not_reopened_by_its_alias(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        report = _finding(
            "cross-spawn", "7.0.6", ["7.1.0"], kind="below_threshold", severity="LOW"
        )
        report["allowlisted"] = [{"package": "cross-spawn", "version": "7.0.6"}]
        assert _plan(tmp_path, report, lock, _meta()) == []


@pytest.mark.unit
class TestApplying:
    ITEM = {
        "class": "auto",
        "package": "cross-spawn",
        "from": "7.0.6",
        "to": "7.1.0",
        "override_key": "cross-spawn@^7.0.0",
    }

    def test_a_scoped_override_is_added(self):
        pkg = {"overrides": {"ws": "^8.23.0"}}
        assert dep_steward.apply_override(pkg, dict(self.ITEM))
        assert pkg["overrides"] == {"ws": "^8.23.0", "cross-spawn@^7.0.0": "^7.1.0"}

    def test_an_existing_plain_override_is_raised_not_shadowed(self):
        pkg = {"overrides": {"cross-spawn": ">=7.0.5"}}
        assert dep_steward.apply_override(pkg, dict(self.ITEM))
        assert pkg["overrides"] == {"cross-spawn": "^7.1.0"}

    def test_a_nested_override_is_left_to_a_person(self):
        pkg = {"overrides": {"cross-spawn": {"which": "^2"}}}
        assert not dep_steward.apply_override(pkg, dict(self.ITEM))

    def test_applying_twice_changes_nothing_the_second_time(self):
        pkg = {}
        dep_steward.apply_override(pkg, dict(self.ITEM))
        once = json.dumps(pkg)
        dep_steward.apply_override(pkg, dict(self.ITEM))
        assert json.dumps(pkg) == once

    def _relock(self, version):
        def lock(directory):
            path = directory / "package-lock.json"
            data = json.loads(path.read_text())
            data["packages"]["node_modules/cross-spawn"]["version"] = version
            path.write_text(json.dumps(data))

        return lock

    def test_a_relock_that_takes_keeps_the_change(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        items = [{**self.ITEM, "lockfile": "ui/package-lock.json"}]
        dep_steward.apply_items(
            items, "auto", root=tmp_path, lock=self._relock("7.1.0")
        )
        assert items[0]["class"] == "auto"
        pkg = json.loads((lock.parent / "package.json").read_text())
        assert pkg["overrides"] == {"cross-spawn@^7.0.0": "^7.1.0"}

    def test_a_relock_that_does_not_take_is_reverted_and_demoted(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        before = (lock.parent / "package.json").read_text(), lock.read_text()
        items = [{**self.ITEM, "lockfile": "ui/package-lock.json"}]
        dep_steward.apply_items(
            items, "auto", root=tmp_path, lock=self._relock("7.0.6")
        )
        assert items[0]["class"] == "human"
        assert ((lock.parent / "package.json").read_text(), lock.read_text()) == before

    def test_only_the_requested_class_is_applied(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        before = (lock.parent / "package.json").read_text()
        items = [{**self.ITEM, "class": "review", "lockfile": "ui/package-lock.json"}]
        dep_steward.apply_items(
            items, "auto", root=tmp_path, lock=self._relock("7.1.0")
        )
        assert (lock.parent / "package.json").read_text() == before


@pytest.mark.unit
class TestMergeDecision:
    def _run(self, name, status="COMPLETED", conclusion="SUCCESS"):
        return {
            "__typename": "CheckRun",
            "name": name,
            "status": status,
            "conclusion": conclusion,
        }

    def test_every_required_check_green_passes(self):
        rollup = [self._run("Lint"), self._run("SRT Security Review")]
        assert (
            dep_steward.checks_verdict(rollup, ["Lint", "SRT Security Review"])
            == "pass"
        )

    def test_a_required_check_not_yet_reported_is_pending(self):
        assert (
            dep_steward.checks_verdict([self._run("Lint")], ["Lint", "SRT"])
            == "pending"
        )

    def test_any_failure_fails_even_a_check_nobody_requires(self):
        rollup = [self._run("Lint"), self._run("other", conclusion="FAILURE")]
        assert dep_steward.checks_verdict(rollup, ["Lint"]) == "fail"

    def test_a_rerun_that_passed_does_not_hide_an_earlier_failure(self):
        rollup = [self._run("Lint", conclusion="FAILURE"), self._run("Lint")]
        assert dep_steward.checks_verdict(rollup, ["Lint"]) == "fail"

    def test_the_auto_pull_request_may_only_touch_package_files(self):
        assert dep_steward.AUTO_PATHS.search("src/ui/package-lock.json")
        assert dep_steward.AUTO_PATHS.search("docs-site/package.json")
        assert not dep_steward.AUTO_PATHS.search(".github/workflows/x.yml")
        assert not dep_steward.AUTO_PATHS.search("src/ui/package.json.bak")


@pytest.mark.unit
class TestNotification:
    def test_nothing_needing_a_person_has_no_key(self):
        assert dep_steward.attention_key([{"class": "auto"}]) == ""

    def test_the_key_is_stable_and_changes_with_the_set(self):
        a = {"class": "human", "package": "x", "from": "1.0.0", "lockfile": "l"}
        b = {**a, "package": "y"}
        assert dep_steward.attention_key([a, b]) == dep_steward.attention_key([b, a])
        assert dep_steward.attention_key([a]) != dep_steward.attention_key([a, b])

    def test_verify_names_an_applied_item_the_patched_tree_still_has(self):
        items = [{"class": "auto", "package": "x", "from": "1.0.0"}]
        patched = {"gating": [{"package": "x", "version": "1.0.0"}]}
        assert dep_steward.verify(items, patched, "auto") == ["x@1.0.0"]
        assert dep_steward.verify(items, {}, "auto") == []


class _FakeGh:
    """Records every argv the publisher runs and answers the gh queries."""

    def __init__(self, view=None, existing=()):
        self.calls = []
        self.view = view or {}
        self.existing = list(existing)

    def __call__(self, *argv, cwd=None):
        self.calls.append(argv)
        if argv[:3] == ("gh", "pr", "view"):
            return json.dumps(self.view)
        if argv[:3] == ("gh", "pr", "list"):
            return json.dumps(self.existing)
        if argv[:3] == ("gh", "pr", "create"):
            return "https://github.com/o/r/pull/77\n"
        return ""

    def ran(self, *prefix):
        return [c for c in self.calls if c[: len(prefix)] == prefix]


@pytest.mark.unit
class TestPublishing:
    GREEN = [
        {
            "__typename": "CheckRun",
            "name": "Lint",
            "status": "COMPLETED",
            "conclusion": "SUCCESS",
        }
    ]

    def _view(self, files):
        return {
            "state": "OPEN",
            "headRefOid": "abc",
            "files": [{"path": p} for p in files],
            "statusCheckRollup": self.GREEN,
        }

    def _patch(self, tmp_path, text="diff --git a/x b/x\n"):
        patch = tmp_path / "auto.patch"
        patch.write_text(text)
        return patch

    @pytest.fixture(autouse=True)
    def _required(self, monkeypatch):
        monkeypatch.setattr(dep_steward, "required_contexts", lambda base: ["Lint"])

    def test_green_with_package_files_only_merges_at_the_checked_head(
        self, monkeypatch
    ):
        gh = _FakeGh(self._view(["src/ui/package.json", "src/ui/package-lock.json"]))
        monkeypatch.setattr(dep_steward, "_run", gh)
        assert dep_steward.merge_when_green("5", [], "develop", 0) == 0
        [merge] = gh.ran("gh", "pr", "merge")
        assert merge[-2:] == ("--match-head-commit", "abc")

    def test_a_stray_path_stops_the_merge(self, monkeypatch):
        gh = _FakeGh(self._view(["src/ui/package.json", ".github/workflows/x.yml"]))
        monkeypatch.setattr(dep_steward, "_run", gh)
        assert dep_steward.merge_when_green("5", [], "develop", 0) == 1
        assert not gh.ran("gh", "pr", "merge")

    def test_check_only_never_merges(self, monkeypatch):
        gh = _FakeGh(self._view(["src/ui/package.json"]))
        monkeypatch.setattr(dep_steward, "_run", gh)
        assert dep_steward.merge_when_green("5", [], "develop", 0, True) == 0
        assert not gh.ran("gh", "pr", "merge")

    def test_pending_past_the_deadline_does_not_merge(self, monkeypatch):
        view = self._view(["src/ui/package.json"])
        view["statusCheckRollup"] = [{**self.GREEN[0], "status": "IN_PROGRESS"}]
        gh = _FakeGh(view)
        monkeypatch.setattr(dep_steward, "_run", gh)
        assert dep_steward.merge_when_green("5", [], "develop", 0) == 1
        assert not gh.ran("gh", "pr", "merge")

    def test_a_rerun_updates_the_open_pull_request_instead_of_adding_one(
        self, tmp_path, monkeypatch
    ):
        gh = _FakeGh(existing=[{"number": 12}])
        monkeypatch.setattr(dep_steward, "_run", gh)
        assert dep_steward.open_pr("auto", self._patch(tmp_path), [], "develop") == "12"
        assert gh.ran("gh", "pr", "edit", "12")
        assert not gh.ran("gh", "pr", "create")
        [push] = [c for c in gh.calls if "push" in c]
        assert push[-1] == "HEAD:refs/heads/dep-steward/auto"

    def test_the_first_run_opens_one(self, tmp_path, monkeypatch):
        gh = _FakeGh()
        monkeypatch.setattr(dep_steward, "_run", gh)
        assert dep_steward.open_pr("auto", self._patch(tmp_path), [], "develop") == "77"

    def test_an_empty_patch_opens_nothing(self, tmp_path, monkeypatch):
        gh = _FakeGh()
        monkeypatch.setattr(dep_steward, "_run", gh)
        assert dep_steward.open_pr("auto", self._patch(tmp_path, ""), [], "x") == ""
        assert gh.calls == []

    def test_only_the_superseded_dependabot_pull_request_is_closed(self, monkeypatch):
        gh = _FakeGh(
            existing=[
                {
                    "number": 3,
                    "title": "Bump cross-spawn from 7.0.6 to 7.1.2 in /src/ui",
                },
                {"number": 4, "title": "Bump cross-spawn from 7.0.6 to 7.1.2 in /docs"},
            ]
        )
        monkeypatch.setattr(dep_steward, "_run", gh)
        items = [
            {
                "class": "auto",
                "package": "cross-spawn",
                "lockfile": "src/ui/package-lock.json",
            }
        ]
        dep_steward.close_superseded_dependabot("9", items)
        assert [c[3] for c in gh.ran("gh", "pr", "close")] == ["3"]


@pytest.mark.unit
def test_the_required_checks_are_derived_from_the_workflows():
    required = dep_steward.required_contexts("develop")
    assert "SRT Security Review" in required
    assert not set(required) & {"Plan dependency fixes", "plan", "publish"}


WORKFLOW = SCRIPT_DIR.parents[1] / ".github" / "workflows" / "dep-steward.yml"
TOKEN_ACTION = "actions/create-github-app-token@"
INSTALLS = re.compile(
    r"\b(pip3?|uv pip|npm (?:ci|install|i)\b|npx|apt(?:-get)?|brew|gem|curl|wget)\b"
)


def _token_jobs():
    import yaml

    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    return {
        name: job["steps"]
        for name, job in jobs.items()
        if any(TOKEN_ACTION in (s.get("uses") or "") for s in job["steps"])
    }


@pytest.mark.unit
class TestTheWriteTokenIsNotExposed:
    """The App token is the steward's only write credential. Anything a job
    installs after minting it runs beside it, and a checkout that persists
    credentials writes it to .git/config for every later process to read."""

    def test_the_workflow_has_a_job_that_mints_the_token(self):
        assert _token_jobs(), "the assertions below would hold vacuously"

    def test_nothing_is_installed_after_the_token_is_minted(self):
        for job, steps in _token_jobs().items():
            first = next(
                i for i, s in enumerate(steps) if TOKEN_ACTION in (s.get("uses") or "")
            )
            for step in steps[first:]:
                hit = INSTALLS.search(step.get("run") or "")
                assert not hit, (
                    f"{job}: step {step.get('name')!r} runs {hit.group(0)!r} after the "
                    "App token is minted; install it in a job with no secret instead"
                )

    def test_every_checkout_beside_the_token_stores_no_credential(self):
        for job, steps in _token_jobs().items():
            for step in steps:
                if (step.get("uses") or "").startswith("actions/checkout@"):
                    with_ = step.get("with") or {}
                    assert with_.get("persist-credentials") is False, job
                    assert "token" not in with_, job

    def test_the_token_reaches_only_the_steps_that_use_it_through_env(self):
        for job, steps in _token_jobs().items():
            for step in steps:
                for key, value in (step.get("with") or {}).items():
                    assert "outputs.token" not in str(value), (job, step.get("name"))

    def test_the_push_carries_the_token_per_command(self, monkeypatch):
        monkeypatch.setenv("GH_TOKEN", "ghs_example")
        argv = dep_steward._authed_git()
        assert argv[0] == "git" and argv[1] == "-c"
        assert argv[2].startswith("http.https://github.com/.extraheader=AUTHORIZATION")

    def test_the_helper_dependency_is_pinned_by_hash(self):
        req = SCRIPT_DIR / "requirements-dep-steward.txt"
        text = req.read_text(encoding="utf-8")
        assert "==" in text and "--hash=sha256:" in text
        assert "requirements-dep-steward.txt" in WORKFLOW.read_text(encoding="utf-8")
