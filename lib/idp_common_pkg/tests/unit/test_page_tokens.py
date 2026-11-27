# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Sealed page tokens (``idp_common.page_tokens``)."""

import base64
import importlib
import json
import logging
import sys
import time

import boto3
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from moto import mock_aws

from idp_common import page_tokens as pt

pytestmark = pytest.mark.unit

OP = "listReviewQueueItems"
WHO = "sub:11111111-2222"
LISTING = {"queue": "q-1", "claimable": True}


@pytest.fixture
def kms_key(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        arn = boto3.client("kms", region_name="us-east-1").create_key()["KeyMetadata"][
            "Arn"
        ]
        monkeypatch.setenv(pt.KEY_ARN_ENV, arn)
        pt.clear_client_cache()
        yield arn
        pt.clear_client_cache()


class _Spy:
    """Wraps a real client, counting calls and capturing the context."""

    def __init__(self, inner):
        self.inner = inner
        self.calls = []

    def encrypt(self, **kw):
        self.calls.append(("encrypt", kw["EncryptionContext"]))
        return self.inner.encrypt(**kw)

    def decrypt(self, **kw):
        self.calls.append(("decrypt", kw["EncryptionContext"]))
        return self.inner.decrypt(**kw)


class _Failing:
    def __init__(self, exc):
        self.exc = exc
        self.calls = 0

    def encrypt(self, **kw):
        self.calls += 1
        raise self.exc

    decrypt = encrypt


def _client_error(code):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "Decrypt")


def _seal(position=None, **kw):
    kw.setdefault("operation", OP)
    kw.setdefault("principal", WHO)
    kw.setdefault("listing", LISTING)
    return pt.seal(position or {"a": "0000000000001#0123456789abcdef"}, **kw)


def _open(token, **kw):
    kw.setdefault("operation", OP)
    kw.setdefault("principal", WHO)
    kw.setdefault("listing", LISTING)
    return pt.unseal(token, **kw)


def _reason(token, **kw):
    with pytest.raises(pt.PageTokenRefused) as info:
        _open(token, **kw)
    return info.value.reason


class TestRoundTrip:
    def test_a_sealed_position_opens_for_the_same_caller_operation_and_listing(
        self, kms_key
    ):
        position = {"a": "0000000000001#0123456789abcdef"}
        assert _open(_seal(position)) == position

    def test_the_token_is_url_safe_and_carries_the_version_prefix(self, kms_key):
        token = _seal()
        assert token.startswith(pt.SEALED_PREFIX)
        fingerprint, _, body = token[len(pt.SEALED_PREFIX) :].partition(".")
        assert len(fingerprint) == 12
        assert set(body) <= set(
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        )

    def test_positions_of_different_lengths_seal_to_the_same_length(self, kms_key):
        short = _seal({"a": "x"})
        longer = _seal({"a": "x" * 150})
        assert len(short) == len(longer)

    def test_the_largest_listing_position_fits_the_api_limit(self, kms_key):
        lek = {
            "PK": "doc#" + "k" * 1024,
            "SK": "none",
            "ItemType": "document",
            "InitialEventTime": "2026-11-27T00:00:00.000Z",
        }
        token = _seal({"k": lek}, operation="listDocuments")
        assert len(token) <= pt.MAX_TOKEN_LENGTH
        # The arithmetic bound: the largest plaintext, a 256-byte KMS overhead
        # budget, base64url and the prefix still fit the limit.
        worst = pt._MAX_PLAINTEXT_BYTES + 256
        assert len(pt.SEALED_PREFIX) + 13 + (worst * 4 + 2) // 3 <= pt.MAX_TOKEN_LENGTH


class TestRefusals:
    def test_a_token_for_another_operation_is_refused(self, kms_key):
        assert _reason(_seal(), operation="listMyReviewWork") == "wrong_operation"

    def test_a_token_for_another_caller_is_refused(self, kms_key):
        assert _reason(_seal(), principal="sub:someone-else") == "wrong_caller"

    def test_a_token_for_another_listing_is_refused(self, kms_key):
        assert _reason(_seal(), listing={"queue": "q-2", "claimable": True}) == (
            "wrong_listing"
        )

    def test_a_rewritten_fingerprint_is_still_refused_by_kms(self, kms_key):
        token = _seal()
        other = _seal(principal="sub:someone-else")
        # Splice the other caller's fingerprint onto this ciphertext: the clear
        # fingerprint now matches, so only the encryption context can refuse it.
        forged = (
            other[: len(pt.SEALED_PREFIX) + 12] + token[len(pt.SEALED_PREFIX) + 12 :]
        )
        assert _reason(forged, principal="sub:someone-else") == "altered"

    def test_an_altered_ciphertext_is_refused(self, kms_key):
        token = _seal()
        head, body = token[:-8], token[-8:]
        flipped = "".join("A" if c != "A" else "B" for c in body)
        assert _reason(head + flipped) in {"altered", "malformed"}

    def test_an_expired_token_is_refused(self, kms_key):
        issued = time.time() - pt.TOKEN_TTL_SECONDS - pt.CLOCK_SKEW_SECONDS - 5
        assert _reason(_seal(now=issued)) == "expired"

    def test_a_token_within_the_clock_skew_still_opens(self, kms_key):
        issued = time.time() - pt.TOKEN_TTL_SECONDS - pt.CLOCK_SKEW_SECONDS + 30
        assert _open(_seal(now=issued))

    def test_a_token_issued_in_the_future_is_refused(self, kms_key):
        issued = time.time() + pt.CLOCK_SKEW_SECONDS + 60
        assert _reason(_seal(now=issued)) == "unreadable"

    @pytest.mark.parametrize(
        "token",
        [
            None,
            "",
            "pt1." + "a" * 4093,
            "eyJ2IjoxfQ",
            "pt1.ZZZZZZZZZZZZ.AAAA",
            "pt1.0123456789ab.AA+A/A==",
        ],
        ids=["none", "empty", "too-long", "bare-base64", "bad-fingerprint", "bad-body"],
    )
    def test_malformed_input_is_refused_without_a_kms_call(self, token):
        spy = _Failing(AssertionError("KMS must not be called"))
        with pytest.raises(pt.PageTokenRefused) as info:
            pt.unseal(token, operation=OP, principal=WHO, kms=spy, key_arn="arn:k")
        assert info.value.reason == "malformed"
        assert spy.calls == 0

    def test_a_cursor_from_before_the_upgrade_is_refused(self, kms_key):
        old = (
            base64.urlsafe_b64encode(
                json.dumps({"v": 1, "k": {"PK": "DOC#x", "SK": "ITEM"}}).encode()
            )
            .rstrip(b"=")
            .decode()
        )
        assert _reason(old) == "malformed"


