# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A vendored npm tarball must be byte-identical to the one its lockfile pins.

Some dependencies are committed to this repository as npm tarballs and declared as
``file:`` dependencies, because the registry does not serve the build we need: the
Web UI's ``xlsx`` is the SheetJS 0.20.2 build published on ``cdn.sheetjs.com``,
which no npm mirror carries, so it lives at ``src/ui/vendor/xlsx-0.20.2.tgz``.

``package-lock.json`` records an ``integrity`` hash for such an entry, but npm does
not check it for a ``file:`` tarball: measured with npm 12.2.3, ``npm ci`` installs a
tarball whose SHA-512 differs from the lockfile's ``integrity`` with exit 0 and no
warning. So the property a URL dependency had for free (the bytes installed are the
bytes the lockfile names) is enforced here instead, over every tracked lockfile:

* every ``file:...tgz`` entry has an ``integrity`` value, points at a file inside the
  repository that git tracks (or would track), and that file's SHA-512 equals the
  recorded ``integrity``;
* every ``.tgz`` file in the tree is one such entry's target, so a tarball cannot be
  committed beside a lockfile that does not pin it.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path, PurePosixPath

import gate_premises
import pytest

REPO_ROOT = gate_premises.REPO_ROOT


def sri_sha512(path: Path) -> str:
    """The Subresource Integrity string npm writes for ``path``'s bytes."""
    digest = hashlib.sha512(path.read_bytes()).digest()
    return "sha512-" + base64.b64encode(digest).decode("ascii")


def vendored_entries() -> list[tuple[str, str, str, str | None]]:
    """``(lockfile, package key, tarball path, integrity)`` for each ``file:`` tarball.

    The tarball path is repo-relative and POSIX; ``resolved`` is relative to the
    directory holding the lockfile, which is how npm reads it.
    """
    entries = []
    for lockfile in gate_premises.tracked_files(
        "*package-lock.json", include_untracked=True
    ):
        data = json.loads((REPO_ROOT / lockfile).read_text(encoding="utf-8"))
        for key, meta in (data.get("packages") or {}).items():
            resolved = (meta or {}).get("resolved") or ""
            if not (resolved.startswith("file:") and resolved.endswith(".tgz")):
                continue
            target = PurePosixPath(lockfile).parent / resolved[len("file:") :]
            entries.append((lockfile, key, str(target), meta.get("integrity")))
    return entries


ENTRIES = vendored_entries()


def test_the_discovery_finds_the_ui_xlsx_tarball():
    """Non-vacuity: the walk reaches the one vendored tarball known to exist.

    If ``xlsx`` stops being vendored, delete this test along with the tarball; the
    two checks below then cover whatever is vendored next.
    """
    assert (
        "src/ui/package-lock.json",
        "node_modules/xlsx",
        "src/ui/vendor/xlsx-0.20.2.tgz",
    ) in [(lock, key, target) for lock, key, target, _ in ENTRIES]


@pytest.mark.parametrize(
    ("lockfile", "key", "target", "integrity"),
    ENTRIES,
    ids=[f"{lock}:{key}" for lock, key, _, _ in ENTRIES],
)
def test_vendored_tarball_matches_its_lockfile_integrity(
    lockfile, key, target, integrity
):
    assert integrity, f"{lockfile} records no integrity for {key} ({target})"
    path = (REPO_ROOT / target).resolve()
    assert path.is_relative_to(REPO_ROOT), f"{lockfile}: {key} escapes the repository"
    assert gate_premises.tracked_files(target, include_untracked=True) == (target,), (
        f"{target} ({lockfile}: {key}) is missing or gitignored, so a checkout "
        "would not contain it"
    )
    actual = sri_sha512(path)
    assert actual == integrity, (
        f"{target} does not match {lockfile}'s integrity for {key}. npm does not "
        f"check this for a file: tarball, so nothing else will notice.\n"
        f"  lockfile: {integrity}\n  file:     {actual}"
    )


def test_every_tracked_tarball_is_pinned_by_a_lockfile():
    """Universe closure: no ``.tgz`` sits in the tree unpinned."""
    pinned = {target for _, _, target, _ in ENTRIES}
    unpinned = [
        p
        for p in gate_premises.tracked_files("*.tgz", include_untracked=True)
        if p not in pinned
    ]
    assert not unpinned, (
        f"tarballs no package-lock.json pins as a file: dependency: {unpinned}"
    )


def test_the_hash_check_goes_red_on_different_bytes(tmp_path):
    """The comparison above is not vacuous: one changed byte changes the value."""
    original = REPO_ROOT / "src/ui/vendor/xlsx-0.20.2.tgz"
    tampered = tmp_path / "xlsx-0.20.2.tgz"
    data = bytearray(original.read_bytes())
    data[-1] ^= 0x01
    tampered.write_bytes(bytes(data))
    assert sri_sha512(tampered) != sri_sha512(original)
