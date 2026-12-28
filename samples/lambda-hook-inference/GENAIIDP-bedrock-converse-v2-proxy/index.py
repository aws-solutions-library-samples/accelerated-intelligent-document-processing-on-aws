# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
GENAIIDP-bedrock-converse-v2-proxy: sample LambdaHook for agentic requests.

Agentic extraction and agentic policy discovery with ``model: LambdaHook`` send
each turn of their Strands agent as a LambdaHook protocol version 2
``converse`` request: the whole conversation (``messages``, including the
assistant's ``toolUse`` blocks and the ``toolResult`` blocks answering them),
``system``, ``inferenceConfig`` and ``toolConfig`` (tool specs and
``toolChoice``), with images and documents passed by S3 reference.

This function forwards that request to Bedrock Converse unchanged, apart from
reading the S3 references back into bytes and naming the Bedrock model in
``TARGET_MODEL_ID``, and returns Bedrock's answer with ``protocolVersion: 2``
echoed and ``stopReason`` kept. Both are required: the accelerator refuses a
version 2 reply without them.

It answers protocol version 1 requests too (the single-message request every
other hookable step sends), so one function can serve a whole profile; only
version 2 replies carry the echo.
"""

import copy
import logging
import os

import boto3

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

bedrock_client = boto3.client("bedrock-runtime")
s3_client = boto3.client("s3")

TARGET_MODEL_ID = os.environ.get("TARGET_MODEL_ID", "us.anthropic.claude-sonnet-4-6")
#: Sent as inferenceConfig.maxTokens when the request names none. The accelerator
#: does not set one for a hook (it does not know the hook's model), and Bedrock's
#: default when it is omitted is small enough to truncate an extraction agent.
DEFAULT_MAX_TOKENS = int(os.environ.get("DEFAULT_MAX_TOKENS", "8192"))


def read_s3_uri(uri: str) -> bytes:
    bucket, key = uri.replace("s3://", "", 1).split("/", 1)
    return s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()


def inline_s3_references(content):
    """``content`` with image and document S3 references read back into bytes.

    Walks ``toolResult`` content as well, since a tool may return an image.
    """
    if not isinstance(content, list):
        return content
    result = []
    for block in content:
        if not isinstance(block, dict):
            result.append(block)
            continue
        if "toolResult" in block:
            tool_result = dict(block["toolResult"])
            tool_result["content"] = inline_s3_references(tool_result.get("content"))
            # Bedrock accepts a toolResult status for Claude models only.
            if "anthropic.claude" not in TARGET_MODEL_ID:
                tool_result.pop("status", None)
            result.append({"toolResult": tool_result})
            continue
        kind = (
            "image" if "image" in block else "document" if "document" in block else None
        )
        source = (block.get(kind) or {}).get("source", {}) if kind else {}
        if kind and "s3Location" in source:
            media = dict(block[kind])
            media["source"] = {"bytes": read_s3_uri(source["s3Location"]["uri"])}
            result.append({kind: media})
        else:
            result.append(block)
    return result


def lambda_handler(event, context):
    version = event.get("protocolVersion")
    operation = event.get("operation", "converse")
    if version not in (None, 2) or operation != "converse":
        raise ValueError(
            "GENAIIDP-bedrock-converse-v2-proxy handles 'converse' requests only; "
            f"got protocolVersion={version!r}, operation={operation!r}"
        )
    logger.info(
        "Converse request: protocolVersion=%s, context=%s, %d message(s), %d tool(s)",
        version or 1,
        event.get("context"),
        len(event.get("messages") or []),
        len((event.get("toolConfig") or {}).get("tools") or []),
    )

    messages = copy.deepcopy(event.get("messages") or [])
    for message in messages:
        message["content"] = inline_s3_references(message.get("content"))

    inference_config = dict(event.get("inferenceConfig") or {})
    inference_config.setdefault("maxTokens", DEFAULT_MAX_TOKENS)
    request = {
        "modelId": TARGET_MODEL_ID,
        "messages": messages,
        "inferenceConfig": inference_config,
    }
    if event.get("system"):
        request["system"] = event["system"]
    if event.get("toolConfig"):
        request["toolConfig"] = event["toolConfig"]
    if event.get("additionalModelRequestFields"):
        request["additionalModelRequestFields"] = event["additionalModelRequestFields"]

    # === CUSTOMIZATION POINT ===
    # Route to another model or gateway here; keep the reply's shape below.
    response = bedrock_client.converse(**request)
    usage = response.get("usage", {})
    reply = {
        "output": response.get("output", {}),
        "stopReason": response.get("stopReason"),
        "usage": {
            "inputTokens": usage.get("inputTokens", 0),
            "outputTokens": usage.get("outputTokens", 0),
            "totalTokens": usage.get("totalTokens", 0),
        },
    }
    if version == 2:
        reply["protocolVersion"] = 2
    logger.info(
        "Bedrock replied: stopReason=%s, input=%s, output=%s",
        reply["stopReason"],
        reply["usage"]["inputTokens"],
        reply["usage"]["outputTokens"],
    )
    return reply
