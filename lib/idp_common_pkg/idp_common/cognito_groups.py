# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Read the ``cognito:groups`` claim into a list of group names.

Cognito puts the caller's groups in the ID token as a JSON array, but the
transport in front of a Lambda does not always deliver that array intact:

* A Python caller that decoded the token itself, or the retired AppSync shape,
  hands over a **list**.
* The API Gateway **REST API** Cognito authorizer joins the groups with commas:
  ``"Admin,Reviewer"``.
* The API Gateway **HTTP API** JWT authorizer flattens the array into one
  bracketed, space-separated string: ``"[Admin]"``, ``"[Admin Reviewer]"``, and
  ``"[]"`` for no groups.

It also accepts a JSON-encoded list, ``'["Admin","Reviewer"]'``. None of the
transports in front of this solution is known to send that form; it is read so
that a value which is unambiguously a list of names is not refused.

:func:`groups_from_claim` accepts all of them and is the one parser every reader of
the claim uses: :mod:`idp_common.api_adapter` (the REST dispatcher's event
adapter), :mod:`idp_common.document_scope` (the shared document and caller checks,
which extensions behind either API call directly), and every resolver, Lambda and
extension backend that reads the claim itself, so none of them can disagree about
who a caller is. A function that carries no ``idp_common`` imports a
byte-identical copy of this file instead, so it must stay standard-library only;
``scripts/tests/test_cognito_groups_vendored.py`` fails if a copy drifts, if a
function that needs one lacks it, or if a reader parses the claim by hand.

The parse is deliberately literal, because every group it returns is matched
exactly and case-sensitively against the names that grant access:

* Only well-formed bracket syntax is unwrapped: one opening bracket first, one
  closing bracket last, and no bracket in between. A string that starts with
  ``[`` or ends with ``]`` without being well formed yields **no groups**.
* Names are never rewritten. Nothing is case-folded, Unicode-normalized or
  stripped of quotes. Only a space separates names in the bracketed form (and a
  comma, space or newline in the REST form), and only ASCII whitespace is
  trimmed, so a tab or a bare carriage return between two names, a look-alike
  character or a non-breaking space stays part of the name and matches nothing.
* A value of an unexpected type yields no groups.

Cognito group names cannot contain whitespace, so splitting on a space never
divides a real name. They can contain commas, brackets and quotes, which the two
string encodings above cannot always represent unambiguously:

* The REST authorizer's comma-joined string divides a name containing a comma,
  so a group named ``Admin,Reviewer`` reads as the groups ``Admin`` and
  ``Reviewer``, and grants what both grant. A REST string whose first name starts with ``[`` and last name ends with
  ``]`` reads as the bracketed form (``[Admin]`` as one group reads as
  ``Admin``), and one with only one of the two yields no groups at all, by the
  rule that a bracket which is not well formed is never unwrapped.
* The HTTP API string for a name that starts with ``[`` or ends with ``]`` is
  not well formed and yields nothing, and for a name that starts with a double
  quote it can read as the JSON-encoded list form.

Only an administrator can create a group, and a group name must not contain a
comma, whitespace, a square bracket or a double quote (``docs/rbac.md``, "Group
names"). Keep group names to letters, digits, hyphens and underscores.
"""

from __future__ import annotations

import json
import re
from typing import Any, List, Optional

# Only ASCII whitespace surrounds a claim value; a Unicode space is part of a name.
_ASCII_WHITESPACE = " \t\r\n"

# The REST API Cognito authorizer's separators. A carriage return is not one: a
# CRLF still separates, because each name is trimmed of ASCII whitespace after the
# split, but a bare "\r" between two names leaves them one name that matches
# nothing, as the parser this replaced did.
_REST_SEPARATORS = re.compile(r"[,\n ]+")

# The HTTP API JWT authorizer's separator.
_HTTP_API_SEPARATOR = re.compile(r" +")


def groups_from_claim(value: Any) -> List[str]:
    """The group names in a ``cognito:groups`` claim value.

    =================================  ==========================
    Value                              Result
    =================================  ==========================
    ``None``, ``""``, ``"[]"``         ``[]``
    ``["Admin", "Reviewer"]``          ``["Admin", "Reviewer"]``
    ``"Admin"``                        ``["Admin"]``
    ``"Admin,Reviewer"`` (REST API)    ``["Admin", "Reviewer"]``
    ``"[Admin Reviewer]"`` (HTTP API)  ``["Admin", "Reviewer"]``
    ``'["Admin","Reviewer"]'`` (JSON)  ``["Admin", "Reviewer"]``
    ``"[Admin"``, ``"[A][B]"``         ``[]``
    =================================  ==========================
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(group) for group in value]
    if not isinstance(value, str):
        return []
    text = value.strip(_ASCII_WHITESPACE)
    if not text:
        return []
    if text.startswith("[") or text.endswith("]"):
        return _bracketed_groups(text)
    names = (group.strip(_ASCII_WHITESPACE) for group in _REST_SEPARATORS.split(text))
    return [name for name in names if name]


def is_unreadable_claim(value: Any) -> bool:
    """Whether ``value`` states something but :func:`groups_from_claim` reads nothing.

    True for a value of an unexpected type and for a non-empty string that is not
    well formed (``"[Admin"``, ``"[A][B]"``); false for every value that names
    groups and for the empty forms (``None``, ``""``, ``[]``, ``"[]"``, ``"[ ]"``).
    A caller that compares an asserted claim with a verified one uses it to refuse
    the claim rather than read it as asserting no groups.
    """
    if groups_from_claim(value):
        return False
    if value is None or isinstance(value, (list, tuple)):
        return False
    if not isinstance(value, str):
        return True
    text = value.strip(_ASCII_WHITESPACE)
    return text != "" and not (
        text.startswith("[")
        and text.endswith("]")
        and not text[1:-1].strip(_ASCII_WHITESPACE)
    )


def _bracketed_groups(text: str) -> List[str]:
    """The groups in an HTTP API bracketed string, or ``[]`` if it is malformed."""
    inner = text[1:-1]
    well_formed = (
        text.startswith("[")
        and text.endswith("]")
        and "[" not in inner
        and "]" not in inner
    )
    if not well_formed:
        return []
    inner = inner.strip(_ASCII_WHITESPACE)
    if not inner:
        return []
    json_groups = _json_string_list(text)
    if json_groups is not None:
        return json_groups
    return [group for group in _HTTP_API_SEPARATOR.split(inner) if group]


def _json_string_list(text: str) -> Optional[List[str]]:
    """``text`` read as a JSON array of names, or ``None`` if it is not one.

    A backslash is refused outright: a JSON escape decodes to text the claim does
    not literally contain (``"\\u0041dmin"`` is ``Admin``).
    """
    if not text[1:].lstrip(_ASCII_WHITESPACE).startswith('"') or "\\" in text:
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    if not isinstance(parsed, list) or not all(
        isinstance(group, str) and group for group in parsed
    ):
        return None
    return list(parsed)
