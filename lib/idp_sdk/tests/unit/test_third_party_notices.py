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
  component with no licence text. A notice that
  silently left a component out would be wrong in the one way a reader cannot
  detect.
* **The distribution check is computed.** An image whose rpm packages are signed
  and unmodified is referred to its distribution; the same packages with one file
  changed by a later layer, or unsigned, are listed one by one with the reason.
  Debian packages that pass the same checks are referred to Debian.
* **The format is the attribution format of Live Meeting Assistant:** a header
  line, entries separated by 16 dashes, ``** <name>; version <v> -- <address>``,
  the copyright lines or ``No copyright statement was found for this project.``.
* **Elections apply only while offered.**
* **Nothing forbidden ships:** an AGPL component or a JavaScript package manager in
  an image fails the publish in every mode.
* **The web UI bundle carries the file its build wrote,** and a cached bundle
  without an inventory is rebuilt rather than published without one.
* **The publisher uploads both files beside ``images/``**, a second run with
  nothing changed uploads neither, and strict mode refuses a notice with a blocker.
* **Each image carries its own notice** at ``/usr/share/doc/idp/``.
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
    image_notices,
    images,
    java,
    layers,
    licences,
    notice,
    publishing,
    rpmdb,
    upstream_licences,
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
    algorithm: int = 8,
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
    hasher = {1: "md5", 2: "sha1", 8: "sha256", 9: "sha384", 10: "sha512"}.get(
        algorithm, "sha256"
    )
    strings(
        1035,
        [
            hashlib.new(hasher, data, usedforsecurity=False).hexdigest()
            for _, data, _ in files
        ],
    )
    ints(1037, [flags for _, _, flags in files])
    ints(5011, [algorithm])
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


