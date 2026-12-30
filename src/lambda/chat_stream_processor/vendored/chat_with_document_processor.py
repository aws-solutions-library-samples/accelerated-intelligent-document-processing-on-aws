# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Long-running Chat-with-Document processor.

Invoked asynchronously by ``send_chat_document_message_resolver``. Does the
heavy lifting that cannot fit inside AppSync's 30-second synchronous resolver
budget:

  1. Looks up the document in the TrackingTable (to get ``ConfigVersion``).
  2. Enforces RBAC ``allowedConfigVersions`` scope for callers whose identity a
     transport verified, failing CLOSED when the scope cannot be looked up. A
     transport that verified no caller identity stands the check down, and says
     so per turn in the log (see ``_allowed_config_versions_for_event``).
  3. Loads the ``chat`` section from the document's config version via
     ``idp_common.config.get_config``.
  4. Fetches the full document text from S3 (cached per-document under
     ``<objectKey>/summary/fulltext.txt``). An empty cached object, one
     written before the document's current run, or one missing pages counts as
     missing. A turn
     writes the cache only for a ``COMPLETED`` document whose every page's text
     it read, with a conditional put that cannot overwrite a copy written in the
     meantime, and a turn with no readable page text says so instead of
     querying the model.
  5. Invokes Bedrock via the Converse Stream API and publishes incremental
     token deltas (``assistant_stream``) to the AppSync subscription with
     light throttling (~200 ms / 200-char batches) so the UI can render the
     answer as it's generated.
     When the profile's chat model is ``LambdaHook``, the turn goes to the
     profile's hook instead (``idp_common.chat_models.invoke_chat_lambda_hook``),
     whatever model the request names, and the reply arrives in one piece. With
     ``chat.enabled`` false the turn is refused.
  6. Publishes status updates (``LOADING_DOCUMENT``, ``CALLING_MODEL``,
     ``STREAMING``) and a final ``assistant_final`` event with the full
     accumulated text.

Errors are caught and published as ``assistant_error`` so the UI can render
them inline instead of leaving the user with a spinning wheel.
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from idp_common.api_adapter import caller_safe_error_message
from idp_common.bedrock.client import (
    ASTRA_EFFORT_LEVELS,
    CLAUDE_EFFORT_LEVELS,
    GROK_EFFORT_LEVELS,
    is_astra_model,
    is_claude_effort_model,
    is_grok_model,
    strips_sampling_params,
)
from idp_common.bedrock.guardrail import guardrail_config_from_env
from idp_common.bedrock.model_utils import parse_model_id
from idp_common.bedrock.openai_responses import is_openai_responses_model
from idp_common.chat_models import (
    CHAT_DISABLED_MESSAGE,
    CHAT_HOOK_ARN_MISSING_MESSAGE,
    LAMBDA_HOOK_MODEL,
    chat_enabled,
    chat_lambda_hook_arn,
    check_requested_chat_model,
    invoke_chat_lambda_hook,
    load_offered_chat_models,
)
from idp_common.cognito_groups import groups_from_claim
from idp_common.config import get_config
from idp_common.config_scope import (
    STRICT_UNSCOPED_DENY,
    normalize_scope,
    scope_allows,
    unscoped_is_denied,
)
from idp_common.document_scope import hides_test_run_document
from idp_common.regional_models import CHAT_MODEL_ID, regional_default
from idp_common.stored_pages import expand_stored_item
from idp_common.ui_language import language_instruction
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_s3 = boto3.client("s3")
_dynamodb = boto3.resource("dynamodb")
_bedrock_runtime = None  # Lazily created in the target region


DEFAULT_SYSTEM_PROMPT = (
    "You are an assistant that answers questions about the attached document "
    "text. If you don't know the answer, say so. Do not invent information. "
    "Respond in plain text, not JSON."
)

# Streaming throttle: publish a delta at most every ``STREAM_FLUSH_INTERVAL_S``
# seconds OR once the pending buffer crosses ``STREAM_FLUSH_CHAR_THRESHOLD``
# characters — whichever happens first. Keeps AppSync mutation rate well under
# throttling limits without making the UI feel choppy.
STREAM_FLUSH_INTERVAL_S = 0.2
STREAM_FLUSH_CHAR_THRESHOLD = 200


# --- Emission sink -------------------------------------------------------
#
# All status / delta / final / error events flow through ``_emit`` rather than
# being hard-wired to any transport. The chat always runs behind the streaming
# Lambda Function URL endpoint (``chat_stream_processor``), which injects a sink
# via ``set_sink`` that writes SSE ``data: {json}`` chunks to the HTTP response
# stream. If no sink is installed, events are dropped with a warning — there is
# no AppSync fallback.
#
# A sink is any callable with the ``_emit`` keyword signature below.
_active_sink = None  # type: ignore[var-annotated]


def set_sink(sink) -> None:  # noqa: ANN001
    """Install the emission sink (used by the streaming endpoint).

    Pass ``None`` to clear the installed sink.
    """
    global _active_sink
    _active_sink = sink


# --- Non-streaming persistence (GovCloud poll path) ----------------------
#
# In commercial regions the browser streams the answer live over the Lambda
# Function URL, and this processor never needs to persist chat messages. In
# GovCloud (no Lambda Function URLs) the UI instead POLLS getChatMessages, so
# the final assistant message must be written to the ChatMessages table.
#
# IMPORTANT: this is gated on there being NO active emission sink. The streaming
# endpoint (chat_stream_processor) installs a sink via set_sink() before calling
# the handler; the async/poll path (send_chat_document_message_resolver -> Event
# invoke) does NOT. So persistence runs ONLY on the non-streaming path — commercial
# streaming deployments keep their prior behavior (no server-side doc-chat message
# storage). We gate on the sink rather than CHAT_MESSAGES_TABLE because BOTH the
# streaming and standalone functions have that env var set, so it alone would not
# distinguish the two paths.
_CHAT_MESSAGES_TABLE = os.environ.get("CHAT_MESSAGES_TABLE") or ""
_DATA_RETENTION_DAYS = int(os.environ.get("DATA_RETENTION_DAYS", "365"))


def _persist_chat_messages(session_id: str, prompt: str, assistant_text: str) -> None:
    """Write the user prompt + final assistant reply to the ChatMessages table.

    Keyed by ``PK=sessionId`` / ``SK=<iso timestamp>`` — the same shape
    getChatMessages queries and returns in chronological order. Best-effort:
    never raises (a persistence failure must not fail the chat turn).

    No-op when an emission sink is active (i.e. running behind the streaming
    endpoint), so only the non-streaming/poll path persists.
    """
    if _active_sink is not None:
        return
    if not _CHAT_MESSAGES_TABLE or not session_id:
        return
    try:
        table = _dynamodb.Table(_CHAT_MESSAGES_TABLE)
        expires_after = int(time.time()) + (_DATA_RETENTION_DAYS * 24 * 60 * 60)
        user_ts = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        table.put_item(
            Item={
                "PK": session_id,
                "SK": user_ts,
                "role": "user",
                "content": prompt,
                "timestamp": user_ts,
                "isProcessing": False,
                "ExpiresAfter": expires_after,
            }
        )
        if assistant_text:
            assistant_ts = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            table.put_item(
                Item={
                    "PK": session_id,
                    "SK": assistant_ts,
                    "role": "assistant",
                    "content": assistant_text,
                    "timestamp": assistant_ts,
                    "isProcessing": False,
                    "ExpiresAfter": expires_after,
                }
            )
    except Exception as e:  # noqa: BLE001
        logger.error("Failed to persist chat-doc messages for %s: %s", session_id, e)


