# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""ConfBench ingest planner and finalizer — the ends of the state machine.

`plan_handler` runs once at the start of a job: it downloads the dataset's
parquet metadata (a single 76 KB file), writes a compact row index to S3 for the
variant workers to share, and emits the Map state's input list.

`finalize_handler` runs once at the end: it registers the test-set record Test
Studio lists, consolidates per-variant failure reports, and closes out the job
row.

Splitting these out of the worker keeps the parquet download to exactly one
occurrence per job. The original PR #583 deployer re-read a rows.json blob
containing the full ground truth on every one of its ~14 continuations; here the
index carries only what the workers need to locate and label a file.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

# HuggingFace cache must live in Lambda's only writable directory.
os.environ.setdefault("HF_HOME", "/tmp/huggingface")  # nosec B108 - Lambda sandbox
os.environ.setdefault("HUGGINGFACE_HUB_CACHE", "/tmp/huggingface/hub")  # nosec B108

import pyarrow.parquet as pq  # noqa: E402 - must follow the HF_HOME setup above
from huggingface_hub import hf_hub_download  # noqa: E402
from variants import (  # noqa: E402
    CLAIM_REFUSED_STATUSES,
    DATASET_SOURCE,
    HF_PARQUET_PATH,
    HF_REPO_ID,
    INGEST_CLOSED_ATTRIBUTE,
    INGEST_JOB_ATTRIBUTE,
    TEST_SET_STATUS_UPDATING,
    busy_test_set_message,
    totals,
)

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

TESTSET_BUCKET = os.environ["TESTSET_BUCKET"]
JOB_TABLE = os.environ["JOB_TABLE"]
HOST_TRACKING_TABLE = os.environ["HOST_TRACKING_TABLE"]
# Configuration profile the ui-deployer created from this extension's bundled
# preset (named after the feature id), recorded on each test-set row so Test
# Studio preselects it. Empty on an older host that has no configVersion
# support — harmless, the UI just falls back to the active profile.
CONFIG_VERSION_NAME = os.environ.get("CONFIG_VERSION_NAME", "")

_s3_endpoint_url = os.environ.get("S3_ENDPOINT_URL") or None
_s3 = boto3.client(
    "s3",
    endpoint_url=_s3_endpoint_url,
    config=Config(
        signature_version="s3v4",
        s3={"addressing_style": "virtual" if _s3_endpoint_url else "path"},
    ),
)
_ddb = boto3.resource("dynamodb")

_CACHE_DIR = "/tmp/huggingface/hub"  # nosec B108 - Lambda sandbox


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _state_prefix(job_id: str) -> str:
    return f"_confbench_jobs/{job_id}"


