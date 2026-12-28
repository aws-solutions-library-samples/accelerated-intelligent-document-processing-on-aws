# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""No harness path creates a Cognito user with an emailed invitation unless it is listed.

The CI account sends Cognito's invitation emails through the default email
configuration, whose daily quota there is about a dozen (measured from CloudTrail
over two days). Every email the harness causes is one fewer for the rest of the day,
and once the quota is spent `AdminCreateUser` is refused with LimitExceededException,
the stack's `createUser` answers HTTP 500, and whichever run is creating a user
fails for a reason that has nothing to do with the change it was testing. Three
shapes send one:

* a direct ``admin_create_user(...)`` (boto3) or ``admin-create-user`` (CLI) call
  without ``MessageAction=SUPPRESS``;
* a call to the stack's own ``createUser`` operation, whose resolver
  (``src/lambda/user_management``) creates the user with
  ``DesiredDeliveryMediums=["EMAIL"]``;
* a users-table user row written without ``source: "cognito"``, which the table's
  stream (``src/lambda/user_sync``) turns into an ``AdminCreateUser`` with an emailed
  invitation.

The first is refused outright. The other two are allowed only in a file listed in
:data:`INVITE_EMAIL_ALLOWLIST`, which states why that path needs the product's own
create and pins how many such sites the file holds, so a new one in a listed file
still fails. Scanned: every tracked, non-test ``.py`` file under ``scripts/`` and the
SDK (``lib/idp_sdk/idp_sdk``), which the harness drives; parsed, not grepped, so a
mention in a comment or a docstring is not a site.

What it recognises, and so what it does not: a direct ``admin_create_user`` call by
that name; a CLI ``admin-create-user`` in a list or tuple literal or passed to any
call as separate string arguments; the literal operation name ``createUser``; and a
dict literal that is a users-table user row (a ``USER#`` ``PK`` with fields beyond
the key, or ``userId`` and ``email``) whose ``source`` is not exactly ``"cognito"``.
It does not see a boto3 method reached through a variable or ``getattr``, a CLI
command written as one shell string, an operation name built at run time, a row
built key by key, or the matrix's own operation list in
``scripts/api_rbac_expectations.yaml``. It is a tripwire for the ordinary shapes,
not a proof that nothing else sends an invitation.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path
from typing import Dict, List, Tuple

import gate_premises
import pytest

pytestmark = pytest.mark.unit

REPO = gate_premises.REPO_ROOT
SCANNED_ROOTS = ("scripts/", "lib/idp_sdk/idp_sdk/")
CREATE_OPERATION = "createUser"
#: The keys that make a dict literal a users-table user row, besides a USER# PK.
USER_ROW_KEYS = {"userId", "email"}

#: Files allowed to cause emailed invitations, each with why and how many sites it
#: holds (``createUser`` operation names plus user rows without ``source``). The
#: count is pinned: a new site in a listed file fails until it is recorded here, and
#: a listed file with fewer sites fails until the count comes down.
INVITE_EMAIL_ALLOWLIST: Dict[str, Tuple[int, str]] = {
    "scripts/test_api_rbac.py": (
        3,
        "The RBAC matrix's createUser[Admin] cell exists to test the createUser "
        "operation itself. It makes the real create (and so sends one invitation) "
        "only when IDP_RBAC_REAL_CREATE is not 0, which CI sets on the nightly "
        "primary run alone; every other run sends an address the resolver rejects "
        "before any write. The sites are the operation's name in apply_dynamic_args.",
    ),
    "lib/idp_sdk/idp_sdk/_core/tenancy_verify.py": (
        2,
        "`idp-cli tenancy verify` (a product command) creates its users through the "
        "stack's own createUser on purpose, so the run exercises the API's tenant "
        "validation rather than writing rows directly. The harness runs it in the "
        "weekly tenant-isolation probe only: two invitations a week. The second "
        "site is the command's own record of each user it created "
        "(email and userId), which the scan reads as a row shape.",
    ),
    "scripts/security/live_checks/verify_execution_scope.py": (
        1,
        "Writes USER# rows to a throwaway table the script creates itself with "
        "the UsersTable key schema (its TABLE_NAME, not a stack's table), which "
        "has no stream to user_sync, so no account is created from them.",
    ),
    "scripts/sdlc/terraform_migration_test.py": (
        1,
        "The seed creates its Author through the old deployment's own createUser, "
        "so the users-table row and scope are written by that release's code in "
        "its shape; the verify phase then checks that row survived the migration. "
        "One invitation per weekly migration run.",
    ),
    "scripts/sdlc/terraform_upgrade_test.py": (
        1,
        "As terraform_migration_test.py: the seed's Author is created by the "
        "previous release's createUser so the upgrade is checked against a row that "
        "release wrote. One invitation per weekly upgrade run.",
    ),
    "scripts/ux_test_session.py": (
        1,
        "Setting up a long-lived UX persona that needs a users-table row (an "
        "Annotator, or one given --profiles) creates it through the stack's own "
        "user management, so the row is the product's, not a re-implementation. It "
        "runs only when such a persona does not exist yet, by hand.",
    ),
}


