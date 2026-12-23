# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Workflow API Lambda on both routes, against moto tables.

On the Cognito route the caller comes from an ID token the function verifies. Tokens
are minted here with a locally generated RSA key and verified by the real
``idp_common.cognito_id_token`` through PyJWT; only the key set's network fetch is
replaced (the approach of ``lib/idp_common_pkg/tests/unit/test_cognito_id_token.py``).
"""

import importlib.util
import json
import logging
import sys
import time
from pathlib import Path

import boto3
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from moto import mock_aws

from idp_common import cognito_id_token

HANDLER = Path(__file__).resolve().parents[1] / "index.py"

ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_EXAMPLE"
CLIENT_ID = "exampleclientid"
KID = "kid-1"
SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
#: The id of the stack's own IAM-route REST API (``WorkflowsIamApi``).
IAM_API_ID = "a1b2c3d4e5"

DEFINITION = {
    "schema": "idp-workflow/1",
    "id": "wf",
    "steps": [{"id": "done", "type": "verdict", "verdict": "approve"}],
}


def _table(resource, name, gsi=False):
    attrs = [
        {"AttributeName": "PK", "AttributeType": "S"},
        {"AttributeName": "SK", "AttributeType": "S"},
    ]
    kwargs = dict(
        TableName=name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=attrs,
        BillingMode="PAY_PER_REQUEST",
    )
    if gsi:
        attrs += [
            {"AttributeName": "wfIndexPk", "AttributeType": "S"},
            {"AttributeName": "wfIndexSk", "AttributeType": "S"},
            {"AttributeName": "allIndexPk", "AttributeType": "S"},
        ]
        kwargs["GlobalSecondaryIndexes"] = [
            {
                "IndexName": "WorkflowCases",
                "KeySchema": [
                    {"AttributeName": "wfIndexPk", "KeyType": "HASH"},
                    {"AttributeName": "wfIndexSk", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            },
            {
                "IndexName": "AllCases",
                "KeySchema": [
                    {"AttributeName": "allIndexPk", "KeyType": "HASH"},
                    {"AttributeName": "wfIndexSk", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            },
        ]
    resource.create_table(**kwargs)


@pytest.fixture
def handler(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("CASES_TABLE", "cases")
    monkeypatch.setenv("WORKFLOWS_TABLE", "workflows")
    monkeypatch.setenv("POLICIES_TABLE", "policies")
    monkeypatch.setenv("INSTALLED_FEATURES_TABLE", "installed")
    monkeypatch.delenv("DMN_ENGINE_FUNCTION", raising=False)
    monkeypatch.setenv("COGNITO_ISSUER", ISSUER)
    monkeypatch.setenv("USER_POOL_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("WORKFLOWS_IAM_API_ID", IAM_API_ID)
    monkeypatch.setattr(cognito_id_token, "_jwks_client", lambda _issuer: _jwks())
    with mock_aws():
        resource = boto3.resource("dynamodb")
        _table(resource, "cases", gsi=True)
        _table(resource, "workflows")
        _table(resource, "policies")
        resource.create_table(
            TableName="installed",
            KeySchema=[{"AttributeName": "featureId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "featureId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        spec = importlib.util.spec_from_file_location("workflows_api_index", HANDLER)
        module = importlib.util.module_from_spec(spec)
        sys.modules["workflows_api_index"] = module
        spec.loader.exec_module(module)
        yield module


def _jwks():
    """The user pool's key set: the real PyJWKClient, serving SIGNING_KEY's public half."""
    client = jwt.PyJWKClient(cognito_id_token.jwks_url(ISSUER), cache_keys=False)
    jwk = RSAAlgorithm.to_jwk(SIGNING_KEY.public_key(), as_dict=True)
    jwk.update({"kid": KID, "alg": "RS256", "use": "sig"})
    client.fetch_data = lambda: {"keys": [jwk]}  # type: ignore[method-assign]
    return client


def _id_token(sub="u-1", groups=("Author",), key=SIGNING_KEY, **overrides):
    now = int(time.time())
    claims = {
        "sub": sub,
        "email": f"{sub}@example.com",
        "cognito:groups": list(groups),
        "aud": CLIENT_ID,
        "iss": ISSUER,
        "token_use": "id",  # nosec B105 - the ID-token claim name, not a credential
        "iat": now,
        "exp": now + 3600,
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": KID})


def _user_event(field, arguments, groups=("Author",), token=None, claims=None):
    """The event the host dispatcher sends: the verified claims and the ID token
    (``identity.idToken``). ``token``/``claims`` override either half."""
    return {
        "info": {"fieldName": field},
        "arguments": arguments,
        "identity": {
            "claims": claims
            if claims is not None
            else {"sub": "u-1", "cognito:groups": list(groups)},
            "idToken": token if token is not None else _id_token(groups=groups),
        },
    }


def _iam_event(
    field,
    arguments,
    arn="arn:aws:sts::111122223333:assumed-role/pack/s",
    api_id=IAM_API_ID,
):
    """The proxy event API Gateway sends from the stack's IAM route; ``api_id=None``
    leaves ``requestContext.apiId`` out."""
    request_context = {"identity": {"userArn": arn}}
    if api_id is not None:
        request_context["apiId"] = api_id
    return {
        "httpMethod": "POST",
        "pathParameters": {"field": field},
        "requestContext": request_context,
        "body": json.dumps({"arguments": arguments}),
    }


def test_the_cognito_route_runs_an_operation_with_input_as_json_text(handler):
    out = handler.handler(
        _user_event(
            "putWorkflowDraft", {"input": json.dumps({"definition": DEFINITION})}
        )
    )
    assert (out["id"], out["revision"], out["status"]) == ("wf", 1, "draft")
    got = handler.handler(
        _user_event("getWorkflowRevision", {"input": {"workflowId": "wf"}}, ("Viewer",))
    )
    assert got["definition"]["id"] == "wf"


@pytest.mark.parametrize(
    ("field", "arguments", "groups", "raised"),
    [
        (
            "putWorkflowDraft",
            {"input": {"definition": DEFINITION}},
            ("Viewer",),
            PermissionError,
        ),
        (
            "getCase",
            {"input": {"caseId": "c-missing"}},
            ("Viewer",),
            "ResourceNotFound",
        ),
        ("startCase", {"input": {}}, ("Author",), ValueError),
        ("listTasks", {"input": {}}, ("Admin",), "UnknownOperation"),
        ("getCase", {"input": "{not json"}, ("Viewer",), ValueError),
    ],
)
def test_errors_reach_the_dispatcher_as_the_class_names_it_maps(
    handler, field, arguments, groups, raised
):
    with pytest.raises(Exception) as caught:
        handler.handler(_user_event(field, arguments, groups))
    if isinstance(raised, str):
        assert type(caught.value).__name__ == raised
    else:
        assert isinstance(caught.value, raised)


def test_an_index_still_building_reaches_the_dispatcher_as_a_reported_500(
    handler, monkeypatch
):
    """The dispatcher passes a ReportedServerError's message through; any other
    unexpected error would reach the caller as a generic 500 with no reason."""
    from botocore.exceptions import ClientError

    def backfilling(*args, **kwargs):
        raise ClientError(
            {
                "Error": {
                    "Code": "ValidationException",
                    "Message": "Cannot read from backfilling global secondary index: AllCases",
                }
            },
            "Query",
        )

    monkeypatch.setattr(handler._API.cases, "list_cases", backfilling)
    with pytest.raises(Exception) as caught:
        handler.handler(_user_event("listCases", {"input": {}}, ("Admin",)))
    assert type(caught.value).__name__ == "ReportedServerError"
    assert "AllCases index is still being built" in str(caught.value)


def test_an_unauthorized_refusal_keeps_the_prefix_the_dispatcher_reads(handler):
    with pytest.raises(PermissionError, match="^Unauthorized"):
        handler.handler(
            _user_event(
                "putWorkflowDraft", {"input": {"definition": DEFINITION}}, ("Viewer",)
            )
        )


def test_an_event_with_no_identity_is_refused(handler):
    with pytest.raises(PermissionError):
        handler.handler(
            {"info": {"fieldName": "listWorkflows"}, "arguments": {"input": {}}}
        )


def test_the_cognito_caller_is_the_verified_token_s(handler):
    """The draft's author is the token's subject, whatever the event's claims say."""
    out = handler.handler(
        _user_event(
            "putWorkflowDraft",
            {"input": {"definition": DEFINITION}},
            token=_id_token(sub="token-user", groups=("Author",)),
            claims={"sub": "claims-user", "cognito:groups": ["Author"]},
        )
    )
    assert out["status"] == "draft"
    got = handler.handler(
        _user_event("getWorkflowRevision", {"input": {"workflowId": "wf"}}, ("Viewer",))
    )
    assert "token-user" in json.dumps(got)
    assert "claims-user" not in json.dumps(got)


