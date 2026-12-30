# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Put each image's own third-party notice inside it, at ``/usr/share/doc/idp/THIRD-PARTY-LICENSES.txt``.

The publisher calls :func:`add_image_notices` after the images are built and
before the layout is uploaded or any digest is stamped into a template. For each
image it appends one layer holding the notice of that image's components (the
same rendering as the release's notice, restricted to that image), at the place
Live Meeting Assistant's images carry theirs (``/usr/share/doc/lma/``), so a copy
of the image in a customer's own registry carries its notice with it. The image
build may write the rest of ``/usr/share/doc/idp/`` (``SOURCES.txt`` and the
licence files of the libraries AWS's Python runtime carries without one), which the
scan reads; this layer adds only the notice.

The layer is deterministic: one directory and one file, owned by root, with fixed
modes and timestamps, gzip-compressed with no name and no time in its header. So
an image whose notice text is unchanged gets the same layer, the same config and
the same manifest digest on every run. If an image already ends with a notice
layer (a layout this step has already been applied to), that layer is replaced,
not stacked. Only ``images.json``, ``index.json`` and new blobs are written; no
existing blob is changed.
"""

from __future__ import annotations

import dataclasses
import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path
from typing import Iterable

from .images import Component, ImageInventory
from .notice import IMAGE_NOTICE_PATH, Notice, build

#: The history entry that marks a notice layer, so a re-run can find and replace it.
NOTICE_HISTORY = f"idp-publish: add /{IMAGE_NOTICE_PATH}"
LAYER_MEDIA_TYPE = "application/vnd.oci.image.layer.v1.tar+gzip"
EPOCH = "1970-01-01T00:00:00Z"


def notice_layer(text: str) -> tuple[bytes, str]:
    """``(gzip-compressed layer, sha256 diff id of its tar)`` for a notice text."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        directory = tarfile.TarInfo(IMAGE_NOTICE_PATH.rsplit("/", 1)[0] + "/")
        directory.type = tarfile.DIRTYPE
        directory.mode = 0o755
        tar.addfile(directory)
        data = text.encode("utf-8")
        member = tarfile.TarInfo(IMAGE_NOTICE_PATH)
        member.size = len(data)
        member.mode = 0o644
        tar.addfile(member, io.BytesIO(data))
    tar_bytes = raw.getvalue()
    return gzip.compress(tar_bytes, compresslevel=9, mtime=0), (
        "sha256:" + hashlib.sha256(tar_bytes).hexdigest()
    )


def image_notice(
    inventory: ImageInventory,
    texts: dict[str, str],
    image: str,
    *,
    version: str,
    product: str | None = None,
    first_party_licence: str | None = None,
    first_party_address: str = "",
) -> Notice:
    """The notice of one image: the release's components, restricted to that image."""
    components: list[Component] = []
    for component in inventory.components:
        if image not in component.images:
            continue
        components.append(
            dataclasses.replace(
                component,
                images={image},
                referred_images=component.referred_images & {image},
                texts=set(component.texts),
                notes=list(component.notes),
            )
        )
    checks = [inventory.checks[image]] if image in inventory.checks else []
    return build(
        package_managers=[p for p in inventory.package_managers if p[0] == image],
        sources_lists={k: v for k, v in inventory.sources_lists.items() if k == image},
        version=version,
        components=components,
        texts=texts,
        checks=checks,
        images=[image],
        first_party=inventory.first_party,
        first_party_licence_files=inventory.first_party_licence_files.get(image, []),
        first_party_licence_claims=[
            c for c in inventory.first_party_licence_claims if c["image"] == image
        ],
        image_key=image,
        first_party_address=first_party_address,
        **({"product": product} if product else {}),
        **({"first_party_licence": first_party_licence} if first_party_licence else {}),
    )


def _blob(layout: Path, digest: str) -> bytes:
    return (layout / "blobs" / "sha256" / digest.split(":", 1)[1]).read_bytes()


def _put(layout: Path, data: bytes) -> str:
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    path = layout / "blobs" / "sha256" / digest.split(":", 1)[1]
    if not path.is_file():
        partial = path.with_name(f".{path.name}.partial")
        partial.write_bytes(data)
        partial.replace(path)
    return digest


def _canonical_json(document: object) -> bytes:
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")


def add_image_notices(
    layout_dir: Path, notices: dict[str, str], keys: Iterable[str] | None = None
) -> dict[str, str]:
    """Add each image's notice as its last layer; ``{key: new manifest digest}``.

    ``notices`` maps an image key to its notice text. Images not in it are left as
    they are.
    """
    from ..images.store import Store

    layout = Path(layout_dir)
    store = Store(layout)
    document = json.loads((layout / "images.json").read_text(encoding="utf-8"))
    records = document.get("images") or []
    wanted = set(keys) if keys is not None else set(notices)
    changed: dict[str, str] = {}
    for record in records:
        key = record["key"]
        if key not in wanted or key not in notices:
            continue
        manifest = json.loads(_blob(layout, record["digest"]))
        config = json.loads(_blob(layout, manifest["config"]["digest"]))
        config.setdefault("rootfs", {"type": "layers", "diff_ids": []}).setdefault(
            "diff_ids", []
        )
        history = config.get("history") or []
        if history and history[-1].get("created_by") == NOTICE_HISTORY:
            history.pop()
            manifest["layers"] = manifest["layers"][:-1]
            config["rootfs"]["diff_ids"] = config["rootfs"]["diff_ids"][:-1]
        layer, diff_id = notice_layer(notices[key])
        layer_digest = _put(layout, layer)
        config["rootfs"]["diff_ids"].append(diff_id)
        history.append(
            {
                "created": EPOCH,
                "created_by": NOTICE_HISTORY,
                "comment": "the third-party notice of this image",
            }
        )
        config["history"] = history
        config_bytes = _canonical_json(config)
        config_digest = _put(layout, config_bytes)
        manifest["config"] = {
            **manifest["config"],
            "digest": config_digest,
            "size": len(config_bytes),
        }
        manifest["layers"].append(
            {"mediaType": LAYER_MEDIA_TYPE, "digest": layer_digest, "size": len(layer)}
        )
        manifest_bytes = _canonical_json(manifest)
        manifest_digest = _put(layout, manifest_bytes)
        record.setdefault(
            "mediaType",
            manifest.get("mediaType", "application/vnd.oci.image.manifest.v1+json"),
        )
        record.update(
            digest=manifest_digest,
            size=len(manifest_bytes),
            config=config_digest,
            layers=[
                {"digest": d["digest"], "size": d["size"]} for d in manifest["layers"]
            ],
        )
        changed[key] = manifest_digest
    if changed:
        store.write_images_manifest(records)
        store.write_index(records)
    return changed
