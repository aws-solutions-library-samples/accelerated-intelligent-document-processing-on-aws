# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The names ``StackInfo`` reads from Parameter Store are the ones a host publishes,
and each carries the value ``StackInfo`` reads from CloudFormation (issue #2880).

``idp_sdk._core.stack_info.StackInfo.get_resources`` resolves a host through
``/idp/<host>/*`` when the host publishes contract version 1 at revision 2 or
later, and through the stack's outputs and resources otherwise. The two paths have
to give the same answer, or a host would behave differently depending on whether
the caller may read CloudFormation. These tests read the templates, not a deployed
stack: for every key ``get_resources`` returns, the contract name it reads is
published by the host, unconditionally, and the root template passes it the value
of the output the CloudFormation path reads. ``idp_sdk`` does not import
``idp_feature_sdk``, so the constants the two packages each hold are compared here.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import image_inventory  # noqa: E402

from idp_feature_sdk import host_values  # noqa: E402
from idp_sdk._core import stack_info  # noqa: E402

pytestmark = pytest.mark.unit

HOST_TEMPLATE = "feature-platform/main-stack-extensions/template.yaml"
_NAME = re.compile(r"^/idp/\$\{MainStackName\}/(?P<name>[A-Za-z0-9]+)$")

#: get_resources() key -> what the CloudFormation path reads: ("output", key) or
#: ("resource", logical id). Read from stack_info.py's CloudFormation branch.
CLOUDFORMATION_SOURCE = {
    "InputBucket": ("output", "S3InputBucketName"),
    "OutputBucket": ("output", "S3OutputBucketName"),
    "ConfigurationBucket": ("output", "S3ConfigurationBucketName"),
    "EvaluationBaselineBucket": ("output", "S3EvaluationBaselineBucketName"),
    "TestSetBucket": ("output", "S3TestSetBucketName"),
    "DocumentQueueUrl": ("output", "SQSDocumentQueueUrl"),
    "LookupFunctionName": ("output", "LambdaLookupFunctionName"),
    "StateMachineArn": ("output", "StateMachineArn"),
    "DocumentsTable": ("resource", "TrackingTable"),
    "HITLTable": ("output", "HITLTableName"),
}


def _load(path: str) -> Dict[str, Any]:
    return image_inventory.load_template(path, REPO)


def _sub(value: Any) -> str:
    if isinstance(value, dict) and len(value) == 1:
        ((tag, argument),) = value.items()
        if tag in ("Fn::Sub", "!Sub") and isinstance(argument, str):
            return argument
    return ""


def _ref(value: Any) -> Any:
    if isinstance(value, dict) and len(value) == 1:
        ((tag, argument),) = value.items()
        if tag in ("Ref", "!Ref"):
            return argument
    return None


def published() -> Dict[str, Dict[str, Any]]:
    """``{name: parameter resource}`` of every ``/idp/<host>/<name>`` the Feature
    Platform stack publishes."""
    out: Dict[str, Dict[str, Any]] = {}
    for body in (_load(HOST_TEMPLATE).get("Resources") or {}).values():
        if (body or {}).get("Type") != "AWS::SSM::Parameter":
            continue
        match = _NAME.match(_sub((body.get("Properties") or {}).get("Name")))
        if match:
            out[match.group("name")] = body
    return out


def test_the_sdk_and_the_feature_sdk_name_the_same_contract():
    assert stack_info.CONTRACT_ROOT == host_values.ROOT
    assert stack_info.CONTRACT_VERSION_NAME == host_values.CONTRACT_VERSION_NAME
    assert stack_info.CONTRACT_REVISION_NAME == host_values.CONTRACT_REVISION_NAME
    assert stack_info.SUPPORTED_CONTRACT_VERSION == host_values.CONTRACT_VERSION
    assert stack_info.CLIENT_VALUE_NAMES == host_values.CLIENT_VALUE_NAMES
    assert int(host_values.CONTRACT_REVISION) >= stack_info.MIN_CONTRACT_REVISION


def test_every_get_resources_key_is_read_from_a_contract_name():
    assert set(stack_info.CONTRACT_RESOURCES) == set(CLOUDFORMATION_SOURCE)
    contract = set(host_values.HOST_VALUE_NAMES) | set(host_values.CLIENT_VALUE_NAMES)
    unknown = sorted(set(stack_info.CONTRACT_RESOURCES.values()) - contract)
    assert not unknown, (
        f"{unknown} are in neither HOST_VALUE_NAMES nor CLIENT_VALUE_NAMES"
    )


def test_every_client_value_is_read_by_stack_info():
    """A client value nothing reads is a name the contract carries for no one."""
    unread = sorted(
        set(host_values.CLIENT_VALUE_NAMES)
        - set(stack_info.CONTRACT_RESOURCES.values())
    )
    assert not unread


def _non_empty_parameter(condition: Any) -> Any:
    """``P`` for a condition written ``!Not [!Equals [!Ref P, '']]``, else None."""
    if not (isinstance(condition, dict) and len(condition) == 1):
        return None
    ((tag, argument),) = condition.items()
    if tag not in ("Fn::Not", "!Not") or not isinstance(argument, list):
        return None
    (inner,) = argument
    if not (isinstance(inner, dict) and len(inner) == 1):
        return None
    ((tag, pair),) = inner.items()
    if tag not in ("Fn::Equals", "!Equals") or len(pair) != 2 or pair[1] != "":
        return None
    return _ref(pair[0])


@pytest.mark.parametrize("key", sorted(stack_info.CONTRACT_RESOURCES))
def test_the_host_publishes_each_name_stack_info_reads_on_every_host(key):
    """On every revision-2 host, so a missing name can only mean a partial publish,
    which StackInfo sets aside. A parameter may carry a condition only of the form
    "its stack parameter is not empty", and only when the root passes that stack
    parameter a resource's name, which is never empty."""
    name = stack_info.CONTRACT_RESOURCES[key]
    body = published().get(name)
    assert body is not None, f"{HOST_TEMPLATE} publishes no /idp/<host>/{name}"
    if "Condition" not in body:
        return
    conditions = _load(HOST_TEMPLATE)["Conditions"]
    parameter = _non_empty_parameter(conditions[body["Condition"]])
    assert parameter, f"/idp/<host>/{name} has condition {body['Condition']}"
    passed = _load("template.yaml")["Resources"]["FeaturePlatformStack"]["Properties"][
        "Parameters"
    ][parameter]
    resources = _load("template.yaml")["Resources"]
    assert _ref(passed) in resources, (
        f"{parameter} is passed {passed!r}, which may be empty, so "
        f"/idp/<host>/{name} may be absent on a revision-2 host"
    )
    assert "Condition" not in resources[_ref(passed)], (
        f"{parameter} is passed {_ref(passed)}, a conditional resource, so "
        f"/idp/<host>/{name} may be absent on a revision-2 host"
    )


def test_the_host_publishes_the_revision_stack_info_needs():
    body = published()[host_values.CONTRACT_REVISION_NAME]
    assert "Condition" not in body
    assert str(body["Properties"]["Value"]) == host_values.CONTRACT_REVISION
    version = published()[host_values.CONTRACT_VERSION_NAME]
    assert str(version["Properties"]["Value"]) == host_values.CONTRACT_VERSION


@pytest.mark.parametrize("key", sorted(stack_info.CONTRACT_RESOURCES))
def test_each_contract_value_is_what_the_cloudformation_path_reads(key):
    """The parameter's value is a nested-stack parameter, and the root passes it
    the expression of the output (or the resource) the CloudFormation path reads."""
    name = stack_info.CONTRACT_RESOURCES[key]
    parameter = _ref(published()[name]["Properties"]["Value"])
    assert parameter, f"/idp/<host>/{name} is not a Ref of a stack parameter"
    root = _load("template.yaml")
    passed = root["Resources"]["FeaturePlatformStack"]["Properties"]["Parameters"]
    assert parameter in passed, f"the root does not pass {parameter}"
    kind, source = CLOUDFORMATION_SOURCE[key]
    if kind == "resource":
        assert _ref(passed[parameter]) == source
    else:
        assert passed[parameter] == root["Outputs"][source]["Value"], (
            f"{parameter} is passed {passed[parameter]!r}, and the output "
            f"{source} that the CloudFormation path reads is "
            f"{root['Outputs'][source]['Value']!r}"
        )