@functools.lru_cache(maxsize=1)
def _files() -> Tuple[str, ...]:
    return tuple(
        path
        for path in gate_premises.tracked_files()
        if path.endswith(".py")
        and path.startswith(SCANNED_ROOTS)
        and "/tests/" not in path
        and not path.startswith("scripts/tests/")
        and not Path(path).name.startswith("test_")
        or path == "scripts/test_api_rbac.py"
    )


def _docstring_nodes(tree: ast.AST) -> set:
    found = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            body = getattr(node, "body", [])
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
            ):
                found.add(id(body[0].value))
    return found


def _keyword(call: ast.Call, name: str):
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _strings(nodes) -> List[str]:
    return [
        n.value
        for n in nodes
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]


def _cli_create_unsuppressed(values: List[str]) -> bool:
    """A CLI argument sequence naming admin-create-user without SUPPRESS."""
    if "admin-create-user" not in values:
        return False
    i = values.index("--message-action") if "--message-action" in values else -1
    return i < 0 or i + 1 >= len(values) or values[i + 1] != "SUPPRESS"


def _text(node) -> str:
    """The literal text of a string or f-string node, '' for anything else."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            v.value
            for v in node.values
            if isinstance(v, ast.Constant) and isinstance(v.value, str)
        )
    if isinstance(node, ast.Dict):  # a DynamoDB typed value, {"S": ...}
        for k, v in zip(node.keys, node.values):
            if isinstance(k, ast.Constant) and k.value == "S":
                return _text(v)
    return ""


def _is_user_row(node: ast.Dict) -> Tuple[bool, bool]:
    """``(is a users-table user row, marked source "cognito")``.

    A row is what src/lambda/user_sync acts on: a ``PK`` beginning ``USER#``, or the
    ``userId`` and ``email`` a user row carries. It is left alone only when ``source``
    is exactly ``"cognito"``, the value user_sync compares with.
    """
    fields = {
        k.value: v
        for k, v in zip(node.keys, node.values)
        if isinstance(k, ast.Constant)
    }
    if set(fields) <= {"PK", "SK"}:
        return False, False  # a key, for a read or a delete, not a row
    is_row = _text(fields.get("PK")).startswith("USER#") or USER_ROW_KEYS <= set(fields)
    return is_row, _text(fields.get("source")) == "cognito"


def scan(path: str, source: str) -> Dict[str, List[int]]:
    """``{"unsuppressed": [lines], "operation": [lines], "row": [lines]}``."""
    tree = ast.parse(source, filename=path)
    docstrings = _docstring_nodes(tree)
    out: Dict[str, List[int]] = {"unsuppressed": [], "operation": [], "row": []}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else getattr(func, "id", "")
            )
            if name == "admin_create_user":
                action = _keyword(node, "MessageAction")
                if not (
                    isinstance(action, ast.Constant) and action.value == "SUPPRESS"
                ):
                    out["unsuppressed"].append(node.lineno)
            # A CLI create passed to a helper as separate arguments.
            if _cli_create_unsuppressed(_strings(node.args)):
                out["unsuppressed"].append(node.lineno)
        elif isinstance(node, (ast.List, ast.Tuple)):
            if _cli_create_unsuppressed(_strings(node.elts)):
                out["unsuppressed"].append(node.lineno)
        elif isinstance(node, ast.Constant) and node.value == CREATE_OPERATION:
            if id(node) not in docstrings:
                out["operation"].append(node.lineno)
        elif isinstance(node, ast.Dict):
            is_row, marked = _is_user_row(node)
            if is_row and not marked:
                out["row"].append(node.lineno)
    return out


@functools.lru_cache(maxsize=1)
def _findings() -> Dict[str, Dict[str, List[int]]]:
    found = {}
    for path in _files():
        result = scan(path, (REPO / path).read_text(encoding="utf-8"))
        if any(result.values()):
            found[path] = result
    return found


def test_the_scan_reads_the_harness():
    """Non-vacuity: the files the allowlist names, and the users' own setup, are read."""
    files = set(_files())
    for path in (*INVITE_EMAIL_ALLOWLIST, "scripts/rbac_common.py"):
        assert path in files, path