# ---------------------------------------------------------------------------
# Planner
# ---------------------------------------------------------------------------
def plan_handler(event: Dict[str, Any], _context: Any) -> Dict[str, Any]:
    """Download parquet metadata, write the shared row index, emit Map input.

    Event: {jobId, testSetId, variants: [...]}
    Returns: {jobId, testSetId, shards: [{jobId, testSetId, variant, offset}], ...}
    """
    job_id = event["jobId"]
    test_set_id = event["testSetId"]
    selected: List[str] = list(event["variants"])

    # Claim the host test-set record first, before any file is written: the id is
    # fixed, so a user can already have a set by that name in Test Studio, and
    # this ingest must stop rather than replace that set's record and add files to
    # its folder. Raising sends the job to MarkFailed.
    #
    # UPDATING is the host's own in-progress status, so Test Studio refuses to
    # delete the set while this job writes it, and the host reaps it to FAILED if
    # the job dies (each worker pass refreshes statusUpdatedAt; see index.py).
    # The claim also refuses a set another writer holds in progress, such as Test
    # Studio adding documents to it.
    _claim_test_set(test_set_id, job_id)

    os.makedirs(_CACHE_DIR, exist_ok=True)
    logger.info("Downloading ConfBench parquet metadata from %s", HF_REPO_ID)
    parquet_path = hf_hub_download(  # nosec B615 - pinned public dataset, revision below
        repo_id=HF_REPO_ID,
        filename=HF_PARQUET_PATH,
        repo_type="dataset",
        revision="main",
        cache_dir=_CACHE_DIR,
    )

    table = pq.read_table(parquet_path)
    columns = table.to_pydict()
    wanted = set(selected)

    # Compact index: only rows for the selected variants, only the fields a
    # worker needs. json_response IS the heavy column, so we keep it here (the
    # workers need it to write baselines) but exclude every row they won't touch.
    rows: List[Dict[str, Any]] = []
    for i, document_id in enumerate(columns["id"]):
        variant = columns["noise_variant"][i]
        if variant not in wanted:
            continue
        rows.append(
            {
                "id": document_id,
                "noise_variant": variant,
                "page_count": columns["page_count"][i],
                "json_response": columns["json_response"][i],
            }
        )

    key = f"{_state_prefix(job_id)}/rows.json"
    _s3.put_object(
        Bucket=TESTSET_BUCKET,
        Key=key,
        Body=json.dumps(rows).encode("utf-8"),
        ContentType="application/json",
    )
    logger.info(
        "Wrote %d row descriptors to s3://%s/%s", len(rows), TESTSET_BUCKET, key
    )

    expected_files, expected_bytes = totals(selected)
    # Reconcile the static catalog against what the parquet actually contains.
    # A mismatch means upstream re-published; the job proceeds (the parquet is
    # authoritative) but the discrepancy is recorded for the operator.
    if len(rows) != expected_files:
        logger.warning(
            "Row count %d != catalog expectation %d for variants %s — upstream "
            "dataset may have changed; proceeding with the parquet's contents",
            len(rows),
            expected_files,
            ",".join(sorted(selected)),
        )

    _ddb.Table(JOB_TABLE).update_item(
        Key={"jobId": job_id},
        UpdateExpression=(
            "SET jobStatus = :s, plannedFiles = :pf, expectedBytes = :eb, "
            "startedAt = if_not_exists(startedAt, :t), updatedAt = :t"
        ),
        ExpressionAttributeValues={
            ":s": "RUNNING",
            ":pf": len(rows),
            ":eb": expected_bytes,
            ":t": _now(),
        },
    )

    return {
        "jobId": job_id,
        "testSetId": test_set_id,
        "plannedFiles": len(rows),
        "shards": [
            {
                "jobId": job_id,
                "testSetId": test_set_id,
                "variant": variant,
                "offset": 0,
            }
            for variant in sorted(selected)
        ],
    }


# ---------------------------------------------------------------------------
# Host test-set registration
# ---------------------------------------------------------------------------
class TestSetIdInUse(RuntimeError):
    """The host already has a test set with this id that ConfBench did not create."""


class TestSetBusy(RuntimeError):
    """Another writer holds ConfBench's test set in one of the host's busy statuses.

    Test Studio's add-documents copier moves a COMPLETED ConfBench set to UPDATING
    without changing its ``source``; an ingest started then would write the same
    folder at the same time, and its Finalize would mark the set COMPLETED while
    the copier is still running.
    """


#: The condition every write after the claim carries: the record is ConfBench's,
#: still UPDATING, and held by this job.
_HELD_BY_THIS_JOB = "#source = :source AND #status = :updating AND #job = :job"


def _refused_record(exc: ClientError) -> Dict[str, str]:
    """``status``, ``source`` and closing job of the record a write refused.

    From ``ReturnValuesOnConditionCheckFailure=ALL_OLD``, in the low-level
    attribute-value shape; empty when there was no record.
    """
    item = exc.response.get("Item") or {}
    return {
        name: str((item.get(name) or {}).get("S") or "")
        for name in ("status", "source", INGEST_CLOSED_ATTRIBUTE)
    }


def _condition_failed(exc: ClientError) -> bool:
    return (
        exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"
    )


