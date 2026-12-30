# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Publish, deploy and delete the accelerator as a Terraform module.

``idp-cli publish --terraform`` translates the published main template with the
translator in ``terraform/translator`` (not an installed package, so it runs as a
subprocess with that directory on ``PYTHONPATH``), zips the module tree
deterministically and uploads it beside the templates::

    <prefix>/<version>/terraform/idp-terraform-<version>.zip
    <prefix>/<version>/terraform/idp-terraform-<version>.zip.sha256
    <prefix>/terraform/idp-terraform-latest.json   {"version", "moduleUrl", "sha256"}

``idp-cli deploy --terraform`` writes a root configuration that calls that module,
runs ``init`` (with ``-upgrade`` only when the module changed), saves a
plan, refuses it if it would delete or replace a resource CloudFormation
retains or one that holds data (unless told otherwise), and applies exactly
that plan; ``idp-cli delete --terraform`` empties the
deployment's buckets, removes the resources CloudFormation would have retained
from the state, and runs ``destroy``. The module's ``idp-terraform.json`` (written
by the translator, at the root of the zip) supplies the CloudFormation-parameter
to Terraform-variable map, the retained addresses and the stateful ones.

The pure functions here (URL and key construction, the zip, parameter mapping,
the root configuration, the retained-address selection) carry the logic and are
what the unit tests exercise; :class:`TerraformRunner` is the thin subprocess
wrapper around the ``terraform`` or ``tofu`` binary.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from idp_sdk.exceptions import IDPConfigurationError, IDPStackError

logger = logging.getLogger(__name__)

MANIFEST_NAME = "idp-terraform.json"
POINTER_NAME = "idp-terraform-latest.json"
VERSIONS_INDEX_NAME = "idp-terraform-versions.json"
#: Format of the versions index; bumped only for an incompatible change.
VERSIONS_INDEX_SCHEMA = 1
#: How many times a conditional write of the versions index is retried after
#: another publish changed it between the read and the write.
VERSIONS_INDEX_ATTEMPTS = 8
#: A release version. Its index entry is immutable once written; any other
#: version (``0.6.16.dev1``, ``0.7.0rc1``) is a pre-release that may be
#: republished with different contents.
RELEASE_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
# Template variants ``publish --headless`` / ``--govcloud`` produce, each
# published as its own module beside the standard one.
VARIANTS = ("headless", "govcloud")
ROOT_MARKER = "# Managed by idp-cli (idp-cli deploy --terraform)."
MODULE_PREFIX = "module.idp."
#: The oldest OpenTofu release the module supports. A release that renames a
#: custom resource forgets the old one with ``removed { lifecycle { destroy =
#: false } }``, and OpenTofu before 1.10.0 cannot parse the ``lifecycle``
#: sub-block. The module's ``required_version`` cannot say so, because Terraform
#: (supported from 1.7) reads the same constraint, so :meth:`TerraformRunner.init`
#: refuses an older OpenTofu instead. Keep the minor release in step with
#: ``OPENTOFU_FLOOR_VERSION`` in the Makefile (scripts/tests/test_terraform_check.py).
OPENTOFU_MIN_VERSION = (1, 10, 0)
_VERSION_LINE = re.compile(r"^(OpenTofu|Terraform) v(\d+)\.(\d+)\.(\d+)", re.M)
# Directories never shipped in the module zip: provider caches and build scratch.
ZIP_SKIP_DIRS = frozenset({".terraform", ".build"})
# 1980-01-01 is the earliest timestamp a zip entry can carry.
_ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)

_S3_PATH_STYLE = re.compile(
    r"^https://s3[.-]([a-z0-9-]+)\.amazonaws\.com(?:\.cn)?/([^/]+)/(.+)$"
)
_S3_VHOST_STYLE = re.compile(
    r"^https://([^/]+?)\.s3[.-]([a-z0-9-]+)\.amazonaws\.com(?:\.cn)?/(.+)$"
)


# ---------------------------------------------------------------------------
# Keys, URLs and the pointer
# ---------------------------------------------------------------------------


def check_variant(variant: Optional[str]) -> Optional[str]:
    """``None`` (the standard template) or one of :data:`VARIANTS`."""
    if variant is not None and variant not in VARIANTS:
        raise IDPConfigurationError(
            f"unknown Terraform module variant {variant!r}; expected one of "
            + ", ".join(VARIANTS)
        )
    return variant


def _stem(variant: Optional[str]) -> str:
    """``idp-terraform`` or ``idp-terraform-<variant>``."""
    check_variant(variant)
    return f"idp-terraform-{variant}" if variant else "idp-terraform"


def module_zip_key(prefix: str, version: str, variant: Optional[str] = None) -> str:
    return f"{prefix}/{version}/terraform/{_stem(variant)}-{version}.zip"


def pointer_key(prefix: str, variant: Optional[str] = None) -> str:
    return f"{prefix}/terraform/{_stem(variant)}-latest.json"


def versions_index_key(prefix: str, variant: Optional[str] = None) -> str:
    return f"{prefix}/terraform/{_stem(variant)}-versions.json"


def versions_index_url_for_pointer(pointer_url: str) -> str:
    """The versions index beside a latest pointer (same bucket, same variant)."""
    base, sep, name = pointer_url.rpartition("/")
    if not sep or not name.endswith("-latest.json"):
        raise IDPConfigurationError(
            f"cannot derive a versions index URL from {pointer_url}"
        )
    return f"{base}/{name.removesuffix('-latest.json')}-versions.json"


def variant_template_key(prefix: str, variant: Optional[str] = None) -> str:
    """Where ``publish`` puts the main template of a variant."""
    check_variant(variant)
    return f"{prefix}/idp-{variant or 'main'}.yaml"


def s3_https_url(region: str, bucket: str, key: str) -> str:
    """The path-style HTTPS URL the template URLs use."""
    suffix = "amazonaws.com.cn" if region.startswith("cn-") else "amazonaws.com"
    return f"https://s3.{region}.{suffix}/{bucket}/{key}"


def parse_s3_https_url(url: str) -> Optional[Tuple[str, str, str]]:
    """(region, bucket, key) for an S3 HTTPS URL, or None for any other URL."""
    m = _S3_PATH_STYLE.match(url)
    if m:
        return m.group(1), m.group(2), m.group(3)
    m = _S3_VHOST_STYLE.match(url)
    if m:
        return m.group(2), m.group(1), m.group(3)
    return None


def build_pointer(version: str, module_url: str, sha256: str) -> Dict[str, str]:
    return {"version": version, "moduleUrl": module_url, "sha256": sha256}


def sha256_file_body(sha256: str, zip_name: str) -> str:
    """``sha256sum`` format, so ``sha256sum -c`` reads it."""
    return f"{sha256}  {zip_name}\n"


def default_pointer_url(template_url: str, variant: Optional[str] = None) -> str:
    """The pointer URL beside a default template URL.

    The CloudFormation deploy defaults to ``<bucket>/<prefix>/idp-main.yaml`` for
    the region; the Terraform module's pointer is
    ``<bucket>/<prefix>/terraform/idp-terraform-latest.json``, and a variant's is
    ``<bucket>/<prefix>/terraform/idp-terraform-<variant>-latest.json``.
    """
    base, sep, _ = template_url.rpartition("/")
    if not sep:
        raise IDPConfigurationError(f"cannot derive a pointer URL from {template_url}")
    return f"{base}/terraform/{_stem(variant)}-latest.json"


def terraform_module_source(url: str) -> str:
    """The ``source`` to write for a module URL.

    Terraform's plain HTTPS getter sends no credentials, so it can read only a
    public object. An S3 URL is therefore written with the ``s3::`` getter, which
    signs with the caller's AWS credentials. That getter parses the region and
    bucket out of the host and path and calls the S3 API itself, and it reads a
    three-label ``s3-<region>.amazonaws.com`` host as path style; it misreads
    ``s3.<region>.amazonaws.com`` (four labels) as a virtual-hosted bucket named
    ``s3``. So the path-style dash form is written whatever form was given.
    """
    if url.startswith("s3::"):
        return url
    parsed = parse_s3_https_url(url)
    if not parsed:
        return url
    region, bucket, key = parsed
    suffix = "amazonaws.com.cn" if region.startswith("cn-") else "amazonaws.com"
    return f"s3::https://s3-{region}.{suffix}/{bucket}/{key}"


# ---------------------------------------------------------------------------
# The module zip
# ---------------------------------------------------------------------------


def iter_module_files(root: Path) -> List[Tuple[str, Path]]:
    """(archive name, path) for every file under ``root``, sorted, skipping
    :data:`ZIP_SKIP_DIRS` at any depth."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in ZIP_SKIP_DIRS)
        for name in filenames:
            path = Path(dirpath) / name
            out.append((path.relative_to(root).as_posix(), path))
    return sorted(out)


def deterministic_module_zip(root: Path) -> bytes:
    """Zip a module tree so the same files always give the same bytes: sorted
    entries, a fixed timestamp, fixed permissions and a fixed compression level."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, path in iter_module_files(root):
            info = zipfile.ZipInfo(name, date_time=_ZIP_EPOCH)
            info.create_system = 3
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, path.read_bytes(), compresslevel=9)
    return buf.getvalue()


def manifest_from_zip(data: bytes) -> Dict[str, Any]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return json.loads(zf.read(MANIFEST_NAME))
    except KeyError as e:
        raise IDPConfigurationError(
            f"the Terraform module has no {MANIFEST_NAME} at its root"
        ) from e
    except zipfile.BadZipFile as e:
        raise IDPConfigurationError("the Terraform module is not a zip file") from e


# ---------------------------------------------------------------------------
# Translation (publish)
# ---------------------------------------------------------------------------


#: Modules the translator imports that are not part of the SDK's own
#: dependencies. They come from the SDK's ``terraform`` extra.
TRANSLATOR_MODULES = ("samtranslator", "yaml")


def translator_command(
    source_dir: str,
    template_path: str,
    out_dir: str,
    nested_cache: str,
    version: str,
    previous_manifest: Optional[str] = None,
    previous_module: Optional[str] = None,
) -> Tuple[List[str], Dict[str, str]]:
    """The translator invocation and its environment.

    The published template is translated online: nested templates are fetched
    by ``TemplateURL`` into ``nested_cache``. The same template labels the
    deployment, at ``version``. ``previous_manifest`` is the path of the
    previous release's ``idp-terraform.json``, from which the translator writes
    ``moved`` blocks for resources whose address changed. ``previous_module``
    is the path of that release's module zip, from which the translator reads
    the inline policy names a manifest before format 3 does not record. The
    checkout's ``template.yaml`` supplies the scanner suppressions carried into
    the module.
    """
    translator = Path(source_dir) / "terraform" / "translator"
    if not (translator / "idp_tf" / "cli.py").is_file():
        raise IDPConfigurationError(
            f"Terraform translator not found at {translator}; --terraform needs a "
            "source checkout that contains terraform/translator"
        )
    missing = [m for m in TRANSLATOR_MODULES if importlib.util.find_spec(m) is None]
    if missing:
        raise IDPConfigurationError(
            f"The Terraform translator needs {', '.join(missing)}, which this "
            "Python environment does not have. Install the SDK's terraform extra "
            '(pip install -e "lib/idp_sdk[terraform]", which `make setup` does), '
            "or publish without --terraform."
        )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        p for p in (str(translator), env.get("PYTHONPATH", "")) if p
    )
    cmd = [
        sys.executable,
        "-m",
        "idp_tf.cli",
        template_path,
        "--out",
        out_dir,
        "--nested-cache",
        nested_cache,
        "--label-template",
        template_path,
        "--version",
        version,
    ]
    if previous_manifest:
        cmd += ["--previous-manifest", previous_manifest]
    if previous_module:
        cmd += ["--previous-module", previous_module]
    # The published template has lost its comments, so the scanner suppressions
    # the module carries are read from the source template it was packaged from.
    source_template = Path(source_dir) / "template.yaml"
    if source_template.is_file():
        cmd += ["--suppressions-source", str(source_template)]
    return cmd, env


def previous_release_manifest(
    s3, bucket: str, prefix: str, variant: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """The ``idp-terraform.json`` of the module the bucket's latest pointer names
    (see :func:`previous_release_module`).

    Publishing calls :func:`previous_release_module` instead, because the
    translator needs the module as well as its manifest, so nothing in this
    repository calls this. It is kept because its tests are the ones that pin
    the behaviour the two share: the pointer key for each variant, the absent
    pointer meaning a first publish, and an unreadable pointer failing rather
    than translating without the previous release's moves."""
    data = previous_release_module(s3, bucket, prefix, variant)
    return None if data is None else manifest_from_zip(data)


def previous_release_module(
    s3, bucket: str, prefix: str, variant: Optional[str] = None
) -> Optional[bytes]:
    """The zip of the module the bucket's latest pointer names, checksum-verified.

    Publishing reads it before uploading the new module, so it is the previous
    release's. ``None`` when there is no pointer yet (the first publish of a
    module to this bucket and prefix). Any other failure raises: translating
    without it would silently omit the ``moved`` blocks an upgrade needs.
    """
    key = pointer_key(prefix, variant)
    try:
        body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    except Exception as e:  # noqa: BLE001 - only an absent pointer is expected
        code = getattr(e, "response", {}).get("Error", {}).get("Code", "")
        if code in ("NoSuchKey", "404", "NotFound"):
            logger.info("no previous Terraform module at s3://%s/%s", bucket, key)
            return None
        raise IDPStackError(
            f"cannot read the previous Terraform pointer s3://{bucket}/{key}: {e}"
        ) from e
    module_url, sha = resolve_pointer(json.loads(body))
    data = load_module_zip(module_url, sha, lambda region: s3)
    manifest_from_zip(data)  # raises if the zip carries no manifest
    return data


def translate_published_template(
    source_dir: str,
    template_path: str,
    work_dir: str,
    version: str,
    previous_manifest: Optional[Dict[str, Any]] = None,
    previous_module: Optional[bytes] = None,
) -> Path:
    """Translate the published main template into ``<work_dir>/module``.

    ``previous_manifest`` (the previous release's ``idp-terraform.json``) makes
    the translator generate ``moved`` blocks for addresses that changed;
    ``previous_module`` (that release's module zip) supplies the inline policy
    names an older manifest does not record."""
    work = Path(work_dir)
    out = work / "module"
    cache = work / "nested-cache"
    for d in (out, cache):
        if d.exists():
            shutil.rmtree(d)
    work.mkdir(parents=True, exist_ok=True)
    previous_path = None
    if previous_manifest is not None:
        previous_path = work / "previous-idp-terraform.json"
        previous_path.write_text(json.dumps(previous_manifest))
    module_path = None
    if previous_module is not None:
        module_path = work / "previous-module.zip"
        module_path.write_bytes(previous_module)
    cmd, env = translator_command(
        source_dir,
        template_path,
        str(out),
        str(cache),
        version,
        str(previous_path) if previous_path else None,
        str(module_path) if module_path else None,
    )
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True)
    for line in (proc.stdout or "").splitlines():
        logger.info("translator: %s", line)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise IDPStackError(f"Terraform translation failed: {detail}")
    if not (out / MANIFEST_NAME).is_file():
        raise IDPStackError(f"the translator wrote no {MANIFEST_NAME} in {out}")
    return out


def _put(
    s3,
    bucket: str,
    key: str,
    body: bytes,
    content_type: str,
    public: bool,
    **conditions: str,
):
    """Upload one object. ``conditions`` (``IfMatch`` / ``IfNoneMatch``) are
    passed to every attempt, including the retry without an ACL."""
    kwargs = {"Bucket": bucket, "Key": key, "Body": body, "ContentType": content_type}
    kwargs.update(conditions)
    if not public:
        s3.put_object(**kwargs)
        return
    try:
        s3.put_object(**kwargs, ACL="public-read")
    except Exception as e:  # noqa: BLE001 - only the ownership refusal is retried
        if _error_code(e) not in (
            "AccessControlListNotSupported",
            "InvalidBucketAclWithObjectOwnership",
        ):
            raise
        # BucketOwnerEnforced: anonymous read, if any, comes from the bucket policy.
        s3.put_object(**kwargs)


def _make_public(s3, bucket: str, key: str) -> None:
    """Apply ``public-read`` to an object a public publish left as it was.

    A bucket that refuses ACLs (BucketOwnerEnforced) gets its anonymous read,
    if any, from the bucket policy, as in :func:`_put`.
    """
    try:
        s3.put_object_acl(Bucket=bucket, Key=key, ACL="public-read")
    except Exception as e:  # noqa: BLE001 - only the ownership refusal is expected
        if _error_code(e) not in (
            "AccessControlListNotSupported",
            "InvalidBucketAclWithObjectOwnership",
        ):
            raise


# ---------------------------------------------------------------------------
# The versions index (publish)
# ---------------------------------------------------------------------------


def is_release_version(version: str) -> bool:
    return bool(RELEASE_VERSION_RE.fullmatch(version))


def _version_sort_key(version: str) -> Tuple[Tuple[int, ...], str]:
    """Numeric order of the leading ``X.Y.Z``, then the full string."""
    m = re.match(r"^(\d+(?:\.\d+)*)", version)
    nums = tuple(int(p) for p in m.group(1).split(".")) if m else ()
    return nums, version


def build_index_entry(
    version: str,
    module_key: str,
    sha256: str,
    release_date: str,
) -> Dict[str, str]:
    return {
        "version": version,
        "moduleKey": module_key,
        "sha256": sha256,
        "releaseDate": release_date,
    }


def empty_versions_index() -> Dict[str, Any]:
    return {"schemaVersion": VERSIONS_INDEX_SCHEMA, "versions": []}


def check_versions_index(index: Any, where: str) -> Dict[str, Any]:
    """The index if it has the shape this SDK writes, else an error naming it."""
    if (
        not isinstance(index, dict)
        or not isinstance(index.get("versions"), list)
        or not all(
            isinstance(e, dict) and isinstance(e.get("version"), str)
            for e in index["versions"]
        )
    ):
        raise IDPStackError(f"the Terraform versions index {where} is malformed")
    schema = index.get("schemaVersion")
    if schema != VERSIONS_INDEX_SCHEMA:
        raise IDPStackError(
            f"the Terraform versions index {where} has schemaVersion {schema!r}; "
            f"this SDK reads and writes {VERSIONS_INDEX_SCHEMA}"
        )
    return index


def merge_index_entry(
    index: Dict[str, Any], entry: Dict[str, str], where: str = ""
) -> Optional[Dict[str, Any]]:
    """``index`` with ``entry`` added, or ``None`` when it is already there.

    Never drops another version's entry. A release version
    (:data:`RELEASE_VERSION_RE`) whose entry records a different checksum is
    refused: its zip is meant to be immutable. A pre-release version's entry is
    replaced, because a development build republishes the same version.
    """
    versions = [dict(e) for e in index["versions"]]
    for i, existing in enumerate(versions):
        if existing["version"] != entry["version"]:
            continue
        if existing.get("sha256") == entry["sha256"]:
            return None
        if is_release_version(entry["version"]):
            raise IDPStackError(
                f"version {entry['version']} is already published{where} with "
                f"sha256 {existing.get('sha256')}, and this module's is "
                f"{entry['sha256']}. A release version's module is immutable: "
                "publish it as a new version, or as a pre-release version "
                "(for example X.Y.Z.dev1) while iterating."
            )
        versions[i] = dict(entry)
        break
    else:
        versions.append(dict(entry))
    versions.sort(key=lambda e: _version_sort_key(e["version"]))
    return {**index, "schemaVersion": VERSIONS_INDEX_SCHEMA, "versions": versions}


def read_versions_index(
    s3, bucket: str, key: str
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """``(index, ETag)``, or ``(None, None)`` when there is no index yet."""
    try:
        resp = s3.get_object(Bucket=bucket, Key=key)
    except Exception as e:  # noqa: BLE001 - only an absent index is expected
        if _error_code(e) in ("NoSuchKey", "404"):
            return None, None
        raise IDPStackError(
            f"cannot read the Terraform versions index s3://{bucket}/{key}: {e}"
        ) from e
    where = f"s3://{bucket}/{key}"
    try:
        index = json.loads(resp["Body"].read())
    except ValueError as e:
        raise IDPStackError(f"the Terraform versions index {where} is not JSON") from e
    return check_versions_index(index, where), resp["ETag"]


def discover_published_modules(
    s3, bucket: str, prefix: str, variant: Optional[str] = None
) -> List[Dict[str, str]]:
    """Index entries for the modules already under ``<prefix>/<version>/``.

    Used once, when a bucket's index is created, so releases published before
    the index existed are listed in it. A version directory counts only when it
    holds that version's ``.zip.sha256`` with a well-formed digest; its release
    date is that file's last-modified date.
    """
    found: List[Dict[str, str]] = []
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=f"{prefix}/", Delimiter="/"):
        for common in page.get("CommonPrefixes") or []:
            version = common["Prefix"][len(prefix) + 1 :].rstrip("/")
            if not version or version == "terraform":
                continue
            zip_key = module_zip_key(prefix, version, variant)
            try:
                resp = s3.get_object(Bucket=bucket, Key=f"{zip_key}.sha256")
            except Exception as e:  # noqa: BLE001 - only an absent file is expected
                if _error_code(e) in ("NoSuchKey", "404"):
                    continue
                raise IDPStackError(
                    f"cannot read s3://{bucket}/{zip_key}.sha256: {e}"
                ) from e
            text = resp["Body"].read().decode("utf-8", "replace").split()
            digest = text[0].lower() if text else ""
            if not _SHA256_HEX_RE.match(digest):
                logger.warning("skipping %s.sha256: no SHA-256 digest in it", zip_key)
                continue
            found.append(
                build_index_entry(
                    version, zip_key, digest, resp["LastModified"].date().isoformat()
                )
            )
    return found


