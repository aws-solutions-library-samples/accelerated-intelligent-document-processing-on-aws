# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A retried OCR step meters every page it was billed for, exactly once (#2294).

``OCRStep`` retries a throttled attempt. The retry starts from the document the
step was given, recovers the pages the failed attempt finished from S3 and skips
them. The failed attempt's metering is lost with it, so before the fix the
recovered pages were billed (the backend call succeeded and its output was
saved) but metered nowhere.

These tests drive the real ``OcrService.process_document`` twice over a real
four-page PDF: a first attempt in which page 3 is throttled, then a retry handed
the pages the first attempt wrote, built the way the OCR Lambda's
``discover_existing_ocr_pages`` builds them through ``idp_common.ocr.recovery``. S3
is an in-memory store shared by both attempts. The expected usage is derived from the stubbed backend's own call
log, the record of what was billed, rather than written by hand.
"""

from __future__ import annotations

import ast
import io
import json
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pypdfium2 as pdfium
import pytest
from botocore.exceptions import ClientError

import idp_common.ocr.service as service_module
from idp_common.models import Document, Page, Status
from idp_common.ocr.recovery import REQUIRED_PAGE_FILES
from idp_common.ocr.service import OcrService
from idp_common.utils import merge_metering_data

pytestmark = pytest.mark.unit

NUM_PAGES = 4
THROTTLED_PAGE = 3
BEDROCK_CONFIG = {
    "model_id": "us.anthropic.claude-sonnet-4-20250514-v1:0",
    "system_prompt": "You are an OCR assistant.",
    "task_prompt": "Transcribe this page.",
}


def make_pdf(pages: int) -> bytes:
    pdf = pdfium.PdfDocument.new()
    for _ in range(pages):
        pdf.new_page(612, 792)
    buf = io.BytesIO()
    pdf.save(buf)
    pdf.close()
    return buf.getvalue()


class InMemoryS3:
    """One store behind both the ``s3`` module writes and the client's reads."""

    def __init__(self) -> None:
        self.objects: Dict[tuple, Any] = {}

    def write_content(self, content, bucket, key, content_type=None) -> None:
        self.objects[(bucket, key)] = content

    def get_object(self, Bucket: str, Key: str) -> Dict[str, Any]:
        if (Bucket, Key) not in self.objects:
            raise ClientError(
                {"Error": {"Code": "NoSuchKey", "Message": "missing"}}, "GetObject"
            )
        content = self.objects[(Bucket, Key)]
        if not isinstance(content, (bytes, str)):
            content = json.dumps(content)
        if isinstance(content, str):
            content = content.encode("utf-8")
        body = MagicMock()
        body.read.return_value = content
        return {"Body": body}

    def recovered_pages(self, bucket: str, input_key: str) -> Dict[str, Page]:
        """Pages with every artifact the OCR Lambda's discovery requires."""
        prefix = f"{input_key}/pages/"
        files: Dict[str, Dict[str, str]] = {}
        for b, key in self.objects:
            if b == bucket and key.startswith(prefix):
                page_id, _, name = key[len(prefix) :].partition("/")
                files.setdefault(page_id, {})[name] = f"s3://{bucket}/{key}"
        pages = {}
        for page_id, found in files.items():
            if {"image.jpg"} | RECOVERABLE_TEXT_FILES <= found.keys():
                pages[page_id] = Page(
                    page_id=page_id,
                    image_uri=found["image.jpg"],
                    raw_text_uri=found["rawText.json"],
                    parsed_text_uri=found["result.json"],
                    text_confidence_uri=found["textConfidence.json"],
                )
        return pages


RECOVERABLE_TEXT_FILES = {"rawText.json", "result.json", "textConfidence.json"}


def test_the_simulated_discovery_requires_what_the_ocr_lambda_requires():
    """The retry scenario above is only realistic if it recovers the same pages.

    The OCR Lambda's ``discover_existing_ocr_pages`` hands its work to
    ``idp_common.ocr.recovery.completed_pages``; its source is read rather than
    imported, because importing the Lambda module pulls in X-Ray and its
    environment.
    """
    assert RECOVERABLE_TEXT_FILES == REQUIRED_PAGE_FILES
    handler = (
        Path(__file__).resolve().parents[5]
        / "patterns/unified/src/ocr_function/index.py"
    )
    tree = ast.parse(handler.read_text())
    discover = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "discover_existing_ocr_pages"
    )
    called = {
        getattr(node.func, "id", None)
        for node in ast.walk(discover)
        if isinstance(node, ast.Call)
    }
    assert "completed_pages" in called


