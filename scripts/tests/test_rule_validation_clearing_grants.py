# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The resolvers that clear rule validation files can list the Input bucket.

``run_plan.clearing.clear_policy_rule_validation`` deletes a document's files under
``<key>/rule_validation/`` only after listing the Input bucket beneath the key
(``document_versions.nested_document_keys``), so the outputs of a document stored
there are kept. A refused listing is caught and logged, and then nothing is
deleted, so a missing grant does not fail any request: it turns the clearing off
on every deployment without a visible error. This asserts the grant from the
template rather than relying on a deployed run to notice.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Iterable

import pytest
import yaml

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = REPO_ROOT / "nested/api-resolvers/template.yaml"

#: The ``run_plan.clearing`` functions that reach ``clear_policy_rule_validation``
#: when given an S3 client. ``requeue_for_later_start`` calls ``clear_for_start``,
#: which :func:`test_each_entry_point_reaches_the_clearing` checks.
CLEARING_ENTRY_POINTS = (
    "clear_for_start",
    "clear_policy_rule_validation",
    "requeue_for_later_start",
)

#: The module defining :data:`CLEARING_ENTRY_POINTS`.
CLEARING_MODULE = REPO_ROOT / "lib/idp_common_pkg/idp_common/run_plan/clearing.py"

#: The functions whose handlers call one of :data:`CLEARING_ENTRY_POINTS` with an
#: S3 client, and the module that does so.
CLEARING_FUNCTIONS = {
    "ProcessChangesResolverFunction": (
        "nested/api-resolvers/src/lambda/process_changes_resolver/index.py"
    ),
    "ReprocessDocumentResolverFunction": (
        "lib/idp_common_pkg/idp_common/run_plan/reprocess.py"
    ),
}

#: SAM policy templates that grant ``s3:ListBucket`` on the bucket they name.
LISTING_SAM_TEMPLATES = ("S3ReadPolicy", "S3CrudPolicy", "S3FullAccessPolicy")


class _CfnLoader(_YamlLoaderBase):
    """A safe loader that tolerates CloudFormation short-form tags."""


def _tag_to_python(loader, tag_suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return {f"Fn::{tag_suffix}": loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {f"Fn::{tag_suffix}": loader.construct_sequence(node, deep=True)}
    return {f"Fn::{tag_suffix}": loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _tag_to_python)


def _policies(function: str) -> list:
    doc = yaml.load(TEMPLATE.read_text(), Loader=_CfnLoader) or {}
    resource = (doc.get("Resources") or {}).get(function)
    assert resource, f"{function} is not declared in {TEMPLATE}"
    return (resource.get("Properties") or {}).get("Policies") or []


def _names_input_bucket(resource: Any) -> bool:
    if isinstance(resource, list):
        return any(_names_input_bucket(r) for r in resource)
    if isinstance(resource, dict):
        sub = resource.get("Fn::Sub")
        return isinstance(sub, str) and sub.endswith(":s3:::${InputBucketName}")
    return False


def _lists_the_input_bucket(policies: Iterable[Any]) -> bool:
    """Whether a policy entry grants an unconditioned ``s3:ListBucket`` on it."""
    for entry in policies:
        if not isinstance(entry, dict):
            continue
        for key, value in entry.items():
            if key in LISTING_SAM_TEMPLATES:
                if (value or {}).get("BucketName") == {"Fn::Ref": "InputBucketName"}:
                    return True
            elif key == "Statement":
                for statement in value:
                    actions = statement.get("Action") or []
                    actions = [actions] if isinstance(actions, str) else actions
                    if (
                        statement.get("Effect") == "Allow"
                        and "s3:ListBucket" in actions
                        and "Condition" not in statement
                        and _names_input_bucket(statement.get("Resource"))
                    ):
                        return True
    return False


@pytest.mark.unit
@pytest.mark.parametrize("function", sorted(CLEARING_FUNCTIONS))
def test_the_function_clears_rule_validation_files(function: str) -> None:
    """The premise: each listed function's code path reaches the clearing."""
    source = (REPO_ROOT / CLEARING_FUNCTIONS[function]).read_text()
    assert any(name in source for name in CLEARING_ENTRY_POINTS)


@pytest.mark.unit
@pytest.mark.parametrize("name", CLEARING_ENTRY_POINTS)
def test_each_entry_point_reaches_the_clearing(name: str) -> None:
    """The premise above holds for each name: it is or calls the clearing."""
    tree = ast.parse(CLEARING_MODULE.read_text())
    bodies = {
        node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
    }
    assert name in bodies, f"{name} is no longer defined in {CLEARING_MODULE}"
    reached = {name}
    pending = [name]
    while pending:
        for node in ast.walk(bodies[pending.pop()]):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in bodies
                and node.func.id not in reached
            ):
                reached.add(node.func.id)
                pending.append(node.func.id)
    assert "clear_policy_rule_validation" in reached, (
        f"{name} no longer reaches clear_policy_rule_validation; drop it from "
        "CLEARING_ENTRY_POINTS"
    )


@pytest.mark.unit
@pytest.mark.parametrize("function", sorted(CLEARING_FUNCTIONS))
def test_the_function_can_list_the_input_bucket(function: str) -> None:
    assert _lists_the_input_bucket(_policies(function)), (
        f"{function} clears rule validation files, which lists the Input bucket "
        "beneath the document's key; without s3:ListBucket on it the clearing "
        "deletes nothing."
    )
