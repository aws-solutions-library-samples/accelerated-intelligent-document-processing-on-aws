# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every reader of the ``cognito:groups`` claim uses the one shared parser.

``idp_common.cognito_groups.groups_from_claim`` is the parser for the claim. The
claim reaches a function in several forms (a list, the REST API authorizer's
comma-joined string, the HTTP API authorizer's ``"[Admin Reviewer]"``), and a
reader that parses it by hand reads some of them differently from the host. The
hand-written readers this replaced did: ``raw.strip("[]").split()`` reads the
malformed ``"[Admin"`` as the group ``Admin``, where the host reads it as no groups,
and ``isinstance(groups, str)`` reads ``"Admin,Reviewer"`` as one group that matches
nothing, where the host reads two.

A function whose image carries no ``idp_common`` cannot import the parser, so it
imports a byte-identical copy of ``cognito_groups.py`` committed beside its code,
the same guarded-vendoring shape as ``log_sanitizer.py``
(``test_resolver_log_sanitizer.py``) and the scope modules
(``get_file_contents_resolver/test_scope_vendored.py``).

What the tests below hold, each derived from the tree rather than from a list:

* every committed copy is byte-identical to the canonical module;
* every read of the claim in shipped code sits inside a call to the parser, so a
  new hand-written reader fails here wherever it is written;
* every function that reads the claim and carries no ``idp_common`` has the copy
  beside it, and imports it rather than the library;
* no function that carries ``idp_common`` also carries a copy, which would leave
  two importable modules of one name resolved by ``sys.path`` order.

The canonical module is read by path, never through ``import idp_common``: an
editable install may resolve to a different checkout.
"""

from __future__ import annotations

import ast
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import idp_common_carriers  # noqa: E402

pytestmark = pytest.mark.unit

REPO = idp_common_carriers.REPO_ROOT
CANONICAL = REPO / "lib/idp_common_pkg/idp_common/cognito_groups.py"
COPY_NAME = "cognito_groups.py"

#: The trees that ship code which can read the claim: the shared library, the
#: nested stacks' Lambdas, the root stack's Lambdas and the Feature Platform.
SHIPPED_ROOTS = (
    "lib/idp_common_pkg/idp_common",
    "nested",
    "src/lambda",
    "feature-platform",
)

#: The calls that parse the claim. ``_coerce_groups`` is the REST adapter's
#: one-line wrapper over ``groups_from_claim``.
PARSERS = frozenset({"groups_from_claim", "is_unreadable_claim", "_coerce_groups"})

CLAIM = "cognito:groups"


def _is_test_file(path: Path) -> bool:
    parts = path.relative_to(REPO).parts
    return (
        "tests" in parts
        or "test" in parts
        or "__tests__" in parts
        or path.name.startswith("test_")
        or path.name.endswith("_test.py")
        or path.name in {"conftest.py", "_harness.py"}
    )


def _shipped_python_files() -> list[Path]:
    listed = subprocess.run(
        [
            "git",
            "ls-files",
            "--cached",
            "--others",
            "--exclude-standard",
            "--",
            *SHIPPED_ROOTS,
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return sorted(
        REPO / name
        for name in listed
        if name.endswith(".py")
        and (REPO / name).is_file()
        and not _is_test_file(REPO / name)
    )


def _claim_reads(tree: ast.AST) -> list[ast.AST]:
    """Every expression that reads the claim: ``x.get("cognito:groups")``, ``x[...]``."""
    reads: list[ast.AST] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == CLAIM
        ):
            reads.append(node)
        elif (
            isinstance(node, ast.Subscript)
            and isinstance(node.ctx, ast.Load)
            and isinstance(node.slice, ast.Constant)
            and node.slice.value == CLAIM
        ):
            reads.append(node)
    return reads


def _callee(call: ast.Call) -> str:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return ""


def _unparsed_reads(path: Path) -> list[str]:
    """``path:line`` for each claim read whose value no parser call receives."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    # A read assigned to a plain name counts when that name is passed to a parser
    # in the same function, which is how the adapter compares an asserted claim
    # with the verified one.
    parsed_names: dict[ast.AST, set[str]] = {}

    def scope_of(node: ast.AST) -> ast.AST:
        while node in parents and not isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)
        ):
            node = parents[node]
        return node

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _callee(node) in PARSERS:
            for arg in node.args:
                if isinstance(arg, ast.Name):
                    parsed_names.setdefault(scope_of(node), set()).add(arg.id)

    missing = []
    for read in _claim_reads(tree):
        node, ok = read, False
        while node in parents:
            parent = parents[node]
            if isinstance(parent, ast.Call) and _callee(parent) in PARSERS:
                ok = node in parent.args
                break
            if isinstance(parent, ast.Assign) and len(parent.targets) == 1:
                target = parent.targets[0]
                ok = isinstance(target, ast.Name) and target.id in parsed_names.get(
                    scope_of(parent), set()
                )
                break
            if isinstance(parent, (ast.stmt, ast.FunctionDef)):
                break
            node = parent
        if not ok:
            missing.append(f"{path.relative_to(REPO)}:{read.lineno}")
    return missing


