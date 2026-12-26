# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The workflow steps function may only GetItem the configuration table (#2611).

Every agent step reads the active profile to refuse while it is hook-only. That
read is the active-profile pointer and then the profile by key
(``idp_common.config.hook_only``), never a scan, so the per-step cost does not
grow with the number of profiles. Pinning the grant to ``GetItem`` makes a scan
on that path fail loudly instead of becoming a quiet table-wide read per step.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

REPO = Path(__file__).resolve().parents[2]
TEMPLATE = REPO / "nested" / "workflows" / "template.yaml"
ROLE = "WorkflowStepsFunctionRole"

pytestmark = pytest.mark.unit


class _Loader(_YamlLoaderBase):
    pass


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return {suffix: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {suffix: loader.construct_sequence(node, deep=True)}
    return {suffix: loader.construct_mapping(node, deep=True)}


_Loader.add_multi_constructor("!", _tag)


def _statements_of_role(resources: dict) -> list[dict]:
    found = []
    role = resources[ROLE]["Properties"]
    for policy in role.get("Policies", []) or []:
        found += policy["PolicyDocument"]["Statement"]
    for resource in resources.values():
        if resource.get("Type") != "AWS::IAM::Policy":
            continue
        roles = resource["Properties"].get("Roles", [])
        if {"Ref": ROLE} in roles:
            found += resource["Properties"]["PolicyDocument"]["Statement"]
    return [s for s in found if isinstance(s, dict)]


def _names_config_table(statement: dict) -> bool:
    return "ConfigurationTableName" in str(statement.get("Resource"))


def _actions(statement: dict) -> set[str]:
    action = statement.get("Action")
    listed = action if isinstance(action, list) else [action]
    return {str(a) for a in listed if a is not None}


def _config_table_actions(resources: dict) -> set[str]:
    actions: set[str] = set()
    for statement in _statements_of_role(resources):
        if _names_config_table(statement):
            actions |= _actions(statement)
    return actions


def test_the_workflow_steps_role_may_only_get_items_from_the_configuration_table():
    resources = yaml.load(TEMPLATE.read_text(), Loader=_Loader)["Resources"]
    actions = _config_table_actions(resources)
    assert actions, "found no statement naming the configuration table"
    assert actions == {"dynamodb:GetItem"}


def test_a_scan_grant_would_be_caught():
    resources = yaml.load(TEMPLATE.read_text(), Loader=_Loader)["Resources"]
    resources["ExtraPolicy"] = {
        "Type": "AWS::IAM::Policy",
        "Properties": {
            "Roles": [{"Ref": ROLE}],
            "PolicyDocument": {
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Action": "dynamodb:Scan",
                        "Resource": {"Sub": "table/${ConfigurationTableName}"},
                    }
                ]
            },
        },
    }
    assert "dynamodb:Scan" in _config_table_actions(resources)
