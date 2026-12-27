# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Lightweight AppSync mutation handler for Chat-with-Document.

Two call paths hit this resolver:

1. **UI → mutation (method="chat")**: validates inputs, kicks off the long-running
   processor Lambda via async invoke, and returns a ``ChatDocumentMessage`` with
   ``status=QUEUED`` so the user sees an immediate ACK. The AppSync 30-second
   synchronous limit is no longer a problem because the real work runs out of
   band.

2. **Processor Lambda → mutation (method in {"assistant_status",
   "assistant_stream", "assistant_final", "assistant_error"})**: passes the
   message through so the AppSync subscription fan-out delivers it to the UI.
   The resolver does not invoke the processor again. Only an invocation with no
   identity at all is the processor's own; any other must carry a verifiable
   ``sub`` and is refused unless the owner registry already records that user as
   the session's owner. It never creates an owner record.

Model choice:
  * ``modelId`` must be one of the chat models the configuration schema offers,
    or the document's configured chat model; any other is refused with a 400
    before the processor is invoked (``idp_common.chat_models``).

RBAC:
  * All authenticated Cognito users can reach the mutation (schema-level
    ``@aws_cognito_user_pools @aws_iam``).
  * On first user message, the resolver records the caller's Cognito ``sub`` as
    the session owner in ``ChatSessionOwnersTable`` — the registry every chat
    path shares, since Agent Chat and Chat-with-Document store messages under
    the same session-id key. A message from a different user under that id is
    refused, as is a first message under an id that already has stored history
    and no owner (see ``chat_session_owner.py``).
  * The document the turn names must be one the caller may read: in their
    ``allowedConfigVersions`` scope, and not a Test Studio run's document for a
    caller without Test Studio. This resolver refuses any other with a 403 before
    the processor is invoked (``_check_document_access``), and the processor
    applies the scope again before calling Bedrock, resolved from the verified
    claims this resolver forwards as ``identity`` — see ``_forwarded_identity``
    here and ``_allowed_config_versions_for_event`` in
    ``chat_with_document_processor``.

Mirrors the pattern used by the ``agent_chat_resolver`` Lambda.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from datetime import datetime

import boto3
from botocore.exceptions import ClientError
from chat_session_owner import claim_chat_session, has_stored_messages

from idp_common import document_scope
from idp_common.chat_models import check_requested_chat_model_for_document
from idp_common.cognito_groups import groups_from_claim
from idp_common.ui_language import resolve_ui_locale

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_dynamodb = boto3.resource("dynamodb")
_lambda = boto3.client("lambda")

# Where this resolver recorded owners before ChatSessionOwnersTable existed. Read
# only, as the earlier evidence of owning a session (see chat_session_owner.py).
SESSIONS_TABLE = os.environ.get("CHAT_DOCUMENT_SESSIONS_TABLE", "")
OWNERS_TABLE = os.environ.get("CHAT_SESSION_OWNERS_TABLE", "")
MESSAGES_TABLE = os.environ.get("CHAT_MESSAGES_TABLE", "")
PROCESSOR_FUNCTION_ARN = os.environ.get("CHAT_DOCUMENT_PROCESSOR_FUNCTION_ARN", "")
DATA_RETENTION_DAYS = int(os.environ.get("DATA_RETENTION_DAYS", "365"))
# Read to find a document's configuration profile, whose chat model is one of
# the models a turn may name (idp_common.chat_models).
TRACKING_TABLE = os.environ.get("TRACKING_TABLE_NAME", "")
# Read for the caller's configuration scope (allowedConfigVersions), which the
# document a turn names must be in before the turn is accepted.
USERS_TABLE = os.environ.get("USERS_TABLE_NAME", "")

# Per-container cache of resolved scopes; only successful lookups are stored.
_user_scope_cache: dict = {}

# Methods that are published *by the processor*. When we see these, we should
# pass the message through for fan-out to subscribers but NOT invoke the
# processor again.
_PROCESSOR_METHODS = frozenset(
    {
        "assistant_status",
        "assistant_stream",
        "assistant_final",
        "assistant_error",
    }
)


