# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""ReadPreviousIDPPatternFunction: reads the stack's previous IDPPattern setting.

A read only. Under the custom-resource contract (``idp_common.cfn.custom_resource``)
a Delete removes nothing in any stack status, because it never wrote anything.
"""

import json
import logging
import os

import boto3

from idp_common.cfn import custom_resource
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))


def handler(event, context):
    logger.info(json.dumps(sanitize_event_for_logging(event)))
    return custom_resource.run(event, context, create=read_pattern, remove_created=None)


def read_pattern(request):
    """
    Reads the current IDPPattern from SSM SettingsParameter before
    UpdateSettingsValuesG2 overwrites it with "Unified".
    This detects Pattern-1 → Unified upgrades so BDA can be auto-enabled.
    Never fails: an unreadable parameter answers an empty IDPPattern.
    """
    response_data = {"IDPPattern": ""}
    try:
        ssm_name = request.properties.get("SettingsParameterName", "")
        if ssm_name:
            ssm = boto3.client("ssm")
            try:
                param = ssm.get_parameter(Name=ssm_name)
                settings = json.loads(param["Parameter"]["Value"])
                response_data["IDPPattern"] = settings.get("IDPPattern", "")
                logger.info(f"Previous IDPPattern: {response_data['IDPPattern']}")
            except ssm.exceptions.ParameterNotFound:
                logger.info("Settings parameter not found (new stack)")
            except Exception as e:
                logger.warning(f"Error reading settings: {e}")
    except Exception as e:
        logger.error(f"Error: {e}")
    return custom_resource.Created(data=response_data)
