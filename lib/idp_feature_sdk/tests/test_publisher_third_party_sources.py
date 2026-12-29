"""`idp-feature-cli publish` checks its images and publishes their third-party sources.

The step is the one `idp-cli publish` runs (`IDPClient().publish.third_party_sources`,
over `idp_sdk._core.sources`, whose own tests pin its checks). These tests pin what
the extension publish does with it: the extension's image layout is checked against
the platform checkout's `third-party-sources.json`, the sources its images hold land
under the extension's own `<base>/<version>/sources/`, an image that fails the check
stops the publish, and `--no-third-party-sources` turns the step off. The upstream
is a fake, so nothing reaches the network.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import shutil
import tarfile
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest

from idp_feature_sdk.publisher import FeaturePublisher

pytestmark = pytest.mark.unit

pytest.importorskip("idp_sdk")

from idp_sdk._core.images import sources_spec  # noqa: E402
from idp_sdk._core.sources import collect  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
LOCK = json.loads((REPO / "images" / "base-images.lock.json").read_text())
PYTHON_BASE = LOCK["images"]["lambda-python"]["digest"]
SRPM = b"a source rpm"
SRPM_URL = "https://example.test/gdbm-1.19-2.src.rpm"
COPYING = b"GNU GENERAL PUBLIC LICENSE\n"
BASE = "extensions/demo-feature"
PREFIX = f"{BASE}/1.2.3"


@pytest.fixture
def third_party_sources_calls():
    """Overrides the suite's recorder: the real step runs in this module."""
    return []


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    (root / "images" / "notices" / "gdbm").mkdir(parents=True)
    shutil.copyfile(
        REPO / "images" / "base-images.lock.json",
        root / "images" / "base-images.lock.json",
    )
    (root / "images" / "notices" / "gdbm" / "COPYING").write_bytes(COPYING)
    spec = {
        "schemaVersion": 1,
        "releaseLocation": "https://example.test/artifacts",
        "groups": {
            "lambda-python": {
                "title": "the Python images",
                "baseImage": "lambda-python",
            }
        },
        "detectors": [
            {
                "ecosystem": "amazonlinux",
                "path": r"^var/lang/.*\.so(?:\.\d+)*$",
                "content": r"\{\"type\":\"rpm\",\"name\":\"(?P<name>[^\"]+)\",\"version\":\"(?P<version>[^\"]+)\"",
            }
        ],
        "packages": [
            {
                "name": "gdbm",
                "version": "1.19-2",
                "ecosystem": "amazonlinux",
                "licence": "GPL-3.0-or-later",
                "groups": ["lambda-python"],
                "ext": "src.rpm",
                "sha256": _sha(SRPM),
                "size": len(SRPM),
                "downloads": [
                    {
                        "name": "gdbm-1.19-2.src.rpm",
                        "urls": [SRPM_URL],
                        "sha256": _sha(SRPM),
                        "size": len(SRPM),
                    }
                ],
                "licenceFiles": [
                    {
                        "path": "usr/share/doc/idp/gdbm/COPYING",
                        "sha256": _sha(COPYING),
                        "from": "gdbm-1.19/COPYING",
                        "copy": "images/notices/gdbm/COPYING",
                    }
                ],
            }
        ],
    }
    (root / sources_spec.SPEC_FILE).write_text(json.dumps(spec), encoding="utf-8")
    return root


def _layout(root: Path, layers: list) -> Path:
    blobs = root / "blobs" / "sha256"
    blobs.mkdir(parents=True)
    digests = []
    for files in layers:
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w") as tar:
            for name, data in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        data = gzip.compress(raw.getvalue(), mtime=0)
        (blobs / _sha(data)).write_bytes(data)
        digests.append({"digest": f"sha256:{_sha(data)}", "size": len(data)})
    (root / "images.json").write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "images": [{"key": "fn", "baseImage": PYTHON_BASE, "layers": digests}],
            }
        )
    )
    return root


def _images(checkout: Path, tmp_path: Path, with_notices: bool = True):
    spec = sources_spec.load_spec(checkout)
    layers = [
        {"var/lang/lib/libgdbm.so.6": b'{"type":"rpm","name":"gdbm","version":"1.19-2"'}
    ]
    if with_notices:
        layers.append(sources_spec.image_files(spec, "lambda-python", checkout))
    return SimpleNamespace(
        checkout=checkout, layout_dir=_layout(tmp_path / "oci", layers)
    )


@pytest.fixture
def fake_upstream(monkeypatch):
    def fetch(url: str, dest: Path) -> None:
        assert url == SRPM_URL, f"unexpected request to {url}"
        dest.write_bytes(SRPM)

    monkeypatch.setattr(collect, "http_fetch", fetch)


def _keys(bucket: str) -> list:
    s3 = boto3.client("s3", region_name="us-east-1")
    return [o["Key"] for o in s3.list_objects_v2(Bucket=bucket).get("Contents", [])]


def test_an_extension_publish_publishes_the_sources_its_images_hold(
    demo_feature_project, feature_bucket, checkout, tmp_path, fake_upstream
):
    publisher = FeaturePublisher(demo_feature_project)
    s3 = boto3.client("s3", region_name="us-east-1")
    publisher._publish_third_party_sources(
        s3, feature_bucket, PREFIX, _images(checkout, tmp_path), {}
    )
    keys = _keys(feature_bucket)
    assert f"{PREFIX}/sources/gdbm-1.19-2.src.rpm" in keys
    manifest = json.loads(
        s3.get_object(
            Bucket=feature_bucket, Key=f"{PREFIX}/sources/SOURCES-MANIFEST.json"
        )["Body"].read()
    )
    assert manifest["idpVersion"] == "1.2.3"
    assert [p["name"] for p in manifest["packages"]] == ["gdbm"]


def test_an_image_that_fails_the_check_stops_the_publish(
    demo_feature_project, feature_bucket, checkout, tmp_path, fake_upstream
):
    publisher = FeaturePublisher(demo_feature_project)
    s3 = boto3.client("s3", region_name="us-east-1")
    with pytest.raises(
        RuntimeError, match="does not carry /usr/share/doc/idp/SOURCES.txt"
    ):
        publisher._publish_third_party_sources(
            s3, feature_bucket, PREFIX, _images(checkout, tmp_path, False), {}
        )
    assert _keys(feature_bucket) == []


def test_no_third_party_sources_and_no_images_publish_none(
    demo_feature_project, feature_bucket, checkout, tmp_path
):
    publisher = FeaturePublisher(demo_feature_project)
    s3 = boto3.client("s3", region_name="us-east-1")
    publisher._publish_third_party_sources(
        s3,
        feature_bucket,
        PREFIX,
        _images(checkout, tmp_path, False),
        {"third_party_sources": False},
    )
    publisher._publish_third_party_sources(s3, feature_bucket, PREFIX, None, {})
    assert _keys(feature_bucket) == []
