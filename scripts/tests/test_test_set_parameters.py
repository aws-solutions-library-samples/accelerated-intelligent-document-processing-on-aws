# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every pre-deployed test set can be turned off with its own stack parameter.

A pre-deployed test set is two things: a dataset deployer in ``template.yaml``
(a ``Custom::*Deployer`` resource, its function and the function's log group),
and the managed configuration profile Test Studio selects for it, which the
pattern stack's ``UpdateDefaultConfigG2`` loads from ``config_library/managed_config/``.
A stack parameter ``EnableTestSet<Name>`` in the "Test Sets (Test Studio)" group
turns both off together.

The deployers are derived from the template (every ``Custom::*Deployer``), and
each deployer's profiles from its own Lambda source: the ids it assigns to
``TEST_SET_ID`` or ``CONFIG_PROFILE``. A managed profile no deployer names, such
as the lending-package mode-comparison profiles, has no test set and is not
switched by a test-set parameter; this test does not govern it.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import idp_common_carriers
import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

REPO_ROOT = Path(__file__).resolve().parents[2]
PARENT = REPO_ROOT / "template.yaml"
PATTERN = REPO_ROOT / "patterns/unified/template.yaml"
GROUP_LABEL = "Test Sets (Test Studio)"
PARAM_PREFIX = "EnableTestSet"
# The names a deployer gives the test set ids or profile it writes.
_PROFILE_NAME = re.compile(
    r"""^(?:TEST_SET_ID|CONFIG_PROFILE)\s*=\s*['"]([^'"]+)['"]""", re.M
)


class _CfnLoader(_YamlLoaderBase):
    """A safe loader that tolerates CloudFormation short-form tags."""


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


def _function_of(deployer: str) -> str:
    token = PARENT_T["Resources"][deployer]["Properties"]["ServiceToken"]
    return token["Fn::GetAtt"].split(".")[0]


def _profiles_of(deployer: str) -> set[str]:
    """The profile names a deployer's Lambda source assigns."""
    function = PARENT_T["Resources"][_function_of(deployer)]
    directory = idp_common_carriers.function_code_dir("template.yaml", function)
    assert directory is not None, f"{deployer}'s function has no code directory"
    source = directory / "index.py"
    names = set(_PROFILE_NAME.findall(source.read_text()))
    profiles = _managed_profiles()
    return {n for n in names if n in profiles}


def _managed_profiles() -> dict[str, Any]:
    props = PATTERN_T["Resources"]["UpdateDefaultConfigG2"]["Properties"]
    return {k: v for k, v in props.items() if "managed_config/" in str(v)}


def _test_set_group() -> list[str]:
    groups = PARENT_T["Metadata"]["AWS::CloudFormation::Interface"]["ParameterGroups"]
    for group in groups:
        if group["Label"]["default"] == GROUP_LABEL:
            return group["Parameters"]
    pytest.fail(f"no '{GROUP_LABEL}' parameter group in template.yaml")


def _deployer_param(deployer: str) -> str:
    condition = PARENT_T["Resources"][deployer].get("Condition")
    assert condition, f"{deployer} has no Condition, so it cannot be turned off"
    return _condition_param(PARENT_T, condition)


def test_the_universes_are_not_empty():
    assert _deployers(), "found no Custom::*Deployer resources; discovery is broken"
    assert _managed_profiles(), "found no managed profiles; discovery is broken"


@pytest.mark.parametrize("deployer", _deployers())
def test_each_deployer_is_switched_with_its_function_and_log_group(deployer):
    resources = PARENT_T["Resources"]
    condition = resources[deployer].get("Condition")
    param = _deployer_param(deployer)
    assert param.startswith(PARAM_PREFIX), f"{condition} reads {param}"
    assert param in _test_set_group(), f"{param} is not in the '{GROUP_LABEL}' group"
    assert PARENT_T["Parameters"][param]["AllowedValues"] == ["true", "false"]

    function = _function_of(deployer)
    assert resources[function].get("Condition") == condition, (
        f"{function} must share {deployer}'s condition {condition}"
    )
    log_group = resources[function]["Properties"]["LoggingConfig"]["LogGroup"][
        "Fn::Ref"
    ]
    assert resources[log_group].get("Condition") == condition, (
        f"{log_group} must share {deployer}'s condition {condition}"
    )


@pytest.mark.parametrize("deployer", _deployers())
def test_each_deployers_profile_is_switched_by_the_same_parameter(deployer):
    profiles = _profiles_of(deployer)
    assert profiles, (
        f"{deployer}'s Lambda names no managed profile (TEST_SET_ID or "
        f"CONFIG_PROFILE matching an UpdateDefaultConfigG2 property)"
    )
    param = _deployer_param(deployer)
    passed = PARENT_T["Resources"]["PATTERNSTACK"]["Properties"]["Parameters"]
    assert passed.get(param) == {"Fn::Ref": param}, (
        f"the parent must pass its {param} to the pattern stack"
    )
    assert (
        PATTERN_T["Parameters"][param]["Default"]
        == (PARENT_T["Parameters"][param]["Default"])
    ), f"{param} defaults differ between the parent and the pattern stack"
    for profile in profiles:
        value = _managed_profiles()[profile]
        assert isinstance(value, dict) and "Fn::If" in value, (
            f"managed profile {profile} is loaded whether {deployer} is on or not"
        )
        condition, when_on, when_off = value["Fn::If"]
        assert when_off == {"Fn::Ref": "AWS::NoValue"}
        assert f"managed_config/{profile}/" in str(when_on)
        assert _condition_param(PATTERN_T, condition) == param, (
            f"profile {profile} is switched by a different parameter than {deployer}"
        )


def test_every_test_set_parameter_switches_a_deployer():
    params = [p for p in PARENT_T["Parameters"] if p.startswith(PARAM_PREFIX)]
    assert sorted(params) == sorted(_test_set_group())
    assert set(params) == {_deployer_param(d) for d in _deployers()}
