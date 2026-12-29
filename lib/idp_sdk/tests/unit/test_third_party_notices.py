# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The third-party notice generator (``idp_sdk._core.third_party``), offline.

Every input is synthetic and built here: a small OCI layout whose layers are real
gzip-compressed tar streams (Python distributions, an rpm database made of real
rpm headers, dpkg records, a jar, an executable from a release archive, a
``/licenses/`` directory, a library bundled in a wheel), and a fake npm module
graph over a ``node_modules`` tree. What is pinned, and why:

* **Nothing is dropped.** A component with no licence metadata is listed as
  ``NOT DECLARED``, and one whose licence names no known family is listed as
  declared; both appear in the component list and among the blockers, as does a
  component with no licence text or whose source the bundle lacks. A notice that
  silently left a component out would be wrong in the one way a reader cannot
  detect.
* **The distribution check is computed.** An image whose rpm packages are signed
  and unmodified is referred to its distribution; the same packages with one file
  changed by a later layer, or unsigned, are listed one by one with the reason.
* **Elections apply only while offered,** and each component whose licence asks
  for its source points at its archive in the source bundle, taken from the
  bundle's ``index.json`` rather than listed by hand.
* **The UI bundle carries the full notice,** and a cached bundle without an
  inventory is rebuilt rather than published without one.
* **The publisher uploads both files beside ``images/``**, a second run with
  nothing changed uploads neither, and strict mode refuses a notice with a blocker.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import sqlite3
import struct
import tarfile
import zipfile
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from idp_sdk._core import third_party, webui_bundle
from idp_sdk._core.third_party import (
    images,
    java,
    layers,
    licences,
    notice,
    rpmdb,
    source_index,
    webui,
)

pytestmark = pytest.mark.unit

MIT_TEXT = (
    "MIT License\n\nPermission is hereby granted, free of charge, to any person...\n"
)
APACHE_TEXT = (
    "Apache License\nVersion 2.0, January 2004\nhttp://www.apache.org/licenses/\n"
)
GPL2_TEXT = (
    "GNU GENERAL PUBLIC LICENSE\nVersion 2, June 1991\n\nPreamble\n"
    "(Some other Free Software Foundation software is covered by the GNU Library "
    "General Public License instead.)\n"
)
BUSL_TEXT = "License text copyright (c) 2020 MariaDB Corporation Ab.\nBusiness Source License 1.1\n"


# --------------------------------------------------------------------------- #
# Building the synthetic artifacts
# --------------------------------------------------------------------------- #


def _signature_packet(key_id: bytes) -> bytes:
    """An OpenPGP v4 signature packet whose unhashed area names ``key_id``."""
    unhashed = bytes([9, 16]) + key_id
    body = (
        bytes([4, 0, 1, 8]) + (0).to_bytes(2, "big") + len(unhashed).to_bytes(2, "big")
    )
    body += unhashed + b"\x00\x00"
    return bytes([0x88, len(body)]) + body


def rpm_header(
    name: str,
    *,
    files: list[tuple[str, bytes, int]],
    license: str = "MIT",
    vendor: str = "Amazon Linux",
    signed: bool = True,
) -> bytes:
    """A real rpm v4 header blob (the database form, without the lead magic)."""
    entries: list[tuple[int, int, bytes, int]] = []

    def string(tag, value):
        entries.append((tag, 6, value.encode() + b"\0", 1))

    def strings(tag, values):
        entries.append(
            (tag, 8, b"".join(v.encode() + b"\0" for v in values), len(values))
        )

    def ints(tag, values):
        entries.append(
            (tag, 4, struct.pack(">" + "i" * len(values), *values), len(values))
        )

    string(1000, name)
    string(1001, "1.0")
    string(1002, "1.amzn2023")
    string(1014, license)
    string(1011, vendor)
    string(1044, f"{name}-1.0-1.amzn2023.src.rpm")
    string(1022, "aarch64")
    directories = sorted({"/" + path.rsplit("/", 1)[0] + "/" for path, _, _ in files})
    strings(1118, directories)
    strings(1117, [path.rsplit("/", 1)[1] for path, _, _ in files])
    ints(
        1116,
        [directories.index("/" + path.rsplit("/", 1)[0] + "/") for path, _, _ in files],
    )
    strings(1035, [hashlib.sha256(data).hexdigest() for _, data, _ in files])
    ints(1037, [flags for _, _, flags in files])
    ints(5011, [8])
    if signed:
        packet = _signature_packet(bytes.fromhex("e951904ad832c631"))
        entries.append((268, 7, packet, len(packet)))
    index, data = b"", b""
    for tag, kind, payload, count in entries:
        index += struct.pack(">IIII", tag, kind, len(data), count)
        data += payload
    return struct.pack(">II", len(entries), len(data)) + index + data


def rpm_database(headers: list[bytes], path: Path) -> bytes:
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE Packages (hnum INTEGER PRIMARY KEY, blob BLOB)")
    connection.executemany(
        "INSERT INTO Packages (blob) VALUES (?)", [(h,) for h in headers]
    )
    connection.commit()
    connection.close()
    return path.read_bytes()


