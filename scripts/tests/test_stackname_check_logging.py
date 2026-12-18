# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""What ``StacknameCheckFunction`` writes to its log group.

Its log group is one of the two that cannot use the deployment's key (the key
waits for this check; see ``CUSTOM_RESOURCE_ONLY_EXEMPT`` in
``test_log_group_encryption.py``), and ``docs/customer-managed-kms-key.md`` says
what it logs. The handler used to log the whole request event at ``INFO``, which
includes the presigned ``ResponseURL``. This runs the inline code from
``template.yaml`` with a stub ``cfnresponse`` and pins the documented behaviour:
the event is not logged at any level, the verdict is, and a refusal is logged at
``WARNING`` so it is visible at the stack's default ``LogLevel``.
"""

from __future__ import annotations

import logging
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
from gate_premises import load_template

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
RESPONSE_URL = (
    "https://cloudformation-custom-resource-response.example/x?X-Amz-Signature=s3ntinel"
)


def _code() -> str:
    body = load_template(REPO / "template.yaml")["Resources"]["StacknameCheckFunction"]
    return body["Properties"]["InlineCode"]


def _run(monkeypatch, request_type: str, name: str) -> list:
    sent: list = []
    stub = types.ModuleType("cfnresponse")
    stub.SUCCESS, stub.FAILED = "SUCCESS", "FAILED"
    stub.send = (
        lambda event, context, status, data, reason=None, physicalResourceId=None: (
            sent.append((status, reason))
        )
    )
    monkeypatch.setitem(sys.modules, "cfnresponse", stub)
    namespace: dict = {}
    exec(compile(_code(), "StacknameCheckFunction", "exec"), namespace)
    namespace["handler"](
        {
            "RequestType": request_type,
            "LogicalResourceId": "IsStacknameLengthOK",
            "StackId": "arn:aws:cloudformation:us-east-1:111122223333:stack/s/guid",
            "ResponseURL": RESPONSE_URL,
            "ResourceProperties": {"InputString": name, "MaxLength": "25"},
        },
        SimpleNamespace(),
    )
    return sent


@pytest.mark.parametrize("request_type", ["Create", "Update", "Delete"])
def test_the_request_event_is_not_logged(monkeypatch, caplog, request_type):
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    with caplog.at_level(logging.DEBUG):
        _run(monkeypatch, request_type, "short")
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert caplog.records, (
        "the handler logged nothing at DEBUG; the probe reads nothing"
    )
    assert "X-Amz-Signature" not in text and RESPONSE_URL not in text


def test_a_refusal_is_logged_at_the_default_level(monkeypatch, caplog):
    monkeypatch.setenv("LOG_LEVEL", "WARN")
    with caplog.at_level(logging.WARNING):
        sent = _run(monkeypatch, "Create", "x" * 40)
    assert sent and sent[0][0] == "FAILED"
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("too long" in m for m in warnings)


def test_an_accepted_name_logs_nothing_at_the_default_level(monkeypatch, caplog):
    monkeypatch.setenv("LOG_LEVEL", "WARN")
    with caplog.at_level(logging.WARNING):
        sent = _run(monkeypatch, "Create", "short")
    assert sent and sent[0][0] == "SUCCESS"
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
