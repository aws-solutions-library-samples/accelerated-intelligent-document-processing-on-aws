# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Blueprint mode names the job's state when the wait for its result ends.

``InvokeDataAutomationStep`` waits for a job's completion event up to
``BDACallbackTimeoutSeconds``. A job can outlast that wait: an Amazon Textract
Insights job on a 33-page invoice ran 7,212 seconds and then reported
``InternalServerError``, 12 seconds after the 7,200-second wait had ended. The step
then failed with ``States.Timeout`` and an empty cause, and the service's reason was
rejected because the task no longer existed.

The invoke function now records the job it started on the document's task-token
row, and the timed-out branch reads the job's status back and fails naming it. The
messages asserted here are the ones Reports > Processing Flow shows for the step.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from tests.unit.lambdas._goldens import load_handler

JOB_ARN = (
    "arn:aws:textract:us-west-2:111122223333:job/bf92676b-46e6-425b-912d-da8ea8416cbf"
)
TI_PROJECT = "arn:aws:textract:us-west-2:111122223333:project/5291df9bd660"
BDA_PROJECT = (
    "arn:aws:bedrock:us-west-2:111122223333:data-automation-project/a79bf3b6f3b9"
)


@pytest.fixture
def invoke(monkeypatch):
    monkeypatch.setenv("TRACKING_TABLE", "tracking")
    monkeypatch.setenv("METRIC_NAMESPACE", "stack")
    module = load_handler("bda_invoke_timed_out_index", "bda_invoke_function/index.py")
    module.metrics = MagicMock()
    table = MagicMock()
    module._tracking_table = table
    document = MagicMock(input_key="batch/invoice.pdf", input_bucket="input")
    monkeypatch.setattr(module.Document, "load_document", lambda *a, **k: document)
    return module, table


def _timed_out_event(project=TI_PROJECT):
    return {
        "callback_timed_out": True,
        "callback_timeout_seconds": 7200,
        "working_bucket": "working",
        "BDAProjectArn": project,
        "document": {"id": "batch/invoice.pdf"},
    }


def _runtime_reporting(module, monkeypatch, status):
    runtime = MagicMock()
    runtime.get_invocation_status.return_value = status
    made = []

    def factory(**kwargs):
        made.append(kwargs)
        return runtime

    monkeypatch.setattr(module, "BlueprintRuntime", factory)
    return runtime, made


