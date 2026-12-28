# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""InitializeConcurrencyTableLambda: creates the workflow concurrency counter.

The ``workflow_counter`` item in the concurrency table is what the queue processor
increments and the workflow tracker decrements. Under the custom-resource contract
(``idp_common.cfn.custom_resource``):

* Create is adopt-or-create: a conditional put creates the item at zero, and when the
  item already exists (another resource made it, for example the one this resource
  replaces in an upgrade) it is adopted as it is, never reset, because its count is
  the number of workflows running now.
* Delete removes the item only on a stack delete (or a failed first create), and on a
  rollback Delete only when this resource's own Create made it. A Delete when an
  update removed or renamed the resource keeps it, because the table, and the
  workflows it counts, outlive this resource.
"""

import logging
import os

import boto3
from botocore.exceptions import ClientError
from idp_common.cfn import custom_resource
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

dynamodb = boto3.resource("dynamodb")
CONCURRENCY_TABLE = os.environ.get("CONCURRENCY_TABLE")
concurrency_table = dynamodb.Table(CONCURRENCY_TABLE)

COUNTER_ID = "workflow_counter"


def create_counter(request):
    """Put the counter at zero unless it exists; an existing one is adopted."""
    try:
        concurrency_table.put_item(
            Item={"counter_id": COUNTER_ID, "active_count": 0},
            ConditionExpression="attribute_not_exists(counter_id)",
        )
    except ClientError as error:
        if (
            error.response.get("Error", {}).get("Code")
            != "ConditionalCheckFailedException"
        ):
            raise
        logger.info("Counter already exists; adopted with its current count")
        return custom_resource.Created(adopted=True)
    logger.info("Counter initialized")
    return custom_resource.Created()


def keep_counter(request):
    """An Update changes nothing: the count belongs to the running workflows."""
    return custom_resource.Updated(reason="counter unchanged")


def delete_counter(request):
    concurrency_table.delete_item(Key={"counter_id": COUNTER_ID})
    return "counter deleted"


def handler(event, context):
    logger.info(f"Event received: {sanitize_event_for_logging(event)}")
    return custom_resource.run(
        event,
        context,
        create=create_counter,
        update=keep_counter,
        destroy=delete_counter,
        update_cleanup=custom_resource.DeleteAction.KEEP,
    )