def _emit(
    session_id: str,
    method: str,
    status: str,
    content: str,
    role: str = "assistant",
    model_id: str = "",
    is_processing: bool = True,
) -> None:
    """Route an event to the active sink.

    The streaming endpoint installs the sink via ``set_sink``. If no sink is
    installed there is nowhere to deliver the event, so it is dropped with a
    warning rather than failing the chat work.
    """
    if _active_sink is None:
        logger.warning(
            "No emission sink installed; dropping chat event (method=%s status=%s)",
            method,
            status,
        )
        return
    _active_sink(
        session_id=session_id,
        method=method,
        status=status,
        content=content,
        role=role,
        model_id=model_id,
        is_processing=is_processing,
    )


def _get_bedrock_runtime():
    global _bedrock_runtime
    if _bedrock_runtime is None:
        # Honor BEDROCK_ASSUME_ROLE_ARN for cross-account hub-account routing.
        # See lib/idp_common_pkg/idp_common/bedrock/session.py.
        from idp_common.bedrock.session import get_bedrock_session

        region = os.environ.get("AWS_REGION")
        _bedrock_runtime = get_bedrock_session(region).client(
            "bedrock-runtime",
            region_name=region,
        )
    return _bedrock_runtime


def _default_model_for_region() -> str:
    """The chat model when neither the chat nor the summarization section names one.

    The US default, through the Region translation the other code fallbacks use, so
    it is the model the deploy-time swap would have written for this Region.
    """
    return regional_default(CHAT_MODEL_ID, os.environ.get("AWS_REGION"))


def _get_document_record(object_key: str) -> dict:
    tracking_table = _dynamodb.Table(os.environ["TRACKING_TABLE_NAME"])
    resp = tracking_table.get_item(Key={"PK": f"doc#{object_key}", "SK": "none"})
    # A long document's page list (#2439) and review history may be stored
    # compressed; every reader below reads ``Pages`` and ``HITLReviewHistory``.
    return expand_stored_item(resp.get("Item") or {})


class ScopeLookupError(Exception):
    """UsersTable scope lookup failed — callers must fail CLOSED (deny)."""


# The two key spaces a caller's scope row is found on, and the claims each is read
# from. Restated from ``idp_common.config_scope`` — this processor ships without an
# ``idp_common`` layer and is itself vendored into the chat-streaming bundle — and
# held to that module by ``scripts/tests/test_scope_lookup_fail_closed.py``.
#
# Named once so the test that asserts this index is one `template.yaml` actually
# declares has a single symbol to read. That test exists because the query named
# a `SubIndex` that no template ever declared, and nothing detected it: an index
# name is a string, a wrong one raises only at runtime, and the unit suite stubs
# the DynamoDB layer.
USERS_TABLE_SCOPE_INDEX = "EmailIndex"
USERS_TABLE_SCOPE_KEY = "email"
USERS_TABLE_SUB_POINTER_PREFIX = "SUB#"
USERS_TABLE_USER_KEY_PREFIX = "USER#"
SCOPE_KEY_CLAIM = "email"
SCOPE_SUB_CLAIM = "sub"


def _caller_email(identity: dict) -> str:
    """The caller's email address, taken from claims a transport verified.

    This value is the hash key of an ``EmailIndex`` query, so it has to be an email
    address or it matches nothing.

    ⚠️ **Only the ``email`` claim is read — there is deliberately no fallback to
    another field.** Every alternative identifier a claims set might carry (a
    ``cognito:username``, a username the adapter substituted for a missing email)
    is not an email address for every caller, and querying ``EmailIndex`` with one
    matches no row. An empty page is indistinguishable from "this user has no
    restriction", so a fallback would convert an unresolvable caller into an
    *unrestricted* one — silently, and precisely for the callers whose claims are
    least like the ones this was tested against. Fail-closed is the whole contract
    here; a substituted identifier is not a cheaper way to satisfy it.

    The Cognito ``sub`` is **not** a fallback for this value. It is a key into a
    different key space and is read separately by :func:`_caller_sub`.
    """
    claims = identity.get("claims") or {}
    return str(claims.get(SCOPE_KEY_CLAIM) or "").strip()


def _caller_sub(identity: dict) -> str:
    """The caller's immutable Cognito ``sub``, from the ``sub`` claim and no other.

    Used only to build a ``SUB#<sub>`` pointer key, never as the hash key of
    ``EmailIndex``. A body-supplied ``callerSub`` is not a source for it: the caller
    it would restrict is the caller choosing the value.
    """
    claims = identity.get("claims") or {}
    return str(claims.get(SCOPE_SUB_CLAIM) or "").strip()


def _sub_pointer_key(caller_sub: str) -> dict:
    """The UsersTable key of the pointer item for one Cognito ``sub``."""
    key = f"{USERS_TABLE_SUB_POINTER_PREFIX}{caller_sub}"
    return {"PK": key, "SK": key}


def _user_row_key(user_id: str) -> dict:
    """The UsersTable key of the row holding one user's scope."""
    key = f"{USERS_TABLE_USER_KEY_PREFIX}{user_id}"
    return {"PK": key, "SK": key}


