# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The processing mode flag is read as a flag, never by Python truthiness (#2931).

``use_aws_blueprints`` (formerly ``use_bda``) can reach a reader as a real bool
or as the string a YAML, DynamoDB or UI round-trip produced. ``bool("false")``
is ``True``, so a reader that tests the raw value with truthiness runs a
Pipeline-mode profile in Blueprint mode. ``idp_common.config.flags`` holds the
one tolerant reading (``flag_is_true``, with ``blueprint_mode_value`` for the two
names), and the readers of a raw value in the shipped code go through it, or
through an equivalent coercion of their own.

This test parses every tracked Python file of the shipped trees (the SDK, CLI,
``idp_common``, the Lambda functions and the feature-platform extensions) and
fails on the two shapes the defect took:

- ``bool(...)`` around anything that names the flag, and
- the raw read of the flag (``x.get("use_aws_blueprints")``,
  ``x["use_aws_blueprints"]``, ``getattr(x, "use_aws_blueprints", ...)``) used
  directly as a condition.

What it does not catch is a raw read assigned to a name and tested later, which
would need data-flow analysis. An attribute read on a validated ``IDPConfig``
(``config.use_aws_blueprints``) used directly as a condition is not flagged,
because the model already holds a bool there; wrapped in ``bool()`` it is,
because that shape is matched by the flag's name alone.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from repo_files import tracked_paths

REPO = Path(__file__).resolve().parents[2]

FLAG_NAMES = frozenset({"use_aws_blueprints", "use_bda"})

#: The trees whose code ships: libraries, Lambda functions and extensions.
SHIPPED_TREES = ("lib", "src", "nested", "patterns", "feature-platform")


def _shipped_python_files() -> list[Path]:
    out = []
    for path in tracked_paths(REPO, "*.py"):
        rel = path.relative_to(REPO).as_posix()
        if rel.split("/", 1)[0] not in SHIPPED_TREES:
            continue
        if "/tests/" in f"/{rel}" or path.name.startswith("test_"):
            continue
        out.append(path)
    return out


def _is_flag_constant(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value in FLAG_NAMES


def _names_the_flag(node: ast.AST) -> bool:
    return any(
        _is_flag_constant(n) or (isinstance(n, ast.Attribute) and n.attr in FLAG_NAMES)
        for n in ast.walk(node)
    )


def _is_raw_read(node: ast.AST) -> bool:
    """A read of the flag's raw value from a dict or by ``getattr``."""
    if isinstance(node, ast.Subscript):
        return _is_flag_constant(node.slice)
    if isinstance(node, ast.Call) and node.args:
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "get":
            return _is_flag_constant(node.args[0])
        if isinstance(func, ast.Name) and func.id == "getattr":
            return len(node.args) >= 2 and _is_flag_constant(node.args[1])
    return False


def _conditions(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, (ast.If, ast.IfExp, ast.While, ast.Assert)):
            yield node.test
        elif isinstance(node, ast.BoolOp):
            yield from node.values
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            yield node.operand
        elif isinstance(node, ast.comprehension):
            yield from node.ifs


def truthiness_reads(source: str) -> list[int]:
    """Line numbers of truthiness reads of the mode flag in ``source``."""
    tree = ast.parse(source)
    lines = {
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "bool"
        and any(_names_the_flag(a) for a in node.args)
    }
    lines.update(c.lineno for c in _conditions(tree) if _is_raw_read(c))
    return sorted(lines)


@pytest.mark.unit
@pytest.mark.parametrize(
    "snippet",
    [
        'use = bool(config.get("use_aws_blueprints", False))',
        'use = bool(getattr(config, "use_aws_blueprints", False))',
        'mode = "bda" if s.get("use_aws_blueprints", s.get("use_bda")) else "x"',
        'if cfg["use_bda"]:\n    pass',
        'if not getattr(cfg, "use_aws_blueprints", False):\n    pass',
        'ok = x and d.get("use_bda")',
        'keep = [c for c in configs if c.get("use_bda")]',
    ],
)
def test_the_scanner_finds_each_shape(snippet):
    assert truthiness_reads(snippet) == [1]


@pytest.mark.unit
@pytest.mark.parametrize(
    "snippet",
    [
        "use = flag_is_true(blueprint_mode_value(config))",
        'use = _coerce_bool(payload.get("use_aws_blueprints"))',
        "if validated.use_aws_blueprints:\n    pass",
        'if condition.setting == "use_aws_blueprints":\n    pass',
        'doc["use_aws_blueprints"] = mode == "bda"',
    ],
)
def test_the_scanner_passes_the_tolerant_reads(snippet):
    assert truthiness_reads(snippet) == []


@pytest.mark.unit
def test_no_shipped_code_reads_the_mode_flag_by_truthiness():
    files = _shipped_python_files()
    assert files, "found no shipped Python files"
    findings = []
    for path in files:
        source = path.read_text(encoding="utf-8")
        if not any(name in source for name in FLAG_NAMES):
            continue
        findings += [
            f"{path.relative_to(REPO)}:{line}" for line in truthiness_reads(source)
        ]
    assert not findings, (
        "The processing mode flag is read by truthiness, which reads the string "
        "'false' as Blueprint mode. Use "
        "idp_common.config.flags.flag_is_true(blueprint_mode_value(...)):\n  "
        + "\n  ".join(findings)
    )
