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

A ``run_profile`` step's task waits for a task token: this function submits the
document (``idp_common.workflows.documents.DocumentSubmitter``) and returns, and
``DocumentSignalFunction`` resolves the token when the document is processed. A
``wait_document`` step registers a waiter for a document that arrives on its own
(``idp_common.workflows.correlation.WaitRegistrar``), and the same function resolves it.
A ``human_task`` step puts its review item in the host's review queues
(``HITL_TABLE_NAME``), and the same function resumes it from the item's result.

An ``action`` step sends to an SQS queue its approved revision binds
(``idp_common.workflows.actions``), and an ``agent`` step calls the stack's one agent
model, ``WORKFLOWS_AGENT_MODEL_ID``, through the host's Bedrock client
(``idp_common.workflows.agent_steps``). A ``record`` lookup reads a JSON record under
the InputBucket's ``workflow-records/`` root.

A calibration case (started by a calibration run) reads its policy and running totals
from its own fixture, answers its human tasks and awaited documents from its script by
resolving its own task token, and records its result in its run
(``idp_common.workflows.calibration``). Its source documents may also be in the stack's
TestSetBucket; no other case's may.

Workflow metrics (``idp_common.workflows.metrics``) are printed to stdout in the
embedded metric format, under ``IDP/Workflows`` with this stack's ``STACK_NAME``, so the
role holds no metric grant. ``CaseCostUsd`` prices the case's agent-step usage with the
stack's merged pricing, read from the configuration table.

A transient cause is re-raised as ``TransientError``, the name the compiled Retry lists.
Nothing here logs a value from a case.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from typing import Any

import boto3

from idp_common.decision_tables.kie import KieEngine
from idp_common.review_queues.service import create_case_item_service
from idp_common.utils.transient_errors import raise_if_transient
from idp_common.workflows.cases import CaseStore
from idp_common.workflows.correlation import WaitRegistrar
from idp_common.workflows.definitions import DefinitionStore
from idp_common.workflows.documents import DocumentSubmitter, TaskTokens
from idp_common.workflows.metrics import PricingCache, WorkflowMetrics
from idp_common.workflows.policies import PolicyStore
from idp_common.workflows.steps import StepRunner

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_resource = boto3.resource("dynamodb")
_CASES = CaseStore(_resource.Table(os.environ["CASES_TABLE"]))


def _profile_exists(table_name: str) -> Callable[[str], bool]:
    """Whether a configuration profile of a name exists, as the host's ingest asks it
    (queue_sender): the profile's head item."""
    configuration = _resource.Table(table_name)

    def profile_exists(profile: str) -> bool:
        item = configuration.get_item(
            Key={"Configuration": f"Config#{profile}"},
            ProjectionExpression="Configuration",
        ).get("Item")
        return bool(item)

    return profile_exists


def _documents() -> Any:
    """The run_profile submitter, or None where the stack names no input bucket."""
    input_bucket = os.environ.get("INPUT_BUCKET", "")
    if not input_bucket:
        return None
    profile_exists = _profile_exists(os.environ["CONFIGURATION_TABLE"])
    buckets = {input_bucket, os.environ.get("OUTPUT_BUCKET", "")} - {""}
    return DocumentSubmitter(
        cases=_CASES,
        s3=boto3.client("s3"),
        tokens=TaskTokens(boto3.client("stepfunctions")),
        input_bucket=input_bucket,
        source_buckets=frozenset(buckets),
        profile_exists=profile_exists,
        # Only a calibration case's documents may come from the TestSetBucket.
        test_set_bucket=os.environ.get("TEST_SET_BUCKET", ""),
    )


def _actions() -> Any:
    """The action sender. The client retries throttling itself (standard mode)."""
    from botocore.config import Config

    from idp_common.workflows.actions import ActionSender

    return ActionSender(
        boto3.client(
            "sqs", config=Config(retries={"mode": "standard", "total_max_attempts": 5})
        )
    )


def _agents() -> Any:
    """The agent step caller, on the stack's one agent model; None without one."""
    model_id = os.environ.get("WORKFLOWS_AGENT_MODEL_ID", "")
    if not model_id:
        return None
    from idp_common.bedrock.client import BedrockClient
    from idp_common.workflows.agent_steps import AgentCaller

    # No CloudWatch metrics: usage is recorded on the case's agent_output event.
    # The active profile is read from CONFIGURATION_TABLE: a hook-only one refuses
    # every agent step (model_routing.require_lambda_hook).
    return AgentCaller(
        BedrockClient(metrics_enabled=False),
        model_id,
        config_table_name=os.environ.get("CONFIGURATION_TABLE") or None,
    )


_RUNNER = StepRunner(
    cases=_CASES,
    definitions=DefinitionStore(_resource.Table(os.environ["WORKFLOWS_TABLE"])),
    policies=PolicyStore(_resource.Table(os.environ["POLICIES_TABLE"])),
    engine=KieEngine(function_name=os.environ["DMN_ENGINE_FUNCTION"]),
    documents=_documents(),
    # A wait step's profile is checked when it registers, where the table is named.
    waits=WaitRegistrar(
        cases=_CASES,
        tokens=TaskTokens(boto3.client("stepfunctions")),
        profile_exists=_profile_exists(os.environ["CONFIGURATION_TABLE"])
        if os.environ.get("CONFIGURATION_TABLE")
        else None,
    ),
    actions=_actions(),
    agents=_agents(),
    callbacks=TaskTokens(boto3.client("stepfunctions")),
    review_items=create_case_item_service(),
    metrics=WorkflowMetrics.for_stack(os.environ.get("STACK_NAME", "")),
    pricing=PricingCache(
        os.environ["CONFIGURATION_TABLE"], region=os.environ.get("AWS_REGION")
    )
    if os.environ.get("CONFIGURATION_TABLE")
    else None,
    # record lookups read the InputBucket (WorkflowStepsDocumentsPolicy's GetObject).
    s3=boto3.client("s3"),
    input_bucket=os.environ.get("INPUT_BUCKET", ""),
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
