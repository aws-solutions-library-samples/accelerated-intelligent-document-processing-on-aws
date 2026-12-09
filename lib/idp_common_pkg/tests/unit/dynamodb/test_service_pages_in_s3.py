# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A page list too large for the tracking item is stored in S3 (#2439).

The tracking item carries one ``Pages`` entry per page, and classification adds
a reason to each, so a document of a few hundred pages pushed the item past
DynamoDB's 409,600-byte ceiling and the write failed. These tests drive moto
rather than a mock for both services: moto enforces the item ceiling, so the
first test fails on the write the fix exists for, and the others read back what
was really stored instead of what a double was told.
"""

import json

import boto3
import pytest
from moto import mock_aws

from idp_common import tracking_pages
from idp_common.document_versions import (
    delete_run_artifacts,
    list_current_output_versions,
)
from idp_common.dynamodb.client import DynamoDBClient, DynamoDBError
from idp_common.dynamodb.service import DocumentDynamoDBService
from idp_common.models import Document, Page, Status

pytestmark = pytest.mark.unit

TABLE = "tracking-table"
BUCKET = "output-bucket"
KEY = "packages/large.pdf"
RUN_ID = "20250707T141530Z-exec-abc"

#: What a classifier writes for a page: enough that a few hundred pages exceed
#: the item ceiling, as in the report.
REASON = "The page shows a wage and tax statement layout with employer details. " * 9


def _document(page_count: int, *, reason: str = REASON) -> Document:
    document = Document(
        id=KEY,
        input_key=KEY,
        output_bucket=BUCKET,
        status=Status.CLASSIFYING,
        num_pages=page_count,
    )
    for number in range(1, page_count + 1):
        page_id = str(number)
        prefix = f"s3://{BUCKET}/{KEY}/pages/{page_id}"
        document.pages[page_id] = Page(
            page_id=page_id,
            image_uri=f"{prefix}/image.jpg",
            raw_text_uri=f"{prefix}/rawText.json",
            parsed_text_uri=f"{prefix}/result.json",
            text_confidence_uri=f"{prefix}/textConfidence.json",
            ocr_page_data_uri=f"{prefix}/ocrPageData.json",
            classification="W2",
            confidence=0.91,
            classification_reason=reason,
            classification_candidates=[
                {"class": "W2", "probability": 0.91},
                {"class": "1099", "probability": 0.09},
            ],
            document_boundary="start" if number == 1 else "continue",
        )
    return document


def _large_document() -> Document:
    document = _document(554)
    body = tracking_pages.serialize_pages(_serialized(document))
    # Over the item ceiling by itself, not merely over the inline limit: the
    # failing write in the report, not a borderline one.
    assert len(body) > 409_600
    return document


def _serialized(document: Document):
    from idp_common.dynamodb.service import serialize_document_pages

    return serialize_document_pages(document)


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("OUTPUT_BUCKET", raising=False)
    with mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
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
        ).wait_until_exists()
        # The row ingest creates before any step updates it. It carries the
        # ObjectKey a document read back from the row is keyed by.
        boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE).put_item(
            Item={"PK": f"doc#{KEY}", "SK": "none", "ObjectKey": KEY}
        )
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        s3.put_bucket_versioning(
            Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"}
        )
        yield s3


@pytest.fixture
def service(aws):
    return DocumentDynamoDBService(
        dynamodb_client=DynamoDBClient(table_name=TABLE, region="us-east-1"),
        s3_client=aws,
    )


def _item(sort_key: str = "none"):
    table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE)
    return table.get_item(Key={"PK": f"doc#{KEY}", "SK": sort_key}).get("Item")


def _keys(s3, prefix: str):
    listing = s3.list_objects_v2(Bucket=BUCKET, Prefix=prefix)
    return sorted(obj["Key"] for obj in listing.get("Contents", []))


def _versions(s3, prefix: str):
    listing = s3.list_object_versions(Bucket=BUCKET, Prefix=prefix)
    return listing.get("Versions", [])


def _page_facts(document: Document):
    return {
        page_id: (
            page.classification,
            page.confidence,
            page.classification_reason,
            page.classification_candidates,
            page.document_boundary,
            page.image_uri,
            page.parsed_text_uri,
            page.raw_text_uri,
            page.text_confidence_uri,
            page.ocr_page_data_uri,
        )
        for page_id, page in document.pages.items()
    }


class TestTheWriteThatFailed:
    def test_without_the_s3_store_the_write_exceeds_the_item_limit(
        self, service, monkeypatch
    ):
        """The reported failure, reproduced: the same write, list kept inline."""
        monkeypatch.setattr(tracking_pages, "MAX_INLINE_PAGES_BYTES", 10**9)

        with pytest.raises(DynamoDBError, match="exceeded the maximum allowed size"):
            service.update_document(_large_document())

    def test_a_large_page_list_is_written_to_s3_and_the_item_points_at_it(
        self, service, aws
    ):
        document = _large_document()

        updated = service.update_document(document)

        item = _item()
        assert "Pages" not in item
        uri = item["PagesUri"]
        assert uri.startswith(f"s3://{BUCKET}/{KEY}/tracking/pages-")
        stored = json.loads(
            aws.get_object(Bucket=BUCKET, Key=uri[len(f"s3://{BUCKET}/") :])[
                "Body"
            ].read()
        )
        assert [page["Id"] for page in stored] == list(range(1, 555))
        assert stored[0]["ClassReason"] == REASON
        # The document the write returns has its pages, as it does for a list
        # stored inline.
        assert _page_facts(updated) == _page_facts(document)

    def test_a_small_page_list_stays_inline_and_touches_no_s3_object(
        self, service, aws
    ):
        service.update_document(_document(45))

        item = _item()
        assert len(item["Pages"]) == 45
        assert "PagesUri" not in item
        assert _keys(aws, f"{KEY}/") == []


class TestReading:
    def test_get_document_returns_the_pages_stored_in_s3(self, service):
        document = _large_document()
        service.update_document(document)

        read = service.get_document(KEY)

        assert len(read.pages) == 554
        assert _page_facts(read) == _page_facts(document)

    def test_writing_back_a_document_read_from_s3_stores_nothing_new(
        self, service, aws
    ):
        """Most steps do not change the pages, so they write no object."""
        service.update_document(_large_document())
        before = _versions(aws, f"{KEY}/tracking/")

        read = service.get_document(KEY)
        assert read.input_key == KEY
        read.status = Status.EXTRACTING
        service.update_document(read)
        assert _item()["ObjectStatus"] == "EXTRACTING"
        # A document that did not come from the item (it travelled through the
        # workflow's state) finds the same list already stored.
        service.update_document(_large_document())

        assert _versions(aws, f"{KEY}/tracking/") == before
        assert len(before) == 1

    def test_a_list_cleared_by_reprocess_reads_as_no_pages(self, service, aws):
        """A reprocess from the beginning deletes the outputs, this list too."""
        service.update_document(_large_document())
        for key in _keys(aws, f"{KEY}/tracking/"):
            aws.delete_object(Bucket=BUCKET, Key=key)

        read = service.get_document(KEY)

        assert read.pages == {}
        # ...and writing that document back leaves the pointer alone rather
        # than recording an empty list.
        service.update_document(read)
        assert "PagesUri" in _item()

    def test_a_read_that_is_refused_fails_instead_of_returning_no_pages(
        self, service, aws, monkeypatch
    ):
        from botocore.exceptions import ClientError

        service.update_document(_large_document())

        def refuse(**_kwargs):
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "denied"}}, "GetObject"
            )

        monkeypatch.setattr(aws, "get_object", refuse)

        with pytest.raises(ClientError, match="AccessDenied"):
            service.get_document(KEY)

    def test_a_location_outside_the_document_is_not_read(self, service, aws):
        aws.put_object(Bucket=BUCKET, Key="other.pdf/tracking/pages-x.json", Body="[]")
        boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE).put_item(
            Item={
                "PK": f"doc#{KEY}",
                "SK": "none",
                "ObjectKey": KEY,
                "PagesUri": f"s3://{BUCKET}/other.pdf/tracking/pages-x.json",
            }
        )

        with pytest.raises(tracking_pages.PagesLocationError):
            service.get_document(KEY)

    def test_listing_documents_reads_no_page_list_from_s3(self, service, aws):
        service.update_document(_large_document())
        item = _item()
        calls = []
        original = aws.get_object
        aws.get_object = lambda **kwargs: calls.append(kwargs) or original(**kwargs)

        listed = service._dynamodb_item_to_document(item, load_stored_pages=False)

        assert calls == []
        assert listed.pages == {}


class TestCrossingTheLimit:
    def test_growing_past_the_limit_removes_the_inline_list(self, service):
        """OCR writes a list that fits; classification's does not."""
        service.update_document(_document(250, reason=""))
        assert "Pages" in _item() and "PagesUri" not in _item()

        service.update_document(_document(250))

        item = _item()
        assert "Pages" not in item
        assert "PagesUri" in item
        assert len(service.get_document(KEY).pages) == 250

    def test_shrinking_under_the_limit_removes_the_pointer(self, service):
        service.update_document(_document(250))
        assert "PagesUri" in _item()

        service.update_document(_document(250, reason=""))

        item = _item()
        assert len(item["Pages"]) == 250
        assert "PagesUri" not in item
        assert len(service.get_document(KEY).pages) == 250

    def test_a_refused_conditional_write_leaves_the_item_on_its_own_list(self, service):
        """The pointer changes with the item, never ahead of it."""
        first = _large_document()
        first.status = Status.CLASSIFYING
        service.update_document(first)
        pointer = _item()["PagesUri"]

        changed = _large_document()
        changed.pages["1"].classification = "1099"
        changed.status = Status.EXTRACTING
        with pytest.raises(DynamoDBError):
            service.update_document(changed, expected_status=Status.ABORTED)

        assert _item()["PagesUri"] == pointer
        assert service.get_document(KEY).pages["1"].classification == "W2"


