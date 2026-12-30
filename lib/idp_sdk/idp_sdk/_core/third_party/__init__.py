# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Third-party notices for the published release artifacts, generated from them.

The format and the places are Live Meeting Assistant's, so the two projects'
releases read the same way:

``/usr/share/doc/idp/THIRD-PARTY-LICENSES.txt`` in every image
    The components of that image, their versions, licences as declared, copyright
    statements and the full text of every licence and notice file they carry
    (:mod:`.image_notices` adds it as the image's last layer at publish).
``THIRD-PARTY-LICENSES.txt`` next to the web UI's ``index.html``, and next to each
extension's ``ui-bundle.js``
    Written by the UI build itself (``src/ui/scripts/third-party-notices.mjs``),
    from the bundle's own module graph.
``<prefix>/<version>/THIRD-PARTY-LICENSES.txt`` and ``third-party-inventory.json``
    The release's whole inventory beside its images, in the same format, and
    machine-readable.

The entries for the components whose source a release publishes (the Java
runtime, and the readline, gdbm and libxcrypt libraries in AWS's Python runtime)
point to ``/usr/share/doc/idp/SOURCES.txt`` in the image and to
``sources/SOURCES-MANIFEST.json`` beside the images, as LMA's do, and only when
that image's ``SOURCES.txt`` (which the image build writes) names the component.

The modules: :mod:`.layers` reads one image layer, :mod:`.rpmdb` an rpm database,
:mod:`.java` the jars, :mod:`.images` stacks the layers into per-image
inventories, :mod:`.webui` reads the UI module graph, :mod:`.licences` classifies
licences, :mod:`.notice` renders the files and :mod:`.publishing` is what both
publishers share. Nothing in an image is executed or imported.

``python -m idp_sdk._core.third_party --help`` regenerates the release's files from
a local layout and UI build.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from . import images, licences, notice, publishing, webui
from .images import Component, KnownExecutable
from .notice import IMAGE_NOTICE_PATH, INVENTORY_FILE, NOTICE_FILE, Notice

__all__ = [
    "backfill_notice",
    "INVENTORY_FILE",
    "NOTICE_FILE",
    "IMAGE_NOTICE_PATH",
    "Component",
    "KnownExecutable",
    "Notice",
    "UiInventory",
    "known_executables",
    "release_notice",
    "add_notices_to_images",
    "refuse_forbidden_in_images",
    "scan_built_images",
    "scan_images",
    "web_ui_inventory",
    "licences",
    "publishing",
]

#: Where the UI build's module graph, and the UI inventory read from it, are kept
#: beside a cached bundle (``webui_bundle``).
UI_INVENTORY_FILE = "third-party-ui-inventory.json"
UI_INVENTORY_SCHEMA = 1


class UiInventory:
    """The npm components of a web UI bundle and their licence texts."""

    def __init__(self, components: list[Component], texts: dict[str, str]):
        self.components = components
        self.texts = texts

    def save(self, path: Path) -> None:
        document = {
            "schemaVersion": UI_INVENTORY_SCHEMA,
            "components": [
                {
                    "name": c.name,
                    "version": c.version,
                    "declared": c.declared,
                    "texts": sorted(c.texts),
                    "evidence": c.evidence,
                    "homepage": c.homepage,
                }
                for c in self.components
            ],
            "texts": dict(sorted(self.texts.items())),
        }
        Path(path).write_text(
            json.dumps(document, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )

    @classmethod
    def load(cls, path: Path) -> "UiInventory":
        document = json.loads(Path(path).read_text(encoding="utf-8"))
        if document.get("schemaVersion") != UI_INVENTORY_SCHEMA:
            raise ValueError(
                f"{path} is not a UI inventory of schema {UI_INVENTORY_SCHEMA}"
            )
        components = [
            Component(
                "npm",
                item["name"],
                item["version"],
                item["declared"],
                texts=set(item["texts"]),
                evidence=item["evidence"],
                homepage=item.get("homepage", ""),
                web_ui=True,
            )
            for item in document["components"]
        ]
        return cls(components, dict(document["texts"]))


def web_ui_inventory(ui_dir: Path, graph_path: Path) -> UiInventory:
    """The npm components of the bundle whose module graph is at ``graph_path``."""
    components, texts = webui.inventory(
        Path(ui_dir), webui.read_graph(Path(graph_path))
    )
    return UiInventory(components, texts)


def known_executables(repo_root: Path) -> list[KnownExecutable]:
    """Executables the image recipes copy in from a pinned upstream image.

    Read from ``images/base-images.lock.json``: the Lambda Web Adapter extension
    the ``python-lwa`` recipe copies to ``/opt/extensions/lambda-adapter``.
    """
    path = Path(repo_root) / "images" / "base-images.lock.json"
    try:
        pinned = json.loads(path.read_text(encoding="utf-8")).get("images", {})
    except (OSError, ValueError):
        return []
    adapter = pinned.get("lambda-adapter")
    if not isinstance(adapter, dict) or not adapter.get("ref"):
        return []
    ref = str(adapter["ref"])
    version = ref.rsplit(":", 1)[-1] if ":" in ref.rsplit("/", 1)[-1] else ""
    return [
        KnownExecutable(
            path="opt/extensions/lambda-adapter",
            name="aws-lambda-web-adapter",
            version=version,
            homepage="https://github.com/awslabs/aws-lambda-web-adapter",
            note=f"copied from {ref}@{adapter.get('digest', '')}, pinned in images/base-images.lock.json",
        )
    ]


def first_party_maven_groups(
    repo_root: Path, records: Iterable[dict[str, Any]]
) -> list[str]:
    """The group IDs of the project's own Maven modules (the ``java`` recipe's sources)."""
    groups = set()
    for record in records:
        if record.get("recipe") != "java" or not record.get("source"):
            continue
        pom = Path(repo_root) / str(record["source"]) / "pom.xml"
        if not pom.is_file():
            continue
        text = re.sub(
            r"<parent>.*?</parent>",
            "",
            pom.read_text(encoding="utf-8", errors="replace"),
            flags=re.S,
        )
        match = re.search(r"<groupId>\s*([^<]+?)\s*</groupId>", text)
        if match:
            groups.add(match.group(1))
    return sorted(groups)


@dataclass
class ImagesFound:
    """What :func:`scan_images` read from an image layout."""

    inventory: images.ImageInventory
    manifest_sha256: str
    first_party: list[str]


#: What the notice says the project's own code is licensed under, unless a publish
#: states another (an extension's ``license`` in ``feature.yaml``).
DEFAULT_FIRST_PARTY_LICENCE = "the MIT No Attribution licence (MIT-0), in the LICENSE file of the source repository"
_TREES_UNREAD = {
    "node_modules",
    ".aws-sam",
    ".venv",
    ".git",
    "build",
    "dist",
    ".platform-checkout",
}


def project_package_names(*roots: Path) -> list[str]:
    """The names of the Python packages a checkout or project builds from its sources.

    Every ``pyproject.toml`` under ``roots`` that declares ``[project] name``, so an
    extension's own packages (``idpac``, say) are first-party wherever they are.
    """
    import tomllib

    names = set()
    for root in roots:
        root = Path(root)
        if not root.is_dir():
            continue
        for path in root.rglob("pyproject.toml"):
            if _TREES_UNREAD & set(path.relative_to(root).parts):
                continue
            try:
                name = (
                    tomllib.loads(path.read_text(encoding="utf-8"))
                    .get("project", {})
                    .get("name")
                )
            except (OSError, ValueError):
                continue
            if isinstance(name, str) and name:
                names.add(name)
    return sorted(names)


def first_party_licence_sha256(path: Path, repo_root: Path) -> str:
    """The SHA-256 of a declared first-party licence file, after refusing a stock text.

    The rule is for a project's own (proprietary) licence text. A standard licence
    (MIT, Apache-2.0, BSD and the rest, by its title or wording, or any text the
    licence registries hold) is what third-party components carry too, so it is
    refused rather than allowed to claim their files.

    Raises:
        publishing.NoticeError: the file is missing or holds a standard licence.
    """
    try:
        raw = Path(path).read_bytes()
    except OSError as error:
        raise publishing.NoticeError(
            f"the declared first-party licence file {path} cannot be read: {error}"
        ) from None
    named = standard_licence(raw, Path(repo_root))
    if named is not None:
        raise publishing.NoticeError(
            f"the declared first-party licence file {path} holds a standard licence text"
            + (f" ({named})" if named else "")
            + "; licenseFile is for the extension's own licence, which third-party "
            "components do not carry. Remove licenseFile from feature.yaml"
        )
    return hashlib.sha256(raw).hexdigest()


def standard_licence(raw: bytes, repo_root: Path) -> str | None:
    """The standard licence a file's bytes hold: the name a rule gives it, ``""``
    when only the registries hold the text, or ``None`` when it is not standard."""
    text = raw.decode("utf-8", "replace")
    named = licences.identify_text(text)
    if named:
        return named
    flat = " ".join(text.split())
    standard = {" ".join(t.split()) for t in _standard_licence_texts(Path(repo_root))}
    return "" if flat in standard else None


def default_licence_file(path: Path | None, repo_root: Path) -> Path | None:
    """``path`` unless it holds a standard licence text, for an implicit default.

    An extension that sets ``license`` but no ``licenseFile`` gets its ``LICENSE``
    as the first-party licence file only when that file is its own text; a stock
    MIT-0 or Apache-2.0 ``LICENSE`` leaves the rule off, with no error.
    """
    if path is None:
        return None
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return None
    return None if standard_licence(raw, Path(repo_root)) is not None else Path(path)


def _standard_licence_texts(repo_root: Path) -> list[str]:
    """The licence texts the registries hold: the SPDX texts the web UI build uses
    and every file of both upstream licence registries."""
    from . import upstream_licences

    texts = [
        p.read_text(encoding="utf-8", errors="replace")
        for p in sorted((repo_root / "src" / "ui" / "notices" / "spdx").glob("*.txt"))
    ]
    for directory in (
        upstream_licences.IMAGES_REGISTRY,
        repo_root / "src" / "ui" / "notices" / "upstream",
    ):
        for entry in upstream_licences.load(directory).values():
            texts.extend(text for _source, text in entry.files)
    return texts


def scan_images(
    layout_dir: Path,
    *,
    first_party_names: Iterable[str] | None = None,
    repo_root: Path = Path("."),
    cache_dir: Path | None = None,
    maven_repositories: Iterable[Path] = (),
    reference_archives: Iterable[Path] = (),
    first_party_licence_files: Iterable[Path] = (),
    first_party_licence_root: Path | None = None,
    workers: int = 4,
    log: Callable[[str], None] = lambda _message: None,
) -> ImagesFound | None:
    """The components of every image in ``layout_dir``; ``None`` without a layout.

    ``first_party_names`` defaults to the Python packages ``repo_root/lib``
    declares (:func:`project_package_names`), so every caller treats the project's
    own packages the same way. A licence file in an image whose bytes are identical
    to one of ``first_party_licence_files`` (an extension's declared ``LICENSE``)
    is the project's own, not a third-party component.
    """
    if first_party_names is None:
        first_party_names = project_package_names(Path(repo_root) / "lib")
    manifest = Path(layout_dir) / "images.json"
    if not manifest.is_file():
        return None
    records = json.loads(manifest.read_text(encoding="utf-8")).get("images") or []
    # {SHA-256: the declared file, relative to first_party_licence_root}
    declared = {
        first_party_licence_sha256(Path(path), Path(repo_root)): _relative(
            Path(path), first_party_licence_root
        )
        for path in first_party_licence_files
    }
    found = images.inventory(
        Path(layout_dir),
        first_party_python=first_party_names,
        cache_dir=cache_dir,
        maven_repositories=maven_repositories,
        reference_archives=reference_archives,
        known_executables=known_executables(repo_root),
        first_party_maven_groups=first_party_maven_groups(repo_root, records),
        first_party_licence_sha256=list(declared),
        workers=workers,
        log=log,
    )
    for claim in found.first_party_licence_claims:
        claim["declaredFile"] = declared.get(claim["sha256"], "")
    return ImagesFound(
        found, hashlib.sha256(manifest.read_bytes()).hexdigest(), found.first_party
    )


def _relative(path: Path, root: Path | None) -> str:
    """``path`` relative to ``root`` when it is inside it, else its name: the
    inventory never records a local absolute path."""
    if root is not None:
        try:
            return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
        except ValueError:
            pass
    return Path(path).name


def scan_built_images(
    layout_dir: Path,
    work_dir: Path,
    *,
    repo_root: Path,
    project_roots: Iterable[Path] = (),
    first_party_licence_files: Iterable[Path] = (),
    first_party_licence_root: Path | None = None,
    workers: int | None = None,
    log: Callable[[str], None] = lambda _message: None,
) -> ImagesFound | None:
    """:func:`scan_images` for a layout the image engine built with ``work_dir``.

    The engine's cache under ``work_dir`` holds what the build used: the Maven
    repository its jar builds resolved into and the verified Terraform release
    archives. The layer scans are cached beside them. Both publishers call this, so
    the main release and an extension read their images the same way.
    """
    cache = Path(work_dir) / "cache"
    return scan_images(
        Path(layout_dir),
        first_party_names=project_package_names(
            Path(repo_root) / "lib", *project_roots
        ),
        repo_root=Path(repo_root),
        cache_dir=cache / "third-party",
        maven_repositories=[cache / "maven-repository"],
        reference_archives=sorted((cache / "terraform" / "archives").glob("*/*.zip")),
        first_party_licence_files=first_party_licence_files,
        first_party_licence_root=first_party_licence_root,
        workers=workers or min(8, os.cpu_count() or 4),
        log=log,
    )


def refuse_forbidden_in_images(images_found: "ImagesFound") -> None:
    """Refuse a layout an image of which holds a JavaScript package manager or an
    AGPL component (``publishing.refuse_forbidden``), before anything is uploaded."""
    inventory = images_found.inventory
    publishing.refuse_forbidden(
        notice.build(
            version="",
            components=inventory.components,
            texts=inventory.texts,
            images=inventory.images,
            package_managers=inventory.package_managers,
        )
    )


def add_notices_to_images(
    layout_dir: Path,
    images_found: "ImagesFound",
    *,
    version: str,
    product: str | None = None,
    first_party_licence: str | None = None,
    first_party_address: str = "",
) -> dict[str, str]:
    """Put each image's own notice inside it; ``{key: new manifest digest}``.

    See :mod:`.image_notices`. Run after the images are built and before the layout
    is uploaded or a digest is stamped anywhere, since every digest changes.
    """
    from . import image_notices

    inventory = images_found.inventory
    notices = {
        key: image_notices.image_notice(
            inventory,
            inventory.texts,
            key,
            version=version,
            product=product,
            first_party_licence=first_party_licence,
            first_party_address=first_party_address,
        ).text()
        for key in inventory.images
    }
    return image_notices.add_image_notices(Path(layout_dir), notices)


def release_notice(
    *,
    version: str,
    images_found: ImagesFound | None,
    ui: UiInventory | None,
    web_ui_bundle: str = "",
    product: str = notice.PRODUCT,
    first_party_licence: str = DEFAULT_FIRST_PARTY_LICENCE,
    first_party_address: str = "",
) -> Notice:
    """The release's notice, from the scanned images and the UI inventory."""
    components: list[Component] = []
    texts: dict[str, str] = {}
    if images_found is not None:
        components.extend(images_found.inventory.components)
        texts.update(images_found.inventory.texts)
    if ui is not None:
        components.extend(ui.components)
        texts.update(ui.texts)
    found = images_found.inventory if images_found else None
    return notice.build(
        version=version,
        components=components,
        texts=texts,
        checks=list(found.checks.values()) if found else [],
        images=found.images if found else [],
        images_sha256=images_found.manifest_sha256 if images_found else "",
        web_ui_bundle=web_ui_bundle,
        unread=found.unread if found else [],
        first_party=images_found.first_party if images_found else [],
        first_party_licence_files=[
            path
            for paths in (found.first_party_licence_files.values() if found else [])
            for path in paths
        ],
        first_party_licence_claims=found.first_party_licence_claims if found else [],
        product=product,
        first_party_licence=first_party_licence,
        first_party_address=first_party_address,
        package_managers=found.package_managers if found else [],
        sources_lists=found.sources_lists if found else {},
    )


def backfill_notice(*args: Any, **kwargs: Any) -> str:
    """Write the notice into a release published without one; see :mod:`.backfill`."""
    from .backfill import backfill_notice as run

    return run(*args, **kwargs)
