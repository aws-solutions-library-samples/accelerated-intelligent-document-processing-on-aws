# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every function's Cognito grants match the Cognito calls its code can make.

A Lambda function that calls Amazon Cognito user pools (``cognito-idp``) without a
grant fails at runtime with an access-denied error, and a grant for a call its code
never makes is privilege it does not need. Neither shows up in any offline check
unless something compares the two, so this module does, for every function in every
template.

Which functions are checked
---------------------------

The universe is derived, never listed. Templates are found by content, the way
``make cfn-lint`` and ``make check-arn-partitions`` find them
(``scripts/discover_templates.sh cfn``), and every ``AWS::Serverless::Function`` and
``AWS::Lambda::Function`` in them is read. A function is a member when any of these
holds:

* its environment has ``USER_POOL_ID``;
* its import closure (below) holds a module that creates a ``cognito-idp`` client;
* its role grants a ``cognito-idp`` action.

The third arm is what makes the least-privilege direction complete: a grant on a
function whose code has nothing to do with Cognito is the plainest dead grant.

What each member must satisfy
-----------------------------

* **No missing grant.** The role grants every IAM-authorized Cognito action the
  function's handler can reach (below).
* **No extra grant.** The role grants no Cognito action the handler cannot reach.
  An operation Cognito authorizes with a token rather than IAM (``InitiateAuth``,
  ``GetUser`` and the rest, which the botocore model marks ``smithy.api#noAuth``)
  needs no grant, so granting one is extra too.
* **Scoped to the stack's pool.** Every Cognito grant names only the stack's user
  pool: ``!GetAtt <pool>.Arn``, or a ``!Sub`` of the user-pool ARN ending in
  ``userpool/${<pool>}``, where ``<pool>`` is an ``AWS::Cognito::UserPool`` in the
  template, or a parameter the parent stack fills with one (its id or its ARN).

How the calls are derived
-------------------------

From the handler (``ImageConfig.Command`` or ``Handler``, ``index.handler`` by
default, in the function's code directory; for the inline image bootstrap, the
code the publisher inlines), two sets are computed over first-party code: the
handler's own directory and every package under ``lib/``.

The **import closure** is every module the handler imports, at any depth and
including imports inside functions. It decides membership only. It is far too wide
to decide grants: most functions import ``idp_common``, and through it the review
queue and MCP credential modules, whose Cognito calls they never make.

The **reachable calls** are what decide grants. Starting at the handler function and
its module's top level, a call graph is walked: a name or a ``module.attribute``
reference that resolves to a first-party function is followed, through re-exports
(including the ``TYPE_CHECKING`` re-exports the lazy packages use) and imports inside
functions; a class that is referenced becomes live; and a method call on any object
is followed to that method on every live class that defines it (rapid type
analysis). Loading a module also runs its top level and its packages'. In each
reachable function, a call of a method named like a Cognito operation (per the
installed botocore service model) counts as a Cognito call when its module creates a
``cognito-idp`` client, or when its receiver's name says ``cognito`` (a module that is
handed a client, such as ``idp_common.cognito_user_pool_client``). A paginator
(``get_paginator("list_users")``) counts as its operation.

Two gates are environmental rather than structural: the Inbox reads ``USER_POOL_ID``
itself, and refuses a group recipient without it before creating a client
(``test_without_a_pool_id_a_group_notice_never_reaches_cognito`` checks that
behaviour), and the review queue service builds its user lookup only when it is set
(``test_without_a_pool_id_the_review_queue_service_has_no_user_lookup``). So the
Cognito calls of those two library functions (``EXEMPT_WITHOUT_POOL_ID``) count only
for a function whose environment has ``USER_POOL_ID``. Every other library call site
is pinned in ``PINNED_LIBRARY_COGNITO_CALLS``, so a new one is a decision rather than
a silent addition.

What the scan does not see: a call through ``getattr`` or another computed name, a
module imported by a computed name, and a client held under a name that neither
says ``cognito`` nor sits in a module that creates one. A method call on an object of
a class that is never referenced by name in reachable code is not followed. Each of
those under-reports reachable calls. If the role grants such a call, the "extra
grant" check reports it, a false alarm that names the grant; if the role does not
grant it, the missing grant goes unreported, which is the residual this check does
not close. The analysis does not model branches, so a reachable call that a
condition never takes still demands its grant; and a grant inside an ``Fn::If`` is
read through both arms, so a grant present in only one arm is taken as present.

The role is read strictly. Statements come from the function's inline
``Policies``, from the role an explicit ``Role: !GetAtt <role>.Arn`` names (its
``Policies``), and from every ``AWS::IAM::Policy``, ``AWS::IAM::RolePolicy`` and
``AWS::IAM::ManagedPolicy`` attached to the function's role, plus any in-template
managed policy the role or function names. An AWS SAM policy template whose name does
not mention Cognito, or an AWS-managed policy whose name starts with ``AWSLambda`` or
``AWSXRay`` (``SKIPPED_MANAGED_POLICY_PREFIXES``), grants no Cognito action and is
skipped. Any other shape on a member's role (a role passed in as a parameter,
another managed policy, an ``Action`` that is not a plain string, a ``NotAction``)
fails the check instead of being skipped, so a grant cannot hide in a shape the
reader does not understand.

