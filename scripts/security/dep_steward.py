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
  once the pull request's checks pass. If the relock moves any other package,
  the lockfile goes to ``review`` unless every such package is a dependency of
  a planned bump, stays on its line, and moves to a release older than the
  release age (``judge_moves``); the pull request names each one it accepts.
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
#: Every version bound a summary states. ``unmapped_floor`` reads only the first,
#: so a summary with several ("before 7.1.0, and 7.1.x before 7.1.9") may need a
#: higher fix than the one read, and its bump is left for a person.
_BOUNDS = re.compile(r"\b(?:before|prior to|through|up to|<=?)\s+v?\d", re.I)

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

    def add(
        f: Dict[str, Any], source: str, floors: List[str], ambiguous: bool = False
    ) -> None:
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
                "ambiguous": False,
            },
        )
        c["ambiguous"] = c["ambiguous"] or ambiguous
        if f["id"] not in c["ids"]:
            c["ids"].append(f["id"])
        if source not in c["sources"]:
            c["sources"].append(source)
        sev = f.get("severity", "")
        if dep_audit.RANK.get(sev, 0) > dep_audit.RANK.get(c["severity"], 0):
            c["severity"] = sev
        c["advisories"].append(
            {"id": f["id"], "severity": sev, "floors": floors, "source": source}
        )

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
            summary = f.get("summary", "")
            floor = unmapped_floor(summary)
            add(
                f,
                "unmapped",
                [floor] if floor else [],
                ambiguous=len(_BOUNDS.findall(summary)) > 1,
            )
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


def _proposal(
    c: Dict[str, Any],
    expires: dt.date,
    why: str,
    lockfile: str,
    today: dt.date,
) -> List[Dict[str, Any]]:
    """Both halves of an allowlist entry for each advisory OSV reports.

    An unmapped advisory gets none: its range is read from prose, so whether it
    applies at all is a person's call, and an entry for one also needs the
    ``"unmapped": true`` marker the audit reads it by. Each proposal carries its
    ``.ash/.ash.yaml`` twin, with ``expiration`` mirroring ``expires``, because the two are added
    and removed together and a test checks both directions.
    """
    reason = f"REVIEW: state why this is not reachable here. {why}"
    tree = str(Path(lockfile).parent)
    seen: List[str] = []
    out = []
    for adv in c["advisories"]:
        if adv.get("source") == "unmapped" or adv["id"] in seen:
            continue
        seen.append(adv["id"])
        out.append(
            {
                "allowlist": {
                    "id": adv["id"],
                    "package": c["package"],
                    "severity": c["severity"] or "UNSPECIFIED",
                    "reason": reason,
                    "triagedOn": today.isoformat(),
                    "expires": expires.isoformat(),
                },
                "ash": {
                    "rule_id": adv["id"],
                    "path": f"{tree}/**" if tree != "." else "**",
                    "reason": reason,
                    "expiration": expires.isoformat(),
                },
            }
        )
    return out


