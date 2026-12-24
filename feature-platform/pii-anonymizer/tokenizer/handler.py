# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The PII tokenizer hook: one Lambda serving three hook points.

The host's pipeline-hooks dispatcher invokes this function at ``preprocessing``
(configuration check), ``postOcr`` (tokenize) and ``postprocessing`` (write the
restored extraction results). The host's value-protection resolver invokes it
with an ``action`` (``reveal`` or ``tokenize``) for the review screen. Every failure raises: each of the three is
registered with ``onError: fail``, so the dispatcher fails the document rather than
letting un-tokenized content continue. The work itself is in
:mod:`pii_tokenize.service`.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict

import boto3
from botocore.config import Config
from pii_tokenize import review
from pii_tokenize.service import (
    Buckets,
    Clients,
    run_post_ocr,
    run_postprocessing,
    run_preprocessing,
)

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_s3 = boto3.client("s3")
# Signs the original page image URLs the reveal returns. S3 refuses a SigV2 URL for a
# KMS-encrypted object (InvalidArgument), and the default client can sign SigV2
# against the global endpoint, so pin SigV4 and the regional endpoint, as the host's
# own presign client does (get_file_contents_resolver).
_presign_s3 = boto3.client(
    "s3",
    region_name=os.environ.get("AWS_REGION"),
    config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
)
_dynamodb = boto3.resource("dynamodb")
_comprehend = boto3.client("comprehend")
_bedrock = boto3.client("bedrock-runtime")


def _clients() -> Clients:
    config_table = os.environ.get("CONFIGURATION_TABLE_NAME")
    return Clients(
        s3=_s3,
        vault_table=_dynamodb.Table(os.environ["VAULT_TABLE_NAME"]),
        comprehend=_comprehend,
        bedrock=_bedrock,
        config_table=_dynamodb.Table(config_table) if config_table else None,
    )


def _buckets() -> Buckets:
    return Buckets(
        working=os.environ["WORKING_BUCKET"],
        output=os.environ["OUTPUT_BUCKET"],
        restricted=os.environ["RESTRICTED_BUCKET"],
        retention_days=int(os.environ.get("RETENTION_DAYS", "30")),
    )


def _review_action(event: Dict[str, Any]) -> Dict[str, Any]:
    """An action the host's value-protection resolver invokes for the review screen."""
    clients = _clients()
    audit_table = _dynamodb.Table(os.environ["REVEAL_AUDIT_TABLE_NAME"])
    if event["action"] == "reveal":
        return review.reveal(
            event,
            s3=_presign_s3,
            vault_table=clients.vault_table,
            audit_table=audit_table,
            restricted_bucket=os.environ["RESTRICTED_BUCKET"],
        )
    if event["action"] == "tokenize":
        return review.protect_edits(
            event,
            vault_table=clients.vault_table,
            audit_table=audit_table,
            retention_days=int(os.environ.get("RETENTION_DAYS", "30")),
        )
    raise ValueError(f"the PII tokenizer has no action {event['action']!r}")


def lambda_handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    if "action" in event:
        return _review_action(event)
    point = event.get("hookPoint")
    function_arn = getattr(context, "invoked_function_arn", "") or ""
    if point == "preprocessing":
        return run_preprocessing(event, _clients(), function_arn)
    if point == "postOcr":
        return run_post_ocr(
            event,
            _clients(),
            _buckets(),
            remaining_ms=getattr(context, "get_remaining_time_in_millis", None),
        )
    if point == "postprocessing":
        return run_postprocessing(event, _clients(), _buckets())
    raise ValueError(f"the PII tokenizer does not run at hook point {point!r}")
