# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The third-party components of every image in an OCI layout.

:func:`inventory` reads the layout's ``images.json``, scans each distinct layer
once (:mod:`.layers`, cached by digest), and produces one :class:`Component` per
distinct component, with the keys of the images that hold it. Every layer of an
image counts, lower ones included: a file a later layer deletes is still in the
published blob.

Operating system packages get one more step. For each image the rpm and dpkg
packages are checked against the image's own file view (the layers stacked, with
whiteouts applied) by :func:`distribution_check`: every rpm package's header must
carry a vendor signature (its presence and key ID are read; the signature is not
verified cryptographically here), or, for dpkg, the image's apt configuration must
accept only the Debian archive signed with the Debian archive keyring; every file the package manager recorded a digest
for must still have that digest, its licence and copyright files must be present,
and the package manager itself must be in the image. An image that passes has its
OS packages described by a reference to the distribution in the notice rather
than listed one by one; an image that fails has them listed in full, with the
reasons. The check is computed from the artifact every time; nothing is assumed
about an image because of its base.
"""

from __future__ import annotations

import concurrent.futures
import gzip
import hashlib
import json
import os
import posixpath
import re
import tarfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import AbstractSet, Any, Callable, Iterable

from . import java, layers, licences, rpmdb

#: The vendors whose signed rpm packages the notice may refer to their distribution.
RPM_DISTRIBUTION_VENDORS = ("Amazon Linux",)
#: apt sources that make an image's Debian packages vendor-signed: only these hosts,
#: each with the Debian archive keyring.
DEBIAN_ARCHIVE_HOSTS = ("deb.debian.org", "security.debian.org")
DEBIAN_KEYRING = "/usr/share/keyrings/debian-archive-keyring.gpg"
#: Paths whose licence files belong to a package manager's records or a runtime
#: and are attached there, not listed on their own.
_OWNED_LICENCE_ROOTS = (
    "usr/share/doc/",
    "usr/share/licenses/",
    "usr/share/common-licenses/",
    "var/lang/",
    "licenses/",
)
_SITE_PACKAGES = re.compile(r"(?:^|/)(?:site|dist)-packages/")
#: The content hash auditwheel adds to a vendored library's name, once per repair.
_AUDITWHEEL_HASH = re.compile(r"(?:-[0-9a-f]{8})+(?=\.so)")
#: The GCC runtime libraries (by the stem of their file name, see
#: ``_library_stem``) that a wheel may bundle and that GCC licenses under
#: GPL-3.0-or-later WITH GCC-exception-3.1, so a bundled copy takes that licence and
#: GCC's texts from the registry entry ``GCC_RUNTIME_ENTRY``, never from the
#: wheel's own licence files, which attribute the wheel and may not name it.
#: libquadmath is not one: GCC licenses it under LGPL-2.1-or-later, with no
#: exception, so it keeps the section of its wheel's licence file that names it.
GCC_RUNTIME_LIBRARIES = frozenset(
    {"gcc_s", "stdc++", "gfortran", "gomp", "atomic", "itm", "ssp", "objc"}
)
GCC_RUNTIME_ENTRY = "GCC runtime library"
_ARCHIVE_NAME = re.compile(r"^(?P<product>[A-Za-z0-9.-]+)_(?P<version>[0-9][^_]*)_")
_PROVIDER = re.compile(
    r"terraform-provider-(?P<name>[a-z0-9-]+)_(?P<version>[0-9][^_]*)_"
)


@dataclass
class Component:
    """One distinct third-party component and where it is."""

    kind: str
    name: str
    version: str
    declared: str
    #: ``metadata`` when ``declared`` is the component's own metadata, ``text``
    #: when it was named from the licence text the component ships.
    declared_from: str = "metadata"
    texts: set[str] = field(default_factory=set)
    images: set[str] = field(default_factory=set)
    #: Images whose OS packages pass :func:`distribution_check`.
    referred_images: set[str] = field(default_factory=set)
    web_ui: bool = False
    evidence: str = ""
    notes: list[str] = field(default_factory=list)
    homepage: str = ""
    distribution: str = ""
    #: The source package a distribution package was built from, and its version.
    source_name: str = ""
    source_version: str = ""
    #: The registry entry (``upstream_licences``) that attributes this component
    #: when it is not the one its own name keys: every GCC runtime library a
    #: wheel bundles is attributed by one entry, whatever the wheel.
    registry_name: str = ""

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (self.kind, self.name.lower(), self.version, self.declared)

    @property
    def listed_images(self) -> set[str]:
        return self.images - self.referred_images


@dataclass
class DistributionCheck:
    image: str
    distribution: str
    manager: str
    packages: int
    passed: bool
    reasons: list[str]
    signers: list[str] = field(default_factory=list)
    files_checked: int = 0

    @property
    def referable(self) -> bool:
        """Whether the notice refers these packages to their distribution.

        Packages a distribution's package manager installed, unmodified, are: their
        source is the distribution's own source package for the installed version
        (Amazon Linux's source rpm, Debian's source package), as LMA's notices say.
        An image that holds two package databases, or fails a check, has its
        packages listed one by one.
        """
        return self.passed and self.manager in ("rpm", "dpkg")


@dataclass
class ImageInventory:
    components: list[Component]
    texts: dict[str, str]
    checks: dict[str, DistributionCheck]
    images: list[str]
    #: Things the scan could not read, each listed in the notice.
    unread: list[str]
    #: The project's own Python distributions found in the images (not listed).
    first_party: list[str] = field(default_factory=list)
    #: ``{image: [path]}``: licence files byte-identical to the project's own
    #: declared licence file.
    first_party_licence_files: dict[str, list[str]] = field(default_factory=dict)
    #: The same claims, each ``{"image", "path", "sha256"}``, for the inventory.
    first_party_licence_claims: list[dict[str, str]] = field(default_factory=list)
    #: ``(image, what)`` for every JavaScript package manager an image holds.
    package_managers: list[tuple[str, str]] = field(default_factory=list)
    #: The text of each image's ``/usr/share/doc/idp/SOURCES.txt``, which the image
    #: build writes to say which of its components' source the release publishes.
    sources_lists: dict[str, str] = field(default_factory=dict)


#: Where an image says which of its components' source the release publishes.
SOURCES_LIST = "usr/share/doc/idp/SOURCES.txt"
#: The note on a group of data files with no licence file beside them.
DATA_TERMS_NOT_STATED = "no licence or terms are stated for these files in the image"


@dataclass
class ImageView:
    """An image's layers stacked: what a container started from it would see."""

    hashes: dict[str, list[str]] = field(default_factory=dict)
    symlinks: dict[str, str] = field(default_factory=dict)
    licence_files: dict[str, str] = field(default_factory=dict)
    identifying: dict[str, str] = field(default_factory=dict)
    #: The SHA-256 of each licence file's own bytes.
    licence_sha256: dict[str, str] = field(default_factory=dict)

    def apply(self, scan: dict[str, Any]) -> None:
        for whiteout in scan["whiteouts"]:
            directory, _, base = whiteout.rpartition("/")
            if base == ".wh..wh..opq":
                self._remove_prefix(directory + "/")
            else:
                target = (directory + "/" if directory else "") + base[len(".wh.") :]
                self._remove(target)
                self._remove_prefix(target + "/")
        self.hashes.update(scan["hashes"])
        self.symlinks.update(scan["symlinks"])
        self.licence_files.update(scan["licence_files"])
        self.identifying.update(scan["identifying"])
        self.licence_sha256.update(scan.get("licence_sha256", {}))

    def _remove(self, path: str) -> None:
        for table in (
            self.hashes,
            self.symlinks,
            self.licence_files,
            self.identifying,
            self.licence_sha256,
        ):
            table.pop(path, None)

    def _remove_prefix(self, prefix: str) -> None:
        for table in (
            self.hashes,
            self.symlinks,
            self.licence_files,
            self.identifying,
            self.licence_sha256,
        ):
            for key in [k for k in table if k.startswith(prefix)]:
                del table[key]

    def exists(self, path: str) -> bool:
        return (
            path in self.hashes or path in self.symlinks or path in self.licence_files
        )

    def resolve_dir(self, directory: str) -> str:
        """``directory`` with symbolic links at its own path followed (Debian links
        one package's documentation directory to another's)."""
        for _hop in range(8):
            target = self.symlinks.get(directory)
            if not target:
                break
            if target.startswith("/"):
                directory = target.lstrip("/")
            else:
                parent = directory.rsplit("/", 1)[0]
                directory = f"{parent}/{target}" if parent else target
        return directory


