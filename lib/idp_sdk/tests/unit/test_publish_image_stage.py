# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The publisher's image stage and its mirror flags.

The mirror flags are only useful if they reach the tools, so the npm case is tested
end to end: the flag is parsed, exported, and read back from inside a stand-in
``npm`` that the publisher's real UI validation runs. The uv case is in
``test_images_engine.py``, where the image build's own uv calls are recorded.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
import sys
from pathlib import Path

import pytest
from rich.console import Console

import idp_sdk.operations.publish as operations
from idp_sdk._core import images, webui_bundle
from idp_sdk._core import publish as publish_mod
from idp_sdk._core.publish import IDPPublisher

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
STUB = Path(__file__).parent / "fixtures" / "images_stub_tools.py"
EXPORTED = (
    "npm_config_registry",
    "NODE_MIRROR",
    "UV_INDEX_URL",
    "PIP_INDEX_URL",
    "UV_EXTRA_INDEX_URL",
    "PIP_EXTRA_INDEX_URL",
    "MAVEN_MIRROR_URL",
    "BUILDKIT_IMAGE",
    "IDP_REGISTRY_MIRRORS",
)


@pytest.fixture
def project(tmp_path, monkeypatch):
    shutil.copytree(REPO_ROOT / "images", tmp_path / "images")
    monkeypatch.chdir(tmp_path)
    for name in EXPORTED:
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def make_publisher() -> IDPPublisher:
    publisher = IDPPublisher()
    publisher.console = Console(file=io.StringIO(), no_color=True, width=200)
    return publisher


_SPECS = [
    images.ImageSpec("fn", "python", "src/fn"),
    images.ImageSpec("f/decider", "dockerfile", "f/image"),
]


def test_without_the_opt_out_every_image_is_handed_to_the_engine():
    """Where the arm64 steps run is the engine's decision, which refuses rather than
    skips; the publisher leaves nothing out on its own (no silent skip)."""
    publisher = make_publisher()
    assert publisher._buildable_image_specs(_SPECS, environ={}) == _SPECS
    assert publisher.images_left_out == []
    output = publisher.console.file.getvalue()  # type: ignore[attr-defined]
    assert "not building" not in output


@pytest.mark.parametrize(
    ("value", "skipped"), [("1", True), ("true", True), ("0", False), ("", False)]
)
def test_the_opt_out_leaves_out_the_dockerfile_images(value, skipped):
    """A release publish leaves them out on purpose, and the warning says so."""
    publisher = make_publisher()
    kept = publisher._buildable_image_specs(
        _SPECS, environ={"IDP_SKIP_DOCKERFILE_IMAGES": value}
    )

    assert [s.key for s in kept] == (["fn"] if skipped else ["fn", "f/decider"])
    assert publisher.images_left_out == (["f/decider"] if skipped else [])
    output = publisher.console.file.getvalue()  # type: ignore[attr-defined]
    assert ("not building f/decider" in output) is skipped
    if skipped:
        assert "IDP_SKIP_DOCKERFILE_IMAGES is set" in output


@pytest.mark.parametrize("skip", [True, False])
def test_a_left_out_image_keeps_its_blobs_in_the_layout(monkeypatch, skip):
    """Pruning to the shorter list would delete a decider that took hours to build."""
    seen = {}

    def fake_build(specs, options):
        seen["keys"] = [s.key for s in specs]
        seen["prune"] = options.prune
        return images.BuildReport([], Path("images.json"), [], [], 0.0, 0, 0)

    monkeypatch.setattr(images, "build_images", fake_build)
    monkeypatch.setattr(images, "specs_from_inventory", lambda _root: list(_SPECS))
    monkeypatch.setenv("IDP_SKIP_DOCKERFILE_IMAGES", "1" if skip else "0")
    monkeypatch.setattr(
        images.dockerfile_build, "arm64_execution", lambda *a, **k: "native"
    )
    publisher = make_publisher()
    publisher.mirror_settings = images.MirrorSettings()
    publisher.log_verbose = lambda *_a, **_k: None
    publisher.build_container_images()

    assert seen["keys"] == (["fn"] if skip else ["fn", "f/decider"])
    assert seen["prune"] is (not skip)


