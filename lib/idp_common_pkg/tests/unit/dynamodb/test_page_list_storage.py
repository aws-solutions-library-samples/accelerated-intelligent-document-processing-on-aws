# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A long document's page list fits its tracking item, and every reader gets it.

The tracking item carries one ``Pages`` entry per page, and classification adds
each page's reason to it, so a document of a few hundred pages pushed the item
past DynamoDB's 409,600-byte ceiling and the whole-document write raised
(GitHub #2439). The list is now stored compressed when it does not fit inline.

These go through real DynamoDB (moto), the service's own writer and reader, and
each reader that loads the item itself: the dispatcher's ``getDocument``, the
version-history resolver, Chat with Document, section review and the error
analyzer's record tool. Sizes are measured with an implementation of DynamoDB's
published size rules written here, not with the one under test.
"""

import importlib.util
import random
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

from idp_common import stored_pages as stored_pages_module
from idp_common.dynamodb import service as service_module
from idp_common.dynamodb.client import DynamoDBClient
from idp_common.dynamodb.service import DocumentDynamoDBService
from idp_common.models import Document, Page, Section, Status, shorten_class_reasons
from idp_common.stored_pages import (
    PAGES_ATTRIBUTE,
    PAGES_COMPRESSED_ATTRIBUTE,
    expand_stored_pages,
)

pytestmark = pytest.mark.unit

TABLE = "tracking"
REGION = "us-east-1"
BUCKET = "s3://idp-stack-outputbucket-1a2b3c4d5e6f"
KEY = "loan-files/2026/full-loan-file-000123.pdf"
ITEM_LIMIT = 409_600

_WORDS = (
    "the page shows a table of account transactions with dates amounts and "
    "running balance header lists bank name statement period account number masked "
    "signature borrower loan application section income employment verification "
    "appraisal property address continues from previous page totals footer page "
    "number layout matches deed of trust notary acknowledgement closing disclosure "
    "fees escrow tax form w2 wages employer identification paystub gross net"
).split()


def _ddb_size(value):
    """DynamoDB's published size rules, independent of the code under test."""
    if value is None or isinstance(value, bool):
        return 1
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    if isinstance(value, (bytes, bytearray)):
        return len(value)
    if isinstance(value, (int, float, Decimal)):
        digits = str(abs(Decimal(str(value))).normalize()).replace(".", "")
        return (max(len(digits.lstrip("0")), 1) + 1) // 2 + 1
    if isinstance(value, dict):
        return (
            3
            + len(value)
            + sum(len(k.encode("utf-8")) + _ddb_size(v) for k, v in value.items())
        )
    if isinstance(value, (list, tuple, set)):
        return 3 + len(value) + sum(_ddb_size(v) for v in value)
    return len(bytes(value))


def _item_size(item):
    return sum(len(k.encode("utf-8")) + _ddb_size(v) for k, v in item.items())


def _reason(rng, length):
    words = []
    while len(" ".join(words)) < length:
        words.append(rng.choice(_WORDS))
    return " ".join(words)[:length]


def _document(pages, reason_bytes, key=KEY, seed=2439, sections=1):
    """A document as classification leaves it: every page located and classified."""
    rng = random.Random(seed)
    document = Document(
        id=key, input_key=key, status=Status.CLASSIFYING, num_pages=pages
    )
    for i in range(1, pages + 1):
        page = Page(
            page_id=str(i),
            image_uri=f"{BUCKET}/{key}/pages/{i}/image.jpg",
            raw_text_uri=f"{BUCKET}/{key}/pages/{i}/rawText.json",
            parsed_text_uri=f"{BUCKET}/{key}/pages/{i}/result.json",
            text_confidence_uri=f"{BUCKET}/{key}/pages/{i}/textConfidence.json",
            classification="Bank-Statement" if i % 3 else "Paystub",
            confidence=0.93,
        )
        if reason_bytes:
            page.classification_reason = _reason(rng, reason_bytes)
        page.classification_candidates = [
            {"class": "Bank-Statement", "probability": 0.93},
            {"class": "Paystub", "probability": 0.05},
        ]
        page.document_boundary = "start" if i == 1 else "continue"
        document.pages[str(i)] = page
    ids = [str(i) for i in range(1, pages + 1)]
    per = -(-pages // sections)
    document.sections = [
        Section(
            section_id=str(n + 1),
            classification="Bank-Statement",
            page_ids=ids[n * per : (n + 1) * per],
            extraction_result_uri=f"{BUCKET}/{key}/sections/{n + 1}/result.json",
        )
        for n in range(sections)
    ]
    return document


@pytest.fixture
def service(monkeypatch):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("AWS_REGION", REGION)
    with mock_aws():
        boto3.resource("dynamodb", region_name=REGION).create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield DocumentDynamoDBService(
            dynamodb_client=DynamoDBClient(table_name=TABLE, region=REGION)
        )


def _raw(key=KEY, sk="none"):
    table = boto3.resource("dynamodb", region_name=REGION).Table(TABLE)
    return table.get_item(Key={"PK": f"doc#{key}", "SK": sk})["Item"]


def _write(service, document):
    service.create_document(
        Document(
            id=document.id,
            input_key=document.input_key,
            queued_time="2026-12-09T10:00:00Z",
        )
    )
    service.update_document(document)


def _assert_pages_match(pages, document):
    """``pages`` (as read back) carries every page of ``document`` unchanged."""
    by_id = {str(int(p["Id"])): p for p in pages}
    assert sorted(by_id, key=int) == sorted(document.pages, key=int)
    for page_id, page in document.pages.items():
        stored = by_id[page_id]
        assert stored["Class"] == page.classification
        assert stored["ImageUri"] == page.image_uri
        assert stored["TextUri"] == page.parsed_text_uri
        assert stored["ClassReason"] == page.classification_reason
        assert stored["Boundary"] == page.document_boundary
        assert float(stored["ClassConfidence"]) == pytest.approx(page.confidence)
        assert [c["Class"] for c in stored["ClassCandidates"]] == [
            "Bank-Statement",
            "Paystub",
        ]


# 554 pages with 700-byte reasons: an inline list of about 0.7 MB, which the
# compressed form holds with every reason intact.
LONG = (554, 700)


class TestTheWriteFits:
    def test_a_long_document_is_written_and_its_item_is_under_the_limit(self, service):
        _write(service, _document(*LONG))

        item = _raw()
        assert PAGES_ATTRIBUTE not in item
        assert PAGES_COMPRESSED_ATTRIBUTE in item
        assert _item_size(item) < ITEM_LIMIT

    def test_the_premise_the_inline_list_is_over_the_ceiling(self, service):
        document = _document(*LONG)
        with patch.object(
            service_module, "pack_pages", lambda pages, **_: {"Pages": pages}
        ):
            _, _, values = service._document_to_update_expressions(document)
        assert _ddb_size(values[":Pages"]) > ITEM_LIMIT

    def test_the_service_reads_every_page_back(self, service):
        document = _document(*LONG)
        _write(service, document)
        read = service.get_document(KEY)
        assert read is not None
        assert sorted(read.pages, key=int) == sorted(document.pages, key=int)
        for page_id, page in document.pages.items():
            back = read.pages[page_id]
            assert back.classification == page.classification
            assert back.classification_reason == page.classification_reason
            assert back.image_uri == page.image_uri
            assert back.parsed_text_uri == page.parsed_text_uri
            assert back.text_confidence_uri == page.text_confidence_uri
            assert back.document_boundary == page.document_boundary

    def test_a_short_document_is_written_exactly_as_before(self, service):
        document = _document(5, 300)
        _write(service, document)
        item = _raw()
        assert PAGES_COMPRESSED_ATTRIBUTE not in item
        _assert_pages_match(item[PAGES_ATTRIBUTE], document)
        assert expand_stored_pages(item) is item


class TestNoPages:
    def test_a_document_without_pages_writes_no_page_attribute(self, service):
        document = Document(id=KEY, input_key=KEY, status=Status.QUEUED)
        expression, names, _ = service._document_to_update_expressions(document)
        assert "#Pages" not in names
        assert "#PagesCompressed" not in names
        assert "Pages" not in expression
        _write(service, document)
        assert PAGES_ATTRIBUTE not in _raw()


class TestCrossingTheThreshold:
    def test_growing_past_it_removes_the_inline_list(self, service):
        _write(service, _document(20, 300))
        assert PAGES_ATTRIBUTE in _raw()

        service.update_document(_document(*LONG))
        item = _raw()
        assert PAGES_ATTRIBUTE not in item
        assert PAGES_COMPRESSED_ATTRIBUTE in item

    def test_shrinking_below_it_removes_the_compressed_list(self, service):
        _write(service, _document(*LONG))
        assert PAGES_COMPRESSED_ATTRIBUTE in _raw()

        small = _document(4, 50)
        small.num_pages = 4
        service.update_document(small)
        item = _raw()
        assert PAGES_COMPRESSED_ATTRIBUTE not in item
        _assert_pages_match(item[PAGES_ATTRIBUTE], small)


class TestShortenedReasons:
    def test_only_the_reasons_are_shortened_and_each_says_so(self, service):
        document = _document(3000, 700)
        _write(service, document)
        item = _raw()
        assert _item_size(item) < ITEM_LIMIT
        cap = max(
            len(p["ClassReason"].encode("utf-8"))
            for p in stored_pages_module.stored_pages(item)
        )
        assert 0 < cap < 700

        read = service.get_document(KEY)
        assert read is not None
        assert len(read.pages) == 3000
        for page_id, page in document.pages.items():
            back = read.pages[page_id]
            assert back.classification == page.classification
            assert back.image_uri == page.image_uri
            assert back.document_boundary == page.document_boundary
            assert back.classification_reason
            assert len(back.classification_reason.encode("utf-8")) <= cap
            assert "elided" in back.classification_reason
            # Shortened from the middle: the start of the model's text is kept.
            assert back.classification_reason.startswith(
                page.classification_reason[:16]
            )

    def test_a_reason_already_shortened_is_stable_on_the_next_write(self, service):
        _write(service, _document(3000, 700))
        first = _raw()
        service.update_document(service.get_document(KEY))
        second = _raw()
        assert second[PAGES_COMPRESSED_ATTRIBUTE] == first[PAGES_COMPRESSED_ATTRIBUTE]


class TestTheRestOfTheItem:
    """The page list's budget is what the rest of the write leaves."""

    # One section per page: the Sections list grows with the page count too.
    MANY_SECTIONS = dict(pages=2000, reason_bytes=700, sections=2000)

    def test_the_premise_sections_and_a_fixed_budget_overflow(self, service):
        document = _document(**self.MANY_SECTIONS)
        _, _, values = service._document_to_update_expressions(document)
        assert _ddb_size(values[":Sections"]) > ITEM_LIMIT - 200_000

    def test_a_long_document_with_many_sections_is_written(self, service):
        _write(service, _document(**self.MANY_SECTIONS))
        assert _item_size(_raw()) < ITEM_LIMIT
        assert len(service.get_document(KEY).pages) == 2000

    def test_attributes_the_update_does_not_rewrite_are_left_room(self, service):
        # Measured on the update itself rather than through moto: moto adds a
        # replaced attribute's new size to the item before subtracting the old
        # one, so rewriting a large Sections list on a large item fails there
        # whatever this writer does. Against a literal, so that changing the
        # reserve is a test failure rather than a self-consistent pass.
        _, _, values = service._document_to_update_expressions(
            _document(**self.MANY_SECTIONS)
        )
        written = stored_pages_module.updated_attributes_size(values)
        assert written <= ITEM_LIMIT - 40_000

    def test_the_budget_is_given_every_other_value_and_the_reserve(self, service):
        calls = []
        real = service_module.page_list_budget

        def spy(other_bytes, *, reserve):
            calls.append((other_bytes, reserve))
            return real(other_bytes, reserve=reserve)

        document = _document(**self.MANY_SECTIONS)
        with patch.object(service_module, "page_list_budget", spy):
            _, _, values = service._document_to_update_expressions(document)
        others = {
            k: v for k, v in values.items() if k not in (":Pages", ":PagesCompressed")
        }
        assert calls == [(stored_pages_module.updated_attributes_size(others), 40_000)]

    @pytest.mark.parametrize(
        "other,reserve,budget",
        [(0, 40_000, 200_000), (300_000, 40_000, 69_600), (400_000, 40_000, 0)],
    )
    def test_the_budget_is_what_the_rest_leaves(self, other, reserve, budget):
        assert stored_pages_module.page_list_budget(other, reserve=reserve) == budget

    def test_a_run_with_many_sections_is_written(self, service):
        document = _document(**self.MANY_SECTIONS)
        _write(service, document)
        run_id = service.create_document_run(
            document, "20261209T100000Z-b", "s3://out/manifest.json"
        )
        assert _item_size(_raw(sk=f"run#{run_id}")) < ITEM_LIMIT
        assert len(service.get_document_run(KEY, run_id)[PAGES_ATTRIBUTE]) == 2000


class TestBothForms:
    """Only a writer from before the compressed form can leave both on an item,
    by rewriting Pages beside a PagesCompressed it does not know about, so the
    inline list is the newer one."""

    def test_the_inline_list_wins(self):
        newer = [{"Id": Decimal(1), "Class": "W2"}]
        older = [{"Id": Decimal(1), "Class": "Paystub"}]
        item = {
            "PK": "doc#x",
            PAGES_ATTRIBUTE: newer,
            PAGES_COMPRESSED_ATTRIBUTE: stored_pages_module.compress_pages(older),
        }
        assert stored_pages_module.stored_pages(item) == newer
        expanded = expand_stored_pages(item)
        assert expanded[PAGES_ATTRIBUTE] == newer
        assert PAGES_COMPRESSED_ATTRIBUTE not in expanded

    def test_the_service_reads_the_inline_list(self, service):
        _write(service, _document(*LONG))
        # What an earlier release's writer does: SET Pages, nothing removed.
        table = boto3.resource("dynamodb", region_name=REGION).Table(TABLE)
        table.update_item(
            Key={"PK": f"doc#{KEY}", "SK": "none"},
            UpdateExpression="SET Pages = :p",
            ExpressionAttributeValues={":p": [{"Id": 1, "Class": "W2"}]},
        )
        assert PAGES_COMPRESSED_ATTRIBUTE in _raw()
        read = service.get_document(KEY)
        assert list(read.pages) == ["1"]
        assert read.pages["1"].classification == "W2"


class TestVersionHistory:
    def test_a_long_documents_run_is_written_and_read_back(self, service):
        document = _document(*LONG)
        _write(service, document)
        run_id = service.create_document_run(
            document, "20261209T100000Z-a", "s3://out/manifest.json"
        )
        assert run_id

        raw = _raw(sk=f"run#{run_id}")
        assert PAGES_ATTRIBUTE not in raw
        assert _item_size(raw) < ITEM_LIMIT

        run = service.get_document_run(KEY, run_id)
        assert run is not None
        _assert_pages_match(run[PAGES_ATTRIBUTE], document)
        assert PAGES_COMPRESSED_ATTRIBUTE not in run
        listed = service.list_document_runs(KEY)
        assert len(listed) == 1
        _assert_pages_match(listed[0][PAGES_ATTRIBUTE], document)

    def test_the_versions_resolver_shapes_the_pages(self, service, monkeypatch):
        document = _document(*LONG)
        _write(service, document)
        run_id = service.create_document_run(
            document, "20261209T100000Z-a", "s3://out/manifest.json"
        )
        resolver = _load(
            "document_versions_resolver_2439",
            "nested/api-resolvers/src/lambda/document_versions_resolver/index.py",
            monkeypatch,
            OUTPUT_BUCKET="out",
            INPUT_BUCKET="in",
            TRACKING_TABLE=TABLE,
        )
        shaped = resolver._shape_version(service.get_document_run(KEY, run_id))
        assert len(shaped["Pages"]) == len(document.pages)
        assert {p["ClassReason"] for p in shaped["Pages"]} == {
            p.classification_reason for p in document.pages.values()
        }


def _repo_root():
    for parent in Path(__file__).resolve().parents:
        if (parent / "nested" / "api-resolvers").is_dir():
            return parent
    raise RuntimeError("could not locate the repository root")


def _load(name, relative, monkeypatch, **env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    path = _repo_root() / relative
    monkeypatch.syspath_prepend(str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


class TestDirectReaders:
    """Each reader that loads the tracking item itself gets every page."""

    @pytest.fixture
    def written(self, service):
        document = _document(*LONG)
        _write(service, document)
        assert PAGES_COMPRESSED_ATTRIBUTE in _raw()
        return document

    def test_get_document_api(self, written, monkeypatch):
        mod = _load(
            "ddb_direct_2439",
            "nested/api-resolvers/src/lambda/http_api_dispatcher/ddb_direct.py",
            monkeypatch,
            TRACKING_TABLE_NAME=TABLE,
            DISCOVERY_TABLE_NAME="discovery",
            AGENT_TABLE_NAME="agent",
            USERS_TABLE_NAME="users",
        )
        monkeypatch.delenv("TENANT_ISOLATION_MODE", raising=False)
        out = mod._get_document(
            {
                "arguments": {"ObjectKey": KEY},
                "identity": {"claims": {"cognito:groups": ["Admin"], "sub": "s"}},
            }
        )
        assert PAGES_COMPRESSED_ATTRIBUTE not in out
        _assert_pages_match(out["Pages"], written)

    @pytest.mark.parametrize(
        "relative",
        [
            "src/lambda/chat_with_document_processor/index.py",
            "src/lambda/chat_stream_processor/vendored/chat_with_document_processor.py",
        ],
    )
    def test_chat_with_document(self, written, monkeypatch, relative):
        mod = _load(
            "chat_with_document_2439", relative, monkeypatch, TRACKING_TABLE_NAME=TABLE
        )
        record = mod._get_document_record(KEY)
        _assert_pages_match(record["Pages"], written)
        assert mod._pages_with_text(record) == len(written.pages)

    def test_section_review_response(self, written, monkeypatch):
        mod = _load(
            "complete_section_review_2439",
            "src/lambda/complete_section_review/index.py",
            monkeypatch,
            TRACKING_TABLE_NAME=TABLE,
        )
        _assert_pages_match(mod.build_document_response(KEY)["Pages"], written)

    def test_error_analyzer_record(self, written, monkeypatch):
        from idp_common.agents.error_analyzer.tools import dynamodb_tool

        monkeypatch.setenv("TRACKING_TABLE_NAME", TABLE)
        with patch.object(dynamodb_tool, "authorize_document"):
            result = dynamodb_tool.fetch_document_record(object_key=KEY)
        document = result.get("document") or result.get("content", [{}])
        assert result["document_found"] is True, result
        assert PAGES_COMPRESSED_ATTRIBUTE not in document
        _assert_pages_match(document["Pages"], written)


class TestCodec:
    def test_pages_without_a_reason_survive_shortening(self):
        pages = [
            {"Id": 1, "ClassReason": "x" * 500},
            {"Id": 2, "Class": "W2"},
            {"Id": 3, "ClassReason": ""},
        ]
        capped = shorten_class_reasons(pages, 128)
        assert [p["Id"] for p in capped] == [1, 2, 3]
        assert capped[1] == {"Id": 2, "Class": "W2"}
        assert len(capped[0]["ClassReason"].encode("utf-8")) <= 128
        # At the last cap a stored reason becomes the elision marker; an empty
        # one must stay empty rather than claim "0 bytes elided".
        assert shorten_class_reasons(pages, 0)[2] == {"Id": 3, "ClassReason": ""}

    def test_shortening_leaves_the_callers_list_whole(self):
        # pack_pages shortens the same list once per cap, so a shortener that
        # edited its input would measure each smaller cap against a reason an
        # earlier cap had already cut, and the marker would understate it.
        pages = [{"Id": 1, "ClassReason": "x" * 500}]
        shorten_class_reasons(pages, 128)
        assert pages == [{"Id": 1, "ClassReason": "x" * 500}]

    def test_a_binary_value_is_measured_by_its_bytes(self):
        from boto3.dynamodb.types import Binary

        assert stored_pages_module.dynamodb_attribute_size(Binary(b"abcd")) == 4

    def test_a_list_that_cannot_fit_is_not_reported_as_shortened(self, caplog):
        pages = [{"Id": Decimal(i), "ClassReason": "x" * 50} for i in range(1, 50)]
        with caplog.at_level("WARNING", logger="idp_common.stored_pages"):
            stored = stored_pages_module.pack_pages(
                pages, shorten_reasons=shorten_class_reasons, budget=10
            )
        assert list(stored) == [PAGES_COMPRESSED_ATTRIBUTE]
        messages = [(r.levelname, r.getMessage()) for r in caplog.records]
        assert any(level == "ERROR" for level, _ in messages)
        assert not any("Shortened" in text for _, text in messages)

    def test_a_reason_not_stored_at_all_still_says_so(self):
        (page,) = shorten_class_reasons([{"Id": 1, "ClassReason": "x" * 500}], 0)
        assert "500 bytes" in page["ClassReason"]
        assert "elided" in page["ClassReason"]

    def test_the_same_list_always_encodes_the_same(self):
        pages = [{"Id": Decimal(1), "Class": "W2"}]
        # Two writes at different times: gzip records the time in its header
        # unless told not to.
        with patch("gzip.time.time", return_value=1_000_000_000.0):
            first = stored_pages_module.compress_pages(pages)
        with patch("gzip.time.time", return_value=1_700_000_000.0):
            second = stored_pages_module.compress_pages(pages)
        assert first == second

    def test_a_stored_value_that_is_not_a_list_is_refused(self):
        import base64
        import gzip

        encoded = base64.b64encode(gzip.compress(b'{"Id": 1}')).decode("ascii")
        with pytest.raises(ValueError, match="not a list"):
            stored_pages_module.decompress_pages(encoded)
        assert (
            stored_pages_module.stored_pages({PAGES_COMPRESSED_ATTRIBUTE: encoded})
            == []
        )

    def test_long_reasons_are_kept_whole_when_the_compressed_list_fits(self):
        # Reasons over the largest cap, on a list that is over budget inline but
        # fits compressed: nothing may be shortened.
        rng = random.Random(7)
        pages = [
            {"Id": Decimal(i), "Class": "W2", "ClassReason": _reason(rng, 3000)}
            for i in range(1, 81)
        ]
        assert _ddb_size(pages) > 200_000
        stored = stored_pages_module.pack_pages(
            pages, shorten_reasons=shorten_class_reasons
        )
        assert list(stored) == [PAGES_COMPRESSED_ATTRIBUTE]
        assert stored_pages_module.stored_pages(stored) == pages

    def test_a_corrupt_compressed_list_reads_as_no_pages(self):
        item = {"PK": "doc#x", PAGES_COMPRESSED_ATTRIBUTE: "not base64 gzip"}
        assert stored_pages_module.stored_pages(item) == []

    def test_numbers_come_back_as_decimal(self):
        encoded = stored_pages_module.compress_pages(
            [{"Id": Decimal(3), "ClassConfidence": Decimal("0.93")}]
        )
        (page,) = stored_pages_module.decompress_pages(encoded)
        assert page == {"Id": Decimal(3), "ClassConfidence": Decimal("0.93")}
        assert all(isinstance(v, Decimal) for v in page.values())

    @pytest.mark.parametrize(
        "value",
        [
            "",
            "ascii",
            "é漢字",
            0,
            7,
            Decimal("0.93"),
            Decimal("12345.6789"),
            True,
            None,
            [],
            {"a": "b", "n": Decimal(5)},
            [{"Id": Decimal(1), "Class": "W2"}, "x"],
        ],
    )
    def test_size_matches_the_published_rules(self, value):
        assert stored_pages_module.dynamodb_attribute_size(value) == _ddb_size(value)


def test_a_page_review_image_round_trips_and_is_omitted_when_unset(service):
    """The image a hook sets for reviewers is stored beside ImageUri, and read back."""
    document = Document(id=KEY, input_key=KEY, status=Status.OCR, num_pages=2)
    for i in (1, 2):
        document.pages[str(i)] = Page(
            page_id=str(i),
            image_uri=f"{BUCKET}/{KEY}/pages/{i}/image.jpg",
            parsed_text_uri=f"{BUCKET}/{KEY}/pages/{i}/result.json",
        )
    review = f"{BUCKET}/{KEY}/pages/1/review-image.jpg"
    document.pages["1"].review_image_uri = review
    _write(service, document)

    stored = {str(int(p["Id"])): p for p in expand_stored_pages(_raw())["Pages"]}
    assert stored["1"]["ReviewImageUri"] == review
    assert stored["1"]["ImageUri"].endswith("/pages/1/image.jpg")
    assert "ReviewImageUri" not in stored["2"]

    read = service.get_document(KEY)
    assert read.pages["1"].review_image_uri == review
    assert read.pages["1"].image_uri.endswith("/pages/1/image.jpg")
    assert read.pages["2"].review_image_uri is None

    as_dict = read.to_dict()
    assert as_dict["pages"]["1"]["review_image_uri"] == review
    assert "review_image_uri" not in as_dict["pages"]["2"]
    assert Document.from_dict(as_dict).pages["1"].review_image_uri == review
