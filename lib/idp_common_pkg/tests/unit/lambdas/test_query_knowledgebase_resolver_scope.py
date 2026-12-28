# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``queryKnowledgeBase`` follows the caller's configuration-profile scope.

The knowledge base indexes every processed document, so an answer may cite a
document processed under any profile. For a caller whose ``allowedConfigVersions``
is set, an answer citing a document outside that scope (or a document with no
profile recorded, or one no tracking row names) is withheld and the reference to
it removed, as the document APIs refuse the same document. A scope that cannot be
evaluated refuses the request before Bedrock is called. Tables are moto's DynamoDB.
"""

import json
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from tests.unit.lambdas._lambda_loader import load_lambda
from tests.unit.lambdas._users_table import create_users_table, scope_user

pytestmark = pytest.mark.unit

REGION = "us-east-1"
OWNERS = "owners"
TRACKING = "tracking"
USERS = "users"
SCOPED = "scoped@example.com"
UNSCOPED = "unscoped@example.com"
IN_SCOPE_KEY = "claims/march.pdf"
OUT_OF_SCOPE_KEY = "lending/loan.pdf"
UNSTAMPED_KEY = "old/upload.pdf"
IN_SCOPE_URI = f"s3://out/{IN_SCOPE_KEY}/pages/1/result.json"
IN_SCOPE_SUMMARY_URI = f"s3://out/{IN_SCOPE_KEY}/summary/summary.md"
OUT_OF_SCOPE_URI = f"s3://out/{OUT_OF_SCOPE_KEY}/sections/1/result.json"
OUT_OF_SCOPE_SUMMARY_URI = f"s3://out/{OUT_OF_SCOPE_KEY}/summary/summary.md"
UNSTAMPED_URI = f"s3://out/{UNSTAMPED_KEY}/pages/1/result.json"
UNTRACKED_URI = "s3://out/deleted/gone.pdf/pages/1/result.json"
ANSWER = "The loan amount is 250,000."


def _reference(uri):
    return {
        "content": {"text": f"snippet from {uri}"},
        "location": {"s3Location": {"uri": uri}},
    }


def _kb_answer(*uris):
    return {
        "sessionId": "bedrock-session-1",
        "output": {"text": ANSWER},
        "citations": [
            {
                "generatedResponsePart": {"textResponsePart": {"text": ANSWER}},
                "retrievedReferences": [_reference(uri) for uri in uris],
            }
        ],
    }


def _event(email, groups=("Viewer",)):
    sub = email.split("@")[0]
    return {
        "arguments": {"input": "What is the loan amount?"},
        "identity": {
            "sub": sub,
            "claims": {"sub": sub, "email": email, "cognito:groups": list(groups)},
        },
    }


@pytest.fixture
def resolver(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv(
        "AWS_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    )
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("KB_ID", "kb-1")
    monkeypatch.setenv("MODEL_ID", "m")
    monkeypatch.setenv("CHAT_SESSION_OWNERS_TABLE", OWNERS)
    monkeypatch.setenv("TRACKING_TABLE", TRACKING)
    monkeypatch.setenv("USERS_TABLE_NAME", USERS)
    monkeypatch.setenv("TENANT_ISOLATION_MODE", "Off")
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name=REGION)
        dynamodb.create_table(
            TableName=OWNERS,
            KeySchema=[{"AttributeName": "sessionId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "sessionId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        tracking = dynamodb.create_table(
            TableName=TRACKING,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        for key, profile in (
            (IN_SCOPE_KEY, "claims-intake"),
            (OUT_OF_SCOPE_KEY, "lending"),
        ):
            tracking.put_item(
                Item={"PK": f"doc#{key}", "SK": "none", "ConfigVersion": profile}
            )
        tracking.put_item(Item={"PK": f"doc#{UNSTAMPED_KEY}", "SK": "none"})
        users = create_users_table(dynamodb, USERS)
        scope_user(users, SCOPED, ["claims-*"])
        module = load_lambda(
            "query_knowledgebase_resolver_scope",
            "nested/api-resolvers/src/lambda/query_knowledgebase_resolver",
        )
        client = MagicMock()
        monkeypatch.setattr(module, "KB_CLIENT", client)
        yield module, client


def _call(module, event):
    return json.loads(module.handler(event, None))


def _all_uris(response):
    return [
        reference["location"]["s3Location"]["uri"]
        for citation in response.get("citations", [])
        for reference in citation.get("retrievedReferences", [])
    ]


@pytest.mark.parametrize(
    "uri",
    [OUT_OF_SCOPE_URI, OUT_OF_SCOPE_SUMMARY_URI, UNSTAMPED_URI, UNTRACKED_URI],
    ids=["other-profile", "other-profile-summary", "no-profile", "untracked"],
)
def test_a_scoped_caller_is_not_shown_an_answer_citing_another_profile(resolver, uri):
    module, client = resolver
    client.retrieve_and_generate.return_value = _kb_answer(IN_SCOPE_URI, uri)

    response = _call(module, _event(SCOPED))

    assert ANSWER not in json.dumps(response)
    assert "output" not in response
    assert response["systemMessage"] == module.WITHHELD_ANSWER
    assert _all_uris(response) == [IN_SCOPE_URI]
    assert uri not in response["markdown"]
    assert "sessionId" not in response


def test_a_scoped_caller_gets_an_answer_citing_only_their_profiles(resolver):
    module, client = resolver
    client.retrieve_and_generate.return_value = _kb_answer(
        IN_SCOPE_URI, IN_SCOPE_SUMMARY_URI
    )

    response = _call(module, _event(SCOPED))

    assert response["output"]["text"] == ANSWER
    assert _all_uris(response) == [IN_SCOPE_URI, IN_SCOPE_SUMMARY_URI]
    assert response["sessionId"] == "bedrock-session-1"


@pytest.mark.parametrize(
    "email,groups",
    [(UNSCOPED, ("Viewer",)), (SCOPED, ("Admin",))],
    ids=["unscoped-viewer", "admin"],
)
def test_an_unrestricted_caller_gets_the_answer_unchanged(resolver, email, groups):
    module, client = resolver
    client.retrieve_and_generate.return_value = _kb_answer(OUT_OF_SCOPE_URI)

    response = _call(module, _event(email, groups))

    assert response["output"]["text"] == ANSWER
    assert _all_uris(response) == [OUT_OF_SCOPE_URI]


def test_a_scope_that_cannot_be_evaluated_refuses_before_querying(
    resolver, monkeypatch
):
    module, client = resolver
    monkeypatch.setattr(module, "USERS_TABLE_NAME", "")

    with pytest.raises(PermissionError, match="Unauthorized"):
        _call(module, _event(SCOPED))

    client.retrieve_and_generate.assert_not_called()
