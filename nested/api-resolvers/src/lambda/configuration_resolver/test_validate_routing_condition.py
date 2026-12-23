# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
``validateRoutingCondition``: the routing condition editor's Validate (IDP-0015).

It runs the check Save runs (``check_routing_condition``) on one condition, over the
classes the caller sends, and answers ``{valid, message, column}``. An invalid
condition is an answer; input that is not a condition is ``BAD_ARGUMENT`` and input
over the bounds ``TOO_LARGE``, both a ``ValueError`` the API returns as a 400. Only
an Admin may call it.
"""

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest
from moto import mock_aws

from idp_common.config.configuration_manager import ConfigurationValidationError
from idp_common.config.models import IDPConfig
from idp_common.config.routing_validation import validate_routing

os.environ.setdefault("CONFIGURATION_TABLE_NAME", "test-config-table")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

pytestmark = pytest.mark.unit

_CLASSES = [
    {
        "$id": "Invoice",
        "x-aws-idp-document-type": "Invoice",
        "type": "object",
        "properties": {"Total": {"type": "number"}},
    }
]
_POLICY_CLASSES = [
    {
        "$id": "invoice_controls",
        "x-aws-idp-policy-type": "invoice_controls",
        "rule_properties": {"total_matches": {"description": "Totals match"}},
    }
]


def _load_index():
    name = "config_resolver_validate_condition_index"
    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).with_name("index.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()


@pytest.fixture(autouse=True)
def aws(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setattr(
        index, "_get_user_allowed_config_versions", lambda email, sub="": None
    )
    with mock_aws():
        yield


def _call(group="Admin", **args):
    args.setdefault("classes", json.dumps(_CLASSES))
    args.setdefault("policyClasses", json.dumps(_POLICY_CLASSES))
    return index.handler(
        {
            "info": {"fieldName": "validateRoutingCondition"},
            "arguments": args,
            "identity": {
                "claims": {"cognito:groups": [group], "email": "someone@example.com"}
            },
        },
        None,
    )


def _condition(input_name, test, path=""):
    return json.dumps({"input": input_name, "path": path, "test": test})


@pytest.mark.parametrize("group", ["Author", "Viewer", "Reviewer", "Annotator"])
def test_admin_only(group):
    # The resolver's group check raises its "Unauthorized:" exception (a 403 at
    # the dispatcher), as for every operation in its group map.
    with pytest.raises(Exception, match="^Unauthorized: operation 'validateRout"):
        _call(group, condition=_condition("page_count", "> 1"))
    assert index._OPERATION_REQUIRED_GROUPS["validateRoutingCondition"] == {"Admin"}


def test_valid():
    out = _call(condition=_condition("field_value", "> 10", path="Invoice:Total"))
    assert out == {"valid": True, "message": None, "column": None}


def test_the_unsaved_classes_are_used():
    condition = _condition("field_value", "> 10", path="Receipt:Total")
    assert _call(condition=condition)["valid"] is False
    receipt = [dict(_CLASSES[0], **{"$id": "Receipt"})]
    receipt[0]["x-aws-idp-document-type"] = "Receipt"
    assert _call(condition=condition, classes=json.dumps(receipt))["valid"] is True


def test_invalid_returns_message_and_column():
    out = _call(condition=_condition("page_count", "> "), tableId="t1", ruleId="big")
    assert out["valid"] is False
    assert out["column"] == 3
    assert out["message"].startswith(
        "Routing table 't1', rule 'big', input 'page_count': the test is not valid"
    )


def test_same_message_as_save():
    condition = {"input": "field_value", "path": "Invoice:Totl", "test": "> 1"}
    config = IDPConfig(
        classes=_CLASSES,
        policy_classes=_POLICY_CLASSES,
        routing={
            "tables": [
                {
                    "rules": [
                        {
                            "id": "big",
                            "conditions": [condition],
                            "actions": [{"type": "review_queue", "queue": "q1"}],
                        }
                    ]
                }
            ]
        },
    )
    with pytest.raises(ConfigurationValidationError) as raised:
        validate_routing(config)
    out = _call(condition=json.dumps(condition), ruleId="big")
    assert out["message"] == str(raised.value)
    assert out["column"] is None


@pytest.mark.parametrize(
    "args, what",
    [
        ({"condition": json.dumps({"input": "x", "test": "x" * 5000})}, "condition"),
        (
            {
                "condition": _condition("page_count", "> 1"),
                "classes": json.dumps(["x" * (600 * 1024)]),
                "policyClasses": json.dumps(["y" * (600 * 1024)]),
            },
            "classes and policy classes",
        ),
    ],
)
def test_too_large(args, what):
    with pytest.raises(ValueError, match=f"^TOO_LARGE: the {what}"):
        _call(**args)


@pytest.mark.parametrize(
    "args",
    [
        {"condition": "not json"},
        {"condition": json.dumps(["a list"])},
        {"condition": json.dumps({"path": "no input"})},
        {"condition": _condition("page_count", "> 1"), "classes": json.dumps({})},
        {"condition": _condition("page_count", "> 1"), "policyClasses": "{"},
        {"condition": _condition("page_count", "> 1"), "ruleId": 5},
    ],
)
def test_bad_argument(args):
    with pytest.raises(ValueError, match="^BAD_ARGUMENT"):
        _call(**args)
