# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json
import logging
import os
from datetime import datetime, timezone

import boto3

from idp_common import document_scope
from idp_common.api_adapter import (
    caller_safe_error_message,
    caller_safe_error_summary,
)
from idp_common.docs_service import create_document_service
from idp_common.dynamodb.client import CONDITIONAL_CHECK_FAILED, DynamoDBError

# Import IDP Common modules
from idp_common.models import Status
from idp_common.testset_scope import is_direct_invoke
from idp_common.utils.log_sanitizer import sanitize_event_for_logging
from idp_common.utils.settings_helper import get_setting

logger = logging.getLogger()
logger.setLevel(os.environ.get('LOG_LEVEL', 'INFO'))

# Initialize AWS clients
sfn_client = boto3.client('stepfunctions')
_dynamodb = boto3.resource('dynamodb')
# Per-container cache of callers' configuration scopes (see config_scope).
_user_scope_cache = {}

# Initialize document service (uses AppSync by default)
# This function uses a document's status and never its pages, and it may not
# read a page list stored in S3 (idp_common.tracking_pages). So the service is
# told not to use S3: such a document is read without pages, and a write leaves
# the stored list as it is.
document_service = create_document_service(use_s3_page_lists=False)

# Review queues: aborting withdraws the document's review item (claim released,
# status object deleted). Built on first use; None when no table is configured.
_REVIEW_SERVICE_CACHE = {}


def _review_service():
    if "svc" not in _REVIEW_SERVICE_CACHE:
        if os.environ.get("HITL_TABLE_NAME"):
            from idp_common.review_queues.service import create_review_queue_service

            _REVIEW_SERVICE_CACHE["svc"] = create_review_queue_service()
        else:
            _REVIEW_SERVICE_CACHE["svc"] = None
    return _REVIEW_SERVICE_CACHE["svc"]


# Statuses that can be aborted (have active workflows or are waiting to start)
ABORTABLE_STATUSES = {
    # Held at the malware-scanning ingest gate, waiting for its GuardDuty verdict.
    # Like QUEUED there is no execution to stop and, unlike QUEUED, no message on
    # the queue yet: the verdict is what would send one. Writing ABORTED is the
    # whole abort, and the queue sender's verdict path treats an ABORTED row with
    # no recorded verdict as a deliberate outcome -- a clean verdict does not
    # admit it, and a refusing one is still applied (see handle_scan_result).
    Status.MALWARE_SCANNING,
    Status.QUEUED,
    Status.RUNNING,
    Status.PREPROCESSING,
    Status.OCR,
    Status.CLASSIFYING,
    Status.EXTRACTING,
    Status.ASSESSING,
    Status.POSTPROCESSING,
    # Policy rule validation runs between the assembly step and review routing.
    Status.RULE_VALIDATION_POLICY_CLASSIFICATION,
    Status.RULE_VALIDATION,
    Status.RULE_VALIDATION_ORCHESTRATOR,
    Status.HITL_IN_PROGRESS,
    Status.SUMMARIZING,
    Status.EVALUATING,
}


def _caller_in_groups(event, allowed):
    """Defense-in-depth RBAC check against the caller's Cognito groups.

    The schema restricts this field via @aws_cognito_user_pools(cognito_groups),
    but we also enforce the group server-side so the operation is never reachable
    by an unauthorized caller even if the schema directive is missing or
    misconfigured (e.g. the prior @aws_auth directive, which AppSync silently
    ignores on a multi-auth API).
    """
    groups = (event.get("identity") or {}).get("claims", {}).get("cognito:groups") or []
    if isinstance(groups, str):
        groups = [groups]
    return bool(set(allowed).intersection(groups))


