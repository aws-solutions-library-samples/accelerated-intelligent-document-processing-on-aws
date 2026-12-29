# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Build, check and upload the source bundle.

:func:`build_bundle` discovers the components (``discovery``), adds the npm
packages of the web UI lockfiles the publish builds from, resolves each to its
upstream source (``upstreams``), downloads and checks every file, and checks that
every class package of every jar is in one of the sources jars fetched for it. Any
component that cannot be completed is a failure, and every failure is named.

Downloads are cached by SHA-256 under ``<cache>/archives/sha256/`` and each
resolution under ``<cache>/resolved.json``, both keyed by content or by the
component's identity, which upstreams never reuse, so a re-run with nothing
changed makes no request at all.

:func:`upload_bundle` puts each file whose key does not hold the same bytes (by
the ``sha256`` metadata it writes), then ``index.json`` when it changed.
:func:`publish_for_layout` is the one entry point both ``idp-cli publish`` and the
extension publish call.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import tarfile
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from botocore.exceptions import ClientError

from .discovery import Component, Discovery, Listed, discover
from .errors import SourceBundleError
from .upstreams import Fetcher, NotFound, Source, SourceFile, Upstreams

BUNDLE_SUBPREFIX = "source"
INDEX_NAME = "index.json"
INDEX_SCHEMA_VERSION = 1
#: Raised when the meaning of a cached resolution changes.
RESOLUTION_CACHE_VERSION = 1
WORKERS = 8
UPLOAD_WORKERS = 8
SOURCE_SUFFIXES = (".java", ".kt", ".scala", ".groovy")


# --------------------------------------------------------------------------- #
# The caches
# --------------------------------------------------------------------------- #


class Cache:
    """Archives by SHA-256, the URL each came from, and resolutions by identity."""

    def __init__(self, directory: Path):
        self.dir = Path(directory)
        (self.dir / "archives" / "sha256").mkdir(parents=True, exist_ok=True)
        (self.dir / "archives" / "incoming").mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.urls: Dict[str, Dict[str, Any]] = self._load("urls.json")
        resolved = self._load("resolved.json")
        self.resolved: Dict[str, Any] = (
            resolved.get("entries", {})
            if resolved.get("version") == RESOLUTION_CACHE_VERSION
            else {}
        )

    def _load(self, name: str) -> Dict[str, Any]:
        try:
            return json.loads((self.dir / name).read_text())
        except (OSError, ValueError):
            return {}

    def path(self, sha256: str) -> Path:
        return self.dir / "archives" / "sha256" / sha256

    def lookup(self, url: str) -> Optional[Dict[str, Any]]:
        record = self.urls.get(url)
        if record and self.path(record["sha256"]).is_file():
            return record
        return None

    def record(self, url: str, record: Dict[str, Any]) -> None:
        with self._lock:
            self.urls[url] = record

    def resolution(self, comp: Component) -> Optional[Source]:
        data = self.resolved.get(json.dumps(comp.identity))
        return Source.from_json(data) if data else None

    def remember(self, comp: Component, source: Source) -> None:
        with self._lock:
            self.resolved[json.dumps(comp.identity)] = source.to_json()

    def save(self) -> None:
        for name, data in (
            ("urls.json", self.urls),
            (
                "resolved.json",
                {"version": RESOLUTION_CACHE_VERSION, "entries": self.resolved},
            ),
        ):
            tmp = self.dir / f"{name}.tmp"
            tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
            tmp.replace(self.dir / name)


def _digests(path: Path) -> Dict[str, str]:
    hashes = {
        name: hashlib.new(name) for name in ("sha1", "sha256", "sha384", "sha512")
    }
    with open(path, "rb") as handle:
        while chunk := handle.read(1 << 20):
            for h in hashes.values():
                h.update(chunk)
    return {name: h.hexdigest() for name, h in hashes.items()}


@dataclass
class Archive:
    """A verified file of a component's source, in the cache."""

    component: Component
    source: Source
    file: SourceFile
    path: Path
    sha256: str
    size: int
    fetched: bool

    @property
    def key(self) -> str:
        return f"{self.source.directory}/{self.file.filename}"


