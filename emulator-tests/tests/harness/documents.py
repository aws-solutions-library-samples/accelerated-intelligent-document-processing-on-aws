# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Makes a scenario's PDF from a text file, so that a diff shows what it says.

The emulator's Textract reads the rendered page itself. It accepts at most eight million
pixels, which a letter page at the pipeline's 300 dots per inch exceeds, and it refuses a
dense scan. In this font it mistakes only the letters of :data:`MISREAD`, and now and then a
whole line, such as ``Your account valuation``. On GitHub's Linux runner it also read
``Earnings Statement`` as ``Earnings 5tatement``. So match an answer by a line it reads.
"""

from __future__ import annotations

import io
import re
from pathlib import Path

from reportlab.lib.pagesizes import A5
from reportlab.pdfgen import canvas

#: A line holding only this starts a new page.
PAGE_BREAK = "---"
MARGIN = 40
LINE = 26
MISREAD = re.compile("[CGQ]|ff")


def pdf(text_file: Path) -> bytes:
    pages: list[list[str]] = [[]]
    for line in text_file.read_text().splitlines():
        if found := MISREAD.search(line):
            raise ValueError(
                f"{text_file}: write {line!r} without {found[0]!r}, which the emulator's "
                "Textract mistakes for another letter"
            )
        if line == PAGE_BREAK:
            pages.append([])
        else:
            pages[-1].append(line)
    out = io.BytesIO()
    # invariant: the same text gives the same bytes on every run.
    drawing = canvas.Canvas(out, pagesize=A5, invariant=1)
    for page in pages:
        drawing.setFont("Helvetica", 14)
        for number, line in enumerate(page):
            drawing.drawString(MARGIN, A5[1] - MARGIN - LINE * number, line)
        drawing.showPage()
    drawing.save()
    return out.getvalue()
