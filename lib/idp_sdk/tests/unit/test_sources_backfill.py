# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Backfilling the third-party sources into a published release (``sources/backfill.py``).

What is pinned, and why each one matters:

* **It reads what customers downloaded.** The image list is the one the release
  template names, checked against the hash in its key, and every blob is fetched by
  digest and checked; a blob that differs from its digest stops the backfill.
* **It checks the images as a publish does, without the notice files.** A component
  the spec does not list at the version found stops it, naming the image; an image
  without ``SOURCES.txt`` does not, because the release predates it.
* **It writes only new keys under ``sources/``.** A dry run writes nothing; an upload
  writes the sources the images hold, for the release and for each open-source
  extension in the catalog, each object with the ``public-read`` ACL, and nothing
  else in the bucket changes. A second run writes nothing, and a key holding other
  bytes stops it before any write.
* **The release is found from ``CHANGELOG.md``** when no bucket is given.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import shutil
import subprocess
import tarfile
from pathlib import Path

import boto3
import pytest
from moto import mock_aws
from test_sources import (
    PYTHON_BASE,
    REPO,
    SRPM,
    UPSTREAM,
    fake_fetch,
    python_base_layer,
    spec_document,
    write_spec,
)

from idp_sdk._core.images.sources_spec import SourcesError
from idp_sdk._core.sources import backfill as bf
from idp_sdk.operations.publish import _release_location

pytestmark = pytest.mark.unit

REGION = "us-west-2"
BUCKET = "release-bucket-us-west-2"
PREFIX = "artifacts/genai-idp"
VERSION = "0.7.0"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def checkout(tmp_path):
    """A repository whose ``v0.7.0`` tag holds the release's base-image lock and
    extension list, with this checkout's spec in its working tree."""
    repo = tmp_path / "repo"
    (repo / "images").mkdir(parents=True)
    shutil.copyfile(
        REPO / "images" / "base-images.lock.json",
        repo / "images" / "base-images.lock.json",
    )
    (repo / "src" / "ui").mkdir(parents=True)
    (repo / "src" / "ui" / "package-lock.json").write_text('{"packages": {}}')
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
    write_spec(repo, spec_document())
    return repo


def _blob(blobs: Path, data: bytes) -> dict:
    digest = hashlib.sha256(data).hexdigest()
    (blobs / digest).write_bytes(data)
    return {"digest": f"sha256:{digest}", "size": len(data)}


def _layer(files: dict) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return gzip.compress(raw.getvalue(), mtime=0)


def _released_layout(root: Path, images: dict) -> Path:
    """A layout like a release's: every image with a real manifest and config blob."""
    blobs = root / "blobs" / "sha256"
    blobs.mkdir(parents=True)
    records = []
    for key, files in images.items():
        layers = [_blob(blobs, _layer(files))]
        config = _blob(blobs, json.dumps({"key": key}).encode())
        manifest = _blob(
            blobs, json.dumps({"config": config, "layers": layers}).encode()
        )
        records.append(
            {
                "key": key,
                "digest": manifest["digest"],
                "config": config["digest"],
                "baseImage": PYTHON_BASE,
                "layers": layers,
            }
        )
    (root / "images.json").write_text(
        json.dumps({"schemaVersion": 1, "images": records})
    )
    return root


