# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Both template transforms leave section vector search out (#2176).

Headless removes the agents that search the index, and GovCloud offers no
multimodal embedding model to write it and no ``AWS::S3Vectors::*`` resource
types, so the resources and outputs under ``ShouldCreateSectionVectors`` are
removed, every ``Fn::If`` on it takes its else branch, and the condition stays,
made false.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest
import yaml

from idp_sdk._core.template_transform import (
    SECTION_VECTORS_CONDITION,
    GovCloudTemplateTransformer,
    HeadlessTemplateTransformer,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
FALSE = {"Fn::Equals": ["false", "true"]}


class _CfnLoader(yaml.SafeLoader):
    pass


def _tag(loader, suffix, node):
    name = "Fn::" + suffix if suffix not in ("Ref", "Condition") else suffix
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
        if suffix == "GetAtt":
            value = value.split(".", 1)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {name: value}


_CfnLoader.add_multi_constructor("!", _tag)


@pytest.fixture(scope="module")
def template():
    return yaml.load((ROOT / "template.yaml").read_text(), Loader=_CfnLoader)


def test_the_root_template_declares_the_condition(template):
    assert template["Conditions"][SECTION_VECTORS_CONDITION] == {
        "Fn::Equals": [{"Ref": "SectionVectorSearch"}, "ENABLED"]
    }
    for lid in (
        "SectionVectorBucket",
        "SectionVectorIndex",
        "SectionVectorSweepFunction",
    ):
        assert template["Resources"][lid]["Condition"] == SECTION_VECTORS_CONDITION


def _names_section_vectors(node):
    """Logical ids of the removed resources still named (as a whole JSON string)."""
    text = json.dumps(node, default=str)
    return sorted(
        set(re.findall(r'"(SectionVector(?:Bucket|Index|Sweep[A-Za-z]*))"', text))
    )


@pytest.mark.parametrize(
    "transformer", [HeadlessTemplateTransformer, GovCloudTemplateTransformer]
)
def test_the_transforms_leave_nothing_of_it(template, transformer):
    out = transformer().apply_transforms(copy.deepcopy(template))
    assert out["Conditions"][SECTION_VECTORS_CONDITION] == FALSE
    assert not [n for n in out["Resources"] if n.startswith("SectionVector")]
    assert "SectionVectorIndexArn" not in out.get("Outputs", {})
    # Nothing is left for the parameter to select, so it is not offered.
    assert "SectionVectorSearch" not in out["Parameters"]
    interface = out["Metadata"]["AWS::CloudFormation::Interface"]
    assert "SectionVectorSearch" not in interface.get("ParameterLabels", {})
    assert not any(
        "SectionVectorSearch" in (g.get("Parameters") or [])
        or g["Label"]["default"] == "Section Search"
        for g in interface["ParameterGroups"]
    )
    # No reference to a removed resource survives, in an Fn::If or anywhere else.
    assert _names_section_vectors(out["Resources"]) == []
    assert _names_section_vectors(out.get("Outputs", {})) == []
