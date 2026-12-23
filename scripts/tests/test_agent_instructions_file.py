# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The project instructions live in ``AGENTS.md``, and no ``CLAUDE.md`` may exist.

Claude Code reads ``AGENTS.md`` as the project instructions only when there is no
``CLAUDE.md`` (or ``CLAUDE.local.md``) in the working directory or above it. When
both names exist it reads ``CLAUDE.md`` alone, so a ``CLAUDE.md`` added anywhere
stops ``AGENTS.md`` from loading for every Claude Code session started at or below
that directory, and nothing reports it. This gate turns that into a failure that
names the file.

Discovery goes through ``repo_files.tracked_paths``, which lists untracked files
that are not ignored as well as tracked ones, so the verdict does not change at
``git add`` time.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from repo_files import tracked_paths

REPO_ROOT = Path(__file__).resolve().parents[2]


def claude_md_files(root: Path) -> list[str]:
    """Every ``CLAUDE.md`` under ``root`` that git does not ignore, relative."""
    return sorted(
        path.relative_to(root).as_posix()
        for path in tracked_paths(root, "*CLAUDE.md")
        if path.name == "CLAUDE.md"
    )


@pytest.mark.unit
def test_the_project_instructions_are_in_agents_md() -> None:
    agents_md = REPO_ROOT / "AGENTS.md"
    assert agents_md.is_file(), "the project instructions file AGENTS.md is missing"
    assert "## Project Overview" in agents_md.read_text(encoding="utf-8")


@pytest.mark.unit
def test_no_claude_md_exists() -> None:
    found = claude_md_files(REPO_ROOT)
    assert not found, (
        f"{found}: Claude Code reads only CLAUDE.md when it exists, so AGENTS.md "
        f"stops loading for every session at or below that directory. Put the "
        f"instructions in AGENTS.md instead."
    )


@pytest.mark.unit
@pytest.mark.parametrize("git_checkout", [True, False], ids=["git", "no-git"])
def test_a_nested_claude_md_is_found(tmp_path: Path, git_checkout: bool) -> None:
    """The discovery above must reach a subdirectory, or the gate passes vacuously.

    Both paths of ``tracked_paths`` are covered: ``git ls-files`` in a checkout,
    which is the path the real assertion takes, and the walk without one.
    """
    if git_checkout:
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # noqa: S603, S607
    (tmp_path / "sub").mkdir()
    (tmp_path / "CLAUDE.md").write_text("x\n")
    (tmp_path / "sub" / "CLAUDE.md").write_text("x\n")
    (tmp_path / "NOTCLAUDE.md").write_text("x\n")

    assert claude_md_files(tmp_path) == ["CLAUDE.md", "sub/CLAUDE.md"]