@pytest.fixture
def release(tmp_path, aws_credentials):
    """A release bucket holding a template, its image list, the blobs and a catalog."""
    layout = _released_layout(
        tmp_path / "oci",
        {"fn-a": python_base_layer(), "sample-feature/api": python_base_layer()},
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


def _run(s3, checkout, tmp_path, *, dry_run, fetch=None):
    return bf.backfill(
        VERSION, REGION, BUCKET, PREFIX, checkout, tmp_path / "cache",
        dry_run=dry_run, s3=None if dry_run else s3, anon=s3,
        fetch=fetch or fake_fetch(UPSTREAM),
    )  # fmt: skip


def test_a_dry_run_plans_both_targets_and_writes_nothing(release, checkout, tmp_path):
    before = _keys(release)
    report = _run(release, checkout, tmp_path, dry_run=True)

    assert _keys(release) == before
    assert [t.label for t in report.targets] == [
        "release",
        "extension docs-by-status 1.0.0",
    ]  # the Marketplace entry is not ours
    release_target, extension = report.targets
    assert release_target.plan_new == [
        f"{PREFIX}/{VERSION}/sources/gdbm-1.19-2.src.rpm",
        f"{PREFIX}/{VERSION}/sources/SOURCES-MANIFEST.json",
    ]
    assert (
        f"{PREFIX}/extensions/docs-by-status/1.0.0/sources/SOURCES-MANIFEST.json"
        in (extension.plan_new)
    )
    assert release_target.lockfiles[0][0] == "web UI"  # for the notice
    assert report.failures == []
    assert "gdbm 1.19-2" in report.summary()


def test_an_upload_writes_only_new_public_keys_under_sources(
    release, checkout, tmp_path
):
    before = _keys(release)
    report = _run(release, checkout, tmp_path, dry_run=False)

    after = _keys(release)
    added = set(after) - set(before)
    assert added == {
        f"{PREFIX}/{VERSION}/sources/gdbm-1.19-2.src.rpm",
        f"{PREFIX}/{VERSION}/sources/SOURCES-MANIFEST.json",
        f"{PREFIX}/extensions/docs-by-status/1.0.0/sources/gdbm-1.19-2.src.rpm",
        f"{PREFIX}/extensions/docs-by-status/1.0.0/sources/SOURCES-MANIFEST.json",
    }
    assert {k: after[k] for k in before} == before  # nothing that was there changed
    body = release.get_object(
        Bucket=BUCKET, Key=f"{PREFIX}/{VERSION}/sources/gdbm-1.19-2.src.rpm"
    )["Body"].read()
    assert body == SRPM
    manifest = json.loads(
        release.get_object(
            Bucket=BUCKET,
            Key=f"{PREFIX}/extensions/docs-by-status/1.0.0/sources/SOURCES-MANIFEST.json",
        )["Body"].read()
    )
    assert manifest["idpVersion"] == "1.0.0"
    for key in added:
        grants = release.get_object_acl(Bucket=BUCKET, Key=key)["Grants"]
        assert any(
            g["Grantee"].get("URI", "").endswith("/global/AllUsers")
            and g["Permission"] == "READ"
            for g in grants
        ), key
    assert all(t.upload and t.upload.files_uploaded == 1 for t in report.targets)
    again = _run(release, checkout, tmp_path, dry_run=False, fetch=fake_fetch({}))
    assert all(
        t.upload and (t.upload.files_uploaded, t.upload.manifest_written) == (0, False)
        for t in again.targets
    )
    plan = _run(release, checkout, tmp_path, dry_run=True)
    assert all(not t.plan_new and len(t.plan_present) == 2 for t in plan.targets)


def test_a_key_with_other_bytes_stops_the_upload_before_any_write(
    release, checkout, tmp_path
):
    release.put_object(
        Bucket=BUCKET, Key=f"{PREFIX}/{VERSION}/sources/gdbm-1.19-2.src.rpm", Body=b"x"
    )
    before = _keys(release)
    with pytest.raises(SourcesError, match="already exists with other bytes"):
        _run(release, checkout, tmp_path, dry_run=False)
    assert _keys(release) == before


def test_a_component_the_spec_does_not_list_stops_the_upload(
    release, checkout, tmp_path
):
    document = spec_document()
    document["packages"][0]["version"] = "1.23-1"
    write_spec(checkout, document)
    report = _run(release, checkout, tmp_path, dry_run=True)
    assert any("holds gdbm 1.19-2" in f for f in report.failures)
    before = _keys(release)
    with pytest.raises(SourcesError, match="nothing was uploaded"):
        _run(release, checkout, tmp_path, dry_run=False)
    assert _keys(release) == before


def test_a_source_that_cannot_be_fetched_uploads_nothing(release, checkout, tmp_path):
    before = _keys(release)
    with pytest.raises(SourcesError, match="could not be fetched"):
        _run(release, checkout, tmp_path, dry_run=False, fetch=fake_fetch({}))
    assert _keys(release) == before


def test_a_blob_that_does_not_match_its_digest_stops_the_backfill(
    release, checkout, tmp_path
):
    blob = next(k for k in _keys(release) if "/blobs/sha256/" in k)
    release.put_object(Bucket=BUCKET, Key=blob, Body=b"tampered")
    with pytest.raises(SourcesError, match="does not hash to its digest"):
        _run(release, checkout, tmp_path, dry_run=True)


def test_a_seed_layout_saves_the_download(release, checkout, tmp_path):
    first = tmp_path / "first"
    _run(release, checkout, first, dry_run=True)
    seeds = [first / "cache" / "backfill" / "blobs"]
    store = bf.BlobStore(tmp_path / "store", seeds)
    layout, _records = bf.published_layout(
        release, BUCKET, PREFIX, VERSION, store, tmp_path / "work", lambda _m: None
    )
    assert store.downloaded == 0 and store.reused > 0
    assert (layout / "images.json").is_file()


def test_a_missing_tag_or_image_list_is_refused(release, checkout, tmp_path):
    _git(checkout, "tag", "-d", f"v{VERSION}")
    with pytest.raises(SourcesError, match="has no tag"):
        _run(release, checkout, tmp_path, dry_run=True)
    _git(checkout, "tag", f"v{VERSION}")
    release.put_object(
        Bucket=BUCKET, Key=f"{PREFIX}/idp-main_{VERSION}.yaml", Body=b"Resources: {}\n"
    )
    with pytest.raises(SourcesError, match="names 0 image lists"):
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


# ── The SDK operation ────────────────────────────────────────


def _operation():
    from idp_sdk.operations.publish import PublishOperation

    return PublishOperation.__new__(PublishOperation)


def test_the_operation_reports_each_target(release, checkout, tmp_path, monkeypatch):
    _clean_notice(monkeypatch)
    from idp_sdk._core.sources import collect

    monkeypatch.setattr(collect, "http_fetch", fake_fetch(UPSTREAM))
    monkeypatch.setattr(bf, "anonymous_s3", lambda region: release)
    result = _operation().backfill_compliance(
        VERSION,
        REGION,
        source_dir=str(checkout),
        bucket=BUCKET,
        prefix=PREFIX,
        cache_dir=str(tmp_path / "cache"),
    )
    assert result.dry_run and result.failures == []
    assert [t.label for t in result.targets] == [
        "release",
        "extension docs-by-status 1.0.0",
    ]
    target = result.targets[0]
    assert target.prefix == f"{PREFIX}/{VERSION}/sources/"
    assert target.packages == ["gdbm 1.19-2"] and target.bytes_total == len(SRPM)
    assert len(target.new_keys) == 2 and target.uploaded == 0
    assert result.notice is not None


def test_the_operation_finds_the_release_in_the_changelog_or_refuses(
    checkout, tmp_path, monkeypatch
):
    from idp_sdk.exceptions import IDPConfigurationError, IDPStackError

    with pytest.raises(IDPConfigurationError, match="lists no us-west-2 template URL"):
        _operation().backfill_compliance(VERSION, REGION, source_dir=str(checkout))
    (checkout / "CHANGELOG.md").write_text(
        f"## [{VERSION}]\n\n## Templates\n   - {REGION}: "
        f"`https://s3.{REGION}.amazonaws.com/{BUCKET}/{PREFIX}/idp-main_{VERSION}.yaml`\n"
    )
    seen = {}

    def fake(version, region, bucket, prefix, root, cache, **kwargs):
        seen.update(bucket=bucket, prefix=prefix, cache=cache, seeds=kwargs["seeds"])
        raise SourcesError("blob x does not hash to its digest")

    monkeypatch.setattr(bf, "backfill", fake)
    with pytest.raises(IDPStackError, match="Backfill failed: blob x"):
        _operation().backfill_compliance(
            VERSION, REGION, source_dir=str(checkout), seed_layouts=[str(tmp_path)]
        )
    assert (seen["bucket"], seen["prefix"]) == (BUCKET, PREFIX)
    assert seen["cache"] == checkout.resolve() / ".aws-sam" / "backfill"
    assert seen["seeds"] == [tmp_path / "blobs" / "sha256"]

    def no_tag(*args, **kwargs):
        raise SourcesError("repo has no tag v0.7.0; fetch the release tags first")

    monkeypatch.setattr(bf, "backfill", no_tag)
    with pytest.raises(IDPConfigurationError, match="has no tag"):
        _operation().backfill_compliance(VERSION, REGION, source_dir=str(checkout))


_EMPTY_REPORT = __import__("types").SimpleNamespace(targets=[])


def test_the_notice_hook_is_called_and_its_errors_reported(monkeypatch):
    import sys
    import types

    from idp_sdk.exceptions import IDPStackError
    from idp_sdk.operations.publish import _backfill_notice

    module = types.ModuleType("idp_sdk._core.third_party")
    calls = []

    def hook(report, **kwargs):
        calls.append(kwargs)
        return "2 notices planned"

    module.backfill_notice = hook  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "idp_sdk._core.third_party", module)
    assert (
        _backfill_notice(_EMPTY_REPORT, True, None, "b", None, "/repo")
        == "2 notices planned"
    )
    assert calls[0]["dry_run"] is True and calls[0]["repo_root"] == "/repo"

    def broken(report, **kwargs):
        raise RuntimeError("no generator data")

    module.backfill_notice = broken  # type: ignore[attr-defined]
    with pytest.raises(IDPStackError, match="third-party notice failed"):
        _backfill_notice(_EMPTY_REPORT, True, None, "b", None, "/repo")