Generalised from the single-function check that #2740 added for
``ReviewQueueSweeperFunction``; issue #2780.
"""

from __future__ import annotations

import ast
import fnmatch
import functools
import importlib.util
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import botocore.session
import pytest
import yaml
from botocore import xform_name

# libyaml's parser when PyYAML was built with it, else the pure-Python one. Only
# the parser differs: both build values with the same SafeConstructor code.
_YamlLoaderBase = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
COGNITO = "cognito-idp"
POOL_ENV = "USER_POOL_ID"
FUNCTION_TYPES = ("AWS::Serverless::Function", "AWS::Lambda::Function")
POOL_TYPE = "AWS::Cognito::UserPool"
STACK_TYPE = "AWS::CloudFormation::Stack"
DEFAULT_HANDLER = "index.handler"
BOOTSTRAP_TOKEN = "<IMAGE_BOOTSTRAP_CODE_TOKEN>"
BOOTSTRAP_BUILDER = REPO / "lib" / "idp_sdk" / "idp_sdk" / "_core"
BOOTSTRAP_BUILDER = BOOTSTRAP_BUILDER / "image_bootstrap_inline.py"
_NESTED_URL = re.compile(r"^\./(?P<dir>[^ ]+?)/\.aws-sam/packaged\.yaml$")

#: Library functions, as ``(module, function)``, that are only ever given a pool id
#: by library code reading ``USER_POOL_ID`` itself, which skips them when it is
#: unset. Their Cognito calls count only for a function whose environment has the
#: variable. Each is held to that by a behavioural test:
#: ``test_without_a_pool_id_a_group_notice_never_reaches_cognito`` (the Inbox's group
#: expansion) and ``test_without_a_pool_id_the_review_queue_service_has_no_user_lookup``
#: (the review queues' assignment-time user lookup).
#:
#: The converse is deliberate: a function whose environment has the variable is held
#: to ``cognito-idp:ListUsersInGroup`` whenever its code can reach the Inbox's group
#: fan-out, even where no producer addresses a notice to a group today. A missing
#: grant fails at run time with AccessDenied, which loses the notice; a grant the
#: function holds and does not yet use costs nothing. The maintainers chose the
#: grant (0.7.1, #2780).
EXEMPT_WITHOUT_POOL_ID = frozenset(
    {
        (
            "lib/idp_common_pkg/idp_common/notifications/recipients.py",
            "list_group_members",
        ),
        (
            "lib/idp_common_pkg/idp_common/review_queues/annotators.py",
            "cognito_user_lookup",
        ),
    }
)

#: AWS-managed policies whose names start with one of these (compared lowercased)
#: grant no Cognito action: the Lambda execution and X-Ray write policies.
SKIPPED_MANAGED_POLICY_PREFIXES = ("awslambda", "awsxray")
#: Which of those prefixes the reader has skipped a policy for, in this process.
_PREFIXES_SEEN: set[str] = set()


# --------------------------------------------------------------- templates


class _CfnLoader(_YamlLoaderBase):
    """Reads CloudFormation short-form tags in their long form."""


def _tag(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> dict:
    if isinstance(node, yaml.ScalarNode):
        value: Any = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    if suffix == "GetAtt" and isinstance(value, str):
        value = value.split(".", 1)
    return {suffix if suffix in ("Ref", "Condition") else f"Fn::{suffix}": value}


_CfnLoader.add_multi_constructor("!", _tag)


def load_template_text(text: str) -> dict:
    document = yaml.load(text, Loader=_CfnLoader)  # noqa: S506 - safe-loader subclass
    return document if isinstance(document, dict) else {}


@functools.lru_cache(maxsize=None)
def load_template(rel: str) -> dict:
    return load_template_text((REPO / rel).read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=1)
def discovered_templates() -> tuple[str, ...]:
    """Every CloudFormation template, found by content."""
    out = subprocess.run(
        ["bash", str(REPO / "scripts" / "discover_templates.sh"), "cfn"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return tuple(line for line in out.splitlines() if line)


def _as_list(value: Any) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _ref_target(value: Any) -> str | None:
    """The logical id a ``Ref`` or ``GetAtt`` names, else None."""
    if not isinstance(value, dict) or len(value) != 1:
        return None
    if "Ref" in value and isinstance(value["Ref"], str):
        return value["Ref"]
    att = value.get("Fn::GetAtt")
    if isinstance(att, list) and att and isinstance(att[0], str):
        return att[0]
    return None


def _stacks_deploying(parent: str, rel: str) -> list[dict]:
    """``Properties`` of every nested stack in ``parent`` whose source is ``rel``."""
    out = []
    for body in (load_template(parent).get("Resources") or {}).values():
        if not isinstance(body, dict) or body.get("Type") != STACK_TYPE:
            continue
        props = body.get("Properties") or {}
        url = props.get("TemplateURL")
        match = _NESTED_URL.match(url.strip()) if isinstance(url, str) else None
        if match and f"{match.group('dir')}/template.yaml" == rel:
            out.append(props)
    return out


@functools.lru_cache(maxsize=None)
def pool_names(rel: str) -> tuple[frozenset[str], frozenset[str]]:
    """``(pool ids, pool ARNs)``: names in ``rel`` that stand for the stack's pool.

    A pool id is an ``AWS::Cognito::UserPool`` resource (``!Ref`` gives its id,
    ``!GetAtt .Arn`` its ARN) or a parameter a parent template fills with
    ``!Ref <pool>``; a pool ARN is a parameter a parent fills with ``!GetAtt
    <pool>.Arn``. Parents are every discovered template deploying ``rel`` as a
    nested stack.
    """
    resources = load_template(rel).get("Resources") or {}
    ids = {
        lid
        for lid, body in resources.items()
        if isinstance(body, dict) and body.get("Type") == POOL_TYPE
    }
    arns: set[str] = set()
    for parent in discovered_templates():
        if parent == rel:
            continue
        for props in _stacks_deploying(parent, rel):
            parent_ids, parent_arns = pool_names(parent)
            for name, value in (props.get("Parameters") or {}).items():
                if not isinstance(value, dict):
                    continue
                if value.get("Ref") in parent_ids:
                    ids.add(name)
                elif value.get("Ref") in parent_arns:
                    arns.add(name)
                elif (
                    isinstance(value.get("Fn::GetAtt"), list)
                    and value["Fn::GetAtt"][0] in parent_ids
                    and value["Fn::GetAtt"][1:] == ["Arn"]
                ):
                    arns.add(name)
    return frozenset(ids), frozenset(arns)


def is_pool_arn(resource: Any, ids: frozenset[str], arns: frozenset[str]) -> bool:
    if not isinstance(resource, dict) or len(resource) != 1:
        return False
    if resource.get("Ref") in arns:
        return True
    att = resource.get("Fn::GetAtt")
    if isinstance(att, list) and len(att) == 2:
        return att[0] in ids and att[1] == "Arn"
    sub = resource.get("Fn::Sub")
    text = sub[0] if isinstance(sub, list) and sub else sub
    if isinstance(sub, list) and len(sub) > 1:
        return False  # a variable map could rebind the name; not read here
    prefix = (
        "arn:${AWS::Partition}:cognito-idp:${AWS::Region}:${AWS::AccountId}:userpool/"
    )
    return (
        isinstance(text, str)
        and text.startswith(prefix)
        and text[len(prefix) :] in {f"${{{name}}}" for name in ids}
    )


# --------------------------------------------------------------- the role


class UnreadableRole(AssertionError):
    """A role shape this check cannot see into, on a function it must check."""


def _document_statements(document: Any, where: str) -> list[dict]:
    if not (isinstance(document, dict) and "Statement" in document):
        raise UnreadableRole(
            f"{where} has a policy this check cannot read: {document!r}"
        )
    out = []
    pending = list(_as_list(document["Statement"]))
    while pending:
        statement = pending.pop(0)
        if statement == {"Ref": "AWS::NoValue"}:
            continue
        if isinstance(statement, dict) and set(statement) == {"Fn::If"}:
            arms = statement["Fn::If"]
            if not (isinstance(arms, list) and len(arms) == 3):
                raise UnreadableRole(
                    f"{where} has a statement this check cannot read: {statement!r}"
                )
            pending.extend(arms[1:])  # either arm may be the one deployed
            continue
        if not (isinstance(statement, dict) and "Effect" in statement):
            raise UnreadableRole(
                f"{where} has a statement this check cannot read: {statement!r}"
            )
        out.append(statement)
    return out


def _managed_policy_name(value: Any) -> str | None:
    """The name of an AWS-managed policy ``value`` spells, else None."""
    text = value.get("Fn::Sub") if isinstance(value, dict) else value
    if not isinstance(text, str):
        return None
    if "/" not in text and ":" not in text:
        return text  # SAM's bare managed-policy name
    match = re.fullmatch(
        r"arn:\$\{AWS::Partition\}:iam::aws:policy/(?:.*/)?([\w+=,.@-]+)", text
    )
    return match.group(1) if match else None


def _policy_entry_statements(entry: Any, resources: dict, where: str) -> list[dict]:
    """Statements of one ``Policies`` entry of a SAM function."""
    if isinstance(entry, dict) and set(entry) == {"Fn::If"}:
        arms = entry["Fn::If"]
        if not (isinstance(arms, list) and len(arms) == 3):
            raise UnreadableRole(
                f"{where} has a policy this check cannot read: {entry!r}"
            )
        out = []
        for arm in arms[1:]:
            if arm != {"Ref": "AWS::NoValue"}:
                out.extend(_policy_entry_statements(arm, resources, where))
        return out
    if isinstance(entry, dict) and "Statement" in entry:
        return _document_statements(entry, where)
    if (
        isinstance(entry, dict)
        and len(entry) == 1
        and next(iter(entry)).endswith("Policy")
        and "::" not in next(iter(entry))
        and "cognito" not in next(iter(entry)).lower()
    ):
        return []  # an AWS SAM policy template; none of them grants cognito-idp
    return _managed_policy_statements(entry, resources, where)


def _managed_policy_statements(value: Any, resources: dict, where: str) -> list[dict]:
    if value == {"Ref": "AWS::NoValue"}:
        return []
    if isinstance(value, dict) and set(value) == {"Fn::If"}:
        arms = value["Fn::If"]
        if isinstance(arms, list) and len(arms) == 3:
            return [
                s
                for arm in arms[1:]
                for s in _managed_policy_statements(arm, resources, where)
            ]
    target = _ref_target(value)
    body = resources.get(target) if target else None
    if isinstance(body, dict) and body.get("Type") == "AWS::IAM::ManagedPolicy":
        return _document_statements(
            (body.get("Properties") or {}).get("PolicyDocument"), target or where
        )
    name = _managed_policy_name(value)
    if name is not None and name.lower().startswith(SKIPPED_MANAGED_POLICY_PREFIXES):
        _PREFIXES_SEEN.update(
            p for p in SKIPPED_MANAGED_POLICY_PREFIXES if name.lower().startswith(p)
        )
        return []
    raise UnreadableRole(
        f"{where} attaches a managed policy this check cannot read: {value!r}"
    )


def _attached(resources: dict, role: str) -> list[tuple[str, dict]]:
    """Every IAM policy resource attached to role ``role``."""
    out = []
    for name, body in resources.items():
        if not isinstance(body, dict) or body.get("Type") not in (
            "AWS::IAM::Policy",
            "AWS::IAM::RolePolicy",
            "AWS::IAM::ManagedPolicy",
        ):
            continue
        props = body.get("Properties") or {}
        roles = _as_list(props.get("Roles")) + _as_list(props.get("RoleName"))
        if any(_ref_target(r) == role for r in roles):
            out.append((name, body))
    return out


def role_statements(function: str, props: dict, resources: dict) -> list[dict]:
    """Every statement of ``function``'s role, failing on a shape it cannot read."""
    out: list[dict] = []
    role = props.get("Role")
    if role is None:
        role_id = f"{function}Role"
        for entry in _as_list(props.get("Policies")):
            out.extend(_policy_entry_statements(entry, resources, function))
        for arn in _as_list(props.get("ManagedPolicyArns")):
            out.extend(_managed_policy_statements(arn, resources, function))
    else:
        role_id = _ref_target(role)
        body = resources.get(role_id) if role_id else None
        if not (isinstance(body, dict) and body.get("Type") == "AWS::IAM::Role"):
            raise UnreadableRole(
                f"{function} names a Role this check cannot read: {role!r}"
            )
        rprops = body.get("Properties") or {}
        for policy in _as_list(rprops.get("Policies")):
            if isinstance(policy, dict) and set(policy) == {"Fn::If"}:
                arms = [a for a in policy["Fn::If"][1:] if a != {"Ref": "AWS::NoValue"}]
            else:
                arms = [policy]
            for arm in arms:
                document = arm.get("PolicyDocument") if isinstance(arm, dict) else None
                out.extend(_document_statements(document, f"{role_id} ({function})"))
        for arn in _as_list(rprops.get("ManagedPolicyArns")):
            out.extend(_managed_policy_statements(arn, resources, role_id or function))
    for name, body in _attached(resources, role_id or ""):
        out.extend(
            _document_statements(
                (body.get("Properties") or {}).get("PolicyDocument"), name
            )
        )
    return out


