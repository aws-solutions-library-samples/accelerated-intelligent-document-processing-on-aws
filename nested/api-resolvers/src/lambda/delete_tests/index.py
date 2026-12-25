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


def _delete_reporting_rows(reporting_bucket, item, document_keys):
    """Delete the reporting objects that hold the rows of a run's documents.

    The objects are found by the names the reporting writer gives each document
    (``idp_common.reporting.document_objects``), so another run's objects are
    never selected. Raises on a failed delete, so the run record is kept and the
    deletion can be retried.
    """
    if not reporting_bucket or not document_keys:
        return
    created = _record_date(item.get("CreatedAt") or item.get("InitialEventTime"))
    completed = _record_date(item.get("CompletedAt"))
    today = datetime.datetime.now(datetime.timezone.utc).date()
    since = created - _REPORTING_WINDOW_MARGIN if created else None
    until = min(completed + _REPORTING_WINDOW_MARGIN, today) if completed else None
    result = delete_document_objects(
        reporting_s3, reporting_bucket, document_keys, since=since, until=until
    )
    logger.info(
        "Deleted %d reporting objects of test run %s (%d left unverified)",
        len(result.deleted),
        item.get("TestRunId") or item.get("PK"),
        len(result.unverified),
    )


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
        reporting_bucket = os.environ.get('REPORTING_BUCKET')
        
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

                # The run's rows in the reporting database, before its record:
                # a failure keeps the record, so the deletion can be retried.
                try:
                    _delete_reporting_rows(reporting_bucket, item, run_document_keys)
                except Exception as e:
                    logger.error(
                        f"Failed to delete the reporting rows of test run "
                        f"{test_run_id}; keeping the run: {e}"
                    )
                    continue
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