def entry(text: str, name: str) -> str:
    """The entry of the component ``name`` in a rendered notice."""
    for block in text.split(f"\n\n{notice.SEPARATOR}\n\n"):
        if block.startswith(f"** {name}; "):
            return block
    raise AssertionError(f"no entry for {name}")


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
    assert entry(text, "silentlib").startswith(
        "** silentlib; version 2.0 -- https://pypi.org/project/silentlib/2.0/\n"
        f"{notice.NO_COPYRIGHT}\nLicense: NOT DECLARED"
    )
    # The field name is the inventory's, not the notice's.
    assert "\nLicense: Weird Proprietary Terms 1.0\n" in entry(text, "oddlib")
    assert entry(text, "silentlib").endswith(notice.NO_TEXT)
    assert [e.component.name for e in result.blockers if e.blockers] == [
        e.component.name for e in result.blockers
    ]
    assert {"silentlib", "oddlib"} <= {e.component.name for e in result.blockers}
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
    assert (
        _by_name(found, "libgfortran.so.5.0.0 (in the numpy wheel)").declared
        == "GPL-3.0-or-later WITH GCC-exception-3.1"
    )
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
    bash_entry = next(e for e in result.entries if e.component.name == "bash")
    assert sorted(bash_entry.component.listed_images) == ["patched", "unsigned"]
    text = result.text()
    distribution = entry(text, "Amazon Linux 2023 packages")
    assert "The image good holds 2 Amazon Linux 2023 packages" in distribution
    assert "dnf download --source <package>" in distribution
    # The sentence names every exception the check makes, and how many it compared.
    flat_text = flat(distribution)
    assert "each of the 4 files the package manager recorded a digest" in flat_text
    assert (
        "configuration files, ghost files and files whose verify flags omit the digest"
        in flat_text
    )
    assert (
        "files under /var/task, /var/lang, /var/runtime, /opt, /usr/local, /tmp"
        in flat_text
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
    built = notice.build(
        version="9.9.9",
        components=found.components,
        texts=found.texts,
        checks=found.checks.values(),
        images=found.images,
    )
    text = built.text()
    assert "\nIn: 2 of 3 images: all except good\n" in entry(text, "bash")
    checks = {c["image"]: c for c in json.loads(built.json())["distributionChecks"]}
    assert not checks["patched"]["referredToDistribution"]
    assert checks["patched"]["reasons"] == patched.reasons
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
    # Debian packages that pass the checks are referred to Debian, as in LMA.
    assert found.checks["debian"].referable
    assert _by_name(found, "hello").referred_images == {"debian"}
    built = notice.build(
        version="9.9.9",
        components=found.components,
        texts=found.texts,
        checks=found.checks.values(),
        images=found.images,
    )
    debian = entry(built.text(), "Debian GNU/Linux 12 (bookworm) packages")
    assert "apt-get source <package>" in debian and "Debian archive keyring" in debian
    assert "which a slim Debian image tells dpkg not to unpack" in flat(debian)
    libhello = next(e for e in built.entries if e.component.name == "libhello")
    assert sorted(libhello.component.listed_images) == ["debian-patched"]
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
    assert jszip.election["applied"] == "yes" and jszip.licence == "MIT"
    assert dompurify.election["applied"] == "no" and dompurify.licence == "GPL-3.0"
    text = result.text()
    assert "the GenAI IDP Accelerator uses it under" in entry(text, "jszip")
    assert "\nLicense: MIT\n" in entry(text, "jszip")
    assert "The election of Apache-2.0 was not applied" in entry(text, "dompurify")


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
    assert set(built.texts) == referenced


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
    assert "\nLicense: NOT DECLARED" in entry(text, "@scope/no-licence")
    assert "\nIn: the web UI bundle\n" in entry(text, "@scope/no-licence")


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


UI_NOTICE = (
    "The GenAI IDP Accelerator web UI includes the following third-party "
    "software/licensing:\n"
)


class _GraphRunner:
    """Writes a build and, when asked for one, the module graph."""

    def __init__(self, write_graph: bool = True, write_notice: bool = True):
        self.calls = 0
        self.write_graph = write_graph
        self.write_notice = write_notice

    def __call__(self, command, cwd, env):
        self.calls += 1
        if command[1:] == ["run", "build:checked"]:
            build = Path(cwd) / "build"
            build.mkdir()
            (build / "index.html").write_text("<html></html>")
            if self.write_notice:
                (build / webui_bundle.UI_NOTICE_FILE).write_text(UI_NOTICE)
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


def test_the_bundle_keeps_its_inventory_and_the_licence_file_its_build_wrote(tmp_path):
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
    with zipfile.ZipFile(bundle.path) as archive:
        assert archive.read(webui_bundle.UI_NOTICE_FILE).decode() == UI_NOTICE
    (bundle.path.parent / third_party.UI_INVENTORY_FILE).unlink()
    runner = _GraphRunner()
    webui_bundle.build_bundle(
        ui, tmp_path / "cache", "a" * 64, lint=False, env={"PATH": ""}, runner=runner
    )
    assert runner.calls == 2  # a cached bundle with no inventory is rebuilt


def test_a_build_that_wrote_no_licence_file_is_refused(tmp_path):
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "package.json").write_text("{}")
    with pytest.raises(webui_bundle.BundleError, match="THIRD-PARTY-LICENSES.txt"):
        webui_bundle.build_bundle(
            ui,
            tmp_path / "cache",
            "a" * 64,
            lint=False,
            env={"PATH": ""},
            runner=_GraphRunner(write_notice=False),
        )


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
        monkeypatch.setenv("IDP_THIRD_PARTY_NOTICE_STRICT", "1")
        with pytest.raises(Exception, match="the notice was not uploaded"):
            pub.publish_third_party_notices(future, bundle)
        assert "Contents" not in pub.s3_client.list_objects_v2(
            Bucket="idp-artifacts", Prefix="idp/9.9.9/THIRD"
        )
        monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE_STRICT")
        notice_, carried = pub.publish_third_party_notices(future, bundle)
        assert carried is bundle  # the bundle carries its build's own file
        for key in (
            "idp/9.9.9/THIRD-PARTY-LICENSES.txt",
            "idp/9.9.9/third-party-inventory.json",
        ):
            body = pub.s3_client.get_object(Bucket="idp-artifacts", Key=key)[
                "Body"
            ].read()
            assert body
        text = pub.s3_client.get_object(
            Bucket="idp-artifacts", Key="idp/9.9.9/THIRD-PARTY-LICENSES.txt"
        )["Body"].read()
        assert text.startswith(
            b"The GenAI IDP Accelerator release 9.9.9 includes the following "
            b"third-party software/licensing:\n\n"
        )
        assert (
            bundle.bundle_id.encode() in text and b"** silentlib; version 2.0" in text
        )
        monkeypatch.setattr(
            pub.s3_client, "put_object", lambda **_: pytest.fail("re-uploaded")
        )
        pub.publish_third_party_notices(future, bundle)
    pub.third_party_notice_published = True
    assert pub.third_party_notice_keys() == (
        "idp/9.9.9/THIRD-PARTY-LICENSES.txt",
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
    built = notice.build(
        version="9.9.9",
        components=found.components,
        texts=found.texts,
        images=found.images,
    )
    readline = next(e for e in built.entries if "libreadline" in e.component.name)
    assert "licence not determined" in readline.blockers  # no package note names it
    objx = next(
        e for e in built.entries if e.component.name == "github.com/stretchr/objx"
    )
    # Not guessed from the binary: the registry holds objx's licence at v0.5.2.
    assert objx.component.declared == "MIT"
    assert objx.component.declared_from == "upstream" and objx.text_ids
    assert any("public repository at this version" in n for n in objx.component.notes)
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
    freetype_entry = next(
        e for e in built.entries if e.component.name.startswith("freetype")
    )
    assert freetype_entry.election == {
        "elected": "FTL",
        "applied": "yes",
        "reason": freetype_entry.election["reason"],
    }
    assert freetype_entry.licence == "FTL"


def test_a_bundled_library_takes_its_licence_from_the_wheel_s_section_for_it(
    uncatalogued,
):
    found = images.inventory(uncatalogued, first_party_python=["idpac"], workers=1)
    aom = _by_name(found, "libaom.so.3.15.3 (in the pillow wheel)")
    brotli = _by_name(found, "libbrotlicommon.so.1.1.0 (in the pillow wheel)")
    assert aom.declared == "BSD-style" and "'AOM'" in aom.notes[0]
    assert brotli.declared == "MIT" and "'BROTLI'" in brotli.notes[0]


def test_every_gcc_runtime_library_a_wheel_bundles_is_attributed_to_gcc(tmp_path):
    """The three wheels whose GCC runtime libraries the generator image holds,
    shaped as their licence files are: opencv-python's and scipy's name no section
    for libgfortran, so the generator took the wheel's own licences (Apache-2.0 AND
    MIT, BSD-style), and scikit-learn's has the GCC section. Each GCC runtime
    library takes GCC's licence and texts whatever the wheel's files say (libgcc_s
    is added to cover a second stem); a library that is not under the Runtime
    Library Exception, libquadmath (LGPL-2.1-or-later) or OpenBLAS, keeps the
    wheel's section."""
    site = "usr/local/lib/python3.12/site-packages"
    gcc_section = (
        "----\nName: GCC runtime library\nFiles: scikit_learn.libs/libgomp*.so*\n"
        f"{GPL3_TEXT}\nGCC RUNTIME LIBRARY EXCEPTION\nVersion 3.1, 31 March 2009\n"
    )
    files = {
        f"{site}/opencv_python-4.11.0.dist-info/METADATA": metadata(
            "opencv-python", "4.11.0", "License: Apache 2.0"
        ),
        f"{site}/opencv_python-4.11.0.dist-info/licenses/LICENSE": MIT_TEXT.encode(),
        f"{site}/opencv_python-4.11.0.dist-info/licenses/LICENSE-3RD-PARTY.txt": (
            f"libvpx is redistributed within opencv-python.\n{APACHE_TEXT}\n".encode()
        ),
        f"{site}/opencv_python.libs/libgfortran-af03c508.so.5.0.0": b"\x7fELF gfortran",
        f"{site}/scipy-1.16.0.dist-info/METADATA": metadata(
            "scipy", "1.16.0", "License-Expression: BSD-3-Clause"
        ),
        f"{site}/scipy-1.16.0.dist-info/licenses/LICENSE.txt": (
            "Copyright (c) 2001-2002 Enthought, Inc. 2003, SciPy Developers.\n"
            "Redistribution and use in source and binary forms, with or without "
            "modification, are permitted (BSD-style)\n"
            "----\nName: libquadmath\nFiles: scipy.libs/libquadmath*.so\n"
            "License: LGPL-2.1-or-later\n\n"
            "    GCC Quad-Precision Math Library\n"
            "    Libquadmath is free software; you can redistribute it and/or\n"
            "    modify it under the terms of the GNU Library General Public\n"
            "    License as published by the Free Software Foundation; either\n"
            "    version 2.1 of the License, or (at your option) any later version.\n"
            "----\nName: OpenBLAS\nFiles: scipy.libs/libscipy_openblas*.so\n"
            "License: BSD-3-Clause\n"
        ).encode(),
        f"{site}/scipy.libs/libgfortran-daac5196-038a5e3c.so.5.0.0": b"\x7fELF gf2",
        f"{site}/scipy.libs/libquadmath-96973f99.so.0.0.0": b"\x7fELF quadmath",
        f"{site}/scipy.libs/libscipy_openblas-68440149.so": b"\x7fELF openblas",
        f"{site}/scikit_learn-1.7.0.dist-info/METADATA": metadata(
            "scikit-learn", "1.7.0", "License-Expression: BSD-3-Clause"
        ),
        f"{site}/scikit_learn-1.7.0.dist-info/licenses/COPYING": (
            f"BSD 3-Clause License\n{gcc_section}"
        ).encode(),
        f"{site}/scikit_learn.libs/libgomp-dcaa4144.so.1.0.0": b"\x7fELF gomp",
        f"{site}/scikit_learn.libs/libgcc_s-0a1b2c3d.so.1": b"\x7fELF gcc_s",
    }
    out = Layout(tmp_path / "oci")
    out.image("generator", out.blob(_tar_layer(files)))
    found = images.inventory(out.write(), workers=1)
    gcc = upstream_licences.load(upstream_licences.IMAGES_REGISTRY)[
        ("native-library", "GCC runtime library", "")
    ]
    gcc_texts = {text for _source, text in gcc.files}
    assert any(t.startswith("GCC RUNTIME LIBRARY EXCEPTION") for t in gcc_texts)
    assert any("GNU GENERAL PUBLIC LICENSE" in t for t in gcc_texts)
    for name in (
        "libgfortran.so.5.0.0 (in the opencv_python wheel)",
        "libgfortran.so.5.0.0 (in the scipy wheel)",
        "libgomp.so.1.0.0 (in the scikit_learn wheel)",
        "libgcc_s.so.1 (in the scikit_learn wheel)",
    ):
        library = _by_name(found, name)
        assert library.declared == "GPL-3.0-or-later WITH GCC-exception-3.1", name
        assert {found.texts[d] for d in library.texts} == gcc_texts, name
        assert library.homepage == "https://gcc.gnu.org/", name
    for name in (
        "libquadmath.so.0.0.0 (in the scipy wheel)",
        "libscipy_openblas.so (in the scipy wheel)",
    ):
        library = _by_name(found, name)
        assert not library.registry_name, name
        assert "GCC-exception" not in library.declared, name
        assert "its licence is the section headed" in library.notes[0], name
    # libquadmath is GCC's but LGPL, with no Runtime Library Exception.
    quadmath = _by_name(found, "libquadmath.so.0.0.0 (in the scipy wheel)")
    assert licences.families(quadmath.declared) == ["LGPL"]
    built = notice.build(
        version="9.9.9",
        components=found.components,
        texts=found.texts,
        images=found.images,
    )
    gomp = entry(built.text(), "libgomp.so.1.0.0 (in the scikit_learn wheel)")
    assert "\nLicense: GPL-3.0-or-later WITH GCC-exception-3.1\n" in gomp
    assert "GCC RUNTIME LIBRARY EXCEPTION" in gomp
    assert not [e for e in built.blockers if e.component.registry_name]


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
    assert info["deps"] == [["golang.org/x/sys", "v0.20.0", "h1:x"]]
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
    # Only an image whose packages are all rpm, or all dpkg, is referred to its
    # distribution.
    assert not check.referable and "packages; version as installed" not in text


def test_a_backfill_writes_only_new_public_keys_and_a_dry_run_writes_none(
    layout, tmp_path
):
    from types import SimpleNamespace

    target = SimpleNamespace(
        label="release",
        prefix_and_version="artifacts/genai-idp/0.7.0",
        layout=str(layout),
        lockfiles=[],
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
            "artifacts/genai-idp/0.7.0/THIRD-PARTY-LICENSES.txt",
            "artifacts/genai-idp/0.7.0/third-party-inventory.json",
        }
        grants = s3.get_object_acl(
            Bucket="notice-bucket",
            Key="artifacts/genai-idp/0.7.0/THIRD-PARTY-LICENSES.txt",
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
        assert uploaded == ["THIRD-PARTY-LICENSES.txt", "third-party-inventory.json"]
        # An extension uploads the file its UI build wrote, and a build that wrote
        # none is a blocker.
        ui_file = tmp_path / "dist" / "THIRD-PARTY-LICENSES.txt"
        ui_file.parent.mkdir()
        ui_file.write_text("The Demo extension's web UI includes ...\n")
        operations.upload_third_party_notice(
            built,
            s3_client=s3,
            bucket="notice-bucket",
            version_prefix="extensions/demo/1.0.0",
            out_dir=str(tmp_path / "out"),
            text_file=str(ui_file),
        )
        assert (
            s3.get_object(
                Bucket="notice-bucket",
                Key="extensions/demo/1.0.0/THIRD-PARTY-LICENSES.txt",
            )["Body"].read()
            == ui_file.read_bytes()
        )
        unwritten = operations.extension_third_party_notice(
            images=None,
            ui_project=str(ui_dir),
            ui_bundle="demo ui-bundle.js",
            version="1.0.0",
            product="Demo",
            log=lambda _l: None,
            ui_graph=str(graph),
            ui_notice_file=str(tmp_path / "missing" / "THIRD-PARTY-LICENSES.txt"),
        )
        assert [e for e in unwritten.blockers if "licence file of" in e.component.name]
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
                log=lambda _l: None,
            )


def test_the_command_line_writes_both_files(layout, tmp_path, ui, monkeypatch):
    from idp_sdk._core.third_party.__main__ import main

    monkeypatch.chdir(tmp_path)
    ui_dir, graph = ui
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
            "--cache",
            str(tmp_path / "cache"),
            "--workers",
            "1",
        ]
    )
    assert code == 0
    assert (
        (out / "THIRD-PARTY-LICENSES.txt")
        .read_text()
        .startswith("The GenAI IDP Accelerator release 9.9.9 includes")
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
            Key="artifacts/genai-idp/0.7.0/THIRD-PARTY-LICENSES.txt",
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


def test_unlicensed_means_no_licence_and_is_a_blocker():
    assert licences.families("UNLICENSED") == [licences.NOT_DECLARED]
    assert licences.families("Unlicense") == ["Public domain"]
    built = notice.build(
        version="9.9.9", components=[_npm("secret", "UNLICENSED")], texts={}
    )
    assert built.entries[0].blockers[0] == "licence not determined"


XZ_SECTION = (
    "LIBLZMA\n\nXZ Utils Licensing\n==================\nDifferent licenses apply to "
    "different files in this package.\n - liblzma is in the public domain.\n - The "
    "scripts are under GNU GPLv2+.\n\nGNU GENERAL PUBLIC LICENSE\nVersion 2, June 1991\n"
)
ICU_TEXT = (
    "UNICODE LICENSE V3\n\nCOPYRIGHT AND PERMISSION NOTICE\nCopyright 2016-2023 Unicode, "
    "Inc.\n...\n3rd-party: GNU GENERAL PUBLIC LICENSE Version 3 for autoconf scripts\n"
)
GOMP_TEXT = (
    "GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n...\nGCC RUNTIME LIBRARY "
    "EXCEPTION\nVersion 3.1, 31 March 2009\n"
)


def test_a_library_s_own_statement_and_exceptions_are_read():
    assert images._own_statement("lzma", XZ_SECTION) == "Public domain"
    assert licences.identify_all(ICU_TEXT) == "Unicode-3.0"
    assert licences.identify_all(GOMP_TEXT) == "GPL-3.0-or-later WITH GCC-exception-3.1"
    assert licences.identify_all(FREETYPE_TEXT) == "FTL OR GPL-2.0"


def test_strict_mode_is_the_default_for_a_public_publish():
    assert publishing.strict({}, public=True)
    assert not publishing.strict({}, public=False)
    assert not publishing.strict({"IDP_THIRD_PARTY_NOTICE_STRICT": "0"}, public=True)
    assert publishing.strict({"IDP_THIRD_PARTY_NOTICE_STRICT": "1"}, public=False)
    built = notice.build(
        version="9.9.9", components=[_npm("secret", "UNLICENSED")], texts={}
    )
    with pytest.raises(publishing.NoticeError, match="the publish is public"):
        publishing.refuse_blockers(built, {}, lambda _l: None, public=True)


def _manifest_layout(tmp_path):
    """A layout whose images have real manifests and configs, as the engine writes."""
    out = Layout(tmp_path / "oci")
    base = out.blob(base_layer(tmp_path))
    app = out.blob(app_layer())

    def image(key, *layers):
        diff_ids = [
            "sha256:"
            + hashlib.sha256(
                gzip.decompress(
                    (
                        out.root / "blobs" / "sha256" / layer["digest"].split(":")[1]
                    ).read_bytes()
                )
            ).hexdigest()
            for layer in layers
        ]
        config = out.blob(
            json.dumps(
                {
                    "rootfs": {"type": "layers", "diff_ids": diff_ids},
                    "history": [{"created_by": "base"}],
                }
            ).encode()
        )
        manifest = out.blob(
            json.dumps(
                {
                    "schemaVersion": 2,
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "config": {
                        "mediaType": "application/vnd.oci.image.config.v1+json",
                        **config,
                    },
                    "layers": [
                        {"mediaType": image_notices.LAYER_MEDIA_TYPE, **layer}
                        for layer in layers
                    ],
                }
            ).encode()
        )
        out.records.append(
            {
                "key": key,
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "config": config["digest"],
                "layers": list(layers),
                "recipe": "python",
                "lock": {"firstParty": []},
                **manifest,
            }
        )

    image("with-app", base, app)
    image("base-only", base)
    return out.write()


def _notice_in_image(layout, key):
    records = {
        r["key"]: r for r in json.loads((layout / "images.json").read_text())["images"]
    }
    manifest = json.loads(
        (
            layout / "blobs" / "sha256" / records[key]["digest"].split(":")[1]
        ).read_bytes()
    )
    config = json.loads(
        (
            layout / "blobs" / "sha256" / manifest["config"]["digest"].split(":")[1]
        ).read_bytes()
    )
    assert len(config["rootfs"]["diff_ids"]) == len(manifest["layers"])
    assert config["history"][-1]["created_by"] == image_notices.NOTICE_HISTORY
    last = layout / "blobs" / "sha256" / manifest["layers"][-1]["digest"].split(":")[1]
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(last.read_bytes()))) as tar:
        return records[key]["digest"], tar.extractfile(
            image_notices.IMAGE_NOTICE_PATH
        ).read().decode()


