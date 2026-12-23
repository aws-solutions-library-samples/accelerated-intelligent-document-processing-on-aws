# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the dependency vulnerability gate (`scripts/security/dep_audit.py`).

This gate decides whether a build fails, so the parts that can silently
mis-classify a finding are the parts worth pinning:

- **manifest parsing** — a scoped npm name (`@scope/pkg@1.2.3`) splits on the
  LAST `@`, and the Python manifest carries non-pin lines (comments, loose
  `>=` floors from the "resolution failed" fallback section) that must be skipped
  rather than mangled into a bogus package name.
- **allowlist scoping** — a package-scoped entry must NOT suppress the same
  advisory on a different package. Getting this wrong hides real findings.
- **severity mapping** — an unrecognised label must not accidentally rank at or
  above the gate threshold.
- **`last_known_affected`** — must read only the entry for the package in hand.
- **stale allowlist entries** — an entry that matched no finding fails the run.
- **unmapped advisories** — read from the start of a summary only, compared
  against the pinned version, and never allowed to change the exit code.

No network: every test drives the pure functions directly.
"""

import json
import pathlib
import subprocess
import sys
import urllib.error

import pytest

SCRIPT_DIR = pathlib.Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import dep_audit  # noqa: E402


@pytest.fixture(autouse=True)
def _offline_unmapped(monkeypatch):
    """Keep the GitHub advisory pass off the network for every test in this file.

    Tests that exercise that pass replace these again; everything else sees a
    token and an empty advisory list, so the pass runs and finds nothing.
    """
    monkeypatch.setattr(dep_audit, "github_token", lambda: "test-token")
    monkeypatch.setattr(dep_audit, "fetch_unreviewed", lambda token: ([], []))
    monkeypatch.setattr(
        dep_audit, "fetch_unreviewed_by_id", lambda token, ids: ([], [])
    )


def subprocess_result(code, out, err):
    """A CompletedProcess, so the generator-failure path can be driven without
    actually running `generate-dep-manifest.sh` (which resolves every dependency in
    the repository and takes minutes)."""
    return subprocess.CompletedProcess(["bash", "x"], code, out, err)


class TestParseNodeManifest:
    def test_scoped_names_split_on_last_at(self, tmp_path):
        """`@scope/pkg@1.2.3` must yield name `@scope/pkg`, not `` or `scope/pkg`."""
        p = tmp_path / "node-packages.txt"
        p.write_text("@scope/pkg@1.2.3\nplain@4.5.6\n@babel/core@7.29.7\n")
        assert dep_audit.parse_node_manifest(p) == [
            ("npm", "@scope/pkg", "1.2.3"),
            ("npm", "plain", "4.5.6"),
            ("npm", "@babel/core", "7.29.7"),
        ]

    def test_skips_comments_blanks_and_unversioned(self, tmp_path):
        p = tmp_path / "node-packages.txt"
        p.write_text("# a comment\n\nplain@1.0.0\nnoversion\n")
        assert dep_audit.parse_node_manifest(p) == [("npm", "plain", "1.0.0")]


class TestParsePythonManifest:
    def test_keeps_pins_and_strips_extras_and_markers(self, tmp_path):
        p = tmp_path / "python-packages.txt"
        p.write_text(
            "pillow==12.3.0\nfoo[extra]==2.0\nbar==3.0 ; python_version>='3.10'\n"
        )
        assert dep_audit.parse_python_manifest(p) == [
            ("PyPI", "pillow", "12.3.0"),
            ("PyPI", "foo", "2.0"),
            ("PyPI", "bar", "3.0"),
        ]

    def test_skips_non_pin_lines(self, tmp_path):
        """The generator appends a comment header plus loose floors when uv
        resolution fails; those lines are not auditable pins."""
        p = tmp_path / "python-packages.txt"
        p.write_text(
            "pillow==12.3.0\n"
            "# Additional packages (resolution failed — install these ...)\n"
            "loose>=1.0\n"
            "\n"
        )
        assert dep_audit.parse_python_manifest(p) == [("PyPI", "pillow", "12.3.0")]


class TestAllowlistScoping:
    ALLOWLIST = {
        "GHSA-GLOBAL": {"reason": "applies everywhere"},
        "GHSA-SCOPED|pkg-a": {"reason": "only this package"},
    }

    def test_bare_id_suppresses_any_package(self):
        assert (
            dep_audit.allowlist_key(self.ALLOWLIST, "GHSA-GLOBAL", "whatever")
            == "GHSA-GLOBAL"
        )

    def test_scoped_id_suppresses_its_own_package(self):
        assert (
            dep_audit.allowlist_key(self.ALLOWLIST, "GHSA-SCOPED", "pkg-a")
            == "GHSA-SCOPED|pkg-a"
        )

    def test_a_scoped_python_name_matches_after_normalisation(self):
        entries = {"GHSA-P|Pillow_Heif": {}}
        assert (
            dep_audit.allowlist_key(entries, "GHSA-P", "pillow-heif")
            == "GHSA-P|Pillow_Heif"
        )

    def test_npm_names_keep_their_dots(self):
        """decimal.js and decimal-js are different npm packages."""
        entries = {"GHSA-D|decimal.js": {}}
        assert dep_audit.allowlist_key(entries, "GHSA-D", "decimal-js", "npm") is None
        assert (
            dep_audit.allowlist_key(entries, "GHSA-D", "Decimal.js", "npm")
            == "GHSA-D|decimal.js"
        )

    def test_a_scoped_entry_wins_over_a_bare_one_for_its_package(self):
        both = {"GHSA-X": {}, "GHSA-X|pkg-a": {}}
        assert dep_audit.allowlist_key(both, "GHSA-X", "pkg-a") == "GHSA-X|pkg-a"
        assert dep_audit.allowlist_key(both, "GHSA-X", "pkg-b") == "GHSA-X"

    def test_scoped_id_does_not_suppress_another_package(self):
        """The failure that matters: a scoped triage must not hide a real finding
        for the same advisory on a different dependency."""
        assert dep_audit.allowlist_key(self.ALLOWLIST, "GHSA-SCOPED", "pkg-b") is None

    def test_unknown_id_is_not_suppressed(self):
        assert dep_audit.allowlist_key(self.ALLOWLIST, "GHSA-NEW", "pkg-a") is None


class TestSeverity:
    def test_github_label_wins(self):
        assert (
            dep_audit.severity_of({"database_specific": {"severity": "high"}}) == "HIGH"
        )

    def test_cvss_only_record_is_labelled_not_dropped(self):
        assert (
            dep_audit.severity_of({"severity": [{"score": "CVSS:3.1/AV:N/AC:L"}]})
            == "UNKNOWN-CVSS"
        )

    def test_no_severity_information(self):
        assert dep_audit.severity_of({}) == ""

    @pytest.mark.parametrize("label", ["UNKNOWN-CVSS", "", "SOMETHING-ELSE"])
    def test_unrecognised_labels_rank_below_the_gate(self, label):
        """An unmapped label must never reach HIGH by accident — that would fail
        builds on advisories nobody has classified."""
        assert dep_audit.RANK.get(label, 0) < dep_audit.RANK["HIGH"]

    def test_critical_outranks_high(self):
        assert (
            dep_audit.RANK["CRITICAL"] > dep_audit.RANK["HIGH"] > dep_audit.RANK["LOW"]
        )


class TestAdvisoryRanges:
    def test_fixed_versions_only_from_matching_package(self):
        vuln = {
            "affected": [
                {
                    "package": {"name": "other"},
                    "ranges": [{"events": [{"fixed": "9.9"}]}],
                },
                {
                    "package": {"name": "pillow"},
                    "ranges": [{"events": [{"fixed": "12.3.0"}]}],
                },
            ]
        }
        assert dep_audit.fixed_versions(vuln, "pillow") == ["12.3.0"]

    def test_last_known_affected_only_from_matching_package(self):
        """SheetJS-style advisories carry no `fixed` event, so this field is the
        only signal that a pinned version is already past the affected range."""
        vuln = {
            "affected": [
                {
                    "package": {"name": "other"},
                    "database_specific": {"last_known_affected_version_range": "< 9"},
                },
                {
                    "package": {"name": "xlsx"},
                    "database_specific": {
                        "last_known_affected_version_range": "< 0.20.2"
                    },
                },
            ]
        }
        assert dep_audit.last_known_affected(vuln, "xlsx") == "< 0.20.2"
        assert dep_audit.last_known_affected(vuln, "absent") == ""

    def test_absent_range_metadata_is_empty_not_an_error(self):
        assert dep_audit.last_known_affected({"affected": []}, "pkg") == ""
        assert dep_audit.fixed_versions({}, "pkg") == []


class TestAllowlistFileIsValid:
    def test_committed_allowlist_parses_and_justifies_every_entry(self):
        """A triage entry with no reason is indistinguishable from sweeping a
        finding under the rug, so require one."""
        entries = dep_audit.load_allowlist()
        assert entries, "expected the committed allowlist to be non-empty"
        for key, entry in entries.items():
            assert entry.get("id"), f"{key}: missing id"
            reason = entry.get("reason", "")
            assert len(reason) > 40, f"{key}: reason too thin to audit: {reason!r}"


class TestAshConfig:
    """Guards on `.ash/.ash.yaml`.

    ASH is not in CI, so nothing else exercises this file. The dangerous mistake
    it invites is a `path`-only suppression (no `rule_id`) on a source file or
    CloudFormation template: that silently suppresses EVERY ASH finding on that
    path, turning a triage entry into a blind spot. These tests make that
    mistake fail loudly instead.
    """

    DATA_SUFFIXES = (".drawio", ".json", ".ipynb", ".md")

    @staticmethod
    def _config():
        import pathlib

        import yaml

        p = pathlib.Path(__file__).resolve().parents[3] / ".ash" / ".ash.yaml"
        assert p.exists(), f"missing {p}"
        return yaml.safe_load(p.read_text(encoding="utf-8"))

    def test_parses_and_every_suppression_is_justified(self):
        sups = self._config()["global_settings"]["suppressions"]
        assert sups
        for s in sups:
            assert s.get("path"), f"suppression without a path: {s}"
            reason = s.get("reason", "")
            assert len(reason) > 40, f"{s.get('path')}: reason too thin: {reason!r}"

    def test_path_only_suppressions_are_data_files_only(self):
        """A rule_id-less entry suppresses everything on the path, so it must not
        point at code or a template."""
        for s in self._config()["global_settings"]["suppressions"]:
            if s.get("rule_id"):
                continue
            path = s["path"]
            assert path.endswith(self.DATA_SUFFIXES) or path.endswith("/**"), (
                f"path-only suppression on a non-data path: {path!r}. Use an "
                "inline pragma, or scope the entry with a rule_id."
            )

    def test_dependency_suppressions_match_the_gating_allowlist(self):
        """The ASH entries mirror dep_audit_allowlist.json in both directions. A
        dependency upgraded and dropped there leaves a stale ASH twin, and an
        advisory triaged there with no ASH twin comes back untriaged on the next
        out-of-band ASH scan.

        An allowlisted id of any scheme, ``PYSEC-*`` included, is looked for among
        every ASH rule id, so its twin always satisfies the check. Only stale twins
        are limited to ``GHSA-*`` and ``CVE-*`` ids, which keeps the scanners' own
        rule ids out of them, so a stale twin of another scheme is not caught."""
        gating = {e["id"] for e in dep_audit.load_allowlist().values()}
        rule_ids = {
            s.get("rule_id", "")
            for s in self._config()["global_settings"]["suppressions"]
        }
        ash_ids = {r for r in rule_ids if r.startswith(("GHSA-", "CVE-"))}
        stale = ash_ids - gating
        assert not stale, (
            f"advisories suppressed for ASH but no longer in "
            f"dep_audit_allowlist.json: {sorted(stale)}"
        )
        missing = gating - rule_ids
        assert not missing, (
            f"advisories triaged in dep_audit_allowlist.json with no twin in "
            f".ash/.ash.yaml: {sorted(missing)}"
        )


class TestToolPreflight:
    """The gate must not silently under-cover when a tool is missing.

    A missing `jq` failed the real CI job (the Node manifest generator shells out
    to it). Two things go wrong then: the error is a bare "jq: command not found"
    buried in captured output, and `node-packages.txt` still EXISTS but is empty,
    because the shell redirect creates it before jq runs. An empty manifest audits
    clean, so this has to be caught, not shrugged off.
    """

    def test_required_tools_are_declared_with_reasons(self):
        assert "jq" in dep_audit.REQUIRED_TOOLS
        assert "uv" in dep_audit.REQUIRED_TOOLS
        assert "git" in dep_audit.REQUIRED_TOOLS
        for tool, why in dep_audit.REQUIRED_TOOLS.items():
            assert len(why) > 20, f"{tool}: explain why it is needed"

    def test_missing_tools_reports_absent_tool(self, monkeypatch):
        monkeypatch.setattr(
            dep_audit.shutil, "which", lambda t: None if t == "jq" else "/usr/bin/" + t
        )
        assert [t for t, _ in dep_audit.missing_tools()] == ["jq"]

    def test_missing_tools_empty_when_all_present(self, monkeypatch):
        monkeypatch.setattr(dep_audit.shutil, "which", lambda t: "/usr/bin/" + t)
        assert dep_audit.missing_tools() == []

    def test_generation_is_refused_when_a_tool_is_missing(self, monkeypatch, capsys):
        """Exit 2, and never invoke the generator."""
        monkeypatch.setattr(
            dep_audit.shutil, "which", lambda t: None if t == "jq" else "/usr/bin/" + t
        )

        def _boom(*a, **k):  # pragma: no cover - must not be reached
            raise AssertionError("generator must not run when a tool is missing")

        monkeypatch.setattr(dep_audit.subprocess, "run", _boom)
        assert dep_audit.main([]) == 2
        out = capsys.readouterr().out
        assert "jq" in out
        assert "NOT treating this as a pass" in out


class TestEmptyManifestIsNotAPass:
    """An empty manifest is the gate's worst failure mode: it reports clean."""

    @staticmethod
    def _write(tmp_path, py_text, node_text, monkeypatch):
        py = tmp_path / "python-packages.txt"
        node = tmp_path / "node-packages.txt"
        py.write_text(py_text, encoding="utf-8")
        node.write_text(node_text, encoding="utf-8")
        monkeypatch.setattr(dep_audit, "PYTHON_MANIFEST", py)
        monkeypatch.setattr(dep_audit, "NODE_MANIFEST", node)

        def _no_network(*a, **k):  # pragma: no cover - must not be reached
            raise AssertionError("must bail out before querying OSV")

        monkeypatch.setattr(dep_audit, "query_osv", _no_network)

    def test_empty_node_manifest_exits_2(self, tmp_path, monkeypatch, capsys):
        """The exact shape the jq failure produced: file exists, but empty."""
        self._write(tmp_path, "pillow==12.3.0\n", "", monkeypatch)
        assert dep_audit.main(["--no-generate"]) == 2
        assert "Node manifest(s) contain no pinned packages" in capsys.readouterr().out

    def test_empty_python_manifest_exits_2(self, tmp_path, monkeypatch, capsys):
        self._write(tmp_path, "", "nanoid@3.3.18\n", monkeypatch)
        assert dep_audit.main(["--no-generate"]) == 2
        assert (
            "Python manifest(s) contain no pinned packages" in capsys.readouterr().out
        )

    def test_both_populated_proceeds_to_the_audit(self, tmp_path, monkeypatch):
        """Sanity check the guard does not block the normal path."""
        self._write(tmp_path, "pillow==12.3.0\n", "nanoid@3.3.18\n", monkeypatch)
        # query_osv raises AssertionError only if we get PAST the guard, which is
        # what we want to prove here.
        with pytest.raises(AssertionError, match="must bail out"):
            dep_audit.main(["--no-generate"])


