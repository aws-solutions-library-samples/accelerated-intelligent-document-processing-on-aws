# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A blank page does not decide the class of a page-limited document.

With ``maxPagesForClassification`` the classifier sees a sample of the document's
pages and the whole document takes the sample's class. With images off, a page OCR
read as blank has nothing a classification call can see: page granularity labels it
``unclassified`` with a no-content reason, and at packet granularity a sample with
no text is labelled the same way without a model call. When the sample was the
first N pages and those were blank — a blank cover sheet, under a limit of 1 — the
whole document took ``unclassified`` from them, pages with text included, and the
one warning recorded named only the sampled pages.

The sample is now the first N pages that have content. A blank page passed over on
the way is given the document's class and named in the
``classification_page_no_content`` warning, as it is when no limit is set. Only a
document with no text on any page read is labelled ``unclassified``, and then the
warning names every page read.

The page text is what the Textract OCR path writes (the real
``OcrService._parse_textract_response`` over a page with no detected text, from
``test_blank_packet_document``), read back through the real
``idp_common.s3.get_text_content`` from moto's S3. Only the model call is replaced.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import pytest

from idp_common.models import Document, Status
from tests.unit.classification.test_blank_packet_document import (
    _document,
    _issues,
    _run,
    _service,
)

pytestmark = pytest.mark.unit

GRANULARITIES = ["page", "packet"]


def _limited(granularity: str, limit: Optional[int] = 1, **classification: Any):
    settings: Dict[str, Any] = {"sectionSplitting": "disabled", **classification}
    if limit is not None:
        settings["maxPagesForClassification"] = str(limit)
    return _service(granularity=granularity, **settings)


def _texts(pages: int, blank: tuple[str, ...]) -> Dict[str, Optional[str]]:
    """``INVOICE <n>`` on every page not in ``blank``; ``blank`` pages keep the
    Textract parser's empty text."""
    return {str(i): f"INVOICE {i}" for i in range(1, pages + 1) if str(i) not in blank}


def _reply(granularity: str, pages: int) -> Dict[str, Any]:
    if granularity == "page":
        return {"class": "invoice"}
    return {
        "segments": [
            {"ordinal_start_page": 1, "ordinal_end_page": pages, "type": "invoice"}
        ]
    }


def _sent_pages(calls: List[Any], pages: int) -> List[str]:
    """The pages whose text reached a model call."""
    sent = json.dumps(calls)
    return [str(i) for i in range(1, pages + 1) if f"INVOICE {i}" in sent]


def _issue_rows(document: Document):
    return [
        (i.stage, i.severity, i.code, i.details, i.message) for i in _issues(document)
    ]


@pytest.mark.parametrize("granularity", GRANULARITIES)
class TestABlankSampleDoesNotLabelPagesWithText:
    def test_a_blank_first_page_under_a_limit_of_one(self, granularity):
        texts = _texts(4, blank=("1",))
        result, calls = _run(
            _limited(granularity),
            _document(4),
            page_texts=texts,
            reply=_reply(granularity, 2),
        )
        # The sample runs to the first page with text, and no further.
        assert len(calls) == 1
        assert _sent_pages(calls, 4) == ["2"]
        assert result.status != Status.FAILED
        assert result.errors == []
        assert [(s.classification, s.page_ids) for s in result.sections] == [
            ("invoice", ["1", "2", "3", "4"])
        ]
        assert {p.classification for p in result.pages.values()} == {"invoice"}

    def test_the_outcome_is_the_one_no_limit_gives(self, granularity):
        """With every page classified under ``sectionSplitting: disabled`` the
        blank page is out-voted (page granularity names it in a warning; a
        packet call sees it beside the others and gives none). The limit
        changes how many pages are sent, not what the document ends up as."""
        texts = _texts(3, blank=("1",))
        limited, _ = _run(
            _limited(granularity),
            _document(3),
            page_texts=texts,
            reply=_reply(granularity, 2),
        )
        full, _ = _run(
            _limited(granularity, limit=None),
            _document(3),
            page_texts=texts,
            reply=_reply(granularity, 3),
        )
        assert [(s.classification, s.page_ids) for s in limited.sections] == [
            (s.classification, s.page_ids) for s in full.sections
        ]
        assert {p: pg.classification for p, pg in limited.pages.items()} == {
            p: pg.classification for p, pg in full.pages.items()
        }
        assert _issue_rows(limited) == _issue_rows(full)

    def test_blank_pages_do_not_count_toward_the_limit(self, granularity):
        """Limit 2 over blank, blank, text, blank, text, text: the sample is
        pages 1 to 5, the two pages with text being 3 and 5."""
        texts = _texts(6, blank=("1", "2", "4"))
        result, calls = _run(
            _limited(granularity, limit=2),
            _document(6),
            page_texts=texts,
            reply=_reply(granularity, 5),
        )
        assert _sent_pages(calls, 6) == ["3", "5"]
        assert [(s.classification, s.page_ids) for s in result.sections] == [
            ("invoice", ["1", "2", "3", "4", "5", "6"])
        ]
        if granularity == "packet":
            assert len(calls) == 1

    def test_a_document_with_no_text_names_every_page(self, granularity):
        """Nothing to classify anywhere: every page is ``unclassified``, no model
        is called, and the warning names all of them, not only the first N."""
        result, calls = _run(_limited(granularity), _document(4))
        assert calls == []
        assert result.status != Status.FAILED
        assert [(s.classification, s.page_ids) for s in result.sections] == [
            ("unclassified", ["1", "2", "3", "4"])
        ]
        (issue,) = _issues(result)
        assert (issue.severity, issue.code) == (
            "warning",
            "classification_page_no_content",
        )
        assert issue.details == {"page_ids": ["1", "2", "3", "4"]}
        full, _ = _run(_limited(granularity, limit=None), _document(4))
        assert _issue_rows(result) == _issue_rows(full)

    def test_a_sample_with_text_reads_nothing_beyond_itself(self, granularity):
        """The look-ahead costs nothing when the first N pages have content."""
        service = _limited(granularity, limit=2)
        document = _document(5)
        reads: List[str] = []

        def text(uri: str) -> str:
            reads.append(uri.split("/")[-2])
            return f"INVOICE {uri.split('/')[-2]}"

        with patch("idp_common.s3.get_text_content", side_effect=text):
            limited = service._limit_pages_for_classification(document)
        assert list(limited.pages) == ["1", "2"]
        assert set(reads) <= {"1", "2"}