def handler(event, context):
    """
    Lambda handler for aborting document workflows.

    This resolver handles the abortWorkflow GraphQL mutation, which allows users
    to cancel processing for one or more documents. For QUEUED documents, it marks
    them as ABORTED so the queue processor skips them. For documents with active
    workflows, it calls StopExecution on the Step Functions execution.
    """
    logger.info(f"Abort workflow resolver invoked with event: {json.dumps(sanitize_event_for_logging(event))}")

    try:
        # Defense-in-depth: abortWorkflow is an Admin+Author operation. Raise
        # (not return a 200 dict) so the dispatcher maps it to 403/Unauthorized.
        #
        # The one exception is an event with no identity at all, the repository's
        # marker for a service-to-service invoke gated by IAM on this function's
        # ARN (idp_common.testset_scope.is_direct_invoke) -- the same rule the
        # abortTestRuns resolver applies to itself. abortTestRuns invokes this
        # function to stop a test run's documents, and when it was itself invoked
        # directly (the SDK and CLI path) it has no Cognito identity to forward.
        # The REST route cannot produce that shape: the dispatcher rebuilds
        # `identity` from the authorizer's verified claims, so every event it
        # sends carries one, and an IAM caller handing the dispatcher a null
        # identity is refused by its group floor for this operation, which is
        # group-scoped. A caller able to invoke this function directly could
        # already put any identity it liked in the payload, so accepting a null
        # one grants it nothing.
        if not is_direct_invoke(event) and not _caller_in_groups(
            event, ("Admin", "Author")
        ):
            logger.warning(
                "Denied abortWorkflow: caller is not in the Admin or Author group"
            )
            raise PermissionError(
                "Unauthorized: abortWorkflow requires Admin or Author group"
            )

        # Extract arguments from GraphQL event
        args = event.get('arguments', {})
        object_keys = args.get('objectKeys', [])
        
        if not object_keys:
            logger.error("objectKeys is required but not provided")
            return {
                "success": False,
                "message": "objectKeys is required",
                "abortedCount": 0,
                "failedCount": 0,
                "errors": ["objectKeys is required"]
            }
        
        # A caller may abort only documents in their configuration scope, checked
        # for the whole selection before anything is stopped. A direct invoke
        # (abortTestRuns forwarding a test run's documents) carries no identity and
        # has already been admitted above on IAM; it has no scope to apply.
        if not is_direct_invoke(event):
            document_scope.require_document_scope(
                event,
                object_keys,
                users_table_name=os.environ.get('USERS_TABLE_NAME', ''),
                dynamodb=_dynamodb,
                tracking_table=lambda: _dynamodb.Table(os.environ['TRACKING_TABLE']),
                cache=_user_scope_cache,
            )

        logger.info(f"Aborting workflows for {len(object_keys)} documents")
        
        # Process each document
        aborted_count = 0
        failed_count = 0
        errors = []
        
        for object_key in object_keys:
            try:
                result = abort_document(object_key)
                if result['success']:
                    aborted_count += 1
                else:
                    failed_count += 1
                    errors.append(f"{object_key}: {result['error']}")
            except Exception as e:
                logger.error(f"Error aborting document {object_key}: {str(e)}", exc_info=True)
                failed_count += 1
                errors.append(f"{object_key}: {str(e)}")
        
        success = aborted_count > 0 or failed_count == 0
        message = f"Aborted {aborted_count} document(s)"
        if failed_count > 0:
            message += f", {failed_count} failed"
        
        logger.info(f"Abort workflow complete: {message}")
        
        return {
            "success": success,
            "message": message,
            "abortedCount": aborted_count,
            "failedCount": failed_count,
            "errors": errors if errors else None
        }
        
    except PermissionError:
        # RBAC denial must reach the dispatcher as 403; do not swallow into 200.
        raise
    except Exception as e:
        # The result is returned with HTTP 200, so the exception text would reach
        # the caller unfiltered; it is logged under the request id instead.
        message = caller_safe_error_message(
            e, operation="abortWorkflow", context=context, event=event
        )
        return {
            "success": False,
            "message": f"Error: {message}",
            "abortedCount": 0,
            "failedCount": len(object_keys) if object_keys else 0,
            "errors": [message]
        }


def _stop_execution(object_key, execution_arn):
    """Stop a document's Step Functions execution; failures are logged only."""
    try:
        # Validate execution ARN format - ensure it matches our stack's state machines
        state_machine_name = get_setting('StateMachineName')
        if state_machine_name:
            # Verify the execution ARN belongs to our state machine
            if f":{state_machine_name}:" not in execution_arn:
                logger.warning(f"Execution ARN {execution_arn} doesn't match expected state machine {state_machine_name}")

        logger.info(f"Stopping Step Functions execution: {execution_arn}")
        sfn_client.stop_execution(
            executionArn=execution_arn,
            cause="User requested abort via UI"
        )
        logger.info(f"Successfully stopped execution for {object_key}")
    except sfn_client.exceptions.ExecutionDoesNotExist:
        logger.warning(f"Execution {execution_arn} does not exist (may have already completed)")
    except Exception as e:
        # Log but continue - we still want to update the document status
        logger.warning(f"Could not stop execution for {object_key}: {str(e)}")


