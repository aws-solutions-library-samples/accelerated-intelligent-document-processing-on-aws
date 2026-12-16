# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import json
import logging
import boto3
import os
from idp_common import metrics

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
logging.getLogger('idp_common.bedrock.client').setLevel(os.environ.get("BEDROCK_LOG_LEVEL", os.environ.get("LOG_LEVEL", "INFO")))
# Get LOG_LEVEL from environment variable with INFO as default

dynamodb = boto3.resource('dynamodb')
stepfunctions = boto3.client('stepfunctions')
tracking_table = dynamodb.Table(os.environ['TRACKING_TABLE'])

METRIC_NAMESPACE = os.environ['METRIC_NAMESPACE']

# Terminal job statuses that mean the results are written. Bedrock Data
# Automation's events say SUCCESS, as do Amazon Textract Insights' (measured);
# SUCCEEDED and PARTIAL_SUCCESS are the Textract Insights job API's own words,
# accepted in case its events ever use them.
SUCCESS_STATUSES = frozenset({"SUCCESS", "SUCCEEDED", "PARTIAL_SUCCESS"})

# Statuses that are not an outcome. The Textract Insights rule matches by
# detail-type prefix, so a progress event, if the service sends one, must not
# resume the execution as a failure.
NON_TERMINAL_STATUSES = frozenset({"IN_PROGRESS", "STARTED", "CREATED", "QUEUED"})

# The Pipeline-mode textract-insights OCR backend writes its page jobs to the same
# working bucket (idp_common.ocr.service) and polls them itself, so it stores no
# task token. A completion event for one of those jobs is not this function's.
OCR_JOB_OUTPUT_MARKER = "/ocr/textract-insights/"

def get_task_token(object_key: str) -> str:
    try:
        # Get current tracking record using consistent read
        key = f"tasktoken#{object_key}"
        logger.info(f"Performing consistent read for tracking record: {key}")
        response = tracking_table.get_item(
            Key={'PK': key, 'SK': 'none'},
            ConsistentRead=True
        )
        
        if 'Item' not in response:
            error_msg = f"No tracking record found for {key} (with consistent read)"
            logger.error(error_msg)
            raise Exception(error_msg)
        
        item = response['Item']
        return item['TaskToken']

    except Exception as e:
        logger.error(f"Error retrieving tracking record: {e}")
        raise

# Using metrics.put_metric directly

def send_task_response(task_token, job_status, job_detail):
    metrics.put_metric('BDAJobsTotal', 1)
    try:
        if str(job_status).upper() in SUCCESS_STATUSES:
            logger.info(f"Sending task success for token: {task_token}")
            stepfunctions.send_task_success(
                taskToken=task_token,
                output=json.dumps({
                    'status': "SUCCESS",
                    'job_detail': job_detail
                })
            )
            metrics.put_metric('BDAJobsSucceeded', 1)
        else:
            logger.info(f"Sending task failure for token: {task_token}")
            stepfunctions.send_task_failure(
                taskToken=task_token,
                error='JobExecutionError',
                cause=job_detail.get('error_message') or 'Job execution failed'
            )
            metrics.put_metric('BDAJobsFailed', 1)
    except Exception as e:
        logger.error(f"Error sending task response: {e}")
        raise

def handler(event, context):
    logger.info(f"Event: {json.dumps(event)}")
    
    try:
        # Extract required information from event
        detail = event['detail']
        object_key = detail['input_s3_object']['name']
        job_status = detail['job_status']
        
        logger.info(f"Processing job completion for object: {object_key}, status: {job_status}")
        output_key = str((detail.get('output_s3_location') or {}).get('name') or '')
        if OCR_JOB_OUTPUT_MARKER in output_key:
            logger.info(f"Ignoring an OCR page job event for {object_key}")
            return {'statusCode': 200, 'body': 'OCR page job event ignored'}
        if str(job_status).upper() in NON_TERMINAL_STATUSES:
            logger.info(f"Ignoring a non-terminal job event ({job_status}) for {object_key}")
            return {'statusCode': 200, 'body': 'Non-terminal event ignored'}
        
        # Get the task token from DynamoDB
        task_token = get_task_token(object_key)
        logger.info(f"Retrieved task_token: {task_token}")
        
        # Send appropriate response to Step Functions
        send_task_response(task_token, job_status, detail)
        
        response = {
            'statusCode': 200,
            'body': 'Task response sent successfully'
        }
        logger.info(f"Response: {json.dumps(response, default=str)}")
        return response
        
    except Exception as e:
        logger.error(f"Error processing event: {e}")
        raise