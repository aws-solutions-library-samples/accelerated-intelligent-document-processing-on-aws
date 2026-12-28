# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The text check the source scans use to skip files that cannot match."""

import ast

import pytest

from tests.unit._source_scan import may_name


def _identifiers(source: str) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            found.add(node.arg)
    return found


@pytest.mark.unit
@pytest.mark.parametrize(
    "source",
    [
        "regional_default(x)",
        "mod.regional_default(x)",
        "f(regional_default=1)",
        # Python reads identifiers through NFKC, so this parses as the ASCII name.
        "\uff52egional_default(x)",
        "mod.\uff52egional_default(x)",
    ],
)
def test_every_spelling_the_parser_reads_as_the_name_is_kept(source):
    assert "regional_default" in _identifiers(source)
    assert may_name(source, {"regional_default"})


@pytest.mark.unit
def test_a_file_without_the_name_is_skipped():
    assert not may_name("other_function(x)  # nothing here", {"regional_default"})
    assert not may_name("caf\u00e9 = other_function(x)", {"regional_default"})


@pytest.mark.unit
def test_any_of_several_names_is_enough():
    assert may_name("b.sleep(1)", ("converse", "sleep"))
    assert not may_name("b.wait(1)", ("converse", "sleep"))
