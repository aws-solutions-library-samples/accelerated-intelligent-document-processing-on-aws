# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The release's single switch for the dockerfile-recipe images.

Whether the decision-model decider image (it carries the model's weights) and the
Test Set Generator's container go into the project's own release is the
maintainer's decision. The publish can build them on any host (in AWS CodeBuild
where the host cannot), so ``scripts/aws-release.sh`` decides with one variable,
``RELEASE_DOCKERFILE_IMAGES`` (``skip``, the default, or ``include``), which
``make release DOCKERFILE_IMAGES=...`` sets, and which becomes
``IDP_SKIP_DOCKERFILE_IMAGES`` for every publish line. This pins that, by running
the script with a stand-in ``idp-cli`` that records what each publish saw.
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "aws-release.sh"
PUBLISHES = len(re.findall(r"^idp-cli publish", SCRIPT.read_text(), re.M))


def _run(tmp_path, **env_changes):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    record = tmp_path / "seen"
    record.write_text("")
    stub = bindir / "idp-cli"
    stub.write_text(
        f'#!/bin/sh\necho "${{IDP_SKIP_DOCKERFILE_IMAGES:-unset}}" >> "{record}"\n'
    )
    stub.chmod(0o755)
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("IDP_SKIP_DOCKERFILE_IMAGES", "RELEASE_DOCKERFILE_IMAGES")
    }
    env["PATH"] = f"{bindir}{os.pathsep}{os.environ['PATH']}"
    env.update(env_changes)
    bash = shutil.which("bash")
    assert bash
    result = subprocess.run(
        [bash, str(SCRIPT)], cwd=tmp_path, env=env, capture_output=True, text=True
    )
    return result, record.read_text().split()


def test_the_switch_is_set_before_the_first_publish():
    lines = SCRIPT.read_text().splitlines()
    first_publish = next(
        i for i, line in enumerate(lines) if line.startswith("idp-cli publish")
    )
    head = "\n".join(lines[:first_publish])
    assert 'RELEASE_DOCKERFILE_IMAGES="${RELEASE_DOCKERFILE_IMAGES:-skip}"' in head


@pytest.mark.parametrize(
    ("switch", "expected"), [(None, "1"), ("skip", "1"), ("include", "0")]
)
def test_every_publish_sees_the_switch(tmp_path, switch, expected):
    env = {} if switch is None else {"RELEASE_DOCKERFILE_IMAGES": switch}
    result, seen = _run(tmp_path, **env)
    assert result.returncode == 0, result.stderr
    assert seen == [expected] * PUBLISHES


def test_an_ambient_skip_variable_does_not_override_the_switch(tmp_path):
    """One switch: a stray IDP_SKIP_DOCKERFILE_IMAGES cannot flip the release."""
    result, seen = _run(tmp_path, IDP_SKIP_DOCKERFILE_IMAGES="0")
    assert result.returncode == 0, result.stderr
    assert seen == ["1"] * PUBLISHES


def test_a_bad_switch_value_publishes_nothing(tmp_path):
    result, seen = _run(tmp_path, RELEASE_DOCKERFILE_IMAGES="yes")
    assert result.returncode == 2
    assert "must be skip or include" in result.stderr
    assert seen == []


def test_release_py_refuses_a_bad_switch_before_any_phase():
    """Before the git phase merges and tags, not when the publish phase reaches
    aws-release.sh."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("RELEASE_")}
    env["RELEASE_DOCKERFILE_IMAGES"] = "Include"
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/release.py"), "--dry-run"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 2
    assert "must be skip or include" in result.stderr
    assert "Release v" not in result.stdout


def test_make_release_passes_the_switch():
    out = subprocess.run(
        ["make", "-n", "release", "CONFIRM=1.2.3", "DOCKERFILE_IMAGES=include"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert "RELEASE_DOCKERFILE_IMAGES=include " in out.stdout
