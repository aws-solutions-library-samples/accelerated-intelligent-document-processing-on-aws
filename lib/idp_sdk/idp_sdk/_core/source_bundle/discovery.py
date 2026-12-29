# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Find, in a built OCI layout, every component whose source the bundle carries.

Every layer is read as tar data, never executed or imported, and its findings are
cached by the layer's digest. A file a later layer deletes is still in the
published lower layer, so every layer counts. The rules recognise components by
their content:

- **Python distributions** (``*.dist-info/METADATA``) whose declared licence names
  a copyleft or exception licence, offers a choice of licences (``OR``), or names
  none at all.
- **Libraries a wheel bundles** in its ``<package>.libs`` directory. They carry no
  metadata, so :data:`LIBRARY_RULES` names the project and licence of each kind; a
  library no rule names is unresolved. FFmpeg's version is read from libavutil, Qt's
  and zstd's from the file name, and FreeType's from its soname through FreeType's
  own release table.
- **Java archives**: every Maven coordinate a jar records (``pom.properties``, and
  ``META-INF/DEPENDENCIES`` of a shaded jar), the jar's class packages (checked
  later against the sources jars), and Saxon-HE and ECJ, whose versions are read
  from their classes. A jar with no Maven metadata is named by its file name.
- **A Java runtime** (a ``release`` file naming ``JAVA_VERSION``), with its build
  and vendor read from ``lib/server/libjvm.so``.
- **Debian packages** (``var/lib/dpkg/status``): the source package and version of
  every installed package, with the image's Debian codename.
- **Terraform providers** in a provider mirror (``registry.terraform.io/...``).

