# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Read files at a git revision, failing on every git error.

The two upgrade-neutraliser generators (``scripts/upgrade_neutraliser_targets.py``
and ``scripts/feature_upgrade_neutraliser.py``) read the templates of every release
tag. A clone can hold a tag without the objects it points at (a partial clone with
no access to its promisor, or a pruned or damaged object store), and there git
reports a failure that is easy to read as an answer: ``git show <tag>:<path>`` on a
tag whose commit is missing says ``path '<path>' exists on disk, but not in
'<tag>'``, which is the same exit status and nearly the same message as a path the
release really did not have. Read as absence, that drops neutraliser targets with
every gate green.

So every git command here raises :class:`GitError`, naming the command and git's
message, on any non-zero exit. The one absence a caller expects, a path the
revision's tree does not hold, is answered by :func:`show_at` from the tree listing
itself, after confirming the commit is present, and never from a failed ``git show``.
"""

from __future__ import annotations

import subprocess
from pathlib import Path


class GitError(RuntimeError):
    """A git command exited non-zero."""


def git(root: Path, *args: str) -> str:
    """The standard output of ``git <args>`` run in ``root``; raises on failure."""
    result = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        message = result.stderr.strip() or "(no message)"
        raise GitError(
            f"`git {' '.join(args)}` failed in {root} with exit status "
            f"{result.returncode}: {message}"
        )
    return result.stdout


def show_at(root: Path, revision: str, path: str) -> str | None:
    """The text of ``path`` at ``revision``, or None if that tree does not hold it.

    Absence is decided from the tree listing, which exits zero and prints nothing
    for a path the tree lacks. A missing commit, tree or blob raises instead: the
    commit is checked first so the error names it, and a listed path whose blob
    cannot be read fails in ``git show``. The listing is NUL-separated (``-z``)
    because otherwise git quotes a name holding a non-ASCII character or a ``"``,
    and the quoted name would not compare equal to ``path``.
    """
    git(root, "cat-file", "-e", f"{revision}^{{commit}}")
    listed = git(
        root,
        "--literal-pathspecs",
        "ls-tree",
        "-z",
        "--name-only",
        revision,
        "--",
        path,
    ).split("\0")
    if path not in listed:
        return None
    return git(root, "show", f"{revision}:{path}")
