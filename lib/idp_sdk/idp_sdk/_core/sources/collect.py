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
"""

from __future__ import annotations

import email.utils
import hashlib
import json
import random
import shutil
import tarfile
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