def cognito_grants(statements: list[dict], where: str) -> dict[str, list]:
    """``{action (lowercased): [resource, ...]}`` for every Allow covering a
    ``cognito-idp`` action, ``*`` and wildcards included."""
    grants: dict[str, list] = {}
    for statement in statements:
        if "NotAction" in statement:
            raise UnreadableRole(
                f"{where} has a NotAction statement this check cannot read"
            )
        actions = _as_list(statement.get("Action"))
        for action in actions:
            if not isinstance(action, str):
                raise UnreadableRole(
                    f"{where} has an Action this check cannot read: {action!r}"
                )
        if statement.get("Effect") != "Allow":
            continue
        for action in actions:
            lowered = action.lower()
            if fnmatch.fnmatchcase(f"{COGNITO}:x", lowered.replace("?", "*")) or (
                lowered.startswith(f"{COGNITO}:")
            ):
                grants.setdefault(lowered, []).extend(
                    _as_list(statement.get("Resource"))
                )
    return grants


# --------------------------------------------------------------- the code


@functools.lru_cache(maxsize=1)
def lib_packages() -> dict[str, Path]:
    """``{top-level package: distribution root}`` for every package under ``lib/``."""
    found: dict[str, Path] = {}
    for dist in sorted((REPO / "lib").iterdir()):
        if not dist.is_dir():
            continue
        for package in sorted(dist.iterdir()):
            if (package / "__init__.py").is_file():
                found.setdefault(package.name, dist)
    return found


@functools.lru_cache(maxsize=1)
def _operations() -> dict[str, tuple[str, bool]]:
    """``{python method name: (operation, authorized by IAM)}`` for cognito-idp."""
    model = botocore.session.get_session().get_service_model(COGNITO)
    out = {}
    for op in model.operation_names:
        operation = model.operation_model(op)
        auth: list[str] = list(getattr(operation, "auth", None) or [])
        no_auth = operation.auth_type == "none" or "smithy.api#noAuth" in auth
        out[xform_name(op)] = (op, not no_auth)
    return out


