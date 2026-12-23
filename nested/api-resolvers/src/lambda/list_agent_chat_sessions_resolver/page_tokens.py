# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Sealed page tokens for API listings.

A listing that pages returns a ``nextToken`` the caller sends back for the next
page. The token carries a store position (a sort key, or a DynamoDB start key),
and a store position can name an item the caller was never shown: scope is
applied after the read, so the last item read is not always the last one
returned. This module seals the position so the caller learns nothing about it
and cannot forge, alter or replay it:

* :func:`seal` encrypts the position with KMS under the stack's customer-managed
  key (``PAGE_TOKEN_KMS_KEY_ARN``). The encryption context binds the token to its
  purpose, the operation, the verified caller and the arguments that select the
  listing. The caller and the listing are hashed, because CloudTrail records the
  context in clear.
* :func:`unseal` opens a token for the same operation, caller and listing, or
  refuses it with :class:`PageTokenRefused`. A token is valid for
  :data:`TOKEN_TTL_SECONDS`.
* A server fault (no key configured, KMS unavailable, a position too large to
  seal) raises :class:`PageTokenUnavailable`, which the API turns into a 500.

The plaintext is padded to a multiple of :data:`_PAD_TO` bytes, so the token
length does not reveal the length of the position.

This module uses only the standard library plus a lazily imported ``boto3`` and
``botocore``, and imports nothing from ``idp_common``: it is vendored byte for
byte into the resolvers that have no ``idp_common`` layer (the two document-list
resolvers and the chat-session list).
``list_documents_gsi_resolver/test_page_tokens_vendored.py`` fails when a copy
drifts from this file.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import struct
import threading
import time
from typing import Any, Dict, Mapping, Optional

logger = logging.getLogger(__name__)

SEALED_PREFIX = "pt1."
MAX_TOKEN_LENGTH = 4096
TOKEN_TTL_SECONDS = 3600
CLOCK_SKEW_SECONDS = 60
KEY_ARN_ENV = "PAGE_TOKEN_KMS_KEY_ARN"
CONTEXT_PURPOSE = "idp-page-token"

_PAYLOAD_VERSION = 1
_PAD_TO = 256
_MAX_PLAINTEXT_BYTES = 2560
_FINGERPRINT_HEX = 12
#: The most ciphertext a token of MAX_TOKEN_LENGTH characters can carry.
_MAX_CIPHERTEXT_BYTES = (
    (MAX_TOKEN_LENGTH - len(SEALED_PREFIX) - _FINGERPRINT_HEX - 1) * 3 // 4
)

_FINGERPRINT_RE = re.compile(r"^[0-9a-f]{%d}$" % _FINGERPRINT_HEX)
_BODY_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_ALTERED_CODES = frozenset({"InvalidCiphertextException", "IncorrectKeyException"})
_MALFORMED_CODES = frozenset({"ValidationException"})

_CLIENTS: Dict[str, Any] = {}
_CLIENTS_LOCK = threading.Lock()


class PageTokenRefused(Exception):
    """A token that cannot be used: the caller sent a bad argument.

    ``reason`` is one of ``malformed``, ``wrong_operation``, ``wrong_caller``,
    ``wrong_listing``, ``altered``, ``expired`` or ``unreadable``. The message
    never contains the token.
    """

    def __init__(self, reason: str):
        super().__init__(f"page token refused: {reason}")
        self.reason = reason


class PageTokenUnavailable(Exception):
    """A server fault while sealing or opening a token (never the caller's fault)."""


def principal_from_claims(claims: Optional[Mapping[str, Any]]) -> str:
    """The verified caller a token is bound to, from the JWT claims.

    The sub when there is one, else the Cognito username, else the email. Values
    are stripped and never change case. An empty string means no identity.
    """
    if not claims:
        return ""
    for prefix, name in (
        ("sub", "sub"),
        ("user", "cognito:username"),
        ("email", "email"),
    ):
        value = str(claims.get(name) or "").strip()
        if value:
            return f"{prefix}:{value}"
    return ""


def clear_client_cache() -> None:
    """Forget the cached KMS clients (tests that switch regions or mocks)."""
    with _CLIENTS_LOCK:
        _CLIENTS.clear()