def test_page_granularity_names_the_blank_page_as_given_the_class():
    """The blank page that no longer decides the class is still visible: named
    in the warning, which says it was given the section's class."""
    result, _ = _run(_limited("page"), _document(4), page_texts=_texts(4, blank=("1",)))
    (issue,) = _issues(result)
    assert (issue.severity, issue.code) == ("warning", "classification_page_no_content")
    assert issue.details == {"page_ids": ["1"]}
    assert "section whose class is 'invoice', so they were given that class" in (
        issue.message
    )


class TestWhereABlankTextPageIsNotKnownToBeEmpty:
    @staticmethod
    def _sample(service, pages: int = 3):
        """The sample chosen, and the pages read to choose it. The reader
        records rather than raising: a read error is caught and means "not
        known to be blank", so a raising stub would pass either way."""
        reads: List[str] = []

        def text(uri: str) -> str:
            reads.append(uri.split("/")[-2])
            return ""

        with patch("idp_common.s3.get_text_content", side_effect=text):
            limited = service._limit_pages_for_classification(_document(pages))
        return list(limited.pages), reads

    def test_the_stub_sees_a_read_when_blank_pages_are_skipped(self):
        """The control for the cases below: images off, every page read.

        The order of the reads is not asserted, because it is not part of the
        contract. ``_sample_page_ids`` reads in rounds: the first reads only the
        pages a sample with no blank page needs (page 1 here), and each later
        round reads up to ``max_workers`` pages concurrently, so pages 2 and 3
        reach the stub in whichever order the threads run. The verdicts are
        consumed in page order, so the sample chosen does not depend on it. What
        is asserted is the sample and that every page was read exactly once; the
        size of the first round is pinned by
        ``test_a_sample_with_text_reads_nothing_beyond_itself``."""
        sample, reads = self._sample(_limited("page"))
        assert sample == ["1", "2", "3"]
        assert sorted(reads) == ["1", "2", "3"]

    def test_with_images_on_the_sample_is_the_first_pages(self):
        """A page with no text still has an image the call is sent, so it is
        not passed over and no page is read to choose the sample."""
        service = _limited("page", modality={"text": True, "images": True})
        assert self._sample(service) == (["1"], [])

    def test_with_section_images_on_split_then_classify_does_not_skip(self):
        service = _limited("packet", strategy="split_then_classify")
        section = (
            service.config.classification.split_then_classify.section_classification.llm
        )
        section.modality.images = True
        assert self._sample(service) == (["1"], [])

    def test_with_ocr_backend_none_blank_text_says_nothing(self):
        """Every page's text is blank by design, so none is read. Images are
        inferred from the prompt: stated off beside backend none, the
        configuration is refused at load."""
        service = _limited("page", ocr_backend="none", modality={"text": True})
        assert service._resolve_modality() == (True, False)
        assert self._sample(service) == (["1"], [])

    def test_a_non_bedrock_backend_does_not_skip(self):
        service = _limited("page")
        service.backend = "sagemaker"
        assert self._sample(service) == (["1"], [])

    def test_a_page_whose_text_could_not_be_read_stays_in_the_sample(self):
        """Not known to be blank, so it is classified as before (and fails)."""
        result, calls = _run(
            _limited("page"),
            _document(3),
            page_texts={"1": None, "2": "INVOICE 2", "3": "INVOICE 3"},
        )
        assert calls == []
        assert _sent_pages(calls, 3) == []
        assert result.pages["1"].classification == "unclassified"
        assert any(i.code == "classification_failed" for i in _issues(result))


def test_the_zero_inference_short_circuit_reads_the_same_sample():
    """A document-name class pin calls no model, and reports the blank pages of
    the sample the model path would classify: here every page, because none
    has text, where before it named only the first."""
    result, calls = _run(
        _limited("page", regex_for="blank_fax"), _document(3, name="fax-001.pdf")
    )
    assert calls == []
    assert [(s.classification, s.page_ids) for s in result.sections] == [
        ("blank_fax", ["1", "2", "3"])
    ]
    (issue,) = _issues(result)
    assert issue.code == "classification_page_no_content"
    assert issue.details == {"page_ids": ["1", "2", "3"]}
