# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""WebUIClientOAuthUrlsFunction: sets the web UI app client's OAuth callback and sign-out URLs (WebUIClientOAuthUrls).

Moved out of the template's inline code so it is linted, type-checked and
built into an image like every other handler.
"""

import boto3
import cfnresponse

PLACEHOLDER = "https://localhost/apigw-placeholder"
cognito = boto3.client("cognito-idp")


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


def _apply(pool_id, client_id, base_url, remove=False, declared=None):
    # base_url ends with '/api'; register both with and without trailing
    # slash to tolerate browser/OAuth-lib normalisation differences.
    urls = {base_url, base_url + "/"} if base_url else set()
    resp = cognito.describe_user_pool_client(UserPoolId=pool_id, ClientId=client_id)
    client = resp["UserPoolClient"]
    if declared is not None:
        # Terraform only: the client ignores later changes to its URL
        # lists, and this resource writes the client's declared lists
        # (plus the API Gateway URLs) instead of merging into them.
        cb = set(declared.get("CallbackURLs") or [])
        lo = set(declared.get("LogoutURLs") or [])
    else:
        cb = set(client.get("CallbackURLs") or [])
        lo = set(client.get("LogoutURLs") or [])
    cb.discard(PLACEHOLDER)
    lo.discard(PLACEHOLDER)
    if remove:
        cb -= urls
        lo -= urls
    else:
        cb |= urls
        lo |= urls
    # The update is a full replace, so send back every described field
    # the update accepts, per the same SDK model that parsed the describe:
    # no read-only field (ClientType) is sent and no writable one cleared.
    # (A field this runtime's botocore does not model stays invisible.)
    accepted = cognito.meta.service_model.operation_model(
        "UpdateUserPoolClient"
    ).input_shape.members
    update = {k: v for k, v in client.items() if k in accepted and v is not None}
    update.update(
        UserPoolId=pool_id,
        ClientId=client_id,
        CallbackURLs=sorted(cb),
        LogoutURLs=sorted(lo),
    )
    cognito.update_user_pool_client(**update)


def handler(event, context):
    props = event.get("ResourceProperties", {})
    pool_id = props.get("UserPoolId")
    client_id = props.get("UserPoolClientId")
    base_url = (props.get("WebUIBaseUrl") or "").rstrip("/")
    declared = props.get("DeclaredOAuthUrls")
    try:
        if event["RequestType"] == "Delete":
            if base_url:
                _apply(pool_id, client_id, base_url, remove=True)
        else:
            if base_url or declared is not None:
                _apply(pool_id, client_id, base_url, declared=declared)
        cfnresponse.send(
            event,
            context,
            cfnresponse.SUCCESS,
            {},
            physicalResourceId=physical_id(event),
        )
    except Exception as e:  # noqa: BLE001
        # Never block stack delete on a best-effort URL cleanup.
        if event["RequestType"] == "Delete":
            cfnresponse.send(
                event,
                context,
                cfnresponse.SUCCESS,
                {},
                physicalResourceId=physical_id(event),
            )
        else:
            print(f"Error: {e}")
            cfnresponse.send(
                event,
                context,
                cfnresponse.FAILED,
                {"Error": str(e)},
                physicalResourceId=physical_id(event),
            )