def _client() -> Any:
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or ""
    with _CLIENTS_LOCK:
        client = _CLIENTS.get(region)
        if client is None:
            import boto3
            from botocore.config import Config

            config = Config(
                retries={"max_attempts": 3, "mode": "standard"},
                connect_timeout=3,
                read_timeout=5,
            )
            kwargs: Dict[str, Any] = {"config": config}
            if region:
                kwargs["region_name"] = region
            client = boto3.client("kms", **kwargs)
            _CLIENTS[region] = client
        return client


def _hash(tag: bytes, value: str) -> str:
    return hashlib.sha256(tag + b"\x00" + value.encode("utf-8")).hexdigest()


def _canonical(listing: Optional[Mapping[str, Any]]) -> str:
    return json.dumps(
        dict(listing or {}), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def _parts(operation: str, principal: str, listing: Optional[Mapping[str, Any]]):
    # The clear fingerprint is an unauthenticated discriminator: 16 bits each of the
    # operation, principal and listing hashes, so a refusal can name its reason
    # without a KMS call. It lets a holder of two tokens tell whether they share a
    # listing or a caller, and nothing else; the encryption context is what
    # authorises.
    canonical = _canonical(listing)
    principal_hash = _hash(b"principal", principal)
    listing_hash = _hash(b"listing", canonical)
    context = {
        "purpose": CONTEXT_PURPOSE,
        "operation": operation,
        "principal": principal_hash,
        "listing": listing_hash,
    }
    fingerprint = _hash(b"op", operation)[:4] + principal_hash[:4] + listing_hash[:4]
    return context, fingerprint


def _error_code(exc: Exception) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, Mapping):
        return str((response.get("Error") or {}).get("Code") or "")
    return type(exc).__name__


def _aws_errors() -> tuple:
    from botocore.exceptions import BotoCoreError, ClientError

    return ClientError, BotoCoreError


def _key_arn(key_arn: Optional[str], operation: str) -> str:
    arn = key_arn if key_arn is not None else os.environ.get(KEY_ARN_ENV, "")
    if not arn:
        logger.error("event=page_token_key_missing operation=%s", operation)
        raise PageTokenUnavailable("no page token key is configured")
    return arn


def _too_large(operation: str, size: int) -> PageTokenUnavailable:
    logger.error("event=page_token_too_large operation=%s bytes=%d", operation, size)
    return PageTokenUnavailable("the page position is too large to seal")


