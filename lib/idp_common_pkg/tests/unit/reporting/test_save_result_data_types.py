# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Each result ``SaveReportingData.save`` returns names the data set it answers.

The reporting Lambda reports a data set a writer declined or failed to save,
and it can only name the data set if the result says which one it is.
"""

from unittest.mock import MagicMock, patch

import pytest

from idp_common.models import Document
from idp_common.reporting.save_reporting_data import SaveReportingData

pytestmark = pytest.mark.unit

# In the order save() writes them: metering first.
WRITERS = {
    "metering": "save_metering_data",
    "evaluation_results": "save_evaluation_results",
    "sections": "save_document_sections",
    "rule_validation_results": "save_rule_validation_results",
    "document_reviews": "save_document_reviews",
}


def test_every_result_carries_its_data_type():
    with patch("boto3.client", return_value=MagicMock()):
        saver = SaveReportingData(reporting_bucket="reporting-bucket")
    for data_type, method in WRITERS.items():
        setattr(
            saver,
            method,
            MagicMock(return_value={"statusCode": 409, "body": data_type}),
        )

    results = saver.save(Document(id="d"), list(WRITERS), review=object())

    assert [r["data_type"] for r in results] == list(WRITERS)
    assert all(r["statusCode"] == 409 and r["body"] == r["data_type"] for r in results)


def test_a_writer_with_nothing_to_save_adds_no_result():
    with patch("boto3.client", return_value=MagicMock()):
        saver = SaveReportingData(reporting_bucket="reporting-bucket")
    saver.save_metering_data = MagicMock(return_value=None)

    assert saver.save(Document(id="d"), ["metering"]) == []
