#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Curate security-test outputs into public-safe, auditable markdown snapshots.

The five security tests (SRT, ZAP DAST, RBAC static, RBAC dynamic, AWS Continuum)
write raw reports to gitignored `scratch/`/`.srt/` locations. Those raw reports carry
environment-specific identifiers (AWS account IDs, Cognito pool IDs, API
Gateway hostnames, request IDs, absolute local paths) that must NOT be
committed to a public repo. This script reads those raw reports, strips/redacts
the sensitive bits, and writes curated summaries into

    security/test-results/<version>/

one file per test plus a MANIFEST.md tying the snapshot to a release version,
git SHA, date, and (for live tests) a redacted stack descriptor.

Normally invoked via `make security-results` (which runs the tests first, then
calls this) — see `scripts/security/run_security_tests.sh`. Run this script
directly to (re-)curate from reports already in scratch/ without re-running the
tests. See `security/test-results/README.md` for the process and
`.claude/skills/curate-security-results/SKILL.md` for the operator runbook.

Design notes:
  * PUBLIC-SAFE BY CONSTRUCTION. We never copy raw report files. We parse them
    and re-emit only fields that are safe to publish, running every emitted
    string through `redact()`. If a new raw field could leak an identifier,
    add it to the redaction patterns rather than passing it through verbatim.
  * IDEMPOTENT per (version). Re-running overwrites the version folder's files.
  * DEGRADES GRACEFULLY. A missing raw report for one test writes a "not run"
    stub for that test rather than aborting the whole snapshot, so a partial
    snapshot is still produced and the gap is visible.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import subprocess
import sys
from datetime import timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RESULTS_ROOT = REPO_ROOT / "security" / "test-results"

# The SRT gate's own scope decision, imported rather than reimplemented.
#
# The curated snapshot is read as the record of what a release's security tests
# established, so a verdict in it that disagrees with the gate that produced it is
# worse than no verdict: three consecutive snapshots published
# `SRT — FAIL ❌ (7 open/reopened HIGH)` for a tree whose gate was green, because
# this script applied one of the two partitions `scripts/srt/run.py` applies and
# not the other (#1365). Calling the same function is what keeps them from drifting
# again — a copy of the rule here would agree today and diverge on the next change
# to it.
sys.path.insert(0, str(REPO_ROOT / "scripts" / "srt"))
from ci_paths import (  # noqa: E402
    partition_by_ci_visibility,
    partition_by_name_heuristic_scope,
)

sys.path.pop(0)

# ---------------------------------------------------------------------------
# Redaction — the single choke point every emitted string passes through.
# ---------------------------------------------------------------------------

# Ordered list of (compiled pattern, replacement). Applied in sequence, so put
# the most specific patterns first.
_REDACTIONS = [
    # AWS account id (12 digits) — in ARNs, api hostnames, bucket names, etc.
    (re.compile(r"\b\d{12}\b"), "<ACCOUNT_ID>"),
    # API Gateway / execute-api hostnames: <id>.execute-api.<region>.amazonaws.com
    (
        re.compile(r"\b[a-z0-9]{10}\.execute-api\.[a-z0-9-]+\.amazonaws\.com"),
        "<API_HOST>",
    ),
    # Cognito user/identity pool ids: <region>_<alnum> and <region>:<uuid>
    (re.compile(r"\b[a-z]{2}-[a-z]+-\d_[A-Za-z0-9]+\b"), "<COGNITO_POOL>"),
    (
        re.compile(
            r"\b[a-z]{2}-[a-z]+-\d:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}"
            r"-[0-9a-f]{4}-[0-9a-f]{12}\b"
        ),
        "<IDENTITY_POOL>",
    ),
    # Generic ARNs.
    (re.compile(r"arn:aws[a-z-]*:[^\s`\"']+"), "<ARN>"),
    # AWS access-key IDs (AKIA/ASIA/AIDA/AROA + 16 upper-alnum). These are only
    # 20 chars, so the generic token patterns below (24+ / base64) miss them —
    # match explicitly. Defense-in-depth: no report should carry a key, but the
    # curator's contract is public-safe by construction.
    (
        re.compile(r"\b(?:AKIA|ASIA|AIDA|AROA|AGPA|ANPA|ANVA)[A-Z0-9]{16}\b"),
        "<AWS_KEY>",
    ),
    # AWS secret access keys (40-char base64). Require the mixed-case / +/
    # entropy of a real secret so a 40-char lowercase-hex git SHA (SHA-1) is
    # NOT eaten: at least one uppercase AND (a lowercase or +/) must be present.
    (
        re.compile(
            r"\b(?=[A-Za-z0-9/+]*[A-Z])(?=[A-Za-z0-9/+]*[a-z/+])[A-Za-z0-9/+]{40}\b"
        ),
        "<AWS_SECRET>",
    ),
    # Bare UUIDs (request ids that aren't already covered, agent ids, etc.).
    (
        re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"),
        "<UUID>",
    ),
    # X-Ray / API Gateway request ids: base64-ish tokens, OR long mixed
    # letter+digit tokens. BOTH forms require at least one digit, so CamelCase
    # identifiers like "OriginAccessControl" or CFN expressions like
    # "RetentionInDays=LogRetentionDays" are not eaten.
    (
        re.compile(r"\b(?=[A-Za-z0-9+/]*[0-9])[A-Za-z0-9+/]{12,}={1,2}"),
        "<REQUEST_ID>",
    ),
    (
        re.compile(
            r"\b(?=[A-Za-z0-9]*[0-9])(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{24,}\b"
        ),
        "<REQUEST_ID>",
    ),
    # Absolute local paths (leak usernames / dir layout of the operator box).
    (re.compile(r"/(?:home|Users)/[^\s`\"')]+"), "<LOCAL_PATH>"),
]


def redact(text: str) -> str:
    """Scrub environment-specific identifiers from a string before publishing."""
    if not text:
        return text
    out = str(text)
    for pat, repl in _REDACTIONS:
        out = pat.sub(repl, out)
    return out


# ---------------------------------------------------------------------------
# Small helpers.
# ---------------------------------------------------------------------------


def _git_sha() -> str:
    try:
        return (
            subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"],
                capture_output=True,
                text=True,
                cwd=REPO_ROOT,
            ).stdout.strip()
            or "unknown"
        )
    except Exception:
        return "unknown"


def _repo_version() -> str:
    vf = REPO_ROOT / "VERSION"
    try:
        return vf.read_text().strip()
    except OSError:
        return "unknown"


def _latest_dir(pattern: str) -> Path | None:
    """Newest directory matching a glob (by mtime), or None."""
    matches = [Path(p) for p in glob.glob(pattern) if os.path.isdir(p)]
    if not matches:
        return None
    return max(matches, key=lambda p: p.stat().st_mtime)


def _write(path: Path, text: str) -> None:
    path.write_text(text if text.endswith("\n") else text + "\n")
    shown = path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path
    print(f"  wrote {shown}")


def _stub(title: str, source_hint: str) -> str:
    return (
        f"# {title}\n\n"
        f"> **NOT INCLUDED IN THIS SNAPSHOT.**\n>\n"
        f"> No raw report was found. Expected source: {source_hint}\n>\n"
        f"> Run the test (see this test's row in "
        f"`security/README.md`) and re-run the curator.\n"
    )


# ---------------------------------------------------------------------------
# SRT — reads the live scan results (.srt/issues.json) when present, else the
# committed disposition register (scripts/srt/issues.json). See main().
# ---------------------------------------------------------------------------


