# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json
import logging
import os
from datetime import datetime, timezone

import boto3
from botocore.exceptions import ClientError

from idp_common.api_adapter import caller_error_text  # type: ignore
from idp_common.review_queues.testset_docs import (  # type: ignore
    TestSetDocStore,
    mark_summaries_ready,
    store_assigned_count,
)
from idp_common.review_queues.testset_summaries import (  # type: ignore
    summarize_test_set,
)
from idp_common.s3 import find_matching_files  # type: ignore

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

s3 = boto3.client("s3")
dynamodb = boto3.resource("dynamodb")


def handler(event, context):
    """Process test set file copy jobs from SQS"""
    logger.info(f"Test set file copier invoked with {len(event['Records'])} messages")

    for record in event["Records"]:
        try:
            message = json.loads(record["body"])

            test_set_id = message["testSetId"]
            if message.get("action") == "summarize":
                _build_summaries(test_set_id)
                continue
            file_pattern = message.get("filePattern")
            object_keys = message.get("objectKeys")
            bucket_type = message["bucketType"]
            tracking_table = message["trackingTable"]
            mode = message.get("mode", "create")
            modified_after = message.get("modifiedAfter")
            by_key = object_keys is not None

            # Get environment variables
            input_bucket = os.environ["INPUT_BUCKET"]
            test_set_bucket = os.environ["TEST_SET_BUCKET"]
            baseline_bucket = os.environ["BASELINE_BUCKET"]

            # Determine source bucket based on bucket type
            if bucket_type == "input":
                source_bucket = input_bucket
            elif bucket_type == "testset":
                source_bucket = test_set_bucket
            else:
                raise ValueError(f"Invalid bucket type: {bucket_type}")

            missing_keys = []
            already_members = []
            not_documents = []
            if by_key:
                if bucket_type != "input":
                    raise ValueError(
                        "Selected documents can only be added from the input bucket"
                    )
                logger.info(
                    f"Processing test set {test_set_id} (mode={mode}) with {len(object_keys)} selected key(s)"
                )
                found_files, missing_keys = _resolve_object_keys(
                    source_bucket, object_keys
                )
                if not found_files:
                    raise ValueError(
                        f"None of the {len(object_keys)} selected documents exist in the input bucket"
                    )
                matching_files, already_members = _split_existing_members(
                    test_set_id, found_files
                )
            else:
                logger.info(
                    f"Processing test set {test_set_id} (mode={mode}) with pattern '{file_pattern}' from {bucket_type} bucket"
                )

                # Find matching files in source bucket
                matching_files = find_matching_files(
                    source_bucket, file_pattern, modified_after=modified_after
                )

                if not matching_files:
                    raise ValueError(f"No files found matching pattern: {file_pattern}")
                # From either bucket: the Test Set bucket is the one the extractor
                # watches, and a set folder can hold a .zip (a refused upload's
                # archive, or one extracted from inside another).
                matching_files, not_documents = _split_documents(matching_files)
                if not matching_files:
                    raise ValueError(
                        f"No documents found matching pattern: {file_pattern} "
                        f"({len(not_documents)} matching files are .zip "
                        "archives, which are not added)"
                    )

                # As on the by-key path, a document already in the set is never
                # copied again, from either bucket and labeled or not: the append
                # dialog pre-fills the set's own pattern, and the set's copy of a
                # member may carry labels drafted or reviewed there.
                matching_files, already_members = _split_pattern_members(
                    test_set_id, bucket_type, matching_files
                )

            logger.info(
                f"Found {len(matching_files)} files to copy, matching files {matching_files}"
            )

            # Validate baseline folders exist for all input files before copying anything
            missing_baselines = []
            for file_key in matching_files:
                try:
                    if bucket_type == "testset":
                        # For testset bucket, baseline is in the same bucket under baseline/ path
                        path_parts = file_key.split("/")
                        if len(path_parts) >= 3 and path_parts[1] == "input":
                            test_set_name = path_parts[0]
                            file_name = "/".join(path_parts[2:])
                            baseline_prefix = f"{test_set_name}/baseline/{file_name}/"
                            baseline_check_bucket = source_bucket
                        else:
                            missing_baselines.append(file_key)
                            continue
                    else:
                        # For input bucket, baseline is in separate baseline bucket
                        baseline_prefix = f"{file_key}/"
                        baseline_check_bucket = baseline_bucket

                    # Check if baseline folder exists by listing objects with prefix
                    response = s3.list_objects_v2(
                        Bucket=baseline_check_bucket, Prefix=baseline_prefix, MaxKeys=1
                    )

                    if "Contents" not in response or len(response["Contents"]) == 0:
                        missing_baselines.append(file_key)

                except Exception as e:
                    # From the input bucket a missing baseline means "add unlabeled",
                    # so a failed check must not be read as one: that would add a
                    # labeled document without its labels.
                    if bucket_type == "input":
                        raise
                    logger.error(f"Error checking baseline folder {file_key}: {e}")
                    missing_baselines.append(file_key)

            # Handle missing baselines based on bucket type
            total_matched = len(matching_files)
            if missing_baselines and bucket_type != "input":
                # Test set bucket: strict validation
                raise ValueError(
                    f"Missing baseline folders for: {', '.join(missing_baselines)}"
                )
            # From the input bucket, by key or by pattern, a document without a
            # baseline is added unlabeled: its input is copied and no baseline/
            # folder is written, which is how every other route into a set
            # represents one. Draft labeling fills it in afterwards.
            files_to_copy = matching_files
            if missing_baselines:
                logger.info(
                    f"{len(missing_baselines)} of {total_matched} documents have no baseline; adding them unlabeled"
                )

            # Update status to COPYING before starting file operations
            if mode == "create":
                _update_test_set_status(tracking_table, test_set_id, "COPYING")

            # Copy input files to test set bucket
            if bucket_type == "testset":
                _copy_input_files_from_test_set_bucket(test_set_id, files_to_copy)
            else:
                _copy_input_files_from_input_bucket(test_set_id, files_to_copy)

            # Copy baseline folders to test set bucket
            missing_set = set(missing_baselines)
            labeled_files = [f for f in files_to_copy if f not in missing_set]
            if bucket_type == "testset":
                _copy_baseline_from_testset(test_set_id, labeled_files)
            else:
                _copy_baseline_from_baseline_bucket(test_set_id, labeled_files)

            logger.info(
                f"Copied {len(files_to_copy)} input files and {len(labeled_files)} baseline folders"
            )

            # Recount total files in test set for accurate fileCount
            file_count = _count_test_set_files(test_set_id)

            # Build result message
            unlabeled_count = len(missing_baselines)
            last_add_result = None
            if by_key:
                last_add_result = _selected_documents_result(
                    len(files_to_copy),
                    unlabeled_count,
                    len(missing_keys),
                    len(already_members),
                )
            else:
                last_add_result = _pattern_result(
                    mode,
                    len(files_to_copy),
                    unlabeled_count,
                    len(already_members),
                    len(not_documents),
                )

            # Update test set record with completion status and file count
            _update_test_set_status(
                tracking_table,
                test_set_id,
                "COMPLETED",
                file_count=file_count,
                last_add_result=last_add_result,
            )

            logger.info(
                f"Test set {test_set_id} file copying completed successfully: {len(files_to_copy)} files (total: {file_count})"
            )
            # The queue page reads document summaries from DynamoDB; build them now,
            # so the set's first open is as fast as every later one.
            _build_summaries(test_set_id)

        except Exception as e:
            # The set's record is read back by the UI: a ValueError is a refusal
            # written for the user and is stored as written; anything else (an S3
            # or DynamoDB error, whose text names the role and the account) is
            # logged in full and stored as a request id.
            error_text = caller_error_text(
                e, operation="test set file copy", context=context
            )
            if "test_set_id" in locals() and "tracking_table" in locals():
                _update_test_set_status(
                    tracking_table,
                    test_set_id,
                    "FAILED",
                    error=error_text,
                    file_count=_recount_after_failure(test_set_id),
                )

    return {"statusCode": 200}


