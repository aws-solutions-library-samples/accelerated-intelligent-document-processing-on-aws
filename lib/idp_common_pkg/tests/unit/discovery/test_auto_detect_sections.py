# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What ``ClassesDiscovery.auto_detect_sections`` returns from a model's reply.

The reply is a page map: a page range and a short label per section. Whatever
else the model writes — extra keys, long free-text labels, page numbers outside
the document — is not passed to the caller, because the prompt that produced it
is a configuration setting and the caller sees only what this returns.
"""

import io
import json
from unittest.mock import MagicMock, patch

import pytest

from idp_common.config.class_names import MAX_DISCOVERED_CLASS_NAME_CHARS
from idp_common.config.models import IDPConfig
from idp_common.discovery.classes_discovery import (
    MAX_AUTO_DETECTED_SECTIONS,
    ClassesDiscovery,
    normalize_detected_sections,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def service():
    with (
        patch("boto3.resource"),
        patch("idp_common.bedrock.BedrockClient"),
        patch(
            "idp_common.discovery.classes_discovery.ConfigurationReader"
        ) as mock_config_reader,
        patch("idp_common.discovery.classes_discovery.ConfigurationManager"),
        patch.dict("os.environ", {"CONFIGURATION_TABLE_NAME": "test-config-table"}),
    ):
        mock_config_reader.return_value.get_merged_configuration.return_value = (
            IDPConfig()
        )
        svc = ClassesDiscovery(
            input_bucket="b", input_prefix="d.pdf", region="us-west-2", version="v1"
        )
        svc.bedrock_client = MagicMock()
        svc.bedrock_client.invoke_model.return_value = {"response": {}}
        yield svc


def _pdf(pages):
    pdfium = pytest.importorskip("pypdfium2")
    doc = pdfium.PdfDocument.new()
    for _ in range(pages):
        doc.new_page(100, 100)
    buffer = io.BytesIO()
    doc.save(buffer)
    doc.close()
    return buffer.getvalue()


def _detect(service, reply, file_bytes=b"not a pdf", key="d.pdf"):
    with patch(
        "idp_common.bedrock.extract_text_from_response",
        return_value=json.dumps(reply),
    ):
        return service.auto_detect_sections(
            input_bucket="b", input_prefix=key, file_bytes=file_bytes
        )


class TestTheReplyIsReducedToAPageMap:
    def test_extra_keys_and_a_long_label_do_not_reach_the_caller(self, service):
        long_label = "Page one reads: " + "x" * 2000
        result = _detect(
            service,
            [
                {
                    "start": 1,
                    "end": 2,
                    "type": long_label,
                    "text": "the whole document, verbatim",
                }
            ],
        )
        assert len(result) == 1
        section = result[0]
        assert set(section) == {"start", "end", "type"}
        assert section["start"] == 1 and section["end"] == 2
        assert len(section["type"]) <= MAX_DISCOVERED_CLASS_NAME_CHARS
        assert section["type"].startswith("Page-one-reads")
        assert all(c.isalnum() or c in "-_" for c in section["type"])

    def test_a_well_formed_reply_is_unchanged(self, service):
        reply = [
            {"start": 1, "end": 2, "type": "W2-Form"},
            {"start": 3, "end": 3, "type": "Bank_Statement"},
        ]
        assert _detect(service, reply, file_bytes=_pdf(3)) == reply

    def test_pages_outside_the_document_are_dropped(self, service):
        result = _detect(
            service,
            [
                {"start": 1, "end": 3, "type": "Letter"},
                {"start": 4, "end": 9, "type": "Invoice"},
            ],
            file_bytes=_pdf(3),
        )
        assert result == [{"start": 1, "end": 3, "type": "Letter"}]


class TestNormalizeDetectedSections:
    @pytest.mark.parametrize(
        "entry",
        [
            "a string",
            {"end": 2, "type": "Letter"},
            {"start": 0, "end": 2, "type": "Letter"},
            {"start": 3, "end": 2, "type": "Letter"},
            {"start": True, "end": 2, "type": "Letter"},
            {"start": 1.5, "end": 2, "type": "Letter"},
            {"start": "one", "end": 2, "type": "Letter"},
            {"start": 1, "end": 2},
            {"start": 1, "end": 2, "type": {"nested": "x"}},
            {"start": 1, "end": 2, "type": "???"},
        ],
    )
    def test_an_entry_that_does_not_fit_is_dropped(self, entry):
        assert normalize_detected_sections([entry]) == []

    def test_page_numbers_written_as_text_or_floats_are_coerced(self):
        result = normalize_detected_sections(
            [{"start": "2", "end": 4.0, "type": "Letter"}], page_count=5
        )
        assert result == [{"start": 2, "end": 4, "type": "Letter"}]

    def test_the_number_of_sections_is_bounded(self):
        reply = [
            {"start": 1, "end": 1, "type": "Letter"}
            for _ in range(MAX_AUTO_DETECTED_SECTIONS + 5)
        ]
        assert len(normalize_detected_sections(reply)) == MAX_AUTO_DETECTED_SECTIONS
