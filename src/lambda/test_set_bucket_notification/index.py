# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""TestSetBucketNotificationFunction: sets the test-set bucket's event notification configuration.

A bucket's notification configuration is one document: writing it replaces every
trigger the bucket had. Under the custom-resource contract
(``idp_common.cfn.custom_resource``):

* Create reads the current configuration first. When it already equals the one this
  resource writes, the Create adopts it. Otherwise it writes its own and records the
  previous configuration in the physical id's companion record, so that a rollback can
  put it back.
* ``destroy`` (stack delete, failed first create, Terraform destroy) writes an empty
  configuration, best effort: a failure is logged and answered with success, because
  the bucket is retained and a DELETE_FAILED here would wedge the stack.
* ``remove_created`` (the rollback Delete of a resource whose Create wrote) restores the
  recorded previous configuration rather than emptying it: emptying would leave the
  rolled-back stack with no zip-extraction trigger, because the resource the rollback
  returns to is not re-run. When the previous configuration was too large to record,
  the configuration is left as it is and the log says so.
* ``update_cleanup`` is DESTROY_UNLESS_RENAMED: the configuration is a per-bucket
  singleton that a renamed resource's successor has just rewritten, so that Delete
  must not empty it (the old code destroyed it there); a resource the update removed
  clears the trigger it installed.
"""

import json
import logging
import os
import time

import boto3
from botocore.exceptions import ClientError

from idp_common.cfn import custom_resource
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

# S3 allows only ONE conditional bucket-config operation at a time. A
# CloudFormation rollback/delete tears down TestSetBucketPolicy,
# TestSetBucketAutoDeleteG2 and this notification config concurrently, so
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
#: The configuration's top-level keys; GetBucketNotificationConfiguration also
#: returns ResponseMetadata, which is not part of it.
CONFIGURATION_KEYS = (
    "TopicConfigurations",
    "QueueConfigurations",
    "LambdaFunctionConfigurations",
    "EventBridgeConfiguration",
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


def desired_configuration(properties):
    return {
        "LambdaFunctionConfigurations": [
            {
                "Id": "TestSetZipExtractor",
                "LambdaFunctionArn": properties["FunctionArn"],
                "Events": ["s3:ObjectCreated:*"],
                "Filter": {
                    "Key": {"FilterRules": [{"Name": "suffix", "Value": ".zip"}]}
                },
            }
        ]
    }


def current_configuration(s3_client, bucket_name):
    response = s3_client.get_bucket_notification_configuration(Bucket=bucket_name)
    return {k: response[k] for k in CONFIGURATION_KEYS if response.get(k)}


def create(request):
    s3_client = boto3.client("s3")
    bucket_name = request.properties["BucketName"]
    desired = desired_configuration(request.properties)
    previous = current_configuration(s3_client, bucket_name)
    if previous == desired:
        logger.info("Notification configuration already in place; adopted")
        return custom_resource.Created(adopted=True)
    companion = {"previous": previous}
    record = custom_resource.split_physical_id(
        custom_resource.physical_id_with("x", companion=companion)
    )[1]
    if record.get("overflow"):
        logger.warning(
            "The previous notification configuration of %s is too large to record "
            "(%d characters encoded); a rollback will leave the configuration as it is",
            bucket_name,
            len(json.dumps(previous)),
        )
        companion = {"previousUnrecorded": True}
    put_notification_with_retry(s3_client, bucket_name, desired)
    return custom_resource.Created(companion=companion)


def update(request):
    s3_client = boto3.client("s3")
    put_notification_with_retry(
        s3_client,
        request.properties["BucketName"],
        desired_configuration(request.properties),
    )
    return custom_resource.Updated()


def clear_configuration(request):
    try:
        put_notification_with_retry(
            boto3.client("s3"), request.properties["BucketName"], {}
        )
    except Exception as e:  # noqa: BLE001 - never block a stack delete or rollback
        # The bucket itself is Retain, and a DELETE_FAILED here wedges the whole
        # stack in ROLLBACK_FAILED for a resource that no longer matters.
        logger.error(f"Error: {str(e)}")
        return f"Notification cleanup attempted: {str(e)}"
    return "notification configuration cleared"


def restore_previous(request):
    if "previous" not in request.companion:
        logger.warning(
            "No previous notification configuration was recorded; left as it is"
        )
        return "previous configuration not recorded; left as it is"
    try:
        put_notification_with_retry(
            boto3.client("s3"),
            request.properties["BucketName"],
            request.companion["previous"],
        )
    except Exception as e:  # noqa: BLE001 - a rollback must complete
        logger.error(f"Error: {str(e)}")
        return f"Notification restore attempted: {str(e)}"
    return "previous notification configuration restored"


def handler(event, context):
    # The ResponseURL is a presigned callback: kept out of the log.
    logger.info(
        json.dumps(sanitize_event_for_logging(event, extra_deny_keys=("responseurl",)))
    )
    return custom_resource.run(
        event,
        context,
        create=create,
        update=update,
        destroy=clear_configuration,
        remove_created=restore_previous,
        update_cleanup=custom_resource.DeleteAction.DESTROY_UNLESS_RENAMED,
    )