def _supports_conditional_put(s3) -> bool:
    members = s3.meta.service_model.operation_model("PutObject").input_shape.members
    return "IfMatch" in members and "IfNoneMatch" in members


#: Error codes meaning another writer changed the index between our read and
#: our write: a failed precondition, a concurrent conditional write, or the
#: object we read being deleted.
_INDEX_RACE_CODES = frozenset(
    {"PreconditionFailed", "412", "ConditionalRequestConflict", "409", "NoSuchKey"}
)


def update_versions_index(
    s3,
    *,
    bucket: str,
    key: str,
    entry: Dict[str, str],
    public: bool = False,
    attempts: int = VERSIONS_INDEX_ATTEMPTS,
    seed: Callable[[], List[Dict[str, str]]] = lambda: [],
) -> Dict[str, Any]:
    """Add ``entry`` to the index at ``key`` and return the index written.

    Read, merge, then write conditionally on the ETag read (``If-Match``), or on
    there being no object (``If-None-Match: *``) when there was none, so a
    concurrent publish that wrote in between is never overwritten: the write
    fails, and the merge is redone on what that publish wrote.

    ``seed`` supplies the entries a newly created index starts from (the
    releases already in the bucket); it is not called when an index exists.
    """
    if not _supports_conditional_put(s3):
        raise IDPConfigurationError(
            "updating the Terraform versions index needs S3 conditional writes "
            "(If-Match), which this botocore does not have; upgrade boto3"
        )
    where = f" in s3://{bucket}/{key}"
    for _ in range(attempts):
        index, etag = read_versions_index(s3, bucket, key)
        base = index
        if base is None:
            base = empty_versions_index()
            for old in seed():
                if old["version"] != entry["version"]:
                    base["versions"].append(old)
        merged = merge_index_entry(base, entry, where)
        if merged is None:
            # Already recorded with this checksum; nothing to write, but a
            # public publish must still leave the index readable.
            if public and index is not None:
                _make_public(s3, bucket, key)
            return base
        condition = {"IfMatch": etag} if etag else {"IfNoneMatch": "*"}
        body = (json.dumps(merged, indent=2) + "\n").encode()
        try:
            _put(s3, bucket, key, body, "application/json", public, **condition)
        except Exception as e:  # noqa: BLE001 - only a lost race is retried
            if _error_code(e) in _INDEX_RACE_CODES:
                logger.info("versions index %s changed while updating; retrying", key)
                continue
            raise
        return merged
    raise IDPStackError(
        f"could not update the Terraform versions index s3://{bucket}/{key}: it "
        f"changed under every one of {attempts} attempts"
    )


def _put_release_zip(
    s3, bucket: str, key: str, data: bytes, digest: str, public: bool
) -> None:
    """Write a release version's zip only if no object is at its key, or the
    object there already has these bytes.

    This is the point that makes a release immutable: the index check before it
    sees only what the index records, while this write holds against a zip some
    other publish wrote (concurrently, or with an SDK that kept no index, or one
    that stopped before its index write).
    """
    for _ in range(VERSIONS_INDEX_ATTEMPTS):
        try:
            _put(s3, bucket, key, data, "application/zip", public, IfNoneMatch="*")
            return
        except Exception as e:  # noqa: BLE001 - only an existing object is handled
            code = _error_code(e)
            if code in ("ConditionalRequestConflict", "409"):
                continue  # a concurrent write to the key is in flight
            if code not in ("PreconditionFailed", "412"):
                raise
        try:
            existing = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        except Exception as e:  # noqa: BLE001 - a deleted object is retried
            if _error_code(e) in ("NoSuchKey", "404"):
                continue  # deleted since the write was refused; try again
            raise IDPStackError(f"cannot read s3://{bucket}/{key}: {e}") from e
        actual = hashlib.sha256(existing).hexdigest()
        if actual == digest:
            # The same bytes are already there. A public publish still makes
            # them public, as rewriting them would have.
            if public:
                _make_public(s3, bucket, key)
            return
        raise IDPStackError(
            f"s3://{bucket}/{key} already holds a module with sha256 {actual}, and "
            f"this module's is {digest}. A release version's module is immutable: "
            "publish it as a new version, or as a pre-release version "
            "(for example X.Y.Z.dev1) while iterating."
        )
    raise IDPStackError(
        f"could not write s3://{bucket}/{key}: concurrent writes or deletes "
        f"conflicted under every one of {VERSIONS_INDEX_ATTEMPTS} attempts"
    )


def upload_module(
    s3,
    *,
    module_dir: Path,
    bucket: str,
    prefix: str,
    region: str,
    version: str,
    public: bool = False,
    variant: Optional[str] = None,
    release_date: Optional[str] = None,
) -> Dict[str, str]:
    """Zip and upload the module, its checksum, the versions index entry and
    the latest pointer, under the variant's names when ``variant`` is given.

    A release version already in the index with a different checksum is refused
    before anything is written (see :func:`merge_index_entry`), and its zip is
    written only if its key is empty or already holds these bytes
    (:func:`_put_release_zip`), so a zip another publish wrote is never
    replaced. The index is written before the pointer, so the pointer never
    names a version the index lacks. ``release_date`` defaults to today (UTC).

    Returns ``{"moduleUrl", "sha256", "pointerUrl", "versionsIndexUrl",
    "version"}``.
    """
    if not _supports_conditional_put(s3):
        raise IDPConfigurationError(
            "publishing the Terraform module needs S3 conditional writes "
            "(If-Match and If-None-Match on PutObject), which this botocore does "
            "not have; upgrade boto3 and botocore"
        )
    data = deterministic_module_zip(module_dir)
    digest = hashlib.sha256(data).hexdigest()
    zip_key = module_zip_key(prefix, version, variant)
    zip_name = zip_key.rsplit("/", 1)[1]
    module_url = s3_https_url(region, bucket, zip_key)
    index_key = versions_index_key(prefix, variant)
    if release_date is None:
        import datetime

        release_date = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    entry = build_index_entry(version, zip_key, digest, release_date)
    # Refuse an immutable version the index already records with other bytes,
    # before anything is written. The release zip's own conditional write below
    # is what holds against a zip the index does not know about, and the
    # index's conditional write holds against a concurrent index update.
    existing, _ = read_versions_index(s3, bucket, index_key)
    seeded: List[Dict[str, str]] = []
    if existing is None:
        # No index yet: the releases already in the bucket become its first
        # entries, and are held to the same immutability rule.
        seeded = discover_published_modules(s3, bucket, prefix, variant)
        existing = {**empty_versions_index(), "versions": seeded}
    merge_index_entry(existing, entry, f" in s3://{bucket}/{prefix}")
    if is_release_version(version):
        _put_release_zip(s3, bucket, zip_key, data, digest, public)
    else:
        _put(s3, bucket, zip_key, data, "application/zip", public)
    _put(
        s3,
        bucket,
        f"{zip_key}.sha256",
        sha256_file_body(digest, zip_name).encode(),
        "text/plain",
        public,
    )
    update_versions_index(
        s3,
        bucket=bucket,
        key=index_key,
        entry=entry,
        public=public,
        seed=lambda: seeded,
    )
    ptr_key = pointer_key(prefix, variant)
    _put(
        s3,
        bucket,
        ptr_key,
        (
            json.dumps(build_pointer(version, module_url, digest), indent=2) + "\n"
        ).encode(),
        "application/json",
        public,
    )
    return {
        "moduleUrl": module_url,
        "sha256": digest,
        "pointerUrl": s3_https_url(region, bucket, ptr_key),
        "versionsIndexUrl": s3_https_url(region, bucket, index_key),
        "version": version,
    }


# ---------------------------------------------------------------------------
# Fetching (deploy)
# ---------------------------------------------------------------------------


#: S3 error codes that mean the caller's own identity may not read the object.
#: A public object in another account answers a signed request this way when
#: the caller's identity policy grants no ``s3:GetObject`` on it.
_S3_ACCESS_DENIED_CODES = frozenset({"AccessDenied", "403", "Forbidden"})


def _is_s3_access_denied(error: Exception) -> bool:
    response = getattr(error, "response", None)
    if not isinstance(response, dict):
        return False
    code = str(response.get("Error", {}).get("Code", ""))
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return code in _S3_ACCESS_DENIED_CODES or status == 403


def unsigned_s3_read(region: str, bucket: str, key: str) -> bytes:
    """Read an S3 object with an unsigned (anonymous) request, so a public
    object is readable whatever the caller's own identity policy says."""
    import boto3
    from botocore import UNSIGNED
    from botocore.config import Config

    s3 = boto3.client(
        "s3", region_name=region, config=Config(signature_version=UNSIGNED)
    )
    return s3.get_object(Bucket=bucket, Key=key)["Body"].read()


def fetch_url(url: str, s3_factory: Optional[Callable[[str], Any]] = None) -> bytes:
    """Read an S3 HTTPS URL through the S3 API (so a private bucket works), or
    any other HTTPS URL with a plain GET.

    The S3 read is signed with the caller's credentials first. If S3 refuses it
    (``AccessDenied`` or a 403), the same object is read again unsigned: a
    signed request to another account's public object needs the caller's own
    identity policy to allow it, and an unsigned one does not. Any other error
    is raised as it is.
    """
    parsed = parse_s3_https_url(url.removeprefix("s3::"))
    if parsed:
        region, bucket, key = parsed
        if s3_factory is not None:
            s3 = s3_factory(region)
        else:
            import boto3

            s3 = boto3.client("s3", region_name=region)
        try:
            return s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        except Exception as signed_error:  # noqa: BLE001 - re-raised unless denied
            if not _is_s3_access_denied(signed_error):
                raise
            logger.warning(
                "S3 refused a signed read of s3://%s/%s (%s); reading it unsigned, "
                "as a public object",
                bucket,
                key,
                signed_error,
            )
            try:
                return unsigned_s3_read(region, bucket, key)
            except Exception as unsigned_error:  # noqa: BLE001 - reported below
                raise IDPConfigurationError(
                    f"cannot read {url}: the signed S3 read with your AWS "
                    f"credentials failed ({signed_error}), and the unsigned read "
                    f"failed too ({unsigned_error}). The object is neither readable "
                    "by your identity nor public, or it does not exist."
                ) from unsigned_error
    if not url.startswith("https://"):
        raise IDPConfigurationError(f"module URL must be HTTPS: {url}")
    import urllib.request

    with urllib.request.urlopen(url, timeout=60) as resp:  # nosec B310 - https only
        return resp.read()


def resolve_pointer(pointer: Dict[str, Any]) -> Tuple[str, Optional[str]]:
    url = pointer.get("moduleUrl")
    if not isinstance(url, str) or not url:
        raise IDPConfigurationError("the Terraform pointer names no moduleUrl")
    sha = pointer.get("sha256")
    return url, sha if isinstance(sha, str) else None


def resolve_index_version(index: Any, version: str, index_url: str) -> Tuple[str, str]:
    """``(module URL, sha256)`` of ``version`` in a versions index read from
    ``index_url``.

    The URL is built from the entry's ``moduleKey`` in the index's own bucket,
    so a replicated bucket's index names its own copy. An entry without a
    well-formed checksum is refused: pinning a version means deploying the
    bytes the index recorded, so there must be something to check them against.
    """
    check_versions_index(index, index_url)
    parsed = parse_s3_https_url(index_url.removeprefix("s3::"))
    if not parsed:
        raise IDPConfigurationError(
            f"the versions index URL is not an S3 URL: {index_url}"
        )
    region, bucket, _ = parsed
    for entry in index["versions"]:
        if entry["version"] != version:
            continue
        key, sha = entry.get("moduleKey"), entry.get("sha256")
        if not isinstance(key, str) or not key:
            raise IDPConfigurationError(
                f"version {version} in {index_url} names no moduleKey"
            )
        if not isinstance(sha, str) or not _SHA256_HEX_RE.match(sha):
            raise IDPConfigurationError(
                f"version {version} in {index_url} has no valid sha256"
            )
        return s3_https_url(region, bucket, key), sha
    listed = ", ".join(e["version"] for e in index["versions"]) or "none"
    raise IDPConfigurationError(
        f"Terraform module version {version} is not in {index_url} "
        f"(published versions: {listed})"
    )


def resolve_module_source(
    module_url: Optional[str],
    pointer_url: Optional[str],
    module_version: Optional[str] = None,
    fetch: Callable[[str], bytes] = lambda url: fetch_url(url),
) -> Tuple[str, Optional[str]]:
    """``(module URL, expected sha256 or None)`` for a deploy.

    ``module_url`` is used as given. Otherwise ``module_version`` is looked up
    in the versions index beside ``pointer_url``, or, with no version, the
    pointer itself names the newest module.
    """
    if module_url:
        if module_version:
            raise IDPConfigurationError(
                "pass a module URL or a module version, not both"
            )
        return module_url, None
    if not pointer_url:
        raise IDPConfigurationError(
            "no Terraform module URL: pass module_url or pointer_url"
        )
    if module_version:
        index_url = versions_index_url_for_pointer(pointer_url)
        try:
            index = json.loads(fetch(index_url))
        except ValueError as e:
            raise IDPConfigurationError(f"{index_url} is not JSON") from e
        return resolve_index_version(index, module_version, index_url)
    return resolve_pointer(json.loads(fetch(pointer_url)))


def load_module_manifest(
    module_url: str,
    expected_sha256: Optional[str] = None,
    s3_factory: Optional[Callable[[str], Any]] = None,
    checksum_source: str = "its pointer",
) -> Dict[str, Any]:
    return manifest_from_zip(
        load_module_zip(module_url, expected_sha256, s3_factory, checksum_source)
    )


def load_module_zip(
    module_url: str,
    expected_sha256: Optional[str] = None,
    s3_factory: Optional[Callable[[str], Any]] = None,
    checksum_source: str = "its pointer",
) -> bytes:
    """A module zip, checked against ``expected_sha256`` when one is given."""
    data = fetch_url(module_url, s3_factory)
    if expected_sha256:
        actual = hashlib.sha256(data).hexdigest()
        if actual != expected_sha256:
            raise IDPConfigurationError(
                f"the module at {module_url} has sha256 {actual}, but {checksum_source} "
                f"says {expected_sha256}"
            )
    return data


# ---------------------------------------------------------------------------
# Parameters and the root configuration (deploy)
# ---------------------------------------------------------------------------


def _is_list_type(cfn_type: str) -> bool:
    return cfn_type.startswith("List<") or cfn_type == "CommaDelimitedList"


def hcl_type(cfn_type: str) -> str:
    if cfn_type == "Number":
        return "number"
    if _is_list_type(cfn_type):
        return "list(string)"
    return "string"


def _convert(name: str, cfn_type: str, value: str) -> Any:
    if cfn_type == "Number":
        try:
            return int(value)
        except ValueError:
            try:
                return float(value)
            except ValueError:
                raise IDPConfigurationError(
                    f"parameter {name} is a Number, got {value!r}"
                ) from None
    if _is_list_type(cfn_type):
        return [s.strip() for s in value.split(",") if s.strip()]
    return value


def map_parameters(
    parameters: Dict[str, str], manifest: Dict[str, Any]
) -> Dict[str, Any]:
    """CloudFormation parameter values -> Terraform variable values.

    Unknown names are refused together, naming each. Number values become
    numbers and list-typed values (``List<...>``, ``CommaDelimitedList``) become
    lists split on commas.
    """
    pmap = manifest.get("parameters") or {}
    unknown = sorted(k for k in parameters if k not in pmap)
    if unknown:
        raise IDPConfigurationError(
            "unknown parameter(s) for this Terraform module: "
            + ", ".join(unknown)
            + ". Parameters use their CloudFormation names, as for a CloudFormation "
            "deploy."
        )
    out = {}
    for name, value in parameters.items():
        spec = pmap[name]
        out[spec["variable"]] = _convert(name, str(spec.get("type", "String")), value)
    return out


def missing_required(values: Dict[str, Any], manifest: Dict[str, Any]) -> List[str]:
    """CloudFormation names of required parameters that have no value."""
    pmap = manifest.get("parameters") or {}
    return sorted(
        name
        for name, spec in pmap.items()
        if spec.get("required") and spec["variable"] not in values
    )


# The deployment's parameter values by CloudFormation name, beside tfvars.
PARAMETERS_FILE = "idp-cli-parameters.json"
# The digest of the module zip the directory was last initialised with (see
# needs_upgrade).
INIT_MODULE_SHA256_FILE = ".idp-cli-init-module.sha256"
# What that file replaced: the module URL, which stopped identifying the module
# once main.tf began sourcing every module from ./.idp-module. Removed on the
# next successful init.
LEGACY_MODULE_SOURCE_FILE = ".idp-cli-module-source"
# The saved plan `deploy --terraform` checks and then applies; removed afterwards,
# because a plan file holds the variable values, NoEcho ones included.
PLAN_FILE = "idp-cli.tfplan"


