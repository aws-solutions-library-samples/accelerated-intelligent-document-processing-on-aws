# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The streaming chat routes, driven end to end: who the caller is, and whose session.

``app.py`` imports FastAPI, which the unit environment does not install, so a
minimal stand-in for the four names it uses is placed in ``sys.modules`` (the
route functions are plain coroutines once the decorator returns them). The two
processor modules are replaced by recorders. Everything this file asserts on is
real: the ID token is minted with a local RSA key and verified by
``idp_common.cognito_id_token`` through PyJWT (only the key-set fetch is
replaced), and session ownership is decided by ``idp_common.chat_session_owner``
against moto's DynamoDB. Moto, not DynamoDB, evaluates the conditional writes.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import time
import types
from pathlib import Path

import boto3
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from moto import mock_aws

pytest.importorskip("idp_common.cognito_id_token")

from idp_common import cognito_id_token  # noqa: E402

APP_DIR = Path(__file__).resolve().parents[1]
ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_EXAMPLE"
CLIENT_ID = "exampleclientid"
KID = "kid-1"
# Values of the Cognito ``token_use`` claim.
USE_ID = "id"
USE_ACCESS = "access"
SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)

A = {"sub": "aaaaaaaa-0000-4000-8000-000000000001", "email": "a@example.com"}
B = {"sub": "bbbbbbbb-0000-4000-8000-000000000002", "email": "b@example.com"}


# --- stand-ins ----------------------------------------------------------------


class HTTPException(Exception):
    def __init__(self, status_code: int, detail: str = "", headers=None):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.headers = headers


class _App:
    def get(self, _path):
        return lambda f: f

    def post(self, _path):
        return lambda f: f


class StreamingResponse:
    def __init__(self, body, media_type=None):
        self.body = body


class _Request:
    def __init__(self, headers: dict[str, str]):
        self.headers = {k.lower(): v for k, v in headers.items()}


class _Processor(types.ModuleType):
    """Records every event a route hands it."""

    class HookOnlyFeatureRefused(ValueError):
        retry_later = False

    class HookOnlyPolicyUnconfirmed(HookOnlyFeatureRefused):
        retry_later = True

    def __init__(self, name: str):
        super().__init__(name)
        self.events: list[dict] = []
        # Whether the active profile reads as hook-only (or "unconfirmed"), and
        # the methods the route asked about. The rule itself is tested against
        # both processor copies in test_hook_only_refusal.py.
        self.hook_only: object = False
        self.hook_only_asked: list[str] = []

    def _refuse_if_hook_only(self, method):
        self.hook_only_asked.append(method)
        if self.hook_only == "unconfirmed":
            raise self.HookOnlyPolicyUnconfirmed(f"retry: {method}")
        if self.hook_only:
            raise self.HookOnlyFeatureRefused(f"refused: {method}")

    def set_sink(self, _sink):
        pass

    def handler(self, event, _context):
        self.events.append(event)

    @staticmethod
    def _enforce_agent_chat_groups(event):
        # The processor's policy: Admin, Author, Viewer. Delegation to the real
        # function is asserted structurally in test_stream_processor.py.
        groups = (event.get("identity") or {}).get("claims", {}).get(
            "cognito:groups"
        ) or []
        if not {"Admin", "Author", "Viewer"}.intersection(groups):
            raise PermissionError("Unauthorized: Agent Chat requires a group")