def _now_iso() -> str:
    return datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _forwarded_identity(event: dict) -> dict | None:
    """Minimal ``identity`` to pass to the processor, or ``None`` if there is none.

    The processor resolves the caller's ``allowedConfigVersions`` itself, so it
    needs the caller's email — the only identifier that joins a Cognito principal
    to a UsersTable row, and the caller's groups, which decide whether a Test
    Studio run's document is withheld. Forward ONLY those claims: the processor
    logs its event, so the rest of the identity object (tokens, source IP) does not
    belong in its log group. Mirrors ``_forwarded_identity`` in
    ``agent_chat_resolver``, which forwards the same three claims for the same
    reason.

    The claims here are the ones API Gateway's Cognito authorizer verified —
    ``idp_common.api_adapter.normalize_event`` rebuilds ``identity`` from them and
    refuses an event that asserts a contradicting one.

    Returns ``None`` for an identity-less invocation (a direct
    ``lambda:InvokeFunction``, gated by IAM on the function ARN). That is the
    signal the processor reads to stand its scope check down; it is deliberately
    distinct from omitting the key, which the processor treats as a wiring
    regression and denies.

    Two claims are forwarded, because the processor looks a row up on either: the
    immutable Cognito ``sub``, via a pointer item, and the ``email``, via
    ``EmailIndex``. Neither is a fallback for the other — each goes only to the key
    space that indexes it — so forwarding both widens nothing, and the ``sub`` is
    what keeps the restriction working for a caller whose address has diverged from
    their row.

    ⚠️ **Each claim is forwarded as itself or as an empty string.** There is
    deliberately no fallback to another field when one is absent: the alternatives
    the adapter would offer — ``identity.username``, ``cognito:username`` — are not
    email addresses for every caller, and an identifier that is not an email
    matches no UsersTable row. The lookup would then return an empty page, which
    means "this user has no restriction". Forwarding an empty string instead makes
    the processor raise and **deny**, which is what a caller whose scope cannot be
    resolved is owed. An identity that is present but carries neither claim is
    therefore NOT the same as no identity at all, and must not collapse into it.

    An identity of an unusable *type* is treated the same way — forwarded as an
    empty email rather than as ``None``. Mapping it to ``None`` would be the
    mirror image of the fallback above: it would turn "this identity cannot be
    read" into "the transport verified nobody, proceed unrestricted", where the
    processor maps the same shape to a denial. Unreachable through the dispatcher,
    which builds the object itself, and kept consistent anyway so the two ends
    cannot disagree about what a broken identity means.
    """
    identity = event.get("identity")
    if identity is None:
        return None
    if not isinstance(identity, dict):
        return {"claims": {"email": "", "sub": "", "cognito:groups": []}}
    claims = identity.get("claims") or {}
    return {
        "claims": {
            "email": str(claims.get("email") or ""),
            "sub": str(claims.get("sub") or ""),
            # The processor withholds a Test Studio run's document from a caller
            # with no Test Studio group (idp_common.testrun_documents), so it reads
            # the groups too; without them every caller would be judged as having
            # none.
            "cognito:groups": groups_from_claim(claims.get("cognito:groups")),
        }
    }


class ResourceAccessDenied(PermissionError):
    """A refusal by a per-object control rather than by the caller's group.

    Declared locally because this Lambda's package does not carry ``idp_common``;
    the canonical class is ``idp_common.api_adapter.ResourceAccessDenied``, and the
    dispatcher recognises it by class name. Still a ``PermissionError``, so the
    caller sees 403 ``Unauthorized``.
    """


def _verified_sub(event: dict) -> str:
    """The caller's Cognito ``sub`` only — what a session's owner is recorded as."""
    identity = event.get("identity") or {}
    if not isinstance(identity, dict):
        return ""
    return str(identity.get("sub") or (identity.get("claims") or {}).get("sub") or "")