UNMAPPED_ONLY = (
    "it is known only from an unmapped advisory, which this script never "
    "proposes allowlisting; bump it by hand once a fix is installable, triage it "
    'with an allowlist entry marked "unmapped": true, or wait for GitHub to map it'
)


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
            if floor is not None:
                item["floor"] = ".".join(map(str, floor))
            age = release_age_days(lock_path.parent / ".npmrc")
            if floor is None:
                if later is not None:
                    item.update(
                        {
                            "class": "human",
                            "to": ".".join(map(str, later)),
                            "reason": "the fix is only on a later release line "
                            f"({line_range(later)}); upgrade the package that "
                            "depends on it",
                        }
                    )
                else:
                    revisit = (now + dt.timedelta(days=REVISIT_DAYS)).date()
                    proposal = _proposal(
                        c,
                        revisit,
                        "No fixed release is published; look again "
                        f"by {revisit.isoformat()}.",
                        rel,
                        now.date(),
                    )
                    item.update(
                        {
                            "class": "human",
                            "reason": "no fixed release is published"
                            + ("" if proposal else f"; {UNMAPPED_ONLY}"),
                        }
                    )
                    if proposal:
                        item["allowlist_proposal"] = proposal
                items.append(item)
                continue
            if c["package"] not in meta_cache:
                meta_cache[c["package"]] = fetch(c["package"])
            to, installable = choose_release(
                meta_cache[c["package"]], current, floor, age, now
            )
            if to is None and installable is not None:
                proposal = _proposal(
                    c,
                    installable,
                    f"Fixed in {'.'.join(map(str, floor))} or later, which "
                    f"cannot be installed before {installable.isoformat()} "
                    f"(min-release-age={age}).",
                    rel,
                    now.date(),
                )
                item.update(
                    {
                        "class": "human",
                        "reason": f"every fixed release is younger than the "
                        f"{age}-day release age; installable from "
                        f"{installable.isoformat()}"
                        + ("" if proposal else f"; {UNMAPPED_ONLY}"),
                    }
                )
                if proposal:
                    item["allowlist_proposal"] = proposal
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
                if c["ambiguous"]:
                    item.update(
                        {
                            "class": "review",
                            "reason": "the advisory states more than one range; "
                            "check the fixed version by hand",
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
    # Exact, so what lands is the release chosen against the release age,
    # whatever the npm on the runner does with min-release-age.
    overrides[key] = item["to"]
    return True


def apply_direct(pkg_json: Dict[str, Any], item: Dict[str, Any]) -> bool:
    changed = False
    for section in DEP_SECTIONS:
        deps = pkg_json.get(section) or {}
        if item["package"] in deps:
            deps[item["package"]] = f"^{item['to']}"
            changed = True
    return changed


def npm_lock(directory: Path, age_days: int) -> None:
    """Relock under the repository's release-age policy, stated on the command
    line because most trees carry no ``.npmrc`` of their own: without it a relock
    there could pull any transitive release published minutes ago."""
    subprocess.run(  # nosec B603 B607 - fixed argv, no lifecycle scripts
        [
            "npm",
            "install",
            "--package-lock-only",
            "--ignore-scripts",
            "--no-audit",
            f"--min-release-age={age_days}",
        ],
        cwd=directory,
        check=True,
    )


def lock_snapshot(lock: Dict[str, Any]) -> Dict[str, set]:
    out: Dict[str, set] = {}
    for key, value in (lock.get("packages") or {}).items():
        if key:
            out.setdefault(key.split("node_modules/")[-1], set()).add(
                value.get("version", "")
            )
    return out


def landed(lock: Dict[str, Any], item: Dict[str, Any]) -> bool:
    """Every copy of the package on the planned line is exactly ``to``."""
    current = parse_version(item["from"])
    on_line = [
        x
        for x in lock_versions(lock, item["package"])
        if (v := parse_version(x)) and current and line_of(v) == line_of(current)
    ]
    return bool(on_line) and set(on_line) == {item["to"]}


def _name(key: str) -> str:
    return key.split("node_modules/")[-1]


ItemId = Tuple[str, str, str]


def item_id(item: Dict[str, Any]) -> ItemId:
    """``(ecosystem, package, from)``: the identity ``candidates`` merges on.

    One lockfile can hold two copies of a package on different lines, each
    bumped separately, so the package name alone does not identify a bump.
    """
    return (item.get("ecosystem", "npm"), item["package"], item["from"])


def _same_line(was: Optional[str], version: str) -> bool:
    """True when a copy that was ``was`` (None: new to the lockfile) and is now
    ``version`` stayed on one compatibility line."""
    if was is None:
        return True
    a, b = parse_version(was), parse_version(version)
    return a is not None and b is not None and line_of(a) == line_of(b)


def moved_copies(
    before: Dict[str, Any], after: Dict[str, Any], planned: List[Dict[str, Any]]
) -> List[Tuple[str, str, Optional[str]]]:
    """``(lockfile key, new version, version it replaced)`` for every copy the
    relock moved that the plan did not name, judged per lockfile key.

    A copy at a key that existed before has moved when its version changed,
    even to a version another copy already had. A key new to the lockfile has
    moved only when its version is one no copy of that name had before (one
    that did is the same release placed elsewhere). What a new key replaced is
    the one earlier copy of that name whose key the relock removed; when none
    or several were removed it cannot be told, so it is None and the move
    needs a person (an earlier copy still in place was not replaced). A copy of a planned
    package may land only on the ``to`` of a bump on its own line (one lockfile
    can carry a bump per line of a package); a copy that drops out is not a move.
    """
    old_pkgs = before.get("packages") or {}
    after_pkgs = after.get("packages") or {}
    old = lock_snapshot(before)
    landing: Dict[str, List[str]] = {}
    for it in planned:
        landing.setdefault(it["package"], []).append(it.get("to", ""))
    moved: List[Tuple[str, str, Optional[str]]] = []
    for key, entry in sorted(after_pkgs.items()):
        if not key:
            continue
        name, version = _name(key), entry.get("version", "")
        was = (old_pkgs.get(key) or {}).get("version")
        if version in landing.get(name, ()) and _same_line(was, version):
            continue
        if was is not None:
            if was != version:
                moved.append((key, version, was))
        elif version not in old.get(name, set()):
            left = {
                (e or {}).get("version")
                for k, e in old_pkgs.items()
                if k and _name(k) == name and k not in after_pkgs
            }
            moved.append((key, version, left.pop() if len(left) == 1 else None))
    return moved


def _resolve(packages: Dict[str, Any], parent: str, name: str) -> Optional[str]:
    """The lockfile key ``name`` resolves to from ``parent``, the way node
    resolves it: the parent's own ``node_modules`` first, then each ancestor's."""
    base = parent
    while True:
        key = f"{base}/node_modules/{name}" if base else f"node_modules/{name}"
        if key in packages:
            return key
        if not base:
            return None
        cut = base.rfind("node_modules/")
        base = base[:cut].rstrip("/") if cut > 0 else ""


#: Edges ``reachable`` walks through. A peer is the consumer's to provide, so it
#: is reached as a leaf: the peer itself may move with the bump, but nothing
#: under it is the bump's doing.
_WALKED = ("dependencies", "optionalDependencies")


def reachable(packages: Dict[str, Any], roots: List[str]) -> set:
    """Every lockfile key in the dependency tree under ``roots``, inclusive."""
    walked: set = set()
    leaves: set = set()
    todo = [r for r in roots if r in packages]
    while todo:
        key = todo.pop()
        if key in walked:
            continue
        walked.add(key)
        entry = packages.get(key) or {}
        for section in _WALKED:
            for dep in entry.get(section) or {}:
                child = _resolve(packages, key, dep)
                if child and child not in walked:
                    todo.append(child)
        for dep in entry.get("peerDependencies") or {}:
            child = _resolve(packages, key, dep)
            if child:
                leaves.add(child)
    return walked | leaves


def _published(meta: Dict[str, Any], version: str) -> Optional[dt.datetime]:
    when = (meta.get("time") or {}).get(version)
    if not when:
        return None
    try:
        return dt.datetime.fromisoformat(when.replace("Z", "+00:00"))
    except ValueError:
        return None


def judge_moves(
    before: Dict[str, Any],
    after: Dict[str, Any],
    planned: List[Dict[str, Any]],
    age_days: int,
    fetch: Fetcher,
    now: dt.datetime,
) -> Tuple[List[str], Dict[ItemId, List[str]]]:
    """(moves that need a person, carried moves per planned item, by ``item_id``).

    A copy the plan did not name (``moved_copies``) may move with an ``auto``
    bump only when all of these hold, checked against the relocked lockfile:

    - its key is in the dependency tree of a planned bump's landed copy, walked
      through ``packages[*].dependencies`` (and optional ones; a peer only as a
      leaf). This is what can be derived from the lockfile: the copy sits under
      the bumped release. It does not prove the bump forced that copy's move;
      the line and age rules below bound what such a move may be;
    - it replaced an earlier version on the same compatibility line (``line_of``:
      the major, or ``0.minor`` below 1.0) and moved upwards;
    - its new release is at least ``age_days`` old by the registry's own date.

    Anything else, including a registry that cannot be read, needs a person.
    """
    moved = moved_copies(before, after, planned)
    if not moved:
        return [], {}
    packages = after.get("packages") or {}
    planned_names = {it["package"] for it in planned}
    trees = {
        item_id(it): reachable(
            packages,
            [
                k
                for k, v in packages.items()
                if k and _name(k) == it["package"] and v.get("version") == it["to"]
            ],
        )
        for it in planned
    }
    cutoff = now - dt.timedelta(days=age_days)
    meta: Dict[str, Dict[str, Any]] = {}
    refused: List[str] = []
    carried: Dict[ItemId, List[str]] = {}
    for key, version, was in moved:
        name = _name(key)
        spec = f"{name}@{version}"
        new, prior = parse_version(version), parse_version(was or "")
        owners = [p for p, tree in trees.items() if key in tree]
        if (
            name in planned_names
            or new is None
            or prior is None
            or line_of(prior) != line_of(new)
            or prior >= new
            or not owners
        ):
            refused.append(spec)
            continue
        if name not in meta:
            try:
                meta[name] = fetch(name)
            except (OSError, ValueError):
                meta[name] = {}
        when = _published(meta[name], version)
        if when is None or when > cutoff:
            refused.append(spec)
            continue
        for owner in owners:
            line = f"{spec} (from {was})"
            if line not in carried.setdefault(owner, []):
                carried[owner].append(line)
    return sorted(set(refused)), carried


def apply_items(
    items: List[Dict[str, Any]],
    klass: str,
    root: Path = REPO_ROOT,
    lock: Callable[[Path, int], None] = npm_lock,
    fetch: Fetcher = fetch_registry,
    now: Optional[dt.datetime] = None,
) -> None:
    """Apply every item of ``klass``, one lockfile at a time, demoting to
    ``human`` any whose change could not be placed or did not take, and an
    ``auto`` one whose relock moved a package the plan did not name to
    ``review`` unless ``judge_moves`` accepts every such move. An accepted move
    is recorded on the item it belongs to as ``accepted_moves``."""
    now = now or dt.datetime.now(dt.timezone.utc)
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
            direct = is_direct(pkg_json, it["package"]) or "override_key" not in it
            ok = (apply_direct if direct else apply_override)(pkg_json, it)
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
        age = release_age_days(lock_path.parent / ".npmrc")
        try:
            lock(lock_path.parent, age)
            relocked = json.loads(lock_path.read_text(encoding="utf-8"))
        except (subprocess.CalledProcessError, ValueError) as exc:
            relocked, failure = None, f"npm could not relock: {exc}"
        else:
            failure = ""
        stuck = [
            it
            for it in placed
            if relocked is None
            or it["from"] in lock_versions(relocked, it["package"])
            or (it.get("override_key") and not landed(relocked, it))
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
            continue
        extra, carried = (
            judge_moves(json.loads(original[1]), relocked, placed, age, fetch, now)
            if klass == "auto" and relocked is not None
            else ([], {})
        )
        if not extra:
            for it in placed:
                if carried.get(item_id(it)):
                    it["accepted_moves"] = carried[item_id(it)]
        else:
            pkg_path.write_text(original[0], encoding="utf-8")
            lock_path.write_bytes(original[1])
            for it in placed:
                it.update(
                    {
                        "class": "review",
                        "reason": "the relock also moved " + ", ".join(extra[:5]),
                    }
                )


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #


def markdown(items: List[Dict[str, Any]]) -> str:
    titles = {
        "auto": "Merged when every check passes (transitive, same major)",
        "review": "Needs a person to merge",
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
            if it.get("accepted_moves"):
                out.append(
                    "  - The relock also moved dependencies of this package, each "
                    "within its line and older than the release age: "
                    + ", ".join(f"`{m}`" for m in it["accepted_moves"])
                )
            if it.get("allowlist_proposal"):
                halves = [p["allowlist"] for p in it["allowlist_proposal"]]
                ash = [p["ash"] for p in it["allowlist_proposal"]]
                out.append(
                    "  <details><summary>Proposed allowlist entry (not written)"
                    "</summary>\n\n  `scripts/security/dep_audit_allowlist.json`:\n\n"
                    "  ```json\n"
                    + "\n".join(
                        "  " + line
                        for line in json.dumps(halves, indent=2).splitlines()
                    )
                    + "\n  ```\n\n  and its twin under `suppressions:` in "
                    "`.ash/.ash.yaml`:\n\n  ```yaml\n"
                    + "\n".join("  " + line for line in ash_yaml(ash).splitlines())
                    + "\n  ```\n  </details>"
                )
        out.append("")
    return "\n".join(out) if out else "Nothing to do.\n"


def ash_yaml(entries: List[Dict[str, str]]) -> str:
    """The ``.ash/.ash.yaml`` suppression shape, quoted as that file quotes it."""
    lines = []
    for e in entries:
        lines += [
            f"- rule_id: '{e['rule_id']}'",
            f"  path: '{e['path']}'",
            f"  reason: >-\n    {e['reason']}",
            f"  expiration: '{e['expiration']}'",
        ]
    return "\n".join(lines)


def verify(
    items: List[Dict[str, Any]],
    patched: Dict[str, Any],
    klass: str,
    root: Path = REPO_ROOT,
) -> List[str]:
    """Items of ``klass`` the patched tree has not fixed.

    Read from the patched lockfile first: the vulnerable version must be gone
    and every copy on its line at or above the planned floor. That is what an
    unmapped item can be checked by at all, because the audit only reports one
    when its unmapped pass runs. A finding the patched report still carries is
    reported too.
    """
    left = []
    for it in items:
        if it["class"] != klass or not it.get("lockfile"):
            continue
        path = root / it["lockfile"]
        lock = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        current = parse_version(it["from"])
        floor = parse_version(it.get("floor") or it.get("to") or "")
        versions = lock_versions(lock, it["package"])
        on_line = [
            v
            for v in (parse_version(x) for x in versions)
            if v and current and line_of(v) == line_of(current)
        ]
        if it["from"] in versions or not floor or any(v < floor for v in on_line):
            left.append(f"{it['package']}@{it['from']} in {it['lockfile']}")
    still = {
        (f["package"], f["version"])
        for kind in ("gating", "below_threshold", "allowlisted")
        for f in patched.get(kind, [])
    }
    still |= {
        (f["package"], f["version"])
        for f in (patched.get("unmapped") or {}).get("findings", [])
    }
    left += [
        f"{it['package']}@{it['from']} (still reported)"
        for it in items
        if it["class"] == klass and (it["package"], it["from"]) in still
    ]
    return sorted(set(left))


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


#: Longest line, and most characters, of the Slack post.
SLACK_LINE_CHARS = 220
SLACK_TEXT_CHARS = 1500


def _one_line(text: str, limit: int = SLACK_LINE_CHARS) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def slack_text(items: List[Dict[str, Any]], note: str) -> str:
    """The Slack post: a header line, then one line per item a person must act on.

    ``markdown`` is the plan's full form, for the job log and the pull request,
    with each proposed allowlist entry written out. In a chat message those
    blocks were most of the post, so here an item says only that an entry is
    proposed, and the run (``note`` carries its link) holds the rest.
    """
    verbs = {"review": "merge", "human": "decide"}
    acting = [it for it in items if it["class"] in verbs]
    counts = [
        f"{sum(1 for it in acting if it['class'] == klass)} to {verb}"
        for klass, verb in verbs.items()
        if any(it["class"] == klass for it in acting)
    ]
    head = "Dependency steward needs a person"
    head += f": {', '.join(counts)}." if counts else "."
    lines = [_one_line(f"{head} {note}".strip())]
    for it in acting:
        ids = list(it.get("ids") or [])
        shown = ", ".join(ids[:2]) + (f" +{len(ids) - 2}" if len(ids) > 2 else "")
        target = f" -> {it['to']}" if it.get("to") else ""
        where = f" in {it['lockfile']}" if it.get("lockfile") else ""
        reason = f": {it['reason']}" if it.get("reason") else ""
        proposed = (
            " (allowlist entry proposed in the run log)"
            if it.get("allowlist_proposal")
            else ""
        )
        lines.append(
            _one_line(
                f"• {verbs[it['class']]}: {it['ecosystem']}:{it['package']} "
                f"{it['from']}{target}{where}, {it.get('severity') or 'unrated'}"
                f"{f' {shown}' if shown else ''}{reason}{proposed}"
            )
        )
    kept: List[str] = []
    for index, line in enumerate(lines):
        more = f"… {len(lines) - index} more in the run log"
        if len("\n".join([*kept, line, more])) > SLACK_TEXT_CHARS:
            kept.append(more)
            break
        kept.append(line)
    return "\n".join(kept)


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


def _run(
    *argv: str,
    cwd: Path = REPO_ROOT,
    env: Optional[Dict[str, str]] = None,
    secrets: Tuple[str, ...] = (),
) -> str:
    """Run argv. With ``secrets``, a failure raises an error naming only the
    command's first two words and its exit code, with every secret scrubbed
    from stderr: ``CalledProcessError`` prints its whole argv and environment
    is not something a traceback should be trusted with."""
    try:
        return subprocess.run(  # nosec B603 - fixed argv from this module
            list(argv),
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
            env={**os.environ, **env} if env else None,
        ).stdout
    except subprocess.CalledProcessError as exc:
        if not secrets:
            raise
        err = exc.stderr or ""
        for secret in secrets:
            if secret:
                err = err.replace(secret, "***")
        raise RuntimeError(
            f"`{' '.join(argv[:2])}` failed with exit {exc.returncode}: {err.strip()}"
        ) from None


def _set_output(key: str, value: str) -> None:
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"{key}={value}\n")


def git_auth_env() -> Tuple[Dict[str, str], Tuple[str, ...]]:
    """(environment, secrets) to pass to each git command that needs GH_TOKEN.

    The header travels in ``GIT_CONFIG_*`` variables (git 2.31 or later), never in
    argv, where ``ps`` and an exception message would show it, and never in
    ``.git/config`` (the checkout sets ``persist-credentials: false``). The
    token action masks the token it mints but not this base64 form of it, so the
    form is masked here before it is used.
    """
    import base64

    token = os.environ.get("GH_TOKEN", "")
    if not token:
        return {}, ()
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{basic}")
    env = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
    }
    return env, (token, basic)


_GITHUB_URL = re.compile(r"https://github\.com/(?P<slug>[\w.-]+/[\w.-]+?)(?:\.git)?/?")


def github_repo() -> str:
    """``owner/name`` of the GitHub repository the steward publishes to.

    ``GITHUB_REPOSITORY`` in Actions, otherwise the URL ``gh repo view`` reports.
    Never a git remote name: ``origin`` is GitHub in Actions, but in a local
    checkout it can be another forge, and a push there would publish the branch
    somewhere no pull request is opened. Only github.com is accepted, because
    that is the only host ``git_auth_env`` authenticates.
    """
    slug = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not slug:
        url = _run("gh", "repo", "view", "--json", "url", "-q", ".url").strip()
        m = _GITHUB_URL.fullmatch(url)
        if not m:
            raise RuntimeError(f"not a github.com repository: {url!r}")
        slug = m.group("slug")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", slug):
        raise RuntimeError(f"not an owner/name repository: {slug!r}")
    return slug


def pr_title(klass: str, items: List[Dict[str, Any]]) -> str:
    """The pull request title, naming what the class actually holds.

    ``auto`` is transitive by construction. ``review`` holds direct bumps and
    transitive overrides demoted from ``auto`` (an ambiguous advisory, or a
    relock that moved something else), so it says which, or neither when both.
    """
    if klass == "auto":
        return "Bump vulnerable transitive npm dependencies"
    kinds = {
        "transitive" if it.get("override_key") else "direct"
        for it in items
        if it["class"] == klass
    }
    kind = f"{kinds.pop()} " if len(kinds) == 1 else ""
    return f"Bump vulnerable {kind}npm dependencies (review)"


def open_pr(klass: str, patch: Path, items: List[Dict[str, Any]], base: str) -> str:
    """Push ``patch`` to this class's fixed branch and open or update its pull
    request. One branch per class, so a re-run replaces the batch instead of
    stacking a second pull request beside it. Every git and gh command names
    the GitHub repository explicitly (see ``github_repo``)."""
    if not patch.is_file() or not patch.read_text(encoding="utf-8").strip():
        return ""
    repo = github_repo()
    url = f"https://github.com/{repo}.git"
    branch = f"dep-steward/{klass}"
    env, secrets = git_auth_env()
    _run(
        "git", "fetch", "--no-tags", url, f"refs/heads/{base}",
        env=env, secrets=secrets,
    )  # fmt: skip
    _run("git", "checkout", "-B", branch, "FETCH_HEAD")
    _run("git", "apply", "--index", str(patch))
    rows = [it for it in items if it["class"] == klass]
    title = pr_title(klass, items)
    _run("git", "commit", "-m", title)
    # Forced deliberately, and only ever onto the steward's own branch: each run
    # rebuilds ``dep-steward/<class>`` from the base as one fresh commit, so the
    # branch's previous head (yesterday's batch) is meant to be replaced, and
    # the open pull request on it updated in place. No other ref is forced. A
    # person's commit pushed onto this branch is replaced too, so a fix to a
    # steward pull request belongs on a branch of its own.
    _run(
        "git", "push", "--force", url, f"HEAD:refs/heads/{branch}",
        env=env, secrets=secrets,
    )  # fmt: skip
    if klass == "auto":
        why = (
            "Every bump here is transitive and within its current major, so this "
            "pull request is merged once every check passes.\n\n"
        )
    elif title.startswith("Bump vulnerable direct"):
        why = "These bump direct dependencies, so they wait for a person.\n\n"
    else:
        why = "These wait for a person to merge; each row says why.\n\n"
    body = (
        "Opened by the dependency steward (`scripts/security/dep_steward.py`) from "
        "the daily dependency audit.\n\n" + why + markdown(rows)
    )
    existing = json.loads(
        _run(
            "gh", "pr", "list", "--repo", repo, "--head", branch,
            "--state", "open", "--json", "number",
        )
    )  # fmt: skip
    if existing:
        number = str(existing[0]["number"])
        _run(
            "gh", "pr", "edit", number, "--repo", repo,
            "--title", title, "--body", body,
        )  # fmt: skip
    else:
        created = _run(
            "gh", "pr", "create", "--repo", repo, "--base", base, "--head", branch,
            "--title", title, "--body", body,
        ).strip()  # fmt: skip
        number = created.rstrip("/").rsplit("/", 1)[-1]
    return number


def required_contexts(base: str) -> List[str]:
    """Every check a pull request into ``base`` produces that could be required,
    derived from the workflows the same way the branch-protection check does."""
    sdlc = str(REPO_ROOT / "scripts" / "sdlc")
    if sdlc not in sys.path:
        sys.path.insert(0, sdlc)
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
    repo = github_repo()
    end = time.monotonic() + deadline_minutes * 60
    while True:
        pr = json.loads(
            _run(
                "gh", "pr", "view", number, "--repo", repo, "--json",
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
        "gh", "pr", "merge", number, "--repo", repo, "--merge", "--delete-branch",
        "--match-head-commit", pr["headRefOid"],
    )  # fmt: skip
    print(f"✅ merged #{number}")
    close_superseded_dependabot(number, items, repo)
    return 0


#: Dependabot's title, with or without a conventional-commit prefix
#: (``chore(deps):``, ``build(deps-dev):``) and for a grouped bump ("bump a and b
#: in /dir"), which only the default single-package form states versions for.
_DEPENDABOT_TITLE = re.compile(
    r"\bbump\s+(?P<names>.+?)\s+(?:from\s+\S+\s+to\s+\S+\s+)?in\s+(?P<dir>/\S*)",
    re.IGNORECASE,
)


def dependabot_bump(title: str) -> Optional[Tuple[List[str], str]]:
    """(package names, directory) a Dependabot pull request title bumps."""
    m = _DEPENDABOT_TITLE.search(title)
    if not m:
        return None
    names = [n for n in re.split(r",\s*|\s+and\s+", m.group("names")) if n]
    return names, m.group("dir").rstrip("/") or "/"


_TITLE_TARGET = re.compile(
    r"\bbump\s+(?P<name>\S+)\s+from\s+\S+\s+to\s+v?(?P<to>[\w.\-]+)", re.IGNORECASE
)
_BODY_TARGET = re.compile(
    r"updates\s+`(?P<name>[^`]+)`\s+from\s+\S+\s+to\s+v?(?P<to>[\w.\-]+)",
    re.IGNORECASE,
)


def dependabot_targets(title: str, body: str) -> Dict[str, str]:
    """Package -> the version a Dependabot pull request would install.

    A single bump states it in the title; a grouped one ("bump a and b in /x")
    only in the body's "Updates `a` from 1 to 2" lines.
    """
    found = {
        m.group("name"): m.group("to").rstrip(".") for m in _BODY_TARGET.finditer(body)
    }
    # The title is authoritative for a single bump: a quoted upstream changelog
    # line of the body's shape must not replace its version.
    m = _TITLE_TARGET.search(title)
    if m:
        found[m.group("name")] = m.group("to").rstrip(".")
    return found


def superseded(title: str, body: str, merged: Dict[Tuple[str, str], List[str]]) -> bool:
    """Whether every package the pull request bumps was merged on the same
    compatibility line as the version it would install, at that version or
    higher. A bump on another line is a different copy of the package (a tree
    can hold 6.x and 7.x at once), so it supersedes nothing. An unreadable
    target, or one above ours, leaves the pull request open: closing it would
    discard a fix this run did not make."""
    bumped = dependabot_bump(title)
    if not bumped:
        return False
    names, directory = bumped
    targets = dependabot_targets(title, body)
    for name in names:
        theirs = parse_version(targets.get(name, ""))
        if theirs is None:
            return False
        ours = [parse_version(v) for v in merged.get((name, directory), [])]
        if not any(
            mine is not None and line_of(mine) == line_of(theirs) and mine >= theirs
            for mine in ours
        ):
            return False
    return True


def close_superseded_dependabot(
    number: str, items: List[Dict[str, Any]], repo: str
) -> None:
    # Every version merged per package and directory: one lockfile can hold
    # two copies of a package on different lines, each bumped separately.
    # See `superseded` for when that covers a Dependabot pull request.
    merged: Dict[Tuple[str, str], List[str]] = {}
    for it in items:
        if it["class"] == "auto":
            key = (
                it["package"],
                ("/" + str(Path(it["lockfile"]).parent)).rstrip("/.") or "/",
            )
            merged.setdefault(key, []).append(it["to"])
    open_prs = json.loads(
        _run(
            "gh", "pr", "list", "--repo", repo, "--author", "app/dependabot",
            "--state", "open",
            "--json", "number,title,body",
        )
    )  # fmt: skip
    for pr in open_prs:
        if superseded(pr["title"], pr.get("body") or "", merged):
            _run(
                "gh", "pr", "close", str(pr["number"]), "--repo", repo, "--comment",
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
    v.add_argument("--report")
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
        patched = (
            json.loads(Path(args.report).read_text(encoding="utf-8"))
            if args.report
            else {}
        )
        left = verify(items, patched, args.klass)
        for entry in left:
            print(f"❌ still vulnerable after the patch: {entry}")
        return 1 if left else 0
    if args.cmd == "notify":
        webhook = os.environ.get("DEP_STEWARD_SLACK_WEBHOOK_URL", "")
        items = []
        if args.plan and Path(args.plan).is_file():
            items = json.loads(Path(args.plan).read_text(encoding="utf-8"))
        text = slack_text(items, args.note)
        if not webhook:
            print("DEP_STEWARD_SLACK_WEBHOOK_URL is not set; not posting:\n" + text)
            return 0
        notify(text, webhook)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
