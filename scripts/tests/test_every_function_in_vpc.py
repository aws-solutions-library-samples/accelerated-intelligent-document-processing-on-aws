# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every Lambda function attaches to the VPC when ``DeployInVPC=true`` (issue 2572).

The deployed templates are the parent ``template.yaml`` and every nested stack it
declares (``scripts/vpc_egress.py`` finds them from the parent's ``TemplateURL``s).
The feature-platform extensions under ``feature-platform/<name>/`` other than
``main-stack-extensions`` are separate stacks a user installs next to the solution;
they take no ``DeployInVPC`` parameter, so they are outside this test.

What is asserted, for every ``AWS::Serverless::Function`` and ``AWS::Lambda::Function``
in those templates:

* with ``DeployInVPC`` true, every branch of its ``VpcConfig`` names subnets and a
  security group, whatever the other conditions are, and its template has a
  ``DeployInVPC`` condition;
* with ``DeployInVPC`` false (and the conditions that cannot hold without it also
  false), its ``VpcConfig`` resolves to nothing, an explicit role it uses carries no
  network-interface grant, and the nested-stack parameters the parent passes for VPC
  placement resolve to absent or empty: acceptance criterion 3 of the issue;
* a function with an explicit ``Role`` gets the network-interface permissions with
  ``DeployInVPC`` true. A function with no ``Role`` gets them from SAM, which adds
  ``AWSLambdaVPCAccessExecutionRole`` to the role it generates whenever
  ``VpcConfig`` is present, also when that ``VpcConfig`` resolves to nothing;
* no function keeps a cfn_nag ``W89`` or checkov ``CKV_AWS_117`` suppression, whose
  only reason was that the function had no ``VpcConfig``;
* every nested stack holding functions receives non-empty subnets and a security
  group from the parent whenever ``DeployInVPC`` is true.

There are no exceptions: no function is allowed to stay outside the VPC. A function
that genuinely cannot attach needs a named, registered exception list (see
``scripts/tests/gate_exemptions.json``) with one reason per function.

Placement on the egress subnets is ``test_vpc_egress_subnets.py``'s job. The
functions the Terraform translator adds, which no template declares (the
custom-resource bridge), are covered on the generated module by
``terraform/translator/tests/test_image_module.py``.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "scripts"))
import vpc_egress  # noqa: E402

NO_VALUE = "<NoValue>"
VPC_CONDITION = "DeployInVPC"
VPC_ACCESS_POLICY = "service-role/AWSLambdaVPCAccessExecutionRole"
ENI_ACTIONS = {
    "ec2:CreateNetworkInterface",
    "ec2:DescribeNetworkInterfaces",
    "ec2:DeleteNetworkInterface",
}
#: Parameters the parent passes to a nested stack for VPC placement.
PLACEMENT_PARAMETERS = (
    "VpcId",
    "PrivateSubnetIds",
    "LambdaSubnetIds",
    "LambdaSecurityGroupId",
    vpc_egress.PARAMETER,
    vpc_egress.SG_PARAMETER,
)


def _branches(node: Any, assignment: dict[str, bool]) -> list[Any]:
    """Every value ``node`` can take, choosing ``Fn::If`` by ``assignment`` when set."""
    if isinstance(node, dict) and set(node) == {"Fn::If"}:
        cond, yes, no = node["Fn::If"]
        if cond in assignment:
            return _branches(yes if assignment[cond] else no, assignment)
        return _branches(yes, assignment) + _branches(no, assignment)
    if node == {"Ref": "AWS::NoValue"}:
        return [NO_VALUE]
    return [node]


def _resolve(node: Any, assignment: dict[str, bool]) -> Any:
    """``node`` with every ``Fn::If`` on an assigned condition resolved, NoValue dropped."""
    if isinstance(node, dict):
        if set(node) == {"Fn::If"} and node["Fn::If"][0] in assignment:
            cond, yes, no = node["Fn::If"]
            return _resolve(yes if assignment[cond] else no, assignment)
        out = {}
        for k, v in node.items():
            r = _resolve(v, assignment)
            if r != {"Ref": "AWS::NoValue"}:
                out[k] = r
        return out
    if isinstance(node, list):
        return [
            r
            for r in (_resolve(v, assignment) for v in node)
            if r != {"Ref": "AWS::NoValue"}
        ]
    return node


def _functions(template: str) -> dict[str, dict[str, Any]]:
    resources = vpc_egress.load_template(template).get("Resources") or {}
    return {
        lid: r
        for lid, r in resources.items()
        if isinstance(r, dict) and r.get("Type") in vpc_egress.FUNCTION_TYPES
    }