def test_a_key_of_the_same_size_without_a_recorded_sha256_is_a_conflict(
    release, checkout, tmp_path
):
    release.put_object(
        Bucket=BUCKET,
        Key=f"{PREFIX}/{VERSION}/sources/gdbm-1.19-2.src.rpm",
        Body=b"x" * len(SRPM),
    )
    report = _run(release, checkout, tmp_path, dry_run=True)
    assert (
        f"{PREFIX}/{VERSION}/sources/gdbm-1.19-2.src.rpm"
        in report.targets[0].plan_conflicts
    )


def test_a_failed_upload_is_reported_as_a_stack_error(
    release, checkout, tmp_path, monkeypatch
):
    _clean_notice(monkeypatch)
    import botocore.exceptions

    from idp_sdk._core.sources import collect
    from idp_sdk.exceptions import IDPStackError

    def refuse(*args, **kwargs):
        raise botocore.exceptions.ClientError(
            {"Error": {"Code": "AccessControlListNotSupported"}}, "PutObject"
        )

    monkeypatch.setattr(collect, "http_fetch", fake_fetch(UPSTREAM))
    monkeypatch.setattr(bf, "anonymous_s3", lambda region: release)
    monkeypatch.setattr(release, "upload_file", refuse)
    monkeypatch.setattr("boto3.client", lambda *a, **k: release)
    with pytest.raises(IDPStackError, match="AccessControlListNotSupported"):
        _operation().backfill_compliance(
            VERSION,
            REGION,
            source_dir=str(checkout),
            bucket=BUCKET,
            prefix=PREFIX,
            dry_run=False,
            cache_dir=str(tmp_path / "cache"),
        )


