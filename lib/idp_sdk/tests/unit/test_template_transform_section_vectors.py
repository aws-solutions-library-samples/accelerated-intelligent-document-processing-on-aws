# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Both template transforms leave section vector search out (#2176).

Headless removes the agents that search the index, and GovCloud offers no
multimodal embedding model to write it, so ``ShouldCreateSectionVectors`` is made
false whatever ``SectionVectorSearch`` says. The resources stay under that
condition, so the ``Fn::If`` expressions naming them still resolve.
"""

from __future__ import annotations

import copy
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


def test_headless_forces_it_false(template):
    out = HeadlessTemplateTransformer().apply_transforms(copy.deepcopy(template))
    assert out["Conditions"][SECTION_VECTORS_CONDITION] == FALSE


def test_govcloud_forces_it_false(template):
    out = GovCloudTemplateTransformer().apply_transforms(copy.deepcopy(template))
    assert out["Conditions"][SECTION_VECTORS_CONDITION] == FALSE
    # The resources stay, under the false condition.
    assert (
        out["Resources"]["SectionVectorIndex"]["Condition"] == SECTION_VECTORS_CONDITION
    )
