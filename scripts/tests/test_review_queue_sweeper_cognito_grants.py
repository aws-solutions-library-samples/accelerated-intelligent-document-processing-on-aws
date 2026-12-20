# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The review queue sweeper's Cognito grants match the Cognito calls it can make.

``ReviewQueueSweeperFunction`` (``src/lambda/review_queue_sweeper``) imports the
review-queue and Inbox modules, and some of those call Amazon Cognito: for example
``idp_common.notifications.recipients`` expands a group recipient with
``ListUsersInGroup``, and ``idp_common.review_queues.annotators`` reads users and
their groups. Every one of those calls names a user pool, and the only pool id the
sweeper's code could be given is the ``USER_POOL_ID`` environment variable. So the
grant the function needs depends on its environment:

* with ``USER_POOL_ID`` set, the Inbox expands group recipients, so the role must
  grant every Cognito action the Inbox's own modules call; it may grant other
  Cognito actions its import closure calls, and nothing outside that closure; and
  every Cognito grant must name the stack's user pool and nothing else;
* without it, a group notice is refused before any Cognito call, so the role must
  grant no Cognito action at all, because such a grant would be dead.

The closure's other calls (``annotators``) are allowed but not demanded under a pool
id, because the scan does not model reachability: they run only when a caller hands
them a pool id, which the sweeper's code does not do, and demanding them would push
a grant nothing uses.

The sweeper is in the second case today: every notice it sends goes to one user,
and its environment has no ``USER_POOL_ID``. The behavioural test
``test_without_a_pool_id_a_group_notice_never_reaches_cognito`` checks the refusal
under the function's own environment, read from the template. The pool branch, which
the template does not exercise today, is held to its contract on synthetic roles by
``test_the_grant_rule_on_synthetic_roles``.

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
naming ``cognito-idp`` itself, and a module imported by a computed name. It also
over-attributes within a module: in a module that creates a Cognito client, a call
on any other object whose method happens to share a Cognito operation's name
(``list_users``, ``get_user``) is counted as a Cognito call. Reachability is not
modelled; the scan over-approximates to every call in the closure, which is why the
environment decides whether those calls need a grant.