def curate_srt(issues_path: Path) -> tuple[str, dict]:
    if not issues_path.exists():
        return _stub("SRT — SAST & Dependency Scan", f"`{issues_path}`"), {
            "status": "not-run"
        }
    raw_issues = json.loads(issues_path.read_text())
    # Reconcile to CI's view — with the gate's own partition rather than a second
    # implementation of it. A fresh local `.srt/issues.json` scans build output and
    # vendored trees that CI's clean checkout never contains, and reporting those as
    # blocking produced phantom regressions after every publish.
    #
    # This was a private `git check-ignore` pass, which asks a DIFFERENT question:
    # CI checks out the TRACKED files, so "untracked" is the criterion and
    # "ignored" is a subset of it. The two agree on a released tree and disagree on
    # an untracked-but-not-ignored file, where the gate passed and this published a
    # FAIL — one rule, copied, diverging, which is the defect #1365 is about
    # surviving in the other half of the same function.
    issues, not_in_ci = partition_by_ci_visibility(raw_issues, REPO_ROOT)
    dropped = len(not_in_ci)
    # Which source produced this — the live scan results or the committed
    # disposition register — is itself an audit-relevant fact.
    src_name = issues_path.name
    if str(issues_path).endswith(".srt/issues.json"):
        source_desc = "live scan results (`.srt/issues.json`)"
    elif "scripts/srt" in str(issues_path):
        source_desc = "committed disposition register (`scripts/srt/issues.json`)"
    else:
        source_desc = f"`{src_name}`"

    def prio(i: dict) -> str:
        return (i.get("priority") or "").upper()

    # Priority × status matrix over the CI-visible findings.
    prio_order = ["HIGH", "MEDIUM", "LOW", "INFO"]
    statuses = sorted({i.get("status", "unknown") for i in issues})
    matrix: dict[str, dict[str, int]] = {p: {} for p in prio_order}
    for i in issues:
        p = prio(i) if prio(i) in matrix else "INFO"
        s = i.get("status", "unknown")
        matrix[p][s] = matrix[p].get(s, 0) + 1

    # 'reopened' blocks the same as 'Open'. SRT assigns it when a finding it
    # previously recorded as resolved/suppressed is detected again, and counts
    # it in its own "N issues need attention" total — so treating only 'Open'
    # as gate-blocking published a PASS while a re-detected HIGH sat in the
    # priority × status matrix one section below. Only 'suppressed'/'resolved'
    # are accepted dispositions. Matches the CI gate in `scripts/srt/run.py`.
    open_high = [
        i
        for i in issues
        if prio(i) == "HIGH" and (i.get("status") or "").lower() in ("open", "reopened")
    ]
    # The second of the gate's two partitions, in the same order `run.py` applies
    # them: Bandit's B105/B106 match an identifier's NAME against a password
    # wordlist, and SRT promotes both to HIGH unconditionally, so a fixture key
    # called `pass_count` arrives at the priority of a real credential. In test
    # code that no deployment artifact is built from they are reported at Bandit's
    # own severity and do not gate; everywhere that ships — including a test-shaped
    # file inside a Lambda's CodeUri, which `sam build` copies into the artifact —
    # they still do. See NAME_HEURISTIC_EXEMPT in scripts/srt/ci_paths.py for why
    # no Bandit rule can express that scope, and why this cannot be a baseline.
    #
    # Applied to the gating list rather than to `issues`, so the priority × status
    # matrix below still counts every CI-visible finding. Nothing is dropped: the
    # demoted findings are listed in their own section.
    open_high, name_scoped = partition_by_name_heuristic_scope(open_high, REPO_ROOT)
    gate = (
        "PASS ✅" if not open_high else f"FAIL ❌ ({len(open_high)} open/reopened HIGH)"
    )

    # Which analyzers actually ran, and how much each contributed — the
    # "what was tested" record for a static-analysis aggregate.
    scanner_desc = {
        "Bandit": "Python SAST",
        "Semgrep": "multi-language SAST",
        "Checkov": "IaC / CloudFormation misconfig",
        "security-matrix": "AWS security-control review (SRT rules)",
        "anchore_syft": "dependency / SBOM inventory",
        "Syft": "dependency / SBOM inventory",
    }
    by_source: dict[str, dict[str, int]] = {}
    for i in issues:
        src = i.get("source", "unknown")
        b = by_source.setdefault(src, {"total": 0, "high": 0})
        b["total"] += 1
        if prio(i) == "HIGH":
            b["high"] += 1

    lines = [
        "# SRT — SAST & Dependency Scan",
        "",
        "Static analysis (Bandit, Semgrep, Checkov), dependency inventory "
        "(Syft), and the security-matrix review, aggregated by the "
        "[Sample Security Review Tool](https://github.com/aws-samples/sample-security-review-tool). "
        "The gate is HIGH findings that are **open or reopened** (i.e. not "
        "suppressed or resolved) and not scoped out of it by the rule in "
        "`scripts/srt/ci_paths.py`; lower tiers are reported as counts (they are "
        "dominated by tracked third-party/vendored code).",
        "",
        "## Summary",
        "",
        f"- **Gate (open/reopened HIGH findings):** {gate}",
        f"- **CI-visible findings:** {len(issues)}",
        *(
            [
                f"- **Scoped out of the gate:** {len(name_scoped)} identifier-name "
                "finding(s) (Bandit B105/B106) in test code no deployment artifact "
                "is built from — listed below, reported at Bandit's own severity"
            ]
            if name_scoped
            else []
        ),
        f"- **Source:** {source_desc}"
        + (
            f" — {dropped} finding(s) in files CI's checkout does not contain,"
            " excluded to match the CI view"
            if dropped
            else ""
        ),
        "",
        "## Analyzers executed",
        "",
        "Each analyzer SRT ran, what it covers, and its contribution to the "
        "CI-visible findings.",
        "",
        "| Analyzer | Coverage | Findings | HIGH |",
        "|----------|----------|---------:|-----:|",
    ]
    for src in sorted(by_source):
        b = by_source[src]
        desc = scanner_desc.get(src, "—")
        lines.append(f"| {redact(src)} | {desc} | {b['total']} | {b['high']} |")
    lines += [
        "",
        "## Findings by priority × status",
        "",
        "| Priority | " + " | ".join(statuses) + " | Total |",
        "|----------|" + "|".join(["------:"] * (len(statuses) + 1)) + "|",
    ]
    for p in prio_order:
        row = matrix[p]
        total = sum(row.values())
        if total == 0:
            continue
        cells = " | ".join(str(row.get(s, 0)) for s in statuses)
        lines.append(f"| {p} | {cells} | {total} |")
    lines.append("")

    # HIGH-tier check-ID enumeration — WHAT kinds of HIGH issues the scanners
    # flagged and their disposition (all resolved/suppressed when the gate is
    # green). This is the audit-relevant "what was found and what we did".
    high = [i for i in issues if prio(i) == "HIGH"]
    if high:
        by_check: dict[tuple[str, str], dict[str, int]] = {}
        for i in high:
            key = (i.get("source", ""), i.get("check_id", ""))
            c = by_check.setdefault(key, {})
            st = i.get("status", "unknown")
            c[st] = c.get(st, 0) + 1
        lines += [
            "## HIGH findings by check (disposition)",
            "",
            "Every HIGH check-ID flagged, with how many are in each status. "
            "A green gate means every one of them is either resolved, suppressed, "
            "or an identifier-name finding scoped out of the gate (see the section "
            "below and the Summary count above).",
            "",
            "| Source | Check | " + " | ".join(statuses) + " |",
            "|--------|-------|" + "|".join(["--:"] * len(statuses)) + "|",
        ]
        for src, cid in sorted(by_check):
            c = by_check[(src, cid)]
            cells = " | ".join(str(c.get(s, 0)) for s in statuses)
            lines.append(f"| {redact(src)} | `{redact(cid)}` | {cells} |")
        lines.append("")

    if name_scoped:
        lines += [
            "## ℹ️ Identifier-name findings in test code (non-blocking)",
            "",
            "Bandit's B105/B106 match an identifier's **name** against a password "
            "wordlist, never its value, and SRT promotes both to HIGH regardless of "
            "what was matched. In test code that no deployment artifact is built "
            "from they are reported at Bandit's own severity instead of blocking; "
            "the same name shape still gates anywhere that ships. This is the scope "
            "decision `make srt-scan` applies, applied here so this snapshot and "
            "that gate give the same verdict.",
            "",
            "| Source | Check | Path | Line |",
            "|--------|-------|------|-----:|",
        ]
        # The check id, path and line locate the finding; Bandit's message for
        # B105/B106 quotes the literal it matched, and these are published
        # routinely rather than after a triage, so it is left out here. The scan's
        # own output carries it for whoever is looking.
        for i in name_scoped:
            lines.append(
                f"| {redact(i.get('source', ''))} | `{redact(i.get('check_id', ''))}` "
                f"| `{redact(i.get('path', ''))}` | {i.get('line', '')} |"
            )
        lines.append("")

    if open_high:
        lines += [
            "## ❌ Open/reopened HIGH findings (gate-blocking)",
            "",
            "| Source | Check | Path | Line | Issue |",
            "|--------|-------|------|-----:|-------|",
        ]
        for i in open_high:
            lines.append(
                f"| {redact(i.get('source', ''))} | `{redact(i.get('check_id', ''))}` "
                f"| `{redact(i.get('path', ''))}` | {i.get('line', '')} "
                f"| {redact(i.get('issue', ''))} |"
            )
        lines.append("")

    # HIGH-tier suppressions/resolutions are the audit-relevant dispositions —
    # show them; skip the thousands of LOW vendored-code rows.
    high_supp = [
        i
        for i in issues
        if prio(i) == "HIGH" and i.get("status") in ("suppressed", "resolved")
    ]
    if high_supp:
        supp = [i for i in high_supp if i.get("status") == "suppressed"]
        if supp:
            lines += [
                "## Suppressed HIGH findings (accepted risk / scanner limitation)",
                "",
                "Each carries a recorded justification; the authoritative register "
                "is `scripts/srt/issues.json`.",
                "",
                "| Source | Check | Path | Justification |",
                "|--------|-------|------|---------------|",
            ]
            for i in supp:
                lines.append(
                    f"| {redact(i.get('source', ''))} "
                    f"| `{redact(i.get('check_id', ''))}` "
                    f"| `{redact(i.get('path', ''))}` "
                    f"| {redact(i.get('suppressionReason', ''))} |"
                )
            lines.append("")

    meta = {
        "status": "run",
        "total": len(issues),
        "open_high": len(open_high),
        "name_scoped": len(name_scoped),
        "gate": "pass" if not open_high else "fail",
    }
    return "\n".join(lines), meta


