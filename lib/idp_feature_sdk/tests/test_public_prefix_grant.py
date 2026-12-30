# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``--public`` is a bucket-policy grant on one published prefix (#2980).

`idp-feature-cli publish --public` used to tag each object ``public-read``. A
bucket the publish creates has S3's default Object Ownership
(``BucketOwnerEnforced``) and Block Public Access on, so every such upload was
refused; an existing named bucket was used as it is, so the flag either failed
the same way or rested on ACLs. The grant is now one policy statement per
extension prefix, Block Public Access is set up only on a bucket the publish
created, and an existing bucket that blocks public policies is refused before
anything is uploaded.
"""

from __future__ import annotations

import json
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from idp_feature_sdk.pack import (
    apply_public_artifacts_policy,
    ensure_artifacts_bucket,
    grant_public_read_on_objects,
    grant_public_read_on_prefix,
    public_read_sid,
)
from idp_feature_sdk.publisher import FeaturePublisher

REGION = "us-east-1"
BUCKET = "named-artifacts-us-east-1"
PREFIX = "extensions/demo-feature"


def _pab(s3, bucket: str) -> dict:
    return s3.get_public_access_block(Bucket=bucket)["PublicAccessBlockConfiguration"]


def _statements(s3, bucket: str) -> list:
    return json.loads(s3.get_bucket_policy(Bucket=bucket)["Policy"])["Statement"]


@pytest.fixture
def s3(aws_credentials):
    with mock_aws():
        yield boto3.client("s3", region_name=REGION)


# --- ensure_artifacts_bucket on a named bucket -------------------------------


def test_a_named_bucket_created_for_public_allows_a_policy_and_grants_nothing(s3):
    """The created bucket can take the publish's prefix grant, keeps object ACLs
    blocked, and gets no public statement from this call."""
    ensure_artifacts_bucket(
        region=REGION, bucket=BUCKET, make_public=True, s3_client=s3
    )
    assert _pab(s3, BUCKET) == {
        "BlockPublicAcls": True,
        "IgnorePublicAcls": True,
        "BlockPublicPolicy": False,
        "RestrictPublicBuckets": False,
    }
    sids = [st.get("Sid") for st in _statements(s3, BUCKET)]
    assert sids == ["EnforceSSLOnly"]


def test_a_named_bucket_created_private_blocks_everything(s3):
    ensure_artifacts_bucket(region=REGION, bucket=BUCKET, s3_client=s3)
    assert all(_pab(s3, BUCKET).values())


def test_an_existing_named_bucket_is_never_changed_by_public(s3):
    s3.create_bucket(Bucket=BUCKET)
    blocked = {
        "BlockPublicAcls": True,
        "IgnorePublicAcls": True,
        "BlockPublicPolicy": True,
        "RestrictPublicBuckets": True,
    }
    s3.put_public_access_block(Bucket=BUCKET, PublicAccessBlockConfiguration=blocked)
    ensure_artifacts_bucket(
        region=REGION, bucket=BUCKET, make_public=True, s3_client=s3
    )
    assert _pab(s3, BUCKET) == blocked
    with pytest.raises(Exception, match="NoSuchBucketPolicy"):
        s3.get_bucket_policy(Bucket=BUCKET)


# --- grant_public_read_on_prefix ----------------------------------------------


def test_the_grant_names_the_prefix_and_nothing_wider(s3):
    s3.create_bucket(Bucket=BUCKET)
    grant_public_read_on_prefix(s3, BUCKET, f"/{PREFIX}/")
    (statement,) = _statements(s3, BUCKET)
    assert statement == {
        "Sid": public_read_sid(PREFIX),
        "Effect": "Allow",
        "Principal": "*",
        "Action": "s3:GetObject",
        "Resource": f"arn:aws:s3:::{BUCKET}/{PREFIX}/*",
    }


# --- grant_public_read_on_object (the activation pointer, #3059) -------------


POINTER = f"{PREFIX}/activation.json"


def test_an_object_grant_names_that_object_only(s3):
    s3.create_bucket(Bucket=BUCKET)
    grant_public_read_on_objects(s3, BUCKET, [f"/{POINTER}"])
    grant_public_read_on_objects(s3, BUCKET, [POINTER])
    (statement,) = _statements(s3, BUCKET)
    assert statement == {
        "Sid": public_read_sid(POINTER),
        "Effect": "Allow",
        "Principal": "*",
        "Action": "s3:GetObject",
        "Resource": f"arn:aws:s3:::{BUCKET}/{POINTER}",
    }


def test_an_object_grant_sits_beside_the_prefix_grant(s3):
    s3.create_bucket(Bucket=BUCKET)
    grant_public_read_on_prefix(s3, BUCKET, PREFIX)
    grant_public_read_on_objects(s3, BUCKET, [POINTER])
    sids = sorted(st["Sid"] for st in _statements(s3, BUCKET))
    assert sids == sorted([public_read_sid(PREFIX), public_read_sid(POINTER)])


def test_several_objects_are_granted_in_one_policy_update(s3, monkeypatch):
    """A policy read right after a write may not show it yet, so the pointers of
    several features are granted in one read-modify-write, never one per key."""
    s3.create_bucket(Bucket=BUCKET)
    other = "extensions/other-feature/activation.json"
    puts = []
    real_put = s3.put_bucket_policy

    def _put(**kwargs):
        puts.append(kwargs)
        return real_put(**kwargs)

    monkeypatch.setattr(s3, "put_bucket_policy", _put)
    grant_public_read_on_objects(s3, BUCKET, [POINTER, other, POINTER])
    assert len(puts) == 1
    resources = sorted(st["Resource"] for st in _statements(s3, BUCKET))
    assert resources == sorted(f"arn:aws:s3:::{BUCKET}/{k}" for k in (POINTER, other))


def test_no_objects_is_refused(s3):
    s3.create_bucket(Bucket=BUCKET)
    with pytest.raises(ValueError):
        grant_public_read_on_objects(s3, BUCKET, [])


@pytest.mark.parametrize("key", ["", "/", f"{PREFIX}/", f"{PREFIX}/*", "a?b"])
def test_an_object_grant_refuses_anything_but_one_object(s3, key):
    s3.create_bucket(Bucket=BUCKET)
    with pytest.raises(ValueError):
        grant_public_read_on_objects(s3, BUCKET, [key])


def test_an_object_grant_on_a_bucket_blocking_public_policies_is_refused(s3):
    s3.create_bucket(Bucket=BUCKET)
    s3.put_public_access_block(
        Bucket=BUCKET,
        PublicAccessBlockConfiguration={
            "BlockPublicAcls": True,
            "IgnorePublicAcls": True,
            "BlockPublicPolicy": True,
            "RestrictPublicBuckets": False,
        },
    )
    with pytest.raises(RuntimeError, match="publish-endpoint cannot make") as exc:
        grant_public_read_on_objects(s3, BUCKET, [POINTER])
    assert "--private" in str(exc.value)
    with pytest.raises(s3.exceptions.ClientError):
        s3.get_bucket_policy(Bucket=BUCKET)


def test_a_republish_replaces_its_own_statement_and_keeps_the_rest(s3):
    s3.create_bucket(Bucket=BUCKET)
    own = {
        "Sid": "OperatorStatement",
        "Effect": "Deny",
        "Principal": "*",
        "Action": "s3:DeleteObject",
        "Resource": f"arn:aws:s3:::{BUCKET}/*",
    }
    s3.put_bucket_policy(
        Bucket=BUCKET,
        Policy=json.dumps({"Version": "2012-10-17", "Statement": [own]}),
    )
    grant_public_read_on_prefix(s3, BUCKET, PREFIX)
    grant_public_read_on_prefix(s3, BUCKET, PREFIX)
    grant_public_read_on_prefix(s3, BUCKET, "extensions/other-feature")
    statements = _statements(s3, BUCKET)
    assert statements[0] == own
    sids = [st["Sid"] for st in statements]
    assert sids.count(public_read_sid(PREFIX)) == 1
    assert public_read_sid("extensions/other-feature") in sids
    assert len(statements) == 3


def test_a_bucket_that_blocks_public_policies_is_refused_and_left_alone(s3):
    s3.create_bucket(Bucket=BUCKET)
    s3.put_public_access_block(
        Bucket=BUCKET,
        PublicAccessBlockConfiguration={
            "BlockPublicAcls": True,
            "IgnorePublicAcls": True,
            "BlockPublicPolicy": True,
            "RestrictPublicBuckets": False,
        },
    )
    with pytest.raises(RuntimeError, match="BlockPublicPolicy") as caught:
        grant_public_read_on_prefix(s3, BUCKET, PREFIX)
    assert "Nothing was uploaded" in str(caught.value)
    assert (
        "RestrictPublicBuckets"
        not in str(caught.value).split("has ")[1].split(" on")[0]
    )
    assert _pab(s3, BUCKET)["BlockPublicPolicy"] is True
    with pytest.raises(Exception, match="NoSuchBucketPolicy"):
        s3.get_bucket_policy(Bucket=BUCKET)


@pytest.mark.parametrize("prefix", ["", "/", "extensions/*", "a?b"])
def test_a_bucket_wide_or_wildcard_grant_is_refused(s3, prefix):
    s3.create_bucket(Bucket=BUCKET)
    with pytest.raises(ValueError):
        grant_public_read_on_prefix(s3, BUCKET, prefix)


# --- the default bucket's host/* statement -------------------------------------


def test_an_existing_broad_default_statement_is_kept_as_it_is(s3):
    """Narrowing a grant an earlier release wrote would withdraw read access from
    artifacts already published under it."""
    s3.create_bucket(Bucket=BUCKET)
    earlier = {
        "Sid": "PackPublicArtifactsRead",
        "Effect": "Allow",
        "Principal": "*",
        "Action": "s3:GetObject",
        "Resource": [
            f"arn:aws:s3:::{BUCKET}/extensions/*",
            f"arn:aws:s3:::{BUCKET}/host/*",
        ],
    }
    s3.put_bucket_policy(
        Bucket=BUCKET,
        Policy=json.dumps({"Version": "2012-10-17", "Statement": [earlier]}),
    )
    apply_public_artifacts_policy(s3, BUCKET)
    assert _statements(s3, BUCKET) == [earlier]


# --- through publish() ---------------------------------------------------------


def test_publish_to_a_bucket_that_blocks_public_policies_uploads_nothing(
    demo_feature_project: Path, aws_credentials, monkeypatch
):
    monkeypatch.setattr(
        FeaturePublisher,
        "_sam_build_and_package",
        lambda self, **_kw: pytest.fail("sam package ran after a refusal"),
    )
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET)
        s3.put_public_access_block(
            Bucket=BUCKET,
            PublicAccessBlockConfiguration={
                "BlockPublicAcls": True,
                "IgnorePublicAcls": True,
                "BlockPublicPolicy": True,
                "RestrictPublicBuckets": True,
            },
        )
        with pytest.raises(RuntimeError, match="does not change Block Public Access"):
            FeaturePublisher(demo_feature_project, s3_client=s3).publish(
                feature_bucket=BUCKET, region=REGION, make_public=True
            )
        assert s3.list_objects_v2(Bucket=BUCKET).get("KeyCount", 0) == 0


def test_publish_to_a_new_named_bucket_with_public_succeeds_without_acls(
    demo_feature_project: Path, aws_credentials, monkeypatch, public_read, public_acl
):
    """The case that failed: a --bucket-basename bucket the publish creates."""
    monkeypatch.setattr(
        FeaturePublisher,
        "_sam_build_and_package",
        lambda self, **_kw: self.project_dir / "template.yaml",
    )
    monkeypatch.setattr(
        FeaturePublisher, "_verify_anonymous_read", lambda self, *a: None
    )
    # moto reads every request to its endpoint as aws:SecureTransport false, so
    # the EnforceSSLOnly deny would refuse the uploads; it has its own tests.
    monkeypatch.setattr(
        "idp_feature_sdk.pack.apply_enforce_ssl_only", lambda *a, **k: True
    )
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        FeaturePublisher(demo_feature_project, s3_client=s3).publish(
            feature_bucket=BUCKET, region=REGION, make_public=True
        )
        key = f"{PREFIX}/template.yaml"
        assert public_read(s3, BUCKET, key)
        assert not public_acl(s3, BUCKET, key)
        assert not public_read(s3, BUCKET, "extensions/another/template.yaml")


# --- the host accelerator (deploy-pack --from-code) -----------------------------


class _AnonOK:
    def __init__(self):
        self.heads = []

    def head_object(self, **kw):
        self.heads.append(kw)
        return {}


@pytest.mark.parametrize("prefix", ["host", "custom/hosted"])
def test_a_public_host_publish_grants_its_own_prefix_on_a_named_bucket(
    tmp_path, aws_credentials, monkeypatch, public_read, prefix
):
    """The default bucket's host/* statement covers neither a named bucket nor
    another --host-artifacts-prefix, so the host publish grants its own prefix
    and checks idp-main.yaml without credentials (review of #2980)."""
    from idp_feature_sdk.pack import publish_host_accelerator

    (tmp_path / "publish.py").write_text("# host\n", encoding="utf-8")
    monkeypatch.setattr(
        "idp_feature_sdk.pack.subprocess.run", lambda cmd, cwd=None, check=None: None
    )
    anon = _AnonOK()
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        ensure_artifacts_bucket(
            region=REGION, bucket=BUCKET, make_public=True, s3_client=s3
        )
        publish_host_accelerator(
            source_dir=tmp_path,
            artifacts_bucket=BUCKET,
            artifacts_prefix=prefix,
            region=REGION,
            make_public=True,
            s3_client=s3,
            anonymous_s3_client=anon,
        )
        assert public_read(s3, BUCKET, f"{prefix}/idp-main.yaml")
        assert public_read(s3, BUCKET, f"{prefix}/0.7.1/nested.yaml")
        assert not public_read(s3, BUCKET, "extensions/x/template.yaml")
    assert anon.heads == [{"Bucket": BUCKET, "Key": f"{prefix}/idp-main.yaml"}]


def test_a_private_host_publish_grants_nothing(tmp_path, aws_credentials, monkeypatch):
    from idp_feature_sdk.pack import publish_host_accelerator

    (tmp_path / "publish.py").write_text("# host\n", encoding="utf-8")
    monkeypatch.setattr(
        "idp_feature_sdk.pack.subprocess.run", lambda cmd, cwd=None, check=None: None
    )
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET)
        publish_host_accelerator(
            source_dir=tmp_path,
            artifacts_bucket=BUCKET,
            artifacts_prefix="host",
            region=REGION,
            s3_client=s3,
            anonymous_s3_client=pytest.fail,
        )
        with pytest.raises(Exception, match="NoSuchBucketPolicy"):
            s3.get_bucket_policy(Bucket=BUCKET)


