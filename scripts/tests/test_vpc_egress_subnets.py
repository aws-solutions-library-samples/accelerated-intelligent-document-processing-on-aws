# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The ``EgressSubnetIds`` option, held to ``scripts/vpc_endpoint_inventory.yaml``.

With ``DeployInVPC=true`` and ``EgressSubnetIds`` set, the resources that must reach a
public endpoint (the ``needs_egress`` entries of the inventory, resolved to functions
and CodeBuild projects by ``scripts/vpc_egress.py``) attach to the egress subnets and
every other resource keeps ``PrivateSubnetIds``. With it empty, the templates render
the same resources with the same properties as before the option existed.

What is asserted, per deployed template (the parent and every nested stack it
declares):

* every resource the inventory resolves to, wherever it is placed in the VPC, takes
  ``!Ref EgressSubnetIds`` in every branch of its ``VpcConfig`` subnets that
  ``DeployInVPC`` and ``UseEgressSubnets`` both being true leave open (the option
  has no effect without ``DeployInVPC``, so a ``UsePrivateApi``-only branch is not
  read), and its template declares the parameter and the
  condition (so a function moved into the VPC later, as issue 2572 does, fails here
  until it is wired, and a nested stack that gains one fails until it is threaded);
* no other resource references the option at all;
* resolving every ``Fn::If`` on ``UseEgressSubnets`` to its false branch leaves no
  trace of the option in ``Resources`` or ``Outputs``, and the condition is false
  whenever the parameter is empty;
* a function granted any ``cognito-idp`` action is one the inventory resolves to, a
  check independent of the inventory's own code scan.

What it does not see: the inventory's ``used_by`` lists are only as complete as the
scan in ``test_vpc_endpoint_inventory.py`` and the hand-searched indirect callers it
names. A function reaching a needs-egress service through shared library code is
attached only when the inventory names that function.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "scripts"))
import vpc_egress  # noqa: E402
import vpc_endpoint_inventory as inventory  # noqa: E402

NO_VALUE = "<NoValue>"
EGRESS_REF = {"Ref": vpc_egress.PARAMETER}
EGRESS_SG_REF = {"Ref": vpc_egress.SG_PARAMETER}
SG_CONDITION = {
    "Fn::And": [
        {"Condition": vpc_egress.CONDITION},
        {"Fn::Not": [{"Fn::Equals": [EGRESS_SG_REF, ""]}]},
    ]
}
OPTION_NAMES = (
    vpc_egress.PARAMETER,
    vpc_egress.CONDITION,
    vpc_egress.SG_PARAMETER,
    vpc_egress.SG_CONDITION,
)
OPTION_CONDITION = {
    "Fn::And": [
        {"Condition": "DeployInVPC"},
        {
            "Fn::Not": [
                {
                    "Fn::Equals": [
                        {"Fn::Join": ["", {"Ref": vpc_egress.PARAMETER}]},
                        "",
                    ]
                }
            ]
        },
    ]
}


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


def _subnet_values(res: vpc_egress.Resource, assignment: dict[str, bool]) -> list[Any]:
    key = vpc_egress.SUBNET_KEYS[res.type]
    values = []
    for config in _branches(res.properties.get("VpcConfig", NO_VALUE), assignment):
        if isinstance(config, dict) and key in config:
            values += _branches(config[key], assignment)
    return values


def _group_values(res: vpc_egress.Resource, assignment: dict[str, bool]) -> list[Any]:
    """Every security group the resource's ``VpcConfig`` can name under ``assignment``."""
    values = []
    for config in _branches(res.properties.get("VpcConfig", NO_VALUE), assignment):
        if isinstance(config, dict):
            for group in config.get("SecurityGroupIds") or []:
                values += _branches(group, assignment)
    return values


def _mentions_option(node: Any) -> bool:
    text = json.dumps(node, default=str)
    return any(name in text for name in OPTION_NAMES)


def _resolve_option_off(node: Any) -> Any:
    """``node`` with every ``Fn::If`` on the option taken as false, NoValue dropped."""
    if isinstance(node, dict):
        if set(node) == {"Fn::If"} and node["Fn::If"][0] in (
            vpc_egress.CONDITION,
            vpc_egress.SG_CONDITION,
        ):
            return _resolve_option_off(node["Fn::If"][2])
        out = {}
        for k, v in node.items():
            r = _resolve_option_off(v)
            if r != {"Ref": "AWS::NoValue"}:
                out[k] = r
        return out
    if isinstance(node, list):
        return [_resolve_option_off(v) for v in node]
    return node


@pytest.fixture(scope="module")
def all_resources() -> list[vpc_egress.Resource]:
    return vpc_egress.resources()


