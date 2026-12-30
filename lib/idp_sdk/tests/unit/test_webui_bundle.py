# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The publisher's web UI bundle stage (``idp_sdk._core.webui_bundle``), offline.

The stage builds ``src/ui`` once per release and zips the build with
``webui-manifest.json``; the stack's ``WebUIDeployment`` copies it into
``WebUIBucket``. Every npm step is run through a stub runner here, so nothing is
built or downloaded; the zip and its manifest are read back and handed to the real
deployer handler (``src/lambda/webui_deployer/index.py``), which is the consumer.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import importlib.util
import io
import json
import zipfile
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from idp_sdk._core import webui_bundle
from idp_sdk._core.publish import IDPPublisher

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]


def _deployer():
    spec = importlib.util.spec_from_file_location(
        "webui_deployer_index_for_bundle_tests",
        REPO / "src" / "lambda" / "webui_deployer" / "index.py",
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build_dir(root: Path) -> Path:
    """A build directory with the shapes a real Vite build has."""
    files = {
        "index.html": "<script type=module src=./assets/index-C_5S1Czb.js></script>",
        "assets/index-C_5S1Czb.js": "export{}",
        "assets/all.en-GB-CIY-xvRn.js": "export{}",
        "assets/main-DEdDzmqE.css": "body{}",
        "assets/pdf.worker-BgryrOlp.mjs": "export{}",
        "manifest.json": "{}",
        "favicon.ico": "ico",
        "robots.txt": "User-agent: *",
        "browserconfig.xml": "<browserconfig/>",
        "logo192.png": "png",
    }
    build = root / "build"
    for rel, text in files.items():
        path = build / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return build


# --- manifest -----------------------------------------------------------------------


def test_hashed_assets_are_immutable_and_other_files_outside_monaco_are_not():
    assert webui_bundle.cache_class("assets/index-C_5S1Czb.js") == "immutable"
    assert webui_bundle.cache_class("assets/all.en-GB-CIY-xvRn.js") == "immutable"
    assert webui_bundle.cache_class("assets/pdf.worker-BgryrOlp.mjs") == "immutable"
    for path in (
        "index.html",
        "manifest.json",
        "favicon.ico",
        "assets/logo.svg",
        "robots.txt",
        "nested/assets/x-AAAAAAAA.js",
    ):
        assert webui_bundle.cache_class(path) == "no-cache", path


def test_the_versioned_editor_files_are_immutable():
    for path in (
        "monaco/0.55.1/vs/loader.js",
        "monaco/0.55.1/vs/editor/editor.main.js",
        "monaco/0.55.1/vs/base/browser/ui/codicons/codicon/codicon.ttf",
        "monaco/0.55.1/LICENSE",
        "monaco/0.55.1/ThirdPartyNotices.txt",
        "monaco/1.0.0-rc.1/vs/loader.js",
    ):
        assert webui_bundle.cache_class(path) == "immutable", path
    for path in (
        "monaco/vs/loader.js",
        "monaco/latest/vs/loader.js",
        "monaco/0.55/vs/loader.js",
        "monaco/0.55.1",
        "monaco/0.55.1/",
        "nested/monaco/0.55.1/vs/loader.js",
    ):
        assert webui_bundle.cache_class(path) == "no-cache", path


def test_the_publisher_and_the_deployer_share_the_immutable_path_rules():
    assert webui_bundle.HASHED_ASSET.pattern == _deployer().HASHED_ASSET.pattern
    assert (
        webui_bundle.VERSIONED_EDITOR_ASSET.pattern
        == _deployer().VERSIONED_EDITOR_ASSET.pattern
    )


def test_content_types_come_from_a_fixed_table():
    assert webui_bundle.content_type("a/b.JS") == "text/javascript; charset=utf-8"
    assert webui_bundle.content_type("x.mjs") == "text/javascript; charset=utf-8"
    assert webui_bundle.content_type("index.html") == "text/html; charset=utf-8"
    assert webui_bundle.content_type("favicon.ico") == "image/x-icon"
    assert webui_bundle.content_type("unknown.bin") == "application/octet-stream"


def test_the_manifest_lists_every_file_with_its_digest(tmp_path):
    build = _build_dir(tmp_path)
    manifest = webui_bundle.manifest_for(build)
    paths = [e["path"] for e in manifest["files"]]
    assert paths == sorted(paths) and len(paths) == 10
    entry = {e["path"]: e for e in manifest["files"]}["assets/main-DEdDzmqE.css"]
    assert entry == {
        "path": "assets/main-DEdDzmqE.css",
        "size": 6,
        "sha256": hashlib.sha256(b"body{}").hexdigest(),
        "contentType": "text/css; charset=utf-8",
        "cacheClass": "immutable",
    }
    assert manifest["bundle"].startswith("webui-") and len(manifest["bundle"]) == 22


@pytest.mark.parametrize(
    "name",
    [
        "runtime-config.json",
        "webui-manifest.json",
        ".idp-webui-manifest.json",
        "features/x/ui-bundle.js",
        "assets/.encrypted-0123456789abcdef",
    ],
)
def test_a_build_carrying_a_name_the_deployment_owns_is_refused(tmp_path, name):
    build = _build_dir(tmp_path)
    (build / name).parent.mkdir(parents=True, exist_ok=True)
    (build / name).write_text("x")
    with pytest.raises(webui_bundle.BundleError, match="the deployment writes or owns"):
        webui_bundle.manifest_for(build)


def test_a_build_without_index_html_is_refused(tmp_path):
    build = _build_dir(tmp_path)
    (build / "index.html").unlink()
    with pytest.raises(webui_bundle.BundleError, match="no index.html"):
        webui_bundle.manifest_for(build)


def test_a_symbolic_link_is_refused(tmp_path):
    build = _build_dir(tmp_path)
    (build / "link.js").symlink_to(build / "robots.txt")
    with pytest.raises(webui_bundle.BundleError, match="symbolic link"):
        webui_bundle.manifest_for(build)


# --- the zip ------------------------------------------------------------------------


def test_the_zip_is_deterministic_and_named_by_its_content(tmp_path):
    build = _build_dir(tmp_path)
    first = webui_bundle.write_bundle(build, tmp_path / "one")
    second = webui_bundle.write_bundle(build, tmp_path / "two")
    assert first.path.read_bytes() == second.path.read_bytes()
    assert first.key == f"webui/{first.bundle_id}.zip"
    (build / "assets" / "index-C_5S1Czb.js").write_text("export{a}")
    third = webui_bundle.write_bundle(build, tmp_path / "three")
    assert third.bundle_id != first.bundle_id


def test_the_zip_holds_the_build_and_its_manifest(tmp_path):
    build = _build_dir(tmp_path)
    bundle = webui_bundle.write_bundle(build, tmp_path / "out")
    with zipfile.ZipFile(bundle.path) as archive:
        names = set(archive.namelist())
        manifest = json.loads(archive.read("webui-manifest.json"))
        infos = archive.infolist()
    assert names == {e["path"] for e in manifest["files"]} | {"webui-manifest.json"}
    assert {i.date_time for i in infos} == {webui_bundle.ZIP_DATE_TIME}
    assert webui_bundle.read_bundle(bundle.path) == bundle


def test_the_deployer_accepts_the_publishers_bundle(tmp_path):
    deployer = _deployer()
    bundle = webui_bundle.write_bundle(_build_dir(tmp_path), tmp_path / "out")
    accepted = deployer.Bundle(bundle.path.read_bytes())
    assert accepted.bundle_id == bundle.bundle_id
    assert accepted.read("index.html").startswith(b"<script")
    immutable = accepted.upload_order()[0]
    assert "assets/index-C_5S1Czb.js" in immutable and "index.html" not in immutable


# --- the build ----------------------------------------------------------------------


class _Runner:
    """Records each npm step; writes a build directory on the build step."""

    def __init__(self, fail: str | None = None):
        self.calls: list[tuple[list[str], str, dict]] = []
        self.fail = fail

    def __call__(self, command, cwd, env):
        self.calls.append((list(command), cwd, dict(env)))
        step = " ".join(command[1:])
        if step == self.fail:
            return 2
        if step == "run build:checked":
            build = _build_dir(Path(cwd))
            # what src/ui/scripts/third-party-notices.mjs writes
            (build / "THIRD-PARTY-LICENSES.txt").write_text(
                "The GenAI IDP Accelerator web UI includes the following "
                "third-party software/licensing:\n"
            )
            graph = env.get("IDP_UI_MODULE_GRAPH")
            if graph:  # what src/ui/scripts/vite-plugin-module-graph.mjs writes
                Path(graph).write_text(
                    json.dumps({"schemaVersion": 1, "modules": {}, "assets": []})
                )
        return 0


def _ui(tmp_path: Path) -> Path:
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "package.json").write_text("{}")
    return ui


