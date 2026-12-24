# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Deleting a deployment removes the retained roles it no longer needs (#2964).

Two roles of the knowledge base's nested stack carry ``DeletionPolicy: Retain`` so
that an update removing the knowledge base does not fail for a deployer that may
not call ``iam:DeleteRole`` (#315). CloudFormation therefore skipped them on every
delete too, and ``idp-cli delete`` left them behind. ``StackDeployer`` now deletes
them after the stack is gone, choosing them by the deleted stacks' own resource
lists.

IAM is moto's, so the roles, their policies and their deletion are real. The
deleted stack's resource lists are a fake: moto does not record ``DELETE_SKIPPED``
for a retained resource of a deleted nested stack, and that status is the thing
the cleanup must read.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

import boto3
import pytest
from moto import mock_aws

from idp_sdk._core import stack as stack_mod
from idp_sdk._core.stack import StackDeployer

pytestmark = pytest.mark.unit

ROOT_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/idp/1"  # arn-partition-ok: test fixture
KB_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/idp-DOCUMENTKB-X/2"  # arn-partition-ok: test fixture
TRUST = json.dumps(
    {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": "lambda.amazonaws.com"},
                "Action": "sts:AssumeRole",
            }
        ],
    }
)


class FakeCfn:
    """``list_stack_resources`` over fixed resource lists, by stack id."""

    def __init__(self, stacks: Dict[str, List[Dict[str, Any]]]):
        self.stacks = stacks
        self.listed: List[str] = []

    def get_paginator(self, name: str):
        assert name == "list_stack_resources"
        fake = self

        class Paginator:
            def paginate(self, StackName: str):
                fake.listed.append(StackName)
                return [{"StackResourceSummaries": fake.stacks[StackName]}]

        return Paginator()


def _resource(logical: str, physical: str, kind: str, status: str) -> Dict[str, str]:
    return {
        "LogicalResourceId": logical,
        "PhysicalResourceId": physical,
        "ResourceType": kind,
        "ResourceStatus": status,
    }