@pytest.fixture(scope="module")
def attached(all_resources) -> dict[str, vpc_egress.Attachment]:
    return {
        a.resource.ref: a
        for a in vpc_egress.attachments(inventory.load(), all_resources)
    }


def test_the_inventory_resolves_to_deployed_resources(all_resources) -> None:
    problems = vpc_egress.check(inventory.load(), all_resources)
    assert not problems, "\n".join(problems)


def test_the_resolution_is_not_vacuous(all_resources, attached) -> None:
    templates = vpc_egress.deployed_templates()
    assert len(templates) >= 6, templates
    assert {r.template for r in all_resources} >= {
        "template.yaml",
        "patterns/unified/template.yaml",
        "nested/api-resolvers/template.yaml",
    }
    # Acceptance criterion 2 of issue 2574 is review notifications, sent by the
    # workflow tracker through Cognito.
    assert "template.yaml#WorkflowTracker" in attached
    in_vpc = [a for a in attached.values() if "VpcConfig" in a.resource.properties]
    assert len(in_vpc) >= 5, sorted(attached)
    # Every needs-egress entry naming a function or project resolves to one.
    for e in inventory.needs_egress_entries():
        if any(vpc_egress.FUNCTION_DIR.match(i) or "#" in i for i in e.used_by):
            assert any(e.name in a.services for a in attached.values()), e.name


def test_resources_that_need_egress_use_the_egress_subnets(
    all_resources, attached
) -> None:
    problems = []
    for res in all_resources:
        if res.ref not in attached:
            continue
        doc = vpc_egress.load_template(res.template)
        conditions = doc.get("Conditions") or {}
        in_vpc = [
            v for v in _subnet_values(res, {"DeployInVPC": True}) if v is not NO_VALUE
        ]
        if not in_vpc:
            continue  # outside the VPC, so it reaches public endpoints directly
        params = doc.get("Parameters") or {}
        if (
            conditions.get(vpc_egress.CONDITION) != OPTION_CONDITION
            or conditions.get(vpc_egress.SG_CONDITION) != SG_CONDITION
            or vpc_egress.PARAMETER not in params
            or vpc_egress.SG_PARAMETER not in params
        ):
            problems.append(
                f"{res.ref}: placed in the VPC and needs "
                f"{', '.join(attached[res.ref].services)}, but {res.template} does not "
                f"declare the {vpc_egress.PARAMETER} and {vpc_egress.SG_PARAMETER} "
                f"parameters and the {vpc_egress.CONDITION} and "
                f"{vpc_egress.SG_CONDITION} conditions (thread them from the parent)"
            )
            continue
        on = _subnet_values(res, {"DeployInVPC": True, vpc_egress.CONDITION: True})
        wrong = [v for v in on if v is not NO_VALUE and v != EGRESS_REF]
        if wrong:
            problems.append(
                f"{res.ref}: needs {', '.join(attached[res.ref].services)}, but with "
                f"{vpc_egress.CONDITION} its VpcConfig subnets can be {wrong}; "
                f"use !If [{vpc_egress.CONDITION}, !Ref {vpc_egress.PARAMETER}, <current>]"
            )
        groups = _group_values(
            res,
            {
                "DeployInVPC": True,
                vpc_egress.CONDITION: True,
                vpc_egress.SG_CONDITION: True,
            },
        )
        if not groups or any(g != EGRESS_SG_REF for g in groups):
            problems.append(
                f"{res.ref}: with {vpc_egress.SG_CONDITION} its VpcConfig security "
                f"groups can be {groups}; use !If [{vpc_egress.SG_CONDITION}, "
                f"!Ref {vpc_egress.SG_PARAMETER}, <current>]"
            )
    assert not problems, "\n".join(problems)


def test_resources_that_do_not_need_egress_never_use_the_option(
    all_resources, attached
) -> None:
    offenders = sorted(
        res.ref
        for res in all_resources
        if res.ref not in attached and _mentions_option(res.properties)
    )
    assert not offenders, (
        f"these resources reference {vpc_egress.PARAMETER} but no needs_egress entry of "
        "scripts/vpc_endpoint_inventory.yaml names them, so they would leave the "
        "no-egress subnets for no recorded reason. Add the reason to the inventory, "
        "or keep them on PrivateSubnetIds:\n  " + "\n  ".join(offenders)
    )


