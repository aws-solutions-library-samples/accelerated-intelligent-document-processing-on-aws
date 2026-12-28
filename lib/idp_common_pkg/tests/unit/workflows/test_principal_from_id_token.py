# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``idp_common.workflows.api.principal_from_id_token``: the Cognito route's caller.

Tokens are minted with a locally generated RSA key and verified by the real
``idp_common.cognito_id_token.verify_id_token`` through PyJWT; only the key set's
network fetch is replaced (the approach of ``tests/unit/test_cognito_id_token.py``).
"""

import logging
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from idp_common.cognito_id_token import jwks_url
from idp_common.workflows import api as wf

pytestmark = pytest.mark.unit

ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_EXAMPLE"
CLIENT_ID = "exampleclientid"
KID = "kid-1"
SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
SUB = "11111111-2222-4333-8444-555555555555"


def _client():
    client = jwt.PyJWKClient(jwks_url(ISSUER), cache_keys=False)
    jwk = RSAAlgorithm.to_jwk(SIGNING_KEY.public_key(), as_dict=True)
    jwk.update({"kid": KID, "alg": "RS256", "use": "sig"})
    client.fetch_data = lambda: {"keys": [jwk]}  # type: ignore[method-assign]
    return client


def _token(key=SIGNING_KEY, **overrides):
    now = int(time.time())
    claims = {
        "sub": SUB,
        "email": "a@example.com",
        "cognito:groups": ["Author"],
        "aud": CLIENT_ID,
        "iss": ISSUER,
        "token_use": "id",
        "iat": now,
        "exp": now + 3600,
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": KID})


def _principal(token, issuer=ISSUER, audience=CLIENT_ID):
    return wf.principal_from_id_token(
        token, issuer=issuer, audience=audience, jwks_client=_client()
    )


def test_a_verified_token_is_the_principal():
    principal = _principal(_token())
    assert principal == wf.Principal(
        kind="user", id=SUB, groups=frozenset({"Author"}), email="a@example.com"
    )


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(None, id="no-token"),
        pytest.param("", id="empty-token"),
        pytest.param({"sub": SUB}, id="not-a-string"),
        pytest.param("not.a.jwt", id="malformed"),
        pytest.param(_token(key=OTHER_KEY), id="bad-signature"),
        pytest.param(_token(aud="another-client"), id="wrong-audience"),
        pytest.param(
            _token(iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_OTHER"),
            id="wrong-issuer",
        ),
        pytest.param(_token(exp=int(time.time()) - 10), id="expired"),
        pytest.param(
            _token(aud=None, token_use="access", client_id=CLIENT_ID),
            id="access-token",
        ),
    ],
)
def test_no_valid_id_token_is_unauthorized(token, caplog):
    with caplog.at_level(logging.WARNING), pytest.raises(wf.Unauthorized) as raised:
        _principal(token)
    assert str(raised.value).startswith("Unauthorized")
    # The refusal is logged with its reason and never with the token.
    assert "Rejecting a Workflow API caller" in caplog.text
    if isinstance(token, str) and token:
        assert token not in caplog.text
        assert token not in str(raised.value)


@pytest.mark.parametrize(
    ("issuer", "audience"), [("", CLIENT_ID), (ISSUER, "")], ids=["issuer", "client"]
)
def test_an_unconfigured_route_refuses_even_a_valid_token(issuer, audience):
    with pytest.raises(wf.Unauthorized):
        _principal(_token(), issuer=issuer, audience=audience)