# ---------------------------------------------------------------------------
# RBAC dynamic — reads report.json + meta.json from a report-dir snapshot.
# ---------------------------------------------------------------------------


# Statuses that mean the check established nothing. This MUST agree with
# `inconclusive()` in scripts/test_api_rbac.py, which is the definition; the
# agreement is asserted by scripts/tests/test_curate_rbac_inconclusive.py rather
# than trusted, because the two cannot share an import (the harness's module-scope
# imports are not loadable from here).
#
# The status test is what makes an ARCHIVED report readable. A report written before
# the harness distinguished outcomes has no `outcome` key, no `inconclusive` flag and
# no "INCONCLUSIVE" prose — `classify()` returned `(True, f"{status}")`, so the row is
# literally `{"passed": True, "detail": "500", "http_status": 500}`. Recognising only
# the new fields would re-publish such a run as an unqualified pass, i.e. regenerate
# exactly the page this distinction exists to correct.
def _row_is_inconclusive(row: dict) -> bool:
    """Whether this result row established nothing about the API's behaviour."""
    if row.get("inconclusive") or row.get("outcome") == "ERROR":
        return True
    if str(row.get("detail", "")).startswith("INCONCLUSIVE"):
        return True
    status = row.get("http_status")
    # `http_status` carries "SKIP"/"ERR"/"n/a" as well as integers.
    if isinstance(status, bool) or not isinstance(status, int):
        return status == "ERR"
    return status == 0 or status >= 500


def curate_rbac_dynamic(report_dir: Path | None) -> tuple[str, dict]:
    hint = "`./scratch/api-test-results/<stack>-<ts>/` (from `make api-test`)"
    if report_dir is None:
        return _stub("RBAC — Dynamic API Authorization Tests", hint), {
            "status": "not-run"
        }
    meta_p = report_dir / "meta.json"
    results_p = report_dir / "report.json"
    if not meta_p.exists() or not results_p.exists():
        return _stub("RBAC — Dynamic API Authorization Tests", hint), {
            "status": "not-run"
        }

    meta = json.loads(meta_p.read_text())
    results = json.loads(results_p.read_text()).get("results", [])
    totals = meta.get("totals", {})
    hard = totals.get("hard_fail", 0)
    # A published snapshot must not print "PASS" over a run that established
    # nothing. Older report.json files carry no `outcome` field, so fall back to
    # the detail text the harness writes for an inconclusive cell — a snapshot
    # curated from a pre-fix report should still say what it could not conclude.
    inconclusive = [r for r in results if _row_is_inconclusive(r)]
    skipped = [
        r
        for r in results
        if r.get("outcome") == "SKIP" or r.get("http_status") == "SKIP"
    ]
    if hard:
        gate = f"FAIL ❌ ({hard} hard failures)"
    elif inconclusive:
        gate = (
            f"PASS with reservations ⚠️ — {len(inconclusive)} check"
            f"{'s' if len(inconclusive) != 1 else ''} could not be run"
        )
    else:
        gate = "PASS ✅"

    # Classify every check into a named suite (mapped to the AppSec mandatory
    # API test-case checklist), so the doc enumerates WHAT was tested.
    def suite_of(principal: str) -> tuple[str, str]:
        p = principal or ""
        roles = {"Admin", "Author", "Viewer", "Reviewer"}
        if p in roles:
            return ("Authorization matrix (positive: role allowed)", "2/2.2")
        if p == "unauth":
            return ("Unauthenticated access denied", "1")
        if p.startswith("token:"):
            if p in ("token:expired", "token:post-logout"):
                return ("Token lifecycle (expiry + logout revocation)", "2.3/2.4")
            return ("Token negatives (missing/garbage/tampered/empty)", "1")
        if p.startswith("malformed:"):
            return ("Input validation (malformed arguments)", "3")
        if p.startswith("TLS") or p == "plaintext-http":
            return ("TLS protocol (1.0/1.1/cleartext refused, 1.2+ accepted)", "4")
        if "reads" in p or "job" in p:
            return ("IDOR / BOLA (cross-user resource access)", "2.1")
        if p == "after-delete":
            return ("Deleted-resource inaccessibility", "2.5")
        if "scope" in p or p in ("*", "admin(unrestricted)"):
            return ("Config-version scope enforcement", "2/2.2")
        return ("Other", "—")

    suites: dict[str, dict] = {}
    for r in results:
        name, item = suite_of(r.get("principal", ""))
        s = suites.setdefault(
            name,
            {  # nosec B105 - "pass" is a passing-test counter, not a credential; Bandit's hardcoded-password heuristic fires on the dict-key substring.
                "item": item,
                "total": 0,
                "pass": 0,
                "hard_fail": 0,
                "warn": 0,
                "inconclusive": 0,
                "skip": 0,
            },
        )
        s["total"] += 1
        # A check that could not be run is counted in its own column. Folding it
        # into "pass" is how 43 cells reading `500` appeared as passes in the 0.6.9
        # snapshot; folding it into "hard fail" would be just as wrong, because it
        # is not a statement that the API misbehaved.
        if r in inconclusive:
            s["inconclusive"] += 1
        elif r in skipped:
            s["skip"] += 1
        elif r["passed"]:
            s["pass"] += 1
        elif r.get("known_gap"):
            s["warn"] += 1
        else:
            s["hard_fail"] += 1

    lines = [
        "# RBAC — Dynamic API Authorization Tests",
        "",
        "Live tests against a deployed stack: temporary Cognito users (one per "
        "group + a config-version-scoped Author + a second user for IDOR) "
        "exercise every API op across all roles, unauthenticated, and with "
        "malformed/expired tokens, plus the AppSec mandatory-cases checklist "
        "(IDOR, token lifecycle, TLS, input validation, deleted-resource).",
        "",
        "## Summary",
        "",
        f"- **Gate (hard failures):** {gate}",
        f"- **Checks:** {totals.get('checks', len(results))} "
        f"({totals.get('passed', '?')} passed, {hard} hard fail, "
        f"{len(inconclusive)} could not be run, {len(skipped)} skipped, "
        f"{totals.get('gap_warn', 0)} known-gap "
        f"warning{'s' if totals.get('gap_warn', 0) != 1 else ''})",
        "",
        "> A check that **could not be run** — a timeout, a dead connection, an "
        "unreadable body, a 5xx — establishes nothing, and a **skipped** check "
        "asserted nothing. Neither is counted as a pass anywhere on this page.",
        f"- **Ran against:** stack `<REDACTED>` in region "
        f"`{redact(meta.get('region', '?'))}` (account `<ACCOUNT_ID>`)",
        f"- **Source git SHA:** `{redact(meta.get('git_sha', 'unknown'))}`",
        "",
    ]

    # Suite enumeration — the "what was tested" record, mapped to the checklist.
    lines += [
        "## Test suites executed",
        "",
        'Each suite maps to the AppSec "Minimum Mandatory Security Focused Test '
        'Cases for APIs" checklist item (see the '
        "[api-rbac-test skill](../../../.claude/skills/api-rbac-test/SKILL.md)).",
        "",
        "| Suite | Checklist | Checks | Pass | Hard fail | Not run | Skipped "
        "| Known-gap |",
        "|-------|:---------:|-------:|-----:|----------:|--------:|--------:"
        "|----------:|",
    ]
    for name in sorted(suites, key=lambda n: (suites[n]["item"], n)):
        s = suites[name]
        mark = "✅" if s["hard_fail"] == 0 else "❌"
        if s["hard_fail"] == 0 and s["inconclusive"]:
            mark = "⚠️"
        lines.append(
            f"| {name} | {s['item']} | {s['total']} | {s['pass']} "
            f"| {s['hard_fail']} {mark} | {s['inconclusive']} | {s['skip']} "
            f"| {s['warn']} |"
        )
    lines.append("")

    if inconclusive:
        lines += [
            "## 🛑 Checks that could not be run",
            "",
            "These establish nothing about the API's behaviour. A refusal and an "
            "inconclusive result are different outcomes, and this section exists "
            "because they used to be counted together.",
            "",
            "| Op | Principal | Status | Detail |",
            "|----|-----------|-------:|--------|",
        ]
        for r in inconclusive:
            lines.append(
                f"| `{redact(r.get('op', ''))}` | {redact(r.get('principal', ''))} "
                f"| {r.get('http_status', '')} | {redact(r.get('detail', ''))} |"
            )
        lines.append("")

    hard_fails = [
        r
        for r in results
        if not r["passed"]
        and not r.get("known_gap")
        and r not in inconclusive
        and r not in skipped
    ]
    gap_fails = [r for r in results if not r["passed"] and r.get("known_gap")]

    if hard_fails:
        lines += [
            "## ❌ Hard failures",
            "",
            "| Op | Principal | Status | Detail |",
            "|----|-----------|-------:|--------|",
        ]
        for r in hard_fails:
            lines.append(
                f"| `{redact(r.get('op', ''))}` | {redact(r.get('principal', ''))} "
                f"| {r.get('http_status', '')} | {redact(r.get('detail', ''))} |"
            )
        lines.append("")

    if gap_fails:
        lines += [
            "## ⚠️ Known-gap findings (accepted risk)",
            "",
            "| Op | Principal | Status | Gap | Detail |",
            "|----|-----------|-------:|-----|--------|",
        ]
        for r in gap_fails:
            lines.append(
                f"| `{redact(r.get('op', ''))}` | {redact(r.get('principal', ''))} "
                f"| {r.get('http_status', '')} | {redact(str(r.get('known_gap', '')))} "
                f"| {redact(r.get('detail', ''))} |"
            )
        lines.append("")

    # Full per-op × role authorization matrix (the core suite), collapsed. HTTP
    # status codes and pass marks are safe to publish; request IDs are not (and
    # aren't included here).
    roles = ["Admin", "Author", "Viewer", "Reviewer", "unauth"]
    by_op: dict[str, dict[str, dict]] = {}
    for r in results:
        if r.get("principal") in roles:
            by_op.setdefault(r["op"], {})[r["principal"]] = r
    if by_op:
        lines += [
            f"## Authorization matrix — {len(by_op)} operations × {len(roles)} roles",
            "",
            "<details><summary>Full op × role matrix "
            f"({sum(len(v) for v in by_op.values())} checks) — HTTP status, "
            "✅ pass / ❌ fail</summary>",
            "",
            "| Operation | " + " | ".join(roles) + " |",
            "|-----------|" + "|".join(["---"] * len(roles)) + "|",
        ]
        for op in sorted(by_op):
            cells = []
            for role in roles:
                r = by_op[op].get(role)
                if r is None:
                    cells.append("—")
                elif r in inconclusive:
                    # Was rendered "500 ✅" — 43 times in the 0.6.9 snapshot.
                    mark = "🛑"
                    cells.append(f"{r.get('http_status', '?')} {mark}")
                elif r in skipped:
                    cells.append("⏭️")
                else:
                    mark = "✅" if r["passed"] else "❌"
                    cells.append(f"{r.get('http_status', '?')} {mark}")
            lines.append(f"| `{redact(op)}` | " + " | ".join(cells) + " |")
        lines += ["", "</details>", ""]

    lines += [
        "> The per-check **request IDs** stay in the gitignored raw report "
        "(`report.md`); they are environment-specific and not published. "
        "Everything above (gate, suites, failures, and the status matrix) is "
        "the auditable record.",
    ]

    return "\n".join(lines), {
        "status": "run",
        "checks": totals.get("checks", len(results)),
        "hard_fail": hard,
        "gap_warn": totals.get("gap_warn", 0),
        "suites": len(suites),
        # Reported so the MANIFEST cannot claim an unqualified pass over a run
        # that did not establish what it set out to.
        "inconclusive": len(inconclusive),
        "skipped": len(skipped),
        "gate": (
            "fail" if hard else "pass-with-reservations" if inconclusive else "pass"
        ),
    }


