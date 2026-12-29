# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Backfilling the source bundle into a published release (``source_bundle/backfill.py``).

What is pinned, and why each one matters:

* **It reads what customers downloaded.** The image list is the one the release
  template names, checked against the hash in its key, and every blob is fetched by
  digest and checked; a blob that differs from its digest stops the backfill.
* **It writes only new keys under ``source/``.** A dry run writes nothing; an upload
  writes the bundle of the release and of each open-source extension in the catalog,
  each object with the ``public-read`` ACL, and nothing else in the bucket changes. A
  second run writes nothing, and a key holding other bytes stops it before any write.
* **The release is found from ``CHANGELOG.md``** when no bucket is given.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import boto3
import pytest
from moto import mock_aws
from test_source_bundle import (
    FakeFetcher,
    layer,
    metadata,
    npm_tarball,
    sri,
    upstream_files,
    write_layout,
)

from idp_sdk._core.source_bundle import SourceBundleError
from idp_sdk._core.source_bundle import backfill as bf
from idp_sdk.operations.publish import _release_location

pytestmark = pytest.mark.unit

REGION = "us-west-2"
BUCKET = "release-bucket-us-west-2"
PREFIX = "artifacts/genai-idp"
VERSION = "0.7.0"
SITE = "var/task"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def checkout(tmp_path):
    """A repository whose ``v0.7.0`` tag holds the release's UI and extension list."""
    repo = tmp_path / "repo"
    (repo / "src" / "ui").mkdir(parents=True)
    vendored = npm_tarball("xlsx", "Apache-2.0")
    (repo / "src" / "ui" / "vendor").mkdir()
    (repo / "src" / "ui" / "vendor" / "xlsx-0.20.2.tgz").write_bytes(vendored)
    packages = {"": {"name": "ui"}, "node_modules/xlsx": {
        "version": "0.20.2", "resolved": "file:vendor/xlsx-0.20.2.tgz", "integrity": sri(vendored)}}  # fmt: skip
    (repo / "src" / "ui" / "package-lock.json").write_text(
        json.dumps({"packages": packages})
    )
    (repo / "config_library").mkdir()
    (repo / "config_library" / "extensions-oss.yaml").write_text(
        "features:\n  - path: feature-platform/sample-feature\n"
    )
    (repo / "feature-platform" / "sample-feature").mkdir(parents=True)
    (repo / "feature-platform" / "sample-feature" / "feature.yaml").write_text(
        "featureId: docs-by-status\n"
    )
    (repo / "VERSION").write_text(f"{VERSION}\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(
        repo,
        "-c",
        "user.email=t@example.com",
        "-c",
        "user.name=t",
        "commit",
        "-qm",
        "release",
    )
    _git(repo, "tag", f"v{VERSION}")
    return repo


@pytest.fixture
def release(tmp_path, aws_credentials):
    """A release bucket holding a template, its image list, the blobs and a catalog."""
    main = layer(
        {
            f"{SITE}/certifi-1.0.dist-info/METADATA": metadata(
                "certifi", "1.0", "License-Expression: MPL-2.0"
            )
        }
    )
    ext = layer(
        {
            f"{SITE}/certifi-1.0.dist-info/METADATA": metadata(
                "certifi", "1.0", "License-Expression: MPL-2.0"
            )
        }
    )
    layout = write_layout(
        tmp_path / "oci", {"fn-a": [main], "sample-feature/api": [ext]}
    )
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(
            Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION}
        )
        manifest = (layout / "images.json").read_bytes()
        digest = hashlib.sha256(manifest).hexdigest()
        manifest_key = f"{PREFIX}/{VERSION}/images/manifests/sha256-{digest}.json"
        s3.put_object(Bucket=BUCKET, Key=manifest_key, Body=manifest)
        s3.put_object(Bucket=BUCKET, Key=f"{PREFIX}/idp-main_{VERSION}.yaml",
                      Body=f"Resources:\n  B:\n    Properties:\n      ManifestKey: {manifest_key}\n".encode())  # fmt: skip
        for blob in (layout / "blobs" / "sha256").iterdir():
            s3.put_object(
                Bucket=BUCKET,
                Key=f"{PREFIX}/{VERSION}/images/blobs/sha256/{blob.name}",
                Body=blob.read_bytes(),
            )
        catalog = {"features": [
            {"featureId": "docs-by-status", "source": "oss", "latestVersion": "1.0.0",
             "artifactPrefix": f"{PREFIX}/extensions/docs-by-status"},
            {"featureId": "idp-monitor", "source": "marketplace"},
        ]}  # fmt: skip
        s3.put_object(
            Bucket=BUCKET,
            Key=f"{PREFIX}/{VERSION}/config_library/catalog.json",
            Body=json.dumps(catalog).encode(),
        )
        yield s3