def _get_user_allowed_config_versions(
    caller_email: str, caller_sub: str = ""
) -> list[str] | None:
    """Fetch caller's ``allowedConfigVersions`` for scope enforcement.

    The row is looked for on the immutable Cognito ``sub`` first — via a
    ``SUB#<sub>`` pointer item carrying the ``userId`` — and on the ``email`` claim
    second, via ``EmailIndex``. The two are not a fallback chain over one key: each
    identifier is put only to the key space that indexes it, and neither is ever
    substituted for the other. Preferring the ``sub`` is what keeps the restriction
    working for a caller whose address has diverged from their row (a self-service
    email change, an external IdP re-applying its attribute mapping, a case
    difference), for every row that records one.

    Returns:
      - ``None`` when the user is genuinely unrestricted — no scope row in the
        UsersTable, or a row whose ``allowedConfigVersions`` is empty. Scoping
        is opt-in per user (see ``idp_common.config_scope``).
      - A list of version names the user is allowed to read.

    Raises:
      ScopeLookupError: whenever the scope cannot be *evaluated* — no
        ``USERS_TABLE_NAME`` wired, neither identifier on the verified claims, a
        DynamoDB read that fails, or a caller presenting only a ``sub`` that no row
        records (there is then no second key to try, so the absence of a row is not
        an answer about this caller). "Cannot evaluate" is NOT "unrestricted":
        returning ``None`` there silently disables RBAC for every caller whenever
        the stack wiring, the IAM grant or the index name drifts (AUTH.T07,
        fail-open scope lookup). Callers MUST deny the turn.

    Every exit from this function is either a scope decision or a raise. There
    is deliberately no path that converts a lookup failure into "unrestricted";
    the only unrestricted-on-failure branch in this module is the explicit
    transport stand-down in :func:`_allowed_config_versions_for_event`, which
    never reaches this function.
    """
    users_table_name = os.environ.get("USERS_TABLE_NAME") or ""
    if not users_table_name:
        raise ScopeLookupError("USERS_TABLE_NAME not configured")
    caller_sub = str(caller_sub or "").strip()
    if not caller_email and not caller_sub:
        raise ScopeLookupError("no caller email or sub in the verified claims")
    try:
        table = _dynamodb.Table(users_table_name)
        row = None
        if caller_sub:
            pointer = table.get_item(Key=_sub_pointer_key(caller_sub)).get("Item")
            user_id = str((pointer or {}).get("userId") or "").strip()
            if user_id:
                row = table.get_item(Key=_user_row_key(user_id)).get("Item") or None
            # ⚠️ This leg cannot return an unrestricted row. The writer only creates
            # a pointer for a row that carries `allowedConfigVersions`, because the
            # pointer is read FIRST and so decides the answer — one at an unscoped
            # row would pin "unrestricted" ahead of whatever the email join would
            # have found. A pointer resolving an unscoped row means that invariant
            # is broken, so it is treated as stale and the email join is tried,
            # which can only tighten. Mirrors `_row_by_sub` in
            # `idp_common.config_scope` and `_caller_allowed_versions` in the
            # pii-anonymizer feature API; all four readers must agree, or "resolving
            # through a pointer can only tighten" is not true of the deployment.
            if row is not None and not normalize_scope(
                row.get("allowedConfigVersions")
            ):
                logger.warning(
                    "A UsersTable %s pointer names a row carrying no "
                    "allowedConfigVersions; treating it as stale",
                    USERS_TABLE_SUB_POINTER_PREFIX,
                )
                row = None
        if row is None and caller_email:
            # Every row for the address, because Cognito does not make `email`
            # unique and each account sharing an address can hold a row of its own.
            # Chosen in the grant writer's order: the row recording this caller's
            # sub, then one recording no sub, then any other (which the rule below
            # decides). Mirrors `_row_by_email` in `idp_common.config_scope`.
            query = {
                "IndexName": USERS_TABLE_SCOPE_INDEX,
                "KeyConditionExpression": Key(USERS_TABLE_SCOPE_KEY).eq(caller_email),
            }
            items = []
            while True:
                resp = table.query(**query)
                items.extend(resp.get("Items") or [])
                if not resp.get("LastEvaluatedKey"):
                    break
                query["ExclusiveStartKey"] = resp["LastEvaluatedKey"]

            def _rank(item):
                recorded = str(item.get("cognitoSub") or "").strip()
                if caller_sub and recorded == caller_sub:
                    return 0
                return 1 if not recorded else 2

            row = min(items, key=_rank) if items else None
    except Exception as e:  # noqa: BLE001
        logger.error(
            "User scope lookup failed, denying chat turn (%s / %s on %s): %s",
            USERS_TABLE_SUB_POINTER_PREFIX,
            USERS_TABLE_SCOPE_INDEX,
            users_table_name,
            e,
        )
        raise ScopeLookupError(
            f"UsersTable scope read failed ({USERS_TABLE_SCOPE_INDEX}): {e}"
        ) from e
    if row is None and not caller_email:
        raise ScopeLookupError(
            "no caller email, and no UsersTable row records this caller's sub"
        )
    if row is None:
        return None  # no scope row for this user → unrestricted
    recorded_sub = str(row.get("cognitoSub") or "").strip()
    if caller_sub and recorded_sub and recorded_sub != caller_sub:
        # The row records a different Cognito account (Cognito does not make
        # `email` unique). Where an unscoped caller is denied, that row's scope is
        # another account's grant, not a restriction on this one, so deny. Mirrors
        # `resolve_allowed_config_versions` in `idp_common.config_scope`.
        if unscoped_is_denied():
            logger.warning(
                "A UsersTable row found for the caller records a different Cognito "
                "sub; denying the chat turn"
            )
            return [STRICT_UNSCOPED_DENY]
        logger.warning(
            "A UsersTable row found for the caller records a different Cognito "
            "sub; its scope is being applied"
        )
    scope = row.get("allowedConfigVersions")
    return list(scope) if scope else None


def _allowed_config_versions_for_event(event: dict) -> list[str] | None:
    """Resolve the caller's config-version scope for one chat turn.

    Reads the caller from ``event["identity"]``, which is the shape every
    resolver receives and which only a transport may set — nothing a client puts
    in a request body reaches it. Three cases, and the difference between the
    last two is the whole point of this function:

    * ``identity`` **absent** — nobody told this processor anything about the
      caller. That is a wiring regression, not a permission, so it raises and
      the turn is denied.
    * ``identity`` **is None** — the invoking transport verified no caller
      identity *and says so*. This is the repository's marker for an invocation
      gated by IAM on the function ARN rather than by a Cognito principal, and
      ``_enforce_agent_chat_groups`` in ``agent_chat_processor`` stands its group
      check down on the same signal. There is no principal to resolve a scope
      for, so the scope check stands down too and the turn proceeds
      **unrestricted**. It is logged every time, at WARNING: this is the one
      fail-open path in this module and it must never be silent.

      No web UI path sets it: the REST resolver forwards the claims API
      Gateway verified, and the streaming Function URL forwards the claims of
      the Cognito ID token it verifies and refuses a request without one. So
      this branch is reached only by a direct ``lambda:InvokeFunction``.
      Enforcing ``allowedConfigVersions`` against a self-asserted identity in
      the event instead would be no control at all: the caller it would
      restrict is the caller choosing the value.
    * ``identity`` **is a dict** — verified claims. The scope is resolved from
      them and every failure denies.
    """
    if "identity" not in event:
        raise ScopeLookupError("no identity on the chat event")
    identity = event["identity"]
    if identity is None and unscoped_is_denied():
        # Under strict isolation, or when tenants are granted externally, this closes
        # the one fail-open path above: with no verified principal there is no way
        # to tell a caller of one tenant from a caller of another, so the turn is
        # denied rather than served unrestricted.
        logger.warning(
            "Denied chat turn (session=%s): tenant isolation requires a "
            "verified caller identity, and the invoking transport supplied none.",
            event.get("sessionId") or "unknown",
        )
        raise ScopeLookupError("tenant isolation: no verified caller identity")
    if identity is None:
        logger.warning(
            "Config-version scope NOT enforced for this chat turn (session=%s): "
            "the invoking transport verified no caller identity, so there is no "
            "principal to resolve allowedConfigVersions for. The turn proceeds "
            "unrestricted (a direct IAM invocation).",
            event.get("sessionId") or "unknown",
        )
        return None
    if not isinstance(identity, dict):
        raise ScopeLookupError(f"unusable identity of type {type(identity).__name__}")
    if unscoped_is_denied():
        # Under strict isolation, or when tenants are granted externally, an
        # unscoped caller is denied, as everywhere else (`idp_common.config_scope`),
        # and an Admin stays unrestricted — the other consumers skip the lookup for
        # an Admin, so this one must not deny one.
        if "Admin" in _caller_groups(identity):
            return None
        scope = _get_user_allowed_config_versions(
            _caller_email(identity), _caller_sub(identity)
        )
        return scope if scope else [STRICT_UNSCOPED_DENY]
    return _get_user_allowed_config_versions(
        _caller_email(identity), _caller_sub(identity)
    )


def _caller_groups(identity: dict) -> list[str]:
    """``cognito:groups`` from verified claims, as a list whichever shape it arrived in."""
    return groups_from_claim((identity.get("claims") or {}).get("cognito:groups"))


def _withheld_test_run_document(event: dict, object_key: str, document: dict) -> bool:
    """Whether the turn's caller is withheld this document by the Test Studio rule.

    ``document_scope.hides_test_run_document``: a document a Test Studio run
    submitted, for a caller holding none of Admin, Author and Annotator. An
    explicit null identity is the direct-invoke case the scope check serves
    unrestricted. An event with no ``identity`` key is a wiring fault, not
    something a caller sends, and the scope check refuses it after this.
    """
    identity = event.get("identity")
    if not isinstance(identity, dict):
        return False
    return hides_test_run_document(
        _caller_groups(identity),
        object_key,
        tracking_table=lambda: _dynamodb.Table(os.environ["TRACKING_TABLE_NAME"]),
        item=document,
    )