def _manifests(tmp_path, monkeypatch, py="pillow==12.3.0\n", node="nanoid@3.3.18\n"):
    """Point the gate at throwaway manifests, both populated."""
    p, n = tmp_path / "py.txt", tmp_path / "node.txt"
    p.write_text(py, encoding="utf-8")
    n.write_text(node, encoding="utf-8")
    monkeypatch.setattr(dep_audit, "PYTHON_MANIFEST", p)
    monkeypatch.setattr(dep_audit, "NODE_MANIFEST", n)
    return p, n


def _osv(monkeypatch, hits, details, allowlist=None):
    """Replace both OSV calls, so no test in this file touches the network.

    A live call would make the suite's result depend on the advisory database on
    the day it ran, which is the opposite of what a gate's own tests should assert.
    """
    monkeypatch.setattr(dep_audit, "query_osv", lambda pkgs: hits)
    monkeypatch.setattr(
        dep_audit, "_http_get_json", lambda url: details[url.rsplit("/", 1)[-1]]
    )
    monkeypatch.setattr(dep_audit, "load_allowlist", lambda: allowlist or {})


def _advisory(severity="HIGH", summary="a hole", fixed="9.9.9", name="pillow"):
    return {
        "id": "GHSA-test",
        "database_specific": {"severity": severity} if severity else {},
        "summary": summary,
        "affected": [
            {
                "package": {"name": name},
                "ranges": [{"events": [{"introduced": "0"}, {"fixed": fixed}]}],
            }
        ],
    }


