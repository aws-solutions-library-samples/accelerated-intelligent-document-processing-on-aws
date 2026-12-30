# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The npm packages whose code is in the built web UI bundle.

The UI build records its own module graph (``src/ui/scripts/vite-plugin-module-graph.mjs``,
active when ``IDP_UI_MODULE_GRAPH`` names an output file): for each module that
reached a chunk, the chunks it is in and how many bytes of it were rendered, the
assets the build emitted with the source files they came from, and the packages a
plugin copied into the output whole (the Monaco editor). :func:`inventory` turns
that into one component per package, version and declared licence:

* a module counts when at least one byte of it was rendered, or when it is a
  stylesheet, whose content goes to a CSS asset rather than the chunk;
* an emitted asset counts by the files it was made from;
* a module or asset is attributed to the nearest ``package.json`` above it that
  has a name and a version, under ``node_modules``. Anything outside
  ``node_modules`` is this project's own code and is not listed.

The licence is the ``license`` field (or the old ``licenses`` list) of that
``package.json``, verbatim; a package with neither is listed as not declared. The
licence files at the package's root are read as text.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .images import Component

#: The file the build writes the graph to; read by the UI build plugin.
GRAPH_VARIABLE = "IDP_UI_MODULE_GRAPH"
GRAPH_SCHEMA = 1
NPM_LICENCE_FILE = re.compile(
    r"^(LICEN[CS]E|COPYING|NOTICE|THIRD[-_ ]?PARTY|ThirdPartyNotices|UNLICENSE)", re.I
)
MAX_TEXT_BYTES = 1_000_000


class GraphError(ValueError):
    """The module graph is missing or malformed."""


def read_graph(path: Path) -> dict[str, Any]:
    try:
        graph = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise GraphError(f"cannot read the UI module graph {path}: {error}") from None
    if not isinstance(graph, dict) or graph.get("schemaVersion") != GRAPH_SCHEMA:
        raise GraphError(f"{path} is not a module graph of schema {GRAPH_SCHEMA}")
    if not isinstance(graph.get("modules"), dict) or not isinstance(
        graph.get("assets"), list
    ):
        raise GraphError(f"{path} has no modules or assets")
    return graph


def declared_licence(manifest: dict[str, Any]) -> str:
    licence = manifest.get("license")
    if isinstance(licence, dict):
        licence = licence.get("type")
    if not licence and isinstance(manifest.get("licenses"), list):
        licence = " OR ".join(
            str(item.get("type") if isinstance(item, dict) else item)
            for item in manifest["licenses"]
        )
    return str(licence or "")


class _Packages:
    def __init__(self, node_modules: Path):
        self.node_modules = node_modules.resolve()
        self._roots: dict[Path, tuple[Path, dict[str, Any]] | None] = {}

    def owner(self, path: Path) -> tuple[Path, dict[str, Any]] | None:
        """The package directory and manifest that ``path`` belongs to, if any."""
        directory = path.parent
        visited = []
        found = None
        while directory != directory.parent and self.node_modules in directory.parents:
            if directory in self._roots:
                found = self._roots[directory]
                break
            visited.append(directory)
            manifest_path = directory / "package.json"
            if manifest_path.is_file():
                try:
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    manifest = {}
                if (
                    isinstance(manifest, dict)
                    and manifest.get("name")
                    and manifest.get("version")
                ):
                    found = (directory, manifest)
                    break
            directory = directory.parent
        for seen in visited:
            self._roots[seen] = found
        return found


def _module_path(module_id: str) -> str:
    return module_id.lstrip("\0").split("?", 1)[0]


def licence_texts(package_dir: Path) -> dict[str, str]:
    texts = {}
    for entry in sorted(package_dir.iterdir()):
        if entry.is_file() and NPM_LICENCE_FILE.match(entry.name):
            if entry.stat().st_size <= MAX_TEXT_BYTES:
                texts[entry.name] = entry.read_text(
                    encoding="utf-8", errors="replace"
                ).replace("\r\n", "\n")
    return texts


class TarballError(Exception):
    """A package tarball the lockfile names cannot be fetched or does not match."""


