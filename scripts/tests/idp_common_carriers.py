# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Which image functions carry ``idp_common``, read the way the image build reads it.

A zip function gets ``idp_common`` from an ``IDPCommon*`` Lambda layer, and the
guards that check a function can import what it imports
(``scripts/sdlc/tests/test_resolver_layer_coverage.py``,
``scripts/tests/test_resolver_log_sanitizer.py``) read the layer references for that.
A container image has no layers: it carries ``idp_common`` because its
``requirements.txt`` names ``lib/idp_common_pkg`` by path, which the publish build
turns into the package's own layer in the image.

This module answers the image half for those guards. It takes the image functions
from ``scripts/image_inventory.py`` (the canonical reader of ``Metadata.IdpImage``)
and parses each source directory's ``requirements.txt`` with the build's own parser
(``idp_sdk/_core/images/requirements.py``, loaded by path; it imports only the
standard library), so a guard and the build cannot disagree about whether an image
carries the library. A requirements file the build would refuse is reported as an
error rather than read as "carries nothing".
"""

from __future__ import annotations

import functools
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
_REQUIREMENTS = (
    REPO_ROOT / "lib" / "idp_sdk" / "idp_sdk" / "_core" / "images" / "requirements.py"
)
IDP_COMMON_DIRECTORY = "lib/idp_common_pkg"


def _load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


@functools.lru_cache(maxsize=1)
def _requirements_module() -> ModuleType:
    return _load(_REQUIREMENTS, "_idp_image_requirements_for_gates")


@functools.lru_cache(maxsize=1)
def _inventory_module() -> ModuleType:
    scripts = str(REPO_ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import image_inventory  # noqa: PLC0415 - on the path only from here

    return image_inventory


def function_code_dir(template: str, resource: dict) -> Path | None:
    """A function's code directory, from its ``CodeUri`` or its image's source.

    ``scripts/image_inventory.function_code_dir``, re-exported here so a guard in
    this directory reaches it with one import. ``template`` is repository-relative.
    """
    return _inventory_module().function_code_dir(template, resource, REPO_ROOT)


def first_party_directories(source: str, root: Path = REPO_ROOT) -> set[str]:
    """The ``lib/<directory>`` packages an image built from ``source`` installs.

    Read with the build's own parser, so a path the build would refuse raises here.
    """
    requirements = _requirements_module().read_requirements(root, source)
    return {package.directory for package in requirements.first_party}


def idp_common_extras(source: str, root: Path = REPO_ROOT) -> tuple[str, ...] | None:
    """The ``idp_common`` extras an image built from ``source`` installs, or None.

    ``source`` is repository-relative (``Metadata.IdpImage.source``). ``None`` means
    the image does not carry ``idp_common`` at all; ``()`` means it carries the core
    package with no extras.
    """
    requirements = _requirements_module().read_requirements(root, source)
    for package in requirements.first_party:
        if package.directory == IDP_COMMON_DIRECTORY:
            return package.extras
    return None


@functools.lru_cache(maxsize=1)
def image_function_sources() -> tuple[tuple[str, str, str], ...]:
    """``(template, logical id, source)`` for every digest-form image function."""
    inventory = _inventory_module().repository_inventory()
    return tuple(
        (record.template, record.logical_id, record.source)
        for record in inventory.functions
        if record.packaging == "image"
        and record.image_form == "digest"
        and record.source
    )


@functools.lru_cache(maxsize=1)
def image_sources_carrying_idp_common() -> dict[Path, tuple[str, ...]]:
    """Resolved source directory -> extras, for each image that carries idp_common."""
    found: dict[Path, tuple[str, ...]] = {}
    for _template, _logical_id, source in image_function_sources():
        extras = idp_common_extras(source)
        if extras is not None:
            found[(REPO_ROOT / source).resolve()] = extras
    return found
