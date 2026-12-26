"""
Lambda function to delete test runs and their associated data.
"""

import datetime
import json
import logging
import os

import boto3
from botocore.exceptions import ClientError

from idp_common import document_scope
from idp_common.cognito_groups import groups_from_claim
from idp_common.reporting.document_objects import (
    delete_document_objects,
    reporting_s3_client,
)

# Configure logging
logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

dynamodb = boto3.resource('dynamodb')
lambda_client = boto3.client('lambda')
s3 = boto3.client('s3')
# Adaptive retries for listing the reporting bucket, which can be large.
reporting_s3 = reporting_s3_client()

# Per-container cache of callers' configuration scopes (see config_scope).
_user_scope_cache: dict = {}

# A run's reporting rows are dated by when its documents were processed, so the
# reporting bucket's date partitions are listed from the day before the run was
# created to the day after it completed (or today, for a run that has not).
_REPORTING_WINDOW_MARGIN = datetime.timedelta(days=1)


def _record_date(value):
    """The UTC date of an ISO-8601 timestamp on a run record, or None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is not None:
        moment = moment.astimezone(datetime.timezone.utc)
    return moment.date()


#: The async self-invocation that deletes deleted runs' reporting rows.
_REPORTING_OPERATION = "delete_reporting_rows"

#: Document keys per async invocation, which keeps each payload well inside
#: Lambda's limit for an asynchronous invoke.
_REPORTING_KEYS_PER_INVOKE = 500


def _reporting_window(item):
    """``(since, until)`` ISO dates of the partitions a run's rows can be in."""
    created = _record_date(item.get("CreatedAt") or item.get("InitialEventTime"))
    # An aborted run's CompletedAt is the abort, and documents already in flight
    # go on writing rows after it, so its window has no upper bound.
    completed = (
        None
        if item.get("Status") == "ABORTED"
        else _record_date(item.get("CompletedAt"))
    )
    today = datetime.datetime.now(datetime.timezone.utc).date()
    since = created - _REPORTING_WINDOW_MARGIN if created else None
    until = min(completed + _REPORTING_WINDOW_MARGIN, today) if completed else None
    return (
        since.isoformat() if since else None,
        until.isoformat() if until else None,
    )


def _queue_reporting_cleanup(event, test_run_id, item, document_keys):
    """Ask this function, asynchronously, to delete a deleted run's reporting rows.

    Asynchronous because listing the reporting bucket can outlast the API's read
    window. A failed request is logged rather than raised: the run is already
    deleted, and ``idp-cli clean-test-run-reporting`` removes rows a deleted run
    left behind.
    """
    function_name = os.environ.get("AWS_LAMBDA_FUNCTION_NAME")
    if not (os.environ.get("REPORTING_BUCKET") and function_name and document_keys):
        return
    since, until = _reporting_window(item)
    for start in range(0, len(document_keys), _REPORTING_KEYS_PER_INVOKE):
        try:
            lambda_client.invoke(
                FunctionName=function_name,
                InvocationType="Event",
                Payload=json.dumps(
                    {
                        "async_operation": _REPORTING_OPERATION,
                        "identity": event.get("identity"),
                        "testRunId": test_run_id,
                        "documentKeys": document_keys[
                            start : start + _REPORTING_KEYS_PER_INVOKE
                        ],
                        "since": since,
                        "until": until,
                    }
                ),
            )
        except Exception as e:
            logger.error(
                f"Could not queue the deletion of test run {test_run_id}'s "
                f"reporting rows: {e}"
            )
            return


def _run_reporting_cleanup(event):
    """Delete the reporting objects of a deleted run's documents.

    The objects are found by the names the reporting writer gives each document
    (``idp_common.reporting.document_objects``), so another run's objects are
    never selected. Only for a run whose record is gone, so a request naming a
    run that still exists deletes nothing; and only for an Admin or Author, the
    callers ``deleteTests`` serves. A failure raises, so Lambda retries the
    asynchronous invocation.
    """
    if not _caller_in_groups(event, ("Admin", "Author")):
        raise PermissionError(
            "Unauthorized: deleteTests requires Admin or Author group"
        )
    test_run_id = str(event.get("testRunId") or "")
    reporting_bucket = os.environ.get("REPORTING_BUCKET")
    prefix = f"{test_run_id}/"
    keys = [
        str(key)
        for key in event.get("documentKeys") or []
        if str(key).startswith(prefix) and len(str(key)) > len(prefix)
    ]
    if not (test_run_id and reporting_bucket and keys):
        return {"deleted": 0, "unverified": 0}
    table = dynamodb.Table(os.environ.get("TRACKING_TABLE_NAME"))  # type: ignore[attr-defined]
    if "Item" in table.get_item(
        Key={"PK": f"testrun#{test_run_id}", "SK": "metadata"},
        ProjectionExpression="PK",
        ConsistentRead=True,
    ):
        logger.warning(
            f"Not deleting the reporting rows of test run {test_run_id}: the run "
            "still exists"
        )
        return {"deleted": 0, "unverified": 0}
    since = event.get("since")
    until = event.get("until")
    result = delete_document_objects(
        reporting_s3,
        reporting_bucket,
        keys,
        since=datetime.date.fromisoformat(since) if since else None,
        until=datetime.date.fromisoformat(until) if until else None,
    )
    logger.info(
        "Deleted %d reporting objects of test run %s (%d left unverified)",
        len(result.deleted),
        test_run_id,
        len(result.unverified),
    )
    return {"deleted": len(result.deleted), "unverified": len(result.unverified)}