def layer_blob(
    files: dict[str, bytes], symlinks: dict[str, str] | None = None
) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for name, target in (symlinks or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tar.addfile(info)
    return gzip.compress(raw.getvalue(), mtime=0)


def metadata(name: str, version: str, *lines: str) -> bytes:
    return (
        "Metadata-Version: 2.4\n"
        f"Name: {name}\nVersion: {version}\n" + "".join(f"{line}\n" for line in lines)
    ).encode()


def jar_bytes(entries: dict[str, bytes]) -> bytes:
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return raw.getvalue()


class Layout:
    """A synthetic OCI layout: blobs plus ``images.json``."""

    def __init__(self, root: Path):
        self.root = root
        (root / "blobs" / "sha256").mkdir(parents=True)
        self.records: list[dict] = []

    def blob(self, data: bytes) -> dict:
        digest = hashlib.sha256(data).hexdigest()
        (self.root / "blobs" / "sha256" / digest).write_bytes(data)
        return {"digest": f"sha256:{digest}", "size": len(data)}

    def image(self, key: str, *blobs: dict, first_party: tuple[str, ...] = ()) -> None:
        self.records.append(
            {
                "key": key,
                "digest": "sha256:" + hashlib.sha256(key.encode()).hexdigest(),
                "recipe": "python",
                "layers": list(blobs),
                "lock": {"firstParty": list(first_party)},
            }
        )

    def write(self) -> Path:
        (self.root / "images.json").write_text(
            json.dumps({"schemaVersion": 1, "images": self.records})
        )
        return self.root


BASH = b"#!/bin/sh\n"


def base_layer(tmp_path: Path, *, signed: bool = True) -> bytes:
    """An Amazon Linux-like base: an rpm database, the package manager, a licence."""
    headers = [
        rpm_header(
            "bash",
            license="GPL-3.0-or-later",
            signed=signed,
            files=[
                ("usr/bin/bash", BASH, 0),
                (
                    "usr/share/licenses/bash/COPYING",
                    GPL2_TEXT.encode(),
                    rpmdb.FILE_LICENSE,
                ),
                ("etc/bashrc", b"edited later\n", rpmdb.FILE_CONFIG),
            ],
        ),
        rpm_header(
            "rpm",
            files=[("usr/bin/rpm", b"rpm\n", 0), ("usr/bin/microdnf", b"dnf\n", 0)],
        ),
    ]
    database = rpm_database(headers, tmp_path / f"rpmdb-{signed}.sqlite")
    return layer_blob(
        {
            "var/lib/rpm/rpmdb.sqlite": database,
            "usr/bin/bash": BASH,
            "usr/bin/rpm": b"rpm\n",
            "usr/bin/microdnf": b"dnf\n",
            "usr/share/licenses/bash/COPYING": GPL2_TEXT.encode(),
            "etc/bashrc": b"changed by the image\n",
            "etc/os-release": b'NAME="Amazon Linux"\nPRETTY_NAME="Amazon Linux 2023"\n',
            "var/lang/include/python3.12/patchlevel.h": b'#define PY_VERSION "3.12.16"\n',
            "var/lang/lib/python3.12/LICENSE.txt": b"PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2\n",
        }
    )


def app_layer() -> bytes:
    """The project's own layer: Python distributions, a jar, binaries, licences."""
    site = "var/lang/lib/python3.12/site-packages"
    archive_member = b"\x7fELF terraform binary"
    return layer_blob(
        {
            f"{site}/goodlib-1.0.dist-info/METADATA": metadata(
                "goodlib", "1.0", "License-Expression: MIT"
            ),
            f"{site}/goodlib-1.0.dist-info/licenses/LICENSE": MIT_TEXT.encode(),
            f"{site}/goodlib-1.0.dist-info/RECORD": b"goodlib/vendored/LICENSE,,\ngoodlib/__init__.py,,\n",
            f"{site}/goodlib/vendored/LICENSE": APACHE_TEXT.encode(),
            f"{site}/silentlib-2.0.dist-info/METADATA": metadata("silentlib", "2.0"),
            f"{site}/oddlib-3.0.dist-info/METADATA": metadata(
                "oddlib", "3.0", "License: Weird Proprietary Terms 1.0"
            ),
            f"{site}/copyleft-4.0.dist-info/METADATA": metadata(
                "copyleft", "4.0", "License-Expression: LGPL-3.0-or-later"
            ),
            f"{site}/idp_common-0.7.1.dist-info/METADATA": metadata(
                "idp_common", "0.7.1", "License: MIT-0"
            ),
            f"{site}/numpy.libs/libgfortran-0123abcd-89abcdef.so.5.0.0": b"\x7fELF",
            "var/task/lib/app.jar": jar_bytes(
                {
                    "META-INF/maven/com.github.javaparser/javaparser-core/pom.properties": (
                        b"groupId=com.github.javaparser\nartifactId=javaparser-core\nversion=3.27.0\n"
                    ),
                    "META-INF/maven/com.github.javaparser/javaparser-core/pom.xml": (
                        b"<project><licenses><license><name>GNU Lesser General Public License</name>"
                        b"</license><license><name>Apache License, Version 2.0</name></license>"
                        b"</licenses></project>"
                    ),
                    "com/github/javaparser/Parser.class": b"parser",
                    "org/mystery/lib/Thing.class": b"mystery",
                }
            ),
            "opt/idp-terraform/bin/terraform": archive_member,
            "opt/extensions/unknown-tool": b"\x7fELF something else",
            "licenses/model-x/LICENSE": APACHE_TEXT.encode(),
            "var/task/vendor/NOTICE": b"Vendored code. Permission is hereby granted, free of charge, to use it.\n",
        }
    )


@pytest.fixture
def layout(tmp_path):
    out = Layout(tmp_path / "oci")
    base = out.blob(base_layer(tmp_path))
    app = out.blob(app_layer())
    unsigned = out.blob(base_layer(tmp_path, signed=False))
    modified = out.blob(layer_blob({"usr/bin/bash": b"#!/bin/sh\n# patched\n"}))
    out.image("good", base, app, first_party=("idp_common[docs]",))
    out.image("patched", base, modified)
    out.image("unsigned", unsigned)
    return out.write()


@pytest.fixture
def terraform_archive(tmp_path):
    path = tmp_path / "archives" / "terraform_1.17.1_linux_arm64.zip"
    path.parent.mkdir()
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("terraform", b"\x7fELF terraform binary")
        archive.writestr("LICENSE.txt", BUSL_TEXT)
    return path


def _inventory(layout, tmp_path, archive=None):
    return images.inventory(
        layout,
        cache_dir=tmp_path / "cache",
        reference_archives=[archive] if archive else [],
        workers=2,
    )


def flat(text: str) -> str:
    """``text`` with its line wrapping undone, for phrases a wrap may split."""
    return " ".join(text.split())


def section(text: str, number: int) -> str:
    """The body of section ``number`` of a rendered notice."""
    body = text.split("\n" + "-" * 78 + f"\n{number}. ", 1)[1]
    return body.split("\n" + "-" * 78 + f"\n{number + 1}. ", 1)[0]


def _by_name(found, name):
    matches = [c for c in found.components if c.name == name]
    assert len(matches) == 1, [c.name for c in found.components]
    return matches[0]


# --------------------------------------------------------------------------- #
# Readers
# --------------------------------------------------------------------------- #


def test_an_rpm_header_is_read_with_its_files_and_signature(tmp_path):
    header = rpm_header(
        "bash", files=[("usr/bin/bash", BASH, 0)], license="GPL-3.0-or-later"
    )
    package = rpmdb.parse_header(header)
    assert (package["name"], package["license"], package["vendor"]) == (
        "bash",
        "GPL-3.0-or-later",
        "Amazon Linux",
    )
    assert package["signed"] and package["signer"] == "e951904ad832c631"
    assert package["files"] == [
        ["usr/bin/bash", hashlib.sha256(BASH).hexdigest(), 0, -1]
    ]
    assert not rpmdb.parse_header(rpm_header("x", files=[], signed=False))["signed"]


def test_an_unreadable_rpm_header_is_reported_not_skipped(tmp_path):
    database = rpm_database(
        [b"\x00\x00\x00\x09\x00\x00\x00\x00"], tmp_path / "bad.sqlite"
    )
    assert "error" in rpmdb.read_sqlite_database(database)[0]


def test_a_layer_scan_is_cached_by_digest(tmp_path):
    blob = tmp_path / ("a" * 64)
    blob.write_bytes(layer_blob({"x/LICENSE": MIT_TEXT.encode()}))
    first = layers.scan_layer_cached(blob, tmp_path / "cache")
    assert (
        tmp_path / "cache" / f"v{layers.SCAN_VERSION}" / f"{'a' * 64}.json"
    ).is_file()
    blob.write_bytes(layer_blob({}))  # a cached digest is never rescanned
    assert layers.scan_layer_cached(blob, tmp_path / "cache") == first


def test_a_licence_is_named_by_its_title_not_by_what_its_preamble_mentions():
    assert licences.identify_text(GPL2_TEXT) == "GPL-2.0"
    assert licences.identify_text(BUSL_TEXT) == "BUSL-1.1"
    assert licences.identify_text(MIT_TEXT) == "MIT"
    assert licences.identify_text(GPL2_TEXT + 'with the "Classpath" exception') == (
        "GPL-2.0 WITH Classpath-exception-2.0"
    )
    assert licences.identify_text("All rights reserved.") == ""


@pytest.mark.parametrize(
    "declared, expected",
    [
        ("", [licences.NOT_DECLARED]),
        ("Weird Proprietary Terms 1.0", [licences.UNRECOGNISED]),
        ("GNU Library or Lesser General Public License (LGPL)", ["LGPL"]),
        ("GPL-2.0-or-later OR LGPL-2.1-or-later OR MPL-1.1", ["LGPL", "GPL", "MPL"]),
        ("License: Apache-2.0", ["Apache"]),
    ],
)
def test_licence_families(declared, expected):
    assert licences.families(declared) == expected


def test_only_copyleft_families_need_their_source_published():
    assert licences.needs_source(["MPL"]) and licences.needs_source(["LGPL", "MIT"])
    assert not licences.needs_source(["MIT", "Apache"])
    # An undetermined licence is a blocker of its own, not a guess either way.
    assert not licences.needs_source([licences.NOT_DECLARED])


def test_a_shaded_class_is_named_by_the_repository_jar_with_the_same_bytes(tmp_path):
    repository = tmp_path / "m2"
    jar_dir = repository / "net" / "sf" / "saxon" / "Saxon-HE" / "12.7"
    jar_dir.mkdir(parents=True)
    (jar_dir / "Saxon-HE-12.7.jar").write_bytes(
        jar_bytes({"net/sf/saxon/Query.class": b"query"})
    )
    (jar_dir / "Saxon-HE-12.7.pom").write_text(
        "<project><licenses><license><name>Mozilla Public License Version 2.0</name></license></licenses></project>"
    )
    other = repository / "net" / "sf" / "saxon" / "Saxon-HE" / "12.6"
    other.mkdir(parents=True)
    (other / "Saxon-HE-12.6.jar").write_bytes(
        jar_bytes({"net/sf/saxon/Query.class": b"older"})
    )
    shaded = java.scan_jar(
        jar_bytes({"net/sf/saxon/Query.class": b"query", "org/odd/X.class": b"x"}),
        "var/task/lib/app.jar",
    )
    found = java.components(shaded, java.MavenRepositories([repository]))
    named = {c["name"]: c for c in found}
    assert named["net.sf.saxon:Saxon-HE"]["version"] == "12.7"
    assert named["net.sf.saxon:Saxon-HE"]["licenses"] == [
        "Mozilla Public License Version 2.0"
    ]
    assert "unidentified classes under org/odd/ in app.jar" in named


# --------------------------------------------------------------------------- #
# The image inventory
# --------------------------------------------------------------------------- #


def test_missing_and_unknown_licences_are_listed_not_dropped(layout, tmp_path):
    found = _inventory(layout, tmp_path)
    assert _by_name(found, "silentlib").declared == ""
    assert _by_name(found, "oddlib").declared == "License: Weird Proprietary Terms 1.0"
    result = notice.build(
        version="9.9.9",
        components=found.components,
        texts=found.texts,
        checks=found.checks.values(),
        images=found.images,
    )
    text = result.text()
    blockers = flat(section(text, 5))
    assert (
        "silentlib 2.0: licence not determined; no licence text in the artifact"
        in blockers
    )
    assert "oddlib 3.0: licence not determined" in blockers
    assert "silentlib 2.0\n      Licence: NOT DECLARED" in text
    assert "oddlib 3.0\n      Licence: License: Weird Proprietary Terms 1.0" in text
    listed = {e.component.name for e in result.entries}
    assert {"silentlib", "oddlib", "goodlib", "copyleft"} <= listed
    document = json.loads(result.json())
    silent = next(c for c in document["components"] if c["name"] == "silentlib")
    assert silent["licenceFamilies"] == [licences.NOT_DECLARED]
    assert silent["blockers"] == [
        "licence not determined",
        "no licence text in the artifact",
    ]
    assert {b["name"] for b in document["blockers"]} >= {"silentlib", "oddlib"}
    assert "goodlib" not in {b["name"] for b in document["blockers"]}


def test_first_party_packages_are_named_but_not_listed(layout, tmp_path):
    found = _inventory(layout, tmp_path)
    assert not [c for c in found.components if c.name == "idp_common"]


def test_licence_files_a_package_carries_in_its_own_tree_are_its_own(layout, tmp_path):
    found = _inventory(layout, tmp_path)
    goodlib = _by_name(found, "goodlib")
    assert {found.texts[d] for d in goodlib.texts} == {MIT_TEXT, APACHE_TEXT}
    assert not [c for c in found.components if "goodlib/vendored" in c.name]


def test_other_artifacts_are_identified(layout, tmp_path, terraform_archive):
    found = _inventory(layout, tmp_path, terraform_archive)
    terraform = _by_name(found, "terraform")
    assert (terraform.version, terraform.declared, terraform.declared_from) == (
        "1.17.1",
        "BUSL-1.1",
        "text",
    )
    unknown = _by_name(found, "unidentified executable /opt/extensions/unknown-tool")
    assert unknown.declared == "" and "not identified" in unknown.notes
    assert _by_name(found, "model-x").declared == "Apache-2.0"
    assert _by_name(found, "CPython").version == "3.12.16"
    assert _by_name(found, "libgfortran.so.5.0.0 (in the numpy wheel)").declared == ""
    assert _by_name(found, "licence files in /var/task/vendor").images == {"good"}
    assert (
        _by_name(
            found, "unidentified classes under org/mystery/lib/ in app.jar"
        ).declared
        == ""
    )


def test_signed_unmodified_os_packages_are_referred_to_their_distribution(
    layout, tmp_path
):
    found = _inventory(layout, tmp_path)
    assert found.checks["good"].passed, found.checks["good"].reasons
    assert found.checks["good"].signers == ["e951904ad832c631"]
    bash = _by_name(found, "bash")
    assert bash.images == {"good", "patched", "unsigned"}
    assert bash.referred_images == {"good"}
    result = notice.build(
        version="9.9.9",
        components=found.components,
        texts=found.texts,
        checks=found.checks.values(),
        images=found.images,
    )
    entry = next(e for e in result.entries if e.component.name == "bash")
    assert entry.images == ["patched", "unsigned"]
    text = result.text()
    assert (
        "Amazon Linux 2023: 1 image (good) contains operating system packages"
        in flat(text)
    )


def test_a_changed_or_unsigned_package_is_listed_in_full_with_the_reason(
    layout, tmp_path
):
    found = _inventory(layout, tmp_path)
    patched, unsigned = found.checks["patched"], found.checks["unsigned"]
    assert (
        not patched.passed
        and "files differ from their rpm package: bash: /usr/bin/bash"
        in patched.reasons[0]
    )
    assert not unsigned.passed and "carry no vendor signature" in unsigned.reasons[0]
    text = notice.build(
        version="9.9.9",
        components=found.components,
        texts=found.texts,
        checks=found.checks.values(),
        images=found.images,
    ).text()
    assert (
        "patched (Amazon Linux 2023): its operating system packages are listed in full"
        in flat(text)
    )
    # A configuration file the image edits is not a modification, as with rpm -V.
    assert not any(
        "etc/bashrc" in r for r in patched.reasons + found.checks["good"].reasons
    )


def test_a_removed_licence_file_fails_the_check(tmp_path):
    out = Layout(tmp_path / "oci")
    base = out.blob(base_layer(tmp_path))
    removed = out.blob(layer_blob({"usr/share/licenses/bash/.wh.COPYING": b""}))
    out.image("stripped", base, removed)
    found = _inventory(out.write(), tmp_path)
    assert any(
        "licence files are missing" in r for r in found.checks["stripped"].reasons
    )


def test_debian_packages_are_checked_against_their_md5sums_and_sources(tmp_path):
    copyright_text = b"Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\nLicense: GPL-2+\n"
    files = {
        "var/lib/dpkg/status": b"Package: hello\nStatus: install ok installed\nVersion: 2.10-3\n\n"
        b"Package: libhello\nStatus: install ok installed\nVersion: 2.10-3\nSource: hello\n",
        "var/lib/dpkg/info/hello.md5sums": (
            hashlib.md5(b"hi\n", usedforsecurity=False).hexdigest()
            + "  usr/bin/hello\n"
        ).encode(),
        "usr/bin/hello": b"hi\n",
        "usr/bin/dpkg": b"dpkg",
        "usr/bin/apt-get": b"apt",
        "usr/share/doc/hello/copyright": copyright_text,
        "usr/share/common-licenses/GPL-2": GPL2_TEXT.encode(),
        "etc/os-release": b'PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\n',
        "etc/apt/sources.list.d/debian.sources": (
            b"Types: deb\nURIs: http://deb.debian.org/debian\nSuites: bookworm\n"
            b"Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg\n"
        ),
    }
    out = Layout(tmp_path / "oci")
    good = out.blob(layer_blob(files, symlinks={"usr/share/doc/libhello": "hello"}))
    out.image("debian", good)
    out.image(
        "debian-patched", good, out.blob(layer_blob({"usr/bin/hello": b"patched\n"}))
    )
    found = _inventory(out.write(), tmp_path)
    assert found.checks["debian"].passed, found.checks["debian"].reasons
    # Passing the checks does not refer Debian packages to their distribution: only
    # Amazon Linux packages are, so these are listed with their source.
    assert not found.checks["debian"].referable
    assert _by_name(found, "hello").referred_images == set()
    sources = source_index.parse(
        json.dumps(
            {
                "schemaVersion": 1,
                "components": [
                    {
                        "kind": "debian-source-package",
                        "component": "hello",
                        "version": "2.10-3",
                        "licence": "GPL-2+",
                        "foundAt": ["var/lib/dpkg/status"],
                        "source": [
                            {"key": "source/debian/hello_2.10-3.dsc", "sha256": "ef"}
                        ],
                    }
                ],
            }
        )
    )
    built = notice.build(
        version="9.9.9",
        components=found.components,
        texts=found.texts,
        checks=found.checks.values(),
        images=found.images,
        sources=sources,
    )
    libhello = next(e for e in built.entries if e.component.name == "libhello")
    assert [s.key for s in libhello.sources] == ["source/debian/hello_2.10-3.dsc"]
    assert "only Amazon Linux packages are referred" in flat(built.text())
    assert any(
        "differ from their Debian package" in r
        for r in found.checks["debian-patched"].reasons
    )
    hello = _by_name(found, "hello")
    assert hello.declared == "GPL-2+"
    assert {found.texts[d] for d in hello.texts} == {copyright_text.decode(), GPL2_TEXT}
    assert (
        _by_name(found, "libhello").texts == hello.texts
    )  # documentation directory linked


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #


def _npm(name, declared, version="1.0.0"):
    return images.Component("npm", name, version, declared, web_ui=True)


def test_an_election_applies_only_while_the_declared_licence_offers_it():
    result = notice.build(
        version="9.9.9",
        components=[
            _npm("jszip", "(MIT OR GPL-3.0-or-later)"),
            _npm("dompurify", "GPL-3.0"),
        ],
        texts={},
    )
    jszip, dompurify = sorted(result.entries, key=lambda e: e.component.name)[::-1]
    assert jszip.election["applied"] == "yes" and not jszip.source_required
    assert dompurify.election["applied"] == "no" and dompurify.source_required
    text = flat(result.text())
    assert "The project elects MIT" in text
    assert "election of Apache-2.0 was not applied" in text


def _index(*entries):
    return json.dumps(
        {
            "schemaVersion": 1,
            "imagesJsonSha256": "ab",
            "components": [
                {
                    "kind": kind,
                    "component": name,
                    "version": version,
                    "licence": "LGPL-3.0-or-later",
                    "images": ["good"],
                    "foundAt": list(found_at),
                    "source": {
                        "key": f"source/{name}-{version}.tar.gz",
                        "sha256": "cd",
                    },
                }
                for kind, name, version, found_at in entries
            ],
        }
    )


def test_source_pointers_come_from_the_bundle_index(layout, tmp_path):
    found = _inventory(layout, tmp_path)
    sources = source_index.parse(
        _index(
            ("python-distribution", "Copyleft", "4.0", ()),
            ("python-distribution", "gone", "1.0", ()),
        )
    )
    built = notice.build(
        version="9.9.9",
        components=found.components,
        texts=found.texts,
        checks=found.checks.values(),
        images=found.images,
        sources=sources,
    )
    copyleft = next(e for e in built.entries if e.component.name == "copyleft")
    assert [s.key for s in copyleft.sources] == ["source/Copyleft-4.0.tar.gz"]
    assert "source required" not in " ".join(copyleft.blockers)
    text = flat(built.text())
    assert (
        "[" + copyleft.id + "] copyleft 4.0: source/Copyleft-4.0.tar.gz (SHA-256 cd)"
        in text
    )
    # An archive no component matches is still printed.
    assert "gone 1.0 (LGPL-3.0-or-later): source/gone-1.0.tar.gz" in text
    assert "written offer" not in text.lower()


def test_a_copyleft_component_missing_from_the_index_is_a_blocker(layout, tmp_path):
    found = _inventory(layout, tmp_path)
    for sources in (source_index.parse(_index()), None):
        built = notice.build(
            version="9.9.9",
            components=found.components,
            texts=found.texts,
            images=found.images,
            sources=sources,
        )
        copyleft = next(e for e in built.entries if e.component.name == "copyleft")
        assert "source required, not in the source bundle" in copyleft.blockers
        assert "copyleft 4.0: NOT IN THE SOURCE BUNDLE" in flat(built.text())
    assert "No source bundle index was found" in flat(built.text())


def test_a_wheel_bundled_library_matches_its_index_entry_by_path(layout, tmp_path):
    found = _inventory(layout, tmp_path)
    path = "var/lang/lib/python3.12/site-packages/numpy.libs/libgfortran-0123abcd-89abcdef.so.5.0.0"
    sources = source_index.parse(
        _index(("wheel-bundled-library", "gcc-runtime", "", (path,)))
    )
    built = notice.build(
        version="9.9.9",
        components=found.components,
        texts=found.texts,
        images=found.images,
        sources=sources,
    )
    gfortran = next(
        e for e in built.entries if e.component.name.startswith("libgfortran")
    )
    assert [s.name for s in gfortran.sources] == ["gcc-runtime"]


def test_a_source_index_of_another_schema_is_refused():
    with pytest.raises(source_index.SourceIndexError):
        source_index.parse(json.dumps({"schemaVersion": 2, "components": []}))


def test_the_rendering_is_deterministic(layout, tmp_path, terraform_archive):
    def render():
        found = _inventory(layout, tmp_path, terraform_archive)
        built = notice.build(
            version="9.9.9",
            components=found.components,
            texts=found.texts,
            checks=found.checks.values(),
            images=found.images,
            images_sha256="ab",
        )
        return built.text(), built.json()

    assert render() == render()


def test_every_text_printed_is_one_a_listed_component_carries(layout, tmp_path):
    found = _inventory(layout, tmp_path)
    built = notice.build(
        version="9.9.9",
        components=found.components,
        texts=found.texts,
        checks=found.checks.values(),
        images=found.images,
    )
    referenced = {t for e in built.entries for t in e.text_ids}
    assert {text_id for text_id, _, _ in built.texts} == referenced


# --------------------------------------------------------------------------- #
# The web UI
# --------------------------------------------------------------------------- #


def _package(ui: Path, name: str, version: str, licence=None, files=None):
    directory = ui / "node_modules" / name
    directory.mkdir(parents=True)
    manifest = {"name": name, "version": version}
    if licence is not None:
        manifest["license"] = licence
    (directory / "package.json").write_text(json.dumps(manifest))
    for file_name, text in (files or {}).items():
        (directory / file_name).write_text(text)
    return directory


@pytest.fixture
def ui(tmp_path):
    ui = tmp_path / "ui"
    a = _package(ui, "pkg-a", "1.2.3", "MIT", {"LICENSE": MIT_TEXT})
    (a / "dist").mkdir()
    b = _package(ui, "@scope/no-licence", "0.1.0")
    _package(ui, "shaken", "1.0.0", "MIT")
    styles = _package(
        ui,
        "styles",
        "2.0.0",
        "Apache-2.0",
        {"THIRD-PARTY-LICENSES.txt": "font licence"},
    )
    worker = _package(ui, "worker", "3.0.0", "BSD-3-Clause")
    _package(
        ui,
        "copied",
        "4.0.0",
        "MIT",
        {"LICENSE": MIT_TEXT, "ThirdPartyNotices.txt": "notices"},
    )
    (ui / "src").mkdir()
    graph = {
        "schemaVersion": 1,
        "modules": {
            str(a / "dist" / "index.js"): {
                "chunks": ["assets/main.js"],
                "renderedLength": 10,
            },
            "\0" + str(b / "index.js") + "?commonjs-module": {
                "chunks": ["assets/main.js"],
                "renderedLength": 4,
            },
            str(ui / "node_modules" / "shaken" / "index.js"): {
                "chunks": ["assets/main.js"],
                "renderedLength": 0,
            },
            str(styles / "index.css"): {
                "chunks": ["assets/main.js"],
                "renderedLength": 0,
            },
            str(ui / "src" / "main.tsx"): {
                "chunks": ["assets/main.js"],
                "renderedLength": 99,
            },
        },
        "assets": [
            {
                "fileName": "assets/w.mjs",
                "originalFileNames": ["node_modules/worker/w.mjs"],
            }
        ],
        "copiedPackages": ["copied"],
    }
    (worker / "w.mjs").write_text("")
    path = tmp_path / "graph.json"
    path.write_text(json.dumps(graph))
    return ui, path


def test_the_ui_inventory_is_the_packages_whose_code_reached_the_bundle(ui):
    ui_dir, graph = ui
    inventory = third_party.web_ui_inventory(ui_dir, graph)
    names = {c.name: c for c in inventory.components}
    assert set(names) == {"pkg-a", "@scope/no-licence", "styles", "worker", "copied"}
    assert names["@scope/no-licence"].declared == ""
    assert {inventory.texts[d] for d in names["copied"].texts} == {MIT_TEXT, "notices"}
    text = third_party.release_notice(
        version="9.9.9", images_found=None, ui=inventory
    ).text()
    assert "@scope/no-licence 0.1.0\n      Licence: NOT DECLARED" in text


def test_the_ui_inventory_survives_a_save_and_load(ui, tmp_path):
    inventory = third_party.web_ui_inventory(*ui)
    inventory.save(tmp_path / "inv.json")
    loaded = third_party.UiInventory.load(tmp_path / "inv.json")
    assert [c.key for c in loaded.components] == [c.key for c in inventory.components]
    assert loaded.texts == inventory.texts


def test_a_graph_of_another_schema_is_refused(tmp_path):
    path = tmp_path / "graph.json"
    path.write_text(json.dumps({"schemaVersion": 99, "modules": {}, "assets": []}))
    with pytest.raises(webui.GraphError):
        webui.read_graph(path)


class _GraphRunner:
    """Writes a build and, when asked for one, the module graph."""

    def __init__(self, write_graph: bool = True):
        self.calls = 0
        self.write_graph = write_graph

    def __call__(self, command, cwd, env):
        self.calls += 1
        if command[1:] == ["run", "build:checked"]:
            build = Path(cwd) / "build"
            build.mkdir()
            (build / "index.html").write_text("<html></html>")
            if self.write_graph and webui.GRAPH_VARIABLE in env:
                Path(env[webui.GRAPH_VARIABLE]).write_text(
                    json.dumps(
                        {
                            "schemaVersion": 1,
                            "modules": {},
                            "assets": [],
                            "copiedPackages": [],
                        }
                    )
                )
        return 0


def test_the_bundle_keeps_its_inventory_and_takes_the_notice_as_a_new_bundle(tmp_path):
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "package.json").write_text("{}")
    bundle, built = webui_bundle.build_bundle(
        ui,
        tmp_path / "cache",
        "a" * 64,
        lint=False,
        env={"PATH": ""},
        runner=_GraphRunner(),
    )
    assert built
    assert webui_bundle.ui_inventory(bundle).components == []
    noticed = webui_bundle.with_file(
        bundle, "third-party-notices.txt", b"NOTICE", tmp_path / "out"
    )
    assert noticed.bundle_id != bundle.bundle_id and noticed.files == bundle.files + 1
    with zipfile.ZipFile(noticed.path) as archive:
        assert archive.read("third-party-notices.txt") == b"NOTICE"
        manifest = json.loads(archive.read("webui-manifest.json"))
        assert "third-party-notices.txt" in {f["path"] for f in manifest["files"]}
    again = webui_bundle.with_file(
        bundle, "third-party-notices.txt", b"NOTICE", tmp_path / "out2"
    )
    assert again.path.read_bytes() == noticed.path.read_bytes()  # deterministic
    with pytest.raises(webui_bundle.BundleError):
        webui_bundle.with_file(bundle, "runtime-config.json", b"{}", tmp_path / "out3")
    (bundle.path.parent / third_party.UI_INVENTORY_FILE).unlink()
    runner = _GraphRunner()
    webui_bundle.build_bundle(
        ui, tmp_path / "cache", "a" * 64, lint=False, env={"PATH": ""}, runner=runner
    )
    assert runner.calls == 2  # a cached bundle with no inventory is rebuilt


