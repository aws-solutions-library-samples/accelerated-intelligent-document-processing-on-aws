# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
GENAIIDP-bedrock-embeddings-proxy: sample LambdaHook for embedding requests.

The GenAI IDP Accelerator sends this function a LambdaHook protocol version 2
``embed`` request when an embedding setting is ``LambdaHook``
(``classification.split_then_classify.section_classification.embeddings.model``,
``evaluation.semantic_method.model_id``,
``discovery.multi_document.embedding_model_id``):

    {
        "protocolVersion": 2,
        "operation": "embed",
        "modelId": "LambdaHook",
        "inputs": [{"text": "..."} | {"image": {"format": "png",
                     "source": {"s3Location": {"uri": "s3://..."}}}}],
        "inputType": "search_document",
        "context": "SectionClassification"
    }

It embeds each input with the Bedrock embeddings model in ``TARGET_MODEL_ID``
and answers

    {"protocolVersion": 2, "embeddings": [[...], ...], "usage": {"inputTokens": N}}

with one vector per input, in order. The ``protocolVersion: 2`` echo is
required: the accelerator refuses a reply without it.

Use it as a starting point for a gateway: replace ``embed_one`` with a call to
your own embedding endpoint. Every vector one feature compares must come from the
same model, so pick the model once.
"""

import base64
import json
import logging
import os

import boto3

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

bedrock_client = boto3.client("bedrock-runtime")
s3_client = boto3.client("s3")

# A multimodal model embeds both the section images and the SEMANTIC text values.
# The default is the US cross-Region profile; set TARGET_MODEL_ID to
# eu.cohere.embed-v4:0 (or global.cohere.embed-v4:0) outside the US.
TARGET_MODEL_ID = os.environ.get("TARGET_MODEL_ID") or "us.cohere.embed-v4:0"


def read_s3_uri(uri: str) -> bytes:
    """The bytes at an ``s3://bucket/key`` URI."""
    bucket, key = uri.replace("s3://", "", 1).split("/", 1)
    return s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()


def image_bytes(image: dict) -> bytes:
    """The bytes of a Converse image block sent by S3 reference."""
    source = image.get("source", {})
    if "s3Location" in source:
        return read_s3_uri(source["s3Location"]["uri"])
    raise ValueError("expected an image passed by S3 reference")


def embed_one(embed_input: dict, input_type: str):
    """One vector for one input, and the input tokens Bedrock reports."""
    text = embed_input.get("text")
    image = embed_input.get("image")
    model = TARGET_MODEL_ID.lower()

    # === CUSTOMIZATION POINT ===
    # Replace this request with a call to your own embedding endpoint.
    if "cohere" in model:
        if text and image is not None:
            # Cohere embeds a text or an image per request, never both; refuse
            # rather than drop one silently.
            raise ValueError("Cohere Embed takes a text or an image, not both")
        body = {"input_type": input_type or "search_document"}
        if "embed-v4" in model:
            body["embedding_types"] = ["float"]
            body["output_dimension"] = 1024
        if image is not None:
            data = base64.b64encode(image_bytes(image)).decode("utf-8")
            body["images"] = [f"data:image/{image.get('format', 'png')};base64,{data}"]
            if "embed-v4" not in model:
                body["input_type"] = "image"
        else:
            body["texts"] = [text or ""]
    else:
        # Amazon Titan Multimodal Embeddings / Titan Text Embeddings.
        if image is not None and "titan-embed-text" in model:
            raise ValueError(f"{TARGET_MODEL_ID} embeds text only, not images")
        body = {}
        if text:
            body["inputText"] = text
        if image is not None:
            body["inputImage"] = base64.b64encode(image_bytes(image)).decode("utf-8")

    response = bedrock_client.invoke_model(
        modelId=TARGET_MODEL_ID,
        contentType="application/json",
        accept="application/json",
        body=json.dumps(body),
    )
    payload = json.loads(response["body"].read())
    if "cohere" in model:
        vectors = payload.get("embeddings") or []
        if isinstance(vectors, dict):
            vectors = vectors.get("float") or []
        vector = vectors[0]
    else:
        vector = payload["embedding"]
    headers = response.get("ResponseMetadata", {}).get("HTTPHeaders", {})
    tokens = int(headers.get("x-amzn-bedrock-input-token-count", 0) or 0)
    return vector, tokens


def lambda_handler(event, context):
    if event.get("protocolVersion") != 2 or event.get("operation") != "embed":
        # This sample serves embedding requests only. A function that also serves
        # Converse requests branches here instead.
        raise ValueError(
            "GENAIIDP-bedrock-embeddings-proxy handles protocolVersion 2 'embed' "
            f"requests only; got protocolVersion={event.get('protocolVersion')!r}, "
            f"operation={event.get('operation')!r}"
        )
    inputs = event.get("inputs") or []
    logger.info(
        "Embed request: %d input(s), context=%s, model=%s",
        len(inputs),
        event.get("context"),
        TARGET_MODEL_ID,
    )
    embeddings = []
    input_tokens = 0
    for embed_input in inputs:
        vector, tokens = embed_one(embed_input, event.get("inputType"))
        embeddings.append(vector)
        input_tokens += tokens
    return {
        "protocolVersion": 2,
        "embeddings": embeddings,
        "usage": {"inputTokens": input_tokens},
    }
