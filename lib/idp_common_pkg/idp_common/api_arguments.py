# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Validation of caller-supplied API arguments: page tokens and enumerated values.

Every refusal here is a plain :class:`ValueError`, which both mappings at the API
boundary turn into HTTP **400** with ``errorType: "BadRequest"`` and the message
intact: the dispatcher (``nested/api-resolvers/src/lambda/http_api_dispatcher``),
which recognises a resolver's error by its class *name* across the invoke boundary
and so maps ``ValueError`` but not a subclass of it, and
:func:`idp_common.api_adapter.api_resolver`. A token or value the caller made up
therefore costs them a 400, rather than reaching DynamoDB or S3 and coming back as a
500 that reads like a server fault.

Page tokens
-----------
A list operation hands the caller a ``nextToken`` and later receives it back. What
it receives is the caller's input, so it is decoded and checked before it reaches
the service call it parameterises:

* :func:`encode_page_token` / :func:`decode_page_token` carry a DynamoDB
  ``LastEvaluatedKey``. Decoding requires exactly the key attributes of the table
  or index being queried, and that the attributes the listing is pinned to — the
  caller's own partition — hold the values this listing queries. A token naming
  another partition, or naming attributes the index does not have, is refused
  before ``Query`` sees it. DynamoDB would refuse most of these too, but as a
  ``ValidationException``, which reaches the caller as a 500.
* :func:`encode_opaque_token` / :func:`decode_opaque_token` wrap a token another
  service issued (an S3 continuation token) together with the listing it belongs
  to, so a token from one listing is refused on another and a hand-written one is
  refused outright.

The tokens are encoded, not signed: they bound what a caller can *ask for* to
positions within the listing they are already entitled to read, which is what the
query's own key condition enforces too. They do not stop a caller from moving
their own cursor within that listing. A listing that filters its page after the
read, so that a position can name an item the caller was not shown, seals its
token with :mod:`idp_common.page_tokens` instead.

:func:`validate_start_key` applies the same check to a key that has already been
decoded by a module with its own token format.
"""

from __future__ import annotations

import base64
import binascii
import json
from decimal import Decimal
from typing import Any, Collection, Dict, Mapping, Optional

_TOKEN_VERSION = 1
#: Longest token accepted. A DynamoDB key is at most 2 KB of attribute values
#: (hash plus range, for a table and an index), and base64 adds a third.
MAX_PAGE_TOKEN_LENGTH = 8192

PAGE_CURSOR_REFUSAL = "BAD_CURSOR: nextToken is not valid for this listing"


def _b64encode(payload: Dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(token: Any) -> Dict[str, Any]:
    if not isinstance(token, str) or not token or len(token) > MAX_PAGE_TOKEN_LENGTH:
        raise ValueError(PAGE_CURSOR_REFUSAL)
    try:
        padded = token + "=" * (-len(token) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except (binascii.Error, ValueError, UnicodeError, RecursionError):
        raise ValueError(PAGE_CURSOR_REFUSAL) from None
    if not isinstance(payload, dict) or payload.get("v") != _TOKEN_VERSION:
        raise ValueError(PAGE_CURSOR_REFUSAL)
    return payload


def _encode_key_value(value: Any) -> Any:
    """A key attribute value as JSON: strings as is, numbers tagged."""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, Decimal)) and not isinstance(value, bool):
        return {"N": str(value)}
    raise TypeError(f"unsupported key attribute type {type(value).__name__}")


def _decode_key_value(value: Any) -> Any:
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and set(value) == {"N"} and isinstance(value["N"], str):
        try:
            number = Decimal(value["N"])
        except ArithmeticError:
            raise ValueError(PAGE_CURSOR_REFUSAL) from None
        if number.is_finite():
            return number
    raise ValueError(PAGE_CURSOR_REFUSAL)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, Decimal)) and not isinstance(value, bool)


def validate_start_key(
    key: Any,
    *,
    attributes: Collection[str],
    pinned: Optional[Mapping[str, Any]] = None,
    numeric: Collection[str] = (),
) -> Dict[str, Any]:
    """Return ``key`` if it can be this listing's ``ExclusiveStartKey``; else refuse.

    ``attributes`` is the exact set of key attributes a ``LastEvaluatedKey`` of the
    queried table or index carries (the table's key, plus the index's key for an
    index query). Each must hold the type the key schema declares: a number for an
    attribute named in ``numeric`` (a key attribute of type ``N``), a string for
    every other. ``pinned`` maps the attributes the listing's key condition fixes to
    the values it fixes them to.
    """
    expected = set(attributes)
    if not expected:
        raise ValueError("validate_start_key needs the key attributes")
    numbers = set(numeric)
    if not numbers <= expected:
        raise ValueError(
            "validate_start_key: numeric names an attribute not in the key"
        )
    if not isinstance(key, dict) or set(key) != expected:
        raise ValueError(PAGE_CURSOR_REFUSAL)
    for name, value in key.items():
        if not (_is_number(value) if name in numbers else isinstance(value, str)):
            raise ValueError(PAGE_CURSOR_REFUSAL)
    for name, value in (pinned or {}).items():
        if key.get(name) != value:
            raise ValueError(PAGE_CURSOR_REFUSAL)
    return key


def encode_page_token(last_evaluated_key: Optional[Mapping[str, Any]]) -> Optional[str]:
    """An opaque ``nextToken`` for a DynamoDB ``LastEvaluatedKey`` (``None`` for none)."""
    if not last_evaluated_key:
        return None
    return _b64encode(
        {
            "v": _TOKEN_VERSION,
            "k": {n: _encode_key_value(v) for n, v in last_evaluated_key.items()},
        }
    )


def decode_page_token(
    token: Any,
    *,
    attributes: Collection[str],
    pinned: Optional[Mapping[str, Any]] = None,
    numeric: Collection[str] = (),
) -> Dict[str, Any]:
    """The ``ExclusiveStartKey`` a token from :func:`encode_page_token` names.

    Refuses, with ``ValueError``, a token that does not decode, whose key is not
    exactly ``attributes`` with the declared types, or that does not hold the
    ``pinned`` values; see :func:`validate_start_key`.
    """
    payload = _b64decode(token)
    raw = payload.get("k")
    if not isinstance(raw, dict):
        raise ValueError(PAGE_CURSOR_REFUSAL)
    key = {name: _decode_key_value(value) for name, value in raw.items()}
    return validate_start_key(
        key, attributes=attributes, pinned=pinned, numeric=numeric
    )


def encode_opaque_token(token: Optional[str], *, listing: str) -> Optional[str]:
    """Wrap another service's continuation token with the listing it belongs to."""
    if not token:
        return None
    return _b64encode({"v": _TOKEN_VERSION, "c": token, "l": listing})


def decode_opaque_token(token: Any, *, listing: str) -> str:
    """The continuation token :func:`encode_opaque_token` wrapped for ``listing``."""
    payload = _b64decode(token)
    inner = payload.get("c")
    if payload.get("l") != listing or not isinstance(inner, str) or not inner:
        raise ValueError(PAGE_CURSOR_REFUSAL)
    return inner


def require_choice(name: str, value: Any, allowed: Collection[str]) -> str:
    """Return ``value`` if it is one of ``allowed``; else refuse with ``ValueError``.

    For an argument the schema declares as a ``String`` but the operation treats as
    an enumeration, so the central schema validation cannot check it.
    """
    if not isinstance(value, str) or value not in allowed:
        choices = ", ".join(sorted(allowed))
        raise ValueError(f"{name} must be one of: {choices}")
    return value
