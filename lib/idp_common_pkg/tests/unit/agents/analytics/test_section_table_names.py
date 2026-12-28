# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The analytics agent names the section tables the reporting writer creates.

The agent's schema prompt lists a ``document_sections_*`` table per configured
class. It used to build those names with a rule of its own, which turned a
space into ``_`` where the writer keeps it and never named the suffixed table
a class gets when another class already holds its default name. A prompt that
names a table that does not exist sends the agent into a query Athena refuses.

These tests run the real writer against a moto Glue catalog and hold the
prompt to the tables it created.
"""

import itertools
import os
from unittest.mock import MagicMock, patch

import boto3
import pyarrow as pa
import pytest
from moto import mock_aws

from idp_common.agents.analytics import schema_provider
from idp_common.agents.analytics.schema_provider import (
    get_database_overview,
    get_dynamic_document_sections_description,
    get_table_info,
)
from idp_common.config.schema_constants import X_AWS_IDP_DOCUMENT_TYPE
from idp_common.reporting.object_names import (
    alternate_section_table_name,
    resolve_section_table_name,
    section_table_location_path,
)
from idp_common.reporting.save_reporting_data import SaveReportingData

pytestmark = pytest.mark.unit

BUCKET = "reporting-bucket"
DATABASE = "reporting_db"


@pytest.fixture(autouse=True)
def _fresh_listing():
    getattr(schema_provider, "_section_table_cache", {}).clear()
    yield
    getattr(schema_provider, "_section_table_cache", {}).clear()


@pytest.fixture
def glue():
    with mock_aws():
        with patch.dict(
            os.environ,
            {
                "AWS_DEFAULT_REGION": "us-east-1",
                "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
                "AWS_SECRET_ACCESS_KEY": "testing",
                "ATHENA_DATABASE": DATABASE,
            },
        ):
            client = boto3.client("glue", region_name="us-east-1")
            client.create_database(DatabaseInput={"Name": DATABASE})
            yield client


def _write_tables(glue, classes):
    with patch("boto3.client", return_value=MagicMock()):
        saver = SaveReportingData(reporting_bucket=BUCKET)
    saver.glue_client = glue
    saver.database_name = DATABASE
    for class_name in classes:
        saver._create_or_update_glue_table(
            class_name, pa.schema([("document_id", pa.string())])
        )


def _tables(glue):
    return {
        t["Name"]: t["StorageDescriptor"]["Location"]
        for t in glue.get_tables(DatabaseName=DATABASE)["TableList"]
    }


def _config(classes):
    cfg = MagicMock()
    cfg.classes = [
        {X_AWS_IDP_DOCUMENT_TYPE: name, "description": f"{name} documents"}
        for name in classes
    ]
    return cfg


def _sql(name):
    return name if name.replace("_", "").isalnum() else f'"{name}"'


CLASSES = ["Bank-Statement", "bank_statement", "Bank Statement"]


def test_the_prompt_names_every_table_the_writer_created(glue):
    _write_tables(glue, CLASSES)
    tables = _tables(glue)
    assert alternate_section_table_name("bank_statement") in tables

    overview = get_database_overview(_config(CLASSES))
    sections = get_dynamic_document_sections_description(_config(CLASSES))

    for name in tables:
        assert f"`{_sql(name)}`" in overview, name
        assert f"`{_sql(name)}`" in sections, name
    assert "not created yet" not in overview


def test_each_named_table_is_described_as_its_own_class(glue):
    _write_tables(glue, CLASSES)
    for name, location in _tables(glue).items():
        info = get_table_info([_sql(name)], _config(CLASSES))
        owner = [
            c
            for c in CLASSES
            if location.endswith(section_table_location_path(c) + "/")
        ]
        assert len(owner) == 1
        assert f'**Class**: "{owner[0]}"' in info, (name, info)
        assert f"FROM {_sql(name)}" in info


def test_a_class_with_no_table_yet_is_named_as_the_writer_will_create_it(glue):
    _write_tables(glue, ["Bank-Statement"])
    overview = get_database_overview(_config(["Bank-Statement", "bank_statement"]))
    expected = alternate_section_table_name("bank_statement")
    assert f"`{expected}` (not created yet" in overview
    _write_tables(glue, ["bank_statement"])
    assert expected in _tables(glue)


def test_without_a_catalog_a_space_is_kept_as_the_writer_keeps_it():
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ATHENA_DATABASE", None)
        overview = get_database_overview(_config(["Bank Statement"]))
    assert '`"document_sections_bank statement"`' in overview
    assert "document_sections_bank_statement" not in overview


def test_an_unreachable_catalog_falls_back_to_the_default_names():
    with (
        patch.dict(os.environ, {"ATHENA_DATABASE": DATABASE}),
        patch("boto3.client", side_effect=RuntimeError("no route")),
    ):
        overview = get_database_overview(_config(["W2"]))
    assert "`document_sections_w2` -" in overview


def test_a_failed_listing_is_attempted_once_per_cache_period():
    with (
        patch.dict(os.environ, {"ATHENA_DATABASE": DATABASE}),
        patch("boto3.client", side_effect=RuntimeError("no route")) as client,
    ):
        get_database_overview(_config(["W2"]))
        get_table_info(["document_sections_w2"], _config(["W2"]))
        get_dynamic_document_sections_description(_config(["W2"]))
    assert client.call_count == 1


def test_the_resolver_agrees_with_the_writer_for_every_write_order(glue):
    # Every order of a set of colliding classes: the resolver applied to the
    # resulting catalog names, for each class, the table holding its data.
    classes = ["A-B", "a_b", "a b", "A_B"]
    for order in itertools.permutations(classes):
        for table in glue.get_tables(DatabaseName=DATABASE)["TableList"]:
            glue.delete_table(DatabaseName=DATABASE, Name=table["Name"])
        _write_tables(glue, order)
        tables = _tables(glue)
        for class_name in classes:
            name = resolve_section_table_name(class_name, tables)
            assert name is not None
            assert tables[name].endswith(
                section_table_location_path(class_name) + "/"
            ), (order, class_name, name)


def test_a_class_whose_names_both_hold_other_classes_is_left_out(glue):
    # Both of "a_b"'s names point at other classes' prefixes, so the writer
    # creates no table for it and the prompt names none.
    for name, prefix in (
        ("document_sections_a_b", "a-b"),
        (alternate_section_table_name("a_b"), "elsewhere"),
    ):
        glue.create_table(
            DatabaseName=DATABASE,
            TableInput={
                "Name": name,
                "StorageDescriptor": {
                    "Columns": [{"Name": "document_id", "Type": "string"}],
                    "Location": f"s3://{BUCKET}/document_sections/{prefix}/",
                },
            },
        )
    tables = _tables(glue)
    assert resolve_section_table_name("a_b", tables) is None

    overview = get_database_overview(_config(["A-B", "a_b"]))
    assert "`document_sections_a_b` - A-B documents" in overview
    assert alternate_section_table_name("a_b") not in overview
    assert "a_b documents" not in overview


def test_two_classes_with_one_free_name_are_told_it_is_shared(glue):
    # Neither class has a table, so both resolve to the same first free name;
    # the prompt says the name goes to whichever is reported first.
    classes = ["Bank-Statement", "bank_statement"]
    overview = get_database_overview(_config(classes))
    sections = get_dynamic_document_sections_description(_config(classes))
    for text in (overview, sections):
        assert text.count("`document_sections_bank_statement`") >= 2
        assert text.count("another class listed here has the same name") == 2
    alone = get_database_overview(_config(["Bank-Statement"]))
    assert "another class listed here" not in alone


def test_without_a_catalog_colliding_classes_are_told_they_share_a_name():
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ATHENA_DATABASE", None)
        overview = get_database_overview(_config(["Bank-Statement", "bank_statement"]))
    assert overview.count("another class listed here has the same name") == 2


def test_table_info_for_a_shared_name_names_the_other_class():
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("ATHENA_DATABASE", None)
        info = get_table_info(
            ["document_sections_bank_statement"],
            _config(["Bank-Statement", "bank_statement"]),
        )
    assert '**Class**: "Bank-Statement"' in info
    assert '**Shared name**: class(es) "bank_statement"' in info
    alone = get_table_info(["document_sections_w2"], _config(["W2"]))
    assert "Shared name" not in alone
