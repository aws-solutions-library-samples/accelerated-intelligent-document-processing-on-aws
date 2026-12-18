# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""ResolveOIDCClientSecretFunction: the external OIDC provider's client secret.

Create and Update read the secret and answer it as ``SecretValue``; Delete reads
nothing and succeeds; a read that fails answers FAILED with the reason, so the stack
does not wait for a response that never comes.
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
    "resolve_oidc_client_secret_index", _HERE / "index.py"
)
assert _spec and _spec.loader
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

PROVIDER_CREDENTIAL_ARN = (
    "arn:aws:secretsmanager:us-east-1:123456789012:secret:idp-oidc-AbCdEf"
)
STACK_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/IDP1/guid"


class _SecretsManager:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def get_secret_value(self, SecretId):
        self.calls.append(SecretId)
        if self.error:
            raise self.error
        return {"SecretString": "client-secret-value"}


@pytest.fixture
def world(monkeypatch):
    state = {"sm": _SecretsManager(), "sent": []}

    def client(name, *args, **kwargs):
        assert name == "secretsmanager"
        return state["sm"]

    def send(event, context, status, data, reason=None, physicalResourceId=None):
        state["sent"].append(
            {
                "status": status,
                "data": data,
                "reason": reason,
                "physical": physicalResourceId,
            }
        )

    monkeypatch.setattr(mod.boto3, "client", client)
    monkeypatch.setattr(mod.cfnresponse, "send", send)
    return state


def _event(request):
    return {
        "RequestType": request,
        "StackId": STACK_ID,
        "LogicalResourceId": "ResolveOIDCClientSecret",
        "ResourceProperties": {"SecretArn": PROVIDER_CREDENTIAL_ARN},
    }


@pytest.mark.parametrize("request_type", ["Create", "Update"])
def test_the_secret_is_answered(world, request_type):
    mod.handler(_event(request_type), None)

    (sent,) = world["sent"]
    assert sent["status"] == mod.cfnresponse.SUCCESS
    assert sent["data"] == {"SecretValue": "client-secret-value"}
    assert sent["physical"] == "IDP1-ResolveOIDCClientSecret"
    assert world["sm"].calls == [PROVIDER_CREDENTIAL_ARN]


def test_delete_reads_nothing(world):
    mod.handler(_event("Delete"), None)

    assert world["sent"][0]["status"] == mod.cfnresponse.SUCCESS
    assert world["sm"].calls == []


def test_a_failed_read_answers_failed_with_the_reason(world):
    world["sm"].error = RuntimeError("AccessDeniedException")

    mod.handler(_event("Create"), None)

    (sent,) = world["sent"]
    assert sent["status"] == mod.cfnresponse.FAILED
    assert "AccessDeniedException" in sent["reason"]
    assert sent["data"] == {}