def test_a_public_host_publish_that_is_not_readable_fails(
    tmp_path, aws_credentials, monkeypatch
):
    from idp_feature_sdk.pack import publish_host_accelerator

    (tmp_path / "publish.py").write_text("# host\n", encoding="utf-8")
    monkeypatch.setattr(
        "idp_feature_sdk.pack.subprocess.run", lambda cmd, cwd=None, check=None: None
    )

    class _Denied:
        heads = 0

        def head_object(self, **_kw):
            _Denied.heads += 1
            raise RuntimeError("403 Forbidden")

    slept = []
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        ensure_artifacts_bucket(
            region=REGION, bucket=BUCKET, make_public=True, s3_client=s3
        )
        with pytest.raises(RuntimeError, match="not readable without credentials"):
            publish_host_accelerator(
                source_dir=tmp_path,
                artifacts_bucket=BUCKET,
                artifacts_prefix="host",
                region=REGION,
                make_public=True,
                s3_client=s3,
                anonymous_s3_client=_Denied(),
                sleep=slept.append,
            )
    # Read again for the policy to take effect before the refusal counts.
    assert _Denied.heads > 1 and len(slept) == _Denied.heads - 1


def test_a_grant_that_takes_a_moment_to_apply_is_not_a_failure(
    tmp_path, aws_credentials, monkeypatch
):
    from idp_feature_sdk.pack import publish_host_accelerator

    (tmp_path / "publish.py").write_text("# host\n", encoding="utf-8")
    monkeypatch.setattr(
        "idp_feature_sdk.pack.subprocess.run", lambda cmd, cwd=None, check=None: None
    )

    class _SlowPolicy:
        heads = 0

        def head_object(self, **_kw):
            _SlowPolicy.heads += 1
            if _SlowPolicy.heads < 3:
                raise RuntimeError("403 Forbidden")
            return {}

    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        ensure_artifacts_bucket(
            region=REGION, bucket=BUCKET, make_public=True, s3_client=s3
        )
        url = publish_host_accelerator(
            source_dir=tmp_path,
            artifacts_bucket=BUCKET,
            artifacts_prefix="host",
            region=REGION,
            make_public=True,
            s3_client=s3,
            anonymous_s3_client=_SlowPolicy(),
            sleep=lambda _s: None,
        )
    assert url.endswith("/host/idp-main.yaml")
    assert _SlowPolicy.heads == 3


