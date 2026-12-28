# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Deleting a document deletes its section vectors (#2176).

``delete_single_document`` is the delete path of the web UI, the CLI and the SDK, so
the vectors are deleted there. The step is reported only when it deleted something,
as attribute lookups are, and a failure is reported without holding back the rest.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from idp_common import section_vectors as sv
from idp_common.config.models import SectionVectorsConfig
from idp_common.delete_documents import delete_documents, delete_single_document
from idp_common.models import Document, Page, Section

from .section_vectors.fake_s3vectors import FakeEmbedder, FakeS3Vectors
from .test_delete_documents_coverage import _s3, _table

pytestmark = pytest.mark.unit

ARN = "arn:aws:s3vectors:us-east-1:111122223333:bucket/b/index/sections"
KEY = "lending/a.pdf"


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr("idp_common.delete_documents.time.sleep", lambda s: None)


def _stored(client, key, sections=3):
    doc = Document(id=key, input_key=key)
    doc.pages = {
        str(i): Page(page_id=str(i), image_uri="s3://w/p.png")
        for i in range(1, sections + 1)
    }
    doc.sections = [
        Section(section_id=str(i), classification="W2", page_ids=[str(i)])
        for i in range(1, sections + 1)
    ]
    sv.write_document_sections(
        doc,
        SectionVectorsConfig(enabled=True),
        arn=ARN,
        client=client,
        embedder=FakeEmbedder(),
        tracking_table=MagicMock(get_item=lambda **k: {}),
    )


def test_the_documents_vectors_are_deleted_with_it(monkeypatch):
    monkeypatch.setenv(sv.INDEX_ARN_ENV, ARN)
    client = FakeS3Vectors()
    _stored(client, KEY)
    _stored(client, "lending/other.pdf", sections=1)
    with patch.object(sv, "_client", return_value=client):
        result = delete_single_document(KEY, _table(), _s3(), "in", "out")
    assert result["deleted"]["section_vectors"] == 3
    assert list(client.vectors) == [f"{sv.document_hash('lending/other.pdf')}#1"]


def test_an_explicit_index_is_used_by_the_cli_and_sdk(monkeypatch):
    monkeypatch.delenv(sv.INDEX_ARN_ENV, raising=False)
    client = FakeS3Vectors()
    _stored(client, KEY)
    with patch.object(sv, "_client", return_value=client):
        result = delete_documents(
            [KEY], _table(), _s3(), "in", "out", section_vector_index_arn=ARN
        )
    assert result["results"][0]["deleted"]["section_vectors"] == 3
    assert not client.vectors


def test_no_index_touches_no_vector_store_and_reports_nothing(monkeypatch):
    monkeypatch.delenv(sv.INDEX_ARN_ENV, raising=False)
    with patch.object(sv, "_client") as make_client:
        result = delete_single_document(KEY, _table(), _s3(), "in", "out")
    make_client.assert_not_called()
    assert "section_vectors" not in result["deleted"]


def test_a_refusal_is_reported_and_holds_nothing_else_back(monkeypatch):
    monkeypatch.setenv(sv.INDEX_ARN_ENV, ARN)
    client = MagicMock()
    client.query_vectors.side_effect = RuntimeError("AccessDenied kms:Decrypt")
    table = _table()
    with patch.object(sv, "_client", return_value=client):
        result = delete_single_document(KEY, table, _s3(), "in", "out")
    assert result["success"] is False
    assert any("section vectors" in e and "kms:Decrypt" in e for e in result["errors"])
    # The later steps still ran.
    assert table.query.called


def test_a_dry_run_deletes_no_vectors(monkeypatch):
    monkeypatch.setenv(sv.INDEX_ARN_ENV, ARN)
    client = FakeS3Vectors()
    _stored(client, KEY)
    with patch.object(sv, "_client", return_value=client):
        delete_single_document(KEY, _table(), _s3(), "in", "out", dry_run=True)
    assert len(client.vectors) == 3