#: Opens each page's text in the cached full text. The summarization step writes
#: the same marker (``SummarizationService._get_all_text``), so the count of
#: markers in a cached copy is the number of pages it holds, whichever wrote it.
_PAGE_MARKER = "<page-number>"


def _pages_with_text(document: dict) -> int:
    """The number of the document's pages that name a text object."""
    return sum(1 for page in document.get("Pages") or [] if page.get("TextUri"))


def _get_full_text(bucket: str, object_key: str, document: dict) -> tuple[str, bool]:
    """Assemble the document's text from its per-page text objects.

    Returns ``(text, complete)``. ``complete`` is true only when at least one page
    has a ``TextUri`` and every such page's object was read, which is one of the
    conditions for caching the text (see ``_load_full_text``). A page with no
    ``TextUri`` contributes nothing, as it does in the summarization step's copy;
    caching also requires ``COMPLETED``, where such a page has no text rather
    than text still to come.
    """
    pages = document.get("Pages") or []
    sorted_pages = sorted(pages, key=lambda p: p.get("Id", 0))
    parts: list[str] = []
    complete = _pages_with_text(document) > 0
    for page in sorted_pages:
        text_uri = page.get("TextUri")
        if not text_uri:
            continue
        text_key = text_uri.replace(f"s3://{bucket}/", "")
        try:
            resp = _s3.get_object(Bucket=bucket, Key=text_key)
            parts.append(
                f"{_PAGE_MARKER}{page.get('Id')}</page-number>\n"
                + resp["Body"].read().decode("utf-8")
                + "\n"
            )
        except Exception as e:  # noqa: BLE001
            complete = False
            logger.warning("Failed to load page %s: %s", page.get("Id"), e)
    return "\n".join(parts), complete


#: The only tracking-row status for which a chat turn writes the full-text cache.
#: While a run is in flight (queued, or reprocessing after its output prefix was
#: cleared) or held for review, its page set and page text can still change.
_CACHEABLE_OBJECT_STATUS = "COMPLETED"

#: Tracking-row statuses after which no more processing happens for the current
#: run. Restated from ``idp_common.dynamodb.service._TERMINAL_WORKFLOW_STATUS``
#: because this module's unit suite stubs ``idp_common`` (``tests/conftest.py``)
#: and so cannot import the authority; held to it by
#: ``test_the_finished_statuses_are_the_document_services``. Used only to word the
#: reply to a turn with no page text; caching requires ``COMPLETED``.
_FINISHED_OBJECT_STATUSES = frozenset(
    {
        "COMPLETED",
        "REDACTED_SUPERSEDED",
        "FAILED",
        "ABORTED",
        "REJECTED",
        "QUARANTINED",
        "MALWARE_SCAN_FAILED",
    }
)

#: Error codes S3 returns when a conditional put loses to a concurrent write. A
#: deleted ``IfMatch`` target (``NoSuchKey``) is handled separately in
#: ``_store_full_text``.
_CONDITIONAL_WRITE_LOST = frozenset(
    {"PreconditionFailed", "ConditionalRequestConflict", "412", "409"}
)


def _read_cached_full_text(
    bucket: str, key: str
) -> tuple[str | None, str | None, datetime | None]:
    """The cached text, its ETag and its LastModified, or ``None`` for each."""
    try:
        resp = _s3.get_object(Bucket=bucket, Key=key)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("NoSuchKey", "404"):
            return None, None, None
        raise
    return (
        resp["Body"].read().decode("utf-8"),
        resp.get("ETag"),
        resp.get("LastModified"),
    )


#: The tracking-row timestamps that mark the start of a document's current run.
#: ``QueuedTime`` is stamped by an upload, a re-upload under the same key and a
#: reprocess from the beginning; ``WorkflowStartTime`` is stamped by the queue
#: processor when any run's execution starts, including a reprocess that starts at
#: a later step (such as the one that follows a page-text edit), which keeps the
#: earlier ``QueuedTime``.
_RUN_START_ATTRIBUTES = ("QueuedTime", "WorkflowStartTime")


def _current_run_started(document: dict) -> datetime | None:
    """The later of the row's run-start timestamps, or ``None`` if neither parses."""
    starts = []
    for attribute in _RUN_START_ATTRIBUTES:
        value = document.get(attribute)
        if not isinstance(value, str):
            continue
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            continue
        if parsed.tzinfo is not None:
            starts.append(parsed)
    return max(starts) if starts else None


def _predates_current_run(last_modified: datetime | None, document: dict) -> bool:
    """Whether a cached object was written before the document's current run.

    The summarization step writes the cache during a run, after its start is
    stamped (see ``_RUN_START_ATTRIBUTES``), and a chat turn writes it only once
    the run has completed. A cache older than the current run's start therefore
    holds an earlier run's text: the page text from before an edit when
    summarization is disabled, or an earlier upload under the same key whose cache
    outlived the re-upload purge (the queue sender removes ``summary/`` on a
    re-upload, but a failed purge is logged and processing goes on). A chat turn
    could write an earlier run's text after the stamp only by assembling it before
    a new run starts and putting it after; ``_run_unchanged`` narrows that to the
    interval between its re-read of the tracking row and the put. Unknown either way (no timestamp, an
    unparseable one) counts as current. ``LastModified`` has whole-second
    precision and the stamps have microseconds, so a cache written in the same
    second its run started can read as stale; that costs one rebuild, whose
    conditional put (``IfMatch`` on the copy it read) then succeeds and replaces
    that copy with the turn's own assembly of the same run's text.
    """
    started = _current_run_started(document)
    if not isinstance(last_modified, datetime) or started is None:
        return False
    if last_modified.tzinfo is None:
        return False
    return last_modified < started


def _run_unchanged(object_key: str, document: dict) -> bool:
    """Whether the document is still ``COMPLETED`` in the run this turn read.

    Re-reads the tracking row just before the cache is written. Page text read for
    one run must not be cached once another run has started (a reprocess purges
    output and then stamps new run-start timestamps). A failed re-read skips
    caching.
    """
    try:
        current = _get_document_record(object_key)
    except Exception:  # noqa: BLE001 - skipping the cache write is always safe
        logger.warning("Could not re-read the document before caching", exc_info=True)
        return False
    return current.get("ObjectStatus") == _CACHEABLE_OBJECT_STATUS and all(
        current.get(attribute) == document.get(attribute)
        for attribute in _RUN_START_ATTRIBUTES
    )


def _store_full_text(
    bucket: str, key: str, text: str, replace_etag: str | None
) -> None:
    """Write the full-text cache with a conditional put, without failing the turn.

    A chat turn creates the cache only when no object exists (``IfNoneMatch``), or
    replaces exactly the object it read and judged empty, from a previous run or
    missing pages (``IfMatch``), so it cannot overwrite text that the
    summarization step or another turn wrote in the meantime. A put that loses that race, or fails for any other reason, is
    logged, and the turn goes on with the text it assembled.
    """
    condition = {"IfMatch": replace_etag} if replace_etag else {"IfNoneMatch": "*"}
    try:
        _s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=text.encode("utf-8"),
            ContentType="text/plain",
            **condition,
        )
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code")
        if code == "NoSuchKey" and replace_etag:
            # The object this turn meant to replace was deleted in the meantime,
            # so creating it is what the write was for. One retry: the retry is
            # an IfNoneMatch put and cannot reach this branch again.
            logger.info("Full-text cache was deleted before the write; creating it")
            _store_full_text(bucket, key, text, None)
        elif code in _CONDITIONAL_WRITE_LOST:
            logger.info("Full-text cache was written concurrently; keeping that copy")
        else:
            logger.warning(
                "Could not write the full-text cache: %s", code or e, exc_info=True
            )
    except Exception:  # noqa: BLE001 - caching is best effort once the text exists
        # A client-side failure (parameter validation, a connection or read
        # timeout) is a BotoCoreError, not a ClientError.
        logger.warning("Could not write the full-text cache", exc_info=True)