def test_a_build_that_wrote_no_module_graph_is_refused(tmp_path):
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "package.json").write_text("{}")
    with pytest.raises(webui_bundle.BundleError, match="no module graph"):
        webui_bundle.build_bundle(
            ui,
            tmp_path / "cache",
            "a" * 64,
            lint=False,
            env={"PATH": ""},
            runner=_GraphRunner(write_graph=False),
        )


# --------------------------------------------------------------------------- #
# The publisher
# --------------------------------------------------------------------------- #


def test_the_publisher_uploads_both_files_beside_the_images_once(
    tmp_path, monkeypatch, layout
):
    import concurrent.futures

    from idp_sdk._core.publish import IDPPublisher

    monkeypatch.chdir(tmp_path)
    pub = IDPPublisher()
    pub.bucket, pub.prefix, pub.version = "idp-artifacts", "idp", "9.9.9"
    pub.prefix_and_version = "idp/9.9.9"
    pub.console.quiet = True
    future: concurrent.futures.Future = concurrent.futures.Future()
    future.set_result(
        third_party.scan_images(layout, cache_dir=tmp_path / "cache", workers=1)
    )
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "package.json").write_text("{}")
    bundle, _ = webui_bundle.build_bundle(
        ui,
        tmp_path / "bundle-cache",
        "a" * 64,
        lint=False,
        env={"PATH": ""},
        runner=_GraphRunner(),
    )
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE_STRICT", raising=False)
    with mock_aws():
        pub.s3_client = boto3.client("s3", region_name="us-east-1")
        pub.s3_client.create_bucket(Bucket="idp-artifacts")
        pub.s3_client.put_object(
            Bucket="idp-artifacts",
            Key="idp/9.9.9/source/index.json",
            Body=_index(("python-distribution", "copyleft", "4.0", ())),
        )
        monkeypatch.setenv("IDP_THIRD_PARTY_NOTICE_STRICT", "1")
        with pytest.raises(Exception, match="the notice was not uploaded"):
            pub.publish_third_party_notices(future, bundle)
        assert "Contents" not in pub.s3_client.list_objects_v2(
            Bucket="idp-artifacts", Prefix="idp/9.9.9/THIRD"
        )
        monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE_STRICT")
        notice_, carried = pub.publish_third_party_notices(future, bundle)
        for key in (
            "idp/9.9.9/THIRD-PARTY-NOTICES.txt",
            "idp/9.9.9/third-party-inventory.json",
        ):
            body = pub.s3_client.get_object(Bucket="idp-artifacts", Key=key)[
                "Body"
            ].read()
            assert body
        text = pub.s3_client.get_object(
            Bucket="idp-artifacts", Key="idp/9.9.9/THIRD-PARTY-NOTICES.txt"
        )["Body"].read()
        assert bundle.bundle_id.encode() in text and b"silentlib 2.0" in text
        assert b"source/copyleft-4.0.tar.gz" in text
        with zipfile.ZipFile(carried.path) as archive:
            assert (
                archive.read("third-party-notices.txt") == text
            )  # the same full notice
        monkeypatch.setattr(
            pub.s3_client, "put_object", lambda **_: pytest.fail("re-uploaded")
        )
        pub.publish_third_party_notices(future, bundle)
    pub.third_party_notice_published = True
    assert pub.third_party_notice_keys() == (
        "idp/9.9.9/THIRD-PARTY-NOTICES.txt",
        "idp/9.9.9/third-party-inventory.json",
    )