# ---------------------------------------------------------------------------
# RBAC static — captured stdout from `make api-test-static`.
# ---------------------------------------------------------------------------


def curate_rbac_static(stdout_path: Path | None) -> tuple[str, dict]:
    hint = "captured stdout of `make api-test-static` (pass --rbac-static <file>)"
    if stdout_path is None or not stdout_path.exists():
        return _stub("RBAC — Static Authorization Scan", hint), {"status": "not-run"}
    raw = stdout_path.read_text()
    # The static scan is CI-safe / has no env identifiers, but redact anyway.
    body = redact(raw).strip()
    # Authoritative summary line is "<N> FAIL, <M> WARN". The gate is FAIL only
    # on FAIL>0; WARN entries are known/accepted gaps (pass-with-warnings).
    m = re.search(r"(\d+)\s+FAIL,\s*(\d+)\s+WARN", raw)
    n_fail = n_warn = None
    if m:
        n_fail, n_warn = int(m.group(1)), int(m.group(2))
        gate_key = "pass" if n_fail == 0 else "fail"
        gate = (
            f"FAIL ❌ ({n_fail} fail)"
            if n_fail
            else (
                f"PASS ✅ ({n_warn} known-gap warning{'s' if n_warn != 1 else ''})"
                if n_warn
                else "PASS ✅"
            )
        )
    else:
        gate_key = "unknown"
        gate = "SEE OUTPUT"
    # The scan runs a fixed battery of checks; enumerate them so the doc records
    # WHAT was verified, not only the gap warnings. S6–S9 (the Lambda Function
    # URL routes) are summarised in the dynamic report rather than repeated here.
    checks = [
        (
            "S0",
            "Declaration integrity",
            "every `groups:` value is a list of real "
            "Cognito group names or one of `ANY` / `ANY_GROUP` / `IAM_ONLY`, and "
            "every gap id is defined in the register — an unrecognised policy "
            "sentinel fails rather than being read by the later checks as the "
            "most permissive branch they have",
        ),
        (
            "S1",
            "Manifest completeness",
            "every routable op has an expectations "
            "entry and every entry maps to a real op (no stale rows)",
        ),
        (
            "S2",
            "Schema ↔ expectations consistency",
            "schema.graphql "
            "`@aws_cognito_user_pools` groups match expected groups (documented "
            "drift allowed via `schema_groups`/`known_gap`)",
        ),
        (
            "S3",
            "Resolver enforcement",
            "each op's `enforced_in` source contains "
            "a recognized enforcement pattern (group check, ownership, or IAM-only "
            "rejection); `ANY`/`ANY_GROUP` ops without one must carry a known_gap "
            "or declare ownership, their group floor being the dispatcher's "
            "generated manifest rather than the resolver",
        ),
        (
            "S4",
            "Scope enforcement",
            "ops flagged `scope_checked`/`scope_filtered` "
            "reference the caller's config-version scope in the code the "
            "operation reaches, and `scope_filtered` ops apply a per-item scope "
            "predicate (bottoming out at `scope_allows`) to what they return",
        ),
        (
            "S5",
            "Template method auth",
            "every API Gateway method is "
            "COGNITO_USER_POOLS except the allowlisted CORS (OPTIONS) and "
            "static-SPA (GET) routes",
        ),
    ]
    # Op universe covered (from the shared expectations file).
    n_ops = None
    try:
        import yaml  # optional; degrade to no count if unavailable

        spec = yaml.safe_load(
            (REPO_ROOT / "scripts" / "api_rbac_expectations.yaml").read_text()
        )
        n_ops = len(spec.get("operations", {}))
    except Exception:
        n_ops = None

    lines = [
        "# RBAC — Static Authorization Scan",
        "",
        "Offline cross-check (no AWS): reconciles the API op universe, the "
        "schema `@aws_cognito_user_pools` directives, and the expectations file "
        "(`scripts/api_rbac_expectations.yaml`) for drift and missing "
        "server-side checks. WARN entries are known/accepted authorization "
        "gaps (documented in the expectations file), not failures.",
        "",
        "## Summary",
        "",
        f"- **Gate:** {gate}",
    ]
    if n_ops is not None:
        lines.append(f"- **API operations covered:** {n_ops}")
    if m:
        lines.append(f"- **Result:** {n_fail} FAIL · {n_warn} WARN (known gaps)")
    lines += [
        "",
        "## Checks executed",
        "",
        "The scan runs this fixed battery against every operation; the gate "
        "fails on any FAIL finding.",
        "",
        "| Check | What it verifies | Outcome |",
        "|-------|------------------|---------|",
    ]
    # With 0 FAIL, every structural check passed; individual WARNs are the
    # accepted gaps enumerated in the captured output below.
    check_outcome = (
        "PASS ✅" if gate_key == "pass" else ("FAIL ❌" if gate_key == "fail" else "—")
    )
    for cid, title, desc in checks:
        lines.append(f"| **{cid}** {title} | {desc} | {check_outcome} |")
    lines += [
        "",
        "## Captured output (known gaps + result)",
        "",
        "```",
        body,
        "```",
    ]
    return "\n".join(lines), {
        "status": "run",
        "gate": gate_key,
        "fail": n_fail,
        "warn": n_warn,
        "ops": n_ops,
    }


