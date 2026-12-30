# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0


import boto3
import json
import os
from datetime import datetime, timezone
from decimal import Decimal
from log_sanitizer import sanitize_event_for_logging
from review_statuses import ReviewResult, ReviewStatus
import logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
logging.getLogger('idp_common.bedrock.client').setLevel(os.environ.get("BEDROCK_LOG_LEVEL", os.environ.get("LOG_LEVEL", "INFO")))
# Get LOG_LEVEL from environment variable with INFO as default

def calculate_durations(timestamps):
    # Callers pass every key, with None for a stage not reached yet (a refused
    # document never starts a workflow), so test the values, not key presence.
    try:
        durations = {}
        if timestamps.get('QueuedTime') and timestamps.get('WorkflowStartTime'):
            queue_time = (datetime.fromisoformat(timestamps['WorkflowStartTime']) - 
                         datetime.fromisoformat(timestamps['QueuedTime'])).total_seconds() * 1000
            durations['queue'] = int(queue_time)
            
        if timestamps.get('WorkflowStartTime') and timestamps.get('CompletionTime'):
            processing_time = (datetime.fromisoformat(timestamps['CompletionTime']) - 
                             datetime.fromisoformat(timestamps['WorkflowStartTime'])).total_seconds() * 1000
            durations['processing'] = int(processing_time)
            
        if timestamps.get('InitialEventTime') and timestamps.get('CompletionTime'):
            total_time = (datetime.fromisoformat(timestamps['CompletionTime']) - 
                         datetime.fromisoformat(timestamps['InitialEventTime'])).total_seconds() * 1000
            durations['total'] = int(total_time)
            
        return durations
    except Exception as e:
        logger.error(f"Error calculating durations: {e}", exc_info=True)
        return {}

#: The consumer-facing review statuses. This function carries no idp_common layer,
#: so it reads them from review_statuses.py, a verbatim copy of
#: idp_common/review_queues/statuses.py kept in step by
#: test_review_modules_vendored.py.
REVIEW_STATUS_VALUES = tuple(s.value for s in ReviewStatus)


def _plain(value):
    """A tracking attribute as JSON carries it.

    DynamoDB returns every number as a Decimal: a whole one becomes an int, any
    other a float, at any depth of a map or a list.
    """
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {key: _plain(entry) for key, entry in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(entry) for entry in value]
    return value


def review_info(item):
    """The document's review-queue status, or None when it was never routed.

    Reads the tracking attributes the review queues write
    (idp_common.review_queues.statuses.TRACKING_REVIEW_ATTRIBUTES).
    """
    status = item.get('HITLStatus')
    if status not in REVIEW_STATUS_VALUES:
        return None
    return {
        'status': status,
        'queue': item.get('ReviewQueue'),
        # The queue's name, and the routing rule that placed the document, as
        # the tracker writes it: {tableId, ruleId, ruleLabel, reason,
        # policyFailures: [{ruleId, policy, name, reason, pages}],
        # policyFailureCount}. reason is what the reviewer reads; a row written
        # before routing rules had a reason holds the first three keys only.
        # None for a document no rule placed. The map passes through as it is
        # stored, with its numbers (pages, policyFailureCount) as JSON numbers.
        'queueName': item.get('ReviewQueueName'),
        'routedBy': _plain(item.get('ReviewRoutedBy')),
        'cycleId': item.get('ReviewCycleId'),
        'statusUri': item.get('ReviewStatusUri'),
        'reviewedBy': item.get('HITLReviewedBy'),
        'reviewedAt': item.get('ReviewDisposedAt'),
        # The latest review result, without its note (the note is in the status
        # object only). A row rejected before review results has no
        # ReviewResult: its ReviewRejectReason is read as the reason.
        **_latest_result(item, status),
    }


def _latest_result(item, status):
    result = item.get('ReviewResult')
    if not result and status == ReviewStatus.REJECTED.value:
        return {
            'reviewResult': ReviewResult.REJECTED.value,
            'reviewReason': item.get('ReviewRejectReason'),
            'reviewReasonLabel': item.get('ReviewRejectReason'),
            'reviewTarget': None,
        }
    return {
        'reviewResult': result,
        'reviewReason': item.get('ReviewReason'),
        'reviewReasonLabel': item.get('ReviewReasonLabel'),
        'reviewTarget': item.get('ReviewTarget'),
    }


def _native(value):
    """DynamoDB Decimals as int/float, so the response is JSON-serialisable."""
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    if isinstance(value, list):
        return [_native(v) for v in value]
    if isinstance(value, dict):
        return {k: _native(v) for k, v in value.items()}
    return value


def document_attributes(item):
    """The caller-supplied attributes snapshotted at intake (#1851), or None."""
    stored = item.get('DocumentAttributes')
    if not isinstance(stored, dict) or not stored:
        return None
    return _native(stored)