class TestFaults:
    def test_no_configured_key_is_a_server_fault(self, monkeypatch):
        monkeypatch.delenv(pt.KEY_ARN_ENV, raising=False)
        with pytest.raises(pt.PageTokenUnavailable):
            _seal(kms=_Failing(AssertionError()))

    def test_kms_throttling_is_a_server_fault_not_a_refusal(self, kms_key):
        token = _seal()
        with pytest.raises(pt.PageTokenUnavailable):
            _open(token, kms=_Failing(_client_error("ThrottlingException")))
        with pytest.raises(pt.PageTokenUnavailable):
            _open(token, kms=_Failing(EndpointConnectionError(endpoint_url="x")))

    def test_an_incorrect_key_is_refused(self, kms_key):
        token = _seal()
        assert _reason(token, kms=_Failing(_client_error("IncorrectKeyException"))) == (
            "altered"
        )

    def test_access_denied_is_a_server_fault(self, kms_key):
        with pytest.raises(pt.PageTokenUnavailable):
            _seal(kms=_Failing(_client_error("AccessDeniedException")))

    def test_an_oversized_position_is_a_server_fault(self, kms_key, caplog):
        with caplog.at_level(logging.ERROR, logger=pt.__name__):
            with pytest.raises(pt.PageTokenUnavailable):
                _seal({"k": "x" * 3000})
        assert "event=page_token_too_large" in caplog.text

    def test_an_empty_principal_is_a_server_fault(self, kms_key):
        with pytest.raises(pt.PageTokenUnavailable):
            _seal(principal="")
        # Opening, too, before the token is even read: a missing identity is the
        # server's fault, not a bad argument from the caller.
        with pytest.raises(pt.PageTokenUnavailable):
            _open("not-a-token", principal="")


class TestObservability:
    def test_a_refusal_is_logged_at_warning_with_its_reason_and_never_the_token(
        self, kms_key, caplog
    ):
        token = _seal()
        with caplog.at_level(logging.WARNING, logger=pt.__name__):
            _reason(token, principal="sub:someone-else")
        records = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(records) == 1
        assert "Rejecting page token" in records[0].getMessage()
        assert "reason=wrong_caller" in records[0].getMessage()
        assert token[len(pt.SEALED_PREFIX) :] not in caplog.text


class TestContext:
    def test_the_encryption_context_holds_hashes_not_identities(self, kms_key):
        spy = _Spy(boto3.client("kms", region_name="us-east-1"))
        token = _seal(kms=spy)
        _open(token, kms=spy)
        (_, sealed_ctx), (_, opened_ctx) = spy.calls
        assert sealed_ctx == opened_ctx
        assert sealed_ctx["purpose"] == pt.CONTEXT_PURPOSE
        assert sealed_ctx["operation"] == OP
        assert WHO not in json.dumps(sealed_ctx)
        assert "q-1" not in json.dumps(sealed_ctx)
        assert len(sealed_ctx["principal"]) == 64
        assert len(sealed_ctx["listing"]) == 64


class TestClient:
    def test_no_client_is_built_at_import(self, monkeypatch):
        built = []
        monkeypatch.setattr(boto3, "client", lambda *a, **k: built.append(a))
        sys.modules.pop("idp_common.page_tokens", None)
        module = importlib.import_module("idp_common.page_tokens")
        assert built == []
        assert module._CLIENTS == {}

    def test_the_client_is_reused_across_calls(self, kms_key, monkeypatch):
        real = boto3.client
        built = []

        def counting(*a, **k):
            built.append(a)
            return real(*a, **k)

        monkeypatch.setattr(boto3, "client", counting)
        pt.clear_client_cache()
        _open(_seal())
        _open(_seal())
        assert len(built) == 1


class TestPrincipal:
    def test_principal_prefers_the_sub_then_the_username_then_the_email(self):
        full = {"sub": " s-1 ", "cognito:username": "u", "email": "Mixed@Example.com"}
        assert pt.principal_from_claims(full) == "sub:s-1"
        assert pt.principal_from_claims({"cognito:username": "u", "email": "e"}) == (
            "user:u"
        )
        assert pt.principal_from_claims({"email": "Mixed@Example.com"}) == (
            "email:Mixed@Example.com"
        )
        assert pt.principal_from_claims({}) == ""
        assert pt.principal_from_claims(None) == ""
