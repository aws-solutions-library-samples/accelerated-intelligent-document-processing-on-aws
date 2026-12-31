# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Who is shown the stack trace in a failed fine-tuning job's ``errorMessage``.

The state machine records a failed step as ``Error: <Cause>``, and the ``Cause`` of a
failed Lambda step is that function's error payload, ``stackTrace`` included. Every
signed-in group may list and read the jobs, and only an Admin is shown stack traces
(the rule ``getStepFunctionExecution`` follows), so every other caller gets the error
type and message without the trace.
"""

import importlib.util
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("TRACKING_TABLE", "IDP-TrackingTable")

pytestmark = pytest.mark.unit


def _load_index():
    spec = importlib.util.spec_from_file_location(
        "finetuning_jobs_index_error_detail", Path(__file__).with_name("index.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["finetuning_jobs_index_error_detail"] = module
    spec.loader.exec_module(module)
    return module


index = _load_index()

FRAME = "/var/task/index.py"
CAUSE = json.dumps(
    {
        "errorMessage": "Test set has no labelled documents",
        "errorType": "ValueError",
        "requestId": "00000000-0000-0000-0000-000000000000",
        "stackTrace": [
            f'  File "{FRAME}", line 120, in lambda_handler\n    raise ValueError(...)\n'
        ],
    }
)
#: What ``MarkJobFailed`` in the state machine writes: ``States.Format('Error: {}',
#: $.error.Cause)``.
STORED = f"Error: {CAUSE}"


class _Table:
    def __init__(self, row):
        self.row = row

    def get_item(self, Key):
        return {"Item": dict(self.row)}

    def scan(self, **_):
        return {"Items": [dict(self.row)], "ConsumedCapacity": {"CapacityUnits": 1}}

    def update_item(self, **_):
        pass


@pytest.fixture
def failed_job(monkeypatch):
    row = {
        "PK": f"{index.FINETUNING_JOB_PREFIX}job-1",
        "SK": "metadata",
        "id": "job-1",
        "status": "FAILED",
        "errorMessage": STORED,
    }
    resource = MagicMock()
    resource.Table.return_value = _Table(row)
    monkeypatch.setattr(index, "dynamodb", resource)
    return row


def _call(field, arguments, groups):
    event = {
        "info": {"fieldName": field},
        "arguments": arguments,
        "identity": {"claims": {"cognito:groups": list(groups), "sub": "sub-1"}},
    }
    return index.lambda_handler(event, None)


def _get(groups):
    return _call("getFinetuningJob", {"jobId": "job-1"}, groups)["errorMessage"]


def _listed(groups):
    return _call("listFinetuningJobs", {}, groups)["items"][0]["errorMessage"]


@pytest.mark.parametrize("read", [_get, _listed], ids=["get", "list"])
@pytest.mark.parametrize(
    "groups", [("Author",), ("Viewer",), ("Reviewer",), ("Annotator",), ()]
)
def test_a_caller_who_is_not_an_admin_gets_no_stack_trace(failed_job, read, groups):
    shown = read(groups)
    assert "stackTrace" not in shown
    assert FRAME not in shown
    assert "Test set has no labelled documents" in shown
    assert "ValueError" in shown


@pytest.mark.parametrize("read", [_get, _listed], ids=["get", "list"])
def test_an_admin_is_shown_the_stack_trace(failed_job, read):
    assert read(("Admin",)) == STORED


def test_a_status_update_with_no_cognito_caller_returns_no_stack_trace(failed_job):
    # updateFinetuningJobStatus is the backend's own call and carries no claims.
    job = index.lambda_handler(
        {
            "info": {"fieldName": "updateFinetuningJobStatus"},
            "arguments": {"jobId": "job-1", "status": "FAILED", "errorMessage": STORED},
        },
        None,
    )
    assert FRAME not in job["errorMessage"]


def test_a_job_with_no_error_is_returned_unchanged(failed_job):
    failed_job.pop("errorMessage")
    failed_job["status"] = "COMPLETED"
    assert (
        _call("getFinetuningJob", {"jobId": "job-1"}, ("Viewer",))["errorMessage"]
        is None
    )
