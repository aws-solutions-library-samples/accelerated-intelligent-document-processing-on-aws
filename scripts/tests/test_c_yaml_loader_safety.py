# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The private YAML loaders under ``scripts/`` stay safe on either parser.

Most of those loaders derive from ``getattr(yaml, "CSafeLoader", yaml.SafeLoader)``:
libyaml's parser when PyYAML was built with it, the pure-Python one otherwise.
``yaml.CSafeLoader`` is not a ``yaml.SafeLoader`` subclass, so the
``issubclass(..., yaml.SafeLoader)`` check that guards the SDLC harness's loaders
(``scripts/sdlc/tests/test_cfn_loader_safety.py``) cannot vouch for these. This
file does instead:

- every loader class under ``scripts/`` derives from a safe base, read from the
  source, so a base changed to ``yaml.Loader`` (or a fallback changed to it) fails
  here whichever parser the host has;
- ``yaml.CSafeLoader`` builds values with ``SafeConstructor`` and nothing richer;
- a ``python/object/apply`` payload is refused, or parses to inert data, under
  loaders built this way.
"""

from __future__ import annotations

import ast
import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
import yaml.constructor

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]

# Under yaml.Loader, FullLoader or UnsafeLoader this imports os and calls it.
_PAYLOAD = "a: !!python/object/apply:os.system ['true']"

# The base-class expressions a loader under scripts/ may name directly.
_SAFE_BASE_TEXT = {"yaml.SafeLoader", "yaml.CSafeLoader"}
# The one expression a name used as a loader base may be bound to.
_SAFE_BASE_EXPR = ast.unparse(
    ast.parse('getattr(yaml, "CSafeLoader", yaml.SafeLoader)', mode="eval")
)


def _tracked_sources() -> list[Path]:
    out = subprocess.run(  # noqa: S603 - fixed git argv
        ["git", "ls-files", "scripts/*.py"],  # noqa: S607 - git from PATH
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [REPO / rel for rel in out.split()]


def _bindings(scope: ast.AST) -> dict[str, set[str]]:
    """Names assigned directly in ``scope`` (not in a nested function or class)."""
    bound: dict[str, set[str]] = {}
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    bound.setdefault(target.id, set()).add(ast.unparse(node.value))
        pending.extend(ast.iter_child_nodes(node))
    return bound


def _loader_bases(path: Path) -> list[tuple[int, str, str]]:
    """``(line, class name, problem)`` for each loader class with an unsafe base."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    module_bound = _bindings(tree)
    classes = {n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}
    problems = []
    # (scope whose direct bindings a class's base name resolves against, class)
    scoped: list[tuple[ast.AST, ast.ClassDef]] = []
    for scope in ast.walk(tree):
        if isinstance(scope, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)):
            pending = list(ast.iter_child_nodes(scope))
            while pending:
                node = pending.pop()
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if isinstance(node, ast.ClassDef):
                    scoped.append((scope, node))
                pending.extend(ast.iter_child_nodes(node))
    for scope, node in scoped:
        local = _bindings(scope) if not isinstance(scope, ast.Module) else {}
        for base in node.bases:
            text = ast.unparse(base)
            if text in _SAFE_BASE_TEXT or text in classes:
                continue
            if isinstance(base, ast.Name):
                values = local.get(base.id) or module_bound.get(base.id)
                if values is None or "CSafeLoader" not in "".join(values):
                    if "Loader" in text:
                        problems.append((node.lineno, node.name, text))
                    continue  # a name bound to something that is not a loader
                if values != {_SAFE_BASE_EXPR}:
                    problems.append((node.lineno, node.name, f"{text} = {values}"))
            elif "Loader" in text:
                problems.append((node.lineno, node.name, text))
    return problems


def test_every_loader_under_scripts_has_a_safe_base() -> None:
    sources = _tracked_sources()
    assert len(sources) > 100, "git ls-files found almost nothing; discovery broke"
    found = []
    for path in sources:
        for line, name, problem in _loader_bases(path):
            found.append(f"{path.relative_to(REPO)}:{line} {name}: {problem}")
    assert not found, (
        "loader classes under scripts/ whose base is not yaml.SafeLoader, "
        f"yaml.CSafeLoader or {_SAFE_BASE_EXPR}:\n  " + "\n  ".join(found)
    )


def test_the_check_reads_an_unsafe_base(tmp_path: Path) -> None:
    """The source check above must see the two ways a base can become unsafe."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import yaml\n"
        'Base = getattr(yaml, "CSafeLoader", yaml.Loader)\n'
        "class A(Base):\n    pass\n"
        "class B(yaml.FullLoader):\n    pass\n"
        "class C(yaml.SafeLoader):\n    pass\n",
        encoding="utf-8",
    )
    assert sorted(name for _, name, _ in _loader_bases(probe)) == ["A", "B"]


def test_csafeloader_constructs_with_the_safe_constructor_only() -> None:
    base = getattr(yaml, "CSafeLoader", None)
    if base is None:
        pytest.skip("PyYAML has no libyaml here, so every loader is a SafeLoader")
    assert issubclass(base, yaml.constructor.SafeConstructor)
    assert not issubclass(base, yaml.constructor.FullConstructor)
    tags = list(base.yaml_constructors) + list(base.yaml_multi_constructors)
    assert not [t for t in tags if "python/" in str(t)]


def _load_by_path(rel: str) -> Any:
    name = f"_c_yaml_safety_{Path(rel).stem}"
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


# Two converted loaders that read the repository's templates in CI: (file, attribute,
# whether the attribute is a factory that returns the loader class).
_CONVERTED = [
    ("scripts/vpc_egress.py", "_CfnLoader", False),
    ("scripts/check_data_plane_tags.py", "_cfn_tag_loader", True),
]


@pytest.mark.parametrize(
    ("rel", "attr", "factory"), _CONVERTED, ids=[f"{r}:{a}" for r, a, _ in _CONVERTED]
)
def test_a_converted_loader_cannot_execute_a_python_tag(
    rel: str, attr: str, factory: bool
) -> None:
    loader_cls = getattr(_load_by_path(rel), attr)
    if factory:
        loader_cls = loader_cls()
    base = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    assert issubclass(loader_cls, base)
    loader = loader_cls(_PAYLOAD)
    try:
        result = loader.get_single_data()
    except yaml.constructor.ConstructorError:
        return  # refused outright
    finally:
        loader.dispose()
    assert isinstance(result["a"], (str, list, dict, type(None)))
