# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The local OCI image layout every image is exported into, and ``images.json``.

One layout holds every image the publish builds::

    oci-layout          {"imageLayoutVersion": "1.0.0"}
    index.json          one descriptor per image, named by key
    blobs/sha256/<hex>  every manifest, config and layer, stored once
    images.json         the image list (the contract in ``idp_sdk/_core/oci_ecr.py``)

Blobs are content-addressed, so an ``idp_common`` layer shared by a hundred images,
or a base image layer shared by all of them, is one file. Each blob is hashed as it
is written and refused if its bytes do not match its name.

``images.json`` holds nothing that depends on where or when the build ran (no paths,
times or durations), so two builds of the same tree give the same file byte for
byte; that is the reproducibility property the build is accepted on.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .tools import BuildError

IMAGES_MANIFEST = "images.json"
IMAGES_SCHEMA_VERSION = 1
PLATFORM = "linux/arm64"
_INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)
#: The bytes CPython 3.12 starts every ``.pyc`` with (magic number 3531).
PYC_MAGIC_312 = (3531).to_bytes(2, "little") + b"\r\n"
#: PEP 552 flags word: bit 0 hash-based, bit 1 check_source. Unchecked-hash is 1.
PYC_FLAGS_UNCHECKED_HASH = 1


@dataclass(frozen=True)
class Manifest:
    digest: str
    media_type: str
    size: int
    config: str
    layers: tuple[tuple[str, int], ...]

    def blobs(self) -> list[str]:
        return [self.digest, self.config, *(d for d, _ in self.layers)]