def test_the_build_runs_ci_lint_typecheck_and_the_checked_build(tmp_path):
    runner = _Runner()
    webui_bundle.build_ui(_ui(tmp_path), lint=True, env={"PATH": ""}, runner=runner)
    assert [c[0][1:] for c in runner.calls] == [
        ["ci"],
        ["run", "lint"],
        ["run", "typecheck"],
        ["run", "build:checked"],
    ]
    assert {c[1] for c in runner.calls} == {str(tmp_path / "ui")}


def test_without_lint_only_ci_and_the_checked_build_run(tmp_path):
    runner = _Runner()
    webui_bundle.build_ui(_ui(tmp_path), lint=False, env={"PATH": ""}, runner=runner)
    assert [c[0][1:] for c in runner.calls] == [["ci"], ["run", "build:checked"]]


def test_no_vite_variable_reaches_the_build_and_the_mirror_does(tmp_path):
    runner = _Runner()
    env = {
        "PATH": "",
        "VITE_USER_POOL_ID": "us-east-1_REAL",
        "vite_lower": "x",
        "IDP_UI_PSEUDO_LOCALE": "1",
        "npm_config_registry": "https://npm.example.com/",
        "NODE_MIRROR": "https://node.example.com/",
    }
    webui_bundle.build_ui(_ui(tmp_path), lint=False, env=env, runner=runner)
    for _, _, seen in runner.calls:
        assert not any(k.upper().startswith("VITE_") for k in seen)
        # The local pseudo-locale flag: a release is flagged only by the marker file.
        assert "IDP_UI_PSEUDO_LOCALE" not in seen
        assert seen["npm_config_registry"] == "https://npm.example.com/"
        assert seen["NODE_MIRROR"] == "https://node.example.com/"


