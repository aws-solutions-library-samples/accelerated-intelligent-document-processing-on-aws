# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""WebUIDeployerFunction: deploys the prebuilt web UI (``Custom::IdpWebUIDeployment``).

The publisher builds the web UI once per release, with no stack value in it, and
uploads it to the artifacts bucket as ``webui/webui-<16 hex>.zip``: the build
directory plus ``webui-manifest.json``, which lists every file with its size,
SHA-256, content type and cache class. This handler copies that bundle into the
stack's ``WebUIBucket`` and writes ``runtime-config.json`` beside ``index.html``
from the resource's ``RuntimeConfig`` property, which holds the CloudFormation
expressions of every stack value the UI reads. Any change of those values, or of
the bundle, changes the resource's properties, so CloudFormation sends an Update and
the file is rewritten.

Properties:

* ``BundleBucket``, ``BundleKey``: the bundle zip in the artifacts bucket.
* ``WebUIBucket``: the bucket the UI is served from.
* ``RuntimeConfig``: the 13 keys of ``src/ui/src/runtime-config.ts``. CloudFormation
  passes every value as a string, so the three booleans arrive as ``"true"`` or
  ``"false"``. The same rules the browser applies are applied here, so a bad value
  fails the deployment instead of deploying a UI that shows its error page.
* ``DistributionId``: the CloudFront distribution, or empty under API Gateway hosting.
* ``KmsKeyArn``: the key every object is written under, or empty to use the bucket's
  default encryption.

Create and Update, in this order:

1. Every file of the bundle is uploaded with its content type and cache class:
   ``public, max-age=31536000, immutable`` for the hashed files under ``assets/``,
   ``no-cache`` for everything else (``index.html``, the PWA ``manifest.json``,
   ``webui-manifest.json``, favicons, ``robots.txt``). Hashed assets go first and
   ``index.html`` last, so the live ``index.html`` never names a file that is not
   there yet. ``runtime-config.json`` is written just before ``index.html``.
2. ``.idp-webui-manifest.json`` records this deployment's file list (``current``)
   and the one before it (``previous``). A Create first writes a provisional record
   naming the version of every object it is about to overwrite, before it writes
   any of them, so a Create that fails part-way can still be undone.
3. Two-generation cleanup: a file listed in the record's ``previous`` generation
   (two deployments back) and in neither the generation being replaced nor the new
   one is deleted. A browser tab holding the replaced ``index.html`` still finds every
   chunk it loads lazily, because nothing in that generation is deleted. A file this
   handler did not write (an earlier release's CodeBuild output, anything put there
   by hand) is in no record and is never deleted. The bucket is versioned, so a
   delete leaves a noncurrent version that the bucket's lifecycle rule expires.
4. With ``KmsKeyArn`` set, once per key: every object outside ``features/`` that is
   not under that key is copied onto itself with it (metadata kept), so objects
   written before the bucket's key changed are re-encrypted and none is deleted. When
   every copy succeeds the marker ``assets/.encrypted-<16 hex of sha256(key ARN)>``
   is written and later deployments skip the walk; the name hides the key, because
   CloudFront serves ``assets/`` to anyone. This is the same marker, and the same
   rule, as the UI CodeBuild build that this function replaces, so a stack whose
   build already wrote it is not walked again.
5. Under CloudFront hosting, the no-cache paths are invalidated and the invalidation
   is awaited for a bounded time: the distribution's ``MinTTL`` would otherwise hold
   the previous ``runtime-config.json`` and ``index.html`` for up to five minutes,
   whatever their ``Cache-Control`` says.

Cleanup, re-encryption and the invalidation are best effort: a failure is logged and
reported in the response data, and the deployment succeeds, because the UI that was
written is complete and correct without them.

``features/`` belongs to the feature stacks, which write their extension bundles
there. Nothing here writes, copies or deletes a key under it, every key passes
:func:`writable` before any write or delete, and the role denies both under that
prefix as well.

Delete never removes an object an earlier deployment wrote. The stack status at the time of the Delete
(``DescribeStacks`` on the owning stack, the contract of every new handler in this
release) says why it arrived:

* ``DELETE_IN_PROGRESS`` (stack delete) and ``ROLLBACK_IN_PROGRESS`` (a failed first
  create): ``WebUIBucket`` is retained by its own ``DeletionPolicy``, with its
  contents, so there is nothing to do.