def _build_summaries(test_set_id):
    """Write every document's summary (HITLTable ``TSDOC#``) from its labels.

    Runs here, off the request path, because it reads each section's result.json:
    a queue page then needs one DynamoDB Query. Best-effort: a failure leaves the
    set ``BUILDING``, and the next reader requests the build again once it is stale.
    """
    table_name = os.environ.get("HITL_TABLE_NAME", "")
    if not table_name:
        return
    try:
        documents = summarize_test_set(s3, os.environ["TEST_SET_BUCKET"], test_set_id)
        store = TestSetDocStore(dynamodb.Table(table_name))
        count, reviewed = store.sync_set(test_set_id, documents)
        tracking = dynamodb.Table(os.environ["TRACKING_TABLE"])
        mark_summaries_ready(tracking, test_set_id, count, reviewed)
        store_assigned_count(tracking, store, test_set_id)
        logger.info(f"Summarized test set {test_set_id}: {count} documents")
    except Exception as e:  # noqa: BLE001 — the copy itself succeeded
        logger.error(f"Could not summarize test set {test_set_id}: {e}", exc_info=True)


_NOT_FOUND_CODES = frozenset({"404", "NoSuchKey", "NotFound"})


def _object_exists(bucket, key):
    """Whether ``key`` exists in ``bucket``. Only a not-found answer means no;
    any other error (throttling, access denied) propagates and fails the job."""
    try:
        s3.head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as e:
        if str(e.response.get("Error", {}).get("Code", "")) in _NOT_FOUND_CODES:
            return False
        raise


