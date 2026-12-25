# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The configuration resolver's role holds what deleting a profile's project calls.

``deleteConfigVersion`` runs ``idp_common.blueprints.profile_delete``, which reads
the profile's Bedrock Data Automation or Textract Insights project, lists the
project's blueprints and this stack's blueprints (``ListBlueprints``), deletes the
project, and then deletes the blueprints this stack created. A grant missing from
the role does not fail the delete: the profile is deleted and the project or its
blueprints are left in place with a warning, so a gap here shows up as debris in
the account rather than as an error (#3080).

The resource types each action is authorized against, from the AWS service
authorization reference (``servicereference.us-east-1.amazonaws.com``, read
2026-12-24):

* ``bedrock:ListBlueprints``: ``data-automation-project``.
  ``bedrock:DeleteBlueprint``: ``blueprint``.
  ``bedrock:GetDataAutomationProject``, ``bedrock:DeleteDataAutomationProject``:
  ``data-automation-project``.
* ``textract:ListBlueprints``: ``blueprint`` and ``project``.
  ``textract:DeleteBlueprint``: ``blueprint``.
  ``textract:GetProject``, ``textract:DeleteProject``: ``project``.

Both of the delete's Bedrock listings, the one naming the project and the
account-wide one filtered by the stack's name prefix, were measured on a deployed
stack in us-west-2 by invoking the resolver function itself: the project and the
blueprint this stack created were deleted, and the function logged no warning.
The Textract Insights half was not measured live.

This test pins the grant so that it cannot be narrowed or dropped without a
failure, and that it stays scoped to the account and Region's projects and
blueprints, partition-safe, rather than ``*``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = REPO_ROOT / "nested/api-resolvers/template.yaml"
FUNCTION = "ConfigurationResolverFunction"

BEDROCK_ACTIONS = {
    "bedrock:GetDataAutomationProject",
    "bedrock:DeleteDataAutomationProject",
    "bedrock:ListBlueprints",
    "bedrock:DeleteBlueprint",
}
BEDROCK_RESOURCES = {
    "arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:data-automation-project/*",
    "arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:blueprint/*",
}
TEXTRACT_ACTIONS = {
    "textract:GetProject",
    "textract:DeleteProject",
    "textract:ListBlueprints",
    "textract:DeleteBlueprint",
}
TEXTRACT_RESOURCES = {
    "arn:${AWS::Partition}:textract:${AWS::Region}:${AWS::AccountId}:project/*",
    "arn:${AWS::Partition}:textract:${AWS::Region}:${AWS::AccountId}:blueprint/*",
}


class _CfnLoader(_YamlLoaderBase):
    """Reads CloudFormation's short-form tags as ``{"Fn::<tag>": value}``."""


def _tag(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> Any:
    if isinstance(node, yaml.ScalarNode):
        value: Any = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {f"Fn::{suffix}": value}


_CfnLoader.add_multi_constructor("!", _tag)


def _statements() -> List[Dict[str, Any]]:
    doc = yaml.load(TEMPLATE.read_text(encoding="utf-8"), Loader=_CfnLoader)
    policies = doc["Resources"][FUNCTION]["Properties"]["Policies"]
    found: List[Dict[str, Any]] = []
    for policy in policies:
        if isinstance(policy, dict):
            found.extend(policy.get("Statement") or [])
    return found


def _resource_strings(statement: Dict[str, Any]) -> set:
    resources = statement.get("Resource")
    if not isinstance(resources, list):
        resources = [resources]
    out = set()
    for resource in resources:
        if isinstance(resource, dict) and "Fn::Sub" in resource:
            out.add(resource["Fn::Sub"])
        else:
            out.add(resource)
    return out


def _granting(action: str) -> List[Dict[str, Any]]:
    granting = []
    for statement in _statements():
        actions = statement.get("Action")
        actions = actions if isinstance(actions, list) else [actions]
        if statement.get("Effect") == "Allow" and action in actions:
            granting.append(statement)
    return granting


@pytest.mark.parametrize(
    "action,resources",
    [(a, BEDROCK_RESOURCES) for a in sorted(BEDROCK_ACTIONS)]
    + [(a, TEXTRACT_RESOURCES) for a in sorted(TEXTRACT_ACTIONS)],
)
def test_the_profile_delete_action_is_granted_on_the_projects_and_blueprints(
    action, resources
):
    granting = _granting(action)
    assert granting, f"{FUNCTION}'s role does not grant {action}"
    for statement in granting:
        assert _resource_strings(statement) == resources, (
            f"{action} is granted on {_resource_strings(statement)}, expected the "
            f"account and Region's projects and blueprints: {resources}"
        )
