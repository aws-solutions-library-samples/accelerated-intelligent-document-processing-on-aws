# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Add the third-party sources to a release that was published without them.

The sources describe exactly what customers downloaded, so nothing is rebuilt:

1. The release's main template, ``<prefix>/idp-main_<version>.yaml``, is read
   anonymously, as a customer reads it, and the content-addressed image list it
   names (``<prefix>/<version>/images/manifests/sha256-<hex>.json``) is fetched and
   checked against the hash in its own name.
2. Every manifest, config and layer blob of every image is fetched anonymously by
   its digest into a cache, and its SHA-256 is checked against the digest. A blob
   already on disk (the cache, or a local layout given as a seed) is used when its
   bytes hash to the digest: the same bytes, not a rebuild.
3. The images are checked against this checkout's ``third-party-sources.json``
   (with the components of their third-party inventory in the class whose source a
   release publishes, as a publish checks them, and the web UI's packages added
   from the release tag's UI lockfile),
   with the base images named by the release tag's ``images/base-images.lock.json``,
   as a publish checks them, except for the notice files, which the release's images
   predate: a component the spec does not list at the version found stops the
   backfill, naming the image.
4. Each open-source extension in the release's catalog
   (``<prefix>/<version>/config_library/catalog.json``) gets the same, from its own
   image records, under ``<artifactPrefix>/<latestVersion>/sources/``.

The upload writes only keys that do not exist yet, under ``.../sources/`` of the
release and of each extension, with the release's ``public-read`` ACL. It refuses
to replace a key that holds other bytes, and it never writes outside ``sources/``:
not the images, the templates or the catalog. ``dry_run`` does everything but the
upload and reports the plan. Each target also carries the UI lockfiles of the
release tag, for the third-party notice the backfill writes beside it
(``idp_sdk._core.third_party``).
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

from ..images.sources_spec import (
    MANIFEST_NAME,
    SOURCES_DIR,
    Package,
    SourcesError,
    load_spec,
)
from ..third_party.publishing import notice_keys
from . import collect, detect, release

MANIFEST_KEY = re.compile(
    r"(?P<key>[\w./-]+/images/manifests/sha256-(?P<hex>[0-9a-f]{64})\.json)"
)
OSS_EXTENSIONS = "config_library/extensions-oss.yaml"
LOCK_FILE = "images/base-images.lock.json"


@dataclass
class Target:
    """One ``sources/`` to backfill: the release's, or one of its extensions'."""

    label: str
    prefix_and_version: str
    layout: Path
    #: The release tag's UI lockfiles, for the third-party notice.
    lockfiles: List[Tuple[str, Path]] = field(default_factory=list)
    packages: List[Package] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)
    plan_new: List[str] = field(default_factory=list)
    plan_present: List[str] = field(default_factory=list)
    plan_conflicts: List[str] = field(default_factory=list)
    upload: Optional[collect.PublishedSources] = None
    #: For an extension: the key prefix its images have in the release's layout.
    scope: str = ""
    #: The two third-party notice files written beside ``sources/``.
    notice_keys: List[str] = field(default_factory=list)
    #: Notice keys that already exist: the notice step never replaces one.
    notice_conflicts: List[str] = field(default_factory=list)

    @property
    def bytes_total(self) -> int:
        return sum(p.size for p in self.packages)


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
            out += [f"{t.label}: {p}" for p in t.problems]
            out += [
                f"{t.label}: {k} already exists with other bytes"
                for k in t.plan_conflicts
            ]
            out += [
                f"{t.label}: the notice file {k} already exists, and the notice is "
                "never replaced"
                for k in t.notice_conflicts
            ]
        return out

    def summary(self) -> str:
        lines = [
            f"{'Plan' if self.dry_run else 'Backfill'} for {self.version} in {self.bucket}:"
        ]
        for t in self.targets:
            names = ", ".join(f"{p.name} {p.version}" for p in t.packages) or "none"
            lines.append(
                f"  {t.label}: {t.prefix_and_version}/{SOURCES_DIR}/ - "
                f"{len(t.plan_new)} new keys, {len(t.plan_present)} already present, "
                f"{len(t.plan_conflicts)} conflicting ({t.bytes_total / 1e6:.1f} MB; "
                f"{names})"
            )
            if t.notice_keys:
                lines.append(f"    notice: {', '.join(t.notice_keys)}")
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
        raise SourcesError(
            f"s3://{bucket}/{key} cannot be read anonymously ({code})"
        ) from None


