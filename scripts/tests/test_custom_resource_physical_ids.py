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
and the ``physical_id`` helper each of them carries is run here on real events. The
handlers that moved out of ``template.yaml``'s inline code into ``src/lambda/`` when
every function became an image kept that helper, and are held to the same rules.

Handlers built on ``crhelper`` choose their id differently, through the value their
create, update or poll function returns, and are covered at the end of this file.
"""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path
from typing import Any

import idp_common_carriers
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


def _packaged_helper_source(template: str, res: dict[str, Any]) -> str | None:
    """The handler module of a packaged function that carries the inline helper.

    The custom-resource functions that were inline in ``template.yaml`` moved to
    ``src/lambda/<name>/`` when every function became an image, and took their
    ``physical_id`` helper with them. They now import the vendored ``cfnresponse``,
    whose default is stable, but the helper is still what their every ``send``
    passes, so it is held to the same rules here.
    """
    directory = idp_common_carriers.function_code_dir(template, res)
    module = _handler_module(res)
    if directory is None or not module:
        return None
    path = directory / (module.replace(".", "/") + ".py")
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    helper = any(
        isinstance(n, ast.FunctionDef) and n.name == "physical_id" for n in tree.body
    )
    imports = any(
        (isinstance(n, ast.Import) and any(a.name == "cfnresponse" for a in n.names))
        or (isinstance(n, ast.ImportFrom) and n.module == "cfnresponse")
        for n in ast.walk(tree)
    )
    return text if helper and imports else None


def _handler_module(res: dict[str, Any]) -> str:
    """The handler's module: ``Handler``, else the image's ``ImageConfig.Command``
    or the python recipe's default ``index.handler``."""
    props = res.get("Properties") or {}
    handler = props.get("Handler")
    if not isinstance(handler, str):
        command = (props.get("ImageConfig") or {}).get("Command") or []
        handler = command[0] if command else "index.handler"
    return str(handler).rpartition(".")[0]


def _inline_functions() -> list[tuple[str, str, str]]:
    """(template, logical id, source) of each function importing cfnresponse whose
    code is inline, or packaged with the inline ``physical_id`` helper."""
    found = []
    for template in _templates():
        resources = load_template(template).get("Resources") or {}
        for lid, res in resources.items():
            if not isinstance(res, dict):
                continue
            code = _inline_code(res.get("Properties") or {})
            if isinstance(code, str) and "cfnresponse" in code:
                found.append((template, lid, code))
                continue
            if res.get("Type") in FUNCTION_TYPES:
                packaged = _packaged_helper_source(template, res)
                if packaged is not None:
                    found.append((template, lid, packaged))
    return found


FUNCTION_TYPES = ("AWS::Serverless::Function", "AWS::Lambda::Function")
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
    """The derivation is closed: every function whose inline code imports
    ``cfnresponse`` is found. The packaged handlers no longer import it: they answer
    through ``idp_common.cfn.custom_resource``, whose Update keeps the incoming id
    (``lib/idp_common_pkg/tests/unit/cfn/test_custom_resource.py``), and
    ``test_custom_resource_contract.py`` holds every one of them to it. So this list
    holds only inline code, and it is empty once the last inline handler is moved into
    a source directory."""
    expected = set()
    for template in _templates():
        for lid, res in (load_template(template).get("Resources") or {}).items():
            if isinstance(res, dict):
                code = _inline_code(res.get("Properties") or {})
                if isinstance(code, str) and "cfnresponse" in code:
                    expected.add((template, lid))
    assert {(t, lid) for t, lid, _c in INLINE} == expected
    assert not any(
        lid in {"TestSetBucketAutoDeleteFunction", "ConfigurationCopyFunction"}
        for _t, lid, _c in INLINE
    ), "a packaged handler imports cfnresponse again instead of the contract"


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


# --------------------------------------------------------------------------- #
# crhelper handlers
#
# A handler built on ``crhelper`` reports, as its physical id, what its create or
# update function returns, or with polling what its poll function returns when it
# finishes. crhelper keeps the incoming id only when that value is falsy, and
# generates ``<stack>_<logical id>_<8 random characters>`` when it is ``True``. So a
# poll function that finishes with ``return True`` reports a new id on every
# Update, and CloudFormation then deletes the old one. ``start_codebuild`` did that
# for ``Custom::CodeBuildRun``, ``Custom::DockerBuild`` and
# ``Custom::ECRRepositoryCleanup``, whose Delete empties the ECR repository.
#
# The rule asserted here is the narrow one the source can show: no function that
# reports the id returns a constant other than ``None`` or a string, or a local
# name bound only to such constants. A poll function returns ``None`` to poll
# again, so for a poller only a non-``None`` answer is the id. What it cannot see
# is a computed value that is ``True`` at run time (``return x > 0``) or an
# id that changes between runs while being a string; the behaviour of each
# handler on an Update is pinned by that handler's own suite. A content-derived
# id (``nested/workflows/src/engine_build``, the jar key) passes on purpose: it
# changes only when the jar does, and its Delete removes the jar it replaced.
# --------------------------------------------------------------------------- #