def test_a_refused_host_grant_says_the_artifacts_are_already_uploaded(
    tmp_path, aws_credentials, monkeypatch
):
    """`idp-cli publish` has written the host accelerator before the grant, so a
    refusal must not claim that nothing was uploaded."""
    from idp_feature_sdk.pack import publish_host_accelerator

    (tmp_path / "publish.py").write_text("# host\n", encoding="utf-8")
    monkeypatch.setattr(
        "idp_feature_sdk.pack.subprocess.run", lambda cmd, cwd=None, check=None: None
    )
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET)
        s3.put_public_access_block(
            Bucket=BUCKET,
            PublicAccessBlockConfiguration={
                "BlockPublicAcls": True,
                "IgnorePublicAcls": True,
                "BlockPublicPolicy": True,
                "RestrictPublicBuckets": True,
            },
        )
        with pytest.raises(RuntimeError) as caught:
            publish_host_accelerator(
                source_dir=tmp_path,
                artifacts_bucket=BUCKET,
                artifacts_prefix="host",
                region=REGION,
                make_public=True,
                s3_client=s3,
                anonymous_s3_client=_AnonOK(),
            )
    assert "uploaded but not public" in str(caught.value)
    assert "Nothing was uploaded" not in str(caught.value)
    # A new --bucket-basename would be created by `idp-cli publish` with Block
    # Public Access on, so it is not offered as the way out here.
    assert "new --bucket-basename" not in str(caught.value)
    assert "default artifacts bucket" in str(caught.value)