@functools.lru_cache(maxsize=None)
def _parsed(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


@functools.lru_cache(maxsize=None)
def _key(path: Path) -> str:
    try:
        return str(path.relative_to(REPO))
    except ValueError:
        return str(path)


@dataclass(frozen=True)
class Code:
    """Where one function's code lives: its own directory and its entry."""

    directory: Path
    module: str
    function: str
    #: Inline code: the parsed module itself, no directory to import from.
    inline: ast.Module | None = None


def _resolve_module(name: str, code: Code) -> Path | None:
    """The file of first-party module ``name`` for ``code``, else None."""
    if code.inline is not None:
        return None  # inline code is one self-contained file
    return _resolve_in(name, code.directory)


@functools.lru_cache(maxsize=None)
def _resolve_in(name: str, directory: Path) -> Path | None:
    parts = name.split(".")
    packages = lib_packages()
    root = packages[parts[0]] if parts[0] in packages else directory
    base = root.joinpath(*parts)
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def _module_name(path: Path, code: Code) -> str:
    for root in (code.directory, *lib_packages().values()):
        if path.is_relative_to(root):
            parts = list(path.relative_to(root).with_suffix("").parts)
            if parts[-1] == "__init__":
                parts.pop()
            return ".".join(parts)
    raise AssertionError(f"{path} is outside the scanned roots")


def _import_targets(
    path: Path, node: ast.Import | ast.ImportFrom, code: Code
) -> list[tuple[str, str, str | None]]:
    """``(bound name, module, attribute or None)`` for each name ``node`` binds."""
    if isinstance(node, ast.Import):
        out = []
        for alias in node.names:
            if alias.asname:
                out.append((alias.asname, alias.name, None))
            else:
                out.append((alias.name.split(".")[0], alias.name.split(".")[0], None))
                out.append(("", alias.name, None))  # loads the submodule too
        return out
    if node.level:
        own = _module_name(path, code)
        package = own if path.name == "__init__.py" else own.rpartition(".")[0]
        parts = package.split(".")
        parts = parts[: len(parts) - (node.level - 1)]
        base = ".".join(p for p in [*parts, node.module or ""] if p)
    else:
        base = node.module or ""
    return [(alias.asname or alias.name, base, alias.name) for alias in node.names]


@dataclass
class ModuleIndex:
    path: Path
    tree: ast.Module
    functions: dict[str, ast.AST]  # module-level defs
    classes: dict[str, dict[str, ast.AST]]  # class -> {method: def}
    imports: dict[str, tuple[str, str | None]]  # module-level bound names
    loads: list[str]  # modules the top level imports
    creates_client: bool
    #: ``(module, attribute or None)`` for every import anywhere in the module.
    all_imports: list[tuple[str, str | None]] = field(default_factory=list)
    #: The walker's per-node summaries, by ``id(node)``.
    summaries: dict[int, Any] = field(default_factory=dict)


def _creates_client(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            args = [*node.args, *(k.value for k in node.keywords)]
            if args and isinstance(args[0], ast.Constant) and args[0].value == COGNITO:
                return True
    return False


def _top_level(tree: ast.Module):
    """Top-level statements, descending into if/try/with but not defs or classes."""
    pending = list(tree.body)
    while pending:
        stmt = pending.pop(0)
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield stmt
            continue
        if isinstance(stmt, (ast.If, ast.Try, ast.With)):
            yield ("expr", stmt)
            for field in ("body", "orelse", "finalbody", "handlers"):
                for child in getattr(stmt, field, []) or []:
                    if isinstance(child, ast.ExceptHandler):
                        pending.extend(child.body)
                    else:
                        pending.append(child)
            continue
        yield stmt


_INDEX: dict[tuple[str, str], ModuleIndex] = {}


@functools.lru_cache(maxsize=None)
def _in_lib(path: Path) -> bool:
    return any(path.is_relative_to(root) for root in set(lib_packages().values()))


def module_index(path: Path, code: Code, tree: ast.Module | None = None) -> ModuleIndex:
    # A library module reads the same whichever function imports it; a module in a
    # function's own directory is resolved against that directory.
    cache_key = (str(path), "" if _in_lib(path) else str(code.directory))
    if cache_key in _INDEX:
        return _INDEX[cache_key]
    tree = tree if tree is not None else _parsed(path)
    functions: dict[str, ast.AST] = {}
    classes: dict[str, dict[str, ast.AST]] = {}
    imports: dict[str, tuple[str, str | None]] = {}
    loads: list[str] = []
    for stmt in _top_level(tree):
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions[stmt.name] = stmt
        elif isinstance(stmt, ast.ClassDef):
            classes[stmt.name] = {
                s.name: s
                for s in stmt.body
                if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
        elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
            for bound, module, attr in _import_targets(path, stmt, code):
                loads.append(module)
                if bound:
                    imports[bound] = (module, attr)
    every: list[tuple[str, str | None]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            every.extend((m, a) for _, m, a in _import_targets(path, node, code))
    index = ModuleIndex(
        path, tree, functions, classes, imports, loads, _creates_client(tree), every
    )
    _INDEX[cache_key] = index
    return index


def entry_code(template: str, logical_id: str, body: dict) -> Code | None:
    """Where ``logical_id``'s handler lives, or None when it has no Python code."""
    props = body.get("Properties") or {}
    command = (props.get("ImageConfig") or {}).get("Command")
    handler = props.get("Handler")
    if isinstance(command, list) and command and isinstance(command[0], str):
        handler = command[0]
    handler = handler if isinstance(handler, str) else DEFAULT_HANDLER
    module, _, function = handler.rpartition(".")
    inline = (props.get("Code") or {}).get("ZipFile") or props.get("InlineCode")
    # Inline code has no directory; a name unique to the function stands in for one.
    nowhere = REPO / f"<inline:{template}#{logical_id}>"
    if inline == BOOTSTRAP_TOKEN:
        return Code(nowhere, module, function, inline=bootstrap_inline_tree())
    if isinstance(inline, str):
        return Code(nowhere, module, function, inline=ast.parse(inline))
    if props.get("PackageType") == "Image":
        source = ((body.get("Metadata") or {}).get("IdpImage") or {}).get("source")
        directory = (
            REPO / source.strip().rstrip("/") if isinstance(source, str) else None
        )
    else:
        code_uri = props.get("CodeUri")
        directory = (
            (REPO / template).parent / code_uri.strip()
            if isinstance(code_uri, str) and "${" not in code_uri
            else None
        )
    if directory is None or not directory.is_dir():
        return None
    directory = directory.resolve()
    entry = directory.joinpath(*module.split(".")).with_suffix(".py")
    if not entry.is_file():
        return None
    return Code(directory, module, function)


@functools.lru_cache(maxsize=1)
def bootstrap_inline_tree() -> ast.Module:
    """The inline image bootstrap's code, built the way the publisher builds it."""
    spec = importlib.util.spec_from_file_location(
        "_bootstrap_inline", BOOTSTRAP_BUILDER
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return ast.parse(module.build_inline_code(REPO))


def _entry_path(code: Code) -> Path:
    return code.directory.joinpath(*code.module.split(".")).with_suffix(".py")


def _entry_index(code: Code) -> ModuleIndex:
    path = _entry_path(code)
    if code.inline is not None:
        return module_index(path, code, code.inline)
    return module_index(path, code)


def import_closure(code: Code) -> dict[str, ModuleIndex]:
    """Every first-party module ``code``'s entry imports, at any depth."""
    seen: dict[str, ModuleIndex] = {}
    pending = [_entry_index(code)]
    while pending:
        index = pending.pop()
        key = _key(index.path)
        if key in seen:
            continue
        seen[key] = index
        names: set[str] = set()
        for module, attr in index.all_imports:
            names.add(module)
            if attr:
                names.add(f"{module}.{attr}")
        for name in names:
            parts = name.split(".")
            for i in range(1, len(parts) + 1):
                target = _resolve_module(".".join(parts[:i]), code)
                if target is not None:
                    pending.append(module_index(target, code))
    return seen


def _cognito_calls_in(node: ast.AST, creates_client: bool) -> list[tuple[str, int]]:
    """``(operation, line)`` for every Cognito call in ``node``."""
    operations = _operations()
    found = []
    for call in ast.walk(node):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)):
            continue
        name = call.func.attr
        if (
            name == "get_paginator"
            and call.args
            and isinstance(call.args[0], ast.Constant)
            and isinstance(call.args[0].value, str)
        ):
            name = call.args[0].value
        if name not in operations:
            continue
        if creates_client or "cognito" in ast.unparse(call.func.value).lower():
            found.append((operations[name][0], call.lineno))
    return found


@dataclass(frozen=True)
class Call:
    operation: str
    module: str
    #: The module-level function or ``Class.method`` holding the call (a nested
    #: function counts as part of the one it is defined in); ``""`` when unknown.
    function: str
    line: int

    @property
    def action(self) -> str:
        return f"{COGNITO}:{self.operation}"

    @property
    def needs_iam(self) -> bool:
        return dict(_operations().values())[self.operation]


def closure_calls(code: Code) -> set[Call]:
    """Every Cognito call anywhere in the import closure."""
    out = set()
    for key, index in import_closure(code).items():
        for op, line in _cognito_calls_in(index.tree, index.creates_client):
            out.add(Call(op, key, "", line))
    return out


class _Walker:
    """Rapid-type-analysis reachability over one function's first-party code."""

    def __init__(self, code: Code):
        self.code = code
        self.loaded: set[str] = set()
        self.done: set[tuple[str, str]] = set()
        self.pending: list[tuple[ModuleIndex, str, ast.AST]] = []
        self.live_classes: dict[tuple[str, str], ModuleIndex] = {}
        self.method_names: set[str] = set()
        self.calls: set[Call] = set()

    # -- loading
    def load(self, module: str) -> ModuleIndex | None:
        """Import ``module`` and its packages; its index, or None if not ours."""
        parts = module.split(".")
        found = None
        for i in range(1, len(parts) + 1):
            path = _resolve_module(".".join(parts[:i]), self.code)
            if path is None:
                continue
            index = module_index(path, self.code)
            if i == len(parts):
                found = index
            key = _key(path)
            if key in self.loaded:
                continue
            self.loaded.add(key)
            self._run_top_level(index)
        return found

    def _run_top_level(self, index: ModuleIndex) -> None:
        """Queue what runs when ``index`` is imported: its top-level statements,
        and the decorators and bases of its definitions, not their bodies."""
        for stmt in _top_level(index.tree):
            if isinstance(stmt, tuple):
                stmt = stmt[1]
                nodes = [stmt.test] if isinstance(stmt, ast.If) else []
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nodes = [*stmt.decorator_list]
            elif isinstance(stmt, ast.ClassDef):
                nodes = [*stmt.decorator_list, *stmt.bases]
            else:
                nodes = [stmt]
            for node in nodes:
                self.pending.append((index, f"<top:{node.lineno}>", node))
        for name in index.loads:
            self.load(name)

    # -- resolution
    def resolve(self, index: ModuleIndex, name: str, local: dict, depth: int = 0):
        """Mark whatever ``name`` names in ``index`` reachable."""
        if depth > 8:
            return
        target = local.get(name) or index.imports.get(name)
        if name in index.functions and name not in local:
            self.reach(index, name, index.functions[name])
            return
        if name in index.classes and name not in local:
            self.make_live(index, name)
            return
        if target is None:
            return
        module, attr = target
        if attr is None:
            self.load(module)
            return
        self.symbol(module, attr, depth + 1)

    def symbol(self, module: str, attr: str, depth: int = 0) -> None:
        submodule = self.load(f"{module}.{attr}")
        if submodule is not None:
            return
        index = self.load(module)
        if index is not None:
            self.resolve(index, attr, {}, depth)

    def module_of(self, index: ModuleIndex, name: str, local: dict) -> str | None:
        target = local.get(name) or index.imports.get(name)
        if target is None or name in index.functions or name in index.classes:
            return None
        module, attr = target
        if attr is None:
            return module
        candidate = f"{module}.{attr}"
        return candidate if _resolve_module(candidate, self.code) else None

    def make_live(self, index: ModuleIndex, cls: str) -> None:
        key = (_key(index.path), cls)
        if key in self.live_classes:
            return
        self.live_classes[key] = index
        for method, node in index.classes[cls].items():
            if method.startswith("__") or method in self.method_names:
                self.reach(index, f"{cls}.{method}", node)

    def reach(self, index: ModuleIndex, qualname: str, node: ast.AST) -> None:
        key = (_key(index.path), qualname)
        if key in self.done:
            return
        self.done.add(key)
        self.pending.append((index, qualname, node))

    def dispatch(self, method: str) -> None:
        if method in self.method_names:
            return
        self.method_names.add(method)
        for (_, cls), index in list(self.live_classes.items()):
            node = index.classes[cls].get(method)
            if node is not None:
                self.reach(index, f"{cls}.{method}", node)

    # -- one body
    def _summary(self, index: ModuleIndex, node: ast.AST):
        """What one body imports, calls in Cognito, names and dereferences."""
        cached = index.summaries.get(id(node))
        if cached is not None:
            return cached
        imports = []
        names: list[str] = []
        attributes: list[tuple[str | None, str]] = []
        for sub in ast.walk(node):
            if isinstance(sub, (ast.Import, ast.ImportFrom)):
                imports.extend(_import_targets(index.path, sub, self.code))
            elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                names.append(sub.id)
            elif isinstance(sub, ast.Attribute) and isinstance(sub.ctx, ast.Load):
                base = sub.value.id if isinstance(sub.value, ast.Name) else None
                attributes.append((base, sub.attr))
        summary = (
            imports,
            _cognito_calls_in(node, index.creates_client),
            list(dict.fromkeys(names)),
            list(dict.fromkeys(attributes)),
        )
        index.summaries[id(node)] = summary
        return summary

    def visit(self, index: ModuleIndex, qualname: str, node: ast.AST) -> None:
        imports, calls, names, attributes = self._summary(index, node)
        local: dict[str, tuple[str, str | None]] = {}
        for bound, module, attr in imports:
            self.load(module)
            if attr is not None:
                self.symbol(module, attr)
            if bound:
                local[bound] = (module, attr)
        for op, line in calls:
            self.calls.add(Call(op, _key(index.path), qualname, line))
        for name in names:
            self.resolve(index, name, local)
        for base, attr in attributes:
            module = self.module_of(index, base, local) if base else None
            if module is not None:
                self.symbol(module, attr)
            elif base and base in index.classes and base not in local:
                method = index.classes[base].get(attr)
                if method is not None:
                    self.reach(index, f"{base}.{attr}", method)
            else:
                self.dispatch(attr)

    def run(self) -> set[Call]:
        entry = _entry_index(self.code)
        key = _key(entry.path)
        self.loaded.add(key)
        self._run_top_level(entry)
        handler = entry.functions.get(self.code.function)
        assert handler is not None, (
            f"{key} has no function {self.code.function}, the function's handler"
        )
        self.reach(entry, self.code.function, handler)
        while self.pending:
            index, qualname, node = self.pending.pop()
            self.visit(index, qualname, node)
        return self.calls


@functools.lru_cache(maxsize=None)
def reachable_calls(code: Code) -> frozenset[Call]:
    return frozenset(_Walker(code).run())


# --------------------------------------------------------------- the universe


@dataclass(frozen=True)
class Function:
    template: str
    logical_id: str

    @property
    def member(self) -> str:
        return f"{self.template}#{self.logical_id}"

    @property
    def body(self) -> dict:
        return (load_template(self.template).get("Resources") or {})[self.logical_id]

    @property
    def props(self) -> dict:
        return self.body.get("Properties") or {}

    @property
    def environment(self) -> dict:
        document = load_template(self.template)
        shared = (
            ((document.get("Globals") or {}).get("Function") or {}).get("Environment")
            or {}
        ).get("Variables") or {}
        if self.body.get("Type") != "AWS::Serverless::Function":
            shared = {}
        own = (self.props.get("Environment") or {}).get("Variables") or {}
        return {**shared, **own}

    @property
    def code(self) -> Code | None:
        return entry_code(self.template, self.logical_id, self.body)


def all_functions() -> list[Function]:
    found = []
    for template in discovered_templates():
        for lid, body in (load_template(template).get("Resources") or {}).items():
            if isinstance(body, dict) and body.get("Type") in FUNCTION_TYPES:
                found.append(Function(template, lid))
    return found


def _grants_any_cognito(function: Function) -> bool:
    """Whether the role grants a Cognito action, reading what can be read.

    A shape the reader refuses counts as a possible grant: membership must not
    depend on the reader understanding the role.
    """
    resources = load_template(function.template).get("Resources") or {}
    try:
        statements = role_statements(function.logical_id, function.props, resources)
        return bool(cognito_grants(statements, function.member))
    except UnreadableRole as error:
        return "cognito" in str(error).lower()


def membership(function: Function) -> list[str]:
    """Why ``function`` is checked; empty when it is not."""
    why = []
    if POOL_ENV in function.environment:
        why.append(f"its environment has {POOL_ENV}")
    code = function.code
    if code is not None and any(
        index.creates_client for index in import_closure(code).values()
    ):
        why.append(f"its import closure creates a {COGNITO} client")
    if _grants_any_cognito(function):
        why.append(f"its role grants {COGNITO} actions")
    return why


@functools.lru_cache(maxsize=1)
def universe() -> tuple[Function, ...]:
    return tuple(f for f in all_functions() if membership(f))


# --------------------------------------------------------------- the rule


def needed_calls(function: Function) -> set[Call]:
    """The IAM-authorized Cognito calls ``function``'s handler can reach."""
    code = function.code
    if code is None:
        return set()
    has_pool = POOL_ENV in function.environment
    return {
        call
        for call in reachable_calls(code)
        if call.needs_iam
        and (has_pool or (call.module, call.function) not in EXEMPT_WITHOUT_POOL_ID)
    }


def grant_problems(
    where: str,
    props: dict,
    resources: dict,
    needed: set[str],
    pool_ids: frozenset[str],
    pool_arns: frozenset[str],
    called_from: dict[str, set[str]] | None = None,
    function: str | None = None,
) -> list[str]:
    """Every way a role's Cognito grants disagree with ``needed`` (IAM actions)."""
    statements = role_statements(function or where, props, resources)
    grants = cognito_grants(statements, where)
    problems = []
    missing = sorted(
        action
        for action in needed
        if not any(fnmatch.fnmatchcase(action.lower(), g) for g in grants)
    )
    if missing:
        sites = sorted({s for a in missing for s in (called_from or {}).get(a, ())})
        problems.append(
            f"{where} can call {missing} but its role does not grant them, so those "
            f"calls fail with an access-denied error (called at {sites})"
        )
    extra = sorted(set(grants) - {a.lower() for a in needed})
    if extra:
        problems.append(f"{where} grants {extra}, which its code never calls")
    unscoped = {
        action: [r for r in where_ if not is_pool_arn(r, pool_ids, pool_arns)]
        for action, where_ in grants.items()
    }
    unscoped = {a: r for a, r in unscoped.items() if r}
    if unscoped:
        problems.append(
            f"{where}'s Cognito grants must name only the stack's user pool: {unscoped}"
        )
    return problems


def function_problems(function: Function) -> list[str]:
    if function.code is None:
        return [
            f"{function.member} is checked ({', '.join(membership(function))}) but "
            "its Python code cannot be located, so its Cognito calls cannot be derived"
        ]
    needed = needed_calls(function)
    called_from: dict[str, set[str]] = {}
    for call in needed:
        called_from.setdefault(call.action, set()).add(f"{call.module}:{call.line}")
    ids, arns = pool_names(function.template)
    return grant_problems(
        function.member,
        function.props,
        load_template(function.template).get("Resources") or {},
        {c.action for c in needed},
        ids,
        arns,
        called_from,
        function.logical_id,
    )


# --------------------------------------------------------------- the checks


def test_the_universe_is_derived_and_not_vacuous() -> None:
    """Each membership arm selects something, and the reachability walk finds calls
    in both the handlers' own code and the shared library, so the grant check below
    is about something. If this fails, discovery or the scan stopped reading."""
    members = universe()
    assert len(all_functions()) > len(members) > 0, "no function was selected"
    reasons = {why for f in members for why in membership(f)}
    assert any(POOL_ENV in r for r in reasons), reasons
    assert any("client" in r for r in reasons), reasons
    assert any("grants" in r for r in reasons), reasons
    modules = {c.module for f in members for c in needed_calls(f)}
    assert any(m.startswith("src/lambda/") for m in modules), modules
    assert any(m.startswith("lib/idp_common_pkg/") for m in modules), modules
    sites = {
        (c.module, c.function)
        for f in members
        if f.code is not None
        for c in reachable_calls(f.code)
    }
    assert EXEMPT_WITHOUT_POOL_ID <= sites, sorted(sites)
    templates = {f.template for f in members}
    assert {"template.yaml", "nested/api-resolvers/template.yaml"} <= templates


@pytest.mark.parametrize("function", universe(), ids=lambda f: f.member)
def test_the_role_grants_exactly_the_cognito_calls_its_code_makes(
    function: Function,
) -> None:
    problems = function_problems(function)
    assert not problems, "\n".join(problems)


def test_the_closure_bounds_the_reachable_calls() -> None:
    """The reachable calls are a subset of the closure's calls, for every member:
    the walk never invents a call the import closure does not hold."""
    for function in universe():
        code = function.code
        if code is not None:
            reached = {(c.operation, c.module, c.line) for c in reachable_calls(code)}
            closed = {(c.operation, c.module, c.line) for c in closure_calls(code)}
            assert reached <= closed, function.member


_LIB = "lib/idp_common_pkg/idp_common/"

#: Every Cognito call site in the shared library (``lib/``) that a checked function
#: can reach, as ``(IAM action, module, function)``. The rule reads a library call as
#: needing a grant on every function that reaches it, except that a call in
#: ``EXEMPT_WITHOUT_POOL_ID`` is read as dead without ``USER_POOL_ID``. That is sound
#: only while each library call takes its pool id from its caller or, in an
#: env-gated site, from library code reading ``USER_POOL_ID``. A call that found a
#: pool id another way inside an env-gated site (a hard-coded id, a different
#: variable) would be read as dead and pass with no grant, so the set is pinned
#: exactly: a new library call site fails here until someone has looked at where its
#: pool id comes from and added it.
#:
#: Where each takes its pool id from, as read when it was pinned: ``mcp_access`` and
#: ``annotators.cognito_account`` / ``annotator_emails`` / ``cognito_groups_lookup``
#: and ``_group_members`` (behind ``annotator_candidates``) from a ``user_pool_id``
#: argument; ``mcp_credentials`` from ``services.user_pool_id``, which its handlers
#: fill from ``USER_POOL_ID``; the two ``EXEMPT_WITHOUT_POOL_ID`` sites from library
#: code reading ``USER_POOL_ID``.
PINNED_LIBRARY_COGNITO_CALLS = frozenset(
    {
        ("cognito-idp:AdminGetUser", _LIB + "mcp_access.py", "resolve_user_caller"),
        (
            "cognito-idp:AdminListGroupsForUser",
            _LIB + "review_queues/annotators.py",
            "cognito_account",
        ),
        (
            "cognito-idp:AdminListGroupsForUser",
            _LIB + "review_queues/annotators.py",
            "cognito_user_lookup",
        ),
        (
            "cognito-idp:AdminListGroupsForUser",
            _LIB + "review_queues/annotators.py",
            "cognito_groups_lookup",
        ),
        (
            "cognito-idp:CreateUserPoolClient",
            _LIB + "mcp_credentials.py",
            "_new_client",
        ),
        ("cognito-idp:DeleteUserPoolClient", _LIB + "mcp_credentials.py", "_discard"),
        (
            "cognito-idp:DeleteUserPoolClient",
            _LIB + "mcp_credentials.py",
            "finish_revocation",
        ),
        ("cognito-idp:DeleteUserPoolClient", _LIB + "mcp_credentials.py", "revoke_all"),
        (
            "cognito-idp:ListUsers",
            _LIB + "review_queues/annotators.py",
            "cognito_account",
        ),
        (
            "cognito-idp:ListUsers",
            _LIB + "review_queues/annotators.py",
            "cognito_user_lookup",
        ),
        (
            "cognito-idp:ListUsers",
            _LIB + "review_queues/annotators.py",
            "cognito_groups_lookup",
        ),
        (
            "cognito-idp:ListUsersInGroup",
            _LIB + "notifications/recipients.py",
            "list_group_members",
        ),
        (
            "cognito-idp:ListUsersInGroup",
            _LIB + "review_queues/annotators.py",
            "_group_members",
        ),
        (
            "cognito-idp:ListUsersInGroup",
            _LIB + "review_queues/annotators.py",
            "annotator_emails",
        ),
    }
)


def test_no_library_cognito_call_is_added_without_a_decision() -> None:
    found = {
        (call.action, call.module, call.function)
        for function in universe()
        if function.code is not None
        for call in reachable_calls(function.code)
        if call.needs_iam and call.module.startswith("lib/")
    }
    added = sorted(found - PINNED_LIBRARY_COGNITO_CALLS)
    removed = sorted(PINNED_LIBRARY_COGNITO_CALLS - found)
    assert not added, (
        f"new Cognito call site(s) in the shared library: {added}. Check where each "
        "takes its user pool id from; if it is not its caller's argument (or, in an "
        f"EXEMPT_WITHOUT_POOL_ID function, {POOL_ENV}), the rule here cannot judge "
        "it. Then "
        "add it to PINNED_LIBRARY_COGNITO_CALLS; until then it is unaccounted for"
    )
    assert not removed, (
        f"Cognito call site(s) no longer reached in the shared library: {removed}; "
        "remove them from PINNED_LIBRARY_COGNITO_CALLS"
    )


@pytest.mark.parametrize("site", sorted(EXEMPT_WITHOUT_POOL_ID), ids=lambda s: s[1])
def test_each_site_exempt_without_a_pool_id_shields_a_function(
    site: tuple[str, str],
) -> None:
    """Non-vacuity: every ``EXEMPT_WITHOUT_POOL_ID`` entry is reached by at least one
    checked function that has no ``USER_POOL_ID``, so the entry excuses a call that
    would otherwise be demanded. An entry that shields nothing is dead and would
    pre-excuse whatever next reaches that function, so it fails here."""
    shielded = [
        f.member
        for f in universe()
        if f.code is not None
        and POOL_ENV not in f.environment
        and any((c.module, c.function) == site for c in reachable_calls(f.code))
    ]
    assert shielded, f"{site} shields nothing; remove it from EXEMPT_WITHOUT_POOL_ID"


def test_each_skipped_managed_policy_prefix_is_used() -> None:
    """Non-vacuity: every ``SKIPPED_MANAGED_POLICY_PREFIXES`` entry is the reason the
    reader skipped a managed policy on some checked function's role; one that matched
    nothing is dead and is removed."""
    for function in universe():
        resources = load_template(function.template).get("Resources") or {}
        role_statements(function.logical_id, function.props, resources)
    unused = sorted(set(SKIPPED_MANAGED_POLICY_PREFIXES) - _PREFIXES_SEEN)
    assert not unused, f"these prefixes matched nothing on a checked role: {unused}"


@pytest.mark.parametrize("site", sorted(EXEMPT_WITHOUT_POOL_ID), ids=lambda s: s[1])
def test_each_env_gated_site_is_real(site: tuple[str, str]) -> None:
    """Staleness: every ``EXEMPT_WITHOUT_POOL_ID`` entry names a function that exists
    and calls Cognito, so the entry still excuses something."""
    module, function = site
    tree = _parsed(REPO / module)
    node = next(
        (
            n
            for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and n.name == function
        ),
        None,
    )
    assert node is not None, f"{module} has no function {function}"
    assert _cognito_calls_in(node, _creates_client(tree)), site


# --------------------------------------------------------------- the rule itself

_POOLS = (frozenset({"UserPool"}), frozenset({"UserPoolArn"}))


def _policy(action: Any, resource: Any = None) -> dict:
    resource = {"Fn::GetAtt": ["UserPool", "Arn"]} if resource is None else resource
    return {"Statement": [{"Effect": "Allow", "Action": action, "Resource": resource}]}


@pytest.mark.parametrize(
    ("props", "attached", "needed", "expected"),
    [
        pytest.param({}, None, set(), None, id="no-call-no-grant"),
        pytest.param(
            {"Policies": [_policy("cognito-idp:ListUsersInGroup")]},
            None,
            set(),
            "which its code never calls",
            id="dead-grant",
        ),
        pytest.param(
            {},
            _policy("cognito-idp:ListUsersInGroup"),
            set(),
            "which its code never calls",
            id="dead-grant-in-attached-policy",
        ),
        pytest.param(
            {"Policies": [_policy("cognito-idp:ListUsersInGroup")]},
            None,
            {"cognito-idp:ListUsersInGroup"},
            None,
            id="grant-on-pool",
        ),
        pytest.param(
            {"Policies": [_policy("cognito-idp:listusersingroup")]},
            None,
            {"cognito-idp:ListUsersInGroup"},
            None,
            id="lowercase-action",
        ),
        pytest.param(
            {
                "Policies": [
                    {
                        "Statement": [
                            {
                                "Fn::If": [
                                    "Cond",
                                    _policy("cognito-idp:ListUsersInGroup")[
                                        "Statement"
                                    ][0],
                                    {"Ref": "AWS::NoValue"},
                                ]
                            }
                        ]
                    }
                ]
            },
            None,
            set(),
            "which its code never calls",
            id="dead-grant-in-conditional-statement",
        ),
        pytest.param(
            {
                "Policies": [
                    _policy(
                        "cognito-idp:ListUsersInGroup",
                        {
                            "Fn::Sub": "arn:${AWS::Partition}:cognito-idp:"
                            "${AWS::Region}:${AWS::AccountId}:userpool/${UserPool}"
                        },
                    )
                ]
            },
            None,
            {"cognito-idp:ListUsersInGroup"},
            None,
            id="grant-on-sub-arn",
        ),
        pytest.param(
            {"Policies": [_policy("cognito-idp:AdminGetUser", {"Ref": "UserPoolArn"})]},
            None,
            {"cognito-idp:AdminGetUser"},
            None,
            id="grant-on-pool-arn-parameter",
        ),
        pytest.param(
            {"Policies": [_policy("cognito-idp:*")]},
            None,
            {"cognito-idp:ListUsersInGroup"},
            "grants ['cognito-idp:*'], which its code never calls",
            id="wildcard-action",
        ),
        pytest.param(
            {"Policies": [_policy("*")]},
            None,
            {"cognito-idp:ListUsersInGroup"},
            "grants ['*'], which its code never calls",
            id="star-action",
        ),
        pytest.param(
            {}, None, {"cognito-idp:ListUsersInGroup"}, "does not grant", id="missing"
        ),
        pytest.param(
            {"Policies": [_policy("cognito-idp:ListUsersInGroup", "*")]},
            None,
            {"cognito-idp:ListUsersInGroup"},
            "must name only the stack's user pool",
            id="wildcard-resource",
        ),
        pytest.param(
            {
                "Policies": [
                    _policy(
                        "cognito-idp:ListUsersInGroup",
                        {
                            "Fn::Sub": "arn:${AWS::Partition}:cognito-idp:"
                            "${AWS::Region}:${AWS::AccountId}:userpool/*"
                        },
                    )
                ]
            },
            None,
            {"cognito-idp:ListUsersInGroup"},
            "must name only the stack's user pool",
            id="every-pool-sub",
        ),
        pytest.param(
            {
                "Policies": [
                    _policy(
                        ["cognito-idp:ListUsersInGroup", "cognito-idp:AdminDeleteUser"]
                    )
                ]
            },
            None,
            {"cognito-idp:ListUsersInGroup"},
            "which its code never calls",
            id="uncalled-action",
        ),
        pytest.param(
            {
                "Policies": [
                    "AWSLambdaBasicExecutionRole",
                    {"DynamoDBCrudPolicy": {"TableName": "t"}},
                    _policy("cognito-idp:ListUsers"),
                ]
            },
            None,
            {"cognito-idp:ListUsers"},
            None,
            id="sam-templates-and-lambda-managed-policy-are-skipped",
        ),
    ],
)
def test_the_grant_rule_on_synthetic_roles(props, attached, needed, expected) -> None:
    resources: dict = {}
    if attached is not None:
        resources["Attached"] = {
            "Type": "AWS::IAM::Policy",
            "Properties": {
                "Roles": [{"Ref": "SyntheticRole"}],
                "PolicyDocument": attached,
            },
        }
    problems = grant_problems("Synthetic", props, resources, needed, *_POOLS)
    if expected is None:
        assert not problems
    else:
        assert any(expected in p for p in problems), problems


def test_an_explicit_role_is_read() -> None:
    resources = {
        "R": {
            "Type": "AWS::IAM::Role",
            "Properties": {
                "Policies": [
                    {
                        "PolicyName": "p",
                        "PolicyDocument": _policy("cognito-idp:ListUsers"),
                    }
                ]
            },
        },
        "Extra": {
            "Type": "AWS::IAM::ManagedPolicy",
            "Properties": {
                "Roles": [{"Ref": "R"}],
                "PolicyDocument": _policy("cognito-idp:AdminGetUser"),
            },
        },
    }
    props = {"Role": {"Fn::GetAtt": ["R", "Arn"]}}
    problems = grant_problems("F", props, resources, {"cognito-idp:ListUsers"}, *_POOLS)
    assert any("['cognito-idp:admingetuser']" in p for p in problems), problems
    assert not grant_problems(
        "F",
        props,
        resources,
        {"cognito-idp:ListUsers", "cognito-idp:AdminGetUser"},
        *_POOLS,
    )


@pytest.mark.parametrize(
    ("props", "attached", "message"),
    [
        pytest.param({"Role": "x"}, None, "Role this check cannot read", id="str-role"),
        pytest.param(
            {"Role": {"Ref": "RoleArnParameter"}},
            None,
            "Role this check cannot read",
            id="parameter-role",
        ),
        pytest.param(
            {"ManagedPolicyArns": ["arn:aws:iam::123456789012:policy/x"]},
            None,
            "managed policy",
            id="managed-arns",
        ),
        pytest.param(
            {"Policies": ["AmazonCognitoPowerUser"]},
            None,
            "managed policy",
            id="cognito-managed-policy",
        ),
        pytest.param(
            {"Policies": [{"CognitoSomethingPolicy": {}}]},
            None,
            "managed policy",
            id="cognito-named-policy-template",
        ),
        pytest.param(
            {"Policies": [_policy({"Fn::If": ["C", "cognito-idp:ListUsers", "x"]})]},
            None,
            "Action this check cannot read",
            id="fn-if-action",
        ),
        pytest.param(
            {"Policies": [{"Statement": [{"Effect": "Allow", "NotAction": "s3:*"}]}]},
            None,
            "NotAction",
            id="not-action",
        ),
        pytest.param(
            {"Policies": [{"Statement": [{"Action": "cognito-idp:ListUsers"}]}]},
            None,
            "statement this check cannot read",
            id="statement-without-effect",
        ),
        pytest.param(
            {},
            {"Type": "AWS::IAM::ManagedPolicy"},
            "policy this check cannot read",
            id="attached-managed-policy-without-document",
        ),
    ],
)
def test_the_role_reader_refuses_shapes_it_cannot_read(
    props, attached, message
) -> None:
    resources: dict = {}
    if attached is not None:
        resources["Attached"] = {
            **attached,
            "Properties": {"Roles": [{"Ref": "SyntheticRole"}]},
        }
    with pytest.raises(UnreadableRole, match=message):
        grant_problems("Synthetic", props, resources, set(), *_POOLS)


# --------------------------------------------------------------- the call scan


def _scan(tmp_path: Path, source: str, handler: str = "handler") -> set[str]:
    (tmp_path / "index.py").write_text(source, encoding="utf-8")
    code = Code(tmp_path.resolve(), "index", handler)
    return {c.action for c in _Walker(code).run()}


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "import boto3\nc = boto3.client('cognito-idp')\n"
            "def handler(e, x):\n    return c.admin_get_user()\n",
            {"cognito-idp:AdminGetUser"},
            id="direct",
        ),
        pytest.param(
            "import boto3\nc = boto3.client('cognito-idp')\n"
            "def unused():\n    return c.admin_get_user()\n"
            "def handler(e, x):\n    return 1\n",
            set(),
            id="unreachable-function",
        ),
        pytest.param(
            "import boto3\nc = boto3.client('cognito-idp')\n"
            "def handler(e, x):\n    p = c.get_paginator('list_users')\n",
            {"cognito-idp:ListUsers"},
            id="paginator",
        ),
        pytest.param(
            "def handler(e, x):\n    return e.cognito.describe_user_pool_client()\n",
            {"cognito-idp:DescribeUserPoolClient"},
            id="handed-a-client",
        ),
        pytest.param(
            "def handler(e, x):\n    return e.table.list_users()\n",
            set(),
            id="not-a-cognito-receiver",
        ),
        pytest.param(
            "import boto3\nc = boto3.client('cognito-idp')\n"
            "class S:\n    def go(self):\n        return c.list_users_in_group()\n"
            "def handler(e, x):\n    s = S()\n    return s.go()\n",
            {"cognito-idp:ListUsersInGroup"},
            id="method-on-a-live-class",
        ),
        pytest.param(
            "import boto3\nc = boto3.client('cognito-idp')\n"
            "def helper():\n    return c.admin_create_user()\n"
            "ROUTES = {'x': helper}\n"
            "def handler(e, x):\n    return ROUTES[e]()\n",
            {"cognito-idp:AdminCreateUser"},
            id="dispatch-table",
        ),
        pytest.param(
            "import boto3\nc = boto3.client('cognito-idp')\n"
            "def handler(e, x):\n    return c.initiate_auth()\n",
            {"cognito-idp:InitiateAuth"},
            id="token-authorized-call-is-found",
        ),
    ],
)
def test_the_call_scan(tmp_path, source, expected) -> None:
    assert _scan(tmp_path, source) == expected


