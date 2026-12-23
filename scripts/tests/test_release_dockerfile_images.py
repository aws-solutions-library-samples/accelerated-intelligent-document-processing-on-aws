# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The release builds the dockerfile-recipe images unless told not to.

The project's release carries the Strands Decider image (with its model weights)
and the Test Set Generator's container. ``scripts/aws-release.sh`` builds them by
default, in the remote arm64 builder from an x86_64 host, and
``IDP_SKIP_DOCKERFILE_IMAGES=1`` is the explicit opt-out. Every publish line sees
the same decision, and a value that is neither an opt-out nor empty is refused, so a
typo cannot change what the release contains. ``scripts/release.py`` applies the
same rule before any phase, so a bad value stops it before ``main`` is merged and
tagged. This runs the script with a stand-in ``idp-cli`` that records what each
publish saw.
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
    env = {k: v for k, v in os.environ.items() if k != "IDP_SKIP_DOCKERFILE_IMAGES"}
    env["PATH"] = f"{bindir}{os.pathsep}{os.environ['PATH']}"
    env.update(env_changes)
    bash = shutil.which("bash")
    assert bash
    result = subprocess.run(
        [bash, str(SCRIPT)], cwd=tmp_path, env=env, capture_output=True, text=True
    )
    return result, record.read_text().split()


def test_the_decision_is_made_before_the_first_publish():
    lines = SCRIPT.read_text().splitlines()
    first_publish = next(
        i for i, line in enumerate(lines) if line.startswith("idp-cli publish")
    )
    head = "\n".join(lines[:first_publish])
    assert "images_choice=$(printf" in head
    assert 'case "$images_choice" in' in head


@pytest.mark.parametrize(
    ("value", "expected", "said"),
    [
        (None, "0", "included"),
        ("", "0", "included"),
        ("0", "0", "included"),
        ("1", "1", "LEFT OUT"),
        ("true", "1", "LEFT OUT"),
        # Case-insensitive, as the publisher reads it.
        ("TRUE", "1", "LEFT OUT"),
        ("Yes", "1", "LEFT OUT"),
        ("False", "0", "included"),
    ],
)
def test_every_publish_sees_the_decision(tmp_path, value, expected, said):
    env = {} if value is None else {"IDP_SKIP_DOCKERFILE_IMAGES": value}
    result, seen = _run(tmp_path, **env)
    assert result.returncode == 0, result.stderr
    assert seen == [expected] * PUBLISHES
    assert f"dockerfile-recipe images: {said}" in result.stderr


@pytest.mark.parametrize("value", ["skip", "2", "maybe", "Include"])
def test_an_unrecognised_value_publishes_nothing(tmp_path, value):
    result, seen = _run(tmp_path, IDP_SKIP_DOCKERFILE_IMAGES=value)
    assert result.returncode == 2
    assert "set it to 1 to leave the dockerfile-recipe images out" in result.stderr
    assert seen == []


def _release_py(value):
    env = {k: v for k, v in os.environ.items() if k != "IDP_SKIP_DOCKERFILE_IMAGES"}
    env["IDP_SKIP_DOCKERFILE_IMAGES"] = value
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/release.py"), "--dry-run"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        env=env,
    )


def test_release_py_refuses_an_unrecognised_value_before_any_phase():
    result = _release_py("skip")
    assert result.returncode == 2
    assert "set it to 1 to leave the dockerfile-recipe images out" in result.stderr
    assert "Release v" not in result.stdout


def test_release_py_and_aws_release_sh_accept_the_same_values():
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    try:
        import release
    finally:
        sys.path.pop(0)
    text = SCRIPT.read_text()
    skip = re.search(r"^(.*)\)\n\texport IDP_SKIP_DOCKERFILE_IMAGES=1$", text, re.M)
    include = re.search(r"^(.*)\)\n\texport IDP_SKIP_DOCKERFILE_IMAGES=0$", text, re.M)
    assert skip and include

    def values(pattern: str) -> tuple[str, ...]:
        return tuple(v.strip().strip('"') for v in pattern.split("|"))

    assert values(skip.group(1)) == release.LEAVE_OUT_VALUES
    assert values(include.group(1)) == release.INCLUDE_VALUES


def _release_module():
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    try:
        import release
    finally:
        sys.path.pop(0)
    return release


@pytest.mark.parametrize(
    ("value", "skipped"), [("", False), ("No", False), ("ON", True), ("y", True)]
)
def test_release_py_reads_the_value_case_insensitively(monkeypatch, value, skipped):
    release = _release_module()
    monkeypatch.setenv("IDP_SKIP_DOCKERFILE_IMAGES", value)
    assert release.dockerfile_images_skipped() is skipped
    monkeypatch.setenv("IDP_SKIP_DOCKERFILE_IMAGES", "Skip")
    with pytest.raises(ValueError, match="set it to 1"):
        release.dockerfile_images_skipped()


class _Stop(Exception):
    pass


@pytest.mark.parametrize(
    ("value", "said"), [(None, "are built"), ("1", "are LEFT OUT")]
)
def test_the_confirmation_prompt_states_the_image_decision(monkeypatch, value, said):
    """An IDP_SKIP_DOCKERFILE_IMAGES exported in the shell is in the text the release
    asks to be confirmed, for both phases that publish."""
    release = _release_module()
    if value is None:
        monkeypatch.delenv("IDP_SKIP_DOCKERFILE_IMAGES", raising=False)
    else:
        monkeypatch.setenv("IDP_SKIP_DOCKERFILE_IMAGES", value)
    prompts: list[str] = []

    def confirm(_version, what, _assume_yes):
        prompts.append(what)
        raise _Stop

    monkeypatch.setattr(release, "confirm", confirm)
    monkeypatch.setattr(release, "preflight_publish", lambda *_: "the identity")
    monkeypatch.setattr(release, "preflight_git", lambda *_: None)
    monkeypatch.setattr(release, "run", lambda *_a, **_k: "idp-cli 1.2.3")
    monkeypatch.setattr(release, "check_credentials", lambda *_: "the identity")
    for phase in (
        lambda: release.phase_publish("1.2.3", None, False),
        lambda: release.phase_all("1.2.3", None, False),
    ):
        with pytest.raises(_Stop):
            phase()
    assert len(prompts) == 2
    for prompt in prompts:
        assert f"Strands Decider and Test Set Generator images {said}" in prompt


def test_make_release_no_longer_takes_a_switch_of_its_own():
    out = subprocess.run(
        ["make", "-n", "release", "CONFIRM=1.2.3"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert "scripts/release.py" in out.stdout
    assert "DOCKERFILE_IMAGES=" not in out.stdout