def test_claims_asserting_groups_the_token_lacks_are_decided_by_the_token(handler):
    """Payload claims say Admin; a valid token for a different, Viewer-only user is
    what counts, so a write is refused."""
    with pytest.raises(PermissionError, match="^Unauthorized"):
        handler.handler(
            _user_event(
                "putWorkflowDraft",
                {"input": {"definition": DEFINITION}},
                token=_id_token(sub="viewer-user", groups=("Viewer",)),
                claims={"sub": "admin-user", "cognito:groups": ["Admin"]},
            )
        )


def _refused(handler, caplog, **identity):
    event = {
        "info": {"fieldName": "putWorkflowDraft"},
        "arguments": {"input": {"definition": DEFINITION}},
        "identity": {"claims": {"sub": "u-1", "cognito:groups": ["Admin"]}, **identity},
    }
    with caplog.at_level(logging.DEBUG), pytest.raises(PermissionError) as raised:
        handler.handler(event)
    assert str(raised.value).startswith("Unauthorized")
    token = identity.get("idToken")
    if isinstance(token, str) and token:
        assert token not in caplog.text
        assert token not in str(raised.value)
    return raised.value


@pytest.mark.parametrize(
    "identity",
    [
        pytest.param({}, id="no-token"),
        pytest.param({"idToken": ""}, id="empty-token"),
        pytest.param({"idToken": _id_token(key=OTHER_KEY)}, id="bad-signature"),
        pytest.param({"idToken": _id_token(aud="another-client")}, id="wrong-audience"),
        pytest.param({"idToken": _id_token(exp=int(time.time()) - 10)}, id="expired"),
        pytest.param(
            {
                "idToken": _id_token(  # nosec B106 - token_use is a claim name
                    aud=None, token_use="access", client_id=CLIENT_ID
                )
            },
            id="access-token",
        ),
    ],
)
def test_claims_without_a_valid_id_token_are_refused(handler, caplog, identity):
    """Admin claims alone, or with a token that fails verification, admit nothing."""
    _refused(handler, caplog, **identity)
    # Nothing was written: the draft the refused call named does not exist.
    with pytest.raises(Exception) as caught:
        handler.handler(
            _user_event("getWorkflowRevision", {"input": {"workflowId": "wf"}})
        )
    assert type(caught.value).__name__ == "ResourceNotFound"


