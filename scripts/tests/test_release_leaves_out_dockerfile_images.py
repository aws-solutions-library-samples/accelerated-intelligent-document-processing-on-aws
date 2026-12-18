# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The public release publish leaves the dockerfile-recipe images out.

Whether the decision-model decider image (it carries third-party model weights) and
the Test Set Generator's container may be redistributed in the project's own
release is not decided. Since the publish can build them on any host (in AWS
CodeBuild where the host cannot), the release script has to leave them out
explicitly, with ``IDP_SKIP_DOCKERFILE_IMAGES``, before its first publish, and a
deliberate override must still be possible. This pins that.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "aws-release.sh"
EXPORT = 'export IDP_SKIP_DOCKERFILE_IMAGES="${IDP_SKIP_DOCKERFILE_IMAGES:-1}"'


def test_the_skip_is_exported_before_the_first_publish():
    lines = SCRIPT.read_text().splitlines()
    first_publish = next(
        i for i, line in enumerate(lines) if line.startswith("idp-cli publish")
    )
    assert EXPORT in lines[:first_publish]


@pytest.mark.parametrize(("ambient", "expected"), [(None, "1"), ("0", "0")])
def test_the_publishes_see_the_skip_unless_it_is_overridden(
    tmp_path, ambient, expected
):
    """Run the script with a stand-in ``idp-cli`` that records what it saw."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    record = tmp_path / "seen"
    stub = bindir / "idp-cli"
    stub.write_text(
        f'#!/bin/sh\necho "${{IDP_SKIP_DOCKERFILE_IMAGES:-unset}}" >> "{record}"\n'
    )
    stub.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "IDP_SKIP_DOCKERFILE_IMAGES"}
    env["PATH"] = f"{bindir}{os.pathsep}{os.environ['PATH']}"
    if ambient is not None:
        env["IDP_SKIP_DOCKERFILE_IMAGES"] = ambient
    bash = shutil.which("bash")
    assert bash
    result = subprocess.run(
        [bash, str(SCRIPT)], cwd=tmp_path, env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    publishes = len(re.findall(r"^idp-cli publish", SCRIPT.read_text(), re.M))
    assert record.read_text().split() == [expected] * publishes
