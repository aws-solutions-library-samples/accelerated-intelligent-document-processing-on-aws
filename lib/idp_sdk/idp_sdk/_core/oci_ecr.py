# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Copy the images of an OCI image layout into an Amazon ECR repository, byte for byte.

It is written for two callers: ``idp-cli publish --ecr-repository``, which pushes
the images the publish built from the local layout, and a stack-side image bootstrap
custom resource, which is to copy them from the artifacts bucket into the stack's
repository and is not part of this module. That bootstrap is meant to run as inline
``ZipFile`` code, so this module imports **only the standard library, boto3 and
botocore**, and nothing from ``idp_sdk``. ``tests/unit/test_oci_ecr_imports.py``
enforces that.

Byte preservation
    Blobs (the image config and every layer) are streamed with ECR's layer-upload API
    (``InitiateLayerUpload``, ``UploadLayerPart``, ``CompleteLayerUpload``), and each
    manifest is stored verbatim with ``PutImage``. Nothing is decompressed, re-encoded
    or re-tagged by a container engine, so the digest of every image in ECR equals
    its digest in the layout, which is the digest the templates pin. Only the
    ``ecr.api`` endpoint is needed; ``ecr.dkr`` and Docker are not.

The layout contract
    A layout is a directory, or an S3 prefix, holding::

        oci-layout                  {"imageLayoutVersion": "1.0.0"} (directories only)
        blobs/sha256/<hex>          every manifest, config and layer blob
        images.json                 the image list this module copies
        manifests/sha256-<hex>.json the same list, named by its own SHA-256 (S3 only)

    The published S3 layout holds the image list twice: ``images.json``, which a
    re-publish of the same version replaces, and a content-addressed copy under
    ``manifests/``, whose name is the SHA-256 of its bytes and so is never replaced
    with other bytes. A stack's ``ManifestKey`` names the content-addressed copy, so
    a re-publish while the stack deploys leaves the list it reads, and the list its
    previous properties name, as they were. :func:`split_manifest_key` reads either
    form, and :func:`load_images_manifest` checks the bytes against the hash the name
    carries.

    ``images.json`` is ``{"schemaVersion": 1, "images": [...]}``. Each record needs
    ``key`` (unique) and ``digest`` (``sha256:<64 hex>``, the image manifest's
    digest). ``mediaType`` and ``stacks`` (a list of the templates whose functions
    use the image) are read when present; every other field is ignored, so the
    publisher may record more. The blob list is always read from the manifest blob
    itself, never from ``images.json``, so a record cannot claim a layer the
    manifest does not have.

What a copy does
    1. Reads every manifest blob, concurrently, and checks its bytes against its
       digest.
    2. Asks ``BatchCheckLayerAvailability`` which config and layer blobs the
       repository already has (100 per call).
    3. Uploads each missing blob, largest first, in a pool of ``workers`` threads.
       Parts of one blob go in order, with ECR's own ``partSize``; parallelism is
       across blobs. The bytes are hashed as they stream and the upload is abandoned
       before ``CompleteLayerUpload`` when they do not match the digest.
    4. Lists the repository once and calls ``PutImage`` for every image that is
       missing, or present without its content tag. ``PutImage``'s response digest
       is compared with the expected one.
    5. Verifies every image with one ``DescribeImages`` pass.

Content tags, and why the copier does not track generations with tags
    Each copied image is tagged ``sha256-<hex of its digest>``. The tag is a function
    of the content alone, so it never moves: it is valid in an ``IMMUTABLE``
    repository (the recommended setting for a customer-owned one), and an image that
    is already present with its tag needs no ``PutImage`` at all, which is what keeps
    a re-run to the check calls. The tag also keeps the image out of reach of a
    lifecycle rule that expires *untagged* images.

    Which images are in use is **not** recorded in tags. A tag naming a generation
    would have to be re-applied to every unchanged image on every update, or the
    generation after next would delete images still in use. The caller keeps the
    digest sets instead (a custom resource can keep them in its properties, where
    ``OldResourceProperties`` carries the previous set), and
    :func:`garbage_collect` deletes only what is in neither set.

Sizing, measured
    A prototype of this copier copied a 4.7 GB layout of 151 images in 112 s from a
    2048 MB arm64
    function with 16 workers. One blob streams at about 15 MB/s; the aggregate
    saturates at about 52 MB/s per invocation regardless of concurrency (32 workers
    and 4096 MB changed the wall time by one second). Peak memory was 959 MB at 16
    workers, about six times the bytes in flight, because botocore base64-encodes
    each 10 MiB part into a JSON body and hashes it for SigV4. So: size the
    function at **2048 MB**, keep ``workers`` at 16 or below, and do not raise the
    workers without raising the memory. A re-run that copies nothing is bounded by
    the check, list and verify calls.

Deadlines
    ``deadline`` is a callable returning the seconds left (a Lambda context's
    ``get_remaining_time_in_millis() / 1000``). A worker does not start a blob when
    fewer than ``reserve_seconds`` plus that blob's estimated upload time remain;
    the copy then returns ``complete=False`` with the blobs it did not start, and
    puts no images. The estimate is the blob's size at
    ``blob_bytes_per_second`` (a contended stream's rate, measured at 1.8 to
    3.9 MB/s with 16 to 32 streams in flight), capped at
    ``MAX_BLOB_ESTIMATE_SECONDS`` so that a blob too large for the rate still
    starts at the top of a fresh invocation rather than never. Running the copy
    again resumes it, because the availability check skips every blob that
    finished.

Errors
    Every failure is an :class:`OciEcrError` subclass whose message names the
    operation, the resource and, where one applies, the remedy:
    :class:`DigestMismatchError` (bytes do not match a digest),
    :class:`KmsAccessError` (a KMS key refused or is unusable),
    :class:`AccessDeniedError`, :class:`RepositoryNotFoundError`,
    :class:`LayoutError` (the layout or ``images.json`` is wrong or incomplete),
    :class:`RepositoryUriError` and :class:`IncompleteCopyError`.