def os_release(view: ImageView) -> str:
    text = view.identifying.get("etc/os-release") or view.identifying.get(
        "usr/lib/os-release", ""
    )
    for line in text.splitlines():
        if line.startswith("PRETTY_NAME="):
            return line.split("=", 1)[1].strip().strip('"')
    return ""


def _apt_sources_signed(view: ImageView) -> tuple[bool, str]:
    sources = {
        path: text
        for path, text in view.identifying.items()
        if path.startswith("etc/apt/sources.list")
    }
    if not sources:
        return (
            False,
            "the image has no apt sources, so the packages' origin cannot be read",
        )
    hosts: set[str] = set()
    keyrings: set[str] = set()
    for path, text in sources.items():
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith(("URIs:", "deb ", "deb-src ")):
                hosts.update(re.findall(r"https?://([^/\s]+)", line))
            if line.startswith("Signed-By:"):
                keyrings.add(line.split(":", 1)[1].strip())
            bracket = re.search(r"signed-by=([^\]\s]+)", line)
            if bracket:
                keyrings.add(bracket.group(1))
    foreign = sorted(h for h in hosts if h not in DEBIAN_ARCHIVE_HOSTS)
    if not hosts:
        return False, "the apt sources name no repository"
    if foreign:
        return (
            False,
            f"the apt sources name repositories other than Debian's: {', '.join(foreign)}",
        )
    if keyrings != {DEBIAN_KEYRING}:
        return False, (
            "the apt sources do not restrict every repository to the Debian archive "
            f"keyring ({', '.join(sorted(keyrings)) or 'no Signed-By'})"
        )
    return True, ""


#: What Debian's slim images tell dpkg not to unpack (``path-exclude`` in
#: ``/etc/dpkg/dpkg.cfg.d/docker``): their packages' files there are recorded but
#: never installed, so their absence is not a removal. Copyright files are
#: checked on their own.
DEBIAN_SLIM_PATHS = (
    "usr/share/doc/",
    "usr/share/man/",
    "usr/share/info/",
    "usr/share/locale/",
    "usr/share/groff/",
    "usr/share/lintian/",
    "usr/share/linda/",
)


#: rpm digest algorithms the layer scan does not record, read again when needed.
REHASHED_ALGORITHMS = frozenset({"sha1", "sha384", "sha512"})


def _rehasher(
    blob_dir: Path, layer_digests: list[str]
) -> Callable[[set[str], str], dict[str, str]]:
    """``rehash(paths, algorithm)``: each path's digest in the image's top layer
    holding it, read from the layer blobs."""

    def rehash(paths: set[str], algorithm: str) -> dict[str, str]:
        found: dict[str, str] = {}
        for digest in layer_digests:
            blob = blob_dir / digest.split(":", 1)[1]
            with (
                gzip.open(blob, "rb") as stream,
                tarfile.open(fileobj=stream, mode="r|") as tar,
            ):
                for member in tar:
                    name = layers.normalise(member.name)
                    if name in paths and member.isfile():
                        handle = tar.extractfile(member)
                        if handle is not None:
                            found[name] = hashlib.new(
                                algorithm, handle.read(), usedforsecurity=False
                            ).hexdigest()
        return found

    return rehash


def distribution_check(
    image: str,
    view: ImageView,
    rpm_packages: list[dict[str, Any]],
    deb_packages: list[dict[str, str]],
    md5sums: dict[str, dict[str, str]],
    unread_databases: list[str],
    rehash: Callable[[set[str], str], dict[str, str]] | None = None,
) -> DistributionCheck | None:
    """Whether ``image``'s OS packages may be referred to their distribution.

    ``None`` when the image holds no OS package. See the module docstring for the
    conditions; every failed one is a reason in the result. The layer scan records
    each file's SHA-256 and MD5; for an rpm database that records SHA-1, SHA-384 or
    SHA-512, ``rehash(paths, algorithm)`` reads those files' digests from the
    layers. A digest algorithm that cannot be compared, or an image none of whose
    files could be compared, fails the check.
    """
    if not rpm_packages and not deb_packages and not unread_databases:
        return None
    reasons: list[str] = []
    signers: set[str] = set()
    checked = 0
    distribution = os_release(view) or "an unnamed distribution"
    if unread_databases:
        reasons.append(
            f"a package database could not be read: {', '.join(unread_databases)}"
        )
    manager = ""
    if rpm_packages:
        manager = "rpm"
        if not view.exists("usr/bin/rpm") or not any(
            view.exists(f"usr/bin/{tool}")
            for tool in ("dnf", "microdnf", "yum", "dnf5")
        ):
            reasons.append("the rpm package manager is not in the image")
        unsigned, foreign, modified, licence_missing = [], [], [], []
        uncomparable: set[str] = set()
        pending: list[tuple[str, str, str, str]] = []
        absent: list[str] = []
        for package in rpm_packages:
            name = package.get("name", "?")
            if "error" in package:
                reasons.append(f"an rpm header could not be read ({package['error']})")
                continue
            if name == "gpg-pubkey":
                continue
            if not package.get("signed"):
                unsigned.append(name)
            elif package.get("signer"):
                signers.add(package["signer"])
            if not str(package.get("vendor", "")).startswith(RPM_DISTRIBUTION_VENDORS):
                foreign.append(f"{name} ({package.get('vendor') or 'no vendor'})")
            algorithm = str(package.get("digest_algorithm") or "")
            column = {"sha256": 0, "md5": 1}.get(algorithm)
            if column is None and (
                algorithm not in REHASHED_ALGORITHMS or rehash is None
            ):
                uncomparable.add(algorithm or "an unrecorded algorithm")
            for path, digest, flags, verify in package.get("files", []):
                if flags & rpmdb.FILE_LICENSE and not view.exists(path):
                    licence_missing.append(f"{name}: /{path}")
                # As rpm -V: a configuration file may be edited, a ghost is never
                # installed, and a file whose verify flags leave out the digest (a
                # cache the package regenerates) is not compared.
                if not digest or flags & (rpmdb.FILE_CONFIG | rpmdb.FILE_GHOST):
                    continue
                if not verify & rpmdb.VERIFY_DIGEST:
                    continue
                # A merged /usr records /lib64/x and installs usr/lib64/x.
                current = view.hashes.get(path) or view.hashes.get(merged_usr(path))
                if current is None:
                    present = view.exists(path) or view.exists(merged_usr(path))
                    if not present and not path.startswith(layers.UNHASHED_ROOTS):
                        absent.append(f"{name}: /{path}")
                    continue
                if column is None:
                    if algorithm in REHASHED_ALGORITHMS and rehash is not None:
                        pending.append((name, path, digest, algorithm))
                    continue
                checked += 1
                if current[column] != digest:
                    modified.append(f"{name}: /{path}")
        for algorithm in sorted({item[3] for item in pending}):
            wanted = {
                candidate
                for _name, path, _digest, alg in pending
                if alg == algorithm
                for candidate in (path, merged_usr(path))
            }
            assert rehash is not None
            found = rehash(wanted, algorithm)
            for name, path, digest, alg in pending:
                if alg != algorithm:
                    continue
                current = found.get(path) or found.get(merged_usr(path))
                if current is None:
                    uncomparable.add(f"{algorithm} (a file could not be read again)")
                    continue
                checked += 1
                if current != digest:
                    modified.append(f"{name}: /{path}")
        if uncomparable:
            reasons.append(
                "the rpm database records file digests as "
                + ", ".join(sorted(uncomparable))
                + ", which this check cannot compare"
            )
        if unsigned:
            reasons.append(
                f"{len(unsigned)} rpm packages carry no vendor signature: {', '.join(sorted(unsigned)[:10])}"
            )
        if foreign:
            reasons.append(
                f"{len(foreign)} rpm packages are not from {' or '.join(RPM_DISTRIBUTION_VENDORS)}: {', '.join(sorted(foreign)[:10])}"
            )
        if modified:
            reasons.append(
                f"{len(modified)} files differ from their rpm package: {', '.join(sorted(modified)[:10])}"
            )
        if licence_missing:
            reasons.append(
                f"{len(licence_missing)} rpm licence files are missing: {', '.join(sorted(licence_missing)[:10])}"
            )
        if absent:
            reasons.append(
                f"{len(absent)} files an rpm package installed are not in the image: "
                f"{', '.join(sorted(absent)[:10])}"
            )
    if deb_packages:
        manager = "dpkg" if not manager else manager + " and dpkg"
        if not view.exists("usr/bin/dpkg") or not view.exists("usr/bin/apt-get"):
            reasons.append(
                "the dpkg and apt package managers are not both in the image"
            )
        signed, why = _apt_sources_signed(view)
        if not signed:
            reasons.append(why)
        modified, missing_copyright = [], []
        removed: list[str] = []
        for package in deb_packages:
            name = package["name"].split(":", 1)[0]
            directory = view.resolve_dir(f"usr/share/doc/{name}")
            if not view.exists(f"{directory}/copyright"):
                missing_copyright.append(name)
            for path, digest in md5sums.get(name, {}).items():
                # A merged /usr records /lib64/x and installs usr/lib64/x.
                current = view.hashes.get(path) or view.hashes.get(merged_usr(path))
                if current is None:
                    present = view.exists(path) or view.exists(merged_usr(path))
                    if not present and not path.startswith(layers.UNHASHED_ROOTS):
                        if not path.startswith(DEBIAN_SLIM_PATHS):
                            removed.append(f"{name}: /{path}")
                    continue
                checked += 1
                if current[1] != digest:
                    modified.append(f"{name}: /{path}")
        if modified:
            reasons.append(
                f"{len(modified)} files differ from their Debian package: {', '.join(sorted(modified)[:10])}"
            )
        if removed:
            reasons.append(
                f"{len(removed)} files a Debian package installed are not in the image: "
                f"{', '.join(sorted(removed)[:10])}"
            )
        if missing_copyright:
            reasons.append(
                f"{len(missing_copyright)} Debian packages have no /usr/share/doc/<package>/copyright: "
                f"{', '.join(sorted(missing_copyright)[:10])}"
            )
    if manager and not checked:
        reasons.append(
            "no file of its packages could be compared with the digest the package "
            "manager recorded"
        )
    return DistributionCheck(
        image=image,
        distribution=distribution,
        manager=manager,
        packages=len(rpm_packages) + len(deb_packages),
        passed=not reasons,
        reasons=reasons,
        signers=sorted(signers),
        files_checked=checked,
    )


