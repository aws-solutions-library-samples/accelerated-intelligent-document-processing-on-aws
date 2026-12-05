# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The state machines approved revisions compile to, and the executions cases run as.

``approveRevision`` calls ``StateMachines.ensure`` to create a revision's state machine,
or to update it when it already exists (an earlier approval that failed after creating it
leaves one behind), and ``startCase`` calls ``StateMachines.start``. Names are
``<stack>-wf-<workflowId>-r<n>``; a calibration run of a draft compiles it to
``<stack>-wf-<workflowId>-d<n>``, which later runs of the same draft update and reuse. The
Workflow API function's role may create, update and start only state machines with the
``<stack>-wf-`` prefix, and pass only the workflows execution role.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .compiler import compile as compile_definition
from .compiler import dumps, state_machine_name, structural_problems
from .models import WorkflowDefinition


class StateMachineError(RuntimeError):
    """Step Functions refused a state machine or an execution."""


@dataclass
class StateMachines:
    #: A boto3 ``stepfunctions`` client.
    client: Any
    #: The main stack's name: state machines are ``<stack>-wf-<workflowId>-r<n>``.
    stack_name: str
    #: ``arn:<partition>:states:<region>:<account>:stateMachine:``.
    arn_prefix: str
    #: The execution role every workflow state machine runs as.
    role_arn: str
    #: The step function every Lambda-backed step invokes.
    step_function_arn: str
    #: The stack-owned log group the state machines log errors to (``…:*``).
    log_group_arn: str = ""
    tracing: bool = False

    def name_for(self, workflow_id: str, revision: int, *, draft: bool = False) -> str:
        return state_machine_name(self.stack_name, workflow_id, revision, draft=draft)

    def compile(
        self,
        definition: WorkflowDefinition,
        workflow_id: str,
        revision: int,
        *,
        draft: bool = False,
    ) -> tuple[str, dict[str, Any]]:
        name = self.name_for(workflow_id, revision, draft=draft)
        asl = compile_definition(
            definition,
            step_function_arn=self.step_function_arn,
            state_machine_name=name,
        )
        problems = structural_problems(asl)
        if problems:  # pragma: no cover - a compiler defect, not an author's
            raise StateMachineError(
                "the compiled state machine is malformed: " + "; ".join(problems[:5])
            )
        return name, asl

    def _settings(self) -> dict[str, Any]:
        settings: dict[str, Any] = {
            "roleArn": self.role_arn,
            "tracingConfiguration": {"enabled": bool(self.tracing)},
        }
        if self.log_group_arn:
            settings["loggingConfiguration"] = {
                "level": "ERROR",
                "includeExecutionData": False,
                "destinations": [
                    {"cloudWatchLogsLogGroup": {"logGroupArn": self.log_group_arn}}
                ],
            }
        return settings

    def ensure(self, name: str, asl: Mapping[str, Any], tags: Mapping[str, str]) -> str:
        """Create the state machine, or update it to ``asl``. Returns its ARN."""
        from botocore.exceptions import ClientError

        arn = self.arn_prefix + name
        definition = dumps(asl)
        try:
            current = self.client.describe_state_machine(stateMachineArn=arn)
        except ClientError as error:
            if (
                error.response.get("Error", {}).get("Code")
                != "StateMachineDoesNotExist"
            ):
                raise StateMachineError(_reason(error)) from error
            current = None
        try:
            if current is None:
                created = self.client.create_state_machine(
                    name=name,
                    definition=definition,
                    type="STANDARD",
                    tags=[{"key": k, "value": v} for k, v in tags.items()],
                    **self._settings(),
                )
                return created["stateMachineArn"]
            if (
                json.loads(current.get("definition") or "{}") != json.loads(definition)
                or current.get("roleArn") != self.role_arn
            ):
                self.client.update_state_machine(
                    stateMachineArn=arn, definition=definition, **self._settings()
                )
            return arn
        except ClientError as error:
            raise StateMachineError(_reason(error)) from error

    def start(self, arn: str, name: str, payload: Mapping[str, Any]) -> str:
        """Start an execution named ``name``. Returns its ARN."""
        from botocore.exceptions import ClientError

        try:
            started = self.client.start_execution(
                stateMachineArn=arn,
                name=name,
                input=json.dumps(payload, default=_json_default),
            )
        except ClientError as error:
            raise StateMachineError(_reason(error)) from error
        return started["executionArn"]


def _reason(error: Any) -> str:
    detail = error.response.get("Error", {})
    return f"{detail.get('Code', 'Error')}: {str(detail.get('Message', ''))[:500]}"


def _json_default(value: Any) -> Any:
    from decimal import Decimal

    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else format(value, "f")
    raise TypeError(f"{type(value).__name__} is not JSON")
