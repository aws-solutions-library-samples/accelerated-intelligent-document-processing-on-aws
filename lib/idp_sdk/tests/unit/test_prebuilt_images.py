# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Publishing from a prebuilt image layout (``IDP_PREBUILT_IMAGES``).

The layout is built on a host with Docker and published from a host without one,
so the property under test is that a layout the publish cannot vouch for is refused
by name, and that nothing is built in its place. Each check in
``prebuilt_images.verify_layout`` has a test that breaks exactly that one thing in
an otherwise accepted layout.
"""

from __future__ import annotations

import dataclasses
import gzip
import hashlib
import io
import json
import types
from pathlib import Path

import pytest
from rich.console import Console

from idp_sdk._core import images, prebuilt_images, prebuilt_images_cli
from idp_sdk._core import publish as publish_mod
from idp_sdk._core.images.engine import ImageSpec
from idp_sdk._core.images.store import Store
from idp_sdk._core.publish import IDPPublisher

pytestmark = pytest.mark.unit

SPECS = [
    ImageSpec("fn", "python", "src/fn"),
    ImageSpec("dmn", "java", "src/dmn"),
]


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A source tree outside git: two image sources, one lib package, the lock."""
    root = tmp_path / "checkout"
    _write(root / "images" / "base-images.lock.json", '{"schemaVersion": 1}\n')
    _write(root / "src" / "fn" / "index.py", "def handler(e, c):\n    return e\n")
    _write(root / "src" / "fn" / "requirements.txt", "../../lib/pkg[core]\nboto3\n")
    _write(root / "src" / "dmn" / "pom.xml", "<project/>\n")
    _write(root / "lib" / "pkg" / "pyproject.toml", '[project]\nname = "pkg"\n')
    _write(root / "lib" / "pkg" / "pkg" / "__init__.py", "VALUE = 1\n")
    monkeypatch.chdir(root)
    return root


def _blob(store: Store, data: bytes) -> tuple[str, int]:
    digest = f"sha256:{hashlib.sha256(data).hexdigest()}"
    store.put(digest, io.BytesIO(data))
    return digest, len(data)


def _image(store: Store, spec: ImageSpec) -> dict:
    config, _ = _blob(store, json.dumps({"key": spec.key}).encode())
    layer, layer_size = _blob(store, gzip.compress(spec.key.encode(), mtime=0))
    raw = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {"digest": config, "size": 10},
            "layers": [{"digest": layer, "size": layer_size}],
        }
    ).encode()
    digest, size = _blob(store, raw)
    return {
        "key": spec.key,
        "digest": digest,
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "size": size,
        "platform": "linux/arm64",
        "config": config,
        "layers": [{"digest": layer, "size": layer_size}],
        "recipe": spec.recipe,
        "source": spec.source,
    }


def _layout(root: Path, specs=SPECS, *, skip=True, provenance=True) -> Path:
    layout = root / ".aws-sam" / "images" / "oci"
    store = Store(layout)
    store.init()
    records = [_image(store, s) for s in specs]
    store.write_images_manifest(records)
    store.write_index(records)
    if provenance:
        prebuilt_images.write_provenance(
            layout, specs, root, skip_dockerfile_images=skip
        )
    return layout


def _verify(layout, root, specs=SPECS, skip=True):
    return prebuilt_images.verify_layout(
        layout, specs, root, skip_dockerfile_images=skip
    )


def _refusal(layout, root, specs=SPECS, skip=True) -> str:
    with pytest.raises(prebuilt_images.PrebuiltImagesError) as error:
        _verify(layout, root, specs, skip)
    return str(error.value)


# --------------------------------------------------------------------------- #
# The setting
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("value", [None, "", "   "])
def test_an_unset_or_empty_setting_asks_for_no_prebuilt_layout(value):
    environ = {} if value is None else {"IDP_PREBUILT_IMAGES": value}
    assert prebuilt_images.requested_layout(environ) is None


def test_the_setting_names_the_layout_directory():
    environ = {"IDP_PREBUILT_IMAGES": " /builds/x/.aws-sam/images/oci "}
    assert prebuilt_images.requested_layout(environ) == Path(
        "/builds/x/.aws-sam/images/oci"
    )


# --------------------------------------------------------------------------- #
# verify_layout: accepted, then each check broken on its own
# --------------------------------------------------------------------------- #