def test_an_extension_whose_images_are_not_found_is_a_failure(
    release, checkout, tmp_path
):
    (checkout / "feature-platform" / "other-name").mkdir()
    (checkout / "config_library" / "extensions-oss.yaml").write_text(
        "features:\n  - path: feature-platform/other-name\n"
    )
    (checkout / "feature-platform" / "other-name" / "feature.yaml").write_text(
        "featureId: docs-by-status\n"
    )
    _git(checkout, "add", "-A")
    _git(checkout, "-c", "user.email=t@example.com", "-c", "user.name=t",
         "commit", "-qm", "moved")  # fmt: skip
    _git(checkout, "tag", "-f", f"v{VERSION}")
    report = _run(release, checkout, tmp_path, dry_run=True)
    assert any(
        "holds no image keyed other-name/" in f and f.startswith("extension")
        for f in report.failures
    )


def test_an_unlisted_component_in_a_backfill_names_the_older_spec(
    release, checkout, tmp_path
):
    document = spec_document()
    document["packages"][0]["version"] = "1.23-1"
    write_spec(checkout, document)
    report = _run(release, checkout, tmp_path, dry_run=True)
    assert any("do not edit the spec for an old release" in f for f in report.failures)


def test_a_release_on_other_base_images_is_refused(release, checkout, tmp_path):
    lock = json.loads((checkout / "images" / "base-images.lock.json").read_text())
    lock["images"]["lambda-java"]["digest"] = "sha256:" + "7" * 64
    (checkout / "images" / "base-images.lock.json").write_text(json.dumps(lock))
    report = _run(release, checkout, tmp_path, dry_run=True)
    assert any(
        "lambda-java images FROM lambda-java" in f and "refuse" in f
        for f in report.failures
    )
    with pytest.raises(SourcesError, match="nothing was uploaded"):
        _run(release, checkout, tmp_path, dry_run=False)


