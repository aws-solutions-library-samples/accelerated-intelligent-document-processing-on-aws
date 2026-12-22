# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The roots a path in an extension's template, requirements or ``image.json`` names.

Inside the accelerator checkout there is one root, the checkout. An extension
project outside it (``idp-feature-cli publish --platform-checkout``) has three:

* the **project directory** (the one holding ``feature.yaml``), which an
  unprefixed path is relative to;
* the **platform checkout**, which ``${IDP_PLATFORM_CHECKOUT}/<path>`` names;
* the **extension root**, which ``${IDP_EXTENSION_ROOT}/<path>`` names: the git
  repository the project is in (its top level) unless ``--extension-root`` or
  ``IDP_EXTENSION_ROOT`` says otherwise. It holds what several of the
  repository's extensions share, such as a package under ``lib/`` or a data file.

Each path must stay inside its root once links are followed. Whatever is copied
into an image from a root is what git tracks there (or would track), so an ignored
file never reaches one, and the spelling, not the location on disk, is what any
record or cache key holds, so a digest does not depend on where either repository
is checked out.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .tools import BuildError

PLATFORM_CHECKOUT_VARIABLE = "IDP_PLATFORM_CHECKOUT"
EXTENSION_ROOT_VARIABLE = "IDP_EXTENSION_ROOT"
PLATFORM_PREFIX = "${" + PLATFORM_CHECKOUT_VARIABLE + "}/"
EXTENSION_PREFIX = "${" + EXTENSION_ROOT_VARIABLE + "}/"
PREFIXES = (PLATFORM_PREFIX, EXTENSION_PREFIX)


@dataclass(frozen=True)
class Roots:
    """``source`` (the project, or the checkout in tree), and the two named roots.

    ``platform`` and ``extension`` are ``None`` inside the checkout, where neither
    prefix may be used.
    """

    source: Path
    platform: Path | None = None
    extension: Path | None = None

    @property
    def out_of_tree(self) -> bool:
        return self.platform is not None


def prefix_of(value: str) -> str | None:
    """The named-root prefix ``value`` starts with, if any."""
    return next((p for p in PREFIXES if value.startswith(p)), None)


def resolve(
    value: str, roots: Roots, where: str, what: str, kind: str = "any"
) -> tuple[Path, Path]:
    """``(absolute path, its root)`` for one spelled path; refuses what is not there.

    ``kind`` is ``directory``, ``file`` or ``any``. A ``${...}`` that is not one of
    the two prefixes is refused, as is a prefix inside the checkout.
    """
    prefix = prefix_of(value)
    if prefix is None and value.startswith("${"):
        raise BuildError(
            f"{where}: {what} {value!r}: the variables a path may start with are "
            f"{PLATFORM_PREFIX} and {EXTENSION_PREFIX}"
        )
    if prefix == PLATFORM_PREFIX:
        root, name = roots.platform, "platform checkout"
    elif prefix == EXTENSION_PREFIX:
        root, name = roots.extension, "extension root"
    else:
        root, name = (
            roots.source,
            ("extension project" if roots.out_of_tree else "checkout"),
        )
    if root is None:
        raise BuildError(
            f"{where}: {what} {value!r} names the {name}, which only an extension "
            "project outside the checkout may do; inside it, name the path relative "
            "to the checkout's root"
        )
    relative = value[len(prefix) :] if prefix else value
    rel = PurePosixPath(relative.strip())
    if not relative.strip() or rel.is_absolute() or ".." in rel.parts:
        raise BuildError(
            f"{where}: {what} {value!r} must be relative and stay inside the {name}"
        )
    base = Path(root).resolve()
    target = base / rel
    if not target.resolve().is_relative_to(base):
        raise BuildError(f"{where}: {what} {value!r} leads outside the {name}")
    present = {
        "directory": target.is_dir(),
        "file": target.is_file(),
        "any": target.exists(),
    }[kind]
    if not present:
        expected = "file or directory" if kind == "any" else kind
        raise BuildError(
            f"{where}: {what} {value!r} is not a {expected} of the {name} ({base})"
        )
    if target.is_file() and target.is_symlink():
        raise BuildError(
            f"{where}: {what} {value!r} is a link, and a link is not put in an image"
        )
    # Asked of the path the link resolves to: git cannot answer for a path beyond a
    # link, and a directory it ignores would otherwise be copied whole.
    if ignored_by_git(base, target.resolve().relative_to(base)):
        raise BuildError(
            f"{where}: {what} {value!r} is something git ignores in the {name}, and "
            "an ignored file is never put in an image"
        )
    return target, base


def ignored_by_git(root: Path, relative: PurePosixPath | Path | str) -> bool:
    """Whether git ignores ``relative`` in ``root``.

    A tree that is not in a git work tree (an unpacked archive), or a host without
    git, has no ignore rules, so nothing is ignored. Inside a work tree, an answer
    git cannot give (an error rather than "ignored" or "not ignored") counts as
    ignored, so the check never fails open.
    """
    try:
        inside = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return False
    result = subprocess.run(
        ["git", "check-ignore", "-q", "--", str(relative) or "."],
        cwd=root,
        capture_output=True,
        check=False,
    )
    return result.returncode != 1


def git_toplevel(path: Path) -> Path | None:
    """The top level of the git repository ``path`` is in, or ``None``."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=path,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    return Path(result.stdout.strip()).resolve()
