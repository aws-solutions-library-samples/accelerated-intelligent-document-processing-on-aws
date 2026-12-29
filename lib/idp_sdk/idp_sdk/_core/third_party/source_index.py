# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Read the release's source bundle index and match it to the notice's components.

A release publishes the source of the components whose licences ask for it under
``<prefix>/<version>/source/``, with ``source/index.json`` naming which archive is
for which component (``idp_sdk/_core/source_bundle.py`` writes both). The notice
does not list those archives by hand: for each component it finds the index entry
that is for it, and prints that entry's key. The index format this reads:

.. code-block:: json

    {"schemaVersion": 1, "imagesJsonSha256": "<hex>",
     "components": [{"kind": "python-distribution", "component": "certifi",
                     "version": "2026.11.20", "licence": "MPL-2.0",
                     "images": ["..."], "foundAt": ["<path in the image>", "..."],
                     "source": {"key": "source/<upstream>/<file>", "sha256": "<hex>",
                                "upstreamUrl": "https://..."}}]}

An entry matches a component by kind, name and version (a Python distribution by
its normalised name, a Java library by ``group:artifact``, the Java runtime by its
version), or by a path the entry lists in ``foundAt`` that is where the notice found
the component. A component that has a source obligation and no entry is reported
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
class SourceEntry:
    kind: str
    name: str
    version: str
    licence: str
    key: str
    sha256: str
    upstream_url: str
    found_at: tuple[str, ...]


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
        source = item.get("source") or {}
        if not isinstance(source, dict) or not source.get("key"):
            raise SourceIndexError(f"a source index entry names no archive: {item!r}")
        entries.append(
            SourceEntry(
                kind=str(item.get("kind") or ""),
                name=str(item.get("component") or ""),
                version=str(item.get("version") or ""),
                licence=str(item.get("licence") or ""),
                key=str(source["key"]),
                sha256=str(source.get("sha256") or ""),
                upstream_url=str(source.get("upstreamUrl") or ""),
                found_at=tuple(
                    str(path).lstrip("/") for path in item.get("foundAt") or []
                ),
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
    if entry.version and component.version and entry.version != component.version:
        return False
    if component.kind == "python" and entry.kind == "python-distribution":
        return _canonical(entry.name) == _canonical(component.name)
    if component.kind == "maven" and entry.kind.endswith("java-library"):
        return entry.name == component.name
    if component.kind == "runtime" and entry.kind == "java-runtime":
        return component.name.startswith("Java runtime")
    return bool(_paths(component) & set(entry.found_at))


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
    return found, [e for n, e in enumerate(entries) if n not in used]


def describe(entry: SourceEntry) -> str:
    sha = f", SHA-256 {entry.sha256}" if entry.sha256 else ""
    return f"{entry.key}{sha}"


def as_json(entry: SourceEntry) -> dict[str, Any]:
    return {
        "key": entry.key,
        "sha256": entry.sha256,
        "upstreamUrl": entry.upstream_url,
        "indexComponent": entry.name,
        "indexKind": entry.kind,
    }