def _readers() -> list[Path]:
    return [
        path
        for path in _shipped_python_files()
        if CLAIM in path.read_text(encoding="utf-8")
        and _claim_reads(ast.parse(path.read_text(encoding="utf-8")))
    ]


def _copies() -> list[Path]:
    return [
        path
        for path in _shipped_python_files()
        if path.name == COPY_NAME and path.resolve() != CANONICAL.resolve()
    ]


def _image_source_of(path: Path) -> Path | None:
    """The image source directory whose image ships ``path``, the most specific one."""
    best = None
    resolved = path.resolve()
    for _template, _logical_id, source in idp_common_carriers.image_function_sources():
        directory = (REPO / source).resolve()
        if directory in resolved.parents and (
            best is None or len(directory.parts) > len(best.parts)
        ):
            best = directory
    return best


def _imports(path: Path, *, unconditional: bool = False) -> set[str]:
    """The modules ``path`` imports.

    With ``unconditional``, an import in the body of a ``try`` whose handler imports
    the vendored copy is left out: that is the shape a module shared between the
    library and a vendoring function uses to reach whichever parser it has.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skipped: set[ast.AST] = set()
    if unconditional:
        for node in ast.walk(tree):
            if isinstance(node, ast.Try) and any(
                isinstance(inner, ast.ImportFrom) and inner.module == "cognito_groups"
                for handler in node.handlers
                for inner in ast.walk(handler)
            ):
                skipped.update(inner for stmt in node.body for inner in ast.walk(stmt))
    names: set[str] = set()
    for node in ast.walk(tree):
        if node in skipped:
            continue
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_the_reader_universe_is_not_empty():
    """A walk that finds no reader proves nothing about the readers."""
    readers = _readers()
    assert len(readers) > 10, f"found only {readers}; the walk is broken"
    assert CANONICAL.is_file()


@pytest.mark.parametrize("copy", _copies(), ids=lambda p: str(p.relative_to(REPO)))
def test_every_copy_is_byte_identical_to_the_canonical_parser(copy):
    assert copy.read_bytes() == CANONICAL.read_bytes(), (
        f"{copy.relative_to(REPO)} has drifted from "
        f"{CANONICAL.relative_to(REPO)}. A group parser that differs between call "
        "sites admits a caller in one place it refuses in another. Re-copy:\n"
        f"  cp {CANONICAL.relative_to(REPO)} {copy.relative_to(REPO)}"
    )


def test_every_claim_read_goes_through_the_parser():
    """No shipped code parses the claim by hand."""
    missing = [site for path in _readers() for site in _unparsed_reads(path)]
    assert not missing, (
        "These lines read the cognito:groups claim without passing it to "
        "groups_from_claim (idp_common.cognito_groups, or the vendored "
        "cognito_groups.py where the function carries no idp_common). A hand-written "
        "reader reads some claim forms differently from the host:\n  "
        + "\n  ".join(missing)
    )


def test_a_function_without_idp_common_has_the_copy_and_imports_it():
    carriers = idp_common_carriers.image_sources_carrying_idp_common()
    problems = []
    for path in _readers():
        if CANONICAL.parent in path.resolve().parents:
            continue  # the library itself
        source = _image_source_of(path)
        if source is None:
            problems.append(f"{path.relative_to(REPO)}: ships in no image source")
            continue
        imported = _imports(path)
        if source in carriers:
            if "cognito_groups" in imported:
                problems.append(
                    f"{path.relative_to(REPO)}: its image carries idp_common, so "
                    "import idp_common.cognito_groups rather than a copy"
                )
            continue
        if not (source / COPY_NAME).is_file():
            problems.append(
                f"{path.relative_to(REPO)}: its image carries no idp_common and "
                f"{(source / COPY_NAME).relative_to(REPO)} is missing"
            )
        if "cognito_groups" not in imported:
            problems.append(
                f"{path.relative_to(REPO)}: its image carries no idp_common, so it "
                "must import the vendored cognito_groups"
            )
        unconditional = _imports(path, unconditional=True)
        if any(name.split(".")[0] == "idp_common" for name in unconditional):
            problems.append(
                f"{path.relative_to(REPO)}: imports idp_common, which its image "
                "does not carry"
            )
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("copy", _copies(), ids=lambda p: str(p.relative_to(REPO)))
def test_no_copy_sits_where_idp_common_is_installed(copy):
    carriers = idp_common_carriers.image_sources_carrying_idp_common()
    assert copy.parent.resolve() not in carriers, (
        f"{copy.relative_to(REPO)} sits in an image that also installs idp_common: "
        "two importable parsers, resolved by sys.path order. Delete the copy and "
        "import idp_common.cognito_groups."
    )
    assert any(path.parent == copy.parent for path in _readers()) or any(
        "cognito_groups" in _imports(path)
        for path in copy.parent.glob("*.py")
        if path != copy
    ), f"{copy.relative_to(REPO)} is imported by nothing beside it; delete it"


@pytest.mark.parametrize("copy", _copies(), ids=lambda p: str(p.relative_to(REPO)))
def test_the_shipped_copy_reads_the_claim_forms(copy):
    """Smoke-test the bytes that ship, loaded by path."""
    spec = importlib.util.spec_from_file_location(f"copy_{copy.parent.name}", copy)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.groups_from_claim("[Admin Reviewer]") == ["Admin", "Reviewer"]
    assert module.groups_from_claim("Admin,Reviewer") == ["Admin", "Reviewer"]
    assert module.groups_from_claim("[Admin") == []
    assert module.is_unreadable_claim("[Admin") is True


def _load_by_path(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


#: The characters the claim's string forms use as syntax (docs/rbac.md, "Group
#: names"): the REST form's comma, the HTTP API form's space and brackets, and the
#: JSON-encoded list's double quote. ASCII whitespace stands in for the space.
SEPARATORS = frozenset(',[]" \t\r\n')


def test_every_group_the_stack_creates_reads_back_from_every_claim_form():
    """Group names are where the separator constraint is kept, so check them.

    Read from ``template.yaml`` through the live checks' own reader, so a group
    added there is checked with no edit here. Each name must hold no separator,
    and the whole set must read back unchanged from the REST, HTTP API and
    JSON-encoded forms the canonical parser accepts.
    """
    template_groups = _load_by_path(
        REPO / "scripts/security/live_checks/cognito_groups.py",
        "_live_checks_cognito_groups_for_claim_forms",
    )
    parser = _load_by_path(CANONICAL, "_canonical_cognito_groups_for_claim_forms")
    names = template_groups.cognito_groups_ordered()
    assert len(names) > 1, names
    bad = [name for name in names if SEPARATORS.intersection(name)]
    assert not bad, (
        f"template.yaml creates group(s) {bad} containing a character the claim "
        "forms use as a separator; the REST and HTTP API authorizers would deliver "
        "them as different groups. See docs/rbac.md, 'Group names'."
    )
    forms = {
        "list": list(names),
        "rest": ",".join(names),
        "http-api": "[" + " ".join(names) + "]",
        "json": "[" + ",".join(f'"{name}"' for name in names) + "]",
    }
    for form, claim in forms.items():
        assert parser.groups_from_claim(claim) == names, form
