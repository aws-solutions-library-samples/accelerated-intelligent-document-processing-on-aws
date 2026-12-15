# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every pre-deployed test set can be turned off with its own stack parameter.

A pre-deployed test set is two things: a dataset deployer in ``template.yaml``
(a ``Custom::*Deployer`` resource, its function and the function's log group),
and a managed configuration profile that the pattern stack's
``UpdateDefaultConfig`` loads from ``config_library/managed_config/``. A stack
parameter ``EnableTestSet<Name>`` in the "Test Sets (Test Studio)" group turns
both off together.

The universes are derived rather than listed, so a deployer or managed profile
added later without its switch fails here:

- every ``Custom::*Deployer`` resource in the parent template, and
- every ``UpdateDefaultConfig`` property naming a ``managed_config/`` file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PARENT = REPO_ROOT / "template.yaml"
PATTERN = REPO_ROOT / "patterns/unified/template.yaml"
GROUP_LABEL = "Test Sets (Test Studio)"
PARAM_PREFIX = "EnableTestSet"


class _CfnLoader(yaml.SafeLoader):
    """SafeLoader that tolerates CloudFormation short-form tags."""


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return {f"Fn::{suffix}": loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {f"Fn::{suffix}": loader.construct_sequence(node, deep=True)}
    return {f"Fn::{suffix}": loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _tag)


def _load(path: Path) -> dict:
    return yaml.load(path.read_text(), Loader=_CfnLoader)


PARENT_T = _load(PARENT)
PATTERN_T = _load(PATTERN)


def _condition_param(template: dict, condition: str) -> str:
    """The parameter a ``!Equals [!Ref <param>, 'true']`` condition reads."""
    body = template["Conditions"][condition]
    left, right = body["Fn::Equals"]
    assert right == "true", f"{condition} must compare against 'true'"
    return left["Fn::Ref"]


def _deployers() -> list[str]:
    return sorted(
        name
        for name, res in PARENT_T["Resources"].items()
        if str(res.get("Type", "")).startswith("Custom::")
        and str(res["Type"]).endswith("Deployer")
    )


def _managed_profiles() -> dict[str, Any]:
    props = PATTERN_T["Resources"]["UpdateDefaultConfig"]["Properties"]
    return {k: v for k, v in props.items() if "managed_config/" in str(v)}


def _test_set_group() -> list[str]:
    groups = PARENT_T["Metadata"]["AWS::CloudFormation::Interface"]["ParameterGroups"]
    for group in groups:
        if group["Label"]["default"] == GROUP_LABEL:
            return group["Parameters"]
    pytest.fail(f"no '{GROUP_LABEL}' parameter group in template.yaml")


def test_the_universes_are_not_empty():
    assert _deployers(), "found no Custom::*Deployer resources; discovery is broken"
    assert _managed_profiles(), "found no managed profiles; discovery is broken"


@pytest.mark.parametrize("deployer", _deployers())
def test_each_deployer_is_switched_with_its_function_and_log_group(deployer):
    resources = PARENT_T["Resources"]
    res = resources[deployer]
    condition = res.get("Condition")
    assert condition, f"{deployer} has no Condition, so it cannot be turned off"
    param = _condition_param(PARENT_T, condition)
    assert param.startswith(PARAM_PREFIX), f"{condition} reads {param}"
    assert param in _test_set_group(), f"{param} is not in the '{GROUP_LABEL}' group"
    spec = PARENT_T["Parameters"][param]
    assert spec["AllowedValues"] == ["true", "false"]

    function = res["Properties"]["ServiceToken"]["Fn::GetAtt"].split(".")[0]
    assert resources[function].get("Condition") == condition, (
        f"{function} must share {deployer}'s condition {condition}"
    )
    log_group = resources[function]["Properties"]["LoggingConfig"]["LogGroup"][
        "Fn::Ref"
    ]
    assert resources[log_group].get("Condition") == condition, (
        f"{log_group} must share {deployer}'s condition {condition}"
    )


@pytest.mark.parametrize("profile", sorted(_managed_profiles()))
def test_each_managed_profile_is_switched_by_a_test_set_parameter(profile):
    value = _managed_profiles()[profile]
    assert isinstance(value, dict) and "Fn::If" in value, (
        f"managed profile {profile} is loaded unconditionally"
    )
    condition, when_on, when_off = value["Fn::If"]
    assert when_off == {"Fn::Ref": "AWS::NoValue"}
    assert "managed_config/" in str(when_on)
    param = _condition_param(PATTERN_T, condition)
    assert param.startswith(PARAM_PREFIX)

    passed = PARENT_T["Resources"]["PATTERNSTACK"]["Properties"]["Parameters"]
    assert passed.get(param) == {"Fn::Ref": param}, (
        f"the parent must pass its {param} to the pattern stack"
    )
    assert (
        PATTERN_T["Parameters"][param]["Default"]
        == (PARENT_T["Parameters"][param]["Default"])
    ), f"{param} defaults differ between the parent and the pattern stack"


def test_every_test_set_parameter_switches_a_deployer_and_a_profile():
    params = [p for p in PARENT_T["Parameters"] if p.startswith(PARAM_PREFIX)]
    assert sorted(params) == sorted(_test_set_group())
    deployer_params = {
        _condition_param(PARENT_T, PARENT_T["Resources"][d]["Condition"])
        for d in _deployers()
    }
    profile_params = {
        _condition_param(PATTERN_T, v["Fn::If"][0])
        for v in _managed_profiles().values()
    }
    assert set(params) == deployer_params, "a parameter switches no deployer"
    assert set(params) == profile_params, "a parameter switches no managed profile"