def test_each_image_carries_its_own_notice_and_a_rerun_keeps_its_digest(tmp_path):
    layout = _manifest_layout(tmp_path)
    before = {
        r["key"]: r["digest"]
        for r in json.loads((layout / "images.json").read_text())["images"]
    }
    found = third_party.scan_images(layout, cache_dir=tmp_path / "cache", workers=1)
    changed = third_party.add_notices_to_images(layout, found, version="9.9.9")
    assert set(changed) == {"with-app", "base-only"}
    assert all(changed[k] != before[k] for k in changed)
    digest, text = _notice_in_image(layout, "with-app")
    assert text.startswith(
        "The GenAI IDP Accelerator container image with-app includes the following "
        "third-party software/licensing:\n\n"
    )
    assert "** goodlib; version 1.0 -- " in text
    assert "\nIn: " not in text  # an image's own notice names no other image
    _, base_text = _notice_in_image(layout, "base-only")
    assert "goodlib" not in base_text  # only that image's components
    # Applying it again replaces the notice layer rather than adding one, and the
    # same notice gives the same digest.
    again = third_party.add_notices_to_images(layout, found, version="9.9.9")
    assert again == changed
    index = json.loads((layout / "index.json").read_text())
    assert {m["digest"] for m in index["manifests"]} == set(changed.values())


# --------------------------------------------------------------------------- #
# What no release may hold, and the libraries the Python runtime copies
# --------------------------------------------------------------------------- #


AGPL_TEXT = "GNU AFFERO GENERAL PUBLIC LICENSE\nVersion 3, 19 November 2007\n"


def test_a_javascript_package_manager_or_an_agpl_component_fails_every_publish(
    tmp_path, layout
):
    site = "var/lang/lib/python3.12/site-packages"
    out = Layout(tmp_path / "forbidden")
    out.image(
        "node",
        out.blob(
            _tar_layer(
                {
                    "usr/local/bin/npx": b"#!/usr/bin/env node\n",
                    "usr/local/lib/node_modules/corepack/package.json": (
                        b'{"name": "corepack", "version": "0.31.0"}'
                    ),
                },
                executable=("usr/local/bin/npx",),
            )
        ),
    )
    out.image(
        "agpl",
        out.blob(
            _tar_layer(
                {
                    f"{site}/strong-1.0.dist-info/METADATA": metadata(
                        "strong", "1.0", "License-Expression: AGPL-3.0-only"
                    ),
                    f"{site}/strong-1.0.dist-info/licenses/LICENSE": AGPL_TEXT.encode(),
                }
            )
        ),
    )
    found = third_party.scan_images(
        out.write(), cache_dir=tmp_path / "cache", workers=1
    )
    with pytest.raises(publishing.NoticeError) as refused:
        third_party.refuse_forbidden_in_images(found)
    message = str(refused.value)
    assert "node: " in message and "npx" in message and "corepack" in message
    assert "strong 1.0 is under License-Expression: AGPL-3.0-only (AGPL)" in message
    # Strict mode does not decide it: the refusal is the same with strict off.
    built = notice.build(
        version="9.9.9",
        components=found.inventory.components,
        texts=found.inventory.texts,
        images=found.inventory.images,
        package_managers=found.inventory.package_managers,
    )
    publishing.refuse_blockers(
        built, {"IDP_THIRD_PARTY_NOTICE_STRICT": "0"}, lambda _l: None
    )
    with pytest.raises(publishing.NoticeError):
        publishing.refuse_forbidden(built)
    # The fixture's images hold neither.
    third_party.refuse_forbidden_in_images(
        third_party.scan_images(layout, cache_dir=tmp_path / "cache", workers=1)
    )


