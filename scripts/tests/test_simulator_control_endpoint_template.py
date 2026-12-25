# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""How the host wires the marketplace simulator's IAM-authorized control endpoint.

``FeaturePlatformSimulatorControlEndpoint`` (a Lambda function URL) and
``FeaturePlatformSimulatorControlFunctionArn`` (the function behind it) are root
parameters, forwarded to the Feature Platform stack. These tests hold the parts a
reading of the template could get wrong without any other gate noticing:

* the grant is the two invoke actions on exactly the named ARN, present only when
  an ARN is named, so there is no wildcard and no grant on a default host;
* the unsubscribe function receives the endpoint, which is what makes it sign;
* the endpoint is published under ``/idp/<host>/`` only when set, and the host
  publishes contract revision 5 or later;
* the root template passes both values down and refuses one without the other;
* empty, the default, keeps both parameters valid and today's behaviour.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
ROOT_TEMPLATE = REPO / "template.yaml"
FP_TEMPLATE = REPO / "feature-platform/main-stack-extensions/template.yaml"


class _Loader(_YamlLoaderBase):
    pass


def _construct(loader: Any, suffix: str, node: Any) -> Any:
    if isinstance(node, yaml.ScalarNode):
        value: Any = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    if suffix == "Ref":
        return {"Ref": value}
    if suffix == "Condition":
        return {"Condition": value}
    return {f"Fn::{suffix}": value}


_Loader.add_multi_constructor("!", _construct)


def _load(path: Path) -> dict:
    return yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)  # noqa: S506 - safe-loader subclass


@pytest.fixture(scope="module")
def fp() -> dict:
    return _load(FP_TEMPLATE)


@pytest.fixture(scope="module")
def root() -> dict:
    return _load(ROOT_TEMPLATE)


def _control_policy(fp: dict) -> list:
    role = fp["Resources"]["FeaturePlatformLambdaRole"]["Properties"]
    found = []
    for entry in role["Policies"]:
        if "Fn::If" in entry:
            condition, then, _else = entry["Fn::If"]
            if then.get("PolicyName") == "InvokeSimulatorControlEndpoint":
                found.append((condition, then, _else))
    return found


def test_the_grant_is_the_two_invoke_actions_on_the_named_arn_only(fp: dict) -> None:
    [(condition, policy, otherwise)] = _control_policy(fp)
    assert condition == "HasSimulatorControlFunctionArn"
    assert otherwise == {"Ref": "AWS::NoValue"}
    assert fp["Conditions"]["HasSimulatorControlFunctionArn"] == {
        "Fn::Not": [{"Fn::Equals": [{"Ref": "SimulatorControlFunctionArn"}, ""]}]
    }
    [statement] = policy["PolicyDocument"]["Statement"]
    assert statement["Effect"] == "Allow"
    assert sorted(statement["Action"]) == [
        "lambda:InvokeFunction",
        "lambda:InvokeFunctionUrl",
    ]
    assert statement["Resource"] == {"Ref": "SimulatorControlFunctionArn"}


def test_no_other_statement_grants_lambda_invoke(fp: dict) -> None:
    """The invoke grant exists in one place; a second, wider copy would be missed."""
    role = fp["Resources"]["FeaturePlatformLambdaRole"]["Properties"]
    text = yaml.safe_dump(role["Policies"])
    assert text.count("lambda:InvokeFunctionUrl") == 1
    assert text.count("lambda:InvokeFunction\n") == 1
    assert text.count("lambda:Invoke") == 2


def test_the_unsubscribe_function_receives_the_control_endpoint(fp: dict) -> None:
    env = fp["Resources"]["UnsubscribeFeatureFunction"]["Properties"]["Environment"][
        "Variables"
    ]
    assert env["SIMULATOR_CONTROL_ENDPOINT"] == {"Ref": "SimulatorControlEndpoint"}


def test_the_endpoint_is_published_only_when_set(fp: dict) -> None:
    param = fp["Resources"]["HostSimulatorControlEndpointParameter"]
    assert param["Type"] == "AWS::SSM::Parameter"
    assert param["Condition"] == "HasSimulatorControlEndpoint"
    assert param["Properties"]["Name"] == {
        "Fn::Sub": "/idp/${MainStackName}/FeaturePlatformSimulatorControlEndpoint"
    }
    assert param["Properties"]["Value"] == {"Ref": "SimulatorControlEndpoint"}
    revision = fp["Resources"]["HostContractRevisionParameter"]["Properties"]
    assert int(revision["Value"]) >= 5


