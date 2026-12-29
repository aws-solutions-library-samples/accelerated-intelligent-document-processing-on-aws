# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Workflow API Lambda: one function behind both routes (docs/workflows-api.md).

* **Cognito route.** The host dispatcher authenticates the user, applies its group
  floor, and invokes this function with a resolver-shaped event (``arguments``,
  ``identity``, ``info.fieldName``). The caller is taken from ``identity.idToken``,
  the user's Cognito ID token, which this function verifies itself
  (``COGNITO_ISSUER``, ``USER_POOL_CLIENT_ID``); ``identity.claims`` is not read,
  because any principal allowed to invoke the function can write it. No token, or a
  token that fails verification, is refused as ``PermissionError``. Errors are raised
  as exceptions whose class NAME the dispatcher maps to a status: ``PermissionError``
  403, ``ResourceNotFound`` 404, ``ValueError`` 400, and
  ``Conflict``/``ModelRefused``/``UnknownOperation``; ``Unavailable`` (an index still
  building) is raised as ``ReportedServerError``, whose message the dispatcher passes
  through.
* **IAM route.** The workflows stack's REST API (``WorkflowsIamApi``) authenticates the
  caller with SigV4 and sends an API Gateway proxy event; the caller is
  ``requestContext.identity.userArn``, and what it may call is decided by the service
  roles registered for it (``principal_from_iam``). An event of that shape is taken
  as the route's only when its ``requestContext.apiId`` is that API's id, which the
  stack passes in ``WORKFLOWS_IAM_API_ID``; with no id configured, every such event is
  refused. Errors are returned as HTTP responses with the same ``errorType`` values.

