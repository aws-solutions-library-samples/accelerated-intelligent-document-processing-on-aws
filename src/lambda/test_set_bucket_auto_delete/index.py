# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""TestSetBucketAutoDeleteFunction: empties the test-set bucket when the stack is deleted (TestSetBucketAutoDelete).

Moved out of the template's inline code so it is linted, type-checked and
built into an image like every other handler.
"""

import json
import logging

import boto3
import cfnresponse
from log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(logging.INFO)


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


def handler(event, context):
    # The ResponseURL is a presigned callback: kept out of the log.
    logger.info(
        json.dumps(sanitize_event_for_logging(event, extra_deny_keys=("responseurl",)))
    )

    try:
        bucket_name = event["ResourceProperties"]["BucketName"]

        if event["RequestType"] == "Delete":
            logger.info(f"Emptying bucket {bucket_name} before deletion")
            s3 = boto3.resource("s3")
            bucket = s3.Bucket(bucket_name)

            # Delete all objects including versions
            bucket.object_versions.all().delete()
            logger.info(f"Successfully emptied bucket {bucket_name}")

        cfnresponse.send(
            event,
            context,
            cfnresponse.SUCCESS,
            {},
            physicalResourceId=physical_id(event),
        )

    except Exception as e:
        logger.error(f"Error: {str(e)}")
        # On delete, we want to succeed even if there's an error
        # to avoid blocking stack deletion
        if event["RequestType"] == "Delete":
            cfnresponse.send(
                event,
                context,
                cfnresponse.SUCCESS,
                {},
                reason=f"Bucket cleanup attempted: {str(e)}",
                physicalResourceId=physical_id(event),
            )
        else:
            cfnresponse.send(
                event,
                context,
                cfnresponse.SUCCESS,
                {},
                physicalResourceId=physical_id(event),
            )
