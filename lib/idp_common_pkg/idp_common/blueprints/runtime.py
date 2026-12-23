# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import logging
import os
import time
import uuid
from typing import Optional

import boto3

from idp_common.blueprints.backend import (
    BACKEND_TEXTRACT_INSIGHTS,
    backend_for_project_arn,
)
from idp_common.blueprints.textract_insights import (
    NON_TERMINAL_STATUSES,
    start_document_insights,
    textract_client,
)
from idp_common.ocr.bda_ocr import build_profile_arn

logger = logging.getLogger(__name__)


class BlueprintRuntime:
    def __init__(
        self,
        output_s3_uri: str,
        dataAutomationProjectArn: Optional[str] = None,
        dataAutomationProfileArn: Optional[str] = None,
    ):
        self._output_s3_uri = output_s3_uri

        self._dataAutomationProjectArn = dataAutomationProjectArn

        # A Textract Insights project (blueprint_service: textract-insights) is run with
        # StartDocumentInsights, which takes no data automation profile.
        self._is_textract_insights = (
            backend_for_project_arn(dataAutomationProjectArn)
            == BACKEND_TEXTRACT_INSIGHTS
        )
        if self._is_textract_insights:
            self._dataAutomationProfileArn = None
            self._textract_client = textract_client()
            return

        self._dataAutomationProfileArn = dataAutomationProfileArn
        if not self._dataAutomationProfileArn:
            session = boto3.Session()
            region = os.environ.get("AWS_REGION", "us-east-1")
            identity = session.client("sts").get_caller_identity()
            account_id = identity.get("Account")

            # Build via the shared helper rather than formatting the ARN here.
            # The hand-rolled version hardcoded `arn:aws:` and used a naive
            # region.split("-")[0], which is wrong twice:
            #   * outside the commercial partition the ARN can never resolve —
            #     us-gov-west-1 yielded `arn:aws:...`, so every BDA invoke failed
            #     with "The provided ARN is invalid" (reported from a live
            #     GovCloud deployment, issue #527);
            #   * ap-* regions need the geo prefix `apac`, not `ap`.
            # build_profile_arn handles both; the partition comes from the caller
            # ARN (arn:<partition>:...) exactly as ocr/service.py derives it.
            partition = (
                (identity.get("Arn") or "arn:aws:").split(":")[1] or "aws"
            )  # arn-partition-ok: fallback used only to PARSE the partition out
            # `or ""` guards a missing Account: without it the ARN would read
            # "…:None:data-automation-profile/…" and fail opaquely at invoke time.
            self._dataAutomationProfileArn = build_profile_arn(
                region, account_id or "", partition
            )

        self._bda_client = boto3.client("bedrock-data-automation-runtime")

        return

    def invoke_data_automation_async(
        self, input_s3_uri: str, blueprintArn: Optional[str] = None
    ):
        if self._is_textract_insights:
            if blueprintArn:
                raise ValueError(
                    "A single-blueprint invocation is not supported for a Textract "
                    "Insights project; invoke the project instead."
                )
            return start_document_insights(
                project_arn=str(self._dataAutomationProjectArn),
                input_s3_uri=input_s3_uri,
                output_s3_uri=self._output_s3_uri,
                client=self._textract_client,
            )
        client_token = str(uuid.uuid4())
        payload = {
            "clientToken": client_token,
            "inputConfiguration": {"s3Uri": input_s3_uri},
            "outputConfiguration": {"s3Uri": self._output_s3_uri},
            "notificationConfiguration": {
                "eventBridgeConfiguration": {"eventBridgeEnabled": True}
            },
            "dataAutomationProfileArn": self._dataAutomationProfileArn,
        }
        if blueprintArn:
            blueprint = {
                "blueprintArn": blueprintArn,
            }
            payload["blueprints"] = [blueprint]
        elif self._dataAutomationProjectArn:
            payload["dataAutomationConfiguration"] = {
                "dataAutomationProjectArn": self._dataAutomationProjectArn,
                "stage": "LIVE",
            }

        response = self._bda_client.invoke_data_automation_async(**payload)
        logger.debug(
            f"Data automation job started with invocation ARN: {response['invocationArn']}"
        )
        return response

    def wait_data_automation_invocation(self, invocationArn: str, sleep_seconds=10):
        # Poll for job status until completion
        if self._is_textract_insights:
            # The statuses the completion function also treats as not yet final.
            while (
                str(
                    self._textract_client.get_document_insights(JobArn=invocationArn)[
                        "Status"
                    ]
                ).upper()
                in NON_TERMINAL_STATUSES
            ):
                time.sleep(sleep_seconds)
            return
        while True:
            status_response = self._bda_client.get_data_automation_status(
                invocationArn=invocationArn
            )

            status = status_response["status"]
            logger.debug(f"Current job status: {status}")

            if status in ["Success", "ServiceError", "ClientError"]:
                break

            # Wait before checking again
            time.sleep(sleep_seconds)

    def get_data_automation_invocation(self, invocationArn: str):
        if self._is_textract_insights:
            job = self._textract_client.get_document_insights(JobArn=invocationArn)
            if str(job.get("Status", "")).upper() in ("SUCCEEDED", "PARTIAL_SUCCESS"):
                # OutputConfiguration names the job's job_metadata.json; its
                # folder is the job's output location.
                uri = job.get("OutputConfiguration", {}).get("S3Uri", "")
                return {"status": "success", "output_location": uri.rsplit("/", 1)[0]}
            return {
                "status": "failed",
                "error_type": job.get("ErrorType"),
                "error_message": job.get("ErrorMessage"),
            }
        status_response = self._bda_client.get_data_automation_status(
            invocationArn=invocationArn
        )
        logger.debug(status_response)
        status = status_response["status"]
        # Process the results
        if status == "Success":
            logger.debug("Data extraction completed successfully!")
            logger.debug(
                f"Output location: {status_response['outputConfiguration']['s3Uri']}"
            )

            # Here you could download and process the extracted data
            # For example, using boto3 S3 client to download the results

            return {
                "status": "success",
                "output_location": status_response["outputConfiguration"]["s3Uri"],
            }
        else:
            logger.debug(
                f"Data extraction failed with error type: {status_response.get('errorType')}"
            )
            logger.debug(f"Error message: {status_response.get('errorMessage')}")

            return {
                "status": "failed",
                "error_type": status_response.get("errorType"),
                "error_message": status_response.get("errorMessage"),
            }

    def get_invocation_status(self, invocationArn: str) -> dict:
        """The job's status as its service reports it now, with any error it gives.

        Unlike :meth:`get_data_automation_invocation`, which reads a finished job's
        output and calls anything else ``failed``, this reports an unfinished job
        as unfinished. The keys are ``status`` (the service's own word, such as
        ``IN_PROGRESS``, ``FAILED`` or ``Success``), ``error_type`` and
        ``error_message`` (``None`` when the service gives none).
        """
        if self._is_textract_insights:
            job = self._textract_client.get_document_insights(JobArn=invocationArn)
            return {
                "status": str(job.get("Status", "")),
                "error_type": job.get("ErrorType"),
                "error_message": job.get("ErrorMessage"),
            }
        response = self._bda_client.get_data_automation_status(
            invocationArn=invocationArn
        )
        return {
            "status": str(response.get("status", "")),
            "error_type": response.get("errorType"),
            "error_message": response.get("errorMessage"),
        }

    def invoke_data_automation(
        self, input_s3_uri: str, blueprintArn: Optional[str] = None, sleep_seconds=10
    ):
        invocation_response = self.invoke_data_automation_async(
            input_s3_uri=input_s3_uri, blueprintArn=blueprintArn
        )
        invocationArn = invocation_response["invocationArn"]
        self.wait_data_automation_invocation(
            invocationArn=invocationArn, sleep_seconds=sleep_seconds
        )
        return self.get_data_automation_invocation(invocationArn=invocationArn)

    # TODO: Add utilities to fetch the BDA results


