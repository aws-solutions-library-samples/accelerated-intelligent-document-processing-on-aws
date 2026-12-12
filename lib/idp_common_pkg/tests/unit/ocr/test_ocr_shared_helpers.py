# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The OCR step's helpers that other callers share: the metering key, the finished
pages a retry recovers, and the page count.

Each is checked against what ``OcrService`` itself does, run here over real PDFs
with a stubbed backend, so a helper cannot describe a different OCR step from the
one that runs.
"""

from __future__ import annotations

import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, Iterator, List
from unittest.mock import MagicMock, patch

import pypdfium2 as pdfium
import pytest
import yaml
from botocore.exceptions import ClientError

import idp_common.ocr.service as service_module
from idp_common.models import Document, Status
from idp_common.ocr.metering import (
    textract_api_name,
    textract_feature_combo,
    textract_metering_key,
)
from idp_common.ocr.page_count import (
    IMAGE_FILE_TYPES,
    PAGE_COUNT_PROBLEMS,
    PageCountError,
    ocr_page_count,
    opened_pdf,
)
from idp_common.ocr.recovery import REQUIRED_PAGE_FILES, completed_pages
from idp_common.ocr.service import OcrService

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[5]
PRICING = REPO_ROOT / "config_library/pricing.yaml"

FEATURE_KEYS = [
    (None, "OCR/textract/detect_document_text"),
    (False, "OCR/textract/detect_document_text"),
    ([], "OCR/textract/detect_document_text"),
    (["LAYOUT"], "OCR/textract/analyze_document-Layout"),
    (["SIGNATURES"], "OCR/textract/analyze_document-Signatures"),
    (["LAYOUT", "SIGNATURES"], "OCR/textract/analyze_document-Layout"),
    (["TABLES"], "OCR/textract/analyze_document-Tables"),
    (["TABLES", "LAYOUT", "SIGNATURES"], "OCR/textract/analyze_document-Tables"),
    (["FORMS"], "OCR/textract/analyze_document-Forms"),
    (["FORMS", "LAYOUT"], "OCR/textract/analyze_document-Forms"),
    (["TABLES", "FORMS"], "OCR/textract/analyze_document-Tables+Forms"),
    (
        ["TABLES", "FORMS", "LAYOUT", "SIGNATURES"],
        "OCR/textract/analyze_document-Tables+Forms",
    ),
]


def hand_pdf(objects: List[bytes], trailer: bytes = b"") -> bytes:
    """A PDF written object by object, for shapes pypdfium2 cannot save."""
    body = b"%PDF-1.4\n"
    offsets = []
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(body))
        body += b"%d 0 obj\n" % number + obj + b"\nendobj\n"
    xref = len(body)
    body += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    body += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    body += b"trailer\n<< /Size %d /Root 1 0 R " % (len(objects) + 1)
    return body + trailer + b" >>\nstartxref\n%d\n%%%%EOF\n" % xref


#: Encrypted with the standard handler and a user password, which pdfium refuses.
ENCRYPTED_PDF = hand_pdf(
    [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>",
        b"<< /Filter /Standard /V 1 /R 2 /O <"
        + b"11" * 32
        + b"> /U <"
        + b"22" * 32
        + b"> /P -4 >>",
    ],
    b"/Encrypt 4 0 R /ID [<" + b"33" * 16 + b"> <" + b"33" * 16 + b">]",
)
#: A page tree with no leaves.
NO_PAGES_PDF = hand_pdf(
    [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [] /Count 0 >>"]
)
DAMAGED_PDF = b"%PDF-1.4 truncated"


def _problem(source: Any, name: str = "a.pdf") -> Any:
    try:
        return ocr_page_count(source, name)
    except PageCountError as error:
        return error.problem


def make_pdf(pages: int) -> bytes:
    pdf = pdfium.PdfDocument.new()
    for _ in range(pages):
        pdf.new_page(612, 792)
    buf = io.BytesIO()
    pdf.save(buf)
    pdf.close()
    return buf.getvalue()


class Store:
    """An in-memory bucket behind the OCR writes, the reads and a paginated listing."""

    def __init__(self) -> None:
        self.objects: Dict[tuple, Any] = {}
        self.page_size = 1000

    def write_content(self, content, bucket, key, content_type=None, **_: Any) -> None:
        self.objects[(bucket, key)] = content

    def get_object(self, Bucket: str, Key: str) -> Dict[str, Any]:
        if (Bucket, Key) not in self.objects:
            raise ClientError(
                {"Error": {"Code": "NoSuchKey", "Message": "missing"}}, "GetObject"
            )
        content = self.objects[(Bucket, Key)]
        if not isinstance(content, (bytes, str)):
            content = json.dumps(content)
        if isinstance(content, str):
            content = content.encode("utf-8")
        body = MagicMock()
        body.read.return_value = content
        return {"Body": body}

    def get_paginator(self, name: str) -> "Store":
        assert name == "list_objects_v2"
        return self

    def paginate(self, Bucket: str, Prefix: str) -> Iterator[Dict[str, Any]]:
        keys = sorted(
            k for b, k in self.objects if b == Bucket and k.startswith(Prefix)
        )
        if not keys:
            yield {}
            return
        for start in range(0, len(keys), self.page_size):
            chunk = keys[start : start + self.page_size]
            yield {"Contents": [{"Key": key} for key in chunk]}


def throttle() -> ClientError:
    return ClientError(
        {"Error": {"Code": "ThrottlingException", "Message": "Rate exceeded"}},
        "AnalyzeDocument",
    )


def textract_service(store: Store, features: Any, fail_call: int = 0) -> OcrService:
    """``OcrService`` on Textract with ``features``, failing its ``fail_call``-th call."""
    with patch("boto3.client", side_effect=lambda name, **kw: MagicMock()):
        service = OcrService(
            backend="textract", enhanced_features=features, max_workers=1
        )
    service.s3_client = store
    calls = {"n": 0}

    def answer(**_: Any) -> Dict[str, Any]:
        calls["n"] += 1
        if calls["n"] == fail_call:
            raise throttle()
        return {"DocumentMetadata": {"Pages": 1}, "Blocks": []}

    service.textract_client.detect_document_text.side_effect = answer
    service.textract_client.analyze_document.side_effect = answer
    return service


def document() -> Document:
    return Document(
        id="doc.pdf",
        input_bucket="in",
        input_key="folder/doc.pdf",
        output_bucket="out",
        status=Status.OCR,
    )


@pytest.fixture
def store() -> Iterator[Store]:
    store = Store()
    with patch.object(service_module, "s3", store):
        yield store


# ----------------------------------------------------------------- metering key


@pytest.mark.parametrize(("features", "key"), FEATURE_KEYS)
def test_the_metering_key_for_each_feature_set(features, key):
    assert textract_metering_key(features) == key
    api, _, combo = key.partition("/textract/")[2].partition("-")
    assert textract_api_name(features) == api
    assert textract_feature_combo(features) == (f"-{combo}" if combo else "")


@pytest.mark.parametrize("features", [("TABLES", "FORMS"), "TABLES", "LAYOUT"])
def test_only_a_list_requests_features(features):
    """``OcrService`` reads ``enhanced_features`` as features only when it is a
    non-empty list, so a tuple or a string requests none here too."""
    assert textract_metering_key(features) == "OCR/textract/detect_document_text"


def test_the_context_is_the_prefix():
    assert textract_metering_key(["LAYOUT"], context="Guided") == (
        "Guided/textract/analyze_document-Layout"
    )


@pytest.mark.parametrize(("features", "key"), FEATURE_KEYS)
def test_every_key_the_function_names_has_a_shipped_price(features, key):
    shipped = {
        entry["name"]
        for entry in yaml.safe_load(PRICING.read_text(encoding="utf-8"))["pricing"]
    }
    assert key.removeprefix("OCR/") in shipped


@pytest.mark.parametrize(("features", "key"), FEATURE_KEYS)
def test_the_service_records_the_key_the_function_names(store, features, key):
    store.write_content(make_pdf(2), "in", "folder/doc.pdf")
    result = textract_service(store, features).process_document(document())
    assert result.status != Status.FAILED, result.errors
    assert result.metering == {key: {"pages": 2}}


@pytest.mark.parametrize(
    "features",
    [None, False, [], ["LAYOUT"], ["TABLES", "FORMS"], ("TABLES",), "TABLES", True],
)
def test_the_service_methods_still_answer_as_before(features):
    """The private methods other code may call read the same as the public ones,
    and a value that is not a list still means no features, as it always did."""
    with patch("boto3.client", side_effect=lambda name, **kw: MagicMock()):
        service = OcrService(backend="textract", enhanced_features=features)
    listed = features if isinstance(features, list) and features else None
    assert service._get_api_name() == textract_api_name(listed)
    assert service._feature_combo() == textract_feature_combo(listed)


# ------------------------------------------------------------------- recovery


def test_a_retry_recovers_what_the_first_attempt_finished(store):
    """The real recovery over what the real service wrote: page 3 is throttled on
    the first attempt, the retry recovers pages 1, 2 and 4 and processes only 3."""
    store.write_content(make_pdf(4), "in", "folder/doc.pdf")
    first = textract_service(store, ["LAYOUT"], fail_call=3).process_document(
        document()
    )
    assert first.status == Status.FAILED

    recovered = completed_pages("out", "folder/doc.pdf", s3_client=store)
    assert sorted(recovered) == ["1", "2", "4"]
    for page_id, page in recovered.items():
        prefix = f"s3://out/folder/doc.pdf/pages/{page_id}/"
        assert page.image_uri == f"{prefix}image.jpg"
        assert page.raw_text_uri == f"{prefix}rawText.json"
        assert page.parsed_text_uri == f"{prefix}result.json"
        assert page.text_confidence_uri == f"{prefix}textConfidence.json"
        assert page.ocr_page_data_uri == f"{prefix}pageData.json"

    retry_doc = document()
    retry_doc.pages = recovered
    service = textract_service(store, ["LAYOUT"])
    retry = service.process_document(retry_doc)
    assert retry.status != Status.FAILED, retry.errors
    assert service.textract_client.analyze_document.call_count == 1
    assert retry.metering == {"OCR/textract/analyze_document-Layout": {"pages": 4}}


def _page(store: Store, page_id: str, names: List[str]) -> None:
    for name in names:
        store.write_content("x", "out", f"doc.pdf/pages/{page_id}/{name}")


def test_a_page_needs_an_image_and_every_text_file():
    store = Store()
    full = ["image.jpg", *sorted(REQUIRED_PAGE_FILES)]
    _page(store, "1", full)
    _page(store, "2", ["image.png", *sorted(REQUIRED_PAGE_FILES), "pageData.json"])
    _page(store, "3", sorted(REQUIRED_PAGE_FILES))
    _page(store, "4", ["image.jpg", "rawText.json", "result.json"])
    _page(store, "5", ["image.jpg", "metering.json"])

    found = completed_pages("out", "doc.pdf", s3_client=store)

    assert sorted(found) == ["1", "2"]
    assert found["1"].ocr_page_data_uri is None
    assert found["2"].image_uri == "s3://out/doc.pdf/pages/2/image.png"
    assert found["2"].ocr_page_data_uri == "s3://out/doc.pdf/pages/2/pageData.json"


def test_every_listing_page_is_read():
    store = Store()
    store.page_size = 3
    for page_id in ("1", "2", "3"):
        _page(store, page_id, ["image.jpg", *sorted(REQUIRED_PAGE_FILES)])
    assert sorted(completed_pages("out", "doc.pdf", s3_client=store)) == [
        "1",
        "2",
        "3",
    ]


def test_keys_outside_a_page_directory_are_ignored():
    store = Store()
    store.write_content("x", "out", "doc.pdf/pages/loose.json")
    store.write_content("x", "out", "doc.pdf/sections/1/result.json")
    _page(store, "1", ["image.jpg", *sorted(REQUIRED_PAGE_FILES)])
    assert list(completed_pages("out", "doc.pdf", s3_client=store)) == ["1"]


def test_nothing_written_is_nothing_recovered():
    assert completed_pages("out", "doc.pdf", s3_client=Store()) == {}


def test_a_listing_error_is_logged_and_recovers_nothing(caplog):
    client = MagicMock()
    client.get_paginator.return_value.paginate.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "no"}}, "ListObjectsV2"
    )
    with caplog.at_level("WARNING"):
        assert completed_pages("out", "doc.pdf", s3_client=client) == {}
    assert "Failed to discover existing OCR pages" in caplog.text


def test_the_default_client_is_a_new_s3_client():
    with patch("boto3.client") as make_client:
        make_client.return_value = Store()
        assert completed_pages("out", "doc.pdf") == {}
    make_client.assert_called_once_with("s3")


# ------------------------------------------------------------------ page count


@pytest.mark.parametrize("pages", [1, 3, 40])
def test_a_pdf_has_the_pages_the_service_renders(store, pages, tmp_path):
    content = make_pdf(pages)
    path = tmp_path / "file.pdf"
    path.write_bytes(content)
    store.write_content(content, "in", "folder/doc.pdf")

    result = textract_service(store, None).process_document(document())

    assert ocr_page_count(content, "file.pdf") == pages
    assert ocr_page_count(path, "FILE.PDF") == pages
    assert ocr_page_count(str(path), "file.pdf") == pages
    assert result.num_pages == pages


@pytest.mark.parametrize("extension", sorted(IMAGE_FILE_TYPES))
def test_an_image_is_one_page_and_is_not_opened(extension):
    assert ocr_page_count(b"not an image at all", f"scan.{extension.upper()}") == 1


@pytest.mark.parametrize("name", ["a.txt", "a.csv", "a.xlsx", "a.xls", "a.docx"])
def test_a_converted_type_has_no_count_before_conversion(name):
    assert ocr_page_count(b"anything", name) is None


@pytest.mark.parametrize("name", ["a.heic", "noextension", "a.tar.gz"])
def test_an_unrouted_type_is_refused(name):
    with pytest.raises(PageCountError) as raised:
        ocr_page_count(b"%PDF-1.7", name)
    assert raised.value.problem == "unsupported-type"


@pytest.mark.parametrize(
    "content",
    [
        DAMAGED_PDF,
        b"",
        b"%PDF-1.4 /Type /Pages /Count 0",
        b"%PDF-1.4\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    ],
    ids=["truncated", "empty", "no-node", "pages-declared"],
)
def test_a_pdf_that_cannot_be_opened_is_damaged(content):
    with pytest.raises(PageCountError) as raised:
        ocr_page_count(content, "a.pdf")
    assert raised.value.problem == "damaged"


@pytest.mark.parametrize(
    "content", [NO_PAGES_PDF, make_pdf(0)], ids=["hand-written", "saved"]
)
def test_a_pdf_with_no_pages_has_no_pages(content):
    """pdfium refuses to open a PDF with no pages, so the page tree says why."""
    assert _problem(content) == "no-pages"


def test_an_opened_pdf_with_no_pages_has_no_pages():
    """Should pdfium ever open a PDF with no pages, it is still refused."""
    empty = MagicMock()
    empty.__len__.return_value = 0
    with patch("pypdfium2.PdfDocument", return_value=empty):
        with pytest.raises(PageCountError) as raised:
            ocr_page_count(b"%PDF-1.7", "a.pdf")
    assert raised.value.problem == "no-pages"
    empty.close.assert_called_once_with()


def test_an_encrypted_pdf_is_password_protected(tmp_path):
    path = tmp_path / "locked.pdf"
    path.write_bytes(ENCRYPTED_PDF)
    assert _problem(ENCRYPTED_PDF) == "password-protected"
    assert _problem(path) == "password-protected"


def test_pdfiums_last_error_does_not_leak_into_the_next_answer():
    """pdfium leaves the password error of one failed open in place, and a later
    failed open reports it again; in one process, in this order, each file still
    gets its own answer."""
    assert _problem(ENCRYPTED_PDF) == "password-protected"
    assert _problem(make_pdf(2)) == 2
    assert _problem(NO_PAGES_PDF) == "no-pages"
    assert _problem(make_pdf(0)) == "no-pages"
    assert _problem(DAMAGED_PDF) == "damaged"


def test_a_password_error_code_is_not_taken_as_encryption():
    def refuse(_source: Any) -> None:
        raise pdfium.PdfiumError("Failed to load document", err_code=4)

    with patch("pypdfium2.PdfDocument", side_effect=refuse):
        assert _problem(make_pdf(1)) == "damaged"


def test_counting_from_many_threads_gets_every_answer_right(tmp_path):
    """pdfium is not thread-safe: unlocked, most of these concurrent counts fail as
    ``damaged``. Each file is read from disk, as guided mode's upload inspector
    reads its downloads, and the module's lock makes every answer the serial one."""
    contents = [
        *((make_pdf(pages), pages) for pages in (30, 1, 7, 12, 3)),
        (ENCRYPTED_PDF, "password-protected"),
        (DAMAGED_PDF, "damaged"),
        (NO_PAGES_PDF, "no-pages"),
    ]
    files = []
    for number, (content, want) in enumerate(contents):
        path = tmp_path / f"{number}.pdf"
        path.write_bytes(content)
        files.append((path, want))
    jobs = [files[index % len(files)] for index in range(2000)]
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda job: _problem(job[0]), jobs))
    wrong = [(want, got) for (_, want), got in zip(jobs, answers) if got != want]
    assert wrong == []


def test_an_opened_pdf_is_read_once_and_closed(tmp_path):
    path = tmp_path / "a.pdf"
    path.write_bytes(make_pdf(3))
    with opened_pdf(path) as (pages, document):
        assert (pages, len(document)) == (3, 3)
    with pytest.raises(PageCountError) as raised:
        with opened_pdf(ENCRYPTED_PDF):
            pass
    assert raised.value.problem == "password-protected"


def test_a_problem_outside_the_closed_set_is_a_programming_error():
    with pytest.raises(ValueError):
        PageCountError("too-large")
    assert PAGE_COUNT_PROBLEMS == {
        "unsupported-type",
        "damaged",
        "password-protected",
        "no-pages",
    }
