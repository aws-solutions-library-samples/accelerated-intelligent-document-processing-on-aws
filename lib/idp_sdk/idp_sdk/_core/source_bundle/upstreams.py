# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Where each component's source comes from, and how its download is checked.

Every resolver returns a :class:`Source`: the files to fetch, each with the
strongest checksum its upstream publishes, or ``None`` where the upstream
publishes none (FFmpeg, FreeType and GitHub tag archives). A resolver raises
:class:`SourceBundleError` naming the component when the source cannot be found.

Debian source packages are found through the suite's signed ``InRelease``, verified
with :mod:`openpgp` against :data:`DEBIAN_KEYS`, whose ``Sources.xz`` (checked by
the SHA-256 ``InRelease`` gives) lists each source package's files and their
SHA-256. A version no longer in the current suites is looked up on
snapshot.debian.org at the time it first appeared, through that snapshot's signed
``InRelease`` the same way.
"""

from __future__ import annotations

import base64
import json
import lzma
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from typing import Any, BinaryIO, Dict, List, Optional, Tuple

from .binaries import go_escape
from .discovery import Component, canonical_name
from .errors import SourceBundleError
from .openpgp import SignatureError, clearsigned_text, rsa_keys

USER_AGENT = "idp-sdk-source-bundle"
DEFAULT_PYTHON_INDEX = "https://pypi.org/simple"
DEFAULT_MAVEN_REPOSITORY = "https://repo1.maven.org/maven2"
MAVEN_SEARCH = "https://search.maven.org/solrsearch/select"
NPM_REGISTRY = "https://registry.npmjs.org/"
FFMPEG_RELEASES = "https://ffmpeg.org/releases"
QT_ARCHIVE = "https://download.qt.io/archive/qt"
FREETYPE_RELEASES = "https://download.savannah.gnu.org/releases/freetype"
FREETYPE_VERSIONS = (
    "https://gitlab.freedesktop.org/freetype/freetype/-/raw/master/docs/VERSIONS.TXT"
)
ZSTD_RELEASES = "https://github.com/facebook/zstd/releases/download"
GITHUB = "https://github.com"
GITHUB_RAW = "https://raw.githubusercontent.com"
DEBIAN_ARCHIVE = "https://deb.debian.org/debian"
DEBIAN_SECURITY = "https://security.debian.org/debian-security"
DEBIAN_SNAPSHOT = "https://snapshot.debian.org"
DEBIAN_KEY_URL = "https://ftp-master.debian.org/keys/{name}"

#: Per Debian codename, the archive key files and the fingerprints (primary keys
#: and their signing subkeys) whose signature makes an ``InRelease`` trusted. A
#: key file is fetched from ftp-master.debian.org, and only a key whose computed
#: fingerprint is listed here is used.
DEBIAN_KEYS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "bookworm": (
        ("archive-key-12.asc", "archive-key-12-security.asc"),
        (
            "B8B80B5B623EAB6AD8775C45B7C5D7D6350947F8",
            "4CB50190207B4758A3F73A796ED0E7B82643E131",
            "05AB90340C0C5E797F44A8C8254CF3B5AEC0A8F0",
            "B0CAB9266E8C3929798B3EEEBDE6D2B9216EC7A8",
        ),
    ),
}


class NotFound(Exception):
    """The upstream answered 404 or 410."""


class Fetcher:
    """HTTP access to the upstreams; tests replace it with a fake."""

    def __init__(self, timeout: int = 300, attempts: int = 4):
        self.timeout = timeout
        self.attempts = attempts

    def _open(self, url: str) -> Any:
        # A link on an index page names the download, so a scheme urllib would
        # also open (file:, ftp:) is refused rather than followed.
        if urllib.parse.urlsplit(url).scheme not in ("https", "http"):
            raise SourceBundleError(f"refusing to fetch {url}: not an http(s) URL")
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        for attempt in range(1, self.attempts + 1):
            try:
                return urllib.request.urlopen(request, timeout=self.timeout)  # nosec B310 - scheme checked above
            except urllib.error.HTTPError as error:
                if error.code in (404, 410):
                    raise NotFound(url) from None
                if (error.code < 500 and error.code != 429) or attempt == self.attempts:
                    raise SourceBundleError(
                        f"{url} answered HTTP {error.code}"
                    ) from None
            except (urllib.error.URLError, OSError) as error:
                if attempt == self.attempts:
                    raise SourceBundleError(f"cannot reach {url}: {error}") from None
            time.sleep(2 * attempt)
        raise SourceBundleError(f"cannot fetch {url}")

    def data(self, url: str) -> bytes:
        with self._open(url) as response:
            return response.read()

    def text(self, url: str) -> str:
        return self.data(url).decode("utf-8", "replace")

    def download(self, url: str, out: BinaryIO) -> None:
        with self._open(url) as response:
            while chunk := response.read(1 << 20):
                out.write(chunk)


@dataclass
class SourceFile:
    url: str
    filename: str
    checksum: Optional[Tuple[str, str]] = (
        None  # (algorithm, hex) the upstream publishes
    )

    def to_json(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Source:
    """The files of a component's source, under ``source/<directory>/``."""

    directory: str
    files: List[SourceFile]
    #: A check of the downloaded archive: ``("version-txt", tag)`` or
    #: ``("tar-root", prefix)``.
    verify: Optional[Tuple[str, str]] = None
    licence: Optional[str] = None  # found while resolving (a Maven POM's)
    upstream_page: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> Dict[str, Any]:
        return {
            "directory": self.directory,
            "files": [f.to_json() for f in self.files],
            "verify": list(self.verify) if self.verify else None,
            "licence": self.licence,
            "upstream_page": self.upstream_page,
            "details": self.details,
        }

    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> Source:
        files = [
            SourceFile(
                f["url"],
                f["filename"],
                tuple(f["checksum"]) if f.get("checksum") else None,
            )  # type: ignore[arg-type]
            for f in data["files"]
        ]
        verify = tuple(data["verify"]) if data.get("verify") else None
        return cls(data["directory"], files, verify, data.get("licence"),  # type: ignore[arg-type]
                   data.get("upstream_page"), data.get("details") or {})  # fmt: skip


