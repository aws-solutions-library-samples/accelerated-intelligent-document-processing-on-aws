# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A packet that OCR read as entirely blank completes, as a blank page does.

At packet granularity with images off, a packet with no OCR text anywhere is never
sent to the model: every page would be the placeholder ``[No text content for page
N]`` and the answer would be derived from nothing. That refusal was right for
``ocr.backend: none``, which produces no text by design, and wrong for a real OCR
backend that ran and found no words on a blank fax: the document failed with a
message blaming the OCR configuration.

Page granularity already handles the same pages. ``classify_page_bedrock`` gives a
page whose text was read and is blank, with images off, an ``unclassified`` result
with a no-content reason, and ``_record_unclassified_page_issues`` puts a
``classification_page_no_content`` warning on its section; the document completes.
These tests hold the packet path to that outcome by running the **same document
through page granularity** and comparing, rather than restating the wording.

The page text is what the OCR step writes for a blank page: the real
``OcrService._parse_textract_response`` run over a DetectDocumentText response
holding only the ``PAGE`` block (Textract's documented shape for a page with no
detected text — not a recorded live response), stored as ``result.json`` and read
back through the real ``idp_common.s3.get_text_content`` from moto's S3. Only the
model call is replaced.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

from idp_common.classification.service import ClassificationService
from idp_common.models import Document, Page, ProcessingIssue, Status
from idp_common.ocr.service import OcrService

pytestmark = pytest.mark.unit

BUCKET = "ocr-output"

#: DetectDocumentText for a page on which Textract detects no text: the PAGE
#: block and nothing under it.
BLANK_PAGE_TEXTRACT_RESPONSE: Dict[str, Any] = {
    "DocumentMetadata": {"Pages": 1},
    "Blocks": [
        {
            "BlockType": "PAGE",
            "Id": "page-1",
            "Geometry": {
                "BoundingBox": {"Width": 1.0, "Height": 1.0, "Left": 0.0, "Top": 0.0},
                "Polygon": [
                    {"X": 0.0, "Y": 0.0},
                    {"X": 1.0, "Y": 0.0},
                    {"X": 1.0, "Y": 1.0},
                    {"X": 0.0, "Y": 1.0},
                ],
            },
        }
    ],
    "DetectDocumentTextModelVersion": "1.0",
}


def _blank_page_result() -> Dict[str, str]:
    """What the Textract OCR path writes to ``result.json`` for a blank page."""
    ocr = OcrService.__new__(OcrService)
    ocr.enhanced_features = False
    ocr.mark_handwriting = False
    return ocr._parse_textract_response(BLANK_PAGE_TEXTRACT_RESPONSE, 1)


def _classes(*names: str, regex_for: Optional[str] = None) -> List[Dict[str, Any]]:
    out = []
    for name in names:
        schema: Dict[str, Any] = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": name,
            "x-aws-idp-document-type": name,
            "type": "object",
            "description": f"A {name}",
            "properties": {"total": {"type": "string"}},
        }
        if name == regex_for:
            schema["x-aws-idp-document-name-regex"] = "^fax-"
        out.append(schema)
    return out


def _service(
    *,
    granularity: str = "packet",
    ocr_backend: str = "textract",
    regex_for: Optional[str] = None,
    **classification: Any,
) -> ClassificationService:
    settings: Dict[str, Any] = {
        "model": "us.amazon.nova-2-lite-v1:0",
        "system_prompt": "classify",
        "task_prompt": "{CLASS_NAMES_AND_DESCRIPTIONS} {DOCUMENT_TEXT}",
        "modality": {"text": True, "images": False},
        "confidence": {"mode": "off"},
        "granularity": granularity,
        "sectionSplitting": "llm_determined",
        **classification,
    }
    return ClassificationService(
        region="us-west-2",
        config={
            "ocr": {"backend": ocr_backend},
            "classes": _classes("invoice", "blank_fax", regex_for=regex_for),
            "classification": settings,
        },
    )


def _document(pages: int, name: str = "doc.pdf") -> Document:
    doc = Document(id=name, input_key=name, status=Status.CLASSIFYING)
    for i in range(1, pages + 1):
        doc.pages[str(i)] = Page(
            page_id=str(i),
            parsed_text_uri=f"s3://{BUCKET}/{name}/pages/{i}/result.json",
            image_uri=f"s3://{BUCKET}/{name}/pages/{i}/image.jpg",
        )
    return doc