def test_a_layout_built_from_this_checkout_is_accepted(checkout):
    layout = _layout(checkout)
    records = _verify(layout, checkout)
    assert sorted(r["key"] for r in records) == ["dmn", "fn"]


def test_the_provenance_file_is_not_an_upload_and_names_each_image(checkout):
    """The upload reads only the records' blobs and images.json, so a file beside
    them is never published; the file records recipe, source and inputs per key."""
    layout = _layout(checkout)
    document = json.loads((layout / "prebuilt-images.json").read_text())
    assert set(document["images"]) == {"fn", "dmn"}
    assert document["images"]["fn"]["recipe"] == "python"
    assert document["skipDockerfileImages"] is True


def test_an_image_the_publish_needs_but_the_layout_lacks_is_refused(checkout):
    layout = _layout(checkout, specs=SPECS[:1])
    message = _refusal(layout, checkout)
    assert "not in the layout: dmn" in message
    assert "nothing is rebuilt" in message


def test_an_image_the_publish_does_not_need_is_refused(checkout):
    """An extra image would be uploaded and stamped by no template."""
    layout = _layout(checkout)
    message = _refusal(layout, checkout, specs=SPECS[:1])
    assert "not needed here: dmn" in message


def test_an_image_built_from_another_recipe_or_source_is_refused(checkout):
    layout = _layout(checkout)
    moved = [ImageSpec("fn", "python-lwa", "src/fn"), SPECS[1]]
    (checkout / "src" / "fn" / "run.sh").write_text("#!/bin/sh\n")
    message = _refusal(layout, checkout, specs=moved)
    assert "fn: built as python from src/fn, needed as python-lwa" in message


def test_a_changed_source_file_is_refused(checkout):
    layout = _layout(checkout)
    (checkout / "src" / "fn" / "index.py").write_text("def handler(e, c):\n    pass\n")
    message = _refusal(layout, checkout)
    assert "fn: its inputs changed" in message
    assert "dmn: its inputs changed" not in message


def test_a_changed_first_party_package_is_refused(checkout):
    """idp_common is in most images, and its code reaches them through lib/."""
    layout = _layout(checkout)
    (checkout / "lib" / "pkg" / "pkg" / "__init__.py").write_text("VALUE = 2\n")
    message = _refusal(layout, checkout)
    assert "fn: its inputs changed" in message


def test_a_changed_base_image_lock_is_refused(checkout):
    layout = _layout(checkout)
    (checkout / "images" / "base-images.lock.json").write_text('{"schemaVersion": 2}')
    message = _refusal(layout, checkout)
    assert "fn: its inputs changed" in message
    assert "dmn: its inputs changed" in message


def test_a_changed_recipe_version_is_refused(checkout, monkeypatch):
    layout = _layout(checkout)
    monkeypatch.setattr(prebuilt_images.recipes, "RECIPE_VERSION", 999)
    assert "its inputs changed" in _refusal(layout, checkout)


def test_a_corrupted_layer_is_refused(checkout):
    layout = _layout(checkout)
    record = next(r for r in _verify(layout, checkout) if r["key"] == "fn")
    blob = layout / "blobs" / "sha256" / record["layers"][0]["digest"].split(":")[1]
    blob.write_bytes(b"not the layer")
    message = _refusal(layout, checkout)
    assert f"fn: blob {record['layers'][0]['digest']} is missing" in message


def test_a_missing_manifest_blob_is_refused(checkout):
    layout = _layout(checkout)
    record = next(r for r in _verify(layout, checkout) if r["key"] == "dmn")
    (layout / "blobs" / "sha256" / record["digest"].split(":")[1]).unlink()
    assert f"dmn: its manifest {record['digest']} is missing" in _refusal(
        layout, checkout
    )


def test_a_record_naming_other_layers_than_its_manifest_is_refused(checkout):
    layout = _layout(checkout, provenance=False)
    path = layout / "images.json"
    document = json.loads(path.read_text())
    document["images"][0]["layers"] = []
    path.write_text(json.dumps(document))
    prebuilt_images.write_provenance(
        layout, SPECS, checkout, skip_dockerfile_images=True
    )
    key = document["images"][0]["key"]
    assert f"{key}: its images.json record names other blobs" in _refusal(
        layout, checkout
    )