# ---------------------------------------------------------------------------
# ZAP DAST — reads zap-report.json from a report dir.
# ---------------------------------------------------------------------------


def _zap_ignored_plugin_ids(rules_conf_path: Path) -> set[str]:
    """Plugin ids marked IGNORE in zap-rules.conf ('<id>\\t<action>\\t..').

    Mirrors the parser in scripts/sdlc/codebuild_deployment.py so the curated
    counts match the tool's own console report.
    """
    ids: set[str] = set()
    try:
        for line in Path(rules_conf_path).read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) >= 2 and parts[1].upper() == "IGNORE":
                ids.add(parts[0])
    except OSError:
        pass
    return ids


def _parse_zap_stdout(stdout_path: Path) -> tuple[list[dict], int | None]:
    """Parse the per-rule outcome list + URL count from a persisted ZAP stdout.

    zap-api-scan prints one line per rule exercised:
      "PASS: Directory Browsing [0]"
      "WARN-NEW: Cross-Domain Misconfiguration [10098] x 12"
      "IGNORE-NEW: Timestamp Disclosure - Unix [10096] x 26"
    and a "Total of N URLs" line. The JSON report only carries *findings*, so
    this stdout is the ONLY source for the full "which rules ran" enumeration.
    Returns (rules, url_count) — rules is [] if the file is absent.
    """
    if not stdout_path.exists():
        return [], None
    rule_re = re.compile(
        r"^(PASS|WARN-NEW|WARN-INPROG|FAIL-NEW|FAIL-INPROG|IGNORE-NEW|INFO-NEW):"
        r"\s+(.*?)\s*\[(\d+)\](?:\s*x\s*(\d+))?\s*$"
    )
    rules, url_count = [], None
    for ln in stdout_path.read_text().splitlines():
        mu = re.match(r"^Total of (\d+) URLs", ln)
        if mu:
            url_count = int(mu.group(1))
            continue
        m = rule_re.match(ln)
        if m:
            rules.append(
                {
                    "outcome": m.group(1),
                    "name": m.group(2),
                    "id": m.group(3),
                    "instances": int(m.group(4)) if m.group(4) else 0,
                }
            )
    return rules, url_count


def curate_zap(report_dir: Path | None) -> tuple[str, dict]:
    hint = "`./scratch/zap-reports/` (from `make stacktest-zap`)"
    if report_dir is None:
        return _stub("ZAP DAST — Dynamic API Scan", hint), {"status": "not-run"}
    report_json = report_dir / "zap-report.json"
    if not report_json.exists():
        return _stub("ZAP DAST — Dynamic API Scan", hint), {"status": "not-run"}

    report = json.loads(report_json.read_text())
    # Apply the same IGNORE list the tool's own report uses (zap-rules.conf), so
    # the published counts match the console report and the rules-conf intent
    # (informational alerts muted there still land in the JSON otherwise).
    ignore_ids = _zap_ignored_plugin_ids(
        REPO_ROOT / "scripts" / "sdlc" / "zap-rules.conf"
    )
    risk_label = {"0": "Informational", "1": "Low", "2": "Medium", "3": "High"}
    counts = {"High": 0, "Medium": 0, "Low": 0, "Informational": 0}
    alerts = []
    for site in report.get("site", []):
        for alert in site.get("alerts", []):
            if str(alert.get("pluginid", "")) in ignore_ids:
                continue  # muted in zap-rules.conf
            label = risk_label.get(str(alert.get("riskcode", "0")), "Informational")
            counts[label] = counts.get(label, 0) + 1
            alerts.append(
                {
                    "risk": label,
                    "name": alert.get("alert") or alert.get("name", ""),
                    "count": len(alert.get("instances", []) or [])
                    or int(alert.get("count", 0) or 0),
                    "solution": (alert.get("solution", "") or "").strip(),
                }
            )
    order = {"High": 0, "Medium": 1, "Low": 2, "Informational": 3}
    alerts.sort(key=lambda a: (order.get(a["risk"], 9), -a["count"]))
    gate = "PASS ✅" if counts["High"] == 0 else f"FAIL ❌ ({counts['High']} High)"

    # Full per-rule outcome enumeration (the "which tests ran" record) comes
    # from the persisted scan stdout, if present.
    rules, url_count = _parse_zap_stdout(report_dir / "zap-scan-stdout.txt")
    tally: dict[str, int] = {}
    for r in rules:
        key = "PASS" if r["outcome"] == "PASS" else r["outcome"].split("-")[0]
        tally[key] = tally.get(key, 0) + 1

    lines = [
        "# ZAP DAST — Dynamic API Scan",
        "",
        "OWASP ZAP baseline/active scan of the deployed UI API "
        "(`POST /op/{field}`), seeded from a generated OpenAPI spec of every "
        "operation. Rules muted in `scripts/sdlc/zap-rules.conf` are excluded "
        "from the alert counts.",
        "",
        "## Summary",
        "",
        f"- **Gate (High alerts):** {gate}",
        f"- **Alerts:** High={counts['High']} Medium={counts['Medium']} "
        f"Low={counts['Low']} Info={counts['Informational']}",
    ]
    if rules:
        lines.append(
            f"- **Rules exercised:** {len(rules)} "
            f"({tally.get('PASS', 0)} PASS · {tally.get('WARN', 0)} WARN · "
            f"{tally.get('FAIL', 0)} FAIL · {tally.get('IGNORE', 0)} IGNORE)"
        )
    if url_count is not None:
        lines.append(f"- **URLs scanned:** {url_count}")
    lines += [
        "",
        "## Alerts (findings, most severe first)",
        "",
        "| Risk | Alert | Instances | Remediation |",
        "|------|-------|----------:|-------------|",
    ]
    if alerts:
        for a in alerts:
            sol = redact(re.sub(r"<[^>]+>", " ", a["solution"]))
            sol = re.sub(r"\s+", " ", sol).strip()[:160]
            lines.append(
                f"| {a['risk']} | {redact(a['name'])} | {a['count']} | {sol} |"
            )
    else:
        lines.append("| — | _No alerts_ | — | — |")
    lines.append("")

    # Full rule enumeration — every rule ZAP ran, with its outcome. This is the
    # auditable "what was tested" record; a big PASS list is the assurance that
    # a clean gate means broad coverage, not a skipped scan.
    if rules:
        non_pass = [r for r in rules if r["outcome"] != "PASS"]
        lines += [
            "## Rules exercised (full outcome list)",
            "",
            "Every ZAP rule run against the seeded API, with its outcome. "
            "`WARN`/`FAIL` are actionable; `IGNORE` is muted in "
            "`scripts/sdlc/zap-rules.conf`; `PASS` means the rule ran and found "
            "nothing.",
            "",
        ]
        if non_pass:
            lines += [
                "### Non-PASS outcomes",
                "",
                "| Outcome | Rule | Plugin ID | Instances |",
                "|---------|------|-----------|----------:|",
            ]
            for r in non_pass:
                lines.append(
                    f"| {r['outcome']} | {redact(r['name'])} | `{r['id']}` "
                    f"| {r['instances'] or '—'} |"
                )
            lines.append("")
        lines += [
            f"<details><summary>All PASS rules ({tally.get('PASS', 0)})</summary>",
            "",
            "| Rule | Plugin ID |",
            "|------|-----------|",
        ]
        for r in rules:
            if r["outcome"] == "PASS":
                lines.append(f"| {redact(r['name'])} | `{r['id']}` |")
        lines += ["", "</details>", ""]
    else:
        lines += [
            "> ℹ️ Per-rule outcome enumeration unavailable — no "
            "`zap-scan-stdout.txt` beside the JSON report. The ZAP JSON carries "
            "findings only; to publish the full rule list, tee the "
            "`make stacktest-zap` output to `zap-scan-stdout.txt` in the report "
            "dir. Alert counts above are complete.",
            "",
        ]

    return "\n".join(lines), {
        "status": "run",
        "alerts": counts,
        "rules": len(rules),
        "gate": "pass" if counts["High"] == 0 else "fail",
    }