"""

import concurrent.futures
import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

IMAGES_MANIFEST_NAME = "images.json"
IMAGES_MANIFEST_SCHEMA_VERSION = 1

#: Upload threads. Measured: 16 is the knee; more buys nothing and costs memory.
DEFAULT_WORKERS = 16
#: Threads reading manifest blobs from the source.
DEFAULT_MANIFEST_WORKERS = 16
#: Threads calling PutImage. ECR's PutImage quota is 10 per second.
DEFAULT_PUT_WORKERS = 4
#: A worker does not start a blob with fewer seconds than this left, plus the
#: blob's own estimated upload time.
DEFAULT_RESERVE_SECONDS = 120
#: The rate the deadline assumes for one blob: a contended stream (measured at 1.8
#: to 3.9 MB/s median with 16 to 32 in flight; 13 to 17 MB/s alone).
DEFAULT_BLOB_BYTES_PER_SECOND = 2 * 1024 * 1024
#: The longest any one blob is assumed to take, so that a blob too large for the
#: rate above still starts in a fresh invocation (900 s minus the reserve).
MAX_BLOB_ESTIMATE_SECONDS = 600
#: The Lambda memory size the measurement supports for DEFAULT_WORKERS.
RECOMMENDED_FUNCTION_MEMORY_MB = 2048

CONTENT_TAG_PREFIX = "sha256-"

_ECR_BATCH = 100

MANIFEST_MEDIA_TYPES = (
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)
_INDEX_MEDIA_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)

_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
# A ManifestKey: <layout>/images.json, or <layout>/manifests/sha256-<hex>.json
_MANIFEST_KEY_RE = re.compile(
    r"^(?:(.*)/)?(images\.json|manifests/sha256-([0-9a-f]{64})\.json)$"
)
# ECR repository URI: <account>.dkr.ecr[-fips].<region>.<dns suffix>/<name>, or the
# dual-stack <account>.dkr-ecr[-fips].<region>.on.aws/<name>
_REPOSITORY_URI_RE = re.compile(
    r"^(?P<account>\d{12})\.dkr[.-]ecr(?:-fips)?\.(?P<region>[a-z]{2,4}(?:-[a-z]+)+-\d+)"
    r"\.(?P<suffix>amazonaws\.com(?:\.cn)?|amazonaws\.eu|on\.aws|c2s\.ic\.gov"
    r"|sc2s\.sgov\.gov|cloud\.adc-e\.uk|csp\.hci\.ic\.gov)/(?P<name>[^:@]+)$"
)
_REPOSITORY_NAME_RE = re.compile(
    r"^(?:[a-z0-9]+(?:[._-][a-z0-9]+)*/)*[a-z0-9]+(?:[._-][a-z0-9]+)*$"
)

_ACCESS_DENIED_CODES = frozenset(
    {
        "AccessDenied",
        "AccessDeniedException",
        "UnauthorizedOperation",
        "AuthorizationError",
    }
)
_CREDENTIAL_CODES = frozenset(
    {
        "ExpiredToken",
        "ExpiredTokenException",
        "InvalidClientTokenId",
        "UnrecognizedClientException",
        "InvalidAccessKeyId",
        "SignatureDoesNotMatch",
    }
)


# --- errors ------------------------------------------------------------------


class OciEcrError(Exception):
    """Base class of every error this module raises."""


class RepositoryUriError(OciEcrError, ValueError):
    """The repository URI is not an ECR repository URI, or is in the wrong Region."""


class LayoutError(OciEcrError):
    """The layout or its ``images.json`` is malformed, unsupported or incomplete."""


class DigestMismatchError(OciEcrError):
    """Bytes did not hash to the digest that names them.

    ``where`` says which bytes: a source blob, a manifest, or the digest ECR computed.
    """

    def __init__(
        self, digest: str, actual: Optional[str], where: str, detail: str = ""
    ):
        self.digest = digest
        self.actual = actual
        self.where = where
        message = f"digest mismatch in {where}: expected {digest}"
        if actual:
            message += f", got {actual}"
        if detail:
            message += f" ({detail})"
        message += (
            ". The layout is corrupt or was modified after it was built; rebuild it "
            "rather than retrying the copy."
        )
        super().__init__(message)


class AwsCallError(OciEcrError):
    """An AWS call failed. ``operation``, ``resource`` and ``code`` name it."""

    def __init__(
        self, operation: str, resource: str, code: str, message: str, hint: str = ""
    ):
        self.operation = operation
        self.resource = resource
        self.code = code
        self.service_message = message
        text = f"{operation} on {resource} failed: {code}: {message}"
        if hint:
            text += f"{'' if text.endswith('.') else '.'} {hint}"
        super().__init__(text)


class AccessDeniedError(AwsCallError):
    """The caller's credentials are not allowed to make the call, or are invalid."""


class KmsAccessError(AwsCallError):
    """A KMS key involved in the call refused the caller or cannot be used."""


class RepositoryNotFoundError(AwsCallError):
    """The ECR repository does not exist in the account and Region named."""


class IncompleteCopyError(OciEcrError):
    """After the copy, ``DescribeImages`` did not find every image."""

    def __init__(
        self, repository: str, missing: Sequence[str], mismatched: Sequence[str] = ()
    ):
        self.missing = list(missing)
        self.mismatched = list(mismatched)
        parts = []
        if self.missing:
            parts.append(f"{len(self.missing)} missing: {', '.join(self.missing[:10])}")
        if self.mismatched:
            parts.append(
                f"{len(self.mismatched)} with an unexpected manifest media type: "
                f"{', '.join(self.mismatched[:10])}"
            )
        super().__init__(f"images not verified in {repository}: {'; '.join(parts)}")


def _is_kms_error(code: str, message: str) -> bool:
    if code == "KmsException" or code.upper().startswith("KMS"):
        return True
    lowered = message.lower()
    return code in _ACCESS_DENIED_CODES and ("kms:" in lowered or "kms key" in lowered)