class Store:
    """A local OCI image layout under ``root``."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.blob_dir = self.root / "blobs" / "sha256"

    def init(self) -> None:
        self.blob_dir.mkdir(parents=True, exist_ok=True)
        layout = self.root / "oci-layout"
        if not layout.is_file():
            layout.write_text('{"imageLayoutVersion":"1.0.0"}', encoding="utf-8")

    def blob_path(self, digest: str) -> Path:
        algorithm, _, hexdigest = digest.partition(":")
        if algorithm != "sha256" or len(hexdigest) != 64:
            raise BuildError(f"unsupported digest {digest!r}")
        return self.blob_dir / hexdigest

    def has(self, digest: str) -> bool:
        return self.blob_path(digest).is_file()

    def read(self, digest: str) -> bytes:
        return self.blob_path(digest).read_bytes()

    def put(self, digest: str, stream: io.BufferedIOBase) -> None:
        """Store a blob from a stream unless present, checking its digest."""
        final = self.blob_path(digest)
        if final.is_file():
            return
        tmp = final.with_name(f".{final.name}.{os.getpid()}.{id(stream)}")
        hasher = hashlib.sha256()
        with open(tmp, "wb") as out:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                hasher.update(chunk)
                out.write(chunk)
        if f"sha256:{hasher.hexdigest()}" != digest:
            tmp.unlink()
            raise BuildError(f"blob {digest} does not hash to its name")
        os.replace(tmp, final)

    def manifest(self, digest: str) -> Manifest:
        raw = self.read(digest)
        data = json.loads(raw)
        return Manifest(
            digest=digest,
            media_type=data.get(
                "mediaType", "application/vnd.oci.image.manifest.v1+json"
            ),
            size=len(raw),
            config=data["config"]["digest"],
            layers=tuple((layer["digest"], layer["size"]) for layer in data["layers"]),
        )

    def complete(self, manifest_digest: str) -> bool:
        """Whether the manifest and every blob it names are present."""
        if not self.has(manifest_digest):
            return False
        try:
            return all(self.has(d) for d in self.manifest(manifest_digest).blobs())
        except (ValueError, KeyError, OSError):
            return False

    def import_oci_tar(self, tar_path: Path) -> Manifest:
        """Merge one exported OCI tarball; return its single arm64 image manifest."""
        with tarfile.open(tar_path) as archive:
            index = json.load(_member(archive, "index.json"))
            descriptors = index.get("manifests") or []
            if len(descriptors) != 1:
                raise BuildError(
                    f"{tar_path.name}: expected one image, found {len(descriptors)}"
                )
            descriptor = descriptors[0]
            raw = _member(archive, _blob_name(descriptor["digest"])).read()
            if descriptor.get("mediaType") in _INDEX_TYPES:
                children = [
                    m
                    for m in json.loads(raw).get("manifests", [])
                    if (m.get("platform") or {}).get("architecture") == "arm64"
                ]
                if len(children) != 1:
                    raise BuildError(f"{tar_path.name}: no single arm64 manifest")
                descriptor = children[0]
                raw = _member(archive, _blob_name(descriptor["digest"])).read()
            data = json.loads(raw)
            for digest in [
                descriptor["digest"],
                data["config"]["digest"],
                *(layer["digest"] for layer in data["layers"]),
            ]:
                self.put(digest, _member(archive, _blob_name(digest)))
        return self.manifest(descriptor["digest"])

    def write_index(self, records: Iterable[dict]) -> None:
        """``index.json``: one descriptor per image, annotated with its key."""
        manifests = [
            {
                "mediaType": r["mediaType"],
                "digest": r["digest"],
                "size": r["size"],
                "annotations": {"org.opencontainers.image.ref.name": r["key"]},
                "platform": {"architecture": "arm64", "os": "linux"},
            }
            for r in sorted(records, key=lambda r: r["key"])
        ]
        _atomic_json(
            self.root / "index.json",
            {
                "schemaVersion": 2,
                "mediaType": "application/vnd.oci.image.index.v1+json",
                "manifests": manifests,
            },
        )

    def write_images_manifest(self, records: Iterable[dict]) -> Path:
        path = self.root / IMAGES_MANIFEST
        _atomic_json(
            path,
            {
                "schemaVersion": IMAGES_SCHEMA_VERSION,
                "images": sorted(records, key=lambda r: r["key"]),
            },
        )
        return path

    def prune(self, keep: Iterable[str]) -> int:
        """Delete every blob no listed manifest names; return how many."""
        wanted = set()
        for digest in keep:
            wanted.update(self.manifest(digest).blobs())
        removed = 0
        for path in self.blob_dir.iterdir():
            if f"sha256:{path.name}" not in wanted:
                path.unlink()
                removed += 1
        return removed

    def size(self) -> int:
        return sum(p.stat().st_size for p in self.blob_dir.iterdir() if p.is_file())


def _blob_name(digest: str) -> str:
    return "blobs/sha256/" + digest.split(":", 1)[1]


def _member(archive: tarfile.TarFile, name: str):
    handle = archive.extractfile(name)
    if handle is None:
        raise BuildError(f"the exported image has no {name}")
    return handle


def _atomic_json(path: Path, data: object) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


# --------------------------------------------------------------------------- #
# Reading an image back: the bytecode check
# --------------------------------------------------------------------------- #


def task_files(
    store: Store, manifest_digest: str, root: str = "var/task/"
) -> dict[str, bytes | None]:
    """``{path: first 16 bytes or None}`` for every file under ``root`` in the image.

    Layers are applied in order, so a later layer's file replaces an earlier one's.
    Only ``.pyc`` headers are read; other files map to ``None``.
    """
    files: dict[str, bytes | None] = {}
    for digest, _ in store.manifest(manifest_digest).layers:
        with (
            gzip.open(store.blob_path(digest)) as raw,
            tarfile.open(fileobj=raw, mode="r|") as layer,
        ):
            for member in layer:
                name = member.name.lstrip("./")
                if not name.startswith(root) or not member.isfile():
                    continue
                if name.endswith(".pyc"):
                    handle = layer.extractfile(member)
                    files[name] = handle.read(16) if handle else b""
                else:
                    files[name] = None
    return files


def bytecode_findings(files: dict[str, bytes | None]) -> list[str]:
    """Every ``.py`` without an unchecked-hash CPython 3.12 ``.pyc``, as messages."""
    findings: list[str] = []
    for name in sorted(files):
        if not name.endswith(".py"):
            continue
        directory, _, filename = name.rpartition("/")
        pyc = f"{directory}/__pycache__/{filename[:-3]}.cpython-312.pyc"
        header = files.get(pyc)
        if header is None:
            findings.append(f"{name}: no {pyc.rsplit('/', 1)[1]}")
        elif header[:4] != PYC_MAGIC_312:
            findings.append(f"{name}: .pyc magic {header[:4]!r} is not CPython 3.12")
        elif int.from_bytes(header[4:8], "little") != PYC_FLAGS_UNCHECKED_HASH:
            findings.append(
                f"{name}: .pyc flags {int.from_bytes(header[4:8], 'little')} are not "
                "unchecked-hash (1)"
            )
    return findings