def test_the_root_passes_both_values_down(root: dict) -> None:
    passed = None
    for resource in root["Resources"].values():
        params = (resource.get("Properties") or {}).get("Parameters") or {}
        if "SimulatorEntitlementEndpoint" in params:
            passed = params
    assert passed is not None
    assert passed["SimulatorControlEndpoint"] == {
        "Ref": "FeaturePlatformSimulatorControlEndpoint"
    }
    assert passed["SimulatorControlFunctionArn"] == {
        "Ref": "FeaturePlatformSimulatorControlFunctionArn"
    }


def test_the_root_refuses_one_without_the_other(root: dict) -> None:
    rules = root["Rules"]
    pairs = {
        (
            "FeaturePlatformSimulatorControlEndpoint",
            "FeaturePlatformSimulatorControlFunctionArn",
        ),
        (
            "FeaturePlatformSimulatorControlFunctionArn",
            "FeaturePlatformSimulatorControlEndpoint",
        ),
    }

    def _non_empty_ref(node: Any) -> Any:
        """The parameter in ``!Not [!Equals [!Ref <p>, ""]]``, else None."""
        try:
            [equals] = node["Fn::Not"]
            ref, empty = equals["Fn::Equals"]
            return ref["Ref"] if empty == "" else None
        except (KeyError, TypeError, ValueError):
            return None

    seen = set()
    for rule in rules.values():
        when = _non_empty_ref(rule.get("RuleCondition"))
        for assertion in rule.get("Assertions", []):
            required = _non_empty_ref(assertion.get("Assert"))
            if when and required:
                seen.add((when, required))
    assert pairs <= seen


CONTROL_URLS_OK = [
    "",
    "https://abc123def456.lambda-url.us-west-2.on.aws/",
    "https://abc123def456.lambda-url.us-gov-west-1.on.aws",
]
CONTROL_URLS_BAD = [
    "http://abc123def456.lambda-url.us-west-2.on.aws/",
    "https://simulator.example.com",
    "https://abc.lambda-url.us-west-2.on.aws.example.com/",
    "https://abc.lambda-url.us-west-2.on.aws/admin",
]
ARNS_OK = [
    "",
    "arn:aws:lambda:us-west-2:123456789012:function:sim-control",
    "arn:aws-us-gov:lambda:us-gov-west-1:123456789012:function:sim-control:live",
]
ARNS_BAD = [
    "arn:aws:lambda:us-west-2:123456789012:function:*",
    "*",
    "arn:aws:lambda:us-west-2:123456789012:function:sim-control/*",
    "arn:aws:iam::123456789012:role/x",
]


@pytest.mark.parametrize(
    ("template_name", "param"),
    [
        ("root", "FeaturePlatformSimulatorControlEndpoint"),
        ("fp", "SimulatorControlEndpoint"),
    ],
)
def test_the_endpoint_pattern(
    root: dict, fp: dict, template_name: str, param: str
) -> None:
    spec = {"root": root, "fp": fp}[template_name]["Parameters"][param]
    assert spec["Default"] == ""
    pattern = re.compile(spec["AllowedPattern"])
    for ok in CONTROL_URLS_OK:
        assert pattern.fullmatch(ok), ok
    for bad in CONTROL_URLS_BAD:
        assert not pattern.fullmatch(bad), bad


@pytest.mark.parametrize(
    ("template_name", "param"),
    [
        ("root", "FeaturePlatformSimulatorControlFunctionArn"),
        ("fp", "SimulatorControlFunctionArn"),
    ],
)
def test_the_arn_pattern_admits_no_wildcard(
    root: dict, fp: dict, template_name: str, param: str
) -> None:
    spec = {"root": root, "fp": fp}[template_name]["Parameters"][param]
    assert spec["Default"] == ""
    pattern = re.compile(spec["AllowedPattern"])
    for ok in ARNS_OK:
        assert pattern.fullmatch(ok), ok
    for bad in ARNS_BAD:
        assert not pattern.fullmatch(bad), bad