def test_the_plan_lists_the_notice_files_beside_sources(release, checkout, tmp_path):
    report = _run(release, checkout, tmp_path, dry_run=True)
    release_target = report.targets[0]
    assert release_target.notice_keys == [
        f"{PREFIX}/{VERSION}/THIRD-PARTY-LICENSES.txt",
        f"{PREFIX}/{VERSION}/third-party-inventory.json",
    ]
    assert f"notice: {PREFIX}/{VERSION}/THIRD-PARTY-LICENSES.txt" in report.summary()


def test_an_existing_notice_key_stops_the_run_before_anything_is_written(
    release, checkout, tmp_path
):
    release.put_object(
        Bucket=BUCKET, Key=f"{PREFIX}/{VERSION}/THIRD-PARTY-LICENSES.txt", Body=b"x"
    )
    before = _keys(release)
    plan = _run(release, checkout, tmp_path, dry_run=True)
    assert plan.targets[0].notice_conflicts == [
        f"{PREFIX}/{VERSION}/THIRD-PARTY-LICENSES.txt"
    ]
    assert any("the notice file" in f for f in plan.failures)
    with pytest.raises(SourcesError, match="nothing was uploaded"):
        _run(release, checkout, tmp_path, dry_run=False)
    assert _keys(release) == before  # no source file either


def test_a_dry_run_notice_line_reports_the_conflicts_the_plan_found(
    release, checkout, tmp_path, monkeypatch
):
    _clean_notice(monkeypatch)
    from idp_sdk._core.sources import collect

    monkeypatch.setattr(collect, "http_fetch", fake_fetch(UPSTREAM))
    monkeypatch.setattr(bf, "anonymous_s3", lambda region: release)
    key = f"{PREFIX}/{VERSION}/THIRD-PARTY-LICENSES.txt"
    release.put_object(Bucket=BUCKET, Key=key, Body=b"x")
    result = _operation().backfill_compliance(
        VERSION,
        REGION,
        source_dir=str(checkout),
        bucket=BUCKET,
        prefix=PREFIX,
        cache_dir=str(tmp_path / "cache"),
    )
    assert result.targets[0].notice_conflicts == [key]
    assert result.notice is not None
    assert result.notice.startswith("Would write nothing") and key in result.notice
    assert "not checked" not in result.notice


def test_the_notice_upload_still_checks_with_its_own_client(monkeypatch):
    """A plan that saw no notice key (an anonymous check can be denied) does not
    stop the upload's own signed check from refusing an existing one."""
    import types

    import botocore.exceptions

    from idp_sdk._core.third_party import backfill as notice_backfill

    class Head:
        def head_object(self, Bucket, Key):  # noqa: N803 - boto3's names
            if Key == "p/1/THIRD-PARTY-LICENSES.txt":
                return {}
            raise botocore.exceptions.ClientError(
                {"Error": {"Code": "404"}}, "HeadObject"
            )

    notice = types.SimpleNamespace(
        entries=[], blockers=[], texts=[], text=lambda: "n", json=lambda: "{}",
        refused=[], unread=[],
    )  # fmt: skip
    monkeypatch.setattr(notice_backfill, "release_notice", lambda **kwargs: notice)
    monkeypatch.setattr(notice_backfill, "scan_images", lambda *a, **k: [])
    target = types.SimpleNamespace(
        label="release", prefix_and_version="p/1", layout=Path("/nowhere"), lockfiles=[]
    )
    report = types.SimpleNamespace(version="1", targets=[target])
    with pytest.raises(Exception, match="already exist"):
        notice_backfill.backfill_notice(
            report, dry_run=False, s3=Head(), bucket="b", log=lambda _m: None,
            existing_keys=[],
        )  # fmt: skip


def _clean_notice(monkeypatch):
    """The notice generator, made to report no blocker."""
    import types

    from idp_sdk._core.third_party import backfill as notice_backfill

    notice = types.SimpleNamespace(
        entries=[], blockers=[], texts=[], text=lambda: "n", json=lambda: "{}",
        refused=[], unread=[],
    )  # fmt: skip
    monkeypatch.setattr(notice_backfill, "release_notice", lambda **kwargs: notice)
    monkeypatch.setattr(notice_backfill, "scan_images", lambda *a, **k: [])


