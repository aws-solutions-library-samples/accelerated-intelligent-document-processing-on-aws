# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""With ``DeployInVPC`` on, the stack's CodeBuild builds and the DMN engine run in the VPC.

A VPC-secured deployment (``docs/vpc-secured-mode.md``) puts the document-processing
functions and the CodeBuild builds in the customer's subnets, so that their traffic
leaves through the customer's egress controls. The DMN engine stack once received no
VPC settings: its Maven build ran on CodeBuild's own network, and its function, which
receives the document values a routing table reads, ran outside the VPC.

The CodeBuild half is asserted over every project the parent template and the stacks
it deploys declare, so a new build is covered without being listed: each attaches
with the shape the pattern stack's image build uses, under the template's
``DeployInVPC`` condition, and a nested stack gets the parent's VPC settings under the
parent's. The function half is the engine's own: its VPC config, the network-interface
grant Lambda needs for it, and a version that is republished when the VPC changes,
because the ``live`` alias invokes a published version, which keeps the network it was
published with.
"""

from __future__ import annotations

import json

import gate_premises
import pytest

PARENT = gate_premises.PARENT_TEMPLATE
ENGINE_TEMPLATE = "nested/dmn-engine/template.yaml"

_NO_VALUE = {"Fn::Ref": "AWS::NoValue"}
_SECURITY_GROUP = [{"Fn::Ref": "LambdaSecurityGroupId"}]
_BUILD_VPC = {
    "Fn::If": [
        "DeployInVPC",
        {
            "VpcId": {"Fn::Ref": "VpcId"},
            "Subnets": {"Fn::Ref": "PrivateSubnetIds"},
            "SecurityGroupIds": _SECURITY_GROUP,
        },
        _NO_VALUE,
    ]
}
_FUNCTION_VPC = {
    "Fn::If": [
        "DeployInVPC",
        {
            "SubnetIds": {"Fn::Ref": "PrivateSubnetIds"},
            "SecurityGroupIds": _SECURITY_GROUP,
        },
        _NO_VALUE,
    ]
}
#: What the parent passes a nested stack when DeployInVPC is on. Each parameter is an
#: ``Fn::If`` on the parent's DeployInVPC with this as its true branch; the false branch
#: may differ (the pattern stack's security group has a private-API branch of its own).
_PASSED_IN_VPC = {
    "VpcId": {"Fn::Ref": "VpcId"},
    "PrivateSubnetIds": {"Fn::Join": [",", {"Fn::Ref": "PrivateSubnetIds"}]},
    "LambdaSecurityGroupId": {"Fn::Ref": "LambdaSecurityGroupId"},
}
_PARENT_CONDITION = {"Fn::Equals": [{"Fn::Ref": "DeployInVPC"}, "true"]}
_NESTED_CONDITION = {"Fn::Not": [{"Fn::Equals": [{"Fn::Ref": "VpcId"}, ""]}]}


def _deployed() -> list[str]:
    return [PARENT, *sorted(set(gate_premises.nested_stack_sources().values()))]


def _codebuild_projects() -> list[tuple[str, str]]:
    found = []
    for rel in _deployed():
        resources = gate_premises.load_template(rel).get("Resources") or {}
        for logical_id, body in resources.items():
            if isinstance(body, dict) and body.get("Type") == "AWS::CodeBuild::Project":
                found.append((rel, logical_id))
    return found


def _role_id(reference: object) -> str:
    """The logical id a ``Ref`` or ``GetAtt <id>.Arn`` names."""
    assert isinstance(reference, dict), reference
    if "Fn::Ref" in reference:
        return str(reference["Fn::Ref"])
    target = reference["Fn::GetAtt"]
    return target.split(".")[0] if isinstance(target, str) else target[0]


def _grants_under_vpc_condition(role: dict, action: str) -> bool:
    """Whether ``role`` grants ``action`` in a statement behind ``DeployInVPC``."""
    blob = json.dumps(role, default=str)
    return action in blob and '"DeployInVPC"' in blob


def test_the_stack_has_codebuild_projects() -> None:
    assert _codebuild_projects(), "no CodeBuild project found in the deployed templates"


@pytest.mark.parametrize(
    "project", _codebuild_projects(), ids=lambda p: f"{p[0]}:{p[1]}"
)
def test_every_codebuild_project_attaches_to_the_vpc(project) -> None:
    rel, logical_id = project
    template = gate_premises.load_template(rel)
    body = template["Resources"][logical_id]
    properties = body.get("Properties") or {}

    assert properties.get("VpcConfig") == _BUILD_VPC, (
        f"{rel}:{logical_id} does not attach to the VPC under DeployInVPC. With "
        "DeployInVPC on, a build must run in the customer's subnets: "
        f"{json.dumps(_BUILD_VPC)}"
    )
    condition = (template.get("Conditions") or {}).get("DeployInVPC")
    assert condition == (_PARENT_CONDITION if rel == PARENT else _NESTED_CONDITION), (
        f"{rel}'s DeployInVPC condition is {condition!r}"
    )
    role = template["Resources"][_role_id(properties.get("ServiceRole"))]
    assert _grants_under_vpc_condition(role, "ec2:CreateNetworkInterfacePermission"), (
        f"{rel}:{logical_id}'s service role cannot create the build's network "
        "interface in the VPC"
    )
    if rel != PARENT:
        _assert_parent_passes_the_vpc(rel)


def _assert_parent_passes_the_vpc(rel: str) -> None:
    parent = gate_premises.load_template(PARENT)["Resources"]
    stacks = [
        logical_id
        for logical_id, source in gate_premises.nested_stack_sources().items()
        if source == rel
    ]
    assert stacks, f"the parent deploys no stack from {rel}"
    for logical_id in stacks:
        passed = parent[logical_id]["Properties"].get("Parameters") or {}
        for name, value in _PASSED_IN_VPC.items():
            passed_value = passed.get(name)
            branches = (
                passed_value.get("Fn::If") if isinstance(passed_value, dict) else None
            )
            assert (
                isinstance(branches, list)
                and len(branches) == 3
                and branches[0] == "DeployInVPC"
                and branches[1] == value
            ), (
                f"{logical_id} is passed {name}={passed_value!r}; with DeployInVPC on "
                f"the parent must pass {json.dumps(value)}, so the stack is in the VPC"
            )


def test_the_dmn_engine_function_runs_in_the_vpc() -> None:
    resources = gate_premises.load_template(ENGINE_TEMPLATE)["Resources"]
    function = resources["DmnEngineFunction"]
    properties = function["Properties"]

    assert properties.get("VpcConfig") == _FUNCTION_VPC, (
        "DmnEngineFunction receives the values a routing table reads, so with "
        f"DeployInVPC on it must run in the VPC: {json.dumps(_FUNCTION_VPC)}"
    )
    role = resources[_role_id(properties["Role"])]
    assert _grants_under_vpc_condition(role, "ec2:CreateNetworkInterface"), (
        "DmnEngineFunction's role cannot create its network interfaces in the VPC"
    )


def test_the_engine_version_is_republished_when_the_vpc_changes() -> None:
    """The ``live`` alias invokes a published version, which keeps its network."""
    version = gate_premises.load_template(ENGINE_TEMPLATE)["Resources"][
        "DmnEngineFunctionVersion"
    ]
    description = version["Properties"]["Description"]
    assert isinstance(description, dict) and "Fn::If" in description, description
    condition, in_vpc, outside = description["Fn::If"]
    assert condition == "DeployInVPC"
    in_vpc_text = json.dumps(in_vpc)
    assert "${VpcId}" in in_vpc_text and "${LambdaSecurityGroupId}" in in_vpc_text, (
        "the version's description does not name the VPC, so turning DeployInVPC on "
        "leaves the live alias on a version outside it"
    )
    assert "VpcId" not in json.dumps(outside)


@pytest.mark.parametrize(
    "setting", ["DmnEngineBuildHash", "EnableXRayTracing", "LambdaArchitecture"]
)
def test_the_engine_version_is_republished_when_its_other_settings_change(setting):
    """A published version also keeps its code, tracing mode and architecture, so the
    description names each in both branches: without it, changing the setting leaves
    the ``live`` alias on a version published with the old one."""
    version = gate_premises.load_template(ENGINE_TEMPLATE)["Resources"][
        "DmnEngineFunctionVersion"
    ]
    _, in_vpc, outside = version["Properties"]["Description"]["Fn::If"]
    for branch in (in_vpc, outside):
        assert f"${{{setting}}}" in json.dumps(branch), (
            f"the version's description does not name {setting}"
        )
