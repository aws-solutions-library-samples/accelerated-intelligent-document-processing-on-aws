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
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from repo_files import tracked_paths  # noqa: E402

#: A CloudFormation placeholder standing where a bare JSON value goes makes the raw
#: file invalid JSON; it is replaced before parsing, as the workflow tests do.
_UNQUOTED_PLACEHOLDER = re.compile(r'"\s*:\s*\$\{[^}]+\}')
#: A template's reference to a state machine definition file.
_DEFINITION_URI = re.compile(r"^\s*DefinitionUri:\s*['\"]?([^\s'\"#]+)", re.M)


def _definitions() -> list[Path]:
    """Every definition file a template names in ``DefinitionUri``, plus every
    tracked ``*.asl.json``.

    Read from ``DefinitionUri`` as well as by name, because a deployed definition
    need not be named ``*.asl.json`` (the fine-tuning one is ``definition.json``). A
    definition written inline in a template (``Definition:`` or
    ``DefinitionString:``) is not read; the one such state machine, in
    ``feature-platform/confbench-testset/template.yaml``, holds no intrinsic call.
    """
    found = set(tracked_paths(REPO, "*.asl.json"))
    for template in tracked_paths(REPO, "*.yaml", "*.yml"):
        for uri in _DEFINITION_URI.findall(template.read_text(errors="replace")):
            candidate = (template.parent / uri).resolve()
            if candidate.is_file():
                found.add(candidate)
    return sorted(found)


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
    """Whether a single-quoted literal in ``call`` is unterminated or ends early.

    Read the way Step Functions reads it: a literal ends at the first unescaped
    quote, and what follows it must be the next argument or the end of the call.
    So an apostrophe inside the text ends the literal there, however many there are.
    """
    i, n = 0, len(call)
    while i < n:
        if call[i] != "'":
            i += 1
            continue
        i += 1
        while i < n and call[i] != "'":
            i += 2 if call[i] == "\\" else 1
        if i >= n:
            return True  # unterminated
        i += 1
        rest = call[i:].lstrip()
        if not rest or rest[0] not in ",)":
            return True
    return False


def test_the_check_catches_an_unescaped_apostrophe():
    assert stray_quotes("States.Format('the point's step {}', $.Cause)")
    assert stray_quotes("States.Format('the point's and the hook's step {}', $.Cause)")
    assert stray_quotes("States.Format('unterminated {}, $.Cause)")
    assert not stray_quotes("States.Format('the point\\'s step {}', $.Cause)")
    assert not stray_quotes("States.Format('a {} b', $.Cause)")
    assert not stray_quotes("States.Format('{}/{}', $.a, States.Format('x{}', $.b))")


def test_definitions_include_one_not_named_asl_json():
    names = {p.name for p in _definitions()}
    assert "workflow.asl.json" in names
    assert "definition.json" in names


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
