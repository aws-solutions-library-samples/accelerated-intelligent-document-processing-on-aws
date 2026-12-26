# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The extension Terraform runner's policies fit IAM's size limits.

IAM allows 10,240 characters of inline policy per role (all its inline policies
together, whitespace excluded) and 6,144 per managed policy. The runner role's
statements once exceeded the first, and the only symptom was a host update failing
at ``PutRolePolicy`` with ``LimitExceeded``: cfn-lint, the translator and every
offline test passed. This renders each policy as IAM stores it, with every
substitution at its longest plausible value (a 25-character host name, the longest
the template allows), and checks the limits with some headroom.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

TEMPLATE = (
    Path(__file__).resolve().parents[2]
    / "feature-platform/main-stack-extensions/template.yaml"
)
ROLE = "ExtensionTerraformRunnerTaskRole"
#: IAM's limits, and what is kept free for the next statement.
INLINE_LIMIT = 10_240
MANAGED_LIMIT = 6_144
HEADROOM = 400
SUBSTITUTIONS = {
    "AWS::Partition": "aws-us-gov",
    "AWS::Region": "ap-southeast-4",
    "AWS::AccountId": "123456789012",
    "AWS::URLSuffix": "amazonaws.com",
    "AWS::StackName": "x" * 25 + "-FeaturePlatformStack-ABCDEFGHIJKL",
    "MainStackName": "x" * 25,
}


class _Loader(_YamlLoaderBase):
    pass


def _construct(loader: Any, suffix: str, node: Any) -> Any:
    if isinstance(node, yaml.ScalarNode):
        value: Any = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {f"Fn::{suffix}": value}


_Loader.add_multi_constructor("!", _construct)


def _render(value: Any) -> Any:
    """IAM's view of a value: substitutions filled in, the longer leg of an If."""
    if isinstance(value, dict) and len(value) == 1:
        ((key, arg),) = value.items()
        if key == "Fn::Sub":
            text = arg if isinstance(arg, str) else arg[0]
            return re.sub(
                r"\$\{([^}]+)\}",
                lambda m: SUBSTITUTIONS.get(m.group(1), "x" * 64),
                text,
            )
        if key == "Fn::Ref":
            return SUBSTITUTIONS.get(
                arg, "arn:aws-us-gov:iam::123456789012:policy/" + "x" * 64
            )
        if key == "Fn::GetAtt":
            return "arn:aws-us-gov:s3:::" + "x" * 63
        if key == "Fn::If":
            legs = [_render(leg) for leg in arg[1:]]
            return max(legs, key=lambda leg: len(json.dumps(leg)))
    if isinstance(value, dict):
        return {k: _render(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_render(v) for v in value]
    return value


def _size(document: Any) -> int:
    return len(json.dumps(_render(document), separators=(",", ":")))


@pytest.fixture(scope="module")
def resources() -> dict:
    return yaml.load(TEMPLATE.read_text(), Loader=_Loader)["Resources"]


def test_the_runner_roles_inline_policies_fit(resources):
    policies = resources[ROLE]["Properties"]["Policies"]
    total = sum(_size(p["PolicyDocument"]) for p in policies)
    assert total <= INLINE_LIMIT - HEADROOM, (
        f"{ROLE}'s inline policies render to {total} characters; IAM allows "
        f"{INLINE_LIMIT} per role. Move statements into a managed policy."
    )


def test_each_managed_policy_of_the_runner_fits(resources):
    arns = resources[ROLE]["Properties"]["ManagedPolicyArns"]
    names = [a["Fn::Ref"] for a in arns if isinstance(a, dict) and "Fn::Ref" in a]
    assert names, "the runner role attaches no managed policy of this template"
    for name in names:
        size = _size(resources[name]["Properties"]["PolicyDocument"])
        assert size <= MANAGED_LIMIT - HEADROOM, (
            f"{name} renders to {size} characters; IAM allows {MANAGED_LIMIT}"
        )


def test_the_check_measures_something(resources):
    """The rendering is not vacuous: the role's policies are kilobytes."""
    policies = resources[ROLE]["Properties"]["Policies"]
    assert sum(_size(p["PolicyDocument"]) for p in policies) > 3_000