def _keys(s3) -> dict:
    listed = s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])
    return {o["Key"]: o["ETag"] for o in listed}


def _run(s3, checkout, tmp_path, *, dry_run, files=None):
    return bf.backfill(
        VERSION, REGION, BUCKET, PREFIX, checkout, tmp_path / "cache",
        dry_run=dry_run, s3=None if dry_run else s3, anon=s3,
        fetcher=FakeFetcher(files or upstream_files()),
    )  # fmt: skip


@pytest.fixture(autouse=True)
def test_index(monkeypatch):
    """The fixtures' sdists live on the test package index."""
    from idp_sdk._core.source_bundle import upstreams

    monkeypatch.setattr(
        upstreams, "DEFAULT_PYTHON_INDEX", "https://pypi.example/simple"
    )


def test_a_dry_run_plans_both_bundles_and_writes_nothing(release, checkout, tmp_path):
    before = _keys(release)
    report = _run(release, checkout, tmp_path, dry_run=True)

    assert _keys(release) == before
    labels = [t.label for t in report.targets]
    assert labels == [
        "release",
        "extension docs-by-status 1.0.0",
    ]  # the Marketplace entry is not ours
    release_target, extension = report.targets
    assert (
        f"{PREFIX}/{VERSION}/source/pypi/certifi-1.0.tar.gz" in release_target.plan_new
    )
    assert (
        f"{PREFIX}/{VERSION}/source/npm/xlsx-0.20.2.tgz" in release_target.plan_new
    )  # read from the tag
    assert (
        f"{PREFIX}/extensions/docs-by-status/1.0.0/source/index.json"
        in extension.plan_new
    )
    assert report.failures == []


def test_an_upload_writes_only_new_public_keys_under_source(
    release, checkout, tmp_path
):
    before = _keys(release)
    _run(release, checkout, tmp_path, dry_run=False)

    after = _keys(release)
    added = set(after) - set(before)
    assert added and all("/source/" in k for k in added)
    assert {k: after[k] for k in before} == before  # nothing that was there changed
    for key in added:
        grants = release.get_object_acl(Bucket=BUCKET, Key=key)["Grants"]
        assert any(
            g["Grantee"].get("URI", "").endswith("/global/AllUsers")
            and g["Permission"] == "READ"
            for g in grants
        ), key
    again = _run(release, checkout, tmp_path, dry_run=False)
    assert all(not t.upload.uploaded_keys for t in again.targets if t.upload)


def test_a_key_with_other_bytes_stops_the_upload_before_any_write(
    release, checkout, tmp_path
):
    release.put_object(
        Bucket=BUCKET,
        Key=f"{PREFIX}/{VERSION}/source/pypi/certifi-1.0.tar.gz",
        Body=b"other",
    )
    before = _keys(release)

    with pytest.raises(SourceBundleError, match="already exists with other bytes"):
        _run(release, checkout, tmp_path, dry_run=False)
    assert _keys(release) == before


def test_a_blob_that_does_not_match_its_digest_stops_the_backfill(
    release, checkout, tmp_path
):
    blob = next(k for k in _keys(release) if "/blobs/sha256/" in k)
    release.put_object(Bucket=BUCKET, Key=blob, Body=b"tampered")
    with pytest.raises(SourceBundleError, match="does not hash to its digest"):
        _run(release, checkout, tmp_path, dry_run=True)


def test_the_release_location_comes_from_the_changelog(tmp_path):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(
        "## [0.7.1]\n\n## [0.7.0]\n\n## Templates\n"
        "   - us-west-2: `https://s3.us-west-2.amazonaws.com/aws-ml-blog-us-west-2/artifacts/genai-idp/idp-main_0.7.0.yaml`\n"
        "   - ca-central-1: `https://s3.ca-central-1.amazonaws.com/aws-bigdata-blog-replica-ca-central-1/artifacts/genai-idp/idp-main_0.7.0.yaml`\n"
        "\n## [0.6.18]\n"
    )
    assert _release_location(changelog, "0.7.0", "ca-central-1") == (
        "aws-bigdata-blog-replica-ca-central-1",
        "artifacts/genai-idp",
    )
    assert _release_location(changelog, "0.7.1", "us-west-2") is None
