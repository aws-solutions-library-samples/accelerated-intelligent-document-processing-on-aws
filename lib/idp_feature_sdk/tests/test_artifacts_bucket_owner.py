# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The feature SDK confirms that this account owns its default artifacts bucket.

``ensure_artifacts_bucket`` resolves ``idp-accelerator-artifacts-<account>-<region>``
when no ``--bucket-basename`` is given. That name does not by itself establish which
account owns a bucket that already exists, so the lookup and every later request to
that bucket (``publish``, ``publish-pack``, ``deploy-pack``, and the seller
``publish-endpoint`` pointer) carry ``ExpectedBucketOwner``, and the owner is
confirmed with an owner-checked ``HeadBucket`` before ``sam package``, which uploads
with its own client. Issue #2327.

``moto`` does not enforce ``ExpectedBucketOwner``, so these tests assert on the
request parameters, through a botocore event recorder or a ``Stubber`` whose
``expected_params`` include it, and the refusal is a stubbed 403, which is how S3
answers an owner mismatch.
"""

from __future__ import annotations

from pathlib import Path

import boto3
import pytest
from botocore.stub import Stubber
from click.testing import CliRunner
from moto import mock_aws

import idp_feature_sdk.cli as cli_mod
from idp_feature_sdk import FeaturePublisher
from idp_feature_sdk.pack import PackPublisher, ensure_artifacts_bucket
from idp_feature_sdk.publisher import FeaturePublisher as _FP
from idp_feature_sdk.s3_owner import BucketNotOwnedError

ACCOUNT = "123456789012"  # moto's default account
REGION = "us-east-1"
BUCKET = f"idp-accelerator-artifacts-{ACCOUNT}-{REGION}"
_HOST_URL = "https://example.s3.us-east-1.amazonaws.com/host/idp-main.yaml"


@pytest.fixture
def recorded(monkeypatch):
    """Every S3 request any client built through ``boto3.client`` makes, with the
    parameters it is finally sent with (``before-parameter-build`` runs after the
    owner binding)."""
    seen: list[tuple[str, dict]] = []
    real_client = boto3.client

    def recording_client(service, *args, **kwargs):
        client = real_client(service, *args, **kwargs)
        if service == "s3":
            client.meta.events.register(
                "before-parameter-build.s3.*",
                lambda params, model, **_: seen.append((model.name, dict(params))),
            )
        return client

    monkeypatch.setattr(boto3, "client", recording_client)
    return seen


def _to_bucket(seen, bucket=BUCKET):
    return [(name, params) for name, params in seen if params.get("Bucket") == bucket]


def _stub_s3(monkeypatch, client):
    real_client = boto3.client
    monkeypatch.setattr(
        boto3,
        "client",
        lambda service, *a, **k: (
            client if service == "s3" else real_client(service, *a, **k)
        ),
    )


def _forbidden_head(stubber, bucket=BUCKET):
    stubber.add_client_error(
        "head_bucket",
        service_error_code="403",
        service_message="Forbidden",
        http_status_code=403,
        expected_params={"Bucket": bucket, "ExpectedBucketOwner": ACCOUNT},
    )


def _fake_sam(calls, project: Path):
    """Stand-in for ``sam build`` + ``sam package``: records the call and returns
    the project's own template as the packaged one."""

    def run(self, **kwargs):
        calls.append(kwargs["artifact_bucket"])
        return project / "template.yaml"

    return run


class TestEnsureArtifactsBucket:
    @pytest.mark.parametrize("make_public", [False, True])
    def test_every_request_to_a_new_bucket_after_creation_carries_the_owner(
        self, aws_credentials, recorded, make_public
    ):
        with mock_aws():
            assert ensure_artifacts_bucket(region=REGION, make_public=make_public) == (
                BUCKET
            )
        requests = _to_bucket(recorded)
        ops = [name for name, _ in requests]
        assert ops[0] == "HeadBucket" and "CreateBucket" in ops
        assert {"PutBucketPolicy", "PutPublicAccessBlock"} <= set(ops), ops
        for name, params in requests:
            if name == "CreateBucket":  # takes no ExpectedBucketOwner
                assert "ExpectedBucketOwner" not in params
            else:
                assert params.get("ExpectedBucketOwner") == ACCOUNT, (name, params)

    def test_an_owned_existing_bucket_is_reused_with_the_owner_on_each_request(
        self, aws_credentials, recorded
    ):
        with mock_aws():
            boto3.client("s3", region_name=REGION).create_bucket(Bucket=BUCKET)
            recorded.clear()
            assert ensure_artifacts_bucket(region=REGION) == BUCKET
        requests = _to_bucket(recorded)
        assert "CreateBucket" not in [name for name, _ in requests]
        assert requests, "no request reached the bucket"
        for name, params in requests:
            assert params.get("ExpectedBucketOwner") == ACCOUNT, (name, params)

    def test_a_bucket_owned_by_another_account_is_refused_by_name(
        self, aws_credentials, monkeypatch
    ):
        client = boto3.client("s3", region_name=REGION)
        stubber = Stubber(client)
        _forbidden_head(stubber)
        _stub_s3(monkeypatch, client)
        # The Stubber has nothing else queued, so a create_bucket (under this or
        # any other name) or a policy write would raise rather than pass.
        with mock_aws(), stubber:
            with pytest.raises(BucketNotOwnedError) as exc:
                ensure_artifacts_bucket(region=REGION)
            stubber.assert_no_pending_responses()
        assert BUCKET in str(exc.value)
        assert f"not owned by this account ({ACCOUNT})" in str(exc.value)

    def test_the_cli_stops_with_the_refusal(self, aws_credentials, monkeypatch):
        def refuse(**_kwargs):
            raise BucketNotOwnedError(BUCKET, ACCOUNT)

        monkeypatch.setattr("idp_feature_sdk.pack.ensure_artifacts_bucket", refuse)
        with pytest.raises(SystemExit) as exit_info:
            cli_mod._resolve_bucket(None, REGION)
        assert exit_info.value.code == 1


