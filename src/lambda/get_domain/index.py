# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""GetDomainLambda: lower-cases an input string, with a timestamped variant for the Cognito domain prefix (GetDomainG2, GetLowercaseG2).

Moved out of the template's inline code so it is linted, type-checked and
built into an image like every other handler.

Under the custom-resource contract (``idp_common.cfn.custom_resource``):

* ``OutputString`` is adopt-or-create. With a ``UserPoolId`` property (GetDomainG2),
  the user pool's existing domain prefix is returned when it has one
  (``DescribeUserPool``), and the Create is recorded as adopted. A new timestamped
  prefix is minted only for a pool with no domain yet. Minting one on every Create,
  as this function did, would replace the Cognito domain whenever the resource is
  created again under a new logical id, and change the hosted-UI and token URLs
  that external identity providers, MCP clients and the app clients depend on.
* A Delete removes nothing in any stack status: this is a pure computation, and
  the domain belongs to ``UserPoolDomain``.
"""

import logging
import os
import time

import boto3

from idp_common.cfn import custom_resource

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))


def handler(event, context):
    return custom_resource.run(event, context, create=compute, remove_created=None)


def existing_domain(user_pool_id):
    """The user pool's current domain prefix, or ``None`` when it has none."""
    pool = boto3.client("cognito-idp").describe_user_pool(UserPoolId=user_pool_id)
    return (pool.get("UserPool") or {}).get("Domain") or None


def compute(request):
    """Create and Update: ``Lowercase`` and ``OutputString``."""
    props = request.properties
    lowercase = props.get("InputString", "").lower()
    output = f"{lowercase}-{time.time_ns()}"  # make unique
    adopted = False
    user_pool_id = props.get("UserPoolId")
    if user_pool_id:
        domain = existing_domain(user_pool_id)
        if domain:
            output, adopted = domain, True
    responseData = {
        "Lowercase": lowercase,
        "OutputString": output,  # don't change key - avoid UserPool update errors
    }
    return custom_resource.Created(data=responseData, adopted=adopted)
