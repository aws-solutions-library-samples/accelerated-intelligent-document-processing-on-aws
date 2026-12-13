# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Inline custom-resource functions report a physical id that does not change.

The ``cfnresponse`` module CloudFormation supplies to an inline (``ZipFile`` /
``InlineCode``) function sends the invocation's log stream name as the physical id
when the caller passes none. That name changes whenever the function runs in a new
execution environment, so an Update answered that way reports a new id, which
CloudFormation (and the Terraform bridge, ``terraform/bridge/index.py``) reads as a
replacement and follows with a Delete of the old id. For a handler whose Delete
empties a bucket or removes a notification, that runs after every Update.

The packaged functions carry the vendored ``cfnresponse.py``, whose default is
already stable (tested in ``nested/bedrockkb/src/s3_vectors_manager/tests``). An
inline function cannot: CloudFormation's own module is the one it imports. So
every inline function that imports ``cfnresponse`` must pass a physical id on every
``send``, which this file asserts over every template discovery finds by content,
and the ``physical_id`` helper each of them carries is run here on real events.
"""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path
from typing import Any

import pytest
from gate_premises import load_template

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]


def _templates() -> list[str]:
    out = subprocess.run(
        ["scripts/discover_templates.sh", "cfn"],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [line for line in out.split() if line]


def _inline_code(props: dict[str, Any]) -> Any:
    code = props.get("InlineCode")
    if code is None and isinstance(props.get("Code"), dict):
        code = props["Code"].get("ZipFile")
    return code


def _inline_functions() -> list[tuple[str, str, str]]:
    """(template, logical id, source) of each inline function importing cfnresponse."""
    found = []
    for template in _templates():
        resources = load_template(template).get("Resources") or {}
        for lid, res in resources.items():
            if not isinstance(res, dict):
                continue
            code = _inline_code(res.get("Properties") or {})
            if isinstance(code, str) and "cfnresponse" in code:
                found.append((template, lid, code))
    return found


INLINE = _inline_functions()


def _send_calls(tree: ast.AST) -> list[ast.Call]:
    """Calls of ``cfnresponse.send``, or of ``send`` imported from it."""
    bare = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "cfnresponse"
        for alias in node.names
        if alias.name == "send"
    }
    calls = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "send"
            and isinstance(func.value, ast.Name)
            and func.value.id == "cfnresponse"
        ) or (isinstance(func, ast.Name) and func.id in bare):
            calls.append(node)
    return calls


def test_the_derivation_finds_the_inline_custom_resource_functions():
    """Non-vacuity: an empty list would make every test below collect nothing."""
    names = {lid for _t, lid, _c in INLINE}
    assert {"TestSetBucketAutoDeleteFunction", "ConfigurationCopyFunction"} <= names


@pytest.mark.parametrize(
    "template,lid,code", INLINE, ids=[f"{t}:{lid}" for t, lid, _c in INLINE]
)
def test_every_send_passes_a_physical_id(template, lid, code):
    calls = _send_calls(ast.parse(code))
    assert calls, f"{template}:{lid} imports cfnresponse but sends nothing"
    missing = [
        c.lineno
        for c in calls
        if len(c.args) < 5
        and not any(k.arg == "physicalResourceId" for k in c.keywords)
    ]
    assert not missing, (
        f"{template}:{lid}: cfnresponse.send without a physical id at inline "
        f"line(s) {missing}; CloudFormation's module then sends the log stream "
        "name, and an Update answered with a new id is followed by a Delete"
    )


def _helper(code: str):
    """The ``physical_id`` function of an inline source, run on its own."""
    tree = ast.parse(code)
    defs = [
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "physical_id"
    ]
    assert defs, "no top-level physical_id helper"
    namespace: dict[str, Any] = {}
    exec(compile(ast.Module(body=defs, type_ignores=[]), "<inline>", "exec"), namespace)  # noqa: S102  # nosec B102 - the repository's own template code
    return namespace["physical_id"]


STACK_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/my-stack/guid"


@pytest.mark.parametrize(
    "template,lid,code", INLINE, ids=[f"{t}:{lid}" for t, lid, _c in INLINE]
)
def test_the_helper_keeps_an_incoming_id_and_derives_a_stable_one(template, lid, code):
    physical_id = _helper(code)
    create = {"RequestType": "Create", "StackId": STACK_ID, "LogicalResourceId": "R"}
    assert physical_id(create) == "my-stack-R"
    for incoming in ("my-stack-R", "2026/12/01/fn[$LATEST]0123abcd"):
        update = dict(create, RequestType="Update", PhysicalResourceId=incoming)
        assert physical_id(update) == incoming
    # Never raises inside an except branch, whatever the event lacks.
    assert physical_id({"LogicalResourceId": "R"}) == "R"