def translate_client_error(
    error: ClientError, operation: str, resource: str
) -> AwsCallError:
    """Turn a botocore ``ClientError`` into the matching :class:`AwsCallError`."""
    info = error.response.get("Error", {}) if hasattr(error, "response") else {}
    code = str(info.get("Code") or "Unknown")
    message = str(info.get("Message") or error)
    kms_detail = error.response.get("kmsError") if hasattr(error, "response") else None
    if kms_detail and kms_detail not in message:
        message = f"{message} (kmsError: {kms_detail})"
    if _is_kms_error(code, message):
        return KmsAccessError(
            operation,
            resource,
            code,
            message,
            "A KMS key refused the request or cannot be used. For an ECR repository "
            "encrypted with a customer managed key, the key must be enabled and its key "
            "policy must allow ECR to use it for this account; for an S3 source "
            "encrypted with SSE-KMS, the caller needs kms:Decrypt on the bucket's key.",
        )
    if code in ("RepositoryNotFoundException",):
        return RepositoryNotFoundError(
            operation,
            resource,
            code,
            message,
            "Create the repository first, or check the account and Region in its URI.",
        )
    if code in _ACCESS_DENIED_CODES:
        return AccessDeniedError(
            operation,
            resource,
            code,
            message,
            f"Grant the caller {_iam_action(operation)} on {resource}, and check the "
            "repository policy when the repository is in another account.",
        )
    if code in _CREDENTIAL_CODES:
        return AccessDeniedError(
            operation,
            resource,
            code,
            message,
            "The AWS credentials are missing, expired or invalid.",
        )
    return AwsCallError(operation, resource, code, message)


def _iam_action(operation: str) -> str:
    service = "s3" if operation in ("GetObject", "HeadObject") else "ecr"
    return f"{service}:{operation}"


# --- repository URIs ------------------------------------------------------------


@dataclass(frozen=True)
class RepositoryRef:
    """An ECR repository, parsed from its URI."""

    account: str
    region: str
    name: str
    uri: str

    def image_uri(self, digest: str) -> str:
        """The digest-pinned URI of one image in this repository."""
        return f"{self.uri}@{digest}"

    @property
    def host(self) -> str:
        return self.uri.split("/", 1)[0]

    @property
    def arn_resource(self) -> str:
        return f"repository/{self.name} in account {self.account}, {self.region}"


def parse_repository_uri(
    uri: str, expected_region: Optional[str] = None
) -> RepositoryRef:
    """Parse ``<account>.dkr.ecr.<region>.<suffix>/<name>`` into a :class:`RepositoryRef`.

    A URI carrying a tag or a digest is refused, because the copier writes many
    images into the repository and pins none by tag. With ``expected_region``, a
    repository in another Region is refused: Lambda pulls images only from its own
    Region.
    """
    text = (uri or "").strip()
    if text.startswith(("https://", "http://")):
        raise RepositoryUriError(
            f"{uri!r} is a URL; give the repository URI without a scheme, for example "
            "123456789012.dkr.ecr.us-east-1.amazonaws.com/idp-images"
        )
    host, _, path = text.partition("/")
    if "@" in path or ":" in path:
        raise RepositoryUriError(
            f"{uri!r} names a tag or digest; give the repository URI alone"
        )
    match = _REPOSITORY_URI_RE.match(text)
    if not match:
        raise RepositoryUriError(
            f"{uri!r} is not an ECR repository URI of the form "
            "<account>.dkr.ecr.<region>.amazonaws.com/<repository-name>"
        )
    name = match.group("name").rstrip("/")
    if not (2 <= len(name) <= 256) or not _REPOSITORY_NAME_RE.match(name):
        raise RepositoryUriError(
            f"{name!r} in {uri!r} is not a valid ECR repository name"
        )
    region = match.group("region")
    if expected_region and region != expected_region:
        raise RepositoryUriError(
            f"the repository {uri!r} is in {region}, but this run is for "
            f"{expected_region}. Lambda pulls images only from a repository in its own "
            "Region; use a repository in that Region."
        )
    return RepositoryRef(
        account=match.group("account"), region=region, name=name, uri=f"{host}/{name}"
    )


def require_lambda_image_host(ref: RepositoryRef, region: str, url_suffix: str) -> None:
    """Refuse a repository whose host is not ``<account>.dkr.ecr.<region>.<suffix>``.

    The URI becomes the host of every function's ``ImageUri``, and Lambda documents
    that form only. :func:`parse_repository_uri` also accepts the FIPS and
    dual-stack hosts, which are valid for the ECR API but not shown to work as an
    ``ImageUri``, and the DNS suffix of another partition. ``url_suffix`` is the
    stack's ``AWS::URLSuffix``.
    """
    expected = f"{ref.account}.dkr.ecr.{region}.{url_suffix}"
    if ref.host != expected:
        raise RepositoryUriError(
            f"the repository {ref.uri!r} has the host {ref.host!r}; a function image "
            f"here must come from {expected}/<repository-name> (same Region, the "
            "standard ECR endpoint, no FIPS or dual-stack host)"
        )


def content_tag(digest: str) -> str:
    """The tag the copier gives an image: ``sha256-<hex>``, a function of its digest."""
    _check_digest(digest, "image")
    return CONTENT_TAG_PREFIX + digest.split(":", 1)[1]


def _check_digest(digest: Any, what: str) -> str:
    if not isinstance(digest, str) or not _DIGEST_RE.match(digest):
        raise LayoutError(
            f"{what} digest {digest!r} is not of the form sha256:<64 hex>"
        )
    return digest


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


# --- sources -------------------------------------------------------------------


class LayoutSource:
    """Where a layout's files are read from. Subclasses implement the three reads."""

    #: The image list's name in the layout, which :func:`load_images_manifest` reads.
    manifest_name = IMAGES_MANIFEST_NAME

    def describe(self) -> str:  # pragma: no cover - overridden
        raise NotImplementedError

    def read_file(self, name: str) -> bytes:  # pragma: no cover - overridden
        raise NotImplementedError

    def read_range(
        self, digest: str, first: int, last: int
    ) -> bytes:  # pragma: no cover
        raise NotImplementedError

    def blob_size(self, digest: str) -> Optional[int]:
        """The stored size of a blob when it is cheap to know, else ``None``."""
        return None

    def read_blob(self, digest: str) -> bytes:
        return self.read_file(self.blob_path(digest))

    @staticmethod
    def blob_path(digest: str) -> str:
        _check_digest(digest, "blob")
        return f"blobs/sha256/{digest.split(':', 1)[1]}"