GPL3_TEXT = (
    "GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n\n"
    "Copyright (C) 2007 Free Software Foundation, Inc. <https://fsf.org/>\n"
)


def _noted_library(name: str) -> bytes:
    note = json.dumps(
        {
            "type": "rpm",
            "name": name,
            "version": "1.0-1.amzn2023",
            "architecture": "aarch64",
        },
        separators=(",", ":"),
    ).encode()
    return b"\x7fELF" + b"\0" * 60 + note + b"\0"


def test_a_library_the_runtime_copies_takes_the_licence_files_the_image_build_adds(
    tmp_path,
):
    out = Layout(tmp_path / "oci")
    out.image(
        "lambda",
        out.blob(
            _tar_layer(
                {
                    "var/lang/lib/libgdbm.so.6": _noted_library("gdbm"),
                    "var/lang/lib/libbz2.so.1": _noted_library("bzip2"),
                    "usr/share/doc/idp/gdbm/COPYING": GPL3_TEXT.encode(),
                    "usr/share/doc/idp/SOURCES.txt": (
                        b"The source of gdbm 1.0-1.amzn2023 is published with this "
                        b"release in sources/.\n"
                    ),
                }
            )
        ),
    )
    found = third_party.scan_images(
        out.write(), cache_dir=tmp_path / "cache", workers=1
    )
    built = third_party.release_notice(version="9.9.9", images_found=found, ui=None)
    text = built.text()
    gdbm = entry(text, "gdbm")
    assert gdbm.startswith(
        "** gdbm; version 1.0-1.amzn2023 -- no address recorded\n"
        "Copyright (C) 2007 Free Software Foundation, Inc. <https://fsf.org/>\n"
        "License: GPL-3.0"
    )
    assert f"as {notice.IMAGE_SOURCES_PATH} in the image describes" in flat(gdbm)
    assert notice.SOURCES_MANIFEST in gdbm and GPL3_TEXT.strip() in gdbm
    # Nothing is claimed for an image whose SOURCES.txt does not name the component,
    # or that has none.
    bare = Layout(tmp_path / "bare")
    bare.image(
        "lambda",
        bare.blob(
            _tar_layer(
                {
                    "var/lang/lib/libgdbm.so.6": _noted_library("gdbm"),
                    "usr/share/doc/idp/gdbm/COPYING": GPL3_TEXT.encode(),
                }
            )
        ),
    )
    unlisted = third_party.release_notice(
        version="9.9.9",
        images_found=third_party.scan_images(
            bare.write(), cache_dir=tmp_path / "cache", workers=1
        ),
        ui=None,
    ).text()
    assert "published with each release" not in unlisted
    assert "\nLicense: GPL-3.0" in entry(unlisted, "gdbm")
    bzip2 = next(e for e in built.entries if e.component.name == "bzip2")
    assert bzip2.blockers and "published with each release" not in entry(text, "bzip2")
    assert not [e for e in built.entries if "SOURCES.txt" in e.component.evidence]


def test_code_that_only_carries_a_licence_like_name_is_not_licence_text():
    for name in (
        "licences.py",
        "notice.cpython-312.pyc",
        "license-update.mjs",
        "LICENSE.json",
    ):
        assert not layers.licence_name(name), name
    for name in ("LICENSE", "NOTICE.txt", "COPYING.LIB", "LICENSE.md", "notice.html"):
        assert layers.licence_name(name), name


def _debian_image(tmp_path, name, *, sources=None, drop=()):
    files = {
        "var/lib/dpkg/status": b"Package: hello\nStatus: install ok installed\nVersion: 2.10-3\n",
        "var/lib/dpkg/info/hello.md5sums": (
            hashlib.md5(b"hi", usedforsecurity=False).hexdigest() + "  usr/bin/hello\n"
        ).encode(),
        "usr/bin/hello": b"hi",
        "usr/bin/dpkg": b"dpkg",
        "usr/bin/apt-get": b"apt",
        "usr/share/doc/hello/copyright": b"License: GPL-2+\n",
        "etc/os-release": b'PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\n',
    }
    if sources is not None:
        files["etc/apt/sources.list.d/debian.sources"] = sources
    for path in drop:
        files.pop(path)
    out = Layout(tmp_path / name)
    out.image(name, out.blob(layer_blob(files)))
    return _inventory(out.write(), tmp_path).checks[name]


DEBIAN_SOURCES = (
    b"Types: deb\nURIs: http://deb.debian.org/debian\nSuites: bookworm\n"
    b"Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg\n"
)


@pytest.mark.parametrize(
    "sources, drop, reason",
    [
        (None, (), "the image has no apt sources"),
        (b"# nothing\n", (), "the apt sources name no repository"),
        (
            DEBIAN_SOURCES + b"URIs: https://example.com/apt\n",
            (),
            "repositories other than Debian's: example.com",
        ),
        (
            b"Types: deb\nURIs: http://deb.debian.org/debian\n",
            (),
            "to the Debian archive keyring (no Signed-By)",
        ),
        (DEBIAN_SOURCES, ("usr/bin/apt-get",), "are not both in the image"),
        (
            DEBIAN_SOURCES,
            ("usr/share/doc/hello/copyright",),
            "1 Debian packages have no /usr/share/doc/<package>/copyright: hello",
        ),
    ],
)
def test_a_debian_image_that_fails_a_condition_is_not_referred(
    tmp_path, sources, drop, reason
):
    check = _debian_image(tmp_path, "deb", sources=sources, drop=drop)
    assert not check.referable
    assert any(reason in r for r in check.reasons), check.reasons
    assert _debian_image(tmp_path, "ok", sources=DEBIAN_SOURCES).referable


def test_an_rpm_image_without_its_package_manager_or_from_another_vendor_is_listed(
    tmp_path,
):
    database = rpm_database(
        [rpm_header("tool", vendor="Somebody Else", files=[("usr/bin/tool", b"t", 0)])],
        tmp_path / "foreign.sqlite",
    )
    out = Layout(tmp_path / "oci")
    out.image(
        "foreign",
        out.blob(
            layer_blob(
                {
                    "var/lib/rpm/rpmdb.sqlite": database,
                    "usr/bin/tool": b"t",
                    "etc/os-release": b'PRETTY_NAME="Amazon Linux 2023"\n',
                }
            )
        ),
    )
    check = _inventory(out.write(), tmp_path).checks["foreign"]
    assert not check.referable
    assert "the rpm package manager is not in the image" in check.reasons
    assert any("tool (Somebody Else)" in r for r in check.reasons)


def test_what_the_notice_could_not_read_is_reported_and_refused_when_strict():
    built = notice.build(version="9.9.9", components=[], texts={})
    built.unread = ["layer sha256:ab: not a gzip stream"]
    said: list[str] = []
    publishing.refuse_blockers(built, {}, said.append)
    assert said == ["Third-party notice: not read: layer sha256:ab: not a gzip stream"]
    with pytest.raises(publishing.NoticeError, match="1 items it could not read"):
        publishing.refuse_blockers(
            built, {"IDP_THIRD_PARTY_NOTICE_STRICT": "1"}, said.append
        )


def _npm_layer_image(out: Layout, key: str) -> None:
    out.image(
        key,
        out.blob(
            _tar_layer(
                {"usr/local/bin/npm": b"#!/usr/bin/env node\n"},
                executable=("usr/local/bin/npm",),
            )
        ),
    )


