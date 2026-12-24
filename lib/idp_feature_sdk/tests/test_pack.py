"""Tests for PackPublisher against a moto-mocked S3.

A pack publishes its feature artifacts by DELEGATING to FeaturePublisher, so
it inherits the exact same `extensions/<id>/` version-free layout and the same
five baked publish-time tokens. publish-pack then bakes the publish bucket +
version-free prefix + version into the wrapper's parameter defaults; the
feature stack reads artifacts IN PLACE (no seller bucket, no pre-stage copy).

These assert that contract: layout parity with `publish`, tokens fully baked,
and the wrapper's FeatureBucket/Prefix/Version defaults point at the published
artifacts.
"""

from __future__ import annotations

from pathlib import Path
from textwrap import dedent

import boto3

from idp_feature_sdk.pack import PackPublisher
from idp_feature_sdk.publisher import FeaturePublisher

# NOTE: these drive a real `sam build`/`sam package`; the shared conftest
# autouse fixture skips them when the SAM CLI is absent (e.g. the offline CI
# fast gate) and lets them run where SAM is installed.

_FEATURE_ID = "demo-feature"
_VERSION = "1.2.3"
_BASE = f"extensions/{_FEATURE_ID}"  # default prefix="" → bare extensions/<id>
_HOST_URL = "https://example.s3.us-east-1.amazonaws.com/host/idp-main.yaml"


def _keys(bucket: str) -> set[str]:
    s3 = boto3.client("s3", region_name="us-east-1")
    return {o["Key"] for o in s3.list_objects_v2(Bucket=bucket).get("Contents", [])}


def _acl_is_public(s3, bucket: str, key: str) -> bool:
    grants = s3.get_object_acl(Bucket=bucket, Key=key)["Grants"]
    return any(
        g.get("Grantee", {}).get("URI", "").endswith("AllUsers")
        and g.get("Permission") == "READ"
        for g in grants
    )


def _make_pack(project: Path) -> None:
    """Turn the shared demo feature project into a pack: add a `pack:` section
    pointing at a wrapper deploy.yaml that declares the three baked params."""
    feature_yaml = (project / "feature.yaml").read_text(encoding="utf-8")
    feature_yaml += dedent("""
        pack:
          wrapperTemplatePath: deploy.yaml
          wrapperParameters:
            hostTemplateUrlParam: IdpAcceleratorTemplateUrl
            featureBucketParam: FeatureBucket
            prefixParam: FeatureArtifactPrefix
            versionParam: FeatureVersion
    """)
    (project / "feature.yaml").write_text(feature_yaml, encoding="utf-8")

    # Minimal wrapper: the three params have NO existing Default (publisher
    # inserts one) and IdpAcceleratorTemplateUrl gets its default baked too.
    (project / "deploy.yaml").write_text(
        dedent("""
            AWSTemplateFormatVersion: '2010-09-09'
            Description: demo pack wrapper v<FEATURE_VERSION_TOKEN>
            Parameters:
              IdpAcceleratorTemplateUrl:
                Type: String
              FeatureBucket:
                Type: String
              FeatureArtifactPrefix:
                Type: String
              FeatureVersion:
                Type: String
              AdminEmail:
                Type: String
            Resources:
              Dummy:
                Type: AWS::SNS::Topic
        """).strip()
        + "\n",
        encoding="utf-8",
    )


def test_pack_uses_feature_layout_and_bakes_tokens(
    demo_feature_project: Path, feature_bucket: str
) -> None:
    _make_pack(demo_feature_project)

    result = PackPublisher(demo_feature_project).publish(
        artifacts_bucket=feature_bucket,
        artifacts_prefix="",
        host_template_url=_HOST_URL,
        region="us-east-1",
    )

    assert result.feature_id == _FEATURE_ID
    assert result.version == _VERSION

    keys = _keys(feature_bucket)
    # SAME version-free layout as `publish` — NOT the old packs/<id>/v<ver>/.
    assert f"{_BASE}/template.yaml" in keys
    assert f"{_BASE}/latest.json" in keys
    assert f"{_BASE}/{_VERSION}/ui-bundle.js" in keys
    assert f"{_BASE}/{_VERSION}/manifest.json" in keys
    assert not any(k.startswith("packs/") for k in keys)
    assert not any("/v1.2.3/" in k for k in keys)
    # The baked wrapper lands at the version-free base.
    assert f"{_BASE}/deploy.yaml" in keys


def test_pack_feature_template_has_all_tokens_baked(
    demo_feature_project: Path, feature_bucket: str
) -> None:
    """Delegating to FeaturePublisher bakes ALL five tokens (the old pack
    publisher only baked VERSION, leaving ARTIFACT_PREFIX literal — issue A)."""
    _make_pack(demo_feature_project)
    PackPublisher(demo_feature_project).publish(
        artifacts_bucket=feature_bucket,
        artifacts_prefix="",
        host_template_url=_HOST_URL,
        region="us-east-1",
    )
    s3 = boto3.client("s3", region_name="us-east-1")
    tmpl = (
        s3.get_object(Bucket=feature_bucket, Key=f"{_BASE}/template.yaml")["Body"]
        .read()
        .decode()
    )
    for token in (
        "<FEATURE_VERSION_TOKEN>",
        "<FEATURE_ARTIFACT_PREFIX_TOKEN>",
        "<FEATURE_BUCKET_TOKEN>",
        "<FEATURE_PRODUCT_CODE_TOKEN>",
        "<FEATURE_LISTING_URL_TOKEN>",
        "<FEATURE_LICENSE_MODE_TOKEN>",
    ):
        assert token not in tmpl, f"{token} was left unbaked"
    # The manifest omits marketplace.licenseMode, so the token bakes to the
    # extension-side default: enforce nothing. An extension that says nothing is
    # not claiming to enforce anything, and the host must not infer that it does.
    assert "LicenseMode: none" in tmpl or "LicenseMode: 'none'" in tmpl
    assert f"ArtifactPrefix: {_BASE}" in tmpl or f"ArtifactPrefix: '{_BASE}'" in tmpl


