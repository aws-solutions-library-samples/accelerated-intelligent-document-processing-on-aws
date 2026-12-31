# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Find and delete the reporting objects that hold given documents' rows.

The reporting writer (``SaveReportingData``) stores each document's rows in
Parquet objects whose file names start with the document's id, encoded by
:func:`~idp_common.reporting.object_names.encode_name_component`, across every
table folder and ``date=`` partition. Deleting a document's tracking record does
not touch them, so the rows of a deleted Test Studio run stay in the reporting
database. This module removes exactly those objects.

**Which objects are a document's.** A file name the writer builds is the encoded
document id followed by ``_`` or by ``.parquet``. The encoding never produces
``_`` and is injective, so among the names the writer builds, the part of a file
name before its first ``_`` (or before ``.parquet``) names one document and no
other, and never a document whose id merely starts with the same characters,
such as another run's. The ``~h`` form a very long id takes is the same rule.

A name match alone is not proof, though, because a bucket can also hold names
an earlier release wrote: the object ``inbox_invoice.pdf_....parquet`` of the
document ``inbox/invoice.pdf`` has the same first part as an object of a
document named ``inbox``. So every object a name selects is deleted only once
its owner is confirmed: by the owner metadata the writer stamps on everything it
writes (one ``HeadObject``), or, for an object written before that, by its rows.

Earlier releases wrote the document id with ``/`` and ``\\`` replaced by ``_``
(:func:`~idp_common.reporting.object_names.legacy_document_name`), which is
ambiguous: ``a/b_c`` and ``a_b/c`` share a name. An object whose name matches a
document's earlier name is therefore deleted only after its rows are read and
every ``document_id`` in them is one of the documents being deleted. Reading
needs pyarrow; without it, or when the object cannot be read, the object is left
and counted in :attr:`CleanupResult.unverified`.

**Where it looks.** Every table folder of the bucket, found by listing, so a
table added later is covered without a change here. ``date=`` partitions are
listed only inside the window the caller gives, since a document's rows are
dated by when it was processed. The query-result folders hold Athena output, not
rows, and are not listed.

**Every version goes.** The reporting bucket is versioned, so a delete without
a version id only writes a delete marker and leaves the rows recoverable as a
noncurrent version until the bucket's lifecycle rule expires it. Each deleted
key under one of :data:`REPORTING_ROW_FOLDERS` therefore has every version and
delete marker listed (``ListObjectVersions`` scoped to that key) and deleted by
version id (:func:`delete_every_version`). Those folders are a fixed list,
unlike the table folders above, because the IAM grants that allow a versioned
delete have to name them.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import io
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

from botocore.exceptions import ClientError

from idp_common.reporting.object_names import (
    OWNER_METADATA_KEY,
    encode_name_component,
    legacy_document_name,
)

logger = logging.getLogger(__name__)

#: The shape of a Test Studio run id: ``<test set name>-YYYYMMDD-HHMMSS``, the
#: form the test runner gives every run. A run's documents are stored under
#: ``<run id>/``. ``idp_common.agents.analytics.query_scope`` uses the same
#: pattern, imported from here.
TEST_RUN_ID_FOLDER_PATTERN = "^.+-[0-9]{8}-[0-9]{6}$"

#: Top-level folders of the reporting bucket that hold Athena query output
#: rather than reporting rows.
QUERY_RESULT_FOLDERS = frozenset({"athena-results", "athena_query_results"})

PARQUET_SUFFIX = ".parquet"

#: The top-level folders of the reporting bucket that hold rows the writer
#: stores per document. Deleting a key under one of them deletes every version
#: of it, and the stack grants ``s3:ListBucketVersions`` and
#: ``s3:DeleteObjectVersion`` on these folders only (the Delete Tests resolver
#: in ``nested/api-resolvers/template.yaml``; ``scripts/tests`` checks the two
#: lists agree). The reporting writer holds them on the folders of its earlier
#: names, and the metering hour migration on the old ``metering/date=X/`` layout
#: only, both in ``template.yaml``. A key elsewhere is deleted without its
#: versions.
REPORTING_ROW_FOLDERS = (
    "document_reviews/",
    "document_sections/",
    "evaluation_metrics/",
    "metering/",
    "rule_validation_details/",
    "rule_validation_summary/",
)