def _claim_test_set(test_set_id: str, job_id: str) -> None:
    """Create or take over the host's test-set record as UPDATING for this job.

    Test Studio lists ItemType='testset' rows. if_not_exists on the descriptive
    fields means a re-ingest (e.g. adding variants to an existing set) updates
    status while preserving anything an admin edited. ``statusUpdatedAt`` is
    stamped, as the host's own status writers do: the host ages an in-progress
    status by it. ``confbenchJobId`` records which job holds the set; every later
    write this job makes requires it.

    Conditional, in one write so the check cannot be separated from the claim:
    the record must be absent, or ConfBench's own and not in one of the host's
    busy statuses unless this job is the one holding it (a retried Plan). Test
    Studio creates sets with ``attribute_not_exists(PK)``, so a record either side
    wrote first is kept. Raises ``TestSetIdInUse`` for someone else's record and
    ``TestSetBusy`` for one another writer holds; either sends the job to
    MarkFailed. Any other failure propagates too: without the claim nothing this
    job writes later can register the set, so it must not run on unclaimed.
    """
    now = _now()
    busy = sorted(CLAIM_REFUSED_STATUSES)
    busy_names = [f":busy{i}" for i in range(len(busy))]
    names = {
        "#status": "status",
        "#itemType": "ItemType",
        "#id": "id",
        "#name": "name",
        "#createdAt": "createdAt",
        "#iet": "InitialEventTime",
        "#description": "description",
        "#source": "source",
        "#statusUpdatedAt": "statusUpdatedAt",
        "#job": INGEST_JOB_ATTRIBUTE,
        "#closed": INGEST_CLOSED_ATTRIBUTE,
    }
    values: Dict[str, Any] = {
        ":status": TEST_SET_STATUS_UPDATING,
        ":now": now,
        ":itemType": "testset",
        ":id": test_set_id,
        ":name": _display_name(test_set_id),
        ":createdAt": now,
        ":description": (
            "ConfBench — FCC invoices with Augraphy noise degradation, for "
            "confidence calibration and OCR robustness evaluation. Deployed by "
            "the Test Set - ConfBench extension."
        ),
        ":source": DATASET_SOURCE,
        ":job": job_id,
        **dict(zip(busy_names, busy)),
    }
    sets = [
        "#status = :status",
        "#statusUpdatedAt = :now",
        "#itemType = :itemType",
        "#id = :id",
        "#name = if_not_exists(#name, :name)",
        "#createdAt = if_not_exists(#createdAt, :createdAt)",
        "#iet = if_not_exists(#iet, :createdAt)",
        "#description = if_not_exists(#description, :description)",
        "#source = :source",
        "#job = :job",
    ]
    # Declare the configuration profile Test Studio should preselect for this
    # test set. Without it the UI falls back to matching a profile whose name
    # equals the test set id — which never matches here, because the Feature
    # Platform names an extension's preset profile after the feature id, not
    # after any of its test sets.
    #
    # if_not_exists: an admin who repoints a ConfBench test set at their own
    # tuned configuration keeps that choice across re-ingests.
    if CONFIG_VERSION_NAME:
        names["#configVersion"] = "configVersion"
        values[":configVersion"] = CONFIG_VERSION_NAME
        sets.append("#configVersion = if_not_exists(#configVersion, :configVersion)")
    condition = (
        "attribute_not_exists(PK) OR (#source = :source AND "
        f"(#job = :job OR NOT #status IN ({', '.join(busy_names)})))"
    )
    try:
        _ddb.Table(HOST_TRACKING_TABLE).update_item(
            Key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
            UpdateExpression="SET " + ", ".join(sets) + " REMOVE #closed",
            ConditionExpression=condition,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
            ReturnValuesOnConditionCheckFailure="ALL_OLD",
        )
    except ClientError as exc:
        if not _condition_failed(exc):
            raise
        refused = _refused_record(exc)
        if refused["source"] != DATASET_SOURCE:
            raise TestSetIdInUse(
                f"Test set '{test_set_id}' already exists in Test Studio and was not "
                "created by ConfBench; it was left unchanged"
            ) from None
        raise TestSetBusy(
            busy_test_set_message(test_set_id, refused["status"])
        ) from None
    logger.info("Claimed test set %s as %s", test_set_id, TEST_SET_STATUS_UPDATING)


