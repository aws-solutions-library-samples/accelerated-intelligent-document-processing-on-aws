# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Blueprint mode completion function, on both services' EventBridge events.

The Textract Insights events are copied from real jobs (bucket and key names
replaced). Their ``detail`` has Bedrock Data Automation's shape, which is why
one function resumes the waiting execution for both.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from tests.unit.lambdas._goldens import load_handler

TEXTRACT_SUCCEEDED = {
    "detail-type": "Document Insights Job Succeeded",
    "source": "aws.textract",
    "detail": {
        "job_id": "b5269ad0",
        "job_status": "SUCCESS",
        "input_s3_object": {"s3_bucket": "input", "name": "batch/lending_package.pdf"},
        "output_s3_location": {
            "s3_bucket": "working",
            "name": "batch/lending_package.pdf/bda_responses/b5269ad0/0",
        },
        "error_message": "",
    },
}

TEXTRACT_FAILED = {
    "detail-type": "Document Insights Job Failed With Client Error",
    "source": "aws.textract",
    "detail": {
        "job_id": "eb97ddc9",
        "job_status": "FAILED",
        "input_s3_object": {"s3_bucket": "input", "name": "batch/corrupt.pdf"},
        "output_s3_location": {"s3_bucket": "working", "name": "batch/corrupt.pdf/x/0"},
        "error_message": "Document format is invalid or not supported.",
    },
}


@pytest.fixture
def completion(monkeypatch):
    monkeypatch.setenv("TRACKING_TABLE", "tracking")
    monkeypatch.setenv("METRIC_NAMESPACE", "stack")
    module = load_handler(
        "bda_completion_events_index", "bda_completion_function/index.py"
    )
    module.tracking_table = MagicMock()
    module.tracking_table.get_item.return_value = {"Item": {"TaskToken": "tok"}}
    module.stepfunctions = MagicMock()
    module.metrics = MagicMock()
    return module


@pytest.mark.unit
def test_a_textract_success_resumes_the_execution(completion):
    completion.handler(TEXTRACT_SUCCEEDED, None)
    completion.tracking_table.get_item.assert_called_once_with(
        Key={"PK": "tasktoken#batch/lending_package.pdf", "SK": "none"},
        ConsistentRead=True,
    )
    call = completion.stepfunctions.send_task_success.call_args.kwargs
    assert call["taskToken"] == "tok"
    assert (
        json.loads(call["output"])["job_detail"]["output_s3_location"]["s3_bucket"]
        == "working"
    )
    completion.stepfunctions.send_task_failure.assert_not_called()


@pytest.mark.unit
def test_a_textract_failure_fails_the_task_with_textracts_message(completion):
    completion.handler(TEXTRACT_FAILED, None)
    call = completion.stepfunctions.send_task_failure.call_args.kwargs
    assert call["cause"] == "Document format is invalid or not supported."
    completion.stepfunctions.send_task_success.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize("status", ["SUCCEEDED", "PARTIAL_SUCCESS"])
def test_the_job_apis_success_words_are_success_too(completion, status):
    event = json.loads(json.dumps(TEXTRACT_SUCCEEDED))
    event["detail"]["job_status"] = status
    completion.handler(event, None)
    completion.stepfunctions.send_task_success.assert_called_once()


@pytest.mark.unit
def test_a_progress_event_neither_resumes_nor_fails_the_execution(completion):
    event = json.loads(json.dumps(TEXTRACT_SUCCEEDED))
    event["detail"]["job_status"] = "IN_PROGRESS"
    completion.handler(event, None)
    completion.stepfunctions.send_task_success.assert_not_called()
    completion.stepfunctions.send_task_failure.assert_not_called()
    completion.tracking_table.get_item.assert_not_called()


@pytest.mark.unit
def test_an_ocr_page_job_event_is_ignored(completion):
    """The textract-insights OCR backend's page jobs write to the same bucket the
    rule matches on, but they are polled and store no task token."""
    event = json.loads(json.dumps(TEXTRACT_SUCCEEDED))
    event["detail"]["output_s3_location"]["name"] = (
        "batch/lending_package.pdf/ocr/textract-insights/1/b5269ad0/0"
    )
    assert completion.handler(event, None)["statusCode"] == 200
    completion.tracking_table.get_item.assert_not_called()
    completion.stepfunctions.send_task_success.assert_not_called()


@pytest.mark.unit
def test_the_ocr_marker_is_the_path_the_ocr_service_writes(completion):
    """The marker is a literal in the Lambda; the path is built in idp_common.ocr.
    If the service's job prefix moves, OCR page events stop being recognised."""
    source = (
        Path(__file__).resolve().parents[3] / "idp_common" / "ocr" / "service.py"
    ).read_text()
    written = f"{{prefix}}{completion.OCR_JOB_OUTPUT_MARKER}{{page_id}}"
    assert written in source


@pytest.mark.unit
def test_the_non_terminal_statuses_match_the_librarys(completion):
    from idp_common.blueprints.textract_insights import NON_TERMINAL_STATUSES

    assert completion.NON_TERMINAL_STATUSES == NON_TERMINAL_STATUSES


@pytest.mark.unit
def test_the_rule_matches_these_events_by_source_detail_type_and_bucket():
    """The EventBridge pattern in the template, applied to the captured events
    with the same matching EventBridge does for these three fields."""
    import yaml

    class _Loader(yaml.SafeLoader):
        pass

    _Loader.add_multi_constructor("!", lambda loader, suffix, node: None)
    template = yaml.load(
        open(
            os.path.join(
                os.path.dirname(__file__),
                "../../../../../patterns/unified/template.yaml",
            )
        ),
        Loader=_Loader,
    )
    pattern = template["Resources"]["TextractInsightsEventRule"]["Properties"][
        "EventPattern"
    ]
    assert pattern["source"] == ["aws.textract"]
    prefix = pattern["detail-type"][0]["prefix"]
    for event in (TEXTRACT_SUCCEEDED, TEXTRACT_FAILED):
        assert event["detail-type"].startswith(prefix)
    assert not "AWS API Call via CloudTrail".startswith(prefix)
    assert "s3_bucket" in pattern["detail"]["output_s3_location"]
    for event in (TEXTRACT_SUCCEEDED, TEXTRACT_FAILED):
        assert "s3_bucket" in event["detail"]["output_s3_location"]