def dist_declared(dist: dict[str, Any]) -> str:
    """A Python distribution's licence fields, verbatim, joined."""
    parts = []
    if dist.get("license_expression"):
        parts.append(f"License-Expression: {dist['license_expression']}")
    if dist.get("license"):
        text = dist["license"]
        if dist.get("license_multiline"):
            text += " [first line of a multi-line License field]"
        parts.append(f"License: {text}")
    if dist.get("classifiers"):
        parts.append(
            "Classifier: "
            + "; ".join(c.replace("License :: ", "") for c in dist["classifiers"])
        )
    return " | ".join(parts)


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass
class ReferenceArchive:
    """A vendor release archive whose members an image may carry unpacked."""

    product: str
    version: str
    path: Path
    members: dict[str, str]  # sha256 -> member name
    licence_texts: dict[str, str]


def read_reference_archives(paths: Iterable[Path]) -> list[ReferenceArchive]:
    import hashlib

    archives = []
    for path in sorted(Path(p) for p in paths):
        match = _ARCHIVE_NAME.match(path.name)
        if not match or not path.is_file():
            continue
        try:
            with zipfile.ZipFile(path) as archive:
                members, texts = {}, {}
                for info in archive.infolist():
                    if info.is_dir():
                        continue
                    data = archive.read(info)
                    members[hashlib.sha256(data).hexdigest()] = info.filename
                    if layers.licence_name(info.filename.rsplit("/", 1)[-1]):
                        texts[info.filename] = data.decode("utf-8", "replace")
        except (OSError, zipfile.BadZipFile):
            continue
        archives.append(
            ReferenceArchive(
                match.group("product"), match.group("version"), path, members, texts
            )
        )
    return archives


@dataclass
class KnownExecutable:
    """An executable the image build copies in from a pinned upstream image."""

    path: str
    name: str
    version: str
    homepage: str
    note: str


class _Collector:
    def __init__(self) -> None:
        self.components: dict[tuple[str, str, str, str], Component] = {}
        self.texts: dict[str, str] = {}

    def add(
        self,
        image: str,
        component: Component,
        texts: dict[str, str] | Iterable[str] = (),
    ) -> Component:
        existing = self.components.get(component.key)
        if existing is None:
            self.components[component.key] = existing = component
        existing.images.add(image)
        if isinstance(texts, dict):
            for text in texts.values():
                digest = layers.text_digest(text)
                self.texts[digest] = text
                existing.texts.add(digest)
        else:
            existing.texts.update(texts)
        for note in component.notes:
            if note not in existing.notes:
                existing.notes.append(note)
        return existing


def _named_from_text(texts: Iterable[str]) -> str:
    named = [licences.identify_text(t) for t in texts]
    named = sorted({n for n in named if n})
    return " AND ".join(named)


