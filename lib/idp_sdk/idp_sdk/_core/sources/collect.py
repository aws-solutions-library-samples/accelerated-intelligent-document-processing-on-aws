# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Fetch, check and upload the sources the spec lists.

Every download is checked against the SHA-256 the spec pins before it is used, and
kept in a local cache named by that SHA-256, so a publish downloads each file once.
A package with an ``archiveCheck`` is also opened, and the named member must hold
the named text (Corretto's ``version.txt`` holds the tag), so a pin that names the
wrong archive is refused when it is made, not only when the bytes change.

The release's files go to ``<prefix>/<version>/sources/<file>``, each once, with its
SHA-256 as object metadata, and ``sources/SOURCES-MANIFEST.json`` lists them (the
manifest is rewritten when it differs, because it is derived from the spec). A
source file already there with the same SHA-256 is left as it is, and one with
other bytes is never replaced: the publish stops, naming the key, because a published source
file is what an earlier deployment's notice points at. A source that cannot be
fetched, or whose bytes differ from the pin, stops the publish too.

``pin`` checks a new download against what upstream publishes for it before it
records the SHA-256 (:func:`verify_upstream`): for a PyPI source distribution the
SHA-256 PyPI lists for that file, for a release archive its detached OpenPGP
signature by the key with the pinned fingerprint. A publish then needs only the
pinned SHA-256, so it reads neither PyPI's index nor a key server.
"""

from __future__ import annotations

import base64
import email.utils
import hashlib
import json
import random
import shutil
import subprocess  # nosec B404 - gpg, with a fixed argv
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

import botocore.exceptions

from ..images.sources_spec import (
    MANIFEST_NAME,
    SOURCES_DIR,
    Package,
    SourcesError,
    Spec,
)

USER_AGENT = "idp-publish-sources"
TIMEOUT = 300
ATTEMPTS = 6
#: Status codes worth retrying: throttling and server-side failures.
RETRIED_STATUS = (408, 429, 500, 502, 503, 504)
_CHUNK = 1 << 20
#: The longest wait between two attempts, in seconds.
MAX_DELAY = 60.0

Fetch = Callable[[str, Path], None]


def _delay(attempt: int, retry_after: str | None) -> float:
    """Seconds to wait before attempt ``attempt + 1``: the server's ``Retry-After``
    when it gives one, else exponential backoff with full jitter."""
    if retry_after:
        try:
            return min(MAX_DELAY, max(0.0, float(retry_after)))
        except ValueError:
            try:
                when = email.utils.parsedate_to_datetime(retry_after)
            except (TypeError, ValueError):
                when = None  # neither seconds nor a date: back off as usual
            if when is not None:
                return min(MAX_DELAY, max(0.0, when.timestamp() - time.time()))
    return random.uniform(0, min(MAX_DELAY, 2.0**attempt))  # nosec B311 - jitter, not security


def http_fetch(
    url: str,
    dest: Path,
    *,
    attempts: int = ATTEMPTS,
    sleep: Callable[[float], None] = time.sleep,
    opener: Callable = urllib.request.urlopen,
) -> None:
    """Download ``url`` to ``dest``, retrying throttling, server errors and network
    failures with backoff; :class:`SourcesError` once the attempts are spent."""
    if urllib.parse.urlsplit(url).scheme != "https":
        raise SourcesError(f"refusing to fetch {url}: not an https URL")
    last = ""
    for attempt in range(attempts):
        retry_after = None
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with opener(request, timeout=TIMEOUT) as response, dest.open("wb") as out:  # nosec B310 - https only, checked above
                shutil.copyfileobj(response, out, _CHUNK)
            return
        except urllib.error.HTTPError as error:
            last = f"HTTP {error.code}"
            if error.code not in RETRIED_STATUS:
                break
            retry_after = error.headers.get("Retry-After") if error.headers else None
        except (urllib.error.URLError, OSError) as error:
            last = str(error)
        if attempt + 1 < attempts:
            sleep(_delay(attempt, retry_after))
    raise SourcesError(f"{url}: {last}")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fetch_verified(
    name: str, urls, sha256: str, cache_dir: Path, fetch: Fetch | None = None
) -> Path:
    """The cached file with ``sha256``, downloaded from the first of ``urls`` that has it."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / sha256
    if path.is_file() and sha256_file(path) == sha256:
        return path
    problems = []
    for url in urls:
        partial = cache_dir / f".{sha256}.part"
        try:
            (fetch or http_fetch)(url, partial)
        except SourcesError as error:
            problems.append(str(error))
            continue
        found = sha256_file(partial)
        if found == sha256:
            partial.replace(path)
            return path
        partial.unlink(missing_ok=True)
        problems.append(f"{url} has SHA-256 {found}, not {sha256}")
    raise SourcesError(
        f"the source {name} could not be fetched: " + "; ".join(problems)
    )


def check_archive(package: Package, path: Path) -> None:
    """Refuse an archive whose ``archiveCheck`` member does not hold its text."""
    check = package.archive_check
    if not check:
        return
    try:
        with tarfile.open(path, mode="r|*") as archive:
            for member in archive:
                if member.name == check["member"] and member.isreg():
                    handle = archive.extractfile(member)
                    text = (
                        handle.read(1 << 16).decode("utf-8", "replace")
                        if handle
                        else ""
                    )
                    if "contains" in check:
                        if str(check["contains"]) in text:
                            return
                        raise SourcesError(
                            f"{package.name} {package.version}: {check['member']} in "
                            f"{package.download.name} does not hold "
                            f"{check['contains']!r}"
                        )
                    if text.strip() == str(check["text"]).strip():
                        return
                    raise SourcesError(
                        f"{package.name} {package.version}: {check['member']} in "
                        f"{package.download.name} says {text.strip()!r}, not "
                        f"{check['text']!r}"
                    )
    except (tarfile.TarError, OSError) as error:
        raise SourcesError(
            f"{package.name} {package.version}: {package.download.name} cannot be "
            f"read: {error}"
        ) from None
    raise SourcesError(
        f"{package.name} {package.version}: {package.download.name} has no "
        f"{check['member']}"
    )


def materialize(package: Package, cache_dir: Path, fetch: Fetch | None = None) -> Path:
    """The local file of ``package``'s source, checked against its pinned SHA-256."""
    download = package.download
    path = fetch_verified(
        f"{package.name} {package.version} ({download.name})",
        download.urls,
        download.sha256,
        Path(cache_dir),
        fetch,
    )
    marker = Path(cache_dir) / f"{download.sha256}.checked"
    if package.archive_check and not marker.is_file():
        check_archive(package, path)
        marker.write_text(
            json.dumps(package.archive_check, sort_keys=True), encoding="utf-8"
        )
    return path


# ── The release's sources/ ───────────────────────────────────


def manifest(spec: Spec, idp_version: str, packages: Iterable[Package]) -> dict:
    """SOURCES-MANIFEST.json: each package, its licence, groups, file and SHA-256."""
    return {
        "schemaVersion": 1,
        "idpVersion": idp_version,
        "specSha256": spec.sha256,
        "packages": [
            {
                "name": p.name,
                "version": p.version,
                "ecosystem": p.ecosystem,
                "licence": p.licence,
                "images": [
                    {"group": g, "title": spec.groups[g]["title"]} for g in p.groups
                ],
                "files": [
                    {
                        "path": f"{SOURCES_DIR}/{p.file_name}",
                        "sha256": p.sha256,
                        "size": p.size,
                    }
                ],
                "origin": [
                    {
                        "name": p.download.name,
                        "urls": list(p.download.urls),
                        "sha256": p.download.sha256,
                    }
                ],
                "upstream": p.upstream,
                "description": p.description,
            }
            for p in sorted(packages, key=lambda p: (p.name.lower(), p.version))
        ],
    }


def manifest_body(document: dict) -> bytes:
    """The bytes of SOURCES-MANIFEST.json for ``document``."""
    return (json.dumps(document, indent=1) + "\n").encode()


def stage_sources(
    spec: Spec,
    packages: Iterable[Package],
    cache_dir: Path,
    out_dir: Path,
    idp_version: str,
    fetch: Fetch | None = None,
) -> dict:
    """Write ``<out_dir>/sources/``, as :func:`publish_sources` would upload it.

    Each source is fetched and checked as for an upload, then copied under its
    published name, with ``SOURCES-MANIFEST.json`` beside them. Returns the manifest.
    """
    unique = {p.key: p for p in packages}
    chosen = sorted(unique.values(), key=lambda p: (p.name.lower(), p.version))
    target = Path(out_dir) / SOURCES_DIR
    target.mkdir(parents=True, exist_ok=True)
    for package in chosen:
        shutil.copyfile(
            materialize(package, Path(cache_dir), fetch), target / package.file_name
        )
    document = manifest(spec, idp_version, chosen)
    (target / MANIFEST_NAME).write_bytes(manifest_body(document))
    return document


# ── Checking a new pin against upstream ──────────────────────

#: PyPI's JSON description of one release of a project.
PYPI_RELEASE_URL = "https://pypi.org/pypi/{project}/{version}/json"
#: The npm registry's description of one version of a package.
NPM_VERSION_URL = "https://registry.npmjs.org/{package}/{version}"

#: Checks a detached OpenPGP signature: ``(file, signature, key, fingerprint)``,
#: raising :class:`SourcesError` unless the key with that fingerprint made it.
SignatureCheck = Callable[[Path, Path, Path, str], None]


#: gpg status keywords that make a signature unacceptable whatever else it says.
_BAD_SIGNATURE = ("BADSIG", "ERRSIG", "EXPSIG", "EXPKEYSIG", "REVKEYSIG")


def _status(output: str) -> list:
    """The ``[GNUPG:]`` status lines of gpg's ``--status-fd`` output, split."""
    prefix = "[GNUPG:] "
    return [
        line[len(prefix) :].split()
        for line in output.splitlines()
        if line.startswith(prefix)
    ]


def gpg_signature_check(
    path: Path, signature: Path, key: Path, fingerprint: str
) -> None:
    """Verify with ``gpg`` in a keyring of its own that holds only ``key``.

    Judged by gpg's status lines, not its exit code (which is 2 for an import on a
    host without ``gpg-agent``, although the key is imported): ``key`` must import
    as the key with ``fingerprint``, and the signature must be a valid one by that
    key, with no bad, expired or revoked signature reported.
    """
    gpg = shutil.which("gpg")
    if not gpg:
        raise SourcesError("gpg is not installed, so the signature cannot be checked")
    with tempfile.TemporaryDirectory(dir=Path(path).parent) as home:
        base = [gpg, "--homedir", home, "--batch", "--no-tty", "--no-autostart"]
        base += ["--status-fd", "1"]
        imported = subprocess.run(  # nosec B603 - fixed argv, no shell
            [*base, "--import", str(key)], capture_output=True, text=True, check=False
        )
        keys = [s[-1] for s in _status(imported.stdout) if s[0] == "IMPORT_OK"]
        if fingerprint not in keys:
            raise SourcesError(
                f"{key.name} is not the key {fingerprint} (gpg imported: "
                f"{', '.join(keys) or 'nothing'})"
            )
        checked = subprocess.run(  # nosec B603 - fixed argv, no shell
            [*base, "--verify", str(signature), str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
    status = _status(checked.stdout)
    signers = [s[-1] for s in status if s[0] == "VALIDSIG"]
    bad = [s[0] for s in status if s[0] in _BAD_SIGNATURE]
    if bad or fingerprint not in signers:
        raise SourcesError(
            f"{path.name}: {signature.name} is not a good signature by the key "
            f"{fingerprint} (signed by: {', '.join(signers) or 'none'}"
            + (f"; gpg reports {', '.join(bad)}" if bad else "")
            + ")"
        )


def verify_upstream(
    download,
    path: Path,
    *,
    fetch: Fetch | None = None,
    signature_check: SignatureCheck | None = None,
) -> str:
    """Check the downloaded ``path`` against what upstream publishes for it; a line
    saying what was checked, or :class:`SourcesError`.

    ``pypi``: PyPI's JSON for the project's release must list a file of the
    download's name with the file's SHA-256. ``openpgp``: the detached signature
    must be a good one by the key with the pinned fingerprint.
    """
    verify = download.verify or {}
    found = sha256_file(path)
    scratch = Path(path).parent
    if "pypi" in verify:
        project, version = verify["pypi"]["project"], verify["pypi"]["version"]
        url = PYPI_RELEASE_URL.format(project=project, version=version)
        listing = scratch / f".{found}.pypi.json"
        try:
            (fetch or http_fetch)(url, listing)
            files = json.loads(listing.read_text(encoding="utf-8")).get("urls") or []
        except ValueError as error:
            raise SourcesError(f"{url} is not JSON: {error}") from None
        finally:
            listing.unlink(missing_ok=True)
        published = {
            f.get("filename"): (f.get("digests") or {}).get("sha256") for f in files
        }
        if download.name not in published:
            raise SourcesError(
                f"{download.name}: PyPI lists no such file for {project} {version}"
            )
        if published[download.name] != found:
            raise SourcesError(
                f"{download.name} has SHA-256 {found}, and PyPI publishes "
                f"{published[download.name]} for it"
            )
        return f"{download.name}: matches the SHA-256 PyPI publishes for {project} {version}"
    if "npm" in verify:
        name, version = verify["npm"]["package"], verify["npm"]["version"]
        url = NPM_VERSION_URL.format(package=name.replace("/", "%2F"), version=version)
        listing = scratch / f".{found}.npm.json"
        try:
            (fetch or http_fetch)(url, listing)
            dist = json.loads(listing.read_text(encoding="utf-8")).get("dist") or {}
        except ValueError as error:
            raise SourcesError(f"{url} is not JSON: {error}") from None
        finally:
            listing.unlink(missing_ok=True)
        integrity = str(dist.get("integrity") or "")
        if not integrity.startswith("sha512-"):
            raise SourcesError(
                f"{url} publishes no sha512 integrity for {name} {version}"
            )
        digest = hashlib.sha512()
        with Path(path).open("rb") as handle:
            for chunk in iter(lambda: handle.read(_CHUNK), b""):
                digest.update(chunk)
        mine = "sha512-" + base64.b64encode(digest.digest()).decode()
        if mine != integrity:
            raise SourcesError(
                f"{download.name} has integrity {mine}, and the npm registry publishes "
                f"{integrity} for {name} {version}"
            )
        if dist.get("tarball") not in download.urls:
            raise SourcesError(
                f"{download.name}: the npm registry's tarball for {name} {version} is "
                f"{dist.get('tarball')}, which the spec does not list"
            )
        return (
            f"{download.name}: matches the integrity npm publishes for {name} {version}"
        )
    if "checksum" in verify:
        algorithm, url = verify["checksum"]["algorithm"], verify["checksum"]["url"]
        listing = scratch / f".{found}.{algorithm}"
        try:
            (fetch or http_fetch)(url, listing)
            text = listing.read_text(encoding="utf-8", errors="replace")
        finally:
            listing.unlink(missing_ok=True)
        digest = hashlib.new(algorithm)
        with Path(path).open("rb") as handle:
            for chunk in iter(lambda: handle.read(_CHUNK), b""):
                digest.update(chunk)
        # A checksum file holds the hash alone (Maven Central) or lines of
        # "<hash>  <file name>" (sha256sum's format); the line for this file counts.
        published = [
            line.split()[0].lower()
            for line in text.splitlines()
            if line.split()
            and (
                len(line.split()) == 1 or line.split()[-1].lstrip("*") == download.name
            )
        ]
        if digest.hexdigest() not in published:
            raise SourcesError(
                f"{download.name} has {algorithm} {digest.hexdigest()}, and {url} "
                f"publishes {', '.join(published) or 'no checksum for it'}"
            )
        return f"{download.name}: matches the {algorithm} published at {url}"
    if "openpgp" in verify:
        spec = verify["openpgp"]
        signature = scratch / f".{found}.sig"
        key = scratch / f".{found}.key"
        try:
            (fetch or http_fetch)(spec["signatureUrl"], signature)
            (fetch or http_fetch)(spec["keyUrl"], key)
            (signature_check or gpg_signature_check)(
                Path(path), signature, key, spec["fingerprint"]
            )
        finally:
            signature.unlink(missing_ok=True)
            key.unlink(missing_ok=True)
        return f"{download.name}: good signature by the key {spec['fingerprint']}"
    return f"{download.name}: no upstream check is named"


def _remote(s3, bucket: str, key: str) -> dict | None:
    """The object's metadata and size, or None when there is no object."""
    try:
        head = s3.head_object(Bucket=bucket, Key=key)
    except (
        botocore.exceptions.ClientError
    ) as error:  # a missing object is the usual case
        code = str(error.response.get("Error", {}).get("Code", ""))
        if code in ("404", "NoSuchKey", "NotFound"):
            return None
        raise SourcesError(f"s3://{bucket}/{key} cannot be read: {error}") from None
    return {
        "sha256": (head.get("Metadata") or {}).get("sha256"),
        "size": head.get("ContentLength"),
    }


def _present(s3, bucket: str, key: str, sha256: str) -> bool:
    """Whether ``key`` holds the file with ``sha256``; refuses other bytes there."""
    remote = _remote(s3, bucket, key)
    if remote is None:
        return False
    if remote["sha256"] == sha256:
        return True
    raise SourcesError(
        f"s3://{bucket}/{key} already holds other bytes (SHA-256 "
        f"{remote['sha256'] or 'not recorded'}, not {sha256}); a published source "
        "is never replaced, so publish a new version"
    )


@dataclass
class PublishedSources:
    """What :func:`publish_sources` did."""

    manifest: dict
    manifest_key: str
    files_uploaded: int = 0
    bytes_total: int = 0
    bytes_uploaded: int = 0
    manifest_written: bool = False

    @property
    def packages(self) -> int:
        return len(self.manifest.get("packages") or ())

    def summary(self) -> str:
        return (
            f"{self.packages} packages, {self.bytes_total / 1e6:.1f} MB, "
            f"{self.files_uploaded} files ({self.bytes_uploaded / 1e6:.1f} MB) uploaded"
        )


def publish_sources(
    s3,
    bucket: str,
    prefix_and_version: str,
    spec: Spec,
    packages: Iterable[Package],
    cache_dir: Path,
    idp_version: str,
    fetch: Fetch | None = None,
    log: Callable[[str], None] = lambda _line: None,
    upload_extra: dict | None = None,
) -> PublishedSources:
    """Upload each of ``packages``' sources and the manifest; the manifest written.

    Every source is fetched and checked before anything is uploaded, so a publish
    whose sources are incomplete uploads none of them. ``upload_extra`` is merged
    into each upload's ``ExtraArgs`` (an ACL, for a bucket the publish makes public).
    """
    unique = {p.key: p for p in packages}
    chosen = sorted(unique.values(), key=lambda p: (p.name.lower(), p.version))
    paths = {p.key: materialize(p, Path(cache_dir), fetch) for p in chosen}
    extra = dict(upload_extra or {})
    key = f"{prefix_and_version}/{SOURCES_DIR}/{MANIFEST_NAME}"
    result = PublishedSources(manifest={}, manifest_key=key)
    for package in chosen:
        result.bytes_total += package.size
        file_key = f"{prefix_and_version}/{SOURCES_DIR}/{package.file_name}"
        if _present(s3, bucket, file_key, package.sha256):
            continue
        s3.upload_file(
            str(paths[package.key]),
            bucket,
            file_key,
            ExtraArgs={**extra, "Metadata": {"sha256": package.sha256}},
        )
        result.files_uploaded += 1
        result.bytes_uploaded += package.size
    document = manifest(spec, idp_version, chosen)
    body = manifest_body(document)
    digest = hashlib.sha256(body).hexdigest()
    # The manifest is derived from the spec and names content-addressed files, so a
    # re-publish of the version after a spec edit rewrites it; the files never are.
    if (_remote(s3, bucket, key) or {}).get("sha256") != digest:
        s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=body,
            ContentType="application/json",
            Metadata={"sha256": digest},
            **extra,
        )
        result.manifest_written = True
    result.manifest = document
    log(
        f"sources: {result.summary()} to s3://{bucket}/{prefix_and_version}/{SOURCES_DIR}/"
    )
    return result