def write_private(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` readable by its owner only, from the start.

    Creating the file with the default mode and narrowing it afterwards leaves
    a window in which another user can open it; a file that already exists
    with a wider mode is narrowed before anything is written to it.
    """
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fd = -1
            fh.write(text)
    finally:
        if fd != -1:
            os.close(fd)


#: The manifest key naming an extension module's root variable for the host's
#: logging bucket, where its custom-resource bridge bucket logs its access (null or
#: absent: the module reads none).
BRIDGE_ACCESS_LOG_KEY = "bridgeAccessLogBucketVariable"


def variable_specs(manifest: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Terraform variable name -> {type, sensitive}, including ``stack_name``."""
    specs: Dict[str, Dict[str, Any]] = {
        "stack_name": {"type": "string", "sensitive": False}
    }
    for spec in (manifest.get("parameters") or {}).values():
        specs[spec["variable"]] = {
            "type": hcl_type(str(spec.get("type", "String"))),
            "sensitive": bool(spec.get("sensitive")),
        }
    # An extension module's bridge access-log bucket, which an installer sets
    # from the host value LoggingBucketName (extension_terraform.root_values).
    bridge_log = manifest.get(BRIDGE_ACCESS_LOG_KEY)
    if bridge_log:
        specs[str(bridge_log)] = {"type": "string", "sensitive": False}
    return specs


def _hcl_value(value: Any) -> str:
    """A tfvars value. JSON is valid HCL for strings, numbers and lists once
    template sequences (``${``, ``%{``) are escaped. A non-empty object is spaced
    as ``terraform fmt`` spaces one (``{ "k" : "v" }``), which is still JSON."""
    if isinstance(value, dict) and value:
        items = (f"{_hcl_value(str(k))} : {_hcl_value(v)}" for k, v in value.items())
        return "{ " + ", ".join(items) + " }"
    text = json.dumps(value)
    return text.replace("${", "$${").replace("%{", "%%{")


def _parse_hcl_value(text: str) -> Any:
    return json.loads(text.replace("$${", "${").replace("%%{", "%{"))


def _aligned(pairs: List[Tuple[str, str]], indent: str = "") -> List[str]:
    """``name = value`` lines with the ``=`` padded to one column.

    ``terraform fmt`` aligns the ``=`` of consecutive single-line attributes, so
    a file written this way passes ``fmt -check`` in a repository that gates on
    it. Every caller passes values that fit on one line.
    """
    width = max((len(name) for name, _ in pairs), default=0)
    return [f"{indent}{name.ljust(width)} = {value}" for name, value in pairs]


def render_tfvars(values: Dict[str, Any]) -> str:
    lines = [ROOT_MARKER, "# Values for the variables declared in main.tf."]
    lines += _aligned([(name, _hcl_value(values[name])) for name in sorted(values)])
    return "\n".join(lines) + "\n"


def parse_tfvars(text: str) -> Dict[str, Any]:
    """Read back a tfvars file :func:`render_tfvars` wrote (one value per line)."""
    out = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, sep, value = line.partition(" = ")
        if not sep:
            raise IDPConfigurationError(f"cannot read terraform.tfvars line: {line}")
        out[name.strip()] = _parse_hcl_value(value.strip())
    return out


_ROLE_ARN = re.compile(r"^arn:[a-z0-9-]+:iam::\d{12}:role/[\w+=,.@/-]+$")


def check_assume_role_arn(role_arn: Optional[str]) -> Optional[str]:
    """``role_arn`` if it is an IAM role ARN (or empty), else refuse it."""
    if not role_arn:
        return None
    if not _ROLE_ARN.match(role_arn):
        raise IDPConfigurationError(
            f"--terraform-assume-role-arn {role_arn!r} is not an IAM role ARN "
            "(arn:<partition>:iam::<account>:role/<name>)"
        )
    return role_arn


#: The module variable ``--tags`` sets, and the root variable of the same name.
TAGS_VARIABLE = "tags"
#: ``default_tags`` reaches every ``aws`` resource, the module's S3 objects among
#: them, and S3 allows an object at most 10 tags (a stack allows 50).
MAX_DEPLOYMENT_TAGS = 10


def render_provider_blocks(
    region: str,
    assume_role_arn: Optional[str] = None,
    default_tags: bool = False,
    awscc: bool = True,
) -> str:
    """The ``aws`` and ``awscc`` provider blocks, both in ``region``, and both
    assuming ``assume_role_arn`` when it is given. The two must agree: the module
    creates resources through both, and a role on one alone splits the
    deployment across two identities.

    With ``default_tags`` the ``aws`` block tags every resource it creates with
    ``var.tags``. ``awscc`` has no ``default_tags``; the module merges the same
    variable into each of its ``awscc`` resources instead.

    The two providers spell it differently, and the wrong spelling fails
    ``validate`` with "Unsupported block type": in ``hashicorp/aws`` it is a
    nested block (``assume_role { role_arn = ... }``), in ``hashicorp/awscc`` an
    object attribute (``assume_role = { role_arn = ... }``).

    ``awscc`` False leaves the ``awscc`` block out, for a module that creates
    nothing through that provider (``usesAwscc`` false in its manifest): such a
    deployment needs neither the provider nor the Cloud Control API.
    """
    lines: List[str] = []
    providers = [("aws", "  assume_role {")]
    if awscc:
        providers.append(("awscc", "  assume_role = {"))
    # Already as `terraform fmt` lays it out: it does not align `region`'s `=`
    # with that of `assume_role = {`, whose value spans lines.
    for name, opener in providers:
        lines.append(f'provider "{name}" {{')
        lines.append(f"  region = {json.dumps(region)}")
        if assume_role_arn:
            lines.append(opener)
            lines.append(f"    role_arn = {json.dumps(assume_role_arn)}")
            lines.append("  }")
        if default_tags and name == "aws":
            lines.append("  default_tags {")
            lines.append(f"    tags = var.{TAGS_VARIABLE}")
            lines.append("  }")
        lines.append("}")
        lines.append("")
    return "\n".join(lines)


_PROVIDER_BLOCKS = re.compile(
    r'provider "aws" \{\n(?P<aws>.*?)\n\}\n\n(?P<awscc>provider "awscc" \{\n.*?\n\}\n\n)?',
    re.S,
)
_REGION_LINE = re.compile(r'^  region = ("(?:[^"\\]|\\.)*")$', re.M)


def set_assume_role(
    main_tf: Path, assume_role_arn: str, region: Optional[str] = None
) -> None:
    """Rewrite the provider blocks of an idp-cli ``main.tf`` to assume a role.

    For ``delete --terraform``, which has no parameters to regenerate the whole
    file from. The region the deploy recorded in the file is kept: the state's
    resources are in that region, and a delete pointed at another would destroy
    nothing there. ``region``, when given, must equal it, or this refuses.
    Refuses a ``main.tf`` idp-cli did not write, or one whose provider blocks are
    not in the shape :func:`render_main_tf` writes.
    """
    text = main_tf.read_text()
    if ROOT_MARKER not in text:
        raise IDPConfigurationError(
            f"{main_tf} was not written by idp-cli; add assume_role to its "
            "providers yourself"
        )
    match = _PROVIDER_BLOCKS.search(text)
    recorded = _REGION_LINE.search(match.group("aws")) if match else None
    if not match or not recorded:
        raise IDPConfigurationError(
            f"cannot find the aws and awscc provider blocks idp-cli writes in "
            f"{main_tf}; add assume_role to them yourself"
        )
    recorded_region = json.loads(recorded.group(1))
    if region and region != recorded_region:
        raise IDPConfigurationError(
            f"{main_tf} deploys to {recorded_region}, not {region}; run the delete "
            f"with --region {recorded_region}"
        )
    new = (
        text[: match.start()]
        + render_provider_blocks(
            recorded_region,
            assume_role_arn,
            default_tags="  default_tags {" in match.group("aws"),
            awscc=bool(match.group("awscc")),
        )
        + "\n"
        + text[match.end() :]
    )
    main_tf.write_text(new)


def render_main_tf(
    region: str,
    module_url: str,
    values: Dict[str, Any],
    specs: Dict[str, Dict[str, Any]],
    assume_role_arn: Optional[str] = None,
    tags: Optional[Dict[str, str]] = None,
    module_source: Optional[str] = None,
    module_sha256: Optional[str] = None,
    awscc: bool = True,
    cfn_stack_label: bool = True,
) -> str:
    """Root configuration: providers in the region and ``module "idp"``.

    ``cfn_stack_label`` False passes ``enable_cfn_stack_label = false``, so the
    module creates no label stack and the deployment makes no CloudFormation call
    (see :data:`LABEL_VARIABLE`).

    The module's ``source`` is ``module_source`` when given (the deploy passes
    :data:`LOCAL_MODULE_SOURCE`, the module it already fetched and checked, see
    :func:`stage_module`), and :func:`terraform_module_source` of
    ``module_url`` otherwise. With ``module_source``, a comment names
    ``module_url``, so the file still says which module it deploys, and with
    ``module_sha256`` another records the digest of the zip extracted there,
    which :func:`recover_module_dir` reads to tell which module this ``main.tf``
    was written for.

    Only variables with a value are declared and passed; every other module
    variable keeps its default. No backend block is written, so state is local
    in the directory unless the user adds a backend in another file. With
    ``assume_role_arn`` both providers assume that role, so Terraform creates the
    deployment's resources as the role rather than as the caller.

    With ``tags`` (non-empty), a ``tags`` variable is declared and given to the
    module, which merges it into its ``awscc`` resources, and to the ``aws``
    provider's ``default_tags``, which covers the rest. Without, the file is
    what it was before the module had a tags input.
    """
    source = module_source or terraform_module_source(module_url)
    blocks = [
        ROOT_MARKER,
        "# Rewritten on every deploy; put your own configuration (a backend block,",
        "# for example) in another .tf file in this directory.",
    ]
    if module_source:
        blocks += [
            f"# The idp module is {module_url},",
            f"# checked and extracted into {module_source} by idp-cli.",
        ]
        if module_sha256:
            blocks.append(f"{MODULE_SHA256_COMMENT}{module_sha256}")
    blocks += [
        "",
        "terraform {",
        "  required_providers {",
        *(
            [
                '    aws   = { source = "hashicorp/aws" }',
                '    awscc = { source = "hashicorp/awscc" }',
            ]
            if awscc
            else ['    aws = { source = "hashicorp/aws" }']
        ),
        "  }",
        "}",
        "",
        render_provider_blocks(
            region, assume_role_arn, default_tags=bool(tags), awscc=awscc
        ),
    ]
    names = sorted(values)
    if tags:
        specs = {
            **specs,
            TAGS_VARIABLE: {"type": "map(string)", "sensitive": False},
        }
        names = sorted([*names, TAGS_VARIABLE])
    for name in names:
        spec = specs.get(name, {"type": "string", "sensitive": False})
        attributes = [("type", str(spec["type"]))]
        if spec.get("sensitive"):
            attributes.append(("sensitive", "true"))
        blocks.append(f'variable "{name}" {{')
        blocks += _aligned(attributes, "  ")
        blocks.append("}")
        blocks.append("")
    blocks.append('module "idp" {')
    blocks += _aligned(
        [("source", json.dumps(source))]
        + [(name, f"var.{name}") for name in names]
        + ([] if cfn_stack_label else [(LABEL_VARIABLE, "false")]),
        "  ",
    )
    blocks.append("}")
    return "\n".join(blocks) + "\n"


#: Where a kept value came from, as the upgrade output names it.
SOURCE_LABEL_STACK = "label stack"
SOURCE_PARAMETERS_FILE = PARAMETERS_FILE
SOURCE_TFVARS = "terraform.tfvars"


class RootConfigValues(dict):
    """The Terraform variable values :func:`write_root_config` wrote.

    A plain ``dict`` of variable name to value (what the function always
    returned), carrying how each parameter that was not passed got its value:

    - ``kept``: CloudFormation name -> value kept from the deployment's record,
      for every parameter not passed on this deploy;
    - ``kept_from``: CloudFormation name -> where that value was read
      (:data:`SOURCE_LABEL_STACK`, :data:`SOURCE_PARAMETERS_FILE` or
      :data:`SOURCE_TFVARS`);
    - ``recorded``: the CloudFormation names the label stack recorded, or
      ``None`` when no label stack was read;
    - ``upgrade``: whether an earlier deploy was found (a label stack or this
      directory's own record);
    - ``local``: whether this directory held a record of an earlier deploy;
    - ``tags``: the deployment's tags as written (empty for none), and
      ``tags_kept``: whether they are the previous deploy's, kept because none
      were passed.
    """

    tags: Dict[str, str]
    tags_kept: bool
    kept: Dict[str, Any]
    kept_from: Dict[str, str]
    recorded: Optional[frozenset]
    upgrade: bool
    local: bool


def label_parameter_values(stack: Optional[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    """The deployment's effective parameter values its label stack records.

    ``stack`` is a ``DescribeStacks`` entry for the deployment's label stack.
    Terraform writes the label stack's parameters at every apply from the
    module's variables, so they are the value in effect of every parameter,
    passed or defaulted, by CloudFormation name; ``NoEcho`` parameters are not
    among them. ``None`` when there is no stack or it carries no parameters.
    """
    if not stack or "Parameters" not in stack:
        return None
    return {
        p["ParameterKey"]: p.get("ParameterValue", "")
        for p in stack.get("Parameters") or []
        if "ParameterKey" in p
    }


def _refuse_changed_creation_fixed(
    parameters: Dict[str, str],
    effective: Dict[str, Any],
    known: Dict[str, Any],
) -> None:
    """Refuse a ``CustomerManagedKmsKeyArn`` whose passed value differs from
    the value the deployment has (empty when it has none), as the
    CloudFormation deploy does (``guard_creation_fixed_parameters``).

    Terraform has no rollback, so this is what keeps a changed key from being
    applied part-way before the template's check refuses it. It is the only
    creation-fixed parameter checked here: ``ExternalIdPEmailMutable`` is
    derived by ``terraform_migrate`` from the user pool a migration adopts, so
    the value a deployment "was created with" is not the module default there.
    """
    from idp_sdk._core.stack import guard_creation_fixed_parameters

    given: Dict[str, str] = {}
    current: Dict[str, str] = {}
    for name in ("CustomerManagedKmsKeyArn",):
        spec = known.get(name)
        if spec is None or name not in parameters:
            continue
        given[name] = str(parameters[name])
        value = effective.get(spec["variable"])
        if value is not None:
            current[name] = (
                ("true" if value else "false")
                if isinstance(value, bool)
                else str(value)
            )
    try:
        guard_creation_fixed_parameters(
            given, stack_exists=True, current_params=current
        )
    except ValueError as e:
        raise IDPConfigurationError(str(e)) from e


#: The module variable that switches the label stack off (static_files.label_tf).
LABEL_VARIABLE = "enable_cfn_stack_label"
_LABEL_DISABLED = re.compile(rf"^\s*{LABEL_VARIABLE}\s*=\s*false\s*$", re.M)


def label_disabled_in(main_tf: Path) -> bool:
    """Whether an idp-cli ``main.tf`` turns the label stack off."""
    return main_tf.is_file() and bool(_LABEL_DISABLED.search(main_tf.read_text()))


def write_root_config(
    directory: Path,
    *,
    region: str,
    module_url: str,
    stack_name: str,
    admin_email: Optional[str],
    parameters: Dict[str, str],
    manifest: Dict[str, Any],
    assume_role_arn: Optional[str] = None,
    recorded: Optional[Dict[str, str]] = None,
    tags: Optional[Dict[str, str]] = None,
    module_source: Optional[str] = None,
    module_sha256: Optional[str] = None,
    cfn_stack_label: Optional[bool] = None,
) -> RootConfigValues:
    """Write ``main.tf`` and ``terraform.tfvars`` into ``directory``.

    ``cfn_stack_label`` False turns the label stack off, True on; None keeps what
    the directory's ``main.tf`` already says (on for a new directory), so a later
    deploy does not bring back a label a deployment turned off.

    ``assume_role_arn`` puts ``assume_role`` in both provider blocks.
    ``module_source`` and ``module_sha256`` are passed to :func:`render_main_tf`.

    ``tags`` replaces the deployment's tags, as a CloudFormation update given
    tags replaces the stack's. An empty dict stops passing any: the ``aws``
    resources lose them, but an ``awscc`` resource whose template sets no tags
    is given ``null``, which the provider may read as "keep what is there", so
    those may keep the tags they have. ``None`` keeps the tags this directory's
    ``terraform.tfvars`` holds from the previous deploy, as a CloudFormation
    update given none keeps the stack's. Refuses tags for a module that has no
    tags input (its manifest has no ``tagsVariable``), and more than
    :data:`MAX_DEPLOYMENT_TAGS`.

    Refuses a ``main.tf`` that idp-cli did not write. A parameter that is not
    passed keeps the value the deployment has, as a CloudFormation update keeps
    the previous value of every parameter it is not given. The value is taken,
    in order of precedence, from:

    1. ``parameters`` (and ``admin_email``), the values passed on this deploy;
    2. ``recorded``, the deployment's effective values by CloudFormation name as
       its label stack records them (see :func:`label_parameter_values`). The
       label stack lives with the deployment, so a second operator deploying
       from a fresh directory against the same state reads the same values, and
       it holds every parameter's value in effect, defaulted ones included, for
       deployments made before idp-cli recorded them;
    3. this directory's ``idp-cli-parameters.json`` (by CloudFormation name,
       which is stable where a Terraform variable name may change), or without
       that file the previous ``terraform.tfvars``. These are the only source
       for ``NoEcho`` parameters, which the label stack leaves out.

    A parameter none of these holds takes the module's default: a parameter new
    in this module, or every parameter of a deployment whose record cannot be
    read (no label stack, and a directory holding only the values passed, as
    idp-cli wrote before it recorded the effective ones). :func:`parameter_report`
    describes the outcome, and :func:`record_effective_parameters` writes every
    value in effect into ``idp-cli-parameters.json`` once the deploy has applied.

    Returns the variable values written, as a :class:`RootConfigValues`.
    """
    directory.mkdir(parents=True, exist_ok=True)
    main_tf = directory / "main.tf"
    tfvars = directory / "terraform.tfvars"
    if main_tf.exists() and ROOT_MARKER not in main_tf.read_text():
        raise IDPConfigurationError(
            f"{main_tf} exists and was not written by idp-cli; refusing to "
            "overwrite it. Use another --terraform-dir, or remove the file."
        )
    specs = variable_specs(manifest)
    known = manifest.get("parameters") or {}
    previous: Dict[str, Any] = {}
    previous_tags: Dict[str, str] = {}
    local_source = SOURCE_TFVARS
    if tfvars.exists():
        text = tfvars.read_text()
        if ROOT_MARKER not in text:
            raise IDPConfigurationError(
                f"{tfvars} exists and was not written by idp-cli; refusing to "
                "overwrite it."
            )
        previous_vars = parse_tfvars(text)
        previous_tags = previous_vars.pop(TAGS_VARIABLE, None) or {}
        # Earlier values are remembered by CloudFormation parameter name, which
        # is stable; a Terraform variable name can change between module
        # versions, and keying on it would drop the value without a word.
        remembered = directory / PARAMETERS_FILE
        if remembered.exists():
            local_source = SOURCE_PARAMETERS_FILE
            by_name = json.loads(remembered.read_text())
            previous = {"stack_name": previous_vars.get("stack_name")}
            for name, value in by_name.items():
                if name in known:
                    previous[known[name]["variable"]] = value
                else:
                    logger.warning(
                        "Parameter %s from the previous deploy is not in this "
                        "module and was dropped",
                        name,
                    )
        else:
            previous = {k: v for k, v in previous_vars.items() if k in specs}
            for k in sorted(set(previous_vars) - set(specs)):
                logger.warning(
                    "Variable %s from the previous deploy is not in this module "
                    "and was dropped",
                    k,
                )
    if previous.get("stack_name") not in (None, stack_name):
        raise IDPConfigurationError(
            f"{directory} holds the deployment {previous['stack_name']!r}, not "
            f"{stack_name!r}; use another --terraform-dir."
        )
    from_label: Dict[str, Any] = {}
    for name, text_value in sorted((recorded or {}).items()):
        spec = known.get(name)
        if spec is None:
            logger.info(
                "Parameter %s on the label stack is not in this module and was dropped",
                name,
            )
            continue
        try:
            value = _convert(name, str(spec.get("type", "String")), text_value)
        except IDPConfigurationError as e:
            logger.warning("Ignoring the label stack's value of %s: %s", name, e)
            continue
        variable = spec["variable"]
        if variable in previous and previous[variable] != value:
            logger.info(
                "%s is %r on the label stack and %r in %s; keeping the label "
                "stack's, the value the deployment last applied",
                name,
                text_value if not spec.get("sensitive") else "(sensitive)",
                previous[variable] if not spec.get("sensitive") else "(sensitive)",
                local_source,
            )
        from_label[variable] = value
    values = RootConfigValues(previous)
    values.update(from_label)
    passed = map_parameters(parameters, manifest)
    if recorded is not None or tfvars.exists():
        _refuse_changed_creation_fixed(parameters, values, known)
    values.update(passed)
    values["stack_name"] = stack_name
    passed_names = set(parameters)
    if admin_email:
        admin = known.get("AdminEmail")
        if admin:
            values[admin["variable"]] = admin_email
            passed_names.add("AdminEmail")
        else:
            # The headless module has no Cognito and so no AdminEmail, as with
            # the headless CloudFormation template.
            logger.warning("Ignoring the admin email: this module has no AdminEmail")
    missing = missing_required(values, manifest)
    if missing:
        hint = " (--admin-email)" if missing == ["AdminEmail"] else ""
        raise IDPConfigurationError(
            "required parameter(s) have no value: " + ", ".join(missing) + hint
        )
    values.kept = {}
    values.kept_from = {}
    for name, spec in known.items():
        variable = spec["variable"]
        if name in passed_names or variable not in values:
            continue
        values.kept[name] = values[variable]
        values.kept_from[name] = (
            SOURCE_LABEL_STACK if variable in from_label else local_source
        )
    values.recorded = frozenset(recorded) if recorded is not None else None
    values.local = tfvars.exists()
    values.upgrade = recorded is not None or values.local
    values.tags_kept = tags is None and bool(previous_tags)
    values.tags = dict(previous_tags if tags is None else tags)
    if values.tags and manifest.get("tagsVariable") != TAGS_VARIABLE:
        where = (
            "this directory's previous deploy has tags"
            if values.tags_kept
            else "tags were passed"
        )
        raise IDPConfigurationError(
            f"{where}, and this module has no tags input (it was published "
            "before the Terraform module accepted tags). Use a newer module, or "
            f"deploy without tags: remove the tags line from {tfvars}, or pass "
            "tags={} to the SDK."
        )
    if len(values.tags) > MAX_DEPLOYMENT_TAGS:
        raise IDPConfigurationError(
            f"{len(values.tags)} tags given; a Terraform deployment takes at most "
            f"{MAX_DEPLOYMENT_TAGS}, because the aws provider's default_tags also "
            "tag the module's S3 objects, which S3 limits to 10 tags each"
        )
    if values.tags_kept:
        logger.info(
            "Keeping the previous deploy's tags (%s); pass tags to replace them",
            ", ".join(sorted(values.tags)),
        )
    main_tf.write_text(
        render_main_tf(
            region,
            module_url,
            values,
            specs,
            check_assume_role_arn(assume_role_arn),
            tags=values.tags,
            module_source=module_source,
            module_sha256=module_sha256,
            # A manifest from before the key existed belongs to a module that
            # does create awscc resources.
            awscc=bool(manifest.get("usesAwscc", True)),
            cfn_stack_label=(
                not label_disabled_in(main_tf)
                if cfn_stack_label is None
                else cfn_stack_label
            ),
        )
    )
    # The values can include NoEcho parameters.
    tfvars_values = dict(values)
    if values.tags:
        tfvars_values[TAGS_VARIABLE] = values.tags
    write_private(tfvars, render_tfvars(tfvars_values))
    _write_parameters_file(directory, manifest, values)
    return values


def _write_parameters_file(
    directory: Path, manifest: Dict[str, Any], values: Dict[str, Any]
) -> None:
    by_variable = {
        spec["variable"]: name
        for name, spec in (manifest.get("parameters") or {}).items()
    }
    write_private(
        directory / PARAMETERS_FILE,
        json.dumps(
            {by_variable[k]: v for k, v in values.items() if k in by_variable},
            indent=2,
            sort_keys=True,
        )
        + "\n",
    )


_VARIABLE_HEADER = re.compile(r'^variable "([^"]+)" \{$')
# The module's `=` are aligned as `terraform fmt` aligns them, so padded.
_DEFAULT_LINE = re.compile(r"^  default\s+= (.*)$")


def module_variable_defaults(variables_tf: str) -> Dict[str, Any]:
    """Terraform variable name -> default, from a ``variables.tf`` the
    translator wrote.

    Reads the shape ``Translator._variables`` writes: a top-level
    ``variable "<name>" {`` block whose ``default = <value>`` line is indented
    two spaces, the value a number, a quoted string or a list of quoted strings
    (on one line, or one item per line closed by ``]``). A variable without a
    default, or with one in any other shape, is left out, so a caller treats its
    default as unknown rather than reading a wrong one.
    """
    out: Dict[str, Any] = {}
    lines = variables_tf.splitlines()
    i = 0
    current: Optional[str] = None
    while i < len(lines):
        line = lines[i]
        header = _VARIABLE_HEADER.match(line)
        if header:
            current = header.group(1)
        elif line == "}":
            current = None
        elif current is not None:
            default = _DEFAULT_LINE.match(line)
            if default:
                text = default.group(1)
                if text == "[":
                    items = []
                    i += 1
                    while i < len(lines) and lines[i] != "  ]":
                        items.append(lines[i].strip().rstrip(","))
                        i += 1
                    text = "[" + ", ".join(items) + "]"
                try:
                    out[current] = _parse_hcl_value(text)
                except ValueError:
                    pass
        i += 1
    return out


def read_module_defaults_from_dir(directory: Path) -> Optional[Dict[str, Any]]:
    """The defaults of the ``idp`` module ``init`` installed in ``directory``,
    or ``None`` when no module is installed there."""
    modules_json = directory / ".terraform" / "modules" / "modules.json"
    if not modules_json.is_file():
        return None
    try:
        modules = json.loads(modules_json.read_text()).get("Modules", [])
    except ValueError:
        return None
    for mod in modules:
        if mod.get("Key") == "idp":
            path = directory / mod["Dir"] / "variables.tf"
            if path.is_file():
                return module_variable_defaults(path.read_text())
    return None


#: A default :func:`parameter_report` could not read.
_UNKNOWN = object()


def _shown(spec: Dict[str, Any], value: Any) -> str:
    if spec.get("sensitive"):
        return "(sensitive)"
    if isinstance(value, list):
        return ",".join(str(v) for v in value)
    return str(value)


def parameter_report(
    values: RootConfigValues,
    manifest: Dict[str, Any],
    new_defaults: Optional[Dict[str, Any]],
    old_defaults: Optional[Dict[str, Any]] = None,
) -> List[Tuple[int, str]]:
    """``(logging level, line)`` pairs describing what an upgrade kept.

    ``values`` is what :func:`write_root_config` returned; ``new_defaults`` and
    ``old_defaults`` are :func:`read_module_defaults_from_dir` for the module
    being deployed and the one installed before (``None`` when unknown). Lists:

    - the values kept that differ from the new module's default (all kept
      values when its defaults are unknown), and how many others were kept;
    - the parameters that take the new module's default because no record of
      the deployment holds them: those new in this module, and, when the
      deployment's effective values could not be read (no label stack), a
      warning naming every parameter whose default changed between the two
      modules, which this deploy therefore changes.

    Empty for a first deploy.
    """
    if not values.upgrade:
        return []
    known = manifest.get("parameters") or {}
    out: List[Tuple[int, str]] = []
    shown_kept = []
    same = 0
    for name in sorted(values.kept):
        spec = known[name]
        value = values.kept[name]
        default = (new_defaults or {}).get(spec["variable"], _UNKNOWN)
        if new_defaults is not None and default == value:
            same += 1
            continue
        line = f"  {name} = {_shown(spec, value)} (from the {values.kept_from[name]}"
        if default is not _UNKNOWN:
            line += f"; this module's default is {_shown(spec, default)}"
        shown_kept.append(line + ")")
    if shown_kept or same:
        header = (
            f"Kept {len(values.kept)} parameter value(s) the deployment already "
            "had and this deploy did not pass"
        )
        if new_defaults is not None:
            header += (
                f"; {same} equal this module's default, the others are:"
                if shown_kept
                else f"; all {same} equal this module's default."
            )
        else:
            header += ":"
        out.append((logging.INFO, header))
        out.extend((logging.INFO, line) for line in shown_kept)

    unset = {
        name: spec
        for name, spec in sorted(known.items())
        if spec["variable"] not in values
    }

    def is_new(name: str, spec: Dict[str, Any]) -> bool:
        if old_defaults is not None and spec["variable"] in old_defaults:
            return False
        if values.recorded is not None:
            return name not in values.recorded and not spec.get("sensitive")
        return old_defaults is not None

    new = []
    for name, spec in unset.items():
        if is_new(name, spec):
            default = (new_defaults or {}).get(spec["variable"], "?")
            new.append(f"{name} = {_shown(spec, default)}")
    if new:
        out.append(
            (
                logging.INFO,
                "New parameter(s) in this module, taking its default: "
                + ", ".join(new),
            )
        )
    if values.recorded is None:
        changed = []
        if old_defaults is not None and new_defaults is not None:
            for name, spec in unset.items():
                var = spec["variable"]
                if (
                    var in old_defaults
                    and var in new_defaults
                    and old_defaults[var] != new_defaults[var]
                ):
                    changed.append(
                        f"  {name}: {_shown(spec, old_defaults[var])} -> "
                        f"{_shown(spec, new_defaults[var])}"
                    )
        if changed:
            out.append(
                (
                    logging.WARNING,
                    "The deployment's settings could not be read from its label "
                    f"stack, and {PARAMETERS_FILE} records only the parameters "
                    "passed to earlier deploys, so the parameters below, never "
                    "passed, take this module's default, which differs from the "
                    "default they were deployed with. Pass the earlier value with "
                    "--parameters to keep it:",
                )
            )
            out.extend((logging.WARNING, line) for line in changed)
        elif old_defaults is None and unset:
            out.append(
                (
                    logging.WARNING,
                    "No record of this deployment's settings was found for the "
                    "parameters below: the label stack could not be read, this "
                    "directory does not record them, and the defaults they were "
                    "deployed with are unknown (no module is installed here). They "
                    "take this module's default; pass any the deployment set "
                    "differently with --parameters: " + ", ".join(unset),
                )
            )
    # The label stack leaves NoEcho values out, so a directory with no record
    # of its own (a second operator's) cannot know them.
    sensitive_unset = [name for name, spec in unset.items() if spec.get("sensitive")]
    if sensitive_unset and values.recorded is not None and not values.local:
        out.append(
            (
                logging.WARNING,
                "NoEcho parameter(s) are not recorded on the label stack and this "
                "directory holds no value for them, so they take this module's "
                "default; pass them again if the deployment set them: "
                + ", ".join(sensitive_unset),
            )
        )
    return out


def effective_parameters(
    values: Dict[str, Any],
    manifest: Dict[str, Any],
    defaults: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Every parameter's value in effect, by CloudFormation name: the value
    written, or the module's default for a parameter with none."""
    out = {}
    for name, spec in (manifest.get("parameters") or {}).items():
        variable = spec["variable"]
        if variable in values:
            out[name] = values[variable]
        elif defaults is not None and variable in defaults:
            out[name] = defaults[variable]
    return out


def record_effective_parameters(
    directory: Path,
    manifest: Dict[str, Any],
    values: Dict[str, Any],
    defaults: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Write every parameter's value in effect into ``idp-cli-parameters.json``,
    defaulted ones included, so the next deploy from this directory keeps them
    even where no label stack can be read. Returns what was written."""
    by_name = effective_parameters(values, manifest, defaults)
    write_private(
        directory / PARAMETERS_FILE,
        json.dumps(by_name, indent=2, sort_keys=True) + "\n",
    )
    return by_name


# ---------------------------------------------------------------------------
# Init and the plan guard (deploy)
# ---------------------------------------------------------------------------


#: Where a deploy extracts the module zip, inside the root directory.
LOCAL_MODULE_DIR = ".idp-module"
#: The ``source`` ``main.tf`` gives the extracted module. Terraform reads a local
#: path in place, so ``init`` downloads no module (it can still download
#: providers), needs no access to the module's bucket, and the module it runs is
#: the bytes the deploy checked.
LOCAL_MODULE_SOURCE = f"./{LOCAL_MODULE_DIR}"


#: The line of ``main.tf`` recording the digest of the module zip it was
#: written for, followed by the digest.
MODULE_SHA256_COMMENT = "# idp-cli module sha256: "
#: The file in an extracted module holding the digest of the zip it came from.
MODULE_SHA256_FILE = ".idp-cli-module.sha256"
_MODULE_SHA256_LINE_RE = re.compile(
    "^" + re.escape(MODULE_SHA256_COMMENT) + r"([0-9a-f]{64})\s*$", re.MULTILINE
)


def _module_dirs(directory: Path) -> Tuple[Path, Path, Path, Path]:
    """``(module, partial, staged, aside)``: the installed module, a new one
    still being extracted, a new one fully extracted and waiting to be swapped
    in, and the previous one while it is being replaced."""
    root = Path(directory)
    return (
        root / LOCAL_MODULE_DIR,
        root / f"{LOCAL_MODULE_DIR}.partial",
        root / f"{LOCAL_MODULE_DIR}.staged",
        root / f"{LOCAL_MODULE_DIR}.previous",
    )


def _read_sha(path: Path) -> Optional[str]:
    try:
        return path.read_text().strip() or None
    except OSError:
        return None


def main_tf_module_sha256(directory: Path) -> Optional[str]:
    """The module digest ``main.tf`` in ``directory`` records, if any."""
    try:
        text = (Path(directory) / "main.tf").read_text()
    except OSError:
        return None
    match = _MODULE_SHA256_LINE_RE.search(text)
    return match.group(1) if match else None


def installed_module_sha256(directory: Path) -> Optional[str]:
    """The digest of the zip the installed ``.idp-module`` was extracted from."""
    return _read_sha(Path(directory) / LOCAL_MODULE_DIR / MODULE_SHA256_FILE)


def recover_module_dir(directory: Path) -> None:
    """Finish or undo a module install an interrupted run left in ``directory``,
    so the module there is the one ``main.tf`` was written for.

    A deploy stages the new module (extracts it into ``.partial``, then renames
    that to ``.staged`` once the extraction is whole), rewrites ``main.tf`` for
    it, and only then swaps it in: the installed module is moved aside, the
    staged one moved into place, and the old one removed. ``main.tf`` is the
    commit point. A staged module whose digest ``main.tf`` records is rolled
    forward into place; any other is discarded and the installed module kept,
    restored from aside if the swap had moved it. A half-extracted ``.partial``
    is always discarded.
    """
    target, partial, staged, aside = _module_dirs(directory)
    if partial.exists():
        shutil.rmtree(partial)
    if staged.exists():
        wanted = main_tf_module_sha256(directory)
        if wanted is not None and wanted == _read_sha(staged / MODULE_SHA256_FILE):
            if target.exists():
                if aside.exists():
                    shutil.rmtree(aside)
                target.rename(aside)
            staged.rename(target)
        else:
            shutil.rmtree(staged)
    if aside.exists():
        if target.exists():
            shutil.rmtree(aside)
        else:
            aside.rename(target)


def check_local_module_present(directory: Path) -> None:
    """Refuse, naming ``.idp-module``, a directory whose ``main.tf`` sources the
    local module when that module is gone, rather than let ``terraform init``
    fail on it. A ``main.tf`` with any other source is left to ``init``."""
    main_tf = Path(directory) / "main.tf"
    if not main_tf.is_file() or f'"{LOCAL_MODULE_SOURCE}"' not in main_tf.read_text():
        return
    if not (Path(directory) / LOCAL_MODULE_DIR / MANIFEST_NAME).is_file():
        raise IDPConfigurationError(
            f"{directory}/{LOCAL_MODULE_DIR} is missing or incomplete, and main.tf "
            "names it as the module source. It holds the module this deployment "
            "was applied with; restore it from a copy of the directory, or "
            "download the zip the comment at the top of main.tf names and unzip it "
            f"into {LOCAL_MODULE_DIR}/"
        )
    wanted = main_tf_module_sha256(directory)
    installed = installed_module_sha256(directory)
    if wanted and installed and wanted != installed:
        raise IDPConfigurationError(
            f"main.tf was written for the module with sha256 {wanted}, but "
            f"{LOCAL_MODULE_DIR} holds the one with sha256 {installed}; run "
            "`idp-cli deploy --terraform` from this directory to reconcile them"
        )


def stage_module(directory: Path, data: bytes) -> str:
    """Extract the module zip ``data`` beside the installed module, ready for
    :func:`activate_staged_module`, and return its sha256.

    ``data`` is what :func:`load_module_zip` read and checked. An entry naming a
    path outside the module directory is refused. The extraction goes to
    ``.partial`` and is renamed to ``.staged`` only once it is whole, so a staged
    module is always complete.
    """
    recover_module_dir(directory)
    _, partial, staged, _ = _module_dirs(directory)
    digest = hashlib.sha256(data).hexdigest()
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            root = partial.resolve()
            for info in zf.infolist():
                dest = (partial / info.filename).resolve()
                if dest != root and root not in dest.parents:
                    raise IDPConfigurationError(
                        f"the Terraform module zip has an entry outside the module "
                        f"directory: {info.filename}"
                    )
            partial.mkdir(parents=True)
            zf.extractall(partial)
    except zipfile.BadZipFile as e:
        shutil.rmtree(partial, ignore_errors=True)
        raise IDPConfigurationError("the Terraform module is not a zip file") from e
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    (partial / MODULE_SHA256_FILE).write_text(digest + "\n")
    partial.rename(staged)
    return digest


def activate_staged_module(directory: Path) -> Path:
    """Swap the staged module into ``directory``/:data:`LOCAL_MODULE_DIR`.

    The installed module is moved aside, the staged one moved into place, then
    the old one removed, so a file the new module dropped does not linger. No
    step cleans up after itself: an interruption at any point leaves a state
    :func:`recover_module_dir` resolves, rolling forward because ``main.tf``
    has already been written for the staged module.
    """
    target, _, staged, aside = _module_dirs(directory)
    if target.exists():
        target.rename(aside)
    staged.rename(target)
    if aside.exists():
        shutil.rmtree(aside)
    return target


def install_module(directory: Path, data: bytes) -> Path:
    """:func:`stage_module` then :func:`activate_staged_module`, for a caller
    that does not rewrite ``main.tf`` in between."""
    stage_module(directory, data)
    return activate_staged_module(directory)


def needs_upgrade(directory: Path, module_sha256: str) -> bool:
    """Whether ``init`` should run with ``-upgrade``.

    Only when the module differs from the one the directory was last
    initialised with (or none is recorded): a new module can raise a provider
    floor, and ``init`` without ``-upgrade`` then fails on the existing lock
    file ("locked provider ... does not match configured version constraint").
    Otherwise the providers stay at the versions in ``.terraform.lock.hcl``
    rather than floating to the newest release inside the module's range on
    every deploy.

    The module is identified by the sha256 of its zip, not by its URL: every
    module is read from ``./.idp-module``, and one URL can serve different
    bytes (a development build republished under the same version).
    """
    try:
        recorded = (directory / INIT_MODULE_SHA256_FILE).read_text().strip()
    except OSError:
        return True
    return recorded != module_sha256


def record_module_sha256(directory: Path, module_sha256: str) -> None:
    """Record, after a successful ``init``, the module it was run for."""
    (directory / INIT_MODULE_SHA256_FILE).write_text(module_sha256 + "\n")
    (directory / LEGACY_MODULE_SOURCE_FILE).unlink(missing_ok=True)


def protected_addresses(*manifests: Dict[str, Any]) -> Dict[str, str]:
    """``{module-relative address: why}`` a plan may not delete or replace.

    The union, over the installed and the new module's ``idp-terraform.json``,
    of ``retainedAddresses`` (CloudFormation ``DeletionPolicy: Retain``),
    ``statefulAddresses`` (every resource of a type whose replacement loses
    data, computed by the translator from its ``STATEFUL_TYPES`` list) and
    ``forgottenAddresses`` (renamed custom resources the module forgets with a
    ``removed`` block, whatever their type: deleting one sends the old
    release's handler its Delete, which for most of them destroys what the new
    resource took over). A version-1 manifest has no ``statefulAddresses``; its
    retained ones still count.
    """
    out: Dict[str, str] = {}
    for manifest in manifests:
        for address in manifest.get("statefulAddresses") or []:
            out.setdefault(address, "stateful")
    for manifest in manifests:
        for address in manifest.get("forgottenAddresses") or []:
            out[address] = "forgotten"
    for manifest in manifests:
        for address in manifest.get("retainedAddresses") or []:
            out[address] = "retained"
    return out


#: The manifest of the module a deployment was on before an upgrade, kept beside
#: the configuration from the deploy that installs a different module version until
#: one of its applies succeeds. The deploy installs the new module before it plans,
#: so without it a deploy run again after a refused or failed plan reads the new
#: module as the installed one and loses the protection of everything only the
#: earlier module listed: measured on an upgrade of a 0.6.17 deployment with
#: ``EnableWorkflows=true``, whose second deploy, without
#: ``--terraform-allow-replace-stateful``, planned the DMN engine's artifact bucket
#: for deletion unrefused.
PREVIOUS_MANIFEST_FILE = ".idp-cli-previous-manifest.json"
#: The manifest keys :func:`protected_addresses` reads, which are all that is kept.
PROTECTION_KEYS = (
    "version",
    "statefulAddresses",
    "forgottenAddresses",
    "retainedAddresses",
)


def keep_previous_manifest(
    directory: Path, previous: Dict[str, Any], manifest: Dict[str, Any]
) -> None:
    """Record ``previous`` (:data:`PREVIOUS_MANIFEST_FILE`) when this deploy moves
    the deployment to another module version and none is recorded yet. An existing
    record is kept: it names the module the last successful apply left, which is
    the one whose resources the state still holds."""
    path = Path(directory) / PREVIOUS_MANIFEST_FILE
    if path.exists() or not previous:
        return
    if previous.get("version") == (manifest or {}).get("version"):
        return
    kept = {k: previous[k] for k in PROTECTION_KEYS if k in previous}
    path.write_text(json.dumps(kept, indent=2) + "\n")


def read_previous_manifest(directory: Path) -> Dict[str, Any]:
    """The recorded :data:`PREVIOUS_MANIFEST_FILE`, or ``{}`` when there is none.
    One that cannot be read is an error: guessing would drop protection."""
    path = Path(directory) / PREVIOUS_MANIFEST_FILE
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
        problem = None
        if not isinstance(data, dict):
            problem = "it is not a JSON object"
        else:
            for key in PROTECTION_KEYS[1:]:
                value = data.get(key, [])
                if not isinstance(value, list) or not all(
                    isinstance(a, str) for a in value
                ):
                    problem = f"{key} is not a list of addresses"
        if problem:
            raise ValueError(problem)
    except (OSError, ValueError) as e:
        raise IDPConfigurationError(
            f"{path} cannot be read ({e}). It records the module this deployment "
            "was on before an upgrade that has not applied yet; restore it, or "
            "delete it if you have checked the plan yourself."
        ) from e
    return data


def clear_previous_manifest(directory: Path) -> None:
    """Drop the record once an apply has succeeded."""
    (Path(directory) / PREVIOUS_MANIFEST_FILE).unlink(missing_ok=True)


def protected_deletions(plan: Dict[str, Any], protected: Iterable[str]) -> List[str]:
    """Planned deletions (replacements included) of protected resources.

    ``plan`` is ``terraform show -json <planfile>`` output; ``protected`` are
    module-relative addresses from ``idp-terraform.json``. Each entry is a plan
    address, with `` (replace)`` when the resource is deleted to be recreated.
    A resource whose address changed without a ``moved`` block shows here as a
    deletion of the old address, which is the case this exists for.
    """
    wanted = {MODULE_PREFIX + a for a in protected}
    out = []
    for change in plan.get("resource_changes") or []:
        actions = (change.get("change") or {}).get("actions") or []
        address = change.get("address") or ""
        if "delete" not in actions or strip_instance_keys(address) not in wanted:
            continue
        out.append(address + (" (replace)" if "create" in actions else ""))
    return sorted(out)


#: Kept for callers of the retained-only guard; the deploy guard is wider now.
retained_deletions = protected_deletions

ALLOW_REPLACE_STATEFUL_FLAG = "--terraform-allow-replace-stateful"
#: The flag's earlier name, still accepted.
ALLOW_REPLACE_RETAINED_FLAG = "--terraform-allow-replace-retained"


def refuse_protected_deletions(
    blocked: List[str], directory: Path, why: Optional[Dict[str, str]] = None
) -> None:
    why = why or {}

    def reason(address: str) -> str:
        bare = strip_instance_keys(address.removesuffix(" (replace)"))
        kind = why.get(bare.removeprefix(MODULE_PREFIX))
        return {
            "retained": " (CloudFormation retains it)",
            "stateful": " (holds data)",
            "forgotten": (
                " (a renamed custom resource the module forgets: deleting it "
                "runs the old release's Delete handler)"
            ),
        }.get(kind or "", "")

    forgotten = any(
        why.get(
            strip_instance_keys(a.removesuffix(" (replace)")).removeprefix(
                MODULE_PREFIX
            )
        )
        == "forgotten"
        for a in blocked
    )
    raise IDPStackError(
        f"The plan would delete or replace {len(blocked)} resource(s) that hold "
        "data, that CloudFormation retains (DeletionPolicy Retain), or that the "
        "module forgets, which can lose their data:\n"
        + "\n".join(f"  - {a}{reason(a)}" for a in blocked)
        + f"\nNothing was applied. Review the change with `terraform plan` in "
        f"{directory}. A resource whose address changed needs a `moved` block "
        "(the module generates them from terraform/translator/renames.yaml). "
        + (
            "A forgotten resource needs the module's `removed` block with "
            "`lifecycle { destroy = false }`; check that the module's removed.tf "
            "files are intact and that the binary is Terraform 1.7 or later or "
            "OpenTofu 1.10 or later. "
            if forgotten
            else ""
        )
        + "To "
        f"apply it anyway, re-run with {ALLOW_REPLACE_STATEFUL_FLAG} (SDK: "
        "allow_replace_stateful=True)."
    )


#: Kept for callers of the retained-only guard.
refuse_retained_deletions = refuse_protected_deletions


def _awscc_block(region: str, assume_role_arn: Optional[str]) -> str:
    blocks = render_provider_blocks(region, assume_role_arn, awscc=True)
    return blocks[blocks.index('provider "awscc"') :]


def awscc_provider_block(
    manifest: Dict[str, Any],
    region: Optional[str] = None,
    assume_role_arn: Optional[str] = None,
) -> Optional[str]:
    """The ``awscc`` provider block a module without one needs to reach awscc
    resources left in its state, or None for a module that configures awscc."""
    if manifest.get("usesAwscc", True):
        return None
    return _awscc_block(region or "", assume_role_arn)


def prepare_adoption(
    runner: "TerraformRunner",
    directory: Path,
    manifest: Dict[str, Any],
    region: Optional[str] = None,
    assume_role_arn: Optional[str] = None,
) -> List[Any]:
    """Adopt the state's awscc resources the new module writes as hashicorp/aws.

    Writes the import blocks (``terraform_adopt.ADOPTION_FILE``), then removes
    the old addresses from state, and returns every import the next plan must
    perform: this deploy's and any an interrupted earlier deploy left in the
    file. Empty for a state with nothing to adopt, which is every deployment
    created by a module that has no awscc resources.
    """
    from idp_sdk._core import terraform_adopt as adopt

    try:
        state = adopt.raw_state(runner.capture("state", "pull"))
    except IDPStackError as e:
        if NO_STATE_MESSAGE not in str(e):
            raise
        state = None
    adoptions = adopt.plan_adoptions(state, manifest) if state else []
    if adoptions:
        adopt.write_adoption_file(directory, adoptions)
        logger.info(
            "Adopting %d awscc resource(s) as hashicorp/aws ones: removed from "
            "state and imported at their new addresses (%s)",
            len(adoptions),
            adopt.ADOPTION_FILE,
        )
        runner.state_rm([a.old for a in adoptions])
    leftovers = adopt.leftover_awscc_addresses(state, [a.old for a in adoptions])
    forgotten = adopt.forgettable_leftovers(leftovers)
    if forgotten:
        logger.warning(
            "Removing %d earlier API Gateway deployment(s) from state without "
            "deleting them (%s): %s",
            len(forgotten),
            adopt.FORGET_LEFTOVER_TYPES["awscc_apigateway_deployment"],
            ", ".join(forgotten),
        )
        runner.state_rm(forgotten)
        leftovers = [a for a in leftovers if a not in forgotten]
    if leftovers and not manifest.get("usesAwscc", True):
        # main.tf has no awscc block for this module, but the plan must still
        # destroy these through awscc (they hold nothing the new module keeps).
        logger.info(
            "The state holds %d awscc resource(s) this module no longer has; the "
            "plan destroys them through awscc (%s): %s",
            len(leftovers),
            adopt.LEFTOVER_PROVIDER_FILE,
            ", ".join(leftovers),
        )
        adopt.write_leftover_provider(
            directory, _awscc_block(region or "", assume_role_arn)
        )
    else:
        adopt.write_leftover_provider(directory, None)
    return adopt.read_adoption_file(directory)


#: How many times a plan is made again after leaving out vanished objects.
#: Terraform reports every missing import of one plan together, so one retry is
#: the usual case; the bound stops a loop that makes no progress.
MAX_VANISHED_REPLANS = 3


def plan_adopting(
    runner: "TerraformRunner",
    directory: Path,
    manifest: Dict[str, Any],
    imports: List[Any],
    plan_file: str,
    module_address: str = "module.idp",
) -> Tuple[bool, List[Any]]:
    """``runner.plan_or_cycle``, leaving out an adopted object deleted outside
    Terraform when losing it loses nothing. Returns ``(cycled, imports)``, the
    imports the plan now performs.

    An import whose object is gone fails the whole plan
    (``terraform_adopt.MISSING_IMPORT_MARKER``). Such an import is left out of
    the adoption file, so the plan creates the resource anew, only when both
    hold: the module lists the resource as neither stateful nor retained
    (``terraform_adopt.keeps_data``), and its type is one AWS deletes on its own
    (``terraform_adopt.VANISHING_TYPES``). Terraform's error is the same for a
    wrong import id, and dropping such an import would create a second resource
    and leave the real one unmanaged, so any other type is refused. So is a
    stateful or retained one (a bucket, a table, a key, a user pool, a secret),
    because creating it anew would hide that its data is gone, and an address no
    expected import names. Each left-out import is logged.
    """
    from idp_sdk._core import terraform_adopt as adopt

    for _ in range(MAX_VANISHED_REPLANS + 1):
        try:
            return runner.plan_or_cycle(plan_file), imports
        except adopt.MissingImportObjects as e:
            expected = {i.to for i in imports}
            foreign = [a for a in e.addresses if a not in expected]
            kept = [
                a for a in e.addresses if adopt.keeps_data(a, manifest, module_address)
            ]
            unknown = [
                a
                for a in e.addresses
                if a not in foreign
                and a not in kept
                and not adopt.vanishes_on_its_own(a)
            ]
            if foreign or kept or unknown:
                raise IDPStackError(
                    "The plan was refused: an object the upgrade adopts no longer "
                    "exists in AWS (Terraform: "
                    f"{adopt.MISSING_IMPORT_MARKER!r}).\n"
                    + "".join(
                        f"  - {a}: the module lists it as holding data, so it is "
                        "not created anew in silence\n"
                        for a in kept
                    )
                    + "".join(
                        f"  - {a}: not an import this deploy wrote\n" for a in foreign
                    )
                    + "".join(
                        f"  - {a}: not a type known to be deleted by AWS on its own, "
                        "so a wrong import id cannot be ruled out\n"
                        for a in unknown
                    )
                    + "Nothing was applied, and the deploy puts the state back as it "
                    "was. Find out what happened to the resource. If it is gone for "
                    "good and you accept its loss, remove its earlier awscc address "
                    "from state (`terraform state rm`) and deploy again: the plan "
                    "then creates it empty. See docs/terraform.md, 'Upgrading from a "
                    "module that used awscc'."
                ) from e
            for address in e.addresses:
                logger.warning(
                    "Adopted object %s no longer exists in AWS (deleted outside "
                    "Terraform); its import is left out, and the plan creates it anew",
                    address,
                )
            adopt.drop_imports(directory, e.addresses)
            imports = [i for i in imports if i.to not in set(e.addresses)]
    raise IDPStackError(
        f"The plan still reports missing adopted objects after {MAX_VANISHED_REPLANS} "
        f"attempts; see {Path(directory) / adopt.ADOPTION_FILE}"
    )


def plan_through_cycles(
    runner: "TerraformRunner",
    directory: Path,
    manifest: Dict[str, Any],
    imports: List[Any],
    plan_file: str,
    operation: str,
) -> Tuple[List[Any], List[str]]:
    """:func:`plan_adopting`, rewriting the recorded dependencies when the plan is
    refused with ``Error: Cycle``. Returns ``(imports, rewrites)``: the imports
    the saved plan performs, and one line per rewrite that ran.

    A cycle on an update first gets the boundary rewrite
    (:func:`rewrite_boundary_dependencies`); when the plan still cycles, or that
    rewrite found nothing, the second one (``clear_declared``), each followed by
    a new plan. A cycle on a first deploy, one neither rewrite changes, and one
    left after both are refused. The caller puts the state back when this raises
    (:class:`StateBeforePlan`)."""
    rewrites: List[str] = []
    cycled, imports = plan_adopting(runner, directory, manifest, imports, plan_file)
    if not cycled:
        return imports, rewrites
    if operation != "UPDATE":
        raise IDPStackError(
            "`terraform plan` was refused with Error: Cycle on a first deploy, "
            "which has no recorded dependency to rewrite; see docs/terraform.md"
        )
    for clear_declared in (False, True):
        removed = rewrite_boundary_dependencies(
            runner, directory, clear_declared=clear_declared
        )
        if not removed:
            continue
        which = "second" if clear_declared else "first"
        rewrites.append(
            f"{which} rewrite: removed {removed} recorded "
            + (
                "dependencies of resources the module still declares"
                if clear_declared
                else "dependencies on resources the module no longer declares"
            )
        )
        logger.warning(
            "The plan was refused with Error: Cycle; planning again after the %s "
            "rewrite of the recorded dependencies",
            which,
        )
        # Terraform reports a cycle before it reads any import, so a vanished
        # adopted object first shows up on this plan.
        cycled, imports = plan_adopting(runner, directory, manifest, imports, plan_file)
        if not cycled:
            return imports, rewrites
    if not rewrites:
        raise IDPStackError(
            "`terraform plan` was refused with Error: Cycle, and no recorded "
            "dependency was found to rewrite; see docs/terraform.md"
        )
    raise IDPStackError(
        "`terraform plan` was refused with Error: Cycle again after the recorded "
        "dependencies were rewritten; see docs/terraform.md"
    )


def refuse_incomplete_adoption(
    plan: Dict[str, Any], imports: List[Any], directory: Path
) -> None:
    from idp_sdk._core import terraform_adopt as adopt

    findings = adopt.adoption_findings(plan, imports)
    if findings:
        raise IDPStackError(
            "The plan does not adopt the deployment's earlier awscc resources "
            "exactly, so nothing was applied:\n"
            + "\n".join(f"  - {f}" for f in findings)
            + "\nThe resources are untouched in AWS. The deploy now puts the state "
            "back as it was before it, and logs whether it could; a later deploy "
            f"retries the adoption. Review it with `terraform plan` in {directory}."
        )


def finish_adoption(directory: Path, imports: List[Any]) -> None:
    """After a successful apply the imports are in state; drop their file. Also
    when none is left (every one was of an object that no longer existed,
    :func:`plan_adopting`): the file then holds no import, and the apply has
    created those resources. ``imports`` is kept for callers."""
    from idp_sdk._core import terraform_adopt as adopt

    del imports
    adopt.remove_adoption_file(directory)


def finish_leftovers(runner: "TerraformRunner", directory: Path) -> Optional[str]:
    """After a successful apply, remove ``terraform_adopt.LEFTOVER_PROVIDER_FILE``
    once the state holds no awscc resource (#2890).

    :func:`prepare_adoption` decides about the file before the plan, from the
    state as it was then, so the apply that destroys the last awscc resource
    used to leave the file behind until the next deploy, with the directory
    still declaring the awscc provider. This reads the state again after the
    apply. The file stays when the state still holds an awscc resource, and
    when the state cannot be read: the next deploy decides again, and a provider
    block kept too long is harmless where one removed too early would leave a
    remaining awscc resource with no provider to destroy it through.

    Returns a note for the deploy's result when the file is kept, naming why, so
    that the directory is never left declaring the awscc provider without the
    caller being told; None when there was no file or it was removed.
    """
    from idp_sdk._core import terraform_adopt as adopt

    if not (Path(directory) / adopt.LEFTOVER_PROVIDER_FILE).exists():
        return None
    try:
        state = adopt.raw_state(runner.capture("state", "pull"))
    except (IDPStackError, ValueError) as error:
        logger.warning(
            "Kept %s: the state could not be read after the apply (%s); the next "
            "deploy removes it once the state holds no awscc resource",
            adopt.LEFTOVER_PROVIDER_FILE,
            error,
        )
        return (
            f"kept {adopt.LEFTOVER_PROVIDER_FILE}, which declares the awscc "
            f"provider: the state could not be read after the apply ({error}); "
            "the next deploy removes it once the state holds no awscc resource"
        )
    remaining = adopt.leftover_awscc_addresses(state, [])
    if remaining:
        logger.warning(
            "Kept %s: the state still holds %d awscc resource(s) after the apply: %s",
            adopt.LEFTOVER_PROVIDER_FILE,
            len(remaining),
            ", ".join(remaining),
        )
        return (
            f"kept {adopt.LEFTOVER_PROVIDER_FILE}, which declares the awscc "
            f"provider: the state still holds {len(remaining)} awscc resource(s) "
            f"after the apply ({', '.join(remaining)}); the next deploy decides "
            "again and removes the file once none is left"
        )
    adopt.write_leftover_provider(directory, None)
    if not (Path(directory) / adopt.LEFTOVER_PROVIDER_FILE).exists():
        logger.info(
            "Removed %s: the state holds no awscc resource after the apply",
            adopt.LEFTOVER_PROVIDER_FILE,
        )
    return None


#: The first module whose inline-policy addresses differ from 0.6.15's. An
#: upgrade from a module before it onto it or past it can finish its apply with
#: one of a role's inline policies deleted (measured on 0.6.15 to 0.6.16; #2259);
#: see docs/terraform.md, "What keeps an upgrade from replacing a resource".
ROLE_POLICY_RENAME_VERSION = (0, 6, 16)


def _manifest_version(manifest: Dict[str, Any]) -> Optional[Tuple[int, ...]]:
    version = manifest.get("version")
    if not isinstance(version, str):
        return None
    return _version_sort_key(version)[0] or None


def crosses_role_policy_rename(
    previous_manifest: Dict[str, Any], manifest: Dict[str, Any]
) -> bool:
    """Whether a deploy moved from a module before 0.6.16 onto 0.6.16 or later.

    False when either version is unknown, which includes a first deploy (no
    previous module) and a previous module whose manifest records none.
    """
    old = _manifest_version(previous_manifest)
    new = _manifest_version(manifest)
    return (
        old is not None and new is not None and old < ROLE_POLICY_RENAME_VERSION <= new
    )


def role_policy_check_undecided(
    previous_manifest: Dict[str, Any], manifest: Dict[str, Any]
) -> bool:
    """Whether an update onto a module at or past :data:`ROLE_POLICY_RENAME_VERSION`
    cannot be checked because the installed module's version is unknown.

    The caller asks only for an update (a state exists): the installed module is
    read by :func:`read_installed_manifest`, from ``.terraform/modules`` or
    ``.idp-module/``, and a directory may have kept neither (an S3 state used from
    a new directory); a first deploy has no installed module at all.
    """
    new = _manifest_version(manifest)
    return (
        _manifest_version(previous_manifest) is None
        and new is not None
        and new >= ROLE_POLICY_RENAME_VERSION
    )


def warn_role_policy_check_undecided(directory: Path) -> None:
    """Warn that the pre-0.6.16 check could not be decided.

    Reached only from a directory holding neither ``.terraform/modules`` nor
    ``.idp-module/`` (a new directory pointed at an existing state): a deploy
    leaves ``.idp-module/`` behind, so a kept directory decides the check on
    every later deploy and never warns."""
    logger.warning(
        "If this deployment was ever on a module before 0.6.16, run `terraform "
        "plan` in %s after this apply; if it shows an aws_iam_role_policy to "
        "create, run the same `idp-cli deploy --terraform` again. An upgrade from "
        "such a module can finish with a role missing one of its inline policies, "
        "and this deploy could not check for that itself, because neither "
        "%s/.terraform/modules nor %s/%s records the module it was on. A "
        "deployment that started on 0.6.16 or later is not affected.",
        directory,
        directory,
        directory,
        LOCAL_MODULE_DIR,
    )


def planned_role_policy_creations(plan: Dict[str, Any]) -> List[str]:
    """Addresses of ``aws_iam_role_policy`` resources ``plan`` would create.

    ``plan`` is ``terraform show -json <planfile>`` output. A replacement counts
    too: right after an apply, either one means the apply did not converge.
    """
    out = []
    for change in plan.get("resource_changes") or []:
        actions = (change.get("change") or {}).get("actions") or []
        if change.get("type") == "aws_iam_role_policy" and "create" in actions:
            out.append(change.get("address") or "")
    return sorted(out)


def only_role_policy_creations(plan: Dict[str, Any]) -> List[str]:
    """The ``aws_iam_role_policy`` addresses ``plan`` creates, when creating them is
    all it does; ``[]`` when it changes anything else (or nothing).

    Every other resource change must be a ``no-op`` or a ``read``, and each
    policy change a plain ``create``: a replacement destroys an object too, which
    is what removed the policy in the first place."""
    creations: List[str] = []
    for change in plan.get("resource_changes") or []:
        actions = (change.get("change") or {}).get("actions") or []
        if actions in (["no-op"], ["read"]):
            continue
        if change.get("type") == "aws_iam_role_policy" and actions == ["create"]:
            creations.append(change.get("address") or "")
            continue
        return []
    return sorted(creations)


def check_role_policies_converged(
    runner: "TerraformRunner", directory: Path
) -> List[str]:
    """After an apply that crossed :data:`ROLE_POLICY_RENAME_VERSION`, plan again,
    and apply that plan when all it does is create inline IAM policies. Returns the
    addresses it created.

    The upgrade's apply can delete an inline policy that the same apply had just
    written (a replaced old address held the same policy name), and the plan made
    straight after it then creates it again. A plan that only creates
    ``aws_iam_role_policy`` resources (:func:`only_role_policy_creations`) is
    applied as saved, then planned once more to confirm none is left to create. A
    plan that changes anything else is not applied: it warns, naming the policies
    and the remedy (deploy again). Any failure (Terraform exiting non-zero, the
    binary failing to start, unreadable plan output) is a warning, never raised,
    because the apply it follows has already succeeded.
    """
    remedy_dir = Path(directory)

    def plan_once() -> Dict[str, Any]:
        runner.plan(PLAN_FILE)
        return runner.show_plan(PLAN_FILE)

    created: List[str] = []
    try:
        plan = plan_once()
        missing = planned_role_policy_creations(plan)
        restorable = only_role_policy_creations(plan)
        if missing and restorable == missing:
            logger.warning(
                "The apply finished, but a plan made straight after it creates %d "
                "inline IAM policy(ies) the apply removed (an upgrade from a module "
                "before 0.6.16 can delete a policy the same apply wrote). That plan "
                "creates nothing else, so it is applied now:\n%s",
                len(missing),
                "\n".join(f"  - {a}" for a in missing),
            )
            runner.apply_plan(PLAN_FILE)
            created = missing
            missing = planned_role_policy_creations(plan_once())
    except Exception as e:  # the apply has already succeeded; never raise
        logger.warning(
            "This deploy upgraded from a module before 0.6.16, which can leave a "
            "role without one of its inline policies, but the follow-up plan that "
            "checks for that (or its apply) failed: %s. Run `terraform plan` in %s; "
            "if it shows an aws_iam_role_policy to create, run the same `idp-cli "
            "deploy --terraform` again.",
            e,
            remedy_dir,
        )
        return created
    finally:
        try:
            (remedy_dir / PLAN_FILE).unlink(missing_ok=True)
        except OSError as e:
            logger.warning(
                "Could not remove the plan file %s, which holds the deployment's "
                "variable values: %s. Delete it.",
                remedy_dir / PLAN_FILE,
                e,
            )
    if created and not missing:
        logger.info(
            "Created the %d inline IAM policy(ies) again; a plan now creates none",
            len(created),
        )
    if not missing:
        return created
    logger.warning(
        "The apply finished, but a plan made straight after it would still create "
        "%d inline IAM policy(ies):\n%s\nAn upgrade from a module before 0.6.16 "
        "can finish with a role missing one of its inline policies, and the role "
        "stays without that permission until the next apply. %s Run the same "
        "`idp-cli deploy --terraform` again (or `terraform apply` in %s) to create "
        "them, then `terraform plan` there to confirm nothing is left to create.",
        len(missing),
        "\n".join(f"  - {a}" for a in missing),
        "This deploy applied them once already, and the plan still creates them."
        if created
        else "That plan changes other resources too, so it was not applied.",
        remedy_dir,
    )
    return created


# ---------------------------------------------------------------------------
# State (delete)
# ---------------------------------------------------------------------------

_INSTANCE_KEY = re.compile(r'\[(?:\d+|"(?:[^"\\]|\\.)*")\]')


def strip_instance_keys(address: str) -> str:
    return _INSTANCE_KEY.sub("", address)


def retained_state_addresses(
    retained: Iterable[str], state_list: Iterable[str]
) -> Tuple[List[str], List[str]]:
    """(state entries to remove, retained addresses not in state).

    ``retained`` are module-relative addresses without instance keys; each is
    prefixed with ``module.idp.`` and matched against ``terraform state list``
    entries with their instance keys stripped, so every instance is removed.
    """
    by_bare: Dict[str, List[str]] = {}
    for entry in state_list:
        by_bare.setdefault(strip_instance_keys(entry), []).append(entry)
    remove: List[str] = []
    absent: List[str] = []
    for addr in sorted(set(retained)):
        full = MODULE_PREFIX + addr
        if full in by_bare:
            remove.extend(by_bare[full])
        else:
            absent.append(full)
    return remove, absent


def retained_with_adopted_sources(
    retained: Iterable[str], manifest: Dict[str, Any]
) -> List[str]:
    """``retained`` plus the old ``awscc`` address of every retained resource the
    module adopts (the manifest's ``adoptions``), all module-relative and without
    instance keys.

    A deployment whose upgrade has not applied yet still holds a retained resource
    under its earlier ``awscc`` address (the customer managed key is one), while
    the installed module names only the new one: a delete that matched the new
    address alone would destroy the resource the module retains.
    """
    wanted = {strip_instance_keys(a) for a in retained}
    out = set(wanted)
    for adoption in manifest.get("adoptions") or []:
        targets = {
            strip_instance_keys(t.get("address") or "")
            for t in adoption.get("to") or []
        }
        source = adoption.get("from")
        if isinstance(source, str) and targets & wanted:
            out.add(strip_instance_keys(source))
    return sorted(out)


def _state_resources(state: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    def walk(module):
        yield from module.get("resources", []) or []
        for child in module.get("child_modules", []) or []:
            yield from walk(child)

    root = (state.get("values") or {}).get("root_module") or {}
    yield from walk(root)


_BUCKET_TYPES = {"aws_s3_bucket": "bucket", "awscc_s3_bucket": "bucket_name"}


def state_buckets(state: Dict[str, Any], exclude: Iterable[str] = ()) -> List[Dict]:
    """Buckets to empty before ``terraform destroy``, from ``terraform show
    -json`` output, as the ``bucket_info`` dicts
    :meth:`StackDeployer._empty_buckets` takes. Entries in ``exclude`` (state
    addresses) are left out.

    A bucket with ``force_destroy`` set in state is left out too: destroy
    empties it itself, when it deletes it, which is after everything that
    depends on it. That matters for the custom-resource bridge buckets
    (``cfn_bridge``, one per module), the only buckets the translator creates
    with ``force_destroy``: each holds the physical ID of every custom
    resource in its module, and every custom resource's Delete depends on it,
    so emptying one beforehand sends each of those Deletes without the ID of
    the resource it is meant to delete.
    """
    skip = set(exclude)
    out = []
    for res in _state_resources(state):
        attr = _BUCKET_TYPES.get(res.get("type", ""))
        if res.get("mode") != "managed" or not attr or res.get("address") in skip:
            continue
        if (res.get("values") or {}).get("force_destroy") is True:
            continue
        name = (res.get("values") or {}).get(attr)
        if name:
            out.append({"logical_id": res["address"], "bucket_name": name})
    return out


_PHYSICAL_ATTRS = (
    "bucket",
    "bucket_name",
    "name",
    "table_name",
    "log_group_name",
    "id",
)


def _category(tf_type: str) -> str:
    if "dynamodb_table" in tf_type:
        return "dynamodb_tables"
    if "s3_bucket" in tf_type and tf_type.endswith("bucket"):
        return "s3_buckets"
    if "log_group" in tf_type:
        return "log_groups"
    return "other"


#: A role's own policies in state: CloudFormation keeps them as part of a
#: retained role, Terraform holds each as a resource naming the role.
ROLE_POLICY_TYPES = ("aws_iam_role_policy_attachment", "aws_iam_role_policy")
_ROLE_TYPES = {"aws_iam_role": "name", "awscc_iam_role": "role_name"}
API_GATEWAY_ACCOUNT_TYPES = ("aws_api_gateway_account", "awscc_apigateway_account")


def retained_role_policies(state: Dict[str, Any], removed: Iterable[str]) -> List[str]:
    """State addresses of the policies of the retained roles in ``removed``.

    A delete keeps a retained role, as CloudFormation does; CloudFormation keeps
    the role's policies with it, so a delete that kept only the role would destroy
    them and leave a role that can do nothing. For the API Gateway CloudWatch role
    that is the role the Region's account setting may still name, and logging
    then stops for every REST API in the Region. A module from before 0.7.1 does
    not list the policies in ``retainedAddresses``, so they are read from state.
    """
    wanted = set(removed)
    resources = list(_state_resources(state))
    roles = {
        str((res.get("values") or {}).get(_ROLE_TYPES[str(res.get("type"))]))
        for res in resources
        if res.get("address") in wanted and res.get("type") in _ROLE_TYPES
    }
    return [
        str(res["address"])
        for res in resources
        if res.get("type") in ROLE_POLICY_TYPES
        and res.get("address") not in wanted
        and str((res.get("values") or {}).get("role")) in roles
    ]


def retained_logging_roles(state: Dict[str, Any], removed: Iterable[str]) -> List[str]:
    """Names of the retained roles in ``removed`` that a retained API Gateway
    account setting in ``removed`` names: this deployment's logging role, when
    the deployment manages the Region's setting."""
    wanted = set(removed)
    resources = [r for r in _state_resources(state) if r.get("address") in wanted]
    arns = set()
    for res in resources:
        if res.get("type") in API_GATEWAY_ACCOUNT_TYPES:
            vals = res.get("values") or {}
            arn = vals.get("cloudwatch_role_arn") or vals.get("cloud_watch_role_arn")
            if arn:
                arns.add(str(arn))
    return sorted(
        str((res.get("values") or {}).get(_ROLE_TYPES[str(res.get("type"))]))
        for res in resources
        if res.get("type") in _ROLE_TYPES
        and str((res.get("values") or {}).get("arn")) in arns
    )


def retained_report(state: Dict[str, Any], removed: Iterable[str]) -> Dict[str, List]:
    """The retained resources in the shape
    :meth:`StackDeployer.get_retained_resources_after_deletion` returns, plus
    ``service_log_groups``: the log groups AWS services created for resources
    this delete destroys, which are left behind (see :func:`service_log_groups`).
    An entry whose identifier is not a readable name carries a ``display_name``.
    """
    report: Dict[str, List] = {
        "dynamodb_tables": [],
        "log_groups": [],
        "s3_buckets": [],
        "other": [],
    }
    wanted = set(removed)
    for res in _state_resources(state):
        if res.get("address") not in wanted:
            continue
        if str(res.get("type", "")).startswith(
            ("aws_s3_bucket_", "time_static", *ROLE_POLICY_TYPES)
        ):
            # A retained bucket's settings (encryption, versioning, ...) and a
            # retained role's policies are separate Terraform resources kept with
            # it; report the bucket or the role once.
            continue
        vals = res.get("values") or {}
        physical = next((vals[a] for a in _PHYSICAL_ATTRS if vals.get(a)), None)
        entry = {
            "logical_id": res["address"],
            "physical_id": physical,
            "type": res.get("type"),
            "status": "RETAINED",
            "status_reason": "Removed from Terraform state before destroy",
            "stack": "terraform",
        }
        describe = _DISPLAY_NAMES.get(str(res.get("type", "")))
        if describe:
            entry["display_name"] = describe(vals)
        report[_category(res.get("type", ""))].append(entry)
    report["service_log_groups"] = service_log_groups(state, wanted)
    return report


def _api_gateway_account(vals: Dict[str, Any]) -> str:
    role = vals.get("cloudwatch_role_arn")
    text = "API Gateway account settings for this Region"
    return f"{text} (CloudWatch Logs role {role})" if role else text


def api_gateway_account_display(role_arn: str, role_missing: bool = False) -> str:
    """The report's name for the retained account setting as read after the
    delete settled the logging role: the state's value may name a role the
    delete has just deleted, or one deleted by hand."""
    text = "API Gateway account settings for this Region"
    if not role_arn:
        return f"{text} (names no CloudWatch Logs role)"
    if role_missing:
        return (
            f"{text} (CloudWatch Logs role {role_arn}, which no longer exists, so "
            "API Gateway logging in the Region is not working)"
        )
    return f"{text} (CloudWatch Logs role {role_arn})"


def _kms_key(vals: Dict[str, Any]) -> str:
    key = vals.get("key_id") or vals.get("id")
    return f"KMS key {key}, which encrypts the retained buckets"


#: Resources whose only identifier is not a name a reader can act on. The
#: account-level API Gateway setting's id is the provider's or Cloud Control's
#: identifier, which says nothing about what was kept; a KMS key's id says
#: nothing about why it was kept.
_DISPLAY_NAMES = {
    "aws_api_gateway_account": _api_gateway_account,
    "awscc_apigateway_account": _api_gateway_account,
    "aws_kms_key": _kms_key,
    "awscc_kms_key": _kms_key,
}


def _block(value: Any) -> Dict[str, Any]:
    """A nested block from ``terraform show -json``: the aws provider renders one
    as a list of objects, awscc's single-nested attributes as an object."""
    if isinstance(value, list):
        value = value[0] if value else None
    return value if isinstance(value, dict) else {}


def _log_group_names(state: Dict[str, Any]) -> set:
    names = set()
    for res in _state_resources(state):
        if res.get("mode", "managed") != "managed":
            continue
        if "log_group" not in str(res.get("type", "")):
            continue
        vals = res.get("values") or {}
        name = vals.get("name") or vals.get("log_group_name")
        if name:
            names.add(name)
    return names


def _glue_crawler_log_group(
    vals: Dict[str, Any], security_configs: Dict[str, Dict[str, Any]]
) -> tuple:
    """(log group, shared) for a Glue crawler.

    A crawler writes to ``/aws-glue/crawlers``, which every crawler in the
    Region shares, unless its security configuration encrypts CloudWatch Logs;
    then Glue writes to ``/aws-glue/crawlers-role/<role name>-<configuration>``
    (AWS Glue Developer Guide, "Encrypting logs written to CloudWatch Logs").
    """
    config_name = vals.get("crawler_security_configuration") or vals.get(
        "security_configuration"
    )
    config = security_configs.get(config_name or "") or {}
    encryption = _block(config.get("encryption_configuration"))
    mode = _block(encryption.get("cloudwatch_encryption")).get(
        "cloudwatch_encryption_mode"
    )
    role = str(vals.get("role") or "").rsplit("/", 1)[-1]
    if mode and str(mode).upper() != "DISABLED" and role:
        return f"/aws-glue/crawlers-role/{role}-{config_name}", False
    return "/aws-glue/crawlers", True


def service_log_groups(
    state: Dict[str, Any], exclude: Iterable[str] = ()
) -> List[Dict[str, Any]]:
    """Log groups AWS services create on the deployment's behalf, which neither
    ``destroy`` nor a CloudFormation stack delete removes.

    Derived from the state: a Lambda function logging to its default
    ``/aws/lambda/<function>`` group, a CodeBuild project logging to its default
    ``/aws/codebuild/<project>`` group, and a Glue crawler, when no log group of
    that name is in the state. The service creates the group the first time the
    resource runs, so a function or build that never ran left none. A group
    named explicitly but not in the state is someone else's and is not listed.
    Resources in ``exclude`` (state addresses, the retained ones) are kept, so
    their groups are not left behind by this delete.
    """
    skip = set(exclude)
    declared = _log_group_names(state)
    resources = [
        r
        for r in _state_resources(state)
        if r.get("mode", "managed") == "managed" and r.get("address") not in skip
    ]
    security_configs = {}
    for res in resources:
        if "glue_security_configuration" in str(res.get("type", "")):
            vals = res.get("values") or {}
            for key in ("name", "id"):
                if vals.get(key):
                    security_configs[vals[key]] = vals

    found: Dict[str, Dict[str, Any]] = {}

    def add(group: str, res: Dict[str, Any], reason: str, shared: bool = False):
        if group in declared:
            return None
        entry = found.setdefault(
            group,
            {
                "logical_id": res["address"],
                "physical_id": group,
                "type": "aws_cloudwatch_log_group",
                "status": "NOT_MANAGED",
                "status_reason": reason,
                "stack": "terraform",
                "created_for": [],
                "shared": shared,
            },
        )
        entry["created_for"].append(res["address"])
        return entry

    for res in resources:
        tf_type = str(res.get("type", ""))
        vals = res.get("values") or {}
        if tf_type == "aws_lambda_function" and vals.get("function_name"):
            default = f"/aws/lambda/{vals['function_name']}"
            configured = _block(vals.get("logging_config")).get("log_group")
            if not configured or configured == default:
                add(default, res, "Created by Lambda when the function first ran")
        elif tf_type == "aws_codebuild_project" and vals.get("name"):
            default = f"/aws/codebuild/{vals['name']}"
            logs = _block(_block(vals.get("logs_config")).get("cloudwatch_logs"))
            if str(logs.get("status") or "ENABLED").upper() == "DISABLED":
                continue
            configured = logs.get("group_name")
            if not configured or configured == default:
                add(default, res, "Created by CodeBuild when a build first ran")
        elif tf_type in ("aws_glue_crawler", "awscc_glue_crawler"):
            group, shared = _glue_crawler_log_group(vals, security_configs)
            entry = add(
                group, res, "Created by AWS Glue when the crawler first ran", shared
            )
            if entry is not None and shared:
                # The group is not this deployment's; its streams, named after
                # the crawler, are.
                entry.setdefault("log_streams", []).append(
                    vals.get("name") or res["address"]
                )
    return sorted(found.values(), key=lambda e: e["physical_id"])


# ---------------------------------------------------------------------------
# The binary
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Where the state is kept: local (the default) or an S3 backend
# ---------------------------------------------------------------------------

#: ``terraform_state`` values. ``local`` writes no backend, as before the option
#: existed; ``s3`` writes :data:`BACKEND_FILE` naming a bucket idp-cli manages.
STATE_LOCAL = "local"
STATE_S3 = "s3"
STATE_CHOICES = (STATE_LOCAL, STATE_S3)
BACKEND_FILE = "backend.tf"
#: The local state file Terraform writes with no backend configured.
LOCAL_STATE_FILE = "terraform.tfstate"
_BUCKET_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")


def check_terraform_state(value: Optional[str]) -> Optional[str]:
    """``value`` normalised; ``None`` stays ``None`` (:func:`default_terraform_state`
    decides it per directory)."""
    if value is None:
        return None
    choice = value.strip().lower()
    if choice not in STATE_CHOICES:
        raise IDPConfigurationError(
            f"terraform_state must be one of {', '.join(STATE_CHOICES)}, not {value!r}"
        )
    return choice


#: What makes a directory one an earlier deploy (or its owner) has already used:
#: a deploy without ``terraform_state`` keeps such a directory's backend.
_DIRECTORY_IN_USE = ("main.tf", LOCAL_STATE_FILE, BACKEND_FILE, ".terraform")


def default_terraform_state(directory: Path) -> str:
    """The backend a deploy without ``terraform_state`` uses for ``directory``.

    :data:`STATE_S3` for a new directory (none of ``main.tf``, ``terraform.tfstate``,
    ``backend.tf`` or ``.terraform/`` in it) and for one whose ``backend.tf``
    idp-cli wrote. :data:`STATE_LOCAL` for any other directory, which keeps the
    backend it has: a local ``terraform.tfstate`` stays local until a deploy with
    ``terraform_state="s3"`` moves it (:func:`migrate_local_state`), and a backend
    its owner wrote is left alone."""
    directory = Path(directory)
    backend_tf = directory / BACKEND_FILE
    if backend_tf.is_file() and ROOT_MARKER in backend_tf.read_text():
        return STATE_S3
    if any((directory / name).exists() for name in _DIRECTORY_IN_USE):
        return STATE_LOCAL
    return STATE_S3


def state_bucket_name(account: str, region: str, stack_name: str) -> str:
    """The deployment's state bucket: one per account, Region and deployment.

    The stack name goes in the middle because it may end in a hyphen, which a
    bucket name may not; a Region always ends in a digit. Lowercased, as S3
    requires: two deployments whose names differ only in case share a bucket,
    and their state objects are still apart, because :func:`state_key` keeps
    the name's case.
    """
    name = f"idp-tf-{stack_name.lower()}-{account}-{region}"
    if not _BUCKET_NAME.match(name):
        raise IDPConfigurationError(
            f"cannot name a state bucket for {stack_name!r} in {region}: {name!r} "
            "is not a valid S3 bucket name (at most 63 characters of lowercase "
            "letters, digits and hyphens)"
        )
    return name


def state_key(stack_name: str) -> str:
    return f"{stack_name}/{LOCAL_STATE_FILE}"


def state_lock_table_name(stack_name: str) -> str:
    """The DynamoDB table the backend locks the state with.

    Not S3-native locking (``use_lockfile``): that needs Terraform or OpenTofu
    1.10, and the oldest releases ``make terraform-check`` validates the module
    with are 1.7. Two operators whose binaries chose different mechanisms would
    not exclude each other, so every deploy uses the table.
    """
    return f"idp-tf-lock-{stack_name}"


class StateBackend(dict):
    """The S3 backend a deploy writes: ``bucket``, ``key``, ``region``,
    ``dynamodb_table``, plus what :func:`ensure_state_backend` found
    (``created_bucket``, ``created_table``, ``state_exists``)."""

    @property
    def bucket(self) -> str:
        return self["bucket"]


def render_backend_tf(backend: Dict[str, Any]) -> str:
    return "\n".join(
        [
            ROOT_MARKER,
            "# Rewritten on every deploy with --terraform-state s3. The bucket and",
            "# the lock table are kept when the deployment is deleted.",
            "",
            "terraform {",
            '  backend "s3" {',
            f"    bucket         = {json.dumps(backend['bucket'])}",
            f"    key            = {json.dumps(backend['key'])}",
            f"    region         = {json.dumps(backend['region'])}",
            "    encrypt        = true",
            f"    dynamodb_table = {json.dumps(backend['dynamodb_table'])}",
            "  }",
            "}",
            "",
        ]
    )


def state_bucket_policy(bucket: str, partition: str) -> Dict[str, Any]:
    """Deny every request that is not over TLS: the state holds secrets in clear."""
    arn = f"arn:{partition}:s3:::{bucket}"
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "DenyInsecureTransport",
                "Effect": "Deny",
                "Principal": "*",
                "Action": "s3:*",
                "Resource": [arn, f"{arn}/*"],
                "Condition": {"Bool": {"aws:SecureTransport": "false"}},
            }
        ],
    }