def test_the_publisher_puts_each_image_s_notice_in_it_and_refuses_a_package_manager(
    tmp_path, monkeypatch
):
    import idp_sdk._core.publish as publish_module

    layout = _manifest_layout(tmp_path)
    monkeypatch.setattr(publish_module, "IMAGE_LAYOUT_DIR", str(layout))
    monkeypatch.setattr(publish_module, "IMAGE_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE", raising=False)
    pub = _bare_publisher(tmp_path, monkeypatch)
    found = pub.add_third_party_notices_to_images()
    assert found is not None
    _, text = _notice_in_image(layout, "with-app")
    assert text.startswith("The GenAI IDP Accelerator container image with-app ")
    future, executor = pub.start_third_party_scan()
    assert future.result() is found  # the scan is not repeated
    executor.shutdown()
    # With the notice off nothing is added, but what no image may hold is still read.
    monkeypatch.setenv("IDP_THIRD_PARTY_NOTICE", "off")
    assert (
        _bare_publisher(tmp_path, monkeypatch).add_third_party_notices_to_images()
        is None
    )
    forbidden = Layout(tmp_path / "forbidden")
    _npm_layer_image(forbidden, "node")
    monkeypatch.setattr(publish_module, "IMAGE_LAYOUT_DIR", str(forbidden.write()))
    with pytest.raises(Exception, match="The images cannot be published: .*npm"):
        _bare_publisher(tmp_path, monkeypatch).add_third_party_notices_to_images()
    monkeypatch.setattr(publish_module, "IMAGE_LAYOUT_DIR", str(tmp_path / "none"))
    assert (
        _bare_publisher(tmp_path, monkeypatch).add_third_party_notices_to_images()
        is None
    )


def test_the_extension_operation_puts_each_image_s_notice_in_it(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from idp_sdk import IDPClient
    from idp_sdk.exceptions import IDPValidationError

    layout = _manifest_layout(tmp_path)
    images_ = SimpleNamespace(
        layout_dir=str(layout),
        work_dir=str(tmp_path / "work"),
        checkout=str(tmp_path),
        digests={},
    )
    operations = IDPClient(region="us-east-1").publish
    changed = operations.add_extension_image_notices(
        images_, version="1.0.0", product="Demo extension"
    )
    assert set(changed) == {"with-app", "base-only"}
    assert images_.digests == changed
    _, text = _notice_in_image(layout, "base-only")
    assert text.startswith("The Demo extension container image base-only ")
    forbidden = Layout(tmp_path / "forbidden")
    _npm_layer_image(forbidden, "node")
    images_.layout_dir = str(forbidden.write())
    with pytest.raises(IDPValidationError, match="cannot be published"):
        operations.add_extension_image_notices(
            images_, version="1.0.0", product="Demo extension"
        )
    images_.layout_dir = str(tmp_path / "none")
    assert (
        operations.add_extension_image_notices(
            images_, version="1.0.0", product="Demo extension"
        )
        == {}
    )


@pytest.mark.parametrize(
    "declared, shown",
    [
        ("License-Expression: MIT | Classifier: OSI Approved :: MIT License", "MIT"),
        ("License: BSD | Classifier: OSI Approved :: BSD License", "BSD"),
        (
            "Classifier: OSI Approved :: Apache Software License",
            "Apache Software License",
        ),
        ("Apache-2.0", "Apache-2.0"),
    ],
)
def test_a_python_licence_is_shown_without_its_metadata_field_names(declared, shown):
    built = notice.build(
        version="9.9.9",
        components=[images.Component("python", "pkg", "1.0", declared)],
        texts={},
    )
    assert f"\nLicense: {shown}\n" in built.text()
    assert json.loads(built.json())["components"][0]["licenceDeclared"] == declared


def test_an_agpl_package_referred_to_its_distribution_is_refused(tmp_path):
    database = rpm_database(
        [
            rpm_header(
                "ghostscript",
                license="AGPL-3.0-or-later",
                files=[("usr/bin/gs", b"gs", 0)],
            ),
            rpm_header(
                "rpm",
                files=[("usr/bin/rpm", b"rpm\n", 0), ("usr/bin/microdnf", b"dnf\n", 0)],
            ),
        ],
        tmp_path / "agpl.sqlite",
    )
    out = Layout(tmp_path / "oci")
    out.image(
        "signed",
        out.blob(
            layer_blob(
                {
                    "var/lib/rpm/rpmdb.sqlite": database,
                    "usr/bin/gs": b"gs",
                    "usr/bin/rpm": b"rpm\n",
                    "usr/bin/microdnf": b"dnf\n",
                    "etc/os-release": b'PRETTY_NAME="Amazon Linux 2023"\n',
                }
            )
        ),
    )
    found = third_party.scan_images(out.write(), cache_dir=tmp_path / "c", workers=1)
    assert found.inventory.checks["signed"].referable
    with pytest.raises(
        publishing.NoticeError, match="ghostscript 1.0-1.amzn2023 is under"
    ):
        third_party.refuse_forbidden_in_images(found)


def test_a_package_file_a_later_layer_removes_keeps_the_image_from_being_referred(
    tmp_path,
):
    out = Layout(tmp_path / "oci")
    base = out.blob(base_layer(tmp_path))
    slimmed = out.blob(layer_blob({"usr/bin/.wh.bash": b""}))
    out.image("slimmed", base, slimmed)
    check = _inventory(out.write(), tmp_path).checks["slimmed"]
    assert not check.referable
    assert any(
        "1 files an rpm package installed are not in the image: bash: /usr/bin/bash"
        in r
        for r in check.reasons
    ), check.reasons
    removed = _debian_image(tmp_path, "deb", sources=DEBIAN_SOURCES)
    assert removed.referable  # the Debian fixture's own files are all present


def test_the_release_notice_names_the_images_json_that_is_uploaded(
    tmp_path, monkeypatch
):
    import idp_sdk._core.publish as publish_module

    layout = _manifest_layout(tmp_path)
    monkeypatch.setattr(publish_module, "IMAGE_LAYOUT_DIR", str(layout))
    monkeypatch.setattr(publish_module, "IMAGE_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE", raising=False)
    found = _bare_publisher(tmp_path, monkeypatch).add_third_party_notices_to_images()
    assert (
        found.manifest_sha256
        == hashlib.sha256((layout / "images.json").read_bytes()).hexdigest()
    )


def test_the_blocker_report_names_where_the_blockers_are_and_why():
    built = notice.build(
        version="9.9.9", components=[_npm("secret", "UNLICENSED")], texts={}
    )
    said: list[str] = []
    publishing.refuse_blockers(built, {}, said.append)
    assert said[0] == (
        "Third-party notice: 1 blockers (a licence or its text is missing; each is "
        'listed under "blockers" in third-party-inventory.json):'
    )
    assert said[1].endswith(
        "secret 1.0.0: licence not determined; no licence text in the artifact"
    )
    assert "section" not in " ".join(said)
    assert [b["name"] for b in json.loads(built.json())["blockers"]] == ["secret"]


def test_a_debian_file_removed_by_a_later_layer_is_reported_and_a_slim_one_is_not(
    tmp_path,
):
    def md5(data: bytes) -> str:
        return hashlib.md5(data, usedforsecurity=False).hexdigest()

    files = {
        "var/lib/dpkg/status": b"Package: hello\nStatus: install ok installed\nVersion: 2.10-3\n",
        "var/lib/dpkg/info/hello.md5sums": (
            f"{md5(b'hi')}  usr/bin/hello\n{md5(b'man')}  usr/share/man/man1/hello.1.gz\n"
        ).encode(),
        "usr/bin/hello": b"hi",
        "usr/bin/dpkg": b"dpkg",
        "usr/bin/apt-get": b"apt",
        "usr/share/doc/hello/copyright": b"License: GPL-2+\n",
        "etc/os-release": b'PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\n',
        "etc/apt/sources.list.d/debian.sources": DEBIAN_SOURCES,
    }
    out = Layout(tmp_path / "oci")
    base = out.blob(layer_blob(files))
    out.image("slim", base)
    out.image("removed", base, out.blob(layer_blob({"usr/bin/.wh.hello": b""})))
    checks = _inventory(out.write(), tmp_path).checks
    assert checks["slim"].referable, checks["slim"].reasons
    assert not checks["removed"].referable
    assert any(
        "1 files a Debian package installed are not in the image: hello: /usr/bin/hello"
        in r
        for r in checks["removed"].reasons
    )


def test_the_first_entry_names_the_address_of_whoever_publishes(tmp_path, monkeypatch):
    import idp_sdk._core.publish as publish_module

    layout = _manifest_layout(tmp_path)
    monkeypatch.setattr(publish_module, "IMAGE_LAYOUT_DIR", str(layout))
    monkeypatch.setattr(publish_module, "IMAGE_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.delenv("IDP_THIRD_PARTY_NOTICE", raising=False)
    _bare_publisher(tmp_path, monkeypatch).add_third_party_notices_to_images()
    _, text = _notice_in_image(layout, "base-only")
    assert (
        f"** GenAI IDP Accelerator; version 9.9.9 -- {notice.ACCELERATOR_ADDRESS}\n"
        in text
    )
    # Anyone else names their own address, or none: never the accelerator's.
    other = notice.build(
        version="1.0.0",
        components=[],
        texts={},
        product="Demo extension",
        first_party_address="https://aws.amazon.com/marketplace/pp/prodview-demo",
    ).text()
    assert (
        "** Demo extension; version 1.0.0 -- https://aws.amazon.com/marketplace/pp/prodview-demo\n"
        in other
    )
    bare = notice.build(
        version="1.0.0", components=[], texts={}, product="Demo extension"
    )
    assert "** Demo extension; version 1.0.0 -- no address recorded\n" in bare.text()
    assert notice.ACCELERATOR_ADDRESS not in other + bare.text()


# --------------------------------------------------------------------------- #
# Licences taken from a component's public repository
# --------------------------------------------------------------------------- #


def test_the_checked_in_registries_load_and_every_file_matches_its_sha256():
    from idp_sdk._core.third_party import upstream_licences

    repo = Path(__file__).resolve().parents[4]
    images_ = upstream_licences.load(upstream_licences.IMAGES_REGISTRY)
    ui_ = upstream_licences.load(repo / "src" / "ui" / "notices" / "upstream")
    assert ("binary", "aws-lambda-web-adapter", "0.9.1") in images_
    assert ("python", "certifi", "2024.8.30") in images_
    assert ("go-module", "Go standard library", "go1.27.5") in images_
    assert ("npm", "encode-utf8", "1.0.3") in ui_
    for entry in list(images_.values()) + list(ui_.values()):
        assert entry.licence and entry.files, entry.name
    # What the 0.7.0 release holds with no licence text of its own: a shaded
    # artifact, a class tree with no Maven metadata, the decider's model files, the
    # retired runner's Terraform binary, and an npm package with no licence file.
    jar = "dmn-engine-0.1.0.jar"
    assert images_[("maven", "org.kie:kie-dmn-core", "10.2.0")].licence == "Apache-2.0"
    saxon = f"unidentified classes under net/sf/saxon/ in {jar}"
    assert images_[("java", saxon, "")].licence == "MPL-2.0"
    assert images_[("data", "data files in /opt/model", "")].licence == "Apache-2.0"
    terraform = "unidentified executable /opt/idp-terraform/bin/terraform"
    assert images_[("binary", terraform, "")].licence == "BUSL-1.1"
    assert ui_[("npm", "agent-base", "6.0.2")].licence == "MIT"


def test_the_model_file_entries_pin_the_revisions_the_decider_image_builds_from():
    """The model-file entries are keyed by path alone, so a model bump would keep
    them applying; tie their Hub revisions to the image's pins instead."""
    from idp_sdk._core.third_party import upstream_licences

    repo = Path(__file__).resolve().parents[4]
    image = json.loads(
        (repo / "feature-platform/decision-model-decider/image/image.json").read_text()
    )
    pinned = {(m["model"], m["revision"]) for m in image["huggingFaceModels"]}
    entries = upstream_licences.load(upstream_licences.IMAGES_REGISTRY)
    models = [
        e
        for (kind, name, _v), e in entries.items()
        if kind == "data" and name.startswith("data files in /opt/model")
    ]
    assert len(models) == 2
    for entry in models:
        cited = set()
        for source, _text in entry.files:
            prefix = "https://huggingface.co/"
            assert source.startswith(prefix), source
            owner, name, _resolve, revision = source[len(prefix) :].split("/")[:4]
            cited.add((f"{owner}/{name}", revision))
        assert cited == pinned, entry.name


def test_the_generator_font_entry_matches_the_font_the_image_build_copies():
    """The font entry is keyed by its directory, so it must name exactly what the
    generator's build context puts there, and its text must be the OFL.txt the
    build copies beside it into /usr/share/doc/idp/indie-flower/."""
    from idp_sdk._core.third_party import upstream_licences

    repo = Path(__file__).resolve().parents[4]
    fonts = repo / "feature-platform/idp-data-generator/agent-source/fonts"
    assert sorted(p.name for p in fonts.iterdir()) == [
        "IndieFlower-Regular.ttf",
        "OFL.txt",
    ]
    entry = upstream_licences.load(upstream_licences.IMAGES_REGISTRY)[
        ("data", "data files in /home/appuser/fonts", "")
    ]
    assert entry.licence == "OFL-1.1"
    assert [text for _source, text in entry.files] == [
        (fonts / "OFL.txt").read_text(encoding="utf-8")
    ]


def test_registry_texts_for_model_files_replace_the_unstated_terms_note():
    from idp_sdk._core.third_party import upstream_licences
    from idp_sdk._core.third_party.images import DATA_TERMS_NOT_STATED, Component

    entries = upstream_licences.load(upstream_licences.IMAGES_REGISTRY)
    model = Component(
        "data", "data files in /opt/model", "", "", notes=[DATA_TERMS_NOT_STATED]
    )
    other = Component(
        "data", "data files in /opt/other", "", "", notes=[DATA_TERMS_NOT_STATED]
    )
    texts: dict[str, str] = {}
    upstream_licences.apply([model, other], texts, entries)
    assert model.declared == "Apache-2.0" and len(model.texts) == 2
    assert DATA_TERMS_NOT_STATED not in model.notes
    # The entry's own textNote says where the texts are, not the default sentence.
    assert any(
        n.startswith("the image carries these licence files") for n in model.notes
    )
    assert not any("carries no licence text for it" in n for n in model.notes)
    # A group the registry does not name keeps the note, and stays unattributed.
    assert other.notes == [DATA_TERMS_NOT_STATED] and not other.texts


def test_a_registry_file_whose_bytes_changed_is_refused(tmp_path):
    from idp_sdk._core.third_party import upstream_licences

    (tmp_path / "texts").mkdir()
    (tmp_path / "texts" / "LICENSE").write_text("MIT License\n")
    (tmp_path / "index.json").write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "components": [
                    {
                        "kind": "binary",
                        "name": "tool",
                        "version": "1.0",
                        "licence": "MIT",
                        "files": [
                            {
                                "file": "texts/LICENSE",
                                "source": "https://x",
                                "sha256": "0" * 64,
                            }
                        ],
                    }
                ],
            }
        )
    )
    with pytest.raises(
        upstream_licences.RegistryError, match="differs from the SHA-256"
    ):
        upstream_licences.load(tmp_path)