def fetch_file(
    comp: Component, source: Source, item: SourceFile, fetcher: Fetcher, cache: Cache
) -> Archive:
    record = cache.lookup(item.url)
    fetched = False
    if record is None and item.url.startswith("file:") and comp.kind == "npm-package":
        local = Path(item.url[len("file:") :])
        if not local.is_file():
            raise SourceBundleError(f"{comp.label()}: {local} does not exist")
        digests = _digests(local)
        target = cache.path(digests["sha256"])
        target.write_bytes(local.read_bytes())
        record = {
            "sha256": digests["sha256"],
            "digests": digests,
            "size": local.stat().st_size,
        }
        fetched = True
    if record is None:
        with tempfile.NamedTemporaryFile(
            dir=cache.dir / "archives" / "incoming", delete=False
        ) as out:
            try:
                fetcher.download(item.url, out)
            except NotFound:
                out.close()
                os.unlink(out.name)
                raise SourceBundleError(
                    f"{comp.label()}: {item.url} does not exist"
                ) from None
            except BaseException:
                out.close()
                os.unlink(out.name)
                raise
        digests = _digests(Path(out.name))
        record = {
            "sha256": digests["sha256"],
            "digests": digests,
            "size": os.path.getsize(out.name),
        }
        os.replace(out.name, cache.path(digests["sha256"]))
        fetched = True
    if item.checksum:
        algorithm, expected = item.checksum
        have = record["digests"].get(algorithm)
        if have != expected:
            raise SourceBundleError(
                f"{comp.label()}: {item.url} has {algorithm} {have}, but the upstream publishes {expected}"
            )
    path = cache.path(record["sha256"])
    if source.verify and source.verify[0] == "rpm-signature":
        _verify_rpm(comp, item.url, path)
    elif source.verify and source.verify[0] == "go-h1":
        from .binaries import go_dirhash

        try:
            have = go_dirhash(path.read_bytes())
        except (zipfile.BadZipFile, OSError) as error:
            raise SourceBundleError(
                f"{comp.label()}: {item.url} is not a module zip: {error}"
            ) from None
        if have != source.verify[1]:
            raise SourceBundleError(
                f"{comp.label()}: {item.url} hashes to {have}, but the binary records {source.verify[1]}"
            )
    elif source.verify:
        _verify_archive(comp, item.url, path, source.verify)
    cache.record(item.url, record)
    return Archive(comp, source, item, path, record["sha256"], record["size"], fetched)


def _verify_rpm(comp: Component, url: str, path: Path) -> None:
    """A source rpm counts only when the pinned Amazon Linux key signed its header."""
    from .openpgp import rsa_keys
    from .rpmheader import RpmError, verify_package
    from .upstreams import AL2023_KEY_FINGERPRINTS

    key_text = comp.details.get("rpmKey") or ""
    try:
        keys = rsa_keys(key_text, AL2023_KEY_FINGERPRINTS) if key_text else {}
    except (ValueError, IndexError) as error:
        raise SourceBundleError(
            f"{comp.label()}: the image's Amazon Linux key is unreadable: {error}"
        ) from None
    if not keys:
        raise SourceBundleError(
            f"{comp.label()}: the image carries no Amazon Linux key with the pinned fingerprint"
        )
    try:
        tags = verify_package(str(path), keys)
    except RpmError as error:
        raise SourceBundleError(f"{comp.label()}: {url}: {error}") from None
    if tags.get("license") and not comp.licence:
        comp.licence = tags["license"]


def _verify_archive(
    comp: Component, url: str, path: Path, check: Tuple[str, str]
) -> None:
    """The tag archive is the one asked for: its root, or its ``version.txt``."""
    how, expected = check
    try:
        with tarfile.open(path, mode="r:*") as tar:
            for member in tar:
                parts = member.name.split("/")
                if how == "tar-root":
                    if member.name == "pax_global_header":
                        continue
                    if not (member.name + "/").startswith(expected):
                        raise SourceBundleError(
                            f"{comp.label()}: {url} does not unpack under {expected}"
                        )
                    return
                if (
                    how == "version-txt"
                    and len(parts) == 2
                    and parts[1] == "version.txt"
                    and member.isfile()
                ):
                    handle = tar.extractfile(member)
                    inside = (
                        handle.read(256).decode("utf-8", "replace").strip()
                        if handle
                        else ""
                    )
                    if inside != expected:
                        raise SourceBundleError(
                            f"{comp.label()}: {url} holds version.txt {inside!r}, not {expected}"
                        )
                    return
    except tarfile.TarError as error:
        raise SourceBundleError(
            f"{comp.label()}: {url} is not a readable archive: {error}"
        ) from None
    raise SourceBundleError(
        f"{comp.label()}: {url} has no {'version.txt' if how == 'version-txt' else 'files'}"
    )


