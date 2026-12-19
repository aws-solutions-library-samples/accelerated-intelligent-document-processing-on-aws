# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Publish the image layout, and stamp the image digests into the templates.

The publish builds every Lambda image into one local OCI layout
(``.aws-sam/images/oci``, see ``idp_sdk/_core/images/store.py``). This module does
the three things the publisher then does with it:

Upload
    :func:`upload_layout` copies the layout to ``<prefix>/<version>/images/`` of the
    artifacts bucket, which is where a stack's image bootstrap reads it. Blobs are
    content-addressed and immutable by name, so a blob whose key already exists with
    the same size is skipped without being read. The image list goes up twice, after
    every blob, so a reader never sees a list whose blobs are missing: first as
    ``.../images/manifests/sha256-<hex>.json``, named by the SHA-256 of its own bytes,
    then as ``.../images/images.json``. ``ManifestKey`` names the content-addressed
    copy. A re-publish of the same version replaces ``images.json`` but can never
    give the content-addressed key other bytes, so a stack deploying the earlier
    publish, and the ``OldResourceProperties`` its garbage collection reads, still
    find the list they were stamped with. Each manifest object is rewritten only
    when its bytes changed, so a re-run with nothing changed uploads nothing. With
    ``manifests_only`` (the publish pushes the images to a repository the customer
    owns instead), only the two image lists and the manifest blobs go to S3, which
    is all a stack in verify mode reads.

Stamp
    Every function image is named in its template as
    ``${ImageRepositoryUri}@<IMAGE_DIGEST:<key>>``, and a few descriptions carry the
    same token so that a new image changes them too. :func:`stamp_image_digests`
    replaces each token with the image's manifest digest from ``images.json`` and
    refuses a token that names no built image. A feature template's keys are local
    to the feature; their ``images.json`` key is ``<feature directory>/<key>``
    (``idp_sdk/_core/images/inventory.py``), which is what ``scope`` adds.

Refuse
    :func:`unresolved_tokens` finds any publish token still in a text:
    ``<IMAGE_DIGEST:...>``, any ``<..._TOKEN>``, and the bare ``<VERSION>``,
    ``<BUILD_DATE_TIME>`` and ``<PUBLIC_SAMPLE_UDOP_MODEL>``. The publisher runs it
    on every template it uploads, and refuses the upload, because a template with
    a token left in it deploys a function CloudFormation cannot create or a value
    that names nothing.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from botocore.exceptions import ClientError

IMAGES_MANIFEST = "images.json"
#: Where the content-addressed copies of the image list sit in the layout; the
#: bootstrap reads the name back with ``oci_ecr.split_manifest_key``.
CONTENT_MANIFEST_DIR = "manifests"
#: The layout's place under the release prefix (``<prefix>/<version>``).
LAYOUT_SUBPREFIX = "images"
#: Concurrent blob uploads. Each runs its own multipart transfer.
UPLOAD_WORKERS = 16

#: ``<IMAGE_DIGEST:<key>>``, the key spelled as ``scripts/image_inventory.py`` allows.
DIGEST_TOKEN = re.compile(r"<IMAGE_DIGEST:(?P<key>[a-z0-9][a-z0-9._-]*)>")
#: Any publish token a template can still hold after substitution.
UNRESOLVED_TOKEN = re.compile(
    r"<IMAGE_DIGEST:[^>\s]*>"
    r"|<[A-Za-z0-9_]*_TOKEN>"
    r"|<(?:VERSION|BUILD_DATE_TIME|PUBLIC_SAMPLE_UDOP_MODEL)>"
)
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


class ImagePublishError(Exception):
    """The layout cannot be published, or a template cannot be stamped."""


class UnresolvedTokenError(ImagePublishError):
    """A template still holds a publish token."""


# --------------------------------------------------------------------------- #
# images.json
# --------------------------------------------------------------------------- #


def manifest_key(prefix_and_version: str) -> str:
    """The key of the published ``images.json``, which a re-publish replaces."""
    return f"{layout_prefix(prefix_and_version)}/{IMAGES_MANIFEST}"


