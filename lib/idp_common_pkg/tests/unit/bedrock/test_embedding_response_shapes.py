# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``generate_embedding`` sends each embedding model the request it accepts and
reads the response shape it answers with.

The Cohere request and response shapes here were recorded live on 2026-12-10,
against Amazon Bedrock ``InvokeModel`` in us-west-2, for
``cohere.embed-english-v3``, ``cohere.embed-multilingual-v3`` and
``us.cohere.embed-v4:0``, with a one-word text and an 8x8 PNG. Each fixture keeps
the recorded top-level keys; only the vectors are shortened. The Titan fixtures
were not recorded live; they are the shapes Bedrock documents for those models.

- Cohere v3 (English and multilingual alike), called without
  ``embedding_types``, answers ``{"id", "texts", "embeddings": [[...]],
  "response_type": "embeddings_floats"}``. An image answer also carries
  ``images`` (width, height, format, bit_depth) and an empty ``texts``.
- Cohere v4, called with ``embedding_types: ["float"]``, answers
  ``"embeddings": {"float": [[...]]}`` and ``"response_type":
  "embeddings_by_type"``. Cohere v3 answers the same way when given
  ``embedding_types``.
- Cohere v3 refuses an image unless ``input_type`` is ``"image"`` and the image
  is a ``data:`` URI. Raw base64, or any other ``input_type``, is a
  ``ValidationException``, so every v3 image call used to fail.
- Cohere v3 and v4 both refuse a request carrying ``texts`` and ``images``
  together.
- Amazon Titan Text Embeddings and Titan Multimodal Embeddings answer with one
  vector under ``embedding`` (singular).
