# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Read one image layer as data and record the third-party software it carries.

A layer is a gzip-compressed tar stream (``blobs/sha256/<hex>`` of the OCI
layout). :func:`scan_layer` reads it once, front to back, and keeps:

* every Python distribution's ``METADATA`` (``*.dist-info``) or ``PKG-INFO``
  (``*.egg-info``), and the licence files its ``RECORD`` lists;
* rpm databases (``rpmdb.sqlite``), parsed by :mod:`.rpmdb`, and the paths of any
  rpm database in a format this reader does not parse, so that it can be listed
  as unread rather than skipped;
* the dpkg status file and each package's ``md5sums``;
* every jar (:mod:`.java` reads it) and every zip under
  ``opt/idp-terraform/providers/`` (a packed provider archive);
* licence and copyright files anywhere, their text content-addressed;
* a few files by path that identify a runtime (``var/lang/release``, a CPython
  ``patchlevel.h``, ``os-release``, the apt sources) and the executables under
  the paths in :data:`NOTABLE_EXECUTABLE_DIRS`, by SHA-256;
* every ELF file (library or executable) by path, with the Go modules a Go
  executable was linked from (its build information block), and every data file
  (documents, images, fonts, datasets, model weights) by path and size;
* the dpkg file lists and each distribution's ``RECORD`` libraries and data, so
  that a file a package owns is attributed to that package;
* the SHA-256 and MD5 of every regular file outside the project's own trees
  (:data:`UNHASHED_ROOTS`), so that a distribution package's files can be checked
  against the digests its package manager recorded;
* symbolic links and whiteouts, which the image's file view needs.

Nothing in the layer is executed or imported. The result is plain JSON and is
cached by layer digest (:func:`scan_layer_cached`): a layer is immutable by name,
so a cached scan never goes stale; :data:`SCAN_VERSION` is part of the cache path
so that a change to what is recorded rescans every layer.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import tarfile
import zipfile
import zlib
from email.parser import HeaderParser
from pathlib import Path
from typing import Any

from . import java, rpmdb

#: Bumped whenever the recorded shape changes, so every cached scan is redone.
SCAN_VERSION = 9

#: Basenames read as licence text wherever they appear.
LICENCE_FILE = re.compile(
    r"^(LICEN[CS]E|COPYING|NOTICE|COPYRIGHT|PATENTS|UNLICENSE|"
    r"THIRD[-_ ]?PARTY|ThirdPartyNotices|ADDITIONAL_LICENSE_INFO|ASSEMBLY_EXCEPTION)",
    re.IGNORECASE,
)
#: Code and data files that only carry a licence-like name (the notice generator's
#: own ``licences.py`` and ``notice.py``, as LMA's UI build excludes
#: ``license-update.mjs``).
_CODE_FILE = re.compile(
    r"\.(?:py[cdo]?|[cm]?[jt]sx?|json|css|map|sh|class|so(?:\.\d+)*)$",
    re.IGNORECASE,
)


def licence_name(base: str) -> bool:
    """Whether a file named ``base`` is read as licence text wherever it appears."""
    return bool(LICENCE_FILE.match(base)) and not _CODE_FILE.search(base)


#: Directories whose every file is licence text.
LICENCE_DIRS = (
    "usr/share/common-licenses/",
    "usr/share/licenses/",
    "licenses/",
    "var/lang/legal/",
)
#: A licence file larger than this is recorded by size and path, not text.
MAX_TEXT_BYTES = 1_000_000