def inventory(
    layout_dir: Path,
    *,
    cache_dir: Path | None = None,
    maven_repositories: Iterable[Path] = (),
    reference_archives: Iterable[Path] = (),
    known_executables: Iterable[KnownExecutable] = (),
    first_party_python: Iterable[str] = (),
    first_party_maven_groups: Iterable[str] = (),
    first_party_licence_sha256: Iterable[str] = (),
    workers: int = 4,
    log: Callable[[str], None] = lambda _message: None,
) -> ImageInventory:
    """The components of every image in ``layout_dir`` (see the module docstring).

    A licence file whose bytes have a SHA-256 in ``first_party_licence_sha256``
    (an extension's own ``LICENSE``, declared in its ``feature.yaml``) is the
    project's own: it is listed in :attr:`ImageInventory.first_party_licence_files`
    and not as a third-party component. Only identical bytes qualify.
    """
    layout_dir = Path(layout_dir)
    data = json.loads((layout_dir / "images.json").read_text(encoding="utf-8"))
    records = data.get("images") or []
    blob_dir = layout_dir / "blobs" / "sha256"
    first_party = {_canonical(n) for n in first_party_python}
    for record in records:
        for entry in (record.get("lock") or {}).get("firstParty") or []:
            first_party.add(_canonical(re.split(r"[\[ =<>]", entry, maxsplit=1)[0]))
    image_layers: dict[str, list[str]] = {}
    for record in records:
        listed = record.get("layers")
        if not listed:
            manifest = json.loads(
                (blob_dir / record["digest"].split(":", 1)[1]).read_bytes()
            )
            listed = manifest.get("layers", [])
        image_layers[record["key"]] = [layer["digest"] for layer in listed]
    unique = sorted({d for digests in image_layers.values() for d in digests})
    scans: dict[str, dict[str, Any]] = {}
    unread: list[str] = []

    def scan(digest: str) -> tuple[str, dict[str, Any]]:
        return digest, layers.scan_layer_cached(
            blob_dir / digest.split(":", 1)[1], cache_dir
        )

    # Largest first, so the longest scans do not start last.
    ordered = sorted(
        unique, key=lambda d: -(blob_dir / d.split(":", 1)[1]).stat().st_size
    )
    with concurrent.futures.ThreadPoolExecutor(max(1, workers)) as pool:
        for count, (digest, result) in enumerate(pool.map(scan, ordered), 1):
            scans[digest] = result
            log(f"  scanned layer {count}/{len(ordered)} {digest[:19]}")

    repositories = java.MavenRepositories(maven_repositories)
    archives = read_reference_archives(reference_archives)
    executables = {known.path: known for known in known_executables}
    collector = _Collector()
    for layer in scans.values():
        collector.texts.update(layer["texts"])
    checks: dict[str, DistributionCheck] = {}
    first_party_found: set[str] = set()
    own_licences = set(first_party_licence_sha256)
    own_licence_files: dict[str, list[str]] = {}
    own_licence_claims: list[dict[str, str]] = []
    package_managers: set[tuple[str, str]] = set()
    sources_lists: dict[str, str] = {}
    jar_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}

    for image, digests in sorted(image_layers.items()):
        view = ImageView()
        rpm_by_name: dict[tuple[str, str], dict[str, Any]] = {}
        deb_status: list[dict[str, str]] | None = None
        md5sums: dict[str, dict[str, str]] = {}
        unread_db: list[str] = []
        dists: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        dist_records: dict[str, list[str]] = {}
        vendored: list[str] = []
        elf_files: dict[str, dict[str, Any]] = {}
        data_files: dict[str, int] = {}
        dpkg_owned: set[str] = set()
        dist_owned: set[str] = set()
        known_paths: set[str] = set()
        for digest in digests:
            layer = scans[digest]
            view.apply(layer)
            for database in layer["rpmdbs"]:
                for package in database["packages"]:
                    rpm_by_name[(package.get("name", "?"), package.get("arch", ""))] = (
                        package
                    )
            unread_db.extend(layer["rpmdb_unread"])
            if layer["dpkg"] is not None:
                deb_status = layer["dpkg"]
            md5sums.update(layer["md5sums"])
            for dist in layer["dists"]:
                dists[dist["path"]] = (dist, layer)
            dist_records.update(layer["dist_records"])
            for jar in layer["jars"]:
                if jar["path"].startswith("var/lang/"):
                    continue  # the Java runtime's own modules, listed with the runtime
                cache_key = (digest, jar["path"])
                if cache_key not in jar_cache:
                    jar_cache[cache_key] = java.components(
                        jar, repositories, first_party_maven_groups
                    )
                for found in jar_cache[cache_key]:
                    declared = "; ".join(found["licenses"])
                    declared_from = "metadata"
                    if not declared and found["licence_texts"]:
                        declared = _named_from_text(found["licence_texts"].values())
                        declared_from = "text" if declared else "metadata"
                    collector.add(
                        image,
                        Component(
                            "maven" if ":" in found["name"] else "java",
                            found["name"],
                            found["version"],
                            declared,
                            declared_from=declared_from,
                            evidence=f"/{jar['path']}: {found['how']}",
                        ),
                        found["licence_texts"],
                    )
            for path, archive in layer["provider_archives"].items():
                match = _PROVIDER.search(path)
                texts = {m: layer["texts"][d] for m, d in archive["licences"].items()}
                collector.add(
                    image,
                    Component(
                        "binary",
                        f"terraform-provider-{match.group('name')}"
                        if match
                        else path.rsplit("/", 1)[-1],
                        match.group("version") if match else "",
                        _named_from_text(texts.values()),
                        declared_from="text",
                        evidence=f"/{path} (release archive; licence from the archive's own files)",
                    ),
                    texts,
                )
            for path, executable in layer["executables"].items():
                _add_executable(
                    collector, image, path, executable, archives, executables
                )
            vendored.extend(layer["vendored_libs"])
            for path, what in layer.get("package_managers", []):
                package_managers.add((image, f"/{path} ({what})"))
            for path, info in layer["elf_files"].items():
                elf_files[path] = info
            data_files.update(layer["data_files"])
            dpkg_owned.update(layer["dpkg_files"])
            for files in layer["dist_files"].values():
                dist_owned.update(files)
            known_paths.update(layer["executables"])
            known_paths.update(layer["provider_archives"])

        _add_pip_vendored(collector, image, view)
        listed_sources = view.licence_files.get(SOURCES_LIST)
        if listed_sources in collector.texts:
            sources_lists[image] = collector.texts[listed_sources]
        attached: set[str] = set()
        wheel_texts: dict[str, set[str]] = {}
        for path, (dist, layer) in sorted(dists.items()):
            name = dist.get("name") or path.rsplit("/", 1)[-1]
            if is_first_party(name, first_party):
                first_party_found.add(name)
                continue
            files = {
                p: view.licence_files.get(p) or layer["licence_files"][p]
                for p in layer["licence_files"]
                if p.startswith(path + "/")
            }
            for listed in dist_records.get(path, []):
                if listed in view.licence_files:
                    files[listed] = view.licence_files[listed]
            # The licence texts the image build adds for a distribution whose wheel
            # only points to them (pyphen's COPYING.* in /usr/share/doc/idp/pyphen/).
            files.update(
                {
                    p: d
                    for p, d in view.licence_files.items()
                    if p.startswith(f"{layers.PROJECT_DOC_DIR}{_canonical(name)}/")
                }
            )
            attached.update(files)
            wheel_texts.setdefault(_canonical(name), set()).update(files.values())
            _add_wheel_licence_directories(collector, image, name, path, files)
            collector.add(
                image,
                Component(
                    "python",
                    name,
                    dist.get("version", ""),
                    dist_declared(dist),
                    evidence=f"/{path}",
                    homepage=dist.get("home_page", ""),
                ),
                set(files.values()),
            )
        _add_vendored_libraries(collector, image, vendored, wheel_texts)
        _add_runtimes(collector, image, view, attached)
        _add_licence_directories(collector, image, view, attached)

        rpm_packages = [rpm_by_name[k] for k in sorted(rpm_by_name)]
        deb_packages = deb_status or []
        check = distribution_check(
            image,
            view,
            rpm_packages,
            deb_packages,
            md5sums,
            unread_db,
            rehash=_rehasher(blob_dir, digests),
        )
        if check is not None:
            checks[image] = check
        if unread_db:
            unread.extend(f"{image}: {path}" for path in unread_db)
        for package in rpm_packages:
            if package.get("name") == "gpg-pubkey":
                continue
            if "error" in package:
                collector.add(
                    image,
                    Component(
                        "rpm", "unreadable rpm header", "", "", notes=[package["error"]]
                    ),
                )
                continue
            texts = set()
            for path, _digest, flags, _verify in package.get("files", []):
                if flags & rpmdb.FILE_LICENSE and path in view.licence_files:
                    texts.add(view.licence_files[path])
                    attached.add(path)
            for path, digest in view.licence_files.items():
                if path.startswith(f"usr/share/licenses/{package['name']}/"):
                    texts.add(digest)
                    attached.add(path)
            epoch = f"{package['epoch']}:" if package.get("epoch") else ""
            component = collector.add(
                image,
                Component(
                    "rpm",
                    package["name"],
                    f"{epoch}{package.get('version', '')}-{package.get('release', '')}",
                    package.get("license", ""),
                    evidence=f"rpm database; source rpm {package.get('sourcerpm', '')}; vendor {package.get('vendor', '')}",
                    source_name=_srpm(package.get("sourcerpm", ""))[0],
                    source_version=_srpm(package.get("sourcerpm", ""))[1],
                    homepage=package.get("url", ""),
                    distribution=check.distribution if check else "",
                ),
                texts,
            )
            if check and check.referable:
                component.referred_images.add(image)
        for package in deb_packages:
            name = package["name"].split(":", 1)[0]
            directory = view.resolve_dir(f"usr/share/doc/{name}")
            copyright_digest = view.licence_files.get(f"{directory}/copyright")
            texts = set()
            declared, declared_from = "", "metadata"
            if copyright_digest:
                texts.add(copyright_digest)
                attached.add(f"{directory}/copyright")
                text = collector.texts.get(copyright_digest, "")
                short = sorted(
                    {m.strip() for m in re.findall(r"^License:\s*(\S.*)$", text, re.M)}
                )
                if short:
                    declared = "; ".join(short)
                    for licence in short:
                        for token in re.split(
                            r"\s+(?:or|and|with)\s+|[,()]", licence, flags=re.I
                        ):
                            common = _common_licence(view, token.strip())
                            if common:
                                texts.add(common)
                else:
                    declared_from = "text"
                    declared = (
                        _named_from_text([text])
                        or common_licence_references(text)
                        or licences.identify_all(text)
                    )
                    for referenced in common_licence_references(text).split(" AND "):
                        common = _common_licence(view, referenced)
                        if common:
                            texts.add(common)
            component = collector.add(
                image,
                Component(
                    "deb",
                    name,
                    package["version"],
                    declared,
                    declared_from=declared_from,
                    evidence=(
                        f"dpkg status; source package {package.get('source') or name}; "
                        + (
                            f"/{directory}/copyright"
                            if copyright_digest
                            else "no copyright file in the image"
                        )
                    ),
                    homepage=package.get("homepage", ""),
                    distribution=check.distribution if check else "",
                    source_name=_deb_source(package)[0],
                    source_version=_deb_source(package)[1],
                ),
                texts,
            )
            if check and check.referable:
                component.referred_images.add(image)
        rpm_owned = {
            path
            for package in rpm_packages
            for path, *_rest in package.get("files", [])
        }
        owned = {
            merged_usr(path)
            for path in rpm_owned
            | dpkg_owned
            | dist_owned
            | known_paths
            | set(vendored)
        }
        runtime_roots = _runtime_roots(view)
        owned |= _add_copied_packages(
            collector, image, elf_files, owned, rpm_packages, view
        )
        _add_project_doc_directories(collector, image, view)
        _add_unowned_binaries(collector, image, elf_files, owned, runtime_roots)
        _add_data_files(
            collector,
            image,
            data_files,
            owned,
            runtime_roots,
            view,
            modifications(view, collector.texts),
        )
        claimed = _add_loose_licence_files(
            collector, image, view, attached, owned, own_licences
        )
        if claimed:
            own_licence_files[image] = sorted(f"/{p}" for p in claimed)
            own_licence_claims.extend(
                {"image": image, "path": f"/{p}", "sha256": view.licence_sha256[p]}
                for p in sorted(claimed)
            )

    for digest, layer in sorted(scans.items()):
        if layer.get("unreadable"):
            unread.append(
                f"layer {digest} could not be read as a tar stream ({layer['unreadable']})"
            )
        for path, size in layer["large_licence_files"].items():
            unread.append(
                f"/{path} is a licence file of {size} bytes, too large to reproduce"
            )
    used = {d for c in collector.components.values() for d in c.texts}
    result = ImageInventory(
        components=sorted(collector.components.values(), key=lambda c: c.key),
        texts={d: collector.texts[d] for d in used if d in collector.texts},
        checks=checks,
        images=sorted(image_layers),
        unread=sorted(set(unread)),
        first_party=sorted(first_party_found),
        first_party_licence_files={k: sorted(v) for k, v in own_licence_files.items()},
        first_party_licence_claims=own_licence_claims,
        package_managers=sorted(package_managers),
        sources_lists=sources_lists,
    )
    finalise_declared(result)
    from . import upstream_licences

    upstream_licences.apply(
        result.components,
        result.texts,
        upstream_licences.load(upstream_licences.IMAGES_REGISTRY),
    )
    return result


