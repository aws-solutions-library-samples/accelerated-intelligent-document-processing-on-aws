# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every custom-resource handler follows ``idp_common.cfn.custom_resource``.

The contract (``lib/idp_common_pkg/idp_common/cfn/custom_resource.py``) decides what a
Delete does from the owning stack's status, so that the Delete CloudFormation sends
when an update replaces, renames or rolls back a resource does not destroy state the
stack still uses. A handler that decides for itself bypasses that, so this file checks
every handler in the tree:

* The universe is derived: every ``Custom::*`` and ``AWS::CloudFormation::CustomResource``
  in every template ``scripts/discover_templates.sh cfn`` finds, resolved through its
  ``ServiceToken`` to the function that serves it, including a token passed into a
  nested stack as a parameter (``UpdateConfigurationFunctionArn``).
* A packaged handler (a ``CodeUri`` directory or an image source) imports the
  contract, and its entry function hands every custom-resource request to
  ``custom_resource.run`` (or, for a handler that dispatches Create and Update through
  ``crhelper``, the Delete to ``custom_resource.answer_delete``).
* The destructive-call gate: nothing a Delete reaches outside the contract's guarded
  callbacks calls a destructive API. Statically, that is three rules: no code in the
  handler's directory dispatches on ``"Delete"`` itself (no ``"Delete"`` constant, no
  ``crhelper`` ``@helper.delete``); no call whose name is destructive
  (:data:`DESTRUCTIVE_NAME`, :data:`DESTRUCTIVE_EXACT`) is reachable from the entry
  function's statements that run before the request reaches the contract; and none is
  made at module level. The contract then calls ``destroy`` or ``remove_created`` only
  in the rows of its table that say so, which its own suite
  (``lib/idp_common_pkg/tests/unit/cfn/test_custom_resource.py``) and each handler's
  suite test.
* No handler code compares a stack status with ``UPDATE_ROLLBACK_IN_PROGRESS``: the
  rollback Deletes arrive in ``UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS``, so a
  handler keyed on the first status alone treats them as ordinary cleanup Deletes.
  The rule is any ``UPDATE_ROLLBACK*`` status.
* No handler code calls ``DescribeStackResources``, which stops at 100 resources.

Two kinds of handler are checked differently, and neither is an exemption from the
rules above. The image bootstrap (``gate_premises.is_image_bootstrap``) is inline code
that may import only the standard library and boto3, so it carries its own copy of the
few lines it needs; its Delete does nothing in every row, which
``lib/idp_sdk/tests/unit/test_image_bootstrap_handler.py::TestContract`` tests row by row. And a
handler whose code is still inline in its template cannot import anything; it may only
be a function on the template conversion backlog
(``test_image_inventory.PENDING_IMAGE_CONVERSION``), and it is held to the contract the
moment that work moves it into a directory, because this file then finds it packaged.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import gate_premises
import idp_common_carriers
import pytest
import test_image_inventory
from gate_premises import load_template

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
CONTRACT_MODULE = "idp_common.cfn.custom_resource"
CONTRACT_SOURCE = REPO / "lib/idp_common_pkg/idp_common/cfn/custom_resource.py"
BOOTSTRAP_SOURCE = REPO / "lib/idp_sdk/idp_sdk/_core/image_bootstrap_handler.py"
ENTRY_CALLS = frozenset({"run", "answer_delete"})
CALLBACK_KEYWORDS = ("create", "update", "destroy", "remove_created")
CUSTOM_TYPES_PREFIX = "Custom::"
CUSTOM_TYPE = "AWS::CloudFormation::CustomResource"
FUNCTION_TYPES = ("AWS::Serverless::Function", "AWS::Lambda::Function")

#: A call is destructive when its name starts with one of these verbs (``delete_object``,
#: ``remove_feature_preset``, ``revokeAll``, ``unregister_feature``, ...). The rule reads
#: names, so it covers boto3 operations and the handler's own helpers alike.
DESTRUCTIVE_NAME = re.compile(
    r"^_*(?i:delete|remove|revoke|unregister|deregister|stop|purge|empty|detach|"
    r"terminate|disable|batch_delete|destroy)(_|[A-Z]|$)"
)
#: Destructive operations whose names do not say so: the first replaces a bucket's whole
#: notification configuration (an empty one removes every trigger), the second replaces
#: a user pool client's callback and logout URLs. The rule's reach stops at names:
#: an overwrite that resets state (``update_item`` setting a counter to zero,
#: ``put_parameter(Overwrite=True)``, ``update_gateway`` with fewer interceptors) is
#: not recognised as destructive, and is left to each handler's own suite.
DESTRUCTIVE_EXACT = frozenset(
    {"put_bucket_notification_configuration", "update_user_pool_client"}
)
#: The statuses a handler must not key on alone, and the call it must not make.
FORBIDDEN_STATUS = "UPDATE_ROLLBACK_IN_PROGRESS"
FORBIDDEN_CALL = "describe_stack_resources"


# --- the universe -------------------------------------------------------------------


