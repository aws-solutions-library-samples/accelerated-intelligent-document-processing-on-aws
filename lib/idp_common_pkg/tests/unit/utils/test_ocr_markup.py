# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Page-content regexes are matched on page text without ocr.mark_handwriting markup."""

import re

from idp_common.ocr.service import HANDWRITING_LEGEND, OCR_NOTE_HEADERS
from idp_common.utils import ocr_markup
from idp_common.utils.ocr_markup import without_ocr_markup


def test_note_headers_match_the_ocr_service():
    assert tuple(ocr_markup.OCR_NOTE_HEADERS) == tuple(OCR_NOTE_HEADERS)


def test_text_without_markup_is_unchanged():
    text = "Name: Smith\nTotal: 5"
    assert without_ocr_markup(text) == text
    assert without_ocr_markup("") == ""


def test_marker_and_legend_are_removed():
    text = "Name: Smlth (HANDWRITING)\nTotal: 5\n\n" + HANDWRITING_LEGEND
    assert without_ocr_markup(text) == "Name: Smlth\nTotal: 5"


def test_pattern_matches_the_same_with_the_setting_on():
    pattern = re.compile(r"Name:\s+Smlth$", re.M)
    marked = "Name: Smlth (HANDWRITING)\n\n" + HANDWRITING_LEGEND
    assert pattern.search(without_ocr_markup(marked))
    assert not pattern.search(marked)


def test_policy_page_regex_ignores_markup():
    from types import SimpleNamespace

    from idp_common.rule_validation.policy_classification import (
        PolicyClassificationService,
    )

    policy = SimpleNamespace(
        policy_type="p1",
        document_page_content_regex="Smlth$",
        _compiled_content_regex=re.compile(r"Smlth$", re.M),
    )
    classifier = PolicyClassificationService.__new__(PolicyClassificationService)
    classifier.policy_classes = [policy]
    text = "Name: Smlth (HANDWRITING)\n\n" + HANDWRITING_LEGEND
    assert classifier._check_page_content_regex(text, "1", []) == ["p1"]


def test_page_type_regex_ignores_markup():
    from idp_common.extraction.page_type_resolver import resolve_page_types

    schema = {
        "x-aws-idp-page-types": [
            {"name": "signed", "x-aws-idp-document-page-content-regex": r"Smlth$"},
            {"name": "legend", "x-aws-idp-document-page-content-regex": "handwriting"},
        ]
    }
    text = "Name: Smlth (HANDWRITING)\n\n" + HANDWRITING_LEGEND
    presence = resolve_page_types(schema, {"1": text})
    assert presence.page_id_to_page_type == {"1": "signed"}
