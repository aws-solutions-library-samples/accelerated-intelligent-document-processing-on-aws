# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Text the OCR step adds to a page's text, and how to remove it.

This module is the one definition of the ``ocr.mark_handwriting`` marker and
legend and of the headers of the notes the OCR step appends after a page's text.
``idp_common.ocr.service`` writes them from here, and the code that reads page
text removes them from here. It lives in ``idp_common.utils`` because
``idp_common.ocr.service`` imports ``idp_common.utils``, so ``utils`` cannot
import ``ocr`` without a cycle.

Two removals, for two purposes:

- ``without_handwriting_markup`` removes only what ``ocr.mark_handwriting`` adds:
  the in-line marker and the handwriting legend. Page-content regexes use it, so
  a pattern matches the same with that setting on or off. The signature-detection
  note (the ``SIGNATURES`` Textract feature) is left in place, as it was before
  the setting existed.
- ``without_ocr_notes`` cuts the text at the first appended note of either kind.
  Reading the printed page number uses it, because no appended note is printed on
  the page and none may take up the footer zone.
"""

import re

# ocr.mark_handwriting: appended, on each LINE, to the last word of each run of
# words Textract typed as handwriting (WORD-level TextType).
HANDWRITING_MARKER = "(HANDWRITING)"

# First line of each note the OCR step appends after a page's text. Every such
# note starts with one of these on its own line, after a blank line.
HANDWRITING_LEGEND_HEADER = "--- OCR handwriting markers ---"
SIGNATURE_SUMMARY_HEADER = "--- OCR signature detections ---"
OCR_NOTE_HEADERS = (HANDWRITING_LEGEND_HEADER, SIGNATURE_SUMMARY_HEADER)

# Added to a page's text when at least one marker was inserted, so the model is
# told what the marker means and not to copy it into a value.
HANDWRITING_LEGEND = (
    f"{HANDWRITING_LEGEND_HEADER}\n"
    f"Text followed by {HANDWRITING_MARKER} was read from handwriting by the OCR "
    "engine. Handwriting is more likely than printed text to contain misread "
    "characters. The marker is not part of the text: never copy it into a value."
)

# Only these exact headers count. A looser pattern would also match text a page
# prints itself (a printed "OCR Report" banner between dashes, say).
_OCR_NOTE_HEADER_RE = re.compile(
    r"\n[ \t]*\n(?:"
    + "|".join(re.escape(header) for header in OCR_NOTE_HEADERS)
    + r")[ \t]*$",
    re.M,
)
# The legend exactly as the OCR step appends it: after a blank line.
_HANDWRITING_LEGEND_BLOCK = f"\n\n{HANDWRITING_LEGEND}"


def without_handwriting_markers(text: str) -> str:
    """The text with every in-line handwriting marker removed.

    Each marker goes together with the spaces and tabs directly before it, which
    is what ``re.sub(r"[ \\t]*" + re.escape(HANDWRITING_MARKER), "", text)``
    removes. That regex is not used because it is quadratic in the length of a
    run of spaces or tabs that no marker follows: the search tries a match from
    every position in the run and each attempt scans the rest of it. A model
    used as the OCR engine can emit a page holding a run of a million spaces,
    which took that search past a 900-second Lambda timeout. Splitting on the
    marker and stripping the end of each piece reads every character a bounded
    number of times. The marker holds no space or tab, so the run a piece ends
    with is exactly the run the regex would have matched.
    """
    if not text or HANDWRITING_MARKER not in text:
        return text
    pieces = text.split(HANDWRITING_MARKER)
    return "".join(piece.rstrip(" \t") for piece in pieces[:-1]) + pieces[-1]


def without_handwriting_markup(text: str) -> str:
    """The text without what ``ocr.mark_handwriting`` adds.

    Removes the appended handwriting legend and the in-line markers, and keeps
    everything else, including the signature-detection note. A page that prints
    the literal text ``(HANDWRITING)`` itself loses it too; the marker cannot be
    told apart from such text.
    """
    if not text:
        return text
    return without_handwriting_markers(text.replace(_HANDWRITING_LEGEND_BLOCK, ""))


def without_ocr_notes(text: str) -> str:
    """The text up to the first note the OCR step appended, of either kind."""
    if not text:
        return text
    match = _OCR_NOTE_HEADER_RE.search(text)
    return text[: match.start()] if match else text