_DATE_FOLDER = re.compile(r"^date=(\d{4}-\d{2}-\d{2})$")
_ESCAPE = re.compile(r"~([0-9A-F]{2})")
_DELETE_BATCH = 1000

#: Concurrent S3 requests. Pass a client with adaptive retries
#: (:func:`reporting_s3_client`): a listing of a large bucket otherwise meets
#: S3's request-rate limit.
DEFAULT_WORKERS = 8


def reporting_s3_client(
    region: Optional[str] = None, *, workers: int = DEFAULT_WORKERS
) -> Any:
    """An S3 client with the adaptive retry mode this module's listings need.

    ``workers`` is the number of threads that will share it; the connection
    pool holds two per worker, so none waits for a connection.
    """
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        region_name=region,
        config=Config(
            retries={"max_attempts": 10, "mode": "adaptive"},
            max_pool_connections=max(1, workers) * 2,
        ),
    )


@dataclass
class CleanupResult:
    """What a cleanup found and did.

    ``deleted`` and ``unverified`` are object keys. ``unverified`` holds objects
    whose name matches a document's earlier name but whose rows could not be
    read to confirm it, which are left in place.
    """

    deleted: List[str] = field(default_factory=list)
    unverified: List[str] = field(default_factory=list)
    listed: int = 0
    #: True when pyarrow is not installed, so no object's rows could be read and
    #: every object that needed reading is in ``unverified``.
    reader_missing: bool = False
    #: For the sweep: the run ids whose objects were chosen, each a folder with
    #: the run-id shape and no run record.
    runs: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "deletedCount": len(self.deleted),
            "unverifiedCount": len(self.unverified),
            "listedCount": self.listed,
            "deleted": list(self.deleted),
            "unverified": list(self.unverified),
            "readerMissing": self.reader_missing,
            "runs": list(self.runs),
        }


def parquet_reader_available() -> bool:
    """Whether pyarrow, which reading an object's rows needs, is installed."""
    try:
        import pyarrow.parquet  # noqa: F401
    except ImportError:
        return False
    return True


def file_name_document_part(key: str) -> Optional[str]:
    """The part of a reporting object's file name that names its document.

    ``None`` for an object that is not Parquet. For a name the writer builds,
    this is the encoded document id; for an earlier release's name it is only
    the text before the first ``_``, which is not enough to identify a document.
    """
    name = key.rsplit("/", 1)[-1]
    if not name.endswith(PARQUET_SUFFIX):
        return None
    stem = name[: -len(PARQUET_SUFFIX)]
    return stem.split("_", 1)[0]


def decode_name_component(encoded: str) -> Optional[str]:
    """The value :func:`encode_name_component` encoded, or ``None``.

    ``None`` for the ``~h`` digest form, which cannot be reversed, and for text
    the encoder could not have produced.
    """
    if encoded.startswith("~h") or not encoded:
        return None
    out = bytearray()
    index = 0
    while index < len(encoded):
        char = encoded[index]
        if char == "~":
            match = _ESCAPE.match(encoded, index)
            if not match:
                return None
            out.append(int(match.group(1), 16))
            index = match.end()
        else:
            out.extend(char.encode("ascii", "strict") if char.isascii() else b"\xff")
            index += 1
    try:
        value = bytes(out).decode("utf-8")
    except UnicodeDecodeError:
        return None
    return value if encode_name_component(value) == encoded else None


def _legacy_owner_candidate(key: str, legacy_names: Set[str]) -> bool:
    name = key.rsplit("/", 1)[-1]
    if not name.endswith(PARQUET_SUFFIX):
        return False
    stem = name[: -len(PARQUET_SUFFIX)]
    return any(
        stem == legacy or stem.startswith(legacy + "_") for legacy in legacy_names
    )


def _digest(document_id: str) -> str:
    return hashlib.sha256(document_id.encode("utf-8")).hexdigest()


