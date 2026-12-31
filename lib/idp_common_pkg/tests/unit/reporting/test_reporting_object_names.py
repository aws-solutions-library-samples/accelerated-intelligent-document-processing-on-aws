# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every document and every class gets reporting objects of its own.

The reporting writer names its S3 objects after the document id and its section
prefixes and Glue tables after the section class. Those names used to collapse
``/`` and ``_`` (and, for tables, ``-`` and ``_``), so two different documents
could write the same object and two different classes could take turns pointing
one table at their own data. These tests pin:

* the name encodings are injective, checked exhaustively over short strings of
  the characters that used to collapse, and keep the names earlier releases gave
  the common cases, so existing objects, prefixes and tables stay where they are;
* a write never replaces an object holding another document's rows, including
  one an earlier release wrote, and removes the same document's object under its
  earlier name so a document processed again is not counted twice;
* a section table is never pointed at another class's prefix: the second class
  gets a table of its own, while a change of reporting bucket alone still
  updates the table.
"""

import io
import itertools
import os
from unittest.mock import MagicMock, patch

import boto3
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from idp_common.models import Document, Section
from idp_common.reporting import s3_retry
from idp_common.reporting.object_names import (
    alternate_section_table_name,
    encode_name_component,
    legacy_document_name,
    legacy_section_table_name,
    legacy_section_type_prefix,
    section_type_prefix,
)
from idp_common.reporting.s3_retry import ReportingS3Retry
from idp_common.reporting.save_reporting_data import SaveReportingData

from .test_save_document_reviews import _review

pytestmark = pytest.mark.unit

BUCKET = "reporting-bucket"
DATABASE = "reporting_db"
MODULE = "idp_common.reporting.save_reporting_data"


def _corpus(alphabet, max_len):
    for length in range(1, max_len + 1):
        for chars in itertools.product(alphabet, repeat=length):
            yield "".join(chars)


class TestNameEncodings:
    def test_document_names_are_injective(self):
        corpus = list(_corpus("a/_\\~.2F5", 4))
        names = {encode_name_component(value) for value in corpus}
        assert len(names) == len(corpus)

    def test_the_earlier_document_names_were_not(self):
        # Guards the corpus above: it contains the collisions the old mapping had.
        assert legacy_document_name("p/n.pdf") == legacy_document_name("p_n.pdf")

    def test_document_names_never_contain_the_separator(self):
        for value in _corpus("a/_\\~. é", 3):
            assert "_" not in encode_name_component(value)

    def test_athena_hidden_names_are_not_produced(self):
        for value in ("_x.pdf", ".x.pdf", "/x.pdf"):
            assert encode_name_component(value)[0] not in "._"

    @pytest.mark.parametrize(
        "document_id", ["W2.pdf", "invoice-123.PDF", "package.pdf"]
    )
    def test_plain_document_ids_keep_their_earlier_names(self, document_id):
        assert encode_name_component(document_id) == legacy_document_name(document_id)

    def test_section_prefixes_are_injective_ignoring_case(self):
        corpus = {value.lower() for value in _corpus("a_/:-~ 2F", 4)}
        prefixes = {section_type_prefix(value) for value in corpus}
        assert len(prefixes) == len(corpus)

    @pytest.mark.parametrize(
        "section_type",
        [
            "W2",
            "Bank-Statement",
            "SHIFT_SCHEDULE",
            "US-drivers-licenses",
            "Homeowners-Insurance-Application",
            "scientific_publication",
            "Bank Statement",
        ],
    )
    def test_shipped_class_names_keep_their_prefix_and_table(self, section_type):
        assert section_type_prefix(section_type) == legacy_section_type_prefix(
            section_type
        )
        assert legacy_section_table_name(section_type) == (
            "document_sections_" + section_type.lower().replace("-", "_")
        )

    def test_a_long_key_is_named_by_its_digest_and_stays_injective(self):
        first = "가" * 300 + ".pdf"
        second = "가" * 299 + "나.pdf"
        names = {encode_name_component(first), encode_name_component(second)}
        assert len(names) == 2
        for name in names:
            assert name.startswith("~h")
            assert len(name) < 100
        assert not encode_name_component("가" * 10).startswith("~h")

    def test_the_alternate_table_name_differs_per_class(self):
        assert alternate_section_table_name("w-2") != alternate_section_table_name(
            "w_2"
        )
        assert alternate_section_table_name("W-2") == alternate_section_table_name(
            "w-2"
        )

    def test_the_alternate_table_name_needs_no_quoting(self):
        for section_type in ("Bank Statement", "a~b", "w/2", "é"):
            name = alternate_section_table_name(section_type)
            assert set(name) <= set("abcdefghijklmnopqrstuvwxyz0123456789_"), name


@pytest.fixture
def aws():
    with patch.dict(
        os.environ,
        {
            "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
            "AWS_SECRET_ACCESS_KEY": "testing",  # nosec B105 - moto placeholder
            "AWS_DEFAULT_REGION": "us-east-1",
        },
    ):
        with mock_aws():
            s3 = boto3.client("s3", region_name="us-east-1")
            s3.create_bucket(Bucket=BUCKET)
            glue = boto3.client("glue", region_name="us-east-1")
            glue.create_database(DatabaseInput={"Name": DATABASE})
            yield s3, glue


def _saver(s3, glue=None):
    with patch("boto3.client", return_value=MagicMock()):
        saver = SaveReportingData(reporting_bucket=BUCKET)
    saver.s3_client = s3
    if glue is not None:
        saver.glue_client = glue
        saver.database_name = DATABASE
    return saver


def _document(document_id, section_class="W2"):
    doc = Document(id=document_id, input_key=document_id)
    doc.initial_event_time = "2026-12-01T10:00:00Z"
    doc.sections = [
        Section(
            section_id="1",
            classification=section_class,
            page_ids=["1"],
            extraction_result_uri=f"s3://out/{document_id}/sections/1/result.json",
        )
    ]
    return doc


def _rows(s3, key):
    body = s3.get_object(Bucket=BUCKET, Key=key)["Body"].read()
    return pq.read_table(io.BytesIO(body)).to_pylist()


def _keys(s3, prefix=""):
    listed = s3.list_objects_v2(Bucket=BUCKET, Prefix=prefix).get("Contents", [])
    return sorted(obj["Key"] for obj in listed)


def _save_sections(saver, document, value):
    with patch(
        f"{MODULE}.get_json_content",
        return_value={"inference_result": {"name": value}},
    ):
        return saver.save_document_sections(document)


def _legacy_object(s3, key, document_id):
    table = pa.Table.from_pylist(
        [{"document_id": document_id, "inference_result.name": "victim"}]
    )
    buffer = io.BytesIO()
    pq.write_table(table, buffer)
    s3.put_object(Bucket=BUCKET, Key=key, Body=buffer.getvalue())


LEGACY_SECTION = "document_sections/w2/date=2026-12-01/{}_section_1.parquet"


class TestSectionObjects:
    def test_a_slash_and_an_underscore_give_two_objects(self, aws):
        s3, _ = aws
        saver = _saver(s3)
        _save_sections(saver, _document("acme/W2.pdf"), "first")
        _save_sections(saver, _document("acme_W2.pdf"), "second")

        keys = _keys(s3, "document_sections/")
        assert len(keys) == 2
        owners = sorted(_rows(s3, key)[0]["document_id"] for key in keys)
        assert owners == ["acme/W2.pdf", "acme_W2.pdf"]

    def test_an_earlier_release_object_of_another_document_is_kept(self, aws):
        # ``acme~2FW2.pdf`` is a legal key with no slash, so an earlier release
        # named its object exactly what ``acme/W2.pdf`` is named now.
        s3, _ = aws
        victim = "acme~2FW2.pdf"
        key = LEGACY_SECTION.format(legacy_document_name(victim))
        _legacy_object(s3, key, victim)

        result = _save_sections(_saver(s3), _document("acme/W2.pdf"), "other")

        assert _rows(s3, key) == [
            {"document_id": victim, "inference_result.name": "victim"}
        ]
        assert result["statusCode"] == 409
        assert "1 not saved" in result["body"]

    def test_an_object_that_cannot_be_read_is_not_replaced(self, aws):
        s3, _ = aws
        key = LEGACY_SECTION.format("acme~2FW2.pdf")
        _legacy_object(s3, key, "someone-else.pdf")
        saver = _saver(s3)
        real_get = s3.get_object

        def denied(**kwargs):
            if kwargs["Key"] == key:
                raise ClientError(
                    {"Error": {"Code": "AccessDenied", "Message": "kms"}}, "GetObject"
                )
            return real_get(**kwargs)

        with patch.object(s3, "get_object", side_effect=denied):
            result = _save_sections(saver, _document("acme/W2.pdf"), "other")

        assert result["statusCode"] == 409
        assert _rows(s3, key)[0]["document_id"] == "someone-else.pdf"

    def test_the_same_documents_earlier_object_is_replaced_not_duplicated(self, aws):
        s3, _ = aws
        legacy = LEGACY_SECTION.format(legacy_document_name("acme/W2.pdf"))
        _legacy_object(s3, legacy, "acme/W2.pdf")

        _save_sections(_saver(s3), _document("acme/W2.pdf"), "again")

        keys = _keys(s3, "document_sections/")
        assert legacy not in keys
        assert [_rows(s3, key)[0]["inference_result.name"] for key in keys] == ["again"]

    def test_an_earlier_object_holding_another_document_is_not_removed(self, aws):
        s3, _ = aws
        # The earlier name of acme/W2.pdf is acme_W2.pdf, which an earlier
        # release also gave the document acme_W2.pdf.
        legacy = LEGACY_SECTION.format("acme_W2.pdf")
        _legacy_object(s3, legacy, "acme_W2.pdf")

        _save_sections(_saver(s3), _document("acme/W2.pdf"), "mine")

        assert _rows(s3, legacy)[0]["document_id"] == "acme_W2.pdf"
        assert len(_keys(s3, "document_sections/")) == 2

    def test_a_reprocessed_document_overwrites_its_own_object(self, aws):
        s3, _ = aws
        saver = _saver(s3)
        _save_sections(saver, _document("acme/W2.pdf"), "first")
        _save_sections(saver, _document("acme/W2.pdf"), "second")

        keys = _keys(s3, "document_sections/")
        assert [_rows(s3, key)[0]["inference_result.name"] for key in keys] == [
            "second"
        ]

    def test_classes_differing_by_slash_and_underscore_use_two_prefixes(self, aws):
        s3, _ = aws
        saver = _saver(s3)
        _save_sections(saver, _document("a.pdf", "w/2"), "slash")
        _save_sections(saver, _document("a.pdf", "w_2"), "underscore")

        assert len({key.split("/")[1] for key in _keys(s3, "document_sections/")}) == 2


class TestOtherObjects:
    def test_the_same_executions_earlier_metering_object_is_replaced(self, aws):
        s3, _ = aws
        doc = _document("acme/W2.pdf")
        doc.metering = {"OCR/textract/analyze_document": {"pages": 1}}
        doc.workflow_execution_arn = "arn:aws:states:us-east-1:1:execution:sm:run_1"
        saver = _saver(s3)
        with patch(f"{MODULE}.emit_document_cost_metrics"):
            saver.save_metering_data(doc)
        (key,) = _keys(s3, "metering/")
        prefix = key.rsplit("/", 1)[0]
        legacy = f"{prefix}/acme_W2.pdf_exec_run_1_results.parquet"
        s3.copy_object(
            Bucket=BUCKET, Key=legacy, CopySource={"Bucket": BUCKET, "Key": key}
        )
        s3.delete_object(Bucket=BUCKET, Key=key)

        with patch(f"{MODULE}.emit_document_cost_metrics"):
            saver.save_metering_data(doc)

        assert _keys(s3, "metering/") == [key]

    def test_a_failed_existence_check_does_not_lose_the_write(self, aws):
        s3, _ = aws
        doc = _document("acme/W2.pdf")
        doc.metering = {"OCR/textract/analyze_document": {"pages": 1}}
        # Named by execution, so the second write goes to the same key.
        doc.workflow_execution_arn = "arn:aws:states:us-east-1:1:execution:sm:run-1"
        saver = _saver(s3)
        # No waiting between the retried checks.
        saver._s3_retry = ReportingS3Retry(
            sleep=lambda seconds: None, jitter=lambda low, high: high / 100
        )
        with patch(f"{MODULE}.emit_document_cost_metrics"):
            saver.save_metering_data(doc)
        throttled = ClientError(
            {"Error": {"Code": "SlowDown", "Message": "slow"}}, "HeadObject"
        )
        # The object is there, so the conditional write is refused and the
        # check runs, and fails however often it is retried.
        with (
            patch.object(s3, "head_object", side_effect=throttled) as head,
            patch(f"{MODULE}.emit_document_cost_metrics"),
        ):
            result = saver.save_metering_data(doc)
        (key,) = _keys(s3, "metering/")
        checked = [c.kwargs["Key"] for c in head.call_args_list]
        assert checked[: s3_retry.MAX_ATTEMPTS] == [key] * s3_retry.MAX_ATTEMPTS
        assert result["statusCode"] == 200
        assert len(_keys(s3, "metering/")) == 1

    def test_a_bucket_that_cannot_be_listed_still_takes_writes(self, aws):
        s3, _ = aws
        doc = _document("acme/W2.pdf")
        doc.metering = {"OCR/textract/analyze_document": {"pages": 1}}
        # Named by execution, so the second write goes to the same key.
        doc.workflow_execution_arn = "arn:aws:states:us-east-1:1:execution:sm:run-1"
        saver = _saver(s3)
        with patch(f"{MODULE}.emit_document_cost_metrics"):
            saver.save_metering_data(doc)
        forbidden = ClientError({"Error": {"Code": "403", "Message": ""}}, "HeadObject")
        with (
            patch.object(s3, "head_object", side_effect=forbidden) as head,
            patch(f"{MODULE}.emit_document_cost_metrics"),
        ):
            result = saver.save_metering_data(doc)
        (key,) = _keys(s3, "metering/")
        checked = [c.kwargs["Key"] for c in head.call_args_list]
        # Not retried: the first check of the key is its only one.
        assert checked.count(key) == 1
        assert result["statusCode"] == 200
        assert len(_keys(s3, "metering/")) == 1

    def test_a_refused_metering_write_is_reported_as_not_saved(self, aws):
        s3, _ = aws
        doc = _document("acme/W2.pdf")
        doc.metering = {"OCR/textract/analyze_document": {"pages": 1}}
        doc.workflow_execution_arn = "arn:aws:states:us-east-1:1:execution:sm:run_1"
        saver = _saver(s3)
        with patch(f"{MODULE}.emit_document_cost_metrics"):
            saver.save_metering_data(doc)
        (key,) = _keys(s3, "metering/")
        # The object is there now, so the conditional write is refused and the
        # owner check decides; it reports rows of more than one document.
        with (
            patch.object(saver, "_stored_document_digest", return_value="mixed"),
            patch.object(s3, "put_object", wraps=s3.put_object) as put,
            patch(f"{MODULE}.emit_document_cost_metrics"),
        ):
            result = saver.save_metering_data(doc)
        assert result["statusCode"] == 409
        assert _keys(s3, "metering/") == [key]
        assert [c.kwargs.get("IfNoneMatch") for c in put.call_args_list] == ["*"]

    def test_document_reviews_are_kept_apart_and_never_replaced(self, aws):
        s3, _ = aws
        victim = "acme~2FW2.pdf"
        key = f"document_reviews/date=2026-12-01/{victim}.parquet"
        _legacy_object(s3, key, victim)
        review = _review()
        doc = _document("acme/W2.pdf")

        result = _saver(s3).save_document_reviews(doc, review)

        assert result["statusCode"] == 409
        assert _rows(s3, key)[0]["document_id"] == victim


class TestSectionTables:
    def _schema(self):
        return pa.schema([("document_id", pa.string())])

    def _location(self, glue, name):
        return glue.get_table(DatabaseName=DATABASE, Name=name)["Table"][
            "StorageDescriptor"
        ]["Location"]

    def test_a_second_class_never_repoints_the_first_classes_table(self, aws):
        s3, glue = aws
        saver = _saver(s3, glue)
        assert saver._create_or_update_glue_table("Bank-Statement", self._schema())
        assert saver._create_or_update_glue_table("bank_statement", self._schema())
        # And again, which used to flip the table back and forth.
        saver._create_or_update_glue_table("Bank-Statement", self._schema())
        saver._create_or_update_glue_table("bank_statement", self._schema())

        legacy = legacy_section_table_name("bank_statement")
        assert self._location(glue, legacy) == (
            f"s3://{BUCKET}/document_sections/bank-statement/"
        )
        assert self._location(glue, alternate_section_table_name("bank_statement")) == (
            f"s3://{BUCKET}/document_sections/bank_statement/"
        )

    def test_a_class_keeps_its_table_when_the_bucket_changes(self, aws):
        s3, glue = aws
        saver = _saver(s3, glue)
        saver._create_or_update_glue_table("Bank-Statement", self._schema())
        saver.reporting_bucket = "moved-bucket"
        assert saver._create_or_update_glue_table("Bank-Statement", self._schema())
        assert self._location(glue, "document_sections_bank_statement") == (
            "s3://moved-bucket/document_sections/bank-statement/"
        )

    def test_a_crawler_location_without_a_trailing_slash_is_the_same_class(self, aws):
        s3, glue = aws
        glue.create_table(
            DatabaseName=DATABASE,
            TableInput={
                "Name": "document_sections_w2",
                "StorageDescriptor": {
                    "Columns": [{"Name": "document_id", "Type": "string"}],
                    "Location": f"s3://{BUCKET}/document_sections/w2",
                },
            },
        )
        _saver(s3, glue)._create_or_update_glue_table("W2", self._schema())
        names = [t["Name"] for t in glue.get_tables(DatabaseName=DATABASE)["TableList"]]
        assert names == ["document_sections_w2"]