def test_an_unconfigured_cognito_route_refuses_a_valid_token(
    handler, monkeypatch, caplog
):
    monkeypatch.setattr(handler, "_COGNITO_ISSUER", "")
    _refused(handler, caplog, idToken=_id_token(groups=("Admin",)))


def test_the_iam_route_refuses_a_role_with_no_registered_service_role(handler):
    out = handler.handler(_iam_event("listWorkflows", {"input": {}}))
    assert out["statusCode"] == 403
    assert json.loads(out["body"])["errors"][0]["errorType"] == "Unauthorized"


def test_the_iam_route_admits_a_registered_role_for_its_operations_only(
    handler, monkeypatch
):
    monkeypatch.setattr(handler, "_service_roles", lambda key: frozenset({"designer"}))
    ok = handler.handler(
        _iam_event("putWorkflowDraft", {"input": {"definition": DEFINITION}})
    )
    assert ok["statusCode"] == 200 and json.loads(ok["body"])["source"] == "designer"
    for person_only in ("activateRevision", "approveRevision"):
        denied = handler.handler(_iam_event(person_only, {"input": {}}))
        assert denied["statusCode"] == 403
    bad = handler.handler({**_iam_event("listWorkflows", {}), "body": "{oops"})
    assert bad["statusCode"] == 400