def _blocked_notice(monkeypatch, refused=()):
    """The notice generator, made to report one blocker for every target."""
    import types

    from idp_sdk._core.third_party import backfill as notice_backfill

    entry = types.SimpleNamespace(
        component=types.SimpleNamespace(name="terraform", version="1.9.0"),
        blockers=["licence not determined"],
    )
    notice = types.SimpleNamespace(
        entries=[entry], blockers=[entry], texts=[], text=lambda: "n", json=lambda: "{}",
        refused=refused, unread=[],
    )  # fmt: skip
    monkeypatch.setattr(notice_backfill, "release_notice", lambda **kwargs: notice)
    monkeypatch.setattr(notice_backfill, "scan_images", lambda *a, **k: [])


def test_a_dry_run_says_a_notice_with_blockers_is_not_published(
    release, checkout, tmp_path, monkeypatch
):
    from idp_sdk._core.sources import collect

    _blocked_notice(monkeypatch)
    monkeypatch.setattr(collect, "http_fetch", fake_fetch(UPSTREAM))
    monkeypatch.setattr(bf, "anonymous_s3", lambda region: release)
    result = _operation().backfill_compliance(
        VERSION, REGION, source_dir=str(checkout), bucket=BUCKET, prefix=PREFIX,
        cache_dir=str(tmp_path / "cache"),
    )  # fmt: skip
    assert result.notice is not None and result.notice.startswith("Would write nothing")
    assert "an upload refuses" in result.notice
    assert (
        "release: the notice: blocker: terraform 1.9.0: licence not determined"
        in result.failures
    )


def test_an_upload_with_notice_blockers_writes_nothing(
    release, checkout, tmp_path, monkeypatch
):
    from idp_sdk._core.sources import collect
    from idp_sdk.exceptions import IDPStackError

    _blocked_notice(monkeypatch)
    monkeypatch.setattr(collect, "http_fetch", fake_fetch(UPSTREAM))
    monkeypatch.setattr(bf, "anonymous_s3", lambda region: release)
    monkeypatch.setattr("boto3.client", lambda *a, **k: release)
    before = _keys(release)
    with pytest.raises(IDPStackError, match="refused before writing anything"):
        _operation().backfill_compliance(
            VERSION, REGION, source_dir=str(checkout), bucket=BUCKET, prefix=PREFIX,
            dry_run=False, cache_dir=str(tmp_path / "cache"),
        )  # fmt: skip
    assert _keys(release) == before


def test_the_registry_gives_the_copied_libraries_their_licence_texts():
    from idp_sdk._core.third_party import upstream_licences

    entries = upstream_licences.load(upstream_licences.IMAGES_REGISTRY)
    gdbm = entries[("copied-package", "gdbm", "1.19-2.amzn2023.0.2")]
    libxcrypt = entries[("copied-package", "libxcrypt", "4.4.33-7.amzn2023")]
    assert gdbm.licence == "GPL-3.0-or-later" and len(gdbm.files) == 1
    assert libxcrypt.licence == "LGPL-2.1-or-later" and len(libxcrypt.files) == 3


def _npm_tarball(files: dict) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(f"package/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return gzip.compress(raw.getvalue(), mtime=0)


def _integrity(data: bytes) -> str:
    import base64

    return "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()


def test_a_released_ui_package_gets_its_licence_from_the_pinned_tarball(tmp_path):
    from idp_sdk._core.third_party import webui

    tarball = _npm_tarball(
        {"LICENSE": b"MIT licence text\r\n", "package.json": b'{"license": "MIT"}'}
    )
    undeclared = _npm_tarball({"package.json": b'{"license": "ISC"}'})
    lock = {
        "packages": {
            "": {"name": "ui"},
            "node_modules/a": {
                "version": "1.0.0",
                "license": "MIT",
                "resolved": "https://registry.example/a-1.0.0.tgz",
                "integrity": _integrity(tarball),
            },
            "node_modules/b": {
                "version": "2.0.0",
                "resolved": "https://registry.example/b-2.0.0.tgz",
                "integrity": _integrity(undeclared),
            },
        }
    }
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "package-lock.json").write_text(json.dumps(lock))
    served = {
        "https://registry.example/a-1.0.0.tgz": tarball,
        "https://registry.example/b-2.0.0.tgz": undeclared,
    }
    fetch = fake_fetch(served)
    components, texts = webui.lockfile_inventory(
        ui, "web UI", tarball_cache=tmp_path / "npm", fetch=fetch
    )
    a, b = components
    assert texts[next(iter(a.texts))] == "MIT licence text\n"
    assert (b.declared, b.texts) == ("ISC", set())
    # The cache is keyed by the integrity hash, so a second read fetches nothing.
    webui.lockfile_inventory(ui, "web UI", tarball_cache=tmp_path / "npm", fetch=fetch)
    assert len(fetch.calls) == 2