# --------------------------------------------------------------------------- #
# The UI's npm packages
# --------------------------------------------------------------------------- #


def npm_components(lockfiles: Sequence[Tuple[str, Path]]) -> List[Component]:
    """Every production package of each ``(label, package-lock.json)``.

    The lockfile is what ``npm ci`` installed and the bundler compiled from, so its
    production (non-dev) packages are a superset of those the minified bundle holds.
    """
    out: Dict[Tuple[str, str], Component] = {}
    for label, path in lockfiles:
        try:
            packages = json.loads(Path(path).read_text())["packages"]
        except (OSError, ValueError, KeyError) as error:
            raise SourceBundleError(
                f"cannot read the UI lockfile {path}: {error}"
            ) from None
        for location, entry in packages.items():
            if (
                not location
                or entry.get("dev")
                or entry.get("link")
                or "node_modules/" not in location
            ):
                continue
            name = entry.get("name") or location.rsplit("node_modules/", 1)[-1]
            version = entry.get("version", "")
            comp = out.get((name, version))
            if comp is None:
                licence = entry.get("license") or ""
                comp = out[(name, version)] = Component(
                    kind="npm-package", name=name, version=version, licence=licence,
                    details={"resolved": entry.get("resolved"), "integrity": entry.get("integrity"),
                             "lockfileDir": str(Path(path).parent)},
                )  # fmt: skip
            if label not in comp.images:
                comp.images.append(label)
            if location not in comp.found_at:
                comp.found_at.append(location)
    return sorted(out.values(), key=lambda c: c.identity)


def _npm_licence(path: Path) -> Optional[str]:
    """``license`` (or the old ``licenses``) of the tarball's ``package/package.json``."""
    try:
        with tarfile.open(path, mode="r:gz") as tar:
            for member in tar:
                if (
                    member.name.count("/") == 1
                    and member.name.endswith("/package.json")
                    and member.isfile()
                ):
                    handle = tar.extractfile(member)
                    data = json.loads(handle.read() if handle else b"{}")
                    licence = data.get("license") or data.get("licenses")
                    if isinstance(licence, dict):
                        licence = licence.get("type")
                    if isinstance(licence, list):
                        licence = " OR ".join(
                            str(x.get("type") if isinstance(x, dict) else x)
                            for x in licence
                        )
                    return str(licence) if licence else None
    except (tarfile.TarError, ValueError, OSError):
        return None
    return None


# --------------------------------------------------------------------------- #
# The bundle
# --------------------------------------------------------------------------- #