def _implied_off(doc: dict[str, Any], seed: dict[str, bool]) -> dict[str, bool]:
    """``seed`` plus every condition of ``doc`` that cannot hold while ``seed`` holds.

    A condition is implied false when it is an ``Fn::And`` naming a false condition,
    or, through the template's ``Rules``, when it is the ``RuleCondition`` of a rule
    asserting ``DeployInVPC == "true"`` (``PrivateApiRequiresVPC``), or when it is
    ``Fn::Equals [!Ref <parameter>, "true"]`` for a parameter in ``seed`` (a nested
    stack's flag the parent passes as ``"false"``).
    """
    conditions = doc.get("Conditions") or {}
    off = dict(seed)
    requires_vpc = [
        rule.get("RuleCondition")
        for rule in (doc.get("Rules") or {}).values()
        if {"Fn::Equals": [{"Ref": VPC_CONDITION}, "true"]}
        in [a.get("Assert") for a in rule.get("Assertions") or []]
    ]
    changed = True
    while changed:
        changed = False
        for name, body in conditions.items():
            if name in off:
                continue
            implied = (
                body in requires_vpc
                or (
                    isinstance(body, dict)
                    and "Fn::And" in body
                    and any(
                        isinstance(c, dict) and off.get(c.get("Condition")) is False
                        for c in body["Fn::And"]
                    )
                )
                or (
                    isinstance(body, dict)
                    and isinstance(body.get("Fn::Equals"), list)
                    and len(body["Fn::Equals"]) == 2
                    and body["Fn::Equals"][1] == "true"
                    and isinstance(body["Fn::Equals"][0], dict)
                    and off.get(f"param:{body['Fn::Equals'][0].get('Ref')}") is False
                )
            )
            if implied:
                off[name] = False
                changed = True
    return off


def _off_assignments() -> dict[str, dict[str, bool]]:
    """Per template, the conditions that are false with ``DeployInVPC=false``."""
    parent_doc = vpc_egress.load_template(vpc_egress.PARENT_TEMPLATE)
    parent_off = _implied_off(parent_doc, {VPC_CONDITION: False})
    out = {vpc_egress.PARENT_TEMPLATE: parent_off}
    resources = parent_doc["Resources"]
    for logical_id, template in vpc_egress.nested_templates().items():
        passed = (resources[logical_id].get("Properties") or {}).get("Parameters") or {}
        seed: dict[str, bool] = {VPC_CONDITION: False}
        for name, value in passed.items():
            resolved = _resolve({"v": value}, parent_off).get("v")
            if resolved == "false":
                seed[f"param:{name}"] = False
        out[template] = _implied_off(vpc_egress.load_template(template), seed)
    return out


ALL_FUNCTIONS = [
    (template, lid)
    for template in vpc_egress.deployed_templates()
    for lid in _functions(template)
]


def test_the_function_universe_is_not_vacuous() -> None:
    templates = {t for t, _ in ALL_FUNCTIONS}
    assert templates == set(vpc_egress.deployed_templates()), (
        "every deployed template holds functions; one holding none means the "
        "template discovery or the resource walk broke",
        sorted(set(vpc_egress.deployed_templates()) - templates),
    )
    assert len(ALL_FUNCTIONS) >= 100, len(ALL_FUNCTIONS)


@pytest.mark.parametrize("template,logical_id", ALL_FUNCTIONS, ids=lambda v: str(v))
def test_function_attaches_with_deploy_in_vpc(template: str, logical_id: str) -> None:
    """Acceptance criteria 1 and 2: no function is added without a VpcConfig."""
    doc = vpc_egress.load_template(template)
    assert VPC_CONDITION in (doc.get("Conditions") or {}), (
        f"{template} has no {VPC_CONDITION} condition, so its functions cannot "
        "follow the parent's DeployInVPC"
    )
    props = _functions(template)[logical_id].get("Properties") or {}
    assert "VpcConfig" in props, (
        f"{template}#{logical_id} has no VpcConfig, so it stays outside the VPC with "
        "DeployInVPC=true. Add VpcConfig: !If [DeployInVPC, {SubnetIds, "
        "SecurityGroupIds}, !Ref AWS::NoValue]"
    )
    configs = _branches(props["VpcConfig"], {VPC_CONDITION: True})
    for config in configs:
        assert isinstance(config, dict), (
            f"{template}#{logical_id}: with DeployInVPC true a branch of its VpcConfig "
            f"is {config}"
        )
        subnets = _branches(config.get("SubnetIds", NO_VALUE), {VPC_CONDITION: True})
        groups = config.get("SecurityGroupIds")
        assert subnets and NO_VALUE not in subnets, (template, logical_id, config)
        assert isinstance(groups, list) and groups, (template, logical_id, config)
        group_values = [v for g in groups for v in _branches(g, {VPC_CONDITION: True})]
        assert group_values and NO_VALUE not in group_values, (
            f"{template}#{logical_id}: with DeployInVPC true a security group of its "
            f"VpcConfig can be absent: {config}"
        )


