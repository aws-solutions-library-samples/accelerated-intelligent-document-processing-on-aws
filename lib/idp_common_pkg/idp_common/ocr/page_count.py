# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""How many pages the OCR step will read in a file, without running OCR.

A PDF has the pages pypdfium2 finds, which is the count ``OcrService`` renders and
bills. An image is one page whatever it holds, because ``OcrService`` reads only its
first frame, so a multi-page TIFF counts as one. A text, CSV, Excel or Word file is
converted into pages by the OCR step, so its count is only known after conversion,
and :func:`ocr_page_count` answers ``None`` for it.

The SDK's fit check and guided mode's upload counting both ask this function, so
they agree with the OCR step on what a page is. pypdfium2 is imported on first use.
"""

from __future__ import annotations

import os
from typing import Union

from idp_common.ocr.file_types import routed_file_type

__all__ = [
    "IMAGE_FILE_TYPES",
    "PAGE_COUNT_PROBLEMS",
    "PageCountError",
    "ocr_page_count",
]

#: The routed file types ``OcrService`` processes as one image page.
IMAGE_FILE_TYPES = frozenset(
    {"jpg", "jpeg", "png", "gif", "bmp", "tiff", "tif", "webp"}
)

#: Why a file has no page count, as :attr:`PageCountError.problem`.
PAGE_COUNT_PROBLEMS = frozenset(
    {"unsupported-type", "damaged", "password-protected", "no-pages"}
)

Source = Union[str, "os.PathLike[str]", bytes]


class PageCountError(ValueError):
    """A file the OCR step cannot read pages from; ``problem`` says why."""

    def __init__(self, problem: str, detail: str = "") -> None:
        if problem not in PAGE_COUNT_PROBLEMS:
            raise ValueError(problem)
        super().__init__(f"{problem}: {detail}" if detail else problem)
        self.problem = problem


def _pdf_page_count(source: Source) -> int:
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    opened = source if isinstance(source, bytes) else os.fspath(source)
    try:
        pdf = pdfium.PdfDocument(opened)
    except pdfium.PdfiumError as error:
        if error.err_code in (pdfium_c.FPDF_ERR_PASSWORD, pdfium_c.FPDF_ERR_SECURITY):
            raise PageCountError("password-protected", str(error)) from error
        raise PageCountError("damaged", str(error)) from error
    try:
        pages = len(pdf)
    finally:
        pdf.close()
    if pages < 1:
        raise PageCountError("no-pages")
    return pages


def ocr_page_count(source: Source, file_name: str) -> int | None:
    """The pages the OCR step reads in ``source``, a path or the file's bytes.

    ``file_name`` decides the type, by extension, as the OCR step decides it
    (``file_types.routed_file_type``). Returns ``None`` for a type the OCR step
    converts into pages (text, CSV, Excel, Word). Raises :class:`PageCountError`
    with ``unsupported-type`` for a type it does not route by name, ``damaged`` for
    a PDF pypdfium2 cannot open, ``password-protected`` for an encrypted one, and
    ``no-pages`` for a PDF with none. An image is not opened.
    """
    routed = routed_file_type(file_name)
    if routed is None:
        raise PageCountError("unsupported-type", file_name)
    if routed == "pdf":
        return _pdf_page_count(source)
    if routed in IMAGE_FILE_TYPES:
        return 1
    return None
