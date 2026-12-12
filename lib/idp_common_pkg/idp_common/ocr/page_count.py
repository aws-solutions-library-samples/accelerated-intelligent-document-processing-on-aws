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

pdfium is not thread-safe, so every call this module makes into it holds one
module-level lock; a caller counting from several threads gets the same answers it
would get from one. pdfium's last-error code is not reliable either: it is neither
set nor cleared on every failure, so a failed open can carry the code of an earlier
one. Why a PDF did not open is therefore read from its bytes, not from that code.
"""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Union

from idp_common.ocr.file_types import routed_file_type

__all__ = [
    "IMAGE_FILE_TYPES",
    "PAGE_COUNT_PROBLEMS",
    "PageCountError",
    "ocr_page_count",
    "opened_pdf",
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

_PDFIUM = threading.Lock()

#: An ``/Encrypt`` entry naming the encryption dictionary, as a trailer or a
#: cross-reference stream carries it; never compressed, so a byte search finds it.
_ENCRYPT_ENTRY = re.compile(rb"/Encrypt\s*(?:\d+\s+\d+\s+R|<<)")
_PAGE_TREE_NODE = re.compile(rb"/Type\s*/Pages\b")
_NO_KIDS = re.compile(rb"/Count\s*0\b")
#: How far either side of ``/Type /Pages`` its node's ``<<`` and ``>>`` are sought.
_NODE_REACH = 4096


class PageCountError(ValueError):
    """A file the OCR step cannot read pages from; ``problem`` says why."""

    def __init__(self, problem: str, detail: str = "") -> None:
        if problem not in PAGE_COUNT_PROBLEMS:
            raise ValueError(problem)
        super().__init__(f"{problem}: {detail}" if detail else problem)
        self.problem = problem


def _unopened_problem(data: bytes) -> str:
    """Why pdfium could not open ``data``, read from the bytes themselves.

    ``password-protected`` when they carry an ``/Encrypt`` entry; ``no-pages`` when
    every page tree node found declares ``/Count 0``, which pdfium refuses to open;
    otherwise ``damaged``. A page tree inside a compressed object stream is not
    found, so such a file with no pages reads as ``damaged``.
    """
    if _ENCRYPT_ENTRY.search(data):
        return "password-protected"
    nodes = []
    for found in _PAGE_TREE_NODE.finditer(data):
        start = data.rfind(b"<<", max(0, found.start() - _NODE_REACH), found.start())
        end = data.find(b">>", found.end(), found.end() + _NODE_REACH)
        if start >= 0 and end >= 0:
            nodes.append(data[start:end])
    if nodes and all(_NO_KIDS.search(node) for node in nodes):
        return "no-pages"
    return "damaged"


def _bytes_of(source: Source) -> bytes:
    if isinstance(source, bytes):
        return source
    with open(os.fspath(source), "rb") as handle:
        return handle.read()


@contextmanager
def opened_pdf(source: Source) -> Iterator[tuple[int, Any]]:
    """The PDF in ``source`` opened once, as ``(pages, document)``.

    The module's pdfium lock is held until the block ends, so the caller may read
    the document (its text layer, say) and nothing else in this module touches
    pdfium meanwhile. The document is closed on the way out. Raises
    :class:`PageCountError` as :func:`ocr_page_count` does for a PDF.
    """
    import pypdfium2 as pdfium

    opened = source if isinstance(source, bytes) else os.fspath(source)
    with _PDFIUM:
        try:
            pdf = pdfium.PdfDocument(opened)
        except pdfium.PdfiumError as error:
            problem = _unopened_problem(_bytes_of(source))
            raise PageCountError(problem, str(error)) from error
        try:
            pages = len(pdf)
            if pages < 1:
                raise PageCountError("no-pages")
            yield pages, pdf
        finally:
            pdf.close()


def _pdf_page_count(source: Source) -> int:
    with opened_pdf(source) as (pages, _):
        return pages


def ocr_page_count(source: Source, file_name: str) -> int | None:
    """The pages the OCR step reads in ``source``, a path or the file's bytes.

    ``file_name`` decides the type, by extension, as the OCR step decides it
    (``file_types.routed_file_type``). Returns ``None`` for a type the OCR step
    converts into pages (text, CSV, Excel, Word). Raises :class:`PageCountError`
    with ``unsupported-type`` for a type it does not route by name,
    ``password-protected`` for a PDF that will not open and carries an ``/Encrypt``
    entry, ``no-pages`` for a PDF with none, and ``damaged`` for any other PDF
    pypdfium2 cannot open. An image is not opened.
    """
    routed = routed_file_type(file_name)
    if routed is None:
        raise PageCountError("unsupported-type", file_name)
    if routed == "pdf":
        return _pdf_page_count(source)
    if routed in IMAGE_FILE_TYPES:
        return 1
    return None