class TestRunRecords:
    def _record_run(self, service, document=None):
        document = document or _large_document()
        document.status = Status.COMPLETED
        document.completion_time = "2025-07-07T14:15:30.000Z"
        service.create_document_run(
            document,
            run_id=RUN_ID,
            manifest_uri=f"s3://{BUCKET}/{KEY}/runs/{RUN_ID}/manifest.json",
        )
        return document

    def test_a_run_record_keeps_its_own_copy_of_a_large_page_list(self, service, aws):
        self._record_run(service)

        item = _item(f"run#{RUN_ID}")
        assert "Pages" not in item
        assert item["PagesUri"] == f"s3://{BUCKET}/{KEY}/runs/{RUN_ID}/pages.json"
        assert _keys(aws, f"{KEY}/runs/") == [f"{KEY}/runs/{RUN_ID}/pages.json"]

    def test_a_past_version_keeps_its_pages_after_the_document_changes(self, service):
        service.update_document(_large_document())
        self._record_run(service)

        later = _large_document()
        for page in later.pages.values():
            page.classification = "1099"
        service.update_document(later)

        run = service.get_document_run(KEY, RUN_ID)
        assert len(run["Pages"]) == 554
        assert {page["Class"] for page in run["Pages"]} == {"W2"}
        assert run["Pages"][0]["ClassReason"] == REASON
        listed = service.list_document_runs(KEY)
        assert [len(entry["Pages"]) for entry in listed] == [554]

    def test_a_small_run_record_keeps_its_pages_inline(self, service, aws):
        self._record_run(service, _document(45))

        item = _item(f"run#{RUN_ID}")
        assert len(item["Pages"]) == 45
        assert "PagesUri" not in item
        assert _keys(aws, f"{KEY}/") == []
        assert len(service.get_document_run(KEY, RUN_ID)["Pages"]) == 45

    def test_the_live_list_is_not_pinned_into_a_run_manifest(self, service, aws):
        """It is the tracking record's data, not an output the run produced."""
        service.update_document(_large_document())
        aws.put_object(Bucket=BUCKET, Key=f"{KEY}/pages/1/result.json", Body="{}")

        pinned = list_current_output_versions(aws, BUCKET, KEY)

        assert [entry["key"] for entry in pinned] == [f"{KEY}/pages/1/result.json"]

    def test_deleting_a_runs_artifacts_deletes_its_page_list(self, service, aws):
        service.update_document(_large_document())
        self._record_run(service)

        delete_run_artifacts(aws, BUCKET, KEY, RUN_ID)

        assert _versions(aws, f"{KEY}/runs/") == []
        # The live document's list is not the run's to delete.
        assert len(service.get_document(KEY).pages) == 554


