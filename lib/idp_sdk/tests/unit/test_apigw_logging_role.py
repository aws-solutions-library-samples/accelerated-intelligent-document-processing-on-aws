# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A deleted deployment's API Gateway CloudWatch Logs role never breaks the Region.

The Region's API Gateway account setting (``cloudwatchRoleArn``) is shared by every
REST API there, and a deployment that manages it points it at its own retained
``ApiGatewayCloudWatchRole``. ``idp-cli delete`` used to list that role as left
over, to be deleted by hand; ``delete --terraform`` kept the role but destroyed
its policy attachment. Either way the setting could end up naming a role that is
gone or can do nothing, which stops logging for every API in the Region.

IAM and API Gateway are moto's, so the roles, the setting and the deletions are
real. A deleted stack's resource lists are a fake, as in
``test_retained_role_cleanup.py``: moto records no ``DELETE_SKIPPED``.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from idp_sdk._core import apigw_logging_role as subject
from idp_sdk._core import terraform_deploy as tf
from idp_sdk._core.stack import StackDeployer

pytestmark = pytest.mark.unit

REGION = "us-east-1"
OURS = "idp-APIRESOLVERSTACK-ApiGatewayCloudWatc-AbC"
OTHER = "other-APIRESOLVERSTACK-ApiGatewayCloudWatc-XyZ"
PUSH = "AmazonAPIGatewayPushToCloudWatchLogs"
ROOT_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/idp/1"  # arn-partition-ok: test fixture
API_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/idp-APIRESOLVERSTACK-X/2"  # arn-partition-ok: test fixture
TRUST = json.dumps(
    {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": "apigateway.amazonaws.com"},
                "Action": "sts:AssumeRole",
            }
        ],
    }
)


@pytest.fixture
def aws():
    with mock_aws():
        iam = boto3.client("iam", region_name=REGION)
        apigateway = boto3.client("apigateway", region_name=REGION)
        policy = iam.create_policy(
            PolicyName=PUSH,
            PolicyDocument=json.dumps(
                {
                    "Version": "2012-10-17",
                    "Statement": [
                        {
                            "Effect": "Allow",
                            "Action": "logs:PutLogEvents",
                            "Resource": "*",
                        }
                    ],
                }
            ),
        )["Policy"]["Arn"]

        def role(name: str) -> str:
            arn = iam.create_role(RoleName=name, AssumeRolePolicyDocument=TRUST)[
                "Role"
            ]["Arn"]
            iam.attach_role_policy(RoleName=name, PolicyArn=policy)
            return arn

        yield iam, apigateway, role


def _set(apigateway, arn: str) -> None:
    apigateway.update_account(
        patchOperations=[{"op": "replace", "path": "/cloudwatchRoleArn", "value": arn}]
    )


def _setting(apigateway) -> str:
    return apigateway.get_account().get("cloudwatchRoleArn") or ""


def _exists(iam, name: str) -> bool:
    return any(r["RoleName"] == name for r in iam.list_roles()["Roles"])


def test_the_role_the_setting_names_is_kept_and_the_setting_is_unchanged(aws):
    iam, apigateway, role = aws
    arn = role(OURS)
    _set(apigateway, arn)
    settled = subject.settle(apigateway, iam, OURS, REGION)
    assert settled.action == subject.IN_USE
    assert _exists(iam, OURS)
    assert iam.list_attached_role_policies(RoleName=OURS)["AttachedPolicies"]
    assert _setting(apigateway) == arn
    # The note says why and how to hand the setting over.
    assert "update-account" in (settled.note or "") and REGION in (settled.note or "")


def test_a_role_the_setting_no_longer_names_is_deleted(aws):
    iam, apigateway, role = aws
    role(OURS)
    other = role(OTHER)
    _set(apigateway, other)
    settled = subject.settle(apigateway, iam, OURS, REGION)
    assert settled.action == subject.DELETED
    assert not _exists(iam, OURS)
    # Another deployment's role and the setting are untouched.
    assert _exists(iam, OTHER)
    assert _setting(apigateway) == other


