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
        patch("index.put_metric", create=True) as put_metric,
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
    put_metric.assert_called_once_with(
        NOT_SAVED_METRIC, 1, dimensions=[{"Name": "DataSet", "Value": "sections"}]
    )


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
    assert [c.kwargs["dimensions"][0]["Value"] for c in put_metric.call_args_list] == [
        "metering",
        "sections",
    ]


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