def stored_document_ids(s3_client: Any, bucket: str, key: str) -> Optional[Set[str]]:
    """The distinct ``document_id`` values in a Parquet object, or ``None``.

    ``None`` when the object cannot be read or parsed, or pyarrow is not
    installed: the caller then cannot show whose rows it holds.
    """
    try:
        import pyarrow.parquet as pq
    except ImportError:  # pragma: no cover - depends on the installation
        logger.warning("pyarrow is not installed, so %s cannot be checked", key)
        return None
    try:
        body = s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()
        values = (
            pq.read_table(io.BytesIO(body), columns=["document_id"])
            .column("document_id")
            .to_pylist()
        )
    except Exception as error:  # noqa: BLE001 - any failure means "unknown"
        logger.warning("Could not read the document ids in %s: %s", key, error)
        return None
    ids = {value for value in values if isinstance(value, str) and value}
    return ids or None


def _owner_digest(s3_client: Any, bucket: str, key: str) -> Optional[str]:
    try:
        head = s3_client.head_object(Bucket=bucket, Key=key)
    except Exception as error:  # noqa: BLE001 - any failure means "unknown"
        logger.warning("Could not read the metadata of %s: %s", key, error)
        return None
    metadata = head.get("Metadata") if isinstance(head, dict) else None
    value = (metadata or {}).get(OWNER_METADATA_KEY)
    return value if isinstance(value, str) and value else None


def _holds_only(
    s3_client: Any, bucket: str, key: str, document_ids: Set[str]
) -> Optional[bool]:
    """Whether every row in ``key`` belongs to one of ``document_ids``; ``None``
    when that cannot be determined."""
    digest = _owner_digest(s3_client, bucket, key)
    if digest is not None:
        return digest in {_digest(document_id) for document_id in document_ids}
    stored = stored_document_ids(s3_client, bucket, key)
    if stored is None:
        return None
    return stored <= document_ids


def _in_window(day: str, since: Optional[_dt.date], until: Optional[_dt.date]) -> bool:
    try:
        value = _dt.date.fromisoformat(day)
    except ValueError:
        return True
    if since is not None and value < since:
        return False
    if until is not None and value > until:
        return False
    return True


def list_reporting_objects(
    s3_client: Any,
    bucket: str,
    *,
    since: Optional[_dt.date] = None,
    until: Optional[_dt.date] = None,
    workers: int = DEFAULT_WORKERS,
) -> List[str]:
    """Every Parquet object key in the reporting bucket, within the date window.

    Folders are listed level by level with a ``/`` delimiter, so a ``date=``
    partition outside ``[since, until]`` is never listed, and the levels are
    listed concurrently.
    """

    def list_level(prefix: str):
        folders: List[str] = []
        keys: List[str] = []
        paginator = s3_client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix, Delimiter="/"):
            for common in page.get("CommonPrefixes") or []:
                folders.append(common["Prefix"])
            for item in page.get("Contents") or []:
                if item["Key"].endswith(PARQUET_SUFFIX):
                    keys.append(item["Key"])
        return folders, keys

    def wanted(folder: str, depth: int) -> bool:
        leaf = folder.rstrip("/").rsplit("/", 1)[-1]
        if depth == 0 and leaf in QUERY_RESULT_FOLDERS:
            return False
        match = _DATE_FOLDER.match(leaf)
        return not match or _in_window(match.group(1), since, until)

    found: List[str] = []
    level = [""]
    depth = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        while level:
            next_level: List[str] = []
            for folders, keys in pool.map(list_level, level):
                found.extend(keys)
                next_level.extend(f for f in folders if wanted(f, depth))
            level = next_level
            depth += 1
    return found


def _versions_of(s3_client: Any, bucket: str, key: str) -> List[Dict[str, str]]:
    """Every version and delete marker of exactly ``key``.

    The listing's ``Prefix`` is the key itself, so it also returns longer keys
    that start with it; only the key's own entries are kept.
    """
    entries: List[Dict[str, str]] = []
    paginator = s3_client.get_paginator("list_object_versions")
    for page in paginator.paginate(Bucket=bucket, Prefix=key):
        for entry in (page.get("Versions") or []) + (page.get("DeleteMarkers") or []):
            if entry.get("Key") == key and entry.get("VersionId"):
                entries.append({"Key": key, "VersionId": entry["VersionId"]})
    return entries