def test_the_iam_route_needs_no_id_token(handler, monkeypatch):
    """The SigV4 caller is the IAM route's identity: no token is read or verified."""

    def no_key_set(_issuer):
        raise AssertionError("the IAM route consulted the ID token verifier")

    monkeypatch.setattr(cognito_id_token, "_jwks_client", no_key_set)
    monkeypatch.setattr(handler, "_COGNITO_ISSUER", "")
    monkeypatch.setattr(handler, "_service_roles", lambda key: frozenset({"designer"}))
    ok = handler.handler(
        _iam_event("putWorkflowDraft", {"input": {"definition": DEFINITION}})
    )
    assert ok["statusCode"] == 200 and json.loads(ok["body"])["source"] == "designer"


def test_the_iam_route_refuses_a_user_arn(handler, monkeypatch):
    monkeypatch.setattr(handler, "_service_roles", lambda key: frozenset({"designer"}))
    out = handler.handler(
        _iam_event(
            "listWorkflows", {"input": {}}, arn="arn:aws:iam::111122223333:user/alice"
        )
    )
    assert out["statusCode"] == 403


@pytest.mark.parametrize("api_id", [None, "", "zz9y8x7w6v"])
def test_an_iam_shaped_event_from_anywhere_but_the_stack_s_api_is_refused(
    handler, monkeypatch, caplog, api_id
):
    """A direct invoke carrying a proxy-shaped event, with a registered service role's
    ARN, is not the IAM route unless it names this stack's REST API: it is refused as
    an event with no identity is, and the refusal logs nothing from the event."""
    monkeypatch.setattr(handler, "_service_roles", lambda key: frozenset({"designer"}))
    event = _iam_event(
        "putWorkflowDraft", {"input": {"definition": DEFINITION}}, api_id=api_id
    )
    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(PermissionError, match="^Unauthorized"),
    ):
        handler.handler(event)
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "putWorkflowDraft" not in logged and "assumed-role" not in logged
    assert "zz9y8x7w6v" not in logged


def test_the_iam_route_refuses_every_event_when_its_api_id_is_not_configured(
    handler, monkeypatch
):
    """With the expected API id unknown, nothing can show an event came through the
    route, so even the route's own event is refused (fail closed)."""
    monkeypatch.setattr(handler, "_service_roles", lambda key: frozenset({"designer"}))
    monkeypatch.setattr(handler, "_IAM_API_ID", "")
    with pytest.raises(PermissionError, match="^Unauthorized"):
        handler.handler(_iam_event("listWorkflows", {"input": {}}))


def test_the_iam_route_admits_the_event_its_own_api_sends(handler, monkeypatch):
    monkeypatch.setattr(handler, "_service_roles", lambda key: frozenset({"designer"}))
    ok = handler.handler(_iam_event("listWorkflows", {"input": {}}))
    assert ok["statusCode"] == 200


def test_a_policy_round_trips_through_the_cognito_route(handler):
    policy = {
        "policyNumber": "HPM-1",
        "insured": {"id": "pet-1"},
        "startDate": "2026-01-15",
        "endDate": "2027-01-14",
        "policyFormId": "HPM-COMPLETE-2026",
    }
    handler.handler(_user_event("putPolicy", {"input": {"policy": policy}}))
    got = handler.handler(
        _user_event("getPolicy", {"input": {"policyNumber": "HPM-1"}}, ("Viewer",))
    )
    assert got["policyFormId"] == "HPM-COMPLETE-2026"
    acc = handler.handler(
        _user_event(
            "getAccumulators",
            {
                "input": {
                    "policyNumber": "HPM-1",
                    "on": "2026-03-01",
                    "names": ["limit_used"],
                }
            },
            ("Viewer",),
        )
    )
    assert acc == {"periodStart": "2026-01-15", "values": {"limit_used": "0"}}


def _install(status, roles=("designer",), role="pack"):
    boto3.resource("dynamodb").Table("installed").put_item(
        Item={
            "featureId": "designer-ext",
            "workflowServicePrincipals": {
                f"arn:aws:iam::111122223333:role/{role}": list(roles)
            },
            "workflowServiceRolesStatus": status,
        }
    )