_PUBLIC_ACCESS_BLOCK = {
    "BlockPublicAcls": True,
    "IgnorePublicAcls": True,
    "BlockPublicPolicy": True,
    "RestrictPublicBuckets": True,
}
_SSE_S3 = {
    "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]
}


def _error_code(e: Exception) -> str:
    return str(getattr(e, "response", {}).get("Error", {}).get("Code", ""))


def check_backend_switch(directory: Path, terraform_state: str) -> bool:
    """Refuse a change of backend a deploy cannot carry out; return whether this
    deploy moves a local state into S3 (:func:`migrate_local_state`).

    ``terraform_state="s3"`` on a directory holding a local ``terraform.tfstate``
    and no backend of its owner's is that move. Refused: a switch from a
    ``backend.tf`` idp-cli wrote back to a local state, overwriting a
    ``backend.tf`` idp-cli did not write, and a move out of a backend ``terraform
    init`` recorded for the directory (one its owner configured elsewhere).
    """
    directory = Path(directory)
    backend_tf = directory / BACKEND_FILE
    managed = backend_tf.is_file() and ROOT_MARKER in backend_tf.read_text()
    if terraform_state == STATE_LOCAL:
        if managed:
            raise IDPConfigurationError(
                f"{directory} keeps its Terraform state in S3 (see {backend_tf}); "
                "pass --terraform-state s3 (terraform_state='s3') to deploy it. "
                "Moving the state back to a local file is not supported."
            )
        return False
    if backend_tf.exists() and not managed:
        raise IDPConfigurationError(
            f"{backend_tf} exists and was not written by idp-cli; refusing to "
            "overwrite it. Remove it, or deploy without --terraform-state s3 to "
            "keep the backend it configures."
        )
    if managed or not (directory / LOCAL_STATE_FILE).exists():
        return False
    recorded = initialised_backend_type(directory)
    if recorded not in (None, "local"):
        raise IDPConfigurationError(
            f"{directory} holds a local {LOCAL_STATE_FILE}, but `terraform init` "
            f"recorded a {recorded} backend for it (configured outside "
            f"{BACKEND_FILE}); refusing to move a state whose backend is not "
            "known. Remove that backend block, or deploy without --terraform-state "
            "s3."
        )
    if not (directory / "main.tf").is_file():
        raise IDPConfigurationError(
            f"{directory} holds a local {LOCAL_STATE_FILE} but no main.tf; move the "
            "state from the directory it was deployed from."
        )
    return True