class DirSource(LayoutSource):
    """A layout in a local directory (the publisher's store)."""

    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        if not os.path.isdir(self.path):
            raise LayoutError(f"the image layout directory {self.path} does not exist")
        marker = os.path.join(self.path, "oci-layout")
        if not os.path.isfile(marker):
            raise LayoutError(
                f"{self.path} is not an OCI image layout: it has no oci-layout file"
            )

    def describe(self) -> str:
        return self.path

    def _full(self, name: str) -> str:
        return os.path.join(self.path, *name.split("/"))

    def read_file(self, name: str) -> bytes:
        try:
            with open(self._full(name), "rb") as handle:
                return handle.read()
        except FileNotFoundError:
            raise LayoutError(
                f"{name} is missing from the layout at {self.path}"
            ) from None
        except OSError as error:
            raise LayoutError(f"cannot read {name} in {self.path}: {error}") from None

    def read_range(self, digest: str, first: int, last: int) -> bytes:
        path = self._full(self.blob_path(digest))
        try:
            with open(path, "rb") as handle:
                handle.seek(first)
                return handle.read(last - first + 1)
        except FileNotFoundError:
            raise LayoutError(
                f"blob {digest} is missing from the layout at {self.path}"
            ) from None
        except OSError as error:
            raise LayoutError(
                f"cannot read blob {digest} in {self.path}: {error}"
            ) from None

    def blob_size(self, digest: str) -> Optional[int]:
        try:
            return os.path.getsize(self._full(self.blob_path(digest)))
        except FileNotFoundError:
            raise LayoutError(
                f"blob {digest} is missing from the layout at {self.path}"
            ) from None
        except OSError as error:
            raise LayoutError(
                f"cannot read blob {digest} in {self.path}: {error}"
            ) from None


class S3Source(LayoutSource):
    """A layout under an S3 prefix (the published ``<prefix>/<version>/images/``).

    ``manifest_name`` is the image list's name relative to ``prefix``: ``images.json``,
    or a content-addressed ``manifests/sha256-<hex>.json``. The blobs are under
    ``prefix`` either way.
    """

    def __init__(
        self,
        bucket: str,
        prefix: str,
        s3_client: Any = None,
        region: Optional[str] = None,
        manifest_name: str = IMAGES_MANIFEST_NAME,
    ):
        self.bucket = bucket
        self.prefix = (prefix or "").strip("/")
        self.manifest_name = manifest_name or IMAGES_MANIFEST_NAME
        self.s3 = s3_client or boto3.client(
            "s3",
            region_name=region,
            config=Config(
                max_pool_connections=64,
                retries={"mode": "adaptive", "max_attempts": 10},
            ),
        )

    def describe(self) -> str:
        return f"s3://{self.bucket}/{self.prefix}"

    def _key(self, name: str) -> str:
        return f"{self.prefix}/{name}" if self.prefix else name

    def _get(self, name: str, **extra: Any) -> bytes:
        key = self._key(name)
        try:
            response = self.s3.get_object(Bucket=self.bucket, Key=key, **extra)
            return response["Body"].read()
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code", "")
            if code in ("NoSuchKey", "404", "NotFound"):
                raise LayoutError(
                    f"s3://{self.bucket}/{key} is missing from the layout"
                ) from None
            if code == "NoSuchBucket":
                raise LayoutError(f"the bucket {self.bucket} does not exist") from None
            raise translate_client_error(
                error, "GetObject", f"s3://{self.bucket}/{key}"
            ) from None
        except BotoCoreError as error:
            raise AwsCallError(
                "GetObject",
                f"s3://{self.bucket}/{key}",
                type(error).__name__,
                str(error),
            ) from None

    def read_file(self, name: str) -> bytes:
        return self._get(name)

    def read_range(self, digest: str, first: int, last: int) -> bytes:
        return self._get(self.blob_path(digest), Range=f"bytes={first}-{last}")


# --- images.json -----------------------------------------------------------------


def split_manifest_key(key: str) -> Optional[Tuple[str, str]]:
    """``(layout prefix, manifest name)`` of a ``ManifestKey``, or ``None``.

    Two forms are read: ``<layout>/images.json`` and the content-addressed
    ``<layout>/manifests/sha256-<hex>.json``. Anything else is ``None``.
    """
    match = _MANIFEST_KEY_RE.match(key or "")
    return (match.group(1) or "", match.group(2)) if match else None


def parse_images_manifest(
    data: bytes, where: str = IMAGES_MANIFEST_NAME
) -> List[Dict[str, Any]]:
    """Validate the bytes of ``images.json`` and return its image records."""
    try:
        document = json.loads(data)
    except (ValueError, UnicodeDecodeError) as error:
        raise LayoutError(f"{where} is not valid JSON: {error}") from None
    if not isinstance(document, dict):
        raise LayoutError(f"{where} must be a JSON object")
    version = document.get("schemaVersion")
    if version != IMAGES_MANIFEST_SCHEMA_VERSION:
        raise LayoutError(
            f"{where} has schemaVersion {version!r}; this copier reads version "
            f"{IMAGES_MANIFEST_SCHEMA_VERSION}. Use the idp-cli release that built the layout."
        )
    images = document.get("images")
    if not isinstance(images, list) or not images:
        raise LayoutError(f"{where} lists no images")
    keys = set()
    for index, record in enumerate(images):
        if not isinstance(record, dict):
            raise LayoutError(f"{where} images[{index}] is not an object")
        key = record.get("key")
        if not isinstance(key, str) or not key:
            raise LayoutError(f"{where} images[{index}] has no key")
        if key in keys:
            raise LayoutError(f"{where} lists the image key {key!r} twice")
        keys.add(key)
        _check_digest(record.get("digest"), f"{where} image {key!r}")
        stacks = record.get("stacks")
        if stacks is not None and (
            not isinstance(stacks, list) or not all(isinstance(s, str) for s in stacks)
        ):
            raise LayoutError(
                f"{where} image {key!r} has a stacks field that is not a list of strings"
            )
    return images


def load_images_manifest(
    source: LayoutSource, expected_sha256: Optional[str] = None
) -> List[Dict[str, Any]]:
    """Read and validate the source's image list, checking its hash first.

    The list read is ``source.manifest_name``. ``expected_sha256`` is the bare hex
    digest the template carries (``ManifestSha256``), so a manifest replaced in the
    bucket after publishing is refused rather than copied. A content-addressed name
    carries a digest of its own, which the bytes must match too, and a name whose
    digest differs from ``expected_sha256`` is refused before anything is read.
    """
    name = source.manifest_name
    where = f"{name} at {source.describe()}"
    match = _MANIFEST_KEY_RE.match(name)
    named = match.group(3) if match else None
    expected = (expected_sha256 or "").split(":")[-1].lower() or named
    if named and expected != named:
        raise LayoutError(f"{where} differs from ManifestSha256 {expected}")
    data = source.read_file(name)
    if expected:
        actual = hashlib.sha256(data).hexdigest()
        if actual != expected:
            raise DigestMismatchError(f"sha256:{expected}", f"sha256:{actual}", where)
    return parse_images_manifest(data, where)