def _common_licence(view: ImageView, token: str) -> str:
    """The digest of ``usr/share/common-licenses/<token>`` (Debian), if present."""
    if not token:
        return ""
    base = token.rstrip("+")
    for candidate in (
        base,
        base.replace(".0", ""),
        re.sub(r"-or-later$|-only$", "", base),
    ):
        digest = view.licence_files.get(f"usr/share/common-licenses/{candidate}")
        if digest:
            return digest
    return ""


def _add_executable(
    collector: _Collector,
    image: str,
    path: str,
    executable: dict[str, Any],
    archives: list[ReferenceArchive],
    known: dict[str, KnownExecutable],
) -> None:
    for archive in archives:
        member = archive.members.get(executable["sha256"])
        if member:
            collector.add(
                image,
                Component(
                    "binary",
                    archive.product,
                    archive.version,
                    _named_from_text(archive.licence_texts.values()),
                    declared_from="text",
                    evidence=(
                        f"/{path} is byte-identical to {member} in the vendor release "
                        f"archive {archive.path.name}; licence from that archive, which the "
                        "image does not carry"
                    ),
                ),
                archive.licence_texts,
            )
            return
    entry = known.get(path)
    if entry:
        collector.add(
            image,
            Component(
                "binary",
                entry.name,
                entry.version,
                "",
                evidence=f"/{path}; {entry.note}",
                homepage=entry.homepage,
                notes=["the image carries no licence file for it"],
            ),
        )
        return
    collector.add(
        image,
        Component(
            "binary",
            f"unidentified executable /{path}",
            "",
            "",
            evidence=f"sha256 {executable['sha256']}",
            notes=["not identified"],
        ),
    )


def _add_runtimes(
    collector: _Collector, image: str, view: ImageView, attached: set[str]
) -> None:
    for path, text in sorted(view.identifying.items()):
        match = re.match(
            r"^(?P<prefix>(?:.*/)?)include/(?P<py>python3\.\d+)/patchlevel\.h$", path
        )
        if match:
            version = re.search(r'#define\s+PY_VERSION\s+"([^"]+)"', text)
            licence_path = f"{match.group('prefix')}lib/{match.group('py')}/LICENSE.txt"
            digest = view.licence_files.get(licence_path)
            if digest:
                attached.add(licence_path)
            collector.add(
                image,
                Component(
                    "runtime",
                    "CPython",
                    version.group(1) if version else "",
                    "",
                    declared_from="text",
                    evidence=f"/{path}"
                    + (f"; licence /{licence_path}" if digest else ""),
                ),
                {digest} if digest else set(),
            )
        if path == "var/lang/release":
            fields = dict(re.findall(r'^(\w+)="?([^"\n]*)"?$', text, re.M))
            legal = {
                p: d
                for p, d in view.licence_files.items()
                if p.startswith("var/lang/legal/")
            }
            attached.update(legal)
            own = view.licence_files.get("var/lang/legal/java.base/LICENSE")
            named = licences.identify_text(collector.texts.get(own, "")) if own else ""
            collector.add(
                image,
                Component(
                    "runtime",
                    "Java runtime"
                    + (
                        f" ({fields['IMPLEMENTOR']})"
                        if fields.get("IMPLEMENTOR")
                        else ""
                    ),
                    fields.get("JAVA_RUNTIME_VERSION")
                    or fields.get("JAVA_VERSION", ""),
                    named,
                    declared_from="text",
                    evidence=(
                        "/var/lang/release; licence /var/lang/legal/java.base/LICENSE, with "
                        "the notices of the code it includes under /var/lang/legal/"
                    ),
                ),
                set(legal.values()),
            )


