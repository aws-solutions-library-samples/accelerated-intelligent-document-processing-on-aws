# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A bucket named with ``--bucket-basename`` exists before anything writes to it.

``idp-feature-cli publish --bucket-basename <name>`` used to format the name and
hand it on without creating the bucket. The first writer was the remote arm64
builder staging its input there (for an extension with a dockerfile-recipe image,
on an x86_64 host), after the local image builds had already run, and it failed
with ``NoSuchBucket`` (#2885). The bucket is now created first, with the settings
a new default bucket gets, and an existing named bucket is used as it is.
"""

from __future__ import annotations

import json

import boto3
import pytest
from botocore.stub import Stubber
from click.testing import CliRunner
from moto import mock_aws

import idp_feature_sdk.cli as cli_mod
from idp_feature_sdk.pack import ensure_artifacts_bucket
from idp_feature_sdk.publisher import FeaturePublisher

REGION = "us-west-2"
NAMED = f"my-artifacts-{REGION}"


@pytest.fixture
def aws_credentials(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)


@pytest.fixture
def no_sts(monkeypatch):
    """A named bucket needs no account lookup."""
    real_client = boto3.client

    def client(service, *args, **kwargs):
        if service == "sts":
            pytest.fail("STS was called for a named bucket")
        return real_client(service, *args, **kwargs)

    monkeypatch.setattr(boto3, "client", client)


def _policy_sids(s3, bucket):
    policy = json.loads(s3.get_bucket_policy(Bucket=bucket)["Policy"])
    return {statement.get("Sid") for statement in policy["Statement"]}


def test_a_missing_named_bucket_is_created_private_and_ssl_only(
    aws_credentials, no_sts
):
    with mock_aws():
        assert ensure_artifacts_bucket(region=REGION, bucket=NAMED) == NAMED
        s3 = boto3.client("s3", region_name=REGION)
        s3.head_bucket(Bucket=NAMED)
        pab = s3.get_public_access_block(Bucket=NAMED)["PublicAccessBlockConfiguration"]
        assert all(pab.values()), pab
        assert "EnforceSSLOnly" in _policy_sids(s3, NAMED)


def test_an_existing_named_bucket_is_used_untouched(aws_credentials, no_sts):
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(
            Bucket=NAMED, CreateBucketConfiguration={"LocationConstraint": REGION}
        )
        assert ensure_artifacts_bucket(region=REGION, bucket=NAMED) == NAMED
        with pytest.raises(s3.exceptions.ClientError):
            s3.get_bucket_policy(Bucket=NAMED)
        with pytest.raises(s3.exceptions.ClientError):
            s3.get_public_access_block(Bucket=NAMED)


def test_a_named_bucket_this_identity_cannot_head_is_used_as_given(
    aws_credentials, monkeypatch
):
    """A bucket shared from another account may answer HeadBucket with 403; it
    was usable before this change and stays usable, with no create attempted."""
    client = boto3.client("s3", region_name=REGION)
    stubber = Stubber(client)
    stubber.add_client_error(
        "head_bucket",
        service_error_code="403",
        service_message="Forbidden",
        http_status_code=403,
        expected_params={"Bucket": NAMED},
    )
    monkeypatch.setattr(boto3, "client", lambda service, *a, **k: client)
    with stubber:
        assert ensure_artifacts_bucket(region=REGION, bucket=NAMED) == NAMED
        stubber.assert_no_pending_responses()


class _StagingImages:
    """Stands in for the extension's image build. Its first act is what the
    remote arm64 builder does first: stage its input in the artifacts bucket."""

    def __init__(self, staged):
        self.staged = staged

    def build(self, *, region, bucket, expected_bucket_owner=None):
        # HeadBucket rather than the PutObject itself: moto evaluates the new
        # bucket's EnforceSSLOnly policy and reads its own requests as plain
        # HTTP. What the staging needs, the bucket existing, is the same.
        boto3.client("s3", region_name=region).head_bucket(Bucket=bucket)
        self.staged.append(bucket)
        raise RuntimeError("stop after staging")


def test_publish_to_a_new_named_bucket_creates_it_before_the_first_upload(
    aws_credentials, monkeypatch, demo_feature_project
):
    staged: list[str] = []
    monkeypatch.setattr(
        FeaturePublisher,
        "_prepare_images",
        lambda self, manifest, image_request: _StagingImages(staged),
    )
    monkeypatch.setattr(FeaturePublisher, "_precheck_template", lambda *a, **k: None)
    monkeypatch.setattr(FeaturePublisher, "build", lambda self, manifest: None)
    with mock_aws():
        result = CliRunner().invoke(
            cli_mod.main,
            [
                "publish",
                str(demo_feature_project),
                "--bucket-basename",
                "my-artifacts",
                "--region",
                REGION,
            ],
        )
        assert staged == [NAMED], result.output
        s3 = boto3.client("s3", region_name=REGION)
        assert "EnforceSSLOnly" in _policy_sids(s3, NAMED)
    assert "stop after staging" in result.output