def seal(
    position: Mapping[str, Any],
    *,
    operation: str,
    principal: str,
    listing: Optional[Mapping[str, Any]] = None,
    kms: Any = None,
    key_arn: Optional[str] = None,
    now: Optional[float] = None,
) -> str:
    """A sealed token for ``position``, bound to the operation, caller and listing."""
    if not principal:
        raise PageTokenUnavailable("a page token needs a caller identity")
    arn = _key_arn(key_arn, operation)
    issued = int(time.time() if now is None else now)
    body = json.dumps(
        {"v": _PAYLOAD_VERSION, "iat": issued, "p": dict(position)},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    if len(body) > 0xFFFF:
        raise _too_large(operation, len(body))
    framed = struct.pack(">H", len(body)) + body
    framed += b"\x00" * (-len(framed) % _PAD_TO)
    if len(framed) > _MAX_PLAINTEXT_BYTES:
        raise _too_large(operation, len(framed))
    context, fingerprint = _parts(operation, principal, listing)
    client = kms if kms is not None else _client()
    client_error, botocore_error = _aws_errors()
    try:
        response = client.encrypt(
            KeyId=arn,
            Plaintext=framed,
            EncryptionContext=context,
            EncryptionAlgorithm="SYMMETRIC_DEFAULT",
        )
    except (client_error, botocore_error) as exc:
        logger.error(
            "event=page_token_seal_failed operation=%s code=%s",
            operation,
            _error_code(exc),
        )
        raise PageTokenUnavailable("the page token could not be sealed") from None
    blob = (
        base64.urlsafe_b64encode(response["CiphertextBlob"])
        .rstrip(b"=")
        .decode("ascii")
    )
    token = f"{SEALED_PREFIX}{fingerprint}.{blob}"
    if len(token) > MAX_TOKEN_LENGTH:
        raise _too_large(operation, len(token))
    return token


def _refuse(operation: str, reason: str) -> PageTokenRefused:
    logger.warning("Rejecting page token: operation=%s reason=%s", operation, reason)
    return PageTokenRefused(reason)


def _ciphertext(token: Any, operation: str) -> tuple:
    if not isinstance(token, str) or not 1 <= len(token) <= MAX_TOKEN_LENGTH:
        raise _refuse(operation, "malformed")
    if not token.startswith(SEALED_PREFIX):
        raise _refuse(operation, "malformed")
    rest = token[len(SEALED_PREFIX) :]
    fingerprint, dot, body = rest.partition(".")
    if not dot or not _FINGERPRINT_RE.match(fingerprint) or not _BODY_RE.match(body):
        raise _refuse(operation, "malformed")
    try:
        blob = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    except (ValueError, TypeError):
        raise _refuse(operation, "malformed") from None
    if not 1 <= len(blob) <= _MAX_CIPHERTEXT_BYTES:
        raise _refuse(operation, "malformed")
    return fingerprint, blob


def _payload(plaintext: Any, operation: str) -> Dict[str, Any]:
    if not isinstance(plaintext, (bytes, bytearray)) or len(plaintext) < 2:
        raise _refuse(operation, "unreadable")
    (size,) = struct.unpack(">H", bytes(plaintext[:2]))
    body = bytes(plaintext[2 : 2 + size])
    padding = bytes(plaintext[2 + size :])
    if len(body) != size or padding.strip(b"\x00"):
        raise _refuse(operation, "unreadable")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise _refuse(operation, "unreadable") from None
    if (
        not isinstance(payload, dict)
        or payload.get("v") != _PAYLOAD_VERSION
        or type(payload.get("iat")) is not int
        or not isinstance(payload.get("p"), dict)
    ):
        raise _refuse(operation, "unreadable")
    return payload


def unseal(
    token: Any,
    *,
    operation: str,
    principal: str,
    listing: Optional[Mapping[str, Any]] = None,
    kms: Any = None,
    key_arn: Optional[str] = None,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """The position sealed in ``token``, or :class:`PageTokenRefused`.

    The token must have been sealed for the same operation, caller and listing,
    and be no older than :data:`TOKEN_TTL_SECONDS` (plus a small clock skew).
    """
    if not principal:
        raise PageTokenUnavailable("a page token needs a caller identity")
    fingerprint, blob = _ciphertext(token, operation)
    context, expected = _parts(operation, principal, listing)
    for start, reason in (
        (0, "wrong_operation"),
        (4, "wrong_caller"),
        (8, "wrong_listing"),
    ):
        if not hmac.compare_digest(
            fingerprint[start : start + 4], expected[start : start + 4]
        ):
            raise _refuse(operation, reason)
    arn = _key_arn(key_arn, operation)
    client = kms if kms is not None else _client()
    client_error, botocore_error = _aws_errors()
    try:
        response = client.decrypt(
            KeyId=arn,
            CiphertextBlob=blob,
            EncryptionContext=context,
            EncryptionAlgorithm="SYMMETRIC_DEFAULT",
        )
    except client_error as exc:
        code = _error_code(exc)
        if code in _ALTERED_CODES:
            raise _refuse(operation, "altered") from None
        if code in _MALFORMED_CODES:
            raise _refuse(operation, "malformed") from None
        logger.error(
            "event=page_token_open_failed operation=%s code=%s", operation, code
        )
        raise PageTokenUnavailable("the page token could not be opened") from None
    except botocore_error as exc:
        logger.error(
            "event=page_token_open_failed operation=%s code=%s",
            operation,
            _error_code(exc),
        )
        raise PageTokenUnavailable("the page token could not be opened") from None
    payload = _payload(response.get("Plaintext"), operation)
    current = time.time() if now is None else now
    issued = payload["iat"]
    if current - issued > TOKEN_TTL_SECONDS + CLOCK_SKEW_SECONDS:
        raise _refuse(operation, "expired")
    if issued - current > CLOCK_SKEW_SECONDS:
        raise _refuse(operation, "unreadable")
    return payload["p"]