def test_an_image_list_edited_after_the_provenance_file_is_refused(checkout):
    layout = _layout(checkout)
    path = layout / "images.json"
    path.write_text(path.read_text() + "\n")
    assert "is not the image list prebuilt-images.json was written for" in _refusal(
        layout, checkout
    )


@pytest.mark.parametrize("built, publishing", [(True, False), (False, True)])
def test_a_different_dockerfile_image_setting_is_refused(checkout, built, publishing):
    """Both hosts must leave out the same images, and so the same extensions."""
    layout = _layout(checkout, skip=built)
    message = _refusal(layout, checkout, skip=publishing)
    assert "IDP_SKIP_DOCKERFILE_IMAGES" in message


def test_a_layout_without_a_provenance_file_is_refused(checkout):
    """A publish's own layout carries none: it was not built to be moved."""
    layout = _layout(checkout, provenance=False)
    message = _refusal(layout, checkout)
    assert "has no prebuilt-images.json" in message
    assert "prebuilt_images_cli build" in message


def test_a_missing_directory_is_refused(checkout):
    assert "is not a directory" in _refusal(checkout / "nowhere", checkout)


def test_a_provenance_file_of_another_schema_is_refused(checkout):
    layout = _layout(checkout)
    path = layout / "prebuilt-images.json"
    document = json.loads(path.read_text())
    document["schemaVersion"] = 99
    path.write_text(json.dumps(document))
    assert "is not schema version 1" in _refusal(layout, checkout)


def test_every_problem_is_listed_not_only_the_first(checkout):
    layout = _layout(checkout, specs=SPECS[:1])
    (checkout / "src" / "fn" / "index.py").write_text("changed\n")
    message = _refusal(layout, checkout)
    assert "not in the layout: dmn" in message
    assert "fn: its inputs changed" in message


# --------------------------------------------------------------------------- #
# The publisher
# --------------------------------------------------------------------------- #


def make_publisher() -> IDPPublisher:
    publisher = IDPPublisher()
    publisher.console = Console(file=io.StringIO(), no_color=True, width=300)
    publisher.log_verbose = lambda *_a, **_k: None
    return publisher


def _output(publisher) -> str:
    return publisher.console.file.getvalue()  # type: ignore[attr-defined]


def _no_build(*_args, **_kwargs):
    raise AssertionError("a prebuilt publish must never build an image")


def test_reading_the_setting_resolves_the_directory_and_says_so(tmp_path):
    publisher = make_publisher()
    layout = publisher.read_prebuilt_images_setting(
        {"IDP_PREBUILT_IMAGES": str(tmp_path / "oci")}
    )
    assert layout == (tmp_path / "oci").resolve()
    assert "building no image and not checking Docker" in _output(publisher)
    assert make_publisher().read_prebuilt_images_setting({}) is None


def test_a_matching_layout_is_published_from_its_own_directory(checkout, monkeypatch):
    layout = _layout(checkout)
    monkeypatch.setenv("IDP_SKIP_DOCKERFILE_IMAGES", "1")
    monkeypatch.setattr(images, "build_images", _no_build)
    monkeypatch.setattr(images, "specs_from_inventory", lambda _root: list(SPECS))
    publisher = make_publisher()
    monkeypatch.setattr(publisher, "_published_image_specs", lambda specs: specs)
    monkeypatch.setattr(publisher, "_bundled_feature_dirs", lambda: [])
    publisher.prebuilt_images = layout

    records = publisher.use_prebuilt_images()

    assert publisher.image_layout_dir == str(layout)
    assert set(publisher.image_digests) == {"fn", "dmn"}
    assert {r["key"] for r in records} == {"fn", "dmn"}
    assert "2 images from the prebuilt layout" in _output(publisher)


def test_a_mismatched_layout_fails_the_publish_and_builds_nothing(
    checkout, monkeypatch
):
    layout = _layout(checkout, specs=SPECS[:1])
    monkeypatch.setenv("IDP_SKIP_DOCKERFILE_IMAGES", "1")
    monkeypatch.setattr(images, "build_images", _no_build)
    monkeypatch.setattr(images, "specs_from_inventory", lambda _root: list(SPECS))
    publisher = make_publisher()
    monkeypatch.setattr(publisher, "_published_image_specs", lambda specs: specs)
    monkeypatch.setattr(publisher, "_bundled_feature_dirs", lambda: [])
    publisher.prebuilt_images = layout

    with pytest.raises(Exception, match="not in the layout: dmn"):
        publisher.use_prebuilt_images()
    assert publisher.image_layout_dir == publish_mod.IMAGE_LAYOUT_DIR
    assert "not in the layout: dmn" in (publisher.fatal_error or "")