def _adapter_layout(tmp_path):
    out = Layout(tmp_path / "oci")
    out.image(
        "lwa",
        out.blob(
            _tar_layer(
                {"opt/extensions/lambda-adapter": b"\x7fELF adapter"},
                executable=("opt/extensions/lambda-adapter",),
            )
        ),
    )
    return out.write()


def test_the_lambda_web_adapter_takes_its_licence_from_its_repository_at_its_version(
    tmp_path,
):
    repo = tmp_path / "repo"
    (repo / "images").mkdir(parents=True)
    (repo / "images" / "base-images.lock.json").write_text(
        json.dumps(
            {
                "images": {
                    "lambda-adapter": {
                        "ref": "public.ecr.aws/awsguru/aws-lambda-adapter:0.9.1",
                        "digest": "sha256:ab",
                    }
                }
            }
        )
    )
    found = third_party.scan_images(
        _adapter_layout(tmp_path), repo_root=repo, cache_dir=tmp_path / "c", workers=1
    )
    built = third_party.release_notice(version="9.9.9", images_found=found, ui=None)
    adapter = entry(built.text(), "aws-lambda-web-adapter")
    assert "\nLicense: Apache-2.0\n" in adapter
    assert "Apache License" in adapter and "Version 2.0, January 2004" in adapter
    assert "public repository at this version" in adapter
    assert not built.blockers


def test_pip_s_vendored_packages_and_go_s_standard_library_are_named(tmp_path):
    site = "var/lang/lib/python3.12/site-packages"
    out = Layout(tmp_path / "oci")
    out.image(
        "lambda",
        out.blob(
            _tar_layer(
                {
                    f"{site}/pip/_vendor/vendor.txt": (
                        b"CacheControl==0.14.1\nrequests==2.32.3\n    certifi==2024.8.30\n"
                        b"unknown-thing==0.0.1  # a comment\n"
                    ),
                    "usr/local/bin/aws-tool": _go_binary(
                        "corp.example/tool", [("github.com/stretchr/objx", "v0.5.2")]
                    ),
                },
                executable=("usr/local/bin/aws-tool",),
            )
        ),
    )
    found = third_party.scan_images(out.write(), cache_dir=tmp_path / "c", workers=1)
    built = third_party.release_notice(version="9.9.9", images_found=found, ui=None)
    text = built.text()
    certifi = entry(text, "certifi")
    assert certifi.startswith(
        "** certifi; version 2024.8.30 -- https://github.com/certifi/python-certifi\n"
    )
    assert "\nLicense: MPL-2.0\n" in certifi and "Mozilla Public License" in certifi
    assert "vendored inside pip" in certifi
    assert "\nLicense: Apache-2.0\n" in entry(text, "CacheControl")
    stdlib = next(e for e in built.entries if e.component.name == "Go standard library")
    assert (
        stdlib.component.version == "go1.22.5" and stdlib.blockers
    )  # not in the registry
    # A vendored package the registry does not hold is still listed, as a blocker.
    assert [e for e in built.blockers if e.component.name == "unknown-thing"]


