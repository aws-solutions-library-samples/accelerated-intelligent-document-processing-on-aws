# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The review queue sweeper's Cognito grants match the Cognito calls it can make.

``ReviewQueueSweeperFunction`` (``src/lambda/review_queue_sweeper``) imports the
review-queue and Inbox modules, and two of those call Amazon Cognito:
``idp_common.notifications.recipients`` expands a group recipient with
``ListUsersInGroup``, and ``idp_common.review_queues.annotators`` reads users and
their groups with ``ListUsers`` and ``AdminListGroupsForUser``. Every one of those
calls names a user pool, and the only pool id the sweeper's code could be given is
the ``USER_POOL_ID`` environment variable. So the grant the function needs depends
on its environment:

* with ``USER_POOL_ID`` set, the role must grant every Cognito action its code
  calls, on the stack's user pool and nowhere else;
* without it, a group notice is refused before any Cognito call, so the role must
  grant no Cognito action at all, because such a grant would be dead.

The sweeper is in the second case today: every notice it sends goes to one user,
and its environment has no ``USER_POOL_ID``. ``test_without_a_pool_id_a_group_notice
_never_reaches_cognito`` checks the refusal under the function's own environment, read
from the template.

How the calls are derived
-------------------------

The Cognito actions are not listed here. They are derived from source: starting at
the handler, every first-party module it imports is read (at any depth, including
imports inside a function, because the handler imports most of the sweeper lazily),
and in each module that creates a ``cognito-idp`` client every call of a method named
like a Cognito operation (per the installed botocore service model) is recorded and
mapped to its IAM action. A new Cognito call in that import closure therefore shows
up here without anyone listing it.

What the scan does not see: a module that is handed a Cognito client without
naming ``cognito-idp`` itself, and a module imported by a computed name. Reachability
is not modelled; the scan over-approximates to every call in the closure, which is
why the environment decides whether those calls need a grant.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import botocore.session
import pytest
import yaml
from botocore import xform_name

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
TEMPLATE = REPO / "template.yaml"
FUNCTION = "ReviewQueueSweeperFunction"
HANDLER = REPO / "src" / "lambda" / "review_queue_sweeper" / "index.py"

#: First-party roots a module name is resolved against, in order.
ROOTS = (HANDLER.parent, REPO / "lib" / "idp_common_pkg")
FIRST_PARTY = ("idp_common",)

COGNITO = "cognito-idp"
POOL_ENV = "USER_POOL_ID"
#: The stack's user pool, as the root template names it.
POOL_RESOURCE = {"Fn::GetAtt": "UserPool.Arn"}


# --------------------------------------------------------------- template


class _CfnLoader(yaml.SafeLoader):
    """Reads CloudFormation short-form tags as ``{"Fn::<Name>": value}``."""


def _tag(loader: yaml.Loader, suffix: str, node: yaml.Node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    name = suffix if suffix in ("Ref", "Condition") else f"Fn::{suffix}"
    return {name: value}


_CfnLoader.add_multi_constructor("!", _tag)


@pytest.fixture(scope="module")
def function() -> dict:
    resources = yaml.load(TEMPLATE.read_text(encoding="utf-8"), Loader=_CfnLoader)[
        "Resources"
    ]
    return resources[FUNCTION]["Properties"]


def _as_list(value) -> list:
    return value if isinstance(value, list) else [value]


def _statements(props: dict) -> list[dict]:
    out = []
    for policy in props.get("Policies") or []:
        if isinstance(policy, dict):
            out.extend(_as_list(policy.get("Statement") or []))
    return out


def cognito_grants(props: dict) -> dict[str, list]:
    """``{action: [resource, ...]}`` for every Allow of a ``cognito-idp`` action."""
    grants: dict[str, list] = {}
    for statement in _statements(props):
        if statement.get("Effect") != "Allow":
            continue
        for action in _as_list(statement.get("Action") or []):
            if isinstance(action, str) and action.lower().startswith(f"{COGNITO}:"):
                grants.setdefault(action, []).extend(
                    _as_list(statement.get("Resource"))
                )
    return grants


def _is_pool_arn(resource) -> bool:
    if resource == POOL_RESOURCE:
        return True
    sub = resource.get("Fn::Sub") if isinstance(resource, dict) else None
    text = sub[0] if isinstance(sub, list) else sub
    return (
        isinstance(text, str)
        and text.startswith(
            "arn:${AWS::Partition}:cognito-idp:${AWS::Region}:${AWS::AccountId}:userpool/"
        )
        and text.endswith("${UserPool}")
    )


# --------------------------------------------------------------- source scan


def _module_file(name: str) -> Path | None:
    """The file of first-party module ``name``: a handler-directory module, or a
    package in ``FIRST_PARTY``. ``None`` for the standard library and third party."""
    parts = name.split(".")
    roots = ROOTS[1:] if parts[0] in FIRST_PARTY else ROOTS[:1]
    for root in roots:
        base = root.joinpath(*parts)
        for candidate in (base.with_suffix(".py"), base / "__init__.py"):
            if candidate.is_file():
                return candidate
    return None


def _module_name(path: Path) -> str:
    for root in ROOTS:
        if path.is_relative_to(root):
            rel = path.relative_to(root).with_suffix("")
            parts = list(rel.parts)
            if parts[-1] == "__init__":
                parts.pop()
            return ".".join(parts)
    raise AssertionError(f"{path} is outside the scanned roots")


def _imported(path: Path, tree: ast.AST) -> set[str]:
    """Every module name ``tree`` imports, with each package above it."""
    own = _module_name(path)
    package = own if path.name == "__init__.py" else own.rpartition(".")[0]
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base_parts = package.split(".")
                base_parts = base_parts[: len(base_parts) - (node.level - 1)]
                base = ".".join(p for p in [*base_parts, node.module or ""] if p)
            else:
                base = node.module or ""
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)
    closed: set[str] = set()
    for name in names:
        parts = name.split(".")
        closed.update(".".join(parts[:i]) for i in range(1, len(parts) + 1))
    return closed