Each rule that recognises something but cannot read what it needs records a
problem, and the bundle refuses the component by name rather than leaving it out.
"""

from __future__ import annotations

import concurrent.futures
import gzip
import hashlib
import io
import json
import re
import tarfile
import time
import zipfile
from dataclasses import dataclass, field
from email.parser import HeaderParser
from pathlib import Path
from typing import Any, BinaryIO, Callable, Dict, List, Optional, Tuple

from .errors import SourceBundleError

#: Raised whenever a rule changes, so cached layer findings are read again.
RULES_VERSION = 8

#: A copyleft, weak-copyleft or exception licence in a declared licence string.
COPYLEFT = re.compile(
    r"\b(?:A?GPL|LGPL|MPL|EPL|CDDL|EUPL|OSL|CPL|SSPL|BUSL)(?:\b|-|v?\d)"
    r"|GNU (?:Affero |Lesser |Library )?(?:General )?Public License"
    r"|Mozilla Public License|Eclipse Public License|Classpath|exception",
    re.IGNORECASE,
)
#: A choice of licences.
CHOICE = re.compile(r"\bOR\b|\bdual\b", re.IGNORECASE)

#: ``(library file-name stem, project, SPDX licence, source rule or None)``. The
#: libraries a wheel bundles carry no licence metadata of their own, so this table
#: is how each is identified; a source rule is set where the licence asks for the
#: source or offers a copyleft choice. A stem no row matches is unresolved.
LIBRARY_RULES: List[Tuple[str, str, str, Optional[str]]] = [
    (r"libav(?:codec|format|util|filter|device)|libsw(?:scale|resample)|libpostproc",
     "FFmpeg", "LGPL-2.1-or-later", "ffmpeg"),
    (r"libQt\d[A-Za-z]+", "Qt", "LGPL-3.0-only", "qt"),
    (r"libfreetype", "FreeType", "FTL OR GPL-2.0-or-later", "freetype"),
    (r"libzstd", "Zstandard", "BSD-3-Clause OR GPL-2.0-only", "zstd"),
    (r"libgfortran|libgomp|libquadmath|libgcc_s|libstdc\+\+|libatomic",
     "GCC runtime libraries", "GPL-3.0-or-later WITH GCC-exception-3.1", "gcc"),
    (r"libopenblas[\w-]*|libscipy_openblas\w*", "OpenBLAS", "BSD-3-Clause", None),
    (r"libX11(?:-xcb)?|libXau|libXdmcp|libXext|libXrender", "X.Org libraries", "MIT", None),
    (r"libxcb(?:-[a-z]+)*", "libxcb and xcb-util", "MIT", None),
    (r"libxkbcommon(?:-x11)?", "libxkbcommon", "MIT", None),
    (r"libaom", "libaom", "BSD-2-Clause", None),
    (r"libdav1d", "dav1d", "BSD-2-Clause", None),
    (r"libvpx", "libvpx", "BSD-3-Clause", None),
    (r"libavif", "libavif", "BSD-2-Clause", None),
    (r"libsharpyuv|libwebp(?:demux|mux)?", "libwebp", "BSD-3-Clause", None),
    (r"libbrotli(?:common|dec|enc)", "Brotli", "MIT", None),
    (r"libharfbuzz", "HarfBuzz", "MIT", None),
    (r"libjpeg", "libjpeg-turbo", "IJG AND BSD-3-Clause AND Zlib", None),
    (r"liblcms2", "Little CMS", "MIT", None),
    (r"liblzma", "XZ Utils (liblzma)", "0BSD", None),
    (r"libopenjp2", "OpenJPEG", "BSD-2-Clause", None),
    (r"libpng16", "libpng", "libpng-2.0", None),
    (r"libtiff", "LibTIFF", "libtiff", None),
]  # fmt: skip

#: Jars with no Maven metadata whose name says what they are: ``(file name pattern,
#: Maven coordinate without version or None, licence, note)``. Any other such jar is
#: looked up on Maven Central by its ``<artifact>-<version>.jar`` name.
JAR_NAME_RULES: List[Tuple[str, Optional[str], str, str]] = [
    (r"(?:^|/)Log4jHotPatch\.jar$", None, "Apache-2.0",
     "Amazon Corretto's hot patch for Apache Log4j 2 (github.com/corretto/hotpatch-for-apache-log4j2); "
     "it embeds ASM (BSD-3-Clause), relocated under com/amazon/corretto/hotpatch/org/objectweb/asm"),
]  # fmt: skip

#: Packages a library relocates into another's namespace, with no Maven metadata:
#: ``(package prefix, project, licence)``.
RELOCATED_PACKAGES: List[Tuple[str, str, str]] = [
    ("com/fasterxml/jackson/core/internal/shaded/fdp/",
     "FastDoubleParser (relocated by jackson-core)", "MIT"),
]  # fmt: skip

#: A shared library in a tree no package manager owns: the Lambda runtimes'
#: ``/var/lang`` and ``/var/runtime``, ``/usr/local`` and ``/opt``. One that an rpm
#: built is identified by its ELF package note or by its bytes, and its SRPM ships.
COPIED_LIBRARY = re.compile(
    r"^(?:var/lang|var/runtime|usr/local|opt)/(?:[^/]+/)*lib[^/]*\.so(?:\.\d+)*$"
)
#: Libraries in those trees that are the language runtime itself, with its licence.
RUNTIME_LIBRARIES: List[Tuple[str, str, str]] = [
    (r"libpython3(?:\.\d+)?", "CPython", "PSF-2.0"),
    (
        r"libaws-lambda-jni\.linux-[a-z0-9_]+",
        "AWS Lambda Java runtime interface client (native)",
        "Apache-2.0",
    ),
]
RPMDB = ("var/lib/rpm/rpmdb.sqlite", "var/lib/rpm/rpmdb.sqlite-wal")
#: Executables and libraries outside the package-managed trees, read for the build
#: metadata Go and Rust binaries carry (``binaries``).
BINARY_CANDIDATE = re.compile(
    r"^(?:var/lang|var/runtime|var/task|usr/local|opt)/(?:[^/]+/)*(?:[^/.]+|[^/]+\.so(?:\.\d+)*)$"
)
#: Binaries named by path, with what they are: ``(path pattern, project, licence,
#: what is known of the code compiled in)``. ``None`` for the last means nothing is.
NAMED_BINARIES: List[Tuple[str, str, str, Optional[str]]] = [
    (r"(?:^|/)opt/idp-terraform/bin/terraform$", "Terraform", "BUSL-1.1",
     "its distribution is decided separately from this bundle"),
    (r"(?:^|/)opt/extensions/lambda-adapter$", "AWS Lambda Web Adapter", "Apache-2.0", None),
]  # fmt: skip
#: The pypdfium2 wheel's record of the PDFium build it bundles; PDFium compiles
#: FreeType in, at the revision its DEPS file pins.
PDFIUM_VERSION = re.compile(r"(?:^|/)pypdfium2_raw/version\.json$")
AL2023_KEY = "etc/pki/rpm-gpg/RPM-GPG-KEY-amazon-linux-2023"
PACKAGE_NOTE = re.compile(rb'\{\s*"type"\s*:\s*"(?:rpm|deb)"[^{}]{0,400}\}')

LIBS_DIR = re.compile(r"(?:^|/)(?P<owner>[^/]+)\.libs/(?P<file>[^/]+\.so[^/]*)$")
LIBAVUTIL = re.compile(r"(?:^|/)libavutil-[^/]*\.so")
SAXON_VERSION_CLASS = "net/sf/saxon/Version.class"
ECJ_MESSAGES = "org/eclipse/jdt/internal/compiler/batch/messages.properties"
JAVA_RELEASE = re.compile(r"(?:^|/)release$")
LIBJVM = re.compile(r"(?:^|/)lib/server/libjvm\.so$")
PROVIDER = re.compile(
    r"registry\.terraform\.io/(?P<namespace>[^/]+)/(?P<type>[^/]+)/"
    r"terraform-provider-[^/_]+_(?P<version>\d+\.\d+\.\d+)_[^/]*\.zip$"
)
DEPENDENCY_LINE = re.compile(
    r"\)\s+(?P<g>[\w.\-]+):(?P<a>[\w.\-]+):jar:(?P<v>[\w.\-]+)\s*$", re.MULTILINE
)
READ_LIMIT = 256 * 1024 * 1024
_VERSION = re.compile(r"^n?(\d+\.\d+(?:\.\d+)?)$")


@dataclass
class Component:
    """A redistributed component whose source the bundle carries."""

    kind: str
    name: str
    version: Optional[str]
    licence: str
    images: List[str] = field(default_factory=list)
    found_at: List[str] = field(default_factory=list)
    details: Dict[str, Any] = field(default_factory=dict)
    problem: Optional[str] = None

    @property
    def identity(self) -> Tuple[str, str, str]:
        return self.kind, self.name, self.version or ""

    def label(self) -> str:
        return f"{self.name} {self.version or '(version unknown)'} ({self.kind})"


@dataclass
class JarRecord:
    """A jar found in an image: its coordinates and class packages."""

    path: str
    images: List[str]
    own: Optional[str]
    coordinates: List[str]
    packages: List[str]


@dataclass
class Listed:
    """A component the rules identified that needs no source, kept for the notice."""

    name: str
    licence: str
    images: List[str] = field(default_factory=list)
    found_at: List[str] = field(default_factory=list)
    note: str = ""


@dataclass
class Discovery:
    components: List[Component]
    jars: List[JarRecord]
    listed: List[Listed]


def canonical_name(name: str) -> str:
    """PEP 503 normalisation of a distribution name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def declared_licence(metadata: str) -> str:
    """Every licence a ``METADATA`` file declares, joined; empty when it declares none."""
    msg = HeaderParser().parsestr(metadata)
    declared: List[str] = []
    if (msg.get("License-Expression") or "").strip():
        declared.append(msg["License-Expression"].strip())
    licence = (msg.get("License") or "").strip()
    if licence and licence.upper() not in ("UNKNOWN", "NONE"):
        # A multi-line field is often the licence text, whose first lines name it.
        declared.append(" ".join(licence.splitlines()[:3]))
    declared += [
        c.split("::")[-1].strip()
        for c in msg.get_all("Classifier") or []
        if c.startswith("License ::") and c.strip() != "License :: OSI Approved"
    ]
    return "; ".join(dict.fromkeys(declared))