def _caller_in_groups(event, allowed):
    """Defense-in-depth RBAC check against the caller's Cognito groups.

    The schema restricts this field via @aws_cognito_user_pools(cognito_groups),
    but we also enforce the group server-side so the operation is never reachable
    by an unauthorized caller even if the schema directive is missing or
    misconfigured (e.g. the prior @aws_auth directive, which AppSync silently
    ignores on a multi-auth API).
    """
    groups = groups_from_claim(
        (event.get("identity") or {}).get("claims", {}).get("cognito:groups")
    )
    return bool(set(allowed).intersection(groups))


def lambda_handler(event, context):
    """
    Delete test runs by removing tracking metadata and calling document delete for all documents.
    """
    if event.get("async_operation") == _REPORTING_OPERATION:
        return _run_reporting_cleanup(event)
    try:
        # Defense-in-depth: deleteTests is an Admin+Author operation.
        if not _caller_in_groups(event, ("Admin", "Author")):
            raise PermissionError(
                "Unauthorized: deleteTests requires Admin or Author group"
            )

        test_run_ids = event['arguments']['testRunIds']
        logger.info(f"Deleting test runs: {test_run_ids}")
        
        tracking_table_name = os.environ.get('TRACKING_TABLE_NAME')
        delete_document_function_name = os.environ.get('DELETE_DOCUMENT_FUNCTION_NAME')
        baseline_bucket = os.environ.get('BASELINE_BUCKET')
        
        tracking_table = dynamodb.Table(tracking_table_name)  # type: ignore[attr-defined]

        # The caller's configuration scope, applied to every named run before any
        # of them is deleted, as the other test-run operations do: a run is scoped
        # by the profile it ran under. A run that is missing or out of scope
        # refuses the whole request with one message.
        scope = document_scope.resolve_caller_scope(
            document_scope.caller_claims(event),
            users_table_name=os.environ.get("USERS_TABLE_NAME", ""),
            dynamodb=dynamodb,
            cache=_user_scope_cache,
        )
        document_scope.assert_test_runs_in_scope(
            scope, test_run_ids, tracking_table=tracking_table
        )

        all_document_keys = []
        deleted_count = 0
        
        # Collect all document keys from all test runs
        for test_run_id in test_run_ids:
            try:
                response = tracking_table.get_item(
                    Key={'PK': f"testrun#{test_run_id}", 'SK': "metadata"}
                )
                
                if 'Item' not in response:
                    logger.warning(f"Test run {test_run_id} not found")
                    continue
                
                item = response['Item']
                
                # Extract object keys from Files list
                run_document_keys = [
                    f"{test_run_id}/{file_name}"
                    for file_name in (item.get('Files') or [])
                ]

                all_document_keys.extend(run_document_keys)
                
                # Delete baseline bucket files for this test run
                if baseline_bucket:
                    _delete_baseline_files(baseline_bucket, test_run_id)
                
                # Delete test run metadata
                tracking_table.delete_item(
                    Key={'PK': f"testrun#{test_run_id}", 'SK': "metadata"}
                )
                
                deleted_count += 1
                logger.info(f"Successfully deleted test run {test_run_id} metadata")

                # Its documents' rows in the reporting database, once the record
                # is gone (the cleanup refuses a run that still exists).
                _queue_reporting_cleanup(event, test_run_id, item, run_document_keys)
                
            except ClientError as e:
                logger.error(f"Failed to delete test run {test_run_id}: {e}")
                continue
        
        # Delete all documents in one call.
        #
        # The caller's identity MUST be forwarded: deleteDocument enforces
        # Admin/Author server-side (delete_document_resolver._caller_in_groups),
        # so an invoke without it is rejected with PermissionError. Because this
        # is an asynchronous InvocationType='Event' invoke, that rejection is
        # invisible here -- deleteTests would still return True while every
        # document silently leaked. Forwarding the identity we have already
        # authorized above keeps the downstream check meaningful (it re-verifies
        # the same Admin/Author membership) rather than bypassing it.
        if all_document_keys:
            lambda_client.invoke(
                FunctionName=delete_document_function_name,
                InvocationType='Event',
                Payload=json.dumps({
                    'identity': event.get('identity'),
                    'arguments': {'objectKeys': all_document_keys}
                })
            )
            logger.info(f"Invoked document delete for {len(all_document_keys)} total documents")
        
        return deleted_count > 0
        
    except Exception as e:
        logger.error(f"Error deleting test runs: {e}")
        raise e

def _delete_baseline_files(baseline_bucket, test_run_id):
    """Delete all baseline files for the test run"""
    try:
        # List all objects with the test run prefix
        paginator = s3.get_paginator('list_objects_v2')
        objects_to_delete = []
        
        for page in paginator.paginate(Bucket=baseline_bucket, Prefix=f"{test_run_id}/"):
            if 'Contents' in page:
                for obj in page['Contents']:
                    objects_to_delete.append({'Key': obj['Key']})
        
        # Delete objects in batches (S3 delete_objects supports up to 1000 objects per call)
        if objects_to_delete:
            for i in range(0, len(objects_to_delete), 1000):
                batch = objects_to_delete[i:i+1000]
                s3.delete_objects(
                    Bucket=baseline_bucket,
                    Delete={'Objects': batch}
                )
            logger.info(f"Deleted {len(objects_to_delete)} baseline files for test run {test_run_id}")
        else:
            logger.info(f"No baseline files found for test run {test_run_id}")
            
    except Exception as e:
        logger.error(f"Failed to delete baseline files for test run {test_run_id}: {e}")
        # Don't raise - continue with other cleanup
