# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every Lambda security group reference in ``template.yaml`` selects one group.

A stack has one Lambda security group: the deployer's ``LambdaSecurityGroupId``
when ``DeployInVPC=true`` and it is set, otherwise (``ApiGatewayVisibility=PRIVATE``
only) the ``LambdaVpcSecurityGroup`` the stack creates. Before issue #2625 the
API resolver stack and ``CircuitBreakerManagerFunction`` were handed the
stack-created group unconditionally in PRIVATE mode, so they ran with its
``0.0.0.0/0`` egress although the deployer had supplied a narrower group.

What is asserted, by evaluating the parent template's conditions and ``Fn::If``
branches for each parameter combination rather than by reading the YAML:

* the reference sites are discovered by walking the template, and must equal the
  pinned set, so a new reference cannot be added without this file covering it;
* with a supplied group, ``LambdaVpcSecurityGroup`` is not created, every site
  resolves to ``LambdaSecurityGroupId``, the output returns it, and nothing the
  combination creates still names the dropped group;
* with no supplied group in PRIVATE mode, every site resolves to the
  stack-created group and the output returns its ``GroupId`` — the fallback the
  issue asks to keep;
* outside PRIVATE mode the group and the output are absent and no site names it;
* the template's ``Rules`` reject the fallback combination, which is why the
  documentation says a valid PRIVATE deployment always uses the supplied group.
