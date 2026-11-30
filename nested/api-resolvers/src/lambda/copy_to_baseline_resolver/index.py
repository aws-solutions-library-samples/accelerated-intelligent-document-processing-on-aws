# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""copyToBaseline: copy one processed document's outputs into the evaluation baseline.

Everything the operation touches is derived from the tracked document the caller
names, never from the key alone:

* The document must have a tracking row (``doc#<key>``). A key with none is refused
  with a 404 before anything is listed, copied or written, for every caller.
* A Test Studio run's document is refused. Its baseline objects are the ground truth
  the run is scored against, staged by the test runner from the test set; replacing
  them with the run's own output would score the run against itself.
* The document must be in a status the document page offers the action for (see
  :data:`COPYABLE_STATUSES`). A copy while the workflow is still writing outputs
  would capture a partial result.
* The objects copied are the document's own outputs: its key, and everything under
  ``<key>/`` except what belongs to another document stored beneath it
  (``idp_common.document_versions.is_own_output``). Each is copied to the same key
  in the baseline bucket.
* The tracking-row writes set ``EvaluationStatus`` and nothing else, conditional on
  the row existing, so the operation can neither create a row nor change the
  document's processing status.

The copy runs in a second, asynchronous invocation of this function. That event
carries only the object key; the buckets come from this function's environment.
"""

import concurrent.futures
import json
import logging
import os
import time

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from idp_common import document_scope
from idp_common.api_adapter import ResourceNotFound
from idp_common.document_versions import is_own_output, nested_document_keys
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
logging.getLogger("idp_common.bedrock.client").setLevel(
    os.environ.get("BEDROCK_LOG_LEVEL", "INFO")
)

# Fixed number of workers for I/O bound operations
# For S3 operations, this is more effective than dynamically calculating based on CPU
MAX_WORKERS = 20

# Minimum files per batch to avoid excessive batches with too few files
MIN_BATCH_SIZE = 5

#: The document statuses a copy may start from: the ones the document page offers
#: "Use as Evaluation Baseline" in (``EDITABLE_STATUSES`` in
#: ``src/ui/src/components/edit-screen/document-edit-status.ts``). Every other status
#: is a workflow still writing the outputs the copy would read.
COPYABLE_STATUSES = (
    "COMPLETED",
    "FAILED",
    "ABORTED",
    "REDACTED_SUPERSEDED",
    "HITL_IN_PROGRESS",
)

#: ``SubmissionSource`` on a document the Test Studio copier submitted
#: (``idp_common.config.prefix_mappings.SUBMISSION_SOURCE_TEST_STUDIO``, not imported
#: because this function's layer does not carry the configuration package).
SUBMISSION_SOURCE_TEST_STUDIO = "test-studio"

_DOCUMENT_ATTRIBUTES = (
    "PK",
    "ObjectStatus",
    "TestSetId",
    "SubmissionSource",
)

_dynamodb = boto3.resource("dynamodb")
_s3 = boto3.client("s3")

# Per-container cache of callers' configuration scopes (see config_scope).
_user_scope_cache: dict = {}


def _tracking_table():
    return _dynamodb.Table(os.environ["TRACKING_TABLE"])


def _document_key(object_key):
    return {"PK": f"{document_scope.DOCUMENT_PK_PREFIX}{object_key}", "SK": "none"}


def _tracked_document(object_key):
    """The document's tracking row (the attributes this operation decides on)."""
    names = {f"#a{i}": name for i, name in enumerate(_DOCUMENT_ATTRIBUTES)}
    item = (
        _tracking_table()
        .get_item(
            Key=_document_key(object_key),
            ProjectionExpression=", ".join(names),
            ExpressionAttributeNames=names,
            ConsistentRead=True,
        )
        .get("Item")
    )
    if not item:
        raise ResourceNotFound(f"Document '{object_key}' not found")
    return item


def _is_test_run_document(object_key, item):
    """Was this document submitted by a Test Studio run?

    The row's own markers decide it when present. A document stored before they
    were recorded is recognised by its key's first segment naming a test run that
    has a ``testrun#<id>`` record, which only the test runner writes.

    The GSI backfill answers the same question in ``_looks_like_test_run_document``
    (``backfill_gsi_attributes``), which also requires the run id's timestamp shape
    and counts any ``SubmissionSource``. This one is broader on the key (the run
    record decides) and narrower on the source; here a false positive only refuses
    a copy.
    """
    if item.get("TestSetId"):
        return True
    if item.get("SubmissionSource") == SUBMISSION_SOURCE_TEST_STUDIO:
        return True
    run_id, separator, _ = object_key.partition("/")
    if not separator or not run_id:
        return False
    run = _tracking_table().get_item(
        Key={"PK": f"testrun#{run_id}", "SK": "metadata"},
        ProjectionExpression="PK",
    )
    return "Item" in run


def _set_evaluation_status(object_key, evaluation_status, *, require_copyable=False):
    """Write ``EvaluationStatus`` on an existing tracking row, and nothing else.

    With ``require_copyable`` the write also requires the row to still be in one of
    :data:`COPYABLE_STATUSES`, so a document that started a run since it was read
    is not marked as copying. Returns False when the condition does not hold.
    """
    condition = "attribute_exists(PK)"
    names = {"#es": "EvaluationStatus"}
    values = {":es": evaluation_status}
    if require_copyable:
        placeholders = []
        for i, status in enumerate(COPYABLE_STATUSES):
            values[f":ok{i}"] = status
            placeholders.append(f":ok{i}")
        names["#os"] = "ObjectStatus"
        condition += f" AND #os IN ({', '.join(placeholders)})"
    try:
        _tracking_table().update_item(
            Key=_document_key(object_key),
            UpdateExpression="SET #es = :es",
            ConditionExpression=condition,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
        return True
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            logger.warning(
                "Not setting EvaluationStatus=%s on %s: the document is gone or no "
                "longer in a copyable status",
                evaluation_status,
                object_key,
            )
            return False
        raise


def batch_copy_s3_objects(source_bucket, destination_bucket, object_keys):
    """
    Copy a batch of S3 objects from source to destination bucket

    Args:
        source_bucket: Source S3 bucket
        destination_bucket: Destination S3 bucket
        object_keys: List of object keys to copy

    Returns:
        Tuple of (successful_copies, failed_copies)
    """
    # Create a single client for all operations in this batch
    s3_client = boto3.client(
        "s3",
        config=Config(
            max_pool_connections=min(len(object_keys), 50),
            retries={"max_attempts": 3},
        ),
    )

    successful = []
    failed = []

    for key in object_keys:
        copy_source = {"Bucket": source_bucket, "Key": key}

        try:
            s3_client.copy_object(
                CopySource=copy_source, Bucket=destination_bucket, Key=key
            )
            successful.append(key)
        except Exception as e:
            logger.error(f"Error copying object {key}: {str(e)}")
            failed.append(key)

    return successful, failed


def list_document_outputs(object_key, source_bucket, input_bucket):
    """The output keys that belong to the document at ``object_key``.

    Its own key and everything under ``<object_key>/``, minus the outputs of any
    document stored beneath it. A listing failure propagates.
    """
    nested = (
        nested_document_keys(_s3, input_bucket, object_key)
        if input_bucket
        else frozenset()
    )
    keys = []
    paginator = _s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=source_bucket, Prefix=object_key):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if is_own_output(key, object_key, nested):
                keys.append(key)
    return keys


def copy_files_async(object_key, source_bucket, destination_bucket, input_bucket):
    """
    Copy a document's outputs from source bucket to destination bucket

    Args:
        object_key: The document's key
        source_bucket: Source S3 bucket
        destination_bucket: Destination S3 bucket
        input_bucket: Input bucket, listed to find documents stored beneath the key

    Returns:
        Dictionary with copy operation results
    """
    start_time = time.time()

    try:
        objects_to_copy = list_document_outputs(object_key, source_bucket, input_bucket)

        total_objects = len(objects_to_copy)
        logger.info(f"Found {total_objects} objects to copy for {object_key}")

        if total_objects == 0:
            logger.warning(f"No output objects found for {object_key}")
            return {
                "success": True,
                "message": f"No output objects found for {object_key}",
                "copied": 0,
                "failed": 0,
                "elapsed_seconds": 0,
            }

        # Determine optimal batch size based on total files and available workers
        workers_to_use = min(MAX_WORKERS, total_objects)

        # Calculate batch size - divide total files evenly among workers
        # but ensure at least MIN_BATCH_SIZE files per batch
        calculated_batch_size = max(total_objects // workers_to_use, MIN_BATCH_SIZE)

        # Prepare batches of files for workers to process
        batches = [
            objects_to_copy[i : i + calculated_batch_size]
            for i in range(0, total_objects, calculated_batch_size)
        ]

        copied_count = 0
        failed_count = 0

        # Use only as many workers as we have batches, up to MAX_WORKERS
        max_workers = min(MAX_WORKERS, len(batches))
        logger.info(
            f"Using {max_workers} workers to process {len(batches)} batches "
            f"({total_objects} total files)"
        )

        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_batch = {
                executor.submit(
                    batch_copy_s3_objects, source_bucket, destination_bucket, batch
                ): batch
                for batch in batches
            }

            for future in concurrent.futures.as_completed(future_to_batch):
                try:
                    successful, failed = future.result()
                    copied_count += len(successful)
                    failed_count += len(failed)
                except Exception as e:
                    logger.error(f"Exception in batch processing: {str(e)}")
                    # Assume all files in this batch failed
                    failed_count += len(future_to_batch[future])

        total_count = copied_count + failed_count
        elapsed_time = time.time() - start_time
        logger.info(
            f"Copied {copied_count}/{total_count} files in {elapsed_time:.2f} seconds"
        )

        if failed_count > 0:
            message = (
                f"Copied {copied_count}/{total_count} files. "
                f"{failed_count} files failed to copy."
            )
            success = False
        else:
            message = (
                f"Successfully copied {copied_count} files for {object_key} to "
                "baseline bucket"
            )
            success = True

        return {
            "success": success,
            "message": message,
            "copied": copied_count,
            "failed": failed_count,
            "elapsed_seconds": elapsed_time,
        }

    except Exception as e:
        logger.error(f"Error in async copy operation: {str(e)}")
        return {
            "success": False,
            "message": "Error in async copy operation",
            "copied": 0,
            "failed": 0,
            "elapsed_seconds": time.time() - start_time,
        }


def start_async_copy(object_key):
    """Mark the document as copying, then invoke this Lambda asynchronously.

    Raises ``ValueError``, with nothing invoked, when the document is no longer in
    a copyable status.
    """
    lambda_client = boto3.client("lambda")
    function_name = os.environ.get("AWS_LAMBDA_FUNCTION_NAME")
    if not function_name:
        logger.error("Could not determine Lambda function name")
        return False

    if not _set_evaluation_status(
        object_key, "BASELINE_COPYING", require_copyable=True
    ):
        raise ValueError(
            f"Document '{object_key}' started processing or was removed; try again "
            "when it has finished"
        )

    payload = {"async_operation": "copy_files", "object_key": object_key}
    try:
        response = lambda_client.invoke(
            FunctionName=function_name,
            InvocationType="Event",
            Payload=json.dumps(payload),
        )
        if response["StatusCode"] == 202:  # 202 Accepted
            logger.info(f"Started async copy operation for {object_key}")
            return True
        logger.error(
            f"Failed to start async operation. Status: {response['StatusCode']}"
        )
    except Exception:
        logger.error("Error invoking Lambda asynchronously", exc_info=True)

    try:
        _set_evaluation_status(object_key, "BASELINE_ERROR")
    except Exception:
        logger.error("Failed to record BASELINE_ERROR", exc_info=True)
    return False


def _run_async_copy(event):
    """The asynchronous half: copy the document's outputs and record the result."""
    object_key = event.get("object_key")
    if not isinstance(object_key, str) or not object_key:
        logger.error("Async copy event carries no object key")
        return {"success": False, "message": "No object key"}

    try:
        result = copy_files_async(
            object_key,
            os.environ["OUTPUT_BUCKET"],
            os.environ["EVALUATION_BASELINE_BUCKET"],
            # Required: without it the copy cannot tell this document's outputs
            # from a nested document's. A KeyError records BASELINE_ERROR below.
            os.environ["INPUT_BUCKET"],
        )
        evaluation_status = (
            "BASELINE_AVAILABLE" if result["success"] else "BASELINE_ERROR"
        )
        _set_evaluation_status(object_key, evaluation_status)
        return {"success": result["success"], "message": result["message"]}
    except Exception:
        logger.error("Error in async operation", exc_info=True)
        try:
            _set_evaluation_status(object_key, "BASELINE_ERROR")
        except Exception:
            logger.error("Failed to update document status", exc_info=True)
        return {"success": False, "message": "Error in async operation"}


def handler(event, context):
    """
    Lambda handler for both synchronous API calls and asynchronous processing

    Handles two types of invocations:
    1. API invocation (the copyToBaseline mutation)
    2. Asynchronous invocation from another instance of this Lambda
    """
    logger.info(f"Received event: {json.dumps(sanitize_event_for_logging(event))}")

    if event.get("async_operation") == "copy_files":
        return _run_async_copy(event)

    try:
        # Defense-in-depth: copyToBaseline is an Admin+Author operation.
        # (Only applied to the API path; the async self-invocation above
        # has no Cognito identity and is reached only from this Lambda.)
        groups = (event.get("identity") or {}).get("claims", {}).get(
            "cognito:groups"
        ) or []
        if isinstance(groups, str):
            groups = [groups]
        if not ({"Admin", "Author"}.intersection(groups)):
            logger.warning(
                f"Forbidden: caller (groups={groups}) attempted copyToBaseline"
            )
            # Raise (not return) so the HTTP API dispatcher maps this to a
            # 403 with errorType "Unauthorized" (the UI keys on that);
            # returning a 200 dict would read as success.
            raise PermissionError(
                "Unauthorized: copyToBaseline requires Admin or Author group"
            )

        object_key = (event.get("arguments") or {}).get("objectKey")
        if not isinstance(object_key, str) or not object_key.strip():
            raise ValueError("objectKey must name a document")
        logger.info(f"copyToBaseline for {object_key}")

        # The copy reads every output object of the document, so the document
        # must be in the caller's configuration scope. Admins skip the lookup.
        # Checked before the existence lookup below, so a scoped caller gets the
        # same refusal for a key that tracks nothing as for one outside scope.
        document_scope.require_document_scope(
            event,
            [object_key],
            users_table_name=os.environ.get("USERS_TABLE_NAME", ""),
            dynamodb=_dynamodb,
            tracking_table=_tracking_table,
            cache=_user_scope_cache,
        )

        item = _tracked_document(object_key)
        if _is_test_run_document(object_key, item):
            logger.warning(
                "Rejecting copyToBaseline for %s: it is a Test Studio run's document",
                object_key,
            )
            raise ValueError(
                "A Test Studio run's document cannot be used as an evaluation "
                "baseline; edit the test set's ground truth instead"
            )
        if item.get("ObjectStatus") not in COPYABLE_STATUSES:
            raise ValueError(
                f"Document '{object_key}' is still processing "
                f"({item.get('ObjectStatus') or 'no status'}); try again when it "
                "has finished"
            )

        if start_async_copy(object_key):
            return {
                "success": True,
                "message": (
                    f"Copy operation started for {object_key}. The process will "
                    "continue in the background."
                ),
            }
        return {
            "success": False,
            "message": f"Failed to start copy operation for {object_key}",
        }

    except (PermissionError, ValueError, ResourceNotFound):
        # A refusal or a bad request: propagate so the dispatcher maps it to
        # 403/400/404 rather than a 200 success/failure dict.
        raise
    except ClientError:
        logger.error("Failed to initialize copy operation", exc_info=True)
        return {
            "success": False,
            "message": "Failed to initialize copy operation",
        }