def select_images(
    images: Iterable[Dict[str, Any]],
    *,
    stacks: Optional[Iterable[str]] = None,
    keys: Optional[Iterable[str]] = None,
) -> List[Dict[str, Any]]:
    """The records whose ``stacks`` meet ``stacks`` and whose key is in ``keys``.

    A record with no ``stacks`` field is selected by any ``stacks`` filter, because
    an older or hand-made manifest that does not say where an image is used must not
    lose images silently. Unknown ``keys`` are refused.
    """
    records = list(images)
    if keys is not None:
        wanted = set(keys)
        known = {r["key"] for r in records}
        unknown = sorted(wanted - known)
        if unknown:
            raise LayoutError(f"images.json has no image with key {', '.join(unknown)}")
        records = [r for r in records if r["key"] in wanted]
    if stacks is not None:
        wanted_stacks = set(stacks)
        records = [
            r
            for r in records
            if r.get("stacks") is None or wanted_stacks & set(r["stacks"])
        ]
    return records


# --- results ------------------------------------------------------------------


@dataclass
class ImageManifest:
    """One manifest blob, read and checked."""

    digest: str
    data: bytes
    media_type: str
    blobs: List[Tuple[str, int]]


@dataclass
class VerifyResult:
    expected: int
    found: int
    missing: List[str] = field(default_factory=list)
    media_type_mismatch: List[str] = field(default_factory=list)
    untagged: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.missing and not self.media_type_mismatch

    def to_dict(self) -> Dict[str, Any]:
        return {
            "expected": self.expected,
            "found": self.found,
            "missing": list(self.missing),
            "mediaTypeMismatch": list(self.media_type_mismatch),
            "untagged": list(self.untagged),
        }


@dataclass
class CopyResult:
    """What a copy did. ``digests`` is the set to record as this generation."""

    complete: bool
    repository_uri: str
    digests: Dict[str, str]
    blobs_total: int = 0
    blobs_present: int = 0
    blobs_uploaded: int = 0
    bytes_total: int = 0
    bytes_uploaded: int = 0
    images_put: int = 0
    images_tagged: int = 0
    images_present: int = 0
    remaining_blobs: List[str] = field(default_factory=list)
    part_sizes: List[int] = field(default_factory=list)
    calls: Dict[str, int] = field(default_factory=dict)
    seconds: float = 0.0
    phases: Dict[str, float] = field(default_factory=dict)
    verify: Optional[VerifyResult] = None

    def image_uris(self) -> Dict[str, str]:
        """``key -> <repository>@<digest>`` for every image copied."""
        return {
            key: f"{self.repository_uri}@{digest}"
            for key, digest in self.digests.items()
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "complete": self.complete,
            "repositoryUri": self.repository_uri,
            "digests": dict(self.digests),
            "blobsTotal": self.blobs_total,
            "blobsPresent": self.blobs_present,
            "blobsUploaded": self.blobs_uploaded,
            "bytesTotal": self.bytes_total,
            "bytesUploaded": self.bytes_uploaded,
            "imagesPut": self.images_put,
            "imagesTagged": self.images_tagged,
            "imagesPresent": self.images_present,
            "remainingBlobs": list(self.remaining_blobs),
            "partSizes": list(self.part_sizes),
            "calls": dict(self.calls),
            "seconds": round(self.seconds, 2),
            "phases": {k: round(v, 2) for k, v in self.phases.items()},
            "verify": self.verify.to_dict() if self.verify else None,
        }


# --- the copier -------------------------------------------------------------------


def default_ecr_client(region: str, workers: int = DEFAULT_WORKERS) -> Any:
    """An ECR client sized for ``workers`` concurrent uploads, with adaptive retries."""
    return boto3.client(
        "ecr",
        region_name=region,
        config=Config(
            max_pool_connections=max(32, workers * 2),
            retries={"mode": "adaptive", "max_attempts": 10},
        ),
    )


class _Deferred(Exception):
    """Internal: a worker found the deadline too close to start a blob."""


