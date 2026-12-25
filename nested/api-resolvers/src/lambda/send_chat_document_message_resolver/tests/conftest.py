# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Test configuration for send_chat_document_message_resolver.

The resolver's document check is stubbed for every test here unless the test
requests ``real_document_access`` (``_document_access`` below). A test that is
about which documents a turn may name must request it; ``test_document_access.py``
does.
"""

from __future__ import annotations

import os

os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("AWS_SESSION_TOKEN", "testing")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

os.environ.setdefault("CHAT_DOCUMENT_SESSIONS_TABLE", "chat-sessions-table")
os.environ.setdefault("CHAT_SESSION_OWNERS_TABLE", "chat-session-owners-table")
os.environ.setdefault("CHAT_MESSAGES_TABLE", "chat-messages-table")
os.environ.setdefault(
    "CHAT_DOCUMENT_PROCESSOR_FUNCTION_ARN",
    "arn:aws:lambda:us-east-1:000000000000:function:chat-processor",
)
os.environ.setdefault("DATA_RETENTION_DAYS", "1")
os.environ.setdefault("TRACKING_TABLE_NAME", "tracking-table")
os.environ.setdefault("CONFIGURATION_TABLE_NAME", "config-table")

import pytest  # noqa: E402

#: The schema's chat models in these tests. The suite's fixtures name the first.
OFFERED_MODELS = ["us.anthropic.claude-opus-4-8:1m", "us.amazon.nova-pro-v1:0"]


@pytest.fixture(autouse=True)
def _offered_chat_models():
    """The configuration schema's chat models, without a DynamoDB read.

    ``test_model_choice.py`` replaces this for the cases it decides on.
    """
    from unittest.mock import patch

    with patch(
        "idp_common.chat_models.load_offered_chat_models",
        return_value=list(OFFERED_MODELS),
    ) as offered:
        yield offered


@pytest.fixture
def real_document_access():
    """Request this to run the resolver's document check unstubbed."""
    return None


@pytest.fixture(autouse=True)
def _document_access(request):
    """Stub the document check, which ``test_document_access.py`` exercises.

    The suites written before the check name documents no tracking table holds;
    a test that requests ``real_document_access`` gets the check as it ships.
    """
    from unittest.mock import patch

    if "real_document_access" in request.fixturenames:
        yield None
        return
    with patch("idp_common.document_scope.authorize_document_read") as stub:
        yield stub