class TestDeletingTheDocument:
    def test_deleting_the_document_deletes_every_stored_page_list(self, service, aws):
        from idp_common.delete_documents import delete_single_document

        aws.create_bucket(Bucket="input-bucket")
        aws.put_object(Bucket="input-bucket", Key=KEY, Body=b"%PDF")
        document = _large_document()
        document.queued_time = "2025-07-07T14:00:00.000Z"
        service.update_document(document)
        document.status = Status.COMPLETED
        document.completion_time = "2025-07-07T14:15:30.000Z"
        service.create_document_run(
            document,
            run_id=RUN_ID,
            manifest_uri=f"s3://{BUCKET}/{KEY}/runs/{RUN_ID}/manifest.json",
        )
        assert len(_versions(aws, f"{KEY}/")) == 2

        result = delete_single_document(
            KEY,
            boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE),
            aws,
            "input-bucket",
            BUCKET,
        )

        assert result["success"], result["errors"]
        listing = aws.list_object_versions(Bucket=BUCKET, Prefix=f"{KEY}/")
        assert listing.get("Versions", []) == []
        assert listing.get("DeleteMarkers", []) == []
        assert _item() is None
        assert _item(f"run#{RUN_ID}") is None


class TestWhereTheListGoes:
    def test_a_document_rebuilt_from_the_item_uses_the_bucket_its_pages_are_in(
        self, service
    ):
        """Such a document does not carry its output bucket."""
        document = _large_document()
        document.output_bucket = None

        service.update_document(document)

        assert _item()["PagesUri"].startswith(f"s3://{BUCKET}/{KEY}/tracking/")

    def test_a_failed_s3_write_fails_the_update_and_leaves_the_item_alone(
        self, service, aws, monkeypatch
    ):
        from botocore.exceptions import ClientError

        service.update_document(_document(45))

        def refuse(**_kwargs):
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "denied"}}, "PutObject"
            )

        monkeypatch.setattr(aws, "put_object", refuse)

        with pytest.raises(ClientError, match="AccessDenied"):
            service.update_document(_large_document())

        item = _item()
        assert len(item["Pages"]) == 45
        assert "PagesUri" not in item


