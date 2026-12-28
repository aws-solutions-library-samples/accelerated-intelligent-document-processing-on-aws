# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Which IAM roles hold which Workflow API service roles (docs/workflows-api.md).

A role holds a service role through one of two registrations, and the IAM route admits
the union of the two:

* **An extension's registration**, on its ``InstalledFeatures`` row (written by the
  feature platform's ``registerFeature``): ``workflowServicePrincipals`` maps role ARNs
  to service roles, and counts only while ``workflowServiceRolesStatus`` is
  ``approved``. ``approve_feature`` is what an Admin's ``approveFeatureServiceRoles``
  does to a ``pending`` one.
* **An Admin's direct registration** of a principal that is not an extension, such as
  a customer system: an item in ``WorkflowsTable`` under ``SVC#<role key>``.

Neither is an IAM policy, a role name pattern or a tag, because anyone who can create or
tag a role could then grant themselves a service role.

``roles_for`` is what the IAM route calls on every request. It caches what it reads for
at most ``CACHE_SECONDS`` per execution environment, so a revoked registration stops
admitting its role within that bound, and it fails closed: any read error gives no
roles, and the failure is not cached.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Optional

from .cases import now_iso

logger = logging.getLogger(__name__)

SERVICE_ROLES = frozenset(
    {"designer", "case-starter", "verdict-confirmer", "policy-librarian"}
)
#: The longest a registration change takes to reach the IAM route's decision.
CACHE_SECONDS = 60.0
APPROVED, PENDING = "approved", "pending"
SVC_PREFIX = "SVC#"
SVC_SK = "SVC"

#: A plain IAM role ARN: no wildcard, no assumed-role session, path optional.
ROLE_ARN = re.compile(
    r"^arn:(aws[a-z-]*):iam::(\d{12}):role/((?:[\w+=,.@-]+/)*)([\w+=,.@-]{1,64})$"
)


class ServiceRoleError(ValueError):
    """A registration request that cannot be carried out as given."""


class NoPendingRegistration(RuntimeError):
    """``approve_feature`` found no pending registration for that feature."""


def parse_role_arn(arn: Any, *, account: str = "") -> tuple[str, str, str]:
    """(partition, account, role name) of a plain role ARN, or ServiceRoleError.

    With ``account`` given, a role in another account is refused: the IAM route's
    resource policy admits only this account, so such a registration could never be
    used and is more likely a mistake than an intent.
    """
    match = ROLE_ARN.match(arn) if isinstance(arn, str) else None
    if not match:
        raise ServiceRoleError(
            "roleArn must be a plain IAM role ARN, arn:<partition>:iam::<account>:role/<name>"
        )
    partition, role_account, _path, name = match.groups()
    if account and role_account != account:
        raise ServiceRoleError(f"roleArn must be a role in account {account}")
    return partition, role_account, name


def key_of(arn: str) -> str:
    """The role key (``<partition>:<account>:<name>``) of a plain role ARN.

    The same key ``idp_common.workflows.api.role_key`` gives the role's assumed-role
    session ARNs, which is what makes a registration match its callers.
    """
    return ":".join(parse_role_arn(arn))


def validate_roles(roles: Any) -> list[str]:
    """A non-empty list of distinct service roles, sorted, or ServiceRoleError."""
    if (
        not isinstance(roles, list)
        or not roles
        or not all(isinstance(r, str) for r in roles)
        or len(set(roles)) != len(roles)
        or not set(roles) <= SERVICE_ROLES
    ):
        raise ServiceRoleError(
            "roles must be a non-empty list of distinct service roles from "
            + ", ".join(sorted(SERVICE_ROLES))
        )
    return sorted(roles)


def _scan(table: Any, **kwargs: Any) -> Iterable[Mapping[str, Any]]:
    while True:
        page = table.scan(**kwargs)
        yield from page.get("Items", [])
        if "LastEvaluatedKey" not in page:
            return
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


