# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every integration a user can see is exercised by a story or a flow, or says why not.

``scripts/tests/feature_edges.yaml`` maps the integrations between features. Some of
them are visible in the web UI: a page of one feature calls another's API, renders
its components, or reaches it through a shared screen. A change to either side of
such an edge can break what a user sees, and only a browser run notices. This test
holds each of those edges to the UX coverage the repository already has: the
first-time-user stories in ``scripts/ux_stories.toml`` and the MR UX flows in
``scripts/ux_flows.yaml``.

An edge is a **UI edge** when one of its ``sides`` matches a file of the host web UI
(``src/ui/src/``), or when its contract includes ``host-api`` or ``shared-ui`` and a
side matches an extension's page source (``feature-platform/<feature>/feature-ui/src/``).
Tests are not page source and do not count.

A UI edge is **covered** when a story or flow is tied to it by intent:

* a story's ``match.docs`` names a section the edge's ``docs`` name; or
* the edge cites the story or flow in its own ``stories`` or ``flows``.

A story whose ``match.ui_paths``, or a flow whose ``paths``, match one of the edge's
UI files is a **candidate**, not coverage. A shared file is how a flow about one
feature comes to list a page that also hosts another feature's entry point, so a path
in common says a story or flow may walk the edge, not that it does. Candidates are
named in the failure message, so citing one is a one-line change when it does walk
the edge.

An uncovered UI edge must say why in its own ``ux_gap`` field, one reason for that
edge, and a covered edge must not carry one: a gap that coverage has since closed is
stale. :data:`MAX_UX_GAPS` pins how many edges declare a gap, so a new one fails until
it is covered or the pin is raised in review, and the pin moves down as gaps close.
``ux_gap`` is registered in ``scripts/tests/gate_exemptions.json``, which discovers it
in the map by key.

What this does not check: that a covering story or flow actually walks the path the
edge describes, or that it passes. A story that cites the right docs section can still
stop before the edge's screens. The extension half of the UI-edge rule keys on the
contract kind, so an extension edge whose pages render a host value through any other
contract (``host-parameter``, ``shared-record``, ``http-api``, ``registry-lookup``) is
not a UI edge here; that keeps edges between tooling and a feature's whole tree, whose
globs also match its page source, from being held to UX coverage.
"""

from __future__ import annotations

import functools
import sys
import tomllib
from pathlib import Path
from typing import Any, Dict, Iterable, List, Set

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_feature_edges as edges_gate  # noqa: E402

REPO_ROOT = edges_gate.REPO_ROOT
STORIES = edges_gate.STORIES
FLOWS = edges_gate.FLOWS
HOST_UI_PREFIX = "src/ui/src/"
EXTENSION_UI_MARKER = "/feature-ui/src/"
EXTENSION_UI_CONTRACTS = frozenset({"host-api", "shared-ui"})

#: How the rule classifies four UI edges of today's tree, measured when this was
#: written: one covered by citing a story and a flow, one covered by a docs section alone
#: (it cites nothing), one whose only match is a flow's paths and that so declares a gap,
#: and one with neither. A matching rule that stops firing on the real tree changes one
#: of these.
MEASURED_EDGES = (
    ("tour-follows-navigation", "covered by citation"),
    ("user-management-provisions-annotators", "covered by docs"),
    ("host-ui-calls-generator-api", "gap, with a path candidate"),
    ("anonymizer-pairs-profiles", "gap"),
)

#: The UI edges that declare a ``ux_gap``, pinned at the count measured when this was
#: written (anonymizer-pairs-profiles, health-review-uses-discovery,
#: host-ui-calls-generator-api), raised by one for value-protection: no story can reach
#: Show real values without a tokenize-mode document and a PiiRevealer test user, which
#: neither the story catalogue nor the review stack's fixtures provide (#2503). It fails
#: above the count and below it, so it only moves down by itself.
MAX_UX_GAPS = 4

#: The suffix each derived route gives a coverage or candidate entry.
ROUTES = ("(docs)", "(ui_paths)", "(paths)")
#: The prefix the citation route gives a coverage entry.
CITED = "cited "


@functools.lru_cache(maxsize=1)
def _page_files() -> tuple:
    return tuple(
        rel
        for rel in edges_gate._tracked()
        if (rel.startswith(HOST_UI_PREFIX) or EXTENSION_UI_MARKER in rel)
        and not edges_gate._is_test_path(rel)
    )


def files_matching(patterns: Iterable[str], files: Iterable[str]) -> Set[str]:
    """The files among ``files`` that one of ``patterns`` matches."""
    regexes = [edges_gate._glob_regex(p) for p in patterns]
    return {rel for rel in files if any(r.match(rel) for r in regexes)}


def _contract_kinds(edge: Dict[str, Any]) -> Set[str]:
    return {
        str(term.get("kind"))
        for term in edges_gate._list(edge, "contract")
        if isinstance(term, dict) and term.get("kind")
    }


def ui_files_of(edge: Dict[str, Any], files: Iterable[str]) -> Set[str]:
    """The page source files that make ``edge`` a UI edge (empty when it is not one)."""
    matched = files_matching(edges_gate._side_patterns(edge), files)
    host = {rel for rel in matched if rel.startswith(HOST_UI_PREFIX)}
    extension = (
        {rel for rel in matched if EXTENSION_UI_MARKER in rel}
        if _contract_kinds(edge) & EXTENSION_UI_CONTRACTS
        else set()
    )
    return host | extension


def _docs_key(ref: str) -> str:
    return ref[len("docs/") :] if ref.startswith("docs/") else ref


@functools.lru_cache(maxsize=1)
def _stories() -> tuple:
    path = REPO_ROOT / STORIES
    return tuple(tomllib.loads(path.read_text(encoding="utf-8")).get("stories") or [])


@functools.lru_cache(maxsize=1)
def _flows() -> tuple:
    path = REPO_ROOT / FLOWS
    return tuple(
        (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("flows") or []
    )


def coverage_of(
    edge: Dict[str, Any],
    stories: Iterable[Dict[str, Any]],
) -> List[str]:
    """Why ``edge`` counts as covered, one entry per story or flow, or empty."""
    edge_docs = {_docs_key(d) for d in edges_gate._list(edge, "docs")}
    found: List[str] = []
    for story in stories:
        match = story.get("match") or {}
        if edge_docs & {_docs_key(d) for d in match.get("docs") or []}:
            found.append(f"story {story.get('id')} (docs)")
    found += [f"cited story {s}" for s in edges_gate._list(edge, "stories")]
    found += [f"cited flow {f}" for f in edges_gate._list(edge, "flows")]
    return found


def candidates_of(
    ui_files: Set[str],
    stories: Iterable[Dict[str, Any]],
    flows: Iterable[Dict[str, Any]],
    files: Iterable[str],
) -> List[str]:
    """The stories and flows whose paths match one of ``ui_files``."""
    files = tuple(files)
    found: List[str] = []
    for story in stories:
        match = story.get("match") or {}
        if ui_files & files_matching(match.get("ui_paths") or [], files):
            found.append(f"story {story.get('id')} (ui_paths)")
    for flow in flows:
        if ui_files & files_matching(flow.get("paths") or [], files):
            found.append(f"flow {flow.get('id')} (paths)")
    return found


def state_of(coverage: List[str], candidates: List[str]) -> str:
    """A UI edge's classification, as :data:`MEASURED_EDGES` spells it."""
    if any(entry.startswith(CITED) for entry in coverage):
        return "covered by citation"
    if coverage:
        return "covered by docs"
    return "gap, with a path candidate" if candidates else "gap"