class TestAServiceThatDoesNotUseS3:
    """The queue functions read a document for its status and cannot read S3."""

    @pytest.fixture
    def without_s3(self, aws):
        refusing = boto3.client("s3", region_name="us-east-1")
        for call in ("get_object", "put_object", "head_object"):
            setattr(refusing, call, _must_not_be_called(call))
        return DocumentDynamoDBService(
            dynamodb_client=DynamoDBClient(table_name=TABLE, region="us-east-1"),
            s3_client=refusing,
            use_s3_page_lists=False,
        )

    def test_a_document_whose_list_is_in_s3_is_read_without_pages(
        self, service, without_s3
    ):
        service.update_document(_large_document())

        read = without_s3.get_document(KEY)

        assert read.status == Status.CLASSIFYING
        assert read.pages == {}

    def test_writing_that_document_back_keeps_the_stored_list(
        self, service, without_s3
    ):
        service.update_document(_large_document())
        pointer = _item()["PagesUri"]

        read = without_s3.get_document(KEY)
        read.status = Status.EXTRACTING
        without_s3.update_document(read)

        item = _item()
        assert item["ObjectStatus"] == "EXTRACTING"
        assert item["PagesUri"] == pointer
        assert len(service.get_document(KEY).pages) == 554

    def test_a_large_list_passed_through_is_left_out_of_the_write(
        self, service, without_s3
    ):
        """The queue processor writes the document its message carried."""
        service.update_document(_large_document())
        pointer = _item()["PagesUri"]

        carried = _large_document()
        carried.status = Status.RUNNING
        without_s3.update_document(carried)

        item = _item()
        assert item["ObjectStatus"] == "RUNNING"
        assert item["PagesUri"] == pointer
        assert "Pages" not in item

    def test_a_small_document_is_read_and_written_as_usual(self, without_s3):
        without_s3.update_document(_document(45))

        assert len(_item()["Pages"]) == 45
        assert len(without_s3.get_document(KEY).pages) == 45