def content_manifest_key(prefix_and_version: str, sha256_hex: str) -> str:
    """The content-addressed key of an image list: what ``ManifestKey`` names.

    ``<prefix>/<version>/images/manifests/sha256-<hex>.json``. It stays under the
    layout prefix, which the bootstrap role may read (``<prefix>/*/images/*``).
    """
    hex_digest = sha256_hex.split(":", 1)[-1].lower()
    if not re.fullmatch(r"[0-9a-f]{64}", hex_digest):
        raise ImagePublishError(f"{sha256_hex!r} is not a SHA-256")
    return (
        f"{layout_prefix(prefix_and_version)}/{CONTENT_MANIFEST_DIR}/"
        f"sha256-{hex_digest}.json"
    )


def layout_prefix(prefix_and_version: str) -> str:
    return f"{prefix_and_version.strip('/')}/{LAYOUT_SUBPREFIX}"


def read_records(layout_dir: Path) -> List[Dict[str, Any]]:
    """The image records of the layout's ``images.json``."""
    path = Path(layout_dir) / IMAGES_MANIFEST
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ImagePublishError(f"cannot read {path}: {error}") from None
    images = data.get("images") if isinstance(data, dict) else None
    if not isinstance(images, list):
        raise ImagePublishError(f"{path} has no image list")
    return images


def image_digests(records: Iterable[Dict[str, Any]]) -> Dict[str, str]:
    """``{key: manifest digest}``, refusing a malformed or repeated record."""
    digests: Dict[str, str] = {}
    for record in records:
        key, digest = record.get("key"), record.get("digest")
        if not isinstance(key, str) or not key:
            raise ImagePublishError(f"an images.json record has no key: {record!r}")
        if not isinstance(digest, str) or not _DIGEST.match(digest):
            raise ImagePublishError(f"image {key} has no sha256 digest: {digest!r}")
        if key in digests:
            raise ImagePublishError(f"images.json lists image {key} twice")
        digests[key] = digest
    return digests


def file_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# --------------------------------------------------------------------------- #
# Stamping and the token gate
# --------------------------------------------------------------------------- #


def scoped_key(key: str, scope: Optional[str]) -> str:
    """The ``images.json`` key of a template's ``key`` (``<scope>/<key>`` for a feature)."""
    return f"{scope}/{key}" if scope else key


def stamp_image_digests(
    text: str,
    digests: Dict[str, str],
    *,
    scope: Optional[str] = None,
    where: str = "template",
) -> Tuple[str, Set[str]]:
    """``text`` with every ``<IMAGE_DIGEST:key>`` replaced, and the keys it used.

    Refuses, naming every one, a token whose image ``digests`` does not hold: a
    function whose ``ImageUri`` names no image cannot be created.
    """
    used: Set[str] = set()
    missing: Set[str] = set()

    def replace(match: "re.Match[str]") -> str:
        key = scoped_key(match.group("key"), scope)
        digest = digests.get(key)
        if digest is None:
            missing.add(key)
            return match.group(0)
        used.add(key)
        return digest

    stamped = DIGEST_TOKEN.sub(replace, text)
    if missing:
        raise ImagePublishError(
            f"{where} names images this publish did not build: "
            f"{', '.join(sorted(missing))}"
        )
    return stamped, used


def unresolved_tokens(text: str) -> List[str]:
    """Every distinct publish token still in ``text``, sorted."""
    return sorted(set(UNRESOLVED_TOKEN.findall(text)))


def refuse_unresolved_tokens(text: str, where: str) -> None:
    found = unresolved_tokens(text)
    if found:
        shown = ", ".join(found[:10])
        more = f" and {len(found) - 10} more" if len(found) > 10 else ""
        raise UnresolvedTokenError(
            f"{where} still holds publish tokens, so it is not uploaded: {shown}{more}"
        )


def refuse_unresolved_tokens_in_file(path: Path, where: Optional[str] = None) -> None:
    refuse_unresolved_tokens(
        Path(path).read_text(encoding="utf-8", errors="replace"), where or str(path)
    )


def unused_images(digests: Dict[str, str], stamped: Iterable[str]) -> List[str]:
    """The built images no stamped template names, sorted."""
    return sorted(set(digests) - set(stamped))


# --------------------------------------------------------------------------- #
# An extension template's image bootstrap
# --------------------------------------------------------------------------- #

#: The inline bootstrap code's token (``image_bootstrap_inline.PLACEHOLDER``).
BOOTSTRAP_CODE_TOKEN = "<IMAGE_BOOTSTRAP_CODE_TOKEN>"


