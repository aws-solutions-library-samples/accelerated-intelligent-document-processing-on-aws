# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Workflow step function: every Lambda-backed state of every workflow state machine.

Two events reach it:

* **A step**, from a compiled state machine's Task state: ``caseId``, ``stepId``,
  ``kind``, ``step``, ``args``, ``context``. ``idp_common.workflows.steps.StepRunner``
  does the work and records it in the case store; the answer is ``{"status", "output",
  …}``.
* **An execution status change**, from the EventBridge rule on this stack's workflow
  state machines: a failed, timed-out or aborted execution marks its case failed.

A transient cause is re-raised as ``TransientError``, the name the compiled Retry lists.
Nothing here logs a value from a case.
"""

from __future__ import annotations

import logging
import os
from typing import Any

import boto3

from idp_common.decision_tables.kie import KieEngine
from idp_common.utils.transient_errors import raise_if_transient
from idp_common.workflows.cases import CaseStore
from idp_common.workflows.definitions import DefinitionStore
from idp_common.workflows.policies import PolicyStore
from idp_common.workflows.steps import StepRunner

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_resource = boto3.resource("dynamodb")
_RUNNER = StepRunner(
    cases=CaseStore(_resource.Table(os.environ["CASES_TABLE"])),
    definitions=DefinitionStore(_resource.Table(os.environ["WORKFLOWS_TABLE"])),
    policies=PolicyStore(_resource.Table(os.environ["POLICIES_TABLE"])),
    engine=KieEngine(function_name=os.environ["DMN_ENGINE_FUNCTION"]),
)
#: Only executions of this stack's workflow state machines are acted on.
_STATE_MACHINE_ARN_PREFIX = os.environ["STATE_MACHINE_ARN_PREFIX"]


def handler(event: dict[str, Any], context: Any = None) -> Any:
    if event.get("source") == "aws.states":
        detail = event.get("detail") or {}
        if not str(detail.get("stateMachineArn") or "").startswith(
            _STATE_MACHINE_ARN_PREFIX
        ):
            logger.warning("workflow steps: ignored a status change of another machine")
            return {"marked": None}
        marked = _RUNNER.execution_ended(detail)
        logger.info("workflow steps: execution %s", detail.get("status"))
        return {"marked": marked}
    try:
        return _RUNNER.run(event)
    except Exception as error:
        logger.error(
            "workflow step %s (%s) failed",
            event.get("stepId"),
            event.get("kind"),
            exc_info=True,
        )
        raise_if_transient(error, where="workflow step")
        raise
