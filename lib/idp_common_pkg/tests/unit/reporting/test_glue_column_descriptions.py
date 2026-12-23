# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Glue descriptions on the ``document_sections_<class>`` tables.

The class and attribute descriptions in configuration are written to the
section table's ``Description`` and to each column's ``Comment``, so catalog
consumers such as Athena, AWS Context and Amazon Quick see what a column means.

Two properties matter beyond "the comment is there":

* **Fill, never rewrite.** Two configuration versions can describe the same
  attribute differently, and each document is reported under its own version.
  Rewriting on difference would run ``UpdateTable``, and archive a table
  version, on alternate saves. A comment written in the catalog by hand is kept
  for the same reason.
* **Existing tables are backfilled.** A table created before this change has
  no comments, and the next document of that class fills them in one update.
"""

import os
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

from idp_common.config.models import IDPConfig
from idp_common.reporting.save_reporting_data import SaveReportingData
from idp_common.reporting.schema_columns import (
    GLUE_COLUMN_COMMENT_MAX,
    STANDARD_SECTION_COLUMN_COMMENTS,
    find_class_schema,
    iter_schema_columns,
    legacy_section_table_description,
    section_column_comments,
    section_table_description,
)

pytestmark = pytest.mark.unit

DATABASE = "reporting_db"
SECTION = "BankStatement"
TABLE = "document_sections_bankstatement"


def bank_statement_class(account_description="The account number"):
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SECTION,
        "x-aws-idp-document-type": SECTION,
        "type": "object",
        "description": "A periodic statement of a bank account.",
        "$defs": {
            "Address": {
                "type": "object",
                "properties": {
                    "City": {"type": "string", "description": "City of the address"}
                },
            }
        },
        "properties": {
            "AccountNumber": {"type": "string", "description": account_description},
            "Holder": {
                "type": "object",
                "properties": {
                    "Name": {"type": "string", "description": "Account holder name"},
                    "Address": {"$ref": "#/$defs/Address"},
                },
            },
            "Transactions": {
                "type": "array",
                "description": "Every transaction in the period",
                "items": {
                    "type": "object",
                    "properties": {"Date": {"type": "string"}, "Amount": {}},
                },
            },
            "Undocumented": {"type": "string"},
        },
    }


INFERENCE_RESULT = {
    "AccountNumber": "123",
    "Holder": {"Name": "Jane", "Address": {"City": "Seattle"}},
    "Transactions": [{"Date": "2025-01-01", "Amount": "5"}],
    "Undocumented": "x",
}


class TestSchemaColumns:
    def test_columns_follow_the_writer_naming(self):
        columns = {
            c.path: c
            for c in iter_schema_columns(
                bank_statement_class()["properties"],
                defs=bank_statement_class()["$defs"],
            )
        }
        assert set(columns) == {
            "inference_result.accountnumber",
            "inference_result.holder.name",
            "inference_result.holder.address.city",
            "inference_result.transactions",
            "inference_result.undocumented",
        }
        assert columns["inference_result.holder.address.city"].description == (
            "City of the address"
        )
        transactions = columns["inference_result.transactions"]
        assert transactions.is_list
        assert transactions.item_names == ("Date", "Amount")

    def test_a_ref_property_overrides_its_definition(self):
        props = {"Home": {"$ref": "#/$defs/A", "description": "Home address"}}
        defs = {"A": {"type": "string", "description": "Generic address"}}
        (column,) = iter_schema_columns(props, defs=defs)
        assert column.description == "Home address"

    def test_comments_cover_standard_and_described_columns_only(self):
        comments = section_column_comments(bank_statement_class())
        assert comments["inference_result.accountnumber"] == "The account number"
        assert comments["inference_result.transactions"] == (
            "JSON array. Every transaction in the period"
        )
        assert "inference_result.undocumented" not in comments
        assert STANDARD_SECTION_COLUMN_COMMENTS.keys() <= comments.keys()

    def test_comments_are_single_line_and_within_the_glue_limit(self):
        long_text = "line one\n  line two " + "x" * 400
        comment = section_column_comments(bank_statement_class(long_text))[
            "inference_result.accountnumber"
        ]
        assert "\n" not in comment
        assert comment.startswith("line one line two ")
        assert len(comment) == GLUE_COLUMN_COMMENT_MAX
        assert comment.endswith("…")

    def test_the_class_is_found_ignoring_case(self):
        classes = [{"x-aws-idp-document-type": "Payslip"}, bank_statement_class()]
        assert find_class_schema(classes, "bankstatement")["$id"] == SECTION
        assert find_class_schema(classes, "PAYSLIP") == classes[0]
        assert find_class_schema(classes, "W2") is None
        assert find_class_schema(classes, None) is None

    def test_the_table_description_uses_the_class_description(self):
        text = section_table_description(SECTION, bank_statement_class())
        assert "A periodic statement of a bank account." in text
        assert section_table_description(SECTION, None) == (
            legacy_section_table_description(SECTION)
        )


class RecordingGlue:
    """A moto Glue client that counts ``update_table`` calls."""

    def __init__(self, client):
        self._client = client
        self.updates = 0

    def get_table(self, **kwargs):
        return self._client.get_table(**kwargs)

    def create_table(self, **kwargs):
        return self._client.create_table(**kwargs)

    def update_table(self, **kwargs):
        self.updates += 1
        return self._client.update_table(**kwargs)

    def table(self):
        return self._client.get_table(DatabaseName=DATABASE, Name=TABLE)["Table"]

    def comments(self):
        return {
            c["Name"].lower(): c.get("Comment")
            for c in self.table()["StorageDescriptor"]["Columns"]
        }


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
            yield RecordingGlue(client)


def make_saver(glue_client, classes):
    with patch("boto3.client", return_value=MagicMock()):
        saver = SaveReportingData(
            reporting_bucket="reporting-bucket", config=IDPConfig(classes=classes)
        )
    saver.glue_client = glue_client
    saver.database_name = DATABASE
    return saver


def save(saver):
    record = saver._flatten_json_data(
        {
            "document_id": "doc-1",
            "section_id": "1",
            "timestamp": "2025-01-01T00:00:00",
            "inference_result": INFERENCE_RESULT,
        }
    )
    return saver._create_or_update_glue_table(
        SECTION, saver._create_dynamic_schema([record])
    )


class TestSectionTableDescriptions:
    def test_a_new_table_carries_the_configuration_descriptions(self, glue):
        assert save(make_saver(glue, [bank_statement_class()])) is True

        comments = glue.comments()
        assert comments["inference_result.accountnumber"] == "The account number"
        assert comments["inference_result.holder.address.city"] == (
            "City of the address"
        )
        assert (
            comments["document_id"] == STANDARD_SECTION_COLUMN_COMMENTS["document_id"]
        )
        assert comments["inference_result.undocumented"] is None
        assert "A periodic statement" in glue.table()["Description"]

    def test_a_table_created_without_descriptions_is_backfilled_once(self, glue):
        assert save(make_saver(glue, [])) is True
        assert glue.comments()["inference_result.accountnumber"] is None
        assert glue.table()["Description"] == legacy_section_table_description(SECTION)

        saver = make_saver(glue, [bank_statement_class()])
        assert save(saver) is True
        assert glue.updates == 1
        assert glue.comments()["inference_result.accountnumber"] == (
            "The account number"
        )
        assert "A periodic statement" in glue.table()["Description"]

        assert save(saver) is False
        assert glue.updates == 1

    def test_a_class_description_alone_is_enough_to_backfill(self, glue):
        undescribed_class = bank_statement_class()
        del undescribed_class["description"]
        save(make_saver(glue, [undescribed_class]))
        assert glue.table()["Description"] == legacy_section_table_description(SECTION)

        assert save(make_saver(glue, [bank_statement_class()])) is True
        assert glue.updates == 1
        assert "A periodic statement" in glue.table()["Description"]

    def test_legacy_text_under_another_casing_is_still_backfilled(self, glue):
        # The table name is lowercased, so an earlier document classified as
        # "bankstatement" wrote its legacy text to the same table.
        saver = make_saver(glue, [])
        record = saver._flatten_json_data({"document_id": "d", "section_id": "1"})
        saver._create_or_update_glue_table(
            SECTION.lower(), saver._create_dynamic_schema([record])
        )
        assert glue.table()["Description"] == legacy_section_table_description(
            SECTION.lower()
        )

        save(make_saver(glue, [bank_statement_class()]))
        assert "A periodic statement" in glue.table()["Description"]

    def test_legacy_text_in_two_casings_does_not_churn(self, glue):
        # A class with no description yields legacy text in the casing the
        # document arrived in; alternating casings must not update the table.
        record_saver = make_saver(glue, [])
        record = record_saver._flatten_json_data(
            {"document_id": "d", "section_id": "1"}
        )
        schema = record_saver._create_dynamic_schema([record])
        record_saver._create_or_update_glue_table(SECTION, schema)
        for label in (SECTION.lower(), SECTION, SECTION.lower()):
            assert record_saver._create_or_update_glue_table(label, schema) is False
        assert glue.updates == 0

    def test_a_different_configuration_version_does_not_rewrite(self, glue):
        save(make_saver(glue, [bank_statement_class("Version one text")]))

        other = make_saver(glue, [bank_statement_class("Version two text")])
        assert save(other) is False
        assert glue.updates == 0
        assert glue.comments()["inference_result.accountnumber"] == ("Version one text")

    def test_a_description_written_in_the_catalog_is_kept(self, glue):
        save(make_saver(glue, []))
        table = glue.table()
        glue._client.update_table(
            DatabaseName=DATABASE,
            TableInput={
                "Name": TABLE,
                "Description": "Curated by the data team",
                "StorageDescriptor": table["StorageDescriptor"],
                "PartitionKeys": table["PartitionKeys"],
                "TableType": table["TableType"],
                "Parameters": table["Parameters"],
            },
        )

        save(make_saver(glue, [bank_statement_class()]))
        assert glue.table()["Description"] == "Curated by the data team"
        assert glue.comments()["inference_result.accountnumber"] == (
            "The account number"
        )