@dataclass
class Bundle:
    archives: List[Archive]
    index: bytes
    failures: List[str] = field(default_factory=list)
    components: List[Component] = field(default_factory=list)
    listed: List[Listed] = field(default_factory=list)

    @property
    def bytes_total(self) -> int:
        return sum(a.size for a in self.unique().values())

    def unique(self) -> Dict[str, Archive]:
        return {a.key: a for a in self.archives}

    def counts(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for comp in {a.component.identity: a.component for a in self.archives}.values():
            out[comp.kind] = out.get(comp.kind, 0) + 1
        return dict(sorted(out.items()))

    def sizes(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for a in self.unique().values():
            out[a.component.kind] = out.get(a.component.kind, 0) + a.size
        return dict(sorted(out.items()))


def build_bundle(
    layout_dir: Optional[Path],
    cache_dir: Path,
    *,
    ui_lockfiles: Sequence[Tuple[str, Path]] = (),
    fetcher: Optional[Fetcher] = None,
    python_index_url: Optional[str] = None,
    maven_repository: Optional[str] = None,
    npm_registry: Optional[str] = None,
    workers: int = WORKERS,
    log: Callable[[str], None] = lambda _m: None,
) -> Bundle:
    """Every component's source, fetched and checked; failures are collected, not raised."""
    fetcher = fetcher or Fetcher()
    cache = Cache(Path(cache_dir))
    discovery = (
        discover(layout_dir, cache_dir, workers=workers, log=log)
        if layout_dir is not None
        else Discovery([], [], [])
    )
    components = discovery.components + npm_components(ui_lockfiles)
    upstreams = Upstreams(fetcher, python_index_url, maven_repository, npm_registry)
    failures: List[str] = []
    archives: List[Archive] = []
    accounted: List[Archive] = []
    listed_extra: List[Listed] = []
    lock = threading.Lock()

    def one(comp: Component) -> None:
        try:
            source = cache.resolution(comp)
            if source is None:
                source = upstreams.resolve(comp)
            got = [
                fetch_file(comp, source, item, fetcher, cache) for item in source.files
            ]
            cache.remember(comp, source)
        except SourceBundleError as error:
            with lock:
                failures.append(str(error))
            return
        if source.licence and not comp.licence:
            comp.licence = source.licence
        if not source.files and not source.details.get("packagesFrom"):
            # Identified, and its licence asks for no source: listed for the notice.
            with lock:
                listed_extra.append(Listed(f"{comp.name} {comp.version}", comp.licence,
                                           list(comp.images), list(comp.found_at)))  # fmt: skip
            return
        packages_from = source.details.get("packagesFrom")
        if packages_from:
            item = SourceFile(
                packages_from["url"],
                packages_from["filename"],
                tuple(packages_from["checksum"]),
            )  # type: ignore[arg-type]
            try:
                binary = fetch_file(
                    comp, Source("maven-binary", [item]), item, fetcher, cache
                )
            except SourceBundleError as error:
                with lock:
                    failures.append(str(error))
                return
            with lock:
                accounted.append(binary)
                listed_extra.append(Listed(comp.name + ":" + (comp.version or ""), comp.licence,
                                           list(comp.images), list(comp.found_at),
                                           "no sources jar is published; the licence asks for none"))  # fmt: skip
        comp.details.update(source.details)
        if comp.kind == "npm-package" and not comp.licence:
            comp.licence = _npm_licence(got[0].path) or ""
        if not comp.licence:
            with lock:
                failures.append(
                    f"{comp.label()}: no licence is declared by the component or by its upstream"
                )
        with lock:
            archives.extend(got)

    started = time.time()
    with concurrent.futures.ThreadPoolExecutor(max(1, workers)) as pool:
        list(pool.map(one, components))
    cache.save()
    log(
        f"  resolved and fetched {len(components)} components in {time.time() - started:.0f}s"
    )
    failures += check_jar_packages(discovery, archives + accounted)
    listed = sorted(discovery.listed + listed_extra, key=lambda e: (e.name, e.licence))
    keyed: Dict[str, str] = {}
    for archive in archives:
        if keyed.setdefault(archive.key, archive.sha256) != archive.sha256:
            failures.append(f"two different files would be published as {archive.key}")
    manifest = Path(layout_dir) / "images.json" if layout_dir is not None else None
    manifest_sha = (
        hashlib.sha256(manifest.read_bytes()).hexdigest()
        if manifest and manifest.is_file()
        else None
    )
    index = render_index(archives, listed, manifest_sha)
    return Bundle(archives, index, sorted(failures), components, listed)


def check_jar_packages(discovery: Discovery, archives: Iterable[Archive]) -> List[str]:
    """Each jar's class packages must all be in the sources jars fetched for it."""
    by_coordinate: Dict[str, List[Path]] = {}
    from .discovery import RELOCATED_PACKAGES

    for a in archives:
        if a.component.kind == "maven-artifact":
            coordinate = (
                a.source.details.get("coordinate")
                or f"{a.component.name}:{a.component.version}"
            )
            by_coordinate.setdefault(coordinate, []).append(a.path)
            by_coordinate.setdefault(
                f"{a.component.name}:{a.component.version}", []
            ).append(a.path)
    failures = []
    for jar in discovery.jars:
        if not jar.coordinates:
            continue  # named by a rule, with what it embeds stated there
        covered: set = set()
        for coordinate in jar.coordinates:
            for path in by_coordinate.get(coordinate, []):
                try:
                    names = zipfile.ZipFile(path).namelist()
                except zipfile.BadZipFile:
                    continue
                covered |= {
                    n.rsplit("/", 1)[0]
                    for n in names
                    if n.endswith((*SOURCE_SUFFIXES, ".class")) and "/" in n
                }
        own_prefix = (
            jar.own.split(":", 1)[0].replace(".", "/") + "/" if jar.own else None
        )
        missing = [
            p for p in jar.packages
            if p not in covered and not (own_prefix and (p + "/").startswith(own_prefix))
            and not any((p + "/").startswith(prefix) for prefix, _project, _licence in RELOCATED_PACKAGES)
        ]  # fmt: skip
        if missing:
            shown = ", ".join(missing[:8]) + (
                f" and {len(missing) - 8} more" if len(missing) > 8 else ""
            )
            failures.append(
                f"{jar.path} (in {', '.join(jar.images[:3])}): {len(missing)} class packages "
                f"are in no sources jar of its {len(jar.coordinates)} Maven coordinates: {shown}"
            )
    return failures


def render_index(
    archives: Iterable[Archive], listed: Iterable[Listed], manifest_sha: Optional[str]
) -> bytes:
    """``index.json``: deterministic, so an unchanged bundle renders the same bytes."""
    grouped: Dict[Tuple[str, str, str], List[Archive]] = {}
    for a in archives:
        grouped.setdefault(a.component.identity, []).append(a)
    entries = []
    for identity in sorted(grouped):
        files = sorted(grouped[identity], key=lambda a: a.key)
        c = files[0].component
        entries.append({
            "kind": c.kind,
            "component": c.name,
            "version": c.version,
            "licence": c.licence,
            "images": c.images,
            "foundAt": c.found_at[:20],
            **({"details": {k: v for k, v in sorted(c.details.items()) if k not in ("resolved", "integrity", "rpmKey", "lockfileDir")}}
               if c.details else {}),
            "source": [
                {
                    "key": f"{BUNDLE_SUBPREFIX}/{a.key}",
                    "upstreamUrl": a.file.url,
                    "sha256": a.sha256,
                    "size": a.size,
                    "upstreamChecksum": (
                        {"algorithm": a.file.checksum[0], "value": a.file.checksum[1]}
                        if a.file.checksum else None
                    ),
                }
                for a in files
            ],
        })  # fmt: skip
    document = {
        "schemaVersion": INDEX_SCHEMA_VERSION,
        "about": (
            "The source of the third-party components this release redistributes "
            "whose licences ask for it, offer a choice of licences, or carry an "
            "exception, published beside the release. Each entry names the "
            "component, its licence, the images (or web UI) that carry it, where it "
            "was found, and its source files under this prefix with their SHA-256 "
            "and the upstream each was fetched from. noSourceRequired lists the "
            "components identified without package metadata whose licences need no "
            "source."
        ),
        "imagesJsonSha256": manifest_sha,
        "components": entries,
        "noSourceRequired": [
            {
                "component": e.name,
                "licence": e.licence,
                "images": e.images,
                "foundAt": e.found_at[:20],
                **({"note": e.note} if e.note else {}),
            }
            for e in listed
        ],  # fmt: skip
    }
    return (json.dumps(document, indent=1) + "\n").encode()


# --------------------------------------------------------------------------- #
# Upload
# --------------------------------------------------------------------------- #


def bundle_prefix(prefix_and_version: str) -> str:
    return f"{prefix_and_version.strip('/')}/{BUNDLE_SUBPREFIX}"


@dataclass
class BundleUploadResult:
    prefix: str
    index_key: str
    components: int = 0
    counts: Dict[str, int] = field(default_factory=dict)
    files_total: int = 0
    files_uploaded: int = 0
    bytes_total: int = 0
    bytes_uploaded: int = 0
    index_uploaded: bool = False
    uploaded_keys: List[str] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"{self.components} components, {self.files_uploaded} of {self.files_total} "
            f"files uploaded ({self.bytes_uploaded / 1e6:.1f} of {self.bytes_total / 1e6:.1f} MB), "
            f"{self.index_key} {'uploaded' if self.index_uploaded else 'unchanged'}"
        )


def _head(s3: Any, bucket: str, key: str) -> Tuple[Optional[int], Optional[str]]:
    try:
        head = s3.head_object(Bucket=bucket, Key=key)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code", "") in (
            "404",
            "NoSuchKey",
            "NotFound",
        ):
            return None, None
        raise
    return int(head["ContentLength"]), (head.get("Metadata") or {}).get("sha256")


