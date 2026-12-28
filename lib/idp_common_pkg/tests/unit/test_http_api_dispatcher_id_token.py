# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The dispatcher hands every resolver the caller's ID token, and prints it nowhere.

The REST API's Cognito authorizer validates the token in the ``Authorization``
header before the dispatcher runs. The dispatcher forwards it to the resolver it
invokes as ``identity.idToken``, so a resolver that must not trust the event's
``identity.claims`` (the Workflow API, which any principal with
``lambda:InvokeFunction`` on it could otherwise send any groups) can verify the
caller itself.

The token is a credential, so each outcome the dispatcher can produce is driven
here — a success, a group-floor denial, a resolver refusal, a resolver fault and an
invoke failure — with the token checked against every log record and every
response. The invoke itself is the real ``_invoke_resolver``; only the boto3 client
underneath it is replaced.
"""

from __future__ import annotations

import importlib.util
import io
import json
import logging
import secrets
import sys
from pathlib import Path

import jwt
import pytest
from botocore.exceptions import ClientError

pytestmark = pytest.mark.unit


def _find_repo_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "nested" / "api-resolvers").is_dir():
            return parent
    raise RuntimeError("Could not locate repo root containing nested/api-resolvers")


_DISPATCHER_DIR = (
    _find_repo_root()
    / "nested"
    / "api-resolvers"
    / "src"
    / "lambda"
    / "http_api_dispatcher"
)
ARN = "arn:aws:lambda:us-east-1:123456789012:function:workflows-api"
FIELD = "listWorkflows"

# A real compact JWT, so "never printed" is tested against the shape a log
# scrubber or a careless f-string would actually meet. Its signature is not
# checked by anything here: the authorizer is what validated it.
TOKEN = jwt.encode(
    {"sub": "user-sub-123", "token_use": "id", "cognito:groups": ["Author"]},
    secrets.token_hex(32),
    algorithm="HS256",
)


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def idx(monkeypatch):
    import boto3

    monkeypatch.setattr(boto3, "client", lambda *a, **k: object())
    if str(_DISPATCHER_DIR) not in sys.path:
        sys.path.insert(0, str(_DISPATCHER_DIR))
    _load_module("ddb_direct", _DISPATCHER_DIR / "ddb_direct.py")
    _load_module("validation", _DISPATCHER_DIR / "validation.py")
    mod = _load_module("index", _DISPATCHER_DIR / "index.py")
    monkeypatch.setitem(mod.FIELD_FUNCTION_MAP, FIELD, ARN)
    return mod


class _RecordingLambda:
    """The boto3 lambda client: records each invoke payload, answers with ``outcome``."""

    def __init__(self, outcome):
        self.outcome = outcome
        self.payloads: list[dict] = []

    def invoke(self, **kwargs):
        self.payloads.append(json.loads(kwargs["Payload"]))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        body, function_error = self.outcome
        resp = {"Payload": io.BytesIO(json.dumps(body).encode("utf-8"))}
        if function_error:
            resp["FunctionError"] = "Unhandled"
        return resp


def _rest_event(groups="Author", authorization=TOKEN):
    """A REST API proxy event as API Gateway builds it after its Cognito authorizer."""
    return {
        "resource": "/op/{field}",
        "path": f"/op/{FIELD}",
        "httpMethod": "POST",
        "headers": {"Authorization": authorization, "Content-Type": "application/json"},
        "multiValueHeaders": {"Authorization": [authorization]},
        "pathParameters": {"field": FIELD},
        "isBase64Encoded": False,
        "body": json.dumps({"arguments": {"input": {}}}),
        "requestContext": {
            "requestId": "req-1",
            "authorizer": {
                "claims": {
                    "sub": "user-sub-123",
                    "email": "user@example.com",
                    "cognito:groups": groups,
                    "token_use": "id",
                }
            },
        },
    }


def _dispatch(idx, monkeypatch, caplog, outcome, event=None):
    fake = _RecordingLambda(outcome)
    monkeypatch.setattr(idx, "_lambda", fake)
    with caplog.at_level(logging.DEBUG):
        response = idx.handler(event or _rest_event())
    logged = "\n".join(
        [r.getMessage() for r in caplog.records]
        + [r.exc_text or "" for r in caplog.records]
    )
    # Every outcome: the token is in no log record (message or traceback) and in
    # no part of the response.
    assert TOKEN not in logged
    assert TOKEN not in caplog.text
    assert TOKEN not in json.dumps(response)
    return response, fake.payloads


def test_the_invoked_event_carries_the_token_as_identity_id_token(
    idx, monkeypatch, caplog
):
    response, payloads = _dispatch(idx, monkeypatch, caplog, ({"items": []}, False))
    assert response["statusCode"] == 200
    (payload,) = payloads
    assert payload["identity"]["idToken"] == TOKEN
    # Beside, not instead of, the claims every other resolver reads.
    assert payload["identity"]["claims"]["cognito:groups"] == ["Author"]


def test_a_bearer_prefix_is_not_forwarded(idx, monkeypatch, caplog):
    _, payloads = _dispatch(
        idx,
        monkeypatch,
        caplog,
        ({"items": []}, False),
        event=_rest_event(authorization=f"Bearer {TOKEN}"),
    )
    assert payloads[0]["identity"]["idToken"] == TOKEN


def test_a_group_floor_denial_invokes_nothing(idx, monkeypatch, caplog):
    response, payloads = _dispatch(
        idx, monkeypatch, caplog, ({"items": []}, False), event=_rest_event(groups="")
    )
    assert response["statusCode"] == 403
    assert payloads == []


@pytest.mark.parametrize(
    ("body", "status"),
    [
        pytest.param(
            {
                "errorType": "PermissionError",
                "errorMessage": "Unauthorized: the request has no valid sign-in token",
            },
            403,
            id="resolver-refusal",
        ),
        pytest.param(
            {"errorType": "RuntimeError", "errorMessage": "something broke"},
            500,
            id="resolver-fault",
        ),
        pytest.param(
            {"errorType": "ReportedServerError", "errorMessage": "index building"},
            500,
            id="reported-fault",
        ),
    ],
)
def test_a_resolver_error_prints_no_token(idx, monkeypatch, caplog, body, status):
    response, payloads = _dispatch(idx, monkeypatch, caplog, (body, True))
    assert response["statusCode"] == status
    assert payloads[0]["identity"]["idToken"] == TOKEN


def test_an_invoke_failure_prints_no_token(idx, monkeypatch, caplog):
    error = ClientError(
        {
            "Error": {"Code": "RequestEntityTooLargeException", "Message": "too large"},
            "ResponseMetadata": {"HTTPStatusCode": 413},
        },
        "Invoke",
    )
    response, _ = _dispatch(idx, monkeypatch, caplog, error)
    assert response["statusCode"] == 500
