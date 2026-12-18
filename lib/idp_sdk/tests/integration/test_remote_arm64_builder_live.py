# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The remote arm64 builder against real AWS CodeBuild (opt-in).

Skipped unless ``IDP_REMOTE_ARM64_LIVE_BUCKET`` names an S3 bucket you own in
``IDP_REMOTE_ARM64_LIVE_REGION`` (default ``us-west-2``), with credentials for that
account in the environment. It builds a small ``dockerfile``-recipe image whose
``RUN`` step records the machine it ran on, through
``idp_sdk/_core/images`` with ``--remote-arm64-builder always``, then checks that
the image in the local layout is the one the CodeBuild build exported, that its
``RUN`` step ran on ``aarch64``, and that a second build of the same inputs is a
cache hit with no CodeBuild build. The builder's project, role and log group are
created under a unique ``rab-live-`` name and deleted at the end, with any staged
objects. It needs Docker with buildx on this host (the engine starts its local
builder for every run) and costs one small CodeBuild arm64 build, a few minutes.
"""

import gzip
import json
import os
import shutil
import subprocess
import tarfile
import uuid
from pathlib import Path

import pytest

from idp_sdk._core.images import BuildOptions, ImageSpec, MirrorSettings, build_images
from idp_sdk._core.images.store import Store

REPO_ROOT = Path(__file__).resolve().parents[4]
BUCKET = os.environ.get("IDP_REMOTE_ARM64_LIVE_BUCKET")
REGION = os.environ.get("IDP_REMOTE_ARM64_LIVE_REGION", "us-west-2")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not BUCKET, reason="set IDP_REMOTE_ARM64_LIVE_BUCKET to run (real CodeBuild)"
    ),
]

DOCKERFILE = """\
ARG BASE_IMAGE
FROM ${BASE_IMAGE}
RUN uname -m > /var/task/built-on && cat /var/task/built-on
COPY app.txt /var/task/app.txt
"""


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "src"
    (root / "images").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "images" / "base-images.lock.json", root / "images")
    image = root / "img"
    image.mkdir()
    (image / "Dockerfile").write_text(DOCKERFILE)
    (image / "app.txt").write_text("remote arm64 builder live test\n")
    (image / "image.json").write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "dockerfile": "Dockerfile",
                "context": {"path": "."},
                "baseImage": {"arg": "BASE_IMAGE", "lock": "lambda-python"},
                "timeoutMinutes": 30,
            }
        )
    )
    subprocess.run(["git", "init", "-q", "."], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    return root


@pytest.fixture
def builder():
    from idp_sdk._core.remote_arm64_builder import CodeBuildArm64Builder

    made = CodeBuildArm64Builder(
        REGION, str(BUCKET), name=f"rab-live-{uuid.uuid4().hex[:8]}"
    )
    try:
        yield made
    finally:
        made.delete(sweep_bucket=True)


def _layer_file(store: Store, digest: str, name: str) -> bytes | None:
    found = None
    for layer, _ in store.manifest(digest).layers:
        with (
            gzip.open(store.blob_path(layer)) as raw,
            tarfile.open(fileobj=raw, mode="r|") as archive,
        ):
            for member in archive:
                if member.name.lstrip("./") == name and member.isfile():
                    handle = archive.extractfile(member)
                    found = handle.read() if handle else None
    return found


def test_an_image_built_in_codebuild_lands_in_the_layout_byte_for_byte(
    checkout, builder, tmp_path
):
    logged: list[str] = []
    spec = ImageSpec("live/remote", "dockerfile", "img")

    def run(name):
        return build_images(
            [spec],
            BuildOptions(
                source_dir=checkout,
                work_dir=tmp_path / "work",
                store_dir=tmp_path / "oci",
                settings=MirrorSettings.from_sources(),
                remote_arm64_builder="always",
                remote_builder=builder,
                log=logged.append,
            ),
        )

    report = run("first")
    (record,) = report.records
    assert report.built == ["live/remote"]
    built = [line for line in logged if "(arm64 steps CodeBuild build " in line]
    assert len(built) == 1, logged
    reported = [line for line in logged if "IDP_REMOTE_RESULT" in line]
    assert reported, "the build's own result line was not streamed"
    result = json.loads(reported[-1].split("IDP_REMOTE_RESULT ", 1)[1])
    assert record["digest"] == result["manifestDigest"]

    store = Store(tmp_path / "oci")
    assert store.complete(record["digest"])
    assert _layer_file(store, record["digest"], "var/task/built-on") == b"aarch64\n"
    images_json = json.loads((tmp_path / "oci" / "images.json").read_text())
    assert images_json["images"][0]["digest"] == result["manifestDigest"]

    if builder.permissions_boundary:
        role = builder._client("iam").get_role(RoleName=builder.role_name)["Role"]
        assert role["PermissionsBoundary"]["PermissionsBoundaryArn"] == (
            builder.permissions_boundary
        )

    logged.clear()
    again = run("second")
    assert again.cached == ["live/remote"]
    assert not any("CodeBuild build" in line for line in logged)