def _earlier_document_owner(session_id: str, caller_sub: str) -> bool:
    """Whether this resolver's earlier ownership table names the caller."""
    if not SESSIONS_TABLE:
        return False
    item = _dynamodb.Table(SESSIONS_TABLE).get_item(
        Key={"sessionId": session_id}
    ).get("Item")
    return bool(item) and item.get("ownerSub") == caller_sub


def _check_session_ownership(
    session_id: str, event: dict, *, allow_new: bool = True
) -> None:
    """Refuse a message under a session id another user owns.

    With ``allow_new`` (a chat turn, which stores a message), registers the id to
    the caller when nobody owns it and nothing is stored under it; without it (a
    processor-method publish, which stores nothing), the check writes no owner
    record: an id the registry does not already record the caller as owning is
    refused. An identity-less invocation is the IAM-gated backend
    path and is not checked. Fails **closed**: an unconfigured table, a caller
    with no ``sub``, or a DynamoDB error refuses the turn.
    """
    if event.get("identity") is None:
        return
    caller_sub = _verified_sub(event)
    if not (OWNERS_TABLE and MESSAGES_TABLE and caller_sub):
        logger.error("Cannot verify chat session ownership; refusing")
        raise ResourceAccessDenied(
            "Unauthorized: chat session ownership cannot be verified"
        )
    messages_table = _dynamodb.Table(MESSAGES_TABLE)
    try:
        owned = claim_chat_session(
            _dynamodb.Table(OWNERS_TABLE),
            session_id,
            caller_sub,
            expires_after=int(time.time()) + DATA_RETENTION_DAYS * 24 * 60 * 60,
            allow_new=allow_new,
            has_stored_messages=lambda: has_stored_messages(
                messages_table, session_id
            ),
            # A pass-through claims nothing: only an owner already recorded in
            # the registry is admitted.
            holds_earlier_record=(
                (lambda: _earlier_document_owner(session_id, caller_sub))
                if allow_new
                else (lambda: False)
            ),
        )
    except ClientError as e:
        logger.error("Could not verify session ownership: %s", e)
        raise ResourceAccessDenied(
            "Unauthorized: chat session ownership cannot be verified"
        ) from e
    if not owned:
        raise ResourceAccessDenied(
            "Unauthorized: this chat session belongs to another user"
        )


def _check_document_access(event: dict, object_key: str) -> None:
    """Refuse a turn on a document the caller may not read, as ``getDocument`` does.

    The caller's configuration scope must allow the document, and a caller without
    Test Studio is refused a Test Studio run's document; a key no document is
    tracked under is refused to either kind of caller, with the same message
    (``idp_common.document_scope.authorize_document_read``). An identity-less
    invocation is the IAM-gated backend path and is not checked, as the session
    check above does not check it.
    """
    if event.get("identity") is None:
        return
    document_scope.authorize_document_read(
        event,
        object_key,
        users_table_name=USERS_TABLE,
        dynamodb=_dynamodb,
        tracking_table=lambda: _dynamodb.Table(TRACKING_TABLE),
        cache=_user_scope_cache,
    )


def _build_response(
    session_id: str,
    role: str,
    content: str,
    method: str,
    status: str,
    model_id: str | None = None,
    is_processing: bool = True,
    timestamp: str | None = None,
) -> dict:
    return {
        "sessionId": session_id,
        "role": role,
        "content": content,
        "timestamp": timestamp or _now_iso(),
        "method": method,
        "status": status,
        "modelId": model_id or "",
        "isProcessing": is_processing,
    }