# ---------------------------------------------------------------------------
# AWS Continuum penetration test — the fifth test.
#
# Unlike the other four, the export carries exploit detail (titles, descriptions,
# endpoints, parameters, attack scripts), so this curator is an ALLOWLIST over a
# fixed vocabulary rather than a redaction filter over free text: it reads only
# enumerated fields, maps each to a value from a closed set, and never reads a
# title, description, reasoning, attack script or endpoint at all. The only free
# text it can publish is the short reason a maintainer writes in dispositions.json.
#
# Nothing is published before triage: a finding that is not a false positive and
# has no entry in dispositions.json makes the curator refuse to write continuum.md.
# ---------------------------------------------------------------------------

CONTINUUM_DISPOSITIONS_FILE = "dispositions.json"
CONTINUUM_RISK_LEVELS = (
    "CRITICAL",
    "HIGH",
    "MEDIUM",
    "LOW",
    "INFORMATIONAL",
    "UNKNOWN",
)
CONTINUUM_VALIDATION_STATUSES = (
    "CONFIRMED",
    "NOT_VALIDATED",
    "VALIDATING",
    "NOT_REPRODUCED",
    "VALIDATION_FAILED",
)
CONTINUUM_JOB_STATUSES = ("IN_PROGRESS", "STOPPING", "STOPPED", "FAILED", "COMPLETED")
# The service's risk types (`aws securityagent` RiskType) grouped into coarse
# categories. A value outside this table becomes "other", so an unexpected string
# in the export cannot reach the output.
CONTINUUM_RISK_CATEGORIES = {
    "INSECURE_DIRECT_OBJECT_REFERENCE": "authorization",
    "PRIVILEGE_ESCALATION": "authorization",
    "BUSINESS_LOGIC_VULNERABILITIES": "business logic",
    "DEFAULT_CREDENTIALS": "authentication",
    "JSON_WEB_TOKEN_VULNERABILITIES": "authentication",  # nosec B105 - a finding-category label, not a credential; the heuristic fires on "TOKEN" in the key.
    "CROSS_SITE_SCRIPTING": "input validation",
    "SERVER_SIDE_TEMPLATE_INJECTION": "input validation",
    "COMMAND_INJECTION": "input validation",
    "CODE_INJECTION": "input validation",
    "SQL_INJECTION": "input validation",
    "ARBITRARY_FILE_UPLOAD": "input validation",
    "INSECURE_DESERIALIZATION": "input validation",
    "LOCAL_FILE_INCLUSION": "input validation",
    "PATH_TRAVERSAL": "input validation",
    "XML_EXTERNAL_ENTITY": "input validation",
    "GRAPHQL_VULNERABILITIES": "input validation",
    "INFORMATION_DISCLOSURE": "information disclosure",
    "FILE_ACCESS": "information disclosure",
    "DATABASE_ACCESS": "information disclosure",
    "SERVER_SIDE_REQUEST_FORGERY": "server-side requests",
    "OUTBOUND_SERVICE_REQUEST": "server-side requests",
    "CRYPTOGRAPHIC_VULNERABILITIES": "cryptography",
    "DENIAL_OF_SERVICE": "availability",
    "FILE_DELETION": "data modification",
    "FILE_CREATION": "data modification",
    "DATABASE_MODIFICATION": "data modification",
}
CONTINUUM_DISPOSITION_KEYS = frozenset({"status", "pr", "reason"})
CONTINUUM_REASON_MAX = 120
# What the job's error message must say for the cap to be read as the cause.
_CONTINUUM_CAP_WORDING = re.compile(r"task[\s_-]*hours?|max(?:imum)?[\s_-]*task", re.I)
_NOT_RECORDED = "Not recorded in the export"


class ContinuumRefusal(Exception):
    """The Continuum export cannot be published yet; nothing is written."""


def _read_json_object(path: Path, what: str) -> dict:
    try:
        doc = json.loads(path.read_text(), strict=False)
    except OSError as exc:
        raise ContinuumRefusal(f"cannot read {what} ({path.name}): {exc}") from exc
    except ValueError as exc:
        raise ContinuumRefusal(
            f"{what} ({path.name}) is not valid JSON: {exc}"
        ) from exc
    if not isinstance(doc, dict):
        raise ContinuumRefusal(f"{what} ({path.name}) must be a JSON object")
    return doc


def load_continuum_dispositions(path: Path) -> dict[str, dict]:
    """Read and validate dispositions.json.

    Shape: a JSON object mapping a finding id to either
    `{"status": "fixed", "pr": 123}` or
    `{"status": "accepted", "reason": "<one line, at most 120 characters>"}`.
    Any other key, a missing field, or a field that does not belong to the status
    is refused rather than guessed at, because this file is what gets published.
    """
    doc = _read_json_object(path, "dispositions")
    out: dict[str, dict] = {}
    for fid, entry in doc.items():
        where = f"dispositions[{fid!r}]"
        if not fid.strip():
            raise ContinuumRefusal(f"{where}: finding id must not be empty")
        if not isinstance(entry, dict):
            raise ContinuumRefusal(f"{where}: must be an object")
        extra = sorted(set(entry) - CONTINUUM_DISPOSITION_KEYS)
        if extra:
            raise ContinuumRefusal(f"{where}: unknown key(s) {', '.join(extra)}")
        status = entry.get("status")
        if status == "fixed":
            pr = entry.get("pr")
            if isinstance(pr, bool) or not isinstance(pr, int) or pr < 1:
                raise ContinuumRefusal(
                    f"{where}: 'fixed' needs 'pr' as a positive integer"
                )
            if "reason" in entry:
                raise ContinuumRefusal(f"{where}: 'fixed' takes no 'reason'")
            out[fid] = {"status": "fixed", "pr": pr}
        elif status == "accepted":
            reason = entry.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                raise ContinuumRefusal(
                    f"{where}: 'accepted' needs a non-empty 'reason'"
                )
            reason = " ".join(reason.split())
            if len(reason) > CONTINUUM_REASON_MAX:
                raise ContinuumRefusal(
                    f"{where}: 'reason' is {len(reason)} characters; "
                    f"keep it to {CONTINUUM_REASON_MAX} or fewer"
                )
            if "pr" in entry:
                raise ContinuumRefusal(f"{where}: 'accepted' takes no 'pr'")
            out[fid] = {"status": "accepted", "reason": reason}
        else:
            raise ContinuumRefusal(f'{where}: \'status\' must be "fixed" or "accepted"')
    return out


def _enum(value: object, allowed: tuple[str, ...], default: str) -> str:
    v = str(value or "").strip().upper()
    return v if v in allowed else default


