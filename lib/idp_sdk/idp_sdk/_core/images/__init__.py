# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The publish-time image build: every Lambda image, arm64, into one OCI layout.

Entry points:

* :func:`build_images` with :class:`ImageSpec` records and :class:`BuildOptions`;
* :func:`specs_from_inventory` for the images the checkout's templates name;
* ``python -m idp_sdk._core.images`` for the same from a shell (``build``, which
  takes the inventory or a plan file, and ``check-bytecode``).

The modules, in build order: :mod:`.settings` (mirror flags, the pinned base images
of ``images/base-images.lock.json``), :mod:`.requirements`, :mod:`.python_build`
(wheels, locks, installs, bytecode), :mod:`.java_build` (the Maven stage),
:mod:`.recipes` (the Dockerfiles), :mod:`.engine` (BuildKit and the cache keys) and
:mod:`.store` (the layout, ``images.json``, and reading an image back).
"""

from .engine import (
    DEFAULT_BUILDER,
    BuildOptions,
    BuildReport,
    ImageSpec,
    build_images,
    bytecode_report,
    docker_available,
)
from .inventory import specs_from_inventory
from .settings import MirrorSettings, RegistryMirror, SettingsError
from .tools import BuildError

__all__ = [
    "DEFAULT_BUILDER",
    "BuildError",
    "BuildOptions",
    "BuildReport",
    "ImageSpec",
    "MirrorSettings",
    "RegistryMirror",
    "SettingsError",
    "build_images",
    "bytecode_report",
    "docker_available",
    "specs_from_inventory",
]
