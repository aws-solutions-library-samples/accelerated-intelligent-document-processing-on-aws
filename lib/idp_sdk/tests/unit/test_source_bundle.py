# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The release source bundle (``idp_sdk/_core/source_bundle``).

What is pinned, and why each one matters:

* **Discovery comes from the layout.** Python distributions with a copyleft,
  exception or choice licence (or none), libraries a wheel bundles, Maven
  coordinates and class packages of a jar, a Java runtime, Debian packages,
  Terraform providers, and rpm-built libraries copied outside the package manager
  are found in a layout built here, with the versions read from the files
  themselves. Something a rule recognises but cannot complete is a named problem,
  never a silent gap.
* **Every source is checked.** Each upstream is faked, and a download that differs
  from the checksum the upstream publishes, a Debian index or source rpm whose
  signature is not by the pinned key, a tampered index or payload, a tag archive of
  the wrong tag, and a jar package no sources jar holds each fail, naming the
  component. The signatures are real RSA signatures over OpenPGP packets made here.
* **Caches and idempotency.** A second build makes no request and renders the same
  ``index.json``; a second upload puts nothing; ``only_new`` refuses to replace.
* **The switch.** On for every publish unless ``--source-bundle off``, through both
  the main publish and the SDK operation the extension publish calls.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import lzma
import struct
import tarfile
import zipfile
import zlib
from pathlib import Path
from typing import Dict

import boto3
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from moto import mock_aws

from idp_sdk._core import source_bundle as sb
from idp_sdk._core.publish import IDPPublisher
from idp_sdk._core.source_bundle import binaries, openpgp, rpmheader, upstreams
from idp_sdk._core.source_bundle import bundle as bundle_mod
from idp_sdk._core.source_bundle import discovery as disc

pytestmark = pytest.mark.unit

SITE = "usr/local/lib/python3.12/site-packages"
INDEX = "https://pypi.example/simple"
MAVEN = "https://maven.example/maven2"
DEBIAN = "https://deb.debian.org/debian"
SECURITY = "https://security.debian.org/debian-security"
AL_BASE_URL = "https://al.example/SRPMS"


# --------------------------------------------------------------------------- #
# OpenPGP and rpm, made here
# --------------------------------------------------------------------------- #


def _mpi(value: int) -> bytes:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return struct.pack(">H", value.bit_length()) + raw


def _packet(tag: int, body: bytes) -> bytes:
    if len(body) < 192:
        length = bytes([len(body)])
    elif len(body) < 8384:
        n = len(body) - 192
        length = bytes([(n >> 8) + 192, n & 0xFF])
    else:
        length = b"\xff" + struct.pack(">I", len(body))
    return bytes([0xC0 | tag]) + length + body


class Signer:
    """An RSA key as an OpenPGP v4 key, signing the way Debian and rpm do."""

    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        numbers = self.key.public_key().public_numbers()
        self.body = (
            b"\x04" + struct.pack(">I", 1700000000) + b"\x01"
            + _mpi(numbers.n) + _mpi(numbers.e)
        )  # fmt: skip
        prefix = b"\x99" + struct.pack(">H", len(self.body))
        self.fingerprint = hashlib.sha1(prefix + self.body).hexdigest().upper()  # nosec B324

    def armoured(self) -> str:
        data = base64.b64encode(_packet(6, self.body)).decode()
        return (
            "-----BEGIN PGP PUBLIC KEY BLOCK-----\n\n"
            f"{data}\n-----END PGP PUBLIC KEY BLOCK-----\n"
        )

    def signature(self, data: bytes, sigtype: int = 0) -> bytes:
        hashed = bytes([5, 2]) + struct.pack(">I", 1700000001)
        head = bytes([4, sigtype, 1, 8]) + struct.pack(">H", len(hashed)) + hashed
        trailer = head + b"\x04\xff" + struct.pack(">I", len(head))
        s = self.key.sign(data + trailer, padding.PKCS1v15(), hashes.SHA256())
        unhashed = bytes([9, 16]) + bytes.fromhex(self.fingerprint[-16:])
        left = hashlib.sha256(data + trailer).digest()[:2]
        body = (
            head + struct.pack(">H", len(unhashed)) + unhashed + left
            + _mpi(int.from_bytes(s, "big"))
        )  # fmt: skip
        return _packet(2, body)

    def clearsign(self, text: str) -> str:
        lines = text.split("\n")
        signed = "\r\n".join(line.rstrip(" \t") for line in lines).encode()
        sig = base64.b64encode(self.signature(signed, sigtype=1)).decode()
        escaped = "\n".join("- " + x if x.startswith("-") else x for x in lines)
        return (
            "-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA256\n\n"
            f"{escaped}\n-----BEGIN PGP SIGNATURE-----\n\n{sig}\n"
            "-----END PGP SIGNATURE-----\n"
        )


def _header(entries) -> bytes:
    """An rpm header from ``[(tag, type, value)]``."""
    index, data = b"", b""
    for tag, kind, value in entries:
        if kind == 4:
            while len(data) % 4:
                data += b"\0"
            offset, count = len(data), 1
            data += struct.pack(">I", value)
        elif kind == 7:
            offset, count = len(data), len(value)
            data += value
        elif kind == 8:
            offset, count = len(data), len(value)
            data += b"".join(v.encode() + b"\0" for v in value)
        else:
            offset, count = len(data), 1
            data += value.encode() + b"\0"
        index += struct.pack(">IIiI", tag, kind, offset, count)
    header = struct.pack(">II", len(entries), len(data)) + index + data
    return rpmheader.MAGIC + header


def source_rpm(signer: Signer, name: str, version: str, release: str) -> bytes:
    payload = f"{name} payload".encode()
    main = _header([
        (1000, 6, name), (1001, 6, version), (1002, 6, release),
        (1014, 6, "GPL-3.0-or-later"),
        (5092, 8, [hashlib.sha256(payload).hexdigest()]), (5093, 4, 8),
    ])  # fmt: skip
    signature = _header(
        [(268, 7, signer.signature(main)), (273, 6, hashlib.sha256(main).hexdigest())]
    )
    signature += b"\0" * ((8 - len(signature) % 8) % 8)
    return b"\xed\xab\xee\xdb" + b"\0" * 92 + signature + main + payload


# --------------------------------------------------------------------------- #
# A layout built here
# --------------------------------------------------------------------------- #


