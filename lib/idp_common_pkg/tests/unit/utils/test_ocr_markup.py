# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Page-content regexes match the same with ocr.mark_handwriting on or off.

They are matched on the page text without the handwriting marker and legend.
The signature-detection note, which the SIGNATURES feature writes independently
of that setting, stays in the text they match.
"""

import re
from types import SimpleNamespace

import pytest

from idp_common.extraction.page_type_resolver import resolve_page_types
from idp_common.ocr import service as ocr_service
from idp_common.rule_validation.policy_classification import (
    PolicyClassificationService,
)
from idp_common.utils import ocr_markup
from idp_common.utils.ocr_markup import (
    HANDWRITING_LEGEND,
    SIGNATURE_SUMMARY_HEADER,
    without_handwriting_markup,
    without_ocr_notes,
)

pytestmark = pytest.mark.unit

BODY_OFF = "Name: Smlth\nTotal: 5"
BODY_ON = "Name: Smlth (HANDWRITING)\nTotal: 5"
SIGNATURE_NOTE = (
    f"{SIGNATURE_SUMMARY_HEADER}\n"
    "The OCR engine flagged 1 region on this page as containing a signature."
)
# Page text as the OCR step writes it: the legend, when present, comes before
# the signature note.
PAGE_OFF = f"{BODY_OFF}\n\n{SIGNATURE_NOTE}"
PAGE_ON = f"{BODY_ON}\n\n{HANDWRITING_LEGEND}\n\n{SIGNATURE_NOTE}"


def test_the_ocr_service_writes_the_shared_definitions():
    assert ocr_service.HANDWRITING_LEGEND is ocr_markup.HANDWRITING_LEGEND
    assert ocr_service.HANDWRITING_MARKER is ocr_markup.HANDWRITING_MARKER
    assert ocr_service.OCR_NOTE_HEADERS is ocr_markup.OCR_NOTE_HEADERS


def test_text_without_handwriting_markup_is_unchanged():
    assert without_handwriting_markup(BODY_OFF) == BODY_OFF
    assert without_handwriting_markup(PAGE_OFF) == PAGE_OFF
    assert without_handwriting_markup("") == ""


def test_marked_page_reads_as_the_unmarked_page():
    assert without_handwriting_markup(PAGE_ON) == PAGE_OFF
    assert without_handwriting_markup(f"{BODY_ON}\n\n{HANDWRITING_LEGEND}") == (
        BODY_OFF
    )


def test_the_signature_note_is_kept():
    assert SIGNATURE_SUMMARY_HEADER in without_handwriting_markup(PAGE_ON)


def test_without_ocr_notes_cuts_both_notes():
    assert without_ocr_notes(PAGE_ON) == BODY_ON
    assert without_ocr_notes(PAGE_OFF) == BODY_OFF


def _policy(pattern):
    classifier = PolicyClassificationService.__new__(PolicyClassificationService)
    classifier.policy_classes = [
        SimpleNamespace(
            policy_type="p1",
            document_page_content_regex=pattern,
            _compiled_content_regex=re.compile(pattern, re.M | re.I),
        )
    ]
    return classifier


def test_policy_regex_matches_the_same_on_or_off():
    for pattern, expected in [(r"Smlth$", ["p1"]), ("handwriting", [])]:
        classifier = _policy(pattern)
        on = classifier._check_page_content_regex(PAGE_ON, "1", [])
        off = classifier._check_page_content_regex(PAGE_OFF, "1", [])
        assert on == off == expected, pattern


def test_policy_regex_still_sees_the_signature_note():
    assert _policy("signature")._check_page_content_regex(PAGE_OFF, "1", []) == ["p1"]


def _page_types(text):
    schema = {
        "x-aws-idp-page-types": [
            {"name": "named", "x-aws-idp-document-page-content-regex": r"(?m)Smlth$"},
            {"name": "legend", "x-aws-idp-document-page-content-regex": "handwriting"},
        ]
    }
    return resolve_page_types(schema, {"1": text}).page_id_to_page_type


def test_page_type_regex_matches_the_same_on_or_off():
    assert _page_types(PAGE_ON) == _page_types(PAGE_OFF) == {"1": "named"}


def test_page_type_regex_still_sees_the_signature_note():
    schema = {
        "x-aws-idp-page-types": [
            {
                "name": "SignaturePage",
                "x-aws-idp-document-page-content-regex": "(?i)signature",
            }
        ]
    }
    for text in (PAGE_OFF, PAGE_ON):
        presence = resolve_page_types(schema, {"1": text})
        assert presence.page_id_to_page_type == {"1": "SignaturePage"}


def _classifier(pattern):
    from idp_common.classification.service import ClassificationService

    service = ClassificationService.__new__(ClassificationService)
    service.granularity = ClassificationService.GRANULARITY_PAGE
    service.document_types = [
        SimpleNamespace(
            type_name="c1",
            document_page_content_regex=pattern,
            _compiled_content_regex=re.compile(pattern, re.M | re.I),
        )
    ]
    return service


def test_class_regex_matches_the_same_on_or_off():
    for pattern, expected in [(r"Smlth$", "c1"), ("handwriting", None)]:
        service = _classifier(pattern)
        on = service._check_page_content_regex(PAGE_ON)
        off = service._check_page_content_regex(PAGE_OFF)
        assert on == off == expected, pattern


def test_class_regex_still_sees_the_signature_note():
    assert _classifier("signature")._check_page_content_regex(PAGE_OFF) == "c1"
