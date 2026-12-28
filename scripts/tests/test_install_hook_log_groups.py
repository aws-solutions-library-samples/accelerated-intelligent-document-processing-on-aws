# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Functions that run outside the stack's own operations cannot recreate their
log groups: the Feature Platform's install hooks, and every function that runs on
a schedule in the main deployment.

Rule 5 of ``test_lambda_log_groups.py`` (#1754) requires a custom-resource handler's
role to deny ``logs:CreateLogGroup`` on its own group, because Lambda delivers an
invocation's last log lines after a stack delete has removed the group. It finds
handlers by a ``ServiceToken`` in the same template, so it does not see the
install hooks in ``feature-platform/main-stack-extensions``: their ARNs are
exported and a feature stack's custom resource invokes them. Their groups have
explicit names, so a recreated group would also block the next stack of the same
name. This applies rule 5's check to every exported function there with a log
group, accepting a deny inside ``Fn::If`` only when its condition is the group's.

A scheduled function has the same exposure for a different reason: it runs on its
own clock, so it may be running while the stack is deleted, and its last log lines
then recreate its group with no key or retention. A live stack delete showed
exactly that for ``DataMartRollupFunction``, whose role recreated its group
eighteen seconds after CloudFormation deleted it.
"""

from __future__ import annotations

import functools
import importlib.util
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
TEMPLATE = "feature-platform/main-stack-extensions/template.yaml"


@functools.lru_cache(maxsize=None)
def _rule5() -> Any:
    path = REPO / "scripts" / "tests" / "test_lambda_log_groups.py"
    spec = importlib.util.spec_from_file_location("_rule5_for_install_hooks", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _getatt_target(node: Any) -> str | None:
    if isinstance(node, dict) and "Fn::GetAtt" in node:
        value = node["Fn::GetAtt"]
        return (value[0] if isinstance(value, list) else str(value)).split(".")[0]
    return None


def _sub_text(node: Any) -> str | None:
    """The template string of a ``Fn::Sub``, in either of its two forms."""
    if isinstance(node, dict) and "Fn::Sub" in node:
        value = node["Fn::Sub"]
        if isinstance(value, list) and value:
            value = value[0]
        return value if isinstance(value, str) else None
    if isinstance(node, str):
        return node
    return None


def _named_target(resources: dict, node: Any) -> str | None:
    """The function an exported ARN names through its fixed ``FunctionName``.

    The install hooks' exports are built from the function name rather than with
    ``!GetAtt``, so that the value does not change when the function is replaced
    (``…:function:${MainStackName}-fp-register-feature``)."""
    text = _sub_text(node)
    if not text or ":function:" not in text:
        return None
    name = text.rsplit(":function:", 1)[1]
    for logical_id, body in resources.items():
        props = (body or {}).get("Properties") or {}
        if _sub_text(props.get("FunctionName")) == name:
            return logical_id
    return None


def _ref(node: Any) -> str | None:
    if isinstance(node, dict):
        for key in ("Ref", "Fn::Ref"):
            if key in node:
                return node[key]
    return None


def _hooks(doc: dict) -> dict[str, str]:
    """{function: its log group} for every exported function with one."""
    resources = doc["Resources"]
    exported = {
        _getatt_target(out.get("Value")) or _named_target(resources, out.get("Value"))
        for out in (doc.get("Outputs") or {}).values()
        if isinstance(out, dict) and out.get("Export")
    }
    found = {}
    for name in exported:
        body = resources.get(name) or {}
        if body.get("Type") not in (
            "AWS::Serverless::Function",
            "AWS::Lambda::Function",
        ):
            continue
        group = _ref(
            ((body.get("Properties") or {}).get("LoggingConfig") or {}).get("LogGroup")
        )
        if group in resources:
            found[name] = group
    return found


def _statements_for(
    doc: dict, function: str, group_condition: str | None
) -> list[dict]:
    resources = doc["Resources"]
    props = resources[function]["Properties"]
    role = _getatt_target(props.get("Role"))
    items = (resources[role]["Properties"] if role else props).get("Policies") or []
    usable = []
    for item in items:
        branches = item.get("Fn::If") if isinstance(item, dict) else None
        if isinstance(branches, list) and len(branches) == 3:
            if group_condition is not None and branches[0] == group_condition:
                usable.append(branches[1])
        else:
            usable.append(item)
    return _rule5()._unconditional_statements(usable)


def test_the_hooks_are_found():
    hooks = _hooks(_rule5()._load(TEMPLATE))
    assert {
        "RegisterFeatureFunction",
        "RegisterFeatureHooksFunction",
        "ApplyFeatureConfigPresetFunction",
    } <= set(hooks), hooks


@pytest.mark.parametrize("function", sorted(_hooks(_rule5()._load(TEMPLATE))))
def test_each_hook_role_denies_recreating_its_group(function):
    doc = _rule5()._load(TEMPLATE)
    group = _hooks(doc)[function]
    condition = doc["Resources"][group].get("Condition")
    statements = _statements_for(doc, function, condition)
    assert any(_rule5()._denies_creating(st, group) for st in statements), (
        f"{TEMPLATE}: {function}'s role does not deny logs:CreateLogGroup on {group}"
    )


# The main deployment: template.yaml and every nested stack it instantiates.
MAIN_DEPLOYMENT = [
    "template.yaml",
    "patterns/unified/template.yaml",
    "nested/api-resolvers/template.yaml",
    "nested/multi-doc-discovery/template.yaml",
    "nested/dmn-engine/template.yaml",
    "nested/workflows/template.yaml",
    "nested/bedrockkb/template.yaml",
    "feature-platform/main-stack-extensions/template.yaml",
]


def _scheduled(doc: dict) -> set[str]:
    """Functions a schedule in this template invokes."""
    found: set[str] = set()
    ids = _rule5()._referenced_logical_ids
    for lid, body in (doc.get("Resources") or {}).items():
        if not isinstance(body, dict):
            continue
        props = body.get("Properties") or {}
        kind = body.get("Type")
        if kind == "AWS::Events::Rule" and props.get("ScheduleExpression"):
            for target in props.get("Targets") or []:
                found |= ids(target.get("Arn"))
        elif kind == "AWS::Scheduler::Schedule":
            found |= ids((props.get("Target") or {}).get("Arn"))
        elif kind == "AWS::Serverless::Function":
            for event in (props.get("Events") or {}).values():
                if isinstance(event, dict) and event.get("Type") in (
                    "Schedule",
                    "ScheduleV2",
                ):
                    found.add(lid)
    return found


def _scheduled_with_groups() -> list[tuple[str, str, str]]:
    out = []
    for rel in MAIN_DEPLOYMENT:
        doc = _rule5()._load(rel)
        resources = doc["Resources"]
        for fn in sorted(_scheduled(doc)):
            body = resources.get(fn) or {}
            if body.get("Type") not in (
                "AWS::Serverless::Function",
                "AWS::Lambda::Function",
            ):
                continue
            group = _ref(
                ((body.get("Properties") or {}).get("LoggingConfig") or {}).get(
                    "LogGroup"
                )
            )
            if group in resources:
                out.append((rel, fn, group))
    return out


def test_the_scheduled_functions_are_found():
    found = {fn for _, fn, _ in _scheduled_with_groups()}
    assert {"DataMartRollupFunction", "DocumentSignalFunction"} <= found, found


@pytest.mark.parametrize("rel_path, function, group", _scheduled_with_groups())
def test_each_scheduled_function_denies_recreating_its_group(rel_path, function, group):
    doc = _rule5()._load(rel_path)
    condition = doc["Resources"][group].get("Condition")
    statements = _statements_for(doc, function, condition)
    assert any(_rule5()._denies_creating(st, group) for st in statements), (
        f"{rel_path}: {function} runs on a schedule, so it may run while the stack "
        f"is deleted, and its role does not deny logs:CreateLogGroup on {group}"
    )
