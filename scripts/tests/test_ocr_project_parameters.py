# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Each deploy-time OCR project can be turned off with its own stack parameter.

The pattern stack creates two stack-scoped OCR projects through custom resources:
a Bedrock Data Automation one for the ``bda`` OCR backend and an Amazon Textract
Insights one for the ``textract-insights`` backend. An account whose policy denies
either service, or a VPC with no endpoint for it, fails the deployment on that
resource even though most stacks never select those backends (issue #2575). So
``EnableBDAOCRProject`` and ``EnableTextractInsightsOCRProject`` gate them; at
``false`` the project, its function and its log group are left out and the OCR
function's project ARN is empty, as it already is outside the ``aws`` partition.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

REPO_ROOT = Path(__file__).resolve().parents[2]

#: switch -> (condition, the resources it gates, the OCR function's variable)
SWITCHES = {
    "EnableBDAOCRProject": (
        "ShouldCreateBDAOCRProject",
        ("BDAOCRProjectFunction", "BDAOCRProjectFunctionLogGroup", "BDAOCRProjectG2"),
        "BDA_OCR_PROJECT_ARN",
    ),
    "EnableTextractInsightsOCRProject": (
        "ShouldCreateTextractInsightsOCRProject",
        (
            "TextractInsightsOCRProjectFunction",
            "TextractInsightsOCRProjectFunctionLogGroup",
            "TextractInsightsOCRProjectG2",
        ),
        "TEXTRACT_INSIGHTS_OCR_PROJECT_ARN",
    ),
}


class _CfnLoader(_YamlLoaderBase):
    """A safe loader that tolerates CloudFormation short-form tags."""


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return {f"Fn::{suffix}": loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {f"Fn::{suffix}": loader.construct_sequence(node, deep=True)}
    return {f"Fn::{suffix}": loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _tag)


def _load(relative: str) -> dict:
    return yaml.load((REPO_ROOT / relative).read_text(), Loader=_CfnLoader)


PARENT = _load("template.yaml")
PATTERN = _load("patterns/unified/template.yaml")


def _is_ref(node, name) -> bool:
    return node in ({"Fn::Ref": name}, {"Ref": name})


@pytest.mark.unit
@pytest.mark.parametrize("switch", sorted(SWITCHES))
def test_the_parent_offers_the_switch_and_passes_it_on(switch):
    param = PARENT["Parameters"][switch]
    assert param["Default"] == "true"
    assert param["AllowedValues"] == ["true", "false"]
    groups = PARENT["Metadata"]["AWS::CloudFormation::Interface"]["ParameterGroups"]
    assert any(switch in g["Parameters"] for g in groups), "not in a parameter group"
    passed = PARENT["Resources"]["PATTERNSTACK"]["Properties"]["Parameters"]
    assert _is_ref(passed[switch], switch)


@pytest.mark.unit
@pytest.mark.parametrize("switch", sorted(SWITCHES))
def test_the_condition_needs_the_partition_and_the_switch(switch):
    condition, _, _ = SWITCHES[switch]
    assert PATTERN["Parameters"][switch]["Default"] == "true"
    terms = PATTERN["Conditions"][condition]["Fn::And"]
    assert {"Fn::Equals": [{"Fn::Ref": "AWS::Partition"}, "aws"]} in terms
    assert {"Fn::Equals": [{"Fn::Ref": switch}, "true"]} in terms
    assert len(terms) == 2


@pytest.mark.unit
@pytest.mark.parametrize("switch", sorted(SWITCHES))
def test_every_resource_of_the_project_is_gated_and_the_arn_falls_back_to_empty(
    switch,
):
    condition, resources, variable = SWITCHES[switch]
    for name in resources:
        assert PATTERN["Resources"][name]["Condition"] == condition, name
    project = resources[-1]
    variables = PATTERN["Resources"]["OCRFunction"]["Properties"]["Environment"][
        "Variables"
    ]
    assert variables[variable] == {
        "Fn::If": [condition, {"Fn::GetAtt": f"{project}.ProjectArn"}, ""]
    }


@pytest.mark.unit
def test_nothing_else_names_a_gated_resource_unconditionally():
    """A reference to a left-out resource outside an ``Fn::If`` on its condition
    would fail the template at ``false``. The only consumer is the OCR function's
    variable, checked above; this catches a new one."""
    gated = {
        name: condition
        for condition, resources, _ in SWITCHES.values()
        for name in resources
    }

    def walk(node, guard):
        if isinstance(node, dict):
            if "Fn::If" in node:
                cond, yes, no = node["Fn::If"]
                yield from walk(yes, guard | {cond})
                yield from walk(no, guard)
                return
            for key, value in node.items():
                if key in ("Fn::Ref", "Ref") and value in gated:
                    yield value, guard
                elif key == "Fn::GetAtt":
                    target = value.split(".")[0] if isinstance(value, str) else value[0]
                    if target in gated:
                        yield target, guard
                yield from walk(value, guard)
        elif isinstance(node, list):
            for item in node:
                yield from walk(item, guard)

    for name, resource in PATTERN["Resources"].items():
        own = {resource["Condition"]} if "Condition" in resource else set()
        for target, guard in walk(resource, own):
            assert gated[target] in guard, f"{name} names {target} unconditionally"