The role is read strictly. Its statements come from the function's inline
``Policies`` and from any ``AWS::IAM::Policy`` or ``AWS::IAM::RolePolicy`` in the
template attached to the function's generated role (``<Function>Role``), the shape
this template uses to break a circular dependency. A statement wrapped in ``Fn::If``
is read through both arms, since either may be deployed. A policy that is not an inline
``Statement`` document, an ``Action`` that is not a plain string (``Fn::If``, for
instance), a ``NotAction``, an explicit ``Role``, ``ManagedPolicyArns``, or a managed
policy attached to the generated role fails the check instead of being skipped, so a
grant cannot hide in a shape the reader does not understand.
"""

from __future__ import annotations

import ast
import fnmatch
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
#: The stack's user pool, as the root template names it (short and long form).
POOL_RESOURCES = (
    {"Fn::GetAtt": "UserPool.Arn"},
    {"Fn::GetAtt": ["UserPool", "Arn"]},
)
#: The Inbox's own Cognito callers: any function with a pool id can reach them
#: through a group notice.
INBOX_ENTRY = (
    REPO / "lib" / "idp_common_pkg" / "idp_common" / "notifications" / "service.py"
)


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
def resources() -> dict:
    return yaml.load(TEMPLATE.read_text(encoding="utf-8"), Loader=_CfnLoader)[
        "Resources"
    ]


@pytest.fixture(scope="module")
def function(resources) -> dict:
    return resources[FUNCTION]["Properties"]


def _as_list(value) -> list:
    return value if isinstance(value, list) else [value]


def _document_statements(document, where: str) -> list[dict]:
    assert isinstance(document, dict) and "Statement" in document, (
        f"{where} has a policy this check cannot read: {document!r}"
    )
    out = []
    pending = list(_as_list(document["Statement"]))
    while pending:
        statement = pending.pop(0)
        if statement == {"Ref": "AWS::NoValue"}:
            continue
        if isinstance(statement, dict) and set(statement) == {"Fn::If"}:
            # A conditional statement: either arm may be the one deployed.
            arms = statement["Fn::If"]
            assert isinstance(arms, list) and len(arms) == 3, (
                f"{where} has a statement this check cannot read: {statement!r}"
            )
            pending.extend(arms[1:])
            continue
        assert isinstance(statement, dict) and "Effect" in statement, (
            f"{where} has a statement this check cannot read: {statement!r}"
        )
        out.append(statement)
    return out


def _attached(resources: dict, role_ref: dict) -> list[tuple[str, dict]]:
    """``(logical id, body)`` of every IAM policy resource naming ``role_ref``."""
    out = []
    for name, body in resources.items():
        if not isinstance(body, dict) or not str(body.get("Type", "")).startswith(
            "AWS::IAM::"
        ):
            continue
        props = body.get("Properties") or {}
        roles = _as_list(props.get("Roles") or []) + _as_list(
            props.get("RoleName") or []
        )
        if role_ref in roles:
            out.append((name, body))
    return out


def _statements(props: dict, resources: dict, function: str = FUNCTION) -> list[dict]:
    """Every statement of the function's role: its inline ``Policies`` and any IAM
    policy resource attached to its generated role. Fails on any role shape this
    reader cannot see into, rather than skipping it."""
    assert "Role" not in props, (
        f"{function} names an explicit Role; read its grants there instead"
    )
    assert "ManagedPolicyArns" not in props, (
        f"{function} attaches managed policies this check cannot read"
    )
    out = []
    for policy in props.get("Policies") or []:
        out.extend(_document_statements(policy, function))
    for name, body in _attached(resources, {"Ref": f"{function}Role"}):
        kind = body.get("Type")
        assert kind in ("AWS::IAM::Policy", "AWS::IAM::RolePolicy"), (
            f"{name} ({kind}) is attached to {function}'s role and this check "
            "cannot read it"
        )
        out.extend(
            _document_statements(
                (body.get("Properties") or {}).get("PolicyDocument"), name
            )
        )
    return out


def cognito_grants(
    props: dict, resources: dict, function: str = FUNCTION
) -> dict[str, list]:
    """``{action (lowercased): [resource, ...]}`` for every Allow that covers a
    ``cognito-idp`` action, a ``*`` action included."""
    grants: dict[str, list] = {}
    for statement in _statements(props, resources, function):
        assert "NotAction" not in statement, (
            f"{function} has a NotAction statement this check cannot read"
        )
        actions = _as_list(statement.get("Action") or [])
        for action in actions:
            assert isinstance(action, str), (
                f"{function} has an Action this check cannot read: {action!r}"
            )
        if statement.get("Effect") != "Allow":
            continue
        for action in actions:
            lowered = action.lower()
            if lowered == "*" or lowered.startswith(f"{COGNITO}:"):
                grants.setdefault(lowered, []).extend(
                    _as_list(statement.get("Resource"))
                )
    return grants


def _is_pool_arn(resource) -> bool:
    if resource in POOL_RESOURCES:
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


@pytest.fixture(scope="module")
def inbox_calls() -> dict[str, set[str]]:
    return cognito_calls(import_closure(INBOX_ENTRY))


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


def test_the_inbox_calls_are_part_of_the_sweepers_closure(calls, inbox_calls) -> None:
    """Non-vacuity for the pool branch: the Inbox's group expansion is found, and
    the sweeper's closure contains it."""
    assert inbox_calls, "no Cognito call found in the Inbox modules"
    assert set(inbox_calls) <= set(calls), (inbox_calls, calls)


def test_the_role_is_read(function, resources) -> None:
    """Non-vacuity for the grant side: the role's statements are read at all."""
    assert _statements(function, resources), f"no statement read from {FUNCTION}"