@lru_cache(maxsize=1)
def templates() -> Tuple[str, ...]:
    out = subprocess.run(
        ["scripts/discover_templates.sh", "cfn"],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return tuple(line for line in out.split() if line)


@lru_cache(maxsize=None)
def _resources(template: str) -> Dict[str, Any]:
    return load_template(template).get("Resources") or {}


def _getatt_target(value: Any) -> Optional[str]:
    if isinstance(value, dict) and "Fn::GetAtt" in value:
        target = value["Fn::GetAtt"]
        target = target if isinstance(target, str) else target[0]
        return str(target).split(".")[0]
    return None


@lru_cache(maxsize=None)
def _parameter_sources(child: str) -> Dict[str, Tuple[str, str]]:
    """``parameter -> (parent template, function)`` for every nested-stack parameter a
    parent passes to ``child`` as ``!GetAtt <Function>.Arn``."""
    found: Dict[str, Tuple[str, str]] = {}
    for parent in templates():
        parent_dir = Path(parent).parent
        for body in _resources(parent).values():
            if (
                not isinstance(body, dict)
                or body.get("Type") != "AWS::CloudFormation::Stack"
            ):
                continue
            props = body.get("Properties") or {}
            nested = gate_premises.source_template_for(props.get("TemplateURL"))
            if nested is None or (parent_dir / nested).as_posix() != child:
                continue
            for name, value in (props.get("Parameters") or {}).items():
                target = _getatt_target(value)
                if target:
                    found[name] = (parent, target)
    return found


@lru_cache(maxsize=1)
def custom_resources() -> Tuple[Tuple[str, str, str, str], ...]:
    """``(template, logical id, function template, function logical id)`` for every
    custom resource; the function is ``?`` when the token cannot be resolved."""
    found = []
    for template in templates():
        for lid, body in _resources(template).items():
            if not isinstance(body, dict):
                continue
            kind = str(body.get("Type") or "")
            if not (kind.startswith(CUSTOM_TYPES_PREFIX) or kind == CUSTOM_TYPE):
                continue
            token = (body.get("Properties") or {}).get("ServiceToken")
            target = _getatt_target(token)
            if target:
                found.append((template, lid, template, target))
                continue
            ref = (
                token.get("Ref", token.get("Fn::Ref"))
                if isinstance(token, dict)
                else None
            )
            if ref:
                source = _parameter_sources(template).get(str(ref))
                if source:
                    found.append((template, lid, source[0], source[1]))
                    continue
            found.append((template, lid, template, "?"))
    return tuple(sorted(found))


def _function(template: str, lid: str) -> Dict[str, Any]:
    body = _resources(template).get(lid)
    return body if isinstance(body, dict) else {}


def _inline(body: Dict[str, Any]) -> bool:
    props = body.get("Properties") or {}
    code = props.get("Code")
    return "InlineCode" in props or (isinstance(code, dict) and "ZipFile" in code)


def _handler_module(body: Dict[str, Any]) -> str:
    props = body.get("Properties") or {}
    handler = props.get("Handler")
    if not isinstance(handler, str):
        command = (props.get("ImageConfig") or {}).get("Command") or []
        handler = command[0] if command else "index.handler"
    return str(handler)


@lru_cache(maxsize=1)
def backing_functions() -> Tuple[Tuple[str, str, str], ...]:
    """``(function template, function logical id, kind)``, kind being ``bootstrap``,
    ``inline`` or ``packaged``."""
    found = set()
    for _t, _lid, ftemplate, flid in custom_resources():
        body = _function(ftemplate, flid)
        if gate_premises.is_image_bootstrap(f"{ftemplate}#{flid}")[0]:
            kind = "bootstrap"
        elif _inline(body):
            kind = "inline"
        else:
            kind = "packaged"
        found.add((ftemplate, flid, kind))
    return tuple(sorted(found))


def packaged() -> List[Tuple[str, str]]:
    return [(t, f) for t, f, kind in backing_functions() if kind == "packaged"]


def handler_paths(template: str, lid: str) -> Tuple[Path, Path, str]:
    """``(code directory, entry module file, entry function name)``."""
    body = _function(template, lid)
    directory = idp_common_carriers.function_code_dir(template, body)
    code = (body.get("Properties") or {}).get("Code")
    if directory is None and isinstance(code, str):
        # AWS::Lambda::Function with a local path that the packager uploads.
        directory = (REPO / template).parent / code
    assert directory is not None, f"{template}:{lid} has no code directory"
    module, _, function = _handler_module(body).rpartition(".")
    return directory, directory / (module.replace(".", "/") + ".py"), function


def handler_sources(directory: Path) -> List[Path]:
    """The handler's own Python files: its directory, without tests."""
    found = []
    for path in sorted(directory.rglob("*.py")):
        rel = path.relative_to(directory).as_posix()
        name = path.name
        if (
            name.startswith("test_")
            or name == "conftest.py"
            or "/tests/" in f"/{rel}"
            or rel.startswith("tests/")
        ):
            continue
        found.append(path)
    return found


# --- source analysis -----------------------------------------------------------------


def _docstring_ids(tree: ast.AST) -> Set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                ids.add(id(body[0].value))
    return ids


def code_constants(tree: ast.AST) -> List[Tuple[int, str]]:
    """Every string constant in ``tree`` that is not a docstring."""
    skip = _docstring_ids(tree)
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in skip
    ]


def imports_contract(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(
            a.name == CONTRACT_MODULE for a in node.names
        ):
            return True
        if isinstance(node, ast.ImportFrom):
            if node.module == CONTRACT_MODULE:
                return True
            if node.module == "idp_common.cfn" and any(
                a.name == "custom_resource" for a in node.names
            ):
                return True
    return False


def _call_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return ""


def is_destructive(name: str) -> bool:
    return bool(DESTRUCTIVE_NAME.match(name)) or name in DESTRUCTIVE_EXACT


def _is_entry_call(call: ast.Call) -> bool:
    return _call_name(call) in ENTRY_CALLS and (
        not isinstance(call.func, ast.Attribute)
        or (
            isinstance(call.func.value, ast.Name)
            and call.func.value.id in ("custom_resource", "cr")
        )
    )


def _functions(tree: ast.Module) -> Dict[str, ast.AST]:
    found: Dict[str, ast.AST] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found[node.name] = node
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    found.setdefault(item.name, item)
    return found


def entry_routing(
    tree: ast.Module, entry: str
) -> Tuple[Optional[ast.stmt], List[ast.stmt], List[str]]:
    """``(the statement that hands the request to the contract, the statements before
    it, the names of the callbacks it passes)`` for the entry function."""
    function = _functions(tree).get(entry)
    assert isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)), (
        f"no {entry}()"
    )
    before: List[ast.stmt] = []
    for statement in function.body:
        calls = [
            n
            for n in ast.walk(statement)
            if isinstance(n, ast.Call) and _is_entry_call(n)
        ]
        if calls:
            names = []
            for call in calls:
                for keyword in call.keywords:
                    if keyword.arg in CALLBACK_KEYWORDS and isinstance(
                        keyword.value, ast.Name
                    ):
                        names.append(keyword.value.id)
                    elif keyword.arg in CALLBACK_KEYWORDS and isinstance(
                        keyword.value, ast.Attribute
                    ):
                        names.append(keyword.value.attr)
            return statement, before, names
        before.append(statement)
    return None, before, []


