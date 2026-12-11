# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""listDocumentsByDateRange returns a document's page list and review history whole.

A long document's page list is stored as ``PagesCompressed`` and a long review
history is folded into ``HITLReviewHistoryCompressed`` (#2439 and the review
history fold), each as base64 of gzip of the list's JSON. This resolver has no
idp_common layer, so it expands both with its vendored ``stored_pages.py``, which
``index.py`` imports from its own directory. These tests load ``index.py`` the
way the Lambda runtime does and read records through its own batch read, so what
runs is the vendored copy, not the library.

The table is moto's. The compressed values are encoded here, from the stored
format the module documents, rather than with the module under test, so a codec
that stopped reading the format its writers produce fails here.
"""

import base64
import gzip
import importlib.util
import json
import logging
import os
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

TABLE = "IDP-TrackingTable"
HERE = Path(__file__).resolve().parent


def _load_index(monkeypatch):
    """``index.py`` with its sibling modules imported fresh from this directory."""
    for name in ("stored_pages", "page_tokens", "testrun_documents"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    spec = importlib.util.spec_from_file_location(
        "list_documents_range_index_stored", HERE / "index.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "list_documents_range_index_stored", module)
    spec.loader.exec_module(module)
    # The premise: the expansion the batch read calls is the vendored file here.
    vendored = sys.modules["stored_pages"]
    assert Path(vendored.__file__).resolve() == HERE / "stored_pages.py"
    return module


def _encoded(values):
    """A list as the writers store it: base64 of gzip of its JSON."""
    raw = gzip.compress(json.dumps(values).encode("utf-8"))
    return base64.b64encode(raw).decode("ascii")


def _pages(ids, reason="statement"):
    return [
        {"Id": i, "Class": "Bank Statement", "ClassReason": f"{reason} {i}"}
        for i in ids
    ]


def _review(n):
    return {
        "sectionId": str(n),
        "reviewedBy": "reviewer",
        "reviewedAt": f"2026-12-01T10:00:{n:02d}+00:00",
    }


@pytest.fixture
def read(monkeypatch):
    """Write tracking items, then read them back through the resolver's batch read."""
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(name, "testing")
    # The resolver's client takes its region from the environment.
    for name in ("AWS_DEFAULT_REGION", "AWS_REGION"):
        monkeypatch.setenv(name, "us-east-1")
    with mock_aws():
        table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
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
        index = _load_index(monkeypatch)

        def _read(**items):
            for key, attributes in items.items():
                table.put_item(
                    Item={"PK": f"doc#{key}", "SK": "none", "ObjectKey": key}
                    | attributes
                )
            return index._batch_get_documents(TABLE, list(items))

        yield _read


def _ids(document):
    return [int(page["Id"]) for page in document["Pages"]]


class TestThePageList:
    def test_a_compressed_list_is_returned_as_pages(self, read):
        documents = read(long=({"PagesCompressed": _encoded(_pages(range(1, 6)))}))
        document = documents["long"]
        assert "PagesCompressed" not in document
        assert _ids(document) == [1, 2, 3, 4, 5]
        assert [p["ClassReason"] for p in document["Pages"]] == [
            f"statement {i}" for i in range(1, 6)
        ]

    def test_an_inline_list_is_returned_as_it_was_stored(self, read):
        documents = read(short={"Pages": _pages([1, 2])})
        assert _ids(documents["short"]) == [1, 2]

    def test_the_inline_list_wins_when_an_item_carries_both(self, read):
        documents = read(
            both={
                "Pages": _pages([7, 8], reason="newer"),
                "PagesCompressed": _encoded(_pages([1, 2, 3], reason="older")),
            }
        )
        document = documents["both"]
        assert "PagesCompressed" not in document
        assert _ids(document) == [7, 8]
        assert document["Pages"][0]["ClassReason"] == "newer 7"

    @pytest.mark.parametrize(
        "corrupt",
        [
            pytest.param("not base64 at all!", id="undecodable"),
            pytest.param(_encoded({"Id": 1}), id="not-a-list"),
        ],
    )
    def test_an_unreadable_list_reads_as_no_pages(self, read, corrupt, caplog):
        with caplog.at_level(logging.ERROR):
            documents = read(
                broken={"PagesCompressed": corrupt, "ObjectStatus": "COMPLETED"},
                fine={"PagesCompressed": _encoded(_pages([1]))},
            )
        # The rest of the record, and the page's other documents, still read.
        assert documents["broken"]["Pages"] == []
        assert documents["broken"]["ObjectStatus"] == "COMPLETED"
        assert _ids(documents["fine"]) == [1]
        assert "Could not read the compressed page list of broken" in caplog.text


class TestTheReviewHistory:
    def test_folded_entries_come_before_the_inline_ones(self, read):
        documents = read(
            reviewed={
                "HITLReviewHistoryCompressed": _encoded([_review(n) for n in range(3)]),
                "HITLReviewHistory": [_review(n) for n in range(3, 5)],
            }
        )
        document = documents["reviewed"]
        assert "HITLReviewHistoryCompressed" not in document
        assert [e["sectionId"] for e in document["HITLReviewHistory"]] == [
            "0",
            "1",
            "2",
            "3",
            "4",
        ]

    def test_a_history_folded_whole_is_returned(self, read):
        documents = read(
            folded={
                "HITLReviewHistoryCompressed": _encoded([_review(n) for n in range(2)])
            }
        )
        history = documents["folded"]["HITLReviewHistory"]
        assert history == [_review(0), _review(1)]

    def test_an_inline_history_is_returned_as_it_was_stored(self, read):
        documents = read(inline={"HITLReviewHistory": [_review(9)]})
        assert documents["inline"]["HITLReviewHistory"] == [_review(9)]
        assert "HITLReviewHistoryCompressed" not in documents["inline"]

    def test_an_unreadable_fold_still_returns_the_inline_entries(self, read, caplog):
        with caplog.at_level(logging.ERROR):
            documents = read(
                corrupt={
                    "HITLReviewHistoryCompressed": _encoded("not a list"),
                    "HITLReviewHistory": [_review(4)],
                }
            )
        document = documents["corrupt"]
        assert "HITLReviewHistoryCompressed" not in document
        assert document["HITLReviewHistory"] == [_review(4)]
        assert "Could not read the compressed review history of corrupt" in caplog.text

    def test_both_lists_are_expanded_on_one_record(self, read):
        documents = read(
            both={
                "PagesCompressed": _encoded(_pages([1, 2])),
                "HITLReviewHistoryCompressed": _encoded([_review(1)]),
            }
        )
        document = documents["both"]
        assert _ids(document) == [1, 2]
        assert document["HITLReviewHistory"] == [_review(1)]
        assert not {"PagesCompressed", "HITLReviewHistoryCompressed"} & set(document)