def throttle() -> ClientError:
    return ClientError(
        {"Error": {"Code": "ThrottlingException", "Message": "Rate exceeded"}},
        "DetectDocumentText",
    )


class Backend:
    """A stubbed OCR backend that throttles one page once and logs what it billed."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.calls = 0
        self.billed: List[Dict[str, Any]] = []
        self.throttle_next_call_number = THROTTLED_PAGE

    def _maybe_throttle(self) -> None:
        self.calls += 1
        if self.calls == self.throttle_next_call_number:
            self.throttle_next_call_number = -1
            raise throttle()

    def textract(self, **_: Any) -> Dict[str, Any]:
        self._maybe_throttle()
        self.billed.append({"OCR/textract/detect_document_text": {"pages": 1}})
        return {"DocumentMetadata": {"Pages": 1}, "Blocks": []}

    def bedrock(self, **_: Any) -> Dict[str, Any]:
        self._maybe_throttle()
        # A different figure per call, so a page counted twice or not at all
        # cannot be hidden by a sum that happens to match.
        usage = {
            "OCR/bedrock/model": {
                "inputTokens": 1000 + self.calls,
                "outputTokens": 10 * self.calls,
            }
        }
        self.billed.append(usage)
        return {
            "response": {"output": {"message": {"content": [{"text": "page text"}]}}},
            "metering": usage,
        }

    def bda(self, image_s3_uri: str, original_image_size=None):
        self._maybe_throttle()
        usage = {"OCR/bda/documents-standard": {"pages": 1}}
        self.billed.append(usage)
        return {"Blocks": []}, {"text": ""}, "page text", usage

    def none(self) -> None:
        """The ``none`` backend calls nothing; the throttle stands in for S3."""
        self._maybe_throttle()

    def total_billed(self) -> Dict[str, Any]:
        total: Dict[str, Any] = {}
        for usage in self.billed:
            total = merge_metering_data(total, usage)
        return total


def make_service(backend: Backend, store: InMemoryS3) -> OcrService:
    with patch("boto3.client", side_effect=lambda name, **kw: MagicMock()):
        if backend.kind == "bedrock":
            service = OcrService(
                backend="bedrock", bedrock_config=dict(BEDROCK_CONFIG), max_workers=1
            )
        else:
            service = OcrService(backend=backend.kind, max_workers=1)
    service.s3_client = store
    if backend.kind == "textract":
        service.textract_client.detect_document_text.side_effect = backend.textract
    if backend.kind == "bda":
        service._run_bda_ocr = backend.bda  # type: ignore[method-assign]
    if backend.kind == "none":
        original = service._record_page_metering

        def throttled_record(*args: Any) -> None:
            backend.none()
            original(*args)

        service._record_page_metering = throttled_record  # type: ignore[method-assign]
    return service


def new_document() -> Document:
    return Document(
        id="doc.pdf",
        input_bucket="in",
        input_key="doc.pdf",
        output_bucket="out",
        status=Status.OCR,
    )


@pytest.fixture
def store():
    store = InMemoryS3()
    store.write_content(make_pdf(NUM_PAGES), "in", "doc.pdf")
    with patch.object(service_module, "s3", store):
        yield store


@pytest.mark.parametrize("kind", ["textract", "bedrock", "bda"])
def test_a_retry_meters_every_billed_page_once(store, kind):
    backend = Backend(kind)
    with patch.object(service_module.bedrock, "invoke_model", backend.bedrock):
        first = make_service(backend, store).process_document(new_document())
        assert first.status == Status.FAILED, "the throttled page must fail attempt 1"

        retry_doc = new_document()
        retry_doc.pages = store.recovered_pages("out", "doc.pdf")
        assert len(retry_doc.pages) == NUM_PAGES - 1, "pages 1, 2 and 4 recovered"

        retry = make_service(backend, store).process_document(retry_doc)

    assert retry.status != Status.FAILED, retry.errors
    assert len(backend.billed) == NUM_PAGES, "each page billed exactly once"
    assert backend.total_billed(), "the derived expectation must not be empty"
    assert retry.metering == backend.total_billed()


def test_a_textract_retry_meters_the_document_page_count(store):
    """The figure the issue reports: four pages metered, not one."""
    backend = Backend("textract")
    make_service(backend, store).process_document(new_document())
    retry_doc = new_document()
    retry_doc.pages = store.recovered_pages("out", "doc.pdf")

    retry = make_service(backend, store).process_document(retry_doc)

    assert retry.metering == {"OCR/textract/detect_document_text": {"pages": 4}}


def test_a_recovered_page_with_no_usage_record_is_kept_and_not_reprocessed(store):
    """A page written before the record existed adds nothing and is not re-billed."""
    backend = Backend("textract")
    make_service(backend, store).process_document(new_document())
    del store.objects[("out", "doc.pdf/pages/1/metering.json")]
    retry_doc = new_document()
    retry_doc.pages = store.recovered_pages("out", "doc.pdf")

    retry = make_service(backend, store).process_document(retry_doc)

    assert retry.status != Status.FAILED, retry.errors
    assert len(backend.billed) == NUM_PAGES
    assert retry.metering == {"OCR/textract/detect_document_text": {"pages": 3}}


def test_the_none_backend_records_an_empty_usage_and_meters_nothing(store):
    backend = Backend("none")
    make_service(backend, store).process_document(new_document())
    assert store.objects[("out", "doc.pdf/pages/1/metering.json")] == {}
    retry_doc = new_document()
    retry_doc.pages = store.recovered_pages("out", "doc.pdf")
    assert len(retry_doc.pages) == NUM_PAGES - 1

    retry = make_service(backend, store).process_document(retry_doc)

    assert retry.status != Status.FAILED, retry.errors
    assert retry.metering == {}


def test_a_failed_usage_record_write_does_not_fail_the_page(store):
    """The page was OCR'd and billed; losing its record must not lose the page."""
    backend = Backend("textract")
    backend.throttle_next_call_number = -1
    real_write = store.write_content

    def write(content, bucket, key, content_type=None):
        if key.endswith("/metering.json"):
            raise ClientError({"Error": {"Code": "SlowDown"}}, "PutObject")
        real_write(content, bucket, key, content_type)

    with patch.object(store, "write_content", side_effect=write):
        result = make_service(backend, store).process_document(new_document())

    assert result.status != Status.FAILED, result.errors
    assert sorted(result.pages) == ["1", "2", "3", "4"]
    assert result.metering == {"OCR/textract/detect_document_text": {"pages": 4}}