def _continuum_findings(list_doc: dict, detail_doc: dict | None) -> list[dict]:
    """Findings reduced to the fixed vocabulary; every other field is dropped.

    The list is the primary source. The detail export is consulted only to fill a
    field the list lacks, and only for the same enumerated fields, so no title,
    description or endpoint is ever read out of it.
    """
    detail_by_id = {}
    for d in (detail_doc or {}).get("findings") or []:
        if isinstance(d, dict) and d.get("findingId"):
            detail_by_id[str(d["findingId"])] = d
    out = []
    for f in list_doc.get("findingsSummaries") or []:
        if not isinstance(f, dict) or not f.get("findingId"):
            raise ContinuumRefusal("findings-list.json has an entry with no findingId")
        fid = str(f["findingId"])
        d = detail_by_id.get(fid, {})

        def pick(key: str, f=f, d=d):
            return f.get(key) if f.get(key) not in (None, "") else d.get(key)

        confidence = str(pick("confidence") or "").strip().upper()
        status = str(pick("status") or "").strip().upper()
        out.append(
            {
                "id": fid,
                "false_positive": "FALSE_POSITIVE" in (confidence, status),
                "risk_level": _enum(
                    pick("riskLevel"), CONTINUUM_RISK_LEVELS, "UNKNOWN"
                ),
                "validation": _enum(
                    pick("validationStatus"),
                    CONTINUUM_VALIDATION_STATUSES,
                    "NOT_VALIDATED",
                ),
                "category": CONTINUUM_RISK_CATEGORIES.get(
                    str(pick("riskType") or "").strip().upper(), "other"
                ),
            }
        )
    return out


def _continuum_time(value: object):
    """An export timestamp (ISO text or epoch seconds) as an aware datetime."""
    from datetime import datetime

    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        if isinstance(value, str) and value.strip():
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _continuum_job(job_doc: dict | None) -> dict:
    """The job fields the record may carry: a date, an enum status, a cap."""
    job: dict = {}
    jobs = (job_doc or {}).get("pentestJobs")
    if isinstance(jobs, list) and jobs and isinstance(jobs[0], dict):
        job = jobs[0]
    created = _continuum_time(job.get("createdAt"))
    cap = job.get("maxTaskHours")
    err = job.get("errorInformation")
    message = err.get("message") if isinstance(err, dict) else None
    return {
        "date": created.astimezone(timezone.utc).date().isoformat()
        if created
        else None,
        "status": _enum(job.get("status"), CONTINUUM_JOB_STATUSES, "") or None,
        "cap": float(cap)
        if isinstance(cap, (int, float)) and not isinstance(cap, bool)
        else None,
        # Only the fact that the error names task hours is kept, never the message.
        "cap_wording": bool(
            isinstance(message, str) and _CONTINUUM_CAP_WORDING.search(message)
        ),
    }


def _fmt_hours(h: float) -> str:
    return f"{h:g}"


def curate_continuum_stub() -> tuple[str, dict]:
    return (
        _stub(
            "AWS Continuum penetration test",
            "an export directory passed as `CONTINUUM_DIR=<dir>` "
            "(`make security-results`) or `--continuum-dir`, holding "
            "`findings-list.json`, `jobstate.json` and a triaged "
            "`dispositions.json`",
        ),
        {"status": "not-run"},
    )


def curate_continuum(
    export_dir: Path, task_hours_used: float | None = None
) -> tuple[str, dict]:
    """Curate a Continuum export into the public-safe record.

    Raises ContinuumRefusal, writing nothing, when the export is unreadable, the
    dispositions file is missing or malformed, names a finding the export does not
    have, or leaves a finding that is not a false positive without a disposition.
    `task_hours_used` is supplied by the operator because the export does not
    carry it.
    """
    list_doc = _read_json_object(export_dir / "findings-list.json", "findings list")
    detail_path = export_dir / "findings-detail.json"
    detail_doc = (
        _read_json_object(detail_path, "findings detail")
        if detail_path.exists()
        else None
    )
    job_path = export_dir / "jobstate.json"
    job = _continuum_job(
        _read_json_object(job_path, "job state") if job_path.exists() else None
    )

    disp_path = export_dir / CONTINUUM_DISPOSITIONS_FILE
    if not disp_path.exists():
        raise ContinuumRefusal(
            f"{CONTINUUM_DISPOSITIONS_FILE} is missing from the export directory; "
            "triage the findings and write it before publishing"
        )
    dispositions = load_continuum_dispositions(disp_path)

    findings = _continuum_findings(list_doc, detail_doc)
    known = {f["id"] for f in findings}
    unknown = sorted(set(dispositions) - known)
    if unknown:
        raise ContinuumRefusal(
            f"{CONTINUUM_DISPOSITIONS_FILE} names {len(unknown)} finding id(s) the "
            f"export does not contain: {', '.join(unknown)}"
        )
    real = [f for f in findings if not f["false_positive"]]
    untriaged = sorted(f["id"] for f in real if f["id"] not in dispositions)
    if untriaged:
        raise ContinuumRefusal(
            f"{len(untriaged)} finding(s) that are not false positives have no "
            f"disposition in {CONTINUUM_DISPOSITIONS_FILE}: {', '.join(untriaged)}"
        )

    by_level = {lv: 0 for lv in CONTINUUM_RISK_LEVELS}
    by_validation = {v: 0 for v in CONTINUUM_VALIDATION_STATUSES}
    for f in real:
        by_level[f["risk_level"]] += 1
        by_validation[f["validation"]] += 1

    def line(f: dict) -> str:
        d = dispositions[f["id"]]
        text = (
            f"fixed in #{d['pr']}"
            if d["status"] == "fixed"
            else f"accepted: {redact(d['reason'])}"
        )
        return f"{f['category']} — {text}"

    def section(title: str, validation: str) -> list[str]:
        rows = sorted(line(f) for f in real if f["validation"] == validation)
        if not rows:
            return [f"### {title}", "", "None.", ""]
        return (
            [f"### {title}", ""] + [f"{i}. {r}" for i, r in enumerate(rows, 1)] + [""]
        )

    cap = job["cap"]
    cap_reached = (
        task_hours_used is not None and cap is not None and task_hours_used >= cap
    )
    cap_ended = (
        "Yes" if (cap_reached or job["cap_wording"]) else "Not indicated by the export"
    )
    used = _fmt_hours(task_hours_used) if task_hours_used is not None else _NOT_RECORDED
    fixed = sum(1 for f in real if dispositions[f["id"]]["status"] == "fixed")

    lines = [
        "# AWS Continuum Penetration Test",
        "",
        "An AWS Continuum (`aws securityagent`) penetration test of a throwaway "
        "deployment of this release, probing the web UI and REST API as signed-in "
        "Admin, Author and Viewer users. This record carries counts, a coarse "
        "category and a disposition for each finding. Titles, descriptions, "
        "endpoints, operation names, parameters, payloads and reproduction detail "
        "are not published.",
        "",
        "## Run",
        "",
        "| Field | Value |",
        "|-------|-------|",
        f"| Run date (UTC) | {job['date'] or _NOT_RECORDED} |",
        f"| Job status | {job['status'] or _NOT_RECORDED} |",
        f"| Task hours used | {used} |",
        "| Task-hour cap (`MAX_TASK_HOURS`) | "
        f"{_fmt_hours(cap) if cap is not None else _NOT_RECORDED} |",
        f"| Ended by the cap | {cap_ended} |",
        "",
        "## Findings",
        "",
        f"{len(findings)} reported, {len(findings) - len(real)} marked false "
        f"positive. The counts below cover the {len(real)} that are not.",
        "",
        "| Risk level | Count |",
        "|------------|-------|",
    ]
    lines += [f"| {lv.capitalize()} | {by_level[lv]} |" for lv in CONTINUUM_RISK_LEVELS]
    lines += ["", "| Validation status | Count |", "|-------------------|-------|"]
    lines += [
        f"| {v.replace('_', ' ').capitalize()} | {by_validation[v]} |"
        for v in CONTINUUM_VALIDATION_STATUSES
    ]
    lines += [
        "",
        "## Dispositions",
        "",
        "Maintainers fix confirmed findings directly. Each line gives the coarse "
        "category of one finding and what became of it.",
        "",
    ]
    lines += section("Confirmed", "CONFIRMED")
    lines += section("Not validated", "NOT_VALIDATED")
    meta = {
        "status": "ok",
        "gate": "recorded",
        "reported": len(findings),
        "real": len(real),
        "confirmed": by_validation["CONFIRMED"],
        "fixed": fixed,
        "accepted": len(real) - fixed,
    }
    return "\n".join(lines), meta


