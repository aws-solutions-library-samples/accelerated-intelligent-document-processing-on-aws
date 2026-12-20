# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Compile one fixed share of a tree's ``.py`` files, deterministically.

Run as a script by the bytecode interpreter (CPython 3.12), standard library only:

    python3.12 _pyc_compile.py <root> <share> <shares> <prefix>

It lists every ``.py`` under ``root`` in sorted order, takes every ``shares``-th file
starting at ``share``, and writes an unchecked-hash ``.pyc`` for each, recording the
source path as ``<prefix>/<path relative to root>`` (what ``compileall -s <root> -p
<prefix>`` does).

Why not ``compileall -j``: ``marshal`` marks an object back-referenceable
(``FLAG_REF``) when its reference count is above one as it is written, and that count
depends on what the compiling process did before. ``compileall -j`` gives files to
worker processes in no fixed order, so the same source compiled to bytes that
differed in that one flag between two builds (measured: a frozenset constant written
``0xbe`` once and ``0x3e`` the next; the code objects were equal). Loading and
re-dumping does not canonicalize it either, because the flag also decides whether a
later occurrence shares the object. A process that compiles the same files in the
same order writes the same bytes, so each share is fixed by the file list alone and
the number of shares is a constant of the build, never the host's CPU count.
"""

import os
import py_compile
import sys


def sources(root: str) -> list[str]:
    found = []
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(files):
            if name.endswith(".py"):
                found.append(os.path.relpath(os.path.join(base, name), root))
    return found


def main(root: str, share: int, shares: int, prefix: str) -> int:
    failures = []
    for relative in sources(root)[share::shares]:
        try:
            py_compile.compile(
                os.path.join(root, relative),
                dfile=prefix.rstrip("/") + "/" + relative.replace(os.sep, "/"),
                doraise=True,
                invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
            )
        except (py_compile.PyCompileError, SyntaxError, ValueError) as error:
            failures.append(f"{relative}: {error}")
    for failure in failures:
        print(failure)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]))