@pytest.mark.unit
class TestTheTimedOutBranch:
    def test_a_job_that_failed_is_named_with_the_services_error(
        self, invoke, monkeypatch
    ):
        module, table = invoke
        table.get_item.return_value = {"Item": {"TaskToken": "t", "JobArn": JOB_ARN}}
        runtime, made = _runtime_reporting(
            module,
            monkeypatch,
            {
                "status": "FAILED",
                "error_type": "InternalServerError",
                "error_message": "Service experienced an internal service error.",
            },
        )
        with pytest.raises(module.BlueprintJobTimedOut) as raised:
            module.handler(_timed_out_event(), None)
        message = str(raised.value)
        assert message.startswith(
            "Amazon Textract Insights job bf92676b-46e6-425b-912d-da8ea8416cbf failed"
        )
        assert (
            "InternalServerError: Service experienced an internal service error."
            in message
        )
        runtime.get_invocation_status.assert_called_once_with(JOB_ARN)
        assert made == [{"output_s3_uri": "", "dataAutomationProjectArn": TI_PROJECT}]
        table.get_item.assert_called_once_with(
            Key={"PK": "tasktoken#batch/invoice.pdf", "SK": "none"}, ConsistentRead=True
        )

    def test_a_job_still_running_says_so_and_names_the_bound(self, invoke, monkeypatch):
        module, table = invoke
        table.get_item.return_value = {"Item": {"JobArn": JOB_ARN}}
        _runtime_reporting(module, monkeypatch, {"status": "IN_PROGRESS"})
        with pytest.raises(module.BlueprintJobTimedOut) as raised:
            module.handler(_timed_out_event(), None)
        assert str(raised.value).startswith(
            "Amazon Textract Insights job bf92676b-46e6-425b-912d-da8ea8416cbf was still "
            "IN_PROGRESS when the 7200-second wait for its result "
            "(BDACallbackTimeoutSeconds) ended."
        )

    def test_a_bda_project_is_named_as_bda(self, invoke, monkeypatch):
        module, table = invoke
        table.get_item.return_value = {"Item": {"JobArn": "arn:x:invocation/abc"}}
        _runtime_reporting(module, monkeypatch, {"status": "InProgress"})
        with pytest.raises(module.BlueprintJobTimedOut) as raised:
            module.handler(_timed_out_event(BDA_PROJECT), None)
        assert str(raised.value).startswith("Amazon Bedrock Data Automation job abc ")

    def test_no_recorded_job_is_reported_without_a_lookup(self, invoke, monkeypatch):
        module, table = invoke
        table.get_item.return_value = {"Item": {"TaskToken": "t"}}
        runtime, made = _runtime_reporting(module, monkeypatch, {"status": "FAILED"})
        with pytest.raises(module.BlueprintJobTimedOut) as raised:
            module.handler(_timed_out_event(), None)
        assert str(raised.value).startswith(
            "No Amazon Textract Insights job was recorded"
        )
        assert made == []

    def test_a_status_lookup_error_still_fails_with_a_reason(self, invoke, monkeypatch):
        module, table = invoke
        table.get_item.return_value = {"Item": {"JobArn": JOB_ARN}}
        runtime, _ = _runtime_reporting(module, monkeypatch, None)
        runtime.get_invocation_status.side_effect = RuntimeError("AccessDenied")
        with pytest.raises(module.BlueprintJobTimedOut) as raised:
            module.handler(_timed_out_event(), None)
        assert "its status could not be read" in str(raised.value)

    def test_the_branch_starts_no_job(self, invoke, monkeypatch):
        module, table = invoke
        table.get_item.return_value = {"Item": {"JobArn": JOB_ARN}}
        _runtime_reporting(module, monkeypatch, {"status": "IN_PROGRESS"})
        started = MagicMock()
        monkeypatch.setattr(module, "invoke_data_automation", started)
        with pytest.raises(module.BlueprintJobTimedOut):
            module.handler(_timed_out_event(), None)
        started.assert_not_called()
        table.put_item.assert_not_called()


@pytest.mark.unit
class TestTheStartedJobIsRecorded:
    def test_the_job_arn_is_added_to_the_task_token_row(self, invoke, monkeypatch):
        module, table = invoke
        monkeypatch.setattr(
            module, "invoke_data_automation", lambda **_: {"invocationArn": JOB_ARN}
        )
        module.handler(
            {
                "working_bucket": "working",
                "BDAProjectArn": TI_PROJECT,
                "taskToken": "tok",
                "document": {"id": "batch/invoice.pdf"},
            },
            None,
        )
        table.update_item.assert_called_once_with(
            Key={"PK": "tasktoken#batch/invoice.pdf", "SK": "none"},
            UpdateExpression="SET JobArn = :j",
            ExpressionAttributeValues={":j": JOB_ARN},
        )

    def test_a_failure_to_record_does_not_fail_the_step(self, invoke, monkeypatch):
        module, table = invoke
        table.update_item.side_effect = RuntimeError("throttled")
        monkeypatch.setattr(
            module, "invoke_data_automation", lambda **_: {"invocationArn": JOB_ARN}
        )
        result = module.handler(
            {
                "working_bucket": "working",
                "BDAProjectArn": TI_PROJECT,
                "taskToken": "tok",
                "document": {"id": "batch/invoice.pdf"},
            },
            None,
        )
        assert result["bda_response"] == {"invocationArn": JOB_ARN}