def abort_document(object_key):
    """
    Abort processing for a single document.
    
    Args:
        object_key: The document's object key (ID)
        
    Returns:
        Dict with 'success' boolean and optional 'error' message
    """
    logger.info(f"Aborting document: {object_key}")
    
    # Get current document state
    document = document_service.get_document(object_key)

    # A QUEUED document has no execution to stop: writing ABORTED is the whole
    # abort, and the queue processor declines to start a document that reads
    # ABORTED. That write is therefore made only if the document is STILL
    # QUEUED. If the processor started it after the read above, the write is
    # refused, the document is read again -- now with the execution it was
    # started as -- and stopped like any other running document, instead of
    # being marked ABORTED while it runs to completion (#1612). Twice at most:
    # a re-read that is QUEUED again has its write made conditional again, and
    # if that is refused too the document is reported as not aborted rather
    # than chased. A re-read that is running is stopped and written like any
    # running document, unconditionally, as before.
    #
    # A document held at the malware gate (MALWARE_SCANNING) is handled the same
    # way, with one more step available: its verdict can admit it to QUEUED and
    # the processor can then start it, both after the read above. So it gets one
    # extra attempt -- held, then queued, then running -- and each write is made
    # only if the status it was read in still holds.
    attempts = 3 if document and document.status == Status.MALWARE_SCANNING else 2
    for attempt in range(1, attempts + 1):
        if not document:
            return {"success": False, "error": "Document not found"}

        # Check if document can be aborted
        if document.status not in ABORTABLE_STATUSES:
            return {
                "success": False,
                "error": f"Cannot abort document with status {document.status.value}"
            }

        # Held or queued: nothing has started, so there is no execution to stop
        # and the ABORTED write must land only if nothing has started since.
        read_as_waiting = document.status in (Status.MALWARE_SCANNING, Status.QUEUED)
        read_status = document.status

        # For documents with active workflows, stop the Step Functions execution
        if not read_as_waiting and document.workflow_execution_arn:
            _stop_execution(object_key, document.workflow_execution_arn)

        # Write ABORTED onto the upload that was read, and nothing else. A
        # write-back of the document read above would also write back its
        # MalwareScanVersionId, and a same-key re-upload between the read and
        # the write would then be stamped ABORTED with the old upload's version
        # -- after which the old upload's verdict matches the row. So every
        # abort, running ones included, is a targeted write conditional on the
        # version read (and, for a waiting document, on the status read).
        read_version = document.malware_scan_version_id
        try:
            document_service.mark_aborted(
                object_key,
                malware_scan_version_id=read_version,
                expected_status=read_status if read_as_waiting else None,
                completion_time=datetime.now(timezone.utc).isoformat(),
            )
            logger.info(
                f"Document {object_key} status updated to ABORTED "
                f"(was {read_status.value})"
            )
            break
        except DynamoDBError as e:
            if e.error_code == CONDITIONAL_CHECK_FAILED:
                document = document_service.get_document(
                    object_key, consistent_read=True
                )
                if document is not None and (
                    document.malware_scan_version_id != read_version
                ):
                    # Another upload of the key replaced the one being aborted.
                    # It is not what the caller asked to abort; it goes through
                    # the gate on its own.
                    logger.warning(
                        f"Document {object_key} was re-uploaded while being "
                        "aborted; not aborting the new upload"
                    )
                    return {
                        "success": False,
                        "error": "Document was re-uploaded while being aborted; "
                        "abort it again if the new upload should be stopped too",
                    }
                if attempt < attempts:
                    logger.info(
                        f"Document {object_key} is no longer {read_status.value}; "
                        "re-reading it to abort it in its current state"
                    )
                    continue
                logger.error(
                    f"Document {object_key} changed again while being aborted"
                )
                return {
                    "success": False,
                    "error": "Document changed while being aborted; retry the abort",
                }
            logger.error(f"Failed to update document status: {str(e)}")
            return {
                "success": False,
                "error": f"Failed to update status: {caller_safe_error_summary(e)}",
            }
        except Exception as e:
            logger.error(f"Failed to update document status: {str(e)}", exc_info=True)
            return {
                "success": False,
                "error": f"Failed to update status: {caller_safe_error_summary(e)}",
            }

    # Withdraw a review in progress (idempotent; the tracker also withdraws when
    # an aborted finalize execution ends).
    review_service = _review_service()
    if review_service is not None:
        try:
            review_service.withdraw(object_key, "aborted")
        except Exception:
            logger.error("Failed to withdraw the review item on abort", exc_info=True)
    return {"success": True}