@pytest.mark.parametrize(
    "step", ["ci", "run lint", "run typecheck", "run build:checked"]
)
def test_a_failed_step_stops_the_stage(tmp_path, step):
    runner = _Runner(fail=step)
    with pytest.raises(webui_bundle.BundleError, match="failed"):
        webui_bundle.build_ui(_ui(tmp_path), lint=True, env={"PATH": ""}, runner=runner)
    assert " ".join(runner.calls[-1][0][1:]) == step


def test_a_stale_build_directory_is_removed_first(tmp_path):
    ui = _ui(tmp_path)
    (ui / "build").mkdir()
    (ui / "build" / "stale.js").write_text("old")
    webui_bundle.build_ui(ui, lint=False, env={"PATH": ""}, runner=_Runner())
    assert not (ui / "build" / "stale.js").exists()


def test_an_unchanged_source_reuses_the_bundle_without_npm(tmp_path):
    ui, cache = _ui(tmp_path), tmp_path / "cache"
    runner = _Runner()
    first, built = webui_bundle.build_bundle(
        ui, cache, "a" * 64, lint=False, env={"PATH": ""}, runner=runner
    )
    assert built and len(runner.calls) == 2
    again, built_again = webui_bundle.build_bundle(
        ui, cache, "a" * 64, lint=False, env={"PATH": ""}, runner=runner
    )
    assert not built_again and again == first and len(runner.calls) == 2
    _, built_new = webui_bundle.build_bundle(
        ui, cache, "b" * 64, lint=False, env={"PATH": ""}, runner=runner
    )
    assert built_new and len(runner.calls) == 4
    assert [p.name for p in cache.iterdir()] == ["b" * 16 + "-nolint"]


def test_a_bundle_built_without_lint_is_not_reused_with_lint(tmp_path):
    ui, cache = _ui(tmp_path), tmp_path / "cache"
    runner = _Runner()
    webui_bundle.build_bundle(
        ui, cache, "a" * 64, lint=False, env={"PATH": ""}, runner=runner
    )
    _, built = webui_bundle.build_bundle(
        ui, cache, "a" * 64, lint=True, env={"PATH": ""}, runner=runner
    )
    assert built
    assert ["run", "lint"] in [c[0][1:] for c in runner.calls]