def _add_project_doc_directories(
    collector: _Collector, image: str, view: ImageView
) -> None:
    """Each ``/usr/share/doc/idp/<name>/`` directory no component of the image claims
    by name is one component, as a ``/licenses/<name>/`` directory is.

    The image build puts the licence texts of a library the base image ships
    without one there (``gdbm``, ``libxcrypt``), and of a Python distribution whose
    wheel only points to them (``pyphen``); those are attached to the component of
    that name. A directory of any other name holds the licence of something the
    image copies in on its own, such as the Test Set Generator's Indie Flower font
    (``indie-flower``), and is listed with its text.
    """
    groups: dict[str, dict[str, str]] = {}
    for path, digest in view.licence_files.items():
        if not path.startswith(layers.PROJECT_DOC_DIR):
            continue
        parts = path[len(layers.PROJECT_DOC_DIR) :].split("/")
        if len(parts) >= 2:
            groups.setdefault(parts[0], {})[path] = digest
    claimed = {
        _canonical(c.name)
        for c in collector.components.values()
        if image in c.images and c.kind != "licence-directory"
    }
    for name, files in sorted(groups.items()):
        if _canonical(name) in claimed:
            continue
        collector.add(
            image,
            Component(
                "licence-directory",
                name,
                "",
                "",
                declared_from="text",
                evidence=f"/{layers.PROJECT_DOC_DIR}{name}/ in the image",
            ),
            set(files.values()),
        )


def _add_licence_directories(
    collector: _Collector, image: str, view: ImageView, attached: set[str]
) -> None:
    """Each ``/licenses/<name>/`` directory the image build adds is one component."""
    groups: dict[str, dict[str, str]] = {}
    for path, digest in view.licence_files.items():
        parts = path.split("/")
        if parts[0] == "licenses" and len(parts) >= 3:
            groups.setdefault(parts[1], {})[path] = digest
    for name, files in sorted(groups.items()):
        attached.update(files)
        collector.add(
            image,
            Component(
                "licence-directory",
                name,
                "",
                "",
                declared_from="text",
                evidence=f"/licenses/{name}/ in the image",
            ),
            set(files.values()),
        )


def _add_loose_licence_files(
    collector: _Collector,
    image: str,
    view: ImageView,
    attached: set[str],
    owned: AbstractSet[str] = frozenset(),
    own_licences: AbstractSet[str] = frozenset(),
) -> set[str]:
    """Licence files no package accounts for, one component per directory.

    Only here can a file be claimed as the project's own (``own_licences``, the
    SHA-256 of a declared first-party licence file's bytes): a file that belongs to
    a package, a wheel, an npm package, a jar, an rpm or dpkg package, a vendored
    library or a ``/licenses/`` directory never reaches this point, so a component
    the inventory identified is never removed or re-attributed. Returns the paths
    claimed.
    """
    groups: dict[str, dict[str, str]] = {}
    claimed: set[str] = set()
    for path, digest in view.licence_files.items():
        if path in attached or path.startswith(_OWNED_LICENCE_ROOTS):
            continue
        if (
            _SITE_PACKAGES.search(path)
            or "/node_modules/" in f"/{path}"
            or ".dist-info/" in path
        ):
            continue
        # A file a package manager installed is never claimed; it is listed as it
        # would be without a declaration.
        if (
            own_licences
            and merged_usr(path) not in owned
            and view.licence_sha256.get(path) in own_licences
        ):
            claimed.add(path)
            continue
        groups.setdefault(path.rsplit("/", 1)[0] if "/" in path else "", {})[path] = (
            digest
        )
    for directory, files in sorted(groups.items()):
        collector.add(
            image,
            Component(
                "other",
                f"licence files in /{directory}" if directory else "licence files in /",
                "",
                "",
                declared_from="text",
                evidence=", ".join(f"/{p}" for p in sorted(files)),
                notes=["licence files found in the image outside any package metadata"],
            ),
            set(files.values()),
        )
    return claimed


def finalise_declared(inventory_: ImageInventory) -> None:
    """Name the licence of each component declared only by its text."""
    for component in inventory_.components:
        if not component.declared and component.declared_from == "text":
            component.declared = _named_from_text(
                inventory_.texts.get(d, "") for d in component.texts
            )


#: A package name the project itself publishes from its checkout (``idp_common``,
#: ``idp-sdk``, an extension's ``idp_mp_entitlement``).
_FIRST_PARTY_NAME = re.compile(r"^idp[-_]")


def is_first_party(name: str, first_party: set[str]) -> bool:
    """Whether a Python distribution is the project's own code, not third-party."""
    canonical = _canonical(name)
    return canonical in first_party or bool(_FIRST_PARTY_NAME.match(canonical))


def merged_usr(path: str) -> str:
    """A path with ``/bin``, ``/sbin`` and ``/lib*`` written under ``/usr``.

    On a merged-/usr system (Debian 12, Amazon Linux 2023) those are links into
    ``/usr``, and a package manager may record either spelling of the same file.
    """
    return re.sub(r"^(bin|sbin|lib|lib64|libx32)/", r"usr/\1/", path)


def common_licence_references(text: str) -> str:
    """The licences a Debian copyright file names by ``/usr/share/common-licenses/``."""
    names = sorted(
        set(
            re.findall(
                r"/usr/share/common-licenses/([A-Za-z0-9.+_-]+[A-Za-z0-9+])", text
            )
        )
    )
    return " AND ".join(names)


def _srpm(source_rpm: str) -> tuple[str, str]:
    match = re.fullmatch(r"(.+)-([^-]+-[^-]+)\.src\.rpm", source_rpm or "")
    return (match.group(1), match.group(2)) if match else ("", "")


def _deb_source(package: dict[str, str]) -> tuple[str, str]:
    """A Debian binary package's source package and its version (``Source: x (v)``)."""
    source = (package.get("source") or "").strip()
    match = re.fullmatch(r"(\S+)(?:\s+\((\S+)\))?", source)
    if not source or not match:
        return package["name"].split(":", 1)[0], package.get("version", "")
    return match.group(1), match.group(2) or package.get("version", "")


def _library_stem(file_name: str) -> str:
    """``libbrotlicommon-3ecfe81c.so.1.1.0`` -> ``brotlicommon``."""
    stem = _AUDITWHEEL_HASH.sub("", file_name)
    stem = re.sub(r"\.so(?:\.[0-9.]+)?$", "", stem)
    stem = re.sub(r"[-_.]?[0-9][0-9.]*$", "", stem)
    return re.sub(r"^lib", "", stem).lower()


_SECTION_BREAK = re.compile(r"\n-{4,}\n")


def library_sections(text: str) -> list[tuple[set[str], str]]:
    """A wheel licence file split into sections, each with the words that head it.

    Wheels that vendor libraries list each one's licence in a section of their own,
    after a line of dashes: Pillow heads each with the library's name (``AOM``), and
    opencv-python with a sentence naming it (``libvpx is redistributed within ...``).
    """
    sections = []
    for section in _SECTION_BREAK.split(text):
        lines = [line.strip() for line in section.strip().splitlines() if line.strip()][
            :3
        ]
        words = {
            re.sub(r"^lib", "", word.lower())
            for word in re.findall(r"[A-Za-z][A-Za-z0-9+_-]{2,}", " ".join(lines))
        }
        if words:
            sections.append((words, section))
    return sections


#: Libraries that a wheel's licence file lists under the name of the project they
#: belong to, not under their own: opencv-python's heads FFmpeg's libraries with
#: "FFmpeg is redistributed ..." and Qt's with "Qt 5 is redistributed ...". Each is
#: ``(stem pattern, pattern the section's first line starts with)``.
_LIBRARY_PROJECTS = (
    (
        re.compile(
            r"^(?:avcodec|avdevice|avfilter|avformat|avutil|postproc|swresample|swscale)$"
        ),
        re.compile(r"^FFmpeg\b", re.I),
    ),
    (re.compile(r"^qt5[a-z]+$"), re.compile(r"^Qt\s*5\b")),
)


