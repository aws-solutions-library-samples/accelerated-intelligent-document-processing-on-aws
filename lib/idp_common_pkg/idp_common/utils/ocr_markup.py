# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Remove the markup ``ocr.mark_handwriting`` adds to page text.

A page-content regex describes what is printed on the page, so it is matched
against the page text without the in-line ``(HANDWRITING)`` marker and without
the notes the OCR step appends after the text. With the setting off the text has
neither, so the result is the text unchanged.

This keeps its own copy of the OCR note headers rather than importing
``idp_common.ocr``, so the packages stay independent. A test keeps the copy equal
to ``idp_common.ocr.service.OCR_NOTE_HEADERS``.
"""

import re

OCR_NOTE_HEADERS = (
    "--- OCR handwriting markers ---",
    "--- OCR signature detections ---",
)

# An appended note follows a blank line and starts with its exact header line.
_OCR_NOTE_HEADER_RE = re.compile(
    r"\n[ \t]*\n(?:"
    + "|".join(re.escape(header) for header in OCR_NOTE_HEADERS)
    + r")[ \t]*$",
    re.M,
)
_HANDWRITING_MARKER_RE = re.compile(r"[ \t]*\(HANDWRITING\)")


def without_ocr_markup(text: str) -> str:
    """The page text without appended OCR notes and handwriting markers."""
    if not text:
        return text
    match = _OCR_NOTE_HEADER_RE.search(text)
    if match:
        text = text[: match.start()]
    return _HANDWRITING_MARKER_RE.sub("", text)
