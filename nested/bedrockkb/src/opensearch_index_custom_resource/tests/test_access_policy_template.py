# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The knowledge base's data access policy is the template's alone (#3096).

The index custom resource used to add its own role session to the collection's
data access policy and write a description on it at run time, so the policy that
CloudFormation or Terraform managed was not the one deployed. The template now
names the function's role and sets the description, and the handler holds no grant
to change the policy.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

TEMPLATE = Path(__file__).resolve().parents[3] / "template.yaml"


class _CfnLoader(yaml.SafeLoader):
    """SafeLoader that reads CloudFormation short-form tags as their long form."""


def _construct(loader, tag_suffix, node):
    name = "Ref" if tag_suffix == "Ref" else f"Fn::{tag_suffix}"
    if isinstance(node, yaml.ScalarNode):
        return {name: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {name: loader.construct_sequence(node, deep=True)}
    return {name: loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _construct)


@pytest.fixture(scope="module")
def resources() -> dict[str, Any]:
    return yaml.load(TEMPLATE.read_text(), Loader=_CfnLoader)["Resources"]


def test_the_policy_names_the_index_functions_role(resources):
    props = resources["OSSDataAccessPolicy"]["Properties"]
    text, variables = props["Policy"]["Fn::Sub"]
    assert '"Principal": ["${ServiceRoleArn}", "${IndexRoleArn}"]' in " ".join(
        text.split()
    )
    index_role = variables["IndexRoleArn"]["Fn::Sub"]
    assert index_role.endswith(":role/${OpenSearchLambdaExecutionRole}")
    assert index_role.startswith("arn:${AWS::Partition}:iam::${AWS::AccountId}")
    function = resources["CreateOSSIndexLambdaFunction"]["Properties"]
    assert function["Role"] == {"Fn::GetAtt": "OpenSearchLambdaExecutionRole.Arn"}


def test_the_policy_sets_its_own_description(resources):
    """A description the template leaves unset was one the handler wrote, and the
    Terraform provider cannot clear it."""
    description = resources["OSSDataAccessPolicy"]["Properties"].get("Description")
    assert isinstance(description, str) and description.strip()


def test_the_index_functions_role_holds_only_data_plane_access(resources):
    """The handler makes only signed HTTP requests to the collection. Any
    control-plane grant is one it never uses, and some are a way around the
    template's policy: OpenSearch Serverless unions the data access policies that
    match a collection, so aoss:CreateAccessPolicy could admit any principal."""
    actions = set()
    for policy in resources["OpenSearchLambdaExecutionRole"]["Properties"]["Policies"]:
        for statement in policy["PolicyDocument"]["Statement"]:
            if statement["Effect"] == "Allow":
                granted = statement["Action"]
                actions.update([granted] if isinstance(granted, str) else granted)
    aoss = {a for a in actions if a.startswith("aoss:") or a == "*"}
    assert aoss == {"aoss:APIAccessAll"}


def test_the_index_functions_data_plane_grant_names_this_stacks_collection(
    resources,
):
    """aoss:APIAccessAll names this stack's collection, not ``collection/*``: the
    data access policy is then not the only thing keeping the role out of another
    deployment's collection in the same account and Region."""

    def get_att(resource: Any) -> Any:
        # !GetAtt A.B and Fn::GetAtt: [A, B] are the same reference.
        if isinstance(resource, dict) and isinstance(resource.get("Fn::GetAtt"), str):
            return {"Fn::GetAtt": resource["Fn::GetAtt"].split(".", 1)}
        return resource

    resources_granted = [
        get_att(statement["Resource"])
        for policy in resources["OpenSearchLambdaExecutionRole"]["Properties"][
            "Policies"
        ]
        for statement in policy["PolicyDocument"]["Statement"]
        if statement["Effect"] == "Allow" and "aoss:APIAccessAll" in statement["Action"]
    ]
    assert resources_granted == [{"Fn::GetAtt": ["OSSCollection", "Arn"]}]


def test_the_index_resource_keeps_its_properties(resources):
    """Any change to these properties makes an update re-create the index, which
    holds every knowledge-base vector, so the unused policy name stays."""
    props = resources["InvokeCreateOSSIndexLambdaFunctionG2"]["Properties"]
    assert set(props) == {
        "ServiceToken",
        "collection_endpoint",
        "data_access_policy_name",
        "index_name",
        "embedding_model_id",
    }