@pytest.mark.unit
class TestTheGateDecision:
    """What exit code the audit produces, which is the only thing CI reads.

    Everything below is about the distinction the module docstring insists on: an
    audit that did not run must not look like an audit that passed. Exit 1 means
    "ran, found something"; exit 2 means "did not run"; exit 0 means "ran, clean".
    Collapsing 2 into 0 is the failure mode with no symptom.
    """

    def test_a_high_finding_exits_1_and_names_the_package_and_the_fix(
        self, tmp_path, monkeypatch, capsys
    ):
        _manifests(tmp_path, monkeypatch)
        _osv(
            monkeypatch,
            {"PyPI|pillow|12.3.0": ["GHSA-aaaa"]},
            {"GHSA-aaaa": _advisory("HIGH", fixed="12.4.0")},
        )
        assert dep_audit.main(["--no-generate"]) == 1
        out = capsys.readouterr().out
        assert "GATING" in out and "pillow@12.3.0" in out
        assert "12.4.0" in out, "the remedy has to be in the output to be actionable"

    def test_no_findings_exits_0(self, tmp_path, monkeypatch, capsys):
        _manifests(tmp_path, monkeypatch)
        _osv(monkeypatch, {}, {})
        assert dep_audit.main(["--no-generate"]) == 0
        assert "No dependency vulnerabilities" in capsys.readouterr().out

    def test_a_finding_below_the_threshold_is_reported_but_does_not_gate(
        self, tmp_path, monkeypatch, capsys
    ):
        """Informational, not invisible. A MODERATE advisory still has to be readable
        in the log, or nobody discovers it until it is upgraded to HIGH upstream."""
        _manifests(tmp_path, monkeypatch)
        _osv(
            monkeypatch,
            {"PyPI|pillow|12.3.0": ["GHSA-mod"]},
            {"GHSA-mod": _advisory("MODERATE")},
        )
        assert dep_audit.main(["--no-generate"]) == 0
        out = capsys.readouterr().out
        assert "BELOW THRESHOLD" in out and "GHSA-mod" in out

    def test_the_severity_flag_moves_the_threshold(self, tmp_path, monkeypatch, capsys):
        """The same advisory, gating or not depending only on --severity.

        Asserting one direction would pass against a hardcoded threshold; both
        directions on identical input is what pins the flag to the decision.
        """
        for severity, expected in (("HIGH", 0), ("MODERATE", 1)):
            _manifests(tmp_path, monkeypatch)
            _osv(
                monkeypatch,
                {"PyPI|pillow|12.3.0": ["GHSA-mod"]},
                {"GHSA-mod": _advisory("MODERATE")},
            )
            assert (
                dep_audit.main(["--no-generate", "--severity", severity]) == expected
            ), severity
            capsys.readouterr()

    def test_a_cvss_only_advisory_is_surfaced_but_does_not_gate(
        self, tmp_path, monkeypatch, capsys
    ):
        """The documented known limit, asserted so the docstring stays true.

        A record with a CVSS vector and no qualitative label ranks below the gate. That
        is a deliberate choice, not an oversight, and it is only defensible while the
        finding is still printed -- so both halves are checked.
        """
        _manifests(tmp_path, monkeypatch)
        advisory = {
            "id": "PYSEC-x",
            "severity": [{"score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"}],
            "summary": "cvss only",
            "affected": [],
        }
        _osv(monkeypatch, {"PyPI|pillow|12.3.0": ["PYSEC-x"]}, {"PYSEC-x": advisory})
        assert dep_audit.main(["--no-generate"]) == 0
        out = capsys.readouterr().out
        assert "UNKNOWN-CVSS" in out and "PYSEC-x" in out

    def test_an_advisory_with_no_published_fix_says_so_rather_than_printing_nothing(
        self, tmp_path, monkeypatch, capsys
    ):
        """A blank remedy reads as "no information"; the reason matters here.

        Some advisories have no `fixed` event because the fix shipped outside the
        registry, which means every version matches and there is nothing to bump to.
        """
        _manifests(tmp_path, monkeypatch)
        advisory = {
            "id": "GHSA-nofix",
            "database_specific": {"severity": "HIGH"},
            "summary": "abandoned package",
            "affected": [
                {
                    "package": {"name": "pillow"},
                    "ranges": [{"events": [{"introduced": "0"}]}],
                    "database_specific": {
                        "last_known_affected_version_range": "<= 12.3.0"
                    },
                }
            ],
        }
        _osv(
            monkeypatch,
            {"PyPI|pillow|12.3.0": ["GHSA-nofix"]},
            {"GHSA-nofix": advisory},
        )
        assert dep_audit.main(["--no-generate"]) == 1
        out = capsys.readouterr().out
        assert "no fix published" in out
        assert "last known affected range" in out and "<= 12.3.0" in out


