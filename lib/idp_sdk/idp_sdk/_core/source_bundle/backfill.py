# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Add the source bundle to a release that was published without one.

The bundle describes exactly what customers downloaded, so nothing is rebuilt:

1. The release's main template, ``<prefix>/idp-main_<version>.yaml``, is read
   anonymously, as a customer reads it, and the content-addressed image list it
   names (``<prefix>/<version>/images/manifests/sha256-<hex>.json``) is fetched and
   checked against the hash in its own name.
2. Every manifest, config and layer blob of every image is fetched anonymously by
   its digest into a cache, and its SHA-256 is checked against the digest. A blob
   already on disk (the cache, or a local layout given as a seed) is used when its
   bytes hash to the digest: the same bytes, not a rebuild.
3. The web UI lockfiles are read from the release's git tag (``v<version>``), the
   inputs the published UI bundle was built from.
4. The bundle is built by the same code as a publish (``build_bundle``).
5. Each open-source extension in the release's catalog
   (``<prefix>/<version>/config_library/catalog.json``) gets the same, from its own
   image records and UI lockfile, under ``<artifactPrefix>/<latestVersion>/source/``.

The upload writes only keys that do not exist yet, under ``.../source/`` of the
release and of each extension, with the release's ``public-read`` ACL. It refuses
to replace a key that holds other bytes, and it never writes outside ``source/``:
not the images, the templates or the catalog. ``dry_run`` does everything but the
upload and reports the plan.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import yaml
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import ClientError

from .bundle import (
    BUNDLE_SUBPREFIX,
    INDEX_NAME,
    Bundle,
    BundleUploadResult,
    build_bundle,
    bundle_prefix,
    upload_bundle,
)
from .errors import SourceBundleError

MANIFEST_KEY = re.compile(
    r"(?P<key>[\w./-]+/images/manifests/sha256-(?P<hex>[0-9a-f]{64})\.json)"
)
OSS_EXTENSIONS = "config_library/extensions-oss.yaml"


@dataclass
class Target:
    """One bundle to backfill: the release, or one of its extensions."""

    label: str
    prefix_and_version: str
    layout: Path
    lockfiles: List[Tuple[str, Path]]
    bundle: Optional[Bundle] = None
    plan_new: List[str] = field(default_factory=list)
    plan_present: List[str] = field(default_factory=list)
    plan_conflicts: List[str] = field(default_factory=list)
    upload: Optional[BundleUploadResult] = None


@dataclass
class BackfillReport:
    version: str
    bucket: str
    targets: List[Target]
    dry_run: bool

    @property
    def failures(self) -> List[str]:
        out = []
        for t in self.targets:
            out += [f"{t.label}: {f}" for f in (t.bundle.failures if t.bundle else [])]
            out += [
                f"{t.label}: {k} already exists with other bytes"
                for k in t.plan_conflicts
            ]
        return out

    def summary(self) -> str:
        lines = [
            f"{'Plan' if self.dry_run else 'Backfill'} for {self.version} in {self.bucket}:"
        ]
        for t in self.targets:
            size = t.bundle.bytes_total / 1e6 if t.bundle else 0
            lines.append(
                f"  {t.label}: {bundle_prefix(t.prefix_and_version)}/ - "
                f"{len(t.plan_new)} new keys, {len(t.plan_present)} already present, "
                f"{len(t.plan_conflicts)} conflicting ({size:.1f} MB in the bundle)"
            )
        for failure in self.failures:
            lines.append(f"  UNRESOLVED {failure}")
        return "\n".join(lines)


def anonymous_s3(region: str) -> Any:
    import boto3

    return boto3.client(
        "s3", region_name=region, config=Config(signature_version=UNSIGNED)
    )


def _get(s3: Any, bucket: str, key: str) -> bytes:
    try:
        return s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "")
        raise SourceBundleError(
            f"s3://{bucket}/{key} cannot be read anonymously ({code})"
        ) from None


def _exists(
    s3: Any, bucket: str, key: str
) -> Tuple[bool, Optional[str], Optional[int]]:
    """``(exists, sha256 metadata, size)``. Anonymous callers get 403 for a missing key."""
    try:
        head = s3.head_object(Bucket=bucket, Key=key)
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "")
        if code in ("404", "NoSuchKey", "NotFound", "403", "AccessDenied"):
            return False, None, None
        raise
    return True, (head.get("Metadata") or {}).get("sha256"), int(head["ContentLength"])