def _exists(
    s3: Any, bucket: str, key: str
) -> Tuple[bool, Optional[str], Optional[int]]:
    """``(exists, sha256 metadata, size)``. Anonymous callers get 403 for a missing key.

    Reading 403 as absent can only overstate the plan: the upload's own check
    (``collect._remote``, signed) refuses to replace a key that holds other bytes.
    """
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
        if target.is_file() and collect.sha256_file(target) == hexd:
            self.reused += 1
            return target
        for seed in self.seeds:
            candidate = seed / hexd
            if candidate.is_file() and collect.sha256_file(candidate) == hexd:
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
                raise SourcesError(
                    f"blob {key} cannot be read anonymously: {error}"
                ) from None
        if collect.sha256_file(Path(out.name)) != hexd:
            os.unlink(out.name)
            raise SourcesError(f"blob {key} does not hash to its digest")
        os.replace(out.name, target)
        self.downloaded += 1
        return target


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
        raise SourcesError(f"{template_key} names {len(keys)} image lists, not one")
    ((manifest_key, manifest_hex),) = keys.items()
    manifest = _get(anon, bucket, manifest_key)
    if hashlib.sha256(manifest).hexdigest() != manifest_hex:
        raise SourcesError(f"{manifest_key} does not hash to the SHA-256 in its name")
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
        f"  {len(records)} images: {store.downloaded} blobs downloaded, "
        f"{store.reused} verified from disk"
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


def oss_extensions(source_dir: Path, tag: str) -> Dict[str, str]:
    """``{featureId: directory}`` of the bundled extensions at ``tag``."""
    listing = _git_show(source_dir, tag, OSS_EXTENSIONS)
    if listing is None:
        raise SourcesError(f"{tag} has no {OSS_EXTENSIONS}")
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


def _tagged_bases(source_dir: Path, tag: str) -> Dict[str, str]:
    """``{digest: lock entry name}`` of the base images the release was built from."""
    data = _git_show(source_dir, tag, LOCK_FILE)
    if data is None:
        raise SourcesError(f"{tag} has no {LOCK_FILE}")
    images = json.loads(data).get("images") or {}
    return {
        entry["digest"]: name for name, entry in images.items() if "digest" in entry
    }


#: What an unlisted component means in a backfill, where the spec is today's.
OLDER_RELEASE_HINT = (
    " (in a backfill this means the release's base images hold other components "
    "than this checkout's third-party-sources.json describes: do not edit the spec "
    "for an old release, because the publish checks today's images against it. A "
    "release whose base images no checkout's spec describes cannot be backfilled "
    "with this command)"
)

#: The endings of the spec-mismatch problems ``detect.check_images`` reports.
_SPEC_MISMATCH_ENDINGS = (
    "(python -m idp_sdk._core.sources pin --help)",
    "so remove it",
    "update or remove it",
)


def _for_an_older_release(problem: str) -> str:
    if problem.endswith(_SPEC_MISMATCH_ENDINGS):
        return problem + OLDER_RELEASE_HINT
    return problem


def _base_mismatches(spec, source_dir: Path, bases: Dict[str, str], tag: str) -> list:
    """A refusal for each group whose base image at ``tag`` is not the one this
    checkout's spec was pinned against: its sources are those of other images."""
    try:
        current = {name: ref for ref, name in release.base_names(source_dir).items()}
    except SourcesError as error:
        return [str(error)]
    tagged = {name: digest for digest, name in bases.items()}
    problems = []
    for group, info in sorted(spec.groups.items()):
        name = info.get("baseImage")
        if name in tagged and tagged[name] != current.get(name):
            problems.append(
                f"{tag} built the {group} images FROM {name} {tagged[name]}, and "
                f"this checkout's third-party-sources.json is pinned against "
                f"{current.get(name, 'no such image')}: its sources are those of other "
                "base images, so refuse. Run the backfill with --source-dir set to a "
                "checkout whose images/base-images.lock.json pins the release's base "
                "images"
            )
    return problems