def grant_problems(
    props: dict,
    resources: dict,
    calls: dict[str, set[str]],
    inbox_calls: dict[str, set[str]],
    function: str = FUNCTION,
) -> list[str]:
    """Every way ``function``'s Cognito grants disagree with the calls its code can
    make; empty when they agree."""
    env = (props.get("Environment") or {}).get("Variables") or {}
    grants = cognito_grants(props, resources, function)
    if POOL_ENV not in env:
        if grants:
            return [
                f"{function} grants {sorted(grants)} but has no {POOL_ENV}, so its "
                "code never calls Cognito; the grant is dead"
            ]
        return []
    problems = []
    # A wildcard action covers the calls it matches; the "never calls" check below
    # is what rejects it.
    missing = sorted(
        a
        for a in inbox_calls
        if not any(fnmatch.fnmatchcase(a.lower(), g) for g in grants)
    )
    if missing:
        problems.append(
            f"{function} has {POOL_ENV}, so a group notice expands through "
            f"Cognito, but its role does not grant {missing} (called in "
            f"{sorted({p for a in missing for p in inbox_calls[a]})})"
        )
    extra = sorted(set(grants) - {a.lower() for a in calls})
    if extra:
        problems.append(f"{function} grants {extra}, which its code never calls")
    unscoped = {
        action: [r for r in where if not _is_pool_arn(r)]
        for action, where in grants.items()
    }
    unscoped = {a: r for a, r in unscoped.items() if r}
    if unscoped:
        problems.append(
            f"{function}'s Cognito grants must name only the stack's user pool: "
            f"{unscoped}"
        )
    return problems


def test_the_role_grants_match_the_cognito_calls_it_can_make(
    function, resources, calls, inbox_calls
) -> None:
    assert not grant_problems(function, resources, calls, inbox_calls)


#: Every Cognito call in the sweeper's import closure, as ``(IAM action, module)``.
#: Each of these needs a user pool id, and in these two modules that id comes only
#: from ``USER_POOL_ID`` (``recipients``) or from a caller that holds one
#: (``annotators``, reached only through ``create_review_queue_service``, which the
#: sweeper does not call). That is why the "no ``USER_POOL_ID``, no grant" branch of
#: ``grant_problems`` is sound for this function. The branch cannot see a call that
#: gets its pool id some other way, such as a hard-coded id or another variable, so
#: the set is pinned exactly: a new Cognito call anywhere in the closure, the
#: handler included, fails here until someone decides whether the function needs
#: ``USER_POOL_ID`` and a grant, and updates this set.
PINNED_COGNITO_CALLS = frozenset(
    {
        (
            "cognito-idp:AdminListGroupsForUser",
            "lib/idp_common_pkg/idp_common/review_queues/annotators.py",
        ),
        (
            "cognito-idp:ListUsers",
            "lib/idp_common_pkg/idp_common/review_queues/annotators.py",
        ),
        (
            "cognito-idp:ListUsersInGroup",
            "lib/idp_common_pkg/idp_common/notifications/recipients.py",
        ),
        (
            "cognito-idp:ListUsersInGroup",
            "lib/idp_common_pkg/idp_common/review_queues/annotators.py",
        ),
    }
)


def test_no_cognito_call_is_added_to_the_sweeper_without_a_decision(calls) -> None:
    """A Cognito call that does not depend on ``USER_POOL_ID`` would pass the grant
    check above with no grant at all, and fail at runtime with an access-denied
    error. Pinning the closure's calls makes any new one a test failure."""
    found = {(action, path) for action, paths in calls.items() for path in paths}
    added = sorted(found - PINNED_COGNITO_CALLS)
    removed = sorted(PINNED_COGNITO_CALLS - found)
    assert not added, (
        f"new Cognito call(s) in {FUNCTION}'s import closure, unaccounted for in "
        f"PINNED_COGNITO_CALLS: {added}. Give the "
        f"function {POOL_ENV} and a grant scoped to the user pool if it needs the "
        "call, then add it to PINNED_COGNITO_CALLS"
    )
    assert not removed, (
        f"Cognito call(s) no longer in {FUNCTION}'s import closure: {removed}; "
        "remove them from PINNED_COGNITO_CALLS"
    )


_POOL_ENV = {"Environment": {"Variables": {POOL_ENV: {"Ref": "UserPool"}}}}


def _policy(action, resource=POOL_RESOURCES[0]) -> dict:
    return {"Statement": [{"Effect": "Allow", "Action": action, "Resource": resource}]}