# --------------------------------------------------------------------------- #
# What package metadata does not show
# --------------------------------------------------------------------------- #


def _go_binary(module: str, deps: list[tuple[str, str]]) -> bytes:
    """An ELF file carrying a Go 1.18+ build information block with inline strings."""

    def varint(n: int) -> bytes:
        out = b""
        while True:
            byte = n & 0x7F
            n >>= 7
            out += bytes([byte | (0x80 if n else 0)])
            if not n:
                return out

    lines = f"path\t{module}\nmod\t{module}\t(devel)\t\n" + "".join(
        f"dep\t{path}\t{version}\th1:x\n" for path, version in deps
    )
    modinfo = b"\x30" * 16 + lines.encode() + b"\xf9" * 16
    version = b"go1.22.5"
    header = layers.GO_BUILDINFO_MAGIC + bytes([8, 2]) + b"\0" * 16
    return (
        b"\x7fELF"
        + b"\0" * 60
        + header
        + varint(len(version))
        + version
        + varint(len(modinfo))
        + modinfo
    )


def _tar_layer(files: dict[str, bytes], executable: tuple[str, ...] = ()) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755 if name in executable else 0o644
            tar.addfile(info, io.BytesIO(data))
    return gzip.compress(raw.getvalue(), mtime=0)


PILLOW_LICENSE = (
    "Pillow is licensed under the MIT-CMU License.\n\n----\n\nAOM\n\n"
    "Copyright (c) 2016, Alliance for Open Media.\nRedistribution and use in source "
    "and binary forms, with or without modification, are permitted.\n\n----\n\n"
    "BROTLI\n\nCopyright (c) 2009, 2010, 2013-2016 by the Brotli Authors.\n"
    "Permission is hereby granted, free of charge, to any person obtaining a copy.\n"
)
FREETYPE_TEXT = (
    "The FreeType Project LICENSE\n2006-Jan-27\nThe FreeType project is distributed "
    "under a dual licence: you may choose this licence or the GNU GENERAL PUBLIC "
    "LICENSE Version 2.\n"
)


