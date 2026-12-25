# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A turn is accepted only on a document the caller may read.

The resolver applies the rule the document readers apply
(``idp_common.document_scope.authorize_document_read``) before it invokes the
processor, so a turn on a document ``getDocument`` refuses is refused with the
same 403 and the same message, whether the document is out of scope, a Test
Studio run's, or not tracked at all.
"""

from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

pytestmark = pytest.mark.unit

REFUSAL = "Unauthorized: you are not permitted to act on that document."


@pytest.fixture
def resolver(monkeypatch, real_document_access):
    monkeypatch.delenv("TENANT_ISOLATION_MODE", raising=False)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        users = ddb.create_table(
            TableName="users",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
                {"AttributeName": "email", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "EmailIndex",
                    "KeySchema": [{"AttributeName": "email", "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        users.put_item(
            Item={
                "PK": "USER#scoped",
                "SK": "USER#scoped",
                "email": "scoped@example.com",
                "allowedConfigVersions": ["lending"],
            }
        )
        for name, key in (
            ("tracking-table", [("PK", "HASH"), ("SK", "RANGE")]),
            ("chat-session-owners-table", [("sessionId", "HASH")]),
            ("chat-messages-table", [("PK", "HASH"), ("SK", "RANGE")]),
            ("chat-sessions-table", [("sessionId", "HASH")]),
        ):
            ddb.create_table(
                TableName=name,
                KeySchema=[{"AttributeName": a, "KeyType": t} for a, t in key],
                AttributeDefinitions=[
                    {"AttributeName": a, "AttributeType": "S"} for a, _ in key
                ],
                BillingMode="PAY_PER_REQUEST",
            )
        tracking = ddb.Table("tracking-table")
        tracking.put_item(
            Item={"PK": "doc#in/a.pdf", "SK": "none", "ConfigVersion": "lending"}
        )
        tracking.put_item(
            Item={"PK": "doc#out/a.pdf", "SK": "none", "ConfigVersion": "payroll"}
        )
        tracking.put_item(
            Item={"PK": "testrun#Set-20261224-101010", "SK": "metadata"}
        )
        tracking.put_item(
            Item={
                "PK": "doc#Set-20261224-101010/a.pdf",
                "SK": "none",
                "ConfigVersion": "lending",
                "TestSetId": "set",
            }
        )
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        monkeypatch.syspath_prepend(here)
        sys.modules.pop("index", None)
        monkeypatch.setenv("USERS_TABLE_NAME", "users")
        import index

        monkeypatch.setattr(index, "USERS_TABLE", "users")
        monkeypatch.setattr(index, "TRACKING_TABLE", "tracking-table")
        monkeypatch.setattr(index, "_dynamodb", ddb)
        index._user_scope_cache.clear()
        lam = MagicMock()
        monkeypatch.setattr(index, "_lambda", lam)
        with patch(
            "idp_common.chat_models.check_requested_chat_model_for_document"
        ), patch.object(index, "check_requested_chat_model_for_document"):
            yield index, lam
        sys.modules.pop("index", None)


def _event(key, email, *groups, session="s-1"):
    claims = {"sub": f"sub-{email}", "email": email, "cognito:groups": list(groups)}
    return {
        "arguments": {
            "sessionId": f"{session}-{email}-{key}",
            "prompt": "what is the total?",
            "s3Uri": key,
            "method": "chat",
        },
        "identity": {"sub": claims["sub"], "username": email, "claims": claims},
    }


def _refusal(index, key, email, *groups):
    with pytest.raises(PermissionError) as refused:
        index.handler(_event(key, email, *groups), None)
    return str(refused.value)


def test_a_scoped_caller_is_refused_out_of_scope_and_missing_documents(resolver):
    index, lam = resolver
    for key in ("out/a.pdf", "missing/a.pdf"):
        assert _refusal(index, key, "scoped@example.com", "Viewer") == REFUSAL
    lam.invoke.assert_not_called()
    result = index.handler(_event("in/a.pdf", "scoped@example.com", "Viewer"), None)
    assert result["status"] == "QUEUED"
    lam.invoke.assert_called_once()


def test_a_role_without_test_studio_is_refused_run_documents_and_missing_keys(
    resolver,
):
    index, lam = resolver
    for group in ("Viewer", "Reviewer"):
        for key in (
            "Set-20261224-101010/a.pdf",
            "Set-20261224-101010/missing.pdf",
            "elsewhere/missing.pdf",
        ):
            assert _refusal(index, key, "open@example.com", group) == REFUSAL
    lam.invoke.assert_not_called()


@pytest.mark.parametrize("group", ["Admin", "Author"])
def test_a_role_with_test_studio_is_served_as_before(resolver, group):
    index, lam = resolver
    for key in ("Set-20261224-101010/a.pdf", "out/a.pdf", "missing/a.pdf"):
        result = index.handler(_event(key, "open@example.com", group), None)
        assert result["status"] == "QUEUED"
    assert lam.invoke.call_count == 3


def test_an_identity_less_invocation_is_not_checked(resolver):
    index, lam = resolver
    event = _event("out/a.pdf", "scoped@example.com", "Viewer")
    event.pop("identity")
    assert index.handler(event, None)["status"] == "QUEUED"