# --------------------------------------------------------------------------- #
# Python, Maven, npm
# --------------------------------------------------------------------------- #


class _Anchors(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: List[Tuple[str, str]] = []
        self._href: Optional[str] = None

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag == "a":
            self._href = dict(attrs).get("href")

    def handle_data(self, data: str) -> None:
        if self._href is not None and data.strip():
            self.links.append((self._href, data.strip()))
            self._href = None


SDIST_SUFFIXES = (".tar.gz", ".zip", ".tar.bz2")


def python_sdist(comp: Component, fetcher: Fetcher, index_url: str) -> Source:
    page_url = f"{index_url.rstrip('/')}/{comp.name}/"
    try:
        page = fetcher.text(page_url)
    except NotFound:
        raise SourceBundleError(
            f"{comp.label()}: the package index has no page {page_url}"
        ) from None
    parser = _Anchors()
    parser.feed(page)
    for href, text in parser.links:
        filename = text.rsplit("/", 1)[-1]
        suffix = next((s for s in SDIST_SUFFIXES if filename.endswith(s)), None)
        if suffix is None:
            continue
        name, _, version = filename[: -len(suffix)].rpartition("-")
        if canonical_name(name) == comp.name and version == comp.version:
            url, _, fragment = urllib.parse.urljoin(page_url, href).partition("#")
            match = re.match(r"sha256=([0-9a-f]{64})", fragment)
            if not match:
                raise SourceBundleError(
                    f"{comp.label()}: the index lists {filename} without a sha256"
                )
            return Source(
                "pypi", [SourceFile(url, filename, ("sha256", match.group(1)))]
            )
    raise SourceBundleError(
        f"{comp.label()}: the package index has no sdist for {comp.version} ({page_url})"
    )


def _maven_checksum(fetcher: Fetcher, url: str) -> Optional[Tuple[str, str]]:
    for algorithm in ("sha512", "sha256", "sha1"):
        try:
            words = fetcher.text(f"{url}.{algorithm}").split()
        except NotFound:
            continue
        if words and re.fullmatch(r"[0-9a-fA-F]{40,128}", words[0]):
            return algorithm, words[0].lower()
    return None


def _maven_path(repository: str, group: str, artifact: str, version: str) -> str:
    return f"{repository.rstrip('/')}/{group.replace('.', '/')}/{artifact}/{version}"


def maven_licence(
    fetcher: Fetcher, repository: str, group: str, artifact: str, version: str
) -> Optional[str]:
    """The licences a POM declares, walking up its parents (as Maven inherits them)."""
    seen = 0
    while seen < 8:
        seen += 1
        url = f"{_maven_path(repository, group, artifact, version)}/{artifact}-{version}.pom"
        try:
            pom = fetcher.text(url)
        except NotFound:
            return None
        block = re.search(r"<licenses>(.*?)</licenses>", pom, re.S)
        if block:
            names = [
                n.strip()
                for n in re.findall(r"<name>(.*?)</name>", block.group(1), re.S)
            ]
            if names:
                return " OR ".join(names) if len(names) > 1 else names[0]
        parent = re.search(r"<parent>(.*?)</parent>", pom, re.S)
        if not parent:
            return None
        fields = {
            k: re.search(rf"<{k}>\s*([^<\s]+)\s*</{k}>", parent.group(1))
            for k in ("groupId", "artifactId", "version")
        }
        if not all(fields.values()):
            return None
        group, artifact, version = (
            fields[k].group(1) for k in ("groupId", "artifactId", "version")
        )  # type: ignore[union-attr]
    return None


def jar_name_coordinates(file_name: str) -> Optional[Tuple[str, str]]:
    """``(artifact, version)`` of ``<artifact>-<version>[-<classifier>].jar``.

    The version is the first ``-``-separated part that starts with a digit; split
    rather than matched, so no file name can make it slow.
    """
    if not file_name.endswith(".jar"):
        return None
    parts = file_name[: -len(".jar")].split("-")
    for i, part in enumerate(parts[1:], start=1):
        if part[:1].isdigit():
            return "-".join(parts[:i]), part
    return None


def maven_lookup(comp: Component, fetcher: Fetcher) -> Tuple[str, str, str]:
    """The coordinate of a metadata-less jar ``<artifact>-<version>.jar`` on Maven Central."""
    file_name = comp.name.split(":", 1)[1]
    artifact_version = jar_name_coordinates(file_name)
    if artifact_version is None:
        raise SourceBundleError(
            f"{comp.label()} at {', '.join(comp.found_at)}: the jar has no Maven metadata and its name gives no version"
        )
    artifact, version = artifact_version
    match = {"a": artifact, "v": version}
    query = urllib.parse.urlencode(
        {"q": f'a:"{match["a"]}" AND v:"{match["v"]}"', "rows": 5, "wt": "json"}
    )
    try:
        docs = json.loads(fetcher.text(f"{MAVEN_SEARCH}?{query}"))["response"]["docs"]
    except (NotFound, ValueError, KeyError):
        docs = []
    groups = sorted({d.get("g") for d in docs if d.get("g")})
    if len(groups) != 1:
        raise SourceBundleError(
            f"{comp.label()} at {', '.join(comp.found_at)}: the jar has no Maven "
            f"metadata, and Maven Central lists {len(groups)} groups for "
            f"{match['a']} {match['v']}"
        )
    return groups[0], match["a"], match["v"]


def maven_sources(comp: Component, fetcher: Fetcher, repository: str) -> Source:
    if comp.name.startswith("file:"):
        group, artifact, version = maven_lookup(comp, fetcher)
    else:
        (group, artifact), version = comp.name.split(":", 1), comp.version or ""
    base = _maven_path(repository, group, artifact, version)
    filename = f"{artifact}-{version}-sources.jar"
    url = f"{base}/{filename}"
    checksum = _maven_checksum(fetcher, url)
    licence = maven_licence(fetcher, repository, group, artifact, version)
    if checksum is None:
        from .discovery import CHOICE, COPYLEFT

        binary = f"{base}/{artifact}-{version}.jar"
        binary_checksum = _maven_checksum(fetcher, binary)
        if (
            licence
            and not COPYLEFT.search(licence)
            and not CHOICE.search(licence)
            and binary_checksum
        ):
            # No sources jar, and a licence that asks for none: listed, and its
            # binary jar is read only to account for its packages.
            return Source("maven", [], licence=licence, details={
                "coordinate": f"{group}:{artifact}:{version}", "noSourcesJar": True,
                "packagesFrom": SourceFile(binary, f"{artifact}-{version}.jar", binary_checksum).to_json()})  # fmt: skip
        raise SourceBundleError(
            f"{comp.label()}: Maven has no sources jar {url} (or no checksum for it), and its licence is {licence or 'not declared'}"
        )
    return Source("maven", [SourceFile(url, filename, checksum)], licence=licence,
                  details={"coordinate": f"{group}:{artifact}:{version}"})  # fmt: skip


def npm_tarball(comp: Component, registry: Optional[str]) -> Source:
    resolved = comp.details.get("resolved") or ""
    if registry and resolved.startswith(NPM_REGISTRY):
        resolved = registry.rstrip("/") + "/" + resolved[len(NPM_REGISTRY) :]
    if not resolved:
        raise SourceBundleError(f"{comp.label()}: the lockfile records no resolved URL")
    if resolved.startswith("file:"):
        # A tarball the repository vendors beside the lockfile.
        base = comp.details.get("lockfileDir") or "."
        relative = resolved[len("file:") :]
        if relative.startswith("/") or ".." in relative.split("/"):
            raise SourceBundleError(
                f"{comp.label()}: {resolved} is outside the lockfile's directory"
            )
        resolved = f"file:{base.rstrip('/')}/{relative}"
    checksum = None
    for item in (comp.details.get("integrity") or "").split():
        algorithm, _, value = item.partition("-")
        if algorithm in ("sha512", "sha384", "sha256", "sha1"):
            hexed = base64.b64decode(value).hex()
            if checksum is None or algorithm == "sha512":
                checksum = (algorithm, hexed)
    if checksum is None:
        raise SourceBundleError(
            f"{comp.label()}: the lockfile records no integrity hash"
        )
    filename = f"{comp.name.replace('/', '__')}-{comp.version}.tgz"
    return Source("npm", [SourceFile(resolved, filename, checksum)])


# --------------------------------------------------------------------------- #
# Native libraries, the JDK and Terraform providers
# --------------------------------------------------------------------------- #


def ffmpeg(comp: Component) -> Source:
    filename = f"ffmpeg-{comp.version}.tar.xz"
    return Source("ffmpeg", [SourceFile(f"{FFMPEG_RELEASES}/{filename}", filename)])


def qtbase(comp: Component, fetcher: Fetcher) -> Source:
    version = comp.version or ""
    series = ".".join(version.split(".")[:2])
    infix = (
        "everywhere-opensource-src" if version.startswith("5.") else "everywhere-src"
    )
    filename = f"qtbase-{infix}-{version}.tar.xz"
    url = f"{QT_ARCHIVE}/{series}/{version}/submodules/{filename}"
    try:
        digest = fetcher.text(f"{url}.sha256").split()[0].lower()
    except NotFound:
        raise SourceBundleError(
            f"{comp.label()}: Qt publishes no {filename}.sha256"
        ) from None
    return Source("qt", [SourceFile(url, filename, ("sha256", digest))])


def zstd(comp: Component, fetcher: Fetcher) -> Source:
    filename = f"zstd-{comp.version}.tar.gz"
    url = f"{ZSTD_RELEASES}/v{comp.version}/{filename}"
    try:
        digest = fetcher.text(f"{url}.sha256").split()[0].lower()
    except NotFound:
        raise SourceBundleError(
            f"{comp.label()}: zstd publishes no {filename}.sha256"
        ) from None
    return Source("zstd", [SourceFile(url, filename, ("sha256", digest))])


def freetype(comp: Component, fetcher: Fetcher) -> Source:
    """FreeType's release for the library's soname, from FreeType's own table."""
    soname = comp.details.get("soname") or comp.version
    table = fetcher.text(FREETYPE_VERSIONS)
    release = None
    for line in table.splitlines():
        parts = line.split()
        if (
            len(parts) == 3
            and parts[2] == soname
            and re.fullmatch(r"2\.\d+\.\d+", parts[0])
        ):
            release = parts[0]
    if release is None:
        raise SourceBundleError(
            f"{comp.label()}: FreeType's VERSIONS.TXT has no release with soname {soname}"
        )
    filename = f"freetype-{release}.tar.xz"
    return Source("freetype", [SourceFile(f"{FREETYPE_RELEASES}/{filename}", filename)],
                  details={"release": release})  # fmt: skip


def corretto(comp: Component, fetcher: Fetcher) -> Source:
    vendor = comp.details.get("vendor")
    version, build = comp.details.get("runtimeVersion"), comp.details.get("build")
    if vendor != "Amazon.com Inc.":
        raise SourceBundleError(
            f"{comp.label()} at {', '.join(comp.found_at)}: vendor {vendor!r} has no "
            "source rule (only Amazon Corretto does)"
        )
    feature = str(version).split(".")[0]
    # Corretto tags are <version>.<build>.<revision>, and a four-part (patch)
    # version is tagged <version>.<build>; version.txt at the tag is the tag.
    if len(str(version).split(".")) == 4:
        tags = [f"{version}.{build}"]
    else:
        tags = [f"{version}.{build}.{revision}" for revision in range(1, 6)]
    repository = f"corretto/corretto-{feature}"
    for tag in tags:
        try:
            if (
                fetcher.text(f"{GITHUB_RAW}/{repository}/{tag}/version.txt").strip()
                != tag
            ):
                continue
        except NotFound:
            continue
        filename = f"corretto-{feature}-{tag}.tar.gz"
        url = f"{GITHUB}/{repository}/archive/refs/tags/{tag}.tar.gz"
        return Source("corretto", [SourceFile(url, filename)], verify=("version-txt", tag),
                      details={"tag": tag})  # fmt: skip
    raise SourceBundleError(
        f"{comp.label()}: no Corretto tag of {', '.join(tags)} exists"
    )


def terraform_provider(comp: Component) -> Source:
    namespace, kind = comp.name.split("/", 1)
    repository = f"{namespace}/terraform-provider-{kind}"
    filename = f"terraform-provider-{kind}-{comp.version}.tar.gz"
    url = f"{GITHUB}/{repository}/archive/refs/tags/v{comp.version}.tar.gz"
    return Source("terraform", [SourceFile(url, filename)],
                  verify=("tar-root", f"terraform-provider-{kind}-{comp.version}/"))  # fmt: skip


# --------------------------------------------------------------------------- #
# Debian
# --------------------------------------------------------------------------- #


def _paragraphs(text: str) -> List[Dict[str, str]]:
    out = []
    for para in text.split("\n\n"):
        fields: Dict[str, str] = {}
        last = None
        for line in para.splitlines():
            if line[:1].isspace() and last:
                fields[last] += "\n" + line.strip()
            elif ":" in line:
                key, value = line.split(":", 1)
                last = key.strip()
                fields[last] = value.strip()
        if fields:
            out.append(fields)
    return out


class DebianArchive:
    """Debian's signed source indexes, loaded once per suite and snapshot."""

    def __init__(self, fetcher: Fetcher):
        self.fetcher = fetcher
        self._lock = threading.Lock()
        self._keys: Dict[str, Dict[str, Tuple[int, int]]] = {}
        self._indexes: Dict[
            Tuple[str, str], Dict[Tuple[str, str], Tuple[str, List[SourceFile]]]
        ] = {}

    def keys(self, codename: str) -> Dict[str, Tuple[int, int]]:
        if codename not in DEBIAN_KEYS:
            raise SourceBundleError(f"no pinned Debian archive keys for {codename}")
        if codename not in self._keys:
            names, fingerprints = DEBIAN_KEYS[codename]
            keys: Dict[str, Tuple[int, int]] = {}
            for name in names:
                keys.update(
                    rsa_keys(
                        self.fetcher.text(DEBIAN_KEY_URL.format(name=name)),
                        fingerprints,
                    )
                )
            if not keys:
                raise SourceBundleError(
                    f"none of the pinned {codename} archive keys was found"
                )
            self._keys[codename] = keys
        return self._keys[codename]

    def index(
        self, base: str, suite: str, codename: str
    ) -> Dict[Tuple[str, str], Tuple[str, List[SourceFile]]]:
        with self._lock:
            if (base, suite) in self._indexes:
                return self._indexes[(base, suite)]
            try:
                document = self.fetcher.text(f"{base}/dists/{suite}/InRelease")
            except NotFound:
                self._indexes[(base, suite)] = {}
                return {}
            try:
                release = clearsigned_text(document, self.keys(codename))
            except SignatureError as error:
                raise SourceBundleError(
                    f"{base}/dists/{suite}/InRelease does not verify: {error}"
                ) from None
            sha256 = release.split("SHA256:", 1)[-1]
            match = re.search(
                r"^\s([0-9a-f]{64})\s+\d+\s+main/source/Sources\.xz$", sha256, re.M
            )
            if not match:
                raise SourceBundleError(
                    f"{base}/dists/{suite}/InRelease lists no main/source/Sources.xz"
                )
            packed = self.fetcher.data(f"{base}/dists/{suite}/main/source/Sources.xz")
            import hashlib

            if hashlib.sha256(packed).hexdigest() != match.group(1):
                raise SourceBundleError(
                    f"{base}/dists/{suite}/main/source/Sources.xz differs from its signed InRelease"
                )
            entries: Dict[Tuple[str, str], Tuple[str, List[SourceFile]]] = {}
            for para in _paragraphs(lzma.decompress(packed).decode("utf-8", "replace")):
                if "Package" not in para or "Directory" not in para:
                    continue
                files = []
                for line in para.get("Checksums-Sha256", "").splitlines():
                    parts = line.split()
                    if len(parts) == 3:
                        url = f"{base}/{para['Directory']}/{parts[2]}"
                        files.append(SourceFile(url, parts[2], ("sha256", parts[0])))
                if files:
                    entries[(para["Package"], para["Version"])] = (
                        para["Directory"],
                        files,
                    )
            self._indexes[(base, suite)] = entries
            return entries

    def suites(
        self,
        codename: str,
        archive: str = DEBIAN_ARCHIVE,
        security: str = DEBIAN_SECURITY,
    ):
        return [
            (archive, codename),
            (archive, f"{codename}-updates"),
            (security, f"{codename}-security"),
        ]

    def resolve(self, comp: Component) -> Source:
        codename = comp.details.get("codename") or ""
        key = (comp.name, comp.version or "")
        for base, suite in self.suites(codename):
            try:
                hit = self.index(base, suite, codename).get(key)
            except SourceBundleError as error:
                raise SourceBundleError(f"{comp.label()}: {error}") from None
            if hit:
                return Source(f"debian/{comp.name}", hit[1], details={"suite": suite})
        return self._from_snapshot(comp, codename)

    def _from_snapshot(self, comp: Component, codename: str) -> Source:
        url = f"{DEBIAN_SNAPSHOT}/mr/package/{urllib.parse.quote(comp.name)}/{urllib.parse.quote(comp.version or '')}/srcfiles?fileinfo=1"
        try:
            info = json.loads(self.fetcher.text(url))
        except (NotFound, ValueError):
            raise SourceBundleError(
                f"{comp.label()}: neither the {codename} suites nor snapshot.debian.org list it"
            ) from None
        seen = sorted(
            {
                (entry.get("archive_name"), entry.get("first_seen"))
                for entries in (info.get("fileinfo") or {}).values()
                for entry in entries
                if entry.get("name", "").endswith(".dsc")
            }  # fmt: skip
        )
        key = (comp.name, comp.version or "")
        for archive, stamp in seen:
            if archive not in ("debian", "debian-security") or not stamp:
                continue
            base = f"{DEBIAN_SNAPSHOT}/archive/{archive}/{stamp}"
            for suite_base, suite in self.suites(codename, base, base):
                if (archive == "debian-security") != suite.endswith("-security"):
                    continue
                hit = self.index(suite_base, suite, codename).get(key)
                if hit:
                    return Source(
                        f"debian/{comp.name}",
                        hit[1],
                        details={"suite": suite, "snapshot": stamp},
                    )
        raise SourceBundleError(f"{comp.label()}: no signed snapshot index lists it")


# --------------------------------------------------------------------------- #
# Amazon Linux source rpms
# --------------------------------------------------------------------------- #

AL2023_MIRROR = (
    "https://cdn.amazonlinux.com/al2023/core/mirrors/{release}/SRPMS/mirror.list"
)
#: The Amazon Linux 2023 signing key; a source rpm counts only when signed by it.
AL2023_KEY_FINGERPRINTS = ("B21C50FA44A99720EAA72F7FE951904AD832C631",)


class AmazonLinuxRepository:
    """The AL2023 source rpm repositories, by release, loaded once each."""

    def __init__(self, fetcher: Fetcher):
        self.fetcher = fetcher
        self._lock = threading.Lock()
        self._indexes: Dict[str, Dict[Tuple[str, str], SourceFile]] = {}

    def index(self, release: str) -> Dict[Tuple[str, str], SourceFile]:
        import gzip
        import hashlib

        with self._lock:
            if release in self._indexes:
                return self._indexes[release]
            try:
                base = (
                    self.fetcher.text(AL2023_MIRROR.format(release=release))
                    .split()[0]
                    .rstrip("/")
                )
            except (NotFound, IndexError):
                self._indexes[release] = {}
                return {}
            repomd = self.fetcher.text(f"{base}/repodata/repomd.xml")
            block = re.search(r'<data type="primary">(.*?)</data>', repomd, re.S)
            if not block:
                raise SourceBundleError(
                    f"{base}/repodata/repomd.xml names no primary metadata"
                )
            checksum = re.search(
                r'<checksum type="sha256">([0-9a-f]{64})</checksum>', block.group(1)
            )
            href = re.search(r'<location href="([^"]+)"', block.group(1))
            if not checksum or not href:
                raise SourceBundleError(
                    f"{base}/repodata/repomd.xml has no primary checksum"
                )
            packed = self.fetcher.data(f"{base}/{href.group(1)}")
            if hashlib.sha256(packed).hexdigest() != checksum.group(1):
                raise SourceBundleError(
                    f"{base}/{href.group(1)} differs from repomd.xml"
                )
            entries: Dict[Tuple[str, str], SourceFile] = {}
            for package in re.findall(
                r"<package type=\"rpm\">(.*?)</package>",
                gzip.decompress(packed).decode("utf-8", "replace"),
                re.S,
            ):
                name = re.search(r"<name>([^<]+)</name>", package)
                version = re.search(
                    r'<version epoch="\d+" ver="([^"]+)" rel="([^"]+)"', package
                )
                digest = re.search(
                    r'<checksum type="sha256" pkgid="YES">([0-9a-f]{64})</checksum>',
                    package,
                )
                location = re.search(r'<location href="([^"]+)"', package)
                if name and version and digest and location:
                    key = (name.group(1), f"{version.group(1)}-{version.group(2)}")
                    entries[key] = SourceFile(
                        urllib.parse.urljoin(f"{base}/", location.group(1)),
                        location.group(1).rsplit("/", 1)[-1],
                        ("sha256", digest.group(1)),
                    )
            self._indexes[release] = entries
            return entries

    def resolve(self, comp: Component) -> Source:
        key = (comp.name, comp.version or "")
        for release in [comp.details.get("release"), "latest"]:
            if not release:
                continue
            hit = self.index(release).get(key)
            if hit:
                return Source(
                    "amazon-linux",
                    [hit],
                    verify=("rpm-signature", ""),
                    details={"repository": release},
                )
        raise SourceBundleError(
            f"{comp.label()}: no Amazon Linux 2023 source repository lists it"
        )


# --------------------------------------------------------------------------- #
# Go modules, Rust crates, and the FreeType PDFium compiles in
# --------------------------------------------------------------------------- #

GO_PROXY = "https://proxy.golang.org"
DEPS_DEV = "https://api.deps.dev/v3/systems/go/packages/{path}/versions/{version}"
CRATES_API = "https://crates.io/api/v1/crates/{name}/{version}"
CRATES_DOWNLOAD = "https://static.crates.io/crates/{name}/{name}-{version}.crate"
PDFIUM_DEPS = "https://pdfium.googlesource.com/pdfium/+/{commit}/DEPS?format=TEXT"
CHROMIUM_FREETYPE = "https://chromium.googlesource.com/chromium/src/third_party/freetype2/+archive/{revision}.tar.gz"


def _needs_source(licence: Optional[str]) -> bool:
    from .discovery import needs_source

    return needs_source(licence or "") is not None


def go_module(comp: Component, fetcher: Fetcher) -> Source:
    """The module zip from the Go module proxy, if its licence asks for the source."""
    path, version = comp.name, comp.version or ""
    try:
        info = json.loads(fetcher.text(DEPS_DEV.format(
            path=urllib.parse.quote(path, safe=""), version=urllib.parse.quote(version, safe=""))))  # fmt: skip
        licence = " AND ".join(info.get("licenses") or []) or None
    except (NotFound, ValueError, SourceBundleError):
        licence = None
    if licence and not _needs_source(licence):
        return Source("go", [], licence=licence)
    escaped = go_escape(path)
    url = f"{GO_PROXY}/{escaped}/@v/{go_escape(version)}.zip"
    filename = f"{path.replace('/', '__')}@{version}.zip"
    verify = ("go-h1", comp.details["goSum"]) if comp.details.get("goSum") else None
    return Source("go", [SourceFile(url, filename)], verify=verify, licence=licence)


def rust_crate(comp: Component, fetcher: Fetcher) -> Source:
    """The ``.crate`` from crates.io, if its licence asks for the source."""
    try:
        info = json.loads(
            fetcher.text(CRATES_API.format(name=comp.name, version=comp.version))
        )["version"]
    except (NotFound, ValueError, KeyError):
        raise SourceBundleError(f"{comp.label()}: crates.io does not list it") from None
    licence = info.get("license") or None
    if licence and not _needs_source(licence):
        return Source("crates", [], licence=licence)
    checksum = info.get("checksum")
    url = CRATES_DOWNLOAD.format(name=comp.name, version=comp.version)
    return Source("crates", [SourceFile(url, f"{comp.name}-{comp.version}.crate",
                                        ("sha256", checksum) if checksum else None)], licence=licence)  # fmt: skip


def pdfium_freetype(comp: Component, fetcher: Fetcher) -> Source:
    """FreeType at the revision PDFium's DEPS pins for the bundled PDFium build."""
    try:
        deps = base64.b64decode(
            fetcher.text(PDFIUM_DEPS.format(commit=comp.version))
        ).decode("utf-8", "replace")
    except (NotFound, ValueError):
        raise SourceBundleError(
            f"{comp.label()}: PDFium has no DEPS at commit {comp.version}"
        ) from None
    match = re.search(r"'freetype_revision':\s*'([0-9a-f]{40})'", deps)
    if not match:
        raise SourceBundleError(
            f"{comp.label()}: PDFium's DEPS at {comp.version} pins no FreeType revision"
        )
    revision = match.group(1)
    return Source("freetype", [SourceFile(CHROMIUM_FREETYPE.format(revision=revision), f"freetype2-{revision}.tar.gz")],
                  details={"freetypeRevision": revision})  # fmt: skip


# --------------------------------------------------------------------------- #
# Dispatch
# --------------------------------------------------------------------------- #


@dataclass
class Upstreams:
    fetcher: Fetcher
    python_index_url: Optional[str] = None
    maven_repository: Optional[str] = None
    npm_registry: Optional[str] = None
    debian: Optional[DebianArchive] = None
    amazon_linux: Optional[AmazonLinuxRepository] = None

    def __post_init__(self) -> None:
        if self.debian is None:
            self.debian = DebianArchive(self.fetcher)
        if self.amazon_linux is None:
            self.amazon_linux = AmazonLinuxRepository(self.fetcher)

    def resolve(self, comp: Component) -> Source:
        if comp.problem:
            raise SourceBundleError(f"{comp.label()}: {comp.problem}")
        if not comp.version and not comp.name.startswith("file:"):
            raise SourceBundleError(f"{comp.label()}: no version could be read")
        kind, name = comp.kind, comp.name
        if kind == "python-distribution":
            return python_sdist(
                comp, self.fetcher, self.python_index_url or DEFAULT_PYTHON_INDEX
            )
        if kind == "maven-artifact":
            return maven_sources(
                comp, self.fetcher, self.maven_repository or DEFAULT_MAVEN_REPOSITORY
            )
        if kind == "npm-package":
            return npm_tarball(comp, self.npm_registry)
        if kind == "java-runtime":
            return corretto(comp, self.fetcher)
        if kind == "debian-source-package":
            assert self.debian is not None
            return self.debian.resolve(comp)
        if kind == "terraform-provider":
            return terraform_provider(comp)
        if kind == "go-module":
            return go_module(comp, self.fetcher)
        if kind == "rust-crate":
            return rust_crate(comp, self.fetcher)
        if kind == "wheel-embedded-library" and name == "freetype-in-pdfium":
            return pdfium_freetype(comp, self.fetcher)
        if kind == "amazon-linux-srpm":
            assert self.amazon_linux is not None
            return self.amazon_linux.resolve(comp)
        if kind == "wheel-bundled-library":
            if name == "ffmpeg":
                return ffmpeg(comp)
            if name == "qtbase":
                return qtbase(comp, self.fetcher)
            if name == "zstd":
                return zstd(comp, self.fetcher)
            if name == "freetype":
                return freetype(comp, self.fetcher)
        raise SourceBundleError(f"{comp.label()}: no source rule")
