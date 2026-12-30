# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Licence texts taken from a component's public repository, for what ships none.

Some components reach a published artifact with no licence text of their own: the
packages pip vendors in AWS's Python runtime, the Go modules linked into AWS's
``aws-lambda-rie``, Maven artifacts shaded into a jar, a binary copied from a
pinned image, an npm package published without its licence file. For each of
them the project keeps the licence file of the component's public repository, at
the version the artifact holds, in a registry checked in beside this module
(``upstream/index.json`` and ``upstream/texts/``; the web UI's is
``src/ui/notices/upstream/``, which its build reads too). An entry records the
component's kind, name and version, the licence, the repository, and for each
file the address it was taken from and its SHA-256.

Where a component's repository holds no licence file for that version, the texts
come from what the component's author states instead, and the entry's
``textNote`` says so in place of the default sentence: for an npm package, the
licence section of its README and the standard text of the licence its
``package.json`` names, from the SPDX License List. An entry can also name a
group of data files (model weights) whose image states no terms beside them, and
then removes the image's note that no terms are stated.

An entry applies only to the exact name and version it names (a Python name is
compared after normalising it), so a new version is a blocker again until its
licence is added; a version-less entry names a binary, a class tree with no Maven
metadata or a group of data files by the name it is listed under. A component the
scan recognised as one of a class names its entry in ``registry_name``: every GCC
runtime library under the GCC Runtime Library Exception that a wheel bundles is
attributed by the entry ``GCC runtime library``.

An entry supplies the licence only when the component declares none or one the
notice cannot classify, and its texts only when the component carries none.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from . import layers, licences
from .images import DATA_TERMS_NOT_STATED, Component

#: The registry for the published images.
IMAGES_REGISTRY = Path(__file__).with_name("upstream")


class RegistryError(Exception):
    """The registry cannot be read, or a file's bytes differ from its SHA-256."""


@dataclass(frozen=True)
class Entry:
    kind: str
    name: str
    version: str
    licence: str
    address: str
    #: ``(source address, text)`` for each file.
    files: tuple[tuple[str, str], ...]
    note: str = ""
    #: Where the texts come from, when that is not the component's public repository
    #: at this version (an npm package's README, the SPDX License List).
    text_note: str = ""


def _key(kind: str, name: str) -> str:
    if kind == "python":
        return re.sub(r"[-_.]+", "-", name).lower()
    return name


def load(directory: Path) -> dict[tuple[str, str, str], Entry]:
    """The entries of the registry in ``directory`` (none when it has no index)."""
    index = Path(directory) / "index.json"
    if not index.is_file():
        return {}
    try:
        document = json.loads(index.read_text(encoding="utf-8"))
    except ValueError as error:
        raise RegistryError(f"{index} is not JSON: {error}") from None
    if document.get("schemaVersion") != 1:
        raise RegistryError(f"{index} is not schema version 1")
    entries: dict[tuple[str, str, str], Entry] = {}
    for item in document.get("components") or []:
        files = []
        for record in item.get("files") or []:
            path = Path(directory) / record["file"]
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != record["sha256"]:
                raise RegistryError(f"{path} differs from the SHA-256 {index} records")
            files.append((record["source"], data.decode("utf-8")))
        if not files:
            raise RegistryError(
                f"{index}: {item['name']} {item['version']} has no file"
            )
        entry = Entry(
            item["kind"],
            item["name"],
            item["version"],
            item["licence"],
            item.get("address", ""),
            tuple(files),
            item.get("note", ""),
            item.get("textNote", ""),
        )
        entries[(entry.kind, _key(entry.kind, entry.name), entry.version)] = entry
    return entries


def apply(
    components: Iterable[Component],
    texts: dict[str, str],
    entries: dict[tuple[str, str, str], Entry],
) -> None:
    """Give each component the registry names its licence and texts, in place."""
    for component in components:
        name = component.registry_name or component.name
        entry = entries.get(
            (component.kind, _key(component.kind, name), component.version)
        )
        if entry is None:
            continue
        undetermined = set(licences.families(component.declared)) & {
            licences.NOT_DECLARED,
            licences.UNRECOGNISED,
        }
        if not component.declared or undetermined:
            component.declared = entry.licence
            component.declared_from = "upstream"
        if not component.texts:
            for _source, text in entry.files:
                digest = layers.text_digest(text)
                texts[digest] = text
                component.texts.add(digest)
            sources = ", ".join(source for source, _ in entry.files)
            lead = entry.text_note or (
                "the artifact carries no licence text for it; the text is from its "
                "public repository at this version"
            )
            component.notes.append(f"{lead} ({sources})")
            # The registry now states the terms the image left unstated.
            if DATA_TERMS_NOT_STATED in component.notes:
                component.notes.remove(DATA_TERMS_NOT_STATED)
        if entry.note and entry.note not in component.notes:
            component.notes.append(entry.note)
        if not component.homepage and entry.address:
            component.homepage = entry.address
        if "not identified" in component.notes:
            component.notes.remove("not identified")