def ensure_state_backend(
    region: str,
    stack_name: str,
    *,
    s3: Any = None,
    sts: Any = None,
    dynamodb: Any = None,
    create: bool = True,
) -> StateBackend:
    """Create the state bucket and lock table if missing; reuse them if present.

    A new bucket gets a public access block, versioning, SSE-S3 default
    encryption and a policy denying non-TLS requests. An existing bucket must
    belong to the caller's account (a bucket of that name in another account is
    refused, never written to); it is never recreated or emptied, and of those
    four settings only the ones it lacks entirely are applied, which finishes a
    creation an earlier deploy was interrupted in. A setting someone changed
    (versioning suspended, a different policy) is left alone with a warning.

    With ``create=False`` (a plan-only run) nothing is created or changed: a
    missing bucket or lock table is refused with :class:`IDPConfigurationError`,
    and an existing bucket's missing settings are left for the next deploy. The
    calls made are then reads only, so the plan reads the state where it is.
    """
    import boto3

    sts = sts or boto3.client("sts", region_name=region)
    s3 = s3 or boto3.client("s3", region_name=region)
    dynamodb = dynamodb or boto3.client("dynamodb", region_name=region)

    identity = sts.get_caller_identity()
    account = identity["Account"]
    partition = identity["Arn"].split(":")[1]
    bucket = state_bucket_name(account, region, stack_name)
    key = state_key(stack_name)
    table = state_lock_table_name(stack_name)

    created_bucket = False
    if not _state_bucket_is_owned(s3, bucket, account):
        if not create:
            raise _no_state_backend(stack_name, region, f"state bucket {bucket}")
        created_bucket = _create_state_bucket(s3, bucket, region)
    if create:
        _complete_state_bucket(s3, bucket, partition, account)
    logger.info(
        "%s Terraform state bucket %s",
        "Created" if created_bucket else "Reusing",
        bucket,
    )

    created_table = False
    try:
        dynamodb.describe_table(TableName=table)
    except Exception as e:
        if _error_code(e) != "ResourceNotFoundException":
            raise
        if not create:
            raise _no_state_backend(
                stack_name, region, f"state lock table {table}"
            ) from e
        dynamodb.create_table(
            TableName=table,
            AttributeDefinitions=[{"AttributeName": "LockID", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "LockID", "KeyType": "HASH"}],
            BillingMode="PAY_PER_REQUEST",
        )
        dynamodb.get_waiter("table_exists").wait(TableName=table)
        created_table = True
        logger.info("Created Terraform state lock table %s", table)

    state_exists = True
    if created_bucket:
        state_exists = False
    else:
        try:
            s3.head_object(Bucket=bucket, Key=key, ExpectedBucketOwner=account)
        except Exception as e:
            if _error_code(e) not in ("404", "NoSuchKey", "NotFound"):
                raise
            state_exists = False
    return StateBackend(
        bucket=bucket,
        key=key,
        region=region,
        dynamodb_table=table,
        created_bucket=created_bucket,
        created_table=created_table,
        state_exists=state_exists,
    )