@pytest.fixture
def env(monkeypatch):
    # The tables are created in this region; the app resolves its own from the
    # environment, so pin both rather than inherit the shell's.
    for k, v in {
        "AWS_REGION": "us-east-1",
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
    }.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        owners = ddb.create_table(
            TableName="owners",
            KeySchema=[{"AttributeName": "sessionId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "sessionId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        messages = ddb.create_table(
            TableName="messages",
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
        sessions = ddb.create_table(
            TableName="sessions",
            KeySchema=[
                {"AttributeName": "userId", "KeyType": "HASH"},
                {"AttributeName": "sessionId", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "userId", "AttributeType": "S"},
                {"AttributeName": "sessionId", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        # Where the document route resolves a caller's configuration scope; a
        # caller with no row in it is unrestricted.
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
        monkeypatch.delenv("TENANT_ISOLATION_MODE", raising=False)
        for k, v in {
            "COGNITO_ISSUER": ISSUER,
            "USER_POOL_CLIENT_ID": CLIENT_ID,
            "CHAT_SESSION_OWNERS_TABLE": "owners",
            "CHAT_MESSAGES_TABLE": "messages",
            "CHAT_SESSIONS_TABLE": "sessions",
            "USERS_TABLE_NAME": "users",
            # Document rows are put in the messages table: same key schema.
            "TRACKING_TABLE_NAME": "messages",
        }.items():
            monkeypatch.setenv(k, v)

        client = jwt.PyJWKClient(cognito_id_token.jwks_url(ISSUER), cache_keys=False)
        jwk = RSAAlgorithm.to_jwk(SIGNING_KEY.public_key(), as_dict=True)
        jwk.update({"kid": KID, "alg": "RS256"})
        client.fetch_data = lambda: {"keys": [jwk]}  # type: ignore[method-assign]
        monkeypatch.setattr(cognito_id_token, "_jwks_client", lambda _issuer: client)

        agent = _Processor("agent_chat_processor")
        doc = _Processor("chat_with_document_processor")
        fastapi = types.ModuleType("fastapi")
        fastapi.FastAPI = _App  # type: ignore[attr-defined]
        fastapi.HTTPException = HTTPException  # type: ignore[attr-defined]
        fastapi.Request = _Request  # type: ignore[attr-defined]
        responses = types.ModuleType("fastapi.responses")
        responses.StreamingResponse = StreamingResponse  # type: ignore[attr-defined]
        for name, module in {
            "fastapi": fastapi,
            "fastapi.responses": responses,
            "agent_chat_processor": agent,
            "chat_with_document_processor": doc,
        }.items():
            monkeypatch.setitem(sys.modules, name, module)
        monkeypatch.syspath_prepend(str(APP_DIR))
        spec = importlib.util.spec_from_file_location(
            "chat_stream_app_under_test", APP_DIR / "app.py"
        )
        app = importlib.util.module_from_spec(spec)
        # app.py postpones annotations, and pydantic resolves them through the
        # module's entry in sys.modules.
        monkeypatch.setitem(sys.modules, spec.name, app)
        spec.loader.exec_module(app)  # type: ignore[union-attr]
        yield types.SimpleNamespace(
            app=app,
            agent=agent,
            doc=doc,
            owners=owners,
            messages=messages,
            sessions=sessions,
            users=users,
        )


def _token(user: dict, groups=("Author",), **overrides) -> str:
    now = int(time.time())
    claims = {
        "sub": user["sub"],
        "email": user["email"],
        "cognito:username": user["email"],
        "cognito:groups": list(groups),
        "aud": CLIENT_ID,
        "iss": ISSUER,
        "token_use": USE_ID,
        "iat": now,
        "exp": now + 600,
    }
    claims.update(overrides)
    return jwt.encode(claims, SIGNING_KEY, algorithm="RS256", headers={"kid": KID})


def _run(coro):
    return asyncio.run(coro)


def _drain(response):
    async def _all():
        return [frame async for frame in response.body]

    return asyncio.run(_all())


def _agent(env, headers: dict, **body):
    request = _Request(headers)
    payload = env.app.AgentChatRequest(**{"prompt": "hi", **body})
    response = _run(env.app.chat_agent(request, payload))
    _drain(response)
    return response


def _document(env, headers: dict, **body):
    request = _Request(headers)
    payload = env.app.DocumentChatRequest(**{"prompt": "hi", **body})
    response = _run(env.app.chat_document(request, payload))
    _drain(response)
    return response


def _as(user, **kw) -> dict:
    return {"x-idp-id-token": _token(user, **kw)}


def _owner(env, sid):
    item = env.owners.get_item(Key={"sessionId": sid}).get("Item")
    return item and item["ownerSub"]


# --- who the caller is ---------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("route", ["agent", "document"])
def test_a_request_with_no_token_is_refused_before_anything_runs(env, route):
    call = _agent if route == "agent" else _document
    with pytest.raises(HTTPException) as refused:
        call(env, {}, sessionId="s-1")
    assert refused.value.status_code == 401
    assert not env.agent.events and not env.doc.events
    assert _owner(env, "s-1") is None


@pytest.mark.unit
@pytest.mark.parametrize(
    "overrides", [{"aud": "another-client"}, {"token_use": USE_ACCESS}, {"exp": 1}]
)
def test_a_token_the_pool_did_not_issue_for_the_web_ui_is_refused(env, overrides):
    with pytest.raises(HTTPException) as refused:
        _agent(env, _as(A, **overrides), sessionId="s-1")
    assert refused.value.status_code == 401
    assert not env.agent.events


@pytest.mark.unit
def test_the_processor_is_told_the_verified_caller(env):
    _agent(env, _as(A), sessionId="s-a")
    (event,) = env.agent.events
    assert event["identity"]["claims"]["sub"] == A["sub"]
    assert event["identity"]["claims"]["cognito:groups"] == ["Author"]
    assert event["callerSub"] == A["email"]
    assert _owner(env, "s-a") == A["sub"]


@pytest.mark.unit
def test_a_body_caller_identity_is_ignored(env):
    # B names A as the caller in the body. The turn is B's, filed under B.
    _agent(env, _as(B), sessionId="s-b", callerSub=A["email"])
    (event,) = env.agent.events
    assert event["callerSub"] == B["email"]
    assert event["identity"]["claims"]["sub"] == B["sub"]
    assert _owner(env, "s-b") == B["sub"]


# --- whose session -------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("route", ["agent", "document"])
def test_another_users_session_is_refused_before_the_stream(env, route):
    _agent(env, _as(A), sessionId="s-a")
    env.agent.events.clear()
    call = _agent if route == "agent" else _document
    with pytest.raises(HTTPException) as refused:
        call(env, _as(B), sessionId="s-a", callerSub=A["email"])
    assert refused.value.status_code == 403
    assert not env.agent.events and not env.doc.events
    assert _owner(env, "s-a") == A["sub"]


@pytest.mark.unit
def test_a_session_row_of_the_callers_own_does_not_make_the_session_theirs(env):
    # Sending one message under A's id used to create B's own row for it.
    _agent(env, _as(A), sessionId="s-a")
    env.sessions.put_item(Item={"userId": B["email"], "sessionId": "s-a"})
    with pytest.raises(HTTPException) as refused:
        _agent(env, _as(B), sessionId="s-a")
    assert refused.value.status_code == 403


@pytest.mark.unit
def test_a_session_from_before_the_registry_belongs_to_whoever_holds_its_row(env):
    env.messages.put_item(Item={"PK": "old", "SK": "t1", "content": "A's history"})
    env.sessions.put_item(Item={"userId": A["email"], "sessionId": "old"})
    with pytest.raises(HTTPException):
        _agent(env, _as(B), sessionId="old")
    assert _owner(env, "old") is None
    _agent(env, _as(A), sessionId="old")
    assert _owner(env, "old") == A["sub"]


@pytest.mark.unit
def test_an_unconfigured_owner_table_refuses(env, monkeypatch):
    monkeypatch.delenv("CHAT_SESSION_OWNERS_TABLE")
    with pytest.raises(HTTPException) as refused:
        _agent(env, _as(A), sessionId="s-a")
    assert refused.value.status_code == 403
    assert not env.agent.events


# --- groups, now that the claims arrive ----------------------------------------


@pytest.mark.unit
def test_agent_chat_refuses_a_group_the_rest_route_refuses(env):
    with pytest.raises(HTTPException) as refused:
        _agent(env, _as(A, groups=("Reviewer",)), sessionId="s-r")
    assert refused.value.status_code == 403
    assert not env.agent.events


@pytest.mark.unit
@pytest.mark.parametrize("method", ["chat", "quick_start"])
def test_a_hook_only_profile_is_a_409_before_the_stream(env, method):
    # #2611: the processor's rule decides; the route turns it into a status while
    # one can still be sent, and the processor (and so every agent) never runs.
    env.agent.hook_only = True
    with pytest.raises(HTTPException) as refused:
        _agent(env, _as(A, groups=("Admin",)), sessionId="s-h", method=method)
    assert refused.value.status_code == 409
    assert refused.value.detail == f"refused: {method}"
    assert env.agent.hook_only_asked == [method]
    assert not env.agent.events


@pytest.mark.unit
@pytest.mark.parametrize("method", ["chat", "quick_start"])
def test_an_unconfirmed_policy_is_a_503_before_the_stream(env, method):
    # #2765: the profile could not be read and nothing is known of it; the turn
    # does not run, and the status says a retry can succeed.
    env.agent.hook_only = "unconfirmed"
    with pytest.raises(HTTPException) as refused:
        _agent(env, _as(A, groups=("Admin",)), sessionId="s-u", method=method)
    assert refused.value.status_code == 503
    assert refused.value.detail == f"retry: {method}"
    assert refused.value.headers == {"Retry-After": "5"}
    assert not env.agent.events


@pytest.mark.unit
def test_with_no_hook_only_profile_the_agent_turn_runs_as_before(env):
    _agent(env, _as(A), sessionId="s-off")
    assert env.agent.hook_only_asked == ["chat"]
    assert [e["sessionId"] for e in env.agent.events] == ["s-off"]


@pytest.mark.unit
def test_a_caller_the_groups_refuse_gets_the_403_not_the_hook_only_409(env):
    env.agent.hook_only = True
    with pytest.raises(HTTPException) as refused:
        _agent(env, _as(A, groups=("Reviewer",)), sessionId="s-r2")
    assert refused.value.status_code == 403
    assert env.agent.hook_only_asked == []


@pytest.mark.unit
def test_document_chat_refuses_a_caller_in_no_group(env):
    with pytest.raises(HTTPException) as refused:
        _document(env, _as(A, groups=()), sessionId="s-d")
    assert refused.value.status_code == 403
    assert not env.doc.events


@pytest.mark.unit
def test_document_chat_forwards_the_claims_its_scope_check_reads(env):
    _document(env, _as(A), sessionId="s-d", s3Uri="s3://b/k")
    (event,) = env.doc.events
    claims = event["identity"]["claims"]
    assert claims == {
        "cognito:groups": ["Author"],
        "email": A["email"],
        "sub": A["sub"],
    }


# --- which model the turn runs on ----------------------------------------------


@pytest.mark.unit
def test_an_unoffered_document_chat_model_is_a_400_before_the_stream(env, monkeypatch):
    # idp_common.chat_models decides; the schema read is the only part replaced.
    from idp_common import chat_models

    monkeypatch.setattr(
        chat_models,
        "load_offered_chat_models",
        lambda *_a, **_k: ["us.amazon.nova-pro-v1:0"],
    )
    monkeypatch.setenv("TRACKING_TABLE_NAME", "messages")  # any table: no row
    with pytest.raises(HTTPException) as refused:
        _document(
            env,
            _as(A),
            sessionId="s-model",
            s3Uri="uploads/x.pdf",
            modelId="qwen.qwen3-vl-235b-a22b",
        )
    assert refused.value.status_code == 400
    assert not env.doc.events

    _document(
        env,
        _as(A),
        sessionId="s-model",
        s3Uri="uploads/x.pdf",
        modelId="us.amazon.nova-pro-v1:0",
    )
    assert env.doc.events[-1]["modelId"] == "us.amazon.nova-pro-v1:0"


@pytest.mark.unit
@pytest.mark.parametrize(
    "marker", [{"SubmissionSource": "test-studio"}, {"TestSetId": "ts-1"}]
)
def test_a_withheld_documents_configured_model_is_answered_as_a_missing_ones(
    env, monkeypatch, marker
):
    """A Test Studio run's document is refused to a Viewer with the answer a key
    that tracks nothing gets, before the model is looked at; an Author is served
    the document's model. The row is read through moto, so the projection the
    check asks for is what decides."""
    import idp_common.config
    from idp_common import chat_models

    monkeypatch.setattr(
        chat_models,
        "load_offered_chat_models",
        lambda *_a, **_k: ["us.amazon.nova-pro-v1:0"],
    )
    monkeypatch.setattr(
        idp_common.config,
        "get_config",
        lambda **_k: {"chat": {"model": "custom.model-v1"}},
    )
    monkeypatch.setenv("TRACKING_TABLE_NAME", "messages")
    env.messages.put_item(
        Item={
            "PK": "doc#uploads/run.pdf",
            "SK": "none",
            "ConfigVersion": "lending",
            **marker,
        }
    )

    def ask(s3_uri, groups):
        with pytest.raises(HTTPException) as refused:
            _document(
                env,
                _as(A, groups=groups),
                sessionId=f"s-{groups[0]}",
                s3Uri=s3_uri,
                modelId="custom.model-v1",
            )
        return refused.value.status_code, refused.value.detail

    assert ask("uploads/run.pdf", ("Viewer",)) == ask("uploads/none.pdf", ("Viewer",))
    assert ask("uploads/run.pdf", ("Viewer",))[0] == 403
    assert not env.doc.events

    _document(
        env,
        _as(A, groups=("Author",)),
        sessionId="s-Author",
        s3Uri="uploads/run.pdf",
        modelId="custom.model-v1",
    )
    assert env.doc.events[-1]["modelId"] == "custom.model-v1"


@pytest.mark.unit
def test_a_processor_failure_reaches_the_stream_as_a_request_id(env, monkeypatch):
    """An exception the processor raises names the role and the account; the frame
    carries a generic message and the request id it is logged under instead."""

    def _fail(_event, _context):
        raise RuntimeError(
            "User: arn:aws:sts::123456789012:assumed-role/ChatRole/fn is not "
            "authorized to perform: bedrock:InvokeModelWithResponseStream"
        )

    monkeypatch.setattr(env.doc, "handler", _fail)
    request = _Request(_as(A))
    payload = env.app.DocumentChatRequest(prompt="hi", sessionId="s-e", s3Uri="k")
    frames = _drain(_run(env.app.chat_document(request, payload)))

    text = "".join(f if isinstance(f, str) else f.decode() for f in frames)
    assert "assistant_error" in text
    assert "An unexpected server error occurred. Request ID: " in text
    assert "123456789012" not in text
    assert "assumed-role" not in text


# --- which documents a turn may name --------------------------------------------


@pytest.mark.unit
def test_document_chat_refuses_a_document_getdocument_refuses_before_the_stream(env):
    """The route applies the document readers' rule before the stream opens: a
    scoped caller is refused a document outside their configuration scope and a
    key no document has, with one 403; a document in scope is served."""
    env.users.put_item(
        Item={
            "PK": "USER#s",
            "SK": "USER#s",
            "email": A["email"],
            "allowedConfigVersions": ["lending"],
        }
    )
    env.messages.put_item(
        Item={"PK": "doc#in/a.pdf", "SK": "none", "ConfigVersion": "lending"}
    )
    env.messages.put_item(
        Item={"PK": "doc#out/a.pdf", "SK": "none", "ConfigVersion": "payroll"}
    )

    def refused(key):
        with pytest.raises(HTTPException) as exc:
            _document(env, _as(A, groups=("Viewer",)), sessionId="s-scope", s3Uri=key)
        return exc.value.status_code, exc.value.detail

    assert refused("out/a.pdf") == refused("missing/a.pdf")
    assert refused("out/a.pdf") == (
        403,
        "Unauthorized: you are not permitted to act on that document.",
    )
    assert not env.doc.events
    _document(env, _as(A, groups=("Viewer",)), sessionId="s-scope", s3Uri="in/a.pdf")
    assert env.doc.events[-1]["s3Uri"] == "in/a.pdf"


# --- the language the web UI is in ----------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("route", ["agent", "document"])
def test_the_ui_language_reaches_the_processor(env, route):
    # The route bounds the value and passes it on; the processor decides whether
    # it is a translated UI language (idp_common.ui_language.resolve_ui_locale).
    if route == "agent":
        _agent(env, _as(A), sessionId="s-l", locale="fr-CA")
        (event,) = env.agent.events
    else:
        _document(env, _as(A), sessionId="s-l", s3Uri="s3://b/k", locale="fr-CA")
        (event,) = env.doc.events
    assert event["locale"] == "fr-CA"


@pytest.mark.unit
@pytest.mark.parametrize("model", ["AgentChatRequest", "DocumentChatRequest"])
def test_an_overlong_ui_language_is_refused_by_the_request_model(env, model):
    from pydantic import ValidationError

    request_model = getattr(env.app, model)
    assert request_model(prompt="hi").locale == ""
    with pytest.raises(ValidationError):
        request_model(prompt="hi", locale="x" * 36)


# --- what the agent route streams -------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("mark", [True, False])
def test_the_agent_route_streams_the_result_format_mark_on_the_final_message(
    env, monkeypatch, mark
):
    # The processor passes `result_format` on the final message only; the browser
    # reads it as `resultFormat` and searches the reply for a table or chart only
    # when it is true (see test_result_format_flag.py).
    sinks = []
    monkeypatch.setattr(env.agent, "set_sink", sinks.append)

    def _answer(event, _context):
        sink = sinks[0]
        sink(session_id=event["sessionId"], content="x", method="assistant_stream")
        sink(
            session_id=event["sessionId"],
            content="the answer",
            method="assistant_final_response",
            is_processing=False,
            tool_metadata=None,
            result_format=mark,
        )

    monkeypatch.setattr(env.agent, "handler", _answer)
    request = _Request(_as(A))
    payload = env.app.AgentChatRequest(prompt="hi", sessionId="s-rf")
    frames = _drain(_run(env.app.chat_agent(request, payload)))

    events = [
        json.loads(f.removeprefix("data: "))
        for f in (f if isinstance(f, str) else f.decode() for f in frames)
    ]
    by_type = {e["messageType"]: e for e in events}
    assert by_type["assistant_final_response"]["resultFormat"] is mark
    assert "resultFormat" not in by_type["assistant_stream"]
