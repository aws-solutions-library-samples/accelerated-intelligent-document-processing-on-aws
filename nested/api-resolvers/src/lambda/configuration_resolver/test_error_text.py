# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What a configuration operation's failed result says about the exception.

The operations report a failure in their result with HTTP 200, so the dispatcher's
handling of unexpected errors never sees it. An AWS error's text names the assumed
role and the resource; it is logged under a request id and the result carries the
id. A ``ValueError`` is a refusal of the caller's input and keeps its message.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

os.environ.setdefault("CONFIGURATION_TABLE_NAME", "test-config-table")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

pytestmark = pytest.mark.unit

ROLE = "arn:aws:sts::123456789012:assumed-role/IDP-ConfigurationResolverRole/fn"


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "config_resolver_index_error_text", Path(__file__).with_name("index.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["config_resolver_index_error_text"] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()


def _manager_raising(error):
    manager = MagicMock()
    manager.get_configuration.side_effect = error
    manager.get_raw_configuration.side_effect = error
    return manager


def test_an_aws_error_is_reported_by_request_id():
    error = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": f"User: {ROLE}"}},
        "GetItem",
    )

    result = index.handle_get_pricing(_manager_raising(error))

    assert result["success"] is False
    message = result["error"]["message"]
    assert ROLE not in message
    assert message.startswith("Failed to get pricing: An unexpected server error")
    assert "Request ID:" in message


def test_a_validation_message_is_kept():
    result = index.handle_get_pricing(
        _manager_raising(ValueError("pricing entry 'x' has no units"))
    )

    assert result["error"]["message"] == (
        "Failed to get pricing: pricing entry 'x' has no units"
    )


def test_the_handler_of_last_resort_reports_by_request_id(monkeypatch):
    """The arm every operation falls back on, reached through the real handler."""

    def broken(*_a, **_k):
        raise RuntimeError(f"boom near {ROLE}")

    monkeypatch.setattr(index, "ConfigurationManager", MagicMock)
    monkeypatch.setattr(index, "handle_get_pricing", broken)
    event = {
        "info": {"fieldName": "getPricing"},
        "arguments": {},
        "identity": {"claims": {"cognito:groups": ["Admin"], "email": "a@e.com"}},
    }

    result = index.handler(event, MagicMock(aws_request_id="req-cfg"))

    assert result["success"] is False
    assert ROLE not in str(result)
    assert result["error"]["type"] == "UnexpectedError"
    assert "req-cfg" in result["error"]["message"]