def test_a_role_is_deleted_when_the_setting_names_none(aws):
    iam, apigateway, role = aws
    role(OURS)
    settled = subject.settle(apigateway, iam, OURS, REGION)
    assert settled.action == subject.DELETED
    assert not _exists(iam, OURS)
    assert _setting(apigateway) == ""


def test_a_setting_naming_a_deleted_role_is_repaired_with_this_role(aws):
    iam, apigateway, role = aws
    arn = role(OURS)
    gone = role(OTHER)
    _set(apigateway, gone)
    iam.detach_role_policy(
        RoleName=OTHER,
        PolicyArn=iam.list_attached_role_policies(RoleName=OTHER)["AttachedPolicies"][
            0
        ]["PolicyArn"],
    )
    iam.delete_role(RoleName=OTHER)
    settled = subject.settle(apigateway, iam, OURS, REGION)
    assert settled.action == subject.REPAIRED
    assert _setting(apigateway) == arn
    assert _exists(iam, OURS)
    assert OTHER in (settled.note or "")


def test_a_role_already_gone_needs_nothing(aws):
    iam, apigateway, _ = aws
    settled = subject.settle(apigateway, iam, OURS, REGION)
    assert settled.action == subject.ABSENT and settled.note is None


def test_an_unreadable_setting_keeps_the_role(aws):
    iam, _, role = aws
    role(OURS)

    class Refusing:
        def get_account(self):
            raise RuntimeError("AccessDenied")

        def update_account(self, **_):
            raise AssertionError("nothing may change the setting")

    settled = subject.settle(Refusing(), iam, OURS, REGION)
    assert settled.action == subject.KEPT and settled.kept
    assert _exists(iam, OURS)
    assert "get-account" in (settled.note or "")


def test_a_role_that_cannot_be_deleted_is_kept_and_said_to_be_unused(aws):
    iam, apigateway, role = aws
    role(OURS)
    settled = subject.settle(
        apigateway, iam, OURS, REGION, delete_role=lambda _iam, _name: False
    )
    assert settled.action == subject.KEPT
    assert "Nothing uses it" in (settled.note or "")


def _denied(operation: str) -> ClientError:
    return ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, operation)


class _IamRefusing:
    """moto's IAM, refusing ``get_role`` for the named roles with AccessDenied."""

    def __init__(self, iam, refused: set):
        self.iam = iam
        self.refused = refused

    def get_role(self, RoleName: str):
        if RoleName in self.refused:
            raise _denied("GetRole")
        return self.iam.get_role(RoleName=RoleName)

    def __getattr__(self, name: str):
        return getattr(self.iam, name)


def _never_delete(_iam, name: str) -> bool:
    raise AssertionError(f"{name} must not be deleted")


def test_a_role_that_cannot_be_read_is_kept(aws):
    """Not NoSuchEntity, so the role may exist and be the one the setting names."""
    iam, apigateway, role = aws
    _set(apigateway, role(OURS))
    settled = subject.settle(
        apigateway, _IamRefusing(iam, {OURS}), OURS, REGION, delete_role=_never_delete
    )
    assert settled.action == subject.KEPT
    assert "could not be read" in (settled.note or "")


def test_a_role_is_kept_when_the_role_the_setting_names_cannot_be_read(aws):
    """Whether the named role exists is unknown, so the setting is neither
    repaired nor treated as naming a working role; this role is kept."""
    iam, apigateway, role = aws
    role(OURS)
    other = role(OTHER)
    _set(apigateway, other)
    settled = subject.settle(
        apigateway, _IamRefusing(iam, {OTHER}), OURS, REGION, delete_role=_never_delete
    )
    assert settled.action == subject.KEPT
    assert _setting(apigateway) == other