def test_the_publish_and_the_build_select_the_same_images(checkout, monkeypatch):
    """The dockerfile-recipe opt-out narrows both the same way, through one method."""
    every = [*SPECS, ImageSpec("ext/decider", "dockerfile", "ext/image")]
    monkeypatch.setenv("IDP_SKIP_DOCKERFILE_IMAGES", "1")
    monkeypatch.setattr(images, "specs_from_inventory", lambda _root: list(every))
    publisher = make_publisher()
    monkeypatch.setattr(publisher, "_published_image_specs", lambda specs: specs)
    monkeypatch.setattr(publisher, "_bundled_feature_dirs", lambda: [])
    assert [s.key for s in publisher.publish_image_specs()] == ["fn", "dmn"]
    assert publisher.images_left_out == ["ext/decider"]


def test_the_layout_upload_reads_the_prebuilt_directory(checkout, monkeypatch):
    layout = _layout(checkout)
    seen = {}

    def fake_upload(s3, bucket, prefix, layout_dir, **kwargs):
        seen["layout"] = Path(layout_dir)
        return types.SimpleNamespace(summary=lambda: "ok")

    monkeypatch.setattr(publish_mod.image_publish, "upload_layout", fake_upload)
    publisher = make_publisher()
    publisher.bucket, publisher.prefix_and_version = "b", "idp/1.0"
    publisher.image_layout_dir = str(layout)
    publisher.publish_image_layout()
    assert seen["layout"] == layout
    assert set(publisher.image_digests) == {"fn", "dmn"}


def test_the_main_template_depends_on_the_prebuilt_image_list(checkout):
    publisher = make_publisher()
    publisher.image_layout_dir = "/elsewhere/oci"
    deps = publisher.get_component_dependencies()["main"]
    assert "/elsewhere/oci/images.json" in deps
    assert publish_mod.IMAGE_LAYOUT_DIR + "/images.json" not in deps


# --------------------------------------------------------------------------- #
# The third-party notice and sources steps run on the prebuilt layout
# --------------------------------------------------------------------------- #


def _layout_elsewhere(checkout: Path, *, scan_inputs: bool) -> Path:
    """An accepted layout moved out of the checkout's own build directory.

    Out of ``.aws-sam/images/oci`` on purpose, so a step that reads the fixed build
    directory instead of the publish's layout finds nothing there.
    """
    built = _layout(checkout)
    layout = checkout.parent / "elsewhere" / "oci"
    layout.parent.mkdir(parents=True)
    built.rename(layout)
    if scan_inputs:
        for relative in prebuilt_images.SCAN_INPUTS:
            (prebuilt_images.work_dir_for(layout) / relative).mkdir(parents=True)
    return layout


def _prebuilt_publisher(checkout, monkeypatch, layout):
    monkeypatch.setenv("IDP_SKIP_DOCKERFILE_IMAGES", "1")
    monkeypatch.setattr(images, "build_images", _no_build)
    monkeypatch.setattr(images, "specs_from_inventory", lambda _root: list(SPECS))
    publisher = make_publisher()
    monkeypatch.setattr(publisher, "_published_image_specs", lambda specs: specs)
    monkeypatch.setattr(publisher, "_bundled_feature_dirs", lambda: [])
    publisher.prebuilt_images = layout
    publisher.use_prebuilt_images()
    return publisher


def test_the_scan_reads_the_build_cache_beside_the_prebuilt_layout(
    checkout, monkeypatch
):
    layout = _layout_elsewhere(checkout, scan_inputs=True)
    publisher = _prebuilt_publisher(checkout, monkeypatch, layout)
    assert publisher.image_work_dir == str(layout.parent / "work")
    assert "build cache is not beside" not in _output(publisher)


def test_a_missing_build_cache_beside_the_layout_is_reported(checkout, monkeypatch):
    layout = _layout_elsewhere(checkout, scan_inputs=False)
    publisher = _prebuilt_publisher(checkout, monkeypatch, layout)
    output = _output(publisher)
    assert "build cache is not beside the prebuilt layout" in output
    assert "maven-repository" in output and "archives" in output


