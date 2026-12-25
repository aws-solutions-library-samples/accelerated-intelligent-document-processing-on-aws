# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Lambda function to handle agent chat message requests.
This function stores messages in DynamoDB and invokes the agent chat processor Lambda
for conversational, multi-turn interactions.
"""

import json
import logging
import os
import re
import time
import uuid
from datetime import datetime

import boto3
from botocore.exceptions import ClientError
from chat_session_owner import (
    claim_chat_session,
    has_stored_messages,
    holds_data_results,
    holds_session_row,
)
from cognito_groups import groups_from_claim
from log_sanitizer import sanitize_event_for_logging


class ResourceAccessDenied(PermissionError):
    """A refusal by a per-object control rather than by the caller's group.

    Declared locally because this Lambda's package does not carry ``idp_common``;
    the canonical class is ``idp_common.api_adapter.ResourceAccessDenied``, and the
    dispatcher recognises it by class name. Still a ``PermissionError``, so the
    caller sees 403 ``Unauthorized``.
    """


_PANEL_CONTEXT_PATTERN = re.compile(r"<panel-context>.*?</panel-context>", re.DOTALL)


def _visible_chat_text(prompt):
    """``prompt`` without the Quick Start panel's agent-only ``<panel-context>`` blocks.

    The same rule as ``idp_common.agents.common.chat_text.visible_chat_text``, kept
    here because this Lambda's package does not carry ``idp_common``; a test holds the
    two patterns equal.
    """
    return _PANEL_CONTEXT_PATTERN.sub("", prompt or "").strip()


# Configure logging
logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

# Initialize AWS clients
dynamodb = boto3.resource("dynamodb")
lambda_client = boto3.client("lambda")

# Get environment variables
CHAT_MESSAGES_TABLE = os.environ.get("CHAT_MESSAGES_TABLE")
CHAT_SESSIONS_TABLE = os.environ.get("CHAT_SESSIONS_TABLE")
# Who each session id belongs to (keyed by sessionId). See chat_session_owner.py.
CHAT_SESSION_OWNERS_TABLE = os.environ.get("CHAT_SESSION_OWNERS_TABLE")
AGENT_CHAT_PROCESSOR_FUNCTION = os.environ.get("AGENT_CHAT_PROCESSOR_FUNCTION")
DATA_RETENTION_DAYS = int(os.environ.get("DATA_RETENTION_DAYS", "365"))

# Agent Chat is available to Admin/Author/Viewer. This deployment declares FIVE
# Cognito groups (Admin, Annotator, Author, Reviewer, Viewer — see the
# AWS::Cognito::UserPoolGroup resources in template.yaml), so the excluded set is
# Reviewer AND Annotator.
_AGENT_CHAT_GROUPS = ("Admin", "Author", "Viewer")
_QUICK_START_ROLES = ("Admin",)


def _quick_start_enabled():
    """Whether this deployment offers Quick Start: ``EnableQuickStartWidget``.

    Same reading as ``_quick_start_enabled`` in the agent chat processor, which
    applies it again where the turn runs. Unset reads as the parameter's default.
    """
    return os.environ.get("QUICK_START_ENABLED", "true").strip().lower() != "false"


def _unscoped_is_denied():
    """Whether tenant isolation is enforced: ``TenantIsolationMode=Strict``, or
    tenants granted by the identity provider or an entitlement system.

    The same test as ``idp_common.config_scope.unscoped_is_denied``, restated
    because this function ships without the ``idp_common`` layer.
    """
    return os.environ.get("TENANT_ISOLATION_MODE", "Off") == "Strict" or os.environ.get(
        "TENANT_GRANT_SOURCE", "Manual"
    ) in ("IdpClaim", "Api")


def _caller_in_groups(event, allowed):
    """Defense-in-depth RBAC check against the caller's Cognito groups.

    The single REST route's Cognito authorizer only *authenticates* — it does
    not enforce the group. So we enforce it server-side here (matching the
    pattern in calculate_capacity_resolver) so a Reviewer calling
    /op/sendAgentChatMessage directly is rejected (closes GAP-03).

    A Cognito invocation always carries a non-None ``identity``; direct Lambda
    invocations (the backend publish path) have no identity and are gated by
    IAM, so only real UI callers are group-checked.
    """
    groups = groups_from_claim(
        (event.get("identity") or {}).get("claims", {}).get("cognito:groups")
    )
    return bool(set(allowed).intersection(groups))


def _forwarded_identity(event):
    """Minimal ``identity`` to pass to the processor, or ``None`` if there is none.

    Three claims and nothing else: the groups, for the processor's own group
    check; the ``sub``, which the session and its memory belong to; and the
    ``email``, which with the ``sub`` resolves the caller's configuration-profile
    scope (``allowedConfigVersions``) that the agents' document, log and trace
    tools apply. That lookup reads the email when no ``SUB#`` pointer records the
    caller, which is every unscoped user, so without it they would be refused.
    The streaming route forwards the same three. The processor logs its event
    through ``sanitize_event_for_logging``, which redacts ``identity`` whole; the
    rest of the identity object (tokens, source IP) is still not forwarded.

    Returns ``None`` for identity-less (IAM-gated backend) invocations so the
    processor treats those the same way this resolver does.
    """
    identity = event.get("identity")
    if identity is None:
        return None
    groups = groups_from_claim((identity.get("claims") or {}).get("cognito:groups"))
    # The sub is what the session and its conversation memory belong to.
    email = str((identity.get("claims") or {}).get("email") or "")
    return {
        "claims": {
            "cognito:groups": list(groups),
            "email": email,
            "sub": _caller_sub(event),
        }
    }


def _caller_sub(event):
    """The caller's Cognito ``sub``, from the verified identity; ``""`` if none."""
    identity = event.get("identity") or {}
    return str(identity.get("sub") or (identity.get("claims") or {}).get("sub") or "")


