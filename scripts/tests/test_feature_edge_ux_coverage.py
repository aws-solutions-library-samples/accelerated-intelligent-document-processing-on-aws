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

A UI edge is **covered** when any of these holds:

* a story's ``match.ui_paths`` matches one of the edge's UI files;
* a story's ``match.docs`` names a section the edge's ``docs`` name;
* a flow's ``paths`` match one of the edge's UI files;
* the edge cites the story or flow in its own ``stories`` or ``flows``.

An uncovered UI edge must say why in its own ``ux_gap`` field, one reason for that
edge, and a covered edge must not carry one: a gap that coverage has since closed is
stale. That is the whole ratchet, and it is per member on purpose; there is no list of
edges here.

What this does not check: that the covering story or flow actually walks the path the
edge describes, or that it passes. Coverage is by spelling, the way story selection
already is, and a story that cites the right docs section can still stop before the
edge's screens.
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
STORIES = "scripts/ux_stories.toml"
FLOWS = "scripts/ux_flows.yaml"
HOST_UI_PREFIX = "src/ui/src/"
EXTENSION_UI_MARKER = "/feature-ui/src/"
EXTENSION_UI_CONTRACTS = frozenset({"host-api", "shared-ui"})

#: A UI edge the tree covers today and one it declares a gap for, so a rule that
#: stops matching fails here rather than turning every edge into a gap or none.
MEASURED_EDGES = (
    ("tour-follows-navigation", "covered"),
    ("anonymizer-pairs-profiles", "gap"),
)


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
    ui_files: Set[str],
    stories: Iterable[Dict[str, Any]],
    flows: Iterable[Dict[str, Any]],
    files: Iterable[str],
) -> List[str]:
    """Why ``edge`` counts as covered, one entry per story or flow, or empty."""
    files = tuple(files)
    edge_docs = {_docs_key(d) for d in edges_gate._list(edge, "docs")}
    found: List[str] = []
    for story in stories:
        match = story.get("match") or {}
        if ui_files & files_matching(match.get("ui_paths") or [], files):
            found.append(f"story {story.get('id')} (ui_paths)")
        elif edge_docs & {_docs_key(d) for d in match.get("docs") or []}:
            found.append(f"story {story.get('id')} (docs)")
    for flow in flows:
        if ui_files & files_matching(flow.get("paths") or [], files):
            found.append(f"flow {flow.get('id')} (paths)")
    found += [f"cited story {s}" for s in edges_gate._list(edge, "stories")]
    found += [f"cited flow {f}" for f in edges_gate._list(edge, "flows")]
    return found


@functools.lru_cache(maxsize=1)
def _ui_edges() -> Dict[str, Dict[str, Any]]:
    files = _page_files()
    out: Dict[str, Dict[str, Any]] = {}
    for name, edge in edges_gate._edges().items():
        ui = ui_files_of(edge, files)
        if ui:
            out[name] = {
                "ui": ui,
                "coverage": coverage_of(edge, ui, _stories(), _flows(), files),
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
    covered = bool(edge["coverage"])
    assert covered == (state == "covered"), (
        f"{name} was expected to be {state}, but coverage is {edge['coverage']}"
    )


@pytest.mark.unit
def test_every_uncovered_ui_edge_says_why() -> None:
    silent = sorted(
        name
        for name, edge in _ui_edges().items()
        if not edge["coverage"] and not str(edge["gap"] or "").strip()
    )
    assert not silent, (
        "these UI edges are exercised by no story or flow; add a story or flow whose "
        "ui_paths or docs reach them, cite one in the edge's stories or flows, or give "
        f"the edge a ux_gap reason in scripts/tests/feature_edges.yaml: {silent}"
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
    "stories,flows,edge,expected",
    [
        (
            [{"id": "s1", "match": {"ui_paths": ["src/ui/src/components/a/**"]}}],
            [],
            {},
            ["story s1 (ui_paths)"],
        ),
        (
            [{"id": "s2", "match": {"docs": ["page.md#section"]}}],
            [],
            {"docs": ["docs/page.md#section"]},
            ["story s2 (docs)"],
        ),
        (
            [{"id": "s3", "match": {"docs": ["page.md#other"]}}],
            [],
            {"docs": ["docs/page.md#section"]},
            [],
        ),
        (
            [],
            [{"id": "9.1", "paths": ["src/ui/src/components/a/Page.tsx"]}],
            {},
            ["flow 9.1 (paths)"],
        ),
        ([], [{"id": "9.2", "paths": ["src/ui/src/components/b/**"]}], {}, []),
        (
            [],
            [],
            {"stories": ["s4"], "flows": ["9.3"]},
            ["cited story s4", "cited flow 9.3"],
        ),
    ],
)
def test_coverage_of_reads_each_shape(stories, flows, edge, expected):
    ui = {"src/ui/src/components/a/Page.tsx"}
    assert coverage_of(edge, ui, stories, flows, _FILES) == expected
