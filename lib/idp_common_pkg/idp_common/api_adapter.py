# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
API transport adapter for resolver Lambdas.

This module normalizes two event shapes into the one the resolver handlers expect:

1. The legacy AWS AppSync resolver shape — ``{"arguments": {...},
   "identity": {"claims": {...}, "username": ...}, "info": {"fieldName": ...}}``.
   AppSync was **removed** in release 0.6.0, so nothing produces this shape from a
   transport that authenticated the caller; what is left of it is covered in the
   second CRITICAL note below.
2. API Gateway with a Cognito authorizer — the deployed API is a REST API, whose
   Lambda proxy integration sends payload format 1.0 and puts claims at
   ``event["requestContext"]["authorizer"]["claims"]``; the HTTP API / JWT
   authorizer form (``...["authorizer"]["jwt"]["claims"]``) is read too. The
   request body carries ``{"arguments": {...}}``.

The migration off AppSync (which is unavailable in GovCloud and not
FedRAMP-compliant) reuses the existing resolver Lambdas unchanged; this adapter
normalizes the incoming event into the AppSync shape the handlers already
expect, then wraps the handler's return value into an HTTP API proxy response.

CRITICAL — ``cognito:groups`` shape
-----------------------------------
AppSync delivers ``cognito:groups`` as a JSON list (or a bare string for a
single group). The HTTP API JWT authorizer instead **flattens** the groups
array into a single space-joined, bracket-wrapped string, e.g.
``"[Admin Author]"`` (or ``"[]"`` when empty, or ``"Admin"`` for one group
depending on serialization). Every resolver's RBAC depends on ``cognito:groups``
being a *list*. :func:`_coerce_groups` restores it. Getting this wrong either
locks every user out or fails open — it is the single most important detail in
the AppSync migration and is covered by unit tests.

CRITICAL — an ``identity`` in the event is never authoritative
-------------------------------------------------------------
AppSync itself is gone (removed in 0.6.0), so nothing legitimate delivers a
resolver-shaped event over a transport that has already authenticated the user.
The only caller that can present one is a principal holding
``lambda:InvokeFunction`` directly on the function, and the ``identity`` it puts
in that payload is its own assertion — no signed token backs it. Passing it
through unchanged let such a caller state its own ``cognito:groups`` and have the
group check made against its own claim.

:func:`normalize_event` therefore applies one rule: **the principal the transport
verified wins, and an asserted one that contradicts it is refused rather than
silently preferred.** Where there is no verified principal to compare against, an
asserted identity cannot be honoured at all and is refused with
:class:`CallerIdentityRefused`. The chat streaming endpoint
(``src/lambda/chat_stream_processor/app.py``) goes further on its transport: it
takes the caller only from the Cognito ID token it verifies and ignores any
identity in the request body.

