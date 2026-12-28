# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json
import boto3
import os
import logging
import time
from datetime import datetime, timezone, timedelta
from typing import Dict, Any
from botocore.exceptions import ClientError
from idp_common import metrics, utils
from idp_common.models import Document
from idp_common.blueprints.runtime import (
    BlueprintRuntime,
    service_name_for_project_arn,
    timed_out_job_reason,
)
from idp_common.utils.s3util import S3Util

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
logging.getLogger('idp_common.bedrock.client').setLevel(os.environ.get("BEDROCK_LOG_LEVEL", os.environ.get("LOG_LEVEL", "INFO")))
# Get LOG_LEVEL from environment variable with INFO as default

# Retry configuration
MAX_RETRIES = 7
INITIAL_BACKOFF = 2  # seconds
MAX_BACKOFF = 300   # 5 minutes

# The tracking table, built on first use and kept for the warm invocations that
# follow. Building it at import needs a region, which a suite that loads this
# module does not have (patterns/unified/tests/test_handler_imports_are_region_free.py).
_tracking_table = None


def get_tracking_table():
    global _tracking_table
    if _tracking_table is None:
        _tracking_table = boto3.resource('dynamodb').Table(os.environ['TRACKING_TABLE'])
    return _tracking_table

# def invoke_data_automation(payload: Dict[str, Any]) -> Dict[str, Any]:
def invoke_data_automation(data_project_arn: str, input_s3_uri: str, output_s3_uri: str) -> Dict[str, Any]:  # pyright: ignore[reportReturnType] - every loop exit returns or re-raises; the implicit fall-through is unreachable
    retry_count = 0
    last_exception = None
    request_start_time = time.time()

    bda_service = BlueprintRuntime(
        dataAutomationProjectArn=data_project_arn,
        output_s3_uri=output_s3_uri
    )

    metrics.put_metric('BDARequestsTotal', 1)

    while retry_count < MAX_RETRIES:
        try:
            logger.info(f"BDA API request attempt {retry_count + 1}/{MAX_RETRIES}")
            
            attempt_start_time = time.time()
            response = bda_service.invoke_data_automation_async(input_s3_uri=input_s3_uri)
            duration = time.time() - attempt_start_time
            
            logger.info(f"BDA API request successful after {retry_count + 1} attempts. "
                       f"Duration: {duration:.2f}s")

            metrics.put_metric('BDARequestsSucceeded', 1)
            metrics.put_metric('BDARequestsLatency', duration * 1000, 'Milliseconds')
            
            if retry_count > 0:
                metrics.put_metric('BDARequestsRetrySuccess', 1)

            total_duration = time.time() - request_start_time
            metrics.put_metric('BDARequestsTotalLatency', total_duration * 1000, 'Milliseconds')

            return response

        except ClientError as e:
            error_code = e.response['Error']['Code']
            error_message = e.response['Error']['Message']
            
            retryable_errors = [
                'ThrottlingException',
                'ServiceQuotaExceededException',
                'RequestLimitExceeded',
                'TooManyRequestsException',
                'InternalServerException',
                # Amazon Textract Insights (blueprint_service: textract-insights)
                'ProvisionedThroughputExceededException',
                'LimitExceededException',
                'InternalServerError',
            ]
            
            if error_code in retryable_errors:
                retry_count += 1
                metrics.put_metric('BDARequestsThrottles', 1)
                
                if retry_count == MAX_RETRIES:
                    logger.error(f"Max retries ({MAX_RETRIES}) exceeded. Last error: {error_message}")
                    metrics.put_metric('BDARequestsFailed', 1)
                    metrics.put_metric('BDARequestsMaxRetriesExceeded', 1)
                    raise
                
                backoff = utils.calculate_backoff(retry_count, INITIAL_BACKOFF, MAX_BACKOFF)
                logger.warning(f"BDA API throttling occurred (attempt {retry_count}/{MAX_RETRIES}). "
                             f"Error: {error_message}. "
                             f"Backing off for {backoff:.2f}s")
                
                time.sleep(backoff)  # semgrep-ignore: arbitrary-sleep - Intentional delay backoff/retry. Duration is algorithmic and not user-controlled.
                last_exception = e
            else:
                logger.error(f"Non-retryable BDA API error: {error_code} - {error_message}")
                metrics.put_metric('BDARequestsFailed', 1)
                metrics.put_metric('BDARequestsNonRetryableErrors', 1)
                raise

        except Exception as e:
            logger.error(f"Unexpected error invoking BDA API: {str(e)}", exc_info=True)
            metrics.put_metric('BDARequestsFailed', 1)
            metrics.put_metric('BDARequestsUnexpectedErrors', 1)
            raise
        
    if last_exception:
        raise last_exception
    