@functools.lru_cache(maxsize=1)
def _ui_edges() -> Dict[str, Dict[str, Any]]:
    files = _page_files()
    out: Dict[str, Dict[str, Any]] = {}
    for name, edge in edges_gate._edges().items():
        ui = ui_files_of(edge, files)
        if ui:
            out[name] = {
                "ui": ui,
                "coverage": coverage_of(edge, _stories()),
                "candidates": candidates_of(ui, _stories(), _flows(), files),
                "gap": edge.get("ux_gap"),
            }
    return out


@pytest.mark.unit
@pytest.mark.parametrize(
    "name,state", MEASURED_EDGES, ids=[n for n, _ in MEASURED_EDGES]
)
def test_the_rule_still_classifies_a_known_edge(name: str, state: str) -> None:
    edge = _ui_edges().get(name)
    assert edge is not None, f"{name} is no longer a UI edge; the derivation changed"
    measured = state_of(edge["coverage"], edge["candidates"])
    assert measured == state, (
        f"{name} now reads as {measured!r}, not {state!r} (coverage "
        f"{edge['coverage']}, candidates {edge['candidates']}). Either the edge or its "
        "stories and flows moved, and MEASURED_EDGES and the map need updating with it, "
        "or a matching rule regressed."
    )


@pytest.mark.unit
def test_every_route_still_matches_the_real_tree() -> None:
    """The synthetic shapes below pin each route's logic; this pins that each one still
    finds something in the real catalogues, which is what a moved key or path breaks."""
    entries = [
        entry
        for edge in _ui_edges().values()
        for entry in edge["coverage"] + edge["candidates"]
    ]
    silent = [route for route in ROUTES if not any(e.endswith(route) for e in entries)]
    if not any(e.startswith(CITED) for e in entries):
        silent.append("a citation")
    assert not silent, f"no UI edge is matched through {silent} any more"


@pytest.mark.unit
def test_every_uncovered_ui_edge_says_why() -> None:
    silent = {
        name: edge["candidates"]
        for name, edge in sorted(_ui_edges().items())
        if not edge["coverage"] and not str(edge["gap"] or "").strip()
    }
    assert not silent, (
        "these UI edges have no story whose docs name theirs and cite no story or "
        "flow; cite one in the edge's stories or flows (the stories and flows whose "
        "paths match the edge's pages are listed beside it), add a story whose docs "
        "reach the edge, or give the edge a ux_gap reason in "
        f"scripts/tests/feature_edges.yaml: {silent}"
    )