def handler(event, _context):  # noqa: ANN001
    """AppSync sendChatDocumentMessage resolver."""
    args = event.get("arguments", {}) or {}
    session_id = str(args.get("sessionId") or "").strip()
    if not session_id:
        raise ValueError("sessionId is required")

    method = str(args.get("method") or "chat").strip() or "chat"

    # --- Processor-originated publish: pass through ----------------------
    if method in _PROCESSOR_METHODS:
        # The owner check comes first, so a publish carrying a user identity can
        # only reach a session the registry already records that caller as
        # owning. It never creates an owner record.
        _check_session_ownership(session_id, event, allow_new=False)
        return _build_response(
            session_id=session_id,
            role=str(args.get("role") or "assistant"),
            content=str(args.get("content") or ""),
            method=method,
            status=str(args.get("status") or ""),
            model_id=args.get("modelId"),
            is_processing=bool(args.get("isProcessing"))
            if args.get("isProcessing") is not None
            else (method not in ("assistant_final", "assistant_error")),
            timestamp=args.get("timestamp"),
        )

    # --- User-initiated request (method="chat") --------------------------
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("prompt is required for method='chat'")
    if len(prompt) > 100_000:
        raise ValueError("prompt exceeds 100,000 character limit")

    s3_uri = str(args.get("s3Uri") or "").strip()
    if not s3_uri:
        raise ValueError("s3Uri is required for method='chat'")

    ui_model_id = str(args.get("modelId") or "").strip()
    # The language the caller's web UI is in: passed on only when it is exactly
    # one of the translated UI languages. The processor checks it again.
    locale = resolve_ui_locale(args.get("locale")) or ""

    # RBAC: ensure only the session's owner may continue the session.
    _check_session_ownership(session_id, event)

    # The document must be one the caller may read, decided here so that a turn on
    # a document getDocument refuses is refused with the same 403, rather than
    # accepted and answered later by the processor (which checks again).
    _check_document_access(event, s3_uri)

    # Only a model the chat panel offers: the schema's chat models or the
    # document's configured one. A ValueError here is the dispatcher's 400; the
    # processor applies the same check again before it calls Bedrock.
    # A withheld or untracked document was already refused above, so the groups
    # passed here only keep the two checks consistent; the processor applies the
    # same rule when it is invoked directly. An identity-less invocation (None) is
    # served without that rule, as the processor serves it.
    forwarded_identity = _forwarded_identity(event)
    check_requested_chat_model_for_document(
        ui_model_id,
        s3_uri,
        tracking_table=lambda: _dynamodb.Table(TRACKING_TABLE),
        caller_groups=None
        if forwarded_identity is None
        else groups_from_claim(forwarded_identity["claims"].get("cognito:groups")),
    )

    # Fire-and-forget invoke of the processor.
    if not PROCESSOR_FUNCTION_ARN:
        raise Exception(
            "CHAT_DOCUMENT_PROCESSOR_FUNCTION_ARN not configured on Lambda"
        )
    turn_id = str(uuid.uuid4())
    try:
        _lambda.invoke(
            FunctionName=PROCESSOR_FUNCTION_ARN,
            InvocationType="Event",
            Payload=json.dumps(
                {
                    "sessionId": session_id,
                    "turnId": turn_id,
                    "prompt": prompt,
                    "s3Uri": s3_uri,
                    "modelId": ui_model_id,
                    "locale": locale,
                    # The claims the caller was authenticated with, so the
                    # processor resolves their config-version scope from an
                    # identity a transport verified rather than from anything the
                    # request body asserted. The key must be present even when it
                    # is null: the processor denies a turn whose event carries no
                    # `identity` key at all, so a wiring regression here fails
                    # closed instead of quietly disabling the check.
                    "identity": forwarded_identity,
                }
            ).encode("utf-8"),
        )
        logger.info(
            "Dispatched chat-doc processor for sessionId=%s turnId=%s model=%s",
            session_id,
            turn_id,
            ui_model_id or "(from config)",
        )
    except ClientError as e:
        logger.error("Failed to invoke chat-doc processor: %s", e)
        raise Exception(f"Failed to start chat: {e}") from e

    # Return an immediate ACK so the UI can render the user's bubble and
    # start listening on the subscription. Processor will publish
    # subsequent status / streaming / final events.
    return _build_response(
        session_id=session_id,
        role="user",
        content=prompt,
        method="chat",
        status="QUEUED",
        model_id=ui_model_id,
        is_processing=True,
    )