CONTENT_TYPES = {".jar": "application/java-archive", ".zip": "application/zip",
                 ".gz": "application/gzip", ".tgz": "application/gzip",
                 ".xz": "application/x-xz", ".bz2": "application/x-bzip2",
                 ".dsc": "text/plain"}  # fmt: skip


def upload_bundle(
    s3: Any,
    bucket: str,
    prefix_and_version: str,
    bundle: Bundle,
    *,
    workers: int = UPLOAD_WORKERS,
    transfer_config: Any = None,
    only_new: bool = False,
    acl: Optional[str] = None,
    log: Callable[[str], None] = lambda _m: None,
) -> BundleUploadResult:
    """Upload each file that changed, then ``index.json`` if it changed.

    With ``only_new`` a key that already exists is never written: one holding the
    same bytes is left as it is, and one holding other bytes is refused.
    """
    if bundle.failures:
        raise SourceBundleError(
            "the bundle is incomplete:\n  - " + "\n  - ".join(bundle.failures)
        )
    prefix = bundle_prefix(prefix_and_version)
    unique = bundle.unique()
    result = BundleUploadResult(
        prefix=prefix, index_key=f"{prefix}/{INDEX_NAME}",
        components=len({a.component.identity for a in bundle.archives}), counts=bundle.counts(),
        files_total=len(unique), bytes_total=bundle.bytes_total,
    )  # fmt: skip

    def put(archive: Archive) -> Optional[Tuple[str, int]]:
        key = f"{prefix}/{archive.key}"
        size, sha = _head(s3, bucket, key)
        if size == archive.size and sha == archive.sha256:
            return None
        if only_new and size is not None:
            raise SourceBundleError(
                f"{key} already exists with other bytes; it is not overwritten"
            )
        options: Dict[str, Any] = {
            "ExtraArgs": {
                "ContentType": CONTENT_TYPES.get(
                    os.path.splitext(archive.key)[1], "application/octet-stream"
                ),
                "Metadata": {"sha256": archive.sha256},
                **({"ACL": acl} if acl else {}),
            }
        }
        if transfer_config is not None:
            options["Config"] = transfer_config
        s3.upload_file(str(archive.path), bucket, key, **options)
        return key, archive.size

    ordered = sorted(unique.values(), key=lambda a: (-a.size, a.key))
    with concurrent.futures.ThreadPoolExecutor(max(1, workers)) as pool:
        for done in pool.map(put, ordered):
            if done:
                result.files_uploaded += 1
                result.bytes_uploaded += done[1]
                result.uploaded_keys.append(done[0])
                log(f"  uploaded {done[0]} ({done[1] / 1e6:.1f} MB)")
    index_sha = hashlib.sha256(bundle.index).hexdigest()
    size, sha = _head(s3, bucket, result.index_key)
    if sha != index_sha:
        if only_new and size is not None:
            raise SourceBundleError(
                f"{result.index_key} already exists with other bytes; it is not overwritten"
            )
        s3.put_object(Bucket=bucket, Key=result.index_key, Body=bundle.index,
                      ContentType="application/json", Metadata={"sha256": index_sha},
                      **({"ACL": acl} if acl else {}))  # fmt: skip
        result.index_uploaded = True
        result.uploaded_keys.append(result.index_key)
    return result


