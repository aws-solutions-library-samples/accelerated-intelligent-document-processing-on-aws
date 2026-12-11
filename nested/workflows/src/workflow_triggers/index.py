# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Workflow trigger function: arrivals start cases (docs/workflows-design.md, "Triggers").

Two events reach it:

* **An InputBucket Object Created event** under the intake root ``workflow-intake/``,
  from ``WorkflowIntakeRule``, invoked asynchronously. The longest prefix a live
  revision's ``s3`` trigger claims decides the workflow; the trigger's declared input
  sources build the case's ``inputs``, over a ``.json`` object's members when the
  trigger has ``body``. A refused arrival is logged and counted
  (``TriggerRefused``); a fault is re-raised (under ``TransientError`` when transient)
  so Lambda retries the event, and the idempotency key keeps a retry from starting a
  second case.
* **An SQS event source batch** from a customer queue an approved revision's ``sqs``
  trigger mapped to this function. Each message body is a case's ``inputs``; the
  response reports every message that did not start its case as a batch item failure.

``idp_common.workflows.triggers.TriggerRunner`` does the work and starts each case
through ``Api.start_case``, the ``startCase`` operation's own code path. Nothing here
logs an object key, an attribute value, a message body or an input.
"""

from __future__ import annotations

import logging
import os
from typing import Any

import boto3

from idp_common.utils.transient_errors import raise_if_transient
from idp_common.workflows.api import Api
from idp_common.workflows.cases import CaseStore
from idp_common.workflows.definitions import DefinitionStore
from idp_common.workflows.metrics import WorkflowMetrics
from idp_common.workflows.runtime import StateMachines
from idp_common.workflows.triggers import TriggerRunner, TriggerStore

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_resource = boto3.resource("dynamodb")
_workflows = _resource.Table(os.environ["WORKFLOWS_TABLE"])
_API = Api(
    cases=CaseStore(_resource.Table(os.environ["CASES_TABLE"])),
    definitions=DefinitionStore(_workflows),
    # Only StartExecution: approval, which creates state machines, is the Workflow
    # API function's.
    state_machines=StateMachines(
        client=boto3.client("stepfunctions"),
        stack_name=os.environ["STACK_NAME"],
        arn_prefix=os.environ["STATE_MACHINE_ARN_PREFIX"],
        role_arn="",
        step_function_arn="",
    ),
    metrics=WorkflowMetrics.for_stack(os.environ.get("STACK_NAME", "")),
)
_RUNNER = TriggerRunner(
    api=_API,
    store=TriggerStore(_workflows),
    s3=boto3.client("s3"),
    input_bucket=os.environ["INPUT_BUCKET"],
)


def handler(event: dict[str, Any], context: Any = None) -> Any:
    records = event.get("Records")
    if isinstance(records, list) and records:
        if all(r.get("eventSource") == "aws:sqs" for r in records):
            response = _RUNNER.on_messages(records)
            logger.info(
                "workflow trigger batch: %d messages, %d failed",
                len(records),
                len(response["batchItemFailures"]),
            )
            return response
    if event.get("source") == "aws.s3":
        try:
            outcome = _RUNNER.on_object(event.get("detail") or {})
        except Exception as error:
            logger.error("workflow trigger failed", exc_info=True)
            raise_if_transient(error, where="workflow trigger")
            raise
        logger.info("workflow trigger: %s", outcome)
        return {"outcome": outcome}
    logger.warning("workflow trigger: ignored an event of another kind")
    return {"outcome": "ignored"}