def _reachable_calls(
    roots: Iterable[ast.AST], functions: Dict[str, ast.AST], excluded: Set[str]
) -> List[Tuple[int, str]]:
    """Every call reachable from ``roots`` through the module's own functions, not
    descending into ``excluded`` (the contract's callbacks)."""
    seen: Set[str] = set()
    calls: List[Tuple[int, str]] = []
    pending = list(roots)
    while pending:
        node = pending.pop()
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Call):
                continue
            name = _call_name(sub)
            calls.append((sub.lineno, name))
            if name in functions and name not in excluded and name not in seen:
                seen.add(name)
                pending.append(functions[name])
    return calls


def _is_cfn_test(test: ast.AST) -> bool:
    return any(
        isinstance(n, ast.Call) and _call_name(n) == "is_custom_resource_event"
        for n in ast.walk(test)
    )


def _cfn_path(statements: List[ast.stmt], skip: Set[int]) -> List[ast.AST]:
    """Everything in ``statements`` a custom-resource request can run, recursively.

    ``if is_custom_resource_event(...)`` whose body ends in a ``return`` is the
    boundary: the request runs its body, and what follows serves other traffic. The
    negated guard, ``if not is_custom_resource_event(...)`` ending in a ``return``, is
    the mirror: its body serves other traffic, and the request runs what follows. A
    guard whose body does not return is no boundary; the request runs both. ``skip``
    is unused and kept for the call sites."""
    roots: List[ast.AST] = []
    for index, statement in enumerate(statements):
        if isinstance(statement, ast.If) and _is_cfn_test(statement.test):
            returns = bool(statement.body) and isinstance(
                statement.body[-1], ast.Return
            )
            negated = isinstance(statement.test, ast.UnaryOp) and isinstance(
                statement.test.op, ast.Not
            )
            roots.append(statement.test)
            if returns and not negated:
                return roots + _cfn_path(statement.body, skip)
            if returns and negated:
                return roots + _cfn_path(
                    statement.orelse + statements[index + 1 :], skip
                )
            roots += _cfn_path(statement.body + statement.orelse, skip)
            continue
        children = [
            getattr(statement, name)
            for name in ("body", "orelse", "finalbody", "handlers")
            if isinstance(getattr(statement, name, None), list)
        ]
        if children and not isinstance(statement, (ast.FunctionDef, ast.ClassDef)):
            # the statement's own expressions (a with's items, a try's handlers' types)
            for field_name, value in ast.iter_fields(statement):
                if field_name in ("body", "orelse", "finalbody", "handlers"):
                    continue
                if isinstance(value, ast.AST):
                    roots.append(value)
                elif isinstance(value, list):
                    roots += [v for v in value if isinstance(v, ast.AST)]
            for block in children:
                inner = [b for b in block if isinstance(b, ast.stmt)]
                for handler in [b for b in block if isinstance(b, ast.ExceptHandler)]:
                    inner += handler.body
                roots += _cfn_path(inner, skip)
            continue
        roots.append(statement)
    return roots


def _sibling_functions(
    directory: Optional[Path], tree: ast.Module
) -> Dict[str, ast.AST]:
    """Functions the module imports from sibling files of its directory, by the name
    the module calls them (``from helpers import wipe``, ``helpers.wipe``)."""
    found: Dict[str, ast.AST] = {}
    if directory is None:
        return found
    for node in tree.body:
        modules: List[Tuple[str, Optional[str], Optional[List[ast.alias]]]] = []
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules.append((node.module, None, node.names))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                modules.append((alias.name, alias.asname or alias.name, None))
        for module, bound, names in modules:
            path = directory / (module.replace(".", "/") + ".py")
            if not path.is_file():
                continue
            sibling = _functions(ast.parse(path.read_text(encoding="utf-8")))
            # The whole table, so a sibling function's own helpers are followed.
            for name, fn in sibling.items():
                found.setdefault(name, fn)
                if names is None:
                    found[f"{bound}.{name}"] = fn
            for alias in names or []:
                if alias.name in sibling:
                    found[alias.asname or alias.name] = sibling[alias.name]
    return found


def unguarded_destructive_calls(
    source: str, entry: str, directory: Optional[Path] = None
) -> List[Tuple[int, str]]:
    """Destructive calls a Delete reaches without passing through the contract: from
    anywhere in the entry function a custom-resource request runs (before, after or
    around the call to the contract), through the module's own functions and those it
    imports from its own directory. A callback handed to the contract is a name in
    the call's keywords, not a call, so it is not followed from there; the same
    function called directly is."""
    tree = ast.parse(source)
    functions = {**_sibling_functions(directory, tree), **_functions(tree)}
    entry_fn = _functions(tree).get(entry)
    assert isinstance(entry_fn, (ast.FunctionDef, ast.AsyncFunctionDef))
    roots = _cfn_path(entry_fn.body, set())
    found = [
        (line, name)
        for line, name in _reachable_calls(roots, functions, set())
        if is_destructive(name)
    ]
    # Module-level statements run on every cold start, whatever the request.
    module_level = [
        n
        for n in tree.body
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]
    found += [
        (line, name)
        for line, name in _reachable_calls(module_level, {}, set())
        if is_destructive(name)
    ]
    return sorted(set(found))


_LOGGING_CALLS = frozenset(
    {"debug", "info", "warning", "error", "exception", "log", "print"}
)


def _inside_logging(node: ast.AST, parents: Dict[ast.AST, ast.AST]) -> bool:
    while node in parents:
        node = parents[node]
        if isinstance(node, ast.Call) and _call_name(node) in _LOGGING_CALLS:
            return True
    return False