class TestStartingARunFromTheDocument:
    """A run message carries the whole document, so it needs the pages.

    The review-queue sweeper re-sends a document to the run that follows a
    review. Built over a service that does not read page lists from S3, it
    would have queued a several-hundred-page document with no pages at all.
    """

    def _review_item(self):
        from idp_common.review_queues.finalize import finalize_token
        from idp_common.review_queues.models import ReviewItemRecord
        from idp_common.review_queues.statuses import QueueItemState

        return ReviewItemRecord(
            doc_key=KEY,
            cycle_id="cyc-0001",
            profile="default",
            queue="claims",
            state=QueueItemState.FINALIZING.value,
            enqueued_at="2026-10-16T00:00:00.000Z",
            enqueued_at_ms=1,
            sections=["1"],
            version=1,
            disposition="complete",
            finalize_token=finalize_token(KEY, "cyc-0001", 1),
            finalize_attempt=1,
        )

    def _sender(self, document_service):
        from unittest.mock import MagicMock

        from idp_common.review_queues.finalize import FinalizeSender

        return FinalizeSender(MagicMock(), "queue-url", None, document_service)

    def test_the_finalize_message_carries_pages_stored_in_s3(self, service):
        service.update_document(_large_document())

        body, _attributes = self._sender(service).build_message(self._review_item())

        assert len(json.loads(body)["pages"]) == 554

    def test_a_document_read_without_its_pages_is_not_sent(self, service, aws):
        """A stripped document is refused, never queued."""
        service.update_document(_large_document())
        without_s3 = DocumentDynamoDBService(
            dynamodb_client=DynamoDBClient(table_name=TABLE, region="us-east-1"),
            s3_client=aws,
            use_s3_page_lists=False,
        )

        with pytest.raises(ValueError, match="read without its page list"):
            self._sender(without_s3).build_message(self._review_item())

    def test_a_small_document_is_sent_by_either_service(self, service, aws):
        service.update_document(_document(45))
        without_s3 = DocumentDynamoDBService(
            dynamodb_client=DynamoDBClient(table_name=TABLE, region="us-east-1"),
            s3_client=aws,
            use_s3_page_lists=False,
        )

        body, _attributes = self._sender(without_s3).build_message(self._review_item())

        assert len(json.loads(body)["pages"]) == 45

    def test_a_listed_document_is_marked_as_read_without_pages(self, service):
        service.update_document(_large_document())

        listed = service._dynamodb_item_to_document(_item(), load_stored_pages=False)

        assert tracking_pages.pages_not_loaded(listed) == _item()["PagesUri"]
        assert tracking_pages.pages_not_loaded(service.get_document(KEY)) is None


def _must_not_be_called(name):
    def call(**_kwargs):
        raise AssertionError(f"s3.{name} was called by a service told not to use S3")

    return call
