# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Writing, replacing, deleting, sweeping and filtering section vectors (#2176)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from idp_common import section_vectors as sv
from idp_common.config.models import IDPConfig, SectionVectorsConfig
from idp_common.models import Document, Page, Section

from .fake_s3vectors import FakeEmbedder, FakeS3Vectors

pytestmark = pytest.mark.unit

ARN = "arn:aws:s3vectors:us-east-1:111122223333:bucket/b/index/sections"
ON = SectionVectorsConfig(enabled=True)


def _doc(
    key="in/a.pdf",
    sections=(("1", "W2", ["1"]), ("2", "Payslip", ["2", "3"])),
    profile="lending",
):
    doc = Document(id=key, input_key=key)
    doc.config_version = profile
    for _, _, pages in sections:
        for p in pages:
            doc.pages[p] = Page(page_id=p, image_uri=f"s3://w/{p}.png")
    doc.sections = [
        Section(section_id=sid, classification=cls, page_ids=list(pages))
        for sid, cls, pages in sections
    ]
    return doc


class _Table:
    def __init__(self, expires=None):
        self.expires = expires

    def get_item(self, **kwargs):
        return {"Item": {"ExpiresAfter": self.expires}} if self.expires else {}


def _write(doc, client, embedder=None, cfg=ON, expires=None):
    return sv.write_document_sections(
        doc,
        cfg,
        arn=ARN,
        client=client,
        embedder=embedder or FakeEmbedder(),
        tracking_table=_Table(expires),
    )


class TestIdentity:
    def test_profiles_of_one_model_share_an_identity(self):
        ids = {
            sv.embedding_identity(m)
            for m in (
                "us.cohere.embed-v4:0",
                "eu.cohere.embed-v4:0",
                "global.cohere.embed-v4:0",
                "cohere.embed-v4:0",
            )
        }
        assert ids == {"cohere.embed-v4:0@1024"}

    def test_a_different_model_or_dimension_is_a_different_identity(self):
        assert sv.embedding_identity(
            "amazon.titan-embed-image-v1"
        ) != sv.embedding_identity("cohere.embed-v4:0")
        assert sv.embedding_identity(
            "cohere.embed-v4:0", 1536
        ) != sv.embedding_identity("cohere.embed-v4:0")

    def test_the_document_hash_has_a_fixed_length(self):
        assert len(sv.document_hash("x" * 1024)) == 32
        assert sv.document_hash("a.pdf") != sv.document_hash("a.pdf.bak")