def self_dispatch_sites(source: str) -> List[str]:
    """Where code could decide on a Delete itself: a ``"Delete"`` constant in any case,
    the ``RequestType`` key read anywhere but in a log line (with ``run`` doing the
    dispatch, a handler has no reason to read it), or a ``crhelper``
    ``@<helper>.delete`` decorator."""
    tree = ast.parse(source)
    parents = {
        child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
    }
    skip = _docstring_ids(tree)
    sites = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        if id(node) in skip:
            continue
        if node.value.lower() == "delete":
            sites.append(f"line {node.lineno}: {node.value!r}")
        elif node.value == "RequestType" and not _inside_logging(node, parents):
            sites.append(f"line {node.lineno}: reads 'RequestType'")
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                target = (
                    decorator.func if isinstance(decorator, ast.Call) else decorator
                )
                if isinstance(target, ast.Attribute) and target.attr == "delete":
                    sites.append(f"line {node.lineno}: @{ast.unparse(target)}")
    return sites


def forbidden_status_sites(source: str) -> List[int]:
    return [
        line
        for line, value in code_constants(ast.parse(source))
        if value == FORBIDDEN_STATUS
    ]


def forbidden_call_sites(source: str) -> List[int]:
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and _call_name(node) == FORBIDDEN_CALL
    ]


def _inline_code(template: str, lid: str) -> str:
    props = _function(template, lid).get("Properties") or {}
    code = props.get("InlineCode")
    if code is None:
        code = (props.get("Code") or {}).get("ZipFile")
    return code if isinstance(code, str) else ""


def every_handler_source() -> List[Tuple[str, str]]:
    """``(name, source)`` of all handler code in the tree, the contract included."""
    found = [
        (
            str(CONTRACT_SOURCE.relative_to(REPO)),
            CONTRACT_SOURCE.read_text(encoding="utf-8"),
        ),
        (
            str(BOOTSTRAP_SOURCE.relative_to(REPO)),
            BOOTSTRAP_SOURCE.read_text(encoding="utf-8"),
        ),
    ]
    for template, lid, kind in backing_functions():
        if kind == "inline":
            found.append((f"{template}:{lid}", _inline_code(template, lid)))
        elif kind == "packaged":
            directory, _entry, _fn = handler_paths(template, lid)
            for path in handler_sources(directory):
                found.append(
                    (str(path.relative_to(REPO)), path.read_text(encoding="utf-8"))
                )
    return sorted(set(found))


# --- the grants a handler's contract needs ---------------------------------------------


def _branches(value: Any) -> List[Any]:
    """Both legs of an ``Fn::If`` (recursively), or the value itself."""
    if (
        isinstance(value, dict)
        and "Fn::If" in value
        and isinstance(value["Fn::If"], list)
    ):
        _condition, yes, no = value["Fn::If"]
        return _branches(yes) + _branches(no)
    return [value]


def _statements_of_document(document: Any) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    for doc in _branches(document):
        if not isinstance(doc, dict):
            continue
        statements = doc.get("Statement")
        statements = statements if isinstance(statements, list) else [statements]
        for statement in statements:
            for leg in _branches(statement):
                if isinstance(leg, dict) and leg.get("Effect") == "Allow":
                    found.append(leg)
    return found


def granted_statements(template: str, lid: str) -> List[Dict[str, Any]]:
    """Every Allow statement the function's role carries: SAM ``Policies`` items, its
    ``Role``'s inline policies, and any ``AWS::IAM::Policy`` attached to that role."""
    resources = _resources(template)
    props = (resources.get(lid) or {}).get("Properties") or {}
    found: List[Dict[str, Any]] = []
    for item in props.get("Policies") or []:
        for leg in _branches(item):
            if isinstance(leg, dict) and "Statement" in leg:
                found += _statements_of_document(leg)
    role = _getatt_target(props.get("Role"))
    role_name = role or f"{lid}Role"
    if role and isinstance(resources.get(role), dict):
        for policy in (resources[role].get("Properties") or {}).get("Policies") or []:
            for leg in _branches(policy):
                if isinstance(leg, dict):
                    found += _statements_of_document(leg.get("PolicyDocument"))
    for body in resources.values():
        if not isinstance(body, dict) or body.get("Type") != "AWS::IAM::Policy":
            continue
        roles = (body.get("Properties") or {}).get("Roles") or []
        if any(
            isinstance(r, dict) and r.get("Ref", r.get("Fn::Ref")) == role_name
            for r in roles
        ):
            found += _statements_of_document(
                (body.get("Properties") or {}).get("PolicyDocument")
            )
    return found


def _nested_logical_id(parent: str, child: str) -> Optional[str]:
    """The logical id of the ``AWS::CloudFormation::Stack`` in ``parent`` whose
    template is ``child``."""
    for name, body in _resources(parent).items():
        if (
            not isinstance(body, dict)
            or body.get("Type") != "AWS::CloudFormation::Stack"
        ):
            continue
        nested = gate_premises.source_template_for(
            (body.get("Properties") or {}).get("TemplateURL")
        )
        if nested is not None and (Path(parent).parent / nested).as_posix() == child:
            return name
    return None


def _names_the_stack(resource: Any, function_template: str, served: str) -> bool:
    """A resource expression naming the stack that holds the served resource: the
    function's own (``AWS::StackId`` or ``stack/${AWS::StackName}/``) when the resource
    is in its template, otherwise the nested stack's
    (``stack/${AWS::StackName}-<NestedLogicalId>-``)."""
    nested = (
        None
        if served == function_template
        else _nested_logical_id(function_template, served)
    )
    for leg in _branches(resource):
        for item in leg if isinstance(leg, list) else [leg]:
            text = str(item)
            if nested is None:
                if (
                    isinstance(item, dict)
                    and item.get("Ref", item.get("Fn::Ref")) == "AWS::StackId"
                ):
                    return True
                if ":stack/${AWS::StackName}/" in text:
                    return True
            elif f":stack/${{AWS::StackName}}-{nested}-" in text:
                return True
    return False


def served_templates(template: str, lid: str) -> Set[str]:
    """The templates holding the custom resources this function serves."""
    return {t for t, _r, ft, f in custom_resources() if (ft, f) == (template, lid)}