The one shape that still passes through is an event whose ``identity`` is
explicitly ``None``. Across this repository that is the established marker for a
service-to-service invocation gated by IAM on the function ARN rather than by
Cognito groups (``idp_common.testset_scope.is_direct_invoke``,
``_enforce_agent_chat_groups`` in ``src/lambda/agent_chat_processor``). Be precise
about what those consumers do with it: they do **not** evaluate it as an ungrouped
caller, they skip the Cognito group check altogether, because IAM on the function
ARN is the control instead. On the dispatcher path that is bounded — the
group-scoped operations in ``api_rbac_manifest.json`` deny a groupless caller, and
the ``IAM_ONLY`` ones deny outright — but the operations declared ``ANY`` do not
check groups at all (issue #979). So the thing an invocation could assert here is
the *absence* of an identity, not a group list. It is still passed through:
refusing it would break those backend paths, and rewriting a refused assertion to
``None`` instead would be worse than either —
it would promote a caller's failed assertion into the trusted-backend marker.
"""

import base64
import json
import logging
import os
import re
import uuid
from decimal import Decimal
from functools import wraps
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


class CallerIdentityRefused(PermissionError):
    """A caller-supplied ``identity`` was refused instead of being honoured.

    Raised when an event carries its own ``identity`` object and either
    contradicts the principal the transport verified, or arrives with no verified
    principal at all — in which case there is nothing that could establish the
    claim, so the authorization decision is refused rather than made from it.

    A subclass of :class:`PermissionError` so every existing mapping treats it as
    an authorization denial: the dispatcher and :func:`api_resolver` both turn a
    ``PermissionError`` into HTTP 403 with ``errorType: "Unauthorized"``.

    The chat streaming endpoint needs no equivalent: it reads the caller only
    from the ID token it verifies, so there is no asserted identity to reconcile.
    """


class ResourceNotFound(Exception):
    """A resource the caller named does not exist.

    Mapped to HTTP **404** with ``errorType: "ResourceNotFound"`` by both of the
    exception mappings at this boundary: :func:`api_resolver` below, and the
    dispatcher in ``nested/api-resolvers/src/lambda/http_api_dispatcher/index.py``.

    The dispatcher recognises it by **class name**, because a resolver reached
    through ``lambda:Invoke`` surfaces its exception as the ``errorType`` string in
    the invoke response and the class object never crosses that boundary. A
    resolver Lambda that does not depend on ``idp_common`` may therefore declare
    its own ``ResourceNotFound`` locally and get the same mapping — which is what
    three of the feature-platform Lambdas already do for ``AuthorizationError``.
    This class is the canonical one; prefer importing it.

    ⚠️ The ``errorType`` is deliberately **not** ``"NotFound"``. The dispatcher
    already answers 404 ``errorType: "NotFound"`` for an operation that is
    declared but not routable in this deployment (a feature-flagged-off resolver),
    and two consumers act on that distinction: the live RBAC harness probes a
    conditional operation as Admin and reads a 404 as "this feature is disabled,
    skip the row", and the UI renders the two differently. Collapsing them would
    make a missing *object* look like a missing *deployment*, which in the
    harness's case silently converts an authorization assertion into a skip.

    Raising this for a resource the caller does not have access to leaks nothing
    extra here: every operation that can raise it has already passed the
    dispatcher's group check and the resolver's own scope check, so the caller is
    entitled to know whether the id exists. Where that is not true — an object
    whose existence is itself privileged — refuse with ``PermissionError`` before
    the lookup, as ``get_file_contents_resolver`` does for its bucket allow-list.
    """


class ResourceAccessDenied(PermissionError):
    """A refusal by a **per-object** control, not by the caller's group.

    The caller holds a group the operation admits — they passed the dispatcher's
    field-level floor and the resolver's own group check — and were then refused
    because of the *object* they named: a bucket outside the deployment's
    allow-list, a key outside their configuration-profile scope, a chat session
    they do not own, a document selection that is unfinished or out of scope.

    A subclass of :class:`PermissionError`, so the status and the body the client
    sees are unchanged: **403** with ``errorType: "Unauthorized"``. What changes is
    that the dispatcher can label *which control* refused, in
    ``errors[0].authzControl``.

    WHY A SEPARATE CLASS IS NEEDED AT ALL
    -------------------------------------
    Both layers refuse with ``PermissionError``, and the dispatcher maps both to the
    same 403 with the same ``errorType``. So ``403/Unauthorized`` means two opposite
    things — "this caller's **group** does not admit this operation" and "this
    caller's group was fine and the **object** was refused" — and nothing in the
    response told them apart. For the live RBAC harness those are opposite verdicts
    about the control under test: the first is the group floor working (or, for a
    caller the policy admits, failing), the second says nothing about the group
    floor either way. Eight cells of the group matrix read the second as the first
    and reported it as a hard authorization failure (issue #1308).

    The message prose cannot carry the distinction. Resolver group refusals are
    worded ``"Unauthorized: <op> requires <groups> group"``, but so are several
    per-object ones — ``"Unauthorized: session not found for this user."``,
    ``"Unauthorized: your configuration scope could not be verified"`` — and one
    that is not an authorization refusal at all
    (``"Unauthorized: uploads are not configured for this deployment."``). Matching
    on prose would classify by the sentence a resolver author happened to write.

    RECOGNISED BY CLASS NAME, like :class:`ResourceNotFound`
    -------------------------------------------------------
    A resolver reached through ``lambda:Invoke`` surfaces its exception as the
    ``errorType`` **string** in the invoke response; the class object never crosses
    that boundary. A resolver Lambda with no ``idp_common`` dependency may therefore
    declare its own ``ResourceAccessDenied`` locally and get the same mapping. This
    class is the canonical one; prefer importing it.

    FAIL-CLOSED FOR THE HARNESS
    ---------------------------
    An **unlabelled** resolver refusal is read as the strict verdict, not the
    lenient one: the harness treats a 403 it cannot positively attribute to a
    per-object control as a group refusal, so forgetting to raise this class costs
    a visible failure rather than a silent pass. The polarity has to be this way
    round — defaulting to "resource" would let a genuine group-check regression in a
    resolver read as a known coverage gap.
    """


class ReportedServerError(RuntimeError):
    """A server-side fault whose message the resolver wrote for the caller.

    Mapped to HTTP **500** with ``errorType: "InternalError"`` and the message
    passed through **verbatim**, by :func:`api_resolver` below and by the
    dispatcher in ``nested/api-resolvers/src/lambda/http_api_dispatcher/index.py``.
    Every other unexpected exception reaches the caller as
    :func:`internal_error_payload` instead: a generic message and a request id, with
    the exception text kept in the log, because an unexpected exception's text is
    not written for a reader and routinely names internal resources (an AWS
    authorization message names the role and resource ARNs).

    Raise this only with a message you composed for the person who made the call,
    which names no internal identifier, for a fault they need the detail of to act
    on — ``deleteDocument`` reports which documents could not be completely deleted
    and why, with ARNs redacted. For a refusal, raise ``PermissionError``,
    ``ValueError`` or :class:`ResourceNotFound` instead, which map to 403, 400 and
    404 with their messages intact.

    Recognised by **class name**, like :class:`ResourceNotFound`: a resolver reached
    through ``lambda:Invoke`` surfaces its exception as the ``errorType`` string, so
    a resolver with no ``idp_common`` dependency may declare its own class of this
    name. A subclass of ``RuntimeError`` so code catching that still catches it.
    """


#: The message an unexpected server error reaches the caller with. The request id
#: is the one the dispatcher logs the full error under.
INTERNAL_ERROR_MESSAGE = "An unexpected server error occurred. Request ID: {request_id}"


def request_id_of(context: Any, event: Optional[Dict[str, Any]] = None) -> str:
    """The id an operator finds this invocation's log lines by.

    The Lambda request id when there is a context (it prefixes every line this
    invocation logs), else API Gateway's request id from the event, else a fresh
    one, so a response never carries an empty reference.
    """
    request_id = getattr(context, "aws_request_id", None)
    if isinstance(request_id, str) and request_id:
        return request_id
    request_context = (event or {}).get("requestContext") or {}
    request_id = (
        request_context.get("requestId") if isinstance(request_context, dict) else None
    )
    if isinstance(request_id, str) and request_id:
        return request_id
    return str(uuid.uuid4())


def caller_safe_error_summary(exc: BaseException) -> str:
    """A short description of an unexpected exception that names nothing internal.

    For a result that reports one failure among several — a document a batch
    operation could not process — where a request id per item would be noise. An
    AWS SDK error is described by its error code (``AccessDeniedException``,
    ``ConditionalCheckFailedException``), which says what kind of failure it was;
    its message is what names the role and the resource, so it is left out. Any
    other exception is described by its class. Log the exception where it is caught.

    Read without importing botocore: a ``ClientError`` carries the code in
    ``response["Error"]["Code"]``, and ``idp_common``'s own wrapped errors carry it
    as ``error_code``.
    """
    response = getattr(exc, "response", None)
    code = None
    if isinstance(response, dict):
        code = (response.get("Error") or {}).get("Code")
    code = code or getattr(exc, "error_code", None)
    if isinstance(code, str) and code:
        return f"an AWS call returned {code}"
    return f"an unexpected {type(exc).__name__}"


def caller_safe_error_message(
    exc: BaseException,
    *,
    operation: str,
    context: Any = None,
    event: Optional[Dict[str, Any]] = None,
) -> str:
    """Log an unexpected exception in full and return the message a caller may see.

    For a resolver that reports a failure **in its result** rather than by raising
    — ``{"success": False, "error": ...}`` with HTTP 200 — so the dispatcher's
    exception mapping, which already keeps unexpected exception text out of a 500
    body, never sees it. The text of an AWS SDK exception names the assumed role,
    the account and the resource it was refused on, and a traceback names source
    paths; neither is written for the person who made the call. The full detail,
    with the traceback, goes to the log under a request id, and the caller gets the
    same generic message and id a 500 carries, so an operator can find the line.

    Use this only in the arm that catches an *unexpected* exception. A refusal of
    the caller's input is reported with its own message, by raising ``ValueError``
    (400) or returning a message written for the caller, as before.
    """
    request_id = request_id_of(context, event)
    logger.error(
        "%s failed (request %s): %s: %s",
        operation,
        request_id,
        type(exc).__name__,
        exc,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return INTERNAL_ERROR_MESSAGE.format(request_id=request_id)


def caller_error_text(
    exc: BaseException,
    *,
    operation: str,
    context: Any = None,
    event: Optional[Dict[str, Any]] = None,
) -> str:
    """The text a result may carry for ``exc``, chosen by its type.

    A ``ValueError`` is this codebase's refusal of the caller's input — the
    dispatcher maps a resolver's ``ValueError`` to 400 with its message intact — so
    its message is returned as written. Anything else is unexpected and gets
    :func:`caller_safe_error_message`: logged in full, reported as a request id.
    """
    if isinstance(exc, ValueError):
        logger.warning("%s refused: %s", operation, exc)
        return str(exc)
    return caller_safe_error_message(
        exc, operation=operation, context=context, event=event
    )


def internal_error_payload(request_id: str) -> Dict[str, Any]:
    """The 500 body for an unexpected server error: no exception text, an id."""
    return {
        "errors": [
            {
                "message": INTERNAL_ERROR_MESSAGE.format(request_id=request_id),
                "errorType": "InternalError",
                "requestId": request_id,
            }
        ]
    }


class _DecimalEncoder(json.JSONEncoder):
    """Encode DynamoDB ``Decimal`` values as int/float for JSON responses."""

    def default(self, obj: Any) -> Any:
        if isinstance(obj, Decimal):
            return int(obj) if obj % 1 == 0 else float(obj)
        return super().default(obj)


def _coerce_groups(groups: Any) -> List[str]:
    """Normalize a ``cognito:groups`` claim into a list of group names.

    Handles every shape we have observed across authorizer types:
    - ``None`` / missing                          -> ``[]``
    - list (AppSync)                               -> unchanged (stringified)
    - ``"Admin"`` (single group)                   -> ``["Admin"]``
    - ``"Admin,Author"`` (REST API Cognito authorizer, comma-joined) -> ``["Admin", "Author"]``
    - ``"[Admin Author]"`` (HTTP API JWT authorizer flattened array) -> ``["Admin", "Author"]``
    - ``"[]"`` (empty bracketed)                   -> ``[]``
    - ``'["Admin","Author"]'`` (JSON-encoded list) -> ``["Admin", "Author"]``
    """
    if groups is None:
        return []
    if isinstance(groups, list):
        return [str(g) for g in groups]
    if isinstance(groups, str):
        s = groups.strip()
        if not s:
            return []
        # Bracket-wrapped form from the HTTP API JWT authorizer.
        if s.startswith("[") and s.endswith("]"):
            inner = s[1:-1].strip()
            if not inner:
                return []
            # Try JSON first (handles '["Admin","Author"]'), then fall back to
            # the authorizer's space-separated, unquoted form ('[Admin Author]').
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    return [str(g) for g in parsed]
            except (ValueError, TypeError):
                pass
            return [g.strip().strip('"') for g in inner.split() if g.strip()]
        # REST API Cognito User Pools authorizer joins groups with commas (and
        # may use newlines/spaces). Split on any of those.
        if any(sep in s for sep in (",", "\n", " ")):
            return [g.strip().strip('"') for g in re.split(r"[,\n ]+", s) if g.strip()]
        # Bare single group name.
        return [s]
    # Unknown type — best effort.
    return [str(groups)]


def _is_appsync_event(event: Dict[str, Any]) -> bool:
    """An AppSync resolver event always carries ``arguments`` and ``identity``.

    A true answer says only that the event has the *shape* AppSync used, not that
    anything authenticated the caller — AppSync was removed in 0.6.0, so nothing
    but a direct ``lambda:InvokeFunction`` produces this shape now. See
    :func:`normalize_event` for what is done with the ``identity`` it carries.
    """
    return isinstance(event, dict) and "arguments" in event and "identity" in event


def _verified_claims(event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The claim set the transport verified for this request, or ``None``.

    This is the ONLY trustworthy source of ``cognito:groups`` on the API path: API
    Gateway's Cognito authorizer validates the token and writes the claims into
    the request context, which a caller cannot reach from the request body. That
    holds for a caller arriving through the gateway. A principal invoking this
    function directly builds the whole payload, request context included, so for
    that caller nothing here establishes provenance -- the control on that path is
    IAM on the function ARN, not this function.

    Both authorizer shapes are read, because both occur: a REST API's Lambda proxy
    integration (payload format 1.0, which is what this solution deploys) puts
    them at ``requestContext.authorizer.claims``, while an HTTP API JWT authorizer
    (payload format 2.0) puts them at ``requestContext.authorizer.jwt.claims``.
    ``None`` means the event carries no authorizer context at all — i.e. it did not
    arrive through the gateway.
    """
    rc = event.get("requestContext") if isinstance(event, dict) else None
    if not isinstance(rc, dict):
        return None
    authorizer = rc.get("authorizer")
    if not isinstance(authorizer, dict):
        return None
    jwt_claims = (authorizer.get("jwt") or {}).get("claims")
    if isinstance(jwt_claims, dict) and jwt_claims:
        return jwt_claims
    claims = authorizer.get("claims")
    if isinstance(claims, dict) and claims:
        return claims
    return None


def _presented_id_token(event: Dict[str, Any]) -> str:
    """The raw ID token the request presented in its ``Authorization`` header.

    The REST API's Cognito authorizer reads this header
    (``IdentitySource: method.request.header.Authorization``) and validates the token
    before the dispatcher runs; the web UI and the SDK send the token bare, and a
    ``Bearer`` prefix is accepted as well. Header names are matched without regard
    to case, because a REST API passes them as the client spelled them and an HTTP
    API lower-cases them. ``""`` when there is no such header.

    The value is a credential: it is put in the resolver event as
    ``identity.idToken`` (see :func:`normalize_event`) and must never be logged.
    """
    headers = event.get("headers") if isinstance(event, dict) else None
    if not isinstance(headers, dict):
        return ""
    for name, value in headers.items():
        if isinstance(name, str) and name.lower() == "authorization":
            if not isinstance(value, str):
                return ""
            value = value.strip()
            if value[:7].lower() == "bearer ":
                value = value[7:].strip()
            return value
    return ""


def _principal_names(claims: Dict[str, Any]) -> List[str]:
    """Every identifier a claim set offers for the principal it describes.

    Resolvers key per-object scope off ``identity.username`` and ``identity.sub``
    interchangeably (the AppSync convention was email in ``username``), so a
    comparison has to accept any of them as naming the same principal.
    """
    return [
        str(v)
        for v in (
            claims.get("sub"),
            claims.get("email"),
            claims.get("cognito:username"),
            claims.get("username"),
        )
        if v
    ]


def _refuse_if_contradicts_verified(
    asserted: Any, verified_claims: Dict[str, Any]
) -> None:
    """Refuse an asserted identity that disagrees with the verified principal.

    The verified claims win either way — :func:`normalize_event` rebuilds the
    identity from them and never reads the asserted object. This raises so that a
    disagreement is a refusal rather than a silent discard: an asserted identity
    that names a different principal, or claims a group the token does not carry,
    is never a legitimate request, and answering it with the verified caller's own
    (lesser) permissions would hide the attempt.
    """
    if not isinstance(asserted, dict):
        raise CallerIdentityRefused(
            "Unauthorized: the event asserts an identity of type "
            f"{type(asserted).__name__}, which cannot be reconciled with the "
            "identity the transport verified"
        )

    asserted_claims = asserted.get("claims")
    if not isinstance(asserted_claims, dict):
        asserted_claims = {}

    extra_groups = set(_coerce_groups(asserted_claims.get("cognito:groups"))) - set(
        _coerce_groups(verified_claims.get("cognito:groups"))
    )
    if extra_groups:
        raise CallerIdentityRefused(
            "Unauthorized: the event asserts group membership the verified token "
            f"does not carry ({sorted(extra_groups)})"
        )

    verified_names = set(_principal_names(verified_claims))
    asserted_names = set(_principal_names(asserted_claims)) | set(
        _principal_names(asserted)
    )
    conflicting = asserted_names - verified_names
    if conflicting:
        raise CallerIdentityRefused(
            "Unauthorized: the event asserts a caller identity that does not "
            "match the identity the transport verified"
        )


def _parse_body(event: Dict[str, Any]) -> Dict[str, Any]:
    """Parse the HTTP API request body into a dict, handling base64 encoding.

    A non-object JSON body (list/scalar) is wrapped so callers always get a dict.
    """
    body = event.get("body")
    if body is None:
        return {}
    if event.get("isBase64Encoded"):
        try:
            body = base64.b64decode(body).decode("utf-8")
        except Exception:  # noqa: BLE001 - tolerate malformed input
            logger.warning("Failed to base64-decode request body")
            return {}
    if isinstance(body, dict):
        return body  # already parsed (e.g. tests)
    if isinstance(body, list):
        return {"arguments": body}
    try:
        parsed = json.loads(body) if body else {}
    except (ValueError, TypeError):
        logger.warning("Request body is not valid JSON")
        return {}
    if isinstance(parsed, dict):
        return parsed
    return {"arguments": parsed}


def _field_from_event(event: Dict[str, Any]) -> str:
    """Resolve the GraphQL field name for an HTTP API event.

    Routes are ``POST /op/{field}``, and the REST API declares
    ``method.request.path.field: true``, so ``pathParameters`` is what this
    resolves from in practice. The raw-path fallback only covers event shapes that
    carry no path parameters (a payload-2.0 event, a hand-built local invoke).

    The field name is deliberately NOT read from the request body: the body is
    caller-controlled, and a second route into operation selection would be a
    second thing every authorization check has to agree about.
    """
    path_params = event.get("pathParameters") or {}
    if path_params.get("field"):
        return path_params["field"]
    rc = event.get("requestContext") or {}
    raw_path = (rc.get("http") or {}).get("path") or event.get("rawPath") or ""
    if raw_path:
        seg = raw_path.rstrip("/").rsplit("/", 1)[-1]
        if seg and seg != "op":
            return seg
    return ""


def normalize_event(event: Dict[str, Any]) -> Dict[str, Any]:
    """Return an AppSync-shaped event whose ``identity`` is one the transport proved.

    Gateway events (a REST proxy event with a Cognito authorizer, or an HTTP API
    payload-v2.0 event with a JWT authorizer) are converted to ``{"arguments",
    "identity", "info"}`` with ``identity`` built from the **verified** claims and
    ``identity.claims['cognito:groups']`` restored to a list.

    ``identity.idToken`` is the raw ID token from the request's ``Authorization``
    header, which the gateway's authorizer validated (``""`` when the event carries
    no verified claims). Most resolvers ignore it; one that must not trust
    ``identity.claims`` from its invoker — because ``lambda:InvokeFunction`` on it is
    enough to write them — verifies this token itself with
    :func:`idp_common.cognito_id_token.verify_id_token` and reads the caller from the
    verified claims. It is a credential and must never be logged.

    An event that carries its own ``identity`` is handled by the rule in this
    module's docstring, and only these three things can happen to it:

    * ``identity`` is explicitly ``None`` and no verified claims accompany it —
      the IAM-gated service-to-service invocation. Passed through unchanged; it
      asserts no groups. Note what the consumers do with that: a group-scoped
      operation denies it, while an operation declared ``ANY`` and several
      resolver-level checks skip the Cognito check entirely rather than failing
      it, IAM on the function ARN being the control on that path.
    * Verified claims are present — they win, the identity is rebuilt from them,
      and the asserted object is refused if it contradicts them
      (:func:`_refuse_if_contradicts_verified`).
    * Neither — an asserted identity with nothing that could establish it. Refused
      with :class:`CallerIdentityRefused`, which the dispatcher and
      :func:`api_resolver` render as 403.

    :raises CallerIdentityRefused: for the two refusal cases above. It subclasses
        ``PermissionError``, so callers that already map authorization denials need
        no new branch.
    """
    verified = _verified_claims(event)

    if _is_appsync_event(event):
        # The key is present by definition of the shape, so an explicit null is
        # distinguishable from an absent key here — and the two mean different
        # things: null is the IAM-gated service-to-service marker.
        asserted = event["identity"]
        if verified is None:
            if asserted is None:
                return event
            logger.warning(
                "Refusing an event that asserts its own identity with no verified "
                "claims to support it (a direct invocation cannot choose its own "
                "Cognito groups)"
            )
            raise CallerIdentityRefused(
                "Unauthorized: this invocation asserts a caller identity that no "
                "transport verified"
            )
        _refuse_if_contradicts_verified(asserted, verified)
        # Fall through: the identity below is rebuilt from the verified claims, so
        # the asserted object is never read even when it agreed.

    rc = event.get("requestContext") or {}
    jwt_claims = verified or {}

    groups = _coerce_groups(jwt_claims.get("cognito:groups"))
    username = jwt_claims.get("cognito:username") or jwt_claims.get("sub") or ""
    email = jwt_claims.get("email") or username

    body = _parse_body(event)
    # The thin REST client posts {"arguments": {...}}; tolerate a bare body too.
    arguments = body.get("arguments") if isinstance(body, dict) else None
    if arguments is None:
        arguments = body if isinstance(body, dict) else {}

    field = _field_from_event(event)

    # Rebuild a claims dict with the normalized (list) groups so downstream RBAC
    # reads the same shape it always has under AppSync.
    normalized_claims = dict(jwt_claims)
    normalized_claims["cognito:groups"] = groups

    return {
        "arguments": arguments,
        "identity": {
            "claims": normalized_claims,
            "username": email,  # AppSync uses email as identity.username
            "sub": jwt_claims.get("sub", ""),
            "sourceIp": (rc.get("http") or {}).get("sourceIp"),
            # The raw ID token the authorizer validated, for a resolver that
            # verifies the caller itself rather than trusting ``claims`` (the
            # Workflow API does: a direct invoke can write any ``claims``, but not
            # a token the user pool signed). Only when the gateway verified the
            # request; ``""`` otherwise. A credential: never log it. Resolvers
            # that log their event use ``sanitize_event_for_logging``, which
            # redacts the whole ``identity`` subtree.
            "idToken": _presented_id_token(event) if verified is not None else "",
        },
        "info": {"fieldName": field},
        # Preserve the original event for handlers that need raw HTTP context.
        "_httpApiEvent": event,
    }


def _http_response(status: int, payload: Any) -> Dict[str, Any]:
    """Build an HTTP API (proxy) response with JSON body, CORS + security headers.

    CORS `Access-Control-Allow-Origin` defaults to `*`: the UI's fetch sends NO
    credentials/cookies (only a Bearer JWT in the Authorization header — see
    src/ui/src/api/rest-client.ts), so a wildcard is valid and cannot be combined
    with credentials, and it avoids a CloudFront->API-stack CloudFormation
    dependency cycle (CloudFront's origin IS this API). ZAP flags the `*` as
    "Cross-Domain Misconfiguration"; it is safe here for that reason.

    CORS_ALLOW_ORIGIN is a CODE-LEVEL HOOK, not a wired stack parameter — the
    dispatcher template does not set this env var, so a stock deployment always
    gets `*`. It exists for forks / manual overrides that pin the dispatcher
    Lambda's env. NOTE: even when set, this only changes the /op POST responses;
    the OPTIONS preflight + gateway-response CORS headers (CloudFormation-static)
    still emit `*`. A `*` preflight still admits a locked-down origin, so this is
    functionally fine, but it is NOT a full API-wide origin lockdown.

    Security headers (X-Content-Type-Options, Strict-Transport-Security,
    X-Frame-Options, Referrer-Policy) mirror the CloudFront ResponseHeadersPolicy
    that fronts the SPA — added here too so a client hitting the execute-api
    endpoint directly still gets them (ZAP scans that endpoint, not CloudFront).
    """
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": os.environ.get("CORS_ALLOW_ORIGIN", "*"),
            "Access-Control-Allow-Headers": "Authorization,Content-Type",
            "Access-Control-Allow-Methods": "POST,OPTIONS",
            # Security headers (defense-in-depth for direct execute-api access;
            # CloudFront already sets these for the browser-facing SPA origin).
            "X-Content-Type-Options": "nosniff",
            "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "strict-origin-when-cross-origin",
        },
        "body": json.dumps(payload, cls=_DecimalEncoder),
    }


