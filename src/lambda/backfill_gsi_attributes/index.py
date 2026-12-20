# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
GSI Attribute Backfill Lambda - Worker for Step Functions Distributed Map.

Backfills ItemType and HITLPendingReview attributes on existing TrackingTable items
to populate the TypeDateIndex and HITLPendingReviewIndex GSIs.

Architecture:
- Invoked by Step Functions Distributed Map (one invocation per scan segment)
- Uses parallel scan with segment/totalSegments for efficient distribution
- Returns continuation token if approaching Lambda timeout (14 min safety margin)
- Step Functions handles retries, continuation, and result aggregation

Item Type Mapping (from PK prefix):
- doc#     → ItemType = "document"
- testrun# → ItemType = "testrun"  
- testset# → ItemType = "testset"
- list#    → skip (shard index entries, not needed in GSI)
- agent#   → skip (agent job entries)

The custom resource (``handler``, ``BackfillCustomResourceG2``) follows the
custom-resource contract (``idp_common.cfn.custom_resource``). A Delete removes
nothing in any stack status: the attributes it backfilled belong to the table's
rows. Its Create is adopt-or-create: the backfill keeps no completion marker of its
own, so the trigger now names each execution after the ``BackfillVersion`` it ran
(``backfill-v<version>-<time>``), and a Create (no previous properties, such as
the same resource under a new logical id) whose version already has a succeeded or
running execution skips the run. Executions started by earlier releases carry no
version in their name, so the first Create after such an upgrade still runs the
backfill once; the backfill itself is idempotent.
"""

import json
import logging
import os
import re
import time

import boto3
from botocore.exceptions import ClientError
from review_statuses import normalize_hitl_status

from idp_common.cfn import custom_resource
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

# PK prefix to ItemType mapping
PK_PREFIX_TO_ITEM_TYPE = {
    "doc#": "document",
    "testrun#": "testrun",
    "testset#": "testset",
}

# Safety margin before Lambda timeout (60 seconds)
TIMEOUT_SAFETY_MARGIN_MS = 60_000

# Batch size for conditional updates
UPDATE_BATCH_SIZE = 25


def lambda_handler(event, context):
    """
    Process one segment of the TrackingTable parallel scan.
    
    Input event:
    {
        "tableName": "stack-TrackingTable-xxx",
        "segment": 0,
        "totalSegments": 10,
        "exclusiveStartKey": null | {...},  // for continuation
        "dryRun": false
    }
    
    Output:
    {
        "segment": 0,
        "processed": 1500,
        "updated": 1200,
        "skipped": 300,
        "errors": 0,
        "continuation": null | {"exclusiveStartKey": {...}},
        "complete": true | false
    }
    """
    table_name = event["tableName"]
    segment = event["segment"]
    total_segments = event["totalSegments"]
    exclusive_start_key = event.get("exclusiveStartKey")
    dry_run = event.get("dryRun", False)

    logger.info(
        f"Starting backfill: segment={segment}/{total_segments}, "
        f"table={table_name}, continuation={'yes' if exclusive_start_key else 'no'}, "
        f"dryRun={dry_run}"
    )

    dynamodb = boto3.resource("dynamodb")
    table = dynamodb.Table(table_name)

    stats = {
        "segment": segment,
        "processed": 0,
        "updated": 0,
        "skipped": 0,
        "errors": 0,
        "continuation": None,
        "complete": False,
    }

    scan_kwargs = {
        "Segment": segment,
        "TotalSegments": total_segments,
        # Fetch attributes needed for ItemType, HITL status, and ConfidenceAlertCount backfill
        "ProjectionExpression": "PK, SK, #it, HITLTriggered, HITLCompleted, HITLStatus, HITLPendingReview, InitialEventTime, ConfidenceAlertCount, Sections, SubmissionSource, TestSetId",
        "ExpressionAttributeNames": {"#it": "ItemType"},
    }

    if exclusive_start_key:
        scan_kwargs["ExclusiveStartKey"] = exclusive_start_key

    run_exists = _test_run_verifier(table)

    while True:
        # Check if we're approaching Lambda timeout
        remaining_ms = context.get_remaining_time_in_millis()
        if remaining_ms < TIMEOUT_SAFETY_MARGIN_MS:
            logger.warning(
                f"Approaching timeout ({remaining_ms}ms remaining). "
                f"Returning continuation for segment {segment}. "
                f"Stats: {stats}"
            )
            # Return continuation token for Step Functions to resume
            stats["continuation"] = scan_kwargs.get("ExclusiveStartKey")
            return stats

        # Perform one page of the parallel scan
        try:
            response = table.scan(**scan_kwargs)
        except ClientError as e:
            logger.error(f"Scan error on segment {segment}: {e}")
            stats["errors"] += 1
            raise

        items = response.get("Items", [])
        logger.info(
            f"Segment {segment}: scanned {len(items)} items "
            f"(total processed so far: {stats['processed']})"
        )

        # Process each item
        for item in items:
            stats["processed"] += 1
            pk = item.get("PK", "")
            
            # Determine what updates are needed
            updates = _determine_updates(item, pk, run_exists, sk=item.get("SK"))
            
            if not updates:
                stats["skipped"] += 1
                continue

            if dry_run:
                stats["updated"] += 1
                continue

            # Apply the update
            try:
                _apply_update(table, item["PK"], item["SK"], updates)
                stats["updated"] += 1
            except ClientError as e:
                if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                    # Item was already updated (race condition with live traffic) - skip
                    stats["skipped"] += 1
                else:
                    logger.error(f"Update error for PK={pk}: {e}")
                    stats["errors"] += 1

        # Check for more pages
        last_key = response.get("LastEvaluatedKey")
        if last_key:
            scan_kwargs["ExclusiveStartKey"] = last_key
        else:
            # Segment complete
            stats["complete"] = True
            logger.info(f"Segment {segment} complete. Stats: {stats}")
            return stats

    return stats


#: ``SubmissionSource`` on a document the Test Studio copier submitted; the value
#: ``idp_common.testrun_documents`` defines, restated because this handler carries
#: no ``idp_common`` layer (a test pins the two together).
SUBMISSION_SOURCE_TEST_STUDIO = "test-studio"

_TEST_RUN_KEY_RE = re.compile(r"^doc#([^/]+-\d{8}-\d{6})/")


def _looks_like_test_run_document(pk, item, run_exists=None):
    """True when this document item was submitted by a test run.

    A TestSetId, or a SubmissionSource of ``test-studio``, is definitive when
    present: the same markers ``idp_common.testrun_documents.has_test_run_marker``
    reads, so a row is retyped exactly when the document APIs treat it as a test-run
    document. Another source (the PII anonymizer's redacted copies) is production
    work and is not retyped. For documents stored
    before those were recorded, the only signal is key shape
    ("<testSetId>-<YYYYMMDD>-<HHMMSS>/", written by the test file copier) — and a
    real upload can share it, since nothing stops a customer from organising a
    bucket into timestamped folders. Retyping one hides it from the Document List
    entirely, which is worse than leaving a legacy test document visible there, so
    the shape alone is not enough: ``run_exists`` must confirm the prefix names an
    actual test run. Without a verifier the document is left as it is.
    """
    if item.get("TestSetId") or item.get("SubmissionSource") == (
        SUBMISSION_SOURCE_TEST_STUDIO
    ):
        return True
    match = _TEST_RUN_KEY_RE.match(pk)
    if not match or run_exists is None:
        return False
    return bool(run_exists(match.group(1)))


def _test_run_verifier(table):
    """Confirm a run id has a test-run record, memoised across the segment.

    One run covers many documents, so this is a handful of reads per scan rather
    than one per item.
    """
    seen = {}

    def exists(run_id):
        if run_id not in seen:
            try:
                seen[run_id] = "Item" in table.get_item(
                    Key={"PK": f"testrun#{run_id}", "SK": "metadata"},
                    ProjectionExpression="PK",
                )
            except ClientError as e:
                logger.warning(f"Could not verify test run '{run_id}': {e}")
                seen[run_id] = False
        return seen[run_id]

    return exists


def _status_rules_out_pending(hitl_status):
    """True when a stored HITLStatus means the document is not awaiting legacy review.

    That is a finished legacy review (completed or skipped), or any status a review
    queue writes: ``complete`` and ``rejected`` end a queue review, and a document
    still ``in_review`` is worked from its queue item. The live writer
    (``DocumentDynamoDBService``) keeps HITLPendingReview only for the legacy
    pending statuses and removes it for every queue status, so the backfill must not
    put it back (#1568).

    ``COMPLETED`` is the one finished spelling a real writer stored that the
    exact-match normaliser does not know: the earlier SageMaker A2I flow wrote it,
    and retained rows may still carry it.
    """
    view = normalize_hitl_status(hitl_status)
    return (
        view.queue_managed
        or view.kind in ("complete", "skipped")
        or hitl_status == "COMPLETED"
    )


def _determine_updates(item, pk, run_exists=None, sk="none"):
    """
    Determine which attributes need to be set on this item.
    Returns a dict of {attribute_name: value} or empty dict if no updates needed.

    In a ``doc#`` partition only the document row (``SK = "none"``) is a document:
    the run (``run#``), attribute lookup (``attr#``) and history (``hist#``) items
    beside it must never gain ``ItemType`` or ``ConfidenceAlertCount``, which would
    put them on the document-list GSI.
    """
    if pk.startswith("doc#") and sk != "none":
        return {}
    updates = {}
    
    # 1. Check if ItemType needs to be set
    if "ItemType" not in item:
        for prefix, item_type in PK_PREFIX_TO_ITEM_TYPE.items():
            if pk.startswith(prefix):
                updates["ItemType"] = item_type
                break
        # If PK doesn't match any known prefix (e.g., list#, agent#), skip ItemType

    # 1b. Retype test-run submissions: without this they carry ItemType="document"
    # and show up in the Document List alongside real uploads.
    if item.get("ItemType") == "document" or updates.get("ItemType") == "document":
        if _looks_like_test_run_document(pk, item, run_exists):
            updates["ItemType"] = "test-document"

    # 2. Check if HITLPendingReview needs to be set (only for documents)
    if pk.startswith("doc#") and "HITLPendingReview" not in item:
        hitl_triggered = item.get("HITLTriggered")
        hitl_completed = item.get("HITLCompleted")
        hitl_status = item.get("HITLStatus", "")

        # Set HITLPendingReview if:
        # - HITL was triggered (True or "true")
        # - HITL is not completed
        # - Status does not say the review is finished or queue-managed
        is_triggered = hitl_triggered in (True, "true", "True")
        is_completed = hitl_completed in (True, "true", "True")

        if is_triggered and not is_completed and not _status_rules_out_pending(hitl_status):
            updates["HITLPendingReview"] = "true"

    # 3. For testrun# items, ensure InitialEventTime is set from CreatedAt
    # (testrun items use CreatedAt, but the GSI sorts by InitialEventTime)
    if pk.startswith("testrun#") and "InitialEventTime" not in item:
        # We need to fetch CreatedAt from the full item
        updates["_needs_created_at_copy"] = True

    # 4. Compute ConfidenceAlertCount from Sections for documents that don't have it,
    # or that have it incorrectly set to 0 while sections have alerts (repair from
    # serialization bug where downstream steps overwrote the correct value with 0)
    if pk.startswith("doc#"):
        existing_count = item.get("ConfidenceAlertCount")
        sections = item.get("Sections", []) or []
        computed_count = sum(
            len(section.get("ConfidenceThresholdAlerts", []) or [])
            for section in sections
        )
        if existing_count is None or (existing_count == 0 and computed_count > 0):
            updates["ConfidenceAlertCount"] = computed_count

    return updates


def _apply_update(table, pk, sk, updates):
    """
    Apply attribute updates to a single item with conditional check.
    Uses a condition to ensure idempotency.
    """
    # Handle the special case where we need CreatedAt → InitialEventTime copy
    needs_created_at = updates.pop("_needs_created_at_copy", False)
    
    if needs_created_at:
        # Fetch the full item to get CreatedAt
        try:
            response = table.get_item(
                Key={"PK": pk, "SK": sk},
                ProjectionExpression="CreatedAt"
            )
            created_at = response.get("Item", {}).get("CreatedAt")
            if created_at:
                updates["InitialEventTime"] = created_at
        except ClientError:
            pass  # Skip this field if we can't read it

    if not updates:
        return

    # Build the update expression
    set_parts = []
    expr_names = {}
    expr_values = {}

    for i, (attr_name, attr_value) in enumerate(updates.items()):
        placeholder_name = f"#attr{i}"
        placeholder_value = f":val{i}"
        set_parts.append(f"{placeholder_name} = {placeholder_value}")
        expr_names[placeholder_name] = attr_name
        expr_values[placeholder_value] = attr_value

    update_expression = "SET " + ", ".join(set_parts)  # nosemgrep: python.aws-lambda.security.tainted-sql-string.tainted-sql-string - DynamoDB UpdateExpression, not SQL; values parameterised via ExpressionAttributeValues

    # Build condition: at least one of the attributes doesn't exist yet OR
    # ConfidenceAlertCount is 0 (repair case for serialization bug).
    # This ensures idempotency while allowing repair of incorrect 0 values.
    condition_parts = []
    for i, attr_name in enumerate(updates.keys()):
        if attr_name == "ConfidenceAlertCount":
            # Allow overwrite when attribute doesn't exist OR is incorrectly 0
            condition_parts.append(
                f"(attribute_not_exists(#attr{i}) OR #attr{i} = :zero)"
            )
            expr_values[":zero"] = 0
        elif attr_name == "ItemType" and attr_value == "test-document":
            # Retyping deliberately overwrites an existing "document" value, so
            # attribute_not_exists alone would reject it. Still idempotent: the
            # condition fails once the value is already "test-document".
            condition_parts.append(
                f"(attribute_not_exists(#attr{i}) OR #attr{i} = :legacy_doc_type)"
            )
            expr_values[":legacy_doc_type"] = "document"
        else:
            condition_parts.append(f"attribute_not_exists(#attr{i})")
    condition_expression = " OR ".join(condition_parts)

    table.update_item(
        Key={"PK": pk, "SK": sk},
        UpdateExpression=update_expression,
        ConditionExpression=condition_expression,
        ExpressionAttributeNames=expr_names,
        ExpressionAttributeValues=expr_values,
    )


#: The states an execution counts as having done (or doing) a version's backfill in.
_DONE_STATUSES = ("SUCCEEDED", "RUNNING")
#: How many pages of executions a Create reads before giving up and running anyway.
_MAX_EXECUTION_PAGES = 5


def execution_prefix(version):
    """``backfill-v<version>-`` with only the characters an execution name allows."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", str(version))
    return f"backfill-v{safe}-"


def version_already_backfilled(sfn_client, state_machine_arn, version):
    """The name of a succeeded or running execution at ``version``, or None.

    Best effort: an unreadable history reads as "not done", so the backfill runs.
    """
    prefix = execution_prefix(version)
    try:
        pages = sfn_client.get_paginator("list_executions").paginate(
            stateMachineArn=state_machine_arn
        )
        for number, page in enumerate(pages):
            for execution in page.get("executions", []):
                if execution.get("name", "").startswith(prefix) and execution.get(
                    "status"
                ) in _DONE_STATUSES:
                    return execution["name"]
            if number + 1 >= _MAX_EXECUTION_PAGES:
                break
    except Exception as e:  # noqa: BLE001 - the history is only a shortcut
        logger.warning(f"Could not read the backfill's execution history: {e}")
    return None


def handler(event, context):
    """CloudFormation Custom Resource handler for triggering backfill."""
    logger.info(
        f"Custom Resource event: {json.dumps(sanitize_event_for_logging(event))}"
    )
    return custom_resource.run(event, context, create=trigger, remove_created=None)


def _done(data, reason):
    return custom_resource.Created(data=data, reason=reason)


def trigger(request):
    """Create and Update: start the backfill state machine when it is needed.

    Never fails the stack: an error is reported as ``BackfillStatus: ERROR``, and
    the backfill can be retried manually.
    """
    try:
        table_name = request.properties["TrackingTableName"]
        state_machine_arn = request.properties["BackfillStateMachineArn"]
        total_segments = int(request.properties.get("TotalSegments", "10"))
        version = str(request.properties.get("BackfillVersion", ""))
        sfn_client = boto3.client("stepfunctions")

        # Adopt-or-create: a Create (no previous properties) at a version that
        # already ran, or is running, has nothing to start.
        if request.request_type == "Create":
            done = version_already_backfilled(sfn_client, state_machine_arn, version)
            if done:
                logger.info(f"BackfillVersion {version} already ran as {done}")
                return custom_resource.Created(
                    data={"BackfillStatus": "ALREADY_DONE", "ExecutionName": done},
                    reason=f"Backfill {version} already ran ({done})",
                    adopted=True,
                )

        # Quick check: sample one item to see if ItemType already exists
        dynamodb = boto3.resource("dynamodb")
        table = dynamodb.Table(table_name)

        # Scan for one doc# item to check which attributes need backfilling.
        # filtered-scan-ok: a deliberate one-item SAMPLE, not a search for a
        # specific row — any doc# item answers "has the backfill already run?",
        # and the state machine re-checks per segment. Paginating here would just
        # cost a full table scan to learn the same thing.
        response = table.scan(
            FilterExpression="begins_with(PK, :prefix)",  # nosemgrep: python.aws-lambda.security.tainted-sql-string.tainted-sql-string - DynamoDB FilterExpression with hardcoded value, not SQL
            ExpressionAttributeValues={":prefix": "doc#"},
            Limit=1,
            ProjectionExpression="PK, ItemType, ConfidenceAlertCount",
        )

        items = response.get("Items", [])
        if not items:
            logger.info("No items found in table - new stack, no backfill needed")
            return _done(
                {"BackfillStatus": "SKIPPED", "Reason": "Empty table"},
                "No items to backfill",
            )

        # Check if the sampled item already has all required attributes
        sample_item = items[0]
        has_item_type = "ItemType" in sample_item
        has_confidence_count = "ConfidenceAlertCount" in sample_item

        # A one-item sample can only answer "is an attribute missing?", never "is
        # an attribute's VALUE now wrong?". The retype pass is the second kind: a
        # legacy test-run document already carries ItemType="document", so it looks
        # complete here while being exactly the row that needs rewriting — and the
        # stacks holding those rows are precisely the ones that ran an earlier
        # backfill and would be skipped. So a changed BackfillVersion starts the
        # run unconditionally; the sample only short-circuits when this resource's
        # properties are unchanged (a no-op stack update re-invoking Create).
        old_version = str(request.old_properties.get("BackfillVersion", ""))
        version_changed = version != old_version
        if has_item_type and has_confidence_count and not version_changed:
            logger.info(
                "Sample item already has ItemType and ConfidenceAlertCount and "
                f"BackfillVersion is unchanged ({version}) - nothing to do"
            )
            return _done(
                {"BackfillStatus": "ALREADY_DONE", "Reason": "All GSI attributes present"},
                "Backfill already complete",
            )

        logger.info(
            f"Backfill needed: ItemType={'present' if has_item_type else 'MISSING'}, "
            f"ConfidenceAlertCount={'present' if has_confidence_count else 'MISSING'}, "
            f"BackfillVersion={old_version or '(none)'} -> {version}"
        )

        # Start the backfill state machine
        execution_input = {
            "tableName": table_name,
            "totalSegments": total_segments,
        }

        execution_name = f"{execution_prefix(version)}{int(time.time())}"
        sfn_client.start_execution(
            stateMachineArn=state_machine_arn,
            name=execution_name,
            input=json.dumps(execution_input),
        )

        logger.info(f"Started backfill state machine: {execution_name}")
        return _done(
            {
                "BackfillStatus": "STARTED",
                "ExecutionName": execution_name,
                "TotalSegments": str(total_segments),
            },
            f"Backfill started: {execution_name}",
        )

    except Exception as e:
        logger.error(f"Error in custom resource handler: {e}")
        # Don't fail the stack update - backfill can be retried manually
        return _done(
            {"BackfillStatus": "ERROR", "Error": str(e)},
            f"Backfill error (non-blocking): {str(e)}",
        )
