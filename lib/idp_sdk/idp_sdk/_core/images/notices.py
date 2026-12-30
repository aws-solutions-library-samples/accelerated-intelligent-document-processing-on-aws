# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The notice files every image of a base image's group carries.

``third-party-sources.json`` (``idp_sdk/_core/sources``) groups the images by the
pinned base image they are built ``FROM``: a lock entry, or the digest a
``dockerfile`` recipe pins inline. Every image of a group gets one more
layer, from the named context ``notices`` (``idp-notices`` in a ``dockerfile``
recipe), holding ``/usr/share/doc/idp/SOURCES.txt`` and the licence files the base
image's own components lack (gdbm's and libxcrypt's, copied unmodified from their
Amazon Linux 2023 source RPMs), each checked against the SHA-256 the spec pins.
The layer only adds files: the base image's rpm database and package manager are
left as they are, so ``rpm -qa`` in an image lists its packages.

The layer's bytes depend only on the spec and the licence copies, so it is the same
in every image of a group, and its content hash is part of each image's cache key.
A checkout without ``third-party-sources.json`` adds no layer; the publish's check
(``sources.detect``) then refuses the images.
"""

from __future__ import annotations

import hashlib
import threading
from pathlib import Path

from . import sources_spec
from .dockerfile_build import NOTICES_CONTEXT
from .tools import BuildError, fresh_dir, key_lock, key_of, publish_dir

#: The named context of a generated recipe's notice layer.
CONTEXT = "notices"
#: The named context of a ``dockerfile`` recipe's notice layer.
DOCKERFILE_CONTEXT = NOTICES_CONTEXT
#: Bumped when the layer's layout changes, so every cache key moves.
NOTICES_VERSION = 1


def stage(files: dict, cache: Path) -> tuple:
    """``files`` (``{path in the image: bytes}``) as a tree in the cache; ``(dir, hash)``."""
    content = key_of(
        "notices",
        NOTICES_VERSION,
        sorted(
            (name, hashlib.sha256(data).hexdigest()) for name, data in files.items()
        ),
    )
    final = Path(cache) / "notices" / content
    with key_lock(f"notices:{content}"):
        if not final.is_dir():
            staging = fresh_dir(Path(cache) / "notices" / f".{content}")
            for name, data in sorted(files.items()):
                target = staging / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                target.chmod(0o644)
            for directory in sorted(p for p in staging.rglob("*") if p.is_dir()):
                directory.chmod(0o755)
            publish_dir(staging, final)
    return final, content


class Notices:
    """The notice layer of each base image's group, staged once per build."""

    def __init__(self, platform_dir: Path, cache: Path) -> None:
        self.platform_dir = Path(platform_dir)
        self.cache = Path(cache)
        self._lock = threading.Lock()
        self._trees: dict = {}
        self._spec = None
        self._loaded = False

    def _load(self):
        if not self._loaded:
            self._loaded = True
            if (self.platform_dir / sources_spec.SPEC_FILE).is_file():
                try:
                    self._spec = sources_spec.load_spec(self.platform_dir)
                except sources_spec.SourcesError as error:
                    raise BuildError(str(error)) from None
        return self._spec

    def for_base(
        self, base_lock: str | None, digest: str | None = None
    ) -> tuple | None:
        """``(dir, hash)`` of the notice layer of the images ``FROM`` ``base_lock``
        (a name in ``images/base-images.lock.json``) or, for a base pinned inline,
        ``digest``; None for no layer."""
        with self._lock:
            spec = self._load()
            if spec is None:
                return None
            group = (
                spec.group_for_base(base_lock)
                if base_lock is not None
                else spec.group_for_digest(digest)
            )
            if group is None:
                return None
            if group not in self._trees:
                try:
                    files = sources_spec.image_files(spec, group, self.platform_dir)
                except sources_spec.SourcesError as error:
                    raise BuildError(str(error)) from None
                self._trees[group] = stage(files, self.cache)
            return self._trees[group]


def with_notices(dockerfile_text: str) -> str:
    """A ``dockerfile`` recipe's Dockerfile with the notice layer in its final stage."""
    return (
        dockerfile_text.rstrip("\n")
        + "\n\n# Added by the image build (third-party-sources.json).\n"
        + f"COPY --from={DOCKERFILE_CONTEXT} . /\n"
    )
