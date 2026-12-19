# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The unified buildspec runs a BuildKit image from ``BUILDKIT_IMAGE`` only when set.

Issue #2582. ``docker buildx create --driver docker-container`` pulls its BuildKit
image from Docker Hub unless it is given ``--driver-opt image=...``. The buildspec
passes that option when ``BUILDKIT_IMAGE`` is set in the build's environment.
Unset, the command must be exactly the one the buildspec always ran.

The buildspec's own block is run under bash with a stub ``docker`` that records
its arguments, which is the only way to see what the word splitting produces.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[3]
_BUILDSPEC = _REPO_ROOT / "patterns" / "unified" / "buildspec.yml"

_DEFAULT_CREATE = [
    "buildx",
    "create",
    "--use",
    "--name",
    "multiarch-builder",
    "--driver",
    "docker-container",
]


def _docker_calls(tmp_path: Path, variables: dict[str, str]) -> list[list[str]]:
    spec = yaml.safe_load(_BUILDSPEC.read_text(encoding="utf-8"))
    pre_build = spec["phases"]["pre_build"]["commands"]
    (create,) = [c for c in pre_build if "buildx create" in c]

    log = tmp_path / "calls"
    docker = tmp_path / "docker"
    docker.write_text(f'#!/bin/bash\nprintf "%s\\0" "$@" >> "{log}"\necho >> "{log}"\n')
    docker.chmod(0o755)
    # bash, not sh: the block uses bash arrays. CodeBuild runs it with /bin/sh,
    # which is bash on the project's image (amazonlinux2-x86_64-standard:5.0);
    # on a dash-based image it would fail, which is the image's problem, not
    # this call's.
    result = subprocess.run(
        ["bash", "-c", create],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", **variables},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return [line.split("\0")[:-1] for line in log.read_text().splitlines()]


def test_unset_buildkit_image_leaves_the_command_as_it_was(tmp_path):
    assert _docker_calls(tmp_path, {}) == [_DEFAULT_CREATE]


def test_an_empty_buildkit_image_is_treated_as_unset(tmp_path):
    assert _docker_calls(tmp_path, {"BUILDKIT_IMAGE": ""}) == [_DEFAULT_CREATE]


def test_a_set_buildkit_image_reaches_the_builder(tmp_path):
    image = "registry.example.com/mirror/moby/buildkit:buildx-stable-1"

    assert _docker_calls(tmp_path, {"BUILDKIT_IMAGE": image}) == [
        [*_DEFAULT_CREATE, "--driver-opt", f"image={image}"]
    ]
