# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The key that decides whether two spellings are the same value.

One token per value per upload: ``Alex``, ``ALEX`` and ``alex`` share a token, and so
do whitespace and punctuation variants such as ``Jane  Smith``, ``JANE SMITH`` and
``Jane-Smith``. Treating a hyphen as a space also merges hyphenated surnames that are
genuinely different from their spaced form; that trade is accepted by the feature's
specification.

For a value that is mostly digits (phone, account and card numbers, identifiers),
separators carry no meaning, so they are dropped entirely: ``555-0100`` and
``555 0100`` and ``5550100`` share a key.
"""

from __future__ import annotations

import unicodedata

import regex

_SEPARATORS = regex.compile(r"[^\p{L}\p{N}]+")


def normalize_value(value: str) -> str:
    """Return the comparison key for ``value``; empty for a value with no content."""
    folded = unicodedata.normalize("NFKC", value).casefold()
    spaced = _SEPARATORS.sub(" ", folded).strip()
    if not spaced:
        return ""
    compact = spaced.replace(" ", "")
    digits = sum(ch.isdigit() for ch in compact)
    if digits * 2 >= len(compact):
        return compact
    return spaced
