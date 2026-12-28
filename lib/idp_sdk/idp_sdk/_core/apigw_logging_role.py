# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""What a deleted deployment's API Gateway CloudWatch Logs role becomes.

With ``ManageApiGatewayAccountSettings=true`` (the default) a deployment creates
``ApiGatewayCloudWatchRole`` in its API resolver stack and points the Region's API
Gateway account setting, ``cloudwatchRoleArn``, at it. That setting is one per
account and Region, and every REST API there uses the role it names for execution
and access logging. Both are retained on delete (CloudFormation's ``DeletionPolicy:
Retain``, and ``retainedAddresses`` on Terraform), because the setting may still name
this role after the deployment is gone, and a setting naming a role that no longer
exists, or one without its policy, stops logging for every API in the Region.

Retaining it is the safe half. The other half is that the delete reported the role
as left over, and a role left over is one people delete. So once the deployment is
gone the delete reads the setting and decides, for this deployment's role only:

* the setting names this role: keep it, and say why and how to hand it over;
* the setting names another role that exists: nothing uses this one, so delete it;
* the setting is empty: nothing uses this one either, so delete it;
* the setting names a role that does not exist (logging is already broken in the
  Region): point it at this role, which is retained and works, and keep it;
* the setting or a role cannot be read: keep it, and say what to check;
* the role is already gone (deleted by hand): nothing to do, unless the setting
  still names it, which is said, because logging in the Region is then broken.

No branch clears the setting or points it at a role it did not already name, other
than repairing a setting that names a deleted role. So no branch can break logging
for another deployment, whichever deployment owns the setting.

