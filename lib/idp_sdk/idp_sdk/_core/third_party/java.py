# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The Java components inside an image's jars, read as data.

:func:`scan_jar` records what a jar says about itself: every embedded
``META-INF/maven/**/pom.properties`` (with the licences its ``pom.xml`` declares
and its parent's coordinates), the jar's own licence files, and the name and
CRC-32 of every class. :func:`components` then turns that into components.

A shaded jar keeps a ``pom.properties`` for most of what it embeds but not for all
of it (a library can be repackaged inside another artifact, or ship without Maven
metadata). With ``repositories`` (the Maven repository the publish's jar build
resolved into, ``.aws-sam/images/work/cache/maven-repository``), every class is
matched by entry name and CRC-32 against the jars there, so a library with no
``pom.properties`` is named by the jar it came from, at the exact version whose
bytes match. A class no artifact accounts for is listed under its package as
unidentified code, never dropped. A licence missing from an artifact's own POM is
looked up through its parent POMs in the same repositories.
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

LICENCE_ENTRY = re.compile(
    r"^META-INF/(?:[^/]+/)*(LICEN[CS]E|NOTICE|COPYING)[^/]*$", re.I
)
MAX_PARENT_DEPTH = 10


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", "replace").replace("\r\n", "\n")


def _tag(xml: str, name: str) -> str:
    match = re.search(rf"<{name}>\s*([^<]+?)\s*</{name}>", xml)
    return match.group(1) if match else ""


def _strip_nested(xml: str) -> str:
    """The POM without the blocks whose ``<version>`` or ``<licenses>`` are not its own."""
    for block in (
        "dependencies",
        "dependencyManagement",
        "build",
        "profiles",
        "reporting",
        "pluginRepositories",
        "repositories",
        "parent",
    ):
        xml = re.sub(rf"<{block}>.*?</{block}>", "", xml, flags=re.S)
    return xml


def pom_licences(xml: str) -> list[str]:
    block = re.search(r"<licenses>(.*?)</licenses>", xml, re.S)
    if not block:
        return []
    return [
        re.sub(r"\s+", " ", name).strip()
        for name in re.findall(r"<name>(.*?)</name>", block.group(1), re.S)
    ]


def pom_parent(xml: str) -> tuple[str, str, str] | None:
    match = re.search(r"<parent>(.*?)</parent>", xml, re.S)
    if not match:
        return None
    body = match.group(1)
    coordinates = (
        _tag(body, "groupId"),
        _tag(body, "artifactId"),
        _tag(body, "version"),
    )
    return coordinates if all(coordinates) else None


def scan_jar(raw: bytes, path: str) -> dict[str, Any]:
    """What a jar given as bytes says about itself (see the module docstring)."""
    record: dict[str, Any] = {
        "path": path,
        "size": len(raw),
        "artifacts": [],
        "licence_texts": {},
        "classes": {},
        "readable": True,
    }
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        record["readable"] = False
        return record
    names = set(archive.namelist())
    for info in archive.infolist():
        name = info.filename
        if name.endswith(".class"):
            record["classes"][name] = info.CRC
        elif name.startswith("META-INF/maven/") and name.endswith("/pom.properties"):
            properties = {}
            for line in _text(archive.read(name)).splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    key, value = line.split("=", 1)
                    properties[key.strip()] = value.strip()
            pom_name = name[: -len("pom.properties")] + "pom.xml"
            xml = _text(archive.read(pom_name)) if pom_name in names else ""
            record["artifacts"].append(
                {
                    "groupId": properties.get("groupId", ""),
                    "artifactId": properties.get("artifactId", ""),
                    "version": properties.get("version", ""),
                    "licenses": pom_licences(_strip_nested(xml)) if xml else [],
                    "parent": list(pom_parent(xml) or ()) if xml else [],
                }
            )
        elif LICENCE_ENTRY.match(name) and not name.endswith("/"):
            record["licence_texts"][name] = _text(archive.read(name))
    return record


@dataclass
class RepositoryJar:
    group: str
    artifact: str
    version: str
    path: Path
    licence_texts: dict[str, str] = field(default_factory=dict)


class MavenRepositories:
    """The jars and POMs of local Maven repositories, indexed for matching."""

    def __init__(self, roots: Iterable[Path]):
        self.roots = [Path(root) for root in roots if Path(root).is_dir()]
        self._index: dict[tuple[str, int], list[RepositoryJar]] | None = None

    def pom(self, group: str, artifact: str, version: str) -> str:
        for root in self.roots:
            path = root.joinpath(
                *group.split("."), artifact, version, f"{artifact}-{version}.pom"
            )
            if path.is_file():
                return path.read_text(encoding="utf-8", errors="replace")
        return ""

    def jar(self, group: str, artifact: str, version: str) -> RepositoryJar | None:
        for root in self.roots:
            path = root.joinpath(
                *group.split("."), artifact, version, f"{artifact}-{version}.jar"
            )
            if path.is_file():
                return self._load(path, root)
        return None

    def resolve_licences(
        self,
        group: str,
        artifact: str,
        version: str,
        declared: list[str],
        parent: list[str],
    ) -> tuple[list[str], str]:
        """``(licences, where they were found)`` for one artifact."""
        if declared:
            return declared, "the artifact's pom.xml in the jar"
        xml = self.pom(group, artifact, version)
        if xml:
            found = pom_licences(_strip_nested(xml))
            if found:
                return found, "the artifact's POM in the build's Maven repository"
            parent = list(pom_parent(xml) or ()) or parent
        depth = 0
        while parent and depth < MAX_PARENT_DEPTH:
            depth += 1
            xml = self.pom(*parent)
            if not xml:
                return (
                    [],
                    f"parent POM {':'.join(parent)} is not in the build's Maven repository",
                )
            found = pom_licences(_strip_nested(xml))
            if found:
                return found, f"parent POM {':'.join(parent)}"
            parent = list(pom_parent(xml) or ())
        return [], "no POM in the chain declares a licence"

    def _load(self, path: Path, root: Path) -> RepositoryJar:
        relative = path.parent.relative_to(root).parts
        jar = RepositoryJar(".".join(relative[:-2]), relative[-2], relative[-1], path)
        try:
            with zipfile.ZipFile(path) as archive:
                for name in archive.namelist():
                    if LICENCE_ENTRY.match(name) and not name.endswith("/"):
                        jar.licence_texts[name] = _text(archive.read(name))
        except (OSError, zipfile.BadZipFile):
            pass
        return jar

    def class_index(self) -> dict[tuple[str, int], list[RepositoryJar]]:
        """``{(class entry, CRC-32): [jars holding exactly that class]}``."""
        if self._index is None:
            self._index = {}
            for root in self.roots:
                for path in sorted(root.rglob("*.jar")):
                    if path.name.endswith(
                        ("-sources.jar", "-javadoc.jar", "-tests.jar")
                    ):
                        continue
                    if len(path.parent.relative_to(root).parts) < 3:
                        continue
                    try:
                        with zipfile.ZipFile(path) as archive:
                            entries = [
                                (info.filename, info.CRC)
                                for info in archive.infolist()
                                if info.filename.endswith(".class")
                            ]
                    except (OSError, zipfile.BadZipFile):
                        continue
                    jar = self._load(path, root)
                    for entry in entries:
                        self._index.setdefault(entry, []).append(jar)
        return self._index


def class_package(entry: str, depth: int = 3) -> str:
    parts = entry.split("/")[:-1]
    return "/".join(parts[:depth])


def components(
    jar: dict[str, Any],
    repositories: MavenRepositories,
    first_party_groups: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """The components of one scanned jar.

    Each is ``{"name", "version", "licenses", "how", "licence_texts", "note"}``.
    ``first_party_groups`` are group IDs whose artifacts and classes belong to this
    project and are left out.
    """
    first_party = tuple(first_party_groups)
    jar_file = jar["path"].rsplit("/", 1)[-1]
    out: list[dict[str, Any]] = []
    listed: set[tuple[str, str]] = set()
    own_prefixes: list[str] = []
    for artifact in jar["artifacts"]:
        group, name, version = (
            artifact["groupId"],
            artifact["artifactId"],
            artifact["version"],
        )
        if group.startswith(first_party) and first_party:
            own_prefixes.append(group.replace(".", "/"))
            continue
        licences, how = repositories.resolve_licences(
            group, name, version, artifact["licenses"], artifact["parent"]
        )
        origin = repositories.jar(group, name, version)
        texts = dict(origin.licence_texts) if origin else {}
        if not texts and len(jar["artifacts"]) == 1:
            texts = dict(jar.get("licence_texts", {}))
        out.append(
            {
                "name": f"{group}:{name}",
                "version": version,
                "licenses": licences,
                "how": f"pom.properties in {jar_file}; licence from {how}",
                "licence_texts": texts,
                "note": "",
            }
        )
        listed.add((group, name))
    classes: dict[str, int] = jar.get("classes", {})
    index = repositories.class_index() if repositories.roots and classes else {}
    matched: dict[str, list[RepositoryJar]] = {}
    for entry, crc in classes.items():
        holders = index.get((entry, crc))
        if holders:
            matched[entry] = holders
    totals: dict[Path, int] = {}
    for holders in matched.values():
        for holder in holders:
            totals[holder.path] = totals.get(holder.path, 0) + 1
    by_jar: dict[Path, tuple[RepositoryJar, int]] = {}
    for holders in matched.values():
        best = max(holders, key=lambda h: (totals[h.path], h.version, str(h.path)))
        count = by_jar.get(best.path, (best, 0))[1] + 1
        by_jar[best.path] = (best, count)
    for _path, (holder, count) in sorted(by_jar.items(), key=lambda item: str(item[0])):
        if (holder.group, holder.artifact) in listed or holder.group.startswith(
            first_party or ("\0",)
        ):
            continue
        xml = repositories.pom(holder.group, holder.artifact, holder.version)
        licences, how = repositories.resolve_licences(
            holder.group,
            holder.artifact,
            holder.version,
            pom_licences(_strip_nested(xml)) if xml else [],
            list(pom_parent(xml) or ()) if xml else [],
        )
        if xml and pom_licences(_strip_nested(xml)):
            how = "the artifact's POM in the build's Maven repository"
        out.append(
            {
                "name": f"{holder.group}:{holder.artifact}",
                "version": holder.version,
                "licenses": licences,
                "how": (
                    f"{count} classes in {jar_file} with no pom.properties of their own, "
                    f"matched by name and CRC-32 to {holder.path.name} in the build's Maven "
                    f"repository; licence from {how}"
                ),
                "licence_texts": dict(holder.licence_texts),
                "note": "",
            }
        )
        listed.add((holder.group, holder.artifact))
    if not jar["artifacts"] and not by_jar:
        # A plain jar with no Maven metadata and no match: the jar is the component.
        if classes or jar.get("licence_texts") or not jar.get("readable", True):
            out.append(
                {
                    "name": jar_file,
                    "version": "",
                    "licenses": [],
                    "how": f"{jar['path']} carries no Maven metadata"
                    + (
                        ""
                        if jar.get("readable", True)
                        else " and could not be read as a zip"
                    ),
                    "licence_texts": dict(jar.get("licence_texts", {})),
                    "note": "",
                }
            )
        return out
    unmatched: dict[str, int] = {}
    accounted = tuple(group.replace(".", "/") for group, _ in listed) + tuple(
        own_prefixes
    )
    for entry in classes:
        if entry in matched or entry.startswith("META-INF/"):
            continue
        if accounted and entry.startswith(accounted):
            continue
        package = class_package(entry)
        unmatched[package] = unmatched.get(package, 0) + 1
    for package, count in sorted(unmatched.items()):
        out.append(
            {
                "name": f"unidentified classes under {package or '(default package)'}/ in {jar_file}",
                "version": "",
                "licenses": [],
                "how": (
                    f"{count} classes that no embedded pom.properties and no jar in the "
                    "build's Maven repository accounts for"
                ),
                "licence_texts": {},
                "note": "not identified",
            }
        )
    return out
