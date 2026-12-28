# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""ResolveOIDCClientSecretFunction: reads the external OIDC identity provider's client secret from Secrets Manager.

Moved out of the template's inline code so it is linted, type-checked and
built into an image like every other handler. A read only: under the
custom-resource contract (``idp_common.cfn.custom_resource``) a Delete removes
nothing in any stack status, because the secret is the customer's.
"""

import logging
import os

import boto3

from idp_common.cfn import custom_resource

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))


def handler(event, context):
    # NoEcho: the secret is not shown in the resource's description or events.
    return custom_resource.run(
        event, context, create=read_secret, remove_created=None, no_echo=True
    )


def read_secret(request):
    """Create and Update: answer the secret as ``SecretValue``."""
    secret_arn = request.properties["SecretArn"]
    client = boto3.client("secretsmanager")
    response = client.get_secret_value(SecretId=secret_arn)
    # Return secret value as a custom resource attribute (NoEcho by design)
    return custom_resource.Created(data={"SecretValue": response["SecretString"]})