def bake_bootstrap_tokens(
    text: str,
    *,
    code: Optional[str],
    manifest_key: str,
    manifest_sha256: str,
    bucket: str,
    prefix: str,
) -> str:
    """``text`` (an extension template) with its image bootstrap's tokens set.

    ``code`` is the inline bootstrap code as one YAML double-quoted scalar
    (``image_bootstrap_inline.yaml_scalar``). The template has been through ``sam
    package`` by now, which may quote a value, so the code token is replaced
    together with any quotes around it. ``manifest_key`` and ``manifest_sha256``
    name the uploaded image list (empty when the publish built no image). ``bucket``
    and ``prefix`` fill ``<ARTIFACT_BUCKET_TOKEN>`` and
    ``<PUBLIC_ARTIFACTS_PREFIX_TOKEN>``, which the bootstrap role's read grant is
    written with (``<bucket>/<prefix>/*/images/*``), so ``prefix`` must be the part
    of the layout's key above ``<version>/images/``.

    ``idp-cli publish`` (``IDPPublisher.bake_feature_bootstrap``, for the bundled
    extensions) and ``idp-feature-cli publish`` (``extension_images``, for any other)
    both bake through here.
    """
    if code is not None:
        token = re.escape(BOOTSTRAP_CODE_TOKEN)
        text = re.sub(rf"'{token}'|\"{token}\"|{token}", lambda _m: code, text)
    for token, value in (
        ("<IMAGES_MANIFEST_KEY_TOKEN>", manifest_key),
        ("<IMAGES_MANIFEST_SHA256_TOKEN>", manifest_sha256),
        ("<ARTIFACT_BUCKET_TOKEN>", bucket),
        ("<PUBLIC_ARTIFACTS_PREFIX_TOKEN>", prefix),
    ):
        text = text.replace(token, value)
    return text


#: Set to 1 (or true/yes) to leave the dockerfile-recipe images out of the build.
SKIP_DOCKERFILE_IMAGES_VARIABLE = "IDP_SKIP_DOCKERFILE_IMAGES"


def dockerfile_images_skipped(environ: Mapping[str, str]) -> bool:
    """Whether ``IDP_SKIP_DOCKERFILE_IMAGES`` asks to leave those images out."""
    value = (environ.get(SKIP_DOCKERFILE_IMAGES_VARIABLE) or "").strip().lower()
    return value in ("1", "true", "yes", "y", "on")


# --------------------------------------------------------------------------- #
# Upload
# --------------------------------------------------------------------------- #


@dataclass
class LayoutUploadResult:
    """What :func:`upload_layout` did.

    ``manifest_key`` is the content-addressed copy of the image list, which the
    templates' ``ManifestKey`` names; ``images_json_key`` is the plain
    ``images.json`` beside it. ``manifest_uploaded`` and
    ``content_manifest_uploaded`` say which of the two this run wrote.
    """

    prefix: str
    manifest_key: str
    manifest_sha256: str
    images_json_key: str = ""
    images: int = 0
    blobs_total: int = 0
    blobs_uploaded: int = 0
    bytes_total: int = 0
    bytes_uploaded: int = 0
    manifest_uploaded: bool = False
    content_manifest_uploaded: bool = False
    manifests_only: bool = False
    uploaded_keys: List[str] = field(default_factory=list)

    def summary(self) -> str:
        what = "manifests" if self.manifests_only else "blobs"
        return (
            f"{self.images} images, {self.blobs_uploaded} of {self.blobs_total} "
            f"{what} uploaded ({self.bytes_uploaded / 1e6:.1f} of "
            f"{self.bytes_total / 1e6:.1f} MB), images.json "
            f"{'uploaded' if self.manifest_uploaded else 'unchanged'}, "
            f"{self.manifest_key} "
            f"{'uploaded' if self.content_manifest_uploaded else 'unchanged'}"
        )


def layout_blobs(
    layout_dir: Path, records: Iterable[Dict[str, Any]], manifests_only: bool = False
) -> Dict[str, int]:
    """``{digest: size}`` of every blob the records' images need from the layout.

    Read from each manifest blob, never from the records, and refused when a blob
    is missing: an upload that skipped it would publish an image no stack can copy.
    """
    blob_dir = Path(layout_dir) / "blobs" / "sha256"
    blobs: Dict[str, int] = {}

    def size_of(digest: str, what: str) -> int:
        path = blob_dir / digest.split(":", 1)[-1]
        if not path.is_file():
            raise ImagePublishError(f"{what} {digest} is missing from {layout_dir}")
        return path.stat().st_size

    for record in records:
        digest = record["digest"]
        blobs[digest] = size_of(digest, f"the manifest of image {record['key']}")
        if manifests_only:
            continue
        manifest = json.loads((blob_dir / digest.split(":", 1)[-1]).read_bytes())
        for blob in [manifest["config"], *manifest.get("layers", [])]:
            blobs[blob["digest"]] = size_of(
                blob["digest"], f"a blob of image {record['key']}"
            )
    return blobs


