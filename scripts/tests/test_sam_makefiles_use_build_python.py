# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every SAM makefile build runs Python through ``$(PYTHON)``.

Components built with ``Metadata: BuildMethod: makefile`` run pip from their own
``build-<LogicalId>`` recipe. Those recipes called a bare ``python`` or
``python3``, which is whatever comes first on the PATH of the shell that started
the publish: on a stock host that was an interpreter with no pip, or no
``python`` command at all, and the build failed although the publisher itself was
running on a suitable interpreter. The publisher now exports that interpreter as
``PYTHON`` (``IDPPublisher._export_build_python``) and ``sam build`` passes its
environment to ``make``, so a recipe that honours ``$(PYTHON)`` builds with it.

The check is behavioural: ``make -n`` prints each recipe with ``PYTHON`` set to a
marker path, and no Python invocation may appear without the marker. The set of
makefiles is derived from the tree, not listed.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
MARKER = "/marker/bin/python-from-publish"
TARGET_RE = re.compile(r"^(build-[A-Za-z0-9]+):", re.M)
# A command word that starts a Python interpreter or pip, at the start of a
# printed command or after a shell separator.
BARE_PYTHON_RE = re.compile(r"(?:^|[;&|]\s*)(python3?(?:\.\d+)?|pip3?)\s")


def _sam_makefiles():
    tracked = subprocess.run(
        ["git", "ls-files", "*Makefile"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    found = []
    for rel in tracked:
        text = (REPO / rel).read_text(encoding="utf-8")
        for target in TARGET_RE.findall(text):
            found.append((rel, target))
    return found


SAM_MAKEFILES = _sam_makefiles()


def test_sam_makefiles_are_found():
    # A derived list that comes back empty collects as zero tests, not a failure.
    assert len({rel for rel, _ in SAM_MAKEFILES}) > 0


@pytest.mark.skipif(shutil.which("make") is None, reason="make is not installed")
@pytest.mark.parametrize(("makefile", "target"), SAM_MAKEFILES)
def test_the_recipe_runs_python_through_the_build_python(makefile, target, tmp_path):
    path = REPO / makefile
    printed = subprocess.run(
        [
            "make",
            "-n",
            "-f",
            str(path),
            "-C",
            str(path.parent),
            target,
            f"ARTIFACTS_DIR={tmp_path}",
        ],
        env={"PATH": "/usr/bin:/bin", "PYTHON": MARKER},
        capture_output=True,
        text=True,
    )
    assert printed.returncode == 0, printed.stderr
    commands = printed.stdout.splitlines()
    bare = [c for c in commands if BARE_PYTHON_RE.search(c.strip())]
    assert bare == [], f"{makefile}: runs Python without $(PYTHON): {bare}"
    assert any(MARKER in c for c in commands), (
        f"{makefile}: no recipe line uses $(PYTHON); nothing here proves the "
        "publisher's interpreter reaches the build"
    )


@pytest.mark.skipif(shutil.which("make") is None, reason="make is not installed")
@pytest.mark.parametrize(("makefile", "target"), SAM_MAKEFILES)
def test_the_recipe_still_builds_without_the_publisher(makefile, target, tmp_path):
    """A plain `sam build` sets no PYTHON; the recipe falls back to a real command."""
    path = REPO / makefile
    printed = subprocess.run(
        [
            "make",
            "-n",
            "-f",
            str(path),
            "-C",
            str(path.parent),
            target,
            f"ARTIFACTS_DIR={tmp_path}",
        ],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    assert printed.returncode == 0, printed.stderr
    assert not any(c.lstrip().startswith("-m pip") for c in printed.stdout.splitlines())
