# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every intrinsic-function call in a state machine definition is well formed.

An intrinsic such as ``States.Format('text {}', $.Cause)`` lives inside a JSON
string, so the file stays valid JSON, every structural test reading it passes, and
the call is first parsed by Step Functions when CloudFormation creates or updates
the state machine. A string literal in it is single-quoted, and an unescaped
apostrophe inside one ("the point's policy step") ends the literal early: the
definition is then refused with SCHEMA_VALIDATION_FAILED, the stack update rolls
back, and nothing offline said so. This reads every call and checks its literals.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
#: A CloudFormation placeholder standing where a bare JSON value goes makes the raw
#: file invalid JSON; it is replaced before parsing, as the workflow tests do.
_UNQUOTED_PLACEHOLDER = re.compile(r'"\s*:\s*\$\{[^}]+\}')
#: A single-quoted literal, with ASL's backslash escapes.
_LITERAL = re.compile(r"'(?:\\.|[^'\\])*'")


def _definitions() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "*.asl.json"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return [REPO / p for p in out]


def _strings(node, path="$"):
    if isinstance(node, str):
        yield path, node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield from _strings(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _strings(v, f"{path}[{i}]")


def stray_quotes(call: str) -> bool:
    """Whether a quote is left once every well-formed literal is removed."""
    return "'" in _LITERAL.sub("", call)


def test_the_check_catches_an_unescaped_apostrophe():
    assert stray_quotes("States.Format('the point's step {}', $.Cause)")
    assert not stray_quotes("States.Format('the point\\'s step {}', $.Cause)")
    assert not stray_quotes("States.Format('a {} b', $.Cause)")


def test_definitions_are_found():
    assert len(_definitions()) >= 1


@pytest.mark.parametrize("path", _definitions(), ids=lambda p: str(p.relative_to(REPO)))
def test_every_intrinsic_literal_is_closed(path: Path):
    definition = json.loads(_UNQUOTED_PLACEHOLDER.sub('": 1', path.read_text()))
    bad = [
        f"{where}: {value[:120]}"
        for where, value in _strings(definition)
        if value.startswith("States.") and "(" in value and stray_quotes(value)
    ]
    assert not bad, (
        "an intrinsic call has an unescaped single quote, which Step Functions "
        "refuses at deploy time (write \\' or reword): " + "; ".join(bad)
    )