def test_every_mirror_flag_is_parsed(project):
    publisher = make_publisher()
    publisher.check_parameters(
        [
            "bucket",
            "prefix",
            "us-east-1",
            "--python-index-url",
            "https://p",
            "--python-extra-index-url",
            "https://a",
            "--python-extra-index-url",
            "https://b",
            "--npm-registry",
            "https://n",
            "--node-mirror",
            "https://o",
            "--maven-mirror-url",
            "https://m",
            "--lambda-python-base-image",
            "r/p",
            "--lambda-java-base-image",
            "r/j",
            "--maven-image",
            "r/m",
            "--lambda-adapter-image",
            "r/l",
            "--buildkit-image",
            "r/b",
            "--registry-mirror",
            "x=y",
            "--registry-mirror",
            "z=w",
        ]
    )
    assert publisher.mirror_flags == {
        "python_index_url": "https://p",
        "python_extra_index_url": ["https://a", "https://b"],
        "npm_registry": "https://n",
        "node_mirror": "https://o",
        "maven_mirror_url": "https://m",
        "lambda_python_base_image": "r/p",
        "lambda_java_base_image": "r/j",
        "maven_image": "r/m",
        "lambda_adapter_image": "r/l",
        "buildkit_image": "r/b",
        "registry_mirrors": ["x=y", "z=w"],
    }


def test_a_mirror_flag_without_a_value_exits(project):
    publisher = make_publisher()
    with pytest.raises(SystemExit):
        publisher.check_parameters(["bucket", "prefix", "us-east-1", "--npm-registry"])


