# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What a deleted deployment left that is still encrypted with its retained key.

A deployment's key is retained, and so are tables and buckets it encrypts,
including the nested ``FeaturePlatformStack``'s ``InstalledFeaturesTable``. The
delete's guidance used to say "delete those buckets, then schedule the key's
deletion", which left that table encrypted with a key pending deletion; AWS then
reported it as ``INACCESSIBLE_ENCRYPTION_CREDENTIALS``. These tests drive the
check that now names every table and bucket still using the key, against moto's
real DynamoDB, S3 and KMS, so the encryption each resource reports is the one it
was created with.
"""

from __future__ import annotations

from typing import Any, Dict, List

import boto3
import pytest
from moto import mock_aws

from idp_sdk._core.retained_key_users import KeyUsers, key_users
from idp_sdk._core.stack import StackDeployer

pytestmark = pytest.mark.unit

REGION = "us-east-1"
STACK = "ctm-ext1224"
ROOT_ID = f"arn:aws:cloudformation:{REGION}:123456789012:stack/{STACK}/1"  # arn-partition-ok: test fixture
NESTED_ID = f"arn:aws:cloudformation:{REGION}:123456789012:stack/{STACK}-FeaturePlatformStack-3B1U/2"  # arn-partition-ok: test fixture
NESTED_TABLE = f"{STACK}-FeaturePlatformStack-3B1U-InstalledFeaturesTable-15XM"


def _table(name: str, key_arn: str = "") -> None:
    sse: Dict[str, Any] = {"Enabled": True}
    if key_arn:
        sse = {"Enabled": True, "SSEType": "KMS", "KMSMasterKeyId": key_arn}
    boto3.client("dynamodb", region_name=REGION).create_table(
        TableName=name,
        KeySchema=[{"AttributeName": "featureId", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "featureId", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
        SSESpecification=sse,
    )


def _bucket(name: str, key: str = "") -> None:
    s3 = boto3.client("s3", region_name=REGION)
    s3.create_bucket(Bucket=name)
    default: Dict[str, str] = {"SSEAlgorithm": "AES256"}
    if key:
        default = {"SSEAlgorithm": "aws:kms", "KMSMasterKeyID": key}
    s3.put_bucket_encryption(
        Bucket=name,
        ServerSideEncryptionConfiguration={
            "Rules": [{"ApplyServerSideEncryptionByDefault": default}]
        },
    )


def _key() -> Dict[str, str]:
    meta = boto3.client("kms", region_name=REGION).create_key()["KeyMetadata"]
    return {"id": meta["KeyId"], "arn": meta["Arn"]}


@pytest.fixture
def aws(aws_credentials):
    with mock_aws():
        yield


def test_every_table_and_bucket_still_encrypted_with_the_key_is_named(aws):
    """The nested table is found by its name's prefix, a bucket naming the key by
    id and one naming it by ARN are both found, and nothing using another key,
    no key or an AWS owned key is named."""
    stack_key, other_key = _key(), _key()
    _table(NESTED_TABLE, stack_key["arn"])
    _table(f"{STACK}-FeaturePlatformStack-9ZZZ-Other-1", other_key["arn"])
    _table(f"{STACK}-AwsOwned-1")
    _table("unrelated-table", stack_key["arn"])
    _bucket(f"{STACK}-configurationbucket-abc", stack_key["arn"])
    _bucket(f"{STACK}-feature-pii-restrictedbucket-def", stack_key["id"])
    _bucket(f"{STACK}-loggingbucket-ghi")
    _bucket(f"{STACK}-other-key-bucket", other_key["id"])

    report = key_users(REGION, [stack_key["id"]], STACK)

    assert report == {
        stack_key["id"]: {
            "users": [
                f"DynamoDB table {NESTED_TABLE}",
                f"S3 bucket {STACK}-configurationbucket-abc",
                f"S3 bucket {STACK}-feature-pii-restrictedbucket-def",
            ],
            "unchecked": [],
        }
    }


def test_a_named_candidate_outside_the_prefix_is_checked_too(aws):
    """A retained resource from the stack's resource list is a candidate whatever
    its name (a bucket name CloudFormation truncated, a custom name)."""
    key = _key()
    _table("custom-name-table", key["arn"])

    report = key_users(REGION, [key["arn"]], STACK, tables=["custom-name-table"])

    assert report[key["arn"]]["users"] == ["DynamoDB table custom-name-table"]


def test_a_key_nothing_uses_any_more_reports_no_users(aws):
    """After the cleanup deleted the table, the key is reported as unused, which
    is what lets the caller print the command that schedules its deletion."""
    key = _key()
    _table(NESTED_TABLE, key["arn"])
    boto3.client("dynamodb", region_name=REGION).delete_table(TableName=NESTED_TABLE)

    report = key_users(REGION, [key["id"]], STACK, tables=[NESTED_TABLE])

    assert report == {key["id"]: {"users": [], "unchecked": []}}


def test_a_table_still_being_deleted_uses_no_key(aws):
    """DeleteTable returns while the table is DELETING and describe still answers
    with its old encryption; moto deletes at once, so the status is set here."""
    key = _key()
    _table(NESTED_TABLE, key["arn"])
    real = boto3.client("dynamodb", region_name=REGION)

    class DeletingDynamo:
        def get_paginator(self, name):
            return real.get_paginator(name)

        def describe_table(self, **kwargs):
            out = real.describe_table(**kwargs)
            out["Table"]["TableStatus"] = "DELETING"
            return out

    finder = KeyUsers(
        DeletingDynamo(),
        boto3.client("s3", region_name=REGION),
        boto3.client("kms", region_name=REGION),
    )

    assert finder.find([key["id"]], STACK) == {
        key["id"]: {"users": [], "unchecked": []}
    }


def test_a_key_reference_that_does_not_resolve_is_unchecked(aws):
    """A bucket naming its key by an alias deleted with the stack says nothing
    about which key it is, so the key must not be reported as unused."""
    key = _key()
    _bucket(f"{STACK}-inputbucket-abc", "alias/ctm-ext1224-customer-encryption-key")

    report = key_users(REGION, [key["id"]], STACK)

    assert report[key["id"]]["users"] == []
    assert report[key["id"]]["unchecked"] == [
        f"S3 bucket {STACK}-inputbucket-abc (its key "
        "alias/ctm-ext1224-customer-encryption-key could not be resolved)"
    ]


def test_what_could_not_be_read_is_reported_rather_than_read_as_unused(aws):
    """An access-denied describe must not make the key look safe to delete."""
    key = _key()
    _table(NESTED_TABLE, key["arn"])

    class Denied(Exception):
        response = {"Error": {"Code": "AccessDeniedException"}}

    class DenyingDynamo:
        def __init__(self, real):
            self.real = real

        def get_paginator(self, name):
            return self.real.get_paginator(name)

        def describe_table(self, **kwargs):
            raise Denied("not authorized to describe")

    finder = KeyUsers(
        DenyingDynamo(boto3.client("dynamodb", region_name=REGION)),
        boto3.client("s3", region_name=REGION),
        boto3.client("kms", region_name=REGION),
    )
    report = finder.find([key["id"]], STACK)

    assert report[key["id"]]["users"] == []
    assert report[key["id"]]["unchecked"] == [
        f"DynamoDB table {NESTED_TABLE} (not authorized to describe)"
    ]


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


def test_a_deleted_stack_reports_its_key_and_the_nested_table_using_it(aws):
    """The shape of the reported case: the root stack's key and the nested
    stack's table are DELETE_SKIPPED, every bucket was deleted, and the table is
    what still uses the key."""
    key = _key()
    _table(NESTED_TABLE, key["arn"])
    deployer = StackDeployer(region=REGION)
    deployer.cfn = FakeCfn(
        {
            ROOT_ID: [
                _resource(
                    "CustomerManagedEncryptionKey",
                    key["id"],
                    "AWS::KMS::Key",
                    "DELETE_SKIPPED",
                ),
                _resource(
                    "FeaturePlatformStack",
                    NESTED_ID,
                    "AWS::CloudFormation::Stack",
                    "DELETE_COMPLETE",
                ),
            ],
            NESTED_ID: [
                _resource(
                    "InstalledFeaturesTable",
                    NESTED_TABLE,
                    "AWS::DynamoDB::Table",
                    "DELETE_SKIPPED",
                ),
            ],
        }
    )

    found = deployer.retained_kms_keys(ROOT_ID)

    assert found == {
        "kms_keys_retained": [key["id"]],
        "kms_key_users": {
            key["id"]: {"users": [f"DynamoDB table {NESTED_TABLE}"], "unchecked": []}
        },
    }


def test_a_nested_stack_whose_listing_fails_once_reports_nothing(aws):
    """A throttled listing of a nested stack must not yield a report for the part
    that was read: the stacks below it, which could hold a table still using the
    key, were never read. The report is withheld (None, and the CLI prints the
    generic steps)."""
    key = _key()
    grandchild = NESTED_ID.replace("/2", "/3")
    _table(NESTED_TABLE, key["arn"])
    stacks = {
        ROOT_ID: [
            _resource(
                "CustomerManagedEncryptionKey",
                key["id"],
                "AWS::KMS::Key",
                "DELETE_SKIPPED",
            ),
            _resource(
                "FeaturePlatformStack",
                NESTED_ID,
                "AWS::CloudFormation::Stack",
                "DELETE_COMPLETE",
            ),
        ],
        NESTED_ID: [
            _resource(
                "Inner", grandchild, "AWS::CloudFormation::Stack", "DELETE_COMPLETE"
            )
        ],
        grandchild: [
            _resource(
                "CustomTable",
                "custom-name-table",
                "AWS::DynamoDB::Table",
                "DELETE_SKIPPED",
            )
        ],
    }
    failed = []

    class FlakyCfn(FakeCfn):
        def get_paginator(self, name):
            inner = super().get_paginator(name)

            class Paginator:
                def paginate(self, StackName):
                    if StackName == NESTED_ID and not failed:
                        failed.append(StackName)
                        raise RuntimeError("Throttling: Rate exceeded")
                    return inner.paginate(StackName=StackName)

            return Paginator()

    _table("custom-name-table", key["arn"])
    deployer = StackDeployer(region=REGION)
    deployer.cfn = FlakyCfn(stacks)

    assert deployer.retained_kms_keys(ROOT_ID) is None


def test_a_stack_that_kept_no_key_reports_nothing(aws):
    deployer = StackDeployer(region=REGION)
    deployer.cfn = FakeCfn({ROOT_ID: []})

    assert deployer.retained_kms_keys(ROOT_ID) is None


def test_the_force_cleanup_result_carries_what_still_uses_each_key(aws):
    """``cleanup_retained_resources`` adds ``kms_key_users`` on every return path
    through ``_with_key_users``: here a table the cleanup failed to delete."""
    key = _key()
    _table(NESTED_TABLE, key["arn"])
    deployer = StackDeployer(region=REGION)
    results = {"errors": [{"resource": NESTED_TABLE}], "kms_keys_retained": [key["id"]]}

    out = deployer._with_key_users(
        results, STACK, {"dynamodb_tables": [{"physical_id": NESTED_TABLE}]}
    )

    assert out["kms_key_users"] == {
        key["id"]: {"users": [f"DynamoDB table {NESTED_TABLE}"], "unchecked": []}
    }