def test_a_token_authorized_call_needs_no_grant() -> None:
    assert not Call("InitiateAuth", "m", "f", 1).needs_iam
    assert Call("AdminGetUser", "m", "f", 1).needs_iam


def test_the_scan_follows_imports_and_re_exports(tmp_path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text(
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n    from pkg.impl import act as act\n",
        encoding="utf-8",
    )
    (tmp_path / "pkg" / "impl.py").write_text(
        "import boto3\n"
        "def act():\n    return boto3.client('cognito-idp').admin_get_user()\n"
        "def other():\n    return boto3.client('cognito-idp').admin_delete_user()\n",
        encoding="utf-8",
    )
    assert _scan(
        tmp_path, "def handler(e, x):\n    from pkg import act\n    return act()\n"
    ) == {"cognito-idp:AdminGetUser"}


def test_without_a_pool_id_a_group_notice_never_reaches_cognito(monkeypatch) -> None:
    """A premise behind ``EXEMPT_WITHOUT_POOL_ID``: with no ``USER_POOL_ID``, the one
    Cognito path a notice could take (a group recipient) is refused before a client
    is created."""
    from idp_common.notifications import recipients, service
    from idp_common.notifications.exceptions import NotificationValidationError
    from idp_common.notifications.models import NotificationRequest

    monkeypatch.delenv(POOL_ENV, raising=False)
    monkeypatch.setenv("NOTIFICATIONS_TABLE_NAME", "placeholder")
    cognito = MagicMock(side_effect=AssertionError("a Cognito client was created"))
    with (
        patch.object(service, "NotificationStore", MagicMock()),
        patch.object(recipients, "_cognito_client", cognito),
        patch.object(recipients, "list_group_members", cognito),
        patch.object(service, "ActiveProfileSettingsProvider", MagicMock()),
    ):
        svc = service.create_notification_service()
        assert svc is not None, "NOTIFICATIONS_TABLE_NAME left the Inbox disabled"
        request = NotificationRequest(
            type_id="review.queue_items_waiting",
            title="t",
            body="b",
            source="review-queues",
            groups=["Annotator"],
        )
        with pytest.raises(NotificationValidationError):
            svc.post(request)
    cognito.assert_not_called()
    assert os.environ.get(POOL_ENV) is None


@pytest.mark.parametrize("pool", ["", "us-east-1_EXAMPLE"], ids=["unset", "set"])
def test_without_a_pool_id_the_review_queue_service_has_no_user_lookup(
    pool: str, monkeypatch
) -> None:
    """A premise behind ``EXEMPT_WITHOUT_POOL_ID``: the review queue service builds its
    Cognito user lookup only from ``USER_POOL_ID``, so without it the lookup's calls
    are never made; with it, the lookup is built for that pool."""
    from idp_common.review_queues import service

    if pool:
        monkeypatch.setenv(POOL_ENV, pool)
    else:
        monkeypatch.delenv(POOL_ENV, raising=False)
    lookup = MagicMock(name="cognito_user_lookup")
    built = MagicMock(name="ReviewQueueService")
    with (
        patch.object(service, "create_review_store", MagicMock()),
        patch.object(service, "create_finalize_sender", MagicMock()),
        patch.object(service, "cognito_user_lookup", lookup),
        patch.object(service, "ReviewQueueService", built),
        patch("idp_common.docs_service.create_document_service", MagicMock()),
        patch("idp_common.review_queues.caller_scope.user_scope_lookup", MagicMock()),
    ):
        service.create_review_queue_service()
    assert built.call_count == 1
    if pool:
        lookup.assert_called_once_with(pool)
        assert built.call_args.kwargs["user_lookup"] is lookup.return_value
    else:
        lookup.assert_not_called()
        assert built.call_args.kwargs["user_lookup"] is None
