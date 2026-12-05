# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Document signal function: resolves the task tokens of ``run_profile`` steps.

Two events reach it:

* **An Object Created event of the OutputBucket**, from the rule on
  ``workflows/*/runs/*/manifest.json`` (a submitted document's execution succeeded)
  and ``workflows/*/review/status.json`` (its review status changed);
* **the sweep**, every 15 minutes, which resolves documents that end with no such
  object (failed, refused at ingest) and fails those past their deadline.

``idp_common.workflows.documents.DocumentSignal`` does the work. Nothing here logs a
task token, an object key, an identifier value or a fact.
"""

from __future__ import annotations

import logging
import os
from typing import Any

import boto3

from idp_common.dynamodb.service import DocumentDynamoDBService
from idp_common.utils.transient_errors import raise_if_transient
from idp_common.workflows.cases import CaseStore
from idp_common.workflows.documents import DocumentSignal, TaskTokens, s3_json_reader

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_tracking = DocumentDynamoDBService(table_name=os.environ["TRACKING_TABLE"])
_SIGNAL = DocumentSignal(
    cases=CaseStore(boto3.resource("dynamodb").Table(os.environ["CASES_TABLE"])),
    tokens=TaskTokens(boto3.client("stepfunctions")),
    tracking=lambda key: _tracking.get_document(key, consistent_read=True),
    read_json=s3_json_reader(boto3.client("s3")),
    output_bucket=os.environ["OUTPUT_BUCKET"],
)


def handler(event: dict[str, Any], context: Any = None) -> Any:
    try:
        if event.get("source") == "aws.s3":
            detail = event.get("detail") or {}
            outcome = _SIGNAL.on_object(
                str((detail.get("bucket") or {}).get("name") or ""),
                str((detail.get("object") or {}).get("key") or ""),
            )
            logger.info("workflow document signal: %s", outcome)
            return {"outcome": outcome}
        if event.get("sweep") is True:
            counts = _SIGNAL.sweep()
            logger.info("workflow document sweep: %s", counts)
            return {"swept": counts}
    except Exception as error:
        logger.error("workflow document signal failed", exc_info=True)
        raise_if_transient(error, where="workflow document signal")
        raise
    logger.warning("workflow document signal: ignored an event of another kind")
    return {"outcome": "ignored"}