What each route trusts. The Cognito route trusts nothing in the event but the ID token,
whose signature this function checks. The IAM route trusts the event itself: Lambda
tells a function nothing about who invoked it, and API Gateway's proxy event carries no
signature, so ``userArn`` is evidence only when API Gateway wrote it. The ``apiId``
check refuses an event addressed to any other API, or to none, but the id is not a
secret (it is the host name of the route's URL, and a stack export), so a principal
that may invoke this function directly (``lambda:InvokeFunction`` on it, as the host
dispatcher's role holds for the Cognito route) can still send the route's event naming
any registered service role's ARN. Granting direct invoke on this function is
therefore granting what every registered service role may call.

An event that is neither route's is refused as ``PermissionError``, the same refusal as
for an event with no identity: a direct invoke is not a route.

Workflow metrics (``CasesStarted``, ``TaskWaitSeconds``, ``TasksExpired`` and
``StepErrors`` for a case whose execution cannot start) are printed to stdout in the
embedded metric format (``idp_common.workflows.metrics``).

Nothing here logs arguments, identifiers, tokens or results: only the operation name,
the caller kind and the outcome.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import boto3

from idp_common.api_adapter import ReportedServerError
from idp_common.workflows import api as wf_api
from idp_common.workflows.cases import CaseStore
from idp_common.workflows.definitions import DefinitionStore
from idp_common.workflows.metrics import WorkflowMetrics
from idp_common.workflows.policies import PolicyStore
from idp_common.workflows.service_roles import ServiceRoleStore

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

# The user pool and the web UI's app client the Cognito route's ID tokens must come
# from. Empty refuses every Cognito-route call (the IAM route does not use them).
_COGNITO_ISSUER = os.environ.get("COGNITO_ISSUER", "")
_USER_POOL_CLIENT_ID = os.environ.get("USER_POOL_CLIENT_ID", "")
# The id of the stack's IAM-route REST API, which every event of that route names as
# requestContext.apiId. Empty refuses every IAM-route call.
_IAM_API_ID = os.environ.get("WORKFLOWS_IAM_API_ID", "")

_resource = boto3.resource("dynamodb")
_API = wf_api.Api(
    cases=CaseStore(_resource.Table(os.environ["CASES_TABLE"])),
    definitions=DefinitionStore(_resource.Table(os.environ["WORKFLOWS_TABLE"])),
    policies=PolicyStore(_resource.Table(os.environ["POLICIES_TABLE"])),
    # The feature platform's InstalledFeatures table holds extensions'
    # registrations; with the platform off the name is empty and only the
    # Admin-registered principals in WORKFLOWS_TABLE count.
    service_roles=ServiceRoleStore(
        _resource.Table(os.environ["WORKFLOWS_TABLE"]),
        _resource.Table(os.environ["INSTALLED_FEATURES_TABLE"])
        if os.environ.get("INSTALLED_FEATURES_TABLE")
        else None,
    ),
    metrics=WorkflowMetrics.for_stack(os.environ.get("STACK_NAME", "")),
)


def _kie_evaluate(models, context, decisions=None, namespace="", model_name=""):
    from idp_common.decision_tables.kie import KieEngine

    return KieEngine(function_name=os.environ["DMN_ENGINE_FUNCTION"]).evaluate_model(
        models,
        context,
        decisions=decisions,
        namespace=namespace,
        model_name=model_name,
    )


if os.environ.get("DMN_ENGINE_FUNCTION"):
    from idp_common.decision_tables.kie import KieEngine

    _API.evaluate = _kie_evaluate
    # Rule-set calibration runs evaluate the rule set's models with the engine.
    _API.engine = KieEngine(function_name=os.environ["DMN_ENGINE_FUNCTION"])

# The workflow runtime: compileRevision creates state machines, startCase starts them.
if os.environ.get("WORKFLOW_STEPS_FUNCTION_ARN"):
    from idp_common.workflows.runtime import StateMachines

    _API.state_machines = StateMachines(
        client=boto3.client("stepfunctions"),
        stack_name=os.environ["STACK_NAME"],
        arn_prefix=os.environ["STATE_MACHINE_ARN_PREFIX"],
        role_arn=os.environ["STATE_MACHINE_ROLE_ARN"],
        step_function_arn=os.environ["WORKFLOW_STEPS_FUNCTION_ARN"],
        log_group_arn=os.environ.get("STATE_MACHINE_LOG_GROUP_ARN", ""),
        tracing=os.environ.get("WORKFLOW_TRACING", "false") == "true",
    )

# Triggers: approval maps an sqs trigger's queue to the trigger function and
# retirement unmaps it (idp_common.workflows.triggers).
if os.environ.get("WORKFLOW_TRIGGER_FUNCTION_ARN"):
    from idp_common.workflows.triggers import TriggerWiring

    _API.triggers = TriggerWiring(
        lambda_client=boto3.client("lambda"),
        sqs_client=boto3.client("sqs"),
        function_arn=os.environ["WORKFLOW_TRIGGER_FUNCTION_ARN"],
        function_timeout=int(os.environ.get("WORKFLOW_TRIGGER_FUNCTION_TIMEOUT", "60")),
    )

# Approval refuses an agent step naming a model the step function may not invoke.
_API.agent_model_id = os.environ.get("WORKFLOWS_AGENT_MODEL_ID", "")

# Case-level human tasks: stored in the case table; answerTask resumes the waiting
# execution with SendTaskSuccess.
if os.environ.get("WORKFLOW_STEPS_FUNCTION_ARN"):
    from idp_common.workflows.tasks import TaskStore

    _API.tasks = TaskStore(_resource.Table(os.environ["CASES_TABLE"]))
    _API.task_callbacks = boto3.client("stepfunctions")


def _service_roles(role_key: str) -> frozenset[str]:
    """Service roles registered for an IAM role: approved extension registrations and
    Admin-registered principals, read at most 60 seconds ago in this execution
    environment. No roles on any read error (fail closed)."""
    store = _API.service_roles
    return store.roles_for(role_key) if store is not None else frozenset()


def _learn_account(context: Any) -> None:
    """Record this function's account, so a direct registration elsewhere is refused."""
    store = _API.service_roles
    arn = getattr(context, "invoked_function_arn", "") or ""
    parts = arn.split(":")
    if store is not None and not store.account and len(parts) > 4:
        store.account = parts[4]


# Exceptions named for the dispatcher's mapping (only the class name crosses the invoke).
class ResourceNotFound(Exception):
    pass


class Conflict(Exception):
    pass


class ModelRefused(Exception):
    pass


class UnknownOperation(Exception):
    pass


_RAISE_AS = {
    "Unauthorized": PermissionError,
    "BadRequest": ValueError,
    "ResourceNotFound": ResourceNotFound,
    "Conflict": Conflict,
    "ModelRefused": ModelRefused,
    "UnknownOperation": UnknownOperation,
    # The dispatcher passes a ReportedServerError's message through, as a 500.
    "Unavailable": ReportedServerError,
}


def _input_of(arguments: Any) -> dict[str, Any]:
    if not isinstance(arguments, dict):
        raise wf_api.BadRequest("arguments must be an object")
    value = arguments.get("input", {})
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as error:
            raise wf_api.BadRequest("input is not valid JSON") from error
    if not isinstance(value, dict):
        raise wf_api.BadRequest("input must be an object")
    return value


def _run(principal: wf_api.Principal, field: str, arguments: Any) -> Any:
    try:
        return _API.call(principal, field, _input_of(arguments))
    except wf_api.WorkflowApiError:
        raise
    except Exception as error:  # noqa: BLE001 - store errors become API errors, others re-raise
        raise wf_api.map_store_error(error) from error


def _http(status: int, body: Any) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body, default=str),
    }