def _no_state_backend(
    stack_name: str, region: str, missing: str
) -> IDPConfigurationError:
    """The refusal of a plan-only run whose S3 backend does not exist yet."""
    return IDPConfigurationError(
        f"{missing} does not exist in {region}, so there is no Terraform state in "
        f"S3 for {stack_name} to plan against, and a plan-only run creates no AWS "
        "resources. Check that the directory is the one the deployment was "
        "deployed from; to plan a new deployment without creating its state "
        "backend, pass --terraform-state local (terraform_state='local'). Nothing "
        "was written."
    )


def _state_bucket_is_owned(s3: Any, bucket: str, account: str) -> bool:
    """``True`` when ``bucket`` is a bucket of ``account``, ``False`` when no
    bucket has that name; refuses one that exists but is not provably the
    account's (another account's, or one these credentials cannot list)."""
    try:
        s3.head_bucket(Bucket=bucket, ExpectedBucketOwner=account)
    except Exception as e:  # botocore ClientError
        code = _error_code(e)
        if code not in ("404", "NoSuchBucket", "NotFound"):
            raise IDPConfigurationError(
                f"state bucket {bucket} exists but is not readable as a bucket of "
                f"account {account} ({code or e}): it belongs to another account, "
                "or these credentials lack s3:ListBucket on it. Nothing was "
                "written to it."
            ) from e
        return False
    return True