RPMDB_SQLITE = ("var/lib/rpm/rpmdb.sqlite", "usr/lib/sysimage/rpm/rpmdb.sqlite")
#: rpm database formats this reader does not parse; recorded so that they are
#: reported as unread.
RPMDB_OTHER = (
    "var/lib/rpm/Packages",
    "var/lib/rpm/Packages.db",
    "usr/lib/sysimage/rpm/Packages",
    "usr/lib/sysimage/rpm/Packages.db",
)
DPKG_STATUS = "var/lib/dpkg/status"
DPKG_INFO = "var/lib/dpkg/info/"
#: Small text files kept by path because they identify a runtime or a distribution.
IDENTIFYING_FILES = re.compile(
    r"^(etc/os-release|usr/lib/os-release|etc/system-release|etc/debian_version|"
    r"var/lang/release|etc/apt/sources\.list|etc/apt/sources\.list\.d/[^/]+|"
    r"(?:.*/)?include/python3\.\d+/patchlevel\.h|"
    r"(?:.*/)?site-packages/pip/_vendor/vendor\.txt)$"
)
#: Executables recorded by SHA-256 so that they can be matched to a release archive.
NOTABLE_EXECUTABLE_DIRS = ("opt/idp-terraform/bin/", "opt/extensions/")
PROVIDER_ARCHIVES = "opt/idp-terraform/providers/"
#: Trees holding the project's code and the language runtimes; their files are not
#: hashed (no distribution package owns them).
UNHASHED_ROOTS = (
    "var/task/",
    "var/lang/",
    "var/runtime/",
    "opt/",
    "usr/local/",
    "tmp/",
)
#: A wheel's PEP 639 licence directory: every file in it is licence text, whatever
#: its name (pypdfium2's ``licenses/BUILD_LICENSES/freetype.txt``, for example).
_DIST_LICENCE_DIR = re.compile(
    r"\.(?:dist-info|egg-info)/(?:licenses|LICENSES|licences)/"
)
#: The project's own documentation directory in each image (LMA's
#: ``/usr/share/doc/lma/``): the notice, SOURCES.txt, and the licence files of the
#: libraries AWS's Python runtime carries without one. Every file in it is read.
PROJECT_DOC_DIR = "usr/share/doc/idp/"
#: The notice the publish itself adds to each image: not an input to the scan, so a
#: layout that already carries it reads the same as one that does not.
OWN_NOTICE = PROJECT_DOC_DIR + "THIRD-PARTY-LICENSES.txt"
#: JavaScript package managers no published image may hold (LMA's rule): the
#: commands each installs, refused in a ``bin`` or ``.bin`` directory, and the
#: package names refused in a ``package.json``.
PACKAGE_MANAGER_COMMANDS = frozenset(
    {"npm", "npx", "corepack", "yarn", "yarnpkg", "pnpm", "pnpx"}
)
PACKAGE_MANAGER_PACKAGES = frozenset({"npm", "corepack", "yarn", "pnpm"})
#: A package.json larger than this is not read for its name.
MAX_PACKAGE_JSON = 4 * 1024 * 1024
#: A shared library or an executable's ELF header.
ELF_MAGIC = b"\x7fELF"
#: Where a Go toolchain writes the module list it linked (``go version -m`` reads it).
GO_BUILDINFO_MAGIC = b"\xff Go buildinf:"
#: Files the notice lists as data (documents, images, fonts, datasets, models).
DATA_FILE = re.compile(
    r"\.(?:pdf|png|jpe?g|gif|tiff?|bmp|webp|svg|ico|ttf|otf|woff2?|eot|pfb|afm|"
    r"csv|tsv|parquet|jsonl|ndjson|arrow|feather|xlsx?|docx?|pptx?|odt|"
    r"gguf|safetensors|onnx|pt|pth|ckpt|h5|pb|tflite|npy|npz|pkl|joblib|msgpack)$",
    re.IGNORECASE,
)
#: RECORD entries kept per distribution: its libraries and data files.
_RECORDED = re.compile(r"\.so(?:\.[0-9.]+)?$|\.dylib$|\.pyd$")
_DIST_DIR = re.compile(r"^(?P<dir>.*?[^/]+\.(?:dist-info|egg-info))/(?P<rest>.+)$")
_VENDORED_LIB = re.compile(r"(?:^|/)(?P<dir>[^/]+\.libs)/(?P<lib>[^/]+\.so[^/]*)$")


def normalise(name: str) -> str:
    while name.startswith("./"):
        name = name[2:]
    return name.lstrip("/")


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", "replace").replace("\r\n", "\n")


def text_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_metadata(raw: bytes) -> dict[str, Any]:
    """The licence-relevant fields of a ``METADATA`` or ``PKG-INFO`` file."""
    message = HeaderParser().parsestr(_text(raw))
    licence = (message.get("License") or "").strip()
    lines = licence.splitlines()
    return {
        "name": message.get("Name") or "",
        "version": message.get("Version") or "",
        "license_expression": (message.get("License-Expression") or "").strip(),
        "license": lines[0][:300] if lines else "",
        "license_multiline": len(lines) > 1,
        "classifiers": [
            value
            for value in message.get_all("Classifier") or []
            if value.startswith("License ::")
        ],
        "home_page": message.get("Home-page") or "",
    }


def record_licence_paths(raw: bytes, dist_dir: str) -> list[str]:
    """The licence files a distribution's ``RECORD`` lists, as paths in the layer.

    ``RECORD`` paths are relative to the directory holding the ``.dist-info``, so a
    licence file the package carries inside its own tree (a vendored library's
    ``LICENSE``) is attributed to that distribution rather than left loose.
    """
    root = dist_dir.rsplit("/", 1)[0] if "/" in dist_dir else ""
    found = []
    for line in _text(raw).splitlines():
        path = line.rsplit(",", 2)[0] if line.count(",") >= 2 else line
        base = path.rsplit("/", 1)[-1]
        if path and licence_name(base) and not path.startswith("../"):
            found.append(f"{root}/{path}" if root else path)
    return found


