# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every place one feature couples to another has an edge in the integration map.

``scripts/tests/feature_edges.yaml`` is the map. Each edge names the participants it
joins (host features from the map's ``participants``, and extensions by the
``featureId`` their ``feature.yaml`` or ``config_library/extensions-marketplace.yaml``
declares), the ``contract`` that couples them, the ``sides`` that hold each
participant's half of it, and the docs, tests, stories and flows that cover it.

Features drift apart in three ways nobody notices until a user does: one side
changes a contract the other depends on, one side gains a capability the other
should offer, or the screens where they meet stop agreeing. The map is what a
reviewer, or a later sweep, reads to know which other code a change can break. This
test keeps the map from going stale.

What this gate checks:

* **Universe closure.** Coupling sites are derived from source on every run, and each
  must be claimed by exactly one edge's ``sites``; a claimed site that is no longer
  derived is stale. Five kinds are derived:

  - ``mention:<path>:<featureId>`` -- a source file outside that feature's own
    directory holds a string literal naming the featureId. Python is read by AST,
    so comments never count, and a docstring counts only on a function decorated
    as an agent ``tool``, whose docstring becomes the model's tool description.
    TypeScript and JavaScript string and template literals count, comments do not.
    An id that is a path segment (``feature-platform/pii-anonymizer``) is a path,
    not a reference to the feature.
  - ``import:<featureId>:<idp_common.subpackage>`` -- an extension's code imports
    a host library subpackage.
  - ``grant:<template>:<LogicalId>:<action>`` -- an IAM statement in a host
    template whose condition keys on the ``idp:feature-id`` resource tag, which is
    how host code reaches a resource any extension owns.
  - ``hook:<featureId>:<hookPoint>`` -- a ``feature.yaml`` registers a pipeline
    hook.
  - ``hostop:<featureId>:<field>`` -- an extension's UI calls a host API operation
    through the host client, found as a GraphQL operation in a template literal.

* **Each derivation still fires.** :data:`MEASURED_SITES` holds one site per kind
  that the tree has today, so a rule that silently stops matching fails rather than
  emptying the universe.
* **Host operations resolve.** Every operation an extension calls must be one the
  REST dispatcher routes, or the extension's page fails at runtime.
* **The map resolves.** Every participant an edge names exists, and each one
  whose source is in this repository has ``sides``; every host participant is used;
  every ``sides`` path matches a file git lists; the file of every ``mention``,
  ``import`` and ``hostop`` site lies inside one of its edge's ``sides`` (a
  ``grant`` site names a template resource and a ``hook`` site a manifest entry,
  and neither is held to a side, so that a template every edge would otherwise list
  stays out of them); every contract kind is in the vocabulary and every vocabulary term is used; every doc section, test
  file, story and flow an edge cites exists.

**Reach is by spelling.** A featureId assembled at runtime, imported under another
name from a module that holds the literal, or written in JSX text rather than a
string literal is not a ``mention``. Test files are outside the universe: a test
that names another feature's id, imports the host library or calls a host operation
exercises a coupling rather than creating one, and its fixtures would otherwise each
need an edge. The TypeScript and JavaScript scanner is approximate: it has no
state for regular-expression literals or JSX text, so a quote in either can hide the
literals after it until the next matching quote. That fails in one of two ways: a
mention it misses is a site the gate stops requiring, and a phantom one is a site
with no edge, which fails visibly. Shared host data with no featureId in it (a
tracking-table record one feature writes and another reads), host UI that renders
another feature's components, and a lookup by resource-name prefix are not derived
at all; the map declares those edges, and their ``sides`` keep resolving or the
test fails. The host stack exports each extension imports are derived and pinned by
``test_cfn_export_ownership.py`` rather than here, because every extension imports
them and they are the platform's contract rather than one feature's.