def tarball_licence_texts(
    entry: dict[str, Any], cache_dir: Path, fetch=None
) -> tuple[dict[str, str], dict[str, Any]]:
    """``(licence texts, package.json)`` of the package tarball a lockfile entry pins.

    The tarball is fetched from the entry's ``resolved`` address (https only) and
    kept under ``cache_dir`` by its integrity hash; its bytes must match the entry's
    ``integrity`` (SHA-512) before anything in it is read. It is read as data:
    the licence files at the package root and ``package.json``, nothing else, and
    nothing is unpacked or run.
    """
    import base64
    import hashlib
    import tarfile

    resolved = str(entry.get("resolved") or "")
    integrity = str(entry.get("integrity") or "")
    if not resolved.startswith("https://") or not integrity.startswith("sha512-"):
        return {}, {}
    expected = base64.b64decode(integrity[len("sha512-") :]).hex()
    path = Path(cache_dir) / f"{expected}.tgz"
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".part")
        if fetch is None:
            from ..sources.collect import http_fetch as fetch
        try:
            fetch(resolved, partial)
        except Exception as error:  # noqa: BLE001 - reported with the address
            raise TarballError(f"{resolved} cannot be fetched: {error}") from None
        if hashlib.sha512(partial.read_bytes()).hexdigest() != expected:
            partial.unlink(missing_ok=True)
            raise TarballError(f"{resolved} does not match its lockfile integrity")
        partial.replace(path)
    texts: dict[str, str] = {}
    manifest: dict[str, Any] = {}
    try:
        with tarfile.open(path, mode="r:gz") as archive:
            for member in archive.getmembers():
                parts = member.name.split("/")
                if not member.isfile() or len(parts) != 2:
                    continue
                if member.size > MAX_TEXT_BYTES:
                    continue
                handle = archive.extractfile(member)
                if handle is None:
                    continue
                if NPM_LICENCE_FILE.match(parts[1]):
                    texts[parts[1]] = (
                        handle.read().decode("utf-8", "replace").replace("\r\n", "\n")
                    )
                elif parts[1] == "package.json":
                    try:
                        manifest = json.loads(handle.read())
                    except ValueError:
                        manifest = {}
    except (tarfile.TarError, OSError) as error:
        raise TarballError(f"{resolved} cannot be read: {error}") from None
    return texts, manifest if isinstance(manifest, dict) else {}


def _upstream(ui_dir: Path, components, texts: dict[str, str]) -> None:
    """The licences of packages published without a licence file, from the UI's
    ``notices/upstream/`` registry (which its build reads too)."""
    from . import upstream_licences

    upstream_licences.apply(
        components, texts, upstream_licences.load(Path(ui_dir) / "notices" / "upstream")
    )


def inventory(
    ui_dir: Path, graph: dict[str, Any]
) -> tuple[list[Component], dict[str, str]]:
    """``(components, {digest: licence text})`` of the bundle the graph describes."""
    from .layers import text_digest

    ui_dir = Path(ui_dir).resolve()
    packages = _Packages(ui_dir / "node_modules")
    found: dict[Path, dict[str, Any]] = {}

    def record(path: Path, where: str) -> None:
        owner = packages.owner(path)
        if owner is None:
            return
        directory, manifest = owner
        entry = found.setdefault(directory, {"manifest": manifest, "where": set()})
        entry["where"].add(where)

    for module_id, info in graph["modules"].items():
        path = _module_path(module_id)
        if not path.startswith("/"):
            continue
        rendered = int(info.get("renderedLength") or 0)
        if rendered <= 0 and not re.search(r"\.(?:css|scss|sass|less)$", path):
            continue
        for chunk in info.get("chunks") or []:
            record(Path(path), chunk)
    for asset in graph["assets"]:
        for original in asset.get("originalFileNames") or []:
            record((ui_dir / original), asset.get("fileName", ""))
    for name in graph.get("copiedPackages") or []:
        manifest = ui_dir / "node_modules" / name / "package.json"
        if not manifest.is_file():
            raise GraphError(
                f"the UI build copied {name}, which is not installed under {ui_dir}"
            )
        record(manifest, "copied whole into the build output")

    texts: dict[str, str] = {}
    components: dict[tuple[str, str, str, str], Component] = {}
    for directory, entry in sorted(found.items(), key=lambda item: str(item[0])):
        manifest = entry["manifest"]
        package_texts = licence_texts(directory)
        digests = set()
        for text in package_texts.values():
            digest = text_digest(text)
            texts[digest] = text
            digests.add(digest)
        component = Component(
            "npm",
            str(manifest["name"]),
            str(manifest["version"]),
            declared_licence(manifest),
            evidence=(
                f"node_modules/{directory.relative_to(packages.node_modules).as_posix()}/package.json; in "
                + ", ".join(sorted(entry["where"]))[:300]
            ),
            homepage=str(manifest.get("homepage") or ""),
            web_ui=True,
        )
        existing = components.setdefault(component.key, component)
        existing.texts.update(digests)
    _upstream(ui_dir, components.values(), texts)
    return sorted(components.values(), key=lambda c: c.key), texts