def test_the_iam_route_admits_an_approved_feature_registration_only(handler):
    _install("pending")
    assert (
        handler.handler(_iam_event("listWorkflows", {"input": {}}))["statusCode"] == 403
    )
    # A pending registration is approved by an Admin on the Cognito route.
    with pytest.raises(PermissionError):
        handler.handler(
            _user_event(
                "approveFeatureServiceRoles", {"input": {"featureId": "designer-ext"}}
            )
        )
    approved = handler.handler(
        _user_event(
            "approveFeatureServiceRoles",
            {"input": {"featureId": "designer-ext"}},
            ("Admin",),
        )
    )
    assert approved["status"] == "approved"
    ok = handler.handler(_iam_event("listWorkflows", {"input": {}}))
    assert ok["statusCode"] == 200
    # Its service role admits its own operations only.
    assert handler.handler(_iam_event("startCase", {"input": {}}))["statusCode"] == 403
    # Approving a registration is never a service's operation.
    refused = handler.handler(
        _iam_event("approveFeatureServiceRoles", {"input": {"featureId": "x"}})
    )
    assert refused["statusCode"] == 403


def test_the_iam_route_admits_an_admin_registered_principal(handler):
    class Context:
        invoked_function_arn = (
            "arn:aws:lambda:us-east-1:111122223333:function:stack-workflows-api"
        )

    handler.handler(
        _user_event(
            "putServicePrincipal",
            {
                "input": {
                    "roleArn": "arn:aws:iam::111122223333:role/pack",
                    "roles": ["case-starter"],
                }
            },
            ("Admin",),
        ),
        Context(),
    )
    # The account is learned from the context: another account's role is refused.
    with pytest.raises(ValueError):
        handler.handler(
            _user_event(
                "putServicePrincipal",
                {
                    "input": {
                        "roleArn": "arn:aws:iam::999999999999:role/pack",
                        "roles": ["case-starter"],
                    }
                },
                ("Admin",),
            ),
            Context(),
        )
    listed = handler.handler(
        _user_event("listServicePrincipals", {"input": {}}, ("Admin",))
    )
    assert [e["roleKey"] for e in listed["items"]] == ["aws:111122223333:pack"]
    assert (
        handler.handler(_iam_event("getCase", {"input": {"caseId": "c-x"}}))[
            "statusCode"
        ]
        == 404
    )


def test_approving_with_nothing_pending_is_a_conflict(handler):
    with pytest.raises(Exception) as caught:
        handler.handler(
            _user_event(
                "approveFeatureServiceRoles",
                {"input": {"featureId": "nothing"}},
                ("Admin",),
            )
        )
    assert type(caught.value).__name__ == "Conflict"


def test_a_case_summary_names_the_claim_and_is_never_logged(handler, caplog):
    import logging

    handler.handler(
        _user_event("putWorkflowDraft", {"input": {"definition": DEFINITION}})
    )
    with caplog.at_level(logging.DEBUG):
        case = handler.handler(
            _user_event(
                "startCase",
                {
                    "input": {
                        "workflowId": "wf",
                        "test": True,
                        "identifiers": {"claim_number": "CLM-SECRET-4"},
                    }
                },
            )
        )
        got = handler.handler(
            _user_event("getCase", {"input": {"caseId": case["caseId"]}})
        )
    assert got["events"][0]["summary"] == "Claim CLM-SECRET-4 received"
    ours = [
        r.getMessage()
        for r in caplog.records
        if not r.name.startswith(("botocore", "boto3", "urllib3", "moto"))
    ]
    assert any("getCase" in m for m in ours)
    assert not any("CLM-SECRET-4" in m for m in ours)


def test_the_runtime_is_wired_when_the_stack_provides_it(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    for name, value in {
        "CASES_TABLE": "cases",
        "WORKFLOWS_TABLE": "workflows",
        "POLICIES_TABLE": "policies",
        "STACK_NAME": "idp",
        "STATE_MACHINE_ARN_PREFIX": "arn:aws:states:us-east-1:111122223333:stateMachine:",
        "STATE_MACHINE_ROLE_ARN": "arn:aws:iam::111122223333:role/wf",
        "STATE_MACHINE_LOG_GROUP_ARN": "arn:aws:logs:us-east-1:111122223333:log-group:g:*",
        "WORKFLOW_STEPS_FUNCTION_ARN": "arn:aws:lambda:us-east-1:111122223333:function:s",
        "WORKFLOW_TRACING": "true",
    }.items():
        monkeypatch.setenv(name, value)
    with mock_aws():
        spec = importlib.util.spec_from_file_location("workflows_api_wired", HANDLER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        machines = module._API.state_machines
        assert machines.name_for("claim", 2) == "idp-wf-claim-r2"
        assert machines.tracing is True and machines.log_group_arn.endswith(":*")