def granted_stack_actions(
    template: str, lid: str, served: Optional[str] = None
) -> Set[str]:
    """The CloudFormation actions granted on the stack holding ``served`` (by default
    the function's own)."""
    served = served or template
    actions: Set[str] = set()
    for statement in granted_statements(template, lid):
        if not _names_the_stack(statement.get("Resource"), template, served):
            continue
        listed = statement.get("Action")
        actions.update([listed] if isinstance(listed, str) else list(listed or []))
    return actions


def needed_stack_actions(source: str, entry: str) -> Set[str]:
    """What the contract calls for this handler: DescribeStacks always (a failed Create
    or Update during a rollback is answered by status), and ListStackResources when a
    ``destroy`` callback runs under the rename-aware cleanup (the default)."""
    tree = ast.parse(source)
    routing, _before, _callbacks = entry_routing(tree, entry)
    needed = {"cloudformation:DescribeStacks"}
    for call in (
        [n for n in ast.walk(routing) if isinstance(n, ast.Call) and _is_entry_call(n)]
        if routing
        else []
    ):
        assert all(k.arg is not None for k in call.keywords), (
            "the contract call passes **keywords, which this gate cannot read; name "
            "each callback"
        )
    for call in (
        [n for n in ast.walk(routing) if isinstance(n, ast.Call) and _is_entry_call(n)]
        if routing
        else []
    ):
        keywords = {k.arg: k.value for k in call.keywords}
        destroy = keywords.get("destroy")
        callbacks = (
            [destroy]
            if destroy is not None
            and not (isinstance(destroy, ast.Constant) and destroy.value is None)
            else []
        )
        cleanup = keywords.get("update_cleanup")
        fixed = isinstance(cleanup, ast.Attribute) and cleanup.attr in (
            "KEEP",
            "DESTROY",
        )
        if callbacks and not fixed:
            needed.add("cloudformation:ListStackResources")
    return needed


PACKAGED = packaged()
PACKAGED_IDS = [f"{t}:{f}" for t, f in PACKAGED]
SOURCES = every_handler_source()
SOURCE_IDS = [name for name, _s in SOURCES]


# --- the derivation -------------------------------------------------------------------


def test_every_custom_resource_resolves_to_a_function():
    unresolved = [f"{t}:{lid}" for t, lid, _ft, f in custom_resources() if f == "?"]
    assert not unresolved, f"cannot resolve the ServiceToken of {unresolved}"
    missing = [
        f"{t}:{lid} -> {f}"
        for t, lid, ft, f in custom_resources()
        if _function(ft, f).get("Type") not in FUNCTION_TYPES
    ]
    assert not missing, f"ServiceToken names no function: {missing}"


def test_the_derivation_finds_the_handlers_it_must():
    """Non-vacuity: the gate below parametrizes over this, so an empty or truncated
    derivation would pass it silently."""
    lids = {lid for _t, lid, _ft, _f in custom_resources()}
    assert {
        "TestSetBucketAutoDeleteG2",
        "InitializeConcurrencyTableCustomResourceG2",
        "UpdateDefaultConfigG2",
        "WebUIDeployment",
        "ImageBootstrap",
    } <= lids
    functions = {f for _t, f in PACKAGED}
    assert {
        "InitializeConcurrencyTableLambda",
        "UpdateConfigurationFunction",
        "WebUIDeployerFunction",
        "UiDeployerFunction",
    } <= functions
    assert any(kind == "bootstrap" for _t, _f, kind in backing_functions())


def test_an_inline_handler_is_only_one_still_awaiting_conversion():
    """Inline code cannot import the contract. The only inline handlers allowed are the
    image bootstrap and functions the template conversion has not reached yet."""
    pending = test_image_inventory.PENDING_IMAGE_CONVERSION
    stray = [
        f"{t}:{f}"
        for t, f, kind in backing_functions()
        if kind == "inline" and f not in pending.get(t, frozenset())
    ]
    assert not stray, (
        f"{stray} serve custom resources from inline code; move each into a source "
        "directory and build it on idp_common.cfn.custom_resource"
    )


# --- the contract, per handler ------------------------------------------------------------


@pytest.mark.parametrize("template,lid", PACKAGED, ids=PACKAGED_IDS)
def test_the_handler_imports_the_contract_and_routes_through_it(template, lid):
    _directory, entry_file, entry = handler_paths(template, lid)
    tree = ast.parse(entry_file.read_text(encoding="utf-8"))
    assert imports_contract(tree), (
        f"{entry_file.relative_to(REPO)} does not import {CONTRACT_MODULE}"
    )
    routing, _before, callbacks = entry_routing(tree, entry)
    assert routing is not None, (
        f"{entry_file.relative_to(REPO)}:{entry}() never hands the request to "
        "custom_resource.run or custom_resource.answer_delete"
    )
    # run() needs at least its create callback; answer_delete may pass none (a Delete
    # that removes nothing in any row).
    delete_only = any(
        isinstance(n, ast.Call) and _call_name(n) == "answer_delete"
        for n in ast.walk(routing)
    )
    assert callbacks or delete_only, (
        f"{entry_file.relative_to(REPO)}:{entry}() passes no named callback"
    )


@pytest.mark.parametrize("template,lid", PACKAGED, ids=PACKAGED_IDS)
def test_nothing_in_the_handler_decides_on_a_delete_itself(template, lid):
    directory, _entry, _fn = handler_paths(template, lid)
    sites = {
        str(path.relative_to(REPO)): self_dispatch_sites(
            path.read_text(encoding="utf-8")
        )
        for path in handler_sources(directory)
    }
    sites = {k: v for k, v in sites.items() if v}
    assert not sites, (
        f"{sites}: a Delete is dispatched by the contract alone; pass destroy= and "
        "remove_created= to custom_resource.run instead"
    )


