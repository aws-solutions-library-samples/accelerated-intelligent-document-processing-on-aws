# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A Blueprint-mode job's status as its service reports it, and the reason text.

``BlueprintRuntime.get_invocation_status`` reports an unfinished job as unfinished,
which ``get_data_automation_invocation`` does not (it calls anything but a success
``failed``). ``timed_out_job_reason`` is the sentence the timed-out branch of the
invoke function fails with. The Textract Insights responses are the shapes measured
on a real job.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from idp_common.blueprints import runtime as rt

TI_PROJECT = "arn:aws:textract:us-west-2:111122223333:project/5291df9bd660"
BDA_PROJECT = "arn:aws:bedrock:us-west-2:111122223333:data-automation-project/a79bf3b6"


def _runtime(project, monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(rt, "textract_client", lambda: client)
    monkeypatch.setattr(rt.boto3, "client", lambda *_a, **_k: client)
    session = MagicMock()
    session.client.return_value.get_caller_identity.return_value = {
        "Account": "111122223333",
        "Arn": "arn:aws:iam::111122223333:user/x",
    }
    monkeypatch.setattr(rt.boto3, "Session", lambda: session)
    return rt.BlueprintRuntime(
        output_s3_uri="", dataAutomationProjectArn=project
    ), client


@pytest.mark.unit
class TestGetInvocationStatus:
    def test_textract_insights_reports_its_own_words(self, monkeypatch):
        runtime, client = _runtime(TI_PROJECT, monkeypatch)
        client.get_document_insights.return_value = {
            "Status": "FAILED",
            "ErrorType": "InternalServerError",
            "ErrorMessage": "Service experienced an internal service error.",
        }
        assert runtime.get_invocation_status("arn:job") == {
            "status": "FAILED",
            "error_type": "InternalServerError",
            "error_message": "Service experienced an internal service error.",
        }
        client.get_document_insights.assert_called_once_with(JobArn="arn:job")

    def test_an_unfinished_textract_job_is_not_called_failed(self, monkeypatch):
        runtime, client = _runtime(TI_PROJECT, monkeypatch)
        client.get_document_insights.return_value = {"Status": "IN_PROGRESS"}
        status = runtime.get_invocation_status("arn:job")
        assert status == {
            "status": "IN_PROGRESS",
            "error_type": None,
            "error_message": None,
        }

    def test_bda_reports_its_own_words(self, monkeypatch):
        runtime, client = _runtime(BDA_PROJECT, monkeypatch)
        client.get_data_automation_status.return_value = {
            "status": "ServiceError",
            "errorType": "InternalServerException",
            "errorMessage": "boom",
        }
        assert runtime.get_invocation_status("arn:inv") == {
            "status": "ServiceError",
            "error_type": "InternalServerException",
            "error_message": "boom",
        }
        client.get_data_automation_status.assert_called_once_with(
            invocationArn="arn:inv"
        )


@pytest.mark.unit
class TestTimedOutJobReason:
    SERVICE = "Amazon Textract Insights"
    JOB = "arn:aws:textract:us-west-2:111122223333:job/bf92676b"

    def test_a_failed_job_names_the_services_error(self):
        text = rt.timed_out_job_reason(
            self.SERVICE,
            self.JOB,
            {
                "status": "FAILED",
                "error_type": "InternalServerError",
                "error_message": "Try later.",
            },
            7200,
        )
        assert (
            text
            == "Amazon Textract Insights job bf92676b failed (FAILED): InternalServerError: Try later."
        )

    @pytest.mark.parametrize("word", ["IN_PROGRESS", "InProgress", "QUEUED", "CREATED"])
    def test_an_unfinished_job_is_still_running(self, word):
        text = rt.timed_out_job_reason(self.SERVICE, self.JOB, {"status": word}, 7200)
        assert "was still" in text and "7200-second wait" in text

    def test_a_finished_job_without_an_error_says_its_result_was_late(self):
        text = rt.timed_out_job_reason(
            self.SERVICE, self.JOB, {"status": "SUCCEEDED"}, 7200
        )
        assert text.endswith(
            "its result did not arrive before the 7200-second wait for its result (BDACallbackTimeoutSeconds) ended."
        )

    def test_no_job_and_no_status_are_both_stated(self):
        assert rt.timed_out_job_reason(self.SERVICE, None, None, 60).startswith(
            "No Amazon Textract Insights job was recorded"
        )
        assert "could not be read" in rt.timed_out_job_reason(
            self.SERVICE, self.JOB, None, None
        )

    def test_services_are_named_from_the_project(self):
        assert rt.service_name_for_project_arn(TI_PROJECT) == "Amazon Textract Insights"
        assert (
            rt.service_name_for_project_arn(BDA_PROJECT)
            == "Amazon Bedrock Data Automation"
        )
