# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``queryKnowledgeBase`` follows the Test Studio run-document rule.

A caller holding none of the groups that have Test Studio (a Viewer or a Reviewer)
is not shown the documents a Test Studio run submitted. The knowledge base indexes
the whole Output bucket, so an answer may cite such a document; for that caller the
answer is withheld, the reference to the run document is removed, and the Bedrock
session is neither handed back nor left continuable. A tracking-table read that
fails withholds the answer too. Tables are moto's DynamoDB.
"""

import json
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from tests.unit.lambdas._lambda_loader import load_lambda
from tests.unit.lambdas._users_table import (
    create_users_table,
)

pytestmark = pytest.mark.unit

REGION = "us-east-1"
OWNERS = "owners"
TRACKING = "tracking"
USERS = "users"
RUN_ID = "fake-w2-run-20261201"
RUN_URI = f"s3://out/{RUN_ID}/w2.pdf/pages/1/result.json"
CUSTOMER_URI = "s3://out/invoices/march.pdf/sections/1/result.json"
ANSWER = "The March W-2 shows wages of 48,200 for the employee."


def _reference(uri, text):
    return {"content": {"text": text}, "location": {"s3Location": {"uri": uri}}}


def _kb_answer(*uris):
    return {
        "sessionId": "bedrock-session-1",
        "output": {"text": ANSWER},
        "citations": [
            {
                "generatedResponsePart": {"textResponsePart": {"text": ANSWER}},
                "retrievedReferences": [
                    _reference(uri, f"snippet from {uri}") for uri in uris
                ],
            }
        ],
    }


def _event(groups, session_id=None, sub="user-1"):
    arguments = {"input": "What are the wages on the W-2?"}
    if session_id:
        arguments["sessionId"] = session_id
    return {
        "arguments": arguments,
        "identity": {
            "sub": sub,
            "claims": {
                "sub": sub,
                "email": f"{sub}@example.com",
                "cognito:groups": groups,
            },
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
        owners = dynamodb.create_table(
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
        # Every caller here is unscoped: no row names them.
        create_users_table(dynamodb, USERS)
        # The test runner's record for the run; the run's document row predates
        # the row markers, so only the run record identifies it.
        tracking.put_item(Item={"PK": f"testrun#{RUN_ID}", "SK": "metadata"})
        module = load_lambda(
            "query_knowledgebase_resolver_testrun",
            "nested/api-resolvers/src/lambda/query_knowledgebase_resolver",
        )
        client = MagicMock()
        monkeypatch.setattr(module, "KB_CLIENT", client)
        yield module, client, owners


def _call(module, event):
    return json.loads(module.handler(event, None))


def _all_uris(response):
    return [
        reference["location"]["s3Location"]["uri"]
        for citation in response.get("citations", [])
        for reference in citation.get("retrievedReferences", [])
    ]


@pytest.mark.parametrize("groups", [["Viewer"], ["Reviewer"]])
def test_an_answer_citing_a_run_document_is_withheld(resolver, groups):
    module, client, _ = resolver
    client.retrieve_and_generate.return_value = _kb_answer(RUN_URI, CUSTOMER_URI)

    response = _call(module, _event(groups))

    assert ANSWER not in json.dumps(response)
    assert "output" not in response
    assert response["systemMessage"] == module.WITHHELD_ANSWER
    assert not [uri for uri in _all_uris(response) if f"/{RUN_ID}/" in uri]
    assert RUN_ID not in response["markdown"]
    # The reference to a document the caller may read stays.
    assert _all_uris(response) == [CUSTOMER_URI]
    # The session holds the withheld answer, so it is not handed back.
    assert "sessionId" not in response


def test_a_test_studio_caller_gets_the_answer_unchanged(resolver):
    module, client, _ = resolver
    client.retrieve_and_generate.return_value = _kb_answer(RUN_URI)

    response = _call(module, _event(["Author"]))

    assert response["output"]["text"] == ANSWER
    assert _all_uris(response) == [RUN_URI]
    assert response["sessionId"] == "bedrock-session-1"


def test_a_viewer_gets_an_answer_citing_only_customer_documents(resolver):
    module, client, _ = resolver
    client.retrieve_and_generate.return_value = _kb_answer(CUSTOMER_URI)

    response = _call(module, _event(["Viewer"]))

    assert response["output"]["text"] == ANSWER
    assert _all_uris(response) == [CUSTOMER_URI]
    assert response["sessionId"] == "bedrock-session-1"


def test_a_tracking_read_error_withholds_the_answer(resolver, monkeypatch):
    module, client, _ = resolver
    client.retrieve_and_generate.return_value = _kb_answer(CUSTOMER_URI)
    table = MagicMock()
    table.get_item.side_effect = ClientError(
        {"Error": {"Code": "ProvisionedThroughputExceededException"}}, "GetItem"
    )
    monkeypatch.setattr(module, "_tracking_table", lambda: table)

    response = _call(module, _event(["Viewer"]))

    assert ANSWER not in json.dumps(response)
    assert response["systemMessage"] == module.UNCHECKED_ANSWER
    assert _all_uris(response) == []
    assert "sessionId" not in response


def test_a_withheld_answer_does_not_leave_its_session_continuable(resolver):
    module, client, owners = resolver
    # A first question with no run document starts and records a session.
    client.retrieve_and_generate.return_value = _kb_answer(CUSTOMER_URI)
    first = _call(module, _event(["Viewer"]))
    session_id = first["sessionId"]

    # The next question in it cites a run document and is withheld.
    client.retrieve_and_generate.return_value = _kb_answer(RUN_URI)
    second = _call(module, _event(["Viewer"], session_id=session_id))
    assert "sessionId" not in second

    # Sending the id again starts a new session rather than continuing the one
    # that holds the withheld answer.
    client.retrieve_and_generate.reset_mock()
    client.retrieve_and_generate.return_value = {
        "sessionId": "bedrock-session-2",
        "output": {"text": "A fresh answer."},
    }
    _call(module, _event(["Viewer"], session_id=session_id))
    request = client.retrieve_and_generate.call_args.kwargs
    assert "sessionId" not in request


def test_the_backend_path_is_not_checked(resolver):
    module, client, _ = resolver
    client.retrieve_and_generate.return_value = _kb_answer(RUN_URI)

    response = json.loads(
        module.handler({"arguments": {"input": "What are the wages?"}}, None)
    )

    assert response["output"]["text"] == ANSWER