def _crhelper_handlers() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "*.py"],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    found = []
    for rel in out.split():
        name = Path(rel).name
        if name.startswith("test_") or "/tests/" in f"/{rel}":
            continue
        path = REPO / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        # Parsing every Python file in the repository is slow, and almost none can match.
        if "crhelper" not in text:
            continue
        tree = ast.parse(text)
        if any(
            isinstance(n, ast.ImportFrom) and n.module == "crhelper"
            for n in ast.walk(tree)
        ):
            found.append(rel)
    return found


CRHELPER = _crhelper_handlers()


def _decorated(tree: ast.AST, names: set[str]) -> list[ast.FunctionDef]:
    return [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef)
        and any(
            isinstance(d, ast.Attribute) and d.attr in names for d in n.decorator_list
        )
    ]


def _own_returns(func: ast.FunctionDef) -> list[ast.Return]:
    """The function's returns, not those of a function nested inside it."""
    found: list[ast.Return] = []
    stack: list[ast.AST] = list(func.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(node, ast.Return):
            found.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return found


def _constant_bindings(func: ast.FunctionDef) -> dict[str, list[Any]]:
    """Each local name to the constants assigned to it, or ``[...]`` when any
    assignment to it is not a constant (so it is not judged)."""
    out: dict[str, list[Any]] = {}
    for node in ast.walk(func):
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets, value = [node.target], node.value
        elif isinstance(node, ast.NamedExpr):
            targets, value = [node.target], node.value
        for target in targets:
            if isinstance(target, ast.Name):
                if isinstance(value, ast.Constant) and not isinstance(
                    node, ast.AugAssign
                ):
                    out.setdefault(target.id, []).append(value.value)
                else:
                    out.setdefault(target.id, []).append(...)
    return out


def _not_an_id(value: ast.expr | None, func: ast.FunctionDef) -> bool:
    """A returned value crhelper would not keep as an id: a constant other than
    ``None`` or a string, or a local name only ever bound to such constants."""

    def bad(constant: Any) -> bool:
        return constant is not None and not isinstance(constant, str)

    if isinstance(value, ast.Constant):
        return bad(value.value)
    if isinstance(value, ast.Name):
        bound = _constant_bindings(func).get(value.id, [...])
        return all(c is not ... and bad(c) for c in bound)
    return False


@pytest.mark.parametrize(
    "source",
    [
        "return True",
        "return 1",
        "done = True\n    return done",
        "done: bool = True\n    return done",
    ],
)
def test_the_rule_rejects_a_non_string_answer(source):
    """The guard itself can go red, on the spellings of 'finished' it judges."""
    func = ast.parse(f"def f(event, _):\n    {source}\n").body[0]
    assert isinstance(func, ast.FunctionDef)
    assert any(_not_an_id(r.value, func) for r in _own_returns(func))


@pytest.mark.parametrize(
    "source",
    [
        "return None",
        "return",
        'return event["PhysicalResourceId"]',
        "key = 'a'\n    return key",
        "return physical_id(event)",
    ],
)
def test_the_rule_accepts_an_id_or_poll_again(source):
    func = ast.parse(f"def f(event, _):\n    {source}\n").body[0]
    assert isinstance(func, ast.FunctionDef)
    assert not any(_not_an_id(r.value, func) for r in _own_returns(func))


def test_the_derivation_finds_the_crhelper_handlers():
    """Non-vacuity: the handler this rule was written for is among them.

    Three of the four it found went with the in-account builds whose images are now
    built at publish time: the decider's image-build handler, the data generator's
    build-run handler and the workflows stack's DMN engine build handler.
    """
    assert "src/lambda/start_codebuild/index.py" in CRHELPER
    assert len(CRHELPER) >= 1


@pytest.mark.parametrize("rel", CRHELPER)
def test_no_crhelper_handler_reports_a_non_string_as_its_id(rel):
    tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
    pollers = _decorated(tree, {"poll_create", "poll_update"})
    reporting = pollers or _decorated(tree, {"create", "update"})
    assert reporting, f"{rel} imports crhelper but registers no create or update"
    bad = [
        (func.name, ret.lineno)
        for func in reporting
        for ret in _own_returns(func)
        if _not_an_id(ret.value, func)
    ]
    assert not bad, (
        f"{rel}: {bad} return a non-string where crhelper reads the physical id; "
        "True makes it generate a new random id, so every Update reports a "
        "replacement and CloudFormation deletes the old id. Return the incoming "
        "PhysicalResourceId on Update and a stable id on Create"
    )
