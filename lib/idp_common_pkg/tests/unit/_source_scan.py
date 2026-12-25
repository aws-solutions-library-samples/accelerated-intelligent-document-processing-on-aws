# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A text check that lets a source scan skip files that cannot match.

Several tests here parse every tracked Python file to find a few names, although
almost no file contains one. Parsing is what costs the time, so these scans first
ask :func:`may_name` whether the file's text could hold the name, and parse only
the files where it could.

The check is sound for **identifiers** only: a ``Name``, the ``attr`` of an
``Attribute``, a keyword argument, a parameter, a ``def`` or ``class`` name, or an
imported name. Python cannot assemble an identifier from pieces, escape it, or
split it across lines, so the parsed name always appears in the text. The one
difference is that Python reads identifiers through NFKC normalisation, so a
fullwidth ``ｒegional_default`` parses as ``regional_default``; a non-ASCII file is
normalised before the check for that reason.

It is **not** sound for the value of a string constant. ``"context_" "manager"``
and ``"context\\x5fmanager"`` both parse to ``"context_manager"``, and neither
contains that text. A scan that reads string values must keep parsing every file.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable


def may_name(text: str, names: Iterable[str]) -> bool:
    """Whether ``text`` could contain an identifier spelled as one of ``names``.

    ``False`` means no identifier in the parsed ``text`` is one of ``names``, so the
    caller may skip parsing it. ``True`` means only that the text contains one of the
    names somewhere, possibly in a comment or a string.
    """
    if not text.isascii():
        text = unicodedata.normalize("NFKC", text)
    return any(name in text for name in names)
