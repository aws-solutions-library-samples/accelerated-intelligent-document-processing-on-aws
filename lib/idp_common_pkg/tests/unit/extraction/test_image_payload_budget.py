# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""#2567: extraction holds one request's page images under Bedrock's total
request size, and a request too large in BYTES is reported as such.

Bedrock refuses a request whose payload is too large as "Input is too long for
requested model", the wording it uses for a context overflow, so the message
used to compare a token estimate against a window it had not exceeded. Three
things are pinned here: the load-time reduction (recorded per page in
``metadata.image_downscale``, applied to the pages ONE request attaches), the
mapping of the guard's refusal to ``ExtractionInputTooLarge`` naming bytes, and
the post-Bedrock wording when the token estimate fits the window.
"""

from __future__ import annotations

import asyncio
import io
import random
from unittest.mock import patch

import pytest
from PIL import Image

from idp_common import image
from idp_common.config.models import IDPConfig
from idp_common.extraction.service import (
    ExtractionImageRejected,
    ExtractionInputTooLarge,
    ExtractionService,
)
from idp_common.image import base64_encoded_size
from idp_common.models import Document, Page, Status
from idp_common.utils.bedrock_utils import RequestImagePayloadTooLarge

pytestmark = pytest.mark.unit


def _noise(seed: int) -> bytes:
    rng = random.Random(seed)
    w, h = 200, 260
    img = Image.frombytes(
        "RGB", (w, h), bytes(rng.getrandbits(8) for _ in range(w * h * 3))
    )
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _doc(count: int) -> Document:
    doc = Document(
        id="d",
        input_key="d.pdf",
        input_bucket="in",
        output_bucket="out",
        status=Status.EXTRACTING,
    )
    for i in range(1, count + 1):
        doc.pages[str(i)] = Page(
            page_id=str(i),
            image_uri=f"s3://in/d.pdf/pages/{i}/image.jpg",
            parsed_text_uri=f"s3://in/d.pdf/pages/{i}/parsed.txt",
        )
    return doc


def _svc(*, agentic: bool = False) -> ExtractionService:
    extraction: dict = {
        "mode": "advanced" if agentic else "simple",
        "agentic": {"enabled": agentic},
    }
    svc = ExtractionService(config=IDPConfig(**{"extraction": extraction}))
    svc._reset_context()
    return svc


PAGES = [_noise(i) for i in range(6)]
TOTAL = sum(base64_encoded_size(len(p)) for p in PAGES)


class TestLoadTimeReduction:
    def test_simple_mode_reduces_the_section_and_records_each_page(self, monkeypatch):
        budget = int(TOTAL * 0.8)
        monkeypatch.setattr(image, "BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES", budget)
        svc = _svc()
        with patch("idp_common.image.prepare_image", side_effect=list(PAGES)):
            out = svc._load_document_images(_doc(6), [str(i) for i in range(1, 7)])
        assert sum(base64_encoded_size(len(d)) for d in out) <= budget
        pending = svc._pending_image_fit_metadata
        assert pending is not None
        assert [e["page_id"] for e in pending] == [str(i) for i in range(1, 7)]
        assert all("budget for one Bedrock request" in e["reason"] for e in pending)

    def test_within_budget_nothing_changes(self):
        svc = _svc()
        with patch("idp_common.image.prepare_image", side_effect=list(PAGES)):
            out = svc._load_document_images(_doc(6), [str(i) for i in range(1, 7)])
        assert out == PAGES
        assert svc._pending_image_fit_metadata is None

    def test_advanced_mode_measures_only_what_one_request_attaches(self, monkeypatch):
        """Six pages over budget in total, but a request attaches two of them,
        and two fit: nothing is degraded."""
        budget = int(TOTAL * 0.5)
        monkeypatch.setattr(image, "BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES", budget)
        svc = _svc(agentic=True)
        monkeypatch.setattr(svc, "_agentic_images_per_request", lambda n, t: 2)
        with patch("idp_common.image.prepare_image", side_effect=list(PAGES)):
            out = svc._load_document_images(_doc(6), [str(i) for i in range(1, 7)])
        assert out == PAGES
        assert svc._pending_image_fit_metadata is None

    def test_an_unfittable_pool_is_logged_not_refused(self, monkeypatch, caplog):
        """The images may not be attached at all, so load time does not refuse;
        the client's guard refuses the request that would carry them."""
        monkeypatch.setattr(image, "BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES", 1000)
        svc = _svc()
        with (
            caplog.at_level("WARNING"),
            patch("idp_common.image.prepare_image", side_effect=list(PAGES)),
        ):
            out = svc._load_document_images(_doc(6), [str(i) for i in range(1, 7)])
        assert len(out) == 6
        assert any("will be refused" in r.message for r in caplog.records)


def _refusal() -> RequestImagePayloadTooLarge:
    return RequestImagePayloadTooLarge(
        "This request's images (and any documents) come to 47,100,000 bytes "
        "base64-encoded, over the 25,000,000-byte budget",
        encoded_bytes=47_100_000,
        max_encoded_bytes=25_000_000,
        images=49,
    )