class Copier:
    """Copies images from a :class:`LayoutSource` into one ECR repository."""

    def __init__(
        self,
        repository: RepositoryRef,
        source: LayoutSource,
        *,
        ecr_client: Any = None,
        workers: int = DEFAULT_WORKERS,
        manifest_workers: int = DEFAULT_MANIFEST_WORKERS,
        put_workers: int = DEFAULT_PUT_WORKERS,
        deadline: Optional[Callable[[], float]] = None,
        reserve_seconds: float = DEFAULT_RESERVE_SECONDS,
        blob_bytes_per_second: Optional[float] = DEFAULT_BLOB_BYTES_PER_SECOND,
        tag_images: bool = True,
        log: Optional[Callable[[str], None]] = None,
    ):
        if workers < 1 or manifest_workers < 1 or put_workers < 1:
            raise ValueError("worker counts must be at least 1")
        self.repository = repository
        self.source = source
        self.ecr = ecr_client or default_ecr_client(repository.region, workers)
        self.workers = workers
        self.manifest_workers = manifest_workers
        self.put_workers = put_workers
        self.deadline = deadline
        self.reserve_seconds = reserve_seconds
        self.blob_bytes_per_second = blob_bytes_per_second
        self.tag_images = tag_images
        self.log = log or (lambda _message: None)
        self._lock = threading.Lock()
        self._calls: Dict[str, int] = {}
        self._part_sizes: set = set()
        self._bytes_uploaded = 0
        self._blobs_uploaded = 0
        self._stop = threading.Event()

    # -- plumbing ----------------------------------------------------------------

    def _ecr(self, operation: str, **params: Any) -> Dict[str, Any]:
        method = getattr(self.ecr, _snake(operation))
        with self._lock:
            self._calls[operation] = self._calls.get(operation, 0) + 1
        try:
            return method(
                registryId=self.repository.account,
                repositoryName=self.repository.name,
                **params,
            )
        except ClientError as error:
            raise translate_client_error(
                error, operation, self.repository.arn_resource
            ) from None
        except BotoCoreError as error:
            raise AwsCallError(
                operation,
                self.repository.arn_resource,
                type(error).__name__,
                str(error),
            ) from None

    # -- step 1: manifests ---------------------------------------------------------

    def read_manifest(self, record: Dict[str, Any]) -> ImageManifest:
        digest = record["digest"]
        data = self.source.read_blob(digest)
        actual = _sha256(data)
        if actual != digest:
            raise DigestMismatchError(
                digest, actual, f"manifest of image {record['key']!r}"
            )
        try:
            manifest = json.loads(data)
        except ValueError:
            raise LayoutError(
                f"the manifest of image {record['key']!r} is not JSON"
            ) from None
        own_type = manifest.get("mediaType") if isinstance(manifest, dict) else None
        declared = record.get("mediaType")
        if own_type and declared and own_type != declared:
            raise LayoutError(
                f"image {record['key']!r}: images.json says {declared}, the manifest says {own_type}"
            )
        media_type = own_type or declared
        if not media_type and isinstance(manifest, dict) and "config" in manifest:
            media_type = MANIFEST_MEDIA_TYPES[0]
        if media_type in _INDEX_MEDIA_TYPES:
            raise LayoutError(
                f"image {record['key']!r} is an image index ({media_type}); the layout "
                "must name one single-platform manifest per image"
            )
        if media_type not in MANIFEST_MEDIA_TYPES:
            raise LayoutError(
                f"image {record['key']!r} has unsupported media type {media_type!r}"
            )
        blobs: List[Tuple[str, int]] = []
        try:
            descriptors = [manifest["config"]] + list(manifest.get("layers") or [])
            for descriptor in descriptors:
                blob = _check_digest(
                    descriptor["digest"], f"image {record['key']!r} blob"
                )
                size = descriptor["size"]
                if not isinstance(size, int) or size < 0:
                    raise LayoutError(
                        f"image {record['key']!r} blob {blob} has size {size!r}"
                    )
                blobs.append((blob, size))
        except (KeyError, TypeError):
            raise LayoutError(
                f"the manifest of image {record['key']!r} has no valid config or layers"
            ) from None
        return ImageManifest(
            digest=digest, data=data, media_type=media_type, blobs=blobs
        )

    def read_manifests(
        self, images: Sequence[Dict[str, Any]]
    ) -> Dict[str, ImageManifest]:
        unique: Dict[str, Dict[str, Any]] = {}
        for record in images:
            unique.setdefault(record["digest"], record)
        with concurrent.futures.ThreadPoolExecutor(self.manifest_workers) as pool:
            manifests = list(pool.map(self.read_manifest, unique.values()))
        return {m.digest: m for m in manifests}

    # -- step 2: which blobs are missing ---------------------------------------------

    def missing_blobs(self, digests: Iterable[str]) -> List[str]:
        ordered = list(digests)
        missing: List[str] = []
        for start in range(0, len(ordered), _ECR_BATCH):
            chunk = ordered[start : start + _ECR_BATCH]
            response = self._ecr("BatchCheckLayerAvailability", layerDigests=chunk)
            available = {
                layer["layerDigest"]
                for layer in response.get("layers", [])
                if layer.get("layerAvailability") == "AVAILABLE"
            }
            for failure in response.get("failures", []):
                if failure.get("failureCode") != "MissingLayerDigest":
                    raise AwsCallError(
                        "BatchCheckLayerAvailability",
                        self.repository.arn_resource,
                        str(failure.get("failureCode")),
                        f"{failure.get('layerDigest')}: {failure.get('failureReason')}",
                    )
            missing.extend(d for d in chunk if d not in available)
        return missing

    # -- step 3: upload one blob --------------------------------------------------------

    def blob_seconds(self, size: int) -> float:
        """The time the deadline assumes one blob of ``size`` bytes takes."""
        if not self.blob_bytes_per_second:
            return 0.0
        return min(size / self.blob_bytes_per_second, MAX_BLOB_ESTIMATE_SECONDS)

    def upload_blob(self, digest: str, size: int) -> None:
        if self._stop.is_set():
            raise _Deferred(digest)
        if self.deadline is not None and self.deadline() < (
            self.reserve_seconds + self.blob_seconds(size)
        ):
            raise _Deferred(digest)
        stored = self.source.blob_size(digest)
        if stored is not None and stored != size:
            raise DigestMismatchError(
                digest,
                None,
                f"source blob at {self.source.describe()}",
                f"the manifest says {size} bytes, the layout holds {stored}",
            )
        if size == 0:
            raise LayoutError(
                f"blob {digest} is empty; ECR cannot store an empty layer"
            )
        upload = self._ecr("InitiateLayerUpload")
        upload_id, part_size = upload["uploadId"], int(upload["partSize"])
        if part_size <= 0:
            raise AwsCallError(
                "InitiateLayerUpload",
                self.repository.arn_resource,
                "InvalidPartSize",
                str(part_size),
            )
        with self._lock:
            self._part_sizes.add(part_size)
        hasher = hashlib.sha256()
        position = 0
        while position < size:
            last = min(position + part_size, size) - 1
            data = self.source.read_range(digest, position, last)
            if len(data) != last - position + 1:
                raise DigestMismatchError(
                    digest,
                    None,
                    f"source blob at {self.source.describe()}",
                    f"short read at bytes {position}-{last}: got {len(data)} bytes",
                )
            hasher.update(data)
            if position + len(data) >= size:
                # Check the hash before the last part is sent: a mismatched blob must
                # never be completed, and ECR expires an upload that is not.
                actual = "sha256:" + hasher.hexdigest()
                if actual != digest:
                    raise DigestMismatchError(
                        digest, actual, f"source blob at {self.source.describe()}"
                    )
            self._ecr(
                "UploadLayerPart",
                uploadId=upload_id,
                partFirstByte=position,
                partLastByte=last,
                layerPartBlob=data,
            )
            position = last + 1
        try:
            self._ecr("CompleteLayerUpload", uploadId=upload_id, layerDigests=[digest])
        except AwsCallError as error:
            if error.code == "LayerAlreadyExistsException":
                pass
            elif error.code == "InvalidLayerException":
                raise DigestMismatchError(
                    digest, None, "ECR CompleteLayerUpload", error.args[0]
                ) from None
            else:
                raise
        with self._lock:
            self._bytes_uploaded += size
            self._blobs_uploaded += 1

    def _upload_or_stop(self, digest: str, size: int) -> None:
        """Upload one blob; on failure, stop the blobs not yet started at once.

        The flag is set here, in the worker, rather than when the main thread collects
        the result: by then a free worker has already started the next blob.
        """
        try:
            self.upload_blob(digest, size)
        except _Deferred:
            raise
        except BaseException:
            self._stop.set()
            raise

    def upload_blobs(self, blobs: Dict[str, int], missing: Sequence[str]) -> List[str]:
        """Upload ``missing``, largest first; return the ones deferred by the deadline."""
        order = sorted(missing, key=lambda d: (-blobs[d], d))
        deferred: List[str] = []
        errors: List[BaseException] = []
        with concurrent.futures.ThreadPoolExecutor(self.workers) as pool:
            futures = {pool.submit(self._upload_or_stop, d, blobs[d]): d for d in order}
            for future in concurrent.futures.as_completed(futures):
                try:
                    future.result()
                except _Deferred:
                    deferred.append(futures[future])
                except BaseException as error:  # noqa: BLE001 - re-raised below
                    errors.append(error)
        if errors:
            first = errors[0]
            if len(errors) > 1:
                self.log(
                    f"{len(errors) - 1} further blob uploads failed after: {first}"
                )
            raise first
        return sorted(deferred, key=lambda d: (-blobs[d], d))

    # -- step 4: images -------------------------------------------------------------

    def list_images(self) -> Dict[str, set]:
        """``digest -> set of tags`` for every image in the repository."""
        found: Dict[str, set] = {}
        token = None
        while True:
            params: Dict[str, Any] = {"maxResults": 1000}
            if token:
                params["nextToken"] = token
            response = self._ecr("ListImages", **params)
            for image_id in response.get("imageIds", []):
                digest = image_id.get("imageDigest")
                if not digest:
                    continue
                tags = found.setdefault(digest, set())
                if image_id.get("imageTag"):
                    tags.add(image_id["imageTag"])
            token = response.get("nextToken")
            if not token:
                return found

    def put_image(self, manifest: ImageManifest) -> bool:
        """Store one manifest; ``False`` when ECR says it already exists."""
        params: Dict[str, Any] = {
            "imageManifest": _manifest_text(manifest),
            "imageManifestMediaType": manifest.media_type,
            "imageDigest": manifest.digest,
        }
        if self.tag_images:
            params["imageTag"] = content_tag(manifest.digest)
        try:
            response = self._ecr("PutImage", **params)
        except AwsCallError as error:
            if error.code == "ImageAlreadyExistsException":
                return False
            if error.code in (
                "LayersNotFoundException",
                "ReferencedImagesNotFoundException",
            ):
                raise LayoutError(
                    f"ECR refused image {manifest.digest}: {error.args[0]}. A blob the "
                    "manifest names was not uploaded; run the copy again."
                ) from None
            if error.code == "ImageDigestDoesNotMatchException":
                raise DigestMismatchError(
                    manifest.digest, None, "ECR PutImage", error.args[0]
                ) from None
            if error.code == "ImageTagAlreadyExistsException":
                raise AwsCallError(
                    error.operation,
                    error.resource,
                    error.code,
                    error.service_message,
                    f"The tag {params.get('imageTag')} names a different image in this "
                    "immutable repository; someone pushed it by hand. Remove that image.",
                ) from None
            raise
        got = response.get("image", {}).get("imageId", {}).get("imageDigest")
        if got != manifest.digest:
            raise DigestMismatchError(manifest.digest, got, "ECR PutImage")
        return True

    def put_images(self, manifests: Dict[str, ImageManifest]) -> Tuple[int, int, int]:
        """PutImage what is missing; returns ``(put, tagged, present)``."""
        existing = self.list_images()
        new, retag, present = [], [], 0
        for digest, manifest in manifests.items():
            if digest not in existing:
                new.append(manifest)
            elif self.tag_images and content_tag(digest) not in existing[digest]:
                retag.append(manifest)
            else:
                present += 1
        # Count what ECR actually stored: a put it answers with "already exists"
        # (another copier won the race) changed nothing, so it counts as present.
        stored_new = stored_tag = 0
        with concurrent.futures.ThreadPoolExecutor(self.put_workers) as pool:
            for manifest, stored in zip(
                new + retag, pool.map(self.put_image, new + retag)
            ):
                if not stored:
                    present += 1
                elif manifest in new:
                    stored_new += 1
                else:
                    stored_tag += 1
        return stored_new, stored_tag, present

    # -- step 5: verify -----------------------------------------------------------------

    def verify(
        self, digests: Iterable[str], media_types: Optional[Dict[str, str]] = None
    ) -> VerifyResult:
        """Check every digest with ``DescribeImages``; report what is missing.

        This is also the external-repository check (the bootstrap's verify mode),
        so it reports rather than raises.
        """
        wanted = list(dict.fromkeys(digests))
        details: Dict[str, Dict[str, Any]] = {}
        present: Optional[Dict[str, set]] = None
        for start in range(0, len(wanted), _ECR_BATCH):
            chunk = wanted[start : start + _ECR_BATCH]
            try:
                response = self._ecr(
                    "DescribeImages", imageIds=[{"imageDigest": d} for d in chunk]
                )
            except AwsCallError as error:
                if error.code != "ImageNotFoundException":
                    raise
                # One missing digest fails the whole call; find which from a listing,
                # taken once however many batches need it, then describe the ones
                # present, so their media type is checked like everyone else's.
                if present is None:
                    present = self.list_images()
                found = [d for d in chunk if d in present]
                if not found:
                    continue
                try:
                    response = self._ecr(
                        "DescribeImages", imageIds=[{"imageDigest": d} for d in found]
                    )
                except AwsCallError as again:
                    if again.code != "ImageNotFoundException":
                        raise
                    # Deleted between the listing and this call: count them missing.
                    continue
            for detail in response.get("imageDetails", []):
                details[detail["imageDigest"]] = detail
        missing = [d for d in wanted if d not in details]
        mismatch = []
        untagged = []
        for digest, detail in details.items():
            expected_type = (media_types or {}).get(digest)
            got_type = detail.get("imageManifestMediaType")
            if expected_type and got_type and got_type != expected_type:
                mismatch.append(digest)
            if self.tag_images and content_tag(digest) not in (
                detail.get("imageTags") or []
            ):
                untagged.append(digest)
        return VerifyResult(
            expected=len(wanted),
            found=len(wanted) - len(missing),
            missing=missing,
            media_type_mismatch=sorted(mismatch),
            untagged=sorted(untagged),
        )

    # -- all ------------------------------------------------------------------------

    def copy(self, images: Sequence[Dict[str, Any]]) -> CopyResult:
        """Copy ``images`` (records from ``images.json``); see the module docstring."""
        if not images:
            raise LayoutError("no images to copy")
        started = time.monotonic()
        with self._lock:
            self._stop = threading.Event()
            self._calls = {}
            self._part_sizes = set()
            self._bytes_uploaded = 0
            self._blobs_uploaded = 0
        phases: Dict[str, float] = {}

        def mark(name: str, since: float) -> float:
            now = time.monotonic()
            phases[name] = now - since
            return now

        manifests = self.read_manifests(images)
        t = mark("readManifests", started)
        blobs: Dict[str, int] = {}
        for manifest in manifests.values():
            for digest, size in manifest.blobs:
                previous = blobs.setdefault(digest, size)
                if previous != size:
                    raise LayoutError(
                        f"blob {digest} is listed with sizes {previous} and {size} by "
                        "different manifests"
                    )
        missing = self.missing_blobs(blobs)
        t = mark("check", t)
        self.log(
            f"{len(manifests)} images, {len(blobs)} blobs, {len(missing)} to upload "
            f"({sum(blobs[d] for d in missing)} bytes) to {self.repository.uri}"
        )
        deferred = self.upload_blobs(blobs, missing)
        t = mark("upload", t)
        digests = {r["key"]: r["digest"] for r in images}
        result = CopyResult(
            complete=not deferred,
            repository_uri=self.repository.uri,
            digests=digests,
            blobs_total=len(blobs),
            blobs_present=len(blobs) - len(missing),
            bytes_total=sum(blobs.values()),
            remaining_blobs=deferred,
        )
        if not deferred:
            put, tagged, present = self.put_images(manifests)
            t = mark("put", t)
            result.images_put, result.images_tagged, result.images_present = (
                put,
                tagged,
                present,
            )
            verify = self.verify(
                manifests, {d: m.media_type for d, m in manifests.items()}
            )
            mark("verify", t)
            result.verify = verify
            if verify.untagged:
                self.log(
                    f"{len(verify.untagged)} images are present without their "
                    "content tag, so a rule expiring untagged images could remove "
                    f"them: {', '.join(verify.untagged[:10])}"
                )
            if not verify.ok:
                raise IncompleteCopyError(
                    self.repository.uri, verify.missing, verify.media_type_mismatch
                )
        else:
            self.log(f"deadline reached: {len(deferred)} blobs left for the next run")
        with self._lock:
            result.blobs_uploaded = self._blobs_uploaded
            result.bytes_uploaded = self._bytes_uploaded
            result.calls = dict(self._calls)
            result.part_sizes = sorted(self._part_sizes)
        result.seconds = time.monotonic() - started
        result.phases = phases
        return result


