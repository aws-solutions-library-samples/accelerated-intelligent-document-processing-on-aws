# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Document signal function: resolves the task tokens of ``run_profile``,
``wait_document`` and ``human_task`` steps.

Two events reach it:

* **An Object Created event of the OutputBucket**, from the rule on
  ``*/runs/*/manifest.json`` (a document's execution succeeded),
  ``*/review/status.json`` (its review status changed) and
  ``cases/*/review/result-*.json`` (a human_task step's review item ended). Under
  ``workflows/`` it is a document a run_profile step submitted, and under ``cases/``
  the result that resumes a human_task step; anywhere else it is a document that may
  be the one a ``wait_document`` step waits for (``idp_common.workflows.correlation``);
* **the sweep**, every 15 minutes, which resolves documents that end with no such
  object (failed, refused at ingest), fails those past their deadline, and fails or
  removes expired and stale waiters.

``idp_common.workflows.documents.DocumentSignal`` does the work. Workflow metrics
(``DocumentWaitSeconds``, ``DefaultRefer``, ``WorkflowCorrelationAmbiguous``) are printed
to stdout in the embedded metric format (``idp_common.workflows.metrics``), so the
function needs no ``cloudwatch:PutMetricData`` grant. Nothing here logs a task token, an
object key, an identifier value or a fact.
"""

from __future__ import annotations

import logging
import os
from typing import Any

import boto3

from idp_common.dynamodb.service import DocumentDynamoDBService
from idp_common.utils.transient_errors import raise_if_transient
from idp_common.workflows.cases import CaseStore
from idp_common.workflows.correlation import DocumentCorrelator
from idp_common.workflows.documents import DocumentSignal, TaskTokens, s3_json_reader
from idp_common.workflows.metrics import WorkflowMetrics

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_tracking = DocumentDynamoDBService(table_name=os.environ["TRACKING_TABLE"])
_cases = CaseStore(boto3.resource("dynamodb").Table(os.environ["CASES_TABLE"]))
_tokens = TaskTokens(boto3.client("stepfunctions"))
_read_json = s3_json_reader(boto3.client("s3"))


_METRICS = WorkflowMetrics.for_stack(os.environ.get("STACK_NAME", ""))


def _tracked(key: str) -> Any:
    return _tracking.get_document(key, consistent_read=True)


_SIGNAL = DocumentSignal(
    cases=_cases,
    tokens=_tokens,
    tracking=_tracked,
    read_json=_read_json,
    output_bucket=os.environ["OUTPUT_BUCKET"],
    metrics=_METRICS,
    waits=DocumentCorrelator(
        cases=_cases,
        tokens=_tokens,
        tracking=_tracked,
        read_json=_read_json,
        output_bucket=os.environ["OUTPUT_BUCKET"],
        metrics=_METRICS,
    ),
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