class ServiceRoleStore:
    """Registrations in the WorkflowsTable and, when given, the InstalledFeatures table."""

    def __init__(
        self,
        workflows_table: Any,
        installed_features_table: Optional[Any] = None,
        *,
        account: str = "",
        clock: Callable[[], float] = time.monotonic,
        cache_seconds: float = CACHE_SECONDS,
    ) -> None:
        self.workflows = workflows_table
        self.installed_features = installed_features_table
        #: This stack's account; a direct registration in another one is refused.
        self.account = account
        self._clock = clock
        self._ttl = min(cache_seconds, CACHE_SECONDS)
        self._features: Optional[tuple[float, dict[str, frozenset[str]]]] = None
        self._direct: dict[str, tuple[float, frozenset[str]]] = {}

    # --- the IAM route's lookup -------------------------------------------------

    def roles_for(self, role_key: str) -> frozenset[str]:
        """The service roles registered for a role key. No roles on any read error."""
        try:
            return (
                self._feature_map().get(role_key, frozenset())
                | self._direct_roles(role_key)
            ) & SERVICE_ROLES
        except Exception as error:  # noqa: BLE001 - fail closed on any read failure
            logger.warning(
                "Denied: could not read workflow service-role registrations (%s)",
                type(error).__name__,
            )
            return frozenset()

    def _fresh(self, at: float) -> bool:
        return self._clock() - at < self._ttl

    def _feature_map(self) -> dict[str, frozenset[str]]:
        if self.installed_features is None:
            return {}
        if self._features and self._fresh(self._features[0]):
            return self._features[1]
        from boto3.dynamodb.conditions import Attr

        # Stamped before the read, so the age of a cached answer bounds the age of
        # the data in it.
        read_at = self._clock()
        found: dict[str, set[str]] = {}
        for row in _scan(
            self.installed_features,
            FilterExpression=Attr("workflowServiceRolesStatus").eq(APPROVED),
            ProjectionExpression="featureId, workflowServicePrincipals, workflowServiceRolesStatus",
        ):
            for arn, roles in (row.get("workflowServicePrincipals") or {}).items():
                try:
                    key = key_of(arn)
                except ServiceRoleError:
                    continue  # registerFeature refuses these; never trust one
                found.setdefault(key, set()).update(
                    r for r in roles or [] if isinstance(r, str)
                )
        computed = {key: frozenset(roles) for key, roles in found.items()}
        self._features = (read_at, computed)
        return computed

    def _direct_roles(self, role_key: str) -> frozenset[str]:
        cached = self._direct.get(role_key)
        if cached and self._fresh(cached[0]):
            return cached[1]
        read_at = self._clock()
        item = self.workflows.get_item(
            Key={"PK": f"{SVC_PREFIX}{role_key}", "SK": SVC_SK}
        ).get("Item")
        roles = frozenset((item or {}).get("roles") or [])
        self._direct[role_key] = (read_at, roles)
        return roles

    # --- Admin operations --------------------------------------------------------

    def put_principal(
        self, role_arn: Any, roles: Any, *, by: Mapping[str, str]
    ) -> dict[str, Any]:
        """Register (or replace) a principal that is not an extension."""
        key = ":".join(parse_role_arn(role_arn, account=self.account))
        item = {
            "PK": f"{SVC_PREFIX}{key}",
            "SK": SVC_SK,
            "kind": "servicePrincipal",
            "roleArn": role_arn,
            "roleKey": key,
            "roles": validate_roles(roles),
            "registeredBy": dict(by),
            "registeredAt": now_iso(),
        }
        self.workflows.put_item(Item=item)
        self._direct.pop(key, None)
        return self._direct_out(item)

    def delete_principal(self, role_arn: Any) -> dict[str, Any]:
        """Remove a direct registration. Returns whether there was one."""
        key = ":".join(parse_role_arn(role_arn))
        old = self.workflows.delete_item(
            Key={"PK": f"{SVC_PREFIX}{key}", "SK": SVC_SK}, ReturnValues="ALL_OLD"
        ).get("Attributes")
        self._direct.pop(key, None)
        return {"roleArn": role_arn, "roleKey": key, "deleted": bool(old)}

    def approve_feature(
        self, feature_id: str, *, by: Mapping[str, str]
    ) -> dict[str, Any]:
        """Approve an extension's pending registration, or NoPendingRegistration."""
        if self.installed_features is None:
            raise NoPendingRegistration(feature_id)
        from botocore.exceptions import ClientError

        # The write names only the approval attributes and returns nothing, so the
        # Workflow API's grant on the table can be limited to exactly those.
        try:
            self.installed_features.update_item(
                Key={"featureId": feature_id},
                UpdateExpression=(
                    "SET workflowServiceRolesStatus = :approved, "
                    "workflowServiceRolesApprovedBy = :by, "
                    "workflowServiceRolesApprovedAt = :at"
                ),
                ConditionExpression=(
                    "attribute_exists(featureId) AND "
                    "attribute_exists(workflowServicePrincipals) AND "
                    "workflowServiceRolesStatus = :pending"
                ),
                ExpressionAttributeValues={
                    ":approved": APPROVED,
                    ":pending": PENDING,
                    ":by": dict(by),
                    ":at": now_iso(),
                },
            )
        except ClientError as error:
            if (
                error.response.get("Error", {}).get("Code")
                == "ConditionalCheckFailedException"
            ):
                raise NoPendingRegistration(feature_id) from error
            raise
        self._features = None
        row = (
            self.installed_features.get_item(
                Key={"featureId": feature_id}, ConsistentRead=True
            ).get("Item")
            or {}
        )
        return {
            "featureId": feature_id,
            "status": row.get("workflowServiceRolesStatus"),
            "approvedBy": row.get("workflowServiceRolesApprovedBy"),
            "approvedAt": row.get("workflowServiceRolesApprovedAt"),
            "principals": self._feature_out(row),
        }

    def list_principals(self) -> list[dict[str, Any]]:
        """Every registration of both kinds, extensions first, with its status."""
        from boto3.dynamodb.conditions import Attr

        out: list[dict[str, Any]] = []
        if self.installed_features is not None:
            for row in _scan(
                self.installed_features,
                FilterExpression=Attr("workflowServicePrincipals").exists(),
            ):
                out.extend(self._feature_out(row))
        for item in _scan(
            self.workflows,
            FilterExpression=Attr("PK").begins_with(SVC_PREFIX) & Attr("SK").eq(SVC_SK),
        ):
            out.append(self._direct_out(item))
        return sorted(
            out, key=lambda e: (e["kind"], e.get("featureId", ""), e["roleKey"])
        )

    # --- shapes --------------------------------------------------------------------

    @staticmethod
    def _feature_out(row: Mapping[str, Any]) -> list[dict[str, Any]]:
        """One entry per principal of an extension's registration."""
        entries = []
        for arn, roles in sorted((row.get("workflowServicePrincipals") or {}).items()):
            try:
                key = key_of(arn)
            except ServiceRoleError:
                continue
            entries.append(
                {
                    "kind": "feature",
                    "featureId": row.get("featureId", ""),
                    "roleArn": arn,
                    "roleKey": key,
                    "roles": sorted(roles or []),
                    "status": row.get("workflowServiceRolesStatus", PENDING),
                    "approvedBy": row.get("workflowServiceRolesApprovedBy"),
                    "approvedAt": row.get("workflowServiceRolesApprovedAt"),
                }
            )
        return entries

    @staticmethod
    def _direct_out(item: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "kind": "principal",
            "roleArn": item.get("roleArn", ""),
            "roleKey": item.get("roleKey", ""),
            "roles": sorted(item.get("roles") or []),
            # An Admin's own registration takes effect when it is written.
            "status": APPROVED,
            "registeredBy": item.get("registeredBy"),
            "registeredAt": item.get("registeredAt"),
        }


__all__ = [
    "CACHE_SECONDS",
    "NoPendingRegistration",
    "SERVICE_ROLES",
    "ServiceRoleError",
    "ServiceRoleStore",
    "key_of",
    "parse_role_arn",
    "validate_roles",
]
