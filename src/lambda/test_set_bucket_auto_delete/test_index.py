# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""TestSetBucketAutoDeleteFunction: empty the test-set bucket on stack delete.

Only Delete empties the bucket (every object version), and every request is
answered SUCCESS, a failed emptying included, so a cleanup problem never blocks a
stack delete or an update.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
_spec = importlib.util.spec_from_file_location(
    "test_set_bucket_auto_delete_index", _HERE / "index.py"
)
assert _spec and _spec.loader
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

STACK_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/IDP1/guid"


class _Versions:
    def __init__(self, state):
        self.state = state

    def all(self):
        return self

    def delete(self):
        if self.state.get("error"):
            raise RuntimeError(self.state["error"])
        self.state["emptied"].append(self.state["bucket"])


class _Bucket:
    def __init__(self, state, name):
        state["bucket"] = name
        self.object_versions = _Versions(state)


class _S3Resource:
    def __init__(self, state):
        self.state = state

    def Bucket(self, name):  # noqa: N802 - boto3's resource API
        return _Bucket(self.state, name)


@pytest.fixture
def world(monkeypatch):
    state = {"emptied": [], "sent": []}

    def resource(name, *args, **kwargs):
        assert name == "s3"
        return _S3Resource(state)

    def send(event, context, status, data, reason=None, physicalResourceId=None):
        state["sent"].append(
            {"status": status, "reason": reason, "physical": physicalResourceId}
        )

    monkeypatch.setattr(mod.boto3, "resource", resource)
    monkeypatch.setattr(mod.cfnresponse, "send", send)
    return state


def _event(request):
    return {
        "RequestType": request,
        "StackId": STACK_ID,
        "LogicalResourceId": "TestSetBucketAutoDelete",
        "ResourceProperties": {"BucketName": "idp1-testset"},
    }


def test_delete_empties_every_version(world):
    mod.handler(_event("Delete"), None)

    assert world["emptied"] == ["idp1-testset"]
    assert world["sent"][0]["status"] == mod.cfnresponse.SUCCESS
    assert world["sent"][0]["physical"] == "IDP1-TestSetBucketAutoDelete"


@pytest.mark.parametrize("request_type", ["Create", "Update"])
def test_create_and_update_touch_nothing(world, request_type):
    mod.handler(_event(request_type), None)

    assert world["emptied"] == []
    assert world["sent"][0]["status"] == mod.cfnresponse.SUCCESS


def test_a_failed_emptying_still_succeeds_and_says_so(world):
    world["error"] = "AccessDenied"

    mod.handler(_event("Delete"), None)

    (sent,) = world["sent"]
    assert sent["status"] == mod.cfnresponse.SUCCESS
    assert "AccessDenied" in sent["reason"]