def _section_for(stem: str, sections: list[tuple[set[str], str]]) -> str:
    for library, heading in _LIBRARY_PROJECTS:
        if library.match(stem):
            for _words, section in sections:
                if heading.match(section.strip()):
                    return section
    for words, section in sections:
        for word in words:
            if len(word) < 3:
                continue
            if stem == word or (len(word) >= 4 and stem.startswith(word)):
                return section
    for words, section in sections:
        for word in words:
            common = len(os.path.commonprefix([stem, word]))
            if common >= 5 and common >= 0.7 * min(len(stem), len(word)):
                return section
    return ""


def _own_statement(stem: str, section: str) -> str:
    """The licence a section states for this library in so many words, if it does.

    xz's notice, for one, lists different licences for different files and says
    ``liblzma is in the public domain``; that statement, not the GPL it quotes for
    its scripts, is the library's licence.
    """
    flat = " ".join(section.split())
    name = rf"\b(?:lib)?{re.escape(stem)}\b"
    if re.search(name + r"[^.]{0,40}\bis in the public domain", flat, re.IGNORECASE):
        return "Public domain"
    if re.search(name + r"[^.]{0,60}(?:\b0BSD\b|BSD Zero Clause)", flat, re.IGNORECASE):
        return "0BSD"
    return ""


def _add_vendored_libraries(
    collector: "_Collector",
    image: str,
    vendored: list[str],
    wheel_texts: dict[str, set[str]],
) -> None:
    """Each library a wheel bundles in ``<package>.libs/``, with its licence where the
    wheel's own licence file has a section for it."""
    for lib in sorted(set(vendored)):
        match = layers._VENDORED_LIB.search(lib)
        if not match:
            continue
        owner = match.group("dir")[: -len(".libs")]
        texts = wheel_texts.get(_canonical(owner), set())
        stem = _library_stem(match.group("lib"))
        # The allowlist names these components exactly, so both branches use it.
        name = f"{_AUDITWHEEL_HASH.sub('', match.group('lib'))} (in the {owner} wheel)"
        if stem in GCC_RUNTIME_LIBRARIES:
            # Recognised by its file name: its licence and texts are GCC's, from the
            # registry, not a guess from the wheel's files. Without the registry
            # entry it is a blocker, not a misattribution.
            collector.add(
                image,
                Component(
                    "native-library",
                    name,
                    "",
                    "",
                    evidence=f"/{lib}",
                    notes=[f"a GCC runtime library bundled inside the {owner} wheel"],
                    homepage="https://gcc.gnu.org/",
                    registry_name=GCC_RUNTIME_ENTRY,
                ),
            )
            continue
        declared, notes = "", []
        for digest in sorted(texts):
            section = _section_for(
                stem, library_sections(collector.texts.get(digest, ""))
            )
            if section:
                declared = (
                    _own_statement(stem, section)
                    or licences.identify_all(section)
                    or ""
                )
                heading = " ".join(section.strip().splitlines()[0].split())[:60]
                notes.append(
                    f"bundled inside the {owner} wheel; its licence is the section "
                    f"headed {heading!r} of that wheel's licence file"
                    + (
                        ""
                        if declared
                        else ", which names no licence this generator recognises"
                    )
                )
                break
        if not notes:
            notes.append(
                f"bundled inside the {owner} wheel, whose licence files have no section "
                "naming it; the licence texts listed are the wheel's"
            )
        collector.add(
            image,
            Component(
                "native-library",
                name,
                "",
                declared,
                declared_from="text",
                evidence=f"/{lib}",
                notes=notes,
            ),
            texts,
        )


def _add_pip_vendored(collector: "_Collector", image: str, view: ImageView) -> None:
    """The packages pip vendors, from its ``pip/_vendor/vendor.txt``.

    pip ships them inside its own package, without metadata or licence files of
    their own, and lists each with its version in that file; each is a component
    (their licences come from :mod:`.upstream_licences`).
    """
    for path, text in sorted(view.identifying.items()):
        if not path.endswith("pip/_vendor/vendor.txt"):
            continue
        for line in text.splitlines():
            match = re.match(r"^\s*([A-Za-z0-9._-]+)==([^\s;#]+)", line)
            if not match:
                continue
            collector.add(
                image,
                Component(
                    "python",
                    match.group(1),
                    match.group(2),
                    "",
                    evidence=f"/{path} (vendored inside pip)",
                    notes=["vendored inside pip, which carries no licence file for it"],
                ),
            )


def _add_wheel_licence_directories(
    collector: "_Collector", image: str, dist: str, dist_dir: str, files: dict[str, str]
) -> None:
    """A component for each file in a subdirectory of a wheel's licence directory.

    pypdfium2 ships the licences of what its ``libpdfium.so`` is built from (FreeType,
    zlib, libjpeg-turbo and others) as ``licenses/BUILD_LICENSES/<component>.txt``;
    each such file is a component of its own, bundled in the wheel.
    """
    prefix = re.compile(
        re.escape(dist_dir) + r"/(?:licenses|LICENSES|licences)/[^/]+/(?P<file>[^/]+)$"
    )
    for path, digest in sorted(files.items()):
        match = prefix.match(path)
        if not match:
            continue
        stem = re.sub(r"\.(?:txt|md|rst)$", "", match.group("file"), flags=re.I)
        # pypdfium2 writes a shared licence once and points to it from each file
        # (``#include ./SHARED/Apache-2.0.txt``); the text is that file's too.
        digests = {digest}
        text = collector.texts.get(digest, "")
        for included in re.findall(r"^#include\s+(\S+)\s*$", text, flags=re.M):
            target = posixpath.normpath(
                posixpath.join(posixpath.dirname(path), included)
            )
            if target in files:
                digests.add(files[target])
                text += "\n" + collector.texts.get(files[target], "")
        collector.add(
            image,
            Component(
                "native-library",
                f"{stem} (in the {dist} wheel)",
                "",
                licences.identify_all(text),
                declared_from="text",
                evidence=f"/{path}",
                notes=[
                    f"built into the {dist} wheel's binaries; listed by its licence file"
                ],
            ),
            digests,
        )


def _runtime_roots(view: ImageView) -> tuple[str, ...]:
    """Paths that belong to a language runtime the notice lists as one component."""
    roots = []
    for path in view.identifying:
        match = re.match(
            r"^(?P<prefix>(?:.*/)?)include/(?P<py>python3\.\d+)/patchlevel\.h$", path
        )
        if match:
            prefix, version = match.group("prefix"), match.group("py")
            roots += [
                f"{prefix}lib/{version}/",
                f"{prefix}lib/lib{version}",
                f"{prefix}lib/libpython3",
                f"{prefix}bin/python3",
                f"{prefix}include/{version}/",
            ]
        if path == "var/lang/release":
            roots.append("var/lang/")
    return tuple(roots)


def _add_unowned_binaries(
    collector: "_Collector",
    image: str,
    elf_files: dict[str, dict[str, Any]],
    owned: set[str],
    runtime_roots: tuple[str, ...],
) -> None:
    """Every library or executable no package, wheel, runtime or archive accounts for.

    A Go program is named with the Go modules its build information lists. Its
    modules under the program's own module host are the program's own code and
    are counted with it rather than named, because that host can be one a reader
    cannot reach; every other module is a component of its own.
    """
    for path, info in sorted(elf_files.items()):
        if merged_usr(path) in owned or (
            runtime_roots and path.startswith(runtime_roots)
        ):
            continue
        go = info.get("go")
        if go:
            own_host = (go.get("path") or (go.get("main") or [""])[0]).split("/", 1)[0]
            own = [
                d for d in go["deps"] if own_host and d[0].split("/", 1)[0] == own_host
            ]
            notes = [
                f"a Go program (built with {go.get('go') or 'an unknown Go version'}); its "
                "build information lists the modules below"
                + (
                    f", and {len(own)} more of the program's own modules, under its own "
                    "module host, which are not named"
                    if own
                    else ""
                )
            ]
            if go.get("unsupported"):
                notes = [
                    "a Go program whose build information is in a format this generator does not read"
                ]
            collector.add(
                image,
                Component(
                    "binary",
                    f"Go program /{path}",
                    "",
                    "",
                    evidence=f"/{path}",
                    notes=notes,
                ),
            )
            if go.get("go"):
                collector.add(
                    image,
                    Component(
                        "go-module",
                        "Go standard library",
                        go["go"],
                        "",
                        evidence=f"compiled into /{path} (Go build information)",
                        homepage="https://go.dev",
                        notes=["the Go toolchain's runtime and standard library"],
                    ),
                )
            for dep in go["deps"]:
                if dep in own:
                    continue
                module, version = dep[0], dep[1]
                collector.add(
                    image,
                    Component(
                        "go-module",
                        module,
                        version,
                        "",
                        evidence=f"linked into /{path} (Go build information)",
                        notes=[
                            "a Go binary carries no licence text for the modules it links"
                        ],
                    ),
                )
            continue
        collector.add(
            image,
            Component(
                "binary",
                f"unattributed binary /{path}",
                "",
                "",
                evidence=f"/{path}: an ELF file no package, wheel, runtime or release archive accounts for",
                notes=["not identified"],
            ),
        )


