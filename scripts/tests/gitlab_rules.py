# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A reader for GitLab ``rules:if`` expressions, shared by the CI-job tests.

The story-job tests (``test_ux_test_stories_ci_jobs.py``) pin it against GitLab's
grammar, and the GovCloud request tests (``test_request_govcloud_test.py``) read the
GovCloud jobs' rules with it, so the expression language has one implementation and
one set of grammar tests. :func:`predicate` is the entry point.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable, Mapping

Predicate = Callable[[Mapping[str, str]], bool]


_TOKEN_RE = re.compile(
    r"\s*(?:(?P<var>\$[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<string>\"[^\"]*\"|'[^']*')"
    r"|(?P<regex>/(?:[^/\\\n]|\\.)+/[a-z]*)"
    r"|(?P<null>null)\b"
    r"|(?P<op>==|!=|=~|!~|&&|\|\||\(|\)))"
)
_COMPARISONS = frozenset({"==", "!=", "=~", "!~"})
_REGEX_FLAGS = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


def _tokens(expression: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    at, end = 0, len(expression.rstrip())
    while at < end:
        match = _TOKEN_RE.match(expression, at)
        assert match and match.lastgroup, (
            f"cannot read {expression[at:]!r} in {expression!r}"
        )
        tokens.append((match.lastgroup, match[match.lastgroup]))
        at = match.end()
    return tokens


def _any_of(left: Predicate, right: Predicate) -> Predicate:
    def either(variables: Mapping[str, str]) -> bool:
        return left(variables) or right(variables)

    return either


def _all_of(left: Predicate, right: Predicate) -> Predicate:
    def both(variables: Mapping[str, str]) -> bool:
        return left(variables) and right(variables)

    return both


def _is_set(name: str) -> Predicate:
    def defined(variables: Mapping[str, str]) -> bool:
        return bool(variables.get(name))

    return defined


def _regex_flags(flags: str, expression: str) -> re.RegexFlag:
    chosen = re.RegexFlag(0)
    for flag in flags:
        assert flag in _REGEX_FLAGS, f"{expression!r}: /{flag} is not a flag this reads"
        chosen |= _REGEX_FLAGS[flag]
    return chosen


def _compared(
    name: str, operator: str, operand: tuple[str, str], expression: str
) -> Predicate:
    kind, written = operand
    if operator in ("=~", "!~"):
        assert kind == "regex", f"{expression!r}: {operator} takes a /regex/"
        pattern, _, flags = written[1:].rpartition("/")
        compiled = re.compile(pattern, _regex_flags(flags, expression))

        def matched(variables: Mapping[str, str]) -> bool:
            current = variables.get(name)
            found = current is not None and compiled.search(current) is not None
            return found if operator == "=~" else not found

        return matched
    assert kind in ("string", "var", "null"), f"{expression!r}: {written!r} after =="

    def equal(variables: Mapping[str, str]) -> bool:
        if kind == "string":
            other: str | None = written[1:-1]
        elif kind == "var":
            other = variables.get(written[1:])
        else:
            other = None
        same = variables.get(name) == other
        return same if operator == "==" else not same

    return equal


class _Expression:
    """A GitLab ``rules:if`` expression, as GitLab evaluates one.

    Variables are compared with a string, a regex, ``null`` or one another; a
    bare variable is true when it is set and not empty; ``&&`` binds tighter
    than ``||``; and parentheses group. An undefined variable equals only
    ``null`` and matches no regex. Anything else is refused rather than guessed
    at, so a rule this cannot read fails the test that reads it.
    """

    def __init__(self, text: str) -> None:
        self.text = text
        self.tokens = _tokens(text)
        self.at = 0
        self.predicate = self._either()
        assert self.at == len(self.tokens), f"{text!r} runs on after a whole expression"

    def _peek(self) -> tuple[str, str] | None:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def _take(self) -> tuple[str, str]:
        token = self._peek()
        assert token is not None, f"{self.text!r} ends early"
        self.at += 1
        return token

    def _either(self) -> Predicate:
        left = self._both()
        while self._peek() == ("op", "||"):
            self._take()
            left = _any_of(left, self._both())
        return left

    def _both(self) -> Predicate:
        left = self._term()
        while self._peek() == ("op", "&&"):
            self._take()
            left = _all_of(left, self._term())
        return left

    def _term(self) -> Predicate:
        kind, written = self._take()
        if (kind, written) == ("op", "("):
            inner = self._either()
            assert self._take() == ("op", ")"), f"{self.text!r} leaves a ( open"
            return inner
        assert kind == "var", f"{self.text!r}: {written!r} where a variable belongs"
        following = self._peek()
        if following is None or following[1] not in _COMPARISONS:
            return _is_set(written[1:])
        _, operator = self._take()
        return _compared(written[1:], operator, self._take(), self.text)


@functools.cache
def predicate(expression: str) -> Predicate:
    """The ``rules:if`` ``expression`` as a test over pipeline variables."""
    return _Expression(expression).predicate
