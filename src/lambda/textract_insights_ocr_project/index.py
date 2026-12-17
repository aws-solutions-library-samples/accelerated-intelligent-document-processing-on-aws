# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""CloudFormation custom resource: the stack's Amazon Textract Insights OCR project.

The ``textract-insights`` OCR backend (Pipeline mode) runs each page through a
Textract Insights project that holds no blueprints, so it returns only standard
output: page Markdown and every line and word with its confidence and bounding
box. This resource creates that project on stack create, keeps its settings
current on update, and deletes it on stack delete. The project name is derived
from the stack name, so stacks in one account do not share it.

Textract Insights is available in fewer Regions than the stack, and an account
can need access before the API answers. Where it does not answer when the
resource is created, the resource succeeds with an empty ``ProjectArn`` rather
than failing the deployment, logs why at ERROR, and records that in its physical
id; the OCR service then refuses the backend with a message that names the cause
if a profile selects it. An update degrades the same way only while that record
says no project was ever made: once a project exists, the same error (a network
path that has broken, say) fails the update, which keeps the working project's
ARN instead of replacing it with an empty one. The settings must stay identical to
``idp_common.ocr.textract_insights_ocr.ocr_extraction_configuration``, which
this function cannot import (SAM builds it from an isolated copy of this
directory); ``tests/test_index.py`` asserts they match.
"""

import hashlib
import logging
import os

import boto3
import cfnresponse
from botocore.config import Config
from botocore.exceptions import (
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    NoRegionError,
    UnknownServiceError,
)
from log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_PHYSICAL_ID_PREFIX = "textract-insights-ocr-project/"
#: The physical id of a resource that answered with an empty ARN because the
#: service was unavailable. It names no project, so deleting it deletes nothing.
_UNAVAILABLE_PREFIX = "textract-insights-ocr-unavailable/"

#: Errors that mean Textract Insights cannot be used here, as opposed to a
#: fixable failure. Detected on the first call, not at client construction.
_UNAVAILABLE_ERRORS = (EndpointConnectionError, UnknownServiceError, NoRegionError)

#: Error codes that mean the same. ``AccessDeniedException`` counts only with the
#: text an account outside the service's access list receives ("This account is
#: not allow listed ..."); any other access denial is a permissions problem in the
#: stack's role, boundary or an SCP, and fails the deployment rather than hiding.
_UNAVAILABLE_CODES = {"UnrecognizedClientException"}
_NOT_ALLOWLISTED = "allow listed"


def ocr_extraction_configuration():
    """Must equal ``idp_common.ocr.textract_insights_ocr.ocr_extraction_configuration``."""
    return {
        "BoundingBox": {"State": "ENABLED"},
        "Granularity": {"Types": ["PAGE", "ELEMENT", "LINE", "WORD"]},
        "OutputFormat": {
            "AdditionalFileFormat": {"State": "DISABLED"},
            "TextFormat": {"Types": ["MARKDOWN"]},
        },
    }


def ocr_project_name(stack_name):
    """Must equal ``idp_common.ocr.textract_insights_ocr.ocr_project_name``."""
    cleaned = "".join(c if c.isalnum() or c in "-_" else "-" for c in stack_name)
    return f"{(cleaned.strip('-') or 'idp')[:124]}-ocr"


#: A short connect timeout and few attempts, so a Textract endpoint that cannot be
#: reached (a VPC with neither an endpoint nor NAT) fails within the function's own
#: timeout instead of leaving CloudFormation waiting an hour for an answer.
CLIENT_CONFIG = Config(
    connect_timeout=5,
    read_timeout=60,
    retries={"mode": "standard", "max_attempts": 3},
)

#: Appended to a failure the stack can avoid by not creating the project.
SWITCH_HINT = (
    " To deploy without the Amazon Textract Insights OCR project, set the stack"
    " parameter EnableTextractInsightsOCRProject to 'false'; the 'textract-insights'"
    " OCR backend is then unavailable in this stack."
)


def failure_reason(exc):
    """The reason a failed create or update reports, with the way out where one
    applies: an endpoint that cannot be reached, or a call that is denied."""
    reason = str(exc)
    if isinstance(exc, ConnectTimeoutError):
        return (
            f"Could not reach Amazon Textract ({reason}). In a VPC, add a textract "
            "interface endpoint." + SWITCH_HINT
        )
    if isinstance(exc, ClientError) and exc.response.get("Error", {}).get("Code") in (
        "AccessDeniedException",
        "AccessDenied",
    ):
        return reason + SWITCH_HINT
    return reason


def _client():
    return boto3.client("textract", config=CLIENT_CONFIG)


def find_project_arn(client, name):
    """The ARN of the account's project called ``name``, or None."""
    kwargs = {"MaxResults": 100}
    while True:
        page = client.list_projects(**kwargs)
        for project in page.get("Projects", []):
            if project.get("ProjectName") == name:
                return project["ProjectArn"]
        token = page.get("NextToken")
        if not token:
            return None
        kwargs["NextToken"] = token