def _session_holds_data_results(session_id):
    """Whether the session already holds Analytics or Error Analyzer results.

    Read from the session's owner row (``chat_session_owner.holds_data_results``),
    which the chat processor flags the first time one of those agents returns a
    result. A read that fails answers True, which only moves an opt-in turn to a
    new session.
    """
    try:
        return holds_data_results(dynamodb.Table(CHAT_SESSION_OWNERS_TABLE), session_id)
    except ClientError as e:
        logger.warning(
            "Could not read the data-results flag for session %s; treating it as "
            "set: %s",
            session_id,
            e,
        )
        return True


def _require_session_owner(event, session_id, user_id, expires_after):
    """Refuse a message to a session id another user owns, before storing it.

    Registers the id to the caller when nobody owns it and nothing is stored
    under it yet. Without this, sending one message under someone else's
    session id created the caller's own session row for it, and that row was
    what the history read accepted as ownership.
    """
    owner_sub = _caller_sub(event)
    if not (CHAT_SESSION_OWNERS_TABLE and CHAT_MESSAGES_TABLE and CHAT_SESSIONS_TABLE):
        logger.error("Chat session owner tables are not configured; refusing")
        raise ResourceAccessDenied(
            "Unauthorized: chat session ownership cannot be verified."
        )
    messages_table = dynamodb.Table(CHAT_MESSAGES_TABLE)
    sessions_table = dynamodb.Table(CHAT_SESSIONS_TABLE)
    owned = claim_chat_session(
        dynamodb.Table(CHAT_SESSION_OWNERS_TABLE),
        session_id,
        owner_sub,
        expires_after=expires_after,
        allow_new=True,
        has_stored_messages=lambda: has_stored_messages(messages_table, session_id),
        holds_earlier_record=lambda: holds_session_row(
            sessions_table, user_id, session_id
        ),
    )
    if not owned:
        logger.warning(
            "Rejecting sendAgentChatMessage: session %s belongs to another user",
            session_id,
        )
        raise ResourceAccessDenied(
            "Unauthorized: this chat session belongs to another user."
        )


