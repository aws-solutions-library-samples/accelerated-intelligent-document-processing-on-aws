# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A section with no readable page text fails the document with the real reason.

``process_one_section`` inside ``validate_document_async`` returned a bare dict for a
section with no page text, while every other branch and the caller use a
``(responses, chunks, chunking)`` triple. A section none of whose pages is in
``document.pages`` therefore failed the document with "not enough values to
unpack" beside the real "Page N not found in document" error. The section must
neither crash the unpacking nor be reported as validated.
"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from idp_common.models import Document, Page, Section, Status
from idp_common.rule_validation.service import RuleValidationService

_CONFIG = {
    "rule_validation": {
        "fact_extraction": {
            "model": "us.amazon.nova-lite-v1:0",
            "system_prompt": "s",
            "task_prompt": "{DOCUMENT_TEXT} {rule}",
            "temperature": 0.0,
            "top_k": 1,
            "top_p": 0.1,
            "max_tokens": 100,
        }
    }
}


def _document(pages: dict, section_page_ids: list) -> Document:
    return Document(
        id="internal-doc-id",
        input_bucket="in",
        input_key="doc.pdf",
        output_bucket="out",
        status=Status.RULE_VALIDATION,
        num_pages=len(pages),
        pages=pages,
        sections=[
            Section(section_id="1", classification="w2", page_ids=section_page_ids)
        ],
    )


@pytest.fixture
def service() -> RuleValidationService:
    return RuleValidationService(region="us-west-2", config=_CONFIG)


@pytest.mark.unit
def test_a_section_whose_pages_are_all_missing_fails_with_the_page_error(service):
    document = _document(pages={}, section_page_ids=["2"])

    with (
        patch("idp_common.rule_validation.service.s3.get_text_content") as read,
        patch("idp_common.rule_validation.service.s3.write_content") as write,
    ):
        returned = asyncio.run(service.validate_document_async(document, _CONFIG))

    assert returned.status == Status.FAILED
    assert "Page 2 not found in document" in returned.errors
    assert any(
        "Section 1 has no page text to validate" in e and "Page 2" in e
        for e in returned.errors
    ), returned.errors
    assert not any("unpack" in e for e in returned.errors), returned.errors
    # Nothing was validated, so no result may be recorded or written.
    assert returned.rule_validation_result is None
    read.assert_not_called()
    write.assert_not_called()


@pytest.mark.unit
def test_a_section_with_no_pages_fails_rather_than_passing(service):
    document = _document(pages={}, section_page_ids=[])

    with patch("idp_common.rule_validation.service.s3.write_content") as write:
        returned = asyncio.run(service.validate_document_async(document, _CONFIG))

    assert returned.status == Status.FAILED
    assert any("the section lists no pages" in e for e in returned.errors)
    assert not any("unpack" in e for e in returned.errors), returned.errors
    write.assert_not_called()


@pytest.mark.unit
def test_a_section_with_one_page_present_is_still_validated(service):
    """Unchanged: a missing page among present ones is recorded, not fatal."""
    document = _document(
        pages={"1": Page(page_id="1", parsed_text_uri="s3://out/doc.pdf/1/p.txt")},
        section_page_ids=["1", "2"],
    )

    with (
        patch(
            "idp_common.rule_validation.service.s3.get_text_content",
            return_value="text",
        ),
        patch("idp_common.rule_validation.service.s3.write_content"),
    ):
        returned = asyncio.run(service.validate_document_async(document, _CONFIG))

    assert returned.status != Status.FAILED, returned.errors
    assert "Page 2 not found in document" in returned.errors
    assert not any("has no page text" in e for e in returned.errors)
