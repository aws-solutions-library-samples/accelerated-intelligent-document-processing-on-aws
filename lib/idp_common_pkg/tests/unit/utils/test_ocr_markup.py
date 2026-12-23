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


# The removal as it was written before it was made linear. It is the reference
# for what the marker removal produces, so it is kept here verbatim and must not
# be "fixed": the comparison is only worth anything against the old behaviour.
_REFERENCE_MARKER_RE = re.compile(r"[ \t]*" + re.escape(ocr_markup.HANDWRITING_MARKER))


def _reference_markers(text):
    return _REFERENCE_MARKER_RE.sub("", text) if text else text


def _reference_markup(text):
    if not text:
        return text
    return _reference_markers(text.replace(f"\n\n{HANDWRITING_LEGEND}", ""))


_MARKER = ocr_markup.HANDWRITING_MARKER
# Every string of up to five of these tokens: markers at the start, at the end,
# adjacent to each other, after spaces, tabs and newlines, and no marker at all.
# The fragments are the marker's own prefix and suffix, so a near-miss marker is
# in the matrix too. A no-break space is whitespace that is not a space or a tab,
# so neither removal may take it.
_TOKENS = (" ", "\t", "\n", "x", _MARKER, "(HAND", "WRITING)", "\u00a0")


def _token_strings(max_len):
    strings = [""]
    frontier = [""]
    for _ in range(max_len):
        frontier = [s + t for s in frontier for t in _TOKENS]
        strings.extend(frontier)
    return strings


_MATRIX = _token_strings(5)


def test_the_matrix_covers_markers_and_their_absence():
    with_marker = [s for s in _MATRIX if _MARKER in s]
    assert len(with_marker) > 10_000
    assert len(_MATRIX) - len(with_marker) > 10_000
    assert f"\t {_MARKER}{_MARKER}" in _MATRIX
    assert f"x\n {_MARKER}" in _MATRIX


def test_marker_removal_is_byte_identical_to_the_regex_it_replaces():
    mismatches = [
        s
        for s in _MATRIX
        if ocr_markup.without_handwriting_markers(s) != _reference_markers(s)
    ]
    assert mismatches == []


def test_markup_removal_is_byte_identical_to_the_regex_it_replaces():
    pages = [
        PAGE_ON,
        PAGE_OFF,
        f"{BODY_ON}\n\n{HANDWRITING_LEGEND}",
        f" \t{_MARKER}Name: Smlth \t {_MARKER} {_MARKER}\n\t{_MARKER}\n\n"
        f"{HANDWRITING_LEGEND}\n\n{SIGNATURE_NOTE}",
        f"{HANDWRITING_LEGEND}",
        f"x\n\n{HANDWRITING_LEGEND} {_MARKER}",
    ] + [s + f"\n\n{HANDWRITING_LEGEND}" + s for s in _token_strings(3)]
    for page in pages:
        assert ocr_markup.without_handwriting_markup(page) == _reference_markup(page), (
            repr(page)
        )


# A model used as the OCR engine can emit a page holding a run of about a
# million spaces. The regex removal was quadratic in the length of a run no
# marker follows (1.7 s at 40,000 spaces), and took page classification past its
# 900-second Lambda timeout. Each shape below is a run of n characters; the ones
# with a marker after other text are the ones an early "no marker" return does
# not reach.
_RUN_SHAPES = (
    lambda n: " " * n,
    lambda n: "\t" * n,
    lambda n: " \t" * (n // 2),
    lambda n: " " * n + _MARKER,
    lambda n: " " * n + "x" + _MARKER,
    lambda n: "\t" * n + "x\n" + _MARKER,
    lambda n: f"{_MARKER}{' ' * n}x{' ' * n}{_MARKER}",
    lambda n: "\n" + " " * n + "\n\n" + HANDWRITING_LEGEND + " " * n + "x",
)
# Generous: the linear removal takes milliseconds at a million characters on a
# laptop. The quadratic one took about 11 s at 100,000, so the smaller size
# fails fast and the larger one is reached only by a linear implementation.
_TIME_BOUND_SECONDS = 2.0


@pytest.mark.parametrize("shape", range(len(_RUN_SHAPES)))
def test_a_long_whitespace_run_is_removed_in_linear_time(shape):
    import time

    for n in (100_000, 1_000_000):
        text = _RUN_SHAPES[shape](n)
        for fn in (
            ocr_markup.without_handwriting_markers,
            ocr_markup.without_handwriting_markup,
            ocr_markup.without_ocr_notes,
        ):
            start = time.perf_counter()
            fn(text)
            elapsed = time.perf_counter() - start
            assert elapsed < _TIME_BOUND_SECONDS, (fn.__name__, n, elapsed)


def test_the_run_shapes_keep_the_text_around_each_run():
    # The timing test measures only time, so pin that these shapes reach the
    # removal and are not short-circuited into a trivially fast wrong answer.
    n = 1_000
    assert ocr_markup.without_handwriting_markers(" " * n) == " " * n
    assert ocr_markup.without_handwriting_markers(" " * n + "x" + _MARKER) == (
        " " * n + "x"
    )
    assert ocr_markup.without_handwriting_markers(" " * n + _MARKER) == ""
