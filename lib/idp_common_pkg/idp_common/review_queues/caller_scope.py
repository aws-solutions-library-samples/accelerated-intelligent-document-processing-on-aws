# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Who is calling a review operation, and their configuration-profile scope.

The review queue resolver and the bulk review resolver build their caller from
verified claims with :func:`review_identity_from_claims`, so the two agree on the
one thing that matters most: the scope lookup receives the caller's email and sub
**exactly as the claims carry them**. ``EmailIndex`` matches the stored address
exactly and user management stores it as typed, so a lowercased address misses the
row of a user whose stored address has capitals, and a miss reads as "unrestricted"
when the row has no ``SUB#`` pointer.

The lowercased address (:attr:`ReviewIdentity.email`) is a separate value: it is
what owner fields, history, drafts, membership lists and display use, as they did
before. ``scripts/tests/test_scope_lookup_fail_closed.py`` (rule SCOPE7) fails when
a case-changed identity reaches a scope lookup.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from idp_common.cognito_groups import groups_from_claim
from idp_common.config_scope import (
    caller_email_from_claims,
    caller_sub_from_claims,
    resolve_allowed_config_versions,
)
from idp_common.notifications import recipient_key_from_claims

from .models import UserInfo

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReviewIdentity:
    """A review caller, from verified claims, with their scope resolved.

    ``email`` is lowercased (owner, history, membership and display);
    ``issued_email`` is the claim as issued, the value the scope lookup and a bulk
    job's re-check use. ``allowed_versions`` is ``None`` for an unscoped caller.
    """

    reviewer_key: str
    email: str
    issued_email: str
    sub: str
    username: str
    groups: frozenset[str]
    is_admin: bool
    allowed_versions: Optional[list[str]]


def user_scope_lookup(
    *,
    cache: Any,
    dynamodb: Any = None,
    users_table_name: Optional[str] = None,
) -> Callable[[UserInfo], Optional[list[str]]]:
    """A ``scope_lookup`` for the review service: another user's scope.

    Used when an Admin assigns an item to someone, so the assignee is held to the
    same configuration-profile scope their own calls are. The lookup receives the
    address as the user directory stores it and the ``sub``, never the lowercased
    key. It raises whenever the scope cannot be evaluated; the service refuses the
    assignment then. Without ``dynamodb`` a resource is built on first use.
    """
    state: dict[str, Any] = {"ddb": dynamodb}

    def lookup(info: UserInfo) -> Optional[list[str]]:
        if state["ddb"] is None:
            import boto3

            state["ddb"] = boto3.resource("dynamodb")
        return resolve_allowed_config_versions(
            info.issued_email,
            users_table_name=users_table_name or os.environ.get("USERS_TABLE_NAME", ""),
            dynamodb=state["ddb"],
            caller_sub=info.sub,
            cache=cache,
        )

    return lookup


def _groups(claims: Mapping[str, Any]) -> frozenset[str]:
    return frozenset(groups_from_claim(claims.get("cognito:groups")))


def review_identity_from_claims(
    claims: Optional[Mapping[str, Any]],
    *,
    surface: str,
    dynamodb: Any,
    cache: Any,
    users_table_name: Optional[str] = None,
) -> ReviewIdentity:
    """The caller named by ``claims``, with their configuration-profile scope.

    Admins are never looked up. For everyone else the scope fails closed: a lookup
    that cannot be evaluated refuses the request with ``OUT_OF_SCOPE``. A caller
    with no identity at all is refused with ``ROLE``. ``surface`` names the API in
    the refusal log lines (``review-queue``, ``bulk review``).
    """
    claims = claims or {}
    # Two deliberately different forms of the caller's identity, two lines apart.
    # `reviewer_key` is case-folded: it names the reviewer's rows (owner, Inbox,
    # job list) and binds their page tokens, compared case-insensitively. The
    # scope lookup below must use the address AS ISSUED instead: EmailIndex
    # matches the stored address exactly (rule SCOPE7). Do not unify them.
    try:
        reviewer_key = recipient_key_from_claims(claims)
    except Exception:
        logger.warning("Rejecting %s request code=ROLE: no caller identity", surface)
        raise PermissionError("ROLE: no caller identity") from None
    issued_email = caller_email_from_claims(claims)
    sub = caller_sub_from_claims(claims)
    groups = _groups(claims)
    is_admin = "Admin" in groups
    allowed_versions = None
    if not is_admin:
        try:
            allowed_versions = resolve_allowed_config_versions(
                issued_email,
                users_table_name=users_table_name
                or os.environ.get("USERS_TABLE_NAME", ""),
                dynamodb=dynamodb,
                caller_sub=sub,
                cache=cache,
            )
        except Exception:
            logger.warning(
                "Rejecting %s request code=OUT_OF_SCOPE: scope lookup failed", surface
            )
            raise PermissionError("OUT_OF_SCOPE: scope lookup failed") from None
    return ReviewIdentity(
        reviewer_key=reviewer_key,
        email=issued_email.lower(),
        issued_email=issued_email,
        sub=sub,
        username=str(claims.get("cognito:username") or ""),
        groups=groups,
        is_admin=is_admin,
        allowed_versions=allowed_versions,
    )
