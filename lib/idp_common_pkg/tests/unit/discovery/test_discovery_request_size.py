# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every request the discovery agent sends is held under the request size (#2601).

The discovery agent keeps its whole conversation (``NullConversationManager``),
and each ``get_document_image`` call, a repeated view of the same document
included, adds an image every later request re-sends. Nothing bounded the
request's total image bytes, so a long enough conversation would reach Bedrock
over its request size and be refused as "Input is too long".

These run the real ``Agent``, ``BedrockModel`` and ``DiscoveryAgent.analyze_cluster``
with only the boto3 client's ``converse_stream`` scripted, as the extraction
guard's tests do. The budget is patched per test and sized from the fixture's own
measured bytes, never from a hard-coded figure.
"""

from __future__ import annotations

import io
import json
import random
import sys
from typing import Any
from unittest.mock import MagicMock

import boto3
import numpy as np
import pytest
from PIL import Image

from idp_common import image
from idp_common.discovery.clustering_service import ClusteringService, ClusterResult
from idp_common.image import base64_encoded_size, request_image_encoded_bytes
from idp_common.utils.bedrock_utils import RequestImagePayloadTooLarge

pytestmark = pytest.mark.unit

for _name in [
    k for k in list(sys.modules) if k == "strands" or k.startswith("strands.")
]:
    if isinstance(sys.modules[_name], MagicMock):
        del sys.modules[_name]

strands = pytest.importorskip(
    "strands", reason="strands-agents not installed (a stub does not count)"
)

from idp_common.discovery.discovery_agent import (  # noqa: E402
    DiscoveryAgent,
    DocumentVisualTool,
)


def _noise(seed: int, size: tuple[int, int] = (240, 300)) -> bytes:
    """A document image JPEG cannot compress much, so every rung moves it."""
    rng = random.Random(seed)
    w, h = size
    img = Image.frombytes(
        "RGB", size, bytes(rng.getrandbits(8) for _ in range(w * h * 3))
    )
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture(scope="module")
def images() -> dict[int, bytes]:
    return {0: _noise(0), 1: _noise(1)}


@pytest.fixture
def cluster_result() -> ClusterResult:
    from scipy.spatial import KDTree

    embeddings = np.array([[1.0, 0.0], [1.1, 0.1]])
    return ClusterResult(
        cluster_labels=np.array([0, 0]),
        num_clusters=1,
        cluster_sizes={0: 2},
        centroids={0: embeddings.mean(axis=0)},
        embeddings=embeddings,
        kdtree=KDTree(embeddings),
    )


def _view_bytes(images: dict[int, bytes], doc_id: int) -> int:
    """Encoded bytes of the image the tool returns for one view of ``doc_id``."""
    block = DocumentVisualTool(images).get_document_image(doc_id)
    return base64_encoded_size(len(block["content"][0]["image"]["source"]["bytes"]))


_USAGE = {
    "inputTokens": 1000,
    "outputTokens": 50,
    "totalTokens": 1050,
    "cacheReadInputTokens": 0,
    "cacheWriteInputTokens": 0,
}


def _tool_call(n: int, name: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"messageStart": {"role": "assistant"}},
        {
            "contentBlockStart": {
                "start": {"toolUse": {"toolUseId": f"t{n}", "name": name}}
            }
        },
        {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(payload)}}}},
        {"contentBlockStop": {}},
        {"messageStop": {"stopReason": "tool_use"}},
        {"metadata": {"usage": dict(_USAGE), "metrics": {"latencyMs": 1}}},
    ]


def _text() -> list[dict[str, Any]]:
    return [
        {"messageStart": {"role": "assistant"}},
        {"contentBlockDelta": {"delta": {"text": "Done."}}},
        {"contentBlockStop": {}},
        {"messageStop": {"stopReason": "end_turn"}},
        {"metadata": {"usage": dict(_USAGE), "metrics": {"latencyMs": 1}}},
    ]


class _ViewingScript:
    """The agent views ``doc_ids`` in order, then writes its schema, then stops.

    Records, per model call, the request's image count and encoded bytes as the
    client received them, which is after every guard has run.
    """

    def __init__(self, doc_ids: list[int]):
        self.doc_ids = doc_ids
        self.calls = 0
        self.seen: list[tuple[int, int]] = []

    def __call__(self, **request: Any) -> dict[str, Any]:
        self.calls += 1
        messages = request["messages"]
        self.seen.append(
            (
                image.count_request_image_blocks(messages),
                request_image_encoded_bytes(messages),
            )
        )
        n = self.calls
        if n <= len(self.doc_ids):
            doc_id = self.doc_ids[n - 1]
            return {
                "stream": iter(_tool_call(n, "get_document_image", {"doc_id": doc_id}))
            }
        if n == len(self.doc_ids) + 1:
            schema = {"type": "object", "properties": {"total": {"type": "number"}}}
            return {
                "stream": iter(
                    _tool_call(
                        n,
                        "ClusterSchemaOutput",
                        {"classification": "Invoice", "json_schema": schema},
                    )
                )
            }
        return {"stream": iter(_text())}


def _analyze(monkeypatch, script, images, cluster_result, max_sample_size=5):
    real_client = boto3.session.Session.client

    def _client(self, *args: Any, **kwargs: Any):
        client = real_client(self, *args, **kwargs)
        client.converse_stream = script
        return client

    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv(
        "AWS_SECRET_ACCESS_KEY", "wJalrXUtnFEMIK7MDENGbPxRfiCYEXAMPLEKEY"
    )
    for name in (
        "AWS_SESSION_TOKEN",
        "AWS_PROFILE",
        "BEDROCK_ASSUME_ROLE_ARN",
        "GUARDRAIL_ID_AND_VERSION",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(boto3.session.Session, "client", _client)
    agent = DiscoveryAgent(
        analysis_model_id="us.anthropic.claude-sonnet-4-6",
        bedrock_client=MagicMock(),
        max_sample_size=max_sample_size,
        region="us-west-2",
    )
    service = ClusteringService(min_cluster_size=2, num_sample_documents=2)
    return agent.analyze_cluster(0, cluster_result, images, service)


def test_a_conversation_that_outgrows_the_budget_is_fitted_each_turn(
    images, cluster_result, monkeypatch
):
    """Viewing document 0 three times and document 1 once puts four images in the
    conversation; the budget holds about two and a half of them. Every request the
    client receives is within budget, still carries every image the agent was
    shown, and the cluster gets its schema."""
    view = _view_bytes(images, 0)
    budget = int(view * 2.5)
    monkeypatch.setattr(image, "BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES", budget)
    script = _ViewingScript([0, 1, 0, 0])

    discovered = _analyze(monkeypatch, script, images, cluster_result)

    assert discovered.error is None, discovered.error
    assert discovered.classification == "Invoice"
    counts = [count for count, _ in script.seen]
    assert counts[:5] == [0, 1, 2, 3, 4]  # nothing dropped from the conversation
    assert all(size <= budget for _, size in script.seen), script.seen
    # The case under test was reached: unfitted, the later requests are over.
    assert counts[4] * view > budget


def test_a_conversation_no_rung_can_fit_is_reported_as_a_size_failure(
    images, cluster_result, monkeypatch
):
    """The over-budget request is never sent, and the cluster's recorded error
    names the byte budget and discovery's own remedy, not the extraction stage's
    image settings and not a context-window overflow."""
    budget = _view_bytes(images, 0) // 20
    monkeypatch.setattr(image, "BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES", budget)
    script = _ViewingScript([0, 1])

    discovered = _analyze(
        monkeypatch, script, images, cluster_result, max_sample_size=7
    )

    assert script.calls == 1  # the request carrying the first image was refused
    assert discovered.classification == "Error_Cluster_0"
    assert discovered.sample_doc_ids == []
    error = discovered.error
    assert error is not None
    assert f"{budget:,}-byte budget" in error
    assert "max_sample_size" in error and "(it is 7)" in error
    assert "The 1 image in the discovery agent's request" in error
    assert "target_width" not in error  # the extraction remedy does not apply
    assert "context window does not help" in error
    assert discovered.json_schema == {"error": error}


def test_other_failures_keep_their_own_text():
    agent = DiscoveryAgent(analysis_model_id="m", bedrock_client=MagicMock())
    assert agent._failure_message(RuntimeError("boom")) == "boom"


def test_a_wrapped_refusal_is_found_on_the_cause_chain():
    """Strands raises a model-call failure after a tool call as
    ``EventLoopException`` from the refusal; the message is built from the
    refusal's own figures either way."""
    refusal = RequestImagePayloadTooLarge(
        "over", encoded_bytes=3_000, max_encoded_bytes=1_000, images=2
    )
    wrapped = RuntimeError("event loop")
    wrapped.__cause__ = refusal
    agent = DiscoveryAgent(analysis_model_id="m", bedrock_client=MagicMock())
    message = agent._failure_message(wrapped)
    assert "The 2 images" in message
    assert "3,000 bytes" in message and "1,000-byte budget" in message
    assert message == agent._failure_message(refusal)


def test_every_view_of_a_document_returns_the_same_compressed_bytes(images):
    """A repeated view adds another block but not another bytes object, so the
    re-encode ladder, which encodes each distinct object once per rung, does the
    work once per document rather than once per view."""
    tool = DocumentVisualTool(images, max_views=1)
    first = tool.get_document_image(0)["content"][0]["image"]["source"]["bytes"]
    again = tool.get_document_image(0)["content"][0]["image"]["source"]["bytes"]
    assert again is first
    # A failed compression is not cached: the next view tries again.
    broken = DocumentVisualTool({0: b"not an image"})
    assert broken.get_document_image(0)["status"] == "error"
    assert 0 not in broken._compressed