class TestFeaturePublisher:
    def test_publishing_to_the_default_bucket_carries_the_owner_throughout(
        self, aws_credentials, recorded, demo_feature_project, monkeypatch
    ):
        sam_calls: list[str] = []
        monkeypatch.setattr(
            _FP, "_sam_build_and_package", _fake_sam(sam_calls, demo_feature_project)
        )
        # The anonymous read check sends no credentials and so no owner; moto
        # does not evaluate bucket policies for it anyway.
        monkeypatch.setattr(_FP, "_verify_anonymous_read", lambda self, *a: None)
        with mock_aws():
            boto3.client("s3", region_name=REGION).create_bucket(Bucket=BUCKET)
            recorded.clear()
            FeaturePublisher(demo_feature_project).publish(
                feature_bucket=BUCKET, region=REGION, make_public=True
            )
        requests = _to_bucket(recorded)
        ops = [name for name, _ in requests]
        # Owner confirmed before sam package, which cannot take the parameter.
        assert ops[0] == "HeadBucket", ops
        assert sam_calls == [BUCKET]
        # --public is a bucket-policy grant on the prefix, never an object ACL.
        assert {"PutObject", "PutBucketPolicy"} <= set(ops), ops
        assert "PutObjectAcl" not in ops, ops
        for name, params in requests:
            assert params.get("ExpectedBucketOwner") == ACCOUNT, (name, params)

    def test_a_default_bucket_not_owned_stops_before_sam_package(
        self, aws_credentials, demo_feature_project, monkeypatch
    ):
        sam_calls: list[str] = []
        monkeypatch.setattr(
            _FP, "_sam_build_and_package", _fake_sam(sam_calls, demo_feature_project)
        )
        client = boto3.client("s3", region_name=REGION)
        stubber = Stubber(client)
        _forbidden_head(stubber)
        with mock_aws(), stubber:
            with pytest.raises(BucketNotOwnedError, match="not owned by this account"):
                FeaturePublisher(demo_feature_project, s3_client=client).publish(
                    feature_bucket=BUCKET, region=REGION
                )
            stubber.assert_no_pending_responses()
        assert sam_calls == []

    def test_a_named_bucket_is_used_as_before(
        self,
        aws_credentials,
        recorded,
        demo_feature_project,
        monkeypatch,
        feature_bucket,
    ):
        """No ownership rule and no STS call for a bucket the operator named
        (``feature_bucket`` is ``test-feature-bucket``). Its one extra request
        is the HeadBucket that creates it when missing (#2885), and that carries
        no owner either."""
        monkeypatch.setattr(
            _FP, "_sam_build_and_package", _fake_sam([], demo_feature_project)
        )
        real_client = boto3.client
        monkeypatch.setattr(
            boto3,
            "client",
            lambda service, *a, **k: (
                pytest.fail("STS was called for a named bucket")
                if service == "sts"
                else real_client(service, *a, **k)
            ),
        )
        recorded.clear()
        FeaturePublisher(demo_feature_project).publish(
            feature_bucket=feature_bucket, region=REGION
        )
        requests = _to_bucket(recorded, feature_bucket)
        assert requests
        ops = [name for name, _ in requests]
        assert ops[0] == "HeadBucket" and ops.count("HeadBucket") == 1, ops
        assert "CreateBucket" not in ops and "PutBucketPolicy" not in ops, ops
        for _name, params in requests:
            assert "ExpectedBucketOwner" not in params


