# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The CI CodeBuild role must allow the six leftover-sweep calls named below,
which no idp-* resource scope can cover: two account-wide listings and the four
calls that delete a leftover user pool. Other sweep calls are not pinned here.

The weekly Terraform-upgrade run's preflight failed because the role's DynamoDB
grant was scoped to ``table/idp-*``, which ``ListTables`` (no resource ARN)
cannot use, and nothing granted ``cognito-idp:ListUserPools``. Deleting a
leftover pool needs four more Cognito actions on a pool ARN, which carries the
pool's id rather than its name. Parsed from the template, through the same
role-statement collector ``test_stale_bucket_reaper.py`` uses, so which role
carries a statement is part of what is checked.
"""

from pathlib import Path

import pytest
from test_iam_trust_policy_partitions import load_template
from test_stale_bucket_reaper import _as_list, _runs_as_role, _statements_for_role

pytestmark = pytest.mark.unit

TEMPLATE = Path(__file__).resolve().parents[1] / "cfn" / "codepipeline-s3.yml"
ROLE = "CodeBuildRole"

#: Account-level listing: no resource to scope to, so it needs Resource '*'.
LIST_ACTIONS = ("dynamodb:ListTables", "cognito-idp:ListUserPools")

#: Sweeper.drop_pool's calls, each on a pool ARN.
POOL_DELETE_ACTIONS = (
    "cognito-idp:DescribeUserPool",
    "cognito-idp:DeleteUserPoolDomain",
    "cognito-idp:UpdateUserPool",
    "cognito-idp:DeleteUserPool",
)


def _grants(statement: dict, action: str) -> bool:
    service = action.split(":", 1)[0]
    actions = {a.lower() for a in _as_list(statement.get("Action"))}
    return statement.get("Effect") == "Allow" and bool(
        actions & {action.lower(), f"{service}:*", "*"}
    )


def _resource_text(resource) -> str:
    return resource if isinstance(resource, str) else str(resource.get("Fn::Sub"))


def _covers_any_pool(resource) -> bool:
    text = _resource_text(resource)
    return text == "*" or text.endswith(":userpool/*")


#: The upgrade driver's user and group snapshot, on a pool ARN.
POOL_READ_ACTIONS = (
    "cognito-idp:ListUsers",
    "cognito-idp:ListUsersInGroup",
    "cognito-idp:DescribeResourceServer",
)


@pytest.fixture(scope="module")
def statements():
    template = load_template(TEMPLATE)
    assert _runs_as_role(template, ROLE), f"no CodeBuild project runs as {ROLE}"
    return _statements_for_role(template, ROLE)


@pytest.mark.parametrize("action", LIST_ACTIONS)
def test_the_sweep_can_list_account_wide(statements, action):
    assert any(
        _grants(s, action) and "*" in _as_list(s.get("Resource")) for s in statements
    ), f"{ROLE} no longer grants {action} on Resource '*'"


@pytest.mark.parametrize("action", POOL_DELETE_ACTIONS)
def test_the_sweep_can_delete_a_leftover_pool(statements, action):
    assert any(
        _grants(s, action)
        and any(_covers_any_pool(r) for r in _as_list(s.get("Resource")))
        for s in statements
    ), f"{ROLE} no longer grants {action} on every user pool"


@pytest.mark.parametrize("action", POOL_READ_ACTIONS)
def test_the_upgrade_snapshot_can_read_a_pools_users(statements, action):
    assert any(
        _grants(s, action)
        and any(_covers_any_pool(r) for r in _as_list(s.get("Resource")))
        for s in statements
    ), f"{ROLE} no longer grants {action} on every user pool"


def test_the_sweep_can_restore_the_api_gateway_account_role(statements):
    assert any(
        _grants(s, "apigateway:PATCH")
        and any(
            _resource_text(r).endswith("::/account")
            for r in _as_list(s.get("Resource"))
        )
        for s in statements
    ), f"{ROLE} no longer grants apigateway:PATCH on the Region's account resource"
