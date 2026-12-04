#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Turn a dependency-audit report into version bumps before the gate goes red.

``scripts/security/dep_audit.py --json`` reports three kinds of advisory against
the pinned dependencies: ones that fail the gate now, ones below its threshold,
and *unmapped* ones that GitHub has published but not yet tied to a package.
The unmapped ones are the gate's future failures: each starts gating the day
GitHub maps it. This script reads the report and plans a fix for each finding
that has a fix, so the bump can land before any pipeline fails on it.

It is deterministic on purpose: no model reads the report or writes a change.
Every decision below is a rule a test pins.

CLASSES
-------
- ``auto`` — an npm package that only arrives transitively, bumped within its
  current major to the lowest release at or above the fixed version that is
  older than the tree's ``min-release-age``. Applied as a version-scoped
  ``overrides`` entry (``"pkg@^7.0.0": "^7.1.2"``), so a different major of the
  same package elsewhere in the tree is not moved. The workflow merges these
  once the pull request's checks pass.
- ``review`` — a direct dependency (declared in the ``package.json`` beside the
  lockfile). The bump is applied to the declared range, in a separate pull
  request that is left for a person to merge.
- ``human`` — nothing is applied: the fix needs a new major of a transitive
  package, no fixed release exists, every fixed release is still inside the
  release-age window, the finding is a Python one, or an applied override did
  not take. Where waiting is the remedy, an allowlist entry is *proposed* with
  an ``expires`` date. This script never writes the allowlist; a proposal is
  text in the pull request and in the notification, for a person to judge.

Python findings are all ``human``: their pins are spread across ``uv.lock`` and
per-function ``requirements.txt`` files with deliberate ceilings (the boto3 pin
is one), and a mechanical bump there is not safe to merge unattended.

USAGE
-----
    dep_steward.py plan  --report dep-audit-report.json --out plan.json [--markdown plan.md]
    dep_steward.py apply --plan plan.json --class auto|review
    dep_steward.py verify --plan plan.json --report patched-report.json
    dep_steward.py notify --plan plan.json [--note TEXT]

``apply`` edits the working tree and rewrites the plan, demoting any item whose
override did not take to ``human``. The workflow turns the result into a patch.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess  # nosec B404 - fixed argv: npm and git, no shell
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dep_audit  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
REGISTRY = "https://registry.npmjs.org/"
#: The tree whose ``.npmrc`` states the repository's release-age policy, used for
#: a lockfile whose own directory carries no ``.npmrc``.
POLICY_NPMRC = REPO_ROOT / "src" / "ui" / ".npmrc"
#: Days until a finding with no fixed release is looked at again.
REVISIT_DAYS = 30
#: Severities of an unmapped advisory worth acting on before it is mapped.
UNMAPPED_SEVERITIES = {"HIGH", "CRITICAL"}
DEP_SECTIONS = (
    "dependencies",
    "devDependencies",
    "optionalDependencies",
    "peerDependencies",
)
#: Ops in ``dep_audit._UNMAPPED_HEAD`` whose ``hi`` is the first fixed release.
#: The inclusive ones ("through 6.0.4") name the last vulnerable release instead,
#: which says nothing about whether a fix exists.
FIX_NAMING_OPS = {"before", "prior to", "<"}

Fetcher = Callable[[str], Dict[str, Any]]


# --------------------------------------------------------------------------- #
# Versions
# --------------------------------------------------------------------------- #