def _load_full_text(
    bucket: str, object_key: str, document: dict, session_id: str
) -> str:
    """The text a chat turn answers from: the cache, or the pages assembled now.

    A cached object written for the current run is used as it is when it holds
    every page that has text. One that is absent, empty, written before the
    current run, or short of pages is treated as missing, and the text is
    assembled from the per-page text objects. Both writers start each page's text
    with a ``<page-number>`` marker and skip a page with no ``TextUri``, so a copy
    with fewer markers than the document has pages with a ``TextUri`` is one a
    page read failed for. If that failure persists, so that the assembly holds no
    more pages than the short copy, the turn answers from the copy and nothing is
    written. The result is cached only when the document's status is
    ``COMPLETED`` (when the turn starts and again just before the write, in the
    same run), every page with a ``TextUri`` was read and the text is not empty,
    so a turn that arrives while a run is in flight cannot leave an empty or
    partial cache behind.
    """
    fulltext_key = object_key + "/summary/fulltext.txt"
    cached, etag, last_modified = _read_cached_full_text(bucket, fulltext_key)
    page_count = len(document.get("Pages") or [])
    stale = _predates_current_run(last_modified, document)
    usable = bool(cached and cached.strip()) and not stale
    short = (
        usable
        and cached is not None
        and cached.count(_PAGE_MARKER) < _pages_with_text(document)
    )
    if usable and not short and cached is not None:
        return cached
    if stale:
        logger.info("Cached document text predates the current run; rebuilding it")
    elif short:
        logger.info("Cached document text is missing pages; rebuilding it")

    _emit(
        session_id=session_id,
        method="assistant_status",
        status="LOADING_DOCUMENT",
        content=f"Loading document text ({page_count} pages)…",
    )
    content_str, complete = _get_full_text(bucket, object_key, document)
    if (
        short
        and cached is not None
        and content_str.count(_PAGE_MARKER) <= cached.count(_PAGE_MARKER)
    ):
        # The page read that the copy is missing still fails: the copy is as
        # good as anything this turn can assemble.
        logger.info("Page text is still incomplete; answering from the cached copy")
        return cached
    cacheable = document.get("ObjectStatus") == _CACHEABLE_OBJECT_STATUS
    has_text = bool(content_str.strip())
    if not (complete and cacheable and has_text):
        logger.info(
            "Not caching document text: complete=%s cacheable=%s has_text=%s pages=%d",
            complete,
            cacheable,
            has_text,
            page_count,
        )
    elif not _run_unchanged(object_key, document):
        logger.info(
            "Not caching document text: a new run started during the turn "
            "(read status=%s queued=%s started=%s)",
            document.get("ObjectStatus"),
            document.get("QueuedTime"),
            document.get("WorkflowStartTime"),
        )
    else:
        _store_full_text(
            bucket, fulltext_key, content_str, etag if cached is not None else None
        )
    return content_str


#: How ``ConfigurationReader.get_config`` words a profile that does not exist (a
#: document processed under a profile deleted since). Every other read failure is
#: reported as an unexpected error.
_PROFILE_NOT_FOUND_PREFIX = "Configuration not found for version"


class ChatProfileNotFound(Exception):
    """The document's configuration profile no longer exists."""


def _resolve_chat_settings(config_version: str | None):
    """Load ``chat.*`` settings from the document's config version.

    Falls back to ``summarization.*`` for configs created before the chat
    section existed. See ``ChatConfig`` in ``idp_common.config.models`` for
    defaults.

    A configuration that cannot be read fails the turn rather than falling back
    to the defaults: the profile decides whether chat is on (``chat.enabled``)
    and whether the turn must go to a LambdaHook, and the defaults would answer
    both questions for it — chat on, and a direct Bedrock call.

    ``lambda_hook_arn`` is ``None`` when the profile's chat model is a Bedrock
    model, and the profile's hook ARN (empty when it names none) when it is
    ``LambdaHook``.
    """
    config_table = os.environ["CONFIGURATION_TABLE_NAME"]
    try:
        config = get_config(
            table_name=config_table,
            as_model=False,
            version=config_version,
        )
    except ValueError as e:
        if str(e).startswith(_PROFILE_NOT_FOUND_PREFIX):
            logger.warning(
                "Configuration profile %s no longer exists; refusing the turn",
                config_version,
            )
            raise ChatProfileNotFound(config_version) from e
        logger.error(
            "Failed to load config version=%s via idp_common; refusing the turn",
            config_version,
        )
        raise
    except Exception:
        logger.error(
            "Failed to load config version=%s via idp_common; refusing the turn",
            config_version,
        )
        raise

    config = config or {}
    chat_cfg = config.get("chat") or {}
    summ_cfg = config.get("summarization") or {}
    lambda_hook_arn = chat_lambda_hook_arn(config)

    model_id = (
        chat_cfg.get("model") or summ_cfg.get("model") or _default_model_for_region()
    )
    system_prompt = (
        chat_cfg.get("system_prompt")
        or summ_cfg.get("system_prompt")
        or DEFAULT_SYSTEM_PROMPT
    )

    def _to_float(v, default: float) -> float:
        try:
            return float(v) if v not in (None, "") else default
        except (TypeError, ValueError):
            return default

    def _to_int(v, default: int) -> int:
        try:
            return int(v) if v not in (None, "") else default
        except (TypeError, ValueError):
            return default

    # max_tokens is an optional cap. When unset (empty/None) resolve the
    # selected model's maximum output limit — the streaming path below needs a
    # concrete int for the Converse ``inferenceConfig.maxTokens`` field (there
    # is no "use model max" sentinel in the API). Fall back to 4096 only if the
    # model is unknown to the limits table.
    def _resolve_max_tokens() -> int | None:
        raw = chat_cfg.get("max_tokens")
        if raw not in (None, ""):
            return _to_int(raw, 4096)
        if lambda_hook_arn is not None:
            # A hook has no entry in the model limits table; with no cap set, the
            # payload carries no maxTokens and the hook applies its own.
            return None
        try:
            from idp_common.bedrock.model_utils import get_model_max_output_tokens

            return get_model_max_output_tokens(model_id)
        except Exception as e:  # noqa: BLE001
            logger.warning(
                "Could not resolve model max output tokens for %s: %s; using 4096",
                model_id,
                e,
            )
            return 4096

    return {
        "enabled": chat_enabled(config),
        "model_id": model_id,
        "lambda_hook_arn": lambda_hook_arn,
        "system_prompt": system_prompt,
        "temperature": _to_float(chat_cfg.get("temperature"), 0.0),
        # top_p and top_k reach a LambdaHook only; the Bedrock stream sends
        # temperature alone, as it always has.
        "top_p": _to_float(chat_cfg.get("top_p"), 0.1),
        "top_k": _to_float(chat_cfg.get("top_k"), 5.0),
        "max_tokens": _resolve_max_tokens(),
        "reasoning_effort": chat_cfg.get("reasoning_effort") or "medium",
    }


