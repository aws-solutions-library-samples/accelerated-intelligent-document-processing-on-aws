# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Lambda function to process agent chat messages with streaming support.

This function creates a conversational orchestrator with all registered agents
and streams responses in real-time via AppSync subscriptions.
"""

import asyncio
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime

import boto3
import botocore.exceptions
from idp_common.api_adapter import caller_safe_error_message, caller_safe_error_summary
from idp_common.agents.analytics import get_analytics_config
from idp_common.config_scope import unscoped_is_denied
from idp_common.agents.common.caller_context import (
    caller_claims_from_identity,
    caller_scope,
)
from idp_common.agents.common.chat_text import visible_chat_text
from idp_common.agents.common.config import configure_logging
from idp_common.agents.factory import agent_factory
from idp_common.chat_session_agents import (
    SESSION_DATA_RESULTS_EVENT,
    SESSION_REPLACED_EVENT,
    needs_new_session,
    orchestrator_selection,
    requested_opt_ins,
)
from idp_common.chat_session_owner import (
    claim_chat_session,
    has_stored_messages,
    holds_data_results,
    holds_session_row,
    record_data_results,
)
from idp_common.config.hook_only import (
    HookOnlyFeatureRefused,
    HookOnlyPolicyUnconfirmed,
    refuse_if_active_profile_is_hook_only,
)
from idp_common.utils.log_sanitizer import sanitize_event_for_logging
from idp_common.cognito_groups import groups_from_claim
from idp_common.ui_language import resolve_ui_locale

# Import Bedrock error handling
try:
    from idp_common.agents.common.bedrock_error_messages import (
        BedrockErrorMessageHandler,
    )
    _BEDROCK_ERROR_HANDLING_AVAILABLE = True
except ImportError:
    _BEDROCK_ERROR_HANDLING_AVAILABLE = False
    BedrockErrorMessageHandler = None

# Configure logging for both application and Strands framework
configure_logging()

# Get logger for this module
logger = logging.getLogger(__name__)

# Sub-agent streaming is always enabled

# An AWS error code named in an exception's text: ``ThrottlingException``,
# ``AccessDeniedException``. The code says what kind of failure it was; the rest of
# the text is what names the role, the account and the resource.
_AWS_ERROR_CODE = re.compile(r"\b([A-Z][A-Za-z]*(?:Exception|Error))\b")


def _caller_error_details(error) -> str:
    """The ``technicalDetails`` a chat error frame may carry for ``error``.

    An exception is described by :func:`caller_safe_error_summary`. A string (a
    stop reason, a sub-agent's reported error) is described by the AWS error code
    it names, or not at all. The full text is logged where the error is caught.
    """
    if isinstance(error, BaseException):
        summary = caller_safe_error_summary(error)
        if not summary.startswith("an unexpected "):
            return summary
        error = str(error)
    match = _AWS_ERROR_CODE.search(str(error or ""))
    if match:
        return f"an AWS call returned {match.group(1)}"
    return "the details are in the server log"

_CHAT_MESSAGES_TABLE = os.environ.get("CHAT_MESSAGES_TABLE")
_CHAT_SESSIONS_TABLE = os.environ.get("CHAT_SESSIONS_TABLE")
_CHAT_SESSION_OWNERS_TABLE = os.environ.get("CHAT_SESSION_OWNERS_TABLE")
_DATA_RETENTION_DAYS = int(os.environ.get("DATA_RETENTION_DAYS", "365"))

# Agent Chat is available to Admin/Author/Viewer. This deployment declares FIVE
# Cognito groups (Admin, Annotator, Author, Reviewer, Viewer — see the
# AWS::Cognito::UserPoolGroup resources in template.yaml), so the excluded set is
# Reviewer AND Annotator. Must stay equal to _AGENT_CHAT_GROUPS in the
# agent_chat_resolver — the two enforce the same operation on two different entry
# paths.
_AGENT_CHAT_GROUPS = ("Admin", "Author", "Viewer")
_QUICK_START_ROLES = ("Admin",)


def _caller_in_groups(event, allowed):
    """Defense-in-depth RBAC check against the caller's Cognito groups.

    Same idiom as ``_caller_in_groups`` in the agent_chat_resolver, so the two
    entry paths to Agent Chat read the caller's groups the same way.

    A caller whose groups are known always carries a non-None ``identity``;
    invocations that carry none are IAM-gated backend calls and are handled by
    ``_enforce_agent_chat_groups`` rather than here.
    """
    groups = groups_from_claim(
        (event.get("identity") or {}).get("claims", {}).get("cognito:groups")
    )
    return bool(set(allowed).intersection(groups))


def _quick_start_enabled():
    """Whether this deployment offers Quick Start: ``EnableQuickStartWidget``.

    The template sets ``QUICK_START_ENABLED`` from that parameter on every function
    that can run a Quick Start turn. Unset reads as the parameter's default.
    """
    return os.environ.get("QUICK_START_ENABLED", "true").strip().lower() != "false"


def _enforce_agent_chat_groups(event):
    """Reject a caller who is not in a group permitted to use Agent Chat, and a
    Quick Start turn (``method`` ``quick_start``) from anyone but an Admin, or from
    anyone at all on a deployment that turns Quick Start off.

    The resolver in front of the dispatcher path already applies this check; this
    is the same gate applied where the work actually happens, so an invocation
    that arrives by another route is subject to it too.

    ``PermissionError`` is raised for consistency with the resolver, but note
    where the HTTP 403 on the dispatcher path actually comes from: it is the
    *resolver's own* ``PermissionError``. The dispatcher invokes the resolver
    synchronously and reads ``errorType`` out of the invoke response
    (``nested/api-resolvers/src/lambda/http_api_dispatcher/index.py``), so only
    an exception from the resolver reaches that mapping. The resolver in turn
    invokes THIS function with ``InvocationType="Event"``, and an async
    invocation returns no payload to inspect — by the time this runs the client
    already holds the resolver's 200. An exception raised here is therefore
    logged, retried by Lambda, and never seen by the caller.

    The same is true on the streaming path, for a different reason: see
    ``_enforce_groups_or_403`` in src/lambda/chat_stream_processor/app.py, which
    applies this gate synchronously in the route so a denial can still become a
    real 403 before the response is committed. This copy of the check remains the
    last line of defence for any invocation that reaches the function directly.

    Invocations with no ``identity`` are not group-checked: they are backend
    paths (a direct ``lambda:InvokeFunction``), gated by IAM instead. Both chat
    routes forward one: the resolver from the dispatcher's claims, and the
    streaming route from the verified ID token (``_caller_identity`` in
    src/lambda/chat_stream_processor/app.py).
    """
    if event.get("method") == "quick_start" and not _quick_start_enabled():
        logger.warning("Rejecting Quick Start: it is turned off for this deployment")
        raise PermissionError("Quick Start is turned off for this deployment")
    if event.get("identity") is None:
        return
    if not _caller_in_groups(event, _AGENT_CHAT_GROUPS):
        logger.warning("Rejecting agent chat: caller is not in an authorized group")
        raise PermissionError(
            "Unauthorized: Agent Chat requires Admin, Author or Viewer group"
        )
    # Tenant isolation, from Strict or an external grant source: agents read across
    # every tenant's documents, so nothing scopes them to one. Same rule the
    # resolver applies.
    if unscoped_is_denied() and not _caller_in_groups(event, ("Admin",)):
        logger.warning(
            "Rejecting agent chat: tenant isolation restricts Agent Chat to Admin"
        )
        raise PermissionError(
            "Unauthorized: this deployment runs with tenant isolation, where "
            "Agent Chat (which reads across every tenant's documents) is limited to "
            "the Admin group"
        )
    if event.get("method") == "quick_start" and not _caller_in_groups(
        event, _QUICK_START_ROLES
    ):
        logger.warning("Rejecting Quick Start: caller is not an Admin")
        raise PermissionError("Unauthorized: Quick Start requires the Admin group")


def _refuse_if_hook_only(method):
    """Raise ``HookOnlyFeatureRefused`` while the active profile is hook-only.

    Quick Start and the companion chat call Bedrock through Strands agents, and
    those calls cannot go through a LambdaHook, so a hook-only profile
    (``model_routing.require_lambda_hook``) turns both off. Not an authorization
    check, so it is kept apart from ``_enforce_agent_chat_groups`` and runs after
    it: a caller who may not use Agent Chat at all is told that first.

    The streaming route calls this before the response is committed and answers
    409 with the message (503 for ``HookOnlyPolicyUnconfirmed``, whose message
    says to retry). ``_handle_turn`` calls it before any agent is built and
    answers with the message as the turn's reply, which is how the REST path,
    whose resolver has already returned, shows it.
    """
    feature = "quick_start" if method == "quick_start" else "agent_companion_chat"
    refuse_if_active_profile_is_hook_only(feature)


def _answer_hook_only_refusal(event, caller_sub, message, status=409):
    """Deliver a hook-only refusal as the turn's reply, with no agent built.

    Sent to the stream sink when one is installed, and stored as the assistant
    reply so the polling UI (``getChatMessages``) shows it. On the REST path the
    resolver has stored the user message already (``persistUserMessage`` false).
    ``status`` is 503 for ``HookOnlyPolicyUnconfirmed``, whose message says to
    retry: the profile could not be read, rather than being hook-only.
    """
    session_id = event.get("sessionId")
    method = event.get("method", "chat")
    if session_id and _active_sink is not None:
        _active_sink(
            session_id=str(session_id),
            content=message,
            method="assistant_error",
            is_processing=False,
            tool_metadata=None,
        )
    _persist_chat_turn(
        session_id,
        caller_sub,
        "quick_start" if method == "quick_start" else "chat",
        event.get("prompt", ""),
        message,
        persist_user_message=event.get("persistUserMessage", True),
    )
    return {"statusCode": status, "body": message}


def _owner_sub(event):
    """The Cognito ``sub`` of the signed-in user this turn belongs to, or ``""``.

    Read from ``identity``, which only an invoking transport sets: the
    agent_chat resolver forwards the claims API Gateway verified, and the
    streaming endpoint forwards the claims of the ID token it verified. A
    request-body value is never a source for it. ``""`` for an invocation with no
    identity, which then runs with no memory and stores nothing.
    """
    identity = event.get("identity")
    if not isinstance(identity, dict):
        return ""
    return str((identity.get("claims") or {}).get("sub") or "")


def _enforce_session_owner(event, session_id, owner_sub, caller_sub):
    """Refuse a turn on a session id another user owns, before memory loads.

    Registers the id to the caller when nobody owns it yet and it has no stored
    history (see ``idp_common.chat_session_owner``). The entry paths make the same
    check first — the agent_chat resolver before it stores the user message, the
    streaming endpoint before it opens the stream — so this is the same rule
    applied where the work happens. Deliberately outside the handler's
    ``try``, for the reason ``_enforce_agent_chat_groups`` is: inside it a
    refusal would become an error message rather than a refusal.

    Fails closed: with the owner table unconfigured, or a DynamoDB error, the
    turn is refused rather than run against history nobody could attribute.
    """
    if not owner_sub:
        return
    if not session_id:
        return  # rejected by the handler's own parameter validation
    if not (_CHAT_SESSION_OWNERS_TABLE and _CHAT_MESSAGES_TABLE and _CHAT_SESSIONS_TABLE):
        raise PermissionError(
            "Unauthorized: chat session ownership cannot be verified on this "
            "deployment"
        )
    dynamodb = boto3.resource("dynamodb")
    messages_table = dynamodb.Table(_CHAT_MESSAGES_TABLE)
    sessions_table = dynamodb.Table(_CHAT_SESSIONS_TABLE)
    owned = claim_chat_session(
        dynamodb.Table(_CHAT_SESSION_OWNERS_TABLE),
        session_id,
        owner_sub,
        expires_after=int(time.time()) + (_DATA_RETENTION_DAYS * 24 * 60 * 60),
        allow_new=True,
        has_stored_messages=lambda: has_stored_messages(messages_table, session_id),
        holds_earlier_record=lambda: holds_session_row(
            sessions_table, caller_sub, session_id
        ),
    )
    if not owned:
        logger.warning("Rejecting agent chat: the session belongs to another user")
        raise PermissionError("Unauthorized: this chat session belongs to another user")


def _owners_table():
    return boto3.resource("dynamodb").Table(_CHAT_SESSION_OWNERS_TABLE)


def _session_holds_data_results(session_id, owner_sub):
    """Whether this session already holds Analytics or Error Analyzer results.

    Read from the session's owner row (``idp_common.chat_session_owner``). False
    for a turn with no signed-in user: such a turn is built without memory, so no
    earlier result reaches it. A read that fails answers True, which leaves
    the opt-in agents out of this turn, or moves an opt-in turn to a new
    session where the processor persists the turn itself.
    """
    if not owner_sub or not session_id:
        return False
    try:
        return holds_data_results(_owners_table(), session_id)
    except Exception as e:
        logger.warning(
            f"Could not read the data-results flag for session {session_id}; "
            f"leaving opt-in agents out of this turn: {e}"
        )
        return True


def _emit_session_event(session_id, method, content=""):
    """Send a session-level event to the stream, when one is attached."""
    if _active_sink is None:
        return
    try:
        _active_sink(
            session_id=str(session_id),
            content=content,
            method=method,
            is_processing=True,
            tool_metadata=None,
        )
    except Exception as e:
        logger.warning(f"Could not send {method} event: {e}")


def _data_results_recorder(session_id, owner_sub):
    """What the turn's gate calls the first time a data agent returns a result.

    Writes the flag on the session's owner row and tells the stream. Raises when
    the flag could not be written, so the orchestrator withholds the result
    instead of carrying it into memory unrecorded. ``None`` for a turn with no
    signed-in user, which has no memory to carry anything forward.
    """
    if not owner_sub:
        return None

    def record():
        if not record_data_results(
            _owners_table(), session_id, owner_sub, int(time.time())
        ):
            raise RuntimeError(
                "the session's owner record is missing, so its data results "
                "could not be recorded"
            )
        logger.info(f"Session {session_id} now holds data-agent results")
        _emit_session_event(session_id, SESSION_DATA_RESULTS_EVENT)

    return record


def _persist_chat_turn(
    session_id,
    user_id,
    surface,
    prompt,
    assistant_text,
    persist_user_message=True,
    result_format=None,
):
    """Persist a chat turn to the history tables.

    ``result_format`` is stored on the assistant reply as ``resultFormat`` when it
    is given: whether an agent told the result format returned a result object in
    this turn (see ``stream_agent_response``). The chat client does not search a
    stored reply for a result object when it is false, and searches one stored
    without it (before it was recorded) the way it always did.

    ``persist_user_message=False`` is used when the invoker (the agent_chat
    resolver on the non-streaming path) has ALREADY stored the user message and
    session metadata — then only the assistant reply is written here, and the
    session messageCount is bumped by 1 instead of 2.
    """
    if not session_id or not user_id:
        logger.warning(
            "No caller identity for session %s; skipping chat history write "
            "(assistant reply will NOT be visible to the polling UI path)",
            session_id,
        )
        return
    if not _CHAT_MESSAGES_TABLE or not _CHAT_SESSIONS_TABLE:
        logger.warning("Chat persistence tables not configured; skipping history write")
        return
    try:
        dynamodb = boto3.resource("dynamodb")
        messages_table = dynamodb.Table(_CHAT_MESSAGES_TABLE)
        sessions_table = dynamodb.Table(_CHAT_SESSIONS_TABLE)
        expires_after = int(time.time()) + (_DATA_RETENTION_DAYS * 24 * 60 * 60)
        user_ts = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        if persist_user_message:
            messages_table.put_item(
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
            assistant_item = {
                "PK": session_id,
                "SK": assistant_ts,
                "role": "assistant",
                "content": assistant_text,
                "timestamp": assistant_ts,
                "isProcessing": False,
                "ExpiresAfter": expires_after,
            }
            if result_format is not None:
                assistant_item["resultFormat"] = bool(result_format)
            messages_table.put_item(Item=assistant_item)
        visible = visible_chat_text(prompt)
        last_message = visible[:100] + "..." if len(visible) > 100 else visible
        # Count only the messages THIS call stored.
        stored_count = (1 if persist_user_message else 0) + (1 if assistant_text else 0)
        existing = sessions_table.get_item(
            Key={"userId": user_id, "sessionId": session_id}
        ).get("Item")
        if existing:
            if not last_message:
                last_message = existing.get("lastMessage", "")
            if stored_count:
                sessions_table.update_item(
                    Key={"userId": user_id, "sessionId": session_id},
                    UpdateExpression=(
                        "SET updatedAt = :ts, messageCount = messageCount + :inc, "
                        "lastMessage = :last, surface = :surface"
                    ),
                    ExpressionAttributeValues={
                        ":ts": user_ts,
                        ":inc": stored_count,
                        ":last": last_message,
                        ":surface": surface,
                    },
                )
        else:
            title = visible or "Quick Start"
            if len(title) > 50:
                title = title[:47] + "..."
            sessions_table.put_item(
                Item={
                    "userId": user_id,
                    "sessionId": session_id,
                    "title": title,
                    "createdAt": user_ts,
                    "updatedAt": user_ts,
                    # The user message exists in the session even when the
                    # resolver stored it (persist_user_message=False), so the
                    # count includes it either way on first write.
                    "messageCount": 2 if assistant_text else 1,
                    "lastMessage": last_message,
                    "surface": surface,
                    "ExpiresAfter": expires_after,
                }
            )
    except Exception as e:
        logger.error(f"Failed to persist chat turn for session {session_id}: {e}")


# Track Lambda cold/warm starts for debugging
_lambda_invocation_count = 0

# Global client cache for warm Lambda containers
# Reusing clients significantly reduces latency in warm starts
_client_cache = {}

def get_cached_boto3_session():
    """
    Get or create a cached boto3 session for warm Lambda containers.

    Returns:
        Cached boto3.Session instance
    """
    global _client_cache

    if 'session' not in _client_cache:
        _client_cache['session'] = boto3.Session()
        logger.info("Created new boto3 session (will be cached for warm starts)")
    else:
        logger.info("Reusing cached boto3 session from warm container")

    return _client_cache['session']


# --- Emission sink -------------------------------------------------------
#
# Streaming events flow through ``publish_stream_update`` to the active sink.
# This processor always runs behind the Lambda Function URL streaming endpoint
# (``chat_stream_processor``), which injects a sink via ``set_sink`` that writes
# SSE ``data: {json}`` chunks to the HTTP response stream. If no sink is
# installed, events are dropped with a warning — there is no AppSync fallback.
#
# A sink is a callable: sink(session_id, content, method, is_processing,
# tool_metadata) -> None (it may be sync; it is invoked from async code). The
# final message (``assistant_final_response``) also passes ``result_format``.
_active_sink = None

# The key of the event the orchestrator's sub-agent tool yields when an agent
# told the result format returned a result object: ``RESULT_FORMAT_EVENT`` in
# ``idp_common.agents.common.response_utils``, spelled out here because the
# suites that load this module stub idp_common. ``test_result_format_flag.py``
# asserts the two are equal.
_RESULT_FORMAT_EVENT = "result_format_result"


def set_sink(sink) -> None:
    """Install the emission sink (used by the streaming endpoint).

    Pass ``None`` to clear the installed sink.
    """
    global _active_sink
    _active_sink = sink


_THINKING_OPEN = "<thinking>"
_THINKING_CLOSE = "</thinking>"


def _longest_partial_tag_suffix(text, tag):
    """
    Length of the longest proper prefix of ``tag`` that ``text`` ends with.

    This is how many trailing characters cannot yet be classified: they may turn
    out to be the front of a tag that the next chunk completes. Zero means the
    whole of ``text`` is decided.
    """
    for length in range(min(len(tag) - 1, len(text)), 0, -1):
        if text.endswith(tag[:length]):
            return length
    return 0


class ThinkingFilter:
    """
    Remove ``<thinking>...</thinking>`` from a stream that arrives in pieces.

    A chunk boundary can fall anywhere — a ``{"data": ...}`` event carries one
    Bedrock ``contentBlockDelta`` verbatim and unbuffered, so the split point is
    chosen by the service and can land in the middle of either tag. Deciding what
    to show by re-running a regex over the accumulated buffer cannot cope with
    that: with no closing tag in the buffer yet the block matches nothing, so the
    reasoning is streamed to the browser, and when the closing tag finally arrives
    the cleaned text is *shorter* than the character count already emitted, so the
    answer that follows is dropped or sent from the middle.

    So this holds a boundary instead of re-deriving one. Text is released only
    once it is known to sit outside a block, which means holding back any trailing
    run of characters that could still be the front of a tag. Whatever is released
    is final: the emitted text only ever grows, so the ``assistant_stream`` deltas
    the UI *appends* stay a correct prefix of the answer at every moment, and there
    is no cursor into a buffer that shrinks underneath it. The held state is
    bounded at ``len(tag) - 1`` characters.

    An instance is **single-use**: ``close`` drains what is held but does not
    return the instance to its opening state, so ``stream_agent_response`` builds
    one per response rather than reusing one.
    """

    def __init__(self):
        self._held = ""
        self._pending_space = ""
        self._inside = False
        self._started = False

    def feed(self, chunk):
        """Add a streamed chunk and return the text that is now safe to emit."""
        self._held += chunk
        released = []

        while True:
            if self._inside:
                end = self._held.find(_THINKING_CLOSE)
                if end != -1:
                    self._held = self._held[end + len(_THINKING_CLOSE):]
                    self._inside = False
                    continue
                # Still inside the block: this is reasoning and is discarded, bar
                # any tail that could be the start of the closing tag.
                keep = _longest_partial_tag_suffix(self._held, _THINKING_CLOSE)
                self._held = self._held[len(self._held) - keep:] if keep else ""
                break

            start = self._held.find(_THINKING_OPEN)
            if start != -1:
                released.append(self._held[:start])
                self._held = self._held[start + len(_THINKING_OPEN):]
                self._inside = True
                continue
            keep = _longest_partial_tag_suffix(self._held, _THINKING_OPEN)
            if keep:
                released.append(self._held[:len(self._held) - keep])
                self._held = self._held[len(self._held) - keep:]
            else:
                released.append(self._held)
                self._held = ""
            break

        return self._present("".join(released))

    def close(self):
        """
        Return whatever is still held and is genuinely text, once per response.

        A response that ends mid-tag leaves a few held characters that no chunk
        will ever complete; they are ordinary text and are released, because
        silently dropping the end of an answer is the same class of failure as
        dropping the start of one. A response that ends inside an unterminated
        block leaves reasoning, which is discarded — an agent that stops
        mid-thought has no answer to show, and showing the thought is the defect
        this class exists to prevent.
        """
        tail = "" if self._inside else self._held
        self._held = ""
        return self._present(tail)

    def _present(self, text):
        """
        Apply the whitespace trimming the previous whole-buffer ``.strip()`` gave.

        Leading whitespace is dropped until the first real output. Trailing
        whitespace is *deferred* rather than dropped, because more text may follow
        it and the space between two words belongs on screen — so it is emitted in
        front of whatever comes next, and a run still deferred when the stream ends
        is never emitted. That is what the old whole-buffer ``.strip()`` amounted
        to, and keeping it is what makes this a no-op for every response that
        contains no block at all.
        """
        text = self._pending_space + text
        self._pending_space = ""
        if text and not self._started:
            text = text.lstrip()
        visible = text.rstrip()
        self._pending_space = text[len(visible):]
        if visible:
            self._started = True
        return visible


async def publish_stream_update(
    appsync_client,
    session_id,
    content,
    method,
    message_id,
    is_processing=True,
    tool_metadata=None,
    result_format=None,
):
    """
    Publish a streaming update to the active emission sink.

    This processor always runs behind the Lambda Function URL streaming
    endpoint, which installs a sink via ``set_sink``. The ``appsync_client``
    parameter is retained for call-site compatibility but is unused — there is
    no AppSync fallback. If no sink is installed, the event is dropped with a
    warning.

    Args:
        appsync_client: Unused (retained for call-site compatibility).
        session_id: The conversation session ID
        content: The content to send
        method: The message method (e.g., "assistant_stream", "assistant_final_response")
        message_id: Unique ID for this message
        is_processing: Whether the agent is still processing
        tool_metadata: Optional tool metadata for tool-related messages
        result_format: For the final message, whether an agent told the result
            format returned a result object in this turn; passed to the sink only
            when given

    Returns:
        None
    """
    try:
        # Clean and truncate content if needed
        cleaned_content = str(content).replace('\r', ' ')
        if len(cleaned_content) > 10000:
            cleaned_content = cleaned_content[:10000] + "..."

        if _active_sink is None:
            logger.warning(
                "No emission sink installed; dropping agent chat event "
                "(method=%s)",
                method,
            )
            return None

        # Route the event to the streaming sink. The sink mirrors the same
        # payload shape the UI consumes.
        extra = {} if result_format is None else {"result_format": bool(result_format)}
        _active_sink(
            session_id=str(session_id),
            content=cleaned_content,
            method=method,
            is_processing=bool(is_processing),
            tool_metadata=tool_metadata,
            **extra,
        )
        logger.info(f"Published message via stream sink: {method}")
        return None

    except Exception as e:
        logger.error(f"Error publishing stream update: {e}")
        return None


async def stream_agent_response(
    appsync_client, orchestrator, prompt, session_id, turn=None
):
    """
    Stream agent responses in real-time.

    ``turn``, a dict when given, receives ``result_format``: whether a sub-agent
    told the result format returned a result object (the orchestrator's
    ``_RESULT_FORMAT_EVENT``). It is sent on the final message as
    ``resultFormat`` and stored with the reply, because the final reply is the
    orchestrator's and the chat client has no other way to tell an Analytics
    table from another agent's prose quoting the format's example.
    
    This function processes the user's prompt through the orchestrator and
    streams the response chunks as they're generated, providing a real-time
    conversational experience.
    
    Args:
        orchestrator: The conversational orchestrator agent
        prompt: The user's message
        session_id: The conversation session ID
        
    Returns:
        The final displayed text (without thinking tags)
    """
    try:
        # One filter per response: it carries a boundary through the whole stream
        # and `close` does not reset it (see ThinkingFilter).
        thinking = ThinkingFilter()
        displayed_text = ""
        message_id = str(uuid.uuid4())
        current_subagent = None
        current_tool_use_id = None
        sent_subagent_starts = set()  # Track which tool use IDs we've already sent starts for
        sent_tool_use_ids = set()  # Track which nested tool use IDs we've already announced
        tool_input_buffers = {}  # Track input text sent for each tool use ID
        skip_content = False  # Flag to skip content containing JSON markers
        result_format = False
        if turn is not None:
            turn["result_format"] = False

        async def release_held_text():
            """
            Emit whatever the filter withheld, once no further chunk can arrive.

            Sent as an ``assistant_stream`` delta rather than folded into the final
            message only, because the UI appends those deltas and a stream that
            ends without a ``result`` event has no final message to correct them.
            """
            nonlocal displayed_text
            tail = thinking.close()
            if tail:
                displayed_text += tail
                await publish_stream_update(
                    appsync_client,
                    session_id,
                    tail,
                    "assistant_stream",
                    message_id,
                    True
                )

        logger.info(f"Starting to stream response for session {session_id}")
        
        # Stream the agent's response asynchronously
        async for event in orchestrator.stream_async(prompt):
            
            # Handle force_stop events (Strands internal error handling)
            # This happens when a sub-agent encounters an error like serviceUnavailableException
            if "force_stop" in event or "force_stop_reason" in event:
                force_stop_reason = event.get("force_stop_reason", "Unknown error")
                logger.error(f"Force stop event received: {force_stop_reason}")
                
                # Check if this is a Bedrock-related error
                error_str = str(force_stop_reason)
                is_bedrock_error = any(err in error_str for err in [
                    "serviceUnavailableException",
                    "ServiceUnavailableException", 
                    "ThrottlingException",
                    "throttlingException",
                    "ModelErrorException",
                    "EventStreamError",
                    "Bedrock is unable to process"
                ])
                
                if is_bedrock_error and _BEDROCK_ERROR_HANDLING_AVAILABLE and BedrockErrorMessageHandler:
                    # Create a mock exception to pass to the error handler
                    try:
                        error_info = BedrockErrorMessageHandler.format_error_for_frontend(
                            Exception(error_str)
                        )
                        error_content = json.dumps({
                            "type": "bedrock_error",
                            "errorInfo": error_info
                        })
                    except Exception as format_error:
                        logger.warning(f"Failed to format force_stop error: {format_error}")
                        error_content = json.dumps({
                            "type": "bedrock_error",
                            "errorInfo": {
                                "errorType": "service_unavailable",
                                "message": "The AI service is temporarily unavailable. Please try again in a moment.",
                                "technicalDetails": _caller_error_details(error_str),
                                "retryRecommended": True,
                                "retryDelaySeconds": 30,
                                "actionRecommendations": [
                                    "Wait a moment and try your request again",
                                    "The service may be experiencing high demand"
                                ],
                                "isTransient": True,
                                "retryAttempts": 0
                            }
                        })
                else:
                    error_content = json.dumps({
                        "type": "bedrock_error",
                        "errorInfo": {
                            "errorType": "agent_error",
                            "message": "An error occurred while processing your request.",
                            "technicalDetails": _caller_error_details(error_str),
                            "retryRecommended": True,
                            "retryDelaySeconds": 10,
                            "actionRecommendations": [
                                "Try your request again",
                                "If the problem persists, try a simpler query"
                            ],
                            "isTransient": True,
                            "retryAttempts": 0
                        }
                    })
                
                # Publish the error to the frontend
                try:
                    await publish_stream_update(
                        appsync_client,
                        session_id,
                        error_content,
                        "assistant_error",
                        message_id,
                        False
                    )
                    logger.info("Published force_stop error to frontend")
                except Exception as publish_error:
                    logger.error(f"Failed to publish force_stop error: {publish_error}")
                
                # Continue processing - the orchestrator may recover or provide a graceful response
                continue
            
            if "data" in event:
                # Handle streaming chunk
                chunk_text = event["data"]

                # Text the filter releases is outside every thinking block and is
                # final, so it can be appended and sent as a delta. There is no
                # cursor into a buffer here: nothing already sent is ever revised.
                new_text = thinking.feed(chunk_text)

                if new_text:
                    displayed_text += new_text

                    # Publish the chunk to the streaming sink
                    await publish_stream_update(
                        appsync_client,
                        session_id, 
                        new_text, 
                        "assistant_stream", 
                        message_id, 
                        True
                    )
            
            # Handle sub-agent start (tool use detected)
            elif "current_tool_use" in event:
                tool_use = event["current_tool_use"]
                tool_name = tool_use.get("name")
                
                if tool_name:
                    current_subagent = tool_name
                    current_tool_use_id = tool_use.get("toolUseId")
                    skip_content = False  # Reset skip flag for new agent message
                    
                    # Check if we've already sent a start message for this tool use ID
                    if current_tool_use_id not in sent_subagent_starts:
                        # Mark this tool use ID as having a start message sent
                        sent_subagent_starts.add(current_tool_use_id)
                        
                        # Extract display name
                        agent_display_name = tool_name.replace("_agent", "").replace("_", " ").title()

                        # Publish sub-agent start event
                        try:
                            await publish_stream_update(
                                appsync_client,
                                session_id,
                                json.dumps({
                                    "type": "subagent_start",
                                    "agent_name": agent_display_name,
                                    "tool_name": tool_name,
                                    "tool_use_id": current_tool_use_id
                                }),
                                "subagent_start",
                                message_id,
                                True
                            )
                            logger.info(f"Sub-agent started: {agent_display_name} ({tool_name})")
                        except Exception as e:
                            logger.error(f"Failed to publish subagent_start event: {e}")
                            # Continue processing even if publish fails
                    else:
                        logger.debug(f"Skipping duplicate subagent_start for tool use ID: {current_tool_use_id}")
            
            # Handle sub-agent streaming output
            elif "tool_stream_event" in event:
                tool_stream = event["tool_stream_event"]
                tool_data = tool_stream.get("data")
                
                # Skip low-level Bedrock events
                if isinstance(tool_data, dict) and any(key in tool_data for key in ["init_event_loop", "start_event_loop", "start", "event"]):
                    logger.debug(f"Skipping low-level event: {list(tool_data.keys())}")
                    continue
                
                # Log what we received for debugging
                logger.debug(f"Received tool_stream_event: data type={type(tool_data)}, data={str(tool_data)[:200]}")
                
                # Check if this is a Bedrock error event from sub-agent
                if isinstance(tool_data, dict) and tool_data.get("bedrock_error"):
                    error_message = tool_data.get("error_message", "Unknown error")
                    agent_id = tool_data.get("agent_id", "unknown")
                    logger.error(f"Bedrock error from sub-agent {agent_id}: {error_message}")
                    
                    # Format and publish the error to frontend
                    if _BEDROCK_ERROR_HANDLING_AVAILABLE and BedrockErrorMessageHandler:
                        try:
                            error_info = BedrockErrorMessageHandler.format_error_for_frontend(
                                Exception(error_message)
                            )
                            error_content = json.dumps({
                                "type": "bedrock_error",
                                "errorInfo": error_info
                            })
                        except Exception as format_error:
                            logger.warning(f"Failed to format sub-agent Bedrock error: {format_error}")
                            error_content = json.dumps({
                                "type": "bedrock_error",
                                "errorInfo": {
                                    "errorType": "service_unavailable",
                                    "message": "The AI service is temporarily unavailable. Please try again in a moment.",
                                    "technicalDetails": _caller_error_details(error_message),
                                    "actionRecommendations": [
                                        "Wait a moment and try your request again",
                                        "The service may be experiencing high demand"
                                    ],
                                    "retryAttempts": 0
                                }
                            })
                    else:
                        error_content = json.dumps({
                            "type": "bedrock_error",
                            "errorInfo": {
                                "errorType": "service_unavailable",
                                "message": "The AI service is temporarily unavailable. Please try again in a moment.",
                                "technicalDetails": _caller_error_details(error_message),
                                "actionRecommendations": [
                                    "Wait a moment and try your request again",
                                    "The service may be experiencing high demand"
                                ],
                                "retryAttempts": 0
                            }
                        })
                    
                    # Publish the error to the frontend
                    try:
                        await publish_stream_update(
                            appsync_client,
                            session_id,
                            error_content,
                            "assistant_error",
                            message_id,
                            False
                        )
                        logger.info("Published sub-agent Bedrock error to frontend")
                    except Exception as publish_error:
                        logger.error(f"Failed to publish sub-agent Bedrock error: {publish_error}")
                    
                    # Continue processing - the orchestrator will handle the error gracefully
                    continue
                
                # A result from an agent told the result format: recorded for the
                # final message, not streamed.
                elif isinstance(tool_data, dict) and tool_data.get(_RESULT_FORMAT_EVENT):
                    result_format = True
                    if turn is not None:
                        turn["result_format"] = True
                    logger.info(
                        "Result-format result from %s: %s",
                        tool_data.get("agent_id"),
                        tool_data.get("responseType"),
                    )

                # Check if this is a structured data detection event (special case - not streamed to FE)
                elif isinstance(tool_data, dict) and "structured_data_detected" in tool_data:
                    response_type = tool_data.get("responseType")
                    logger.info(f"Detected structured data response from tool stream: {response_type}")
                    
                    # Notify FE that structured data is coming
                    try:
                        await publish_stream_update(
                            appsync_client,
                            session_id,
                            json.dumps({
                                "type": "structured_data_start",
                                "responseType": response_type
                            }),
                            "structured_data_start",
                            message_id,
                            True
                        )
                        logger.info(f"Notified FE of {response_type} response")
                    except Exception as e:
                        logger.error(f"Failed to publish structured_data_start: {e}")

                
                # Handle string data (direct text streaming from sub-agent)
                elif isinstance(tool_data, str):
                    logger.debug(f"Sub-agent text stream (string): {tool_data[:100]}")
                    try:
                        await publish_stream_update(
                            appsync_client,
                            session_id,
                            tool_data,
                            "subagent_stream",
                            message_id,
                            True
                        )
                    except Exception as e:
                        logger.error(f"Failed to publish subagent_stream text: {e}")
                
                # Handle dict events from sub-agent
                elif isinstance(tool_data, dict):
                    content = None
                    
                    # Text streaming wrapped in dict
                    if "data" in tool_data:
                        content = tool_data["data"]
                        logger.debug(f"Sub-agent text stream (dict): {str(content)[:100]}")
                    
                    # Sub-agent calling its own tool
                    elif "current_tool_use" in tool_data:
                        tool_use = tool_data["current_tool_use"]
                        tool_name = tool_use.get("name", "unknown")
                        tool_use_id = tool_use.get("toolUseId")
                        tool_input_raw = tool_use.get("input", "")
                        
                        # Convert input to string for buffering
                        current_input = str(tool_input_raw) if tool_input_raw else ""
                        
                        # Check if this is the first time seeing this tool use
                        if tool_use_id and tool_use_id not in sent_tool_use_ids:
                            # First time - send tool execution start message (no streaming)
                            sent_tool_use_ids.add(tool_use_id)
                            tool_input_buffers[tool_use_id] = ""  # Initialize buffer
                            logger.info(f"Sub-agent {current_subagent} calling tool: {tool_name} (ID: {tool_use_id})")
                            
                            # Send tool execution start message for modal display
                            try:
                                await publish_stream_update(
                                    appsync_client,
                                    session_id,
                                    "tool_execution_start",
                                    "tool_execution_start",
                                    message_id,
                                    True,
                                    tool_metadata={
                                        "toolName": tool_name,
                                        "toolUseId": tool_use_id
                                    }
                                )
                                logger.info(f"Sent tool_execution_start for {tool_name} (ID: {tool_use_id})")
                                content = None  # Don't stream the header
                            except Exception as e:
                                logger.error(f"Failed to publish tool_execution_start: {e}")
                                # Fallback to original streaming behavior
                                content = f"\n\n**Using tool: {tool_name}**\n\n"
                        else:
                            # Subsequent updates - buffer execution details instead of streaming
                            previous_input = tool_input_buffers.get(tool_use_id, "")
                            
                            if len(current_input) > len(previous_input):
                                # New characters added - buffer instead of streaming
                                new_chars = current_input[len(previous_input):]
                                tool_input_buffers[tool_use_id] = current_input
                                logger.debug(f"Tool input delta buffered: {new_chars[:50]}")
                                content = None  # Don't stream execution details
                            else:
                                # No new characters
                                content = None
                    
                    # Sub-agent tool result
                    elif "message" in tool_data:
                        msg = tool_data["message"]
                        msg_role = msg.get("role")
                        
                        # Check if this is a tool result message
                        if msg_role == "user":
                            msg_content = msg.get("content", [])
                            for content_item in msg_content:
                                if isinstance(content_item, dict) and "toolResult" in content_item:
                                    tool_result = content_item["toolResult"]
                                    tool_use_id = tool_result.get("toolUseId")
                                    result_content = tool_result.get("content", [])
                                    
                                    # Try to extract meaningful result text
                                    result_text = ""
                                    for result_item in result_content:
                                        if isinstance(result_item, dict) and "text" in result_item:
                                            result_text = result_item["text"]
                                            break
                                    
                                    # Send tool execution complete with buffered execution details
                                    if tool_use_id and tool_use_id in tool_input_buffers:
                                        try:
                                            execution_content = tool_input_buffers[tool_use_id]
                                            await publish_stream_update(
                                                appsync_client,
                                                session_id,
                                                execution_content,
                                                "tool_execution_complete",
                                                message_id,
                                                True,
                                                tool_metadata={
                                                    "toolUseId": tool_use_id
                                                }
                                            )
                                            logger.info(f"Sent tool_execution_complete for {tool_use_id}")
                                        except Exception as e:
                                            logger.error(f"Failed to publish tool_execution_complete: {e}")
                                    
                                    # Send tool result start
                                    try:
                                        await publish_stream_update(
                                            appsync_client,
                                            session_id,
                                            "",
                                            "tool_result_start",
                                            message_id,
                                            True,
                                            tool_metadata={
                                                "toolUseId": tool_use_id
                                            }
                                        )
                                        logger.info(f"Sent tool_result_start for {tool_use_id}")
                                    except Exception as e:
                                        logger.error(f"Failed to publish tool_result_start: {e}")
                                    
                                    # Send tool result complete with result content
                                    try:
                                        result_content_to_send = result_text if result_text else "Tool completed"
                                        await publish_stream_update(
                                            appsync_client,
                                            session_id,
                                            result_content_to_send,
                                            "tool_result_complete",
                                            message_id,
                                            True,
                                            tool_metadata={
                                                "toolUseId": tool_use_id
                                            }
                                        )
                                        logger.info(f"Sent tool_result_complete for {tool_use_id}")
                                    except Exception as e:
                                        logger.error(f"Failed to publish tool_result_complete: {e}")
                                    
                                    content = None  # Don't stream result content since we sent it via tool lifecycle
                                    break
                        
                        if not content:
                            logger.debug(f"Sub-agent message event (skipping): role={msg_role}")
                    
                    else:
                        # Other dict events - log but don't send
                        logger.debug(f"Sub-agent other event (skipping): {list(tool_data.keys())}")
                    
                    # Only publish if we have content to send
                    if content:
                        # Check if content contains JSON marker and skip if so
                        logger.info(f"content {content}")
                        
                        if "{" in content:
                            skip_content = True
                            logger.info(f"skip_content {skip_content}")
                        elif not skip_content:
                            logger.info(f"not skippedcontent {content}")
                            try:
                                await publish_stream_update(
                                    appsync_client,
                                    session_id,
                                    content,
                                    "subagent_stream",
                                    message_id,
                                    True
                                )
                            except Exception as e:
                                logger.error(f"Failed to publish subagent_stream event: {e}")
                
                else:
                    logger.debug(f"tool_stream_event data doesn't match expected format: {tool_data}")
            
            # Handle sub-agent completion (tool result message)
            elif "message" in event:
                msg = event["message"]
                
                # Tool results come as user messages with toolResult content
                if msg.get("role") == "user":
                    for content in msg.get("content", []):
                        if "toolResult" in content:
                            tool_result = content["toolResult"]
                            
                            # Check if this is the current sub-agent completing
                            if tool_result.get("toolUseId") == current_tool_use_id:
                                # Publish sub-agent end event
                                try:
                                    await publish_stream_update(
                                        appsync_client,
                                        session_id,
                                        json.dumps({
                                            "type": "subagent_end",
                                            "agent_name": current_subagent,
                                            "tool_use_id": current_tool_use_id
                                        }),
                                        "subagent_end",
                                        message_id,
                                        True
                                    )
                                    logger.info(f"Sub-agent completed: {current_subagent}")
                                except Exception as e:
                                    logger.error(f"Failed to publish subagent_end event: {e}")
                                
                                # Reset current sub-agent
                                current_subagent = None
                                current_tool_use_id = None
            
            elif "result" in event:
                # Handle final response

                # Whatever the filter is still withholding is answer text no
                # further chunk will complete, so release it before the final.
                await release_held_text()

                # Publish the final response
                await publish_stream_update(
                    appsync_client,
                    session_id,
                    displayed_text,
                    "assistant_final_response",
                    message_id,
                    False,
                    result_format=result_format,
                )
                
                logger.info(f"Completed streaming for session {session_id}")
                break

        # A stream can end without a "result" event -- the force_stop branch above
        # `continue`s, so the generator can simply run out. `_persist_chat_turn`
        # writes this return value to the chat history table, so the held tail has
        # to be released here too or the stored answer is a few characters short.
        # `close` is idempotent for the value it returns, so the normal path
        # reaching this line after the branch above gets "".
        await release_held_text()

        return displayed_text

    except (botocore.exceptions.ClientError, botocore.exceptions.EventStreamError) as e:
        # Handle Bedrock-specific errors (raised after boto3 Config retries are exhausted)
        logger.error(f"Bedrock error in stream_agent_response: {e}")
        
        # Get user-friendly error information using BedrockErrorMessageHandler
        if _BEDROCK_ERROR_HANDLING_AVAILABLE and BedrockErrorMessageHandler:
            try:
                error_info = BedrockErrorMessageHandler.format_error_for_frontend(e)
                error_content = json.dumps({
                    "type": "bedrock_error",
                    "errorInfo": error_info
                })
            except Exception as format_error:
                logger.warning(f"Failed to format Bedrock error: {format_error}")
                error_content = json.dumps({
                    "type": "bedrock_error",
                    "errorInfo": {
                        "errorType": "service_error",
                        "message": "The AI service encountered an error. Please try again.",
                        "technicalDetails": _caller_error_details(e),
                        "retryRecommended": True,
                        "retryDelaySeconds": 30,
                        "actionRecommendations": [
                            "Wait a moment and try your request again",
                            "Check if the issue persists after a few minutes"
                        ],
                        "isTransient": True,
                        "retryAttempts": 0
                    }
                })
        else:
            error_content = "Service temporarily unavailable: " + caller_safe_error_message(
                e, operation="agent chat"
            )
        
        # Publish structured error message
        try:
            await publish_stream_update(
                appsync_client,
                session_id, 
                error_content, 
                "assistant_error", 
                message_id, 
                False
            )
        except Exception as publish_error:
            logger.error(f"Failed to publish Bedrock error message: {publish_error}")
        raise
        
    except Exception as e:
        logger.error(f"Error in stream_agent_response: {e}")
        
        # Check if this is a Bedrock-related error we can handle
        if _BEDROCK_ERROR_HANDLING_AVAILABLE and BedrockErrorMessageHandler:
            try:
                # Try to format as Bedrock error (handles various error types)
                error_info = BedrockErrorMessageHandler.format_error_for_frontend(e)
                error_content = json.dumps({
                    "type": "bedrock_error", 
                    "errorInfo": error_info
                })
            except Exception:
                # Fall back to generic error
                error_content = "Error: " + caller_safe_error_message(
                    e, operation="agent chat"
                )
        else:
            error_content = "Error: " + caller_safe_error_message(
                e, operation="agent chat"
            )
        
        # Publish error message
        try:
            await publish_stream_update(
                appsync_client,
                session_id, 
                error_content, 
                "assistant_error", 
                message_id, 
                False
            )
        except Exception as publish_error:
            logger.error(f"Failed to publish error message: {publish_error}")
        raise


def handler(event, context):
    """Run one agent chat turn on behalf of the caller the transport verified.

    The caller's claims are recorded for the whole turn (``caller_scope``), so the
    agents' tools answer within that user's authority: the document, log and trace
    reads apply the same configuration-profile scope and Test Studio rule as the
    REST API operations returning the same data. An event with no ``identity``
    records no caller, and those tools then refuse.
    """
    with caller_scope(caller_claims_from_identity(event.get("identity"))):
        return _handle_turn(event, context)


def _handle_turn(event, context):
    """
    Process agent chat messages with streaming.
    
    This handler:
    1. Gets ALL registered agents automatically
    2. Creates a conversational orchestrator with memory
    3. Streams the response in real-time via AppSync
    
    Args:
        event: The event dict containing:
            - sessionId: The conversation session ID
            - prompt: The user's message
            - method: The message method (default: "chat")
            - timestamp: The message timestamp
            - locale: The language the caller's web UI is in (optional)
        context: The Lambda context
        
    Returns:
        Success/error status
    """
    global _lambda_invocation_count
    _lambda_invocation_count += 1
    is_cold_start = _lambda_invocation_count == 1
    
    logger.info(f"Lambda invocation #{_lambda_invocation_count} ({'COLD START' if is_cold_start else 'WARM'})")
    # Redacted, not raw: this event carries the user's chat prompt, the caller's
    # Cognito `sub` and the caller's group list, and the log group is readable by
    # anyone with CloudWatch Logs access — a wider audience than the people
    # entitled to read a given user's conversation. The sanitizer keeps the shape
    # of the event, which is what diagnosing a failed turn actually needs.
    logger.info(
        f"Received agent chat processor event: "
        f"{json.dumps(sanitize_event_for_logging(event))}"
    )

    # Authorize before any work. Deliberately outside the try/except below: that
    # handler converts an exception into a 200-with-error-body stream frame plus a
    # 500 return, which would turn a denial into an application error. Raising
    # PermissionError here matches the resolver so the dispatcher maps it to 403.
    _enforce_agent_chat_groups(event)
    # The user this turn belongs to, and the id their session list is filed
    # under. Both come from the invoking transport, never from the request body.
    owner_sub = _owner_sub(event)
    caller_sub = event.get("callerSub", "") if owner_sub else ""
    _enforce_session_owner(event, event.get("sessionId"), owner_sub, caller_sub)
    # A hook-only active profile turns Quick Start and the companion chat off.
    # Before any agent is built, so no model is called.
    try:
        _refuse_if_hook_only(event.get("method", "chat"))
    except HookOnlyFeatureRefused as refused:
        return _answer_hook_only_refusal(
            event,
            caller_sub,
            str(refused),
            503 if isinstance(refused, HookOnlyPolicyUnconfirmed) else 409,
        )

    try:
        # Use cached boto3 session for warm Lambda containers (significant performance improvement)
        session = get_cached_boto3_session()
        
        # Extract parameters from event
        prompt = event.get("prompt", "")
        session_id = event.get("sessionId")
        # Default off: the Code Intelligence Agent sends repository context
        # to a third-party MCP service, so callers must opt in explicitly.
        # `is True` so a non-boolean in the invoke payload cannot opt in.
        enable_code_intelligence = event.get("enableCodeIntelligence") is True
        # Default off for the same reason: External MCP agents send their query
        # to a server outside the deployment.
        enable_external_mcp_agents = event.get("enableExternalMcpAgents") is True
        opt_ins = requested_opt_ins(
            enable_code_intelligence=enable_code_intelligence,
            enable_external_mcp_agents=enable_external_mcp_agents,
        )
        method = event.get("method", "chat")
        # The language the caller's web UI is in. The request body is untrusted,
        # so only an exact member of the translated UI languages is used; any
        # other value, English included, leaves the agents' prompts as they are.
        ui_locale = resolve_ui_locale(event.get("locale"))
        # False when invoked by the agent_chat resolver (non-streaming path),
        # which already stored the user message + session metadata itself.
        persist_user_message = event.get("persistUserMessage", True)

        # Validate required parameters
        if not prompt or not session_id:
            error_msg = "prompt and sessionId are required"
            logger.error(error_msg)
            raise Exception(error_msg)

        # A session whose conversation holds Analytics or Error Analyzer results
        # never gets an opt-in agent (Code Intelligence, External MCP), because
        # memory replays those results into every later turn. A request that opts
        # in on such a session moves to a new session, which starts with empty
        # memory. Only a caller that persists the turn here can do that; on the
        # resolver path the resolver moves the turn before storing the user
        # message, and anything that still arrives here just runs without them.
        holds = _session_holds_data_results(session_id, owner_sub)
        # Quick Start runs its own agent alone, with no opt-in agent to move for.
        if method != "quick_start" and needs_new_session(
            holds_data_results=holds, opt_ins=opt_ins
        ):
            if persist_user_message:
                previous_session_id = session_id
                session_id = str(uuid.uuid4())
                _enforce_session_owner(event, session_id, owner_sub, caller_sub)
                # So an error reported below goes to the session the turn is in.
                event = {**event, "sessionId": session_id}
                holds = False
                logger.info(
                    f"Session {previous_session_id} holds data-agent results; "
                    f"this turn opts in to {sorted(opt_ins)} and runs in new "
                    f"session {session_id}"
                )
                _emit_session_event(
                    session_id,
                    SESSION_REPLACED_EVENT,
                    json.dumps(
                        {
                            "sessionId": session_id,
                            "previousSessionId": previous_session_id,
                        }
                    ),
                )
            else:
                logger.info(
                    f"Session {session_id} holds data-agent results; opt-in agents "
                    "are left out of this turn"
                )
        if holds:
            _emit_session_event(session_id, SESSION_DATA_RESULTS_EVENT)
        
        # Get analytics configuration (used by agents)
        config = get_analytics_config()
        logger.info("Configuration loaded successfully")
        
        # Get ALL registered agents automatically
        # No user selection needed - orchestrator has access to all agents
        all_agents = agent_factory.list_available_agents()
        agent_ids = [agent["agent_id"] for agent in all_agents]

        QUICK_START_AGENT_ID = "Quick-Start-Agent"
        use_direct_quick_start = (
            method == "quick_start" and QUICK_START_AGENT_ID in agent_ids
        )

        if method == "quick_start" and not use_direct_quick_start:
            logger.warning(
                "Quick Start mode requested but Quick-Start-Agent not registered; "
                "falling back to the chat agent list"
            )
        # Opt-in agents only when the request opts in to their kind, and never
        # in a session holding data-agent results. The gate is shared by the
        # orchestrator's tools for this turn: the first data-agent result flags
        # the session and closes the opt-in agents for the rest of the turn too.
        selected_agent_ids, session_gate = orchestrator_selection(
            all_agents,
            opt_ins=opt_ins,
            holds_data_results=holds,
            record=_data_results_recorder(session_id, owner_sub),
            # Another turn on this session may record a data result after the
            # read above; the gate reads the flag again before an opt-in agent
            # runs.
            recheck=(
                (lambda: _session_holds_data_results(session_id, owner_sub))
                if owner_sub
                else None
            ),
        )
        if not use_direct_quick_start:
            agent_ids = selected_agent_ids

        if use_direct_quick_start:
            logger.info("Quick Start mode: running Quick-Start-Agent directly with memory")
            orchestrator = agent_factory.create_conversational_agent(
                agent_id=QUICK_START_AGENT_ID,
                session_id=session_id,
                config=config,
                session=session,
                user_id=owner_sub,
                ui_locale=ui_locale,
            )
            logger.info(f"Conversational Quick Start agent created for session {session_id}")
        else:
            logger.info(f"Creating orchestrator with {len(agent_ids)} agents: {agent_ids}")
            # Create conversational orchestrator with memory and streaming support
            orchestrator = agent_factory.create_conversational_orchestrator(
                agent_ids=agent_ids,
                session_id=session_id,
                config=config,
                session=session,
                user_id=owner_sub,
                session_gate=session_gate,
                ui_locale=ui_locale,
            )
            logger.info(f"Conversational orchestrator created for session {session_id}")
        
        # Set up async event loop for streaming
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        
        try:
            # Events are delivered through the streaming sink installed via
            # set_sink (Function URL transport); no transport client is needed.
            if _active_sink is None:
                logger.warning(
                    "No emission sink installed; agent chat events will be dropped"
                )

            # Stream the agent response
            turn = {}
            final_text = loop.run_until_complete(
                stream_agent_response(None, orchestrator, prompt, session_id, turn=turn)
            )
            logger.info(f"Streaming completed successfully for session {session_id}")
            surface = "quick_start" if method == "quick_start" else "chat"
            _persist_chat_turn(
                session_id,
                caller_sub,
                surface,
                prompt,
                final_text,
                persist_user_message=persist_user_message,
                result_format=turn.get("result_format"),
            )
        finally:
            # Clean up orchestrator resources (MCP clients, etc.)
            try:
                if hasattr(orchestrator, '__exit__'):
                    orchestrator.__exit__(None, None, None)
                elif hasattr(orchestrator, 'close'):
                    orchestrator.close()
                logger.info("Orchestrator resources cleaned up")
            except Exception as e:
                logger.warning(f"Error cleaning up orchestrator: {e}")
            
            # Cancel all pending tasks before closing the loop
            # This is CRITICAL to prevent task leakage between warm Lambda invocations
            try:
                pending = asyncio.all_tasks(loop)
                if pending:
                    logger.info(f"Cancelling {len(pending)} pending async tasks")
                    for task in pending:
                        task.cancel()
                    
                    # Give tasks time to handle cancellation gracefully
                    # Use gather with return_exceptions to catch CancelledError
                    try:
                        loop.run_until_complete(
                            asyncio.wait_for(
                                asyncio.gather(*pending, return_exceptions=True),
                                timeout=5.0  # 5 second timeout for cleanup
                            )
                        )
                        logger.info("All pending tasks cancelled gracefully")
                    except asyncio.TimeoutError:
                        logger.warning("Some tasks did not cancel within timeout, forcing cleanup")
            except Exception as e:
                logger.warning(f"Error cancelling pending tasks: {e}")
            
            # Shutdown async generators to prevent "was destroyed but it is pending" errors
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
                logger.debug("Async generators shut down")
            except Exception as e:
                logger.warning(f"Error shutting down async generators: {e}")
            
            # Now close the loop
            loop.close()
            logger.info("Event loop closed and all resources cleaned up")
        
        return {
            "statusCode": 200,
            "body": "Streaming completed successfully"
        }
        
    except Exception as e:
        # Logged in full under the request id; the caller is given only the id.
        caller_message = caller_safe_error_message(
            e, operation="agent chat", context=context
        )
        
        # Try to publish error message to frontend
        try:
            session_id = event.get("sessionId")
            if session_id:
                # Publish the error through the streaming sink (if installed).
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                try:
                    loop.run_until_complete(
                        publish_stream_update(
                            None,
                            session_id,
                            f"Error: {caller_message}",
                            "assistant_error", 
                            str(uuid.uuid4()), 
                            False
                        )
                    )
                finally:
                    loop.close()
        except Exception as publish_error:
            logger.error(f"Error publishing error message: {publish_error}")
        
        return {
            "statusCode": 500,
            "body": caller_message
        }