def _add_copied_packages(
    collector: "_Collector",
    image: str,
    elf_files: dict[str, dict[str, Any]],
    owned: set[str],
    rpm_packages: list[dict[str, Any]],
    view: ImageView,
) -> set[str]:
    """Files a distribution built but its package manager does not own, by package.

    The AWS Lambda base image copies Amazon Linux libraries (readline, gdbm, bzip2,
    xz, libxcrypt) into ``/var/lang/lib`` for its Python runtime. Each carries the
    ``.note.package`` Amazon Linux stamps into what it builds, naming the rpm and
    its version; the files are listed as that package, with the licence and licence
    files of the same source package where the image has it installed. Returns the
    paths it accounted for.
    """
    groups: dict[tuple[str, str, str], list[str]] = {}
    for path, info in sorted(elf_files.items()):
        note = info.get("package")
        if not note or merged_usr(path) in owned:
            continue
        groups.setdefault(
            (note.get("type", ""), note["name"], note.get("version", "")), []
        ).append(path)
    accounted: set[str] = set()
    for (kind, name, version), paths in sorted(groups.items()):
        installed = [
            p for p in rpm_packages if _srpm(p.get("sourcerpm", ""))[0] == name
        ]
        texts: set[str] = set()
        for package in installed:
            for path, _digest, flags, _verify in package.get("files", []):
                if flags & rpmdb.FILE_LICENSE and path in view.licence_files:
                    texts.add(view.licence_files[path])
        # The licence files the image build adds for a library the base image ships
        # without one (/usr/share/doc/idp/<name>/, as LMA's /usr/share/doc/lma/).
        added = {
            p: d
            for p, d in view.licence_files.items()
            if p.startswith(f"{layers.PROJECT_DOC_DIR}{name}/")
        }
        texts.update(added.values())
        declared = "; ".join(
            sorted({p.get("license", "") for p in installed if p.get("license")})
        )
        declared_from = "metadata"
        if not declared and texts:
            declared = _named_from_text(
                collector.texts.get(d, "") for d in sorted(texts)
            )
            declared_from = "text"
        collector.add(
            image,
            Component(
                "copied-package",
                name,
                version,
                declared,
                declared_from=declared_from,
                evidence=(
                    f"{len(paths)} files carrying the {kind} package note "
                    f"({name} {version}) outside the package manager: "
                    + ", ".join(f"/{p}" for p in paths)
                ),
                notes=[
                    "licence and licence files from the installed "
                    + ", ".join(sorted(p["name"] for p in installed))
                    + " package of the same source"
                    if installed
                    else "no package of the same source is installed in the image"
                ]
                + (
                    [
                        "licence files in the image at "
                        + ", ".join(f"/{p}" for p in sorted(added))
                    ]
                    if added
                    else []
                ),
                source_name=name,
                source_version=version,
            ),
            texts,
        )
        accounted.update(merged_usr(p) for p in paths)
    return accounted


MODIFICATIONS_FILE = "licenses/MODIFICATIONS.md"


def modifications(view: ImageView, texts: dict[str, str]) -> dict[str, dict[str, Any]]:
    """The licence the image's ``/licenses/MODIFICATIONS.md`` states for each file.

    The notice a build writes for files it modified (the decider image's model
    files): one ``### /<path>`` heading per file, each followed by a ``Licence:``
    line. Returns ``{path: {"licence", "texts"}}``, where ``texts`` are the digests
    of the document itself and of the licence files it names under ``/licenses/``.
    """
    digest = view.licence_files.get(MODIFICATIONS_FILE)
    if not digest:
        return {}
    text = texts.get(digest, "")
    named = {
        view.licence_files[p.lstrip("/")]
        for p in re.findall(r"/licenses/[^\s,;)]+[^\s,;).]", text)
        if p.lstrip("/") in view.licence_files
    }
    found: dict[str, dict[str, Any]] = {}
    for match in re.finditer(r"^###\s+/(\S+)\s*$(.*?)(?=^###\s|\Z)", text, re.M | re.S):
        licence = re.search(
            r"^Licence:\s*(.+?)(?:\s*\(.*\))?\.?\s*$", match.group(2), re.M
        )
        if licence:
            found[match.group(1)] = {
                "licence": licence.group(1).strip(),
                "texts": {digest} | named,
            }
    return found


def _add_data_files(
    collector: "_Collector",
    image: str,
    data_files: dict[str, int],
    owned: set[str],
    runtime_roots: tuple[str, ...],
    view: ImageView,
    stated: dict[str, dict[str, Any]] | None = None,
) -> None:
    """Documents, images, fonts, datasets and model files no package accounts for.

    Grouped by directory. A licence file in the same directory, or in one of its two
    parents, states their terms; a group with none is listed with no licence, which
    makes it a blocker.
    """
    groups: dict[str, list[str]] = {}
    for path in sorted(data_files):
        if merged_usr(path) in owned or (
            runtime_roots and path.startswith(runtime_roots)
        ):
            continue
        if "/node_modules/" in f"/{path}" or path.startswith(
            ("usr/share/", "licenses/")
        ):
            continue
        groups.setdefault(path.rsplit("/", 1)[0] if "/" in path else "", []).append(
            path
        )
    stated = stated or {}
    for directory, paths in sorted(groups.items()):
        if paths and all(p in stated for p in paths):
            licence = " AND ".join(sorted({stated[p]["licence"] for p in paths}))
            collector.add(
                image,
                Component(
                    "data",
                    f"data files in /{directory}",
                    "",
                    licence,
                    evidence=f"{len(paths)} files, each listed with its licence in /{MODIFICATIONS_FILE}: "
                    + ", ".join(f"/{p}" for p in paths[:5]),
                    notes=[f"licence as /{MODIFICATIONS_FILE} in the image states it"],
                ),
                set().union(*(stated[p]["texts"] for p in paths)),
            )
            continue
        texts = {}
        candidates = [directory]
        parent = directory
        for _level in range(2):
            if "/" not in parent:
                break
            parent = parent.rsplit("/", 1)[0]
            candidates.append(parent)
        for candidate in candidates:
            texts = {
                p: d
                for p, d in view.licence_files.items()
                if p.rsplit("/", 1)[0] == candidate
            }
            if texts:
                break
        shown = ", ".join(p.rsplit("/", 1)[-1] for p in paths[:5])
        collector.add(
            image,
            Component(
                "data",
                f"data files in /{directory}",
                "",
                "",
                declared_from="text",
                evidence=f"{len(paths)} files ({sum(data_files[p] for p in paths)} bytes): {shown}"
                + (", ..." if len(paths) > 5 else ""),
                notes=[] if texts else [DATA_TERMS_NOT_STATED],
            ),
            set(texts.values()),
        )