def test_a_tarball_that_does_not_match_its_integrity_is_refused(tmp_path):
    from idp_sdk._core.third_party import webui

    entry = {
        "resolved": "https://registry.example/a.tgz",
        "integrity": _integrity(b"the real bytes"),
    }
    with pytest.raises(webui.TarballError, match="does not match"):
        webui.tarball_licence_texts(
            entry, tmp_path, fake_fetch({entry["resolved"]: b"other bytes"})
        )
    assert not list(tmp_path.iterdir())
    assert webui.tarball_licence_texts({"resolved": "http://x/a.tgz"}, tmp_path) == (
        {},
        {},
    )
    with pytest.raises(webui.TarballError, match="cannot be fetched"):
        webui.tarball_licence_texts(entry, tmp_path, fake_fetch({}))


def test_a_backfilled_ui_lists_its_packages_without_a_placeholder(tmp_path):
    from idp_sdk._core.third_party.backfill import _ui

    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "package-lock.json").write_text(
        json.dumps({"packages": {"": {}, "node_modules/a": {"version": "1"}}})
    )
    inventory = _ui([("web UI", ui / "package-lock.json")], repo_root=REPO)
    assert [c.name for c in inventory.components] == ["a"]


def test_a_notice_with_what_no_release_may_ship_is_refused_too(
    release, checkout, tmp_path, monkeypatch
):
    from idp_sdk._core.sources import collect
    from idp_sdk.exceptions import IDPStackError

    _blocked_notice(monkeypatch, refused=["fn: npm"])
    monkeypatch.setattr(collect, "http_fetch", fake_fetch(UPSTREAM))
    monkeypatch.setattr(bf, "anonymous_s3", lambda region: release)
    result = _operation().backfill_compliance(
        VERSION, REGION, source_dir=str(checkout), bucket=BUCKET, prefix=PREFIX,
        cache_dir=str(tmp_path / "cache"),
    )  # fmt: skip
    assert "release: the notice: may not ship: fn: npm" in result.failures
    assert result.summary.count("UNRESOLVED release: the notice: may not ship") == 1
    monkeypatch.setattr("boto3.client", lambda *a, **k: release)
    before = _keys(release)
    with pytest.raises(IDPStackError, match="refused before writing anything"):
        _operation().backfill_compliance(
            VERSION, REGION, source_dir=str(checkout), bucket=BUCKET, prefix=PREFIX,
            dry_run=False, cache_dir=str(tmp_path / "cache"),
        )  # fmt: skip
    assert _keys(release) == before


def test_the_strict_check_is_the_one_a_publish_uses():
    import types

    from idp_sdk._core.third_party.publishing import strict_problems

    entry = types.SimpleNamespace(
        component=types.SimpleNamespace(name="x", version="1"), blockers=["no text"]
    )
    notice = types.SimpleNamespace(
        refused=["fn: corepack"], blockers=[entry], unread=["layer y"]
    )
    assert strict_problems(notice) == [
        "may not ship: fn: corepack",
        "blocker: x 1: no text",
        "not read: layer y",
    ]


def test_one_unreadable_tarball_leaves_only_that_package_unresolved(tmp_path):
    from idp_sdk._core.third_party import webui

    good = _npm_tarball({"LICENSE": b"MIT text", "package.json": b"{}"})
    lock = {
        "packages": {
            "": {},
            "node_modules/a": {
                "version": "1", "license": "MIT",
                "resolved": "https://registry.example/a.tgz",
                "integrity": _integrity(good),
            },
            "node_modules/b": {
                "version": "2", "license": "MIT",
                "resolved": "https://registry.example/b.tgz",
                "integrity": _integrity(b"never served"),
            },
        }
    }  # fmt: skip
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "package-lock.json").write_text(json.dumps(lock))
    components, _texts = webui.lockfile_inventory(
        ui,
        "web UI",
        tarball_cache=tmp_path / "npm",
        fetch=fake_fetch({"https://registry.example/a.tgz": good}),
    )
    a, b = components
    assert a.texts and not b.texts
    assert any("licence files not read" in n for n in b.notes)