def _resolve_object_keys(bucket, object_keys):
    """Split the selected keys into those present in the bucket and those gone."""
    existing = []
    missing = []
    for key in object_keys:
        if _object_exists(bucket, key):
            existing.append(key)
        else:
            logger.warning(f"A selected document is no longer in {bucket}")
            missing.append(key)
    return existing, missing


def _split_existing_members(test_set_id, object_keys):
    """Split keys into new documents and ones already in the set.

    A document already in the set is never copied again: its baseline in the set
    may carry labels reviewed there, which a copy from the evaluation baseline
    bucket would overwrite.
    """
    test_set_bucket = os.environ["TEST_SET_BUCKET"]
    new = []
    members = []
    for key in object_keys:
        if _object_exists(test_set_bucket, f"{test_set_id}/input/{key}"):
            members.append(key)
        else:
            new.append(key)
    return new, members


#: The key suffix the test-set zip extractor's S3 notification on the TestSetBucket
#: filters on (``template.yaml``, ``TestSetZipExtractor``); a unit test holds the two
#: equal. Any object ending in it, written under a set's folder, starts the extractor.
ZIP_EXTRACTOR_SUFFIX = ".zip"


def _split_documents(matching_files):
    """Split a pattern's matches, from either bucket, into documents and archives.

    A pattern searches the whole bucket. A ``.zip`` copied into the set's ``input/``
    folder starts the test-set zip extractor, which reads it as an upload to the
    destination set: it either fails that set or unpacks the archive's contents
    into it. So archives are counted and left out. Nothing else is: the
    pipeline processes any other object it is given (including types the upload
    dialog does not offer, such as ``.webp``), and the by-key add has no filter.
    """
    documents = []
    archives = []
    for file_key in matching_files:
        if file_key.lower().endswith(ZIP_EXTRACTOR_SUFFIX):
            archives.append(file_key)
        else:
            documents.append(file_key)
    if archives:
        logger.info(f"{len(archives)} matches are .zip archives; leaving them out")
    return documents, archives


def _set_member_name(bucket_type, file_key):
    """The key a matched file lands under in the set's ``input/`` folder, as
    ``_copy_input_files_from_*`` writes it."""
    if bucket_type == "testset":
        path_parts = file_key.split("/")
        if len(path_parts) >= 3 and path_parts[1] == "input":
            return "/".join(path_parts[2:])
    return file_key


def _split_pattern_members(test_set_id, bucket_type, matching_files):
    """Split a pattern's matches into new documents and ones already in the set.

    One listing of the set's ``input/`` folder rather than a lookup per match, since
    a pattern can match thousands of files. See :func:`_split_existing_members`.
    """
    test_set_bucket = os.environ["TEST_SET_BUCKET"]
    prefix = f"{test_set_id}/input/"
    members = set()
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=test_set_bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            members.add(obj["Key"][len(prefix) :])
    new = []
    already = []
    for file_key in matching_files:
        if _set_member_name(bucket_type, file_key) in members:
            already.append(file_key)
        else:
            new.append(file_key)
    if already:
        logger.info(
            f"{len(already)} matches are already in the set; leaving them as they are"
        )
    return new, already