# ---------------------------------------------------------------------------
# MANIFEST.
# ---------------------------------------------------------------------------


def write_manifest(out_dir: Path, version: str, date: str, per_test: dict) -> None:
    def gate_of(k: str) -> str:
        m = per_test.get(k, {})
        if m.get("status") == "not-run":
            return "not run"
        g = m.get("gate", "?")
        return {  # nosec B105 - "pass"/"fail" are gate-status labels, not credentials; Bandit's hardcoded-password heuristic fires on the dict-key substring.
            "pass": "PASS ✅",
            "fail": "FAIL ❌",
            # No hard failure, but some checks did not establish anything. The
            # snapshot is a published audit artifact, so it must not put an
            # unqualified PASS over a run with checks that could not be run.
            "pass-with-reservations": "PASS with reservations ⚠️",
        }.get(g, str(g))

    cm = per_test.get("continuum", {})
    if cm.get("status") == "ok":
        continuum_detail = (
            f"{cm['confirmed']} confirmed, {cm['fixed']} fixed, "
            f"{cm['accepted']} accepted of {cm['real']} not false positive"
        )
    else:
        continuum_detail = "no export"
    continuum_row = (
        f"| [AWS Continuum pentest](./continuum.md) | {gate_of('continuum')} | "
        f"{continuum_detail} |"
    )

    lines = [
        f"# Security Test Snapshot — {version}",
        "",
        "Auditable, public-safe summary of this release's security tests. "
        "Environment-specific identifiers (account IDs, pool IDs, API "
        "hostnames, request IDs, local paths) are redacted; raw reports live "
        "in gitignored `scratch/`/`.srt/` and are not published.",
        "",
        "## Provenance",
        "",
        "| Field | Value |",
        "|-------|-------|",
        f"| Release version | `{version}` |",
        f"| Git SHA | `{_git_sha()}` |",
        f"| Snapshot date | {date} |",
        "| Curated by | `scripts/security/curate_results.py` |",
        "",
        "## Results",
        "",
        "| Test | Gate | Detail |",
        "|------|------|--------|",
        f"| [SRT — SAST & deps](./srt.md) | {gate_of('srt')} | "
        f"{per_test.get('srt', {}).get('open_high', '?')} open/reopened HIGH of "
        f"{per_test.get('srt', {}).get('total', '?')} tracked"
        # A PASS reached by scoping findings out of the gate says so here. The
        # count is a property of the snapshot a reader acts on: it is the
        # difference between "nothing was found" and "what was found does not
        # block", and only one of those two is worth a second look.
        + (
            f", {per_test['srt']['name_scoped']} scoped out"
            if per_test.get("srt", {}).get("name_scoped")
            else ""
        )
        + " |",
        f"| [RBAC — static](./rbac-static.md) | {gate_of('rbac_static')} | "
        f"{per_test.get('rbac_static', {}).get('fail', '?')} fail, "
        f"{per_test.get('rbac_static', {}).get('warn', '?')} known-gap warn |",
        f"| [RBAC — dynamic](./rbac-dynamic.md) | {gate_of('rbac_dynamic')} | "
        f"{per_test.get('rbac_dynamic', {}).get('checks', '?')} checks, "
        f"{per_test.get('rbac_dynamic', {}).get('hard_fail', '?')} hard fail, "
        f"{per_test.get('rbac_dynamic', {}).get('inconclusive', '?')} not run |",
        f"| [ZAP DAST](./zap-dast.md) | {gate_of('zap')} | "
        f"High={per_test.get('zap', {}).get('alerts', {}).get('High', '?')} |",
        # No blank line before this row: Markdown ends a table at the first line
        # that is not a row, so one here renders the Continuum row as a stray
        # paragraph below the table.
        continuum_row,
        "",
        "See [`security/README.md`](../../README.md) for what each test covers "
        "and how to run it.",
    ]
    _write(out_dir / "MANIFEST.md", "\n".join(lines))


# ---------------------------------------------------------------------------
# Main.
# ---------------------------------------------------------------------------


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Curate security-test outputs into a public-safe snapshot."
    )
    ap.add_argument(
        "--version",
        default=_repo_version(),
        help="Snapshot version label (default: repo VERSION file).",
    )
    ap.add_argument(
        "--date",
        required=True,
        help="Snapshot date YYYY-MM-DD (pass explicitly; the tool does not "
        "read the wall clock).",
    )
    ap.add_argument(
        "--srt-issues",
        default=None,
        help="Path to SRT issues.json. Default: the live scan results "
        "(.srt/issues.json) if present, else the committed disposition "
        "register (scripts/srt/issues.json).",
    )
    ap.add_argument(
        "--rbac-dynamic-dir",
        default=None,
        help="RBAC dynamic report dir (default: newest under "
        "scratch/api-test-results/).",
    )
    ap.add_argument(
        "--rbac-static",
        default=None,
        help="File with captured `make api-test-static` stdout.",
    )
    ap.add_argument(
        "--zap-dir",
        default=None,
        help="ZAP report dir (default: newest under scratch/zap-reports/).",
    )
    ap.add_argument(
        "--continuum-dir",
        default=None,
        help="Directory holding a Continuum export (findings-list.json, "
        "jobstate.json, optionally findings-detail.json) and the triager's "
        "dispositions.json. Omit to record the test as not run. Refuses, "
        "writing nothing, while any finding that is not a false positive has "
        "no disposition.",
    )
    ap.add_argument(
        "--continuum-task-hours-used",
        type=float,
        default=None,
        help="Task hours the Continuum job used. The export does not carry it; "
        "read it from the service console.",
    )
    args = ap.parse_args()

    # Curate Continuum first: a refusal must leave the snapshot untouched.
    try:
        if args.continuum_dir:
            continuum_md, continuum_meta = curate_continuum(
                Path(args.continuum_dir), args.continuum_task_hours_used
            )
        else:
            continuum_md, continuum_meta = curate_continuum_stub()
    except ContinuumRefusal as exc:
        print(f"REFUSED: Continuum snapshot not written: {exc}", file=sys.stderr)
        return 2

    out_dir = RESULTS_ROOT / args.version
    out_dir.mkdir(parents=True, exist_ok=True)
    shown = (
        out_dir.relative_to(REPO_ROOT) if out_dir.is_relative_to(REPO_ROOT) else out_dir
    )
    print(f"Curating security snapshot → {shown}")

    rbac_dyn_dir = (
        Path(args.rbac_dynamic_dir)
        if args.rbac_dynamic_dir
        else _latest_dir(str(REPO_ROOT / "scratch" / "api-test-results" / "*"))
    )
    zap_dir = (
        Path(args.zap_dir)
        if args.zap_dir
        else _latest_dir(str(REPO_ROOT / "scratch" / "zap-reports"))
    )
    rbac_static = Path(args.rbac_static) if args.rbac_static else None

    if args.srt_issues:
        srt_issues = Path(args.srt_issues)
    else:
        live = REPO_ROOT / ".srt" / "issues.json"
        srt_issues = (
            live if live.exists() else (REPO_ROOT / "scripts" / "srt" / "issues.json")
        )

    per_test: dict = {}

    srt_md, per_test["srt"] = curate_srt(srt_issues)
    _write(out_dir / "srt.md", srt_md)

    static_md, per_test["rbac_static"] = curate_rbac_static(rbac_static)
    _write(out_dir / "rbac-static.md", static_md)

    dyn_md, per_test["rbac_dynamic"] = curate_rbac_dynamic(rbac_dyn_dir)
    _write(out_dir / "rbac-dynamic.md", dyn_md)

    zap_md, per_test["zap"] = curate_zap(zap_dir)
    _write(out_dir / "zap-dast.md", zap_md)

    per_test["continuum"] = continuum_meta
    _write(out_dir / "continuum.md", continuum_md)

    write_manifest(out_dir, args.version, args.date, per_test)

    not_run = [k for k, v in per_test.items() if v.get("status") == "not-run"]
    if not_run:
        print(
            f"\n⚠️  {len(not_run)} test(s) had no raw report and got a stub: "
            f"{', '.join(not_run)}"
        )
    print(
        "\nDone. Review the files before committing (they are public-safe by "
        "construction, but eyeball the redactions)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