@pytest.mark.unit
class TestAllowlistSuppressionEndToEnd:
    """The allowlist is the only way a HIGH finding can stop gating, so its effect on
    the exit code is asserted here rather than only at the lookup level."""

    def test_an_allowlisted_high_finding_does_not_gate_but_is_still_printed(
        self, tmp_path, monkeypatch, capsys
    ):
        """Suppressed is not hidden. A triaged finding stays visible with its reason,
        because the reason is what a later reader has to re-evaluate."""
        _manifests(tmp_path, monkeypatch)
        _osv(
            monkeypatch,
            {"PyPI|pillow|12.3.0": ["GHSA-aaaa"]},
            {"GHSA-aaaa": _advisory("HIGH")},
            allowlist={
                "GHSA-aaaa": {"id": "GHSA-aaaa", "reason": "not reachable here"}
            },
        )
        assert dep_audit.main(["--no-generate"]) == 0
        out = capsys.readouterr().out
        assert "ALLOWLISTED" in out and "not reachable here" in out

    def test_an_entry_scoped_to_another_package_does_not_suppress_this_one(
        self, tmp_path, monkeypatch, capsys
    ):
        """Scoping has to bite at the gate, not just in the lookup helper.

        An entry written for one package silently covering every package is how an
        allowlist stops being a triage record and becomes a blanket off-switch.
        """
        _manifests(tmp_path, monkeypatch)
        _osv(
            monkeypatch,
            {"PyPI|pillow|12.3.0": ["GHSA-aaaa"]},
            {"GHSA-aaaa": _advisory("HIGH")},
            allowlist={
                "GHSA-aaaa|somethingelse": {"id": "GHSA-aaaa", "reason": "other pkg"}
            },
        )
        assert dep_audit.main(["--no-generate"]) == 1
        assert "GATING" in capsys.readouterr().out

    def test_an_allowlist_entry_with_no_reason_is_reported_as_such(
        self, tmp_path, monkeypatch, capsys
    ):
        """It still suppresses -- refusing would break the gate on a data error -- but
        it says the justification is missing, which is what makes it fixable."""
        _manifests(tmp_path, monkeypatch)
        _osv(
            monkeypatch,
            {"PyPI|pillow|12.3.0": ["GHSA-aaaa"]},
            {"GHSA-aaaa": _advisory("HIGH")},
            allowlist={"GHSA-aaaa": {"id": "GHSA-aaaa"}},
        )
        assert dep_audit.main(["--no-generate"]) == 0
        assert "(no reason given)" in capsys.readouterr().out

    def test_a_missing_allowlist_file_is_an_empty_allowlist_not_a_crash(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(dep_audit, "ALLOWLIST", tmp_path / "absent.json")
        assert dep_audit.load_allowlist() == {}


@pytest.mark.unit
class TestAnAuditThatDidNotRunIsNotAPass:
    """Every route to exit 2. Each one is a case where the answer is unknown."""

    def test_an_absent_manifest_exits_2(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(dep_audit, "PYTHON_MANIFEST", tmp_path / "nope.txt")
        monkeypatch.setattr(dep_audit, "NODE_MANIFEST", tmp_path / "also-nope.txt")
        assert dep_audit.main(["--no-generate"]) == 2
        assert "manifest(s) not found" in capsys.readouterr().err

    def test_a_failing_manifest_generator_exits_2_and_shows_both_streams(
        self, tmp_path, monkeypatch, capsys
    ):
        """Its stdout AND stderr, both on stdout in order.

        Interleaving a captured stderr onto the real stderr scrambles the ordering in a
        CI log, which once buried the actual cause above the output it belonged to.
        """
        _manifests(tmp_path, monkeypatch)
        monkeypatch.setattr(dep_audit, "missing_tools", lambda: [])
        monkeypatch.setattr(
            dep_audit.subprocess,
            "run",
            lambda *a, **k: subprocess_result(3, "the stdout", "the stderr"),
        )
        assert dep_audit.main([]) == 2
        out = capsys.readouterr().out
        assert "the stdout" in out and "the stderr" in out
        assert out.index("the stdout") < out.index("the stderr")
        assert "exit 3" in out

    def test_the_generator_writes_where_the_audit_reads(
        self, tmp_path, monkeypatch, capsys
    ):
        """An inherited DEP_MANIFEST_DIR must not divert the fresh manifests.

        Otherwise the audit reads whatever an earlier run left in its own
        directory, which is not empty and so passes the empty-manifest guard.
        """
        _manifests(tmp_path, monkeypatch)
        monkeypatch.setattr(dep_audit, "missing_tools", lambda: [])
        monkeypatch.setenv("DEP_MANIFEST_DIR", str(tmp_path / "elsewhere"))
        seen = {}

        def fake_run(*a, **k):
            seen.update(k)
            return subprocess_result(3, "", "")

        monkeypatch.setattr(dep_audit.subprocess, "run", fake_run)
        assert dep_audit.main([]) == 2
        assert seen["env"]["DEP_MANIFEST_DIR"] == str(dep_audit.MANIFEST_DIR)

    def test_osv_being_unreachable_exits_2_rather_than_reporting_clean(
        self, tmp_path, monkeypatch, capsys
    ):
        """The most important single assertion in this file.

        A network failure that returned 0 would be indistinguishable from a clean
        audit, and every subsequent green build would mean nothing.
        """
        _manifests(tmp_path, monkeypatch)

        def boom(_pkgs):
            raise RuntimeError("OSV request failed after 3 attempts: timed out")

        monkeypatch.setattr(dep_audit, "query_osv", boom)
        assert dep_audit.main(["--no-generate"]) == 2
        err = capsys.readouterr().err
        assert "did not complete" in err and "false pass" in err

    def test_a_failure_fetching_severities_also_exits_2(
        self, tmp_path, monkeypatch, capsys
    ):
        """The second OSV call, not just the first.

        Package matching succeeding while severity lookup fails leaves every finding
        unclassified, so the threshold comparison would be meaningless -- but the
        earlier call having succeeded makes this the easier half to leave unguarded.
        """
        _manifests(tmp_path, monkeypatch)
        monkeypatch.setattr(
            dep_audit, "query_osv", lambda p: {"PyPI|pillow|12.3.0": ["GHSA-aaaa"]}
        )

        def boom(_url):
            raise RuntimeError("OSV request failed after 3 attempts: 503")

        monkeypatch.setattr(dep_audit, "_http_get_json", boom)
        assert dep_audit.main(["--no-generate"]) == 2
        assert "did not complete" in capsys.readouterr().err


@pytest.mark.unit
class TestHttpRetries:
    """The helpers retry, then raise -- they must not return a partial answer."""

    def test_a_get_retries_then_raises_runtime_error(self, monkeypatch):
        calls = {"n": 0}

        def fail(*a, **k):
            calls["n"] += 1
            raise urllib.error.URLError("nope")

        monkeypatch.setattr(dep_audit.urllib.request, "urlopen", fail)
        monkeypatch.setattr(dep_audit.time, "sleep", lambda s: None)
        with pytest.raises(RuntimeError, match="failed after 2 attempts"):
            dep_audit._http_get_json("https://example.invalid/x", retries=2)
        assert calls["n"] == 2

    def test_a_post_retries_then_raises_runtime_error(self, monkeypatch):
        calls = {"n": 0}

        def fail(*a, **k):
            calls["n"] += 1
            raise TimeoutError

        monkeypatch.setattr(dep_audit.urllib.request, "urlopen", fail)
        monkeypatch.setattr(dep_audit.time, "sleep", lambda s: None)
        with pytest.raises(RuntimeError, match="failed after 3 attempts"):
            dep_audit._http_post_json("https://example.invalid/x", {"queries": []})
        assert calls["n"] == 3

    def test_a_transient_failure_followed_by_success_returns_the_answer(
        self, monkeypatch
    ):
        """Retrying is only worth having if a later attempt is actually used."""
        state = {"n": 0}

        class _Resp:
            def read(self):
                return b'{"ok": true}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def sometimes(*a, **k):
            state["n"] += 1
            if state["n"] == 1:
                raise urllib.error.URLError("first one fails")
            return _Resp()

        monkeypatch.setattr(dep_audit.urllib.request, "urlopen", sometimes)
        monkeypatch.setattr(dep_audit.time, "sleep", lambda s: None)
        assert dep_audit._http_get_json("https://example.invalid/x") == {"ok": True}


@pytest.mark.unit
class TestBatching:
    """OSV's batch endpoint has limits, so packages are chunked."""

    def test_more_packages_than_the_batch_size_are_sent_in_several_requests(
        self, monkeypatch, capsys
    ):
        """A single oversized request is rejected by OSV, and the failure is a
        RuntimeError that exits 2 -- so the whole gate depends on this chunking."""
        monkeypatch.setattr(dep_audit, "BATCH_SIZE", 2)
        sent = []

        def fake_post(url, payload, retries=3):
            sent.append(len(payload["queries"]))
            return {"results": [{} for _ in payload["queries"]]}

        monkeypatch.setattr(dep_audit, "_http_post_json", fake_post)
        pkgs = [("PyPI", f"p{i}", "1.0") for i in range(5)]
        dep_audit.query_osv(pkgs)
        capsys.readouterr()
        assert sent == [2, 2, 1]

    def test_every_packages_hits_are_keyed_by_ecosystem_name_and_version(
        self, monkeypatch, capsys
    ):
        """The key is what the allowlist's package scoping and the report both use.

        `zip` pairs each result with its query by position, so a chunking change that
        broke the ordering would attribute one package's advisories to another.
        """
        monkeypatch.setattr(dep_audit, "BATCH_SIZE", 2)

        def fake_post(url, payload, retries=3):
            return {
                "results": [
                    {"vulns": [{"id": f"GHSA-{q['package']['name']}"}]}
                    for q in payload["queries"]
                ]
            }

        monkeypatch.setattr(dep_audit, "_http_post_json", fake_post)
        pkgs = [("PyPI", "alpha", "1.0"), ("npm", "beta", "2.0")]
        hits = dep_audit.query_osv(pkgs)
        capsys.readouterr()
        assert hits == {
            "PyPI|alpha|1.0": ["GHSA-alpha"],
            "npm|beta|2.0": ["GHSA-beta"],
        }

    def test_a_package_with_no_advisories_is_absent_rather_than_an_empty_list(
        self, monkeypatch, capsys
    ):
        """Downstream iterates `hits.items()`, so an empty entry would print a package
        heading with no findings under it."""

        monkeypatch.setattr(
            dep_audit, "_http_post_json", lambda u, p, retries=3: {"results": [None]}
        )
        hits = dep_audit.query_osv([("PyPI", "clean", "1.0")])
        capsys.readouterr()
        assert hits == {}


@pytest.mark.unit
class TestTheJsonReport:
    def test_the_json_report_carries_all_three_buckets_and_the_threshold(
        self, tmp_path, monkeypatch, capsys
    ):
        """The machine-readable output has to agree with the printed one.

        A report that omitted `allowlisted` would make a suppressed finding look
        absent to anything consuming the JSON rather than the log.
        """
        _manifests(tmp_path, monkeypatch)
        _osv(
            monkeypatch,
            {"PyPI|pillow|12.3.0": ["GHSA-high", "GHSA-mod", "GHSA-ok"]},
            {
                "GHSA-high": _advisory("HIGH"),
                "GHSA-mod": _advisory("MODERATE"),
                "GHSA-ok": _advisory("HIGH"),
            },
            allowlist={"GHSA-ok": {"id": "GHSA-ok", "reason": "triaged"}},
        )
        out = tmp_path / "report.json"
        assert dep_audit.main(["--no-generate", "--json", str(out)]) == 1
        capsys.readouterr()
        report = json.loads(out.read_text())
        assert report["severity_threshold"] == "HIGH"
        assert [f["id"] for f in report["gating"]] == ["GHSA-high"]
        assert [f["id"] for f in report["allowlisted"]] == ["GHSA-ok"]
        assert [f["id"] for f in report["below_threshold"]] == ["GHSA-mod"]
        assert report["packages_audited"] == 2


def _unreviewed(summary, ghsa="GHSA-unmp", cve="CVE-2026-0001", severity="high"):
    """An unreviewed advisory as GitHub returns it: no affected packages at all."""
    return {
        "ghsa_id": ghsa,
        "cve_id": cve,
        "severity": severity,
        "summary": summary,
        "vulnerabilities": [],
    }


MAMMOTH = [("npm", "mammoth", "1.12.0")]


@pytest.mark.unit
class TestStaleAllowlistEntries:
    """An allowlist entry that suppressed nothing fails the run.

    Its advisory was withdrawn or the package moved past it, and leaving it in
    place approves the same id in advance the day it comes back. Entries in that
    state sat on develop unnoticed before this check existed.
    """

    def test_an_entry_that_matched_nothing_exits_1_and_is_named(
        self, tmp_path, monkeypatch, capsys
    ):
        _manifests(tmp_path, monkeypatch)
        _osv(
            monkeypatch,
            {},
            {},
            allowlist={"GHSA-gone": {"id": "GHSA-gone", "reason": "was triaged"}},
        )
        assert dep_audit.main(["--no-generate"]) == 1
        out = capsys.readouterr().out
        assert "matched no finding" in out and "GHSA-gone" in out

    def test_an_entry_that_suppressed_a_finding_is_not_stale(
        self, tmp_path, monkeypatch, capsys
    ):
        _manifests(tmp_path, monkeypatch)
        _osv(
            monkeypatch,
            {"PyPI|pillow|12.3.0": ["GHSA-aaaa"]},
            {"GHSA-aaaa": _advisory("HIGH")},
            allowlist={
                "GHSA-aaaa|pillow": {
                    "id": "GHSA-aaaa",
                    "package": "pillow",
                    "reason": "not reachable",
                }
            },
        )
        assert dep_audit.main(["--no-generate"]) == 0
        assert "matched no finding" not in capsys.readouterr().out

    def test_an_entry_scoped_to_a_package_is_stale_when_only_another_package_hits(
        self, tmp_path, monkeypatch, capsys
    ):
        """The advisory id appearing somewhere is not enough: the scoped key is what
        has to match, or a package-scoped entry outlives its package."""
        _manifests(tmp_path, monkeypatch)
        _osv(
            monkeypatch,
            {"PyPI|pillow|12.3.0": ["GHSA-aaaa"]},
            {"GHSA-aaaa": _advisory("LOW")},
            allowlist={
                "GHSA-aaaa|removed-pkg": {
                    "id": "GHSA-aaaa",
                    "package": "removed-pkg",
                    "reason": "x",
                }
            },
        )
        assert dep_audit.main(["--no-generate"]) == 1
        assert "GHSA-aaaa|removed-pkg" in capsys.readouterr().out

    def test_the_stale_block_is_headed_gating_so_the_ci_summary_keeps_it(
        self, tmp_path, monkeypatch, capsys
    ):
        """The GitLab job summary keeps lines from the first header starting with
        GATING up to ALLOWLISTED; a stale-only failure must not summarise as empty."""
        _manifests(tmp_path, monkeypatch)
        _osv(monkeypatch, {}, {}, allowlist={"GHSA-gone": {"id": "GHSA-gone"}})
        dep_audit.main(["--no-generate"])
        lines = capsys.readouterr().out.splitlines()
        header = next(i for i, ln in enumerate(lines) if "matched no finding" in ln)
        assert lines[header].startswith("GATING")
        assert any("GHSA-gone" in ln for ln in lines[header:])

    def test_the_json_report_lists_stale_entries(self, tmp_path, monkeypatch, capsys):
        _manifests(tmp_path, monkeypatch)
        _osv(monkeypatch, {}, {}, allowlist={"GHSA-gone": {"id": "GHSA-gone"}})
        out = tmp_path / "r.json"
        dep_audit.main(["--no-generate", "--json", str(out)])
        capsys.readouterr()
        assert [e["key"] for e in json.loads(out.read_text())["stale_allowlist"]] == [
            "GHSA-gone"
        ]


@pytest.mark.unit
class TestMatchUnmapped:
    """The summary forms are the real ones from the advisories that prompted this."""

    def test_the_aka_form_with_a_before_bound(self):
        found, _ = dep_audit.match_unmapped(
            [
                _unreviewed(
                    "mammoth (aka mammoth.js) before 1.12.2 is vulnerable to "
                    "prototype pollution when reading the styles"
                )
            ],
            MAMMOTH,
        )
        assert [(f["package"], f["version"]) for f in found] == [("mammoth", "1.12.0")]
        assert found[0]["match"] == "in the stated range"

    def test_the_dot_js_form_with_a_lower_and_upper_bound(self):
        found, _ = dep_audit.match_unmapped(
            [_unreviewed("Mammoth.js 1.3.0 before 1.12.3 contains a ReDoS")], MAMMOTH
        )
        assert len(found) == 1

    def test_a_through_bound_is_inclusive(self):
        pkgs = [("npm", "http-cache-semantics", "4.2.0")]
        adv = [_unreviewed("http-cache-semantics through 4.2.0 contains a flaw")]
        assert len(dep_audit.match_unmapped(adv, pkgs)[0]) == 1
        pkgs = [("npm", "http-cache-semantics", "4.3.0")]
        found, not_affected = dep_audit.match_unmapped(adv, pkgs)
        assert found == [] and not_affected == 1

    def test_a_before_bound_is_exclusive(self):
        adv = [_unreviewed("DOMPurify before 3.4.16 contains a cross-site scripting")]
        pkgs = [("npm", "dompurify", "3.4.16")]
        found, not_affected = dep_audit.match_unmapped(adv, pkgs)
        assert found == [] and not_affected == 1
        assert (
            len(dep_audit.match_unmapped(adv, [("npm", "dompurify", "3.4.15")])[0]) == 1
        )

    def test_a_version_below_the_lower_bound_is_not_affected(self):
        adv = [_unreviewed("DOMPurify from 3.4.13 before 3.4.16 contains a flaw")]
        found, not_affected = dep_audit.match_unmapped(
            adv, [("npm", "dompurify", "3.4.12")]
        )
        assert found == [] and not_affected == 1

    def test_a_package_named_mid_sentence_does_not_match(self):
        """Generic names are the noise source: anchoring on the start is the rule."""
        adv = [
            _unreviewed(
                "Don't Starve Together through build 747465 contains a memory flaw"
            ),
            # The first place an unanchored search could match is "requests
            # before 2.40" itself, so this is the case that pins the anchor.
            _unreviewed("A flaw in requests before 2.40 lets a proxy read headers"),
        ]
        pkgs = [("npm", "build", "0.1.4"), ("PyPI", "requests", "2.32.0")]
        assert dep_audit.match_unmapped(adv, pkgs) == ([], 0)

    def test_a_mapped_advisory_is_left_to_osv(self):
        adv = _unreviewed("mammoth before 1.12.2 is vulnerable")
        adv["vulnerabilities"] = [{"package": {"name": "mammoth"}}]
        assert dep_audit.match_unmapped([adv], MAMMOTH) == ([], 0)

    def test_an_advisory_osv_already_reported_is_not_repeated(self):
        adv = [_unreviewed("mammoth before 1.12.2 is vulnerable", cve="CVE-2026-9")]
        assert dep_audit.match_unmapped(adv, MAMMOTH, {"CVE-2026-9"}) == ([], 0)

    def test_an_unreadable_pinned_version_is_reported_for_a_human(self):
        found, _ = dep_audit.match_unmapped(
            [_unreviewed("h3 versions before 2.0.1 contain an open redirect")],
            [("npm", "h3", "2.0.0-rc.3")],
        )
        assert len(found) == 1 and "by hand" in found[0]["match"]

    def test_names_match_case_insensitively(self):
        found, _ = dep_audit.match_unmapped(
            [_unreviewed("GitPython before 3.2.0 contains a flaw")],
            [("PyPI", "gitpython", "3.1.0")],
        )
        assert len(found) == 1


@pytest.mark.unit
class TestUnmappedInTheGate:
    """The unmapped pass is a review list: it must never change the exit code."""

    def test_a_high_unmapped_finding_is_printed_but_exits_0(
        self, tmp_path, monkeypatch, capsys
    ):
        _manifests(tmp_path, monkeypatch, node="mammoth@1.12.0\n")
        _osv(monkeypatch, {}, {})
        monkeypatch.setattr(
            dep_audit,
            "fetch_unreviewed",
            lambda token: ([_unreviewed("mammoth before 1.12.2 is vulnerable")], []),
        )
        assert dep_audit.main(["--no-generate"]) == 0
        out = capsys.readouterr().out
        assert "UNMAPPED ADVISORIES" in out and "npm:mammoth@1.12.0" in out

    def test_no_token_says_the_pass_was_skipped(self, tmp_path, monkeypatch, capsys):
        _manifests(tmp_path, monkeypatch)
        _osv(monkeypatch, {}, {})
        monkeypatch.setattr(dep_audit, "github_token", lambda: None)
        assert dep_audit.main(["--no-generate"]) == 0
        assert "UNMAPPED ADVISORIES — not checked: no GitHub token" in (
            capsys.readouterr().out
        )

    def test_a_github_failure_says_the_pass_was_skipped(
        self, tmp_path, monkeypatch, capsys
    ):
        _manifests(tmp_path, monkeypatch)
        _osv(monkeypatch, {}, {})

        def boom(token):
            raise RuntimeError("GitHub advisory request failed after 3 attempts")

        monkeypatch.setattr(dep_audit, "fetch_unreviewed", boom)
        assert dep_audit.main(["--no-generate"]) == 0
        assert "not checked: RuntimeError: GitHub advisory request failed" in (
            capsys.readouterr().out
        )

    def test_any_exception_in_the_pass_costs_the_report_not_the_exit_code(
        self, tmp_path, monkeypatch, capsys
    ):
        """A malformed advisory must not turn a review list into a red gate."""
        _manifests(tmp_path, monkeypatch, node="mammoth@1.12.0\n")
        _osv(monkeypatch, {}, {})
        monkeypatch.setattr(
            dep_audit, "fetch_unreviewed", lambda token: (["not-a-dict"], [])
        )
        assert dep_audit.main(["--no-generate"]) == 0
        assert "not checked: AttributeError" in capsys.readouterr().out

    def test_no_unmapped_flag_does_not_call_github(self, tmp_path, monkeypatch, capsys):
        _manifests(tmp_path, monkeypatch)
        _osv(monkeypatch, {}, {})

        def boom(token):
            raise AssertionError("fetch_unreviewed must not run under --no-unmapped")

        monkeypatch.setattr(dep_audit, "fetch_unreviewed", boom)
        assert dep_audit.main(["--no-generate", "--no-unmapped"]) == 0
        assert "not checked: --no-unmapped" in capsys.readouterr().out


@pytest.mark.unit
class TestFetchUnreviewed:
    def test_every_day_is_requested_and_every_page_followed(self, monkeypatch):
        monkeypatch.undo()  # drop the autouse stub so the real function runs
        calls = []

        def fake_page(url, token):
            calls.append(url)
            if "after=" in url:
                return [{"ghsa_id": url[-10:] + "-p2"}], ""
            return [{"ghsa_id": url[-10:]}], url + "&after=x"

        monkeypatch.setattr(dep_audit, "_ghsa_page", fake_page)
        import datetime as dt

        got, unread = dep_audit.fetch_unreviewed(
            "t", days=3, today=dt.date(2026, 10, 30)
        )
        assert len(got) == 6 and len(calls) == 6 and unread == []
        firsts = sorted(u for u in calls if "after=" not in u)
        assert [u.split("published=")[1][:10] for u in firsts] == [
            "2026-10-28",
            "2026-10-29",
            "2026-10-30",
        ]
        assert all("type=unreviewed" in u for u in calls)


@pytest.mark.unit
class TestGithubToken:
    def test_the_environment_wins(self, monkeypatch):
        monkeypatch.undo()  # drop the autouse stub so the real function runs
        monkeypatch.setenv("GITHUB_TOKEN", "from-env")
        assert dep_audit.github_token() == "from-env"

    def test_none_without_env_or_gh(self, monkeypatch):
        monkeypatch.undo()
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.setattr(dep_audit.shutil, "which", lambda t: None)
        assert dep_audit.github_token() is None


class _Resp:
    """A minimal ``urlopen`` response: a body and a ``Link`` header."""

    def __init__(self, body, link=""):
        self._body, self.headers = json.dumps(body).encode(), {"Link": link}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


FIRST = dep_audit.GHSA_URL + "?type=unreviewed&published=2026-10-30&per_page=100"


@pytest.mark.unit
class TestGhsaPage:
    @pytest.fixture(autouse=True)
    def _no_sleep(self, monkeypatch):
        monkeypatch.setattr(dep_audit.time, "sleep", lambda s: None)

    def test_returns_the_page_the_next_link_and_sends_the_token(self, monkeypatch):
        seen = {}
        nxt = dep_audit.GHSA_URL + "?after=abc"

        def fake_open(req, timeout):
            seen["auth"] = req.get_header("Authorization")
            return _Resp([{"ghsa_id": "G"}], f'<{nxt}>; rel="next"')

        monkeypatch.setattr(dep_audit.urllib.request, "urlopen", fake_open)
        assert dep_audit._ghsa_page(FIRST, "tok") == ([{"ghsa_id": "G"}], nxt)
        assert seen["auth"] == "Bearer tok"

    def test_the_last_page_has_no_next_link(self, monkeypatch):
        monkeypatch.setattr(
            dep_audit.urllib.request, "urlopen", lambda req, timeout: _Resp([])
        )
        assert dep_audit._ghsa_page(FIRST, "tok") == ([], "")

    def test_the_token_is_never_sent_to_another_host(self, monkeypatch):
        """The next-page URL is server-supplied, so it is checked before use."""

        def boom(req, timeout):
            raise AssertionError("must not open a foreign URL")

        monkeypatch.setattr(dep_audit.urllib.request, "urlopen", boom)
        for url in (
            "https://evil.example/advisories?x",
            "https://api.github.com.evil.example/advisories?x",
            "http://api.github.com/advisories?x",
        ):
            with pytest.raises(RuntimeError, match="refusing to send"):
                dep_audit._ghsa_page(url, "tok")

    def test_a_body_that_is_not_a_list_is_an_error(self, monkeypatch):
        monkeypatch.setattr(
            dep_audit.urllib.request,
            "urlopen",
            lambda req, timeout: _Resp({"message": "Bad credentials"}),
        )
        with pytest.raises(RuntimeError, match="returned a dict"):
            dep_audit._ghsa_page(FIRST, "tok")

    def test_a_truncated_read_is_retried_then_raised(self, monkeypatch):
        import http.client

        calls = []

        def short(req, timeout):
            calls.append(1)
            raise http.client.IncompleteRead(b"")

        monkeypatch.setattr(dep_audit.urllib.request, "urlopen", short)
        with pytest.raises(RuntimeError, match="after 3 attempts"):
            dep_audit._ghsa_page(FIRST, "tok")
        assert len(calls) == 3


@pytest.mark.unit
class TestGithubTokenFromGh:
    def test_falls_back_to_gh_auth_token(self, monkeypatch):
        monkeypatch.undo()
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.setattr(dep_audit.shutil, "which", lambda t: "/usr/bin/gh")
        monkeypatch.setattr(
            dep_audit.subprocess,
            "run",
            lambda *a, **k: subprocess.CompletedProcess(a, 0, "gh-tok\n", ""),
        )
        assert dep_audit.github_token() == "gh-tok"

    def test_a_gh_with_no_login_gives_none(self, monkeypatch):
        monkeypatch.undo()
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.setattr(dep_audit.shutil, "which", lambda t: "/usr/bin/gh")
        monkeypatch.setattr(
            dep_audit.subprocess,
            "run",
            lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "not logged in"),
        )
        assert dep_audit.github_token() is None


@pytest.mark.unit
class TestUnmappedPassResilience:
    def test_one_unreadable_day_costs_that_day_not_the_pass(self, monkeypatch):
        monkeypatch.undo()
        import datetime as dt

        def page(url, token):
            if "2026-10-29" in url:
                raise RuntimeError("rate limited")
            return [{"ghsa_id": url[-30:]}], ""

        monkeypatch.setattr(dep_audit, "_ghsa_page", page)
        got, unread = dep_audit.fetch_unreviewed(
            "t", days=3, today=dt.date(2026, 10, 30)
        )
        assert len(got) == 2 and unread == ["2026-10-29"]

    def test_an_unexpected_error_on_one_day_costs_only_that_day(self, monkeypatch):
        """A reset connection is neither a URLError nor an HTTPException."""
        monkeypatch.undo()
        import datetime as dt

        def page(url, token):
            if "2026-10-29" in url:
                raise ConnectionResetError("peer reset")
            return [{"ghsa_id": url[-30:]}], ""

        monkeypatch.setattr(dep_audit, "_ghsa_page", page)
        got, unread = dep_audit.fetch_unreviewed(
            "t", days=3, today=dt.date(2026, 10, 30)
        )
        assert len(got) == 2 and unread == ["2026-10-29"]

    def test_unread_days_are_printed(self, tmp_path, monkeypatch, capsys):
        _manifests(tmp_path, monkeypatch)
        _osv(monkeypatch, {}, {})
        monkeypatch.setattr(
            dep_audit, "fetch_unreviewed", lambda token: ([], ["2026-10-29"])
        )
        assert dep_audit.main(["--no-generate"]) == 0
        assert "could not be read and are not covered: 2026-10-29" in (
            capsys.readouterr().out
        )

    def test_retry_after_is_honoured_and_capped(self):
        import email.message
        import urllib.error

        def err(code, after):
            h = email.message.Message()
            if after is not None:
                h["Retry-After"] = after
            return urllib.error.HTTPError("u", code, "x", h, None)

        assert dep_audit._retry_delay(err(429, "7"), 0) == 7.0
        assert dep_audit._retry_delay(err(403, "900"), 0) == 60.0
        assert dep_audit._retry_delay(err(403, None), 0) == 30.0
        assert dep_audit._retry_delay(err(403, "soon"), 0) == 30.0
        assert dep_audit._retry_delay(err(500, "7"), 1) == 4.0
        assert dep_audit._retry_delay(TimeoutError(), 0) == 2.0

    def test_python_names_match_after_pep503_normalisation(self):
        found, _ = dep_audit.match_unmapped(
            [_unreviewed("pillow_heif before 1.2.0 contains a flaw")],
            [("PyPI", "pillow-heif", "1.1.0")],
        )
        assert len(found) == 1


@pytest.mark.unit
class TestDotJsNamesAndTheBudget:
    def test_a_package_pinned_with_dot_js_in_its_name_matches(self):
        """The pattern strips ".js", so "chart.js" must be looked up with it too."""
        found, _ = dep_audit.match_unmapped(
            [_unreviewed("Chart.js before 4.5.0 contains a prototype pollution")],
            [("npm", "chart.js", "4.4.1")],
        )
        assert [f["package"] for f in found] == ["chart.js"]

    def test_a_package_pinned_without_dot_js_still_matches_the_dot_js_spelling(self):
        found, _ = dep_audit.match_unmapped(
            [_unreviewed("Mammoth.js before 1.12.2 is vulnerable")], MAMMOTH
        )
        assert [f["package"] for f in found] == ["mammoth"]

    def test_days_past_the_budget_are_listed_as_unread(self, monkeypatch):
        monkeypatch.undo()
        import datetime as dt

        monkeypatch.setattr(dep_audit, "UNMAPPED_BUDGET_SECONDS", -1)
        monkeypatch.setattr(
            dep_audit,
            "_ghsa_page",
            lambda url, token: pytest.fail("no request once the budget is spent"),
        )
        got, unread = dep_audit.fetch_unreviewed(
            "t", days=2, today=dt.date(2026, 10, 30)
        )
        assert got == [] and unread == ["2026-10-29", "2026-10-30"]


@pytest.mark.unit
class TestNpmNamesInTheUnmappedMatch:
    def test_a_dotted_npm_name_does_not_match_its_dashed_neighbour(self):
        found, _ = dep_audit.match_unmapped(
            [_unreviewed("decimal-js before 2.0.0 contains a flaw")],
            [("npm", "decimal.js", "1.0.0")],
        )
        assert found == []


@pytest.mark.unit
class TestUnmappedAllowlist:
    """An unmapped advisory is triaged with an entry marked ``"unmapped": true``.

    Without the marker there was no way to record that an unmapped advisory had
    been reviewed: an entry for one matched no OSV finding and failed as stale, so
    every reviewed advisory stayed on the review list beside the new ones.
    """

    ADV = "domutils 2.8.0 before 4.1.0 contains a memory exhaustion flaw"
    NODE = "domutils@3.2.2\n"

    def _entry(self, **extra):
        return {
            "GHSA-unmp|domutils": {
                "id": "GHSA-unmp",
                "package": "domutils",
                "unmapped": True,
                "reason": "build-time only, over the repository's own files",
                **extra,
            }
        }

    def _run(self, tmp_path, monkeypatch, allowlist, advisories, by_id=None, args=()):
        _manifests(tmp_path, monkeypatch, node=self.NODE)
        _osv(monkeypatch, {}, {}, allowlist=allowlist)
        monkeypatch.setattr(
            dep_audit, "fetch_unreviewed", lambda token: (advisories, [])
        )
        asked = []

        def by_id_stub(token, ids):
            asked.extend(sorted(ids))
            return by_id if by_id is not None else ([], [])

        monkeypatch.setattr(dep_audit, "fetch_unreviewed_by_id", by_id_stub)
        out = tmp_path / "r.json"
        rc = dep_audit.main(["--no-generate", "--json", str(out), *args])
        return rc, json.loads(out.read_text()), asked

    def test_a_marked_entry_moves_the_advisory_off_the_review_list(
        self, tmp_path, monkeypatch, capsys
    ):
        rc, report, _ = self._run(
            tmp_path, monkeypatch, self._entry(), [_unreviewed(self.ADV)]
        )
        assert rc == 0
        assert report["unmapped"]["findings"] == []
        assert [f["id"] for f in report["unmapped"]["allowlisted"]] == ["GHSA-unmp"]
        assert report["stale_allowlist"] == []
        out = capsys.readouterr().out
        assert "UNMAPPED ADVISORIES — allowlisted (1)" in out
        assert "build-time only" in out

    def test_an_unmarked_entry_does_not_suppress_an_unmapped_advisory(
        self, tmp_path, monkeypatch, capsys
    ):
        """It would read as stale on every run that skips the pass, so it must
        not match on the runs that do either; the stale hint names the marker."""
        entry = self._entry()
        del entry["GHSA-unmp|domutils"]["unmapped"]
        rc, report, _ = self._run(tmp_path, monkeypatch, entry, [_unreviewed(self.ADV)])
        assert rc == 1
        assert [f["id"] for f in report["unmapped"]["findings"]] == ["GHSA-unmp"]
        assert [e["key"] for e in report["stale_allowlist"]] == ["GHSA-unmp|domutils"]
        assert '"unmapped": true' in capsys.readouterr().out

    def test_a_marked_entry_is_stale_once_the_advisory_excludes_the_pin(
        self, tmp_path, monkeypatch, capsys
    ):
        """The package moved past the stated range: the triage has nothing left
        to cover, and keeping it would pre-approve the id."""
        monkeypatch.setattr(self, "NODE", "domutils@4.1.2\n")
        rc, report, _ = self._run(
            tmp_path, monkeypatch, self._entry(), [_unreviewed(self.ADV)]
        )
        assert rc == 1
        assert [e["key"] for e in report["stale_allowlist"]] == ["GHSA-unmp|domutils"]

    def test_an_advisory_older_than_the_window_is_read_by_id(
        self, tmp_path, monkeypatch, capsys
    ):
        """Day 61 changes nothing about the advisory, so it must not make the
        entry stale."""
        rc, report, asked = self._run(
            tmp_path,
            monkeypatch,
            self._entry(),
            [],
            by_id=([_unreviewed(self.ADV)], []),
        )
        assert asked == ["GHSA-unmp"]
        assert rc == 0 and report["stale_allowlist"] == []
        assert [f["id"] for f in report["unmapped"]["allowlisted"]] == ["GHSA-unmp"]

    def test_an_advisory_read_in_the_window_is_not_fetched_again(
        self, tmp_path, monkeypatch, capsys
    ):
        _, _, asked = self._run(
            tmp_path, monkeypatch, self._entry(), [_unreviewed(self.ADV)]
        )
        assert asked == []

    def test_an_id_that_could_not_be_read_is_unchecked_not_stale(
        self, tmp_path, monkeypatch, capsys
    ):
        rc, report, _ = self._run(
            tmp_path, monkeypatch, self._entry(), [], by_id=([], ["GHSA-unmp"])
        )
        assert rc == 0
        assert report["stale_allowlist"] == []
        assert report["unchecked_allowlist"] == ["GHSA-unmp|domutils"]

    def test_an_id_read_and_absent_is_stale(self, tmp_path, monkeypatch, capsys):
        """Withdrawn, or reviewed without OSV reporting this pin."""
        rc, report, _ = self._run(
            tmp_path, monkeypatch, self._entry(), [], by_id=([], [])
        )
        assert rc == 1
        assert [e["key"] for e in report["stale_allowlist"]] == ["GHSA-unmp|domutils"]

    def test_skipping_the_pass_leaves_a_marked_entry_unchecked(
        self, tmp_path, monkeypatch, capsys
    ):
        """GitHub's dep_audit workflow passes --no-unmapped; it must stay green."""
        rc, report, asked = self._run(
            tmp_path, monkeypatch, self._entry(), [], args=("--no-unmapped",)
        )
        assert rc == 0 and asked == []
        assert report["stale_allowlist"] == []
        assert report["unchecked_allowlist"] == ["GHSA-unmp|domutils"]
        assert "ALLOWLIST ENTRIES NOT CHECKED" in capsys.readouterr().out

    def test_an_unmarked_entry_is_still_stale_when_the_pass_is_skipped(
        self, tmp_path, monkeypatch, capsys
    ):
        """The not-checked state is for marked entries only."""
        entry = self._entry()
        del entry["GHSA-unmp|domutils"]["unmapped"]
        rc, report, _ = self._run(
            tmp_path, monkeypatch, entry, [], args=("--no-unmapped",)
        )
        assert rc == 1 and report["unchecked_allowlist"] == []

    def test_an_expired_entry_puts_the_advisory_back_on_the_review_list(
        self, tmp_path, monkeypatch, capsys
    ):
        import datetime as dt

        monkeypatch.setattr(dep_audit, "today", lambda: dt.date(2026, 12, 20))
        rc, report, _ = self._run(
            tmp_path,
            monkeypatch,
            self._entry(expires="2026-12-15"),
            [_unreviewed(self.ADV)],
        )
        assert rc == 0 and report["stale_allowlist"] == []
        rows = report["unmapped"]["findings"]
        assert [r["allowlist_expired"] for r in rows] == ["2026-12-15"]
        assert report["unmapped"]["allowlisted"] == []
        assert "EXPIRED on 2026-12-15" in capsys.readouterr().out

    def test_the_entry_keeps_suppressing_once_osv_maps_the_advisory(
        self, tmp_path, monkeypatch, capsys
    ):
        """The day GitHub reviews it, OSV reports it; the triage carries over
        instead of the nightly run turning red on an advisory already judged."""
        _manifests(tmp_path, monkeypatch, node=self.NODE)
        _osv(
            monkeypatch,
            {"npm|domutils|3.2.2": ["GHSA-unmp"]},
            {"GHSA-unmp": _advisory("HIGH", name="domutils", fixed="4.1.0")},
            allowlist=self._entry(),
        )
        assert dep_audit.main(["--no-generate"]) == 0
        assert "matched no finding" not in capsys.readouterr().out


@pytest.mark.unit
class TestFetchUnreviewedById:
    def test_each_id_is_requested_and_only_that_id_kept(self, monkeypatch):
        monkeypatch.undo()
        calls = []

        def page(url, token):
            calls.append(url)
            if "GHSA-bad" in url:
                raise RuntimeError("rate limited")
            return [{"ghsa_id": "GHSA-good"}, {"ghsa_id": "GHSA-other"}], ""

        monkeypatch.setattr(dep_audit, "_ghsa_page", page)
        got, unread = dep_audit.fetch_unreviewed_by_id("t", ["GHSA-good", "GHSA-bad"])
        assert [a["ghsa_id"] for a in got] == ["GHSA-good"]
        assert unread == ["GHSA-bad"]
        assert all(
            u.startswith(dep_audit.GHSA_URL + "?") and "type=unreviewed" in u
            for u in calls
        )
        assert any("ghsa_id=GHSA-good" in u for u in calls)


@pytest.mark.unit
class TestAllowlistExpiry:
    """An entry with ``expires`` is a holding position: it suppresses until that
    date and gates the day after, so the follow-up it records cannot be lost."""

    ENTRY = {"id": "GHSA-aaaa", "reason": "fix too new to install", "expires": ""}

    def _run(self, tmp_path, monkeypatch, expires, on, severity="HIGH"):
        _manifests(tmp_path, monkeypatch)
        _osv(
            monkeypatch,
            {"PyPI|pillow|12.3.0": ["GHSA-aaaa"]},
            {"GHSA-aaaa": _advisory(severity)},
            allowlist={"GHSA-aaaa": {**self.ENTRY, "expires": expires}},
        )
        monkeypatch.setattr(dep_audit, "today", lambda: on)
        return dep_audit.main(["--no-generate"])

    def test_it_suppresses_through_its_date(self, tmp_path, monkeypatch, capsys):
        import datetime as dt

        assert self._run(tmp_path, monkeypatch, "2026-12-06", dt.date(2026, 12, 6)) == 0
        out = capsys.readouterr().out
        assert "ALLOWLISTED" in out and "EXPIRING" in out and "2026-12-06" in out

    def test_it_gates_the_day_after(self, tmp_path, monkeypatch, capsys):
        import datetime as dt

        assert self._run(tmp_path, monkeypatch, "2026-12-06", dt.date(2026, 12, 7)) == 1
        out = capsys.readouterr().out
        assert "GATING" in out and "EXPIRED on 2026-12-06" in out
        assert "fix too new to install" in out
        assert "stale allowlist" in out and "0 stale allowlist" in out

    def test_an_expired_entry_below_the_threshold_does_not_gate(
        self, tmp_path, monkeypatch, capsys
    ):
        import datetime as dt

        rc = self._run(
            tmp_path, monkeypatch, "2026-12-06", dt.date(2026, 12, 9), "MODERATE"
        )
        assert rc == 0
        assert "BELOW THRESHOLD" in capsys.readouterr().out

    def test_a_distant_expiry_is_not_listed_as_expiring(
        self, tmp_path, monkeypatch, capsys
    ):
        import datetime as dt

        assert self._run(tmp_path, monkeypatch, "2027-01-31", dt.date(2026, 12, 4)) == 0
        assert "EXPIRING" not in capsys.readouterr().out

    def test_a_malformed_date_means_the_audit_did_not_run(
        self, tmp_path, monkeypatch, capsys
    ):
        import datetime as dt

        assert self._run(tmp_path, monkeypatch, "Dec 6", dt.date(2026, 12, 4)) == 2
        assert "not YYYY-MM-DD" in capsys.readouterr().err

    def test_the_json_report_lists_the_expiring_entries(self, tmp_path, monkeypatch):
        import datetime as dt

        out = tmp_path / "r.json"
        _manifests(tmp_path, monkeypatch)
        _osv(
            monkeypatch,
            {"PyPI|pillow|12.3.0": ["GHSA-aaaa"]},
            {"GHSA-aaaa": _advisory("HIGH")},
            allowlist={"GHSA-aaaa": {**self.ENTRY, "expires": "2026-12-08"}},
        )
        monkeypatch.setattr(dep_audit, "today", lambda: dt.date(2026, 12, 6))
        assert dep_audit.main(["--no-generate", "--json", str(out)]) == 0
        rows = json.loads(out.read_text())["expiring_allowlist"]
        assert [(r["key"], r["expires"]) for r in rows] == [("GHSA-aaaa", "2026-12-08")]

    def test_every_ash_twin_carries_the_same_expiry(self):
        import yaml

        ash = yaml.safe_load(
            (dep_audit.REPO_ROOT / ".ash" / ".ash.yaml").read_text(encoding="utf-8")
        )
        # Compared both ways, and as strings: an unquoted YAML date loads as a
        # date, and a bare mismatch should still name the advisory and both sides.
        ash_side = {
            (s["rule_id"], str(s["expiration"]))
            for s in ash["global_settings"]["suppressions"]
            if str(s.get("rule_id", "")).startswith(("GHSA-", "CVE-", "PYSEC-"))
            and s.get("expiration") is not None
        }
        gating_side = {
            (e["id"], str(e["expires"]))
            for e in dep_audit.load_allowlist().values()
            if e.get("expires")
        }
        assert ash_side == gating_side, (
            f"only in .ash/.ash.yaml: {sorted(ash_side - gating_side)}; "
            f"only in dep_audit_allowlist.json: {sorted(gating_side - ash_side)}"
        )

    def test_every_committed_expiry_parses(self):
        for entry in dep_audit.load_allowlist().values():
            dep_audit.entry_expiry(entry)