def _pattern_result(mode, added, unlabeled, already_members, not_documents=0):
    parts = []
    if unlabeled:
        parts.append(f"{unlabeled} unlabeled")
    if already_members:
        parts.append(f"{already_members} already in the set")
    if not_documents:
        parts.append(f"{not_documents} .zip archives left out")
    if not parts and mode != "append":
        return None
    action = "Added" if mode == "append" else "Created with"
    detail = f" ({', '.join(parts)})" if parts else ""
    return f"{action} {added} files{detail}"


def _selected_documents_result(added, unlabeled, not_found, already_members=0):
    parts = []
    if unlabeled:
        parts.append(f"{unlabeled} unlabeled")
    if not_found:
        parts.append(f"{not_found} not found")
    if already_members:
        parts.append(f"{already_members} already in the set")
    detail = f" ({', '.join(parts)})" if parts else ""
    return f"Added {added} files{detail}"


def _copy_input_files_from_input_bucket(test_set_id, files):
    """Copy input files from input bucket to test set bucket"""
    input_bucket = os.environ["INPUT_BUCKET"]
    test_set_bucket = os.environ["TEST_SET_BUCKET"]

    for file_key in files:
        dest_key = f"{test_set_id}/input/{file_key}"

        s3.copy_object(
            CopySource={"Bucket": input_bucket, "Key": file_key},
            Bucket=test_set_bucket,
            Key=dest_key,
        )

        logger.info(f"Copied input file: {file_key} -> {test_set_bucket}/{dest_key}")


def _copy_input_files_from_test_set_bucket(test_set_id, files):
    """Copy input files from test set bucket to new test set folder"""
    test_set_bucket = os.environ["TEST_SET_BUCKET"]

    for file_key in files:
        # Extract actual file path from test_set/input/file_path
        path_parts = file_key.split("/")
        if len(path_parts) >= 3 and path_parts[1] == "input":
            actual_file_path = "/".join(path_parts[2:])
            dest_key = f"{test_set_id}/input/{actual_file_path}"
        else:
            dest_key = f"{test_set_id}/input/{file_key}"

        s3.copy_object(
            CopySource={"Bucket": test_set_bucket, "Key": file_key},
            Bucket=test_set_bucket,
            Key=dest_key,
        )

        logger.info(f"Copied input file: {file_key} -> {test_set_bucket}/{dest_key}")


def _copy_baseline_from_baseline_bucket(test_set_id, files):
    """Copy baseline folders from baseline bucket to test set bucket"""
    baseline_bucket = os.environ["BASELINE_BUCKET"]
    test_set_bucket = os.environ["TEST_SET_BUCKET"]

    for file_key in files:
        baseline_prefix = f"{file_key}/"
        dest_prefix = f"{test_set_id}/baseline/{file_key}/"

        paginator = s3.get_paginator("list_objects_v2")
        pages = paginator.paginate(Bucket=baseline_bucket, Prefix=baseline_prefix)

        for page in pages:
            if "Contents" in page:
                for obj in page["Contents"]:
                    source_key = obj["Key"]
                    dest_key = source_key.replace(baseline_prefix, dest_prefix, 1)

                    s3.copy_object(
                        CopySource={"Bucket": baseline_bucket, "Key": source_key},
                        Bucket=test_set_bucket,
                        Key=dest_key,
                    )

                    logger.info(
                        f"Copied baseline file: {source_key} -> {test_set_bucket}/{dest_key}"
                    )