def import_closure(entry: Path) -> dict[str, ast.AST]:
    """``{module path: tree}`` for ``entry`` and every first-party module it reaches."""
    seen: dict[str, ast.AST] = {}
    queue = [entry]
    while queue:
        path = queue.pop()
        key = str(path.relative_to(REPO))
        if key in seen:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=key)
        seen[key] = tree
        for name in _imported(path, tree):
            target = _module_file(name)
            if target is not None:
                queue.append(target)
    return seen


def _creates_cognito_client(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("client", "create_client")
        ):
            args = [*node.args, *(k.value for k in node.keywords)]
            if args and isinstance(args[0], ast.Constant) and args[0].value == COGNITO:
                return True
    return False


def _operations() -> dict[str, str]:
    model = botocore.session.get_session().get_service_model(COGNITO)
    return {xform_name(op): op for op in model.operation_names}


def cognito_calls(closure: dict[str, ast.AST]) -> dict[str, set[str]]:
    """``{IAM action: {module path, ...}}`` for every Cognito call in ``closure``."""
    operations = _operations()
    calls: dict[str, set[str]] = {}
    for key, tree in closure.items():
        if not _creates_cognito_client(tree):
            continue
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in operations
            ):
                action = f"{COGNITO}:{operations[node.func.attr]}"
                calls.setdefault(action, set()).add(key)
    return calls


@pytest.fixture(scope="module")
def calls() -> dict[str, set[str]]:
    return cognito_calls(import_closure(HANDLER))


# --------------------------------------------------------------- the checks


def test_the_scan_finds_the_cognito_calls_in_the_import_closure(calls) -> None:
    """Non-vacuity: the closure holds Cognito calls, so the grant check below is
    about something. If this fails, the scan stopped reading the modules that
    call Cognito, and the grant check would pass on nothing."""
    assert calls, "no Cognito call found in the sweeper's import closure"
    assert any(
        path.endswith("notifications/recipients.py")
        for paths in calls.values()
        for path in paths
    ), calls


def test_the_role_grants_exactly_the_reachable_cognito_calls(function, calls) -> None:
    env = (function.get("Environment") or {}).get("Variables") or {}
    grants = cognito_grants(function)
    if POOL_ENV in env:
        missing = sorted(set(calls) - set(grants))
        assert not missing, (
            f"{FUNCTION} has {POOL_ENV}, so its code can call Cognito, but its "
            f"role does not grant {missing} (called in "
            f"{sorted({p for a in missing for p in calls[a]})})"
        )
        extra = sorted(set(grants) - set(calls))
        assert not extra, f"{FUNCTION} grants {extra}, which its code never calls"
        unscoped = {
            action: [r for r in resources if not _is_pool_arn(r)]
            for action, resources in grants.items()
        }
        unscoped = {a: r for a, r in unscoped.items() if r}
        assert not unscoped, (
            f"{FUNCTION}'s Cognito grants must name only the stack's user pool: "
            f"{unscoped}"
        )
    else:
        assert not grants, (
            f"{FUNCTION} grants {sorted(grants)} but has no {POOL_ENV}, so its code "
            "never calls Cognito; the grant is dead"
        )


def test_without_a_pool_id_a_group_notice_never_reaches_cognito(
    function, monkeypatch
) -> None:
    """Under the function's template environment, the one Cognito path its notices
    could take (a group recipient) is refused before a client is created."""
    from idp_common.notifications import recipients, service
    from idp_common.notifications.exceptions import NotificationValidationError
    from idp_common.notifications.models import NotificationRequest

    env = (function.get("Environment") or {}).get("Variables") or {}
    if POOL_ENV in env:
        pytest.skip(f"{FUNCTION} has {POOL_ENV}; the grant check covers it")
    monkeypatch.delenv(POOL_ENV, raising=False)
    for name in env:
        monkeypatch.setenv(name, os.environ.get(name, "placeholder"))

    cognito = MagicMock(side_effect=AssertionError("a Cognito client was created"))
    with (
        patch.object(service, "NotificationStore", MagicMock()),
        patch.object(recipients, "_cognito_client", cognito),
        patch.object(recipients, "list_group_members", cognito),
    ):
        svc = service.create_notification_service()
        assert svc is not None, "NOTIFICATIONS_TABLE_NAME left the Inbox disabled"
        svc._settings_provider = MagicMock()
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