@pytest.mark.parametrize("template,lid", PACKAGED, ids=PACKAGED_IDS)
def test_no_destructive_call_is_reachable_outside_the_guarded_callbacks(template, lid):
    _directory, entry_file, entry = handler_paths(template, lid)
    found = unguarded_destructive_calls(
        entry_file.read_text(encoding="utf-8"), entry, entry_file.parent
    )
    assert not found, (
        f"{entry_file.relative_to(REPO)}: {found} run for a Delete before the "
        "contract decides; move them into the destroy or remove_created callback"
    )


@pytest.mark.parametrize("template,lid", PACKAGED, ids=PACKAGED_IDS)
def test_the_handler_is_granted_what_its_contract_reads(template, lid):
    """A missing grant is silent: the status reads as unknown and a real stack delete
    becomes "keep". So the grant is tied to what the handler passes the contract."""
    _directory, entry_file, entry = handler_paths(template, lid)
    needed = needed_stack_actions(entry_file.read_text(encoding="utf-8"), entry)
    served = served_templates(template, lid)
    assert served
    for stack in sorted(served):
        missing = sorted(needed - granted_stack_actions(template, lid, stack))
        assert not missing, (
            f"{template}:{lid} needs {missing} on the stack of {stack}, which holds a "
            "resource it serves (idp_common.cfn reads that stack's status, and its "
            "resources for the rename-aware cleanup)"
        )