def routing_failure(item):
    """Why a routing table, or the run a routing rule asked for, failed the
    document, or None.

    The routing step puts it on the row as a document-level processing issue of
    stage ``routing`` and severity ``error`` (``routing_table_failed``,
    ``routing_rerun_refused``), because the run's own failure is only in the
    execution. The latest one is the reason.
    """
    issues = item.get('ProcessingIssues')
    for issue in reversed(issues if isinstance(issues, list) else []):
        if (
            isinstance(issue, dict)
            and issue.get('stage') == 'routing'
            and issue.get('severity') == 'error'
            and issue.get('message')
        ):
            return issue['message']
    return None


def get_document_status(object_key, status_only=False):
    """
    Get status for a single document
    
    Args:
        object_key: Document object key
        status_only: If True, return status + timing (no Step Functions details)
    
    Returns:
        Dictionary with document status
    """
    dynamodb = boto3.resource('dynamodb')
    tracking_table = dynamodb.Table(os.environ['TRACKING_TABLE'])
    
    try:
        PK = f"doc#{object_key}"
        response = tracking_table.get_item(
            Key={'PK': PK, 'SK': "none"},
            ConsistentRead=True
        )
        
        if 'Item' not in response:
            return {'object_key': object_key, 'status': 'NOT_FOUND'}
            
        item = response['Item']
        
        # Always include status and timing
        timestamps = {
            'InitialEventTime': item.get('InitialEventTime'),
            'QueuedTime': item.get('QueuedTime'),
            'WorkflowStartTime': item.get('WorkflowStartTime'),
            'CompletionTime': item.get('CompletionTime')
        }
        
        result = {
            'object_key': object_key,
            'status': item.get('ObjectStatus', 'UNKNOWN'),
            'timing': {
                'timestamps': timestamps,
                'elapsed': calculate_durations(timestamps)
            },
            'review': review_info(item),
        }

        # Only when the document has any, so a response for a document uploaded
        # without attributes is unchanged.
        attributes = document_attributes(item)
        if attributes:
            result['attributes'] = attributes

        # A document refused at ingest (for example, outside every tenant's
        # prefixes under strict tenant isolation) never starts a workflow, so the
        # refusal reason on the tracking record is the only explanation there is.
        # Return it as `error`, the field callers read, rather than leaving them to
        # report an unexplained failure.
        refusal = item.get('ConfigAssignmentError')
        if refusal:
            result['error'] = refusal
            result['failed_step'] = 'QueueSender'
        elif result['status'] == 'FAILED':
            # Likewise a document a routing table stopped: the reason is on the
            # row as a processing issue, and otherwise only in the execution.
            reason = routing_failure(item)
            if reason:
                result['error'] = reason
                result['failed_step'] = 'Routing'

        # If status_only mode, skip expensive Step Functions queries
        if status_only:
            return result
        
        execution_arn = item.get('WorkflowExecutionArn')
        if execution_arn:
            try:
                sfn = boto3.client('stepfunctions')
                execution = sfn.describe_execution(executionArn=execution_arn)
                history = sfn.get_execution_history(
                    executionArn=execution_arn,
                    maxResults=100
                )
                
                result['processingDetail'] = {
                    'executionArn': execution_arn,
                    'execution': {k: str(v) if isinstance(v, datetime) else v 
                                for k, v in execution.items() 
                                if k != 'ResponseMetadata'},
                    'events': [{k: str(v) if isinstance(v, datetime) else v 
                              for k, v in event.items()}
                              for event in history['events']]
                }
            except Exception as e:
                logger.error(f"Error getting Step Functions details: {e}", exc_info=True)
                result['processingDetail'] = {
                    'executionArn': execution_arn,
                    'error': str(e)
                }
        
        return result
        
    except Exception as e:
        logger.error(f"Error looking up document {object_key}: {e}", exc_info=True)
        return {
            'object_key': object_key,
            'status': 'ERROR',
            'message': str(e)
        }


def handler(event, context):
    """
    Lambda handler supporting both single and batch document queries
    
    Request formats:
        Single: {'object_key': 'doc-123', 'status_only': False}
        Batch: {'object_keys': ['doc-1', 'doc-2', ...], 'status_only': True}
    
    Response formats:
        Single: {'status': 'RUNNING', 'timing': {...}, 'processingDetail': {...}}
        Batch: {'results': [{'object_key': 'doc-1', 'status': 'COMPLETED'}, ...]}
    """
    logger.info(f"Event: {json.dumps(sanitize_event_for_logging(event))}")

    # Extract request parameters
    object_keys = event.get('object_keys')  # Batch mode
    object_key = event.get('object_key')    # Single mode
    status_only = event.get('status_only', False)
    
    # Validate request
    if not object_keys and not object_key:
        return {'status': 'ERROR', 'message': 'object_key or object_keys is required'}
    
    # Handle batch request
    if object_keys:
        logger.info(f"Batch query for {len(object_keys)} documents (status_only={status_only})")
        results = []
        for key in object_keys:
            result = get_document_status(key, status_only)
            results.append(result)
        return {'results': results}
    
    # Handle single document request (backward compatible)
    logger.info(f"Single query for {object_key} (status_only={status_only})")
    result = get_document_status(object_key, status_only)
    
    # Remove object_key from response for backward compatibility
    # (old format didn't include it)
    result.pop('object_key', None)
    
    return result