_BACKEND_SETTING = re.compile(r'^\s*(bucket|key|region)\s*=\s*("(?:[^"\\]|\\.)*")\s*$')


def backend_settings(text: str) -> Dict[str, Optional[str]]:
    """The ``bucket``, ``key`` and ``region`` lines of a ``backend.tf``, each as
    the first value written for it, or ``None`` when that value cannot be read.
    A setting the text does not name is absent. Each caller decides what a missing
    or unreadable value means."""
    found: Dict[str, Optional[str]] = {}
    for line in text.splitlines():
        m = _BACKEND_SETTING.match(line)
        if m:
            try:
                found.setdefault(m.group(1), json.loads(m.group(2)))
            except ValueError:
                found.setdefault(m.group(1), None)
    return found


def read_managed_backend(directory: Path) -> Optional[Dict[str, str]]:
    """``bucket``, ``key`` and ``region`` of the ``backend.tf`` idp-cli wrote in
    ``directory``; ``None`` when there is none (local state, or a backend the
    user wrote, which idp-cli leaves to them)."""
    backend_tf = Path(directory) / BACKEND_FILE
    if not backend_tf.is_file():
        return None
    text = backend_tf.read_text()
    if ROOT_MARKER not in text:
        return None
    found = {k: v for k, v in backend_settings(text).items() if v is not None}
    if not found.get("bucket"):
        raise IDPConfigurationError(
            f"{backend_tf} was written by idp-cli but names no state bucket "
            'idp-cli can read; restore its `bucket = "..."` line as idp-cli '
            "wrote it, with nothing else on the line, and run the delete again"
        )
    return found


def initialised_backend_type(directory: Path) -> Optional[str]:
    """The backend type ``terraform init`` recorded for ``directory`` in
    ``.terraform/terraform.tfstate`` (``"s3"``, for a backend the user wrote or
    idp-cli wrote, or ``"local"`` for a ``backend "local"`` block, whose ``path``
    may put the state somewhere other than ``terraform.tfstate``); ``None`` when
    it recorded none, which is the implied local backend."""
    path = Path(directory) / ".terraform" / LOCAL_STATE_FILE
    try:
        recorded = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    backend = recorded.get("backend") if isinstance(recorded, dict) else None
    kind = backend.get("type") if isinstance(backend, dict) else None
    return kind if isinstance(kind, str) and kind else None


def verify_state_backend(
    directory: Path, region: str, *, s3: Any = None, sts: Any = None
) -> Optional[str]:
    """Before Terraform reads the state of ``directory``: the state bucket in
    the ``backend.tf`` idp-cli wrote must be a bucket of the caller's account,
    the check :func:`ensure_state_backend` makes on deploy.

    Returns the bucket, or ``None`` when the directory has no such backend.
    Refuses a bucket of another account, and one that does not exist, since
    then there is no state of this deployment to destroy from.
    """
    backend = read_managed_backend(directory)
    if backend is None:
        return None
    import boto3

    bucket = backend["bucket"]
    bucket_region = backend.get("region") or region
    sts = sts or boto3.client("sts", region_name=region)
    s3 = s3 or boto3.client("s3", region_name=bucket_region)
    account = sts.get_caller_identity()["Account"]
    if not _state_bucket_is_owned(s3, bucket, account):
        raise IDPConfigurationError(
            f"state bucket {bucket}, named in {Path(directory) / BACKEND_FILE}, "
            f"does not exist in account {account}, so there is no state of this "
            "deployment to destroy. Run the delete with credentials of the "
            "account that deployed it."
        )
    return bucket


def _create_state_bucket(s3: Any, bucket: str, region: str) -> bool:
    """Create ``bucket``; ``False`` when it turned out to be the caller's already."""
    kwargs: Dict[str, Any] = {"Bucket": bucket}
    if region != "us-east-1":
        kwargs["CreateBucketConfiguration"] = {"LocationConstraint": region}
    try:
        s3.create_bucket(**kwargs)
    except Exception as e:
        if _error_code(e) == "BucketAlreadyOwnedByYou":
            return False
        if _error_code(e) == "BucketAlreadyExists":
            raise IDPConfigurationError(
                f"state bucket name {bucket} is taken by another account; "
                "nothing was written to it"
            ) from e
        raise
    s3.get_waiter("bucket_exists").wait(Bucket=bucket)
    return True


def _complete_state_bucket(s3: Any, bucket: str, partition: str, account: str) -> None:
    """Apply each protective setting the bucket lacks entirely; warn on a changed one.

    Every call names the expected owner, so none can reach a bucket that changed
    hands after :func:`ensure_state_backend` checked it.
    """
    own = {"Bucket": bucket, "ExpectedBucketOwner": account}
    try:
        pab = s3.get_public_access_block(**own)
    except Exception as e:
        if _error_code(e) != "NoSuchPublicAccessBlockConfiguration":
            raise
        s3.put_public_access_block(
            **own, PublicAccessBlockConfiguration=_PUBLIC_ACCESS_BLOCK
        )
        pab = None

    if pab is not None:
        off = sorted(
            k
            for k in _PUBLIC_ACCESS_BLOCK
            if not pab.get("PublicAccessBlockConfiguration", {}).get(k)
        )
        if off:
            logger.warning(
                "State bucket %s's public access block has %s off; it was left "
                "as it is",
                bucket,
                ", ".join(off),
            )

    status = s3.get_bucket_versioning(**own).get("Status")
    if status is None:
        s3.put_bucket_versioning(**own, VersioningConfiguration={"Status": "Enabled"})
    elif status != "Enabled":
        logger.warning(
            "Versioning on state bucket %s is %s; a lost or corrupted state "
            "cannot be recovered from an earlier version",
            bucket,
            status,
        )

    try:
        s3.get_bucket_encryption(**own)
    except Exception as e:
        if _error_code(e) != "ServerSideEncryptionConfigurationNotFoundError":
            raise
        s3.put_bucket_encryption(**own, ServerSideEncryptionConfiguration=_SSE_S3)

    try:
        policy = json.loads(s3.get_bucket_policy(**own)["Policy"])
    except Exception as e:
        if _error_code(e) != "NoSuchBucketPolicy":
            raise
        s3.put_bucket_policy(
            **own, Policy=json.dumps(state_bucket_policy(bucket, partition))
        )
        return
    if not any(
        s.get("Effect") == "Deny"
        and "false"
        == str(
            (s.get("Condition") or {}).get("Bool", {}).get("aws:SecureTransport", "")
        ).lower()
        for s in policy.get("Statement") or []
    ):
        logger.warning(
            "State bucket %s has a bucket policy without a deny on non-TLS "
            "requests; it was left as it is",
            bucket,
        )


def write_backend_tf(directory: Path, backend: Dict[str, Any]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / BACKEND_FILE).write_text(render_backend_tf(backend))


#: Where ``idp-cli terraform rewrite-dependencies``, the migration's ``remove-mcp``
#: and the move of a local state into S3 (:func:`migrate_local_state`) back up the
#: state, under the user's home directory: never inside the root configuration,
#: which is typically a git repository, while the state holds the module's secret
#: values.
STATE_BACKUP_DIR = Path(".idp-cli") / "terraform-backups"


def state_backup_directory(directory: Path) -> Path:
    """The per-user directory the state of the root configuration in
    ``directory`` is backed up to: its name, made safe for a path, and a hash of
    its absolute path, so two roots with the same name do not share one."""
    resolved = str(Path(directory).resolve())
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(resolved).name).strip("._") or "root"
    digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:12]
    return Path.home() / STATE_BACKUP_DIR / f"{name}-{digest}"


def private_directory(path: Path) -> None:
    """Create ``path`` and any missing parent, each readable by its owner only."""
    missing = []
    for candidate in (path, *path.parents):
        if candidate.exists():
            break
        missing.append(candidate)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    for created in (*missing, path):
        os.chmod(created, 0o700)


def migrate_local_state(
    runner: "TerraformRunner", directory: Path, backend: Dict[str, Any]
) -> Dict[str, Any]:
    """Move the local ``terraform.tfstate`` in ``directory`` into ``backend``.

    Run before the deploy writes anything for the new module, so the
    configuration ``init`` reads is the one the state was applied with. Refuses
    when the bucket already holds a state at the key (``backend["state_exists"]``):
    copying would overwrite it. Then it writes the local state to a backup file
    readable by its owner only, outside the directory
    (``~/.idp-cli/terraform-backups/``), writes ``backend.tf``, runs ``terraform
    init -migrate-state -force-copy``, and compares ``terraform state list`` with
    the addresses the local state held. Only when they match are the local
    ``terraform.tfstate`` and every backup Terraform left beside it
    (``terraform.tfstate.backup``, ``terraform.tfstate.<timestamp>.backup``)
    moved into the backup directory, so the directory keeps no copy of the
    state's values. On any
    failure the directory is put back as it was (``backend.tf`` removed, the
    backend ``init`` recorded restored) and the local state is left in place.

    Returns ``{"addresses": n, "backup": path}``.
    """
    directory = Path(directory)
    if backend.get("state_exists"):
        raise IDPConfigurationError(
            f"s3://{backend['bucket']}/{backend['key']} already holds a state, and "
            f"{directory} holds a local {LOCAL_STATE_FILE}; refusing to copy one "
            "over the other. Deploy from the directory whose state is the "
            "deployment's, or remove the one that is not (keep a copy) first."
        )
    local = directory / LOCAL_STATE_FILE
    try:
        local_state = json.loads(local.read_text())
    except (OSError, ValueError) as e:
        raise IDPConfigurationError(f"cannot read {local}: {e}") from e
    expected = {
        f"{_state_resource_address(r)}{_instance_suffix(i)}"
        for r in local_state.get("resources") or []
        if r.get("mode") != "data"
        for i in r.get("instances") or []
    }
    folder = state_backup_directory(directory)
    private_directory(folder)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup = folder / f"idp-migrate-local-state-{stamp}.tfstate"
    write_private(backup, local.read_text())
    recorded_path = directory / ".terraform" / LOCAL_STATE_FILE
    recorded = recorded_path.read_text() if recorded_path.is_file() else None
    try:
        write_backend_tf(directory, backend)
        runner.check_version()
        runner.run("init", "-input=false", "-migrate-state", "-force-copy")
        found = {
            a
            for a in runner.state_list()
            if not a.startswith("data.") and ".data." not in a
        }
        if found != expected:
            missing = sorted(expected - found)
            extra = sorted(found - expected)
            raise IDPStackError(
                "the state in S3 after `terraform init -migrate-state` does not "
                f"hold the addresses the local state held ({len(missing)} missing, "
                f"{len(extra)} extra; first: {(missing or extra)[:3]})"
            )
    except BaseException:
        (directory / BACKEND_FILE).unlink(missing_ok=True)
        if recorded is None:
            recorded_path.unlink(missing_ok=True)
        else:
            recorded_path.write_text(recorded)
        logger.error(
            "Moving the local state into S3 failed; %s is unchanged and %s was "
            "removed again. A copy of the state is in %s. If s3://%s/%s now holds "
            "an object, delete it before trying again.",
            local,
            directory / BACKEND_FILE,
            backup,
            backend["bucket"],
            backend["key"],
        )
        raise
    # terraform.tfstate, terraform.tfstate.backup, and the
    # terraform.tfstate.<timestamp>.backup copies `state rm` and `state push`
    # leave beside a local state: each holds the state's values.
    for path in sorted(directory.glob(f"{LOCAL_STATE_FILE}*")):
        if path.is_file() and (
            path.name == LOCAL_STATE_FILE or path.name.endswith(".backup")
        ):
            target = folder / f"{path.name}-{stamp}"
            shutil.move(str(path), str(target))
            os.chmod(target, 0o600)
    backend["state_exists"] = True
    logger.warning(
        "Moved the local state (%d resource instances) into s3://%s/%s. The local "
        "%s was moved to %s, readable by you only; delete it once you no longer "
        "need it.",
        len(expected),
        backend["bucket"],
        backend["key"],
        LOCAL_STATE_FILE,
        folder,
    )
    return {"addresses": len(expected), "backup": str(backup)}


def _instance_suffix(instance: Dict[str, Any]) -> str:
    """The ``[key]`` ``terraform state list`` prints after an instance's address."""
    if "index_key" not in instance:
        return ""
    key = instance["index_key"]
    if isinstance(key, str):
        return f"[{json.dumps(key, ensure_ascii=False)}]"
    return f"[{key}]"


#: The human-readable plan a plan-only deploy writes (``terraform show``).
PLAN_TEXT_FILE = "idp-cli-plan.txt"


def plan_summary(plan: Dict[str, Any]) -> Dict[str, int]:
    """Counts of ``plan``'s resource changes by kind: ``create``, ``update``,
    ``delete``, ``replace`` (a delete and a create of one address), ``import``
    and ``forget`` (a ``removed`` block's). A ``no-op`` or ``read`` is not
    counted unless it imports."""
    counts = {
        k: 0 for k in ("create", "update", "delete", "replace", "import", "forget")
    }
    for change in plan.get("resource_changes") or []:
        body = change.get("change") or {}
        actions = body.get("actions") or []
        if body.get("importing"):
            counts["import"] += 1
        if "delete" in actions and "create" in actions:
            counts["replace"] += 1
        elif actions == ["create"]:
            counts["create"] += 1
        elif actions == ["update"]:
            counts["update"] += 1
        elif actions == ["delete"]:
            counts["delete"] += 1
        elif actions == ["forget"]:
            counts["forget"] += 1
    return counts


#: What ``terraform state list`` (and OpenTofu's) prints when no state exists yet.
NO_STATE_MESSAGE = "No state file was found"