def parse_version(text: str) -> Optional[Tuple[int, int, int]]:
    """``1.2.3`` -> (1, 2, 3); None for a prerelease or anything unparseable."""
    m = re.fullmatch(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", text.strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0))


def line_of(v: Tuple[int, int, int]) -> Tuple[int, ...]:
    """The semver compatibility line: the major, or ``0.minor`` below 1.0."""
    return (0, v[1]) if v[0] == 0 else (v[0],)


def line_range(v: Tuple[int, int, int]) -> str:
    """A caret range covering exactly ``line_of(v)``."""
    return f"^0.{v[1]}.0" if v[0] == 0 else f"^{v[0]}.0.0"


def release_age_days(npmrc: Path) -> int:
    for path in (npmrc, POLICY_NPMRC):
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                m = re.match(r"\s*min-release-age\s*=\s*(\d+)\s*$", line)
                if m:
                    return int(m.group(1))
    return 7


# --------------------------------------------------------------------------- #
# Findings -> candidates
# --------------------------------------------------------------------------- #


def unmapped_floor(summary: str) -> Optional[str]:
    """The first fixed release an unmapped advisory's summary names, if any."""
    m = dep_audit._UNMAPPED_HEAD.match(summary or "")
    if not m or m.group("op").lower() not in FIX_NAMING_OPS:
        return None
    return m.group("hi")


def candidates(report: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One entry per (ecosystem, package, version), merging advisory ids.

    ``floors`` holds every fixed version an advisory names; the one that matters
    is chosen later, against the current version's line.
    """
    merged: Dict[Tuple[str, str, str], Dict[str, Any]] = {}

    def add(f: Dict[str, Any], source: str, floors: List[str]) -> None:
        key = (f["ecosystem"], f["package"], f["version"])
        c = merged.setdefault(
            key,
            {
                "ecosystem": f["ecosystem"],
                "package": f["package"],
                "version": f["version"],
                "ids": [],
                "severity": "",
                "sources": [],
                "advisories": [],
            },
        )
        if f["id"] not in c["ids"]:
            c["ids"].append(f["id"])
        if source not in c["sources"]:
            c["sources"].append(source)
        sev = f.get("severity", "")
        if dep_audit.RANK.get(sev, 0) > dep_audit.RANK.get(c["severity"], 0):
            c["severity"] = sev
        c["advisories"].append({"id": f["id"], "severity": sev, "floors": floors})

    # A package@version a person has already triaged is theirs to revisit; an
    # alias of the same advisory below the threshold (a PYSEC twin of an
    # allowlisted GHSA) would otherwise reopen it every day.
    triaged = {(f["package"], f["version"]) for f in report.get("allowlisted", [])}
    for f in report.get("gating", []):
        add(f, "gating", list(f.get("fixed_in", [])))
    for f in report.get("below_threshold", []):
        if f.get("fixed_in") and (f["package"], f["version"]) not in triaged:
            add(f, "below threshold", list(f["fixed_in"]))
    for f in (report.get("unmapped") or {}).get("findings", []):
        if f.get("severity") in UNMAPPED_SEVERITIES:
            floor = unmapped_floor(f.get("summary", ""))
            add(f, "unmapped", [floor] if floor else [])
    return [merged[k] for k in sorted(merged)]


def required_floor(
    current: Tuple[int, int, int], advisories: List[Dict[str, Any]]
) -> Tuple[Optional[Tuple[int, int, int]], Optional[Tuple[int, int, int]]]:
    """(floor on the current line, lowest fix on a later line).

    Every advisory has to be satisfied at once, so the floor on the current line
    is the highest of the per-advisory floors. An advisory with no fix above the
    current version on its line makes the line unfixable (first value None).
    """
    floor: Optional[Tuple[int, int, int]] = (0, 0, 0)
    later: Optional[Tuple[int, int, int]] = None
    for adv in advisories:
        fixes = sorted(
            v
            for v in (parse_version(x) for x in adv["floors"])
            if v is not None and v > current
        )
        same = [v for v in fixes if line_of(v) == line_of(current)]
        other = [v for v in fixes if line_of(v) > line_of(current)]
        if other and (later is None or other[0] > later):
            later = other[0]
        if not same:
            floor = None
        elif floor is not None and same[0] > floor:
            floor = same[0]
    return floor, later


def choose_release(
    meta: Dict[str, Any],
    current: Tuple[int, int, int],
    floor: Tuple[int, int, int],
    age_days: int,
    now: dt.datetime,
) -> Tuple[Optional[str], Optional[dt.date]]:
    """(lowest installable release on the line at or above ``floor``, or None;
    the date the lowest such release becomes installable, if none is yet)."""
    times = meta.get("time", {})
    on_line: List[Tuple[Tuple[int, int, int], str, dt.datetime]] = []
    for text in meta.get("versions", {}):
        v = parse_version(text)
        if v is None or v < floor or line_of(v) != line_of(current):
            continue
        published = times.get(text)
        if not published:
            continue
        when = dt.datetime.fromisoformat(published.replace("Z", "+00:00"))
        on_line.append((v, text, when))
    on_line.sort()
    cutoff = now - dt.timedelta(days=age_days)
    for _v, text, when in on_line:
        if when <= cutoff:
            return text, None
    if on_line:
        first = min(when for _v, _t, when in on_line)
        return None, (first + dt.timedelta(days=age_days)).date()
    return None, None


# --------------------------------------------------------------------------- #
# Lockfiles
# --------------------------------------------------------------------------- #


def lockfiles(root: Path = REPO_ROOT) -> List[Path]:
    """Every package-lock.json the manifest generator reads (git ls-files)."""
    out = subprocess.run(  # nosec B603 B607 - fixed argv
        [
            "git",
            "-C",
            str(root),
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            "--",
            ":(glob)**/package-lock.json",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return sorted(root / p for p in out.split("\0") if p and (root / p).is_file())


def lock_versions(lock: Dict[str, Any], name: str) -> List[str]:
    return sorted(
        {
            v.get("version", "")
            for k, v in (lock.get("packages") or {}).items()
            if k and k.split("node_modules/")[-1] == name
        }
    )


def is_direct(pkg_json: Dict[str, Any], name: str) -> bool:
    return any(name in (pkg_json.get(s) or {}) for s in DEP_SECTIONS)


# --------------------------------------------------------------------------- #
# Planning
# --------------------------------------------------------------------------- #


def fetch_registry(name: str) -> Dict[str, Any]:
    url = REGISTRY + urllib.parse.quote(name, safe="@")
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:  # nosec B310 - https
        return json.loads(resp.read().decode("utf-8"))


def _proposal(c: Dict[str, Any], expires: dt.date, why: str) -> List[Dict[str, Any]]:
    return [
        {
            "id": adv_id,
            "package": c["package"],
            "severity": c["severity"] or "UNSPECIFIED",
            "reason": f"REVIEW: state why this is not reachable here. {why}",
            "expires": expires.isoformat(),
        }
        for adv_id in c["ids"]
    ]


def plan_items(
    report: Dict[str, Any],
    locks: List[Path],
    fetch: Fetcher = fetch_registry,
    now: Optional[dt.datetime] = None,
    root: Path = REPO_ROOT,
) -> List[Dict[str, Any]]:
    now = now or dt.datetime.now(dt.timezone.utc)
    items: List[Dict[str, Any]] = []
    meta_cache: Dict[str, Dict[str, Any]] = {}
    loaded = [
        (
            p,
            json.loads(p.read_text(encoding="utf-8")),
            json.loads((p.parent / "package.json").read_text(encoding="utf-8"))
            if (p.parent / "package.json").is_file()
            else {},
        )
        for p in locks
    ]

    for c in candidates(report):
        base = {
            "ecosystem": c["ecosystem"],
            "package": c["package"],
            "from": c["version"],
            "ids": c["ids"],
            "severity": c["severity"],
            "sources": c["sources"],
        }
        if c["ecosystem"] != "npm":
            items.append(
                {
                    **base,
                    "class": "human",
                    "reason": "Python pins are not bumped automatically; "
                    "see the advisory for the fixed release",
                }
            )
            continue
        current = parse_version(c["version"])
        homes = [
            (p, pj)
            for p, lock, pj in loaded
            if c["version"] in lock_versions(lock, c["package"])
        ]
        if current is None or not homes:
            items.append(
                {
                    **base,
                    "class": "human",
                    "reason": "the version could not be parsed or found in a lockfile",
                }
            )
            continue
        floor, later = required_floor(current, c["advisories"])
        for lock_path, pkg_json in homes:
            rel = str(lock_path.relative_to(root))
            item = {**base, "lockfile": rel}
            age = release_age_days(lock_path.parent / ".npmrc")
            if floor is None:
                if later is not None:
                    item.update(
                        {
                            "class": "human",
                            "to": ".".join(map(str, later)),
                            "reason": f"the fix needs a new major ({line_range(later)}); "
                            "upgrade the package that depends on it",
                        }
                    )
                else:
                    revisit = (now + dt.timedelta(days=REVISIT_DAYS)).date()
                    item.update(
                        {
                            "class": "human",
                            "reason": "no fixed release is published",
                            "allowlist_proposal": _proposal(
                                c,
                                revisit,
                                "No fixed release is published; look again "
                                f"by {revisit.isoformat()}.",
                            ),
                        }
                    )
                items.append(item)
                continue
            if c["package"] not in meta_cache:
                meta_cache[c["package"]] = fetch(c["package"])
            to, installable = choose_release(
                meta_cache[c["package"]], current, floor, age, now
            )
            if to is None and installable is not None:
                item.update(
                    {
                        "class": "human",
                        "reason": f"every fixed release is younger than the "
                        f"{age}-day release age; installable from "
                        f"{installable.isoformat()}",
                        "allowlist_proposal": _proposal(
                            c,
                            installable,
                            f"Fixed in {'.'.join(map(str, floor))} or later, which "
                            f"cannot be installed before {installable.isoformat()} "
                            f"(min-release-age={age}).",
                        ),
                    }
                )
            elif to is None:
                item.update(
                    {
                        "class": "human",
                        "reason": "the registry lists no release at or above "
                        f"{'.'.join(map(str, floor))} on this line",
                    }
                )
            elif is_direct(pkg_json, c["package"]):
                item.update({"class": "review", "to": to})
            else:
                item.update(
                    {
                        "class": "auto",
                        "to": to,
                        "override_key": f"{c['package']}@{line_range(current)}",
                    }
                )
            items.append(item)
    return items


# --------------------------------------------------------------------------- #
# Applying
# --------------------------------------------------------------------------- #


def apply_override(pkg_json: Dict[str, Any], item: Dict[str, Any]) -> bool:
    """Add or raise the version-scoped override; False when it cannot be placed.

    A plain (unscoped) override for the same package already decides every copy
    of it, so it is raised in place rather than shadowed; a nested object there
    is someone's deliberate tree surgery and is left to a person.
    """
    overrides = pkg_json.setdefault("overrides", {})
    plain = overrides.get(item["package"])
    if isinstance(plain, dict):
        return False
    key = item["package"] if isinstance(plain, str) else item["override_key"]
    overrides[key] = f"^{item['to']}"
    return True


def apply_direct(pkg_json: Dict[str, Any], item: Dict[str, Any]) -> bool:
    changed = False
    for section in DEP_SECTIONS:
        deps = pkg_json.get(section) or {}
        if item["package"] in deps:
            deps[item["package"]] = f"^{item['to']}"
            changed = True
    return changed


def npm_lock(directory: Path) -> None:
    subprocess.run(  # nosec B603 B607 - fixed argv, no lifecycle scripts
        ["npm", "install", "--package-lock-only", "--ignore-scripts", "--no-audit"],
        cwd=directory,
        check=True,
    )


def apply_items(
    items: List[Dict[str, Any]],
    klass: str,
    root: Path = REPO_ROOT,
    lock: Callable[[Path], None] = npm_lock,
) -> None:
    """Apply every item of ``klass``, one lockfile at a time, demoting to
    ``human`` any whose change could not be placed or did not take."""
    by_lock: Dict[str, List[Dict[str, Any]]] = {}
    for it in items:
        if it["class"] == klass:
            by_lock.setdefault(it["lockfile"], []).append(it)
    for rel, group in sorted(by_lock.items()):
        lock_path = root / rel
        pkg_path = lock_path.parent / "package.json"
        original = (pkg_path.read_text(encoding="utf-8"), lock_path.read_bytes())
        pkg_json = json.loads(original[0])
        placed = []
        for it in group:
            ok = (apply_override if klass == "auto" else apply_direct)(pkg_json, it)
            if ok:
                placed.append(it)
            else:
                it.update(
                    {"class": "human", "reason": "an existing override decides it"}
                )
        if not placed:
            continue
        ending = "\n" if original[0].endswith("\n") else ""
        pkg_path.write_text(
            json.dumps(pkg_json, indent=2, ensure_ascii=False) + ending,
            encoding="utf-8",
        )
        try:
            lock(lock_path.parent)
            relocked = json.loads(lock_path.read_text(encoding="utf-8"))
        except (subprocess.CalledProcessError, ValueError) as exc:
            relocked, failure = None, f"npm could not relock: {exc}"
        else:
            failure = ""
        stuck = [
            it
            for it in placed
            if relocked is None or it["from"] in lock_versions(relocked, it["package"])
        ]
        if stuck:
            # All or nothing per lockfile: a partial relock is not what was tested.
            pkg_path.write_text(original[0], encoding="utf-8")
            lock_path.write_bytes(original[1])
            for it in placed:
                it.update(
                    {
                        "class": "human",
                        "reason": failure
                        or "the relock still resolves the vulnerable version",
                    }
                )


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #


def markdown(items: List[Dict[str, Any]]) -> str:
    titles = {
        "auto": "Merged when every check passes (transitive, same major)",
        "review": "Needs a person to merge (direct dependency)",
        "human": "Needs a person to decide (nothing applied)",
    }
    out: List[str] = []
    for klass in ("auto", "review", "human"):
        rows = [it for it in items if it["class"] == klass]
        if not rows:
            continue
        out.append(f"### {titles[klass]}\n")
        for it in rows:
            target = f" → `{it['to']}`" if it.get("to") else ""
            where = f" in `{it['lockfile']}`" if it.get("lockfile") else ""
            reason = f" — {it['reason']}" if it.get("reason") else ""
            out.append(
                f"- **{it['ecosystem']}:{it['package']}** `{it['from']}`{target}"
                f"{where} ({it['severity'] or 'unrated'}; "
                f"{', '.join(it['ids'])}; {', '.join(it['sources'])}){reason}"
            )
            if it.get("allowlist_proposal"):
                out.append(
                    "  <details><summary>Proposed allowlist entry (not written)"
                    "</summary>\n\n  ```json\n"
                    + "\n".join(
                        "  " + line
                        for line in json.dumps(
                            it["allowlist_proposal"], indent=2
                        ).splitlines()
                    )
                    + "\n  ```\n  </details>"
                )
        out.append("")
    return "\n".join(out) if out else "Nothing to do.\n"


def verify(
    items: List[Dict[str, Any]], patched: Dict[str, Any], klass: str
) -> List[str]:
    """Items of ``klass`` whose package@version the patched tree still reports."""
    still = {
        (f["package"], f["version"])
        for kind in ("gating", "below_threshold", "allowlisted")
        for f in patched.get(kind, [])
    }
    still |= {
        (f["package"], f["version"])
        for f in (patched.get("unmapped") or {}).get("findings", [])
    }
    return sorted(
        f"{it['package']}@{it['from']}"
        for it in items
        if it["class"] == klass and (it["package"], it["from"]) in still
    )


def attention_key(items: List[Dict[str, Any]]) -> str:
    """A fingerprint of what needs a person, so a set already posted is not
    posted again every day; empty when nothing does."""
    import hashlib

    keys = sorted(
        f"{it['class']}|{it['package']}|{it['from']}|{it.get('lockfile', '')}"
        for it in items
        if it["class"] in ("review", "human")
    )
    if not keys:
        return ""
    return hashlib.sha256("\n".join(keys).encode("utf-8")).hexdigest()[:16]


def notify(text: str, webhook: str) -> None:
    body = json.dumps({"text": text}).encode("utf-8")
    req = urllib.request.Request(
        webhook, data=body, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=30):  # nosec B310 - https webhook
        pass


# --------------------------------------------------------------------------- #
# Publishing (GitHub Actions only; needs GH_TOKEN and a checkout of develop)
# --------------------------------------------------------------------------- #

#: Files an auto pull request may change. Anything else in its diff stops the
#: merge: the patch was produced by ``apply``, so a stray path means something
#: other than this script wrote to the branch.
AUTO_PATHS = re.compile(r"(^|/)package(-lock)?\.json$")
GOOD_CONCLUSIONS = {"SUCCESS", "NEUTRAL", "SKIPPED"}


def _run(*argv: str, cwd: Path = REPO_ROOT) -> str:
    return subprocess.run(  # nosec B603 - fixed argv from this module
        list(argv), cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


def _set_output(key: str, value: str) -> None:
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"{key}={value}\n")


def _authed_git() -> Tuple[str, ...]:
    """``git`` carrying ``GH_TOKEN`` for this one command only.

    The checkout stores no credential (``persist-credentials: false``), so the
    token is never written to ``.git/config`` where any later process could read
    it; it is passed as a per-command header instead.
    """
    import base64

    token = os.environ.get("GH_TOKEN", "")
    if not token:
        return ("git",)
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return (
        "git",
        "-c",
        f"http.https://github.com/.extraheader=AUTHORIZATION: basic {basic}",
    )


def open_pr(klass: str, patch: Path, items: List[Dict[str, Any]], base: str) -> str:
    """Push ``patch`` to this class's fixed branch and open or update its pull
    request. One branch per class, force-pushed, so a re-run replaces the batch
    instead of stacking a second pull request beside it."""
    if not patch.is_file() or not patch.read_text(encoding="utf-8").strip():
        return ""
    branch = f"dep-steward/{klass}"
    _run("git", "checkout", "-B", branch, f"origin/{base}")
    _run("git", "apply", "--index", str(patch))
    title = (
        "Bump vulnerable transitive npm dependencies"
        if klass == "auto"
        else "Bump vulnerable direct npm dependencies (review)"
    )
    _run("git", "commit", "-m", title)
    _run(*_authed_git(), "push", "--force", "origin", f"HEAD:refs/heads/{branch}")
    body = (
        "Opened by the dependency steward (`scripts/security/dep_steward.py`) from "
        "the daily dependency audit.\n\n"
        + (
            "Every bump here is transitive and within its current major, so this "
            "pull request is merged once every check passes.\n\n"
            if klass == "auto"
            else "These bump direct dependencies, so they wait for a person.\n\n"
        )
        + markdown([it for it in items if it["class"] == klass])
    )
    existing = json.loads(
        _run(
            "gh", "pr", "list", "--head", branch, "--state", "open", "--json", "number"
        )
    )
    if existing:
        number = str(existing[0]["number"])
        _run("gh", "pr", "edit", number, "--title", title, "--body", body)
    else:
        url = _run(
            "gh", "pr", "create", "--base", base, "--head", branch,
            "--title", title, "--body", body,
        ).strip()  # fmt: skip
        number = url.rstrip("/").rsplit("/", 1)[-1]
    return number


def required_contexts(base: str) -> List[str]:
    """Every check a pull request into ``base`` produces that could be required,
    derived from the workflows the same way the branch-protection check does."""
    sys.path.insert(0, str(REPO_ROOT / "scripts" / "sdlc"))
    import check_branch_protection as cbp

    return sorted(
        {
            c.context
            for c in cbp.discover_check_contexts(REPO_ROOT / ".github/workflows", base)
            if c.required_eligible
        }
    )


def checks_verdict(rollup: List[Dict[str, Any]], required: List[str]) -> str:
    """``pass``, ``fail`` or ``pending`` for a pull request's check rollup."""
    seen: Dict[str, str] = {}
    for c in rollup:
        name = c.get("name") or c.get("context") or ""
        if c.get("__typename") == "StatusContext":
            state = (c.get("state") or "").upper()
            verdict = (
                "pass" if state == "SUCCESS" else "pending" if state in ("PENDING", "EXPECTED") else "fail"
            )  # fmt: skip
        elif (c.get("status") or "").upper() != "COMPLETED":
            verdict = "pending"
        else:
            verdict = (
                "pass" if (c.get("conclusion") or "").upper() in GOOD_CONCLUSIONS else "fail"
            )  # fmt: skip
        if verdict == "fail" or seen.get(name) != "fail":
            seen[name] = verdict
    if "fail" in seen.values():
        return "fail"
    if any(seen.get(r) != "pass" for r in required) or "pending" in seen.values():
        return "pending"
    return "pass"


def merge_when_green(
    number: str,
    items: List[Dict[str, Any]],
    base: str,
    deadline_minutes: int,
    check_only: bool = False,
    required: Optional[List[str]] = None,
) -> int:
    import time

    if required is None:
        required = required_contexts(base)
    end = time.monotonic() + deadline_minutes * 60
    while True:
        pr = json.loads(
            _run(
                "gh", "pr", "view", number, "--json",
                "state,headRefOid,files,statusCheckRollup",
            )
        )  # fmt: skip
        if pr["state"] != "OPEN":
            print(f"pull request #{number} is {pr['state']}; not merging")
            return 1
        stray = [f["path"] for f in pr["files"] if not AUTO_PATHS.search(f["path"])]
        if stray:
            print(f"❌ #{number} changes files the steward never writes: {stray}")
            return 1
        verdict = checks_verdict(pr["statusCheckRollup"] or [], required)
        if verdict == "fail":
            print(f"❌ a check failed on #{number}; leaving it for a person")
            return 1
        if verdict == "pass":
            break
        if time.monotonic() > end:
            print(f"❌ #{number}'s checks did not finish within {deadline_minutes}m")
            return 1
        time.sleep(60)
    if check_only:
        print(f"✅ every check passed on #{number}")
        return 0
    _run(
        "gh", "pr", "merge", number, "--merge", "--delete-branch",
        "--match-head-commit", pr["headRefOid"],
    )  # fmt: skip
    print(f"✅ merged #{number}")
    close_superseded_dependabot(number, items)
    return 0


def close_superseded_dependabot(number: str, items: List[Dict[str, Any]]) -> None:
    merged = {
        (it["package"], "/" + str(Path(it["lockfile"]).parent))
        for it in items
        if it["class"] == "auto"
    }
    open_prs = json.loads(
        _run(
            "gh", "pr", "list", "--author", "app/dependabot", "--state", "open",
            "--json", "number,title",
        )
    )  # fmt: skip
    for pr in open_prs:
        m = re.match(r"Bump (\S+) from \S+ to \S+ in (\S+)", pr["title"])
        if m and (m.group(1), m.group(2)) in merged:
            _run(
                "gh", "pr", "close", str(pr["number"]), "--comment",
                f"Superseded by #{number}, which the dependency steward merged.",
            )  # fmt: skip


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--report", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--markdown")
    a = sub.add_parser("apply")
    a.add_argument("--plan", required=True)
    a.add_argument("--class", dest="klass", choices=("auto", "review"), required=True)
    v = sub.add_parser("verify")
    v.add_argument("--plan", required=True)
    v.add_argument("--report", required=True)
    v.add_argument("--class", dest="klass", choices=("auto", "review"), required=True)
    n = sub.add_parser("notify")
    n.add_argument("--plan")
    n.add_argument("--note", default="")
    o = sub.add_parser("open-pr")
    o.add_argument("--plan", required=True)
    o.add_argument("--class", dest="klass", choices=("auto", "review"), required=True)
    o.add_argument("--patch", required=True)
    o.add_argument("--base", default="develop")
    m = sub.add_parser("merge")
    m.add_argument("--plan", required=True)
    m.add_argument("--pr", required=True)
    m.add_argument("--base", default="develop")
    m.add_argument("--deadline-minutes", type=int, default=90)
    m.add_argument(
        "--required-file",
        help="JSON list of check names, written by `required` in a job with no secret",
    )
    m.add_argument(
        "--check-only",
        action="store_true",
        help="wait for the checks and report; do not merge (needs only read access)",
    )
    r = sub.add_parser("required")
    r.add_argument("--out", required=True)
    r.add_argument("--base", default="develop")
    args = ap.parse_args(argv)

    if args.cmd == "required":
        names = required_contexts(args.base)
        Path(args.out).write_text(json.dumps(names) + "\n", encoding="utf-8")
        print("\n".join(names))
        return 0
    if args.cmd == "open-pr":
        items = json.loads(Path(args.plan).read_text(encoding="utf-8"))
        number = open_pr(args.klass, Path(args.patch), items, args.base)
        _set_output("pr", number)
        print(f"pull request: {number or 'none (empty patch)'}")
        return 0
    if args.cmd == "merge":
        items = json.loads(Path(args.plan).read_text(encoding="utf-8"))
        required = (
            json.loads(Path(args.required_file).read_text(encoding="utf-8"))
            if args.required_file
            else None
        )
        return merge_when_green(
            args.pr, items, args.base, args.deadline_minutes, args.check_only, required
        )

    if args.cmd == "plan":
        report = json.loads(Path(args.report).read_text(encoding="utf-8"))
        items = plan_items(report, lockfiles())
        Path(args.out).write_text(json.dumps(items, indent=2) + "\n", encoding="utf-8")
        text = markdown(items)
        if args.markdown:
            Path(args.markdown).write_text(text, encoding="utf-8")
        print(text)
        return 0
    if args.cmd == "apply":
        path = Path(args.plan)
        items = json.loads(path.read_text(encoding="utf-8"))
        apply_items(items, args.klass)
        path.write_text(json.dumps(items, indent=2) + "\n", encoding="utf-8")
        print(markdown(items))
        for klass in ("auto", "review", "human"):
            has = any(it["class"] == klass for it in items)
            _set_output(f"has_{klass}", "true" if has else "false")
        _set_output("attention_key", attention_key(items))
        return 0
    if args.cmd == "verify":
        items = json.loads(Path(args.plan).read_text(encoding="utf-8"))
        patched = json.loads(Path(args.report).read_text(encoding="utf-8"))
        left = verify(items, patched, args.klass)
        for entry in left:
            print(f"❌ still vulnerable after the patch: {entry}")
        return 1 if left else 0
    if args.cmd == "notify":
        webhook = os.environ.get("DEP_STEWARD_SLACK_WEBHOOK_URL", "")
        parts = [f"Dependency steward needs a person. {args.note}".strip()]
        if args.plan and Path(args.plan).is_file():
            items = json.loads(Path(args.plan).read_text(encoding="utf-8"))
            parts.append(
                markdown([it for it in items if it["class"] in ("review", "human")])
            )
        text = "\n".join(parts)[:3000]
        if not webhook:
            print("DEP_STEWARD_SLACK_WEBHOOK_URL is not set; not posting:\n" + text)
            return 0
        notify(text, webhook)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