@pytest.fixture
def uncatalogued(tmp_path):
    """A layout with what no package database or wheel metadata describes."""
    site = "var/lang/lib/python3.12/site-packages"
    out = Layout(tmp_path / "oci")
    files = {
        "usr/local/bin/aws-tool": _go_binary(
            "corp.example/tool",
            [("github.com/stretchr/objx", "v0.5.2"), ("corp.example/inner", "v0.1.0")],
        ),
        "var/lang/lib/libreadline.so.8": b"\x7fELF readline",
        "var/lang/include/python3.12/patchlevel.h": b'#define PY_VERSION "3.12.16"\n',
        "var/lang/lib/python3.12/lib-dynload/_ssl.so": b"\x7fELF ssl",
        f"{site}/pillow-13.0.0.dist-info/METADATA": metadata(
            "pillow", "13.0.0", "License-Expression: MIT-CMU"
        ),
        f"{site}/pillow-13.0.0.dist-info/licenses/LICENSE": PILLOW_LICENSE.encode(),
        f"{site}/pillow.libs/libaom-0a1b2c3d.so.3.15.3": b"\x7fELF aom",
        f"{site}/pillow.libs/libbrotlicommon-0a1b2c3d.so.1.1.0": b"\x7fELF brotli",
        f"{site}/pypdfium2-5.16.0.dist-info/METADATA": metadata(
            "pypdfium2", "5.16.0", "License: BSD-3-Clause"
        ),
        f"{site}/pypdfium2-5.16.0.dist-info/licenses/LICENSE": b"BSD-3-Clause licence\n",
        f"{site}/pypdfium2-5.16.0.dist-info/licenses/BUILD_LICENSES/freetype.txt": FREETYPE_TEXT.encode(),
        f"{site}/pypdfium2-5.16.0.dist-info/RECORD": b"pypdfium2_raw/libpdfium.so,,\n",
        f"{site}/pypdfium2_raw/libpdfium.so": b"\x7fELF pdfium",
        f"{site}/idpac-1.0.dist-info/METADATA": metadata(
            "idpac", "1.0", "License-Expression: LicenseRef-AWS-Proprietary"
        ),
        f"{site}/idp_mp_entitlement-1.0.dist-info/METADATA": metadata(
            "idp_mp_entitlement", "1.0"
        ),
        "var/task/docs/report.pdf": b"%PDF-1.7",
        "var/task/fonts/DejaVuSans.ttf": b"font",
        "var/task/fonts/LICENSE": b"Bitstream Vera Fonts Copyright. Permission is hereby granted, free of charge.\n",
    }
    blob = out.blob(_tar_layer(files, executable=("usr/local/bin/aws-tool",)))
    out.image("lambda", blob)
    return out.write()