def track_task_token(object_key: str, task_token: str) -> None:
    try:
        # Record in DynamoDB
        tracking_item = {
            'PK': f"tasktoken#{object_key}",
            'SK': 'none',
            'TaskToken': task_token,
            'TaskTokenTime': datetime.now(timezone.utc).isoformat(),
            'ExpiresAfter': int((datetime.now(timezone.utc) + timedelta(days=1)).timestamp())
        }
        logger.info(f"Recording tasktoken entry: {tracking_item}")
        get_tracking_table().put_item(Item=tracking_item)

    except Exception as e:
        logger.error(f"Error recording tasktoken record: {e}")
        raise

class BlueprintJobTimedOut(Exception):
    """The wait for a Blueprint-mode job's result ended; the message says why.

    Raised from the ``callback_timed_out`` branch, so Step Functions records the
    class name as the step's error and the message as its cause, which is what
    Reports > Processing Flow shows for the failed step.
    """


def record_job(object_key: str, job_arn: str) -> None:
    """Add the started job's ARN to the document's task-token row.

    Best effort: the job is already running, and only the timed-out branch reads
    this. A failure here is logged and does not fail the step.
    """
    try:
        get_tracking_table().update_item(
            Key={'PK': f"tasktoken#{object_key}", 'SK': 'none'},
            UpdateExpression="SET JobArn = :j",
            ExpressionAttributeValues={':j': job_arn},
        )
    except Exception as e:  # noqa: BLE001 - the job is running; do not fail the step
        logger.error(f"Could not record the job ARN for {object_key}: {e}")


def recorded_job_arn(object_key: str) -> str | None:
    """The job ARN :func:`record_job` stored for the document, or None."""
    item = get_tracking_table().get_item(
        Key={'PK': f"tasktoken#{object_key}", 'SK': 'none'}, ConsistentRead=True
    ).get('Item') or {}
    return item.get('JobArn')


def describe_timed_out_job(event: Dict[str, Any]) -> None:
    """Raise :class:`BlueprintJobTimedOut` naming the job's state when the wait ended.

    ``InvokeDataAutomationStep`` catches ``States.Timeout`` and invokes this
    function again with ``callback_timed_out`` set. Without it the step's error is
    ``States.Timeout`` with an empty cause, and a job that failed is reported only
    after the task no longer exists, so its reason is lost.
    """
    document = Document.load_document(event["document"], event['working_bucket'], logger)
    object_key = document.input_key
    project_arn = event.get('BDAProjectArn')
    service = service_name_for_project_arn(project_arn)
    timeout_seconds = event.get('callback_timeout_seconds')
    job_arn = None
    status = None
    try:
        job_arn = recorded_job_arn(object_key)
        if job_arn:
            status = BlueprintRuntime(
                output_s3_uri="", dataAutomationProjectArn=project_arn
            ).get_invocation_status(job_arn)
    except Exception as e:  # noqa: BLE001 - report what is known rather than a lookup error
        logger.error(f"Could not read the timed-out job's status for {object_key}: {e}")
    reason = timed_out_job_reason(service, job_arn, status, timeout_seconds)
    logger.error(f"Blueprint job wait ended for {object_key}: {reason}")
    metrics.put_metric('BDAJobsTimedOut', 1)
    raise BlueprintJobTimedOut(reason)


def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    if event.get('callback_timed_out'):
        describe_timed_out_job(event)
    try:
        logger.info(f"Received event: {json.dumps(event)}")

        # Get document from event using new utility method
        working_bucket = event['working_bucket']
        document = Document.load_document(event["document"], working_bucket, logger)
        input_bucket = document.input_bucket
        object_key = document.input_key
        data_project_arn = event['BDAProjectArn']
        task_token = event['taskToken']
        
        track_task_token(object_key, task_token)

        input_s3_uri = S3Util.bucket_key_to_s3_uri(input_bucket, object_key)
        output_s3_uri = S3Util.bucket_key_to_s3_uri(working_bucket, f"{object_key}/bda_responses")
        bda_response = invoke_data_automation(data_project_arn=data_project_arn, 
                                              input_s3_uri=input_s3_uri, 
                                              output_s3_uri=output_s3_uri)
        if bda_response and bda_response.get("invocationArn"):
            record_job(object_key, bda_response["invocationArn"])

        response = {
            "metadata": {
                "input_bucket": input_bucket, 
                "object_key": object_key,
                "working_bucket": working_bucket,
                "output_prefix": object_key, 
            },
            "bda_response": bda_response
        }
        logger.info(f"API invocation successful. Response: {json.dumps(bda_response, default=str)}")
        return response

    except Exception as e:
        logger.error(f"Error processing request: {str(e)}", exc_info=True)
        raise