def elf(sections: Dict[str, bytes], extra: bytes = b"") -> bytes:
    """A little-endian ELF64 file holding ``sections`` (and ``extra`` bytes)."""
    names = b"\0" + b"".join(n.encode() + b"\0" for n in sections) + b".shstrtab\0"
    body, offsets = b"", []
    for data in [*sections.values(), names]:
        offsets.append(64 + len(body))
        body += data
    body += extra
    shoff = 64 + len(body)
    count = len(sections) + 2
    header = (
        b"\x7fELF\x02\x01\x01" + b"\0" * 9
        + struct.pack("<HHIQQQIHHHHHH", 3, 183, 1, 0, 0, shoff, 0, 64, 0, 0, 64, count, count - 1)
    )  # fmt: skip
    table = b"\0" * 64
    position = 1
    for (name, data), offset in zip([*sections.items(), (".shstrtab", names)], offsets):
        table += struct.pack(
            "<IIQQQQIIQQ", position, 1, 0, 0, offset, len(data), 0, 0, 1, 0
        )
        position += len(name) + 1
    return header + body + table


def go_buildinfo(deps) -> bytes:
    def string(text: str) -> bytes:
        raw = text.encode()
        assert len(raw) < 128
        return bytes([len(raw)]) + raw

    lines = "mod\tgithub.com/hashicorp/terraform-provider-time\t(devel)\t\n" + "".join(
        f"dep\t{path}\t{version}\t{h1}\n" for path, version, h1 in deps
    )
    modinfo = b"0" * 16 + lines.encode() + b"0" * 16
    header = binaries.GO_MAGIC + b"\x08\x02" + b"\0" * 16
    return (
        header
        + string("go1.26.8")
        + bytes([len(modinfo) & 0x7F | 0x80, len(modinfo) >> 7])
        + modinfo
    )


GO_ZIP = None  # set below, after zip_bytes


def class_file(*constants: str) -> bytes:
    pool = b"".join(
        b"\x01" + len(c.encode()).to_bytes(2, "big") + c.encode() for c in constants
    )
    pool += b"\x07\x00\x01"
    count = (len(constants) + 2).to_bytes(2, "big")
    return b"\xca\xfe\xba\xbe\x00\x00\x00\x41" + count + pool


def zip_bytes(files: Dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(
                zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0)), data
            )
    return buffer.getvalue()


def dmn_jar() -> bytes:
    return zip_bytes(
        {
            "META-INF/maven/com.example/dmn/pom.properties": b"groupId=com.example\nartifactId=dmn\nversion=1.0\n",
            "META-INF/maven/org.example/lib/pom.properties": b"groupId=org.example\nartifactId=lib\nversion=2.0\n",
            "META-INF/DEPENDENCIES": b"  - Other (https://x) org.example:other:jar:3.0\n    License: MIT\n",
            "com/example/dmn/Main.class": b"x",
            "org/example/lib/Lib.class": b"x",
            "org/example/other/Other.class": b"x",
            "net/sf/saxon/Version.class": class_file("3.0", "12.7", "Saxonica"),
            "org/eclipse/jdt/internal/compiler/batch/messages.properties": b"compiler.version = v1, 3.44.0\n",
            "org/eclipse/jdt/internal/compiler/batch/Main.class": b"x",
        }
    )  # fmt: skip


GO_ZIP = zip_bytes(
    {"github.com/hashicorp/go-plugin@v1.0.0/plugin.go": b"package plugin"}
)
GO_MIT = ("github.com/example/mit", "v1.0.0", "h1:" + "A" * 43 + "=")
GO_MPL = ("github.com/hashicorp/go-plugin", "v1.0.0", binaries.go_dirhash(GO_ZIP))
PROVIDER_ZIP = zip_bytes(
    {
        "terraform-provider-time_v0.14.2_x5": elf(
            {".go.buildinfo": go_buildinfo([GO_MPL, GO_MIT])}
        )
    }
)
AUDITABLE = zlib.compress(json.dumps({"packages": [
    {"name": "lgpl-crate", "version": "0.1.0", "source": "crates.io", "kind": "runtime"},
    {"name": "mit-crate", "version": "0.2.0", "source": "crates.io"},
    {"name": "tool", "version": "1.0.0", "source": "local"},
]}).encode())  # fmt: skip
ADAPTER = elf(
    {},
    extra=b"/home/runner/.cargo/registry/src/index.crates.io-1949cf8c6b5b557f/serde-1.0.0/src/lib.rs\0",
)
PDFIUM_COMMIT = "5f9b5daac01fad24c0d6604d120922ce10a7b910"
FREETYPE_REVISION = "bc3f61f410d19c9acd274f0068c292046fce0cb1"


def sources_jar(*packages: str) -> bytes:
    return zip_bytes({f"{p}/X.java": b"class X {}" for p in packages})


def libavutil(version: str = "9.0.2") -> bytes:
    return (
        b"\x7fELF\0\0" + version.encode()
        + b"\0--prefix=/x\0libavutil license: LGPL version 2.1 or later\0"
    )  # fmt: skip


def metadata(name: str, version: str, *lines: str) -> bytes:
    body = "".join(f"{x}\n" for x in lines)
    return f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\n{body}".encode()


def layer(files: Dict[str, bytes]) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return gzip.compress(raw.getvalue(), mtime=0)