def test_wrapper_defaults_point_at_published_artifacts(
    demo_feature_project: Path, feature_bucket: str
) -> None:
    """The wrapper's FeatureBucket/Prefix/Version defaults are baked so the
    feature stack reads artifacts in place — no seller bucket, no pre-stager."""
    _make_pack(demo_feature_project)
    PackPublisher(demo_feature_project).publish(
        artifacts_bucket=feature_bucket,
        artifacts_prefix="",
        host_template_url=_HOST_URL,
        region="us-east-1",
    )
    s3 = boto3.client("s3", region_name="us-east-1")
    wrapper = (
        s3.get_object(Bucket=feature_bucket, Key=f"{_BASE}/deploy.yaml")["Body"]
        .read()
        .decode()
    )
    assert f"Default: '{feature_bucket}'" in wrapper
    assert f"Default: '{_BASE}'" in wrapper
    assert f"Default: '{_VERSION}'" in wrapper
    assert f"Default: '{_HOST_URL}'" in wrapper


def test_explicit_prefix_propagates_to_layout_and_wrapper(
    demo_feature_project: Path, feature_bucket: str
) -> None:
    _make_pack(demo_feature_project)
    result = PackPublisher(demo_feature_project).publish(
        artifacts_bucket=feature_bucket,
        artifacts_prefix="mkt",
        host_template_url=_HOST_URL,
        region="us-east-1",
    )
    prefixed_base = f"mkt/extensions/{_FEATURE_ID}"
    assert result.artifact_prefix == prefixed_base
    keys = _keys(feature_bucket)
    assert f"{prefixed_base}/template.yaml" in keys
    assert f"{prefixed_base}/deploy.yaml" in keys

    s3 = boto3.client("s3", region_name="us-east-1")
    wrapper = (
        s3.get_object(Bucket=feature_bucket, Key=f"{prefixed_base}/deploy.yaml")["Body"]
        .read()
        .decode()
    )
    assert f"Default: '{prefixed_base}'" in wrapper


def test_public_makes_wrapper_and_feature_artifacts_readable(
    demo_feature_project: Path,
    feature_bucket: str,
    monkeypatch,
    public_read,
    public_acl,
) -> None:
    """--public must make the WRAPPER and the feature artifacts readable without
    credentials, through the bucket policy's grant on the extension's prefix and
    with no object ACL, which buckets with S3's default Object Ownership refuse
    (#2980). Regression guard, too, for the wrapper being left unreadable while
    the feature artifacts were public, so Quick-Create deploys 403'd."""
    _make_pack(demo_feature_project)

    # Both anonymous checks need a real unsigned request, which moto does not
    # evaluate against bucket policies; the policy is asserted directly.
    monkeypatch.setattr(
        PackPublisher, "_assert_publicly_readable", lambda self, url: None
    )
    monkeypatch.setattr(
        FeaturePublisher, "_verify_anonymous_read", lambda self, *a: None
    )

    PackPublisher(demo_feature_project).publish(
        artifacts_bucket=feature_bucket,
        artifacts_prefix="",
        host_template_url=_HOST_URL,
        region="us-east-1",
        make_public=True,
    )

    s3 = boto3.client("s3", region_name="us-east-1")
    for key in (
        f"{_BASE}/deploy.yaml",
        f"{_BASE}/template.yaml",
        f"{_BASE}/{_VERSION}/ui-bundle.js",
    ):
        assert public_read(s3, feature_bucket, key), key
        assert not public_acl(s3, feature_bucket, key), key


def test_wrapper_version_token_is_baked(
    demo_feature_project: Path, feature_bucket: str
) -> None:
    """`<FEATURE_VERSION_TOKEN>` in the wrapper (e.g. in the top-level
    Description, where CloudFormation forbids !Ref/!Sub) is substituted at
    publish time — same baking the feature template gets."""
    _make_pack(demo_feature_project)
    PackPublisher(demo_feature_project).publish(
        artifacts_bucket=feature_bucket,
        artifacts_prefix="",
        host_template_url=_HOST_URL,
        region="us-east-1",
    )
    s3 = boto3.client("s3", region_name="us-east-1")
    wrapper = (
        s3.get_object(Bucket=feature_bucket, Key=f"{_BASE}/deploy.yaml")["Body"]
        .read()
        .decode()
    )
    assert "<FEATURE_VERSION_TOKEN>" not in wrapper
    assert f"demo pack wrapper v{_VERSION}" in wrapper


def test_unknown_wrapper_param_raises(
    demo_feature_project: Path, feature_bucket: str
) -> None:
    """A wrapperParameters name absent from the wrapper template is a clear
    error, not a silent no-op."""
    _make_pack(demo_feature_project)
    # Point versionParam at a param the wrapper doesn't declare.
    fy = (demo_feature_project / "feature.yaml").read_text(encoding="utf-8")
    fy = fy.replace("versionParam: FeatureVersion", "versionParam: NoSuchParam")
    (demo_feature_project / "feature.yaml").write_text(fy, encoding="utf-8")

    try:
        PackPublisher(demo_feature_project).publish(
            artifacts_bucket=feature_bucket,
            artifacts_prefix="",
            host_template_url=_HOST_URL,
            region="us-east-1",
        )
    except ValueError as exc:
        assert "NoSuchParam" in str(exc)
    else:
        raise AssertionError("expected ValueError for unknown wrapper parameter")