@pytest.mark.parametrize("template,lid", PACKAGED, ids=PACKAGED_IDS)
def test_no_handler_overrides_the_rename_aware_cleanup_with_destroy(template, lid):
    """DESTROY in UPDATE_COMPLETE_CLEANUP_IN_PROGRESS destroys what a renamed successor
    adopted; a handler chooses KEEP or the default, never DESTROY."""
    _directory, entry_file, _entry = handler_paths(template, lid)
    tree = ast.parse(entry_file.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "update_cleanup":
            assert not (
                isinstance(node.value, ast.Attribute) and node.value.attr == "DESTROY"
            ), f"{entry_file.relative_to(REPO)} passes update_cleanup=DESTROY"


@pytest.mark.parametrize("name,source", SOURCES, ids=SOURCE_IDS)
def test_no_handler_keys_on_update_rollback_in_progress_alone(name, source):
    lines = forbidden_status_sites(source)
    assert not lines, (
        f"{name} compares with {FORBIDDEN_STATUS} at lines {lines}. Rollback Deletes "
        "arrive in UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS; test for any "
        "UPDATE_ROLLBACK* status (custom_resource.in_rollback)."
    )


@pytest.mark.parametrize("name,source", SOURCES, ids=SOURCE_IDS)
def test_no_handler_calls_describe_stack_resources(name, source):
    lines = forbidden_call_sites(source)
    assert not lines, (
        f"{name} calls DescribeStackResources at lines {lines}; it stops at 100 "
        "resources. Use ListStackResources, paginated, or DescribeStacks."
    )


def test_the_sources_include_every_kind():
    names = " ".join(SOURCE_IDS)
    assert "custom_resource.py" in names and "image_bootstrap_handler.py" in names
    # One code directory can serve several templates (the upgrade neutraliser serves
    # the main stack and every extension stack), so compare distinct directories.
    directories = {handler_paths(t, f)[0] for t, f in PACKAGED}
    assert len(SOURCES) > len(directories)


# --- each rule can fail ---------------------------------------------------------------


_GUARDED = """
from idp_common.cfn import custom_resource
def wipe(request):
    s3.delete_object(Bucket="b", Key="k")
def handler(event, context):
    return custom_resource.run(event, context, create=make, destroy=wipe)
"""

_BEFORE = """
from idp_common.cfn import custom_resource
def tidy():
    ssm.delete_parameter(Name="n")
def handler(event, context):
    tidy()
    return custom_resource.run(event, context, create=make)
"""

_MIXED = """
from idp_common.cfn import custom_resource
def revoke_everything():
    pass
def handler(event, context):
    if custom_resource.is_custom_resource_event(event):
        return custom_resource.run(event, context, create=make)
    return revoke_everything()
"""

_SELF = """
def handler(event, context):
    if event["RequestType"] == "Delete":
        table.delete_item(Key={})
"""

_CRHELPER = """
@helper.delete
def gone(event, context):
    pass
"""


def test_the_destructive_rule_passes_a_guarded_callback_and_a_non_cfn_branch():
    assert unguarded_destructive_calls(_GUARDED, "handler") == []
    assert unguarded_destructive_calls(_MIXED, "handler") == []


def test_the_destructive_rule_finds_a_call_before_the_contract():
    assert unguarded_destructive_calls(_BEFORE, "handler") == [(4, "delete_parameter")]


def test_the_destructive_rule_finds_module_level_calls():
    assert unguarded_destructive_calls(
        "s3.delete_bucket(Bucket='b')\ndef handler(e, c):\n    return custom_resource.run(e, c, create=f)\n",
        "handler",
    ) == [(1, "delete_bucket")]


def test_the_self_dispatch_rule_finds_a_delete_branch_and_a_crhelper_decorator():
    assert sorted(self_dispatch_sites(_SELF)) == [
        "line 3: 'Delete'",
        "line 3: reads 'RequestType'",
    ]
    assert self_dispatch_sites(_CRHELPER) == ["line 3: @helper.delete"]
    assert self_dispatch_sites('"""Delete"""\nx = "Deleted"\n') == []


def test_the_status_rule_ignores_docstrings_and_finds_code():
    assert forbidden_status_sites('"""UPDATE_ROLLBACK_IN_PROGRESS"""\n') == []
    assert forbidden_status_sites(
        'if s == "UPDATE_ROLLBACK_IN_PROGRESS":\n    pass\n'
    ) == [1]


def test_the_describe_stack_resources_rule_finds_the_call():
    assert forbidden_call_sites("cfn.describe_stack_resources(StackName=s)\n") == [1]


def test_the_routing_rule_needs_a_contract_call():
    tree = ast.parse("def handler(e, c):\n    return other(e)\n")
    assert entry_routing(tree, "handler")[0] is None
    tree = ast.parse(_GUARDED)
    routing, before, callbacks = entry_routing(tree, "handler")
    assert routing is not None and before == [] and callbacks == ["make", "wipe"]


@pytest.mark.parametrize(
    "name,expected",
    [
        ("delete_object", True),
        ("deleteItem", True),
        ("remove_feature_config_preset", True),
        ("_revoke_all", True),
        ("unregisterFeature", True),
        ("stop_ingestion_job", True),
        ("put_bucket_notification_configuration", True),
        ("update_user_pool_client", True),
        ("put_item", False),
        ("describe_stacks", False),
        ("deleted_count", False),
        ("stopwatch", False),
    ],
)
def test_the_destructive_names(name, expected):
    assert is_destructive(name) is expected


_GRANTS = {
    "AWSTemplateFormatVersion": "2010-09-09",
    "Resources": {
        "Fn": {
            "Type": "AWS::Serverless::Function",
            "Properties": {
                "Policies": [
                    {
                        "Statement": [
                            {
                                "Effect": "Allow",
                                "Action": ["cloudformation:DescribeStacks"],
                                "Resource": {"Ref": "AWS::StackId"},
                            }
                        ]
                    }
                ]
            },
        }
    },
}


def test_the_grant_rule_reads_what_the_handler_passes():
    run_destroy = "def handler(e, c):\n    return custom_resource.run(e, c, create=f, destroy=g)\n"
    run_keep = (
        "def handler(e, c):\n    return custom_resource.run(e, c, create=f, destroy=g, "
        "update_cleanup=custom_resource.DeleteAction.KEEP)\n"
    )
    run_none = "def handler(e, c):\n    return custom_resource.run(e, c, create=f, remove_created=None)\n"
    assert needed_stack_actions(run_destroy, "handler") == {
        "cloudformation:DescribeStacks",
        "cloudformation:ListStackResources",
    }
    assert needed_stack_actions(run_keep, "handler") == {
        "cloudformation:DescribeStacks"
    }
    assert needed_stack_actions(run_none, "handler") == {
        "cloudformation:DescribeStacks"
    }


def test_the_grant_rule_reads_a_sam_policy_on_the_stack(monkeypatch):
    monkeypatch.setattr(
        sys.modules[__name__], "_resources", lambda t: _GRANTS["Resources"]
    )
    assert granted_stack_actions("t", "Fn") == {"cloudformation:DescribeStacks"}


def test_the_grant_rule_refuses_the_parent_stack_for_a_nested_resource():
    """UpdateConfigurationFunction serves resources in the pattern stack; a grant on
    the root stack alone would be denied at run time."""
    actions = granted_stack_actions(
        "template.yaml", "UpdateConfigurationFunction", "patterns/unified/template.yaml"
    )
    assert "cloudformation:DescribeStacks" in actions
    assert not _names_the_stack(
        {"Ref": "AWS::StackId"}, "template.yaml", "patterns/unified/template.yaml"
    )
    assert _names_the_stack(
        {
            "Fn::Sub": "arn:x:cloudformation:r:a:stack/${AWS::StackName}-PATTERNSTACK-*/*"
        },
        "template.yaml",
        "patterns/unified/template.yaml",
    )


def test_the_grant_rule_refuses_keywords_it_cannot_read():
    with pytest.raises(AssertionError, match="keywords"):
        needed_stack_actions(
            "def handler(e, c):\n    return custom_resource.run(e, c, **CALLBACKS)\n",
            "handler",
        )


_AFTER = """
from idp_common.cfn import custom_resource
def handler(event, context):
    answer = custom_resource.run(event, context, create=make)
    s3.delete_bucket(Bucket="b")
    return answer
"""

_AROUND = """
from idp_common.cfn import custom_resource
def handler(event, context):
    try:
        with lock():
            return custom_resource.run(event, context, create=make)
    finally:
        table.delete_item(Key={})
"""

_CALLBACK_CALLED = """
from idp_common.cfn import custom_resource
def wipe(request):
    s3.delete_object(Bucket="b", Key="k")
def handler(event, context):
    wipe(None)
    return custom_resource.run(event, context, create=make, destroy=wipe)
"""


def test_the_destructive_rule_sees_a_callback_called_directly():
    assert unguarded_destructive_calls(_CALLBACK_CALLED, "handler") == [
        (4, "delete_object")
    ]


_SIBLING = """
from idp_common.cfn import custom_resource
from helpers import tidy
def handler(event, context):
    tidy()
    return custom_resource.run(event, context, create=make)
"""


def test_the_destructive_rule_sees_a_call_after_or_around_the_contract():
    assert unguarded_destructive_calls(_AFTER, "handler") == [(5, "delete_bucket")]
    assert unguarded_destructive_calls(_AROUND, "handler") == [(8, "delete_item")]


def test_the_destructive_rule_follows_a_helper_in_a_sibling_file(tmp_path):
    (tmp_path / "helpers.py").write_text(
        "def tidy():\n    ssm.delete_parameter(Name='n')\n"
    )
    assert unguarded_destructive_calls(_SIBLING, "handler", tmp_path) == [
        (2, "delete_parameter")
    ]


@pytest.mark.parametrize(
    "code",
    [
        'if event["RequestType"].lower() == "delete":\n    pass\n',
        'if event["RequestType"] not in ("Create", "Update"):\n    pass\n',
        'if event.get("RequestType", "").startswith("Del"):\n    pass\n',
    ],
    ids=["lowercase", "not-create-or-update", "startswith"],
)
def test_the_self_dispatch_rule_sees_other_spellings(code):
    assert self_dispatch_sites(code)


def test_reading_the_request_type_in_a_log_line_is_allowed():
    assert self_dispatch_sites('logger.info("%s", event.get("RequestType"))\n') == []


_NEGATED = """
from idp_common.cfn import custom_resource
def handler(event, context):
    if not custom_resource.is_custom_resource_event(event):
        return api(event)
    table.delete_item(Key={})
    return custom_resource.run(event, context, create=make)
"""

_NEGATED_API = """
from idp_common.cfn import custom_resource
def handler(event, context):
    if not custom_resource.is_custom_resource_event(event):
        return revoke_everything(event)
    return custom_resource.run(event, context, create=make)
"""

_NON_RETURNING_GUARD = """
from idp_common.cfn import custom_resource
def handler(event, context):
    if custom_resource.is_custom_resource_event(event):
        log(event)
    table.delete_item(Key={})
    return custom_resource.run(event, context, create=make)
"""

_SIBLING_PRIVATE = """
from idp_common.cfn import custom_resource
from helpers import tidy
def handler(event, context):
    tidy()
    return custom_resource.run(event, context, create=make)
"""


def test_the_destructive_rule_reads_a_guard_by_its_polarity_and_its_return():
    assert unguarded_destructive_calls(_NEGATED, "handler") == [(6, "delete_item")]
    assert unguarded_destructive_calls(_NON_RETURNING_GUARD, "handler") == [
        (6, "delete_item")
    ]
    # The router shape every handler with other traffic uses passes.
    assert unguarded_destructive_calls(_MIXED, "handler") == []
    # So does the negated one: its body serves other traffic, however destructive.
    assert unguarded_destructive_calls(_NEGATED_API, "handler") == []


def test_the_destructive_rule_follows_a_sibling_helpers_own_helpers(tmp_path):
    (tmp_path / "helpers.py").write_text(
        "def tidy():\n    _really()\ndef _really():\n    ssm.delete_parameter(Name='n')\n"
    )
    assert unguarded_destructive_calls(_SIBLING_PRIVATE, "handler", tmp_path) == [
        (4, "delete_parameter")
    ]


# --- the rename convention ---------------------------------------------------------------

RENAMES = REPO / "terraform" / "translator" / "renames.yaml"


def _template_of_identity(identity: str) -> Tuple[Optional[str], str]:
    """``(template, logical id)`` for a ``renames.yaml`` identity: nested-stack logical
    ids from the main template down, then the resource's logical id."""
    *path, lid = identity.split("/")
    template: Optional[str] = "template.yaml"
    for stack in path:
        body = _resources(template).get(stack) if template else None
        nested = (
            gate_premises.source_template_for(
                (body.get("Properties") or {}).get("TemplateURL")
            )
            if isinstance(body, dict)
            else None
        )
        template = (
            (Path(template).parent / nested).as_posix() if nested and template else None
        )
    return template, lid


def rename_convention_breaks(entries: List[Dict[str, Any]]) -> List[str]:
    """Renames the contract would misread as removals.

    For the generic ``AWS::CloudFormation::CustomResource`` type, a cleanup Delete is
    read as a rename only when a successor holds the same base physical id or its
    logical id extends the old one. So a rename of such a resource whose handler has
    a ``destroy`` callback under the default cleanup must keep the old logical id as
    a prefix of the new one (``Resource`` to ``ResourceG2``), or the old resource's
    Delete destroys what the new one adopted.
    """
    breaks = []
    for entry in entries:
        old, new = str(entry.get("from", "")), str(entry.get("to", ""))
        template, new_lid = _template_of_identity(new)
        old_lid = old.split("/")[-1]
        if not template:
            continue
        body = _resources(template).get(new_lid)
        if not isinstance(body, dict) or body.get("Type") != CUSTOM_TYPE:
            continue
        served = [
            (ft, f)
            for t, lid, ft, f in custom_resources()
            if (t, lid) == (template, new_lid)
        ]
        for ftemplate, flid in served:
            if (ftemplate, flid, "packaged") not in backing_functions():
                continue
            _directory, entry_file, entry_fn = handler_paths(ftemplate, flid)
            needed = needed_stack_actions(
                entry_file.read_text(encoding="utf-8"), entry_fn
            )
            destroys = "cloudformation:ListStackResources" in needed
            from idp_common.cfn.custom_resource import generation_base

            follows = new_lid.startswith(old_lid) or (
                generation_base(new_lid) == generation_base(old_lid)
            )
            if destroys and not follows:
                breaks.append(
                    f"{old} -> {new}: {new_lid} does not extend {old_lid}, and "
                    f"{ftemplate}:{flid} destroys under the default cleanup"
                )
    return breaks


def _renames() -> List[Dict[str, Any]]:
    import yaml

    return (yaml.safe_load(RENAMES.read_text(encoding="utf-8")) or {}).get(
        "renames"
    ) or []


def test_every_rename_of_a_generic_custom_resource_keeps_the_old_name_as_a_prefix():
    breaks = rename_convention_breaks(_renames())
    assert not breaks, (
        f"{breaks}: give the new logical id the old one as a prefix (the G2 "
        "convention), or have the handler name its state in its physical id"
    )


def test_the_rename_convention_rule_fails_a_rename_that_drops_the_prefix():
    """The real templates, a synthetic entry: StartWebIngestionJobG2 is generic-typed and
    its handler destroys under the default cleanup."""
    lid = "StartWebIngestionJobG2"
    assert _template_of_identity(f"DOCUMENTKB/{lid}") == (
        "nested/bedrockkb/template.yaml",
        lid,
    )
    ok = [{"from": "DOCUMENTKB/StartWeb", "to": f"DOCUMENTKB/{lid}"}]
    bad = [{"from": "DOCUMENTKB/WebIngestionJob", "to": f"DOCUMENTKB/{lid}"}]
    assert rename_convention_breaks(ok) == []
    assert rename_convention_breaks(bad), "a rename dropping the prefix must fail"
    # The next generation replaces the suffix rather than extending the id.
    older = [{"from": "DOCUMENTKB/StartWebIngestionJobG1x", "to": f"DOCUMENTKB/{lid}"}]
    generation = [
        {"from": "DOCUMENTKB/StartWebIngestionJobG3", "to": f"DOCUMENTKB/{lid}"}
    ]
    assert rename_convention_breaks(generation) == []
    assert rename_convention_breaks(older), "a different base must still fail"
    # A typed custom resource is recognised by its type, so any name passes.
    typed = [{"from": "OldDashboard", "to": "MergedDashboardG2"}]
    assert rename_convention_breaks(typed) == []