def test_the_option_unset_changes_no_resource() -> None:
    """Acceptance criterion 3: an empty parameter renders what was there before."""
    for template in vpc_egress.deployed_templates():
        doc = vpc_egress.load_template(template)
        declared = vpc_egress.PARAMETER in (doc.get("Parameters") or {})
        if declared:
            param = doc["Parameters"][vpc_egress.PARAMETER]
            assert param.get("Type") == "CommaDelimitedList", template
            assert param.get("Default") == "", template
            assert (doc.get("Conditions") or {}).get(
                vpc_egress.CONDITION
            ) == OPTION_CONDITION, template
            sg_param = (doc.get("Parameters") or {}).get(vpc_egress.SG_PARAMETER) or {}
            assert sg_param.get("Type") == "String", template
            assert sg_param.get("Default") == "", template
            # The group condition implies the subnet condition, so an empty
            # EgressSubnetIds turns both off whatever the group parameter holds.
            assert (doc.get("Conditions") or {}).get(
                vpc_egress.SG_CONDITION
            ) == SG_CONDITION, template
        for section in ("Resources", "Outputs"):
            off = _resolve_option_off(doc.get(section) or {})
            assert not _mentions_option(off), (
                f"{template} {section}: with {vpc_egress.CONDITION} false the option "
                "still shows up, so an empty EgressSubnetIds would change what is "
                "deployed. Reference it only inside "
                f"!If [{vpc_egress.CONDITION}, <egress value>, <current value>]"
            )
        if not declared:
            assert not _mentions_option(doc.get("Resources") or {}), template


def test_the_egress_group_is_refused_without_deploy_in_vpc() -> None:
    """The rule that keeps EgressSecurityGroupId from being set on a non-VPC stack."""
    rules = vpc_egress.load_template(vpc_egress.PARENT_TEMPLATE).get("Rules") or {}
    rule = rules.get("EgressSecurityGroupRequiresVPC") or {}
    assert rule.get("RuleCondition") == {
        "Fn::Not": [{"Fn::Equals": [EGRESS_SG_REF, ""]}]
    }, rule
    asserts = [a.get("Assert") for a in rule.get("Assertions") or []]
    assert {"Fn::Equals": [{"Ref": "DeployInVPC"}, "true"]} in asserts, rule


def test_nested_stacks_holding_egress_resources_receive_the_option(attached) -> None:
    parent = vpc_egress.load_template(vpc_egress.PARENT_TEMPLATE)["Resources"]
    expected = {
        "Fn::If": [
            vpc_egress.CONDITION,
            {"Fn::Join": [",", EGRESS_REF]},
            {"Ref": "AWS::NoValue"},
        ]
    }
    expected_sg = {
        "Fn::If": [vpc_egress.SG_CONDITION, EGRESS_SG_REF, {"Ref": "AWS::NoValue"}]
    }
    for logical_id, template in vpc_egress.nested_templates().items():
        params = vpc_egress.load_template(template).get("Parameters") or {}
        passed = (parent[logical_id].get("Properties") or {}).get("Parameters") or {}
        for name, value in (
            (vpc_egress.PARAMETER, expected),
            (vpc_egress.SG_PARAMETER, expected_sg),
        ):
            if name in params:
                assert passed.get(name) == value, (
                    f"{logical_id} ({template}) declares {name}; the parent must "
                    f"pass it as {value}"
                )
            else:
                assert name not in passed, (logical_id, name)


def _actions(node: Any, out: set[str]) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "Action":
                out.update(
                    a for a in (v if isinstance(v, list) else [v]) if isinstance(a, str)
                )
            else:
                _actions(v, out)
    elif isinstance(node, list):
        for v in node:
            _actions(v, out)


def _granted_actions(res: vpc_egress.Resource) -> set[str]:
    """Every IAM action a function is granted, by any of the four routes the
    templates use: inline ``Policies``, a managed policy named in ``Policies``, its
    ``Role``'s own policies, and a standalone ``AWS::IAM::Policy`` or
    ``AWS::IAM::ManagedPolicy`` attached to that role through ``Roles``."""
    resources = vpc_egress.load_template(res.template).get("Resources") or {}
    actions: set[str] = set()
    policies = res.properties.get("Policies")
    _actions(policies, actions)
    for item in policies if isinstance(policies, list) else []:
        if isinstance(item, dict) and set(item) == {"Ref"}:
            body = resources.get(item["Ref"])
            if isinstance(body, dict):
                _actions(body.get("Properties"), actions)
    # SAM names the role it generates <LogicalId>Role.
    roles = {f"{res.logical_id}Role"}
    role = res.properties.get("Role")
    if isinstance(role, dict):
        target = role.get("Fn::GetAtt") or role.get("Ref")
        name = target[0] if isinstance(target, list) else target
        if isinstance(name, str):
            roles.add(name)
            body = resources.get(name)
            if isinstance(body, dict):
                _actions(body.get("Properties"), actions)
    for body in resources.values():
        if not isinstance(body, dict) or body.get("Type") not in (
            "AWS::IAM::Policy",
            "AWS::IAM::ManagedPolicy",
        ):
            continue
        attached_to = (body.get("Properties") or {}).get("Roles") or []
        if any(
            isinstance(r, dict) and r.get("Ref") in roles
            for r in (attached_to if isinstance(attached_to, list) else [])
        ):
            _actions(body.get("Properties"), actions)
    return actions