def test_the_usage_record_is_written_before_the_page_becomes_recoverable(store):
    """A process stopped after the text artifacts must not leave a recordless page."""
    backend = Backend("textract")
    backend.throttle_next_call_number = -1
    order: List[str] = []
    real_write = store.write_content

    def write(content, bucket, key, content_type=None):
        if key.startswith("doc.pdf/pages/1/"):
            order.append(key.rsplit("/", 1)[1])
        real_write(content, bucket, key, content_type)

    with patch.object(store, "write_content", side_effect=write):
        make_service(backend, store).process_document(new_document())

    recoverable = RECOVERABLE_TEXT_FILES
    assert recoverable <= set(order)
    assert order.index("metering.json") < min(order.index(f) for f in recoverable)


def test_an_unreadable_record_is_reported_differently_from_a_missing_one(store, caplog):
    backend = Backend("textract")
    make_service(backend, store).process_document(new_document())
    del store.objects[("out", "doc.pdf/pages/1/metering.json")]
    store.objects[("out", "doc.pdf/pages/4/metering.json")] = [1]
    retry_doc = new_document()
    retry_doc.pages = store.recovered_pages("out", "doc.pdf")
    service = make_service(backend, store)
    real_get = store.get_object

    def get(Bucket, Key):
        if Key == "doc.pdf/pages/2/metering.json":
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")
        return real_get(Bucket=Bucket, Key=Key)

    with patch.object(store, "get_object", side_effect=get):
        service.process_document(retry_doc)

    messages = [r.getMessage() for r in caplog.records]
    assert any("page 1 has no usage record" in m for m in messages), messages
    assert any(
        "page 2 has usage record unreadable" in m and "AccessDenied" in m
        for m in messages
    ), messages
    assert any(
        "page 4 has usage record unreadable" in m and "list" in m for m in messages
    ), messages