def needs_source(licence: str) -> Optional[str]:
    """Why a declared licence puts a distribution in the bundle, or None."""
    if not licence:
        return "no licence declared"
    if COPYLEFT.search(licence):
        return "copyleft or exception licence"
    if CHOICE.search(licence):
        return "a choice of licences"
    return None


def licence_classifiers(metadata: str) -> List[str]:
    """The distinct licences a ``METADATA`` file's classifiers name."""
    msg = HeaderParser().parsestr(metadata)
    return sorted(
        {
            c.split("::")[-1].strip()
            for c in msg.get_all("Classifier") or []
            if c.startswith("License ::") and c.strip() != "License :: OSI Approved"
        }
    )


def ffmpeg_version(libavutil: bytes) -> Tuple[Optional[str], str]:
    """``(version, configure line)`` from libavutil's read-only strings.

    libavutil stores ``av_version_info()``, ``avutil_configuration()`` and
    ``avutil_license()`` next to each other; the version precedes the configure line.
    """
    at = libavutil.find(b"libavutil license:")
    if at < 0:
        return None, ""
    strings = [s for s in libavutil[max(0, at - 16384) : at].split(b"\0") if s]
    texts = [s.decode("utf-8", "replace") for s in strings[-2:]]
    last = _VERSION.match(texts[-1]) if texts else None
    if last:
        return last.group(1), ""
    first = _VERSION.match(texts[0]) if len(texts) == 2 else None
    if first and texts[1].startswith("--"):
        return first.group(1), texts[1]
    return None, ""


def class_utf8_constants(data: bytes) -> List[str]:
    """Every UTF-8 constant in a Java class file's constant pool."""
    if data[:4] != b"\xca\xfe\xba\xbe":
        return []
    count = int.from_bytes(data[8:10], "big")
    i, index, found = 10, 1, []
    fixed = {3: 4, 4: 4, 5: 8, 6: 8, 7: 2, 8: 2, 9: 4, 10: 4, 11: 4, 12: 4, 15: 3,
             16: 2, 17: 4, 18: 4, 19: 2, 20: 2}  # fmt: skip
    while index < count and i < len(data):
        tag = data[i]
        if tag == 1:
            length = int.from_bytes(data[i + 1 : i + 3], "big")
            found.append(data[i + 3 : i + 3 + length].decode("utf-8", "replace"))
            i += 3 + length
        elif tag in fixed:
            i += 1 + fixed[tag]
            if tag in (5, 6):
                index += 1
        else:
            break
        index += 1
    return found


def saxon_version(version_class: bytes) -> Optional[str]:
    """Saxon's product version; its language versions (3.0, 4.0) are below 9."""
    found = {
        s
        for s in class_utf8_constants(version_class)
        if re.fullmatch(r"\d+\.\d+(?:\.\d+){0,2}", s) and int(s.split(".")[0]) >= 9
    }
    return found.pop() if len(found) == 1 else None


def ecj_version(messages: bytes) -> Optional[str]:
    match = re.search(
        rb"^compiler\.version\s*=.*?(\d+\.\d+\.\d+)\s*$", messages, re.MULTILINE
    )
    return match.group(1).decode() if match else None


def jvm_build(libjvm: bytes) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """``(version, build, vendor)`` from libjvm's "VM (<v>+<b>...) for" string."""
    match = re.search(rb"VM \((\d+(?:\.\d+){0,3})\+(\d+)[^)]*\) for ", libjvm)
    vendor = next(
        (
            v.decode()
            for v in (b"Amazon.com Inc.", b"Eclipse Adoptium", b"Oracle Corporation")
            if v in libjvm
        ),
        None,
    )
    if not match:
        return None, None, vendor
    return match.group(1).decode(), match.group(2).decode(), vendor


def library_rule(file_name: str) -> Optional[Tuple[str, str, Optional[str]]]:
    """``(project, licence, source rule)`` of a bundled library's file name."""
    stem = re.sub(r"-[0-9a-f]{8}(?:[-.].*)?$|\.so.*$", "", file_name)
    for pattern, project, licence, rule in LIBRARY_RULES:
        if re.fullmatch(pattern, stem):
            return project, licence, rule
    return None


def _status_paragraphs(text: str) -> List[Dict[str, str]]:
    out = []
    for para in text.split("\n\n"):
        fields: Dict[str, str] = {}
        for line in para.splitlines():
            if line and not line[0].isspace() and ":" in line:
                key, value = line.split(":", 1)
                fields[key.strip()] = value.strip()
        if fields.get("Package"):
            out.append(fields)
    return out