* any ``UPDATE_ROLLBACK*`` status (in practice
  ``UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS``): this resource was created by
  the update that failed (an upgrade from a release that built the UI with CodeBuild,
  or a later rename). The resource that owned the UI before is not re-run, because
  its properties did not change, so the bucket would keep this release's UI against
  the rolled-back stack. If the record says this resource's Create was the last
  deployment, the objects that Create overwrote are put back from the versions it
  recorded (and the ones it added in their place are removed); nothing else is
  touched. Otherwise nothing is done.
* ``UPDATE_COMPLETE_CLEANUP_IN_PROGRESS`` (a later release renamed or removed this
  resource): the successor owns the UI, so nothing is done.

No call here reads the stack's resource list, and nothing calls
``DescribeStackResources``, which truncates at 100 resources. Under Terraform the
bridge sends a ``StackId`` naming no CloudFormation stack, ``DescribeStacks`` answers
that it does not exist, and the status is treated as unknown: Create and Update
deploy, Delete does nothing.

During any ``UPDATE_ROLLBACK*`` status a failure is logged and answered with
success, because a failed rollback leaves the stack in ``UPDATE_ROLLBACK_FAILED``.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import io
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

LOG = logging.getLogger()
LOG.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

SUCCESS = "SUCCESS"
FAILED = "FAILED"

#: The extension bundles' prefix, owned by the feature stacks.
FEATURES_PREFIX = "features/"
#: The deployment record: this deployment's file list and the previous one's.
RECORD_KEY = ".idp-webui-manifest.json"
#: The bundle's own file list, at the root of the zip and deployed beside index.html.
BUNDLE_MANIFEST = "webui-manifest.json"
RUNTIME_CONFIG_KEY = "runtime-config.json"
INDEX_KEY = "index.html"
#: The marker of a completed re-encryption pass, followed by 16 hex digits.
ENCRYPTION_MARKER_PREFIX = "assets/.encrypted-"
#: Keys a cleanup never deletes, whatever a record says.
NEVER_DELETED = frozenset(
    {RECORD_KEY, BUNDLE_MANIFEST, RUNTIME_CONFIG_KEY, INDEX_KEY, "manifest.json"}
)

CACHE_IMMUTABLE = "public, max-age=31536000, immutable"
CACHE_NO_CACHE = "no-cache"
CACHE_CLASSES = {"immutable": CACHE_IMMUTABLE, "no-cache": CACHE_NO_CACHE}
#: A hashed Vite asset: ``assets/<name>-<8 base64url characters>.<extension>``.
HASHED_ASSET = re.compile(r"^assets/[^/]+-[A-Za-z0-9_-]{8}\.[A-Za-z0-9]+$")
#: A digest as the publisher writes it: lowercase SHA-256 hex.
SHA256_HEX = re.compile(r"[0-9a-f]{64}")

RECORD_SCHEMA = 1
BUNDLE_SCHEMA = 1
RUNTIME_CONFIG_SCHEMA = 1

#: Limits on the bundle, far above today's (about 13 MB in 42 files).
MAX_BUNDLE_BYTES = 256 * 1024 * 1024
MAX_UNPACKED_BYTES = 1024 * 1024 * 1024
MAX_FILES = 5000
UPLOAD_WORKERS = 16
#: How long a deployment waits for its CloudFront invalidation (measured: about 20 s).
INVALIDATION_WAIT_SECONDS = 240
INVALIDATION_POLL_SECONDS = 5
#: Above this many no-cache paths the invalidation is ``/*``, which counts as one path.
MAX_INVALIDATION_PATHS = 50
MAX_REASON = 3000

#: Every key of the runtime config and how it is validated: the same table as
#: ``FIELDS`` in ``src/ui/src/runtime-config.ts`` (``scripts/tests/test_webui_deployer_template.py``
#: compares the two and the template's ``RuntimeConfig`` property).
FIELDS: Dict[str, str] = {
    "settingsParameter": "requiredString",
    "region": "requiredString",
    "userPoolId": "requiredString",
    "userPoolClientId": "requiredString",
    "identityPoolId": "requiredString",
    "apiBaseUrl": "url",
    "streamUrl": "optionalUrl",
    "cognitoDomain": "string",
    "externalIdpName": "string",
    "externalIdpAutoLogin": "boolean",
    "cloudFrontDomain": "optionalUrl",
    "shouldHideSignUp": "boolean",
    "enableQuickStartWidget": "boolean",
}

_CLIENTS: Dict[str, Any] = {}


class DeployError(Exception):
    """The deployment cannot proceed; the message says why."""