def handler(event: dict[str, Any], context: Any = None) -> Any:
    _learn_account(context)
    request_context = event.get("requestContext") or {}
    caller_arn = (request_context.get("identity") or {}).get("userArn")
    if caller_arn and "httpMethod" in event:
        if not _IAM_API_ID or request_context.get("apiId") != _IAM_API_ID:
            # Nothing from the event is logged: none of it is evidence of anything.
            logger.warning(
                "workflows: refused an IAM-shaped event that %s",
                "names no API or another API"
                if _IAM_API_ID
                else "cannot be checked, as no IAM API id is configured",
            )
            raise PermissionError(
                "Unauthorized: the Workflow API is reached through its routes only"
            )
        field = (event.get("pathParameters") or {}).get("field", "")
        try:
            body = json.loads(event.get("body") or "{}")
            principal = wf_api.principal_from_iam(caller_arn, _service_roles)
            result = _run(
                principal,
                field,
                body.get("arguments") if isinstance(body, dict) else None,
            )
        except ValueError as error:
            if not isinstance(error, wf_api.WorkflowApiError):
                error = wf_api.BadRequest("the body is not valid JSON")
            logger.warning("workflows %s (service): %s", field, error.error_type)
            return _http(error.status, wf_api.error_body(error))
        except wf_api.WorkflowApiError as error:
            logger.warning("workflows %s (service): %s", field, error.error_type)
            return _http(error.status, wf_api.error_body(error))
        logger.info("workflows %s (service): ok", field)
        return _http(200, result)

    identity = event.get("identity")
    field = (event.get("info") or {}).get("fieldName", "")
    if not isinstance(identity, dict) or not identity:
        logger.warning("workflows %s: refused an event with no identity", field)
        raise PermissionError(
            "Unauthorized: the Workflow API is reached through its routes only"
        )
    try:
        # The caller is the verified ID token's, never identity.claims: anyone who
        # may invoke this function can write those.
        principal = wf_api.principal_from_id_token(
            identity.get("idToken"),
            issuer=_COGNITO_ISSUER,
            audience=_USER_POOL_CLIENT_ID,
        )
        result = _run(principal, field, event.get("arguments"))
    except wf_api.WorkflowApiError as error:
        logger.warning("workflows %s (user): %s", field, error.error_type)
        raise _RAISE_AS.get(error.error_type, RuntimeError)(str(error)) from None
    logger.info("workflows %s (user): ok", field)
    return json.loads(json.dumps(result, default=str))
