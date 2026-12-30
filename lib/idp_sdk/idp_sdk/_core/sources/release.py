# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The publish step: check a publish's image layouts, then upload their sources.

``idp-cli publish`` and ``idp-feature-cli publish`` both call
:func:`publish_release_sources` once the images are built and before anything that
names them is uploaded. The images are checked first (:mod:`.detect`), so an image
holding a component the spec does not list, or lacking a licence file or its
``SOURCES.txt``, stops the publish before any upload; then the sources of the
packages the images hold are fetched, checked and uploaded (:mod:`.collect`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path

from ..images import settings as image_settings
from ..images.sources_spec import SourcesError, Spec, load_spec
from . import collect, detect


def base_names(project_dir: str | Path) -> dict:
    """``{digest: lock entry name}`` of ``images/base-images.lock.json``."""
    try:
        lock = image_settings.load_lock(Path(project_dir))
    except image_settings.SettingsError as error:
        raise SourcesError(str(error)) from None
    return {ref.digest: name for name, ref in lock.items()}


def check_layouts(
    project_dir: str | Path,
    layouts: Iterable[Path],
    cache_dir: Path,
    notices: bool = True,
) -> tuple:
    """``(spec, images)`` of the layouts, or :class:`SourcesError` naming every problem.

    ``notices=False`` leaves out the files the image build adds, for the layout of a
    release published before it added them.
    """
    spec = load_spec(project_dir)
    bases = base_names(project_dir)
    images: list = []
    try:
        for layout in layouts:
            images += detect.layout_images(
                Path(layout), spec, bases, Path(cache_dir) / "scans"
            )
    except detect.ScanError as error:
        raise SourcesError(str(error)) from None
    problems = detect.check_images(spec, images, notices)
    if problems:
        raise SourcesError(
            f"{len(problems)} problem(s) with the images' third-party sources:\n  "
            + "\n  ".join(problems)
        )
    return spec, images


def publish_release_sources(
    s3,
    bucket: str,
    prefix_and_version: str,
    project_dir: str | Path,
    layouts: Iterable[Path],
    cache_dir: Path,
    version: str,
    *,
    log: Callable[[str], None] = lambda _line: None,
    upload_extra: dict | None = None,
    fetch: collect.Fetch | None = None,
) -> collect.PublishedSources | None:
    """Check the layouts and upload the sources of what their images hold.

    ``None`` when no image holds a package of the spec (nothing to publish).
    """
    spec: Spec
    spec, images = check_layouts(project_dir, layouts, cache_dir)
    packages = detect.held_packages(spec, images)
    if not packages:
        log("sources: no image holds a component of third-party-sources.json")
        return None
    return collect.publish_sources(
        s3,
        bucket,
        prefix_and_version,
        spec,
        packages,
        Path(cache_dir) / "downloads",
        version,
        fetch=fetch,
        log=log,
        upload_extra=upload_extra,
    )