@pytest.mark.parametrize(
    ("props", "attached", "expected"),
    [
        pytest.param({}, None, None, id="no-pool-no-grant"),
        pytest.param(
            {"Policies": [_policy("cognito-idp:ListUsersInGroup")]},
            None,
            "the grant is dead",
            id="no-pool-dead-grant",
        ),
        pytest.param(
            {},
            _policy("cognito-idp:ListUsersInGroup"),
            "the grant is dead",
            id="no-pool-dead-grant-in-attached-policy",
        ),
        pytest.param(
            {**_POOL_ENV, "Policies": [_policy("cognito-idp:ListUsersInGroup")]},
            None,
            None,
            id="pool-inbox-grant-on-pool",
        ),
        pytest.param(
            {
                **_POOL_ENV,
                "Policies": [
                    _policy(
                        "cognito-idp:listusersingroup",
                        {"Fn::GetAtt": ["UserPool", "Arn"]},
                    )
                ],
            },
            None,
            None,
            id="pool-lowercase-action-long-form-getatt",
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
            "the grant is dead",
            id="no-pool-grant-in-conditional-statement",
        ),
        pytest.param(
            {
                **_POOL_ENV,
                "Policies": [
                    _policy(
                        "cognito-idp:ListUsersInGroup",
                        {
                            "Fn::Sub": "arn:${AWS::Partition}:cognito-idp:"
                            "${AWS::Region}:${AWS::AccountId}:userpool/${UserPool}"
                        },
                    )
                ],
            },
            None,
            None,
            id="pool-inbox-grant-on-sub-arn",
        ),
        pytest.param(
            {**_POOL_ENV, "Policies": [_policy("cognito-idp:*")]},
            None,
            "grants ['cognito-idp:*'], which its code never calls",
            id="pool-wildcard-action",
        ),
        pytest.param(_POOL_ENV, None, "does not grant", id="pool-missing-grant"),
        pytest.param(
            {**_POOL_ENV, "Policies": [_policy("cognito-idp:ListUsersInGroup", "*")]},
            None,
            "must name only the stack's user pool",
            id="pool-wildcard-resource",
        ),
        pytest.param(
            {
                **_POOL_ENV,
                "Policies": [
                    _policy(["cognito-idp:ListUsersInGroup", "cognito-idp:DeleteUser"])
                ],
            },
            None,
            "which its code never calls",
            id="pool-uncalled-action",
        ),
    ],
)
def test_the_grant_rule_on_synthetic_roles(
    props, attached, expected, calls, inbox_calls
) -> None:
    """The rule itself, on roles the template does not hold today: the pool branch
    in particular, which the sweeper's real role never reaches."""
    resources: dict = {}
    if attached is not None:
        resources["Attached"] = {
            "Type": "AWS::IAM::Policy",
            "Properties": {
                "Roles": [{"Ref": "SyntheticRole"}],
                "PolicyDocument": attached,
            },
        }
    problems = grant_problems(props, resources, calls, inbox_calls, "Synthetic")
    if expected is None:
        assert not problems
    else:
        assert any(expected in p for p in problems), problems


@pytest.mark.parametrize(
    ("props", "attached", "message"),
    [
        pytest.param({"Role": "x"}, None, "explicit Role", id="explicit-role"),
        pytest.param(
            {"ManagedPolicyArns": ["x"]}, None, "managed policies", id="managed-arns"
        ),
        pytest.param(
            {"Policies": ["SomeManagedPolicy"]}, None, "cannot read", id="str"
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
            "cannot read it",
            id="attached-managed-policy",
        ),
    ],
)
def test_the_role_reader_refuses_shapes_it_cannot_read(
    props, attached, message, calls, inbox_calls
) -> None:
    resources: dict = {}
    if attached is not None:
        resources["Attached"] = {
            **attached,
            "Properties": {"Roles": [{"Ref": "SyntheticRole"}]},
        }
    with pytest.raises(AssertionError, match=message):
        grant_problems(props, resources, calls, inbox_calls, "Synthetic")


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