class BlobStore:
    """Blobs by digest; each is checked against its digest before it is used."""

    def __init__(self, directory: Path, seeds: List[Path]):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.seeds = [Path(s) for s in seeds]
        self.downloaded = 0
        self.reused = 0

    def path(self, hexd: str) -> Path:
        return self.dir / hexd

    def ensure(self, s3: Any, bucket: str, key: str, hexd: str) -> Path:
        target = self.path(hexd)
        if target.is_file() and _sha256(target) == hexd:
            self.reused += 1
            return target
        for seed in self.seeds:
            candidate = seed / hexd
            if candidate.is_file() and _sha256(candidate) == hexd:
                shutil.copyfile(candidate, target)
                self.reused += 1
                return target
        with tempfile.NamedTemporaryFile(dir=self.dir, delete=False) as out:
            try:
                body = s3.get_object(Bucket=bucket, Key=key)["Body"]
                for chunk in iter(lambda: body.read(1 << 20), b""):
                    out.write(chunk)
            except ClientError as error:
                out.close()
                os.unlink(out.name)
                raise SourceBundleError(
                    f"blob {key} cannot be read anonymously: {error}"
                ) from None
        if _sha256(Path(out.name)) != hexd:
            os.unlink(out.name)
            raise SourceBundleError(f"blob {key} does not hash to its digest")
        os.replace(out.name, target)
        self.downloaded += 1
        return target


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def published_layout(
    anon: Any, bucket: str, prefix: str, version: str, store: BlobStore, work: Path,
    log: Callable[[str], None],
) -> Tuple[Path, List[Dict[str, Any]]]:  # fmt: skip
    """The released layout, rebuilt from the bucket's own bytes, and its records."""
    template_key = f"{prefix}/idp-main_{version}.yaml"
    template = _get(anon, bucket, template_key).decode("utf-8", "replace")
    keys = {m.group("key"): m.group("hex") for m in MANIFEST_KEY.finditer(template)
            if m.group("key").startswith(f"{prefix}/{version}/images/")}  # fmt: skip
    if len(keys) != 1:
        raise SourceBundleError(
            f"{template_key} names {len(keys)} image lists, not one"
        )
    ((manifest_key, manifest_hex),) = keys.items()
    manifest = _get(anon, bucket, manifest_key)
    if hashlib.sha256(manifest).hexdigest() != manifest_hex:
        raise SourceBundleError(
            f"{manifest_key} does not hash to the SHA-256 in its name"
        )
    records = json.loads(manifest)["images"]
    layout = work / manifest_hex
    blobs = layout / "blobs" / "sha256"
    blobs.mkdir(parents=True, exist_ok=True)
    blob_prefix = f"{prefix}/{version}/images/blobs/sha256"
    for record in records:
        hexd = record["digest"].split(":", 1)[1]
        path = store.ensure(anon, bucket, f"{blob_prefix}/{hexd}", hexd)
        _link(path, blobs / hexd)
        image_manifest = json.loads(path.read_bytes())
        for descriptor in [image_manifest["config"], *image_manifest.get("layers", [])]:
            blob_hex = descriptor["digest"].split(":", 1)[1]
            _link(
                store.ensure(anon, bucket, f"{blob_prefix}/{blob_hex}", blob_hex),
                blobs / blob_hex,
            )
    (layout / "images.json").write_bytes(manifest)
    log(
        f"  {len(records)} images: {store.downloaded} blobs downloaded, {store.reused} verified from disk"
    )
    return layout, records


def _link(source: Path, target: Path) -> None:
    if target.exists():
        return
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)


def sub_layout(
    layout: Path, records: List[Dict[str, Any]], scope: str, work: Path
) -> Path:
    """A layout of the records keyed ``<scope>/...`` (one extension's images)."""
    chosen = [r for r in records if r["key"].startswith(f"{scope}/")]
    target = work / f"extension-{scope}"
    blobs = target / "blobs" / "sha256"
    blobs.mkdir(parents=True, exist_ok=True)
    for entry in (layout / "blobs" / "sha256").iterdir():
        _link(entry, blobs / entry.name)
    (target / "images.json").write_text(json.dumps({"images": chosen}))
    return target


def _git_show(source_dir: Path, tag: str, path: str) -> Optional[bytes]:
    result = subprocess.run(
        ["git", "-C", str(source_dir), "show", f"{tag}:{path}"],
        capture_output=True, check=False,
    )  # fmt: skip
    return result.stdout if result.returncode == 0 else None


def tagged_file(source_dir: Path, tag: str, path: str, work: Path) -> Optional[Path]:
    data = _git_show(source_dir, tag, path)
    if data is None:
        return None
    target = work / "tag" / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def tagged_lockfile(
    source_dir: Path, tag: str, path: str, work: Path
) -> Optional[Path]:
    """A lockfile at ``tag``, with every tarball it names by ``file:`` beside it."""
    lockfile = tagged_file(source_dir, tag, path, work)
    if lockfile is None:
        return None
    base = path.rsplit("/", 1)[0]
    packages = json.loads(lockfile.read_text()).get("packages", {})
    for entry in packages.values():
        resolved = str(entry.get("resolved") or "")
        if resolved.startswith("file:") and resolved.endswith(".tgz"):
            relative = resolved[len("file:") :]
            if relative.startswith("/") or ".." in relative.split("/"):
                raise SourceBundleError(
                    f"{tag}:{path} names {resolved} outside its directory"
                )
            if tagged_file(source_dir, tag, f"{base}/{relative}", work) is None:
                raise SourceBundleError(
                    f"{tag} has no {base}/{relative}, which {path} names"
                )
    return lockfile


