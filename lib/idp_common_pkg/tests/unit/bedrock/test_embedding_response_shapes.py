# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``generate_embedding`` reads each embedding model's own response shape.

The fixtures are the response bodies Amazon Bedrock documents for each model
family under "Inference request parameters and response fields for foundation
models", which is where the botocore ``bedrock-runtime`` service model points for
the ``InvokeModel`` body (it types the body as an opaque blob):

- Amazon Titan Text Embeddings and Titan Multimodal Embeddings answer with one
  vector under ``embedding`` (singular).
- Cohere Embed v3 (English and multilingual alike), called without
  ``embedding_types``, answers with a list of vectors under ``embeddings``
  (plural) and ``response_type: embeddings_floats``.
- Cohere Embed v4, called with ``embedding_types: ["float"]``, answers with the
  vectors keyed by type, ``embeddings: {"float": [...]}``, and
  ``response_type: embeddings_by_type``. Cohere v3 answers the same way when it is
  given ``embedding_types``.

Cohere v3 used to be read from ``embedding``, which its response never has, so
``generate_embedding`` returned ``[]`` for every call: a section classified by
embeddings failed, a multi-document discovery run reported every document as
failed, and an evaluation ``SEMANTIC`` field fell back to string equality.
"""

from __future__ import annotations

import io
import json
from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest

from idp_common.bedrock.client import BedrockClient

VECTOR: List[float] = [0.125, -0.5, 0.75, 0.0625]
OTHER: List[float] = [9.0, 9.0, 9.0, 9.0]

TITAN_TEXT_V2 = {
    "embedding": VECTOR,
    "inputTextTokenCount": 2,
    "embeddingsByType": {"float": VECTOR},
}
TITAN_MULTIMODAL = {"embedding": VECTOR, "inputTextTokenCount": 2, "message": None}
COHERE_FLOATS = {
    "id": "a5f3c2e1-0000-0000-0000-000000000000",
    "response_type": "embeddings_floats",
    "texts": ["hello world"],
    # A second vector would never be returned for a one-text request; it is here
    # so that reading the wrong element is visible.
    "embeddings": [VECTOR, OTHER],
}
COHERE_BY_TYPE = {
    "id": "a5f3c2e1-0000-0000-0000-000000000001",
    "response_type": "embeddings_by_type",
    "texts": ["hello world"],
    "embeddings": {"float": [VECTOR, OTHER]},
}

CASES = [
    pytest.param("amazon.titan-embed-text-v1", TITAN_TEXT_V2, id="titan-text-v1"),
    pytest.param("amazon.titan-embed-text-v2:0", TITAN_TEXT_V2, id="titan-text-v2"),
    pytest.param("amazon.titan-embed-image-v1", TITAN_MULTIMODAL, id="titan-mm"),
    pytest.param("cohere.embed-english-v3", COHERE_FLOATS, id="cohere-v3-en"),
    pytest.param("cohere.embed-multilingual-v3", COHERE_FLOATS, id="cohere-v3-ml"),
    pytest.param("us.cohere.embed-english-v3", COHERE_FLOATS, id="cohere-v3-prof"),
    pytest.param("cohere.embed-english-v3", COHERE_BY_TYPE, id="cohere-v3-by-type"),
    pytest.param("us.cohere.embed-v4:0", COHERE_BY_TYPE, id="cohere-v4"),
    pytest.param("global.cohere.embed-v4:0", COHERE_BY_TYPE, id="cohere-v4-global"),
]


def _client(response_body: Dict[str, Any]) -> tuple[BedrockClient, MagicMock]:
    client = BedrockClient(region="us-east-1", metrics_enabled=False)
    runtime = MagicMock()

    def invoke_model(**_kwargs: Any) -> Dict[str, Any]:
        # A fresh stream per call, as botocore returns.
        return {
            "body": io.BytesIO(json.dumps(response_body).encode()),
            "ResponseMetadata": {
                "HTTPHeaders": {"x-amzn-bedrock-input-token-count": "2"}
            },
        }

    runtime.invoke_model.side_effect = invoke_model
    client._client = runtime
    return client, runtime


@pytest.mark.unit
@pytest.mark.parametrize(("model_id", "response_body"), CASES)
def test_text_embedding_is_read_from_the_documented_shape(
    model_id: str, response_body: Dict[str, Any]
) -> None:
    client, runtime = _client(response_body)
    usage: Dict[str, int] = {}
    assert (
        client.generate_embedding(text="hello world", model_id=model_id, usage=usage)
        == VECTOR
    )
    assert runtime.invoke_model.call_count == 1
    assert usage == {"inputTokens": 2}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("model_id", "response_body"),
    [c for c in CASES if "titan-embed-text" not in str(c.values[0])],
)
def test_image_embedding_is_read_from_the_documented_shape(
    model_id: str, response_body: Dict[str, Any]
) -> None:
    client, _ = _client(response_body)
    assert client.generate_embedding(image_bytes=b"png", model_id=model_id) == VECTOR


@pytest.mark.unit
@pytest.mark.parametrize(
    "response_body",
    [
        {"embeddings": []},
        {"embeddings": {"float": []}},
        {"embeddings": {"int8": [[1, 2]]}},
        {"embeddings": None},
        {},
    ],
    ids=["empty-list", "empty-float", "no-float-type", "null", "absent"],
)
def test_a_cohere_response_with_no_vector_is_empty(
    response_body: Dict[str, Any],
) -> None:
    """No vector is ``[]``, which every caller already treats as a failure."""
    client, _ = _client(response_body)
    assert client.generate_embedding(text="x", model_id="cohere.embed-v4:0") == []


@pytest.mark.unit
@pytest.mark.parametrize(
    ("model_id", "embedding_types"),
    [
        ("cohere.embed-english-v3", None),
        ("cohere.embed-multilingual-v3", None),
        ("us.cohere.embed-v4:0", ["float"]),
    ],
)
@pytest.mark.parametrize(
    "input_type", ["search_document", "search_query", "classification", "clustering"]
)
def test_only_cohere_v4_requests_embedding_types(
    model_id: str, embedding_types: Any, input_type: str
) -> None:
    """v4 requests ``embedding_types: ["float"]`` and v3 requests none.

    This pins the request only; the response shapes it leads to are read in the
    tests above.
    """
    body = json.loads(
        BedrockClient(
            region="us-east-1", metrics_enabled=False
        )._build_embedding_request_body(
            model_id=model_id, text="hello", input_type=input_type
        )
    )
    assert body["texts"] == ["hello"]
    assert body["input_type"] == input_type
    assert body.get("embedding_types") == embedding_types