def test_publish_pack_writes_its_wrapper_with_the_owner(
    aws_credentials, recorded, demo_feature_project, monkeypatch
):
    from test_pack import _make_pack

    _make_pack(demo_feature_project)
    monkeypatch.setattr(
        _FP, "_sam_build_and_package", _fake_sam([], demo_feature_project)
    )
    with mock_aws():
        boto3.client("s3", region_name=REGION).create_bucket(Bucket=BUCKET)
        recorded.clear()
        PackPublisher(demo_feature_project).publish(
            artifacts_bucket=BUCKET,
            artifacts_prefix="",
            host_template_url=_HOST_URL,
            region=REGION,
        )
    requests = _to_bucket(recorded)
    wrapper = [
        params
        for name, params in requests
        if name == "PutObject" and params["Key"].endswith("/deploy.yaml")
    ]
    assert len(wrapper) == 1
    for name, params in requests:
        assert params.get("ExpectedBucketOwner") == ACCOUNT, (name, params)


class TestPublishEndpointPointer:
    def _invoke(self, monkeypatch, regions=REGION):
        monkeypatch.setattr(
            cli_mod,
            "resolve_stack_output",
            lambda _cfn, _stack, name: (
                "https://abc.execute-api.us-east-1.amazonaws.com/prod"
                if name == "ActivationEndpoint"
                else ""
            ),
        )
        return CliRunner().invoke(
            cli_mod.main,
            [
                "seller-service",
                "publish-endpoint",
                "--feature-id",
                "demo-feature",
                "--bucket-basename",
                f"idp-accelerator-artifacts-{ACCOUNT}",
                "--artifact-regions",
                regions,
            ],
        )

    def test_the_pointer_write_to_the_default_bucket_carries_the_owner(
        self, aws_credentials, recorded, monkeypatch
    ):
        with mock_aws():
            boto3.client("s3", region_name=REGION).create_bucket(Bucket=BUCKET)
            recorded.clear()
            result = self._invoke(monkeypatch)
        assert result.exit_code == 0, result.output
        requests = _to_bucket(recorded)
        # The public-read grant is a bucket-policy statement written before the
        # pointer (#3059), and every one of those requests carries the owner too.
        assert [name for name, _ in requests] == [
            "HeadBucket",
            "GetPublicAccessBlock",
            "GetBucketPolicy",
            "PutBucketPolicy",
            "PutObject",
        ]
        for name, params in requests:
            assert params.get("ExpectedBucketOwner") == ACCOUNT, (name, params)

    def test_the_caller_account_is_looked_up_once_for_all_regions(
        self, aws_credentials, monkeypatch
    ):
        sts_calls = []
        real_client = boto3.client

        def counting_client(service, *a, **k):
            if service == "sts":
                sts_calls.append(k.get("region_name"))
            return real_client(service, *a, **k)

        regions = ["us-east-1", "us-west-2"]
        with mock_aws():
            for region in regions:
                kwargs = (
                    {}
                    if region == "us-east-1"
                    else {"CreateBucketConfiguration": {"LocationConstraint": region}}
                )
                real_client("s3", region_name=region).create_bucket(
                    Bucket=f"idp-accelerator-artifacts-{ACCOUNT}-{region}", **kwargs
                )
            monkeypatch.setattr(boto3, "client", counting_client)
            result = self._invoke(monkeypatch, regions=",".join(regions))
        assert result.exit_code == 0, result.output
        assert len(sts_calls) == 1, sts_calls

    def test_a_default_bucket_not_owned_is_not_written(
        self, aws_credentials, monkeypatch
    ):
        client = boto3.client("s3", region_name=REGION)
        stubber = Stubber(client)
        _forbidden_head(stubber)
        _stub_s3(monkeypatch, client)
        with mock_aws(), stubber:
            result = self._invoke(monkeypatch)
            stubber.assert_no_pending_responses()
        assert result.exit_code != 0
        assert BUCKET in result.output and "not owned by this account" in result.output


class TestHelpers:
    def test_any_other_error_is_raised_unchanged(self, aws_credentials):
        from botocore.exceptions import ClientError

        from idp_feature_sdk.s3_owner import confirm_bucket_owner

        client = boto3.client("s3", region_name=REGION)
        stubber = Stubber(client)
        stubber.add_client_error(
            "head_bucket",
            service_error_code="404",
            http_status_code=404,
            expected_params={"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT},
        )
        with stubber, pytest.raises(ClientError) as exc:
            confirm_bucket_owner(client, BUCKET, ACCOUNT)
        assert not isinstance(exc.value, BucketNotOwnedError)

    def test_a_client_without_an_event_system_is_left_alone(self):
        from idp_feature_sdk.s3_owner import bind_expected_bucket_owner

        bind_expected_bucket_owner(object(), BUCKET, ACCOUNT)

    def test_another_accounts_default_name_has_no_rule(self):
        from idp_feature_sdk.s3_owner import default_bucket_owner

        other = f"idp-accelerator-artifacts-210987654321-{REGION}"
        assert default_bucket_owner(other, REGION, account_id=ACCOUNT) is None
        assert default_bucket_owner("my-bucket", REGION) is None