def record_paths(raw: bytes, dist_dir: str) -> list[str]:
    """The libraries and data files a distribution's ``RECORD`` lists, as layer paths."""
    root = dist_dir.rsplit("/", 1)[0] if "/" in dist_dir else ""
    found = []
    for line in _text(raw).splitlines():
        path = line.rsplit(",", 2)[0] if line.count(",") >= 2 else line
        if (
            path
            and not path.startswith("../")
            and (_RECORDED.search(path) or DATA_FILE.search(path))
        ):
            found.append(f"{root}/{path}" if root else path)
    return found


def parse_dpkg_status(raw: bytes) -> list[dict[str, str]]:
    """The installed packages of a dpkg status file."""
    packages = []
    for paragraph in _text(raw).split("\n\n"):
        fields: dict[str, str] = {}
        for line in paragraph.splitlines():
            if line and not line[0].isspace() and ":" in line:
                key, value = line.split(":", 1)
                fields[key.strip()] = value.strip()
        status = fields.get("Status", "")
        if fields.get("Package") and status.endswith(" installed"):
            packages.append(
                {
                    "name": fields["Package"],
                    "version": fields.get("Version", ""),
                    "source": fields.get("Source", ""),
                    "arch": fields.get("Architecture", ""),
                    "maintainer": fields.get("Maintainer", ""),
                    "homepage": fields.get("Homepage", ""),
                }
            )
    return packages


def parse_md5sums(raw: bytes) -> dict[str, str]:
    sums = {}
    for line in _text(raw).splitlines():
        digest, _, path = line.partition("  ")
        if digest and path:
            sums[normalise(path)] = digest.strip()
    return sums


def _zip_licences(raw: bytes) -> dict[str, str]:
    """``{member: text}`` of the licence files in a zip given as bytes."""
    found: dict[str, str] = {}
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        return found
    for info in archive.infolist():
        base = info.filename.rsplit("/", 1)[-1]
        if licence_name(base) and info.file_size <= MAX_TEXT_BYTES:
            found[info.filename] = _text(archive.read(info))
    return found


def wants_text(name: str) -> bool:
    if name == OWN_NOTICE:
        return False
    base = name.rsplit("/", 1)[-1]
    return bool(
        licence_name(base)
        or name.startswith(LICENCE_DIRS)
        or _DIST_LICENCE_DIR.search(name)
        or name.startswith(PROJECT_DOC_DIR)
        or (name.startswith("usr/share/doc/") and base == "copyright")
    )


def _uvarint(data: bytes, position: int) -> tuple[int, int]:
    value = shift = 0
    while position < len(data):
        byte = data[position]
        position += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, position
        shift += 7
    raise ValueError("truncated varint")


#: The ``.note.package`` an Amazon Linux build stamps into every ELF file it makes
#: (systemd's package-metadata format): which rpm, at which version, it came from.
PACKAGE_NOTE = re.compile(rb'\{"type":"(?:rpm|deb)"[^{}]{0,400}\}')
#: ELF files larger than this are recorded by path without being read for notes.
MAX_ELF_READ = 256 * 1024 * 1024


def package_note(raw: bytes) -> dict[str, str] | None:
    """The package an ELF file says it was built in, from its ``.note.package``."""
    match = PACKAGE_NOTE.search(raw)
    if not match:
        return None
    try:
        note = json.loads(match.group(0))
    except ValueError:
        return None
    if not isinstance(note, dict) or not note.get("name"):
        return None
    return {k: str(v) for k, v in note.items() if isinstance(v, (str, int))}