# --------------------------------------------------------------------------- #
# The switch, and the one entry point both publishes call
# --------------------------------------------------------------------------- #

#: ``--source-bundle on|off``. Unset means on: every publish carries the bundle,
#: and a developer publish turns it off explicitly.
MODES = ("on", "off")


def bundle_enabled(mode: Optional[str]) -> bool:
    if mode is None:
        return True
    if mode not in MODES:
        raise SourceBundleError(f"--source-bundle must be on or off, not {mode!r}")
    return mode == "on"


def publish_for_layout(
    s3: Any,
    bucket: str,
    prefix_and_version: str,
    layout_dir: Optional[Path],
    cache_dir: Path,
    *,
    ui_lockfiles: Sequence[Tuple[str, Path]] = (),
    settings: Any = None,
    transfer_config: Any = None,
    fetcher: Optional[Fetcher] = None,
    log: Callable[[str], None] = lambda _m: None,
) -> BundleUploadResult:
    """Build the bundle of ``layout_dir`` (and the UI lockfiles) and upload it.

    Raises :class:`SourceBundleError` naming every component whose source could
    not be found or checked; nothing is uploaded then.
    """
    bundle = build_bundle(
        layout_dir,
        cache_dir,
        ui_lockfiles=ui_lockfiles,
        fetcher=fetcher,
        python_index_url=getattr(settings, "python_index_url", None),
        maven_repository=getattr(settings, "maven_mirror_url", None),
        npm_registry=getattr(settings, "npm_registry", None),
        log=log,
    )
    return upload_bundle(
        s3, bucket, prefix_and_version, bundle, transfer_config=transfer_config, log=log
    )