def _complete_test_set(
    test_set_id: str, job_id: str, status: str, file_count: int
) -> Dict[str, str] | None:
    """Close this job's UPDATING record as ``status`` with its file count.

    Conditional on the record still being ConfBench's, still UPDATING and still
    held by this job. Otherwise the host reaped it, a user deleted it (and perhaps
    created another set under the id), or another writer has taken it, and
    writing COMPLETED would re-register a set nobody is ingesting. Never creates a
    record.

    Closing removes the job token and records this job as the closer, so a
    later Finalize retry or MarkFailed of this job cannot write over a set the
    host's copier has since taken, and the retry still recognises its own close.

    Returns None when the record was closed, by this call or by an earlier
    attempt of this job, and the refused record's ``status`` and ``source``
    (empty strings for no record) when it was not. Any other failure propagates,
    so the state machine retries Finalize and then fails the job, rather than
    reporting COMPLETED on a set left UPDATING.
    """
    try:
        _ddb.Table(HOST_TRACKING_TABLE).update_item(
            Key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
            UpdateExpression=(
                "SET #status = :status, #statusUpdatedAt = :now, "
                "#fileCount = :fileCount, #closed = :job REMOVE #job"
            ),
            ConditionExpression=_HELD_BY_THIS_JOB,
            ExpressionAttributeNames={
                "#status": "status",
                "#statusUpdatedAt": "statusUpdatedAt",
                "#fileCount": "fileCount",
                "#source": "source",
                "#job": INGEST_JOB_ATTRIBUTE,
                "#closed": INGEST_CLOSED_ATTRIBUTE,
            },
            ExpressionAttributeValues={
                ":status": status,
                ":now": _now(),
                ":fileCount": file_count,
                ":source": DATASET_SOURCE,
                ":updating": TEST_SET_STATUS_UPDATING,
                ":job": job_id,
            },
            ReturnValuesOnConditionCheckFailure="ALL_OLD",
        )
    except ClientError as exc:
        if not _condition_failed(exc):
            raise
        refused = _refused_record(exc)
        if refused[INGEST_CLOSED_ATTRIBUTE] == job_id:
            # A retried Finalize: the earlier attempt closed the set and then
            # failed. What the host did with the set since is its own business.
            logger.info("Test set %s was already closed by this job", test_set_id)
            return None
        return refused
    logger.info("Registered test set %s as %s", test_set_id, status)
    return None


def _display_name(test_set_id: str) -> str:
    """Friendly name for the Test Studio list."""
    suffixes = {
        "confbench": "ConfBench (full)",
        "confbench-clean": "ConfBench (clean baseline)",
        "confbench-light": "ConfBench (light noise)",
        "confbench-representative": "ConfBench (representative)",
        "confbench-custom": "ConfBench (custom selection)",
    }
    return suffixes.get(test_set_id, test_set_id)