def debian_source(fields: Dict[str, str]) -> Tuple[str, str]:
    """``(source package, source version)`` of a dpkg status paragraph."""
    source = fields.get("Source", "").strip()
    match = re.fullmatch(r"(\S+)\s+\((\S+)\)", source)
    if match:
        return match.group(1), match.group(2)
    return source or fields["Package"], fields.get("Version", "")


# --------------------------------------------------------------------------- #
# One layer
# --------------------------------------------------------------------------- #


def _open_layer(path: Path) -> BinaryIO:
    with open(path, "rb") as handle:
        magic = handle.read(4)
    if magic[:2] == b"\x1f\x8b":
        return gzip.open(path, "rb")  # type: ignore[return-value]
    if magic == b"\x28\xb5\x2f\xfd":
        raise SourceBundleError(
            f"layer {path.name} is zstd-compressed, which this step does not read"
        )
    return open(path, "rb")


def scan_layer(path: Path) -> List[Dict[str, Any]]:
    """The findings of one layer blob, as JSON-ready records."""
    findings: List[Dict[str, Any]] = []
    rpmdb: Dict[str, bytes] = {}
    releases: Dict[str, bytes] = {}
    jvms: Dict[str, bytes] = {}
    with _open_layer(path) as stream, tarfile.open(fileobj=stream, mode="r|") as tar:
        for member in tar:
            if not member.isfile():
                continue
            name = member.name.lstrip("./")
            base = name.rsplit("/", 1)[-1]
            parent = name.rsplit("/", 1)[0] if "/" in name else ""
            if base == "os-release" and name in (
                "etc/os-release",
                "usr/lib/os-release",
            ):
                want = "os"
            elif name in RPMDB:
                want = "rpmdb"
            elif name == AL2023_KEY:
                want = "key"
            elif LIBJVM.search(name):
                want = "jvm"
            elif (
                COPIED_LIBRARY.match(name)
                and "/site-packages/" not in name
                and ".libs/" not in name
            ):
                want = "copied"
            elif base == "METADATA" and parent.endswith(".dist-info"):
                want = "dist"
            elif LIBS_DIR.search(name):
                want = "lib"
            elif name.endswith((".jar", ".war")):
                want = "jar"
            elif JAVA_RELEASE.search(name) and member.size < 65536:
                want = "release"
            elif PDFIUM_VERSION.search(name):
                want = "pdfium"
            elif name == "var/lib/dpkg/status":
                want = "dpkg"
            elif PROVIDER.search(name):
                match = PROVIDER.search(name)
                assert match is not None
                provider_zip = tar.extractfile(member)
                if provider_zip is not None and member.size <= READ_LIMIT:
                    try:
                        with zipfile.ZipFile(
                            io.BytesIO(provider_zip.read())
                        ) as archive:
                            for inner in archive.namelist():
                                if "terraform-provider-" in inner:
                                    findings += _compiled_in(
                                        f"{name}!{inner}",
                                        archive.read(inner),
                                        provider=True,
                                    )
                    except zipfile.BadZipFile:
                        findings.append({"kind": "terraform-provider", "name": name, "version": None,
                                         "licence": "MPL-2.0", "path": name,
                                         "problem": f"{name} is not a readable zip"})  # fmt: skip
                findings.append({"kind": "terraform-provider",
                                 "name": f"{match['namespace']}/{match['type']}",
                                 "version": match["version"], "licence": "MPL-2.0",
                                 "path": name})  # fmt: skip
                continue
            elif (
                BINARY_CANDIDATE.match(name)
                and "/site-packages/" not in name
                and "/__pycache__/" not in name
            ):
                want = "binary"
            else:
                continue
            if member.size > READ_LIMIT:
                continue
            handle = tar.extractfile(member)
            if want == "binary":
                if handle is None or handle.read(4) != b"\x7fELF":
                    continue
                data = b"\x7fELF" + handle.read()
            else:
                data = handle.read() if handle else b""
            if data[:4] == b"\x7fELF":
                findings += _compiled_in(name, data)
            if want == "os":
                codename = re.search(rb"^VERSION_CODENAME=\"?([a-z]+)", data, re.M)
                distro = re.search(rb"^ID=\"?([a-z]+)", data, re.M)
                release = re.search(rb"Amazon Linux (2023\.\d+\.\d+)", data)
                findings.append({"kind": "os", "path": name,
                                 "id": distro.group(1).decode() if distro else None,
                                 "codename": codename.group(1).decode() if codename else None,
                                 "release": release.group(1).decode() if release else None})  # fmt: skip
            elif want == "rpmdb":
                rpmdb[name] = data
            elif want == "key":
                findings.append(
                    {"kind": "rpm-key", "text": data.decode("ascii", "replace")}
                )
            elif want == "copied":
                note = PACKAGE_NOTE.search(data)
                parsed = None
                if note:
                    try:
                        parsed = json.loads(note.group(0))
                    except ValueError:
                        parsed = None
                findings.append({"kind": "copied-library", "path": name,
                                 "sha256": hashlib.sha256(data).hexdigest(),
                                 "note": parsed})  # fmt: skip
            elif want == "dist":
                findings += _python(data, parent)
            elif want == "lib":
                findings.append(_library(name, data))
            elif want == "jar":
                findings += _scan_jar(data, name)
            elif want == "release":
                if re.search(rb'^JAVA_VERSION="', data, re.M):
                    releases[parent] = data
            elif want == "jvm":
                jvms[name[: -len("lib/server/libjvm.so")].rstrip("/")] = data
            elif want == "dpkg":
                findings += _dpkg(data.decode("utf-8", "replace"))
            elif want == "pdfium":
                findings.append(_pdfium(name, data))
    for root, release in releases.items():
        findings.append(_jdk(root, release, jvms.get(root)))
    if RPMDB[0] in rpmdb:
        findings.append(
            {
                "kind": "rpmdb",
                "files": rpm_file_digests(rpmdb[RPMDB[0]], rpmdb.get(RPMDB[1], b"")),
            }
        )
    return findings