def keys_deleted_with_versions_left(
    s3_client: Any,
    bucket: str,
    prefix: str,
    *,
    delimiter: Optional[str] = None,
    stop: Optional[Callable[[], bool]] = None,
) -> List[str]:
    """Keys under ``prefix`` whose latest entry is a delete marker.

    Such a key was deleted without a version id, so its earlier versions are
    still recoverable. ``delimiter`` leaves out every key that contains it after
    the prefix, as ``ListObjectVersions`` does. ``stop`` is asked after each
    page that has another after it; when it answers true, no further page is
    requested and the keys found so far are returned. Returned in key order.
    A key whose earlier versions a lifecycle rule has already expired still has
    its delete marker and is returned too; deleting it removes only the marker.
    """
    found: Set[str] = set()
    paginator = s3_client.get_paginator("list_object_versions")
    kwargs: Dict[str, str] = {"Bucket": bucket, "Prefix": prefix}
    if delimiter:
        kwargs["Delimiter"] = delimiter
    for page in paginator.paginate(**kwargs):
        for marker in page.get("DeleteMarkers") or []:
            if marker.get("IsLatest") and marker.get("Key"):
                found.add(marker["Key"])
        if page.get("IsTruncated") and stop is not None and stop():
            break
    return sorted(found)


def _per_key_error(error: Dict[str, Any]) -> ClientError:
    """A ``ClientError`` carrying one ``DeleteObjects`` per-key error's code."""
    return ClientError(
        {
            "Error": {
                "Code": str(error.get("Code") or "Unknown"),
                "Message": str(error.get("Message") or ""),
                "Key": str(error.get("Key") or ""),
            }
        },
        "DeleteObjects",
    )


def delete_every_version(
    s3_client: Any,
    bucket: str,
    keys: Iterable[str],
    *,
    workers: int = DEFAULT_WORKERS,
    stop: Optional[Callable[[], bool]] = None,
) -> List[str]:
    """Delete ``keys`` with every version and delete marker they have.

    A key under :data:`REPORTING_ROW_FOLDERS` has its versions listed first and
    then deleted by version id, so no copy of its rows stays recoverable. A key
    elsewhere is deleted without a version id, which on a versioned bucket only
    hides it, and is logged. Every refusal is collected before this raises, so
    one refused key does not leave the rest undeleted; deleting again is safe.

    ``stop`` is asked before each key's versions are listed; once it answers
    true, no further key is listed, and the keys not listed are neither deleted
    nor returned. Returns the keys deleted, in their given order: all of
    ``keys`` unless ``stop`` ended the listing early.
    """
    keys = list(dict.fromkeys(keys))
    stopped = False

    def versions_unless_stopped(key: str) -> Optional[List[Dict[str, str]]]:
        nonlocal stopped
        if stopped or (stop is not None and stop()):
            stopped = True
            return None
        return _versions_of(s3_client, bucket, key)

    versioned = [key for key in keys if key.startswith(REPORTING_ROW_FOLDERS)]
    unversioned = [key for key in keys if not key.startswith(REPORTING_ROW_FOLDERS)]
    if unversioned:
        logger.warning(
            "%d reporting objects are outside the folders whose versions are "
            "deleted, so their earlier versions stay until the lifecycle rule "
            "expires them (first: %s)",
            len(unversioned),
            unversioned[0],
        )
    # List everything before deleting anything: a listing page's marker must
    # not name a version this module has already deleted.
    pool_size = max(1, min(workers, len(versioned)))
    if pool_size == 1:
        listings = [versions_unless_stopped(key) for key in versioned]
    else:
        with ThreadPoolExecutor(max_workers=pool_size) as pool:
            listings = list(pool.map(versions_unless_stopped, versioned))
    listed = {key for key, found in zip(versioned, listings) if found is not None}
    targets: List[Dict[str, str]] = [
        entry for found in listings if found is not None for entry in found
    ]
    if not stopped:
        targets += [{"Key": key} for key in unversioned]
    errors: List[Dict[str, Any]] = []
    for start in range(0, len(targets), _DELETE_BATCH):
        batch = targets[start : start + _DELETE_BATCH]
        response = s3_client.delete_objects(
            Bucket=bucket, Delete={"Objects": batch, "Quiet": True}
        )
        errors.extend(response.get("Errors") or [])
    if errors:
        failed = {error.get("Key") for error in errors}
        logger.error(
            "Could not delete %d reporting objects: %s",
            len(failed),
            errors[0].get("Code"),
        )
        # A per-key refusal arrives in a 200 answer, so no ClientError carries its
        # code. The exception is raised from one built from it, a transient code
        # (``SlowDown``) first, so a caller's retry can tell a throttle it should
        # ride out from a refusal it should not.
        from idp_common.utils.transient_errors import is_transient_error

        causes = [_per_key_error(error) for error in errors]
        cause = next((c for c in causes if is_transient_error(c)), causes[0])
        raise RuntimeError(
            f"{len(failed)} reporting objects could not be deleted"
        ) from cause
    if stopped:
        return [key for key in keys if key in listed]
    return keys