def test_a_go_program_is_listed_with_its_modules_but_not_its_own(
    uncatalogued, tmp_path
):
    found = images.inventory(uncatalogued, first_party_python=["idpac"], workers=1)
    program = _by_name(found, "Go program /usr/local/bin/aws-tool")
    assert "1 more of the program's own modules" in " ".join(program.notes)
    module = _by_name(found, "github.com/stretchr/objx")
    assert (module.kind, module.version) == ("go-module", "v0.5.2")
    assert not [
        c
        for c in found.components
        if "corp.example" in c.name + c.evidence + " ".join(c.notes)
    ]


def test_a_library_no_package_owns_is_listed_and_the_runtime_s_own_is_not(uncatalogued):
    found = images.inventory(uncatalogued, first_party_python=["idpac"], workers=1)
    names = {c.name for c in found.components}
    assert "unattributed binary /var/lang/lib/libreadline.so.8" in names
    assert not [n for n in names if "lib-dynload" in n or "libpdfium" in n]
    sources = source_index.parse(
        json.dumps(
            {
                "schemaVersion": 1,
                "components": [
                    {
                        "kind": "amazon-linux-srpm",
                        "component": "readline",
                        "version": "8.2-1.amzn2023",
                        "licence": "GPL-3.0-or-later",
                        "foundAt": ["var/lang/lib/libreadline.so.8"],
                        "source": [
                            {
                                "key": "source/srpm/readline-8.2-1.amzn2023.src.rpm",
                                "sha256": "ab",
                            }
                        ],
                    }
                ],
                "noSourceRequired": [
                    {
                        "component": "github.com/stretchr/objx v0.5.2",
                        "licence": "MIT",
                        "images": ["lambda"],
                        "foundAt": ["usr/local/bin/aws-tool"],
                    }
                ],
            }
        )
    )
    built = notice.build(
        version="9.9.9",
        components=found.components,
        texts=found.texts,
        images=found.images,
        sources=sources,
    )
    readline = next(e for e in built.entries if "libreadline" in e.component.name)
    assert readline.component.declared == "GPL-3.0-or-later"
    assert [s.key for s in readline.sources] == [
        "source/srpm/readline-8.2-1.amzn2023.src.rpm"
    ]
    objx = next(
        e for e in built.entries if e.component.name == "github.com/stretchr/objx"
    )
    assert objx.component.declared == "MIT"
    program = next(
        e for e in built.entries if e.component.name.startswith("Go program")
    )
    assert program.component.declared == ""  # not given a module's licence


