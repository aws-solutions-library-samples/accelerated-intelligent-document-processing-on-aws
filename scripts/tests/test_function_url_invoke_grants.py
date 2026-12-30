# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every caller of an IAM-authorized Lambda function URL holds both invoke actions.

The Lambda Developer Guide ("Control access to Lambda function URLs",
https://docs.aws.amazon.com/lambda/latest/dg/urls-auth.html) states that a caller
of a function URL with ``AuthType: AWS_IAM`` needs ``lambda:InvokeFunctionUrl``
and ``lambda:InvokeFunction``, and its note says new function URLs require both
starting in October 2025. A live chat function URL was measured accepting
``InvokeFunction`` alone, so a URL that does not yet enforce the pair can hide
the removal of ``InvokeFunctionUrl`` while every other check passes.

These tests read every CloudFormation template found by content
(``scripts/discover_templates.sh cfn``) and assert:

* for each ``AWS::Lambda::Url`` with ``AuthType: AWS_IAM``, every identity-policy
  statement granting an invoke on its target function grants both actions, on
  that one function and nothing else, and at least one such statement exists;
* every identity-policy statement anywhere that grants ``lambda:InvokeFunctionUrl``
  also grants ``lambda:InvokeFunction`` and names no wildcard resource. For a URL on
  a function outside the templates this catches only a dropped ``InvokeFunction``;
  the marketplace simulator's exact pair is asserted by
  ``test_simulator_control_endpoint_template.py``.

The generated Terraform module is checked for the same property in
``terraform/translator/tests/test_offline_templates.py``.

The reach is bounded: a caller is recognised by a reference to the target
function's logical id in the same template, so a grant written against a
constructed or wildcard ARN, or held by a role in another template, is not matched
as a caller. For an in-template URL each of those fails loudly here (a URL with no
recognised caller, or a target that is not one in-template function) rather than
passing.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any, Iterator

import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
DISCOVER = REPO / "scripts" / "discover_templates.sh"
PAIR = {"lambda:InvokeFunction", "lambda:InvokeFunctionUrl"}
# Resource types whose properties hold identity-policy statements: the IAM types,
# and the SAM types whose ``Policies`` property takes inline statements.
IAM_TYPES = {
    "AWS::IAM::Role",
    "AWS::IAM::Policy",
    "AWS::IAM::ManagedPolicy",
    "AWS::Serverless::Function",
    "AWS::Serverless::StateMachine",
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
    if suffix == "Ref":
        return {"Ref": value}
    return {f"Fn::{suffix}": value}


_Loader.add_multi_constructor("!", _construct)


def _relevant_templates() -> list[str]:
    out = subprocess.run(
        ["bash", str(DISCOVER), "cfn"],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    found = []
    for rel in (line for line in out.splitlines() if line):
        text = (REPO / rel).read_text(encoding="utf-8")
        if "AWS::Lambda::Url" in text or "lambda:InvokeFunctionUrl" in text:
            found.append(rel)
    return sorted(found)


TEMPLATES = _relevant_templates()


def _load(rel: str) -> dict:
    return yaml.load((REPO / rel).read_text(encoding="utf-8"), Loader=_Loader)  # noqa: S506 - safe-loader subclass


def _statements(node: Any) -> Iterator[dict]:
    """Every policy statement under ``node``, through any ``Fn::If`` wrapping."""
    if isinstance(node, dict):
        if "Effect" in node and "Action" in node:
            yield node
            return
        for value in node.values():
            yield from _statements(value)
    elif isinstance(node, list):
        for value in node:
            yield from _statements(value)


def _identity_statements(template: dict) -> Iterator[tuple[str, dict]]:
    for logical_id, res in (template.get("Resources") or {}).items():
        if isinstance(res, dict) and res.get("Type") in IAM_TYPES:
            for stmt in _statements(res.get("Properties") or {}):
                if stmt.get("Effect") == "Allow":
                    yield logical_id, stmt


def _actions(stmt: dict) -> set[str]:
    action = stmt["Action"]
    return {action} if isinstance(action, str) else set(action)


def _references(value: Any) -> set[str]:
    """Logical ids a CloudFormation value refers to."""
    refs: set[str] = set()
    if isinstance(value, dict):
        if "Ref" in value and isinstance(value["Ref"], str):
            refs.add(value["Ref"])
        att = value.get("Fn::GetAtt")
        if isinstance(att, str):
            refs.add(att.split(".")[0])
        elif isinstance(att, list) and att:
            refs.add(att[0])
        sub = value.get("Fn::Sub")
        if isinstance(sub, str):
            refs.update(m.split(".")[0] for m in re.findall(r"\$\{([^}!]+)\}", sub))
        elif isinstance(sub, list) and sub:
            refs.update(m.split(".")[0] for m in re.findall(r"\$\{([^}!]+)\}", sub[0]))
        for key, inner in value.items():
            if key not in ("Ref", "Fn::GetAtt", "Fn::Sub"):
                refs |= _references(inner)
    elif isinstance(value, list):
        for inner in value:
            refs |= _references(inner)
    return refs


def _iam_urls(template: dict) -> dict[str, str]:
    """{url logical id: target function logical id} for each AWS_IAM function URL."""
    urls = {}
    for logical_id, res in (template.get("Resources") or {}).items():
        if not isinstance(res, dict) or res.get("Type") != "AWS::Lambda::Url":
            continue
        props = res.get("Properties") or {}
        if props.get("AuthType") != "AWS_IAM":
            continue
        [target] = _references(props["TargetFunctionArn"])
        urls[logical_id] = target
    return urls


def test_discovery_finds_the_chat_url_and_the_simulator_grant():
    """Non-vacuity: an empty discovery would pass both tests below."""
    assert "template.yaml" in TEMPLATES
    assert "feature-platform/main-stack-extensions/template.yaml" in TEMPLATES
    assert _iam_urls(_load("template.yaml")) == {
        "ChatStreamProcessorUrl": "ChatStreamProcessorFunction"
    }


@pytest.mark.parametrize("rel", TEMPLATES)
def test_every_caller_of_an_iam_function_url_holds_both_actions(rel: str):
    template = _load(rel)
    problems = []
    for url, function in _iam_urls(template).items():
        callers = []
        for owner, stmt in _identity_statements(template):
            actions = _actions(stmt)
            if not any(
                a.startswith("lambda:Invoke") or a == "lambda:*" for a in actions
            ):
                continue
            if function not in _references(stmt.get("Resource")):
                continue
            callers.append(owner)
            if actions != PAIR:
                problems.append(f"{owner} grants {sorted(actions)} on {function}")
            resources = stmt["Resource"]
            if isinstance(resources, list) and len(resources) != 1:
                problems.append(f"{owner} grants the invoke on more than {function}")
            if "*" in json.dumps(resources):
                problems.append(f"{owner} grants the invoke on a wildcard resource")
        if not callers:
            problems.append(f"{url}: no identity policy grants an invoke on {function}")
    assert not problems, problems


@pytest.mark.parametrize("rel", TEMPLATES)
def test_every_invoke_function_url_grant_includes_invoke_function(rel: str):
    problems = []
    for owner, stmt in _identity_statements(_load(rel)):
        actions = _actions(stmt)
        if "lambda:InvokeFunctionUrl" not in actions:
            continue
        if "lambda:InvokeFunction" not in actions:
            problems.append(f"{owner} grants InvokeFunctionUrl without InvokeFunction")
        if "*" in json.dumps(stmt.get("Resource")):
            problems.append(f"{owner} grants InvokeFunctionUrl on a wildcard resource")
    assert not problems, problems
