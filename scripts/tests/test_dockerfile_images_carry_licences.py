# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every dockerfile-recipe image carries its upstream LICENSE and NOTICE files.

The release publishes the Strands Decider image and the Test Set Generator's
container, which hold upstream code and a model under their own licences. Each
image's ``image.json`` lists those files in ``requiredFiles``, and the image engine
refuses a built image that lacks any of them
(``lib/idp_sdk/tests/unit/test_images_remote.py::test_a_built_image_must_hold_its_required_files``).
This test fails if a descriptor stops requiring them, or if a required path stops
naming where the pinned build puts the file.
"""

import json
import re
import subprocess
from pathlib import Path, PurePosixPath

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DECIDER = "feature-platform/decision-model-decider/image/image.json"
GENERATOR = "feature-platform/idp-data-generator/agent-source/image.json"


def _dockerfile_descriptors() -> list[str]:
    tracked = subprocess.run(
        ["git", "ls-files", "*image.json"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return sorted(
        path
        for path in tracked
        if "dockerfile" in json.loads((REPO_ROOT / path).read_text())
    )


def _load(path: str) -> dict:
    return json.loads((REPO_ROOT / path).read_text())


def test_the_two_released_images_are_the_dockerfile_recipe_ones():
    assert _dockerfile_descriptors() == sorted([DECIDER, GENERATOR])


@pytest.mark.parametrize("path", [DECIDER, GENERATOR])
def test_each_requires_a_licence_and_a_notice(path):
    names = [PurePosixPath(p).name for p in _load(path).get("requiredFiles", [])]
    assert any(n.upper().startswith("LICENSE") for n in names), names
    assert any("NOTICE" in n.upper() for n in names), names


def test_the_decider_requires_every_file_it_adds():
    """The upstream Dockerfile deletes the repository's LICENSE and carries no model
    licence, so the image holds them only because addFiles puts them there."""
    document = _load(DECIDER)
    added = [entry["to"] for entry in document["addFiles"]]
    assert document["requiredFiles"] == added
    assert "/licenses/strands-decider/LICENSE" in added
    assert "/licenses/strands-decider/THIRD_PARTY_NOTICES.md" in added


def test_the_generators_paths_follow_the_versions_its_dockerfile_pins():
    document = _load(GENERATOR)
    dockerfile = (REPO_ROOT / GENERATOR).with_name("Dockerfile").read_text()
    (seed,) = re.findall(r'"seed-data\[augment\]==([0-9.]+)"', dockerfile)
    python = re.fullmatch(
        r".*/python:(\d+\.\d+)-slim-bookworm", document["baseImage"]["ref"]
    )
    assert python
    site = (
        f"/usr/local/lib/python{python.group(1)}/site-packages/"
        f"seed_data-{seed}.dist-info/licenses"
    )
    assert document["requiredFiles"] == [f"{site}/LICENSE", f"{site}/NOTICE"]
