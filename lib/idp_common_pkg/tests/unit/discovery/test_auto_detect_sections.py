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
            {"start": page, "end": page, "type": "Letter"}
            for page in range(1, MAX_AUTO_DETECTED_SECTIONS + 6)
        ]
        assert len(normalize_detected_sections(reply)) == MAX_AUTO_DETECTED_SECTIONS


class TestSectionsAreAPageMapOfTheDocument:
    """Sections come back in page order and never overlap, so a reply can name at
    most one label per page however many entries the model writes."""

    def test_a_page_already_labelled_gets_no_second_label(self):
        reply = [
            {"start": 1, "end": 1, "type": "Page-one-text-part-1"},
            {"start": 1, "end": 1, "type": "Page-one-text-part-2"},
            {"start": 2, "end": 2, "type": "Letter"},
            {"start": 2, "end": 2, "type": "Letter-again"},
        ]
        assert normalize_detected_sections(reply, page_count=3) == [
            {"start": 1, "end": 1, "type": "Page-one-text-part-1"},
            {"start": 2, "end": 2, "type": "Letter"},
        ]

    def test_a_shared_boundary_page_keeps_the_later_pages_labelled(self):
        reply = [
            {"start": 1, "end": 3, "type": "A"},
            {"start": 3, "end": 5, "type": "B"},
        ]
        assert normalize_detected_sections(reply, page_count=5) == [
            {"start": 1, "end": 3, "type": "A"},
            {"start": 4, "end": 5, "type": "B"},
        ]

    def test_finer_sections_win_over_an_enclosing_entry(self):
        reply = [
            {"start": 1, "end": 5, "type": "Whole"},
            {"start": 1, "end": 2, "type": "A"},
            {"start": 3, "end": 5, "type": "B"},
        ]
        assert normalize_detected_sections(reply, page_count=5) == [
            {"start": 1, "end": 2, "type": "A"},
            {"start": 3, "end": 5, "type": "B"},
        ]

    def test_every_finer_section_survives_an_enclosing_entry(self):
        reply = [
            {"start": 1, "end": 5, "type": "Whole"},
            {"start": 1, "end": 2, "type": "A"},
            {"start": 3, "end": 4, "type": "B"},
            {"start": 5, "end": 5, "type": "C"},
        ]
        assert [
            s["type"] for s in normalize_detected_sections(reply, page_count=5)
        ] == [
            "A",
            "B",
            "C",
        ]

    def test_an_enclosing_entry_labels_the_pages_finer_sections_do_not_reach(self):
        reply = [
            {"start": 1, "end": 10, "type": "Whole"},
            {"start": 1, "end": 2, "type": "A"},
            {"start": 3, "end": 3, "type": "B"},
        ]
        assert normalize_detected_sections(reply, page_count=10) == [
            {"start": 1, "end": 2, "type": "A"},
            {"start": 3, "end": 3, "type": "B"},
            {"start": 4, "end": 10, "type": "Whole"},
        ]

    def test_a_gap_between_finer_sections_keeps_the_enclosing_label(self):
        reply = [
            {"start": 1, "end": 10, "type": "Whole"},
            {"start": 1, "end": 2, "type": "A"},
            {"start": 3, "end": 3, "type": "B"},
            {"start": 6, "end": 10, "type": "C"},
        ]
        assert normalize_detected_sections(reply, page_count=10) == [
            {"start": 1, "end": 2, "type": "A"},
            {"start": 3, "end": 3, "type": "B"},
            {"start": 4, "end": 5, "type": "Whole"},
            {"start": 6, "end": 10, "type": "C"},
        ]

    def test_out_of_order_sections_are_returned_in_page_order(self):
        reply = [
            {"start": 3, "end": 4, "type": "Invoice"},
            {"start": 1, "end": 2, "type": "Letter"},
        ]
        assert normalize_detected_sections(reply, page_count=4) == [
            {"start": 1, "end": 2, "type": "Letter"},
            {"start": 3, "end": 4, "type": "Invoice"},
        ]

    def test_a_reply_names_no_more_labels_than_the_document_has_pages(self, service):
        reply = [
            {"start": 1 + i % 3, "end": 1 + i % 3, "type": f"Chunk-{i}"}
            for i in range(300)
        ]
        result = _detect(service, reply, file_bytes=_pdf(3))
        assert [s["start"] for s in result] == [1, 2, 3]

    def test_an_entry_without_a_start_does_not_stop_the_others(self):
        reply = [
            {"end": 1, "type": "No-start"},
            "not a dict",
            {"start": 1, "end": 1, "type": "Letter"},
        ]
        assert normalize_detected_sections(reply, page_count=1) == [
            {"start": 1, "end": 1, "type": "Letter"}
        ]
