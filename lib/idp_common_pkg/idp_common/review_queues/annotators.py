# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Who the Annotators are: the members of the Cognito ``Annotator`` group.

The group is the source of truth because it is what authorizes every HITL API call
(``cognito:groups`` in the caller's token), and it is what User Management and the
external IdP mapping (``ExternalIdPAnnotatorGroupName``) write. The UsersTable
``persona`` holds one role per user, so an Admin who is also an Annotator does not
read as one there; it is used only for the Annotator's ``allowedTestSets`` scope.

No ``idp_common`` wrapper exists for Cognito, so this calls boto3 directly.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from .models import UserInfo

ANNOTATOR_GROUP = "Annotator"


def _client(state: dict[str, Any], client_factory: Optional[Callable[[], Any]]):
    if "c" not in state:
        if client_factory:
            state["c"] = client_factory()
        else:
            import boto3

            state["c"] = boto3.client("cognito-idp")
    return state["c"]


def cognito_user_lookup(
    user_pool_id: str, client_factory: Optional[Callable[[], Any]] = None
) -> Callable[[str], Optional[UserInfo]]:
    """A ``user_lookup``: one user's Cognito groups, by email."""
    state: dict[str, Any] = {}

    def lookup(email: str) -> Optional[UserInfo]:
        client = _client(state, client_factory)
        safe = email.replace("\\", "").replace('"', "")
        users = client.list_users(
            UserPoolId=user_pool_id, Filter=f'email = "{safe}"', Limit=2
        ).get("Users", [])
        if not users:
            return UserInfo(email=email, exists=False)
        groups = client.admin_list_groups_for_user(
            UserPoolId=user_pool_id, Username=users[0]["Username"]
        ).get("Groups", [])
        attributes = {
            a.get("Name"): a.get("Value")
            for a in users[0].get("Attributes", [])
            if a.get("Name")
        }
        return UserInfo(
            email=email,
            exists=True,
            groups=frozenset(g["GroupName"] for g in groups),
            issued_email=str(attributes.get("email") or ""),
            sub=str(attributes.get("sub") or ""),
        )

    return lookup


def cognito_groups_lookup(
    user_pool_id: str, client_factory: Optional[Callable[[], Any]] = None
) -> Callable[[str, str], Optional[frozenset[str]]]:
    """A lookup of one user's current Cognito groups, by username, else by email.

    Returns ``None`` when the account does not exist or is disabled, which a caller
    re-checking a role must read as "no role". The username (``cognito:username``)
    names the account exactly; the email, the address as issued, is used only when
    no username was recorded. A failed call raises.
    """
    state: dict[str, Any] = {}

    def lookup(username: str, email: str = "") -> Optional[frozenset[str]]:
        client = _client(state, client_factory)
        if username:
            safe = username.replace("\\", "").replace('"', "")
            attribute = "username"
        elif email:
            safe = email.replace("\\", "").replace('"', "")
            attribute = "email"
        else:
            return None
        users = client.list_users(
            UserPoolId=user_pool_id, Filter=f'{attribute} = "{safe}"', Limit=2
        ).get("Users", [])
        if len(users) != 1 or users[0].get("Enabled") is False:
            return None
        groups: set[str] = set()
        kwargs: dict[str, Any] = {
            "UserPoolId": user_pool_id,
            "Username": users[0]["Username"],
        }
        while True:
            page = client.admin_list_groups_for_user(**kwargs)
            groups.update(g["GroupName"] for g in page.get("Groups", []))
            token = page.get("NextToken")
            if not token:
                return frozenset(groups)
            kwargs["NextToken"] = token

    return lookup


def is_annotator(lookup: Callable[[str], Optional[UserInfo]], email: str) -> bool:
    info = lookup(email)
    return bool(info and info.exists and ANNOTATOR_GROUP in info.groups)


def annotator_emails(
    user_pool_id: str, client_factory: Optional[Callable[[], Any]] = None
) -> list[str]:
    """Every enabled member of the Annotator group, by email, sorted."""
    client = _client({}, client_factory)
    emails: set[str] = set()
    kwargs: dict[str, Any] = {"UserPoolId": user_pool_id, "GroupName": ANNOTATOR_GROUP}
    while True:
        page = client.list_users_in_group(**kwargs)
        for user in page.get("Users", []):
            if user.get("Enabled") is False:
                continue
            for attr in user.get("Attributes", []):
                if attr.get("Name") == "email" and attr.get("Value"):
                    emails.add(str(attr["Value"]).lower())
        token = page.get("NextToken")
        if not token:
            return sorted(emails)
        kwargs["NextToken"] = token


def _group_members(client: Any, user_pool_id: str, group: str) -> list[dict[str, Any]]:
    """Every enabled member of a Cognito group, as ``ListUsersInGroup`` users."""
    users: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {"UserPoolId": user_pool_id, "GroupName": group}
    while True:
        page = client.list_users_in_group(**kwargs)
        users.extend(u for u in page.get("Users", []) if u.get("Enabled") is not False)
        token = page.get("NextToken")
        if not token:
            return users
        kwargs["NextToken"] = token


def annotator_candidates(
    user_pool_id: str, client_factory: Optional[Callable[[], Any]] = None
) -> list[UserInfo]:
    """Every enabled Annotator as a ``UserInfo``, sorted by lowercased email.

    Each carries the address as stored and the ``sub`` (what a scope lookup needs)
    and its groups as far as assignment cares: ``Annotator``, and ``Admin`` for a
    member of that group too, whose scope is never looked up. Two group listings,
    whatever the number of Annotators.
    """
    client = _client({}, client_factory)

    def attributes(user: dict[str, Any]) -> dict[str, str]:
        return {
            str(a.get("Name")): str(a.get("Value") or "")
            for a in user.get("Attributes", [])
            if a.get("Name")
        }

    admins = {u.get("Username") for u in _group_members(client, user_pool_id, "Admin")}
    out: dict[str, UserInfo] = {}
    for user in _group_members(client, user_pool_id, ANNOTATOR_GROUP):
        attrs = attributes(user)
        email = attrs.get("email", "")
        if not email:
            continue
        groups = {ANNOTATOR_GROUP} | (
            {"Admin"} if user.get("Username") in admins else set()
        )
        out[email.lower()] = UserInfo(
            email=email.lower(),
            exists=True,
            groups=frozenset(groups),
            issued_email=email,
            sub=attrs.get("sub", ""),
        )
    return [out[k] for k in sorted(out)]


#: Persona precedence, highest first: the same order User Management derives a
#: user's persona from their groups in (``_determine_persona_from_groups``).
_PERSONA_ORDER = ("Admin", "Author", "Reviewer", "Annotator", "Viewer")

#: Marks a UsersTable record created from an existing Cognito account, so the
#: user-sync stream doesn't try to create that account again.
COGNITO_SOURCE = "cognito"


def persona_for_groups(groups: frozenset[str] | set[str]) -> str:
    return next((p for p in _PERSONA_ORDER if p in groups), "Viewer")


def cognito_account(
    user_pool_id: str, email: str, client_factory: Optional[Callable[[], Any]] = None
) -> Optional[dict[str, Any]]:
    """``{username, sub, email, groups, created_at}`` of the Cognito account for
    ``email``. ``email`` is the address as Cognito stores it, letter case included."""
    client = _client({}, client_factory)
    safe = email.replace("\\", "").replace('"', "")
    users = client.list_users(
        UserPoolId=user_pool_id, Filter=f'email = "{safe}"', Limit=2
    ).get("Users", [])
    if not users:
        return None
    user = users[0]
    groups = client.admin_list_groups_for_user(
        UserPoolId=user_pool_id, Username=user["Username"]
    ).get("Groups", [])
    attributes = {
        a.get("Name"): a.get("Value")
        for a in user.get("Attributes", [])
        if a.get("Name")
    }
    sub = attributes.get("sub") or ""
    created = user.get("UserCreateDate")
    return {
        "username": user["Username"],
        "sub": sub or "",
        "email": str(attributes.get("email") or ""),
        "groups": frozenset(g["GroupName"] for g in groups),
        "created_at": created.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
        if hasattr(created, "strftime")
        else None,
    }
