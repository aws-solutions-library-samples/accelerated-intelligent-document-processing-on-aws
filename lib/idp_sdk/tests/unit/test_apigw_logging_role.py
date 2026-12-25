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
from idp_sdk._core import stack as stack_mod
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


# ------------------------------------------- what every delete path reports
SELLER_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/idp-seller-entitlement/3"  # arn-partition-ok: test fixture
SELLER_ROLE = "idp-seller-entitlement-ApiGatewayCloudWatchRole-Q1"


def _delete_role_by_hand(iam, name: str) -> None:
    for policy in iam.list_attached_role_policies(RoleName=name)["AttachedPolicies"]:
        iam.detach_role_policy(RoleName=name, PolicyArn=policy["PolicyArn"])
    iam.delete_role(RoleName=name)


def test_a_role_deleted_by_hand_that_the_setting_still_names_is_reported(aws):
    """Nothing is left to settle, but logging in the Region is broken, and the
    delete is the last thing that knows it."""
    iam, apigateway, role = aws
    arn = role(OURS)
    _set(apigateway, arn)
    _delete_role_by_hand(iam, OURS)
    settled = subject.settle(apigateway, iam, OURS, REGION)
    assert settled.action == subject.ABSENT
    assert settled.setting == arn
    assert "not working" in (settled.note or "") and "update-account" in (
        settled.note or ""
    )
    # The setting is not changed: no role of this deployment is left to name.
    assert _setting(apigateway) == arn


def test_a_role_already_gone_with_an_unreadable_setting_needs_nothing(aws):
    """The role is gone either way; an unreadable setting adds nothing to say."""
    iam, _, _ = aws

    class Refusing:
        def get_account(self):
            raise _denied("GetAccount")

    settled = subject.settle(Refusing(), iam, OURS, REGION)
    assert settled.action == subject.ABSENT
    assert settled.note is None and settled.setting is None


def test_the_settlement_records_what_the_setting_names_afterwards(aws):
    iam, apigateway, role = aws
    role(OURS)
    other = role(OTHER)
    _set(apigateway, other)
    assert subject.settle(apigateway, iam, OURS, REGION).setting == other
    assert subject.settle(apigateway, iam, OURS, REGION).setting == other  # ABSENT


def test_a_role_deleted_by_hand_is_not_listed_as_retained(aws):
    """The CloudFormation report lists what CloudFormation recorded as
    DELETE_SKIPPED; a role someone has deleted since is not left over."""
    iam, apigateway, role = aws
    role(OURS)
    deployer = _deployer()
    listed = deployer.get_retained_resources_after_deletion(ROOT_ID)
    assert [r["physical_id"] for r in listed["other"]] == [OURS, "acct"]
    _delete_role_by_hand(iam, OURS)
    listed = deployer.get_retained_resources_after_deletion(ROOT_ID)
    assert [r["physical_id"] for r in listed["other"]] == ["acct"]


def test_a_role_that_cannot_be_read_is_still_listed_as_retained(monkeypatch):
    deployer = _deployer()

    class Refusing:
        def get_role(self, RoleName):
            raise _denied("GetRole")

    monkeypatch.setattr(stack_mod.boto3, "client", lambda *a, **k: Refusing())
    listed = deployer.get_retained_resources_after_deletion(ROOT_ID)
    assert OURS in [r["physical_id"] for r in listed["other"]]


def test_cloudformation_delete_drops_a_role_already_gone_from_the_report(aws):
    deployer = _deployer()
    deployer._settle_api_gateway_logging_role(ROOT_ID)
    assert OURS in deployer._deleted_retained_roles


def test_a_role_retained_in_the_root_stack_is_settled(aws):
    """The Seller Entitlement Service declares the role in its root stack, not in
    an API resolver stack; its delete settles it the same way."""
    iam, apigateway, role = aws
    role(SELLER_ROLE)
    _set(apigateway, role(OTHER))
    deployer = StackDeployer(region=REGION)
    deployer.cfn = FakeCfn(
        {
            SELLER_ID: [
                _resource(
                    "ApiGatewayCloudWatchRole",
                    SELLER_ROLE,
                    "AWS::IAM::Role",
                    "DELETE_SKIPPED",
                )
            ]
        }
    )
    deployer._settle_api_gateway_logging_role(SELLER_ID)
    assert not _exists(iam, SELLER_ROLE)
    assert _setting(apigateway).endswith(f"/{OTHER}")


def test_a_root_stack_role_the_setting_names_is_kept_and_unchanged(aws):
    iam, apigateway, role = aws
    arn = role(SELLER_ROLE)
    _set(apigateway, arn)
    cfn = FakeCfn(
        {
            SELLER_ID: [
                _resource(
                    "ApiGatewayCloudWatchRole",
                    SELLER_ROLE,
                    "AWS::IAM::Role",
                    "DELETE_SKIPPED",
                )
            ]
        }
    )
    settled = subject.settle_stack(cfn, apigateway, iam, SELLER_ID, REGION)
    assert [s.action for s in settled] == [subject.IN_USE]
    assert _exists(iam, SELLER_ROLE) and _setting(apigateway) == arn


class _MonitorCfn(FakeCfn):
    """``describe_stacks`` too: listed while deleting, then gone."""

    class exceptions:  # noqa: N801 - mirrors botocore's client attribute
        ClientError = ClientError

    def __init__(self, stacks):
        super().__init__(stacks)
        self.polls = 0

    def describe_stacks(self, StackName):  # noqa: N803 - boto3 casing
        self.polls += 1
        if self.polls == 1:
            return {
                "Stacks": [{"StackStatus": "DELETE_IN_PROGRESS", "StackId": ROOT_ID}]
            }
        raise ClientError(
            {"Error": {"Code": "ValidationError", "Message": "does not exist"}},
            "DescribeStacks",
        )