def rpm_file_digests(database: bytes, wal: bytes) -> Dict[str, List[str]]:
    """``{sha256: [name, version-release, source rpm, licence]}`` of an rpm database."""
    from .rpmheader import read_database

    out: Dict[str, List[str]] = {}
    for header in read_database(database, wal):
        if header.get("digestalgo") not in (None, 8):
            continue
        meta = [header.get("name", ""), f"{header.get('version', '')}-{header.get('release', '')}",
                header.get("sourcerpm", ""), header.get("license", "")]  # fmt: skip
        for digest in header.get("filedigests") or []:
            if digest:
                out.setdefault(digest, meta)
    return out


def _python(data: bytes, parent: str) -> List[Dict[str, Any]]:
    text = data.decode("utf-8", "replace")
    licence = declared_licence(text)
    reason = needs_source(licence)
    if reason is None and len(licence_classifiers(text)) >= 2:
        reason = "a choice of licences"
    if reason is None:
        return []
    msg = HeaderParser().parsestr(text)
    return [{"kind": "python-distribution", "name": canonical_name(msg.get("Name") or ""),
             "version": (msg.get("Version") or "").strip(),
             "licence": licence or "none declared", "path": parent, "reason": reason}]  # fmt: skip


def _library(name: str, data: bytes) -> Dict[str, Any]:
    match = LIBS_DIR.search(name)
    assert match is not None
    owner, file_name = match["owner"], match["file"]
    record: Dict[str, Any] = {"kind": "wheel-bundled-library", "path": name,
                              "bundledIn": owner, "file": file_name, "version": None}  # fmt: skip
    rule = library_rule(file_name)
    if rule is None:
        record.update(name=file_name, licence="unknown",
                      problem=f"no licence rule names the bundled library {name}")  # fmt: skip
        return record
    project, licence, source = rule
    record.update(name=project, licence=licence, rule=source)
    soname = re.search(r"\.so\.(\d+(?:\.\d+)*)$", file_name)
    if source == "ffmpeg":
        record["name"] = "ffmpeg"
        if LIBAVUTIL.search(name):
            version, configuration = ffmpeg_version(data)
            record.update(version=version, configuration=configuration)
            if version is None:
                record["problem"] = f"no FFmpeg version string in {name}"
        else:
            record["needsVersionFrom"] = "libavutil"
    elif source == "qt":
        module = re.match(r"libQt(\d)([A-Za-z]+)", file_name)
        record["name"] = "qtbase"
        record["version"] = soname.group(1) if soname else None
        if module and module.group(2) not in QTBASE_MODULES:
            record["name"] = f"qt-{module.group(2).lower()}"
            record["problem"] = (
                f"Qt module {module.group(2)} ({name}) is not in qtbase, and no "
                "source rule maps it to its repository"
            )
        elif record["version"] is None:
            record["problem"] = f"cannot read the Qt version of {name}"
    elif source == "zstd":
        record["name"] = "zstd"
        record["version"] = soname.group(1) if soname else None
    elif source == "freetype":
        record["name"] = "freetype"
        record["soname"] = soname.group(1) if soname else None
        record["version"] = record["soname"]  # resolved through FreeType's table
    elif source == "gcc":
        record["name"] = "gcc-runtime"
        nodes = sorted(
            set(re.findall(rb"\b(?:GFORTRAN|GOMP|GCC|GLIBCXX)_[0-9][0-9.]*", data))
        )
        record["versionNodes"] = [n.decode() for n in nodes][-6:]
        record["problem"] = (
            f"{name} is a GCC runtime library, and the binary records no compiler "
            "version, so the GCC source it was built from cannot be identified "
            f"(highest symbol version nodes: {', '.join(record['versionNodes']) or 'none'})"
        )
    return record


QTBASE_MODULES = frozenset(
    "Core Gui Widgets Test XcbQpa Network Sql Xml DBus OpenGL PrintSupport "
    "Concurrent EglFSDeviceIntegration".split()
)


