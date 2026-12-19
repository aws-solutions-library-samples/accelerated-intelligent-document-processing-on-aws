# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""GetDomainLambda: the lower-cased stack name, and a timestamped variant of it.

``GetDomain`` uses ``OutputString`` as the Cognito domain prefix and ``GetLowercase``
uses ``Lowercase``; both keys are part of the resources' contract, and the physical
id must not change on an Update (a new id reads as a replacement).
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
_spec = importlib.util.spec_from_file_location("get_domain_index", _HERE / "index.py")
assert _spec and _spec.loader
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

STACK_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/IDP1-Stack/guid"


@pytest.fixture
def sent(monkeypatch):
    calls = []

    def send(event, context, status, data, physicalResourceId=None, **_):
        calls.append({"status": status, "data": data, "physical": physicalResourceId})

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
    return calls


def _event(request, value="IDP1-Stack", physical=None):
    event = {
        "RequestType": request,
        "StackId": STACK_ID,
        "LogicalResourceId": "GetDomain",
        "ResourceProperties": {"InputString": value},
    }
    if physical:
        event["PhysicalResourceId"] = physical
    return event


def test_create_answers_both_keys(sent):
    mod.handler(_event("Create"), None)

    (call,) = sent
    assert call["status"] == mod.custom_resource.SUCCESS
    assert call["data"]["Lowercase"] == "idp1-stack"
    prefix, _, stamp = call["data"]["OutputString"].rpartition("-")
    assert prefix == "idp1-stack" and stamp.isdigit()
    assert call["physical"] == "IDP1-Stack-GetDomain"


def test_an_update_keeps_the_physical_id(sent):
    mod.handler(_event("Update", physical="IDP1-Stack-GetDomain"), None)

    assert sent[0]["physical"] == "IDP1-Stack-GetDomain"


def test_a_missing_input_is_the_empty_string(sent):
    event = _event("Create")
    event["ResourceProperties"] = {}

    mod.handler(event, None)

    assert sent[0]["data"]["Lowercase"] == ""


class _Cognito:
    def __init__(self, domain=None):
        self.domain = domain
        self.calls = []

    def describe_user_pool(self, UserPoolId):  # noqa: N803 - the API's name
        self.calls.append(UserPoolId)
        pool = {"Id": UserPoolId}
        if self.domain:
            pool["Domain"] = self.domain
        return {"UserPool": pool}


@pytest.fixture
def cognito(monkeypatch):
    fake = _Cognito()

    def client(name, *args, **kwargs):
        assert name == "cognito-idp"
        return fake

    monkeypatch.setattr(mod.boto3, "client", client)
    return fake


def _with_pool(event):
    event["ResourceProperties"]["UserPoolId"] = "us-east-1_pool"
    return event


@pytest.mark.parametrize("request_type", ["Create", "Update"])
def test_the_pools_existing_domain_is_adopted_not_replaced(sent, cognito, request_type):
    """A Create under a new logical id (an upgrade) must not mint a new domain: the
    UserPoolDomain would be replaced and every hosted-UI and token URL change."""
    cognito.domain = "idp1-stack-1700000000000000000"
    mod.handler(_with_pool(_event(request_type, physical="IDP1-Stack-GetDomain")), None)

    (call,) = sent
    assert call["status"] == mod.custom_resource.SUCCESS
    assert call["data"]["OutputString"] == "idp1-stack-1700000000000000000"
    assert call["data"]["Lowercase"] == "idp1-stack"
    assert cognito.calls == ["us-east-1_pool"]


def test_a_create_that_adopts_records_it_in_the_physical_id(sent, cognito):
    cognito.domain = "idp1-stack-1"
    mod.handler(_with_pool(_event("Create")), None)

    (call,) = sent
    assert mod.custom_resource.split_physical_id(call["physical"]) == (
        "IDP1-Stack-GetDomain",
        {"adopted": True},
    )


def test_a_pool_without_a_domain_gets_a_new_prefix(sent, cognito):
    mod.handler(_with_pool(_event("Create")), None)

    (call,) = sent
    prefix, _, stamp = call["data"]["OutputString"].rpartition("-")
    assert prefix == "idp1-stack" and stamp.isdigit()
    assert call["physical"] == "IDP1-Stack-GetDomain"


def test_without_a_pool_nothing_is_described(sent, cognito):
    mod.handler(_event("Create"), None)

    assert cognito.calls == []


def test_a_pool_that_cannot_be_read_fails_rather_than_minting(sent, monkeypatch):
    """Falling back to a new prefix would silently replace the domain."""

    def client(name, *args, **kwargs):
        raise RuntimeError("AccessDeniedException")

    monkeypatch.setattr(mod.boto3, "client", client)
    monkeypatch.setattr(mod.custom_resource, "stack_status", lambda event: None)
    mod.handler(_with_pool(_event("Create")), None)

    assert sent[0]["status"] == mod.custom_resource.FAILED


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False], ids=["adopted", "created"])
def test_a_delete_does_nothing_in_any_row(sent, cognito, monkeypatch, row, adopted):
    status, stack_id, _kind = row
    monkeypatch.setattr(
        mod.custom_resource,
        "stack_status",
        lambda event: None if mod.custom_resource.is_terraform(event) else status,
    )
    event = _with_pool(_event("Delete"))
    event["StackId"] = stack_id
    event["PhysicalResourceId"] = mod.custom_resource.physical_id_with(
        "IDP1-Stack-GetDomain", adopted=adopted
    )

    mod.handler(event, None)

    assert [c["status"] for c in sent] == [mod.custom_resource.SUCCESS]
    assert cognito.calls == []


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
        "get_domain_level", _HERE / "index.py"
    )
    assert spec and spec.loader
    spec.loader.exec_module(importlib.util.module_from_spec(spec))

    assert root_level.level == expected