def _run(
    service: ClassificationService,
    document: Document,
    page_texts: Optional[Dict[str, Optional[str]]] = None,
    reply: Optional[Dict[str, Any]] = None,
):
    """Classify with the OCR output in moto's S3; returns (document, model calls).

    ``page_texts`` overrides a page's stored ``text``; ``None`` stores nothing,
    so that page's read fails.
    """
    calls: List[Any] = []

    def invoke(content, config):
        calls.append(content)
        payload = reply or {"class": "invoice"}
        return {
            "response": {
                "output": {"message": {"content": [{"text": json.dumps(payload)}]}}
            },
            "metering": {"Classification/bedrock/nova": {"inputTokens": 10}},
        }

    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        blank = _blank_page_result()
        for page_id, page in document.pages.items():
            if not page.parsed_text_uri:
                continue
            result = dict(blank)
            if page_texts and page_id in page_texts:
                if page_texts[page_id] is None:
                    continue
                result["text"] = page_texts[page_id]
            key = page.parsed_text_uri.split(f"s3://{BUCKET}/", 1)[1]
            client.put_object(Bucket=BUCKET, Key=key, Body=json.dumps(result))
        with (
            patch("idp_common.s3._s3_client", client),
            patch.object(service, "_invoke_bedrock_model", side_effect=invoke),
        ):
            classified = service.classify_document(document)
    return classified, calls


def _issues(document: Document) -> List[ProcessingIssue]:
    return [i for s in document.sections for i in (s.processing_issues or [])]


def _outcome(document: Document):
    """Everything about a classified document the two granularities must agree on."""
    return {
        "status_failed": document.status == Status.FAILED,
        "errors": list(document.errors),
        "sections": [(s.classification, list(s.page_ids)) for s in document.sections],
        "pages": {
            pid: (p.classification, p.confidence) for pid, p in document.pages.items()
        },
        "issues": [
            (i.stage, i.severity, i.code, i.details, i.root_cause)
            for i in _issues(document)
        ],
    }


def test_the_parsed_text_of_a_blank_page_is_empty():
    """The fixture's premise, measured: Textract's parser gives a blank page no
    text at all, which is also what ``ocr.backend: none`` writes. The text alone
    cannot tell the two apart; the configured backend has to."""
    assert _blank_page_result() == {"text": ""}


class TestABlankPacketCompletesAsABlankPageDoes:
    @pytest.mark.parametrize("pages", [1, 3])
    def test_combined_packet_matches_page_granularity(self, pages):
        packet, packet_calls = _run(_service(granularity="packet"), _document(pages))
        page, page_calls = _run(_service(granularity="page"), _document(pages))

        assert packet_calls == [] and page_calls == []
        assert _outcome(packet) == _outcome(page)
        # And that shared outcome is the completed, visible one.
        assert packet.status != Status.FAILED
        assert packet.errors == []
        assert [s.classification for s in packet.sections] == ["unclassified"]
        (issue,) = _issues(packet)
        assert (issue.severity, issue.code) == (
            "warning",
            "classification_page_no_content",
        )
        assert issue.details == {"page_ids": [str(i) for i in range(1, pages + 1)]}

    def test_whitespace_only_text_is_blank(self):
        """OCR of a blank sheet commonly yields line breaks, not ``""``."""
        texts = {"1": "\n\n", "2": "  "}
        packet, calls = _run(_service(), _document(2), page_texts=texts)
        page, _ = _run(_service(granularity="page"), _document(2), page_texts=texts)
        assert calls == []
        assert _outcome(packet) == _outcome(page)
        assert packet.status != Status.FAILED

    def test_page_sections_matches_page_granularity(self):
        packet, _ = _run(_service(sectionSplitting="page"), _document(2))
        page, _ = _run(
            _service(granularity="page", sectionSplitting="page"), _document(2)
        )
        assert _outcome(packet) == _outcome(page)
        assert len(packet.sections) == 2

    def test_split_then_classify_at_packet_granularity(self):
        """The splitting call carried the same refusal, so the same blank packet
        failed there too. It now completes the way the combined call does, with
        no splitting or section classification call."""
        stc, calls = _run(
            _service(strategy="split_then_classify"),
            _document(3),
        )
        combined, _ = _run(_service(), _document(3))
        assert calls == []
        assert _outcome(stc) == _outcome(combined)
        assert stc.status != Status.FAILED

    def test_split_then_classify_with_section_images_on_is_not_labelled_blind(self):
        """Section classification would look at the page images, so the pages
        are not labelled without it; the text-only splitting call cannot give it
        segments, so the document fails naming the setting that would."""
        service = _service(strategy="split_then_classify")
        section = (
            service.config.classification.split_then_classify.section_classification.llm
        )
        section.modality.images = True
        assert service._resolve_modality() == (True, False)
        result, calls = _run(service, _document(2))
        assert calls == []
        assert result.status == Status.FAILED
        assert any("splitting.llm.modality.images" in e for e in result.errors)
        assert not any("'none'" in e for e in result.errors)

    def test_a_document_name_class_pin_is_kept(self):
        """A name matching a class's regex asserts the class; the blank pages take
        it, and the issue still says they had nothing to classify."""
        packet, calls = _run(
            _service(regex_for="blank_fax"), _document(2, name="fax-001.pdf")
        )
        page, _ = _run(
            _service(granularity="page", regex_for="blank_fax"),
            _document(2, name="fax-001.pdf"),
        )
        assert calls == []
        assert _outcome(packet) == _outcome(page)
        assert [s.classification for s in packet.sections] == ["blank_fax"]
        (issue,) = _issues(packet)
        assert issue.code == "classification_page_no_content"


