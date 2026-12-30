# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Find, in the images a publish built, every component whose source the release
must carry, and check each image against the spec.

A **detector** of the spec matches an entry of an image layer: its path, and its
content, name the component and version (the Amazon Linux libraries in
``/var/lang`` by their ELF package notes, the Corretto JDK by its ``libjvm.so``
and ``/var/lang/release``, a wheel by its ``.dist-info`` directory, and the FFmpeg
libraries a wheel bundles by their version string and their file names). A
detector with ``contentRequired`` records a file whose path it matches and whose
content it cannot read a version from as a finding at :data:`NO_VERSION`, which no
package lists, so the check fails naming it. Each licence file a package of the
spec names, and the image's ``SOURCES.txt``, is recorded with its SHA-256.

Every entry of every layer is read, including files a later layer deletes, because
their bytes are still in the published blob. The findings of a layer are recorded
under the cache directory by layer digest and the spec's detectors, so a layer that
many images share (a base image) is read once.

:func:`check_layout` then compares each image's findings with the spec. An image
belongs to the group of the base image it is built ``FROM``: the group naming its
lock entry (``baseImage``) or, for a ``dockerfile`` recipe that pins its base
inline, its digest (``baseDigest``). Every finding needs a
package of that name and version listed for the group, unless ``notShipped``
(``images/third-party-sources-allowlist.json``) gives a reason for that group, and a
``notShipped`` entry that no image of its groups holds is stale and fails too;
every package the spec lists for a group must be held by at least one of the
layout's images of that group, so the notices never name what is not there; an
image that holds a package must hold each of its ``licenceFiles`` with the pinned
SHA-256; and every image of a group must carry the group's ``SOURCES.txt``, byte
for byte as the spec renders it.
"""

from __future__ import annotations

import hashlib
import json
import tarfile
from dataclasses import asdict, dataclass
from pathlib import Path

from ..images.sources_spec import NOTICE_NAME, NOTICES_ROOT, Spec, render_notice
from .upstream import derivable

#: Bumped when what a layer scan records changes, so older records are not reused.
SCAN_VERSION = 2
#: The version a ``contentRequired`` detector records when the content names none.
NO_VERSION = "(no version found in the file)"
LICENCE_FILE = "licence-file"
NOTICE_PATH = f"{NOTICES_ROOT}/{NOTICE_NAME}"


class ScanError(Exception):
    """A layer of the layout cannot be read."""


@dataclass(frozen=True)
class Finding:
    name: str
    version: str
    path: str
    #: The detector's ecosystem (amazonlinux, corretto), or ``licence-file``.
    kind: str
    #: For a licence file or the notice: the SHA-256 of its bytes.
    sha256: str = ""
    #: For a component of the third-party inventory in the class whose source a
    #: release publishes (:func:`class_findings`): its declared licence. ``kind``
    #: is then the inventory's kind (python, npm, maven, runtime, ...).
    licence: str = ""


#: The key :func:`class_findings` files a web UI bundle's components under.
WEB_UI = "(web UI)"


def class_findings(components, web_ui: bool = False) -> dict:
    """``{image key: [Finding]}`` of the inventory components (``third_party``'s
    :class:`Component`) in the class whose source a release publishes; with
    ``web_ui``, the web UI bundle's under :data:`WEB_UI`."""
    from ..third_party.licences import source_published_class

    found: dict = {}
    for component in components:
        if not source_published_class(component.kind, component.declared):
            continue
        where = sorted(component.images)
        if web_ui and component.web_ui:
            where.append(WEB_UI)
        for image in where:
            found.setdefault(image, []).append(
                Finding(
                    component.name,
                    component.version,
                    component.evidence.lstrip("/"),
                    component.kind,
                    licence=component.declared or "not declared",
                )
            )
    return found


def package_of(spec: Spec, finding: Finding, group: str | None):
    """The package of ``group`` that is the source of ``finding``, or None."""
    if finding.licence:
        return spec.covering(finding.kind, finding.name, finding.version, group)
    package = spec.package(finding.name, finding.version)
    return package if package is not None and group in package.groups else None


def _recorded_paths(spec: Spec) -> set:
    paths = {NOTICE_PATH}
    for package in spec.packages:
        paths.update(item.path for item in package.licence_files)
    return paths


def _scan_config(spec: Spec) -> dict:
    data = json.loads(spec.text)
    return {
        "detectors": data.get("detectors"),
        "files": sorted(_recorded_paths(spec)),
        "v": SCAN_VERSION,
    }


