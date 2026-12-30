"""`idp-feature-cli publish` checks its images and publishes their third-party sources.

The step is the one `idp-cli publish` runs (`IDPClient().publish.third_party_sources`,
whose own tests in `lib/idp_sdk/tests/unit/test_sources.py` run it end to end
against a synthetic layout). These tests pin what the extension publish asks of it:
the extension's own layout, checked against the platform checkout the images were
built with, into `<base>/<version>/sources/`; a failed check stops the publish; and
`--no-third-party-sources`, or an extension with no images, skips the step.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from idp_feature_sdk.publisher import FeaturePublisher

pytestmark = pytest.mark.unit

idp_sdk = pytest.importorskip("idp_sdk")

from idp_sdk.exceptions import IDPStackError  # noqa: E402
from idp_sdk.operations.publish import PublishOperation  # noqa: E402

PREFIX = "extensions/demo-feature/1.2.3"


def _images(tmp_path: Path):
    return SimpleNamespace(checkout=tmp_path / "checkout", layout_dir=tmp_path / "oci")


def test_the_step_checks_the_extension_layout_against_the_checkout(
    demo_feature_project, third_party_sources_calls, tmp_path
):
    publisher = FeaturePublisher(demo_feature_project)
    publisher._publish_third_party_sources(
        object(), "bucket", PREFIX, _images(tmp_path), {}
    )
    (call,) = third_party_sources_calls
    assert call["bucket"] == "bucket" and call["prefix_and_version"] == PREFIX
    assert call["project_dir"] == str(tmp_path / "checkout")
    assert call["layout_dir"] == str(tmp_path / "oci")
    assert call["version"] == "1.2.3"
    assert call["cache_dir"] == str(demo_feature_project / ".aws-sam" / "sources")


def test_a_failed_check_stops_the_publish(demo_feature_project, tmp_path, monkeypatch):
    def refuse(self, *args, **kwargs):
        raise IDPStackError("Third-party sources: image fn does not carry SOURCES.txt")

    monkeypatch.setattr(PublishOperation, "third_party_sources", refuse)
    publisher = FeaturePublisher(demo_feature_project)
    with pytest.raises(RuntimeError, match="does not carry SOURCES.txt"):
        publisher._publish_third_party_sources(
            object(), "bucket", PREFIX, _images(tmp_path), {}
        )


def test_no_third_party_sources_and_no_images_skip_the_step(
    demo_feature_project, third_party_sources_calls, tmp_path
):
    publisher = FeaturePublisher(demo_feature_project)
    publisher._publish_third_party_sources(
        object(), "bucket", PREFIX, _images(tmp_path), {"third_party_sources": False}
    )
    publisher._publish_third_party_sources(object(), "bucket", PREFIX, None, {})
    assert third_party_sources_calls == []