⚠️ **This gate checks that coupling is mapped, not that it works.** It cannot tell
whether a message the producer builds is one the consumer parses, or whether an
edge's ``sides`` list every file that matters. What it guarantees is that a new
cross-feature reference cannot arrive without an edge, that an edge cannot outlive
its coupling, and that what an edge cites still exists.
"""

from __future__ import annotations

import ast
import functools
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any, Dict, Iterator, List, Set, Tuple

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
MAP_PATH = Path(__file__).resolve().parent / "feature_edges.yaml"

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import check_markdown_links  # noqa: E402
import gate_premises  # noqa: E402

FEATURE_ROOT = "feature-platform"
MARKETPLACE_CATALOG = "config_library/extensions-marketplace.yaml"
DISPATCHER_SPEC = (
    "nested/api-resolvers/src/lambda/http_api_dispatcher/api_validation_spec.json"
)
STORIES = "scripts/ux_stories.toml"
FLOWS = "scripts/ux_flows.yaml"

#: The IAM condition key that scopes a host grant to resources an extension owns.
FEATURE_TAG_KEY = "aws:ResourceTag/idp:feature-id"

PYTHON_SUFFIXES = (".py",)
SCRIPT_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")

#: One site per derivation rule that the tree holds today, each with why it is here.
MEASURED_SITES = (
    (
        "mention:lib/idp_common_pkg/idp_common/agents/quick_start/agent.py:idp-auto-optimizer",
        "a featureId in an agent prompt",
    ),
    (
        "mention:lib/idp_common_pkg/idp_common/agents/quick_start/tools/bootstrap_tools.py:idp-auto-optimizer",
        "a featureId in a tool description, which is a docstring",
    ),
    (
        "mention:src/ui/src/hooks/use-synthetic-data-generator.ts:idp-data-generator",
        "a featureId in a TypeScript string literal",
    ),
    (
        "import:idp-data-generator:idp_common.synthesis",
        "an extension importing a host library subpackage",
    ),
    (
        "grant:template.yaml:AgentChatProcessorFunction:sqs:SendMessage",
        "a host grant keyed on the feature tag",
    ),
    ("hook:pii-anonymizer:preprocessing", "a pipeline hook in a feature.yaml"),
    (
        "hostop:pii-anonymizer:setActiveVersion",
        "an extension UI calling a host API operation",
    ),
)

#: Site kinds found in a file, which the claiming edge's ``sides`` must contain.
FILE_SITE_KINDS = frozenset({"mention", "import", "hostop"})


# ---------------------------------------------------------------------------
# The tree
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=None)
def _tracked(*globs: str) -> Tuple[str, ...]:
    """Files git lists, new ones included, so a coupling fails before its commit."""
    return gate_premises.tracked_files(*globs, root=REPO_ROOT, include_untracked=True)


def _is_test_path(rel: str) -> bool:
    parts = rel.split("/")
    name = parts[-1]
    return (
        "tests" in parts
        or "__tests__" in parts
        or name.startswith("test_")
        or name == "conftest.py"
        or re.search(r"\.(test|spec)\.[cm]?[jt]sx?$", name) is not None
    )


def _read(rel: str) -> str | None:
    try:
        return (REPO_ROOT / rel).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


@functools.lru_cache(maxsize=1)
def feature_dirs() -> Dict[str, str]:
    """``{featureId: directory}`` for every extension with a ``feature.yaml``."""
    found: Dict[str, str] = {}
    for rel in _tracked(f"{FEATURE_ROOT}/*/feature.yaml"):
        manifest = yaml.safe_load(_read(rel) or "") or {}
        feature_id = manifest.get("featureId")
        if isinstance(feature_id, str) and feature_id:
            found[feature_id] = rel.rsplit("/", 1)[0]
    return found


@functools.lru_cache(maxsize=1)
def catalog_only_features() -> Set[str]:
    """Marketplace features with no source in this repository."""
    catalog = yaml.safe_load(_read(MARKETPLACE_CATALOG) or "") or {}
    ids = {
        entry["featureId"]
        for entry in catalog.get("features") or []
        if isinstance(entry, dict) and isinstance(entry.get("featureId"), str)
    }
    return ids - set(feature_dirs())


@functools.lru_cache(maxsize=1)
def feature_ids() -> Set[str]:
    return set(feature_dirs()) | catalog_only_features()


def _owning_feature(rel: str) -> str | None:
    for feature_id, directory in feature_dirs().items():
        if rel.startswith(directory + "/"):
            return feature_id
    return None


# ---------------------------------------------------------------------------
# Derivation: mentions
# ---------------------------------------------------------------------------


def _id_pattern(ids: Set[str]) -> re.Pattern[str]:
    alternation = "|".join(re.escape(i) for i in sorted(ids, key=len, reverse=True))
    return re.compile(rf"(?<![A-Za-z0-9_/-])({alternation})(?![A-Za-z0-9_/-])")


def _is_tool_decorated(node: ast.AST) -> bool:
    for decorator in getattr(node, "decorator_list", []):
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        name = target.attr if isinstance(target, ast.Attribute) else None
        if isinstance(target, ast.Name):
            name = target.id
        if name == "tool":
            return True
    return False


def python_strings(source: str) -> List[str]:
    """String constants in ``source``, minus docstrings that are not tool docs."""
    tree = ast.parse(source)
    docstrings: Set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            continue
        body = node.body
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
            and not _is_tool_decorated(node)
        ):
            docstrings.add(id(body[0].value))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


def script_strings(source: str) -> List[str]:
    """String and template literals in TypeScript or JavaScript, minus comments.

    A small scanner rather than a regex, so that ``//`` inside a string is not read
    as a comment and a quote inside a comment is not read as a string.
    """
    out: List[str] = []
    i, n = 0, len(source)
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            end = source.find("\n", i)
            i = n if end < 0 else end
        elif ch == "/" and nxt == "*":
            end = source.find("*/", i + 2)
            i = n if end < 0 else end + 2
        elif ch in "'\"`":
            j = i + 1
            while j < n and source[j] != ch:
                if source[j] == "\\":
                    j += 1
                elif ch != "`" and source[j] == "\n":
                    break
                j += 1
            out.append(source[i + 1 : j])
            i = j + 1
        else:
            i += 1
    return out


def mentions_in(rel: str, source: str, ids: Set[str]) -> Set[str]:
    """The featureIds ``source`` names in a string literal."""
    if rel.endswith(PYTHON_SUFFIXES):
        try:
            strings = python_strings(source)
        except SyntaxError:
            return set()
    else:
        strings = script_strings(source)
    pattern = _id_pattern(ids)
    return {match for text in strings for match in pattern.findall(text)}


def _mention_sites() -> Iterator[Tuple[str, str]]:
    ids = feature_ids()
    globs = tuple(f"*{suffix}" for suffix in PYTHON_SUFFIXES + SCRIPT_SUFFIXES)
    for rel in _tracked(*globs):
        if _is_test_path(rel):
            continue
        source = _read(rel)
        if source is None:
            continue
        owner = _owning_feature(rel)
        for feature_id in mentions_in(rel, source, ids):
            if feature_id != owner:
                yield f"mention:{rel}:{feature_id}", rel


# ---------------------------------------------------------------------------
# Derivation: imports, grants, hooks, host operations
# ---------------------------------------------------------------------------


def host_imports(source: str) -> Set[str]:
    """``idp_common.<subpackage>`` for every ``idp_common`` import in ``source``."""
    found: Set[str] = set()
    for node in ast.walk(ast.parse(source)):
        names: List[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
            if node.module == "idp_common":
                names = [f"idp_common.{alias.name}" for alias in node.names]
        for name in names:
            parts = name.split(".")
            if parts[0] == "idp_common" and len(parts) > 1:
                found.add(".".join(parts[:2]))
    return found


def _import_sites() -> Iterator[Tuple[str, str]]:
    for feature_id, directory in feature_dirs().items():
        for rel in _tracked(f"{directory}/*.py"):
            if _is_test_path(rel):
                continue
            try:
                modules = host_imports(_read(rel) or "")
            except SyntaxError:
                continue
            for module in modules:
                yield f"import:{feature_id}:{module}", rel


def _statements(node: Any) -> Iterator[Dict[str, Any]]:
    if isinstance(node, dict):
        if "Effect" in node and ("Action" in node or "NotAction" in node):
            yield node
        for value in node.values():
            yield from _statements(value)
    elif isinstance(node, list):
        for value in node:
            yield from _statements(value)


def tag_grants(template: Dict[str, Any]) -> Set[Tuple[str, str]]:
    """``(logical id, action)`` for each statement conditioned on the feature tag."""
    found: Set[Tuple[str, str]] = set()
    for logical_id, body in (template.get("Resources") or {}).items():
        for statement in _statements(body):
            if FEATURE_TAG_KEY not in json.dumps(statement.get("Condition") or {}):
                continue
            actions = statement.get("Action") or statement.get("NotAction")
            for action in actions if isinstance(actions, list) else [actions]:
                if isinstance(action, str):
                    found.add((logical_id, action))
    return found


@functools.lru_cache(maxsize=1)
def _templates() -> Tuple[str, ...]:
    out = subprocess.run(
        ["bash", "scripts/discover_templates.sh", "cfn"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return tuple(sorted(line.strip() for line in out.splitlines() if line.strip()))


def _grant_sites() -> Iterator[Tuple[str, str]]:
    for rel in _templates():
        if _owning_feature(rel) is not None:
            continue
        for logical_id, action in tag_grants(gate_premises.load_template(rel)):
            yield f"grant:{rel}:{logical_id}:{action}", rel


def _hook_sites() -> Iterator[Tuple[str, str]]:
    for feature_id, directory in feature_dirs().items():
        rel = f"{directory}/feature.yaml"
        manifest = yaml.safe_load(_read(rel) or "") or {}
        for hook_point in manifest.get("pipelineHooks") or {}:
            yield f"hook:{feature_id}:{hook_point}", rel


_OPERATION = re.compile(
    r"\s*(?:query|mutation|subscription)\b\s*\w*\s*(?:\([^)]*\))?\s*\{\s*(\w+)"
)


def graphql_root_fields(source: str) -> Set[str]:
    """The root field of each literal in ``source`` that is a GraphQL operation."""
    found: Set[str] = set()
    for text in script_strings(source):
        match = _OPERATION.match(text)
        if match:
            found.add(match.group(1))
    return found


def _hostop_sites() -> Iterator[Tuple[str, str]]:
    for feature_id, directory in feature_dirs().items():
        globs = tuple(f"{directory}/*{suffix}" for suffix in SCRIPT_SUFFIXES)
        for rel in _tracked(*globs):
            if _is_test_path(rel):
                continue
            for field in graphql_root_fields(_read(rel) or ""):
                yield f"hostop:{feature_id}:{field}", rel


@functools.lru_cache(maxsize=1)
def derived_sites() -> Dict[str, Set[str]]:
    """``{site: files it was found in}`` across every derivation rule."""
    found: Dict[str, Set[str]] = {}
    for derive in (
        _mention_sites,
        _import_sites,
        _grant_sites,
        _hook_sites,
        _hostop_sites,
    ):
        for site, rel in derive():
            found.setdefault(site, set()).add(rel)
    return found


# ---------------------------------------------------------------------------
# The map
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=1)
def _map() -> Dict[str, Any]:
    return yaml.safe_load(MAP_PATH.read_text(encoding="utf-8")) or {}


def _edges() -> Dict[str, Dict[str, Any]]:
    return _map().get("edges") or {}


def _participants() -> Dict[str, Dict[str, Any]]:
    return _map().get("participants") or {}


def _list(entry: Dict[str, Any], key: str) -> List[Any]:
    value = entry.get(key) or []
    return value if isinstance(value, list) else [value]


def claimed_sites() -> Dict[str, List[str]]:
    claims: Dict[str, List[str]] = {}
    for name, edge in _edges().items():
        for site in _list(edge, "sites"):
            claims.setdefault(site, []).append(name)
    return claims


def _glob_regex(pattern: str) -> re.Pattern[str]:
    out = ""
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(out + r"\Z")


def _matches(pattern: str) -> List[str]:
    regex = _glob_regex(pattern)
    return [rel for rel in _tracked() if regex.match(rel)]


def _side_patterns(edge: Dict[str, Any]) -> List[str]:
    sides = edge.get("sides") or {}
    return [pattern for paths in sides.values() for pattern in paths or []]


# ---------------------------------------------------------------------------
# Closure
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("site,why", MEASURED_SITES, ids=[s for s, _ in MEASURED_SITES])
def test_the_derivation_finds_each_kind_of_site(site: str, why: str) -> None:
    assert site in derived_sites(), (
        f"{why} is no longer derived: {site}. Either the coupling moved (update this "
        "list and the map) or a derivation rule regressed."
    )


@pytest.mark.unit
def test_every_derived_site_has_one_edge() -> None:
    claims = claimed_sites()
    unclaimed = sorted(site for site in derived_sites() if site not in claims)
    assert not unclaimed, (
        "these cross-feature coupling sites have no edge in "
        "scripts/tests/feature_edges.yaml; add each to the `sites` of the edge it "
        "belongs to, or add an edge naming the participants, the contract and each "
        "side's paths:\n  " + "\n  ".join(unclaimed)
    )
    twice = {site: names for site, names in claims.items() if len(names) > 1}
    assert not twice, f"claimed by more than one edge: {twice}"


@pytest.mark.unit
def test_no_edge_claims_a_site_that_is_gone() -> None:
    stale = sorted(site for site in claimed_sites() if site not in derived_sites())
    assert not stale, (
        f"stale map sites (no longer derived from source): {stale}. If the coupling "
        "was removed, remove the site, and the edge if nothing else holds it; if it "
        "moved or was renamed, the other side may still depend on the old name."
    )


@pytest.mark.unit
def test_every_site_file_is_inside_its_edges_sides() -> None:
    outside = []
    claims = claimed_sites()
    for site, files in derived_sites().items():
        if site.split(":", 1)[0] not in FILE_SITE_KINDS:
            continue
        for name in claims.get(site, []):
            regexes = [_glob_regex(p) for p in _side_patterns(_edges()[name])]
            outside += [
                (name, site, rel)
                for rel in sorted(files)
                if not any(r.match(rel) for r in regexes)
            ]
    assert not outside, (
        "these sites sit in files none of their edge's `sides` cover; add the path to "
        f"the side of the participant that owns it: {outside}"
    )


# ---------------------------------------------------------------------------
# Contracts the derivation can check
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=1)
def routed_operations() -> Set[str]:
    spec = json.loads(_read(DISPATCHER_SPEC) or "{}")
    return set(spec.get("fields") or {})


@pytest.mark.unit
def test_every_host_operation_an_extension_calls_is_routed() -> None:
    routed = routed_operations()
    assert routed, f"read no operations from {DISPATCHER_SPEC}; the spec moved"
    missing = sorted(
        (site, sorted(files))
        for site, files in derived_sites().items()
        if site.startswith("hostop:") and site.rsplit(":", 1)[1] not in routed
    )
    assert not missing, (
        "extension UIs call host operations the REST dispatcher does not route, so "
        f"their pages fail at runtime: {missing}"
    )


# ---------------------------------------------------------------------------
# The map resolves
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_every_edge_names_known_participants() -> None:
    known = set(_participants()) | feature_ids()
    problems = []
    for name, edge in _edges().items():
        between = _list(edge, "between")
        if len(set(between)) < 2:
            problems.append((name, "needs at least two distinct participants"))
        problems += [
            (name, f"unknown participant {p!r}") for p in between if p not in known
        ]
        problems += [
            (name, f"sides names {p!r}, which is not in `between`")
            for p in (edge.get("sides") or {})
            if p not in between
        ]
        problems += [
            (name, f"{p!r} has source in this repository but no `sides`")
            for p in between
            if p in known
            and p not in catalog_only_features()
            and not (edge.get("sides") or {}).get(p)
        ]
        if not edge.get("summary"):
            problems.append((name, "has no summary"))
    assert not problems, problems


@pytest.mark.unit
def test_every_host_participant_is_used_and_documented() -> None:
    used = {p for edge in _edges().values() for p in _list(edge, "between")}
    unused = sorted(set(_participants()) - used)
    assert not unused, f"participants no edge names: {unused}"
    missing = sorted(
        (name, entry.get("docs"))
        for name, entry in _participants().items()
        if not entry.get("name")
        or not entry.get("docs")
        or not (REPO_ROOT / entry["docs"]).is_file()
    )
    assert not missing, (
        f"participants without a name or an existing docs page: {missing}"
    )


@pytest.mark.unit
def test_every_edge_points_at_code() -> None:
    bare = sorted(name for name, edge in _edges().items() if not _side_patterns(edge))
    assert not bare, f"edges with no `sides`, so nothing keeps them current: {bare}"
    unmatched = sorted(
        (name, pattern)
        for name, edge in _edges().items()
        for pattern in _side_patterns(edge)
        if not _matches(pattern)
    )
    assert not unmatched, f"`sides` paths that match no file git lists: {unmatched}"


@pytest.mark.unit
def test_every_contract_kind_is_defined_and_used() -> None:
    vocabulary = set(_map().get("contracts") or {})
    used: Set[str] = set()
    problems = []
    for name, edge in _edges().items():
        contract = _list(edge, "contract")
        if not contract:
            problems.append((name, "has no contract"))
        for term in contract:
            kind = term.get("kind") if isinstance(term, dict) else None
            if kind not in vocabulary or not term.get("detail"):
                problems.append((name, term))
            else:
                used.add(kind)
    assert not problems, (
        f"contract terms missing a defined kind or a detail: {problems}"
    )
    unused = sorted(vocabulary - used)
    assert not unused, f"contract kinds no edge uses: {unused}"


@functools.lru_cache(maxsize=None)
def _anchors(rel: str) -> Set[str]:
    return check_markdown_links.anchors(_read(rel) or "")


@pytest.mark.unit
def test_every_cited_doc_section_exists() -> None:
    broken = []
    for name, edge in _edges().items():
        for ref in _list(edge, "docs"):
            path, _, anchor = ref.partition("#")
            if not (REPO_ROOT / path).is_file():
                broken.append((name, ref, "no such file"))
            elif anchor and anchor not in _anchors(path):
                broken.append((name, ref, "no such heading"))
    assert not broken, broken


@pytest.mark.unit
def test_every_cited_test_exists() -> None:
    tracked = set(_tracked())
    missing = sorted(
        (name, rel)
        for name, edge in _edges().items()
        for rel in _list(edge, "tests")
        if rel not in tracked
    )
    assert not missing, f"cited tests that git does not list: {missing}"


@pytest.mark.unit
def test_every_cited_story_and_flow_exists() -> None:
    stories = {
        story["id"]
        for story in tomllib.loads(_read(STORIES) or "").get("stories") or []
    }
    flows = {
        str(flow.get("id"))
        for flow in (yaml.safe_load(_read(FLOWS) or "") or {}).get("flows") or []
        if isinstance(flow, dict)
    }
    missing = [
        (name, kind, ref)
        for name, edge in _edges().items()
        for kind, known in (("stories", stories), ("flows", flows))
        for ref in _list(edge, kind)
        if str(ref) not in known
    ]
    assert stories and flows, "read no stories or no flows; a catalogue moved"
    assert not missing, missing


# ---------------------------------------------------------------------------
# The detectors, on the shapes they claim to read
# ---------------------------------------------------------------------------

_IDS = {"idp-data-generator", "pii-anonymizer"}


@pytest.mark.unit
@pytest.mark.parametrize(
    "rel,source,expected",
    [
        ("a.py", 'X = "idp-data-generator"', {"idp-data-generator"}),
        ("a.py", 'P = f"use {x} or idp-data-generator."', {"idp-data-generator"}),
        ("a.py", '"""Owned by idp-data-generator."""', set()),
        ("a.py", "# idp-data-generator\nX = 1", set()),
        ("a.py", 'def f():\n    """idp-data-generator"""', set()),
        (
            "a.py",
            '@tool\ndef f():\n    """Use idp-data-generator."""',
            {"idp-data-generator"},
        ),
        (
            "a.py",
            '@strands.tool\ndef f():\n    """pii-anonymizer"""',
            {"pii-anonymizer"},
        ),
        ("a.py", 'P = "feature-platform/pii-anonymizer/hook"', set()),
        ("a.py", 'S = "-feature-pii-anonymizer"', set()),
        ("a.py", 'S = "pii-anonymizer-v2"', set()),
        ("a.ts", "const ID = 'idp-data-generator';", {"idp-data-generator"}),
        ("a.tsx", "byId('pii-anonymizer');", {"pii-anonymizer"}),
        ("a.mjs", 'export const id = "pii-anonymizer";', {"pii-anonymizer"}),
        ("a.ts", "const T = `see ${x} idp-data-generator`;", {"idp-data-generator"}),
        ("a.ts", "// idp-data-generator\nconst x = 1;", set()),
        ("a.ts", "/* 'pii-anonymizer' */ const u = 'https://x//y';", set()),
        (
            "a.ts",
            "const u = 'a//b'; const id = \"pii-anonymizer\";",
            {"pii-anonymizer"},
        ),
    ],
)
def test_the_mention_scan_reads_each_shape(rel, source, expected):
    assert mentions_in(rel, source, _IDS) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "source,expected",
    [
        ("from idp_common.synthesis import engine", {"idp_common.synthesis"}),
        ("from idp_common.config.models import X", {"idp_common.config"}),
        ("import idp_common.utils.log_sanitizer", {"idp_common.utils"}),
        ("from idp_common import bedrock", {"idp_common.bedrock"}),
        ("def f():\n    from idp_common.ocr import x", {"idp_common.ocr"}),
        ("from .idp_common import x", set()),
        ("import idp_commonx.a", set()),
    ],
)
def test_the_import_scan_reads_each_shape(source, expected):
    assert host_imports(source) == expected


@pytest.mark.unit
def test_the_grant_scan_reads_only_feature_tag_conditions():
    template = {
        "Resources": {
            "Fn": {
                "Properties": {
                    "Policies": [
                        {
                            "Statement": [
                                {
                                    "Effect": "Allow",
                                    "Action": ["sqs:SendMessage", "sqs:GetQueueUrl"],
                                    "Resource": "*",
                                    "Condition": {"StringLike": {FEATURE_TAG_KEY: "*"}},
                                },
                                {"Effect": "Allow", "Action": "s3:GetObject"},
                            ]
                        }
                    ]
                }
            },
            "Role": {
                "Properties": {
                    "PolicyDocument": {
                        "Statement": {
                            "Effect": "Allow",
                            "Action": "lambda:InvokeFunction",
                            "Condition": {
                                "StringEquals": {"aws:ResourceTag/other": "x"}
                            },
                        }
                    }
                }
            },
        }
    }
    assert tag_grants(template) == {
        ("Fn", "sqs:SendMessage"),
        ("Fn", "sqs:GetQueueUrl"),
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    "source,expected",
    [
        (
            "const Q = /* GraphQL */ `query GetX($a: String!) { getX(a: $a) { ok } }`;",
            {"getX"},
        ),
        ("const M = `mutation SetY { setY { ok } }`;", {"setY"}),
        ("const S = `subscription { onZ { id } }`;", {"onZ"}),
        ("// `query Old { gone }`\nconst x = 1;", set()),
        ("const t = `a query about { stuff }`;", set()),
    ],
)
def test_the_host_operation_scan_reads_each_shape(source, expected):
    assert graphql_root_fields(source) == expected