def delete_document_objects(
    s3_client: Any,
    bucket: str,
    document_ids: Iterable[str],
    *,
    since: Optional[_dt.date] = None,
    until: Optional[_dt.date] = None,
    dry_run: bool = False,
    workers: int = DEFAULT_WORKERS,
) -> CleanupResult:
    """Delete the reporting objects holding the rows of ``document_ids``.

    Only objects whose name the writer gives one of these documents, now or in
    an earlier release, are considered, and each is deleted only once its owner
    metadata or its rows confirm it holds these documents' rows only (see the
    module docstring).
    ``since`` and ``until`` bound the ``date=`` partitions listed. With
    ``dry_run`` nothing is deleted and :attr:`CleanupResult.deleted` lists what
    would be. A failed delete raises; deleting again is safe.
    """
    ids = {str(document_id) for document_id in document_ids if document_id}
    result = CleanupResult()
    if not ids:
        return result
    current = {encode_name_component(document_id) for document_id in ids}
    legacy = {legacy_document_name(document_id) for document_id in ids}
    legacy -= current  # a name both forms share is matched exactly, as current

    keys = list_reporting_objects(
        s3_client, bucket, since=since, until=until, workers=workers
    )
    result.listed = len(keys)
    # Every name match is confirmed, current names included: see the module
    # docstring for the earlier name that shares a current name's first part.
    chosen: List[str] = []
    to_check = [
        key
        for key in keys
        if file_name_document_part(key) in current
        or _legacy_owner_candidate(key, legacy)
    ]
    result.reader_missing = bool(to_check) and not parquet_reader_available()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        verdicts = list(
            pool.map(lambda key: _holds_only(s3_client, bucket, key, ids), to_check)
        )
    for key, verdict in zip(to_check, verdicts):
        if verdict is True:
            chosen.append(key)
        elif verdict is None:
            result.unverified.append(key)
    if dry_run:
        result.deleted = chosen
        return result
    result.deleted = (
        delete_every_version(s3_client, bucket, chosen, workers=workers)
        if chosen
        else []
    )
    logger.info(
        "Deleted %d reporting objects of %d documents (%d left unverified)",
        len(result.deleted),
        len(ids),
        len(result.unverified),
    )
    return result


def run_id_of_document(document_id: Optional[str]) -> Optional[str]:
    """The first folder of ``document_id`` when it has the run-id shape."""
    first, separator, rest = (document_id or "").partition("/")
    if not separator or not rest or not re.match(TEST_RUN_ID_FOLDER_PATTERN, first):
        return None
    return first


def legacy_name_run_ids(key: str) -> List[str]:
    """The run ids an earlier release's file name could begin with.

    That name wrote the document id's ``/`` as ``_``, so a run's document
    ``<run>/<file>`` begins ``<run>_``. Every prefix of the file name that ends
    before a ``_`` and has the run-id shape is a candidate; which one, if any, is
    the document's folder only its rows can say.
    """
    name = key.rsplit("/", 1)[-1]
    if not name.endswith(PARQUET_SUFFIX):
        return []
    stem = name[: -len(PARQUET_SUFFIX)]
    return [
        stem[:index]
        for index, char in enumerate(stem)
        if char == "_" and re.match(TEST_RUN_ID_FOLDER_PATTERN, stem[:index])
    ]