def test_a_wheel_s_licence_directory_names_what_its_binaries_are_built_from(
    uncatalogued,
):
    found = images.inventory(uncatalogued, first_party_python=["idpac"], workers=1)
    freetype = _by_name(found, "freetype (in the pypdfium2 wheel)")
    assert freetype.declared == "FTL OR GPL-2.0"
    built = notice.build(
        version="9.9.9",
        components=found.components,
        texts=found.texts,
        images=found.images,
    )
    entry = next(e for e in built.entries if e.component.name.startswith("freetype"))
    assert entry.election == {
        "elected": "FTL",
        "applied": "yes",
        "reason": entry.election["reason"],
    }
    assert not entry.source_required


def test_a_bundled_library_takes_its_licence_from_the_wheel_s_section_for_it(
    uncatalogued,
):
    found = images.inventory(uncatalogued, first_party_python=["idpac"], workers=1)
    aom = _by_name(found, "libaom.so.3.15.3 (in the pillow wheel)")
    brotli = _by_name(found, "libbrotlicommon.so.1.1.0 (in the pillow wheel)")
    assert aom.declared == "BSD-style" and "'AOM'" in aom.notes[0]
    assert brotli.declared == "MIT" and "'BROTLI'" in brotli.notes[0]


def test_first_party_packages_are_recognised_and_their_licence_is_stated(uncatalogued):
    found = images.inventory(uncatalogued, first_party_python=["idpac"], workers=1)
    names = {c.name for c in found.components}
    assert not {"idpac", "idp_mp_entitlement"} & names
    assert found.first_party == ["idp_mp_entitlement", "idpac"]
    text = notice.build(
        version="9.9.9",
        components=found.components,
        texts=found.texts,
        images=found.images,
        first_party=found.first_party,
        first_party_licence="the proprietary licence in LICENSE",
    ).text()
    assert "own code is licensed under the proprietary licence in LICENSE" in flat(text)
    assert "MIT No Attribution" not in text


def test_the_project_s_package_names_are_read_from_its_pyproject_files(tmp_path):
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent" / "pyproject.toml").write_text('[project]\nname = "idpac"\n')
    (tmp_path / "node_modules" / "x").mkdir(parents=True)
    (tmp_path / "node_modules" / "x" / "pyproject.toml").write_text(
        '[project]\nname = "other"\n'
    )
    assert third_party.project_package_names(tmp_path) == ["idpac"]


def test_data_files_are_listed_and_ones_without_terms_are_blockers(uncatalogued):
    found = images.inventory(uncatalogued, first_party_python=["idpac"], workers=1)
    report = _by_name(found, "data files in /var/task/docs")
    fonts = _by_name(found, "data files in /var/task/fonts")
    built = notice.build(
        version="9.9.9",
        components=found.components,
        texts=found.texts,
        images=found.images,
    )
    by_name = {e.component.name: e for e in built.entries}
    assert "licence not determined" in by_name[report.name].blockers
    assert (
        by_name[fonts.name].component.declared == "MIT"
        and not by_name[fonts.name].blockers
    )


def test_a_go_build_info_block_is_read():
    info = layers.go_buildinfo(
        _go_binary("example.org/x", [("golang.org/x/sys", "v0.20.0")])
    )
    assert info["go"] == "go1.22.5" and info["path"] == "example.org/x"
    assert info["deps"] == [["golang.org/x/sys", "v0.20.0"]]
    assert layers.go_buildinfo(b"\x7fELF no go here") is None


def test_an_image_with_two_package_managers_renders_a_whole_sentence():
    check = images.DistributionCheck(
        image="mixed",
        distribution="Amazon Linux 2023",
        manager="rpm and dpkg",
        packages=2,
        passed=True,
        reasons=[],
        signers=["e951904ad832c631"],
    )
    text = notice.build(
        version="9.9.9", components=[], texts={}, checks=[check], images=["mixed"]
    ).text()
    assert "()" not in text
    # Only an image whose packages are all rpm is referred to its distribution.
    assert "listed in full in section 4" in flat(text)


def test_a_backfill_writes_only_new_public_keys_and_a_dry_run_writes_none(
    layout, tmp_path
):
    from types import SimpleNamespace

    target = SimpleNamespace(
        label="release",
        prefix_and_version="artifacts/genai-idp/0.7.0",
        layout=str(layout),
        lockfiles=[],
        bundle=SimpleNamespace(index=None),
    )
    report = SimpleNamespace(version="0.7.0", bucket="notice-bucket", targets=[target])
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="notice-bucket")
        said = third_party.backfill_notice(
            report, dry_run=True, s3=s3, bucket="notice-bucket", log=lambda _l: None
        )
        assert said.startswith("Would write 2 new objects")
        assert "Contents" not in s3.list_objects_v2(Bucket="notice-bucket")
        said = third_party.backfill_notice(
            report, dry_run=False, s3=s3, bucket="notice-bucket", log=lambda _l: None
        )
        assert said.startswith("Wrote 2 new public-read objects")
        keys = {
            o["Key"] for o in s3.list_objects_v2(Bucket="notice-bucket")["Contents"]
        }
        assert keys == {
            "artifacts/genai-idp/0.7.0/THIRD-PARTY-NOTICES.txt",
            "artifacts/genai-idp/0.7.0/third-party-inventory.json",
        }
        grants = s3.get_object_acl(
            Bucket="notice-bucket",
            Key="artifacts/genai-idp/0.7.0/THIRD-PARTY-NOTICES.txt",
        )["Grants"]
        assert any(g["Grantee"].get("URI", "").endswith("AllUsers") for g in grants)
        from idp_sdk._core.third_party.backfill import BackfillError

        said = third_party.backfill_notice(
            report, dry_run=True, s3=s3, bucket="notice-bucket", log=lambda _l: None
        )
        assert said.startswith("Would write nothing: these notice keys already exist")
        with pytest.raises(BackfillError, match="already exist"):
            third_party.backfill_notice(
                report,
                dry_run=False,
                s3=s3,
                bucket="notice-bucket",
                log=lambda _l: None,
            )


# --------------------------------------------------------------------------- #
# Turning the notice off, and the SDK operations extensions publish through
# --------------------------------------------------------------------------- #


def _bare_publisher(tmp_path, monkeypatch):
    from idp_sdk._core.publish import IDPPublisher

    monkeypatch.chdir(tmp_path)
    pub = IDPPublisher()
    pub.bucket, pub.prefix, pub.version = "notice-bucket", "idp", "9.9.9"
    pub.prefix_and_version = "idp/9.9.9"
    pub.console.quiet = True
    return pub


def test_the_publish_flag_turns_the_notice_off_and_refuses_another_value(
    tmp_path, monkeypatch
):
    pub = _bare_publisher(tmp_path, monkeypatch)
    pub.check_parameters(["base", "idp", "us-east-1", "--third-party-notice", "off"])
    assert pub.third_party_notice_mode == "off"
    assert pub.start_third_party_scan() == (None, None)
    bundle = object()
    assert pub.publish_third_party_notices(None, bundle) == (None, bundle)
    with pytest.raises(SystemExit):
        _bare_publisher(tmp_path, monkeypatch).check_parameters(
            ["base", "idp", "us-east-1", "--third-party-notice", "maybe"]
        )