def client(service: str) -> Any:
    """One client per service per container, with standard retries."""
    if service not in _CLIENTS:
        _CLIENTS[service] = boto3.client(
            service,
            config=Config(
                retries={"max_attempts": 8, "mode": "standard"},
                max_pool_connections=UPLOAD_WORKERS * 2,
            ),
        )
    return _CLIENTS[service]


# --- the stack ------------------------------------------------------------------------


class Stack:
    """The stack that owns the resource, and its status, read once per invocation."""

    def __init__(self, event: Dict[str, Any]):
        self.stack_id = str(event.get("StackId", ""))
        self._read = False
        self._status: Optional[str] = None

    def status(self) -> Optional[str]:
        """The stack status, or ``None`` when it is unknown.

        Unknown means no CloudFormation stack has this id (the Terraform bridge) or
        the status could not be read; either is logged.
        """
        if self._read:
            return self._status
        self._read = True
        try:
            stacks = (
                client("cloudformation")
                .describe_stacks(StackName=self.stack_id)
                .get("Stacks")
                or []
            )
            self._status = stacks[0].get("StackStatus") if stacks else None
        except ClientError as error:
            message = str(error.response.get("Error", {}).get("Message", error))
            if "does not exist" in message:
                LOG.info("no CloudFormation stack has id %s", self.stack_id)
            else:
                LOG.warning("cannot read the stack status: %s", message)
            self._status = None
        except BotoCoreError as error:
            LOG.warning("cannot reach the CloudFormation API: %s", error)
            self._status = None
        return self._status


def in_rollback(status: Optional[str]) -> bool:
    return bool(status and status.startswith("UPDATE_ROLLBACK"))


def classify_delete(status: Optional[str]) -> str:
    """Why a Delete arrived, read from the stack status, in words for the log."""
    if status is None:
        return (
            "no CloudFormation stack status (Terraform, or the status was unreadable)"
        )
    if status == "DELETE_IN_PROGRESS":
        return "the stack is being deleted; WebUIBucket and its contents are retained"
    if status == "ROLLBACK_IN_PROGRESS":
        return "a failed stack create is rolling back; WebUIBucket is retained"
    if in_rollback(status):
        return "an update that created this resource is rolling back"
    if status == "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS":
        return "an update renamed or removed this resource; its successor owns the UI"
    return f"unexpected stack status {status}"


def physical_id(event: Dict[str, Any]) -> str:
    """The id CloudFormation sent, else one fixed per stack and resource.

    A new id on an Update reads as a replacement, and CloudFormation then sends a
    Delete for the old one.
    """
    if event.get("PhysicalResourceId"):
        return str(event["PhysicalResourceId"])
    parts = str(event.get("StackId", "")).split("/")
    stack = parts[1] if len(parts) > 2 else ""
    logical = str(event.get("LogicalResourceId", "WebUIDeployment"))
    return f"{stack}-{logical}" if stack else logical


# --- runtime config -------------------------------------------------------------------