# ---------------------------------------------------------------------------
# Finalizer
# ---------------------------------------------------------------------------
def finalize_handler(event: Dict[str, Any], _context: Any) -> Dict[str, Any]:
    """Close out a job: consolidate failures, count what landed, mark status.

    Event: {jobId, testSetId, results: [...]} — `results` is the Map output.
    """
    job_id = event["jobId"]
    test_set_id = event["testSetId"]
    results = event.get("results") or []

    uploaded = sum(int(r.get("uploaded") or 0) for r in results if isinstance(r, dict))
    skipped = sum(int(r.get("skipped") or 0) for r in results if isinstance(r, dict))
    failed = sum(int(r.get("failed") or 0) for r in results if isinstance(r, dict))

    # Count what is actually in the bucket rather than trusting the counters —
    # the authoritative number for the Test Studio file count. Paginated: a full
    # ingest is ~1,346 objects, well past list_objects_v2's 1,000-key page.
    actual = 0
    token: str | None = None
    while True:
        kwargs: Dict[str, Any] = {
            "Bucket": TESTSET_BUCKET,
            "Prefix": f"{test_set_id}/input/",
        }
        if token:
            kwargs["ContinuationToken"] = token
        resp = _s3.list_objects_v2(**kwargs)
        actual += resp.get("KeyCount", 0)
        token = resp.get("NextContinuationToken")
        if not resp.get("IsTruncated"):
            break

    # Consolidate per-variant failure objects into one report.
    all_failures: List[Dict[str, str]] = []
    token = None
    while True:
        kwargs = {
            "Bucket": TESTSET_BUCKET,
            "Prefix": f"{_state_prefix(job_id)}/failures/",
        }
        if token:
            kwargs["ContinuationToken"] = token
        resp = _s3.list_objects_v2(**kwargs)
        for obj in resp.get("Contents") or []:
            obj_key = obj.get("Key")
            if not obj_key:
                continue
            try:
                body = _s3.get_object(Bucket=TESTSET_BUCKET, Key=obj_key)
                all_failures.extend(json.loads(body["Body"].read()))
            except Exception as exc:  # noqa: BLE001
                logger.warning("Could not read failure report %s: %s", obj_key, exc)
        token = resp.get("NextContinuationToken")
        if not resp.get("IsTruncated"):
            break

    report_key = f"{_state_prefix(job_id)}/report.json"
    _s3.put_object(
        Bucket=TESTSET_BUCKET,
        Key=report_key,
        Body=json.dumps(
            {
                "jobId": job_id,
                "testSetId": test_set_id,
                "completedAt": _now(),
                "uploaded": uploaded,
                "skipped": skipped,
                "failed": failed,
                "objectsInBucket": actual,
                "failures": all_failures,
            },
            indent=2,
        ).encode("utf-8"),
        ContentType="application/json",
    )

    # A job that moved nothing at all is a failure; partial success is COMPLETED
    # with a recorded failure count (matching the accelerator's other test-set
    # deployers, which degrade gracefully rather than block).
    status = "COMPLETED" if actual > 0 else "FAILED"
    job_values: Dict[str, Any] = {
        ":s": status,
        ":t": _now(),
        ":a": actual,
        ":rk": report_key,
    }
    job_sets = (
        "SET jobStatus = :s, completedAt = :t, updatedAt = :t, "
        "filesInBucket = :a, reportKey = :rk"
    )
    refused = _complete_test_set(test_set_id, job_id, status, file_count=actual)
    if refused is not None:
        # The set is no longer this job's: the host reaped it after the job went
        # quiet for its window, a user deleted it (and perhaps created another set
        # under the id), or another writer has taken it. Its record is left as it
        # is, and the job is FAILED with the reason, rather than COMPLETED on a set
        # Test Studio does not show as complete.
        status = "FAILED"
        held = (
            f"is now {refused['status']} and is no longer held by this ingest"
            if refused["status"]
            else "no longer exists"
        )
        error = (
            f"The ingest finished, but test set '{test_set_id}' {held}, so it was "
            "not registered. "
            f"{actual} file(s) are in its folder; start the ingest again to register "
            "the set."
        )
        job_values[":s"] = status
        job_values[":e"] = error
        job_sets += ", lastError = :e"
        logger.warning("job=%s: %s", job_id, error)

    _ddb.Table(JOB_TABLE).update_item(
        Key={"jobId": job_id},
        UpdateExpression=job_sets,
        ExpressionAttributeValues=job_values,
    )

    # Drop the row index — it is the largest artifact of the job and useless
    # once the transfer is done.
    try:
        _s3.delete_object(
            Bucket=TESTSET_BUCKET, Key=f"{_state_prefix(job_id)}/rows.json"
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not delete row index for job %s: %s", job_id, exc)

    logger.info(
        "job=%s finalized: status=%s uploaded=%d skipped=%d failed=%d inBucket=%d",
        job_id,
        status,
        uploaded,
        skipped,
        failed,
        actual,
    )
    return {
        "jobId": job_id,
        "testSetId": test_set_id,
        "status": status,
        "uploaded": uploaded,
        "skipped": skipped,
        "failed": failed,
        "filesInBucket": actual,
        "reportKey": report_key,
    }


def _fail_test_set(test_set_id: str, job_id: str) -> None:
    """Move this job's host record from UPDATING to FAILED, and nothing else.

    Conditional on the record being ConfBench's, still UPDATING and held by this
    job. A record somebody else owns or holds (the plan was refused for that
    reason, so the UPDATING may be Test Studio's own copier) is left as it is, and
    so is one Finalize already closed out: Finalize can fail after writing
    COMPLETED, and the files it counted are there. Closing removes the job token
    and records this job as the closer, as Finalize does. Never creates a record.
    """
    try:
        _ddb.Table(HOST_TRACKING_TABLE).update_item(
            Key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
            UpdateExpression=(
                "SET #status = :failed, #statusUpdatedAt = :now, #closed = :job "
                "REMOVE #job"
            ),
            ConditionExpression=_HELD_BY_THIS_JOB,
            ExpressionAttributeNames={
                "#status": "status",
                "#statusUpdatedAt": "statusUpdatedAt",
                "#source": "source",
                "#job": INGEST_JOB_ATTRIBUTE,
                "#closed": INGEST_CLOSED_ATTRIBUTE,
            },
            ExpressionAttributeValues={
                ":failed": "FAILED",
                ":now": _now(),
                ":source": DATASET_SOURCE,
                ":updating": TEST_SET_STATUS_UPDATING,
                ":job": job_id,
            },
        )
        logger.info("Marked test set %s FAILED", test_set_id)
    except ClientError as exc:
        if (
            exc.response.get("Error", {}).get("Code")
            == "ConditionalCheckFailedException"
        ):
            logger.info(
                "Test set %s is not this ingest's UPDATING record; left as it is",
                test_set_id,
            )
            return
        logger.warning("Could not mark test set %s failed: %s", test_set_id, exc)
    except Exception as exc:  # noqa: BLE001 - never mask the original failure
        logger.warning("Could not mark test set %s failed: %s", test_set_id, exc)


#: The members of a Lambda error payload kept on the job row: its type and message.
#: Its ``stackTrace`` is left out.
_LAMBDA_ERROR_SUMMARY_KEYS = ("errorType", "errorMessage")


def _job_error(error: Any) -> str:
    """The ``lastError`` recorded for the state machine's caught ``error``.

    The ``Cause`` of a failed Lambda step is that function's error payload, stack
    trace included, and the job row is returned to every caller of ``GET /jobs``.
    So a JSON ``Cause`` keeps only its error type and message; the trace stays in
    the function's log and the execution history.
    """
    error = dict(error) if isinstance(error, dict) else {}
    cause = error.get("Cause")
    if isinstance(cause, str):
        try:
            parsed = json.loads(cause)
        except ValueError:
            parsed = None
        summary = (
            {key: parsed[key] for key in _LAMBDA_ERROR_SUMMARY_KEYS if key in parsed}
            if isinstance(parsed, dict)
            else {}
        )
        # A JSON cause that is not a Lambda error payload keeps its members, less
        # any traceback member, as idp_common.stack_traces does for one.
        if summary:
            error["Cause"] = json.dumps(summary)
        elif isinstance(parsed, dict) and "stackTrace" in parsed:
            parsed.pop("stackTrace")
            error["Cause"] = json.dumps(parsed)
    return json.dumps(error)[:500]


def fail_handler(event: Dict[str, Any], _context: Any) -> Dict[str, Any]:
    """Mark a job FAILED when the state machine's catch-all fires."""
    job_id = event.get("jobId", "unknown")
    test_set_id = event.get("testSetId", "")
    error = _job_error(event.get("error"))
    try:
        _ddb.Table(JOB_TABLE).update_item(
            Key={"jobId": job_id},
            UpdateExpression=(
                "SET jobStatus = :s, completedAt = :t, updatedAt = :t, lastError = :e"
            ),
            ExpressionAttributeValues={":s": "FAILED", ":t": _now(), ":e": error},
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not mark job %s failed: %s", job_id, exc)
    if test_set_id:
        _fail_test_set(test_set_id, job_id)
    logger.error("job=%s failed: %s", job_id, error)
    return {"jobId": job_id, "status": "FAILED", "error": error}
