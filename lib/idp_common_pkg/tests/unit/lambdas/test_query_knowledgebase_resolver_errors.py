# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``queryKnowledgeBase`` returns the answer, not the SDK's response or error text.

A RetrieveAndGenerate response carries ``ResponseMetadata`` (request ids, HTTP
headers) beside the answer, and an SDK exception's message names the role, the
account and the resource a call was refused on. The caller is given the answer
fields, and for a failure a generic message with the request id the detail is
logged under.
"""

import json
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from tests.unit.lambdas._lambda_loader import load_lambda

pytestmark = pytest.mark.unit

REFUSAL = ClientError(
    {
        "Error": {
            "Code": "AccessDeniedException",
            "Message": (
                "User: arn:aws:sts::123456789012:assumed-role/stack-KbRole/fn "
                "is not authorized to perform: bedrock:RetrieveAndGenerate"
            ),
        }
    },
    "RetrieveAndGenerate",
)


@pytest.fixture
def resolver(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv(
        "AWS_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    )
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("KB_ID", "kb-1")
    monkeypatch.setenv("MODEL_ID", "m")
    monkeypatch.setenv("TENANT_ISOLATION_MODE", "Off")
    module = load_lambda(
        "query_knowledgebase_resolver_errors",
        "nested/api-resolvers/src/lambda/query_knowledgebase_resolver",
    )
    client = MagicMock()
    monkeypatch.setattr(module, "KB_CLIENT", client)
    return module, client


def _call(module):
    # No identity: the IAM-gated path, so no session-ownership table is needed.
    return json.loads(
        module.handler(
            {"arguments": {"input": "hello"}}, MagicMock(aws_request_id="req-1")
        )
    )


def test_a_failure_returns_a_request_id_not_the_sdk_text(resolver):
    module, client = resolver
    client.retrieve_and_generate.side_effect = REFUSAL

    body = _call(module)

    text = json.dumps(body)
    assert "123456789012" not in text
    assert "assumed-role" not in text
    assert "AccessDeniedException" not in text
    assert "Request ID: req-1" in body["systemMessage"]
    assert "Request ID: req-1" in body["markdown"]


def test_the_response_metadata_is_not_returned(resolver):
    module, client = resolver
    client.retrieve_and_generate.return_value = {
        "ResponseMetadata": {
            "RequestId": "svc-request-id",
            "HTTPHeaders": {"x-amzn-requestid": "svc-request-id"},
        },
        "output": {"text": "An answer."},
        "citations": [],
        "sessionId": "bedrock-session-1",
    }

    body = _call(module)

    assert "ResponseMetadata" not in body
    assert "svc-request-id" not in json.dumps(body)
    assert body["output"] == {"text": "An answer."}
    assert body["sessionId"] == "bedrock-session-1"
    assert body["markdown"].startswith("An answer.")