class TestRefusalIsReportedAsBytes:
    def test_the_shard_wrapper_raises_input_too_large_naming_bytes(self):
        svc = _svc(agentic=True)

        async def shard(**kw):
            raise _refusal()

        with pytest.raises(ExtractionInputTooLarge) as ei:
            asyncio.run(svc._run_shard_or_explain_overflow(shard, section_id="s1"))
        assert not isinstance(ei.value, ExtractionImageRejected)
        msg = str(ei.value)
        assert "25,000,000-byte budget" in msg
        assert "tokens" not in msg and "window" not in msg
        assert "max_pages_per_shard" in msg
        assert isinstance(ei.value.__cause__, RequestImagePayloadTooLarge)

    def test_the_simple_mode_wording_points_at_sharding(self):
        svc = _svc()
        msg = svc._explain_image_payload(_refusal(), "s2", is_agentic=False)
        assert msg.startswith("Error processing section s2: ")
        assert "Advanced (agentic) extraction" in msg
        assert "estimated input tokens" not in msg


class TestBedrockRejectionWithinTheWindow:
    def _est(self, tokens: int, window: int, image_bytes: int) -> dict:
        return {
            "estimated_input_tokens": tokens,
            "max_input_tokens": window,
            "pages": 49,
            "images": 49,
            "max_image_dimension": 2000,
            "image_encoded_bytes": image_bytes,
        }

    def test_names_the_payload_when_the_estimate_fits_the_window(self):
        svc = _svc()
        svc._last_simple_input_estimate = self._est(283_141, 1_000_000, 47_100_000)
        msg = svc._explain_input_overflow(
            ValueError("Input is too long for requested model."), "s1", is_agentic=False
        )
        assert "47,100,000 bytes" in msg and "total size" in msg
        assert "larger window does not help" in msg
        assert "exceeds the model's input window" not in msg

    def test_a_small_image_request_within_the_window_keeps_the_window_wording(self):
        """Far under the size budget, the likelier cause of Bedrock's refusal is
        a token under-estimate, which a larger window does fix."""
        svc = _svc()
        svc._last_simple_input_estimate = self._est(190_000, 200_000, 120_000)
        msg = svc._explain_input_overflow(
            ValueError("Input is too long for requested model."), "s1", is_agentic=False
        )
        assert "total size" not in msg and "larger window does not help" not in msg
        assert "exceeds the model's input window" in msg

    def test_the_size_wording_starts_at_the_named_fraction(self):
        from idp_common.extraction.service import _PAYLOAD_BOUND_FRACTION

        at = int(
            image.BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES * _PAYLOAD_BOUND_FRACTION
        )
        for image_bytes, expected in ((at, True), (at - 1, False)):
            svc = _svc()
            svc._last_simple_input_estimate = self._est(190_000, 200_000, image_bytes)
            msg = svc._explain_input_overflow(
                ValueError("Input is too long"), "s1", is_agentic=False
            )
            assert ("total size" in msg) is expected

    def test_a_genuine_token_overflow_keeps_the_window_wording(self):
        svc = _svc()
        svc._last_simple_input_estimate = self._est(1_200_000, 1_000_000, 47_100_000)
        msg = svc._explain_input_overflow(
            ValueError("Input is too long for requested model."), "s1", is_agentic=False
        )
        assert "total size" not in msg
        assert "exceeds the model's input window" in msg

    def test_the_preflight_records_the_request_image_bytes(self, monkeypatch):
        from types import SimpleNamespace

        svc = _svc()
        monkeypatch.setattr(
            svc, "_get_sizing_plan", lambda: SimpleNamespace(max_input_tokens=10**6)
        )
        content = [{"text": "x"}] + [
            {"image": {"format": "jpeg", "source": {"bytes": p}}} for p in PAGES
        ]
        svc._simple_mode_input_preflight(
            content=content, system_prompt="s", model_id="m", section_id="1"
        )
        assert svc._last_simple_input_estimate["image_encoded_bytes"] == TOTAL


def test_a_simple_section_refused_for_bytes_fails_as_input_too_large():
    """End to end through ``process_document_section``: the refusal leaves
    ``bedrock.invoke_model`` and the section fails as ExtractionInputTooLarge
    naming the byte budget, never as an image (pixel) rejection."""
    from idp_common.models import Section

    document = _doc(1)
    document.sections.append(
        Section(section_id="1", classification="Invoice", page_ids=["1"])
    )
    svc = ExtractionService(
        region="us-west-2",
        config={
            "extraction": {
                "model": "us.anthropic.claude-sonnet-4-6",
                "task_prompt": "Extract from {DOCUMENT_TEXT} {DOCUMENT_IMAGE}",
            },
            "classes": [
                {
                    "type": "object",
                    "$id": "Invoice",
                    "x-aws-idp-document-type": "Invoice",
                    "properties": {"invoice_number": {"type": "string"}},
                }
            ],
        },
    )
    with (
        patch("idp_common.s3.get_text_content", return_value="INV-1"),
        patch("idp_common.image.prepare_image", return_value=PAGES[0]),
        patch("idp_common.s3.write_content"),
        patch("idp_common.metrics.put_metric"),
        patch("idp_common.bedrock.invoke_model", side_effect=_refusal()),
        pytest.raises(ExtractionInputTooLarge) as ei,
    ):
        svc.process_document_section(document, "1")
    assert type(ei.value) is ExtractionInputTooLarge
    assert "25,000,000-byte budget" in str(ei.value)
    assert "Advanced (agentic) extraction" in str(ei.value)
    assert any("25,000,000-byte budget" in e for e in document.errors)