def lockfile_inventory(
    ui_project: Path,
    bundle: str = "the UI bundle",
    tarball_cache: Path | None = None,
    fetch=None,
    registry_ui_dir: Path | None = None,
) -> tuple[list[Component], dict[str, str]]:
    """The npm packages an extension's UI bundle may contain, from its lockfile.

    An extension's UI is its own npm project with its own bundler configuration,
    which this repository does not control, so its module graph is not recorded.
    Every production dependency in its ``package-lock.json`` is listed instead:
    this can name a package the bundle left out (one the host provides at run
    time, or one tree-shaken away) and never misses one the bundle holds. The
    licence is the lockfile's ``license`` entry, and the licence files are read
    from the installed package when it is there, or, with ``tarball_cache``, from
    the package tarball the lockfile pins (:func:`tarball_licence_texts`), which is
    how a backfill reads a released UI's packages. A UI project with no lockfile is
    listed as one unidentified component, so the gap is a blocker, not a silence.
    """
    from .layers import text_digest

    ui_project = Path(ui_project)
    lockfile = ui_project / "package-lock.json"
    if not lockfile.is_file():
        return [
            Component(
                "npm",
                f"npm dependencies of {bundle}",
                "",
                "",
                web_ui=True,
                evidence=f"{ui_project} has no package-lock.json",
                notes=["not identified"],
            )
        ], {}
    try:
        packages = (
            json.loads(lockfile.read_text(encoding="utf-8")).get("packages") or {}
        )
    except (OSError, ValueError) as error:
        raise GraphError(f"cannot read {lockfile}: {error}") from None
    texts: dict[str, str] = {}
    components: dict[tuple[str, str, str, str], Component] = {}
    for path, entry in sorted(packages.items()):
        if not path or "node_modules/" not in path or not isinstance(entry, dict):
            continue
        if entry.get("dev") or entry.get("devOptional") or entry.get("link"):
            continue
        name = str(entry.get("name") or path.rsplit("node_modules/", 1)[1])
        component = Component(
            "npm",
            name,
            str(entry.get("version") or ""),
            declared_licence(entry),
            evidence=(
                f"{path} in package-lock.json, a production dependency of {bundle} "
                "(the bundle's own contents were not inspected, so it may hold fewer)"
            ),
            web_ui=True,
        )
        installed = ui_project / path
        found: dict[str, str] = {}
        if installed.is_dir():
            found = licence_texts(installed)
        elif tarball_cache is not None:
            try:
                found, manifest = tarball_licence_texts(entry, tarball_cache, fetch)
            except TarballError as error:
                # One package whose tarball cannot be read stays unresolved (it has
                # no licence text, so it is a blocker); the rest are still read.
                found, manifest = {}, {}
                component.notes.append(f"licence files not read: {error}")
            if not component.declared and manifest:
                component.declared = declared_licence(manifest)
        for text in found.values():
            digest = text_digest(text)
            texts[digest] = text
            component.texts.add(digest)
        existing = components.setdefault(component.key, component)
        existing.texts.update(component.texts)
    # A backfill reads a released UI's lockfile from its tag, and the registry of
    # this checkout's UI, which covers the versions that release pinned.
    _upstream(registry_ui_dir or ui_project, components.values(), texts)
    return sorted(components.values(), key=lambda c: c.key), texts