def test_a_wheel_licence_file_that_includes_a_shared_one_is_named_by_it():
    assert (
        licences.identify_all(
            "Apache License\nVersion 2.0, January 2004\n\n--- LLVM Exceptions to the Apache "
            "2.0 License ----\n"
        )
        == "Apache-2.0 WITH LLVM-exception"
    )
    for text, name in (
        ("Creative Commons Attribution 4.0 International Public License", "CC-BY-4.0"),
        ("PNG Reference Library License version 2\n", "libpng-2.0"),
        (
            "// Anti-Grain Geometry - Version 2.3\n// Permission to copy",
            "LicenseRef-AGG-2.3",
        ),
        (
            'HarfBuzz is licensed under the so-called "Old MIT" license.',
            "MIT-Modern-Variant",
        ),
        (
            "this software is based in part on the work of the Independent JPEG Group",
            "IJG",
        ),
        (
            "Copyright (c) 1988-1997 Sam Leffler\nPermission to use, copy, modify, "
            "distribute, and sell this software",
            "libtiff",
        ),
        (
            "3. This notice may not be removed or altered; altered source versions must be plainly marked",
            "Zlib",
        ),
    ):
        assert licences.identify_all(text) == name, text
        assert licences.families(name) not in (
            [licences.UNRECOGNISED],
            [licences.NOT_DECLARED],
        ), name


def test_a_wheel_licence_file_is_followed_to_the_shared_text_it_includes(tmp_path):
    site = "var/task"
    out = Layout(tmp_path / "oci")
    out.image(
        "lambda",
        out.blob(
            _tar_layer(
                {
                    f"{site}/pdfium-1.0.dist-info/METADATA": metadata(
                        "pdfium", "1.0", "License: BSD-3-Clause"
                    ),
                    f"{site}/pdfium-1.0.dist-info/licenses/LICENSE": b"BSD licence\n",
                    f"{site}/pdfium-1.0.dist-info/licenses/BUILD_LICENSES/abseil.txt": (
                        b"#include ./SHARED/Apache-2.0.txt\n"
                    ),
                    f"{site}/pdfium-1.0.dist-info/licenses/BUILD_LICENSES/SHARED/Apache-2.0.txt": (
                        APACHE_TEXT.encode()
                    ),
                }
            )
        ),
    )
    found = third_party.scan_images(out.write(), cache_dir=tmp_path / "c", workers=1)
    abseil = _by_name(found.inventory, "abseil (in the pdfium wheel)")
    assert abseil.declared == "Apache-2.0"
    assert APACHE_TEXT in {found.inventory.texts[d] for d in abseil.texts}


def test_a_layout_that_already_carries_the_notices_reads_the_same(tmp_path):
    layout = _manifest_layout(tmp_path)
    first = third_party.scan_images(layout, cache_dir=tmp_path / "cache", workers=1)
    third_party.add_notices_to_images(layout, first, version="9.9.9")
    again = third_party.scan_images(layout, cache_dir=tmp_path / "cache", workers=1)
    # The notice is not read as an input (one over 1 MB was reported as unread).
    assert not layers.wants_text(notice.IMAGE_NOTICE_PATH)
    assert layers.wants_text("usr/share/doc/idp/gdbm/COPYING")
    assert again.inventory.unread == first.inventory.unread == []
    assert [c.key for c in again.inventory.components] == [
        c.key for c in first.inventory.components
    ]


def _rpm_image(tmp_path, name, *, algorithm, files_layer=None):
    database = rpm_database(
        [
            rpm_header(
                "tool", files=[("usr/bin/tool", b"tool\n", 0)], algorithm=algorithm
            ),
            rpm_header(
                "rpm",
                files=[("usr/bin/rpm", b"rpm\n", 0), ("usr/bin/microdnf", b"dnf\n", 0)],
                algorithm=algorithm,
            ),
        ],
        tmp_path / f"{name}.sqlite",
    )
    out = Layout(tmp_path / name)
    blobs = [
        out.blob(
            layer_blob(
                {
                    "var/lib/rpm/rpmdb.sqlite": database,
                    "usr/bin/tool": b"tool\n",
                    "usr/bin/rpm": b"rpm\n",
                    "usr/bin/microdnf": b"dnf\n",
                    "etc/os-release": b'PRETTY_NAME="Amazon Linux 2023"\n',
                }
            )
        )
    ]
    if files_layer:
        blobs.append(out.blob(layer_blob(files_layer)))
    out.image(name, *blobs)
    return _inventory(out.write(), tmp_path).checks[name]


@pytest.mark.parametrize("algorithm", [2, 9, 10])
def test_rpm_digests_in_every_algorithm_rpm_records_are_compared(tmp_path, algorithm):
    check = _rpm_image(tmp_path, "ok", algorithm=algorithm)
    assert check.referable and check.files_checked == 3, check.reasons
    changed = _rpm_image(
        tmp_path,
        "changed",
        algorithm=algorithm,
        files_layer={"usr/bin/tool": b"patched\n"},
    )
    assert not changed.referable
    assert any(
        "files differ from their rpm package: tool: /usr/bin/tool" in r
        for r in changed.reasons
    )


def test_an_rpm_digest_algorithm_that_cannot_be_compared_fails_the_check(tmp_path):
    check = _rpm_image(tmp_path, "odd", algorithm=99)
    assert not check.referable
    assert any(
        "records file digests as 99, which this check cannot compare" in r
        for r in check.reasons
    )
    assert any("no file of its packages could be compared" in r for r in check.reasons)


# --------------------------------------------------------------------------- #
# An extension's own licence file
# --------------------------------------------------------------------------- #

OWN_LICENCE = (
    b"Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.\n\n"
    b"This software is licensed under the AWS proprietary licence.\n"
)


def _skills_layout(tmp_path, licence_bytes):
    out = Layout(tmp_path / "oci")
    out.image(
        "optimizer",
        out.blob(
            _tar_layer(
                {
                    "app/skills/LICENSE": licence_bytes,
                    "app/skills/skill.md": b"# a skill\n",
                }
            )
        ),
    )
    return out.write()


def _skills_notice(tmp_path, licence_bytes, declared):
    found = third_party.scan_images(
        _skills_layout(tmp_path, licence_bytes),
        cache_dir=tmp_path / "cache",
        first_party_licence_files=declared,
        workers=1,
    )
    return found, third_party.release_notice(
        version="0.2.1",
        images_found=found,
        ui=None,
        product="Demo extension",
        first_party_licence="the AWS proprietary licence in the LICENSE file",
    )


def test_a_licence_file_identical_to_the_declared_one_is_first_party(tmp_path):
    own = tmp_path / "project" / "LICENSE"
    own.parent.mkdir()
    own.write_bytes(OWN_LICENCE)
    found, built = _skills_notice(tmp_path, OWN_LICENCE, [own])
    assert not [c for c in found.inventory.components if "/app/skills" in c.name]
    assert not built.blockers
    assert found.inventory.first_party_licence_files == {
        "optimizer": ["/app/skills/LICENSE"]
    }
    # The machine-readable inventory records what was claimed, where, and why.
    assert json.loads(built.json())["firstPartyLicenceFiles"] == [
        {
            "image": "optimizer",
            "path": "/app/skills/LICENSE",
            "sha256": hashlib.sha256(OWN_LICENCE).hexdigest(),
            "declaredFile": "LICENSE",
        }
    ]
    first = built.text().split(f"\n\n{notice.SEPARATOR}\n\n")[0]
    assert "licensed under the AWS proprietary licence in the LICENSE file" in flat(
        first
    )
    assert (
        "Its licence file, byte-identical to the one in its source repository, is at /app/skills/LICENSE"
        in flat(first)
    )


@pytest.mark.parametrize(
    "image_bytes",
    [
        OWN_LICENCE[:-2] + b"!\n",  # one byte changed
        OWN_LICENCE.replace(b"\n", b"\r\n"),  # the same text with other line endings
    ],
)
def test_a_licence_file_that_differs_by_any_byte_stays_a_blocker(tmp_path, image_bytes):
    own = tmp_path / "project" / "LICENSE"
    own.parent.mkdir()
    own.write_bytes(OWN_LICENCE)
    found, built = _skills_notice(tmp_path, image_bytes, [own])
    assert [
        e for e in built.blockers if e.component.name == "licence files in /app/skills"
    ]
    assert found.inventory.first_party_licence_files == {}