def _absolute_http_url(value: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(value)
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _boolean(name: str, value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value == "true":
        return True
    if value == "false":
        return False
    raise DeployError(
        f"RuntimeConfig.{name}: expected true or false, got {json.dumps(value)}"
    )


def runtime_config(values: Any) -> Dict[str, Any]:
    """The ``runtime-config.json`` document for the ``RuntimeConfig`` property.

    Refuses a missing or unknown key and a value the browser would refuse, so the
    template and the UI cannot drift apart without a failed deployment saying so.
    """
    if not isinstance(values, dict):
        raise DeployError("RuntimeConfig must be a map of the UI's runtime values")
    unknown = sorted(set(values) - set(FIELDS))
    missing = sorted(set(FIELDS) - set(values))
    if unknown or missing:
        raise DeployError(
            "RuntimeConfig does not match the UI's runtime config: "
            f"unknown {unknown or 'none'}, missing {missing or 'none'}"
        )
    config: Dict[str, Any] = {"schemaVersion": RUNTIME_CONFIG_SCHEMA}
    for name, kind in FIELDS.items():
        value = values[name]
        if kind == "boolean":
            config[name] = _boolean(name, value)
            continue
        if not isinstance(value, str):
            raise DeployError(f"RuntimeConfig.{name}: expected a string")
        if kind == "requiredString" and not value:
            raise DeployError(f"RuntimeConfig.{name} is empty")
        if kind == "url" and not _absolute_http_url(value):
            raise DeployError(
                f"RuntimeConfig.{name}: not an absolute http or https URL: {value!r}"
            )
        if kind == "optionalUrl" and value and not _absolute_http_url(value):
            raise DeployError(
                f"RuntimeConfig.{name}: not empty and not an absolute http or https "
                f"URL: {value!r}"
            )
        config[name] = value
    return config


# --- the bundle -----------------------------------------------------------------------


def writable(key: str) -> bool:
    """True for a key this handler may write or delete: never under ``features/``."""
    return bool(key) and not key.startswith(FEATURES_PREFIX)


def _safe_path(path: Any) -> bool:
    if not isinstance(path, str) or not path or len(path) > 512:
        return False
    if path.startswith("/") or "\\" in path or "\x00" in path:
        return False
    parts = path.split("/")
    return all(part not in ("", ".", "..") for part in parts)


def cache_control(path: str, cache_class: Any) -> str:
    """The ``Cache-Control`` a file is written with.

    The bundle manifest's class is applied only where it is safe: nothing outside
    the hashed files under ``assets/`` is ever immutable, whatever the manifest says,
    because an immutable ``index.html`` would pin a browser to one release.
    """
    if cache_class == "immutable" and HASHED_ASSET.match(path):
        return CACHE_IMMUTABLE
    return CACHE_NO_CACHE


class Bundle:
    """A bundle zip, read and checked against its own manifest."""

    def __init__(self, data: bytes):
        if len(data) > MAX_BUNDLE_BYTES:
            raise DeployError(f"the bundle is {len(data)} bytes, over the limit")
        try:
            self._zip = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as error:
            raise DeployError(f"the bundle is not a zip file: {error}") from None
        infos = [i for i in self._zip.infolist() if not i.is_dir()]
        if len(infos) > MAX_FILES:
            raise DeployError(f"the bundle holds {len(infos)} files, over the limit")
        if sum(i.file_size for i in infos) > MAX_UNPACKED_BYTES:
            raise DeployError("the bundle unpacks to more than the limit")
        names = [i.filename for i in infos]
        if BUNDLE_MANIFEST not in names:
            raise DeployError(f"the bundle has no {BUNDLE_MANIFEST}")
        try:
            manifest = json.loads(self._zip.read(BUNDLE_MANIFEST))
        except ValueError as error:
            raise DeployError(f"{BUNDLE_MANIFEST} is not JSON: {error}") from None
        if (
            not isinstance(manifest, dict)
            or manifest.get("schemaVersion") != BUNDLE_SCHEMA
        ):
            raise DeployError(
                f"{BUNDLE_MANIFEST} has schema version "
                f"{manifest.get('schemaVersion') if isinstance(manifest, dict) else None!r}; "
                f"this deployer reads {BUNDLE_SCHEMA}"
            )
        self.bundle_id = str(manifest.get("bundle") or "")
        files = manifest.get("files")
        if not isinstance(files, list) or not files:
            raise DeployError(f"{BUNDLE_MANIFEST} lists no files")
        self.files: Dict[str, Dict[str, Any]] = {}
        for entry in files:
            path = entry.get("path") if isinstance(entry, dict) else None
            if not isinstance(path, str) or not _safe_path(path):
                raise DeployError(f"{BUNDLE_MANIFEST} lists an unsafe path {path!r}")
            content_type = entry.get("contentType")
            if (
                not isinstance(content_type, str)
                or not content_type
                or len(content_type) > 128
                or any(c in content_type for c in "\r\n")
            ):
                raise DeployError(
                    f"{path}: content type {content_type!r} is not usable"
                )
            if not writable(path) or path in (RECORD_KEY, RUNTIME_CONFIG_KEY):
                raise DeployError(
                    f"the bundle may not carry {path}: the deployment owns that key"
                )
            if path.startswith(ENCRYPTION_MARKER_PREFIX):
                raise DeployError(f"the bundle may not carry {path}")
            digest = entry.get("sha256")
            if not isinstance(digest, str) or not SHA256_HEX.fullmatch(digest):
                raise DeployError(f"{path}: the manifest gives no SHA-256")
            if path in self.files:
                raise DeployError(f"{BUNDLE_MANIFEST} lists {path} twice")
            self.files[path] = entry
        if INDEX_KEY not in self.files:
            raise DeployError(f"the bundle has no {INDEX_KEY}")
        listed = set(self.files) | {BUNDLE_MANIFEST}
        if set(names) != listed:
            raise DeployError(
                f"the zip and {BUNDLE_MANIFEST} disagree: in the zip only "
                f"{sorted(set(names) - listed)[:5]}, listed only "
                f"{sorted(listed - set(names))[:5]}"
            )

    def read(self, path: str) -> bytes:
        data = self._zip.read(path)
        entry = self.files.get(path)
        if entry is not None:
            if hashlib.sha256(data).hexdigest() != entry["sha256"]:
                raise DeployError(f"{path} does not match its SHA-256 in the manifest")
        return data

    def keys(self) -> Set[str]:
        """Every key this bundle writes, including the deployment's own files."""
        return set(self.files) | {BUNDLE_MANIFEST, RUNTIME_CONFIG_KEY}

    def upload_order(self) -> List[List[str]]:
        """Waves of keys, each uploaded only after the one before has finished."""
        immutable = sorted(
            p
            for p in self.files
            if cache_control(p, self.files[p].get("cacheClass")) == CACHE_IMMUTABLE
        )
        rest = sorted(p for p in self.files if p not in immutable and p != INDEX_KEY)
        return [immutable, rest + [BUNDLE_MANIFEST], [RUNTIME_CONFIG_KEY], [INDEX_KEY]]


def load_bundle(bucket: str, key: str) -> Bundle:
    if not bucket or not key:
        raise DeployError("BundleBucket and BundleKey are required")
    try:
        body = client("s3").get_object(Bucket=bucket, Key=key)["Body"].read()
    except ClientError as error:
        raise DeployError(
            f"cannot read the web UI bundle s3://{bucket}/{key}: "
            f"{error.response.get('Error', {}).get('Code', error)}"
        ) from None
    return Bundle(body)


# --- the bucket -----------------------------------------------------------------------


def encryption_args(kms_key_arn: str) -> Dict[str, Any]:
    if not kms_key_arn:
        return {}
    return {
        "ServerSideEncryption": "aws:kms",
        "SSEKMSKeyId": kms_key_arn,
        "BucketKeyEnabled": True,
    }


def put(
    bucket: str,
    key: str,
    body: bytes,
    content_type: str,
    cache: str,
    kms_key_arn: str,
) -> None:
    if not writable(key):
        raise DeployError(f"refusing to write {key}")
    client("s3").put_object(
        Bucket=bucket,
        Key=key,
        Body=body,
        ContentType=content_type,
        CacheControl=cache,
        **encryption_args(kms_key_arn),
    )


def _code(error: ClientError) -> str:
    return str(error.response.get("Error", {}).get("Code", ""))


def read_record(bucket: str) -> Optional[Dict[str, Any]]:
    """The deployment record, or ``None`` when there is none or it is unreadable.

    An unreadable record is treated as absent, which makes the cleanup delete
    nothing; it is never a reason to fail the deployment.
    """
    try:
        body = client("s3").get_object(Bucket=bucket, Key=RECORD_KEY)["Body"].read()
    except ClientError as error:
        if _code(error) not in ("NoSuchKey", "404"):
            LOG.warning("cannot read %s: %s", RECORD_KEY, _code(error))
        return None
    try:
        record = json.loads(body)
    except ValueError:
        LOG.warning("%s is not JSON; treating it as absent", RECORD_KEY)
        return None
    if not isinstance(record, dict) or record.get("schemaVersion") != RECORD_SCHEMA:
        LOG.warning("%s has an unknown schema; treating it as absent", RECORD_KEY)
        return None
    return record


def write_record(bucket: str, record: Dict[str, Any], kms_key_arn: str) -> None:
    put(
        bucket,
        RECORD_KEY,
        json.dumps(record, indent=2, sort_keys=True).encode(),
        "application/json",
        "no-store",
        kms_key_arn,
    )


def generation_files(record: Optional[Dict[str, Any]], name: str) -> Set[str]:
    generation = (record or {}).get(name)
    if not isinstance(generation, dict):
        return set()
    files = generation.get("files")
    if not isinstance(files, list):
        return set()
    return {f for f in files if isinstance(f, str) and _safe_path(f)}


def current_versions(bucket: str, keys: Iterable[str]) -> Dict[str, Optional[str]]:
    """Each key's current version id, or ``None`` for a key that does not exist."""
    versions: Dict[str, Optional[str]] = {}
    for key in sorted(keys):
        try:
            head = client("s3").head_object(Bucket=bucket, Key=key)
            versions[key] = head.get("VersionId") or "null"
        except ClientError as error:
            if _code(error) in ("404", "NoSuchKey", "NotFound"):
                versions[key] = None
            else:
                raise
    return versions


def stale_keys(record: Optional[Dict[str, Any]], new_keys: Set[str]) -> List[str]:
    """Keys two generations old that neither the replaced nor the new one uses."""
    two_back = generation_files(record, "previous")
    replaced = generation_files(record, "current")
    return sorted(
        k
        for k in two_back - replaced - new_keys
        if writable(k)
        and k not in NEVER_DELETED
        and not k.startswith(ENCRYPTION_MARKER_PREFIX)
    )


def delete_keys(bucket: str, keys: List[str]) -> Tuple[int, List[str]]:
    """Delete ``keys`` in batches; returns (deleted, failed)."""
    deleted, failed = 0, []
    for start in range(0, len(keys), 1000):
        batch = [k for k in keys[start : start + 1000] if writable(k)]
        if not batch:
            continue
        response = client("s3").delete_objects(
            Bucket=bucket,
            Delete={"Objects": [{"Key": k} for k in batch], "Quiet": True},
        )
        errors = [e.get("Key", "") for e in response.get("Errors") or []]
        failed.extend(errors)
        deleted += len(batch) - len(errors)
    return deleted, failed


def marker_key(kms_key_arn: str) -> str:
    digest = hashlib.sha256(kms_key_arn.encode()).hexdigest()[:16]
    return f"{ENCRYPTION_MARKER_PREFIX}{digest}"


def _exists(bucket: str, key: str) -> bool:
    try:
        client("s3").head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as error:
        if _code(error) in ("404", "NoSuchKey", "NotFound"):
            return False
        raise


def reencrypt(bucket: str, kms_key_arn: str) -> Dict[str, Any]:
    """Copy every object outside ``features/`` that is not under the key onto itself."""
    marker = marker_key(kms_key_arn)
    if _exists(bucket, marker):
        return {"skipped": True, "copied": 0, "failed": 0}
    copied, failed = 0, 0
    paginator = client("s3").get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket):
        for item in page.get("Contents") or []:
            key = item["Key"]
            if not writable(key) or key.startswith(ENCRYPTION_MARKER_PREFIX):
                continue
            try:
                head = client("s3").head_object(Bucket=bucket, Key=key)
                if (
                    head.get("ServerSideEncryption") == "aws:kms"
                    and head.get("SSEKMSKeyId") == kms_key_arn
                ):
                    continue
                client("s3").copy_object(
                    Bucket=bucket,
                    Key=key,
                    CopySource={"Bucket": bucket, "Key": key},
                    MetadataDirective="COPY",
                    **encryption_args(kms_key_arn),
                )
                copied += 1
            except ClientError as error:
                LOG.warning("could not re-encrypt %s: %s", key, _code(error))
                failed += 1
    if not failed:
        put(bucket, marker, b"", "text/plain", "no-store", kms_key_arn)
    else:
        LOG.warning(
            "%s objects were not re-encrypted; the next deployment retries", failed
        )
    return {"skipped": False, "copied": copied, "failed": failed}


def invalidate(distribution_id: str, paths: List[str], token: str) -> Dict[str, Any]:
    """Invalidate ``paths`` and wait a bounded time for the invalidation."""
    items = sorted(set(paths))
    if len(items) > MAX_INVALIDATION_PATHS:
        items = ["/*"]
    cloudfront = client("cloudfront")
    response = cloudfront.create_invalidation(
        DistributionId=distribution_id,
        InvalidationBatch={
            "Paths": {"Quantity": len(items), "Items": items},
            "CallerReference": token,
        },
    )
    invalidation_id = response["Invalidation"]["Id"]
    status = response["Invalidation"].get("Status", "")
    deadline = time.monotonic() + INVALIDATION_WAIT_SECONDS
    while status != "Completed" and time.monotonic() < deadline:
        time.sleep(INVALIDATION_POLL_SECONDS)
        status = cloudfront.get_invalidation(
            DistributionId=distribution_id, Id=invalidation_id
        )["Invalidation"]["Status"]
    if status != "Completed":
        LOG.warning(
            "invalidation %s is still %s after %ss; it completes on its own",
            invalidation_id,
            status,
            INVALIDATION_WAIT_SECONDS,
        )
    return {"id": invalidation_id, "status": status, "paths": items}


def invalidation_paths(bundle: Bundle) -> List[str]:
    """Every path a browser may hold a cached copy of: the no-cache files, and ``/``."""
    paths = {"/"}
    for wave in bundle.upload_order()[1:]:
        paths.update(f"/{key}" for key in wave)
    return sorted(paths)


# --- deploy and undo --------------------------------------------------------------------


def deploy(event: Dict[str, Any], stack: Stack) -> Dict[str, Any]:
    props = event.get("ResourceProperties") or {}
    bucket = str(props.get("WebUIBucket") or "")
    if not bucket:
        raise DeployError("WebUIBucket is required")
    kms_key_arn = str(props.get("KmsKeyArn") or "")
    distribution_id = str(props.get("DistributionId") or "")
    config = runtime_config(props.get("RuntimeConfig"))
    bundle = load_bundle(
        str(props.get("BundleBucket") or ""), str(props.get("BundleKey") or "")
    )
    record = read_record(bucket)
    request_type = str(event.get("RequestType"))
    pid = physical_id(event)

    # What a Create overwrites, so a rollback can put it back (see the module doc).
    overwritten: Dict[str, Optional[str]] = {}
    if request_type == "Create":
        mutable = [k for wave in bundle.upload_order()[1:] for k in wave]
        overwritten = current_versions(bucket, mutable + [RECORD_KEY])
        # Recorded before the first object it describes is overwritten, so a Create
        # that fails part-way can still be undone by the rollback's Delete. The
        # generations are carried over unchanged, so a cleanup reading this record
        # sees what it saw before.
        write_record(
            bucket,
            {
                "schemaVersion": RECORD_SCHEMA,
                "current": (record or {}).get("current"),
                "previous": (record or {}).get("previous"),
                "deployment": {
                    "physicalResourceId": pid,
                    "requestType": request_type,
                    "requestId": event.get("RequestId"),
                    "stackStatus": stack.status(),
                    "overwritten": overwritten,
                    "provisional": True,
                },
            },
            kms_key_arn,
        )

    config_body = (json.dumps(config, indent=2) + "\n").encode()

    def upload(key: str) -> None:
        if key == RUNTIME_CONFIG_KEY:
            put(
                bucket,
                key,
                config_body,
                "application/json",
                CACHE_NO_CACHE,
                kms_key_arn,
            )
            return
        data = bundle.read(key)
        if key == BUNDLE_MANIFEST:
            put(bucket, key, data, "application/json", CACHE_NO_CACHE, kms_key_arn)
            return
        entry = bundle.files[key]
        put(
            bucket,
            key,
            data,
            str(entry["contentType"]),
            cache_control(key, entry.get("cacheClass")),
            kms_key_arn,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=UPLOAD_WORKERS) as pool:
        for wave in bundle.upload_order():
            for future in [pool.submit(upload, key) for key in wave]:
                future.result()

    new_keys = bundle.keys()
    stale = stale_keys(record, new_keys)
    new_record = {
        "schemaVersion": RECORD_SCHEMA,
        "current": {"bundle": bundle.bundle_id, "files": sorted(new_keys)},
        "previous": (record or {}).get("current"),
        "deployment": {
            "physicalResourceId": pid,
            "requestType": request_type,
            "requestId": event.get("RequestId"),
            "stackStatus": stack.status(),
            "overwritten": overwritten,
        },
    }
    write_record(bucket, new_record, kms_key_arn)

    data: Dict[str, Any] = {
        "BundleId": bundle.bundle_id,
        "Files": str(len(bundle.files)),
        "Deleted": "0",
    }
    try:
        deleted, failed = delete_keys(bucket, stale)
        data["Deleted"] = str(deleted)
        if failed:
            LOG.warning(
                "could not delete %s stale objects: %s", len(failed), failed[:10]
            )
    except (ClientError, BotoCoreError) as error:
        LOG.warning("cleanup of earlier generations failed: %s", error)
    if kms_key_arn:
        try:
            result = reencrypt(bucket, kms_key_arn)
            data["Reencrypted"] = str(result["copied"])
        except (ClientError, BotoCoreError) as error:
            LOG.warning("re-encryption pass failed: %s", error)
    if distribution_id:
        try:
            token = (
                "webui-"
                + hashlib.sha256(
                    f"{pid}|{event.get('RequestId', '')}|{bundle.bundle_id}".encode()
                ).hexdigest()[:40]
            )
            data["InvalidationId"] = invalidate(
                distribution_id, invalidation_paths(bundle), token
            )["id"]
        except (ClientError, BotoCoreError) as error:
            LOG.warning("CloudFront invalidation failed: %s", error)
    LOG.info(
        "deployed bundle %s: %s files, %s stale deleted",
        bundle.bundle_id,
        len(bundle.files),
        data["Deleted"],
    )
    return data


def undo_create(event: Dict[str, Any]) -> str:
    """Put back what this resource's Create overwrote, if it was the last deployment."""
    props = event.get("ResourceProperties") or {}
    bucket = str(props.get("WebUIBucket") or "")
    if not bucket:
        return "no WebUIBucket property; nothing to put back"
    record = read_record(bucket)
    deployment = (record or {}).get("deployment") or {}
    if (
        deployment.get("physicalResourceId") != event.get("PhysicalResourceId")
        or deployment.get("requestType") != "Create"
    ):
        return "the last deployment was not this resource's Create; nothing to put back"
    overwritten = deployment.get("overwritten")
    if not isinstance(overwritten, dict):
        return "the record has no list of overwritten objects; nothing to put back"
    s3 = client("s3")
    restored, removed = 0, 0
    # index.html first, so the page that loads names the files that are put back.
    order = sorted(overwritten, key=lambda k: (k != INDEX_KEY, k == RECORD_KEY, k))
    for key in order:
        version = overwritten[key]
        if not isinstance(key, str) or not writable(key):
            continue
        if version:
            s3.copy_object(
                Bucket=bucket,
                Key=key,
                CopySource={"Bucket": bucket, "Key": key, "VersionId": str(version)},
                MetadataDirective="COPY",
            )
            restored += 1
        else:
            s3.delete_object(Bucket=bucket, Key=key)
            removed += 1
    return f"put back {restored} objects and removed {removed} this Create added"


def handle(event: Dict[str, Any]) -> Tuple[str, str, Dict[str, Any]]:
    """``(status, reason, data)`` for one request."""
    stack = Stack(event)
    request_type = event.get("RequestType")
    if request_type == "Delete":
        status = stack.status()
        why = classify_delete(status)
        if in_rollback(status):
            try:
                why = f"{why}: {undo_create(event)}"
            except (ClientError, BotoCoreError, DeployError) as error:
                LOG.exception("could not put back the previous UI")
                why = f"{why}: could not put back the previous UI ({error})"
        LOG.info("Delete: %s", why)
        return SUCCESS, why, {}
    if request_type not in ("Create", "Update"):
        raise DeployError(f"unknown RequestType {request_type!r}")
    try:
        data = deploy(event, stack)
        return SUCCESS, f"deployed web UI bundle {data['BundleId']}", data
    except Exception as error:
        if in_rollback(stack.status()):
            LOG.exception("deployment failed during a rollback; answering success")
            return SUCCESS, f"rollback: deployment failed and was skipped ({error})", {}
        raise


def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    logged = {k: v for k, v in event.items() if k != "ResponseURL"}
    LOG.info("event: %s", json.dumps(logged, default=str))
    try:
        status, reason, data = handle(event)
    except Exception as error:  # noqa: BLE001 - every failure must answer CloudFormation
        LOG.exception("failed")
        status, reason, data = FAILED, f"{type(error).__name__}: {error}", {}
    send(event, status, reason, data, context)
    return {"Status": status, "Reason": reason, "Data": data}


def send(
    event: Dict[str, Any],
    status: str,
    reason: str,
    data: Dict[str, Any],
    context: Any = None,
) -> None:
    """PUT the response to the pre-signed ``ResponseURL``, retrying a few times."""
    url = str(event.get("ResponseURL") or "")
    if not url:
        LOG.info("no ResponseURL; result %s %s", status, reason)
        return
    if not url.startswith("https://"):
        LOG.error("refusing a ResponseURL that is not https")
        return
    if context is not None and getattr(context, "log_stream_name", None):
        reason = f"{reason} (log stream {context.log_stream_name})"
    if len(reason) > MAX_REASON:
        reason = reason[: MAX_REASON - 3] + "..."
    body = json.dumps(
        {
            "Status": status,
            "Reason": reason,
            "PhysicalResourceId": physical_id(event),
            "StackId": event.get("StackId"),
            "RequestId": event.get("RequestId"),
            "LogicalResourceId": event.get("LogicalResourceId"),
            "NoEcho": False,
            "Data": data,
        }
    ).encode()
    request = urllib.request.Request(  # nosec B310 - https only, checked above
        url,
        data=body,
        method="PUT",
        headers={"Content-Type": "", "Content-Length": str(len(body))},
    )
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # nosec B310
                LOG.info("response sent: %s %s", status, response.status)
                return
        except (urllib.error.URLError, OSError) as error:
            LOG.warning(
                "sending the response failed (attempt %s): %s", attempt + 1, error
            )
            time.sleep(2**attempt)
    LOG.error("could not send the response to CloudFormation")