@pytest.mark.parametrize("template,logical_id", ALL_FUNCTIONS, ids=lambda v: str(v))
def test_function_has_no_vpc_config_without_deploy_in_vpc(
    template: str, logical_id: str
) -> None:
    """Acceptance criterion 3, per function."""
    off = _off_assignments()[template]
    resource = _functions(template)[logical_id]
    if off.get(resource.get("Condition") or "") is False:
        return  # not deployed at all with DeployInVPC=false
    props = _resolve(resource.get("Properties") or {}, off)
    assert "VpcConfig" not in props, (
        f"{template}#{logical_id}: with DeployInVPC=false its VpcConfig resolves to "
        f"{props['VpcConfig']}, so a stack outside a VPC would change"
    )


def _role_name(props: dict[str, Any]) -> str | None:
    role = props.get("Role")
    if isinstance(role, dict):
        target = role.get("Fn::GetAtt") or role.get("Ref")
        name = target[0] if isinstance(target, list) else target
        return name if isinstance(name, str) else None
    return None


def _grants_eni(role_props: Any) -> bool:
    text = json.dumps(role_props, default=str)
    if VPC_ACCESS_POLICY in text:
        return True
    return all(action in text for action in ENI_ACTIONS)


EXPLICIT_ROLES = [
    (template, lid)
    for template, lid in ALL_FUNCTIONS
    if _role_name(_functions(template)[lid].get("Properties") or {})
]


def test_explicit_roles_are_found() -> None:
    assert len(EXPLICIT_ROLES) >= 10, EXPLICIT_ROLES


@pytest.mark.parametrize("template,logical_id", EXPLICIT_ROLES, ids=lambda v: str(v))
def test_explicit_role_grants_network_interfaces_only_in_the_vpc(
    template: str, logical_id: str
) -> None:
    resources = vpc_egress.load_template(template)["Resources"]
    name = _role_name(_functions(template)[logical_id]["Properties"])
    role = resources.get(name or "")
    assert isinstance(role, dict) and role.get("Type") == "AWS::IAM::Role", (
        f"{template}#{logical_id}: role {name} is not an AWS::IAM::Role of this template"
    )
    on = _resolve(role.get("Properties") or {}, {VPC_CONDITION: True})
    assert _grants_eni(on), (
        f"{template}#{logical_id}: with DeployInVPC=true its role {name} has neither "
        f"{VPC_ACCESS_POLICY} nor the {sorted(ENI_ACTIONS)} actions, so Lambda cannot "
        "create its network interfaces. Add to ManagedPolicyArns: !If [DeployInVPC, "
        '!Sub "arn:${AWS::Partition}:iam::aws:policy/'
        f'{VPC_ACCESS_POLICY}", !Ref AWS::NoValue]'
    )
    off = _resolve(role.get("Properties") or {}, _off_assignments()[template])
    assert not _grants_eni(off), (
        f"{template}#{logical_id}: its role {name} grants network-interface access "
        "with DeployInVPC=false; put the grant under !If [DeployInVPC, ...]"
    )


def _resource_text(template: str, logical_id: str) -> str:
    lines = (_REPO / template).read_text(encoding="utf-8").splitlines()
    start = lines.index(f"  {logical_id}:")
    end = next(
        (
            i
            for i in range(start + 1, len(lines))
            if re.match(r"^ {0,2}[^ #\n]", lines[i])
        ),
        len(lines),
    )
    return "\n".join(lines[start:end])


@pytest.mark.parametrize("template,logical_id", ALL_FUNCTIONS, ids=lambda v: str(v))
def test_no_function_keeps_a_no_vpc_suppression(template: str, logical_id: str) -> None:
    metadata = _functions(template)[logical_id].get("Metadata") or {}
    rules = ((metadata.get("cfn_nag") or {}).get("rules_to_suppress")) or []
    assert "W89" not in [r.get("id") for r in rules if isinstance(r, dict)], (
        f"{template}#{logical_id} suppresses cfn_nag W89 (function not in a VPC), "
        "but it has a VpcConfig; remove the suppression"
    )
    assert "checkov:skip=CKV_AWS_117" not in _resource_text(template, logical_id), (
        f"{template}#{logical_id} skips checkov CKV_AWS_117 (function not in a VPC), "
        "but it has a VpcConfig; remove the skip"
    )