class TestTheRefusalStillHoldsWhereThereIsNoEvidenceOfBlankness:
    #: ``ocr.backend: none`` with ``images: false`` stated is refused at
    #: configuration load, so the case that reaches the service is ``images``
    #: inferred from a prompt that has no image placeholder.
    TEXT_ONLY_BY_INFERENCE: Dict[str, Any] = {
        "modality": {"text": True},
        "packet": {"task_prompt": "{CLASS_NAMES_AND_DESCRIPTIONS} {DOCUMENT_TEXT}"},
    }

    def test_ocr_backend_none_still_fails_with_the_configuration_message(self):
        result, calls = _run(
            _service(ocr_backend="none", **self.TEXT_ONLY_BY_INFERENCE), _document(2)
        )
        assert calls == []
        assert result.status == Status.FAILED
        (error,) = result.errors
        assert "OCR backend of 'none'" in error
        assert "images" in error

    @pytest.mark.parametrize("spelling", ["None", " NONE "])
    def test_the_backend_is_compared_without_case_or_padding(self, spelling):
        service = _service(**self.TEXT_ONLY_BY_INFERENCE)
        service.config.ocr.backend = spelling
        result, calls = _run(service, _document(2))
        assert calls == []
        assert result.status == Status.FAILED
        assert any("OCR backend of 'none'" in e for e in result.errors)

    def test_split_then_classify_with_ocr_backend_none_still_fails(self):
        """A flat ``packet.task_prompt`` with no image placeholder is converted
        with ``images: false`` pinned, which configuration load refuses beside
        ``ocr.backend: none``; so the inferred case is set on the loaded
        configuration, the shape a format-0.9 profile stores."""
        service = _service(
            ocr_backend="none", strategy="split_then_classify", modality={"text": True}
        )
        splitting = service.config.classification.split_then_classify.splitting.llm
        splitting.packet.task_prompt = "split {DOCUMENT_TEXT}"
        assert splitting.modality.images is None
        assert service._resolve_modality() == (True, False)

        result, calls = _run(service, _document(2))
        assert calls == []
        assert result.status == Status.FAILED
        assert any("OCR backend of 'none'" in e for e in result.errors)

    def test_a_page_whose_text_could_not_be_read_is_not_known_to_be_blank(self):
        """Page 2's OCR output is missing, so nobody looked at it: the document
        fails rather than completing as blank, and the message points at the OCR
        output rather than at the backend setting."""
        result, calls = _run(_service(), _document(2), page_texts={"2": None})
        assert calls == []
        assert result.status == Status.FAILED
        (error,) = result.errors
        assert "1 of them could not be read" in error
        assert "'none'" not in error

    def test_a_page_with_no_ocr_text_output_is_not_known_to_be_blank(self):
        """No ``parsed_text_uri`` at all: OCR produced nothing for the page."""
        document = _document(2)
        document.pages["1"].parsed_text_uri = None
        result, calls = _run(_service(), document)
        assert calls == []
        assert result.status == Status.FAILED
        (error,) = result.errors
        assert "1 of them could not be read" in error

    def test_one_page_with_text_is_sent_to_the_model(self):
        result, calls = _run(
            _service(),
            _document(2),
            page_texts={"2": "INVOICE 42"},
            reply={
                "segments": [
                    {"ordinal_start_page": 1, "ordinal_end_page": 2, "type": "invoice"}
                ]
            },
        )
        assert len(calls) == 1
        assert [s.classification for s in result.sections] == ["invoice"]
        assert _issues(result) == []