def test_a_refused_repair_keeps_the_role_and_says_logging_is_broken(aws):
    iam, apigateway, role = aws
    role(OURS)
    _set(
        apigateway, "arn:aws:iam::123456789012:role/deleted-role"
    )  # arn-partition-ok: test fixture

    class RefusingUpdate:
        def get_account(self):
            return apigateway.get_account()

        def update_account(self, **_):
            raise _denied("UpdateAccount")

    settled = subject.settle(
        RefusingUpdate(), iam, OURS, REGION, delete_role=_never_delete
    )
    assert settled.action == subject.KEPT
    assert "not working" in (settled.note or "") and "refused" in (settled.note or "")


# ------------------------------------------------------------- CloudFormation
class FakeCfn:
    """``list_stack_resources`` over fixed resource lists, by stack id."""

    def __init__(self, stacks: Dict[str, List[Dict[str, Any]]]):
        self.stacks = stacks

    def get_paginator(self, name: str):
        assert name == "list_stack_resources"
        stacks = self.stacks

        class Paginator:
            def paginate(self, StackName: str):
                return [{"StackResourceSummaries": stacks[StackName]}]

        return Paginator()


def _resource(logical: str, physical: str, kind: str, status: str) -> Dict[str, str]:
    return {
        "LogicalResourceId": logical,
        "PhysicalResourceId": physical,
        "ResourceType": kind,
        "ResourceStatus": status,
    }


def _deployer(status: str = "DELETE_SKIPPED") -> StackDeployer:
    deployer = StackDeployer(region=REGION)
    deployer.cfn = FakeCfn(
        {
            ROOT_ID: [
                _resource(
                    "APIRESOLVERSTACK",
                    API_ID,
                    "AWS::CloudFormation::Stack",
                    "DELETE_COMPLETE",
                )
            ],
            API_ID: [
                _resource("ApiGatewayCloudWatchRole", OURS, "AWS::IAM::Role", status),
                _resource(
                    "ApiGatewayAccount", "acct", "AWS::ApiGateway::Account", status
                ),
            ],
        }
    )
    return deployer


def test_cloudformation_delete_keeps_the_role_in_use_and_says_so(aws):
    iam, apigateway, role = aws
    _set(apigateway, role(OURS))
    deployer = _deployer()
    deployer._settle_api_gateway_logging_role(ROOT_ID)
    assert _exists(iam, OURS)
    assert OURS not in deployer._deleted_retained_roles
    assert len(deployer._delete_notes) == 1 and OURS in deployer._delete_notes[0]
    # The second cleanup run (--force-delete-all) reports it once, not twice.
    deployer._settle_api_gateway_logging_role(ROOT_ID)
    assert len(deployer._delete_notes) == 1


def test_cloudformation_delete_removes_the_unused_role_from_the_report(aws):
    iam, apigateway, role = aws
    role(OURS)
    _set(apigateway, role(OTHER))
    deployer = _deployer()
    deployer._settle_api_gateway_logging_role(ROOT_ID)
    assert not _exists(iam, OURS)
    assert OURS in deployer._deleted_retained_roles
    assert deployer._delete_notes == []


def test_cloudformation_delete_settles_only_a_role_it_skipped(aws):
    """A role CloudFormation did not record as DELETE_SKIPPED is not this
    delete's to settle, whatever its name."""
    iam, _, role = aws
    role(OURS)
    deployer = _deployer(status="DELETE_COMPLETE")
    deployer._settle_api_gateway_logging_role(ROOT_ID)
    assert _exists(iam, OURS)


# ------------------------------------------------------------------ Terraform
def _state(*resources: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "values": {
            "root_module": {
                "child_modules": [
                    {"address": "module.idp", "resources": list(resources)}
                ]
            }
        }
    }


