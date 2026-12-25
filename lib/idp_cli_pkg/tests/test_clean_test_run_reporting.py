# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Removing the reporting rows of Test Studio runs deleted earlier, through the
SDK and the CLI."""

import datetime
import io
from unittest.mock import MagicMock, Mock, patch

import boto3
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from click.testing import CliRunner
from moto import mock_aws

from idp_common.reporting.object_names import encode_name_component

pytestmark = pytest.mark.unit

REGION = "us-east-1"
BUCKET = "stack-reporting"
TABLE = "stack-tracking"
GONE = "w2-20261201-100000"
LIVE = "w2-20261224-100000"


def _parquet(document_id):
    buffer = io.BytesIO()
    pq.write_table(pa.table({"document_id": [document_id]}), buffer)
    return buffer.getvalue()


def _key(document_id):
    return (
        "evaluation_metrics/document_metrics/date=2026-12-24/"
        f"{encode_name_component(document_id)}_x_results.parquet"
    )


@pytest.fixture
def stack():
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET)
        for document_id in (f"{GONE}/a.pdf", f"{LIVE}/a.pdf", "inbox/a.pdf"):
            s3.put_object(
                Bucket=BUCKET, Key=_key(document_id), Body=_parquet(document_id)
            )
        ddb = boto3.resource("dynamodb", region_name=REGION)
        table = ddb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        table.put_item(Item={"PK": f"testrun#{LIVE}", "SK": "metadata"})
        with patch("idp_sdk._core.test_studio_processor.StackInfo") as info:
            instance = Mock()
            instance.region = REGION
            # A host with no Parameter Store contract: the stack's outputs answer.
            instance.contract_values.return_value = None
            instance._get_stack_outputs.return_value = {"S3ReportingBucketName": BUCKET}
            instance.get_resources.return_value = {"DocumentsTable": TABLE}
            info.return_value = instance
            s3.stack_info = instance
            yield s3


def _keys(s3):
    return {item["Key"] for item in s3.list_objects_v2(Bucket=BUCKET)["Contents"]}


def test_the_sdk_reports_by_default_and_deletes_only_a_gone_runs_rows(stack):
    from idp_sdk._core.test_studio_processor import TestStudioProcessor

    processor = TestStudioProcessor("stack", REGION)
    report = processor.delete_deleted_runs_reporting_rows()
    assert report["dryRun"] is True
    assert report["deleted"] == [_key(f"{GONE}/a.pdf")]
    assert len(_keys(stack)) == 3

    done = processor.delete_deleted_runs_reporting_rows(dry_run=False)
    assert done["deletedCount"] == 1
    assert _keys(stack) == {_key(f"{LIVE}/a.pdf"), _key("inbox/a.pdf")}


def test_the_cli_passes_the_window_and_only_deletes_with_apply():
    from idp_cli.cli import cli

    client = MagicMock()
    client.testing.delete_deleted_runs_reporting_rows.return_value = {
        "deletedCount": 2,
        "unverifiedCount": 1,
        "listedCount": 9,
        "deleted": ["a", "b"],
        "unverified": ["c"],
        "dryRun": True,
        "reportingBucket": BUCKET,
    }
    with patch("idp_sdk.IDPClient", return_value=client):
        result = CliRunner().invoke(
            cli,
            [
                "clean-test-run-reporting",
                "--stack-name",
                "stack",
                "--region",
                REGION,
                "--since",
                "2026-12-01",
            ],
        )
    assert result.exit_code == 0, result.output
    assert "Would delete 2" in result.output
    assert "--apply" in result.output
    client.testing.delete_deleted_runs_reporting_rows.assert_called_once_with(
        since=datetime.date(2026, 12, 1), until=None, dry_run=True
    )

    with patch("idp_sdk.IDPClient", return_value=client):
        result = CliRunner().invoke(
            cli,
            [
                "clean-test-run-reporting",
                "--stack-name",
                "stack",
                "--region",
                REGION,
                "--apply",
                "--force",
            ],
        )
    assert result.exit_code == 0, result.output
    assert (
        client.testing.delete_deleted_runs_reporting_rows.call_args.kwargs["dry_run"]
        is False
    )


def test_the_cli_refuses_a_malformed_date():
    from idp_cli.cli import cli

    result = CliRunner().invoke(
        cli,
        [
            "clean-test-run-reporting",
            "--stack-name",
            "s",
            "--region",
            REGION,
            "--since",
            "12/01",
        ],
    )
    assert result.exit_code == 1
    assert "YYYY-MM-DD" in result.output


def test_the_cli_says_when_pyarrow_is_missing():
    from idp_cli.cli import cli

    client = MagicMock()
    client.testing.delete_deleted_runs_reporting_rows.return_value = {
        "deletedCount": 0,
        "unverifiedCount": 3,
        "listedCount": 9,
        "deleted": [],
        "unverified": ["a", "b", "c"],
        "readerMissing": True,
        "dryRun": True,
        "reportingBucket": BUCKET,
    }
    with patch("idp_sdk.IDPClient", return_value=client):
        result = CliRunner().invoke(
            cli, ["clean-test-run-reporting", "--stack-name", "s", "--region", REGION]
        )
    assert result.exit_code == 0, result.output
    assert "pyarrow is not installed" in result.output
    assert "lib/idp_common_pkg[reporting]" in result.output


def test_the_sdk_reads_the_bucket_from_the_contract_first(stack):
    from idp_sdk._core.test_studio_processor import TestStudioProcessor

    stack.stack_info.contract_values.return_value = {"ReportingBucketName": BUCKET}
    stack.stack_info._get_stack_outputs.side_effect = AssertionError("not read")
    report = TestStudioProcessor("stack", REGION).delete_deleted_runs_reporting_rows()
    assert report["reportingBucket"] == BUCKET
    assert report["deleted"] == [_key(f"{GONE}/a.pdf")]


def test_apply_lists_the_folders_before_asking_and_deletes_nothing_when_declined():
    from idp_cli.cli import cli

    client = MagicMock()
    client.testing.delete_deleted_runs_reporting_rows.return_value = {
        "deletedCount": 4,
        "unverifiedCount": 0,
        "listedCount": 9,
        "deleted": ["a", "b", "c", "d"],
        "unverified": [],
        "readerMissing": False,
        "runs": [GONE],
        "dryRun": True,
        "reportingBucket": BUCKET,
    }
    with patch("idp_sdk.IDPClient", return_value=client):
        result = CliRunner().invoke(
            cli,
            [
                "clean-test-run-reporting",
                "--stack-name",
                "s",
                "--region",
                REGION,
                "--apply",
            ],
            input="n\n",
        )
    assert result.exit_code == 0, result.output
    assert result.output.index(GONE) < result.output.index("Do you want to proceed?")
    assert "name shape" in result.output
    calls = client.testing.delete_deleted_runs_reporting_rows.call_args_list
    assert [c.kwargs["dry_run"] for c in calls] == [True]
