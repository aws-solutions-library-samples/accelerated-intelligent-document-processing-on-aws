"""`idp-feature-cli publish` publishes the extension's source bundle.

The step is the one `idp-cli publish` runs (`IDPClient().publish.source_bundle`,
over `idp_sdk._core.source_bundle`, whose own tests pin its checks). These tests
pin what the extension publish does with it: the bundle and its `index.json` land
under the extension's own `<base>/<version>/source/`, built from the extension's UI
lockfile (and its image layout, when it has images), and `--no-source-bundle` turns
it off. The upstream is a fake, so nothing reaches the network.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import tarfile
from pathlib import Path

import boto3
import pytest

from idp_feature_sdk.publisher import FeaturePublisher

pytestmark = pytest.mark.unit

BASE = "extensions/demo-feature"
VERSION = "1.2.3"
TARBALL_URL = "https://registry.npmjs.org/left-pad/-/left-pad-1.3.0.tgz"


@pytest.fixture
def source_bundle_calls():
    """Overrides the suite's recorder: the real step runs in this module."""
    return []


def _tarball() -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        data = json.dumps({"name": "left-pad", "license": "WTFPL"}).encode()
        info = tarfile.TarInfo("package/package.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return raw.getvalue()


@pytest.fixture
def ui_lockfile(demo_feature_project: Path) -> bytes:
    tarball = _tarball()
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(tarball).digest()).decode()
    lockfile = demo_feature_project / "feature-ui" / "package-lock.json"
    lockfile.write_text(
        json.dumps(
            {
                "packages": {
                    "": {"name": "demo-ui"},
                    "node_modules/left-pad": {
                        "version": "1.3.0",
                        "resolved": TARBALL_URL,
                        "integrity": integrity,
                    },
                }
            }
        )
    )
    return tarball


@pytest.fixture
def fake_upstream(monkeypatch, ui_lockfile):
    """The one upstream request this publish makes, answered; any other fails."""

    class Fake:
        def data(self, url: str) -> bytes:
            assert url == TARBALL_URL, f"unexpected request to {url}"
            return ui_lockfile

        def text(self, url: str) -> str:
            return self.data(url).decode()

        def download(self, url: str, out) -> None:
            out.write(self.data(url))

    monkeypatch.setattr("idp_sdk._core.source_bundle.bundle.Fetcher", Fake)


@pytest.fixture
def no_sam(monkeypatch):
    """`sam build` and `sam package` skipped: the source template is the packaged one."""
    monkeypatch.setattr(
        FeaturePublisher,
        "_sam_build_and_package",
        lambda self, **_kw: self.project_dir / "template.yaml",
    )


def _keys(bucket: str) -> list:
    s3 = boto3.client("s3", region_name="us-east-1")
    return [o["Key"] for o in s3.list_objects_v2(Bucket=bucket).get("Contents", [])]


def test_an_extension_publish_publishes_its_source_bundle(
    demo_feature_project, feature_bucket, fake_upstream, no_sam
):
    FeaturePublisher(demo_feature_project).publish(
        feature_bucket=feature_bucket, region="us-east-1"
    )

    keys = _keys(feature_bucket)
    index_key = f"{BASE}/{VERSION}/source/index.json"
    assert index_key in keys
    assert f"{BASE}/{VERSION}/source/npm/left-pad-1.3.0.tgz" in keys
    s3 = boto3.client("s3", region_name="us-east-1")
    index = json.loads(
        s3.get_object(Bucket=feature_bucket, Key=index_key)["Body"].read()
    )
    (entry,) = index["components"]
    assert (entry["component"], entry["licence"]) == ("left-pad", "WTFPL")
    assert entry["images"] == ["extension UI"]
    assert f"{BASE}/template.yaml" in keys


def test_no_source_bundle_publishes_none(
    demo_feature_project, feature_bucket, fake_upstream, no_sam
):
    FeaturePublisher(demo_feature_project).publish(
        feature_bucket=feature_bucket,
        region="us-east-1",
        image_request={"source_bundle": False},
    )

    assert not [k for k in _keys(feature_bucket) if "/source/" in k]