def _invoke_openai_responses_and_emit(
    session_id: str,
    selected_model_id: str,
    system_prompt: str,
    user_text: str,
    max_tokens: int,
    reasoning_effort: str | None,
) -> str:
    """Stream an OpenAI GPT-5.x response via the bedrock-mantle Responses API.

    GPT-5.x models are served on the OpenAI Responses API (not the Converse
    Stream API used for other models). This consumes the SSE delta generator
    from ``idp_common`` and publishes ``assistant_stream`` deltas with the same
    throttling as the Converse path, so the UI renders tokens as they arrive.

    Returns the full accumulated assistant text.
    """
    from idp_common.bedrock import stream_responses_api
    from idp_common.bedrock.client import default_client

    buffer: list[str] = []
    buffer_len = 0
    last_flush_ts = time.time()
    full_text_parts: list[str] = []
    first_delta_seen = False

    def _flush(force: bool = False) -> None:
        nonlocal buffer, buffer_len, last_flush_ts
        if not buffer:
            return
        now = time.time()
        if not (
            force
            or buffer_len >= STREAM_FLUSH_CHAR_THRESHOLD
            or (now - last_flush_ts) >= STREAM_FLUSH_INTERVAL_S
        ):
            return
        delta = "".join(buffer)
        buffer = []
        buffer_len = 0
        last_flush_ts = now
        _emit(
            session_id=session_id,
            method="assistant_stream",
            status="STREAMING",
            content=delta,
            model_id=selected_model_id,
            is_processing=True,
        )

    try:
        for item in stream_responses_api(
            client=default_client,
            model_id=selected_model_id,
            system_prompt=system_prompt,
            content=[{"text": user_text}],
            max_tokens=max_tokens,
            context="ChatWithDocument",
            reasoning_effort=reasoning_effort,
        ):
            # The generator yields text deltas (str), then a final metering dict.
            if not isinstance(item, str):
                continue
            if not first_delta_seen:
                first_delta_seen = True
                _emit(
                    session_id=session_id,
                    method="assistant_status",
                    status="STREAMING",
                    content="Streaming response…",
                    model_id=selected_model_id,
                )
            full_text_parts.append(item)
            buffer.append(item)
            buffer_len += len(item)
            _flush()
    finally:
        _flush(force=True)

    return "".join(full_text_parts)


def _invoke_bedrock_stream_and_emit(
    session_id: str,
    selected_model_id: str,
    system_prompt: str,
    user_text: str,
    temperature: float,
    max_tokens: int,
    reasoning_effort: str | None = None,
) -> str:
    """Stream a Bedrock Converse response, publishing deltas + a final event.

    Mirrors the suffix-handling and parameter-exclusion behavior of
    ``idp_common.bedrock.client.BedrockClient`` — which currently only exposes
    the non-streaming Converse API. Specifically:

      * ``:1m`` suffix  → stripped from modelId, ``anthropic_beta`` opt-in flag
        added to ``additionalModelRequestFields``.
      * ``:priority`` / ``:flex`` suffix → stripped from modelId, passed as the
        Converse ``serviceTier={"type": ...}`` parameter. (Note: this is the
        Bedrock *service tier* parameter, not ``performanceConfig.latency`` —
        those are separate: ``performanceConfig.latency`` only accepts
        ``optimized``/``standard``; ``serviceTier.type`` accepts
        ``priority``/``flex``/``default``.)
      * Claude 4.7+, xAI Grok and OpenAI GPT-6 Astra → ``temperature`` /
        ``top_p`` are skipped (Bedrock rejects them for these models —
        deprecated on Claude, a hard 400 naming the field on the other two).
      * Reasoning effort → routed to the carrier the model actually reads:
        ``output_config.effort`` for effort-capable Claude, ``reasoning.effort``
        for Grok and GPT-6 Astra. Values outside a model's vocabulary are
        dropped rather than forwarded, because Bedrock silently ignores
        unrecognized ``additionalModelRequestFields`` keys (and Astra rejects
        an unknown effort value outright).

    When idp_common grows a streaming helper, this function should delegate
    to it.

    Returns the full accumulated assistant text.
    """
    client = _get_bedrock_runtime()

    # Claude 4.7+, Grok and GPT-6 Astra reject temperature/top_p; everything else
    # gets temperature. Grok and Astra return a 400 naming the field, so this is
    # not optional: chat.temperature always resolves to a float (never None),
    # which means every Grok/Astra chat turn would fail without this gate.
    inference_config: dict = {"maxTokens": max_tokens}
    if not strips_sampling_params(selected_model_id) and temperature is not None:
        inference_config["temperature"] = temperature

    # Start with the user-supplied model ID, then peel off the service-tier
    # suffix first (``:priority`` / ``:flex``) and the ``:1m`` context suffix
    # second. parse_model_id only recognizes tier suffixes at the end of the
    # ID and leaves ``:1m`` alone.
    use_model_id, tier_from_suffix = parse_model_id(selected_model_id)

    additional_model_fields: dict | None = None
    if use_model_id.endswith(":1m"):
        use_model_id = use_model_id[:-3]
        additional_model_fields = {"anthropic_beta": ["context-1m-2025-08-07"]}

    # Reasoning effort. `chat.reasoning_effort` was previously resolved from
    # config and then dropped on this path (it only reached the OpenAI Responses
    # branch), so the documented knob did nothing for Converse models. The two
    # families use different carriers and different vocabularies, and Bedrock
    # ignores unknown additionalModelRequestFields keys silently — so an
    # out-of-vocabulary value must be dropped, not passed through. Astra shares
    # Grok's carrier but a wider vocabulary (it accepts `max`), and it 400s on an
    # unknown value instead of ignoring it, so the per-family check matters more.
    if reasoning_effort:
        effort = str(reasoning_effort).lower().strip()
        effort_field: tuple[str, dict] | None = None
        if is_claude_effort_model(use_model_id) and effort in CLAUDE_EFFORT_LEVELS:
            effort_field = ("output_config", {"effort": effort})
        elif is_grok_model(use_model_id) and effort in GROK_EFFORT_LEVELS:
            effort_field = ("reasoning", {"effort": effort})
        elif is_astra_model(use_model_id) and effort in ASTRA_EFFORT_LEVELS:
            effort_field = ("reasoning", {"effort": effort})
        if effort_field:
            if additional_model_fields is None:
                additional_model_fields = {}
            additional_model_fields[effort_field[0]] = effort_field[1]
            logger.info(
                "Chat using reasoning effort '%s' for %s", effort, selected_model_id
            )

    # Normalize service tier for the Converse ``serviceTier`` parameter.
    # Only ``priority`` and ``flex`` are valid to send explicitly; ``standard``
    # is the implicit default and should be omitted. Same normalization as
    # idp_common.bedrock.client.BedrockClient (see lines 703-732 of client.py).
    service_tier_param: dict | None = None
    if tier_from_suffix in ("priority", "flex"):
        service_tier_param = {"type": tier_from_suffix}
        logger.info(
            "Extracted service tier '%s' from model ID; base=%s",
            tier_from_suffix,
            use_model_id,
        )

    messages = [
        {
            "role": "user",
            "content": [{"text": user_text}],
        }
    ]
    system = [{"text": system_prompt}] if system_prompt else None

    logger.info(
        "Calling bedrock:converse_stream model=%s max_tokens=%d tier=%s (raw=%s)",
        use_model_id,
        max_tokens,
        tier_from_suffix or "default",
        selected_model_id,
    )

    kwargs: dict = {
        "modelId": use_model_id,
        "messages": messages,
        "inferenceConfig": inference_config,
    }
    if system:
        kwargs["system"] = system
    if additional_model_fields:
        kwargs["additionalModelRequestFields"] = additional_model_fields
    if service_tier_param:
        kwargs["serviceTier"] = service_tier_param
    # The guardrail in GUARDRAIL_ID_AND_VERSION, when one is configured; parsed
    # by the same function BedrockClient uses for its converse calls.
    guardrail_config = guardrail_config_from_env()
    if guardrail_config:
        kwargs["guardrailConfig"] = guardrail_config

    response = client.converse_stream(**kwargs)
    stream = response.get("stream")
    if stream is None:
        raise RuntimeError("Bedrock converse_stream returned no stream")

    # Let the UI switch from "Calling model…" to "Streaming response…" as
    # soon as the first delta arrives (not earlier — avoids a "Streaming"
    # pill on errors that fire before any tokens).
    first_delta_seen = False

    buffer: list[str] = []
    buffer_len = 0
    last_flush_ts = time.time()
    full_text_parts: list[str] = []

    def _flush_if_needed(force: bool = False) -> None:
        nonlocal buffer, buffer_len, last_flush_ts
        if not buffer:
            return
        now = time.time()
        should_flush = (
            force
            or buffer_len >= STREAM_FLUSH_CHAR_THRESHOLD
            or (now - last_flush_ts) >= STREAM_FLUSH_INTERVAL_S
        )
        if not should_flush:
            return
        delta = "".join(buffer)
        buffer = []
        buffer_len = 0
        last_flush_ts = now
        _emit(
            session_id=session_id,
            method="assistant_stream",
            status="STREAMING",
            content=delta,
            model_id=selected_model_id,
            is_processing=True,
        )

    try:
        for event in stream:
            if "contentBlockDelta" in event:
                delta = event["contentBlockDelta"].get("delta") or {}
                text = delta.get("text") or ""
                if not text:
                    continue
                if not first_delta_seen:
                    first_delta_seen = True
                    _emit(
                        session_id=session_id,
                        method="assistant_status",
                        status="STREAMING",
                        content="Streaming response…",
                        model_id=selected_model_id,
                    )
                full_text_parts.append(text)
                buffer.append(text)
                buffer_len += len(text)
                _flush_if_needed()
            elif "messageStop" in event:
                # Stream complete — make sure pending buffer is published
                # before the final event.
                _flush_if_needed(force=True)
            elif "internalServerException" in event or "throttlingException" in event:
                err_msg = event.get(
                    "internalServerException", event.get("throttlingException", {})
                ).get("message", "Bedrock stream error")
                raise RuntimeError(f"Bedrock stream error: {err_msg}")
            # Other event types (messageStart, metadata, etc.) are ignored.
    finally:
        _flush_if_needed(force=True)

    return "".join(full_text_parts)


