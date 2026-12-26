# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The private YAML loaders under ``scripts/`` stay safe on either parser.

Those loaders derive from ``getattr(yaml, "CSafeLoader", yaml.SafeLoader)``:
libyaml's parser when PyYAML was built with it, the pure-Python one otherwise.
``yaml.CSafeLoader`` is not a ``yaml.SafeLoader`` subclass, so an
``issubclass(..., yaml.SafeLoader)`` check cannot vouch for them.
``scripts/sdlc/tests/test_cfn_loader_safety.py`` runs its payload checks on the loaders
it lists; this file covers every loader under ``scripts/``:

- every loader class under ``scripts/`` derives from a safe base, read from the
  source, so a base changed to ``yaml.Loader`` (or a fallback changed to it) fails
  here whichever parser the host has;
- every one of them names the fallback expression rather than ``yaml.SafeLoader``,
  so none parses in pure Python where PyYAML has libyaml, which made the tests that
  read templates several times slower;
- ``yaml.CSafeLoader`` builds values with ``SafeConstructor`` and nothing richer;
- a ``python/object/apply`` payload is refused, or parses to inert data, under
  loaders built this way.
"""

from __future__ import annotations

import ast
import functools
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
import yaml.constructor
from repo_files import tracked_paths

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]

# Under yaml.Loader, FullLoader or UnsafeLoader this imports os and calls it.
_PAYLOAD = "a: !!python/object/apply:os.system ['true']"

# The one base named directly that is SAFE, for the safety check only: the C-parser
# check below rejects it too, so a new loader must use _SAFE_BASE_EXPR. A bare
# yaml.CSafeLoader is safe but fails to import where PyYAML has no libyaml.
_SAFE_BASE_TEXT = {"yaml.SafeLoader"}
# The one expression a name used as a loader base may be bound to.
_SAFE_BASE_EXPR = ast.unparse(
    ast.parse('getattr(yaml, "CSafeLoader", yaml.SafeLoader)', mode="eval")
)


def _scripts_sources() -> list[Path]:
    scripts = REPO / "scripts"
    return [p for p in tracked_paths(REPO, "*.py") if p.is_relative_to(scripts)]


def _direct_children(scope: ast.AST) -> list[ast.AST]:
    """Nodes in ``scope`` outside any nested function or class body."""
    found: list[ast.AST] = []
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        found.append(node)
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            pending.extend(ast.iter_child_nodes(node))
    return found


def _bindings(scope: ast.AST) -> dict[str, set[str]]:
    """The values assigned to each name directly in ``scope``."""
    bound: dict[str, set[str]] = {}
    for node in _direct_children(scope):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                bound.setdefault(target.id, set()).add(ast.unparse(value))
    return bound


def _is_loaderish(text: str) -> bool:
    return "Loader" in text or "yaml." in text


@functools.lru_cache(maxsize=None)
def _parse_source(text: str) -> ast.Module:
    return ast.parse(text)


def _parsed(path: Path) -> ast.Module:
    """One parse per content, shared by the two source checks below.

    Keyed on the text rather than the path, so a file rewritten during a run is never
    answered from its old content.
    """
    return _parse_source(path.read_text(encoding="utf-8"))


def _findings(allowed_text: frozenset[str]) -> list[str]:
    """Every loader class under ``scripts/`` whose base is outside ``allowed_text``.

    An unparseable tracked file is a finding rather than an error, and a discovery that
    finds almost nothing fails, so neither check can pass having read nothing.
    """
    sources = _scripts_sources()
    assert len(sources) > 100, "found almost no files under scripts/; discovery broke"
    found = []
    for path in sources:
        try:
            problems = _loader_bases(path, allowed_text)
        except SyntaxError as exc:
            found.append(f"{path.relative_to(REPO)}: cannot be parsed ({exc.msg})")
            continue
        for line, name, problem in problems:
            found.append(f"{path.relative_to(REPO)}:{line} {name}: {problem}")
    return found


def _loader_bases(
    path: Path, allowed_text: frozenset[str] = frozenset(_SAFE_BASE_TEXT)
) -> list[tuple[int, str, str]]:
    """``(line, class name, problem)`` for each loader class with an unsafe base.

    A class is a loader when its name, a base, or the value a base name is bound
    to mentions a loader. Each of its bases must then be a name in
    ``allowed_text`` (by default ``yaml.SafeLoader``; the C-parser check passes
    none), another class in the same file, or a name bound only to an allowed name
    or to the fallback expression.
    """
    tree = _parsed(path)
    module_bound = _bindings(tree)
    classes = {n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}
    safe_values = allowed_text | {_SAFE_BASE_EXPR}
    problems = []
    scopes = [
        n
        for n in ast.walk(tree)
        if isinstance(
            n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        )
    ]
    for scope in scopes:
        local = {} if isinstance(scope, ast.Module) else _bindings(scope)
        for node in _direct_children(scope):
            if not isinstance(node, ast.ClassDef):
                continue
            resolved = []
            for base in node.bases:
                text = ast.unparse(base)
                values = None
                if isinstance(base, ast.Name):
                    values = local.get(base.id) or module_bound.get(base.id)
                resolved.append((text, values))
            mentions = [node.name] + [t for t, _ in resolved]
            mentions += [v for _, vs in resolved for v in vs or ()]
            if not any("Loader" in m for m in mentions):
                continue
            for text, values in resolved:
                if text in allowed_text or (text in classes and values is None):
                    continue
                if values is not None and not any(_is_loaderish(v) for v in values):
                    continue  # bound to something that is not a loader
                if values is None or not values <= safe_values:
                    shown = text if values is None else f"{text} = {sorted(values)}"
                    problems.append((node.lineno, node.name, shown))
    return problems


def test_every_loader_under_scripts_has_a_safe_base() -> None:
    found = _findings(frozenset(_SAFE_BASE_TEXT))
    assert not found, (
        "loader classes under scripts/ whose base is not yaml.SafeLoader or "
        f"{_SAFE_BASE_EXPR}:\n  " + "\n  ".join(found)
    )


def test_every_loader_under_scripts_uses_the_c_parser_where_there_is_one() -> None:
    """A safe base is not enough: ``yaml.SafeLoader`` named directly parses in Python."""
    found = _findings(frozenset())
    assert not found, (
        f"loader classes under scripts/ whose base is not {_SAFE_BASE_EXPR}:\n  "
        + "\n  ".join(found)
    )


def test_the_c_parser_check_reads_a_direct_safeloader_base(tmp_path: Path) -> None:
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import yaml\n"
        "Slow = yaml.SafeLoader\n"
        'Fast = getattr(yaml, "CSafeLoader", yaml.SafeLoader)\n'
        "class A(yaml.SafeLoader):\n    pass\n"
        "class B(Slow):\n    pass\n"
        "class C(Fast):\n    pass\n"
        "class D(C):\n    pass\n",
        encoding="utf-8",
    )
    flagged = _loader_bases(probe, allowed_text=frozenset())
    assert sorted(name for _, name, _ in flagged) == ["A", "B"]


def test_the_check_reads_an_unsafe_base(tmp_path: Path) -> None:
    """The source check above must see each way a base can become unsafe."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        "from typing import Any\n"
        "import yaml\n"
        'Base = getattr(yaml, "CSafeLoader", yaml.Loader)\n'
        'Annotated: Any = getattr(yaml, "CSafeLoader", yaml.FullLoader)\n'
        'Fine: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)\n'
        "class A(Base):\n    pass\n"
        "class B(yaml.FullLoader):\n    pass\n"
        "class C(yaml.SafeLoader):\n    pass\n"
        "class D(Annotated):\n    pass\n"
        "class E(Fine):\n    pass\n"
        "class F(C):\n    pass\n"
        "def make():\n"
        "    base = yaml.Loader\n"
        "    class G(base):\n        pass\n"
        "    return G\n"
        "def other():\n"
        '    base = getattr(yaml, "CSafeLoader", yaml.SafeLoader)\n'
        "    class H(base):\n        pass\n"
        "    return H\n"
        "class NotAYamlThing(dict):\n    pass\n"
        "class Holder:\n    class I(yaml.UnsafeLoader):\n        pass\n"
        "class J(yaml.CSafeLoader):\n    pass\n",
        encoding="utf-8",
    )
    assert sorted(name for _, name, _ in _loader_bases(probe)) == [
        "A",
        "B",
        "D",
        "G",
        "I",
        "J",
    ]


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