def delete_deleted_runs_objects(
    s3_client: Any,
    bucket: str,
    run_exists: Callable[[str], bool],
    *,
    since: Optional[_dt.date] = None,
    until: Optional[_dt.date] = None,
    dry_run: bool = True,
    workers: int = DEFAULT_WORKERS,
) -> CleanupResult:
    """Delete the reporting objects of Test Studio runs that no longer exist.

    For runs deleted before deleting a run removed its reporting rows. An object
    is chosen when every document it holds rows for is under a folder with the
    run-id shape whose run ``run_exists`` says is gone. An object under an
    earlier release's name is read only when a run its name could carry is gone;
    one named in the ``~h`` digest form, which hides its document id, is always
    read. The match is by the
    folder's name shape: an upload folder named like a run, with no run record,
    is treated as a deleted run, which is why the default is a dry run and
    :attr:`CleanupResult.runs` lists the run ids found. The document comes from
    the file name when the writer's current encoding names it, and otherwise from
    the object's rows (an earlier release's name, or the ``~h`` digest form),
    which needs pyarrow; an object that cannot be read is counted in
    :attr:`CleanupResult.unverified` and left. ``dry_run`` defaults to on.
    """
    verdicts: Dict[str, bool] = {}

    def gone(run_id: str) -> bool:
        if run_id not in verdicts:
            verdicts[run_id] = not run_exists(run_id)
        return verdicts[run_id]

    keys = list_reporting_objects(
        s3_client, bucket, since=since, until=until, workers=workers
    )
    result = CleanupResult(listed=len(keys))
    chosen: List[str] = []
    to_read: List[str] = []
    # Objects a current name assigns to a gone run's document, with that
    # document's id: confirmed by owner metadata or rows before deletion, as in
    # delete_document_objects.
    to_confirm: List[tuple] = []
    for key in keys:
        part = file_name_document_part(key)
        decoded = decode_name_component(part) if part else None
        if decoded is not None and "/" in decoded:
            run_id = run_id_of_document(decoded)
            if run_id and gone(run_id):
                to_confirm.append((key, decoded))
            continue
        if part and part.startswith("~h"):
            to_read.append(key)
        elif any(gone(run_id) for run_id in legacy_name_run_ids(key)):
            # Read only when a run the name could carry is gone: a name whose
            # every candidate run still exists cannot be a gone run's document.
            to_read.append(key)
    if to_read and not parquet_reader_available():
        logger.warning(
            "pyarrow is not installed, so %d objects whose rows must be read to "
            "identify their document were left",
            len(to_read),
        )
        result.reader_missing = True
        to_read, result.unverified = [], list(to_read)
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        confirmed = list(
            pool.map(
                lambda pair: _holds_only(s3_client, bucket, pair[0], {pair[1]}),
                to_confirm,
            )
        )
        contents = list(
            pool.map(lambda key: stored_document_ids(s3_client, bucket, key), to_read)
        )
    gone_runs: Set[str] = set()
    for (key, document_id), verdict in zip(to_confirm, confirmed):
        if verdict is True:
            chosen.append(key)
            gone_runs.add(run_id_of_document(document_id) or "")
        elif verdict is None:
            result.unverified.append(key)
    for key, stored in zip(to_read, contents):
        if stored is None:
            result.unverified.append(key)
            continue
        runs = {run_id_of_document(document_id) for document_id in stored}
        if None not in runs and all(gone(run_id) for run_id in runs if run_id):
            chosen.append(key)
            gone_runs.update(run_id for run_id in runs if run_id)
    result.runs = sorted(run_id for run_id in gone_runs if run_id)
    if dry_run:
        result.deleted = chosen
        return result
    result.deleted = (
        delete_every_version(s3_client, bucket, chosen, workers=workers)
        if chosen
        else []
    )
    return result