def test_the_notice_step_scans_and_marks_the_prebuilt_layout(checkout, monkeypatch):
    layout = _layout_elsewhere(checkout, scan_inputs=True)
    publisher = _prebuilt_publisher(checkout, monkeypatch, layout)
    seen = {}

    @dataclasses.dataclass
    class Found:
        manifest_sha256: str = ""

    def fake_scan(layout_dir, work_dir, **_kwargs):
        seen["scan"] = (Path(layout_dir), Path(work_dir))
        return Found()

    def fake_mark(layout_dir, _found, **_kwargs):
        seen["mark"] = Path(layout_dir)
        return {}

    third_party = publish_mod.third_party
    monkeypatch.setattr(third_party, "scan_built_images", fake_scan)
    monkeypatch.setattr(third_party, "refuse_forbidden_in_images", lambda _f: None)
    monkeypatch.setattr(third_party, "add_notices_to_images", fake_mark)
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE", raising=False)

    publisher.add_third_party_notices_to_images()

    assert seen["scan"] == (layout, layout.parent / "work")
    assert seen["mark"] == layout


def test_the_forbidden_content_check_runs_on_the_prebuilt_layout(checkout, monkeypatch):
    layout = _layout_elsewhere(checkout, scan_inputs=True)
    publisher = _prebuilt_publisher(checkout, monkeypatch, layout)
    third_party = publish_mod.third_party
    monkeypatch.setattr(
        third_party,
        "scan_built_images",
        lambda layout_dir, *_a, **_k: types.SimpleNamespace(layout=Path(layout_dir)),
    )

    def refuse(found):
        raise third_party.publishing.NoticeError(f"refused {found.layout}")

    monkeypatch.setattr(third_party, "refuse_forbidden_in_images", refuse)
    with pytest.raises(Exception, match=f"refused {layout}"):
        publisher.add_third_party_notices_to_images()


def test_an_image_selection_error_is_a_refusal_of_the_layout(checkout, monkeypatch):
    publisher = make_publisher()

    def broken_selection():
        raise ValueError("no inventory")

    monkeypatch.setattr(publisher, "publish_image_specs", broken_selection)
    with pytest.raises(prebuilt_images.PrebuiltImagesError, match="no inventory"):
        publisher.verify_prebuilt_image_layout(checkout)


def test_an_invalid_notice_setting_fails_the_notice_step(checkout, monkeypatch):
    publisher = make_publisher()
    third_party = publish_mod.third_party

    def invalid(*_args):
        raise third_party.publishing.NoticeError("bad IDP_THIRD_PARTY_NOTICE")

    monkeypatch.setattr(third_party.publishing, "notice_enabled", invalid)
    with pytest.raises(Exception, match="bad IDP_THIRD_PARTY_NOTICE"):
        publisher.add_third_party_notices_to_images()


def test_a_layout_the_scan_reads_nothing_from_gets_no_notice(checkout, monkeypatch):
    layout = _layout_elsewhere(checkout, scan_inputs=True)
    publisher = _prebuilt_publisher(checkout, monkeypatch, layout)
    third_party = publish_mod.third_party
    monkeypatch.setattr(third_party, "scan_built_images", lambda *_a, **_k: None)
    monkeypatch.setattr(third_party, "add_notices_to_images", _no_build)
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE", raising=False)
    assert publisher.add_third_party_notices_to_images() is None


def test_the_parallel_scan_reads_the_prebuilt_layout(checkout, monkeypatch):
    layout = _layout_elsewhere(checkout, scan_inputs=True)
    publisher = _prebuilt_publisher(checkout, monkeypatch, layout)
    publisher.third_party_images_found = None
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE", raising=False)
    monkeypatch.setattr(
        publish_mod.third_party,
        "scan_built_images",
        lambda layout_dir, work_dir, **_k: (Path(layout_dir), Path(work_dir)),
    )
    future, executor = publisher.start_third_party_scan()
    try:
        assert future.result() == (layout, layout.parent / "work")
    finally:
        executor.shutdown(wait=True)


