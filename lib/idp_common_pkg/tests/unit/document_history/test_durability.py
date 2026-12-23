# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A document's history survives Reprocess from every start and a row rewrite.

Against moto: the real tracking-table service, the output and input buckets and
the document queue, so what is asserted is what the table holds afterwards.
"""

import json

import boto3
import pytest
from moto import mock_aws

from idp_common.document_history import DocumentHistoryEntry, DocumentHistoryStore
from idp_common.dynamodb.service import DocumentDynamoDBService
from idp_common.models import Document, Page, Section, Status
from idp_common.run_plan.reprocess import QUEUED, ReprocessService
from idp_common.run_plan.steps import BEGINNING, START_ALIASES, steps_for_mode

from ._table import REGION, TRACKING_TABLE, create_tracking_table, history_items

KEY = "acme/statement.pdf"
IN_BUCKET = "durability-input"
OUT_BUCKET = "durability-output"
WORKING_BUCKET = "durability-working"
TTL = 1_900_000_000
#: A field edit saved before the history existed (no ``historyId``).
OLD_EDIT = {
    "timestamp": "2026-03-01T10:00:00+00:00",
    "editedBy": "old-editor",
    "predictionEdits": {
        "changedFields": ["Total"],
        "changeCount": 1,
        "diffs": {"Total": {"originalValue": 1, "newValue": 2}},
    },
}


def _starts():
    """Every step a reprocess may start at, and every alias of one."""
    return [s.id for s in steps_for_mode("pipeline")] + sorted(START_ALIASES)


def _document():
    document = Document(
        id=KEY,
        input_key=KEY,
        input_bucket=IN_BUCKET,
        output_bucket=OUT_BUCKET,
        status=Status.COMPLETED,
        config_version="default",
        queued_time="2026-01-01T00:00:00+00:00",
        initial_event_time="2026-01-01T00:00:00+00:00",
        start_time="2026-01-01T00:00:00+00:00",
        completion_time="2026-01-01T00:05:00+00:00",
        workflow_execution_arn="arn:execution:old",
    )
    document.pages["1"] = Page(
        page_id="1",
        image_uri=f"s3://{OUT_BUCKET}/{KEY}/pages/1/image.jpg",
        parsed_text_uri=f"s3://{OUT_BUCKET}/{KEY}/pages/1/result.json",
        classification="Invoice",
    )
    document.sections.append(
        Section(
            section_id="1",
            classification="Invoice",
            page_ids=["1"],
            extraction_result_uri=f"s3://{OUT_BUCKET}/{KEY}/sections/1/result.json",
        )
    )
    document.num_pages = 1
    return document


@pytest.fixture
def env(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("AWS_REGION", REGION)
        monkeypatch.delenv("DOCUMENT_HISTORY_TABLE", raising=False)
        monkeypatch.delenv("TRACKING_TABLE", raising=False)
        table = create_tracking_table()
        s3 = boto3.client("s3", region_name=REGION)
        for bucket in (IN_BUCKET, OUT_BUCKET, WORKING_BUCKET):
            s3.create_bucket(Bucket=bucket)
        s3.put_object(Bucket=IN_BUCKET, Key=KEY, Body=b"%PDF")
        for name in ("pages/1/image.jpg", "pages/1/result.json"):
            s3.put_object(Bucket=OUT_BUCKET, Key=f"{KEY}/{name}", Body=b"{}")
        s3.put_object(
            Bucket=OUT_BUCKET,
            Key=f"{KEY}/sections/1/result.json",
            Body=json.dumps(
                {"inference_result": {"Total": 2}, "_editHistory": [OLD_EDIT]}
            ),
        )
        sqs = boto3.client("sqs", region_name=REGION)
        queue_url = sqs.create_queue(QueueName="durability-queue")["QueueUrl"]
        documents = DocumentDynamoDBService(table_name=TRACKING_TABLE)
        documents.create_document(_document(), expires_after=TTL)
        # The run writes the pages and sections onto the row.
        documents.update_document(_document())
        store = DocumentHistoryStore(TRACKING_TABLE)
        assert store.record(
            DocumentHistoryEntry.new(
                KEY, "uploaded", source="doc", source_id="v:1", now_ms=1_700_000_000_000
            )
        )
        service = ReprocessService(
            document_service=documents,
            sqs_client=sqs,
            queue_url=queue_url,
            s3=s3,
            input_bucket=IN_BUCKET,
            output_bucket=OUT_BUCKET,
            working_bucket=WORKING_BUCKET,
            history_store=store,
        )
        yield type(
            "Env",
            (),
            {"table": table, "service": service, "documents": documents, "s3": s3},
        )


def _events(env):
    return sorted(item["Event"] for item in history_items(env.table, KEY))


@pytest.mark.unit
@pytest.mark.parametrize("start", _starts())
def test_survives_reprocess_from_each_start(env, start):
    (outcome,) = env.service.reprocess([KEY], start=start)
    assert outcome.status == QUEUED, outcome
    events = _events(env)
    # The entry from before is still there, and the run is recorded.
    assert "uploaded" in events and events.count("reprocessed") == 1
    if outcome.start_step in (BEGINNING, "classification", "extraction"):
        # Those starts delete the section result: its old edit was copied first.
        assert "field_edited" in events
        (edit,) = [
            i for i in history_items(env.table, KEY) if i["Event"] == "field_edited"
        ]
        assert edit["Legacy"] is True and int(edit["ExpiresAfter"]) == TTL


@pytest.mark.unit
def test_survives_create_document_put(env):
    env.documents.create_document(_document(), expires_after=TTL + 10)
    assert _events(env) == ["uploaded"]


@pytest.mark.unit
def test_reprocessed_entry_recorded_once(env):
    env.service.reprocess([KEY], start=BEGINNING)
    (item,) = [i for i in history_items(env.table, KEY) if i["Event"] == "reprocessed"]
    assert item["Source"] == "doc" and item["SourceId"]
    assert item["Details"]["start"] == BEGINNING
    assert item["Details"]["kind"] == "reprocess"
    # The row was recreated with a later TTL, and the entry takes the new row's.
    row = env.table.get_item(Key={"PK": f"doc#{KEY}", "SK": "none"})["Item"]
    assert item["ExpiresAfter"] == row["ExpiresAfter"]
