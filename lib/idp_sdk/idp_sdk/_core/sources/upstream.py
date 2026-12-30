# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Sources derived from an image's contents, for components no pinned entry covers.

A component in the class whose source a release publishes
(``third_party.licences.source_published_class``) that no package of
``third-party-sources.json`` covers for its image's group still has its source
published when the component is an exact upstream release whose own source can be
fetched and checked against what that upstream publishes for it:

* a Python distribution: its source distribution on PyPI at the installed version,
  at the SHA-256 PyPI lists for that file;
* an npm package: its tarball on the npm registry at that version, at the
  ``sha512`` integrity the registry lists;
* a Maven artifact: its ``-sources.jar`` on Maven Central at that version, at the
  checksum Maven Central serves beside it (``.sha512``, ``.sha256`` or ``.sha1``,
  the strongest it has);
* CPython: the python.org source archive of that version, with its detached
  OpenPGP signature checked against the release manager's key for that version
  line (:data:`CPYTHON_SIGNERS`, from python.org's list of release signing keys).
  python.org signs 3.14 and later with Sigstore only, so those versions, and any
  line not listed, need a pinned entry.

So an image on any base, holding any such component, publishes its source with no
spec entry of its own: an extension built on a base image the host's spec has no
group for needs no ``third-party-sources.json``. A component no rule here derives
(a library a wheel bundles, a binary, a file a distribution built outside its
package manager) still needs a pinned entry, and the publish fails naming it.

A derived source is not in any image's ``SOURCES.txt``, which the image build writes
before the image exists; ``SOURCES-MANIFEST.json`` lists it with its file, SHA-256
and upstream address like every other source.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path

from ..images.sources_spec import Download, Package, SourcesError
from . import collect

PYPI_RELEASE_URL = collect.PYPI_RELEASE_URL
NPM_VERSION_URL = collect.NPM_VERSION_URL
MAVEN_CENTRAL = "https://repo1.maven.org/maven2"
CPYTHON_ARCHIVE = "https://www.python.org/ftp/python/{version}/Python-{version}.tar.xz"

#: The key each CPython version line's source releases are signed with, as
#: python.org's list of release signing keys gives it
#: (https://www.python.org/downloads/metadata/pgp/): ``(fingerprint, key URL)``.
CPYTHON_SIGNERS = {
    "3.12": (
        "7169605F62C751356D054A26A821E680E5FA6305",
        "https://github.com/Yhg1s.gpg",
    ),
    "3.13": (
        "7169605F62C751356D054A26A821E680E5FA6305",
        "https://github.com/Yhg1s.gpg",
    ),
}

_VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+_-]*$")
_CPYTHON_VERSION = re.compile(r"^(?P<line>3\.\d+)\.\d+$")


def derivable(kind: str, name: str, version: str) -> bool:
    """Whether :func:`derive` can find the source of this inventory component."""
    if not version or not _VERSION.match(version):
        return False
    if kind == "runtime":
        return name == "CPython" and bool(_CPYTHON_VERSION.match(version))
    if kind == "maven":
        return name.count(":") == 1
    return kind in ("python", "npm")


def _fetch_json(url: str, scratch: Path, fetch) -> dict:
    path = scratch / f".{hashlib.sha256(url.encode()).hexdigest()}.json"
    try:
        (fetch or collect.http_fetch)(url, path)
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise SourcesError(f"{url} is not JSON: {error}") from None
    finally:
        path.unlink(missing_ok=True)


def _store(scratch: Path, partial: Path) -> tuple:
    """Move a checked download to its SHA-256 name in the cache; ``(sha256, size)``."""
    sha256 = collect.sha256_file(partial)
    size = partial.stat().st_size
    partial.replace(scratch / sha256)
    return sha256, size


def _package(
    name, version, ecosystem, licence, ext, sha256, size, download_name, url,
    description, upstream,
) -> Package:  # fmt: skip
    return Package(
        name=name,
        version=version,
        ecosystem=ecosystem,
        licence=licence,
        groups=(),
        ext=ext,
        sha256=sha256,
        size=size,
        download=Download(download_name, (url,), sha256, size),
        upstream=upstream,
        description=description,
    )


def _pypi(name: str, version: str, licence: str, cache: Path, fetch) -> Package:
    url = PYPI_RELEASE_URL.format(project=name, version=version)
    files = _fetch_json(url, cache, fetch).get("urls") or []
    sdists = [f for f in files if f.get("packagetype") == "sdist"]
    if not sdists:
        raise SourcesError(
            f"{name} {version}: PyPI publishes no source distribution for it, so its "
            "source cannot be derived; pin it in third-party-sources.json"
        )
    sdist = sdists[0]
    filename = str(sdist["filename"])
    sha256 = str((sdist.get("digests") or {}).get("sha256") or "")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise SourcesError(f"{name} {version}: PyPI lists no SHA-256 for {filename}")
    ext = "zip" if filename.endswith(".zip") else "tar.gz"
    package = _package(
        name, version, "pypi", licence, ext, sha256, int(sdist.get("size") or 0),
        filename, str(sdist["url"]),
        f"the {name} {version} source distribution from PyPI, at the SHA-256 PyPI "
        "lists for it", f"https://pypi.org/project/{name}/{version}/",
    )  # fmt: skip
    path = collect.materialize(package, cache, fetch)
    if not package.size:
        package = _sized(package, path)
    return package


def _sized(package: Package, path: Path) -> Package:
    import dataclasses

    size = path.stat().st_size
    return dataclasses.replace(
        package, size=size, download=dataclasses.replace(package.download, size=size)
    )