def _copy_baseline_from_testset(test_set_id, files):
    """Copy baseline files from testset bucket where baselines are in test_set/baseline/ path"""
    test_set_bucket = os.environ["TEST_SET_BUCKET"]

    for file_key in files:
        # Extract test set name and file name from path (format: test_set_name/input/file_name)
        path_parts = file_key.split("/")
        if len(path_parts) >= 3 and path_parts[1] == "input":
            source_test_set_name = path_parts[0]
            file_name = "/".join(path_parts[2:])  # Get full path after 'input/'

            # Source baseline path in testset bucket
            source_baseline_prefix = f"{source_test_set_name}/baseline/{file_name}/"
            # Destination baseline path
            dest_baseline_prefix = f"{test_set_id}/baseline/{file_name}/"

            # List all objects in the source baseline folder
            paginator = s3.get_paginator("list_objects_v2")
            pages = paginator.paginate(
                Bucket=test_set_bucket, Prefix=source_baseline_prefix
            )

            for page in pages:
                if "Contents" in page:
                    for obj in page["Contents"]:
                        source_key = obj["Key"]
                        # Replace the source baseline prefix with dest baseline prefix
                        dest_key = source_key.replace(
                            source_baseline_prefix, dest_baseline_prefix, 1
                        )

                        # Copy file
                        s3.copy_object(
                            CopySource={"Bucket": test_set_bucket, "Key": source_key},
                            Bucket=test_set_bucket,
                            Key=dest_key,
                        )

                        logger.info(
                            f"Copied testset baseline file: {source_key} -> {test_set_bucket}/{dest_key}"
                        )
        else:
            logger.warning(
                f"Unexpected file path format for testset baseline: {file_key}"
            )


def _recount_after_failure(test_set_id):
    """The set's file count from storage after a failed copy, or None if unreadable.

    A new set's stored count is the one its creator supplied, before the copy found
    what the pattern matches. A copy that fails (a pattern matching nothing, say)
    would otherwise leave that number on the set for good, and readers that size
    work by it would size it by a count nothing ever reconciled.
    """
    try:
        return _count_test_set_files(test_set_id)
    except Exception as e:  # noqa: BLE001 — the FAILED status must still be written
        logger.warning(f"Could not recount test set {test_set_id} after a failure: {e}")
        return None


def _count_test_set_files(test_set_id):
    """Count total input files in a test set by listing S3 objects"""
    test_set_bucket = os.environ["TEST_SET_BUCKET"]
    prefix = f"{test_set_id}/input/"
    count = 0

    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=test_set_bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            if not obj["Key"].endswith("/"):
                count += 1

    logger.info(f"Counted {count} total input files in test set {test_set_id}")
    return count


def _update_test_set_status(
    tracking_table,
    test_set_id,
    status,
    error=None,
    file_count=None,
    last_add_result=None,
):
    """Update test set status in tracking table"""
    table = dynamodb.Table(tracking_table)  # type: ignore

    try:
        # statusUpdatedAt is what makes an abandoned copy reapable: the host resolver
        # cannot otherwise tell a slow copy from one whose worker died.
        update_expression = "SET #status = :status, statusUpdatedAt = :now"
        expression_values = {
            ":status": status,
            ":now": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        expression_names = {"#status": "status"}

        if error:
            update_expression += ", #error = :error"
            expression_values[":error"] = error
            expression_names["#error"] = "error"

        if file_count is not None:
            update_expression += ", fileCount = :count"
            expression_values[":count"] = file_count

        # Never persisted. This message used to be stored on the record and rendered
        # by the test-set list, which made it immortal: dismissing the alert only
        # cleared client state, the next poll re-read the attribute, and nothing ever
        # deleted it — sets announced completed work from earlier sessions
        # indefinitely. The UI now detects the UPDATING -> COMPLETED transition and
        # shows one transient message, the same way synthetic-generation jobs report
        # completion. Logged for operators; always cleared so stale values from before
        # this change disappear the next time a set is touched.
        if last_add_result:
            logger.info(f"Test set {test_set_id}: {last_add_result}")
        # REMOVE contentSignature so the resolver's warm-container memo
        # (in `_reconcile_test_set_tracking_entry`) doesn't skip the next
        # reconcile via TTL match: our fileCount write invalidated whatever
        # signature was there, and the next reconcile needs to rebuild it.
        # Without this, a direct-S3 add landing right after the copier
        # completes could go unnoticed for up to the memo TTL.
        update_expression += " REMOVE lastAddResult, contentSignature"

        table.update_item(
            Key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
            UpdateExpression=update_expression,
            ExpressionAttributeNames=expression_names,
            ExpressionAttributeValues=expression_values,
        )

        logger.info(
            f"Updated test set {test_set_id} status to {status}"
            + (f" with {file_count} files" if file_count else "")
        )

    except Exception as e:
        logger.error(f"Failed to update test set status for {test_set_id}: {e}")  # nosec B608 - log message f-string, not a SQL query