def api_resolver(fn: Callable[[Dict[str, Any], Any], Any]) -> Callable:
    """Decorator that makes an AppSync resolver handler dual-transport.

    - Normalizes the event (AppSync passthrough / HTTP API conversion).
    - For HTTP API invocations, wraps the return value into an HTTP proxy
      response and maps exceptions to status codes:
        * ``PermissionError``           -> 403
        * ``ValueError`` / ``KeyError`` -> 400
        * ``ResourceNotFound``          -> 404
        * ``ReportedServerError``       -> 500, message passed through
        * anything else                 -> 500, a generic message and a request
          id; the exception text goes to the log only
      The error body matches the GraphQL shape the UI already parses:
      ``{"errors": [{"message": ..., "errorType": ...}]}``.
    - For a resolver-shaped (direct) invocation, returns the handler result
      unchanged and lets exceptions propagate — including the
      :class:`CallerIdentityRefused` that :func:`normalize_event` raises for an
      invocation asserting its own identity, which surfaces to the invoker as a
      function error rather than as a 200.
    """

    @wraps(fn)
    def wrapper(event: Dict[str, Any], context: Any = None) -> Any:
        is_http = not _is_appsync_event(event)
        if not is_http:
            return fn(normalize_event(event), context)

        try:
            result = fn(normalize_event(event), context)
        except PermissionError as e:
            logger.warning("Authorization denied: %s", e)
            return _http_response(
                403, {"errors": [{"message": str(e), "errorType": "Unauthorized"}]}
            )
        except ResourceNotFound as e:
            # Logged at warning, not error: a caller naming an id that does not
            # exist is an ordinary outcome, and routing it through the 500 arm is
            # what put deliberate not-found responses into the monitored 5xx rate.
            logger.warning("Not found: %s", e)
            return _http_response(
                404,
                {"errors": [{"message": str(e), "errorType": "ResourceNotFound"}]},
            )
        except (ValueError, KeyError) as e:
            logger.warning("Bad request: %s", e)
            return _http_response(
                400, {"errors": [{"message": str(e), "errorType": "BadRequest"}]}
            )
        except ReportedServerError as e:
            request_id = request_id_of(context, event)
            logger.error(
                "Resolver error (request %s): %s", request_id, e, exc_info=True
            )
            return _http_response(
                500,
                {
                    "errors": [
                        {
                            "message": str(e),
                            "errorType": "InternalError",
                            "requestId": request_id,
                        }
                    ]
                },
            )
        except Exception as e:  # noqa: BLE001 - surface as 500 to the client
            request_id = request_id_of(context, event)
            logger.error(
                "Resolver error (request %s): %s", request_id, e, exc_info=True
            )
            return _http_response(500, internal_error_payload(request_id))
        return _http_response(200, result)

    return wrapper