def _npm(name: str, version: str, licence: str, cache: Path, fetch) -> Package:
    url = NPM_VERSION_URL.format(package=name.replace("/", "%2F"), version=version)
    dist = _fetch_json(url, cache, fetch).get("dist") or {}
    tarball, integrity = (
        str(dist.get("tarball") or ""),
        str(dist.get("integrity") or ""),
    )
    if not tarball.startswith("https://") or not integrity.startswith("sha512-"):
        raise SourcesError(
            f"{name} {version}: the npm registry lists no https tarball with a sha512 "
            "integrity for it"
        )
    partial = cache / f".npm-{hashlib.sha256(tarball.encode()).hexdigest()}.part"
    (fetch or collect.http_fetch)(tarball, partial)
    digest = hashlib.sha512(partial.read_bytes()).digest()
    if "sha512-" + base64.b64encode(digest).decode() != integrity:
        partial.unlink(missing_ok=True)
        raise SourcesError(
            f"{name} {version}: {tarball} does not match the integrity the npm "
            "registry lists"
        )
    sha256, size = _store(cache, partial)
    return _package(
        name, version, "npm", licence, "tgz", sha256, size, tarball.rsplit("/", 1)[-1],
        tarball, f"the {name} {version} package tarball from the npm registry, at the "
        "integrity the registry lists for it", f"https://www.npmjs.com/package/{name}",
    )  # fmt: skip


def _maven(name: str, version: str, licence: str, cache: Path, fetch) -> Package:
    group, artifact = name.split(":")
    base = f"{MAVEN_CENTRAL}/{group.replace('.', '/')}/{artifact}/{version}"
    jar = f"{artifact}-{version}-sources.jar"
    url = f"{base}/{jar}"
    partial = cache / f".maven-{hashlib.sha256(url.encode()).hexdigest()}.part"
    (fetch or collect.http_fetch)(url, partial)
    checked = ""
    for algorithm in ("sha512", "sha256", "sha1"):
        listing = cache / f".maven-{algorithm}.part"
        try:
            (fetch or collect.http_fetch)(f"{url}.{algorithm}", listing)
        except SourcesError:
            continue
        published = listing.read_text(encoding="utf-8", errors="replace").split()
        listing.unlink(missing_ok=True)
        actual = hashlib.new(algorithm, partial.read_bytes()).hexdigest()
        if not published or published[0].lower() != actual:
            partial.unlink(missing_ok=True)
            raise SourcesError(
                f"{name} {version}: {jar} does not match the {algorithm} Maven Central "
                "publishes beside it"
            )
        checked = algorithm
        break
    if not checked:
        partial.unlink(missing_ok=True)
        raise SourcesError(
            f"{name} {version}: Maven Central publishes no checksum for {jar}"
        )
    sha256, size = _store(cache, partial)
    return _package(
        name, version, "maven", licence, "sources.jar", sha256, size, jar, url,
        f"the {name} {version} sources jar from Maven Central, at the {checked} Maven "
        "Central publishes beside it", f"https://central.sonatype.com/artifact/{group}/{artifact}/{version}",
    )  # fmt: skip


def _cpython(version: str, cache: Path, fetch, signature_check) -> Package:
    line = _CPYTHON_VERSION.match(version)
    signer = CPYTHON_SIGNERS.get(line.group("line") if line else "")
    if signer is None:
        raise SourcesError(
            f"CPython {version}: python.org signs this version line with no key this "
            "publish knows (3.14 and later are signed with Sigstore only), so its "
            "source cannot be derived; pin it in third-party-sources.json"
        )
    fingerprint, key_url = signer
    url = CPYTHON_ARCHIVE.format(version=version)
    partial = cache / f".cpython-{version}.part"
    (fetch or collect.http_fetch)(url, partial)
    download = Download(
        f"Python-{version}.tar.xz",
        (url,),
        "0" * 64,
        0,
        {
            "openpgp": {
                "signatureUrl": f"{url}.asc",
                "keyUrl": key_url,
                "fingerprint": fingerprint,
            }
        },
    )
    try:
        collect.verify_upstream(
            download, partial, fetch=fetch, signature_check=signature_check
        )
    except SourcesError:
        partial.unlink(missing_ok=True)
        raise
    sha256, size = _store(cache, partial)
    return _package(
        "cpython", version, "cpython", "PSF-2.0", "tar.xz", sha256, size,
        f"Python-{version}.tar.xz", url,
        f"the CPython {version} release archive from python.org, with its detached "
        f"signature by the release manager's key {fingerprint} checked",
        "https://www.python.org/downloads/source/",
    )  # fmt: skip


def derive(finding, cache_dir: Path, fetch=None, signature_check=None) -> Package:
    """The source of one derivable class finding (``detect.Finding``), fetched into
    ``cache_dir`` and checked against its upstream; :class:`SourcesError` naming the
    component if it cannot be."""
    cache = Path(cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    kind, name, version = finding.kind, finding.name, finding.version
    try:
        if kind == "python":
            return _pypi(name, version, finding.licence, cache, fetch)
        if kind == "npm":
            return _npm(name, version, finding.licence, cache, fetch)
        if kind == "maven":
            return _maven(name, version, finding.licence, cache, fetch)
        if kind == "runtime" and name == "CPython":
            return _cpython(version, cache, fetch, signature_check)
    except SourcesError as error:
        message = str(error)
        if message.startswith((f"{name} {version}", f"CPython {version}")):
            raise
        raise SourcesError(
            f"{name} {version} ({kind}): its source could not be derived from "
            f"upstream: {message}"
        ) from None
    raise SourcesError(f"{name} {version} ({kind}): no rule derives its source")
