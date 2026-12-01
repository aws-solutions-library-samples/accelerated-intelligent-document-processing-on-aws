# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for ``PublishOperation.ensure_artifacts_bucket``.

``idp-cli deploy --headless`` and ``--govcloud`` without ``--from-code`` upload
the transformed template to ``idp-accelerator-artifacts-<account>-<region>``. On
an account that has never published, that bucket does not exist, so the upload
needs a step that creates it. The tests run against ``moto`` and read the bucket
back, because a mock client accepts any call and cannot show that the bucket
ended up versioned and TLS-only.
"""

import json

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from idp_sdk import IDPClient
from idp_sdk.exceptions import IDPStackError

pytestmark = pytest.mark.unit

BUCKET = "idp-accelerator-artifacts-123456789012-us-west-2"
# us-east-1 is the one region where S3 rejects a CreateBucketConfiguration.
REGIONS = ["us-west-2", "us-east-1", "eu-central-1"]


@pytest.fixture(autouse=True)
def _aws_env(aws_credentials):
    """Pin a region and dummy credentials for every test in this file."""


def _bucket_name(region):
    return f"idp-accelerator-artifacts-123456789012-{region}"


def _ssl_statement(s3, bucket):
    policy = json.loads(s3.get_bucket_policy(Bucket=bucket)["Policy"])
    return [s for s in policy["Statement"] if s.get("Sid") == "EnforceSSLOnly"]


class TestEnsureArtifactsBucket:
    @pytest.mark.parametrize("region", REGIONS)
    def test_a_missing_bucket_is_created_versioned_and_tls_only(self, region):
        bucket = _bucket_name(region)
        with mock_aws():
            result = IDPClient(region=region).publish.ensure_artifacts_bucket(
                bucket, region
            )

            s3 = boto3.client("s3", region_name=region)
            assert result is True
            s3.head_bucket(Bucket=bucket)
            assert s3.get_bucket_versioning(Bucket=bucket).get("Status") == "Enabled"
            assert len(_ssl_statement(s3, bucket)) == 1

    def test_the_bucket_is_created_in_the_requested_region(self):
        with mock_aws():
            IDPClient(region="eu-central-1").publish.ensure_artifacts_bucket(
                BUCKET, "eu-central-1"
            )

            location = boto3.client(
                "s3", region_name="eu-central-1"
            ).get_bucket_location(Bucket=BUCKET)
            assert location["LocationConstraint"] == "eu-central-1"

    def test_an_existing_bucket_is_kept_and_reported_as_not_created(self):
        with mock_aws():
            s3 = boto3.client("s3", region_name="us-west-2")
            s3.create_bucket(
                Bucket=BUCKET,
                CreateBucketConfiguration={"LocationConstraint": "us-west-2"},
            )

            result = IDPClient(region="us-west-2").publish.ensure_artifacts_bucket(
                BUCKET, "us-west-2"
            )

            assert result is False
            # An operator's bucket is not switched to versioning.
            assert s3.get_bucket_versioning(Bucket=BUCKET).get("Status") is None
            assert len(_ssl_statement(s3, BUCKET)) == 1

    def test_a_second_call_changes_nothing(self):
        with mock_aws():
            publish = IDPClient(region="us-west-2").publish
            assert publish.ensure_artifacts_bucket(BUCKET, "us-west-2") is True
            assert publish.ensure_artifacts_bucket(BUCKET, "us-west-2") is False

            s3 = boto3.client("s3", region_name="us-west-2")
            assert len(_ssl_statement(s3, BUCKET)) == 1

    def test_a_bucket_the_caller_cannot_inspect_is_used_as_it_is(self):
        """A 403 from HeadBucket means the bucket exists; it is not created or changed.

        A deploy role may hold ``s3:PutObject`` on the bucket without
        ``s3:ListBucket``, which HeadBucket needs, and its upload would succeed.
        """
        forbidden = ClientError(
            {"Error": {"Code": "403", "Message": "Forbidden"}}, "HeadBucket"
        )
        with mock_aws():
            publish = IDPClient(region="us-west-2").publish
            s3 = boto3.client("s3", region_name="us-west-2")
            with pytest.MonkeyPatch.context() as mp:
                mp.setattr(
                    "idp_sdk.operations.publish.boto3.client",
                    lambda *a, **kw: _Raising(s3, forbidden),
                )
                assert publish.ensure_artifacts_bucket(BUCKET, "us-west-2") is False

            # Nothing was created on the caller's behalf.
            assert BUCKET not in [b["Name"] for b in s3.list_buckets()["Buckets"]]

    def test_any_other_error_on_the_existence_check_is_an_idp_stack_error(self):
        wrong_region = ClientError(
            {"Error": {"Code": "301", "Message": "Moved Permanently"}}, "HeadBucket"
        )
        with mock_aws():
            publish = IDPClient(region="us-west-2").publish
            s3 = boto3.client("s3", region_name="us-west-2")
            with pytest.MonkeyPatch.context() as mp:
                mp.setattr(
                    "idp_sdk.operations.publish.boto3.client",
                    lambda *a, **kw: _Raising(s3, wrong_region),
                )
                with pytest.raises(IDPStackError, match="Cannot access"):
                    publish.ensure_artifacts_bucket(BUCKET, "us-west-2")

    @pytest.mark.parametrize("step", ["put_bucket_versioning", "put_bucket_policy"])
    def test_a_bucket_that_cannot_be_secured_is_removed_so_a_retry_starts_clean(
        self, step
    ):
        """Without the rollback a retry would find the bucket and skip its setup."""
        failure = ClientError(
            {"Error": {"Code": "InternalError", "Message": "try again"}}, step
        )
        with mock_aws():
            publish = IDPClient(region="us-west-2").publish
            real = boto3.client("s3", region_name="us-west-2")
            with pytest.MonkeyPatch.context() as mp:
                mp.setattr(
                    "idp_sdk.operations.publish.boto3.client",
                    lambda *a, **kw: _Raising(real, failure, method=step),
                )
                with pytest.raises(IDPStackError, match="deleted again"):
                    publish.ensure_artifacts_bucket(BUCKET, "us-west-2")

            assert BUCKET not in [b["Name"] for b in real.list_buckets()["Buckets"]]

            # The retry creates the bucket again, with both settings.
            assert publish.ensure_artifacts_bucket(BUCKET, "us-west-2") is True
            assert real.get_bucket_versioning(Bucket=BUCKET).get("Status") == "Enabled"
            assert len(_ssl_statement(real, BUCKET)) == 1

    def test_a_failed_rollback_says_what_to_fix(self):
        failure = ClientError(
            {"Error": {"Code": "InternalError", "Message": "try again"}},
            "PutBucketVersioning",
        )
        with mock_aws():
            publish = IDPClient(region="us-west-2").publish
            real = boto3.client("s3", region_name="us-west-2")
            client = _Raising(real, failure, method="put_bucket_versioning")
            client = _Raising(client, failure, method="delete_bucket")
            with pytest.MonkeyPatch.context() as mp:
                mp.setattr(
                    "idp_sdk.operations.publish.boto3.client",
                    lambda *a, **kw: client,
                )
                with pytest.raises(IDPStackError, match="could not delete it"):
                    publish.ensure_artifacts_bucket(BUCKET, "us-west-2")

    def test_a_failed_create_is_an_idp_stack_error(self):
        denied = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "Denied"}}, "CreateBucket"
        )
        with mock_aws():
            publish = IDPClient(region="us-west-2").publish
            real = boto3.client("s3", region_name="us-west-2")
            with pytest.MonkeyPatch.context() as mp:
                mp.setattr(
                    "idp_sdk.operations.publish.boto3.client",
                    lambda *a, **kw: _Raising(real, denied, method="create_bucket"),
                )
                with pytest.raises(IDPStackError, match="Failed to create"):
                    publish.ensure_artifacts_bucket(BUCKET, "us-west-2")


class _Raising:
    """Wrap an S3 client and raise ``error`` from one method (default HeadBucket)."""

    def __init__(self, client, error, method="head_bucket"):
        self._client = client
        self._error = error
        self._method = method

    def __getattr__(self, name):
        if name == self._method:

            def _raise(*args, **kwargs):
                raise self._error

            return _raise
        return getattr(self._client, name)
