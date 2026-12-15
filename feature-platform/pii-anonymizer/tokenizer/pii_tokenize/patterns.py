# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Regex patterns: the built-in set, custom patterns, and the checks they pass.

Every pattern runs through the third-party ``regex`` module rather than ``re``,
because ``regex`` accepts a ``timeout`` on each call. A pattern that backtracks
catastrophically therefore raises :class:`PatternTimeout` instead of holding the
Lambda until it is killed.

A custom pattern may name a group ``value``; when it does, only that group is
tokenized, so a pattern can anchor on a label (``Member ID: ...``) without the
label itself being replaced.

Validation (:func:`validate_custom_pattern`), run when the hook loads its settings for
each document, refuses a pattern that does
not compile, matches the empty string, nests a quantifier inside a quantified
group, or exceeds a time budget on adversarial input. The static check is a
heuristic and the empirical one cannot prove a pattern safe, which is why the run
time budget still applies to every pattern on every page.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Iterator, List, Mapping, Optional

import regex

#: Seconds one pattern may spend on one page's text before the page fails.
RUN_TIMEOUT_SECONDS = 2.0
#: Seconds one pattern may spend on one adversarial probe when it is saved.
VALIDATION_TIMEOUT_SECONDS = 0.25
MAX_PATTERN_LENGTH = 500

_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?"
    r"|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
_DATE = (
    r"(?:\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}"
    r"|\d{4}-\d{2}-\d{2}"
    rf"|{_MONTH}\.?\s+\d{{1,2}},?\s+\d{{4}}"
    rf"|\d{{1,2}}\s+{_MONTH}\.?,?\s+\d{{4}})"
)


class PatternError(ValueError):
    """A custom pattern was refused when the hook loaded its settings."""


class PatternTimeout(RuntimeError):
    """A pattern exceeded its run-time budget on a page."""


@dataclass(frozen=True)
class Pattern:
    name: str
    entity_type: str
    compiled: Any
    builtin: bool = False
    #: Optional post-match check on the matched value (for example Luhn).
    check: Optional[str] = None

    def finditer(self, text: str) -> Iterator[tuple[int, int, str]]:
        """Yield ``(start, end, value)`` for each match, honouring a ``value`` group."""
        try:
            for match in self.compiled.finditer(text, timeout=RUN_TIMEOUT_SECONDS):
                if "value" in self.compiled.groupindex and match.group("value"):
                    start, end = match.span("value")
                else:
                    start, end = match.span()
                if end <= start:
                    continue
                value = text[start:end]
                if self.check == "luhn" and not _luhn_ok(value):
                    continue
                yield start, end, value
        except TimeoutError as exc:
            raise PatternTimeout(
                f"regex pattern {self.name!r} exceeded {RUN_TIMEOUT_SECONDS}s"
            ) from exc


def _luhn_ok(value: str) -> bool:
    digits = [int(ch) for ch in value if ch.isdigit()]
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for index, digit in enumerate(reversed(digits)):
        if index % 2:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _builtin(name: str, entity_type: str, pattern: str, **kwargs: Any) -> Pattern:
    return Pattern(
        name=name,
        entity_type=entity_type,
        compiled=regex.compile(pattern, regex.IGNORECASE | regex.VERSION1),
        builtin=True,
        **kwargs,
    )


#: The built-in patterns, by name. ``dob_labelled`` is what keeps dates of birth
#: tokenized while ``DATE_TIME`` (statement and transaction dates) is off.
BUILTIN_PATTERNS: Mapping[str, Pattern] = {
    p.name: p
    for p in (
        _builtin("email", "EMAIL", r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"),
        _builtin(
            "us_phone",
            "PHONE",
            r"(?<![\d\w])(?:\+?1[\s.\-]?)?\(?\d{3}\)?[\s.\-]?\d{3}[\s.\-]?\d{4}(?!\d)",
        ),
        _builtin("us_ssn", "SSN", r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)"),
        _builtin(
            "card_number",
            "CREDIT_DEBIT_NUMBER",
            r"(?<!\d)\d(?:[ \-]?\d){12,18}(?!\d)",
            check="luhn",
        ),
        _builtin(
            "dob_labelled",
            "DATE_OF_BIRTH",
            r"\b(?:d\.?\s?o\.?\s?b\.?|date\s+of\s+birth|birth\s*date|born(?:\s+on)?)"
            rf"\s*[:\-]?\s*(?P<value>{_DATE})",
        ),
    )
}

_NESTED_QUANTIFIER = regex.compile(
    r"\((?:[^()\\]|\\.)*(?:[*+]|\{\d*,\d*\})(?:[^()\\]|\\.)*\)\s*(?:[*+]|\{\d*,\d*\})"
)

_ADVERSARIAL_PROBES = (
    "a" * 5000 + "!",
    "1" * 5000 + "x",
    " " * 5000 + "x",
    "ab" * 2500 + "!",
    "a1-" * 1700 + "!",
)


def validate_custom_pattern(spec: Mapping[str, Any]) -> Pattern:
    """Validate one custom pattern ``{name, pattern, entityType}`` and compile it.

    Raises :class:`PatternError` naming what is wrong.
    """
    name = str(spec.get("name") or "").strip()
    source = spec.get("pattern")
    entity_type = str(spec.get("entityType") or "CUSTOM").strip().upper()
    if not name:
        raise PatternError("a custom pattern needs a name")
    if not isinstance(source, str) or not source:
        raise PatternError(f"custom pattern {name!r} has no pattern text")
    if len(source) > MAX_PATTERN_LENGTH:
        raise PatternError(
            f"custom pattern {name!r} is longer than {MAX_PATTERN_LENGTH} characters"
        )
    if not regex.fullmatch(r"[A-Z][A-Z0-9_]{0,39}", entity_type):
        raise PatternError(
            f"custom pattern {name!r}: entityType must be upper-case letters, digits "
            f"and underscores, starting with a letter"
        )
    try:
        compiled = regex.compile(source, regex.VERSION1)
    except regex.error as exc:
        raise PatternError(f"custom pattern {name!r} does not compile: {exc}") from exc
    if compiled.fullmatch("") is not None:
        raise PatternError(f"custom pattern {name!r} matches the empty string")
    if _NESTED_QUANTIFIER.search(source):
        raise PatternError(
            f"custom pattern {name!r} nests a quantifier inside a quantified group, "
            f"which can backtrack catastrophically; rewrite it without the nesting"
        )
    for probe in _ADVERSARIAL_PROBES:
        try:
            for _ in compiled.finditer(probe, timeout=VALIDATION_TIMEOUT_SECONDS):
                pass
        except TimeoutError as exc:
            raise PatternError(
                f"custom pattern {name!r} took longer than "
                f"{VALIDATION_TIMEOUT_SECONDS}s on a {len(probe)}-character probe"
            ) from exc
    return Pattern(name=name, entity_type=entity_type, compiled=compiled)


def select_patterns(
    builtin_names: Optional[Iterable[str]],
    custom_specs: Iterable[Mapping[str, Any]] = (),
) -> List[Pattern]:
    """The patterns a run uses: the named built-ins (all when ``None``) plus customs."""
    names = list(BUILTIN_PATTERNS) if builtin_names is None else list(builtin_names)
    unknown = [n for n in names if n not in BUILTIN_PATTERNS]
    if unknown:
        raise PatternError(f"unknown built-in patterns: {unknown}")
    selected = [BUILTIN_PATTERNS[n] for n in names]
    selected.extend(validate_custom_pattern(spec) for spec in custom_specs)
    return selected
