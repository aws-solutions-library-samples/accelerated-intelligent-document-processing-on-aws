# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""TestSetBucketAutoDeleteFunction: empties the test-set bucket when the stack is deleted (TestSetBucketAutoDeleteG2).

Under the custom-resource contract (``idp_common.cfn.custom_resource``):

* Create and Update do nothing; there is no state to adopt.
* ``destroy`` empties every object version of ``BucketName``, and runs only when the
  stack is deleted (or a failed first create rolls back, or Terraform destroys it), so
  that CloudFormation can then delete the bucket. A failed emptying is logged and
  still answered with success, so a cleanup problem never blocks a stack delete.
* ``remove_created`` is ``None``: a Create makes nothing, so a rollback Delete has
  nothing to remove. ``update_cleanup`` is KEEP: when an update renames or removes this
  resource the bucket stays, with every test set in it (the old code destroyed it there).
"""

import json
import logging
import os

import boto3

from idp_common.cfn import custom_resource
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))


def nothing(request):
    """Create and Update: the bucket is a separate resource; nothing to do here."""
    return None


def empty_bucket(request):
    bucket_name = request.properties["BucketName"]
    logger.info(f"Emptying bucket {bucket_name} before deletion")
    try:
        s3 = boto3.resource("s3")
        s3.Bucket(bucket_name).object_versions.all().delete()
    except Exception as e:  # noqa: BLE001 - a stack delete must not be blocked
        logger.error(f"Error: {str(e)}")
        return f"Bucket cleanup attempted: {str(e)}"
    logger.info(f"Successfully emptied bucket {bucket_name}")
    return f"emptied {bucket_name}"


def handler(event, context):
    # The ResponseURL is a presigned callback: kept out of the log.
    logger.info(
        json.dumps(sanitize_event_for_logging(event, extra_deny_keys=("responseurl",)))
    )
    return custom_resource.run(
        event,
        context,
        create=nothing,
        destroy=empty_bucket,
        remove_created=None,
        update_cleanup=custom_resource.DeleteAction.KEEP,
    )
