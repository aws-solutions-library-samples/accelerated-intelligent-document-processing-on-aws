# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Read the release's source bundle index and match it to the notice's components.

A release publishes the source of the components whose licences ask for it under
``<prefix>/<version>/source/``, with ``source/index.json`` naming which archive is
for which component, when the release publishes a source bundle (a separate step
of the publish; this module only reads its index). The notice
does not list those archives by hand: for each component it finds the index entry
that is for it, and prints that entry's key. The index format this reads:

.. code-block:: json

    {"schemaVersion": 1, "imagesJsonSha256": "<hex>",
     "components": [{"kind": "python-distribution", "component": "certifi",
                     "version": "2026.11.20", "licence": "MPL-2.0",
                     "images": ["..."], "foundAt": ["<path in the image>", "..."],
                     "source": [{"key": "source/<upstream>/<file>", "sha256": "<hex>",
                                 "upstreamUrl": "https://..."}]}]}

``source`` is a list of archives (one object is read as a list of one). An entry
matches a component by kind, name and version: a Python distribution by its
normalised name, an npm package by name, a Java library by ``group:artifact``, the
Java runtime by its version, a Debian package by its source package and that
source's version, an Amazon Linux package by its source rpm; or by a path the entry
lists in ``foundAt`` that is where the notice found the component (a library a wheel
bundles, a file copied outside the package manager, a provider archive). A component that has a source obligation and no entry is reported
as such, and an entry no component matches is still printed, so neither side can
hide the other's gaps.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from .images import Component

#: The index's place under the release prefix; shared with ``source_bundle``.
SOURCE_SUBPREFIX = "source"
INDEX_NAME = "index.json"
INDEX_SCHEMA = 1


class SourceIndexError(ValueError):
    """The index cannot be read as the format above."""


@dataclass(frozen=True)
class SourceArchive:
    key: str
    sha256: str
    upstream_url: str


@dataclass(frozen=True)
class SourceEntry:
    kind: str
    name: str
    version: str
    licence: str
    archives: tuple[SourceArchive, ...]
    found_at: tuple[str, ...]
    images: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        return self.archives[0].key if self.archives else ""

    @property
    def module(self) -> str:
        """The name without a version written into it (``path v1.2.3`` -> ``path``)."""
        return self.name.split(" ", 1)[0]


def index_key(prefix_and_version: str) -> str:
    return f"{prefix_and_version.strip('/')}/{SOURCE_SUBPREFIX}/{INDEX_NAME}"


def parse(raw: bytes | str) -> list[SourceEntry]:
    """The entries of an ``index.json``; refuses any other schema."""
    try:
        document = json.loads(raw)
    except ValueError as error:
        raise SourceIndexError(f"the source index is not JSON: {error}") from None
    if not isinstance(document, dict) or document.get("schemaVersion") != INDEX_SCHEMA:
        raise SourceIndexError(f"the source index is not of schema {INDEX_SCHEMA}")
    entries = []
    for item in document.get("components") or []:
        source = item.get("source")
        listed = source if isinstance(source, list) else [source] if source else []
        archives = tuple(
            SourceArchive(
                str(a["key"]),
                str(a.get("sha256") or ""),
                str(a.get("upstreamUrl") or ""),
            )
            for a in listed
            if isinstance(a, dict) and a.get("key")
        )
        if not archives or len(archives) != len(listed):  # an entry under "components"
            raise SourceIndexError(f"a source index entry names no archive: {item!r}")
        entries.append(
            SourceEntry(
                kind=str(item.get("kind") or ""),
                name=str(item.get("component") or ""),
                version=str(item.get("version") or ""),
                licence=str(item.get("licence") or ""),
                archives=archives,
                found_at=tuple(
                    str(path).lstrip("/") for path in item.get("foundAt") or []
                ),
                images=tuple(str(i) for i in item.get("images") or []),
            )
        )
    # Components the bundle identified whose licences ask for no source: no archive,
    # but a licence, for a component that declares none itself.
    for item in document.get("noSourceRequired") or []:
        name = str(item.get("component") or "")
        version = str(item.get("version") or "")
        if not version and " " in name:
            name, version = name.split(" ", 1)
        entries.append(
            SourceEntry(
                kind=str(item.get("kind") or "identified"),
                name=name,
                version=version,
                licence=str(item.get("licence") or ""),
                archives=(),
                found_at=tuple(
                    str(path).lstrip("/").split("!", 1)[0]
                    for path in item.get("foundAt") or []
                ),
                images=tuple(str(i) for i in item.get("images") or []),
            )
        )
    return entries


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _paths(component: Component) -> set[str]:
    """The image paths the notice found the component at."""
    return {
        token.lstrip("/").rstrip(";:,")
        for token in component.evidence.split()
        if token.startswith("/")
    }


def matches(entry: SourceEntry, component: Component) -> bool:
    if component.kind == "deb" and entry.kind == "debian-source-package":
        return entry.name == component.source_name and (
            not entry.version or entry.version == component.source_version
        )
    if component.kind == "rpm" and entry.kind == "amazon-linux-srpm":
        return entry.name == component.source_name and (
            not entry.version or entry.version == component.source_version
        )
    if component.kind == "go-module":
        return entry.module == component.name and (
            not entry.version
            or not component.version
            or entry.version == component.version
        )
    if component.name.startswith("Go program"):
        return False  # its modules are matched one by one
    if bool(_paths(component) & set(entry.found_at)):
        return True
    if entry.version and component.version and entry.version != component.version:
        return False
    if component.kind == "python" and entry.kind == "python-distribution":
        return _canonical(entry.name) == _canonical(component.name)
    if component.kind == "npm" and entry.kind == "npm-package":
        return entry.name == component.name
    if component.kind == "maven" and entry.kind in (
        "maven-artifact",
        "embedded-java-library",
    ):
        return entry.name == component.name
    if component.kind == "runtime" and entry.kind == "java-runtime":
        return component.name.startswith("Java runtime")
    if component.kind == "runtime" and component.name == "CPython":
        return entry.module == "CPython"
    return False


def pointers(
    components: list[Component], entries: list[SourceEntry]
) -> tuple[dict[int, list[SourceEntry]], list[SourceEntry]]:
    """``({id(component): [entries]}, entries matching no component)``."""
    found: dict[int, list[SourceEntry]] = {}
    used: set[int] = set()
    for component in components:
        for number, entry in enumerate(entries):
            if matches(entry, component):
                found.setdefault(id(component), []).append(entry)
                used.add(number)
    # A file several index entries name (a Go program's modules, a provider binary's)
    # is attributed only by name; an entry for such a file that no component matched
    # is still listed below rather than attached to the file.
    return found, [e for n, e in enumerate(entries) if n not in used]


def describe(entry: SourceEntry) -> str:
    return "; ".join(
        a.key + (f" (SHA-256 {a.sha256})" if a.sha256 else "") for a in entry.archives
    )


def as_json(entry: SourceEntry) -> dict[str, Any]:
    return {
        "archives": [
            {"key": a.key, "sha256": a.sha256, "upstreamUrl": a.upstream_url}
            for a in entry.archives
        ],
        "indexComponent": entry.name,
        "indexKind": entry.kind,
    }