def _scan_jar(data: bytes, path: str) -> List[Dict[str, Any]]:
    try:
        jar = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return [
            {"kind": "jar", "path": path, "problem": f"{path} is not a readable jar"}
        ]
    names = jar.namelist()
    coordinates, own = [], None
    file_name = path.rsplit("/", 1)[-1]
    for name in names:
        if name.startswith("META-INF/maven/") and name.endswith("/pom.properties"):
            props = dict(
                line.split("=", 1)
                for line in jar.read(name).decode("utf-8", "replace").splitlines()
                if "=" in line and not line.startswith("#")
            )
            g, a, v = (
                props.get(k, "").strip() for k in ("groupId", "artifactId", "version")
            )
            if g and a and v:
                coordinates.append(f"{g}:{a}:{v}")
                if file_name.startswith(f"{a}-{v}"):
                    own = f"{g}:{a}:{v}"
    if "META-INF/DEPENDENCIES" in names:
        text = jar.read("META-INF/DEPENDENCIES").decode("utf-8", "replace")
        coordinates += [
            f"{m['g']}:{m['a']}:{m['v']}" for m in DEPENDENCY_LINE.finditer(text)
        ]
    packages = sorted(
        {
            re.sub(r"^META-INF/versions/\d+/", "", n).rsplit("/", 1)[0]
            for n in names
            if n.endswith(".class") and "/" in n and not n.endswith("module-info.class")
        }
    )
    out: List[Dict[str, Any]] = [
        {
            "kind": "jar",
            "path": path,
            "own": own,
            "file": file_name,
            "coordinates": sorted(set(coordinates)),
            "packages": packages,
        }  # fmt: skip
    ]
    if any(n.startswith("net/sf/saxon/") for n in names):
        version = (
            saxon_version(jar.read(SAXON_VERSION_CLASS))
            if SAXON_VERSION_CLASS in names
            else None
        )
        out[0]["coordinates"].append(
            f"net.sf.saxon:Saxon-HE:{version}" if version else "net.sf.saxon:Saxon-HE:?"
        )
    if any(n.startswith("org/eclipse/jdt/internal/compiler/") for n in names):
        version = ecj_version(jar.read(ECJ_MESSAGES)) if ECJ_MESSAGES in names else None
        out[0]["coordinates"].append(
            f"org.eclipse.jdt:ecj:{version}" if version else "org.eclipse.jdt:ecj:?"
        )
    out[0]["coordinates"] = sorted(set(out[0]["coordinates"]))
    return out


def _compiled_in(
    path: str, data: bytes, provider: bool = False
) -> List[Dict[str, Any]]:
    """The Go modules and Rust crates a binary records, or what a rule knows of it."""
    from .binaries import elf_sections, go_modules, rust_crates, rust_registry_paths

    sections = elf_sections(data)
    named = next(
        (
            (p, lic, note)
            for pat, p, lic, note in NAMED_BINARIES
            if re.search(pat, path)
        ),
        None,
    )
    if named and named[2]:
        return [
            {
                "kind": "listed",
                "name": named[0],
                "licence": named[1],
                "path": path,
                "note": named[2],
            }
        ]
    out: List[Dict[str, Any]] = []
    if named:
        out.append(
            {"kind": "listed", "name": named[0], "licence": named[1], "path": path}
        )
    if named and ".go.buildinfo" not in sections and ".dep-v0" not in sections:
        crates = rust_registry_paths(data)
        if not crates:
            return [{"kind": "compiled-binary", "name": named[0], "version": None, "licence": named[1],
                     "path": path, "problem": f"{path} ({named[0]}) records none of the code compiled into it"}]  # fmt: skip
        for crate in crates:
            out.append({"kind": "rust-crate", "name": crate["name"], "version": crate["version"],
                        "licence": "", "path": path, "from": "embedded source paths"})  # fmt: skip
        return out
    info = (
        go_modules(sections[".go.buildinfo"]) if ".go.buildinfo" in sections else None
    )
    if info:
        out.append(
            {
                "kind": "listed",
                "name": f"Go standard library {info['go']}",
                "licence": "BSD-3-Clause",
                "path": path,
            }
        )
        for dep in info["deps"]:
            out.append({"kind": "go-module", "name": dep["path"], "version": dep["version"], "licence": "",
                        "path": path, "goSum": dep["sum"]})  # fmt: skip
    if ".dep-v0" in sections:
        for crate in rust_crates(sections[".dep-v0"]):
            out.append({"kind": "rust-crate", "name": crate["name"], "version": crate["version"],
                        "licence": "", "path": path})  # fmt: skip
    return out


def _pdfium(path: str, data: bytes) -> Dict[str, Any]:
    try:
        version = json.loads(data)
    except ValueError:
        version = {}
    commit = str(version.get("hash", "")).lstrip("g")
    record: Dict[str, Any] = {"kind": "wheel-embedded-library", "name": "freetype-in-pdfium",
                              "version": commit or None, "licence": "FTL OR GPL-2.0-or-later",
                              "path": path, "pdfiumBuild": version.get("build")}  # fmt: skip
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        record["problem"] = (
            f"{path} names no PDFium commit, so the FreeType it compiles in cannot be found"
        )
    return record


def _jdk(root: str, release: bytes, jvm: Optional[bytes]) -> Dict[str, Any]:
    version = re.search(rb'^JAVA_VERSION="([^"]+)"', release, re.M)
    record: Dict[str, Any] = {
        "kind": "java-runtime",
        "name": "openjdk",
        "licence": "GPL-2.0-only WITH Classpath-exception-2.0",
        "path": root or "/",
        "version": version.group(1).decode() if version else None,
    }
    if jvm is None:
        record["problem"] = (
            f"no lib/server/libjvm.so beside {root}/release in the same layer"
        )
        return record
    runtime, build, vendor = jvm_build(jvm)
    record.update(runtimeVersion=runtime, build=build, vendor=vendor)
    if runtime is None or build is None:
        record["problem"] = f"no runtime version string in {root}/lib/server/libjvm.so"
    return record


def _dpkg(text: str) -> List[Dict[str, Any]]:
    out = []
    for fields in _status_paragraphs(text):
        if not fields.get("Status", "").endswith(" installed"):
            continue
        source, version = debian_source(fields)
        out.append({"kind": "debian-source-package", "name": source, "version": version,
                    "licence": "see debian/copyright in the source package",
                    "path": "var/lib/dpkg/status",
                    "binary": f"{fields['Package']}_{fields.get('Version', '')}_{fields.get('Architecture', '')}"})  # fmt: skip
    return out