ROLE_ADDR = (
    "module.idp.module.apiresolverstack.aws_iam_role.api_gateway_cloud_watch_role[0]"
)
ATTACH_ADDR = (
    "module.idp.module.apiresolverstack.aws_iam_role_policy_attachment."
    'api_gateway_cloud_watch_role["AmazonAPIGatewayPushToCloudWatchLogs"]'
)
ACCOUNT_ADDR = (
    "module.idp.module.apiresolverstack.aws_api_gateway_account.api_gateway_account[0]"
)
ROLE_ARN = f"arn:aws:iam::123456789012:role/{OURS}"  # arn-partition-ok: test fixture
STATE = _state(
    {
        "address": ROLE_ADDR,
        "type": "aws_iam_role",
        "values": {"name": OURS, "arn": ROLE_ARN},
    },
    {
        "address": ATTACH_ADDR,
        "type": "aws_iam_role_policy_attachment",
        "values": {"role": OURS, "policy_arn": "p", "id": "x"},
    },
    {
        "address": "module.idp.aws_iam_role_policy_attachment.unrelated",
        "type": "aws_iam_role_policy_attachment",
        "values": {"role": "unrelated-role", "policy_arn": "p"},
    },
    {
        "address": ACCOUNT_ADDR,
        "type": "aws_api_gateway_account",
        "values": {"id": "123456789012", "cloudwatch_role_arn": ROLE_ARN},
    },
)


def test_a_retained_roles_policies_are_kept_with_it():
    """Read from state, so a module whose manifest does not list them (every
    module before 0.7.1) keeps them too."""
    assert tf.retained_role_policies(STATE, [ROLE_ADDR, ACCOUNT_ADDR]) == [ATTACH_ADDR]
    assert tf.retained_role_policies(STATE, [ACCOUNT_ADDR]) == []


def test_the_logging_role_is_the_one_the_retained_setting_names():
    assert tf.retained_logging_roles(STATE, [ROLE_ADDR, ACCOUNT_ADDR]) == [OURS]
    # Without the deployment's setting (ManageApiGatewayAccountSettings=false)
    # no retained role is the logging role.
    assert tf.retained_logging_roles(STATE, [ROLE_ADDR]) == []


def test_the_awscc_spelling_of_the_setting_is_read():
    state = _state(
        {
            "address": "module.idp.awscc_iam_role.r",
            "type": "awscc_iam_role",
            "values": {"role_name": OURS, "arn": ROLE_ARN},
        },
        {
            "address": "module.idp.awscc_apigateway_account.a",
            "type": "awscc_apigateway_account",
            "values": {"cloud_watch_role_arn": ROLE_ARN},
        },
    )
    removed = ["module.idp.awscc_iam_role.r", "module.idp.awscc_apigateway_account.a"]
    assert tf.retained_logging_roles(state, removed) == [OURS]


def test_the_report_names_the_role_once_not_its_policies():
    report = tf.retained_report(STATE, [ROLE_ADDR, ATTACH_ADDR, ACCOUNT_ADDR])
    assert [r["logical_id"] for r in report["other"]] == [ROLE_ADDR, ACCOUNT_ADDR]


def test_a_settlement_that_raises_leaves_the_cleanup_running(aws, monkeypatch, caplog):
    """The stack is deleted either way, so a failure here is logged and the
    cleanup finishes; it never fails the delete."""
    # The cleanup sets these for its own retries; restore them afterwards.
    monkeypatch.delenv("AWS_MAX_ATTEMPTS", raising=False)
    monkeypatch.delenv("AWS_RETRY_MODE", raising=False)
    deployer = StackDeployer(region=REGION)
    for step in (
        "_delete_own_retained_roles",
        "_disable_or_delete_own_distributions",
        "_delete_own_response_headers_policy",
    ):
        monkeypatch.setattr(deployer, step, lambda sid: [])

    def boom(_sid):
        raise RuntimeError("throttled")

    monkeypatch.setattr(deployer, "_settle_api_gateway_logging_role", boom)
    with caplog.at_level("WARNING", logger="idp_sdk._core.stack"):
        deployer._cleanup_additional_resources(ROOT_ID)
    assert "Failed to settle the API Gateway logging role: throttled" in caplog.text
