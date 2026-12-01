# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Lambda function to list chat sessions for the current user.
This function queries the ChatSessionsTable to get session metadata efficiently.
"""

import base64
import binascii
import json
import logging
import os

import boto3
from botocore.exceptions import ClientError
from log_sanitizer import sanitize_event_for_logging

# Configure logging
logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))


class ReportedServerError(RuntimeError):
    """A 500 whose message is written for the caller, so the dispatcher passes it on.

    Declared locally because this resolver does not import ``idp_common``; the
    dispatcher matches the class by name. The canonical class, and the rule for
    when to raise it, is ``idp_common.api_adapter.ReportedServerError``.
    """


#: The ChatSessionsTable key, which is what a LastEvaluatedKey of its query holds.
_SESSION_KEY_ATTRIBUTES = frozenset({"userId", "sessionId"})
_PAGE_CURSOR_REFUSAL = "BAD_CURSOR: nextToken is not valid for this listing"
#: The longest token decoded, as in idp_common.api_arguments.
_MAX_PAGE_TOKEN_LENGTH = 8192


def _encode_page_token(last_evaluated_key):
    """An opaque ``nextToken`` for a LastEvaluatedKey (``None`` for none)."""
    if not last_evaluated_key:
        return None
    raw = json.dumps({"v": 1, "k": last_evaluated_key}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def _decode_page_token(token, user_id):
    """The ``ExclusiveStartKey`` a token names: a position in ``user_id``'s sessions.

    The token is the caller's input, so one that does not decode, names attributes
    other than the table's key, or names another user's partition is refused with
    ``ValueError`` (400 at the dispatcher) before the query. The same rule as
    ``idp_common.api_arguments.decode_page_token``, which this function cannot
    import: it runs without the ``idp_common`` layer.
    """
    if not isinstance(token, str) or len(token) > _MAX_PAGE_TOKEN_LENGTH:
        raise ValueError(_PAGE_CURSOR_REFUSAL)
    try:
        padded = token + "=" * (-len(token) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except (binascii.Error, ValueError, UnicodeError, TypeError, RecursionError):
        raise ValueError(_PAGE_CURSOR_REFUSAL) from None
    key = payload.get("k") if isinstance(payload, dict) and payload.get("v") == 1 else None
    if (
        not isinstance(key, dict)
        or set(key) != _SESSION_KEY_ATTRIBUTES
        or not all(isinstance(v, str) for v in key.values())
        or key["userId"] != user_id
    ):
        raise ValueError(_PAGE_CURSOR_REFUSAL)
    return key


# Initialize AWS clients
dynamodb = boto3.resource("dynamodb")

# Get environment variables
CHAT_SESSIONS_TABLE = os.environ.get("CHAT_SESSIONS_TABLE")

# Page size: default, and the ceiling a caller cannot raise.
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 200


def _clamped_limit(requested) -> int:
    """The requested page size, bounded to [1, MAX_PAGE_SIZE].

    A non-integer is treated as "not asked for" rather than raising, matching the
    tolerant shape in test_results_resolver: the spec has already established the
    argument is an Int when it is present at all.
    """
    try:
        value = int(requested)
    except (TypeError, ValueError):
        return DEFAULT_PAGE_SIZE
    return max(1, min(value, MAX_PAGE_SIZE))


def handler(event, context):
    """
    List chat sessions for the current user from the ChatSessionsTable.
    
    Args:
        event: The event dict from AppSync containing:
            - limit: Optional limit for pagination
            - nextToken: Optional pagination token
        context: The Lambda context
        
    Returns:
        ChatSessionConnection with items and nextToken
    """
    logger.info(f"Received list chat sessions event: {json.dumps(sanitize_event_for_logging(event))}")
    logger.info(f"DEBUG - CHAT_SESSIONS_TABLE env var: {CHAT_SESSIONS_TABLE}")
    
    try:
        # Extract arguments from the event
        arguments = event.get("arguments", {})
        # Clamped, not defaulted. `arguments.get("limit", 20)` was a default the
        # caller could raise without bound — the central validation spec checks
        # only that it is an Int — so the page size was whatever was asked for.
        # Same shape as the enforced clamps in list_documents_gsi_resolver and
        # test_set_resolver; the lower bound is there because DynamoDB rejects a
        # non-positive Limit with a ValidationException, which surfaces as a 500.
        limit = _clamped_limit(arguments.get("limit"))
        next_token = arguments.get("nextToken")
        surface = arguments.get("surface")
        
        # Get user identity from context
        identity = event.get("identity", {})
        # NOT the whole identity object: `sanitize_event_for_logging` two lines up
        # redacts `identity` and `claims` precisely because they carry the caller's
        # token claims, and dumping it here put back what that call took out.
        logger.debug("Resolving caller from identity keys: %s", sorted(identity))
        user_id = identity.get("username") or identity.get("sub") or "anonymous"
        
        logger.info(f"Listing chat sessions for user: {user_id}")
        
        # Check if table name is configured
        if not CHAT_SESSIONS_TABLE:
            logger.error("CHAT_SESSIONS_TABLE environment variable not set")
            return {
                "items": [],
                "nextToken": None
            }
        
        # Query the ChatSessionsTable for this user's sessions
        table = dynamodb.Table(CHAT_SESSIONS_TABLE)
        
        # Build query parameters
        query_params = {
            "KeyConditionExpression": "userId = :user_id",
            "ExpressionAttributeValues": {
                ":user_id": user_id
            },
            "ScanIndexForward": False,  # Sort by sessionId descending (most recent first)
            "Limit": limit
        }

        # Scope to a surface (Companion "chat" vs "quick_start") when requested.
        # Legacy rows written before the surface attribute existed are treated as
        # "chat" so they remain visible in the Companion history.
        if surface == "chat":
            query_params["FilterExpression"] = "attribute_not_exists(surface) OR surface = :surface"
            query_params["ExpressionAttributeValues"][":surface"] = surface
        elif surface:
            query_params["FilterExpression"] = "surface = :surface"
            query_params["ExpressionAttributeValues"][":surface"] = surface

        if next_token:
            # A position in this caller's own sessions only: the token is the
            # caller's input, and a malformed one or one naming another user's
            # partition is a 400 here rather than a ValidationException (500) from
            # the query. It used to be passed through as parsed JSON, and silently
            # ignored when it did not parse.
            query_params["ExclusiveStartKey"] = _decode_page_token(next_token, user_id)
        
        # Query the sessions table
        response = table.query(**query_params)
        items = response.get("Items", [])
        
        # Convert DynamoDB items to ChatSession format
        sessions = []
        for item in items:
            session = {
                "sessionId": item.get("sessionId", ""),
                "title": item.get("title", "Untitled Chat"),
                "createdAt": item.get("createdAt", ""),
                "updatedAt": item.get("updatedAt", ""),
                "messageCount": item.get("messageCount", 0),
                "lastMessage": item.get("lastMessage", "")
            }
            sessions.append(session)
        
        # Prepare next token for pagination
        response_next_token = _encode_page_token(response.get("LastEvaluatedKey"))
        
        result = {
            "items": sessions,
            "nextToken": response_next_token
        }
        
        logger.info(f"Returning {len(sessions)} sessions for user {user_id}")
        return result
        
    except ClientError as e:
        # Logged in full, returned as this message, which is written for the caller:
        # a botocore authorization message names the assumed-role ARN and the table
        # ARN, so the detail goes to the operator. `ReportedServerError` is the class
        # the dispatcher passes a 500 message through for.
        logger.error("DynamoDB error: %s", e, exc_info=True)
        raise ReportedServerError(
            "This deployment could not read the chat data. Contact an administrator."
        ) from e
    except ValueError:
        # The caller's input (a page token), refused with its own message: the
        # dispatcher maps a resolver's ValueError to 400.
        raise
    except Exception as e:
        error_msg = f"Error listing chat sessions: {str(e)}"
        logger.error(error_msg)
        raise Exception(error_msg)
