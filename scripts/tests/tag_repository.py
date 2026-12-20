# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Throwaway tagged git repositories for the release-tag walks.

``scripts/upgrade_neutraliser_targets.py`` and ``scripts/feature_upgrade_neutraliser.py``
read every release tag's templates. Their tests build a repository here so the walk
is exercised in every clone, including a CI clone that fetches no tags, and
:func:`drop_object` removes the object a tag points at, which is the clone shape
where a git failure could otherwise read as "nothing at this tag" (#2758).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

#: The fixture's own git calls read no global or system configuration, so a
#: developer's ``tag.gpgSign``, hooks or templates cannot change what is built.
ISOLATED_GIT = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def git_in(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        env=ISOLATED_GIT,
    ).stdout


def tagged_repo(
    tmp_path: Path, releases: list[tuple[list[str], dict[str, str]]]
) -> Path:
    """A throwaway repository with one commit per ``(tags, {path: text})`` release.

    ``core.hooksPath`` points at an empty directory so a machine-wide hook runner
    cannot act on these commits."""
    repo = tmp_path / "repo"
    repo.mkdir()
    hooks = tmp_path / "empty-hooks"
    hooks.mkdir()
    git_in(repo, "init", "-q")
    git_in(repo, "config", "core.hooksPath", str(hooks))
    git_in(repo, "config", "user.email", "dev@example.invalid")
    git_in(repo, "config", "user.name", "dev")
    git_in(repo, "config", "commit.gpgsign", "false")
    git_in(repo, "config", "tag.gpgSign", "false")
    for index, (tags, files) in enumerate(releases):
        for path, text in files.items():
            target = repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        git_in(repo, "add", "-A")
        git_in(repo, "commit", "-q", "--allow-empty", "-m", f"release {index}")
        for tag in tags:
            git_in(repo, "tag", tag)
    return repo


def drop_object(repo: Path, revision: str) -> str:
    """Delete the loose object ``revision`` names, leaving every ref in place.

    The repository then lists the tag but cannot read it, as a partial clone with no
    access to its promisor or a damaged object store does. Returns the object id."""
    object_id = git_in(repo, "rev-parse", revision).strip()
    loose = repo / ".git" / "objects" / object_id[:2] / object_id[2:]
    assert loose.is_file(), f"{revision} ({object_id}) is not a loose object"
    loose.chmod(0o644)
    loose.unlink()
    return object_id
