# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The physical id this Lambda's vendored ``cfnresponse.py`` sends by default.

The copy beside the handler is the one Lambda runs, and the coverage ratchet reads
each copy separately, so it is exercised here rather than only through the
canonical copy's tests in ``nested/bedrockkb/src/s3_vectors_manager/tests``.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

pytestmark = pytest.mark.unit

HERE = Path(__file__).resolve().parent
EVENT = {
    "ResponseURL": "https://cloudformation-custom-resource-response.example/x",
    "StackId": "arn:aws:cloudformation:us-east-1:123456789012:stack/my-stack/guid",
    "RequestId": "req-1",
    "LogicalResourceId": "Resource",
}
CONTEXT = SimpleNamespace(log_stream_name="2026/12/13/fn[$LATEST]" + "0" * 32)


class _Reply:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


@pytest.fixture
def vendored(monkeypatch) -> tuple[ModuleType, list]:
    # A private name: a handler test may have put a stub at sys.modules["cfnresponse"].
    spec = importlib.util.spec_from_file_location(
        f"vendored_cfnresponse_{HERE.name}", HERE / "cfnresponse.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sent: list = []

    def urlopen(req, timeout=None):
        sent.append(json.loads(req.data))
        return _Reply()

    monkeypatch.setattr(module.urllib.request, "urlopen", urlopen)
    return module, sent


def test_a_create_reports_an_id_from_the_stack_and_the_logical_id(vendored):
    module, sent = vendored
    module.send(dict(EVENT, RequestType="Create"), CONTEXT, module.SUCCESS, {})
    assert sent[-1]["PhysicalResourceId"] == "my-stack-Resource"


def test_an_update_reports_the_id_it_was_sent(vendored):
    module, sent = vendored
    for incoming in ("my-stack-Resource", CONTEXT.log_stream_name):
        event = dict(EVENT, RequestType="Update", PhysicalResourceId=incoming)
        module.send(event, CONTEXT, module.SUCCESS, {})
        assert sent[-1]["PhysicalResourceId"] == incoming


def test_a_stack_id_without_a_name_falls_back_to_the_logical_id(vendored):
    module, sent = vendored
    event = dict(EVENT, RequestType="Create", StackId="not-an-arn")
    module.send(event, CONTEXT, module.SUCCESS, {})
    assert sent[-1]["PhysicalResourceId"] == "Resource"
