# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What the calculateCapacity resolver reports when the calculator cannot answer.

The resolver (``src/lambda/calculate_capacity_resolver``) invokes this directory's
function and returns a ``CapacityResult`` with HTTP 200 whatever happened, so the
text it puts in ``errorMessage`` is what the caller reads. An invoke failure names
the resolver's role and the calculator's ARN, and a crashed calculator returns its
exception message and stack trace; both are logged and replaced by a generic message
and the request id. The resolver has no suite of its own, so it is loaded by path.
"""

import importlib.util
import io
import json
import logging
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_RESOLVER = Path(__file__).resolve().parent.parent / "calculate_capacity_resolver"
_ROLE = "arn:aws:sts::123456789012:assumed-role/IDP-CapacityResolverRole/fn"


@pytest.fixture(autouse=True)
def _capture_every_log_level(caplog):
    """The Lambda logs through the root logger at the level LOG_LEVEL names, so the
    assertions below read the captured log records at every level."""
    caplog.set_level(logging.DEBUG)


@pytest.fixture
def resolver(monkeypatch):
    monkeypatch.syspath_prepend(str(_RESOLVER))
    spec = importlib.util.spec_from_file_location(
        "calculate_capacity_resolver_index", _RESOLVER / "index.py"
    )
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "calculate_capacity_resolver_index", module)
    spec.loader.exec_module(module)
    monkeypatch.setenv("CALCULATE_CAPACITY_FUNCTION_NAME", "IDP-CalculateCapacity")
    return module


def _event():
    return {
        "arguments": {"input": "{}"},
        "identity": {"claims": {"cognito:groups": ["Viewer"]}},
    }


def _with_client(monkeypatch, resolver, client):
    monkeypatch.setattr(resolver.boto3, "client", lambda *_a, **_k: client)


@pytest.mark.unit
def test_an_invoke_failure_is_reported_by_request_id(resolver, monkeypatch, caplog):
    from botocore.exceptions import ClientError

    client = MagicMock()
    client.invoke.side_effect = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": f"User: {_ROLE}"}},
        "Invoke",
    )
    _with_client(monkeypatch, resolver, client)

    result = resolver.lambda_handler(_event(), MagicMock(aws_request_id="req-r-1"))

    rendered = json.dumps(result)
    assert result["success"] is False
    assert _ROLE not in rendered
    assert "req-r-1" in result["errorMessage"]
    assert _ROLE in "\n".join(caplog.messages)


@pytest.mark.unit
def test_a_crashed_calculator_is_reported_by_its_error_type(resolver, monkeypatch):
    crash = {
        "errorType": "KeyError",
        "errorMessage": "'Quota' in /var/task/index.py",
        "stackTrace": ['  File "/var/task/index.py", line 1'],
    }
    client = MagicMock()
    client.invoke.return_value = {
        "StatusCode": 200,
        "FunctionError": "Unhandled",
        "Payload": io.BytesIO(json.dumps(crash).encode()),
    }
    _with_client(monkeypatch, resolver, client)

    result = resolver.lambda_handler(_event(), MagicMock(aws_request_id="req-r-2"))

    rendered = json.dumps(result)
    assert "/var/task" not in rendered
    assert "KeyError" in result["errorMessage"]
    assert "req-r-2" in result["errorMessage"]


@pytest.mark.unit
def test_an_unreadable_response_is_reported_by_request_id(resolver, monkeypatch):
    payload = MagicMock()
    payload.read.side_effect = OSError(f"connection reset reading from {_ROLE}")
    client = MagicMock()
    client.invoke.return_value = {"StatusCode": 200, "Payload": payload}
    _with_client(monkeypatch, resolver, client)

    result = resolver.lambda_handler(_event(), MagicMock(aws_request_id="req-r-3"))

    assert result["success"] is False
    assert _ROLE not in json.dumps(result)
    assert "req-r-3" in result["errorMessage"]


@pytest.mark.unit
def test_a_non_200_status_is_reported_without_the_payload_message(
    resolver, monkeypatch
):
    client = MagicMock()
    client.invoke.return_value = {
        "StatusCode": 500,
        "Payload": io.BytesIO(json.dumps({"errorMessage": f"User: {_ROLE}"}).encode()),
    }
    _with_client(monkeypatch, resolver, client)

    result = resolver.lambda_handler(_event(), MagicMock(aws_request_id="req-r-4"))

    assert _ROLE not in json.dumps(result)
    assert "status 500" in result["errorMessage"]
    assert "req-r-4" in result["errorMessage"]