#: The name ``BlueprintRuntime`` had before Blueprint mode served two services.
BdaService = BlueprintRuntime


#: The services' names as a reader of a failure reason sees them.
SERVICE_NAMES = {
    BACKEND_TEXTRACT_INSIGHTS: "Amazon Textract Insights",
}
_BDA_SERVICE_NAME = "Amazon Bedrock Data Automation"


def service_name_for_project_arn(project_arn: Optional[str]) -> str:
    """``Amazon Textract Insights`` or ``Amazon Bedrock Data Automation``."""
    return SERVICE_NAMES.get(backend_for_project_arn(project_arn), _BDA_SERVICE_NAME)


def timed_out_job_reason(
    service: str,
    job_arn: Optional[str],
    status: Optional[dict],
    timeout_seconds: Optional[int],
) -> str:
    """Why Blueprint mode's wait for a job ended, in words a reader can act on.

    ``status`` is :meth:`BlueprintRuntime.get_invocation_status` for the job, or
    ``None`` when it could not be read. The wait is bounded by the stack
    parameter ``BDACallbackTimeoutSeconds``; a job can still be running when it
    ends, or can have failed with its report arriving after the wait ended.
    """
    job_id = (job_arn or "").rsplit("/", 1)[-1] or "unknown"
    waited = (
        f"the {timeout_seconds}-second wait for its result (BDACallbackTimeoutSeconds)"
        if timeout_seconds
        else "the wait for its result (BDACallbackTimeoutSeconds)"
    )
    if not job_arn:
        return f"No {service} job was recorded for this document before {waited} ended."
    if status is None:
        return (
            f"{service} job {job_id} did not report a result before {waited} ended, "
            "and its status could not be read."
        )
    word = str(status.get("status") or "")
    # Textract Insights says IN_PROGRESS; Bedrock Data Automation says InProgress.
    unfinished = {s.replace("_", "") for s in NON_TERMINAL_STATUSES} | {
        "RUNNING",
        "CREATED",
    }
    if word.replace("_", "").upper() in unfinished:
        return (
            f"{service} job {job_id} was still {word} when {waited} ended. "
            "The job may still fail or finish; its result is not used."
        )
    error = ": ".join(
        str(part)
        for part in (status.get("error_type"), status.get("error_message"))
        if part
    )
    if error:
        return f"{service} job {job_id} failed ({word}): {error}"
    return (
        f"{service} job {job_id} ended with status {word}, but its result did not "
        f"arrive before {waited} ended."
    )