def handler(event, context):
    """
    Handle agent chat message requests from AppSync.

    This function stores user messages in DynamoDB and invokes the agent chat processor
    for conversational, multi-turn interactions. All registered agents are automatically
    available to the orchestrator.

    Args:
        event: The event dict from AppSync containing:
            - prompt: The user's message
            - sessionId: The conversation session ID
            - method: The message method (default: "chat")
        context: The Lambda context

    Returns:
        AgentChatMessage with role, content, timestamp, isProcessing, and sessionId
    """
    logger.info(
        f"Received agent chat event: {json.dumps(sanitize_event_for_logging(event))}"
    )

    is_quick_start = (event.get("arguments") or {}).get("method") == "quick_start"
    if is_quick_start and not _quick_start_enabled():
        logger.warning("Rejecting Quick Start: it is turned off for this deployment")
        raise PermissionError("Quick Start is turned off for this deployment")
    # Defense-in-depth RBAC: Reviewer and Annotator are both excluded from Agent
    # Chat. Raise so the dispatcher maps it to 403/Unauthorized (not an opaque 500
    # or a 200 error dict). Backend publish-path invocations have no identity and
    # skip this.
    if event.get("identity") is not None and not _caller_in_groups(
        event, _AGENT_CHAT_GROUPS
    ):
        raise PermissionError(
            "Unauthorized: Agent Chat requires Admin, Author or Viewer group"
        )
    # Strict tenant isolation: the agents answer across every document in the
    # deployment (analytics over the reporting database, error analysis over every
    # execution), so nothing scopes them to one tenant. Admin only.
    if (
        event.get("identity") is not None
        and _unscoped_is_denied()
        and not _caller_in_groups(event, ("Admin",))
    ):
        logger.warning(
            "Rejecting agent chat: tenant isolation restricts Agent Chat to Admin"
        )
        raise PermissionError(
            "Unauthorized: this deployment runs with tenant isolation, where "
            "Agent Chat (which reads across every tenant's documents) is limited to "
            "the Admin group"
        )
    if (
        event.get("identity") is not None
        and is_quick_start
        and not _caller_in_groups(event, _QUICK_START_ROLES)
    ):
        logger.warning("Rejecting Quick Start: caller is not an Admin")
        raise PermissionError("Unauthorized: Quick Start requires the Admin group")

    try:
        # Extract arguments from the event
        arguments = event.get("arguments", {})
        prompt = arguments.get("prompt")
        session_id = arguments.get("sessionId")
        method = arguments.get("method", "chat")
        # Default off: the Code Intelligence Agent sends repository context to a
        # third-party MCP service, so callers must opt in explicitly. Require a
        # literal boolean True — the dispatcher's schema rejects non-booleans on
        # the HTTP path, but direct (IAM) invocations are not validated, and
        # bool("false") is True.
        enable_code_intelligence = arguments.get("enableCodeIntelligence") is True
        # Default off for the same reason, and with the same literal-True rule:
        # External MCP agents send their query to a server outside the deployment.
        enable_external_mcp_agents = arguments.get("enableExternalMcpAgents") is True
        tool_metadata = arguments.get("toolMetadata")
        # The language the caller's web UI is in. Passed on only as a short
        # string; the processor uses it only when it is exactly one of the
        # translated UI languages (idp_common.ui_language.resolve_ui_locale), so
        # any other value reads as English there. The streaming route bounds it at
        # the same 35 characters (chat_stream_processor/app.py, _ChatRequest).
        locale = arguments.get("locale")
        if not isinstance(locale, str) or len(locale) > 35:
            locale = ""

        # Validate required parameters
        if not prompt:
            error_msg = "prompt parameter is required"
            logger.error(error_msg)
            raise Exception(error_msg)

        if not session_id:
            error_msg = "sessionId parameter is required"
            logger.error(error_msg)
            raise Exception(error_msg)

        # Validate prompt length
        if len(prompt) > 100000:
            error_msg = "Prompt exceeds maximum length of 100000 characters"
            logger.error(f"{error_msg}. Prompt length: {len(prompt)}")
            raise Exception(error_msg)

        # Calculate expiration time (TTL)
        current_time = int(time.time())
        expires_after = current_time + (DATA_RETENTION_DAYS * 24 * 60 * 60)

        # Create timestamp in ISO-8601 format with Z suffix for UTC
        timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.%fZ")

        # Determine message role and processing status
        assistant_methods = [
            "assistant_response",
            "assistant_final_response",
            "assistant_processing",
            "assistant_thinking",
            "assistant_stream",
            "assistant_tool_use",
            "assistant_tool_result",
            "assistant_error",
            # Sub-agent event types
            "subagent_start",
            "subagent_stream",
            "subagent_end",
            "subagent_error",
            "assistant_final_response",
            # Structured data event types
            "structured_data_start",
            # Tool section event types
            "tool_execution_start",
            "tool_execution_complete",
            "tool_result_start",
            "tool_result_complete",
        ]
        is_assistant_response = method in assistant_methods
        role = "assistant" if is_assistant_response else "user"
        is_processing_complete = method in [
            "assistant_final_response",
            "assistant_error",
            "tool_execution_complete",
            "tool_result_complete",
        ]

        # Only store certain message types in DynamoDB
        # Store user messages and final assistant responses only
        # All intermediate messages (tool executions, tool results, sub-agent messages) are NOT stored
        is_final_response = (
            not is_assistant_response  # Store all user messages
            or method
            in [
                "assistant_final_response",  # Store only the final generated response
                "assistant_error",  # Store final errors for debugging
            ]
        )

        # Assistant messages are written by the chat processor through the
        # identity-less backend path. A signed-in caller only ever sends a user
        # message; anything else from one is refused before it is stored.
        if is_assistant_response and event.get("identity") is not None:
            logger.warning("Rejecting sendAgentChatMessage: method %s", method)
            raise PermissionError(
                "Unauthorized: only the chat processor writes assistant messages"
            )

        # Every message from a signed-in caller writes under this session id, and a
        # user message starts a turn that loads its memory, so the id must be
        # theirs first. Identity-less invocations are the IAM-gated backend path.
        if event.get("identity") is not None:
            identity = event.get("identity") or {}
            session_user_id = identity.get("username") or identity.get("sub") or ""
            _require_session_owner(event, session_id, session_user_id, expires_after)
            # A session holding Analytics or Error Analyzer results never gets an
            # opt-in agent, because its memory replays those results into every
            # later turn. A message that opts in on one starts a new session with
            # empty memory instead; the response carries the new session id, and
            # the processor applies the same rule again where the turn runs.
            if (
                not is_assistant_response
                and (enable_code_intelligence or enable_external_mcp_agents)
                and _session_holds_data_results(session_id)
            ):
                previous_session_id = session_id
                session_id = str(uuid.uuid4())
                _require_session_owner(
                    event, session_id, session_user_id, expires_after
                )
                logger.info(
                    "Session %s holds data-agent results; this opt-in message "
                    "starts new session %s",
                    previous_session_id,
                    session_id,
                )

        if is_final_response:
            # Store message in DynamoDB with session-based keys
            table = dynamodb.Table(CHAT_MESSAGES_TABLE)

            message = {
                "PK": session_id,  # Session-based partition key
                "SK": timestamp,  # Timestamp as sort key for chronological ordering
                "role": role,
                "content": prompt,
                "timestamp": timestamp,
                "isProcessing": not is_processing_complete,
                "ExpiresAfter": expires_after,
            }

            table.put_item(Item=message)
            logger.info(
                f"Stored message in DynamoDB for session {session_id}: {method}"
            )

            # Manage session metadata for user messages
            if not is_assistant_response:  # This is a user message
                # Get user identity for session metadata
                identity = event.get("identity", {})
                user_id = identity.get("username") or identity.get("sub") or "anonymous"

                manage_session_metadata(
                    user_id, session_id, prompt, timestamp, expires_after
                )
        else:
            logger.info(f"Skipped storing streaming message in DynamoDB: {method}")

        # Invoke the agent chat processor for user messages
        # The processor will handle the orchestrator creation and streaming response
        if not is_assistant_response and AGENT_CHAT_PROCESSOR_FUNCTION:
            # Thread the caller identity through to the processor. Without it,
            # the processor's _persist_chat_turn silently skips writing the
            # final assistant message, and the non-streaming (polling) UI path
            # never sees a reply. Use the same username-first resolution the
            # session-ownership check in get_agent_chat_messages uses, so the
            # processor updates the SAME ChatSessionsTable record this resolver
            # created above.
            identity = event.get("identity", {})
            caller_sub = identity.get("username") or identity.get("sub") or ""
            lambda_client.invoke(
                FunctionName=AGENT_CHAT_PROCESSOR_FUNCTION,
                InvocationType="Event",
                Payload=json.dumps(
                    {
                        "sessionId": session_id,
                        "prompt": prompt,
                        "method": method,
                        "timestamp": timestamp,
                        "enableCodeIntelligence": enable_code_intelligence,
                        "enableExternalMcpAgents": enable_external_mcp_agents,
                        "locale": locale,
                        "callerSub": caller_sub,
                        # Group membership the caller was authorized under, so the
                        # processor can apply the same group gate at the point the
                        # work happens instead of trusting this hop.
                        "identity": _forwarded_identity(event),
                        # This resolver already stored the user message and session
                        # metadata above — tell the processor to persist only the
                        # assistant reply, or every turn would be double-written.
                        "persistUserMessage": False,
                    }
                ),
            )
            logger.info(
                f"Invoked agent chat processor for session: {session_id} (Code Intelligence: {enable_code_intelligence})"
            )

        # Map method to messageType for frontend
        message_type = (
            method
            if method
            in [
                "tool_execution_start",
                "tool_execution_complete",
                "tool_result_start",
                "tool_result_complete",
                "subagent_stream",
                "assistant_final_response",
                "structured_data_start",
            ]
            else None
        )

        # Return AgentChatMessage format
        response = {
            "role": str(role),
            "content": str(prompt),
            "timestamp": str(timestamp),
            "isProcessing": not is_processing_complete,
            "sessionId": str(session_id),
        }

        # Add messageType if it's a tool-related message
        if message_type:
            response["messageType"] = message_type

        # Add toolMetadata if provided
        if tool_metadata:
            response["toolMetadata"] = tool_metadata

        return response

    except ClientError as e:
        logger.error(f"DynamoDB error: {e}", exc_info=True)
        # Return error as assistant message. The code only: the message of an AWS
        # error names this function's role and the table, and this is shown to the
        # user in the chat.
        code = e.response.get("Error", {}).get("Code") or "ClientError"
        return {
            "role": "assistant",
            "content": f"Error: the chat history could not be saved ({code})",
            "timestamp": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "isProcessing": False,
            "sessionId": str(session_id) if session_id else "",
            "messageType": None,
            "toolMetadata": None,
        }