def test_with_no_declared_licence_file_nothing_changes(tmp_path):
    found, built = _skills_notice(tmp_path, OWN_LICENCE, [])
    assert [
        e for e in built.blockers if e.component.name == "licence files in /app/skills"
    ]
    assert "Its licence file" not in built.text()


def test_a_stock_text_shared_with_a_dependency_keeps_the_dependency_attributed(
    tmp_path,
):
    site = "var/task"
    out = Layout(tmp_path / "oci")
    out.image(
        "ext",
        out.blob(
            _tar_layer(
                {
                    f"{site}/dep-1.0.dist-info/METADATA": metadata(
                        "dep", "1.0", "License-Expression: MIT"
                    ),
                    f"{site}/dep-1.0.dist-info/licenses/LICENSE": MIT_TEXT.encode(),
                    "licenses/tool/LICENSE": MIT_TEXT.encode(),
                    "app/LICENSE": MIT_TEXT.encode(),
                }
            )
        ),
    )
    found = images.inventory(
        out.write(),
        cache_dir=tmp_path / "cache",
        first_party_licence_sha256=[hashlib.sha256(MIT_TEXT.encode()).hexdigest()],
        workers=1,
    )
    dep = _by_name(found, "dep")
    assert {found.texts[d] for d in dep.texts} == {MIT_TEXT}  # still its own text
    assert _by_name(found, "tool").texts  # a /licenses/ directory is not claimed
    # Only the loose file no package owns can match.
    assert found.first_party_licence_files == {"ext": ["/app/LICENSE"]}


def test_declaring_a_stock_licence_text_as_first_party_is_refused(tmp_path):
    for name, text in (("MIT", MIT_TEXT), ("Apache-2.0", APACHE_TEXT)):
        declared = tmp_path / f"{name}-LICENSE"
        declared.write_text(text)
        with pytest.raises(
            publishing.NoticeError, match=rf"holds a standard licence text \({name}\)"
        ):
            third_party.scan_images(
                _skills_layout(tmp_path / name, text.encode()),
                cache_dir=tmp_path / "cache",
                first_party_licence_files=[declared],
                workers=1,
            )
    # A text the registries hold is refused even when no rule names it.
    repo = Path(__file__).resolve().parents[4]
    spdx = repo / "src" / "ui" / "notices" / "spdx" / "ISC.txt"
    with pytest.raises(publishing.NoticeError, match="holds a standard licence text"):
        third_party.first_party_licence_sha256(spdx, repo)


def test_the_extension_operations_refuse_a_stock_first_party_licence(tmp_path):
    from types import SimpleNamespace

    from idp_sdk import IDPClient
    from idp_sdk.exceptions import IDPValidationError

    layout = _manifest_layout(tmp_path)
    declared = tmp_path / "LICENSE"
    declared.write_text(MIT_TEXT)
    images_ = SimpleNamespace(
        layout_dir=str(layout),
        work_dir=str(tmp_path / "work"),
        checkout=str(Path(__file__).resolve().parents[4]),
        digests={},
    )
    operations = IDPClient(region="us-east-1").publish
    with pytest.raises(IDPValidationError, match="holds a standard licence text"):
        operations.add_extension_image_notices(
            images_,
            version="1.0.0",
            product="Demo extension",
            first_party_licence_file=str(declared),
        )
    with pytest.raises(IDPValidationError, match="holds a standard licence text"):
        operations.extension_third_party_notice(
            images=images_,
            ui_project=str(tmp_path),
            ui_bundle="demo ui-bundle.js",
            version="1.0.0",
            product="Demo extension",
            log=lambda _l: None,
            first_party_licence_file=str(declared),
        )


def _rpm_owned_licence_layout(tmp_path, licence_bytes):
    """An image whose rpm package installs a licence file outside the licence roots."""
    database = rpm_database(
        [
            rpm_header(
                "tool",
                # Not flagged as a licence file, so only the owned-path guard keeps
                # it from being claimed.
                files=[("opt/tool/LICENSE", licence_bytes, 0)],
            ),
            rpm_header(
                "rpm",
                files=[("usr/bin/rpm", b"rpm\n", 0), ("usr/bin/microdnf", b"dnf\n", 0)],
            ),
        ],
        tmp_path / "owned.sqlite",
    )
    out = Layout(tmp_path / "oci")
    out.image(
        "img",
        out.blob(
            layer_blob(
                {
                    "var/lib/rpm/rpmdb.sqlite": database,
                    "opt/tool/LICENSE": licence_bytes,
                    "usr/bin/rpm": b"rpm\n",
                    "usr/bin/microdnf": b"dnf\n",
                    "etc/os-release": b'PRETTY_NAME="Amazon Linux 2023"\n',
                }
            )
        ),
    )
    return out.write()


def test_a_package_owned_licence_file_is_listed_as_before_and_never_claimed(tmp_path):
    layout = _rpm_owned_licence_layout(tmp_path, OWN_LICENCE)
    plain = images.inventory(layout, cache_dir=tmp_path / "c", workers=1)
    claimed = images.inventory(
        layout,
        cache_dir=tmp_path / "c",
        first_party_licence_sha256=[hashlib.sha256(OWN_LICENCE).hexdigest()],
        workers=1,
    )
    # Listed exactly as without a declaration, and not claimed.
    assert [(c.key, sorted(c.texts)) for c in claimed.components] == [
        (c.key, sorted(c.texts)) for c in plain.components
    ]
    assert any(
        OWN_LICENCE.decode() in [plain.texts[d] for d in c.texts]
        for c in plain.components
    )
    assert claimed.first_party_licence_files == {}


def test_a_default_licence_file_with_a_stock_text_turns_the_rule_off(tmp_path):
    from idp_sdk._core.third_party import standard_licence

    repo = Path(__file__).resolve().parents[4]
    stock = tmp_path / "LICENSE"
    stock.write_text(MIT_TEXT)
    own = tmp_path / "OWN"
    own.write_bytes(OWN_LICENCE)
    assert third_party.default_licence_file(stock, repo) is None
    assert third_party.default_licence_file(own, repo) == own
    assert third_party.default_licence_file(tmp_path / "missing", repo) is None
    assert standard_licence(OWN_LICENCE, repo) is None


def test_the_extension_operation_uses_a_default_licence_file_only_when_it_is_its_own(
    tmp_path,
):
    from types import SimpleNamespace

    from idp_sdk import IDPClient

    def run(text: bytes, where: str):
        layout = _skills_layout(tmp_path / where, text)
        default = tmp_path / where / "LICENSE"
        default.write_bytes(text)
        images_ = SimpleNamespace(
            layout_dir=str(layout),
            work_dir=str(tmp_path / where / "work"),
            checkout=str(Path(__file__).resolve().parents[4]),
            digests={},
        )
        return IDPClient(region="us-east-1").publish.extension_third_party_notice(
            images=images_,
            ui_project=str(tmp_path),
            ui_bundle="demo ui-bundle.js",
            version="1.0.0",
            product="Demo extension",
            log=lambda _l: None,
            first_party_licence_file=str(default),
            first_party_licence_file_declared=False,
        )

    stock = run(MIT_TEXT.encode(), "stock")  # no error, and no claim
    assert [
        e for e in stock.entries if e.component.name == "licence files in /app/skills"
    ]
    own = run(OWN_LICENCE, "own")
    assert not [
        e for e in own.entries if e.component.name == "licence files in /app/skills"
    ]
    assert own.first_party_licence_files == ["/app/skills/LICENSE"]


OFL_TEXT = (
    "Copyright 2010 The Indie Flower Authors (kimberlygeswein.com),\n\n"
    "This Font Software is licensed under the SIL Open Font License, Version 1.1.\n"
)


def test_a_project_doc_directory_no_component_claims_is_listed_with_its_text(tmp_path):
    out = Layout(tmp_path / "oci")
    out.image(
        "gen",
        out.blob(
            _tar_layer(
                {
                    "var/lang/lib/libgdbm.so.6": _noted_library("gdbm"),
                    "usr/share/doc/idp/gdbm/COPYING": GPL3_TEXT.encode(),
                    "usr/share/doc/idp/indie-flower/OFL.txt": OFL_TEXT.encode(),
                    "home/appuser/fonts/IndieFlower-Regular.ttf": b"a font",
                }
            )
        ),
    )
    found = third_party.scan_images(
        out.write(), cache_dir=tmp_path / "cache", workers=1
    )
    built = third_party.release_notice(version="9.9.9", images_found=found, ui=None)
    names = {(e.component.kind, e.component.name) for e in built.entries}
    assert ("licence-directory", "indie-flower") in names
    # gdbm's licence copy stays with gdbm rather than becoming a component of its own.
    assert ("licence-directory", "gdbm") not in names
    font = entry(built.text(), "indie-flower")
    assert "SIL Open Font License, Version 1.1" in font
    assert "/usr/share/doc/idp/indie-flower/" in flat(font)