@pytest.mark.unit
def test_the_number_of_gaps_is_pinned() -> None:
    gaps = sorted(name for name, edge in _ui_edges().items() if edge["gap"])
    assert len(gaps) <= MAX_UX_GAPS, (
        f"{len(gaps)} UI edges declare a ux_gap and MAX_UX_GAPS is pinned at "
        f"{MAX_UX_GAPS}. Cover the new edge with a story or flow; raising the pin is a "
        f"decision for review, not the default: {gaps}"
    )
    assert len(gaps) >= MAX_UX_GAPS, (
        f"only {len(gaps)} UI edges declare a ux_gap now; lower MAX_UX_GAPS to "
        f"{len(gaps)} so the pinned count keeps up with the gaps closed: {gaps}"
    )


@pytest.mark.unit
def test_no_covered_edge_keeps_a_gap() -> None:
    stale = sorted(
        (name, edge["coverage"])
        for name, edge in _ui_edges().items()
        if edge["coverage"] and edge["gap"]
    )
    assert not stale, (
        f"these edges declare a ux_gap but are now covered; remove the ux_gap: {stale}"
    )


@pytest.mark.unit
def test_a_gap_is_declared_only_on_a_ui_edge() -> None:
    misplaced = sorted(
        name
        for name, edge in edges_gate._edges().items()
        if edge.get("ux_gap") and name not in _ui_edges()
    )
    assert not misplaced, f"ux_gap on edges no page source reaches: {misplaced}"


_FILES = (
    "src/ui/src/components/a/Page.tsx",
    "src/ui/src/components/b/Other.tsx",
    "feature-platform/x/feature-ui/src/App.tsx",
    "lib/idp_common_pkg/idp_common/x.py",
)


@pytest.mark.unit
@pytest.mark.parametrize(
    "edge,expected",
    [
        (
            {"sides": {"a": ["src/ui/src/components/a/**"]}},
            {"src/ui/src/components/a/Page.tsx"},
        ),
        ({"sides": {"a": ["lib/idp_common_pkg/**"]}}, set()),
        (
            {
                "sides": {"x": ["feature-platform/x/**"]},
                "contract": [{"kind": "naming-convention", "detail": "d"}],
            },
            set(),
        ),
        (
            {
                "sides": {"x": ["feature-platform/x/**"]},
                "contract": [{"kind": "host-api", "detail": "d"}],
            },
            {"feature-platform/x/feature-ui/src/App.tsx"},
        ),
    ],
)
def test_ui_files_of_reads_each_shape(edge, expected):
    assert ui_files_of(edge, _FILES) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "stories,edge,expected",
    [
        (
            [{"id": "s2", "match": {"docs": ["page.md#section"]}}],
            {"docs": ["docs/page.md#section"]},
            ["story s2 (docs)"],
        ),
        (
            [{"id": "s3", "match": {"docs": ["page.md#other"]}}],
            {"docs": ["docs/page.md#section"]},
            [],
        ),
        (
            [{"id": "s1", "match": {"ui_paths": ["src/ui/src/components/a/**"]}}],
            {},
            [],
        ),
        (
            [],
            {"stories": ["s4"], "flows": ["9.3"]},
            ["cited story s4", "cited flow 9.3"],
        ),
    ],
)
def test_coverage_of_reads_each_shape(stories, edge, expected):
    assert coverage_of(edge, stories) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "stories,flows,expected",
    [
        (
            [{"id": "s1", "match": {"ui_paths": ["src/ui/src/components/a/**"]}}],
            [],
            ["story s1 (ui_paths)"],
        ),
        (
            [{"id": "s2", "match": {"docs": ["page.md#section"]}}],
            [],
            [],
        ),
        (
            [],
            [{"id": "9.1", "paths": ["src/ui/src/components/a/Page.tsx"]}],
            ["flow 9.1 (paths)"],
        ),
        ([], [{"id": "9.2", "paths": ["src/ui/src/components/b/**"]}], []),
    ],
)
def test_candidates_of_reads_each_shape(stories, flows, expected):
    ui = {"src/ui/src/components/a/Page.tsx"}
    assert candidates_of(ui, stories, flows, _FILES) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "coverage,candidates,expected",
    [
        (["story s (docs)", "cited flow 1.1"], [], "covered by citation"),
        (["story s (docs)"], ["flow 1.1 (paths)"], "covered by docs"),
        ([], ["flow 1.1 (paths)"], "gap, with a path candidate"),
        ([], [], "gap"),
    ],
)
def test_state_of_reads_each_shape(coverage, candidates, expected):
    assert state_of(coverage, candidates) == expected