def test_an_unknown_notice_setting_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("IDP_THIRD_PARTY_NOTICE", "perhaps")
    pub = _bare_publisher(tmp_path, monkeypatch)
    with pytest.raises(Exception, match="must be on or off"):
        pub.start_third_party_scan()
    with pytest.raises(Exception, match="must be on or off"):
        pub.publish_third_party_notices(None, object())
    from idp_sdk import IDPClient
    from idp_sdk.exceptions import IDPValidationError

    with pytest.raises(IDPValidationError):
        IDPClient(region="us-east-1").publish.third_party_notice_enabled()
    monkeypatch.setenv("IDP_THIRD_PARTY_NOTICE", "off")
    assert IDPClient(region="us-east-1").publish.third_party_notice_enabled() is False
    assert (
        IDPClient(region="us-east-1").publish.third_party_notice_enabled("on") is True
    )


def test_the_extension_operations_build_and_upload_a_notice(tmp_path, monkeypatch, ui):
    from idp_sdk import IDPClient
    from idp_sdk.exceptions import IDPValidationError

    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE_STRICT", raising=False)
    ui_dir, graph = ui
    operations = IDPClient(region="us-east-1").publish
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="notice-bucket")
        built = operations.extension_third_party_notice(
            images=None,
            ui_project=str(ui_dir),
            ui_bundle="demo ui-bundle.js",
            version="1.0.0",
            product="Demo",
            s3_client=s3,
            bucket="notice-bucket",
            version_prefix="extensions/demo/1.0.0",
            log=lambda _l: None,
            ui_graph=str(graph),
            first_party_licence="the extension's own licence",
        )
        assert {e.component.name for e in built.entries} >= {"pkg-a", "copied"}
        assert "the extension's own licence" in flat(built.text())
        uploaded = operations.upload_third_party_notice(
            built,
            s3_client=s3,
            bucket="notice-bucket",
            version_prefix="extensions/demo/1.0.0",
            out_dir=str(tmp_path / "out"),
        )
        assert uploaded == ["THIRD-PARTY-NOTICES.txt", "third-party-inventory.json"]
        # Without a graph the lockfile is read, and the missing graph is a blocker.
        (ui_dir / "package-lock.json").write_text(
            json.dumps(
                {
                    "packages": {
                        "node_modules/pkg-a": {"version": "1.2.3", "license": "MIT"}
                    }
                }
            )
        )
        fallback = operations.extension_third_party_notice(
            images=None,
            ui_project=str(ui_dir),
            ui_bundle="demo ui-bundle.js",
            version="1.0.0",
            product="Demo",
            s3_client=s3,
            bucket="notice-bucket",
            version_prefix="extensions/demo/1.0.0",
            log=lambda _l: None,
        )
        assert [
            e for e in fallback.blockers if "bundled npm packages" in e.component.name
        ]
        monkeypatch.setenv("IDP_THIRD_PARTY_NOTICE_STRICT", "1")
        with pytest.raises(IDPValidationError, match="the notice was not uploaded"):
            operations.extension_third_party_notice(
                images=None,
                ui_project=str(ui_dir),
                ui_bundle="demo ui-bundle.js",
                version="1.0.0",
                product="Demo",
                s3_client=s3,
                bucket="notice-bucket",
                version_prefix="extensions/demo/1.0.0",
                log=lambda _l: None,
            )


def test_adding_a_file_survives_a_stale_staging_directory_and_refuses_an_escaping_entry(
    tmp_path,
):
    build = tmp_path / "build"
    build.mkdir()
    (build / "index.html").write_text("<html></html>")
    bundle = webui_bundle.write_bundle(build, tmp_path / "bundles")
    out = tmp_path / "out"
    (out / f".{bundle.bundle_id}-staging" / "leftover").mkdir(parents=True)
    noticed = webui_bundle.with_file(bundle, "third-party-notices.txt", b"N", out)
    with zipfile.ZipFile(noticed.path) as archive:
        assert "leftover" not in " ".join(archive.namelist())
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as archive:
        archive.writestr("../escape.txt", "x")
        archive.writestr("webui-manifest.json", "{}")
    forged = webui_bundle.Bundle(evil, "webui-0000000000000000", 1)
    with pytest.raises(webui_bundle.BundleError, match="outside the bundle"):
        webui_bundle.with_file(
            forged, "third-party-notices.txt", b"N", tmp_path / "out2"
        )


def test_the_command_line_writes_both_files(layout, tmp_path, ui, monkeypatch):
    from idp_sdk._core.third_party.__main__ import main

    monkeypatch.chdir(tmp_path)
    ui_dir, graph = ui
    index = tmp_path / "index.json"
    index.write_text(json.dumps({"schemaVersion": 1, "components": []}))
    out = tmp_path / "out"
    code = main(
        [
            "--version",
            "9.9.9",
            "--out",
            str(out),
            "--layout",
            str(layout),
            "--ui-dir",
            str(ui_dir),
            "--ui-graph",
            str(graph),
            "--source-index",
            str(index),
            "--cache",
            str(tmp_path / "cache"),
            "--workers",
            "1",
        ]
    )
    assert code == 0
    assert (
        (out / "THIRD-PARTY-NOTICES.txt")
        .read_text()
        .startswith("THIRD-PARTY SOFTWARE NOTICES")
    )
    assert (
        json.loads((out / "third-party-inventory.json").read_text())["version"]
        == "9.9.9"
    )
    with pytest.raises(SystemExit):
        main(["--version", "1", "--out", str(out), "--ui-dir", str(ui_dir)])


def test_a_backfill_can_write_with_no_object_acl(layout, tmp_path):
    from types import SimpleNamespace

    target = SimpleNamespace(
        label="release",
        prefix_and_version="artifacts/genai-idp/0.7.0",
        layout=str(layout),
        lockfiles=[],
        bundle=SimpleNamespace(index=None),
    )
    report = SimpleNamespace(version="0.7.0", bucket="notice-bucket", targets=[target])
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="notice-bucket")
        said = third_party.backfill_notice(
            report,
            dry_run=False,
            s3=s3,
            bucket="notice-bucket",
            log=lambda _l: None,
            acl=None,
        )
        assert said.startswith("Wrote 2 new objects")
        grants = s3.get_object_acl(
            Bucket="notice-bucket",
            Key="artifacts/genai-idp/0.7.0/THIRD-PARTY-NOTICES.txt",
        )["Grants"]
        assert not any(g["Grantee"].get("URI", "").endswith("AllUsers") for g in grants)


def test_an_rpm_header_naming_a_missing_directory_is_reported(tmp_path):
    header = bytearray(rpm_header("broken", files=[("usr/bin/x", b"x", 0)]))
    package = rpmdb.parse_header(bytes(header))
    assert package["files"]
    # Point the file's directory index past the only directory the header has.
    index_count = struct.unpack(">I", header[:4])[0]
    for position in range(8, 8 + 16 * index_count, 16):
        tag, _kind, offset, _count = struct.unpack(
            ">IIII", header[position : position + 16]
        )
        if tag == 1116:
            data_start = 8 + 16 * index_count
            header[data_start + offset : data_start + offset + 4] = struct.pack(">i", 5)
    database = rpm_database([bytes(header)], tmp_path / "bad-index.sqlite")
    assert "error" in rpmdb.read_sqlite_database(database)[0]
