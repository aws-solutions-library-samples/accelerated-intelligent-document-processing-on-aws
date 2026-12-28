# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The per-Region and per-stack caches are emptied around every test.

``tests/conftest.py`` names them in ``PER_REGION_CACHES`` and empties them on
both edges of every test. A name that no longer matches its module would be
skipped silently, so each one is imported and checked here, and a real entry is
put in each before the reset runs.
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


def test_every_listed_cache_exists_and_the_reset_empties_it():
    conftest = importlib.import_module("tests.conftest")
    # Imported here so the Bedrock session reset is counted whatever ran first.
    importlib.import_module("idp_common.bedrock.session")

    modules = {}
    for module_name, attr in conftest.PER_REGION_CACHES:
        module = importlib.import_module(module_name)
        assert isinstance(getattr(module, attr, None), dict), (
            f"{module_name}.{attr} is not a dict cache any more; update "
            "PER_REGION_CACHES in tests/conftest.py"
        )
        modules[(module_name, attr)] = module
    for (_name, attr), module in modules.items():
        getattr(module, attr)["probe-region"] = object()

    cleared = conftest.reset_per_region_caches()

    assert cleared == len(conftest.PER_REGION_CACHES) + 1  # + the Bedrock session
    for (module_name, attr), module in modules.items():
        assert getattr(module, attr) == {}, f"{module_name}.{attr} kept its entry"


def test_the_reset_runs_on_both_edges_of_every_test():
    path = Path(__file__).resolve().parents[1] / "conftest.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    (fixture,) = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_isolated_per_region_caches"
    ]
    assert any(
        isinstance(d, ast.Call)
        and ast.unparse(d.func) == "pytest.fixture"
        and any(
            k.arg == "autouse" and ast.unparse(k.value) == "True" for k in d.keywords
        )
        for d in fixture.decorator_list
    )
    assert ast.unparse(fixture).count("reset_per_region_caches()") == 2
