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


def test_the_step_passes_the_engine_work_dir_so_the_scan_reads_the_build(
    demo_feature_project, third_party_sources_calls, tmp_path
):
    images = SimpleNamespace(
        checkout=tmp_path / "checkout",
        layout_dir=tmp_path / "oci",
        work_dir=tmp_path / "work",
    )
    FeaturePublisher(demo_feature_project)._publish_third_party_sources(
        object(), "bucket", PREFIX, images, {}
    )
    (call,) = third_party_sources_calls
    assert call["work_dir"] == str(tmp_path / "work")


def _ui_notice(*components):
    return SimpleNamespace(entries=[SimpleNamespace(component=c) for c in components])


def test_an_extension_ui_with_a_copyleft_component_stops_the_publish(
    demo_feature_project, tmp_path, monkeypatch
):
    seen = []

    def check(self, project_dir, components, label, ui_project=None):
        seen.append((project_dir, [c.name for c in components], label))
        return [f"{label} holds dompurify 3.5.0"] if components else []

    monkeypatch.setattr(PublishOperation, "check_ui_sources", check)
    publisher = FeaturePublisher(demo_feature_project)
    manifest = SimpleNamespace(
        featureId="demo-feature", ui=SimpleNamespace(bundlePath="dist/ui-bundle.js")
    )
    ui = SimpleNamespace(name="dompurify", web_ui=True)
    image_only = SimpleNamespace(name="certifi", web_ui=False)
    with pytest.raises(RuntimeError, match="holds dompurify"):
        publisher._check_ui_sources(
            manifest, _images(tmp_path), _ui_notice(ui, image_only), {}
        )
    # Only the UI's entries are checked, against the platform checkout.
    assert seen == [
        (str(tmp_path / "checkout"), ["dompurify"], "the demo-feature extension's UI")
    ]


def test_the_ui_check_runs_without_a_notice_or_images_and_only_the_flag_skips_it(
    demo_feature_project, tmp_path, monkeypatch
):
    from idp_feature_sdk import terraform as tf_module

    calls = []

    def check(self, project_dir, components, label, ui_project=None):
        calls.append((project_dir, components, ui_project))
        return []

    monkeypatch.setattr(PublishOperation, "check_ui_sources", check)
    publisher = FeaturePublisher(demo_feature_project)
    manifest = SimpleNamespace(
        featureId="demo-feature", ui=SimpleNamespace(bundlePath="dist/ui-bundle.js")
    )
    notice = _ui_notice(SimpleNamespace(name="dompurify", web_ui=True))
    # --no-third-party-sources is the one opt-out.
    publisher._check_ui_sources(
        manifest, _images(tmp_path), notice, {"third_party_sources": False}
    )
    assert calls == []
    # The notice turned off: the UI project's lockfile is read instead.
    publisher._check_ui_sources(manifest, _images(tmp_path), None, {})
    assert calls[-1][0] == str(tmp_path / "checkout") and calls[-1][1] is None
    assert calls[-1][2] == str(publisher._ui_project(manifest))
    # A UI-only extension: the checkout is found as the Terraform step finds it.
    monkeypatch.setattr(tf_module, "find_checkout", lambda *_a: tmp_path / "found")
    publisher._check_ui_sources(manifest, None, notice, {})
    assert calls[-1][0] == str(tmp_path / "found")

    def no_checkout(*_a):
        raise tf_module.ExtensionTerraformError("no checkout")

    monkeypatch.setattr(tf_module, "find_checkout", no_checkout)
    before = len(calls)
    publisher._check_ui_sources(manifest, None, notice, {})
    assert len(calls) == before  # no checkout, so no spec to check against