def manage_session_metadata(user_id, session_id, prompt, timestamp, expires_after):
    """
    Create or update session metadata in the ChatSessionsTable.

    Args:
        user_id: The user ID for the session
        session_id: The session ID
        prompt: The user's message content
        timestamp: The message timestamp
        expires_after: TTL for the session
    """
    try:
        if not CHAT_SESSIONS_TABLE:
            logger.warn(
                "CHAT_SESSIONS_TABLE not configured, skipping session metadata management"
            )
            return

        sessions_table = dynamodb.Table(CHAT_SESSIONS_TABLE)

        # Check if session already exists
        try:
            response = sessions_table.get_item(
                Key={"userId": user_id, "sessionId": session_id}
            )

            if response.get("Item"):
                # Session exists, update it
                update_session_metadata(
                    sessions_table, user_id, session_id, prompt, timestamp
                )
            else:
                # New session, create it
                create_session_metadata(
                    sessions_table,
                    user_id,
                    session_id,
                    prompt,
                    timestamp,
                    expires_after,
                )

        except ClientError as e:
            logger.error(f"Error managing session metadata: {str(e)}")
            # Don't fail the main operation if session metadata fails

    except Exception as e:
        logger.error(f"Unexpected error managing session metadata: {str(e)}")
        # Don't fail the main operation if session metadata fails