def go_buildinfo(raw: bytes) -> dict[str, Any] | None:
    """The Go version and modules a Go binary was linked from, or ``None``.

    Reads the build information block Go 1.18 and later write inline (flag bit 2):
    the Go version string, then the module list ``go version -m`` prints, framed by
    16-byte sentinels. ``{"go", "path", "main", "deps"}``; ``deps`` is a list of
    ``[module path, version, go.sum hash]``. An older binary, whose block holds pointers instead,
    is reported with ``"unsupported": true`` so that it is still listed.
    """
    start = raw.find(GO_BUILDINFO_MAGIC)
    if start < 0 or len(raw) < start + 32:
        return None
    flags = raw[start + 15]
    if not flags & 0x2:
        return {"go": "", "path": "", "main": [], "deps": [], "unsupported": True}
    try:
        length, position = _uvarint(raw, start + 32)
        version = raw[position : position + length].decode("utf-8", "replace")
        length, position = _uvarint(raw, position + length)
        modinfo = raw[position : position + length]
    except ValueError:
        return {"go": "", "path": "", "main": [], "deps": [], "unsupported": True}
    if len(modinfo) >= 33 and modinfo[-17:-16] == b"\n":
        modinfo = modinfo[16:-16]
    info: dict[str, Any] = {"go": version, "path": "", "main": [], "deps": []}
    for line in modinfo.decode("utf-8", "replace").splitlines():
        fields = line.split("\t")
        if fields[0] == "path" and len(fields) > 1:
            info["path"] = fields[1]
        elif fields[0] == "mod" and len(fields) > 2:
            info["main"] = [fields[1], fields[2]]
        elif fields[0] == "dep" and len(fields) > 2:
            info["deps"].append(
                [fields[1], fields[2], fields[3] if len(fields) > 3 else ""]
            )
        elif fields[0] == "=>" and len(fields) > 2 and info["deps"]:
            info["deps"][-1] = [
                fields[1],
                fields[2],
                fields[3] if len(fields) > 3 else "",
            ]
    return info


def empty_scan() -> dict[str, Any]:
    return {
        "scanVersion": SCAN_VERSION,
        "dists": [],
        "dist_records": {},
        "dist_files": {},
        "elf_files": {},
        "data_files": {},
        "dpkg_files": [],
        "package_managers": [],
        "rpmdbs": [],
        "rpmdb_unread": [],
        "dpkg": None,
        "md5sums": {},
        "jars": [],
        "provider_archives": {},
        "licence_files": {},
        "large_licence_files": {},
        "licence_sha256": {},
        "texts": {},
        "identifying": {},
        "executables": {},
        "vendored_libs": [],
        "hashes": {},
        "symlinks": {},
        "whiteouts": [],
    }


