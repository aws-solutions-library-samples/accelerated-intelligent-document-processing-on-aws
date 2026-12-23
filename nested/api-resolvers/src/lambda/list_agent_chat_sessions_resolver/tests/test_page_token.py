# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""listChatSessions: the page token is sealed and bound to the caller and listing.

The token is the caller's input. It is sealed with the vendored copy of
``idp_common.page_tokens``, so it reveals no session key, and it is bound to the
caller, the user partition and the surface filter, for one hour. Anything else —
a token that does not open, one from another caller or surface, an expired one,
or one in the encoded format this listing issued before — is refused with a
``ValueError`` (HTTP 400 ``BAD_CURSOR`` at the dispatcher) before the query.
"""

import base64
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("CHAT_SESSIONS_TABLE", "test-sessions")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import index  # noqa: E402
import page_tokens  # noqa: E402

pytestmark = pytest.mark.unit

USER = "u@example.com"


def _identity(user=USER, sub="sub-1"):
    return {"username": user, "claims": {"sub": sub, "email": user}}


def encoded_token(key):
    """A token in the encoded (unsealed) format this listing issued before."""
    raw = json.dumps({"v": 1, "k": key}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


@pytest.fixture(autouse=True)
def page_token_key(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        arn = boto3.client("kms", region_name="us-east-1").create_key()["KeyMetadata"][
            "Arn"
        ]
        monkeypatch.setenv(page_tokens.KEY_ARN_ENV, arn)
        page_tokens.clear_client_cache()
        yield arn
    page_tokens.clear_client_cache()


def _run(arguments, last_key=None, identity=None):
    captured = {}
    table = MagicMock()

    def _query(**kwargs):
        captured.update(kwargs)
        return {"Items": [], **({"LastEvaluatedKey": last_key} if last_key else {})}

    table.query.side_effect = _query
    with patch.object(index.dynamodb, "Table", return_value=table):
        result = index.handler(
            {"arguments": arguments, "identity": identity or _identity()}, None
        )
    return captured, result, table


LAST = {"userId": USER, "sessionId": "s-0042"}


def test_the_token_a_page_returns_is_accepted_for_the_next():
    _, first, _ = _run({}, last_key=LAST)

    second_query, _, _ = _run({"nextToken": first["nextToken"]})

    assert second_query["ExclusiveStartKey"] == LAST


def test_the_token_is_sealed_and_names_no_session():
    _, first, _ = _run({"surface": "chat"}, last_key=LAST)

    token = first["nextToken"]
    assert token.startswith(page_tokens.SEALED_PREFIX)
    for revealing in (USER, "s-0042", "userId", "sessionId"):
        assert revealing not in token


def test_a_token_from_another_caller_is_refused():
    _, first, _ = _run({}, last_key=LAST)

    with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
        _run(
            {"nextToken": first["nextToken"]},
            identity=_identity(user="other@example.com", sub="sub-2"),
        )


def test_a_token_from_another_surface_is_refused():
    """With a surface filter the last key read can be another surface's session."""
    _, first, _ = _run({"surface": "quick_start"}, last_key=LAST)

    with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
        _run({"surface": "chat", "nextToken": first["nextToken"]})


def test_an_expired_token_is_refused(monkeypatch):
    _, first, _ = _run({}, last_key=LAST)
    later = page_tokens.time.time() + page_tokens.TOKEN_TTL_SECONDS + 3600
    monkeypatch.setattr(page_tokens.time, "time", lambda: later)

    with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
        _run({"nextToken": first["nextToken"]})


@pytest.mark.parametrize(
    "position",
    [
        {"k": {"userId": USER, "sessionId": "s-1", "extra": "x"}},
        {"k": {"userId": USER}},
        {"k": {"userId": USER, "sessionId": 7}},
        {"k": "not-a-key"},
        {},
    ],
)
def test_a_sealed_position_that_is_not_a_session_key_is_refused(position):
    """Opening the token is not enough: what it holds must be exactly a table key."""
    token = page_tokens.seal(
        position,
        operation=index._PAGING_OPERATION,
        principal=index._token_principal(_identity()),
        listing=index._token_listing(USER, None),
    )

    with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
        _run({"nextToken": token})


def test_a_sealed_position_in_another_partition_is_refused():
    principal = index._token_principal(_identity())
    foreign = page_tokens.seal(
        {"k": {"userId": "other@example.com", "sessionId": "s-1"}},
        operation=index._PAGING_OPERATION,
        principal=principal,
        listing=index._token_listing(USER, None),
    )

    with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
        _run({"nextToken": foreign})


@pytest.mark.parametrize(
    "token",
    [
        '{"userId": "u@example.com", "sessionId": "s-1"}',
        # The encoded format this listing issued before its tokens were sealed.
        encoded_token({"userId": USER, "sessionId": "s-1"}),
        encoded_token({"userId": "other@example.com", "sessionId": "s-1"}),
        "!!!",
        "A" * (page_tokens.MAX_TOKEN_LENGTH + 1),
        base64.urlsafe_b64encode(b"[" * 6000).decode("ascii"),
    ],
)
def test_a_token_it_did_not_issue_for_this_caller_is_refused(token):
    with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
        _run({"nextToken": token})


def test_a_refused_token_never_reaches_dynamodb():
    table = MagicMock()
    with patch.object(index.dynamodb, "Table", return_value=table):
        with pytest.raises(ValueError):
            index.handler(
                {"arguments": {"nextToken": "!!!"}, "identity": _identity()},
                None,
            )
    table.query.assert_not_called()