def _manifest_text(manifest: ImageManifest) -> str:
    try:
        return manifest.data.decode("utf-8")
    except UnicodeDecodeError:
        raise LayoutError(
            f"the manifest {manifest.digest} is not UTF-8; ECR stores manifests as text"
        ) from None


def _snake(operation: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", operation).lower()


# --- garbage collection --------------------------------------------------------------


@dataclass
class GarbageCollectResult:
    deleted: List[str] = field(default_factory=list)
    kept_foreign: List[str] = field(default_factory=list)
    failures: List[Dict[str, Any]] = field(default_factory=list)


def garbage_collect(
    copier: Copier,
    keep_digests: Iterable[str],
    *,
    managed_only: bool = True,
    dry_run: bool = False,
) -> GarbageCollectResult:
    """Delete every image whose digest is in none of the sets the caller keeps.

    The caller passes the union of the digest sets it must keep (the bootstrap: the
    new generation and the one in ``OldResourceProperties``). An empty set is
    refused, because it would delete the whole repository. With ``managed_only``
    (the default) an image is deleted only if it is untagged or carries nothing but
    content tags, so an image someone pushed under a tag of their own is kept and
    reported in ``kept_foreign``; only the exact tag ``content_tag(digest)`` counts
    as the copier's, so ``sha256-<hex>.sig`` or ``sha256-release`` does not. Do not
    call this on a customer-owned repository.
    """
    keep = set(keep_digests)
    if not keep:
        raise ValueError("refusing to garbage-collect with an empty keep set")
    for digest in keep:
        _check_digest(digest, "keep")
    result = GarbageCollectResult()
    candidates = []
    for digest, tags in sorted(copier.list_images().items()):
        if digest in keep:
            continue
        if managed_only and not tags <= {content_tag(digest)}:
            result.kept_foreign.append(digest)
            continue
        candidates.append(digest)
    if dry_run:
        result.deleted = candidates
        return result
    for start in range(0, len(candidates), _ECR_BATCH):
        chunk = candidates[start : start + _ECR_BATCH]
        response = copier._ecr(
            "BatchDeleteImage", imageIds=[{"imageDigest": d} for d in chunk]
        )
        for image_id in response.get("imageIds", []):
            if image_id.get("imageDigest"):
                result.deleted.append(image_id["imageDigest"])
        for failure in response.get("failures", []):
            if failure.get("failureCode") != "ImageNotFound":
                result.failures.append(failure)
    result.deleted = sorted(set(result.deleted))
    return result


# --- one call --------------------------------------------------------------------------


def copy_layout(
    source: LayoutSource,
    repository_uri: str,
    *,
    expected_region: Optional[str] = None,
    expected_manifest_sha256: Optional[str] = None,
    stacks: Optional[Iterable[str]] = None,
    keys: Optional[Iterable[str]] = None,
    ecr_client: Any = None,
    **copier_options: Any,
) -> CopyResult:
    """Read ``images.json`` from ``source`` and copy the selected images.

    The one-call form both callers use; the options are :class:`Copier`'s.
    """
    repository = parse_repository_uri(repository_uri, expected_region)
    images = select_images(
        load_images_manifest(source, expected_manifest_sha256), stacks=stacks, keys=keys
    )
    if not images:
        raise LayoutError(
            f"no image in {source.manifest_name} at {source.describe()} matches the selection"
        )
    copier = Copier(repository, source, ecr_client=ecr_client, **copier_options)
    return copier.copy(images)
