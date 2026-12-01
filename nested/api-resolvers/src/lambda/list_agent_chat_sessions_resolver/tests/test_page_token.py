# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""listChatSessions: the page token is a position in the caller's own sessions.

The token is the caller's input. One that does not decode, or that names another
user's partition or attributes the table does not have, is refused with a
``ValueError`` (HTTP 400 at the dispatcher) before the query. It used to be parsed
as JSON and handed to DynamoDB as is: a token that did not parse was ignored, so the
listing silently restarted from the first page, and one that parsed but was not a
key of this table reached the caller as a 500.
"""

import base64
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("CHAT_SESSIONS_TABLE", "test-sessions")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import index  # noqa: E402


def encode_page_token(key):
    """A well-formed token in the format the resolver issues, for any key."""
    raw = json.dumps({"v": 1, "k": key}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


pytestmark = pytest.mark.unit

USER = "u@example.com"


def _run(arguments, last_key=None):
    captured = {}
    table = MagicMock()

    def _query(**kwargs):
        captured.update(kwargs)
        return {"Items": [], **({"LastEvaluatedKey": last_key} if last_key else {})}

    table.query.side_effect = _query
    with patch.object(index.dynamodb, "Table", return_value=table):
        result = index.handler(
            {"arguments": arguments, "identity": {"username": USER}}, None
        )
    return captured, result, table


def test_the_token_a_page_returns_is_accepted_for_the_next():
    last = {"userId": USER, "sessionId": "s-0042"}
    _, first, _ = _run({}, last_key=last)

    second_query, _, _ = _run({"nextToken": first["nextToken"]})

    assert second_query["ExclusiveStartKey"] == last


@pytest.mark.parametrize(
    "token",
    [
        '{"userId": "u@example.com", "sessionId": "s-1"}',
        encode_page_token({"userId": "other@example.com", "sessionId": "s-1"}),
        encode_page_token({"userId": USER, "sessionId": "s-1", "extra": "x"}),
        encode_page_token({"userId": USER}),
        "!!!",
        "A" * (index._MAX_PAGE_TOKEN_LENGTH + 1),
        base64.urlsafe_b64encode(b"[" * 6000).decode("ascii"),
    ],
)
def test_a_token_it_did_not_issue_for_this_caller_is_refused(token):
    with pytest.raises(ValueError, match="^BAD_CURSOR: nextToken is not valid"):
        _, _, table = _run({"nextToken": token})


def test_a_refused_token_never_reaches_dynamodb():
    table = MagicMock()
    with patch.object(index.dynamodb, "Table", return_value=table):
        with pytest.raises(ValueError):
            index.handler(
                {"arguments": {"nextToken": "!!!"}, "identity": {"username": USER}},
                None,
            )
    table.query.assert_not_called()