"""

from __future__ import annotations

import base64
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
COHERE_V3_TEXT = {
    "id": "3b56ccdd-11e0-4849-a971-311f98c2ec47",
    "texts": ["hello"],
    "embeddings": [VECTOR],
    "response_type": "embeddings_floats",
}
COHERE_V3_IMAGE = {
    "id": "a0313449-6c5b-4f0a-8457-55db7173fa2d",
    "texts": [],
    "images": [{"width": 8, "height": 8, "format": "image/png", "bit_depth": 24}],
    "embeddings": [VECTOR],
    "response_type": "embeddings_floats",
}
COHERE_BY_TYPE_TEXT = {
    "id": "9731197d-5e58-4b93-9383-52dc8fec6f9f",
    "texts": ["hello"],
    "embeddings": {"float": [VECTOR]},
    "response_type": "embeddings_by_type",
}
COHERE_BY_TYPE_IMAGE = {
    "id": "e416d6a2-9d60-48d2-bb69-b0a29f23ebac",
    "texts": [],
    "images": [{"width": 8, "height": 8, "format": "image/png", "bit_depth": 24}],
    "embeddings": {"float": [VECTOR]},
    "response_type": "embeddings_by_type",
}

V3_IDS = ["cohere.embed-english-v3", "cohere.embed-multilingual-v3"]
V4_IDS = ["us.cohere.embed-v4:0", "global.cohere.embed-v4:0"]

TEXT_CASES = [
    pytest.param("amazon.titan-embed-text-v1", TITAN_TEXT_V2, id="titan-text-v1"),
    pytest.param("amazon.titan-embed-text-v2:0", TITAN_TEXT_V2, id="titan-text-v2"),
    pytest.param("amazon.titan-embed-image-v1", TITAN_MULTIMODAL, id="titan-mm"),
    pytest.param("cohere.embed-english-v3", COHERE_V3_TEXT, id="cohere-v3-en"),
    pytest.param("cohere.embed-multilingual-v3", COHERE_V3_TEXT, id="cohere-v3-ml"),
    pytest.param("us.cohere.embed-english-v3", COHERE_V3_TEXT, id="cohere-v3-prof"),
    pytest.param(
        "cohere.embed-english-v3", COHERE_BY_TYPE_TEXT, id="cohere-v3-by-type"
    ),
    pytest.param("us.cohere.embed-v4:0", COHERE_BY_TYPE_TEXT, id="cohere-v4"),
    pytest.param(
        "global.cohere.embed-v4:0", COHERE_BY_TYPE_TEXT, id="cohere-v4-global"
    ),
]
IMAGE_CASES = [
    pytest.param("amazon.titan-embed-image-v1", TITAN_MULTIMODAL, id="titan-mm"),
    pytest.param("cohere.embed-english-v3", COHERE_V3_IMAGE, id="cohere-v3-en"),
    pytest.param("cohere.embed-multilingual-v3", COHERE_V3_IMAGE, id="cohere-v3-ml"),
    pytest.param("us.cohere.embed-v4:0", COHERE_BY_TYPE_IMAGE, id="cohere-v4"),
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
@pytest.mark.parametrize(("model_id", "response_body"), TEXT_CASES)
def test_text_embedding_is_read_from_the_recorded_shape(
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
@pytest.mark.parametrize(("model_id", "response_body"), IMAGE_CASES)
def test_image_embedding_is_read_from_the_recorded_shape(
    model_id: str, response_body: Dict[str, Any]
) -> None:
    client, _ = _client(response_body)
    assert client.generate_embedding(image_bytes=b"png", model_id=model_id) == VECTOR


@pytest.mark.unit
@pytest.mark.parametrize(
    "response_body",
    [
        {**COHERE_V3_TEXT, "embeddings": [VECTOR, OTHER]},
        {**COHERE_BY_TYPE_TEXT, "embeddings": {"float": [VECTOR, OTHER]}},
    ],
    ids=["floats", "by-type"],
)
def test_the_first_cohere_vector_is_the_one_read(
    response_body: Dict[str, Any],
) -> None:
    """One input is sent per request, so its vector is the first.

    Bedrock returns one vector for one input; the second here only makes reading
    the wrong element visible.
    """
    client, _ = _client(response_body)
    assert client.generate_embedding(text="hello", model_id=V3_IDS[0]) == VECTOR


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


PNG = b"\x89PNG\r\n\x1a\n tiny"
PNG_URI = "data:image/png;base64," + base64.b64encode(PNG).decode()


def _sent_body(model_id: str, **kwargs: Any) -> Dict[str, Any]:
    """The body ``generate_embedding`` hands to ``InvokeModel``."""
    client, runtime = _client(COHERE_V3_IMAGE)
    client.generate_embedding(model_id=model_id, **kwargs)
    assert runtime.invoke_model.call_count == 1
    return json.loads(runtime.invoke_model.call_args.kwargs["body"])


@pytest.mark.unit
@pytest.mark.parametrize("model_id", V3_IDS)
@pytest.mark.parametrize(
    "input_type",
    ["search_document", "search_query", "classification", "clustering", None],
)
def test_a_cohere_v3_image_is_sent_as_bedrock_accepts_it(
    model_id: str, input_type: Any
) -> None:
    """``input_type: "image"`` and a data URI, whatever the caller's input type.

    The section-classification labeler embeds images as ``search_document`` and
    ``search_query``, and discovery as ``search_document``; Bedrock refused every
    one of those for v3 with images, and refused raw base64 even as ``image``.
    """
    assert _sent_body(model_id, image_bytes=PNG, input_type=input_type) == {
        "input_type": "image",
        "images": [PNG_URI],
    }


@pytest.mark.unit
@pytest.mark.parametrize("model_id", V4_IDS)
@pytest.mark.parametrize("input_type", ["search_document", "search_query"])
def test_a_cohere_v4_image_keeps_the_callers_input_type(
    model_id: str, input_type: str
) -> None:
    assert _sent_body(model_id, image_bytes=PNG, input_type=input_type) == {
        "input_type": input_type,
        "embedding_types": ["float"],
        "output_dimension": 1024,
        "images": [PNG_URI],
    }


@pytest.mark.unit
@pytest.mark.parametrize("model_id", V3_IDS)
def test_a_cohere_v3_text_is_sent_unchanged(model_id: str) -> None:
    assert _sent_body(model_id, text="hello", input_type="search_query") == {
        "input_type": "search_query",
        "texts": ["hello"],
    }


@pytest.mark.unit
@pytest.mark.parametrize("model_id", V3_IDS + V4_IDS)
def test_a_cohere_text_and_image_together_is_never_sent(model_id: str) -> None:
    """Bedrock refuses ``texts`` beside ``images`` for v3 and v4; nothing is sent."""
    client, runtime = _client(COHERE_V3_IMAGE)
    with pytest.raises(ValueError, match="not both"):
        client.generate_embedding(text="hello", image_bytes=PNG, model_id=model_id)
    runtime.invoke_model.assert_not_called()


@pytest.mark.unit
def test_titan_multimodal_still_takes_text_and_image_together() -> None:
    """The refusal is Cohere's; Titan Multimodal embeds both in one request."""
    client, runtime = _client(TITAN_MULTIMODAL)
    assert (
        client.generate_embedding(
            text="hello", image_bytes=PNG, model_id="amazon.titan-embed-image-v1"
        )
        == VECTOR
    )
    body = json.loads(runtime.invoke_model.call_args.kwargs["body"])
    assert set(body) == {"inputText", "inputImage"}