def _remove_text_between_brackets(text: str) -> str:
    """Strip a leading JSON object that some models wrap error messages in."""
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1:
        return text[:start] + text[end + 1 :]
    return text


def handler(event, context):  # noqa: ANN001
    """Process one Chat-with-Document turn end-to-end.

    Expected event payload (from ``send_chat_document_message_resolver``, or from
    the streaming route in ``chat_stream_processor/app.py``)::

        {
          "sessionId": "...",
          "turnId":    "...",
          "prompt":    "...",
          "s3Uri":     "uploads/doc.pdf",
          "modelId":   "us.anthropic.claude-opus-4-8:1m" | "",
          "identity":  {"claims": {"email": "..."}} | None
        }

    ``identity`` is required — it is what the config-version scope check is
    resolved from, and its three cases (absent / ``None`` / claims) are described
    on ``_allowed_config_versions_for_event``. Only a transport sets it; no
    request-body field reaches it.
    """
    logger.info("chat-doc processor invoked: session=%s", event.get("sessionId"))

    session_id = event.get("sessionId") or ""
    turn_id = event.get("turnId") or ""
    prompt = event.get("prompt") or ""
    object_key = event.get("s3Uri") or ""
    ui_model_id = (event.get("modelId") or "").strip()

    if not (session_id and prompt and object_key):
        # Redacted: this event carries the user's prompt and the caller's
        # claims. The sanitizer preserves which keys were present, which is the
        # whole point of this message — it reports a missing field, not a value.
        logger.error(
            "Missing required fields in chat-doc event: %s",
            sanitize_event_for_logging(event),
        )
        _emit(
            session_id=session_id or "unknown",
            method="assistant_error",
            status="ERROR",
            content="Internal error: missing required fields.",
            is_processing=False,
        )
        return {"ok": False, "reason": "invalid_event"}

    try:
        # --- 1. Look up the document record ---------------------------------
        _emit(
            session_id=session_id,
            method="assistant_status",
            status="LOADING_DOCUMENT",
            content="Loading document…",
        )
        document = _get_document_record(object_key)
        if document and _withheld_test_run_document(event, object_key, document):
            # A document a Test Studio run submitted is not shown to a caller
            # without Test Studio, and that includes whether it exists: it gets
            # the reply, the transcript and the result a key that tracks nothing
            # gets, from the branch below.
            logger.warning(
                "Denied chat turn: the document was submitted by a Test Studio "
                "run, and the caller has no Test Studio role."
            )
            document = {}
        if not document:
            message = "This document was not found."
            _emit(
                session_id=session_id,
                method="assistant_error",
                status="ERROR",
                content=message,
                is_processing=False,
            )
            _persist_chat_messages(session_id, prompt, message)
            return {"ok": False, "reason": "document_not_found"}

        config_version = (
            document.get("ConfigVersion")
            or document.get("ConfigurationVersion")
            or None
        )

        # --- 2. RBAC scope enforcement --------------------------------------
        # Fails CLOSED on both halves of the decision:
        #   * the lookup — anything that stops the scope being *evaluated* (no
        #     UsersTable wired, no caller email, a failed DynamoDB query, an
        #     event carrying no identity at all) denies rather than being read as
        #     "unrestricted" (AUTH.T07).
        #   * the match — a scoped caller cannot chat with a document that
        #     carries no ConfigVersion, because an unstamped document cannot be
        #     proven to be in their scope.
        # The single exception is a transport that verified no caller identity
        # and says so with an explicit null `identity`; that case proceeds
        # unrestricted and logs a WARNING every turn. See
        # _allowed_config_versions_for_event.
        try:
            allowed_versions = _allowed_config_versions_for_event(event)
        except ScopeLookupError as e:
            logger.error(
                "Scope lookup failed, denying chat turn: doc_version=%s: %s",
                config_version,
                e,
            )
            _emit(
                session_id=session_id,
                method="assistant_error",
                status="ERROR",
                content=(
                    "Could not verify your access to this document's "
                    "configuration version. Please contact an administrator."
                ),
                is_processing=False,
            )
            return {"ok": False, "reason": "scope_unavailable"}
        if not scope_allows(allowed_versions, config_version):
            logger.warning(
                "Scope denied: allowed=%s doc_version=%s",
                allowed_versions,
                config_version,
            )
            _emit(
                session_id=session_id,
                method="assistant_error",
                status="ERROR",
                content=(
                    "You do not have access to this document's configuration version."
                ),
                is_processing=False,
            )
            return {"ok": False, "reason": "scope_denied"}

        # --- 3. Resolve chat settings ---------------------------------------
        try:
            chat_settings = _resolve_chat_settings(config_version)
        except ChatProfileNotFound:
            message = (
                f'This document\'s configuration profile "{config_version}" no '
                "longer exists, so there are no chat settings to answer with."
            )
            _emit(
                session_id=session_id,
                method="assistant_error",
                status="ERROR",
                content=message,
                is_processing=False,
            )
            _persist_chat_messages(session_id, prompt, message)
            return {"ok": False, "reason": "profile_not_found"}
        if not chat_settings.get("enabled", True):
            # chat.enabled false: the profile turns chat off. The UI hides the
            # panel for such a document; this refuses a turn that arrives anyway.
            logger.info("Refused chat turn: chat is disabled in the profile")
            _emit(
                session_id=session_id,
                method="assistant_error",
                status="ERROR",
                content=CHAT_DISABLED_MESSAGE,
                is_processing=False,
            )
            _persist_chat_messages(session_id, prompt, CHAT_DISABLED_MESSAGE)
            return {"ok": False, "reason": "chat_disabled"}

        lambda_hook_arn = chat_settings.get("lambda_hook_arn")
        if lambda_hook_arn is not None:
            # chat.model is LambdaHook: every turn goes to the profile's hook,
            # whatever model the request names, so the chat panel's model choice
            # cannot route a turn around the hook to Bedrock.
            if ui_model_id and ui_model_id != LAMBDA_HOOK_MODEL:
                logger.info(
                    "Ignoring the requested chat model %s: the profile sends chat "
                    "to its LambdaHook",
                    ui_model_id,
                )
            if not lambda_hook_arn:
                _emit(
                    session_id=session_id,
                    method="assistant_error",
                    status="ERROR",
                    content=CHAT_HOOK_ARN_MISSING_MESSAGE,
                    is_processing=False,
                )
                _persist_chat_messages(
                    session_id, prompt, CHAT_HOOK_ARN_MISSING_MESSAGE
                )
                return {"ok": False, "reason": "hook_not_configured"}
            selected_model_id = LAMBDA_HOOK_MODEL
        else:
            # The model the caller picked must be one the chat panel offers: the
            # schema's chat models or the profile's own. The REST resolver and the
            # streaming route refuse any other before the turn starts; this holds
            # an invocation that reaches the processor another way to the same
            # rule. ``LambdaHook`` is in the schema's list, but it names no
            # Bedrock model, and the check accepts it only for a profile set to
            # it, which does not reach this branch.
            try:
                requested_model_id = check_requested_chat_model(
                    ui_model_id,
                    offered=load_offered_chat_models,
                    configured=lambda: chat_settings["model_id"],
                )
            except ValueError:
                message = "That model is not offered for document chat."
                _emit(
                    session_id=session_id,
                    method="assistant_error",
                    status="ERROR",
                    content=message,
                    is_processing=False,
                )
                # Stored for a polling client, as every other refusal here is.
                _persist_chat_messages(session_id, prompt, message)
                return {"ok": False, "reason": "model_not_offered"}
            selected_model_id = requested_model_id or chat_settings["model_id"]

        # --- 4. Assemble or load cached full text ---------------------------
        output_bucket = os.environ["OUTPUT_BUCKET"]
        content_str = _load_full_text(output_bucket, object_key, document, session_id)
        if not content_str.strip():
            # No readable page text. While a run is in flight the text may simply
            # not exist yet; on a finished document waiting will not help.
            # Either way, answering would mean asking the model about an empty
            # document.
            if document.get("ObjectStatus") in _FINISHED_OBJECT_STATUSES:
                message = (
                    "No text could be read for this document, so there is "
                    "nothing to answer from."
                )
            else:
                message = (
                    "This document's text is not available yet. Try again when "
                    "processing has finished."
                )
            _emit(
                session_id=session_id,
                method="assistant_error",
                status="ERROR",
                content=message,
                is_processing=False,
            )
            _persist_chat_messages(session_id, prompt, message)
            return {"ok": False, "reason": "text_unavailable"}

        # --- 5. Invoke the model (streaming), or the LambdaHook (one reply) --
        _emit(
            session_id=session_id,
            method="assistant_status",
            status="CALLING_MODEL",
            content=(
                "Querying the configured Lambda function…"
                if lambda_hook_arn
                else f"Querying {selected_model_id}…"
            ),
            model_id=selected_model_id,
        )

        user_text = content_str + "\n\n" + "The user's question is: " + prompt
        # The profile's system prompt, and, when the caller's web UI is in a
        # translated language, the instruction to answer in it. The request's
        # ``locale`` is untrusted: language_instruction uses it only when it is
        # exactly one of the translated UI languages, and adds nothing otherwise,
        # English included.
        system_prompt = chat_settings["system_prompt"] + language_instruction(
            event.get("locale"), ui_labels=False
        )
        t_start = time.time()
        if lambda_hook_arn:
            # The hook protocol is one request and one reply: nothing streams,
            # and the reply reaches the UI whole in the assistant_final below.
            full_text = invoke_chat_lambda_hook(
                lambda_arn=lambda_hook_arn,
                system_prompt=system_prompt,
                user_text=user_text,
                temperature=chat_settings["temperature"],
                top_p=chat_settings.get("top_p"),
                top_k=chat_settings.get("top_k"),
                max_tokens=chat_settings["max_tokens"],
            )
        elif is_openai_responses_model(selected_model_id):
            # OpenAI GPT-5.x: bedrock-mantle Responses API (non-streaming).
            full_text = _invoke_openai_responses_and_emit(
                session_id=session_id,
                selected_model_id=selected_model_id,
                system_prompt=system_prompt,
                user_text=user_text,
                max_tokens=chat_settings["max_tokens"],
                reasoning_effort=chat_settings.get("reasoning_effort"),
            )
        else:
            full_text = _invoke_bedrock_stream_and_emit(
                session_id=session_id,
                selected_model_id=selected_model_id,
                system_prompt=system_prompt,
                user_text=user_text,
                temperature=chat_settings["temperature"],
                max_tokens=chat_settings["max_tokens"],
                reasoning_effort=chat_settings.get("reasoning_effort"),
            )
        elapsed_s = time.time() - t_start
        cleaned = _remove_text_between_brackets(full_text).strip("\n")
        logger.info(
            "Chat model answered in %.1fs (model=%s, chars=%d)",
            elapsed_s,
            selected_model_id,
            len(cleaned),
        )

        # --- 6. Publish final answer ---------------------------------------
        _emit(
            session_id=session_id,
            method="assistant_final",
            status="COMPLETE",
            content=cleaned,
            model_id=selected_model_id,
            is_processing=False,
        )
        # Persist for the non-streaming (GovCloud poll) path. No-op when
        # CHAT_MESSAGES_TABLE is unset (commercial/streaming builds).
        _persist_chat_messages(session_id, prompt, cleaned)
        return {"ok": True, "turnId": turn_id}

    except Exception as e:  # noqa: BLE001
        # An unexpected failure here is most often a Bedrock or S3 call, whose
        # message names the processor's role, the account and the resource it was
        # refused on. The detail is logged under a request id and the caller is
        # given that id, on the streamed event and on the stored reply alike.
        message = caller_safe_error_message(
            e, operation="chatWithDocument", context=context
        )
        _emit(
            session_id=session_id,
            method="assistant_error",
            status="ERROR",
            content=message,
            is_processing=False,
        )
        # Persist the error as the assistant reply so a polling client sees a
        # terminal message instead of waiting until timeout.
        _persist_chat_messages(session_id, prompt, f"Error: {message}")
        return {"ok": False, "error": message}