class TerraformRunner:
    """Runs ``terraform`` or ``tofu`` in a root configuration directory.

    Interactive commands stream their output to stderr (stdout is reserved for
    machine-readable payloads); ``show -json`` and ``state list`` are captured.
    """

    def __init__(self, binary: str, directory: Path):
        path = shutil.which(binary)
        if not path:
            raise IDPConfigurationError(
                f"'{binary}' was not found on PATH. Install Terraform "
                "(https://developer.hashicorp.com/terraform/install) or OpenTofu, "
                "or name the binary with --terraform-bin."
            )
        self.binary = path
        self.directory = Path(directory)

    def _env(self) -> Dict[str, str]:
        env = dict(os.environ)
        env.setdefault("TF_IN_AUTOMATION", "1")
        return env

    def run(self, *args: str) -> None:
        cmd = [self.binary, *args]
        logger.info("Running %s in %s", " ".join(cmd), self.directory)
        proc = subprocess.run(
            cmd, cwd=self.directory, env=self._env(), stdout=sys.stderr, check=False
        )
        if proc.returncode != 0:
            raise IDPStackError(
                f"`{Path(self.binary).name} {' '.join(args)}` failed with exit "
                f"code {proc.returncode}"
            )

    def capture(self, *args: str) -> str:
        cmd = [self.binary, *args]
        proc = subprocess.run(
            cmd,
            cwd=self.directory,
            env=self._env(),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise IDPStackError(
                f"`{Path(self.binary).name} {' '.join(args)}` failed: "
                f"{(proc.stderr or '').strip()}"
            )
        return proc.stdout or ""

    def check_version(self) -> None:
        """Refuse OpenTofu older than :data:`OPENTOFU_MIN_VERSION`.

        Run before ``init``: such a release cannot parse the module's
        ``removed`` blocks, and the module's ``required_version`` admits it
        because Terraform 1.7 is supported. Output that names neither tool is
        let through; ``init`` then applies ``required_version`` as before.
        """
        env = {**self._env(), "CHECKPOINT_DISABLE": "1"}
        try:
            proc = subprocess.run(
                [self.binary, "version"],
                cwd=self.directory,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as e:
            logger.debug("Could not run %s version: %s", self.binary, e)
            return
        m = _VERSION_LINE.search(proc.stdout or "")
        if not m:
            logger.debug("Unrecognised `%s version` output", self.binary)
            return
        tool, version = m.group(1), tuple(int(n) for n in m.group(2, 3, 4))
        if tool == "OpenTofu" and version < OPENTOFU_MIN_VERSION:
            found = ".".join(map(str, version))
            need = ".".join(map(str, OPENTOFU_MIN_VERSION))
            raise IDPConfigurationError(
                f"{self.binary} is OpenTofu {found}; the module needs OpenTofu "
                f"{need} or later (or Terraform 1.7 or later). A release that "
                "renames a custom resource forgets the old one with a `removed` "
                "block carrying `lifecycle { destroy = false }`, which OpenTofu "
                f"before {need} cannot parse. Nothing was run. Upgrade OpenTofu, "
                "or name another binary with --terraform-bin."
            )

    def init(self, upgrade: bool = False) -> None:
        self.check_version()
        # -upgrade only when asked (see needs_upgrade): a newer module can raise
        # a provider floor, which the existing lock file would refuse.
        self.run("init", "-input=false", *(["-upgrade"] if upgrade else []))

    def plan(self, plan_file: str) -> None:
        self.run("plan", "-input=false", f"-out={plan_file}")

    def plan_or_cycle(self, plan_file: str) -> bool:
        """``plan``, returning ``True`` instead of raising when Terraform refused it
        with ``Error: Cycle``. The plan streams its output as ``plan`` does; only a
        plan that failed is run again with its output captured, to tell a cycle
        apart from any other failure, so a plan that succeeds costs nothing more."""
        try:
            self.plan(plan_file)
            return False
        except IDPStackError:
            pass
        cmd = [self.binary, "plan", "-input=false", f"-out={plan_file}"]
        logger.info("Running %s in %s", " ".join(cmd), self.directory)
        proc = subprocess.run(
            cmd,
            cwd=self.directory,
            env=self._env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
        sys.stderr.write(proc.stdout or "")
        if proc.returncode == 0:
            return False
        output = strip_ansi(proc.stdout or "")
        if PLAN_CYCLE_MARKER in output:
            return True
        from idp_sdk._core import terraform_adopt as adopt

        if adopt.ADOPTION_TARGET_ABSENT_MARKER in output:
            # An awscc resource whose new address this deployment's settings
            # leave out (terraform_adopt.target_key_suffix): refused, never dropped.
            raise IDPStackError(
                adopt.absent_target_message(adopt.read_adoption_file(self.directory))
            )
        missing = adopt.missing_import_addresses(output)
        if missing:
            # Adopted objects deleted outside Terraform; plan_adopting decides.
            raise adopt.MissingImportObjects(
                missing,
                "the plan was refused because these imported objects no longer "
                "exist: " + ", ".join(missing),
            )
        raise IDPStackError(
            f"`{Path(self.binary).name} plan -input=false -out={plan_file}` failed "
            f"with exit code {proc.returncode}"
        )

    def show_plan(self, plan_file: str) -> Dict[str, Any]:
        return json.loads(self.capture("show", "-json", plan_file))

    def apply_plan(self, plan_file: str) -> None:
        # A saved plan applies without a prompt, and exactly as it was checked.
        self.run("apply", "-input=false", plan_file)

    def destroy(self) -> None:
        self.run("destroy", "-auto-approve", "-input=false")

    def state_list(self) -> List[str]:
        """The addresses in state; empty when there is no state yet.

        ``terraform state list`` exits 1 with "No state file was found!" in a
        directory that has been initialised but never applied or imported into,
        which is where a migration's ``adopt-user-pool`` phase first asks.
        """
        try:
            text = self.capture("state", "list")
        except IDPStackError as e:
            if NO_STATE_MESSAGE in str(e):
                return []
            raise
        return [line.strip() for line in text.splitlines() if line.strip()]

    def show_state(self) -> Dict[str, Any]:
        text = self.capture("show", "-json")
        return json.loads(text) if text.strip() else {}

    def state_rm(self, addresses: List[str]) -> None:
        if addresses:
            self.run("state", "rm", *addresses)

    def state_pull(self) -> Dict[str, Any]:
        """The state as ``terraform state pull`` prints it, or ``{}`` when there
        is none."""
        text = self.capture("state", "pull")
        return json.loads(text) if text.strip() else {}

    def state_push(self, path: Path) -> None:
        """``terraform state push`` of the state file ``path``. The state's
        lineage must be the deployment's, and its serial higher."""
        self.run("state", "push", str(path))


# ---------------------------------------------------------------------------
# Recorded dependencies that cross the boundary of what the module still declares
#
# Terraform records each resource's dependencies in the state, transitively, as
# the configuration had them when the resource was last written, and orders a
# plan's destroy and forget nodes by those records. An upgrade that replaces a
# resource create-before-destroy (every function, in the release whose functions
# are images) while it deletes or forgets a resource that the replaced one, and
# some resource the plan updates, both recorded as a dependency is refused at plan
# with ``Error: Cycle``: the update waits for the delete, the delete for the
# deposed object's destroy, and that destroy for the update. Measured on an
# upgrade of a 0.6.17 deployment (whose role sleeps the 0.6.18 module renamed,
# and whose image-build log group this module no longer has) and of a 0.6.18 one,
# both with Terraform 1.17.1, and reproduced in three ``terraform_data`` resources
# with every pinned Terraform and OpenTofu binary
# (scripts/tests/test_terraform_stale_dependency_cycle.py).
#
# When an update's plan is refused for a cycle, two kinds of record are removed,
# and the plan is made again:
#
# - a resource the module still declares loses its records of resources it no
#   longer declares. Its order against what it still depends on comes from the
#   configuration, which no longer names the removed ones. This gives up the
#   kept resource's order against the removed ones: an old object the plan
#   replaces is no longer destroyed before them, and an in-place update no longer
#   waits for their delete. That is why the rewrite runs only for a plan Terraform
#   has already refused.
# - a removed resource whose removal does nothing (a ``time_sleep`` or a
#   ``terraform_data``, or one the module forgets with a ``removed`` block) loses
#   its records of resources the module still declares. Nothing in AWS waits on
#   its destroy or forget, so that order protects nothing.
#
# Every other removed resource keeps its records, so its delete still comes before
# the destroy of a kept resource it depended on (a policy before its replaced role,
# a permission before its replaced function), and the removed resources keep their
# order among themselves. On the 0.6.17 deployment's live state the first kind
# alone left cycles through forgotten custom resources and renamed sleeps; with
# both, none was left.
#
# A state written by 0.6.15 or 0.6.16 still cycles after that rewrite: its
# records tie resources the module keeps to each other in layouts later releases
# changed (inline policy names in 0.6.16, nested-stack moves in 0.6.17,
# index-keyed policy attachments and the IAM wait resources in 0.6.18), and the
# loop closes through the create-before-destroy replacements of the functions,
# the wait resources and the nested modules. When the plan reports a cycle after
# the first rewrite, a second one (``clear_declared``) removes every recorded
# dependency of each resource the module still declares or a ``moved`` block
# names, and plans again. Those resources are then ordered by the configuration
# alone, which is what a deployment created from this module has; only the
# destroys of replaced old objects lose the order their old records gave them.
# Removed resources keep their records, so their deletes still come before the
# destroy of what they depended on. It runs only for a plan Terraform has refused
# twice, and the state is put back if the deploy stops before its apply.
# ---------------------------------------------------------------------------

_DECLARED_BLOCK = re.compile(r'^(resource|data) "([^"]+)" "([^"]+)"', re.MULTILINE)
_MODULE_CALL = re.compile(r'^module "([^"]+)" \{(.*?)^\}', re.MULTILINE | re.DOTALL)
_MODULE_SOURCE = re.compile(r'^\s*source\s*=\s*"([^"]+)"', re.MULTILINE)
_REMOVED_BLOCK = re.compile(
    r"^removed \{\s*\n\s*from\s*=\s*([A-Za-z0-9_.\-]+)", re.MULTILINE
)
_MOVED_BLOCK = re.compile(
    r"^moved \{\s*\n\s*from\s*=\s*([A-Za-z0-9_.\-]+(?:\[[^\]\n]*\])?)",
    re.MULTILINE,
)
#: The resource types whose destroy changes nothing outside the state.
INERT_REMOVAL_TYPES = frozenset(("time_sleep", "terraform_data"))
#: What Terraform and OpenTofu print when a plan's graph has a cycle.
PLAN_CYCLE_MARKER = "Error: Cycle"
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(text: str) -> str:
    """``text`` without terminal colour codes."""
    return _ANSI.sub("", text)


def installed_modules(directory: Path) -> Dict[str, Path]:
    """``{key: directory}`` for every module ``terraform init`` installed for the
    root configuration in ``directory``, from ``.terraform/modules/modules.json``,
    keyed as Terraform keys them (``idp``, ``idp.workflowsstack``); empty when
    there is no such record."""
    path = Path(directory) / ".terraform" / "modules" / "modules.json"
    try:
        modules = json.loads(path.read_text()).get("Modules") or []
    except (OSError, ValueError, AttributeError):
        return {}
    found: Dict[str, Path] = {}
    for mod in modules:
        if isinstance(mod, dict) and mod.get("Key") and mod.get("Dir"):
            found[str(mod["Key"])] = Path(directory) / str(mod["Dir"])
    return found


def configuration_addresses(directory: Path) -> Optional[Tuple[set, set]]:
    """``(declared, forgotten)`` for the root configuration in ``directory``:
    every resource and data source it declares, and every address a ``removed``
    block forgets, as addresses without instance keys
    (``module.idp.module.workflowsstack.aws_lambda_function.x``), following each
    module call whose source is a local path, and each other one into the
    directory ``terraform init`` installed it in (:func:`installed_modules`).
    ``None`` when a module call is neither: what that module declares is then
    unknown, and the rewrite must not guess."""
    found = configuration_blocks(directory)
    return (found[0], found[1]) if found is not None else None


def configuration_blocks(directory: Path) -> Optional[Tuple[set, set, set]]:
    """:func:`configuration_addresses` plus a third set: every address a
    ``moved`` block moves a resource from, without instance keys. ``None`` in
    the same case."""
    declared: set = set()
    forgotten: set = set()
    moved: set = set()
    installed = installed_modules(directory)

    def walk(folder: Path, prefix: str, depth: int, key: str = "") -> bool:
        if depth > 16:
            return False
        for tf_file in sorted(folder.glob("*.tf")):
            text = tf_file.read_text(errors="replace")
            for kind, rtype, name in _DECLARED_BLOCK.findall(text):
                declared.add(
                    f"{prefix}{'data.' if kind == 'data' else ''}{rtype}.{name}"
                )
            for address in _REMOVED_BLOCK.findall(text):
                forgotten.add(prefix + strip_instance_keys(address))
            for address in _MOVED_BLOCK.findall(text):
                moved.add(prefix + strip_instance_keys(address))
            for name, body in _MODULE_CALL.findall(text):
                source = _MODULE_SOURCE.search(body)
                child_key = f"{key}.{name}" if key else name
                if source and source.group(1).startswith(("./", "../")):
                    child = (folder / source.group(1)).resolve()
                elif child_key in installed:
                    child = installed[child_key].resolve()
                else:
                    return False
                if not child.is_dir() or not walk(
                    child, f"{prefix}module.{name}.", depth + 1, child_key
                ):
                    return False
        return True

    return (declared, forgotten, moved) if walk(Path(directory), "", 0) else None


def declared_resource_addresses(directory: Path) -> Optional[set]:
    """The ``declared`` half of :func:`configuration_addresses`."""
    found = configuration_addresses(directory)
    return found[0] if found is not None else None


def _state_resource_address(resource: Dict[str, Any]) -> str:
    module = resource.get("module") or ""
    data = "data." if resource.get("mode") == "data" else ""
    return f"{module + '.' if module else ''}{data}{resource.get('type')}.{resource.get('name')}"


def strip_boundary_dependencies(
    state: Dict[str, Any],
    declared: set,
    forgotten: Iterable[str] = (),
    *,
    moved: Iterable[str] = (),
    clear_declared: bool = False,
) -> int:
    """Rewrite ``state`` in place as the section comment above describes. Returns
    how many recorded dependencies were removed.

    With ``clear_declared`` (the second rewrite), a resource the configuration
    declares, or one at an address a ``moved`` block moves it from (``moved``),
    loses every recorded dependency rather than only those on resources it no
    longer declares; removed resources are treated as in the first rewrite."""
    forgotten = set(forgotten)
    kept = set(declared) | set(moved) if clear_declared else set(declared)
    removed = 0
    for resource in state.get("resources") or []:
        address = strip_instance_keys(_state_resource_address(resource))
        if address in kept:
            keep_kind = True
        elif resource.get("type") in INERT_REMOVAL_TYPES or address in forgotten:
            keep_kind = False
        else:
            continue
        for instance in resource.get("instances") or []:
            deps = instance.get("dependencies") or []
            if clear_declared and keep_kind:
                keep: List[Any] = []
            else:
                keep = [
                    d for d in deps if (strip_instance_keys(d) in declared) == keep_kind
                ]
            if len(keep) != len(deps):
                removed += len(deps) - len(keep)
                instance["dependencies"] = keep
    return removed


def rewrite_boundary_dependencies(
    runner: "TerraformRunner", directory: Path, *, clear_declared: bool = False
) -> int:
    """Pull the state, strip the records :func:`strip_boundary_dependencies`
    removes, and push it back when anything changed. Returns how many were
    removed; 0, with nothing pushed, when there is no state, nothing to remove, or
    the configuration names a module this cannot read (which is logged).
    ``clear_declared`` is the second rewrite (see the section comment)."""
    found = configuration_blocks(directory)
    if found is None:
        logger.info(
            "Not rewriting the recorded dependencies: the configuration in %s calls "
            "a module that is neither a local path nor installed by `terraform "
            "init`, so what it declares is unknown. If the plan reports a cycle, "
            "see docs/terraform.md.",
            directory,
        )
        return 0
    declared, forgotten, moved = found
    if not declared:
        return 0
    state = runner.state_pull()
    if not state.get("resources"):
        return 0
    removed = strip_boundary_dependencies(
        state, declared, forgotten, moved=moved, clear_declared=clear_declared
    )
    if not removed:
        return 0
    state["serial"] = int(state.get("serial") or 0) + 1
    _push_private_state(runner, state)
    if clear_declared:
        logger.warning(
            "Removed %d recorded dependencies of resources the module still "
            "declares, so they are ordered by the configuration alone (the second "
            "rewrite for a state written before 0.6.17)",
            removed,
        )
    else:
        logger.info(
            "Removed %d recorded dependencies between resources the module still "
            "declares and resources it no longer declares, so the plan orders those "
            "deletes without a cycle",
            removed,
        )
    return removed


def _push_private_state(runner: "TerraformRunner", state: Dict[str, Any]) -> None:
    """``terraform state push`` of ``state``, written to a private temporary
    directory outside the deployment directory: the copy holds every value in the
    state."""
    with tempfile.TemporaryDirectory(prefix="idp-cli-state-") as private:
        path = Path(private) / "pushed.tfstate"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(state, f)
        runner.state_push(path)


class StateBeforePlan:
    """The state and the adoption's root files as they were before a deploy changed
    them, put back when the deploy stops before its apply starts.

    The awscc adoption (:func:`prepare_adoption`) takes the old addresses out of
    state before the plan, so that the plan can import them at their new ones, and
    a plan refused for a cycle has its recorded dependencies rewritten and pushed
    (:func:`rewrite_boundary_dependencies`). When the plan then fails, or a guard
    refuses it, nothing was applied, but those state changes were. A delete in
    between then knew nothing of the adopted resources and left them standing: a
    leaked Cognito domain stopped its user pool's deletion. :meth:`restore` makes
    the deploy's state changes all-or-nothing with the apply: it pushes the state
    captured before them back, at a serial above the current one, and puts the
    adoption file and the leftover-provider file back as they were.

    Only a failure before the apply starts is undone. Once ``apply`` runs, the
    state is whatever Terraform wrote, and replacing it would lose the record of
    resources the apply created.
    """

    def __init__(
        self, state: Optional[Dict[str, Any]], files: Dict[str, Optional[str]]
    ):
        self.state = state
        self.files = files
        #: (lineage, serial) of the state as this deploy expects to find it: the
        #: captured one, then whatever each of this deploy's writes left.
        self.expected: Optional[Tuple[Any, int]] = _lineage_serial(state)
        #: Whether this deploy wrote the state (:meth:`track`).
        self.wrote = False
        #: Why the state is no longer only this deploy's to put back, or "".
        self.foreign = ""

    def track(self, runner: "TerraformRunner") -> None:
        """Record every state write this deploy makes through ``runner``
        (``state rm``, ``state push``), so :meth:`restore` puts back only what
        this deploy changed, and refuses once anything else has written the
        state: before each write the state must still be the one this deploy
        expects, and after it the expectation moves to what the write left."""

        def pulled() -> Optional[Tuple[Any, int]]:
            try:
                return _lineage_serial(runner.state_pull())
            except Exception as e:  # noqa: BLE001 - recorded, never raised here
                self.foreign = self.foreign or f"the state could not be read ({e})"
                return None

        def recorded(write):
            def call(*args, **kwargs):
                before = pulled()
                if before is not None and before != self.expected:
                    self.foreign = self.foreign or (
                        "the state was written by something other than this "
                        f"deploy (serial {_serial_of(self.expected)}, then "
                        f"{before[1]})"
                    )
                try:
                    return write(*args, **kwargs)
                finally:
                    self.wrote = True
                    after = pulled()
                    if after is not None:
                        self.expected = after

            return call

        runner.state_rm = recorded(runner.state_rm)  # type: ignore[method-assign]
        runner.state_push = recorded(runner.state_push)  # type: ignore[method-assign]

    @classmethod
    def capture(cls, runner: "TerraformRunner", directory: Path) -> "StateBeforePlan":
        from idp_sdk._core import terraform_adopt as adopt

        try:
            state = adopt.raw_state(runner.capture("state", "pull"))
        except IDPStackError as e:
            if NO_STATE_MESSAGE not in str(e):
                raise
            state = None
        files: Dict[str, Optional[str]] = {}
        for name in (adopt.ADOPTION_FILE, adopt.LEFTOVER_PROVIDER_FILE):
            path = Path(directory) / name
            files[name] = path.read_text() if path.is_file() else None
        return cls(state, files)

    def restore(
        self,
        runner: "TerraformRunner",
        directory: Path,
        awscc_provider: Optional[str] = None,
    ) -> bool:
        """Put the captured state back, then the files. Returns whether the state
        was pushed; False when it had not changed, or there was none.

        The state goes first: if its push fails, this raises with the adoption
        file still naming every import, which is what the next deploy retries
        from (the old addresses are then still out of state).

        Only a state this deploy changed is put back, and only while it is still
        the state this deploy's last write left: the restore raises the serial to
        get past Terraform's guard against a stale push, so pushing over someone
        else's later apply (another operator sharing the backend) would drop what
        that apply created from state. Then it refuses instead, leaving the state
        and the adoption file as they are.

        ``awscc_provider`` is the ``awscc`` provider block for a module that has
        none (``usesAwscc`` false). This deploy has already written such a
        module's ``main.tf``, so a restored state's ``awscc`` resources would have
        no provider to destroy them through; the block is written into the
        leftover-provider file, as :func:`prepare_adoption` writes it for awscc
        resources a module no longer has, so a delete or the next plan reaches
        them."""
        from idp_sdk._core import terraform_adopt as adopt

        pushed = False
        if self.wrote and self.state and self.state.get("resources"):
            current = runner.state_pull()
            now = _lineage_serial(current)
            if not self.foreign and now != self.expected:
                self.foreign = (
                    "the state was written by something other than this deploy "
                    f"after its last change (serial {_serial_of(self.expected)}, "
                    f"now {_serial_of(now)})"
                )
            if self.foreign:
                raise IDPStackError(f"{self.foreign}, so it was not put back")
            if _without_serial(current) != _without_serial(self.state):
                restored = json.loads(json.dumps(self.state))
                restored["serial"] = (
                    max(
                        int(current.get("serial") or 0),
                        int(self.state.get("serial") or 0),
                    )
                    + 1
                )
                _push_private_state(runner, restored)
                pushed = True
        for name, text in self.files.items():
            path = Path(directory) / name
            if text is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(text)
        if awscc_provider and adopt.leftover_awscc_addresses(self.state, []):
            adopt.write_leftover_provider(directory, awscc_provider)
        if pushed:
            logger.warning(
                "Nothing was applied, so the state is put back as it was before "
                "this deploy: every resource it took out of state for the adoption "
                "is in state again, and a delete destroys it. The next deploy "
                "adopts them again."
            )
        return pushed


def _lineage_serial(state: Optional[Dict[str, Any]]) -> Optional[Tuple[Any, int]]:
    if not state:
        return None
    return state.get("lineage"), int(state.get("serial") or 0)


def _serial_of(found: Optional[Tuple[Any, int]]) -> str:
    return "none" if found is None else str(found[1])


def _without_serial(state: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in (state or {}).items() if k != "serial"}


def read_installed_manifest(directory: Path) -> Dict[str, Any]:
    """The manifest of the module installed in ``directory`` before a deploy,
    or ``{}`` when none can be read.

    ``.terraform/modules`` answers first. A directory kept without ``.terraform/``
    (it is regenerable) still holds ``.idp-module/`` when ``main.tf`` names it,
    and that is the module the deployment was applied with, so it answers next.
    Call it after :func:`recover_module_dir` and before staging the new module.
    """
    try:
        return read_manifest_from_dir(directory)
    except IDPConfigurationError:
        pass
    main_tf = Path(directory) / "main.tf"
    local = Path(directory) / LOCAL_MODULE_DIR / MANIFEST_NAME
    try:
        if f'"{LOCAL_MODULE_SOURCE}"' in main_tf.read_text() and local.is_file():
            return json.loads(local.read_text())
    except (OSError, ValueError):
        pass
    return {}


def read_manifest_from_dir(directory: Path) -> Dict[str, Any]:
    """The manifest of the module ``init`` installed in ``directory``."""
    modules_json = directory / ".terraform" / "modules" / "modules.json"
    if modules_json.is_file():
        for mod in json.loads(modules_json.read_text()).get("Modules", []):
            if mod.get("Key") == "idp":
                path = directory / mod["Dir"] / MANIFEST_NAME
                if path.is_file():
                    return json.loads(path.read_text())
    raise IDPConfigurationError(
        f"cannot find the idp module's {MANIFEST_NAME} under {directory}/.terraform; "
        "is this a directory `idp-cli deploy --terraform` wrote and initialised?"
    )
