# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""TestSetBucketNotificationFunction: sets the test-set bucket's event notification configuration.

Moved out of the template's inline code so it is linted, type-checked and
built into an image like every other handler.
"""

import json
import logging
import time

import boto3
import cfnresponse
from botocore.exceptions import ClientError
from log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# S3 allows only ONE conditional bucket-config operation at a time. A
# CloudFormation rollback/delete tears down TestSetBucketPolicy,
# TestSetBucketAutoDelete and this notification config concurrently, so
# PutBucketNotificationConfiguration intermittently returns
# OperationAborted ("A conflicting conditional operation is currently in
# progress"). It is purely transient - the same call succeeds moments
# later - so retry with backoff instead of failing the resource.
RETRY_DELAYS = [2, 5, 10, 20, 30, 45, 60, 60, 60, 60]
RETRYABLE_CODES = {
    "OperationAborted",
    "SlowDown",
    "RequestTimeout",
    "InternalError",
    "ServiceUnavailable",
    "TooManyRequests",
}


def physical_id(event):
    # The id CloudFormation sent, else one fixed per stack and resource. A new
    # id on an Update reads as a replacement, and CloudFormation then sends a
    # Delete for the old one.
    parts = str(event.get("StackId", "")).split("/")
    stack = parts[1] if len(parts) > 2 else ""
    logical = event.get("LogicalResourceId", "")
    return event.get("PhysicalResourceId") or (
        f"{stack}-{logical}" if stack else logical
    )


def put_notification_with_retry(s3_client, bucket_name, notification_config):
    """PutBucketNotificationConfiguration, retrying transient conflicts."""
    last_error = None
    for attempt, delay in enumerate([0] + RETRY_DELAYS, start=1):
        if delay:
            logger.warning(
                "Retrying bucket notification config for %s in %ss "
                "(attempt %s) after %s",
                bucket_name,
                delay,
                attempt,
                last_error,
            )
            time.sleep(delay)
        try:
            s3_client.put_bucket_notification_configuration(
                Bucket=bucket_name, NotificationConfiguration=notification_config
            )
            return
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            if code not in RETRYABLE_CODES:
                raise
            last_error = code
    raise RuntimeError(
        f"PutBucketNotificationConfiguration on {bucket_name} still "
        f"failing with {last_error} after {len(RETRY_DELAYS) + 1} attempts"
    )


def handler(event, context):
    # The ResponseURL is a presigned callback: kept out of the log.
    logger.info(
        json.dumps(sanitize_event_for_logging(event, extra_deny_keys=("responseurl",)))
    )

    request_type = event["RequestType"]
    try:
        s3_client = boto3.client("s3")
        bucket_name = event["ResourceProperties"]["BucketName"]
        function_arn = event["ResourceProperties"]["FunctionArn"]

        if request_type == "Create" or request_type == "Update":
            # Configure bucket notification
            notification_config = {
                "LambdaFunctionConfigurations": [
                    {
                        "Id": "TestSetZipExtractor",
                        "LambdaFunctionArn": function_arn,
                        "Events": ["s3:ObjectCreated:*"],
                        "Filter": {
                            "Key": {
                                "FilterRules": [{"Name": "suffix", "Value": ".zip"}]
                            }
                        },
                    }
                ]
            }

            put_notification_with_retry(s3_client, bucket_name, notification_config)

        elif request_type == "Delete":
            # Remove bucket notification
            put_notification_with_retry(s3_client, bucket_name, {})

        cfnresponse.send(
            event,
            context,
            cfnresponse.SUCCESS,
            {},
            physicalResourceId=physical_id(event),
        )

    except Exception as e:
        logger.error(f"Error: {str(e)}")
        if request_type == "Delete":
            # Never block a stack delete/rollback on cleanup of a
            # notification config: the bucket itself is Retain, and a
            # DELETE_FAILED here wedges the whole stack in
            # ROLLBACK_FAILED (requiring manual intervention) for a
            # resource that no longer matters. Mirrors the
            # best-effort-succeed behavior of
            # TestSetBucketAutoDeleteFunction.
            cfnresponse.send(
                event,
                context,
                cfnresponse.SUCCESS,
                {},
                reason=f"Notification cleanup attempted: {str(e)}",
                physicalResourceId=physical_id(event),
            )
        else:
            cfnresponse.send(
                event,
                context,
                cfnresponse.FAILED,
                {},
                reason=f"Error configuring bucket notification: {str(e)}",
                physicalResourceId=physical_id(event),
            )