def test_the_sources_step_checks_the_prebuilt_layout(checkout, monkeypatch):
    layout = _layout_elsewhere(checkout, scan_inputs=True)
    publisher = _prebuilt_publisher(checkout, monkeypatch, layout)
    publisher.s3_client, publisher.bucket = object(), "b"
    publisher.prefix_and_version, publisher.version = "idp/1.0", "1.0"
    monkeypatch.setattr(publisher, "check_web_ui_lockfile_sources", lambda: None)
    monkeypatch.setattr(publisher, "extension_source_targets", lambda: [])
    seen = {}

    def fake_publish_all(_s3, _bucket, _prefix, _root, layouts, _cache, _v, **kw):
        seen["layouts"], seen["work_dir"] = list(layouts), Path(kw["work_dir"])
        return types.SimpleNamespace(release=None, extensions=[])

    monkeypatch.setattr(
        publish_mod.third_party_sources.release, "publish_all_sources", fake_publish_all
    )
    publisher.publish_third_party_sources()
    assert seen == {"layouts": [layout], "work_dir": layout.parent / "work"}


def _recording_tools(monkeypatch, which=lambda c: f"/usr/bin/{c}"):
    calls = []

    def run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[0] == "docker":
            raise AssertionError("a prebuilt publish must not run docker")
        return types.SimpleNamespace(returncode=0, stdout="v26.1.0\n", stderr="")

    monkeypatch.setattr(
        publish_mod,
        "subprocess",
        types.SimpleNamespace(
            run=run,
            SubprocessError=publish_mod.subprocess.SubprocessError,
            CalledProcessError=publish_mod.subprocess.CalledProcessError,
        ),
    )
    monkeypatch.setattr(publish_mod, "shutil", types.SimpleNamespace(which=which))
    return calls


def test_the_prebuilt_toolchain_check_runs_no_docker_command(monkeypatch):
    calls = _recording_tools(monkeypatch, which=lambda c: None if c == "docker" else c)
    publisher = make_publisher()
    publisher._check_toolchain_for_prebuilt_images()
    assert calls == [["node", "--version"]]
    assert "Docker is not checked" in _output(publisher)


def test_the_prebuilt_toolchain_check_still_requires_node(monkeypatch):
    _recording_tools(monkeypatch, which=lambda c: None if c == "node" else c)
    with pytest.raises(SystemExit):
        make_publisher()._check_toolchain_for_prebuilt_images()


@pytest.mark.parametrize("prebuilt", [True, False])
def test_check_prerequisites_picks_the_toolchain_by_the_setting(
    monkeypatch, tmp_path, prebuilt
):
    checked = []
    monkeypatch.setattr(
        IDPPublisher, "_check_build_toolchain", lambda self: checked.append("full")
    )
    monkeypatch.setattr(
        IDPPublisher,
        "_check_toolchain_for_prebuilt_images",
        lambda self: checked.append("prebuilt"),
    )
    monkeypatch.setattr(IDPPublisher, "_export_build_python", lambda self: None)
    monkeypatch.setattr(
        publish_mod,
        "subprocess",
        types.SimpleNamespace(
            run=lambda *a, **k: types.SimpleNamespace(
                stdout="SAM CLI, version 1.141.0"
            ),
            CalledProcessError=publish_mod.subprocess.CalledProcessError,
        ),
    )
    monkeypatch.setattr(
        publish_mod, "shutil", types.SimpleNamespace(which=lambda c: f"/bin/{c}")
    )
    publisher = make_publisher()
    publisher.prebuilt_images = tmp_path if prebuilt else None
    publisher.check_prerequisites()
    assert checked == (["prebuilt"] if prebuilt else ["full"])


def test_the_build_writes_a_layout_the_publish_then_accepts(checkout, monkeypatch):
    """The two halves agree: what `build` writes, `verify` accepts unchanged."""
    monkeypatch.setenv("IDP_SKIP_DOCKERFILE_IMAGES", "1")
    monkeypatch.setattr(images, "specs_from_inventory", lambda _root: list(SPECS))

    def fake_build(specs, options):
        store = Store(options.store_dir)
        store.init()
        records = [_image(store, s) for s in specs]
        path = store.write_images_manifest(records)
        return images.BuildReport(records, path, [s.key for s in specs], [], 0, 0, 0)

    monkeypatch.setattr(images, "build_images", fake_build)
    monkeypatch.setattr(publish_mod.shutil, "which", lambda c: f"/usr/bin/{c}")
    publisher = make_publisher()
    # The real one reads the checkout's lock and exports mirror variables.
    monkeypatch.setattr(publisher, "apply_mirror_settings", lambda: None)
    monkeypatch.setattr(publisher, "_check_image_builder", lambda: "0.35.2")
    monkeypatch.setattr(publisher, "_published_image_specs", lambda specs: specs)
    monkeypatch.setattr(publisher, "_bundled_feature_dirs", lambda: [])

    provenance = publisher.build_prebuilt_image_layout()
    assert provenance == Path(publish_mod.IMAGE_LAYOUT_DIR) / "prebuilt-images.json"
    (provenance.parent / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}')

    other = make_publisher()
    monkeypatch.setattr(other, "_published_image_specs", lambda specs: specs)
    monkeypatch.setattr(other, "_bundled_feature_dirs", lambda: [])
    records = other.verify_prebuilt_image_layout(provenance.parent)
    assert {r["key"] for r in records} == {"fn", "dmn"}


