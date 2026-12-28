# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Which bundled extensions name a resource the extension Terraform runner may not create.

The runner's task role creates functions, log groups, tables, queues, topics,
roles and state machines only under `<MainStackName>-feature-*` (log groups under
`/<MainStackName>-feature-*` and Step Functions' vended prefix). An extension
whose template names one of those resources outside that shape would fail part
way through a run, so `startExtensionTerraformRun` refuses it up front
(`RUNNER_CANNOT_CREATE` in the extension Terraform function). This test derives
that set from the templates, for an arbitrary host name, and fails when the
function's list differs, so a template change that brings an extension inside
the shape, or takes one outside it, shows up here.
"""

from __future__ import annotations

import ast
import fnmatch
import re
from pathlib import Path

import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

REPO = Path(__file__).resolve().parents[2]
PLATFORM = REPO / "feature-platform"
RUNNER_TEMPLATE = PLATFORM / "main-stack-extensions" / "template.yaml"
FUNCTION = (
    PLATFORM / "main-stack-extensions" / "lambdas" / "extension_terraform" / "index.py"
)
HOST = "somehost"
# Not extensions a host installs: the platform itself, the scaffold new
# extensions are copied from, and the seller's own service.
PLATFORM_DIRECTORIES = {
    "main-stack-extensions",
    "feature-template",
    "seller-entitlement-service",
}

# Resource type -> (name property, the ARN tail of a name, the tails the task role
# creates). The patterns are checked against the runner template below.
CREATE_PATTERNS = {
    "AWS::Logs::LogGroup": (
        "LogGroupName",
        "log-group:{}",
        ["log-group:/{h}-feature-*", "log-group:/aws/vendedlogs/states/{h}-feature-*"],
    ),
    "AWS::Serverless::Function": (
        "FunctionName",
        "function:{}",
        ["function:{h}-feature-*"],
    ),
    "AWS::Lambda::Function": (
        "FunctionName",
        "function:{}",
        ["function:{h}-feature-*"],
    ),
    "AWS::DynamoDB::Table": ("TableName", "table/{}", ["table/{h}-feature-*"]),
    "AWS::SQS::Queue": ("QueueName", "{}", ["{h}-feature-*"]),
    "AWS::SNS::Topic": ("TopicName", "{}", ["{h}-feature-*"]),
    "AWS::IAM::Role": ("RoleName", "role/{}", ["role/{h}-feature-*"]),
    "AWS::StepFunctions::StateMachine": (
        "StateMachineName",
        "stateMachine:{}",
        ["stateMachine:{h}-feature-*"],
    ),
}


class _Loader(_YamlLoaderBase):
    pass


def _keep(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return {suffix: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {suffix: loader.construct_sequence(node, deep=True)}
    return {suffix: loader.construct_mapping(node, deep=True)}


_Loader.add_multi_constructor("!", _keep)


def _resolve(value, parameters, feature_id):
    """A name as a deployment to HOST resolves it, or None when it cannot be read."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and "Ref" in value:
        ref = value["Ref"]
        if ref == "MainStackName":
            return HOST
        return str((parameters.get(ref) or {}).get("Default", f"<{ref}>"))
    if isinstance(value, dict) and "Sub" in value:
        text = value["Sub"][0] if isinstance(value["Sub"], list) else value["Sub"]

        def one(match):
            key = match.group(1)
            if key == "MainStackName":
                return HOST
            if key == "AWS::StackName":
                return f"{HOST}-feature-{feature_id}"
            if key == "FeatureId":
                return feature_id
            return str((parameters.get(key) or {}).get("Default", f"<{key}>"))

        return re.sub(r"\$\{([^}]+)\}", one, text)
    return None


def _extensions():
    return sorted(
        path
        for path in PLATFORM.glob("*/template.yaml")
        if path.parent.name not in PLATFORM_DIRECTORIES
        and (path.parent / "feature.yaml").is_file()
    )


def _outside(template):
    """(logical id, name) of each named resource the task role may not create."""
    document = yaml.load(template.read_text(encoding="utf-8"), Loader=_Loader)
    parameters = document.get("Parameters") or {}
    feature_id = str(
        (parameters.get("FeatureId") or {}).get("Default") or template.parent.name
    )
    found = []
    for logical_id, resource in (document.get("Resources") or {}).items():
        check = CREATE_PATTERNS.get(resource.get("Type"))
        if not check:
            continue
        prop, tail, patterns = check
        raw = (resource.get("Properties") or {}).get(prop)
        if raw is None:
            continue
        name = _resolve(raw, parameters, feature_id)
        assert name is not None, f"{template}: {logical_id}.{prop} is not readable here"
        if not any(
            fnmatch.fnmatchcase(tail.format(name), p.format(h=HOST)) for p in patterns
        ):
            found.append((logical_id, name))
    return found


def _refused():
    tree = ast.parse(FUNCTION.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "RUNNER_CANNOT_CREATE"
            for t in node.targets
        ):
            return set(ast.literal_eval(node.value))
    raise AssertionError(f"{FUNCTION} defines no RUNNER_CANNOT_CREATE")


def test_the_create_patterns_are_the_task_roles():
    text = RUNNER_TEMPLATE.read_text(encoding="utf-8")
    for prop, tail, patterns in CREATE_PATTERNS.values():
        for pattern in patterns:
            spelled = pattern.format(h="${MainStackName}")
            assert spelled in text, f"the task role grants nothing on {spelled}"


def test_the_extensions_read_are_the_bundled_ones():
    names = {path.parent.name for path in _extensions()}
    assert "sample-feature" in names and "pii-anonymizer" in names


@pytest.mark.parametrize("template", _extensions(), ids=lambda p: p.parent.name)
def test_an_extension_is_refused_exactly_when_it_names_what_the_runner_cannot_create(
    template,
):
    outside = _outside(template)
    refused = template.parent.name in _refused()
    assert bool(outside) == refused, (
        f"{template.parent.name} names {outside or 'nothing'} outside the runner's "
        f"create patterns, and RUNNER_CANNOT_CREATE "
        f"{'lists' if refused else 'does not list'} it"
    )


def test_every_refused_extension_exists():
    names = {path.parent.name for path in _extensions()}
    assert _refused() <= names, _refused() - names