# --------------------------------------------------------------------------- #
# The layout
# --------------------------------------------------------------------------- #


def layout_layers(layout_dir: Path) -> Dict[str, List[str]]:
    """``{image key: [layer hex, ...]}`` of the layout's ``images.json``."""
    blobs = Path(layout_dir) / "blobs" / "sha256"
    try:
        images = json.loads((Path(layout_dir) / "images.json").read_text())["images"]
        out: Dict[str, List[str]] = {}
        for image in images:
            manifest = json.loads(
                (blobs / image["digest"].split(":", 1)[1]).read_text()
            )
            out[image["key"]] = [
                d["digest"].split(":", 1)[1] for d in manifest["layers"]
            ]
    except (OSError, ValueError, KeyError) as error:
        raise SourceBundleError(
            f"cannot read the image layout {layout_dir}: {error}"
        ) from None
    return out


def discover(
    layout_dir: Path,
    cache_dir: Path,
    *,
    workers: int = 8,
    log: Callable[[str], None] = lambda _m: None,
) -> Discovery:
    """Every component of the layout's images whose source the bundle carries."""
    layers = layout_layers(layout_dir)
    blobs = Path(layout_dir) / "blobs" / "sha256"
    findings_dir = Path(cache_dir) / "layers"
    findings_dir.mkdir(parents=True, exist_ok=True)
    unique = sorted({h for hexes in layers.values() for h in hexes})

    def findings_of(hexd: str) -> List[Dict[str, Any]]:
        cached = findings_dir / f"{hexd}.json"
        if cached.is_file():
            data = json.loads(cached.read_text())
            if data.get("rules") == RULES_VERSION:
                return data["findings"]
        try:
            found = scan_layer(blobs / hexd)
        except (tarfile.TarError, OSError, EOFError) as error:
            raise SourceBundleError(
                f"layer {hexd} cannot be read as a tar archive: {error}"
            ) from None
        tmp = cached.with_suffix(".tmp")
        tmp.write_text(json.dumps({"rules": RULES_VERSION, "findings": found}))
        tmp.replace(cached)
        return found

    started = time.time()
    with concurrent.futures.ThreadPoolExecutor(max(1, workers)) as pool:
        per_layer = dict(zip(unique, pool.map(findings_of, unique)))
    log(f"  read {len(unique)} layers in {time.time() - started:.0f}s")
    return assemble(layers, per_layer)


def assemble(
    layers: Dict[str, List[str]], per_layer: Dict[str, List[Dict[str, Any]]]
) -> Discovery:
    components: Dict[Tuple[str, str, str], Component] = {}
    jars: Dict[str, JarRecord] = {}
    listed: Dict[Tuple[str, str], Listed] = {}

    def add(image: str, f: Dict[str, Any]) -> None:
        key = (f["kind"], f["name"], f.get("version") or "")
        comp = components.get(key)
        if comp is None:
            comp = components[key] = Component(
                kind=f["kind"], name=f["name"], version=f.get("version"),
                licence=f.get("licence", ""), problem=f.get("problem"),
            )  # fmt: skip
        elif f.get("problem") and not comp.problem:
            comp.problem = f["problem"]
        if image not in comp.images:
            comp.images.append(image)
        if f.get("path") and f["path"] not in comp.found_at:
            comp.found_at.append(f["path"])
        for detail in ("bundledIn", "configuration", "runtimeVersion", "build", "vendor", "soname",
                       "codename", "reason", "versionNodes", "release", "rpmKey", "goSum", "pdfiumBuild"):  # fmt: skip
            if f.get(detail) and detail not in comp.details:
                comp.details[detail] = f[detail]
        if f.get("binary"):
            comp.details.setdefault("binaries", [])
            if f["binary"] not in comp.details["binaries"]:
                comp.details["binaries"].append(f["binary"])

    for image, hexes in sorted(layers.items()):
        found = [f for h in hexes for f in per_layer[h]]
        codename = next(
            (f["codename"] for f in found if f["kind"] == "os" and f.get("codename")),
            None,
        )
        distro = next(
            (f["id"] for f in found if f["kind"] == "os" and f.get("id")), None
        )
        ffmpeg = {f["bundledIn"]: f["version"] for f in found
                  if f.get("name") == "ffmpeg" and f.get("version")}  # fmt: skip
        jdk_roots = [f["path"] for f in found if f["kind"] == "java-runtime"]
        al_release = next(
            (f["release"] for f in found if f["kind"] == "os" and f.get("release")),
            None,
        )
        rpm_key = next((f["text"] for f in found if f["kind"] == "rpm-key"), None)
        rpm_files: Dict[str, List[str]] = {}
        for f in found:
            if f["kind"] == "rpmdb":
                rpm_files.update(f["files"])
        for f in found:
            f = dict(f)
            kind = f["kind"]
            if kind in ("os", "rpmdb", "rpm-key"):
                continue
            if kind == "listed":
                entry = listed.setdefault(
                    (f["name"], f["licence"]),
                    Listed(f["name"], f["licence"], note=f.get("note", "")),
                )
                if image not in entry.images:
                    entry.images.append(image)
                if f["path"] not in entry.found_at:
                    entry.found_at.append(f["path"])
                continue
            if kind == "copied-library":
                _add_copied(
                    image, f, jdk_roots, rpm_files, al_release, rpm_key, listed, add
                )
                continue
            if kind == "jar":
                _add_jar(image, f, jdk_roots, jars, listed, add)
                continue
            if (
                kind == "wheel-bundled-library"
                and f.get("rule") is None
                and not f.get("problem")
            ):
                entry = listed.setdefault(
                    (f["name"], f["licence"]), Listed(f["name"], f["licence"])
                )
                if image not in entry.images:
                    entry.images.append(image)
                if f["path"] not in entry.found_at:
                    entry.found_at.append(f["path"])
                continue
            if f.get("needsVersionFrom") == "libavutil":
                f["version"] = ffmpeg.get(f["bundledIn"])
                if f["version"] is None:
                    f["problem"] = (
                        f"{f['path']} is FFmpeg, but its .libs directory has no readable libavutil"
                    )
            if kind == "debian-source-package":
                if distro != "debian" or not codename:
                    f["problem"] = (
                        f"{image} has a dpkg database but no Debian codename in os-release"
                    )
                f["codename"] = codename
            add(image, f)
    for comp in components.values():
        comp.images.sort()
        comp.found_at.sort()
        if "binaries" in comp.details:
            comp.details["binaries"].sort()
    for entry in listed.values():
        entry.images.sort()
        entry.found_at.sort()
    return Discovery(
        sorted(components.values(), key=lambda c: c.identity),
        sorted(jars.values(), key=lambda j: j.path),
        sorted(listed.values(), key=lambda e: (e.name, e.licence)),
    )