def test_the_build_needs_docker(monkeypatch):
    monkeypatch.setattr(publish_mod.shutil, "which", lambda c: None)
    publisher = make_publisher()
    monkeypatch.setattr(publisher, "apply_mirror_settings", lambda: None)
    with pytest.raises(SystemExit):
        publisher.build_prebuilt_image_layout()
    assert "docker is required" in _output(publisher)


def test_the_command_line_verify_reports_a_refusal(checkout, monkeypatch, capsys):
    layout = _layout(checkout, specs=SPECS[:1])
    monkeypatch.setenv("IDP_SKIP_DOCKERFILE_IMAGES", "1")
    monkeypatch.setattr(images, "specs_from_inventory", lambda _root: list(SPECS))
    monkeypatch.setattr(IDPPublisher, "_published_image_specs", lambda self, s: s)
    monkeypatch.setattr(IDPPublisher, "_bundled_feature_dirs", lambda self: [])
    code = prebuilt_images_cli.main(
        ["verify", "--source-dir", str(checkout), "--layout", str(layout)]
    )
    assert code == 1
    assert "not in the layout: dmn" in capsys.readouterr().err


def test_the_command_line_verify_accepts_a_matching_layout(
    checkout, monkeypatch, capsys
):
    layout = _layout(checkout)
    monkeypatch.setenv("IDP_SKIP_DOCKERFILE_IMAGES", "1")
    monkeypatch.setattr(images, "specs_from_inventory", lambda _root: list(SPECS))
    monkeypatch.setattr(IDPPublisher, "_published_image_specs", lambda self, s: s)
    monkeypatch.setattr(IDPPublisher, "_bundled_feature_dirs", lambda self: [])
    code = prebuilt_images_cli.main(
        ["verify", "--source-dir", str(checkout), "--layout", str(layout)]
    )
    assert code == 0
    assert "2 images" in capsys.readouterr().out


@pytest.mark.parametrize(
    "worker_args, expected_workers", [([], None), (["--max-workers", "12"], 12)]
)
def test_the_command_line_build_reports_the_layout_it_wrote(
    checkout, monkeypatch, capsys, worker_args, expected_workers
):
    layout = _layout(checkout)

    def build(self):
        assert getattr(self, "max_workers", None) == expected_workers
        return layout / "prebuilt-images.json"

    monkeypatch.setattr(
        IDPPublisher,
        "build_prebuilt_image_layout",
        build,
    )
    assert (
        prebuilt_images_cli.main(["build", "--source-dir", str(checkout), *worker_args])
        == 0
    )
    assert "prebuilt-images.json written" in capsys.readouterr().out


@pytest.mark.parametrize("workers", ["0", "-1", "invalid"])
def test_the_command_line_build_rejects_invalid_worker_counts(workers, capsys):
    with pytest.raises(SystemExit) as error:
        prebuilt_images_cli.main(["build", "--max-workers", workers])
    assert error.value.code == 2
    assert "argument --max-workers:" in capsys.readouterr().err


def test_a_failed_command_line_build_exits_one_and_says_why(
    checkout, monkeypatch, capsys
):
    def fail(self):
        raise Exception("Container image build failed: boom")

    monkeypatch.setattr(IDPPublisher, "build_prebuilt_image_layout", fail)
    assert prebuilt_images_cli.main(["build", "--source-dir", str(checkout)]) == 1
    assert "image build failed: Container image build failed: boom" in (
        capsys.readouterr().err
    )
