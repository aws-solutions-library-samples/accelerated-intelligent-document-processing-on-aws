# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Which objects of an existing document a direct upload may write.

``artifact_shape`` names a key relative to the document that owns it, and
``uploadDocument`` admits only a page's text in the Output bucket. A document in a
review queue is edited only through its queue item, so ``assert_not_in_review``
refuses a direct write to it with the ``QUEUE_MANAGED`` code the UI shows.
"""

import logging

import pytest

from idp_common.review_queues.section_writes import (
    PAGE_TEXT,
    QUEUE_MANAGED_MESSAGE,
    SECTION_RESULT,
    artifact_shape,
    assert_not_in_review,
)

DOC = "in/a b.pdf"


@pytest.mark.unit
class TestArtifactShape:
    @pytest.mark.parametrize(
        "relative", ["pages/1/result.json", "pages/12/parsedResult.json"]
    )
    def test_a_pages_text_is_page_text(self, relative):
        assert artifact_shape(DOC, f"{DOC}/{relative}") == PAGE_TEXT

    def test_a_section_result_is_a_section_result(self):
        assert artifact_shape(DOC, f"{DOC}/sections/1/result.json") == SECTION_RESULT

    @pytest.mark.parametrize(
        "relative",
        [
            "review/status.json",
            "review/drafts/c/1/000001.json",
            "pages/1/metering.json",
            "pages/1/rawText.json",
            "pages/1/image.jpg",
            "pages/1/x/result.json",
            "runs/r1/other.json",
            "runs/r1/manifest.json",
            "summary/summary.json",
            "sections/1/other.json",
            "result.json",
        ],
    )
    def test_every_other_object_of_the_document_has_no_shape(self, relative):
        assert artifact_shape(DOC, f"{DOC}/{relative}") is None

    def test_the_shape_is_relative_to_the_owner(self):
        # A page text of a deeper key is not one of this document's page texts.
        assert artifact_shape(DOC, f"{DOC}/sub/pages/1/result.json") is None
        assert artifact_shape(DOC, "other.pdf/pages/1/result.json") is None
        assert artifact_shape(DOC, f"{DOC}x/pages/1/result.json") is None
        assert artifact_shape("", "pages/1/result.json") is None


@pytest.mark.unit
class TestNotInReview:
    def test_an_in_review_document_is_refused_with_a_warning(self, caplog):
        with caplog.at_level(logging.WARNING):
            with pytest.raises(ValueError) as excinfo:
                assert_not_in_review({"HITLStatus": "in_review"})
        assert str(excinfo.value) == QUEUE_MANAGED_MESSAGE
        assert str(excinfo.value).startswith("QUEUE_MANAGED:")
        assert any(
            "Rejecting" in r.getMessage() and r.levelno == logging.WARNING
            for r in caplog.records
        )

    @pytest.mark.parametrize("status", ["complete", "rejected", "REVIEW_IN_PROGRESS"])
    def test_a_finished_or_legacy_review_passes(self, status):
        assert_not_in_review({"HITLStatus": status})

    @pytest.mark.parametrize("row", [None, {}, {"PK": "doc#x"}])
    def test_no_row_or_status_passes(self, row):
        assert_not_in_review(row)