def test_a_group_is_complete_over_the_release_not_over_each_extension(
    tmp_path, aws_credentials, checkout
):
    """readline is held by the release's own image only: the extension's subset of
    the images does not fail for lacking it, and the release's sources/ gets it."""
    from test_sources import NOTE, _sha

    document = spec_document()
    readline = json.loads(json.dumps(document["packages"][0]))
    readline.update(name="readline", version="8.1-2", licenceFiles=[], where={})
    readline["downloads"][0].update(
        name="readline-8.1-2.src.rpm", urls=["https://example.test/readline.src.rpm"]
    )
    document["packages"].append(readline)
    write_spec(checkout, document)
    layout = _released_layout(
        tmp_path / "oci2",
        {
            "fn-a": {**python_base_layer(), "var/lang/lib/libreadline.so.8": NOTE % (b"readline", b"8.1-2")},
            "sample-feature/api": python_base_layer(),
        },
    )  # fmt: skip
    assert _sha(SRPM)
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(
            Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION}
        )
        manifest = (layout / "images.json").read_bytes()
        key = f"{PREFIX}/{VERSION}/images/manifests/sha256-{hashlib.sha256(manifest).hexdigest()}.json"
        s3.put_object(Bucket=BUCKET, Key=key, Body=manifest)
        s3.put_object(Bucket=BUCKET, Key=f"{PREFIX}/idp-main_{VERSION}.yaml",
                      Body=f"Resources:\n  B:\n    Properties:\n      ManifestKey: {key}\n".encode())  # fmt: skip
        for blob in (layout / "blobs" / "sha256").iterdir():
            s3.put_object(
                Bucket=BUCKET,
                Key=f"{PREFIX}/{VERSION}/images/blobs/sha256/{blob.name}",
                Body=blob.read_bytes(),
            )
        s3.put_object(
            Bucket=BUCKET,
            Key=f"{PREFIX}/{VERSION}/config_library/catalog.json",
            Body=json.dumps({"features": [
                {"featureId": "docs-by-status", "source": "oss", "latestVersion": "1.0.0",
                 "artifactPrefix": f"{PREFIX}/extensions/docs-by-status"}]}).encode(),
        )  # fmt: skip
        report = _run(s3, checkout, tmp_path, dry_run=True)
    release_target, extension = report.targets
    assert report.failures == []
    assert {p.name for p in release_target.packages} == {"gdbm", "readline"}
    assert {p.name for p in extension.packages} == {"gdbm"}


def _lockfile(directory: Path, packages: dict) -> Path:
    directory.mkdir(parents=True)
    entries = {"": {"name": "ui", "version": "1.0.0"}}
    for name, (version, licence) in packages.items():
        entries[f"node_modules/{name}"] = {
            "version": version,
            "license": licence,
            "resolved": f"https://registry.npmjs.org/{name}/-/{name}-{version}.tgz",
            "integrity": "sha512-AAAA",
        }
    path = directory / "package-lock.json"
    path.write_text(
        json.dumps({"name": "ui", "lockfileVersion": 3, "packages": entries})
    )
    return path


def test_the_release_gets_the_web_ui_packages_its_lockfile_names(tmp_path):
    from test_sources import generator_document

    from idp_sdk._core.images.sources_spec import parse_spec

    spec = parse_spec(json.dumps(generator_document()))
    covered = _lockfile(
        tmp_path / "a",
        {"dompurify": ("3.5.0", "(MPL-2.0 OR Apache-2.0)"), "react": ("19.0.0", "MIT")},
    )
    target = bf.Target(
        "release", f"{PREFIX}/{VERSION}", tmp_path, [("web UI", covered)]
    )
    assert [p.name for p in bf._web_ui_packages(spec, target, tmp_path)] == [
        "dompurify"
    ]
    assert target.problems == []
    other = _lockfile(
        tmp_path / "b", {"dompurify": ("3.4.0", "(MPL-2.0 OR Apache-2.0)")}
    )
    target = bf.Target("release", f"{PREFIX}/{VERSION}", tmp_path, [("web UI", other)])
    bf._web_ui_packages(spec, target, tmp_path)
    assert any("dompurify 3.4.0" in p for p in target.problems)
    assert (
        bf._web_ui_packages(spec, bf.Target("release", "p/1", tmp_path), tmp_path) == []
    )