def create_session_metadata(
    sessions_table, user_id, session_id, prompt, timestamp, expires_after
):
    """Create a new session metadata record."""
    try:
        # Generate session title from the first message
        visible = _visible_chat_text(prompt)
        title = visible or "Quick Start"
        if len(title) > 50:
            title = title[:47] + "..."

        # Create last message preview
        last_message = visible[:100] + "..." if len(visible) > 100 else visible

        session_record = {
            "userId": user_id,
            "sessionId": session_id,
            "title": title,
            "createdAt": timestamp,
            "updatedAt": timestamp,
            "messageCount": 1,  # First user message
            "lastMessage": last_message,
            "ExpiresAfter": expires_after,
        }

        sessions_table.put_item(Item=session_record)
        logger.info(f"Created session metadata for {session_id}")

    except ClientError as e:
        logger.error(f"Error creating session metadata: {str(e)}")


def update_session_metadata(sessions_table, user_id, session_id, prompt, timestamp):
    """Update existing session metadata record."""
    try:
        # Create last message preview
        visible = _visible_chat_text(prompt)
        expression = "SET updatedAt = :timestamp, messageCount = messageCount + :inc"
        values = {":timestamp": timestamp, ":inc": 1}
        if visible:
            expression += ", lastMessage = :last_message"
            values[":last_message"] = (
                visible[:100] + "..." if len(visible) > 100 else visible
            )

        # Update the session record
        sessions_table.update_item(
            Key={"userId": user_id, "sessionId": session_id},
            UpdateExpression=expression,
            ExpressionAttributeValues=values,
        )

        logger.info(f"Updated session metadata for {session_id}")

    except ClientError as e:
        logger.error(f"Error updating session metadata: {str(e)}")