def _add_copied(
    image, f, jdk_roots, rpm_files, al_release, rpm_key, listed, add
) -> None:
    path = f["path"]
    if any(
        path.startswith(root.rstrip("/") + "/") for root in jdk_roots if root != "/"
    ):
        return  # part of the Java runtime, whose source is the JDK's
    file_name = path.rsplit("/", 1)[-1]
    note = f.get("note") or {}
    name = version = None
    licence = ""
    if note.get("type") == "rpm" and note.get("name") and note.get("version"):
        name, version = note["name"], note["version"]
    elif f["sha256"] in rpm_files:
        _binary, _evr, source_rpm, licence = rpm_files[f["sha256"]]
        match = re.fullmatch(r"(.+)-([^-]+-[^-]+)\.src\.rpm", source_rpm)
        if match:
            name, version = match.group(1), match.group(2)
    if name:
        add(image, {"kind": "amazon-linux-srpm", "name": name, "version": version,
                    "licence": licence, "path": path, "release": al_release, "rpmKey": rpm_key,
                    "problem": None if al_release and rpm_key else f"{path} is an Amazon Linux library in an image with no Amazon Linux release or signing key"})  # fmt: skip
        return
    for pattern, project, runtime_licence in RUNTIME_LIBRARIES:
        if re.fullmatch(pattern, re.sub(r"\.so.*$", "", file_name)):
            entry = listed.setdefault(
                (project, runtime_licence), Listed(project, runtime_licence)
            )
            if image not in entry.images:
                entry.images.append(image)
            if path not in entry.found_at:
                entry.found_at.append(path)
            return
    add(image, {"kind": "unidentified-library", "name": path, "version": None, "licence": "unknown",
                "path": path, "problem": f"{path} is a shared library outside the package manager that no rule identifies"})  # fmt: skip


def _add_jar(image, f, jdk_roots, jars, listed, add) -> None:
    path = f["path"]
    if f.get("problem"):
        add(image, {"kind": "maven-artifact", "name": path, "licence": "unknown", "path": path,
                    "problem": f["problem"]})  # fmt: skip
        return
    if any(
        path.startswith(root.rstrip("/") + "/") for root in jdk_roots if root != "/"
    ):
        return  # part of the Java runtime, whose source is the JDK's
    coordinates = list(f["coordinates"])
    if not coordinates:
        for pattern, coordinate, licence, note in JAR_NAME_RULES:
            if re.search(pattern, path):
                entry = listed.setdefault(
                    (note, licence), Listed(f["file"], licence, note=note)
                )
                if image not in entry.images:
                    entry.images.append(image)
                if path not in entry.found_at:
                    entry.found_at.append(path)
                if coordinate:
                    coordinates.append(coordinate)
                break
        else:
            add(image, {"kind": "maven-artifact", "name": f"file:{f['file']}", "version": None,
                        "licence": "", "path": path, "lookup": True})  # fmt: skip
            return
    for prefix, project, licence in RELOCATED_PACKAGES:
        if any((p + "/").startswith(prefix) for p in f["packages"]):
            entry = listed.setdefault(
                (project, licence),
                Listed(project, licence, note=f"classes under {prefix}"),
            )
            if image not in entry.images:
                entry.images.append(image)
            if path not in entry.found_at:
                entry.found_at.append(path)
    record = jars.get(path)
    if record is None:
        record = jars[path] = JarRecord(
            path, [], f.get("own"), coordinates, f["packages"]
        )
    if image not in record.images:
        record.images.append(image)
    for coordinate in coordinates:
        group_artifact, _, version = coordinate.rpartition(":")
        if coordinate == f.get("own"):
            continue  # the jar's own module: built from this repository
        problem = (
            None
            if version != "?"
            else f"cannot read the version of {group_artifact} in {path}"
        )
        add(image, {"kind": "maven-artifact", "name": group_artifact,
                    "version": None if version == "?" else version,
                    "licence": "", "path": path, "problem": problem})  # fmt: skip