def _web_ui_packages(spec, target: Target, source_dir: Path) -> List[Package]:
    """The web UI group's packages for the release's ``sources/``, after the tag's
    UI lockfile's components are checked against them (problems go to the target).

    The module graph of a released build was not recorded, so the lockfile's
    production packages stand for the bundle, as the backfill's notice reads them.
    """
    from ..third_party import webui

    group = spec.web_ui_group
    if group is None or not target.lockfiles:
        return []
    components: list = []
    for label, path in target.lockfiles:
        found, _texts = webui.lockfile_inventory(
            Path(path).parent,
            bundle=str(label),
            registry_ui_dir=Path(source_dir) / "src" / "ui",
        )
        for component in found:
            component.web_ui = True
        components += found
    target.problems += release.check_web_ui(spec, components)
    return spec.for_group(group, current=True)


def _notice_keys(prefix_and_version: str) -> List[str]:
    """The keys the third-party notice step writes beside ``sources/``."""
    return list(notice_keys(prefix_and_version))


def _version_of(target: Target) -> str:
    """The version a target's manifest records: the release's, or the extension's."""
    return target.prefix_and_version.rsplit("/", 1)[-1]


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
    fetch: Optional[collect.Fetch] = None,
    log: Callable[[str], None] = lambda _m: None,
    work_dir: Optional[Path] = None,
) -> BackfillReport:
    """Plan, and unless ``dry_run`` upload, the third-party sources of a release.

    The images are checked with the components of their third-party inventory in
    the class whose source a release publishes, as a publish checks them
    (``release.inventory_components``; ``work_dir`` is an image engine work
    directory whose Maven repository identifies the classes shaded into a jar). The
    release's own ``sources/`` gets what the images outside an extension's group
    hold and the web UI's packages, checked against the tag's lockfile; each
    extension's gets what its images hold. A group's completeness is checked over
    the whole release, not over one extension's images.
    """
    prefix = prefix.strip("/")
    tag = f"v{version}"
    if _git_show(source_dir, tag, "VERSION") is None:
        raise SourcesError(
            f"{source_dir} has no tag {tag}; fetch the release tags first"
        )
    spec = load_spec(source_dir)
    bases = _tagged_bases(source_dir, tag)
    anon = anon or anonymous_s3(region)
    work = Path(cache_dir) / "backfill" / version
    store = BlobStore(Path(cache_dir) / "backfill" / "blobs", seeds or [])
    layout, records = published_layout(anon, bucket, prefix, version, store, work, log)
    main_ui = tagged_file(source_dir, tag, "src/ui/package-lock.json", work)
    targets = [
        Target(
            "release",
            f"{prefix}/{version}",
            layout,
            [("web UI", main_ui)] if main_ui else [],
        )
    ]
    catalog = json.loads(
        _get(anon, bucket, f"{prefix}/{version}/config_library/catalog.json")
    )
    directories = oss_extensions(source_dir, tag)
    for entry in catalog.get("features", []):
        if entry.get("source") != "oss":
            continue  # a Marketplace extension is published from its own artifacts
        feature_id = entry["featureId"]
        base = entry.get("artifactPrefix", "").strip("/")
        directory = directories.get(feature_id)
        ext_version = entry.get("latestVersion")
        if not directory or not base or not ext_version:
            raise SourcesError(
                f"the catalog's {feature_id} has no directory, artifact prefix or "
                f"version at {tag}"
            )
        scope = directory.rsplit("/", 1)[-1]
        ui = tagged_file(
            source_dir, tag, f"{directory}/feature-ui/package-lock.json", work
        )
        targets.append(Target(
            f"extension {feature_id} {ext_version}", f"{base}/{ext_version}",
            sub_layout(layout, records, scope, work),
            [(f"{feature_id} extension UI", ui)] if ui else [],
            scope=scope,
        ))  # fmt: skip
    planner = s3 or anon
    scans = Path(cache_dir) / "sources" / "scans"
    derive = release.deriver(Path(cache_dir) / "sources" / "downloads", fetch)
    # The release's components in the class whose source a release publishes, from
    # its third-party inventory, read once; an extension's images are some of them.
    classes = detect.class_findings(
        release.inventory_components(
            source_dir, [layout], Path(cache_dir) / "sources", work_dir
        )
    )
    for target in targets:
        try:
            images = detect.layout_images(target.layout, spec, bases, scans, classes)
        except detect.ScanError as error:
            raise SourcesError(str(error)) from None
        whole = target.label == "release"
        target.problems = [
            _for_an_older_release(problem)
            for problem in detect.check_images(
                spec, images, notices=False, complete=whole
            )
        ]
        if target.label != "release" and not images:
            # An extension in the catalog whose images the release does not key
            # under its directory name would otherwise read as needing nothing.
            target.problems.append(
                f"the release holds no image keyed {target.scope}/, so this "
                "extension's images were not found"
            )
        if whole:
            # An extension's group's images are published in that extension's
            # sources/, as a publish does; the release's gets the rest, and the web
            # UI's packages once its lockfile's components are checked.
            images = [i for i in images if not spec.extension_of(i.group)]
        try:
            held = [p for i in images for p in release.image_packages(spec, i, derive)]
        except SourcesError as error:
            target.problems.append(str(error))
            held = []
        target.packages = list({p.key: p for p in held}.values())
        if whole:
            target.packages += _web_ui_packages(spec, target, source_dir)
        if not target.packages:
            continue
        root = f"{target.prefix_and_version}/{SOURCES_DIR}"
        for package in target.packages:
            key = f"{root}/{package.file_name}"
            exists, sha, _size = _exists(planner, bucket, key)
            if not exists:
                target.plan_new.append(key)
            elif sha == package.sha256:
                # Only the recorded SHA-256 proves the bytes: a key of the same size
                # with none is a conflict in the plan, as it is in the upload.
                target.plan_present.append(key)
            else:
                target.plan_conflicts.append(key)
        manifest_key = f"{root}/{MANIFEST_NAME}"
        body = collect.manifest_body(
            collect.manifest(spec, _version_of(target), target.packages)
        )
        exists, sha, _size = _exists(planner, bucket, manifest_key)
        (
            target.plan_new
            if not exists
            else target.plan_present
            if sha == hashlib.sha256(body).hexdigest()
            else target.plan_conflicts
        ).append(manifest_key)
    targets[0].problems[:0] = _base_mismatches(spec, source_dir, bases, tag)
    # Every key the run writes is planned before anything is written: the sources
    # above, and the notice files the notice step writes afterwards, so a notice
    # key that exists stops the run here rather than after the sources are up.
    for target in targets:
        target.notice_keys = _notice_keys(target.prefix_and_version)
        target.notice_conflicts = [
            key for key in target.notice_keys if _exists(planner, bucket, key)[0]
        ]
    report = BackfillReport(version, bucket, targets, dry_run)
    if dry_run:
        return report
    if report.failures:
        raise SourcesError(
            "nothing was uploaded:\n  - " + "\n  - ".join(report.failures)
        )
    if s3 is None:
        raise SourcesError("an upload needs a signed S3 client")
    downloads = Path(cache_dir) / "sources" / "downloads"
    # Every source is fetched and checked before the first upload.
    for target in targets:
        for package in target.packages:
            collect.materialize(package, downloads, fetch)
    for target in targets:
        if not target.packages:
            continue
        target.upload = collect.publish_sources(
            s3,
            bucket,
            target.prefix_and_version,
            spec,
            target.packages,
            downloads,
            _version_of(target),
            fetch=fetch,
            log=log,
            upload_extra={"ACL": "public-read"},
        )
        if not _exists(anon, bucket, target.upload.manifest_key)[0]:
            raise SourcesError(
                f"{target.upload.manifest_key} was uploaded but is not anonymously "
                "readable"
            )
    return report


__all__ = ["BackfillReport", "BlobStore", "Target", "backfill"]