class Scanner:
    """Applies the spec's detectors to file paths and contents."""

    def __init__(self, spec: Spec) -> None:
        self.spec = spec
        self.recorded = _recorded_paths(spec)

    def wants(self, path: str, size: int) -> bool:
        """Whether the entry at ``path`` must be read."""
        if path in self.recorded:
            return True
        return any(
            d.path.search(path)
            and (d.content is None or size <= d.max_size or d.content_required)
            for d in self.spec.detectors
        )

    def findings(self, path: str, read) -> list:
        """The findings of the entry at ``path``; ``read()`` returns its bytes."""
        found: list = []
        data: bytes | None = None
        if path in self.recorded:
            data = read()
            found.append(
                Finding("", "", path, LICENCE_FILE, hashlib.sha256(data).hexdigest())
            )
        for detector in self.spec.detectors:
            match = detector.path.search(path)
            if not match:
                continue
            if detector.content is not None:
                data = read() if data is None else data
                match = detector.content.search(data)
                if not match:
                    if detector.content_required:
                        found.append(
                            Finding(detector.name, NO_VERSION, path, detector.ecosystem)
                        )
                    continue
            groups = {
                k: (v.decode("utf-8", "replace") if isinstance(v, bytes) else v or "")
                for k, v in match.groupdict().items()
            }
            name = detector.name or groups["name"]
            found.append(
                Finding(
                    name, detector.version.format(**groups), path, detector.ecosystem
                )
            )
        return found


def _blob(layout: Path, digest: str) -> Path:
    return Path(layout) / "blobs" / "sha256" / digest.split(":", 1)[-1]


def scan_layer(layout: Path, layer: str, scanner: Scanner) -> list:
    """The findings of one layer blob."""
    found: list = []
    try:
        with tarfile.open(_blob(layout, layer), mode="r|*") as archive:
            for member in archive:
                if not member.isreg():
                    continue
                name = member.name
                while name.startswith("./"):
                    name = name[2:]
                name = name.strip("/")
                if not scanner.wants(name, member.size):
                    continue
                handle = archive.extractfile(member)
                if handle is None:
                    continue
                found += scanner.findings(name, lambda h=handle: h.read())
    except (tarfile.TarError, OSError) as error:
        raise ScanError(f"layer {layer} cannot be read: {error}") from None
    return found


def scan_image(
    layout: Path, layers: list, spec: Spec, cache_dir: Path | None = None
) -> list:
    """The findings of every layer (digests, in order) of one image of the layout."""
    scanner = Scanner(spec)
    config = hashlib.sha256(
        json.dumps(_scan_config(spec), sort_keys=True).encode()
    ).hexdigest()[:16]
    found: list = []
    for layer in dict.fromkeys(layers):
        marker = (
            Path(cache_dir) / f"scan-{layer.split(':')[-1]}-{config}.json"
            if cache_dir
            else None
        )
        if marker and marker.is_file():
            found += [
                Finding(**f) for f in json.loads(marker.read_text(encoding="utf-8"))
            ]
            continue
        layer_found = scan_layer(Path(layout), layer, scanner)
        if marker:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(
                json.dumps([asdict(f) for f in layer_found]), encoding="utf-8"
            )
        found += layer_found
    return found


@dataclass(frozen=True)
class ImageFindings:
    """One image of a layout: its key, the group of its base, and what it holds."""

    key: str
    group: str | None
    base: str | None
    findings: tuple


def _licence_files(items) -> dict:
    carried: dict = {}
    for finding in items:
        if finding.kind == LICENCE_FILE:
            carried.setdefault(finding.path, set()).add(finding.sha256)
    return carried


def check_image(spec: Spec, image: ImageFindings, notices: bool = True) -> list:
    """Problems with one image's findings; [] if none.

    ``notices=False`` leaves out the files the image build adds (``SOURCES.txt``
    and the licence files), for a release published before the build added them.
    """
    problems: list = []
    carried = _licence_files(image.findings)
    held: set = set()
    unlisted: dict = {}
    for finding in image.findings:
        if finding.kind == LICENCE_FILE:
            continue
        package = package_of(spec, finding, image.group)
        if package is not None:
            held.add(package.key)
            continue
        if spec.skipped(finding.kind, finding.name, image.group):
            continue
        if finding.licence and derivable(finding.kind, finding.name, finding.version):
            continue  # its source is derived from upstream (derived_findings)
        unlisted.setdefault((finding.name, finding.version), finding)
    for (name, version), finding in sorted(unlisted.items()):
        if finding.licence and image.group is not None:
            hint = (
                f"its licence ({finding.licence}) puts it in the class whose source a "
                "release publishes, and no package of third-party-sources.json covers "
                f"it for {image.group}"
            )
        elif image.group is None:
            hint = (
                f"its base ({image.base or 'not a pinned base image'}) is the base of "
                "no group of third-party-sources.json (an image built FROM an "
                "overridden base is checked only when its recipe names its group; "
                "--no-third-party-sources skips the check)"
            )
        else:
            listed = sorted(
                p.version
                for p in spec.packages
                if p.name == name and image.group in p.groups
            )
            hint = (
                f"third-party-sources.json lists {name} for {image.group} at "
                f"{', '.join(listed)} only"
                if listed
                else f"third-party-sources.json does not list {name} for {image.group}"
            )
        problems.append(
            f"image {image.key} holds {name} {version} ({finding.kind}, "
            f"/{finding.path}), and {hint}: pin its source in third-party-sources.json "
            "(Third-party sources in docs/deployment.md says how)"
        )
    if image.group is None or not notices:
        return problems
    expected = hashlib.sha256(render_notice(spec, image.group).encode()).hexdigest()
    found = carried.get(NOTICE_PATH)
    if not found:
        problems.append(f"image {image.key} does not carry /{NOTICE_PATH}")
    elif expected not in found:
        problems.append(
            f"image {image.key}'s /{NOTICE_PATH} is not what third-party-sources.json "
            f"renders for {image.group}"
        )
    for package in spec.for_group(image.group):
        if package.key not in held:
            continue
        for item in package.licence_files:
            present = carried.get(item.path)
            if not present:
                problems.append(
                    f"image {image.key} holds {package.name} {package.version} but not "
                    f"its licence file /{item.path}"
                )
            elif item.sha256 not in present:
                problems.append(
                    f"image {image.key} holds {package.name} {package.version}, and its "
                    f"/{item.path} does not have the SHA-256 third-party-sources.json "
                    f"pins ({item.origin})"
                )
    return problems