def _object_size(s3: Any, bucket: str, key: str) -> Optional[int]:
    """The size of ``key``, or ``None`` when it does not exist."""
    try:
        return int(s3.head_object(Bucket=bucket, Key=key)["ContentLength"])
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "")
        if code in ("404", "NoSuchKey", "NotFound"):
            return None
        raise


def _object_sha256(s3: Any, bucket: str, key: str) -> Optional[str]:
    """The ``sha256`` metadata this module writes on an image list, if present."""
    try:
        head = s3.head_object(Bucket=bucket, Key=key)
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "")
        if code in ("404", "NoSuchKey", "NotFound"):
            return None
        raise
    return (head.get("Metadata") or {}).get("sha256")


def layout_transfer_config() -> Any:
    """The multipart settings both publishers upload the layout's blobs with."""
    from boto3.s3.transfer import TransferConfig

    return TransferConfig(
        multipart_threshold=64 * 1024 * 1024,
        multipart_chunksize=64 * 1024 * 1024,
        max_concurrency=4,
    )


def upload_layout(
    s3: Any,
    bucket: str,
    prefix_and_version: str,
    layout_dir: Path,
    *,
    manifests_only: bool = False,
    workers: int = UPLOAD_WORKERS,
    transfer_config: Any = None,
    log: Callable[[str], None] = lambda _message: None,
) -> LayoutUploadResult:
    """Copy the layout's blobs, then its image list twice, under the release prefix.

    The list goes to its content-addressed key and then to ``images.json``; see the
    module docstring.
    """
    layout_dir = Path(layout_dir)
    records = read_records(layout_dir)
    image_digests(records)  # refuses a malformed list before anything is uploaded
    blobs = layout_blobs(layout_dir, records, manifests_only=manifests_only)
    prefix = layout_prefix(prefix_and_version)
    manifest_path = layout_dir / IMAGES_MANIFEST
    manifest_sha256 = file_sha256(manifest_path)
    result = LayoutUploadResult(
        prefix=prefix,
        manifest_key=content_manifest_key(prefix_and_version, manifest_sha256),
        manifest_sha256=manifest_sha256,
        images_json_key=manifest_key(prefix_and_version),
        images=len(records),
        blobs_total=len(blobs),
        bytes_total=sum(blobs.values()),
        manifests_only=manifests_only,
    )
    extra = {"ContentType": "application/octet-stream"}

    def upload(item: Tuple[str, int]) -> Optional[Tuple[str, int]]:
        digest, size = item
        key = f"{prefix}/blobs/sha256/{digest.split(':', 1)[-1]}"
        if _object_size(s3, bucket, key) == size:
            return None
        path = layout_dir / "blobs" / "sha256" / digest.split(":", 1)[-1]
        options: Dict[str, Any] = {"ExtraArgs": extra}
        if transfer_config is not None:
            options["Config"] = transfer_config
        s3.upload_file(str(path), bucket, key, **options)
        return key, size

    # Largest first, so the longest transfers do not start last.
    ordered = sorted(blobs.items(), key=lambda item: (-item[1], item[0]))
    with concurrent.futures.ThreadPoolExecutor(max(1, workers)) as pool:
        for done in pool.map(upload, ordered):
            if done is None:
                continue
            key, size = done
            result.blobs_uploaded += 1
            result.bytes_uploaded += size
            result.uploaded_keys.append(key)
            log(f"  uploaded {key} ({size / 1e6:.1f} MB)")

    # The image lists last: every blob they name is in place before a reader can
    # see either. The content-addressed copy first, then images.json, which a
    # re-publish of this version replaces.
    body = manifest_path.read_bytes()

    def put_manifest(key: str) -> bool:
        if _object_sha256(s3, bucket, key) == result.manifest_sha256:
            return False
        s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=body,
            ContentType="application/json",
            Metadata={"sha256": result.manifest_sha256},
        )
        result.uploaded_keys.append(key)
        return True

    result.content_manifest_uploaded = put_manifest(result.manifest_key)
    result.manifest_uploaded = put_manifest(result.images_json_key)
    return result
