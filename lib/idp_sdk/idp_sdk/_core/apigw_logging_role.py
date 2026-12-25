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
* the setting or a role cannot be read: keep it, and say what to check.

No branch clears the setting or points it at a role it did not already name, other
than repairing a setting that names a deleted role. So no branch can break logging
for another deployment, whichever deployment owns the setting.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Optional

logger = logging.getLogger(__name__)

#: The settlement's outcomes (:attr:`Settlement.action`).
IN_USE = "in_use"
DELETED = "deleted"
REPAIRED = "repaired"
KEPT = "kept"
ABSENT = "absent"


@dataclass(frozen=True)
class Settlement:
    """What happened to the role. ``note`` is for the user when it is not None."""

    action: str
    role_name: str
    note: Optional[str] = None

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
            return Settlement(ABSENT, role_name)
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
        return Settlement(DELETED, role_name)
    return Settlement(
        KEPT,
        role_name,
        f"Kept the retained role {role_name}: it could not be deleted. Nothing uses "
        f"it: the API Gateway account setting of {region} "
        + (f"names {current}." if current else "names no role."),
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
        )
    return Settlement(
        REPAIRED,
        role_name,
        f"The API Gateway account setting of {region} named {current}, a role that "
        "no longer exists, so API Gateway logging in the Region was not working. It "
        f"now names the retained role {role_name}, which is kept. "
        + _hand_over(region),
    )