def derived_findings(spec: Spec, image: ImageFindings) -> list:
    """The image's class findings no pinned package covers and no entry skips, whose
    source :mod:`.upstream` derives (an exact PyPI, npm, Maven or CPython release)."""
    found = []
    for finding in image.findings:
        if (
            finding.licence
            and package_of(spec, finding, image.group) is None
            and not spec.skipped(finding.kind, finding.name, image.group)
            and derivable(finding.kind, finding.name, finding.version)
        ):
            found.append(finding)
    return found


def held_packages(spec: Spec, images) -> list:
    """The packages of the spec that any of ``images`` holds."""
    keys = set()
    for image in images:
        for finding in image.findings:
            if finding.kind == LICENCE_FILE:
                continue
            package = package_of(spec, finding, image.group)
            if package is not None:
                keys.add(package.key)
    return [p for p in spec.packages if p.key in keys]


def check_images(
    spec: Spec, images: list, notices: bool = True, complete: bool = True
) -> list:
    """Problems with a layout's images: each image's, then the groups' completeness.

    ``complete=False`` checks each image only, for some of a release's images (an
    extension's, in a backfill), which need not hold everything their groups list.
    """
    problems: list = []
    for image in images:
        problems += check_image(spec, image, notices)
    if not complete:
        return problems
    held = {p.key for p in held_packages(spec, images)}
    present = {i.group for i in images if i.group is not None}
    for entry in spec.not_shipped:
        for group in sorted(present & set(entry["groups"])):
            if not any(
                f.kind == entry["ecosystem"] and f.name == entry["name"]
                for i in images
                if i.group == group
                for f in i.findings
            ):
                problems.append(
                    f"images/third-party-sources-allowlist.json skips "
                    f"{entry['name']} for {group}, which none of the layout's {group} "
                    "images holds: the entry is stale, so remove it"
                )
    for group in sorted(present):
        count = sum(1 for i in images if i.group == group)
        for package in spec.for_group(group, current=True):
            if package.key not in held:
                problems.append(
                    f"third-party-sources.json lists {package.name} {package.version} "
                    f"for {group}, which none of the layout's {count} {group} image(s) "
                    "holds: update or remove it"
                )
    return problems


#: The lock entry a generated recipe is always built ``FROM``, for an image whose
#: base digest is not the pinned one (``--lambda-python-base-image`` and the like).
RECIPE_BASES = {
    "python": "lambda-python",
    "python-lwa": "lambda-python",
    "java": "lambda-java",
}


def layout_images(
    layout: Path,
    spec: Spec,
    bases: dict,
    cache_dir: Path | None = None,
    classes: dict | None = None,
) -> list:
    """:class:`ImageFindings` of every image of the layout's ``images.json``.

    ``bases`` maps a base image digest to its lock entry name
    (``images/base-images.lock.json``); an image records the digest it is built
    ``FROM`` as ``baseImage``. An image of a generated recipe whose base digest is
    not in the lock (an overridden base image) belongs to its recipe's base.
    ``classes`` (:func:`class_findings`) adds each image's inventory components in
    the class whose source a release publishes.
    """
    try:
        records = json.loads(
            (Path(layout) / "images.json").read_text(encoding="utf-8")
        ).get("images", [])
    except (OSError, ValueError) as error:
        raise ScanError(f"{layout}/images.json cannot be read: {error}") from None
    images = []
    for record in records:
        base = bases.get(record.get("baseImage")) or RECIPE_BASES.get(
            str(record.get("recipe"))
        )
        group = spec.group_for_base(base) or spec.group_for_digest(
            record.get("baseImage")
        )
        findings = scan_image(
            Path(layout),
            [layer["digest"] for layer in record["layers"]],
            spec,
            cache_dir,
        )
        images.append(
            ImageFindings(
                record["key"],
                group,
                base or record.get("baseImage"),
                tuple(findings) + tuple((classes or {}).get(record["key"], ())),
            )
        )
    return images