"""

from __future__ import annotations

import copy

import gate_premises
import pytest

pytestmark = pytest.mark.unit

TEMPLATE = gate_premises.load_template("template.yaml")
GROUP = "LambdaVpcSecurityGroup"
SUPPLIED = {"Fn::Ref": "LambdaSecurityGroupId"}
CREATED_REF = {"Fn::Ref": GROUP}
CREATED_ATTR = f"{GROUP}.GroupId"
OUTPUT = "LambdaVpcSecurityGroupId"

#: Every place the stack-created group is named, keyed by (section, logical id).
#: The value is the property that carries the selection at that site.
SITES: dict[tuple[str, str], tuple[str, ...]] = {
    ("Resources", "PATTERNSTACK"): (
        "Properties",
        "Parameters",
        "LambdaSecurityGroupId",
    ),
    ("Resources", "APIRESOLVERSTACK"): (
        "Properties",
        "Parameters",
        "LambdaSecurityGroupId",
    ),
    ("Resources", "QueueSender"): ("Properties", "VpcConfig"),
    ("Resources", "QueueProcessor"): ("Properties", "VpcConfig"),
    ("Resources", "WorkflowTracker"): ("Properties", "VpcConfig"),
    ("Resources", "SaveReportingDataFunctionV2"): ("Properties", "VpcConfig"),
    ("Resources", "CircuitBreakerManagerFunction"): ("Properties", "VpcConfig"),
    ("Resources", "ReviewQueueSweeperFunction"): ("Properties", "VpcConfig"),
    ("Resources", "TestRunSweeperFunction"): ("Properties", "VpcConfig"),
    ("Resources", "AgentChatProcessorFunction"): ("Properties", "VpcConfig"),
    ("Resources", "AgentProcessorFunction"): ("Properties", "VpcConfig"),
    ("Resources", "DiscoveryProcessorFunction"): ("Properties", "VpcConfig"),
    ("Outputs", OUTPUT): ("Value",),
}

_NO_VALUE = object()

BASE = {
    "VpcId": "vpc-0123456789abcdef0",
    "PrivateSubnetIds": ["subnet-aaaaaaaa", "subnet-bbbbbbbb"],
    "LambdaSubnetIds": ["subnet-cccccccc", "subnet-dddddddd"],
    "ApiGatewayVpcEndpointId": "vpce-0123456789abcdef0",
    # CircuitBreakerManagerFunction exists only with the circuit breaker on.
    "CircuitBreakerEnabled": "true",
}

#: name -> (parameter overrides, expected selection or None for "no group")
COMBINATIONS = {
    "private-supplied": (
        {
            "ApiGatewayVisibility": "PRIVATE",
            "DeployInVPC": "true",
            "LambdaSecurityGroupId": "sg-0123456789abcdef0",
        },
        "supplied",
    ),
    # Rejected by the template's Rules (see test_rules_reject_the_fallback), so
    # reachable only with Rules bypassed; it is the branch the 9 VpcConfig
    # fallbacks and PATTERNSTACK have always carried, and the issue keeps it.
    "private-fallback": (
        {
            "ApiGatewayVisibility": "PRIVATE",
            "DeployInVPC": "false",
            "LambdaSecurityGroupId": "",
        },
        "created",
    ),
    "public-in-vpc": (
        {
            "ApiGatewayVisibility": "PUBLIC",
            "DeployInVPC": "true",
            "LambdaSecurityGroupId": "sg-0123456789abcdef0",
        },
        None,
    ),
    "public-no-vpc": (
        {
            "ApiGatewayVisibility": "PUBLIC",
            "DeployInVPC": "false",
            "LambdaSecurityGroupId": "",
        },
        None,
    ),
}


def _parameters(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {}
    for name, spec in TEMPLATE["Parameters"].items():
        default = spec.get("Default", "placeholder")
        if spec.get("Type") == "CommaDelimitedList":
            default = str(default).split(",")
        values[name] = default
    values.update(BASE)
    values.update(overrides)
    return values


class _Evaluator:
    def __init__(self, params: dict[str, object]) -> None:
        self.params = params
        self.cache: dict[str, bool] = {}

    def condition(self, name: str) -> bool:
        if name not in self.cache:
            self.cache[name] = bool(self.value(TEMPLATE["Conditions"][name]))
        return self.cache[name]

    def value(self, node: object) -> object:
        if isinstance(node, dict) and len(node) == 1:
            key, arg = next(iter(node.items()))
            if key in ("Ref", "Fn::Ref"):
                return self.params.get(arg, f"<ref {arg}>")
            if key == "Fn::Equals":
                left, right = (self.value(a) for a in arg)
                return str(left) == str(right)
            if key == "Fn::Not":
                return not self.value(arg[0])
            if key == "Fn::And":
                return all(self.value(a) for a in arg)
            if key == "Fn::Or":
                return any(self.value(a) for a in arg)
            if key == "Fn::Condition":
                return self.condition(arg)
            if key == "Fn::If":
                cond, yes, no = arg
                return self.value(yes if self.condition(cond) else no)
        if isinstance(node, list):
            return [self.value(i) for i in node]
        return node

    def resolve(self, node: object) -> object:
        """Select every ``Fn::If`` branch and drop ``AWS::NoValue``."""
        if isinstance(node, dict):
            if len(node) == 1 and "Fn::If" in node:
                cond, yes, no = node["Fn::If"]
                return self.resolve(yes if self.condition(cond) else no)
            if node in ({"Fn::Ref": "AWS::NoValue"}, {"Ref": "AWS::NoValue"}):
                return _NO_VALUE
            out = {}
            for key, val in node.items():
                resolved = self.resolve(val)
                if resolved is not _NO_VALUE:
                    out[key] = resolved
            return out
        if isinstance(node, list):
            return [r for r in (self.resolve(i) for i in node) if r is not _NO_VALUE]
        return node

    def exists(self, section: str, name: str) -> bool:
        body = TEMPLATE[section].get(name)
        if body is None:
            return False
        return "Condition" not in body or self.condition(body["Condition"])

    def rules_pass(self) -> bool:
        for rule in TEMPLATE.get("Rules", {}).values():
            if "RuleCondition" in rule and not self.value(rule["RuleCondition"]):
                continue
            if not all(self.value(a["Assert"]) for a in rule["Assertions"]):
                return False
        return True


def _names_group(node: object) -> bool:
    if isinstance(node, dict):
        if node == CREATED_REF or node.get("Fn::GetAtt") in (
            CREATED_ATTR,
            [GROUP, "GroupId"],
        ):
            return True
        return any(_names_group(v) for v in node.values())
    if isinstance(node, list):
        return any(_names_group(v) for v in node)
    return False


def _security_groups(site_value: object) -> list[object]:
    """The group(s) one resolved site selects; [] when it selects none."""
    if isinstance(site_value, dict) and "SecurityGroupIds" in site_value:
        return list(site_value["SecurityGroupIds"])
    if site_value in ("", _NO_VALUE, {}):
        return []
    return [site_value]


def _site_value(ev: _Evaluator, section: str, name: str) -> object:
    node: object = copy.deepcopy(TEMPLATE[section][name])
    for key in SITES[(section, name)]:
        node = ev.resolve(node)
        if not isinstance(node, dict) or key not in node:
            return _NO_VALUE
        node = node[key]
    return ev.resolve(node)


#: The upgrade neutraliser is ordered after every conditional resource, the created
#: group included, through ``OrderAfter`` (generated by
#: scripts/upgrade_neutraliser_targets.py). That names the group to order the update,
#: and selects nothing, so it is read apart from the selection sites.
NEUTRALISER = "UpgradeNeutraliser"


def _without_ordering(name: str, body: dict) -> dict:
    if name != NEUTRALISER:
        return body
    stripped = copy.deepcopy(body)
    stripped.get("Properties", {}).pop("OrderAfter", None)
    return stripped


def test_the_neutraliser_names_the_group_only_to_order_after_it():
    body = TEMPLATE["Resources"][NEUTRALISER]
    ordering = body["Properties"]["OrderAfter"]
    assert any(_names_group(entry) for entry in ordering)
    assert not _names_group(_without_ordering(NEUTRALISER, body))


def test_reference_sites_are_the_pinned_set():
    found = {
        (section, name)
        for section in ("Resources", "Outputs")
        for name, body in TEMPLATE[section].items()
        if name != GROUP and _names_group(_without_ordering(name, body))
    }
    assert found == set(SITES), (
        "The set of places naming LambdaVpcSecurityGroup changed. Every one must "
        "select the supplied LambdaSecurityGroupId first (condition "
        "UseSuppliedLambdaSecurityGroup); add the new site to SITES. "
        f"Unlisted: {sorted(found - set(SITES))}; gone: {sorted(set(SITES) - found)}"
    )


@pytest.mark.parametrize("combination", sorted(COMBINATIONS))
def test_group_is_created_only_without_a_supplied_group(combination):
    overrides, expected = COMBINATIONS[combination]
    ev = _Evaluator(_parameters(**overrides))
    assert ev.exists("Resources", GROUP) == (expected == "created"), combination


@pytest.mark.parametrize("combination", sorted(COMBINATIONS))
@pytest.mark.parametrize("site", sorted(SITES), ids=lambda s: s[1])
def test_every_site_selects_the_one_group(combination, site):
    overrides, expected = COMBINATIONS[combination]
    ev = _Evaluator(_parameters(**overrides))
    section, name = site
    if not ev.exists(section, name):
        assert expected is None or section == "Outputs", (
            f"{name} should exist in {combination}"
        )
        return
    groups = _security_groups(_site_value(ev, section, name))
    if expected is None:
        assert not any(_names_group(g) for g in groups), (name, groups)
        return
    if section == "Outputs":
        want = SUPPLIED if expected == "supplied" else {"Fn::GetAtt": CREATED_ATTR}
    else:
        want = SUPPLIED if expected == "supplied" else CREATED_REF
    assert groups == [want], f"{name} in {combination} selects {groups}"


@pytest.mark.parametrize("combination", sorted(COMBINATIONS))
def test_nothing_created_names_a_dropped_group(combination):
    overrides, _ = COMBINATIONS[combination]
    ev = _Evaluator(_parameters(**overrides))
    if ev.exists("Resources", GROUP):
        return
    dangling = [
        name
        for section in ("Resources", "Outputs")
        for name in TEMPLATE[section]
        if ev.exists(section, name)
        and _names_group(ev.resolve(copy.deepcopy(TEMPLATE[section][name])))
    ]
    assert dangling == [], f"{combination}: {dangling} name the absent {GROUP}"


def test_rules_reject_the_fallback_and_accept_the_supplied_path():
    supplied, _ = COMBINATIONS["private-supplied"]
    fallback, _ = COMBINATIONS["private-fallback"]
    assert _Evaluator(_parameters(**supplied)).rules_pass()
    assert not _Evaluator(_parameters(**fallback)).rules_pass()
    assert not _Evaluator(
        _parameters(**{**fallback, "DeployInVPC": "true"})
    ).rules_pass()
