# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Where a template's Lambda function keeps its code, whichever way it is packaged.

Many gates here read a function's own source (to find what it imports, logs, sends or
constructs), and they used to locate it by ``CodeUri``. A function converted to a
container image has no ``CodeUri``: its source directory is ``Metadata.IdpImage.source``,
which ``scripts/image_inventory.py`` reads and the publisher builds from. Each gate
asks here instead, so both shapes resolve the same way and a converted function does
not silently drop out of a derivation.

The two shapes are relative to different things: ``CodeUri`` to the template's own
directory (that is how SAM reads it), ``Metadata.IdpImage.source`` to the repository
root (that is how the image build reads it).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_IMAGE_HANDLER = "index.handler"


def image_source(resource: Mapping[str, Any]) -> Optional[str]:
    """``Metadata.IdpImage.source``, the repository-relative directory, or None."""
    metadata = resource.get("Metadata") if isinstance(resource, Mapping) else None
    image = metadata.get("IdpImage") if isinstance(metadata, Mapping) else None
    source = image.get("source") if isinstance(image, Mapping) else None
    if isinstance(source, str) and source.strip():
        return source.strip().removeprefix("./").rstrip("/")
    return None


def code_dir(
    template: str | Path, resource: Mapping[str, Any], root: Path = REPO_ROOT
) -> Optional[Path]:
    """The directory a function's code comes from, or None when it has none.

    ``template`` is the template's path, absolute or relative to ``root``. Inline code
    and an ``ImageUri`` with no ``Metadata.IdpImage`` give None.
    """
    properties = resource.get("Properties") or {}
    code_uri = properties.get("CodeUri") if isinstance(properties, Mapping) else None
    if isinstance(code_uri, str):
        base = Path(template)
        base = (base if base.is_absolute() else root / base).parent
        return (base / code_uri).resolve()
    source = image_source(resource)
    if source is not None:
        return (root / source).resolve()
    return None


def code_dir_text(resource: Mapping[str, Any]) -> Optional[str]:
    """The packaging spelling itself: ``CodeUri`` if set, else the image source.

    For a gate that matches or reports the spelled path rather than resolving it.
    """
    properties = resource.get("Properties") or {}
    code_uri = properties.get("CodeUri") if isinstance(properties, Mapping) else None
    if isinstance(code_uri, str):
        return code_uri
    return image_source(resource)


def handler(resource: Mapping[str, Any]) -> Optional[str]:
    """``Handler`` for a zip function; for an image, ``ImageConfig.Command[0]`` or the
    recipe's default ``index.handler``."""
    properties = resource.get("Properties") or {}
    if not isinstance(properties, Mapping):
        return None
    if isinstance(properties.get("Handler"), str):
        return properties["Handler"]
    if properties.get("PackageType") == "Image" and image_source(resource):
        config = properties.get("ImageConfig")
        command = config.get("Command") if isinstance(config, Mapping) else None
        if isinstance(command, list) and command and isinstance(command[0], str):
            return command[0]
        return DEFAULT_IMAGE_HANDLER
    return None