def test_no_harness_call_creates_a_user_without_suppressing_the_invitation():
    """``MessageAction=SUPPRESS`` on every direct create; no list can excuse one."""
    unsuppressed = {
        path: result["unsuppressed"]
        for path, result in _findings().items()
        if result["unsuppressed"]
    }
    assert not unsuppressed, (
        "These create a Cognito user that is emailed an invitation, which spends the "
        "CI account's small daily quota; pass MessageAction='SUPPRESS' (boto3) or "
        f"--message-action SUPPRESS (CLI) and set the password directly: {unsuppressed}"
    )


def test_invitation_sending_paths_are_listed_with_their_count():
    """A createUser call or an unmarked user row only in a listed file, at its count."""
    problems = {}
    for path, result in _findings().items():
        sites = len(result["operation"]) + len(result["row"])
        if not sites:
            continue
        expected = INVITE_EMAIL_ALLOWLIST.get(path, (0, ""))[0]
        if sites != expected:
            problems[path] = {
                "createUser sites": result["operation"],
                "user rows without source": result["row"],
                "pinned": expected,
            }
    for path, (expected, _) in INVITE_EMAIL_ALLOWLIST.items():
        if path not in _findings() and expected:
            problems[path] = {"pinned": expected, "found": 0}
    assert not problems, (
        "Each site makes the product send a Cognito invitation email. Where a step "
        "only needs a user to exist, create it with admin_create_user and "
        "MessageAction='SUPPRESS', set its password, and write any users-table row "
        "with source: 'cognito'. Where the step tests the product's createUser "
        "itself, list the file in INVITE_EMAIL_ALLOWLIST with why and its count: "
        f"{problems}"
    )


@pytest.mark.parametrize(
    "snippet, kind",
    [
        ("c.admin_create_user(UserPoolId='p', Username='u')\n", "unsuppressed"),
        (
            "c.admin_create_user(UserPoolId='p', MessageAction='RESEND')\n",
            "unsuppressed",
        ),
        (
            "args = ['cognito-idp', 'admin-create-user', '--username', 'u']\n",
            "unsuppressed",
        ),
        ("api(url, token, 'createUser', {})\n", "operation"),
        ("row = {'userId': 'x', 'email': 'e', 'persona': 'Author'}\n", "row"),
        (
            "aws.run('cognito-idp', 'admin-create-user', '--username', 'u')\n",
            "unsuppressed",
        ),
        ("row = {'PK': {'S': f'USER#{u}'}, 'SK': {'S': 'x'}, 'v': 1}\n", "row"),
        ("row = {'userId': 'x', 'email': 'e', 'source': 'api'}\n", "row"),
    ],
)
def test_the_scan_catches_each_shape(snippet, kind):
    assert scan("synthetic.py", snippet)[kind], snippet


@pytest.mark.parametrize(
    "snippet",
    [
        "c.admin_create_user(UserPoolId='p', MessageAction='SUPPRESS')\n",
        "args = ['admin-create-user', '--message-action', 'SUPPRESS']\n",
        "row = {'userId': 'x', 'email': 'e', 'persona': 'A', 'source': 'cognito'}\n",
        "row = {'PK': {'S': 'USER#1'}, 'email': 'e', 'source': {'S': 'cognito'}}\n",
        "key = {'PK': {'S': 'USER#1'}, 'SK': {'S': 'USER#1'}}\n",
        "aws.run('admin-create-user', '--message-action', 'SUPPRESS')\n",
        "def f():\n    '''createUser'''\n",
        "# createUser\n",
    ],
)
def test_the_scan_leaves_the_safe_shapes_alone(snippet):
    assert not any(scan("synthetic.py", snippet).values()), snippet