def oss_extensions(source_dir: Path, tag: str) -> Dict[str, str]:
    """``{featureId: directory}`` of the bundled extensions at ``tag``."""
    listing = _git_show(source_dir, tag, OSS_EXTENSIONS)
    if listing is None:
        raise SourceBundleError(f"{tag} has no {OSS_EXTENSIONS}")
    out = {}
    for entry in (yaml.safe_load(listing) or {}).get("features") or []:
        directory = entry.get("path") if isinstance(entry, dict) else None
        if not directory:
            continue
        manifest = _git_show(source_dir, tag, f"{directory}/feature.yaml")
        if manifest is not None:
            feature_id = (yaml.safe_load(manifest) or {}).get("featureId")
            if feature_id:
                out[feature_id] = directory
    return out


def backfill(
    version: str,
    region: str,
    bucket: str,
    prefix: str,
    source_dir: Path,
    cache_dir: Path,
    *,
    dry_run: bool = True,
    s3: Any = None,
    anon: Any = None,
    seeds: Optional[List[Path]] = None,
    fetcher: Any = None,
    log: Callable[[str], None] = lambda _m: None,
) -> BackfillReport:
    """Plan, and unless ``dry_run`` upload, the source bundles of a published release."""
    prefix = prefix.strip("/")
    tag = f"v{version}"
    if _git_show(source_dir, tag, "VERSION") is None:
        raise SourceBundleError(
            f"{source_dir} has no tag {tag}; fetch the release tags first"
        )
    anon = anon or anonymous_s3(region)
    work = Path(cache_dir) / "backfill" / version
    store = BlobStore(Path(cache_dir) / "backfill" / "blobs", seeds or [])
    layout, records = published_layout(anon, bucket, prefix, version, store, work, log)
    lockfiles = []
    main_ui = tagged_lockfile(source_dir, tag, "src/ui/package-lock.json", work)
    if main_ui is None:
        raise SourceBundleError(f"{tag} has no src/ui/package-lock.json")
    lockfiles.append(("web UI", main_ui))
    targets = [Target("release", f"{prefix}/{version}", layout, lockfiles)]
    catalog = json.loads(
        _get(anon, bucket, f"{prefix}/{version}/config_library/catalog.json")
    )
    directories = oss_extensions(source_dir, tag)
    for entry in catalog.get("features", []):
        if entry.get("source") != "oss":
            continue  # a Marketplace extension is published from its own artifacts
        feature_id, base = (
            entry["featureId"],
            entry.get("artifactPrefix", "").strip("/"),
        )
        directory = directories.get(feature_id)
        ext_version = entry.get("latestVersion")
        if not directory or not base or not ext_version:
            raise SourceBundleError(
                f"the catalog's {feature_id} has no directory, artifact prefix or version at {tag}"
            )
        scope = directory.rsplit("/", 1)[-1]
        ui = tagged_lockfile(
            source_dir, tag, f"{directory}/feature-ui/package-lock.json", work
        )
        targets.append(Target(
            f"extension {feature_id} {ext_version}", f"{base}/{ext_version}",
            sub_layout(layout, records, scope, work),
            [(f"{feature_id} extension UI", ui)] if ui else [],
        ))  # fmt: skip
    planner = s3 or anon
    for target in targets:
        has_images = json.loads((target.layout / "images.json").read_text())["images"]
        target.bundle = build_bundle(
            target.layout if has_images else None, Path(cache_dir) / "source-bundle",
            ui_lockfiles=target.lockfiles, fetcher=fetcher, log=log,
        )  # fmt: skip
        root = bundle_prefix(target.prefix_and_version)
        planned = {f"{root}/{a.key}": a for a in target.bundle.unique().values()}
        index_sha = hashlib.sha256(target.bundle.index).hexdigest()
        for key, archive in sorted(planned.items()):
            exists, sha, size = _exists(planner, bucket, key)
            if not exists:
                target.plan_new.append(key)
            elif sha == archive.sha256 or (
                sha is None and size == archive.size and s3 is None
            ):
                target.plan_present.append(key)
            else:
                target.plan_conflicts.append(key)
        index_key = f"{root}/{INDEX_NAME}"
        exists, sha, _size = _exists(planner, bucket, index_key)
        (
            target.plan_new
            if not exists
            else target.plan_present
            if sha == index_sha
            else target.plan_conflicts
        ).append(index_key)
    report = BackfillReport(version, bucket, targets, dry_run)
    if dry_run:
        return report
    if report.failures:
        raise SourceBundleError(
            "nothing was uploaded:\n  - " + "\n  - ".join(report.failures)
        )
    if s3 is None:
        raise SourceBundleError("an upload needs a signed S3 client")
    for target in targets:
        assert target.bundle is not None
        target.upload = upload_bundle(
            s3,
            bucket,
            target.prefix_and_version,
            target.bundle,
            only_new=True,
            acl="public-read",
            log=log,
        )
        index_key = f"{bundle_prefix(target.prefix_and_version)}/{INDEX_NAME}"
        if not _exists(anon, bucket, index_key)[0]:
            raise SourceBundleError(
                f"{index_key} was uploaded but is not anonymously readable"
            )
    return report


__all__ = ["BUNDLE_SUBPREFIX", "BackfillReport", "BlobStore", "Target", "backfill"]
