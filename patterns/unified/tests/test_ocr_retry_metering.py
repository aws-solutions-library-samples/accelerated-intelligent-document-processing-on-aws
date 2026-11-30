# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A retried OCR step meters every page of the document, not only the new ones.

``OCRStep`` retries a throttled attempt. The retry reloads the document with no
pages, recovers the pages that attempt had finished from S3 and skips them, so the
service meters only the rest. The failed attempt returned nothing, so without a
step for the recovered pages the document's Textract usage, and the cost computed
from it, falls short by exactly the pages that were recovered.

Driven through the real handler and the real service on a two-page PDF, with S3,
Textract, configuration and the document service stubbed.
"""

from __future__ import annotations

import importlib.util
import io
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from idp_common.config.merge_utils import merge_config_with_defaults
from idp_common.config.models import IDPConfig
from idp_common.models import Document, Page, Status

_HANDLER = Path(__file__).resolve().parents[1] / "src/ocr_function/index.py"
# Named as one literal so test_handler_imports_are_region_free.py, which derives the
# handlers it checks from literal paths in test files, covers this handler as well.
_LITERAL_PATH_FOR_DISCOVERY = "patterns/unified/src/ocr_function/index.py"

pytestmark = pytest.mark.unit

TEXTRACT_ANSWER = {"DocumentMetadata": {"Pages": 1}, "Blocks": []}


@pytest.fixture(scope="module")
def handler_module():
    """Import the handler with X-Ray disabled and its global patching suppressed."""
    with (
        patch.dict(os.environ, {"AWS_XRAY_SDK_ENABLED": "false"}),
        patch("aws_xray_sdk.core.patch_all"),
    ):
        if str(_HANDLER.parent) not in sys.path:
            sys.path.insert(0, str(_HANDLER.parent))
        spec = importlib.util.spec_from_file_location(
            "ocr_function_retry_metering", _HANDLER
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


@pytest.fixture(scope="module")
def config() -> IDPConfig:
    return IDPConfig.model_validate(merge_config_with_defaults({}))


def _pdf(pages: int) -> bytes:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument.new()
    for _ in range(pages):
        pdf.new_page(72, 72)
    buffer = io.BytesIO()
    pdf.save(buffer)
    return buffer.getvalue()


def _png() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def _recovered(page_id: str) -> Page:
    base = f"s3://out/run1/packet.pdf/pages/{page_id}"
    return Page(
        page_id=page_id,
        image_uri=f"{base}/image.jpg",
        raw_text_uri=f"{base}/rawText.json",
        parsed_text_uri=f"{base}/result.json",
        text_confidence_uri=f"{base}/textConfidence.json",
    )


def _run(module, config, *, pages: int, recovered: list[str]):
    """Run the handler once; return the metering it hands on and the page calls."""
    client = MagicMock()
    client.get_object.return_value = {"Body": MagicMock(read=lambda: _pdf(pages))}
    client.detect_document_text.return_value = TEXTRACT_ANSWER
    client.analyze_document.return_value = TEXTRACT_ANSWER
    handed_on = {}

    def serialize(document, *args, **kwargs):
        handed_on["metering"] = dict(document.metering)
        return {}

    with (
        patch.dict(os.environ, {"AWS_REGION": "us-east-1"}),
        patch.object(
            module.Document,
            "load_document",
            return_value=Document(
                id="run1/packet.pdf",
                input_key="run1/packet.pdf",
                input_bucket="in",
                output_bucket="out",
                status=Status.QUEUED,
            ),
        ),
        patch.object(module, "get_config", return_value=config),
        patch.object(module, "create_document_service"),
        patch.object(
            module,
            "discover_existing_ocr_pages",
            return_value={pid: _recovered(pid) for pid in recovered},
        ),
        patch.object(module, "calculate_lambda_metering", return_value={}),
        patch.object(module, "metrics"),
        patch("idp_common.ocr.service.boto3.client", return_value=client),
        patch("idp_common.s3.get_text_content", return_value="page text"),
        patch("idp_common.s3.get_binary_content", return_value=_png()),
        patch("idp_common.image.get_binary_content", return_value=_png()),
        patch("idp_common.s3.get_json_content", return_value={}),
        patch("idp_common.s3.write_content"),
        patch("idp_common.metrics.put_metric"),
        patch.object(
            module.Document, "serialize_document", autospec=True, side_effect=serialize
        ),
    ):
        module.handler({"document": {}, "execution_arn": "a"}, None)
    page_calls = client.detect_document_text.call_count + (
        client.analyze_document.call_count
    )
    return handed_on["metering"], page_calls


def _ocr_pages(metering: dict) -> int:
    return sum(v["pages"] for k, v in metering.items() if k.startswith("OCR/textract/"))


class TestRetriedOcrMetering:
    def test_a_first_attempt_meters_every_page(self, handler_module, config):
        metering, calls = _run(handler_module, config, pages=2, recovered=[])

        assert calls == 2
        assert _ocr_pages(metering) == 2

    def test_a_retry_meters_the_recovered_pages_too(self, handler_module, config):
        """Page 1 was finished by the failed attempt; only page 2 is processed now."""
        metering, calls = _run(handler_module, config, pages=2, recovered=["1"])

        assert calls == 1
        assert _ocr_pages(metering) == 2