NESTED = sorted(vpc_egress.nested_templates().items())


def _vpc_refs(template: str) -> set[str]:
    """Parameters the template's function VpcConfigs name with DeployInVPC true,
    other than the egress ones (an unreachable fallback branch is not read)."""
    params = set((vpc_egress.load_template(template).get("Parameters") or {}))
    refs: set[str] = set()
    for res in _functions(template).values():
        config = (res.get("Properties") or {}).get("VpcConfig")
        text = json.dumps(_branches(config, {VPC_CONDITION: True}))
        refs.update(re.findall(r'"Ref": "([A-Za-z0-9]+)"', text))
    return (refs & params) - {vpc_egress.PARAMETER, vpc_egress.SG_PARAMETER}


@pytest.mark.parametrize("logical_id,template", NESTED, ids=lambda v: str(v))
def test_nested_stack_receives_the_vpc_placement(
    logical_id: str, template: str
) -> None:
    parent = vpc_egress.load_template(vpc_egress.PARENT_TEMPLATE)["Resources"]
    passed = (parent[logical_id].get("Properties") or {}).get("Parameters") or {}
    doc = vpc_egress.load_template(template)
    flag = doc["Conditions"][VPC_CONDITION]
    # Every nested DeployInVPC condition reads one parameter: !Not [!Equals [!Ref X, ""]]
    flag_param = flag["Fn::Not"][0]["Fn::Equals"][0]["Ref"]
    for name in sorted(_vpc_refs(template) | {flag_param}):
        assert name in passed, f"{logical_id} needs {name} from the parent"
        values = _branches(passed[name], {VPC_CONDITION: True})
        assert values and all(v not in ("", NO_VALUE) for v in values), (
            f"{logical_id}: with DeployInVPC=true the parent can pass {name} as "
            f"{values}, which leaves the nested functions outside the VPC"
        )
    off = _resolve(passed, _off_assignments()[vpc_egress.PARENT_TEMPLATE])
    for name in PLACEMENT_PARAMETERS:
        assert off.get(name, "") == "", (
            f"{logical_id}: with DeployInVPC=false the parent passes {name}={off[name]}"
        )


# The evaluators on synthetic input, so a broken evaluator cannot read as a clean tree.


def test_the_evaluators() -> None:
    node = {
        "Fn::If": [
            VPC_CONDITION,
            {"SubnetIds": {"Ref": "S"}, "SecurityGroupIds": [{"Ref": "G"}]},
            {"Fn::If": ["UsePrivateApi", {"SubnetIds": "x"}, {"Ref": "AWS::NoValue"}]},
        ]
    }
    assert _branches(node, {VPC_CONDITION: True}) == [
        {"SubnetIds": {"Ref": "S"}, "SecurityGroupIds": [{"Ref": "G"}]}
    ]
    assert (
        _resolve({"VpcConfig": node}, {VPC_CONDITION: False, "UsePrivateApi": False})
        == {}
    )
    doc = {
        "Conditions": {
            "A": {"Fn::And": [{"Condition": VPC_CONDITION}, {"Fn::Equals": [1, 1]}]},
            "B": {"Fn::Equals": [{"Ref": "Vis"}, "PRIVATE"]},
            "C": {"Fn::Equals": [{"Ref": "Flag"}, "true"]},
            "D": {"Fn::Equals": [{"Ref": "Other"}, "x"]},
        },
        "Rules": {
            "R": {
                "RuleCondition": {"Fn::Equals": [{"Ref": "Vis"}, "PRIVATE"]},
                "Assertions": [
                    {"Assert": {"Fn::Equals": [{"Ref": VPC_CONDITION}, "true"]}}
                ],
            }
        },
    }
    off = _implied_off(doc, {VPC_CONDITION: False, "param:Flag": False})
    assert off == {
        VPC_CONDITION: False,
        "param:Flag": False,
        "A": False,
        "B": False,
        "C": False,
    }
    assert _grants_eni(
        {"ManagedPolicyArns": [f"arn:aws:iam::aws:policy/{VPC_ACCESS_POLICY}"]}
    )
    assert not _grants_eni({"ManagedPolicyArns": []})
