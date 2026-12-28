# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""`idp_sdk/_core/images` imports only the standard library and its own modules.

`make images-smoke` runs in CI jobs that install nothing but Docker, uv and a
CPython 3.12 (`scripts/images_smoke.py` loads the package by path), and the
publisher imports it at module load. A third-party or `idp_sdk` import would pass
every unit test here, where the SDK's dependencies are installed, and fail only in
those jobs, so the property is checked statically and by loading the package on its
own under another name.
"""

import ast
import importlib.util
import sys
from pathlib import Path

import pytest

import idp_sdk._core.images as package

PACKAGE = Path(package.__file__).parent
MODULES = sorted(PACKAGE.glob("*.py"))


def _imports(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node, alias.name, 0
        elif isinstance(node, ast.ImportFrom):
            yield node, node.module or "", node.level


def _offending(source: str) -> list[str]:
    found = []
    for node, name, level in _imports(ast.parse(source)):
        if level == 1:
            continue  # a sibling module of the package
        top = name.split(".", 1)[0]
        if level or top not in sys.stdlib_module_names:
            found.append(f"line {node.lineno}: {'.' * level}{name}")
    return found


@pytest.mark.parametrize("module", MODULES, ids=lambda p: p.name)
def test_every_import_is_stdlib_or_a_sibling(module):
    offending = _offending(module.read_text())
    assert not offending, (
        f"{module.name} imports outside the standard library: {offending}"
    )


def test_the_package_has_modules_to_check():
    assert {"engine.py", "settings.py", "store.py", "python_build.py"} <= {
        m.name for m in MODULES
    }


@pytest.mark.parametrize(
    "line",
    ["import yaml", "from idp_sdk import x", "from ..publish import y", "import boto3"],
)
def test_the_check_rejects_what_would_break_the_standalone_load(line):
    assert _offending(line)


def test_the_package_loads_standalone_under_another_name():
    name = "images_standalone_probe"
    spec = importlib.util.spec_from_file_location(
        name, PACKAGE / "__init__.py", submodule_search_locations=[str(PACKAGE)]
    )
    probe = importlib.util.module_from_spec(spec)
    sys.modules[name] = probe
    try:
        spec.loader.exec_module(probe)
        assert probe.ImageSpec.__module__ == f"{name}.engine"
    finally:
        for key in [k for k in sys.modules if k == name or k.startswith(name + ".")]:
            del sys.modules[key]