class TestWrite:
    def test_one_vector_per_section_with_its_metadata(self):
        client = FakeS3Vectors()
        result = _write(_doc(), client, expires=1_900_000_000)
        assert result["written"] == 2 and result["deleted"] == 0
        h = sv.document_hash("in/a.pdf")
        meta = client.vectors[f"{h}#2"]["metadata"]
        assert meta == {
            "doc": h,
            "section_id": "2",
            "class": "Payslip",
            "config_version": "lending",
            "page_start": 2,
            "page_end": 3,
            "embedding": "cohere.embed-v4:0@1024",
            "expires_at": 1_900_000_000,
            "document_id": "in/a.pdf",
            "page_ids": ["2", "3"],
        }
        assert (
            result["metering"]["SectionVectors/bedrock/us.cohere.embed-v4:0"][
                "requests"
            ]
            == 2
        )

    def test_a_document_with_no_expiry_never_expires(self):
        client = FakeS3Vectors()
        _write(_doc(), client)
        assert {v["metadata"]["expires_at"] for v in client.vectors.values()} == {
            sv.NEVER_EXPIRES
        }

    def test_reprocessing_replaces_the_documents_vectors(self):
        client = FakeS3Vectors()
        _write(_doc(), client)
        other = _doc(key="in/b.pdf")
        _write(other, client)
        result = _write(_doc(sections=(("1", "Letter", ["1", "2", "3"]),)), client)
        h = sv.document_hash("in/a.pdf")
        mine = sorted(k for k in client.vectors if k.startswith(h))
        assert mine == [f"{h}#1"]
        assert client.vectors[f"{h}#1"]["metadata"]["class"] == "Letter"
        assert result["deleted"] == 1
        # The other document is untouched.
        assert (
            len(
                [
                    k
                    for k in client.vectors
                    if k.startswith(sv.document_hash("in/b.pdf"))
                ]
            )
            == 2
        )

    def test_disabled_profile_writes_nothing(self):
        client = FakeS3Vectors()
        result = _write(_doc(), client, cfg=SectionVectorsConfig())
        assert result["written"] == 0 and client.calls == []

    def test_a_stack_without_an_index_writes_nothing(self, monkeypatch, caplog):
        monkeypatch.delenv(sv.INDEX_ARN_ENV, raising=False)
        client = FakeS3Vectors()
        result = sv.write_document_sections(
            _doc(), ON, client=client, embedder=FakeEmbedder()
        )
        assert result["written"] == 0 and client.calls == []
        assert "SectionVectorSearch" in caplog.text

    def test_a_failed_embedding_leaves_the_previous_vectors(self):
        client = FakeS3Vectors()
        _write(_doc(), client)
        before = dict(client.vectors)
        with pytest.raises(RuntimeError):
            _write(
                _doc(sections=(("1", "Letter", ["1"]),)),
                client,
                embedder=FakeEmbedder(fail_after=0),
            )
        assert client.vectors == before

    def test_a_section_with_no_image_is_skipped(self):
        doc = _doc()
        for page in doc.pages.values():
            page.image_uri = None
        client = FakeS3Vectors()
        embedder = sv.SectionEmbedder(bedrock_client=MagicMock())
        result = sv.write_document_sections(
            doc, ON, arn=ARN, client=client, embedder=embedder, tracking_table=_Table()
        )
        assert result["written"] == 0
        embedder.bedrock.generate_embedding.assert_not_called()

    def test_no_image_anywhere_keeps_the_previous_vectors(self):
        client = FakeS3Vectors()
        _write(_doc(), client)
        before = dict(client.vectors)
        doc = _doc()
        for page in doc.pages.values():
            page.image_uri = None
        embedder = sv.SectionEmbedder(bedrock_client=MagicMock())
        result = sv.write_document_sections(
            doc, ON, arn=ARN, client=client, embedder=embedder, tracking_table=_Table()
        )
        assert result["deleted"] == 0 and client.vectors == before

    def test_the_embedding_budget_stops_the_store_and_keeps_the_previous_vectors(
        self, monkeypatch
    ):
        client = FakeS3Vectors()
        _write(_doc(), client)
        before = dict(client.vectors)
        monkeypatch.setattr(sv, "EMBED_BUDGET_SECONDS", -1)
        with pytest.raises(TimeoutError):
            _write(_doc(sections=(("1", "Letter", ["1"]),)), client)
        assert client.vectors == before

    def test_too_little_invocation_time_left_stores_nothing_and_keeps_vectors(self):
        client = FakeS3Vectors()
        _write(_doc(), client)
        before = dict(client.vectors)
        embedder = FakeEmbedder()
        with pytest.raises(TimeoutError):
            sv.write_document_sections(
                _doc(sections=(("1", "Letter", ["1"]),)),
                ON,
                arn=ARN,
                client=client,
                embedder=embedder,
                tracking_table=_Table(),
                remaining_seconds=sv.INVOCATION_MARGIN_SECONDS - 1,
            )
        assert client.vectors == before and embedder.calls == 0
        # With time to spare the store runs as usual.
        result = sv.write_document_sections(
            _doc(),
            ON,
            arn=ARN,
            client=client,
            embedder=FakeEmbedder(),
            tracking_table=_Table(),
            remaining_seconds=800,
        )
        assert result["written"] == 2

    def test_more_sections_than_one_batch(self):
        sections = tuple((str(i), "Form", [str(i)]) for i in range(1, 651))
        client = FakeS3Vectors()
        result = _write(_doc(sections=sections), client)
        assert result["written"] == 650
        assert client.calls.count("put") == 2
        # A rewrite with fewer sections deletes the rest, past the query page size.
        result = _write(_doc(sections=sections[:10]), client)
        assert result["deleted"] == 640
        assert len(client.vectors) == 10