:func:`settle_stack` finds the role a deleted CloudFormation stack retained, in
the stack itself (the Seller Entitlement Service's template) or in its API
resolver stack (the main template), and settles each one.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Collection, List, Optional

logger = logging.getLogger(__name__)

#: The main template's API resolver stack, and the logical id of the role the
#: Region's API Gateway account setting names when a deployment manages it. The
#: Seller Entitlement Service's template declares a role of the same logical id
#: in its root stack.
API_RESOLVER_STACK = "APIRESOLVERSTACK"
API_GATEWAY_LOGGING_ROLE = "ApiGatewayCloudWatchRole"

#: The settlement's outcomes (:attr:`Settlement.action`).
IN_USE = "in_use"
DELETED = "deleted"
REPAIRED = "repaired"
KEPT = "kept"
ABSENT = "absent"


@dataclass(frozen=True)
class Settlement:
    """What happened to the role. ``note`` is for the user when it is not None.
    ``setting`` is the role ARN the Region's account setting names once settled
    (``""`` for none), or None when it was not read."""

    action: str
    role_name: str
    note: Optional[str] = None
    setting: Optional[str] = None

    @property
    def kept(self) -> bool:
        return self.action in (IN_USE, REPAIRED, KEPT)


def _code(error: Exception) -> str:
    return str(
        ((getattr(error, "response", None) or {}).get("Error") or {}).get("Code") or ""
    )


def _role_name(arn: str) -> str:
    """The role name in a role ARN, which may carry a path."""
    return arn.rsplit("/", 1)[-1]


def _account(arn: str) -> str:
    parts = arn.split(":")
    return parts[4] if len(parts) > 4 else ""


def _hand_over(region: str) -> str:
    return (
        "To delete it, first point the setting at another role that "
        "apigateway.amazonaws.com can assume, with the managed policy "
        "AmazonAPIGatewayPushToCloudWatchLogs: `aws apigateway update-account "
        f"--region {region} --patch-operations "
        "op=replace,path=/cloudwatchRoleArn,value=<role-arn>`, or deploy or update "
        "another deployment with ManageApiGatewayAccountSettings=true."
    )


def settle(
    apigateway,
    iam,
    role_name: str,
    region: str,
    delete_role: Optional[Callable[[object, str], bool]] = None,
) -> Settlement:
    """Keep, delete or repair with ``role_name``, the deleted deployment's
    retained logging role, as the module docstring describes. Never raises."""
    if delete_role is None:
        from idp_sdk._core.stack import _delete_role as delete_role  # noqa: PLC0415
    try:
        ours = iam.get_role(RoleName=role_name)["Role"]["Arn"]
    except Exception as e:  # noqa: BLE001 - reported, the delete is done
        if _code(e) == "NoSuchEntity":
            return _absent(apigateway, role_name, region)
        return Settlement(
            KEPT,
            role_name,
            f"Kept the retained role {role_name}: it could not be read ({_code(e) or e})."
            f" It may be the API Gateway CloudWatch Logs role of {region}; delete it "
            "only if `aws apigateway get-account` does not name it.",
        )
    try:
        current = apigateway.get_account().get("cloudwatchRoleArn") or ""
    except Exception as e:  # noqa: BLE001 - reported, the delete is done
        return Settlement(
            KEPT,
            role_name,
            f"Kept the retained role {role_name}: the API Gateway account setting of "
            f"{region} could not be read ({_code(e) or e}). Delete the role only if "
            "`aws apigateway get-account` does not name it.",
        )
    if current == ours:
        return Settlement(
            IN_USE,
            role_name,
            f"Kept the retained role {role_name}: it is the API Gateway CloudWatch "
            f"Logs role of {region} (`aws apigateway get-account`), which every REST "
            "API in the Region uses for execution and access logging. "
            + _hand_over(region),
            current,
        )
    if current and _account(current) == _account(ours):
        try:
            iam.get_role(RoleName=_role_name(current))
        except Exception as e:  # noqa: BLE001 - decided below
            if _code(e) != "NoSuchEntity":
                return Settlement(
                    KEPT,
                    role_name,
                    f"Kept the retained role {role_name}: whether the role the API "
                    f"Gateway account setting of {region} names ({current}) exists "
                    f"could not be read ({_code(e) or e}).",
                    current,
                )
            return _repair(apigateway, role_name, ours, current, region)
    # The setting is empty or names another role: nothing assumes this one.
    if delete_role(iam, role_name):
        logger.info(
            "Deleted the retained role %s: the API Gateway account setting of %s %s",
            role_name,
            region,
            f"names {current}" if current else "names no role",
        )
        return Settlement(DELETED, role_name, setting=current)
    return Settlement(
        KEPT,
        role_name,
        f"Kept the retained role {role_name}: it could not be deleted. Nothing uses "
        f"it: the API Gateway account setting of {region} "
        + (f"names {current}." if current else "names no role."),
        current,
    )


def _repair(apigateway, role_name: str, ours: str, current: str, region: str):
    """The setting names a deleted role, so logging in the Region is broken:
    point it at this deployment's retained role, which works."""
    try:
        apigateway.update_account(
            patchOperations=[
                {"op": "replace", "path": "/cloudwatchRoleArn", "value": ours}
            ]
        )
    except Exception as e:  # noqa: BLE001 - reported, the delete is done
        return Settlement(
            KEPT,
            role_name,
            f"Kept the retained role {role_name}. The API Gateway account setting of "
            f"{region} names {current}, a role that no longer exists, so API Gateway "
            "logging in the Region is not working, and pointing it at this role was "
            f"refused ({_code(e) or e}).",
            current,
        )
    return Settlement(
        REPAIRED,
        role_name,
        f"The API Gateway account setting of {region} named {current}, a role that "
        "no longer exists, so API Gateway logging in the Region was not working. It "
        f"now names the retained role {role_name}, which is kept. "
        + _hand_over(region),
        ours,
    )


def _absent(apigateway, role_name: str, region: str) -> Settlement:
    """The role is already gone, deleted by hand: nothing is left to settle. If
    the setting still names it, logging in the Region is broken, which is said;
    the setting is not changed, since no role of this deployment is left to name."""
    try:
        current = apigateway.get_account().get("cloudwatchRoleArn") or ""
    except Exception:  # noqa: BLE001 - the role is gone either way
        return Settlement(ABSENT, role_name)
    if current and _role_name(current) == role_name:
        return Settlement(
            ABSENT,
            role_name,
            f"The retained role {role_name} was already deleted, but the API Gateway "
            f"account setting of {region} still names it ({current}), so API Gateway "
            "execution and access logging in the Region is not working. Point the "
            "setting at a role that apigateway.amazonaws.com can assume, with the "
            "managed policy AmazonAPIGatewayPushToCloudWatchLogs: `aws apigateway "
            f"update-account --region {region} --patch-operations "
            "op=replace,path=/cloudwatchRoleArn,value=<role-arn>`, or deploy or "
            "update a deployment with ManageApiGatewayAccountSettings=true.",
            current,
        )
    return Settlement(ABSENT, role_name, setting=current)


def stack_logging_roles(cfn, stack_identifier: str) -> List[str]:
    """The logging roles a deleted stack retained: every ``AWS::IAM::Role`` of
    logical id :data:`API_GATEWAY_LOGGING_ROLE` that CloudFormation recorded as
    ``DELETE_SKIPPED`` in the stack itself or in its :data:`API_RESOLVER_STACK`
    nested stack; never a role found by its name. Raises what CloudFormation
    raises."""

    def resources(stack: str):
        for page in cfn.get_paginator("list_stack_resources").paginate(StackName=stack):
            yield from page.get("StackResourceSummaries", [])

    def skipped_roles(summaries) -> List[str]:
        return [
            str(r.get("PhysicalResourceId"))
            for r in summaries
            if r.get("LogicalResourceId") == API_GATEWAY_LOGGING_ROLE
            and r.get("ResourceType") == "AWS::IAM::Role"
            and r.get("ResourceStatus") == "DELETE_SKIPPED"
            and r.get("PhysicalResourceId")
        ]

    root = list(resources(stack_identifier))
    roles = skipped_roles(root)
    for r in root:
        if (
            r.get("LogicalResourceId") == API_RESOLVER_STACK
            and r.get("ResourceType") == "AWS::CloudFormation::Stack"
            and r.get("PhysicalResourceId")
        ):
            roles += skipped_roles(resources(str(r["PhysicalResourceId"])))
    return roles


def settle_stack(
    cfn,
    apigateway,
    iam,
    stack_identifier: str,
    region: str,
    already: Collection[str] = (),
    delete_role: Optional[Callable[[object, str], bool]] = None,
) -> List[Settlement]:
    """Settle every logging role the deleted stack ``stack_identifier`` (its
    id: a deleted stack answers only by id) retained, skipping those in
    ``already``. Raises when the stack's resources cannot be listed."""
    return [
        settle(apigateway, iam, role, region, delete_role)
        for role in stack_logging_roles(cfn, stack_identifier)
        if role not in already
    ]