def test_the_source_checksum_moves_with_an_edit_and_a_rename(tmp_path):
    ui = _ui(tmp_path)
    (ui / "src").mkdir()
    (ui / "src" / "Widget.tsx").write_text("export const W = 1;")
    first = webui_bundle.source_checksum(ui)
    assert webui_bundle.source_checksum(ui) == first
    # A pure rename: same bytes, different name. The publisher's directory
    # checksum hashes contents only and would reuse the previous bundle.
    (ui / "src" / "Widget.tsx").rename(ui / "src" / "Panel.tsx")
    renamed = webui_bundle.source_checksum(ui)
    assert renamed != first
    (ui / "src" / "Panel.tsx").write_text("export const W = 2;")
    assert webui_bundle.source_checksum(ui) != renamed


def test_the_source_checksum_ignores_dependencies_output_and_logs(tmp_path):
    ui = _ui(tmp_path)
    before = webui_bundle.source_checksum(ui)
    for rel in (
        "node_modules/a/index.js",
        "build/index.html",
        "dist/x.js",
        ".aws-sam/x.zip",
        "npm-debug.log",
        "src/node_modules/b.js",
    ):
        (ui / rel).parent.mkdir(parents=True, exist_ok=True)
        (ui / rel).write_text("x")
    assert webui_bundle.source_checksum(ui) == before
    (ui / ".env").write_text("VITE_X=1")
    assert webui_bundle.source_checksum(ui) != before


# --- the publisher's use of it ------------------------------------------------------


def _publisher(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    pub = IDPPublisher(verbose=False)
    pub.bucket = "idp-artifacts"
    pub.prefix = "idp"
    pub.version = "0.7.0"
    pub.prefix_and_version = "idp/0.7.0"
    pub.region = "us-east-1"
    pub.console.quiet = True
    return pub


def test_the_publisher_builds_in_parallel_and_uploads_under_the_release(
    tmp_path, monkeypatch
):
    pub = _publisher(tmp_path, monkeypatch)
    ui = tmp_path / "src" / "ui"
    ui.mkdir(parents=True)
    (ui / "package.json").write_text("{}")
    runner = _Runner()
    monkeypatch.setattr(pub, "_run_ui_step", runner)
    future, executor = pub.start_ui_bundle_parallel()
    assert isinstance(future, concurrent.futures.Future)
    bundle = future.result()
    executor.shutdown(wait=True)
    with mock_aws():
        pub.s3_client = boto3.client("s3", region_name="us-east-1")
        pub.s3_client.create_bucket(Bucket="idp-artifacts")
        key = pub.upload_ui_bundle(bundle)
        assert key == bundle.key
        stored = pub.s3_client.get_object(
            Bucket="idp-artifacts", Key=f"idp/0.7.0/{key}"
        )
        assert stored["Body"].read() == bundle.path.read_bytes()
        # A second publish of the same bundle finds it and uploads nothing.
        monkeypatch.setattr(
            pub.s3_client, "upload_file", lambda *a, **k: pytest.fail("re-uploaded")
        )
        assert pub.upload_ui_bundle(bundle) == key


def test_the_publisher_refuses_to_start_without_a_ui_source(tmp_path, monkeypatch):
    pub = _publisher(tmp_path, monkeypatch)
    with pytest.raises(Exception, match="src/ui is missing"):
        pub.start_ui_bundle_parallel()


def test_the_pseudo_locale_marker_is_announced(tmp_path, monkeypatch):
    pub = _publisher(tmp_path, monkeypatch)
    ui = tmp_path / "src" / "ui"
    ui.mkdir(parents=True)
    (ui / "package.json").write_text("{}")
    (ui / ".pseudo-locale").write_text("")
    pub.console.quiet = False
    pub.console.file = io.StringIO()
    monkeypatch.setattr(pub, "_run_ui_step", _Runner())
    pub.build_ui_bundle()
    assert "pseudo-locale" in pub.console.file.getvalue()


def test_the_template_token_is_the_bundle_key():
    """build_main_template substitutes <WEBUI_ZIPFILE_TOKEN> with what upload returns."""
    source = (REPO / "lib/idp_sdk/idp_sdk/_core/publish.py").read_text()
    assert '"<WEBUI_ZIPFILE_TOKEN>": webui_zipfile' in source
    assert "webui_zipfile = self.upload_ui_bundle(ui_bundle)" in source