def write_layout(root: Path, images: Dict[str, list]) -> Path:
    blobs = root / "blobs" / "sha256"
    blobs.mkdir(parents=True)
    records = []

    def put(data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        (blobs / digest).write_bytes(data)
        return f"sha256:{digest}"

    for key, layers in images.items():
        manifest = {
            "config": {"digest": put(b"{}")},
            "layers": [{"digest": put(b)} for b in layers],
        }
        records.append({"key": key, "digest": put(json.dumps(manifest).encode())})
    (root / "images.json").write_text(json.dumps({"images": records}))
    return root


SIGNER = Signer()
NOTE = json.dumps(
    {
        "type": "rpm",
        "name": "gdbm",
        "version": "1.19-2.amzn2023.0.2",
        "architecture": "aarch64",
    }
).encode()
AL_BASE = layer(
    {
        "etc/os-release": b'NAME="Amazon Linux"\nID="amzn"\nPRETTY_NAME="Amazon Linux 2023.12.20261109"\n',
        disc.AL2023_KEY: SIGNER.armoured().encode(),
        "var/lang/lib/libgdbm.so.6": b"\x7fELF\0" + NOTE + b"\0",
        "var/lang/lib/libpython3.12.so.1.0": b"\x7fELF\0",
    }
)  # fmt: skip
PYTHON_LAYER = layer(
    {
        f"{SITE}/certifi-1.0.dist-info/METADATA": metadata("certifi", "1.0", "License-Expression: MPL-2.0"),
        f"{SITE}/requests-2.0.dist-info/METADATA": metadata("requests", "2.0", "License-Expression: Apache-2.0"),
        f"{SITE}/dual-3.0.dist-info/METADATA": metadata("dual", "3.0", "License-Expression: Apache-2.0 OR BSD-3-Clause"),
        f"{SITE}/nolicence-4.0.dist-info/METADATA": metadata("nolicence", "4.0"),
    }
)  # fmt: skip
WHEEL_LAYER = layer(
    {
        f"{SITE}/opencv_python.libs/libavutil-9e56afea.so.61.1.102": libavutil(),
        f"{SITE}/opencv_python.libs/libavcodec-779f363b.so.63.1.102": b"\x7fELF",
        f"{SITE}/opencv_python.libs/libQt5Core-42cb0450.so.5.15.19": b"\x7fELF",
        f"{SITE}/pillow.libs/libzstd-79fd2b21.so.1.5.7": b"\x7fELF",
        f"{SITE}/pillow.libs/libfreetype-6d43b1fe.so.6.20.6": b"\x7fELF",
        f"{SITE}/pillow.libs/libpng16-e38053d6.so.16.59.0": b"\x7fELF",
        f"{SITE}/opencv_python.libs/libopenblasp-r0-e3ea6fd1.3.15.so": b"\x7fELF",
        f"{SITE}/pypdfium2_raw/version.json": json.dumps(
            {"build": 8216, "hash": f"g{PDFIUM_COMMIT}"}
        ).encode(),
    }
)
BINARY_LAYER = layer(
    {
        "opt/extensions/lambda-adapter": ADAPTER,
        "usr/local/bin/tool": elf({".dep-v0": AUDITABLE}),
    }
)
JAVA_LAYER = layer(
    {
        "var/lang/release": b'JAVA_VERSION="21.0.13.1"\n',
        "var/lang/lib/server/libjvm.so": b"Amazon.com Inc.\0OpenJDK 64-Bit Server VM (21.0.13.1+2-LTS) for linux",
        "var/lang/lib/jrt-fs.jar": zip_bytes({"jdk/internal/jrtfs/X.class": b"x"}),
        "var/task/lib/dmn-1.0.jar": dmn_jar(),
    }
)  # fmt: skip
DEBIAN_LAYER = layer(
    {
        "etc/os-release": b"ID=debian\nVERSION_CODENAME=bookworm\n",
        "var/lib/dpkg/status": (
            b"Package: libc6\nStatus: install ok installed\nArchitecture: arm64\n"
            b"Source: glibc\nVersion: 2.36-9\n\n"
            b"Package: libgcc-s1\nStatus: install ok installed\nArchitecture: arm64\n"
            b"Source: gcc-12 (12.2.0-14)\nVersion: 12.2.0-14+b1\n\n"
            b"Package: gone\nStatus: deinstall ok config-files\nVersion: 1\n"
        ),
        "opt/idp-terraform/providers/registry.terraform.io/hashicorp/time/"
        "terraform-provider-time_0.14.2_linux_arm64.zip": PROVIDER_ZIP,
    }
)


@pytest.fixture
def layout(tmp_path):
    return write_layout(
        tmp_path / "oci",
        {
            "fn-a": [AL_BASE, PYTHON_LAYER, BINARY_LAYER],
            "generator": [DEBIAN_LAYER, PYTHON_LAYER, WHEEL_LAYER],
            "dmn-engine": [AL_BASE, JAVA_LAYER],
        },
    )


def npm_tarball(name: str, licence) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        fields = {
            "name": name,
            **({"licenses": [{"type": licence}]} if licence else {}),
        }
        data = json.dumps(fields).encode()
        info = tarfile.TarInfo("package/package.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return raw.getvalue()


NPM = {
    ("dompurify", "3.5.0"): npm_tarball("dompurify", None),
    ("format", "0.2.2"): npm_tarball("format", "MIT"),
}


def sri(data: bytes) -> str:
    return "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()


def write_lockfile(ui: Path, format_tarball: bytes) -> Path:
    (ui / "vendor").mkdir(parents=True, exist_ok=True)
    vendored = npm_tarball("xlsx", "Apache-2.0")
    (ui / "vendor" / "xlsx-0.20.2.tgz").write_bytes(vendored)
    registry = "https://registry.npmjs.org"
    packages = {
        "": {"name": "ui"},
        "node_modules/dompurify": {
            "version": "3.5.0", "resolved": f"{registry}/dompurify/-/dompurify-3.5.0.tgz",
            "integrity": sri(NPM[("dompurify", "3.5.0")]), "license": "(MPL-2.0 OR Apache-2.0)"},
        "node_modules/format": {
            "version": "0.2.2", "resolved": f"{registry}/format/-/format-0.2.2.tgz",
            "integrity": sri(format_tarball)},
        "node_modules/xlsx": {
            "version": "0.20.2", "resolved": "file:vendor/xlsx-0.20.2.tgz",
            "integrity": sri(vendored), "license": "Apache-2.0"},
        "node_modules/vitest": {
            "version": "1.0.0", "dev": True, "resolved": f"{registry}/vitest/-/vitest-1.0.0.tgz"},
    }  # fmt: skip
    path = ui / "package-lock.json"
    path.write_text(json.dumps({"packages": packages}))
    return path


@pytest.fixture
def lockfile(tmp_path):
    return write_lockfile(tmp_path / "ui", NPM[("format", "0.2.2")])


# --------------------------------------------------------------------------- #
# Fake upstreams
# --------------------------------------------------------------------------- #


def tar_gz(root: str, files: Dict[str, bytes]) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        top = tarfile.TarInfo(root.rstrip("/"))
        top.type = tarfile.DIRTYPE
        tar.addfile(top)
        for name, data in files.items():
            info = tarfile.TarInfo(f"{root}{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return raw.getvalue()


SOURCES = {
    name: f"{name} source".encode()
    for name in ("certifi", "dual", "nolicence", "ffmpeg", "qt", "zstd", "freetype")
}
GLIBC = {"glibc_2.36-9.dsc": b"dsc", "glibc_2.36.orig.tar.xz": b"orig"}
GCC12 = {"gcc-12_12.2.0-14.dsc": b"dsc12", "gcc-12_12.2.0.orig.tar.gz": b"orig12"}
GDBM_SRPM = source_rpm(SIGNER, "gdbm", "1.19", "2.amzn2023.0.2")
GDBM_URL = "https://al.example/blobstore/abc/gdbm-1.19-2.amzn2023.0.2.src.rpm"
JAR_PACKAGES = {
    ("org.example", "lib", "2.0"): ("org/example/lib", "Apache License 2.0"),
    ("org.example", "other", "3.0"): ("org/example/other", ""),
    ("net.sf.saxon", "Saxon-HE", "12.7"): (
        "net/sf/saxon",
        "Mozilla Public License 2.0",
    ),
    ("org.eclipse.jdt", "ecj", "3.44.0"): (
        "org/eclipse/jdt/internal/compiler/batch",
        "EPL-2.0",
    ),
}


def sha(data: bytes, algorithm: str = "sha256") -> str:
    return hashlib.new(algorithm, data).hexdigest()


def sources_index(entries) -> bytes:
    paragraphs = []
    for package, version, directory, files in entries:
        lines = "\n".join(f" {sha(d)} {len(d)} {n}" for n, d in files.items())
        paragraphs.append(
            f"Package: {package}\nVersion: {version}\nDirectory: {directory}\n"
            f"Checksums-Sha256:\n{lines}\n"
        )
    return lzma.compress("\n".join(paragraphs).encode())


def in_release(sources_xz: bytes, signer: Signer = SIGNER) -> bytes:
    text = f"Origin: Debian\nSHA256:\n {sha(sources_xz)} {len(sources_xz)} main/source/Sources.xz"
    return signer.clearsign(text).encode()


def al_repository(srpm: bytes) -> Dict[str, bytes]:
    primary = gzip.compress(
        (
            '<metadata><package type="rpm"><name>gdbm</name><arch>src</arch>'
            '<version epoch="0" ver="1.19" rel="2.amzn2023.0.2"/>'
            f'<checksum type="sha256" pkgid="YES">{sha(srpm)}</checksum>'
            '<location href="../blobstore/abc/gdbm-1.19-2.amzn2023.0.2.src.rpm"/>'
            "</package></metadata>"
        ).encode()
    )
    repomd = (
        f'<repomd><data type="primary"><checksum type="sha256">{sha(primary)}</checksum>'
        '<location href="repodata/primary.xml.gz"/></data></repomd>'
    )
    return {
        upstreams.AL2023_MIRROR.format(
            release="2023.12.20261109"
        ): f"{AL_BASE_URL}/\n".encode(),
        f"{AL_BASE_URL}/repodata/repomd.xml": repomd.encode(),
        f"{AL_BASE_URL}/repodata/primary.xml.gz": primary,
        GDBM_URL: srpm,
    }


def upstream_files() -> Dict[str, bytes]:
    files: Dict[str, bytes] = {}
    for name, version in (("certifi", "1.0"), ("dual", "3.0"), ("nolicence", "4.0")):
        data = SOURCES[name]
        files[f"{INDEX}/{name}/"] = (
            f'<a href="https://files.example/{name}-{version}-py3-none-any.whl#sha256={"0" * 64}">'
            f"{name}-{version}-py3-none-any.whl</a>"
            f'<a href="../../files/{name}-{version}.tar.gz#sha256={sha(data)}">{name}-{version}.tar.gz</a>'
        ).encode()
        files[f"https://pypi.example/files/{name}-{version}.tar.gz"] = data
    parent = "<parent><groupId>org.example</groupId><artifactId>parent</artifactId><version>1</version></parent>"
    for (group, artifact, version), (package, licence) in JAR_PACKAGES.items():
        base = f"{MAVEN}/{group.replace('.', '/')}/{artifact}/{version}"
        data = sources_jar(package)
        files[f"{base}/{artifact}-{version}-sources.jar"] = data
        files[f"{base}/{artifact}-{version}-sources.jar.sha1"] = sha(
            data, "sha1"
        ).encode()
        licences = (
            f"<licenses><license><name>{licence}</name></license></licenses>"
            if licence
            else parent
        )
        files[f"{base}/{artifact}-{version}.pom"] = (
            f"<project>{licences}</project>".encode()
        )
    files[f"{MAVEN}/org/example/parent/1/parent-1.pom"] = (
        b"<project><licenses><license><name>MIT</name></license></licenses></project>"
    )
    files[f"{upstreams.FFMPEG_RELEASES}/ffmpeg-9.0.2.tar.xz"] = SOURCES["ffmpeg"]
    qt = f"{upstreams.QT_ARCHIVE}/5.15/5.15.19/submodules/qtbase-everywhere-opensource-src-5.15.19.tar.xz"
    files[qt], files[f"{qt}.sha256"] = (
        SOURCES["qt"],
        f"{sha(SOURCES['qt'])}  x".encode(),
    )
    zstd = f"{upstreams.ZSTD_RELEASES}/v1.5.7/zstd-1.5.7.tar.gz"
    files[zstd], files[f"{zstd}.sha256"] = (
        SOURCES["zstd"],
        f"{sha(SOURCES['zstd'])}  x".encode(),
    )
    files[upstreams.FREETYPE_VERSIONS] = (
        b"    release  libtool  so\n    2.14.3   26.6.20  6.20.6\n"
    )
    files[f"{upstreams.FREETYPE_RELEASES}/freetype-2.14.3.tar.xz"] = SOURCES["freetype"]
    corretto = (
        f"{upstreams.GITHUB}/corretto/corretto-21/archive/refs/tags/21.0.13.1.2.tar.gz"
    )
    files[f"{upstreams.GITHUB_RAW}/corretto/corretto-21/21.0.13.1.2/version.txt"] = (
        b"21.0.13.1.2\n"
    )
    files[corretto] = tar_gz(
        "corretto-21-21.0.13.1.2/", {"version.txt": b"21.0.13.1.2\n"}
    )
    provider = f"{upstreams.GITHUB}/hashicorp/terraform-provider-time/archive/refs/tags/v0.14.2.tar.gz"
    files[provider] = tar_gz(
        "terraform-provider-time-0.14.2/", {"main.go": b"package main"}
    )
    for (name, version), data in NPM.items():
        files[f"https://registry.npmjs.org/{name}/-/{name}-{version}.tgz"] = data
    main_index = sources_index([("glibc", "2.36-9", "pool/main/g/glibc", GLIBC)])
    security_index = sources_index(
        [("gcc-12", "12.2.0-14", "pool/updates/main/g/gcc-12", GCC12)]
    )
    files[f"{DEBIAN}/dists/bookworm/InRelease"] = in_release(main_index)
    files[f"{DEBIAN}/dists/bookworm/main/source/Sources.xz"] = main_index
    files[f"{SECURITY}/dists/bookworm-security/InRelease"] = in_release(security_index)
    files[f"{SECURITY}/dists/bookworm-security/main/source/Sources.xz"] = security_index
    for name, data in GLIBC.items():
        files[f"{DEBIAN}/pool/main/g/glibc/{name}"] = data
    for name, data in GCC12.items():
        files[f"{SECURITY}/pool/updates/main/g/gcc-12/{name}"] = data
    files[upstreams.DEBIAN_KEY_URL.format(name="test.asc")] = SIGNER.armoured().encode()
    files.update(al_repository(GDBM_SRPM))
    for (path, version, _h1), licences in ((GO_MPL, ["MPL-2.0"]), (GO_MIT, ["MIT"])):
        quoted = upstreams.urllib.parse.quote(path, safe="")
        files[upstreams.DEPS_DEV.format(path=quoted, version=version)] = json.dumps(
            {"licenses": licences}
        ).encode()
    files[f"{upstreams.GO_PROXY}/github.com/hashicorp/go-plugin/@v/v1.0.0.zip"] = GO_ZIP
    for name, version, licence in (("lgpl-crate", "0.1.0", "LGPL-3.0-only"), ("mit-crate", "0.2.0", "MIT"),
                                   ("serde", "1.0.0", "MIT OR Apache-2.0")):  # fmt: skip
        crate = f"{name} crate".encode()
        files[upstreams.CRATES_API.format(name=name, version=version)] = json.dumps(
            {"version": {"license": licence, "checksum": sha(crate)}}).encode()  # fmt: skip
        files[upstreams.CRATES_DOWNLOAD.format(name=name, version=version)] = crate
    files[upstreams.PDFIUM_DEPS.format(commit=PDFIUM_COMMIT)] = base64.b64encode(
        f"vars = {{\n  'freetype_revision': '{FREETYPE_REVISION}',\n}}\n".encode())  # fmt: skip
    files[upstreams.CHROMIUM_FREETYPE.format(revision=FREETYPE_REVISION)] = (
        b"freetype2 source"
    )
    return files


class FakeFetcher(upstreams.Fetcher):
    def __init__(self, files: Dict[str, bytes]):
        super().__init__()
        self.files = dict(files)
        self.requests: list = []

    def data(self, url: str) -> bytes:
        self.requests.append(url)
        if url not in self.files:
            raise upstreams.NotFound(url)
        return self.files[url]

    def download(self, url: str, out) -> None:
        out.write(self.data(url))


@pytest.fixture(autouse=True)
def pinned_test_keys(monkeypatch):
    monkeypatch.setitem(
        upstreams.DEBIAN_KEYS, "bookworm", (("test.asc",), (SIGNER.fingerprint,))
    )
    monkeypatch.setattr(upstreams, "AL2023_KEY_FINGERPRINTS", (SIGNER.fingerprint,))


def build(layout, cache, fetcher, lockfiles=()):
    return sb.build_bundle(
        layout, cache, ui_lockfiles=lockfiles, fetcher=fetcher,
        python_index_url=INDEX, maven_repository=MAVEN,
    )  # fmt: skip


def failure_with(bundle, text: str) -> str:
    hits = [f for f in bundle.failures if text in f]
    assert hits, bundle.failures
    return hits[0]


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #


class TestDiscovery:
    def test_every_component_is_found_with_the_version_its_files_state(
        self, layout, tmp_path
    ):
        found = sb.discover(layout, tmp_path / "cache")

        assert {c.identity for c in found.components} == {
            ("amazon-linux-srpm", "gdbm", "1.19-2.amzn2023.0.2"),
            ("debian-source-package", "gcc-12", "12.2.0-14"),
            ("debian-source-package", "glibc", "2.36-9"),
            ("java-runtime", "openjdk", "21.0.13.1"),
            ("maven-artifact", "net.sf.saxon:Saxon-HE", "12.7"),
            ("maven-artifact", "org.eclipse.jdt:ecj", "3.44.0"),
            ("maven-artifact", "org.example:lib", "2.0"),
            ("maven-artifact", "org.example:other", "3.0"),
            ("python-distribution", "certifi", "1.0"),
            ("python-distribution", "dual", "3.0"),
            ("python-distribution", "nolicence", "4.0"),
            ("terraform-provider", "hashicorp/time", "0.14.2"),
            ("wheel-bundled-library", "ffmpeg", "9.0.2"),
            ("wheel-bundled-library", "freetype", "6.20.6"),
            ("wheel-bundled-library", "qtbase", "5.15.19"),
            ("wheel-bundled-library", "zstd", "1.5.7"),
            ("wheel-embedded-library", "freetype-in-pdfium", PDFIUM_COMMIT),
            ("go-module", GO_MPL[0], GO_MPL[1]),
            ("go-module", GO_MIT[0], GO_MIT[1]),
            ("rust-crate", "lgpl-crate", "0.1.0"),
            ("rust-crate", "mit-crate", "0.2.0"),
            ("rust-crate", "serde", "1.0.0"),  # from the adapter's embedded paths
        }
        listed = {e.name for e in found.listed}
        assert {
            "libpng",
            "OpenBLAS",
            "CPython",
            "AWS Lambda Web Adapter",
            "Go standard library go1.26.8",
        } <= listed
        (jar,) = found.jars
        assert jar.own == "com.example:dmn:1.0"
        assert "org.example:other:3.0" in jar.coordinates  # from META-INF/DEPENDENCIES

    def test_layer_findings_are_cached_by_digest(self, layout, tmp_path, monkeypatch):
        sb.discover(layout, tmp_path / "cache")
        monkeypatch.setattr(disc, "scan_layer", lambda path: pytest.fail("read again"))
        assert sb.discover(layout, tmp_path / "cache").components

    @pytest.mark.parametrize(
        "files, expected",
        [
            ({f"{SITE}/x.libs/libavcodec-12345678.so.63": b"\x7fELF"}, "no readable libavutil"),
            ({f"{SITE}/x.libs/libQt5Svg-12345678.so.5.15.19": b"\x7fELF"}, "Qt module Svg"),
            ({f"{SITE}/x.libs/libmystery-12345678.so.1": b"\x7fELF"}, "no licence rule"),
            ({f"{SITE}/x.libs/libgfortran-12345678.so.5.0.0": b"GFORTRAN_8"}, "records no compiler version"),
            ({"var/lang/lib/libmystery.so": b"\x7fELF"}, "no rule identifies"),
            ({"var/lib/dpkg/status": b"Package: a\nStatus: install ok installed\nVersion: 1\n"}, "no Debian codename"),
        ],
    )  # fmt: skip
    def test_what_a_rule_cannot_complete_is_a_named_problem(
        self, tmp_path, files, expected
    ):
        layout = write_layout(tmp_path / "oci", {"img": [layer(files)]})
        found = sb.discover(layout, tmp_path / "cache").components
        problems = [c.problem for c in found if c.problem]
        assert any(expected in p for p in problems), problems

    @pytest.mark.parametrize(
        "lines, included",
        [
            (["License-Expression: MPL-2.0"], True),
            (["License-Expression: MIT OR GPL-3.0-or-later"], True),
            (["License-Expression: Apache-2.0 OR BSD-3-Clause"], True),
            (["License: GNU Lesser General Public License v3 (LGPLv3)"], True),
            (["Classifier: License :: OSI Approved :: Eclipse Public License 2.0 (EPL-2.0)"], True),
            (["Classifier: License :: OSI Approved :: MIT License",
              "Classifier: License :: OSI Approved :: Apache Software License"], True),
            ([], True),
            (["License-Expression: MIT", "Classifier: License :: OSI Approved :: MIT License"], False),
            (["License-Expression: Apache-2.0"], False),
            (["License: PSF-2.0"], False),
        ],
    )  # fmt: skip
    def test_which_python_distributions_need_their_source(self, lines, included):
        assert bool(disc._python(metadata("x", "1", *lines), "p")) is included

    def test_versions_are_read_from_the_files(self):
        assert disc.saxon_version(class_file("3.0", "4.0", "12.7")) == "12.7"
        assert disc.saxon_version(class_file("3.0")) is None
        assert disc.ffmpeg_version(libavutil("8.1"))[0] == "8.1"
        rule = disc.library_rule("libopenblasp-r0-e3ea6fd1.3.15.so")
        assert rule is not None and rule[0] == "OpenBLAS"


# --------------------------------------------------------------------------- #
# Building
# --------------------------------------------------------------------------- #


class TestBuild:
    def test_every_source_is_fetched_and_checked(self, layout, lockfile, tmp_path):
        bundle = build(
            layout,
            tmp_path / "cache",
            FakeFetcher(upstream_files()),
            [("web UI", lockfile)],
        )

        assert bundle.failures == []
        keys = {a.key for a in bundle.archives}
        assert {
            "amazon-linux/gdbm-1.19-2.amzn2023.0.2.src.rpm",
            "debian/glibc/glibc_2.36-9.dsc", "debian/glibc/glibc_2.36.orig.tar.xz",
            "debian/gcc-12/gcc-12_12.2.0-14.dsc",
            "corretto/corretto-21-21.0.13.1.2.tar.gz",
            "terraform/terraform-provider-time-0.14.2.tar.gz",
            "maven/Saxon-HE-12.7-sources.jar", "maven/other-3.0-sources.jar",
            "pypi/certifi-1.0.tar.gz", "pypi/nolicence-4.0.tar.gz",
            "freetype/freetype-2.14.3.tar.xz", "zstd/zstd-1.5.7.tar.gz",
            "npm/dompurify-3.5.0.tgz", "npm/format-0.2.2.tgz", "npm/xlsx-0.20.2.tgz",
            "go/github.com__hashicorp__go-plugin@v1.0.0.zip",
            "crates/lgpl-crate-0.1.0.crate", "crates/serde-1.0.0.crate",
            f"freetype/freetype2-{FREETYPE_REVISION}.tar.gz",
        } <= keys  # fmt: skip
        assert "crates/mit-crate-0.2.0.crate" not in keys  # MIT asks for no source
        assert not any("example/mit" in k for k in keys)
        assert not any("vitest" in k for k in keys)  # a dev dependency
        by_name = {c["component"]: c for c in json.loads(bundle.index)["components"]}
        assert by_name["org.example:other"]["licence"] == "MIT"  # from the parent POM
        assert by_name["format"]["licence"] == "MIT"  # from the tarball's package.json
        assert (
            by_name["gdbm"]["licence"] == "GPL-3.0-or-later"
        )  # from the signed header
        assert by_name["ffmpeg"]["source"][0]["upstreamChecksum"] is None
        assert (
            by_name["certifi"]["source"][0]["key"] == "source/pypi/certifi-1.0.tar.gz"
        )

    def test_a_second_build_makes_no_request_and_renders_the_same_index(
        self, layout, lockfile, tmp_path
    ):
        lockfiles = [("web UI", lockfile)]
        first = build(
            layout, tmp_path / "cache", FakeFetcher(upstream_files()), lockfiles
        )
        again = FakeFetcher(upstream_files())
        second = build(layout, tmp_path / "cache", again, lockfiles)

        assert again.requests == []
        assert second.index == first.index

    def test_a_go_module_zip_that_differs_from_the_binarys_hash_fails(
        self, layout, tmp_path
    ):
        files = upstream_files()
        files[f"{upstreams.GO_PROXY}/github.com/hashicorp/go-plugin/@v/v1.0.0.zip"] = (
            zip_bytes({"other.go": b"x"})
        )
        bundle = build(layout, tmp_path / "cache", FakeFetcher(files))
        assert "the binary records" in failure_with(
            bundle, "github.com/hashicorp/go-plugin v1.0.0"
        )

    def test_a_download_that_differs_from_the_published_checksum_fails(
        self, layout, tmp_path
    ):
        files = upstream_files()
        files[f"{MAVEN}/org/eclipse/jdt/ecj/3.44.0/ecj-3.44.0-sources.jar"] = b"other"
        bundle = build(layout, tmp_path / "cache", FakeFetcher(files))
        assert "sha1" in failure_with(bundle, "org.eclipse.jdt:ecj 3.44.0")

    def test_a_debian_index_signed_by_another_key_fails(self, layout, tmp_path):
        files = upstream_files()
        index = files[f"{DEBIAN}/dists/bookworm/main/source/Sources.xz"]
        files[f"{DEBIAN}/dists/bookworm/InRelease"] = in_release(index, Signer())
        bundle = build(layout, tmp_path / "cache", FakeFetcher(files))
        assert "does not verify" in failure_with(bundle, "glibc 2.36-9")

    def test_a_tampered_debian_index_fails(self, layout, tmp_path):
        files = upstream_files()
        key = f"{DEBIAN}/dists/bookworm/InRelease"
        files[key] = files[key].replace(b"Origin: Debian", b"Origin: Debiam")
        bundle = build(layout, tmp_path / "cache", FakeFetcher(files))
        assert "does not verify" in failure_with(bundle, "glibc 2.36-9")

    def test_a_source_rpm_signed_by_another_key_fails(self, layout, tmp_path):
        files = upstream_files()
        files.update(
            al_repository(source_rpm(Signer(), "gdbm", "1.19", "2.amzn2023.0.2"))
        )
        bundle = build(layout, tmp_path / "cache", FakeFetcher(files))
        assert "not a valid signature" in failure_with(bundle, "gdbm 1.19")

    def test_a_source_rpm_whose_payload_was_changed_is_refused(self, tmp_path):
        keys = openpgp.rsa_keys(SIGNER.armoured(), [SIGNER.fingerprint])
        good, bad = tmp_path / "good.rpm", tmp_path / "bad.rpm"
        good.write_bytes(GDBM_SRPM)
        bad.write_bytes(GDBM_SRPM[:-1] + b"X")
        assert rpmheader.verify_package(str(good), keys)["name"] == "gdbm"
        with pytest.raises(rpmheader.RpmError, match="payload"):
            rpmheader.verify_package(str(bad), keys)

    def test_a_corretto_archive_for_another_tag_fails(self, layout, tmp_path):
        files = upstream_files()
        url = f"{upstreams.GITHUB}/corretto/corretto-21/archive/refs/tags/21.0.13.1.2.tar.gz"
        files[url] = tar_gz(
            "corretto-21-21.0.13.1.1/", {"version.txt": b"21.0.13.1.1\n"}
        )
        bundle = build(layout, tmp_path / "cache", FakeFetcher(files))
        assert "version.txt" in failure_with(bundle, "openjdk")

    def test_a_jar_package_no_sources_jar_holds_fails(self, layout, tmp_path):
        files = upstream_files()
        base = f"{MAVEN}/org/example/other/3.0"
        files[f"{base}/other-3.0-sources.jar"] = sources_jar("org/example/elsewhere")
        files[f"{base}/other-3.0-sources.jar.sha1"] = sha(
            files[f"{base}/other-3.0-sources.jar"], "sha1"
        ).encode()
        bundle = build(layout, tmp_path / "cache", FakeFetcher(files))
        assert "org/example/other" in failure_with(
            bundle, "class packages are in no sources jar"
        )

    def test_every_missing_source_is_named(self, layout, tmp_path):
        files = upstream_files()
        del files[f"{INDEX}/certifi/"]
        del files[f"{upstreams.FFMPEG_RELEASES}/ffmpeg-9.0.2.tar.xz"]
        bundle = build(layout, tmp_path / "cache", FakeFetcher(files))
        failure_with(bundle, "certifi 1.0")
        failure_with(bundle, "ffmpeg 9.0.2")

    def test_an_npm_package_with_no_licence_anywhere_fails(self, tmp_path):
        unlicensed = npm_tarball("format", None)
        lockfile = write_lockfile(tmp_path / "ui", unlicensed)
        files = upstream_files()
        files["https://registry.npmjs.org/format/-/format-0.2.2.tgz"] = unlicensed
        bundle = build(
            None, tmp_path / "cache", FakeFetcher(files), [("web UI", lockfile)]
        )
        assert "no licence is declared" in failure_with(bundle, "format 0.2.2")

    def test_the_fetcher_refuses_a_url_that_is_not_http(self, tmp_path):
        with pytest.raises(sb.SourceBundleError, match="not an http"):
            upstreams.Fetcher().text(f"file://{tmp_path}/secret")


# --------------------------------------------------------------------------- #
# Upload
# --------------------------------------------------------------------------- #

BUCKET = "artifacts-us-west-2"
PREFIX_AND_VERSION = "idp/0.7.1"


@pytest.fixture
def s3(aws_credentials):
    with mock_aws():
        client = boto3.client("s3", region_name="us-west-2")
        client.create_bucket(
            Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "us-west-2"}
        )
        yield client


@pytest.fixture
def complete(layout, lockfile, tmp_path):
    bundle = build(
        layout,
        tmp_path / "cache",
        FakeFetcher(upstream_files()),
        [("web UI", lockfile)],
    )
    assert bundle.failures == []
    return bundle


class TestUpload:
    def test_the_first_upload_puts_everything_and_the_second_nothing(
        self, complete, s3
    ):
        first = sb.upload_bundle(s3, BUCKET, PREFIX_AND_VERSION, complete)
        second = sb.upload_bundle(s3, BUCKET, PREFIX_AND_VERSION, complete)

        assert first.files_uploaded == first.files_total > 0 and first.index_uploaded
        assert (second.files_uploaded, second.index_uploaded) == (0, False)
        key = "idp/0.7.1/source/maven/Saxon-HE-12.7-sources.jar"
        assert s3.get_object(Bucket=BUCKET, Key=key)["Body"].read() == sources_jar(
            "net/sf/saxon"
        )

    def test_other_bytes_under_a_key_are_replaced_unless_only_new(self, complete, s3):
        sb.upload_bundle(s3, BUCKET, PREFIX_AND_VERSION, complete)
        key = "idp/0.7.1/source/ffmpeg/ffmpeg-9.0.2.tar.xz"
        s3.put_object(Bucket=BUCKET, Key=key, Body=b"x" * len(SOURCES["ffmpeg"]))

        with pytest.raises(sb.SourceBundleError, match="not overwritten"):
            sb.upload_bundle(s3, BUCKET, PREFIX_AND_VERSION, complete, only_new=True)
        again = sb.upload_bundle(s3, BUCKET, PREFIX_AND_VERSION, complete)

        assert again.uploaded_keys == [key]

    def test_an_incomplete_bundle_uploads_nothing(self, layout, tmp_path, s3):
        files = upstream_files()
        del files[f"{INDEX}/certifi/"]
        bundle = build(layout, tmp_path / "cache", FakeFetcher(files))
        with pytest.raises(sb.SourceBundleError, match="certifi"):
            sb.upload_bundle(s3, BUCKET, PREFIX_AND_VERSION, bundle)
        assert "Contents" not in s3.list_objects_v2(Bucket=BUCKET)


# --------------------------------------------------------------------------- #
# The switch, the publisher and the SDK operation
# --------------------------------------------------------------------------- #


class TestSwitch:
    @pytest.mark.parametrize(
        "mode, expected", [(None, True), ("on", True), ("off", False)]
    )
    def test_on_unless_turned_off(self, mode, expected):
        assert sb.bundle_enabled(mode) is expected

    def test_the_flag_is_parsed(self):
        publisher = IDPPublisher()
        publisher.check_parameters(["b", "p", "us-west-2", "--source-bundle", "off"])
        assert publisher.source_bundle_mode == "off"

    def test_a_bad_flag_value_stops_the_publish(self):
        with pytest.raises(SystemExit):
            IDPPublisher().check_parameters(
                ["b", "p", "us-west-2", "--source-bundle", "maybe"]
            )

    def test_off_builds_nothing(self, monkeypatch):
        monkeypatch.setattr(
            sb, "publish_for_layout", lambda *a, **k: pytest.fail("built")
        )
        publisher = IDPPublisher()
        publisher.source_bundle_mode = "off"
        assert publisher.publish_source_bundle() is None

    def test_a_missing_source_fails_the_publish_naming_it(self, monkeypatch, tmp_path):
        def refuse(*_a, **_k):
            raise sb.SourceBundleError("certifi 1.0 (python-distribution): no sdist")

        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sb, "publish_for_layout", refuse)
        monkeypatch.setattr(IDPPublisher, "_bundled_feature_dirs", lambda self: [])
        with pytest.raises(Exception, match="source bundle failed: certifi 1.0"):
            IDPPublisher().publish_source_bundle()

    def test_the_publisher_bundles_every_ui_it_publishes(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        for lockfile in ("src/ui", "feature-platform/x/feature-ui"):
            (tmp_path / lockfile).mkdir(parents=True)
            (tmp_path / lockfile / "package-lock.json").write_text("{}")
        monkeypatch.setattr(
            IDPPublisher, "_bundled_feature_dirs",
            lambda self: ["feature-platform/x", "feature-platform/y"],
        )  # fmt: skip
        publisher = IDPPublisher()
        labels = [label for label, _ in publisher.source_bundle_lockfiles()]
        assert labels == ["web UI", "x extension UI"]
        publisher.extensions_left_out = [
            "x"
        ]  # its images were left out of this publish
        assert [label for label, _ in publisher.source_bundle_lockfiles()] == ["web UI"]

    def test_the_sdk_operation_publishes_a_bundle(
        self, layout, lockfile, tmp_path, s3, monkeypatch
    ):
        """What ``idp-feature-cli publish`` calls for each extension."""
        from idp_sdk import IDPClient, SourceBundleResult

        files = upstream_files()
        monkeypatch.setattr(bundle_mod, "Fetcher", lambda: FakeFetcher(files))
        monkeypatch.setenv("UV_INDEX_URL", INDEX)
        monkeypatch.setenv("MAVEN_MIRROR_URL", MAVEN)
        result = IDPClient(region="us-west-2").publish.source_bundle(
            s3, BUCKET, "extensions/x/1.0.0", cache_dir=str(tmp_path / "cache"),
            layout_dir=str(layout), ui_lockfiles=[("extension UI", str(lockfile))],
        )  # fmt: skip

        assert isinstance(result, SourceBundleResult)
        assert result.index_key == "extensions/x/1.0.0/source/index.json"
        index = json.loads(
            s3.get_object(Bucket=BUCKET, Key=result.index_key)["Body"].read()
        )
        assert {"certifi", "dompurify", "gdbm"} <= {
            c["component"] for c in index["components"]
        }

    def test_the_sdk_passes_the_choice_to_the_publisher(
        self, monkeypatch, tmp_path, aws_credentials
    ):
        from idp_sdk import IDPClient

        seen = {}

        class Recording:
            def __init__(self, verbose=False):
                self.headless = self.govcloud = None

            def run(self, args):
                seen["args"] = args

        monkeypatch.setattr("idp_sdk._core.publish.IDPPublisher", Recording)
        (tmp_path / ".aws-sam").mkdir()
        (tmp_path / ".aws-sam" / "idp-main.yaml").write_text("Resources: {}\n")
        (tmp_path / "VERSION").write_text("0.7.1\n")
        IDPClient(region="us-west-2").publish.build(
            source_dir=str(tmp_path), bucket="b", source_bundle=False
        )
        args = seen["args"]
        assert args[args.index("--source-bundle") + 1] == "off"


@pytest.mark.parametrize(
    "name, expected",
    [
        (
            "aws-lambda-java-serialization-1.1.5.jar",
            ("aws-lambda-java-serialization", "1.1.5"),
        ),
        (
            "runtime-interface-client-2.12.2-linux-aarch_64.jar",
            ("runtime-interface-client", "2.12.2"),
        ),
        ("Log4jHotPatch.jar", None),
        ("a-" * 5000 + "b.jar", None),
    ],
)
def test_a_jar_name_is_split_into_artifact_and_version(name, expected):
    assert upstreams.jar_name_coordinates(name) == expected


def test_crates_are_read_from_embedded_registry_paths_in_linear_time():
    data = (
        b"x/index.crates.io-1949cf8c6b5b557f/hyper-util-0.1.10/src/lib.rs\0"
        b"x/index.crates.io-1949cf8c6b5b557f/lambda_runtime-0.13.0/src/lib.rs\0"
        + b"index.crates.io-1949cf8c6b5b557f/"
        + b"a-" * 100000
    )
    assert binaries.rust_registry_paths(data) == [
        {"name": "hyper-util", "version": "0.1.10"},
        {"name": "lambda_runtime", "version": "0.13.0"},
    ]


def test_the_sdk_reports_what_the_publisher_uploaded(
    monkeypatch, tmp_path, aws_credentials
):
    from idp_sdk import IDPClient

    class Uploading:
        def __init__(self, verbose=False):
            self.headless = self.govcloud = None

        def run(self, args):
            self.source_bundle_upload = sb.BundleUploadResult(
                prefix="p/0.7.1/source", index_key="p/0.7.1/source/index.json",
                components=2, counts={"npm-package": 2}, files_total=2,
                files_uploaded=1, bytes_total=10, bytes_uploaded=5, index_uploaded=True,
            )  # fmt: skip

    monkeypatch.setattr("idp_sdk._core.publish.IDPPublisher", Uploading)
    (tmp_path / ".aws-sam").mkdir()
    (tmp_path / ".aws-sam" / "idp-main.yaml").write_text("Resources: {}\n")
    (tmp_path / "VERSION").write_text("0.7.1\n")
    result = IDPClient(region="us-west-2").publish.build(
        source_dir=str(tmp_path), bucket="b"
    )

    assert result.source_bundle is not None
    assert (result.source_bundle.index_key, result.source_bundle.counts) == (
        "p/0.7.1/source/index.json",
        {"npm-package": 2},
    )
    assert (
        result.source_bundle.bytes_uploaded,
        result.source_bundle.index_uploaded,
    ) == (5, True)


def test_the_sdk_operation_names_what_it_could_not_find(
    tmp_path, monkeypatch, aws_credentials
):
    from idp_sdk import IDPClient
    from idp_sdk.exceptions import IDPStackError

    def refuse(*_a, **_k):
        raise sb.SourceBundleError("certifi 1.0 (python-distribution): no sdist")

    monkeypatch.setattr(sb, "publish_for_layout", refuse)
    with pytest.raises(IDPStackError, match="source bundle failed: certifi 1.0"):
        IDPClient(region="us-west-2").publish.source_bundle(
            None, "b", "extensions/x/1.0.0", cache_dir=str(tmp_path / "cache")
        )