class TestSectionEmbedder:
    def test_averages_the_first_max_pages_and_meters_each_call(self):
        bedrock = MagicMock()

        def embed(**kwargs):
            kwargs["usage"]["inputTokens"] = 990
            return [1.0] + [0.0] * 1023

        bedrock.generate_embedding.side_effect = embed
        e = sv.SectionEmbedder(region="us-east-1", bedrock_client=bedrock)
        doc = _doc(sections=(("1", "W2", ["3", "1", "2"]),))
        with (
            patch("idp_common.image.prepare_image", return_value=b"img"),
            patch("idp_common.image.resize_image", return_value=b"small") as resize,
        ):
            vec = e.embed_section(
                doc, ["3", "1", "2"], SectionVectorsConfig(enabled=True, max_pages=2)
            )
        assert vec is not None
        assert len(vec) == 1024 and abs(sum(x * x for x in vec) - 1) < 1e-9
        assert bedrock.generate_embedding.call_count == 2
        resize.assert_called_with(b"img", 512, 512)
        call = bedrock.generate_embedding.call_args.kwargs
        assert (
            call["input_type"] == "search_document"
            and call["model_id"] == "us.cohere.embed-v4:0"
        )
        assert e.metering == {
            "SectionVectors/bedrock/us.cohere.embed-v4:0": {
                "requests": 2,
                "inputTokens": 1980,
                "totalTokens": 1980,
            }
        }

    def test_a_first_page_without_an_image_does_not_drop_the_section(self):
        bedrock = MagicMock()
        bedrock.generate_embedding.return_value = [1.0] + [0.0] * 1023
        e = sv.SectionEmbedder(bedrock_client=bedrock)
        doc = _doc(sections=(("1", "W2", ["1", "2"]),))
        doc.pages["1"].image_uri = None
        with (
            patch("idp_common.image.prepare_image", return_value=b"img") as prep,
            patch("idp_common.image.resize_image", return_value=b"small"),
        ):
            vec = e.embed_section(doc, ["1", "2"], SectionVectorsConfig(enabled=True))
        assert vec is not None
        prep.assert_called_once_with("s3://w/2.png")

    def test_a_vector_of_another_dimension_is_refused(self):
        bedrock = MagicMock()
        bedrock.generate_embedding.return_value = [0.5] * 1536
        with pytest.raises(ValueError, match="1536"):
            sv.SectionEmbedder(bedrock_client=bedrock).embed(
                text="x", input_type="search_query"
            )

    def test_resolving_the_model_imports_nothing_heavy(self):
        """The agent processors' images have no Pillow, and the discovery package
        imports it, so resolving the model must not import that package."""
        import subprocess
        import sys

        code = (
            "import sys; from idp_common import section_vectors as sv; "
            "sv.model_id('us-east-1'); sv.SectionEmbedder(bedrock_client=object()); "
            "print(sorted(m for m in sys.modules if m.startswith('idp_common.discovery') or m == 'PIL'))"
        )
        out = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        )
        assert out.stdout.strip() == "[]"

    def test_the_pinned_model_comes_from_the_stack(self, monkeypatch):
        monkeypatch.setenv(sv.MODEL_ID_ENV, "global.cohere.embed-v4:0")
        assert (
            sv.SectionEmbedder(bedrock_client=MagicMock()).model_id
            == "global.cohere.embed-v4:0"
        )
        monkeypatch.delenv(sv.MODEL_ID_ENV)
        assert sv.model_id("eu-central-1").startswith("eu.")


class TestDelete:
    def test_deletes_every_vector_of_the_document_and_nothing_else(self):
        client = FakeS3Vectors()
        _write(
            _doc(sections=tuple((str(i), "Form", [str(i)]) for i in range(1, 251))),
            client,
        )
        _write(_doc(key="in/b.pdf"), client)
        assert sv.delete_document_vectors("in/a.pdf", arn=ARN, client=client) == 250
        assert sorted(client.vectors) == sorted(
            f"{sv.document_hash('in/b.pdf')}#{i}" for i in ("1", "2")
        )

    def test_no_index_is_a_no_op(self, monkeypatch):
        monkeypatch.delenv(sv.INDEX_ARN_ENV, raising=False)
        client = FakeS3Vectors()
        assert sv.delete_document_vectors("in/a.pdf", client=client) == 0
        assert client.calls == []

    def test_vectors_still_found_after_every_round_is_an_error(self):
        client = MagicMock()
        client.query_vectors.return_value = {"vectors": [{"key": "k"}]}
        with pytest.raises(RuntimeError, match="still being found"):
            sv.delete_document_vectors("in/a.pdf", arn=ARN, client=client)