def test_the_npm_registry_flag_reaches_npm(project, tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    npm = bin_dir / "npm"
    npm.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{STUB}" npm "$@"\n')
    npm.chmod(npm.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("IMAGES_STUB_LOG", str(log))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    (project / "src" / "ui").mkdir(parents=True)
    (project / "src" / "ui" / "package.json").write_text("{}")

    publisher = make_publisher()
    publisher.check_parameters(
        ["bucket", "prefix", "us-east-1", "--npm-registry", "https://npm.example.com/"]
    )
    publisher.apply_mirror_settings()
    # The stub builds nothing, so the stage stops at the missing index.html, after
    # every npm step has run.
    with pytest.raises(webui_bundle.BundleError, match="index.html"):
        publisher.build_ui_bundle()

    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert [c["argv"] for c in calls] == [
        ["ci"],
        ["run", "lint"],
        ["run", "typecheck"],
        ["run", "build:checked"],
    ]
    assert all(
        c["env"]["npm_config_registry"] == "https://npm.example.com/" for c in calls
    )


def test_the_npm_registry_defaults_from_its_environment_variable(project, monkeypatch):
    monkeypatch.setenv("NPM_CONFIG_REGISTRY", "https://env.example.com/")
    publisher = make_publisher()
    publisher.check_parameters(["bucket", "prefix", "us-east-1"])
    publisher.apply_mirror_settings()
    assert publisher.tool_environment()["npm_config_registry"] == (
        "https://env.example.com/"
    )
    assert "npm_config_registry" not in os.environ


def test_the_index_and_node_flags_are_exported_for_every_tool(project):
    publisher = make_publisher()
    publisher.check_parameters(
        [
            "bucket",
            "prefix",
            "us-east-1",
            "--python-index-url",
            "https://p",
            "--node-mirror",
            "https://o",
        ]
    )
    before = dict(os.environ)
    publisher.apply_mirror_settings()
    tools = publisher.tool_environment()
    assert tools["UV_INDEX_URL"] == tools["PIP_INDEX_URL"] == "https://p"
    assert tools["NODE_MIRROR"] == "https://o"
    # Handed to every tool through tool_environment(), never this process's.
    assert dict(os.environ) == before


def test_the_builder_is_created_from_the_pinned_buildkit_image(project):
    lock = json.loads((project / "images" / "base-images.lock.json").read_text())
    publisher = make_publisher()
    publisher.check_parameters(["bucket", "prefix", "us-east-1"])
    publisher.apply_mirror_settings()
    pinned = lock["images"]["buildkit"]
    assert (
        publisher.tool_environment()["BUILDKIT_IMAGE"]
        == f"{pinned['ref']}@{pinned['digest']}"
    )
    assert "BUILDKIT_IMAGE" not in os.environ


def test_a_registry_mirror_rewrites_the_buildkit_image_and_keeps_its_digest(project):
    lock = json.loads((project / "images" / "base-images.lock.json").read_text())
    publisher = make_publisher()
    publisher.check_parameters(
        [
            "bucket",
            "prefix",
            "us-east-1",
            "--registry-mirror",
            "docker.io=hub.example.com",
        ]
    )
    publisher.apply_mirror_settings()
    digest = lock["images"]["buildkit"]["digest"]
    assert (
        publisher.tool_environment()["BUILDKIT_IMAGE"]
        == f"hub.example.com/moby/buildkit:v0.35.2@{digest}"
    )


def test_an_explicit_buildkit_image_is_kept(project, monkeypatch):
    monkeypatch.setenv("BUILDKIT_IMAGE", "mirror.example.com/buildkit:v0.20.0")
    publisher = make_publisher()
    publisher.check_parameters(["bucket", "prefix", "us-east-1"])
    publisher.apply_mirror_settings()
    assert (
        publisher.tool_environment()["BUILDKIT_IMAGE"]
        == "mirror.example.com/buildkit:v0.20.0"
    )


def test_a_malformed_registry_mirror_stops_the_publish(project):
    publisher = make_publisher()
    publisher.check_parameters(
        ["bucket", "prefix", "us-east-1", "--registry-mirror", "nothing"]
    )
    with pytest.raises(SystemExit):
        publisher.apply_mirror_settings()


def test_the_image_stage_builds_what_the_inventory_names(project, monkeypatch):
    seen = {}

    def fake_build(specs, options):
        seen["specs"], seen["options"] = specs, options
        return images.BuildReport([], Path("images.json"), [], [], 0.0, 0, 0)

    spec = images.ImageSpec("k", "python", "src")
    monkeypatch.setattr(images, "specs_from_inventory", lambda root: [spec])
    monkeypatch.setattr(images, "build_images", fake_build)
    publisher = make_publisher()
    publisher.check_parameters(
        ["bucket", "prefix", "us-east-1", "--python-index-url", "https://p"]
    )
    publisher.apply_mirror_settings()
    publisher.build_container_images()

    assert seen["specs"] == [spec]
    options = seen["options"]
    assert str(options.store_dir) == publish_mod.IMAGE_LAYOUT_DIR
    assert str(options.work_dir) == publish_mod.IMAGE_WORK_DIR
    assert options.builder == publish_mod.PUBLISH_BUILDER
    assert options.settings.python_index_url == "https://p"


def test_a_failed_image_build_fails_the_publish_with_its_message(project, monkeypatch):
    def failing(specs, options):
        raise images.BuildError("building image x (docker buildx build) failed")

    monkeypatch.setattr(images, "specs_from_inventory", lambda root: [])
    monkeypatch.setattr(images, "build_images", failing)
    publisher = make_publisher()
    with pytest.raises(
        Exception, match="Container image build failed: building image x"
    ):
        publisher.build_container_images()


def test_with_no_digest_images_the_stage_writes_an_empty_layout_without_docker(
    project, monkeypatch
):
    monkeypatch.setattr(images, "specs_from_inventory", lambda root: [])
    monkeypatch.setenv("PATH", "")  # no docker, uv or git reachable
    publisher = make_publisher()
    report = publisher.build_container_images()

    data = json.loads(
        (project / publish_mod.IMAGE_LAYOUT_DIR / "images.json").read_text()
    )
    assert data == {"schemaVersion": 1, "images": []} and report.records == []


def test_clean_build_removes_the_image_caches_and_keeps_the_layout(project):
    (project / publish_mod.IMAGE_WORK_DIR / "cache").mkdir(parents=True)
    (project / publish_mod.IMAGE_LAYOUT_DIR).mkdir(parents=True)
    make_publisher().clean_checksums()
    assert not (project / publish_mod.IMAGE_WORK_DIR).exists()
    assert (project / publish_mod.IMAGE_LAYOUT_DIR).exists()


def test_the_sdk_forwards_every_mirror_setting_to_the_publisher(monkeypatch, tmp_path):
    recorded = {}

    class Recording:
        def __init__(self, verbose=False):
            self.headless = self.govcloud = None

        def run(self, args):
            recorded["args"] = args

    monkeypatch.setattr("idp_sdk._core.publish.IDPPublisher", Recording)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv(
        "AWS_SECRET_ACCESS_KEY", "EXAMPLEKEYEXAMPLEKEYEXAMPLEKEYEXAMPLEKEY"
    )
    (tmp_path / ".aws-sam").mkdir()
    (tmp_path / ".aws-sam" / "idp-main.yaml").write_text("Resources: {}\n")
    (tmp_path / "VERSION").write_text("0.7.0\n")
    from idp_sdk import IDPClient

    IDPClient(region="us-west-2").publish.build(
        source_dir=str(tmp_path),
        bucket="b",
        python_index_url="https://p",
        python_extra_index_url=["https://a", "https://b"],
        npm_registry="https://n",
        registry_mirrors=["x=y"],
        buildkit_image="r/b",
    )
    args = recorded["args"]
    assert args[args.index("--python-index-url") + 1] == "https://p"
    assert [
        args[i + 1] for i, a in enumerate(args) if a == "--python-extra-index-url"
    ] == [
        "https://a",
        "https://b",
    ]
    assert args[args.index("--npm-registry") + 1] == "https://n"
    assert args[args.index("--registry-mirror") + 1] == "x=y"
    assert args[args.index("--buildkit-image") + 1] == "r/b"
    assert "--node-mirror" not in args


@pytest.mark.parametrize("mode", [None, "auto", "always", "never"])
def test_the_sdk_forwards_the_remote_arm64_builder_mode(monkeypatch, tmp_path, mode):
    recorded = {}

    class Recording:
        def __init__(self, verbose=False):
            self.headless = self.govcloud = None

        def run(self, args):
            recorded["args"] = args

    monkeypatch.setattr("idp_sdk._core.publish.IDPPublisher", Recording)
    (tmp_path / "VERSION").write_text("0.7.0\n")
    from idp_sdk import IDPClient

    IDPClient(region="us-west-2").publish.build(
        source_dir=str(tmp_path), bucket="b", remote_arm64_builder=mode
    )
    args = recorded["args"]
    if mode is None:
        assert "--remote-arm64-builder" not in args
    else:
        assert args[args.index("--remote-arm64-builder") + 1] == mode


def test_the_sdk_refuses_an_unknown_remote_arm64_builder_mode(tmp_path):
    from idp_sdk import IDPClient
    from idp_sdk.exceptions import IDPValidationError

    with pytest.raises(IDPValidationError, match="'auto', 'always' or 'never'"):
        IDPClient(region="us-west-2").publish.build(
            source_dir=str(tmp_path), bucket="b", remote_arm64_builder="sometimes"
        )


@pytest.mark.parametrize("value", ["auto", "always", "never", "NEVER"])
def test_the_remote_arm64_builder_flag_is_parsed(project, value):
    publisher = make_publisher()
    publisher.check_parameters(
        ["bucket", "prefix", "us-east-1", "--remote-arm64-builder", value]
    )
    assert publisher.remote_arm64_builder == value.lower()


@pytest.mark.parametrize(
    "argv", [["--remote-arm64-builder"], ["--remote-arm64-builder", "x"]]
)
def test_a_bad_remote_arm64_builder_flag_stops_the_publish(project, argv):
    publisher = make_publisher()
    with pytest.raises(SystemExit):
        publisher.check_parameters(["bucket", "prefix", "us-east-1", *argv])
    assert "--remote-arm64-builder" in publisher.console.file.getvalue()  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("flag", "environ", "expected"),
    [(None, None, "auto"), ("always", "never", "always"), (None, "never", "never")],
)
def test_the_image_stage_hands_the_engine_its_mode_and_the_codebuild_builder(
    monkeypatch, flag, environ, expected
):
    from idp_sdk._core.remote_arm64_builder import CodeBuildArm64Builder

    seen = {}

    def fake_build(specs, options):
        seen["options"] = options
        return images.BuildReport([], Path("images.json"), [], [], 0.0, 0, 0)

    monkeypatch.setattr(images, "build_images", fake_build)
    monkeypatch.setattr(images, "specs_from_inventory", lambda _root: list(_SPECS))
    monkeypatch.delenv("IDP_SKIP_DOCKERFILE_IMAGES", raising=False)
    if environ:
        monkeypatch.setenv("IDP_REMOTE_ARM64_BUILDER", environ)
    else:
        monkeypatch.delenv("IDP_REMOTE_ARM64_BUILDER", raising=False)
    publisher = make_publisher()
    publisher.mirror_settings = images.MirrorSettings()
    publisher.log_verbose = lambda *_a, **_k: None
    publisher.remote_arm64_builder = flag
    publisher.region, publisher.bucket = "us-west-2", "artifacts-us-west-2"
    publisher.expected_bucket_owner = "123456789012"
    publisher.build_container_images()

    options = seen["options"]
    assert options.remote_arm64_builder == expected
    if expected == "never":
        assert options.remote_builder is None
        assert "forbidden" in options.remote_unavailable
    else:
        builder = options.remote_builder
        assert isinstance(builder, CodeBuildArm64Builder)
        assert (builder.region, builder.bucket, builder.expected_bucket_owner) == (
            "us-west-2",
            "artifacts-us-west-2",
            "123456789012",
        )
    options.progress("  [codebuild] a line with [brackets]")
    assert "[brackets]" in publisher.console.file.getvalue()  # type: ignore[attr-defined]


@pytest.mark.parametrize("image", [True, False])
def test_the_main_template_gets_an_image_repository_when_it_declares_an_image(
    tmp_path, monkeypatch, image
):
    """sam package refuses a template with an image function and no repository
    (measured live: "Missing option '--image-repositories'" on the main template)."""
    function = (
        "    Type: AWS::Lambda::Function\n    Properties:\n      PackageType: Image\n"
        if image
        else "    Type: AWS::Lambda::Function\n    Properties:\n      Runtime: python3.12\n"
    )
    (tmp_path / "idp-main.yaml").write_text(f"Resources:\n  Fn:\n{function}")
    monkeypatch.chdir(tmp_path)
    publisher = make_publisher()
    publisher.bucket, publisher.prefix_and_version = "b-us-west-2", "p/1.0"
    publisher.account_id, publisher.region = "123456789012", "us-west-2"
    checked = []
    publisher.confirm_bucket_owner_before_external_upload = checked.append
    cmd = publisher.main_package_command("idp-main.yaml")
    assert checked == ["sam package"]  # the owner is confirmed first
    assert cmd[:4] == ["sam", "package", "--template-file", "idp-main.yaml"]
    if image:
        assert cmd[cmd.index("--image-repository") + 1] == (
            "123456789012.dkr.ecr.us-west-2.amazonaws.com/placeholder"
        )
    else:
        assert "--image-repository" not in cmd


def test_a_remote_build_line_is_flushed_as_it_is_printed():
    """Redirected to a file or a CI log, the build's log would otherwise sit in a
    block buffer for the length of the build."""

    class Recording(io.StringIO):
        flushes = 0

        def flush(self):
            Recording.flushes += 1
            super().flush()

    publisher = IDPPublisher()
    publisher.console = Console(file=Recording(), no_color=True, width=200)
    publisher._print_remote_progress("  [codebuild k] #5 RUN make")
    assert Recording.flushes >= 1
    assert "#5 RUN make" in publisher.console.file.getvalue()  # type: ignore[attr-defined]


def test_the_images_cli_flushes_each_line(capsys):
    from idp_sdk._core.images import __main__ as cli

    cli._print_flushed("  [codebuild k] line")
    assert capsys.readouterr().out == "  [codebuild k] line\n"


def test_a_publish_without_a_bucket_has_no_remote_builder():
    publisher = make_publisher()
    assert publisher._remote_arm64_builder("auto") is None


def test_a_bad_remote_arm64_builder_environment_value_fails_the_image_stage(
    monkeypatch,
):
    monkeypatch.setattr(images, "specs_from_inventory", lambda _root: list(_SPECS))
    monkeypatch.setenv("IDP_REMOTE_ARM64_BUILDER", "sometimes")
    monkeypatch.delenv("IDP_SKIP_DOCKERFILE_IMAGES", raising=False)
    publisher = make_publisher()
    with pytest.raises(Exception, match="Container image build failed: .*sometimes"):
        publisher.build_container_images()


def test_a_publish_that_builds_no_dockerfile_image_never_reads_the_mode(monkeypatch):
    """With the images left out, a bad remote-builder setting cannot fail it."""
    seen = {}

    def fake_build(specs, options):
        seen["options"] = options
        return images.BuildReport([], Path("images.json"), [], [], 0.0, 0, 0)

    monkeypatch.setattr(images, "build_images", fake_build)
    monkeypatch.setattr(images, "specs_from_inventory", lambda _root: list(_SPECS))
    monkeypatch.setenv("IDP_SKIP_DOCKERFILE_IMAGES", "1")
    monkeypatch.setenv("IDP_REMOTE_ARM64_BUILDER", "sometimes")
    publisher = make_publisher()
    publisher.mirror_settings = images.MirrorSettings()
    publisher.log_verbose = lambda *_a, **_k: None
    publisher.region, publisher.bucket = "us-west-2", "artifacts-us-west-2"
    publisher.build_container_images()
    assert seen["options"].remote_builder is None


def test_every_sdk_mirror_setting_is_a_publisher_flag():
    flags = set(publish_mod.MIRROR_FLAGS.values())
    assert (
        set(operations.MIRROR_SETTINGS)
        == flags
        == set(images.settings.ENVIRONMENT_DEFAULTS)
    )
