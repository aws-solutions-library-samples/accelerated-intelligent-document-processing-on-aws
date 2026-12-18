# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""ResolveOIDCClientSecretFunction: reads the external OIDC identity provider's client secret from Secrets Manager.

Moved out of the template's inline code so it is linted, type-checked and
built into an image like every other handler.
"""

import boto3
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
    if event["RequestType"] == "Delete":
        cfnresponse.send(
            event,
            context,
            cfnresponse.SUCCESS,
            {},
            physicalResourceId=physical_id(event),
        )
        return
    try:
        secret_arn = event["ResourceProperties"]["SecretArn"]
        client = boto3.client("secretsmanager")
        response = client.get_secret_value(SecretId=secret_arn)
        # Return secret value as a custom resource attribute (NoEcho by design)
        cfnresponse.send(
            event,
            context,
            cfnresponse.SUCCESS,
            {"SecretValue": response["SecretString"]},
            physicalResourceId=physical_id(event),
        )
    except Exception as e:
        cfnresponse.send(
            event,
            context,
            cfnresponse.FAILED,
            {},
            reason=str(e),
            physicalResourceId=physical_id(event),
        )
