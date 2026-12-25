# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Regular expressions that a configuration profile stores.

A profile carries patterns that are compiled when a document is processed: a
class's or a policy class's ``x-aws-idp-document-name-regex`` and
``x-aws-idp-document-page-content-regex``, the same key on each entry of a
class's ``x-aws-idp-page-types``, and the legacy spellings of both. This module
holds the two halves of how they are handled.

* **When a profile is saved**, :func:`pattern_refusals` reads every pattern the
  write carries and names each one that is longer than
  :data:`MAX_PATTERN_LENGTH` characters or that does not compile, except a
  pattern the profile already stores. The configuration manager refuses such a
  write. A pattern already stored is not refused because the web UI and most
  writers resend whole lists (every policy class, every class), so refusing it
  would refuse every edit to that profile until the pattern was rewritten.
* **When a pattern is compiled**, :func:`compile_stored_pattern` returns ``None``
  and logs an error for a pattern that does not compile, so one bad pattern
  leaves only its own rule without a pattern. A profile stored before the save
  check existed, or written by a route that does not run it (the deployment's
  ``CustomConfigPath`` load, an extension's preset), must still load and its
  documents must still process.

``re.compile`` raises more than ``re.error``: a repetition count above the
engine's limit raises ``OverflowError``, and deeply nested groups raise
``RecursionError``. :data:`COMPILE_ERRORS` is every type it is known to raise
for a bad pattern, and both halves catch all of them.

The module itself imports only the standard library.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterator, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: The longest pattern a save accepts. A document name or page-content pattern
#: is a short expression, and this bound keeps a save from storing one that is
#: not. It bounds the pattern's size, not the time it takes to match: a short
#: pattern can still be slow on some text. It is checked when a profile is
#: saved, not when a stored pattern is compiled, so a longer pattern already
#: stored keeps working.
MAX_PATTERN_LENGTH = 1000

#: What ``re.compile`` raises for a pattern it cannot compile.
COMPILE_ERRORS: Tuple[type[BaseException], ...] = (
    re.error,
    OverflowError,
    RecursionError,
    MemoryError,
    ValueError,
    TypeError,
)

#: Keys whose value is a pattern, as the current schema spells them. Any other
#: value than a string or null under one of these is refused on save.
SCHEMA_PATTERN_KEYS = frozenset(
    {
        "x-aws-idp-document-name-regex",
        "x-aws-idp-document-page-content-regex",
    }
)

#: Older spellings still read at run time. These names are not reserved, so a
#: value under one of them is checked only when it is a string.
LEGACY_PATTERN_KEYS = frozenset(
    {
        "document_name_regex",
        "document_page_content_regex",
        "documentNamePattern",
        "pageContentPattern",
        # Read on a policy class that does not set the current page-content
        # key (see LEGACY_X_AWS_IDP_PAGE_CONTENT_REGEX in schema_constants).
        "x-aws-idp-page-content-regex",
    }
)

_LABEL_KEYS = (
    "x-aws-idp-policy-type",
    "x-aws-idp-rule-type",
    "x-aws-idp-document-type",
    "name",
    "$id",
)


def pattern_problem(
    pattern: Any, flags: int = 0, *, check_length: bool = True
) -> Optional[str]:
    """Why ``pattern`` cannot be saved, or ``None`` when it can.

    An empty string is accepted: it means no pattern, as it does at run time.
    ``check_length=False`` checks only that it compiles, for a writer that is
    not a person editing the profile (see :func:`drop_invalid_patterns`).
    """
    if not isinstance(pattern, str):
        return f"must be a string, not {type(pattern).__name__}"
    if check_length and len(pattern) > MAX_PATTERN_LENGTH:
        return (
            f"is {len(pattern)} characters long; the limit is "
            f"{MAX_PATTERN_LENGTH} characters"
        )
    try:
        re.compile(pattern, flags)
    except COMPILE_ERRORS as e:
        return f"is not a valid regular expression ({type(e).__name__}: {e})"
    return None


def compile_stored_pattern(
    pattern: Any, flags: int = 0, *, owner: str = "", key: str = "pattern"
) -> Optional[re.Pattern[str]]:
    """Compile a stored pattern, or log an error and return ``None``.

    ``None`` for an empty or missing pattern too. ``owner`` and ``key`` name the
    pattern in the log line; the pattern itself is not logged in full, since a
    stored pattern may be long.
    """
    if not pattern:
        return None
    try:
        return re.compile(pattern, flags)
    except COMPILE_ERRORS as e:
        shown = pattern[:80] if isinstance(pattern, str) else type(pattern).__name__
        logger.error(
            "Ignoring %s on %s: it does not compile (%s: %s); pattern starts %r",
            key,
            owner or "a configuration entry",
            type(e).__name__,
            e,
            shown,
        )
        return None


def _label(node: dict[str, Any]) -> Optional[str]:
    for key in _LABEL_KEYS:
        value = node.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _walk(
    node: Any,
    path: str,
    label: Optional[str],
    scope: Tuple[str, ...] = (),
    in_list: bool = False,
    unnamed: bool = False,
) -> Iterator[Tuple[str, Any]]:
    """Every pattern value in ``node``, with where it is, empty ones excluded.

    Each value comes with its owner: the top-level key and the chain of entry
    names down to it (``("classes", "Invoice", "Summary")``), plus its key.
    Naming the entry rather than its position means inserting or reordering
    named entries does not change the owner. A list entry with no name has no
    such identity, so a pattern under one is owned by its path instead, which
    does change when an earlier entry is removed.
    """
    if isinstance(node, dict):
        own = _label(node)
        if own:
            scope = scope + (own,)
        elif in_list:
            unnamed = True
        label = own or label
        for key, value in node.items():
            child = f"{path}.{key}" if path else str(key)
            child_scope = scope if scope else (str(key),)
            is_schema_key = key in SCHEMA_PATTERN_KEYS
            if is_schema_key or (key in LEGACY_PATTERN_KEYS and isinstance(value, str)):
                if value is not None and value != "":
                    where = f"{child} (on '{label}')" if label else child
                    owner = (child,) if unnamed or not scope else scope
                    yield where, ((owner, key), value)
                continue
            yield from _walk(value, child, label, child_scope, False, unnamed)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _walk(value, f"{path}[{index}]", label, scope, True, unnamed)


def stored_pattern_values(*configs: Any) -> List[Any]:
    """Every pattern the given configurations hold, each with the entry and
    key that hold it."""
    return [entry for config in configs for _, entry in _walk(config, "", None)]


def pattern_refusals(
    config: Any, already_stored: Sequence[Any] = (), *, check_length: bool = True
) -> List[str]:
    """One message per pattern in ``config`` that a save must refuse.

    ``config`` is what a write carries: a whole profile or the part of one it
    changes. Every dictionary in it is read, so a pattern is found wherever the
    schema puts it. A pattern that ``already_stored`` (see
    :func:`stored_pattern_values`) holds on the same entry (the same class,
    policy class or page type name) under the same key is not refused: the
    write only carries it forward. The same value on another entry is refused.
    """
    refusals = []
    for where, entry in _walk(config, "", None):
        problem = pattern_problem(entry[1], check_length=check_length)
        if problem and entry not in already_stored:
            refusals.append(f"{where} {problem}")
    return refusals


def drop_invalid_patterns(node: Any, path: str = "") -> List[str]:
    """Remove, in place, every pattern in ``node`` a save would refuse.

    For a writer whose content a model produced (classes discovery), where
    losing one setting is better than losing the whole write. Only a pattern
    that does not compile is removed: one that is merely longer than
    :data:`MAX_PATTERN_LENGTH` still works, and the raw writers' save checks
    only compiling (``check_length=False``). Returns one message per pattern
    removed, naming where it was and why.
    """
    dropped: List[str] = []
    if isinstance(node, dict):
        for key in list(node):
            value = node[key]
            child = f"{path}.{key}" if path else str(key)
            is_schema_key = key in SCHEMA_PATTERN_KEYS
            if is_schema_key or (key in LEGACY_PATTERN_KEYS and isinstance(value, str)):
                if value is None or value == "":
                    continue
                problem = pattern_problem(value, check_length=False)
                if problem:
                    del node[key]
                    dropped.append(f"{child}: the pattern {problem}")
                continue
            dropped.extend(drop_invalid_patterns(value, child))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            dropped.extend(drop_invalid_patterns(value, f"{path}[{index}]"))
    return dropped
