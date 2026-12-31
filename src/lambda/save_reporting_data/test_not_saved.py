# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A data set a writer declines or fails to save is reported, and the call stays 200.

The handler sends several data sets to the reporting writer in one call. A writer
that declines (409) or fails (500) used to be dropped without a word: the call
answered "Successfully saved". It must still answer 200, because the workflow
tracker records an execution's metering as reported only on a 200, but the
failure is logged at ERROR and counted in a metric, per data set.
"""

import logging
import os
from unittest.mock import MagicMock, patch

import pytest
from index import handler

NOT_SAVED_METRIC = "ReportingDataNotSaved"

EVENT = {
    "document": {"id": "acme/W2.pdf", "input_key": "acme/W2.pdf"},
    "reporting_bucket": "reporting-bucket",
    "data_to_save": ["metering", "sections"],
}


def _data_sets(put_metric):
    """The ``DataSet`` of each ``ReportingDataNotSaved`` datapoint, in order."""
    assert all(c.args == (NOT_SAVED_METRIC, 1) for c in put_metric.call_args_list)
    return [c.kwargs["dimensions"][0]["Value"] for c in put_metric.call_args_list]


def _run(results, caplog):
    document = MagicMock()
    document.id = "acme/W2.pdf"
    reporter = MagicMock()
    reporter.save.return_value = results
    with (
        patch.dict(os.environ, {"STACK_NAME": "test-stack"}),
        patch.dict(os.environ, {"CONFIGURATION_TABLE_NAME": ""}),
        patch("index.Document.from_dict", return_value=document),
        patch("index.SaveReportingData", return_value=reporter),
        patch("index.put_metric") as put_metric,
        caplog.at_level(logging.ERROR),
    ):
        response = handler(dict(EVENT), {})
    return response, put_metric


@pytest.mark.unit
def test_a_declined_data_set_is_logged_and_counted_and_the_call_stays_200(caplog):
    response, put_metric = _run(
        [
            {"statusCode": 200, "body": "ok", "data_type": "metering"},
            {"statusCode": 409, "body": "held by another", "data_type": "sections"},
        ],
        caplog,
    )

    assert response["statusCode"] == 200
    assert response["notSaved"] == ["sections"]
    assert "Successfully" not in response["body"]
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert any("'sections'" in m and "409" in m and "acme/W2.pdf" in m for m in errors)
    assert _data_sets(put_metric) == ["sections"]


@pytest.mark.unit
def test_every_failed_data_set_is_counted_separately(caplog):
    response, put_metric = _run(
        [
            {"statusCode": 500, "body": "boom", "data_type": "metering"},
            {"statusCode": 409, "body": "held", "data_type": "sections"},
        ],
        caplog,
    )

    assert response["statusCode"] == 200
    assert response["notSaved"] == ["metering", "sections"]
    assert _data_sets(put_metric) == ["metering", "sections"]


@pytest.mark.unit
def test_all_saved_reports_success_and_counts_nothing(caplog):
    response, put_metric = _run(
        [
            {"statusCode": 200, "body": "ok", "data_type": "metering"},
            {"statusCode": 200, "body": "ok", "data_type": "sections"},
        ],
        caplog,
    )

    assert response == {
        "statusCode": 200,
        "body": "Successfully saved data to reporting bucket",
    }
    put_metric.assert_not_called()


@pytest.mark.unit
def test_a_failure_before_any_writer_is_logged_and_counted_per_data_set(caplog):
    """The catch-all answers 500 and now also counts each data set it lost."""
    with (
        patch.dict(os.environ, {"STACK_NAME": "test-stack"}),
        patch.dict(os.environ, {"CONFIGURATION_TABLE_NAME": ""}),
        patch("index.Document.from_dict", side_effect=ValueError("bad document")),
        patch("index.put_metric") as put_metric,
        caplog.at_level(logging.ERROR),
    ):
        response = handler(dict(EVENT), {})

    assert response["statusCode"] == 500
    assert _data_sets(put_metric) == ["metering", "sections"]
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert any("'metering'" in m and "acme/W2.pdf" in m for m in errors), errors


@pytest.mark.unit
def test_a_throttle_that_outlasts_the_retries_is_counted_not_lost(caplog):
    """End to end through the real writer: S3 answers SlowDown to every PutObject.

    Before the fix the writer's exception reached the catch-all, which answered
    500 with no metric, and the tracker logged a warning and moved on.
    """
    from botocore.exceptions import ClientError

    slow_down = ClientError(
        {
            "Error": {
                "Code": "SlowDown",
                "Message": "Please reduce your request rate.",
            },
            "ResponseMetadata": {"HTTPStatusCode": 503},
        },
        "PutObject",
    )
    s3 = MagicMock()
    s3.put_object.side_effect = slow_down
    event = {
        "document": {
            "id": "acme/W2.pdf",
            "input_key": "acme/W2.pdf",
            "initial_event_time": "2026-12-01T10:00:00Z",
            "workflow_execution_arn": "arn:aws:states:us-east-1:1:execution:sm:run-1",
            "metering": {"OCR/textract/analyze_document": {"pages": 1}},
        },
        "reporting_bucket": "reporting-bucket",
        "data_to_save": ["metering"],
    }
    sleeps = []
    with (
        patch.dict(os.environ, {"STACK_NAME": "", "CONFIGURATION_TABLE_NAME": ""}),
        patch("idp_common.reporting.save_reporting_data.boto3.client", return_value=s3),
        patch("idp_common.reporting.s3_retry.time.sleep", side_effect=sleeps.append),
        # Short waits, so the attempt limit rather than the wait budget ends it.
        patch(
            "idp_common.reporting.s3_retry.random.uniform",
            side_effect=lambda low, high: high / 100,
        ),
        patch("idp_common.reporting.save_reporting_data.emit_document_cost_metrics"),
        patch("index.put_metric") as put_metric,
        caplog.at_level(logging.ERROR),
    ):
        response = handler(event, {})

    assert response["statusCode"] == 200
    assert response["notSaved"] == ["metering"]
    from idp_common.reporting import s3_retry

    assert s3.put_object.call_count == s3_retry.MAX_ATTEMPTS
    assert len(sleeps) == s3_retry.MAX_ATTEMPTS - 1
    assert _data_sets(put_metric) == ["metering"]
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert any("'metering' was not saved" in m and "SlowDown" in m for m in errors)


@pytest.mark.unit
def test_an_earlier_object_left_is_logged_and_counted_but_not_named_not_saved(caplog):
    # The rows are saved, so the tracker still records the usage as reported, but
    # the earlier object counts the document twice: an ERROR and a datapoint.
    response, put_metric = _run(
        [
            {
                "statusCode": 200,
                "body": "ok",
                "data_type": "metering",
                "earlierObjectsLeft": ["metering/date=2026-12-01/old.parquet"],
            },
            {"statusCode": 200, "body": "ok", "data_type": "sections"},
        ],
        caplog,
    )
    assert response["statusCode"] == 200
    assert "notSaved" not in response
    assert _data_sets(put_metric) == ["metering"]
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert any("old.parquet" in m and "'metering'" in m for m in errors)


@pytest.mark.unit
def test_a_data_set_that_failed_and_left_an_earlier_object_is_reported_once(caplog):
    # One section's earlier object could not be removed, then another section's
    # write failed: the data set is not saved, and that is the one report.
    response, put_metric = _run(
        [
            {
                "statusCode": 500,
                "body": "Error saving sections: SlowDown",
                "data_type": "sections",
                "earlierObjectsLeft": ["document_sections/old.parquet"],
            },
        ],
        caplog,
    )
    assert response["notSaved"] == ["sections"]
    assert _data_sets(put_metric) == ["sections"]
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert len(errors) == 1
    assert "was not saved" in errors[0]