def test_every_function_granted_cognito_idp_is_attached(
    all_resources, attached
) -> None:
    """IAM grants as a second source, independent of the inventory's code scan."""
    missing = []
    granted = 0
    for res in all_resources:
        if res.type not in vpc_egress.FUNCTION_TYPES:
            continue
        actions = _granted_actions(res)
        if any(a.lower().startswith("cognito-idp:") for a in actions):
            granted += 1
            if (
                res.ref not in attached
                or "cognito-idp" not in attached[res.ref].services
            ):
                missing.append(res.ref)
    assert granted >= 5, "found almost no cognito-idp grants; the policy walk is broken"
    assert not missing, (
        "these functions are granted cognito-idp actions but the inventory's "
        "cognito-idp entry does not name them, so EgressSubnetIds would leave them on "
        "the no-egress subnets:\n  " + "\n  ".join(sorted(missing))
    )


# The evaluator on synthetic input, so a broken evaluator cannot read as a clean tree.


def test_the_evaluators_see_both_branches_and_the_false_branch() -> None:
    node = {"Fn::If": ["X", {"Fn::If": ["Y", "a", "b"]}, {"Ref": "AWS::NoValue"}]}
    assert _branches(node, {}) == ["a", "b", NO_VALUE]
    assert _branches(node, {"X": True, "Y": False}) == ["b"]
    wrapped = {
        "P": {
            "Fn::If": [vpc_egress.CONDITION, EGRESS_REF, {"Ref": "PrivateSubnetIds"}]
        },
        "Q": {"Fn::If": [vpc_egress.CONDITION, "x", {"Ref": "AWS::NoValue"}]},
    }
    assert _resolve_option_off(wrapped) == {"P": {"Ref": "PrivateSubnetIds"}}
    assert _mentions_option({"P": EGRESS_REF})


# --------------------------------------------------------------------------- #
# How a resource's code is named, for the shapes the deployed templates no longer
# use but a template may still carry (a zip function, an image named by tag).
# --------------------------------------------------------------------------- #


def test_a_zip_functions_code_uri_is_a_code_unit():
    units = vpc_egress._code_units(
        "nested/example/template.yaml", "Fn", {"CodeUri": "src/handler/"}
    )
    assert units == ["nested/example/template.yaml#Fn", "nested/example/src/handler"]


def test_an_image_function_is_named_by_its_idp_image_source():
    units = vpc_egress._code_units(
        "template.yaml",
        "Fn",
        {"PackageType": "Image"},
        {"IdpImage": {"source": "src/lambda/get_domain/", "recipe": "python"}},
    )
    assert units == ["template.yaml#Fn", "src/lambda/get_domain"]


def test_an_image_tag_names_the_source_directory_it_is_built_from():
    image = {"Fn::Sub": "${ECRRepository.RepositoryUri}:classification-function-${V}"}
    units = vpc_egress._code_units(
        "patterns/unified/template.yaml", "Fn", {"ImageUri": image}
    )
    assert "patterns/unified/src/classification_function" in units


def test_an_image_tag_with_no_source_directory_adds_no_unit():
    image = "${ECRRepository.RepositoryUri}:no-such-image-${V}"
    units = vpc_egress._code_units(
        "patterns/unified/template.yaml", "Fn", {"ImageUri": image}
    )
    assert units == ["patterns/unified/template.yaml#Fn"]


def test_a_short_form_tag_on_a_mapping_is_read_as_its_function():
    doc = vpc_egress.yaml.load(
        "x: !Transform {Name: AWS::Include}", Loader=vpc_egress._CfnLoader
    )
    assert doc == {"x": {"Fn::Transform": {"Name": "AWS::Include"}}}


class _Entry:
    def __init__(self, used_by):
        self.name = "example"
        self.used_by = tuple(used_by)
        self.needs_egress = "a public endpoint"


def test_check_names_an_item_that_resolves_to_no_resource():
    problems = vpc_egress.check(
        [_Entry(["template.yaml#NoSuchResource", "src/lambda/no_such_function"])],
        all_resources=[],
    )
    assert problems == [
        "example: template.yaml#NoSuchResource is not a resource of a deployed "
        "template",
        "example: src/lambda/no_such_function is a function directory no deployed "
        "template deploys; remove it from used_by, or deploy it",
    ]
