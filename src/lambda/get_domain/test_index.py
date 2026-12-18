# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""GetDomainLambda: the lower-cased stack name, and a timestamped variant of it.

``GetDomain`` uses ``OutputString`` as the Cognito domain prefix and ``GetLowercase``
uses ``Lowercase``; both keys are part of the resources' contract, and the physical
id must not change on an Update (a new id reads as a replacement).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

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

    monkeypatch.setattr(mod.cfnresponse, "send", send)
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
    assert call["status"] == mod.cfnresponse.SUCCESS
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
