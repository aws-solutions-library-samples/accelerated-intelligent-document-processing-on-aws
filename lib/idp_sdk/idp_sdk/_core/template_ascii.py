# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Refuse CloudFormation templates that hold a non-ASCII character.

Why
---
CloudFormation's ``GetTemplate`` returns every non-ASCII character of a stored
template as ``?``. The stack itself deploys the right characters, so nothing is
visibly wrong until a template is read back with ``GetTemplate`` and submitted
again: every value that held such a character then differs from the deployed one,
so the resubmission updates resources and custom resources it never meant to
touch, and stores the ``?`` wherever a value is persisted. The configuration
schema the stack writes at deploy time is one such value. Keeping every
published template ASCII makes any template read back from ``GetTemplate``
identical to the one that was deployed.

Measured on a deployed stack: a Lambda function description deployed as
``Data-mart rollup Lambda <em dash> populates ...`` came back from
``GetTemplate`` as ``Data-mart rollup Lambda ? populates ...``, through the
AWS CLI and boto3 alike, while the function's own description still held the
em dash. Resubmitting that output updated every resource whose properties held
such a character, and the configuration schema stored by the custom resource
then read ``?`` where the template had the dash. Reproduce it with
``aws cloudformation get-template --stack-name <stack>`` on any stack whose
template holds a non-ASCII character.

What is checked
---------------
Two things, because either one alone has a gap:

1. **The raw text.** Every character of the file, comments included. Templates
   that are deployed directly rather than through the publisher reach
   CloudFormation with their comments intact.
2. **Every parsed key and value.** ``sam package`` writes a non-ASCII character
   as a ``\\u2014``-style escape inside a double-quoted string, so a packaged
   template is pure ASCII on disk while its values are not. Only parsing finds
   those, and the publisher checks packaged templates.

Used by the publisher before it uploads a template and by
``scripts/tests/test_template_ascii.py`` over every template in the repository.
"""

from __future__ import annotations

import unicodedata
from pathlib import Path
from typing import Any

import yaml

from idp_sdk._core.cfn_yaml import load_cfn_yaml

__all__ = [
    "NonAsciiTemplateError",
    "check_template_file",
    "check_template_text",
    "non_ascii_findings",
]

#: How many findings an error message lists before summarising the rest.
MAX_LISTED = 20


class NonAsciiTemplateError(ValueError):
    """A template holds a non-ASCII character, or could not be parsed to check."""


def _describe(ch: str) -> str:
    return f"U+{ord(ch):04X} {unicodedata.name(ch, 'UNNAMED')}"


def _raw_findings(text: str) -> list[str]:
    # Lines are counted on "\n" alone. `str.splitlines()` also breaks on U+0085,
    # U+2028 and U+2029 and drops them, and YAML folds U+0085 inside a scalar
    # into a line break, so neither check would ever see one.
    findings = []
    lineno, col = 1, 0
    for ch in text:
        if ch == "\n":
            lineno, col = lineno + 1, 0
            continue
        col += 1
        if ord(ch) > 127:
            findings.append(f"line {lineno}, column {col}: {_describe(ch)}")
    return findings


def _walk(node: Any, path: list[str], findings: list[str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            where = ".".join([*path, str(key)])
            if isinstance(key, str):
                for ch in key:
                    if ord(ch) > 127:
                        findings.append(f"key {where}: {_describe(ch)}")
            _walk(value, [*path, str(key)], findings)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _walk(value, [*path, str(index)], findings)
    elif isinstance(node, str):
        for ch in node:
            if ord(ch) > 127:
                findings.append(f"value {'.'.join(path)}: {_describe(ch)}")


def non_ascii_findings(text: str) -> list[str]:
    """Every non-ASCII character in ``text``, by position and by parsed path.

    A character written literally is reported twice, once by line and column and
    once by the key path of the value holding it; a character written as an
    escape is reported only by path. Raises :class:`NonAsciiTemplateError` when
    the text does not parse, because an escaped character cannot then be ruled
    out.
    """
    findings = _raw_findings(text)
    try:
        document = load_cfn_yaml(text)
    except yaml.YAMLError as exc:
        raise NonAsciiTemplateError(
            f"the template could not be parsed to check it for non-ASCII values: {exc}"
        ) from exc
    _walk(document, [], findings)
    return findings


def check_template_text(text: str, source: str) -> None:
    """Raise :class:`NonAsciiTemplateError` naming ``source`` if ``text`` is not ASCII."""
    try:
        findings = non_ascii_findings(text)
    except NonAsciiTemplateError as exc:
        raise NonAsciiTemplateError(f"{source}: {exc}") from exc
    if not findings:
        return
    listed = "\n".join(f"  {f}" for f in findings[:MAX_LISTED])
    more = len(findings) - MAX_LISTED
    tail = f"\n  ... and {more} more" if more > 0 else ""
    raise NonAsciiTemplateError(
        f"{source} contains {len(findings)} non-ASCII finding(s). CloudFormation's "
        f"GetTemplate returns each such character as '?', so a template read back "
        f"and resubmitted would silently change these values. Replace them with "
        f"ASCII (for example '-' for a dash, '->' for an arrow):\n{listed}{tail}"
    )


def check_template_file(path: str | Path) -> None:
    """:func:`check_template_text` over the file at ``path``, read as UTF-8."""
    check_template_text(Path(path).read_text(encoding="utf-8"), str(path))