class TestSweep:
    def test_deletes_only_expired_vectors(self):
        client = FakeS3Vectors()
        _write(_doc(), client, expires=1_000)
        _write(_doc(key="in/b.pdf"), client, expires=3_000)
        _write(_doc(key="in/c.pdf"), client)
        result = sv.sweep_expired(arn=ARN, client=client, now=2_000)
        assert result == {"scanned": 6, "deleted": 2, "complete": 1}
        assert not any(
            k.startswith(sv.document_hash("in/a.pdf")) for k in client.vectors
        )
        assert len(client.vectors) == 4

    def test_a_segment_sees_only_its_share(self):
        client = FakeS3Vectors()
        _write(_doc(), client, expires=1_000)
        parts = [
            sv.sweep_expired(
                arn=ARN, client=client, now=2_000, segment_index=i, segment_count=2
            )
            for i in range(2)
        ]
        assert sum(p["scanned"] for p in parts) == 2 and not client.vectors

    def test_stops_at_the_deadline(self):
        client = FakeS3Vectors()
        sections = tuple((str(i), "Form", [str(i)]) for i in range(1, 1501))
        _write(_doc(sections=sections), client, expires=1_000)
        result = sv.sweep_expired(arn=ARN, client=client, now=2_000, deadline=0)
        assert result["complete"] == 0 and result["scanned"] == 1000


class TestFilter:
    def test_always_this_models_unexpired_vectors(self):
        f = sv.build_filter(identity="cohere.embed-v4:0@1024", now=5)
        assert f == {
            "$and": [
                {"embedding": {"$eq": "cohere.embed-v4:0@1024"}},
                {"expires_at": {"$gt": 5}},
            ]
        }

    def test_a_vector_of_another_model_is_never_returned(self):
        client = FakeS3Vectors()
        _write(_doc(), client)
        for v in client.vectors.values():
            v["metadata"]["embedding"] = "amazon.titan-embed-image-v1@1024"
        hits = sv.query_sections(
            [1.0] + [0.0] * 1023,
            filter=sv.build_filter(identity="cohere.embed-v4:0@1024"),
            top_k=10,
            arn=ARN,
            client=client,
        )
        assert hits == []

    def test_class_and_profiles(self):
        f = sv.build_filter(
            identity="i", now=1, document_class="W2", profiles=["a", "b"]
        )
        assert {"class": {"$eq": "W2"}} in f["$and"]
        assert {"config_version": {"$in": ["a", "b"]}} in f["$and"]


class TestClassificationEntryPoint:
    def _config(self, enabled=True):
        return IDPConfig.model_validate(
            {"classification": {"section_vectors": {"enabled": enabled}}}
        )

    def test_a_failure_does_not_fail_the_document_and_the_spend_is_returned(
        self, monkeypatch
    ):
        monkeypatch.setenv(sv.INDEX_ARN_ENV, ARN)
        embedder = FakeEmbedder()
        client = FakeS3Vectors()
        client.fail_put = True
        put_metric = MagicMock()
        with (
            patch.object(sv, "SectionEmbedder", return_value=embedder),
            patch.object(sv, "_client", return_value=client),
            patch.object(sv, "tracked_expiry", return_value=sv.NEVER_EXPIRES),
            patch("idp_common.metrics.put_metric", put_metric),
        ):
            metering = sv.store_after_classification(_doc(), self._config())
        assert metering["SectionVectors/bedrock/us.cohere.embed-v4:0"]["requests"] == 2
        put_metric.assert_called_once_with(sv.WRITE_FAILURE_METRIC, 1)

    def test_off_by_default(self):
        with patch.object(sv, "SectionEmbedder") as embedder:
            assert sv.store_after_classification(_doc(), IDPConfig()) == {}
        embedder.assert_not_called()

    def test_the_config_parses_strings_and_bounds(self):
        cfg = IDPConfig.model_validate(
            {
                "classification": {
                    "section_vectors": {"enabled": "true", "max_pages": "3"}
                }
            }
        )
        assert cfg.classification.section_vectors.enabled is True
        assert cfg.classification.section_vectors.max_pages == 3
        with pytest.raises(Exception):
            SectionVectorsConfig(max_pages=21)
