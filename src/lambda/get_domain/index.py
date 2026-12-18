# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""GetDomainLambda: lower-cases an input string, with a timestamped variant for the Cognito domain prefix (GetDomain, GetLowercase).

Moved out of the template's inline code so it is linted, type-checked and
built into an image like every other handler.
"""

import time

import cfnresponse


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
    lowercase = event["ResourceProperties"].get("InputString", "").lower()
    lowercaseWithTimestamp = f"{lowercase}-{time.time_ns()}"  # make unique
    responseData = {
        "Lowercase": lowercase,
        "OutputString": lowercaseWithTimestamp,  # don't change key - avoid UserPool update errors
    }
    cfnresponse.send(
        event,
        context,
        cfnresponse.SUCCESS,
        responseData,
        physicalResourceId=physical_id(event),
    )