def find_or_create_project(client, name, stack_name):
    """The project's ARN, created if absent and its settings brought current."""
    arn = find_project_arn(client, name)
    if arn:
        client.update_project(
            ProjectArn=arn, ExtractionConfiguration=ocr_extraction_configuration()
        )
        logger.info("Textract Insights OCR project %s exists: %s", name, arn)
        return arn
    response = client.create_project(
        ProjectName=name,
        ProjectDescription=f"Pipeline mode OCR for IDP stack {stack_name}"[:300],
        ExtractionConfiguration=ocr_extraction_configuration(),
        # The same token for the same name, so a retried create is idempotent.
        ClientRequestToken=hashlib.sha256(name.encode()).hexdigest()[:64],
    )
    # For a project without blueprints CreateProject answers COMPLETED at once
    # (measured: GetProject reports COMPLETED from the first call), so unlike the
    # BDA OCR project there is no provisioning wait.
    if str(response.get("Status", "")).upper() == "FAILED":
        raise RuntimeError(f"Textract Insights reported project {name} FAILED")
    logger.info(
        "Created Textract Insights OCR project %s: %s", name, response["ProjectArn"]
    )
    return response["ProjectArn"]


def delete_project_by_name(client, name):
    """Delete the project called ``name`` if it exists. Never raises: a failed
    delete is logged and the stack's teardown carries on."""
    try:
        arn = find_project_arn(client, name)
        if arn:
            client.delete_project(ProjectArn=arn)
            logger.info("Deleted Textract Insights OCR project %s", arn)
    except Exception:
        logger.error(
            "Could not delete Textract Insights OCR project %s", name, exc_info=True
        )


def _unavailable(error):
    if isinstance(error, _UNAVAILABLE_ERRORS):
        return True
    if isinstance(error, ClientError):
        err = error.response.get("Error", {})
        if err.get("Code") in _UNAVAILABLE_CODES:
            return True
        return err.get("Code") == "AccessDeniedException" and _NOT_ALLOWLISTED in (
            err.get("Message") or ""
        )
    return False


def _name_to_delete(event, fallback):
    physical = event.get("PhysicalResourceId") or ""
    if physical.startswith(_PHYSICAL_ID_PREFIX):
        return physical[len(_PHYSICAL_ID_PREFIX) :] or fallback
    return fallback


def _may_degrade(event):
    """Whether an unavailable service may be answered with an empty ARN: on
    create, and on an update of a resource that never had a project."""
    if event.get("RequestType") == "Create":
        return True
    return (event.get("PhysicalResourceId") or "").startswith(_UNAVAILABLE_PREFIX)


def handler(event, context):
    logger.info("Event received: %s", sanitize_event_for_logging(event))
    props = event.get("ResourceProperties", {}) or {}
    stack_name = props.get("StackName") or os.environ.get("STACK_NAME", "")
    name = ocr_project_name(stack_name)
    physical_id = f"{_PHYSICAL_ID_PREFIX}{name}"
    try:
        client = _client()
        if event.get("RequestType") == "Delete":
            if not (event.get("PhysicalResourceId") or "").startswith(
                _UNAVAILABLE_PREFIX
            ):
                delete_project_by_name(client, _name_to_delete(event, name))
            arn = ""
        else:
            arn = find_or_create_project(client, name, stack_name)
        cfnresponse.send(
            event,
            context,
            cfnresponse.SUCCESS,
            {"ProjectArn": arn},
            physicalResourceId=physical_id,
        )
    except Exception as e:
        if _unavailable(e) and _may_degrade(event):
            logger.error(
                "Amazon Textract Insights is not available to this account in this "
                "Region (%s); returning an empty ProjectArn. The 'textract-insights' "
                "OCR backend will be unavailable in this stack.",
                e,
            )
            cfnresponse.send(
                event,
                context,
                cfnresponse.SUCCESS,
                {"ProjectArn": ""},
                physicalResourceId=f"{_UNAVAILABLE_PREFIX}{name}",
            )
            return
        logger.error(
            "Error managing the Textract Insights OCR project: %s", e, exc_info=True
        )
        reason = failure_reason(e)
        cfnresponse.send(
            event,
            context,
            cfnresponse.FAILED,
            {"Error": reason},
            physicalResourceId=physical_id,
            reason=reason,
        )
        raise
