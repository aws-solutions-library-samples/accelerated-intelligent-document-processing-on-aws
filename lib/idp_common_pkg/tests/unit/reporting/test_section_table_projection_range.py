# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The section tables the writer creates recognise dates with no fixed end.

Partition projection answers a query only for the dates in
``projection.date.range``. Earlier releases wrote ``2024-01-01,2030-12-31``, so a
row dated after 2030 would have been stored and never returned. A new table gets
the open-ended range, and a table an earlier release created is updated on the
writer's next save for its class.
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import boto3
import pyarrow as pa
import pytest
from moto import mock_aws

from idp_common.reporting.save_reporting_data import (
    SECTION_PROJECTION_DATE_RANGE,
    SaveReportingData,
)

pytestmark = pytest.mark.unit

BUCKET = "reporting-bucket"
DATABASE = "reporting_db"
TABLE = "document_sections_w2"
FIXED_END = "2024-01-01,2030-12-31"


@pytest.fixture
def glue():
    with patch.dict(
        os.environ,
        {
            "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
            "AWS_SECRET_ACCESS_KEY": "testing",  # nosec B105 - moto placeholder
            "AWS_DEFAULT_REGION": "us-east-1",
        },
    ):
        with mock_aws():
            client = boto3.client("glue", region_name="us-east-1")
            client.create_database(DatabaseInput={"Name": DATABASE})
            yield client


def _saver(glue):
    with patch("boto3.client", return_value=MagicMock()):
        saver = SaveReportingData(reporting_bucket=BUCKET)
    saver.glue_client = glue
    saver.database_name = DATABASE
    return saver


def _schema():
    return pa.schema([("document_id", pa.string())])


def _parameters(glue):
    return glue.get_table(DatabaseName=DATABASE, Name=TABLE)["Table"]["Parameters"]


def test_the_range_has_no_fixed_end():
    start, end = SECTION_PROJECTION_DATE_RANGE.split(",")
    assert start == "2024-01-01"
    assert end.startswith("NOW")


def test_a_new_table_gets_the_open_ended_range(glue):
    assert _saver(glue)._create_or_update_glue_table("W2", _schema())
    assert _parameters(glue)["projection.date.range"] == SECTION_PROJECTION_DATE_RANGE


def test_an_earlier_tables_fixed_end_is_replaced_on_the_next_write(glue):
    saver = _saver(glue)
    saver._create_or_update_glue_table("W2", _schema())
    table = glue.get_table(DatabaseName=DATABASE, Name=TABLE)["Table"]
    parameters = dict(table["Parameters"])
    parameters["projection.date.range"] = FIXED_END
    # A parameter a crawler recorded, which the update must keep.
    parameters["CrawlerSchemaSerializerVersion"] = "1.0"
    glue.update_table(
        DatabaseName=DATABASE,
        TableInput={
            "Name": TABLE,
            "Description": table.get("Description", ""),
            "StorageDescriptor": table["StorageDescriptor"],
            "PartitionKeys": table["PartitionKeys"],
            "TableType": table["TableType"],
            "Parameters": parameters,
        },
    )

    # Same columns, location and description: only the range differs.
    assert saver._create_or_update_glue_table("W2", _schema()) is True

    stored = _parameters(glue)
    assert stored["projection.date.range"] == SECTION_PROJECTION_DATE_RANGE
    assert stored["CrawlerSchemaSerializerVersion"] == "1.0"


def test_a_current_table_is_not_updated_again(glue):
    saver = _saver(glue)
    saver._create_or_update_glue_table("W2", _schema())
    with patch.object(glue, "update_table") as update:
        assert saver._create_or_update_glue_table("W2", _schema()) is False
    update.assert_not_called()


def test_a_crawler_parameter_alone_does_not_update_the_table(glue):
    saver = _saver(glue)
    saver._create_or_update_glue_table("W2", _schema())
    table = glue.get_table(DatabaseName=DATABASE, Name=TABLE)["Table"]
    parameters = {**table["Parameters"], "classification": "something-else"}
    glue.update_table(
        DatabaseName=DATABASE,
        TableInput={
            "Name": TABLE,
            "Description": table.get("Description", ""),
            "StorageDescriptor": table["StorageDescriptor"],
            "PartitionKeys": table["PartitionKeys"],
            "TableType": table["TableType"],
            "Parameters": parameters,
        },
    )
    with patch.object(glue, "update_table") as update:
        saver._create_or_update_glue_table("W2", _schema())
    update.assert_not_called()
