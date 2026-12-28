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
        assert item["class"] == "human" and "later release line" in item["reason"]
        assert "override_key" not in item and "allowlist_proposal" not in item

    def test_a_fix_inside_the_age_window_proposes_an_expiring_entry(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6", npmrc_age=7)
        meta = _meta(**{"7.1.0": "2026-11-28"})
        [item] = _plan(
            tmp_path, _finding("cross-spawn", "7.0.6", ["7.1.0"]), lock, meta
        )
        assert item["class"] == "human"
        [proposal] = item["allowlist_proposal"]
        entry = proposal["allowlist"]
        assert entry["expires"] == "2026-12-05"
        assert entry["id"] == "GHSA-aaaa" and entry["package"] == "cross-spawn"
        assert entry["reason"].startswith("REVIEW:")
        assert entry["triagedOn"] == "2026-12-04"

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
        [proposal] = item["allowlist_proposal"]
        assert proposal["allowlist"]["expires"] == "2027-01-03"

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
        assert pkg["overrides"] == {"ws": "^8.23.0", "cross-spawn@^7.0.0": "7.1.0"}

    def test_an_existing_plain_override_is_raised_not_shadowed(self):
        pkg = {"overrides": {"cross-spawn": ">=7.0.5"}}
        assert dep_steward.apply_override(pkg, dict(self.ITEM))
        assert pkg["overrides"] == {"cross-spawn": "7.1.0"}

    def test_a_nested_override_is_left_to_a_person(self):
        pkg = {"overrides": {"cross-spawn": {"which": "^2"}}}
        assert not dep_steward.apply_override(pkg, dict(self.ITEM))

    def test_applying_twice_changes_nothing_the_second_time(self):
        pkg = {}
        dep_steward.apply_override(pkg, dict(self.ITEM))
        once = json.dumps(pkg)
        dep_steward.apply_override(pkg, dict(self.ITEM))
        assert json.dumps(pkg) == once

    def _relock(self, version, extra=None, ages=None):
        def lock(directory, age_days):
            if ages is not None:
                ages.append(age_days)
            path = directory / "package-lock.json"
            data = json.loads(path.read_text())
            data["packages"]["node_modules/cross-spawn"]["version"] = version
            for name, v in (extra or {}).items():
                data["packages"][f"node_modules/{name}"] = {"version": v}
            path.write_text(json.dumps(data))

        return lock

    def test_the_relock_runs_under_the_policy_release_age(self, tmp_path):
        """A tree with no .npmrc of its own still relocks under the repo policy."""
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        (lock.parent / ".npmrc").unlink()
        ages = []
        items = [{**self.ITEM, "lockfile": "ui/package-lock.json"}]
        dep_steward.apply_items(
            items, "auto", root=tmp_path, lock=self._relock("7.1.0", ages=ages)
        )
        assert ages == [dep_steward.release_age_days(dep_steward.POLICY_NPMRC)]
        assert ages[0] > 0

    def test_npm_is_told_the_release_age(self, monkeypatch, tmp_path):
        seen = []
        monkeypatch.setattr(
            dep_steward.subprocess, "run", lambda argv, **kw: seen.append(argv)
        )
        dep_steward.npm_lock(tmp_path, 7)
        assert "--min-release-age=7" in seen[0]
        assert "--ignore-scripts" in seen[0]

    def test_an_unplanned_package_move_sends_the_lockfile_to_review(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        before = (lock.parent / "package.json").read_text(), lock.read_text()
        items = [{**self.ITEM, "floor": "7.1.0", "lockfile": "ui/package-lock.json"}]
        dep_steward.apply_items(
            items,
            "auto",
            root=tmp_path,
            lock=self._relock("7.1.0", extra={"left-pad": "9.9.9"}),
        )
        assert items[0]["class"] == "review"
        assert "left-pad@9.9.9" in items[0]["reason"]
        assert ((lock.parent / "package.json").read_text(), lock.read_text()) == before

    def test_a_planned_package_must_land_exactly_on_its_version(self):
        before = {"packages": {"node_modules/cross-spawn": {"version": "7.0.6"}}}
        after = {"packages": {"node_modules/cross-spawn": {"version": "7.1.0"}}}
        planned = [{**self.ITEM, "floor": "7.1.0"}]
        assert dep_steward.moved_copies(before, after, planned) == []
        after["packages"]["node_modules/cross-spawn"]["version"] = "7.1.3"
        assert dep_steward.moved_copies(before, after, planned) == [
            ("node_modules/cross-spawn", "7.1.3", "7.0.6")
        ]

    def test_a_relock_that_lands_above_the_planned_version_is_not_kept(self, tmp_path):
        """The override is exact, and the lockfile is checked against it, so
        a newer release than the one chosen against the release age never lands."""
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        before = lock.read_text()
        items = [{**self.ITEM, "lockfile": "ui/package-lock.json"}]
        dep_steward.apply_items(
            items, "auto", root=tmp_path, lock=self._relock("7.1.3")
        )
        assert items[0]["class"] == "human"
        assert lock.read_text() == before

    def test_a_dropped_dependency_is_not_unplanned(self):
        before = {
            "packages": {
                "node_modules/cross-spawn": {"version": "7.0.6"},
                "node_modules/cssesc": {"version": "3.0.0"},
            }
        }
        after = {"packages": {"node_modules/cross-spawn": {"version": "7.1.0"}}}
        assert dep_steward.moved_copies(before, after, [dict(self.ITEM)]) == []

    def test_a_demoted_override_is_applied_by_the_review_pass(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        items = [{**self.ITEM, "class": "review", "lockfile": "ui/package-lock.json"}]
        dep_steward.apply_items(
            items, "review", root=tmp_path, lock=self._relock("7.1.0")
        )
        pkg = json.loads((lock.parent / "package.json").read_text())
        assert pkg["overrides"] == {"cross-spawn@^7.0.0": "7.1.0"}

    def test_a_relock_that_takes_keeps_the_change(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        items = [{**self.ITEM, "lockfile": "ui/package-lock.json"}]
        dep_steward.apply_items(
            items, "auto", root=tmp_path, lock=self._relock("7.1.0")
        )
        assert items[0]["class"] == "auto"
        pkg = json.loads((lock.parent / "package.json").read_text())
        assert pkg["overrides"] == {"cross-spawn@^7.0.0": "7.1.0"}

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


# The lockfile entries below are trimmed from a real relock in this repository:
# fast-xml-parser 5.12.0 -> 5.12.1 also moved fast-xml-builder 1.3.1 -> 1.3.2 and
# xml-naming 0.3.0 -> 0.3.1, both of which 5.12.1 declares as dependencies.
def _fxp_before():
    return {
        "lockfileVersion": 3,
        "packages": {
            "": {"dependencies": {"@aws-amplify/storage": "6.15.0"}},
            "node_modules/@aws-amplify/storage": {
                "version": "6.15.0",
                "dependencies": {"fast-xml-parser": "^5.7.2", "tslib": "^2.5.0"},
            },
            "node_modules/fast-xml-parser": {
                "version": "5.12.0",
                "license": "MIT",
                "dependencies": {
                    "fast-xml-builder": "^1.3.1",
                    "path-expression-matcher": "^1.6.2",
                    "strnum": "^2.5.1",
                    "xml-naming": "^0.3.0",
                },
            },
            "node_modules/fast-xml-builder": {
                "version": "1.3.1",
                "license": "MIT",
                "dependencies": {
                    "path-expression-matcher": "^1.6.2",
                    "xml-naming": "^0.3.0",
                },
            },
            "node_modules/xml-naming": {"version": "0.3.0", "license": "MIT"},
            "node_modules/path-expression-matcher": {"version": "1.6.2"},
            "node_modules/strnum": {"version": "2.5.1"},
            "node_modules/tslib": {"version": "2.8.1"},
        },
    }


@pytest.mark.unit
class TestDependencyMoves:
    """D29: a package the bump itself requires may move with it, within its
    line and only to a release older than the release age."""

    ITEM = {
        "class": "auto",
        "ecosystem": "npm",
        "package": "fast-xml-parser",
        "from": "5.12.0",
        "to": "5.12.1",
        "floor": "5.12.1",
        "ids": ["GHSA-aaaa"],
        "severity": "HIGH",
        "sources": ["gating"],
        "override_key": "fast-xml-parser@^5.0.0",
        "lockfile": "ui/package-lock.json",
    }
    OLD = "2026-11-01"

    def _tree(self, tmp_path):
        d = tmp_path / "ui"
        d.mkdir()
        pkg = {"dependencies": {"@aws-amplify/storage": "6.15.0"}}
        (d / "package.json").write_text(json.dumps(pkg) + "\n")
        (d / "package-lock.json").write_text(json.dumps(_fxp_before()))
        (d / ".npmrc").write_text("min-release-age=7\n")
        return d / "package-lock.json"

    def _relock(self, builder="1.3.2", naming="0.3.1", extra=None, requires=None):
        def lock(directory, _age):
            path = directory / "package-lock.json"
            data = json.loads(path.read_text())
            p = data["packages"]
            p["node_modules/fast-xml-parser"]["version"] = "5.12.1"
            p["node_modules/fast-xml-parser"]["dependencies"].update(
                {
                    "fast-xml-builder": f"^{builder}",
                    "xml-naming": f"^{naming}",
                    **(requires or {}),
                }
            )
            p["node_modules/fast-xml-builder"]["version"] = builder
            p["node_modules/xml-naming"]["version"] = naming
            for key, entry in (extra or {}).items():
                p[key] = entry
            path.write_text(json.dumps(data))

        return lock

    def _fetch(self, **published):
        """Registry metadata where every release is old unless named."""

        def fetch(name):
            when = published.get(name, self.OLD)
            # Every version any case moves to, so only the rule under test decides.
            versions = [
                "1.3.2",
                "2.0.0",
                "0.3.1",
                "0.4.0",
                "2.8.2",
                "2.0.3",
                "1.3.0",
                "5.12.1",
                "2.5.1",
            ]
            return _meta(**{v: when for v in versions})

        return fetch

    def _apply(self, tmp_path, **kw):
        fetch = kw.pop("fetch", self._fetch())
        lock = self._tree(tmp_path)
        before = lock.read_text()
        items = [dict(self.ITEM)]
        dep_steward.apply_items(
            items, "auto", root=tmp_path, lock=self._relock(**kw), fetch=fetch, now=NOW
        )
        return items[0], lock, before

    def test_the_bumps_own_dependencies_moving_within_their_line_stay_auto(
        self, tmp_path
    ):
        item, lock, before = self._apply(tmp_path)
        assert item["class"] == "auto", item.get("reason")
        assert item["accepted_moves"] == [
            "fast-xml-builder@1.3.2 (from 1.3.1)",
            "xml-naming@0.3.1 (from 0.3.0)",
        ]
        assert lock.read_text() != before
        text = dep_steward.markdown([item])
        assert "`fast-xml-builder@1.3.2 (from 1.3.1)`" in text
        assert "`xml-naming@0.3.1 (from 0.3.0)`" in text

    def test_an_unrelated_package_moving_goes_to_review(self, tmp_path):
        item, lock, before = self._apply(
            tmp_path, extra={"node_modules/tslib": {"version": "2.8.2"}}
        )
        assert item["class"] == "review"
        assert "tslib@2.8.2" in item["reason"]
        assert lock.read_text() == before

    def test_a_dependency_jumping_a_major_goes_to_review(self, tmp_path):
        item, lock, before = self._apply(tmp_path, builder="2.0.0")
        assert item["class"] == "review"
        assert "fast-xml-builder@2.0.0" in item["reason"]
        assert lock.read_text() == before

    def test_below_one_a_minor_jump_is_a_new_line(self, tmp_path):
        item, _lock, _before = self._apply(tmp_path, naming="0.4.0")
        assert item["class"] == "review"
        assert "xml-naming@0.4.0" in item["reason"]

    def test_a_dependency_younger_than_the_release_age_goes_to_review(self, tmp_path):
        fetch = self._fetch(**{"fast-xml-builder": "2026-12-01"})
        item, lock, before = self._apply(tmp_path, fetch=fetch)
        assert item["class"] == "review"
        assert "fast-xml-builder@1.3.2" in item["reason"]
        assert lock.read_text() == before

    def test_a_dependency_new_to_the_lockfile_goes_to_review(self, tmp_path):
        """Required by the bumped release, but it has no earlier version to
        stay on the line of."""
        extra = {"node_modules/is-unsafe": {"version": "2.0.3"}}
        item, _lock, _before = self._apply(
            tmp_path, extra=extra, requires={"is-unsafe": "^2.0.3"}
        )
        assert item["class"] == "review"
        assert "is-unsafe@2.0.3" in item["reason"]

    def test_an_unreadable_publish_date_goes_to_review(self, tmp_path):
        def fetch(name):
            raise OSError("registry unreachable")

        item, _lock, _before = self._apply(tmp_path, fetch=fetch)
        assert item["class"] == "review"

    def test_a_major_jump_is_judged_against_the_copy_it_replaced(self, tmp_path):
        """Another copy already on the new major does not make the jump a
        same-line move: each lockfile key is judged against its own past."""
        other = {
            "node_modules/other": {"version": "1.0.0"},
            "node_modules/other/node_modules/fast-xml-builder": {"version": "2.0.0"},
        }
        lock = self._tree(tmp_path)
        data = json.loads(lock.read_text())
        data["packages"].update(other)
        lock.write_text(json.dumps(data))
        items = [dict(self.ITEM)]
        dep_steward.apply_items(
            items,
            "auto",
            root=tmp_path,
            lock=self._relock(builder="2.0.3"),
            fetch=self._fetch(),
            now=NOW,
        )
        assert items[0]["class"] == "review"
        assert "fast-xml-builder@2.0.3" in items[0]["reason"]

    def test_a_copy_moving_to_a_version_another_copy_had_is_still_a_move(self):
        before = _fxp_before()
        before["packages"]["node_modules/x/node_modules/fast-xml-builder"] = {
            "version": "2.0.0"
        }
        after = json.loads(json.dumps(before))
        after["packages"]["node_modules/fast-xml-builder"]["version"] = "2.0.0"
        assert dep_steward.moved_copies(before, after, [dict(self.ITEM)]) == [
            ("node_modules/fast-xml-builder", "2.0.0", "1.3.1")
        ]

    def test_a_new_nested_copy_beside_an_unmoved_one_goes_to_review(self, tmp_path):
        """A copy new to the lockfile replaced nothing when every earlier copy of
        that name is still in place, so an unmoved copy on the same line does
        not make it a same-line move."""
        lock = self._tree(tmp_path)
        data = json.loads(lock.read_text())
        data["packages"]["node_modules/strnum"]["version"] = "2.0.0"
        lock.write_text(json.dumps(data))
        extra = {
            "node_modules/fast-xml-parser/node_modules/strnum": {"version": "2.5.1"}
        }
        items = [dict(self.ITEM)]
        dep_steward.apply_items(
            items,
            "auto",
            root=tmp_path,
            lock=self._relock(extra=extra),
            fetch=self._fetch(),
            now=NOW,
        )
        assert items[0]["class"] == "review"
        assert "strnum@2.5.1" in items[0]["reason"]

    def test_a_copy_relocated_to_a_new_key_is_judged_against_the_one_it_left(self):
        """Exactly one earlier copy gone: that is the copy the new key replaced."""
        before = _fxp_before()
        after = json.loads(json.dumps(before))
        del after["packages"]["node_modules/xml-naming"]
        after["packages"]["node_modules/fast-xml-parser/node_modules/xml-naming"] = {
            "version": "0.3.1"
        }
        key = "node_modules/fast-xml-parser/node_modules/xml-naming"
        assert dep_steward.moved_copies(before, after, [dict(self.ITEM)]) == [
            (key, "0.3.1", "0.3.0")
        ]

    def test_a_copy_outside_the_bumps_tree_goes_to_review(self, tmp_path):
        """The same move at a key the bump does not reach is not the bump's."""
        extra = {
            "node_modules/tslib": {
                "version": "2.8.1",
                "dependencies": {"fast-xml-builder": "^1.3.2"},
            },
            "node_modules/tslib/node_modules/fast-xml-builder": {"version": "1.3.2"},
        }
        lock = self._tree(tmp_path)
        data = json.loads(lock.read_text())
        data["packages"]["node_modules/tslib/node_modules/fast-xml-builder"] = {
            "version": "1.3.1"
        }
        lock.write_text(json.dumps(data))
        items = [dict(self.ITEM)]
        dep_steward.apply_items(
            items,
            "auto",
            root=tmp_path,
            lock=self._relock(extra=extra),
            fetch=self._fetch(),
            now=NOW,
        )
        assert items[0]["class"] == "review"
        assert "fast-xml-builder@1.3.2" in items[0]["reason"]

    def test_two_bumps_of_one_package_in_one_lockfile_are_judged_apart(self, tmp_path):
        """Two copies of cross-spawn on different lines, each bumped separately,
        each carrying its own dependency: neither bump is mistaken for the
        other's unplanned move, and each move is credited to its own bump."""
        d = tmp_path / "ui"
        d.mkdir()
        (d / "package.json").write_text(
            json.dumps({"dependencies": {"a": "1.0.0", "b": "1.0.0"}}) + "\n"
        )
        before = {
            "lockfileVersion": 3,
            "packages": {
                "": {"dependencies": {"a": "1.0.0", "b": "1.0.0"}},
                "node_modules/a": {
                    "version": "1.0.0",
                    "dependencies": {"cross-spawn": "^7.0.0"},
                },
                "node_modules/b": {
                    "version": "1.0.0",
                    "dependencies": {"cross-spawn": "^6.0.0"},
                },
                "node_modules/cross-spawn": {
                    "version": "7.0.6",
                    "dependencies": {"which": "^2.0.1"},
                },
                "node_modules/which": {"version": "2.0.1"},
                "node_modules/b/node_modules/cross-spawn": {
                    "version": "6.0.1",
                    "dependencies": {"shebang-command": "^1.2.0"},
                },
                "node_modules/shebang-command": {"version": "1.2.0"},
            },
        }
        (d / "package-lock.json").write_text(json.dumps(before))
        (d / ".npmrc").write_text("min-release-age=7\n")

        def relock(directory, _age):
            path = directory / "package-lock.json"
            data = json.loads(path.read_text())
            p = data["packages"]
            p["node_modules/cross-spawn"]["version"] = "7.0.7"
            p["node_modules/which"]["version"] = "2.0.2"
            p["node_modules/b/node_modules/cross-spawn"]["version"] = "6.0.6"
            p["node_modules/shebang-command"]["version"] = "1.2.1"
            path.write_text(json.dumps(data))

        def fetch(name):
            return _meta(**{v: self.OLD for v in ("7.0.7", "6.0.6", "2.0.2", "1.2.1")})

        base = {k: v for k, v in self.ITEM.items() if k not in ("from", "to")}
        six = {
            **base,
            "package": "cross-spawn",
            "from": "6.0.1",
            "to": "6.0.6",
            "floor": "6.0.6",
            "override_key": "cross-spawn@^6.0.0",
        }
        seven = {
            **base,
            "package": "cross-spawn",
            "from": "7.0.6",
            "to": "7.0.7",
            "floor": "7.0.7",
            "override_key": "cross-spawn@^7.0.0",
        }
        items = [six, seven]
        dep_steward.apply_items(
            items, "auto", root=tmp_path, lock=relock, fetch=fetch, now=NOW
        )
        assert [it["class"] for it in items] == ["auto", "auto"], [
            it.get("reason") for it in items
        ]
        assert six["accepted_moves"] == ["shebang-command@1.2.1 (from 1.2.0)"]
        assert seven["accepted_moves"] == ["which@2.0.2 (from 2.0.1)"]

    def test_a_dependency_moving_down_goes_to_review(self, tmp_path):
        item, _lock, _before = self._apply(tmp_path, naming="0.3.0", builder="1.3.0")
        assert item["class"] == "review"
        assert "fast-xml-builder@1.3.0" in item["reason"]

    def test_a_peer_is_reached_but_nothing_beneath_it(self):
        packages = {
            "node_modules/a": {"version": "1.0.0", "peerDependencies": {"p": "*"}},
            "node_modules/p": {"version": "1.0.0", "dependencies": {"q": "^1"}},
            "node_modules/q": {"version": "1.0.0"},
            "node_modules/o": {"version": "1.0.0"},
        }
        packages["node_modules/a"]["optionalDependencies"] = {"o": "^1"}
        assert dep_steward.reachable(packages, ["node_modules/a"]) == {
            "node_modules/a",
            "node_modules/p",
            "node_modules/o",
        }

    def test_reachability_follows_nested_node_modules(self):
        """A nested copy resolves before the hoisted one, as node resolves it."""
        packages = {
            "node_modules/a": {"version": "1.0.0", "dependencies": {"b": "^1"}},
            "node_modules/a/node_modules/b": {"version": "1.0.1"},
            "node_modules/b": {"version": "2.0.0"},
        }
        assert dep_steward.reachable(packages, ["node_modules/a"]) == {
            "node_modules/a",
            "node_modules/a/node_modules/b",
        }


@pytest.mark.unit
class TestPushTarget:
    """The steward pushes to the GitHub repository by URL, never to ``origin``,
    which in a local checkout can be another forge."""

    FAKE = (
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "with open(os.environ['FAKE_ARGV_LOG'], 'a') as fh:\n"
        "    fh.write(json.dumps([os.path.basename(sys.argv[0])] + sys.argv[1:]) + '\\n')\n"
        "a = sys.argv[1:]\n"
        "if a[:2] == ['pr', 'list']: print('[]')\n"
        "elif a[:2] == ['pr', 'create']: print('https://github.com/o/r/pull/9')\n"
        "elif a[:2] == ['repo', 'view']: print('https://github.com/from-gh/repo')\n"
    )

    @pytest.fixture
    def recorded(self, tmp_path, monkeypatch):
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for tool in ("git", "gh"):
            exe = bin_dir / tool
            exe.write_text(self.FAKE)
            exe.chmod(0o755)
        log = tmp_path / "argv.jsonl"
        monkeypatch.setenv("FAKE_ARGV_LOG", str(log))
        monkeypatch.setenv("PATH", f"{bin_dir}:{dep_steward.os.environ['PATH']}")
        monkeypatch.delenv("GH_TOKEN", raising=False)
        patch = tmp_path / "p.patch"
        patch.write_text("diff --git a/x b/x\n")

        def run(klass="auto", items=()):
            dep_steward.open_pr(klass, patch, list(items), "develop")
            return [json.loads(line) for line in log.read_text().splitlines()]

        return run

    def test_github_repository_names_the_push_url(self, recorded, monkeypatch):
        monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
        calls = recorded()
        [push] = [c for c in calls if c[:2] == ["git", "push"]]
        assert push[-2:] == [
            "https://github.com/o/r.git",
            "HEAD:refs/heads/dep-steward/auto",
        ]
        assert not any("origin" in arg for c in calls for arg in c)
        assert not any(c[:3] == ["gh", "repo", "view"] for c in calls)
        assert all("--repo" in c for c in calls if c[:2] == ["gh", "pr"])

    def test_without_it_the_gh_repo_view_url_is_used(self, recorded, monkeypatch):
        monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
        calls = recorded()
        [push] = [c for c in calls if c[:2] == ["git", "push"]]
        assert "https://github.com/from-gh/repo.git" in push
        assert not any("origin" in arg for c in calls for arg in c)

    def test_the_base_is_fetched_from_the_same_url(self, recorded, monkeypatch):
        monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
        calls = recorded()
        [fetch] = [c for c in calls if c[:2] == ["git", "fetch"]]
        assert "https://github.com/o/r.git" in fetch
        assert fetch[-1] == "refs/heads/develop"
        [checkout] = [c for c in calls if c[:2] == ["git", "checkout"]]
        assert checkout[-1] == "FETCH_HEAD"

    def test_only_the_stewards_own_branch_is_force_pushed(self, recorded, monkeypatch):
        monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
        calls = recorded()
        for c in calls:
            if c[:2] == ["git", "push"] and any(a.startswith("--force") for a in c):
                assert c[-1].startswith("HEAD:refs/heads/dep-steward/")

    def test_a_repository_that_is_not_on_github_is_refused(self, monkeypatch):
        monkeypatch.setenv("GITHUB_REPOSITORY", "")
        monkeypatch.setattr(
            dep_steward, "_run", lambda *a, **k: "https://gitlab.example.com/o/r\n"
        )
        with pytest.raises(RuntimeError):
            dep_steward.github_repo()


@pytest.mark.unit
class TestPullRequestTitle:
    DIRECT = {"class": "review", "package": "a"}
    OVERRIDE = {"class": "review", "package": "b", "override_key": "b@^1.0.0"}

    def test_the_auto_class_is_transitive(self):
        assert dep_steward.pr_title("auto", []) == (
            "Bump vulnerable transitive npm dependencies"
        )

    def test_review_of_direct_dependencies_says_direct(self):
        title = dep_steward.pr_title("review", [self.DIRECT])
        assert title == "Bump vulnerable direct npm dependencies (review)"

    def test_review_of_transitive_overrides_does_not_say_direct(self):
        title = dep_steward.pr_title("review", [self.OVERRIDE])
        assert title == "Bump vulnerable transitive npm dependencies (review)"

    def test_a_mixed_review_names_neither(self):
        title = dep_steward.pr_title("review", [self.DIRECT, self.OVERRIDE])
        assert title == "Bump vulnerable npm dependencies (review)"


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


@pytest.mark.unit
class TestVerify:
    """An unmapped item is invisible to a report audited without the unmapped
    pass, so verification reads the patched lockfile itself."""

    def _item(self, **kw):
        return {
            "class": "auto",
            "package": "cross-spawn",
            "from": "7.0.6",
            "to": "7.1.0",
            "floor": "7.1.0",
            "lockfile": "ui/package-lock.json",
            "sources": ["unmapped"],
            **kw,
        }

    def _set(self, lock, *versions):
        data = {"packages": {"": {}}}
        for i, v in enumerate(versions):
            key = "node_modules/cross-spawn"
            data["packages"][key if i == 0 else f"node_modules/x/{key}"] = {
                "version": v
            }
        lock.write_text(json.dumps(data))

    def test_a_fixed_lockfile_passes_with_no_report(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        self._set(lock, "7.1.2")
        assert dep_steward.verify([self._item()], {}, "auto", root=tmp_path) == []

    def test_the_vulnerable_version_still_locked_fails_with_no_report(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        self._set(lock, "7.1.2", "7.0.6")
        assert dep_steward.verify([self._item()], {}, "auto", root=tmp_path)

    def test_a_copy_below_the_floor_on_the_line_fails(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        self._set(lock, "7.1.2", "7.0.9")
        assert dep_steward.verify([self._item()], {}, "auto", root=tmp_path)

    def test_a_finding_the_patched_report_still_has_fails(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        self._set(lock, "7.1.2")
        patched = {"gating": [{"package": "cross-spawn", "version": "7.0.6"}]}
        assert dep_steward.verify([self._item()], patched, "auto", root=tmp_path)


@pytest.mark.unit
def test_a_summary_with_several_ranges_is_left_for_review(tmp_path):
    lock = _tree(tmp_path, "cross-spawn", "7.0.6")
    report = {
        "unmapped": {
            "findings": [
                {
                    "id": "GHSA-u",
                    "ecosystem": "npm",
                    "package": "cross-spawn",
                    "version": "7.0.6",
                    "severity": "HIGH",
                    "summary": "cross-spawn before 7.1.0, and 7.1.x before 7.1.9, "
                    "allows injection",
                }
            ]
        }
    }
    meta = _meta(**{"7.1.0": "2026-01-01", "7.1.9": "2026-01-01"})
    [item] = _plan(tmp_path, report, lock, meta)
    assert item["class"] == "review" and "more than one range" in item["reason"]


class _FakeGh:
    """Records every argv the publisher runs and answers the gh queries."""

    def __init__(self, view=None, existing=()):
        self.calls = []
        self.view = view or {}
        self.existing = list(existing)

    def __call__(self, *argv, **_kw):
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
        monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")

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
                "to": "7.1.2",
                "lockfile": "src/ui/package-lock.json",
            }
        ]
        dep_steward.close_superseded_dependabot("9", items, "o/r")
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

    def test_the_helper_dependency_is_pinned_by_hash(self):
        req = SCRIPT_DIR / "requirements-dep-steward.txt"
        text = req.read_text(encoding="utf-8")
        assert "==" in text and "--hash=sha256:" in text
        assert "requirements-dep-steward.txt" in WORKFLOW.read_text(encoding="utf-8")


@pytest.mark.unit
class TestTheTokenStaysOutOfArgvAndLogs:
    TOKEN = "ghs_EXAMPLEtokenEXAMPLEtoken"

    def test_the_credential_travels_in_the_environment_not_argv(self, monkeypatch):
        monkeypatch.setenv("GH_TOKEN", self.TOKEN)
        env, secrets = dep_steward.git_auth_env()
        assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
        assert env["GIT_CONFIG_VALUE_0"].startswith("AUTHORIZATION: basic ")
        assert self.TOKEN in secrets and len(secrets) == 2

    def test_the_push_argv_carries_no_credential(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GH_TOKEN", self.TOKEN)
        monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
        calls = []

        def fake(*argv, cwd=None, env=None, secrets=()):
            calls.append((argv, env or {}))
            return "[]" if argv[:3] == ("gh", "pr", "list") else "x/pull/1"

        monkeypatch.setattr(dep_steward, "_run", fake)
        patch = tmp_path / "p.patch"
        patch.write_text("diff\n")
        dep_steward.open_pr("auto", patch, [], "develop")
        _env, secrets = dep_steward.git_auth_env()
        authed = [(argv, env) for argv, env in calls if argv[1] in ("fetch", "push")]
        assert [argv[1] for argv, _env in authed] == ["fetch", "push"]
        for argv, env in calls:
            assert not any(s in " ".join(argv) for s in secrets)
        for argv, env in authed:
            assert env.get("GIT_CONFIG_VALUE_0", "").endswith(secrets[1])

    def test_the_base64_form_is_masked_in_actions(self, monkeypatch, capsys):
        monkeypatch.setenv("GH_TOKEN", self.TOKEN)
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
        _env, secrets = dep_steward.git_auth_env()
        assert f"::add-mask::{secrets[1]}" in capsys.readouterr().out

    def test_a_failing_authed_command_never_shows_the_credential(self, monkeypatch):
        monkeypatch.setenv("GH_TOKEN", self.TOKEN)
        env, secrets = dep_steward.git_auth_env()
        script = (
            "import os, sys; "
            "sys.stderr.write('fatal: ' + os.environ['GIT_CONFIG_VALUE_0'] + '"
            " and ' + os.environ['GH_TOKEN']); sys.exit(128)"
        )
        with pytest.raises(RuntimeError) as err:
            dep_steward._run(
                sys.executable,
                "-c",
                script,
                secrets[1],
                env={**env, "GH_TOKEN": self.TOKEN},
                secrets=secrets,
            )
        text = str(err.value) + repr(err.value) + str(err.value.__cause__)
        assert "exit 128" in text
        assert all(s not in text for s in secrets)
        assert err.value.__suppress_context__


@pytest.mark.unit
class TestAllowlistProposals:
    def _unmapped(self, summary):
        return {
            "unmapped": {
                "findings": [
                    {
                        "id": "GHSA-u",
                        "ecosystem": "npm",
                        "package": "cross-spawn",
                        "version": "7.0.6",
                        "severity": "HIGH",
                        "summary": summary,
                    }
                ]
            }
        }

    def test_an_unmapped_advisory_with_no_fix_gets_no_proposal(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        report = self._unmapped("cross-spawn through 7.0.6 allows injection")
        [item] = _plan(tmp_path, report, lock, _meta())
        assert item["class"] == "human"
        assert "allowlist_proposal" not in item
        assert "never proposes allowlisting" in item["reason"]

    def test_an_unmapped_advisory_inside_the_age_window_gets_no_proposal(
        self, tmp_path
    ):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        report = self._unmapped("cross-spawn before 7.1.0 allows injection")
        [item] = _plan(tmp_path, report, lock, _meta(**{"7.1.0": "2026-12-01"}))
        assert "allowlist_proposal" not in item

    def test_a_mapped_id_beside_an_unmapped_one_is_proposed_alone(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        report = {
            **self._unmapped("cross-spawn before 7.1.0 allows injection"),
            **_finding("cross-spawn", "7.0.6", ["7.1.0"]),
        }
        [item] = _plan(tmp_path, report, lock, _meta(**{"7.1.0": "2026-12-01"}))
        assert [p["allowlist"]["id"] for p in item["allowlist_proposal"]] == [
            "GHSA-aaaa"
        ]

    def test_every_proposal_carries_its_ash_twin(self, tmp_path):
        lock = _tree(tmp_path, "cross-spawn", "7.0.6")
        meta = _meta(**{"7.1.0": "2026-11-28"})
        [item] = _plan(
            tmp_path, _finding("cross-spawn", "7.0.6", ["7.1.0"]), lock, meta
        )
        [proposal] = item["allowlist_proposal"]
        ash = proposal["ash"]
        assert ash["rule_id"] == proposal["allowlist"]["id"]
        assert ash["expiration"] == proposal["allowlist"]["expires"]
        assert ash["path"] == "ui/**"
        text = dep_steward.markdown([item])
        assert ".ash/.ash.yaml" in text and "expiration: '2026-12-05'" in text


@pytest.mark.unit
class TestDependabotTitles:
    @pytest.mark.parametrize(
        "title,expected",
        [
            (
                "Bump cross-spawn from 7.0.6 to 7.1.2 in /src/ui",
                (["cross-spawn"], "/src/ui"),
            ),
            (
                "chore(deps): bump follow-redirects from 1.16.0 to 1.16.2 in /src/ui",
                (["follow-redirects"], "/src/ui"),
            ),
            (
                "build(deps-dev): bump fast-xml-parser from 5.10.1 to 5.12.0 in /docs-site",
                (["fast-xml-parser"], "/docs-site"),
            ),
            (
                "Bump react-router and react-router-dom in /src/ui",
                (["react-router", "react-router-dom"], "/src/ui"),
            ),
            ("Update the README", None),
        ],
    )
    def test_the_shapes_this_repo_produces(self, title, expected):
        assert dep_steward.dependabot_bump(title) == expected

    AUTO = {
        "class": "auto",
        "package": "cross-spawn",
        "to": "7.1.2",
        "lockfile": "src/ui/package-lock.json",
    }

    def _close(self, monkeypatch, prs, to="7.1.2"):
        gh = _FakeGh(existing=prs)
        monkeypatch.setattr(dep_steward, "_run", gh)
        dep_steward.close_superseded_dependabot("9", [{**self.AUTO, "to": to}], "o/r")
        return [c[3] for c in gh.ran("gh", "pr", "close")]

    def test_a_grouped_bump_closes_only_when_every_package_is_covered(
        self, monkeypatch
    ):
        prs = [
            {
                "number": 5,
                "title": "chore(deps): bump cross-spawn from 7.0.6 to 7.1.2 in /src/ui",
                "body": "",
            },
            {
                "number": 6,
                "title": "Bump cross-spawn and which in /src/ui",
                "body": "Updates `cross-spawn` from 7.0.6 to 7.1.2\n"
                "Updates `which` from 2.0.2 to 2.0.3",
            },
        ]
        assert self._close(monkeypatch, prs) == ["5"]

    def test_a_dependabot_bump_to_a_newer_version_than_ours_stays_open(
        self, monkeypatch
    ):
        """Dependabot's 7.1.3 is a fix the steward did not make; closing it
        because the package and directory match would throw that fix away."""
        prs = [
            {
                "number": 7,
                "title": "Bump cross-spawn from 7.0.6 to 7.1.3 in /src/ui",
                "body": "",
            }
        ]
        assert self._close(monkeypatch, prs, to="7.1.2") == []
        assert self._close(monkeypatch, prs, to="7.1.3") == ["7"]

    def test_a_target_that_cannot_be_read_stays_open(self, monkeypatch):
        prs = [
            {"number": 8, "title": "Bump cross-spawn and which in /src/ui", "body": ""}
        ]
        assert self._close(monkeypatch, prs) == []

    def test_a_bump_on_another_line_supersedes_nothing(self, monkeypatch):
        """Ours is cross-spawn 7.1.2; Dependabot's 6.0.6 is the 6.x copy, a
        different install the steward did not touch, even though 7.1.2 > 6.0.6."""
        prs = [
            {
                "number": 11,
                "title": "Bump cross-spawn from 6.0.5 to 6.0.6 in /src/ui",
                "body": "",
            }
        ]
        assert self._close(monkeypatch, prs, to="7.1.2") == []

    def test_two_copies_of_one_package_are_both_remembered(self, monkeypatch):
        """Both the 6.x and the 7.x copy were bumped in one lockfile; a
        Dependabot pull request for either line is covered."""
        prs = [
            {
                "number": 12,
                "title": "Bump cross-spawn from 6.0.5 to 6.0.6 in /src/ui",
                "body": "",
            },
            {
                "number": 13,
                "title": "Bump cross-spawn from 7.0.6 to 7.1.2 in /src/ui",
                "body": "",
            },
        ]
        gh = _FakeGh(existing=prs)
        monkeypatch.setattr(dep_steward, "_run", gh)
        items = [{**self.AUTO, "to": "6.0.6"}, {**self.AUTO, "to": "7.1.2"}]
        dep_steward.close_superseded_dependabot("9", items, "o/r")
        assert sorted(c[3] for c in gh.ran("gh", "pr", "close")) == ["12", "13"]

    def test_a_single_bump_with_no_readable_target_stays_open(self, monkeypatch):
        prs = [{"number": 14, "title": "Bump cross-spawn in /src/ui", "body": ""}]
        assert self._close(monkeypatch, prs) == []

    def test_the_title_version_wins_over_a_quoted_body_line(self):
        body = "Updates `cross-spawn` from 7.0.0 to 7.0.1 (quoted changelog)"
        title = "Bump cross-spawn from 7.0.6 to 7.1.3 in /src/ui"
        assert dep_steward.dependabot_targets(title, body) == {"cross-spawn": "7.1.3"}

    def test_a_grouped_target_is_read_from_the_body(self):
        body = "Updates `cross-spawn` from 7.0.6 to 7.1.2\nUpdates `which` from 2 to 3"
        assert dep_steward.dependabot_targets(
            "Bump cross-spawn and which in /x", body
        ) == {
            "cross-spawn": "7.1.2",
            "which": "3",
        }


@pytest.mark.unit
def test_both_documents_name_the_steward_as_the_github_unmapped_consumer():
    repo = SCRIPT_DIR.parents[1]
    for rel in ("docs/testing.md", ".github/workflows/dep-audit.yml"):
        assert "dep-steward.yml" in (repo / rel).read_text(encoding="utf-8"), rel


def _slack_item(klass, package, **extra):
    return {
        "class": klass,
        "ecosystem": "npm",
        "package": package,
        "from": "7.0.6",
        "to": "7.1.0",
        "lockfile": "src/ui/package-lock.json",
        "severity": "HIGH",
        "ids": ["GHSA-aaaa", "GHSA-bbbb", "GHSA-cccc"],
        "sources": ["osv"],
        "reason": "the fix is inside the release-age window",
        **extra,
    }


@pytest.mark.unit
class TestTheSlackPost:
    """One header line, then one line per item a person must act on."""

    PROPOSAL = [{"allowlist": {"id": "GHSA-aaaa"}, "ash": {"rule_id": "GHSA-aaaa"}}]

    def test_each_item_is_one_line_and_no_allowlist_block_is_quoted(self):
        items = [
            _slack_item("auto", "minimist"),
            _slack_item("review", "cross-spawn"),
            _slack_item("human", "semver", allowlist_proposal=self.PROPOSAL),
        ]
        text = dep_steward.slack_text(items, "Run: https://run/1")
        assert text.splitlines() == [
            "Dependency steward needs a person: 1 to merge, 1 to decide. "
            "Run: https://run/1",
            "• merge: npm:cross-spawn 7.0.6 -> 7.1.0 in src/ui/package-lock.json, "
            "HIGH GHSA-aaaa, GHSA-bbbb +1: the fix is inside the release-age window",
            "• decide: npm:semver 7.0.6 -> 7.1.0 in src/ui/package-lock.json, HIGH "
            "GHSA-aaaa, GHSA-bbbb +1: the fix is inside the release-age window "
            "(allowlist entry proposed in the run log)",
        ]
        for markup in ("<details>", "```", "###", "**", "minimist"):
            assert markup not in text, markup

    def test_a_failed_run_with_no_plan_still_says_where_to_look(self):
        assert dep_steward.slack_text([], "The steward run failed. Run: https://r") == (
            "Dependency steward needs a person. The steward run failed. Run: https://r"
        )

    def test_a_long_plan_is_cut_with_a_count_of_the_rest(self):
        items = [_slack_item("human", f"pkg-{n}") for n in range(40)]
        text = dep_steward.slack_text(items, "Run: https://run/1")
        assert len(text) <= dep_steward.SLACK_TEXT_CHARS
        assert text.splitlines()[-1].endswith("more in the run log")
