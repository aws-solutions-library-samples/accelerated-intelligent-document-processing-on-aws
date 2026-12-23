# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""UpdateSettingsFunction: merges key/value pairs into the stack's SSM settings JSON.

A merge into an existing parameter, so Create and Update are idempotent. Under the
custom-resource contract (``idp_common.cfn.custom_resource``) a Delete removes
nothing in any stack status: the settings parameter is its own resource.
"""

import json
import logging
import os

import boto3

from idp_common.cfn import custom_resource
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

# Initialize logging
logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
logging.getLogger("idp_common.bedrock.client").setLevel(
    os.environ.get("BEDROCK_LOG_LEVEL", os.environ.get("LOG_LEVEL", "INFO"))
)

# SSM client
ssm = boto3.client("ssm")


def updateSSMParameter(props):
    parameterName = props["SettingsName"]
    parameterValues = props["SettingsKeyValuePairs"]
    response = ssm.get_parameter(Name=parameterName)
    settingsJSON = response["Parameter"]["Value"]
    settings = json.loads(settingsJSON)
    logger.info(f"Existing settings: {settings}")
    for key, value in parameterValues.items():
        settings[key] = value
    logger.info(f"Updated settings: {settings}")
    newSettingsJSON = json.dumps(settings)
    ssm.put_parameter(Name=parameterName, Value=newSettingsJSON, Overwrite=True)


def merge_settings(request):
    """Create and Update: merge the pairs into the settings JSON."""
    try:
        updateSSMParameter(request.properties)
    except Exception as e:
        logger.exception("Failed to update the settings parameter")
        raise custom_resource.CustomResourceError(f"Exception thrown: {e}") from e
    return custom_resource.Created(reason="Success")


def handler(event, context):
    logger.info(json.dumps(sanitize_event_for_logging(event)))
    return custom_resource.run(
        event, context, create=merge_settings, remove_created=None
    )