def _cleanup_steps_only_settle(monkeypatch, deployer) -> None:
    monkeypatch.delenv("AWS_MAX_ATTEMPTS", raising=False)
    monkeypatch.delenv("AWS_RETRY_MODE", raising=False)
    for step in (
        "_delete_own_retained_roles",
        "_disable_or_delete_own_distributions",
        "_delete_own_response_headers_policy",
    ):
        monkeypatch.setattr(deployer, step, lambda sid: [])


class _Client:
    _region = REGION

    def _require_stack(self, name):
        return name


def test_a_delete_already_in_progress_reports_the_kept_role(aws, monkeypatch):
    """``idp-cli delete`` on a stack already being deleted watches it with
    ``monitor``; the cleanup after it has the same note to give as a delete
    the command started, and gives it once."""
    from idp_sdk.operations.stack import StackOperation

    _, apigateway, role = aws
    _set(apigateway, role(OURS))
    deployer = _deployer()
    stacks = deployer.cfn.stacks
    deployer.cfn = _MonitorCfn(stacks)
    _cleanup_steps_only_settle(monkeypatch, deployer)
    monkeypatch.setattr(stack_mod, "StackDeployer", lambda region: deployer)
    result = StackOperation(_Client()).monitor(
        "idp", operation="DELETE", poll_interval_seconds=0
    )
    assert result.success
    assert len(result.warnings) == 1 and OURS in result.warnings[0]


def test_the_second_cleanup_run_of_force_delete_all_reports_once(aws, monkeypatch):
    """``--force-delete-all`` runs the cleanup again after the delete's own run.
    What only the second run settles (the first could not list the deleted
    stack) reaches the result, and a note the first run gave is not repeated."""
    from idp_sdk.operations.stack import StackOperation

    _, apigateway, role = aws
    _set(apigateway, role(OURS))
    deployer = _deployer()
    _cleanup_steps_only_settle(monkeypatch, deployer)
    monkeypatch.setattr(deployer, "_discover_auto_created_log_groups", lambda n: [])
    first = "network interface eni-1 not deleted: refused"

    def _delete_stack(stack_name, empty_buckets, wait, defer_eni_release):
        return {
            "stack_name": stack_name,
            "stack_id": ROOT_ID,
            "status": "DELETE_COMPLETE",
            "success": True,
            "warnings": [first],
        }

    monkeypatch.setattr(deployer, "delete_stack", _delete_stack)
    monkeypatch.setattr(stack_mod, "StackDeployer", lambda region: deployer)
    result = StackOperation(_Client()).delete("idp", force_delete_all=True)
    assert result.warnings[0] == first
    assert len(result.warnings) == 2 and OURS in result.warnings[1]


def test_a_note_given_twice_is_reported_once(monkeypatch):
    from idp_sdk.operations.stack import StackOperation

    note = "Kept the retained role r: it is the API Gateway CloudWatch Logs role"
    monkeypatch.setattr(stack_mod.StackDeployer, "__init__", lambda self, region: None)
    monkeypatch.setattr(
        stack_mod.StackDeployer,
        "delete_stack",
        lambda self, **kw: {
            "stack_id": ROOT_ID,
            "status": "DELETE_COMPLETE",
            "success": True,
            "warnings": [note],
        },
    )
    monkeypatch.setattr(
        stack_mod.StackDeployer,
        "cleanup_retained_resources",
        lambda self, sid: (
            self.__dict__.setdefault("_delete_notes", []).append(note) or {}
        ),
    )
    result = StackOperation(_Client()).delete("idp", force_delete_all=True)
    assert result.warnings == [note]


# --------------------------------------------- Terraform report afterwards
def test_the_terraform_report_does_not_name_a_role_the_delete_deleted(aws):
    """The state's account setting names this deployment's role; once the
    delete has deleted it (the setting names another role), the report says what
    the setting names now."""
    from idp_sdk.operations.stack import StackOperation

    iam, apigateway, role = aws
    role(OURS)
    other = role(OTHER)
    _set(apigateway, other)
    retained = tf.retained_report(STATE, [ROLE_ADDR, ATTACH_ADDR, ACCOUNT_ADDR])
    StackOperation._settle_terraform_logging_roles([OURS], retained, REGION)
    assert not _exists(iam, OURS)
    [account] = retained["other"]
    assert OURS not in account["display_name"] and other in account["display_name"]


def test_the_terraform_report_says_a_setting_naming_no_role(aws):
    from idp_sdk.operations.stack import StackOperation

    _, _, role = aws
    role(OURS)
    retained = tf.retained_report(STATE, [ROLE_ADDR, ATTACH_ADDR, ACCOUNT_ADDR])
    StackOperation._settle_terraform_logging_roles([OURS], retained, REGION)
    [account] = retained["other"]
    assert OURS not in account["display_name"]
    assert "names no CloudWatch Logs role" in account["display_name"]


def test_the_terraform_report_says_the_setting_names_a_deleted_role(aws):
    from idp_sdk.operations.stack import StackOperation

    iam, apigateway, role = aws
    _set(apigateway, role(OURS))
    _delete_role_by_hand(iam, OURS)
    retained = tf.retained_report(STATE, [ROLE_ADDR, ATTACH_ADDR, ACCOUNT_ADDR])
    warnings = StackOperation._settle_terraform_logging_roles([OURS], retained, REGION)
    [account] = retained["other"]
    assert "no longer exists" in account["display_name"]
    assert len(warnings) == 1 and "not working" in warnings[0]