def _managed_policy(iam) -> str:
    """A customer managed policy to attach (moto holds no AWS managed ones)."""
    try:
        return iam.create_policy(
            PolicyName="attached",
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
    except iam.exceptions.EntityAlreadyExistsException:
        account = boto3.client("sts", region_name="us-east-1").get_caller_identity()[
            "Account"
        ]
        return (
            f"arn:aws:iam::{account}:policy/attached"  # arn-partition-ok: test fixture
        )


def _make_role(iam, name: str) -> None:
    iam.create_role(RoleName=name, AssumeRolePolicyDocument=TRUST)
    iam.put_role_policy(
        RoleName=name,
        PolicyName="inline",
        PolicyDocument=json.dumps(
            {
                "Version": "2012-10-17",
                "Statement": [
                    {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": "*"}
                ],
            }
        ),
    )
    iam.attach_role_policy(RoleName=name, PolicyArn=_managed_policy(iam))


def _roles(iam) -> List[str]:
    return sorted(r["RoleName"] for r in iam.list_roles()["Roles"])


@pytest.fixture
def deployer(aws_credentials):
    with mock_aws():
        iam = boto3.client("iam", region_name="us-east-1")
        for name in ("kb-scheduler", "kb-ingestion", "kb-other", "kb-deleted"):
            _make_role(iam, name)
        d = StackDeployer(region="us-east-1")
        d.cfn = FakeCfn(
            {
                ROOT_ID: [
                    _resource(
                        "DOCUMENTKB",
                        KB_ID,
                        "AWS::CloudFormation::Stack",
                        "DELETE_COMPLETE",
                    ),
                    _resource(
                        "SomeRole", "kb-other", "AWS::IAM::Role", "DELETE_SKIPPED"
                    ),
                ],
                KB_ID: [
                    _resource(
                        "DataSourceSchedulerRole",
                        "kb-scheduler",
                        "AWS::IAM::Role",
                        "DELETE_SKIPPED",
                    ),
                    _resource(
                        "StartIngestionJobFunctionRole",
                        "kb-ingestion",
                        "AWS::IAM::Role",
                        "DELETE_SKIPPED",
                    ),
                    # A role CloudFormation deleted itself is not touched.
                    _resource(
                        "KnowledgeBaseRole",
                        "kb-deleted",
                        "AWS::IAM::Role",
                        "DELETE_COMPLETE",
                    ),
                ],
            }
        )
        yield d, iam


def test_the_two_retained_knowledge_base_roles_are_deleted(deployer):
    d, iam = deployer

    deleted = d._delete_own_retained_roles(ROOT_ID)

    assert sorted(deleted) == ["kb-ingestion", "kb-scheduler"]
    assert _roles(iam) == ["kb-deleted", "kb-other"]


def test_a_retained_role_outside_the_map_is_left(deployer):
    """Only the roles a delete of the deployment no longer needs: the map is the
    whole list, so an intentionally retained role elsewhere (such as API
    Gateway's account-wide CloudWatch role) is never deleted here."""
    d, iam = deployer
    d.cfn.stacks[KB_ID].append(
        _resource(
            "ApiGatewayCloudWatchRole", "kb-other", "AWS::IAM::Role", "DELETE_SKIPPED"
        )
    )

    d._delete_own_retained_roles(ROOT_ID)

    assert "kb-other" in _roles(iam)


def test_a_role_that_is_already_gone_is_not_reported(deployer):
    d, iam = deployer
    iam.detach_role_policy(RoleName="kb-scheduler", PolicyArn=_managed_policy(iam))
    iam.delete_role_policy(RoleName="kb-scheduler", PolicyName="inline")
    iam.delete_role(RoleName="kb-scheduler")

    assert d._delete_own_retained_roles(ROOT_ID) == ["kb-ingestion"]


def test_a_refused_delete_is_logged_and_the_rest_continue(
    deployer, monkeypatch, caplog
):
    """A deployer denied ``iam:DeleteRole`` (#315) still gets a deleted deployment;
    the role it could not delete is named."""
    from botocore.exceptions import ClientError

    d, iam = deployer
    real = stack_mod._delete_role

    class Denying:
        def __init__(self, client):
            self._client = client

        def __getattr__(self, name):
            return getattr(self._client, name)

        def delete_role(self, RoleName):
            if RoleName == "kb-scheduler":
                raise ClientError(
                    {"Error": {"Code": "AccessDenied", "Message": "explicit deny"}},
                    "DeleteRole",
                )
            return self._client.delete_role(RoleName=RoleName)

    monkeypatch.setattr(
        stack_mod, "_delete_role", lambda client, name: real(Denying(client), name)
    )

    deleted = d._delete_own_retained_roles(ROOT_ID)

    assert deleted == ["kb-ingestion"]
    assert "kb-scheduler" in _roles(iam)
    assert (
        "Could not delete the retained role kb-scheduler (AccessDenied)" in caplog.text
    )


def test_a_deployment_without_the_knowledge_base_deletes_nothing(deployer):
    d, iam = deployer
    d.cfn.stacks[ROOT_ID] = [d.cfn.stacks[ROOT_ID][1]]

    assert d._delete_own_retained_roles(ROOT_ID) == []
    assert d.cfn.listed == [ROOT_ID]


def test_the_retained_report_leaves_out_a_role_the_cleanup_deleted(
    deployer, monkeypatch
):
    """``cleanup_retained_resources`` (``--force-delete-all``) reports what is
    still there; a deleted role is not, so it is not listed as one that cannot be
    deleted."""
    d, _ = deployer
    monkeypatch.setattr(
        d,
        "get_retained_resources_after_deletion",
        lambda _id: {
            "dynamodb_tables": [],
            "log_groups": [],
            "s3_buckets": [],
            "other": [
                {"type": "AWS::IAM::Role", "physical_id": "kb-scheduler"},
                {"type": "AWS::IAM::Role", "physical_id": "kb-kept"},
            ],
        },
    )

    def cleanup(_id):
        d._deleted_retained_roles.add("kb-scheduler")

    monkeypatch.setattr(d, "_cleanup_additional_resources", cleanup)
    monkeypatch.setattr(d, "_discover_auto_created_log_groups", lambda _name: [])

    captured = {}
    real_get = d.get_retained_resources_after_deletion

    def remember(_id):
        captured["retained"] = real_get(_id)
        return captured["retained"]

    monkeypatch.setattr(d, "get_retained_resources_after_deletion", remember)

    d.cleanup_retained_resources(ROOT_ID)

    assert [r["physical_id"] for r in captured["retained"]["other"]] == ["kb-kept"]


def test_a_second_cleanup_keeps_the_roles_the_first_deleted(deployer, monkeypatch):
    """``delete --force-delete-all`` runs the cleanup twice on one deployer: once
    when ``delete_stack`` has waited, and again in ``cleanup_retained_resources``,
    when the roles are already gone. The report must still leave them out."""
    d, _ = deployer
    for name in (
        "_disable_or_delete_own_distributions",
        "_delete_own_response_headers_policy",
    ):
        monkeypatch.setattr(d, name, lambda _id: None)

    d._cleanup_additional_resources(ROOT_ID)  # delete_stack(wait=True)
    assert d._deleted_retained_roles == {"kb-ingestion", "kb-scheduler"}
    d._cleanup_additional_resources(ROOT_ID)  # cleanup_retained_resources
    assert d._deleted_retained_roles == {"kb-ingestion", "kb-scheduler"}

    monkeypatch.setattr(
        d,
        "get_retained_resources_after_deletion",
        lambda _id: {
            "dynamodb_tables": [],
            "log_groups": [],
            "s3_buckets": [],
            "other": [
                {"type": "AWS::IAM::Role", "physical_id": "kb-scheduler"},
                {"type": "AWS::IAM::Role", "physical_id": "kb-ingestion"},
            ],
        },
    )
    monkeypatch.setattr(d, "_discover_auto_created_log_groups", lambda _name: [])
    reported = {}
    real_cleanup = d._cleanup_additional_resources

    def remember(identifier):
        real_cleanup(identifier)

    monkeypatch.setattr(d, "_cleanup_additional_resources", remember)
    original = d.get_retained_resources_after_deletion

    def keep(identifier):
        reported["retained"] = original(identifier)
        return reported["retained"]

    monkeypatch.setattr(d, "get_retained_resources_after_deletion", keep)

    d.cleanup_retained_resources(ROOT_ID)

    assert reported["retained"]["other"] == []


class _Refusing(FakeCfn):
    """Refuses to list the stack named ``refuse``."""

    def __init__(self, stacks, refuse):
        super().__init__(stacks)
        self.refuse = refuse

    def get_paginator(self, name):
        inner = super().get_paginator(name)
        refuse = self.refuse

        class Paginator:
            def paginate(self, StackName):
                if StackName == refuse:
                    raise RuntimeError("Throttling: Rate exceeded")
                return inner.paginate(StackName=StackName)

        return Paginator()


def test_a_deleted_stack_that_cannot_be_listed_deletes_nothing(deployer, caplog):
    d, iam = deployer
    d.cfn = _Refusing(d.cfn.stacks, ROOT_ID)

    assert d._delete_own_retained_roles(ROOT_ID) == []
    assert "kb-scheduler" in _roles(iam)
    assert "Could not list the stacks" in caplog.text


def test_a_nested_stack_that_cannot_be_listed_deletes_nothing(deployer, caplog):
    d, iam = deployer
    d.cfn = _Refusing(d.cfn.stacks, KB_ID)

    assert d._delete_own_retained_roles(ROOT_ID) == []
    assert "kb-ingestion" in _roles(iam)
    assert "Could not list the resources of DOCUMENTKB" in caplog.text


def test_a_failing_role_cleanup_does_not_stop_the_rest(deployer, monkeypatch, caplog):
    d, _ = deployer

    def broken(_id):
        raise RuntimeError("boom")

    monkeypatch.setattr(d, "_delete_own_retained_roles", broken)
    reached = []
    monkeypatch.setattr(
        d, "_disable_or_delete_own_distributions", lambda _id: reached.append(_id)
    )
    monkeypatch.setattr(d, "_delete_own_response_headers_policy", lambda _id: None)

    d._cleanup_additional_resources(ROOT_ID)

    assert "Failed to delete retained roles: boom" in caplog.text
    assert reached == [ROOT_ID]
