# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""ResolveOIDCClientSecretFunction: the external OIDC provider's client secret.

Create and Update read the secret and answer it as ``SecretValue``; Delete reads
nothing and succeeds; a read that fails answers FAILED with the reason, so the stack
does not wait for a response that never comes.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path

import pytest

from idp_common.cfn import testing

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
    state["status"] = None
    monkeypatch.setattr(
        mod.custom_resource,
        "stack_status",
        lambda event: (
            None if mod.custom_resource.is_terraform(event) else state["status"]
        ),
    )
    monkeypatch.setattr(
        mod.custom_resource,
        "send",
        lambda event, response, context=None: send(
            event,
            context,
            response.status,
            response.data,
            reason=response.reason,
            physicalResourceId=response.physical_id,
        ),
    )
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
    assert sent["status"] == mod.custom_resource.SUCCESS
    assert sent["data"] == {"SecretValue": "client-secret-value"}
    assert sent["physical"] == "IDP1-ResolveOIDCClientSecret"
    assert world["sm"].calls == [PROVIDER_CREDENTIAL_ARN]


def test_delete_reads_nothing(world):
    mod.handler(_event("Delete"), None)

    assert world["sent"][0]["status"] == mod.custom_resource.SUCCESS
    assert world["sm"].calls == []


def test_a_failed_read_answers_failed_with_the_reason(world):
    world["sm"].error = RuntimeError("AccessDeniedException")

    mod.handler(_event("Create"), None)

    (sent,) = world["sent"]
    assert sent["status"] == mod.custom_resource.FAILED
    assert "AccessDeniedException" in sent["reason"]
    assert sent["data"] == {}


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_a_delete_does_nothing_in_any_row(world, row, adopted):
    """This resource removes nothing on any Delete (the contract's table never
    reaches a callback), and every Delete is answered SUCCESS."""
    status, stack_id, _kind = row
    world["status"] = status
    event = _event("Delete")
    event["StackId"] = stack_id
    event["PhysicalResourceId"] = mod.custom_resource.physical_id_with(
        "IDP1-Resource", adopted=adopted
    )

    mod.handler(event, None)

    assert [s["status"] for s in world["sent"]] == [mod.custom_resource.SUCCESS]
    assert not (world["sm"].calls)


@pytest.fixture
def root_level():
    root = logging.getLogger()
    before = root.level
    yield root
    root.setLevel(before)


@pytest.mark.parametrize(
    "value, expected",
    [("WARN", logging.WARNING), ("DEBUG", logging.DEBUG), (None, logging.INFO)],
)
def test_the_log_level_comes_from_log_level(monkeypatch, root_level, value, expected):
    """The function's LogLevel parameter, not a hardcoded INFO."""
    if value is None:
        monkeypatch.delenv("LOG_LEVEL", raising=False)
    else:
        monkeypatch.setenv("LOG_LEVEL", value)
    spec = importlib.util.spec_from_file_location(
        "resolve_oidc_level", _HERE / "index.py"
    )
    assert spec and spec.loader
    spec.loader.exec_module(importlib.util.module_from_spec(spec))

    assert root_level.level == expected