def scan_layer(path: Path) -> dict[str, Any]:
    """The scan of one layer blob (see the module docstring)."""
    record = empty_scan()
    with (
        gzip.open(path, "rb") as stream,
        tarfile.open(fileobj=stream, mode="r|") as tar,
    ):
        for member in tar:
            name = normalise(member.name)
            base = name.rsplit("/", 1)[-1]
            if base.startswith(".wh."):
                record["whiteouts"].append(name)
                continue
            parent = name.rsplit("/", 2)[-2] if name.count("/") else ""
            if base in PACKAGE_MANAGER_COMMANDS and parent in ("bin", ".bin"):
                record["package_managers"].append([name, f"the {base} command"])
            if member.issym() or member.islnk():
                record["symlinks"][name] = member.linkname
                continue
            if not member.isfile():
                continue
            vendored = _VENDORED_LIB.search(name)
            if vendored:
                record["vendored_libs"].append(name)
            dist = _DIST_DIR.match(name)
            kind = None
            if dist and dist.group("rest") in ("METADATA", "PKG-INFO"):
                kind = "metadata"
            elif dist and dist.group("rest") == "RECORD":
                kind = "record"
            elif name.startswith(DPKG_INFO) and name.endswith(".list"):
                kind = "dpkg-list"
            elif name in RPMDB_SQLITE:
                kind = "rpmdb"
            elif name in RPMDB_OTHER:
                record["rpmdb_unread"].append(name)
            elif name == DPKG_STATUS:
                kind = "dpkg"
            elif name.startswith(DPKG_INFO) and name.endswith(".md5sums"):
                kind = "md5sums"
            elif name.endswith(".jar"):
                kind = "jar"
            elif name.startswith(PROVIDER_ARCHIVES) and name.endswith(".zip"):
                kind = "provider"
            elif IDENTIFYING_FILES.match(name):
                kind = "identifying"
            elif name.startswith(NOTABLE_EXECUTABLE_DIRS):
                kind = "executable"
            if kind is None and wants_text(name):
                kind = "text"
            # A package.json names the package it belongs to, and is hashed like any
            # other file, since a distribution package may install one. The layer is
            # a stream, so its bytes are read once for both.
            if base == "package.json" and member.size <= MAX_PACKAGE_JSON:
                handle = tar.extractfile(member)
                raw = handle.read() if handle else b""
                try:
                    package_name = json.loads(raw or b"{}").get("name")
                except (ValueError, AttributeError):
                    package_name = None
                if package_name in PACKAGE_MANAGER_PACKAGES:
                    record["package_managers"].append(
                        [name, f"the {package_name} package"]
                    )
                if not name.startswith(UNHASHED_ROOTS):
                    record["hashes"][name] = [
                        hashlib.sha256(raw).hexdigest(),
                        hashlib.md5(raw, usedforsecurity=False).hexdigest(),
                    ]
                continue
            hashed = not name.startswith(UNHASHED_ROOTS)
            if DATA_FILE.search(name) and not wants_text(name):
                record["data_files"][name] = member.size
            handle = tar.extractfile(member)
            if handle is None:
                continue
            if kind is None and not hashed:
                head = handle.read(4)
                if head != ELF_MAGIC:
                    continue
                # A library or an executable: kept by path, with the Go modules an
                # executable was linked from.
                body = head + handle.read() if member.size <= MAX_ELF_READ else head
                record["elf_files"][name] = {
                    "size": member.size,
                    "go": go_buildinfo(body) if member.mode & 0o111 else None,
                    "package": package_note(body),
                }
                continue
            raw = handle.read()
            if raw[:4] == ELF_MAGIC:
                record["elf_files"][name] = {
                    "size": member.size,
                    "go": go_buildinfo(raw) if member.mode & 0o111 else None,
                    "package": package_note(raw),
                }
            if hashed:
                record["hashes"][name] = [
                    hashlib.sha256(raw).hexdigest(),
                    hashlib.md5(raw, usedforsecurity=False).hexdigest(),
                ]
            if kind == "metadata":
                metadata = parse_metadata(raw)
                metadata["path"] = dist.group("dir") if dist else ""
                record["dists"].append(metadata)
            elif kind == "record":
                directory = dist.group("dir") if dist else ""
                record["dist_records"][directory] = record_licence_paths(raw, directory)
                record["dist_files"][directory] = record_paths(raw, directory)
            elif kind == "dpkg-list":
                record["dpkg_files"].extend(
                    normalise(line) for line in _text(raw).splitlines() if line.strip()
                )
            elif kind == "rpmdb":
                try:
                    packages = rpmdb.read_sqlite_database(raw)
                except Exception as error:  # noqa: BLE001 - any unreadable database is reported
                    record["rpmdb_unread"].append(f"{name} ({error})")
                else:
                    record["rpmdbs"].append({"path": name, "packages": packages})
            elif kind == "dpkg":
                record["dpkg"] = parse_dpkg_status(raw)
            elif kind == "md5sums":
                package = base[: -len(".md5sums")].split(":", 1)[0]
                record["md5sums"][package] = parse_md5sums(raw)
            elif kind == "jar":
                record["jars"].append(java.scan_jar(raw, name))
            elif kind == "provider":
                record["provider_archives"][name] = {
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "licences": {
                        member_name: _keep(record, text)
                        for member_name, text in _zip_licences(raw).items()
                    },
                }
            elif kind == "identifying":
                record["identifying"][name] = _text(raw[:20000])
            elif kind == "executable":
                record["executables"][name] = {
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "size": len(raw),
                }
            if kind == "text":
                if len(raw) > MAX_TEXT_BYTES:
                    record["large_licence_files"][name] = len(raw)
                else:
                    record["licence_files"][name] = _keep(record, _text(raw))
                    # The file's own bytes, for an exact comparison: the text above
                    # is decoded and has its line endings normalised.
                    record["licence_sha256"][name] = hashlib.sha256(raw).hexdigest()
    return record


def _keep(record: dict[str, Any], text: str) -> str:
    digest = text_digest(text)
    record["texts"][digest] = text
    return digest


def _scan_or_report(blob: Path) -> dict[str, Any]:
    """:func:`scan_layer`, or an empty scan naming why the layer could not be read."""
    try:
        return scan_layer(blob)
    except (OSError, EOFError, tarfile.TarError, zlib.error) as error:
        record = empty_scan()
        record["unreadable"] = f"{type(error).__name__}: {error}"
        return record


def scan_layer_cached(blob: Path, cache_dir: Path | None) -> dict[str, Any]:
    """:func:`scan_layer`, read from ``cache_dir/v<SCAN_VERSION>/<hex>.json`` when there."""
    if cache_dir is None:
        return _scan_or_report(blob)
    target = Path(cache_dir) / f"v{SCAN_VERSION}" / f"{Path(blob).name}.json"
    if target.is_file():
        try:
            cached = json.loads(target.read_text(encoding="utf-8"))
            if cached.get("scanVersion") == SCAN_VERSION:
                return cached
        except (OSError, ValueError):
            pass
    record = _scan_or_report(blob)
    if record.get("unreadable"):
        return record  # not cached: a later run may read it
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(f".{os.getpid()}.partial")
    partial.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
    partial.replace(target)
    return record
